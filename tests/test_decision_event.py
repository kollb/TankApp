"""Engine-Parität und gemeinsame Ereignisregel für P und Abrechnung."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from app.decide import _p_besser_value
from app.decision_event import (
    event_outcome,
    price_at,
    window_minimum,
)
from app.pside import action_p_better, p_better
from app.replay import decision_scores
from engine.config import Config
from engine.data import normalize_observations, prepare_series

UTC = dt.timezone.utc
STATION = "00000000-0000-4000-8000-000000000001"


def _engine_minimum(observations, start, end):
    raw = pd.DataFrame(
        [
            {
                "timestamp": stamp,
                "station_id": STATION,
                "city": "Test",
                "fuel": "E10",
                "price": price,
                "status": "open" if is_open else "closed",
            }
            for stamp, price, is_open in observations
        ]
    )
    normalized, _ = normalize_observations(raw, Config())
    series = prepare_series(normalized, Config())[0]
    selected = series.frame.loc[
        (series.frame.index >= pd.Timestamp(start))
        & (series.frame.index <= pd.Timestamp(end))
    ]
    values = selected["price"].dropna()
    return float(values.min()) if len(values) else None


@pytest.mark.parametrize(
    "observations",
    [
        # Mehrere Meldungen in derselben Verfügbarkeitszelle: die letzte
        # Eingabezeile gewinnt, auch wenn sie eine Schließung ist.
        [
            (dt.datetime(2026, 7, 1, 13, 1, tzinfo=UTC), 1.70, True),
            (dt.datetime(2026, 7, 1, 13, 2, tzinfo=UTC), 1.80, True),
            (dt.datetime(2026, 7, 1, 13, 3, tzinfo=UTC), None, False),
            (dt.datetime(2026, 7, 1, 13, 30, tzinfo=UTC), 1.79, True),
        ],
        # Frischer Carry vor Fensterbeginn und ein ungültiger Preis als
        # Barriere; die Werte werden nicht aus gefilterten benachbarten Zeilen
        # rekonstruiert.
        [
            (dt.datetime(2026, 7, 1, 12, 58, tzinfo=UTC), 1.70, True),
            (dt.datetime(2026, 7, 1, 13, 20, tzinfo=UTC), float("nan"), True),
            (dt.datetime(2026, 7, 1, 13, 30, tzinfo=UTC), 1.79, True),
        ],
    ],
)
def test_window_minimum_matches_prepare_series_for_repeated_and_invalid_rows(
    observations,
):
    start = dt.datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    end = dt.datetime(2026, 7, 1, 14, 0, tzinfo=UTC)
    assert window_minimum(observations, start, end) == _engine_minimum(
        observations, start, end
    )


@pytest.mark.parametrize("bad_price", [0.0, -1.0, 10.0, True])
def test_window_minimum_rejects_prices_that_the_engine_rejects(bad_price):
    observations = [
        (dt.datetime(2026, 7, 1, 12, 45, tzinfo=UTC), 1.70, True),
        (dt.datetime(2026, 7, 1, 13, 0, tzinfo=UTC), bad_price, True),
        (dt.datetime(2026, 7, 1, 13, 30, tzinfo=UTC), 1.79, True),
    ]
    start = dt.datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    end = dt.datetime(2026, 7, 1, 14, 0, tzinfo=UTC)
    assert window_minimum(observations, start, end) == _engine_minimum(
        observations, start, end
    )
    assert window_minimum(observations, start, end) == 1.79


def test_window_end_is_inclusive_but_later_grid_points_are_not_used():
    observations = [
        (dt.datetime(2026, 7, 1, 13, 30, tzinfo=UTC), 1.79, True),
        (dt.datetime(2026, 7, 1, 14, 0, tzinfo=UTC), 1.60, True),
        (dt.datetime(2026, 7, 1, 14, 1, tzinfo=UTC), 1.50, True),
    ]
    start = dt.datetime(2026, 7, 1, 13, 0, tzinfo=UTC)
    end = dt.datetime(2026, 7, 1, 14, 0, tzinfo=UTC)
    assert window_minimum(observations, start, end) == 1.60


def test_price_at_uses_availability_grid_and_closure_barrier():
    observations = [
        (dt.datetime(2026, 7, 1, 12, 3, tzinfo=UTC), 1.70, True),
        (dt.datetime(2026, 7, 1, 12, 4, tzinfo=UTC), None, False),
        (dt.datetime(2026, 7, 1, 12, 5, tzinfo=UTC), 1.80, True),
    ]
    assert price_at(observations, dt.datetime(2026, 7, 1, 12, 4, tzinfo=UTC)) is None
    assert price_at(observations, dt.datetime(2026, 7, 1, 12, 5, tzinfo=UTC)) == 1.80


def test_wait_and_now_probabilities_use_the_same_threshold_credit():
    minima = [[1.79], [1.80], [1.81]]
    # saving = +1 ct, 0 ct, -1 ct: wait = 0,5/0/0;
    # now = 0,5/1/1. Keine gerundete Komplementärableitung nötig.
    assert p_better(minima, 0, 1.80) == pytest.approx(1 / 6, abs=0.0001)
    assert action_p_better(minima, 0, 1.80, "refuel_now") == pytest.approx(
        5 / 6, abs=0.0001
    )
    assert event_outcome("wait", 1.80, 1.79)[0] == "tie"
    assert event_outcome("refuel_now", 1.80, 1.79)[0] == "tie"


def test_decide_helper_reads_action_aware_probability():
    start = "2026-07-01T13:00:00+00:00"
    draws = {
        "blocks": [{"start": start}],
        "minima": [[1.79], [1.80], [1.81]],
        "stride_minutes": 60,
    }
    assert _p_besser_value(draws, start, 1.80, action="wait") == pytest.approx(
        1 / 6, abs=0.0001
    )
    assert _p_besser_value(draws, start, 1.80, action="refuel_now") == pytest.approx(
        5 / 6, abs=0.0001
    )


def test_replay_missing_status_column_uses_legacy_open_like_the_engine():
    from app.replay import _settlement_truth

    data = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-07-01", periods=2, freq="5min", tz="UTC"),
            "station_id": "a",
            "price": [1.70, 1.60],
        }
    )
    prices = _settlement_truth(data, "a")
    assert prices.tolist() == [1.70, 1.60]


def test_replay_unknown_status_is_a_barrier_not_legacy_open():
    from app.replay import _settlement_truth

    data = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-07-01", periods=2, freq="5min", tz="UTC"),
            "station_id": "a",
            "status": ["open", "unknown"],
            "price": [1.70, 1.60],
        }
    )
    prices = _settlement_truth(data, "a")
    assert prices.iloc[0] == 1.70
    assert pd.isna(prices.iloc[1])


def test_live_status_missing_is_legacy_open_but_unknown_is_a_barrier():
    from app.feedback import _observations

    class Source:
        def series(self, *_args, **_kwargs):
            return {
                "points": [
                    {
                        "timestamp": "2026-07-01T13:00:00Z",
                        "status": "open",
                        "price": 1.70,
                    },
                    {
                        "timestamp": "2026-07-01T13:05:00Z",
                        "status": "unknown",
                        "price": 1.60,
                    },
                    {
                        "timestamp": "2026-07-01T13:10:00Z",
                        "price": 1.50,
                    },
                    {
                        "timestamp": "2026-07-01T13:15:00Z",
                        "status": float("nan"),
                        "price": 1.40,
                    },
                    {
                        "timestamp": "2026-07-01T13:20:00Z",
                        "status": pd.NA,
                        "price": 1.35,
                    },
                    {
                        "timestamp": "2026-07-01T13:25:00Z",
                        "status": pd.NaT,
                        "price": 1.30,
                    },
                ]
            }

    points = _observations(
        Source(),
        "a",
        "Test",
        "e10",
        dt.datetime(2026, 7, 1, 13, 0, tzinfo=UTC),
        dt.datetime(2026, 7, 1, 14, 0, tzinfo=UTC),
    )
    assert [is_open for _stamp, _price, is_open in points] == [
        True,
        False,
        True,
        True,
        True,
        True,
    ]
    # Der unbekannte Status ist eine echte Barriere und kein Altpreis-Carry.
    assert (
        window_minimum(
            points,
            dt.datetime(2026, 7, 1, 13, 5, tzinfo=UTC),
            dt.datetime(2026, 7, 1, 13, 5, tzinfo=UTC),
        )
        is None
    )


def test_elsewhere_regret_uses_arrival_price_not_recommended_window():
    origin = pd.Timestamp("2026-07-01T10:00:00Z")
    full = pd.Series(
        [1.62, 1.69, 1.50],
        index=pd.to_datetime(
            ["2026-07-01T09:58:00Z", "2026-07-01T10:10:00Z", "2026-07-01T11:30:00Z"],
            utc=True,
        ),
    )
    oracle = full.loc[full.index > origin]
    # Ankunft 10:12: der letzte verfügbare Gridzustand ist 1,69. Das
    # empfohlene Fenster 11–12 Uhr und sein späteres Tief von 1,50 dürfen nicht
    # in diese Score-Rate rutschen.
    result = decision_scores(
        "refuel_elsewhere",
        "2026-07-01T10:12:00Z",
        "2026-07-01T10:12:00Z",
        1.70,
        oracle,
        policy_truth=full,
    )
    assert result["net_benefit_ct"] == pytest.approx(1.0)
    assert result["regret_ct"] == pytest.approx(19.0)
