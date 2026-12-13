from __future__ import annotations

from app import khpv
from app.regimes import DEFAULT_REGIMES


def _base(**overrides):
    cfg = {
        "schema": 1,
        "mode": "observe",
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


def test_off_produces_no_entries():
    assert khpv.regime_entries(_base(mode="off")) == ()


def test_observe_produces_start_and_end_edges():
    entries = khpv.regime_entries(_base(mode="observe"))
    assert len(entries) == 2
    start, end = entries
    assert start["kind"] == "price_cap"
    assert start["announced_local"] == "2027-01-01T00:00"
    assert start["status"] == "announced"
    assert start["announced_value"] is None
    assert start["source"] == "KHPV-Entwurf 02.12.2026"
    assert end["kind"] == "price_cap"
    assert end["announced_local"] == "2027-04-01T00:00"
    assert end["source"] == "KHPV-Ende"


def test_enforce_confirmed_marks_start_in_force():
    entries = khpv.regime_entries(_base(mode="enforce", legal_status="confirmed"))
    assert entries[0]["status"] == "in_force"
    assert entries[1]["status"] == "announced"


def test_extend_moves_only_endkante():
    base = khpv.regime_entries(_base(mode="enforce", legal_status="confirmed"))
    extended = khpv.regime_entries(
        _base(
            mode="enforce", legal_status="confirmed", extended_until="2027-06-30T23:59"
        )
    )
    assert extended[0] == base[0]
    assert extended[1]["announced_local"] == "2027-07-01T00:00"


def test_startkante_uses_first_cap_valid_from():
    cfg = _base(
        mode="enforce",
        caps=[
            {"fuel": "e10", "value_eur_l": 1.799, "valid_from": "2027-01-01T12:00"},
            {"fuel": "e5", "value_eur_l": 1.859, "valid_from": "2027-01-02T12:00"},
        ],
    )
    entries = khpv.regime_entries(cfg)
    assert entries[0]["announced_local"] == "2027-01-01T12:00"


def test_default_2026_regimes_unchanged():
    # The four known default entries remain intact (tax steps), including 2027-01-01.
    stamps = [e["announced_local"] for e in DEFAULT_REGIMES]
    assert stamps == [
        "2026-05-01T00:00",
        "2026-07-01T00:00",
        "2026-10-01T00:00",
        "2027-01-01T00:00",
    ]
    assert all(e["kind"] == "tax_step" for e in DEFAULT_REGIMES)
    assert DEFAULT_REGIMES[-1]["announced_value"] == 17.0
    assert DEFAULT_REGIMES[-1]["source"] == "Ende des Tankrabatts 2026"
