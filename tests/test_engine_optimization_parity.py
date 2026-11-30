"""Parität der vektorisierten Standardpfade gegen ihre naive Definition.

Die Optimierungen (Teil B, Methoden 2 + 3) sind seit dem Abschluss fest
verdrahtet — es gibt keinen Referenz-Zweig im Produktivcode mehr, gegen den
sich per Schalter vergleichen ließe. Deshalb stehen die Referenzen hier: jede
prüft, dass der schnelle Pfad **dieselbe Zahl** liefert wie die einfache,
langsame Definition (PAVA, ``np.nanquantile``, Konkatenieren + Median,
isinstance-JSON). Methode 1 (IRLS-Warm-Start/Cholesky) ist ausgebaut; der
Huber-Solver läuft auf dem ``lstsq``-Referenzpfad, was hier ebenfalls
abgedeckt ist.
"""

import json
import math
import warnings

import numpy as np
import pandas as pd
import pytest

from engine import models, selection, storage
from engine.config import Config
from engine.holidays import holiday_flags


def _reference_huber_irls(x, y, rounds=30, c=1.345, tol=1e-8):
    """Huber-IRLS, exakt so wie die Dokumentation ihn definiert (``lstsq``)."""
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    for _ in range(rounds):
        residual = y - x @ beta
        scale = max(
            1.4826 * float(np.median(np.abs(residual - np.median(residual)))), 0.0005
        )
        weight = np.minimum(1.0, c * scale / np.maximum(np.abs(residual), 1e-12))
        root = np.sqrt(weight)
        updated = np.linalg.lstsq(x * root[:, None], y * root, rcond=None)[0]
        if np.max(np.abs(updated - beta)) < tol:
            return updated
        beta = updated
    return beta


def test_huber_fit_is_the_lstsq_reference_path():
    rng = np.random.default_rng(41)
    x = np.column_stack((np.ones(500), rng.normal(size=(500, 4))))
    y = x @ np.array([1.0, 0.1, -0.2, 0.3, 0.4]) + rng.normal(0, 0.03, 500)
    np.testing.assert_allclose(
        models.huber_fit(x, y), _reference_huber_irls(x, y), atol=0.0, rtol=0.0
    )


def test_huber_fit_survives_collinear_columns():
    """Kein Kollinearitäts-Sonderpfad nötig: ``lstsq`` liefert Minimum-Norm.

    Methode 1 brauchte für ``X^T W X`` einen Rückfall auf die SVD, sobald die
    Normalgleichungen schlecht konditioniert waren. Der Referenzpfad löst von
    Anfang an mit ``lstsq`` — eine doppelt vorkommende Spalte (hier:
    konstantes ``jump_age`` ohne beobachteten Sprung) ist damit kein
    Sonderfall.
    """
    rng = np.random.default_rng(7)
    x = np.column_stack((np.ones(400), rng.normal(size=(400, 3))))
    y = x @ np.array([1.6, 0.2, -0.1, 0.3]) + rng.normal(0, 0.02, 400)
    singular = np.column_stack((x, x[:, 1]))
    beta = models.huber_fit(singular, y)
    plain = models.huber_fit(x, y)
    assert np.all(np.isfinite(beta))
    # Minimum-Norm teilt den Koeffizienten der doppelt vorkommenden Spalte
    # exakt hälftig — und beide Hälften zusammen ergeben den Koeffizienten
    # des nicht-kollinearen Fits.
    np.testing.assert_allclose(beta[1], beta[4], rtol=1e-12, atol=0)
    # IRLS bricht bei ``max|Δβ| < 1e-8`` ab; zwei Designmatrizen können also
    # eine Iteration früher/später stoppen — Koeffizienten stimmen bis auf
    # diese Konvergenzschwelle überein, nicht bitgenau.
    np.testing.assert_allclose(beta[1] + beta[4], plain[1], rtol=1e-6, atol=1e-9)
    # Derselbe Spaltenraum ⇒ dieselbe fitted-Kurve (die IRLS-Abbruchschwelle
    # liegt bei 1e-8 auf beta, also ist die Kurve nicht bitgleich).
    np.testing.assert_allclose(singular @ beta, x @ plain, rtol=0, atol=1e-6)


