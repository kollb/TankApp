"""Replay evidence must use the same station and time bounds as settlement."""

import pandas as pd
import pytest

from app.feedback import _settle_one_snapshot
from app.replay import _replay_truth, _settlement_truth, fold_evidence


def test_settlement_truth_includes_only_observed_open_station_prices():
    data = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                [
                    "2026-07-01T09:55:00Z",
                    "2026-07-01T10:05:00Z",
                    "2026-07-01T10:10:00Z",
                ],
                utc=True,
            ),
            "station_id": ["other", "other", "own"],
            "status": ["open", "closed", "open"],
            "price": [1.68, 1.00, 1.10],
        }
    )
    observed = _settlement_truth(data, "other")
    # Die Schließung ist kein Preis, bleibt aber als Meldung stehen: Sie
    # beendet die Gültigkeit des vorherigen Preises.
    assert observed.iloc[0] == 1.68
    assert pd.isna(observed.iloc[1])
    assert len(observed) == 2
    assert observed.index[0] == pd.Timestamp("2026-07-01T09:55:00Z")
    # Wie in ``engine.data.normalize_observations`` ist ein fehlender
    # Status-Spaltenbestand ein Legacy-"open": Die Preise bleiben lesbar,
    # während die Herkunft als unbekannt markiert bleibt.
    legacy = _settlement_truth(data.drop(columns=["status"]), "other")
    assert legacy.tolist() == [1.68, 1.00]


def test_replay_truth_masks_closed_numeric_rows_for_scoring_and_settlement():
    data = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                [
                    "2026-07-01T09:55:00Z",
                    "2026-07-01T10:05:00Z",
                    "2026-07-01T10:10:00Z",
                    "2026-07-01T10:15:00Z",
                ],
                utc=True,
            ),
            "station_id": ["other", "other", "own", "other"],
            "status": ["open", "closed", "open", "open"],
            "price": [1.68, 1.00, 1.10, 0.0],
        }
    )
    truth, settlement = _replay_truth(
        data, ["other", "own"], pd.Timestamp("2026-07-01T10:00:00Z")
    )
    # Numerische Preise einer Schließung oder außerhalb der Engine-Grenzen
    # sind weder Prognosegüte noch Abrechnungsergebnis; der offene Wert vor
    # dem Origin bleibt für Carry in der Settlement-Historie erhalten.
    assert truth["other"].isna().all()
    assert truth["own"].iloc[0] == 1.10
    assert settlement["other"].iloc[0] == 1.68
    assert pd.isna(settlement["other"].iloc[1])


def _live(prices, station="other"):
    class Live:
        def series(self, station_id, city, fuel, hours):
            assert station_id == station
            return {
                "points": [
                    {
                        "timestamp": stamp.isoformat(),
                        "price": None if pd.isna(price) else price,
                        "status": "closed" if pd.isna(price) else "open",
                    }
                    for stamp, price in prices.items()
                ]
            }

    return Live()


def test_replay_and_live_settle_the_trip_that_was_recommended():
    """„Jetzt fahren“ zählt der Preis bei der Ankunft, nicht ein späteres Tief."""
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "id": "s1",
        "emitted_at": origin.isoformat(),
        "action": "refuel_elsewhere",
        "station_id": "own",
        "alt_station_id": "other",
        "city": "city",
        "price_now": 1.70,
        "liters_assumed": 40.0,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
        # 9 km mit 45 km/h: Ankunft nach 12 Minuten.
        "elsewhere_economics": {
            "reference_price": 1.70,
            "detour_km_total_est": 9.0,
            "speed_kmh": 45.0,
            "consumption_l_100km": 7.0,
            "liters_assumed": 40.0,
            "time_value_eur_h": 0.0,
        },
    }
    times = pd.to_datetime(
        ["2026-07-01T09:58:00Z", "2026-07-01T10:10:00Z", "2026-07-01T11:30:00Z"],
        utc=True,
    )
    other = pd.Series([1.62, 1.69, 1.50], index=times)
    evidence = fold_evidence(
        snapshot, origin, {"other": other}, observed_through=times[-1]
    )
    store = {"settlements": []}
    live = _settle_one_snapshot(
        store,
        {"id": "ep"},
        snapshot,
        pd.Timestamp("2026-07-01T14:00:00Z").to_pydatetime(),
        "2026-07-01T14:00:00+00:00",
        _live(other),
    )
    # 1 ct x 40 l deckt den Sprit für 9 km nicht: Die Fahrt lohnte sich nicht.
    assert evidence["p_realized"] == live["p_realized"] == 1.69
    assert evidence["outcome"] == live["outcome"] == "loss"


