"""12-Uhr-Regel-Monitor: Häufung statt Einzelfall (Priorität 6.4).

Der Modelljob zählt je Station beobachtete Anstiege ohne erlaubten
12:00-Punkt (``law_rise_outside_noon``) und dazu den **Tagesbezug** der
letzten 14 Tage (``law_rise_profile``, ``engine/models.py::fit``).

Bis 0.91.x sperrte hier ein absoluter Zähler (≥ 10 Anstiege im 42-Tage-
Fenster). Der wächst mit der Fensterlänge und mit jedem Datenfehler, kennt
keinen Bezug zu Tagen oder Stationen und verschwindet erst nach sechs Wochen
wieder. Im Live-Betrieb stellte er mehr als die Hälfte aller Sperren und warf
nebenbei jedes Mal die abgenommene PIT-Kurve weg.

Seit 0.92.0 gibt es drei Zustände:

* **ruhig** — keine Verstöße.
* **unbestätigt** (``regime_scenario_pending``) — Verstöße, aber kein Muster.
  Ein Hinweis in Entscheidung, Health und Kalibrierhülle; er sperrt weder die
  Live-Freigabe noch die B2-Kurve.
* **bestätigt** — ein *beharrliches* Muster: Verstöße an mindestens der Hälfte
  der beobachteten Tage im 14-Tage-Fenster. Erst dann trägt die Prognose der
  Station keine Empfehlung, der Bootstrap wird verkürzt und die alte PIT-Kurve
  verworfen.

Der zweite Weg zur Bestätigung ist der Regime-Kalender mit Status
``detected``/``in_force`` (``app/gate_context.py``).
"""

from __future__ import annotations

from typing import Any

# Hinweis in der Freigabekette; steht bewusst **nicht** in
# ``ACTION_BLOCKING_REASONS`` (``app/decide.py``).
REGIME_WARNING_CODE = "regime_scenario_pending"

# Hinweis ab so vielen betroffenen Stationen — ein einzelner Ausreißer
# warnt global nicht.
WARN_STATIONS = 2
# Ein Muster braucht genug Tage: unter sieben beobachteten Tagen ist jede
# Quote Zufall.
PERSISTENT_MIN_DAYS_OBSERVED = 7
# Beharrlich heißt: an mindestens der Hälfte der beobachteten Tage verletzt.
# Einzelne Tage mit vielen Anstiegen (Datenfehler, Doppelmeldungen) erreichen
# diese Quote nicht.
PERSISTENT_DAY_RATE = 0.5
# Marktweit bestätigt, wenn mindestens so viele Stationen **und** mindestens
# dieser Anteil aller Stationen ein beharrliches Muster zeigen.
BLOCK_STATIONS = 3
BLOCK_STATION_SHARE = 0.3


def _count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def station_rises(forecast: Any) -> int:
    """Verletzungen im Trainingsfenster einer Zeile (robust gegen Müll)."""
    if not isinstance(forecast, dict):
        return 0
    return _count(forecast.get("law_rise_outside_noon"))


def station_rise_rate(forecast: Any) -> tuple[int, int]:
    """``(Tage mit Verstoß, beobachtete Tage)`` im 14-Tage-Fenster."""
    profile = forecast.get("law_rise_profile") if isinstance(forecast, dict) else None
    if not isinstance(profile, dict):
        return 0, 0
    return _count(profile.get("days_with_rise")), _count(profile.get("days_observed"))


def station_blocked(forecast: Any) -> bool:
    """Beharrliches (bestätigtes) Muster an dieser Station?

    Alt-Veröffentlichungen ohne ``law_rise_profile`` haben keinen Tagesbezug
    und können deshalb kein Muster belegen; sie bleiben beim Hinweis.
    """
    hit, seen = station_rise_rate(forecast)
    return seen >= PERSISTENT_MIN_DAYS_OBSERVED and hit >= PERSISTENT_DAY_RATE * seen


def station_warning(forecast: Any) -> bool:
    """Verstöße ohne beharrliches Muster — Hinweis, keine Sperre."""
    if station_blocked(forecast):
        return False
    hit, seen = station_rise_rate(forecast)
    # Mit Tagesbezug zählt nur das aktuelle 14-Tage-Fenster; ohne ihn bleibt
    # der alte Fensterzähler die einzige Auskunft.
    return hit > 0 if seen else station_rises(forecast) > 0


def evaluate_publication(forecasts: Any) -> dict[str, Any]:
    """Globale Einordnung einer Veröffentlichung (Health/Alarm).

    Rückgabe: ``status`` (``ok``/``warn``/``blocked``), Zähler und die
    betroffenen Stations-IDs (IDs, keine Namen — Health ist unpersönlich).
    ``warn`` ist unbestätigt und sperrt nichts; ``blocked`` heißt: ein
    beharrliches Muster an einem relevanten Anteil der Stationen.
    """
    rows = forecasts if isinstance(forecasts, list) else []
    affected: set[str] = set()
    persistent: set[str] = set()
    known: set[str] = set()
    total = 0
    worst = 0
    worst_rate = 0.0
    for row in rows:
        rises = station_rises(row)
        total += rises
        worst = max(worst, rises)
        hit, seen = station_rise_rate(row)
        if seen >= PERSISTENT_MIN_DAYS_OBSERVED:
            worst_rate = max(worst_rate, hit / seen)
        station = str(row.get("station_id") or "") if isinstance(row, dict) else ""
        if not station:
            continue
        known.add(station)
        if station_blocked(row):
            persistent.add(station)
            affected.add(station)
        elif station_warning(row):
            affected.add(station)
    if len(persistent) >= BLOCK_STATIONS and len(persistent) >= (
        BLOCK_STATION_SHARE * len(known)
    ):
        status = "blocked"
    elif persistent or len(affected) >= WARN_STATIONS:
        status = "warn"
    else:
        status = "ok"
    return {
        "status": status,
        "stations_affected": len(affected),
        "stations_persistent": len(persistent),
        "stations_total": len(rows),
        "rises_total": total,
        "rises_worst_station": worst,
        "rise_day_rate_worst": round(worst_rate, 4),
        "affected_station_ids": sorted(affected),
        "thresholds": {
            "warn_stations": WARN_STATIONS,
            "block_stations": BLOCK_STATIONS,
            "block_station_share": BLOCK_STATION_SHARE,
            "persistent_day_rate": PERSISTENT_DAY_RATE,
            "persistent_min_days": PERSISTENT_MIN_DAYS_OBSERVED,
        },
    }
