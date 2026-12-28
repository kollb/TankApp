"""P-Seite des Decision Layers zur Laufzeit (Konzept §4.1–4.3).

Rechnet rein in Python über die veröffentlichten Draws
(``app/model_jobs.py`` → ``engine/probabilities.py`` → ``current.json``).
Keine numpy/pandas-Abhängigkeit im Live-API-Pfad; die Listen sind klein
(≤ 500 Draws × ≤ 84 Fenster).

Alle Wahrscheinlichkeiten sind relative Häufigkeiten über dieselben Draws;
``None`` bedeutet „keine Aussage“ (Block ungestützt oder Draws fehlen) und
ist strikt von ``0.0`` zu unterscheiden.

**Eine Lücke, zwei Schreibweisen (O44).** ``engine.probabilities`` füllt
ungestützte Blöcke mit ``NaN``. Auf dem Weg in die Veröffentlichung macht
``engine.storage.json_safe`` daraus ``null``, und ``json.loads`` liest das
als ``None`` zurück — dieselbe Aussage in einer anderen Schreibweise. Geprüft
wird sie hier **einmal** (:func:`_supported`), nicht an jeder Rechenstelle
erneut: Vor 0.49.1 filterten die Funktionen nur ``NaN`` (``value == value``),
und der Live-Pfad stürzte an ``None`` mit ``TypeError`` ab — ``/decide``
antwortete dann ``decide_failed``, sobald die Veröffentlichung einen einzigen
ungestützten Block im Umfeld eines Fensters trug.
"""

from __future__ import annotations

import math
import statistics

# Signifikanzschwelle gegen Rauschen (§4.1: θ = 1 ct/L) — P und Abrechnung
# lesen denselben Wert.
from .decision_event import THETA_CT, evaluate_decision_outcome
from .outcomes import threshold_credit
from .route import net_economics

# F3-Fenster-P: Umfeld ± 6 h (§4.3).
SURROUNDING_HOURS = 6.0


def _supported(value) -> bool:
    """Trägt dieser Draw-Punkt eine Aussage?

    ``NaN`` (Engine-intern, ``NaN != NaN``) und ``None`` (dieselbe Lücke nach
    dem JSON-Rundlauf, ``json_safe`` schreibt ``NaN`` als ``null``) heißen
    beide „keine Aussage“. Die Unterscheidung ist wichtig: ``0.0`` ist ein
    Ergebnis (nie unterschritten), ``None`` ist keines.
    """
    return value is not None and value == value


def _finite(values):
    return [value for value in values if _supported(value)]


def _window_neighbors(
    minima, block_idx: int, half_hours: float, block_hours: float
) -> list[int]:
    n_blocks = max((len(row) for row in minima), default=0)
    half = max(1, int(round(half_hours / block_hours)))
    return [
        j
        for j in range(max(0, block_idx - half), min(n_blocks, block_idx + half + 1))
        if j != block_idx
    ]


def action_p_better(
    minima,
    block_idx: int,
    anchor: float,
    action: str,
    theta_ct: float = THETA_CT,
):
    """Wahrscheinlichkeit der tatsächlich gewählten Aktion aus denselben Draws.

    ``wait`` und ``refuel_now`` werden jeweils mit
    :func:`decision_event.evaluate_decision_outcome` gezählt. Gerade ``now``
    wird nicht aus einer gerundeten Komplementärzahl abgeleitet: An der θ-Grenze
    und bei endlichen Draw-Anzahlen bleibt P und Settlement auf derselben
    Zählregel.
    """
    if (
        action not in ("wait", "refuel_now")
        or not minima
        or block_idx is None
        or anchor is None
    ):
        return None
    column = [row[block_idx] for row in minima if block_idx < len(row)]
    finite = _finite(column)
    if not finite:
        return None
    credits = [
        evaluate_decision_outcome(action, (anchor - value) * 100.0, theta_ct)
        for value in finite
    ]
    return round(sum(credits) / len(credits), 4)


def p_better(minima, block_idx: int, anchor: float, theta_ct: float = THETA_CT):
    """F1: ``P( min_{t∈Fenster} p(t) ≤ p_jetzt − θ )`` (§4.1).

    Die Wahrscheinlichkeit ist der Mittelwert desselben Zählanteils, den die
    Abrechnung auf dem realisierten Pfad benutzt
    (:func:`decision_event.evaluate_decision_outcome`). Ein Draw auf dem
    exakten θ-Rand erhält einen halben Treffer (O7) — auch dort teilen P und
    Abrechnung denselben Code. ``None``, wenn kein gestützter Draw im Fenster
    liegt.
    """
    return action_p_better(minima, block_idx, anchor, "wait", theta_ct)


