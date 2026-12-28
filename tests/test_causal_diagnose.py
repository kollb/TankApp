"""Read-only component-ablation launch: no replay job, lock or runtime output."""

from __future__ import annotations

import dataclasses
import http.client
import json
import queue
import threading
import time
from pathlib import Path

import pandas as pd

from app import causal_diagnose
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


def test_status_exposes_group_progress_and_eta_before_the_child_finishes(tmp_path):
    class RunningProcess:
        def is_alive(self):
            return True

        def join(self, timeout=0):
            return None

    diagnosis = CausalDiagnosis(_settings(tmp_path))
    diagnosis._process = RunningProcess()
    diagnosis._queue = queue.Queue()
    diagnosis._state.update(
        status="running",
        started_monotonic=time.monotonic() - 120,
        score_started_monotonic=time.monotonic() - 90,
    )
    diagnosis._queue.put(
        {
            "kind": "progress",
            "phase": "score",
            "completed": 3,
            "total": 12,
            "message": "Modellpfade und Komponenten werden berechnet",
        }
    )

    status = diagnosis.status()

    assert status["status"] == "running"
    assert status["progress"]["completed"] == 3
    assert status["progress"]["total"] == 12
    assert status["progress"]["percent"] == 25.0
    assert status["progress"]["elapsed_seconds"] >= 120
    assert status["progress"]["estimated_remaining_seconds"] is not None
    assert "score_started_monotonic" not in status


def test_timeout_reports_the_last_visible_group_progress(tmp_path):
    class SlowProcess:
        def __init__(self):
            self.alive = True

        def is_alive(self):
            return self.alive

        def terminate(self):
            self.alive = False

        def join(self, timeout=0):
            return None

    diagnosis = CausalDiagnosis(_settings(tmp_path))
    diagnosis._process = SlowProcess()
    diagnosis._queue = queue.Queue()
    diagnosis._state.update(
        status="running",
        started_monotonic=time.monotonic() - causal_diagnose.MAX_SECONDS - 1,
        progress={
            "phase": "score",
            "message": "Modellpfade und Komponenten werden berechnet",
            "completed": 3,
            "total": 12,
        },
    )

    status = diagnosis.status()

    assert status["status"] == "failed"
    assert status["error_code"] == "causal_diagnosis_timed_out"
    assert "3 von 12 Fit-Gruppen" in status["detail"]


