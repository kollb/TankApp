"""Unit-Tests für die entkoppelte Platt/Logistic-Kalibrierung in app.pside."""

from __future__ import annotations

import math

from app.pside import (
    THETA_CT,
    apply_decision_calibration,
    calibrate_platt_probability,
)


def test_theta_contract_unchanged():
    assert THETA_CT == 1.0


def test_apply_decision_calibration_passthrough_without_config():
    assert apply_decision_calibration(0.6123, None) == 0.6123
    assert apply_decision_calibration(None, {"method": "platt_logistic"}) is None
    assert apply_decision_calibration(0.5, {"method": "unknown"}) == 0.5
    assert apply_decision_calibration(0.5, {"method": "platt_logistic"}) == 0.5


def test_calibrate_platt_handles_missing_and_non_finite():
    assert calibrate_platt_probability(None, intercept=1.0, slope=0.5) is None
    assert calibrate_platt_probability(float("nan"), intercept=1.0, slope=0.5) is None
    assert calibrate_platt_probability(float("inf"), intercept=1.0, slope=0.5) is None


def test_calibrate_platt_lifts_flattened_raw_probability():
    # Nachbildung des beobachteten Fehlers: raw_p ~ 0.60 bei realem y ~ 0.83.
    cal = {"method": "platt_logistic", "intercept": 1.5, "slope": 0.12}
    out = apply_decision_calibration(0.6002, cal)
    assert out is not None
    assert 0.80 < out < 0.86


def test_calibrate_platt_extreme_inputs_stay_bounded():
    low = calibrate_platt_probability(0.0, intercept=0.0, slope=1.0)
    high = calibrate_platt_probability(1.0, intercept=0.0, slope=1.0)
    assert low is not None and math.isfinite(low) and 0.0 <= low <= 1.0
    assert high is not None and math.isfinite(high) and 0.0 <= high <= 1.0
    assert low < high
