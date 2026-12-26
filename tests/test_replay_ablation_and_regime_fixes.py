"""Regressionen zu Replay/Ablation, Regime-Angleichung und Stützen-Freigabe.

Vier Befunde, die zusammen einen bitgleichen Vorher/Nachher-Bericht und eine
scheinbar kalibrierte P erklärt haben:

* **Ablations-Cache** — der Ablationsschlüssel kannte nur ``level_anchor`` und
  ``drift_floor``. ``no_level_offsets``, ``no_block_residuals`` und
  ``no_adaptive_drift`` erbten damit den Baseline-Fit und waren bitgleich zu
  ``baseline``: Der Bericht wies eine Ablation aus, die nie gerechnet wurde.
* **Stützen-Freigabe** — ``supported`` kam aus der Blockstütze
  (''finite Zellen der Trainingsblöcke''), nicht aus den **gezogenen** Zellen.
  Ein Zeitpunkt, an dem keine einzige Ziehung einen echten Residuenwert trägt,
  wurde trotzdem veröffentlicht — der Punktpfad als Scheinverteilung.
  ``null_fill_share_max = 1,0`` und ``effective_draws_min = 0`` im Bericht
  kamen dagegen aus Nacht-/Schließzeiten, die ohnehin nicht freigegeben sind;
  die Kennzahl war ohne Bezug auf die freigegebene Menge nicht deutbar.
* **Regime-Angleichung** — eine angekündigte Kante mit Teil-Weitergabe
  (gemessener Schritt im angekündigten Vorzeichen, aber unter
  ``REGIME_ALIGN_PROOF_SHARE``) blieb unangeglichen. Der Kantentag ging als
  Niveausprung in die Residuen-Tagesblöcke und machte die P zu sicher.
* **Gepaarter Lauf** — zwei verschiedene Quellbäume konnten bitgleiche P
  liefern, ohne dass der Bericht das als „nicht gemessen“ auswies.
"""

from __future__ import annotations

from dataclasses import asdict
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from app.decision_event import event_outcome, window_minimum
from app.gate_context import regime_ref_for
from app.regimes import DEFAULT_REGIMES, regimes_from_env
from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.models import Ablation, fit, predict
from engine.regimes import align_regime_levels

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "data-tools/replay_station_probability.py"
MODEL_CONTRACT = (
    "profile_ar2+day_pair=1+shared=1+bootstrap=default+"
    "level_anchor=adaptive+level_offsets=step_adjusted"
)


def _tool_module():
    """Das Werkzeug als Modul (für reine Hilfsfunktionen wie ``plan_key``)."""
    spec = importlib.util.spec_from_file_location("station_replay_tool_fix", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Ablationsschlüssel: jeder Schalter zählt
# ---------------------------------------------------------------------------


def test_plan_key_contains_every_ablation_flag():
    module = _tool_module()
    baseline = module.plan_key(Ablation())
    assert baseline == module.plan_key(Ablation())
    for flag in (
        "level_anchor",
        "level_offsets",
        "block_residuals",
        "adaptive_drift",
        "drift_floor",
    ):
        variant = module.plan_key(Ablation(**{flag: False}))
        assert variant != baseline, flag
    # Der Punktpfad ist eine Kombination und darf nicht mit dem Baseline
    # kollidieren — das war der Kern des Cache-Fehlers.
    assert module.plan_key(
        Ablation(level_offsets=False, block_residuals=False, adaptive_drift=False)
    ) not in (baseline,)


# ---------------------------------------------------------------------------
# Synthetik für Engine und Werkzeug
# ---------------------------------------------------------------------------


def _frame(days: int = 40, start: str = "2026-08-20") -> pd.DataFrame:
    """Tagesprofil mit 12-Uhr-Anhebung, Abendrückgang und Rauschen."""
    index = pd.date_range(start, periods=days * 288, freq="5min", tz="Europe/Berlin")
    hour = np.asarray(index.hour + index.minute / 60.0)
    day = np.arange(len(index)) // 288
    rng = np.random.default_rng(20261125)
    shape = (
        0.012 * np.cos((hour - 7.0) * 2 * np.pi / 24)
        + 0.020 * np.exp(-(((hour - 12.2) / 1.1) ** 2))
        - 0.018 * np.exp(-(((hour - 18.5) / 1.6) ** 2))
    )
    level = 1.68 + 0.004 * np.sin(day / 9.0)
    price = level + shape + rng.normal(0, 0.0008, len(index))
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": price,
            "status": "open",
            "source": "influxdb",
        }
    )


