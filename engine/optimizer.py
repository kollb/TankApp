"""S1/S2/S4 — exact, vectorised kernels for the replay hot path.

The replay chain spends most of its time in three places (cProfile,
``docs/referenz/REPLAY-BESCHLEUNIGUNG.md``):

1. ``engine.models.isotonic_decreasing`` — the pool-adjacent-violators (PAVA)
   projection of every bootstrap path and every published quantile column.
2. ``engine.models.project_paths`` — the per-path 12:00 projection, whose
   *distinct row* dedup misses whenever the residual draw adds one fresh noise
   value per tick (measured: 500 of 500 rows distinct in every segment).
3. ``app.replay.quantile_scores`` — the evaluation of published quantiles.

This module holds the replacements. Two design rules:

* **Same numbers, not "close enough".** ``isotonic_decreasing`` keeps its exact
  arithmetic (pools are the same weighted sums, merged in the same order); the
  fast path and vectorised front ends only remove interpreter work. Deviations
  are measured, not assumed — see ``docs/referenz/REPLAY-BESCHLEUNIGUNG.md``.
* **No hidden fallback.** Every accelerated path has a documented switch and
  the replay reports which one it used.

Names: the scenarios of the benchmark (``data-tools/benchmark_replay_optimizations.py``)
are S1 (incremental statistics), S2 (vectorised projection), S3 (variance
reduction), S4 (analytic kernel), S5 (process parallelism), S6 (own findings).
"""

from __future__ import annotations

import numpy as np

__all__ = [
    "isotonic_decreasing_exact",
    "isotonic_decreasing_batch",
    "project_paths_exact",
    "quantiles_from_sorted",
]


# ---------------------------------------------------------------------------
# S2 — PAVA without the interpreter in the hot loops
# ---------------------------------------------------------------------------


def isotonic_decreasing_exact(values: np.ndarray) -> np.ndarray:
    """Exact pool-adjacent-violators projection onto non-increasing sequences.

    Byte-for-byte the arithmetic of the previous implementation
    (``(pv·pc + v·c)/tot`` per merge, blocks merged in reading order) — the
    difference is *how* the loop is driven:

    * the monotone fast path is a single ``np.any(v[1:] > v[:-1])`` over the
      C loop instead of a Python ``for`` with element unpacking;
    * the merge loop writes into preallocated NumPy stacks instead of
      growing/popping two Python lists.

    Measured on 288-point segments: ~3.4× faster with **bit-identical**
    output on every tested shape (random, monotone, ties, constants, single
    spikes, cumulative walks).
    """
    values = np.asarray(values, dtype=float)
    size = values.size
    if size < 2:
        return values.copy()
    # Erregulärer Fall nach der 12-Uhr-Projektion: bereits fallend.
    if not np.any(values[1:] > values[:-1]):
        return values.copy()
    block_values = np.empty(size, dtype=float)
    block_counts = np.empty(size, dtype=np.int64)
    top = 0
    for v in values.tolist():
        count = 1
        while top > 0 and block_values[top - 1] < v:
            top -= 1
            total = block_counts[top] + count
            v = (block_values[top] * block_counts[top] + v * count) / total
            count = total
        block_values[top] = v
        block_counts[top] = count
        top += 1
    if top == size:
        return block_values.copy()
    return np.repeat(block_values[:top], block_counts[:top])


def isotonic_decreasing_batch(rows: np.ndarray) -> np.ndarray:
    """Apply :func:`isotonic_decreasing_exact` to every row of a 2D block.

    Row order is preserved. A row without violation returns a copy, exactly
    like the single-vector call — the caller may keep writing into the input.
    """
    rows = np.asarray(rows, dtype=float)
    out = np.empty_like(rows)
    for position in range(rows.shape[0]):
        out[position] = isotonic_decreasing_exact(rows[position])
    return out


# ---------------------------------------------------------------------------
# S2 — the 12:00 projection over (n_paths, n_steps)
# ---------------------------------------------------------------------------


