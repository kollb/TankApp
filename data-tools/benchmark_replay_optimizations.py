#!/usr/bin/env python3
"""Replay-Optimierung: Produktionspfad gegen Referenzlogik verifizieren.

**Stand nach Abschluss Teil B (30.11.2026).** Die vektorisierten
Optimierungen sind der einzige Standardpfad; experimentelle Schalter gibt es
nicht mehr:

* **Methode 2** — Block-Tensor, segmentweise PAVA-Deduplizierung, schnelle
  Quantile, exakte diskrete Ordnungsstatistik im Tages-Block-Bootstrap.
* **Methode 3** — gecachte Feiertags-/Feature-Gitter, typ-dispatchte
  JSON-Konvertierung, gepuffertes ``write_json``, spaltenweise
  Veröffentlichungs-Serialisierung.
* **Methode 1** (IRLS-Warm-Start/Cholesky) ist **verworfen** und ausgebaut:
  0,983× im Benchmark, also kein Speedup, dafür ein Kollinearitäts-Sonderpfad.
  Der Huber-Solver läuft auf dem ``lstsq``-Referenzpfad.

Weil es im Produktivcode keinen Referenz-Zweig mehr gibt, gegen den sich per
Schalter vergleichen ließe, **liegt die Referenzlogik hier**. Das Skript fährt
die unveränderte Produktionskette und rechnet jeden optimierten Baustein
zusätzlich mit seiner naiven Definition nach — auf dem Datensatz, der
übergeben wird.

Zwei Modi::

    # Default ohne externe Daten: deterministischer Ersatzbestand.
    # (CI-fähig, aber Stand heute in keinem Workflow aufgerufen.)
    OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \\
        .venv/bin/python data-tools/benchmark_replay_optimizations.py

    # Reale Daten: CSV-/Parquet-Export über 7–14 Tage
    .venv/bin/python data-tools/benchmark_replay_optimizations.py \\
        --history-csv data/exports/history.csv --days 14

    # Reine Laufzeitmessung ohne Referenz-Nachrechnung (nicht paritätsgeprüft)
    .venv/bin/python data-tools/benchmark_replay_optimizations.py --timing

Exit-Codes: ``0`` = Parität, ``1`` = Abweichung oder Fold-Fehler, ``2`` =
falsche Benutzung (Datei fehlt, Fenster außerhalb 7–14 Tage).

Der historische Einzelvergleich (Baseline / Methode 1 / 2 / 3) ist als
Abnahmebeleg archiviert und wird hier **nicht** neu geschrieben:
``docs/archiv/REPLAY-OPTIMIERUNG-2026-11-30.md`` bzw. ``.json``.

Grenzen: Ein Lauf auf dem Ersatzbestand ist Regression, kein Betriebsnachweis
(``docs/planung/LUECKEN.md``). Parität heißt „die Optimierung rechnet
dieselbe Zahl“ — sie sagt nichts über Modellgüte.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
import time
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
import pandas as pd

from app.config import Settings
from app.gate_context import STATISTICAL_CONTRACT_VERSION
from app.replay import fold_origins, run_replay
from engine import holidays, models, selection, storage
from engine.config import Config

MIN_VERIFICATION_DAYS = 7
MAX_VERIFICATION_DAYS = 14
# Einzig erlaubte Abweichung: ``_fast_path_quantiles`` interpoliert einseitig
# (``lo + (hi−lo)·t``), NumPy zweigeteilt (``hi − (hi−lo)·(1−t)`` für t ≥ 0,5) —
# algebraisch gleich, aber nicht in jedem Fall bitgleich (belegt: t = 0,8 →
# 1,0264372305534804 vs. …801, ein letztes Bit). Die Schranke ist **absolut**
# und skaliert mit der Preisskala der Operanden: eine relative Schranke würde
# bei einem Interpolationsergebnis nahe 0 (Auslöschung) grundlos anschlagen.
# Alles andere muss exakt null sein; auf 0,1 ct/L gerundet ist auch dieser
# Unterschied null.
QUANTILE_ULP_BUDGET = 8


# --------------------------------------------------------------------------
# Referenzlogik — die naive Definition jedes optimierten Bausteins
# --------------------------------------------------------------------------


def reference_isotonic(values: np.ndarray) -> np.ndarray:
    """Pool-adjacent-violators mit NumPy-Stapeln (Lehrbuchform)."""
    values = np.asarray(values, dtype=float)
    size = values.size
    if size < 2:
        return values.copy()
    block_values = np.empty(size, dtype=float)
    block_counts = np.empty(size, dtype=np.int64)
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
    out = np.empty(size, dtype=float)
    start = 0
    for position in range(top):
        count = int(block_counts[position])
        out[start : start + count] = block_values[position]
        start += count
    return out


def reference_quantiles(paths: np.ndarray, spec) -> np.ndarray:
    """``np.nanquantile`` je Spalte — die Definition ohne Ordnungsstatistik-Trick."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        return np.nanquantile(paths, spec, axis=0).T


