#!/usr/bin/env python3
"""RP2 Lesemodus — gemeinsame Kernlogik (fallback_gui + cache_forecasts).

Dieses Modul bündelt **eine einzige** deterministische Logik, die sowohl
der Fallback-HTTP-Server (``fallback_gui.py``) als auch gezielte Tests
verwenden. Es enthält bewusst keine I/O und keine HTTP-Details — nur
reine, wiederholbar auswertbare Regeln:

* **Unabhängige Altersberechnung** — jede Station trägt ihren eigenen
  ``last_seen_ts``; ``age_minutes`` wird dynamisch gegen ``now_utc``
  gerechnet, nicht eingefroren bis zum nächsten Poll.
* **Fresh-first-Ranking** — offene Stationen mit ``age_minutes ≤
  FRESH_MAX_MIN`` und einem Preis für den angefragten Kraftstoff, aufsteigend
  nach Preis. Geschlossene oder veraltete Meldungen laufen in der Gruppe
  ``älter`` mit (Anzeige „Ältere / geschlossene Meldungen“) und werden nie
  stillschweigend als aktuelles Bestangebot gewertet.
* **Fenster-Extrema** — ``day_min``/``day_max`` über **alle** gültigen
  offenen Meldungen des betrachteten Fensters (RP2-Verlauf: rollende
  letzte 24 Stunden), nicht nur über Stunden-Endpunkte. Die Feldnamen
  stammen aus der früheren Tagessicht und bleiben unverändert.
* **Prognose-Validität** — ``classify_forecast`` liefert statt einer
  Pauschalbewertung konkrete Gültigkeitsgründe (``no_calibration``,
  ``low_coverage``, ``stale_forecast``, ``missing_points``).

Alle Funktionen sind frei von Nebenwirkungen; Zeitstempel sind ISO-8601.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

# Frische-Grenze fürs Fresh-first-Ranking und das `fresh`-Flag (O44/§RP2):
# Bis zu diesem Alter gilt eine offene Meldung mit Preis als aktuelles
# Bestangebot. Darüber (oder geschlossen/ohne Preis) wandert die Station in
# die Gruppe „Ältere / geschlossene Meldungen“.
FRESH_MAX_MIN = 30
# Ab diesem Alter (oder geschlossen) kennzeichnet das Frontend die Meldung
# grau/eingeklappt; dazwischen (31–60) gilt Amber. Nur Anzeige-Hinweis,
# keine zweite Bedeutungslogik.
STALE_WARN_MIN = 60
# Uhrentripper in die Zukunft bis zu dieser Toleranz gelten als „gerade
# eben“ (0.0) — größere Abweichungen sind keine Frische-Aussage, sondern
# ein Uhrfehler: ``age_minutes`` liefert dann ``None`` (unbekannt), und die
# Station landet in „older“/``older_closed``, statt frischer zu wirken als sie ist.
FUTURE_TOLERANCE_MIN = 2.0

FUELS = ("e5", "e10", "diesel")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value) -> datetime | None:
    """ISO-Zeitstempel (mit oder ohne Offset, 'Z' erlaubt) -> aware datetime."""
    if not value or not isinstance(value, (str, int, float)):
        return None
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts


def is_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def age_minutes(last_seen: datetime | None, now: datetime) -> float | None:
    """Alter einer Meldung in Minuten — dynamisch gegen ``now``.

    Liegt ``last_seen`` bis zu ``FUTURE_TOLERANCE_MIN`` in der Zukunft
    (kleiner Uhrentripper zwischen Collector und Pi), wird auf 0.0 geklemmt.
    Weiter in der Zukunft liegende Stempel sind keine Frische-Aussage,
    sondern ein Uhrfehler — geliefert wird ``None`` (Alter unbekannt),
    damit die Meldung nie frischer wirkt als sie belegt ist. Naive oder
    fehlende Stempel liefern ebenfalls ``None``.
    """
    if last_seen is None:
        return None
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    seconds = (now - last_seen).total_seconds()
    if seconds < -FUTURE_TOLERANCE_MIN * 60.0:
        return None
    return max(0.0, seconds / 60.0)


def freshness_bucket(status: str | None, age: float | None) -> str:
    """Anzeige-Bucket: ``fresh`` (grün/≤30) · ``amber`` (31–60) · ``older``.

    ``older`` deckt Alter > 60 Min., geschlossene Stationen und fehlende
    Alterswerte ab — alles, was nicht mehr wie ein aktuelles Angebot lesen
    darf.
    """
    if status != "open" or age is None:
        return "older"
    if age <= FRESH_MAX_MIN:
        return "fresh"
    if age <= STALE_WARN_MIN:
        return "amber"
    return "older"


def rank_group(row: dict, fuel: str) -> str:
    """``fresh`` nur für echte, offene Sofortangebote mit Kraftstoffpreis.

    Alles andere — geschlossen, veraltet, ohne Preis für ``fuel`` — landet in
    ``older_closed`` (Anzeige: „Ältere / geschlossene Meldungen“).
    """
    age = row.get("age_minutes")
    price = row.get(fuel)
    if (
        row.get("status") == "open"
        and is_number(price)
        and age is not None
        and age <= FRESH_MAX_MIN
    ):
        return "fresh"
    return "older_closed"


def rank_stations(rows: list[dict], fuel: str) -> list[dict]:
    """Fresh-first-Sortierung mit Gruppen-Markierung.

    Rückgabe ist eine neue Liste: Gruppe ``fresh`` (Preis aufsteigend, Name),
    danach ``older_closed`` (offene nach Preis, geschlossene/ohne Preis
    zuletzt, jeweils nach Alter und Name). Jede Zeile erhält ``rank_group``;
    die Eingabe wird nicht mutiert.
    """
    out = [dict(row) for row in rows]

    def sort_key(row: dict):
        group = row["rank_group"]
        closed = row.get("status") != "open"
        price = row.get(fuel)
        price = float(price) if is_number(price) else math.inf
        age = row.get("age_minutes")
        age = float(age) if is_number(age) else math.inf
        name = str(row.get("name") or row.get("station_id") or "")
        return (0 if group == "fresh" else 1, closed, price, age, name.casefold())

    for row in out:
        row["rank_group"] = rank_group(row, fuel)
    out.sort(key=sort_key)
    return out


def group_counts(rows: list[dict]) -> dict[str, int]:
    """Anzahl je Gruppe nach ``rank_group`` (für Summary-Anzeigen).

    Unbekannte oder fehlende Gruppen werden als ``older_closed`` gezählt —
    die Summary darf nie mehr „frische“ melden als die Liste zeigt.
    """
    counts = {"fresh": 0, "older_closed": 0}
    for row in rows:
        key = row.get("rank_group") if row.get("rank_group") == "fresh" else None
        counts[key or "older_closed"] += 1
    return counts


# ---------------------------------------------------------------------------
# Verlauf: echte Extrema über alle gültigen offenen Meldungen im Fenster
# ---------------------------------------------------------------------------


def day_extremes(points: list[dict]) -> tuple[dict | None, dict | None, dict | None]:
    """(Fenster-Tief, Fenster-Hoch, letzte Meldung) über ALLE gültigen Werte.

    ``points`` sind bereits gültige Meldungen ``{"value", "time", "at", "_at"}``
    (siehe ``read_series``: das Fenster sind die letzten 24 Stunden). Die
    Rückgabefelder heißen weiter ``day_min``/``day_max`` — sie benennen das
    Tief bzw. Hoch im betrachteten Fenster. Bei Gleichstand gewinnt die
    früheste Meldung — deterministisch, unabhängig von der Reihenfolge des
    Eingangs.
    """
    valid = [
        p for p in points if is_number(p.get("value")) and p.get("_at") is not None
    ]
    if not valid:
        return None, None, None
    first = valid[0]
    day_min = first
    day_max = first
    for point in valid[1:]:
        if point["value"] < day_min["value"] or (
            point["value"] == day_min["value"] and point["_at"] < day_min["_at"]
        ):
            day_min = point
        if point["value"] > day_max["value"] or (
            point["value"] == day_max["value"] and point["_at"] < day_max["_at"]
        ):
            day_max = point
    last = max(valid, key=lambda p: p["_at"])

    def cell(rec: dict | None) -> dict | None:
        if rec is None:
            return None
        return {
            "value": rec["value"],
            "at": rec.get("time"),
            "timestamp": rec["_at"].isoformat(),
        }

    return cell(day_min), cell(day_max), cell(last)


# ---------------------------------------------------------------------------
# Prognose-Validität: Anzeigegründe statt Pauschalurteil
# ---------------------------------------------------------------------------

VALIDITY_OK = "ok"
VALIDITY_NO_CALIBRATION = "no_calibration"
VALIDITY_LOW_COVERAGE = "low_coverage"
VALIDITY_STALE_FORECAST = "stale_forecast"
VALIDITY_MISSING_POINTS = "missing_points"


def _valid_quantiles(point) -> bool:
    if not isinstance(point, dict):
        return False
    ts = parse_ts(point.get("timestamp"))
    quantiles = [point.get(key) for key in ("q025", "q50", "q975")]
    return bool(
        ts is not None
        and all(is_number(q) for q in quantiles)
        and 0 < quantiles[0] <= quantiles[1] <= quantiles[2]
    )


def has_usable_points(points, now: datetime) -> bool:
    """Mindestens ein gültiger, zukunftsgerichteter Punkt (24-h-Horizont)?"""
    if not isinstance(points, list):
        return False
    for point in points:
        ts = parse_ts(point.get("timestamp")) if isinstance(point, dict) else None
        if ts is None:
            continue
        if not (now <= ts <= now + timedelta(hours=24)):
            continue
        if _valid_quantiles(point):
            return True
    return False


def valid_display_points(points, now: datetime) -> list[dict]:
    """Gefilterte, zeitsortierte Punkte für das Anzeigemodell (nur gültig)."""
    future: list[dict] = []
    if not isinstance(points, list):
        return future
    for point in points:
        if not isinstance(point, dict):
            continue
        ts = parse_ts(point.get("timestamp"))
        quantiles = [point.get(key) for key in ("q025", "q50", "q975")]
        if (
            ts is None
            or not now <= ts <= now + timedelta(hours=24)
            or not all(is_number(q) for q in quantiles)
            or not 0 < quantiles[0] <= quantiles[1] <= quantiles[2]
        ):
            continue
        future.append(
            {
                "timestamp": ts.isoformat(),
                "q025": float(quantiles[0]),
                "q50": float(quantiles[1]),
                "q975": float(quantiles[2]),
                "_at": ts,
            }
        )
    future.sort(key=lambda point: point["_at"])
    return future


def classify_forecast(package: dict | None, row: dict | None, now: datetime) -> dict:
    """Validiertes Prognose-Anzeigemodell mit Gültigkeitsgründen.

    Rückgabe: ``{"valid_for_display": bool, "validity": str,
    "validity_reasons": [str, ...]}`` mit ``validity == "ok"`` genau dann,
    wenn keine Beanstandung gefunden wurde. Die Gründe sind deterministisch
    angeordnet (stale_forecast → no_calibration → low_coverage →
    missing_points) und einzeln nachvollziehbar — kein pauschales
    „Modellstand veraltet“. Diese Anzeige ist **keine** Entscheidungsreife:
    sie erteilt nie eine Aktion und ersetzt keine NAS-Prüfung.
    """
    package = package if isinstance(package, dict) else {}
    row = row if isinstance(row, dict) else {}
    reasons: list[str] = []

    generated = parse_ts(package.get("generated_at"))
    origin = parse_ts(row.get("origin"))
    valid_until = parse_ts(package.get("valid_until"))
    generated_ok = (
        generated is not None and 0 <= (now - generated).total_seconds() <= 86400
    )
    origin_ok = origin is not None and 0 <= (now - origin).total_seconds() <= 86400
    valid_until_ok = "valid_until" not in package or (
        valid_until is not None and now < valid_until
    )
    stale_origin = row.get("stale_data_at_origin") is True
    if stale_origin or not generated_ok or not origin_ok or not valid_until_ok:
        reasons.append(VALIDITY_STALE_FORECAST)

    if row.get("calibrated") is not True:
        reasons.append(VALIDITY_NO_CALIBRATION)

    rolling = row.get("rolling_picp_7d")
    current = rolling.get("current") if isinstance(rolling, dict) else None
    if not (isinstance(current, dict) and current.get("badge") == "green"):
        reasons.append(VALIDITY_LOW_COVERAGE)

    if not has_usable_points(row.get("points"), now):
        reasons.append(VALIDITY_MISSING_POINTS)

    # Reihenfolge stabilisieren (deterministisch für Tests/Anzeige).
    order = {
        VALIDITY_STALE_FORECAST: 0,
        VALIDITY_NO_CALIBRATION: 1,
        VALIDITY_LOW_COVERAGE: 2,
        VALIDITY_MISSING_POINTS: 3,
    }
    reasons = list(dict.fromkeys(reasons))
    reasons.sort(key=order.__getitem__)
    valid = not reasons
    return {
        "valid_for_display": valid,
        "validity": VALIDITY_OK if valid else reasons[0],
        "validity_reasons": reasons,
    }


# ---------------------------------------------------------------------------
# Cache-Härtung: NAS-Payload vor dem Cachen prüfen + bereinigen
# ---------------------------------------------------------------------------


def sanitize_forecasts(payload):
    """NAS-``last_forecasts``-Payload prüfen und bereinigte Kopie liefern.

    Rückgabe: ``(clean, stats)`` mit ``clean`` als neuer Dict (``forecasts``
    gefiltert) und ``stats == {"dropped": int, "kept": int}``. Wirft
    ``ValueError``, wenn das Payload grundsätzlich unbrauchbar ist (kein
    Dict oder ``forecasts`` keine Liste) — der Aufrufer cached dann nicht.

    Ein Eintrag gilt als brauchbar, wenn er ein Dict mit nicht-leerem
    ``station_id`` und String-``fuel`` ist; ``fuel`` wird auf Kleinschreibung
    normalisiert. Alle übrigen Felder bleiben unverändert — die feinere
    Gültigkeitsprüfung (``classify_forecast``) ist Anzeige-Sache und gehört
    nicht hierher.
    """
    if not isinstance(payload, dict):
        raise ValueError("Payload ist kein JSON-Objekt")
    rows = payload.get("forecasts")
    if not isinstance(rows, list):
        raise ValueError("Payload ohne 'forecasts'-Liste")

    clean_rows: list[dict] = []
    dropped = 0
    for row in rows:
        if not isinstance(row, dict):
            dropped += 1
            continue
        station_id = row.get("station_id")
        fuel = row.get("fuel")
        if not (
            isinstance(station_id, str)
            and station_id.strip()
            and isinstance(fuel, str)
            and fuel.strip()
        ):
            dropped += 1
            continue
        clean = dict(row)
        clean["fuel"] = fuel.strip().lower()
        clean["station_id"] = station_id.strip()
        clean_rows.append(clean)

    clean = dict(payload)
    clean["forecasts"] = clean_rows
    stats = {"dropped": dropped, "kept": len(clean_rows)}
    return clean, stats
