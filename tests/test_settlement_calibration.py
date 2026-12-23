"""Settlement: Früh-Kalibrierung sichtbar machen, ohne den Lauf zu kippen.

Der Settlement-Lauf ist eine Abrechnung (Snapshots gegen Preishistorie). Die
Früh-Kalibrierung hängt als Zugabe daran: Schlägt Import, Laden oder Rechnung
fehl, bleibt der Lauf ``success`` — aber der Jobstatus trägt die Diagnose,
statt sie (wie vorher) still zu schlucken.
"""

from __future__ import annotations

import datetime as dt

import pytest

from app import settlement
from app.config import Settings


@pytest.fixture
def settings(tmp_path) -> Settings:
    (tmp_path / "runtime").mkdir()
    (tmp_path / "archive").mkdir()
    polling = tmp_path / "polling.json"
    polling.write_text('{"sets": {}}', encoding="utf-8")
    (tmp_path / "influx.env").write_text("", encoding="utf-8")
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
        static=tmp_path / "static",
    )


class Recorder:
    """Minimaler JobProgress-Ersatz: sammelt Phasen und Notizen."""

    def __init__(self) -> None:
        self.notes: list[tuple[str, bool]] = []
        self.phases: list[str] = []

    def phase(self, phase, total=None, message="", **_kwargs):
        self.phases.append(phase)

    def step(self, index, label=""):
        return None

    def note(self, message, *, sticky=True):
        self.notes.append((message, sticky))

    def finish(self, state="success", message=""):
        return None


def _no_settlements(monkeypatch):
    monkeypatch.setattr(
        settlement,
        "settle_snapshots",
        lambda *args, **kwargs: {
            "status": "ok",
            "settled_count": 0,
            "due_count": 0,
            "total_settlements": 0,
        },
    )


def test_import_failure_is_named_in_the_job_status(settings, monkeypatch):
    """Importfehler der Kalibrierung: Lauf bleibt success, Diagnose steht drin."""
    _no_settlements(monkeypatch)

    def boom(_settings):
        raise ImportError("kein numpy")

    monkeypatch.setattr(settlement, "_calibrate_once_a_day", boom)
    progress = Recorder()
    result = settlement.run_settlement_job(settings, progress=progress)

    assert result["state"] == "success"
    assert result["error_code"] is None
    assert result["early_calibration"] is None
    assert result["warnings"] == [
        {
            "component": "early_calibration",
            "error_code": "early_calibration_failed",
            "detail": "ImportError",
        }
    ]
    assert any(
        "Früh-Kalibrierung nicht gebaut" in message for message, _ in progress.notes
    )


def test_compute_failure_keeps_the_settlement_valid(settings, monkeypatch):
    """Rechen-/Lesefehler: gleicher Vertrag, anderer Typ-Label."""
    _no_settlements(monkeypatch)

    def boom(settings):
        raise settlement.CalibrationUnavailable("compute:ValueError")

    monkeypatch.setattr(settlement, "_calibrate_once_a_day", boom)
    result = settlement.run_settlement_job(settings)

    assert result["state"] == "success"
    assert result["warnings"][0]["detail"] == "compute:ValueError"


def test_calibration_without_keyword_is_visible_in_the_result(settings, monkeypatch):
    """Ohne Fehler bleibt ``warnings`` leer und der Status wird durchgereicht."""
    _no_settlements(monkeypatch)
    monkeypatch.setattr(
        settlement,
        "_calibrate_once_a_day",
        lambda _settings: {"status": "accepted_early", "gate_n": 42},
    )
    result = settlement.run_settlement_job(settings)
    assert result == {
        "state": "success",
        "error_code": None,
        "warnings": [],
        "early_calibration": "accepted_early",
    }


def test_already_calibrated_today_does_not_rebuild(settings, monkeypatch):
    """„Einmal je lokalem Tag“ gilt auch für einen Artefakt-Zeitstempel ohne TZ.

    Ein naives ``built_at`` wird als UTC gelesen; mit der falschen Auslegung
    (Systemzeitzone) läge derselbe Moment am Tagesrand in einem anderen Tag.
    """
    from app import calibration_job, config

    class FakeCfg:
        timezone = "Europe/Berlin"

    monkeypatch.setattr(config, "engine_config", lambda _settings: FakeCfg())
    today_utc = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
    built_naive = today_utc.replace(tzinfo=None).isoformat()  # ohne Offset
    # Der Stempel kommt aus dem echten Store: Ein Ersatz an dieser Stelle hat
    # bis 0.92.0 verdeckt, dass die Prüfung mit Schlüssel ``None`` nie griff.
    from app.feedback import locked_store

    with locked_store(settings) as store:
        store["calibration"] = {
            "alt": {"built_at": "2026-01-01T00:00:00+00:00"},
            "neu": {"built_at": built_naive},
        }

    def must_not_run(_settings):
        raise AssertionError("Kalibrierung wurde trotz Tagesstand neu gebaut")

    monkeypatch.setattr(calibration_job, "run_calibration", must_not_run)
    assert settlement._calibrate_once_a_day(settings) is None


def test_job_status_delivers_the_diagnosis_to_the_api(tmp_path):
    """Die Warnung muss in `GET /api/v1/jobs` ankommen, nicht nur im Objekt.

    ``public_job`` ist eine **Whitelist**: Was der Settlement-Lauf zusätzlich
    zurückgibt, steht nur dann in der API, wenn der Schlüssel dort aufgeführt
    ist. Vorher fehlten ``warnings``/``early_calibration`` in der Liste — die
    Diagnose existierte, war aber für den Betrieb unsichtbar.
    """
    import json

    from app.data import public_job

    settings = Settings(data=tmp_path)
    state_path = settings.runtime / "jobs" / "settlement.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "state": "success",
                "finished_at": "2026-12-06T06:10:00Z",
                "early_calibration": None,
                "warnings": [
                    {
                        "component": "early_calibration",
                        "error_code": "early_calibration_failed",
                        "detail": "compute:ValueError",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    payload = public_job(settings, "settlement")
    assert payload["state"] == "success"
    assert payload["early_calibration"] is None
    assert payload["warnings"] == [
        {
            "component": "early_calibration",
            "error_code": "early_calibration_failed",
            "detail": "compute:ValueError",
        }
    ]