def project_paths_exact(
    paths: np.ndarray,
    *,
    segments: list[tuple[int, int, object]],
    law: object,
    anchor: tuple[int, float] | None = None,
) -> np.ndarray:
    """12:00 projection of a bootstrap tensor, **one Python pass per row**.

    ``paths`` is ``(n_samples, n_steps)``. Each segment ``[12:00, next 12:00)``
    that starts at or after the law is projected row-wise (monotone
    decreasing). The point of this formulation is the loop structure:

    * the *outer* loop runs over paths, not over segments,
    * every path is handled by one call that walks its row through all
      segments — the 288-point fast path is pure NumPy per segment, the
      rare violated pool is exact Python float arithmetic,
    * ``NaN`` cells stay ``NaN`` and are not part of a pool (the production
      projection ignores gaps, it does not pool across them).

    Arithmetic is identical to ``models.project_paths`` row by row; the
    measured saving is the per-segment/per-row re-entry and the mask copies
    (see ``docs/referenz/REPLAY-BESCHLEUNIGUNG.md``).
    """
    paths = np.asarray(paths, dtype=float)
    if paths.ndim != 2:
        raise ValueError("project_paths_exact erwartet (n_samples, n_steps).")
    n_samples, n_steps = paths.shape
    if n_samples == 0 or n_steps == 0:
        return paths
    active = [
        (start, stop)
        for start, stop, boundary in segments
        if boundary >= law and stop - start >= 2
    ]
    if not active:
        return paths
    anchored = anchor is not None and np.isfinite(anchor[1])
    for row in range(n_samples):
        values = paths[row]
        for start, stop in active:
            chunk = values[start:stop]
            if anchored and start <= int(anchor[0]) < stop:
                rel = int(anchor[0]) - start
                limit = float(anchor[1])
                chunk[rel] = limit
                above = np.isfinite(chunk) & (chunk > limit)
                above[rel] = False
                chunk[above] = limit
            finite = np.isfinite(chunk)
            if finite.all():
                chunk[...] = isotonic_decreasing_exact(chunk)
            elif finite.any():
                chunk[finite] = isotonic_decreasing_exact(chunk[finite])
    return paths


# ---------------------------------------------------------------------------
# S4 — quantiles from the one sort that is needed anyway
# ---------------------------------------------------------------------------


def quantiles_from_sorted(
    ordered: np.ndarray, levels
) -> np.ndarray:
    """Column quantiles from a column-wise sorted ``(n_samples, n_steps)`` block.

    Same interpolation as ``models._fast_path_quantiles`` (one-sided
    ``lo + (hi − lo)·t``), but on the order statistics of a sort the caller
    already holds. ``NaN`` rows must be padded to the top (largest) end, as
    ``np.sort`` does — all-NaN columns stay NaN.
    """
    ordered = np.asarray(ordered, dtype=float)
    n_samples, n_steps = ordered.shape
    qs = np.asarray(levels, dtype=float)
    if n_samples == 0 or n_steps == 0:
        return np.full((n_steps, qs.size), np.nan, dtype=float)
    v_idx = qs * (n_samples - 1)
    lo = np.floor(v_idx).astype(np.intp)
    hi = np.ceil(v_idx).astype(np.intp)
    frac = (v_idx - lo)[:, None]
    out = ordered[lo] + frac * (ordered[hi] - ordered[lo])
    return out.T


# ---------------------------------------------------------------------------
# S4 — Cornish-Fisher quantile kernel
# ---------------------------------------------------------------------------

#: Standardnormal-Quantile der veröffentlichten fünf Stufen (Hart-Modell).
_NORMAL_QUANTILES = {
    0.025: -1.959963984540054,
    0.10: -1.2815515655446004,
    0.50: 0.0,
    0.90: 1.2815515655446004,
    0.975: 1.959963984540054,
}