def _cfg(**overrides) -> Config:
    base = dict(
        train_days=28,
        min_train_days=21,
        min_slot_days=3,
        bootstrap_samples=120,
        seed=42,
        # Derselbe Regime-Kalender wie in der Produktion.
        regimes=regimes_from_env(""),
    )
    base.update(overrides)
    return Config(**base)


def _fixture(tmp_path: Path, *, calibration_mode: str = "raw"):
    """Export, Store und Config für einen Werkzeuglauf."""
    frame = _frame()
    cfg = _cfg()
    history = tmp_path / "prices.csv.gz"
    frame.to_csv(history, index=False)
    config = tmp_path / "config.json"
    config.write_text(json.dumps(asdict(cfg)))
    origin = pd.Timestamp("2026-09-20T06:00:00Z")
    local = frame.timestamp.map(pd.Timestamp)
    price_now = float(
        frame.loc[local <= origin.tz_convert("Europe/Berlin")].price.iloc[-1]
    )
    observations = [
        (stamp.to_pydatetime(), float(price), True)
        for stamp, price in zip(local, frame.price, strict=True)
    ]
    context = {
        "fuel": "e10",
        "calibration_mode": calibration_mode,
        "decision_contract": "decision-v2-sliding-60m",
        "model_contract": MODEL_CONTRACT,
        "regime_ref": "2026-07-01T00:00",
    }
    entries = []
    for position, (action, offset_hours) in enumerate(
        (("wait", 2), ("refuel_now", 4), ("wait", 6))
    ):
        start = origin + pd.Timedelta(hours=offset_hours)
        end = start + pd.Timedelta(minutes=115)
        realized = window_minimum(observations, start, end)
        outcome, _regret = event_outcome(action, price_now, realized)
        entries.append(
            {
                "id": f"replay-{position}",
                "source": "replay",
                "fuel": "e10",
                "replay_origin": origin.isoformat(),
                "settlement_contract": "decision-event-v4",
                "outcome": outcome,
                "p_emit": round(price_now, 3),
                "p_realized": None if realized is None else round(realized, 3),
                "gate_context": context,
                "snapshot": {
                    "id": f"snapshot-{position}",
                    "source": "replay",
                    "station_id": "station-1",
                    "fuel": "e10",
                    "action": action,
                    "p_correct": 0.95 if action == "wait" else 0.1,
                    "p_source": "verteilung",
                    "price_now": price_now,
                    "emitted_at": origin.isoformat(),
                    "window_start": start.isoformat(),
                    "window_end": end.isoformat(),
                    "gate_context": context,
                },
            }
        )
    store = tmp_path / "store.json"
    store.write_text(json.dumps({"replay": {"settlements": entries}}))
    return history, store, config


def _run(arguments: list[str], *, cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOL), *arguments],
        text=True,
        capture_output=True,
        cwd=cwd,
    )


VARIANTS = (
    "baseline",
    "no_level_anchor",
    "no_level_offsets",
    "no_block_residuals",
    "no_adaptive_drift",
    "no_drift_floor",
    "point_only",
)


def _variant_arguments() -> list[str]:
    out: list[str] = []
    for name in VARIANTS:
        out += ["--variant", name]
    return out


