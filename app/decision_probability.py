"""Entkoppelte Entscheidungswahrscheinlichkeit (`p_wait` / `p_refuel_now`).

Befund (NAS-Diagnose, Kohorte ``e10 · raw · decision-v2-sliding-60m``,
n = 300): Die Ereignis-Wahrscheinlichkeit wurde aus den Fensterminima der
**vollen** Bootstrap-Pfade gezählt. Zentrierte Null-Median-Störungen
(``level_offsets`` bis ±9 ct/L, ``block_residuals`` bis ±9–14 ct/L) sind für
den Punktpfad neutral, drücken aber das Minimum über den Horizont
systematisch nach unten (Jensen: ``E[min(X + ε)] < min(E[X])``). ``wait``
wirkt dadurch künstlich attraktiv und ``p_correct(refuel_now)`` wurde um
rund 24 Prozentpunkte gedrückt (`refuel_now`-Bias +23,7 pp bei n = 244).

Dieses Modul trennt die beiden Aufgaben sauber:

* **Preisbänder** (``q025…q975``) bleiben unverändert aus dem Vollpfad —
  inklusive ``level_offsets`` und ``block_residuals``. Alle PICP-/Band-
  Verträge sehen dieselben Pfade wie bisher.
* **Entscheidungswahrscheinlichkeit** kommt aus einem eigenen
  Entscheidungspfad (``engine.models.predict_decision_paths``:
  Punktpfad + Drift, **ohne** ``level_offsets``/``block_residuals``) und
  wird optional mit einer direkten, zeitlich sauber getrennt gefitteten
  Platt-Kalibrierung (``platt_logistic``) auf **einem** Feature abgebildet
  (``logit(p)``).

Modi (``decision_probability_mode``):

* ``raw``           — historisches Verhalten: P aus den Vollpfad-Minima.
                      Altbestände ohne dieses Feld im Forecast gelten als
                      ``raw`` (keine Rückdeutung historischer Snapshots).
* ``decoupled``     — P aus den Fensterminima des Entscheidungspfads,
                      temperatur-gedämpft (:data:`DECOUPLED_TEMPERATURE`):
                      Der varianz-reduzierte Pfad zählt nahe 0/1, die
                      Temperatur halbiert die Log-Odds als Prior, bis die
                      Platt-Kalibrierung aus echten Daten lernt.
* ``platt_logistic``— Platt-Abbildung auf ``logit(p_decoupled)``,
                      gefittet **ausschließlich** auf früheren Tagen
                      (expanding prior days). Steht kein belastbarer Fit
                      zur Verfügung, fällt der Modus ehrlich auf
                      ``decoupled`` zurück — nie still auf ``raw`` und nie
                      auf eine nicht belegte Kurve.

**Fit-Domäne = Serving-Domäne (Parität, 0.96.0).** Es gibt genau **eine**
Fit- und eine Predict-Funktion: :func:`assess_platt_fit` und
:func:`apply_platt`. Das Labor-OOF der Kohorten-Diagnose
(``app.cohort_diagnose._platt_predictions``) ruft dieselben Funktionen mit
denselben Schwellen auf, die Live-Kalibrierung (``app.refresh``) ebenfalls.
Das Modell ist bewusst das einfache **Zwei-Parameter-Platt**
(``intercept`` + ``logit_p``, L2 nur auf der Steigung): Ein reicheres Modell
(Ersparnis-, Tageszeit-Terme) wäre im OOF nicht mehr dasselbe Objekt wie im
Serving-Pfad, und was das Labor misst, wäre nicht mehr das, was live läuft.
Historische Artefakte der 6-Feature-Domäne (``schema_version`` 1) werden
nicht umgedeutet: :func:`validate_decision_calibration` lehnt sie ab, die
Publikation fällt ehrlich auf ``decoupled`` zurück.

Jede Resolve-Entscheidung hält ``p_raw`` (Vollpfad), ``p_decoupled_raw``
und ``p_calibrated`` getrennt nachvollziehbar, damit kein historischer
``raw``-Snapshot nachträglich umgedeutet wird.

Nur Standardbibliothek — dieses Modul wird vom Live-API-Pfad geladen
(``app/decide.py``) und darf weder numpy/pandas noch den Feedback-Store
ziehen (Henne-Ei-Entkopplung in ``app/feedback.py`` bleibt unberührt:
Fit-Zeilen kommen als reine Dicts herein, geschrieben wird hier nichts).
"""

from __future__ import annotations

import math
from typing import Any, Iterable