def calibrate_platt_probability(
    raw_p: float | None,
    *,
    intercept: float,
    slope: float,
    eps: float = 1e-6,
) -> float | None:
    """Kalibriert eine rohe Entscheidungswahrscheinlichkeit per Platt/Logistic.

    Entkoppelt ``p_wait`` / ``p_refuel_now`` von unkonditionierter
    Pfad-Streuung (``level_offsets``, ``block_residuals``), ohne die
    veröffentlichten Preisbänder (``q025…q975``) oder ``THETA_CT = 1.0``
    zu verändern. ``None`` bleibt ``None``.
    """
    if raw_p is None:
        return None
    p = float(raw_p)
    if not math.isfinite(p):
        return None
    clipped = min(max(p, eps), 1.0 - eps)
    logit = math.log(clipped / (1.0 - clipped))
    z = float(intercept) + float(slope) * logit
    if z >= 0.0:
        prob = 1.0 / (1.0 + math.exp(-z))
    else:
        exp_z = math.exp(z)
        prob = exp_z / (1.0 + exp_z)
    return round(min(max(prob, 0.0), 1.0), 4)


def apply_decision_calibration(
    raw_p: float | None,
    calibration: dict | None = None,
) -> float | None:
    """Wendet eine optionale Kalibrierung auf ``raw_p`` an (Default: unverändert).

    Unterstützt aktuell ``{"method": "platt_logistic", "intercept": ..., "slope": ...}``.
    Ohne Kalibrierung oder bei unbekannter Methode wird ``raw_p`` bitgleich
    zurückgegeben.
    """
    if raw_p is None or not calibration:
        return raw_p
    method = str(calibration.get("method") or "").strip().lower()
    if method != "platt_logistic":
        return raw_p
    intercept = calibration.get("intercept")
    slope = calibration.get("slope")
    if intercept is None or slope is None:
        return raw_p
    return calibrate_platt_probability(
        raw_p, intercept=float(intercept), slope=float(slope)
    )


def expected_window_min_price(minima, block_idx: int) -> float | None:
    """Median der Fensterminima über alle gestützten Draws (M3).

    Liefert das typische Preisminimum des Fensters in €/L (3 Dezimalstellen).
    Gibt ``None`` zurück, wenn keine gestützten Draws vorliegen.
    """
    if not minima or block_idx is None:
        return None
    column = [row[block_idx] for row in minima if block_idx < len(row)]
    finite = _finite(column)
    if not finite:
        return None
    return round(statistics.median(finite), 3)


def expected_saving(
    minima,
    block_idx: int,
    anchor: float,
    liters: float = 1.0,
) -> float | None:
    """Abgeschnittene Medianersparnis der Fensterminima (historischer API-Name).

    Rechnet den Median über alle gestützten Draws von ``(anchor - m) * liters``,
    wobei ``m = min_{t in Fenster} p(t)`` das Fensterminimum des jeweiligen
    Bootstrap-Draws ist. Danach bei null abgeschnitten: kein arithmetischer
    Erwartungswert, keine Verlustbilanz und keine gesicherte Ersparnis.
    :func:`p_better` misst separat eine Schwellenwahrscheinlichkeit.

    Gibt ``None`` zurück, wenn keine gestützten Draws vorliegen oder
    Anker/Liter ungültig sind; sonst mindestens ``0.0`` (gerundet auf 2 Stellen).
    """
    if not minima or block_idx is None or anchor is None or liters <= 0:
        return None
    column = [row[block_idx] for row in minima if block_idx < len(row)]
    finite = _finite(column)
    if not finite:
        return None
    m_median = statistics.median(finite)
    saving = max(0.0, (anchor - m_median) * liters)
    return round(saving, 2)


def expected_net_saving(
    minima,
    block_idx: int,
    anchor: float,
    liters: float = 1.0,
) -> float | None:
    """Echter Erwartungswert des Nutzens über alle Bootstrap-Pfade (Phase 3).

    Rechnet das arithmetische Mittel über ``(anchor - m) * liters``,
    wobei ``m = min_{t in Fenster} p(t)`` je Pfad das Fensterminimum ist.
    Anders als :func:`expected_saving` wird **nicht** bei 0 abgeschnitten:
    ein Preisanstieg im Fenster zählt als negativer Nutzen (Verlust), ein
    kleiner Vorteil als positiver. Rundung auf 2 Stellen, ``None`` bei
    fehlenden Draws — genau wie die Median-Variante, nur ohne Kappung und
    mit Mittel statt Median.

    Beide Größen stehen nebeneinander in der Entscheidung: der Median
    beschreibt das typische Einsparpotenzial, der Erwartungswert die
    **gewichtete Gewinn-/Verlustbilanz** (docs/referenz/ENGINE.md).
    """
    if not minima or block_idx is None or anchor is None or liters <= 0:
        return None
    column = [row[block_idx] for row in minima if block_idx < len(row)]
    finite = _finite(column)
    if not finite:
        return None
    mean_saving = sum((anchor - value) * liters for value in finite) / len(finite)
    return round(mean_saving, 2)


