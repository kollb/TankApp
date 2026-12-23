"""Doppelte Zeitstempel je Station dürfen keinen Replay-Fold mehr abbrechen.

Befund: ``ValueError: cannot reindex on an axis with duplicate labels`` an
jedem Tag, weil die Wahrheit hinter dem Ursprung Zeitstempel doppelt trug.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import pandas as pd

from app.replay import (
    dedupe_dataset,
    fold_origins,
    load_holdout,
    run_replay,
    synthetic_holdout,
)
from engine.config import Config
from tests.test_a21_b5_replay import _settings_factory


def _with_duplicates(data: pd.DataFrame, since: str) -> pd.DataFrame:
    """Zweite Influx-Serie: dieselben Zeitpunkte ab ``since`` noch einmal."""
    again = data.loc[pd.to_datetime(data["timestamp"], utc=True) >= since]
    return pd.concat([data, again], ignore_index=True)


def test_csv_with_duplicate_timestamps_scores_every_fold(tmp_path, monkeypatch):
    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=11)
    monkeypatch.setattr("app.refresh.engine_config", lambda settings: cfg)
    clean = synthetic_holdout(days=40, stations=2, seed=3, start="2026-06-01")
    # Vor und hinter dem Ursprung (05.07.): Training und Bewertung betroffen.
    path = tmp_path / "holdout.csv"
    _with_duplicates(clean, "2026-07-04T00:00:00Z").to_csv(path, index=False)

    def replay(data, name):
        return run_replay(
            dataset=data,
            settings_factory=_settings_factory(data),
            cfg=cfg,
            workdir=tmp_path / name,
            origins=fold_origins("2026-07-05", "2026-07-06", cfg, origin_hours=(0.0,)),
            role="synthetic",
            seed=9,
        )

    result = replay(load_holdout(path), "duplicated")
    assert [fold.get("error") for fold in result["folds"]] == [None]
    assert result["folds"][0]["picp95"] is not None

    clean.to_csv(path, index=False)
    assert replay(load_holdout(path), "clean")["overall"] == result["overall"]


def test_influx_export_with_duplicate_points_is_deduplicated(tmp_path, monkeypatch):
    import export_influx
    from app.replay_job import load_dataset

    class Env:
        def validate(self):
            pass

    monkeypatch.setattr(export_influx, "load_config", lambda *a, **k: Env())
    monkeypatch.setattr(export_influx, "station_lookup", lambda *a: {"station-a": {}})
    monkeypatch.setattr(export_influx, "wait_until_ready", lambda *a, **k: None)

    def export(_env, _start, _stop, _lookup, fuel, target, **_kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        point = {
            "timestamp": "2026-07-01T10:00:00+00:00",
            "city": "Stadt",
            "station_id": "station-a",
            "fuel": fuel.upper(),
            "status": "open",
            "source": "influxdb",
        }
        pd.DataFrame([{**point, "price": 1.70}, {**point, "price": 1.72}]).to_csv(
            target, index=False, compression="gzip"
        )
        return {"rows": 2}

    monkeypatch.setattr(export_influx, "export_prices", export)
    factory = _settings_factory(pd.DataFrame({"station_id": ["station-a"]}))
    settings = replace(factory(tmp_path), model_days=30)

    frame, summary = load_dataset(settings, "2026-07-01", "2026-07-03")

    assert summary["duplicates_removed"] == 1
    assert frame["price"].tolist() == [1.72]
    assert frame["timestamp"].iloc[0] == pd.Timestamp(
        dt.datetime(2026, 7, 1, 10, tzinfo=dt.timezone.utc)
    )


def test_dedupe_prefers_influx_then_known_status_then_last_row():
    stamp = pd.Timestamp("2026-07-01T10:00:00Z")
    rows = [
        # Influx schlägt Archiv, auch wenn das Archiv später in der Datei steht.
        ("a", 1.70, "open", "influxdb"),
        ("a", 1.60, "open", "history"),
        # Gemeldete Schließung schlägt eine Zeile ohne Status.
        ("b", None, "closed", "history"),
        ("b", 1.60, None, "history"),
        # Gleichstand: letzte Zeile.
        ("c", 1.70, "open", "influxdb"),
        ("c", 1.72, "open", "influxdb"),
    ]
    data = pd.DataFrame(rows, columns=["station_id", "price", "status", "source"])
    data["timestamp"] = stamp
    data["fuel"] = "E10"

    unique, removed = dedupe_dataset(data)

    assert removed == 3
    prices = unique.set_index("station_id")["price"]
    assert prices["a"] == 1.70
    assert pd.isna(prices["b"])
    assert prices["c"] == 1.72
