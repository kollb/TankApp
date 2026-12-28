"""Stations-Replay: Punkt-in-Zeit-Parität und gepaarte Ablationen.

Zwei Ebenen, bewusst getrennt:

* **Engine** — ``fit``/``predict`` bleiben ohne ``Ablation`` bitgleich, und
  ``Ablation(level_anchor=False)`` ist genau ``Config(level_anchor="legacy")``.
  Nur so ist eine gemessene Änderung der Absicht zuzuordnen.
* **Werkzeug** — ``data-tools/replay_station_probability.py`` berichtet pro
  Fall gespeichertes P, rekonstruiertes P, Produktionsblock, Anker und ``y``
  (Roh- und Rasterwahrheit) und rechnet dieselben Fälle mit je einer
  abgeschalteten Komponente. Die Fallliste ist einfrierbar und danach prüfbar.

Keine Modellgüte-Abnahme: Die Tests beweisen Parität der Rechnung und die
Wirkung der Schalter, nicht die Kalibrierung auf echten Daten.
"""

from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from app.decision_event import event_outcome, window_minimum
from app.pside import action_p_better
from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.models import (
    LEVEL_DRIFT_SIGMA_MIN_EUR,
    Ablation,
    fit,
    level_drift_sigma,
    predict,
)
from engine.probabilities import sliding_block_minima

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "data-tools/replay_station_probability.py"


# ---------------------------------------------------------------------------
# Synthetische Reihe mit echtem Tagesprofil und Rückgängen
# ---------------------------------------------------------------------------


def _frame(days: int = 45, start: str = "2026-06-01") -> pd.DataFrame:
    """Tagesprofil mit 12-Uhr-Anhebung und Abendrückgang plus Rauschen.

    Bewusst **nicht** konstant: Ein flaches Training würde jede
    Verteilungsfrage trivial beantworten und die Ablation unsichtbar machen.
    """
    index = pd.date_range(start, periods=days * 288, freq="5min", tz="Europe/Berlin")
    hour = np.asarray(index.hour + index.minute / 60.0)
    day = np.arange(len(index)) // 288
    rng = np.random.default_rng(20260902)
    shape = (
        0.012 * np.cos((hour - 7.0) * 2 * np.pi / 24)
        + 0.020 * np.exp(-(((hour - 12.2) / 1.1) ** 2))
        - 0.018 * np.exp(-(((hour - 18.5) / 1.6) ** 2))
    )
    level = 1.66 + 0.004 * np.sin(day / 9.0) + 0.006 * (day >= 30)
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


def _series(frame: pd.DataFrame, cfg: Config):
    normalized, _ = normalize_observations(frame, cfg)
    return prepare_series(normalized, cfg)[0]


@pytest.fixture(scope="module")
def synthetic():
    frame = _frame()
    cfg = Config(
        train_days=28,
        min_train_days=21,
        min_slot_days=3,
        bootstrap_samples=200,
        seed=42,
    )
    series = _series(frame, cfg)
    index = frame.index if isinstance(frame.index, pd.DatetimeIndex) else None
    del index
    origin = pd.Timestamp("2026-07-01T06:00:00", tz="Europe/Berlin").tz_convert("UTC")
    return {"frame": frame, "cfg": cfg, "series": series, "origin": origin}


# ---------------------------------------------------------------------------
# Engine: Standard bitgleich, Ablation wirkt nur an ihrer Stelle
# ---------------------------------------------------------------------------


def test_default_ablation_is_bit_identical(synthetic):
    cfg, series, origin = (
        synthetic["cfg"],
        synthetic["series"],
        synthetic["origin"],
    )
    baseline = fit(series, origin, cfg)
    explicit = fit(series, origin, cfg, ablation=Ablation())
    assert "ablation" not in baseline
    assert "ablation" not in explicit
    assert baseline["model_id"] == explicit["model_id"]
    forecast_a, paths_a = predict(
        baseline,
        hours=24,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
    )
    forecast_b, paths_b = predict(
        explicit,
        hours=24,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
        ablation=Ablation(),
    )
    assert forecast_a.equals(forecast_b)
    np.testing.assert_array_equal(paths_a, paths_b)


