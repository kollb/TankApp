"""Phase 0: 4-Stufen-Fehlerdiagnose (``data-tools/diagnose_level_gap.py``).

Abnahme: Die vier Stufen stammen aus derselben ``predict``-Rechnung wie die
Veröffentlichung (Stufe 4 bitgleich zu ``q50``), der Walk-forward ist
point-in-time (Fit sieht nichts ab dem Ursprung), Niveauwechsel-Tage werden
nach Schwelle markiert, Kennzahlen entstehen nur auf gemeinsamer Stützmenge
und der CLI-Lauf schreibt ein Protokoll mit Rückgabewert 0.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.backtest import truncate_series
from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.models import fit, predict

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "tankapp_diagnose_level_gap", ROOT / "data-tools/diagnose_level_gap.py"
)
dlg = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = dlg
_spec.loader.exec_module(dlg)


def _observations(days: int = 35, jump_days: int = 3, jump_eur: float = 0.05):
    """Synthetische Reihe mit Tagesprofil; die letzten ``jump_days`` liegen höher."""
    index = pd.date_range(
        "2026-07-01", periods=days * 288, freq="5min", tz="Europe/Berlin"
    )
    hour = np.asarray(index.hour + index.minute / 60)
    rng = np.random.default_rng(7)
    price = (
        1.70 + 0.04 * np.cos(hour * 2 * np.pi / 24) + rng.normal(0, 0.001, len(index))
    )
    price[-jump_days * 288 :] += jump_eur
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": price,
            "status": np.where(hour >= 6, "open", "closed"),
            "source": "influxdb",
        }
    )


@pytest.fixture(scope="module")
def small_cfg():
    return Config(
        train_days=14, min_train_days=7, min_slot_days=2, bootstrap_samples=100
    )


@pytest.fixture(scope="module")
def history_csv(tmp_path_factory):
    path = tmp_path_factory.mktemp("dlg") / "history_e10.csv.gz"
    _observations().to_csv(path, index=False)
    return path


@pytest.fixture(scope="module")
def item(small_cfg):
    normalized, _ = normalize_observations(_observations(), small_cfg)
    return prepare_series(normalized, small_cfg)[0]


# --------------------------------------------------------------------------
# Eingabe / Flags
# --------------------------------------------------------------------------


def test_parse_origin_times_accepts_grid_and_rejects_off_grid():
    assert dlg.parse_origin_times("08:30, 12:30,15:30,08:30") == [
        (8, 30),
        (12, 30),
        (15, 30),
    ]
    with pytest.raises(ValueError, match="5-Minuten-Raster"):
        dlg.parse_origin_times("08:31")
    with pytest.raises(ValueError, match="nicht HH:MM"):
        dlg.parse_origin_times("acht")
    with pytest.raises(ValueError, match="nicht im Tag"):
        dlg.parse_origin_times("24:00")
    with pytest.raises(ValueError, match="Mindestens"):
        dlg.parse_origin_times(" , ")


def test_level_change_flags_mark_days_against_seven_day_reference():
    days = pd.date_range("2026-08-01", periods=10, freq="D", tz="Europe/Berlin")
    values = np.full(10, 1.70)
    values[8:] = 1.75  # +5 ct an den letzten beiden Tagen
    flags = dlg.level_change_flags(pd.Series(values, index=days), threshold_ct=3.0)
    # Die ersten drei Tage haben keine drei Referenztage → nicht einstufbar.
    assert [flags[d]["level_change"] for d in days[:3]] == [None, None, None]
    assert all(flags[d]["level_change"] is False for d in days[3:8])
    assert flags[days[8]]["level_change"] is True
    assert flags[days[8]]["delta_ct"] == pytest.approx(5.0, abs=1e-6)
    # Tag 10: Referenz enthält Tag 9 (1,75) → Delta 5 · 6/7 ≈ 4,29 ct, weiter Wechsel.
    assert flags[days[9]]["level_change"] is True
    assert flags[days[9]]["reference_days"] == 7


# --------------------------------------------------------------------------
# Ein Ursprung: Stufen aus derselben Rechnung, point-in-time
# --------------------------------------------------------------------------


def test_evaluate_origin_stage4_equals_published_q50_and_is_point_in_time(
    item, small_cfg
):
    origin = pd.Timestamp("2026-08-03T08:30", tz="Europe/Berlin").tz_convert("UTC")
    rows, meta = dlg.evaluate_origin(
        item, origin, small_cfg, kind="profile_ar2", shared_draws=True, day_pair=True
    )
    assert rows and meta["calibration_applied"] is False
    assert meta["training_days"] >= small_cfg.min_train_days

    # Referenz: derselbe Fit auf der abgeschnittenen Reihe, Veröffentlichung.
    published = predict(
        fit(truncate_series(item, origin), origin, small_cfg),
        hours=24,
        kind="profile_ar2",
        shared_draws=True,
        day_pair=True,
    )
    for row in rows:
        stamp = pd.Timestamp(row["timestamp"])
        assert row["stage4_q50_final"] == published.loc[stamp, "q50"]
        assert row["actual"] == pytest.approx(item.frame.loc[stamp, "price"])
    targets = {row["target"] for row in rows}
    assert targets == {"h1", "h3", "h6", "h12", "evening_18_20"}
    # Abendfenster: 18:00–19:55 Ortszeit am Tag des Ursprungs, 24 Rasterpunkte.
    evening = [row for row in rows if row["target"] == "evening_18_20"]
    assert len(evening) == 24
    hours = {
        pd.Timestamp(r["timestamp"]).tz_convert("Europe/Berlin").hour for r in evening
    }
    assert hours == {18, 19}
    # 08:30 + 6 h liegt hinter der 12-Uhr-Grenze → Folgesegment.
    by_target = {row["target"]: row for row in rows if row["target"].startswith("h")}
    assert by_target["h1"]["steps"] == 0 and by_target["h3"]["steps"] == 0
    assert by_target["h6"]["steps"] == 1 and by_target["h12"]["steps"] == 1

    # Point-in-time: Preise ab dem Ursprung dürfen die Stufen nicht ändern.
    tampered_frame = item.frame.copy()
    tampered_frame.loc[tampered_frame.index >= origin, "price"] = 2.5
    tampered = replace(item, frame=tampered_frame)
    rows_t, _ = dlg.evaluate_origin(
        tampered,
        origin,
        small_cfg,
        kind="profile_ar2",
        shared_draws=True,
        day_pair=True,
    )
    for a, b in zip(rows, rows_t, strict=True):
        for key in (
            "stage1_profile",
            "stage2_point",
            "stage3_q50_raw",
            "stage4_q50_final",
        ):
            assert a[key] == b[key] or (np.isnan(a[key]) and np.isnan(b[key]))
        assert b["actual"] == 2.5


def test_forward_filled_points_are_never_truth(small_cfg):
    """Wie im Backtest: Nur ein beobachteter Preis ist ein Ist, kein FFill."""
    raw = _observations()
    stamps = pd.to_datetime(raw["timestamp"])
    # Poll-Lücke 09:25–09:45 am Zieltag: 09:30 (= 08:30 + 1 h) hat keine
    # Beobachtung, die Engine füllt bis 30 min vorwärts — als Wahrheit tabu.
    gap = (stamps >= "2026-08-03T09:25+02:00") & (stamps <= "2026-08-03T09:45+02:00")
    assert gap.sum() == 5
    normalized, _ = normalize_observations(raw.loc[~gap], small_cfg)
    gapped = prepare_series(normalized, small_cfg)[0]
    stamp = pd.Timestamp("2026-08-03T09:30", tz="Europe/Berlin")
    assert np.isfinite(gapped.frame.loc[stamp, "price"])  # gefüllt …
    assert not bool(gapped.frame.loc[stamp, "observed"])  # … aber nicht beobachtet

    origin = pd.Timestamp("2026-08-03T08:30", tz="Europe/Berlin").tz_convert("UTC")
    rows, _ = dlg.evaluate_origin(
        gapped, origin, small_cfg, kind="profile_ar2", shared_draws=True, day_pair=True
    )
    h1 = next(row for row in rows if row["target"] == "h1")
    assert np.isnan(h1["actual"]) and np.isfinite(h1["stage4_q50_final"])
    assert dlg.summarize(rows)["slices"]["all"]["targets"]["h1"]["n"] == 0


def test_active_calibration_changes_only_stage_four(item, small_cfg):
    """Eine aktive PIT-Kurve wirkt in Stufe 4 (nach Projektion), nie in 1–3."""
    from engine.calibration import fit_pit_calibration

    uniform = (np.arange(1800, dtype=float) + 0.5) / 1800
    curve = fit_pit_calibration(uniform**2, min_samples=100)
    envelope = {
        "schema_version": 1,
        "method": "isotonic_pit_quantile_recalibration",
        "enabled": True,
        "status": "active",
        "by_horizon": {"24h": curve},
    }
    origin = pd.Timestamp("2026-08-03T12:30", tz="Europe/Berlin").tz_convert("UTC")
    common = dict(kind="profile_ar2", shared_draws=True, day_pair=True)
    plain, meta_plain = dlg.evaluate_origin(item, origin, small_cfg, **common)
    cal, meta_cal = dlg.evaluate_origin(
        item, origin, small_cfg, calibration=envelope, **common
    )
    assert meta_plain["calibration_applied"] is False
    assert meta_cal["calibration_applied"] is True
    assert [a["timestamp"] for a in plain] == [b["timestamp"] for b in cal]
    for key in ("stage1_profile", "stage2_point", "stage3_q50_raw"):
        np.testing.assert_array_equal([a[key] for a in plain], [b[key] for b in cal])
    finite = [
        (a["stage4_q50_final"], b["stage4_q50_final"])
        for a, b in zip(plain, cal, strict=True)
        if np.isfinite(a["stage4_q50_final"]) and np.isfinite(b["stage4_q50_final"])
    ]
    assert finite and any(abs(x - y) > 1e-9 for x, y in finite)
    # Ein nicht aktiver Umschlag (z. B. ``insufficient_pit``) bleibt wirkungslos.
    rejected, meta_rej = dlg.evaluate_origin(
        item, origin, small_cfg, calibration={"status": "insufficient_pit"}, **common
    )
    assert meta_rej["calibration_applied"] is False
    np.testing.assert_array_equal(
        [r["stage4_q50_final"] for r in rejected],
        [r["stage4_q50_final"] for r in plain],
    )


def test_evaluate_origin_rejects_too_short_history(item, small_cfg):
    early = pd.Timestamp("2026-07-04T08:30", tz="Europe/Berlin").tz_convert("UTC")
    with pytest.raises(ValueError):
        dlg.evaluate_origin(
            item, early, small_cfg, kind="profile_ar2", shared_draws=True, day_pair=True
        )


# --------------------------------------------------------------------------
# Auswertung: gemeinsame Stützmenge, Bias/MAE, Schnitte
# --------------------------------------------------------------------------


def _row(target, actual, s1, s2, s3, s4, *, steps=0, level_change=False, origin="o1"):
    return {
        "station_id": "s",
        "origin": origin,
        "target": target,
        "timestamp": "t",
        "steps": steps,
        "actual": actual,
        "stage1_profile": s1,
        "stage2_point": s2,
        "stage3_q50_raw": s3,
        "stage4_q50_final": s4,
        "level_change": level_change,
    }


def test_summarize_uses_common_support_and_signed_bias():
    rows = [
        _row("h1", 1.70, 1.72, 1.71, 1.70, 1.69),
        _row("h1", 1.80, 1.80, 1.82, 1.80, 1.81, origin="o2", level_change=True),
        # Ein NaN in einer Stufe nimmt den Punkt aus **allen** Stufen heraus.
        _row("h1", 1.90, np.nan, 1.00, 1.00, 1.00, origin="o3"),
        # Fehlendes Ist ebenso.
        _row("h3", np.nan, 1.70, 1.70, 1.70, 1.70),
        _row("h6", 1.60, 1.60, 1.60, 1.60, 1.60, steps=1),
    ]
    summary = dlg.summarize(rows)
    assert summary["rows_total"] == 5 and summary["rows_supported"] == 3
    h1 = summary["slices"]["all"]["targets"]["h1"]
    assert h1["n"] == 2 and h1["n_origins"] == 2
    assert h1["stages"]["stage1_profile"]["bias_ct"] == pytest.approx(1.0)
    assert h1["stages"]["stage1_profile"]["mae_ct"] == pytest.approx(1.0)
    assert h1["stages"]["stage2_point"]["bias_ct"] == pytest.approx(1.5)
    assert h1["stages"]["stage3_q50_raw"]["bias_ct"] == pytest.approx(0.0)
    assert h1["stages"]["stage4_q50_final"]["bias_ct"] == pytest.approx(0.0)
    assert h1["stages"]["stage4_q50_final"]["mae_ct"] == pytest.approx(1.0)
    assert summary["slices"]["all"]["targets"]["h3"]["n"] == 0
    assert summary["slices"]["all"]["targets"]["h3"]["stages"]["stage1_profile"] == {
        "bias_ct": None,
        "mae_ct": None,
    }
    assert summary["slices"]["level_change_days"]["targets"]["h1"]["n"] == 1
    assert summary["slices"]["stable_days"]["targets"]["h1"]["n"] == 1
    assert summary["slices"]["segment_current"]["n_rows"] == 2
    assert summary["slices"]["segment_next"]["n_rows"] == 1
    text = dlg.console_table(summary)
    assert "alle Ursprünge" in text and "4 q50_final" in text and "+1h" in text


# --------------------------------------------------------------------------
# Walk-forward und CLI
# --------------------------------------------------------------------------


def test_run_diagnosis_flags_level_change_and_segments(item, small_cfg):
    result = dlg.run_diagnosis(
        [item], small_cfg, days=3, origin_times=[(8, 30), (12, 30)]
    )
    origins = result["origins"]
    assert len(origins) == 6 and all(entry["ok"] for entry in origins)
    # Die letzten drei Tage liegen +5 ct über den Vortagen → alle markiert.
    assert all(entry["level_change"] is True for entry in origins)
    assert {entry["local_day"] for entry in origins} == {
        "2026-08-02",
        "2026-08-03",
        "2026-08-04",
    }
    # Erster Tag nach dem Sprung: Niveau-Lücke aus dem Vortag greift noch nicht
    # (der Vortag lag auf dem alten Niveau), ab dem zweiten Tag ist sie > 0.
    gap_by_day = {entry["local_day"]: entry["level_gap_eur"] for entry in origins}
    assert gap_by_day["2026-08-03"] > 0.03
    steps = {row["steps"] for row in result["rows"]}
    assert steps == {0, 1}
    summary = dlg.summarize(result["rows"])
    assert summary["rows_supported"] > 0
    assert summary["slices"]["stable_days"]["n_rows"] == 0
    assert summary["slices"]["level_change_days"]["n_rows"] == summary["rows_supported"]


def test_main_writes_report_and_returns_zero(history_csv, tmp_path, capsys):
    out = tmp_path / "report.json"
    rows_csv = tmp_path / "rows.csv"
    code = dlg.main(
        [
            "--history-csv",
            str(history_csv),
            "--fuel",
            "e10",
            "--days",
            "2",
            "--origin-times",
            "08:30,15:30",
            "--train-days",
            "14",
            "--min-train-days",
            "7",
            "--min-slot-days",
            "2",
            "--bootstrap-samples",
            "100",
            "--json",
            str(out),
            "--rows-csv",
            str(rows_csv),
            "--quiet",
        ]
    )
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["tool"] == "data-tools/diagnose_level_gap.py"
    assert report["origins"]["n_evaluated"] == 4
    assert report["origins"]["n_failed"] == 0
    assert report["settings"]["origin_times"] == ["08:30", "15:30"]
    assert report["calibration"]["mode"] == "none"
    assert set(report["stages"]) == {
        "stage1_profile",
        "stage2_point",
        "stage3_q50_raw",
        "stage4_q50_final",
    }
    slices = report["summary"]["slices"]
    assert set(slices) == {
        "all",
        "level_change_days",
        "stable_days",
        "segment_current",
        "segment_next",
    }
    h1 = slices["all"]["targets"]["h1"]
    assert h1["n"] == 4
    assert all(
        isinstance(h1["stages"][key]["mae_ct"], float) for key in report["stages"]
    )
    frame = pd.read_csv(rows_csv)
    assert {"stage1_profile", "stage4_q50_final", "actual", "steps"} <= set(
        frame.columns
    )
    assert len(frame) == report["summary"]["rows_total"]
    text = capsys.readouterr().out
    assert "Protokoll:" in text and "alle Ursprünge" in text


def test_main_rejects_missing_file_and_bad_arguments(tmp_path, history_csv, capsys):
    assert dlg.main(["--history-csv", str(tmp_path / "nope.csv")]) == 2
    assert dlg.main(["--history-csv", str(history_csv), "--days", "0"]) == 2
    assert dlg.main(["--history-csv", str(history_csv), "--origin-times", "08:31"]) == 2
    assert dlg.main(["--history-csv", str(history_csv), "--station", "unbekannt"]) == 2
    err = capsys.readouterr().err
    assert "existiert nicht" in err and "5-Minuten-Raster" in err
