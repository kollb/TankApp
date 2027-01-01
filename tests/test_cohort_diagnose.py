"""Read-only cohort diagnosis: store/archive, HTTP aliases, clusters and OOF."""

from __future__ import annotations

import dataclasses
import datetime as dt
import http.client
import json
import threading
from pathlib import Path

from app.config import Settings
from app.cohort_diagnose import diagnose_cohort
from app.data import LiveData
from app.feedback import REPLAY_SETTLEMENT_CONTRACT, lock_stats
from app.gate_context import gate_context_key
from app.server import make_server


CONTEXT = {
    "fuel": "e10",
    "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=regime_short+level_anchor=adaptive",
    "calibration_mode": "raw",
    "decision_contract": "decision-v1-sliding-60m",
    "regime_ref": "2026-07-01T00:00",
}


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=tmp_path / "polling.json",
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
        static=tmp_path / "static",
    )


def _entry(day: dt.date, index: int, *, source: str = "replay") -> dict:
    """Contractual gate evidence, deliberately clustered two rows per day."""
    stamp = f"{day.isoformat()}T{8 + index % 12:02d}:00:00+00:00"
    p = 0.85 if index % 2 == 0 else 0.15
    action = ("wait", "refuel_now", "refuel_elsewhere")[index % 3]
    snapshot = {
        "id": f"snapshot-{source}-{day}-{index}",
        "emitted_at": stamp,
        "action": action,
        "station_id": f"station-{index % 3}",
        "price_now": 1.80,
        # Exact zero saving for some wait rows is a reporting breakdown, not a
        # changed decision rule.  THETA_CT remains owned by the settlement code.
        "expected_min_price": 1.80 if action == "wait" and index % 6 == 0 else 1.78,
        "window_start": f"{day.isoformat()}T12:00:00+00:00",
        "window_end": f"{day.isoformat()}T18:00:00+00:00",
        "p_correct": p,
        # Seit 0.95.0 trägt jeder Snapshot die entkoppelte P — die Domäne, in
        # der der Live-Kalibrator fittet. Ohne sie bliebe die Labor-Spalte
        # `platt_logistic` ehrlich leer (kein Rückfall auf die publizierte P).
        "decision_probability_mode": "decoupled",
        "decision_probability_decoupled": 0.80 if index % 2 == 0 else 0.20,
        "p_source": "verteilung",
        "forecast_calibration_state": "raw",
        "fuel": "e10",
        "gate_context": CONTEXT,
    }
    settlement = {
        "snapshot_id": snapshot["id"],
        "settled_at": stamp,
        # Exact zero ct/L is the settlement contract, rather than a value
        # reconstructed from an incidental snapshot price.
        "p_realized": 1.78,
        "saving_ct": 0.0 if action == "wait" and index % 6 == 0 else 2.0,
        "outcome": "win" if p > 0.5 else "loss",
    }
    if source == "live":
        return {"snapshot": snapshot, "settlement": settlement}
    return {
        "id": f"replay-{day}-{index}",
        "source": "replay",
        "settlement_contract": REPLAY_SETTLEMENT_CONTRACT,
        "snapshot": snapshot,
        **settlement,
    }


def _write_store(settings: Settings) -> None:
    replay = []
    episodes = []
    settlements = []
    start = dt.date(2026, 7, 1)
    for index in range(36):
        day = start + dt.timedelta(days=index // 2)
        replay.append(_entry(day, index))
    # Two live rows make the source breakout prove that both input locations
    # participate in the same selected context.
    for index in range(2):
        item = _entry(start + dt.timedelta(days=18), 50 + index, source="live")
        episodes.append({"id": f"episode-{index}", "snapshots": [item["snapshot"]]})
        settlements.append(item["settlement"])
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 9,
                "episodes": episodes,
                "fills": [],
                "settlements": settlements,
                "audit": [],
                "replay": {"schema_version": 1, "settlements": replay, "runs": []},
                "calibration": {},
            }
        ),
        encoding="utf-8",
    )