MODE_RAW = "raw"
MODE_DECOUPLED = "decoupled"
MODE_PLATT = "platt_logistic"
DECISION_PROBABILITY_MODES = (MODE_RAW, MODE_DECOUPLED, MODE_PLATT)
#: Default des Produktpfads: entkoppelt, mit Platt-Kalibrierung sobald
#: genügend entkoppelte Evidenz aus früheren Tagen vorliegt. Ohne Fit
#: greift der dokumentierte Rückfall auf ``decoupled``.
DEFAULT_DECISION_PROBABILITY_MODE = MODE_PLATT

#: Komponenten, die aus dem Entscheidungspfad herausfallen (Bänder behalten
#: sie). Reihenfolge = Ablation-Feldreihenfolge in ``engine.models.Ablation``.
DECISION_EXCLUDED_COMPONENTS = ("level_offsets", "block_residuals")

#: Mindestanforderungen an einen Live-Platt-Fit. Ein Fit auf zwei Tagen (wie
#: ihn die Diagnose-OOF als *Experiment* zulässig findet) trägt keine
#: Live-Prognose: erst ab zehn gestuften Vortagen, zwanzig Zeilen und beiden
#: Ausgangsklassen wird kalibriert, sonst bleibt es bei ``decoupled``. Dieselbe
#: Funktion (:func:`assess_platt_fit`) dient dem Labor-OOF mit eigenen,
#: explizit übergebenen Schwellen — die Fit-Algorithmik ist identisch.
MIN_TRAIN_DAYS = 10
MIN_TRAIN_ROWS = 20
MIN_CLASS_ROWS = 3

#: Schwellen der OOF-Prüfung im Labor: dort ist jeder einzelne Tag ein
#: Prüfblock, der Samen sind die Vortage. Zwei Tage und zwei Zeilen sind das
#: dokumentierte Minimum (mehr Tage erhöhen die Abdeckung, nicht die Wahrheit).
OOF_MIN_TRAIN_DAYS = 2
OOF_MIN_TRAIN_ROWS = 2
OOF_MIN_CLASS_ROWS = 1

#: Temperatur-Skalierung der entkoppelten P, solange kein Platt-Fit vorliegt
#: (Befund 30.12.2026, n = 294): Der Entscheidungspfad ohne
#: ``level_offsets``/``block_residuals`` trägt deutlich weniger Varianz als
#: der Vollpfad — die empirische Draw-Häufigkeit konzentriert sich deshalb
#: nahe 0/1 (mean_p 0.95–0.98 bei echter Trefferquote ~88 %, live 82 %).
#: Die Temperatur halbiert die Log-Odds als Prior, bis die Platt-
#: Kalibrierung aus echten Daten lernt (beobachtete Log-Odds-Verhältnisse
#: 1.84–2.01 über Top-Bin, Live-Zeilen und ``wait``). ``p_decoupled_raw``
#: bleibt die ehrliche Pfad-Zählung und die Fit-/Serving-Domäne des Platt;
#: nur die effektive P wird gedämpft. Sobald ein valides Platt-Artefakt
#: vorliegt, kalibriert es auf der rohen Domäne und die Temperatur greift
#: nicht mehr.
DECOUPLED_TEMPERATURE = 2.0

#: Eingangs-Clipping der Temperatur-Skalierung: Eine einstimmige Zählung
#: (p = 1,0 oder 0,0 — beim varianz-armen Entscheidungspfad der Regelfall)
#: trüge mit dem 1e-6-Clip aus ``_logit`` sonst logit/2 ≈ 6,9 und
#: publizierte 0,999 — blinde Confidence trotz Prior. Der Clip deckelt die
#: unkalibrierte Aussage auf die im Befund beobachtete Größenordnung
#: (Top-Bin-Quote 0,8812; gedämpfter Cap 0,9087). Die Platt-Fit-Domäne
#: (``_features``/``_logit``) bleibt davon unberührt.
DECOUPLED_TEMPERATURE_CLIP = 0.01

#: Schema des veröffentlichten Kalibrier-Artefakts. **2** = Zwei-Parameter-
#: Platt (``intercept`` + ``logit_p``) — dieselbe Domäne wie das Labor-OOF.
#: Ein Artefakt mit einer anderen Version wird nie angewendet: Die
#: Koeffizienten einer anderen Feature-Domäne ergäben eine andere Kurve als
#: die gemessene, und ein stiller Modellwechsel wäre schlimmer als der
#: ehrliche Rückfall auf ``decoupled``.
CALIBRATION_SCHEMA_VERSION = 2

