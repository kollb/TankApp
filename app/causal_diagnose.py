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
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from functools import partial
import hashlib
import importlib.util
import io
import json
import math
import multiprocessing as mp
import os
import queue
import shutil
import signal
import sys
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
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
# The on-demand diagnosis is intentionally gentler than the scheduled model
# job: it shares a live NAS with HTTP traffic, yet can still use more than one
# core for independent station/cutoff fits.  The cgroup-aware worker resolver
# below supplies the first bound; this second bound prevents a diagnostic from
# multiplying its in-memory replay history across a large host.
MAX_CAUSAL_WORKERS = 4
_PARALLEL_SCORE_STATE: dict[str, Any] = {}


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


def _cached_archive_key(metas: dict, fuel: str) -> str:
    """The same cache key as ``history.prepare_archive``, without a write."""
    stations = {uid: meta for (_city, uid), meta in metas.items()}
    encoded = json.dumps([stations, (fuel,)], sort_keys=True).encode()
    return hashlib.sha256(encoded).hexdigest()[:20]


def _copy_cached_archive(
    settings: Any,
    scratch_settings: Any,
    *,
    live: Any,
    start: Any,
    stop: Any,
    cfg: Any,
    fuel: str,
) -> tuple[bool, dict[str, Any]]:
    """Copy only a *complete existing* archive cache into the temp workspace.

    The normal replay is allowed to populate ``runtime/archive-cache``.  A
    diagnosis is not: a cold cache previously made this ostensibly read-only
    request convert raw national archive files in ``/tmp`` for up to 45
    minutes.  We therefore use the durable cache as an input snapshot only.
    If it is not complete for this range, scoring proceeds from the saved
    replay history and reports that limited provenance instead of rebuilding.
    """
    import datetime as date_time

    import pandas as pd

    from .data import metadata
    from .history import date_files

    try:
        # ``prepare_archive`` includes full station metadata in its cache key.
        # That metadata contains road-distance fields.  Reuse a snapshot of
        # the production road cache first, otherwise a scratch-only fallback
        # (air instead of cached road distance) could derive a different key
        # and falsely miss the already prepared replay archive cache.
        road_source = settings.runtime / "road_route_cache.json"
        road_target = scratch_settings.runtime / "road_route_cache.json"
        if road_source.is_file():
            road_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(road_source, road_target)
        # Metadata may refresh a missing road-distance cache in the background.
        # Point that cache at the temporary data root as well; production
        # runtime remains an input even while deriving the cache fingerprint.
        metas, metadata_error = metadata(scratch_settings)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return False, {"status": "metadata_unavailable", "detail": type(exc).__name__}
    if metadata_error or not metas:
        return False, {
            "status": "metadata_unavailable",
            "detail": metadata_error or "no_stations",
        }

    start_day = start.date()
    stop_day = stop.date()
    # Mirror ``archive_polls`` exactly: the archive is only relevant before a
    # station's first live observation, never for the whole replay range.
    boundary = (
        live.groupby(live["station_id"].astype(str), sort=False)["timestamp"]
        .min()
        .to_dict()
    )
    window_stop = pd.Timestamp(stop_day, tz=cfg.timezone).tz_convert("UTC")
    ends = {
        uid: min(boundary.get(uid, window_stop), window_stop) for _city, uid in metas
    }
    if not ends:
        return False, {"status": "metadata_unavailable", "detail": "no_stations"}
    latest = max(ends.values())
    archive_stop = min(
        stop_day, latest.tz_convert(cfg.timezone).date() + date_time.timedelta(days=1)
    )
    if archive_stop <= start_day:
        return True, {"status": "not_needed", "cached_days": 0}

    source_dir = settings.runtime / "archive-cache" / _cached_archive_key(metas, fuel)
    raw_days = date_files(settings.archive, "prices")
    needed: list[tuple[Any, Path, Path]] = []
    day = start_day
    while day < archive_stop:
        raw = raw_days.get(day)
        if raw is not None:
            destination = source_dir / f"{day}.csv.gz"
            manifest = source_dir / f"{day}.json"
            try:
                stat = raw.stat()
                saved = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                return False, {"status": "incomplete", "cached_days": len(needed)}
            signature = [str(raw.resolve()), stat.st_size, stat.st_mtime_ns, 1]
            if not destination.is_file() or saved.get("signature") != signature:
                return False, {"status": "incomplete", "cached_days": len(needed)}
            needed.append((day, destination, manifest))
        day += date_time.timedelta(days=1)

    destination_dir = scratch_settings.runtime / "archive-cache" / source_dir.name
    try:
        destination_dir.mkdir(parents=True, exist_ok=True)
        # ``copyfile`` is deliberately used rather than links: the production
        # cache is an input, so even its link count must not be changed.
        for day, cached, manifest in needed:
            shutil.copyfile(cached, destination_dir / f"{day}.csv.gz")
            shutil.copyfile(manifest, destination_dir / f"{day}.json")
    except OSError as exc:
        return False, {"status": "copy_failed", "detail": type(exc).__name__}
    return True, {"status": "reused", "cached_days": len(needed)}