def reference_project_paths(paths, index, cfg, segments) -> np.ndarray:
    """Zeilenweise 12-Uhr-Projektion — ohne Tagesblock-Schlüssel-Deduplizierung.

    Das ist der Pfad, den B15 beschleunigt hat: jede eindeutige Zeile eines
    Segments wird einzeln über ``noon_law_projection`` geschickt.
    """
    law = models.law_since_utc(cfg).tz_convert(cfg.timezone)
    for start, stop, boundary in segments:
        if boundary < law:
            continue
        chunk = paths[:, start:stop]
        dedup_input = np.where(np.isnan(chunk), np.inf, chunk)
        unique, inverse = np.unique(dedup_input, axis=0, return_inverse=True)
        sub_index = index[start:stop]
        sub_segments = [(0, stop - start, boundary)]
        for row in range(len(unique)):
            row_values = np.where(unique[row] == np.inf, np.nan, unique[row])
            unique[row] = models.noon_law_projection(
                row_values, sub_index, cfg, segments=sub_segments
            )
        paths[:, start:stop] = unique[inverse]
    return paths


def reference_profile_level(values: np.ndarray, slot_index: np.ndarray) -> np.ndarray:
    """Median je Slot über eine Boolean-Maske — ohne Sortierung/Searchsorted."""
    level = np.full(288, np.nan)
    for slot in range(288):
        mask = slot_index == slot
        if mask.any():
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                level[slot] = np.nanmedian(values[mask])
    return level


def reference_training_block_dates(model: dict, cfg: Config):
    """Kalendertage über das 5-Minuten-Raster statt über das Tagesraster."""
    try:
        start = models.utc_time(model["training_start"], cfg.timezone)
        origin = models.utc_time(model["origin"], cfg.timezone)
    except (KeyError, ValueError, TypeError):
        return None
    index = pd.date_range(
        start, origin, freq=f"{cfg.step_minutes}min", inclusive="left"
    )
    if len(index) == 0:
        return None
    dates = pd.unique(index.tz_convert(cfg.timezone).strftime("%Y-%m-%d"))
    return np.asarray(dates)


def reference_day_block_bootstrap(delta, days, n_boot, rng, half_life_days=None):
    """Tagesblöcke ziehen, konkatenieren, ``np.median`` — ohne Histogramm-Trick."""
    valid = ~np.isnan(days) & np.isfinite(delta)
    v_days, v_delta = days[valid], delta[valid]
    blocks = [v_delta[v_days == day] for day in np.unique(v_days)]
    day_med = np.array([float(np.median(b)) for b in blocks], dtype=float)
    boots = np.full(n_boot, np.nan, dtype=float)
    if not blocks:
        return boots, day_med
    weights = selection.exp_weights(len(blocks), half_life_days)
    cdf = None
    if weights is not None:
        cdf = np.cumsum(weights)
        cdf /= cdf[-1]
    for position in range(n_boot):
        if weights is None:
            take = rng.integers(0, len(blocks), size=len(blocks))
        else:
            take = np.searchsorted(cdf, rng.random(len(blocks)), side="right")
        pooled = np.concatenate([blocks[i] for i in take])
        size = pooled.size
        half = size >> 1
        if size & 1:
            boots[position] = np.partition(pooled, half)[half]
        else:
            part = np.partition(pooled, (half - 1, half))
            boots[position] = 0.5 * (part[half - 1] + part[half])
    return boots, day_med


