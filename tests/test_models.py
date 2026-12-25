import copy
import json

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.holidays import _holiday_days, holiday_flags
from engine.selection import (
    cusum_break,
    daily_median_series,
    exp_weights,
    weighted_median,
)
from engine.models import (
    _naive_profile,
    _residual_blocks,
    _segment_bounds,
    features,
    fit,
    fit_ar2,
    isotonic_decreasing,
    jump_age_hours,
    noon_law_projection,
    predict,
    project_paths,
    seasonal_scale_detail,
    slots,
    utc_time,
    validate_model,
    wall_clock_hour,
)
from engine.storage import json_safe, write_json


def test_harmonic_fit_ar_stability_and_non_crossing_quantiles(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    phi = model["ar_phi"]
    assert np.max(np.abs(np.roots([1, -phi[0], -phi[1]]))) < 0.98
    forecast = predict(model)
    assert len(forecast) == 288
    quantiles = forecast.loc[forecast.supported, ["q025", "q10", "q50", "q90", "q975"]]
    assert np.all(np.diff(quantiles.to_numpy(), axis=1) >= 0)
    assert not forecast.loc[
        forecast.index.tz_convert(cfg.timezone).hour < 6, "supported"
    ].any()
    assert model["calibrated"] is model["decision_ready"] is False


def test_no_future_leakage_in_fit(observations, cfg):
    raw = observations()
    first, _ = normalize_observations(raw, cfg)
    original = fit(prepare_series(first, cfg)[0], "2026-08-01", cfg)
    raw.loc[
        pd.to_datetime(raw.timestamp, utc=True) >= utc_time("2026-08-01"), "price"
    ] = 3.1
    changed, _ = normalize_observations(raw, cfg)
    modified = fit(prepare_series(changed, cfg)[0], "2026-08-01", cfg)
    # A1: ``trained_at`` ist die Wanduhr des Fits und darf zwischen zwei
    # Aufrufen differieren — geprüft wird der Fit-Inhalt (inklusive der
    # deterministischen ``model_id``), nicht der Stempel.
    before = {k: v for k, v in original.items() if k != "trained_at"}
    after = {k: v for k, v in modified.items() if k != "trained_at"}
    assert json_safe(before) == json_safe(after)
    assert_frame_equal(predict(original), predict(modified))


def test_price_after_cutoff_not_shifted_back_into_training(observations, cfg):
    raw = observations(days=20)
    raw.loc[len(raw)] = {
        **raw.iloc[-1].to_dict(),
        "timestamp": "2026-07-21T00:00:01+02:00",
        "price": 4.5,
    }
    normalized, _ = normalize_observations(raw, cfg)
    model = fit(prepare_series(normalized, cfg)[0], "2026-07-21", cfg)
    assert utc_time(model["last_observation"]) < utc_time(model["origin"])
    assert np.max(predict(model).q50) < 2.0


def test_stale_end_resets_ar_state(series, cfg):
    cutoff = utc_time("2026-08-01")
    series.frame.loc[series.frame.index >= cutoff - pd.Timedelta(hours=2), "price"] = (
        np.nan
    )
    model = fit(series, cutoff, cfg)
    np.testing.assert_array_equal(model["ar_state"], [0, 0])


def test_ar_does_not_bridge_gaps_or_fit_short_data():
    residual = np.tile([1.0, np.nan, 1.0, np.nan], 100)
    np.testing.assert_array_equal(fit_ar2(residual), [0, 0])
    np.testing.assert_array_equal(fit_ar2(np.array([1.0])), [0, 0])


def test_jump_age_resets_to_unknown_across_missing_prices():
    index = pd.date_range("2026-07-01", periods=7, freq="1h", tz="UTC")
    price = pd.Series([1.70, 1.72, 1.72, np.nan, 1.72, 1.75, 1.75], index=index)

    np.testing.assert_allclose(
        jump_age_hours(price),
        [168.0, 0.0, 1.0, 168.0, 168.0, 0.0, 1.0],
    )


def test_artifact_round_trip_is_deterministic(series, cfg, tmp_path):
    model = fit(series, "2026-08-01", cfg)
    path = tmp_path / "model.json"
    write_json(path, model)
    text = path.read_text()
    assert "NaN" not in text and "Infinity" not in text
    restored = json.loads(text)
    assert_frame_equal(predict(model, 72), predict(restored, 72))
    assert not list(tmp_path.glob("*.tmp"))


def test_failed_atomic_write_preserves_last_good_artifact(tmp_path):
    path = tmp_path / "model.json"
    write_json(path, {"ok": 1})
    with pytest.raises(TypeError):
        write_json(path, {"not_serializable": object()})
    assert json.loads(path.read_text()) == {"ok": 1}
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema_version", 999),
        ("beta", [0]),
        ("ar_phi", [2, 1]),
        ("calibrated", True),
        ("residual_blocks", [[0]]),
        ("naive_profile", [0]),
    ],
)
def test_invalid_or_misleading_artifacts_rejected(series, cfg, key, value):
    model = json_safe(fit(series, "2026-08-01", cfg))
    model[key] = value
    with pytest.raises(ValueError):
        validate_model(model)


def test_future_or_inconsistent_training_metadata_rejected(series, cfg):
    model = json_safe(fit(series, "2026-08-01", cfg))
    changed = copy.deepcopy(model)
    changed["last_observation"] = "2030-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="Beobachtung"):
        validate_model(changed)
    model["training_end_exclusive"] = "2030-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="Cutoff"):
        validate_model(model)


def test_short_history_does_not_generate_a_dummy_forecast(observations, cfg):
    rows, _ = normalize_observations(observations(days=3), cfg)
    with pytest.raises(ValueError, match="mindestens"):
        fit(prepare_series(rows, cfg)[0], "2026-07-04", cfg)