def _archive_enriched_history(
    settings: Any, history_path: Path, cfg: Any, progress=None
):
    """Read the saved history and opportunistically reuse a finished cache.

    No cold archive conversion is ever started from this UI diagnosis.  A
    complete cache is copied into a temporary directory and processed there;
    without one, the saved replay export remains a valid but explicitly
    narrower input.  That keeps this request bounded and genuinely read-only.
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
    if callable(progress):
        progress("archive", 0, None, "Vorhandenen Replay-Archivcache prüfen")
    with tempfile.TemporaryDirectory(prefix="tankapp-cause-") as scratch:
        scratch_settings = dataclasses.replace(settings, data=Path(scratch))
        reusable, cache = _copy_cached_archive(
            settings,
            scratch_settings,
            live=live,
            start=start,
            stop=stop,
            cfg=cfg,
            fuel="e10",
        )
        if reusable:
            # ``prepare_archive`` only reads the copied cache.  It cannot
            # convert a raw day because completeness was verified above.
            with contextlib.redirect_stdout(io.StringIO()):
                merged, quality = _with_archive(
                    scratch_settings, live, fuel="e10", start=start, stop=stop
                )
            source = "saved_replay_history_plus_cached_archive"
        else:
            merged = live
            quality = {"skipped": "cold_or_incomplete_cache", **cache}
            source = "saved_replay_history_only"
    if callable(progress):
        progress("archive", 1, 1, "Replay-Historie bereit")
    return merged, {
        "source": source,
        "live_history_file": history_path.name,
        "archive_quality": quality,
    }


def _unpaired_reason_summary(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Public, aggregate-only reason codes for incomplete reconstruction."""
    labels = {
        "insufficient_training": "historische Trainingsabdeckung fehlt",
        "missing_station": "Station fehlt in der gespeicherten Historie",
        "missing_before_cutoff": "kein Preis vor dem gespeicherten Fit-Cutoff",
        "missing_cutoff": "gespeicherter Fit-Cutoff oder Fall fehlt",
        "other": "Rekonstruktion unvollständig",
    }
    counts: dict[str, int] = {}
    for pair in report.get("cases") or []:
        if not isinstance(pair, dict) or ("before" not in pair and "after" not in pair):
            continue
        before = pair.get("before") or {}
        after = pair.get("after") or {}
        if before.get("p") is not None and after.get("p") is not None:
            continue
        error = str(after.get("error") or before.get("error") or "")
        if "Unzureichende Trainingsabdeckung" in error:
            code = "insufficient_training"
        elif "Station fehlt vollständig" in error:
            code = "missing_station"
        elif "keine Stationsmeldung vor dem Fit-Cutoff" in error:
            code = "missing_before_cutoff"
        elif "Replay-ID oder Fit-Cutoff fehlt" in error:
            code = "missing_cutoff"
        else:
            code = "other"
        counts[code] = counts.get(code, 0) + 1
    return [
        {"code": code, "label": labels[code], "count": count}
        for code, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def _ablation_coverage(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Count whether each component received a score, without exposing cases.

    A fully paired baseline is not enough for an ablation conclusion: every
    advertised component must also have a probability on those identical
    baseline pairs.  This reports that second coverage dimension explicitly,
    so a missing Brier score is diagnosable rather than looking like a model
    result.
    """
    labels = {
        "source_not_instrumented": "Ablation am installierten Modellpfad nicht verfügbar",
        "score_failed": "Komponenten-Score nicht rekonstruierbar",
        "brier_aggregation_missing": "Komponenten-Brier konnte nicht aggregiert werden",
    }
    ablations = report.get("ablations") or {}
    output: dict[str, dict[str, Any]] = {}
    for name in VARIANTS:
        if name == "baseline":
            continue
        eligible = 0
        scored = 0
        reasons: dict[str, int] = {}
        for pair in report.get("cases") or []:
            if not isinstance(pair, dict):
                continue
            before = pair.get("before") or {}
            after = pair.get("after") or {}
            if before.get("p") is None or after.get("p") is None:
                continue
            eligible += 1
            before_variant = (before.get("variants") or {}).get(name) or {}
            after_variant = (after.get("variants") or {}).get(name) or {}
            if (
                before_variant.get("p") is not None
                and after_variant.get("p") is not None
            ):
                scored += 1
                continue
            error = str(after_variant.get("error") or before_variant.get("error") or "")
            code = (
                "source_not_instrumented"
                if "Ablation im Quellbaum nicht verfügbar" in error
                else "score_failed"
            )
            reasons[code] = reasons.get(code, 0) + 1
        summary = (
            ((ablations.get(name) or {}).get("groups") or {}).get("all") or {}
        ).get("after") or {}
        brier = summary.get("brier")
        brier_available = isinstance(brier, (int, float)) and math.isfinite(brier)
        if eligible == scored and not brier_available:
            reasons["brier_aggregation_missing"] = 1
        output[name] = {
            "eligible_n": eligible,
            "scored_n": scored,
            "unscored_n": eligible - scored,
            "brier_available": brier_available,
            "reasons": [
                {"code": code, "label": labels[code], "count": count}
                for code, count in sorted(
                    reasons.items(), key=lambda item: (-item[1], item[0])
                )
            ],
        }
    return output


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
            # Keep the ``groups`` envelope: the frontend contract reads
            # ``payload.groups.all.after.brier``.  Flattening it here made a
            # fully aggregated component Brier invisible to the UI, which
            # then reported "brier not aggregated" despite complete scores.
            compact_ablations[name] = {"groups": selected}
    coverage = report.get("coverage") or {}
    selected_coverage = {key: coverage[key] for key in group_keys if key in coverage}
    selected_groups = {key: groups[key] for key in group_keys if key in groups}
    provenance = report.get("provenance") or {}
    execution = provenance.get("execution") or (provenance.get("after") or {}).get(
        "execution"
    )
    return {
        "run_kind": "same_source_paired_component_ablation",
        "read_only": True,
        "scope": "Gespeicherte Replay-Fälle; rekonstruiertes Fit/Draw, keine Policy- oder Gate-Änderung.",
        "selected_n": report.get("selected_n"),
        "paired_n": report.get("paired_n"),
        "coverage": selected_coverage,
        "coverage_reasons": _unpaired_reason_summary(report),
        "parity": report.get("parity") or {},
        "pair": report.get("pair") or {},
        "groups": selected_groups,
        "ablations": compact_ablations,
        "ablation_coverage": _ablation_coverage(report),
        "execution": execution
        if isinstance(execution, dict)
        else {"mode": "unknown", "workers": None, "groups_total": None},
        "interpretation": {
            "not_a_before_after_model_comparison": True,
            "reason": "Vorher und nachher sind absichtlich derselbe installierte Quellstand; gemessen wird nur das Ausschalten einzelner Komponenten auf identischen gespeicherten Fällen.",
            "coverage_rule": "Fehlende oder ungepaarte Fälle werden als Abdeckung ausgewiesen; daraus wird keine Ursachenbehauptung abgeleitet.",
        },
    }


def _parallel_score_initializer(
    config_values: dict[str, Any],
    frames: dict[str, Any],
    quality: dict[str, Any],
    variants: list[str],
    calibration: dict[str, Any] | None,
) -> None:
    """Load one isolated scoring context for a read-only subprocess."""
    # Each process owns one NumPy/BLAS lane.  Without this cap, four process
    # workers could silently become dozens of competing BLAS threads.
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    tool = _tool_module()
    tree = tool.load_tree(ROOT)
    _PARALLEL_SCORE_STATE.clear()
    _PARALLEL_SCORE_STATE.update(
        tool=tool,
        tree=tree,
        cfg=tree["Config"](**config_values),
        frames=frames,
        quality=quality,
        variants=variants,
        calibration=calibration,
    )


def _parallel_score_task(
    task: tuple[int, str, str, list[Any]],
) -> tuple[int, list[Any], dict[str, Any]]:
    """Score one independent station/cutoff group in a child process."""
    position, station, cutoff, cases = task
    state = _PARALLEL_SCORE_STATE
    notes: dict[str, Any] = {}
    try:
        state["tool"].score_group(
            cases,
            station=station,
            cutoff=cutoff,
            cfg=state["cfg"],
            frames={station: state["frames"][station]},
            quality=state["quality"],
            variants=state["variants"],
            tree=state["tree"],
            notes=notes,
            calibration=state["calibration"],
        )
    except ValueError as exc:
        for _, result, _snapshot in cases:
            result.update(cutoff=cutoff, error=str(exc))
    return position, cases, notes


def _score_group_serial(
    *,
    station: str,
    cutoff: str,
    cases: list[Any],
    cfg: Any,
    frames: dict[str, Any],
    quality: dict[str, Any],
    variants: list[str],
    tree: dict[str, Any],
    notes: dict[str, Any],
    calibration: dict[str, Any] | None,
) -> None:
    """The identical per-group operation used for serial fallback."""
    tool = _tool_module()
    try:
        tool.score_group(
            cases,
            station=station,
            cutoff=cutoff,
            cfg=cfg,
            frames=frames,
            quality=quality,
            variants=variants,
            tree=tree,
            notes=notes,
            calibration=calibration,
        )
    except ValueError as exc:
        for _, result, _snapshot in cases:
            result.update(cutoff=cutoff, error=str(exc))


def _emit_score_progress(progress, completed: int, total: int, message: str) -> None:
    """Keep bounded UI updates at about five-percent intervals."""
    if not callable(progress):
        return
    if (
        completed == 0
        or completed == total
        or completed * 20 // total > (completed - 1) * 20 // total
    ):
        progress("score", completed, total, message)


def _score_groups_parallel(
    *,
    grouped_cases: list[tuple[tuple[str, str], list[Any]]],
    cfg: Any,
    frames: dict[str, Any],
    quality: dict[str, Any],
    variants: list[str],
    tree: dict[str, Any],
    notes: dict[str, Any],
    calibration: dict[str, Any] | None,
    progress=None,
    workers: int = 1,
) -> dict[str, Any]:
    """Use bounded process parallelism for independent fit-cutoff groups.

    Results are copied back in their original group order, so paired reporting
    is deterministic even though progress follows actual completion order.
    Infrastructure/pickling failures finish untouched groups serially; scoring
    failures retain their existing case-level error contract.
    """
    total = len(grouped_cases)
    workers = min(max(1, int(workers)), total, MAX_CAUSAL_WORKERS)
    serial_message = "Modellpfade und Komponenten werden seriell berechnet"

    def serial_groups(positions: list[int], *, message: str) -> None:
        completed = total - len(positions)
        for position in positions:
            (station, cutoff), cases = grouped_cases[position]
            _score_group_serial(
                station=station,
                cutoff=cutoff,
                cases=cases,
                cfg=cfg,
                frames=frames,
                quality=quality,
                variants=variants,
                tree=tree,
                notes=notes,
                calibration=calibration,
            )
            completed += 1
            _emit_score_progress(progress, completed, total, message)

    if workers <= 1:
        serial_groups(list(range(total)), message=serial_message)
        return {"mode": "serial", "workers": 1}

    message = f"Mehrkern: {workers} Prozesse berechnen unabhängige Fit-Gruppen"
    _emit_score_progress(progress, 0, total, message)
    completed_positions: set[int] = set()
    try:
        # Spawn is intentional: the outer diagnosis has already handed progress
        # to a multiprocessing queue, so forking its helper thread is unsafe.
        # Each worker receives the read-only frame once at startup, never per
        # group; no runtime file, lock, cache or store is written.
        context = mp.get_context("spawn")
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=context,
            initializer=_parallel_score_initializer,
            initargs=(asdict(cfg), frames, quality, variants, calibration),
        ) as pool:
            futures = {
                pool.submit(
                    _parallel_score_task, (position, station, cutoff, cases)
                ): position
                for position, ((station, cutoff), cases) in enumerate(grouped_cases)
            }
            for future in as_completed(futures):
                position, updated_cases, group_notes = future.result()
                original_cases = grouped_cases[position][1]
                for (_, original, _), (_, updated, _) in zip(
                    original_cases, updated_cases, strict=True
                ):
                    original.update(updated)
                notes.update(group_notes)
                completed_positions.add(position)
                _emit_score_progress(progress, len(completed_positions), total, message)
        return {"mode": "parallel", "workers": workers}
    except (BrokenProcessPool, EOFError, OSError, RuntimeError, TypeError):
        # A constrained NAS can reject child processes or a large dataframe
        # transfer.  Preserve the read-only result contract instead of failing
        # the whole diagnosis or presenting partial Brier values as complete.
        missing = [
            position for position in range(total) if position not in completed_positions
        ]
        fallback_message = "Mehrkern nicht verfügbar; verbleibende Fit-Gruppen werden seriell berechnet"
        _emit_score_progress(
            progress, len(completed_positions), total, fallback_message
        )
        serial_groups(missing, message=fallback_message)
        return {"mode": "serial_fallback", "workers": 1}


def _causal_worker_count(settings: Any) -> int:
    """Respect configured/cgroup CPU limits while reserving room for the NAS."""
    try:
        from .model_jobs import resolve_workers

        requested = getattr(settings, "model_workers", 0) or None
        return min(MAX_CAUSAL_WORKERS, max(1, resolve_workers(requested)))
    except (ImportError, OSError, ValueError):
        return 1


def _run_readonly_pair(settings: Any, progress=None) -> dict[str, Any]:
    """Child entry: build a same-source paired report with no output files."""
    # Do not leave __pycache__ files in a bind-mounted development checkout.
    sys.dont_write_bytecode = True
    try:
        os.nice(10)
    except (AttributeError, OSError):  # Windows/test runners do not offer nice.
        pass
    paths = _paths(settings)
    cfg = engine_config(settings)
    if callable(progress):
        progress("inputs", 0, None, "Gespeicherte Replay-Eingaben werden gelesen")
    history_frame, history_provenance = _archive_enriched_history(
        settings, paths["history"], cfg, progress=progress
    )
    tool = _tool_module()
    args = SimpleNamespace(
        history=paths["history"],
        history_frame=history_frame,
        history_provenance=history_provenance,
        store=paths["store"],
        config=None,
        config_values=asdict(cfg),
        station=[],
        regime_ref="auto",
        calibration=None,
        progress=progress,
        # The cohort shown to the user is raw.  Never attach a different curve
        # silently; mismatch returns an explicit unavailable result.
        calibration_mode="raw",
        variant=list(VARIANTS),
        # The tool invokes this in the isolated low-priority diagnosis child.
        # It is never part of the command-line or production replay path.
        group_runner=partial(
            _score_groups_parallel,
            workers=_causal_worker_count(settings),
        ),
    )
    if callable(progress):
        progress("score", 0, None, "Gespeicherte Fälle werden gruppiert")
    report = tool.score_cases(args, ROOT)
    if callable(progress):
        progress("compare", 0, 1, "Identische Komponentenpaare werden zusammengefasst")
    # This is intentionally a same-source comparison.  Reconstructing the
    # exact same code tree a second time doubled NAS CPU time without adding
    # any evidence; ``compare`` is read-only and does not mutate its reports.
    result = _compact(tool.compare(report, report))
    if callable(progress):
        progress("complete", 1, 1, "Komponentenvergleich abgeschlossen")
    return result


def _terminate_worker_tree(process: Any) -> None:
    """Stop the diagnosis leader and every score subprocess on timeout.

    The child calls ``setsid`` before it starts work, so its PID is also a
    private process-group ID on POSIX.  This avoids orphaned CPU workers when
    the live-protection budget expires mid-fit.  Windows keeps the standard
    multiprocessing termination path.
    """
    try:
        pid = getattr(process, "pid", None)
        if os.name == "posix" and isinstance(pid, int) and pid > 0:
            os.killpg(pid, signal.SIGTERM)
        else:
            process.terminate()
    except (AttributeError, OSError, ProcessLookupError):
        pass
    process.join(timeout=5)
    if process.is_alive():
        try:
            pid = getattr(process, "pid", None)
            if os.name == "posix" and isinstance(pid, int) and pid > 0:
                os.killpg(pid, signal.SIGKILL)
            else:
                process.kill()
        except (AttributeError, OSError, ProcessLookupError):
            pass
        process.join(timeout=2)


def _worker(result_queue, settings: Any) -> None:
    # A private group lets the parent terminate this worker plus any parallel
    # fit children as one bounded read-only operation.  It is a no-op fallback
    # on platforms without POSIX process groups.
    if os.name == "posix":
        with contextlib.suppress(OSError):
            os.setsid()
    last_fraction: tuple[str, int | None, int | None, str] | None = None

    def progress(
        phase: str, completed: int | None, total: int | None, message: str
    ) -> None:
        """Bounded, aggregate-only worker telemetry; never block scoring."""
        nonlocal last_fraction
        marker = (phase, completed, total, message[:180])
        if marker == last_fraction:
            return
        last_fraction = marker
        try:
            result_queue.put_nowait(
                {
                    "kind": "progress",
                    "phase": phase,
                    "completed": completed,
                    "total": total,
                    "message": message[:180],
                }
            )
        except queue.Full:
            # Polling can be paused by a sleeping browser.  Progress must not
            # hold a low-priority model calculation hostage.
            pass

    try:
        result_queue.put(
            {
                "kind": "result",
                "ok": True,
                "result": _run_readonly_pair(settings, progress),
            },
            timeout=10,
        )
    except Exception as exc:  # Result intentionally omits paths and traceback.
        try:
            result_queue.put(
                {
                    "kind": "result",
                    "ok": False,
                    "error_code": "causal_diagnosis_failed",
                    "detail": f"{type(exc).__name__}: {str(exc)[:180]}",
                },
                timeout=10,
            )
        except queue.Full:
            pass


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
            "progress": {
                "phase": "ready",
                "message": "Noch nicht gestartet",
                "completed": 0,
                "total": None,
                "percent": None,
                "elapsed_seconds": 0,
                "estimated_remaining_seconds": None,
            },
        }

    def _record_progress(self, message: dict[str, Any]) -> None:
        """Store aggregate worker progress and a conservative group-based ETA."""
        now = time.monotonic()
        phase = str(message.get("phase") or "working")
        completed = message.get("completed")
        total = message.get("total")
        completed = completed if isinstance(completed, int) and completed >= 0 else None
        total = total if isinstance(total, int) and total > 0 else None
        if phase == "score" and self._state.get("score_started_monotonic") is None:
            self._state["score_started_monotonic"] = now
        started = self._state.get("started_monotonic")
        elapsed = int(max(0, now - started)) if isinstance(started, (int, float)) else 0
        percent = (
            round(completed / total * 100, 1)
            if completed is not None and total
            else None
        )
        eta = None
        score_started = self._state.get("score_started_monotonic")
        if (
            phase == "score"
            and completed is not None
            and completed > 0
            and total is not None
            and isinstance(score_started, (int, float))
        ):
            eta = int(max(0, (now - score_started) / completed * (total - completed)))
        self._state["progress"] = {
            "phase": phase,
            "message": str(message.get("message") or "Diagnose läuft")[:180],
            "completed": completed,
            "total": total,
            "percent": percent,
            "elapsed_seconds": elapsed,
            "estimated_remaining_seconds": eta,
        }

    def _finish_if_ready(self) -> None:
        if self._state.get("status") != "running":
            return
        process = self._process
        result_queue = self._queue
        if process is None or result_queue is None:
            self._state.update(status="failed", error_code="causal_diagnosis_failed")
            return

        result = None

        def accept(message: Any) -> None:
            nonlocal result
            if not isinstance(message, dict):
                return
            if message.get("kind") == "progress":
                self._record_progress(message)
            elif message.get("kind") == "result" or "ok" in message:
                result = message

        # Drain all queued progress first.  In particular, a result already
        # sent at the 45-minute boundary wins over the watchdog timeout.
        while True:
            try:
                accept(result_queue.get_nowait())
            except queue.Empty:
                break
        if result is None and not process.is_alive():
            # A multiprocessing feeder can publish its final short result just
            # after the child exits.  Give the pipe a bounded grace period.
            deadline = time.monotonic() + 0.5
            while result is None and time.monotonic() < deadline:
                try:
                    accept(
                        result_queue.get(timeout=max(0.01, deadline - time.monotonic()))
                    )
                except queue.Empty:
                    break

        if result is not None:
            process.join(timeout=5)
            if result.get("ok"):
                self._record_progress(
                    {
                        "phase": "complete",
                        "completed": 1,
                        "total": 1,
                        "message": "Komponentenvergleich abgeschlossen",
                    }
                )
                self._state.update(
                    status="complete",
                    result=result.get("result"),
                    error_code=None,
                    detail=None,
                    finished_at=dt.datetime.now(UTC).isoformat(),
                )
            else:
                self._state.update(
                    status="failed",
                    error_code=result.get("error_code") or "causal_diagnosis_failed",
                    detail=result.get("detail")
                    or "Die Diagnose konnte nicht abgeschlossen werden.",
                    finished_at=dt.datetime.now(UTC).isoformat(),
                )
            return

        started = self._state.get("started_monotonic")
        if (
            isinstance(started, (int, float))
            and time.monotonic() - started > MAX_SECONDS
        ):
            progress = self._state.get("progress") or {}
            last = str(progress.get("message") or "kein Zwischenstand")
            completed = progress.get("completed")
            total = progress.get("total")
            if isinstance(completed, int) and isinstance(total, int) and total > 0:
                last += f" ({completed} von {total} Fit-Gruppen)"
            if process.is_alive():
                _terminate_worker_tree(process)
            self._state.update(
                status="failed",
                error_code="causal_diagnosis_timed_out",
                detail=(
                    "Die Diagnose überschritt ihr festes Zeitbudget; der Live-Betrieb wurde nicht weiter belastet. "
                    f"Letzter Stand: {last}."
                ),
                finished_at=dt.datetime.now(UTC).isoformat(),
            )
            return
        if not process.is_alive():
            process.join(timeout=0)
            self._state.update(
                status="failed",
                error_code="causal_diagnosis_failed",
                detail="Die Diagnose endete ohne auswertbares Ergebnis.",
                finished_at=dt.datetime.now(UTC).isoformat(),
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._finish_if_ready()
            inputs = _input_status(self.settings)
            state = {
                key: value
                for key, value in self._state.items()
                if key not in {"started_monotonic", "score_started_monotonic"}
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
            # Progress uses a bounded, lossy queue; room remains for the final
            # result even when the browser has not polled for a few minutes.
            self._queue = context.Queue(maxsize=64)
            self._process = context.Process(
                target=_worker,
                args=(self._queue, self.settings),
                # The diagnosis process owns its bounded score subprocesses.
                # A daemon process may not create those workers at all.
                daemon=False,
                name="tankapp-causal-diagnosis",
            )
            self._process.start()
            self._state.update(
                status="running",
                error_code=None,
                detail=None,
                result=None,
                progress={
                    "phase": "starting",
                    "message": "Ursachenlauf wird vorbereitet",
                    "completed": 0,
                    "total": None,
                    "percent": None,
                    "elapsed_seconds": 0,
                    "estimated_remaining_seconds": None,
                },
                started_at=dt.datetime.now(UTC).isoformat(),
                started_monotonic=time.monotonic(),
                score_started_monotonic=None,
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