def reference_json_safe(value):
    """isinstance-Kette — die langsame, aber offensichtliche Definition."""
    if isinstance(value, np.ndarray):
        return reference_json_safe(value.tolist())
    if isinstance(value, dict):
        return {key: reference_json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [reference_json_safe(item) for item in value]
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    return value


# --------------------------------------------------------------------------
# Paritäts-Sonde
# --------------------------------------------------------------------------


#: Bausteine, die ein Lauf erreichen sollte. Fehlt einer, ist das kein
#: Fehler — aber auch kein Nachweis. Ein Export mit weniger als vier
#: Stationen etwa erreicht ``day_block_bootstrap`` nie, weil die
#: Leave-one-out-Basis der Stationsauswahl ≥4 Stationen verlangt.
EXPECTED_CHECKS = (
    "isotonic_decreasing",
    "fast_path_quantiles",
    "project_paths",
    "profile_level",
    "training_block_dates",
    "holiday_flags_cache",
    "json_safe",
    "day_block_bootstrap",
)


class ParityProbe:
    """Rechnet jeden optimierten Baustein mit der Referenzlogik nach.

    Die Sonde ersetzt die Produktionsfunktionen durch Hüllen, die **zuerst**
    den Produktionspfad ausführen (die Kette läuft also unverändert) und dann
    die Referenz. Abweichungen werden gesammelt, nicht verschluckt.

    Voraussetzung: serielle Ausführung (``model_workers=1``) — Hüllen leben
    im Elternprozess und überleben keinen ``ProcessPoolExecutor``.
    """

    def __init__(self) -> None:
        self.checks: dict[str, dict] = {}
        self._originals: dict[tuple, object] = {}

    # -- Buchhaltung ------------------------------------------------------

    def _record(self, name: str, ok: bool, diff: float | None, extra: str = "") -> None:
        entry = self.checks.setdefault(
            name, {"calls": 0, "ok": True, "max_abs_diff": 0.0, "notes": set()}
        )
        entry["calls"] += 1
        if not ok:
            entry["ok"] = False
        if diff is not None and (
            entry["max_abs_diff"] is None or diff > entry["max_abs_diff"]
        ):
            entry["max_abs_diff"] = diff
        if extra:
            entry["notes"].add(extra)

    @staticmethod
    def _max_abs_diff(got, want) -> float:
        got_arr = np.asarray(got, dtype=float)
        want_arr = np.asarray(want, dtype=float)
        if got_arr.shape != want_arr.shape:
            return math.inf
        both_nan = np.isnan(got_arr) & np.isnan(want_arr)
        delta = np.abs(got_arr - want_arr)
        delta[both_nan] = 0.0
        return float(np.nanmax(delta)) if delta.size else 0.0

    def _patch(self, holder, name: str, wrapper) -> None:
        self._originals[(holder, name)] = getattr(holder, name)
        setattr(holder, name, wrapper)

    # -- Ein-/Aushängen ---------------------------------------------------

    def __enter__(self) -> "ParityProbe":
        original = {
            "isotonic": models.isotonic_decreasing,
            "quantiles": models._fast_path_quantiles,
            "project_paths": models.project_paths,
            "profile_level": models._profile_level,
            "block_dates": models._training_block_dates,
            "day_bootstrap": selection._day_block_bootstrap,
            "json_safe": storage.json_safe,
            "holiday_flags": models.holiday_flags,
        }

        def isotonic(values):
            got = original["isotonic"](values)
            want = reference_isotonic(values)
            self._record(
                "isotonic_decreasing",
                np.array_equal(got, want),
                self._max_abs_diff(got, want),
            )
            return got

        def quantiles(paths, spec=models.QUANTILES):
            got = original["quantiles"](paths, spec)
            want = reference_quantiles(paths, spec)
            rounded_equal = np.array_equal(
                np.round(np.nan_to_num(got), 3), np.round(np.nan_to_num(want), 3)
            ) and np.array_equal(np.isnan(got), np.isnan(want))
            diff = self._max_abs_diff(got, want)
            finite = np.isfinite(paths)
            scale = float(np.abs(paths[finite]).max()) if finite.any() else 1.0
            budget = QUANTILE_ULP_BUDGET * float(np.finfo(float).eps) * max(1.0, scale)
            within = diff <= budget
            self._record(
                "fast_path_quantiles",
                bool(rounded_equal and within),
                diff,
                "" if within else f"mehr als {QUANTILE_ULP_BUDGET} ulp der Preisskala",
            )
            return got

        def project_paths(paths, index, cfg, segments=None, **kwargs):
            before = np.array(paths, dtype=float, copy=True)
            got = original["project_paths"](before, index, cfg, segments, **kwargs)
            if segments is None:
                segments = models._segment_bounds(index.tz_convert(cfg.timezone))
            want = reference_project_paths(
                np.array(paths, dtype=float, copy=True), index, cfg, list(segments)
            )
            self._record(
                "project_paths",
                np.array_equal(np.isnan(got), np.isnan(want))
                and self._max_abs_diff(got, want) == 0.0,
                self._max_abs_diff(got, want),
            )
            return got

        def profile_level(values, slot_index):
            got = original["profile_level"](values, slot_index)
            want = reference_profile_level(values, slot_index)
            self._record(
                "profile_level",
                np.array_equal(np.isnan(got), np.isnan(want))
                and self._max_abs_diff(got, want) == 0.0,
                self._max_abs_diff(got, want),
            )
            return got

        def block_dates(model, cfg):
            got = original["block_dates"](model, cfg)
            want = reference_training_block_dates(model, cfg)
            same = (got is None and want is None) or (
                got is not None
                and want is not None
                and got.shape == want.shape
                and bool(np.all(got == want))
            )
            self._record(
                "training_block_dates",
                same,
                None if same else math.inf,
                "" if same else "Datumsfolgen unterscheiden sich",
            )
            return got

        def day_bootstrap(delta, days, n_boot, rng, half_life_days=None):
            state_before = rng.bit_generator.state
            got = original["day_bootstrap"](delta, days, n_boot, rng, half_life_days)
            state_after = rng.bit_generator.state
            # Referenz aus demselben RNG-Stand ziehen und den Generator danach
            # genau dort lassen, wo der Produktionspfad ihn gelassen hat —
            # sonst würde die Sonde die Ziehfolge der Kette verschieben.
            rng.bit_generator.state = state_before
            want = reference_day_block_bootstrap(
                delta, days, n_boot, rng, half_life_days
            )
            rng.bit_generator.state = state_after
            ok = all(
                np.array_equal(np.asarray(g), np.asarray(w)) for g, w in zip(got, want)
            )
            self._record(
                "day_block_bootstrap",
                ok,
                None if ok else math.inf,
                "" if ok else "Ziehfolge oder Median weicht ab",
            )
            return got

        def json_safe(value):
            got = original["json_safe"](value)
            want = reference_json_safe(value)
            same = got == want
            self._record(
                "json_safe",
                bool(same),
                None if same else math.inf,
                "" if same else "JSON-Baum weicht ab",
            )
            return got

        def holiday_flags(index, subdiv, timezone="Europe/Berlin"):
            got = original["holiday_flags"](index, subdiv, timezone)
            cache_state = dict(holidays._FLAGS_CACHE)
            holidays._FLAGS_CACHE.clear()
            want = original["holiday_flags"](index, subdiv, timezone)
            holidays._FLAGS_CACHE.clear()
            holidays._FLAGS_CACHE.update(cache_state)
            same = np.array_equal(got[0], want[0]) and got[1] == want[1]
            self._record(
                "holiday_flags_cache",
                bool(same),
                None if same else math.inf,
                "" if same else "Cache liefert eine andere Maske als der Kaltstart",
            )
            return got

        self._patch(models, "isotonic_decreasing", isotonic)
        self._patch(models, "_fast_path_quantiles", quantiles)
        self._patch(models, "project_paths", project_paths)
        self._patch(models, "_profile_level", profile_level)
        self._patch(models, "_training_block_dates", block_dates)
        self._patch(models, "holiday_flags", holiday_flags)
        self._patch(selection, "_day_block_bootstrap", day_bootstrap)
        self._patch(storage, "json_safe", json_safe)
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        for (holder, name), value in self._originals.items():
            setattr(holder, name, value)
        self._originals.clear()

    # -- Auswertung -------------------------------------------------------

    def report(self) -> dict:
        out = {}
        for name in EXPECTED_CHECKS:
            entry = self.checks.get(name)
            if entry is None:
                out[name] = {
                    "calls": 0,
                    "max_abs_diff": None,
                    "ok": None,
                    "notes": ["nicht erreicht — kein Nachweis für diesen Baustein"],
                }
                continue
            out[name] = {
                "calls": entry["calls"],
                "max_abs_diff": entry["max_abs_diff"],
                "ok": bool(entry["ok"]),
                "notes": sorted(entry["notes"]),
            }
        for name, entry in sorted(self.checks.items()):
            out.setdefault(
                name,
                {
                    "calls": entry["calls"],
                    "max_abs_diff": entry["max_abs_diff"],
                    "ok": bool(entry["ok"]),
                    "notes": sorted(entry["notes"]),
                },
            )
        return out

    @property
    def uncovered(self) -> list[str]:
        return [name for name in EXPECTED_CHECKS if name not in self.checks]

    @property
    def ok(self) -> bool:
        """Parität über alles, was der Lauf tatsächlich erreicht hat."""
        return bool(self.checks) and all(entry["ok"] for entry in self.checks.values())


# --------------------------------------------------------------------------
# Datensätze und Settings
# --------------------------------------------------------------------------


def dataset_fixture():
    """Deterministischer Vier-Stationen-Ersatzbestand (Default ohne externe Daten)."""
    rng = np.random.default_rng(42)
    index = pd.date_range(
        "2026-07-20", periods=105 * 288, freq="5min", tz="Europe/Berlin"
    )
    hour = np.asarray(index.hour + index.minute / 60.0)
    day, _ = pd.factorize(index.normalize())
    n_days = int(day.max()) + 1
    slot = np.asarray((index.hour * 60 + index.minute) // 5)
    phase = 2 * np.pi * slot / 288
    baseline = 0.045 - 0.085 * (np.minimum(np.mod(hour - 12, 24), 8) / 24) ** 0.7
    shared = rng.normal(0, 0.005, n_days)
    cos = rng.normal(0, 0.003, n_days)
    sin = rng.normal(0, 0.003, n_days)
    parts = []
    for station in range(4):
        uid = f"0000002a-0000-4000-8000-{station:012d}"
        idio = rng.normal(0, 0.002, n_days)
        raw = (
            1.68
            + 0.015 * station
            + baseline
            + (shared + idio)[day]
            + cos[day] * np.cos(phase)
            + sin[day] * np.sin(phase)
        )
        price = models.noon_law_projection(raw, index.tz_convert("UTC"), Config())
        parts.append(
            pd.DataFrame(
                {
                    "timestamp": index.tz_convert("UTC"),
                    "city": "Frankfurt",
                    "station_id": uid,
                    "station_name": f"Station {station + 1}",
                    "fuel": "E10",
                    "price": np.round(price, 4),
                    "status": np.where(hour >= 6, "open", "closed"),
                    "source": "influxdb",
                }
            )
        )
    return pd.concat(parts, ignore_index=True)


def synthetic_settings_factory(workdir):
    workdir.mkdir(parents=True, exist_ok=True)
    ids = [f"0000002a-0000-4000-8000-{i:012d}" for i in range(4)]
    polling = workdir / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "batch": ids,
                        "stations": [
                            {
                                "uuid": uid,
                                "name": f"Station {i + 1}",
                                "lat": 50.11,
                                "lon": 8.68,
                            }
                            for i, uid in enumerate(ids)
                        ],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    env = workdir / "influx.env"
    env.write_text(
        "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\n"
        "TANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=dummy\n",
        encoding="utf-8",
    )
    settings = Settings(
        data=workdir / "data",
        archive=workdir / "archive",
        polling=polling,
        influx_env=env,
        netrc=workdir / "netrc",
        model_fuels=("e10",),
        # Seriell ist Voraussetzung für die Paritäts-Sonde: Hüllen leben im
        # Elternprozess und überleben keinen ProcessPoolExecutor.
        model_workers=1,
    )
    # A synthetic, demonstrably calibrated 160-settlement history opens the
    # real M7 gate, without bypassing its checks. It is not production evidence.
    context = {
        "fuel": "e10",
        "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default",
        "calibration_mode": "raw",
        "decision_contract": f"decision-v{STATISTICAL_CONTRACT_VERSION}-sliding-60m",
        "regime_ref": "2026-07-01T00:00",
    }
    snaps, settlements = [], []
    for day in range(20):
        stamp = (
            pd.Timestamp("2026-09-15", tz="UTC") + pd.Timedelta(days=day, hours=10)
        ).isoformat()
        for p, outcome in (
            (0.75, "win"),
            (0.75, "win"),
            (0.75, "win"),
            (0.75, "loss"),
            (0.25, "win"),
            (0.25, "loss"),
            (0.25, "loss"),
            (0.25, "loss"),
        ):
            sid = f"seed-{len(snaps)}"
            snaps.append(
                {
                    "id": sid,
                    "action": "wait",
                    "p_correct": p,
                    "p_source": "verteilung",
                    "emitted_at": stamp,
                    "gate_context": context,
                }
            )
            settlements.append({"snapshot_id": sid, "outcome": outcome})
    store = {
        "schema_version": 5,
        "episodes": [{"id": "seed", "snapshots": snaps}],
        "fills": [],
        "settlements": settlements,
        "audit": [],
    }
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store), encoding="utf-8")
    return settings