def test_replay_tool_measures_every_requested_ablation(tmp_path):
    """Jeder Schalter muss die P bewegen können — vorher taten es nur zwei."""
    history, store, config = _fixture(tmp_path)
    result = _run(
        [
            "--history",
            str(history),
            "--store",
            str(store),
            "--config",
            str(config),
            "--pair",
            str(ROOT),
            str(ROOT),
            "--station",
            "station-1",
            "--regime-ref",
            "2026-07-01T00:00",
            *_variant_arguments(),
        ]
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["paired_n"] == 3
    # Die drei zuvor wirkungslosen Schalter bewegen jetzt die Fenster-P.
    for name in (
        "no_level_anchor",
        "no_level_offsets",
        "no_block_residuals",
        "no_adaptive_drift",
        "no_drift_floor",
        "point_only",
    ):
        group = report["ablations"][name]["groups"]["all"]["delta_vs_baseline"]["after"]
        assert group["n_nonzero"] > 0, name
    # Die Fit-Schlüssel sind je Variante verschieden — kein geteilter Cache.
    keys = set()
    for payload in report["groups_diagnostics"]["after"].values():
        for name in VARIANTS:
            keys.add(tuple(map(tuple, payload["variants"][name]["fit_key"])))
    assert len(keys) == len(VARIANTS)


# ---------------------------------------------------------------------------
# Stützen-Freigabe: keine Aussage ohne eine einzige echte Ziehung
# ---------------------------------------------------------------------------


def test_missingness_diagnostics_separate_the_released_slots():
    """Die alten Kennzahlen beschrieben den *Index*, nicht die Aussage.

    Über alle Rasterpunkte liegt ``null_fill_share_max`` bei 1,0 und
    ``effective_draws_min`` bei 0, sobald Nachtstunden im Raster stehen — das
    sah wie ein Modellversagen aus, war aber nur die Nachtstunde. Der zweite
    Bezug (``released_*``) beschreibt die tatsächlich freigegebenen Punkte.
    """
    cfg = _cfg()
    frame = _frame()
    # Nachtlücke 22–06 Uhr: dort gibt es keine Beobachtung (Blockstütze 0).
    local = frame.timestamp.map(pd.Timestamp).dt.tz_convert("Europe/Berlin")
    hour = local.dt.hour
    frame = frame.loc[(hour >= 6) & (hour < 22)].reset_index(drop=True)
    normalized, _quality = normalize_observations(frame, cfg)
    series = prepare_series(normalized, cfg)[0]
    origin = pd.Timestamp("2026-09-20T06:00:00Z")
    model = fit(series, origin, cfg)
    diagnostics: dict = {}
    forecast, paths = predict(
        model,
        hours=24,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
        diagnostics=diagnostics,
    )
    blocked = forecast["effective_draws"] == 0
    assert blocked.any()  # die Nachtstunden stehen im Raster
    assert not forecast.loc[blocked, "supported"].any()
    assert forecast.loc[blocked, "q50"].isna().all()
    # Die Pfade bleiben endlich: Der 12-Uhr-Fix hängt an endlichen Ziehungen.
    assert np.isfinite(paths[:, np.flatnonzero(forecast.index >= origin)[0]]).all()
    missingness = diagnostics["missingness"]
    # Rohbezug: der ganze Index, inklusive der Nachtstunden.
    assert missingness["slots_total"] == len(forecast)
    assert missingness["slots_released"] < missingness["slots_total"]
    assert missingness["effective_draws_min"] == 0
    assert missingness["null_fill_share_max"] == pytest.approx(1.0)
    # Freigabebezug: keine Scheinverteilung in der veröffentlichten Menge.
    released = forecast["supported"]
    assert missingness["released_without_evidence_n"] == 0
    assert (forecast.loc[released, "effective_draws"] > 0).all()
    assert missingness["released_effective_draws_min"] == int(
        forecast.loc[released, "effective_draws"].min()
    )
    assert missingness["released_null_fill_share_max"] == pytest.approx(
        float(forecast.loc[released, "null_fill_share"].max())
    )
    below = missingness["released_below_threshold_n"]
    assert isinstance(below, int)
    assert 0 <= below <= missingness["slots_released"]


# ---------------------------------------------------------------------------
# Regime-Angleichung: Teil-Weitergabe ist ein Bruch, kein Rauschen
# ---------------------------------------------------------------------------


def _regime_series(step: float, days: int = 40) -> pd.Series:
    """5-Minuten-Reihe mit einem Niveausprung ``step`` in der Monatsmitte."""
    index = pd.date_range(
        "2026-08-20", periods=days * 288, freq="5min", tz="Europe/Berlin"
    )
    step_at = pd.Timestamp("2026-09-10T00:00:00", tz="Europe/Berlin")
    level = np.where(index >= step_at, 1.61 + step, 1.61)
    shape = 0.02 * np.cos((np.asarray(index.hour) - 7.0) * 2 * np.pi / 24)
    return pd.Series(level + shape, index=index, name="price")


def _regime_cfg() -> Config:
    return Config(
        train_days=28,
        min_train_days=21,
        min_slot_days=3,
        bootstrap_samples=100,
        seed=42,
        regimes=(
            {
                "announced_local": "2026-09-10T00:00",
                "kind": "tax_step",
                "fuel": None,
                "announced_value": -17.0,
                "status": "announced",
                "source": "Testkalender",
            },
        ),
    )


def test_partial_passthrough_of_an_announced_edge_is_not_aligned():
    """Angekündigte Kante ohne Bestätigung: gemessen, aber nicht angeglichen.

    Der Vertrag der Suite (``tests/test_release_deadlock.py``) verlangt, dass
    eine angekündigte Teil-Weitergabe erst nach der Schutzfrist über die
    Messung gelernt wird — nicht sofort am Vorzeichen. Diese Prüfung hält den
    Unterschied zwischen ``proof is None`` (nicht angeglichen) und
    ``proof == "status"`` (bestätigt) fest.
    """
    cfg = _regime_cfg()
    origin = pd.Timestamp("2026-09-20T06:00:00Z")
    aligned, detail = align_regime_levels(_regime_series(-0.07), origin, cfg, "e10")
    assert len(detail) == 1
    entry = detail[0]
    assert entry["proof"] is None
    assert entry["aligned"] is False
    assert entry["stable"] is False
    # Gemessen wird der Bruch trotzdem — nur eben nicht ausgeglichen.
    assert entry["step_eur"] == pytest.approx(-0.07, abs=0.005)
    assert len(aligned) == len(_regime_series(-0.07))


def test_wrong_sign_step_of_an_announced_edge_is_not_aligned():
    """Ein Schritt gegen die Ankündigung ist kein Beleg für die Kante."""
    cfg = _regime_cfg()
    origin = pd.Timestamp("2026-09-20T06:00:00Z")
    # Angekündigt −17 ct/L, gemessen +5 ct/L: gleiche Größe, falsches Vorzeichen.
    _aligned, detail = align_regime_levels(_regime_series(0.05), origin, cfg, "e10")
    assert len(detail) == 1
    assert detail[0]["aligned"] is False
    assert detail[0]["proof"] is None


def test_confirmed_edge_aligns_regardless_of_the_measured_share():
    """Bestätigte Kante: gemessener Betrag zählt, nicht die Belegquote."""
    cfg = Config(
        **{
            **_regime_cfg().__dict__,
            "regimes": (
                {
                    "announced_local": "2026-09-10T00:00",
                    "kind": "tax_step",
                    "fuel": None,
                    "announced_value": -17.0,
                    "status": "in_force",
                    "source": "Testkalender",
                },
            ),
        }
    )
    origin = pd.Timestamp("2026-09-20T06:00:00Z")
    _aligned, detail = align_regime_levels(_regime_series(-0.03), origin, cfg, "e10")
    assert detail[0]["proof"] == "status"
    assert detail[0]["aligned"] is True


def test_default_calendar_announcement_does_not_move_the_regime_ref():
    """A14/Issue 211: ein angekündigter Termin ist ein Szenario, kein Regime.

    Stand im Default-Kalender seit der Betreiberbestätigung vom 26.12.2026:
    Die Kante vom 01.10.2026 ist ``in_force`` und damit der Regime-Bezug für
    alle Zeitpunkte danach; das Rabattende zum 01.01.2027 bleibt
    ``announced`` — ein Szenario, das den Bezug nicht verschiebt, aber als
    ``scenario_pending`` sichtbar bleibt. Vor der Okt-Kante bleibt der Bezug
    die letzte bestätigte Kante (01.07.2026). Der Replay muss den
    Regime-Stand trotzdem ausweisen (``--regime-ref``), sonst bewertet er
    eine andere Betriebsannahme als die, für die die Kurve veröffentlicht
    wurde.
    """
    statuses = {entry["announced_local"]: entry["status"] for entry in DEFAULT_REGIMES}
    assert statuses["2026-10-01T00:00"] == "in_force"
    assert statuses["2027-01-01T00:00"] == "announced"
    after = pd.Timestamp("2026-12-25T12:00:00", tz="Europe/Berlin").to_pydatetime()
    before = pd.Timestamp("2026-09-20T12:00:00", tz="Europe/Berlin").to_pydatetime()
    ref_after, pending_after = regime_ref_for("e10", after, DEFAULT_REGIMES)
    ref_before, pending_before = regime_ref_for("e10", before, DEFAULT_REGIMES)
    assert ref_after == "2026-10-01T00:00"
    assert pending_after is True  # 2027 ist bekannt, aber nicht bestätigt
    assert ref_before == "2026-07-01T00:00"
    assert pending_before is True
    confirmed = tuple({**entry, "status": "in_force"} for entry in DEFAULT_REGIMES)
    # Bestätigt wandert der Bezug auf die Kante, sobald sie erreicht ist;
    # ohne angekündigtes Szenario ist ``scenario_pending`` False.
    assert regime_ref_for("e10", after, confirmed) == ("2026-10-01T00:00", False)
    new_year = pd.Timestamp("2027-01-05T12:00:00", tz="Europe/Berlin").to_pydatetime()
    assert regime_ref_for("e10", new_year, confirmed) == ("2027-01-01T00:00", False)


# ---------------------------------------------------------------------------
# Kalibrierung: der Replay-Pfad konnte sie überhaupt nicht anwenden
# ---------------------------------------------------------------------------


def _calibration_envelope(path: Path) -> None:
    """Aktive 24-h-Kurve mit sichtbarer Wirkung (nur Funktionsnachweis)."""
    levels = [float(value) for value in np.linspace(0.0, 1.0, 401)]
    # Breitere Verteilung: mittlere Ränge werden nach außen gezogen.
    cdf = [min(1.0, max(0.0, 0.5 + (value - 0.5) * 1.6)) for value in levels]
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "method": "isotonic_pit_quantile_recalibration",
                "status": "active",
                "end_local": "2026-09-19T00:00",
                "model_kind": "profile_ar2",
                "n_pit": 5000,
                "by_horizon": {
                    "24h": {
                        "schema_version": 1,
                        "method": "isotonic_pit_quantile_recalibration",
                        "levels": levels,
                        "cdf": cdf,
                        "n_pit": 5000,
                    }
                },
            }
        )
    )