def test_diagnosis_is_read_only_and_reports_clustered_contractual_cohort(tmp_path):
    settings = _settings(tmp_path)
    _write_store(settings)
    path = settings.runtime / "feedback" / "store.json"
    before = path.read_bytes()
    locks_before = lock_stats()

    report = diagnose_cohort(settings)

    assert path.read_bytes() == before
    assert lock_stats() == locks_before
    assert report["read_only"] is True
    assert report["errors"] == []
    assert report["cohort"]["context_key"] == gate_context_key(CONTEXT)
    assert report["summary"]["n"] == 38
    assert report["cluster"]["n_days"] == 19
    assert report["cluster"]["gate_n_effective"] < report["cluster"]["n_rows"]
    assert report["cluster"]["largest_day_cluster"]["n"] == 2
    assert report["cluster"]["brier_row_weighted"] is not None
    assert report["cluster"]["brier_cluster_weighted"] is not None
    assert [row["group"] for row in report["breakdown"]["source"]] == ["replay", "live"]
    assert report["breakdown"]["source"][0]["n"] == 36
    assert report["breakdown"]["source"][1]["n"] == 2
    assert report["breakdown"]["wait_zero_ct"]["n"] > 0
    assert len(report["reliability"]) == 10
    assert report["out_of_fold"]["status"] == "ok"
    assert (
        report["out_of_fold"]["split"]["method"] == "expanding_prior_days_day_block_oof"
    )
    assert (
        report["out_of_fold"]["split"]["n_test_days"]
        < report["out_of_fold"]["split"]["n_days"]
    )
    # Das Labor nennt seine Domänen: die publizierte P für die Basis, die
    # entkoppelte P für den Kalibrator, der live läuft.
    assert report["out_of_fold"]["split"]["platt_input"] == (
        "decision_probability_decoupled"
    )
    assert report["out_of_fold"]["split"]["raw_input"] == "p_correct"
    platt = {row["method"]: row for row in report["out_of_fold"]["methods"]}[
        "platt_logistic"
    ]
    assert platt["n"] > 0 and platt["brier"] is not None
    assert {row["method"] for row in report["out_of_fold"]["methods"]} == {
        "raw",
        "platt_logistic",
        "isotonic",
        "base_reference",
        "climatology",
    }
    assert report["out_of_fold"]["verdict"] in {
        "scenario_a_calibration_helps",
        "scenario_b_signal_problem",
    }
    assert "# Kohorten-Diagnose" in report["markdown"]
    assert "Zeitliches Out-of-Fold-Experiment" in report["markdown"]


def test_empty_diagnosis_never_creates_feedback_directory(tmp_path):
    settings = _settings(tmp_path)
    assert not settings.runtime.exists()

    report = diagnose_cohort(settings)

    assert report["summary"]["n"] == 0
    assert report["cluster"]["n_rows"] == 0
    assert report["out_of_fold"]["status"] == "insufficient_temporal_days"
    assert not settings.runtime.exists(), (
        "a GET diagnosis must not make a store directory"
    )


def test_corrupt_store_is_reported_without_quarantine_or_write(tmp_path):
    settings = _settings(tmp_path)
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True)
    path.write_text("not-json", encoding="utf-8")
    before = path.read_bytes()

    report = diagnose_cohort(settings)

    assert report["status"] == "partial"
    assert report["errors"] == ["JSONDecodeError"]
    assert report["summary"]["n"] == 0
    assert path.read_bytes() == before
    assert not (path.parent / "quarantine").exists()


def test_corrupt_archive_fails_closed_without_a_quarantine_write(tmp_path):
    settings = _settings(tmp_path)
    _write_store(settings)
    archived = _entry(dt.date(2026, 6, 1), 100, source="live")
    archive_path = settings.runtime / "feedback" / "archive.jsonl"
    archive_path.write_text(
        "\n".join(
            (
                json.dumps(
                    {
                        "collection": "episodes",
                        "id": "archived-episode",
                        "snapshots": [archived["snapshot"]],
                    }
                ),
                json.dumps({"collection": "settlements", **archived["settlement"]}),
                "not-json",
            )
        ),
        encoding="utf-8",
    )
    before = archive_path.read_bytes()

    report = diagnose_cohort(settings)

    assert report["status"] == "partial"
    assert report["errors"] == ["JSONDecodeError"]
    assert report["summary"]["n"] == 38, (
        "a corrupt archive may not leak a partial cohort"
    )
    assert archive_path.read_bytes() == before
    assert not (archive_path.parent / "quarantine").exists()


def test_oof_verdict_stays_inconclusive_with_too_few_day_blocks(tmp_path):
    settings = _settings(tmp_path)
    _write_store(settings)
    path = settings.runtime / "feedback" / "store.json"
    store = json.loads(path.read_text(encoding="utf-8"))
    store["episodes"] = []
    store["settlements"] = []
    store["replay"]["settlements"] = store["replay"]["settlements"][:6]
    path.write_text(json.dumps(store), encoding="utf-8")

    report = diagnose_cohort(settings)

    assert report["out_of_fold"]["status"] == "insufficient_oof_day_blocks"
    assert report["out_of_fold"]["verdict"] == "scenario_inconclusive"
    assert report["out_of_fold"]["methods"]


