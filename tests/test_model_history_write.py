"""A4/A6 — Hook nach dem Publikations-Commit und Health-Meldung.

* Die Historie wird **nach** ``write_split_publication`` und **vor** dem
  Modell-Datei-Pruning angehängt — genau einmal, mit ``generation``,
  ``models``, ``forecasts`` und ``app_version``.
* Ein History-Fehler macht den Lauf nicht rot: ``current.json`` bleibt
  unverändert, die Zustandsdatei meldet ``ok=false`` samt ``error_code``.
* ``/v1/health`` meldet ``model_history`` und ``history_write_failed``
  (genau dann ``true``, wenn ``ok == false``; ohne Versuch ``false``).
"""

import datetime as dt
import json
import os

import pytest

from app.config import Settings
from app.data import LiveData
from app.refresh import refresh
from test_app_jobs import model_setup  # noqa: F401  (Fixture mit Influx-/Backtest-Doppel)

NOW = dt.datetime(2026, 8, 6, 10, 0, tzinfo=dt.timezone.utc)


def _state_path(settings):
    return settings.runtime / "engine" / "model-history-state.json"


def _read_state(settings):
    return json.loads(_state_path(settings).read_text(encoding="utf-8"))


def test_refresh_records_after_publication(model_setup, monkeypatch):  # noqa: F811 — Fixture aus test_app_jobs
    calls = []

    def spy(settings, **kwargs):
        # Der Publikations-Commit (current.json) muss bereits stehen.
        assert (settings.runtime / "engine" / "current.json").is_file()
        calls.append(kwargs)
        return {"status": "ok", "models": 0, "snapshots": 0}

    monkeypatch.setattr("app.model_history.record_publication", spy)
    result = refresh(model_setup, NOW)

    assert result["state"] in ("success", "partial")
    assert len(calls) == 1
    assert {"generation", "models", "forecasts", "app_version"} <= set(calls[0])
    assert calls[0]["app_version"]
    assert isinstance(calls[0]["forecasts"], list) and calls[0]["forecasts"]
    assert isinstance(calls[0]["models"], list) and calls[0]["models"]
    assert calls[0]["generation"]
    state = _read_state(model_setup)
    assert state["ok"] is True
    assert state["generation"] == calls[0]["generation"]
    assert state["error_code"] is None
    assert state["last_ok_at"] == state["last_attempt_at"]


def test_history_failure_keeps_publication_green(model_setup, monkeypatch):  # noqa: F811 — Fixture aus test_app_jobs
    def boom(settings, **kwargs):
        raise OSError("Platte voll")

    monkeypatch.setattr("app.model_history.record_publication", boom)
    result = refresh(model_setup, NOW)

    # Der Lauf ist weiterhin erfolgreich — die Historie ist Beobachtung.
    assert result["state"] in ("success", "partial")
    publication = model_setup.runtime / "engine" / "current.json"
    assert publication.is_file()
    index = json.loads(publication.read_text(encoding="utf-8"))
    assert index["generation"]
    assert isinstance(index["forecasts"], list)

    state = _read_state(model_setup)
    assert state["ok"] is False
    assert state["error_code"] == "OSError"
    assert state["generation"] == index["generation"]
    assert state["last_attempt_at"]
    # Kein versuchter Erfolg: ``last_ok_at`` bleibt leer (kein zweiter Lauf).
    assert state["last_ok_at"] is None


def test_history_state_written_atomically(model_setup, monkeypatch):  # noqa: F811 — Fixture aus test_app_jobs
    monkeypatch.setattr(
        "app.model_history.record_publication",
        lambda settings, **kwargs: {"status": "ok", "models": 0, "snapshots": 0},
    )
    refresh(model_setup, NOW)

    engine_dir = model_setup.runtime / "engine"
    assert _state_path(model_setup).is_file()
    leftovers = [
        name
        for name in os.listdir(engine_dir)
        if name.endswith(".tmp")  # write_json legt temporär an und ersetzt atomar
    ]
    assert leftovers == []
    state = _read_state(model_setup)
    assert set(state) == {
        "ok",
        "generation",
        "last_attempt_at",
        "last_ok_at",
        "error_code",
    }


@pytest.fixture
def live(tmp_path):
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "batch": ["00000000-0000-0000-0000-000000000001"],
                        "stations": [
                            {
                                "uuid": "00000000-0000-0000-0000-000000000001",
                                "name": "Alpha",
                            }
                        ],
                    }
                }
            }
        )
    )
    settings = Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
    )
    return LiveData(settings, query=lambda *_: [], clock=lambda: NOW)


def _write_state(live, payload):
    path = _state_path(live.settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_health_reports_history_write_failed(live):
    # Ohne Datei: kein Versuch, kein Alarm.
    health = live.health()
    assert health["model_history"] == {"ok": None}
    assert health["history_write_failed"] is False

    _write_state(
        live,
        {
            "ok": False,
            "generation": "gen-1",
            "last_attempt_at": "2026-08-06T10:00:00+00:00",
            "last_ok_at": "2026-08-05T10:00:00+00:00",
            "error_code": "OSError",
        },
    )
    health = live.health()
    assert health["model_history"]["ok"] is False
    assert health["model_history"]["error_code"] == "OSError"
    assert health["model_history"]["last_ok_at"] == "2026-08-05T10:00:00+00:00"
    assert health["history_write_failed"] is True

    _write_state(
        live,
        {
            "ok": True,
            "generation": "gen-2",
            "last_attempt_at": "2026-08-06T11:00:00+00:00",
            "last_ok_at": "2026-08-06T11:00:00+00:00",
            "error_code": None,
        },
    )
    health = live.health()
    assert health["model_history"]["ok"] is True
    assert health["model_history"]["generation"] == "gen-2"
    assert health["history_write_failed"] is False