def test_constant_seasonal_scale_is_undefined(cfg):
    index = pd.date_range("2026-07-01", periods=5 * 288, freq="5min", tz="UTC")
    assert seasonal_scale_detail(pd.Series(1.7, index=index), cfg)["scale"] is None

    # H5: undefiniert ist kein stilles None — der Grund steht daneben.
    detail = seasonal_scale_detail(pd.Series(1.7, index=index), cfg)
    assert detail["scale"] is None
    assert detail["reason"] == "constant_series"
    assert detail["points"] == 5 * 288 - 288  # ohne den ersten Tag (Anker außerhalb)
    assert detail["anchors_nat"] == 0


def test_seasonal_scale_counts_dst_anchor_holes(cfg):
    """H5: der 02:xx-Slot am Tag nach der Umstellung hat keinen Vortages-Anker."""
    index = pd.date_range("2026-03-25", "2026-04-05", freq="5min", tz="Europe/Berlin")
    hour = np.asarray(index.hour + index.minute / 60)
    days = np.arange(len(index)) / 288
    # Tagesweise Variation: sonst ist der Vortages-Abstand exakt 0 und die
    # Skala wäre (korrekt) als „constant_series“ undefiniert.
    price = pd.Series(
        1.70 + 0.04 * np.cos(hour * 2 * np.pi / 24) + 0.003 * np.sin(days), index=index
    )

    detail = seasonal_scale_detail(price, cfg)

    # 12 Slots (02:00–02:55) des 30.03. zeigen auf den 29.03. zurück, an dem
    # diese Wanduhr-Zeit fehlt.
    assert detail["anchors_nat"] == 12
    assert detail["reason"] is None
    assert detail["scale"] is not None
    assert detail["points"] == len(index) - 288 - 12
    # Reine Außengrenze (erster Tag) zählt getrennt, nicht als DST-Fall.
    assert detail["anchors_outside"] == 288


def test_local_clock_features_survive_dst(cfg):
    times = pd.DatetimeIndex(["2026-03-28T06:00:00+00:00", "2026-03-29T05:00:00+00:00"])
    x = features(times, cfg)
    np.testing.assert_allclose(x[0, :5], x[1, :5])


def test_holiday_flags_use_local_day_and_degrade_without_subdivision(cfg):
    times = pd.date_range("2026-10-02 12:00", periods=3, freq="D", tz=cfg.timezone)
    flags, source = holiday_flags(times, "HE", cfg.timezone)
    np.testing.assert_array_equal(flags, [0.0, 1.0, 0.0])
    assert source == "holidays:HE"  # 03.10.: bundesweiter Feiertag

    flags, source = holiday_flags(times, None, cfg.timezone)
    np.testing.assert_array_equal(flags, np.zeros(3))
    assert source == "none"