def test_no_level_anchor_equals_legacy_config(synthetic):
    """``Ablation(level_anchor=False)`` ist der Legacy-Fit, nicht nur ein Schalter."""
    cfg, series, origin = (
        synthetic["cfg"],
        synthetic["series"],
        synthetic["origin"],
    )
    legacy_cfg = replace(cfg, level_anchor="legacy")
    plan = Ablation(level_anchor=False)
    legacy = fit(series, origin, legacy_cfg)
    ablated = fit(series, origin, cfg, ablation=plan)
    assert legacy["market_drift"]["level_anchor"] == "legacy"
    assert ablated["market_drift"]["level_anchor"] == "legacy"
    assert "level_drift_sigma_eur" not in ablated["market_drift"]
    assert "level_drift_sigma_eur" not in legacy["market_drift"]
    np.testing.assert_array_equal(legacy["profile_blocks"], ablated["profile_blocks"])
    np.testing.assert_array_equal(legacy["residual_blocks"], ablated["residual_blocks"])
    forecast_a, paths_a = predict(
        legacy,
        hours=24,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
    )
    forecast_b, paths_b = predict(
        ablated,
        hours=24,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
        ablation=plan,
    )
    assert forecast_a.equals(forecast_b)
    np.testing.assert_array_equal(paths_a, paths_b)


def test_drift_floor_is_the_documented_pruefhinweis():
    """MAD 0 bei bewegter Reihe: Boden hebt auf 0,4 ct/L, ``floor_active`` sagt es."""
    cfg = Config()
    index = pd.date_range(
        "2026-09-01 00:00", periods=288, freq="5min", tz="Europe/Berlin"
    )
    trace = np.zeros(len(index))
    # Ein einzelner Niveausprung: fast alle Sechs-Stunden-Paare sind 0, die MAD
    # damit 0 — der Boden ist die einzige Quelle einer Streuung.
    trace[150:] = 0.05
    default = level_drift_sigma(trace, index, cfg)
    assert default["raw_eur"] == 0.0
    assert default["sigma_eur"] == LEVEL_DRIFT_SIGMA_MIN_EUR
    assert default["floor_active"] is True
    assert default["clipped"] is True
    without_floor = level_drift_sigma(trace, index, cfg, floor_eur=0.0)
    assert without_floor["raw_eur"] == 0.0
    assert without_floor["sigma_eur"] == 0.0
    assert without_floor["floor_active"] is False
    assert without_floor["floor_eur"] == 0.0


def test_components_switch_only_their_own_part(synthetic):
    cfg, series, origin = (
        synthetic["cfg"],
        synthetic["series"],
        synthetic["origin"],
    )
    model = fit(series, origin, cfg)
    baseline_diag: dict = {}
    _, baseline = predict(
        model,
        hours=24,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
        diagnostics=baseline_diag,
    )
    assert baseline_diag["draw_components"]["block_residuals"]["applied"] is True
    assert baseline_diag["draw_components"]["level_offsets"]["applied"] is True
    assert baseline_diag["level_drift"]["enabled"] is True
    assert baseline_diag["level_stages"]["point_projected"] is not None

    cases = {
        "no_level_offsets": Ablation(level_offsets=False),
        "no_block_residuals": Ablation(block_residuals=False),
        "no_adaptive_drift": Ablation(adaptive_drift=False),
        "point_only": Ablation(
            level_offsets=False, block_residuals=False, adaptive_drift=False
        ),
    }
    results = {}
    for name, plan in cases.items():
        diagnostics: dict = {}
        _, paths = predict(
            model,
            hours=24,
            kind="profile_ar2",
            day_pair=True,
            shared_draws=True,
            return_paths=True,
            diagnostics=diagnostics,
            ablation=plan,
        )
        results[name] = (paths, diagnostics)

    assert (
        results["no_level_offsets"][1]["draw_components"]["level_offsets"]["applied"]
        is False
    )
    assert (
        results["no_block_residuals"][1]["draw_components"]["block_residuals"][
            "applied"
        ]
        is False
    )
    assert results["no_adaptive_drift"][1]["level_drift"]["applied"] is False
    # Für einen 1-h-Horizont ist das Niveau bereits am Cutoff gemessen:
    # ``level_offsets`` skaliert mit ``_level_drift_scale`` und wirkt dort
    # noch nicht (ohne Rückwirkung einer 12-Uhr-Projektion aus späteren h).
    _, base_1h = predict(
        model,
        hours=1,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
    )
    _, no_off_1h = predict(
        model,
        hours=1,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
        ablation=Ablation(level_offsets=False),
    )
    _, no_blk_1h = predict(
        model,
        hours=1,
        kind="profile_ar2",
        day_pair=True,
        shared_draws=True,
        return_paths=True,
        ablation=Ablation(block_residuals=False),
    )
    np.testing.assert_allclose(no_off_1h, base_1h, rtol=0, atol=1e-12, equal_nan=True)
    np.testing.assert_allclose(no_blk_1h, base_1h, rtol=0, atol=1e-12, equal_nan=True)
    # Die Offsets bleiben ein gezogener Baustein: ohne sie ist dieselbe
    # Ziehung ab +6 h enger, der Punktpfad selbst aber unverändert.
    assert np.nanstd(results["no_level_offsets"][0][:, 72]) < np.nanstd(baseline[:, 72])
    assert np.nanstd(results["no_adaptive_drift"][0][:, 72]) < np.nanstd(
        baseline[:, 72]
    )
    # Ohne Residuen, Offsets und Drift bleiben nur die Punktpfade; die
    # Abweichung ist reines Float-Rauschen der Addition.
    point_only = results["point_only"][0]
    assert np.nanstd(point_only[:, 72]) < 1e-12
    # Alle Draws tragen denselben Punktpfad. Die 12-Uhr-Projektion der Pfade
    # kann ihn um Bruchteile eines Cents verschieben (dokumentiert); deshalb
    # wird die Lage verglichen, nicht Bitgleichheit.
    point = baseline_diag["level_stages"]["point"]
    np.testing.assert_allclose(point_only[0], point, rtol=0, atol=5e-4, equal_nan=True)


