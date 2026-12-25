"""P-Seite des Decision Layers: Bootstrap-Draws → Fenster-Verteilung (Konzept §4).

Der Modell-Worker reduziert die vollen Bootstrap-Pfade hier auf die kompakten
Größen, die der Decision Layer zur Laufzeit braucht:

- Fenster-Minima je Draw (Grundlage von ``P_besser`` und der F3-Fenster-P),
- Nowcast-Draws (``paths[:, 0]`` — Verteilung des aktuellen Preisniveaus,
  Grundlage von ``P_lohnt``).

Die eigentlichen Wahrscheinlichkeiten (relative Häufigkeiten über dieselben
Draws) rechnet ``app/pside.py`` ohne Numerik-Abhängigkeit aus — der
Live-API-Pfad bleibt frei von numpy/pandas.

Alle Größen sind relative Häufigkeiten über dieselben B Draws; NaN bedeutet
„Punkt/Block nicht gestützt“ (keine definierte Wahrscheinlichkeit). Die
gemeinsame Ziehung über Stationen (§4.2, A11) ist umgesetzt: Die Tages-Blöcke
werden stationsübergreifend gemeinsam gezogen
(``shared_day_uniforms``/``blocks_from_uniform``), und die Veröffentlichung
weist je Draw-Block ``shared`` aus (``app/model_jobs.py::_draws``) —
``TANKAPP_SHARED_DRAWS=0`` stellt die alte, unabhängige Ziehung für
Gegenmessungen wieder her.
"""

from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from .timeblocks import block_key_utc

# Konzept §4: B = 500 Draws für die relativen Häufigkeiten des Decision Layers.
DECISION_DRAWS = 500
# 2-h-Fenster (entspricht app/decide.py::_today_windows).
BLOCK_MINUTES = 120


def _block_keys(
    index: pd.DatetimeIndex, timezone_name: str, minutes: int
) -> pd.DatetimeIndex:
    """Canonical UTC block key for every sample, in sample order."""
    if len(index) == 0:
        return pd.DatetimeIndex([], tz="UTC")
    if index.tz is None:
        raise ValueError("block compression requires a timezone-aware index")
    return pd.DatetimeIndex(
        [
            block_key_utc(stamp.to_pydatetime(), timezone_name, minutes)
            for stamp in index
        ]
    ).tz_convert("UTC")


def block_ids(
    index: pd.DatetimeIndex, timezone: str, minutes: int = BLOCK_MINUTES
) -> np.ndarray:
    """Chronological block ID for each timestamp, DST-safe and UTC-identical.

    Blocks are local wall-clock calendar blocks, but their identity is the UTC
    instant of the applicable boundary. The two 02:00 occurrences in autumn
    therefore get different IDs; a missing 02:00 in spring is represented by
    the transition instant instead of an exception or a silently removed slot.
    """
    keys = _block_keys(index, timezone, minutes)
    ids, _ = pd.factorize(keys, sort=True)
    return ids


def block_starts(
    index: pd.DatetimeIndex, timezone: str, minutes: int = BLOCK_MINUTES
) -> pd.DatetimeIndex:
    """Canonical, unique block starts in chronological UTC order."""
    keys = _block_keys(index, timezone, minutes)
    if len(keys) == 0:
        return pd.DatetimeIndex([], tz="UTC")
    return pd.DatetimeIndex(sorted(set(keys))).tz_convert("UTC")


def block_minima(paths: np.ndarray, ids: np.ndarray) -> np.ndarray:
    """``(B, n_blocks)`` Minimum je Draw und Block; NaN für leere Blöcke.

    NaN an ungestützten Punkten (``predict(..., return_paths=True)``) bleibt
    NaN: ``np.nanmin`` ignoriert sie, ein Block ohne einen einzigen
    gestützten Punkt wird ganz NaN — „P=0“ und „keine Aussage“ bleiben
    unterscheidbar.
    """
    if len(ids) == 0 or paths.shape[0] == 0:
        return np.full((paths.shape[0], 0), np.nan)
    n_blocks = int(ids.max()) + 1
    out = np.full((paths.shape[0], n_blocks), np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)  # All-NaN → NaN
        for block in range(n_blocks):
            mask = ids == block
            if mask.any():
                out[:, block] = np.nanmin(paths[:, mask], axis=1)
    return out


