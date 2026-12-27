"""Externer Rechen-Worker — Registry, Token, Heartbeat-Offlineregel.

Die Registry ist das „Wer ist da?“ des NAS: Hostname/OS/Kerne/Version je
Worker, offline nach 30 s ohne Heartbeat, aanbehlene Parallelität
``cpu_count - 2``. Das Token ist immer vorhanden (Env oder erzeugte Datei) —
die Worker-Endpunkte sind nie offen.
"""

from __future__ import annotations

import datetime as dt

import pytest
import test_b5_replay_calibration as b5

from app import worker_registry as wr

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


def _heartbeat(worker_id="w1", **extra):
    payload = {
        "worker_id": worker_id,
        "hostname": "Ryzen-PC",
        "os": "windows",
        "cpu_count": 16,
        "worker_version": "0.94.0",
    }
    payload.update(extra)
    return payload


def test_token_aus_env_schlaegt_datei(tmp_path, monkeypatch):
    monkeypatch.setenv("TANKAPP_WORKER_TOKEN", "env-token-1234567890")
    settings = b5._settings(tmp_path)
    assert wr.worker_token(settings) == "env-token-1234567890"
    assert wr.is_authorized(settings, "Bearer env-token-1234567890")
    assert not wr.is_authorized(settings, "Bearer falsch")
    assert not wr.is_authorized(settings, None)
    assert not wr.is_authorized(settings, "")


def test_token_wird_erzeugt_und_bleibt_stabil(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_WORKER_TOKEN", raising=False)
    settings = b5._settings(tmp_path)
    first = wr.worker_token(settings)
    assert len(first) >= 32
    assert wr.worker_token(settings) == first
    path = settings.runtime / "worker" / "token"
    assert path.is_file()
    assert path.read_text(encoding="utf-8").strip() == first


def test_heartbeat_registriert_mit_empfohlenen_kernen(tmp_path):
    settings = b5._settings(tmp_path)
    record = wr.register_heartbeat(settings, _heartbeat(), now=NOW)
    assert record["hostname"] == "Ryzen-PC"
    assert record["recommended_workers"] == 14
    assert record["online"] is True
    assert record["status"] == "idle"
    # Zwei Kerne bleiben für den Menschen vor der Maschine.
    small = wr.register_heartbeat(settings, _heartbeat("w2", cpu_count=2), now=NOW)
    assert small["recommended_workers"] == 1


def test_worker_ohne_heartbeat_ist_offline(tmp_path):
    settings = b5._settings(tmp_path)
    wr.register_heartbeat(settings, _heartbeat(), now=NOW)
    later = NOW + dt.timedelta(seconds=wr.HEARTBEAT_OFFLINE_SECONDS + 1)
    listed = wr.list_workers(settings, now=later)
    assert listed[0]["online"] is False
    assert listed[0]["status"] == "offline"
    # Frischer Heartbeat macht ihn wieder sichtbar (gleiche ID, kein Duplikat).
    wr.register_heartbeat(settings, _heartbeat(), now=later)
    listed = wr.list_workers(settings, now=later)
    assert len(listed) == 1
    assert listed[0]["online"] is True


def test_busy_status_bleibt_online_erhalten(tmp_path):
    settings = b5._settings(tmp_path)
    wr.register_heartbeat(
        settings, _heartbeat(status="busy", active_job_id="job-1"), now=NOW
    )
    record = wr.get_worker(settings, "w1", now=NOW)
    assert record["status"] == "busy"
    assert record["active_job_id"] == "job-1"


def test_heartbeat_ohne_identitaet_wird_abgelehnt(tmp_path):
    settings = b5._settings(tmp_path)
    with pytest.raises(ValueError):
        wr.register_heartbeat(settings, {"cpu_count": 4}, now=NOW)
    with pytest.raises(ValueError):
        wr.register_heartbeat(settings, {"worker_id": "w", "cpu_count": 99999}, now=NOW)


def test_versionsvergleich_und_info(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_WORKER_TOKEN", raising=False)
    assert wr.version_is_newer("0.94.0", "0.93.1")
    assert not wr.version_is_newer("0.93.1", "0.94.0")
    assert not wr.version_is_newer("0.94.0", "0.94.0")
    assert wr.version_is_newer("1.0", "0.99.9")
    settings = b5._settings(tmp_path)
    info = wr.worker_version_info(settings, "0.1.0")
    assert info["update_available"] is True
    assert info["download_url_windows"].endswith("tankapp-worker.exe")
    assert info["download_url_linux"].endswith("tankapp-worker")
    assert len(info["engine_hash"]) == 24


def test_engine_hash_ist_stabil_und_reagiert_auf_aenderung(tmp_path):
    root = tmp_path / "repo"
    (root / "engine").mkdir(parents=True)
    (root / "engine" / "models.py").write_text("x = 1\n", encoding="utf-8")
    first = wr.engine_hash(root)
    assert first == wr.engine_hash(root)
    (root / "engine" / "models.py").write_text("x = 2\n", encoding="utf-8")
    assert wr.engine_hash(root) != first
