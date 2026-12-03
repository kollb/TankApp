"""Phase 3 WP3 — kohortenreiner Modellvertrag für das niveau-entkoppelte Modell.

Das Niveau-Verfahren (``level_anchor``: adaptive vs. legacy) ist Teil der
fachlichen Vertrags-ID. Alt-Artefakte ohne Feld bilden die eigene
``unknown``-Kohorte und öffnen die neue Freigabe nie rückwirkend.
"""

from __future__ import annotations

from app.feedback import select_gate_cohort
from app.gate_context import model_contract_id
from app.model_contracts import (
    LEVEL_ANCHOR_MODES,
    PRODUCTIVE_LEVEL_ANCHOR,
    contract_from_forecast,
    describe,
)

ADAPTIVE = "profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=adaptive"
LEGACY = "profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=legacy"


def _forecast(**overrides):
    row = {
        "model_kind": "profile_ar2",
        "day_pair": True,
        "bootstrap_mode": "default",
        "level_anchor": "adaptive",
        "draws_24h": {"shared": True},
    }
    row.update(overrides)
    return row


def test_level_anchor_is_part_of_contract_id():
    assert model_contract_id(_forecast()) == ADAPTIVE
    assert model_contract_id(_forecast(level_anchor="legacy")) == LEGACY
    assert ADAPTIVE != LEGACY
    assert PRODUCTIVE_LEVEL_ANCHOR == "adaptive"
    assert set(LEVEL_ANCHOR_MODES) == {"adaptive", "legacy"}


def test_missing_level_anchor_is_unknown_cohort():
    # Alt-Artefakte vor 0.85.0 ohne Niveau-Feld erklären keinen Vertrag.
    row = _forecast()
    del row["level_anchor"]
    assert model_contract_id(row) == "unknown"
    assert model_contract_id(_forecast(level_anchor="unbekannt")) == "unknown"
    assert model_contract_id(None) == "unknown"


def test_contract_from_forecast_carries_level_anchor():
    assert contract_from_forecast(_forecast())["level_anchor"] == "adaptive"
    assert (
        contract_from_forecast(_forecast(level_anchor="LEGACY"))["level_anchor"]
        == "legacy"
    )
    assert contract_from_forecast({})["level_anchor"] is None
    assert describe()["productive"]["level_anchor"] == "adaptive"


def test_old_cohort_does_not_open_new_gate():
    # Historie aus der Legacy-Kohorte zählt nicht für die adaptive Kohorte.
    advice = {
        "gate_cohorts": [
            {
                "context_key": (
                    '{"calibration_mode": "raw", "decision_contract": "decision-v1",'
                    ' "fuel": "e10", "model_contract": "' + LEGACY + '",'
                    ' "regime_ref": null}'
                ),
                "gate_n": 120,
                "calibrated": True,
                "calibrated_early": True,
            }
        ]
    }
    context = {
        "fuel": "e10",
        "model_contract": ADAPTIVE,
        "calibration_mode": "raw",
        "decision_contract": "decision-v1",
        "regime_ref": None,
    }
    entry = select_gate_cohort(advice, context)
    assert entry["match"] is False
    assert entry["calibrated"] is False
    assert entry["release_ready"] is False


def test_unknown_cohort_never_opens_gate():
    advice = {
        "gate_cohorts": [
            {
                "context_key": (
                    '{"calibration_mode": "raw", "decision_contract": "decision-v1",'
                    ' "fuel": "e10", "model_contract": "unknown",'
                    ' "regime_ref": "unknown"}'
                ),
                "gate_n": 200,
                "calibrated": True,
                "calibrated_early": True,
            }
        ]
    }
    context = {
        "fuel": "e10",
        "model_contract": ADAPTIVE,
        "calibration_mode": "raw",
        "decision_contract": "decision-v1",
        "regime_ref": None,
    }
    entry = select_gate_cohort(advice, context)
    assert entry["match"] is False
    assert entry["calibrated"] is False