def test_sparse_forecast_grid_advances_ar_from_origin(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    full = predict(model)
    # Teilraster == Ausschnitt des Vollrasters, wenn der Schnitt ganze
    # Segmente der 12-Uhr-Regel überdeckt (PAV-Pools koppeln nur innerhalb
    # eines Segments). [144:288] ist exakt das Nachmittagssegment (lokale
    # 12:00–23:55 Uhr) und damit ein legaler Schnitt.
    segment = 144
    partial = predict(model, index=full.index[segment:])
    assert_frame_equal(full.iloc[segment:], partial)


def test_forecast_before_cutoff_rejected(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    with pytest.raises(ValueError, match="Prognoseraster"):
        predict(
            model, index=pd.date_range("2026-07-31", periods=5, freq="5min", tz="UTC")
        )


def test_isotonic_decreasing_pooling():
    # Non-increasing input is unchanged.
    descending = np.array([1.5, 1.4, 1.4, 1.2, 1.0])
    np.testing.assert_array_equal(isotonic_decreasing(descending), descending)
    # A rising run is pooled with its left neighbours into a flat block:
    # the pool value is the weighted mean of the merged run.
    out = isotonic_decreasing(np.array([1.0, 1.0, 1.2, 1.2, 1.0, 0.9]))
    assert np.all(np.diff(out) <= 1e-12)
    np.testing.assert_allclose(out, [1.1, 1.1, 1.1, 1.1, 1.0, 0.9])
    # NaNs stay NaN and act as a barrier (no bridging across gaps).
    out_nan = isotonic_decreasing(np.array([1.0, np.nan, 1.1, 0.9]))
    assert np.isnan(out_nan[1]) and out_nan[2] == 1.1 and out_nan[3] == 0.9


def test_features_include_noon_step(cfg):
    index = pd.date_range("2026-08-01T06:00:00+02:00", periods=288, freq="5min")
    x = features(index, cfg)
    assert x.shape == (288, 12)
    step = x[:, -1]
    # Before the law started the step is 0 even in the afternoon.
    pre = features(
        pd.date_range("2026-03-01T06:00:00+01:00", periods=288, freq="5min"), cfg
    )
    assert np.all(pre[:, -1] == 0)
    # After the law: 0 before 12:00, 1 from 12:00 on.
    local = index.tz_convert(cfg.timezone)
    expected = np.asarray(local.hour >= 12, dtype=float)
    np.testing.assert_array_equal(step, expected)


def test_noon_law_projection_flattens_illegal_afternoon_rise(cfg):
    index = pd.date_range("2026-08-01T00:00:00+02:00", periods=2 * 288, freq="5min")
    values = np.full(len(index), 1.0)
    local = index.tz_convert(cfg.timezone)
    rise_start = index.get_loc(pd.Timestamp("2026-08-01T14:00:00+02:00"))
    rise_end = index.get_loc(pd.Timestamp("2026-08-01T15:00:00+02:00"))
    values[rise_start:rise_end] = 1.05  # illegal: rise after 12:00
    projected = noon_law_projection(values, index, cfg)
    assert not np.allclose(projected, values)
    # The whole segment [12:00 08-01, 12:00 08-02) must end up non-increasing.
    seg_start = index.get_loc(pd.Timestamp("2026-08-01T12:00:00+02:00"))
    seg_end = index.get_loc(pd.Timestamp("2026-08-02T12:00:00+02:00"))
    seg = projected[seg_start:seg_end]
    assert np.all(np.diff(seg) <= 1e-12)
    _ = local


def test_noon_law_projection_keeps_legal_noon_jump_and_pre_law(cfg):
    # A jump exactly at 12:00 is legal and must survive the projection.
    index = pd.date_range("2026-08-01T06:00:00+02:00", periods=288, freq="5min")
    values = np.full(len(index), 1.0)
    noon = index.get_loc(pd.Timestamp("2026-08-01T12:00:00+02:00"))
    values[noon:] = 1.04
    projected = noon_law_projection(values, index, cfg)
    assert projected[noon] == 1.04
    assert projected[noon - 1] == 1.0
    # Pre-law history is left completely untouched (no structural claim).
    pre = pd.date_range("2026-03-01T06:00:00+01:00", periods=288, freq="5min")
    rising = np.linspace(1.0, 1.2, 288)
    np.testing.assert_array_equal(noon_law_projection(rising, pre, cfg), rising)


def test_noon_law_projection_keeps_nan_and_short_input(cfg):
    index = pd.date_range("2026-08-01T12:00:00+02:00", periods=10, freq="5min")
    values = np.array([1.0, np.nan, 1.1, 1.2, 1.0, np.nan, 0.9, 0.8, np.nan, 0.7])
    projected = noon_law_projection(values, index, cfg)
    assert np.isnan(projected[1]) and np.isnan(projected[5]) and np.isnan(projected[8])
    # NaN bleibt NaN, koppelt aber nicht als Barriere: die Projektion läuft
    # über die endlichen Werte hinweg (Fix für 12-Uhr-Verstöße über Lücken).
    # Finite Werte [1.0,1.1,1.2,1.0,0.9,0.8,0.7] → [1.1,1.1,1.1,1.0,0.9,0.8,0.7]
    expected_finite = np.array([1.1, 1.1, 1.1, 1.0, 0.9, 0.8, 0.7])
    np.testing.assert_allclose(projected[np.isfinite(projected)], expected_finite)
    # Gesamtes Segment muss nicht-steigend sein, wenn NaN ignoriert werden.
    finite = projected[np.isfinite(projected)]
    assert np.all(np.diff(finite) <= 1e-12)
    np.testing.assert_array_equal(
        noon_law_projection(np.array([1.0]), index[:1], cfg), [1.0]
    )


# M3 (Befund 20.09.2026): Sommerzeit darf keine falsche Monotoniegrenze
# erzeugen. Vor dem Fix rechnete der Segmentierer „Mitternacht + 12
# verstrichene Stunden“; an der Herbstumstellung (25.10.2026, 25-Stunden-Tag)
# landete der Schlüssel bei 11:00 statt 12:00 Uhr, über Mitternacht
# entstanden zwei „Mittags“-Segmente und ein Anstieg 1,50 → 1,70 €/L um
# 00:00 Uhr blieb unverändert.


def test_wall_clock_hour_is_local_calendar_noon_on_dst_days():
    # 25-Stunden-Tag (Herbst) und 23-Stunden-Tag (Frühjahr): Wanduhr-Mittag
    # ist 12:00 Ortszeit — nicht 11:00/13:00 durch verstrichene Stunden.
    autumn = wall_clock_hour(pd.Timestamp("2026-10-25 06:00", tz="Europe/Berlin"))
    spring = wall_clock_hour(pd.Timestamp("2026-03-29 06:00", tz="Europe/Berlin"))
    assert (autumn.hour, autumn.minute) == (12, 0)
    assert (spring.hour, spring.minute) == (12, 0)
    # Der Vortages-Mittag über die Frühjahrs-Umstellung hinweg bleibt 12:00.
    day_back = wall_clock_hour(
        pd.Timestamp("2026-03-29 06:00", tz="Europe/Berlin"), 12, 1
    )
    assert (day_back.hour, day_back.minute) == (12, 0)
    assert day_back.date() == pd.Timestamp("2026-03-28").date()
    # Vektorisiert (DatetimeIndex) identisch zum Skalar.
    idx = pd.DatetimeIndex(["2026-10-25 06:00", "2026-10-26 06:00"], tz="Europe/Berlin")
    hours = wall_clock_hour(idx)
    assert list(hours.hour) == [12, 12]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Herbstumstellung: 25.10. 23:55 → 26.10. 00:00 (25-Stunden-Tag).
        ("2026-10-25 23:55", "2026-10-26 00:00"),
        # Frühjahrsumstellung 2027 (nach price_law_local 01.04.2026):
        # 27.03. 23:55 → 28.03. 00:00 (23-Stunden-Tag).
        ("2027-03-27 23:55", "2027-03-28 00:00"),
    ],
)
def test_no_false_monotony_boundary_across_dst_midnight(cfg, before, after):
    index = pd.DatetimeIndex([before, after], tz="Europe/Berlin")
    # Beide Punkte liegen im selben Segment [12:00 Vortag, 12:00 Tag) —
    # Mitternacht trennt nicht.
    segments = _segment_bounds(index)
    assert len(segments) == 1
    # Ein Anstieg über Mitternacht wird projiziert (1,50 → 1,70 €/L aus dem
    # Befund darf nicht unverändert durchgehen). Beide Umstellungs-Segmente
    # beginnen nach dem Gesetzesbeginn (01.04.2026), die 12-Uhr-Regel gilt.
    projected = noon_law_projection(np.array([1.50, 1.70]), index, cfg)
    assert projected[1] <= projected[0] + 1e-12


