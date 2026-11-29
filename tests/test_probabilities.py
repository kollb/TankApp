"""P-Seite des Workers: engine/probabilities.py (Konzept §4.1–4.3).

Die Draw-Reduktion (2-h-Block-Minima + Nowcast) muss deterministisch,
chronologisch und NaN-sauber sein: „P = 0“ (alle Draws unter der Schwelle)
ist etwas anderes als „keine Aussage“ (ungestützter Block → NaN).
"""

import numpy as np
import pandas as pd

from engine.probabilities import (
    BLOCK_MINUTES,
    block_ids,
    block_minima,
    block_starts,
    nowcast_draws,
)


def _index(hours=24, start="2026-08-01T00:00", tz="Europe/Berlin"):
    return pd.date_range(start, periods=hours * 12, freq="5min", tz=tz)


def test_block_ids_are_chronological_two_hour_grid():
    index = _index(6)  # 6 h → 3 Blöcke à 2 h
    ids = block_ids(index, "Europe/Berlin", BLOCK_MINUTES)
    assert ids.shape == (len(index),)
    assert int(ids.min()) == 0 and int(ids.max()) == 2
    # Der erste Zeitpunkt gehört zu Block 0, der letzte zu Block 2.
    assert ids[0] == 0
    assert ids[-1] == 2
    # Innerhalb eines 2-h-Blocks ist der Index konstant.
    assert np.all(ids[0:23] == 0)  # 00:00–01:55


def test_block_starts_match_blocks_and_are_utc():
    index = _index(6)
    ids = block_ids(index, "Europe/Berlin", BLOCK_MINUTES)
    starts = block_starts(index, "Europe/Berlin", BLOCK_MINUTES)
    assert len(starts) == int(ids.max()) + 1
    # Europe/Berlin am 01.08.2026 ist UTC+2 → 00:00 lokal = 22:00 UTC.
    assert starts[0].isoformat() == "2026-07-31T22:00:00+00:00"
    assert str(starts.tz) == "UTC"


def test_block_ids_empty_input():
    ids = block_ids(pd.DatetimeIndex([], tz="Europe/Berlin"), "Europe/Berlin")
    assert ids.size == 0
    starts = block_starts(pd.DatetimeIndex([], tz="Europe/Berlin"), "Europe/Berlin")
    assert len(starts) == 0


def test_dst_spring_and_autumn_keep_utc_identity_and_both_folds():
    """23-/25-hour forecasts never use ambiguous local ``floor`` values."""
    for start in ("2026-03-28T22:00:00Z", "2026-10-24T22:00:00Z"):
        index = pd.date_range(start, periods=25 * 12, freq="5min", tz="UTC")
        ids = block_ids(index, "Europe/Berlin", BLOCK_MINUTES)
        starts = block_starts(index, "Europe/Berlin", BLOCK_MINUTES)
        assert ids.shape == (len(index),)
        assert np.all(np.diff(ids) >= 0)
        assert len(starts) == int(ids.max()) + 1
        assert starts.is_monotonic_increasing
        assert str(starts.tz) == "UTC"

    autumn = pd.date_range("2026-10-25T00:00:00Z", periods=25, freq="5min", tz="UTC")
    autumn_ids = block_ids(autumn, "Europe/Berlin", BLOCK_MINUTES)
    # 02:00 CEST and 02:00 CET are distinct UTC blocks, not a merged hour.
    assert autumn_ids[0] != autumn_ids[-1]
    assert len(block_starts(autumn, "Europe/Berlin", BLOCK_MINUTES)) == 2


def test_block_minima_shape_nan_semantics_and_values():
    # 3 Blöcke à 2 Zeitpunkte: Block 0 = [1, 3], Block 1 = [2, 1], Block 2 = [5, 9].
    paths = np.array([[1.0, 3.0, 2.0, 1.0, 5.0, 9.0]])
    ids = np.array([0, 0, 1, 1, 2, 2])
    minima = block_minima(paths, ids)
    assert minima.shape == (1, 3)
    np.testing.assert_allclose(minima, [[1.0, 1.0, 5.0]])


def test_block_minima_nan_block_stays_nan_not_zero():
    # Block 1 ist komplett NaN → NaN (keine Aussage), nicht 0.
    paths = np.array([[1.0, 2.0, np.nan, np.nan]])
    ids = np.array([0, 0, 1, 1])
    minima = block_minima(paths, ids)
    np.testing.assert_allclose(minima[0], [1.0, np.nan])


def test_block_minima_ignores_nan_within_supported_block():
    paths = np.array([[3.0, np.nan, 1.5, 2.0]])
    ids = np.array([0, 0, 0, 0])
    minima = block_minima(paths, ids)
    np.testing.assert_allclose(minima[0], [1.5])


