from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo


from app import khpv

BERLIN = ZoneInfo("Europe/Berlin")


def _base(**overrides):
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
    return khpv.validate_config(cfg)


def _at(text: str) -> dt.datetime:
    # local Berlin wall clock
    return dt.datetime.fromisoformat(text).replace(tzinfo=BERLIN)


def test_is_active_off_false():
    cfg = _base(mode="off")
    assert khpv.is_active(cfg, _at("2027-01-15T12:00")) is False


def test_is_active_observe_inside_window():
    cfg = _base(mode="observe")
    assert khpv.is_active(cfg, _at("2027-01-01T00:00")) is True
    assert khpv.is_active(cfg, _at("2027-03-31T23:30")) is True
    assert khpv.is_active(cfg, _at("2026-12-31T23:59")) is False
    assert khpv.is_active(cfg, _at("2027-04-01T00:00")) is False


def test_is_active_enforce_inside_window():
    cfg = _base(mode="enforce", legal_status="confirmed")
    assert khpv.is_active(cfg, _at("2027-02-01T08:00")) is True


def test_extend_moves_effective_until():
    cfg = _base(
        mode="enforce", legal_status="confirmed", extended_until="2027-06-30T23:59"
    )
    assert khpv.is_active(cfg, _at("2027-04-15T12:00")) is True
    assert khpv.is_active(cfg, _at("2027-07-01T00:00")) is False
    assert khpv.effective_until(cfg).strftime("%Y-%m-%dT%H:%M") == "2027-06-30T23:59"


def test_cap_for_selects_latest_valid_cap():
    cfg = _base(
        mode="enforce",
        caps=[
            {
                "fuel": "e10",
                "value_eur_l": 1.899,
                "valid_from": "2027-01-01T12:00",
                "source": "a",
            },
            {
                "fuel": "e10",
                "value_eur_l": 1.799,
                "valid_from": "2027-01-02T12:00",
                "source": "b",
            },
            {
                "fuel": "e5",
                "value_eur_l": 1.859,
                "valid_from": "2027-01-01T12:00",
                "source": "a",
            },
        ],
    )
    before = _at("2027-01-01T11:59")
    at_first = _at("2027-01-01T12:00")
    at_second = _at("2027-01-02T12:30")
    assert khpv.cap_for(cfg, "e10", before) is None
    assert khpv.cap_for(cfg, "e10", at_first)["value_eur_l"] == 1.899
    assert khpv.cap_for(cfg, "e10", at_second)["value_eur_l"] == 1.799
    # other fuel unaffected
    assert khpv.cap_for(cfg, "e5", at_second)["value_eur_l"] == 1.859
    # diesel missing
    assert khpv.cap_for(cfg, "diesel", at_second) is None


def test_cap_stale_default_7_calendar_days():
    cfg = _base(
        mode="enforce",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.799, "valid_from": "2027-01-01T12:00"},
        ],
    )
    fresh = _at("2027-01-08T12:00")  # 7 days later
    stale = _at("2027-01-09T12:00")  # 8 days later
    cap = khpv.cap_for(cfg, "e10", fresh)
    assert khpv.cap_is_stale(cfg, cap, fresh) is False
    assert khpv.cap_is_stale(cfg, cap, stale) is True


def test_state_for_reports_known_cap():
    cfg = _base(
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
    st = khpv.state_for(cfg, "e10", _at("2027-01-02T10:00"))
    assert st["active"] is True
    assert st["cap_known"] is True
    assert st["cap_eur_l"] == 1.799
    assert st["cap_stale"] is False