def test_real_noon_boundary_still_separates_on_dst_day(cfg):
    # Die modellierte Mittagsgrenze trennt weiterhin — auch am Umstellungs-
    # folgetag: 11:55 → 12:00 Uhr sind zwei Segmente, der 12-Uhr-Sprung ist
    # erlaubt.
    index = pd.date_range("2026-10-26 08:00", "2026-10-26 16:00", freq="5min")
    index = index.tz_localize("Europe/Berlin")
    segments = _segment_bounds(index)
    assert len(segments) == 2
    noon_pos = index.get_loc(pd.Timestamp("2026-10-26 12:00", tz="Europe/Berlin"))
    assert segments[0][1] == noon_pos and segments[1][0] == noon_pos
    values = np.full(len(index), 1.0)
    values[noon_pos:] = 1.04
    projected = noon_law_projection(values, index, cfg)
    assert projected[noon_pos] == 1.04 and projected[noon_pos - 1] == 1.0


def test_multi_day_forecast_keeps_monotony_across_dst_night(observations, cfg):
    # Vollständiger Mehrtagspfad über die Herbstumstellung: innerhalb jedes
    # [12:00, 12:00)-Segments (das die Umstellungs-Mitternacht einschließt)
    # bleibt q50 nicht-steigend; nur die echten Mittagsgrenzen trennen.
    normalized, _ = normalize_observations(
        observations(days=30, start="2026-09-25"), cfg
    )
    dst_series = prepare_series(normalized, cfg)[0]
    model = fit(dst_series, "2026-10-24", cfg)
    index = pd.date_range(
        "2026-10-24 12:00", periods=3 * 288 + 12, freq="5min", tz="Europe/Berlin"
    ).tz_convert("UTC")
    forecast = predict(model, index=index)
    q50 = forecast["q50"].to_numpy(dtype=float)
    local = index.tz_convert(cfg.timezone)
    segments = _segment_bounds(local)
    # Der Pfad umfasst die Umstellungs-Mitternacht 25./26.10. — es gibt also
    # ein Segment, das beide Tage verbindet (keine falsche Grenze um 00:00).
    assert any(
        local[start].date() != local[stop - 1].date() for start, stop, _ in segments
    )
    # Kern des Befunds: Keine Segmentgrenze darf auf die Umstellungs-
    # Mitternacht 26.10. 00:00 fallen. Vor dem Fix teilte die 25-h-Umstellung
    # das Segment dort in zwei „Mittags“-Schlüssel.
    boundary_positions = {start for start, _stop, _ in segments}
    midnight_pos = index.get_loc(
        pd.Timestamp("2026-10-26 00:00", tz="Europe/Berlin").tz_convert("UTC")
    )
    assert midnight_pos not in boundary_positions
    for start, stop, _boundary in segments:
        chunk = q50[start:stop]
        chunk = chunk[np.isfinite(chunk)]
        assert np.all(np.diff(chunk) <= 1e-9)


def _noon_step_observations(violate_day=None):
    """Deterministische 12-Uhr-Struktur: Tagesabfall + erlaubter 12-Uhr-Sprung.

    ``violate_day`` injiziert an einem Tag einen unerlaubten Anstieg um 15:00.
    """
    index = pd.date_range("2026-07-01T00:00:00+02:00", periods=35 * 288, freq="5min")
    hour = np.asarray(index.hour + index.minute / 60)
    price = 1.70 - 0.02 * hour / 24 + np.where(hour >= 12, 0.03, 0.0)
    if violate_day is not None:
        day = index.date == violate_day
        afternoon = np.asarray(index.hour >= 15, dtype=day.dtype)
        price = price + np.where(day & afternoon, 0.02, 0.0)
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": np.round(price, 3),
            "status": "open",
            "source": "influxdb",
        }
    )


def test_legal_noon_rises_are_not_flagged_as_irregular(cfg):
    rows, _ = normalize_observations(_noon_step_observations(), cfg)
    model = fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)
    assert model["law_rise_outside_noon"] == 0
    forecast = predict(model)
    values = forecast["harmonic_ar2"].to_numpy()
    local = forecast.index.tz_convert(cfg.timezone)
    for segment in (local.hour < 12, local.hour >= 12):
        part = values[np.asarray(segment)]
        part = part[np.isfinite(part)]
        assert np.all(np.diff(part) <= 1e-9)
    quantiles = forecast.loc[forecast.supported, ["q025", "q50", "q975"]].to_numpy()
    assert np.all(np.diff(quantiles, axis=1) >= 0)


def test_non_noon_rise_is_counted_and_forecast_stays_legal(cfg):
    rows, _ = normalize_observations(
        _noon_step_observations(violate_day=pd.Timestamp("2026-07-20").date()), cfg
    )
    model = fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)
    # Der injizierte 15:00-Anstieg ist der einzige illegale Sprung: der
    # Rückfall um Mitternacht ist eine Senkung (immer erlaubt).
    assert model["law_rise_outside_noon"] == 1
    forecast = predict(model)
    values = forecast["harmonic_ar2"].to_numpy()
    local = forecast.index.tz_convert(cfg.timezone)
    for segment in (local.hour < 12, local.hour >= 12):
        part = values[np.asarray(segment)]
        part = part[np.isfinite(part)]
        assert np.all(np.diff(part) <= 1e-9)


@pytest.mark.parametrize("value", ["2026-03-29T02:30:00", "2026-10-25T02:30:00"])
def test_ambiguous_cli_cutoff_is_an_actionable_value_error(value):
    with pytest.raises(ValueError, match="UTC-Offset"):
        utc_time(value)


