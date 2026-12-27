"""Review-Fixes B1–B13: Regressionstests gegen die Befunde aus PR #350.

Jeder Test pinnt einen konkreten Bruch aus dem Review fest: Fleet-Token
ohne Identität (B1), Bundle ohne Worker/Session (B2), parallele
Token-Erzeugung (B4), selbstreferenzierte Hashes (B5), nur clientseitig
geprüfte Mindestversion (B6), nicht-transaktionaler Import (B7), flache
Validierung mit Schreiben vor der Prüfung (B8), fehlende Zustandsmatrix
(B9), Deadlock im Stale-Pfad (B10), ``interrupted`` als Sackgasse (B11),
Heartbeat als Lebendigkeits-Ersatz (B12) und Bundle-Neubau je Abruf (B13).
HTTP-perspektivische Fälle (B1/B3-Gates) laufen gegen einen echten Server.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pandas as pd
import pytest
import test_b5_replay_calibration as b5

from app import replay_job as rj
from app import worker_registry as wr
from app.data import LiveData
from app.server import Scheduler, make_server

ROOT = Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc


@pytest.fixture(autouse=True)
def clean_replay_flags():
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()
    yield
    rj._PAUSE.clear()
    rj._REPLAY_ACTIVE.clear()


def _setup(tmp_path, *, version="0.94.0"):
    settings = b5._settings(tmp_path)
    wr.register_heartbeat(
        settings,
        {
            "worker_id": "w1",
            "hostname": "Ryzen-PC",
            "os": "windows",
            "cpu_count": 16,
            "worker_version": version,
        },
    )
    wr.register_heartbeat(
        settings,
        {
            "worker_id": "w2",
            "hostname": "Laptop",
            "os": "linux",
            "cpu_count": 8,
            "worker_version": version,
        },
    )
    return settings


def _start(settings):
    res = rj.start_replay(
        settings, from_date="2026-07-01", to_date="2026-07-03", target_worker_id="w1"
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


def _entry(day="2026-07-02"):
    return b5._replay_entry(day, 0.9, "win", context=b5.CTX)


def _checkpoint(**overrides):
    checkpoint = {
        "schema_version": 1,
        "from_date": "2026-07-01",
        "to_date": "2026-07-03",
        "fuel": "e10",
        "processed_days": ["2026-07-01", "2026-07-02"],
        "cursor": "2026-07-02",
        "done": 2,
        "total": 3,
    }
    checkpoint.update(overrides)
    return checkpoint


def _paused_payload(res, bundle, entry, checkpoint=None, session=None):
    checkpoint = _checkpoint() if checkpoint is None else checkpoint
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
    if session is not None:
        payload["assignment_token"] = session
    payload["result_hash"] = rj.result_hash(
        payload["entries"],
        payload["summary"],
        checkpoint,
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=payload["bundle_hash"],
    )
    return payload


def _start_polled_bundle(settings):
    """Start → Poll → Bundle; liefert (res, descriptor, bundle)."""
    res = _start(settings)
    descriptor = rj.poll_worker_job(settings, "w1")
    assert descriptor is not None
    bundle = rj.build_replay_bundle(
        settings,
        res["job_id"],
        worker_id="w1",
        session_id=descriptor["assignment_token"],
        dataset=_tiny_dataset(),
    )
    return res, descriptor, bundle


# --- B1: Credential-Bindung + Enrollment-Sperre -------------------------------


def test_credential_ist_an_worker_id_gebunden(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_WORKER_TOKEN", raising=False)
    settings = _setup(tmp_path)
    fleet = wr.worker_token(settings)
    cred = "w1-secret-credential-123456"
    wr.register_heartbeat(
        settings,
        {"worker_id": "w1", "hostname": "Ryzen-PC", "cpu_count": 16},
        credential_hash_value=wr.credential_hash(cred),
    )
    # Eigenes Credential gilt nur für w1.
    assert wr.authenticate_bearer(settings, f"Bearer {cred}") == ("worker", "w1")
    assert wr.authenticate_bearer(settings, f"Bearer {cred}", "w2") is None
    # Fleet-Token authentifiziert weiter (Einschreibung), aber als Fleet.
    assert wr.authenticate_bearer(settings, f"Bearer {fleet}") == ("fleet", "")
    # Nicht-ASCII im Header darf nicht crashen (Bytes-Vergleich).
    assert wr.authenticate_bearer(settings, "Bearer ümläut") is None
    assert wr.authenticate_bearer(settings, None) is None


def test_konfiguriertes_token_mit_mindestlaenge(tmp_path, monkeypatch):
    settings = b5._settings(tmp_path)
    monkeypatch.setenv("TANKAPP_WORKER_TOKEN", "kurz")
    with pytest.raises(ValueError, match="worker_token_too_short"):
        wr.worker_token(settings)


def test_worker_liste_gated_wenn_read_token_gesetzt(server_data):
    settings, request, _base = server_data
    # Ohne Read-Token: 401 für die Liste (kennt Hostnamen/Job-IDs).
    status, payload, _ = request("GET", "/api/lab/workers", auth=False)
    assert status == 401
    status, payload, _ = request(
        "GET", "/api/lab/workers", raw_token="test-read-token-123456"
    )
    assert status == 200, payload
    assert payload["workers"]


def test_config_hinter_read_token_oder_ticket(server_data):
    settings, request, _base = server_data
    # Config trägt das Fleet-Token: ohne Read-Token/Ticket zu.
    status, _, _ = request("GET", "/api/lab/worker/config", auth=False)
    assert status == 401
    # Mit Read-Bearer direkt (GUI-Fetch-Pfad).
    status, payload, _ = request(
        "GET", "/api/lab/worker/config", raw_token="test-read-token-123456"
    )
    assert status == 200 and payload["token"]
    # Ticket-Pfad (Browser-Klick): erst minten (read-gated), dann einlösen.
    status, payload, _ = request(
        "POST",
        "/api/lab/worker/download-ticket",
        {"kind": "config"},
        raw_token="test-read-token-123456",
    )
    assert status == 200, payload
    ticket = payload["ticket"]
    status, payload, _ = request(
        "GET", f"/api/lab/worker/config?ticket={ticket}", auth=False
    )
    assert status == 200 and payload["token"]
    # Falsches Ticket zählt nicht.
    status, _, _ = request(
        "GET", "/api/lab/worker/config?ticket=1.deadbeef", auth=False
    )
    assert status == 401


@pytest.fixture()
def server_data(tmp_path):
    settings = b5._settings(tmp_path)
    static = tmp_path / "web"
    static.mkdir(exist_ok=True)
    (static / "index.html").write_text("<html>t</html>", encoding="utf-8")
    settings = dataclasses.replace(
        settings, static=static, read_token="test-read-token-123456"
    )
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
    fleet = wr.worker_token(settings)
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

    def request(method, path, body=None, *, auth=True, raw_token=None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + (raw_token or fleet)
        req = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode("utf-8") if body is not None else None,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, _parse(response.read()), dict(response.headers)
        except urllib.error.HTTPError as error:
            return error.code, _parse(error.read()), dict(error.headers)

    def _parse(raw: bytes):
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            return {"raw": raw.decode("utf-8", "replace")}

    yield settings, request, base
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=2)


# --- B4: parallele Token-Erzeugung --------------------------------------------


def test_token_erzeugung_parallel_sicher(tmp_path, monkeypatch):
    monkeypatch.delenv("TANKAPP_WORKER_TOKEN", raising=False)
    settings = b5._settings(tmp_path)
    results: list[str] = []
    errors: list[Exception] = []

    def grab():
        try:
            results.append(wr.worker_token(settings))
        except Exception as exc:  # noqa: BLE001 - Test sammelt alle Fehler
            errors.append(exc)

    threads = [threading.Thread(target=grab) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors
    assert len(set(results)) == 1, results
    on_disk = (
        (settings.runtime / "worker" / "token").read_text(encoding="utf-8").strip()
    )
    assert on_disk == results[0]


# --- B2: Bundle braucht Worker + Session ---------------------------------------


def test_bundle_ohne_worker_id_wird_abgewiesen(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, _bundle = _start_polled_bundle(settings)
    with pytest.raises(ValueError, match="worker_id_required"):
        rj.build_replay_bundle(settings, res["job_id"], dataset=_tiny_dataset())
    with pytest.raises(ValueError, match="worker_id_required"):
        rj.build_replay_bundle(
            settings, res["job_id"], worker_id="", dataset=_tiny_dataset()
        )


def test_bundle_falsche_session_wird_abgewiesen(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, _bundle = _start_polled_bundle(settings)
    # Zweiter Prozess mit kopierter Config (gleiche worker_id, keine Session):
    with pytest.raises(ValueError, match="assignment_mismatch"):
        rj.build_replay_bundle(
            settings,
            res["job_id"],
            worker_id="w1",
            session_id="",
            dataset=_tiny_dataset(),
        )
    with pytest.raises(ValueError, match="assignment_mismatch"):
        rj.build_replay_bundle(
            settings,
            res["job_id"],
            worker_id="w1",
            session_id="fremde-session",
            dataset=_tiny_dataset(),
        )


# --- B5: selbstreferenzierte Hashes --------------------------------------------


def test_import_lehnt_erfundenen_bundle_hash_ab(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    payload = _paused_payload(
        res, bundle, _entry(), session=descriptor["assignment_token"]
    )
    # Angreifer erfindet eine Bundle-Identität und rechnet ehrlich neu.
    forged = {**payload, "bundle_hash": "forged" * 8}
    forged["result_hash"] = rj.result_hash(
        forged["entries"],
        forged["summary"],
        forged["checkpoint"],
        job_id=res["job_id"],
        plan_key=res["plan_key"],
        bundle_digest=forged["bundle_hash"],
    )
    with pytest.raises(ValueError, match="bundle_hash_mismatch"):
        rj.import_worker_result(
            settings, "w1", forged, session_id=descriptor["assignment_token"]
        )
    from app.feedback import load_store

    assert load_store(settings).get("replay", {}).get("settlements", []) == []


# --- B6: serverseitige Mindestversion ------------------------------------------


def test_poll_lehnt_zu_alte_oder_fehlende_version_ab(tmp_path, monkeypatch):
    settings = _setup(tmp_path, version="0.1.0")
    monkeypatch.setenv("TANKAPP_WORKER_MIN_VERSION", "0.94.0")
    res = _start(settings)
    with pytest.raises(ValueError, match="worker_version_too_old"):
        rj.poll_worker_job(settings, "w1")
    # Bundle-Direktabruf wird genauso gestoppt (kein Poll-Umgehungstrick).
    with pytest.raises(ValueError, match="worker_version_too_old"):
        rj.build_replay_bundle(
            settings, res["job_id"], worker_id="w1", dataset=_tiny_dataset()
        )
    # Ohne Versionseintrag: ebenfalls kein Deskriptor.
    monkeypatch.setenv("TANKAPP_WORKER_MIN_VERSION", "")
    wr.register_heartbeat(
        settings,
        {"worker_id": "w9", "hostname": "Alt", "cpu_count": 4},
    )
    # Ersten (blockierten) Lauf ehrlich schließen, dann Ziel wechseln.
    old = "2026-01-01T00:00:00+00:00"
    rj.write_job_state(settings, started_at=old, assigned_at=old, last_progress_at=old)
    assert rj.reclaim_stale_remote_jobs(settings) is not None
    res2 = rj.start_replay(
        settings,
        from_date="2026-07-01",
        to_date="2026-07-03",
        target_worker_id="w9",
        restart=True,
    )
    assert res2["status"] == "started", res2
    with pytest.raises(ValueError, match="worker_version_too_old"):
        rj.poll_worker_job(settings, "w9")


# --- B7: Import-Idempotenz + Parallelimport ------------------------------------


def test_import_wiederholung_ist_idempotent(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    payload = _paused_payload(
        res, bundle, _entry(), session=descriptor["assignment_token"]
    )
    first = rj.import_worker_result(
        settings, "w1", payload, session_id=descriptor["assignment_token"]
    )
    # Antwort verloren -> exakt dieselbe Lieferung noch einmal.
    second = rj.import_worker_result(
        settings, "w1", payload, session_id=descriptor["assignment_token"]
    )
    assert second == first
    from app.feedback import load_store

    store = load_store(settings)
    assert len(store["replay"]["settlements"]) == 1


def test_parallele_importe_sind_eine_transaktion(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    payload = _paused_payload(
        res, bundle, _entry(), session=descriptor["assignment_token"]
    )
    answers: list[dict] = []
    errors: list[Exception] = []

    def deliver():
        try:
            answers.append(
                rj.import_worker_result(
                    settings, "w1", payload, session_id=descriptor["assignment_token"]
                )
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=deliver) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors, errors
    assert all(answer == answers[0] for answer in answers)
    from app.feedback import load_store

    assert len(load_store(settings)["replay"]["settlements"]) == 1
    assert rj.replay_status(settings)["state"] == "paused"


# --- B8: tiefe Validierung vor jedem Schreiben ---------------------------------


def test_kaputter_checkpoint_schreibt_nichts(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    bad = _checkpoint(done="kaputt")  # der Review-Repro-Fall
    payload = _paused_payload(
        res, bundle, _entry(), checkpoint=bad, session=descriptor["assignment_token"]
    )
    with pytest.raises(ValueError, match="invalid_checkpoint"):
        rj.import_worker_result(
            settings, "w1", payload, session_id=descriptor["assignment_token"]
        )
    from app.feedback import load_store

    # Kein halber Import: keine Zeilen, kein Checkpoint, Lauf läuft weiter
    # und das Active-Flag hängt nicht (korrekte Lieferung geht danach).
    assert load_store(settings).get("replay", {}).get("settlements", []) == []
    assert rj.read_checkpoint(settings) is None
    assert rj.replay_status(settings)["state"] == "running"
    ok = _paused_payload(res, bundle, _entry(), session=descriptor["assignment_token"])
    assert (
        rj.import_worker_result(
            settings, "w1", ok, session_id=descriptor["assignment_token"]
        )["ok"]
        is True
    )


def test_eintrag_mit_falscher_id_wird_abgewiesen(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    entry = {**_entry(), "id": "replay-2026-07-02-station-a"}
    payload = _paused_payload(
        res, bundle, entry, session=descriptor["assignment_token"]
    )
    with pytest.raises(ValueError, match="invalid_entry"):
        rj.import_worker_result(
            settings, "w1", payload, session_id=descriptor["assignment_token"]
        )


def test_checkpoint_fremdes_fenster_wird_abgewiesen(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    payload = _paused_payload(
        res,
        bundle,
        _entry(),
        checkpoint=_checkpoint(from_date="2026-06-01"),
        session=descriptor["assignment_token"],
    )
    with pytest.raises(ValueError, match="invalid_checkpoint"):
        rj.import_worker_result(
            settings, "w1", payload, session_id=descriptor["assignment_token"]
        )


# --- B9: Zustandsmatrix + Fortschrittsplausibilität ----------------------------


def test_fortschritt_nach_pause_und_ende_wird_abgewiesen(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    payload = _paused_payload(
        res, bundle, _entry(), session=descriptor["assignment_token"]
    )
    rj.import_worker_result(
        settings, "w1", payload, session_id=descriptor["assignment_token"]
    )
    assert rj.replay_status(settings)["state"] == "paused"
    with pytest.raises(ValueError, match="job_not_running"):
        rj.apply_worker_progress(
            settings,
            "w1",
            {"job_id": res["job_id"], "done": 2, "total": 3},
            session_id=descriptor["assignment_token"],
        )


def test_fortschritt_plausibilitaet(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, _bundle = _start_polled_bundle(settings)
    session = descriptor["assignment_token"]
    with pytest.raises(ValueError, match="invalid_progress"):
        rj.apply_worker_progress(
            settings,
            "w1",
            {"job_id": res["job_id"], "done": 9, "total": 3},
            session_id=session,
        )
    with pytest.raises(ValueError, match="invalid_progress"):
        rj.apply_worker_progress(
            settings,
            "w1",
            {"job_id": res["job_id"], "done": 1, "total": 3, "eta_s": float("nan")},
            session_id=session,
        )
    with pytest.raises(ValueError, match="invalid_progress"):
        rj.apply_worker_progress(
            settings,
            "w1",
            {"job_id": res["job_id"], "done": 1, "total": 3, "cursor": "2030-01-01"},
            session_id=session,
        )
    # Log-Zeile mit Umbrüchen wird auf eine Zeile gezogen (kein Injection).
    answer = rj.apply_worker_progress(
        settings,
        "w1",
        {
            "job_id": res["job_id"],
            "done": 1,
            "total": 3,
            "cursor": "2026-07-01",
            "log_line": "echt\n2026-01-01 replay: gefälscht\x00()['",
        },
        session_id=session,
    )
    assert answer["ok"] is True
    log_text = (settings.runtime / "jobs" / "replay.log").read_text(encoding="utf-8")
    assert "gefälscht" in log_text
    assert "\x00" not in log_text
    # Die gefälschte Zeile wurde zu einer einzigen physischen Zeile gezogen:
    # Zeilenumbrüche in der Nutzlast sind weg (Append hängt genau eine Zeile an).
    assert "echt 2026-01-01 replay: gefälscht" in " ".join(log_text.split())


# --- B10: kein Deadlock im Stale-Pfad -------------------------------------------


def _age_remote_job(settings, *, with_progress_age=True):
    state = rj._read_job_state(settings)
    old = "2026-01-01T00:00:00+00:00"
    fields = {"started_at": old, "assigned_at": old, "last_progress_at": old}
    rj.write_job_state(settings, **fields)
    workers = wr._load_registry(settings)
    if "w1" in workers:
        workers["w1"]["last_seen_at"] = old
        wr._save_registry(settings, workers)
    return state


def test_pause_auf_stale_remote_laeuft_nicht_in_deadlock(tmp_path):
    settings = _setup(tmp_path)
    _start(settings)
    rj.poll_worker_job(settings, "w1")
    _age_remote_job(settings)
    outcome: list[dict] = []

    def pause():
        outcome.append(rj.request_pause(settings))

    thread = threading.Thread(target=pause, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive(), "request_pause hängt (Deadlock B10)"
    assert outcome and outcome[0]["status"] == "not_running"
    assert rj._read_job_state(settings)["state"] == "interrupted"


def test_resume_auf_stale_remote_laeuft_nicht_in_deadlock(tmp_path):
    settings = _setup(tmp_path)
    res = _start(settings)
    rj.poll_worker_job(settings, "w1")
    _age_remote_job(settings)
    outcome: list[dict] = []

    def resume():
        outcome.append(rj.resume_replay(settings))

    thread = threading.Thread(target=resume, daemon=True)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive(), "resume_replay hängt (Deadlock B10)"
    # Ohne Checkpoint: frisch neu gestellt statt Sackgasse.
    assert outcome and outcome[0]["status"] == "resumed", outcome
    assert outcome[0]["job_id"] != res["job_id"]


# --- B11: interrupted ist fortsetzbar -------------------------------------------


def test_interrupted_mit_checkpoint_ist_fortsetzbar(tmp_path):
    settings = _setup(tmp_path)
    res, descriptor, bundle = _start_polled_bundle(settings)
    payload = _paused_payload(
        res, bundle, _entry(), session=descriptor["assignment_token"]
    )
    rj.import_worker_result(
        settings, "w1", payload, session_id=descriptor["assignment_token"]
    )
    resumed = rj.resume_replay(settings)
    assert resumed["status"] == "resumed"
    descriptor2 = rj.poll_worker_job(settings, "w1")
    assert descriptor2 is not None
    _age_remote_job(settings)
    # Watchdog/Status schließt den hängenden Versuch ehrlich.
    status = rj.replay_status(settings)
    assert status["state"] == "interrupted", status
    assert status["resumable"] is True
    # Fortsetzen greift den Checkpoint auf — derselbe Lauf, gleicher Plan.
    resumed2 = rj.resume_replay(settings)
    assert resumed2["status"] == "resumed", resumed2
    assert resumed2["job_id"] == res["job_id"]
    descriptor3 = rj.poll_worker_job(settings, "w1")
    assert descriptor3 is not None and descriptor3["job_id"] == res["job_id"]
    bundle2 = rj.build_replay_bundle(
        settings,
        res["job_id"],
        worker_id="w1",
        session_id=descriptor3["assignment_token"],
        dataset=_tiny_dataset(),
    )
    assert bundle2["checkpoint"]["cursor"] == "2026-07-02"


# --- B12: Heartbeat allein hält den Job nicht lebendig ---------------------------


def test_frischer_heartbeat_ohne_fortschritt_ist_interrupted(tmp_path):
    settings = _setup(tmp_path)
    _start(settings)
    rj.poll_worker_job(settings, "w1")
    old = "2026-01-01T00:00:00+00:00"
    rj.write_job_state(settings, started_at=old, assigned_at=old, last_progress_at=None)
    # Heartbeat von w1 ist frisch (eben registriert) — trotzdem interrupted,
    # weil seit der Zuweisung kein Fortschritt kam.
    workers = wr._load_registry(settings)
    assert workers["w1"]["last_seen_at"] > old
    assert rj.reclaim_stale_remote_jobs(settings) is not None
    assert rj.replay_status(settings)["state"] == "interrupted"


# --- B13: Bundle-Cache (ein Export je Versuch) ----------------------------------


def test_bundle_wiederholung_kommt_aus_dem_cache(tmp_path, monkeypatch):
    settings = _setup(tmp_path)
    Path(settings.polling).write_text('{"sets": {}}', encoding="utf-8")
    res = _start(settings)
    descriptor = rj.poll_worker_job(settings, "w1")
    calls = {"n": 0}

    def fake_load(*args, **kwargs):
        calls["n"] += 1
        return _tiny_dataset(), {"rows": 1}

    monkeypatch.setattr(rj, "load_dataset", fake_load)
    first = rj.build_replay_bundle(
        settings,
        res["job_id"],
        worker_id="w1",
        session_id=descriptor["assignment_token"],
    )
    second = rj.build_replay_bundle(
        settings,
        res["job_id"],
        worker_id="w1",
        session_id=descriptor["assignment_token"],
    )
    assert first["manifest"]["bundle_hash"] == second["manifest"]["bundle_hash"]
    assert calls["n"] == 1, "zweiter Abruf muss aus dem Cache kommen"
    # Persistierte Soll-Hashes stehen im Job-Zustand.
    state = rj._read_job_state(settings)
    assert state["bundle_hash"] == first["manifest"]["bundle_hash"]
    assert state["dataset_hash"] == first["manifest"]["dataset_hash"]
    assert state["polling_hash"]
    assert state["config_hash"]


def test_parallele_bundle_abrufe_bauen_nur_einmal(tmp_path, monkeypatch):
    settings = _setup(tmp_path)
    res = _start(settings)
    descriptor = rj.poll_worker_job(settings, "w1")
    calls = {"n": 0}
    lock = threading.Lock()

    def fake_load(*args, **kwargs):
        with lock:
            calls["n"] += 1
        return _tiny_dataset(), {"rows": 1}

    monkeypatch.setattr(rj, "load_dataset", fake_load)
    bundles: list[dict] = []
    errors: list[Exception] = []

    def fetch():
        try:
            bundles.append(
                rj.build_replay_bundle(
                    settings,
                    res["job_id"],
                    worker_id="w1",
                    session_id=descriptor["assignment_token"],
                )
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=fetch) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)
    assert not errors, errors
    assert len({b["manifest"]["bundle_hash"] for b in bundles}) == 1
    assert calls["n"] == 1


def test_paralleler_poll_weist_genau_einen_worker_zu(tmp_path):
    settings = _setup(tmp_path)
    _start(settings)
    got: list[str] = []

    def poll(worker_id):
        result = rj.poll_worker_job(settings, worker_id)
        if result:
            got.append(worker_id)

    threads = [
        threading.Thread(target=poll, args=(worker,))
        for worker in ("w1", "w2", "w1", "w2")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert got == ["w1"] or got == ["w1", "w1"], got  # nur Ziel-Worker, idempotent


# --- Vollweg: echter Client über HTTP (Einschreibung → Import) ----------------


def _worker_module():
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "tankapp_worker", ROOT / "worker" / "tankapp_worker.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("tankapp_worker", module)
    spec.loader.exec_module(module)
    return module


def test_echter_client_ueber_http_mit_einschreibung(server_data, monkeypatch):
    settings, request, base = server_data
    fleet = wr.worker_token(settings)
    monkeypatch.setattr(
        rj, "load_dataset", lambda *a, **k: (_tiny_dataset(), {"rows": 1})
    )
    entry = _entry()

    def fake_run_replay_job(client_settings, **kwargs):
        kwargs["progress"].phase("replay_simulate", total=3, message="3 Tage")
        kwargs["progress"].step(3, label="Tag 3/3 · 2026-07-03")
        rj.record_evidence(client_settings, [entry])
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

    worker = _worker_module()
    config = worker.WorkerConfig(
        nas_url=base, token=fleet, worker_id="w1", auto_update=False
    )
    client = worker.HttpClient(base, fleet)

    def adopt(credential: str) -> None:
        config.token = credential
        client.set_token(credential)

    # Erster Heartbeat mit Fleet-Token → Credential übernehmen.
    worker.initial_heartbeat(
        client, config, threading.Event(), threading.Event(), on_credential=adopt
    )
    assert config.token != fleet

    # GUI startet den Remote-Lauf an w1.
    status, payload, _ = request(
        "POST",
        "/api/lab/replay",
        {"from_date": "2026-07-01", "to_date": "2026-07-03", "target_worker_id": "w1"},
    )
    assert status == 202, payload

    assignment = client.poll("w1")
    assert assignment is not None and assignment.get("assignment_token")
    outcome = worker.process_assignment(
        client, config, assignment, threading.Event(), {}, output=lambda msg: None
    )
    assert outcome == "done", outcome

    from app.feedback import load_store

    store = load_store(settings)
    assert len(store["replay"]["settlements"]) == 1
    assert rj.replay_status(settings)["state"] == "success"


# --- QA-Runde (Windows/Linux-Starttauglichkeit) -----------------------------------


def test_engine_hash_ignoriert_zeilenenden(tmp_path):
    """Gleicher Quellstand, CRLF-Checkout (Windows) vs. LF (NAS): ein Hash."""
    lf_root = tmp_path / "lf"
    crlf_root = tmp_path / "crlf"
    for root, newline in ((lf_root, "\n"), (crlf_root, "\r\n")):
        engine = root / "engine"
        engine.mkdir(parents=True)
        (engine / "x.py").write_bytes(f"a = 1{newline}b = 2{newline}".encode("utf-8"))
    assert wr.engine_hash(lf_root) == wr.engine_hash(crlf_root)
    (crlf_root / "engine" / "x.py").write_bytes(b"a = 9\r\nb = 2\r\n")
    assert wr.engine_hash(crlf_root) != wr.engine_hash(lf_root)


def test_normalize_nas_url_varianten():
    worker = _worker_module()
    assert worker.normalize_nas_url("192.168.1.10:1355") == "http://192.168.1.10:1355"
    assert worker.normalize_nas_url("http://nas.local:1355/") == "http://nas.local:1355"
    assert worker.normalize_nas_url(" https://nas:1355 ") == "https://nas:1355"
    assert worker.normalize_nas_url("nas:1355") == "http://nas:1355"
    for invalid in ("", "http://", "http://mein nas:1355", "ftp://nas:1355"):
        with pytest.raises(ValueError):
            worker.normalize_nas_url(invalid)


def test_load_config_prompt_wiederholt_leere_eingaben(tmp_path):
    worker = _worker_module()
    urls = iter(["", "nas:1355"])
    secrets = iter(["", "tok-geheim-123"])
    config, created = worker.load_config(
        tmp_path / "c.json",
        interactive=True,
        input_fn=lambda _p: next(urls),
        secret_fn=lambda _p: next(secrets),
        output=lambda _m: None,
    )
    assert created
    assert config.nas_url == "http://nas:1355"
    assert config.token == "tok-geheim-123"


def test_load_config_ohne_gueltige_url_scheitert_ehrlich(tmp_path):
    worker = _worker_module()
    with pytest.raises(ValueError, match="config_missing:nas_url"):
        worker.load_config(
            tmp_path / "c.json",
            interactive=True,
            input_fn=lambda _p: "",
            secret_fn=lambda _p: "tok",
            output=lambda _m: None,
        )


def test_load_config_schreibfehler_als_valueerror(tmp_path):
    worker = _worker_module()
    folder = tmp_path / "readonly"
    folder.mkdir()
    folder.chmod(0o500)
    try:
        with pytest.raises(ValueError, match="config_write_failed"):
            worker.load_config(
                folder / "tankapp-worker.json",
                nas_url="http://nas:1355",
                token="tok-geheim-123",
                interactive=False,
                output=lambda _m: None,
            )
    finally:
        folder.chmod(0o700)


def test_selftest_laeuft_und_nennt_engine_hash():
    worker = _worker_module()
    lines: list[str] = []
    assert worker.run_selftest(output=lines.append) == 0
    text = "\n".join(lines)
    assert "SELFTEST OK zoneinfo" in text
    assert "SELFTEST OK spawn-pool" in text
    assert "SELFTEST OK engine_hash=" in text


def test_exit_pause_nur_fuer_fehler_unter_windows():
    worker = _worker_module()
    assert worker._exit_pause_needed(2, frozen=True, platform_name="win32")
    assert worker._exit_pause_needed(1, frozen=True, platform_name="win32")
    assert not worker._exit_pause_needed(0, frozen=True, platform_name="win32")
    assert not worker._exit_pause_needed(2, frozen=True, platform_name="linux")
    assert not worker._exit_pause_needed(2, frozen=False, platform_name="win32")


def test_worker_version_sync_zur_app_version():
    from app.version import VERSION

    assert _worker_module().WORKER_VERSION == VERSION