def _reference_pava(values):
    """Pool-adjacent-violators in der Lehrbuchform (NumPy-Arrays als Stapel)."""
    values = np.asarray(values, dtype=float)
    if values.size < 2:
        return values.copy()
    block_values = np.empty(values.size, dtype=float)
    block_counts = np.empty(values.size, dtype=np.int64)
    top = 0
    for value in values:
        block_values[top] = float(value)
        block_counts[top] = 1
        top += 1
        while top > 1 and block_values[top - 2] < block_values[top - 1]:
            count = block_counts[top - 2] + block_counts[top - 1]
            block_values[top - 2] = (
                block_values[top - 2] * block_counts[top - 2]
                + block_values[top - 1] * block_counts[top - 1]
            ) / count
            block_counts[top - 2] = count
            top -= 1
    result = np.empty(values.size, dtype=float)
    start = 0
    for position in range(top):
        count = int(block_counts[position])
        result[start : start + count] = block_values[position]
        start += count
    return result


@pytest.mark.parametrize(
    "shape",
    [
        "already_decreasing",
        "already_increasing",
        "mixed",
        "constant",
        "ties",
        "single",
        "with_nan_free_zeros",
    ],
)
def test_isotonic_decreasing_matches_reference(shape):
    rng = np.random.default_rng(49)
    if shape == "already_decreasing":
        values = -np.sort(rng.normal(size=200))
    elif shape == "already_increasing":
        values = np.sort(rng.normal(size=200))
    elif shape == "constant":
        values = np.full(50, 1.75)
    elif shape == "ties":
        values = np.round(rng.normal(size=60), 0)
    elif shape == "single":
        values = np.array([1.63])
    elif shape == "with_nan_free_zeros":
        values = np.where(rng.random(120) < 0.3, 0.0, rng.normal(size=120))
    else:
        values = rng.normal(size=200)
    np.testing.assert_array_equal(
        models.isotonic_decreasing(values), _reference_pava(values)
    )


_EPS = np.finfo(float).eps


def _quantile_tolerance(paths) -> float:
    """Absolute Schranke: wenige ulp der **Operanden**-Skala.

    Die einseitige Interpolation des schnellen Pfads (``lo + (hi−lo)·t``) und
    NumPys zweigeteilte Formel (``hi − (hi−lo)·(1−t)`` für ``t ≥ 0,5``) weichen
    um höchstens ein letztes Bit der Operanden ab. Eine reine
    **Relative**toleranz wäre falsch: Bei einem Interpolationsergebnis nahe 0
    (Auslöschung zwischen ``lo`` und ``hi``) ist der relative Fehler groß,
    obwohl absolut nur ein ulp der Preisskala daneben liegt.
    """
    finite = np.isfinite(paths)
    scale = float(np.abs(paths[finite]).max()) if finite.any() else 1.0
    return 8.0 * _EPS * max(1.0, scale)


def _nanquantile_reference(paths, quantiles):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanquantile(paths, quantiles, axis=0).T


def test_fast_path_quantiles_match_nanquantile():
    rng = np.random.default_rng(53)
    paths = rng.normal(size=(103, 12))
    paths[:, 0] = np.nan  # vollständig fehlende Spalte (Nacht-/Schließzeit)
    paths[3:7, 1] = np.nan  # gemischte Spalte → Rückfall auf np.nanquantile
    expected = _nanquantile_reference(paths, models.QUANTILES)
    actual = models._fast_path_quantiles(paths)
    assert actual.shape == expected.shape
    # Vollständig fehlende Spalten bleiben ehrlich NaN.
    assert np.all(np.isnan(actual[0]))
    np.testing.assert_allclose(
        actual, expected, rtol=0.0, atol=_quantile_tolerance(paths), equal_nan=True
    )