def test_fit_at_night_handles_dst_gap_in_previous_day(observations, cfg):
    """DST-Lücke im Vortag bricht den Nacht-Fit nicht.

    B30: Die 12-Uhr-Bodenkante liegt hier **vor** den Daten — der Test prüft
    die Zeitumstellung am 29.03.2026, nicht das Gesetz. Mit dem Default
    (01.04.2026) läge der ganze Bestand vor der Kante und der Fit würde
    zurecht mit „zu wenig nutzbare Tage" abbrechen (siehe
    ``test_fit_floor_rejects_a_stock_entirely_before_the_law``).
    """
    cfg = replace(cfg, price_law_local="2026-03-01T12:00")
    raw = observations(days=35, start="2026-03-01")
    raw["status"] = "open"
    rows, _ = normalize_observations(raw, cfg)
    model = fit(prepare_series(rows, cfg)[0], "2026-03-30T02:30:00+02:00", cfg)
    assert predict(model).q50.notna().all()
    assert model["law_floor_active"] is False


# --- Issue 48 (F5): Strukturbruch / EWMA für δ̂ ---


def test_weighted_median_falls_back_to_classic_median():
    values = np.array([1.0, 2.0, 3.0, 100.0])
    assert weighted_median(values, None) == pytest.approx(2.5)
    assert weighted_median(values, np.ones(4)) == pytest.approx(2.5)
    # Hohes Gewicht auf dem Ausreißer zieht den EW-Median nach oben.
    assert weighted_median(values, np.array([1.0, 1.0, 1.0, 10.0])) == pytest.approx(
        100.0
    )
    assert np.isnan(weighted_median(np.array([np.nan]), None))
    # Falsche Gewichtslänge: Fallback auf klassischen Median statt Crash.
    assert weighted_median(values, np.ones(3)) == pytest.approx(2.5)


def test_daily_median_series_is_chronological():
    delta = np.array([1.0, 2.0, 3.0, 4.0])
    keys, medians = daily_median_series(delta, np.array([5.0, 3.0, 5.0, 3.0]))
    np.testing.assert_array_equal(keys, [3.0, 5.0])
    np.testing.assert_allclose(medians, [3.0, 2.0])


def test_cusum_flags_level_shift_but_not_stable_series():
    # Stabile Reihen: höchstens vereinzelte Fehlalarme (konservative Schwelle).
    false_alarms = sum(
        cusum_break(np.random.default_rng(seed).normal(0, 0.3, 42))[0]
        for seed in range(20)
    )
    assert false_alarms <= 2
    # Niveauwechsel (5 ct bei σ=0,3) wird zuverlässig erkannt.
    for seed in range(5):
        shifted = np.concatenate(
            [
                np.random.default_rng(seed).normal(0, 0.3, 21),
                np.random.default_rng(1000 + seed).normal(-5, 0.3, 21),
            ]
        )
        flag, stat = cusum_break(shifted)
        assert flag is True
        assert stat > 2.0
    # Zu kurz oder konstant: ehrlich kein Flag, kein Crash.
    assert cusum_break(np.array([1.0, 2.0])) == (False, 0.0)
    assert cusum_break(np.full(20, 1.5)) == (False, 0.0)


def test_predict_return_paths_matches_classic_and_masks_unsupported(series, cfg):
    """P-Seite (Konzept §4): ``return_paths=True`` liefert die volle Verteilung.

    Das klassische Ergebnis ist identisch; die Pfade haben Shape
    (B, Zeitpunkte) und sind an ungestützten Punkten NaN — damit kann der
    Decision Layer „P = 0“ von „keine Aussage“ unterscheiden.
    """
    model = fit(series, "2026-08-01", cfg)
    classic = predict(model)
    result, paths = predict(model, return_paths=True)
    assert_frame_equal(result, classic)
    assert paths.shape == (cfg.bootstrap_samples, len(classic))
    supported = classic["supported"].to_numpy()
    # Der Median der Pfade reproduziert q50 an gestützten Punkten.
    q50 = np.nanquantile(paths[:, supported], 0.5, axis=0)
    np.testing.assert_allclose(
        q50, classic.loc[supported, "q50"].to_numpy(), rtol=1e-9, atol=1e-9
    )
    # Ungestützte Punkte (hier: Nachtstunden) sind in den Pfaden NaN.
    if not supported.all():
        assert np.isnan(paths[:, ~supported]).all()