def test_component_worker_uses_saved_inputs_and_never_mutates_them(tmp_path):
    """The actual spawned path is low-priority/in-memory, not a replay backfill."""
    settings = dataclasses.replace(_settings(tmp_path), model_workers=2)
    frame = synthetic_holdout(days=45, stations=1, seed=42, start="2026-06-01")
    history = settings.runtime / "replay" / "history_e10.csv.gz"
    history.parent.mkdir(parents=True)
    frame.to_csv(history, index=False, compression="gzip")
    origin = pd.Timestamp("2026-07-10T06:00:00Z")
    station = str(frame.station_id.iloc[0])
    known = frame.copy()
    known["timestamp"] = pd.to_datetime(known.timestamp, utc=True)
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
        # Distinct frozen cutoffs make two independent fit groups, proving
        # that the read-only worker can use two CPU processes end to end.
        cutoff = origin + pd.Timedelta(hours=index * 2)
        price_now = float(known.loc[known.timestamp <= cutoff, "price"].iloc[-1])
        start = cutoff + pd.Timedelta(hours=4)
        end = start + pd.Timedelta(minutes=115)
        realized = window_minimum(observations, start, end)
        outcome, _ = event_outcome(action, price_now, realized)
        entries.append(
            {
                "id": f"replay-{index}",
                "source": "replay",
                "fuel": "e10",
                "replay_origin": cutoff.isoformat(),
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
                    "emitted_at": cutoff.isoformat(),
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
    assert status["result"]["execution"] == {
        "mode": "parallel",
        "workers": 2,
        "groups_total": 2,
    }
    # The frontend reads ``payload.groups.all.after.brier``; the compact
    # report must keep that envelope instead of flattening the groups.
    baseline_groups = status["result"]["ablations"]["baseline"]["groups"]
    baseline_brier = baseline_groups["all"]["after"]["brier"]
    assert isinstance(baseline_brier, float) and baseline_brier >= 0.0
    assert (
        status["result"]["ablation_coverage"]["no_level_offsets"]["scored_n"]
        == status["result"]["ablation_coverage"]["no_level_offsets"]["eligible_n"]
        == 2
    )
    assert (
        status["result"]["ablation_coverage"]["no_level_offsets"]["brier_available"]
        is True
    )
    assert {path: path.read_bytes() for path in (store, history)} == before
    assert not (settings.runtime / "jobs").exists()


def test_multicore_pool_falls_back_to_serial_without_partial_component_result(
    tmp_path, monkeypatch
):
    class Tool:
        def score_group(self, cases, *, notes, **_kwargs):
            for _row, result, _snapshot in cases:
                result["p"] = 0.5
            notes["serial"] = {"used": True}

    class UnavailablePool:
        def __init__(self, *_args, **_kwargs):
            raise OSError("processes unavailable")

    monkeypatch.setattr(causal_diagnose, "_tool_module", lambda: Tool())
    monkeypatch.setattr(causal_diagnose, "ProcessPoolExecutor", UnavailablePool)
    cases = [({}, {"p": None}, {})]
    second_cases = [({}, {"p": None}, {})]
    notes = {}
    updates = []

    execution = causal_diagnose._score_groups_parallel(
        grouped_cases=[
            (("s-1", "2026-07-10T06:00:00Z"), cases),
            (("s-1", "2026-07-10T08:00:00Z"), second_cases),
        ],
        cfg=causal_diagnose.engine_config(_settings(tmp_path)),
        frames={"s-1": pd.DataFrame()},
        quality={},
        variants=["baseline"],
        tree={},
        notes=notes,
        calibration=None,
        progress=lambda *_args: updates.append(_args),
        workers=2,
    )

    assert execution == {"mode": "serial_fallback", "workers": 1}
    assert cases[0][1]["p"] == second_cases[0][1]["p"] == 0.5
    assert notes == {"serial": {"used": True}}
    assert any("Mehrkern nicht verfügbar" in update[-1] for update in updates)


def test_cached_archive_is_copied_to_tmp_without_touching_runtime_cache(
    tmp_path, monkeypatch
):
    settings = _settings(tmp_path)
    metas = {("Stadt", "s-1"): {"name": "Station"}}
    monkeypatch.setattr("app.data.metadata", lambda _settings: (metas, None))
    raw = settings.archive / "prices" / "2026" / "07" / "2026-07-01-prices.csv.gz"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"raw archive input")
    cache = (
        settings.runtime
        / "archive-cache"
        / causal_diagnose._cached_archive_key(metas, "e10")
    )
    cache.mkdir(parents=True)
    cached_day = cache / "2026-07-01.csv.gz"
    cached_day.write_bytes(b"prepared archive cache")
    stat = raw.stat()
    manifest = cache / "2026-07-01.json"
    manifest.write_text(
        json.dumps(
            {"signature": [str(raw.resolve()), stat.st_size, stat.st_mtime_ns, 1]}
        ),
        encoding="utf-8",
    )
    road_cache = settings.runtime / "road_route_cache.json"
    road_cache.write_text('{"routes": {}}', encoding="utf-8")
    before = {path: path.read_bytes() for path in (cached_day, manifest, road_cache)}
    scratch = dataclasses.replace(settings, data=tmp_path / "scratch")
    live = pd.DataFrame(
        {
            "timestamp": [pd.Timestamp("2026-07-03T08:00:00Z")],
            "station_id": ["s-1"],
        }
    )

    reusable, detail = causal_diagnose._copy_cached_archive(
        settings,
        scratch,
        live=live,
        start=pd.Timestamp("2026-07-01T00:00:00Z"),
        stop=pd.Timestamp("2026-07-04T00:00:00Z"),
        cfg=causal_diagnose.engine_config(settings),
        fuel="e10",
    )

    staged = scratch.runtime / "archive-cache" / cache.name / "2026-07-01.csv.gz"
    assert reusable is True
    assert detail == {"status": "reused", "cached_days": 1}
    assert staged.read_bytes() == b"prepared archive cache"
    assert (scratch.runtime / "road_route_cache.json").read_text(
        encoding="utf-8"
    ) == '{"routes": {}}'
    assert {
        path: path.read_bytes() for path in (cached_day, manifest, road_cache)
    } == before


def test_same_source_component_ablation_scores_once(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    calls = []

    monkeypatch.setattr(
        causal_diagnose,
        "_archive_enriched_history",
        lambda *_args, **_kwargs: (
            pd.DataFrame(),
            {"source": "saved_replay_history_only"},
        ),
    )

    class Tool:
        def score_cases(self, _args, _source):
            calls.append("score")
            return {"single": True}

        def compare(self, before, after):
            assert before is after
            return {
                "selected_n": 1,
                "paired_n": 1,
                "coverage": {"all": {"selected_n": 1, "unpaired_n": 0}},
                "parity": {},
                "pair": {"code_identical": True},
                "groups": {},
                "ablations": {},
            }

    monkeypatch.setattr(causal_diagnose, "_tool_module", lambda: Tool())

    result = causal_diagnose._run_readonly_pair(settings)

    assert calls == ["score"]
    assert result["run_kind"] == "same_source_paired_component_ablation"


def test_compact_result_groups_unpaired_cases_by_safe_reconstruction_reason():
    report = {
        "cases": [
            {
                "before": {"p": 0.4},
                "after": {"p": None, "error": "Unzureichende Trainingsabdeckung"},
            },
            {
                "before": {
                    "p": None,
                    "error": "Station fehlt vollständig in der Historie",
                },
                "after": {"p": 0.5},
            },
            {"before": {"p": 0.5}, "after": {"p": 0.6}},
        ],
    }

    reasons = causal_diagnose._unpaired_reason_summary(report)

    assert reasons == [
        {
            "code": "insufficient_training",
            "label": "historische Trainingsabdeckung fehlt",
            "count": 1,
        },
        {
            "code": "missing_station",
            "label": "Station fehlt in der gespeicherten Historie",
            "count": 1,
        },
    ]


def test_ablation_coverage_requires_each_component_on_baseline_pairs():
    report = {
        "ablations": {
            "no_block_residuals": {"groups": {"all": {"after": {"brier": 0.12}}}},
        },
        "cases": [
            {
                "before": {
                    "p": 0.4,
                    "variants": {
                        "no_level_offsets": {
                            "p": None,
                            "error": "Ablation im Quellbaum nicht verfügbar",
                        },
                        "no_level_anchor": {"p": 0.3},
                        "no_block_residuals": {"p": 0.3},
                    },
                },
                "after": {
                    "p": 0.4,
                    "variants": {
                        "no_level_offsets": {
                            "p": None,
                            "error": "Ablation im Quellbaum nicht verfügbar",
                        },
                        "no_level_anchor": {"p": 0.3},
                        "no_block_residuals": {"p": 0.3},
                    },
                },
            },
        ],
    }

    coverage = causal_diagnose._ablation_coverage(report)

    assert coverage["no_level_offsets"] == {
        "eligible_n": 1,
        "scored_n": 0,
        "unscored_n": 1,
        "brier_available": False,
        "reasons": [
            {
                "code": "source_not_instrumented",
                "label": "Ablation am installierten Modellpfad nicht verfügbar",
                "count": 1,
            }
        ],
    }
    assert coverage["no_level_anchor"]["brier_available"] is False
    assert coverage["no_level_anchor"]["reasons"] == [
        {
            "code": "brier_aggregation_missing",
            "label": "Komponenten-Brier konnte nicht aggregiert werden",
            "count": 1,
        }
    ]
    assert coverage["no_block_residuals"]["scored_n"] == 1
    assert coverage["no_block_residuals"]["unscored_n"] == 0
    assert coverage["no_block_residuals"]["brier_available"] is True


def test_compact_result_exposes_aggregates_not_cases_or_prices():
    report = {
        "selected_n": 3,
        "paired_n": 3,
        "coverage": {"all": {"selected_n": 3, "unpaired_n": 0}},
        "parity": {"p_matches_stored_1e4_n": 3},
        "provenance": {"after": {"execution": {"mode": "parallel", "workers": 2}}},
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
    assert compact["execution"] == {"mode": "parallel", "workers": 2}
    assert (
        compact["ablations"]["no_level_offsets"]["groups"]["all"]["after"]["brier"]
        == 0.16
    )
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