def test_fast_path_quantiles_last_bit_is_known_not_hidden():
    """Der 1-ulp-Fall ist belegt, benannt — und in der Veröffentlichung null.

    Konkrete Zelle (Spalte 11 des ``seed=53``-Arrays, Niveau 0,9):
    ``t = 0,8`` → einseitig ``1,0264372305534804``, NumPy zweigeteilt
    ``1,0264372305534801``. Ein Docstring, der hier „exakt“ behauptet, wäre
    falsch; ein Test, der es verschweigt, auch.
    """
    rng = np.random.default_rng(53)
    paths = rng.normal(size=(103, 12))
    paths[:, 0] = np.nan
    paths[3:7, 1] = np.nan
    actual = models._fast_path_quantiles(paths)
    expected = _nanquantile_reference(paths, models.QUANTILES)

    # Genau diese Zelle weicht ab — der Fall ist real, nicht hypothetisch.
    assert actual[11, 3] != expected[11, 3]
    # Mechanik: einseitig vs. zweigeteilt auf denselben Ordnungsstatistiken.
    column = np.sort(paths[:, 11])
    t = 0.9 * (len(column) - 1)
    lo, hi = int(np.floor(t)), int(np.ceil(t))
    frac = t - lo
    a, b = column[lo], column[hi]
    assert actual[11, 3] == a + (b - a) * frac  # einseitig (schneller Pfad)
    assert expected[11, 3] == b - (b - a) * (1.0 - frac)  # NumPy, t >= 0,5
    # Größe: ein letztes Bit, und auf Veröffentlichungs-Präzision null.
    assert abs(actual[11, 3] - expected[11, 3]) <= 2 * _EPS * abs(b)
    assert round(float(actual[11, 3]), 3) == round(float(expected[11, 3]), 3)


def test_fast_path_quantiles_cover_all_levels():
    rng = np.random.default_rng(59)
    paths = rng.normal(size=(401, 5))
    expected = _nanquantile_reference(paths, models.QUANTILES)
    actual = models._fast_path_quantiles(paths)
    np.testing.assert_allclose(
        actual, expected, rtol=0.0, atol=_quantile_tolerance(paths)
    )
    # Monotonie über die Niveaus — eine Ordnungsstatistik-Interpolation, die
    # die Niveaureihenfolge verletzt, wäre ein echter Fehler.
    assert np.all(np.diff(actual, axis=1) >= 0)


def test_fast_path_quantiles_round_identically():
    """Auf Veröffentlichungs-Präzision (0,1 ct/L) ist die Abweichung null."""
    rng = np.random.default_rng(61)
    paths = rng.normal(1.65, 0.05, size=(1001, 9))
    actual = models._fast_path_quantiles(paths)
    expected = _nanquantile_reference(paths, models.QUANTILES)
    np.testing.assert_array_equal(np.round(actual, 3), np.round(expected, 3))


def _reference_day_bootstrap(delta, days, n_boot, rng, half_life):
    """Tagesblöcke ziehen, poolen, Median — die Definition aus dem Docstring."""
    valid = ~np.isnan(days) & np.isfinite(delta)
    v_days, v_delta = days[valid], delta[valid]
    uniq = np.unique(v_days)
    blocks = [v_delta[v_days == day] for day in uniq]
    day_med = np.array([float(np.median(block)) for block in blocks], dtype=float)
    boots = np.full(n_boot, np.nan, dtype=float)
    if not blocks:
        return boots, day_med
    weights = selection.exp_weights(len(blocks), half_life)
    if weights is not None:
        cdf = np.cumsum(weights)
        cdf /= cdf[-1]
    for position in range(n_boot):
        if weights is None:
            take = rng.integers(0, len(blocks), size=len(blocks))
        else:
            take = np.searchsorted(cdf, rng.random(len(blocks)), side="right")
        pooled = np.concatenate([blocks[i] for i in take])
        boots[position] = np.median(pooled)
    return boots, day_med


@pytest.mark.parametrize("half_life", [None, 4.0])
def test_day_bootstrap_matches_naive_pooling(half_life):
    rng = np.random.default_rng(17)
    days = np.repeat(np.arange(12, dtype=float), 20)
    delta = rng.integers(-20, 20, len(days)) / 1000
    delta[2] = np.nan
    actual = selection._day_block_bootstrap(
        delta, days, 150, np.random.default_rng(2), half_life
    )
    expected = _reference_day_bootstrap(
        delta, days, 150, np.random.default_rng(2), half_life
    )
    for got, want in zip(actual, expected):
        np.testing.assert_array_equal(got, want)