def test_predict_return_paths_index_subset_matches(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    full, full_paths = predict(model, return_paths=True)
    segment = full.index[144:]
    partial, partial_paths = predict(model, index=segment, return_paths=True)
    assert_frame_equal(partial, full.loc[segment])
    np.testing.assert_allclose(
        partial_paths, full_paths[:, 144:], rtol=1e-9, atol=1e-9, equal_nan=True
    )


def test_ew_median_reacts_faster_than_classic_after_21_days():
    """Backtest-Idee F5: Regimewechsel nach 21 Tagen, 42 Tage Fenster."""
    rng = np.random.default_rng(9)
    days = np.repeat(np.arange(42), 24)
    noise = rng.normal(0, 0.2, len(days))
    delta = np.where(days < 21, noise, -5.0 + noise)
    classic = float(np.nanmedian(delta))
    _, day_meds = daily_median_series(delta, days.astype(float))
    ew = weighted_median(day_meds, exp_weights(len(day_meds), 7.0))
    # Klassischer Median mischt beide Regime (~-2,5 → ~21 Tage blind).
    assert classic == pytest.approx(-2.5, abs=0.5)
    # EW-Median (HWZ 7 Tage) liegt deutlich näher am neuen Regime (-5).
    assert abs(ew - (-5.0)) < abs(classic - (-5.0))
    assert ew < -3.5
    assert cusum_break(day_meds)[0] is True


# --- B15/B16: Laufzeit-Optimierungen (bitgleich gegen die frühere Implementierung)


def test_project_paths_dedup_is_bitwise_identical(cfg):
    """B15: Deduplizierte 12-Uhr-Projektion == skalare Projektion je Pfad.

    Referenz ist die frühere Implementierung (Projektion jedes einzelnen
    Pfads). Die deduplizierte Fassung muss exakt identisch sein — auch mit
    NaN-Lücken (bleiben NaN, aber Projektion koppelt darüber), ganzen
    NaN-Zeilen und Zeilen, die sich je Segment wiederholen (dort greift die
    Deduplizierung).
    """
    for index in (
        # Mitternachts-Origin (Backtest-Folds): zwei volle 12-Uhr-Segmente.
        pd.date_range("2026-08-01T00:00:00+02:00", periods=2 * 288, freq="5min"),
        # Tages-Origin 14:45 (Live): ein angefangenes plus ein weiteres Segment.
        pd.date_range("2026-08-01T14:45:00+02:00", periods=288, freq="5min"),
    ):
        rng = np.random.default_rng(7)
        templates = []
        for shift in (0.0, 0.01, 0.02):
            row = 1.70 + shift - 0.001 * np.arange(len(index))
            row[140:150] += 0.02  # unerlaubter Nachmittagsanstieg → PAVA arbeitet
            row[60:70] = np.nan  # Lücke als Barriere
            templates.append(row)
        rows = np.stack([templates[rng.integers(0, 3)] for _ in range(120)])
        rows[::6] = np.nan  # ganze NaN-Zeilen: NaN != NaN in np.unique
        reference = np.stack(
            [noon_law_projection(rows[s], index, cfg) for s in range(len(rows))]
        )
        np.testing.assert_array_equal(project_paths(rows, index, cfg), reference)


def test_residual_blocks_match_pivot_reference(cfg):
    """B16(a+c): factorize/Index-Zuweisung == pivot_table(aggfunc="median")."""
    index = pd.date_range(
        "2026-07-18", "2026-08-01", freq="5min", inclusive="left", tz="UTC"
    )
    rng = np.random.default_rng(3)
    residual = rng.normal(0, 0.01, len(index))
    residual[::37] = np.nan
    blocks = _residual_blocks(index, residual, cfg)
    reference = (
        pd.DataFrame(
            {
                "day": index.tz_convert(cfg.timezone).strftime("%Y-%m-%d"),
                "slot": slots(index, cfg),
                "error": residual,
            }
        )
        .pivot_table(index="day", columns="slot", values="error", aggfunc="median")
        .reindex(columns=range(288))
        .to_numpy()
    )
    np.testing.assert_array_equal(blocks, reference)


def test_naive_profile_matches_groupby_reference(cfg):
    """B16(d): searchsorted-letzter-Wert == groupby(…).agg(lambda g: g.iloc[-1])."""
    # Vortag plus Anbruch des Folgetags: Slots kommen teils doppelt vor.
    index = pd.date_range(
        "2026-08-01T00:00:00+02:00",
        "2026-08-02T14:45:00+02:00",
        freq="5min",
        inclusive="left",
    )
    rng = np.random.default_rng(5)
    values = rng.normal(1.7, 0.01, len(index))
    values[::13] = np.nan
    recent = pd.Series(values, index=index)
    naive = _naive_profile(recent, cfg)
    reference = (
        pd.Series(recent.to_numpy(), index=slots(recent.index, cfg))
        .groupby(level=0)
        .agg(lambda group: group.iloc[-1])
        .reindex(range(288))
        .to_numpy()
    )
    np.testing.assert_array_equal(naive, reference)


def test_holiday_flags_searchsorted_matches_set_membership(cfg):
    """B16(b): searchsorted-Feiertagsmaske == Set-Mitgliedschaft je Tag."""
    for subdiv, start in (
        ("HE", "2026-09-20"),
        ("BY", "2025-12-20"),
        ("NW", "2026-04-25"),
    ):
        index = pd.date_range(start, periods=40 * 288, freq="5min", tz=cfg.timezone)
        flags, source = holiday_flags(index, subdiv, cfg.timezone)
        local = index.tz_convert(cfg.timezone).tz_localize(None)
        years = (int(local.year.min()), int(local.year.max()))
        days = _holiday_days(subdiv, *years)
        if days is None:
            assert source == "none"
            continue
        reference = np.asarray([d in days for d in local.normalize()], dtype=float)
        np.testing.assert_array_equal(flags, reference)
        assert source == f"holidays:{subdiv}"


def test_m4_holiday_effect_preserved_in_profile_kernel(cfg):
    """M4: Feiertagseffekt im Standard-Profilkern erhalten (Sensitivitätsprobe).

    Auf dem Feiertag 03.10.2026 (Tag der Deutschen Einheit, bundesweit) wird
    ausschließlich holiday_beta im gefitteten Modell um 0,05 €/L erhöht.
    Sowohl der harmonische Kern als auch der Profilkern müssen um 0,05 steigen.
    Randfälle:
    - holiday_beta == 0 oder feiertagsfreie Tage bleiben unbeeinflusst (diff == 0).
    - Konfigurationen ohne city_subdivs bleiben unbeeinflusst.
    """
    from engine.data import normalize_observations, prepare_series

    cfg_subdiv = Config(
        timezone="Europe/Berlin",
        city_subdivs={"Teststadt": "HE"},
        train_days=42,
        min_train_days=7,
        min_slot_days=2,
        bootstrap_samples=100,
    )
    days = 63
    index = pd.date_range(
        "2026-08-01", periods=days * 288, freq="5min", tz="Europe/Berlin"
    )
    hour = np.asarray(index.hour + index.minute / 60)
    price = 1.70 + 0.04 * np.cos(hour * 2 * np.pi / 24)
    df = pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Teststadt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": price,
            "status": "open",
            "source": "influxdb",
        }
    )
    obs, _ = normalize_observations(df, cfg_subdiv)
    series_item = prepare_series(obs, cfg_subdiv)[0]
    origin = "2026-10-03T00:00:00+02:00"
    model = fit(series_item, origin, cfg_subdiv)

    # 1. Sensitivitätsprobe auf Feiertag 03.10.2026
    model_mod = dict(model)
    model_mod["holiday_beta"] = float(model["holiday_beta"]) + 0.05

    p_harm_0 = predict(model, 24, kind="harmonic_ar2")
    p_harm_1 = predict(model_mod, 24, kind="harmonic_ar2")
    diff_harm = (p_harm_1["q50"] - p_harm_0["q50"]).dropna()
    np.testing.assert_allclose(diff_harm, 0.05, rtol=1e-5, atol=1e-5)

    p_prof_0 = predict(model, 24, kind="profile_ar2")
    p_prof_1 = predict(model_mod, 24, kind="profile_ar2")
    diff_prof = (p_prof_1["q50"] - p_prof_0["q50"]).dropna()
    np.testing.assert_allclose(diff_prof, 0.05, rtol=1e-5, atol=1e-5)

    # Auch die Punktprognosen steigen um 0,05
    diff_harm_pt = (p_harm_1["harmonic_ar2"] - p_harm_0["harmonic_ar2"]).dropna()
    diff_prof_pt = (p_prof_1["profile_ar2"] - p_prof_0["profile_ar2"]).dropna()
    np.testing.assert_allclose(diff_harm_pt, 0.05, rtol=1e-5, atol=1e-5)
    np.testing.assert_allclose(diff_prof_pt, 0.05, rtol=1e-5, atol=1e-5)

    # 2. Tag ohne Feiertag (2026-10-04): holiday_beta-Änderung darf keinen Effekt haben
    non_hol_idx = pd.date_range("2026-10-04T00:00:00+02:00", periods=288, freq="5min")
    p_prof_non_0 = predict(model, 24, index=non_hol_idx, kind="profile_ar2")
    p_prof_non_1 = predict(model_mod, 24, index=non_hol_idx, kind="profile_ar2")
    diff_prof_non = (p_prof_non_1["q50"] - p_prof_non_0["q50"]).dropna()
    np.testing.assert_allclose(diff_prof_non, 0.0, atol=1e-9)

    # 3. holiday_beta == 0: Profilkern liefert bitgleich dieselben Werte wie zuvor
    model_zero = dict(model)
    model_zero["holiday_beta"] = 0.0
    p_prof_z = predict(model_zero, 24, kind="profile_ar2")
    diff_z = (p_prof_z["q50"] - p_prof_0["q50"]).dropna()
    np.testing.assert_allclose(diff_z, 0.0, atol=1e-9)

    # 4. Ohne city_subdivs: Feiertagseffekt greift nicht (holiday_subdiv is None)
    cfg_no_subdiv = Config(
        timezone="Europe/Berlin",
        city_subdivs={},
        train_days=42,
        min_train_days=7,
        min_slot_days=2,
        bootstrap_samples=100,
    )
    obs_no, _ = normalize_observations(df, cfg_no_subdiv)
    series_no = prepare_series(obs_no, cfg_no_subdiv)[0]
    model_no = fit(series_no, origin, cfg_no_subdiv)
    model_no_mod = dict(model_no)
    model_no_mod["holiday_beta"] = float(model_no["holiday_beta"]) + 0.05
    p_no_0 = predict(model_no, 24, kind="profile_ar2")
    p_no_1 = predict(model_no_mod, 24, kind="profile_ar2")
    diff_no = (p_no_1["q50"] - p_no_0["q50"]).dropna()
    np.testing.assert_allclose(diff_no, 0.0, atol=1e-9)