def window_p_details(
    minima,
    block_idx: int,
    half_hours: float = SURROUNDING_HOURS,
    block_hours: float = 2.0,
):
    """F3-Rohwert, Konkurrenzzahl und basisratenbereinigter Fensterwert.

    Die rohe Wahrscheinlichkeit ist am Horizont-Rand höher, weil dort weniger
    Konkurrenzfenster liegen. Für die Anzeige wird sie deshalb gegen ihre
    Zufallsbasisrate ``1 / (k + 1)`` normiert: ``min(1, p_raw * (k + 1))``.
    Bei identischer Lage bekommen Rand und Mitte damit dieselbe Bewertung
    (O12). Preisgleichstand mit dem günstigsten Nachbarn zählt als halber
    Treffer (O7).
    """
    if not minima or block_idx is None:
        return None
    neighbors = _window_neighbors(minima, block_idx, half_hours, block_hours)
    if not neighbors:
        return None
    credits = []
    for row in minima:
        own = row[block_idx] if block_idx < len(row) else None
        if not _supported(own):
            continue
        environment = [row[j] for j in neighbors if j < len(row) and _supported(row[j])]
        if not environment:
            continue
        # Kleinerer Preis gewinnt. ``threshold_credit`` gibt bei Gleichstand
        # bewusst 0,5 zurück; negieren macht „own < min(environment)“ positiv.
        credits.append(threshold_credit(min(environment) - own))
    if not credits:
        return None
    raw = round(sum(credits) / len(credits), 4)
    competitors = len(neighbors)
    normalized = round(min(1.0, raw * (competitors + 1)), 4)
    return {
        "raw": raw,
        "normalized": normalized,
        "competitors": competitors,
        "baseline": round(1.0 / (competitors + 1), 4),
    }


def p_lohnt(
    ref_nowcast,
    alt_nowcast,
    liters: float,
    detour_km_total: float,
    consumption: float,
    speed: float,
    z_used: float,
    ref_price: float | None = None,
    alt_price: float | None = None,
):
    """F2: ``P(€_netto > 0)`` aus den Nowcast-Draws zweier Stationen (§4.2).

    Konditionierung (M5, Befund 19.09.2026, erweitert B1-Fix): Ist ein
    Live-Preis frisch (< Poll-Periode, via ``*_price``), wird er als
    Konstante in die Paarung eingesetzt — nur die potenziell stale Seite
    trägt dann Draws. Sind beide Seiten frisch, ist die Entscheidung
    deterministisch. Skalare ``*_nowcast``-Werte werden ebenfalls als feste
    Preise interpretiert (Alt-Format, JSON-Rundlauf).

    ``net_economics`` ist dieselbe Formel, die `/route/evaluate`, die
    Alternativen und die spätere Wallet-Abrechnung nutzen (O9). Ein exakt
    ausgeglichener Draw zählt als halber Treffer (O7).
    """
    if speed <= 0 or liters <= 0:
        return None

    # M5: Skalare Eingaben oder explizite Konditionierung als Konstante.
    if (
        ref_price is None
        and isinstance(ref_nowcast, (int, float))
        and _supported(ref_nowcast)
    ):
        ref_price = float(ref_nowcast)
    if (
        alt_price is None
        and isinstance(alt_nowcast, (int, float))
        and _supported(alt_nowcast)
    ):
        alt_price = float(alt_nowcast)

    # Beide Seiten frisch → deterministisch.
    if ref_price is not None and alt_price is not None:
        if not _supported(ref_price) or not _supported(alt_price):
            return None
        net = net_economics(
            ref_price, alt_price, liters, detour_km_total, consumption, speed, z_used
        )["net_eur"]
        return round(threshold_credit(net), 4)

    if ref_price is not None:
        if not _supported(ref_price):
            return None
        if not alt_nowcast:
            return None
        finite_alts = [alt for alt in alt_nowcast if _supported(alt)]
        if not finite_alts:
            return None
        credits = [
            threshold_credit(
                net_economics(
                    ref_price, alt, liters, detour_km_total, consumption, speed, z_used
                )["net_eur"]
            )
            for alt in finite_alts
        ]
        return round(sum(credits) / len(credits), 4)

    if alt_price is not None:
        if not _supported(alt_price):
            return None
        if not ref_nowcast:
            return None
        finite_refs = [ref for ref in ref_nowcast if _supported(ref)]
        if not finite_refs:
            return None
        credits = [
            threshold_credit(
                net_economics(
                    ref, alt_price, liters, detour_km_total, consumption, speed, z_used
                )["net_eur"]
            )
            for ref in finite_refs
        ]
        return round(sum(credits) / len(credits), 4)

    if not ref_nowcast or not alt_nowcast:
        return None
    pairs = [
        (ref, alt)
        for ref, alt in zip(ref_nowcast, alt_nowcast)
        if _supported(ref) and _supported(alt)
    ]
    if not pairs:
        return None
    credits = [
        threshold_credit(
            net_economics(
                ref, alt, liters, detour_km_total, consumption, speed, z_used
            )["net_eur"]
        )
        for ref, alt in pairs
    ]
    return round(sum(credits) / len(credits), 4)