def test_ablation_moves_the_event_probability(synthetic):
    """Ein Schalter muss die Fenster-P ändern können — sonst misst er nichts."""
    cfg, series, origin = (
        synthetic["cfg"],
        synthetic["series"],
        synthetic["origin"],
    )
    model = fit(series, origin, cfg)
    anchor = float(
        predict(model, hours=24, kind="profile_ar2", day_pair=True, shared_draws=True)[
            "q50"
        ].iloc[0]
    )
    probabilities = {}
    for name, plan in (
        ("baseline", Ablation()),
        ("no_level_offsets", Ablation(level_offsets=False)),
        ("no_adaptive_drift", Ablation(adaptive_drift=False)),
        (
            "point_only",
            Ablation(level_offsets=False, block_residuals=False, adaptive_drift=False),
        ),
    ):
        forecast, paths = predict(
            model,
            hours=24,
            kind="profile_ar2",
            day_pair=True,
            shared_draws=True,
            return_paths=True,
            ablation=plan,
        )
        starts, minima = sliding_block_minima(
            forecast.index, paths[:500], "Europe/Berlin"
        )
        position = next(i for i, start in enumerate(starts) if start == starts[3])
        probabilities[name] = action_p_better(
            minima[:, position][:, None].tolist(), 0, anchor, "wait"
        )
    assert all(value is not None for value in probabilities.values())
    assert probabilities["point_only"] in (0.0, 1.0)
    assert len(set(probabilities.values())) > 1


# ---------------------------------------------------------------------------
# Werkzeug: Parität, Ablation, eingefrorene Fallliste
# ---------------------------------------------------------------------------


