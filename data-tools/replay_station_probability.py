#!/usr/bin/env python3
"""Point-in-time diagnosis of saved replay events: parity and paired ablations.

The tool keeps three questions apart in one report on **the same saved cases**:

1. **Parity** — does the reconstruction reproduce the stored probability from
   the stored anchor, window and draws, and does the stored ``y`` follow from
   the observations :mod:`app.decision_event` would settle?
2. **Diagnosis** — which component moves the simulated window minima: the
   point path (level anchor, drift, gap), the drawn level offsets, the residual
   day blocks or the adaptive level drift (raw, floor, applied)?
3. **Ablation** — the same cases with the same seed and the same draw key, but
   exactly one component switched off (:class:`engine.models.Ablation`).

Nothing here is a backfill, a policy replay or a gate update. The tool reads
the feedback store, the engine configuration and a replay export and writes
only to stdout (plus optional ``--freeze``/``--json`` paths outside
``runtime/``). Raw prices are never copied into the report.

Call (NAS, from the isolated PR test folder)::

    bash data-tools/run_station_probability_nas.sh /pfad/zum/testordner

``--pair VORHER NACHHER`` runs both source trees in separate Python processes
and compares the paired cases field by field. ``--variant`` selects the
ablations (default ``baseline``); ``--freeze`` writes the frozen case list with
its provenance, ``--frozen`` verifies that the cases did not change.

**Older source trees.** The tool also runs against a pre-instrumentation tree
(``/vorher``): missing ``Ablation``, ``minima_quantiles`` or
``window_diagnostics`` are detected and reported in
``provenance["support"]``; only ``baseline`` is then available, and the parity
section still works.
"""

import argparse
from dataclasses import asdict
import datetime as dt
import hashlib
import inspect
import json
from pathlib import Path
import runpy
import subprocess
import sys

import numpy as np
import pandas as pd

# 0.92.5 (B56): Dieselbe Kennung wie bisher (``step_adjusted``) — die
# Rampen-Angleichung an deklarierten Steuerkanten
# (``engine.models._calendar_ramp_levels``) läuft unter demselben
# Verteilungsnamen. Die Kennung ist Teil der Kohortenauswahl; sie zu
# wechseln bräche die gepaarte Messung gegen den vorherigen Baum
# (``--pair`` verlangt dieselbe Kohorte). Baumwechsel weist
# ``plan_key`` über die Code-Hashes aus (``pair.code_files_differing``),
# Artefakte invalidiert der Backtest-Cache (Schema 13).
MODEL = (
    "profile_ar2+day_pair=1+shared=1+bootstrap=default+"
    "level_anchor=adaptive+level_offsets=step_adjusted"
)
DECISION_CONTRACT = "decision-v2-sliding-60m"
#: Bin-Zuordnung der Diagnose: fest anhand des **gespeicherten** P, damit kein
#: Fall durch ein neues P die Gruppe wechselt.
P_BIN_EDGES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0000001)
P_BIN_LABELS = ("0-20", "20-40", "40-60", "60-80", "80-100")
# Strata for the specific morning/drift check.  The 1 h and 6 h edges are not
# fitted to a cohort: +1 h is the first possible drift contribution and +6 h
# is where ``engine.models._level_drift_scale`` saturates.  The groups therefore
# make the mechanism inspectable without relabelling cases after a model change.
REST_HORIZON_GROUPS = (
    (0.0, 1.0, "rest_horizon_0_1h"),
    (1.0, 6.0, "rest_horizon_1_6h"),
    (6.0, 12.0, "rest_horizon_6_12h"),
    (12.0, 24.0000001, "rest_horizon_12_24h"),
)
FROZEN_FIELDS = (
    "entry_id",
    "snapshot_id",
    "station",
    "action",
    "emitted_at",
    "window_start",
    "window_end",
    "stored_p",
    "y",
    "stored_bin",
    # Fit cutoff controls the forecast horizon strata and must be frozen just
    # like an event window.  It is saved replay metadata, not a new result.
    "cutoff",
)
#: Varianten der gepaarten Ablation. Leere Schalterliste = Produktivpfad.
VARIANTS = {
    "baseline": {},
    "point_only": {
        "block_residuals": False,
        "level_offsets": False,
        "adaptive_drift": False,
    },
    "no_level_anchor": {"level_anchor": False},
    "no_level_offsets": {"level_offsets": False},
    "no_block_residuals": {"block_residuals": False},
    "no_adaptive_drift": {"adaptive_drift": False},
    "no_drift_floor": {"drift_floor": False},
}
#: Zeitliche Metadaten, die das Ledger nicht führt. Sie stehen an jedem Fall,
#: damit „nicht rekonstruierbar“ nicht als Abwesenheit von Abweichung gilt.
STRUCTURAL_MISSING = (
    "point_in_time_export",
    "available_rows_at_decision",
    "fit_config_at_decision",
    "snapshot_block_start",
)
#: Dateien, deren Inhalt den Rechenweg bestimmt. Ihr Hash steht in der
#: Provenienz **je Quellbaum**: Zwei Bäume mit gleichem Hash können kein
#: anderes Ergebnis liefern, zwei Bäume mit verschiedenem Hash müssen es
#: nicht. Ohne diese Hashes war ein bitgleicher Vorher/Nachher-Bericht nicht
#: von „die Änderung liegt außerhalb des gerechneten Pfads" zu unterscheiden.
CODE_FILES = (
    "engine/models.py",
    "engine/probabilities.py",
    "engine/calibration.py",
    "engine/config.py",
    "engine/regimes.py",
    "engine/data.py",
    "app/pside.py",
    "app/decision_event.py",
    "app/regimes.py",
    "app/gate_context.py",
    "app/replay.py",
    "app/model_jobs.py",
    # 0.95.0 Entkopplung: Modus/Resolve der Entscheidungswahrscheinlichkeit
    # gehört zum Rechenweg der P — ohne ihn wäre ein Vorher/Nachher-Bericht
    # nicht von „Änderung liegt außerhalb des gerechneten Pfads" zu trennen.
    "app/decision_probability.py",
)
#: Kalibrierungsmodi der Kohorte (``app/gate_context.py::CALIBRATION_MODES``).
CALIBRATION_MODES = ("raw", "calibrated")
#: Horizont des Entscheidungsvertrags (``DECISION_CONTRACT``). Er bestimmt die
#: geforderte Kalibrierungskurve und den ``predict``-Aufruf — beides aus einer
#: Quelle, damit ein anderer Horizont nicht still die falsche Kurve prüft.
REPLAY_HORIZON_HOURS = 24


# ---------------------------------------------------------------------------
# Kleine Helfer
# ---------------------------------------------------------------------------


def sha256(path: Path) -> str:
    """Datei-Hash für die Provenienz — Inhalt, keine Preise im Bericht."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_commit(source: Path) -> str | None:
    """Commit des Quellbaums, falls ``.git`` vorhanden ist (NAS-Kopie: None)."""
    try:
        value = subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", "HEAD"], text=True, timeout=5
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return value or None


def code_hashes(source: Path) -> dict[str, str | None]:
    """Inhalts-Hashes der rechenweg-bestimmenden Dateien eines Quellbaums.

    ``None`` heißt „Datei im Baum nicht vorhanden" (Altbaum) — nicht „gleich".
    Damit ist ein Vorher/Nachher-Lauf prüfbar: identische Hashes **erklären**
    einen bitgleichen Bericht, verschiedene Hashes verlangen eine messbare
    Wirkung (``--require-pair-delta``).
    """
    out: dict[str, str | None] = {}
    for name in CODE_FILES:
        path = source / name
        out[name] = sha256(path) if path.is_file() else None
    return out


def plan_key(plan) -> tuple:
    """Vollständiger Ablations-Schlüssel eines Plans (``None`` = kein Plan).

    Früher wurde nur ``(level_anchor, drift_floor)`` als Schlüssel benutzt.
    ``level_offsets``, ``block_residuals`` und ``adaptive_drift`` fielen damit
    aus dem Cache-Schlüssel: Die drei Varianten erbten den Baseline-Fit und
    waren **bitgleich zu ``baseline``** — der Bericht wies eine Ablation aus,
    die nie gerechnet wurde.
    """
    if plan is None:
        return (None,)
    return tuple(sorted(plan.to_dict().items()))


def stamp(raw) -> pd.Timestamp:
    """Zeitzonenbewusster UTC-Zeitstempel; fehlender Offset ist ein Fehler."""
    value = pd.Timestamp(raw)
    if pd.isna(value) or value.tzinfo is None:
        raise ValueError("Zeitstempel fehlt oder hat keinen UTC-Offset")
    return value.tz_convert("UTC")


def state(value) -> float | None:
    """JSON-sichere Kennzahl: ``NaN``/``Inf``/``None`` → ``None`` (keine Aussage)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def stored_bin(value) -> str:
    """Feste Bin-Zuordnung anhand des gespeicherten P."""
    try:
        p = float(value)
    except (TypeError, ValueError):
        return "unknown"
    for lo, hi, label in zip(P_BIN_EDGES[:-1], P_BIN_EDGES[1:], P_BIN_LABELS):
        if lo <= p < hi:
            return label
    return "unknown"


def quantile_key(level: float) -> str:
    """Stabiler Berichtsschlüssel eines Quantils: ``0,025 -> q2_5``."""
    return "q" + f"{float(level) * 100:g}".replace(".", "_")


