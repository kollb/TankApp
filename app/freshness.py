"""Frische-Schwelle für Livepreise — eine Quelle für Entscheidung und Betrieb.

Ein Preis gilt als frisch, solange er jünger ist als zwei Pollperioden
(einmal ausgefallen ist kein Ausfall) **plus** den Lieferweg: Der Uploader
schreibt im Minutentakt nach InfluxDB, die App hält den Stationsstand 30 s im
Cache und wiederholt fehlgeschlagene Läufe. Bis 0.91.x fehlte dieser Anteil.
Bei einem Set im 5-Minuten-Takt lag die Grenze deshalb bei genau zwei Polls
(10 min), und ein einziger verspäteter Abruf sperrte die Entscheidung mit
„Preis veraltet“, obwohl der Collector gesund war und die Stationsliste den
Preis noch als aktuell zeigte (Grenze dort: 30 min).

Nur Standardbibliothek.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

FRESH_PRICE_FALLBACK_MINUTES = 15.0
FRESH_PRICE_POLL_MULTIPLIER = 2.0
FRESH_PRICE_DELIVERY_GRACE_MINUTES = 5.0
FRESH_PRICE_MIN_MINUTES = 10.0
# Obergrenze = Frischegrenze der Stationsliste (``app/data.py``): Darüber
# liefert sie ohnehin keinen Livepreis mehr.
FRESH_PRICE_MAX_MINUTES = 30.0


def fresh_threshold_minutes(settings) -> float:
    """Schwelle in Minuten aus ``polling.json`` — nie 0, nie über 30."""
    try:
        path = Path(getattr(settings, "polling", ""))
        if not path.is_file():
            return FRESH_PRICE_FALLBACK_MINUTES
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        sets = raw.get("sets") if isinstance(raw, dict) else None
        if not isinstance(sets, dict) or not sets:
            return FRESH_PRICE_FALLBACK_MINUTES
        try:
            interval = float(raw.get("request_interval_seconds", 300))
        except (TypeError, ValueError):
            interval = 300.0
        expected = len(sets) * interval / 60.0
        if not math.isfinite(expected) or expected <= 0:
            return FRESH_PRICE_FALLBACK_MINUTES
        threshold = (
            expected * FRESH_PRICE_POLL_MULTIPLIER + FRESH_PRICE_DELIVERY_GRACE_MINUTES
        )
        return max(FRESH_PRICE_MIN_MINUTES, min(FRESH_PRICE_MAX_MINUTES, threshold))
    except Exception:
        return FRESH_PRICE_FALLBACK_MINUTES