#: Feature-Domäne des Fits — ``[1, logit(p)]``. Bewusst die kleinste
#: Abbildung, die Kalibrierung kann; jede zusätzliche Größe müsste im OOF
#: identisch verfügbar sein (Parität von Fit- und Serving-Domäne).
_COEFFICIENT_KEYS = ("intercept", "logit_p")
#: L2-Gewicht je Koeffizient (Intercept unpenalisiert, Steigung gedämpft —
#: dieselbe Penalty wie das Labor-OOF).
_PENALTY = (0.0, 1.0)


def normalize_mode(value: Any) -> str:
    """Modus normieren; Unbekanntes/Fehlendes fällt ehrlich auf ``raw``."""
    text = str(value or "").strip().lower()
    return text if text in DECISION_PROBABILITY_MODES else MODE_RAW


def mode_from_contract(model_contract: Any) -> str:
    """Effektiver Modus aus einer Modellvertrags-ID lesen.

    Altbestände ohne ``+decision_probability=…`` sind ``raw`` — dieselbe
    Rückfallregel wie bei ``level_offsets`` in
    :func:`app.gate_context.model_contract_id`.
    """
    text = str(model_contract or "")
    marker = "+decision_probability="
    position = text.rfind(marker)
    if position < 0:
        return MODE_RAW
    suffix = text[position + len(marker) :].split("+")[0]
    return normalize_mode(suffix)


def forecast_decision_mode(forecast: Any) -> str:
    """Publizierter Entscheidungs-Modus eines Forecast-Rows.

    Gelesen wird das Feld ``decision_probability_mode`` der Veröffentlichung
    (``app/refresh.py``). Altbestände ohne dieses Feld sind ``raw`` —
    dieselbe Rückfallregel wie in :func:`mode_from_contract`.
    """
    if not isinstance(forecast, dict):
        return MODE_RAW
    return normalize_mode(forecast.get("decision_probability_mode"))


def decision_artifact_for(
    forecast: Any, fuel: Any, *, decision_day: Any = None
) -> tuple[dict[str, Any] | None, str]:
    """``(platt_artifact | None, mode)`` für einen Forecast-Row lesen.

    Der Modus kommt aus der Veröffentlichung; das Platt-Artefakt muss zur
    gleichen Kohorte (Kraftstoff, Basis-Modellvertrag, PIT-Modus,
    Entscheidungsvertrag, Regime) gehören wie der Row und **strikt vor dem
    Entscheidungstag** trainiert haben (``decision_day``, lokaler
    Kalendertag des Emit-Zeitpunkts). Gerade im Replay — dessen Fold-Ursprung
    historisch liegt — verhindert das, dass eine später gefittete Kurve
    still in die Vergangenheit zurückwirkt (Datenleck). Alles andere ergibt
    ``(None, mode)`` — die Prognose läuft dann ehrlich im Modus ``decoupled``
    weiter, statt eine fremde oder zukünftige Kurve anzuwenden.
    """
    from .gate_context import (
        decision_contract_id,
        forecast_calibration_mode,
        model_contract_id,
    )

    if not isinstance(forecast, dict):
        return None, MODE_RAW
    mode = forecast_decision_mode(forecast)
    if mode != MODE_PLATT:
        return None, mode
    # Ohne Entscheidungsdatum ist die strikte Zeit-Trennung nicht belegbar
    # (Replay ohne Emit-Tag, Alt-Pfad) — dann gibt es keine Kalibrierung.
    day = str(decision_day or "")[:10]
    if not day:
        return None, MODE_DECOUPLED
    identity = calibration_identity(
        fuel=fuel,
        base_model_contract=model_contract_id(forecast),
        calibration_mode=forecast_calibration_mode(forecast),
        decision_contract=decision_contract_id(forecast),
        regime_ref=forecast.get("decision_regime_ref"),
    )
    artifact = forecast.get("decision_calibration")
    if not validate_decision_calibration(artifact, identity=identity, before_day=day):
        return None, MODE_DECOUPLED
    return artifact, MODE_PLATT


def strip_decision_suffix(model_contract: Any) -> str:
    """Modellvertrags-ID ohne den Entscheidungs-Modus (Basis-Identität)."""
    text = str(model_contract or "")
    marker = "+decision_probability="
    position = text.rfind(marker)
    if position < 0:
        return text
    return text[:position]


