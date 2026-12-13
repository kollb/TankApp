from __future__ import annotations

import datetime as dt
import json

import pytest

from app.config import Settings
from app.data import LiveData
from app.decide import evaluate_decide

UID = "00000000-0000-0000-0000-000000000001"
NOW = dt.datetime(2027, 1, 2, 9, 0, tzinfo=dt.timezone.utc)  # 10:00 Berlin
CITY_PARAMS = {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": UID}

POINTS = [
    {"timestamp": "2027-01-02T10:00:00+01:00", "q50": 1.85},
    {"timestamp": "2027-01-02T11:00:00+01:00", "q50": 1.86},
    {"timestamp": "2027-01-02T12:00:00+01:00", "q50": 1.87},
    {"timestamp": "2027-01-02T13:00:00+01:00", "q50": 1.88},
    {"timestamp": "2027-01-02T14:00:00+01:00", "q50": 1.89},
]
BLOCKS = [
    {"start": "2027-01-02T09:00:00+00:00", "end": "2027-01-02T11:00:00+00:00"},
    {"start": "2027-01-02T11:00:00+00:00", "end": "2027-01-02T13:00:00+00:00"},
    {"start": "2027-01-02T13:00:00+00:00", "end": "2027-01-02T15:00:00+00:00"},
]
# minima above cap so clipping is observable
MINIMA = [
    [1.86, 1.90, 1.92],
    [1.85, 1.91, 1.93],
    [1.87, 1.89, 1.94],
    [1.84, 1.92, 1.95],
]


@pytest.fixture
def settings(tmp_path):
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "anchor": [50.11, 8.68],
                        "batch": [UID],
                        "stations": [
                            {
                                "uuid": UID,
                                "name": "Station Alpha",
                                "brand": "ARAL",
                                "lat": 50.12,
                                "lon": 8.69,
                            }
                        ],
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


def _evidence_row(**overrides):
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
            "n": 4,
            "block_minutes": 120,
            "blocks": BLOCKS,
            "minima": MINIMA,
            "nowcast": [1.85, 1.86, 1.87, 1.88],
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


def _publish(settings, row):
    path = settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"published_at": NOW.isoformat(), "forecasts": [row]}),
        encoding="utf-8",
    )


def _live(settings, price="1.859"):
    def query(cfg, flux):
        return [
            {
                "_time": (NOW - dt.timedelta(minutes=5)).isoformat(),
                "city": "Frankfurt",
                "station_id": UID,
                "station": "Station Alpha",
                "status": "open",
                "e10": price,
            }
        ]

    return LiveData(settings, query=query, clock=lambda: NOW)


def _khpv_path(settings):
    return settings.runtime / "khpv.json"


def _write_khpv(settings, **overrides):
    from app import khpv

    cfg = {
        "schema": 1,
        "mode": "off",
        "legal_status": "announced",
        "valid_from": "2027-01-01T00:00",
        "valid_until": "2027-03-31T23:59",
        "extended_until": None,
        "fuels": ["e5", "e10", "diesel"],
        "max_cap_age_days": 7,
        "cap_source": {"kind": "manual"},
        "caps": [],
    }
    cfg.update(overrides)
    path = _khpv_path(settings)
    khpv.save_config(cfg, path)
    return path


def test_enforce_known_cap_no_khpv_blockers_and_clips(monkeypatch, settings):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(_khpv_path(settings)))
    from app import khpv

    khpv.clear_cache()
    _write_khpv(
        settings,
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {
                "fuel": "e10",
                "value_eur_l": 1.799,
                "valid_from": "2027-01-01T12:00",
                "source": "MTS-K",
            },
        ],
    )
    _publish(settings, _evidence_row())
    body = evaluate_decide(_live(settings, price="1.789"), dict(CITY_PARAMS))

    assert body["khpv"]["mode"] == "enforce"
    assert body["khpv"]["active"] is True
    assert body["khpv"]["cap_known"] is True
    assert body["khpv"]["cap_eur_l"] == 1.799
    # No KHPV blocking reasons (other reasons like m7_pending may exist)
    blocking = body.get("blocking_reasons") or []
    assert "price_cap_unknown" not in blocking
    assert "price_cap_stale" not in blocking
    assert "price_cap_exceeded" not in blocking
    # windows should be clipped at cap floor
    for w in body.get("windows_today") or []:
        if w.get("expected_price") is not None:
            assert float(w["expected_price"]) <= 1.799 + 1e-9
    # regime notice enriched
    rn = body.get("regime_notice")
    if isinstance(rn, dict) and rn.get("kind") == "price_cap":
        assert rn.get("cap_known") is True


def test_enforce_missing_cap_blocks_but_keeps_price(monkeypatch, settings):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(_khpv_path(settings)))
    from app import khpv

    khpv.clear_cache()
    _write_khpv(settings, mode="enforce", legal_status="confirmed", caps=[])
    _publish(settings, _evidence_row())
    body = evaluate_decide(_live(settings, price="1.789"), dict(CITY_PARAMS))

    blocking = body.get("blocking_reasons") or []
    assert "price_cap_unknown" in blocking
    assert body["primary"]["action"] == "no_advice"
    # price still displayed
    assert body["primary"]["station"]["price_now"] is not None
    assert body["khpv"]["cap_known"] is False


