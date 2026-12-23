"""Replay evidence must use the same station and time bounds as settlement."""

import pandas as pd

from app.feedback import _settle_one_snapshot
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
    # Die Schließung ist kein Preis, bleibt aber als Meldung stehen: Sie
    # beendet die Gültigkeit des vorherigen Preises.
    assert observed.iloc[0] == 1.68
    assert pd.isna(observed.iloc[1])
    assert len(observed) == 2
    assert observed.index[0] == pd.Timestamp("2026-07-01T09:55:00Z")
    assert _settlement_truth(data.drop(columns=["status"]), "other").empty


def _live(prices, station="other"):
    class Live:
        def series(self, station_id, city, fuel, hours):
            assert station_id == station
            return {
                "points": [
                    {
                        "timestamp": stamp.isoformat(),
                        "price": None if pd.isna(price) else price,
                        "status": "closed" if pd.isna(price) else "open",
                    }
                    for stamp, price in prices.items()
                ]
            }

    return Live()


def test_replay_and_live_settle_the_trip_that_was_recommended():
    """„Jetzt fahren“ zählt der Preis bei der Ankunft, nicht ein späteres Tief."""
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "id": "s1",
        "emitted_at": origin.isoformat(),
        "action": "refuel_elsewhere",
        "station_id": "own",
        "alt_station_id": "other",
        "city": "city",
        "price_now": 1.70,
        "liters_assumed": 40.0,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
        # 9 km mit 45 km/h: Ankunft nach 12 Minuten.
        "elsewhere_economics": {
            "reference_price": 1.70,
            "detour_km_total_est": 9.0,
            "speed_kmh": 45.0,
            "consumption_l_100km": 7.0,
            "liters_assumed": 40.0,
            "time_value_eur_h": 0.0,
        },
    }
    times = pd.to_datetime(
        ["2026-07-01T09:58:00Z", "2026-07-01T10:10:00Z", "2026-07-01T11:30:00Z"],
        utc=True,
    )
    other = pd.Series([1.62, 1.69, 1.50], index=times)
    evidence = fold_evidence(
        snapshot, origin, {"other": other}, observed_through=times[-1]
    )
    store = {"settlements": []}
    live = _settle_one_snapshot(
        store,
        {"id": "ep"},
        snapshot,
        pd.Timestamp("2026-07-01T14:00:00Z").to_pydatetime(),
        "2026-07-01T14:00:00+00:00",
        _live(other),
    )
    # 1 ct x 40 l deckt den Sprit für 9 km nicht: Die Fahrt lohnte sich nicht.
    assert evidence["p_realized"] == live["p_realized"] == 1.69
    assert evidence["outcome"] == live["outcome"] == "loss"


def test_replay_does_not_use_other_stations_or_out_of_range_prices():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    snapshot = {
        "emitted_at": origin.isoformat(),
        "action": "wait",
        "station_id": "own",
        "price_now": 1.70,
        "window_start": "2026-07-01T11:00:00Z",
        "window_end": "2026-07-01T12:00:00Z",
    }
    other = pd.Series([1.20], index=pd.to_datetime(["2026-07-01T11:30:00Z"], utc=True))
    # Fünf Minuten nach Fensterende: gehört nicht zum versprochenen Ereignis.
    later = pd.Series([1.30], index=pd.to_datetime(["2026-07-01T12:05:00Z"], utc=True))

    def reason(changes, truth):
        return fold_evidence(
            {**snapshot, **changes}, origin, truth, observed_through=later.index[-1]
        )["reason"]

    assert reason({}, {"own": later, "other": other}) == "no_realized_price"
    assert reason({"station_id": None}, {"other": other}) == "no_station"
    assert reason({"window_start": None}, {"own": later}) == "no_window"


def test_replay_does_not_settle_an_export_truncated_inside_the_window():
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
        observed_through=pd.Timestamp("2026-07-01T11:59:59Z"),
    )
    assert truncated["reason"] == "incomplete_settlement_window"
    complete = fold_evidence(
        snapshot,
        origin,
        {"own": observed},
        observed_through=pd.Timestamp("2026-07-01T12:00:00Z"),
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