def quantile_summary(values, levels=(0.1, 0.5, 0.9)) -> dict | None:
    """Quantile eines Messvektors; ``NaN`` zählt nicht, leer → ``None``."""
    array = np.asarray(values, dtype=float).reshape(-1)
    finite = array[np.isfinite(array)]
    if not finite.size:
        return None
    out = {quantile_key(level): state(np.quantile(finite, level)) for level in levels}
    out.update(
        mean=state(np.mean(finite)),
        min=state(np.min(finite)),
        max=state(np.max(finite)),
        n=int(finite.size),
    )
    return out


def scalar_fields(mapping) -> dict:
    """Nur JSON-fähige Skalare eines Diagnose-Wörterbuchs (keine Vektoren)."""
    if not isinstance(mapping, dict):
        return {}
    out = {}
    for key, value in mapping.items():
        if isinstance(value, (bool, int, float, str)) or value is None:
            out[key] = (
                None if isinstance(value, float) and not np.isfinite(value) else value
            )
        elif isinstance(value, (list, tuple)) and all(
            isinstance(item, (bool, int, float, str)) or item is None for item in value
        ):
            out[key] = list(value)
    return out


# ---------------------------------------------------------------------------
# Eingefrorene Fallliste
# ---------------------------------------------------------------------------


def frozen_payload(provenance: dict, cases: list[dict]) -> dict:
    """Einfrierbare Fallliste mit Provenienz (JSON, keine Rohpreise)."""
    frozen = [{field: case.get(field) for field in FROZEN_FIELDS} for case in cases]
    canonical = json.dumps(frozen, sort_keys=True, ensure_ascii=True, default=str)
    return {
        "schema_version": 2,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "case_set_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "provenance": provenance,
        "n": len(frozen),
        "bins": {
            label: sum(1 for case in frozen if case["stored_bin"] == label)
            for label in P_BIN_LABELS
        },
        "cases": frozen,
    }


def verify_frozen(current: dict, expected: dict) -> dict:
    """Vergleicht die aktuelle Fallliste mit dem eingefrorenen Stand."""
    if not isinstance(expected, dict) or "cases" not in expected:
        return {"ok": False, "reason": "Eingefrorene Fallliste unlesbar"}
    want = {json.dumps(case, sort_keys=True, default=str) for case in expected["cases"]}
    have = {json.dumps(case, sort_keys=True, default=str) for case in current["cases"]}
    missing = sorted(want - have)
    extra = sorted(have - want)
    # Die eingefrorene Datei muss zu ihrem eigenen Hash passen: Sonst wäre eine
    # nachträglich geänderte Fallliste „eingefroren“ und die Prüfung blind.
    recomputed = hashlib.sha256(
        json.dumps(
            expected["cases"], sort_keys=True, ensure_ascii=True, default=str
        ).encode("utf-8")
    ).hexdigest()
    self_consistent = recomputed == expected.get("case_set_sha256")
    ok = (
        not missing
        and not extra
        and self_consistent
        and expected.get("case_set_sha256") == current.get("case_set_sha256")
    )
    return {
        "ok": bool(ok),
        "n_expected": len(want),
        "n_current": len(have),
        "missing": [json.loads(item) for item in missing],
        "extra": [json.loads(item) for item in extra],
        "expected_sha256": expected.get("case_set_sha256"),
        "expected_recomputed_sha256": recomputed,
        "frozen_self_consistent": bool(self_consistent),
        "current_sha256": current.get("case_set_sha256"),
    }


# ---------------------------------------------------------------------------
# Fenster, Produktionsblock und Abrechnung
# ---------------------------------------------------------------------------


def window_slice(paths, index, start, end, draws):
    """Fensterminima je Draw auf dem gespeicherten ``[start, end]``-Raster.

    Gleiche Quantisierung wie die Veröffentlichung (0,0001 EUR/L). ``NaN``
    bleibt „kein gestützter Draw“, nicht 0.
    """
    columns = (index >= start) & (index <= end)
    if not columns.any():
        return None, 0
    segment = paths[:draws, columns]
    finite = np.isfinite(segment)
    minima = np.where(finite, segment, np.inf).min(axis=1)
    minima = np.where(finite.any(axis=1), np.rint(minima * 10000) / 10000, np.nan)
    return minima, int(columns.sum())


def production_selection(
    starts,
    index,
    start,
    end,
    step_minutes,
    *,
    block_minutes=120,
    block_key=None,
    timezone="Europe/Berlin",
):
    """Ordnet ein gespeichertes Fenster dem **produktiv gelesenen** Block zu.

    Die Produktion ordnet ein Fenster nicht geometrisch, sondern über seinen
    Kalenderblock zu (``app/decide.py::_today_windows`` setzt
    ``_block_start = block_key_utc(start, TZ, 120)``, ``_draws_for_window``
    sucht genau diesen Start unter den veröffentlichten Blöcken). Daraus folgen
    vier Fälle, die dieses Werkzeug getrennt ausweist:

    * ``whole_block`` — ``window_start`` ist selbst Blockstart und das Fenster
      reicht bis zum letzten Rasterpunkt des Blocks (``start + 2 h − Raster``):
      die Produktion liest die veröffentlichte Blockminima-Spalte.
    * ``origin_suffix`` — ``window_start`` liegt **im** Block, das Fenster
      endet am Blockende und der Block ist der Ursprungsblock: die Produktion
      liest das Suffix-Artefakt, inhaltlich das Minimum über
      ``[window_start, Blockende]``. Nur der Ursprungsblock hat eines
      (``app/model_jobs.py::_draws``, Budget A21-B4.2).
    * ``cut_block`` — ein angeschnittenes Fenster (``latest_by`` kürzt es) oder
      ein Suffix außerhalb des Ursprungsblocks: Die Produktion hat dafür
      **keine** Verteilungs-P (``partial_without_prefix_artifact`` bzw.
      ``partial_without_suffix_artifact``).
    * ``no_block`` — der Kalenderblock wurde nie veröffentlicht oder der
      Quellbaum kennt die Blockidentität nicht.
    """
    span = pd.Timedelta(minutes=block_minutes - step_minutes)
    if not len(starts) or block_key is None:
        return None, "no_block", None, None
    key = pd.Timestamp(block_key(start.to_pydatetime(), timezone, block_minutes))
    key = key.tz_convert("UTC") if key.tzinfo is not None else key.tz_localize("UTC")
    position = next((slot for slot, value in enumerate(starts) if value == key), None)
    if position is None:
        return None, "no_block", None, None
    block_start = starts[position]
    last = min(
        block_start + span, index[-1] if index is not None else block_start + span
    )
    if start == block_start:
        kind = "whole_block" if end == last else "cut_block"
    elif position == 0 and end == last:
        kind = "origin_suffix"
    else:
        kind = "cut_block"
    return position, kind, block_start, last


def observations_from_truth(truth, since=None):
    """``(Zeitstempel, Preis oder None, offen?)`` aus einer Truth-Reihe.

    ``NaN`` ist eine Barriere (geschlossen/ungültig), kein fehlender Punkt —
    genau die Semantik von ``app.replay._settle_observed``.
    """
    if truth is None or not len(truth):
        return []
    values = truth.loc[truth.index >= since] if since is not None else truth
    return [
        (
            when.to_pydatetime(),
            None if pd.isna(price) else float(price),
            bool(pd.notna(price)),
        )
        for when, price in values.items()
    ]


def window_coverage(event, observations, start, end) -> dict:
    """Abdeckung eines Ereignisfensters — nutzt den neuen Messhelfer, wenn da."""
    if hasattr(event, "window_diagnostics"):
        return event.window_diagnostics(observations, start, end)
    minimum = event.window_minimum(observations, start, end)
    return {
        "grid_points": None,
        "covered_points": None,
        "missing_points": None,
        "minimum": minimum,
        "note": "window_diagnostics im Quellbaum nicht verfügbar",
    }


def settlement_parity(event, row, snapshot, raw_truth, grid_truth, origin) -> dict:
    """Soll/Ist der Abrechnung getrennt nach Roh- und Rasterwahrheit.

    Beide Wahrheiten laufen durch dieselbe ``app.decision_event``-Regel (Grid,
    frischer Carry, Schließbarriere, θ = 1 ct/L, Gleichstand = halber Treffer).
    Die Rohwahrheit entspricht der Live-Abrechnung, die Rasterwahrheit dem
    Replay-Settlement (``app/replay._engine_grid_truth``).
    """
    out = {"error": None, "raw": None, "grid": None}
    try:
        anchor = row.get("anchor")
        start = stamp(row["window_start"])
        end = stamp(row["window_end"])
    except (TypeError, ValueError) as exc:
        out["error"] = f"Fenster oder Anker unlesbar: {exc}"
        return out
    if anchor is None:
        out["error"] = "Kein gültiger gespeicherter Ankerpreis"
        return out
    if row["action"] not in ("wait", "refuel_now"):
        out["error"] = f"Aktion {row['action']!r} wird hier nicht abgerechnet"
        return out
    for key, truth, since in (
        ("raw", raw_truth, start - pd.Timedelta(hours=1)),
        ("grid", grid_truth, origin),
    ):
        observations = observations_from_truth(truth, since=since)
        detail = window_coverage(event, observations, start, end)
        realized = event.realized_price(row["action"], observations, start, end)
        scored = (
            event.event_outcome(row["action"], anchor, realized, snapshot=snapshot)
            if realized is not None
            else None
        )
        if scored is None:
            out[key] = {
                "realized_price": None,
                "window": detail,
                "matches_stored": False,
                "note": "kein realisierter Preis",
            }
            continue
        outcome, _regret = scored
        credit = {"win": 1.0, "tie": 0.5, "loss": 0.0}[outcome]
        out[key] = {
            "realized_price": round(realized, 4),
            "saving_ct": round((anchor - realized) * 100.0, 4),
            "outcome": outcome,
            "credit": credit,
            "tie": outcome == "tie",
            "threshold_ct": event.THETA_CT,
            "window": detail,
            "matches_stored": abs(credit - float(row["y"])) <= 0.0001,
        }
    return out


