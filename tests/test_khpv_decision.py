from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

from app import khpv
from app.decide import ACTION_BLOCKING_REASONS, _BLOCK_REASON_TEXT
from app.pside import expected_saving, p_better

BERLIN = ZoneInfo("Europe/Berlin")


def _cfg(**overrides):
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
    return dt.datetime.fromisoformat(text).replace(tzinfo=BERLIN)


def test_off_no_blockers_no_clipping():
    cfg = _cfg(mode="off")
    at = _at("2027-01-15T12:00")
    assert khpv.decision_blockers(cfg, "e10", 1.99, at) == []
    minima = [[1.90, 1.95], [1.85, 1.88]]
    assert khpv.clip_minima(minima, None) == minima
    # off means no enforcement
    assert khpv.cap_enforcement_for(cfg, "e10", at) is None


def test_observe_no_blockers_but_notice():
    cfg = _cfg(
        mode="observe",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.799, "valid_from": "2027-01-01T12:00"},
        ],
    )
    at = _at("2027-01-15T12:00")
    assert khpv.decision_blockers(cfg, "e10", 1.99, at) == []
    notice = khpv.notice_for(cfg, "e10", at)
    assert notice is not None
    assert notice["mode"] == "observe"
    assert "beobachtet" in notice["message"].lower()
    # observe must not clip
    assert khpv.cap_enforcement_for(cfg, "e10", at) is None


def test_enforce_with_cap_clips_minima_and_savings():
    cfg = _cfg(
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.799, "valid_from": "2027-01-01T12:00"},
        ],
    )
    at = _at("2027-01-02T12:00")  # fresh (within 7 days)
    # no blockers
    assert khpv.decision_blockers(cfg, "e10", 1.75, at) == []
    cap = khpv.cap_enforcement_for(cfg, "e10", at)
    assert cap is not None
    floor = cap["value_eur_l"]
    # minima contain values above cap
    minima = [[1.85, 1.90, 1.82], [1.88, 1.95, 1.84]]
    clipped = khpv.clip_minima(minima, floor)
    # all clipped values <= floor
    for row in clipped:
        for v in row:
            assert v <= floor + 1e-9
    # savings/p are computed from clipped minima (cap is an upper bound on price)
    anchor = 1.85
    liters = 50.0
    raw_saving = expected_saving(minima, 1, anchor, liters)
    clipped_saving = expected_saving(clipped, 1, anchor, liters)
    # clipping only lowers minima => expected saving cannot decrease
    assert clipped_saving >= raw_saving
    # p_better uses clipped minima too
    raw_p = p_better(minima, 1, anchor, 1.0)
    clipped_p = p_better(clipped, 1, anchor, 1.0)
    # clipping only lowers minima => p(min <= anchor-theta) cannot decrease
    assert clipped_p >= raw_p


def test_enforce_missing_cap_blocks():
    cfg = _cfg(mode="enforce", legal_status="confirmed", caps=[])
    at = _at("2027-01-15T12:00")
    assert khpv.decision_blockers(cfg, "e10", 1.75, at) == ["price_cap_unknown"]


def test_enforce_stale_cap_blocks():
    cfg = _cfg(
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.799, "valid_from": "2027-01-01T12:00"},
        ],
    )
    at = _at("2027-01-20T12:00")  # 19 days old
    assert khpv.decision_blockers(cfg, "e10", 1.75, at) == ["price_cap_stale"]


def test_enforce_exceeded_price_blocks():
    cfg = _cfg(
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.799, "valid_from": "2027-01-01T12:00"},
        ],
    )
    at = _at("2027-01-02T12:00")
    # just above cap + tolerance
    assert khpv.decision_blockers(cfg, "e10", 1.805, at) == ["price_cap_exceeded"]
    # at cap (within tolerance) is ok
    assert khpv.decision_blockers(cfg, "e10", 1.803, at) == []
    assert khpv.decision_blockers(cfg, "e10", 1.799, at) == []


def test_blocking_codes_registered():
    for code in ("price_cap_unknown", "price_cap_stale", "price_cap_exceeded"):
        assert code in ACTION_BLOCKING_REASONS
        assert code in _BLOCK_REASON_TEXT
        assert _BLOCK_REASON_TEXT[code]
    # priority: before regime_check_pending and after model_not_released
    idx = {c: i for i, c in enumerate(ACTION_BLOCKING_REASONS)}
    assert (
        idx["model_not_released"]
        < idx["price_cap_unknown"]
        < idx["price_cap_stale"]
        < idx["price_cap_exceeded"]
        < idx["regime_check_pending"]
    )


def test_window_cap_floor_uses_minimum_across_window():
    cfg = _cfg(
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.85, "valid_from": "2027-01-01T12:00"},
            {"fuel": "e10", "value_eur_l": 1.75, "valid_from": "2027-01-01T14:00"},
        ],
    )
    at = _at("2027-01-01T10:00")
    st = khpv.window_cap_status(
        cfg,
        "e10",
        _at("2027-01-01T12:30"),  # window starts after first cap
        _at("2027-01-01T15:00"),  # window spans the 14:00 cap change
        at,
    )
    assert st["known_throughout"] is True
    assert st["cap_floor"] == 1.75


def test_window_cap_not_continuously_known_blocks_in_enforce():
    cfg = _cfg(
        mode="enforce",
        legal_status="confirmed",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.85, "valid_from": "2027-01-01T14:00"},
            # no cap for 12:00-14:00
        ],
    )
    at = _at("2027-01-01T10:00")
    st = khpv.window_cap_status(
        cfg,
        "e10",
        _at("2027-01-01T12:30"),  # starts before cap is valid
        _at("2027-01-01T15:00"),
        at,
    )
    assert st["known_throughout"] is False
    assert st["unknown_reason"] == "price_cap_unknown"


def test_window_cap_observe_does_not_apply_clipping():
    cfg = _cfg(
        mode="observe",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.85, "valid_from": "2027-01-01T12:00"},
        ],
    )
    at = _at("2027-01-01T13:00")
    st = khpv.window_cap_status(
        cfg, "e10", _at("2027-01-01T12:30"), _at("2027-01-01T15:00"), at
    )
    # observe: not "applicable" for enforcement/clipping
    assert st["applicable"] is False
    assert st["mode"] == "observe"
