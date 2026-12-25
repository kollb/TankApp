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

from .outcomes import threshold_credit, threshold_outcome

#: Raster, auf dem die Prognosepfade und ihre Fensterminima stehen
#: (``engine/config.py::Config.step_minutes``).
GRID_MINUTES = 5
#: So lange gilt eine Meldung weiter, wenn keine neue kommt
#: (``engine/config.py::Config.ffill_minutes``).
CARRY_MINUTES = 30
#: Dieselben Plausibilitätsgrenzen wie in ``engine.data.normalize_observations``.
PRICE_MIN_EUR = 0.40
PRICE_MAX_EUR = 5.00
#: Signifikanzschwelle θ in ct/L — dieselbe wie in ``pside.THETA_CT``.
THETA_CT = 1.0
#: Obergrenze der angenommenen Fahrzeit. Dieselben 45 Minuten, in denen ein
#: Beleg noch als „jetzt getankt“ gilt (``feedback.NOW_GRACE_MINUTES``).
TRIP_MAX_MINUTES = 45

#: (Zeitstempel, Preis oder None, offen?) — eine Beobachtung.
Observation = tuple[dt.datetime, float | None, bool]

_UTC = dt.timezone.utc
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=_UTC)


def _as_utc(stamp: dt.datetime) -> dt.datetime:
    """Absoluter Zeitstempel; naive Ledger-Zeiten wie bisher als UTC lesen."""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_UTC)
    return stamp.astimezone(_UTC)


def _grid_ceil(stamp: dt.datetime) -> dt.datetime:
    """Rasterpunkt, ab dem eine Meldung bekannt ist (``engine/data.py``)."""
    step = GRID_MINUTES * 60
    seconds = (_as_utc(stamp) - _EPOCH).total_seconds()
    return _EPOCH + dt.timedelta(seconds=math.ceil(seconds / step) * step)


def _grid_floor(stamp: dt.datetime) -> dt.datetime:
    """Letzte Verfügbarkeitsgridstelle vor oder bei ``stamp``."""
    step = GRID_MINUTES * 60
    seconds = (_as_utc(stamp) - _EPOCH).total_seconds()
    return _EPOCH + dt.timedelta(seconds=math.floor(seconds / step) * step)


def observation_price(value: Any) -> float | None:
    """Ein endlicher, plausibler Preis oder ``None`` als Barriere.

    Die Grenzen und die boolesche Ausnahmen entsprechen
    ``engine.data.normalize_observations``. Numerische Strings und NumPy-Skalare
    bleiben lesbar; ``True``/``False`` sind keine Fuelpreise.
    """
    dtype = getattr(value, "dtype", None)
    if isinstance(value, bool) or (dtype is not None and str(dtype) == "bool"):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or not PRICE_MIN_EUR <= price <= PRICE_MAX_EUR:
        return None
    return price


def _slot_states(
    observations: Iterable[Observation],
) -> list[tuple[dt.datetime, dt.datetime, float | None]]:
    """Letzte Meldung je Verfügbarkeitsgridpunkt.

    Wie in ``engine.data.prepare_series`` gewinnt bei mehreren Meldungen in
    derselben Gridzelle die letzte Eingabezeile. Ein geschlossener oder
    ungültiger Datensatz bleibt als ``None``-Zustand erhalten und sperrt den
    Übertrag des alten Preises. Die Grid-/Statuslogik entspricht dabei dem
    Rohzustand vor dem Hampel-Filter: Live- und Replay-Settlement lesen die
    beobachteten Rohpreise; der Hampel-Filter ist eine Trainingsaufbereitung,
    keine nachträgliche Settlement-Wahrheit.
    """
    slots: dict[dt.datetime, tuple[dt.datetime, float | None]] = {}
    for stamp, price, is_open in sorted(observations, key=lambda item: item[0]):
        stamp = _as_utc(stamp)
        value = observation_price(price) if is_open else None
        slots[_grid_ceil(stamp)] = (stamp, value)
    return [(slot, stamp, price) for slot, (stamp, price) in sorted(slots.items())]


def _price_on_grid(
    states: list[tuple[dt.datetime, dt.datetime, float | None]], grid: dt.datetime
) -> float | None:
    """Frischer offener Preis in genau einem Engine-Gridpunkt."""
    state: tuple[dt.datetime, float | None] | None = None
    for slot, stamp, price in states:
        if slot > grid:
            break
        # Auch ``None`` ist ein Zustand: Schließung/ungültiger Preis beendet
        # den Carry, statt den vorherigen offenen Preis wiederzuactivieren.
        state = (stamp, price)
    if state is None:
        return None
    stamp, price = state
    if grid - stamp > dt.timedelta(minutes=CARRY_MINUTES):
        return None
    return price


def _window_grid(start: dt.datetime, end: dt.datetime) -> list[dt.datetime]:
    """Gridpunkte innerhalb des inklusiven Fensters ``[start, end]``."""
    start = _as_utc(start)
    end = _as_utc(end)
    if end < start:
        return []
    first = _grid_ceil(start)
    last = _grid_floor(end)
    if first > last:
        return []
    step = dt.timedelta(minutes=GRID_MINUTES)
    out = []
    current = first
    while current <= last:
        out.append(current)
        current += step
    return out