def _replay_fixture(tmp_path: Path):
    """Export, Store und Engine-Config für einen Werkzeuglauf."""
    frame = _frame()
    cfg = Config(
        train_days=28, min_train_days=21, min_slot_days=3, bootstrap_samples=100
    )
    history = tmp_path / "prices.csv.gz"
    frame.to_csv(history, index=False)
    config = tmp_path / "config.json"
    config.write_text(json.dumps(asdict(cfg)))
    origin = pd.Timestamp("2026-07-01T06:00:00Z")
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
        "calibration_mode": "raw",
        "decision_contract": "decision-v2-sliding-60m",
        "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default+"
        "level_anchor=adaptive+level_offsets=step_adjusted",
        "regime_ref": "2026-07-01T00:00",
    }
    entries = []
    for index, (action, offset_hours) in enumerate((("wait", 4), ("refuel_now", 6))):
        start = origin + pd.Timedelta(hours=offset_hours)
        end = start + pd.Timedelta(minutes=115)
        realized = window_minimum(observations, start, end)
        outcome, _ = event_outcome(action, price_now, realized)
        entries.append(
            {
                "id": f"replay-{index}",
                "source": "replay",
                "fuel": "e10",
                "replay_origin": origin.isoformat(),
                "settlement_contract": "decision-event-v4",
                "outcome": outcome,
                "p_emit": round(price_now, 3),
                "p_realized": round(realized, 3),
                "gate_context": context,
                "snapshot": {
                    "id": f"snapshot-{index}",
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


def _run(arguments: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOL), *arguments],
        text=True,
        capture_output=True,
        cwd=ROOT,
    )


def test_replay_tool_reproduces_the_stored_probability(tmp_path):
    """Zweiter Lauf mit der rekonstruierten P als gespeicherter P.

    Das ist eine **Selbstkonsistenz**-Prüfung: Anker, Fenster, Aktion,
    Ziehung und Abrechnung müssen denselben Wert ergeben, wenn derselbe
    Rechenweg ihn als gespeichert vorfindet. Sie belegt nicht, dass das
    historische P aus denselben Eingaben entstand — dafür fehlen die
    point-in-time-Metadaten (``missing_metadata``).
    """
    history, store, config = _replay_fixture(tmp_path)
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
        "--variant",
        "baseline",
    ]
    first = _run(arguments)
    assert first.returncode == 0, first.stderr
    reconstructed = [
        case["after"]["variants"]["baseline"]["p"]
        for case in json.loads(first.stdout)["cases"]
    ]
    assert all(value is not None for value in reconstructed)

    payload = json.loads(store.read_text())
    for entry, value in zip(
        payload["replay"]["settlements"], reconstructed, strict=True
    ):
        entry["snapshot"]["p_correct"] = value
    store.write_text(json.dumps(payload))

    second = _run(arguments)
    assert second.returncode == 0, second.stderr
    report = json.loads(second.stdout)
    assert report["paired_n"] == 2
    assert report["parity"]["p_matches_stored_1e4_n"] == 2
    assert report["parity"]["y_matches_raw_n"] == 2


def test_replay_tool_reports_parity_and_ablations(tmp_path):
    history, store, config = _replay_fixture(tmp_path)
    variants = [
        "--variant",
        "baseline",
        "--variant",
        "no_level_anchor",
        "--variant",
        "no_level_offsets",
        "--variant",
        "no_block_residuals",
        "--variant",
        "no_adaptive_drift",
        "--variant",
        "no_drift_floor",
        "--variant",
        "point_only",
    ]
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
            *variants,
        ]
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["cohort_n"] == report["selected_n"] == 2
    assert report["paired_n"] == 2
    assert report["provenance"]["after"]["support"]["ablation"] is True

    parity = report["parity"]
    assert parity["anchor_sources"] == {"snapshot_price_now": 2}
    # ``y`` stammt aus derselben Abrechnungsregel und ist auf beiden
    # Wahrheiten reproduzierbar.
    assert parity["y_matches_raw_n"] == 2
    assert parity["y_matches_grid_n"] == 2
    # Der Produktionsblock ist auffindbar; die Fensterscheibe stimmt mit dem
    # veröffentlichten Blockminimum überein.
    assert parity["production_kinds"] == {"whole_block": 2}
    assert parity["slice_matches_production_n"] == 2
    assert parity["slice_suffix_source_n"] == 0

    baseline = report["ablations"]["baseline"]["groups"]
    assert baseline["all"]["n"] == 2
    assert baseline["wait"]["n"] == 1
    # Der Paarbericht stratifiziert die unveränderten gespeicherten Fälle nach
    # lokaler Emissionszeit und Resthorizont. Der 1/6-h-Schnitt entspricht der
    # dokumentierten Aktivierung/Sättigung des Driftbausteins, nicht einer
    # nachträglich aus diesen Testdaten gewählten Schwelle.
    morning = report["groups"]["emitted_local_06_11"]
    assert morning["n"] == 2
    timing = morning["case_structure"]["timing"]
    assert timing["emitted_local_06_11_n"] == 2
    assert timing["emitted_local_hour"]["q50"] == pytest.approx(8.0)
    assert report["groups"]["rest_horizon_1_6h"]["n"] == 1
    assert report["groups"]["rest_horizon_6_12h"]["n"] == 1
    # Ranking follows point-q50 while P comes from path minima. Both values
    # must therefore be present separately on the fixed baseline case; this is
    # diagnostic metadata only and cannot alter P, policy or the frozen list.
    first_case = report["cases"][0]["after"]
    assert first_case["timing"]["window_covered_minutes"] == pytest.approx(120.0)
    spread = first_case["variants"]["baseline"]["q50_vs_path_minimum"]
    assert spread["q50_points_n"] == 24
    assert spread["rank_q50_median_minus_path_minimum_median_ct"] is not None
    assert morning["case_structure"]["q50_vs_path_minimum"]["after"]["available_n"] == 2
    # ``delta_p`` vergleicht die beiden Quellbäumen und ist bei identischen
    # Bäumen 0. Der Ablationsbefund steht in ``delta_vs_baseline``: Der
    # Niveau-Anker bewegt die Fenster-P auf beiden Fällen.
    tree_deltas = {
        name: report["ablations"][name]["groups"]["all"]["delta_p"]["n_nonzero"]
        for name in report["variants"]
        if name != "baseline"
    }
    assert set(tree_deltas.values()) == {0}
    moved = report["ablations"]["no_level_anchor"]["groups"]["all"]
    assert moved["delta_vs_baseline"]["after"]["n_nonzero"] == 2
    assert moved["delta_vs_baseline"]["after"]["n"] == 2
    assert moved["share_wait_changed_n"] == 0  # gleiche Quelle, gleiche Scheibe
    assert all(
        name in report["groups_diagnostics"]["after"][key]["variants"]
        for key in report["groups_diagnostics"]["after"]
        for name in report["variants"]
    )
    # Die Instrumentierung steht je Gruppe: Punktpfad vor/nach Niveau,
    # Offsets und Residuen als Messwerte, Drift mit roh/Boden/angewandt.
    group = next(iter(report["groups_diagnostics"]["after"].values()))
    fit_block = group["variants"]["baseline"]["fit"]
    assert fit_block["level_stages"]["point_projected"]["q50"] is not None
    assert fit_block["level_shift"]["anchor"]["n"] > 0
    assert fit_block["residual_blocks"]["quantiles_eur"]["n"] > 0
    assert "floor_eur" in fit_block["level_drift"]
    for row in report["cases"]:
        assert row["after"]["missing_metadata"]
        assert isinstance(row["after"]["params"]["fit_config"], dict)
        assert row["after"]["last_available_poll"] is not None