def calibration_identity(
    *,
    fuel: Any,
    base_model_contract: Any,
    calibration_mode: Any,
    decision_contract: Any,
    regime_ref: Any,
) -> str:
    """Kohorten-Identität eines Platt-Artefakts (ohne Entscheidungs-Modus).

    Das Artefakt gehört zu genau einer Basis-Kohorte: Kraftstoff,
    Basis-Modellvertrag, PIT-Kalibrierungsmodus des Pfads, Entscheidungs-
    vertrag und Regime-Bezug. Ein Fit aus einer anderen Kohorte (z. B. aus
    dem historischen ``raw``-Ledger, dessen ``p`` anders definiert ist)
    darf deshalb nie still übernommen werden.
    """
    regime = str(regime_ref).strip() if regime_ref is not None else "none"
    return "|".join(
        (
            str(fuel or "unknown").strip().lower(),
            strip_decision_suffix(base_model_contract),
            str(calibration_mode or "unknown").strip().lower(),
            str(decision_contract or "unknown").strip(),
            regime or "none",
        )
    )


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _probability(value: Any) -> float | None:
    number = _number(value)
    if number is None or not 0.0 <= number <= 1.0:
        return None
    return number


def _day_key(row: dict[str, Any]) -> str | None:
    """Kalendertag einer Zeile als ``YYYY-MM-DD``-Präfix oder ``None``."""
    raw = row.get("day") or row.get("emitted_at") or ""
    text = str(raw).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return None


def _logit(probability: float) -> float:
    clipped = min(1.0 - 1e-6, max(1e-6, probability))
    return math.log(clipped / (1.0 - clipped))


def _sigmoid(value: float) -> float:
    if value >= 35:
        return 1.0
    if value <= -35:
        return 0.0
    return 1.0 / (1.0 + math.exp(-value))


def _temperature_scale(probability: float) -> float:
    """Entkoppelte P durch :data:`DECOUPLED_TEMPERATURE` dämpfen (Log-Odds / T).

    Platt-Prior ohne Daten: halbiert die Log-Odds der Pfad-Zählung, bis die
    echte Platt-Kalibrierung aus Ledger-Zeilen lernt. Die rohe Zählung
    (``p_decoupled_raw``) bleibt unverändert nachvollziehbar. Einstimmige
    Zählungen werden vorher auf ``1 - DECOUPLED_TEMPERATURE_CLIP`` geclippt,
    damit ohne Fit nichts über ~0,91 publiziert wird; gerundet auf 4dp wie
    :func:`apply_platt`, damit alle Modi dieselbe Präzision speichern.
    """
    clipped = min(
        1.0 - DECOUPLED_TEMPERATURE_CLIP,
        max(DECOUPLED_TEMPERATURE_CLIP, probability),
    )
    return round(_sigmoid(_logit(clipped) / DECOUPLED_TEMPERATURE), 4)


def _features(probability: float) -> list[float]:
    """Feature-Vektor des Zwei-Parameter-Platts: ``[1, logit(p)]``.

    Kein Ersparnis-, kein Tageszeit-Term: Das Labor-OOF misst genau dieses
    Modell, und der Serving-Pfad wendet genau dieses Modell an
    (Parität, siehe Modul-Docstring).
    """
    return [1.0, _logit(probability)]


