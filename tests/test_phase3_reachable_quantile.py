"""Phase 3 WP2 — erreichbares Fenster-Quantil statt ex-post-Minimum.

Gepaarter Policy-Vergleich auf identischen Pfaden: ex-post-Minimum
``min_{u∈W} P_u`` (None, klassisch) vs. 25-%-Perzentil / Median
innerhalb des 60–120-Min-Fensters. Übernommen wird nur bei
nachgewiesenem Gewinn — der Default bleibt deshalb None, bis ein
echter Backtest auf einer Veröffentlichung ihn belegt.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from engine.probabilities import (
    block_minima,
    block_quantile,
    sliding_block_minima,
    sliding_block_quantile,
)
from engine.timeblocks import (
    REACHABLE_QUANTILES,
    is_reachable_quantile,
    reachable_quantile_label,
)


def test_reachable_quantiles_are_25th_and_median():
    assert REACHABLE_QUANTILES == (0.25, 0.50)
    assert is_reachable_quantile(None)
    assert is_reachable_quantile(0.25)
    assert is_reachable_quantile(0.50)
    assert not is_reachable_quantile(0.75)
    assert "ex-post" in reachable_quantile_label(None)
    assert "25" in reachable_quantile_label(0.25)
    assert "Median" in reachable_quantile_label(0.50)


def test_block_quantile_ignores_single_point_dip():
    # Ein Pfad mit einem einzelnen 5-Min-Dip auf 1,60, sonst 1,70:
    # ex-post-Minimum sieht 1,60, das 25-%-Quantil bleibt bei ~1,70.
    paths = np.array([[1.70, 1.70, 1.60, 1.70, 1.70, 1.70]])
    ids = np.zeros(6, dtype=int)
    minima = block_minima(paths, ids)
    q25 = block_quantile(paths, ids, quantile=0.25)
    q50 = block_quantile(paths, ids, quantile=0.50)
    assert minima[0, 0] == pytest.approx(1.60)
    assert q25[0, 0] == pytest.approx(1.70)
    assert q50[0, 0] == pytest.approx(1.70)
    assert q25[0, 0] > minima[0, 0]


def test_block_quantile_keeps_broad_low():
    # Ein breites Tief (4 von 6 Punkten bei 1,62) bleibt auch im
    # 25-%-Quantil günstig — nur kurze Dips werden gefiltert.
    paths = np.array([[1.62, 1.62, 1.62, 1.62, 1.70, 1.70]])
    ids = np.zeros(6, dtype=int)
    q25 = block_quantile(paths, ids, quantile=0.25)
    assert q25[0, 0] == pytest.approx(1.62)


def test_block_quantile_nan_means_no_statement():
    paths = np.array([[np.nan, np.nan, np.nan]])
    ids = np.zeros(3, dtype=int)
    q25 = block_quantile(paths, ids, quantile=0.25)
    assert np.isnan(q25[0, 0])


def test_sliding_quantile_matches_minimum_shape():
    # Stündlich startende 2-h-Fenster: Quantil und Minimum teilen die
    # Fensteridentität, unterscheiden sich nur im Zeit-Quantil.
    index = pd.date_range("2026-01-01 00:00", periods=24, freq="5min", tz="UTC")
    rng = np.random.default_rng(5)
    paths = 1.70 + rng.normal(0, 0.002, size=(4, 24))
    paths[0, 3] = 1.60  # kurzer Dip im ersten Fenster
    starts_min, minima = sliding_block_minima(index, paths, "Europe/Berlin")
    starts_q, q25 = sliding_block_quantile(index, paths, "Europe/Berlin", quantile=0.25)
    assert list(starts_min) == list(starts_q)
    assert minima.shape == q25.shape
    assert np.all(q25 >= minima - 1e-12)


def test_decide_effective_minima_falls_back_to_minimum():
    from app.decide import _effective_draw_minima

    draws = {
        "minima": [[1.60]],
        "quantile_25": [[1.65]],
        "quantile_50": [[1.68]],
    }
    assert _effective_draw_minima(draws, None) == [[1.60]]
    assert _effective_draw_minima(draws, 0.25) == [[1.65]]
    assert _effective_draw_minima(draws, 0.50) == [[1.68]]
    # Altveröffentlichung ohne Quantil-Felder → ehrlicher Fallback.
    legacy = {"minima": [[1.60]]}
    assert _effective_draw_minima(legacy, 0.25) == [[1.60]]
    assert _effective_draw_minima(legacy, 0.50) == [[1.60]]
    assert _effective_draw_minima(None, 0.25) is None


def test_reachable_quantile_setting_default_is_minimum(monkeypatch):
    from app.config import Settings
    from app.decide import _reachable_quantile_setting

    monkeypatch.delenv("TANKAPP_REACHABLE_QUANTILE", raising=False)
    assert _reachable_quantile_setting(Settings()) is None
    assert _reachable_quantile_setting(Settings(reachable_quantile=0.25)) == 0.25
    assert _reachable_quantile_setting(Settings(reachable_quantile=0.50)) == 0.50
    # Unbekannte Werte fallen auf das Minimum zurück, nie auf ein Raten.
    assert _reachable_quantile_setting(Settings(reachable_quantile=0.75)) is None


def test_env_reachable_quantile_parsing(monkeypatch):
    from app.config import _env_reachable_quantile

    monkeypatch.setenv("TANKAPP_REACHABLE_QUANTILE", "0.25")
    assert _env_reachable_quantile() == 0.25
    monkeypatch.setenv("TANKAPP_REACHABLE_QUANTILE", "0,50")
    assert _env_reachable_quantile() == 0.50
    monkeypatch.setenv("TANKAPP_REACHABLE_QUANTILE", "none")
    assert _env_reachable_quantile() is None
    monkeypatch.setenv("TANKAPP_REACHABLE_QUANTILE", "0.75")
    assert _env_reachable_quantile() is None


@pytest.mark.parametrize("source", ["settings", "env", "params", "settings_override"])
def test_quantile_cannot_write_a_live_or_replay_ledger(monkeypatch, source):
    from types import SimpleNamespace

    from app.config import Settings
    from app.decide import evaluate_decide

    monkeypatch.delenv("TANKAPP_REACHABLE_QUANTILE", raising=False)
    settings = Settings(
        reachable_quantile=0.25 if source.startswith("settings") else None
    )
    params = {"reachable_quantile": 0.50} if source == "params" else {}
    if source == "env":
        monkeypatch.setenv("TANKAPP_REACHABLE_QUANTILE", "0.25")
    if source == "settings_override":
        params["reachable_quantile"] = None
    # Nur settings vorhanden: Der Fehler muss vor jedem I/O ausgelöst werden.
    with pytest.raises(ValueError, match="reachable_quantile_not_released"):
        evaluate_decide(SimpleNamespace(settings=settings), params)


def test_quantile_suffix_does_not_use_minimum_suffix():
    from app.decide import _draws_for_window

    draws = {
        "blocks": [{"start": "2026-01-01T01:00:00Z", "end": "2026-01-01T03:00:00Z"}],
        "minima": [[1.60]],
        "quantile_25": [[1.70]],
        "suffix_minima": {
            "block": 0,
            "starts": ["2026-01-01T01:05:00Z"],
            "minima": [[1.65]],
        },
    }
    window = {"start": "2026-01-01T01:05:00Z"}
    assert _draws_for_window(window, draws, quantile=0.25) == (
        None,
        None,
        "partial_without_suffix_artifact",
    )
    assert _draws_for_window(window, draws)[2] == "suffix_artifact"


def test_p_besser_reads_scoped_matrix_not_original_quantile():
    from app.decide import _p_besser_value

    scoped = {
        "blocks": [{"start": "2026-01-01T01:00:00Z"}],
        "minima": [[1.80], [1.80]],
        "quantile_25": [[1.60], [1.60]],
    }
    assert _p_besser_value(scoped, "2026-01-01T01:00:00Z", 1.70) == 0.0


def test_quantile_snapshots_are_not_gate_evidence():
    from app.feedback import advice_gate_rows, gate_row_from

    snapshot = {"action": "wait", "p_correct": 0.8, "p_source": "verteilung"}
    settlement = {"outcome": "win"}
    assert gate_row_from(snapshot, settlement) is not None
    for q in (0.25, 0.50):
        assert gate_row_from({**snapshot, "reachable_quantile": q}, settlement) is None
    assert (
        gate_row_from({**snapshot, "reachable_quantile": None}, settlement) is not None
    )
    live = {**snapshot, "id": "live", "reachable_quantile": 0.25}
    replay = {**snapshot, "reachable_quantile": 0.50}
    store = {
        "episodes": [{"snapshots": [live]}],
        "settlements": [{**settlement, "snapshot_id": "live"}],
        "replay": {"settlements": [{**settlement, "snapshot": replay}]},
    }
    assert advice_gate_rows(store) == []


def test_paired_policy_backtest_on_identical_paths(tmp_path):
    """Gepaarter A/B: gleiche Pfade, nur Quantil variiert (WP2)."""
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "data-tools"))
    from ab_policy_backtest import paired_policy_evaluation

    minima = [[1.65, 1.66, 1.67, 1.68, 1.69] for _ in range(6)]
    q25 = [[v + 0.005 for v in row] for row in minima]
    blocks = [{"start": f"2026-01-01T{b * 2:02d}:00:00+00:00"} for b in range(5)]
    pub = tmp_path / "pub.json"
    pub.write_text(
        json.dumps(
            {
                "forecasts": [
                    {
                        "station_id": "s1",
                        "fuel": "e10",
                        "last_price": 1.70,
                        "draws_24h": {
                            "minima": minima,
                            "quantile_25": q25,
                            "quantile_50": q25,
                            "blocks": blocks,
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = paired_policy_evaluation(pub, 0.25, None, fuel="e10", liters=40.0)
    assert result["paired"]["n_blocks"] == 5
    # Quantil-Preis liegt 0,5 ct über dem Minimum → 0,20 € weniger Ersparnis.
    assert result["paired"]["delta_saving_eur"]["mean"] == pytest.approx(-0.20)
    assert result["paired"]["delta_net_eur"]["mean"] == pytest.approx(-0.20)
    # Prognosen allein können keine Freigabe der Policy begründen.
    assert result["verdict"]["status"] == "inconclusive"
    bundle = json.loads(pub.read_text(encoding="utf-8"))
    # Split-Veröffentlichungen müssen die Stationsdatei laden, nicht nur
    # ihre Indexzeile. Der Diagnosepfad muss exakt den übergebenen Pfad lesen.
    part = tmp_path / "station.json"
    part.write_text(json.dumps({"forecast": bundle["forecasts"][0]}), encoding="utf-8")
    index = tmp_path / "index.json"
    index.write_text(
        json.dumps(
            {
                "layout": "split-forecast-files",
                "forecasts": [{"file": part.name, "station_id": "s1", "fuel": "e10"}],
            }
        ),
        encoding="utf-8",
    )
    split_result = paired_policy_evaluation(index, 0.25, None, fuel="e10", liters=40.0)
    assert split_result["paired"]["n_blocks"] == 5
    assert split_result["paired"]["delta_saving_eur"]["mean"] == pytest.approx(-0.20)
    index_bundle = json.loads(index.read_text(encoding="utf-8"))
    index_bundle["forecasts"][0]["sha256"] = "0" * 64
    index.write_text(json.dumps(index_bundle), encoding="utf-8")
    with pytest.raises(ValueError, match="beschädigte Veröffentlichung"):
        paired_policy_evaluation(index, 0.25, None, fuel="e10", liters=40.0)
    # Kein Preisanker: Keine erfundene Ersparnis berechnen.
    del bundle["forecasts"][0]["last_price"]
    pub.write_text(json.dumps(bundle), encoding="utf-8")
    missing_anchor = paired_policy_evaluation(pub, 0.25, None, fuel="e10", liters=40.0)
    assert missing_anchor["paired"]["n_blocks"] == 0
    assert missing_anchor["verdict"]["status"] == "inconclusive"