# ---------------------------------------------------------------------------
# Phase 0: 4-Stufen-Diagnose des Niveaufehlers (``level_stages``)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["profile_ar2", "harmonic_ar2", "ensemble"])
def test_level_stages_mirror_publication_without_changing_it(series, cfg, kind):
    """``diagnostics["level_stages"]`` liefert vier Stufen derselben Rechnung.

    Abnahme: Stufe 4 (``q50_final``) ist bitgleich zur Spalte ``q50``; alle
    Stufen liegen auf der Stützmenge der Veröffentlichung (NaN wo
    ``~supported``); der Diagnosewunsch ändert keine Prognosezahl.
    """
    model = fit(series, "2026-08-01", cfg)
    plain = predict(model, 24, kind=kind)
    diag: dict = {}
    with_diag = predict(model, 24, kind=kind, diagnostics=diag)
    assert_frame_equal(plain, with_diag)

    stages = diag["level_stages"]
    assert stages["kind"] == kind
    supported = with_diag["supported"].to_numpy(dtype=bool)
    assert supported.any() and not supported.all()
    for key in ("profile", "point_raw", "point", "q50_raw", "q50_final"):
        values = np.asarray(stages[key], dtype=float)
        assert values.shape == (len(with_diag),)
        assert np.isfinite(values[supported]).all(), key
        assert not np.isfinite(values[~supported]).any(), key
    np.testing.assert_array_equal(stages["q50_final"], with_diag["q50"].to_numpy())
    # Segmentzähler und Niveauverschiebung (Drift · Schritte + Lücke) liegen
    # je Rasterpunkt vor; die Skalare sind endlich (0.0, wenn nichts wirkt).
    steps = np.asarray(stages["steps"])
    assert steps.shape == (len(with_diag),) and (steps >= 0).all()
    assert np.isfinite(stages["level_shift"]).all()
    assert np.isfinite(stages["drift_eur_per_day"])
    assert np.isfinite(stages["level_gap_eur"])
    # Stufe 2 = Stufe 1 + AR(2)-Korrektur (+ Feiertag) + Verschiebung: beide
    # gehören zum selben Preisniveau, nicht zu verschiedenen Skalen.
    first = int(np.flatnonzero(supported)[0])
    assert abs(stages["point_raw"][first] - stages["profile"][first]) < 0.5