def _usable_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Zeilen mit Tagesstempel, p∈[0,1] und y∈[0,1] (y darf 0,5 = Gleichstand sein).

    Nur ``p`` und ``y`` gehen in den Fit: Ein späterer Term (Ersparnis,
    Uhrzeit) wäre in der Serving-Domäne nicht garantiert vorhanden und würde
    die Parität brechen. ``decision_saving_ct`` bleibt Protokollfeld der
    Trainingszeile, kein Feature — und wird hier **nie** aus der realisierten
    Settlement-Ersparnis aufgefüllt (Ziel-Leck).
    """
    usable: list[dict[str, Any]] = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        day = _day_key(row)
        probability = _probability(row.get("p"))
        outcome = _probability(row.get("y", row.get("outcome")))
        if day is None or probability is None or outcome is None:
            continue
        usable.append(
            {
                "day": day,
                "p": probability,
                "y": outcome,
            }
        )
    return usable


def assess_platt_fit(
    rows: Iterable[dict[str, Any]],
    *,
    min_days: int = MIN_TRAIN_DAYS,
    min_rows: int = MIN_TRAIN_ROWS,
    min_class_rows: int = MIN_CLASS_ROWS,
) -> tuple[dict[str, Any] | None, str | None]:
    """Platt-Fit auf gegebenen Zeilen — ``(fit, None)`` oder ``(None, grund)``.

    Der Fit sieht nur die übergebenen Zeilen; die Zeit-Trennung ist Aufgabe
    des Aufrufers (:func:`build_decision_calibration` filtert strikt auf
    ``day < before_day``, :func:`oof_predictions` expandiert je Tag). Die
    Rückfallgründe sind maschinenlesbar, damit Labor und Diagnose zeigen
    können, *warum* noch nicht kalibriert wird. Die Guardrails sind
    parameterisiert, damit das Labor-OOF (je Tag ein Block) und der
    Live-Fit (zehn gestufte Vortage) **denselben** Algorithmus mit
    unterschiedlichen Mindestmengen nutzen — kein zweiter Fit im Code.
    """
    usable = _usable_rows(rows)
    days = {row["day"] for row in usable}
    if len(days) < min_days:
        return None, "insufficient_prior_days"
    if len(usable) < min_rows:
        return None, "insufficient_rows"
    wins = sum(1 for row in usable if row["y"] > 0.5)
    others = sum(1 for row in usable if row["y"] < 0.5)
    if wins < min_class_rows or others < min_class_rows:
        return None, "insufficient_classes"

    features = [_features(row["p"]) for row in usable]
    outcomes = [row["y"] for row in usable]
    coefficients = [0.0] * len(_COEFFICIENT_KEYS)
    coefficients[1] = 1.0  # Start: Identität auf logit(p), wie Platt-Start.

    def _penalized_log_likelihood(values: list[float]) -> float:
        total = 0.0
        for vector, outcome in zip(features, outcomes):
            linear = sum(c * x for c, x in zip(values, vector))
            probability = min(1.0 - 1e-12, max(1e-12, _sigmoid(linear)))
            total += outcome * math.log(probability) + (1.0 - outcome) * math.log(
                1.0 - probability
            )
        return total - 0.5 * sum(
            penalty * value * value for penalty, value in zip(_PENALTY, values)
        )

    current_ll = _penalized_log_likelihood(coefficients)
    for _ in range(80):
        gradient = [0.0] * len(coefficients)
        hessian = [[0.0] * len(coefficients) for _ in coefficients]
        for vector, outcome in zip(features, outcomes):
            linear = sum(c * x for c, x in zip(coefficients, vector))
            probability = _sigmoid(linear)
            residual = outcome - probability
            weight = probability * (1.0 - probability)
            for i, xi in enumerate(vector):
                gradient[i] += residual * xi
                wi = weight * xi
                row_h = hessian[i]
                for j, xj in enumerate(vector):
                    row_h[j] += wi * xj
        for i, penalty in enumerate(_PENALTY):
            gradient[i] -= penalty * coefficients[i]
            hessian[i][i] += penalty
        step = _solve(hessian, gradient)
        if step is None:
            return None, "singular"
        # Schrittweiten-Kontrolle (dieselbe Regel wie im Labor-OOF, das diese
        # Funktion mit eigenen Schwellen aufruft): Trust Region (nie mehr als
        # 5 Logit-Einheiten je Schritt) plus Backtracking — nur ein Schritt,
        # der die penalized Log-Likelihood verbessert, wird akzeptiert,
        # sonst Halbierung. Ein ungedämpfter Newton-Schritt springt bei
        # extremen ``logit(p)`` in die Sigmoid-Sättigung, danach kollabiert
        # die Hessische auf die Penalty-Matrix und der Fit explodiert an die
        # Clamp-Grenzen (Befund 30.12.2026). Monotone Aszension statt
        # Oszillation.
        largest = max(abs(value) for value in step)
        if largest > 5.0:
            step = [value * 5.0 / largest for value in step]
        accepted = False
        for _halving in range(25):
            candidate = [
                max(-20.0, min(20.0, value + delta))
                for value, delta in zip(coefficients, step)
            ]
            candidate_ll = _penalized_log_likelihood(candidate)
            if candidate_ll >= current_ll:
                coefficients, current_ll = candidate, candidate_ll
                accepted = True
                break
            step = [value * 0.5 for value in step]
        if not accepted:
            break
        if max(abs(value) for value in step) < 1e-8:
            break
    if not all(math.isfinite(value) for value in coefficients):
        return None, "singular"
    # Monotonie-Gate (0.96.0): Eine Kalibrierkurve darf die Reihenfolge der
    # Entscheidungspfad-P nicht umdrehen. Das penalisierte MLE ist dazu aber
    # frei — bei flacher Trefferquote und wenigen Zeilen (dem heutigen
    # Regelfall) ist die Stichproben-Steigung oft negativ; gemessen an 60
    # synthetischen 20-Tage-Kohorten (y ~ 78 % unabhängig von p) in 23 Fällen.
    # Ein so akzeptiertes Artefakt publizierte für p = 0,10 eine *höhere*
    # Wahrscheinlichkeit als für p = 0,90 (z. B. 0,9611 gegen 0,7285) — eine
    # invertierte Kurve ist schlechter als keine. Der Fit fällt deshalb
    # ehrlich aus (``non_monotone_fit``) und der Aufrufer bleibt bei der
    # gedämpften entkoppelten P, die von Konstruktion monoton ist.
    if coefficients[1] <= 0.0:
        return None, "non_monotone_fit"
    fit = {
        "coefficients": dict(zip(_COEFFICIENT_KEYS, coefficients)),
        "n_train": len(usable),
        "n_days": len(days),
        "trained_through_day": max(days),
        "base_rate": round(sum(outcomes) / len(outcomes), 4) if outcomes else None,
    }
    return fit, None


def _solve(matrix: list[list[float]], vector: list[float]) -> list[float] | None:
    """Kleines Gauß-Jordan-Lösen mit Pivot — deterministisch, ohne Numeriklib."""
    size = len(vector)
    augmented = [list(matrix[i]) + [vector[i]] for i in range(size)]
    for column in range(size):
        pivot = max(range(column, size), key=lambda r: abs(augmented[r][column]))
        if abs(augmented[pivot][column]) <= 1e-12:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        divisor = augmented[column][column]
        augmented[column] = [value / divisor for value in augmented[column]]
        for row_index in range(size):
            if row_index == column:
                continue
            factor = augmented[row_index][column]
            if factor == 0.0:
                continue
            augmented[row_index] = [
                value - factor * pivot_value
                for value, pivot_value in zip(augmented[row_index], augmented[column])
            ]
    return [augmented[i][size] for i in range(size)]


def _coefficients(artifact: Any) -> dict[str, float] | None:
    """Koeffizienten eines Artefakts validieren (sonst keine Kalibrierung)."""
    if not isinstance(artifact, dict):
        return None
    raw = artifact.get("coefficients")
    if not isinstance(raw, dict):
        return None
    coefficients: dict[str, float] = {}
    for key in _COEFFICIENT_KEYS:
        value = _number(raw.get(key))
        if value is None:
            return None
        coefficients[key] = value
    return coefficients


def apply_platt(artifact: Any, probability: Any) -> float | None:
    """Kalibrierte Wahrscheinlichkeit aus einem Platt-Artefakt — oder ``None``.

    ``None`` heißt „keine Aussage“ (ungültiges Artefakt oder ungültiges p)
    und ist strikt von 0 zu unterscheiden — dieselbe Trennung wie in
    ``app/pside.py``.
    """
    coefficients = _coefficients(artifact)
    value = _probability(probability)
    if coefficients is None or value is None:
        return None
    vector = _features(value)
    linear = sum(coefficients[key] * x for key, x in zip(_COEFFICIENT_KEYS, vector))
    # Nie Sicherheit behaupten (0 oder 1): Die entkoppelte P ist aus demselben
    # Grund auf [0,01; 0,99] geklemmt, bevor sie gedämpft wird. Ohne diese
    # Grenze publiziert ``p = 1,0`` mit jedem positiven ``logit_p`` exakt 1,0
    # (sigmoid(0,49 + 1,2 · 13,8) ≈ 1 − 4·10⁻⁸ → gerundet 1,0) — ein
    # Wahrscheinlichkeitsversprechen, das der Settle widerlegen kann.
    return round(max(0.0001, min(0.9999, _sigmoid(linear))), 4)


def build_decision_calibration(
    rows: Iterable[dict[str, Any]],
    *,
    before_day: Any,
    identity: dict[str, Any],
    built_at: Any = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Platt-Artefakt aus Zeilen **strikt vor** ``before_day`` bauen.

    Kein Datenleck per Konstruktion: Zeilen am oder nach ``before_day``
    werden ignoriert, unabhängig von ihrer Reihenfolge. ``identity`` trägt
    ``fuel/base_model_contract/calibration_mode/decision_contract/
    regime_ref`` der Zielkohorte und landet als ``calibration_identity``
    im Artefakt.
    """
    cutoff = str(before_day or "")[:10]
    eligible = [row for row in _usable_rows(rows) if cutoff and row["day"] < cutoff]
    fit, reason = assess_platt_fit(eligible)
    if fit is None:
        return None, reason
    artifact = {
        "schema_version": CALIBRATION_SCHEMA_VERSION,
        "method": "platt_logistic_decoupled_prior_days",
        "feature_set": "+".join(_COEFFICIENT_KEYS),
        "calibration_identity": calibration_identity(
            fuel=identity.get("fuel"),
            base_model_contract=identity.get("base_model_contract"),
            calibration_mode=identity.get("calibration_mode"),
            decision_contract=identity.get("decision_contract"),
            regime_ref=identity.get("regime_ref"),
        ),
        "fuel": str(identity.get("fuel") or "unknown").strip().lower(),
        "base_model_contract": strip_decision_suffix(
            identity.get("base_model_contract")
        ),
        "calibration_mode": str(identity.get("calibration_mode") or "unknown"),
        "decision_contract": str(identity.get("decision_contract") or "unknown"),
        "regime_ref": identity.get("regime_ref"),
        "coefficients": fit["coefficients"],
        "n_train": fit["n_train"],
        "n_days": fit["n_days"],
        "trained_through_day": fit["trained_through_day"],
        "base_rate": fit["base_rate"],
    }
    if built_at is not None:
        artifact["built_at"] = str(built_at)
    return artifact, None