# ---------------------------------------------------------------------------
# Ein Quellbaum
# ---------------------------------------------------------------------------


def load_tree(source: Path) -> dict:
    """Importiert den Quellbaum und meldet, welche Instrumentierung er hat."""
    sys.path.insert(0, str(source))
    from app import decision_event as event
    from app import replay as replay_module
    from app.pside import action_p_better
    from app.version import VERSION
    from engine import models as models_module
    from engine import probabilities as probabilities_module
    from engine.config import Config
    from engine.data import load_observations, normalize_observations, prepare_series

    try:  # 2-h-Kalenderblock wie ``app/decide.py`` (DST-sichere UTC-Identität)
        from engine.timeblocks import block_key_utc
    except ImportError:  # pragma: no cover - Altbaum ohne Zeitblock-Modul
        block_key_utc = None
    from engine.models import (
        align_training,
        calendar_before,
        fit,
        law_since_utc,
        predict,
    )

    def accepts(function, keyword: str) -> bool:
        try:
            return keyword in inspect.signature(function).parameters
        except (TypeError, ValueError):
            return False

    try:  # A14: bestätigte Regime-Kante je Emit-Zeitpunkt (Kohortenbezug)
        from app.gate_context import regime_ref_for
    except ImportError:  # pragma: no cover - Altbaum ohne Gate-Kontext
        regime_ref_for = None
    try:  # B2: geprüfte PIT-Kurve an ein Modell hängen (nur mit --calibration)
        from engine.models import with_calibration
    except ImportError:  # pragma: no cover - Altbaum ohne Kalibrierung
        with_calibration = None

    support = {
        "ablation": hasattr(models_module, "Ablation"),
        "fit_ablation": accepts(fit, "ablation"),
        "predict_ablation": accepts(predict, "ablation"),
        "minima_quantiles": hasattr(probabilities_module, "minima_quantiles"),
        "window_diagnostics": hasattr(event, "window_diagnostics"),
        "regime_ref": regime_ref_for is not None,
        "calibration": with_calibration is not None,
    }
    if support["ablation"]:
        plans = {
            name: models_module.Ablation.from_dict(values)
            for name, values in VARIANTS.items()
        }
    else:
        plans = {"baseline": None}
    return {
        "source": source,
        "version": VERSION,
        "event": event,
        "replay": replay_module,
        "action_p_better": action_p_better,
        "Config": Config,
        "load_observations": load_observations,
        "normalize_observations": normalize_observations,
        "prepare_series": prepare_series,
        "align_training": align_training,
        "calendar_before": calendar_before,
        "fit": fit,
        "law_since_utc": law_since_utc,
        "predict": predict,
        "probabilities": probabilities_module,
        "models": models_module,
        "with_calibration": with_calibration,
        "regime_ref_for": regime_ref_for,
        "block_key_utc": block_key_utc,
        "support": support,
        "plans": plans,
    }


def group_diagnostics(diagnostics: dict, plan) -> dict:
    """JSON-fähige Zusammenfassung der Engine-Instrumentierung einer Gruppe."""
    stages = diagnostics.get("level_stages") or {}
    draw = diagnostics.get("draw_components") or {}
    blocks = draw.get("block_residuals") or {}
    offsets = draw.get("level_offsets") or {}
    return {
        "ablation": plan.to_dict() if plan is not None else None,
        "level_stages": {
            key: quantile_summary(stages[key])
            for key in (
                "profile",
                "point_projected",
                "point_raw",
                "point",
                "q50_raw",
                "q50_final",
            )
            if key in stages
        },
        "level_shift": {
            "total": quantile_summary(stages.get("level_shift")),
            "drift": quantile_summary(stages.get("level_shift_drift")),
            "anchor": quantile_summary(stages.get("level_shift_anchor")),
            "drift_eur_per_day": state(stages.get("drift_eur_per_day")),
            "level_gap_eur": state(stages.get("level_gap_eur")),
            "adaptive_level_eur": state(stages.get("adaptive_level_eur")),
            "level_anchor": stages.get("level_anchor"),
        },
        "residual_blocks": {
            "applied": blocks.get("applied"),
            "n_blocks": blocks.get("n_blocks"),
            "n_slots": blocks.get("n_slots"),
            "share_missing": blocks.get("share_missing"),
            "quantiles_eur": blocks.get("quantiles_eur"),
        },
        "level_offsets": {
            "applied": offsets.get("applied"),
            "usable": offsets.get("usable"),
            "n_days": offsets.get("n_days"),
            "n_nonzero": offsets.get("n_nonzero"),
            "quantiles_eur": offsets.get("quantiles_eur"),
            "fence_eur": offsets.get("fence_eur"),
            "draw_weighted_median_eur": offsets.get("draw_weighted_median_eur"),
        },
        "level_drift": scalar_fields(diagnostics.get("level_drift")),
        "missingness": scalar_fields(diagnostics.get("missingness")),
        "calibration": scalar_fields(diagnostics.get("calibration")),
        "pipeline_check": scalar_fields(diagnostics.get("pipeline_check")),
    }


