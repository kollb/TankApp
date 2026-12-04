import json
import threading
import time
from types import SimpleNamespace

from app.heatmap_cache import cached_heatmap


class FakeLive:
    def __init__(self, tmp_path):
        self.settings = SimpleNamespace(
            runtime=tmp_path / "runtime",
            polling=tmp_path / "polling",
            law_floor=True,
            price_law_local="2026-09-09",
        )
        self.calls = 0
        self.started = threading.Event()
        self.resume = threading.Event()
        self.block = False
        self.fail = False

    def heatmap(self, *args):
        self.calls += 1
        self.started.set()
        if self.block:
            assert self.resume.wait(5)
        if self.fail:
            return {"error_code": "influx_read_failed"}
        return {
            "error_code": None,
            "range_to": "2026-10-01T00:00:00+00:00",
            "matrix": [[self.calls]],
            "city": args[0],
        }


def expire(tmp_path):
    path = next((tmp_path / "runtime" / "cache").glob("*.json"))
    data = json.loads(path.read_text())
    data["computed_epoch"] = time.time() - 901
    path.write_text(json.dumps(data))
    return path


def test_persistence_and_scope(tmp_path):
    live = FakeLive(tmp_path)
    first = cached_heatmap(live, "Frankfurt")
    assert first["data_watermark"] == first["range_to"]
    assert first["window_days"] == 42
    restored = FakeLive(tmp_path)
    assert cached_heatmap(restored, "Frankfurt")["matrix"] == first["matrix"]
    assert restored.calls == 0
    cached_heatmap(restored, "Frankfurt", fuel="diesel")
    assert restored.calls == 1


def test_stale_single_flight_and_atomic_success(tmp_path):
    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    expire(tmp_path)
    live.block = True
    live.started.clear()
    started = time.perf_counter()
    result = cached_heatmap(live, "Frankfurt")
    assert time.perf_counter() - started < 0.1
    assert result["stale"] and result["refreshing"]
    assert live.started.wait(2)
    for _ in range(10):
        assert cached_heatmap(live, "Frankfurt")["matrix"] == [[1]]
    assert live.calls == 2
    live.resume.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = cached_heatmap(live, "Frankfurt")
        if not result["stale"]:
            break
        time.sleep(0.01)
    assert result["matrix"] == [[2]]
    assert not result["refreshing"]


def test_failed_refresh_keeps_last_good_payload(tmp_path):
    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    path = expire(tmp_path)
    live.fail = True
    live.started.clear()
    cached_heatmap(live, "Frankfurt")
    assert live.started.wait(2)
    assert json.loads(path.read_text())["payload"]["matrix"] == [[1]]


def test_concurrent_cold_request_does_not_wait(tmp_path):
    live = FakeLive(tmp_path)
    live.block = True
    first = threading.Thread(target=cached_heatmap, args=(live, "Frankfurt"))
    first.start()
    try:
        assert live.started.wait(2)
        start = time.perf_counter()
        pending = cached_heatmap(live, "Frankfurt")
        assert time.perf_counter() - start < 0.1
        assert pending["refreshing"] and pending["matrix"] == []
        assert live.calls == 1
    finally:
        live.resume.set()
        first.join(timeout=5)
    assert not first.is_alive()


def test_new_webhook_watermark_triggers_refresh(tmp_path):
    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    jobs = live.settings.runtime / "jobs"
    jobs.mkdir()
    (jobs / "models.json").write_text(json.dumps({"data_watermark": "100"}))
    live.block = True
    live.started.clear()
    try:
        result = cached_heatmap(live, "Frankfurt")
        assert result["stale"] and result["refreshing"]
        assert live.started.wait(2)
        assert live.calls == 2
    finally:
        live.resume.set()


def test_corrupt_cache_is_rebuilt(tmp_path):
    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    path = next((tmp_path / "runtime" / "cache").glob("*.json"))
    path.write_text('{"computed_epoch": 1, "trigger_watermark": "bad", "payload": {}}')
    assert cached_heatmap(live, "Frankfurt")["matrix"] == [[2]]
    assert live.calls == 2


