"""Ein Ereignis je Empfehlung — für P, Live-Settlement und Replay.

Eine Wahrscheinlichkeit lässt sich nur prüfen, wenn die Abrechnung **dieselbe**
Frage beantwortet, die beim Ausspielen gestellt wurde. Dieses Modul ist die
einzige Stelle, die festlegt, was „eingetroffen“ heißt; ``app/feedback.py``
(Live) und ``app/replay.py`` (Historie) rechnen beide hierüber ab.

=================== ==================================== =======================
Aktion              Zeitraum                             Ereignis
=================== ==================================== =======================
``wait``            Rasterpunkte ``[Start, Ende]``       ``p_jetzt − min > θ``
``refuel_now``      derselbe                             ``p_jetzt − min < θ``
``refuel_elsewhere`` Ankunft an der Alternative          Nettovorteil ``> 0``
=================== ==================================== =======================

``wait`` und ``refuel_now`` sind damit exakt ``p_besser`` und
``1 − p_besser`` (``app/pside.py::p_better``): gleiche Rasterpunkte, gleiche
Schwelle θ = 1 ct/L, gleiche Gleichstandsregel (``app/outcomes.py``).

Bis 0.92.0 rechnete das Settlement mit einem anderen Zeitraum
(30 Minuten davor, 60 Minuten danach) und zählte Ersparnisse innerhalb ±θ als
halben Treffer. Ein perfekt kalibriertes Modell wirkte dadurch bei ``wait``
um 5–10 Prozentpunkte zu vorsichtig und bestand das M7-Gate nie. Die
Kulanzzeiten gelten weiter für **Belege** (hat der Nutzer die Empfehlung
befolgt?) — das ist eine andere Frage.

``refuel_elsewhere`` heißt „jetzt fahren“. Abgerechnet wird deshalb der Preis
bei der Ankunft, nicht das billigste Fenster Stunden später. Der Vorteil folgt
derselben Formel wie die Empfehlung (``app/route.py::net_economics``). Eine
Verteilungs-P gibt es dafür nicht: Beide Preise sind beim Ausspielen bekannt,
die Prognose ist nicht beteiligt. Solche Zeilen zählen in der Trefferquote,
aber nicht im M7-Gate — sonst öffnete ein triviales „100 %“ ein Gate, das die
Prognoseverteilung prüfen soll.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Iterable

from .outcomes import threshold_outcome

#: Raster, auf dem die Prognosepfade und ihre Fensterminima stehen
#: (``engine/config.py::Config.step_minutes``).
GRID_MINUTES = 5
#: So lange gilt eine Meldung weiter, wenn keine neue kommt
#: (``engine/config.py::Config.ffill_minutes``).
CARRY_MINUTES = 30
#: Signifikanzschwelle θ in ct/L — dieselbe wie in ``pside.THETA_CT``.
THETA_CT = 1.0
#: Obergrenze der angenommenen Fahrzeit. Dieselben 45 Minuten, in denen ein
#: Beleg noch als „jetzt getankt“ gilt (``feedback.NOW_GRACE_MINUTES``).
TRIP_MAX_MINUTES = 45

#: (Zeitstempel, Preis oder None, offen?) — eine Beobachtung.
Observation = tuple[dt.datetime, float | None, bool]

_UTC = dt.timezone.utc
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=_UTC)


def _grid_ceil(stamp: dt.datetime) -> dt.datetime:
    """Rasterpunkt, ab dem eine Meldung bekannt ist (``engine/data.py``)."""
    step = GRID_MINUTES * 60
    seconds = (stamp - _EPOCH).total_seconds()
    return _EPOCH + dt.timedelta(seconds=math.ceil(seconds / step) * step)


def _slot_states(
    observations: Iterable[Observation],
) -> list[tuple[dt.datetime, dt.datetime, float | None]]:
    """Letzte Meldung je Rasterpunkt: (Rasterpunkt, Zeitstempel, Preis|None)."""
    slots: dict[dt.datetime, tuple[dt.datetime, float | None]] = {}
    for stamp, price, is_open in sorted(observations, key=lambda item: item[0]):
        slots[_grid_ceil(stamp)] = (stamp, price if is_open else None)
    return [(slot, stamp, price) for slot, (stamp, price) in sorted(slots.items())]


def window_minimum(
    observations: Iterable[Observation], start: dt.datetime, end: dt.datetime
) -> float | None:
    """Billigster offener Preis an den Rasterpunkten ``[start, end]``.

    Dieselbe Abbildung wie in der Engine: Eine Meldung gilt ab dem nächsten
    Rasterpunkt, und ohne neue Meldung gilt die letzte bis zu
    ``CARRY_MINUTES`` weiter. Ohne diesen Übertrag fehlte ein Preis, der kurz
    vor dem Fenster gesetzt wurde und darin noch galt. Eine Schließung beendet
    den Übertrag. ``None``: kein offener Preis bekannt — nie ein Ersatzwert.
    """
    carry: tuple[dt.datetime, float | None] | None = None
    best: float | None = None
    for slot, stamp, price in _slot_states(observations):
        if slot <= start:
            carry = (stamp, price)
            continue
        if slot > end:
            break
        if price is not None and (best is None or price < best):
            best = price
    if (
        carry is not None
        and carry[1] is not None
        and start - carry[0] <= dt.timedelta(minutes=CARRY_MINUTES)
        and (best is None or carry[1] < best)
    ):
        best = carry[1]
    return best


def price_at(observations: Iterable[Observation], when: dt.datetime) -> float | None:
    """Offener Preis, der zu ``when`` galt — sonst ``None``."""
    state: tuple[dt.datetime, float | None] | None = None
    for stamp, price, is_open in sorted(observations, key=lambda item: item[0]):
        if stamp > when:
            break
        state = (stamp, price if is_open else None)
    if state is None or when - state[0] > dt.timedelta(minutes=CARRY_MINUTES):
        return None
    return state[1]


def arrival_time(
    emitted_at: dt.datetime, economics: dict[str, Any] | None
) -> dt.datetime:
    """Ankunft an der Alternative: Ausspielen + angenommene Fahrzeit.

    Grundlage sind Umweg und Tempo aus der Empfehlung. Der Umweg enthält bei
    Extrafahrten den Rückweg, die Fahrzeit ist also eher zu lang als zu kurz.
    """
    minutes = 0.0
    if isinstance(economics, dict):
        try:
            detour_km = float(economics.get("detour_km_total_est") or 0.0)
            speed_kmh = float(economics.get("speed_kmh") or 0.0)
        except (TypeError, ValueError):
            detour_km = speed_kmh = 0.0
        if detour_km > 0 and speed_kmh > 0:
            minutes = detour_km / speed_kmh * 60.0
    return emitted_at + dt.timedelta(minutes=min(float(TRIP_MAX_MINUTES), minutes))


def event_window(
    snapshot: dict[str, Any], parse
) -> tuple[dt.datetime, dt.datetime] | None:
    """Zeitraum, in dem sich das Ereignis entscheidet — ``None`` ohne Angabe.

    ``parse`` ist ``feedback._parse_ts`` (Altbestand kennt mehrere Formate).
    """
    if snapshot.get("action") == "refuel_elsewhere":
        emitted = parse(snapshot.get("emitted_at"))
        if emitted is None:
            return None
        arrival = arrival_time(emitted, snapshot.get("elsewhere_economics"))
        return arrival, arrival
    start = parse(snapshot.get("window_start"))
    end = parse(snapshot.get("window_end"))
    if start is None or end is None or end < start:
        return None
    return start, end


def event_station(snapshot: dict[str, Any]) -> str | None:
    """Station, deren Preis zählt: bei „woanders“ die Alternative."""
    key = (
        "alt_station_id"
        if snapshot.get("action") == "refuel_elsewhere"
        else "station_id"
    )
    value = snapshot.get(key)
    return str(value) if value else None


def shadow_view(snapshot: dict[str, Any]) -> dict[str, Any] | None:
    """Grauzonen-Snapshot als ``wait``-Frage — nur für die Schattenwertung.

    Zwischen 40 und 60 % gibt die Tabelle keinen Rat. Die Wahrscheinlichkeit
    war trotzdem eine Aussage, und ob sie stimmt, lässt sich prüfen: Hätte
    Warten in etwa der Hälfte der Fälle gelohnt? ``None``, wenn der Snapshot
    keine Grauzone ist oder keine Wahrscheinlichkeit trägt (Altbestand).
    """
    if snapshot.get("action") != "no_advice":
        return None
    if snapshot.get("decline_code") != "gray_zone":
        return None
    p_wait = _number(snapshot.get("shadow_p_wait"))
    if p_wait is None or p_wait > 1.0:
        return None
    return {**snapshot, "action": "wait", "shadow_p_wait": p_wait}


def realized_price(
    action: str | None,
    observations: Iterable[Observation],
    start: dt.datetime,
    end: dt.datetime,
) -> float | None:
    """Der Preis, über den das Ereignis entscheidet."""
    if action == "refuel_elsewhere":
        return price_at(observations, end)
    return window_minimum(observations, start, end)


def elsewhere_net_eur(
    snapshot: dict[str, Any], price_now: float, p_realized: float
) -> float:
    """Nettovorteil der Fahrt zum tatsächlich angetroffenen Preis.

    Ohne gespeicherte Umwegdaten (Altbestand) bleibt der Bruttovorteil: Er
    behauptet keine Kosten, die niemand mehr kennt.
    """
    from .route import net_economics

    economics = snapshot.get("elsewhere_economics")
    liters = _number(snapshot.get("liters_assumed")) or 40.0
    if isinstance(economics, dict):
        reference = _number(economics.get("reference_price"))
        try:
            return net_economics(
                reference if reference is not None else price_now,
                p_realized,
                _number(economics.get("liters_assumed")) or liters,
                float(economics["detour_km_total_est"]),
                float(economics["consumption_l_100km"]),
                float(economics["speed_kmh"]),
                float(economics["time_value_eur_h"]),
            )["net_eur"]
        except (KeyError, TypeError, ValueError):
            pass
    return (price_now - p_realized) * liters


def event_outcome(
    action: str | None,
    price_now: float,
    p_realized: float,
    *,
    snapshot: dict[str, Any] | None = None,
) -> tuple[str, float] | None:
    """``(outcome, regret_eur)`` der Aktion — ``None`` für fremde Aktionen.

    ``outcome`` ist ``win``/``loss`` und nur exakt auf der Schwelle ``tie``.
    Eine neutrale Zone gibt es nicht: ``p_besser`` kennt auch keine.
    """
    snapshot = snapshot or {}
    theta = THETA_CT / 100.0
    saving = price_now - p_realized
    liters = _number(snapshot.get("liters_assumed")) or 40.0
    if action == "wait":
        outcome = threshold_outcome(saving, theta)
        loss = max(0.0, -saving) * liters
    elif action == "refuel_now":
        outcome = threshold_outcome(saving, theta, positive_is_win=False)
        loss = max(0.0, saving) * liters
    elif action == "refuel_elsewhere":
        net = elsewhere_net_eur(snapshot, price_now, p_realized)
        outcome = threshold_outcome(net, 0.0)
        loss = max(0.0, -net)
    else:
        return None
    return outcome, round(loss, 2) if outcome == "loss" else 0.0


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None
