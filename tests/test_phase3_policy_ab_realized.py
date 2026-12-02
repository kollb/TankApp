"""Causal paired policy replay: no future-price oracle and no live ledger."""

from types import SimpleNamespace

import pandas as pd
import pytest

from app.policy_ab import execute, summarize, validate_publication

ORIGIN = pd.Timestamp("2026-07-01T10:00:00Z")


def _data(rows):
    return pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp(t),
                "station_id": "own",
                "fuel": "e10",
                "status": status,
                "price": price,
            }
            for t, status, price in rows
        ]
    )


def _snapshot(**kw):
    snap = {
        "action": "wait",
        "station_id": "own",
        "fuel": "e10",
        "price_now": 1.70,
        "liters_assumed": 40,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T11:20:00Z",
        "expected_min_price": 1.66,
        "blocking_reasons": ["m7_pending"],
    }
    snap.update(kw)
    return snap


def test_first_crossing_not_future_minimum_and_short_dip():
    data = _data(
        [
            ("2026-07-01T09:55:00Z", "open", 1.70),
            ("2026-07-01T11:00:00Z", "open", 1.67),
            ("2026-07-01T11:05:00Z", "open", 1.695),
            ("2026-07-01T11:20:00Z", "open", 1.71),
        ]
    )
    result = execute(_snapshot(), data, ORIGIN, "e10")
    assert result["purchase_price"] == 1.71
    assert result["saving_eur"] == pytest.approx(-0.4)
    assert result["purchase_at"] == "2026-07-01T11:20:00+00:00"
    assert result["short_dip_false"] is True
    early = execute(_snapshot(expected_min_price=1.68), data, ORIGIN, "e10")
    assert early["purchase_price"] == 1.67
    assert early["saving_eur"] == pytest.approx(1.2)
    assert not early["short_dip_false"]


def test_short_dip_after_purchase_is_not_a_missed_opportunity():
    data = _data(
        [
            ("2026-07-01T09:55:00Z", "open", 1.70),
            ("2026-07-01T11:00:00Z", "open", 1.695),
            ("2026-07-01T11:05:00Z", "open", 1.67),
            ("2026-07-01T11:10:00Z", "open", 1.70),
            ("2026-07-01T11:20:00Z", "open", 1.71),
        ]
    )
    result = execute(_snapshot(expected_min_price=1.695), data, ORIGIN, "e10")
    assert result["purchase_at"] == "2026-07-01T11:00:00+00:00"
    assert result["short_dip_false"] is False


def test_missing_future_deadline_or_closed_never_uses_old_or_later_quote():
    data = _data(
        [
            ("2026-07-01T09:55:00Z", "open", 1.70),
            ("2026-07-01T11:00:00Z", "open", 1.69),
            ("2026-07-01T11:15:00Z", "closed", None),
            ("2026-07-01T11:25:00Z", "open", 1.40),
        ]
    )
    assert (
        execute(_snapshot(), data, ORIGIN, "e10")["reason"]
        == "no_fresh_open_deadline_quote"
    )
    assert (
        execute(_snapshot(), data.iloc[:-1], ORIGIN, "e10")["reason"]
        == "incomplete_window"
    )
    assert (
        execute(_snapshot(action="refuel_now"), data.iloc[1:], ORIGIN, "e10")["reason"]
        == "missing_initial_quote"
    )


def test_only_m7_is_counterfactually_relaxed():
    data = _data(
        [("2026-07-01T09:55:00Z", "open", 1.70), ("2026-07-01T11:20:00Z", "open", 1.60)]
    )
    result = execute(
        _snapshot(blocking_reasons=["m7_pending", "stale_price"]), data, ORIGIN, "e10"
    )
    assert result["action"] == "no_advice"
    assert result["saving_eur"] == 0.0


def test_missing_quantile_payload_cannot_silently_fallback():
    bundle = {
        "forecasts": [
            {
                "fuel": "e10",
                "draws_24h": {
                    "minima": [[1.6]],
                    "blocks": [{"start": "x"}],
                    "quantile_25": [[1.65]],
                },
            }
        ]
    }
    with pytest.raises(ValueError, match="quantile_50"):
        validate_publication(bundle, "e10")


def test_paired_day_bootstrap_and_synthetic_can_never_release():
    folds = []
    for day in range(30):

        def result(value):
            return {
                "result": {
                    "action": "wait",
                    "saving_eur": value,
                    "saving_ct": value * 2.5,
                    "short_dip_false": False,
                }
            }

        folds.append(
            SimpleNamespace(
                error=None,
                day=f"day-{day:02}",
                research={
                    "arms": {"minimum": result(0), "q25": result(1), "q50": result(-1)}
                },
            )
        )
    synthetic = summarize(folds, role="synthetic", samples=100)
    assert synthetic["candidates"]["q25"]["status"] == "inconclusive"
    assert not synthetic["automatic_release"]
    real = summarize(folds, role="acceptance", samples=100)
    assert real["candidates"]["q25"]["status"] == "positive_evidence"
    assert real["candidates"]["q50"]["status"] == "inconclusive"
    assert not real["candidates"]["q25"]["automatic_release"]
    folds[0].error = "failed"
    assert (
        summarize(folds, role="acceptance", samples=100)["candidates"]["q25"]["status"]
        == "inconclusive"
    )