def test_replay_tool_applies_the_production_calibration_curve(tmp_path):
    """Mit Kurve gilt die Kohorte ``calibrated`` — und ``applied`` ist True.

    Zwei Stores mit **identischen** Fällen, nur der gespeicherte
    Kalibrierungsmodus unterscheidet sich (so entstehen sie in der
    Produktion). Damit ist die P-Differenz allein der Kurve zuzuordnen.
    """
    calibration = tmp_path / "calibration.json"
    _calibration_envelope(calibration)
    reports = {}
    for mode in ("raw", "calibrated"):
        work = tmp_path / mode
        work.mkdir()
        history, store, config = _fixture(work, calibration_mode=mode)
        arguments = [
            "--history",
            str(history),
            "--store",
            str(store),
            "--config",
            str(config),
            "--pair",
            str(ROOT),
            str(ROOT),
            "--station",
            "station-1",
            "--regime-ref",
            "2026-07-01T00:00",
        ]
        if mode == "calibrated":
            arguments += ["--calibration", str(calibration)]
        done = _run(arguments)
        assert done.returncode == 0, done.stderr
        reports[mode] = json.loads(done.stdout)
    report = reports["calibrated"]
    assert report["provenance"]["after"]["calibration_mode"] == "calibrated"
    assert report["provenance"]["after"]["calibration"]["attached"] is True
    for payload in report["groups_diagnostics"]["after"].values():
        fit_block = payload["variants"]["baseline"]["fit"]
        assert fit_block["calibration"]["applied"] is True
    raw_p = [case["after"]["p"] for case in reports["raw"]["cases"]]
    curved_p = [case["after"]["p"] for case in report["cases"]]
    assert raw_p != curved_p
    # Die Fälle selbst bleiben dieselbe Kohorte.
    assert [case["y"] for case in reports["raw"]["cases"]] == [
        case["y"] for case in report["cases"]
    ]