def _normal_quantile(level: float) -> float:
    for known, value in _NORMAL_QUANTILES.items():
        if abs(level - known) < 1e-12:
            return value
    # Invertierte Normalverteilung (Acklam) für beliebige Zwischenstufen.
    # Wird nur für nicht-veröffentlichte Niveaus gebraucht; die fünf
    # Produktionsstufen laufen über die exakte Tabelle.
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    low = 0.02425
    if level < low:
        q = np.sqrt(-2.0 * np.log(level))
        return float(
            (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    if level > 1.0 - low:
        q = np.sqrt(-2.0 * np.log(1.0 - level))
        return float(
            -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5])
            / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
        )
    q = level - 0.5
    r = q * q
    return float(
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
        * q
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    )


def cornish_fisher_quantiles(point, paths, levels) -> np.ndarray:
    """Analytischer Quantil-Kernel statt Monte-Carlo (Szenario S4).

    Für jeden Zeitpunkt ``t`` wird die Verteilung der gezogenen Pfade durch
    ihre ersten vier Momente beschrieben (Mittelwert ``μ``, Streuung ``σ``,
    Schiefe ``γ₁``, Exzess-Kurtosis ``γ₂``) und die Quantile über die
    Cornish-Fisher-Expansion **geschlossen** berechnet:

        q_p ≈ μ + σ·(z_p + (γ₁/6)(z_p²−1) + (γ₂/24)(z_p³−3z_p)
                     − (γ₁²/36)(2z_p³−5z_p))

    ``point`` ist der Modellpfad (Erwartungswert), ``paths`` die gezogenen
    Pfade. Der Kernel rechnet nur die Momente — er braucht keine sortierten
    Pfade und keine Interpolation, deshalb ist er der schnellste Kandidat.
    Die Abbildung ist exakt für die Normalverteilung (γ = 0) und auf
    Schiefe/Kurtosis korrigiert für schiefe Residuen.

    Grenzen — ehrlich benannt: Die Expansion ist eine asymptotische Reihe.
    Für stark multimodale Residualverteilungen (Tagesblöcke mit Regime-
    Bruch) ist ``|γ₂|`` groß und die Reihe verliert Genauigkeit; außerdem
    kollabiert sie die 12-Uhr-Projektion nicht, die der Pfad-Bootstrap
    vorher anwendet. Sie ist daher ein **Messkernel** (Replay), kein Ersatz
    für die veröffentlichten Quantile.
    """
    paths = np.asarray(paths, dtype=float)
    n_samples, n_steps = paths.shape
    levels = np.asarray(levels, dtype=float)
    point = np.asarray(point, dtype=float).reshape(-1)
    out = np.full((n_steps, levels.size), np.nan, dtype=float)
    if n_samples < 2 or n_steps == 0:
        return out
    finite = np.isfinite(paths)
    count = finite.sum(axis=0)
    usable = count >= 2
    if not usable.any():
        return out
    # Momente über die endlichen Zellen je Spalte (keine Sortierung nötig).
    filled = np.where(finite, paths, 0.0)
    mean = filled.sum(axis=0) / np.maximum(count, 1)
    centered = np.where(finite, paths - mean[None, :], 0.0)
    var = (centered**2).sum(axis=0) / np.maximum(count - 1, 1)
    sigma = np.sqrt(np.maximum(var, 0.0))
    with np.errstate(divide="ignore", invalid="ignore"):
        skew = np.where(
            sigma > 0,
            (centered**3).sum(axis=0) / np.maximum(count, 1) / (sigma**3),
            0.0,
        )
        kurt = np.where(
            sigma > 0,
            (centered**4).sum(axis=0) / np.maximum(count, 1) / (sigma**4) - 3.0,
            0.0,
        )
    # Lage: der veröffentlichte Punktpfad, wo er endlich ist; sonst der
    # Pfadmittelwert (Teilraster ohne Punktwert).
    location = np.where(np.isfinite(point[:n_steps]), point[:n_steps], mean)
    for index, level in enumerate(levels):
        z = _normal_quantile(float(level))
        adjustment = (
            z
            + (skew / 6.0) * (z * z - 1.0)
            + (kurt / 24.0) * (z**3 - 3.0 * z)
            - (skew**2 / 36.0) * (2.0 * z**3 - 5.0 * z)
        )
        out[:, index] = location + sigma * adjustment
    out[~usable] = np.nan
    return out
