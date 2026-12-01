#!/usr/bin/env python3
"""
TankApp – Phase 0: 4-Stufen-Fehlerdiagnose der Preisniveau-Prognose.

Frage: **Wo** in der Prognosekette entsteht der Niveaufehler — im reinen
Tagesprofil, in der AR(2)/Drift/Niveau-Lücken-Korrektur, in der Addition der
Bootstrap-Residuen oder erst in Projektion und Kalibrierung? Das Werkzeug fährt
einen Walk-forward über reale Export-Daten (``influx_<fuel>.csv.gz`` aus
``export_influx.py``, Observations-Schema) und bewertet je Ursprung vier
Stufen desselben Modell-Laufs gegen die später beobachteten Preise:

- **Stufe 1** ``profile``   — reines 42-Tage-Profil g(s) (nur Slot-Median,
  ohne AR(2)/Drift/Niveau-Lücke, unprojiziert).
- **Stufe 2** ``point``     — Punktpfad nach AR(2), Drift und ``level_gap()``
  (vor Bootstrap-Addition und 12-Uhr-Projektion).
- **Stufe 3** ``q50_raw``   — roher Bootstrap-Median (nach Residuen-Addition,
  vor isotonischer Projektion der Pfade und vor der PIT-Kalibrierung).
- **Stufe 4** ``q50_final`` — der veröffentlichte Median (nach Projektion,
  aktiver Kalibrierung und Quantil-Ordnung) — bitgleich zur Spalte ``q50``.

Alle vier Stufen kommen aus **derselben** Rechnung der Engine
(``engine.models.predict(..., diagnostics=…)`` → ``level_stages``), nicht aus
einer Nachbildung. Bewertet werden die Horizonte +1 h, +3 h, +6 h, +12 h und
das Abendfenster 18–20 Uhr (Ortszeit, Tag des Ursprungs) mit vorzeichen-
behaftetem Bias ``mean(pred − actual)`` und MAE, beides in ct/L. Zusätzlich
getrennt: Tage **mit Niveauwechsel** (|Tagesmittel heute − Tagesmittel der
7 Vortage| ≥ 3 ct/L) gegen stabile Tage sowie das **aktuelle Mittagssegment**
(``steps == 0``) gegen das Folgesegment (``steps > 0``, nach der nächsten
12-Uhr-Grenze — dort wirken Drift und Niveau-Lücke).

Gemeinsame Stützmenge: Ein Punkt zählt nur, wenn der beobachtete Preis und
alle vier Stufen endlich sind — sonst vergliche man Stufen auf verschiedenen
Punktmengen. Wahrheit ist wie im Backtest nur ein **beobachteter** offener
Preis (``observed``), nie der Forward-Fill der Engine; geschlossene
Stationen (Nacht) und Poll-Lücken fallen damit heraus.

Kalibrierung (Stufe 4): Standardmäßig läuft der Walk-forward **ohne**
PIT-Kurve (``calibration: none``) — Stufe 4 misst dann nur Projektion und
Ordnung. ``--calibration-days N`` (N > 0, produktiv 21) baut je Ursprungstag
den Kandidaten wie der NAS-Lauf (Backtest bis zur lokalen Mitternacht,
``assess_candidate`` → ``calibration_envelope``) und hängt ihn an den Fit —
teuer (N Fits je Tag), deshalb opt-in. Der JSON-Bericht weist den Status
je Tag aus (``active`` / ``insufficient_pit`` / …).

Aufruf (Beispiel NAS, Export zuerst — siehe docs/referenz/ANALYSE.md):

    .venv/bin/python data-tools/diagnose_level_gap.py \\
        --history-csv data/engine/influx_e10.csv.gz --fuel e10 \\
        --station <uuid> --days 14 --origin-times 08:30,12:30,15:30 \\
        --json results/diagnose_level_gap_e10.json

Nur numpy/pandas + Engine-Importe; die Datei wird ausschließlich gelesen.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.backtest import truncate_series  # noqa: E402
from engine.config import Config  # noqa: E402
from engine.data import PriceSeries, load_observations, prepare_series  # noqa: E402
from engine.models import fit, predict, with_calibration  # noqa: E402

HORIZONS_HOURS = (1, 3, 6, 12)
EVENING_WINDOW_HOURS = (18, 20)  # lokal, [18:00, 20:00)
DEFAULT_ORIGIN_TIMES = ("08:30", "12:30", "15:30")
DEFAULT_DAYS = 14
DEFAULT_LEVEL_CHANGE_CT = 3.0
LEVEL_REFERENCE_DAYS = 7
LEVEL_REFERENCE_MIN_DAYS = 3
PRODUCTIVE_CALIBRATION_DAYS = 21

# (Schlüssel im Bericht, Schlüssel in ``level_stages``, Kurzbeschreibung)
STAGES: tuple[tuple[str, str, str], ...] = (
    ("stage1_profile", "profile", "reines Slot-Median-Profil g(s)"),
    ("stage2_point", "point_raw", "Punkt nach AR(2), Drift & level_gap (unprojiziert)"),
    (
        "stage3_q50_raw",
        "q50_raw",
        "roher Bootstrap-Median (vor Projektion/Kalibrierung)",
    ),
    ("stage4_q50_final", "q50_final", "veröffentlichter Median q50"),
)
STAGE_LABELS = {
    "stage1_profile": "1 Profil",
    "stage2_point": "2 Punkt",
    "stage3_q50_raw": "3 q50_raw",
    "stage4_q50_final": "4 q50_final",
}
TARGETS = tuple(f"h{h}" for h in HORIZONS_HOURS) + ("evening_18_20",)
TARGET_LABELS = {
    **{f"h{h}": f"+{h}h" for h in HORIZONS_HOURS},
    "evening_18_20": "18–20 Uhr",
}
SLICES: tuple[tuple[str, str], ...] = (
    ("all", "alle Ursprünge"),
    ("level_change_days", "Tage mit Niveauwechsel"),
    ("stable_days", "stabile Tage"),
    ("segment_current", "aktuelles Mittagssegment (steps == 0)"),
    ("segment_next", "Folgesegment (steps > 0)"),
)


# --------------------------------------------------------------------------
# Eingabe
# --------------------------------------------------------------------------


def parse_origin_times(text: str) -> list[tuple[int, int]]:
    """``"08:30,12:30"`` → ``[(8, 30), (12, 30)]`` — auf dem 5-Minuten-Raster."""
    out: list[tuple[int, int]] = []
    for raw in str(text).split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            hour_text, minute_text = item.split(":")
            hour, minute = int(hour_text), int(minute_text)
        except ValueError as exc:
            raise ValueError(f"Ursprungszeit {item!r} ist nicht HH:MM.") from exc
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"Ursprungszeit {item!r} liegt nicht im Tag.")
        if minute % 5:
            raise ValueError(
                f"Ursprungszeit {item!r} liegt nicht auf dem 5-Minuten-Raster."
            )
        if (hour, minute) not in out:
            out.append((hour, minute))
    if not out:
        raise ValueError("Mindestens eine Ursprungszeit (HH:MM) angeben.")
    return out


def load_series(
    path: Path,
    cfg: Config,
    *,
    fuel: str,
    station_ids: set[str] | None,
) -> tuple[list[PriceSeries], dict[str, Any]]:
    """Export einlesen und je Station auf das Engine-Raster bringen."""
    observations, quality = load_observations(
        [path], cfg, fuel=fuel.upper(), station_ids=station_ids
    )
    series = prepare_series(observations, cfg)
    if station_ids:
        found = {item.station_id for item in series}
        missing = sorted(station_ids - found)
        if missing:
            raise ValueError(f"Stationen ohne Zeilen im Export: {', '.join(missing)}")
    return series, quality


# --------------------------------------------------------------------------
# Tagesmittel und Niveauwechsel
# --------------------------------------------------------------------------


def daily_means(frame: pd.DataFrame, timezone: str) -> pd.Series:
    """Tagesmittel der beobachteten Preise je lokalem Kalendertag."""
    price = frame["price"].dropna()
    if price.empty:
        return pd.Series(dtype=float)
    days = price.index.tz_convert(timezone).normalize()
    return pd.Series(price.to_numpy(dtype=float), index=days).groupby(level=0).mean()


def level_change_flags(
    daily: pd.Series,
    *,
    threshold_ct: float = DEFAULT_LEVEL_CHANGE_CT,
    reference_days: int = LEVEL_REFERENCE_DAYS,
    min_reference_days: int = LEVEL_REFERENCE_MIN_DAYS,
) -> dict[pd.Timestamp, dict[str, Any]]:
    """Je Tag: Niveauwechsel ja/nein/unbekannt plus die Messgrößen.

    Referenz ist das Mittel der Tagesmittel der ``reference_days`` Kalendertage
    **vor** dem Tag (nur vorhandene Tage; unter ``min_reference_days`` bleibt
    der Tag ``None`` = nicht einstufbar). Schwelle in ct/L.
    """
    out: dict[pd.Timestamp, dict[str, Any]] = {}
    if daily.empty:
        return out
    for day, mean_today in daily.items():
        start = day - pd.Timedelta(days=reference_days)
        reference = daily.loc[(daily.index >= start) & (daily.index < day)]
        if len(reference) < min_reference_days or not np.isfinite(mean_today):
            out[day] = {
                "level_change": None,
                "delta_ct": None,
                "reference_days": int(len(reference)),
            }
            continue
        delta_ct = float((mean_today - reference.mean()) * 100.0)
        out[day] = {
            "level_change": bool(abs(delta_ct) >= threshold_ct),
            "delta_ct": round(delta_ct, 3),
            "reference_days": int(len(reference)),
        }
    return out


# --------------------------------------------------------------------------
# Kalibrierung (opt-in) — derselbe Kandidatenbau wie der NAS-Lauf
# --------------------------------------------------------------------------


def calibration_for_day(
    item: PriceSeries,
    day_local: pd.Timestamp,
    cfg: Config,
    *,
    days: int,
    kind: str,
    shared_draws: bool,
    day_pair: bool,
) -> dict[str, Any]:
    """PIT-Kandidat aus Daten **vor** ``day_local`` (lokale Mitternacht).

    Nutzt ``app.model_jobs._backtest`` (Backtest + ``assess_candidate``) und
    ``engine.calibration.calibration_envelope`` — exakt die Kette, mit der der
    Modell-Job eine Kurve an den nächsten Fit hängt. Rückgabe ist der Umschlag
    (``status`` ``active`` oder der Ablehnungsgrund).
    """
    from engine.calibration import calibration_envelope

    from app.model_jobs import _backtest

    cut = truncate_series(item, day_local.tz_convert("UTC"))
    try:
        payload = _backtest(
            cut,
            cfg,
            days,
            None,
            model_kind=kind,
            shared_draws=shared_draws,
            day_pair=day_pair,
        )
    except ValueError as exc:
        return {"status": "backtest_failed", "detail": str(exc), "n_pit": None}
    candidate = payload.get("calibration_candidate") or {}
    spec = candidate.get("24h") if isinstance(candidate, dict) else None
    envelope = calibration_envelope(
        candidate,
        enabled=True,
        model_kind=kind,
        shared_draws=shared_draws,
        day_pair=day_pair,
    )
    envelope["n_pit"] = spec.get("n_pit") if isinstance(spec, dict) else None
    return envelope


# --------------------------------------------------------------------------
# Ein Ursprung
# --------------------------------------------------------------------------


def _target_positions(
    index: pd.DatetimeIndex, origin: pd.Timestamp, timezone: str
) -> dict[str, np.ndarray]:
    """Positionen im Prognoseraster je Ziel (Horizontpunkte und Abendfenster)."""
    positions: dict[str, np.ndarray] = {}
    for hours in HORIZONS_HOURS:
        stamp = origin + pd.Timedelta(hours=hours)
        where = np.flatnonzero(index == stamp)
        positions[f"h{hours}"] = where
    local = index.tz_convert(timezone)
    origin_day = origin.tz_convert(timezone).normalize()
    same_day = local.normalize() == origin_day
    hour = np.asarray(local.hour)
    lo, hi = EVENING_WINDOW_HOURS
    positions["evening_18_20"] = np.flatnonzero(same_day & (hour >= lo) & (hour < hi))
    return positions


def evaluate_origin(
    item: PriceSeries,
    origin: pd.Timestamp,
    cfg: Config,
    *,
    kind: str,
    shared_draws: bool,
    day_pair: bool,
    calibration: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fit + Prognose an einem Ursprung; je Zielpunkt eine Zeile mit vier Stufen.

    Die Reihe wird strikt vor ``origin`` abgeschnitten (point-in-time), die
    Wahrheit kommt aus der vollen Reihe — nur beobachtete offene Preise
    (``observed``), kein Forward-Fill.
    """
    cut = truncate_series(item, origin)
    model = fit(cut, origin, cfg)
    calibration_applied = False
    if calibration is not None and calibration.get("status") == "active":
        model = with_calibration(model, calibration)
        calibration_applied = bool(model.get("calibrated"))
    diagnostics: dict[str, Any] = {}
    frame = predict(
        model,
        hours=24,
        kind=kind,
        shared_draws=shared_draws,
        day_pair=day_pair,
        diagnostics=diagnostics,
    )
    stages = diagnostics["level_stages"]
    index = frame.index
    # Wahrheit wie im Backtest (engine/backtest.py): nur **beobachtete**
    # offene Preise (``observed``) — der Forward-Fill der Engine ist kein
    # Messwert und wird nie als Ist gewertet.
    truth_frame = item.frame.reindex(index)
    observed = truth_frame["observed"].fillna(False).to_numpy(dtype=bool)
    truth = np.where(observed, truth_frame["price"].to_numpy(dtype=float), np.nan)
    steps = np.asarray(stages["steps"], dtype=float)
    positions = _target_positions(index, origin, cfg.timezone)
    rows: list[dict[str, Any]] = []
    for target, where in positions.items():
        for pos in where:
            pos = int(pos)
            row = {
                "station_id": item.station_id,
                "origin": origin.isoformat(),
                "target": target,
                "timestamp": index[pos].isoformat(),
                "steps": int(steps[pos]),
                "actual": float(truth[pos]),
                "point_projected": float(stages["point"][pos]),
                "calibration_applied": calibration_applied,
            }
            for report_key, stage_key, _ in STAGES:
                row[report_key] = float(stages[stage_key][pos])
            rows.append(row)
    meta = {
        "calibration_applied": calibration_applied,
        "drift_eur_per_day": float(stages["drift_eur_per_day"]),
        "level_gap_eur": float(stages["level_gap_eur"]),
        "ar_state_reset": bool(
            (model.get("ar_detail") or {}).get(kind, {}).get("state_reset", False)
        ),
        "training_days": int(model.get("training_days") or 0),
    }
    return rows, meta


