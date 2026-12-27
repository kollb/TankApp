"""Read-only, in-memory component ablation for the saved replay cohort.

This is deliberately separate from :mod:`app.replay_job`: a replay backfill
creates evidence in the feedback store, whereas this diagnostic only reads the
already saved evidence and historical inputs.  Its short-lived worker keeps
all status and its compact result in memory; it never creates a runtime job,
lock, cache or report file.

The worker process is nice'd and only one can run per app process.  That keeps
an on-demand reconstruction from competing with the live HTTP thread at normal
scheduler priority.  The diagnostic still needs CPU, so its UI calls it an
analysis and never presents it as an automatic model correction.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import importlib.util
import io
import json
import multiprocessing as mp
import os
import queue
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config import engine_config

UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "data-tools" / "replay_station_probability.py"
HISTORY_NAME = "history_e10.csv.gz"
MAX_SECONDS = 45 * 60
VARIANTS = (
    "baseline",
    "no_level_anchor",
    "no_level_offsets",
    "no_block_residuals",
    "no_adaptive_drift",
    "no_drift_floor",
    "point_only",
)


def _paths(settings: Any) -> dict[str, Path]:
    runtime = Path(settings.runtime)
    return {
        "store": runtime / "feedback" / "store.json",
        "history": runtime / "replay" / HISTORY_NAME,
    }


def _input_status(settings: Any) -> dict[str, Any]:
    """Only report named inputs, never NAS paths or stored price contents."""
    paths = _paths(settings)
    missing = []
    if not paths["store"].is_file():
        missing.append("gespeicherte Replay-Evidenz")
    if not paths["history"].is_file():
        missing.append("gespeicherte Replay-Historie")
    if not TOOL_PATH.is_file():  # deployment/image mismatch: do not guess.
        missing.append("Diagnosewerkzeug der App-Version")
    if missing:
        return {
            "available": False,
            "error_code": "replay_inputs_unavailable",
            "missing_inputs": missing,
        }
    return {"available": True, "missing_inputs": []}


def _tool_module():
    """Load the existing tool without making ``data-tools`` a package."""
    spec = importlib.util.spec_from_file_location(
        "station_probability_cause", TOOL_PATH
    )
    if spec is None or spec.loader is None:  # pragma: no cover - file guard above
        raise RuntimeError("Diagnosewerkzeug kann nicht geladen werden")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _archive_enriched_history(settings: Any, history_path: Path, cfg: Any):
    """Rebuild the wrapper's input in memory; its cache lives only in ``/tmp``.

    ``app.replay_job._with_archive`` needs an archive cache directory.  Giving
    it a temporary ``data`` root is intentional: production runtime/archive
    mounts remain read-only inputs from this diagnostic's perspective.
    """
    import pandas as pd

    from .replay import load_holdout
    from .replay_job import _with_archive

    try:
        store = json.loads(_paths(settings)["store"].read_text(encoding="utf-8-sig"))
        entries = [
            row
            for row in (store.get("replay") or {}).get("settlements", [])
            if isinstance(row, dict)
            and row.get("fuel") == "e10"
            and row.get("replay_origin")
        ]
        if not entries:
            raise ValueError("Keine historischen E10-Fit-Cutoffs im Replay-Ledger")
        origins = pd.to_datetime(
            [row["replay_origin"] for row in entries], utc=True, format="mixed"
        )
        if origins.isna().any():
            raise ValueError("Ungültiger historischer Fit-Cutoff im Replay-Ledger")
        live = load_holdout(history_path, fuel="e10")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ValueError("Replay-Eingaben sind nicht konsistent lesbar") from exc

    start = min(
        live.timestamp.min(),
        origins.min() - pd.Timedelta(days=int(cfg.train_days) + 2),
    )
    stop = max(live.timestamp.max(), origins.max()) + pd.Timedelta(days=2)
    with tempfile.TemporaryDirectory(prefix="tankapp-cause-") as scratch:
        # The helper reads polling/archive and writes a derived archive cache
        # only below this temporary directory.
        scratch_settings = dataclasses.replace(settings, data=Path(scratch))
        # ``prepare_archive`` normally reports cache progress for a model job.
        # This UI diagnostic retains only the aggregate result and must not
        # turn an on-demand read into noisy operational job logs.
        with contextlib.redirect_stdout(io.StringIO()):
            merged, quality = _with_archive(
                scratch_settings, live, fuel="e10", start=start, stop=stop
            )
    return merged, {
        "source": "saved_replay_history_plus_archive",
        "live_history_file": history_path.name,
        "archive_quality": quality,
    }


def _compact(report: dict[str, Any]) -> dict[str, Any]:
    """Expose only aggregate diagnostic evidence; never stations/prices/cases."""
    group_keys = (
        "all",
        "refuel_now",
        "wait",
        "emitted_local_06_11",
        "rest_horizon_0_1h",
        "rest_horizon_1_6h",
        "rest_horizon_6_12h",
        "rest_horizon_12_24h",
        "stored_p_30_40",
        "stored_p_40_50",
        "stored_p_50_60",
        "stored_p_60_70",
    )
    groups = report.get("groups") or {}
    ablations = report.get("ablations") or {}
    compact_ablations: dict[str, Any] = {}
    for name in VARIANTS:
        source_groups = (ablations.get(name) or {}).get("groups") or {}
        selected = {
            key: source_groups[key] for key in group_keys if key in source_groups
        }
        if selected:
            compact_ablations[name] = selected
    coverage = report.get("coverage") or {}
    selected_coverage = {key: coverage[key] for key in group_keys if key in coverage}
    selected_groups = {key: groups[key] for key in group_keys if key in groups}
    return {
        "run_kind": "same_source_paired_component_ablation",
        "read_only": True,
        "scope": "Gespeicherte Replay-Fälle; rekonstruiertes Fit/Draw, keine Policy- oder Gate-Änderung.",
        "selected_n": report.get("selected_n"),
        "paired_n": report.get("paired_n"),
        "coverage": selected_coverage,
        "parity": report.get("parity") or {},
        "pair": report.get("pair") or {},
        "groups": selected_groups,
        "ablations": compact_ablations,
        "interpretation": {
            "not_a_before_after_model_comparison": True,
            "reason": "Vorher und nachher sind absichtlich derselbe installierte Quellstand; gemessen wird nur das Ausschalten einzelner Komponenten auf identischen gespeicherten Fällen.",
            "coverage_rule": "Fehlende oder ungepaarte Fälle werden als Abdeckung ausgewiesen; daraus wird keine Ursachenbehauptung abgeleitet.",
        },
    }


def _run_readonly_pair(settings: Any) -> dict[str, Any]:
    """Child entry: build a same-source paired report with no output files."""
    # Do not leave __pycache__ files in a bind-mounted development checkout.
    sys.dont_write_bytecode = True
    try:
        os.nice(10)
    except (AttributeError, OSError):  # Windows/test runners do not offer nice.
        pass
    paths = _paths(settings)
    cfg = engine_config(settings)
    history_frame, history_provenance = _archive_enriched_history(
        settings, paths["history"], cfg
    )
    tool = _tool_module()
    args = type(
        "CauseArgs",
        (),
        {
            "history": paths["history"],
            "history_frame": history_frame,
            "history_provenance": history_provenance,
            "store": paths["store"],
            "config": None,
            "config_values": asdict(cfg),
            "station": [],
            "regime_ref": "auto",
            "calibration": None,
            # The cohort shown to the user is raw.  Never attach a different
            # curve silently; mismatch returns an explicit unavailable result.
            "calibration_mode": "raw",
            "variant": list(VARIANTS),
        },
    )()
    source = ROOT
    before = tool.score_cases(args, source)
    after = tool.score_cases(args, source)
    return _compact(tool.compare(before, after))


def _worker(result_queue, settings: Any) -> None:
    try:
        result_queue.put({"ok": True, "result": _run_readonly_pair(settings)})
    except Exception as exc:  # Result intentionally omits paths and traceback.
        result_queue.put(
            {
                "ok": False,
                "error_code": "causal_diagnosis_failed",
                "detail": f"{type(exc).__name__}: {str(exc)[:180]}",
            }
        )


class CausalDiagnosis:
    """One ephemeral low-priority process per app instance and runtime."""

    def __init__(self, settings: Any):
        self.settings = settings
        self._lock = threading.RLock()
        self._process = None
        self._queue = None
        self._state: dict[str, Any] = {
            "status": "ready",
            "read_only": True,
            "writes_runtime": False,
            "started_at": None,
            "finished_at": None,
            "result": None,
        }

    def _finish_if_ready(self) -> None:
        if self._state.get("status") != "running":
            return
        process = self._process
        result_queue = self._queue
        if process is None or result_queue is None:
            self._state.update(status="failed", error_code="causal_diagnosis_failed")
            return
        started = self._state.get("started_monotonic")
        if (
            isinstance(started, (int, float))
            and time.monotonic() - started > MAX_SECONDS
        ):
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
            self._state.update(
                status="failed",
                error_code="causal_diagnosis_timed_out",
                detail="Die Diagnose überschritt ihr festes Zeitbudget; der Live-Betrieb wurde nicht weiter belastet.",
                finished_at=dt.datetime.now(UTC).isoformat(),
            )
            return
        try:
            message = result_queue.get_nowait()
        except queue.Empty:
            if process.is_alive():
                return
            # A multiprocessing feeder can publish a final small result just
            # after the child exits.  Give that pipe a bounded grace period
            # rather than falsely calling a successful read-only run lost.
            try:
                message = result_queue.get(timeout=0.5)
            except queue.Empty:
                process.join(timeout=0)
                self._state.update(
                    status="failed",
                    error_code="causal_diagnosis_failed",
                    detail="Die Diagnose endete ohne auswertbares Ergebnis.",
                    finished_at=dt.datetime.now(UTC).isoformat(),
                )
                return
        process.join(timeout=5)
        if message.get("ok"):
            self._state.update(
                status="complete",
                result=message.get("result"),
                error_code=None,
                detail=None,
                finished_at=dt.datetime.now(UTC).isoformat(),
            )
        else:
            self._state.update(
                status="failed",
                error_code=message.get("error_code") or "causal_diagnosis_failed",
                detail=message.get("detail")
                or "Die Diagnose konnte nicht abgeschlossen werden.",
                finished_at=dt.datetime.now(UTC).isoformat(),
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._finish_if_ready()
            inputs = _input_status(self.settings)
            state = {
                key: value
                for key, value in self._state.items()
                if key not in {"started_monotonic"}
            }
            state["inputs"] = inputs
            return state

    def start(self) -> dict[str, Any]:
        with self._lock:
            self._finish_if_ready()
            if self._state.get("status") == "running":
                return self.status()
            inputs = _input_status(self.settings)
            if not inputs["available"]:
                self._state.update(
                    status="unavailable",
                    error_code=inputs["error_code"],
                    detail="Für den read-only Ursachenlauf fehlen gespeicherte Eingaben.",
                    result=None,
                )
                return self.status()
            context = mp.get_context("spawn")
            self._queue = context.Queue(maxsize=1)
            self._process = context.Process(
                target=_worker,
                args=(self._queue, self.settings),
                daemon=True,
                name="tankapp-causal-diagnosis",
            )
            self._process.start()
            self._state.update(
                status="running",
                error_code=None,
                detail=None,
                result=None,
                started_at=dt.datetime.now(UTC).isoformat(),
                started_monotonic=time.monotonic(),
                finished_at=None,
            )
            return self.status()


_instances: dict[str, CausalDiagnosis] = {}
_instances_lock = threading.Lock()


def _instance(settings: Any) -> CausalDiagnosis:
    # A process has one settings/runtime root; tests can create several roots.
    key = str(Path(settings.runtime).resolve())
    with _instances_lock:
        current = _instances.get(key)
        if current is None:
            current = CausalDiagnosis(settings)
            _instances[key] = current
        return current


def causal_diagnosis_status(settings: Any) -> dict[str, Any]:
    return _instance(settings).status()


def start_causal_diagnosis(settings: Any) -> dict[str, Any]:
    return _instance(settings).start()
