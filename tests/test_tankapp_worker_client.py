"""TankApp-Worker (Client) — Config, HTTP-Vertrag, Job-Verarbeitung.

Geprüft wird der Client als Modul aus ``worker/tankapp_worker.py``: die
Ersteinrichtung ohne Config-Datei, das Bearer-Verhalten des HTTP-Clients und
eine komplette Job-Verarbeitung mit ersetztem ``run_replay_job`` (die echte
Fold-Kette decken die Replay-Tests ab; hier zählt der Vertrag zwischen
Worker und NAS: Bundle rein, Evidenz + Hash als Ergebnis raus).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest
import test_b5_replay_calibration as b5
import test_remote_worker as remote

from app import replay_job as rj
from app.feedback import load_store

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean_replay_flags():
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()
    yield
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()


def _worker_module():
    return remote._worker_module()


def test_config_wird_interaktiv_erstellt_und_gespeichert(tmp_path):
    worker = _worker_module()
    path = tmp_path / "tankapp-worker.json"
    answers = iter(["http://nas:1355/", "geheim-token"])
    config, created = worker.load_config(
        path,
        interactive=True,
        input_fn=lambda _prompt: next(answers),
        output=lambda _msg: None,
    )
    assert created is True
    assert config.nas_url == "http://nas:1355"
    assert config.token == "geheim-token"
    assert config.worker_id
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["nas_url"] == "http://nas:1355"
    assert saved["worker_id"] == config.worker_id
    # Zweiter Start liest die Datei — keine Rückfrage, stabile Identität.
    again, created2 = worker.load_config(
        path, interactive=True, input_fn=lambda prompt: "?", output=lambda msg: None
    )
    assert created2 is False
    assert again.worker_id == config.worker_id


def test_config_flags_schlagen_datei_und_fehlen_ohne_interaktiv(tmp_path):
    worker = _worker_module()
    path = tmp_path / "tankapp-worker.json"
    config, _created = worker.load_config(
        path,
        nas_url="http://x:1355",
        token="tok",
        interactive=False,
        output=lambda msg: None,
    )
    assert config.nas_url == "http://x:1355"
    assert config.token == "tok"
    other = tmp_path / "fehlt.json"
    with pytest.raises(ValueError, match="config_missing"):
        worker.load_config(other, interactive=False, output=lambda msg: None)


def test_http_client_sendet_bearer_und_parst_fehler():
    worker = _worker_module()
    seen = {}

    class FakeResponse:
        status = 200

        def read(self):
            return json.dumps({"ok": True}).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request, timeout=None):
        seen["auth"] = request.get_header("Authorization")
        seen["url"] = request.full_url
        return FakeResponse()

    client = worker.HttpClient("http://nas:1355/", "tok-123", opener=opener)
    answer = client.heartbeat({"worker_id": "w1"})
    assert answer == {"ok": True}
    assert seen["auth"] == "Bearer tok-123"
    assert seen["url"] == "http://nas:1355/api/lab/worker/heartbeat"
    assert worker.recommended_workers(16) == 14
    assert worker.recommended_workers(2) == 1
    assert worker.version_is_newer("0.94.0", "0.93.1")
    assert not worker.version_is_newer("0.93.1", "0.94.0")


def test_worker_verarbeitet_job_und_liefert_pruefbaren_import(tmp_path, monkeypatch):
    worker = _worker_module()
    nas = remote._setup(tmp_path, second=False)
    res = remote._start_remote(nas)
    remote.rj.poll_worker_job(nas, "w1")
    bundle = remote.rj.build_replay_bundle(
        nas, res["job_id"], worker_id="w1", dataset=remote._tiny_dataset()
    )
    entry = b5._replay_entry("2026-07-02", 0.9, "win", context=b5.CTX)
    calls: dict = {}

    def fake_run_replay_job(settings, **kwargs):
        calls.update(kwargs)
        kwargs["progress"].phase("replay_simulate", total=3, message="3 Tage")
        kwargs["on_checkpoint"]({"cursor": "2026-07-02", "done": 2, "total": 3})
        kwargs["progress"].step(3, label="Tag 3/3 · 2026-07-03")
        rj.record_evidence(settings, [entry])
        return {
            "status": "ok",
            "from_date": "2026-07-01",
            "to_date": "2026-07-03",
            "days_total": 3,
            "days_ok": 3,
            "days_error": 0,
            "duration_s": 1.5,
        }

    monkeypatch.setattr(rj, "run_replay_job", fake_run_replay_job)
    captured: dict = {}

    class FakeClient:
        def progress(self, payload):
            captured.setdefault("progress", []).append(payload)
            return {"pause_requested": False}

        def import_result(self, payload):
            captured["import"] = payload
            return {"written": 1, "skipped": 0}

    config = worker.WorkerConfig(nas_url="http://nas:1355", token="tok", worker_id="w1")
    pause_event = threading.Event()
    outcome = worker.run_job(
        FakeClient(),  # type: ignore[arg-type]
        config,
        {"job_id": res["job_id"], "plan_key": res["plan_key"]},
        bundle,
        pause_event,
        output=lambda msg: None,
    )
    assert outcome["status"] == "ok"
    # Der Worker übergibt den Datensatz aus dem Bundle (nie ``None`` → kein
    # Influx-Versuch auf dem Client) und seine Kern-Empfehlung.
    assert calls["dataset"] is not None
    assert calls["n_workers"] == worker.recommended_workers()
    assert callable(calls["pause_check"])
    payload = captured["import"]
    assert payload["status"] == "ok"
    assert payload["plan_key"] == res["plan_key"]
    assert payload["schema_hash"] == rj.replay_schema_hash()
    expected = rj.result_hash(
        payload["entries"],
        payload["summary"],
        payload["checkpoint"],
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=payload["bundle_hash"],
    )
    assert payload["result_hash"] == expected
    # Und der echte NAS-Import nimmt genau dieses Bundle an.
    imported = rj.import_worker_result(nas, "w1", payload)
    assert imported["written"] == 1
    assert rj.replay_status(nas)["state"] == "success"
    assert len(load_store(nas)["replay"]["settlements"]) == 1
