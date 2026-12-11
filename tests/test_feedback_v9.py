"""A2 — Ledger-Schema 9: ``model_identity`` je Snapshot (rein additiv).

Der Advice-Snapshot trägt seit 0.90.0 den Modellstand der wirklich
verwendeten Prognose — reine Provenienz für Historie und Alt/Neu-Vergleich.
Drei harte Verträge:

1. Die Migration 8 → 9 ändert ausschließlich per ``setdefault``: alle
   übrigen Werte (IDs, Zeitstempel, Aktionen, ``p``, ``outcome``) bleiben
   byte-identisch, die Reihenfolge unangetastet, der Aufruf idempotent.
2. ``gate_context_key``/``contract_id`` kennen weiterhin **keine**
   Fit-ID — die Kohorte bleibt stabil, unabhängig von ``model_id``.
3. ``_same_decision_context`` hängt weiter nur an
   Aktion/Station/Fenster/Profil — ``model_identity`` ändert nichts.
"""

import copy
import datetime as dt
import json

import pytest

from app.config import Settings
from app.decide import _same_decision_context
from app.feedback import (
    FEEDBACK_SCHEMA_VERSION,
    _migrate_store_v8_to_v9,
    migrate_store,
    record_snapshot,
)
from app.gate_context import gate_context_key, statistical_gate_context

UID = "00000000-0000-0000-0000-000000000001"
NOW = dt.datetime(2026, 9, 12, 12, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def settings(tmp_path):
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
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
    )


def _v8_snapshot() -> dict:
    return {
        "id": "snap00001",
        "emitted_at": "2026-08-01T10:00:00+00:00",
        "clock_hour": 12.5,
        "action": "wait",
        "city": "Frankfurt",
        "station_id": UID,
        "station_name": "Station Alpha",
        "alt_station_id": None,
        "alt_station_name": None,
        "elsewhere_economics": None,
        "price_now": 1.729,
        "window_start": "2026-08-01T14:00:00+00:00",
        "window_end": "2026-08-01T18:00:00+00:00",
        "window_block_start": None,
        "window_start_hour": 14,
        "window_end_hour": 18,
        "expected_price": 1.699,
        "expected_min_price": 1.695,
        "expected_saving_eur": 1.2,
        "expected_saving_median_eur": 1.1,
        "expected_net_saving_eur": 0.9,
        "reachable_quantile": None,
        "decline_reason": None,
        "decline_code": None,
        "blocking_reasons": None,
        "profile_id": None,
        "p_besser": 0.61,
        "p_correct": 0.61,
        "p_source": "verteilung",
        "forecast_calibration_state": "unknown",
        "liters_assumed": 40.0,
        "liters_requested": None,
        "quantity_mode": "physical",
        "quantity_source": "default",
        "benefit_contract": None,
        "fuel": "e10",
        "trip_mode": None,
        "latest_by": None,
        "tank_state": "ok",
        "gate_context": {
            "fuel": "e10",
            "model_contract": "unknown",
            "calibration_mode": "unknown",
            "decision_contract": "decision-v1",
            "regime_ref": None,
        },
        "regime_scenario_pending": False,
        "reason_codes": [],
    }


def _v8_store() -> dict:
    snap = _v8_snapshot()
    return {
        "schema_version": 8,
        "episodes": [
            {
                "id": "ep00001",
                "opened_at": "2026-08-01T09:00:00+00:00",
                "closed_at": None,
                "status": "open",
                "intent": "refuel",
                "first_snapshot": snap,
                "last_snapshot": snap,
                "snapshots": [snap],
            }
        ],
        "fills": [
            {
                "id": "fill00001",
                "station_id": UID,
                "liters": 32.5,
                "price": 1.659,
                "outcome": "ok",
                "settled": True,
            }
        ],
        "audit": [],
        "voided": [],
    }


def test_v8_wird_feldweise_auf_9_migriert():
    raw = _v8_store()
    before = copy.deepcopy(raw)
    store = migrate_store(raw)

    assert store["schema_version"] == FEEDBACK_SCHEMA_VERSION == 9
    assert store["fills"] == before["fills"]
    assert store["episodes"][0]["id"] == before["episodes"][0]["id"]

    old_ep = before["episodes"][0]
    new_ep = store["episodes"][0]
    # Episoden-Ebene: keine neuen Felder.
    assert set(new_ep) == set(old_ep)
    for key in old_ep:
        if key in ("snapshots", "first_snapshot", "last_snapshot"):
            continue
        assert new_ep[key] == old_ep[key]

    # Snapshots: genau ein neues Feld, alle übrigen Werte identisch.
    assert len(new_ep["snapshots"]) == len(old_ep["snapshots"]) == 1
    old_snap = old_ep["snapshots"][0]
    new_snap = new_ep["snapshots"][0]
    assert set(new_snap) - set(old_snap) == {"model_identity"}
    assert new_snap["model_identity"] is None
    for key, value in old_snap.items():
        assert new_snap[key] == value, key
    # ``first_snapshot``/``last_snapshot`` tragen dasselbe Feld.
    assert new_ep["first_snapshot"]["model_identity"] is None
    assert new_ep["last_snapshot"]["model_identity"] is None


