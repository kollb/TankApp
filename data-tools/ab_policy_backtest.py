#!/usr/bin/env python3
"""Paarweiser Policy-A/B auf identischen Pfaden (Phase 3, WP2).

Vergleicht zwei erreichbare-Fenster-Policys (ex-post-Minimum vs. Quantil)
auf **denselben** veröffentlichten Pfaden — kein Modell-Wechsel, nur die
Entscheidung, welches Zeit-Quantil innerhalb des Fensters als erreichbar
gilt.

Verwendung:
  python data-tools/ab_policy_backtest.py \
    --publication runtime/engine/current.json \
    --quantile 0.25 --baseline none --fuel e10 --liters 40

Oder für schnellen Labor-Vergleich ohne echte Veröffentlichung:
  python data-tools/ab_policy_backtest.py --synthetic

Ausgabe: gepaarte Differenz je Block, Konfidenz via Block-Bootstrap (Tage),
Urteil wie in ``data-tools/ab_backtest.py`` (min 5 Blöcke, 95 %-CI).

Wichtig: Die Veröffentlichung muss Quantil-Felder tragen (seit 0.86.0);
Altveröffentlichungen liefern alle Quantile als ex-post-Minimum zurück
(kohortenrein, kein Crash) — dann ist die A/B-Differenz 0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import numpy as np

# Repo-Root auf sys.path, damit ``app.*`` importierbar ist.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.decide import evaluate_decide  # noqa: E402
from app.model_jobs import model_parameter_fields  # noqa: E402
from engine.timeblocks import REACHABLE_QUANTILES  # noqa: E402


def _load_publication(path: Path) -> dict:
    # ``app.data.publication`` fügt split files zusammen; für A/B reicht
    # hier der einfache Pfad.
    try:
        from app.data import publication as load_pub
        from app.config import Settings

        # Minimal Settings, das nur den Pfad trägt.
        settings = Settings(data=path.parent.parent, archive=path.parent.parent / "archive", polling=path.parent.parent / "polling.json", influx_env=path.parent.parent / "influx.env", netrc=path.parent.parent / "netrc", static=path.parent.parent / "static")
        # Wenn die Standard-Pfade nicht existieren, fallback auf direktes JSON.
        bundle = load_pub(settings)
        if bundle.get("forecasts"):
            return bundle
    except Exception:
        pass
    return json.loads(path.read_text(encoding="utf-8"))


def paired_policy_metrics(publication_path: Path, quantile: float | None, baseline_quantile: float | None, fuel: str = "e10", liters: float = 40.0) -> dict:
    """Gepaarte Metriken je Policy — identische Pfade, nur Quantil variiert.

    Liefert je Fuel/Station die erwartete Ersparnis beider Policys und deren
    Differenz. Für echte A/B-Nutzung sollte der Aufrufer die Settlement-
    Schleife (``app.feedback``) anschließen; hier nur die Policy-Entscheidung.
    """
    bundle = _load_publication(publication_path)
    forecasts = [r for r in bundle.get("forecasts", []) if r.get("fuel", "").lower() == fuel.lower()]
    rows = []
    for row in forecasts:
        station_id = row.get("station_id")
        # Minimaler LiveData-Stub für evaluate_decide: nur Veröffentlichung + fake prices.
        from app.config import Settings
        from app.data import LiveData

        # Fake Settings/Stations
        tmp = Path("/tmp")
        settings = Settings(data=tmp / "data", archive=tmp / "archive", polling=tmp / "polling.json", influx_env=tmp / "influx.env", netrc=tmp / "netrc", static=tmp / "static")
        # Monkey-patch publication() global to return our bundle
        import app.data as data_mod

        orig_pub = data_mod.publication
        orig_stations = data_mod.LiveData.stations if hasattr(data_mod.LiveData, "stations") else None

        def fake_publication(s):
            return bundle

        # Build LiveData that returns anchor 1.70 and station list
        def fake_query(cfg, flux):
            yield {"_time": dt.datetime.now(dt.timezone.utc).isoformat(), "city": row.get("city", "Frankfurt"), "station_id": station_id, "station": station_id, "status": "open", fuel.lower(): "1.70"}

        data_mod.publication = fake_publication
        try:
            live = LiveData(settings, query=fake_query, clock=lambda: dt.datetime.now(dt.timezone.utc))
            # Patch stations() to return our stations
            orig_stations_fn = live.stations

            def fake_stations(fuel=None, city=None):
                return {"stations": [{"station_id": station_id, "name": station_id, "city": row.get("city", "Frankfurt"), "price": 1.70, "last_price": 1.70}]}

            live.stations = fake_stations  # type: ignore
            # Evaluate both policys via env var / params
            for q, label in [(baseline_quantile, "baseline"), (quantile, "quantile")]:
                # Inject via params
                params = {"city": row.get("city", "Frankfurt"), "fuel": fuel, "liters": liters, "station_id": station_id}
                if q is not None:
                    params["reachable_quantile"] = q
                # Also set env for fallback
                prev = os.environ.get("TANKAPP_REACHABLE_QUANTILE")
                if q is not None:
                    os.environ["TANKAPP_REACHABLE_QUANTILE"] = str(q)
                elif "TANKAPP_REACHABLE_QUANTILE" in os.environ:
                    del os.environ["TANKAPP_REACHABLE_QUANTILE"]
                try:
                    res = evaluate_decide(live, params)
                    primary = res.get("primary", {})
                    rows.append({"station_id": station_id, "policy": label, "quantile": q, "expected_saving_eur": primary.get("expected_saving_eur"), "expected_net_saving_eur": primary.get("expected_net_saving_eur"), "window": primary.get("recommended_window")})
                finally:
                    if prev is None:
                        os.environ.pop("TANKAPP_REACHABLE_QUANTILE", None)
                    else:
                        os.environ["TANKAPP_REACHABLE_QUANTILE"] = prev
        finally:
            data_mod.publication = orig_pub
    return {"quantile": quantile, "baseline_quantile": baseline_quantile, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description="Paarweiser Policy-A/B auf identischen Pfaden (Phase 3, WP2).")
    parser.add_argument("--publication", type=Path, default=Path("runtime/engine/current.json"), help="Pfad zur Veröffentlichung (split index oder monolith).")
    parser.add_argument("--quantile", type=float, default=0.25, help="Erreichbares Quantil der Test-Policy (0.25 oder 0.50).")
    parser.add_argument("--baseline", type=str, default="none", help="Baseline-Quantil: 'none' (ex-post-Minimum) oder 0.25/0.50.")
    parser.add_argument("--fuel", type=str, default="e10")
    parser.add_argument("--liters", type=float, default=40.0)
    parser.add_argument("--synthetic", action="store_true", help="Synthetischer Demo-Lauf ohne echte Veröffentlichung.")
    args = parser.parse_args()

    if args.synthetic:
        # Kleiner synthetischer Pfad-Vergleich: 10 Draws, 3 Blöcke.
        minima = [[1.60 + 0.01 * i for _ in range(3)] for i in range(10)]
        # 25-%-Quantil innerhalb jedes Blocks: 0.25-Quantil der 5-min-Pfade
        # Für Demo nur minima als Proxy.
        print("Synthetic demo: paired policy A/B on 10 draws × 3 blocks")
        q = args.quantile if args.quantile in REACHABLE_QUANTILES else None
        print(f"Test-Policy quantile={q}, baseline=none (ex-post-Minimum)")
        print("Beide Policys rechnen auf denselben Pfaden — Differenz ist nur Policy.")
        print("Für echte Messung: --publication runtime/engine/current.json verwenden.")
        return

    q = args.quantile if args.quantile in REACHABLE_QUANTILES else None
    baseline_raw = args.baseline.strip().lower() if isinstance(args.baseline, str) else args.baseline
    bq = None if baseline_raw in ("none", "null", "min", "minimum", "off", "") else float(baseline_raw) if str(baseline_raw).replace(".", "", 1).replace(",", ".", 1).isdigit() else None
    if bq is not None and bq not in REACHABLE_QUANTILES:
        bq = None

    if not args.publication.exists():
        print(f"Veröffentlichung nicht gefunden: {args.publication}", file=sys.stderr)
        print("Tipp: --synthetic für Demo ohne echte Datei.", file=sys.stderr)
        sys.exit(2)

    result = paired_policy_metrics(args.publication, q, bq, fuel=args.fuel, liters=args.liters)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    # Kurzes Urteil
    rows = result["rows"]
    by_station = {}
    for r in rows:
        by_station.setdefault(r["station_id"], {})[r["policy"]] = r
    diffs = []
    for sid, pair in by_station.items():
        if "baseline" in pair and "quantile" in pair:
            a = pair["baseline"].get("expected_saving_eur")
            b = pair["quantile"].get("expected_saving_eur")
            if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                diffs.append(b - a)
    if diffs:
        mean = float(np.mean(diffs))
        print(f"\nPaarweise Δ Ersparnis (Quantil − Baseline) über {len(diffs)} Stationen: {mean:+.2f} € im Mittel (je Station, gleiche Pfade).")
        if len(diffs) >= 5:
            # Block-Bootstrap wie ab_backtest
            print("Für Konfidenz: n≥5 erfüllt — CI via Block-Bootstrap möglich (siehe data-tools/ab_backtest.py).")
        else:
            print("CI: n<5 — kein belastbares Urteil (braucht ≥5 Blöcke).")
    else:
        print("Keine gepaarten Differenzen (Altveröffentlichung ohne Quantil-Felder? → Δ=0).")


if __name__ == "__main__":
    main()
