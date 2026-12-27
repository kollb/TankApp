"""Externer Rechen-Worker — NAS-Protokoll: Poll, Bundle, Fortschritt, Import.

Geprüft wird der ganze Vertrag ohne HTTP (HTTP steht in
``test_worker_api.py``, der Client in ``test_tankapp_worker_client.py``):
atomare Zuweisung an genau einen Worker, Bundle-Integrität (Hash),
Fortschritt in denselben Job-Zustand wie lokal, Pause/Resume über den
Worker, Import nur mit passendem Plan/Schema/Hash — und kein Teilimport,
wenn eine Prüfung fällt.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pandas as pd
import pytest
import test_b5_replay_calibration as b5

from app import replay_job as rj
from app import worker_registry as wr
from app.feedback import load_store

ROOT = Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc


@pytest.fixture(autouse=True)
def clean_replay_flags():
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()
    yield
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()


def _worker_module():
    spec = importlib.util.spec_from_file_location(
        "tankapp_worker", ROOT / "worker" / "tankapp_worker.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("tankapp_worker", module)
    spec.loader.exec_module(module)
    return module


def _setup(tmp_path, *, second=True):
    settings = b5._settings(tmp_path)
    wr.register_heartbeat(
        settings,
        {
            "worker_id": "w1",
            "hostname": "Ryzen-PC",
            "os": "windows",
            "cpu_count": 16,
            "worker_version": "0.94.0",
        },
    )
    if second:
        wr.register_heartbeat(
            settings,
            {
                "worker_id": "w2",
                "hostname": "Laptop",
                "os": "linux",
                "cpu_count": 8,
                "worker_version": "0.94.0",
            },
        )
    return settings


def _start_remote(settings):
    res = rj.start_replay(
        settings,
        from_date="2026-07-01",
        to_date="2026-07-03",
        target_worker_id="w1",
    )
    assert res["status"] == "started", res
    return res


def _tiny_dataset() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "timestamp": "2026-06-30T10:00:00Z",
                "station_id": "station-a",
                "station_name": "Test",
                "city": "Teststadt",
                "fuel": "E10",
                "price": 1.7,
                "source": "influxdb",
            }
        ]
    )


def _paused_payload(settings, res, bundle, entry):
    checkpoint = {
        "schema_version": 1,
        "from_date": "2026-07-01",
        "to_date": "2026-07-03",
        "fuel": "e10",
        "processed_days": ["2026-07-01", "2026-07-02"],
        "cursor": "2026-07-02",
        "done": 2,
        "total": 3,
        "run_id": res["job_id"],
    }
    payload = {
        "worker_id": "w1",
        "job_id": res["job_id"],
        "plan_key": res["plan_key"],
        "schema_hash": rj.replay_schema_hash(),
        "bundle_hash": bundle["manifest"]["bundle_hash"],
        "status": "paused",
        "entries": [entry],
        "checkpoint": checkpoint,
        "summary": {"status": "paused"},
    }
    payload["result_hash"] = rj.result_hash(
        payload["entries"],
        payload["summary"],
        checkpoint,
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=payload["bundle_hash"],
    )
    return payload


def test_start_verlangt_einen_verbundenen_worker(tmp_path):
    settings = _setup(tmp_path, second=False)
    unknown = rj.start_replay(
        settings, from_date="2026-07-01", target_worker_id="gibts-nicht"
    )
    assert unknown["status"] == "worker_unknown"
    # Heartbeat vor 60 s → offline → kein Start an einen toten Rechner.
    wr.register_heartbeat(
        settings,
        {"worker_id": "w9", "hostname": "Alt", "cpu_count": 4},
        now=dt.datetime.now(UTC) - dt.timedelta(seconds=60),
    )
    offline = rj.start_replay(settings, from_date="2026-07-01", target_worker_id="w9")
    assert offline["status"] == "worker_offline"


def test_poll_weist_atomar_genau_einem_worker_zu(tmp_path):
    settings = _setup(tmp_path)
    res = _start_remote(settings)
    assert rj.poll_worker_job(settings, "w2") is None
    first = rj.poll_worker_job(settings, "w1")
    assert first["job_id"] == res["job_id"]
    assert first["plan_key"] == res["plan_key"]
    # Erneutes Pollen desselben Workers (Retry) ist idempotent, der andere
    # Worker bleibt ausgeschlossen.
    assert rj.poll_worker_job(settings, "w1")["job_id"] == res["job_id"]
    assert rj.poll_worker_job(settings, "w2") is None


def test_bundle_traegt_plan_checkpoint_und_pruefbare_integritaet(tmp_path):
    settings = _setup(tmp_path)
    res = _start_remote(settings)
    rj.poll_worker_job(settings, "w1")
    bundle = rj.build_replay_bundle(
        settings, res["job_id"], worker_id="w1", dataset=_tiny_dataset()
    )
    assert bundle["manifest"]["plan_key"] == res["plan_key"]
    assert bundle["dataset"]["rows"] == 1
    assert bundle["config"]["regimes"]
    worker = _worker_module()
    worker.verify_bundle(bundle)  # kein Fehler
    tampered = {
        **bundle,
        "dataset": {
            "rows": 1,
            "records": [{**bundle["dataset"]["records"][0], "price": 9.99}],
        },
    }
    with pytest.raises(ValueError, match="bundle_dataset_hash"):
        worker.verify_bundle(tampered)
    # Falscher Worker darf das Bundle nicht abholen.
    with pytest.raises(ValueError, match="not_assigned"):
        rj.build_replay_bundle(
            settings, res["job_id"], worker_id="w2", dataset=_tiny_dataset()
        )


def test_fortschritt_fliesst_in_den_lokalen_job_zustand(tmp_path):
    settings = _setup(tmp_path)
    res = _start_remote(settings)
    rj.poll_worker_job(settings, "w1")
    answer = rj.apply_worker_progress(
        settings,
        "w1",
        {
            "job_id": res["job_id"],
            "done": 2,
            "total": 3,
            "cursor": "2026-07-02",
            "eta_s": 300,
            "log_line": "Tag 2/3 · 2026-07-02",
        },
    )
    assert answer["pause_requested"] is False
    status = rj.replay_status(settings)
    assert status["state"] == "running"
    assert status["done"] == 2
    assert status["total"] == 3
    assert status["cursor"] == "2026-07-02"
    assert status["execution"] == "remote"
    assert status["progress"]["step"] == 2
    assert status["progress"]["pct"] > 5.0
    # Fremder Worker darf keinen Fortschritt melden.
    with pytest.raises(ValueError, match="not_assigned"):
        rj.apply_worker_progress(
            settings, "w2", {"job_id": res["job_id"], "done": 3, "total": 3}
        )


def test_pause_resume_und_atomarer_import(tmp_path):
    settings = _setup(tmp_path)
    res = _start_remote(settings)
    rj.poll_worker_job(settings, "w1")
    bundle = rj.build_replay_bundle(
        settings, res["job_id"], worker_id="w1", dataset=_tiny_dataset()
    )
    entry = b5._replay_entry("2026-07-02", 0.9, "win", context=b5.CTX)
    payload = _paused_payload(settings, res, bundle, entry)

    # Pause-Wunsch der GUI erreicht den Worker über die Fortschritt-Antwort.
    assert rj.request_pause(settings)["status"] == "pausing"
    assert rj.remote_pause_requested(settings, "w1") is True
    assert rj.remote_pause_requested(settings, "w2") is False
    progress = rj.apply_worker_progress(
        settings, "w1", {"job_id": res["job_id"], "done": 2, "total": 3}
    )
    assert progress["pause_requested"] is True

    imported = rj.import_worker_result(settings, "w1", payload)
    assert imported["written"] == 1
    assert rj.replay_status(settings)["state"] == "paused"
    checkpoint = rj.read_checkpoint(settings)
    assert checkpoint["cursor"] == "2026-07-02"
    store = load_store(settings)
    assert len(store["replay"]["settlements"]) == 1

    resumed = rj.resume_replay(settings)
    assert resumed["status"] == "resumed"
    assert rj.poll_worker_job(settings, "w1")["job_id"] == res["job_id"]
    assert rj.poll_worker_job(settings, "w2") is None

    # Finaler Import (gleiche Zeile → idempotent übersprungen, kein Duplikat).
    final = {**payload, "status": "ok", "checkpoint": None}
    final["summary"] = {
        "status": "ok",
        "from_date": "2026-07-01",
        "to_date": "2026-07-03",
        "days_total": 3,
        "days_ok": 3,
        "days_error": 0,
    }
    final["result_hash"] = rj.result_hash(
        final["entries"],
        final["summary"],
        None,
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=final["bundle_hash"],
    )
    done = rj.import_worker_result(settings, "w1", final)
    assert done["status"] == "success"
    assert done["skipped"] == 1
    assert rj.read_checkpoint(settings) is None
    assert len(load_store(settings)["replay"]["settlements"]) == 1
    # Exakt dieselbe Lieferung noch einmal (Antwort verloren gegangen):
    # idempotent dieselbe Antwort, kein zweiter Abschluss und kein
    # zweiter Laufbericht.
    runs_before = len(load_store(settings)["replay"].get("runs") or [])
    again = rj.import_worker_result(settings, "w1", final)
    assert again == done
    assert len(load_store(settings)["replay"]["settlements"]) == 1
    assert len(load_store(settings)["replay"].get("runs") or []) == runs_before
    # Eine *andere* Lieferung nach dem Abschluss wird ehrlich abgewiesen.
    other = {**final, "entries": []}
    other["result_hash"] = rj.result_hash(
        other["entries"],
        other["summary"],
        None,
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=other["bundle_hash"],
    )
    with pytest.raises(ValueError, match="job_already_final"):
        rj.import_worker_result(settings, "w1", other)


def test_import_lehnt_fremden_plan_und_kaputten_hash_ohne_schreiben_ab(tmp_path):
    settings = _setup(tmp_path)
    res = _start_remote(settings)
    rj.poll_worker_job(settings, "w1")
    bundle = rj.build_replay_bundle(
        settings, res["job_id"], worker_id="w1", dataset=_tiny_dataset()
    )
    entry = b5._replay_entry("2026-07-02", 0.9, "win", context=b5.CTX)
    payload = _paused_payload(settings, res, bundle, entry)

    wrong_plan = {**payload, "plan_key": "anderer-plan"}
    with pytest.raises(ValueError, match="plan_mismatch"):
        rj.import_worker_result(settings, "w1", wrong_plan)
    broken = {**payload, "result_hash": "0" * 64}
    with pytest.raises(ValueError, match="result_hash_mismatch"):
        rj.import_worker_result(settings, "w1", broken)
    # Kaputte Zeile (Snapshot ohne Pflichtfelder) — mit frisch gerechnetem
    # Hash, damit die tiefe Prüfung an der Reihe ist.
    broken_entry = {**payload, "entries": [{**entry, "snapshot": {"id": "x"}}]}
    broken_entry["result_hash"] = rj.result_hash(
        broken_entry["entries"],
        broken_entry["summary"],
        broken_entry["checkpoint"],
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=broken_entry["bundle_hash"],
    )
    with pytest.raises(ValueError, match="invalid_entry"):
        rj.import_worker_result(settings, "w1", broken_entry)
    # Nichts davon hat geschrieben — der Lauf steht unverändert auf running.
    assert load_store(settings).get("replay", {}).get("settlements", []) == []
    assert rj.replay_status(settings)["state"] == "running"


def test_offline_worker_macht_remote_lauf_interrupted(tmp_path):
    settings = _setup(tmp_path)
    res = _start_remote(settings)
    rj.poll_worker_job(settings, "w1")
    # Alle Lebenszeichen altern lassen: Heartbeat-Eintrag + Job-Zeitstempel.
    state = rj._read_job_state(settings)
    rj.write_job_state(
        settings,
        started_at="2026-01-01T00:00:00+00:00",
        assigned_at="2026-01-01T00:00:00+00:00",
    )
    workers = wr._load_registry(settings)
    workers["w1"]["last_seen_at"] = "2026-01-01T00:00:00+00:00"
    wr._save_registry(settings, workers)
    status = rj.replay_status(settings)
    assert state["job_id"] == res["job_id"]
    assert status["state"] == "interrupted"
    assert status["error_code"] == "worker_offline"
