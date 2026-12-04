"""Heatmaps DoW×Stunde — Niveau (Median) + Cheap-Probability.

Input: list of points {timestamp: datetime (UTC aware), station_id, price: float}
Output: matrix 7×24 (Mo=0 .. So=6, Stunde 0..23 Berlin)

- kind=level: Medianpreis je Zelle
- kind=probability: P(Preis ≤ Vergleichsmedian) je Zelle (Cheap-Probability)

Für station_id-Filter:
  level = Median dieser Station je Zelle
  probability = P(Station ≤ Stadtmedian_je_Zelle)

Für city (kein station_id):
  level = Median über alle Stationen je Zelle
  probability je nach ``basis`` (B12):
    basis="overall" → P(Preis ≤ Gesamtmedian aller Preise des Fensters)
    basis="hour"    → P(Preis ≤ Median **derselben Stunde**) — Spalten-Basis,
                      die den Tagesgang herausrechnet, damit die Wochentage
                      (Zeilen) fair vergleichbar bleiben

Die Vergleichs-Basis wirkt nur auf ``probability`` ohne ``station_id``; mit
Station vergleicht die Heatmap ohnehin gegen den Zellen-Median, mit
``kind=level`` ist sie wirkungslos.

**Bodenkante der 12-Uhr-Regel (B30).** Seit dem in ``engine/config.py:
price_law_local`` stehenden Zeitpunkt darf der Preis nur noch mittags erhöht
werden; davor galt das Gegenteil (Tief am Abend, Hoch am Morgen — belegt in
docs/archiv/README.md, 12-Uhr-Regel-Befund 18.09.2026 — nicht im Bestand). Mit ``law_floor`` zählen deshalb nur
Beobachtungen **ab** diesem Zeitpunkt: Eine Heatmap, die beide Rechtslagen
mischt, zeigt die alte Welt. Die verworfenen Preise verschwinden nicht
kommentarlos — ``points_before_law`` zählt sie.

Neben den Werten liefert das Ergebnis zwei Ehrlichkeits-Angaben, die die GUI
braucht, um nicht zu übertreiben (P0 12.09.2026 — „günstigste Stunde 06–08
Uhr, 100 % Chance“, obwohl der Tracking-Bestand erst vier Tage alt war):

- ``range_from`` / ``range_to``: echte Reichweite der verwendeten Preise.
  Das angefragte Fenster (``weeks``) ist oft deutlich größer als der Bestand,
  sonst wirken leere Wochentags-Zeilen wie Datenverlust.
- ``reference_counts``: Stichprobe der **Vergleichs-Basis** je Zelle (nur
  ``probability``). Eine Zelle kann 8+ eigene Preise haben und trotzdem ein
  Artefakt sein — wenn der Stunden-Median selbst aus 16 Preisen besteht, sind
  „100 % günstig“ Mechanik, keine Aussage.
"""

import datetime as dt
import math

import pandas as pd

try:
    from zoneinfo import ZoneInfo

    BERLIN = ZoneInfo("Europe/Berlin")
except Exception:
    BERLIN = dt.timezone.utc


DAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
HOURS = list(range(24))
# B12: erlaubte Vergleichs-Basen der Cheap-Probability ohne Station.
BASES = ("overall", "hour")


def _berlin_dow_hour(ts: dt.datetime):
    try:
        b = ts.astimezone(BERLIN)
    except Exception:
        b = ts
    return b.weekday(), b.hour


def _as_utc(ts: dt.datetime) -> dt.datetime:
    """Naive Zeitstempel als UTC lesen — sonst wirft min()/max() TypeError."""
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=dt.timezone.utc)


