import time
import warnings

import numpy as np
import pytest

from engine.probabilities import block_quantile


@pytest.mark.parametrize("quantile", [0, 0.25, 0.5, 0.73, 1])
def test_quantile_matches_row_reference_with_missing_values(quantile):
    rng = np.random.default_rng(10)
    paths = rng.normal(size=(35, 96))
    paths[rng.random(paths.shape) < 0.2] = np.nan
    paths[0, :] = np.nan
    ids = np.repeat([0, 2, 3, 5], 24)
    expected = np.full((len(paths), 6), np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for block in (0, 2, 3, 5):
            expected[:, block] = np.apply_along_axis(
                np.nanquantile, 1, paths[:, ids == block], quantile
            )
    actual = block_quantile(paths, ids, quantile)
    assert np.allclose(actual, expected, atol=1e-9, rtol=0, equal_nan=True)


def test_quantile_2000_paths_is_fast():
    paths = np.random.default_rng(3).normal(size=(2000, 96))
    paths[::7, ::5] = np.nan
    ids = np.repeat(np.arange(4), 24)
    start = time.perf_counter()
    block_quantile(paths, ids)
    assert time.perf_counter() - start < 0.5


def test_float32_rounding_and_infinity_follow_numpy():
    rng = np.random.default_rng(8)
    paths = (rng.normal(size=(50, 24)) * 100_000).astype(np.float32)
    paths[0, 0] = np.inf
    paths[1, :] = np.nan
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        expected = np.nanquantile(paths, 0.73, axis=1)
        actual = block_quantile(paths, np.zeros(24, dtype=int), 0.73)[:, 0]
    assert np.allclose(actual, expected, rtol=0, atol=1e-9, equal_nan=True)