def validate_decision_calibration(
    artifact: Any, *, identity: str | None = None, before_day: Any = None
) -> bool:
    """Darf dieses Artefakt für eine Publikation/Empfehlung verwendet werden?

    Geprüft wird: das Schema der Feature-Domäne, wohlgeformte endliche
    Koeffizienten, ausreichende Trainingsbasis, Identität (falls vorgegeben)
    und der strikte Zeitvorlauf (letzter Trainingstag vor ``before_day``).
    Alles andere fällt auf ``decoupled`` zurück — nie auf eine Kurve, die
    nicht belegt ist. Ein Artefakt einer anderen Feature-Domäne
    (``schema_version`` ≠ :data:`CALIBRATION_SCHEMA_VERSION`) wird nie
    umgedeutet: Seine Koeffizienten bedeuten etwas anderes.
    """
    if not isinstance(artifact, dict):
        return False
    if artifact.get("schema_version") != CALIBRATION_SCHEMA_VERSION:
        return False
    coefficients = _coefficients(artifact)
    if coefficients is None:
        return False
    # Ein Artefakt mit fallender Kurve (``logit_p`` <= 0) dreht die Reihenfolge
    # der Entscheidungspfad-P um; es wird nie verwendet, auch wenn es aus einer
    # früheren Version stammt.
    if coefficients["logit_p"] <= 0.0:
        return False
    n_days = artifact.get("n_days")
    n_train = artifact.get("n_train")
    if not isinstance(n_days, int) or n_days < MIN_TRAIN_DAYS:
        return False
    if not isinstance(n_train, int) or n_train < MIN_TRAIN_ROWS:
        return False
    if identity is not None and artifact.get("calibration_identity") != identity:
        return False
    if before_day is not None:
        cutoff = str(before_day or "")[:10]
        trained_through = str(artifact.get("trained_through_day") or "")[:10]
        if not cutoff or not trained_through or not trained_through < cutoff:
            return False
    return True