def test_level_stages_absent_without_diagnostics_request(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    forecast = predict(model, 24)
    assert "q50" in forecast
    diag: dict = {}
    predict(model, 24, diagnostics=diag)
    assert set(diag) >= {"level_stages", "missingness"}
    assert set(diag["level_stages"]) == {
        "kind",
        "profile",
        # Punkt nach AR(2) und Projektion, vor Niveau/Drift (Ablationsbefund).
        "point_projected",
        "point_raw",
        "point",
        "level_shift",
        "level_shift_drift",
        "level_shift_anchor",
        "steps",
        "drift_eur_per_day",
        "level_gap_eur",
        "level_anchor",
        "adaptive_level_eur",
        "ablation_level_anchor",
        "q50_raw",
        "q50_final",
    }


@pytest.mark.parametrize("offset_seconds", [0, 2, 299])
def test_noon_rise_uses_poll_instant_not_ceil_grid(cfg, offset_seconds):
    """12:00:02 ist erst 12:05 verfügbar, sein Poll-Intervall enthält Mittag."""
    raw = _noon_step_observations()
    raw["timestamp"] = (
        pd.to_datetime(raw["timestamp"], utc=True)
        + pd.Timedelta(seconds=offset_seconds)
    ).astype(str)
    rows, _ = normalize_observations(raw, cfg)
    result = fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)
    assert result["law_rise_outside_noon"] == 0


def test_offset_poll_afternoon_rise_is_still_flagged(cfg):
    raw = _noon_step_observations(violate_day=pd.Timestamp("2026-07-20").date())
    raw["timestamp"] = (
        pd.to_datetime(raw["timestamp"], utc=True) + pd.Timedelta(seconds=2)
    ).astype(str)
    rows, _ = normalize_observations(raw, cfg)
    result = fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)
    assert result["law_rise_outside_noon"] == 1


def test_midday_gap_cannot_assign_a_rise_to_after_noon(cfg):
    raw = _noon_step_observations()
    local = pd.to_datetime(raw["timestamp"], utc=True).dt.tz_convert("Europe/Berlin")
    missing = (
        (local.dt.date == pd.Timestamp("2026-07-20").date())
        & (local.dt.hour == 11)
        & (local.dt.minute == 55)
    )
    raw = raw.loc[~missing].copy()
    raw["timestamp"] = (
        pd.to_datetime(raw["timestamp"], utc=True) + pd.Timedelta(seconds=2)
    ).astype(str)
    rows, _ = normalize_observations(raw, cfg)
    assert (
        fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)["law_rise_outside_noon"]
        == 0
    )


def test_noon_poll_on_dst_transition_day_is_not_a_violation(cfg):
    idx = pd.date_range(
        "2026-10-12", "2026-10-28", freq="5min", tz="Europe/Berlin", inclusive="left"
    )
    values = np.where(idx.hour >= 12, 1.73, 1.70)
    raw = pd.DataFrame(
        {
            "timestamp": (idx + pd.Timedelta(seconds=2)).astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": values,
            "status": "open",
            "source": "influxdb",
        }
    )
    rows, _ = normalize_observations(raw, cfg)
    assert (
        fit(prepare_series(rows, cfg)[0], "2026-10-28", cfg)["law_rise_outside_noon"]
        == 0
    )


def test_missing_poll_time_for_rise_fails_closed(cfg):
    raw = _noon_step_observations(violate_day=pd.Timestamp("2026-07-20").date())
    rows, _ = normalize_observations(raw, cfg)
    series = prepare_series(rows, cfg)[0]
    series.frame.loc[pd.Timestamp("2026-07-20T13:00:00Z"), "observed_at"] = pd.NaT
    with pytest.raises(ValueError, match="ungültige Beobachtungszeit"):
        fit(series, "2026-08-01", cfg)


def test_offset_noon_events_do_not_create_false_station_gate(cfg):
    from app.regime_monitor import station_blocked

    raw = _noon_step_observations()
    local = pd.to_datetime(raw["timestamp"], utc=True).dt.tz_convert("Europe/Berlin")
    raw["timestamp"] = (local + pd.Timedelta(seconds=2)).astype(str)
    rows, _ = normalize_observations(raw, cfg)
    baseline = fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)
    assert not station_blocked(baseline)

    # Many actual afternoon rises still trigger the unchanged safety gate.
    raw.loc[local.dt.hour >= 15, "price"] += 0.02
    rows, _ = normalize_observations(raw, cfg)
    afternoon = fit(prepare_series(rows, cfg)[0], "2026-08-01", cfg)
    assert afternoon["law_rise_outside_noon"] >= 10
    assert station_blocked(afternoon)


def test_vector_pava_matches_scalar_exactly_on_large_path_matrix():
    from engine.models import _isotonic_decreasing_rows, isotonic_decreasing

    rng = np.random.default_rng(2026)
    paths = rng.normal(1.7, 0.04, (2000, 288))
    paths[0] = np.linspace(2.0, 1.0, 288)
    paths[1] = 1.7
    paths[2, :4] = [1.0, 1.79, 1.0, 1.79]
    paths[3, ::2] = 2.49
    expected = np.stack([isotonic_decreasing(row) for row in paths])
    actual = _isotonic_decreasing_rows(paths)
    np.testing.assert_array_equal(actual, expected)
    assert _isotonic_decreasing_rows(np.empty((0, 288))).shape == (0, 288)


def test_project_paths_exact_with_common_nan_mask_and_duplicate_rows():
    from engine.models import isotonic_decreasing, project_paths

    rng = np.random.default_rng(57)
    paths = rng.normal(1.7, 0.1, (2000, 288))
    paths[0, :4] = [1.0, 1.79, 1.0, 1.79]
    paths[1] = paths[0]
    paths[:, 22:28] = np.nan
    paths[2, :] = 1.7
    index = pd.date_range("2026-10-05 12:00", periods=288, freq="5min", tz="UTC")
    cfg = Config()
    segments = [(0, 288, index[0].tz_convert(cfg.timezone))]
    expected = paths.copy()
    for row in expected:
        finite = np.isfinite(row)
        row[finite] = isotonic_decreasing(row[finite])
    actual = project_paths(paths.copy(), index, cfg, segments=segments)
    np.testing.assert_array_equal(actual, expected)
