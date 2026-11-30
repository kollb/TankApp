"""Parity of numerical fast paths and their reference implementations."""

import numpy as np
import pandas as pd
import pytest

from engine import models, selection, storage
from engine.config import Config
from engine.holidays import holiday_flags


def test_wls_and_profile_parity(monkeypatch):
    rng = np.random.default_rng(41)
    x = np.column_stack((np.ones(500), rng.normal(size=(500, 4))))
    y = x @ np.array([1.0, 0.1, -0.2, 0.3, 0.4]) + rng.normal(0, 0.03, 500)
    weight = rng.uniform(0.1, 1, 500)
    root = np.sqrt(weight)
    np.testing.assert_allclose(
        models._wls_cholesky(x, y, weight),
        np.linalg.lstsq(x * root[:, None], y * root, rcond=None)[0],
        atol=1e-11,
    )
    singular = np.column_stack((x, x[:, 0]))
    np.testing.assert_allclose(
        models._wls_cholesky(singular, y),
        np.linalg.lstsq(singular, y, rcond=None)[0],
        atol=1e-12,
    )
    slots = rng.integers(0, 288, len(y))
    monkeypatch.setattr(models, "METHOD_1_FAST_SOLVERS", False)
    reference = models._profile_level(y, slots)
    monkeypatch.setattr(models, "METHOD_1_FAST_SOLVERS", True)
    np.testing.assert_allclose(
        models._profile_level(y, slots), reference, equal_nan=True
    )


def test_pava_and_quantiles_parity(monkeypatch):
    rng = np.random.default_rng(49)
    values = rng.normal(size=200)
    paths = rng.normal(size=(103, 12))
    paths[:, 0] = np.nan
    paths[3:7, 1] = np.nan
    monkeypatch.setattr(models, "METHOD_2_FAST_BOOTSTRAP", False)
    pava = models.isotonic_decreasing(values)
    quantiles = models._fast_path_quantiles(paths)
    monkeypatch.setattr(models, "METHOD_2_FAST_BOOTSTRAP", True)
    np.testing.assert_array_equal(models.isotonic_decreasing(values), pava)
    np.testing.assert_allclose(
        models._fast_path_quantiles(paths), quantiles, atol=1e-14, equal_nan=True
    )


@pytest.mark.parametrize("half_life", [None, 4.0])
def test_day_bootstrap_parity(monkeypatch, half_life):
    rng = np.random.default_rng(17)
    days = np.repeat(np.arange(12, dtype=float), 20)
    delta = rng.integers(-20, 20, len(days)) / 1000
    delta[2] = np.nan
    monkeypatch.setattr(models, "METHOD_2_FAST_BOOTSTRAP", False)
    expected = selection._day_block_bootstrap(
        delta, days, 150, np.random.default_rng(2), half_life
    )
    monkeypatch.setattr(models, "METHOD_2_FAST_BOOTSTRAP", True)
    actual = selection._day_block_bootstrap(
        delta, days, 150, np.random.default_rng(2), half_life
    )
    for a, b in zip(actual, expected):
        np.testing.assert_array_equal(a, b)


def test_antithetic_draws_reduce_mean_variance():
    cfg = Config()

    def means(antithetic):
        return np.array(
            [
                models.draw_day_blocks(
                    n_forecast_days=1,
                    n_blocks=10,
                    n_samples=40,
                    block_weights=None,
                    shared_draws=False,
                    day_pair=False,
                    cfg=cfg,
                    hours=24,
                    rng=np.random.default_rng(seed),
                    antithetic=antithetic,
                ).mean()
                for seed in range(100)
            ]
        )

    assert np.var(means(True)) < np.var(means(False)) * 0.1


def test_grid_and_json_parity(monkeypatch, tmp_path):
    index = pd.date_range("2026-10-24", periods=700, freq="5min", tz="UTC")
    cfg = Config()
    np.testing.assert_array_equal(
        models.features(index, cfg),
        models.features(index, cfg, local=index.tz_convert(cfg.timezone)),
    )
    first, _ = holiday_flags(index, "HE", cfg.timezone)
    first[:] = -1
    second, _ = holiday_flags(index, "HE", cfg.timezone)
    assert np.all(second >= 0)
    payload = {
        "x": np.array([[1.0, np.nan], [np.inf, -0.0]]),
        "scalar": np.array(np.nan),
        "name": "ä",
        "v": np.int64(4),
    }
    paths = [tmp_path / "old.json", tmp_path / "new.json"]
    monkeypatch.setattr(storage, "METHOD_3_FAST_JSON_SAFE", False)
    size = storage.write_json(paths[0], payload, indent=None)
    monkeypatch.setattr(storage, "METHOD_3_FAST_JSON_SAFE", True)
    assert storage.write_json(paths[1], payload, indent=None) == size
    assert paths[0].read_bytes() == paths[1].read_bytes()