def test_replay_does_not_use_other_stations_or_out_of_range_prices():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "wait",
        "station_id": "own",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    other = pd.Series([1.20], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True))
    # Fünf Minuten nach Fensterende: gehört nicht zum versprochenen Ereignis.
    later = pd.Series([1.30], index=pd.to_datetime(["2026-07-01T12:05:00Z"], utc=True))

    def reason(changes, truth):
        return fold_evidence(
            {**snapshot, **changes}, origin, truth, observed_through=later.index[-1]
        )["reason"]

    assert reason({}, {"own": later, "other": other}) == "no_realized_price"
    assert reason({"station_id": None}, {"other": other}) == "no_station"
    assert reason({"window_start": None}, {"own": later}) == "no_window"


def test_replay_does_not_settle_an_export_truncated_inside_the_window():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "wait",
        "station_id": "own",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    observed = pd.Series(
        [1.68], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True)
    )
    truncated = fold_evidence(
        snapshot,
        origin,
        {"own": observed},
        observed_through=pd.Timestamp("2026-07-01T11:59:59Z"),
    )
    assert truncated["reason"] == "incomplete_settlement_window"
    complete = fold_evidence(
        snapshot,
        origin,
        {"own": observed},
        observed_through=pd.Timestamp("2026-07-01T12:00:00Z"),
    )
    assert complete["p_realized"] == 1.68


def test_replay_requires_the_selected_stations_own_coverage():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "wait",
        "station_id": "own",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    own = pd.Series([1.68], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True))
    other = pd.Series(
        [1.50],
        index=pd.to_datetime(["2026-07-01T13:00:00Z"], utc=True),
    )
    evidence = fold_evidence(
        snapshot,
        origin,
        {"own": own, "other": other},
        observed_through={
            "own": pd.Timestamp("2026-07-01T11:59:00Z"),
            "other": pd.Timestamp("2026-07-01T13:00:00Z"),
        },
    )
    assert evidence["reason"] == "incomplete_settlement_window"
    evidence = fold_evidence(
        snapshot,
        origin,
        {"own": own, "other": other},
        observed_through={
            "own": pd.Timestamp("2026-07-01T12:00:00Z"),
            "other": pd.Timestamp("2026-07-01T13:00:00Z"),
        },
    )
    assert evidence["p_realized"] == 1.68


def test_report_event_is_paired_with_settled_action_and_tie_credit():
    from app.replay import _event_pair_from_evidence, event_scores

    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "refuel_now",
        "station_id": "own",
        "price_now": 1.70,
        "p_source": "verteilung",
        "p_correct": 0.8,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    # Now wins if the eventual discount does not cross the 1 ct threshold.
    prices = pd.Series(
        [1.695], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True)
    )
    evidence = fold_evidence(
        snapshot,
        origin,
        {"own": prices},
        observed_through=pd.Timestamp("2026-07-01T13:00:00Z"),
    )
    assert _event_pair_from_evidence(evidence) == (0.8, 1.0)
    assert _event_pair_from_evidence({"reason": "no_realized_price"}) == (None, None)
    assert _event_pair_from_evidence({**evidence, "outcome": "tie"}) == (0.8, 0.5)
    assert event_scores([0.8], [0.5])["event_brier"] == 0.09
    assert _event_pair_from_evidence(
        {**evidence, "snapshot": {**snapshot, "reachable_quantile": 0.25}}
    ) == (None, None)