# --------------------------------------------------------------------------
# Walk-forward
# --------------------------------------------------------------------------


def origin_grid(
    item: PriceSeries,
    cfg: Config,
    *,
    days: int,
    origin_times: list[tuple[int, int]],
    until: pd.Timestamp | None,
) -> list[pd.Timestamp]:
    """Ursprünge (UTC) der letzten ``days`` vollständigen lokalen Tage vor ``until``.

    ``end_day`` ist exklusiv: ohne ``until`` die lokale Mitternacht **nach**
    dem letzten Rasterpunkt, sonst das übergebene Datum. Der letzte
    Ursprungstag ist der Tag davor; Zielpunkte, die über das Datenende
    hinausreichen (z. B. +12 h ab 15:30), haben kein Ist und fallen über
    die gemeinsame Stützmenge heraus — sie werden nicht geraten.
    """
    tz = cfg.timezone
    last_grid = item.frame.index.max()
    if until is None:
        end_day = (
            (last_grid + pd.Timedelta(minutes=cfg.step_minutes))
            .tz_convert(tz)
            .normalize()
        )
    else:
        end_day = until.tz_convert(tz).normalize()
    last_origin_day = end_day - pd.Timedelta(days=1)
    first_origin_day = last_origin_day - pd.Timedelta(days=days - 1)
    origins: list[pd.Timestamp] = []
    for offset in range(days):
        day = first_origin_day + pd.Timedelta(days=offset)
        for hour, minute in origin_times:
            naive = day.tz_localize(None) + pd.Timedelta(hours=hour, minutes=minute)
            try:
                stamp = naive.tz_localize(tz, ambiguous="raise", nonexistent="raise")
            except Exception:
                continue  # Zeitumstellung: nicht existente/mehrdeutige Wanduhrzeit
            origins.append(stamp.tz_convert("UTC"))
    return origins