def test_block_minima_empty_input():
    minima = block_minima(np.empty((0, 0)), np.array([], dtype=int))
    assert minima.shape == (0, 0)
    minima = block_minima(np.empty((3, 0)), np.array([], dtype=int))
    assert minima.shape == (3, 0)


def test_nowcast_draws_first_column_and_empty_columns():
    paths = np.array([[1.0, 2.0], [3.0, 4.0], [5.0, 6.0]])
    np.testing.assert_allclose(nowcast_draws(paths), [1.0, 3.0, 5.0])
    empty = nowcast_draws(np.empty((3, 0)))
    assert empty.shape == (3,)
    assert np.isnan(empty).all()


def test_upper_quantiles_after_noon_do_not_spike_under_raw_regime_short_or_night_outliers():
    """Paket 1 Regression: Q75/Q90/Q975 nach 12:00 bleiben im Rahmen (<= 15 ct/L über Median).

    Prüft ``calibration_mode: "raw"`` mit ``bootstrap_ew_half_life_days = 7.0``
    (regime_short) über:
    1) historischen Preisrückgang (2,03 -> 1,73 EUR/L vor 12 Tagen),
    2) vorübergehenden +30 ct-Schub im 42-Tage-Fenster,
    3) spärliche/atypische Nacht-Ausreißer (2,05 EUR/L bei sonst geschlossener Nacht).
    """
    from engine.config import Config
    from engine.data import normalize_observations, prepare_series
    from engine.models import fit, predict

    cfg = Config(
        timezone="Europe/Berlin",
        train_days=42,
        min_train_days=7,
        min_slot_days=7,
        bootstrap_samples=300,
        bootstrap_ew_half_life_days=7.0,
    )
    idx = pd.date_range("2026-06-15T00:00:00+02:00", periods=45 * 288, freq="5min")
    hour = np.asarray(idx.hour + idx.minute / 60.0)
    rng = np.random.default_rng(42)
    base = 1.67 + np.where(hour >= 12, 0.06 - 0.006 * (hour - 12), -0.003 * hour)
    clean_price = base + rng.normal(0, 0.004, len(idx))
    clean_status = np.where((hour >= 6) & (hour < 22), "open", "closed")
    day_num = np.arange(len(idx)) // 288

    # Szenario 1: Preisrückgang 2,03 -> 1,73 vor 12 Tagen
    p_drop = np.where(day_num < 33, clean_price + 0.30, clean_price)
    # Szenario 2: 8-Tage-Preisschub (+30 ct) vor kurzem
    p_shock = np.where(
        (day_num >= 33) & (day_num <= 40), clean_price + 0.30, clean_price
    )
    # Szenario 3: Atypische Nacht-/Schließ-Ausreißer (2,05 EUR/L auf seltenen Nächten)
    p_night = clean_price.copy()
    s_night = clean_status.copy()
    for d in range(34, 42):
        mask = (day_num == d) & ((hour >= 22) | (hour < 2))
        s_night[mask] = "open"
        p_night[mask] = 2.05

    for p_arr, st_arr in (
        (p_drop, clean_status),
        (p_shock, clean_status),
        (p_night, s_night),
    ):
        df = pd.DataFrame(
            {
                "timestamp": idx.astype(str),
                "city": "Frankfurt",
                "station_id": "s1",
                "station_name": "Teststation",
                "fuel": "E10",
                "price": np.where(st_arr == "open", np.round(p_arr, 3), np.nan),
                "status": st_arr,
                "source": "influxdb",
            }
        )
        rows, _ = normalize_observations(df, cfg)
        series = prepare_series(rows, cfg)[0]
        model = fit(series, "2026-07-29T12:15:00+02:00", cfg)
        forecast, paths = predict(
            model,
            24,
            kind="profile_ar2",
            shared_draws=True,
            day_pair=True,
            return_paths=True,
        )
        local = forecast.index.tz_convert(cfg.timezone)
        noon_next = pd.Timestamp("2026-07-30T12:00:00+02:00")
        aft_mask = (
            (local.hour >= 12) & (local < noon_next) & forecast["supported"].to_numpy()
        )
        assert aft_mask.any()
        q50 = forecast.loc[aft_mask, "q50"].to_numpy()
        q90 = forecast.loc[aft_mask, "q90"].to_numpy()
        q975 = forecast.loc[aft_mask, "q975"].to_numpy()
        q75 = np.nanquantile(paths[:, aft_mask], 0.75, axis=0)
        assert float(np.max(q75 - q50)) <= 0.15
        assert float(np.max(q90 - q50)) <= 0.15
        assert float(np.max(q975 - q50)) <= 0.15
        # 12-Uhr-Regel gilt nachmittags konsistent auf allen oberen Quantilen
        assert np.all(np.diff(q75) <= 1e-9)
        assert np.all(np.diff(q90) <= 1e-9)
        assert np.all(np.diff(q975) <= 1e-9)