def test_full_fold_uses_one_publication_and_never_writes_ledger(tmp_path, monkeypatch):
    import sys
    from pathlib import Path

    from app.policy_ab import evaluate_fold
    from app.replay import fold_origins, run_fold, synthetic_holdout
    from engine.config import Config

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "data-tools"))
    from run_replay import workspace_settings

    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=5)
    monkeypatch.setattr("app.refresh.engine_config", lambda settings: cfg)
    calls = []
    monkeypatch.setattr(
        "app.decide.record_snapshot", lambda *a, **k: calls.append("snapshot")
    )
    monkeypatch.setattr(
        "app.decision_metrics.observe_decision", lambda **k: calls.append("metric")
    )
    data = synthetic_holdout(days=40, stations=1, seed=4, start="2026-06-01")
    data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True)
    origin = fold_origins("2026-07-06", "2026-07-07", cfg, origin_hours=(12.0,))[0]
    fold = run_fold(
        dataset=data,
        settings_factory=lambda path: workspace_settings(path, data, fuel="e10"),
        origin=origin,
        cfg=cfg,
        workdir=tmp_path / "scratch",
        research_callback=evaluate_fold,
    )
    assert fold.error is None, fold.error
    assert set(fold.research["arms"]) == {"minimum", "q25", "q50", "legacy_risk"}
    assert [
        fold.research["arms"][p]["snapshot"]["reachable_quantile"]
        for p in ("minimum", "q25", "q50")
    ] == [None, 0.25, 0.5]
    assert calls == []
    assert not (
        tmp_path / "scratch" / "data" / "runtime" / "feedback" / "store.json"
    ).exists()


def test_alternative_uses_arrival_price_not_departure_or_future_low():
    own = _data([("2026-07-01T09:55:00Z", "open", 1.70)])
    alt = _data(
        [
            ("2026-07-01T09:55:00Z", "open", 1.60),
            ("2026-07-01T10:05:00Z", "open", 1.68),
            ("2026-07-01T10:10:00Z", "open", 1.40),
        ]
    ).assign(station_id="other")
    snapshot = _snapshot(
        action="refuel_elsewhere",
        alt_station_id="other",
        elsewhere_economics={
            "detour_km_total_est": 5,
            "consumption_l_100km": 7,
            "speed_kmh": 60,
            "time_value_eur_h": 0,
        },
    )
    result = execute(snapshot, pd.concat([own, alt]), ORIGIN, "e10")
    assert result["purchase_at"] == "2026-07-01T10:05:00+00:00"
    assert result["saving_eur"] == pytest.approx(
        (1.70 - 1.68) * 40 - 5 / 100 * 7 * 1.68
    )


def test_rejects_quantile_support_or_order_mismatch():
    bundle = {
        "forecasts": [
            {
                "fuel": "e10",
                "draws_24h": {
                    "minima": [[1.6]],
                    "blocks": [{"start": "x"}],
                    "quantile_25": [[1.59]],
                    "quantile_50": [[1.68]],
                },
            }
        ]
    }
    with pytest.raises(ValueError, match="inconsistent_draw_order"):
        validate_publication(bundle, "e10")
    bundle["forecasts"][0]["draws_24h"]["quantile_25"] = [[None]]
    with pytest.raises(ValueError, match="inconsistent_draw_support"):
        validate_publication(bundle, "e10")


def test_risk_comparison_counts_pairs_and_reports_savings_and_losses():
    def arm(action, saving):
        return {
            "result": {
                "action": action,
                "saving_eur": saving,
                "saving_ct": saving * 2.5,
                "short_dip_false": False,
            }
        }

    folds = [
        SimpleNamespace(
            day="2026-01-01",
            error=None,
            research={
                "arms": {
                    "legacy_risk": arm("wait", -2),
                    "minimum": arm("refuel_now", 0),
                    "q25": arm("wait", -1),
                    "q50": arm("wait", -1),
                }
            },
        ),
        SimpleNamespace(
            day="2026-01-02",
            error=None,
            research={
                "arms": {
                    "legacy_risk": arm("refuel_now", 0),
                    "minimum": arm("wait", 1),
                    "q25": arm("wait", 1),
                    "q50": arm("wait", 1),
                }
            },
        ),
    ]
    risk = summarize(folds, role="synthetic", samples=50)["risk_comparison"]
    assert risk["paired_folds"] == risk["paired_days"] == 2
    assert risk["coverage"] == 1
    assert risk["action_disagreement_count"] == 2
    assert risk["baseline"]["mean_saving_eur"] == -1
    assert risk["candidate"]["mean_saving_eur"] == 0.5
    assert risk["baseline"]["loss_rate"] == 0.5
    assert risk["candidate"]["loss_rate"] == 0
    assert risk["baseline"]["recommendation_rate"] == 1
    assert risk["paired_mean_delta_eur"] == 1.5
    assert risk["status"] == "descriptive_only"
    assert risk["automatic_release"] is False