def test_oof_never_calls_single_available_calibration_a_model_problem(tmp_path):
    settings = _settings(tmp_path)
    _write_store(settings)
    path = settings.runtime / "feedback" / "store.json"
    store = json.loads(path.read_text(encoding="utf-8"))
    store["episodes"] = []
    store["settlements"] = []
    for settlement in store["replay"]["settlements"]:
        settlement["outcome"] = "win"
    path.write_text(json.dumps(store), encoding="utf-8")

    report = diagnose_cohort(settings)

    # Platt cannot fit a one-class historical target.  Isotonic alone is not
    # enough to diagnose a broken model signal, even with many day blocks.
    assert report["out_of_fold"]["status"] == "inconclusive_oof"
    assert report["out_of_fold"]["verdict"] == "scenario_inconclusive"


def test_diagnosis_respects_the_existing_read_token(tmp_path):
    settings = dataclasses.replace(_settings(tmp_path), read_token="diagnose-secret")
    _write_store(settings)
    live = LiveData(settings, query=lambda *_args: iter(()))
    server = make_server(settings, "127.0.0.1", 0, live)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=10
        )
        connection.request("GET", "/api/lab/diagnose/cohort")
        response = connection.getresponse()
        denied = (
            response.status,
            dict(response.getheaders()),
            json.loads(response.read()),
        )
        connection.close()

        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=10
        )
        connection.request(
            "GET",
            "/api/lab/diagnose/cohort",
            headers={"Authorization": "Bearer diagnose-secret"},
        )
        response = connection.getresponse()
        granted = response.status, json.loads(response.read())
        connection.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)

    assert denied[0] == 401
    assert denied[2] == {"error_code": "unauthorized"}
    assert denied[1]["WWW-Authenticate"].startswith("Bearer")
    assert granted[0] == 200
    assert granted[1]["read_only"] is True


def test_diagnosis_get_aliases_return_same_read_only_report(tmp_path):
    settings = _settings(tmp_path)
    _write_store(settings)
    live = LiveData(settings, query=lambda *_args: iter(()))
    server = make_server(settings, "127.0.0.1", 0, live)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payloads = []
        for path in ("/api/lab/diagnose/cohort", "/api/v1/lab/diagnose/cohort"):
            connection = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=10
            )
            connection.request("GET", path)
            response = connection.getresponse()
            payloads.append((response.status, json.loads(response.read())))
            connection.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)

    assert [status for status, _payload in payloads] == [200, 200]
    first, second = (payload for _status, payload in payloads)
    assert first["read_only"] is True and second["read_only"] is True
    assert first["cohort"] == second["cohort"]
    assert first["markdown"] == second["markdown"]


def test_platt_oof_stays_bounded_on_extreme_probabilities():
    """Regression (NAS-Befund 30.12.2026): Platt-OOF darf nicht explodieren.

    Je Tag treffen die höchsten p-Werte (0.97-0.99) ins Leere und die
    mittleren (0.93) immer — jeder expandierende Trainings-Fold ist fast
    separiert. Der alte ungedämpfte Newton sprang zwischen die +-20-Clamp-
    Ecken (OOF-Brier 0.3333 auf dieser Konstruktion; Live-Befund: 0.3219
    statt 0.1304). Der gedämpfte Fit mit Backtracking muss deutlich unter
    0.15 bleiben und darf nicht schlechter als die Basisrate sein.
    """
    from app.cohort_diagnose import _platt_predictions

    # Die Konstruktion ist fast separiert (das ist der Newton-Stresstest) —
    # aber **richtig herum**: höhere p, höhere Trefferquote. Die ursprüngliche
    # Anordnung (0.98 traf nie) ist seit 0.96.0 kein Fit mehr, sondern ein
    # ``non_monotone_fit``: Eine fallende Kurve wird nicht ausgeliefert.
    rows = []
    for day_index in range(20):
        day = f"2026-12-{day_index + 1:02d}"
        rows += [
            {"p": 0.93, "decision_probability_decoupled": 0.93, "y": 0.0, "day": day}
            for _ in range(5)
        ]
        rows += [
            {"p": 0.98, "decision_probability_decoupled": 0.98, "y": 1.0, "day": day}
            for _ in range(10)
        ]

    days = sorted({row["day"] for row in rows})
    predictions, targets, base_targets = [], [], []
    for day in days[2:]:
        train = [row for row in rows if row["day"] < day]
        test = [row for row in rows if row["day"] == day]
        fold = _platt_predictions(train, test)
        assert fold is not None
        base_rate = sum(row["y"] for row in train) / len(train)
        predictions += fold
        targets += [row["y"] for row in test]
        base_targets += [base_rate] * len(test)

    brier = sum((p - y) ** 2 for p, y in zip(predictions, targets)) / len(targets)
    base_brier = sum((p - y) ** 2 for p, y in zip(base_targets, targets)) / len(targets)
    assert brier < 0.15
    assert brier < base_brier
