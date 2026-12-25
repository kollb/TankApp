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


def test_read_only_station_replay_pairs_saved_events(tmp_path):
    from dataclasses import asdict
    import json
    from pathlib import Path
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = root / "data-tools/replay_station_probability.py"
    cfg = Config(train_days=14, min_train_days=7, bootstrap_samples=100)
    origin = pd.Timestamp("2026-09-05T06:00:00Z")
    index = pd.date_range(origin - pd.Timedelta(days=15), periods=16 * 288, freq="5min")
    history = tmp_path / "prices.csv.gz"
    pd.DataFrame(
        {
            "timestamp": index,
            "station_id": "flat",
            "fuel": "E10",
            "city": "Testmarkt",
            "status": "open",
            "price": np.where(index < origin, 1.729, 1.50),
        }
    ).to_csv(history, index=False)
    config = tmp_path / "config.json"
    config.write_text(json.dumps(asdict(cfg)))
    context = {
        "fuel": "e10",
        "calibration_mode": "raw",
        "decision_contract": "decision-v2-sliding-60m",
        "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default+level_anchor=adaptive+level_offsets=step_adjusted",
        "regime_ref": "2026-07-01T00:00",
    }
    start = origin + pd.Timedelta(hours=1)
    event = {
        "id": "replay-1",
        "source": "replay",
        "replay_origin": origin.isoformat(),
        "settlement_contract": "decision-event-v4",
        "outcome": "loss",
        "p_emit": 1.729,
        "p_realized": 1.729,
        "gate_context": context,
        "snapshot": {
            "id": "snapshot-1",
            "source": "replay",
            "station_id": "flat",
            "fuel": "e10",
            "action": "wait",
            "p_correct": 0.95,
            "p_source": "verteilung",
            "emitted_at": start.isoformat(),
            "window_start": start.isoformat(),
            "window_end": (start + pd.Timedelta(minutes=115)).isoformat(),
            "gate_context": context,
        },
    }
    missing = {
        **event,
        "id": "replay-2",
        "replay_origin": None,
        "snapshot": {**event["snapshot"], "id": "snapshot-2"},
    }
    short = {
        **event,
        "id": "replay-3",
        "replay_origin": (index[0] + pd.Timedelta(days=2)).isoformat(),
        "snapshot": {**event["snapshot"], "id": "snapshot-3"},
    }
    no_history = {
        **event,
        "id": "replay-4",
        "replay_origin": index[0].isoformat(),
        "snapshot": {**event["snapshot"], "id": "snapshot-4"},
    }
    store = tmp_path / "store.json"
    original = json.dumps(
        {"replay": {"settlements": [event, missing, short, no_history]}}
    )
    store.write_text(original)
    result = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                str(script),
                "--history",
                str(history),
                "--store",
                str(store),
                "--config",
                str(config),
                "--pair",
                str(root),
                str(root),
                "--station",
                "flat",
            ],
            text=True,
        )
    )
    assert result["cohort_n"] == result["selected_n"] == 4
    assert result["paired_n"] == 1
    group = result["groups"]["wait_stored_80_100"]
    assert group["flat_n"] == 1  # Der Preissturz ab dem Cutoff bleibt draußen.
    assert group["baseline_matches_stored_n"] == 0
    assert group["after"] == {"mean_p": 0.0, "bias_y_minus_p": 0.0, "brier": 0.0}
    assert "Fit-Cutoff fehlt" in result["cases"][1]["after"]["error"]
    skipped = result["cases"][2]["after"]
    assert skipped["error"] == "Unzureichende Trainingsabdeckung"
    assert skipped["training_unique_prices"] == 1
    assert skipped["training_days"] < skipped["train_days_required"]
    assert (
        result["cases"][3]["after"]["error"]
        == "Export hat keine Stationsmeldung vor dem Fit-Cutoff"
    )
    assert result["coverage"]["wait_stored_80_100"] == {
        "selected_n": 4,
        "unpaired_n": 3,
        "unpaired_flat_observed_n": 1,
        "unpaired_variable_observed_n": 0,
        "unpaired_without_training_prices_n": 2,
    }
    assert store.read_text() == original


def test_nas_archive_logs_do_not_corrupt_gzip(tmp_path):
    import gzip
    from pathlib import Path
    import subprocess
    import sys

    script = (
        Path(__file__).resolve().parents[1]
        / "data-tools/run_station_probability_nas.sh"
    ).read_text()
    payload = script.split("<<'PYTHON'\n", 1)[1].split("\nPYTHON\n", 1)[0]
    setup = f"""
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
import pandas as pd
root = Path({str(tmp_path)!r})
(root / "replay").mkdir()
(root / "replay/history_e10.csv.gz").touch()
(root / "feedback").mkdir()
(root / "feedback/store.json").write_text('{{"replay":{{"settlements":[{{"fuel":"e10","replay_origin":"2026-09-01T06:00:00Z"}}]}}}}')
@dataclass
class Settings:
    runtime: Path = root
    data: Path = root
    khpv_path: Path | None = None
    from_env = staticmethod(lambda: Settings())
def archive(settings, live, **kwargs):
    print("model archive progress", flush=True)
    return live, {{}}
for name, members in {{
    "app.config": dict(Settings=Settings, engine_config=lambda _: SimpleNamespace(train_days=42)),
    "app.replay": dict(load_holdout=lambda *a, **k: pd.DataFrame({{"timestamp": pd.to_datetime(["2026-09-01T06:00:00Z"])}})),
    "app.replay_job": dict(_with_archive=archive),
}}.items():
    sys.modules[name] = ModuleType(name)
    vars(sys.modules[name]).update(members)
"""
    result = subprocess.run(
        [sys.executable, "-c", setup + payload], check=True, capture_output=True
    )
    assert b"model archive progress" in result.stderr
    assert gzip.decompress(result.stdout).decode().startswith("timestamp\n2026-09-01")
