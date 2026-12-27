"""Read-only component-ablation launch: no replay job, lock or runtime output."""

from __future__ import annotations

import dataclasses
import http.client
import json
import threading
import time
from pathlib import Path

import pandas as pd

from app.causal_diagnose import CausalDiagnosis, _compact
from app.config import Settings
from app.data import LiveData
from app.decision_event import event_outcome, window_minimum
from app.replay import synthetic_holdout
from app.server import make_server


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=tmp_path / "polling.json",
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
        static=tmp_path / "static",
    )


def test_missing_inputs_are_named_without_creating_a_runtime_directory(tmp_path):
    settings = _settings(tmp_path)
    assert not settings.runtime.exists()

    diagnosis = CausalDiagnosis(settings)
    status = diagnosis.start()

    assert status["status"] == "unavailable"
    assert status["read_only"] is True
    assert status["writes_runtime"] is False
    assert status["error_code"] == "replay_inputs_unavailable"
    assert status["inputs"]["missing_inputs"] == [
        "gespeicherte Replay-Evidenz",
        "gespeicherte Replay-Historie",
    ]
    assert not settings.runtime.exists()


def test_component_worker_uses_saved_inputs_and_never_mutates_them(tmp_path):
    """The actual spawned path is low-priority/in-memory, not a replay backfill."""
    settings = _settings(tmp_path)
    frame = synthetic_holdout(days=45, stations=1, seed=42, start="2026-06-01")
    history = settings.runtime / "replay" / "history_e10.csv.gz"
    history.parent.mkdir(parents=True)
    frame.to_csv(history, index=False, compression="gzip")
    origin = pd.Timestamp("2026-07-10T06:00:00Z")
    station = str(frame.station_id.iloc[0])
    known = frame.copy()
    known["timestamp"] = pd.to_datetime(known.timestamp, utc=True)
    price_now = float(known.loc[known.timestamp <= origin, "price"].iloc[-1])
    observations = [
        (row.timestamp.to_pydatetime(), float(row.price), True)
        for row in known.itertuples()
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
    for index, action in enumerate(("wait", "refuel_now")):
        start = origin + pd.Timedelta(hours=4 + index * 2)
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
                "p_emit": price_now,
                "p_realized": realized,
                "gate_context": context,
                "snapshot": {
                    "id": f"snapshot-{index}",
                    "source": "replay",
                    "station_id": station,
                    "fuel": "e10",
                    "action": action,
                    "p_correct": 0.5,
                    "p_source": "verteilung",
                    "price_now": price_now,
                    "emitted_at": origin.isoformat(),
                    "window_start": start.isoformat(),
                    "window_end": end.isoformat(),
                    "gate_context": context,
                },
            }
        )
    store = settings.runtime / "feedback" / "store.json"
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"replay": {"settlements": entries}}), encoding="utf-8")
    before = {path: path.read_bytes() for path in (store, history)}

    diagnosis = CausalDiagnosis(settings)
    status = diagnosis.start()
    deadline = time.monotonic() + 45
    while status["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.1)
        status = diagnosis.status()

    assert status["status"] == "complete", status
    assert status["result"]["run_kind"] == "same_source_paired_component_ablation"
    assert status["result"]["selected_n"] == status["result"]["paired_n"] == 2
    assert {path: path.read_bytes() for path in (store, history)} == before
    assert not (settings.runtime / "jobs").exists()


def test_compact_result_exposes_aggregates_not_cases_or_prices():
    report = {
        "selected_n": 3,
        "paired_n": 3,
        "coverage": {"all": {"selected_n": 3, "unpaired_n": 0}},
        "parity": {"p_matches_stored_1e4_n": 3},
        "pair": {"code_identical": True, "p_changed_n": 0},
        "groups": {"all": {"after": {"brier": 0.18}}},
        "ablations": {
            "baseline": {"groups": {"all": {"after": {"brier": 0.18}}}},
            "no_level_offsets": {"groups": {"all": {"after": {"brier": 0.16}}}},
        },
        "cases": [
            {
                "station": "private-station",
                "anchor": 1.789,
                "raw_price": 1.777,
            }
        ],
    }

    compact = _compact(report)
    text = json.dumps(compact)

    assert compact["run_kind"] == "same_source_paired_component_ablation"
    assert compact["read_only"] is True
    assert compact["paired_n"] == 3
    assert compact["ablations"]["no_level_offsets"]["all"]["after"]["brier"] == 0.16
    assert "private-station" not in text
    assert "raw_price" not in text
    assert "1.789" not in text


def test_cause_endpoint_keeps_read_token_and_returns_missing_inputs_read_only(tmp_path):
    settings = dataclasses.replace(_settings(tmp_path), read_token="cause-secret")
    live = LiveData(settings, query=lambda *_args: iter(()))
    server = make_server(settings, "127.0.0.1", 0, live)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=10
        )
        connection.request("POST", "/api/lab/diagnose/causes", body="{}")
        denied = connection.getresponse()
        denied_payload = json.loads(denied.read())
        connection.close()

        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=10
        )
        connection.request(
            "POST",
            "/api/lab/diagnose/causes",
            body="{}",
            headers={
                "Authorization": "Bearer cause-secret",
                "Content-Type": "application/json",
            },
        )
        granted = connection.getresponse()
        granted_payload = json.loads(granted.read())
        connection.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)

    assert denied.status == 401
    assert denied_payload == {"error_code": "unauthorized"}
    assert granted.status == 200
    assert granted_payload["status"] == "unavailable"
    assert granted_payload["read_only"] is True
    assert granted_payload["writes_runtime"] is False
    assert not settings.runtime.exists()