def test_replay_tool_accepts_read_only_in_memory_history_and_config(tmp_path):
    """The NAS GUI bridge needs no copied config/history file to score cases."""
    history, store, config = _replay_fixture(tmp_path)
    module = _tool_module()
    config_values = json.loads(config.read_text())
    frame = pd.read_csv(history)
    args = SimpleNamespace(
        history=history,
        history_frame=frame,
        history_provenance={"source": "test_in_memory"},
        store=store,
        config=None,
        config_values=config_values,
        station=["station-1"],
        regime_ref="auto",
        calibration=None,
        calibration_mode="raw",
        variant=["baseline", "no_level_offsets"],
    )

    report = module.score_cases(args, ROOT)

    assert report["selected_n"] == 2
    assert report["provenance"]["history"] == {"source": "test_in_memory"}
    assert report["cases"][0]["variants"]["baseline"]["p"] is not None


def test_replay_tool_freezes_and_verifies_case_list(tmp_path):
    history, store, config = _replay_fixture(tmp_path)
    frozen = tmp_path / "frozen.json"
    arguments = [
        "--history",
        str(history),
        "--store",
        str(store),
        "--config",
        str(config),
        "--source",
        str(ROOT),
        "--station",
        "station-1",
        "--freeze",
        str(frozen),
    ]
    first = _run(arguments)
    assert first.returncode == 0, first.stderr
    payload = json.loads(frozen.read_text())
    assert payload["n"] == 2
    assert payload["bins"]["80-100"] == 1  # anhand des gespeicherten P, nicht des neuen
    assert payload["provenance"]["support"]["ablation"] is True
    assert payload["cases"][0]["stored_bin"] in payload["bins"]
    # Der Cutoff gehört zur eingefrorenen Identität: Ohne ihn könnte sich ein
    # Fall still in eine andere Resthorizont-Gruppe bewegen.
    assert payload["schema_version"] == 2
    assert payload["cases"][0]["cutoff"] == "2026-07-01T06:00:00+00:00"

    verified = _run([*arguments[:-2], "--frozen", str(frozen)])
    assert verified.returncode == 0, verified.stderr
    check = json.loads(verified.stdout)["frozen_check"]
    assert check["ok"] is True
    assert check["n_expected"] == check["n_current"] == 2