def load_calibration(path: Path | None, tree: dict) -> dict | None:
    """Liest eine geprüfte B2-PIT-Kurve (JSON) für ``with_calibration``.

    Ohne die Kurve ist der Replay-Pfad **immer** unkalibriert: ``fit`` liefert
    eine Hülle mit ``enabled: False``, und nur ``app/model_jobs`` hängt eine im
    Backtest abgenommene Kurve an. Ein Bericht, der die Produktions-P prüfen
    will, ohne dieselbe Kurve anzuhängen, vergleicht zwei verschiedene Modelle
    und meldet folgerichtig ``calibration.applied: false`` für jeden Fall.
    """
    if path is None:
        return None
    if tree.get("with_calibration") is None:
        raise ValueError(
            "Quellbaum kennt keine Kalibrierung (engine.models.with_calibration fehlt)."
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Kalibrierungsdatei nicht lesbar: {exc}") from None
    if not isinstance(payload, dict):
        raise ValueError("Kalibrierungsdatei muss ein JSON-Objekt sein.")
    # Akzeptiert sowohl die nackte Hülle als auch ein Modell-Artefakt.
    envelope = payload.get("calibration") if "calibration" in payload else payload
    if not isinstance(envelope, dict):
        raise ValueError("Kalibrierungsdatei enthält keine Kalibrierungs-Hülle.")
    from engine.calibration import calibration_for_hours

    if calibration_for_hours(envelope, REPLAY_HORIZON_HOURS) is None:
        raise ValueError(
            f"Kalibrierung hat keine Kurve für {REPLAY_HORIZON_HOURS} h — "
            "sie würde nichts ändern."
        )
    return envelope


def calibration_mode_for(mode: str | None, envelope: dict | None) -> str:
    """Kohortenmodus aus ``--calibration-mode`` und vorhandener Kurve.

    ``auto`` (Default) folgt der Kurve: mit Kurve ``calibrated``, ohne ``raw``.
    Eine explizit widersprüchliche Kombination ist ein Fehler — sonst würde
    die Kohorte stillschweigend eine andere Aussage prüfen als der Lauf.
    """
    value = (mode or "auto").strip().lower()
    if value == "auto":
        return "calibrated" if envelope is not None else "raw"
    if value not in CALIBRATION_MODES:
        raise ValueError(
            f"Unbekannter Kalibrierungsmodus {mode!r}; erlaubt: auto, "
            + ", ".join(CALIBRATION_MODES)
        )
    if value == "calibrated" and envelope is None:
        raise ValueError(
            "Kohorte 'calibrated' ohne --calibration: der Lauf wäre unkalibriert."
        )
    if value == "raw" and envelope is not None:
        raise ValueError(
            "Kohorte 'raw' mit --calibration: die Kohorte wäre die falsche."
        )
    return value


def calibration_provenance(envelope: dict | None, path: Path | None = None) -> dict:
    """Provenienz der angewandten Kurve (keine Rohdaten, nur Kennzahlen/Beweis)."""
    if envelope is None:
        return {"attached": False, "mode": "raw"}
    curve = (envelope.get("by_horizon") or {}).get(f"{REPLAY_HORIZON_HOURS}h") or {}
    declared = str(envelope.get("model_kind") or "").strip()
    return {
        "attached": True,
        "mode": "calibrated",
        # Die Kurve gehört zu einem Modellstand. Weicht er ab, hängt sie an
        # einem fremden Modell und ``calibration.applied`` bleibt je Fall
        # False — der Bericht muss das sagen, statt „kalibriert" zu wirken.
        "model_kind": declared or None,
        "model_kind_matches": None if not declared else declared == MODEL,
        # Datei und Inhalt: eine angehängte Kurve muss nachprüfbar sein, ohne
        # dass der Bericht Rohdaten trägt.
        "path": str(path) if path is not None else None,
        "sha256": sha256(path) if path is not None and path.is_file() else None,
        "status": envelope.get("status"),
        "method": envelope.get("method"),
        "n_pit": curve.get("n_pit"),
        "end_local": envelope.get("end_local"),
        "regime_ref": envelope.get("regime_ref"),
    }


def resolve_regime_ref(store: dict, args, cfg, tree: dict) -> dict:
    """Kohortenbezug ``regime_ref`` — ``auto`` folgt dem Ledger, prüft den Kalender.

    Der Bezug war als Literal (``2026-07-01T00:00``) fest verdrahtet. Sobald
    der Kalender eine jüngere bestätigte Kante kennt, prüft ein solcher Lauf
    eine **gemischte** Kohorte: Fälle vor und nach dem Steuerschritt liegen in
    einer Zeile, obwohl nur einer der beiden Zustände gemeint ist.

    Die Fallauswahl selbst bleibt deshalb **quellbaum-unabhängig** (sie folgt
    dem gespeicherten Vertrag — sonst wäre der Vorher/Nachher-Lauf nicht mehr
    gepaart). ``auto`` übernimmt den Bezug des jüngsten gespeicherten Falls und
    stellt ihm den aus dem **Kalender dieses Quellbaums** abgeleiteten Bezug
    gegenüber. Weichen sie ab, weist der Bericht das als
    ``regime_ref_mismatch_n`` aus — sichtbar gemachte Kontamination statt
    stiller Annahme.
    """
    stored_refs: dict[str, int] = {}
    carried: list[tuple[pd.Timestamp, str | None]] = []
    for item in (store.get("replay") or {}).get("settlements") or []:
        if not isinstance(item, dict):
            continue
        snapshot = (
            item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
        )
        context = item.get("gate_context") or snapshot.get("gate_context") or {}
        ref = context.get("regime_ref") if isinstance(context, dict) else None
        key = "null" if ref is None else str(ref)
        stored_refs[key] = stored_refs.get(key, 0) + 1
        try:
            when = stamp(snapshot.get("emitted_at") or item.get("emitted_at"))
        except (TypeError, ValueError):
            continue
        carried.append((when, ref))
    newest = max(carried, key=lambda item: item[0]) if carried else None
    raw = (args.regime_ref or "").strip()
    resolver = tree.get("regime_ref_for")
    calendar_ref = None
    scenario_pending = None
    if resolver is not None and newest is not None:
        calendar_ref, scenario_pending = resolver(
            "e10", newest[0].to_pydatetime(), cfg.regimes
        )
    if raw and raw.lower() != "auto":
        ref = raw
        source = "argument"
    elif newest is not None:
        ref = newest[1]
        source = "ledger"
    else:
        # Kein Fall im Ledger: ohne ``auto`` bleibt die Handeingabe, sonst
        # bleibt der Bezug offen (nie das Literal "auto" als Kohorte).
        ref = None if not raw or raw.lower() == "auto" else raw
        source = "unresolved"
    mismatch = 0
    if resolver is not None:
        for when, stored_ref in carried:
            derived, _pending = resolver("e10", when.to_pydatetime(), cfg.regimes)
            if derived != stored_ref:
                mismatch += 1
    return {
        "ref": ref,
        "source": source,
        "calendar_ref": calendar_ref,
        "scenario_pending": scenario_pending,
        "stored_refs": stored_refs,
        "regime_ref_mismatch_n": mismatch,
        "newest": newest[0] if newest else None,
    }


def collect_cohort(
    diagnostic: dict,
    store: dict,
    *,
    calibration_mode: str,
    regime: dict,
) -> dict:
    """Kohortenzeilen genau eines Vertrags (Kalibrierungsmodus + Regime-Bezug)."""
    rows = diagnostic["collect_rows"](
        store,
        fuel="e10",
        calibration_mode=calibration_mode,
        decision_contract=DECISION_CONTRACT,
        model_contract=MODEL,
        regime_ref=regime["ref"],
    )
    return {"rows": rows}


def score_cases(args, source: Path) -> dict:
    """Rechnet alle gewählten Fälle im Quellbaum ``source`` nach.

    The CLI supplies a JSON ``config`` and CSV ``history`` path.  The NAS GUI
    bridge may instead pass the same Config mapping and an archive-enriched
    observations frame in memory.  That alternative is intentionally
    read-only: it avoids creating a copied export merely to call this shared
    scoring implementation.
    """
    source = source.resolve()
    tree = load_tree(source)
    probabilities = tree["probabilities"]
    config_values = getattr(args, "config_values", None)
    if config_values is None:
        config_values = json.loads(args.config.read_text())
    if not isinstance(config_values, dict):
        raise ValueError("Engine-Config ist kein JSON-Objekt")
    cfg = tree["Config"](**config_values)
    variants = list(dict.fromkeys(args.variant or ["baseline"]))
    progress = getattr(args, "progress", None)
    unknown = [name for name in variants if name not in tree["plans"]]
    if unknown:
        raise ValueError(
            f"Unbekannte Variante(n) {unknown}; erlaubt: {', '.join(tree['plans'])}"
        )
    diagnostic = runpy.run_path(str(source / "data-tools/diagnose_reliability.py"))
    store = json.loads(args.store.read_text(encoding="utf-8-sig"))
    entries = {
        item.get("id"): item
        for item in (store.get("replay") or {}).get("settlements", [])
        if isinstance(item, dict) and item.get("id")
    }
    calibration_envelope = load_calibration(args.calibration, tree)
    calibration_mode = calibration_mode_for(args.calibration_mode, calibration_envelope)
    regime = resolve_regime_ref(store, args, cfg, tree)
    cohort_rows = collect_cohort(
        diagnostic,
        store,
        calibration_mode=calibration_mode,
        regime=regime,
    )
    cohort = cohort_rows["rows"]
    selected = [
        row
        for row in cohort
        if row["source"] == "replay"
        and (not args.station or row["station_id"] in args.station)
    ]
    if not selected:
        raise ValueError(
            "Keine passenden Replay-Zeilen im gespeicherten Ledger."
            + (
                f" Kohorte: Kalibrierung={calibration_mode!r},"
                f" Regime-Bezug={regime['ref']!r}"
                f" ({regime['source']})."
            )
        )
    station_ids = {row["station_id"] for row in selected if row.get("station_id")}
    history_frame = getattr(args, "history_frame", None)
    if history_frame is None:
        observations, quality = tree["load_observations"](
            [args.history], cfg, station_ids=station_ids
        )
        history_provenance = {
            "file": args.history.name,
            "sha256": sha256(args.history),
            "size_bytes": args.history.stat().st_size,
        }
    else:
        # The caller has already built the frame from existing read-only NAS
        # inputs (live replay export plus archive).  Apply the exact same
        # normalizer as CSV input, after narrowing to the frozen stations.
        if not hasattr(history_frame, "loc") or "station_id" not in history_frame:
            raise ValueError("In-memory-Replay-Historie ist ungültig")
        narrowed = history_frame.loc[
            history_frame["station_id"].astype(str).isin(station_ids)
        ].copy()
        if narrowed.empty:
            raise ValueError("Keine Daten für die gewählten Stationen gefunden.")
        observations, quality = tree["normalize_observations"](narrowed, cfg)
        supplied = getattr(args, "history_provenance", None)
        history_provenance = (
            supplied
            if isinstance(supplied, dict)
            else {"source": "in_memory_observations"}
        )
    frames = {sid: group for sid, group in observations.groupby("station_id")}
    provenance = {
        "tool": "replay_station_probability",
        "version": tree["version"],
        "commit": git_commit(source),
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source_path": str(source),
        "decision_contract": DECISION_CONTRACT,
        "model_contract": MODEL,
        "regime_ref": regime["ref"],
        "regime_ref_source": regime["source"],
        "regime_ref_calendar": regime["calendar_ref"],
        "regime_ref_mismatch_n": regime["regime_ref_mismatch_n"],
        "regime_scenario_pending": regime["scenario_pending"],
        "regime_ref_stored": regime["stored_refs"],
        "calibration_mode": calibration_mode,
        "calibration": calibration_provenance(calibration_envelope, args.calibration),
        "code": code_hashes(source),
        "variants": variants,
        "support": tree["support"],
        "seed": cfg.seed,
        "decision_draws": probabilities.DECISION_DRAWS,
        "history": history_provenance,
        "store": {
            "file": args.store.name,
            "sha256": sha256(args.store),
            "size_bytes": args.store.stat().st_size,
            "replay_settlements": len(entries),
        },
        "export_quality": quality,
        "missing_metadata": list(STRUCTURAL_MISSING),
    }
    results: list[dict] = []
    groups: dict[tuple[str, str], list[tuple[dict, dict, dict]]] = {}
    for row in selected:
        entry = entries.get(row.get("entry_id")) or {}
        snapshot = entry.get("snapshot") or {}
        anchor, anchor_source = anchor_of(snapshot, row)
        result = {
            "entry_id": row.get("entry_id"),
            "snapshot_id": row.get("snapshot_id") or snapshot.get("id"),
            "station": row["station_id"],
            "action": row["action"],
            "emitted_at": row["emitted_at"],
            "window_start": row["window_start"],
            "window_end": row["window_end"],
            "stored_p": row["p"],
            "stored_bin": stored_bin(row["p"]),
            "y": row["outcome"],
            "stored_p_realized": row.get("p_realized"),
            "stored_p_emit": row.get("p_emit"),
            "stored_settlement_contract": entry.get("settlement_contract"),
            "anchor": anchor,
            "anchor_source": anchor_source,
            "p": None,
            "variants": {},
        }
        results.append(result)
        origin = entry.get("replay_origin")
        if not origin or not row.get("entry_id"):
            result["error"] = "Gespeicherte Replay-ID oder Fit-Cutoff fehlt"
            continue
        groups.setdefault((row["station_id"], origin), []).append(
            (row, result, snapshot)
        )
    notes: dict[str, dict] = {}
    grouped_cases = list(groups.items())
    total_groups = len(grouped_cases)
    if callable(progress):
        progress(
            "score",
            0,
            total_groups,
            "Modellpfade und Komponenten werden berechnet",
        )
    # The NAS bridge supplies a process-safe runner.  The command line and
    # every other caller keep the deliberately simple serial implementation;
    # both paths mutate the same case/result shape and therefore compare
    # identically.  A runner returns execution provenance rather than a score.
    group_runner = getattr(args, "group_runner", None)
    if callable(group_runner):
        execution = group_runner(
            grouped_cases=grouped_cases,
            cfg=cfg,
            frames=frames,
            quality=quality,
            variants=variants,
            tree=tree,
            notes=notes,
            calibration=calibration_envelope,
            progress=progress,
        )
        if not isinstance(execution, dict):
            execution = {"mode": "serial", "workers": 1}
    else:
        execution = {"mode": "serial", "workers": 1}
        # Do not flood the process queue: twenty aggregate updates are enough
        # for an honest ETA while a single group can take noticeably longer.
        for position, ((station, cutoff), cases) in enumerate(grouped_cases, start=1):
            try:
                score_group(
                    cases,
                    station=station,
                    cutoff=cutoff,
                    cfg=cfg,
                    frames=frames,
                    quality=quality,
                    variants=variants,
                    tree=tree,
                    notes=notes,
                    calibration=calibration_envelope,
                )
            except ValueError as exc:
                for _, result, _snapshot in cases:
                    result.update(cutoff=cutoff, error=str(exc))
            if callable(progress) and (
                position == total_groups
                or position * 20 // total_groups > (position - 1) * 20 // total_groups
            ):
                progress(
                    "score",
                    position,
                    total_groups,
                    "Modellpfade und Komponenten werden berechnet",
                )
    provenance["execution"] = {
        "mode": str(execution.get("mode") or "serial"),
        "workers": max(1, int(execution.get("workers") or 1)),
        "groups_total": total_groups,
    }
    return {
        "cohort_n": len(cohort),
        "config": asdict(cfg),
        "selected_n": len(results),
        "variants": variants,
        "provenance": provenance,
        "groups_diagnostics": notes,
        "frozen": frozen_payload(provenance, results),
        "cases": results,
        "scope": (
            "Fixed saved replay events; reconstructed Fit/Draw, not a policy "
            "replay or gate update"
        ),
    }


def anchor_of(snapshot: dict, row: dict) -> tuple[float | None, str]:
    """Bevorzugt den vollen Ankerpreis des Snapshots, sonst den Ledger-Wert.

    Die Produktion rechnet P gegen ``snapshot['price_now']`` (voller Preis);
    das Settlement rundet ``p_emit`` auf drei Stellen. Für die Parität zählt
    der Wert, den die Entscheidung tatsächlich benutzt hat.
    """
    value = state(snapshot.get("price_now"))
    if value is not None:
        return value, "snapshot_price_now"
    value = state(row.get("p_emit"))
    if value is not None:
        return value, "settlement_p_emit_round3"
    return None, "missing"


def case_timing(result: dict, origin: pd.Timestamp, cfg) -> dict:
    """Read-only temporal geometry of one saved decision case.

    The saved action time, not a reconstructed policy decision, is the
    reference.  ``emission_to_window_start_hours`` is consequently the
    remaining horizon visible to the person at emission.  It is deliberately
    distinct from ``forecast_to_window_start_hours``: a model can be older
    than the recommendation.  The latter identifies such a mismatch without
    silently treating it as a longer decision horizon.
    """
    try:
        emitted = stamp(result["emitted_at"])
        start = stamp(result["window_start"])
        end = stamp(result["window_end"])
    except (KeyError, TypeError, ValueError) as exc:
        return {"available": False, "reason": str(exc)}
    local = emitted.tz_convert(cfg.timezone)
    emitted_hour = local.hour + local.minute / 60.0 + local.second / 3600.0
    remaining_start = (start - emitted).total_seconds() / 3600.0
    remaining_end = (end - emitted).total_seconds() / 3600.0
    forecast_start = (start - origin).total_seconds() / 3600.0
    elapsed_minutes = (end - start).total_seconds() / 60.0
    # Decision windows include both grid endpoints.  At a 5-min grid the
    # regular 2-h block thus has 115 elapsed but 120 covered minutes.
    covered_minutes = elapsed_minutes + float(cfg.step_minutes)
    return {
        "available": True,
        "timezone": cfg.timezone,
        "emitted_local_hour": round(emitted_hour, 6),
        "emission_daypart": "06_11" if 6.0 <= emitted_hour < 12.0 else "outside_06_11",
        "origin_to_emission_hours": round(
            (emitted - origin).total_seconds() / 3600.0, 6
        ),
        "emission_to_window_start_hours": round(remaining_start, 6),
        "emission_to_window_end_hours": round(remaining_end, 6),
        "forecast_to_window_start_hours": round(forecast_start, 6),
        "window_elapsed_minutes": round(elapsed_minutes, 6),
        "window_covered_minutes": round(covered_minutes, 6),
    }


def score_group(
    cases,
    *,
    station,
    cutoff,
    cfg,
    frames,
    quality,
    variants,
    tree,
    notes,
    calibration=None,
) -> None:
    """Ein (Station, Fit-Cutoff)-Block: Training, Parity und alle Varianten."""
    event = tree["event"]
    probabilities = tree["probabilities"]
    origin = stamp(cutoff)
    step = pd.Timedelta(minutes=cfg.step_minutes)
    nominal = tree["calendar_before"](origin, cfg.train_days, cfg)
    lower = max(nominal, tree["law_since_utc"](cfg).floor(step))
    history = frames.get(station)
    for _, result, _snapshot in cases:
        result.update(
            cutoff=cutoff,
            timing=case_timing(result, origin, cfg),
            training_start=lower.isoformat(),
            train_days_required=cfg.min_train_days,
            training_points_required=cfg.min_train_days * 24,
            export_first_station_timestamp=(
                history.timestamp.min().isoformat() if history is not None else None
            ),
            export_last_station_timestamp=(
                history.timestamp.max().isoformat() if history is not None else None
            ),
            training_days=0,
            training_points=0,
            training_unique_prices=0,
            training_range_ct=None,
            last_available_poll=None,
            params={
                "seed": cfg.seed,
                "bootstrap_samples": cfg.bootstrap_samples,
                "decision_draws": probabilities.DECISION_DRAWS,
                "kind": "profile_ar2",
                "day_pair": True,
                "shared_draws": True,
                "timezone": cfg.timezone,
                "price_unit": "EUR/L",
                "price_source": "replay export (Tankerkönig, Archiv + Live)",
                "fit_config": asdict(cfg),
                "dedup": {
                    "scope": "gewählte Stationen und Sorte des Exports",
                    "duplicates_removed": quality.get("duplicates_removed"),
                    "rows": quality.get("rows"),
                    "input_rows": quality.get("input_rows"),
                },
            },
            missing_metadata=list(STRUCTURAL_MISSING),
        )
    if history is None:
        raise ValueError("Station fehlt vollständig im Export")
    before = history.loc[history.timestamp < origin]
    if before.empty:
        raise ValueError("Export hat keine Stationsmeldung vor dem Fit-Cutoff")
    series_list = tree["prepare_series"](before, cfg)
    if len(series_list) != 1:
        raise ValueError(
            f"Stationsreihe nicht eindeutig: {len(series_list)} Stadt-/Stationsgruppen"
        )
    series = series_list[0]
    training = pd.date_range(lower, origin, freq=step, inclusive="left")
    aligned, _ = tree["align_training"](
        series.frame.price, training, origin, cfg, series.fuel
    )
    values = aligned.dropna()
    days = values.index.tz_convert(cfg.timezone).normalize().nunique()
    last_poll = before.timestamp.max()
    for _, result, _snapshot in cases:
        result.update(
            training_days=int(days),
            training_points=len(values),
            training_unique_prices=int(values.nunique()),
            training_range_ct=(
                round(float(values.max() - values.min()) * 100, 6)
                if not values.empty
                else None
            ),
            last_available_poll=last_poll.isoformat(),
        )
        if result["anchor_source"] == "settlement_p_emit_round3":
            result["missing_metadata"].append("snapshot_price_now")
    if days < cfg.min_train_days or len(values) < cfg.min_train_days * 24:
        raise ValueError("Unzureichende Trainingsabdeckung")

    # Abrechnung: Roh- und Rasterwahrheit aus demselben Export.
    raw_frame = frames[station]
    raw_truth = tree["replay"]._settlement_truth(raw_frame, station, fuel="e10")
    grid_truth = tree["replay"]._engine_grid_truth(
        raw_frame, station, origin, cfg, fuel="e10"
    )
    for _, result, snapshot in cases:
        result["parity"] = settlement_parity(
            event, result, snapshot, raw_truth, grid_truth, origin
        )

    fit_cache: dict[tuple, tuple] = {}
    fit_diagnostics: dict[tuple, dict] = {}
    variant_notes: dict[str, dict] = {}
    for name in variants:
        plan = tree["plans"][name]
        if name != "baseline" and plan is None:
            for _, result, _snapshot in cases:
                result["variants"][name] = {
                    "p": None,
                    "error": "Ablation im Quellbaum nicht verfügbar",
                }
            continue
        # Jeder Schalter gehört in den Schlüssel: ``level_offsets``,
        # ``block_residuals`` und ``adaptive_drift`` wirkten sonst nie, weil sie
        # den Baseline-Fit aus dem Cache erbten (bitgleich zu ``baseline``).
        key = plan_key(plan)
        if key not in fit_cache:
            diagnostics: dict = {}
            fit_kwargs = {"ablation": plan} if tree["support"]["fit_ablation"] else {}
            predict_kwargs = (
                {"ablation": plan} if tree["support"]["predict_ablation"] else {}
            )
            model = tree["fit"](series, origin, cfg, **fit_kwargs)
            if calibration is not None and tree.get("with_calibration") is not None:
                # Dieselbe Kurve wie in der Produktion; sonst vergleicht der
                # Lauf ein unkalibriertes Modell mit kalibrierten Ergebnissen.
                model = tree["with_calibration"](model, calibration)
            forecast, paths = tree["predict"](
                model,
                hours=REPLAY_HORIZON_HOURS,
                kind="profile_ar2",
                day_pair=True,
                shared_draws=True,
                return_paths=True,
                diagnostics=diagnostics,
                **predict_kwargs,
            )
            starts, block_minima = probabilities.sliding_block_minima(
                forecast.index, paths[: probabilities.DECISION_DRAWS], cfg.timezone
            )
            fit_cache[key] = (forecast, paths, starts, block_minima)
            fit_diagnostics[key] = group_diagnostics(diagnostics, plan)
        variant_notes[name] = {
            "ablation": plan.to_dict() if plan is not None else None,
            "fit_key": list(key),
            "fit": fit_diagnostics[key],
        }
        forecast, paths, starts, block_minima = fit_cache[key]
        for row, result, _snapshot in cases:
            result["variants"][name] = score_variant(
                row,
                forecast=forecast,
                paths=paths,
                starts=starts,
                block_minima=block_minima,
                anchor=result["anchor"],
                cutoff=stamp(cutoff),
                cfg=cfg,
                event=event,
                action_p_better=tree["action_p_better"],
                minima_quantiles=(
                    probabilities.minima_quantiles
                    if tree["support"]["minima_quantiles"]
                    else None
                ),
                draws=probabilities.DECISION_DRAWS,
                plan=plan,
                drift=fit_diagnostics[key].get("level_drift") or {},
                block_key=tree.get("block_key_utc"),
            )
            if name == "baseline":
                result["p"] = result["variants"][name]["p"]
                result["drift"] = result["variants"][name].get("drift")
                if result["variants"][name].get("error"):
                    result["error"] = result["variants"][name]["error"]
    notes[f"{station}|{cutoff}"] = {
        "station": station,
        "origin": origin.isoformat(),
        "training_start": lower.isoformat(),
        "training_days": int(days),
        "training_points": int(len(values)),
        "training_unique_prices": int(values.nunique()),
        "training_range_ct": state(
            (values.max() - values.min()) * 100 if not values.empty else None
        ),
        "last_available_poll": last_poll.isoformat(),
        "fits": len(fit_cache),
        "variants": variant_notes,
    }


def score_variant(
    row,
    *,
    forecast,
    paths,
    starts,
    block_minima,
    anchor,
    cutoff,
    cfg,
    event,
    action_p_better,
    minima_quantiles,
    draws,
    plan,
    drift,
    block_key=None,
) -> dict:
    """P, Minima-Verteilung und Anteil über der Schwelle für eine Variante."""
    out = {"p": None, "error": None, "minima": None, "shares": None, "drift": None}
    anchor_active = getattr(plan, "level_anchor", True)
    drift_enabled = getattr(plan, "adaptive_drift", True)
    sigma = state(drift.get("sigma_eur")) or 0.0
    out["drift"] = {
        "sigma_eur": sigma,
        "raw_eur": drift.get("raw_eur"),
        "floor_eur": drift.get("floor_eur"),
        "floor_active": drift.get("floor_active"),
        "clipped": drift.get("clipped"),
        "method": drift.get("method"),
        "enabled": bool(anchor_active and drift_enabled),
        "applied": bool(anchor_active and drift_enabled and sigma > 0.0),
    }
    try:
        if anchor is None:
            raise ValueError("Kein gültiger gespeicherter Ankerpreis")
        emitted = stamp(row["emitted_at"])
        start, end = stamp(row["window_start"]), stamp(row["window_end"])
        grid = f"{cfg.step_minutes}min"
        if not cutoff <= emitted <= start <= end:
            raise ValueError("Zeitfolge nicht auf dem Prognoseraster")
        if start != start.ceil(grid) or end != end.floor(grid):
            raise ValueError("Fenstergrenze nicht auf dem Prognoseraster")
        if end > forecast.index[-1]:
            raise ValueError("Gespeichertes Fenster außerhalb der 24-h-Prognose")
        minima, columns = window_slice(paths, forecast.index, start, end, draws)
        if minima is None or not np.isfinite(minima).any():
            raise ValueError("Keine gestützten Fenster-Minima")
        out["window"] = {
            "columns": columns,
            "minutes": (end - start).total_seconds() / 60.0,
        }
        out["p"] = action_p_better(minima[:, None].tolist(), 0, anchor, row["action"])
        out["minima"] = (
            minima_quantiles(minima)
            if minima_quantiles is not None
            else quantile_summary(
                minima, levels=(0.025, 0.1, 0.25, 0.5, 0.75, 0.9, 0.975)
            )
        )
        finite = minima[np.isfinite(minima)]
        # The sliding window is *ranked* by the median of its point-q50 values
        # (``app.decide._overlapping_windows``), while P and settlement use a
        # minimum per complete bootstrap path.  Report both objects on exactly
        # the saved window.  This is not a new score and never feeds a policy;
        # it exposes the potential rank-versus-event selection gap for each
        # fixed case.
        q50_mask = (forecast.index >= start) & (forecast.index <= end)
        q50_values = forecast.loc[q50_mask, "q50"].to_numpy(dtype=float)
        q50_values = q50_values[np.isfinite(q50_values)]
        q50_median = state(np.median(q50_values))
        q50_minimum = state(np.min(q50_values)) if q50_values.size else None
        path_min_median = state(np.median(finite))

        def ct_delta(left, right):
            if left is None or right is None:
                return None
            return round((left - right) * 100.0, 6)

        out["q50_vs_path_minimum"] = {
            "q50_points_n": int(q50_values.size),
            # This is the exact value used as ``expected_price`` for a
            # non-profile-weighted sliding window before its display rounding.
            "rank_q50_median_eur": q50_median,
            "rank_q50_median_rounded_eur": (
                round(q50_median, 3) if q50_median is not None else None
            ),
            "q50_point_minimum_eur": q50_minimum,
            "path_minimum_median_eur": path_min_median,
            "rank_q50_median_minus_path_minimum_median_ct": ct_delta(
                q50_median, path_min_median
            ),
            "q50_point_minimum_minus_path_minimum_median_ct": ct_delta(
                q50_minimum, path_min_median
            ),
        }
        shares = {
            action: float(
                np.mean(
                    [
                        event.evaluate_decision_outcome(
                            action, (anchor - value) * 100.0, event.THETA_CT
                        )
                        for value in finite
                    ]
                )
            )
            for action in ("wait", "refuel_now")
        }
        out["shares"] = {
            "share_wait": round(shares["wait"], 6),
            "share_refuel_now": round(shares["refuel_now"], 6),
            "anchor_eur": anchor,
            "threshold_ct": event.THETA_CT,
            "median_min_eur": state(np.median(finite)),
        }
        # Produktionspfad: derselbe Sliding-Block, den ``app/decide.py``
        # adressiert. Die Fensterscheibe oben ist die Gegenprobe dazu.
        position, kind, block_start, block_end = production_selection(
            starts,
            forecast.index,
            start,
            end,
            cfg.step_minutes,
            block_key=block_key,
            timezone=cfg.timezone,
        )
        production = {"kind": kind, "block": position}
        if position is None:
            production["note"] = (
                "Kalenderblock nie veröffentlicht (oder Blockidentität fehlt)"
            )
        elif kind == "cut_block":
            # Die Produktion liefert für angeschnittene Fenster bewusst keine
            # Verteilungs-P; die Fensterscheibe ist dann nur eine Gegenprobe.
            production["note"] = "Produktion hat hier keine Verteilungs-P"
        elif kind == "whole_block":
            # Ganzes Blockfenster: Die Produktion liest genau diese Spalte.
            column = np.rint(block_minima[:, position] * 10000) / 10000
            production.update(
                block_start=block_start.isoformat(),
                block_end=block_end.isoformat(),
                p=action_p_better(column[:, None].tolist(), 0, anchor, row["action"]),
                minima_match=bool(
                    np.allclose(
                        np.sort(column[np.isfinite(column)]),
                        np.sort(finite),
                        rtol=0,
                        atol=1e-9,
                    )
                ),
            )
        else:
            # Ursprungs-Suffix: Die Produktion liest das Suffix-Artefakt,
            # inhaltlich also dieselbe Fensterscheibe. ``minima_match`` ist
            # deshalb keine Prüfung, sondern die Aussage „gleiche Quelle“.
            production.update(
                block_start=block_start.isoformat(),
                block_end=block_end.isoformat(),
                p=out["p"],
                minima_match=None,
                note="Ursprungs-Suffix = Fensterscheibe ab window_start",
            )
        out["production"] = production
    except (TypeError, ValueError, KeyError) as exc:
        out["error"] = str(exc)
    return out


# ---------------------------------------------------------------------------
# Vergleich zweier Quellbäume
# ---------------------------------------------------------------------------


def compare(before, after):
    if before["cohort_n"] != after["cohort_n"] or before["config"] != after["config"]:
        raise ValueError(
            "Unterschiedliche Kohorten oder Engine-Config. Der gepaarte Lauf "
            "braucht dieselben Fälle in beiden Quellbäumen — ein geänderter "
            "Regime-Kalender oder Kalibrierungsmodus wählt eine andere Menge. "
            "Für einen Vergleich die Fallauswahl fest setzen "
            "(z. B. --regime-ref 2026-07-01T00:00)."
        )
    rows = []
    for left, right in zip(before["cases"], after["cases"], strict=True):
        fields = (
            "entry_id",
            "station",
            "action",
            "emitted_at",
            "window_start",
            "window_end",
            "stored_p",
            "y",
        )
        if any(left[key] != right[key] for key in fields) or left.get(
            "cutoff"
        ) != right.get("cutoff"):
            raise ValueError("Unterschiedliche Fälle in beiden Läufen")
        row = {key: left[key] for key in fields}
        row.update(before=left, after=right)
        rows.append(row)
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if row["before"]["p"] is None or row["after"]["p"] is None:
            continue
        for key in case_groups(row):
            groups.setdefault(key, []).append(row)
    variants = {}
    for name in before.get("variants") or []:
        if name not in (after.get("variants") or []):
            continue
        variant_groups: dict[str, list[dict]] = {}
        for row in rows:
            left = (row["before"].get("variants", {}).get(name) or {}).get("p")
            right = (row["after"].get("variants", {}).get(name) or {}).get("p")
            if left is None or right is None:
                continue
            for key in case_groups(row):
                variant_groups.setdefault(key, []).append(row)
        if variant_groups:
            variants[name] = {
                "groups": {
                    key: variant_summary(group, name)
                    for key, group in variant_groups.items()
                }
            }
    coverage_groups: dict[str, list[dict]] = {}
    for row in rows:
        for key in case_groups(row):
            coverage_groups.setdefault(key, []).append(row)
    coverage = {}
    for key, subset in coverage_groups.items():
        unpaired = [
            row
            for row in subset
            if row["before"]["p"] is None or row["after"]["p"] is None
        ]
        coverage[key] = {
            "selected_n": len(subset),
            "unpaired_n": len(unpaired),
            "unpaired_flat_observed_n": sum(
                row["after"].get("training_unique_prices") == 1 for row in unpaired
            ),
            "unpaired_variable_observed_n": sum(
                row["after"].get("training_unique_prices", 0) > 1 for row in unpaired
            ),
            "unpaired_without_training_prices_n": sum(
                not row["after"].get("training_points") for row in unpaired
            ),
        }
    code_before = (before.get("provenance") or {}).get("code") or {}
    code_after = (after.get("provenance") or {}).get("code") or {}
    differing = sorted(
        name
        for name in set(code_before) | set(code_after)
        if code_before.get(name) != code_after.get(name)
    )
    paired = [
        r for r in rows if r["before"]["p"] is not None and r["after"]["p"] is not None
    ]
    pair = {
        # Gleicher Code ⇒ gleiches Ergebnis ist zu erwarten. Verschiedener
        # Code ohne P-Unterschied heißt dagegen: Die Änderung liegt außerhalb
        # des gerechneten Pfads (oder der falsche Quellbaum wurde geladen).
        "code_identical": bool(code_before) and code_before == code_after,
        "code_files_differing": differing,
        "code_hashes_present": bool(code_before) and bool(code_after),
        "p_identical_n": sum(
            abs(r["before"]["p"] - r["after"]["p"]) <= 1e-12 for r in paired
        ),
        "p_changed_n": sum(
            abs(r["before"]["p"] - r["after"]["p"]) > 1e-12 for r in paired
        ),
    }
    return {
        "cohort_n": before["cohort_n"],
        "selected_n": len(rows),
        "paired_n": sum(
            r["before"]["p"] is not None and r["after"]["p"] is not None for r in rows
        ),
        "config": before["config"],
        "variants": before.get("variants") or [],
        "provenance": {
            "before": before.get("provenance"),
            "after": after.get("provenance"),
        },
        "groups": {key: group_summary(group) for key, group in groups.items()},
        "groups_diagnostics": {
            "before": before.get("groups_diagnostics"),
            "after": after.get("groups_diagnostics"),
        },
        "ablations": variants,
        "pair": pair,
        "parity": parity_summary(rows),
        "coverage": coverage,
        "frozen": before.get("frozen"),
        "cases": rows,
        "scope": (
            "Fixed saved replay events; reconstructed Fit/Draw, not a policy "
            "replay or gate update"
        ),
    }


def case_groups(row) -> list[str]:
    """Stable, pre-declared strata for the paired diagnosis.

    Assignment uses saved P, timestamps and replay fit cutoff only.  A changed
    model cannot move a case between a reliability, morning or remaining-horizon
    group.
    The 1 h/6 h horizon cuts map directly to the documented adaptive-drift
    activation/saturation points; they are diagnostic cuts, not new policy
    thresholds.
    """
    keys = ["all", row["action"]]
    stored_p = state(row.get("stored_p"))
    if row["action"] == "wait" and stored_p is not None and stored_p >= 0.8:
        keys.append("wait_stored_80_100")
    # The original broad bins remain in the frozen case payload.  These four
    # 10-pp groups make the reported 30–70 % reliability plateau inspectable
    # without changing its membership after reconstruction.
    if stored_p is not None and 0.3 <= stored_p < 0.7:
        lower = int(stored_p * 10) * 10
        keys.append(f"stored_p_{lower}_{lower + 10}")
    timing = (row.get("after") or {}).get("timing") or {}
    if timing.get("available"):
        if timing.get("emission_daypart") == "06_11":
            keys.append("emitted_local_06_11")
        remaining = state(timing.get("emission_to_window_start_hours"))
        if remaining is not None:
            for low, high, label in REST_HORIZON_GROUPS:
                if low <= remaining < high:
                    keys.append(label)
                    break
    return keys


def _scores(pairs: list[tuple[float, float]]) -> dict:
    errors = [value - outcome for value, outcome in pairs]
    return {
        "mean_p": sum(p for p, _ in pairs) / len(pairs),
        "bias_y_minus_p": -sum(errors) / len(pairs),
        "brier": sum(error * error for error in errors) / len(pairs),
    }


def _numeric_summary(values) -> dict | None:
    """Distribution summary for a reported structural scalar, never a score."""
    finite = [value for value in (state(item) for item in values) if value is not None]
    return quantile_summary(finite) if finite else None


def _case_structure_summary(group: list[dict]) -> dict:
    """Timing and q50/minimum geometry alongside the reliability scores.

    The timing is identical in a pair and comes from the saved case.  Spread
    values are separate for both reconstructed source trees, because a model
    change may intentionally change the gap while leaving case membership
    untouched.  All spread values are forecast-derived ct/L differences; raw
    observed prices are not copied into the report.
    """
    timings = [
        (row.get("after") or {}).get("timing") or {}
        for row in group
        if ((row.get("after") or {}).get("timing") or {}).get("available")
    ]

    def timing_values(field):
        return _numeric_summary([item.get(field) for item in timings])

    def spread_values(mode: str, field: str):
        values = []
        for row in group:
            baseline = ((row.get(mode) or {}).get("variants") or {}).get(
                "baseline"
            ) or {}
            spread = baseline.get("q50_vs_path_minimum") or {}
            values.append(spread.get(field))
        return _numeric_summary(values)

    return {
        "timing": {
            "available_n": len(timings),
            "emitted_local_hour": timing_values("emitted_local_hour"),
            "origin_to_emission_hours": timing_values("origin_to_emission_hours"),
            "emission_to_window_start_hours": timing_values(
                "emission_to_window_start_hours"
            ),
            "emission_to_window_end_hours": timing_values(
                "emission_to_window_end_hours"
            ),
            "forecast_to_window_start_hours": timing_values(
                "forecast_to_window_start_hours"
            ),
            "window_elapsed_minutes": timing_values("window_elapsed_minutes"),
            "window_covered_minutes": timing_values("window_covered_minutes"),
            "emitted_local_06_11_n": sum(
                item.get("emission_daypart") == "06_11" for item in timings
            ),
        },
        "q50_vs_path_minimum": {
            mode: {
                "available_n": sum(
                    bool(
                        (
                            ((row.get(mode) or {}).get("variants") or {}).get(
                                "baseline"
                            )
                            or {}
                        ).get("q50_vs_path_minimum")
                    )
                    for row in group
                ),
                "rank_q50_median_minus_path_minimum_median_ct": spread_values(
                    mode, "rank_q50_median_minus_path_minimum_median_ct"
                ),
                "q50_point_minimum_minus_path_minimum_median_ct": spread_values(
                    mode, "q50_point_minimum_minus_path_minimum_median_ct"
                ),
            }
            for mode in ("before", "after")
        },
    }


def group_summary(group: list[dict]) -> dict:
    summary = {
        "n": len(group),
        "flat_n": sum(r["after"]["training_unique_prices"] == 1 for r in group),
        "baseline_matches_stored_n": sum(
            abs(r["before"]["p"] - r["stored_p"]) <= 0.0001 for r in group
        ),
        "stored": _scores([(r["stored_p"], r["y"]) for r in group]),
        "before": _scores([(r["before"]["p"], r["y"]) for r in group]),
        "after": _scores([(r["after"]["p"], r["y"]) for r in group]),
        "case_structure": _case_structure_summary(group),
    }
    return summary


def _delta_summary(deltas: list[float]) -> dict:
    """Lage und Trefferzahl der P-Differenzen; leer bleibt ehrlich leer."""
    if not deltas:
        return {"n": 0}
    ordered = sorted(deltas)
    return {
        "n": len(deltas),
        "mean": sum(deltas) / len(deltas),
        "median": ordered[len(ordered) // 2],
        "min": min(deltas),
        "max": max(deltas),
        "n_nonzero": sum(abs(value) > 1e-9 for value in deltas),
    }


def variant_summary(group: list[dict], name: str) -> dict:
    deltas = [
        r["after"]["variants"][name]["p"] - r["before"]["variants"][name]["p"]
        for r in group
    ]
    return {
        "n": len(group),
        "stored": _scores([(r["stored_p"], r["y"]) for r in group]),
        "before": _scores(
            [(r["before"]["variants"][name]["p"], r["y"]) for r in group]
        ),
        "after": _scores([(r["after"]["variants"][name]["p"], r["y"]) for r in group]),
        "delta_p": _delta_summary(deltas),
        # Der eigentliche Ablationsbefund: dieselbe Quelle (``after``), nur
        # eine Komponente aus. ``delta_p`` oben vergleicht dagegen die beiden
        # Quellbäume (vorher/nachher) und ist bei zwei identischen Bäumen 0.
        "delta_vs_baseline": {
            mode: _delta_summary(
                [
                    r[mode]["variants"][name]["p"] - r[mode]["p"]
                    for r in group
                    if r[mode]["variants"][name]["p"] is not None
                    and r[mode]["p"] is not None
                ]
            )
            for mode in ("before", "after")
        },
        "drift_floor_active_n": sum(
            bool((r["after"]["variants"][name].get("drift") or {}).get("floor_active"))
            for r in group
        ),
        "share_wait_changed_n": sum(
            abs(
                (
                    (r["after"]["variants"][name].get("shares") or {}).get("share_wait")
                    or 0.0
                )
                - (
                    (r["before"]["variants"][name].get("shares") or {}).get(
                        "share_wait"
                    )
                    or 0.0
                )
            )
            > 1e-9
            for r in group
        ),
    }


def parity_summary(rows: list[dict]) -> dict:
    """Wie oft Anker, Fenster, P und ``y`` übereinstimmen — mit Gründen."""
    counts = {
        "p_matches_stored_1e4_n": 0,
        "slice_matches_production_n": 0,
        "slice_suffix_source_n": 0,
        "y_matches_raw_n": 0,
        "y_matches_grid_n": 0,
    }
    anchor_sources: dict[str, int] = {}
    kinds: dict[str, int] = {}
    reasons: dict[str, int] = {}

    def bump(mapping: dict[str, int], key: str) -> None:
        mapping[key] = mapping.get(key, 0) + 1

    for row in rows:
        after = row["after"]
        bump(anchor_sources, str(after.get("anchor_source")))
        if after.get("p") is not None and abs(after["p"] - row["stored_p"]) <= 0.0001:
            counts["p_matches_stored_1e4_n"] += 1
        elif after.get("error"):
            bump(reasons, f"kein P: {after['error']}")
        production = ((after.get("variants") or {}).get("baseline") or {}).get(
            "production"
        ) or {}
        bump(kinds, str(production.get("kind")))
        if production.get("kind") == "no_block":
            bump(reasons, "Kalenderblock nicht veröffentlicht")
        elif production.get("kind") == "cut_block":
            bump(reasons, "Produktion hat hier keine Verteilungs-P")
        elif production.get("minima_match") is None:
            # Ursprungs-Suffix: gleiche Quelle, keine unabhängige Prüfung.
            counts["slice_matches_production_n"] += 1
            counts["slice_suffix_source_n"] += 1
        elif production.get("minima_match"):
            counts["slice_matches_production_n"] += 1
        else:
            bump(reasons, "Fensterscheibe ≠ veröffentlichter Block")
        parity = after.get("parity") or {}
        for key, counter in (("raw", "y_matches_raw_n"), ("grid", "y_matches_grid_n")):
            detail = parity.get(key) or {}
            if detail.get("matches_stored"):
                counts[counter] += 1
                continue
            window = detail.get("window") or {}
            bump(
                reasons,
                f"y ≠ gespeichert ({key}): "
                f"fehlende Punkte={window.get('missing_points')}, "
                f"outcome={detail.get('outcome')}",
            )
    return {
        "n": len(rows),
        "anchor_sources": anchor_sources,
        "production_kinds": kinds,
        **counts,
        "reasons": dict(
            sorted(reasons.items(), key=lambda item: (-item[1], item[0]))[:20]
        ),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def drop_option(argv: list[str], name: str) -> list[str]:
    """Entfernt ``--name WERT`` aus einer Argumentliste (für den Kindaufruf)."""
    out = []
    skip = False
    for item in argv:
        if skip:
            skip = False
            continue
        if item == name:
            skip = True
            continue
        out.append(item)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("history", "store", "config"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    parser.add_argument("--station", action="append", default=[])
    parser.add_argument(
        "--regime-ref",
        default="auto",
        help=(
            "Kohortenbezug der letzten bestätigten Regime-Kante. 'auto' "
            "(Default) übernimmt den Bezug des jüngsten gespeicherten Falls "
            "und stellt ihn dem Kalender des Quellbaums gegenüber; ein "
            "explizites Datum pinnt die Fallauswahl (für gepaarte Läufe)."
        ),
    )
    parser.add_argument(
        "--calibration",
        type=Path,
        help=(
            "JSON mit geprüfter PIT-Kurve (B2). Ohne sie ist der Lauf "
            "unkalibriert — die Produktions-P mit angehängter Kurve wäre "
            "dann eine andere Verteilung."
        ),
    )
    parser.add_argument(
        "--calibration-mode",
        default="auto",
        help=(
            "Kohortenmodus 'raw' oder 'calibrated'; 'auto' folgt "
            "--calibration. Der Modus muss zur gespeicherten Kohorte passen."
        ),
    )
    parser.add_argument(
        "--require-pair-delta",
        action="store_true",
        help=(
            "Mit Fehlercode enden, wenn zwei verschiedene Quellbäume "
            "bitgleiche P liefern — dann wurde die Änderung nicht gemessen."
        ),
    )
    parser.add_argument(
        "--variant",
        action="append",
        default=[],
        help=f"Ablationen ({', '.join(VARIANTS)}); mehrfach erlaubt.",
    )
    parser.add_argument(
        "--freeze", type=Path, help="Fallliste mit Provenienz schreiben"
    )
    parser.add_argument("--frozen", type=Path, help="Fallliste gegen Stand prüfen")
    parser.add_argument("--json", type=Path, help="Bericht zusätzlich hier ablegen")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path)
    mode.add_argument("--pair", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    args = parser.parse_args()
    if args.source:
        try:
            result = score_cases(args, args.source.resolve())
        except ValueError as exc:  # klare Meldung statt Traceback
            raise SystemExit(str(exc)) from None
    else:
        argv = sys.argv[1:]
        pair = argv.index("--pair")
        common = drop_option(argv[:pair] + argv[pair + 3 :], "--freeze")
        reports = []
        for source in args.pair:
            done = subprocess.run(
                [sys.executable, __file__, *common, "--source", str(source)],
                text=True,
                capture_output=True,
            )
            if done.returncode != 0:
                # Klartext statt Traceback: der Kindlauf nennt den Grund
                # (unbekannte Variante, fehlende Spalte, Altbaum ohne
                # Instrumentierung) selbst.
                detail = (done.stderr or done.stdout or "").strip()
                raise SystemExit(
                    f"Lauf für {source} fehlgeschlagen "
                    f"(Exit {done.returncode}):\n{detail}"
                )
            reports.append(json.loads(done.stdout))
        try:
            result = compare(*reports)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
    if args.frozen:
        expected = json.loads(args.frozen.read_text(encoding="utf-8"))
        result["frozen_check"] = verify_frozen(
            result.get("frozen") or frozen_payload({}, []), expected
        )
    if args.freeze:
        args.freeze.parent.mkdir(parents=True, exist_ok=True)
        args.freeze.write_text(
            json.dumps(
                result.get("frozen") or frozen_payload({}, []),
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
    if args.require_pair_delta:
        pair = result.get("pair") or {}
        if pair and not pair.get("code_hashes_present"):
            raise SystemExit(
                "Paarprüfung nicht möglich: Die Provenienz trägt keine "
                "Code-Hashes (Altbaum?)."
            )
        if (
            pair
            and not pair.get("code_identical")
            and pair.get("p_changed_n") == 0
            and result.get("paired_n")
        ):
            raise SystemExit(
                "Verschiedene Quellbäume ("
                + ", ".join(pair.get("code_files_differing") or [])
                + ") liefern für alle "
                + f"{result['paired_n']} Fälle bitgleiche P — die Änderung liegt "
                "außerhalb des gerechneten Pfads oder der falsche Quellbaum wurde "
                "geladen."
            )
    text = json.dumps(
        result, ensure_ascii=False, allow_nan=False, indent=2, default=str
    )
    print(text)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(text, encoding="utf-8")
    if args.frozen and not (result.get("frozen_check") or {}).get("ok"):
        raise SystemExit("Eingefrorene Fallliste weicht ab; siehe frozen_check.")


if __name__ == "__main__":
    main()
