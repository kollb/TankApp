"""Isotonic- und Split-Conformal-Kalibrierung für die Früh-Stufe (A21-B5.4).

Die volle PIT-Kalibrierung (``engine/calibration.py``) braucht 500
PIT-Punkte und eine zeitlich getrennte Abnahme — sie ist damit erst nach
Monaten Live-Betrieb erreichbar. Der historische Replay liefert dieselbe
Evidenz in einem Lauf; die **vorläufige** Stufe (``n ≥ 30``) braucht dafür
ein kleineres, aber nicht weicheres Verfahren:

* **Isotonic (PAVA)** über ``(p, y)``-Paare: monoton nicht fallende
  Zuordnung der ausgespielten Wahrscheinlichkeit auf die beobachtete
  Trefferquote. Verletzt Monotonie nicht durch Glättung, sondern durch
  Pooling benachbarter Blöcke (klassische Pool-Adjacent-Violators).
* **Split-Conformal** über die Nichtkonformität ``s = 1 − p(y)``: Aus den
  Kalibrierungszeilen wird das ``⌈(n+1)·(1−α)⌉``-Quantil ``q`` bestimmt.
  Die Vorhersagemenge ``{y : 1 − p(y) ≤ q}`` deckt auf dem Holdout
  mindestens ``1 − α`` der Ergebnisse ab — das ist die gemessene PICP.
  ``threshold = 1 − q`` ist die kleinste Wahrscheinlichkeit, ab der eine
  Seite der Entscheidung als **sicher** gilt; sie ersetzt keine
  Schwellenlogik, sondern beschreibt nur, wie weit die Zuordnung weiten
  musste.

Beide Verfahren sind bewusst **ohne** Zufall und ohne Zusatzpaket (numpy
genügt): Ein Kalibrierungsartefakt muss reproduzierbar sein, sonst ist es
kein Nachweis.

Grenze (dokumentiert in ``docs/planung/LUECKEN.md``): Diese Kurve kalibriert
die **Ereigniswahrscheinlichkeit** der Entscheidung, nicht die
Quantilsverteilung der Pfade. Die PIT-Kurve der vollen Stufe bleibt der
strengere Nachweis und ersetzt sie ab ``n ≥ 100``.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

import numpy as np

# Zielabdeckung der vorläufigen Stufe. 90 % ist die Untergrenze aus dem
# Implementierungs-Brief; höher wäre bei n = 30–99 nicht belastbar.
CONFORMAL_TARGET_COVERAGE = 0.90
# Schranken für die **ausgespielte** Wahrscheinlichkeit der frühen Stufe.
# Zu sicher ist der teure Fehler: Die App riete zu selbstbewusst. Zu vorsichtig
# kostet nur Empfehlungen, deshalb wirken beide Schranken einseitig.
EARLY_MAX_OVERCONFIDENCE_Z = 0.5
EARLY_MAX_OVERSTATEMENT = 0.05


def overconfidence_z(p: Any, y: Any) -> float | None:
    """Spiegelhalter-z, Vorzeichen so gedreht: positiv heißt zu sicher.

    Vergleicht den Brier-Score mit dem, der bei stimmenden
    Wahrscheinlichkeiten zu erwarten wäre. Unter dieser Annahme ist der Wert
    ungefähr standardnormal. ``None``, wenn er nicht definiert ist (keine
    Zeilen oder alle Wahrscheinlichkeiten 0, 0,5 oder 1).
    """
    probs = np.asarray(p, dtype=float)
    outcomes = np.asarray(y, dtype=float)
    weight = 1.0 - 2.0 * probs
    variance = float(np.sum(weight**2 * probs * (1.0 - probs)))
    if not len(probs) or variance <= 1e-12:
        return None
    return float(np.sum((outcomes - probs) * weight) / math.sqrt(variance))


def _finite_pairs(p: Any, y: Any) -> tuple[np.ndarray, np.ndarray]:
    """Paare ``(p, y)`` auf gültige Werte schneiden (kein Raten)."""
    probs = np.asarray(p, dtype=float).reshape(-1)
    outcomes = np.asarray(y, dtype=float).reshape(-1)
    if len(probs) != len(outcomes):
        raise ValueError("p und y müssen gleich lang sein")
    usable = (
        np.isfinite(probs) & np.isfinite(outcomes) & (probs >= 0.0) & (probs <= 1.0)
    )
    return probs[usable], outcomes[usable]


def isotonic_map(p: Any, y: Any) -> dict[str, Any]:
    """PAVA-Kurve über ``(p, y)``; Rückgabe als monoton steigende Knoten.

    Knoten sind ``x`` (Mittel der gepoolten p-Werte) und ``y`` (Mittel der
    gepoolten Ergebnisse) plus ``n`` (Blockgröße). Außerhalb des beobachteten
    Bereichs gilt der Randknoten — dieselbe Konvention wie
    ``engine.calibration.calibrated_pit`` und damit konsistent zur PIT-Kurve.
    """
    probs, outcomes = _finite_pairs(p, y)
    if len(probs) == 0:
        return {"x": [], "y": [], "n": [], "n_points": 0}
    # Startblöcke: jede **verschiedene** Wahrscheinlichkeit ein Block. Einzeln
    # sortierte Gleichstände machten die Kurve von der Zeilenreihenfolge
    # abhängig (0 vor 1 ergab zwei Knoten am selben x, 1 vor 0 einen).
    levels, index = np.unique(probs, return_inverse=True)
    sums = np.bincount(index, weights=outcomes)
    sizes = np.bincount(index)
    block_x: list[float] = []
    block_sum: list[float] = []
    block_n: list[float] = []
    for prob, total, size in zip(levels, sums, sizes):
        block_x.append(float(prob))
        block_sum.append(float(total))
        block_n.append(float(size))
        # Pooling bis die Monotonie wieder gilt.
        while len(block_sum) > 1 and (
            block_sum[-2] / block_n[-2] >= block_sum[-1] / block_n[-1]
        ):
            sum_last = block_sum.pop()
            n_last = block_n.pop()
            x_last = block_x.pop()
            block_sum[-1] += sum_last
            block_n[-1] += n_last
            # Gewichtetes Mittel der x-Werte des gepoolten Blocks.
            block_x[-1] = (
                block_x[-1] * (block_n[-1] - n_last) + x_last * n_last
            ) / block_n[-1]
    return {
        "x": [round(value, 6) for value in block_x],
        "y": [round(value / size, 6) for value, size in zip(block_sum, block_n)],
        "n": [int(size) for size in block_n],
        "n_points": int(len(probs)),
    }


def apply_isotonic(curve: dict[str, Any], values: Any) -> np.ndarray:
    """Isotonic-Kurve auf Wahrscheinlichkeiten anwenden (linear interpoliert).

    Ein Knoten ist der **Schwerpunkt** eines gepoolten Blocks. Bis 0.91.x galt
    zwischen zwei Knoten der Wert des oberen: Jede Wahrscheinlichkeit knapp
    über dem Schwerpunkt bekam dadurch die Trefferquote des nächsten Blocks,
    schon ein Rundungsrest an der sechsten Stelle genügte. Die Prüfmenge sah
    eine nach oben verschobene Kurve, und die vorläufige Stufe wurde trotz
    guter Evidenz abgelehnt. Außerhalb der Knoten gilt der Randwert.
    """
    probs = np.asarray(values, dtype=float).reshape(-1)
    xs = np.asarray(curve.get("x") or [], dtype=float)
    ys = np.asarray(curve.get("y") or [], dtype=float)
    if len(xs) == 0:
        return probs
    return np.interp(probs, xs, ys)


def nonconformity(p: Any, y: Any) -> np.ndarray:
    """Nichtkonformität ``s = 1 − p(y)`` je Zeile (0 = sicher richtig)."""
    probs, outcomes = _finite_pairs(p, y)
    return np.where(outcomes >= 0.5, 1.0 - probs, probs)


def conformal_quantile(
    scores: Iterable[float], level: float = CONFORMAL_TARGET_COVERAGE
):
    """Split-Conformal-Quantil ``⌈(n+1)·level⌉/n`` (endliche Stichprobe).

    Leere Eingabe → ``None``: ohne Kalibrierungszeilen gibt es keine
    Abdeckungsgarantie, und ein erfundener Wert wäre keine.
    """
    values = sorted(float(value) for value in scores)
    n = len(values)
    if n == 0:
        return None
    rank = min(n, max(1, math.ceil((n + 1) * float(level))))
    return values[rank - 1]


def prediction_sets(p: np.ndarray, q: float) -> list[list[int]]:
    """Vorhersagemengen ``{y : 1 − p(y) ≤ q}`` je Zeile."""
    out: list[list[int]] = []
    for prob in np.asarray(p, dtype=float).reshape(-1):
        labels = []
        if prob <= q:  # y = 0
            labels.append(0)
        if 1.0 - prob <= q:  # y = 1
            labels.append(1)
        out.append(labels)
    return out


def coverage(p: Any, y: Any, q: float | None) -> float | None:
    """Gemessene PICP: Anteil der Ergebnisse in der Vorhersagemenge.

    Ein Gleichstand (0,5) zählt wie in :func:`nonconformity` als eingetreten.
    ``round(0.5)`` ergab hier 0: Gelernt wurde eine Regel, geprüft eine andere,
    und bei Preisen in Cent-Schritten ist genau θ kein seltener Fall.
    """
    if q is None:
        return None
    probs, outcomes = _finite_pairs(p, y)
    if len(probs) == 0:
        return None
    sets = prediction_sets(probs, float(q))
    hits = sum(
        1 for labels, outcome in zip(sets, outcomes) if int(outcome >= 0.5) in labels
    )
    return round(hits / len(probs), 4)


def brier(p: Any, y: Any) -> float | None:
    """Brier-Score der (ggf. isotonisch abgebildeten) Wahrscheinlichkeiten."""
    probs, outcomes = _finite_pairs(p, y)
    if len(probs) == 0:
        return None
    return round(float(np.mean((probs - outcomes) ** 2)), 4)


def assess_early(
    p: Any,
    y: Any,
    origins: Any,
    *,
    target_coverage: float = CONFORMAL_TARGET_COVERAGE,
    early_min_n: int = 30,
) -> dict[str, Any]:
    """Früh-Kalibrierung zeitgetrennt abnehmen (früher lernen, später prüfen).

    **Dreifach zeitlich getrennt** (Phase 2, Split-/Cross-Conformal-Sauberkeit):

    1. Die früheren zwei Drittel der **Tage** (``origins``) sind die Lernmenge,
       das letzte Drittel die Prüfmenge.
    2. Innerhalb der Lernmenge wird noch einmal geteilt: Die Isotonic-Kurve
       (PAVA) wird auf dem **früheren** Teil angepasst, das
       Conformal-Quantil auf dem **späteren** Teil — dessen
       Nichtkonformitätswerte stammen aus der *out-of-sample* angewandten
       Kurve. Vorher wurde das Quantil auf denselben Zeilen gerechnet, auf
       denen die Kurve saß: Das ist In-Sample und damit zu optimistisch
       (die Abdeckung der Prüfmenge wurde dadurch überschätzt).
    3. Die Prüfmenge misst nur noch: PICP gegen Zielabdeckung und Brier
       isotonisch gegen roh.

    Ohne zeitliche Trennung bleibt das Artefakt abgelehnt
    (``missing_temporal_split``) — eine In-Sample-Abdeckung ist kein Nachweis.
    Reicht eine der drei Mengen nicht, lautet der Status
    ``insufficient_evidence``; es wird nie auf die In-Sample-Variante
    zurückgefallen.
    """
    raw_probs = np.asarray(p, dtype=float).reshape(-1)
    raw_outcomes = np.asarray(y, dtype=float).reshape(-1)
    raw_origins = np.asarray(origins, dtype=object).reshape(-1)
    if not (len(raw_probs) == len(raw_outcomes) == len(raw_origins)):
        # Ein Artefakt aus ungleichen Reihen wäre nicht reproduzierbar.
        return {"status": "invalid_origins", "n": int(len(raw_probs))}
    usable = (
        np.isfinite(raw_probs)
        & np.isfinite(raw_outcomes)
        & (raw_probs >= 0.0)
        & (raw_probs <= 1.0)
        # ``dtype`` nötig: Eine leere Liste wäre sonst float und ``&`` bricht ab.
        & np.asarray(
            [str(value) not in ("", "None") for value in raw_origins], dtype=bool
        )
    )
    probs = raw_probs[usable]
    outcomes = raw_outcomes[usable]
    origins_used = raw_origins[usable]
    n_total = int(len(probs))
    if n_total == 0:
        return {"status": "insufficient_evidence", "n": 0}
    order = np.argsort(np.asarray([str(v) for v in origins_used]), kind="stable")
    probs = probs[order]
    outcomes = outcomes[order]
    days = [str(value) for value in origins_used[order]]
    unique_days = list(dict.fromkeys(days))
    split = max(1, int(len(unique_days) * 2 / 3))
    if split >= len(unique_days):
        return {
            "status": "missing_temporal_split",
            "n": n_total,
            "n_days": len(unique_days),
        }
    train_days_list = unique_days[:split]
    train_days = set(train_days_list)
    train_mask = np.asarray([day in train_days for day in days])
    train_p, train_y = probs[train_mask], outcomes[train_mask]
    train_day_values = [day for day in days if day in train_days]
    test_p, test_y = probs[~train_mask], outcomes[~train_mask]
    # Innenliegende Trennung: Isotonic-Kurve und Conformal-Quantil dürfen
    # **nicht** auf denselben Zeilen sitzen (sonst In-Sample-Overfit der
    # Schwelle). Die Lernmenge wird daher zeitlich halbiert — die frühere
    # Hälfte fittet die Kurve, die spätere liefert die Nichtkonformität.
    inner = max(1, int(len(train_days_list) * 0.5))
    isotonic_days = set(train_days_list[:inner])
    isotonic_mask = np.asarray([day in isotonic_days for day in train_day_values])
    iso_p, iso_y = train_p[isotonic_mask], train_y[isotonic_mask]
    conf_p, conf_y = train_p[~isotonic_mask], train_y[~isotonic_mask]
    # Die Stichprobengrenze gilt der **Gesamt**evidenz (n ≥ 30). Für die
    # zeitliche Abnahme muss jede der drei Mengen für sich tragen: die
    # Isotonic-Menge für eine Kurve, die Conformal-Menge für ein Quantil
    # (mindestens fünf Zeilen), die Prüfmenge für eine Abdeckung. Weniger
    # wäre eine Kurve ohne Prüfmenge — die bleibt ausdrücklich abgelehnt.
    train_min = max(10, int(math.ceil(early_min_n * 2 / 3)))
    if (
        len(train_p) < train_min
        or len(test_p) < 5
        or len(iso_p) < 10
        or len(conf_p) < 5
    ):
        return {
            "status": "insufficient_evidence",
            "n": n_total,
            "n_train": int(len(train_p)),
            "n_test": int(len(test_p)),
            "n_isotonic": int(len(iso_p)),
            "n_conformal": int(len(conf_p)),
        }
    curve = isotonic_map(iso_p, iso_y)
    # Das Quantil kommt aus der **out-of-sample** angewandten Kurve auf der
    # späteren Lernhälfte — nicht aus den Zeilen der Kurve selbst.
    conf_cal = apply_isotonic(curve, conf_p)
    q = conformal_quantile(nonconformity(conf_cal, conf_y), target_coverage)
    test_cal = apply_isotonic(curve, test_p)
    picp = coverage(test_cal, test_y, q)
    brier_raw = brier(test_p, test_y)
    brier_iso = brier(test_cal, test_y)
    curve_ok = bool(
        picp is not None
        and picp >= float(target_coverage)
        and brier_iso is not None
        and brier_raw is not None
        and brier_iso <= brier_raw
    )
    # Eigenprüfung der **ausgespielten** Wahrscheinlichkeit (0.92.0). Die Kurve
    # wird nie auf sie angewendet; verlangt wurde trotzdem nur, dass die Kurve
    # den Brier verbessert. Bei einer bereits passenden Wahrscheinlichkeit gibt
    # es nichts zu verbessern, die Kurve lernt dann Rauschen: In der Simulation
    # wurden rund 80 % der gut kalibrierten Reihen abgelehnt, die rekalibrierte
    # Kohorte (``pit_24h``) also am ehesten. Alternativ genügt deshalb, dass die
    # ausgespielte Zahl selbst auf derselben Prüfmenge die Abdeckung erreicht
    # und die Trefferquote der Lernmenge als Vorhersage schlägt.
    q_published = conformal_quantile(nonconformity(conf_p, conf_y), target_coverage)
    picp_published = coverage(test_p, test_y, q_published)
    brier_base = brier(np.full(len(test_y), float(np.mean(train_y))), test_y)
    published_ok = bool(
        picp_published is not None
        and picp_published >= float(target_coverage)
        and brier_raw is not None
        and brier_base is not None
        and brier_raw < brier_base
    )
    # Beide Wege geben dieselbe, unveränderte Wahrscheinlichkeit frei, und
    # keiner von beiden prüfte sie selbst auf Selbstüberschätzung. In der
    # Simulation passierten so bis zu 51 % der zu sicheren Reihen; mit den
    # Schranken sind es ab 60 Belegen höchstens so viele wie vor 0.92.0.
    z = overconfidence_z(probs, outcomes)
    overstatement = float(np.mean(probs - outcomes))
    honest = bool(
        z is not None
        and z <= EARLY_MAX_OVERCONFIDENCE_Z
        and overstatement <= EARLY_MAX_OVERSTATEMENT
    )
    curve_ok = curve_ok and honest
    published_ok = published_ok and honest
    if not curve_ok and published_ok:
        q, picp = q_published, picp_published
    return {
        "status": "accepted_early"
        if curve_ok or published_ok
        else "rejected_validation",
        "accepted_by": "isotonic"
        if curve_ok
        else "published_probability"
        if published_ok
        else None,
        "n": n_total,
        "n_train": int(len(train_p)),
        "n_test": int(len(test_p)),
        "n_isotonic": int(len(iso_p)),
        "n_conformal": int(len(conf_p)),
        "n_days_train": int(len(train_days)),
        "n_days_test": int(len(unique_days) - len(train_days)),
        "n_days_isotonic": int(len(isotonic_days)),
        "n_days_conformal": int(len(train_days) - len(isotonic_days)),
        "split": {
            "method": "nested_temporal_isotonic_then_conformal",
            "by": "days",
            "outer": "earlier_two_thirds_train_later_one_third_holdout",
            "inner": "earlier_half_isotonic_later_half_conformal",
        },
        "conformal_source": "out_of_sample_temporal",
        "isotonic": curve,
        "conformal_q": q,
        "conformal_threshold": (round(1.0 - q, 6) if q is not None else None),
        "picp": picp,
        "picp_target": float(target_coverage),
        "brier_raw": brier_raw,
        "brier_isotonic": brier_iso,
        "brier_base": brier_base,
        "picp_published": picp_published,
        "overconfidence_z": round(z, 3) if z is not None else None,
        "overstatement": round(overstatement, 4),
        "overconfidence_ok": honest,
    }
