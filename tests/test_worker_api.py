"""Externer Rechen-Worker — HTTP-Oberfläche (Auth, Poll, Bundle, Import).

Der Vertrag auf der Leitung: ohne Worker-Token ist alles zu (401), mit
Bearer laufen Heartbeat/Poll/Bundle/Progress/Import; GUI-Liste und
Downloads sind die bewusst offenen Seiten (kein Geheimnis darin). Dazu der
Start mit ``target_worker_id`` über den bestehenden Labor-Endpunkt.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import urllib.error
import urllib.request

import pytest
import test_b5_replay_calibration as b5
import test_remote_worker as remote

from app import replay_job as rj
from app import worker_registry as wr
from app.data import LiveData
from app.server import Scheduler, make_server

UTC = dt.timezone.utc


@pytest.fixture(autouse=True)
def clean_replay_flags():
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()
    yield
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@pytest.fixture()
def server(tmp_path):
    settings = b5._settings(tmp_path)
    # Server braucht eine Static-Datei (wie in test_b5_replay_calibration).
    static = tmp_path / "web"
    static.mkdir(exist_ok=True)
    (static / "index.html").write_text("<html>t</html>", encoding="utf-8")
    import dataclasses

    settings = dataclasses.replace(settings, static=static)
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
    data = LiveData(
        settings,
        query=lambda *_: [],
        clock=lambda: dt.datetime(2026, 12, 27, 10, 0, tzinfo=UTC),
    )
    data.jobs_enabled = True
    data.scheduler = Scheduler(settings)
    httpd = make_server(settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    token = wr.worker_token(settings)

    def request(method, path, body=None, *, auth=True, raw_token=None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + (raw_token or token)
        req = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                raw = response.read()
                return response.status, _parse(raw), dict(response.headers)
        except urllib.error.HTTPError as error:
            raw = error.read()
            return error.code, _parse(raw), dict(error.headers)

    def _parse(raw: bytes):
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return {"raw": raw.decode("utf-8", "replace")}

    yield settings, token, request, base
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=2)


def test_heartbeat_und_version_verlangen_das_token(server):
    settings, token, request, _base = server
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/heartbeat",
        {"worker_id": "w2", "hostname": "Laptop", "cpu_count": 8},
        auth=False,
    )
    assert status == 401 and payload["error_code"] == "unauthorized"
    status, payload, headers = request(
        "POST",
        "/api/lab/worker/heartbeat",
        {"hostname": "Laptop", "cpu_count": 8},
        raw_token="falsch",
    )
    assert status == 401
    assert "Bearer" in headers.get(
        "Www-Authenticate", headers.get("WWW-Authenticate", "")
    )
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/heartbeat",
        {
            "worker_id": "w2",
            "hostname": "Laptop",
            "os": "linux",
            "cpu_count": 8,
            "worker_version": "0.1.0",
        },
    )
    assert status == 200, payload
    assert payload["recommended_workers"] == 6
    assert payload["update"]["update_available"] is True
    # Erster Heartbeat mit dem Fleet-Token schreibt ein eigenes Credential
    # (einmalig in der Antwort) — ab dann genügt das Fleet-Token nicht mehr.
    assert payload.get("worker_credential")
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/heartbeat",
        {"worker_id": "w2", "hostname": "Laptop", "cpu_count": 8},
    )
    assert status == 401 and payload["error_code"] == "unauthorized"
    status, payload, _ = request(
        "GET", "/api/lab/worker/version?version=0.1.0", auth=False
    )
    assert status == 401
    status, payload, _ = request("GET", "/api/lab/worker/version?version=0.1.0")
    assert status == 200 and payload["latest_version"]


def test_worker_liste_ist_offen_aber_ohne_token(server):
    settings, token, request, _base = server
    status, payload, _ = request("GET", "/api/lab/workers", auth=False)
    assert status == 200
    workers = {w["worker_id"]: w for w in payload["workers"]}
    assert workers["w1"]["hostname"] == "Ryzen-PC"
    assert workers["w1"]["recommended_workers"] == 14
    assert payload["downloads"]["windows"].endswith("tankapp-worker.exe")
    raw = json.dumps(payload)
    assert token not in raw


def test_remote_lauf_ueber_http_komplett(server, monkeypatch):
    settings, token, request, _base = server
    monkeypatch.setattr(
        rj, "load_dataset", lambda *a, **k: (remote._tiny_dataset(), {"rows": 1})
    )
    status, payload, _ = request(
        "POST",
        "/api/lab/replay",
        {
            "from_date": "2026-07-01",
            "to_date": "2026-07-03",
            "target_worker_id": "w1",
        },
    )
    assert status == 202, payload
    assert payload["execution"] == "remote"
    job_id = payload["job_id"]

    # Einschreibung: erster Heartbeat mit Fleet-Token → eigenes Credential.
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/heartbeat",
        {
            "worker_id": "w1",
            "hostname": "Ryzen-PC",
            "os": "windows",
            "cpu_count": 16,
            "worker_version": "0.94.0",
        },
    )
    assert status == 200, payload
    cred1 = payload["worker_credential"]
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/heartbeat",
        {
            "worker_id": "w2",
            "hostname": "Laptop",
            "os": "linux",
            "cpu_count": 8,
            "worker_version": "0.94.0",
        },
    )
    cred2 = payload["worker_credential"]

    # Poll: ohne Credential gar nicht (Fleet-Token allein reicht nicht),
    # fremder Worker sieht nichts, w1 bekommt Job + Sitzungs-Token.
    status, payload, _ = request(
        "GET", "/api/lab/worker/poll?worker_id=fremd", auth=False
    )
    assert status == 401
    status, payload, _ = request("GET", "/api/lab/worker/poll?worker_id=w2")
    assert status == 401
    status, payload, _ = request(
        "GET", "/api/lab/worker/poll?worker_id=w2", raw_token=cred2
    )
    assert payload["job"] is None
    status, payload, _ = request(
        "GET", "/api/lab/worker/poll?worker_id=w1", raw_token=cred1
    )
    assert payload["job"]["job_id"] == job_id
    session1 = payload["job"]["assignment_token"]
    assert session1

    # Bundle nur mit Credential, Sitzungs-Token und nur für Zugewiesene.
    status, payload, _ = request(
        "GET",
        f"/api/lab/replay/bundle?job_id={job_id}&worker_id=w2&session={session1}",
        raw_token=cred2,
    )
    assert status == 409 and payload["error_code"] == "not_assigned"
    status, payload, _ = request(
        "GET", f"/api/lab/replay/bundle?job_id={job_id}&worker_id=w1", raw_token=cred1
    )
    assert status == 403 and payload["error_code"] == "assignment_mismatch"
    status, bundle, _ = request(
        "GET",
        f"/api/lab/replay/bundle?job_id={job_id}&worker_id=w1&session={session1}",
        raw_token=cred1,
    )
    assert status == 200, bundle
    assert bundle["manifest"]["job_id"] == job_id
    assert bundle["assignment_token"] == session1

    # Fortschritt + Pause über denselben GUI-Knopf wie lokal.
    status, _, _ = request(
        "POST",
        "/api/lab/worker/progress",
        {
            "worker_id": "w1",
            "job_id": job_id,
            "assignment_token": session1,
            "done": 1,
            "total": 3,
            "cursor": "2026-07-01",
        },
        raw_token=cred1,
    )
    assert status == 200
    status, payload, _ = request("POST", "/api/lab/replay/pause", {})
    assert payload["status"] == "pausing"
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/progress",
        {
            "worker_id": "w1",
            "assignment_token": session1,
            "job_id": job_id,
            "done": 2,
            "total": 3,
            "cursor": "2026-07-02",
        },
        raw_token=cred1,
    )
    assert payload["pause_requested"] is True
    status, payload, _ = request("GET", "/api/lab/replay/status", auth=False)
    assert payload["done"] == 2 and payload["execution"] == "remote"

    # Pausierter Import + Fortsetzen + finaler Import.
    entry = b5._replay_entry("2026-07-02", 0.9, "win", context=b5.CTX)
    checkpoint = {
        "from_date": "2026-07-01",
        "to_date": "2026-07-03",
        "fuel": "e10",
        "processed_days": ["2026-07-01", "2026-07-02"],
        "cursor": "2026-07-02",
        "done": 2,
        "total": 3,
    }
    paused = {
        "worker_id": "w1",
        "job_id": job_id,
        "assignment_token": session1,
        "plan_key": bundle["manifest"]["plan_key"],
        "bundle_hash": bundle["manifest"]["bundle_hash"],
        "schema_hash": rj.replay_schema_hash(),
        "status": "paused",
        "entries": [entry],
        "checkpoint": checkpoint,
        "summary": {"status": "paused"},
    }
    paused["result_hash"] = rj.result_hash(
        paused["entries"],
        paused["summary"],
        checkpoint,
        job_id=job_id,
        plan_key=paused["plan_key"],
        bundle_digest=paused["bundle_hash"],
    )
    status, payload, _ = request(
        "POST", "/api/lab/replay/import", paused, raw_token=cred1
    )
    assert status == 200, payload
    status, payload, _ = request("POST", "/api/lab/replay/resume", {})
    assert status == 202 and payload["status"] == "resumed"
    # Fortsetzen stellt den Lauf neu in die Warteschlange — der Worker holt
    # ihn sich per Poll (Zuweisung mit frischem Sitzungs-Token), erst dann
    # darf er wieder liefern.
    status, payload, _ = request(
        "GET", "/api/lab/worker/poll?worker_id=w1", raw_token=cred1
    )
    assert payload["job"]["job_id"] == job_id
    session2 = payload["job"]["assignment_token"]
    assert session2 and session2 != session1

    final = {**paused, "status": "ok", "checkpoint": None, "assignment_token": session2}
    final["summary"] = {"status": "ok", "days_total": 3, "days_ok": 3, "days_error": 0}
    final["result_hash"] = rj.result_hash(
        final["entries"],
        final["summary"],
        None,
        job_id=job_id,
        plan_key=final["plan_key"],
        bundle_digest=final["bundle_hash"],
    )
    status, payload, _ = request(
        "POST", "/api/lab/replay/import", final, raw_token="falsch"
    )
    assert status == 401
    status, payload, _ = request(
        "POST", "/api/lab/replay/import", final, raw_token=cred1
    )
    assert status == 200 and payload["status"] == "success", payload


def test_download_und_einrichtungsdatei(server):
    settings, token, request, base = server
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(
            base + "/api/lab/worker/download/windows", timeout=10
        ) as response:
            assert response.status == 302
    except urllib.error.HTTPError as error:
        assert error.code == 302
        assert "tankapp-worker.exe" in error.headers.get("Location", "")
    # Lokal abgelegtes Binary wird direkt ausgeliefert (kein Redirect).
    downloads = wr.download_dir(settings)
    downloads.mkdir(parents=True, exist_ok=True)
    (downloads / "tankapp-worker").write_bytes(b"fake-binary")
    with opener.open(base + "/api/lab/worker/download/linux", timeout=10) as response:
        assert response.status == 200
        assert response.read() == b"fake-binary"
        assert "tankapp-worker" in response.headers.get("Content-Disposition", "")

    status, payload, headers = request("GET", "/api/lab/worker/config", auth=False)
    assert status == 200, payload
    assert payload["token"] == token
    assert "127.0.0.1" in payload["nas_url"]
    assert "tankapp-worker.json" in headers.get("Content-Disposition", "")


def test_start_an_offline_worker_ist_409(server):
    _settings, _token, request, _base = server
    status, payload, _ = request(
        "POST",
        "/api/lab/replay",
        {"from_date": "2026-07-01", "target_worker_id": "unbekannt"},
    )
    assert status == 409
    assert payload["error_code"] == "worker_unknown"
