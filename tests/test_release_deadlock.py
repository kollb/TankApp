"""Freigabe-Deadlock (0.92.0): Replay, B2-Abnahme, Gate-Stufen und Anzeige.

Jeder Test hält eine der Ursachen fest, die zusammen dafür sorgten, dass die
Freigabe trotz ausreichender Stichprobe dauerhaft auf ``raw`` stand.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import time
from concurrent.futures import BrokenExecutor, Future
from math import erf
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import test_a70_release_blocker as a70
import test_b5_replay_calibration as b5

from app import calibration_job, freshness, heatmap_cache, replay_job
from app.collector_status import heartbeat_fresh_minutes
from app.decide import _draws_for_window, evaluate_decide
from app.feedback import compute_advice_stats, load_store, select_gate_cohort
from app.gate_context import gate_context_key
from app.replay import ReplayFold, error_detail
from app.replay_archive import expand_events
from engine.calibration import (
    assess_candidate,
    calibration_envelope,
    candidate_accepted,
    fit_pit_calibration,
    holdout_brier,
)
from engine.config import Config
from engine.conformal import apply_isotonic, assess_early
from engine.models import _daily_level_offsets, _draw_weighted_median

UTC = dt.timezone.utc
settings = a70.settings  # Fixture mit einer Station samt Polling-Datei
PIT = dict(b5.CTX, calibration_mode="pit_24h")


# --- B2: Abnahme des Kandidaten ---------------------------------------------


def _days(values_per_day: list[np.ndarray]) -> tuple[np.ndarray, list[str]]:
    origins = [
        f"2026-10-{day + 1:02d}T00:00:00+00:00"
        for day, values in enumerate(values_per_day)
        for _ in values
    ]
    return np.concatenate(values_per_day), origins


def test_accepts_a_curve_that_really_improves_the_holdout():
    rng = np.random.default_rng(3)
    # Zu enge Rohintervalle: zu viele PIT-Werte an beiden Rändern.
    pits, origins = _days([rng.beta(0.5, 0.5, 144) for _ in range(21)])
    result = assess_candidate(pits, origins)
    checks = result["validation"]
    assert result["status"] == "accepted"
    assert checks["calibrated_holdout_brier"] < checks["raw_holdout_brier"]
    assert set(checks["failed_quantiles"]) <= {0.025, 0.975}


def test_curve_needs_a_proven_holdout_gain(monkeypatch):
    """Eine Flanke außerhalb des Bands kippt nicht, ein fehlender Nachweis schon."""
    from engine import calibration

    rng = np.random.default_rng(3)
    pits, origins = _days([rng.beta(0.5, 0.5, 144) for _ in range(21)])
    bands = calibration._coverage_bands_by_day

    def narrow_upper_flank(*args, **kwargs):
        return {**bands(*args, **kwargs), "0.975": [0.0, 0.01]}

    monkeypatch.setattr(calibration, "_coverage_bands_by_day", narrow_upper_flank)
    better = assess_candidate(pits, origins)
    assert better["status"] == "accepted"
    assert better["validation"]["failed_quantiles"] == [0.975]
    assert better["validation"]["flank_tolerance_used"] is True

    monkeypatch.setattr(calibration, "_holdout_skill_upper", lambda *_a: 0.0)
    same = assess_candidate(pits, origins)
    assert same["status"] == "rejected_validation"
    assert same["validation"]["flank_tolerance_used"] is False


def test_inner_quantile_outside_its_band_still_rejects(monkeypatch):
    from engine import calibration

    rng = np.random.default_rng(3)
    pits, origins = _days([rng.beta(0.5, 0.5, 144) for _ in range(21)])
    bands = calibration._coverage_bands_by_day
    monkeypatch.setattr(
        calibration,
        "_coverage_bands_by_day",
        lambda *a, **k: {**bands(*a, **k), "0.5": [0.9, 1.0]},
    )
    result = assess_candidate(pits, origins)
    assert result["status"] == "rejected_validation"
    assert result["validation"]["failed_quantiles"] == [0.5]


def test_holdout_brier_is_proper():
    """Die passende Kurve gewinnt, eine fremde verliert gegen „keine Kurve“."""
    rng = np.random.default_rng(5)
    own, other = rng.beta(2, 5, 2000), rng.beta(5, 2, 2000)
    raw = holdout_brier(own)
    assert holdout_brier(own, fit_pit_calibration(own)) < raw
    assert holdout_brier(own, fit_pit_calibration(other)) > raw
    assert holdout_brier([]) is None


def _accepted() -> dict:
    curve = fit_pit_calibration(np.random.default_rng(1).beta(2, 5, 1000))
    return {
        "status": "accepted",
        "model_kind": "profile_ar2",
        "shared_draws": True,
        "day_pair": True,
        "24h": {
            **curve,
            "status": "accepted",
            "validation": {
                "holdout_skill_proven": True,
                "holdout_skill_upper95": -0.01,
                "calibrated_picp95": 0.93,
                "raw_picp95": 0.90,
                "picp_release_gate": True,
                "inner_quantiles_in_band": True,
                "failed_quantiles": [],
                "calibrated_coverage": {"0.1": 0.90, "0.5": 0.50, "0.9": 0.90},
                "target_bands": {
                    "0.1": [0.80, 1.00],
                    "0.5": [0.40, 0.60],
                    "0.9": [0.80, 1.00],
                },
            },
        },
    }


def test_only_a_confirmed_regime_break_drops_the_curve():
    args = dict(enabled=True, model_kind="profile_ar2", shared_draws=True)
    warned = calibration_envelope(_accepted(), regime_warning=True, **args)
    assert warned["regime_warning"] is True
    assert "24h" in warned["by_horizon"]
    blocked = calibration_envelope(_accepted(), activation_blocked=True, **args)
    assert blocked["by_horizon"] == {}


def test_candidate_accepted_reads_envelope_and_flat_form():
    curve = _accepted()["24h"]
    assert candidate_accepted({"24h": curve})
    assert candidate_accepted({"by_horizon": {"24h": curve}})
    assert not candidate_accepted({"24h": {**curve, "status": "rejected_validation"}})
    assert not candidate_accepted({"status": "not_available", "24h": curve})
    assert not candidate_accepted(None)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("picp_release_gate", False),
        ("inner_quantiles_in_band", False),
        ("holdout_skill_proven", False),
        ("holdout_skill_upper95", 0.0),
        ("calibrated_picp95", 0.89),
        ("raw_picp95", None),
        ("calibrated_coverage", None),
        ("target_bands", None),
    ],
)
def test_activation_rejects_inconsistent_stored_gate_fields(field, value):
    candidate = _accepted()
    spec = candidate["24h"]
    validation = {**spec["validation"], field: value}
    candidate["24h"] = {**spec, "validation": validation}
    assert not candidate_accepted(candidate)


@pytest.mark.parametrize(
    "field",
    [
        "picp_release_gate",
        "inner_quantiles_in_band",
        "holdout_skill_proven",
        "raw_picp95",
        "calibrated_picp95",
        "holdout_skill_upper95",
        "calibrated_coverage",
        "target_bands",
    ],
)
def test_activation_requires_current_validation_evidence(field):
    candidate = _accepted()
    spec = candidate["24h"]
    validation = dict(spec["validation"])
    validation.pop(field)
    candidate["24h"] = {**spec, "validation": validation}
    assert not candidate_accepted(candidate)


def test_activation_rechecks_inner_coverage_and_relative_picp():
    candidate = _accepted()
    spec = candidate["24h"]
    validation = {
        **spec["validation"],
        "calibrated_coverage": {
            **spec["validation"]["calibrated_coverage"],
            "0.5": 0.90,
        },
    }
    candidate["24h"] = {**spec, "validation": validation}
    assert not candidate_accepted(candidate)

    validation = {
        **spec["validation"],
        "raw_picp95": 1.0,
        "calibrated_picp95": 0.90,
    }
    candidate["24h"] = {**spec, "validation": validation}
    assert not candidate_accepted(candidate)


@pytest.mark.parametrize(
    ("field", "value"),
    [("raw_picp95", 1.01), ("calibrated_picp95", -0.01)],
)
def test_activation_rejects_non_probability_picp(field, value):
    candidate = _accepted()
    spec = candidate["24h"]
    candidate["24h"] = {
        **spec,
        "validation": {**spec["validation"], field: value},
    }
    assert not candidate_accepted(candidate)


def test_activation_rejects_invalid_coverage_bands():
    candidate = _accepted()
    spec = candidate["24h"]
    validation = spec["validation"]
    for coverage, bands in (
        (
            {**validation["calibrated_coverage"], "0.5": 1.01},
            validation["target_bands"],
        ),
        (
            validation["calibrated_coverage"],
            {**validation["target_bands"], "0.5": [0.60, 0.40]},
        ),
        (
            validation["calibrated_coverage"],
            {**validation["target_bands"], "0.5": [True, 0.60]},
        ),
    ):
        candidate["24h"] = {
            **spec,
            "validation": {
                **validation,
                "calibrated_coverage": coverage,
                "target_bands": bands,
            },
        }
        assert not candidate_accepted(candidate)


@pytest.mark.parametrize(("confirmed", "used"), [(False, 3024), (True, 0)])
def test_only_confirmed_edges_remove_pits_from_the_candidate(
    monkeypatch, confirmed, used
):
    """Ein angekündigter Termin darf die Kurve nicht wochenlang verhindern."""
    from app.model_jobs import _backtest
    from engine import backtest

    rng = np.random.default_rng(3)
    pits, origins = _days([rng.beta(0.5, 0.5, 144) for _ in range(21)])
    rows = pd.DataFrame(
        {
            "pit": pits,
            "origin": origins,
            "horizon_hours": 0,
            "regime_break_spanned": True,
            "regime_confirmed_spanned": confirmed,
        }
    )
    monkeypatch.setattr(
        backtest, "last_complete_day", lambda *_a: pd.Timestamp("2026-10-22T00:00Z")
    )
    monkeypatch.setattr(backtest, "truncate_series", lambda item, _end: item)
    monkeypatch.setattr(backtest, "run_backtest", lambda *_a, **_k: ({}, rows))
    candidate = _backtest(object(), Config(), 21, None)["calibration_candidate"]["24h"]
    assert candidate["n_pit"] + candidate.get("n_test", 0) == used


# --- Tagesniveau nach einem Preisrutsch -------------------------------------


def _offsets(levels: list[float]) -> np.ndarray:
    trace = np.repeat(np.asarray(levels, dtype=float), 4)
    codes = np.repeat(np.arange(len(levels)), 4)
    return _daily_level_offsets(trace, codes, Config())[1]


def test_level_step_does_not_lift_the_median():
    """−10 ct vor vier Tagen: alte Tage dürfen das Band nicht anheben."""
    noise = np.random.default_rng(3).normal(0, 0.006, 42)
    levels = noise + np.where(np.arange(42) < 38, 0.10, 0.0)
    offsets = _offsets(list(levels))
    assert np.abs(offsets).max() < 0.04
    assert abs(_draw_weighted_median(offsets, Config())) < 1e-6


def test_wandering_level_keeps_its_spread():
    """Ein wanderndes Niveau ist echte Unsicherheit, keine Stufe."""
    levels = np.cumsum(np.random.default_rng(7).normal(0, 0.02, 42))
    offsets = _offsets(list(levels))
    assert offsets.std() > 0.02
    assert abs(_draw_weighted_median(offsets, Config())) < 1e-6


# --- B56: Mehrtägige Weitergabe an deklarierten Kanten ------------------------


def _ramp_levels(total: float, days: int = 7, end: int = 32, n: int = 42) -> np.ndarray:
    """Teil-Weitergabe als Rampe: ``total`` über ``days`` Tage bis ``end``."""
    noise = np.random.default_rng(3).normal(0, 0.006, n)
    start = end - days
    ramp = np.zeros(n)
    for day in range(n):
        if day < start:
            ramp[day] = total
        elif day < end:
            ramp[day] = total * (1 - (day - start + 1) / days)
    return noise + ramp


def _offsets_at_edge(levels, edge_idx: int, announced_ct: float, status: str):
    """Offsets wie _offsets, aber mit Kalendertagen und deklarierter Kante."""
    levels = np.asarray(levels, dtype=float)
    trace = np.repeat(levels, 4)
    codes = np.repeat(np.arange(len(levels)), 4)
    dates = pd.date_range("2026-09-01", periods=len(levels), freq="D")
    cfg = Config(
        regimes=(
            {
                "announced_local": f"{dates[edge_idx].date()}T00:00",
                "kind": "tax_step",
                "fuel": None,
                "announced_value": announced_ct,
                "status": status,
                "source": "B56-Testkalender",
            },
        )
    )
    return _daily_level_offsets(trace, codes, cfg, day_dates=dates, fuel="E10")[1]


def test_ramp_at_announced_edge_is_not_counted_twice():
    """B56: −7 ct Rampe an angekündigter −17-ct-Kante (Teil-Weitergabe).

    Preisebene gleicht das bewusst nicht an (unter der Belegquote, A14);
    der Anker trägt den neuen Stand im Punktpfad. Die Offsets dürfen
    denselben Bruch nicht ein zweites Mal als Verteilung tragen: Vorher
    lagen die alten Tage um +6 bis +8 ct über dem neuen Stand
    (Streuung 0,032), nach dem Fix auf Zufallsniveau der flachen Reihe.
    """
    levels = _ramp_levels(0.07)
    offsets = _offsets_at_edge(
        levels, edge_idx=25, announced_ct=-17.0, status="announced"
    )
    assert offsets.std() < 0.015
    assert offsets[:10].max() < 0.03
    assert abs(_draw_weighted_median(offsets, Config())) < 1e-6


def test_full_ramp_at_announced_edge_is_levelled():
    """Volle −17-ct-Rampe: gemessener Schritt wird angeglichen, nicht geraten."""
    levels = _ramp_levels(0.17)
    offsets = _offsets_at_edge(
        levels, edge_idx=25, announced_ct=-17.0, status="announced"
    )
    assert offsets.std() < 0.015
    assert abs(_draw_weighted_median(offsets, Config())) < 1e-6


def test_ramp_without_declared_edge_stays_uncertainty():
    """Ohne Kalenderbezug bleibt dieselbe Rampe Wanderungsunsicherheit.

    Der Rampen-Zweig greift nur an deklarierten Kanten: Eine mehrtägige
    Bewegung ohne Kante ist vom Niveau-Wandern nicht zu trennen und
    gehört ins Band (A11-/Wanderungsvertrag, bitgleich zum Altverhalten).
    """
    levels = _ramp_levels(0.07)
    assert _offsets(list(levels)).std() > 0.02


def test_sudden_step_at_edge_stays_bit_identical():
    """Harter Sprung an der Kante: generischer Pfad, keine Rampen-Logik.

    Steht der Schritt binnen eines Tages, übernimmt unverändert
    ``_remove_level_steps`` — die Offsets sind mit und ohne
    Kalenderzweig bitgleich (keine Regression bei Sprung-Kanten,
    weder angekündigt noch bestätigt).
    """
    noise = np.random.default_rng(3).normal(0, 0.006, 42)
    levels = noise + np.where(np.arange(42) < 38, 0.0, -0.10)
    generic = _offsets(list(levels))
    ramped = _offsets_at_edge(
        levels, edge_idx=38, announced_ct=-17.0, status="announced"
    )
    assert np.array_equal(generic, ramped)


def test_ramp_against_the_announcement_is_not_levelled():
    """Falsches Vorzeichen: Preisbewegung gegen die Ankündigung bleibt."""
    levels = _ramp_levels(0.07)
    offsets = _offsets_at_edge(
        levels, edge_idx=25, announced_ct=17.0, status="announced"
    )
    assert np.array_equal(offsets, _offsets(list(levels)))


def test_ramp_edge_needs_two_full_days_after():
    """Zu junge Kante (ein voller Tag): Rampen-Zweig lehnt ab.

    Die Kante läge am Tag 40 von 42 — nur ein voller Tag danach. Der
    Rampen-Zweig verlangt mindestens zwei volle Tage mit belegtem
    neuem Stand und greift dann nicht; die Offsets fallen bitgleich
    auf den generischen Pfad zurück (keine Angleichung auf
    Ein-Tages-Evidenz, kein stiller Teilschritt).
    """
    levels = _ramp_levels(0.17, days=7, end=41)
    offsets = _offsets_at_edge(
        levels, edge_idx=40, announced_ct=-17.0, status="announced"
    )
    assert np.array_equal(offsets, _offsets(list(levels)))


def test_flat_trace_with_edge_is_bit_identical():
    """Keine Kantenbewegung (z. B. bereits angeglichene in_force-Reihe)."""
    levels = np.random.default_rng(3).normal(0, 0.006, 42)
    generic = _offsets(list(levels))
    ramped = _offsets_at_edge(
        levels, edge_idx=25, announced_ct=-17.0, status="in_force"
    )
    assert np.array_equal(generic, ramped)


# --- Preisfrische ------------------------------------------------------------


@pytest.mark.parametrize(
    ("sets", "interval", "minutes"), [(1, 300, 15), (2, 300, 25), (6, 300, 30)]
)
def test_freshness_covers_two_polls_plus_delivery(settings, sets, interval, minutes):
    payload = {
        "sets": {str(i): {} for i in range(sets)},
        "request_interval_seconds": interval,
    }
    settings.polling.write_text(json.dumps(payload), encoding="utf-8")
    assert freshness.fresh_threshold_minutes(settings) == minutes
    # Der Collector-Herzschlag nutzt dieselbe Schwelle.
    assert heartbeat_fresh_minutes(settings) == minutes


def test_freshness_falls_back_on_broken_config(settings):
    settings.polling.write_text("{", encoding="utf-8")
    assert freshness.fresh_threshold_minutes(settings) == 15.0


# --- Schattenmessung bei rotem Güte-Gate -------------------------------------


def test_red_quality_gate_keeps_measuring_without_releasing(settings):
    a70._publish(
        settings,
        a70._evidence_row(
            rolling_picp_7d={
                "current": {
                    "badge": "red",
                    "picp_pct": 70.0,
                    "points": 144,
                    "n_days": 7,
                }
            }
        ),
    )
    seen: dict = {}
    body = evaluate_decide(
        a70._live(settings),
        dict(a70.CITY_PARAMS),
        on_snapshot=lambda _store, ep: seen.update(ep["last_snapshot"]),
    )
    assert body["decision_ready"] is False
    assert body["primary"]["action"] == "no_advice"
    # Das Tagebuch trägt trotzdem eine abrechenbare Handlung mit P.
    assert seen["shadow_quality_gate"] is True
    assert seen["action"] != "no_advice"
    assert seen["p_source"] == "verteilung"


# --- Fenster am Prognoserand -------------------------------------------------


def _late_window(end: str) -> dict:
    return {
        "_sliding": True,
        "_block_start": "2026-09-10T21:00:00+00:00",
        "_block_last": "2026-09-10T21:55:00+00:00",
        "start": "2026-09-10T21:00:00+00:00",
        "end": end,
    }


def _late_draws() -> dict:
    return {
        "blocks": [
            {
                "start": "2026-09-10T21:00:00+00:00",
                "end": "2026-09-10T23:00:00+00:00",
            }
        ],
        "minima": [[1.6], [1.7]],
        "step_minutes": 5,
        "stride_minutes": 60,
    }


def test_window_ending_at_the_night_gap_keeps_its_probability(monkeypatch):
    # Die Dekodierung der Minima ist hier nicht Gegenstand.
    monkeypatch.setattr("app.decide._policy_draws", lambda draws, *_a, **_k: draws)
    _, index, state = _draws_for_window(
        _late_window("2026-09-10T21:55:00+00:00"), _late_draws()
    )
    assert (index, state) == (0, "whole_published_block")
    _, index, state = _draws_for_window(
        _late_window("2026-09-10T21:30:00+00:00"), _late_draws()
    )
    assert index is None and state.startswith("partial")


# --- Gate-Stufen -------------------------------------------------------------


def _entries(n: int, context: dict, skill: float = 0.85) -> list[dict]:
    out = []
    for index in range(n):
        day = (dt.date(2026, 7, 1) + dt.timedelta(days=index)).isoformat()
        up = index % 2 == 0
        out.append(
            b5._replay_entry(
                day,
                skill if up else 1 - skill,
                "win" if up else "loss",
                context=context,
                station=f"s-{context['calibration_mode']}",
            )
        )
    return out


def test_every_covered_cohort_gets_its_own_artifact(tmp_path):
    """Die kleinere ``pit_24h``-Kohorte wartet nicht auf die größere ``raw``."""
    settings = b5._write_store(tmp_path, _entries(60, b5.CTX) + _entries(35, PIT))
    result = calibration_job.run_calibration(settings)
    assert {row["context_key"] for row in result["cohorts"]} == {
        gate_context_key(b5.CTX),
        gate_context_key(PIT),
    }
    assert calibration_job.calibrated_early(settings, gate_context_key(PIT))
    assert calibration_job.latest_calibration_at(settings)


def test_latest_calibration_without_artifact_is_none(tmp_path):
    assert calibration_job.latest_calibration_at(b5._write_store(tmp_path, [])) is None


@pytest.mark.parametrize("context", [PIT, b5.CTX])
def test_more_evidence_does_not_take_the_artifact_back(tmp_path, monkeypatch, context):
    """OOF-Artifact remains observable while the stricter full proof is open.

    The early state intentionally no longer re-gates itself on raw diagnostics:
    that would make a validated correction invisible exactly for the cohort it
    was accepted to correct.  ``calibrated`` below remains false.
    """
    from app import feedback

    settings = b5._write_store(tmp_path, _entries(110, context))
    calibration_job.run_calibration(settings, context_key=gate_context_key(context))
    # Vollnachweis künstlich offen lassen: Das Intervall schließt 0 ein.
    monkeypatch.setattr(
        feedback, "_block_bootstrap_skill_ci", lambda *_a, **_k: [-0.05, 0.01]
    )
    stats = compute_advice_stats(load_store(settings))
    assert stats["gate_n"] == 110
    assert stats["calibrated"] is False
    assert stats["calibrated_early"] is True
    assert stats["gate_stage"] == "calibrated_early"


def test_repeated_snapshots_of_one_evening_do_not_count_as_days(tmp_path):
    """14 Snapshots eines Abends sind ein Tag, nicht 14 Belege."""
    entries = _entries(20, b5.CTX)
    burst = [
        b5._replay_entry("2026-12-20", 0.85, "win", station=f"burst-{i}")
        for i in range(14)
    ]

    def gate(name: str, rows: list[dict]) -> dict:
        stats = compute_advice_stats(load_store(b5._write_store(tmp_path / name, rows)))
        return select_gate_cohort(stats, b5.CTX)

    even, skew = gate("a", entries), gate("b", entries + burst)
    assert even["gate_n_effective"] == pytest.approx(20)
    assert skew["gate_n"] == 34
    assert skew["gate_n_effective"] < even["gate_n_effective"]


def test_early_check_accepts_a_probability_that_needs_no_correction():
    """Eine passende P besteht selbst; Zufall und Schieflage bestehen nicht."""

    def accepted(truth) -> float:
        hits = 0
        for seed in range(80):
            rng = np.random.default_rng(seed)
            p = rng.beta(1.0, 0.7, 60)
            y = (rng.random(60) < truth(p)).astype(float)
            result = assess_early(p, y, [f"{day:03d}" for day in range(60)])
            hits += result["status"] == "accepted_early"
            assert (result["status"] == "accepted_early") == bool(result["accepted_by"])
        return hits / 80

    def logit_scaled(slope):
        return lambda p: 1 / (1 + (1 / p - 1) ** slope)

    assert accepted(lambda p: p) > 0.3
    assert accepted(lambda p: p * 0 + 0.6) < 0.05
    # Selbstüberschätzung ist der teure Fehler. 0.92.0-dev ließ hier 46 und
    # 24 % durch (vor 0.92.0: 12 und 7 %).
    assert accepted(logit_scaled(0.6)) <= 0.12
    assert accepted(logit_scaled(0.4)) <= 0.05
    assert accepted(lambda p: np.clip(p - 0.15, 0, 1)) <= 0.05


def test_tie_counts_the_same_when_learning_and_checking():
    """Genau 1 ct Unterschied: Gelernt als Treffer, geprüft als Fehlschlag."""
    from engine.conformal import conformal_quantile, coverage, nonconformity

    p, y = [0.8] * 10, [0.5] * 10
    assert coverage(p, y, conformal_quantile(nonconformity(p, y))) == 1.0


def test_isotonic_curve_does_not_jump_to_the_next_block():
    curve = {"x": [0.2, 0.8], "y": [0.1, 0.9]}
    values = apply_isotonic(curve, [0.0, 0.2, 0.2000001, 0.5, 0.8, 1.0])
    assert values == pytest.approx([0.1, 0.1, 0.1, 0.5, 0.9, 0.9], abs=1e-5)


# --- Replay: Archiv, Fehlerbild, Prozessabbruch -------------------------------


def _events(rows: list[tuple[str, float | None]]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": pd.to_datetime([stamp for stamp, _ in rows], utc=True),
            "price": [price for _, price in rows],
        }
    )


def test_archive_events_become_point_in_time_polls():
    polls = expand_events(
        _events([("2026-07-01T10:02Z", 1.70), ("2026-07-01T10:31Z", 1.65)]),
        start=pd.Timestamp("2026-07-01T10:00Z"),
        stop=pd.Timestamp("2026-07-01T20:00Z"),
        cadence_minutes=10,
        cfg=Config(),
    )
    assert polls.index[0] == pd.Timestamp("2026-07-01T10:10Z")
    # Ein Poll kennt nur, was vor ihm gemeldet war.
    assert polls[pd.Timestamp("2026-07-01T10:30Z")] == 1.70
    assert polls[pd.Timestamp("2026-07-01T10:40Z")] == 1.65
    # Höchstens vier Stunden fortgeschrieben.
    assert polls.index[-1] <= pd.Timestamp("2026-07-01T14:31Z")


def test_withdrawn_price_ends_the_archive_carry():
    polls = expand_events(
        _events([("2026-07-01T10:00Z", 1.70), ("2026-07-01T10:30Z", None)]),
        start=pd.Timestamp("2026-07-01T10:00Z"),
        stop=pd.Timestamp("2026-07-01T12:00Z"),
        cadence_minutes=10,
        cfg=Config(),
    )
    assert list(polls) == [1.70, 1.70, 1.70]


def test_archive_polls_preserve_status_and_fuel_barriers(tmp_path, monkeypatch):
    """Auch numerische geschlossene und fremde Sorten bleiben Barrieren."""
    from app import data, history, replay_archive

    path = tmp_path / "events.csv"
    pd.DataFrame(
        {
            "timestamp": [
                "2026-07-01T10:00:00Z",
                "2026-07-01T10:10:00Z",
                "2026-07-01T10:20:00Z",
            ],
            "station_id": ["a", "a", "a"],
            "price": [1.70, 1.90, 1.60],
            "status": ["open", "closed", "open"],
            "fuel": ["E10", "E10", "DIESEL"],
        }
    ).to_csv(path, index=False)
    monkeypatch.setattr(
        data, "metadata", lambda _s: ({("G", "a"): {"name": "Alpha"}}, None)
    )
    monkeypatch.setattr(history, "prepare_archive", lambda *_a: ([path], {}))
    live = pd.DataFrame(
        {
            "timestamp": [pd.Timestamp("2026-07-02T08:00:00Z")],
            "station_id": ["a"],
            "city": ["G"],
            "fuel": ["E10"],
        }
    )
    polls, info = replay_archive.archive_polls(
        b5._settings(tmp_path),
        fuel="e10",
        start=dt.date(2026, 7, 1),
        stop=dt.date(2026, 7, 3),
        live=live,
        cfg=Config(),
    )
    assert info["stations"] == 1
    assert set(polls["price"]) == {1.70}
    assert polls["timestamp"].max() < pd.Timestamp("2026-07-01T10:10:00Z")


def test_live_polls_end_the_archive_part(tmp_path, monkeypatch):
    """Archivpreise enden je Station mit dem ersten Live-Poll."""
    from app import data, history, replay_archive

    path = tmp_path / "events.csv"
    frame = _events(
        [(f"2026-07-0{day}T0{h}:00Z", 1.7) for day in (1, 2) for h in (6, 9)]
    ).assign(station_id="a")
    frame.to_csv(path, index=False)
    monkeypatch.setattr(
        data, "metadata", lambda _s: ({("G", "a"): {"name": "Alpha"}}, None)
    )
    monkeypatch.setattr(history, "prepare_archive", lambda *_a: ([path], {}))
    first_live = pd.Timestamp("2026-07-02T08:00Z")
    live = pd.DataFrame({"timestamp": [first_live], "station_id": ["a"], "city": ["G"]})
    polls, info = replay_archive.archive_polls(
        b5._settings(tmp_path),
        fuel="e10",
        start=dt.date(2026, 7, 1),
        stop=dt.date(2026, 7, 4),
        live=live,
        cfg=Config(),
    )
    assert info["stations"] == 1 and len(polls) == info["polls"] > 0
    assert polls["timestamp"].max() < first_live
    assert set(polls["source"]) == {"history"}


def test_error_detail_names_phase_and_hides_host_paths():
    try:
        raise ValueError("kaputt")
    except ValueError as exc:
        detail = error_detail(exc, "refresh")
    assert (detail["phase"], detail["type"]) == ("refresh", "ValueError")
    assert detail["traceback_tail"][-1].startswith(Path(__file__).name)
    assert "/" not in "".join(detail["traceback_tail"])


class _Pool:
    """Pool-Ersatz: Ein Tag beendet den Prozess, solange ``kills`` reicht."""

    def __init__(self, workers, kills):
        self.workers, self.kills, self.broken = workers, kills, False

    def submit(self, day):
        future: Future = Future()
        if self.broken or self.kills.get(day, 0) > 0:
            if not self.broken:
                self.kills[day] -= 1
            self.broken = True
            future.set_exception(BrokenExecutor("tot"))
        else:
            future.set_result(f"ok-{day}")
        return future

    def shutdown(self, **_kwargs):
        pass


def _run(kills: dict[int, int], days: int = 4) -> dict[int, str]:
    results: dict[int, str] = {}
    replay_job._run_pool(
        [(day, day) for day in range(days)],
        lambda workers: _Pool(workers, kills),
        lambda pool, _index, day: pool.submit(day),
        results.__setitem__,
        lambda day, _exc: f"lost-{day}",
    )
    return results


def test_dead_worker_costs_only_its_own_day():
    assert _run({1: 1}) == {d: f"ok-{d}" for d in range(4)}
    assert _run({1: 2}) == {0: "ok-0", 1: "lost-1", 2: "ok-2", 3: "ok-3"}


def test_permanently_dying_workers_stop_the_run():
    results = _run({day: 9 for day in range(12)}, days=12)
    assert set(results.values()) == {f"lost-{day}" for day in range(12)}


def _fold(origin, **extra) -> ReplayFold:
    return ReplayFold(
        origin=origin.isoformat(),
        day=origin.tz_convert("Europe/Berlin").date().isoformat(),
        origin_hour=12,
        fuel="e10",
        pooling="shared",
        model_contract=b5.CTX["model_contract"],
        horizon_hours=168,
        data_quality="voll",
        regime_ref=None,
        **extra,
    )


def _evidence(day: str, context: dict) -> dict:
    entry = b5._replay_entry(day, 0.9, "win", context=context)
    return {
        "snapshot": entry["snapshot"],
        "status": "ok",
        **{
            key: entry[key] for key in ("settled_at", "p_emit", "p_realized", "outcome")
        },
    }


def test_replay_report_separates_skipped_days_errors_and_cohorts(tmp_path, monkeypatch):
    """Ein Lauf: ``raw`` **und** ``pit_24h``, Übersprungenes ohne Fehlerzählung."""

    def fake_fold(*, origin, calibrated_pass, **_kwargs):
        assert calibrated_pass is True
        day = origin.date().isoformat()
        if day == "2026-07-01":
            return _fold(
                origin, skip_reason="insufficient_data", skip_detail="3 von 28 Tagen"
            )
        if day == "2026-07-02":
            return _fold(
                origin,
                error="ValueError: x",
                error_detail={"phase": "refresh", "type": "ValueError"},
            )
        return _fold(
            origin,
            evidence=_evidence(day, b5.CTX),
            evidence_calibrated=_evidence(day, PIT),
            calibration_note="pit_24h",
        )

    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr("app.replay.run_fold", fake_fold)
    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    settings = b5._settings(tmp_path)
    data = pd.DataFrame(
        [{"timestamp": "2026-06-01T00:00Z", "station_id": "a", "price": 1.7}]
    )
    result = replay_job.run_replay_job(
        settings,
        from_date="2026-07-01",
        to_date="2026-07-04",
        dataset=data,
        settings_factory=b5._factory(data),
        cfg=Config(),
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert (result["days_ok"], result["days_error"], result["days_skipped"]) == (
        2,
        1,
        1,
    )
    assert result["evidence_by_mode"] == {"raw": 2, "pit_24h": 2}
    assert result["skipped_days"][0]["reason"] == "insufficient_data"
    assert result["errors"][0]["phase"] == "refresh"
    entries = load_store(settings)["replay"]["settlements"]
    assert {row["gate_context"]["calibration_mode"] for row in entries} == {
        "raw",
        "pit_24h",
    }
    assert len({row["id"] for row in entries}) == 4


# --- Heatmap ------------------------------------------------------------------


def test_heatmap_rests_after_a_slow_computation():
    now = time.time()
    slow = {"computed_epoch": now - 60, "trigger_watermark": 1.0}
    # Neuer Datenstand kurz nach einer 20-s-Rechnung: noch 200 s Ruhe.
    assert heatmap_cache._fresh({**slow, "compute_seconds": 20.0}, 2.0)
    assert not heatmap_cache._fresh({**slow, "compute_seconds": 3.0}, 2.0)
    # Schnelle oder alte Einträge ohne Dauer rechnen sofort neu.
    assert not heatmap_cache._fresh({**slow, "compute_seconds": 0.2}, 2.0)
    assert not heatmap_cache._fresh(slow, 2.0)
    assert heatmap_cache._fresh(slow, 1.0)


# --- Kommandozeile ------------------------------------------------------------


def test_backfill_command_runs_the_production_replay(tmp_path, monkeypatch, capsys):
    import run_replay

    seen = {}

    def start(settings, **kwargs):
        seen.update(kwargs, data=settings.data)
        return {"status": "success", "result": {"days": 2}}

    monkeypatch.setattr(replay_job, "start_replay", start)
    args = ["--backfill", "--first-day", "2026-07-01", "--data-dir", str(tmp_path)]
    assert run_replay.main(args) == 0
    assert seen == {
        "from_date": "2026-07-01",
        "to_date": None,
        "wait": True,
        "data": tmp_path,
    }
    assert '"success"' in capsys.readouterr().out
    run_replay.main([*args, "--last-day", "2026-07-03"])
    assert seen["to_date"] == "2026-07-02"


def test_start_replay_can_wait_for_the_result(tmp_path, monkeypatch):
    monkeypatch.setattr(
        replay_job, "run_replay_job", lambda *_a, **_k: {"status": "ok", "days": 1}
    )
    settings = b5._settings(tmp_path)
    outcome = replay_job.start_replay(settings, from_date="2026-07-01", wait=True)
    assert outcome["status"] == "success"
    assert outcome["result"]["days"] == 1


# --- Selbstprüfung vor dem Merge ----------------------------------------------


def test_price_outside_all_paths_is_never_counted_as_covered():
    """Die gemeldete Abdeckung ist die, die ``calibrate_paths`` liefert."""
    from engine.backtest import pit_values
    from engine.calibration import calibrate_paths, calibrated_pit

    rng = np.random.default_rng(11)
    # Rohpfade liegen fast immer über dem Preis: Atom bei PIT = 0.
    paths = 1.75 + rng.normal(0, 0.01, (400, 900))
    actual = 1.72 + rng.normal(0, 0.01, 900)
    pits = pit_values(paths, actual)
    assert np.mean(pits == 0) > 0.3
    curve = fit_pit_calibration(pits)
    reported = calibrated_pit(pits, curve)
    low, high = np.quantile(calibrate_paths(paths, curve), [0.025, 0.975], axis=0)
    covered = np.mean((actual >= low) & (actual <= high))
    assert np.mean((reported > 0.025) & (reported <= 0.975)) == pytest.approx(
        covered, abs=0.03
    )


def test_a_bad_raw_model_does_not_widen_the_tolerance():
    """Das Zielband liegt um das Soll, nicht um die rohe Abdeckung."""
    from engine.calibration import QUANTILE_LEVELS, _coverage_bands_by_day

    rng = np.random.default_rng(4)
    pits, origins = _days([rng.beta(1, 6, 144) for _ in range(7)])
    bands = _coverage_bands_by_day(pits, np.asarray(origins, dtype=object))
    for level in QUANTILE_LEVELS:
        low, high = bands[f"{level:g}"]
        assert low <= level <= high
        assert high - low < 0.25


def test_well_calibrated_paths_rarely_get_a_curve():
    accepted = 0
    for seed in range(30):
        rng = np.random.default_rng(seed)
        # Tage verschieben sich gemeinsam, wie echte Preisniveaus.
        shift = rng.normal(0, 0.6, 21)
        noise = rng.normal(0, 0.8, (21, 144))
        pits, origins = _days(
            [
                np.vectorize(erf)((n + s) / 2**0.5) / 2 + 0.5
                for n, s in zip(noise, shift)
            ]
        )
        accepted += assess_candidate(pits, origins)["status"] == "accepted"
    assert accepted <= 3


@pytest.mark.parametrize(
    ("p", "y"),
    [
        ([], []),
        ([0.5], [1.0]),
        ([0.5] * 60, [1.0, 0.0] * 30),
        ([1.0] * 60, [1.0] * 60),
        ([float("nan")] * 60, [1.0] * 60),
        ([float("inf")] * 60, [0.0] * 60),
        ([0.7] * 60, [float("nan")] * 60),
    ],
)
def test_early_check_never_releases_degenerate_input(p, y):
    result = assess_early(p, y, [f"{day:03d}" for day in range(len(p))])
    assert result["status"] != "accepted_early"
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("value", [0.0, 0.5, 1.0, float("nan")])
def test_constant_pits_never_yield_an_accepted_curve(value):
    pits, origins = _days([np.full(144, value) for _ in range(21)])
    result = assess_candidate(pits, origins)
    assert result["status"] != "accepted"
    json.dumps(result, allow_nan=False)


# --- Steuerkante: Niveau angleichen statt wochenlang aussetzen -----------------

EDGE = "2026-10-01T00:00"


def _stepped(step: float, *, end: str = "2026-10-20") -> pd.Series:
    index = pd.date_range(
        "2026-09-01", end, freq="5min", tz="Europe/Berlin", inclusive="left"
    )
    shape = 1.70 + 0.03 * np.sin(2 * np.pi * index.hour / 24)
    after = index >= pd.Timestamp(EDGE, tz="Europe/Berlin")
    return pd.Series(shape + step * after, index=index.tz_convert("UTC"))


def _edge(status: str, value: float | None = -17.0) -> Config:
    return Config(
        regimes=(
            {
                "announced_local": EDGE,
                "kind": "tax_step",
                "status": status,
                "announced_value": value,
            },
        )
    )


def _align(price, day: str, cfg):
    from engine.regimes import align_regime_levels

    origin = pd.Timestamp(day, tz="Europe/Berlin").tz_convert("UTC")
    return align_regime_levels(price.loc[price.index < origin], origin, cfg, "E10")


@pytest.mark.parametrize(
    ("status", "announced", "step", "aligned"),
    [
        ("in_force", -17.0, -0.13, True),
        ("in_force", None, -0.13, True),
        # Die Preise belegen die Ankündigung, auch ohne Bestätigung.
        ("announced", -17.0, -0.13, True),
        # Nichts passiert, zu wenig, falsche Richtung, kein Betrag genannt.
        ("announced", -17.0, 0.0, False),
        ("announced", -17.0, -0.05, False),
        ("announced", -17.0, 0.13, False),
        ("announced", None, -0.13, False),
    ],
)
def test_level_step_is_measured_and_removed(status, announced, step, aligned):
    price = _stepped(step)
    out, detail = _align(price, "2026-10-05", _edge(status, announced))
    assert [entry["aligned"] for entry in detail] == [aligned]
    before = out.index < pd.Timestamp(EDGE, tz="Europe/Berlin")
    moved = (out - price.reindex(out.index))[before]
    # Verschoben wird der gemessene Schritt, nicht der angekündigte.
    assert np.allclose(moved, step if aligned else 0.0, atol=1e-6)
    # Der Kantentag trägt oft beide Niveaus und fällt aus dem Fit.
    local = out.index.tz_convert("Europe/Berlin")
    edge_day = local.normalize() == pd.Timestamp(EDGE, tz="Europe/Berlin")
    assert out[edge_day].isna().all() == aligned
    rest = ~before & ~(edge_day & aligned)
    assert np.allclose(out[rest], price.reindex(out.index)[rest])


def _ramped(days: int, share: float = 1.0) -> pd.Series:
    """Weitergabe in gleichen Schritten über ``days`` Tage, Kantentag inklusive."""
    price = _stepped(0.0, end="2026-10-25")
    edge = pd.Timestamp(EDGE, tz="Europe/Berlin")
    since = (price.index.tz_convert("Europe/Berlin").normalize() - edge).days
    passed = np.clip((np.asarray(since) + 1) / days, 0.0, 1.0)
    return price - 0.17 * share * passed


def test_step_is_stable_once_three_full_days_agree():
    """Sofortige Weitergabe: angeglichen nach zwei Tagen, steht nach drei."""
    price, cfg = _stepped(-0.17), _edge("announced")
    states = {day: _align(price, f"2026-10-0{day}", cfg)[1][0] for day in (3, 4, 5, 6)}
    assert [states[day]["aligned"] for day in states] == [False, True, True, True]
    assert [states[day]["stable"] for day in states] == [False, False, True, True]


def test_slow_pass_through_stays_open_until_the_level_stands():
    """Sieben Tage Rampe: Der Schritt steht nicht, solange er noch wächst."""
    price, cfg = _ramped(7), _edge("announced")
    seen = {}
    for day in range(4, 18):
        out, (entry,) = _align(price, f"2026-10-{day:02d}", cfg)
        seen[day] = entry["stable"]
        if entry["stable"]:
            # Am Ende trägt der ganze Bestand das neue Niveau — vorher blieb
            # der Schritt bei zwei Dritteln stehen (nur die ersten 7 Tage).
            assert entry["step_eur"] == pytest.approx(-0.17, abs=0.001)
            local = out.index.tz_convert("Europe/Berlin")
            days = out.groupby(local.normalize()).median()
            assert days.max() - days.min() < 0.002
    # Rampenende ist der 07.10.; drei gleiche volle Tage liegen am 10.10. vor.
    assert [day for day, stable in seen.items() if stable] == list(range(10, 18))


def test_step_stays_measured_until_the_edge_has_left_the_training():
    """Am 41. Tag lag nur noch ein alter Tag im Fenster: Messung weg, falsche
    Warnung, und die Rampe stand danach unangeglichen im Fit."""
    from engine.regimes import align_training

    edge = pd.Timestamp(EDGE, tz="Europe/Berlin")
    price = _ramped(7).iloc[:-1]
    tail = pd.date_range(price.index[-1], periods=40 * 288, freq="5min")[1:]
    shape = 1.70 + 0.03 * np.sin(2 * np.pi * tail.tz_convert("Europe/Berlin").hour / 24)
    price = pd.concat([price, pd.Series(shape - 0.17, index=tail)])
    for days in range(9, 50):
        origin = (edge + pd.DateOffset(days=days, hours=3)).tz_convert("UTC")
        index = pd.date_range(
            origin - pd.Timedelta(days=42), origin, freq="5min", inclusive="left"
        )
        out, detail = align_training(price, index, origin, _edge("announced"), "E10")
        assert out.index.equals(index)
        assert [entry["stable"] for entry in detail] == [True] * (edge > index[0])
        by_hour = out.groupby(index.tz_convert("Europe/Berlin").hour)
        assert (by_hour.max() - by_hour.min()).max() < 0.002, days


def test_partial_pass_through_is_learned_after_the_protection_period():
    """40 % kommen an: nie „steht“, aber das Niveau wird trotzdem gelernt."""
    price, cfg = _ramped(1, share=0.4), _edge("announced")
    before = _align(price, "2026-10-15", cfg)[1][0]
    assert (before["aligned"], before["stable"]) == (False, False)
    out, (after,) = _align(price, "2026-10-16", cfg)
    assert (after["aligned"], after["stable"]) == (True, False)
    assert after["step_eur"] == pytest.approx(-0.068, abs=0.001)
    local = out.index.tz_convert("Europe/Berlin")
    assert out.groupby(local.hour).std().max() < 1e-3


def test_late_pass_through_is_not_mistaken_for_a_stable_level():
    """Drei ruhige Tage auf dem **alten** Niveau sind kein Ende des Übergangs."""
    price = _stepped(0.0, end="2026-10-20")
    late = price.index >= pd.Timestamp("2026-10-04", tz="Europe/Berlin")
    price, cfg = price - 0.17 * late, _edge("announced")
    stable = [
        day
        for day in range(4, 13)
        if _align(price, f"2026-10-{day:02d}", cfg)[1][0]["stable"]
    ]
    assert stable == list(range(7, 13))


def test_running_pass_through_keeps_its_rows_out_of_the_curve():
    from engine.regimes import distorting_breaks, regime_breaks_utc

    cfg = _edge("announced")
    breaks = regime_breaks_utc(cfg, "E10")

    def distorting(price, day):
        origin = pd.Timestamp(day, tz="Europe/Berlin").tz_convert("UTC")
        return bool(distorting_breaks(breaks, _align(price, day, cfg)[1], origin))

    assert distorting(_ramped(7), "2026-10-06") is True
    assert distorting(_ramped(7), "2026-10-10") is False
    assert distorting(_ramped(1, share=0.4), "2026-10-15") is True
    assert distorting(_ramped(1, share=0.4), "2026-10-16") is False
    # Ein Termin, der an der Säule nicht ankommt, sperrt nur die ersten Tage.
    assert distorting(_stepped(0.0), "2026-10-03") is True
    assert distorting(_stepped(0.0), "2026-10-04") is False


def test_new_year_edge_never_resets_the_cohort():
    """01.01.2027 (+17 ct) sperrt vorübergehend, die Zählung läuft weiter."""
    from app.gate_context import _BERLIN, regime_ref_for
    from app.regimes import DEFAULT_REGIMES

    refs = {
        regime_ref_for("e10", dt.datetime(*day, 9, 0, tzinfo=_BERLIN), DEFAULT_REGIMES)[
            0
        ]
        for day in ((2026, 12, 23), (2027, 1, 1), (2027, 1, 5), (2027, 2, 1))
    }
    # Die 01.10.2026-Kante ist seit der Betreiberbestätigung vom 26.12.2026
    # in_force und damit der Regime-Bezug; das nur angekündigte
    # Rabattende zum 01.01.2027 verschiebt ihn nicht (Szenario bleibt offen,
    # Zählung läuft weiter).
    assert refs == {"2026-10-01T00:00"}


def test_alignment_waits_for_two_complete_days():
    price, cfg = _stepped(-0.13), _edge("in_force")
    flags = [
        _align(price, f"2026-10-0{day}", cfg)[1][0]["aligned"] for day in (1, 2, 3, 4)
    ]
    assert flags == [False, False, False, True]
    # Eine künftige Kante ist nicht im Fenster.
    assert _align(price, "2026-09-30", cfg)[1] == []


def test_alignment_survives_gaps_and_empty_input():
    cfg = _edge("in_force")
    price = _stepped(-0.13)
    empty, detail = _align(price.iloc[:0], "2026-10-05", cfg)
    assert empty.empty and detail == []
    _, detail = _align(price * np.nan, "2026-10-05", cfg)
    assert detail[0]["aligned"] is False and detail[0]["step_eur"] is None
    json.dumps(detail, allow_nan=False)


def test_two_edges_in_one_window_are_both_removed():
    index = _stepped(0.0).index
    second = pd.Timestamp("2026-10-10", tz="Europe/Berlin")
    price = _stepped(-0.13) + 0.13 * np.asarray(index >= second)
    cfg = Config(
        regimes=tuple(
            {"announced_local": f"{day}T00:00", "status": "in_force"}
            for day in ("2026-10-01", "2026-10-10")
        )
    )
    out, detail = _align(price, "2026-10-18", cfg)
    assert [entry["step_eur"] for entry in detail] == pytest.approx([-0.13, 0.13])
    assert out.groupby(out.index.tz_convert("Europe/Berlin").hour).std().max() < 1e-6


def _price_step(now, *, model=None, alignment=None, regimes=None):
    from app.gate_context import _BERLIN, price_step_state
    from app.regimes import DEFAULT_REGIMES

    def local(value):
        return dt.datetime.fromisoformat(value).replace(tzinfo=_BERLIN)

    return price_step_state(
        "e10",
        local(now),
        DEFAULT_REGIMES if regimes is None else regimes,
        model_origin=local(model) if model else None,
        alignment=alignment,
    )


NEW_YEAR = "2027-01-01T00:00"
SETTLED = [{"announced_local": NEW_YEAR, "aligned": True, "stable": True}]
RUNNING = [{"announced_local": NEW_YEAR, "aligned": True, "stable": False}]


@pytest.mark.parametrize(
    ("now", "alignment", "state"),
    [
        ("2026-12-30T22:00", None, None),
        ("2026-12-31T00:30", None, "blocked"),
        ("2027-01-01T10:00", None, "blocked"),
        # Zwei volle Tage reichen nie, auch wenn die Messung schon ruhig ist.
        ("2027-01-03T23:00", SETTLED, "blocked"),
        # Danach entscheidet die Messung, nicht der Kalender.
        ("2027-01-05T00:00", SETTLED, None),
        ("2027-01-05T00:00", RUNNING, "blocked"),
        ("2027-01-05T00:00", None, "blocked"),
        # Teilweitergabe: Sperre endet nach der Schutzfrist, der Hinweis bleibt.
        ("2027-01-15T23:00", RUNNING, "blocked"),
        ("2027-01-16T00:00", RUNNING, "unsettled"),
        ("2027-01-16T00:00", SETTLED, None),
        # Kante aus dem Trainingsfenster gefallen: nichts mehr zu melden.
        ("2027-03-01T00:00", [], None),
    ],
)
def test_price_step_ends_with_the_measured_step(now, alignment, state):
    """Neujahr 2027: +17 ct. „Morgen günstiger“ am 31.12. wäre falscher Rat."""
    assert _price_step(now, alignment=alignment) == state
    assert _price_step(now, alignment=alignment, regimes=()) is None


@pytest.mark.parametrize(
    ("origin", "state"),
    [("2027-01-15T23:55", "blocked"), ("2027-01-16T00:00", "unsettled")],
)
def test_price_step_waits_for_a_model_that_knows_the_new_level(origin, state):
    """Das Modell vom Vortag gilt weiter, hat die Frist aber nicht gesehen."""
    assert _price_step("2027-01-16T09:00", model=origin, alignment=RUNNING) == state


@pytest.mark.parametrize(
    ("days", "stable", "blocked", "warned"),
    [(6, False, True, False), (6, True, False, False), (20, False, False, True)],
)
def test_price_step_in_the_decision_follows_the_measurement(
    settings, days, stable, blocked, warned
):
    row = a70._evidence_row()
    origin = dt.datetime.fromisoformat(str(row["origin"]).replace("Z", "+00:00"))
    edge = (origin - dt.timedelta(days=days)).isoformat()
    row["regime_alignment"] = [
        {"announced_local": edge, "aligned": True, "stable": stable}
    ]
    settings = dataclasses.replace(
        settings,
        regimes=(
            {"announced_local": edge, "status": "announced", "announced_value": 17.0},
        ),
    )
    a70._publish(settings, row)
    body = evaluate_decide(a70._live(settings), dict(a70.CITY_PARAMS))
    assert ("price_step" in body["blocking_reasons"]) is blocked
    assert ("price_step_unsettled" in body["warnings"]) is warned


def test_price_step_reaches_the_decision(settings):
    settings = dataclasses.replace(
        settings,
        regimes=(
            {
                "announced_local": (a70.NOW + dt.timedelta(hours=10)).isoformat(),
                "status": "announced",
                "announced_value": 17.0,
            },
        ),
    )
    a70._publish(settings, a70._evidence_row())
    body = evaluate_decide(a70._live(settings), dict(a70.CITY_PARAMS))
    assert "price_step" in body["blocking_reasons"]
    assert body["decision_ready"] is False


# --- Replay: Ausfälle, die bisher als „success“ endeten --------------------------


def test_pool_that_breaks_while_submitting_loses_no_day():
    from app import replay_job

    done, calls = [], []

    def submit(pool, index, _origin):
        calls.append(index)
        if len(calls) == 2:
            raise BrokenExecutor("tot")
        future = Future()
        future.set_result("ok")
        return future

    replay_job._run_pool(
        [(1, "a"), (2, "b"), (3, "c")],
        lambda workers: _Pool(workers, {}),
        submit,
        lambda index, fold: done.append((index, fold)),
        lambda _origin, _exc: "verloren",
    )
    assert sorted(done) == [(1, "ok"), (2, "ok"), (3, "ok")]


@pytest.mark.parametrize(
    ("result", "state"),
    [
        ({"status": "ok"}, "success"),
        ({"status": "ok", "degraded": ["Archiv nicht lesbar"]}, "partial"),
        ({"status": "ok", "folds_failed": 1}, "partial"),
    ],
)
def test_degraded_replay_does_not_end_as_success(tmp_path, monkeypatch, result, state):
    monkeypatch.setattr(replay_job, "run_replay_job", lambda *_a, **_k: result)
    settings = b5._settings(tmp_path)
    replay_job.start_replay(settings, from_date="2026-07-01", wait=True)
    assert replay_job._read_job_state(settings)["state"] == state


def test_failed_calibrated_pass_and_broken_archive_are_reported(tmp_path, monkeypatch):
    """Beides zählt nicht als Tagesfehler, darf aber nicht still bleiben."""

    def fake_fold(*, origin, **_kwargs):
        return _fold(
            origin,
            evidence=_evidence(origin.date().isoformat(), b5.CTX),
            calibration_note="calibrated_pass_failed: ValueError",
            error_detail={"phase": "calibrated_pass", "type": "ValueError"},
        )

    data = pd.DataFrame(
        [{"timestamp": "2026-06-01T00:00Z", "station_id": "a", "price": 1.7}]
    )
    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr("app.replay.run_fold", fake_fold)
    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    monkeypatch.setattr(
        replay_job,
        "load_dataset",
        lambda *_a, **_k: (data, {"archive": {"error": "OSError: weg"}}),
    )
    result = replay_job.run_replay_job(
        b5._settings(tmp_path),
        from_date="2026-07-01",
        to_date="2026-07-02",
        settings_factory=b5._factory(data),
        cfg=Config(),
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert result["errors"] == []
    assert result["calibrated_errors"][0]["phase"] == "calibrated_pass"
    assert len(result["degraded"]) == 2


def test_single_failed_decisions_end_the_run_as_partial(tmp_path, monkeypatch):
    """Der Tag zählt weiter; die gescheiterte Uhrzeit steht im Bericht."""
    from app.replay import _guarded

    def broken(_when):
        raise KeyError("x")

    def fake_fold(*, origin, **_kwargs):
        return _fold(
            origin,
            evidence=_evidence(origin.date().isoformat(), b5.CTX),
            later_evidence=[_guarded(broken, origin + pd.Timedelta(hours=5))],
        )

    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr("app.replay.run_fold", fake_fold)
    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    data = pd.DataFrame(
        [{"timestamp": "2026-06-01T00:00Z", "station_id": "a", "price": 1.7}]
    )
    result = replay_job.run_replay_job(
        b5._settings(tmp_path),
        from_date="2026-07-01",
        to_date="2026-07-02",
        dataset=data,
        settings_factory=b5._factory(data),
        cfg=Config(),
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert (result["days_ok"], result["evidence_written"]) == (2, 2)
    assert result["degraded"] == ["2 Entscheidungen gescheitert"]
    first = result["decision_errors"][0]
    assert first["day"] == "2026-07-01" and first["error"].startswith("KeyError")


def test_curve_that_misses_the_holdout_is_rejected_despite_a_bad_raw_model():
    """Besser als ein sehr schlechtes Rohmodell genügt nicht als Abnahme."""
    rng = np.random.default_rng(6)
    pits, origins = _days(
        [rng.beta(1, 4, 144) for _ in range(14)]
        + [rng.beta(1, 8, 144) for _ in range(7)]
    )
    result = assess_candidate(pits, origins)
    checks = result["validation"]
    assert checks["holdout_skill_proven"] is True
    assert checks["inner_quantiles_in_band"] is False
    assert result["status"] == "rejected_validation"


def test_too_wide_raw_paths_may_be_narrowed_to_the_target():
    """Rohe Abdeckung 100 %: Die Korrektur auf 95 % ist erwünscht."""
    rng = np.random.default_rng(7)
    pits, origins = _days([rng.beta(8, 8, 144) for _ in range(21)])
    result = assess_candidate(pits, origins)
    checks = result["validation"]
    assert checks["raw_picp95"] > 0.99
    assert 0.93 <= checks["calibrated_picp95"] < 0.98
    assert result["status"] == "accepted"


def test_fit_follows_the_new_level_three_days_after_a_tax_step():
    """Mit Schritt gerechnet wie ohne Schritt, nur auf dem neuen Niveau."""
    from engine.data import PriceSeries
    from engine.models import fit, predict

    origin = pd.Timestamp("2026-10-05", tz="Europe/Berlin").tz_convert("UTC")

    def median(step: float, cfg: Config) -> tuple[pd.Series, dict]:
        price = _stepped(step)
        frame = pd.DataFrame(
            {
                "price": price,
                "price_raw": price,
                "observed_at": price.index,
                "observed": True,
                "response_observed": True,
                "status_known": True,
                "source": "influxdb",
            }
        )
        series = PriceSeries("G", "a", "Alpha", "E10", frame)
        model = fit(series, origin, dataclasses.replace(cfg, bootstrap_samples=100))
        return predict(model, hours=24, kind="profile_ar2").q50, model

    expected = median(0.0, Config())[0] - 0.13
    aligned, model = median(-0.13, _edge("announced"))
    assert model["regime_alignment"][0]["aligned"] is True
    assert np.allclose(aligned, expected, atol=0.002, equal_nan=True)
    # Einziger Unterschied: Der Kantentag (vier Tage vor dem Lauf) fehlt.
    blocks = model["residual_blocks"].copy()
    reference = median(0.0, Config())[1]["residual_blocks"]
    assert np.isnan(blocks[-4]).all() and np.isfinite(reference[-4]).any()
    blocks[-4] = reference[-4]
    assert blocks == pytest.approx(reference, abs=0.002, nan_ok=True)


def test_curve_accepted_by_the_old_rule_is_not_activated_after_the_update():
    """Alt-Artefakt auf der Platte: gültige Kurve, Abnahme ohne Skill-Nachweis."""
    rng = np.random.default_rng(7)
    pits, origins = _days([rng.beta(8, 8, 144) for _ in range(21)])
    curve = assess_candidate(pits, origins)
    assert curve["status"] == "accepted"
    modes = {"model_kind": "profile_ar2", "shared_draws": True, "day_pair": True}
    fresh = {**modes, "24h": curve}
    assert calibration_envelope(fresh, enabled=True, **modes)["status"] == "active"
    old_checks = {
        key: value
        for key, value in curve["validation"].items()
        if not key.startswith("holdout_skill")
    }
    old = {**modes, "24h": {**curve, "validation": old_checks}}
    assert (
        calibration_envelope(old, enabled=True, **modes)["status"]
        == "outdated_validation"
    )
    assert not candidate_accepted(old)


@pytest.mark.parametrize("store_fails_once", [False, True])
def test_interrupted_backfill_keeps_the_days_already_calculated(
    tmp_path, monkeypatch, store_fails_once
):
    """Belege wurden erst am Laufende gespeichert: Abbruch hieß alles verloren."""
    from app.feedback import load_store

    data = pd.DataFrame(
        [{"timestamp": "2026-06-01T00:00Z", "station_id": "a", "price": 1.7}]
    )
    calls = []

    def fake_fold(*, origin, **_kwargs):
        calls.append(origin)
        if len(calls) == 25 and not store_fails_once:
            raise KeyboardInterrupt
        return _fold(origin, evidence=_evidence(origin.date().isoformat(), b5.CTX))

    real, attempts = replay_job.record_evidence, []

    def flaky(*args, **kwargs):
        attempts.append(1)
        if store_fails_once and len(attempts) == 1:
            raise TimeoutError
        return real(*args, **kwargs)

    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    monkeypatch.setattr("app.replay.run_fold", fake_fold)
    monkeypatch.setattr(replay_job, "record_evidence", flaky)
    settings = b5._settings(tmp_path)

    def run():
        return replay_job.run_replay_job(
            settings,
            from_date="2026-07-01",
            to_date="2026-07-28",
            dataset=data,
            settings_factory=b5._factory(data),
            cfg=Config(),
            calibrate=False,
            today=dt.date(2026, 11, 29),
        )

    if store_fails_once:
        result = run()
        assert (result["evidence_written"], result["evidence_skipped"]) == (28, 0)
        days = 28
    else:
        with pytest.raises(KeyboardInterrupt):
            run()
        days = 20
    rows = load_store(settings)["replay"]["settlements"]
    assert len(rows) == len({row["id"] for row in rows}) == days
    assert rows == sorted(rows, key=lambda row: row["replay_origin"])


def _gate_rows(n: int, bias: float = 0.0, *, spread: float = 0.2, seed: int = 0):
    """Zwei Fälle je Tag über dünn besetzte Wochenstunden, wie im Betrieb."""
    rng = np.random.default_rng(seed)
    rows = []
    for index in range(n):
        p = float(np.clip(rng.normal(0.7, spread), 0.05, 0.99))
        outcome = float(rng.random() < np.clip(p + bias, 0, 1))
        rows.append(
            {
                "p": p,
                "outcome": outcome,
                "sq": (p - outcome) ** 2,
                "day": f"tag-{index // 2}",
                "cell": (int(rng.integers(24)), int(rng.integers(7))),
                "source": "live",
                "mae_ct": None,
            }
        )
    return rows


def test_skill_reference_never_sees_its_own_answer():
    """Doppelt gezogene Tage machen die Klimatologie nicht allwissend."""
    from app.feedback import _loo_reference_briers, _reference_briers

    outcomes, cells = [1.0, 0.0, 1.0], [(8, 0), (9, 0), (10, 0)]
    single = _reference_briers(outcomes, cells)
    doubled = _loo_reference_briers(outcomes * 2, cells * 2, [2] * 6)
    assert doubled == pytest.approx(single, abs=1e-4)


def test_skill_interval_surrounds_the_measured_difference():
    from app import feedback

    centred = released = by_luck = 0
    for seed in range(10):
        good = feedback._gate_stats_for_rows({}, _gate_rows(200, seed=seed))
        low, high = good["gate_skill_diff_ci"]
        centred += abs((low + high) / 2 - good["gate_skill_diff"]) < 0.015
        released += good["gate_skill_ok"]
        idle = _gate_rows(200, spread=0.0, seed=seed)
        by_luck += feedback._gate_stats_for_rows({}, idle)["gate_skill_ok"]
    # Vorher: 0 von 10 zentriert, 0 von 10 bestanden.
    assert centred == 10
    assert released >= 6
    assert by_luck == 0


@pytest.mark.parametrize("bias", [0.0, -0.09])
def test_raw_bias_does_not_reject_an_oof_accepted_early_artifact(monkeypatch, bias):
    """Raw bias remains diagnostic; it cannot revoke the accepted OOF artifact."""
    from app import feedback

    monkeypatch.setattr(feedback, "gate_provenance_complete", lambda _context: True)
    # Vollnachweis offen halten, damit nur die vorläufige Stufe zählt.
    monkeypatch.setattr(
        feedback, "_block_bootstrap_skill_ci", lambda *_a, **_k: (-0.05, 0.01)
    )
    stats = feedback._gate_stats_for_rows(
        PIT, _gate_rows(400, bias, seed=2), calibration={"status": "accepted_early"}
    )
    assert abs(stats["gate_bias"]) <= feedback.GATE_EARLY_MAX_BIAS
    assert stats["gate_bias_ok"] is (bias == 0.0)
    assert stats["calibrated_early"] is True
    assert stats["calibrated"] is False


def test_isotonic_curve_does_not_depend_on_row_order():
    from engine.conformal import isotonic_map

    p = [0.3, 0.3, 0.4, 1.0]
    curve = isotonic_map(p, [0, 1, 1, 1])
    assert curve == isotonic_map(p, [1, 0, 1, 1])
    assert curve["x"][0] == 0.3 and curve["y"][0] == 0.5


def test_backfill_before_the_first_live_price_uses_the_archive(tmp_path, monkeypatch):
    """Keine Influx-Punkte im Zeitraum sind kein Ausfall von InfluxDB."""
    import export_influx
    from app import replay_archive, replay_job

    settings = b5._settings(tmp_path)
    config = export_influx.InfluxConfig("http://influx.test", "o", "b", "t")
    monkeypatch.setattr(export_influx, "load_config", lambda *_a, **_k: config)
    monkeypatch.setattr(export_influx, "wait_until_ready", lambda *_a, **_k: None)
    monkeypatch.setattr(
        export_influx,
        "station_lookup",
        lambda *_a: {("Stadt", "s-1"): {"s-1": {"name": "S", "uuid": "s-1"}}},
    )
    monkeypatch.setattr(export_influx, "query_rows", lambda *_a, **_k: iter(()))
    polls = pd.DataFrame(
        {
            "timestamp": [pd.Timestamp("2026-07-01T08:00Z")],
            "station_id": ["s-1"],
            "price": [1.7],
            "source": ["history"],
        }
    )
    monkeypatch.setattr(
        replay_archive, "archive_polls", lambda *_a, **_k: (polls, {"polls": 1})
    )
    # Rest eines früheren Laufs über einen anderen Zeitraum: nie einlesen.
    stale = settings.runtime / "replay" / "history_e10.csv.gz"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"kaputt")
    frame, summary = replay_job.load_dataset(settings, "2026-07-01", "2026-07-03")
    assert summary["rows"] == 0
    assert frame["source"].tolist() == ["history"]

    def refused(*_args, **_kwargs):
        raise export_influx.ExportError("InfluxDB-HTTP-Fehler 401.")

    # Ein echter Zugriffsfehler bleibt ein Fehler und nennt seinen Grund.
    monkeypatch.setattr(export_influx, "query_rows", refused)
    outcome = replay_job.start_replay(
        settings, from_date="2026-07-01", to_date="2026-07-03", wait=True
    )
    assert outcome["status"] == "waiting"
    assert outcome["error_code"] == "influx_unavailable"
    assert "401" in outcome["error_detail"]


def test_seventeen_cent_ramp_blocks_day_four_until_the_level_is_aligned():
    """+17 ct über sieben Tage: am 04.01. sperrt die Kante, danach nicht.

    Die Weitergabe braucht Tage. Solange die Messung den Schritt nicht als
    stabil meldet, bleibt die Sperre — nicht einen siebten Tag lang, sondern
    bis zur Angleichung (spätestens 15 Tage nach der Kante).
    """
    running = [{"announced_local": NEW_YEAR, "aligned": True, "stable": False}]
    settled = [{"announced_local": NEW_YEAR, "aligned": True, "stable": True}]
    # Modell vom 04.01. 08:55 Ortszeit: drei volle Tage nach der Kante gesehen.
    model = "2027-01-04T08:55"
    assert _price_step("2027-01-04T09:00", model=model, alignment=running) == "blocked"
    # Dieselbe Uhrzeit, aber das Preisniveau steht: die Sperre ist weg.
    assert _price_step("2027-01-04T09:00", model=model, alignment=settled) is None
    # Ein Tag später ohne neuen Fit bleibt die Sperre bestehen.
    assert _price_step("2027-01-05T09:00", model=model, alignment=running) == "blocked"
    # Der harte Riemen ist 15 Tage, nicht 7: danach nur noch der Hinweis.
    assert (
        _price_step("2027-01-16T00:00", model="2027-01-16T00:00", alignment=running)
        == "unsettled"
    )


def test_price_step_ignores_entries_that_are_not_tax_steps():
    entry = {"announced_local": NEW_YEAR, "announced_value": 5.0}
    assert _price_step("2027-01-01T09:00", regimes=[entry]) == "blocked"
    cap = {**entry, "kind": "price_cap"}
    assert _price_step("2027-01-01T09:00", regimes=[cap]) is None


def test_cohort_without_full_provenance_gets_no_early_artifact():
    context = {**PIT, "model_contract": "unknown"}
    rows = [{"context_key": "k", "context": context} for _ in range(40)]
    assert calibration_job._early_cohort_keys(rows) == []
    rows = [{"context_key": "k", "context": PIT} for _ in range(40)]
    assert calibration_job._early_cohort_keys(rows) == ["k"]


def test_raw_overconfident_slope_does_not_hide_the_accepted_artifact(monkeypatch):
    """The raw slope stays visible, but an OOF artifact controls early visibility."""
    from app import feedback

    monkeypatch.setattr(feedback, "gate_provenance_complete", lambda _context: True)
    rng = np.random.default_rng(3)
    rows = _gate_rows(600, seed=3)
    for row in rows:
        row["p"] = float(rng.uniform(0.2, 0.98))
        truth = 0.59 + 0.65 * (row["p"] - 0.59)
        row["outcome"] = float(rng.random() < truth)
        row["sq"] = (row["p"] - row["outcome"]) ** 2
    monkeypatch.setattr(
        feedback, "_block_bootstrap_skill_ci", lambda *_a, **_k: (-0.05, 0.01)
    )
    stats = feedback._gate_stats_for_rows(
        PIT, rows, calibration={"status": "accepted_early"}
    )
    assert stats["gate_bias_ok"] is True
    assert stats["gate_skill_diff"] < 0
    assert stats["gate_reliability_slope_ci"][1] < 1
    assert stats["calibrated_early"] is True
    assert stats["calibrated"] is False


def test_alignment_never_reads_prices_after_the_origin():
    from engine.regimes import align_regime_levels

    index = pd.date_range("2026-09-20", "2026-10-10", freq="5min", tz="Europe/Berlin")
    edge = pd.Timestamp("2026-10-01", tz="Europe/Berlin")
    price = pd.Series(np.where(index < edge, 1.9, 1.75), index=index.tz_convert("UTC"))
    origin = pd.Timestamp("2026-10-05T12:00", tz="Europe/Berlin").tz_convert("UTC")
    regime = {
        "announced_local": "2026-10-01T00:00",
        "announced_value": -17.0,
        "status": "announced",
        "source": "test",
        "fuel": None,
    }
    cfg = Config(regimes=(regime,))
    later = price.copy()
    later[later.index >= origin] = 9.0
    aligned, detail = align_regime_levels(price, origin, cfg, "E10")
    changed, same = align_regime_levels(later, origin, cfg, "E10")
    assert detail[0]["aligned"] and detail == same
    assert aligned.index.equals(price.index) and changed.index.equals(price.index)
    known = price.index < origin
    assert aligned[known].equals(changed[known])
    assert np.allclose(aligned.dropna(), 1.75)
    assert aligned.isna().sum() == 288  # nur der Kantentag


def test_price_basis_switches_with_the_first_live_price(tmp_path, monkeypatch):
    def fake_fold(*, origin, **_kwargs):
        day = origin.date().isoformat()
        return _fold(origin, evidence=_evidence(day, b5.CTX))

    station = _evidence("2026-07-01", b5.CTX)["snapshot"]["station_id"]
    data = pd.DataFrame(
        [
            {"timestamp": "2026-06-01T00:00Z", "price": 1.7, "source": "history"},
            {"timestamp": "2026-07-02T00:00Z", "price": 1.7, "source": "influxdb"},
        ]
    ).assign(station_id=station)
    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr("app.replay.run_fold", fake_fold)
    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    settings = b5._settings(tmp_path)
    result = replay_job.run_replay_job(
        settings, from_date="2026-07-01", to_date="2026-07-02", dataset=data
    )
    assert result["days_archive"] == 1
    saved = load_store(settings)["replay"]["settlements"]
    assert [row["price_basis"] for row in saved] == ["archive", "live"]


@pytest.mark.parametrize(("hit", "blocked"), [(6, False), (7, True)])
def test_noon_rule_blocks_from_half_of_the_days(hit, blocked):
    from app.regime_monitor import station_blocked

    profile = {"days_with_rise": hit, "days_observed": 14}
    assert station_blocked({"law_rise_profile": profile}) is blocked