def run_diagnosis(
    series: list[PriceSeries],
    cfg: Config,
    *,
    days: int = DEFAULT_DAYS,
    origin_times: list[tuple[int, int]] | None = None,
    until: pd.Timestamp | None = None,
    kind: str = "profile_ar2",
    shared_draws: bool = True,
    day_pair: bool = True,
    calibration_days: int = 0,
    level_change_ct: float = DEFAULT_LEVEL_CHANGE_CT,
    log=None,
) -> dict[str, Any]:
    """Walk-forward über alle Stationen; liefert Zeilen, Ursprungsprotokoll und Tagesflags."""
    origin_times = origin_times or [
        tuple(int(part) for part in text.split(":")) for text in DEFAULT_ORIGIN_TIMES
    ]
    rows: list[dict[str, Any]] = []
    origins_log: list[dict[str, Any]] = []
    day_flags: dict[str, dict[str, Any]] = {}
    calibration_log: dict[str, dict[str, Any]] = {}
    for item in series:
        flags = level_change_flags(
            daily_means(item.frame, cfg.timezone), threshold_ct=level_change_ct
        )
        for day, info in flags.items():
            day_flags[f"{item.station_id}|{day.date().isoformat()}"] = info
        origins = origin_grid(
            item, cfg, days=days, origin_times=origin_times, until=until
        )
        calibration_by_day: dict[str, dict[str, Any]] = {}
        for origin in origins:
            local_day = origin.tz_convert(cfg.timezone).normalize()
            day_key = local_day.date().isoformat()
            calibration = None
            if calibration_days > 0:
                if day_key not in calibration_by_day:
                    calibration_by_day[day_key] = calibration_for_day(
                        item,
                        local_day,
                        cfg,
                        days=calibration_days,
                        kind=kind,
                        shared_draws=shared_draws,
                        day_pair=day_pair,
                    )
                    calibration_log[f"{item.station_id}|{day_key}"] = {
                        "status": calibration_by_day[day_key].get("status"),
                        "n_pit": calibration_by_day[day_key].get("n_pit"),
                    }
                calibration = calibration_by_day[day_key]
            started = time.perf_counter()
            entry: dict[str, Any] = {
                "station_id": item.station_id,
                "origin": origin.isoformat(),
                "local_day": day_key,
                "level_change": (flags.get(local_day) or {}).get("level_change"),
                "level_delta_ct": (flags.get(local_day) or {}).get("delta_ct"),
            }
            try:
                origin_rows, meta = evaluate_origin(
                    item,
                    origin,
                    cfg,
                    kind=kind,
                    shared_draws=shared_draws,
                    day_pair=day_pair,
                    calibration=calibration,
                )
            except ValueError as exc:
                entry.update(ok=False, detail=str(exc))
                origins_log.append(entry)
                if log:
                    log(f"  {origin.isoformat()} übersprungen: {exc}")
                continue
            for row in origin_rows:
                row["level_change"] = entry["level_change"]
                row["local_day"] = day_key
            rows.extend(origin_rows)
            entry.update(ok=True, points=len(origin_rows), **meta)
            entry["seconds"] = round(time.perf_counter() - started, 3)
            origins_log.append(entry)
            if log:
                log(
                    f"  {item.station_id[:8]} {origin.tz_convert(cfg.timezone):%d.%m. %H:%M}"
                    f"  Punkte={len(origin_rows):3d}"
                    f"  gap={meta['level_gap_eur'] * 100:+.2f} ct"
                    f"  drift={meta['drift_eur_per_day'] * 100:+.2f} ct/d"
                    f"  kal={'ja' if meta['calibration_applied'] else 'nein'}"
                    f"  {entry['seconds']:.1f}s"
                )
    return {
        "rows": rows,
        "origins": origins_log,
        "day_flags": day_flags,
        "calibration": calibration_log,
    }