def test_enforce_stale_cap_blocks(monkeypatch, settings):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(_khpv_path(settings)))
    from app import khpv

    khpv.clear_cache()
    _write_khpv(
        settings,
        mode="enforce",
        legal_status="confirmed",
        max_cap_age_days=7,
        caps=[
            {
                "fuel": "e10",
                "value_eur_l": 1.799,
                "valid_from": "2026-12-01T12:00",
                "source": "old",
            },
        ],
    )
    _publish(settings, _evidence_row())
    body = evaluate_decide(_live(settings, price="1.789"), dict(CITY_PARAMS))

    blocking = body.get("blocking_reasons") or []
    assert "price_cap_stale" in blocking
    assert body["primary"]["action"] == "no_advice"


def test_enforce_price_exceeded_blocks(monkeypatch, settings):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(_khpv_path(settings)))
    from app import khpv

    khpv.clear_cache()
    _write_khpv(
        settings,
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {
                "fuel": "e10",
                "value_eur_l": 1.799,
                "valid_from": "2027-01-01T12:00",
                "source": "MTS-K",
            },
        ],
    )
    _publish(settings, _evidence_row())
    body = evaluate_decide(
        _live(settings, price="1.859"), dict(CITY_PARAMS)
    )  # > cap + 0.005

    blocking = body.get("blocking_reasons") or []
    assert "price_cap_exceeded" in blocking
    assert body["primary"]["action"] == "no_advice"
    assert body["khpv"]["cap_exceeded"] is True
    # price still displayed (no silent clip)
    assert body["primary"]["station"]["price_now"] == 1.859


def test_observe_does_not_block(monkeypatch, settings):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    monkeypatch.setenv("TANKAPP_KHPV_PATH", str(_khpv_path(settings)))
    from app import khpv

    khpv.clear_cache()
    _write_khpv(
        settings,
        mode="observe",
        legal_status="announced",
        caps=[
            {
                "fuel": "e10",
                "value_eur_l": 1.799,
                "valid_from": "2027-01-01T12:00",
                "source": "MTS-K",
            },
        ],
    )
    _publish(settings, _evidence_row())
    body = evaluate_decide(_live(settings, price="1.859"), dict(CITY_PARAMS))

    blocking = body.get("blocking_reasons") or []
    assert "price_cap_unknown" not in blocking
    assert "price_cap_stale" not in blocking
    assert "price_cap_exceeded" not in blocking
    assert body["khpv"]["mode"] == "observe"
    assert body["khpv"]["notice"]


def test_off_mode_has_no_khpv_blockers(monkeypatch, settings):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    from app import khpv

    khpv.clear_cache()
    _publish(settings, _evidence_row())
    body = evaluate_decide(_live(settings, price="1.859"), dict(CITY_PARAMS))

    blocking = body.get("blocking_reasons") or []
    assert not any(code.startswith("price_cap") for code in blocking)
    assert body["khpv"]["mode"] == "off"
    assert body["khpv"]["active"] is False


def test_action_valid_until_bounded_by_cap_change(monkeypatch, settings):
    # Direct unit-level proof for the spec: valid_until must not exceed the
    # next cap change / endkante when KHPV is enforce+active.
    from app.decide import _action_valid_until

    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    from app import khpv

    khpv.clear_cache()
    cfg = khpv.validate_config(
        {
            "schema": 1,
            "mode": "enforce",
            "legal_status": "confirmed",
            "valid_from": "2027-01-01T00:00",
            "valid_until": "2027-03-31T23:59",
            "extended_until": None,
            "fuels": ["e5", "e10", "diesel"],
            "max_cap_age_days": 30,
            "cap_source": {"kind": "manual"},
            "caps": [
                {"fuel": "e10", "value_eur_l": 1.85, "valid_from": "2027-01-01T12:00"},
                {"fuel": "e10", "value_eur_l": 1.75, "valid_from": "2027-01-02T12:00"},
            ],
        }
    )
    now = dt.datetime(2027, 1, 2, 9, 0, tzinfo=dt.timezone.utc)  # 10:00 Berlin
    # price/model fresh enough that cap change is the strictest bound
    station = {"age_minutes": 0.0}
    forecast = {"origin": now.isoformat()}  # fresh model
    out = _action_valid_until(
        station,
        forecast,
        fresh_threshold_minutes=120.0,
        now=now,
        fuel="e10",
        khpv_config=cfg,
    )
    # next cap change is 2027-01-02T12:00 Berlin = 11:00 UTC
    cap_change_utc = dt.datetime(2027, 1, 2, 11, 0, tzinfo=dt.timezone.utc)
    got = dt.datetime.fromisoformat(out)
    assert got <= cap_change_utc
    # and it's actually the cap change (the strictest bound here)
    assert got == cap_change_utc