def test_replay_tool_rejects_a_cohort_that_contradicts_the_curve(tmp_path):
    """Kohorte ``raw`` mit Kurve wäre eine andere Aussage — klarer Fehler."""
    history, store, config = _fixture(tmp_path)
    calibration = tmp_path / "calibration.json"
    _calibration_envelope(calibration)
    result = _run(
        [
            "--history",
            str(history),
            "--store",
            str(store),
            "--config",
            str(config),
            "--pair",
            str(ROOT),
            str(ROOT),
            "--station",
            "station-1",
            "--regime-ref",
            "2026-07-01T00:00",
            "--calibration",
            str(calibration),
        ]
    )
    assert result.returncode != 0
    assert "Kohorte" in (result.stderr or "")


# ---------------------------------------------------------------------------
# Gepaarter Lauf: „bitgleich" ist ein Befund, kein Ergebnis
# ---------------------------------------------------------------------------


def _hardlink_tree(destination: Path) -> None:
    """Kopie des Repos über Hardlinks (schnell), ohne Mess- und Cache-Ordner."""

    def ignore(directory: str, names: list[str]) -> set[str]:
        skip = {".git", ".venv", "node_modules", "__pycache__", "results", "web"}
        return {name for name in names if name in skip}

    shutil.copytree(ROOT, destination, copy_function=os.link, ignore=ignore)