# --------------------------------------------------------------------------
# Auswertung
# --------------------------------------------------------------------------


def _row_supported(row: dict[str, Any]) -> bool:
    values = [row.get("actual")] + [row.get(key) for key, _, _ in STAGES]
    return all(isinstance(v, (int, float)) and np.isfinite(v) for v in values)


def _slice_rows(rows: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    if name == "all":
        return rows
    if name == "level_change_days":
        return [r for r in rows if r.get("level_change") is True]
    if name == "stable_days":
        return [r for r in rows if r.get("level_change") is False]
    if name == "segment_current":
        return [r for r in rows if int(r.get("steps", 0)) == 0]
    if name == "segment_next":
        return [r for r in rows if int(r.get("steps", 0)) > 0]
    raise ValueError(f"Unbekannter Schnitt {name!r}.")


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Bias/MAE in ct/L je Schnitt × Ziel × Stufe auf gemeinsamer Stützmenge."""
    supported = [row for row in rows if _row_supported(row)]
    report: dict[str, Any] = {
        "support": "gemeinsam: Punkt zählt nur mit endlichem Ist und allen vier Stufen",
        "rows_total": len(rows),
        "rows_supported": len(supported),
        "slices": {},
    }
    for slice_name, label in SLICES:
        subset = _slice_rows(supported, slice_name)
        by_target: dict[str, Any] = {}
        for target in TARGETS:
            target_rows = [r for r in subset if r["target"] == target]
            n = len(target_rows)
            origins = {(r["station_id"], r["origin"]) for r in target_rows}
            cell: dict[str, Any] = {"n": n, "n_origins": len(origins), "stages": {}}
            if n:
                actual = np.array([r["actual"] for r in target_rows], dtype=float)
                for report_key, _, _ in STAGES:
                    pred = np.array([r[report_key] for r in target_rows], dtype=float)
                    error_ct = (pred - actual) * 100.0
                    cell["stages"][report_key] = {
                        "bias_ct": round(float(error_ct.mean()), 3),
                        "mae_ct": round(float(np.abs(error_ct).mean()), 3),
                    }
            else:
                for report_key, _, _ in STAGES:
                    cell["stages"][report_key] = {"bias_ct": None, "mae_ct": None}
            by_target[target] = cell
        report["slices"][slice_name] = {
            "label": label,
            "n_rows": len(subset),
            "n_origins": len({(r["station_id"], r["origin"]) for r in subset}),
            "targets": by_target,
        }
    return report


def _fmt(value: float | None, signed: bool) -> str:
    if value is None or not np.isfinite(value):
        return "—"
    return f"{value:+.2f}" if signed else f"{value:.2f}"


def console_table(summary: dict[str, Any]) -> str:
    """Kompakte Konsolentabelle: je Schnitt eine Tabelle Ziel × Stufe (Bias | MAE)."""
    lines: list[str] = []
    header = (
        f"{'Ziel':<10}"
        + "".join(f"{STAGE_LABELS[key]:>16}" for key, _, _ in STAGES)
        + f"{'n':>7}{'Urspr.':>8}"
    )
    sub = f"{'':<10}" + "".join(f"{'Bias':>8}{'MAE':>8}" for _ in STAGES)
    for slice_name, _ in SLICES:
        block = summary["slices"].get(slice_name) or {}
        lines.append(
            f"=== {block.get('label', slice_name)} — {block.get('n_origins', 0)} Ursprünge,"
            f" {block.get('n_rows', 0)} Punkte (ct/L) ==="
        )
        lines.append(header)
        lines.append(sub)
        for target in TARGETS:
            cell = (block.get("targets") or {}).get(target) or {}
            parts = [f"{TARGET_LABELS[target]:<10}"]
            for key, _, _ in STAGES:
                stage = (cell.get("stages") or {}).get(key) or {}
                parts.append(
                    f"{_fmt(stage.get('bias_ct'), True):>8}"
                    f"{_fmt(stage.get('mae_ct'), False):>8}"
                )
            parts.append(f"{cell.get('n', 0):>7}{cell.get('n_origins', 0):>8}")
            lines.append("".join(parts))
        lines.append("")
    return "\n".join(lines)


def build_report(
    result: dict[str, Any],
    *,
    source: dict[str, Any],
    settings: dict[str, Any],
) -> dict[str, Any]:
    """Maschinenlesbares Protokoll (JSON) mit Zusammenfassung und Ursprungsliste."""
    summary = summarize(result["rows"])
    origins = result["origins"]
    ok = [entry for entry in origins if entry.get("ok")]
    failed = [entry for entry in origins if not entry.get("ok")]
    calibration_status: dict[str, int] = {}
    for entry in result.get("calibration", {}).values():
        status = str(entry.get("status") or "unknown")
        calibration_status[status] = calibration_status.get(status, 0) + 1
    level_days = [
        key for key, info in result["day_flags"].items() if info.get("level_change")
    ]
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "tool": "data-tools/diagnose_level_gap.py",
        "source": source,
        "settings": settings,
        "stages": {key: text for key, _, text in STAGES},
        "targets": {
            **{
                f"h{h}": f"Ursprung + {h} h (exakter Rasterpunkt)"
                for h in HORIZONS_HOURS
            },
            "evening_18_20": "Abendfenster 18:00–20:00 Ortszeit am Tag des Ursprungs",
        },
        "origins": {
            "n_total": len(origins),
            "n_evaluated": len(ok),
            "n_failed": len(failed),
            "failures": failed,
            "evaluated": ok,
        },
        "level_change": {
            "threshold_ct": settings.get("level_change_ct"),
            "reference_days": LEVEL_REFERENCE_DAYS,
            "n_days_flagged": len(level_days),
            "days_flagged": sorted(level_days),
            "n_days_unknown": sum(
                1
                for info in result["day_flags"].values()
                if info.get("level_change") is None
            ),
        },
        "calibration": {
            "mode": "backtest" if settings.get("calibration_days") else "none",
            "status_counts": calibration_status,
        },
        "summary": summary,
    }


def write_rows_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows)
    frame.to_csv(path, index=False)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return f if np.isfinite(f) else None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--history-csv",
        type=Path,
        required=True,
        help="Export im Observations-Schema (.csv/.csv.gz), z. B. data/engine/influx_e10.csv.gz",
    )
    parser.add_argument("--fuel", default="e10", choices=["e5", "e10", "diesel"])
    parser.add_argument(
        "--station",
        action="append",
        default=None,
        help="Stations-UUID (mehrfach möglich); Default: alle Stationen der Datei",
    )
    parser.add_argument(
        "--days", type=int, default=DEFAULT_DAYS, help="Walk-forward-Tage (1–60)"
    )
    parser.add_argument(
        "--origin-times",
        default=",".join(DEFAULT_ORIGIN_TIMES),
        help="Ursprungszeiten je Tag, Ortszeit HH:MM, kommagetrennt",
    )
    parser.add_argument(
        "--until",
        default=None,
        help="Exklusives Ende (lokales Datum YYYY-MM-DD); Default: letzter vollständiger Tag",
    )
    parser.add_argument("--train-days", type=int, default=42)
    parser.add_argument("--min-train-days", type=int, default=None)
    parser.add_argument("--min-slot-days", type=int, default=None)
    parser.add_argument("--bootstrap-samples", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--kind",
        default="profile_ar2",
        choices=["profile_ar2", "harmonic_ar2", "ensemble"],
        help="Punktmodell (produktiv: profile_ar2)",
    )
    parser.add_argument(
        "--independent-draws",
        action="store_true",
        help="Unabhängige Ziehung statt gemeinsamer (produktiv: gemeinsam)",
    )
    parser.add_argument(
        "--no-day-pair", action="store_true", help="Day-Pair aus (produktiv: an)"
    )
    parser.add_argument(
        "--calibration-days",
        type=int,
        default=0,
        help=(
            "PIT-Kandidat je Ursprungstag aus einem Backtest dieser Länge "
            f"(produktiv {PRODUCTIVE_CALIBRATION_DAYS}); 0 = ohne Kalibrierung"
        ),
    )
    parser.add_argument(
        "--level-change-ct",
        type=float,
        default=DEFAULT_LEVEL_CHANGE_CT,
        help="Schwelle |Tagesmittel heute − 7-Tage-Mittel| in ct/L",
    )
    parser.add_argument(
        "--subdiv",
        default=None,
        help="Bundesland-Kürzel für den Feiertags-Dummy (z. B. HE); Default: ohne",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="Protokoll-Datei; Default: results/diagnose_level_gap_<fuel>.json",
    )
    parser.add_argument(
        "--rows-csv",
        type=Path,
        default=None,
        help="Optional: alle Zeilen (Ursprung × Ziel × Punkt × Stufen) als CSV",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Kein Fortschritt je Ursprung"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.history_csv.is_file():
        print(f"FEHLER: {args.history_csv} existiert nicht.", file=sys.stderr)
        return 2
    if not 1 <= args.days <= 60:
        print("FEHLER: --days muss zwischen 1 und 60 liegen.", file=sys.stderr)
        return 2
    try:
        origin_times = parse_origin_times(args.origin_times)
    except ValueError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 2
    min_train = (
        args.min_train_days
        if args.min_train_days is not None
        else min(28, args.train_days)
    )
    min_slot = (
        args.min_slot_days if args.min_slot_days is not None else min(7, min_train)
    )
    cfg_kwargs: dict[str, Any] = dict(
        train_days=args.train_days,
        min_train_days=min_train,
        min_slot_days=min_slot,
        bootstrap_samples=args.bootstrap_samples,
        seed=args.seed,
    )
    try:
        cfg = Config(**cfg_kwargs)
    except ValueError as exc:
        print(f"FEHLER: Konfiguration ungültig: {exc}", file=sys.stderr)
        return 2
    station_ids = {s.strip() for s in (args.station or []) if s.strip()} or None
    try:
        series, quality = load_series(
            args.history_csv, cfg, fuel=args.fuel, station_ids=station_ids
        )
    except ValueError as exc:
        print(f"FEHLER: {exc}", file=sys.stderr)
        return 2
    if args.subdiv:
        cities = {item.city for item in series}
        try:
            cfg = Config(
                **cfg_kwargs, city_subdivs={city: args.subdiv for city in cities}
            )
        except ValueError as exc:
            print(f"FEHLER: --subdiv {args.subdiv!r}: {exc}", file=sys.stderr)
            return 2
    until = None
    if args.until:
        try:
            until = pd.Timestamp(args.until).tz_localize(cfg.timezone)
        except (ValueError, TypeError) as exc:
            print(
                f"FEHLER: --until {args.until!r} ist kein Datum: {exc}", file=sys.stderr
            )
            return 2
    log = None if args.quiet else (lambda text: print(text, flush=True))
    print(
        f"Diagnose: {len(series)} Station(en), {args.fuel.upper()}, {args.days} Tage × "
        f"{len(origin_times)} Ursprungszeiten, Kern {args.kind}, "
        f"B={args.bootstrap_samples}, Kalibrierung="
        f"{'Backtest ' + str(args.calibration_days) + ' d' if args.calibration_days else 'keine'}",
        flush=True,
    )
    started = time.perf_counter()
    result = run_diagnosis(
        series,
        cfg,
        days=args.days,
        origin_times=origin_times,
        until=until,
        kind=args.kind,
        shared_draws=not args.independent_draws,
        day_pair=not args.no_day_pair,
        calibration_days=max(0, int(args.calibration_days)),
        level_change_ct=float(args.level_change_ct),
        log=log,
    )
    settings = {
        "fuel": args.fuel,
        "days": args.days,
        "origin_times": [f"{h:02d}:{m:02d}" for h, m in origin_times],
        "until": until.isoformat() if until is not None else None,
        "kind": args.kind,
        "shared_draws": not args.independent_draws,
        "day_pair": not args.no_day_pair,
        "calibration_days": max(0, int(args.calibration_days)),
        "level_change_ct": float(args.level_change_ct),
        "horizons_hours": list(HORIZONS_HOURS),
        "evening_window_hours": list(EVENING_WINDOW_HOURS),
        "config": cfg.to_dict(),
    }
    source = {
        "history_csv": str(args.history_csv),
        "stations": [item.station_id for item in series],
        "quality": quality,
    }
    report = build_report(result, source=source, settings=settings)
    report["runtime_seconds"] = round(time.perf_counter() - started, 1)
    print()
    print(console_table(report["summary"]))
    origins = report["origins"]
    print(
        f"Ursprünge: {origins['n_evaluated']} bewertet, {origins['n_failed']} übersprungen; "
        f"Tage mit Niveauwechsel: {report['level_change']['n_days_flagged']}; "
        f"Laufzeit {report['runtime_seconds']} s"
    )
    if report["calibration"]["mode"] == "backtest":
        print(f"Kalibrierungsstatus je Tag: {report['calibration']['status_counts']}")
    json_path = args.json or (ROOT / "results" / f"diagnose_level_gap_{args.fuel}.json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(_json_safe(report), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Protokoll: {json_path}")
    if args.rows_csv:
        write_rows_csv(result["rows"], args.rows_csv)
        print(f"Zeilen: {args.rows_csv}")
    return 0 if origins["n_evaluated"] else 1


if __name__ == "__main__":
    sys.exit(main())
