"""Regressionen für stationslokale Amplitude und die Mittagsdiagnose."""

import numpy as np
import pandas as pd
import pytest

from app.decision_event import event_outcome, window_minimum
from app.pside import action_p_better
from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.models import fit, law_rise_diagnostic, law_rise_events, predict
from engine.probabilities import sliding_block_minima


@pytest.mark.parametrize("old_holiday_discount", [False, True])
def test_flat_station_draws_match_settlement(old_holiday_discount):
    cfg = Config(
        train_days=21,
        min_train_days=14,
        bootstrap_samples=100,
        city_subdivs={"Testmarkt": "NW"},
        level_anchor="adaptive",
    )
    origin = pd.Timestamp("2026-12-25 06:00", tz=cfg.timezone)
    index = pd.date_range(
        pd.Timestamp("2026-09-20", tz=cfg.timezone),
        origin,
        freq="5min",
        inclusive="left",
    )
    price = np.full(len(index), 1.729)
    if old_holiday_discount:
        # Alte Feiertage lägen im Feiertagspool, aber nicht im Fit-Fenster.
        price[index.strftime("%m-%d").isin(["10-03", "11-01"])] -= 0.10
    raw = pd.DataFrame(
        {
            "timestamp": index.tz_convert("UTC"),
            "station_id": "flat",
            "city": "Testmarkt",
            "fuel": "e10",
            "price": price,
            "status": "open",
        }
    )
    rows, _ = normalize_observations(raw, cfg)
    model = fit(prepare_series(rows, cfg)[0], origin, cfg)
    end = origin + pd.Timedelta(minutes=115)
    observations = [
        (stamp.to_pydatetime(), 1.729, True)
        for stamp in pd.date_range(origin, end, freq="5min")
    ]
    realized = window_minimum(observations, origin, end)
    assert realized == 1.729
    for kind in ("profile_ar2", "harmonic_ar2"):
        forecast, paths = predict(
            model, kind=kind, shared_draws=True, day_pair=True, return_paths=True
        )
        np.testing.assert_allclose(paths, 1.729, atol=1e-12, rtol=0)
        starts, minima = sliding_block_minima(forecast.index, paths, cfg.timezone)
        assert starts[0] == origin
        for action, y in [("wait", 0.0), ("refuel_now", 1.0)]:
            outcome, _ = event_outcome(action, 1.729, realized)
            assert outcome == ("win" if y else "loss")
            assert action_p_better(minima.tolist(), 0, 1.729, action) == y


@pytest.mark.parametrize("day", ["2026-10-25", "2026-12-14"])
@pytest.mark.parametrize(
    ("previous", "poll", "irregular"),
    [
        ("11:50", "11:54:59", True),
        ("11:50", "11:55:00", False),
        ("12:05", "12:10:00", False),
        ("12:20", "12:25:00", False),
        ("12:25", "12:30:00", False),
        ("12:25", "12:30:01", True),
        ("18:05", "18:10:00", True),
        ("19:40", "19:45:00", True),
        ("11:50", "18:10:00", True),
    ],
)
def test_noon_alarm_uses_local_poll_time(day, previous, poll, irregular):
    cfg = Config()
    observed = pd.DatetimeIndex([f"{day} {previous}", f"{day} {poll}"], tz=cfg.timezone)
    index = observed.tz_convert("UTC").ceil("5min")
    frame = pd.DataFrame({"price": [1.70, 1.75], "observed_at": observed}, index=index)
    diagnostic = law_rise_diagnostic(frame, index, cfg)
    assert diagnostic["law_rise_outside_noon"] == int(irregular)
    assert diagnostic["law_rise_profile"]["days_with_rise"] == int(irregular)
    assert len(law_rise_events(frame, index, cfg)) == int(irregular)
