from __future__ import annotations

import json

import pytest

from app import khpv


def _base_config(**overrides):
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
    return cfg


def test_default_config_path_uses_runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    settings = type("S", (), {"runtime": tmp_path / "runtime", "data": tmp_path})()
    assert khpv.default_config_path(settings) == tmp_path / "runtime" / "khpv.json"


def test_load_missing_returns_off(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    khpv.clear_cache()
    cfg = khpv.load_config(path=tmp_path / "missing.json")
    assert cfg["mode"] == "off"
    assert cfg["schema"] == 1


def test_validate_rejects_unknown_fields():
    cfg = _base_config(unknown="x")
    with pytest.raises(ValueError, match="unbekannte Felder"):
        khpv.validate_config(cfg)


def test_validate_rejects_bad_mode():
    with pytest.raises(ValueError, match="mode"):
        khpv.validate_config(_base_config(mode="on"))


def test_validate_rejects_bad_fuel():
    with pytest.raises(ValueError, match="fuels"):
        khpv.validate_config(_base_config(fuels=["e10", "petrol"]))


def test_validate_rejects_bad_cap_value():
    cfg = _base_config(
        caps=[
            {
                "fuel": "e10",
                "value_eur_l": 9.99,
                "valid_from": "2027-01-01T12:00",
            }
        ]
    )
    with pytest.raises(ValueError, match="value_eur_l"):
        khpv.validate_config(cfg)


def test_validate_rejects_window_order():
    with pytest.raises(ValueError, match="valid_from"):
        khpv.validate_config(
            _base_config(valid_from="2027-04-01T00:00", valid_until="2027-03-31T23:59")
        )


def test_validate_rejects_extended_before_until():
    with pytest.raises(ValueError, match="extended_until"):
        khpv.validate_config(_base_config(extended_until="2027-03-01T00:00"))


def test_validate_rejects_ambiguous_dst_time():
    # 2027-10-31 02:30 is ambiguous in Europe/Berlin (fall back).
    with pytest.raises(ValueError, match="mehrdeutig|Zeitumstellung"):
        khpv.validate_config(_base_config(valid_from="2027-10-31T02:30"))


def test_validate_rejects_nonexistent_dst_time():
    # 2027-03-28 02:30 does not exist in Europe/Berlin (spring forward).
    with pytest.raises(ValueError, match="existiert nicht|Zeitumstellung"):
        khpv.validate_config(_base_config(valid_from="2027-03-28T02:30"))


def test_effective_until_uses_extended():
    cfg = khpv.validate_config(_base_config(extended_until="2027-06-30T23:59"))
    eff = khpv.effective_until(cfg)
    assert eff.strftime("%Y-%m-%dT%H:%M") == "2027-06-30T23:59"


def test_save_and_load_roundtrip(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    khpv.clear_cache()
    path = tmp_path / "khpv.json"
    cfg = _base_config(mode="observe", legal_status="confirmed")
    khpv.save_config(cfg, path)
    loaded = khpv.load_config(path=path)
    assert loaded["mode"] == "observe"
    assert loaded["legal_status"] == "confirmed"
    # file is valid JSON
    raw = json.loads(path.read_text())
    assert raw["schema"] == 1


def test_save_is_atomic_and_replaces(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    khpv.clear_cache()
    path = tmp_path / "khpv.json"
    khpv.save_config(_base_config(mode="observe"), path)
    khpv.save_config(_base_config(mode="enforce", legal_status="confirmed"), path)
    loaded = khpv.load_config(path=path)
    assert loaded["mode"] == "enforce"
    # no temp files left behind
    leftovers = list(tmp_path.glob("khpv.json.*.tmp"))
    assert leftovers == []


def test_load_env_forces_mode(tmp_path, monkeypatch):
    khpv.clear_cache()
    path = tmp_path / "khpv.json"
    khpv.save_config(_base_config(mode="off"), path)
    monkeypatch.setenv("TANKAPP_KHPV", "enforce")
    loaded = khpv.load_config(path=path)
    assert loaded["mode"] == "enforce"


def test_load_env_forces_off_ignores_file(tmp_path, monkeypatch):
    khpv.clear_cache()
    path = tmp_path / "khpv.json"
    khpv.save_config(_base_config(mode="enforce", legal_status="confirmed"), path)
    monkeypatch.setenv("TANKAPP_KHPV", "off")
    loaded = khpv.load_config(path=path)
    assert loaded["mode"] == "off"


def test_load_env_path_selects_file(tmp_path, monkeypatch):
    khpv.clear_cache()
    path = tmp_path / "custom.json"
    khpv.save_config(_base_config(mode="observe"), path)
    monkeypatch.setenv("TANKAPP_KHPV", str(path))
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    loaded = khpv.load_config()
    assert loaded["mode"] == "observe"


def test_mtime_cache_reloads_on_change(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    khpv.clear_cache()
    path = tmp_path / "khpv.json"
    khpv.save_config(_base_config(mode="observe"), path)
    first = khpv.load_config(path=path)
    assert first["mode"] == "observe"
    # Change file content directly (simulate external CLI write) with new mtime.
    cfg2 = _base_config(mode="enforce", legal_status="confirmed")
    path.write_text(json.dumps(cfg2))
    # Ensure mtime changes (some filesystems have coarse mtime).
    import os

    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 2))
    second = khpv.load_config(path=path)
    assert second["mode"] == "enforce"
