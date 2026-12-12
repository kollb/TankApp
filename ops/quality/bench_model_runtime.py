#!/usr/bin/env python3
"""B0: Baseline-, Paritäts- und Schwellenmessung für Paket B (Rechenpfad).

Warum: Paket B darf den teuren Rechenpfad (21-Tage-Backtest,
168-h-Prognose, PAVA, Lesepfad) nur ändern, wenn **Vorher/Nachher**
messbar belegt ist — Laufzeit, Peak-RAM und exakte Parität der Zahlen.
Dieses Werkzeug misst vier Modi auf deterministischer Synthetik (kein
Netz, keine echten Daten) und schreibt bzw. prüft Golden-Artefakte::

    # Baseline VOR der ersten Codeänderung (nur Paket B):
    python ops/quality/bench_model_runtime.py --mode pava \\
        --write-golden runtime/bench/pava-before.json

    # Nach der Änderung:
    python ops/quality/bench_model_runtime.py --mode pava \\
        --check-golden runtime/bench/pava-before.json --min-speedup 1.3

Modi:

``fold-cache``
    Kalter 21-Tage-Backtest je Station (Fold-Cache noch leer), dann
    warmer Lauf am Folgetag mit Fold-Cache, dazu ein frischer
    Referenzlauf ohne Cache am selben Folgetag. ``seconds = [kalt, warm]``,
    ``details.reused_folds``, ``details.parity_ok``. Ohne
    ``fold_cache``-Parameter im ``run_backtest`` (Baseline auf dem
    Basis-Commit) entfällt der Warm-Lauf (``seconds[1] = null``); die
    Parität wird dann über den Referenzlauf gebildet.
``pava``
    ``engine.models._isotonic_decreasing_rows`` auf genau ``(2000, 169)``,
    ``numpy.random.default_rng(7)``, 9 Wiederholungen, Median der
    Laufzeiten.
``peak-ram``
    ``tracemalloc`` um ``fit()`` + ``predict(hours=168,
    return_paths=True, shared_draws=True, day_pair=True)`` auf dem
    Synthetik-Datensatz; ``peak_mb`` in MiB (Bytes / 2**20).
``read-path``
    50 In-Process-Aufrufe je ``LiveData.forecast`` /
    ``LiveData.last_forecasts`` / ``LiveData.series`` gegen eine
    temporäre Settings-Fixture mit geschriebener Publikation (Muster:
    ``ops/quality/bench_overview.py``), jeweils 50× warm (Memo liegt
    vor) und 50× kalt (Publikations-/Serien-Memo je Mal geleert).
    ``details`` trägt p50/p95 je Methode für beide Zustände;
    ``seconds`` und die Top-Level-p50/p95 gelten für den kalten,
    uncached Pfad.

Parität (``parity_sha256``, exakt, ohne Toleranz): DataFrames
spaltenweise über Spaltennamen, dtypes, Index-Werte und die Werte je
Spalte — Zeichenketten über ihre UTF-8-Werte, weil ``np.asarray`` auf
``str``/``object``-Spalten nur Zeiger liefert und der Hash damit
instabil wäre; Dictionaries kanonisch über
``json.dumps(..., sort_keys=True, default=str)``. Hash = sha256.

Exit-Codes: ``0`` = in Ordnung, ``1`` = Schwellen- oder Paritäts-
verletzung, ``2`` = falsche Benutzung.

Threads: ``OPENBLAS_NUM_THREADS``/``OMP_NUM_THREADS`` werden **vor** dem
numpy-Import auf 1 gesetzt, damit Läufe zwischen Maschinen vergleichbar
bleiben. Sandkastenzahlen sind keine NAS-Abnahme (Issue #214).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import inspect
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

# Vor numpy/pandas: gemessene Läufe sollen nicht von BLAS-Thread-Anzahl
# abhängen (Plan B0).
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
# Tests/Helfer warten nie auf den öffentlichen OSRM-Demo-Server.
os.environ.setdefault("TANKAPP_OSRM", "0")

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "data-tools"), str(ROOT / "tests")]

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from engine.backtest import last_complete_day, run_backtest  # noqa: E402
from engine.config import Config  # noqa: E402
from engine.data import normalize_observations, prepare_series  # noqa: E402

MODES = ("fold-cache", "pava", "peak-ram", "read-path")


# --------------------------------------------------------------------------
# Parität
# --------------------------------------------------------------------------


def _column_bytes(series: pd.Series) -> bytes:
    """Spaltenwerte deterministisch als Bytes (Zeichenketten wertweise)."""
    values = np.asarray(series)
    if values.dtype == object or values.dtype.kind in ("U", "S"):
        # np.asarray liefert bei ``str``/``object`` ein Pointer-Array —
        # dessen tobytes() ist pro Lauf anders. Werte statt Zeiger.
        return "\x1f".join(
            "" if value is None else str(value) for value in values
        ).encode("utf-8")
    return values.tobytes()


def frame_digest(frame: pd.DataFrame) -> str:
    """sha256 über Spaltennamen, dtypes, Index und spaltenweise Werte."""
    digest = hashlib.sha256()
    digest.update(
        json.dumps([str(name) for name in frame.columns], ensure_ascii=False).encode(
            "utf-8"
        )
    )
    digest.update(
        json.dumps([str(dtype) for dtype in frame.dtypes], ensure_ascii=False).encode(
            "utf-8"
        )
    )
    try:
        index_bytes = np.asarray(frame.index.asi8).tobytes()
    except AttributeError:
        # RangeIndex hat kein ``asi8``; ``np.asarray`` liefert int64.
        index_bytes = np.asarray(frame.index).astype("int64", copy=False).tobytes()
    digest.update(index_bytes)
    for column in frame.columns:
        digest.update(str(column).encode("utf-8"))
        digest.update(_column_bytes(frame[column]))
    return digest.hexdigest()


def canonical_digest(value) -> str:
    """sha256 der kanonischen JSON-Darstellung (sortiert, ``default=str``)."""
    payload = json.dumps(
        value, sort_keys=True, ensure_ascii=False, default=str, allow_nan=False
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _strip_report(report: dict) -> dict:
    """Fold-Markierungen ``cached`` entfernen (Vergleich kalter/warmer Lauf)."""
    stripped = dict(report)
    folds = stripped.get("folds")
    if isinstance(folds, list):
        stripped["folds"] = [
            {key: value for key, value in fold.items() if key != "cached"}
            if isinstance(fold, dict)
            else fold
            for fold in folds
        ]
    return stripped


def _report_rows_digest(report: dict, rows: pd.DataFrame) -> str:
    """Parität über Bericht (ohne ``cached``) und bewertete Zeilen."""
    return hashlib.sha256(
        (
            canonical_digest(_strip_report(report))
            + "|"
            + (frame_digest(rows) if len(rows) else "empty")
        ).encode("utf-8")
    ).hexdigest()


# --------------------------------------------------------------------------
# Datensatz (Synthetik, deterministisch)
# --------------------------------------------------------------------------


def _synthetic_series(cfg: Config) -> list:
    """Vier-Stationen-Ersatzbestand als PriceSeries-Liste (ohne Netz)."""
    from benchmark_replay_optimizations import dataset_fixture

    frame = dataset_fixture()
    series = []
    for _uid, group in frame.groupby("station_id", sort=True):
        normalized, _ = normalize_observations(group.copy(), cfg)
        series.extend(prepare_series(normalized, cfg))
    return series


# --------------------------------------------------------------------------
# Modi
# --------------------------------------------------------------------------


def mode_pava(_args) -> dict:
    from engine.models import _isotonic_decreasing_rows

    rng = np.random.default_rng(7)
    values = rng.normal(0.0, 0.01, (2000, 169))
    times = []
    result = None
    for _ in range(9):
        started = time.perf_counter()
        result = _isotonic_decreasing_rows(values)
        times.append(time.perf_counter() - started)
    assert result is not None
    parity = hashlib.sha256(
        json.dumps(list(result.shape)).encode("ascii") + result.tobytes()
    ).hexdigest()
    return {
        "mode": "pava",
        "seconds": statistics.median(times),
        "peak_mb": None,
        "parity_sha256": parity,
        "details": {
            "shape": list(values.shape),
            "repetitions": 9,
            "times_s": [round(value, 6) for value in times],
        },
    }


def mode_peak_ram(_args) -> dict:
    from engine.models import fit, predict

    cfg = Config()
    series = _synthetic_series(cfg)[0]
    origin = last_complete_day([series], cfg).tz_convert("UTC")
    # Fit-Objekt außerhalb der Messung, damit der Aufbau des Datensatzes
    # nicht im Peak steht: gemessen wird bewusst fit() + predict() zusammen
    # (Plan B0) — der Fit braucht ohnehin sein eigenes Fenster.
    tracemalloc.start()
    started = time.perf_counter()
    model = fit(series, origin, cfg)
    forecast, paths = predict(
        model,
        hours=168,
        return_paths=True,
        shared_draws=True,
        day_pair=True,
    )
    elapsed = time.perf_counter() - started
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    parity = hashlib.sha256(
        (frame_digest(forecast) + "|" + json.dumps(list(paths.shape)) + "|").encode(
            "utf-8"
        )
        + np.asarray(paths, dtype=float).tobytes()
    ).hexdigest()
    return {
        "mode": "peak-ram",
        "seconds": elapsed,
        "peak_mb": peak / (1024 * 1024),
        "parity_sha256": parity,
        "details": {
            "hours": 168,
            "bootstrap_samples": int(cfg.bootstrap_samples),
            "paths_shape": list(paths.shape),
            "model_id": model.get("model_id"),
        },
    }


def _fold_cache_supported() -> bool:
    return "fold_cache" in inspect.signature(run_backtest).parameters


def _run_station(
    series,
    cfg: Config,
    until,
    fold_cache,
) -> tuple[dict, pd.DataFrame]:
    # Auf dem Basis-Commit (B0-Baseline) kennt ``run_backtest`` den
    # Parameter noch nicht — dann wird er gar nicht erst übergeben.
    extra = {"fold_cache": fold_cache} if _fold_cache_supported() else {}
    return run_backtest(
        [series],
        cfg,
        days=21,
        until=until,
        strict_end=True,
        **extra,
    )


def mode_fold_cache(args) -> dict:
    from app import backtest_cache

    cfg = Config()
    series_list = _synthetic_series(cfg)
    end = last_complete_day(series_list, cfg)
    following = end + pd.DateOffset(days=1)
    supported = _fold_cache_supported()

    def _stores(until):
        """Je Lauf frische Stores — genau wie ``model_jobs._backtest``
        (der Store trägt dasselbe ``end`` wie der zugehörige Aufruf)."""
        if not supported:
            return {}
        return {
            item.station_id: backtest_cache.FoldStore(
                cache_dir,
                item,
                cfg,
                end=until,
                model_kind="profile_ar2",
                shared_draws=True,
                day_pair=True,
            )
            for item in series_list
        }

    with tempfile.TemporaryDirectory(prefix="tankapp-foldbench-") as tmp:
        cache_dir = Path(tmp) / "backtest-cache"
        cold_stores = _stores(end)

        started = time.perf_counter()
        for item in series_list:
            _run_station(
                item,
                cfg,
                end,
                cold_stores.get(item.station_id),
            )
        cold_seconds = time.perf_counter() - started

        warm_seconds = None
        warm_results = None
        if supported:
            warm_stores = _stores(following)
            started = time.perf_counter()
            warm_results = [
                _run_station(item, cfg, following, warm_stores.get(item.station_id))
                for item in series_list
            ]
            warm_seconds = time.perf_counter() - started

        started = time.perf_counter()
        reference_results = [
            _run_station(item, cfg, following, None) for item in series_list
        ]
        reference_seconds = time.perf_counter() - started

    parity_source = warm_results if warm_results is not None else reference_results
    parity = hashlib.sha256(
        "|".join(
            _report_rows_digest(report, rows) for report, rows in parity_source
        ).encode("utf-8")
    ).hexdigest()
    parity_ok = None
    reused_folds = None
    if warm_results is not None:
        reference_parity = hashlib.sha256(
            "|".join(
                _report_rows_digest(report, rows) for report, rows in reference_results
            ).encode("utf-8")
        ).hexdigest()
        parity_ok = parity == reference_parity
        reused_folds = sum(
            1
            for report, _rows in warm_results
            for fold in report.get("folds", [])
            if fold.get("cached")
        )
    return {
        "mode": "fold-cache",
        "seconds": [cold_seconds, warm_seconds],
        "peak_mb": None,
        "parity_sha256": parity,
        "details": {
            "fold_cache_supported": supported,
            "stations": len(series_list),
            "days": 21,
            "until": end.isoformat(),
            "until_warm": following.isoformat(),
            "reference_seconds": reference_seconds,
            "reused_folds": reused_folds,
            "parity_ok": parity_ok,
        },
    }


def mode_read_path(_args) -> dict:
    from test_o22_publication_size import _forecast_row, _write_publication

    from app.config import Settings
    from app.data import LiveData, clear_publication_cache

    cfg = Config()
    now = dt.datetime(2026, 9, 16, 12, 0, tzinfo=dt.timezone.utc)
    station_ids = [f"00000000-0000-0000-0000-{position:012d}" for position in range(4)]

    with tempfile.TemporaryDirectory(prefix="tankapp-readpath-") as tmp:
        root = Path(tmp)
        polling = root / "polling.json"
        polling.write_text(
            json.dumps(
                {
                    "sets": {
                        "Frankfurt": {
                            "label": "Frankfurt",
                            "anchor": [50.11, 8.68],
                            "batch": station_ids,
                            "stations": [
                                {
                                    "uuid": uid,
                                    "name": f"Station {index}",
                                    "brand": "ARAL",
                                    "lat": 50.12,
                                    "lon": 8.69,
                                }
                                for index, uid in enumerate(station_ids)
                            ],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        influx_env = root / "influx.env"
        influx_env.write_text(
            "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\n"
            "TANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=dummy\n",
            encoding="utf-8",
        )
        settings = Settings(
            data=root / "data",
            archive=root / "archive",
            polling=polling,
            influx_env=influx_env,
            netrc=root / "netrc",
        )
        _write_publication(
            settings, [_forecast_row(position, cfg) for position in range(4)]
        )

        def influx(_cfg, flux, *args, **kwargs):  # pragma: no cover - Fixturge
            del flux, args, kwargs
            for uid in station_ids:
                yield {
                    "_time": now.isoformat(),
                    "city": "Frankfurt",
                    "station_id": uid,
                    "station": "Station",
                    "status": "open",
                    "e10": "1.689",
                }

        live = LiveData(settings, query=influx, clock=lambda: now)
        uid = station_ids[0]
        methods = {
            "forecast": lambda: live.forecast(uid, "Frankfurt", "e10"),
            "last_forecasts": lambda: live.last_forecasts(),
            "series": lambda: live.series(uid, "Frankfurt", "e10", hours=24),
        }
        # Ein Warm-up je Methode (Publikations-/Serien-Memo ist aufgebaut),
        # dann 50 gemessene In-Process-Aufrufe je Methode **warm** (Server-
        # Dauerzustand) und 50 je Methode **kalt** — davor werden Publikations-
        # und Serien-Memo jedes Mal geleert, gemessen wird also der echte
        # Lesepfad inklusive Einlesen/Parcen.
        cold: dict[str, list[float]] = {name: [] for name in methods}
        warm: dict[str, list[float]] = {name: [] for name in methods}
        last_result = {}
        for name, call in methods.items():
            last_result[name] = call()
        for name, call in methods.items():
            for _ in range(50):
                started = time.perf_counter()
                last_result[name] = call()
                warm[name].append(time.perf_counter() - started)
        for name, call in methods.items():
            for _ in range(50):
                clear_publication_cache()
                live.series_cache.clear()
                started = time.perf_counter()
                last_result[name] = call()
                cold[name].append(time.perf_counter() - started)

    def _quantile(values: list[float], fraction: float) -> float:
        ordered = sorted(values)
        position = min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))
        return ordered[position]

    cold_ms = [value * 1000 for values in cold.values() for value in values]
    warm_ms = [value * 1000 for values in warm.values() for value in values]

    def _stats(values: list[float]) -> dict:
        return {
            "p50_ms": round(_quantile(values, 0.5), 4),
            "p95_ms": round(_quantile(values, 0.95), 4),
        }

    per_method = {
        name: {
            "cold": _stats([value * 1000 for value in cold[name]]),
            "warm": _stats([value * 1000 for value in warm[name]]),
        }
        for name in methods
    }
    return {
        "mode": "read-path",
        "seconds": _quantile(cold_ms, 0.5) / 1000,
        "peak_mb": None,
        "parity_sha256": canonical_digest(
            {name: result for name, result in last_result.items()}
        ),
        "details": {
            "calls_per_method": 50,
            "p50_ms": _stats(cold_ms)["p50_ms"],
            "p95_ms": _stats(cold_ms)["p95_ms"],
            "warm_p50_ms": _stats(warm_ms)["p50_ms"],
            "warm_p95_ms": _stats(warm_ms)["p95_ms"],
            "per_method": per_method,
        },
    }


# --------------------------------------------------------------------------
# Golden schreiben / prüfen
# --------------------------------------------------------------------------


def _write_golden(path: Path, result: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                **result,
                "recorded_at": dt.datetime.now(dt.timezone.utc).isoformat(
                    timespec="seconds"
                ),
                "env": {
                    "python": sys.version.split()[0],
                    "numpy": np.__version__,
                    "pandas": pd.__version__,
                    "openblas_num_threads": os.environ.get("OPENBLAS_NUM_THREADS"),
                    "omp_num_threads": os.environ.get("OMP_NUM_THREADS"),
                },
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _check_golden(path: Path, result: dict, args) -> list[str]:
    problems = []
    try:
        golden = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"Golden nicht lesbar ({path}): {exc}"]
    if golden.get("parity_sha256") != result.get("parity_sha256"):
        problems.append(
            "parity_sha256 weicht ab: "
            f"golden={golden.get('parity_sha256')} "
            f"aktuell={result.get('parity_sha256')}"
        )
    if result.get("details", {}).get("parity_ok") is False:
        problems.append("details.parity_ok ist false (warm != Referenz)")

    seconds = result.get("seconds")
    if args.min_speedup is not None:
        golden_seconds = golden.get("seconds")
        current = seconds if isinstance(seconds, (int, float)) else None
        if not isinstance(golden_seconds, (int, float)) or current is None:
            problems.append("--min-speedup setzt eine Einzelzahl in seconds voraus")
        elif golden_seconds / current < args.min_speedup:
            problems.append(
                f"Speedup {golden_seconds / current:.3f} < {args.min_speedup}"
            )
    if args.max_peak_mb is not None:
        peak = result.get("peak_mb")
        if not isinstance(peak, (int, float)):
            problems.append("--max-peak-mb setzt peak_mb voraus")
        elif not peak < args.max_peak_mb:
            problems.append(f"peak_mb {peak:.1f} >= {args.max_peak_mb}")
    if args.max_warm_ratio is not None:
        if (
            not isinstance(seconds, list)
            or len(seconds) != 2
            or not isinstance(seconds[0], (int, float))
            or not isinstance(seconds[1], (int, float))
        ):
            problems.append(
                "--max-warm-ratio setzt seconds=[kalt, warm] mit Warm-Lauf voraus"
            )
        elif seconds[1] > args.max_warm_ratio * seconds[0]:
            problems.append(
                f"warm {seconds[1]:.1f}s > {args.max_warm_ratio} × "
                f"kalt {seconds[0]:.1f}s"
            )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="B0-Benchmark für Paket B (Rechenpfad)."
    )
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--write-golden", type=Path, default=None)
    parser.add_argument("--check-golden", type=Path, default=None)
    parser.add_argument("--min-speedup", type=float, default=None)
    parser.add_argument("--max-peak-mb", type=float, default=None)
    parser.add_argument("--max-warm-ratio", type=float, default=None)
    args = parser.parse_args(argv)
    if args.write_golden and args.check_golden:
        print("--write-golden und --check-golden schließen sich aus", file=sys.stderr)
        return 2

    runners = {
        "pava": mode_pava,
        "peak-ram": mode_peak_ram,
        "fold-cache": mode_fold_cache,
        "read-path": mode_read_path,
    }
    result = runners[args.mode](args)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if args.write_golden:
        _write_golden(args.write_golden, result)
    if args.check_golden:
        problems = _check_golden(args.check_golden, result, args)
        for problem in problems:
            print(f"GOLDEN-VERLETZUNG: {problem}", file=sys.stderr, flush=True)
        if problems:
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
