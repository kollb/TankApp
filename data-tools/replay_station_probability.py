#!/usr/bin/env python3
"""Read-only paired Fit/Draw diagnostic on saved replay events (not a backfill)."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import runpy
import subprocess
import sys

MODEL = (
    "profile_ar2+day_pair=1+shared=1+bootstrap=default+"
    "level_anchor=adaptive+level_offsets=step_adjusted"
)


def score_cases(args, source):
    sys.path.insert(0, str(source))
    from app.pside import action_p_better
    from engine.config import Config
    from engine.data import load_observations, prepare_series
    from engine.models import (
        align_training,
        calendar_before,
        fit,
        law_since_utc,
        predict,
    )
    from engine.probabilities import DECISION_DRAWS
    import numpy as np
    import pandas as pd

    diagnostic = runpy.run_path(str(source / "data-tools/diagnose_reliability.py"))
    store = json.loads(args.store.read_text(encoding="utf-8-sig"))
    cohort = diagnostic["collect_rows"](
        store,
        fuel="e10",
        calibration_mode="raw",
        decision_contract="decision-v2-sliding-60m",
        model_contract=MODEL,
        regime_ref=args.regime_ref,
    )
    entries = {
        item.get("id"): item
        for item in (store.get("replay") or {}).get("settlements", [])
        if isinstance(item, dict) and item.get("id")
    }
    selected = [
        row
        for row in cohort
        if row["source"] == "replay"
        and (not args.station or row["station_id"] in args.station)
    ]
    if not selected:
        raise ValueError("Keine passenden Replay-Zeilen im gespeicherten Ledger.")
    cfg = Config(**json.loads(args.config.read_text()))
    station_ids = {row["station_id"] for row in selected if row.get("station_id")}
    observations, _ = load_observations([args.history], cfg, station_ids=station_ids)
    observations = {sid: group for sid, group in observations.groupby("station_id")}
    groups = {}
    results = []
    for row in selected:
        entry_id = row.get("entry_id")
        result = {
            "entry_id": entry_id,
            "station": row["station_id"],
            "action": row["action"],
            "emitted_at": row["emitted_at"],
            "window_start": row["window_start"],
            "window_end": row["window_end"],
            "stored_p": row["p"],
            "y": row["outcome"],
            "p": None,
        }
        results.append(result)
        origin = entries.get(entry_id, {}).get("replay_origin")
        if not origin or not entry_id:
            result["error"] = "Gespeicherte Replay-ID oder Fit-Cutoff fehlt"
            continue
        groups.setdefault((row["station_id"], origin), []).append((row, result))

    for (station, cutoff), cases in groups.items():
        try:
            origin = stamp(cutoff)
            step = pd.Timedelta(minutes=cfg.step_minutes)
            nominal = calendar_before(origin, cfg.train_days, cfg)
            lower = max(nominal, law_since_utc(cfg).floor(step))
            history = observations.get(station)
            for _, result in cases:
                result.update(
                    cutoff=cutoff,
                    training_start=lower.isoformat(),
                    train_days_required=cfg.min_train_days,
                    training_points_required=cfg.min_train_days * 24,
                    export_first_station_timestamp=(
                        history.timestamp.min().isoformat()
                        if history is not None
                        else None
                    ),
                    export_last_station_timestamp=(
                        history.timestamp.max().isoformat()
                        if history is not None
                        else None
                    ),
                    training_days=0,
                    training_points=0,
                    training_unique_prices=0,
                    training_range_ct=None,
                )
            if history is None:
                raise ValueError("Station fehlt vollständig im Export")
            before = history.loc[history.timestamp < origin]
            if before.empty:
                raise ValueError("Export hat keine Stationsmeldung vor dem Fit-Cutoff")
            series_list = prepare_series(before, cfg)
            if len(series_list) != 1:
                raise ValueError(
                    f"Stationsreihe nicht eindeutig: {len(series_list)} Stadt-/Stationsgruppen"
                )
            series = series_list[0]
            training = pd.date_range(lower, origin, freq=step, inclusive="left")
            aligned, _ = align_training(
                series.frame.price, training, origin, cfg, series.fuel
            )
            values = aligned.dropna()
            days = values.index.tz_convert(cfg.timezone).normalize().nunique()
            for _, result in cases:
                result.update(
                    training_days=int(days),
                    training_points=len(values),
                    training_unique_prices=int(values.nunique()),
                    training_range_ct=(
                        round(float(values.max() - values.min()) * 100, 6)
                        if not values.empty
                        else None
                    ),
                )
            if days < cfg.min_train_days or len(values) < cfg.min_train_days * 24:
                raise ValueError("Unzureichende Trainingsabdeckung")
            model = fit(series, origin, cfg)
            forecast, paths = predict(
                model,
                hours=24,
                kind="profile_ar2",
                day_pair=True,
                shared_draws=True,
                return_paths=True,
            )
        except ValueError as exc:
            for _, result in cases:
                result.update(cutoff=cutoff, error=str(exc))
            continue
        for row, result in cases:
            result.update(
                drift=model["market_drift"]
                .get("level_drift_sigma_eur", {})
                .get("profile_ar2"),
            )
            try:
                emitted = stamp(row["emitted_at"])
                start, end = stamp(row["window_start"]), stamp(row["window_end"])
                anchor = float(row["p_emit"])
                if not np.isfinite(anchor) or anchor <= 0:
                    raise ValueError("Kein gültiger gespeicherter Ankerpreis")
                if (
                    not origin <= emitted <= start <= end
                    or start != start.ceil(step)
                    or end != end.floor(step)
                ):
                    raise ValueError(
                        "Zeitfolge oder Fenstergrenze nicht auf dem Prognoseraster"
                    )
                if end > forecast.index[-1]:
                    raise ValueError(
                        "Gespeichertes Fenster außerhalb der 24-h-Prognose"
                    )
                columns = (forecast.index >= start) & (forecast.index <= end)
                segment = paths[:DECISION_DRAWS, columns]
                finite = np.isfinite(segment)
                minima = np.where(finite, segment, np.inf).min(axis=1)
                minima = np.where(
                    finite.any(axis=1), np.rint(minima * 10000) / 10000, np.nan
                )
                result["p"] = action_p_better(
                    minima[:, None].tolist(), 0, anchor, row["action"]
                )
                if result["p"] is None:
                    result["error"] = "Keine gestützten Fenster-Minima"
            except (TypeError, ValueError) as exc:
                result["error"] = str(exc)
    return {"cohort_n": len(cohort), "config": asdict(cfg), "cases": results}


def stamp(raw):
    import pandas as pd

    value = pd.Timestamp(raw)
    if pd.isna(value) or value.tzinfo is None:
        raise ValueError("Zeitstempel fehlt oder hat keinen UTC-Offset")
    return value.tz_convert("UTC")


def compare(before, after):
    if before["cohort_n"] != after["cohort_n"] or before["config"] != after["config"]:
        raise ValueError("Unterschiedliche Kohorten oder Engine-Config")
    rows = []
    groups = {}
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
        if any(left[key] != right[key] for key in fields):
            raise ValueError("Unterschiedliche Fälle in beiden Läufen")
        row = {key: left[key] for key in fields}
        row.update(before=left, after=right)
        rows.append(row)
        if left["p"] is None or right["p"] is None:
            continue
        keys = [row["action"]]
        if row["action"] == "wait" and row["stored_p"] >= 0.8:
            keys.append("wait_stored_80_100")
        for key in keys:
            groups.setdefault(key, []).append(row)
    summaries = {}
    for key, group in groups.items():
        summaries[key] = {
            "n": len(group),
            "flat_n": sum(r["after"]["training_unique_prices"] == 1 for r in group),
            "baseline_matches_stored_n": sum(
                abs(r["before"]["p"] - r["stored_p"]) <= 0.0001 for r in group
            ),
        }
        for mode in ("stored", "before", "after"):
            p = [r["stored_p"] if mode == "stored" else r[mode]["p"] for r in group]
            errors = [value - r["y"] for value, r in zip(p, group, strict=True)]
            summaries[key][mode] = {
                "mean_p": sum(p) / len(p),
                "bias_y_minus_p": -sum(errors) / len(p),
                "brier": sum(e * e for e in errors) / len(p),
            }
    coverage = {}
    high_wait = [r for r in rows if r["action"] == "wait" and r["stored_p"] >= 0.8]
    for key, subset in (("all", rows), ("wait_stored_80_100", high_wait)):
        unpaired = [
            r for r in subset if r["before"]["p"] is None or r["after"]["p"] is None
        ]
        coverage[key] = {
            "selected_n": len(subset),
            "unpaired_n": len(unpaired),
            "unpaired_flat_observed_n": sum(
                r["after"].get("training_unique_prices") == 1 for r in unpaired
            ),
            "unpaired_variable_observed_n": sum(
                r["after"].get("training_unique_prices", 0) > 1 for r in unpaired
            ),
            "unpaired_without_training_prices_n": sum(
                not r["after"].get("training_points") for r in unpaired
            ),
        }
    return {
        "cohort_n": before["cohort_n"],
        "selected_n": len(rows),
        "paired_n": sum(
            r["before"]["p"] is not None and r["after"]["p"] is not None for r in rows
        ),
        "config": before["config"],
        "groups": summaries,
        "coverage": coverage,
        "cases": rows,
        "scope": "Fixed saved replay events; reconstructed Fit/Draw, not a policy replay or gate update",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("history", "store", "config"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    parser.add_argument("--station", action="append", default=[])
    parser.add_argument("--regime-ref", default="2026-07-01T00:00")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path)
    mode.add_argument("--pair", nargs=2, type=Path, metavar=("BEFORE", "AFTER"))
    args = parser.parse_args()
    if args.source:
        result = score_cases(args, args.source.resolve())
    else:
        argv = sys.argv[1:]
        pair = argv.index("--pair")
        common = argv[:pair] + argv[pair + 3 :]
        reports = [
            json.loads(
                subprocess.check_output(
                    [sys.executable, __file__, *common, "--source", str(source)],
                    text=True,
                )
            )
            for source in args.pair
        ]
        result = compare(*reports)
    print(
        json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2, default=str)
    )


if __name__ == "__main__":
    main()