def test_day_bootstrap_handles_empty_input():
    boots, day_med = selection._day_block_bootstrap(
        np.array([np.nan, np.nan]),
        np.array([np.nan, np.nan]),
        5,
        np.random.default_rng(3),
    )
    assert boots.shape == (5,)
    assert np.all(np.isnan(boots))
    assert len(day_med) == 0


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


def test_weighted_block_draws_match_generator_choice():
    """``searchsorted`` auf der kumulierten Verteilung = ``Generator.choice``.

    Der schnelle Pfad zieht gewichtete Blöcke ohne die allgemeine
    ``choice``-API. Beide müssen dieselbe Ziehfolge aus demselben RNG-Strom
    liefern — sonst wäre jede Recency-Gewichtung (Issue 46) verschoben.
    """
    weights = 0.5 ** (np.arange(30) / 14.0)
    weights = weights / weights.sum()
    cumulative = np.cumsum(weights)
    cumulative /= cumulative[-1]
    fast = np.searchsorted(
        cumulative, np.random.default_rng(23).random(500), side="right"
    )
    slow = np.random.default_rng(23).choice(30, size=500, p=weights)
    np.testing.assert_array_equal(fast, slow)


def test_features_accept_precomputed_local_index():
    index = pd.date_range("2026-10-24", periods=700, freq="5min", tz="UTC")
    cfg = Config()
    np.testing.assert_array_equal(
        models.features(index, cfg),
        models.features(index, cfg, local=index.tz_convert(cfg.timezone)),
    )
    np.testing.assert_array_equal(
        models.slots(index, cfg),
        models.slots(index, cfg, local=index.tz_convert(cfg.timezone)),
    )


def test_holiday_flags_cache_returns_copies():
    """Der Gitter-Cache darf nie eine veränderliche Maske herausgeben.

    Ein Aufrufer, der die Maske überschreibt (Holiday-Pool vs. Trainings-
    fenster), würde sonst den Cache vergiften.
    """
    index = pd.date_range("2026-10-24", periods=700, freq="5min", tz="UTC")
    cfg = Config()
    first, _ = holiday_flags(index, "HE", cfg.timezone)
    first[:] = -1
    second, _ = holiday_flags(index, "HE", cfg.timezone)
    assert np.all(second >= 0)


def _reference_json_safe(value):
    """isinstance-Kette — die langsame, aber offensichtliche Definition."""
    if isinstance(value, np.ndarray):
        return _reference_json_safe(value.tolist())
    if isinstance(value, dict):
        return {key: _reference_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_reference_json_safe(item) for item in value]
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    return value


def test_json_safe_matches_isinstance_chain():
    payload = {
        "x": np.array([[1.0, np.nan], [np.inf, -0.0]]),
        "scalar": np.array(np.nan),
        "name": "ä",
        "v": np.int64(4),
        "flag": np.bool_(True),
        "nested": [{"a": (np.float64(1.5), None, np.inf)}],
        "ints": np.arange(3, dtype=np.int32),
    }
    assert storage.json_safe(payload) == _reference_json_safe(payload)
    assert json.loads(json.dumps(storage.json_safe(payload), allow_nan=False))


def test_write_json_is_byte_identical_to_streaming(tmp_path):
    payload = {
        "x": np.array([[1.0, np.nan], [np.inf, -0.0]]),
        "scalar": np.array(np.nan),
        "name": "ä",
        "v": np.int64(4),
        "rows": [{"ts": "2026-10-24T12:00:00+00:00", "q": round(1.6345, 3)}] * 50,
    }
    for indent in (2, None):
        buffered = tmp_path / f"buffered-{indent}.json"
        streamed = tmp_path / f"streamed-{indent}.json"
        size = storage.write_json(buffered, payload, indent=indent)
        with streamed.open("w", encoding="utf-8") as handle:
            json.dump(
                _reference_json_safe(payload),
                handle,
                ensure_ascii=False,
                allow_nan=False,
                indent=indent,
                separators=None if indent else (",", ":"),
            )
            handle.write("\n")
        assert buffered.read_bytes() == streamed.read_bytes()
        assert size == buffered.stat().st_size
