"""Read-only diagnosis for one contractual advice cohort.

The laboratory needs a reproducible answer to "where does this cohort lose
Brier score?" without a shell on the NAS.  This module deliberately does not
call :func:`app.feedback.load_store`: that helper obtains its path through
``feedback_path()``, which creates the feedback directory on a first start.
All file access here is direct ``Path.read_*`` access and every transformation
happens in memory.

The report only exposes aggregate cohort statistics.  Individual station,
snapshot and price records never leave this module's return value.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from . import feedback
from .gate_context import gate_context_key, normalize_gate_context

UTC = dt.timezone.utc
BOOTSTRAP_SAMPLES = 1_000
BOOTSTRAP_SEED = 20261227
# A day-block interval with fewer blocks has no defensible scenario verdict.
# This matches the existing full gate's minimum for block-based uncertainty.
MIN_OOF_DAY_BLOCKS = 10
_ACTIONS = ("refuel_now", "wait", "refuel_elsewhere")
_SOURCES = ("replay", "live")
_HOUR_BLOCKS = (
    ("00–05", 0, 5),
    ("06–11", 6, 11),
    ("12–17", 12, 17),
    ("18–23", 18, 23),
)


def _round(value: float | None, digits: int = 4) -> float | None:
    return round(value, digits) if value is not None and math.isfinite(value) else None


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _store_paths(settings: Any) -> tuple[Path, Path]:
    """Return feedback paths without creating their parent directory."""
    root = Path(settings.runtime) / "feedback"
    return root / "store.json", root / "archive.jsonl"


def _empty_store() -> dict[str, Any]:
    """In-memory first-start shape; unlike ``feedback_path`` this writes nothing."""
    return {
        "schema_version": feedback.FEEDBACK_SCHEMA_VERSION,
        "episodes": [],
        "fills": [],
        "settlements": [],
        "audit": [],
        "replay": {"schema_version": 1, "settlements": [], "runs": []},
        "calibration": {},
    }


def _read_hot_store(path: Path) -> tuple[dict[str, Any], str | None]:
    if not path.exists():
        return _empty_store(), None
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict) or "episodes" not in raw:
            raise ValueError("invalid_store")
        # ``migrate_store`` documents that it is entirely in-memory.
        return feedback.migrate_store(raw), None
    except (
        OSError,
        UnicodeDecodeError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        feedback.StoreSchemaTooNew,
    ) as exc:
        return _empty_store(), type(exc).__name__


def _read_archive(path: Path) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    collections: dict[str, list[dict[str, Any]]] = {
        "episodes": [],
        "fills": [],
        "settlements": [],
    }
    if not path.exists():
        return collections, None
    try:
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            item = json.loads(line)
            if not isinstance(item, dict) or item.get("collection") not in collections:
                raise ValueError(f"invalid_archive_line_{lineno}")
            collections[str(item["collection"])].append(
                {
                    key: value
                    for key, value in item.items()
                    if key not in {"collection", "schema_version"}
                }
            )
        migrated = feedback.migrate_store(
            {
                "schema_version": 1,
                "episodes": collections["episodes"],
                "fills": collections["fills"],
                "settlements": collections["settlements"],
                "audit": [],
            }
        )
        return {
            "episodes": list(migrated.get("episodes") or []),
            "fills": list(migrated.get("fills") or []),
            "settlements": list(migrated.get("settlements") or []),
        }, None
    except (
        OSError,
        UnicodeDecodeError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        feedback.StoreSchemaTooNew,
    ) as exc:
        # Do not turn a broken JSONL tail into a deceptively partial historic
        # cohort.  The normal reader quarantines it, but the diagnosis is
        # intentionally write-free; therefore it fails closed in memory.
        return {"episodes": [], "fills": [], "settlements": []}, type(exc).__name__


def _merge_by_id(hot: list[Any], archived: list[Any], key: str) -> list[dict[str, Any]]:
    """Archive first, hot wins duplicates; copied from the ledger contract, pure here."""
    by_id: dict[Any, dict[str, Any]] = {}
    order: list[Any] = []
    anonymous = 0
    for item in [*archived, *hot]:
        if not isinstance(item, dict):
            continue
        ident = item.get(key)
        if ident:
            if ident not in by_id:
                order.append(ident)
            by_id[ident] = item
        else:
            anonymous += 1
            order.append(("anonymous", anonymous, item))
    return [item[2] if isinstance(item, tuple) else by_id[item] for item in order]


def _ledger_readonly(settings: Any) -> tuple[dict[str, Any], list[str]]:
    """Read hot store plus archive without locks, mkdir, migration writes, or quarantine."""
    store_path, archive_path = _store_paths(settings)
    hot, store_error = _read_hot_store(store_path)
    archived, archive_error = _read_archive(archive_path)
    errors = [error for error in (store_error, archive_error) if error]

    def list_field(name: str) -> list[Any]:
        value = hot.get(name)
        return value if isinstance(value, list) else []

    replay = hot.get("replay")
    calibration = hot.get("calibration")
    return (
        {
            "schema_version": hot.get("schema_version"),
            "episodes": _merge_by_id(
                list_field("episodes"), archived["episodes"], "id"
            ),
            "fills": _merge_by_id(list_field("fills"), archived["fills"], "id"),
            "settlements": _merge_by_id(
                list_field("settlements"), archived["settlements"], "snapshot_id"
            ),
            "replay": replay if isinstance(replay, dict) else {},
            "calibration": calibration if isinstance(calibration, dict) else {},
        },
        errors,
    )


def _decision_mode(snapshot: dict[str, Any]) -> str | None:
    """Effektiver Entscheidungs-Modus einer Zeile — oder ``None`` (Altbestand)."""
    from .decision_probability import DECISION_PROBABILITY_MODES

    text = str(snapshot.get("decision_probability_mode") or "").strip().lower()
    return text if text in DECISION_PROBABILITY_MODES else None


def _saving_ct(snapshot: dict[str, Any], settlement: dict[str, Any]) -> float | None:
    """Use the settled benefit contract; only legacy rows need reconstruction."""
    settled = _number(settlement.get("saving_ct"))
    if settled is not None:
        return settled
    emitted = _number(settlement.get("p_emit"))
    realized = _number(settlement.get("p_realized"))
    if emitted is None:
        emitted = _number(snapshot.get("price_now"))
    if emitted is None or realized is None:
        return None
    return (emitted - realized) * 100.0


def _record(
    snapshot: dict[str, Any], settlement: dict[str, Any]
) -> dict[str, Any] | None:
    row = feedback.gate_row_from(snapshot, settlement)
    if row is None:
        return None
    cell = row.get("cell")
    hour = cell[0] if isinstance(cell, tuple) and len(cell) == 2 else None
    weekday = cell[1] if isinstance(cell, tuple) and len(cell) == 2 else None
    return {
        "p": float(row["p"]),
        "y": float(row["outcome"]),
        "sq": float(row["sq"]),
        "day": row.get("day"),
        "hour": hour,
        "weekday": weekday,
        "cell": row.get("cell"),
        "action": str(row.get("action") or "unknown"),
        # Replay is an archival *location* as well as a snapshot marker.  The
        # canonical replay writer sets both; accepting the settlement marker
        # keeps old but contractual replay imports honestly separated too.
        "source": (
            "replay"
            if row.get("source") == "replay" or settlement.get("source") == "replay"
            else "live"
        ),
        "emitted_at": str(row.get("emitted_at") or ""),
        "context": row["context"],
        "context_key": row["context_key"],
        "saving_ct": _saving_ct(snapshot, settlement),
        # 0.95.0 Entkopplung: die drei getrennt gespeicherten P-Definitionen
        # (Vollpfad ``raw``, entkoppelt, Platt-kalibriert). Alt-Zeilen tragen
        # nur ``raw`` (bzw. gar nichts) — die Diagnose rechnet damit fehlerfrei.
        "decision_probability_raw": _number(snapshot.get("decision_probability_raw")),
        "decision_probability_decoupled": _number(
            snapshot.get("decision_probability_decoupled")
        ),
        "decision_probability_calibrated": _number(
            snapshot.get("decision_probability_calibrated")
        ),
        "decision_probability_mode": _decision_mode(snapshot),
    }


def _all_records(ledger: dict[str, Any]) -> list[dict[str, Any]]:
    snapshots = {
        snap.get("id"): snap
        for episode in ledger.get("episodes") or []
        if isinstance(episode, dict)
        for snap in episode.get("snapshots") or []
        if isinstance(snap, dict) and snap.get("id")
    }
    records: list[dict[str, Any]] = []
    for settlement in ledger.get("settlements") or []:
        if not isinstance(settlement, dict):
            continue
        snapshot = snapshots.get(settlement.get("snapshot_id"))
        if isinstance(snapshot, dict):
            record = _record(snapshot, settlement)
            if record is not None:
                records.append(record)
    for settlement in (ledger.get("replay") or {}).get("settlements") or []:
        if not isinstance(settlement, dict):
            continue
        snapshot = settlement.get("snapshot")
        if isinstance(snapshot, dict):
            record = _record(snapshot, settlement)
            if record is not None:
                records.append(record)
    return records


def _row_identity(context: dict[str, Any]) -> str:
    """Basis-Kohorte einer Ledger-Zeile — dieselbe Funktion wie im Serving-Pfad.

    Bewusst ``calibration_identity`` aus ``app.decision_probability`` statt
    einer zweiten Formatierung: Ein Filter, der anders misst als das Artefakt
    etikettiert wird, wäre eine neue Fehlerquelle.
    """
    from .decision_probability import calibration_identity

    return calibration_identity(
        fuel=context.get("fuel"),
        base_model_contract=context.get("model_contract"),
        calibration_mode=context.get("calibration_mode"),
        decision_contract=context.get("decision_contract"),
        regime_ref=context.get("regime_ref"),
    )


def decision_calibration_rows(
    settings: Any, *, fuel: str | None = None, identity: str | None = None
) -> list[dict[str, Any]]:
    """Trainingszeilen der entkoppelten Platt-Kalibrierung (0.95.0).

    Liest Ledger (hot + Archiv) **nur** — es wird nichts geschrieben und
    keine Gate-Statistik verändert (die Henne-Ei-Entkopplung bleibt
    unberührt). Je abgerechneter Verteilungs-Zeile kommt die **explizit
    gespeicherte** Entscheidungspfad-P (``decision_probability_decoupled``)
    als Fit-Eingabe zurück — nicht die effektive Kohorten-P und nicht die
    historische Vollpfad-P: Nur so stimmen Fit-Domäne und Serving-Domäne
    überein. Zeilen ohne dieses Feld (Altbestand vor der Entkopplung) sind
    nicht rekonstruierbar und werden ausgelassen — sie werden nie still
    auf eine andere P-Definition umgedeutet.

    ``identity`` filtert strikt auf **eine** Basis-Kohorte
    (``app.decision_probability.calibration_identity``: Kraftstoff,
    Basis-Modellvertrag, Kalibrierungsmodus, Entscheidungsvertrag,
    Regime-Bezug). Ohne den Filter trüge ein Fit Zeilen aus zwei Regimen oder
    zwei Kalibrierungsmodi zusammen — die Kurve wäre dann für keine der
    beiden Kohorten belegt. ``None`` heißt „kein Filter" (nur Diagnose).

    Rückgabe: Dicts mit ``p`` (Entscheidungspfad-P ∈ [0,1]), ``y``
    (Settlement-Credit, 0,5 = Gleichstand), ``day``/``hour`` (Emit-
    zeitpunkt), ``decision_saving_ct`` (Fenster-Ersparnis in ct/L,
    vorzeichenbehalten — **ausschließlich** die im Snapshot vor der
    Entscheidung prognostizierte Ersparnis, nie die realisierte
    Settlement-Ersparnis: das wäre Ziel-Leck im Fit) und ``action``. Der
    Zeitvorlauf („nur frühere Tage") wird nicht hier, sondern im Fit
    gefiltert (``app/decision_probability.build_decision_calibration``) —
    dieselbe Wahrheit für Lauf-Kalibrierung und OOF-Prüfung.
    """
    ledger, _errors = _ledger_readonly(settings)
    wanted = str(fuel or "").strip().lower() or None
    snapshots = {
        snap.get("id"): snap
        for episode in ledger.get("episodes") or []
        if isinstance(episode, dict)
        for snap in episode.get("snapshots") or []
        if isinstance(snap, dict) and snap.get("id")
    }
    rows: list[dict[str, Any]] = []

    def _collect(snapshot: Any, settlement: Any) -> None:
        if not isinstance(snapshot, dict):
            return
        record = _record(snapshot, settlement)
        if record is None:
            return
        context = record.get("context") or {}
        if (
            wanted is not None
            and str(context.get("fuel") or "").strip().lower() != wanted
        ):
            return
        decoupled = _number(snapshot.get("decision_probability_decoupled"))
        if decoupled is None or not 0.0 <= decoupled <= 1.0:
            return
        if identity is not None and _row_identity(context) != identity:
            return
        rows.append(
            {
                "p": decoupled,
                "y": record["y"],
                "day": record.get("day"),
                "hour": record.get("hour"),
                # Ziel-Leck-Fix (0.96.0): Nur die **vor** der Entscheidung
                # prognostizierte Fenster-Ersparnis (``decision_saving_ct``)
                # darf Fit-Eingabe sein. Fehlt sie (Altbestand), bleibt das
                # Feld ``None`` — ein Fallback auf die realisierte
                # Settlement-Ersparnis (``record["saving_ct"]``) wäre das
                # Ergebnis, das der Fit erst vorhersagen soll.
                "decision_saving_ct": _number(snapshot.get("decision_saving_ct")),
                "action": record.get("action"),
            }
        )

    for settlement in ledger.get("settlements") or []:
        if not isinstance(settlement, dict):
            continue
        _collect(snapshots.get(settlement.get("snapshot_id")), settlement)
    for settlement in (ledger.get("replay") or {}).get("settlements") or []:
        if not isinstance(settlement, dict):
            continue
        _collect(settlement.get("snapshot"), settlement)
    return rows


def _metric(records: list[dict[str, Any]], total_sq: float) -> dict[str, Any]:
    n = len(records)
    if not n:
        return {
            "n": 0,
            "mean_p": None,
            "mean_y": None,
            "bias_y_minus_p": None,
            "brier": None,
            "brier_share": None,
        }
    sum_sq = sum(row["sq"] for row in records)
    mean_p = sum(row["p"] for row in records) / n
    mean_y = sum(row["y"] for row in records) / n
    return {
        "n": n,
        "mean_p": _round(mean_p),
        "mean_y": _round(mean_y),
        "bias_y_minus_p": _round(mean_y - mean_p),
        "brier": _round(sum_sq / n),
        "brier_share": _round(sum_sq / total_sq) if total_sq > 0 else None,
    }


def _breakdown(
    records: list[dict[str, Any]],
    total_sq: float,
    groups: list[tuple[str, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    return [{"group": name, **_metric(selected, total_sq)} for name, selected in groups]


def _reliability(
    records: list[dict[str, Any]], total_sq: float
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for index in range(10):
        lo, hi = index / 10.0, (index + 1) / 10.0
        selected = [
            row
            for row in records
            if lo <= row["p"] < hi or (index == 9 and math.isclose(row["p"], 1.0))
        ]
        rows.append(
            {"bin": f"{index * 10}–{(index + 1) * 10}%", **_metric(selected, total_sq)}
        )
    return rows


def _cluster(records: list[dict[str, Any]]) -> dict[str, Any]:
    by_day: dict[str, list[dict[str, Any]]] = {}
    for index, row in enumerate(records):
        key = str(row["day"]) if row.get("day") else f"unknown-{index}"
        by_day.setdefault(key, []).append(row)
    sizes = [len(rows) for rows in by_day.values()]
    n_rows = len(records)
    total_sq = sum(row["sq"] for row in records)
    row_weighted = total_sq / n_rows if n_rows else None
    daily_briers = [
        sum(row["sq"] for row in rows) / len(rows) for rows in by_day.values() if rows
    ]
    largest_day = max(by_day, key=lambda day: len(by_day[day])) if by_day else None
    effective = (
        n_rows**2 / sum(size * size for size in sizes)
        if sizes and sum(size * size for size in sizes)
        else None
    )
    return {
        "n_rows": n_rows,
        "n_days": len(by_day),
        "gate_n_effective": _round(effective, 1),
        "largest_day_cluster": (
            {
                "day": largest_day,
                "n": len(by_day[largest_day]),
                "share": _round(len(by_day[largest_day]) / n_rows),
            }
            if largest_day is not None and n_rows
            else None
        ),
        "brier_row_weighted": _round(row_weighted),
        "brier_cluster_weighted": _round(sum(daily_briers) / len(daily_briers))
        if daily_briers
        else None,
    }


def _slope(predictions: list[float], outcomes: list[float]) -> float | None:
    if len(predictions) < 2:
        return None
    mean_p = sum(predictions) / len(predictions)
    mean_y = sum(outcomes) / len(outcomes)
    denominator = sum((value - mean_p) ** 2 for value in predictions)
    if denominator <= 1e-12:
        return None
    return (
        sum((p - mean_p) * (y - mean_y) for p, y in zip(predictions, outcomes))
        / denominator
    )


def _fit_platt(train: list[dict[str, Any]]) -> tuple[float, float] | None:
    """Labor-Sicht auf **denselben** Platt-Fit wie der Live-Pfad.

    Es gibt genau eine Fit-Funktion (``app.decision_probability.
    assess_platt_fit``); das Labor ruft sie mit den OOF-Schwellen
    (:data:`app.decision_probability.OOF_MIN_TRAIN_DAYS` usw.) auf, weil hier
    jeder einzelne Tag ein Prüfblock ist. Gemessen wird das Zwei-Parameter-
    Platt (``intercept`` + ``logit_p``) — kein reicheres Modell, das im OOF
    anders aussähe als live.

    Der übergebene ``p`` muss die **entkoppelte** Wahrscheinlichkeit sein
    (:func:`_platt_domain`), nicht die publizierte: nur so fittet das Labor
    dieselbe Größe, die live in ``assess_platt_fit``/``apply_platt`` geht.
    """
    from .decision_probability import (
        OOF_MIN_CLASS_ROWS,
        OOF_MIN_TRAIN_DAYS,
        OOF_MIN_TRAIN_ROWS,
        assess_platt_fit,
    )

    fit, _reason = assess_platt_fit(
        train,
        min_days=OOF_MIN_TRAIN_DAYS,
        min_rows=OOF_MIN_TRAIN_ROWS,
        min_class_rows=OOF_MIN_CLASS_ROWS,
    )
    if fit is None:
        return None
    coefficients = fit["coefficients"]
    return float(coefficients["intercept"]), float(coefficients["logit_p"])


def _platt_domain(rows: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Die Eingangsgröße des Live-Platt: die **entkoppelte** P.

    Live fittet und wendet ``assess_platt_fit``/``apply_platt`` auf
    ``decision_probability_decoupled`` an. Die publizierte ``p``
    (``p_correct``) ist je nach Modus schon temperaturgedämpft oder bereits
    kalibriert — ein Fit darauf würde ein anderes Modell messen als das, das
    live läuft (Doppelkalibrierung bzw. Dämpfung im Kalibrator).

    Zeilen ohne entkoppelte P (vor 0.95.0, Modus ``raw``) gehören nicht in
    diese Domäne. Gibt es eine solche Zeile, ist die Domäne nicht bestimmbar:
    ``None`` statt eines stillen Rückfalls auf die publizierte P.
    """
    domain: list[dict[str, Any]] = []
    for row in rows:
        value = _number(row.get("decision_probability_decoupled"))
        # Grenzen **inklusiv** wie im Live-Fit (``_probability``/``_usable_rows``):
        # Ein gerundeter Randwert 0,0 oder 1,0 ist eine gültige Zeile; ``_logit``
        # klemmt ihn. Strenge Grenzen hier würden die Labor-Spalte für eine
        # ganze Kohorte stillschweigend leeren, die live weiter fittet.
        if value is None or not 0.0 <= value <= 1.0:
            return None
        domain.append({**row, "p": value})
    return domain


def _platt_predictions(
    train: list[dict[str, Any]], test: list[dict[str, Any]]
) -> list[float] | None:
    from .decision_probability import apply_platt

    train_domain = _platt_domain(train)
    test_domain = _platt_domain(test)
    if train_domain is None or test_domain is None:
        return None
    fit = _fit_platt(train_domain)
    if fit is None:
        return None
    intercept, coefficient = fit
    artifact = {"coefficients": {"intercept": intercept, "logit_p": coefficient}}
    predictions: list[float] = []
    for row in test_domain:
        value = apply_platt(artifact, row.get("p"))
        if value is None:
            return None
        predictions.append(value)
    return predictions


def _isotonic_predictions(
    train: list[dict[str, Any]], test: list[dict[str, Any]]
) -> list[float] | None:
    if not train:
        return None
    from engine.conformal import apply_isotonic, isotonic_map

    fitted = isotonic_map([row["p"] for row in train], [row["y"] for row in train])
    if not fitted.get("x"):
        return None
    return [
        float(value) for value in apply_isotonic(fitted, [row["p"] for row in test])
    ]


def _climate_predictions(
    train: list[dict[str, Any]], test: list[dict[str, Any]]
) -> list[float] | None:
    if not train:
        return None
    global_rate = sum(row["y"] for row in train) / len(train)
    by_cell: dict[Any, list[float]] = defaultdict(list)
    for row in train:
        if row.get("cell") is not None:
            by_cell[row["cell"]].append(row["y"])
    return [
        sum(by_cell[row["cell"]]) / len(by_cell[row["cell"]])
        if row.get("cell") in by_cell and by_cell[row["cell"]]
        else global_rate
        for row in test
    ]


def _delta_ci(
    test: list[dict[str, Any]], predictions: list[float] | None, baseline: list[float]
) -> list[float] | None:
    """95-% day-block bootstrap interval for Brier(method) − Brier(base)."""
    if (
        predictions is None
        or len(predictions) != len(test)
        or len(baseline) != len(test)
    ):
        return None
    by_day: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(test):
        by_day[str(row.get("day") or f"unknown-{index}")].append(index)
    blocks = list(by_day.values())
    if len(blocks) < 2:
        return None
    rng = random.Random(BOOTSTRAP_SEED)
    differences: list[float] = []
    for _ in range(BOOTSTRAP_SAMPLES):
        indices = [
            index for _ in blocks for index in blocks[rng.randrange(len(blocks))]
        ]
        if not indices:
            continue
        method_brier = sum(
            (predictions[index] - test[index]["y"]) ** 2 for index in indices
        ) / len(indices)
        base_brier = sum(
            (baseline[index] - test[index]["y"]) ** 2 for index in indices
        ) / len(indices)
        differences.append(method_brier - base_brier)
    differences.sort()
    lo = differences[min(len(differences) - 1, int(0.025 * len(differences)))]
    hi = differences[min(len(differences) - 1, int(0.975 * len(differences)))]
    return [_round(lo) or 0.0, _round(hi) or 0.0]


def _method_metrics(
    name: str,
    test: list[dict[str, Any]],
    predictions: list[float] | None,
    baseline: list[float] | None,
) -> dict[str, Any]:
    if predictions is None or len(predictions) != len(test):
        return {
            "method": name,
            "n": len(test),
            "brier": None,
            "delta_brier": None,
            "delta_brier_ci95": None,
            "bias": None,
            "slope": None,
        }
    outcomes = [row["y"] for row in test]
    brier = (
        sum(
            (prediction - outcome) ** 2
            for prediction, outcome in zip(predictions, outcomes)
        )
        / len(test)
        if test
        else None
    )
    baseline_brier = (
        sum(
            (prediction - outcome) ** 2
            for prediction, outcome in zip(baseline or [], outcomes)
        )
        / len(test)
        if baseline is not None and test
        else None
    )
    return {
        "method": name,
        "n": len(test),
        "brier": _round(brier),
        "delta_brier": _round(brier - baseline_brier)
        if brier is not None and baseline_brier is not None
        else None,
        "delta_brier_ci95": _delta_ci(test, predictions, baseline)
        if baseline is not None
        else None,
        "bias": _round(
            sum(outcomes) / len(outcomes) - sum(predictions) / len(predictions)
        )
        if outcomes
        else None,
        "slope": _round(_slope(predictions, outcomes)),
    }


def _oof(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Expanding day-block OOF predictions, always fit strictly before its test day.

    A one-off early/train–late/test split is a useful holdout, but it is not
    OOF.  Here each later calendar day is a held-out block.  Its Platt,
    isotonic, base and climatology values see only rows from preceding days;
    several same-day rows are never allowed to teach one another.

    Domänen: ``raw``/``isotonic`` bewerten die **publizierte** P, während
    ``platt_logistic`` auf der **entkoppelten** P fittet und vorhersagt —
    also auf genau der Größe, die live in den Kalibrator geht
    (:func:`_platt_domain`). Beide Spalten beantworten damit eine eigene,
    klar benannte Frage; ``raw`` bleibt die Vergleichsbasis „was wir
    tatsächlich publiziert haben“.
    """
    usable = sorted(
        (
            row
            for row in records
            if row.get("day") and 0.0 <= row["p"] <= 1.0 and 0.0 <= row["y"] <= 1.0
        ),
        key=lambda row: (str(row["day"]), row["emitted_at"]),
    )
    unique_days = sorted(dict.fromkeys(str(row["day"]) for row in usable))
    split_info = {
        "method": "expanding_prior_days_day_block_oof",
        "n_days": len(unique_days),
        "min_train_days": 2,
        "bootstrap": "day_block_percentile_95",
        "bootstrap_samples": BOOTSTRAP_SAMPLES,
        "raw_input": "p_correct",
        "platt_input": "decision_probability_decoupled",
    }
    if len(unique_days) < 3:
        return {
            "status": "insufficient_temporal_days",
            "split": split_info,
            "methods": [],
            "verdict": "scenario_inconclusive",
        }
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in usable:
        by_day[str(row["day"])].append(row)
    predicted: dict[str, dict[str, list[Any]]] = {
        name: {"rows": [], "predictions": [], "baseline": []}
        for name in (
            "raw",
            "platt_logistic",
            "isotonic",
            "base_reference",
            "climatology",
        )
    }
    # The first two days seed the first fit.  Every subsequent day receives
    # an independent OOF prediction from all preceding day blocks.
    for day_index, day in enumerate(unique_days[2:], 2):
        train = [row for earlier in unique_days[:day_index] for row in by_day[earlier]]
        test = by_day[day]
        if not train or not test:
            continue
        baseline = [sum(row["y"] for row in train) / len(train)] * len(test)
        candidates = {
            "raw": [row["p"] for row in test],
            "platt_logistic": _platt_predictions(train, test),
            "isotonic": _isotonic_predictions(train, test),
            "base_reference": baseline,
            "climatology": _climate_predictions(train, test),
        }
        for name, values in candidates.items():
            if values is None or len(values) != len(test):
                continue
            predicted[name]["rows"].extend(test)
            predicted[name]["predictions"].extend(values)
            predicted[name]["baseline"].extend(baseline)
    methods = [
        _method_metrics(
            name, data["rows"], data["predictions"] or None, data["baseline"] or None
        )
        for name, data in predicted.items()
    ]
    helps = []
    for method in methods[1:3]:
        data = predicted[method["method"]]
        # A model may lack a first fold (e.g. only one early outcome class).
        # Compare it to raw on exactly its own OOF days, never a rosier or
        # harsher differently-timed raw subset.
        raw_same_days = _method_metrics(
            "raw",
            data["rows"],
            [row["p"] for row in data["rows"]],
            data["baseline"],
        )
        ci = method["delta_brier_ci95"]
        if (
            isinstance(ci, list)
            and len(ci) == 2
            and ci[1] < 0
            and method["brier"] is not None
            and raw_same_days["brier"] is not None
            and method["brier"] < raw_same_days["brier"]
            and method["bias"] is not None
            and raw_same_days["bias"] is not None
            and abs(method["bias"]) <= abs(raw_same_days["bias"])
            and method["slope"] is not None
            and raw_same_days["slope"] is not None
            and abs(method["slope"] - 1.0) <= abs(raw_same_days["slope"] - 1.0)
        ):
            helps.append(method["method"])
    raw_rows = predicted["raw"]["rows"]
    oof_day_blocks = len({str(row["day"]) for row in raw_rows})
    split_info.update(
        {
            "n_test_days": oof_day_blocks,
            "n_test": len(raw_rows),
        }
    )
    candidate_intervals = [
        method["delta_brier_ci95"]
        for method in methods[1:3]
        if isinstance(method["delta_brier_ci95"], list)
        and len(method["delta_brier_ci95"]) == 2
    ]
    if not raw_rows:
        status, verdict = "insufficient_temporal_rows", "scenario_inconclusive"
    elif oof_day_blocks < MIN_OOF_DAY_BLOCKS:
        status, verdict = "insufficient_oof_day_blocks", "scenario_inconclusive"
    elif helps:
        status, verdict = "ok", "scenario_a_calibration_helps"
    elif len(candidate_intervals) == 2 and all(
        interval[0] >= 0 for interval in candidate_intervals
    ):
        # Neither correction beats the earlier-only base; a mapping is not the
        # remedy, so this is the actionable model-signal scenario B.
        status, verdict = "ok", "scenario_b_signal_problem"
    else:
        # An interval crossing zero, or an unavailable fit, is evidence of
        # uncertainty — not evidence that the signal itself is broken.
        status, verdict = "inconclusive_oof", "scenario_inconclusive"
    return {
        "status": status,
        "split": split_info,
        "methods": methods if raw_rows else [],
        "verdict": verdict,
        "helpful_methods": helps,
    }


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        if value is None:
            return "—"
        if isinstance(value, float):
            return f"{value:.4f}".rstrip("0").rstrip(".")
        return str(value).replace("|", "\\|")

    return "\n".join(
        [
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join("---" for _ in headers) + " |",
            *["| " + " | ".join(cell(value) for value in row) + " |" for row in rows],
        ]
    )


def _markdown(report: dict[str, Any]) -> str:
    cohort = report["cohort"]
    summary = report["summary"]
    lines = [
        "# Kohorten-Diagnose",
        "",
        f"**Kohorte:** `{cohort['label']}`  ",
        f"**Gate-Zeilen:** {summary['n']} · **Brier:** {summary['brier'] if summary['brier'] is not None else '—'}",
    ]
    if report["errors"]:
        lines.extend(["", f"> Hinweis: Lesefehler: {', '.join(report['errors'])}."])
    lines.extend(
        [
            "",
            "## Aktion",
            _markdown_table(
                [
                    "Gruppe",
                    "n",
                    "mean p",
                    "mean y",
                    "Bias y−p",
                    "Brier",
                    "Brier-Anteil",
                ],
                [
                    [
                        row["group"],
                        row["n"],
                        row["mean_p"],
                        row["mean_y"],
                        row["bias_y_minus_p"],
                        row["brier"],
                        row["brier_share"],
                    ]
                    for row in report["breakdown"]["action"]
                ],
            ),
            "",
            "## Uhrzeit und Quelle",
            _markdown_table(
                [
                    "Gruppe",
                    "n",
                    "mean p",
                    "mean y",
                    "Bias y−p",
                    "Brier",
                    "Brier-Anteil",
                ],
                [
                    [
                        row["group"],
                        row["n"],
                        row["mean_p"],
                        row["mean_y"],
                        row["bias_y_minus_p"],
                        row["brier"],
                        row["brier_share"],
                    ]
                    for row in [
                        *report["breakdown"]["hour"],
                        report["breakdown"]["wait_zero_ct"],
                        *report["breakdown"]["source"],
                    ]
                ],
            ),
            "",
            "## Reliability-Bins",
            _markdown_table(
                ["Bin", "n", "mean p", "mean y", "Bias y−p", "Brier", "Brier-Anteil"],
                [
                    [
                        row["bin"],
                        row["n"],
                        row["mean_p"],
                        row["mean_y"],
                        row["bias_y_minus_p"],
                        row["brier"],
                        row["brier_share"],
                    ]
                    for row in report["reliability"]
                ],
            ),
            "",
            "## Cluster-Sensitivität",
            _markdown_table(
                [
                    "Zeilen",
                    "Tage",
                    "n effektiv",
                    "größter Tagescluster",
                    "Brier zeilengewichtet",
                    "Brier tagegewichtet",
                ],
                [
                    [
                        report["cluster"]["n_rows"],
                        report["cluster"]["n_days"],
                        report["cluster"]["gate_n_effective"],
                        report["cluster"]["largest_day_cluster"],
                        report["cluster"]["brier_row_weighted"],
                        report["cluster"]["brier_cluster_weighted"],
                    ]
                ],
            ),
            "",
            "## Entscheidungswahrscheinlichkeit (getrennte Definitionen)",
            _markdown_table(
                [
                    "Definition",
                    "n",
                    "mean p",
                    "mean y",
                    "Bias y−p",
                    "Brier",
                    "Brier-Anteil",
                ],
                [
                    [
                        row["group"],
                        row["n"],
                        row["mean_p"],
                        row["mean_y"],
                        row["bias_y_minus_p"],
                        row["brier"],
                        row["brier_share"],
                    ]
                    for row in report["decision_probability"]["definitions"]
                ],
            ),
            "",
            "## Zeitliches Out-of-Fold-Experiment",
        ]
    )
    oof = report["out_of_fold"]
    if oof["methods"]:
        lines.extend(
            [
                _markdown_table(
                    [
                        "Methode",
                        "n Test",
                        "Brier",
                        "Δ Brier zu Basis",
                        "95-%-KI Δ",
                        "Bias",
                        "Steigung",
                    ],
                    [
                        [
                            row["method"],
                            row["n"],
                            row["brier"],
                            row["delta_brier"],
                            row["delta_brier_ci95"],
                            row["bias"],
                            row["slope"],
                        ]
                        for row in oof["methods"]
                    ],
                ),
                "",
                "`raw` und `isotonic` bewerten die publizierte P, "
                "`platt_logistic` dieselbe entkoppelte P, die live in den "
                "Kalibrator geht. Zeilen ohne entkoppelte P (vor 0.95.0) "
                "lassen die Platt-Spalte leer statt auf die publizierte P "
                "zurückzufallen.",
                "",
                f"**Urteil:** `{oof['verdict']}`",
            ]
        )
    else:
        lines.extend(
            [
                f"Nicht auswertbar: `{oof['status']}`.",
                "",
                "**Urteil:** `scenario_inconclusive`",
            ]
        )
    return "\n".join(lines)


def diagnose_cohort(settings: Any) -> dict[str, Any]:
    """Return the active contractual cohort diagnosis without changing disk or locks."""
    ledger, errors = _ledger_readonly(settings)
    all_records = _all_records(ledger)
    if all_records:
        newest = max(all_records, key=lambda row: row["emitted_at"])
        context = normalize_gate_context(newest["context"])
    else:
        context = normalize_gate_context(None)
    key = gate_context_key(context)
    records = [row for row in all_records if row["context_key"] == key]
    total_sq = sum(row["sq"] for row in records)
    action = _breakdown(
        records,
        total_sq,
        [
            (name, [row for row in records if row["action"] == name])
            for name in _ACTIONS
        ],
    )
    hour = _breakdown(
        records,
        total_sq,
        [
            (
                label,
                [
                    row
                    for row in records
                    if lo <= (row["hour"] if row["hour"] is not None else -1) <= hi
                ],
            )
            for label, lo, hi in _HOUR_BLOCKS
        ],
    )
    wait_zero = _metric(
        [
            row
            for row in records
            if row["action"] == "wait"
            and row["saving_ct"] is not None
            and math.isclose(float(row["saving_ct"]), 0.0, abs_tol=1e-9)
        ],
        total_sq,
    )
    sources = _breakdown(
        records,
        total_sq,
        [
            (name, [row for row in records if row["source"] == name])
            for name in _SOURCES
        ],
    )

    # 0.95.0 Entkopplung: dieselben abgerechneten Zeilen, drei getrennte
    # P-Definitionen gegen dasselbe Settlement — ``raw`` (Vollpfad-Minima,
    # historische Definition), ``decoupled`` (Entscheidungspfad) und
    # ``platt_logistic`` (kalibriert). Zeilen ohne den jeweiligen Wert (vor
    # der Entkopplung) zählen in der Gruppe nicht; der Modus je Zeile steht
    # getrennt. Alte Kohorten (nur ``raw``) zeigen hier nur die raw-Zeile.
    def _decision_metric(key: str) -> dict[str, Any]:
        pseudo: list[dict[str, Any]] = []
        for row in records:
            value = row.get(key)
            if value is None and key == "decision_probability_raw":
                # Altbestand: die historische Vollpfad-P steht in ``p`` —
                # dieselbe Definition, nur ohne separates Feld.
                value = row.get("p")
            if value is None:
                continue
            pseudo.append({"p": value, "y": row["y"], "sq": (value - row["y"]) ** 2})
        return _metric(pseudo, total_sq)

    mode_counts: dict[str, int] = defaultdict(int)
    for row in records:
        mode_counts[str(row.get("decision_probability_mode") or "legacy")] += 1
    decision_probability = {
        "modes": dict(sorted(mode_counts.items())),
        "definitions": [
            {"group": "raw (Vollpfad)", **_decision_metric("decision_probability_raw")},
            {
                "group": "decoupled (Entscheidungspfad)",
                **_decision_metric("decision_probability_decoupled"),
            },
            {
                "group": "platt_logistic (kalibriert)",
                **_decision_metric("decision_probability_calibrated"),
            },
        ],
    }
    report: dict[str, Any] = {
        "generated_at": dt.datetime.now(UTC).isoformat(),
        "status": "ok" if not errors else "partial",
        "errors": errors,
        "cohort": {
            "context": context,
            "context_key": key,
            "label": " · ".join(
                str(context.get(field) or "unknown")
                for field in ("fuel", "calibration_mode", "decision_contract")
            ),
        },
        "summary": _metric(records, total_sq),
        "breakdown": {
            "action": action,
            "hour": hour,
            "wait_zero_ct": {"group": "wait · exakt 0,0 ct/L", **wait_zero},
            "source": sources,
        },
        "reliability": _reliability(records, total_sq),
        "cluster": _cluster(records),
        "out_of_fold": _oof(records),
        "decision_probability": decision_probability,
        "read_only": True,
    }
    report["markdown"] = _markdown(report)
    return report
