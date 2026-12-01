#!/usr/bin/env python3
"""Paarweiser Policy-A/B auf identischen Pfaden (Phase 3, WP2).

Vergleicht zwei erreichbare-Fenster-Policys (ex-post-Minimum vs. erreichbares
Zeit-Quantil) auf **denselben** veröffentlichten Pfaden — kein Modell-Wechsel,
nur die Entscheidung, welches Zeit-Quantil innerhalb des Fensters als
erreichbar gilt.

Der Vergleich ist gepaart: je Block (2-h-Fenster) werden beide Policys aus
denselben Bootstrap-Draws gerechnet, die Differenz ``Δ = Quantil − Minimum``
je Station × Block gebildet und per Tages-Block-Bootstrap ein 95-%-CI für
den mittleren Unterschied geschätzt (wie ``data-tools/ab_backtest.py``).

Verwendung:
  python data-tools/ab_policy_backtest.py \\
    --publication runtime/engine/current.json \\
    --quantile 0.25 --baseline none --fuel e10 --liters 40 \\
    --json results/ab_policy.json --markdown results/ab_policy.md

Oder schneller Labor-Vergleich ohne echte Veröffentlichung:
  python data-tools/ab_policy_backtest.py --synthetic

Ausgabe: gepaarte Differenz je Block, Konfidenz via Block-Bootstrap (Tage),
Urteil wie in ``data-tools/ab_backtest.py`` (min 5 Blöcke, 95 %-CI).

Wichtig: Die Veröffentlichung muss Quantil-Felder tragen (seit 0.86.0);
Altveröffentlichungen liefern alle Quantile als ex-post-Minimum zurück
(kohortenrein, kein Crash) — dann ist die A/B-Differenz 0.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from datetime import date
import datetime as dt

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.timeblocks import REACHABLE_QUANTILES  # noqa: E402


def _load_publication(path: Path) -> dict:
    """Publication laden — split index + forecast files oder monolith."""
    try:
        from app.config import Settings
        from app.data import publication as load_pub

        # Minimal Settings, die nur den Pfad tragen — falls vorhanden.
        candidates = [
            path.parent.parent / "polling.json",
            path.parent.parent.parent / "polling.json",
        ]
        for cand in candidates:
            if cand.exists():
                settings = Settings(
                    data=path.parent.parent,
                    archive=path.parent.parent / "archive",
                    polling=cand,
                    influx_env=path.parent.parent / "influx.env",
                    netrc=path.parent.parent / "netrc",
                    static=path.parent.parent / "static",
                )
                bundle = load_pub(settings)
                if bundle.get("forecasts"):
                    return bundle
    except Exception:
        pass
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        # Monolith direkt
        if raw.get("forecasts"):
            return raw
        # Split index: Forecasts aus referenzierten Dateien zusammenbauen
        if raw.get("layout") == "split-forecast-files":
            base = path.parent
            forecasts = []
            for entry in raw.get("forecasts", []):
                fp = entry.get("file")
                if fp:
                    fp_path = base / fp
                    if fp_path.exists():
                        part = json.loads(fp_path.read_text(encoding="utf-8"))
                        if "forecast" in part:
                            forecasts.append(part["forecast"])
                        elif "forecasts" in part:
                            forecasts.extend(part["forecasts"])
            raw["forecasts"] = forecasts
            return raw
    except Exception:
        pass
    return json.loads(path.read_text(encoding="utf-8"))


def _block_bootstrap_ci(
    diffs: np.ndarray, *, samples: int = 4000, seed: int = 7, level: float = 0.95
) -> dict:
    values = np.asarray(diffs, dtype=float)
    values = values[np.isfinite(values)]
    n = int(values.size)
    if n < 3:
        return {
            "n_blocks": n,
            "mean": None if n == 0 else round(float(values.mean()), 4),
            "ci_low": None,
            "ci_high": None,
            "excludes_zero": None,
        }
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n, size=(int(samples), n))
    means = values[draws].mean(axis=1)
    low = float(np.quantile(means, (1.0 - level) / 2.0))
    high = float(np.quantile(means, 1.0 - (1.0 - level) / 2.0))
    return {
        "n_blocks": n,
        "mean": round(float(values.mean()), 4),
        "ci_low": round(low, 4),
        "ci_high": round(high, 4),
        "excludes_zero": bool(low > 0.0 or high < 0.0),
    }


def paired_policy_evaluation(
    publication_path: Path,
    quantile: float | None,
    baseline_quantile: float | None,
    fuel: str = "e10",
    liters: float = 40.0,
) -> dict:
    """Gepaarte Policy-Evaluierung: gleiche Pfade, nur Quantil variiert.

    Für jede Station und jeden Block wird die Ersparnis (median und net)
    aus ex-post-Minimum vs. erreichbarem Quantil gerechnet, die Differenz
    je Block gebildet und per Tages-Bootstrap bewertet.
    """
    bundle = _load_publication(publication_path)
    forecasts = [
        r
        for r in bundle.get("forecasts", [])
        if r.get("fuel", "").lower() == fuel.lower()
    ]
    # Sammle pro Station × Block die paired differences
    # Wir rechnen direkt auf den Draws, nicht über evaluate_decide — stabiler.
    from app.pside import expected_saving, expected_net_saving

    all_diffs_saving = []
    all_diffs_net = []
    per_station = []
    per_block_rows = []

    for row in forecasts:
        station_id = row.get("station_id")
        draws = row.get("draws_24h") or {}
        minima = draws.get("minima")
        q25 = draws.get("quantile_25")
        q50 = draws.get("quantile_50")
        blocks = draws.get("blocks") or []
        if not minima or not blocks:
            continue
        min(len(blocks), len(minima[0]) if minima else 0)

        # Wähle Quantil-Matrix (unterstützt komprimierte Payloads seit 0.86.0)
        def _decode(payload):
            if isinstance(payload, list):
                return payload
            if (
                isinstance(payload, dict)
                and payload.get("encoding") == "zlib-int32-1e4"
            ):
                try:
                    import base64
                    import struct
                    import zlib

                    b64 = payload.get("minima_b64")
                    rows = payload.get("rows")
                    cols = payload.get("columns")
                    if (
                        not isinstance(b64, str)
                        or not isinstance(rows, int)
                        or not isinstance(cols, int)
                    ):
                        return None
                    packed = base64.b64decode(b64, validate=True)
                    expected = rows * cols * 4
                    inflater = zlib.decompressobj()
                    raw = inflater.decompress(packed, expected + 1)
                    if len(raw) != expected or not inflater.eof or inflater.unused_data:
                        return None
                    flat = struct.unpack(f"<{rows * cols}i", raw)
                    mat = []
                    for r in range(rows):
                        row = []
                        for c in range(cols):
                            v = flat[r * cols + c]
                            row.append(None if v == -2147483648 else v / 10000)
                        mat.append(row)
                    return mat
                except Exception:
                    return None
            return None

        def pick(q):
            if q == 0.25:
                dec = _decode(q25)
                if dec is not None:
                    return dec
            if q == 0.50:
                dec = _decode(q50)
                if dec is not None:
                    return dec
            return minima

        base_mat = pick(baseline_quantile)
        test_mat = pick(quantile)
        anchor = 1.70  # neutraler Anker für Vergleich; echte Ersparnis skaliert linear mit (anchor - min)
        # Falls Station einen letzten Polling-Preis hat, nutze ihn als Anker
        try:
            anchor = float(row.get("last_price") or row.get("price") or 1.70)
        except Exception:
            pass

        for block_idx in range(len(blocks)):
            # Überspringe ungestützte Blöcke (alle NaN/None)
            a_sav = expected_saving(base_mat, block_idx, anchor, liters)
            b_sav = expected_saving(test_mat, block_idx, anchor, liters)
            a_net = expected_net_saving(base_mat, block_idx, anchor, liters)
            b_net = expected_net_saving(test_mat, block_idx, anchor, liters)
            if a_sav is None or b_sav is None:
                continue
            diff = b_sav - a_sav
            diff_net = (
                (b_net - a_net) if (a_net is not None and b_net is not None) else None
            )
            all_diffs_saving.append(diff)
            if diff_net is not None:
                all_diffs_net.append(diff_net)
            per_block_rows.append(
                {
                    "station_id": station_id,
                    "block": block_idx,
                    "block_start": blocks[block_idx].get("start"),
                    "baseline_saving_eur": a_sav,
                    "quantile_saving_eur": b_sav,
                    "delta_saving_eur": round(diff, 4),
                    "baseline_net_eur": a_net,
                    "quantile_net_eur": b_net,
                    "delta_net_eur": round(diff_net, 4)
                    if diff_net is not None
                    else None,
                }
            )
        # Per-Station Mittel
        station_diffs = [
            r["delta_saving_eur"]
            for r in per_block_rows
            if r["station_id"] == station_id
        ]
        if station_diffs:
            per_station.append(
                {
                    "station_id": station_id,
                    "n_blocks": len(station_diffs),
                    "mean_delta_saving_eur": round(float(np.mean(station_diffs)), 4),
                }
            )

    # Block-CI: Tagesblöcke = Station × Block als unabhängige Blöcke (konservativ)
    ci_saving = _block_bootstrap_ci(np.array(all_diffs_saving, dtype=float))
    ci_net = (
        _block_bootstrap_ci(np.array(all_diffs_net, dtype=float))
        if all_diffs_net
        else {
            "n_blocks": 0,
            "mean": None,
            "ci_low": None,
            "ci_high": None,
            "excludes_zero": None,
        }
    )

    verdict = "inconclusive"
    reason = "zu wenig Blöcke für belastbares Urteil (braucht ≥5)"
    if ci_saving["n_blocks"] and ci_saving["n_blocks"] >= 5:
        if ci_saving["ci_low"] is not None and ci_saving["ci_high"] is not None:
            if ci_saving["ci_high"] < 0:
                verdict = "quantile_cheaper"
                reason = "Erreichbares Quantil ist signifikant günstiger (Δ < 0, 95 %-CI ohne 0)"
            elif ci_saving["ci_low"] > 0:
                verdict = "quantile_dearer"
                reason = "Erreichbares Quantil ist signifikant teurer (Δ > 0)"
            else:
                verdict = "no_difference"
                reason = "Kein signifikanter Unterschied (95 %-CI enthält 0)"
    elif ci_saving["n_blocks"] == 0:
        reason = (
            "Keine gepaarten Blöcke (Altveröffentlichung ohne Quantil-Felder? → Δ=0)"
        )

    return {
        "quantile": quantile,
        "baseline_quantile": baseline_quantile,
        "fuel": fuel,
        "liters": liters,
        "per_block": per_block_rows,
        "per_station": per_station,
        "paired": {
            "n_blocks": ci_saving["n_blocks"],
            "delta_saving_eur": ci_saving,
            "delta_net_eur": ci_net,
        },
        "verdict": {"status": verdict, "reason": reason, "min_blocks": 5},
    }


def markdown_report(result: dict) -> str:
    q_label = (
        f"{result['quantile']:.0%}"
        if result["quantile"] is not None
        else "ex-post-Minimum"
    )
    b_label = (
        f"{result['baseline_quantile']:.0%}"
        if result["baseline_quantile"] is not None
        else "ex-post-Minimum"
    )
    lines = [
        f"# A/B Policy: {b_label} (Baseline) vs. {q_label} (Quantil)",
        "",
        f"> {date.today().strftime('%d.%m.%Y')} · gepaart auf identischen Pfaden · {result['fuel']} × {result['liters']} L",
        "",
        f"- Baseline: {b_label}",
        f"- Quantil: {q_label}",
        f"- Blöcke: {result['paired']['n_blocks']}",
        f"- Urteil: **{result['verdict']['status']}** — {result['verdict']['reason']}",
        "",
        "## Paarweise Differenz Δ = Quantil − Baseline je Block",
        "",
        f"- Mean Δ Ersparnis: {result['paired']['delta_saving_eur'].get('mean')} €  CI [{result['paired']['delta_saving_eur'].get('ci_low')}; {result['paired']['delta_saving_eur'].get('ci_high')}] n={result['paired']['delta_saving_eur'].get('n_blocks')}",
        f"- Mean Δ Netto: {result['paired']['delta_net_eur'].get('mean')} €  CI [{result['paired']['delta_net_eur'].get('ci_low')}; {result['paired']['delta_net_eur'].get('ci_high')}]",
        "",
        "Negative Δ bedeutet: erreichbares Quantil zeigt weniger Ersparnis (konservativer) als ex-post-Minimum — erwartbar, da das Minimum die Untergrenze ist.",
        "",
    ]
    if result["per_station"]:
        lines += [
            "## Je Station",
            "",
            "| Station | Blöcke | Mean Δ Ersparnis (€) |",
            "|---|---|---|",
        ]
        for s in result["per_station"]:
            lines.append(
                f"| {s['station_id']} | {s['n_blocks']} | {s['mean_delta_saving_eur']:+.4f} |"
            )
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="Paarweiser Policy-A/B auf identischen Pfaden (Phase 3, WP2)."
    )
    parser.add_argument(
        "--publication",
        type=Path,
        default=Path("runtime/engine/current.json"),
        help="Pfad zur Veröffentlichung (split index oder monolith).",
    )
    parser.add_argument(
        "--quantile",
        type=float,
        default=0.25,
        help="Erreichbares Quantil der Test-Policy (0.25 oder 0.50).",
    )
    parser.add_argument(
        "--baseline",
        type=str,
        default="none",
        help="Baseline-Quantil: 'none' (ex-post-Minimum) oder 0.25/0.50.",
    )
    parser.add_argument("--fuel", type=str, default="e10")
    parser.add_argument("--liters", type=float, default=40.0)
    parser.add_argument("--markdown", type=Path, help="Markdown-Bericht schreiben.")
    parser.add_argument("--json", type=Path, help="JSON-Bericht schreiben.")
    parser.add_argument(
        "--record-dir",
        type=Path,
        help="Verzeichnis für datierte Berichte + ab_latest.json.",
    )
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="Synthetischer Demo-Lauf ohne echte Veröffentlichung.",
    )
    parser.add_argument("--block-samples", type=int, default=4000)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    if args.synthetic:
        print("Synthetic demo: paired policy A/B on 10 draws × 3 blocks")
        q = args.quantile if args.quantile in REACHABLE_QUANTILES else None
        b_raw = (
            args.baseline.strip().lower()
            if isinstance(args.baseline, str)
            else args.baseline
        )
        bq = (
            None
            if str(b_raw).lower() in ("none", "null", "min", "minimum", "off", "")
            else float(str(b_raw).replace(",", "."))
            if str(b_raw)
            .replace(".", "", 1)
            .replace(",", ".", 1)
            .replace("-", "", 1)
            .isdigit()
            else None
        )
        if bq is not None and bq not in REACHABLE_QUANTILES:
            bq = None
        print(f"Test-Policy quantile={q}, baseline={bq} (None=ex-post-Minimum)")
        print("Beide Policys rechnen auf denselben Pfaden — Differenz ist nur Policy.")
        print("Für echte Messung: --publication runtime/engine/current.json verwenden.")
        # Run synthetic evaluation inline
        minima = [[1.60 + 0.01 * i for _ in range(3)] for i in range(10)]
        q25 = [[v + 0.005 for v in row] for row in minima]
        fake_row = {
            "station_id": "synthetic",
            "fuel": args.fuel,
            "draws_24h": {
                "minima": minima,
                "quantile_25": q25,
                "quantile_50": q25,
                "blocks": [
                    {
                        "start": "2026-01-01T00:00:00+00:00",
                        "end": "2026-01-01T02:00:00+00:00",
                    }
                ]
                * 3,
            },
        }
        tmp_pub = Path("/tmp/synth_pub.json")
        tmp_pub.write_text(json.dumps({"forecasts": [fake_row]}, ensure_ascii=False))
        result = paired_policy_evaluation(
            tmp_pub, q, bq, fuel=args.fuel, liters=args.liters
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    q = args.quantile if args.quantile in REACHABLE_QUANTILES else None
    baseline_raw = (
        args.baseline.strip().lower()
        if isinstance(args.baseline, str)
        else args.baseline
    )
    bq = None
    if baseline_raw not in ("none", "null", "min", "minimum", "off", ""):
        try:
            bq = float(str(baseline_raw).replace(",", "."))
            if bq not in REACHABLE_QUANTILES:
                bq = None if bq in (0.0, 1.0) else None
                if bq is not None and bq not in REACHABLE_QUANTILES:
                    bq = None
        except Exception:
            bq = None

    if not args.publication.exists():
        print(f"Veröffentlichung nicht gefunden: {args.publication}", file=sys.stderr)
        print("Tipp: --synthetic für Demo ohne echte Datei.", file=sys.stderr)
        return 2

    result = paired_policy_evaluation(
        args.publication, q, bq, fuel=args.fuel, liters=args.liters
    )
    meta = {
        "tool": "data-tools/ab_policy_backtest.py",
        "phase": "Phase 3 WP2 — erreichbares Fenster-Quantil",
        "publication": str(args.publication),
        "quantile": q,
        "baseline": bq,
    }
    report = {"meta": meta, **result}
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    if args.markdown:
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(markdown_report(result) + "\n", encoding="utf-8")
    if args.record_dir:
        stamp = dt.datetime.now().strftime("%Y-%m-%dT%H%M")
        args.record_dir.mkdir(parents=True, exist_ok=True)
        (args.record_dir / f"ab_policy_{stamp}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (args.record_dir / f"ab_policy_{stamp}.md").write_text(
            markdown_report(result) + "\n", encoding="utf-8"
        )
        (args.record_dir / "ab_latest.json").write_text(
            json.dumps(
                {
                    "tool": meta["tool"],
                    "status": result["verdict"]["status"],
                    "paired": result["paired"],
                    "verdict": result["verdict"],
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    if not args.json and not args.markdown and not args.record_dir:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        print(
            f"\nPaarweise Δ Ersparnis (Quantil − Baseline): {result['paired']['delta_saving_eur'].get('mean')} €  CI [{result['paired']['delta_saving_eur'].get('ci_low')}; {result['paired']['delta_saving_eur'].get('ci_high')}] n={result['paired']['n_blocks']}"
        )
        print(f"Urteil: {result['verdict']['status']} — {result['verdict']['reason']}")
        if result["paired"]["n_blocks"] and result["paired"]["n_blocks"] < 5:
            print("CI: n<5 — kein belastbares Urteil (braucht ≥5 Blöcke).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
