"""Datenqualität der Veröffentlichung messen (M3/M5).

M3 fordert eine explizite Kennzahl: **Anteil der Vorhersagen, die auf
interpolierten, fortgeschriebenen oder lückenhaften Daten basieren**.
Die Veröffentlichung trägt dafür je Station:

* ``support_days``/``supported`` je Prognosepunkt (dünne Stütze),
* ``stale_data_at_origin`` (veraltete Eingangsdaten am Cutoff),
* ``data_age_minutes_at_origin`` (Alter der letzten Beobachtung),
* ``n_days``/``n_points`` (Trainingsbasis des Fits).

Dieses Modul fasst sie zu einer Health-Kennzahl zusammen — ohne
Influx, ohne Parse über das Leselimit hinaus (liest nur das bereits
geparste Bundle). Klassen (M3: Güte getrennt nach Datenqualität):

* ``voll`` — frische Herkunft, volle Stütze **und bekannte** Trainingsbasis
  von mindestens :data:`THIN_TRAIN_DAYS` Tagen.
* ``lueckig`` — veraltete Herkunft oder Punkte ohne Stütze.
* ``duenn`` — schmale Trainingsbasis (``n_days`` unter der Schwelle).
* ``unbekannt`` — ``n_days`` fehlt oder ist ungültig (Altbestand, unfertiger
  Lauf). Eine fehlende Angabe ist **keine** volle Stütze: vorher fiel sie
  durch die Schwelle und galt als ``voll`` — eine Datenqualität, die niemand
  gemessen hatte.

Nur Standardbibliothek.
"""

from __future__ import annotations

from typing import Any

# Unter so vielen Trainingstagen gilt eine Prognose als „dünn“ —
# dieselbe Größenordnung wie die harte Fit-Untergrenze (28 d,
# ``engine/models.py::fit``), mit Puffer für einen Ausfalltag.
THIN_TRAIN_DAYS = 35


def classify_forecast(row: Any) -> str:
    """Datenqualitätsklasse einer Veröffentlichungszeile.

    Reihenfolge: unlesbare Zeile → ``lueckig``; fehlende/ungültige
    Trainingsbasis → ``unbekannt``; zu kurze Basis → ``duenn``; veraltete
    Herkunft oder ungestützte Punkte → ``lueckig``; sonst ``voll``.
    """
    if not isinstance(row, dict):
        return "lueckig"
    try:
        n_days = row.get("n_days")
        n_days_f = float(n_days) if n_days is not None else None
    except (TypeError, ValueError):
        n_days_f = None
    if n_days_f is None or not (n_days_f > 0) or not (n_days_f == n_days_f):
        # Fehlt (``None``) oder ist unbrauchbar (0, negativ, NaN, Text):
        # nicht als volle Stütze zählen — die Basis ist unbekannt.
        return "unbekannt"
    if n_days_f < THIN_TRAIN_DAYS:
        return "duenn"
    if row.get("stale_data_at_origin") is True:
        return "lueckig"
    points = row.get("points") or []
    if isinstance(points, list) and points:
        for point in points:
            if isinstance(point, dict) and point.get("supported") is False:
                return "lueckig"
    return "voll"


def exposure(forecasts: Any) -> dict[str, Any]:
    """Exposition der Veröffentlichung (Anteile je Klasse).

    ``l ueckig_oder_duenn_share`` ist die M3-Kennzahl: Anteil der
    Stationen, deren Prognose auf lückenhaften oder dünnen Daten
    beruht. ``stations_*`` nennen Fallzahlen, damit ein Anteil aus
    zwei Stationen nicht wie eine Quote aus zwanzig aussieht.
    """
    rows = forecasts if isinstance(forecasts, list) else []
    counts = {"voll": 0, "lueckig": 0, "duenn": 0, "unbekannt": 0}
    stale_origins = 0
    unsupported_points = 0
    unsupported_stations = 0
    for row in rows:
        counts[classify_forecast(row)] += 1
        if isinstance(row, dict) and row.get("stale_data_at_origin") is True:
            stale_origins += 1
        points = row.get("points") if isinstance(row, dict) else None
        if isinstance(points, list) and points:
            bad = sum(
                1
                for point in points
                if isinstance(point, dict) and point.get("supported") is False
            )
            if bad:
                unsupported_stations += 1
                unsupported_points += bad
    total = len(rows)
    # ``unbekannt`` zählt mit: eine nicht gemessene Qualität ist keine volle
    # Stütze. ``stations_unbekannt`` macht den Anteil nachvollziehbar.
    weak = counts["lueckig"] + counts["duenn"] + counts["unbekannt"]
    return {
        "stations_total": total,
        "stations_voll": counts["voll"],
        "stations_lueckig": counts["lueckig"],
        "stations_duenn": counts["duenn"],
        "stations_unbekannt": counts["unbekannt"],
        "weak_share": (round(weak / total, 4) if total else None),
        "stale_origin_stations": stale_origins,
        "unsupported_point_stations": unsupported_stations,
        "unsupported_points": unsupported_points,
        "thin_train_days": THIN_TRAIN_DAYS,
    }