def oof_predictions(
    rows: Iterable[dict[str, Any]], *, min_train_days: int = MIN_TRAIN_DAYS
) -> list[dict[str, Any]]:
    """Expanding-Prior-Days-OOF für die Live-Platt-Qualität (kein Diagnose-Ersatz).

    Je späterem Tag wird ausschließlich auf allen früheren Tagen gefittet.
    Rückgabe: eine Zeile je vorhergesagter Ursprungszeile mit
    ``{"index", "day", "p_calibrated", "base_rate"}`` — Indizes beziehen
    sich auf die übergebene Reihenfolge. Fehlt ein belastbarer Fit für
    einen Tag, bleibt die Zeile ohne Vorhersage (kein Ersatz durch Zukunft).
    """
    materialized = list(rows or ())
    usable = [
        (index, row)
        for index, row in enumerate(materialized)
        if isinstance(row, dict) and _day_key(row) is not None
    ]
    days = sorted({_day_key(row) for _, row in usable if _day_key(row)})
    out: list[dict[str, Any]] = []
    for position, day in enumerate(days):
        if position < min_train_days:
            continue
        train = [row for _, row in usable if (_day_key(row) or "") < day]
        # Dieselben Schwellen wie der Live-Fit (``assess_platt_fit``): Dieses
        # OOF läuft mit den Live-Mindestmengen und misst damit genau das
        # Modell, das der Serving-Pfad anwendet. Das Labor-OOF der
        # Kohorten-Diagnose nutzt dieselbe Funktion mit eigenen Schwellen.
        fit, _reason = assess_platt_fit(train)
        if fit is None:
            continue
        artifact = {"coefficients": fit["coefficients"]}
        for index, row in usable:
            if _day_key(row) != day:
                continue
            calibrated = apply_platt(artifact, row.get("p"))
            if calibrated is not None:
                out.append(
                    {
                        "index": index,
                        "day": day,
                        "p_calibrated": calibrated,
                        "base_rate": fit["base_rate"],
                    }
                )
    return out


