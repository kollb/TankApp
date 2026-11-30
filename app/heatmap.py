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
from collections import defaultdict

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

    # Gruppiere Punkte je Zelle
    # Für probability brauchen wir Stadtmedian je Zelle, je Stunde oder gesamt
    cell_prices_all = defaultdict(list)  # (dow, hour) -> list prices aller Stationen
    cell_prices_station = defaultdict(
        list
    )  # (dow, hour) -> list prices gefilterte Station
    # O11: Comparator must exclude the selected station's whole cell sample,
    # not merely one current row, otherwise its own price shifts the median.
    cell_prices_by_station = defaultdict(lambda: defaultdict(list))
    hour_prices = defaultdict(list)  # hour -> list prices aller Wochentage
    used_stamps: list[dt.datetime] = []  # echte Reichweite der verwendeten Preise
    used_stations: set = set()  # nur Stationen, deren Preise wirklich zählen
    points_before_law = 0  # B30: nutzbare Preise vor der Bodenkante
    floor = _as_utc(law_floor) if law_floor is not None else None

    for p in points:
        ts = p["timestamp"]
        if not isinstance(ts, dt.datetime):
            continue
        price = p.get("price")
        if price is None or not math.isfinite(price):
            continue
        stamp = _as_utc(ts)
        # B30: Vor der 12-Uhr-Bodenkante galt eine andere Rechtslage. Diese
        # Preise zählen nicht mit — gezählt werden sie trotzdem, damit die
        # Anzeige sagen kann, wie viel Bestand die Kante ausblendet.
        if floor is not None and stamp < floor:
            points_before_law += 1
            continue
        dow, hour = _berlin_dow_hour(ts)
        used_stamps.append(stamp)
        if p.get("station_id") is not None and (
            station_id is None or p.get("station_id") == station_id
        ):
            # `stations` beschreibt, wessen Preise in der Matrix stehen —
            # mit Stationsfilter also genau eine Station, nicht die Stadt.
            used_stations.add(p["station_id"])
        cell_prices_all[(dow, hour)].append(price)
        station_key = p.get("station_id")
        if station_key is not None:
            cell_prices_by_station[(dow, hour)][station_key].append(price)
        hour_prices[hour].append(price)
        if station_id is None or p.get("station_id") == station_id:
            cell_prices_station[(dow, hour)].append(price)

    # Gesamtmedian für city (über alle Punkte)
    all_prices_flat = [price for lst in cell_prices_all.values() for price in lst]
    overall_median = _median(all_prices_flat)

    # B12: Spaltenmedian je Stunde (alle Wochentage, alle Stationen des Fensters)
    hour_median = {h: _median(lst) for h, lst in hour_prices.items()}

    # Matrix aufbauen 7×24 — plus Zähler je Zelle: Die GUI blendet Zellen
    # mit zu wenigen Preisen aus (sonst kürt ein einzelner Nacht-Preis die
    # „günstigste Stunde“). Die Werte bleiben ehrlich im Payload, die
    # Deutung („belastbar oder nicht“) trifft die Anzeige.
    matrix = [[None for _ in range(24)] for _ in range(7)]
    counts = [[0 for _ in range(24)] for _ in range(7)]
    # Stichprobe der Vergleichs-Basis je Zelle (nur probability): mit Station
    # der Stadtmedian derselben Zelle, bei basis=hour der Spalten-Median,
    # bei basis=overall der Gesamtmedian des Fensters (dann überall gleich).
    # Für level gibt es keine Vergleichs-Basis → None statt erfundener Zahlen.
    reference_counts = None if kind == "level" else [[0] * 24 for _ in range(7)]
    overall_count = len(all_prices_flat)
    for dow in range(7):
        for hour in range(24):
            key = (dow, hour)
            if reference_counts is not None:
                if station_id:
                    reference_counts[dow][hour] = sum(
                        len(values)
                        for sid, values in cell_prices_by_station.get(key, {}).items()
                        if sid != station_id
                    )
                elif basis == "hour":
                    reference_counts[dow][hour] = len(hour_prices.get(hour, ()))
                else:
                    reference_counts[dow][hour] = overall_count
            if kind == "level":
                lst = (
                    cell_prices_station[key]
                    if cell_prices_station
                    else cell_prices_all[key]
                )
                counts[dow][hour] = len(lst)
                median = _median(lst)
                matrix[dow][hour] = None if median is None else round(median, 3)
            else:  # probability
                if station_id:
                    # O11: P(selected station ≤ median of every *other*
                    # station) per cell. This is LOO on station identity, so
                    # repeated samples of the selected station cannot pull its
                    # comparator toward themselves.
                    reference_values = [
                        price
                        for sid, values in cell_prices_by_station.get(key, {}).items()
                        if sid != station_id
                        for price in values
                    ]
                    reference = _median(reference_values)
                    lst = cell_prices_station.get(key, [])
                elif basis == "hour":
                    # B12: P(Preis ≤ Median derselben Stunde) — Tagesgang raus
                    reference = hour_median.get(hour)
                    lst = cell_prices_all.get(key, [])
                else:
                    # P(Preis ≤ Gesamtmedian) je Zelle
                    reference = overall_median
                    lst = cell_prices_all.get(key, [])
                counts[dow][hour] = len(lst)
                if not lst or reference is None:
                    matrix[dow][hour] = None
                else:
                    cnt = sum(1 for price in lst if price <= reference + 1e-9)
                    matrix[dow][hour] = round(cnt / len(lst) * 100, 1)

    total_points = len(used_stamps)
    station_points = (
        sum(len(v) for v in cell_prices_station.values())
        if station_id
        else total_points
    )
    stations_involved = len(used_stations)

    return {
        "days": DAYS,
        "hours": HOURS,
        "matrix": matrix,
        "counts": counts,
        "reference_counts": reference_counts,
        "points": station_points if station_id else total_points,
        "stations": stations_involved,
        "basis": basis,
        # Echte Reichweite der verwendeten Preise (UTC, ISO-8601) — das
        # angefragte Fenster ist oft größer als der Bestand.
        "range_from": min(used_stamps).isoformat() if used_stamps else None,
        "range_to": max(used_stamps).isoformat() if used_stamps else None,
        # B30: Bodenkante der 12-Uhr-Regel und was sie ausblendet. Beides
        # steht im Payload, damit die GUI die Reichweite erklären kann, statt
        # eine kleinere Stichprobe still zu akzeptieren.
        "law_floor": law_floor.isoformat() if law_floor is not None else None,
        "points_before_law": points_before_law,
    }
