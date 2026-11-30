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
    """
    import datetime as dt

    try:
        from zoneinfo import ZoneInfo

        from .calibration_job import calibrated_early, run_calibration
        from .config import engine_config
    except Exception:
        return None
    try:
        current = calibrated_early(settings, None)
        if isinstance(current, dict) and current.get("built_at"):
            built = dt.datetime.fromisoformat(
                str(current["built_at"]).replace("Z", "+00:00")
            )
            # Zeitzone aus der Engine-Konfiguration (eine Quelle, O36) —
            # „einmal je Tag“ heißt „je lokalem Tag“, nicht je UTC-Tag.
            tz = ZoneInfo(str(getattr(engine_config(settings), "timezone", "UTC")))
            if built.astimezone(tz).date() == dt.datetime.now(tz).date():
                return None
        return run_calibration(settings)
    except Exception:
        return None


def run_settlement_job(settings, progress=None) -> dict[str, str | None]:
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
        # einmal je lokalem Tag; ein Fehler ist kein Abrechnungsfehler.
        try:
            calibration = _calibrate_once_a_day(settings)
        except Exception:
            # Die Früh-Kalibrierung ist eine Zugabe zum Abrechnungslauf — sie
            # darf einen erfolgreichen Settlement-Lauf nie zum Fehlschlag
            # machen (der Haken schluckt intern schon; hier steht die Grenze).
            calibration = None
        if calibration:
            print(
                f"settlement: Kalibrierung {calibration.get('status')} "
                f"(n={calibration.get('gate_n', 0)}).",
                flush=True,
            )
        return {"state": "success", "error_code": None}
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