def test_models_worker_warms_default_without_affecting_result(tmp_path, monkeypatch):
    import app.data
    import app.heatmap_cache
    import app.refresh
    from app.worker import execute

    live = FakeLive(tmp_path)
    live.settings.influx_env = tmp_path / "influx.env"
    live.settings.influx_env.touch()
    monkeypatch.setattr(
        app.refresh, "refresh", lambda *args, **kwargs: {"state": "success"}
    )
    monkeypatch.setattr(
        app.data, "metadata", lambda settings: ({("Frankfurt", "station"): {}}, None)
    )
    monkeypatch.setattr(app.data, "LiveData", lambda settings: live)
    calls = []
    monkeypatch.setattr(
        app.heatmap_cache,
        "cached_heatmap",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    assert execute("models", live.settings) == {"state": "success"}
    assert calls == [((live, "Frankfurt"), {"background": False})]


def test_scheduler_watermark_hint_is_immediate_and_monotonic(tmp_path):
    from app.worker import INTERVALS
    from app.server import Scheduler

    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    scheduler = Scheduler(live.settings)
    assert "models" in INTERVALS
    scheduler.request("models", 200)
    scheduler.request("models", 100)
    hint = live.settings.runtime / "cache" / "heatmap_watermark.json"
    assert json.loads(hint.read_text())["data_watermark"] == 200
    live.block = True
    live.started.clear()
    try:
        assert cached_heatmap(live, "Frankfurt")["refreshing"]
        assert live.started.wait(2)
    finally:
        live.resume.set()


def test_lock_failure_returns_stale_without_starting_a_second_read(
    tmp_path, monkeypatch
):
    import app.heatmap_cache as cache

    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    expire(tmp_path)

    def broken_lock(*args, **kwargs):
        raise OSError("lock unavailable")

    monkeypatch.setattr(cache, "_lock_file", broken_lock)
    result = cached_heatmap(live, "Frankfurt")
    assert result["stale"] and not result["refreshing"]
    assert live.calls == 1


def test_single_flight_is_shared_between_processes(tmp_path):
    import multiprocessing
    import os
    import pytest

    if os.name == "nt":
        pytest.skip("fork-specific test; Windows uses msvcrt locking")
    context = multiprocessing.get_context("fork")
    live = FakeLive(tmp_path)
    live.started = context.Event()
    live.resume = context.Event()
    live.block = True
    process = context.Process(target=cached_heatmap, args=(live, "Frankfurt"))
    process.start()
    try:
        assert live.started.wait(5)
        other = FakeLive(tmp_path)
        result = cached_heatmap(other, "Frankfurt")
        assert result["refreshing"] and result["matrix"] == []
        assert other.calls == 0
    finally:
        live.resume.set()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join()
    assert process.exitcode == 0
    restarted = FakeLive(tmp_path)
    assert cached_heatmap(restarted, "Frankfurt")["matrix"] == [[1]]
    assert restarted.calls == 0


def test_payload_corruption_cannot_be_served_as_fresh(tmp_path):
    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    path = next((tmp_path / "runtime" / "cache").glob("heatmap_*.json"))
    entry = json.loads(path.read_text())
    entry["payload"]["matrix"] = [[999]]
    path.write_text(json.dumps(entry))
    restored = cached_heatmap(live, "Frankfurt")
    assert restored["matrix"] == [[2]]
    assert live.calls == 2


def test_callers_cannot_mutate_cached_matrix(tmp_path):
    live = FakeLive(tmp_path)
    cached_heatmap(live, "Frankfurt")
    result = cached_heatmap(live, "Frankfurt")
    result["matrix"][0][0] = 999
    assert cached_heatmap(live, "Frankfurt")["matrix"] == [[1]]
    assert live.calls == 1
