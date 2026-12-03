"""Isolated paired, point-in-time counterfactual policy evaluation.

The evaluator never writes gate evidence. A fold publishes once and evaluates
all variants against that one publication and one empty scratch ledger. A
fixed causal execution rule purchases at the first observed open price at or
below the forecast target, otherwise at the deadline using a fresh quote. It
is a simulation, not an observed user fill or a production release.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

POLICIES = ("minimum", "q25", "q50")
MAX_QUOTE_AGE_MINUTES = 10
MIN_DAYS = 30
MIN_COVERAGE = 0.90


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _timestamp(value: Any) -> pd.Timestamp | None:
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp) or stamp.tzinfo is None:
            return None
        return stamp.tz_convert("UTC")
    except (ValueError, TypeError, OverflowError):
        return None


def _validate_path_order(matrices: list[list[list[Any]]]) -> None:
    """Same cells and monotonic time statistics; malformed payload fails closed."""
    for rows in zip(*matrices, strict=True):
        for values in zip(*rows, strict=True):
            if all(value is None for value in values):
                continue
            numeric = [_number(value) for value in values]
            if any(value is None for value in numeric):
                raise ValueError("inconsistent_draw_support")
            if numeric[0] > numeric[1] + 0.00011 or numeric[1] > numeric[2] + 0.00011:
                raise ValueError("inconsistent_draw_order")


def validate_publication(bundle: dict, fuel: str) -> None:
    """Reject missing/unaligned candidate payloads, never silently use minima."""
    from .decide import _decode_quantile_payload, _sliding_draws

    rows = [
        r
        for r in bundle.get("forecasts", [])
        if str(r.get("fuel", "")).lower() == fuel.lower()
    ]
    if not rows:
        raise ValueError("missing_forecasts")
    for row in rows:
        draws = row.get("draws_24h") or {}
        minima = draws.get("minima")
        blocks = draws.get("blocks") or []
        if not isinstance(minima, list) or not minima or not blocks:
            raise ValueError("missing_minimum_draws")
        shape = [len(r) for r in minima]
        if any(n != len(blocks) for n in shape):
            raise ValueError("unaligned_minimum_draws")
        matrices = [minima]
        for key in ("quantile_25", "quantile_50"):
            payload = draws.get(key)
            matrix = (
                payload
                if isinstance(payload, list)
                else _decode_quantile_payload(payload)
            )
            if (
                not isinstance(matrix, list)
                or len(matrix) != len(minima)
                or any(not isinstance(r, list) or len(r) != len(blocks) for r in matrix)
            ):
                raise ValueError("missing_or_unaligned_" + key)
            matrices.append(matrix)
        _validate_path_order(matrices)
        if "sliding" in draws:
            base = _sliding_draws(draws)
            if base is None:
                raise ValueError("invalid_sliding_minimum")
            sliding_matrices = [base["minima"]]
            for key in ("sliding_q25", "sliding_q50"):
                candidate = _sliding_draws(
                    {"sliding": draws.get(key), "n": draws.get("n")}
                )
                if (
                    candidate is None
                    or candidate["blocks"] != base["blocks"]
                    or candidate["step_minutes"] != base["step_minutes"]
                    or len(candidate["minima"]) != len(base["minima"])
                ):
                    raise ValueError("missing_or_unaligned_" + key)
                sliding_matrices.append(candidate["minima"])
            _validate_path_order(sliding_matrices)


def _station_quotes(dataset: pd.DataFrame, station: str, fuel: str) -> pd.DataFrame:
    mask = dataset["station_id"].astype(str) == str(station)
    if "fuel" in dataset.columns:
        mask &= dataset["fuel"].astype(str).str.lower() == fuel.lower()
    return dataset.loc[mask].sort_values("timestamp", kind="stable")


def _short_observed_dip(quotes: pd.DataFrame, anchor: float) -> bool:
    """A sampled discount followed by recovery within ten minutes, not inferred gaps."""
    low_since = None
    previous = None
    for _, row in quotes.iterrows():
        stamp = row["timestamp"]
        price = _number(row.get("price"))
        if str(row.get("status", "")).lower() != "open" or price is None:
            low_since = None
            previous = None
            continue
        if previous is not None and stamp - previous > pd.Timedelta(minutes=10):
            low_since = None
        if price <= anchor - 0.01 + 1e-9:
            if low_since is None:
                low_since = stamp
        elif low_since is not None:
            if stamp - low_since <= pd.Timedelta(minutes=10):
                return True
            low_since = None
        previous = stamp
    return False


def execute(
    snapshot: dict, dataset: pd.DataFrame, origin: pd.Timestamp, fuel: str
) -> dict:
    """Execute a precommitted, causal purchase rule; missing quotes stay missing."""
    anchor = _number(snapshot.get("price_now"))
    liters = _number(snapshot.get("liters_assumed"))
    if anchor is None or liters is None or "status" not in dataset.columns:
        return {"reason": "missing_anchor_liters_or_status"}
    initial = _station_quotes(dataset, snapshot.get("station_id"), fuel)
    initial = initial.loc[initial["timestamp"] < origin]
    if initial.empty:
        return {"reason": "missing_initial_quote"}
    last_initial = initial.iloc[-1]
    initial_price = _number(last_initial.get("price"))
    if (
        str(last_initial.get("status", "")).lower() != "open"
        or initial_price is None
        or abs(initial_price - anchor) > 0.0011
        or origin - last_initial["timestamp"]
        > pd.Timedelta(minutes=MAX_QUOTE_AGE_MINUTES)
    ):
        return {"reason": "stale_or_mismatched_initial_quote"}
    action = snapshot.get("action")
    blockers = [b for b in snapshot.get("blocking_reasons", []) if b != "m7_pending"]
    if blockers or action in ("no_advice", "refuel_now"):
        return {
            "action": "no_advice" if blockers else action,
            "saving_eur": 0.0,
            "saving_ct": 0.0,
            "purchase_at": origin.isoformat(),
            "short_dip_false": False,
        }
    if action == "refuel_elsewhere":
        alt = snapshot.get("alt_station_id")
        economics = snapshot.get("elsewhere_economics") or {}
        if not alt:
            return {"reason": "missing_alternative"}
        # Zero detour is valid; reject unknown route economics rather than invent it.
        try:
            km = float(economics["detour_km_total_est"])
            consumption = float(economics["consumption_l_100km"])
            speed = float(economics["speed_kmh"])
            time_value = float(economics["time_value_eur_h"])
            if (
                not all(math.isfinite(x) for x in (km, consumption, speed, time_value))
                or km < 0
                or consumption <= 0
                or speed <= 0
                or time_value < 0
            ):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            return {"reason": "missing_route_economics"}
        # Konservativer fixer Ankunftszeitpunkt: gesamte angenommene Umwegzeit.
        # Der Kaufpreis wird erst dort beobachtet; der Entscheidungspreis von
        # vor der Abfahrt darf nicht als garantierter Kaufpreis gelten.
        arrival = origin + pd.Timedelta(hours=km / speed)
        if dataset["timestamp"].max() < arrival:
            return {"reason": "incomplete_alternative_arrival"}
        quotes = _station_quotes(dataset, alt, fuel)
        quotes = quotes.loc[quotes["timestamp"] <= arrival]
        if quotes.empty:
            return {"reason": "missing_alternative_quote"}
        last = quotes.iloc[-1]
        price = _number(last.get("price"))
        age = arrival - last["timestamp"]
        if (
            str(last.get("status", "")).lower() != "open"
            or price is None
            or age > pd.Timedelta(minutes=MAX_QUOTE_AGE_MINUTES)
        ):
            return {"reason": "stale_or_closed_alternative"}
        from .route import net_economics

        result = net_economics(
            anchor, price, liters, km, consumption, speed, time_value
        )
        net = float(result["net_eur"])
        return {
            "action": action,
            "saving_eur": net,
            "saving_ct": net / liters * 100,
            "purchase_at": arrival.isoformat(),
            "short_dip_false": False,
        }
    if action != "wait":
        return {"reason": "unknown_action"}
    start, end = (
        _timestamp(snapshot.get("window_start")),
        _timestamp(snapshot.get("window_end")),
    )
    target = _number(snapshot.get("expected_min_price"))
    if start is None or end is None or end < start or start < origin or target is None:
        return {"reason": "invalid_window_or_target"}
    if dataset["timestamp"].max() < end:
        return {"reason": "incomplete_window"}
    quotes = _station_quotes(dataset, snapshot.get("station_id"), fuel)
    quotes = quotes.loc[(quotes["timestamp"] >= start) & (quotes["timestamp"] <= end)]
    if quotes.empty:
        return {"reason": "no_window_quotes"}
    price = None
    bought_at = None
    for _, row in quotes.iterrows():
        value = _number(row.get("price"))
        if str(row.get("status", "")).lower() != "open" or value is None:
            continue
        if price is None and value <= target:
            price, bought_at = value, row["timestamp"]
    # No target hit: buy at the fixed deadline, not at an ex-post minimum.
    if price is None:
        last = quotes.iloc[-1]
        if str(last.get("status", "")).lower() != "open" or end - last[
            "timestamp"
        ] > pd.Timedelta(minutes=MAX_QUOTE_AGE_MINUTES):
            return {"reason": "no_fresh_open_deadline_quote"}
        price = _number(last.get("price"))
        if price is None:
            return {"reason": "invalid_deadline_price"}
        bought_at = end
    saving_ct = (anchor - price) * 100
    # A dip after the purchase cannot have caused a missed recommendation.
    # Only observed recoveries by the purchase instant belong to this outcome.
    observed_before_purchase = quotes.loc[quotes["timestamp"] <= bought_at]
    short_false = (
        _short_observed_dip(observed_before_purchase, anchor) and saving_ct < 1.0 - 1e-9
    )
    return {
        "action": action,
        "saving_eur": (anchor - price) * liters,
        "saving_ct": saving_ct,
        "purchase_at": bought_at.isoformat(),
        "purchase_price": price,
        "short_dip_false": short_false,
    }


def evaluate_fold(*, live, publication, params, origin, dataset, fuel) -> dict:
    from .decide import _evaluate_decide

    validate_publication(publication, fuel)
    arms = {}
    for policy in (*POLICIES, "legacy_risk"):
        response = _evaluate_decide(live, params, research_policy=policy)
        if response.get("error_code") or not isinstance(
            response.get("_research_snapshot"), dict
        ):
            raise ValueError(
                "decision_failed:" + str(response.get("error_code") or policy)
            )
        snapshot = response["_research_snapshot"]
        if snapshot.get("window_start") and response.get(
            "_research_draw_scope"
        ) not in (
            "whole_published_block",
            "suffix_artifact"
            if policy in ("minimum", "legacy_risk")
            else "whole_published_block",
        ):
            raise ValueError("incomparable_window_draw_scope:" + policy)
        result = execute(snapshot, dataset, origin, fuel)
        arms[policy] = {
            "result": result,
            "snapshot": snapshot,
            "risk": response["decision_policy"]["risk"],
        }
    return {"origin": origin.isoformat(), "arms": arms}


def summarize(folds: list, *, role: str, seed: int = 7, samples: int = 4000) -> dict:
    """Paired day-block bootstrap; inconclusive is the fail-closed default."""
    pairs = [
        f
        for f in folds
        if not f.error
        and f.research
        and all("saving_eur" in f.research["arms"][p]["result"] for p in POLICIES)
    ]
    days = sorted({f.day for f in pairs})
    coverage = len(pairs) / len(folds) if folds else 0.0
    exclusions: dict[str, int] = {}
    for fold in folds:
        if fold.error:
            exclusions["fold_error"] = exclusions.get("fold_error", 0) + 1
        elif not fold.research:
            exclusions["missing_research"] = exclusions.get("missing_research", 0) + 1
        else:
            for policy, arm in fold.research["arms"].items():
                reason = arm["result"].get("reason")
                if reason:
                    key = f"{policy}:{reason}"
                    exclusions[key] = exclusions.get(key, 0) + 1
    result = {
        "role": role,
        "folds_failed": sum(bool(f.error) for f in folds),
        "exclusion_reasons_by_arm": exclusions,
        "n_folds": len(folds),
        "paired_folds": len(pairs),
        "paired_days": len(days),
        "coverage": coverage,
        "candidates": {},
        "automatic_release": False,
        "limitations": [
            "Gepaarte Shadow-Tabellenaktion; M7 hypothetisch freigegeben, übrige Sperren gelten.",
            "Kausal simulierte Käufe, keine echten Tankbelege; unvollständige Paarungen ausgeschlossen.",
            "Leerer Scratch-Ledger je Fold; keine persönliche Hysteresehistorie.",
            "Zeitpunkt der letzten Beobachtung beweist keine Lückenfreiheit.",
            "Tages-Bootstrap berücksichtigt keine längere zeitliche Abhängigkeit.",
            "Stationsmetadaten können aus dem aktuellen Export-Polling stammen und sind nicht zwingend historisch belegt.",
            "Der Alt-Neu-Vergleich rekonstruiert nur die alte Risikokappung bei sonst identischen aktuellen Eingaben; er ist kein vollständiger Vergleich zweier Softwarestände.",
            "Gleiche Eingabedaten, Modellparameter und Startzustand wie im Betrieb sind nicht automatisch nachgewiesen.",
        ],
    }
    rng = np.random.default_rng(seed)
    day_indexes = {d: [i for i, f in enumerate(pairs) if f.day == d] for d in days}
    for candidate in ("q25", "q50"):
        baseline = [f.research["arms"]["minimum"]["result"] for f in pairs]
        variant = [f.research["arms"][candidate]["result"] for f in pairs]
        differences = np.asarray(
            [v["saving_eur"] - b["saving_eur"] for b, v in zip(baseline, variant)],
            dtype=float,
        )
        means = []
        if len(days) >= 2:
            for _ in range(samples):
                picked = rng.integers(0, len(days), len(days))
                idx = [i for pick in picked for i in day_indexes[days[pick]]]
                means.append(float(differences[idx].mean()))
        # Two prespecified candidate comparisons: Bonferroni 97.5% per
        # comparison (family-wise 95%), while resampling whole days.
        ci = [float(x) for x in np.percentile(means, [1.25, 98.75])] if means else None

        def metrics(rows):
            n = len(rows)
            return {
                "mean_saving_eur": float(np.mean([r["saving_eur"] for r in rows]))
                if n
                else None,
                "mean_saving_ct_per_liter": float(
                    np.mean([r["saving_ct"] for r in rows])
                )
                if n
                else None,
                "loss_rate": sum(r["saving_eur"] < -1e-9 for r in rows) / n
                if n
                else None,
                "recommendation_rate": sum(r["action"] != "no_advice" for r in rows) / n
                if n
                else None,
                "wait_rate": sum(r["action"] == "wait" for r in rows) / n
                if n
                else None,
                "short_dip_false_rate": sum(r["short_dip_false"] for r in rows) / n
                if n
                else None,
            }

        qualifies = (
            role == "acceptance"
            and len(days) >= MIN_DAYS
            and coverage >= MIN_COVERAGE
            and ci is not None
            and ci[0] > 0
        )
        result["candidates"][candidate] = {
            "baseline": metrics(baseline),
            "candidate": metrics(variant),
            "paired_mean_delta_eur": float(differences.mean())
            if len(differences)
            else None,
            "day_block_ci97_5_eur": ci,
            "action_disagreement_count": sum(
                b["action"] != v["action"] for b, v in zip(baseline, variant)
            ),
            "status": "positive_evidence" if qualifies else "inconclusive",
            "automatic_release": False,
        }
    # Separate pairs: a missing quantile must not invalidate a usable risk
    # comparison. This is descriptive, not an automatic release decision.
    risk_pairs = [
        f
        for f in folds
        if not f.error
        and f.research
        and all(
            "saving_eur" in f.research["arms"].get(p, {}).get("result", {})
            for p in ("legacy_risk", "minimum")
        )
    ]
    old = [f.research["arms"]["legacy_risk"]["result"] for f in risk_pairs]
    new = [f.research["arms"]["minimum"]["result"] for f in risk_pairs]
    risk_days = sorted({f.day for f in risk_pairs})
    risk_diffs = np.asarray(
        [n["saving_eur"] - o["saving_eur"] for o, n in zip(old, new)], dtype=float
    )
    risk_means = []
    if len(risk_days) >= 2:
        risk_indexes = {
            day: [i for i, fold in enumerate(risk_pairs) if fold.day == day]
            for day in risk_days
        }
        for _ in range(samples):
            picked = rng.integers(0, len(risk_days), len(risk_days))
            indices = [i for pick in picked for i in risk_indexes[risk_days[pick]]]
            risk_means.append(float(risk_diffs[indices].mean()))
    result["risk_comparison"] = {
        "baseline": metrics(old),
        "candidate": metrics(new),
        "paired_folds": len(risk_pairs),
        "paired_days": len(risk_days),
        "coverage": len(risk_pairs) / len(folds) if folds else 0.0,
        "paired_mean_delta_eur": float(risk_diffs.mean()) if len(risk_diffs) else None,
        "day_block_ci95_eur": [float(x) for x in np.percentile(risk_means, [2.5, 97.5])]
        if risk_means
        else None,
        "action_disagreement_count": sum(
            o["action"] != n["action"] for o, n in zip(old, new)
        ),
        "status": "descriptive_only",
        "automatic_release": False,
    }
    return result