def window_minimum(
    observations: Iterable[Observation], start: dt.datetime, end: dt.datetime
) -> float | None:
    """Billigster frischer offener Preis an den Gridpunkten ``[start, end]``.

    Die Gridpunkte sind Verfügbarkeitszeitpunkte, nicht Polling-Zeitpunkte.
    Ein vor ``start`` liegender frischer Preis wird daher genau dann
    übernommen, wenn er im Rohzustand von ``engine.data.prepare_series`` an
    ``start`` noch gilt. Eine Schließung oder ein ungültiger Datensatz
    unterbricht ihn. Der Fensterendpunkt ist eingeschlossen; später verfügbare
    Preise zählen nicht. Der kausale Hampel-Filter verändert diese Rohbeobachtung
    nicht: Er gehört zum Training, nicht zur nachträglichen Abrechnung.
    """
    states = _slot_states(observations)
    best: float | None = None
    for grid in _window_grid(start, end):
        price = _price_on_grid(states, grid)
        if price is not None and (best is None or price < best):
            best = price
    return best


def window_diagnostics(
    observations: Iterable[Observation], start: dt.datetime, end: dt.datetime
) -> dict[str, Any]:
    """Abdeckung und Minimum eines Ereignisfensters — **nur Messung**.

    Dieselben Gridpunkte, dieselbe Frische und dieselben Barrieren wie
    :func:`window_minimum`; zurück kommen zusätzlich die Zahl der nicht
    belegten Punkte, der erste/letzte belegte Zeitpunkt sowie die Zeitspanne
    zwischen Meldung und Fensterbeginn. Damit lässt sich im Replay trennen,
    ob eine Abweichung aus fehlenden Polls, aus der Schließbarriere oder aus
    der Preiseinheit kommt. Die Funktion verändert keine Abrechnung.
    """
    states = _slot_states(observations)
    grid = _window_grid(start, end)
    covered: list[tuple[dt.datetime, float]] = []
    for point in grid:
        price = _price_on_grid(states, point)
        if price is not None:
            covered.append((point, price))
    used = [state for state in states if state[0] <= _grid_floor(end)]
    return {
        "grid_points": len(grid),
        "covered_points": len(covered),
        "missing_points": len(grid) - len(covered),
        "minimum": min((price for _, price in covered), default=None),
        "first_covered": covered[0][0].isoformat() if covered else None,
        "last_covered": covered[-1][0].isoformat() if covered else None,
        "observations_before_end": len(used),
        "last_observation": used[-1][1].isoformat() if used else None,
        "last_observation_price": used[-1][2] if used else None,
    }


def price_at(observations: Iterable[Observation], when: dt.datetime) -> float | None:
    """Offener Preis am letzten Gridpunkt vor oder bei ``when``.

    Eine Meldung um 12:03 ist erst um 12:05 verfügbar. Bei einer Ankunft um
    12:04 wird deshalb der Zustand um 12:00 gelesen; bei 12:05 der neue
    Zustand. Frische und Schließbarriere sind identisch zu ``window_minimum``.
    """
    states = _slot_states(observations)
    return _price_on_grid(states, _grid_floor(when))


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


def evaluate_decision_outcome(
    action: str | None,
    saving_ct: float,
    theta_ct: float = THETA_CT,
) -> float:
    """Zählanteil des Abrechnungsergebnisses für eine Ersparnis in ct/L.

    ``1.0`` = Win, ``0.5`` = exakt auf der Schwelle θ, ``0.0`` = Loss. Das
    ist **die eine** Funktion, die sowohl die Verteilungs-P (``pside`` rechnet
    ``P = mean_m evaluate_decision_outcome(action, saving_m)`` über die
    Monte-Carlo-Pfade) als auch die Abrechnung (``event_outcome`` auf dem
    realisierten Pfad) aufruft. ``wait`` und ``refuel_now`` sind exakte
    Komplemente: ``wait`` zählt ``saving > θ``, ``refuel_now`` zählt
    ``saving < θ``; an ``saving == θ`` teilen sie sich den halben Treffer.

    Solange beide Seiten dieselbe Funktion lesen, gilt
    ``P = E[Y | F_t]`` und der Brier-Score ist ein strictly proper scoring
    rule. Eine eigene Grenzregel an einer der beiden Stellen kippt genau
    diese Identität (Befund 0.92.1: ±θ als neutrale Zone in der Abrechnung).
    """
    if action == "wait":
        return threshold_credit(saving_ct - theta_ct, 0.0)
    if action == "refuel_now":
        return threshold_credit(theta_ct - saving_ct, 0.0)
    return 0.0


def event_outcome(
    action: str | None,
    price_now: float,
    p_realized: float,
    *,
    snapshot: dict[str, Any] | None = None,
) -> tuple[str, float] | None:
    """``(outcome, regret_eur)`` der Aktion — ``None`` für fremde Aktionen.

    ``outcome`` ist ``win``/``loss`` und nur exakt auf der Schwelle ``tie``.
    Eine neutrale Zone gibt es nicht: ``p_besser`` kennt auch keine. Die
    Zählregel kommt aus :func:`evaluate_decision_outcome` — derselbe Code wie
    in der Verteilungs-P.
    """
    snapshot = snapshot or {}
    saving = price_now - p_realized
    liters = _number(snapshot.get("liters_assumed")) or 40.0
    if action in ("wait", "refuel_now"):
        credit = evaluate_decision_outcome(action, saving * 100.0, THETA_CT)
        outcome = "win" if credit == 1.0 else ("tie" if credit == 0.5 else "loss")
        if action == "wait":
            loss = max(0.0, -saving) * liters
        else:
            loss = max(0.0, saving) * liters
        return outcome, round(loss, 2) if outcome == "loss" else 0.0
    if action == "refuel_elsewhere":
        net = elsewhere_net_eur(snapshot, price_now, p_realized)
        outcome = threshold_outcome(net, 0.0)
        loss = max(0.0, -net)
        return outcome, round(loss, 2) if outcome == "loss" else 0.0
    return None


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None
