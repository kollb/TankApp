"""0.95.0 — Entkopplung der Entscheidungswahrscheinlichkeit von den Preisbändern.

Befund (NAS-Diagnose 28.12.2026, n = 300): Die Event-P wurde aus den
Fensterminima der vollen Bootstrap-Pfade gezählt. Zentrierte Null-Median-
Störungen (``level_offsets``, ``block_residuals``) drücken das Horizont-
Minimum systematisch nach unten (Jensen: ``E[min(X+ε)] < min(E[X])``) —
``p_correct(refuel_now)`` lag ~24 pp zu niedrig, während die Bänder korrekt
waren. Der Fix trennt die Aufgaben:

* Bänder (``q025…q975``) bleiben bit-/wertgleich aus dem Vollpfad —
  inklusive ``level_offsets`` + ``block_residuals`` (PICP-Verträge).
* Die Event-P kommt aus dem Entscheidungspfad
  (``predict_decision_paths``: Punktpfad + Drift, ohne beide Streuungs-
  komponenten) und optional aus einer direkten Platt-Kalibrierung, die
  **ausschließlich** auf Zeilen früherer Tage gefittet wird.

Geprüft wird hier: die Ablation-Definition, die Bit-Invarianz des
Vollpfads, der Jensen-Schutz am synthetischen Markt, die Leck-Freiheit
des OOF-Fits, die Vertrag-/Plan-Key-Invalidierung und die Robustheit der
Kohorten-Diagnose auf alten (nur ``raw``) und neuen Einträgen.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from app.decide import _table_action
from app.decision_probability import (
    DECOUPLED_TEMPERATURE,
    DECOUPLED_TEMPERATURE_CLIP,
    DEFAULT_DECISION_PROBABILITY_MODE,
    MODE_DECOUPLED,
    MODE_PLATT,
    MODE_RAW,
    apply_platt,
    assess_platt_fit,
    build_decision_calibration,
    decision_artifact_for,
    forecast_decision_mode,
    normalize_mode,
    oof_predictions,
    resolve_decision_probability,
    validate_decision_calibration,
)
from app.feedback import REPLAY_SETTLEMENT_CONTRACT
from app.gate_context import model_contract_id
from app.pside import action_p_better
from app.decision_event import THETA_CT
from app.thresholds import DEFAULT_THRESHOLDS
from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.models import (
    Ablation,
    DECISION_ABLATION,
    fit,
    predict,
    predict_decision_paths,
)
from engine.probabilities import block_ids, block_minima


# --- Synthetischer Markt (dieselbe Idee wie tests/test_level_decoupling) ---


def _frame(
    days: int,
    level_ct: np.ndarray,
    *,
    start: str = "2026-06-01",
    amplitude: float = 0.01,
):
    """Konstantes Tagesprofil (±amplitude ct) plus vorgegebenes Tagesniveau in ct."""
    index = pd.date_range(start, periods=days * 288, freq="5min", tz="Europe/Berlin")
    hour = np.asarray(index.hour + index.minute / 60, dtype=float)
    day = np.arange(len(index)) // 288
    price = (
        1.70
        + amplitude * np.cos(hour * 2 * np.pi / 24)
        + np.asarray(level_ct, dtype=float)[day] / 100.0
    )
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": price,
            "status": "open",
            "source": "influxdb",
        }
    )


def _series(frame, cfg):
    normalized, _ = normalize_observations(frame, cfg)
    return prepare_series(normalized, cfg)[0]


@pytest.fixture
def cfg():
    return Config(
        train_days=14,
        min_train_days=7,
        min_slot_days=2,
        bootstrap_samples=300,
    )


@pytest.fixture
def noisy_model(cfg):
    """Fit auf einem Markt mit starkem, symmetrischem Tages-Niveaurauschen.

    Alternierende Tagesniveaus (±5 ct) — zentrierte Null-Median-Störung,
    wie die gemessenen ``level_offsets``/``block_residuals`` des NAS-Befunds.
    """
    levels = np.array([5.0 if day % 2 == 0 else -5.0 for day in range(20)])
    series = _series(_frame(20, levels), cfg)
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    return fit(series, origin, cfg)


def _band_width(frame) -> float:
    low = np.asarray(frame["q025"], dtype=float)
    high = np.asarray(frame["q975"], dtype=float)
    both = np.isfinite(low) & np.isfinite(high)
    return float(np.mean(high[both] - low[both]))


def _event_ps(paths, index, cfg, anchor: float) -> tuple[float | None, float | None]:
    """(p_wait, p_refuel_now) aus den 2-h-Block-Minima eines Pfadmatrizen-Laufs."""
    ids = block_ids(index, cfg.timezone, 120)
    minima = block_minima(paths, ids)
    return (
        action_p_better(minima.tolist(), 0, anchor, "wait", THETA_CT),
        action_p_better(minima.tolist(), 0, anchor, "refuel_now", THETA_CT),
    )


# --- Schritt 1: Definition und Invarianz -----------------------------------


def test_decision_ablation_locks_the_excluded_components():
    """Der Entscheidungspfad ist exakt die Kombination beider Ablations­schalter."""
    assert DECISION_ABLATION.to_dict() == {
        "level_anchor": True,
        "level_offsets": False,
        "block_residuals": False,
        "adaptive_drift": True,
        "drift_floor": True,
    }
    # Beide Einzelschalter der Diagnose bleiben einzeln schaltbar.
    assert Ablation(level_offsets=False).to_dict()["block_residuals"] is True
    assert Ablation(block_residuals=False).to_dict()["level_offsets"] is True


def test_full_path_predict_is_bit_identical_with_and_without_explicit_ablation(
    noisy_model,
):
    """Der Standardruf ``predict`` ist von der Entkopplung unberührt.

    Ohne ``ablation`` läuft exakt der produktive Vollpfad — die Preisbänder
    (und damit alle PICP-/Band-Verträge) sehen dieselben Pfade wie vor 0.95.0.
    """
    first, paths_first = predict(noisy_model, 24, return_paths=True, kind="profile_ar2")
    second, paths_second = predict(
        noisy_model,
        24,
        return_paths=True,
        kind="profile_ar2",
        ablation=Ablation(),
    )
    # NaN („nicht gestützt“) ist gleich zu behandeln — der Rest ist bitgleich.
    assert np.array_equal(
        np.asarray(paths_first), np.asarray(paths_second), equal_nan=True
    )
    for column in ("q025", "q50", "q975"):
        assert np.array_equal(
            np.asarray(first[column], dtype=float),
            np.asarray(second[column], dtype=float),
            equal_nan=True,
        )


def test_decision_paths_match_the_combined_ablation_call_and_differ_from_bands(
    noisy_model, cfg
):
    """Der Wrapper ist ein reiner Umbau — und die Bänder bleiben breiter."""
    _, full_paths = predict(noisy_model, 24, return_paths=True, kind="profile_ar2")
    _, explicit = predict(
        noisy_model,
        24,
        return_paths=True,
        kind="profile_ar2",
        ablation=DECISION_ABLATION,
    )
    decision_paths = predict_decision_paths(noisy_model, 24, kind="profile_ar2")
    assert np.array_equal(
        np.asarray(decision_paths), np.asarray(explicit), equal_nan=True
    )
    assert not np.array_equal(
        np.asarray(decision_paths), np.asarray(full_paths), equal_nan=True
    )

    full_frame, _ = predict(noisy_model, 24, return_paths=True, kind="profile_ar2")
    decision_frame, _ = predict(
        noisy_model,
        24,
        return_paths=True,
        kind="profile_ar2",
        ablation=DECISION_ABLATION,
    )
    # Bänder: volle Unsicherheit nur im Vollpfad.
    assert _band_width(decision_frame) < _band_width(full_frame)


def test_decision_bands_carry_the_uncertainty_the_decision_paths_drop(noisy_model):
    """Die ausgeschlossenen Komponenten sind im Entscheidungspfad wirklich aus."""
    _, full_paths = predict(noisy_model, 24, return_paths=True, kind="profile_ar2")
    decision_paths = predict_decision_paths(noisy_model, 24, kind="profile_ar2")
    full = np.asarray(full_paths, dtype=float)
    dec = np.asarray(decision_paths, dtype=float)
    supported = np.isfinite(full).any(axis=0)
    spread_full = float(np.nanstd(full[:, supported], axis=0).mean())
    spread_decision = float(np.nanstd(dec[:, supported], axis=0).mean())
    # Ohne Tagesniveau-Offsets und Residuenblöcke bleibt nur die (kleine)
    # median-zentrierte Drift-Störung.
    assert spread_decision < spread_full


@pytest.fixture
def rising_market_model(cfg):
    """Steigender Markt: das Fenster liegt klar über dem jetzigen Preis.

    Flaches intraday-Profil (keine cos-Delle) — der Punktpfad des
    Empfehlungsfensters liegt ~2 ct **über** dem Anker. Das ist die
    Situation des NAS-Befunds: „jetzt tanken“ ist nach dem Punktpfad
    richtig, und die symmetrische Streuung drückt die Vollpfad-Minima
    über die θ-Grenze (Jensen), die P von ``refuel_now`` mit.
    """
    levels = np.array([5.0 if day % 2 == 0 else -5.0 for day in range(20)])
    series = _series(_frame(20, levels, amplitude=0.0), cfg)
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    return fit(series, origin, cfg)


def test_jensen_bias_is_gone_for_the_decision_probability(rising_market_model, cfg):
    """Symmetrische Null-Median-Störung (±9 ct) drückt nur noch die Vollpfad-P.

    Synthetisches Äquivalent zum NAS-Befund („level_offsets bis ±9 ct/L“):
    Die Tagesniveau-Offsets werden deterministisch auf eine **zentrierte
    Null-Median-Verteilung** gesetzt (halb +9 ct, halb −9 ct). Dieselbe
    Zählregel (θ = 1 ct), dieselben Blöcke — der Vollpfad macht „warten“
    künstlich attraktiv und ``refuel_now`` zu unsicher, der
    Entscheidungspfad zählt weiter die Wahrheit des Punktpfads.
    """
    model = rising_market_model
    offsets = model["market_drift"]["level_offsets_eur"]["profile_ar2"]
    assert len(offsets) >= 8
    half = len(offsets) // 2
    model["market_drift"]["level_offsets_eur"]["profile_ar2"] = [0.09] * half + [
        -0.09
    ] * (len(offsets) - half)
    frame, full_paths = predict(model, 24, return_paths=True, kind="profile_ar2")
    decision_paths = predict_decision_paths(model, 24, kind="profile_ar2")
    index = frame.index
    # Anker 2 ct unter der Punktpfad-Ebene des Empfehlungsfensters: Die
    # entkoppelten Minima liegen oberhalb von Anker + θ — „jetzt tanken“
    # ist nach dem Punktpfad richtig, „warten“ falsch. Genau dort hat der
    # NAS-Befund die ~24 pp-Lücke gemessen.
    ids_probe = block_ids(index, cfg.timezone, 120)
    probe = block_minima(decision_paths, ids_probe)
    finite_probe = probe[:, 0][np.isfinite(probe[:, 0])]
    anchor = round(float(np.median(finite_probe)) - 0.02, 3)
    assert anchor > 1.0  # ein echter Preis, kein Degenerat

    p_wait_full, p_now_full = _event_ps(full_paths, index, cfg, anchor)
    p_wait_dec, p_now_dec = _event_ps(decision_paths, index, cfg, anchor)
    assert p_wait_full is not None and p_now_full is not None
    assert p_wait_dec is not None and p_now_dec is not None
    # Jensen: die gestörten Minima sind stochastisch niedriger —
    # der Vollpfad überschätzt „warten“ und unterschätzt „jetzt tanken“.
    assert p_wait_full > p_wait_dec
    assert p_now_full < p_now_dec
    # Und der Effekt ist groß genug, um die ~24 pp-Klasse zu zeigen:
    assert (p_wait_full - p_wait_dec) > 0.02
    assert (p_now_dec - p_now_full) > 0.02


# --- Platt-Kalibrierung: Domäne, Fallbacks, kein Leck -----------------------


def _calibration_rows(
    seed: int = 7,
    days: int = 20,
    rows_per_day: int = 3,
    start: str = "2026-10-01",
):
    """Flache Reliability (echte Trefferquote ~0.8 egal welche p) wie im Befund."""
    rng = np.random.default_rng(seed)
    rows = []
    start_date = dt.date.fromisoformat(start)
    for day_index in range(days):
        day = (start_date + dt.timedelta(days=day_index)).isoformat()
        for row_index in range(rows_per_day):
            p = float(rng.uniform(0.30, 0.90))
            rows.append(
                {
                    "day": day,
                    "p": p,
                    # Die entkoppelte P ist die Domäne des Live-Kalibrators
                    # und damit auch die des Labor-OOF.
                    "decision_probability_decoupled": p,
                    "y": 1.0 if rng.uniform() < 0.8 else 0.0,
                    "decision_saving_ct": float(rng.uniform(-4.0, 6.0)),
                    "hour": float(rng.integers(6, 20)),
                }
            )
    return rows


def test_normalize_and_contract_mode_fallbacks():
    assert normalize_mode(None) == MODE_RAW
    assert normalize_mode("Platt_Logistic") == MODE_PLATT
    assert normalize_mode("murks") == MODE_RAW
    assert forecast_decision_mode({}) == MODE_RAW
    assert forecast_decision_mode({"decision_probability_mode": "decoupled"}) == (
        MODE_DECOUPLED
    )


def test_resolve_keeps_raw_decoupled_and_calibrated_strictly_separate():
    # Zwei-Parameter-Platt (Schema 2): genau die Domäne, die auch das
    # Labor-OOF fittet.
    artifact = {
        "schema_version": 2,
        "coefficients": {"intercept": 1.2, "logit_p": 0.9},
        "n_days": 20,
        "n_train": 60,
        "trained_through_day": "2026-12-20",
        "base_rate": 0.8,
    }
    # raw: exakt die historische Zahl, keine Kalibrierung.
    raw = resolve_decision_probability(
        requested_mode=MODE_RAW, p_raw=0.61, p_decoupled=0.83, artifact=artifact
    )
    assert raw["mode"] == MODE_RAW and raw["p"] == 0.61
    assert raw["p_decoupled_raw"] == 0.83 and raw["p_calibrated"] is None
    # decoupled: die temperatur-gedämpfte Pfad-Zählung (Prior gegen die
    # Überconfidence des varianz-reduzierten Entscheidungspfads), das
    # Artefakt bleibt unbenutzt; die rohe Zählung bleibt nachvollziehbar.
    dec = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.61, p_decoupled=0.83, artifact=artifact
    )
    assert dec["mode"] == MODE_DECOUPLED
    assert dec["p"] == pytest.approx(0.6884, abs=0.001)
    assert dec["p_decoupled_raw"] == 0.83
    assert dec["fallback_reason"] is None
    # platt: kalibriert, alle Komponenten getrennt nachvollziehbar.
    platt = resolve_decision_probability(
        requested_mode=MODE_PLATT,
        p_raw=0.61,
        p_decoupled=0.83,
        artifact=artifact,
    )
    assert platt["mode"] == MODE_PLATT
    assert platt["p"] == platt["p_calibrated"]
    assert platt["p_raw"] == 0.61 and platt["p_decoupled_raw"] == 0.83
    # Fallback 1: kein entkoppelter Wert → ehrlich zurück auf raw.
    fallback_dec = resolve_decision_probability(
        requested_mode=MODE_PLATT, p_raw=0.61, p_decoupled=None, artifact=artifact
    )
    assert fallback_dec["mode"] == MODE_RAW
    assert fallback_dec["p"] == 0.61
    assert fallback_dec["fallback_reason"] == "decoupled_unavailable"
    # Fallback 2: Artefakt unbrauchbar → decoupled (temperatur-gedämpft),
    # nie still raw.
    fallback_platt = resolve_decision_probability(
        requested_mode=MODE_PLATT, p_raw=0.61, p_decoupled=0.83, artifact=None
    )
    assert fallback_platt["mode"] == MODE_DECOUPLED
    assert fallback_platt["p"] == pytest.approx(0.6884, abs=0.001)
    assert fallback_platt["p_decoupled_raw"] == 0.83
    assert fallback_platt["fallback_reason"] == "calibration_unavailable"


def test_platt_collapses_flat_reliability_to_the_base_rate():
    """Synthetischer Jensen-Nachweis auf Zeilenebene: flache Bins → Basisrate.

    Die echten Trefferquote liegt bei ~0,8 unabhängig von der Vorhersage
    (NAS: 77,8–79,6 % in allen Bins). Der Fit muss das lernen und die
    Bias von ~-0,2 auf ~0 bringen — ohne zukünftige Tage zu sehen.
    """
    rows = _calibration_rows()
    artifact, reason = build_decision_calibration(
        rows,
        before_day="2026-10-21",
        identity={
            "fuel": "e10",
            "base_model_contract": "x",
            "calibration_mode": "raw",
            "decision_contract": "d",
            "regime_ref": None,
        },
    )
    assert artifact is not None, reason
    assert artifact["trained_through_day"] == "2026-10-20"
    assert artifact["n_days"] == 20

    holdout = _calibration_rows(seed=99)
    raw_bias = sum(row["y"] - row["p"] for row in holdout) / len(holdout)
    calibrated = [apply_platt(artifact, row["p"]) for row in holdout]
    calibrated_bias = sum(
        row["y"] - value for row, value in zip(holdout, calibrated)
    ) / len(holdout)
    assert abs(calibrated_bias) < abs(raw_bias)
    assert abs(calibrated_bias) < 0.05
    # Ungültiges p ist „keine Aussage“, nicht 0.
    assert apply_platt(artifact, None) is None
    assert apply_platt({"coefficients": {"logit_p": 1.0}}, 0.5) is None


def test_build_refuses_small_or_degenerate_histories():
    rows = _calibration_rows(days=8)
    artifact, reason = build_decision_calibration(
        rows, before_day="2026-10-30", identity={}
    )
    assert artifact is None and reason == "insufficient_prior_days"
    rows = _calibration_rows(days=20)
    artifact, reason = build_decision_calibration(
        rows, before_day="2026-10-09", identity={}
    )
    assert artifact is None and reason == "insufficient_prior_days"
    one_class = [
        {"day": f"2026-10-{day:02d}", "p": 0.5, "y": 1.0, "hour": 12.0}
        for day in range(1, 21)
    ]
    artifact, reason = build_decision_calibration(
        one_class, before_day="2026-10-21", identity={}
    )
    assert artifact is None and reason == "insufficient_classes"
    assert assess_platt_fit([]) == (None, "insufficient_prior_days")


def test_oof_fit_never_sees_future_days():
    """Zukünftige Tage dürfen die Parameter eines früheren Tages nicht ändern.

    Strenger Test: Die OOF-Vorhersagen für die frühen Tage sind bitgleich,
    ob die Zeilen der späteren Tage im Eingabestapel stehen oder nicht.
    """
    rows = _calibration_rows(days=24)
    early = [row for row in rows if row["day"] < "2026-10-15"]
    with_future = oof_predictions(
        early + _calibration_rows(seed=123, days=40, start="2026-10-20")
    )
    without_future = oof_predictions(early)
    assert [row for row in with_future if row["day"] < "2026-10-15"] == without_future
    # Und die Vorhersage für einen Tag nutzt nur die Tage davor.
    days_predicted = {row["day"] for row in without_future}
    assert days_predicted and max(days_predicted) <= "2026-10-14"


def test_validation_rejects_foreign_or_future_artifacts():
    rows = _calibration_rows()
    artifact, reason = build_decision_calibration(
        rows,
        before_day="2026-10-21",
        identity={
            "fuel": "e10",
            "base_model_contract": "profile_ar2+day_pair=1",
            "calibration_mode": "raw",
            "decision_contract": "decision-v2-sliding-60m",
            "regime_ref": None,
        },
    )
    assert artifact is not None, reason
    identity = artifact["calibration_identity"]
    assert validate_decision_calibration(artifact, identity=identity)
    assert not validate_decision_calibration(
        artifact, identity="e10|other|raw|decision-v2-sliding-60m|none"
    )
    assert not validate_decision_calibration(
        artifact, identity=identity, before_day="2026-10-20"
    )
    assert validate_decision_calibration(
        artifact, identity=identity, before_day="2026-10-21"
    )
    assert not validate_decision_calibration(None)
    assert not validate_decision_calibration({"coefficients": {"intercept": 1.0}})


def test_resolve_prefers_valid_artifact_and_falls_back_cleanly():
    rows = _calibration_rows()
    artifact, reason = build_decision_calibration(
        rows,
        before_day="2026-10-21",
        identity={
            "fuel": "e10",
            "base_model_contract": "c",
            "calibration_mode": "raw",
            "decision_contract": "d",
            "regime_ref": None,
        },
    )
    assert artifact is not None, reason
    assert DEFAULT_DECISION_PROBABILITY_MODE == MODE_PLATT
    resolved = resolve_decision_probability(
        requested_mode=MODE_PLATT,
        p_raw=0.5,
        p_decoupled=0.7,
        artifact=artifact,
    )
    assert resolved["mode"] == MODE_PLATT


# --- Entscheidungspfad-Artefakt der Veröffentlichung ------------------------


def test_decision_draws_artifact_is_compact_and_sliding_capable(noisy_model, cfg):
    """Band-Payloads bleiben draußen; das Sliding-Minima-Feld bleibt drin."""
    frame, paths = predict(noisy_model, 24, return_paths=True, kind="profile_ar2")
    decision_paths = predict_decision_paths(noisy_model, 24, kind="profile_ar2")
    from app.model_jobs import _draws

    full = _draws(frame.index, paths, cfg, shared=True, sliding=True)
    decision = _draws(
        frame.index, decision_paths, cfg, shared=True, sliding=True, decision=True
    )
    assert decision["decision"] is True and "decision" not in full
    for key in ("quantile_25", "quantile_50", "sliding_q25", "sliding_q50"):
        assert key not in decision and key in full
    for key in ("n", "blocks", "minima", "nowcast", "suffix_minima", "shared"):
        assert key in decision
    assert isinstance(decision.get("sliding"), dict)
    assert decision["sliding"]["rows"] == decision["n"]
    # Kompakt: das Entscheidungspfad-Artefakt bleibt deutlich unter dem
    # Band-Artefakt (O22-Budget muss unangetastet bleiben).
    assert len(json.dumps(decision)) < len(json.dumps(full))


# --- Verträge: Modellvertrag, Plan-Key, Publikationsfelder ------------------


def _contract_row(**overrides):
    row = {
        "model_kind": "profile_ar2",
        "day_pair": True,
        "shared_draws": True,
        "bootstrap_mode": "default",
        "level_anchor": "adaptive",
        "draws_24h": {"shared": True, "sliding": {"version": 1}},
    }
    row.update(overrides)
    return row


def test_model_contract_carries_the_decision_mode_and_old_rows_keep_their_id():
    base = model_contract_id(_contract_row())
    assert "+decision_probability=" not in base
    # Altbestand (Feld fehlt): historische ID — keine Umdeutung.
    assert model_contract_id(_contract_row()) == base
    # Explizit raw: auch ohne Suffix (identisches Verhalten zum Altbestand).
    assert model_contract_id(_contract_row(decision_probability_mode="raw")) == base
    dec = model_contract_id(_contract_row(decision_probability_mode="decoupled"))
    platt = model_contract_id(_contract_row(decision_probability_mode="platt_logistic"))
    assert dec == f"{base}+decision_probability=decoupled"
    assert platt == f"{base}+decision_probability=platt_logistic"
    assert len({base, dec, platt}) == 3


def test_plan_key_changes_with_the_decision_mode(monkeypatch, tmp_path):
    from app.config import Settings
    from app.replay_job import compute_plan_key

    polling = tmp_path / "polling.json"
    polling.write_text(json.dumps({"sets": {}}))
    settings = Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
    )
    key = compute_plan_key(settings, "2026-10-01", "2026-10-20", "e10")
    import app.refresh as refresh_module

    monkeypatch.setattr(refresh_module, "DECISION_PROBABILITY_PRODUCT_MODE", "raw")
    changed = compute_plan_key(settings, "2026-10-01", "2026-10-20", "e10")
    assert changed != key
    monkeypatch.setattr(
        refresh_module, "DECISION_PROBABILITY_PRODUCT_MODE", "decoupled"
    )
    assert compute_plan_key(settings, "2026-10-01", "2026-10-20", "e10") not in (
        key,
        changed,
    )


def test_publication_fields_fall_back_honestly(tmp_path):
    """Ohne Entscheidungspfad-Artefakt bleibt die Zeile ehrlich ``raw``."""
    import app.refresh as refresh_module

    cfg = Config()
    origin = pd.Timestamp("2026-12-28 10:00", tz="UTC")
    row = _contract_row()
    row["draws_24h"] = {"shared": True, "sliding": {"version": 1}}
    fields = refresh_module.decision_probability_fields(
        row,
        fuel="e10",
        cfg=cfg,
        origin=origin,
        settings=None,
        decision_draws=None,
    )
    assert fields["decision_probability_mode"] == MODE_RAW
    assert fields["decision_calibration_skip"] == "decision_path_unavailable"
    assert fields["decision_calibration"] is None
    # Die Bänder der Zeile bleiben unangetastet.
    assert row["draws_24h"] == {"shared": True, "sliding": {"version": 1}}

    decision_draws = {"n": 4, "minima": [[1.8, 1.75]], "blocks": []}
    fields = refresh_module.decision_probability_fields(
        row,
        fuel="e10",
        cfg=cfg,
        origin=origin,
        settings=_decide_settings(tmp_path),
        decision_draws=decision_draws,
    )
    assert fields["decision_probability_mode"] == MODE_DECOUPLED
    assert fields["decision_calibration_skip"] == "insufficient_prior_days"
    assert fields["decision_calibration_before_day"] == "2026-12-28"
    assert fields["decision_draws_24h"] is decision_draws


def test_rejected_artifact_names_its_reason(tmp_path, monkeypatch):
    """Auch der verworfene Fit bekommt einen Grund — kein stiller Moduswechsel."""
    import app.decision_probability as probability
    import app.refresh as refresh_module

    monkeypatch.setattr(
        probability,
        "build_decision_calibration",
        lambda *args, **kwargs: ({"schema_version": 2}, None),
    )
    monkeypatch.setattr(
        probability, "validate_decision_calibration", lambda *args, **kwargs: False
    )
    fields = refresh_module.decision_probability_fields(
        _contract_row(),
        fuel="e10",
        cfg=Config(),
        origin=pd.Timestamp("2026-12-28 10:00", tz="UTC"),
        settings=_decide_settings(tmp_path),
        decision_draws={"n": 4, "minima": [[1.8, 1.75]], "blocks": []},
    )
    assert fields["decision_probability_mode"] == MODE_DECOUPLED
    assert fields["decision_calibration"] is None
    assert fields["decision_calibration_skip"] == "artifact_rejected"


def test_decision_artifact_for_requires_same_cohort_and_prior_days(tmp_path):
    """Fremde Kohorte oder zukünftiger Trainingstag → ehrlich ``decoupled``."""
    rows = _calibration_rows()
    artifact, reason = build_decision_calibration(
        rows,
        before_day="2026-10-21",
        identity={
            "fuel": "e10",
            "base_model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=adaptive",
            "calibration_mode": "raw",
            "decision_contract": "decision-v2-sliding-60m",
            "regime_ref": None,
        },
    )
    assert artifact is not None, reason
    row = _contract_row(
        decision_probability_mode=MODE_PLATT,
        decision_calibration=artifact,
        decision_calibration_before_day="2026-10-21",
        decision_regime_ref=None,
    )
    resolved, mode = decision_artifact_for(row, "e10", decision_day="2026-10-21")
    assert mode == MODE_PLATT and resolved is artifact
    # Einen Tag **vor** dem Trainingsschluss als Entscheidungstag: Die Kurve
    # wäre Zukunftswissen → abgelehnt.
    _resolved, mode = decision_artifact_for(row, "e10", decision_day="2026-10-20")
    assert mode == MODE_DECOUPLED
    # Ohne Emit-Tag (Alter Pfad): keine belegte Kalibrierung.
    _resolved, mode = decision_artifact_for(row, "e10", decision_day=None)
    assert mode == MODE_DECOUPLED
    # Alte Veröffentlichung (kein Modus-Feld): historisch raw.
    _resolved, mode = decision_artifact_for(
        _contract_row(), "e10", decision_day="2026-10-21"
    )
    assert mode == MODE_RAW


# --- Live-Pfad: decide/End-to-End und Ledger -------------------------------

UID = "00000000-0000-0000-0000-000000000001"
NOW = dt.datetime(2026, 12, 28, 9, 0, tzinfo=dt.timezone.utc)  # 10:00 Berlin

POINTS = [
    {
        "timestamp": f"2026-12-28T{hour:02d}:00:00+01:00",
        "q50": 1.85 + 0.01 * (hour - 10),
    }
    for hour in range(10, 15)
]
BLOCKS = [
    {"start": "2026-12-28T09:00:00+00:00", "end": "2026-12-28T11:00:00+00:00"},
    {"start": "2026-12-28T11:00:00+00:00", "end": "2026-12-28T13:00:00+00:00"},
    {"start": "2026-12-28T13:00:00+00:00", "end": "2026-12-28T15:00:00+00:00"},
]
MINIMA_FULL = [[1.86, 1.88, 1.90], [1.85, 1.87, 1.89], [1.87, 1.89, 1.91]]
# Entkoppelt: dieselbe Struktur, aber die Minima sind **höher** (keine
# Jensen-Störung im Weg) — für „jetzt tanken“ zählt das mehr Treffer.
MINIMA_DEC = [[1.87, 1.89, 1.91], [1.86, 1.88, 1.90], [1.88, 1.90, 1.92]]


def _decide_settings(tmp_path: Path):
    from app.config import Settings

    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "batch": [UID],
                        "stations": [{"uuid": UID, "name": "Station Alpha"}],
                    }
                }
            }
        )
    )
    env = tmp_path / "influx.env"
    env.write_text(
        "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\n"
        "TANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=dummy\n"
    )
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<html>test</html>")
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=env,
        netrc=tmp_path / "netrc",
        static=static,
    )


def _decide_row(**overrides):
    row = {
        "station_id": UID,
        "city": "Frankfurt",
        "fuel": "e10",
        "origin": NOW.isoformat(),
        "points": POINTS,
        "model_kind": "profile_ar2",
        "day_pair": True,
        "shared_draws": True,
        "level_anchor": "adaptive",
        "bootstrap_mode": "default",
        "draws_24h": {
            "n": 3,
            "block_minutes": 120,
            "blocks": BLOCKS,
            "minima": MINIMA_FULL,
            "nowcast": [1.85, 1.86, 1.87],
            "shared": True,
        },
        "rolling_picp_7d": {
            "current": {"badge": "green", "picp_pct": 95.0, "points": 144, "n_days": 7}
        },
        "stale_data_at_origin": False,
        "calibrated": False,
        "calibration": None,
        "law_rise_outside_noon": 0,
    }
    row.update(overrides)
    return row


def _decide_live(settings):
    from app.data import LiveData

    def query(cfg, flux):
        return [
            {
                "_time": (NOW - dt.timedelta(minutes=5)).isoformat(),
                "city": "Frankfurt",
                "station_id": UID,
                "station": "Station Alpha",
                "status": "open",
                "e10": "1.859",
            }
        ]

    return LiveData(settings, query=query, clock=lambda: NOW)


def _publish(settings, row):
    path = settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"published_at": NOW.isoformat(), "forecasts": [row]}),
        encoding="utf-8",
    )


def _decide(settings, *, snapshots: list[dict[str, Any]] | None = None):
    from app.decide import evaluate_decide

    def _hook(_store: dict[str, Any], episode: dict[str, Any]) -> None:
        # Dieselbe Konvention wie der Replay-Hook: Der Snapshot selbst wird
        # festgehalten, nicht der Store (Retention archiviert aus dem Dict).
        snap = (episode or {}).get("last_snapshot")
        if isinstance(snap, dict):
            snapshots.append(snap)

    return evaluate_decide(
        _decide_live(settings),
        {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": UID},
        on_snapshot=_hook if snapshots is not None else None,
    )


def test_decide_raw_publication_keeps_the_historical_event_p(tmp_path):
    """Alt-Veröffentlichung (ohne Entscheidungsfelder): exakt das alte Verhalten."""
    settings = _decide_settings(tmp_path)
    _publish(settings, _decide_row())
    body = _decide(settings)
    decision_p = body["primary"]["decision_p"]
    assert decision_p["mode"] == MODE_RAW
    assert decision_p["requested_mode"] == MODE_RAW
    assert decision_p["fallback_reason"] is None
    # Die angezeigte P ist die historische Vollpfad-P (bitgleich dem alten Wert).
    action = body["primary"]["action"]
    if action in ("wait", "refuel_now"):
        expected = action_p_better(MINIMA_FULL, 0, 1.859, action, THETA_CT)
        assert body["primary"]["p_correct"] == expected
        assert decision_p["p"] == expected


def test_decide_decoupled_publication_counts_the_decision_path(tmp_path):
    """Entkoppelte Veröffentlichung: die P zählt den Entscheidungspfad."""
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row(
            decision_probability_mode=MODE_DECOUPLED,
            decision_draws_24h={
                "n": 3,
                "block_minutes": 120,
                "blocks": BLOCKS,
                "minima": MINIMA_DEC,
                "nowcast": [1.85, 1.86, 1.87],
                "shared": True,
                "decision": True,
            },
        ),
    )
    body = _decide(settings)
    decision_p = body["primary"]["decision_p"]
    assert decision_p["requested_mode"] == MODE_DECOUPLED
    assert decision_p["mode"] == MODE_DECOUPLED
    action = body["primary"]["action"]
    if action in ("wait", "refuel_now"):
        expected_dec = action_p_better(MINIMA_DEC, 0, 1.859, action, THETA_CT)
        expected_full = action_p_better(MINIMA_FULL, 0, 1.859, action, THETA_CT)
        # Die effektive P ist die temperatur-gedämpfte Pfad-Zählung
        # (Log-Odds / DECOUPLED_TEMPERATURE); die rohe Zählung bleibt
        # getrennt nachvollziehbar und ist die Platt-Fit-Domäne.
        clipped = min(
            1.0 - DECOUPLED_TEMPERATURE_CLIP,
            max(DECOUPLED_TEMPERATURE_CLIP, expected_dec),
        )
        logit = math.log(clipped / (1.0 - clipped)) / DECOUPLED_TEMPERATURE
        expected_shrunk = round(1.0 / (1.0 + math.exp(-logit)), 4)
        assert body["primary"]["p_correct"] == expected_shrunk
        assert decision_p["p"] == expected_shrunk
        assert decision_p["p_raw"] == expected_full
        assert decision_p["p_decoupled_raw"] == expected_dec


def test_decide_platt_publication_calibrates_and_records_all_components(tmp_path):
    """Platt-Veröffentlichung: kalibrierte P, Rohwerte bleiben nachvollziehbar."""
    from app.gate_context import decision_contract_id, forecast_calibration_mode

    row = _decide_row()
    rows = _calibration_rows(days=20)
    artifact, reason = build_decision_calibration(
        rows,
        before_day="2026-12-28",
        identity={
            "fuel": "e10",
            "base_model_contract": model_contract_id(row),
            "calibration_mode": forecast_calibration_mode(row),
            "decision_contract": decision_contract_id(row),
            "regime_ref": None,
        },
    )
    assert artifact is not None, reason
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row(
            decision_probability_mode=MODE_PLATT,
            decision_calibration=artifact,
            decision_calibration_before_day="2026-12-28",
            decision_regime_ref=None,
            decision_draws_24h={
                "n": 3,
                "block_minutes": 120,
                "blocks": BLOCKS,
                "minima": MINIMA_DEC,
                "nowcast": [1.85, 1.86, 1.87],
                "shared": True,
                "decision": True,
            },
        ),
    )
    body = _decide(settings)
    decision_p = body["primary"]["decision_p"]
    assert decision_p["requested_mode"] == MODE_PLATT
    assert decision_p["mode"] == MODE_PLATT
    action = body["primary"]["action"]
    if action in ("wait", "refuel_now"):
        dec = action_p_better(MINIMA_DEC, 0, 1.859, action, THETA_CT)
        calibrated = apply_platt(artifact, dec)
        assert decision_p["p"] == calibrated
        assert body["primary"]["p_correct"] == calibrated
        assert decision_p["p_decoupled_raw"] == dec
        # Der Snapshot im Ledger trägt alle Komponenten getrennt.
        store = json.loads(
            (settings.runtime / "feedback" / "store.json").read_text(encoding="utf-8")
        )
        snaps = [snap for episode in store["episodes"] for snap in episode["snapshots"]]
        assert snaps, "Snapshot fehlt im Ledger"
        snap = snaps[-1]
        assert snap["decision_probability_mode"] == MODE_PLATT
        assert snap["decision_probability_calibrated"] == calibrated
        assert snap["decision_probability_decoupled"] == dec
        assert snap["decision_probability_raw"] == decision_p["p_raw"]
        assert snap["decision_saving_ct"] is not None


# --- 0.95.2 — Aktionswahl und gemeldete P aus **einer** Verteilung ----------


def _block_minima(block0: list[float]) -> list[list[float]]:
    """Draw-Matrix; Block 0 trägt die Konstruktion, Block 1/2 sind konstant."""
    return [[value, 1.90, 1.92] for value in block0]


def _draws_payload(block0: list[float], *, decision: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "n": len(block0),
        "block_minutes": 120,
        "blocks": BLOCKS,
        "minima": _block_minima(block0),
        "nowcast": [1.85] * len(block0),
        "shared": True,
    }
    if decision:
        payload["decision"] = True
    return payload


def _decide_row_p(*, mode: str, full: list[float], decision: list[float]):
    """Decide-Zeile mit getrennten Vollpfad-/Entscheidungspfad-Minima."""
    return _decide_row(
        decision_probability_mode=mode,
        decision_draws_24h=_draws_payload(decision, decision=True) if decision else {},
        draws_24h=_draws_payload(full, decision=False),
    )


# Block 0: 10 Draws, Median 1.80 → €-Seite (Medianersparnis 2.36 €) wertgleich.
BLOCK0_CLEAN = [1.78, 1.79, 1.79, 1.80, 1.80, 1.80, 1.80, 1.81, 1.81, 1.82]
# Reine Null-Median-Störung: gleicher Median, aber 5 von 10 Pfaden verfehlen
# das Warte-Ereignis — die Vollpfad-Zählung kippt in die Grauzone (0.5).
BLOCK0_NOISY = [1.70, 1.72, 1.73, 1.74, 1.75, 1.85, 1.87, 1.88, 1.90, 1.92]
# Entscheidungspfad: einstimmiger Warte-Treffer (p_wait = 1.0) bzw. 30 %.
BLOCK0_DECISION_HIT = [1.80] * 10
BLOCK0_DECISION_LOW = [1.80] * 3 + [1.86] * 7
# Entscheidungspfad: exakt die Grauzone (5 von 10 Treffern = 0.5).
BLOCK0_DECISION_GRAY = [1.80] * 5 + [1.86] * 5


def test_decide_action_gate_counts_the_decision_path_not_the_full_path(tmp_path):
    """0.95.2-Bugfix: Tabelle/Hysterese zählen denselben Pfad wie die Publikation.

    Vor dem Fix steuerte ``rec_draw_view`` (Vollpfad, Jensen-Bias) die
    Aktionswahl, während die Anzeige die entkoppelte P zeigte: Eine reine
    Null-Median-Störung im Vollpfad kippte die Aktion in die Grauzone, ohne
    dass sich an der gemeldeten P etwas änderte. Jetzt zählt die Tabelle die
    Entscheidungspfad-Minima — dieselbe Verteilung, aus der
    ``resolve_decision_probability`` die publizierte P zählt (die gemeldete
    P ist deren Temperatur-Abbildung). Die Störung ändert die Aktionswahl
    nicht mehr; Preisbänder-/Band-Seite bleiben im Vollpfad.
    """
    full_clean_p = action_p_better(
        _block_minima(BLOCK0_CLEAN), 0, 1.859, "wait", THETA_CT
    )
    full_noisy_p = action_p_better(
        _block_minima(BLOCK0_NOISY), 0, 1.859, "wait", THETA_CT
    )
    # Präcondition: Null-Median-Störung — dieselbe €-Seite, kippende
    # Vollpfad-Zählung (Grauzone 0.4–0.6).
    assert (full_clean_p, full_noisy_p) == (1.0, 0.5)
    gray_action = _table_action(
        1.859, 1.85, 2.36, None, full_noisy_p, DEFAULT_THRESHOLDS, None
    )
    assert gray_action[0] == "no_advice" and gray_action[3] == "gray_zone"

    snaps_clean: list[dict[str, Any]] = []
    settings_clean = _decide_settings(tmp_path)
    _publish(
        settings_clean,
        _decide_row_p(
            mode=MODE_DECOUPLED, full=BLOCK0_CLEAN, decision=BLOCK0_DECISION_HIT
        ),
    )
    body_clean = _decide(settings_clean, snapshots=snaps_clean)

    snaps_noisy: list[dict[str, Any]] = []
    (tmp_path / "noisy").mkdir()
    settings_noisy = _decide_settings(tmp_path / "noisy")
    _publish(
        settings_noisy,
        _decide_row_p(
            mode=MODE_DECOUPLED, full=BLOCK0_NOISY, decision=BLOCK0_DECISION_HIT
        ),
    )
    body_noisy = _decide(settings_noisy, snapshots=snaps_noisy)

    assert snaps_clean and snaps_noisy, "Snapshot fehlt im Ledger"
    # Die Störung ändert die Aktionswahl nicht mehr: Tabelle und Hysterese
    # zählen den Entscheidungspfad (p_wait = 1.0), nicht den gestörten
    # Vollpfad (p_wait = 0.5 → vor dem Fix Grauzone „no_advice“).
    assert snaps_clean[0]["action"] == snaps_noisy[0]["action"] == "wait"
    for body, snaps in ((body_clean, snaps_clean), (body_noisy, snaps_noisy)):
        decision_p = body["primary"]["decision_p"]
        assert decision_p["mode"] == MODE_DECOUPLED
        # Aktionswahl und gemeldete P stammen aus derselben Verteilung: Die
        # rohe Pfad-Zählung (1.0) ist zugleich die Gate-Eingabe, die
        # publizierte P deren Temperatur-Abbildung.
        assert decision_p["p_decoupled_raw"] == 1.0
        assert (
            decision_p["p"]
            == resolve_decision_probability(
                requested_mode=MODE_DECOUPLED, p_raw=None, p_decoupled=1.0
            )["p"]
        )
        assert snaps[0]["decision_probability_decoupled"] == 1.0
        assert snaps[0]["p_besser"] == decision_p["p"]
    # Die rohe Vollpfad-Komponente bleibt getrennt nachvollziehbar (0.95.0).
    assert body_clean["primary"]["decision_p"]["p_raw"] == full_clean_p
    assert body_noisy["primary"]["decision_p"]["p_raw"] == full_noisy_p

    # Null-Median-Eigenschaft: die €-Seite (Medianersparnis) bleibt
    # wertgleich; Preisbänder/q50 unverändert.
    assert (
        body_clean["primary"]["expected_saving_eur"]
        == body_noisy["primary"]["expected_saving_eur"]
        == 2.36
    )
    assert (
        body_clean["windows_today"][0]["expected_price"]
        == body_noisy["windows_today"][0]["expected_price"]
    )
    assert (
        body_clean["windows_today"][0]["expected_min_price"]
        == body_noisy["windows_today"][0]["expected_min_price"]
        == 1.80
    )
    # Band-/Risiko-Seite trägt weiter die volle Vollpfad-Unsicherheit:
    # Fenster-P (F3-Anzeige) und Worst-Case-Risiko folgen der Störung.
    assert (
        body_clean["windows_today"][0]["p_raw"]
        != body_noisy["windows_today"][0]["p_raw"]
    )
    assert (
        body_clean["decision_policy"]["risk"]["worst_case_saving_eur"]
        != body_noisy["decision_policy"]["risk"]["worst_case_saving_eur"]
    )


def test_decide_hysteresis_p_follows_the_decision_path(tmp_path):
    """Die Hysterese liest dieselbe entkoppelte P wie die Tabelle.

    Vorher „warten“ gespeichert, dann p_wait = 0.3 auf dem Entscheidungspfad:
    Prozent-getriebene Wechsel lösen den Haltebereich immer auf — und der
    Wechsel darf nicht daran hängen, dass der gestörte Vollpfad ein anderes
    P erzählt (vor dem Fix: Vollpfad 0.5 → Grauzone, kein Wechsel mehr).
    """
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row_p(
            mode=MODE_DECOUPLED, full=BLOCK0_CLEAN, decision=BLOCK0_DECISION_HIT
        ),
    )
    body_wait = _decide(settings)
    assert body_wait["primary"]["decision_p"]["mode"] == MODE_DECOUPLED

    # Dieselbe Situation, aber p_wait = 0.3 auf dem Entscheidungspfad — und
    # die Null-Median-Störung im Vollpfad (Vollpfad-Zählung 0.5, Grauzone).
    snaps: list[dict[str, Any]] = []
    _publish(
        settings,
        _decide_row_p(
            mode=MODE_DECOUPLED, full=BLOCK0_NOISY, decision=BLOCK0_DECISION_LOW
        ),
    )
    body = _decide(settings, snapshots=snaps)

    hysteresis = body["decision_policy"]["hysteresis"]
    assert hysteresis["previous_action"] == "wait"
    # Die Tabelle zählt den Entscheidungspfad (0.3 < now_p 0.5) → Wechsel zu
    # „jetzt tanken“; der gestörte Vollpfad hätte Grauzone/no_advice gesagt.
    assert hysteresis["raw_action"] == "refuel_now"
    # Prozent-Gates kippen den Wechsel immer — kein Haltebereich:
    assert hysteresis["applied"] is True
    assert hysteresis["held"] is False
    assert hysteresis["saving_eur"] == 2.36
    assert snaps and snaps[-1]["action"] == "refuel_now"


def test_decide_without_decision_fields_gates_on_the_full_path(tmp_path):
    """Alt-Veröffentlichung ohne Entscheidungspfad: Tabelle bleibt beim Vollpfad.

    Der Fallback wechselt nicht still die Verteilung: Ohne
    ``decision_draws_24h`` ist die Publikation ``raw`` — die Grauzone zählt
    ehrlich den Vollpfad (``shadow_p_wait``), und die gemeldete P des Modus
    ``raw`` stammt aus derselben Verteilung.
    """
    settings = _decide_settings(tmp_path)
    _publish(
        settings, _decide_row(draws_24h=_draws_payload(BLOCK0_NOISY, decision=False))
    )
    snaps: list[dict[str, Any]] = []
    body = _decide(settings, snapshots=snaps)

    decision_p = body["primary"]["decision_p"]
    assert decision_p["mode"] == MODE_RAW
    assert decision_p["requested_mode"] == MODE_RAW
    assert decision_p["fallback_reason"] is None
    assert snaps, "Snapshot fehlt im Ledger"
    assert snaps[0]["action"] == "no_advice"
    assert snaps[0]["decline_code"] == "gray_zone"
    assert snaps[0]["shadow_p_wait"] == 0.5
    assert snaps[0]["decision_probability_mode"] == MODE_RAW
    # „no_advice“ hat keine Event-P; der Grauzone-Wert steht im Schatten.
    assert snaps[0]["p_besser"] is None


def test_decide_decoupled_without_decision_draws_falls_back_without_mixing(tmp_path):
    """Modus ``decoupled`` ohne Entscheidungspfad: gemeinsamer raw-Fallback.

    Tabelle und Publikation fallen gemeinsam auf den Vollpfad zurück
    (``decoupled_unavailable``): die Grauzone zählt denselben Vollpfad, den
    auch der raw-Fallback der gemeldeten P liest — es wird nie still eine
    der beiden Seiten auf eine andere Verteilung gesetzt.
    """
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row_p(mode=MODE_DECOUPLED, full=BLOCK0_NOISY, decision=[]),
    )
    snaps: list[dict[str, Any]] = []
    body = _decide(settings, snapshots=snaps)

    decision_p = body["primary"]["decision_p"]
    assert decision_p["requested_mode"] == MODE_DECOUPLED
    assert decision_p["mode"] == MODE_RAW
    assert decision_p["fallback_reason"] == "decoupled_unavailable"
    assert snaps, "Snapshot fehlt im Ledger"
    assert snaps[0]["action"] == "no_advice"
    assert snaps[0]["decline_code"] == "gray_zone"
    assert snaps[0]["shadow_p_wait"] == 0.5
    assert snaps[0]["decision_probability_mode"] == MODE_RAW


def test_decide_raw_mode_keeps_gates_on_the_full_path(tmp_path):
    """Modus ``raw`` mit Entscheidungspfad im Payload: niemand mischt.

    Auch wenn ``decision_draws_24h`` vorhanden ist, zählt im Modus ``raw``
    die Tabelle den Vollpfad — dieselbe Verteilung wie die gemeldete
    historische P. Der Entscheidungspfad fließt nirgends in die Aktionswahl.
    """
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row_p(mode=MODE_RAW, full=BLOCK0_NOISY, decision=BLOCK0_DECISION_HIT),
    )
    snaps: list[dict[str, Any]] = []
    body = _decide(settings, snapshots=snaps)

    decision_p = body["primary"]["decision_p"]
    assert decision_p["mode"] == MODE_RAW
    assert decision_p["p_decoupled_raw"] is None
    assert snaps, "Snapshot fehlt im Ledger"
    # Die Grauzone zählt den Vollpfad (0.5) — der Entscheidungspfad (1.0)
    # hätte „warten“ gesagt. Vor dem Fix mischte genau dieser Fall.
    assert snaps[0]["action"] == "no_advice"
    assert snaps[0]["decline_code"] == "gray_zone"
    assert snaps[0]["shadow_p_wait"] == 0.5
    assert snaps[0]["decision_probability_mode"] == MODE_RAW


def test_snapshot_without_decision_fields_stays_legacy(tmp_path):
    """Alt-Client ohne Entscheidungsfelder: Zeile bleibt ohne Modus (None)."""
    from app.feedback import record_snapshot

    settings = _decide_settings(tmp_path)
    _store, episode = record_snapshot(
        settings,
        {
            "clock_hour": 10.5,
            "action": "wait",
            "city": "Frankfurt",
            "station_id": UID,
            "price_now": 1.859,
            "p_besser": 0.7,
            "fuel": "e10",
        },
        clock=lambda: NOW,
    )
    snap = episode["last_snapshot"]
    assert snap["p_source"] == "verteilung"
    assert snap["decision_probability_mode"] is None
    assert snap["decision_probability_decoupled"] is None
    assert snap["decision_probability_calibrated"] is None


# --- Diagnose: alte und neue Einträge ---------------------------------------


def _diagnose_entry(day, index, *, with_decision: bool, mode=MODE_DECOUPLED):
    stamp = f"{day.isoformat()}T{8 + index % 12:02d}:00:00+00:00"
    p = 0.85 if index % 2 == 0 else 0.15
    action = ("wait", "refuel_now", "refuel_elsewhere")[index % 3]
    snapshot = {
        "id": f"snapshot-{day}-{index}",
        "emitted_at": stamp,
        "action": action,
        "station_id": f"station-{index % 3}",
        "price_now": 1.80,
        "expected_min_price": 1.78,
        "window_start": f"{day.isoformat()}T12:00:00+00:00",
        "window_end": f"{day.isoformat()}T18:00:00+00:00",
        "p_correct": p,
        "p_source": "verteilung",
        "forecast_calibration_state": "raw",
        "fuel": "e10",
        "gate_context": {
            "fuel": "e10",
            "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=adaptive",
            "calibration_mode": "raw",
            "decision_contract": "decision-v2-sliding-60m",
            "regime_ref": None,
        },
    }
    if with_decision:
        dec = min(1.0, p + 0.1)
        snapshot.update(
            {
                "decision_probability_mode": mode,
                "decision_probability_raw": p,
                "decision_probability_decoupled": dec,
                "decision_probability_calibrated": max(0.0, dec - 0.15),
                "decision_saving_ct": 2.0,
            }
        )
    settlement = {
        "snapshot_id": snapshot["id"],
        "settled_at": stamp,
        "p_realized": 1.78,
        "saving_ct": 2.0,
        "outcome": "win" if p > 0.5 else "loss",
    }
    return {
        "id": f"replay-{day}-{index}",
        "source": "replay",
        "settlement_contract": REPLAY_SETTLEMENT_CONTRACT,
        "snapshot": snapshot,
        **settlement,
    }


def _write_diagnose_store(settings, entries):
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 9,
                "episodes": [],
                "fills": [],
                "settlements": [],
                "audit": [],
                "replay": {"schema_version": 1, "settlements": entries, "runs": []},
                "calibration": {},
            }
        ),
        encoding="utf-8",
    )


def test_diagnose_runs_on_legacy_and_decision_entries(tmp_path):
    """Nur-``raw``-Altbestand und neue Einträge laufen fehlerfrei gemischt."""
    from app.cohort_diagnose import decision_calibration_rows, diagnose_cohort

    settings = _decide_settings(tmp_path)
    start = dt.date(2026, 12, 1)
    entries = [
        _diagnose_entry(
            start + dt.timedelta(days=index // 2), index, with_decision=False
        )
        for index in range(6)
    ] + [
        _diagnose_entry(
            start + dt.timedelta(days=10 + index // 2),
            10 + index,
            with_decision=True,
            mode=MODE_DECOUPLED,
        )
        for index in range(6)
    ]
    _write_diagnose_store(settings, entries)
    report = diagnose_cohort(settings)
    assert report["status"] == "ok"
    section = report["decision_probability"]
    assert section["modes"]["legacy"] == 6
    assert section["modes"][MODE_DECOUPLED] == 6
    definitions = {row["group"]: row for row in section["definitions"]}
    raw = definitions["raw (Vollpfad)"]
    dec = definitions["decoupled (Entscheidungspfad)"]
    cal = definitions["platt_logistic (kalibriert)"]
    assert raw["n"] == 12  # Alt-Zeilen tragen die historische P (p_correct)
    assert dec["n"] == 6
    assert cal["n"] == 6
    assert "Entscheidungswahrscheinlichkeit" in report["markdown"]
    # Trainingszeilen: nur Zeilen mit explizit gespeicherter entkoppelter P.
    rows = decision_calibration_rows(settings, fuel="e10")
    assert len(rows) == 6
    assert all(0.0 <= row["p"] <= 1.0 for row in rows)
    assert all(row["day"] is not None for row in rows)


def test_diagnose_runs_on_a_pure_legacy_store(tmp_path):
    """Nur Alt-Einträge: Diagnose und Trainingszeilen bleiben fehlerfrei."""
    from app.cohort_diagnose import decision_calibration_rows, diagnose_cohort

    settings = _decide_settings(tmp_path)
    start = dt.date(2026, 11, 1)
    entries = [
        _diagnose_entry(
            start + dt.timedelta(days=index // 2), index, with_decision=False
        )
        for index in range(8)
    ]
    _write_diagnose_store(settings, entries)
    report = diagnose_cohort(settings)
    assert report["status"] == "ok"
    assert report["decision_probability"]["modes"].get("legacy") == 8
    assert all(
        row["n"] == 0 for row in report["decision_probability"]["definitions"][1:]
    )
    assert decision_calibration_rows(settings, fuel="e10") == []


def test_diagnose_and_calibration_share_the_same_readonly_path(tmp_path):
    """Der Platt-Fit liest nur — der Store bleibt bytegleich."""
    from app.cohort_diagnose import decision_calibration_rows

    settings = _decide_settings(tmp_path)
    start = dt.date(2026, 12, 1)
    entries = [
        _diagnose_entry(
            start + dt.timedelta(days=index), index, with_decision=True, mode=MODE_PLATT
        )
        for index in range(30)
    ]
    _write_diagnose_store(settings, entries)
    path = settings.runtime / "feedback" / "store.json"
    before = path.read_bytes()
    rows = decision_calibration_rows(settings, fuel="e10")
    assert len(rows) == 30
    artifact, reason = build_decision_calibration(
        rows,
        before_day="2027-01-01",
        identity={
            "fuel": "e10",
            "base_model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=adaptive",
            "calibration_mode": "raw",
            "decision_contract": "decision-v2-sliding-60m",
            "regime_ref": None,
        },
    )
    assert artifact is not None, reason
    assert path.read_bytes() == before


def test_decoupled_temperature_shrinks_overconfident_probabilities():
    """Temperatur-Prior gegen die 90-100%-Uberconfidence (Befund 30.12.2026).

    Die entkoppelte Pfad-Zaehung konzentriert sich nahe 0/1, die echte
    Trefferquote liegt tiefer (Top-Bin: mean_p 0.9759 vs. mean_y 0.8812;
    decoupled: 0.9534 vs. 0.8182). Halbe Log-Odds (T=2) landen auf den
    beobachteten Quoten, 0.5 bleibt fix, die rohe Zaehung bleibt
    unveraendert nachvollziehbar (``p_decoupled_raw``).
    """
    sharp = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.5, p_decoupled=0.98, artifact=None
    )
    assert sharp["p"] == pytest.approx(0.875, abs=0.001)
    assert sharp["p_decoupled_raw"] == 0.98

    observed_top_bin = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.5, p_decoupled=0.9759, artifact=None
    )
    assert observed_top_bin["p"] == pytest.approx(0.8642, abs=0.001)

    observed_decoupled = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.5, p_decoupled=0.9534, artifact=None
    )
    assert observed_decoupled["p"] == pytest.approx(0.8189, abs=0.001)

    # Einstimmige Zaehlung (p = 1,0): mit 1e-6-Clip publizierte die
    # Temperatur 0,999 — blinde Confidence. Der Eingangs-Clip deckelt auf
    # die gedampften 0,99 -> 0,9087 (symmetrisch unten 0,0913).
    unanimous = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.5, p_decoupled=1.0, artifact=None
    )
    assert unanimous["p"] == pytest.approx(0.9087, abs=0.001)
    assert unanimous["p"] <= 0.91
    assert unanimous["p_decoupled_raw"] == 1.0

    unanimous_low = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.5, p_decoupled=0.0, artifact=None
    )
    assert unanimous_low["p"] == pytest.approx(0.0913, abs=0.001)

    middle = resolve_decision_probability(
        requested_mode=MODE_DECOUPLED, p_raw=0.5, p_decoupled=0.5, artifact=None
    )
    assert middle["p"] == pytest.approx(0.5)


def test_resolve_malformed_artifact_falls_back_to_shrunk_decoupled():
    """Kaputtes Artefakt (gultiges Flag, unbrauchbare Koeffizienten):
    derselbe temperatur-gedaempfte Rueckfall wie bei fehlendem Artefakt —
    nie die rohe Zaehung (0,98) publizieren."""
    resolved = resolve_decision_probability(
        requested_mode=MODE_PLATT,
        p_raw=0.5,
        p_decoupled=0.98,
        artifact={"coefficients": {"intercept": 1.0}},
        artifact_valid=True,
    )
    assert resolved["mode"] == MODE_DECOUPLED
    assert resolved["fallback_reason"] == "calibration_unavailable"
    assert resolved["p"] == pytest.approx(0.875, abs=0.001)
    assert resolved["p_decoupled_raw"] == 0.98
    assert resolved["p_calibrated"] is None


def test_live_platt_fit_is_bounded_on_extreme_probabilities():
    """Gleicher Regressionsschutz fuer den Live-Fit (``assess_platt_fit``).

    Konstellation wie in der Diagnose: p nur 0.97-0.99, ~88% Trefferquote.
    Der ungedaempfte Newton landete an den +-20-Clamps (In-Sample-Brier
    0.21-0.37); der gedampfte Fit muss unter 0.15 bleiben und darf keine
    Clamp-Koeffizienten liefern.
    """
    rows = []
    for day_index in range(20):
        day = f"2026-12-{day_index + 1:02d}"
        for row_index in range(15):
            hit = row_index % 8 != 7  # 7 von 8 = 87.5% Trefferquote
            rows.append(
                {
                    "day": day,
                    "p": 0.97 + 0.02 * (row_index % 3) / 2,
                    "y": 1.0 if hit else 0.0,
                    "decision_saving_ct": 2.0,
                    "hour": 13.0,
                }
            )
    fit, reason = assess_platt_fit(rows)
    assert fit is not None, reason
    coefficients = fit["coefficients"]
    assert all(abs(value) < 20 for value in coefficients.values())
    predicted = [apply_platt(fit, row["p"]) for row in rows]
    brier = sum((q - row["y"]) ** 2 for q, row in zip(predicted, rows)) / len(rows)
    assert brier < 0.15


# --- 0.96.0 Stufe 1: Ziel-Leck, Kohorte, Parität, Fail-Closed, Reihenfolge ----


def test_calibration_rows_never_leak_the_realized_saving(tmp_path):
    """Ziel-Leck: Fit-Eingabe ist die **prognostizierte** Fenster-Ersparnis.

    ``decision_saving_ct`` im Snapshot ist die vor der Entscheidung
    publizierte Ersparnis; ``saving_ct`` im Settlement ist die danach
    realisierte. Ein Fit auf der realisierten Größe lernte das Ergebnis
    kennen, das er vorhersagen soll. Fehlt der Prognosewert, bleibt die
    Zeile ehrlich ``None`` — kein Rückfall auf ``saving_ct``.
    """
    from app.cohort_diagnose import decision_calibration_rows

    settings = _decide_settings(tmp_path)
    start = dt.date(2026, 12, 1)
    leaked = _diagnose_entry(start, 0, with_decision=True, mode=MODE_DECOUPLED)
    leaked["snapshot"]["decision_saving_ct"] = 1.5
    leaked["saving_ct"] = 99.0
    missing = _diagnose_entry(
        start + dt.timedelta(days=1), 1, with_decision=True, mode=MODE_DECOUPLED
    )
    missing["snapshot"].pop("decision_saving_ct")
    missing["saving_ct"] = 99.0
    _write_diagnose_store(settings, [leaked, missing])

    rows = {row["day"]: row for row in decision_calibration_rows(settings, fuel="e10")}
    assert rows[start.isoformat()]["decision_saving_ct"] == 1.5
    assert rows[start.isoformat()]["decision_saving_ct"] != 99.0
    # Ohne Prognosewert gibt es keine Ersatzgröße — auch nicht die realisierte.
    assert (
        rows[(start + dt.timedelta(days=1)).isoformat()]["decision_saving_ct"] is None
    )


def test_calibration_rows_filter_strictly_on_the_base_cohort(tmp_path):
    """Kohortenfilter: gleicher Kraftstoff, anderes Regime/Kalibrierung → raus.

    Ohne den Filter mischte der Fit Zeilen aus zwei Regimen oder zwei
    Kalibrierungsmodi; die Kurve wäre für keine der beiden Kohorten belegt.
    """
    from app.cohort_diagnose import decision_calibration_rows
    from app.decision_probability import calibration_identity

    settings = _decide_settings(tmp_path)
    start = dt.date(2026, 12, 1)
    base = _diagnose_entry(start, 0, with_decision=True, mode=MODE_DECOUPLED)
    other_regime = _diagnose_entry(start, 1, with_decision=True, mode=MODE_DECOUPLED)
    other_regime["snapshot"]["gate_context"]["regime_ref"] = "2026-11-30T12:00:00+00:00"
    other_mode = _diagnose_entry(start, 2, with_decision=True, mode=MODE_DECOUPLED)
    other_mode["snapshot"]["gate_context"]["calibration_mode"] = "pit_24h"
    _write_diagnose_store(settings, [base, other_regime, other_mode])

    target = calibration_identity(
        fuel="e10",
        base_model_contract="profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=adaptive",
        calibration_mode="raw",
        decision_contract="decision-v2-sliding-60m",
        regime_ref=None,
    )
    rows = decision_calibration_rows(settings, fuel="e10", identity=target)
    assert len(rows) == 1
    assert rows[0]["p"] == base["snapshot"]["decision_probability_decoupled"]
    # Nur der Kraftstoff-Filter (Diagnose, kein Artefakt) sieht weiter alle drei.
    assert len(decision_calibration_rows(settings, fuel="e10")) == 3


def test_lab_oof_and_live_platt_are_the_same_model():
    """Parität: Das Labor misst exakt die Funktion, die live kalibriert.

    ``app.cohort_diagnose._platt_predictions`` ruft denselben Fit
    (``assess_platt_fit``) und dieselbe Predict-Funktion (``apply_platt``)
    wie der Serving-Pfad — unterschiedlich sind nur die Mindestmengen
    (Labor: je Tag ein Prüfblock, Live: zehn gestufte Vortage).
    """
    from app.cohort_diagnose import _fit_platt, _platt_predictions

    rows = _calibration_rows(days=20)
    train = [row for row in rows if row["day"] < "2026-10-15"]
    test = [row for row in rows if row["day"] >= "2026-10-15"]
    fit, reason = assess_platt_fit(train)
    assert fit is not None, reason
    assert tuple(fit["coefficients"]) == ("intercept", "logit_p")
    artifact = {"schema_version": 2, "coefficients": fit["coefficients"]}
    expected = [apply_platt(artifact, row["p"]) for row in test]
    assert _platt_predictions(train, test) == expected
    assert _fit_platt(train) == (
        fit["coefficients"]["intercept"],
        fit["coefficients"]["logit_p"],
    )
    # Ohne beide Ausgangsklassen kein Fit — im Labor wie live.
    one_class = [dict(row, y=1.0) for row in train]
    assert _fit_platt(one_class) is None


def test_lab_platt_fits_the_decoupled_domain_not_the_published_p():
    """Parität heißt auch **dieselbe Eingangsgröße**, nicht nur dieselbe Formel.

    Die publizierte P ist je nach Modus temperaturgedämpft oder schon
    kalibriert; der Live-Kalibrator fittet ``decision_probability_decoupled``.
    Ein Labor-Fit auf der publizierten P würde also ein anderes Modell messen
    (Doppelkalibrierung bzw. Dämpfung im Kalibrator).
    """
    from app.cohort_diagnose import _platt_predictions

    rows = _calibration_rows(days=20)
    for index, row in enumerate(rows):
        # Publiziert: gedämpft und fast konstant. Entkoppelt: die echte Spanne
        # — und der Treffer hängt monoton an *ihr* (sonst lehnt das
        # Monotonie-Gate den Fit zu Recht ab).
        value = 0.2 + 0.3 * (index % 3)
        row["p"] = 0.5
        row["decision_probability_decoupled"] = value
        row["y"] = 1.0 if (index % 10) < round(10 * value) else 0.0

    train = [row for row in rows if row["day"] < "2026-10-15"]
    test = [row for row in rows if row["day"] >= "2026-10-15"]
    predictions = _platt_predictions(train, test)
    assert predictions is not None

    fit, reason = assess_platt_fit(
        [
            {
                "p": row["decision_probability_decoupled"],
                "y": row["y"],
                "day": row["day"],
            }
            for row in train
        ]
    )
    assert fit is not None, reason
    artifact = {"schema_version": 2, "coefficients": fit["coefficients"]}
    assert predictions == [
        apply_platt(artifact, row["decision_probability_decoupled"]) for row in test
    ]
    # Auf der publizierten P (konstant 0.5) wäre jede Vorhersage identisch —
    # genau das darf das Labor nicht mehr tun.
    assert predictions != [apply_platt(artifact, row["p"]) for row in test]


def test_lab_platt_accepts_the_same_value_range_as_the_live_fit():
    """Grenzen inklusiv: ein gerundeter Randwert 0,0/1,0 fittet live mit.

    Die Labor-Domäne darf die Spalte nicht für eine ganze Kohorte leeren,
    nur weil eine Zeile exakt 0,0 oder 1,0 trägt — ``_logit`` klemmt den Wert
    im Live-Fit genauso.
    """
    from app.cohort_diagnose import _platt_predictions

    rows = []
    for day_index in range(20):
        day = f"2026-10-{day_index + 1:02d}"
        for index in range(3):
            value = (0.0, 0.5, 1.0)[index]
            rows.append(
                {
                    "p": 0.5,
                    "decision_probability_decoupled": value,
                    "y": 1.0 if index else 0.0,
                    "day": day,
                }
            )
    train = [row for row in rows if row["day"] < "2026-10-15"]
    test = [row for row in rows if row["day"] == "2026-10-15"]
    predictions = _platt_predictions(train, test)
    assert predictions is not None
    assert all(0.0 <= value <= 1.0 for value in predictions)


def test_lab_platt_refuses_rows_without_a_decoupled_p():
    """Kein stiller Rückfall auf die publizierte P (Zeilen vor 0.95.0)."""
    from app.cohort_diagnose import _platt_predictions

    train = [
        {"p": 0.8, "y": 1.0, "day": "2026-10-01"},
        {"p": 0.2, "y": 0.0, "day": "2026-10-02"},
    ]
    test = [{"p": 0.8, "y": 1.0, "day": "2026-10-03"}]
    assert _platt_predictions(train, test) is None
    with_domain = [dict(row, decision_probability_decoupled=row["p"]) for row in train]
    assert _platt_predictions(
        with_domain, [dict(test[0], decision_probability_decoupled=0.8)]
    )
    # Eine einzige Zeile ohne die Größe vergiftet die Domäne nicht still.
    mixed = with_domain + [{"p": 0.3, "y": 0.0, "day": "2026-10-02"}]
    assert (
        _platt_predictions(mixed, [dict(test[0], decision_probability_decoupled=0.8)])
        is None
    )


def test_serving_rejects_a_falling_artifact_even_if_flagged_valid():
    """Ein ``artifact_valid``-Flag des Aufrufers ist keine Prüfung.

    Der Serving-Knoten (``resolve_decision_probability``) prüft die Monotonie
    selbst: Ein fallendes Artefakt darf die Reihenfolge der Pfad-P nicht
    umdrehen, auch wenn es ein Fremdaufrufer als gültig markiert.
    """
    from app.decision_probability import resolve_decision_probability

    broken = {
        "schema_version": 2,
        "coefficients": {"intercept": 0.4, "logit_p": -0.9},
    }
    resolved = resolve_decision_probability(
        requested_mode=MODE_PLATT,
        p_raw=0.9,
        p_decoupled=0.8,
        artifact=broken,
        artifact_valid=True,
    )
    assert resolved["mode"] == MODE_DECOUPLED
    assert resolved["fallback_reason"] == "calibration_unavailable"
    assert 0.0 < resolved["p"] < 1.0
    # Und die gültige Kurve wird weiter angewendet (kein Über-Blocken).
    good = {**broken, "coefficients": {"intercept": 0.4, "logit_p": 0.9}}
    applied = resolve_decision_probability(
        requested_mode=MODE_PLATT,
        p_raw=0.9,
        p_decoupled=0.8,
        artifact=good,
        artifact_valid=True,
    )
    assert applied["mode"] == MODE_PLATT and applied["p"] == apply_platt(good, 0.8)


def test_falling_calibration_curve_is_never_shipped():
    """Eine invertierte Kurve ist schlechter als keine (0.96.0).

    Das penalisierte MLE darf die Steigung negativ schätzen — bei flacher
    Trefferquote und wenigen Zeilen passiert das regelmäßig. Dann publiziert
    die Kurve für die *unsichersten* Zeilen die höchste Wahrscheinlichkeit.
    Gemessen an 60 synthetischen 20-Tage-Kohorten (y ~ 78 % unabhängig von p):
    23 negative Fits, alle zuvor als gültiges Artefakt akzeptiert.
    """
    from app.cohort_diagnose import _fit_platt, _platt_predictions

    # Konstruiert: hohe p treffen seltener als niedrige p.
    rows = []
    for day_index in range(20):
        day = f"2026-11-{day_index + 1:02d}"
        rows += [
            {"p": 0.90, "y": 1.0 if index < 3 else 0.0, "day": day}
            for index in range(10)
        ]
        rows += [
            {"p": 0.20, "y": 1.0 if index < 7 else 0.0, "day": day}
            for index in range(10)
        ]

    fit, reason = assess_platt_fit(rows)
    assert fit is None
    assert reason == "non_monotone_fit"
    # Labor wie live: derselbe Fit, dieselbe Ablehnung.
    assert _fit_platt(rows) is None
    assert _platt_predictions(rows, rows[:3]) is None
    # Ein Artefakt mit fallender Kurve wird auch dann nie verwendet, wenn es
    # aus einer älteren Version stammt.
    legacy = {
        "schema_version": 2,
        "coefficients": {"intercept": 1.4, "logit_p": -0.5},
        "n_days": 20,
        "n_train": 60,
        "trained_through_day": "2026-11-20",
    }
    assert validate_decision_calibration(legacy) is False
    assert validate_decision_calibration(
        {**legacy, "coefficients": {"intercept": 0.4, "logit_p": 0.9}}
    )


def test_published_probability_never_claims_certainty():
    """``apply_platt`` gibt nie 0 oder 1 aus — wie die Temperatur-Grenze.

    ``p = 1,0`` trifft mit jedem positiven ``logit_p`` die Sigmoid-Sättigung
    (≈ 1 − 4·10⁻⁸) und rundet auf 1,0; das wäre eine Sicherheit, die der
    Settle widerlegen kann. Die entkoppelte P ist aus demselben Grund auf
    [0,01; 0,99] geklemmt, bevor sie gedämpft wird.
    """
    artifact = {
        "schema_version": 2,
        "coefficients": {"intercept": 0.49, "logit_p": 1.2},
    }
    assert apply_platt(artifact, 1.0) == 0.9999
    assert apply_platt(artifact, 0.0) == 0.0001
    assert apply_platt(artifact, 1e-9) == 0.0001
    # Dazwischen unverändert (kein Klemmen im Normalfall).
    assert apply_platt(artifact, 0.5) == 0.6201
    # Die Temperatur-Grenze bleibt unberührt und deckelt weiter bei ~0,91.
    assert DECOUPLED_TEMPERATURE == 2.0


def test_artifact_schema_rejects_the_six_feature_domain():
    """Ein Artefakt der alten Feature-Domäne wird nie umgedeutet."""
    rows = _calibration_rows()
    artifact, reason = build_decision_calibration(
        rows, before_day="2026-10-21", identity={}
    )
    assert artifact is not None, reason
    assert artifact["schema_version"] == 2
    assert artifact["feature_set"] == "intercept+logit_p"
    assert validate_decision_calibration(artifact)
    legacy = {
        **artifact,
        "schema_version": 1,
        "coefficients": {
            "intercept": artifact["coefficients"]["intercept"],
            "logit_p": artifact["coefficients"]["logit_p"],
            "saving_ct_per_10ct": 0.05,
        },
    }
    assert not validate_decision_calibration(legacy)
    assert not validate_decision_calibration({**artifact, "schema_version": None})


def test_decide_fails_closed_when_the_khpv_clipping_of_the_decision_path_breaks(
    tmp_path, monkeypatch, caplog
):
    """Stilles ``except`` war offen: ohne Cap-Anwendung keine entkoppelte P.

    Schlägt die KHPV-Anwendung auf dem Entscheidungspfad fehl, sind dessen
    Minima nicht belegbar. Fail-closed heißt: keine entkoppelten Minima,
    ehrlicher Rückfall auf den Vollpfad (``decoupled_unavailable``) und eine
    Logzeile — nie ungeclippte Pfade unter einem Cap als gültig behandeln.
    """
    import app.decide as decide_module

    original = decide_module._khpv_window_args
    calls: list[int] = []

    def _khpv(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            # Der dritte Aufruf ist die Cap-Anwendung auf dem
            # Entscheidungspfad (1 = Empfehlungsfenster, 2 = Vollpfad-Fenster).
            raise RuntimeError("khpv kaputt")
        return original(*args, **kwargs)

    monkeypatch.setattr(decide_module, "_khpv_window_args", _khpv)
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row_p(
            mode=MODE_DECOUPLED, full=BLOCK0_CLEAN, decision=BLOCK0_DECISION_HIT
        ),
    )
    snaps: list[dict[str, Any]] = []
    with caplog.at_level("WARNING", logger="tankapp.decide"):
        body = _decide(settings, snapshots=snaps)

    assert len(calls) >= 3
    decision_p = body["primary"]["decision_p"]
    assert decision_p["requested_mode"] == MODE_DECOUPLED
    assert decision_p["mode"] == MODE_RAW
    assert decision_p["fallback_reason"] == "decoupled_unavailable"
    assert decision_p["p_decoupled_raw"] is None
    # Der Vollpfad bleibt rechenbar — der Rückfall ist ehrlich, nicht leer.
    assert decision_p["p_raw"] is not None
    assert snaps and snaps[0]["decision_probability_decoupled"] is None
    assert any("KHPV-Clipping" in record.getMessage() for record in caplog.records)


def test_decide_shadow_counts_the_same_distribution_as_the_table(tmp_path):
    """Schattenmessung: dieselbe Verteilung wie Tabelle/Hysterese/Anzeige.

    Der Vollpfad hätte „warten“ gesagt (p_wait = 1,0), der Entscheidungspfad
    landet in der Grauzone (0,5). ``shadow_p_wait`` muss die Verteilung
    messen, die die Aktion gewählt hat — sonst bewertet die Schattenmessung
    ein anderes Modell als das, das entschieden hat.
    """
    settings = _decide_settings(tmp_path)
    _publish(
        settings,
        _decide_row_p(
            mode=MODE_DECOUPLED, full=BLOCK0_CLEAN, decision=BLOCK0_DECISION_GRAY
        ),
    )
    snaps: list[dict[str, Any]] = []
    body = _decide(settings, snapshots=snaps)
    assert snaps, "Snapshot fehlt im Ledger"
    full_path_p = action_p_better(
        _block_minima(BLOCK0_CLEAN), 0, 1.859, "wait", THETA_CT
    )
    decision_path_p = action_p_better(
        _block_minima(BLOCK0_DECISION_GRAY), 0, 1.859, "wait", THETA_CT
    )
    assert (full_path_p, decision_path_p) == (1.0, 0.5)
    assert snaps[0]["action"] == "no_advice"
    assert snaps[0]["decline_code"] == "gray_zone"
    # Der Schatten misst den Entscheidungspfad, nicht den Vollpfad.
    assert snaps[0]["shadow_p_wait"] == decision_path_p
    assert snaps[0]["shadow_p_wait"] != full_path_p
    # Kein freigegebener Rat → keine publizierte Event-P der Kohorte
    # (``no_advice``-Zeilen tragen die entkoppelte P nicht als Fit-Eingabe).
    assert body["primary"]["decision_p"]["p_decoupled_raw"] is None


def test_table_action_names_the_saving_before_the_uncertainty():
    """Reihenfolge in der Tabelle: rechnerische Klarheit vor P-Unsicherheit.

    Warten brächte rechnerisch nur 0,10 € — die Aussage ist klar („jetzt
    tanken“, medium). Vorher führte das P-Gate zu „Warte-Empfehlung zu
    unsicher“ (low), obwohl die €-Seite die Frage schon entschieden hatte.
    """
    action, badge, reason, code = _table_action(
        1.859, 1.85, 0.10, None, 0.20, DEFAULT_THRESHOLDS, None
    )
    assert (action, badge, code) == ("refuel_now", "medium", None)
    assert reason == "Warten brächte < 1,00 € Ersparnis — jetzt tanken."
    # Oberhalb der €-Schwelle bleibt die P-Unsicherheit der genannte Grund.
    action, badge, reason, _code = _table_action(
        1.859, 1.80, 2.36, None, 0.20, DEFAULT_THRESHOLDS, None
    )
    assert (action, badge) == ("refuel_now", "low")
    assert reason.startswith("Warte-Empfehlung zu unsicher")
