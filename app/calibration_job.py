"""Kalibrierungs-Job der vorläufigen Stufe (A21-B5.4, ``run_calibration``).

Der Job baut aus der vorhandenen Gate-Evidenz **einer** Kohorte das
Früh-Kalibrierungsartefakt: Isotonic-Kurve (PAVA) und Split-Conformal-Quantil
über die Ereigniswahrscheinlichkeit, zeitlich getrennt abgenommen (frühere
zwei Drittel der Tage lernen, letztes Drittel prüfen). Das Ergebnis liegt
danach im Advice-Store unter ``store["calibration"][<context_key>]`` und
öffnet die vorläufige Stufe (``calibrated_early``) — aber nur, wenn die
gemessene PICP die Zielabdeckung (≥ 90 %) hält und der Isotonic-Schritt den
Brier auf dem Holdout nicht verschlechtert.

Bewusst **kein** stiller Selbstlauf: Der Job schreibt nur, was er belegen
kann, und meldet sonst ``insufficient_evidence`` mit dem tatsächlichen ``n``.
Ein Ablehnungsgrund wird genauso gespeichert wie eine Annahme — sonst wäre
das Labor blind für „warum steht das Gate noch?“.

Aufruf aus dem Replay-Job (automatisch ab ``n ≥ 30``) oder aus dem Worker.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from engine.conformal import CONFORMAL_TARGET_COVERAGE, assess_early

from .feedback import (
    EARLY_CALIBRATION_EVIDENCE_CONTRACT,
    advice_gate_rows,
    locked_store,
    store_early_calibration,
)
from .gate_context import (
    GATE_EARLY_MIN_N,
    GATE_FULL_MIN_N,
    gate_stage,
    gate_stage_label,
)

UTC = dt.timezone.utc


def _active_cohort_key(rows: list[dict[str, Any]]) -> str | None:
    """Kohorte mit der meisten Gate-Evidenz (deterministisch bei Gleichstand).

    Der Job soll ohne Zusatzwissen das öffnen, was gerade am nächsten an der
    Freigabe ist. Gleichstand wird alphabetisch aufgelöst — nie zufällig.
    """
    counts: dict[str, int] = {}
    for row in rows:
        key = row.get("context_key")
        if key:
            counts[key] = counts.get(key, 0) + 1
    if not counts:
        return None
    return min(counts, key=lambda key: (-counts[key], key))


def _early_cohort_keys(rows: list[dict[str, Any]]) -> list[str]:
    """Kohorten mit genug Evidenz und vollständiger Herkunft."""
    from .feedback import gate_provenance_complete

    counts: dict[str, int] = {}
    contexts: dict[str, Any] = {}
    for row in rows:
        key = row.get("context_key")
        if key:
            counts[key] = counts.get(key, 0) + 1
            contexts[key] = row.get("context")
    return sorted(
        key
        for key, count in counts.items()
        if count >= GATE_EARLY_MIN_N and gate_provenance_complete(contexts[key])
    )


def run_calibration(
    settings,
    *,
    context_key: str | None = None,
    progress: Any = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """Früh-Kalibrierung bauen (und bei Erfolg die vorläufige Stufe öffnen).

    Rückgabe ist absichtlich selbsterklärend: ``status`` sagt, was passiert
    ist (``accepted_early``/``rejected_validation``/``insufficient_evidence``/
    ``not_applicable``), ``gate_n``/``gate_stage`` den Stand danach. Ein
    abgelehntes Artefakt bleibt im Store, damit das Labor den Grund zeigt.
    """
    now = now or dt.datetime.now(UTC)
    from .feedback import load_store

    try:
        store = load_store(settings)
    except Exception as exc:  # ein defekter Store ist ein Job-Fehler, kein Urteil
        return {
            "status": "store_unavailable",
            "error": f"{type(exc).__name__}: {exc}",
            "context_key": context_key,
        }

    rows = advice_gate_rows(store)
    key = context_key or _active_cohort_key(rows)
    if context_key is None:
        # Jede belegte Kohorte bekommt ihr eigenes Artefakt. Vorher baute der
        # Job nur das der größten: Nach dem Wechsel ``raw`` → ``pit_24h`` blieb
        # die neue Kohorte ohne Artefakt, bis sie die alte überholt hatte.
        others = [
            run_calibration(settings, context_key=other, now=now)
            for other in _early_cohort_keys(rows)
            if other != key
        ]
        result = (
            run_calibration(settings, context_key=key, progress=progress, now=now)
            if key is not None
            else None
        )
        if result is not None:
            result["cohorts"] = [
                {
                    "context_key": entry.get("context_key"),
                    "status": entry.get("status"),
                    "gate_n": entry.get("gate_n"),
                }
                for entry in [result, *others]
            ]
            return result
    if key is None:
        return {
            "status": "not_applicable",
            "detail": "keine Gate-Zeilen im Ledger",
            "context_key": None,
            "gate_n": 0,
        }
    cohort = [row for row in rows if row.get("context_key") == key]
    gate_n = len(cohort)
    if progress:
        progress.phase("calibration", total=1, message="Früh-Kalibrierung prüfen")
        progress.step(0, label=f"n={gate_n} in der Kohorte")

    if gate_n < GATE_EARLY_MIN_N:
        return {
            "status": "insufficient_evidence",
            "detail": f"n={gate_n} < {GATE_EARLY_MIN_N}",
            "context_key": key,
            "gate_n": gate_n,
            "gate_stage": gate_stage(gate_n),
        }

    p = [row["p"] for row in cohort]
    y = [row["outcome"] for row in cohort]
    # Tagesstempel als Splitgrenze: Die Prüfmenge muss **später** liegen als
    # die Lernmenge, sonst ist die Abnahme keine Abnahme.
    days = [str(row.get("day") or row.get("emitted_at") or "") for row in cohort]
    artifact = assess_early(
        p,
        y,
        days,
        target_coverage=CONFORMAL_TARGET_COVERAGE,
        early_min_n=GATE_EARLY_MIN_N,
    )
    artifact.update(
        {
            "context_key": key,
            "evidence_contract": EARLY_CALIBRATION_EVIDENCE_CONTRACT,
            "source": "replay"
            if any(row.get("source") == "replay" for row in cohort)
            else "live",
            "gate_n": gate_n,
            "gate_n_live": sum(1 for row in cohort if row.get("source") != "replay"),
            "gate_n_replay": sum(1 for row in cohort if row.get("source") == "replay"),
            "gate_min_early": GATE_EARLY_MIN_N,
            "gate_min_full": GATE_FULL_MIN_N,
            "built_at": now.isoformat(),
            "method": "isotonic_pava+split_conformal_event_level",
            "target_coverage": CONFORMAL_TARGET_COVERAGE,
        }
    )
    with locked_store(settings) as store_locked:
        entries = store_locked.setdefault("calibration", {})
        entries[key] = artifact
        store_locked["calibration"] = entries

    stage = gate_stage(
        gate_n,
        calibrated_early=artifact.get("status") == "accepted_early",
    )
    if progress:
        progress.step(1, label=f"{artifact['status']} · n={gate_n}")
    return {
        **artifact,
        "gate_stage": stage,
        "gate_stage_label": gate_stage_label(stage, gate_n),
    }


def calibrated_early(settings, context_key: str | None) -> dict[str, Any] | None:
    """Gespeichertes Früh-Artefakt einer Kohorte (nur lesend)."""
    from .feedback import load_store

    try:
        store = load_store(settings)
    except Exception:
        return None
    return store_early_calibration(store, context_key)


def latest_calibration_at(settings) -> str | None:
    """Jüngster ``built_at``-Stempel aller Kohorten-Artefakte (nur lesend)."""
    from .feedback import load_store

    entries = load_store(settings).get("calibration")
    if not isinstance(entries, dict):
        return None
    return max(
        (
            str(entry["built_at"])
            for entry in entries.values()
            if isinstance(entry, dict) and entry.get("built_at")
        ),
        default=None,
    )