def test_replay_tool_rejects_changed_case_list(tmp_path):
    history, store, config = _replay_fixture(tmp_path)
    frozen = tmp_path / "frozen.json"
    assert (
        _run(
            [
                "--history",
                str(history),
                "--store",
                str(store),
                "--config",
                str(config),
                "--source",
                str(ROOT),
                "--station",
                "station-1",
                "--freeze",
                str(frozen),
            ]
        ).returncode
        == 0
    )
    payload = json.loads(frozen.read_text())
    payload["cases"][0]["stored_p"] = 0.42
    frozen.write_text(json.dumps(payload))
    changed = _run(
        [
            "--history",
            str(history),
            "--store",
            str(store),
            "--config",
            str(config),
            "--source",
            str(ROOT),
            "--station",
            "station-1",
            "--frozen",
            str(frozen),
        ]
    )
    assert changed.returncode != 0
    assert "Fallliste" in changed.stderr
    check = json.loads(changed.stdout)["frozen_check"]
    assert check["ok"] is False
    assert check["frozen_self_consistent"] is False
    assert (
        check["missing"]
        and check["expected_recomputed_sha256"] != check["expected_sha256"]
    )


# ---------------------------------------------------------------------------
# Reine Werkzeugfunktionen
# ---------------------------------------------------------------------------


def _tool_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("station_replay_tool", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_production_selection_uses_the_calendar_block():
    """Die Zuordnung folgt ``app/decide.py``, nicht der reinen Geometrie."""
    module = _tool_module()
    from engine.timeblocks import block_key_utc

    starts = pd.date_range("2026-09-05T06:00:00Z", periods=20, freq="1h").to_list()
    index = pd.date_range("2026-09-05T06:00:00Z", periods=288, freq="5min")
    start = pd.Timestamp("2026-09-05T06:00:00Z")
    end = start + pd.Timedelta(minutes=115)

    def select(begin, finish, published=None):
        return module.production_selection(
            starts if published is None else published,
            index,
            begin,
            finish,
            5,
            block_key=block_key_utc,
            timezone="Europe/Berlin",
        )

    _, kind, block_start, block_end = select(start, end)
    assert kind == "whole_block"
    assert block_start == start
    assert block_end == end
    # Angeschnitten und am Blockende: Ursprungsblock → Suffix-Artefakt.
    _, kind, _, _ = select(start + pd.Timedelta(minutes=20), end)
    assert kind == "origin_suffix"
    # Derselbe Schnitt in einem späteren Block hat kein Suffix-Artefakt.
    later = start + pd.Timedelta(hours=2)
    _, kind, _, _ = select(
        later + pd.Timedelta(minutes=20), later + pd.Timedelta(minutes=115)
    )
    assert kind == "cut_block"
    # Vom ``latest_by`` gekürzt: die Produktion hat dafür keine Verteilungs-P.
    _, kind, _, _ = select(
        start + pd.Timedelta(minutes=20), end - pd.Timedelta(hours=1)
    )
    assert kind == "cut_block"
    # Kalenderblock, den der Lauf nie veröffentlicht hat.
    _, kind, _, _ = select(start - pd.Timedelta(hours=2), end - pd.Timedelta(hours=2))
    assert kind == "no_block"
    # Ohne Blockidentität (Altbaum) wird nichts behauptet.
    none = module.production_selection(starts, index, start, end, 5)
    assert none[1] == "no_block"


def test_quantile_keys_are_stable():
    module = _tool_module()
    assert module.quantile_key(0.025) == "q2_5"
    assert module.quantile_key(0.1) == "q10"
    assert module.quantile_key(0.975) == "q97_5"


def test_replay_tool_uses_saved_p_for_mid_reliability_strata():
    """A reconstruction must not move a case out of the 30–70 % diagnosis."""
    module = _tool_module()
    row = {
        "action": "refuel_now",
        "stored_p": 0.64,
        "after": {
            "timing": {
                "available": True,
                "emission_daypart": "06_11",
                "emission_to_window_start_hours": 6.0,
            }
        },
    }
    assert module.case_groups(row) == [
        "all",
        "refuel_now",
        "stored_p_60_70",
        "emitted_local_06_11",
        "rest_horizon_6_12h",
    ]