def _row_nanquantile(values: np.ndarray, quantile: float) -> np.ndarray:
    """Linear nanquantile along rows without NumPy's per-row Python dispatch."""
    # NumPy preserves float32 arithmetic and has special infinity behaviour.
    # Keep its implementation for these rare inputs, including integer overflow.
    if values.dtype != np.float64 or np.isinf(values).any():
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            return np.nanquantile(values, quantile, axis=1)
    ordered = np.sort(values, axis=1)
    count = np.sum(~np.isnan(ordered), axis=1)
    position = np.maximum(count - 1, 0) * quantile
    lo = np.floor(position).astype(int)
    hi = np.ceil(position).astype(int)
    rows = np.arange(len(values))
    a, b = ordered[rows, lo], ordered[rows, hi]
    fraction = position - lo
    delta = b - a
    result = np.where(fraction >= 0.5, b - delta * (1 - fraction), a + delta * fraction)
    result[count == 0] = np.nan
    return result


def block_quantile(
    paths: np.ndarray, ids: np.ndarray, quantile: float = 0.25
) -> np.ndarray:
    """``(B, n_blocks)`` Quantil je Draw und Block; NaN für leere Blöcke.

    Wie :func:`block_minima`, aber für ein erreichbares Fenster-Quantil
    statt des ex-post-Minimums: z. B. 25-%-Perzentil oder Median
    innerhalb des 60–120-Min-Fensters. Ein kurzer Preis-Dip (einzelner
    5-Min-Punkt) schlägt damit nicht mehr als „bestes Fenster“ durch,
    während ein anhaltend günstiges Fenster weiter günstig bleibt
    (Phase 3, WP2).
    """
    if len(ids) == 0 or paths.shape[0] == 0:
        return np.full((paths.shape[0], 0), np.nan)
    if not 0.0 <= quantile <= 1.0:
        raise ValueError("quantile must be in [0, 1]")
    n_blocks = int(ids.max()) + 1
    out = np.full((paths.shape[0], n_blocks), np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for block in range(n_blocks):
            mask = ids == block
            if mask.any():
                # nanquantile ignores NaN (ungestützte Punkte) — wie nanmin.
                out[:, block] = _row_nanquantile(paths[:, mask], quantile)
    return out


def minima_quantiles(
    values, quantiles: tuple[float, ...] = (0.025, 0.1, 0.25, 0.5, 0.75, 0.9, 0.975)
) -> dict[str, float] | None:
    """Quantile einer Fenster-Minima-Spalte über die Draws — nur Diagnose.

    ``values`` sind die Fensterminima **eines** Fensters je Draw (also eine
    Spalte aus ``sliding_block_minima``). ``NaN`` heißt „Draw ohne Aussage“
    und zählt nicht mit. Rückgabe sind die Quantile plus ``n``/``mean``/
    ``min``/``max``; ohne einen einzigen endlichen Draw ``None`` — dieselbe
    Trennung wie bei den Pfaden („keine Aussage“ ≠ 0).

    Die Funktion rechnet **nichts** in die Prognose: Sie beschreibt die
    Verteilung, aus der ``app/pside.py`` die Ereigniswahrscheinlichkeit zählt.
    """
    array = np.asarray(values, dtype=float).reshape(-1)
    finite = array[np.isfinite(array)]
    if not finite.size:
        return None
    out = {
        "q" + f"{float(q) * 100:g}".replace(".", "_"): round(
            float(np.quantile(finite, q)), 4
        )
        for q in quantiles
    }
    out["mean"] = round(float(np.mean(finite)), 4)
    out["min"] = round(float(np.min(finite)), 4)
    out["max"] = round(float(np.max(finite)), 4)
    out["n"] = int(finite.size)
    return out


def nowcast_draws(paths: np.ndarray) -> np.ndarray:
    """``paths[:, 0]`` — Verteilung des aktuellen Preisniveaus (Nowcast, §4.2)."""
    if paths.shape[1] == 0:
        return np.full(paths.shape[0], np.nan)
    return paths[:, 0]


def sliding_block_minima(
    index: pd.DatetimeIndex,
    paths: np.ndarray,
    timezone: str,
    *,
    step_minutes: int = 5,
) -> tuple[pd.DatetimeIndex, np.ndarray]:
    """Minima of complete two-hour windows beginning each local clock hour.

    Window identity and duration are real UTC instants. In particular, the
    repeated autumn hour has two distinct starts. Missing path values remain
    missing; an incomplete *time grid* is rejected rather than manufacturing
    evidence for a partially covered window.

    Additiv zum Altformat veröffentlicht: ``app/model_jobs.py::_draws`` legt
    die Minima als versioniertes ``sliding``-Artefakt neben die disjunkten
    Blöcke, ``app/decide.py`` entscheidet daraus (``_overlapping_windows``)
    und vergibt die eigene M7-Kohorte ``decision-v2-sliding-60m``. Ein
    angeschnittenes Fenster erhält bewusst keine Verteilungswahrscheinlichkeit
    — dafür fehlen Präfix-/Suffix-Draws.
    """
    if index.tz is None:
        raise ValueError("sliding windows require a timezone-aware index")
    if step_minutes <= 0 or BLOCK_MINUTES % step_minutes or 60 % step_minutes:
        raise ValueError("step must divide both the stride and window duration")
    if paths.ndim != 2 or paths.shape[1] != len(index):
        raise ValueError("paths must have one column per timestamp")
    utc = index.tz_convert("UTC")
    if len(utc) > 1 and not np.all(
        (utc[1:] - utc[:-1]) == pd.Timedelta(minutes=step_minutes)
    ):
        raise ValueError("sliding windows require a regular increasing time grid")
    count = BLOCK_MINUTES // step_minutes
    starts = []
    columns = []
    for position in range(max(0, len(utc) - count + 1)):
        stamp = utc[position]
        if stamp.to_pydatetime() != block_key_utc(stamp.to_pydatetime(), timezone, 60):
            continue
        segment = paths[:, position : position + count]
        safe = np.where(np.isfinite(segment), segment, np.inf)
        values = safe.min(axis=1) if len(paths) else np.array([], dtype=float)
        columns.append(np.where(np.isfinite(values), values, np.nan))
        starts.append(stamp)
    result = np.column_stack(columns) if columns else np.empty((paths.shape[0], 0))
    return pd.DatetimeIndex(starts, tz="UTC"), result


def sliding_block_quantile(
    index: pd.DatetimeIndex,
    paths: np.ndarray,
    timezone: str,
    quantile: float = 0.25,
    *,
    step_minutes: int = 5,
) -> tuple[pd.DatetimeIndex, np.ndarray]:
    """Erreichbares Fenster-Quantil je Draw für stündlich startende 2-h-Fenster.

    Wie :func:`sliding_block_minima`, aber als Zeit-Quantil innerhalb des
    Fensters (z. B. 25-%-Perzentil) statt ex-post-Minimum. Kurze Dips zählen
    weniger, die Verteilung bleibt je Pfad erhalten (Phase 3, WP2).
    """
    if index.tz is None:
        raise ValueError("sliding windows require a timezone-aware index")
    if step_minutes <= 0 or BLOCK_MINUTES % step_minutes or 60 % step_minutes:
        raise ValueError("step must divide both the stride and window duration")
    if not 0.0 <= quantile <= 1.0:
        raise ValueError("quantile must be in [0, 1]")
    if paths.ndim != 2 or paths.shape[1] != len(index):
        raise ValueError("paths must have one column per timestamp")
    utc = index.tz_convert("UTC")
    if len(utc) > 1 and not np.all(
        (utc[1:] - utc[:-1]) == pd.Timedelta(minutes=step_minutes)
    ):
        raise ValueError("sliding windows require a regular increasing time grid")
    count = BLOCK_MINUTES // step_minutes
    starts = []
    columns = []
    for position in range(max(0, len(utc) - count + 1)):
        stamp = utc[position]
        if stamp.to_pydatetime() != block_key_utc(stamp.to_pydatetime(), timezone, 60):
            continue
        segment = paths[:, position : position + count]
        # nanquantile ignores NaN — ungestützte Punkte tragen keine Aussage.
        try:
            values = _row_nanquantile(segment, quantile)
        except ValueError:
            values = np.full(paths.shape[0], np.nan)
        columns.append(values)
        starts.append(stamp)
    result = np.column_stack(columns) if columns else np.empty((paths.shape[0], 0))
    return pd.DatetimeIndex(starts, tz="UTC"), result