def resolve_decision_probability(
    *,
    requested_mode: Any,
    p_raw: Any,
    p_decoupled: Any,
    artifact: Any = None,
    artifact_valid: bool = True,
) -> dict[str, Any]:
    """Effektive Aktions-Wahrscheinlichkeit aus Roh-, entkoppelter und kalibrierter P.

    Rückgabe (alle P-Werte aktionsspezifisch, ``None`` = keine Aussage):

    * ``mode`` — tatsächlich verwendeter Modus (``raw``/``decoupled``/
      ``platt_logistic``); der Gate-Kontext muss genau diesen Modus tragen.
    * ``requested_mode`` — angeforderter Modus der Publikation.
    * ``p`` — die zu verwendende/zählende Wahrscheinlichkeit. Im
      ``decoupled``-Modus (und beim Platt-Rückfall) ist das die
      temperatur-gedämpfte Pfad-Zählung (:data:`DECOUPLED_TEMPERATURE`) —
      der Prior gegen die Überconfidence des varianz-reduzierten
      Entscheidungspfads, bis echte Platt-Daten vorliegen.
    * ``p_raw`` — P aus den Vollpfad-Minima (historische Definition).
    * ``p_decoupled_raw`` — P aus dem Entscheidungspfad (rohe Zählung,
      Fit-/Serving-Domäne des Platt).
    * ``p_calibrated`` — Platt-Wert oder ``None``.
    * ``base_rate`` — Trainings-Basisrate des Artefakts oder ``None``.
    * ``fallback_reason`` — warum von ``platt_logistic`` abgewichen wurde
      (``decoupled_unavailable``/``calibration_unavailable``/…) oder ``None``.
    """
    requested = normalize_mode(requested_mode)
    raw = _probability(p_raw)
    decoupled = _probability(p_decoupled)
    result: dict[str, Any] = {
        "mode": MODE_RAW,
        "requested_mode": requested,
        "p": raw,
        "p_raw": raw,
        "p_decoupled_raw": decoupled,
        "p_calibrated": None,
        "base_rate": None,
        "fallback_reason": None,
    }
    if requested == MODE_RAW:
        return result
    if decoupled is None:
        result["fallback_reason"] = "decoupled_unavailable"
        return result
    if requested == MODE_DECOUPLED:
        result.update(mode=MODE_DECOUPLED, p=_temperature_scale(decoupled))
        return result
    # MODE_PLATT
    # Der Serving-Knoten prüft die Monotonie selbst: Ein ``artifact_valid``-
    # Flag des Aufrufers ist keine Prüfung. Eine fallende Kurve (``logit_p``
    # <= 0) würde die Reihenfolge der Pfad-P umdrehen — sie wird hier genauso
    # abgelehnt wie beim Bau und bei der Validierung (drei Netze, ein Grund).
    coefficients = _coefficients(artifact) if artifact_valid else None
    if coefficients is None or coefficients["logit_p"] <= 0.0:
        result.update(
            mode=MODE_DECOUPLED,
            p=_temperature_scale(decoupled),
            fallback_reason="calibration_unavailable",
        )
        return result
    calibrated = apply_platt(artifact, decoupled)
    if calibrated is None:
        # Kaputtes Artefakt trotz Valid-Flag: derselbe gedämpfte Rückfall
        # wie bei fehlendem Artefakt — nie die rohe Zählung publizieren.
        result.update(
            mode=MODE_DECOUPLED,
            p=_temperature_scale(decoupled),
            fallback_reason="calibration_unavailable",
        )
        return result
    result.update(
        mode=MODE_PLATT,
        p=calibrated,
        p_calibrated=calibrated,
        base_rate=_number(artifact.get("base_rate"))
        if isinstance(artifact, dict)
        else None,
    )
    return result
