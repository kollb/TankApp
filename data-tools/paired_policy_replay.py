#!/usr/bin/env python3
"""Gepaarter, isolierter Policy-Replay (keine Ledger-/Gate-Schreibzugriffe).

Beispiel mit extern eingefrorenem Observations-Export und Referenzstation:
  python data-tools/paired_policy_replay.py --holdout /pfad/holdout.csv.gz \
      --station-id UUID --fuel e10 --first-day 2026-10-01 --last-day 2026-11-01 \
      --role acceptance --confirm-frozen-holdout --out results/policy-ab-lauf

Der Export benötigt Vorlauf (Training) und Nachlauf (Fensterbewertung). Die
Ausgabe ist eine Simulation, kein tatsächlicher Tankbeleg oder Auto-Release.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings, engine_config  # noqa: E402
from app.policy_ab import evaluate_fold, summarize  # noqa: E402
from app.replay import (  # noqa: E402
    DECISION_PARAMS,
    fold_origins,
    load_holdout,
    run_fold,
    synthetic_holdout,
)  # noqa: E402
from run_replay import workspace_settings  # noqa: E402


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--holdout", type=Path)
    source.add_argument("--synthetic", action="store_true")
    parser.add_argument(
        "--station-id", help="Referenzstation; erforderlich für echten Export"
    )
    parser.add_argument(
        "--single-station",
        action="store_true",
        help="nur Referenzstation fitten; kein Mehrstations-Nachweis",
    )
    parser.add_argument("--fuel", choices=("e10", "e5", "diesel"), default="e10")
    parser.add_argument("--first-day", required=True)
    parser.add_argument("--last-day", required=True, help="letzter Tag exklusiv")
    parser.add_argument("--origin-hours", default="12")
    parser.add_argument(
        "--tank-percent",
        type=float,
        help="Fester Tankstand im Szenario (0–100); ohne Angabe ist der Risikoabschlag null.",
    )
    parser.add_argument(
        "--role", choices=("development", "acceptance", "synthetic"), required=True
    )
    parser.add_argument(
        "--model-config-from-env",
        action="store_true",
        help="Modellparameter aus Aufrufumgebung übernehmen; Pfade bleiben isoliert",
    )
    parser.add_argument("--confirm-frozen-holdout", action="store_true")
    parser.add_argument("--days", type=int, default=45, help="nur für --synthetic")
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="neuer, noch nicht existierender Ausgabeordner",
    )
    args = parser.parse_args(argv)
    if args.tank_percent is not None and not 0 <= args.tank_percent <= 100:
        parser.error("--tank-percent muss zwischen 0 und 100 liegen.")
    if args.synthetic and args.role != "synthetic":
        parser.error("Ersatzdaten dürfen nur die Rolle synthetic tragen.")
    if args.holdout and (not args.station_id or args.role == "synthetic"):
        parser.error(
            "Export braucht --station-id und Rolle development oder acceptance."
        )
    if args.role == "acceptance" and not args.confirm_frozen_holdout:
        parser.error(
            "Acceptance braucht die ausdrückliche Bestätigung eines vorab eingefrorenen Holdouts."
        )
    if os.environ.get("TANKAPP_REACHABLE_QUANTILE", "").strip().lower() not in (
        "",
        "none",
        "null",
        "min",
        "minimum",
        "off",
    ):
        parser.error("TANKAPP_REACHABLE_QUANTILE muss ungesetzt sein.")
    if args.holdout:
        dataset = load_holdout(args.holdout, fuel=args.fuel)
        digest = sha256(args.holdout)
        station_id = args.station_id
    else:
        dataset = synthetic_holdout(days=args.days, stations=1, fuel=args.fuel)
        digest = None
        station_id = args.station_id or str(dataset.iloc[0]["station_id"])
    required = {
        "timestamp",
        "station_id",
        "station_name",
        "city",
        "fuel",
        "price",
        "status",
    }
    missing = sorted(required - set(dataset.columns))
    if missing:
        parser.error("Export-Spalten fehlen: " + ", ".join(missing))
    if not (dataset["station_id"].astype(str) == station_id).any():
        parser.error("Keine Daten für die gewählte Station.")
    if args.single_station:
        dataset = dataset.loc[dataset["station_id"].astype(str) == station_id].copy()
    if args.synthetic:
        dataset["lat"], dataset["lon"] = 50.11, 8.68
    if dataset["station_id"].nunique() > 1 and not {"lat", "lon"} <= set(
        dataset.columns
    ):
        parser.error(
            "Mehrstations-Replay braucht lat/lon; alternativ --single-station."
        )
    dataset["timestamp"] = pd.to_datetime(
        dataset["timestamp"], utc=True, errors="coerce"
    )
    dataset["price"] = pd.to_numeric(dataset["price"], errors="coerce")
    if (
        dataset["timestamp"].isna().any()
        or dataset.duplicated(["station_id", "timestamp"]).any()
    ):
        parser.error("Zeitstempel müssen gültig und je Station eindeutig sein.")
    dataset = dataset.sort_values("timestamp", kind="stable").reset_index(drop=True)
    try:
        hours = tuple(float(part) for part in args.origin_hours.split(","))
        if (
            not hours
            or any(not 0 <= x < 24 for x in hours)
            or len(set(hours)) != len(hours)
        ):
            raise ValueError
    except ValueError:
        parser.error(
            "origin-hours muss unterschiedliche Stunden von 0 bis unter 24 enthalten."
        )
    if args.out.exists():
        parser.error("Ausgabeordner existiert bereits; nichts wird überschrieben.")
    args.out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="tankapp-policy-ab-") as temporary:
        root = Path(temporary)
        probe = workspace_settings(root / "probe", dataset, fuel=args.fuel)
        model_fields = (
            "history_days",
            "model_days",
            "shared_draws",
            "calibration",
            "model_kind",
            "day_pair",
            "decision_hour",
            "price_law_local",
            "law_floor",
            "regimes",
            "city_subdivs",
            "dead_after_days",
            "backtest_cache",
        )
        if args.model_config_from_env:
            source_settings = Settings.from_env()
            probe = dataclasses.replace(
                probe, **{name: getattr(source_settings, name) for name in model_fields}
            )
        probe = dataclasses.replace(probe, model_workers=1)
        cfg = engine_config(probe)
        origins = fold_origins(args.first_day, args.last_day, cfg, origin_hours=hours)
        if not origins:
            parser.error("Kein Ursprung im Zeitraum.")
        folds = []
        for index, origin in enumerate(origins):
            before = dataset.loc[dataset["timestamp"] < origin]

            def isolated_settings(directory):
                settings = workspace_settings(directory, before, fuel=args.fuel)
                settings = dataclasses.replace(
                    settings,
                    **{name: getattr(probe, name) for name in model_fields},
                    model_workers=1,
                )
                # Stationsmetadaten stammen ausschließlich aus der bis zum
                # Ursprung verfügbaren Historie, nicht aus späteren Zeilen.
                if before["station_id"].nunique() > 1:
                    polling = json.loads(settings.polling.read_text(encoding="utf-8"))
                    for group in polling["sets"].values():
                        for station in group["stations"]:
                            rows = before.loc[before["station_id"] == station["uuid"]]
                            coords = rows.dropna(subset=["lat", "lon"])
                            if coords.empty:
                                raise ValueError(
                                    "missing_station_coordinates:" + station["uuid"]
                                )
                            lat, lon = (
                                float(coords.iloc[-1]["lat"]),
                                float(coords.iloc[-1]["lon"]),
                            )
                            if not (47 <= lat <= 56 and 5 <= lon <= 16):
                                raise ValueError(
                                    "invalid_station_coordinates:" + station["uuid"]
                                )
                            station["lat"], station["lon"] = lat, lon
                    settings.polling.write_text(json.dumps(polling), encoding="utf-8")
                return settings

            fold = run_fold(
                dataset=dataset,
                settings_factory=isolated_settings,
                origin=origin,
                cfg=cfg,
                workdir=root / f"fold-{index:04d}",
                params={
                    **DECISION_PARAMS,
                    "fuel": args.fuel,
                    "station_id": station_id,
                    **(
                        {"tank_percent": args.tank_percent}
                        if args.tank_percent is not None
                        else {}
                    ),
                },
                fuel=args.fuel,
                research_callback=evaluate_fold,
            )
            folds.append(fold)
            print(
                f"{index + 1}/{len(origins)} {fold.day}: {fold.error or 'ausgewertet'}",
                flush=True,
            )
        summary = summarize(folds, role=args.role)
        summary["manifest"] = {
            "input_sha256": digest,
            "station_id": station_id,
            "fuel": args.fuel,
            "single_station": bool(
                args.single_station or dataset["station_id"].nunique() == 1
            ),
            "station_count": int(dataset["station_id"].nunique()),
            "model_config_source": "environment"
            if args.model_config_from_env
            else "defaults",
            "model_config": {name: getattr(probe, name) for name in model_fields},
            "engine_config": dataclasses.asdict(cfg),
            "first_day": args.first_day,
            "last_day_exclusive": args.last_day,
            "origin_hours": list(hours),
            "decision_params": {
                **DECISION_PARAMS,
                "fuel": args.fuel,
                "station_id": station_id,
                "tank_percent": args.tank_percent,
            },
            "legacy_risk_reference": "aa26d1389f2b35948b13d5f166af99d1e2f66d9e",
            "input_first": dataset["timestamp"].min().isoformat(),
            "input_last": dataset["timestamp"].max().isoformat(),
            "frozen_holdout_operator_attestation": bool(args.confirm_frozen_holdout),
        }
        if args.tank_percent is None or args.tank_percent >= 50:
            summary["limitations"].append(
                "Ohne Tankstand unter 50 % ist das Risikogewicht null: Kein aussagekräftiger Vergleich der Risikoregel zu erwarten."
            )
        if dataset["station_id"].nunique() == 1:
            summary["limitations"].append(
                "Einzelstations-Fit in Scratch; kein Nachweis für gepoolte Mehrstations-Konfiguration."
            )
        summary["folds"] = [
            {
                "origin": f.origin,
                "day": f.day,
                "error": f.error,
                "arms": f.research.get("arms") if f.research else None,
            }
            for f in folds
        ]
        target = args.out / "report.json"
        target.write_text(
            json.dumps(
                summary, indent=2, ensure_ascii=False, allow_nan=False, default=str
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"Bericht: {target}; keine Policy wird automatisch freigegeben.")
    # Unvollständige technische Läufe und ganz fehlende Paarungen nicht als
    # erfolgreichen Messlauf ausgeben. Ein negativer Befund ist kein Fehler.
    return 1 if summary["folds_failed"] or not summary["paired_folds"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
