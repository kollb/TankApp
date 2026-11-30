"""Reproducible synthetic 14-day production-chain optimization comparison.

Run from repository root with OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
.venv/bin/python data-tools/benchmark_replay_optimizations.py. This is a
small development benchmark, not a production-data acceptance test.
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from app.config import Settings
from app.replay import fold_origins, run_replay
from engine import holidays, models, storage
from engine.config import Config


def dataset_fixture():
    rng = np.random.default_rng(42)
    index = pd.date_range(
        "2026-07-20", periods=105 * 288, freq="5min", tz="Europe/Berlin"
    )
    hour = np.asarray(index.hour + index.minute / 60.0)
    day, _ = pd.factorize(index.normalize())
    n_days = int(day.max()) + 1
    slot = np.asarray((index.hour * 60 + index.minute) // 5)
    phase = 2 * np.pi * slot / 288
    baseline = 0.045 - 0.085 * (np.minimum(np.mod(hour - 12, 24), 8) / 24) ** 0.7
    shared = rng.normal(0, 0.005, n_days)
    cos = rng.normal(0, 0.003, n_days)
    sin = rng.normal(0, 0.003, n_days)
    parts = []
    for station in range(4):
        uid = f"0000002a-0000-4000-8000-{station:012d}"
        idio = rng.normal(0, 0.002, n_days)
        raw = (
            1.68
            + 0.015 * station
            + baseline
            + (shared + idio)[day]
            + cos[day] * np.cos(phase)
            + sin[day] * np.sin(phase)
        )
        price = models.noon_law_projection(raw, index.tz_convert("UTC"), Config())
        parts.append(
            pd.DataFrame(
                {
                    "timestamp": index.tz_convert("UTC"),
                    "city": "Frankfurt",
                    "station_id": uid,
                    "station_name": f"Station {station + 1}",
                    "fuel": "E10",
                    "price": np.round(price, 4),
                    "status": np.where(hour >= 6, "open", "closed"),
                    "source": "influxdb",
                }
            )
        )
    return pd.concat(parts, ignore_index=True)


def settings_factory(workdir):
    workdir.mkdir(parents=True, exist_ok=True)
    ids = [f"0000002a-0000-4000-8000-{i:012d}" for i in range(4)]
    polling = workdir / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "batch": ids,
                        "stations": [
                            {
                                "uuid": uid,
                                "name": f"Station {i + 1}",
                                "lat": 50.11,
                                "lon": 8.68,
                            }
                            for i, uid in enumerate(ids)
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    env = workdir / "influx.env"
    env.write_text(
        "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\nTANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=dummy\n",
        encoding="utf-8",
    )
    settings = Settings(
        data=workdir / "data",
        archive=workdir / "archive",
        polling=polling,
        influx_env=env,
        netrc=workdir / "netrc",
        model_fuels=("e10",),
        model_workers=1,
    )
    # A synthetic, demonstrably calibrated 160-settlement history opens the
    # real M7 gate, without bypassing its checks. It is not production evidence.
    context = {
        "fuel": "e10",
        "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default",
        "calibration_mode": "raw",
        "decision_contract": "decision-v1-sliding-60m",
        "regime_ref": "2026-07-01T00:00",
    }
    snaps, settlements = [], []
    for day in range(20):
        stamp = (
            pd.Timestamp("2026-09-15", tz="UTC") + pd.Timedelta(days=day, hours=10)
        ).isoformat()
        for p, outcome in (
            (0.75, "win"),
            (0.75, "win"),
            (0.75, "win"),
            (0.75, "loss"),
            (0.25, "win"),
            (0.25, "loss"),
            (0.25, "loss"),
            (0.25, "loss"),
        ):
            sid = f"seed-{len(snaps)}"
            snaps.append(
                {
                    "id": sid,
                    "action": "wait",
                    "p_correct": p,
                    "p_source": "verteilung",
                    "emitted_at": stamp,
                    "gate_context": context,
                }
            )
            settlements.append({"snapshot_id": sid, "outcome": outcome})
    store = {
        "schema_version": 5,
        "episodes": [{"id": "seed", "snapshots": snaps}],
        "fills": [],
        "settlements": settlements,
        "audit": [],
    }
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store), encoding="utf-8")
    return settings


def values_for_key(obj, name, prefix=""):
    found = {}
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}/{key}"
            if (
                key == name
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                found[path] = value
            found.update(values_for_key(value, name, path))
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            found.update(values_for_key(value, name, f"{prefix}/{i}"))
    return found


def compare_dicts(base, actual):
    if base.keys() != actual.keys():
        return {"same_keys": False, "n": len(actual), "max_abs_diff": None}
    return {
        "same_keys": True,
        "n": len(actual),
        "max_abs_diff": max((abs(base[k] - actual[k]) for k in base), default=None),
    }


def main():
    import app.data as data
    import app.decide as decide

    cfg = Config(
        city_subdivs={"Frankfurt": "HE"},
        bootstrap_samples=int(os.environ.get("TANKAPP_BENCHMARK_SAMPLES", "500")),
        train_days=42,
        min_train_days=28,
    )
    days = int(os.environ.get("TANKAPP_BENCHMARK_DAYS", "14"))
    end = (pd.Timestamp("2026-10-05") + pd.Timedelta(days=days)).date().isoformat()
    origins = fold_origins("2026-10-05", end, cfg, origin_hours=(12.5,))
    dataset = dataset_fixture()
    publication_orig, decide_orig = data.publication, decide.evaluate_decide
    results = {}
    reference = None
    with tempfile.TemporaryDirectory(prefix="tankapp-optimization-benchmark-") as temp:
        for name, flags in (
            ("baseline", (False, False, False)),
            ("method1", (True, False, False)),
            ("method2", (False, True, False)),
            ("method3", (False, False, True)),
            ("combined", (True, True, True)),
        ):
            (
                models.METHOD_1_FAST_SOLVERS,
                models.METHOD_2_FAST_BOOTSTRAP,
                models.METHOD_3_FAST_GRIDS,
            ) = flags
            holidays.METHOD_3_FAST_HOLIDAY_CACHE = flags[2]
            storage.METHOD_3_FAST_JSON_SAFE = flags[2]
            holidays._FLAGS_CACHE.clear()
            captured = {"quantiles": {}, "p_besser": {}, "p_correct": {}}
            fold_num = [0]

            def capture_publication(*args, **kwargs):
                result = publication_orig(*args, **kwargs)
                # Only this callback's invocation from run_fold is captured.
                if result and result.get("forecasts"):
                    fold_id = fold_num[0]
                    for row in result["forecasts"]:
                        station = row.get("station_id")
                        for point in row.get("points") or []:
                            for q in ("q025", "q10", "q50", "q90", "q975"):
                                value = point.get(q)
                                if isinstance(value, (int, float)) and np.isfinite(
                                    value
                                ):
                                    captured["quantiles"][
                                        f"{fold_id}/{station}/{point.get('timestamp')}/{q}"
                                    ] = float(value)
                return result

            def capture_decide(*args, **kwargs):
                original_snapshot = kwargs.get("on_snapshot")

                def capture_snapshot(store, episode):
                    if original_snapshot is not None:
                        original_snapshot(store, episode)
                    snapshot = (episode or {}).get("last_snapshot") or {}
                    value = snapshot.get("p_besser")
                    if isinstance(value, (int, float)):
                        captured["p_besser"][f"{fold_num[0]}/shadow"] = value

                kwargs["on_snapshot"] = capture_snapshot
                result = decide_orig(*args, **kwargs)
                for key in ("p_besser", "p_correct"):
                    for path, value in values_for_key(result, key).items():
                        captured[key][f"{fold_num[0]}{path}"] = value
                fold_num[0] += 1
                return result

            data.publication, decide.evaluate_decide = (
                capture_publication,
                capture_decide,
            )
            try:
                start = time.perf_counter()
                result = run_replay(
                    dataset=dataset,
                    settings_factory=settings_factory,
                    cfg=cfg,
                    workdir=Path(temp) / name,
                    origins=origins,
                    role="synthetic-development",
                )
                elapsed = time.perf_counter() - start
            finally:
                data.publication, decide.evaluate_decide = publication_orig, decide_orig
            errors = [fold["error"] for fold in result["folds"] if fold["error"]]
            if errors:
                raise RuntimeError(f"{name}: {errors}")
            if reference is None:
                reference = (captured, result)
            ref_capture, ref_result = reference
            compared = {
                key: compare_dicts(ref_capture[key], captured[key]) for key in captured
            }
            compared["recommendations_equal"] = [
                f["action"] for f in result["folds"]
            ] == [f["action"] for f in ref_result["folds"]]
            results[name] = {
                "seconds": round(elapsed, 3),
                "speedup": round(results["baseline"]["seconds"] / elapsed, 3)
                if name != "baseline"
                else 1.0,
                "overall": result["overall"],
                "comparison": compared,
                "actions": [f["action"] for f in result["folds"]],
            }
            print(
                f"RESULT {name} {json.dumps(results[name], ensure_ascii=False)}",
                flush=True,
            )
            if days == 14:
                partial_path = Path(
                    "docs/archiv/REPLAY-OPTIMIERUNG-2026-11-30.partial.json"
                )
                partial_path.parent.mkdir(parents=True, exist_ok=True)
                partial_path.write_text(
                    json.dumps(
                        {
                            "status": "incomplete",
                            "config": cfg.to_dict(),
                            "results": results,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                    + "\n",
                    encoding="utf-8",
                )
    output = {
        "description": f"Synthetic four-station {days}-day walk-forward, one 12:30 Berlin origin per day; 42-day training; {cfg.bootstrap_samples} bootstrap samples; production replay path, single worker. Each fold uses the same synthetic pre-origin calibrated 160-settlement history to exercise the real M7 gate. No real-data acceptance claim.",
        "config": cfg.to_dict(),
        "results": results,
    }
    if days == 14:
        Path("docs/archiv/REPLAY-OPTIMIERUNG-2026-11-30.json").parent.mkdir(
            parents=True, exist_ok=True
        )
        Path("docs/archiv/REPLAY-OPTIMIERUNG-2026-11-30.json").write_text(
            json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        Path("docs/archiv/REPLAY-OPTIMIERUNG-2026-11-30.partial.json").unlink(
            missing_ok=True
        )


if __name__ == "__main__":
    main()
