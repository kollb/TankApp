from __future__ import annotations

from app.config import Settings
from app.data import LiveData


def _settings(tmp_path):
    return Settings(
        data=tmp_path,
        archive=tmp_path / "raw",
        polling=tmp_path / "polling.json",
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "_netrc",
        static=tmp_path / "web",
    )


def test_health_contains_khpv_block(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_KHPV", raising=False)
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    (tmp_path / "raw").mkdir(parents=True, exist_ok=True)
    data = LiveData(_settings(tmp_path))
    h = data.health()
    assert "khpv" in h
    khpv = h["khpv"]
    assert khpv["mode"] == "off"
    assert khpv["active"] is False
    assert "status" in khpv
    # backward-compatible: existing keys still present
    assert "models" in h
    assert "jobs" in h


def test_health_khpv_observe_warns(tmp_path, monkeypatch):
    monkeypatch.setenv("TANKAPP_KHPV", "observe")
    monkeypatch.delenv("TANKAPP_KHPV_PATH", raising=False)
    monkeypatch.delenv("TANKAPP_REGIMES", raising=False)
    (tmp_path / "raw").mkdir(parents=True, exist_ok=True)
    data = LiveData(_settings(tmp_path))
    h = data.health()
    assert h["khpv"]["mode"] == "observe"
    assert h["khpv"]["status"] == "warn"