def _median(values: list[float]):
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 == 1 else (s[n // 2 - 1] + s[n // 2]) / 2


def build_heatmap(
    points: list[dict],
    kind: str = "level",
    station_id: str | None = None,
    basis: str = "overall",
    law_floor: dt.datetime | None = None,
):
    """7×24-Matrix (DoW × Stunde) aus offenen Preispunkten.

    ``basis`` (B12) bestimmt die Vergleichsgröße der Cheap-Probability **ohne**
    ``station_id``: ``overall`` = Gesamtmedian des Fensters (wie bisher),
    ``hour`` = Median derselben Stunde über alle Wochentage (Spalten-Basis).

    ``law_floor`` (B30) ist die UTC-Instanz der 12-Uhr-Bodenkante: nutzbare
    Preise davor fallen aus der Matrix und werden in ``points_before_law``
    gezählt. ``None`` = keine Kante (``TANKAPP_LAW_FLOOR=0``).
    """
    if basis not in BASES:
        raise ValueError("invalid_basis")

    # Preserve the old input acceptance and timestamp/range semantics. Grouping
    # and comparisons below operate on columns, not per-cell Python lists.
    valid = [
        p
        for p in points
        if isinstance(p.get("timestamp"), dt.datetime)
        and p.get("price") is not None
        and math.isfinite(p["price"])
    ]
    floor = _as_utc(law_floor) if law_floor is not None else None
    before = sum(
        1 for p in valid if floor is not None and _as_utc(p["timestamp"]) < floor
    )
    valid = [p for p in valid if floor is None or _as_utc(p["timestamp"]) >= floor]
    stamps = [_as_utc(p["timestamp"]) for p in valid]
    matrix = [[None] * 24 for _ in range(7)]
    counts = [[0] * 24 for _ in range(7)]
    reference_counts = None if kind == "level" else [[0] * 24 for _ in range(7)]
    stations = set()
    if valid:
        # Naive datetime.astimezone() historically uses the host local zone;
        # preserve that rare input case while normal UTC inputs stay vectorized.
        local_inputs = [
            p["timestamp"].astimezone(BERLIN)
            if p["timestamp"].tzinfo is None
            else p["timestamp"]
            for p in valid
        ]
        local = pd.to_datetime(local_inputs, utc=True).tz_convert(BERLIN)
        frame = pd.DataFrame(
            {
                "dow": local.day_of_week,
                "hour": local.hour,
                "price": [p["price"] for p in valid],
                "station": [p.get("station_id") for p in valid],
            }
        )
        selected = (
            frame if station_id is None else frame.loc[frame.station.eq(station_id)]
        )
        stations = set(selected.station.dropna())
        # Historical level fallback: if the station had no samples at all,
        # the city matrix was returned, while points/stations remained zero.
        level_source = selected if len(selected) else frame
        keys = ["dow", "hour"]
        probability_source = selected if station_id else frame
        grouped = (
            (level_source if kind == "level" else probability_source)
            .groupby(keys)
            .price
        )
        sizes = grouped.size()
        if kind == "level":
            values = grouped.median()
        else:
            if station_id:
                others = frame.loc[frame.station.notna() & frame.station.ne(station_id)]
                reference_group = others.groupby(keys).price
                references = reference_group.median()
                ref_counts = reference_group.size()
                ref = pd.MultiIndex.from_frame(selected[keys]).map(references)
                ref = pd.Series(ref, index=selected.index)
            elif basis == "hour":
                reference_group = frame.groupby("hour").price
                refs_by_hour = reference_group.median()
                counts_by_hour = reference_group.size()
                ref = probability_source.hour.map(refs_by_hour)
            else:
                ref = pd.Series(frame.price.median(), index=probability_source.index)
            comparisons = probability_source.assign(
                cheap=probability_source.price.le(ref + 1e-9)
            )
            values = comparisons.groupby(keys).cheap.mean() * 100
        for (dow, hour), n in sizes.items():
            counts[dow][hour] = int(n)
            if kind == "level":
                matrix[dow][hour] = round(float(values.loc[dow, hour]), 3)
            else:
                if station_id and (dow, hour) not in references.index:
                    continue
                matrix[dow][hour] = round(float(values.loc[dow, hour]), 1)
        if reference_counts is not None:
            for dow in range(7):
                for hour in range(24):
                    if station_id:
                        reference_counts[dow][hour] = int(
                            ref_counts.get((dow, hour), 0)
                        )
                    elif basis == "hour":
                        reference_counts[dow][hour] = int(counts_by_hour.get(hour, 0))
                    else:
                        reference_counts[dow][hour] = len(frame)
        station_points = len(selected)
    else:
        station_points = 0
    return {
        "days": DAYS,
        "hours": HOURS,
        "matrix": matrix,
        "counts": counts,
        "reference_counts": reference_counts,
        "points": station_points if station_id else len(valid),
        "stations": len(stations),
        "basis": basis,
        "range_from": min(stamps).isoformat() if stamps else None,
        "range_to": max(stamps).isoformat() if stamps else None,
        "law_floor": law_floor.isoformat() if law_floor is not None else None,
        "points_before_law": before,
    }