def test_replay_truth_uses_engine_grid_without_carry_or_pre_origin_leak():
    from app.replay import _replay_truth, quantile_scores
    from engine.config import Config

    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    data = pd.DataFrame(
        [
            # Vor dem Origin: auch ein Grid-Ceiling um 10:00 darf sie nicht
            # als zukünftige Bewertungstruth übernehmen.
            ("2026-07-01T09:59:00Z", "open", 1.70),
            ("2026-07-01T10:03:00Z", "open", 1.60),
            ("2026-07-01T10:06:00Z", "closed", 1.40),
            ("2026-07-01T10:11:00Z", "open", 1.50),
            ("2026-07-01T10:16:00Z", "open", 9.0),
        ],
        columns=["timestamp", "status", "price"],
    )
    data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True)
    data["station_id"] = "own"
    data["city"] = "city"
    data["station_name"] = "own"
    data["fuel"] = "E10"
    truth, settlement = _replay_truth(data, ["own"], origin, cfg=Config(), fuel="e10")

    assert list(truth["own"].index) == list(
        pd.to_datetime(
            [
                "2026-07-01T10:05:00Z",
                "2026-07-01T10:10:00Z",
                "2026-07-01T10:15:00Z",
                "2026-07-01T10:20:00Z",
            ],
            utc=True,
        )
    )
    assert truth["own"].iloc[0] == pytest.approx(1.60)
    assert truth["own"].iloc[1:2].isna().all()
    assert truth["own"].iloc[2] == pytest.approx(1.50)
    assert truth["own"].iloc[3:].isna().all()
    # Settlement bleibt der rohe, status-masked Bestand einschließlich Carry-
    # Historie; nur die Prognosegüte wird auf das Engine-Grid übertragen.
    assert settlement["own"].index[0] == pd.Timestamp("2026-07-01T09:59:00Z")
    assert settlement["own"].iloc[1] == pytest.approx(1.60)
    assert settlement["own"].iloc[2:3].isna().all()

    frame = pd.DataFrame(
        {"timestamp": [pd.Timestamp("2026-07-01T10:05:00Z")]}
    ).set_index("timestamp")
    for column in ("q025", "q10", "q50", "q90", "q975"):
        frame[column] = 1.60
    scores = quantile_scores(frame, truth["own"])
    assert scores["mae_q50_ct"] == pytest.approx(0.0)
    assert len(scores["pit_values"]) == 1


def test_run_fold_preserves_status_and_nan_barriers_for_refresh(tmp_path, monkeypatch):
    from app.config import Settings
    from app.replay import run_fold
    from engine.config import Config
    from engine.data import normalize_observations

    origin = pd.Timestamp("2026-07-02T12:00:00Z")
    data = pd.DataFrame(
        [
            ("2026-07-01T11:55:00Z", 1.70, "open"),
            ("2026-07-01T12:00:00Z", None, "closed"),
            ("2026-07-01T12:05:00Z", 1.60, "closed"),
            ("2026-07-01T12:10:00Z", 1.65, "open"),
        ],
        columns=["timestamp", "price", "status"],
    )
    data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True)
    data["station_id"] = "a"
    data["city"] = "city"
    data["station_name"] = "a"
    data["fuel"] = "E10"
    # Diesel darf weder den Trainingstand noch den späteren Preis-Carry
    # einer Station mit derselben UUID verändern.
    diesel = data.iloc[[0]].copy()
    diesel["fuel"] = "DIESEL"
    diesel["price"] = 1.99
    data = pd.concat([data, diesel], ignore_index=True)
    captured = {}

    def stop_after_capture(_settings, **kwargs):
        captured["offline"] = kwargs["offline_dataset"].copy()
        captured["history"] = pd.read_csv(kwargs["offline_history_csv"])
        raise RuntimeError("probe stop")

    monkeypatch.setattr("app.refresh.refresh", stop_after_capture)
    cfg = Config(train_days=28, min_train_days=7)
    settings = Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=tmp_path / "polling.json",
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
        model_days=120,
    )
    fold = run_fold(
        dataset=data,
        settings_factory=lambda _path: settings,
        origin=origin,
        cfg=cfg,
        workdir=tmp_path / "fold",
    )
    assert fold.error == "RuntimeError: probe stop"
    assert len(captured["offline"]) == 4
    assert set(captured["offline"]["fuel"]) == {"E10"}
    assert "status" in captured["history"].columns
    assert captured["history"]["price"].isna().sum() == 1
    # Auch ein numerischer closed-Preis bleibt eine Barriere, statt durch das
    # Entfernen der Statusspalte als Legacy-open zu trainieren.
    normalized, _ = normalize_observations(captured["history"], cfg)
    closed = normalized.loc[normalized["status"].eq("closed")]
    assert len(closed) == 2 and closed["price"].isna().all()


def test_replay_price_query_does_not_cross_fuel():
    from app.replay import _last_prices

    when = pd.Timestamp("2026-07-01T10:30:00Z")
    reports = pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp("2026-07-01T10:00:00Z"),
                "station_id": "s",
                "fuel": "E10",
                "price": 1.70,
                "status": "open",
            },
            {
                "timestamp": pd.Timestamp("2026-07-01T10:10:00Z"),
                "station_id": "s",
                "fuel": "DIESEL",
                "price": 1.90,
                "status": "open",
            },
        ]
    )
    rows = _last_prices(reports, ["s"], when, "e10")
    assert len(rows) == 1
    assert rows[0]["e10"] == "1.7"
    assert rows[0]["_time"].startswith("2026-07-01 10:00:00")