def test_migration_ist_idempotent():
    once = migrate_store(copy.deepcopy(_v8_store()))
    twice = migrate_store(copy.deepcopy(once))
    assert twice == once
    # Der Schritt ist auch direkt aufrufbar und ändert nichts Zweitmaliges.
    again = _migrate_store_v8_to_v9(copy.deepcopy(once))
    assert again == once


def test_gate_context_key_kennt_keine_fit_id():
    """Vorher/nachher A2 identisch — ``model_id`` fragmentiert nie die Kohorte."""
    base_forecast = {
        "model_kind": "profile_ar2",
        "day_pair": True,
        "draws_24h": {"shared": True},
        "bootstrap_mode": "default",
        "level_anchor": "adaptive",
        "calibrated": False,
        "calibration": {
            "schema_version": 1,
            "method": "isotonic_pit_quantile_recalibration",
            "enabled": False,
            "status": "not_available",
            "by_horizon": {},
        },
    }
    with_identity = {
        **base_forecast,
        "model_id": "mid_abcdef0123456789abcdef",
        "model_version": "harmonic_ar2-schema3",
        "trained_at": "2026-08-01T00:00:00+00:00",
    }
    key_before = gate_context_key(
        statistical_gate_context(base_forecast, "e10", NOW, None)
    )
    key_after = gate_context_key(
        statistical_gate_context(with_identity, "e10", NOW, None)
    )
    assert key_before == key_after
    assert "mid_" not in key_after
    assert "model_id" not in key_after


def test_same_decision_context_ignoriert_model_identity():
    old_style = {"station_id": UID, "fuel": "e10", "profile_id": None}
    new_style = {
        **old_style,
        "model_identity": {
            "model_id": "mid_abcdef0123456789abcdef",
            "model_version": "harmonic_ar2-schema3",
            "trained_at": "2026-08-01T00:00:00+00:00",
            "forecast_version": 1,
            "origin": "2026-08-01T00:00:00+00:00",
            "model_kind": "profile_ar2",
            "calibration_fingerprint": "fp",
        },
    }
    for snapshot in (old_style, new_style):
        assert (
            _same_decision_context(
                snapshot, station_id=UID, fuel="e10", profile_id=None
            )
            is True
        )
        assert (
            _same_decision_context(
                snapshot, station_id="other", fuel="e10", profile_id=None
            )
            is False
        )
        assert (
            _same_decision_context(
                snapshot, station_id=UID, fuel="diesel", profile_id=None
            )
            is False
        )


def test_record_snapshot_speichert_model_identity(settings):
    # Echte Uhrzeit: der Retention-Schnitt (90 Tage) würde einen Fixpunkt
    # vor dem Stichtag sonst gleich wieder ins Archiv wandern.
    def now():
        return dt.datetime.now(dt.timezone.utc)

    identity = {
        "model_id": "mid_abcdef0123456789abcdef",
        "model_version": "harmonic_ar2-schema3",
        "trained_at": "2026-08-01T00:00:00+00:00",
        "forecast_version": 1,
        "origin": "2026-08-01T00:00:00+00:00",
        "model_kind": "profile_ar2",
        "calibration_fingerprint": "fp",
    }
    _, ep = record_snapshot(
        settings,
        {
            "action": "no_advice",
            "city": "Frankfurt",
            "station_id": UID,
            "station_name": "Station Alpha",
            "fuel": "e10",
            "clock_hour": 12.0,
            "model_identity": identity,
        },
        clock=now,
    )
    assert ep["last_snapshot"]["model_identity"] == identity

    # Ohne Prognose gibt es keinen Modellstand — ``None``, nicht geraten.
    # Andere Station, weil dieselbe ``no_advice``-Zeile kollabiert würde
    # (Bestätigung schreibt nicht).
    _, ep2 = record_snapshot(
        settings,
        {
            "action": "no_advice",
            "city": "Frankfurt",
            "station_id": "other-uid",
            "station_name": "Andere",
            "fuel": "e10",
            "clock_hour": 13.0,
        },
        clock=now,
    )
    assert ep2["last_snapshot"]["model_identity"] is None

    # Altbestand ohne Feld wird beim Laden auf None gezogen (Schema 9).
    from app.feedback import load_store

    store = load_store(settings)
    assert store["schema_version"] == 9
    for snap in store["episodes"][0]["snapshots"]:
        assert "model_identity" in snap
