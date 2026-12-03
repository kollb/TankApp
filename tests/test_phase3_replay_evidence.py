"""Replay evidence must use the same station and time bounds as settlement."""

import pandas as pd

from app.feedback import _realized_min
from app.replay import _settlement_truth, fold_evidence


def test_settlement_truth_includes_only_observed_open_station_prices():
    data = pd.DataFrame(
        {
            "timestamp": pd.to_datetime(
                [
                    "2026-07-01T09:55:00Z",
                    "2026-07-01T10:05:00Z",
                    "2026-07-01T10:10:00Z",
                ],
                utc=True,
            ),
            "station_id": ["other", "other", "own"],
            "status": ["open", "closed", "open"],
            "price": [1.68, 1.00, 1.10],
        }
    )
    observed = _settlement_truth(data, "other")
    assert observed.tolist() == [1.68]
    assert observed.index[0] == pd.Timestamp("2026-07-01T09:55:00Z")
    assert _settlement_truth(data.drop(columns=["status"]), "other").empty


def test_replay_matches_live_alternative_and_slack():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "refuel_elsewhere",
        "station_id": "own",
        "alt_station_id": "other",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    times = pd.to_datetime(
        [
            "2026-07-01T10:30:00Z",
            "2026-07-01T11:30:00Z",
            "2026-07-01T13:00:00Z",
            "2026-07-01T13:05:00Z",
        ],
        utc=True,
    )
    other = pd.Series([1.68, 1.69, 1.67, 1.10], index=times)
    own = pd.Series([1.20] * 4, index=times)
    evidence = fold_evidence(
        snapshot, origin, {"own": own, "other": other}, observed_through=times[-1]
    )

    class Live:
        def series(self, station_id, city, fuel, hours):
            assert station_id == "other"
            return {
                "points": [
                    {"timestamp": t.isoformat(), "price": p, "status": "open"}
                    for t, p in other.items()
                ]
            }

    live = _realized_min(
        Live(),
        "other",
        "city",
        "e10",
        pd.Timestamp(snapshot["window_start"]).to_pydatetime(),
        pd.Timestamp(snapshot["window_end"]).to_pydatetime(),
        pd.Timestamp("2026-07-01T14:00:00Z").to_pydatetime(),
    )
    assert live == 1.67
    assert evidence["p_realized"] == live
    assert evidence["outcome"] == "win"


def test_replay_does_not_use_other_stations_or_out_of_range_prices():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "refuel_elsewhere",
        "station_id": "own",
        "alt_station_id": "other",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    own = pd.Series([1.20], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True))
    later = pd.Series([1.30], index=pd.to_datetime(["2026-07-01T13:05:00Z"], utc=True))
    assert (
        fold_evidence(
            snapshot,
            origin,
            {"own": own, "other": later},
            observed_through=later.index[-1],
        )["reason"]
        == "no_realized_price"
    )
    assert (
        fold_evidence(
            {**snapshot, "alt_station_id": None},
            origin,
            {"own": own},
            observed_through=later.index[-1],
        )["reason"]
        == "no_station"
    )
    assert (
        fold_evidence(
            {**snapshot, "window_start": None},
            origin,
            {"other": later},
            observed_through=later.index[-1],
        )["reason"]
        == "no_window"
    )


def test_replay_does_not_settle_an_export_truncated_before_window_slack():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "wait",
        "station_id": "own",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    observed = pd.Series(
        [1.68], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True)
    )
    truncated = fold_evidence(
        snapshot,
        origin,
        {"own": observed},
        observed_through=pd.Timestamp("2026-07-01T12:59:59Z"),
    )
    assert truncated["reason"] == "incomplete_settlement_window"
    complete = fold_evidence(
        snapshot,
        origin,
        {"own": observed},
        observed_through=pd.Timestamp("2026-07-01T13:00:00Z"),
    )
    assert complete["p_realized"] == 1.68


def test_report_event_is_paired_with_settled_action_and_tie_credit():
    from app.replay import _event_pair_from_evidence, event_scores

    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "refuel_now",
        "station_id": "own",
        "price_now": 1.70,
        "p_source": "verteilung",
        "p_correct": 0.8,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    # Now wins if the eventual discount does not cross the 1 ct threshold.
    prices = pd.Series(
        [1.695], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True)
    )
    evidence = fold_evidence(
        snapshot,
        origin,
        {"own": prices},
        observed_through=pd.Timestamp("2026-07-01T13:00:00Z"),
    )
    assert _event_pair_from_evidence(evidence) == (0.8, 1.0)
    assert _event_pair_from_evidence({"reason": "no_realized_price"}) == (None, None)
    assert _event_pair_from_evidence({**evidence, "outcome": "tie"}) == (0.8, 0.5)
    assert event_scores([0.8], [0.5])["event_brier"] == 0.09
    assert _event_pair_from_evidence(
        {**evidence, "snapshot": {**snapshot, "reachable_quantile": 0.25}}
    ) == (None, None)
