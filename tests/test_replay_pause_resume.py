"""A21-B5.5 — „Historie nachrechnen“ pausieren und fortsetzen.

Ein Replay über 150–240 Tage läuft Stunden. Bisher gab es nur „starten“ und
„laufen lassen“: Wer den NAS brauchte, musste den Lauf abschießen — und
verlor den Fortschritt, weil der Job keinen Checkpoint kannte.

Diese Tests halten die drei Zusagen fest:

1. **Pause ist kooperativ.** Der laufende Tag wird zu Ende gerechnet und
   persistiert; erst am nächsten Tages-Checkpoint hält der Worker an. Der
   Zustand läuft ``running → pausing → paused``, nie ``running → tot``.
2. **Resume rechnet ab dem Cursor.** Bereits abgerechnete Tage stehen im
   Checkpoint und werden nicht ein zweites Mal gerechnet — auch nicht nach
   einem Frontend-Reload, der nur den Job-Zustand liest.
3. **Die Knöpfe sind idempotent.** Pause auf einem pausierten Lauf ist
   derselbe Zustand (kein Absturz), Fortsetzen ohne Checkpoint sagt ehrlich
   „nichts fortzusetzen“.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import Future
from pathlib import Path

import pandas as pd
import pytest
import test_b5_replay_calibration as b5

from app import replay_job
from app.data import LiveData, public_job
from app.replay import ReplayFold
from app.server import Scheduler, make_server
from engine.config import Config

UTC = dt.timezone.utc


@pytest.fixture(autouse=True)
def clean_replay_flags():
    """Prozess-Flags des Replays sind global — jeder Test startet sauber."""
    replay_job._PAUSE.clear()
    replay_job._REPLAY_ACTIVE.clear()
    yield
    replay_job._PAUSE.clear()
    replay_job._REPLAY_ACTIVE.clear()


def _fold(origin, **extra) -> ReplayFold:
    return ReplayFold(
        origin=origin.isoformat(),
        day=origin.tz_convert("Europe/Berlin").date().isoformat(),
        origin_hour=12,
        fuel="e10",
        pooling="shared",
        model_contract=b5.CTX["model_contract"],
        horizon_hours=168,
        data_quality="voll",
        regime_ref=None,
        **extra,
    )


def _evidence(day: str, context: dict) -> dict:
    entry = b5._replay_entry(day, 0.9, "win", context=context)
    return {
        "snapshot": entry["snapshot"],
        "status": "ok",
        **{
            key: entry[key] for key in ("settled_at", "p_emit", "p_realized", "outcome")
        },
    }


def _run(settings, monkeypatch, calls: list[str], **kwargs) -> tuple[dict, list[str]]:
    """``run_replay_job`` mit einem Fake-Fold, der seine Tage protokolliert."""

    def fake_fold(*, origin, calibrated_pass, **_kwargs):
        assert calibrated_pass is True
        day = origin.tz_convert("Europe/Berlin").date().isoformat()
        calls.append(day)
        return _fold(origin, evidence=_evidence(day, b5.CTX), calibration_note="raw")

    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    data = pd.DataFrame(
        [{"timestamp": "2026-06-01T00:00Z", "station_id": "a", "price": 1.7}]
    )
    result = replay_job.run_replay_job(
        settings,
        dataset=data,
        settings_factory=b5._factory(data),
        cfg=Config(),
        calibrate=False,
        today=dt.date(2026, 11, 29),
        **kwargs,
    )
    return result, calls


# --- 1. Pause am Checkpoint --------------------------------------------------


def test_pause_holds_at_the_day_checkpoint_and_keeps_everything_it_computed(
    tmp_path, monkeypatch
):
    """``running → pausing → paused``: Der laufende Tag wird fertig und bleibt.

    Der Pause-Wunsch kommt nach zwei Tagen. Der dritte Tag beginnt nicht mehr,
    die ersten zwei stehen vollständig im Ledger und im Checkpoint — kein
    halber Fold, keine verlorene Evidenz.
    """
    settings = b5._settings(tmp_path)
    calls: list[str] = []
    state = {"seen": 0}

    def pause_check() -> bool:
        # Erster Aufruf: noch nicht pausieren — der Lauf soll anlaufen.
        state["seen"] += 1
        return state["seen"] > 2

    result, calls = _run(
        settings,
        monkeypatch,
        calls,
        from_date="2026-07-01",
        to_date="2026-07-05",
        pause_check=pause_check,
    )

    assert result["status"] == "paused"
    assert calls == ["2026-07-01", "2026-07-02"]
    assert (result["done"], result["total"], result["cursor"]) == (
        2,
        5,
        "2026-07-02",
    )
    # Der Zustand ist ehrlich: ``paused``, nicht ``failed``/``success``.
    from app.feedback import load_store

    settlements = load_store(settings)["replay"]["settlements"]
    assert len(settlements) == 2
    assert {row["replay_day"] for row in settlements} == {"2026-07-01", "2026-07-02"}

    checkpoint = replay_job.read_checkpoint(settings)
    assert checkpoint is not None
    assert checkpoint["cursor"] == "2026-07-02"
    assert checkpoint["processed_days"] == ["2026-07-01", "2026-07-02"]
    assert (checkpoint["done"], checkpoint["total"]) == (2, 5)
    assert checkpoint["from_date"] == "2026-07-01"
    # Das Fenster wird festgehalten: Ein fortgesetzter Lauf darf nach
    # Mitternacht nicht plötzlich ein anderes (gewachsenes) Fenster haben.
    assert checkpoint["to_date"] == "2026-07-05"
    assert checkpoint["fuel"] == "e10"
    assert checkpoint["paused_at"]


def test_pause_result_carries_the_partial_report(tmp_path, monkeypatch):
    """Ein pausierter Lauf meldet seinen Teilstand — nicht 0 und nicht „fertig“."""
    settings = b5._settings(tmp_path)
    calls: list[str] = []
    state = {"seen": 0}

    def pause_check() -> bool:
        state["seen"] += 1
        return state["seen"] > 1

    result, _ = _run(
        settings,
        monkeypatch,
        calls,
        from_date="2026-07-01",
        to_date="2026-07-04",
        pause_check=pause_check,
    )
    assert result["status"] == "paused"
    assert result["days_ok"] == 1
    assert result["evidence_written"] == 1
    assert result["actions"] == {"refuel_now": 1} or result["actions"]
    assert result["degraded"] == []


# --- 2. Resume ab dem Cursor -------------------------------------------------


def test_resume_recomputes_nothing_before_the_cursor(tmp_path, monkeypatch):
    """Fortsetzen rechnet genau die fehlenden Tage — kein Tag doppelt.

    Der erste Lauf pausiert nach zwei Tagen. Der zweite Lauf bekommt den
    Checkpoint, sieht dieselben Origins und **überspringt** die zwei
    abgerechneten Tage; der Abschlussbericht zählt trotzdem alle fünf.
    """
    settings = b5._settings(tmp_path)
    first_calls: list[str] = []
    seen = {"n": 0}

    def pause_check() -> bool:
        seen["n"] += 1
        return seen["n"] > 2

    paused, first_calls = _run(
        settings,
        monkeypatch,
        first_calls,
        from_date="2026-07-01",
        to_date="2026-07-05",
        pause_check=pause_check,
    )
    assert paused["status"] == "paused"
    assert first_calls == ["2026-07-01", "2026-07-02"]

    checkpoint = replay_job.read_checkpoint(settings)
    second_calls: list[str] = []
    resumed, second_calls = _run(
        settings,
        monkeypatch,
        second_calls,
        from_date="2026-07-01",
        to_date="2026-07-05",
        checkpoint=checkpoint,
    )

    assert resumed["status"] == "ok"
    assert second_calls == ["2026-07-03", "2026-07-04", "2026-07-05"]
    # Der Bericht des fortgesetzten Laufs umfasst den ganzen Lauf, nicht nur
    # den zweiten Abschnitt — sonst sähe das Gate nach einem Neustart aus.
    assert (resumed["days"], resumed["days_ok"]) == (5, 5)
    assert resumed["evidence_written"] == 5
    from app.feedback import load_store

    settlements = load_store(settings)["replay"]["settlements"]
    assert len(settlements) == 5
    assert len({row["id"] for row in settlements}) == 5
    assert {row["replay_day"] for row in settlements} == {
        f"2026-07-0{day}" for day in range(1, 6)
    }


def test_resume_is_idempotent_even_if_a_day_is_computed_twice(tmp_path, monkeypatch):
    """Doppelte Rechnung schreibt keine zweite Zeile in den Ledger."""
    settings = b5._settings(tmp_path)
    calls: list[str] = []
    seen = {"n": 0}

    def pause_check() -> bool:
        seen["n"] += 1
        return seen["n"] > 1

    _run(
        settings,
        monkeypatch,
        calls,
        from_date="2026-07-01",
        to_date="2026-07-03",
        pause_check=pause_check,
    )
    checkpoint = replay_job.read_checkpoint(settings)
    assert checkpoint is not None
    # Absichtlich ein Tag zu wenig im Checkpoint: Der Lauf rechnet
    # ``2026-07-02`` erneut — der Store-Schlüssel bleibt derselbe.
    checkpoint["processed_days"] = ["2026-07-01"]
    checkpoint["done"] = 1
    again_calls: list[str] = []
    result, again_calls = _run(
        settings,
        monkeypatch,
        again_calls,
        from_date="2026-07-01",
        to_date="2026-07-03",
        checkpoint=checkpoint,
    )
    assert again_calls == ["2026-07-02", "2026-07-03"]
    from app.feedback import load_store

    settlements = load_store(settings)["replay"]["settlements"]
    assert len(settlements) == 3
    assert result["evidence_written"] == 3


def test_progress_reports_the_day_that_was_really_finished(tmp_path, monkeypatch):
    """Fortschritt zählt ab dem Cursor weiter (Tag 3/5, nicht Tag 1/5)."""
    settings = b5._settings(tmp_path)
    calls: list[str] = []
    seen = {"n": 0}

    def pause_check() -> bool:
        seen["n"] += 1
        return seen["n"] > 2

    _run(
        settings,
        monkeypatch,
        calls,
        from_date="2026-07-01",
        to_date="2026-07-05",
        pause_check=pause_check,
    )
    checkpoint = replay_job.read_checkpoint(settings)

    steps: list[tuple[int, str]] = []

    class _Progress:
        def phase(self, *_args, **_kwargs):
            pass

        def step(self, index=None, label=""):
            if index is not None:
                steps.append((index, label))

        def note(self, *_args, **_kwargs):
            pass

        def suspend(self, *_args, **_kwargs):
            pass

        def finish(self, *_args, **_kwargs):
            pass

    _run(
        settings,
        monkeypatch,
        [],
        from_date="2026-07-01",
        to_date="2026-07-05",
        checkpoint=checkpoint,
        progress=_Progress(),
    )
    assert [index for index, _label in steps] == [3, 4, 5]
    assert steps[-1][1].startswith("Tag 5/5")


# --- 3. Pool: kein harter Abbruch -------------------------------------------


class _FakePool:
    """Pool-Ersatz: Jede Aufgabe ist sofort fertig (Reihenfolge bleibt sichtbar)."""

    def __init__(self):
        self.submitted: list[int] = []

    def submit(self, day):
        self.submitted.append(day)
        future: Future = Future()
        future.set_result(f"ok-{day}")
        return future

    def shutdown(self, **_kwargs):
        pass


def test_pool_starts_no_new_day_after_a_pause_request():
    """Eine Pause stoppt das Nachschieben — laufende Tage werden eingesammelt."""
    pool = _FakePool()
    collected: dict[int, str] = {}
    requests = {"n": 0}

    def pause_check() -> bool:
        requests["n"] += 1
        return requests["n"] > 2

    paused = replay_job._run_pool(
        [(index, index) for index in range(6)],
        lambda _size: pool,
        lambda target, _index, day: target.submit(day),
        collected.__setitem__,
        lambda day, _exc: f"lost-{day}",
        pause_check=pause_check,
        window=2,
    )
    assert paused is True
    # Zwei Tage waren gleichzeitig unterwegs, danach wurde nichts mehr
    # abgegeben: Kein Fold wird abgeschossen, keiner beginnt umsonst.
    assert collected == {0: "ok-0", 1: "ok-1"}
    assert pool.submitted == [0, 1]


def test_pool_without_pause_request_runs_every_day():
    pool = _FakePool()
    collected: dict[int, str] = {}
    paused = replay_job._run_pool(
        [(index, index) for index in range(5)],
        lambda _size: pool,
        lambda target, _index, day: target.submit(day),
        collected.__setitem__,
        lambda day, _exc: f"lost-{day}",
        window=2,
    )
    assert paused is False
    assert collected == {index: f"ok-{index}" for index in range(5)}


# --- 4. Job-Zustand: pausing → paused, Reload, Resume -----------------------


def _fake_job(settings, *, from_date, to_date, progress, pause_check=None, **_):
    """Langsamer Fake-Lauf: reagiert auf Pause wie der echte Job."""
    for day in range(1, 6):
        if pause_check is not None and pause_check():
            replay_job.write_checkpoint(
                settings,
                {
                    "schema_version": 1,
                    "from_date": from_date,
                    "to_date": to_date,
                    "fuel": "e10",
                    "run_id": "run-pause",
                    "started_at": dt.datetime.now(UTC).isoformat(),
                    "active_seconds": 1.0,
                    "total": 5,
                    "done": day - 1,
                    "cursor": f"2026-07-0{day - 1}",
                    "processed_days": [f"2026-07-0{index}" for index in range(1, day)],
                    "paused_at": dt.datetime.now(UTC).isoformat(),
                },
            )
            if progress:
                progress.suspend("paused", f"Pausiert (Tag {day - 1}/5)")
            return {
                "status": "paused",
                "run_id": "run-pause",
                "cursor": f"2026-07-0{day - 1}",
                "done": day - 1,
                "total": 5,
                "paused_at": dt.datetime.now(UTC).isoformat(),
                "from_date": from_date,
                "to_date": to_date,
                "days_total": 5,
                "days_ok": day - 1,
                "days_error": 0,
                "evidence_written": day - 1,
            }
        if progress:
            progress.step(day, label=f"Tag {day}/5 · 2026-07-0{day}")
        time.sleep(0.02)
    if progress:
        progress.finish("success", "fertig")
    return {
        "status": "ok",
        "run_id": "run-pause",
        "from_date": from_date,
        "to_date": to_date,
        "days": 5,
        "days_total": 5,
        "days_ok": 5,
        "days_error": 0,
        "folds_ok": 5,
        "folds_failed": 0,
        "evidence": {"written": 5, "skipped": 0},
        "evidence_written": 5,
        "evidence_skipped": 0,
    }


def _wait_until(predicate, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_pause_request_walks_running_pausing_paused(tmp_path, monkeypatch):
    """Die ganze Kette: laufend → pausiert nach aktuellem Schritt → pausiert."""
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(replay_job, "run_replay_job", _fake_job)

    started = replay_job.start_replay(settings, from_date="2026-07-01")
    assert started["status"] == "started"
    assert _wait_until(
        lambda: (
            json.loads((settings.runtime / "jobs" / "replay.json").read_text()).get(
                "state"
            )
            == "running"
        )
    )

    pause = replay_job.request_pause(settings)
    assert pause["status"] == "pausing"
    assert pause["already"] is False
    # Sofort nach dem Wunsch: ``pausing`` — noch wird gerechnet.
    assert (
        json.loads((settings.runtime / "jobs" / "replay.json").read_text())["state"]
        == "pausing"
    )

    assert _wait_until(lambda: not replay_job.replay_running(settings))
    state = json.loads((settings.runtime / "jobs" / "replay.json").read_text())
    assert state["state"] == "paused"
    assert state["cursor"] == "2026-07-01"
    assert (state["done"], state["total"]) == (1, 5)
    assert state["paused_at"]
    # Der Wunsch ist erledigt: kein `pausing`-Rest im Zustand.
    assert state.get("pause_requested_at") is None

    # Wiederholte Pause: derselbe Zustand, kein Fehler.
    again = replay_job.request_pause(settings)
    assert (again["status"], again["already"]) == ("paused", True)


def test_pause_status_survives_a_frontend_reload(tmp_path, monkeypatch):
    """Nach dem Neuladen liest die GUI Zustand, Cursor und Fortschritt."""
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(replay_job, "run_replay_job", _fake_job)

    replay_job.start_replay(settings, from_date="2026-07-01")
    replay_job.request_pause(settings)
    assert _wait_until(lambda: not replay_job.replay_running(settings))

    # Kein Prozessgedächtnis nötig: alles kommt aus den Dateien.
    payload = public_job(settings, "replay")
    assert payload["state"] == "paused"
    assert payload["cursor"] == "2026-07-01"
    assert (payload["done"], payload["total"]) == (1, 5)
    assert payload["paused_at"]
    # Der Fortschritt bleibt sichtbar (done=False) — ein pausierter Lauf ist
    # nicht beendet.
    assert payload["progress"] is not None
    assert payload["progress"]["state"] == "paused"
    assert payload["progress"]["done"] is False

    status = replay_job.replay_status(settings)
    assert status["state"] == "paused"
    assert status["cursor"] == "2026-07-01"
    assert status["resumable"] is True
    assert status["checkpoint"]["total"] == 5


def test_resume_after_pause_finishes_the_run_and_clears_the_checkpoint(
    tmp_path, monkeypatch
):
    """Fortsetzen startet ab dem gespeicherten Stand und räumt danach auf."""
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    seen: list[dict] = []

    def fake_job(settings, *, from_date, to_date, progress, checkpoint=None, **_):
        seen.append({"from_date": from_date, "checkpoint": checkpoint})
        if progress:
            progress.finish("success", "fertig")
        return {
            "status": "ok",
            "from_date": from_date,
            "to_date": to_date,
            "days": 5,
            "days_total": 5,
            "days_ok": 5,
            "days_error": 0,
            "folds_ok": 5,
            "folds_failed": 0,
            "evidence": {"written": 5, "skipped": 0},
            "evidence_written": 5,
            "evidence_skipped": 0,
        }

    checkpoint = {
        "schema_version": 1,
        "from_date": "2026-07-01",
        "to_date": "2026-07-05",
        "fuel": "e10",
        "run_id": "run-pause",
        "total": 5,
        "done": 2,
        "cursor": "2026-07-02",
        "processed_days": ["2026-07-01", "2026-07-02"],
        "paused_at": dt.datetime.now(UTC).isoformat(),
    }
    replay_job.write_checkpoint(settings, checkpoint)
    replay_job.write_job_state(
        settings,
        state="paused",
        cursor="2026-07-02",
        done=2,
        total=5,
        from_date="2026-07-01",
        paused_at=checkpoint["paused_at"],
        pid=0,
    )
    monkeypatch.setattr(replay_job, "run_replay_job", fake_job)

    resumed = replay_job.resume_replay(settings, wait=True)
    assert resumed["status"] == "success"
    assert seen[0]["from_date"] == "2026-07-01"
    assert seen[0]["checkpoint"]["cursor"] == "2026-07-02"

    state = json.loads((settings.runtime / "jobs" / "replay.json").read_text())
    assert state["state"] == "success"
    assert state.get("paused_at") is None
    assert state["runs"][-1]["status"] == "success"
    # Zu Ende gerechnet: kein Checkpoint mehr, „Fortsetzen“ hat nichts zu tun.
    assert replay_job.read_checkpoint(settings) is None
    assert replay_job.replay_status(settings)["resumable"] is False


def test_resume_while_running_is_refused(tmp_path, monkeypatch):
    """Kein zweiter Schreiber auf demselben Lauf."""
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    release = threading.Event()

    def fake_job(settings, *, from_date, to_date, progress, pause_check=None, **_):
        release.wait(timeout=20)
        if progress:
            progress.finish("success", "fertig")
        return {
            "status": "ok",
            "days": 1,
            "days_total": 1,
            "days_ok": 1,
            "days_error": 0,
            "folds_failed": 0,
        }

    monkeypatch.setattr(replay_job, "run_replay_job", fake_job)
    replay_job.write_checkpoint(
        settings,
        {
            "schema_version": 1,
            "from_date": "2026-07-01",
            "to_date": "2026-07-05",
            "total": 5,
            "done": 2,
            "cursor": "2026-07-02",
            "processed_days": ["2026-07-01", "2026-07-02"],
        },
    )
    try:
        assert (
            replay_job.start_replay(settings, from_date="2026-07-01")["status"]
            == "started"
        )
        outcome = replay_job.resume_replay(settings)
        assert outcome["status"] == "running"
        assert outcome["error_code"] == "job_already_running"
    finally:
        release.set()
        assert _wait_until(lambda: not replay_job.replay_running(settings))


def test_pause_and_resume_without_a_run_are_honest(tmp_path):
    """Nichts zu pausieren, nichts fortzusetzen — kein Absturz, kein Scheinerfolg."""
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)

    pause = replay_job.request_pause(settings)
    assert (pause["status"], pause["error_code"]) == ("not_running", "not_running")

    resume = replay_job.resume_replay(settings)
    assert resume["status"] == "nothing_to_resume"

    status = replay_job.replay_status(settings)
    assert status["state"] == "idle"
    assert status["resumable"] is False
    assert status["cursor"] is None


def test_start_on_a_paused_run_is_not_a_silent_restart(tmp_path, monkeypatch):
    """Ein pausierter Lauf wird nicht stillschweigend von vorn gestartet."""
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    replay_job.write_checkpoint(
        settings,
        {
            "schema_version": 1,
            "from_date": "2026-07-01",
            "to_date": "2026-07-05",
            "total": 5,
            "done": 2,
            "cursor": "2026-07-02",
            "processed_days": ["2026-07-01", "2026-07-02"],
        },
    )
    replay_job.write_job_state(
        settings, state="paused", cursor="2026-07-02", done=2, total=5, pid=0
    )
    outcome = replay_job.start_replay(settings, from_date="2026-07-01")
    assert outcome["status"] == "paused"
    assert outcome["error_code"] == "job_paused"
    assert outcome["cursor"] == "2026-07-02"
    # Der Checkpoint bleibt unangetastet: „Fortsetzen“ ist der richtige Weg.
    assert replay_job.read_checkpoint(settings) is not None

    # Der bewusste Neuanfang verwirft ihn.
    started = replay_job.start_replay(settings, from_date="2026-07-01", restart=True)
    assert started["status"] == "started"
    assert replay_job.read_checkpoint(settings) is None
    assert _wait_until(lambda: not replay_job.replay_running(settings))


def test_orphaned_pausing_run_becomes_interrupted(tmp_path):
    """Ein toter Schreiber im Zustand ``pausing`` ist ein Geist, kein Zustand."""
    settings = b5._settings(tmp_path)
    jobs = settings.runtime / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    (jobs / "replay.json").write_text(
        json.dumps(
            {
                "state": "pausing",
                "started_at": "2026-12-05T10:00:00+00:00",
                "pid": 999_999_999,
                "cursor": "2026-07-02",
            }
        ),
        encoding="utf-8",
    )
    state = replay_job.reclaim_orphaned_replay(settings)
    assert state["state"] == "interrupted"
    assert replay_job.replay_running(settings) is False


# --- 5. HTTP-Endpunkte -------------------------------------------------------


def _http_settings(tmp_path: Path):
    return b5._http_settings(tmp_path)


def _server(tmp_path, monkeypatch):
    settings = _http_settings(tmp_path)
    data = LiveData(
        settings,
        query=lambda *_: [],
        clock=lambda: dt.datetime(2026, 11, 29, 10, 0, tzinfo=UTC),
    )
    data.jobs_enabled = True
    data.scheduler = Scheduler(settings)
    server = make_server(settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return settings, data, server, thread, f"http://127.0.0.1:{server.server_port}"


def _post(base: str, path: str, body=None):
    request = urllib.request.Request(
        base + path,
        data=json.dumps(body or {}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.load(response), response.status
    except urllib.error.HTTPError as error:
        return json.load(error), error.code


def _get(base: str, path: str):
    try:
        with urllib.request.urlopen(base + path, timeout=5) as response:
            return json.load(response), response.status
    except urllib.error.HTTPError as error:
        return json.load(error), error.code


def test_pause_endpoint_contract(tmp_path, monkeypatch):
    """``POST .../pause|resume`` und ``GET .../status``: Codes, nicht Abstürze."""
    settings, data, server, thread, base = _server(tmp_path, monkeypatch)
    calls: list[str] = []
    monkeypatch.setattr(
        replay_job,
        "request_pause",
        lambda _settings: (
            calls.append("pause")
            or {"status": "pausing", "job": "replay", "cursor": "2026-07-02"}
        ),
    )
    monkeypatch.setattr(
        replay_job,
        "resume_replay",
        lambda _settings, **_kwargs: (
            calls.append("resume")
            or {"status": "resumed", "job": "replay", "cursor": "2026-07-02"}
        ),
    )
    try:
        payload, status = _post(base, "/api/lab/replay/pause")
        assert status == 200 and payload["status"] == "pausing"
        # Derselbe Weg über /api/v1 (der GUI-Client präfixt so).
        payload, status = _post(base, "/api/v1/lab/replay/pause")
        assert status == 200 and payload["status"] == "pausing"
        assert calls == ["pause", "pause"]

        payload, status = _post(base, "/api/v1/lab/replay/resume")
        assert status == 202 and payload["status"] == "resumed"

        # Nichts zu pausieren → 409 mit Code, kein 500.
        monkeypatch.setattr(
            replay_job,
            "request_pause",
            lambda _settings: {"status": "not_running", "job": "replay"},
        )
        payload, status = _post(base, "/api/lab/replay/pause")
        assert status == 409 and payload["error_code"] == "not_running"

        monkeypatch.setattr(
            replay_job,
            "resume_replay",
            lambda _settings, **_kwargs: {
                "status": "nothing_to_resume",
                "job": "replay",
            },
        )
        payload, status = _post(base, "/api/lab/replay/resume")
        assert status == 409 and payload["error_code"] == "nothing_to_resume"

        monkeypatch.setattr(
            replay_job,
            "resume_replay",
            lambda _settings, **_kwargs: {"status": "running", "job": "replay"},
        )
        payload, status = _post(base, "/api/lab/replay/resume")
        assert status == 409 and payload["error_code"] == "job_already_running"

        # Status lesen: die knappe Sicht für Pause/Fortsetzen.
        monkeypatch.setattr(
            replay_job,
            "replay_status",
            lambda _settings: {
                "job": "replay",
                "state": "paused",
                "status": "paused",
                "cursor": "2026-07-02",
                "done": 2,
                "total": 5,
                "paused_at": "2026-12-26T10:00:00+00:00",
                "resumable": True,
            },
        )
        payload, status = _get(base, "/api/v1/lab/replay/status")
        assert status == 200
        assert (payload["state"], payload["cursor"], payload["total"]) == (
            "paused",
            "2026-07-02",
            5,
        )

        # Ein Start auf einem pausierten Lauf ist 409 job_paused.
        monkeypatch.setattr(
            replay_job,
            "start_replay",
            lambda _settings, **_kwargs: {
                "status": "paused",
                "job": "replay",
                "cursor": "2026-07-02",
            },
        )
        payload, status = _post(base, "/api/lab/replay", {"from_date": "2026-07-01"})
        assert status == 409 and payload["error_code"] == "job_paused"

        # Ohne Job-Betrieb existieren die Knöpfe nicht.
        data.jobs_enabled = False
        for path in (
            "/api/lab/replay/pause",
            "/api/lab/replay/resume",
            "/api/v1/lab/replay/status",
        ):
            payload, status = (
                _post(base, path) if "status" not in path else _get(base, path)
            )
            assert status == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_status_endpoint_reports_a_paused_run(tmp_path, monkeypatch):
    """Der Status-Endpunkt nennt Zustand, Cursor und Pause-Zeitpunkt."""
    settings, data, server, thread, base = _server(tmp_path, monkeypatch)
    jobs = settings.runtime / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    paused_at = "2026-12-26T09:30:00+00:00"
    (jobs / "replay.json").write_text(
        json.dumps(
            {
                "state": "paused",
                "from_date": "2026-07-01",
                "cursor": "2026-08-14",
                "done": 45,
                "total": 150,
                "paused_at": paused_at,
                "pid": 0,
            }
        ),
        encoding="utf-8",
    )
    replay_job.write_checkpoint(
        settings,
        {
            "schema_version": 1,
            "from_date": "2026-07-01",
            "to_date": "2026-11-28",
            "total": 150,
            "done": 45,
            "cursor": "2026-08-14",
            "processed_days": ["2026-08-14"],
            "paused_at": paused_at,
        },
    )
    try:
        payload, status = _get(base, "/api/lab/replay/status")
        assert status == 200
        assert payload["state"] == "paused"
        assert payload["cursor"] == "2026-08-14"
        assert (payload["done"], payload["total"]) == (45, 150)
        assert payload["paused_at"] == paused_at
        assert payload["resumable"] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# --- 6. Der Halt vor dem ersten Tag -----------------------------------------


def test_pause_before_the_first_day_keeps_a_resumable_checkpoint(tmp_path, monkeypatch):
    """Wer sofort pausiert, hat keinen Tag gerechnet — aber einen Stand.

    Der Checkpoint wird an seiner Struktur erkannt, nicht an gefüllten Tagen.
    Vorher galt ein Stand ohne ``processed_days`` als „nicht vorhanden“: Der
    Job stand auf ``paused``, jeder neue Start wurde mit ``job_paused``
    abgewiesen und „Fortsetzen“ antwortete ``nothing_to_resume`` — eine
    Sackgasse, aus der nur ein Neustart mit Datenverlust führte.
    """
    settings = b5._settings(tmp_path)
    calls: list[str] = []
    result, calls = _run(
        settings,
        monkeypatch,
        calls,
        from_date="2026-07-01",
        to_date="2026-07-05",
        pause_check=lambda: True,
    )

    assert result["status"] == "paused"
    assert result["done"] == 0
    assert calls == []
    stored = replay_job.read_checkpoint(settings)
    assert stored is not None
    assert stored["processed_days"] == []
    assert stored["total"] == 5
    assert stored["from_date"] == "2026-07-01"

    # Derselbe Job-Zustand, den ``_run_replay_thread`` nach einem Halt
    # schreibt (``done=0``, ``cursor=None``): Der Faden selbst wird im
    # Folgetest geprüft.
    replay_job.write_job_state(
        settings,
        state="paused",
        paused_at=stored["paused_at"],
        cursor=None,
        done=0,
        total=5,
        from_date="2026-07-01",
        pid=0,
    )

    status = replay_job.replay_status(settings)
    assert status["status"] == "paused"
    assert status["resumable"] is True
    assert status["done"] == 0


def test_resume_after_a_pause_before_the_first_day_runs_the_whole_window(
    tmp_path, monkeypatch
):
    """Fortsetzen ohne gerechneten Tag rechnet das Fenster — jeden Tag einmal.

    Der Lauf geht durch den echten Hintergrund-Faden und den echten
    ``run_replay_job`` (Datensatz und Fold-Settings gefälscht): Pause vor dem
    ersten Tag, dann ``resume_replay`` — am Ende stehen alle fünf Tage genau
    einmal im Ledger, der Zustand ist ``success`` und der Checkpoint ist weg.
    """
    settings = b5._settings(tmp_path)
    calls: list[str] = []
    first, calls = _run(
        settings,
        monkeypatch,
        calls,
        from_date="2026-07-01",
        to_date="2026-07-05",
        pause_check=lambda: True,
    )
    assert first["status"] == "paused" and calls == []
    assert replay_job.replay_status(settings)["resumable"] is True

    data = pd.DataFrame(
        [{"timestamp": "2026-06-01T00:00Z", "station_id": "a", "price": 1.7}]
    )

    def fake_fold(*, origin, calibrated_pass, **_kwargs):
        assert calibrated_pass is True
        day = origin.tz_convert("Europe/Berlin").date().isoformat()
        calls.append(day)
        return _fold(origin, evidence=_evidence(day, b5.CTX), calibration_note="raw")

    # Der Faden ruft ``run_replay_job`` ohne ``settings_factory`` auf. Auf einer
    # Maschine mit genug Kernen nimmt der Job dann den Prozess-Pool — und ein
    # Kindprozess importiert ``run_fold`` frisch, sieht also die Attrappe nicht.
    # Der Test prüft die Pause-/Resume-Verdrahtung, nicht den Pool (der hat
    # eigene Tests), deshalb hier fest der serielle Pfad.
    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr(replay_job, "run_fold", fake_fold, raising=False)
    # Der Faden ruft ``run_replay_job`` ohne Datensatz auf: Export und
    # Fold-Settings kommen hier aus der Attrappe statt aus Influx/Config.
    monkeypatch.setattr(replay_job, "load_dataset", lambda *a, **k: (data, {}))
    monkeypatch.setattr(
        replay_job,
        "_scratch_settings",
        lambda _settings, workdir: b5._factory(data)(workdir),
        raising=False,
    )

    resumed = replay_job.resume_replay(settings, wait=True)
    assert resumed["status"] == "success"
    assert calls == [f"2026-07-0{day}" for day in range(1, 6)]

    state = json.loads((settings.runtime / "jobs" / "replay.json").read_text())
    assert state["state"] == "success"
    assert state.get("paused_at") is None
    assert state["done"] == 5
    assert replay_job.read_checkpoint(settings) is None
    assert replay_job.replay_status(settings)["resumable"] is False


def test_resumed_thread_keeps_the_decision_hours_of_the_first_segment(
    tmp_path, monkeypatch
):
    """Ein fortgesetzter Lauf behält die Bedingungen seines ersten Abschnitts.

    Sonst entstünden nach einem Update der Entscheidungszeiten zwei Kohorten in
    einem Bericht — die Tage vor der Pause mit 8/13/17/20 Uhr, die danach mit
    anderen Stunden.
    """
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    checkpoint = {
        "schema_version": 1,
        "from_date": "2026-07-01",
        "to_date": "2026-07-05",
        "fuel": "super",
        "decision_hours": [9.0, 18.0],
        "run_id": "run-hours",
        "total": 5,
        "done": 2,
        "cursor": "2026-07-02",
        "processed_days": ["2026-07-01", "2026-07-02"],
        "paused_at": dt.datetime.now(UTC).isoformat(),
    }
    replay_job.write_checkpoint(settings, checkpoint)
    replay_job.write_job_state(
        settings,
        state="paused",
        cursor="2026-07-02",
        done=2,
        total=5,
        from_date="2026-07-01",
        paused_at=checkpoint["paused_at"],
        pid=0,
    )
    captured: dict[str, object] = {}

    def spy_job(settings, **kwargs):
        captured.update(kwargs)
        if kwargs.get("progress"):
            kwargs["progress"].finish("success", "fertig")
        return {
            "status": "ok",
            "from_date": kwargs["from_date"],
            "to_date": kwargs["to_date"],
            "days": 3,
        }

    monkeypatch.setattr(replay_job, "run_replay_job", spy_job)

    replay_job.resume_replay(settings, wait=True)
    assert captured["decision_hours"] == (9.0, 18.0)
    assert captured["fuel"] == "super"