HISTORY_REQUIRED_COLUMNS = ("timestamp", "station_id", "price", "fuel")


def load_history(path: Path, *, fuel: str) -> pd.DataFrame:
    """Realen CSV-/Parquet-Export ins Replay-Observationsschema bringen.

    Akzeptiert werden der ``run_replay.py --holdout``-Export und der
    ``export_influx.py``-Bestand; fehlende Schmuckspalten (``city``,
    ``station_name``, ``status``, ``source``) werden ehrlich ergänzt, nicht
    erfunden. Die Datei wird **nur gelesen**.

    ``path`` darf ``Path`` oder ``str`` sein (die CLI liefert ``Path``,
    Aufrufer aus Skripten oft einen String) — ohne die Umwandlung bricht die
    Endungsprüfung mit ``AttributeError`` ab statt mit einer lesbaren Meldung.
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in (".parquet", ".pq"):
        try:
            frame = pd.read_parquet(path)
        except ImportError as exc:
            # Kein erfundener Rückfall: Ohne Engine kann die Datei nicht
            # gelesen werden, und ein stiller CSV-Versuch würde scheitern.
            raise ValueError(
                f"{path}: Parquet braucht pyarrow oder fastparquet "
                f"({exc}). Bitte installieren oder als CSV exportieren."
            ) from exc
    elif suffix in (".csv", ".txt", ".gz"):
        frame = pd.read_csv(path)
    else:
        raise ValueError(
            f"{path}: weder CSV noch Parquet (Endung {suffix!r}). "
            "Erwartet: .csv, .csv.gz oder .parquet."
        )
    missing = [c for c in HISTORY_REQUIRED_COLUMNS if c not in frame.columns]
    if missing:
        raise ValueError(
            f"{path}: Spalten fehlen für einen Replay-Lauf: {', '.join(missing)}."
        )
    frame = frame.copy()
    try:
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    except (ValueError, TypeError) as exc:
        raise ValueError(
            f"{path}: Spalte 'timestamp' ist kein lesbarer Zeitstempel ({exc})."
        ) from exc
    frame["fuel"] = frame["fuel"].astype(str)
    if "station_name" not in frame.columns:
        frame["station_name"] = frame["station_id"].astype(str)
    if "city" not in frame.columns:
        frame["city"] = "Export"
    if "source" not in frame.columns:
        # Transportpfad: Die Zeilen kommen aus einem Export, nicht live.
        frame["source"] = "history"
    frame = frame.loc[frame["fuel"].str.lower() == fuel.lower()]
    if frame.empty:
        raise ValueError(f"{path}: enthält keine Zeilen für Kraftstoff {fuel!r}.")
    frame = frame.sort_values("timestamp", kind="stable")
    return frame.reset_index(drop=True)


def history_settings_factory(dataset: pd.DataFrame, fuel: str):
    """Settings aus dem übergebenen Export ableiten (wie ``run_replay.py``)."""
    from dataclasses import replace

    from run_replay import workspace_settings

    def factory(workdir: Path):
        settings = workspace_settings(workdir, dataset, fuel=fuel)
        # Seriell — Voraussetzung für die Paritäts-Sonde (siehe oben).
        return replace(settings, model_workers=1)

    return factory


# --------------------------------------------------------------------------
# Lauf
# --------------------------------------------------------------------------


def describe(dataset: pd.DataFrame) -> dict:
    local = dataset["timestamp"].dt.tz_convert("Europe/Berlin")
    return {
        "rows": int(len(dataset)),
        "stations": int(dataset["station_id"].nunique()),
        "first_utc": dataset["timestamp"].min().isoformat(),
        "last_utc": dataset["timestamp"].max().isoformat(),
        "local_days": int(local.dt.normalize().nunique()),
        "fuels": sorted({str(v).upper() for v in dataset["fuel"].unique()}),
    }


def run_once(
    *,
    dataset: pd.DataFrame,
    settings_factory,
    cfg: Config,
    workdir: Path,
    origins: list,
    role: str,
    verify: bool,
) -> dict:
    """Ein Walk-forward-Lauf; ``verify=True`` rechnet die Referenz mit."""
    errors: list[str] = []
    start = time.perf_counter()
    if verify:
        with ParityProbe() as probe:
            result = run_replay(
                dataset=dataset,
                settings_factory=settings_factory,
                cfg=cfg,
                workdir=workdir,
                origins=origins,
                role=role,
            )
            parity = probe.report()
            parity_ok = probe.ok
            uncovered = probe.uncovered
    else:
        result = run_replay(
            dataset=dataset,
            settings_factory=settings_factory,
            cfg=cfg,
            workdir=workdir,
            origins=origins,
            role=role,
        )
        parity, parity_ok, uncovered = {}, None, []
    elapsed = time.perf_counter() - start
    errors = [fold["error"] for fold in result["folds"] if fold.get("error")]
    return {
        "seconds": round(elapsed, 3),
        "folds": len(result["folds"]),
        "fold_errors": errors,
        "actions": [fold.get("action") for fold in result["folds"]],
        "overall": result["overall"],
        "parity": parity,
        "parity_ok": parity_ok,
        "parity_uncovered": uncovered,
    }


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[1],
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--history-csv",
        type=Path,
        metavar="PFAD",
        help="realer CSV-/Parquet-Export (.csv, .csv.gz, .parquet); "
        "ohne Angabe läuft der deterministische Ersatzbestand",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=MIN_VERIFICATION_DAYS,
        help=f"bewertete Tage ({MIN_VERIFICATION_DAYS}–{MAX_VERIFICATION_DAYS})",
    )
    parser.add_argument("--first-day", help="erster Fold-Tag (YYYY-MM-DD)")
    parser.add_argument("--last-day", help="exklusiver letzter Fold-Tag")
    parser.add_argument("--fuel", default="e10")
    parser.add_argument(
        "--origin-hours",
        default="12.5",
        help="Ursprungsstunden je Tag, kommagetrennt (Default 12.5)",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=int(os.environ.get("TANKAPP_BENCHMARK_SAMPLES", "500")),
        help="Bootstrap-Ziehungen (Default 500)",
    )
    parser.add_argument(
        "--timing",
        action="store_true",
        help="Laufzeit ohne Referenz-Nachrechnung messen (keine Paritätsaussage)",
    )
    parser.add_argument(
        "--out", type=Path, help="Bericht zusätzlich als JSON speichern"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)

    if not MIN_VERIFICATION_DAYS <= args.days <= MAX_VERIFICATION_DAYS:
        print(
            f"FEHLER: --days muss zwischen {MIN_VERIFICATION_DAYS} und "
            f"{MAX_VERIFICATION_DAYS} liegen (angegeben: {args.days}).",
            file=sys.stderr,
        )
        return 2

    cfg = Config(
        city_subdivs={"Frankfurt": "HE"},
        bootstrap_samples=args.samples,
        train_days=42,
        min_train_days=28,
    )

    if args.history_csv is not None:
        if not args.history_csv.is_file():
            print(f"FEHLER: {args.history_csv} existiert nicht.", file=sys.stderr)
            return 2
        try:
            dataset = load_history(args.history_csv, fuel=args.fuel)
        except ValueError as exc:
            print(f"FEHLER: {exc}", file=sys.stderr)
            return 2
        local_days = sorted(
            dataset["timestamp"].dt.tz_convert(cfg.timezone).dt.normalize().unique()
        )
        if args.first_day and args.last_day:
            first_day, last_day = args.first_day, args.last_day
        else:
            # Default: das letzte zusammenhängende Bewertungsfenster im Export.
            # ``fold_origins`` behandelt ``last_day`` exklusiv.
            stop = pd.Timestamp(local_days[-1])
            if len(local_days) < args.days:
                print(
                    f"FEHLER: Der Export deckt {len(local_days)} lokale Tage ab, "
                    f"gefragt sind {args.days}.",
                    file=sys.stderr,
                )
                return 2
            start = pd.Timestamp(local_days[-args.days])
            first_day = start.date().isoformat()
            last_day = (stop + pd.Timedelta(days=1)).date().isoformat()
        settings_factory = history_settings_factory(dataset, args.fuel)
        source = str(args.history_csv)
        role = "real-history-verification"
    else:
        dataset = dataset_fixture()
        settings_factory = synthetic_settings_factory
        end = (pd.Timestamp("2026-10-05") + pd.Timedelta(days=args.days)).date()
        first_day, last_day = "2026-10-05", end.isoformat()
        source = "synthetic-fixture"
        role = "synthetic-development"

    try:
        origin_hours = tuple(float(h) for h in str(args.origin_hours).split(","))
        origins = fold_origins(first_day, last_day, cfg, origin_hours=origin_hours)
    except ValueError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 2
    if not origins:
        print("FEHLER: Fenster enthält keine Fold-Ursprünge.", file=sys.stderr)
        return 2

    verify = not args.timing
    print(
        f"RUN source={source} days={args.days} folds={len(origins)} "
        f"verify={verify} samples={cfg.bootstrap_samples}",
        flush=True,
    )
    with tempfile.TemporaryDirectory(prefix="tankapp-replay-verification-") as temp:
        run = run_once(
            dataset=dataset,
            settings_factory=settings_factory,
            cfg=cfg,
            workdir=Path(temp) / "run",
            origins=origins,
            role=role,
            verify=verify,
        )

    report = {
        "description": (
            "Produktions-Replay gegen Referenzlogik (Methode 2+3 verdrahtet, "
            "Methode 1 ausgebaut). Parität heißt: jeder optimierte Baustein "
            "liefert dieselbe Zahl wie seine naive Definition."
        ),
        "source": source,
        "data": describe(dataset),
        "window": {"first_day": first_day, "last_day_exclusive": last_day},
        "config": cfg.to_dict(),
        "result": run,
    }
    print("REPORT " + json.dumps(report, ensure_ascii=False), flush=True)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    if run["fold_errors"]:
        print(
            f"FEHLER: {len(run['fold_errors'])} Fold(s) gescheitert, "
            f"z. B. {run['fold_errors'][0]}",
            file=sys.stderr,
        )
        return 1
    if verify and not run["parity_ok"]:
        failing = [name for name, entry in run["parity"].items() if not entry["ok"]]
        print(f"FEHLER: Parität verletzt in {', '.join(failing)}.", file=sys.stderr)
        return 1
    if verify:
        covered = [e for e in run["parity"].values() if e["ok"] is not None]
        print(
            "PARITÄT OK — alle erreichten optimierten Bausteine stimmen mit der "
            f"Referenzlogik überein ({sum(e['calls'] for e in covered)} "
            f"geprüfte Aufrufe, {len(covered)}/{len(run['parity'])} Bausteine)."
        )
        if run["parity_uncovered"]:
            print(
                "HINWEIS: nicht erreicht und damit nicht nachgewiesen: "
                + ", ".join(run["parity_uncovered"])
                + ". Ein Export mit ≥4 Stationen erreicht auch den "
                "Tages-Block-Bootstrap der Stationsauswahl (Leave-one-out-Basis).",
                file=sys.stderr,
            )
    else:
        print(f"LAUFZEIT {run['seconds']} s (ohne Paritätsprüfung).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
