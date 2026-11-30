"""P3 — Stations-Realismus: Schließzeit-Puffer und Risiko-Abschlag.

Reine Funktionen ohne I/O. Ehrlichkeitsregel: Fehlt eine Angabe (keine
Schließzeit, keine Stabilitätskennzahl), sagt die Funktion „unbekannt“ und
verändert nichts — sie erfindet keine Öffnungszeit und keinen Abschlag.

* **Schließzeit-Puffer.** Eine Station gilt als „Schließt bald“, wenn die
  verbleibende Öffnungszeit kleiner ist als Anfahrtszeit + Puffer (Standard
  15 Minuten). Solche Stationen werden im Jetzt-tanken-Ranking herabgestuft
  und nie zur besten Alternative.
* **Risiko-Abschlag.** ``stability_discount_eur`` setzt eine gemessene
  Stabilitätskennzahl (``status`` „measured“, ``flicker_share``) in einen
  Abschlag von höchstens 1 ct/L um. Die Kennzahl selbst wird im Live-Pfad
  **nicht** berechnet — seit 0.82.0 gibt es dafür keine Funktion mehr in
  diesem Modul (Legacy-Audit, Phase 2); ``decide`` reicht ``cand["stability"]``
  durch, das kein Produktionspfad befüllt, der Abschlag bleibt damit 0.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any

CLOSING_BUFFER_MIN = 15.0
MAX_FLICKER_DISCOUNT_EUR = 0.01  # höchstens 1 ct je Liter Abschlag


def closing_buffer_status(
    closes_at: dt.datetime | None,
    now: dt.datetime,
    travel_min: float | None,
    buffer_min: float = CLOSING_BUFFER_MIN,
) -> dict[str, Any]:
    """Status „ok“, „closing_soon“ oder „unknown“ (ohne Schließzeit/Anfahrt)."""
    base = {"status": "unknown", "remaining_min": None, "required_min": None}
    if closes_at is None or travel_min is None or not math.isfinite(travel_min):
        return base
    if closes_at.tzinfo is None or now.tzinfo is None:
        return base
    remaining = (closes_at - now).total_seconds() / 60.0
    required = float(travel_min) + float(buffer_min)
    status = "closing_soon" if remaining < required else "ok"
    return {
        "status": status,
        "remaining_min": round(remaining, 1),
        "required_min": round(required, 1),
    }


def stability_discount_eur(stability: dict[str, Any] | None) -> float:
    """Risiko-Abschlag (€/L) für flackernde Stationen, sonst 0.

    Linear mit dem Lockvogel-Anteil bis ``MAX_FLICKER_DISCOUNT_EUR``. Nur
    gemessene Stationen erhalten einen Abschlag; „unbekannt“ bleibt null.
    """
    if not stability or stability.get("status") != "measured":
        return 0.0
    share = stability.get("flicker_share")
    if share is None or not math.isfinite(float(share)):
        return 0.0
    return round(MAX_FLICKER_DISCOUNT_EUR * max(0.0, min(1.0, float(share))), 4)
