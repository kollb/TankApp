"""DST-sichere lokale Kalenderblöcke.

Ein Forecast bleibt in UTC identifizierbar, während die fachliche Rasterung
an der lokalen Wanduhr hängt. Die zwei 02:00-Uhren am Herbstwechsel sind daher
zwei Blöcke; die nicht existente 02:00-Uhr im Frühjahr wird durch den
Transitionszeitpunkt repräsentiert. Dieses Modul ist absichtlich frei von
pandas, damit API und Worker denselben Vertrag verwenden können.

Phase 3 (WP2): Das ex-post-Pfad-Minimum ``min_{u∈W} P_u`` ist die
theoretische Untergrenze, aber kein im Alltag treffbarer Preis — ein
einzelner 5-Min-Dip bestimmt das Fenster. Als realistischere Größe dient
das **erreichbare Fenster-Quantil** innerhalb des 60–120-Min-Fensters:
z. B. 25-%-Perzentil oder Fenster-Median je Pfad (``REACHABLE_QUANTILES``).
Die eigentliche Quantil-Berechnung liegt in :mod:`engine.probabilities`
(``block_quantile``, ``sliding_block_quantile``); hier stehen die
Konstanten und die DST-sichere Fensterdefinition.
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo


def block_key_utc(stamp: datetime, timezone_name: str, minutes: int = 120) -> datetime:
    """UTC-Identität des lokalen Kalenderblocks, der ``stamp`` enthält.

    Für normale Grenzen existiert genau eine UTC-Abbildung. Bei einer
    wiederholten Grenze wird die jüngste Abbildung gewählt, die nicht nach dem
    Messzeitpunkt liegt; bei einer übersprungenen Grenze die spätere
    Falt-Abbildung, also der reale Übergang. Dadurch bleiben UTC-Reihenfolge,
    beide Herbst-Folds und die Rastersemantik stabil, auch wenn ein Forecast
    nicht jeden Slot enthält.
    """
    if minutes <= 0 or 1440 % minutes != 0:
        raise ValueError("block minutes must be a positive divisor of one day")
    if stamp.tzinfo is None:
        raise ValueError("block compression requires a timezone-aware timestamp")

    zone = ZoneInfo(timezone_name)
    instant = stamp.astimezone(timezone.utc)
    local = instant.astimezone(zone)
    if minutes >= 1440:
        hour = minute = 0
    else:
        wall_minutes = (local.hour * 60 + local.minute) // minutes * minutes
        hour, minute = divmod(wall_minutes, 60)
    naive = datetime.combine(local.date(), time(hour, minute))

    mappings: list[datetime] = []
    valid: list[datetime] = []
    for fold in (0, 1):
        candidate = naive.replace(tzinfo=zone, fold=fold)
        candidate_utc = candidate.astimezone(timezone.utc)
        mappings.append(candidate_utc)
        if candidate_utc.astimezone(zone).replace(tzinfo=None) == naive:
            valid.append(candidate_utc)

    # At a spring gap both mappings are non-round-tripping.  The later
    # mapping is the transition instant (02:00 CET -> 03:00 CEST).
    choices = valid or mappings
    eligible = [candidate for candidate in choices if candidate <= instant]
    return max(eligible) if eligible else min(choices)


# Phase 3 (WP2): erreichbares Preis-Quantil innerhalb eines Fensters.
#   0.25 = 25-%-Perzentil (empirisch „realistisch treffbar“ — kurze Dips
#           zählen weniger, ein breites Tief bleibt günstig),
#   0.50 = Fenster-Median (noch konservativer).
# Die A/B-Entscheidung (data-tools/ab_policy_backtest.py) vergleicht beide
# gegen das ex-post-Minimum (1.0 = klassisches Minimum) auf identischen
# Prognosepfaden; übernommen wird nur bei nachgewiesenem Gewinn.
REACHABLE_QUANTILES: tuple[float, ...] = (0.25, 0.50)
REACHABLE_QUANTILE_DEFAULT: float | None = None  # None = ex-post-Minimum (0.0-Min)


def reachable_quantile_label(quantile: float | None) -> str:
    """Menschliche Bezeichnung des Fenster-Quantils für Berichte und Gates."""
    if quantile is None:
        return "ex-post-Minimum (klassisch)"
    if quantile == 0.25:
        return "25-%-Perzentil (erreichbar)"
    if quantile == 0.50:
        return "Median (konservativ)"
    return f"{quantile:.0%}-Perzentil"


def is_reachable_quantile(value: float | None) -> bool:
    """Ist ein Wert ein zulässiges erreichbares Fenster-Quantil?"""
    return value is None or value in REACHABLE_QUANTILES
