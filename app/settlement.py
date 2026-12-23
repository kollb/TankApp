"""Supervised NAS Settlement Job for TankPuls (Konzept §5.4).

Rechnet abgelaufene Snapshots gegen Preishistorie ab und aktualisiert
den Due-Status von Episoden für den Due-Prompt beim nächsten App-Öffnen.
"""

from __future__ import annotations

import sys
from .feedback import settle_snapshots


def _calibrate_once_a_day(settings) -> dict | None:
    """Früh-Kalibrierung höchstens einmal je lokalem Tag nachrechnen.

    Ohne Artefakt oder nach Tageswechsel wird gebaut; sonst bleibt der
    bestehende Stand (``built_at``) unangetastet. Rückgabe ist der Status oder
    ``None``, wenn der Schritt nicht nötig war.

    Ein Zeitstempel ohne Zeitzone im Artefakt wird **ausdrücklich als UTC**
    gelesen (nicht über die Systemzeitzone) — sonst wäre „je lokalem Tag“ auf
    einem NAS mit ``TZ=Europe/Berlin`` ein anderes Fenster als hier.
    """
    import datetime as dt

    try:
        from zoneinfo import ZoneInfo

        from .calibration_job import latest_calibration_at, run_calibration
        from .config import engine_config
    except Exception as exc:
        raise CalibrationUnavailable(f"import:{type(exc).__name__}") from exc
    try:
        # Der jüngste Stand über alle Kohorten zählt. Vorher fragte der Schritt
        # den Schlüssel ``None`` ab, fand nie etwas und rechnete jeden Lauf neu.
        built_at = latest_calibration_at(settings)
        if built_at:
            built = dt.datetime.fromisoformat(built_at.replace("Z", "+00:00"))
            if built.tzinfo is None:
                built = built.replace(tzinfo=dt.timezone.utc)
            # Zeitzone aus der Engine-Konfiguration (eine Quelle, O36) —
            # „einmal je Tag“ heißt „je lokalem Tag“, nicht je UTC-Tag.
            tz = ZoneInfo(str(getattr(engine_config(settings), "timezone", "UTC")))
            if (
                built.astimezone(tz).date()
                == dt.datetime.now(dt.timezone.utc).astimezone(tz).date()
            ):
                return None
        return run_calibration(settings)
    except CalibrationUnavailable:
        raise
    except Exception as exc:
        raise CalibrationUnavailable(f"compute:{type(exc).__name__}") from exc


class CalibrationUnavailable(RuntimeError):
    """Die Früh-Kalibrierung konnte nicht gebaut/gelesen werden.

    Kein Abrechnungsfehler: Der Lauf bleibt ``success``, aber der Jobstatus
    trägt die Diagnose statt sie zu schlucken. ``code`` ist ein **Typ-Label**
    (keine Exception-Meldung, keine Pfade, keine Token).
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def run_settlement_job(settings, progress=None) -> dict[str, object]:
    try:
        from .data import LiveData
        from .feedback import ArchiveCorrupted, StoreCorrupted, StoreTooLarge
        from .worker import JobAborted

        live = LiveData(settings)
        result = settle_snapshots(settings, live_data=live, progress=progress)
        print(
            f"settlement: {result.get('settled_count', 0)} Snapshots abgerechnet, "
            f"{result.get('due_count', 0)} Episoden due gesetzt, "
            f"gesamt {result.get('total_settlements', 0)} Settlements.",
            flush=True,
        )
        # A21-B5.4: Die vorläufige Stufe darf auch **ohne** Replay entstehen.
        # Ohne diesen Haken bliebe eine Kohorte mit 30 Live-Empfehlungen für
        # immer ``raw``, weil nur der Replay-Job kalibriert. Der Schritt ist
        # billig (PAVA über die Gate-Zeilen einer Kohorte) und läuft höchstens
        # einmal je lokalem Tag; ein Fehler ist kein Abrechnungsfehler —
        # aber er wird benannt (``warnings``), nicht verschluckt.
        warnings: list[dict[str, str]] = []
        try:
            calibration = _calibrate_once_a_day(settings)
        except CalibrationUnavailable as exc:
            calibration = None
            warnings.append(
                {
                    "component": "early_calibration",
                    "error_code": "early_calibration_failed",
                    "detail": exc.code,
                }
            )
        except Exception as exc:  # belt and braces: der Lauf bleibt erfolgreich
            calibration = None
            warnings.append(
                {
                    "component": "early_calibration",
                    "error_code": "early_calibration_failed",
                    "detail": type(exc).__name__,
                }
            )
        if calibration:
            print(
                f"settlement: Kalibrierung {calibration.get('status')} "
                f"(n={calibration.get('gate_n', 0)}).",
                flush=True,
            )
        if warnings and progress is not None:
            for warning in warnings:
                try:
                    progress.note(
                        "Früh-Kalibrierung nicht gebaut "
                        f"({warning['detail']}) — Abrechnung bleibt gültig.",
                        sticky=True,
                    )
                except Exception:
                    pass
        return {
            "state": "success",
            "error_code": None,
            "warnings": warnings,
            "early_calibration": (
                calibration.get("status") if isinstance(calibration, dict) else None
            ),
        }
    except JobAborted:
        # S4: Abbruch ist kein Job-Fehler — der Worker-Handler hat den
        # `aborted`-Zustand geschrieben; der Lauf endet hier.
        raise
    except StoreCorrupted:
        # S3: defekter Bestand — benannter Code statt generischem Fehler;
        # der Worker verschiebt den nächsten Versuch auf den Tagestakt.
        return {"state": "failed", "error_code": "store_corrupted"}
    except StoreTooLarge:
        return {"state": "failed", "error_code": "store_too_large"}
    except ArchiveCorrupted:
        # A21-B3.1: Die Retention des Settlement-Laufs kann das Archiv nicht
        # fortgeschrieben bekommen (fail-closed) — benannter Code, der heiße
        # Bestand bleibt unverändert.
        return {"state": "failed", "error_code": "archive_corrupted"}
    except Exception as exc:
        print(
            f"settlement: {type(exc).__name__}; Details werden nicht ausgegeben.",
            file=sys.stderr,
            flush=True,
        )
        return {"state": "failed", "error_code": "settlement_failed"}