def test_pair_run_names_identical_trees_and_detects_a_change_outside_the_path(
    tmp_path,
):
    history, store, config = _fixture(tmp_path)
    base = [
        "--history",
        str(history),
        "--store",
        str(store),
        "--config",
        str(config),
        "--station",
        "station-1",
        "--regime-ref",
        "2026-07-01T00:00",
    ]
    same = _run([*base, "--pair", str(ROOT), str(ROOT), "--require-pair-delta"])
    assert same.returncode == 0, same.stderr
    report = json.loads(same.stdout)
    assert report["pair"]["code_identical"] is True
    assert report["pair"]["p_changed_n"] == 0

    # Ein Baum mit geändertem Code, der den Rechenweg nicht berührt: Das ist
    # genau der Fehlerfall „Bericht bitgleich, Änderung ungemessen".
    copy = tmp_path / "nachher"
    _hardlink_tree(copy)
    models = copy / "engine/models.py"
    models.unlink()
    models.write_text(
        (ROOT / "engine/models.py").read_text() + "\n# Diagnose-Kommentar\n"
    )
    changed = _run([*base, "--pair", str(ROOT), str(copy), "--require-pair-delta"])
    assert changed.returncode != 0
    message = changed.stderr or ""
    assert "bitgleiche P" in message
    assert "engine/models.py" in message
    # Ohne den Schalter bleibt der Befund im Bericht sichtbar.
    without_gate = _run([*base, "--pair", str(ROOT), str(copy)])
    assert without_gate.returncode == 0, without_gate.stderr
    pair = json.loads(without_gate.stdout)["pair"]
    assert pair["code_identical"] is False
    assert pair["code_files_differing"] == ["engine/models.py"]
    assert pair["p_identical_n"] == pair["p_identical_n"] + pair["p_changed_n"]
