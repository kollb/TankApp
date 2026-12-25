"""AP 0: Read-only Reliability-Diagnose (``data-tools/diagnose_reliability.py``).

Abnahme: Das Skript liest nur ``runtime/feedback/store.json`` und die
Veröffentlichung, zählt Live- und Replay-Evidenz der geforderten Kohorte,
bildet die P-Bins mit Bias/Brier und die Uhrzeit/Aktion-Tabelle, nennt die
Extremfälle und rechnet die 12-Uhr-Regel aus einem History-Export neu. Es
schreibt nichts in ``runtime/`` (kein ``load_store`` mit Quarantäne-Pfad).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "tankapp_diagnose_reliability", ROOT / "data-tools/diagnose_reliability.py"
)
drl = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = drl
_spec.loader.exec_module(drl)

CTX = {
    "fuel": "e10",
    "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=default",
    "calibration_mode": "raw",
    "decision_contract": "decision-v2-sliding-60m",
    "regime_ref": None,
}


def _snapshot(snapshot_id, *, action, p, hour, source="live", station="st-1"):
    return {
        "id": snapshot_id,
        "source": source,
        "emitted_at": f"2026-07-01T{hour:02d}:00:00+00:00",
        "action": action,
        "station_id": station,
        "fuel": "e10",
        "price_now": 1.80,
        "window_start": f"2026-07-01T{hour + 1:02d}:00:00+00:00",
        "window_end": f"2026-07-01T{hour + 2:02d}:00:00+00:00",
        "p_correct": p,
        "p_source": "verteilung",
        "gate_context": dict(CTX),
    }


def _settlement(snapshot_id, *, outcome, realized=1.75, source="live"):
    entry = {
        "snapshot_id": snapshot_id,
        "outcome": outcome,
        "p_emit": 1.80,
        "p_realized": realized,
        "void_reason": None,
        "settled_at": "2026-07-02T00:00:00+00:00",
    }
    return entry


def _store():
    snapshots = [
        _snapshot("s-wait-high", action="wait", p=0.93, hour=12),
        _snapshot("s-wait-low", action="wait", p=0.36, hour=8),
        _snapshot("s-now", action="refuel_now", p=0.36, hour=13),
        _snapshot("s-else", action="refuel_elsewhere", p=0.90, hour=17),
    ]
    settlements = [
        _settlement("s-wait-high", outcome="win"),
        _settlement("s-wait-low", outcome="loss", realized=1.79),
        _settlement("s-now", outcome="loss", realized=1.79),
        _settlement("s-else", outcome="win", realized=1.70),
    ]
    replay = {
        "settlements": [
            {
                "id": "replay-1",
                "source": "replay",
                "settlement_contract": "decision-event-v4",
                "decided_at": "2026-07-01T08:00:00+00:00",
                "outcome": "loss",
                "p_emit": 1.80,
                "p_realized": 1.85,
                "gate_context": dict(CTX),
                "snapshot": _snapshot(
                    "s-replay", action="wait", p=0.95, hour=8, source="replay"
                ),
            }
        ]
    }
    return {
        "schema_version": 8,
        "episodes": [{"id": "ep", "snapshots": snapshots}],
        "settlements": settlements,
        "replay": replay,
        "fills": [],
        "audit": [],
    }


def _write_store(tmp_path: Path, store: dict) -> Path:
    runtime = tmp_path / "runtime"
    (runtime / "feedback").mkdir(parents=True)
    (runtime / "feedback" / "store.json").write_text(json.dumps(store))
    return runtime


def test_collect_rows_counts_live_and_replay_of_the_cohort(tmp_path):
    runtime = _write_store(tmp_path, _store())
    store = drl.load_store(runtime)
    rows = drl.collect_rows(
        store,
        fuel="e10",
        calibration_mode="raw",
        decision_contract="decision-v2-sliding-60m",
        model_contract=CTX["model_contract"],
        regime_ref=None,
    )
    assert len(rows) == 4
    assert {row["source"] for row in rows} == {"live", "replay"}
    # Fremde Kohorte wird nicht mitgezählt.
    foreign = _store()
    foreign["episodes"][0]["snapshots"][0]["gate_context"]["fuel"] = "diesel"
    runtime2 = _write_store(tmp_path / "foreign", foreign)
    rows2 = drl.collect_rows(
        drl.load_store(runtime2),
        fuel="e10",
        calibration_mode="raw",
        decision_contract="decision-v2-sliding-60m",
        model_contract=CTX["model_contract"],
        regime_ref=None,
    )
    assert len(rows2) == 3


def test_summarize_bins_bias_and_details():
    rows = drl.collect_rows(
        _store(),
        fuel="e10",
        calibration_mode="raw",
        decision_contract="decision-v2-sliding-60m",
        model_contract=CTX["model_contract"],
        regime_ref=None,
    )
    summary = drl.summarize(rows)
    assert summary["n"] == 4
    wait = {cell["bin"]: cell for cell in summary["table1"]["wait"]}
    assert wait["80–100 %"]["n"] == 2  # live 0.93 + replay 0.95
    assert wait["80–100 %"]["mean_p"] == pytest.approx(0.94)
    assert wait["80–100 %"]["bias"] == pytest.approx(0.5 - 0.94)
    assert wait["80–100 %"]["brier"] == pytest.approx(
        ((0.93 - 1.0) ** 2 + (0.95 - 0.0) ** 2) / 2
    )
    assert wait["20–40 %"]["n"] == 1
    now = {cell["bin"]: cell for cell in summary["table1"]["refuel_now"]}
    assert now["20–40 %"]["n"] == 1
    assert now["20–40 %"]["share_y0"] == 1.0
    # Detailauszug: der 20–40 %-Fall ist komplett, dazu der teuerste 80–100 %.
    actions = [row["action"] for row in summary["details"]]
    assert "wait" in actions and "refuel_now" in actions
    worst = summary["details"][0]
    assert worst["p"] == pytest.approx(0.95)
    assert worst["delta_ct"] == pytest.approx(5.0)


def test_history_regime_jumps_outside_noon(tmp_path):
    """Ein Anstieg um 10:00 zählt, um 12:00 nicht (12-Uhr-Regel)."""
    index = pd.date_range("2026-07-01", periods=96, freq="15min", tz="Europe/Berlin")
    price = [1.70] * len(index)
    # 10:00 um 2 ct höher (Verstoß), 12:00 um 2 ct höher (erlaubt).
    price[40] = 1.72
    price[48] = 1.74
    frame = pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "station_id": "st-1",
            "city": "Stadt",
            "fuel": "E10",
            "price": price,
            "status": "open",
        }
    )
    path = tmp_path / "history.csv"
    frame.to_csv(path, index=False)
    rows = drl.regime_from_history(path, fuel="e10", days=14)
    assert len(rows) == 1
    assert rows[0]["delta_ct"] == pytest.approx(2.0)
    assert rows[0]["time"] == "10:00"


def test_main_is_read_only_and_prints_tables(tmp_path, capsys):
    runtime = _write_store(tmp_path, _store())
    rc = drl.main(
        ["--runtime", str(runtime), "--model-contract", CTX["model_contract"]]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "Tabelle 1" in out
    assert "Tabelle 2" in out
    assert "Tabelle 3" in out
    assert "Tabelle 4" in out
    # Nichts in runtime/ angelegt (keine Quarantäne, kein Protokoll).
    assert sorted(path.name for path in (runtime / "feedback").iterdir()) == [
        "store.json"
    ]


def test_main_missing_store_returns_error(tmp_path, capsys):
    rc = drl.main(
        ["--runtime", str(tmp_path), "--model-contract", CTX["model_contract"]]
    )
    assert rc == 2
    assert "kein Feedback-Store" in capsys.readouterr().out


def _rows(store):
    return drl.collect_rows(
        store,
        fuel="e10",
        calibration_mode="raw",
        decision_contract="decision-v2-sliding-60m",
        model_contract=CTX["model_contract"],
        regime_ref=None,
    )


def test_collect_rows_requires_each_contract_field_and_excludes_elsewhere():
    rows = _rows(_store())
    assert len(rows) == 4
    assert {row["action"] for row in rows} == {"wait", "refuel_now"}
    assert all(row["action"] != "refuel_elsewhere" for row in rows)

    for field, value in (
        ("fuel", "diesel"),
        ("model_contract", "another-model"),
        ("calibration_mode", "pit_24h"),
        ("decision_contract", "decision-v1"),
        ("regime_ref", "2026-01-01T00:00"),
    ):
        changed = _store()
        changed["episodes"][0]["snapshots"][0]["gate_context"][field] = value
        assert all(row["snapshot_id"] != "s-wait-high" for row in _rows(changed)), field


def test_replay_snapshot_in_episodes_is_not_live_and_replay_is_deduplicated():
    store = _store()
    replay_snapshot = _snapshot(
        "s-replay", action="wait", p=0.95, hour=8, source="replay"
    )
    store["episodes"][0]["snapshots"].append(replay_snapshot)
    store["settlements"].append(_settlement("s-replay", outcome="win"))
    store["replay"]["settlements"].append(dict(store["replay"]["settlements"][0]))
    rows = _rows(store)
    assert len(rows) == 4
    assert [row["source"] for row in rows].count("replay") == 1
    assert not any(
        row["source"] == "live" and row["snapshot_id"] == "s-replay" for row in rows
    )


def test_same_snapshot_is_not_counted_twice_across_live_and_replay():
    store = _store()
    snapshot = _snapshot("shared", action="wait", p=0.80, hour=9)
    store["episodes"][0]["snapshots"] = [snapshot]
    store["settlements"] = [_settlement("shared", outcome="win")]
    replay_snapshot = {**snapshot, "source": "replay"}
    store["replay"]["settlements"] = [
        {
            "id": "replay-shared",
            "source": "replay",
            "settlement_contract": "decision-event-v4",
            "snapshot": replay_snapshot,
            "gate_context": dict(CTX),
            "outcome": "loss",
            "p_emit": 1.80,
            "p_realized": 1.85,
        }
    ]
    rows = _rows(store)
    assert len(rows) == 1
    assert rows[0]["source"] == "live"
    assert rows[0]["outcome"] == 1.0

    # Eine andere Snapshot-ID ist kein Beweis für dieselbe Entscheidung;
    # solche historischen Fälle bleiben sichtbar.
    store["replay"]["settlements"][0]["snapshot"]["id"] = "other-replay"
    assert len(_rows(store)) == 2


def test_split_publication_reads_forecast_parts(tmp_path):
    engine = tmp_path / "runtime" / "engine"
    part = engine / "forecasts" / "generations" / "g1" / "station.e10.json"
    part.parent.mkdir(parents=True)
    forecast = {
        "station_id": "st-1",
        "fuel": "E10",
        "law_rise_outside_noon": 2,
        "law_rise_profile": {"days_with_rise": 2, "days_observed": 14},
    }
    part.write_text(json.dumps({"forecast": forecast}))
    (engine / "current.json").write_text(
        json.dumps(
            {
                "layout": "split-forecast-files",
                "forecasts": [
                    {"station_id": "st-1", "file": str(part.relative_to(engine))}
                ],
            }
        )
    )
    rows = drl.publication_forecasts(tmp_path / "runtime")
    assert rows[0]["station_id"] == "st-1"
    assert drl.regime_from_publication(rows)[0]["days_with_rise"] == 2


def _history_frame(index, prices, statuses=None):
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "station_id": "st-1",
            "city": "Stadt",
            "fuel": "E10",
            "price": prices,
            "status": statuses or ["open"] * len(index),
        }
    )


def test_history_closed_and_stale_rows_are_barriers_not_adjacent_rises(tmp_path):
    closed_index = pd.date_range(
        "2026-07-01 09:45", periods=3, freq="15min", tz="Europe/Berlin"
    )
    closed = _history_frame(
        closed_index, [1.70, None, 1.90], ["open", "closed", "open"]
    )
    closed_path = tmp_path / "closed.csv"
    closed.to_csv(closed_path, index=False)
    assert drl.regime_from_history(closed_path, fuel="e10") == []

    stale_index = pd.DatetimeIndex(
        [
            pd.Timestamp("2026-07-01 09:00", tz="Europe/Berlin"),
            pd.Timestamp("2026-07-01 10:00", tz="Europe/Berlin"),
        ]
    )
    stale = _history_frame(stale_index, [1.70, 1.90])
    stale_path = tmp_path / "stale.csv"
    stale.to_csv(stale_path, index=False)
    assert drl.regime_from_history(stale_path, fuel="e10") == []


def test_history_uses_wall_clock_noon_on_dst_days(tmp_path):
    for day in ("2026-03-29", "2026-10-25"):
        index = pd.date_range(
            f"{day} 10:30", periods=7, freq="30min", tz="Europe/Berlin"
        )
        prices = [1.70, 1.70, 1.70, 1.72, 1.72, 1.72, 1.72]
        frame = _history_frame(index, prices)
        path = tmp_path / f"{day}.csv"
        frame.to_csv(path, index=False)
        # Das Intervall 11:30–12:00 enthält den erlaubten lokalen Mittag;
        # normalize()+12h würde an einem 23-/25-Stunden-Tag nicht dieselbe
        # Grenze liefern.
        assert drl.regime_from_history(path, fuel="e10") == [], day


def test_history_noon_availability_uses_actual_observation_times(tmp_path):
    index = pd.DatetimeIndex(
        [
            pd.Timestamp("2026-07-01 11:55", tz="Europe/Berlin"),
            pd.Timestamp("2026-07-01 12:00:02", tz="Europe/Berlin"),
        ]
    )
    frame = _history_frame(index, [1.70, 1.72])
    path = tmp_path / "availability.csv"
    frame.to_csv(path, index=False)
    # Die Meldung um 12:00:02 ist erst um 12:05 verfügbar. Entscheidend ist
    # das Poll-Intervall, das 12:00 enthält — nicht nur das Rasterintervall.
    assert drl.regime_from_history(path, fuel="e10") == []


def test_main_rejects_json_inside_runtime(tmp_path, capsys):
    runtime = _write_store(tmp_path, _store())
    store_path = runtime / "feedback" / "store.json"
    before = store_path.read_text(encoding="utf-8")
    target = runtime / "feedback" / "protocol.json"
    rc = drl.main(
        [
            "--runtime",
            str(runtime),
            "--model-contract",
            CTX["model_contract"],
            "--json",
            str(target),
        ]
    )
    assert rc == 2
    assert not target.exists()
    assert store_path.read_text(encoding="utf-8") == before
    assert "read-only" in capsys.readouterr().err


def test_main_forwards_history_engine_configuration(tmp_path, monkeypatch):
    runtime = _write_store(tmp_path, _store())
    history = tmp_path / "history.csv"
    history.write_text("timestamp,station_id,city,fuel,price\n", encoding="utf-8")
    seen = {}

    def fake_history(_path, *, fuel, days=drl.REGIME_WINDOW_DAYS, cfg):
        seen.update(fuel=fuel, days=days, cfg=cfg)
        return []

    monkeypatch.setattr(drl, "regime_from_history", fake_history)
    rc = drl.main(
        [
            "--runtime",
            str(runtime),
            "--model-contract",
            CTX["model_contract"],
            "--history-csv",
            str(history),
            "--step-minutes",
            "5",
            "--ffill-minutes",
            "0",
            "--price-law-local",
            "2026-05-01T12:00",
        ]
    )
    assert rc == 0
    assert seen["fuel"] == "e10"
    assert seen["cfg"].step_minutes == 5
    assert seen["cfg"].ffill_minutes == 0
    assert seen["cfg"].price_law_local == "2026-05-01T12:00"
