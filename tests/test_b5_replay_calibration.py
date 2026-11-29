"""A21-B5.4: Historischer Replay als Kohorten-Evidenz + Zwei-Stufen-Gate.

Abnahme der Kette
``Replay → store["replay"] (source="replay") → Gate zählt gemeinsam →
run_calibration (Isotonic + Conformal) → Stufe calibrated_early → Freigabe``.
Geprüft werden die Grenzen, die diese Kette tragen muss: Point-in-Time-Daten,
idempotente Ablage, ehrliche Ablehnung ohne Beleg, und dass die vorläufige
Stufe nur mit vollständigem Vertragskontext und bestandener Conformal-Abnahme
öffnet.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd
import pytest

from app.calibration_job import run_calibration
from app.config import Settings, engine_config
from app.feedback import (
    advice_gate_rows,
    compute_advice_stats,
    load_store,
    select_gate_cohort,
    store_early_calibration,
)
from app.gate_context import (
    GATE_EARLY_MIN_N,
    GATE_FULL_MIN_N,
    GATE_STAGE_EARLY,
    GATE_STAGE_FULL,
    GATE_STAGE_RAW,
    gate_context_key,
    gate_stage,
    gate_stage_label,
)
from app.replay import fold_origins, run_fold, synthetic_holdout
from app.replay_job import (
    REPLAY_FROM_EARLIEST,
    day_origins,
    replay_window,
    run_replay_job,
    validate_from_date,
)

BERLIN = "Europe/Berlin"
CTX = {
    "fuel": "e10",
    "model_contract": "profile_ar2+day_pair=1+shared=1+bootstrap=regime_short",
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
        model_fuels=("e10",),
    )


def _replay_entry(
    day: str,
    p: float,
    outcome: str,
    *,
    source: str = "replay",
    station: str = "station-a",
    context: dict | None = None,
    action: str = "wait",
) -> dict:
    """Ein Replay-Settlement im Store-Format (Snapshot + Abrechnung)."""
    stamp = f"{day}T10:00:00+00:00"
    snap = {
        "id": f"snap-{day}-{station}",
        "emitted_at": stamp,
        "action": action,
        "city": "Replay-Stadt",
        "station_id": station,
        "price_now": 1.8,
        "expected_min_price": 1.78,
        "window_start": f"{day}T12:00:00+00:00",
        "window_end": f"{day}T18:00:00+00:00",
        "p_besser": p,
        "p_correct": p,
        "p_source": "verteilung",
        "forecast_calibration_state": "raw",
        "fuel": "e10",
        "gate_context": dict(context or CTX),
        "source": source,
    }
    return {
        "id": f"replay-{day}-{station}",
        "source": source,
        "replay_day": day,
        "fuel": "e10",
        "snapshot_id": snap["id"],
        "snapshot": snap,
        "settled_at": stamp,
        "p_emit": 1.8,
        "p_realized": 1.78,
        "outcome": outcome,
        "gate_context": snap["gate_context"],
    }


def _write_store(tmp_path: Path, entries: list[dict], calibration: dict | None = None):
    settings = _settings(tmp_path)
    store = {
        "schema_version": 5,
        "episodes": [],
        "fills": [],
        "settlements": [],
        "audit": [],
        "replay": {"schema_version": 1, "settlements": entries, "runs": []},
    }
    if calibration is not None:
        store["calibration"] = calibration
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    return settings


def _informative_entries(n: int, *, start_day: int = 1, source: str = "replay"):
    """``n`` Tage, an denen die Verteilungs-P den Ausgang trifft (Skill da)."""
    entries = []
    for index in range(n):
        day = dt.date(2026, 7, 1) + dt.timedelta(days=index + start_day)
        # Hohe P -> win, niedrige P -> loss: Brier klein, Referenz 0,25.
        p = 0.85 if index % 2 == 0 else 0.15
        outcome = "win" if p > 0.5 else "loss"
        entries.append(_replay_entry(day.isoformat(), p, outcome, source=source))
    return entries


def test_gate_stages_follow_one_source_of_truth():
    """Grenzen, Bezeichnungen und Stufen kommen aus ``app/gate_context.py``."""
    assert GATE_EARLY_MIN_N == 30
    assert GATE_FULL_MIN_N == 100
    assert gate_stage(29, calibrated_early=True) == GATE_STAGE_RAW
    assert gate_stage(30, calibrated_early=True) == GATE_STAGE_EARLY
    assert gate_stage(99, calibrated_early=True) == GATE_STAGE_EARLY
    assert gate_stage(100, calibrated=True) == GATE_STAGE_FULL
    # Ein Zähler allein öffnet keine Stufe — ohne Urteil bleibt es „Sammeln“.
    assert gate_stage(140) == GATE_STAGE_RAW
    assert gate_stage_label(GATE_STAGE_EARLY, 42) == (
        "Aktiv (vorläufig kalibriert · n=42/100)"
    )
    assert gate_stage_label(GATE_STAGE_RAW, 12) == "Sammeln läuft (n=12/30)"
    assert gate_stage_label(GATE_STAGE_FULL, 120) == "Aktiv (voll kalibriert)"


def test_replay_evidence_counts_in_gate_but_not_in_diary(tmp_path):
    """Replay füllt ``gate_n``, lässt Tagebuch/30-Tage-Zahlen unberührt."""
    entries = _informative_entries(40)
    settings = _write_store(tmp_path, entries)
    store = load_store(settings)
    stats = compute_advice_stats(store)

    assert stats["gate_n"] == 40
    assert stats["gate_n_replay"] == 40
    assert stats["gate_n_live"] == 0
    assert stats["replay_n"] == 40
    assert stats["replay_days"] >= 40
    # Das Tagebuch ist Live-Evidenz: keine Episoden, keine Settlements.
    assert stats["n"] == 0
    assert stats["n_all"] == 40
    # Ohne Früh-Kalibrierung bleibt die vorläufige Stufe zu.
    assert stats["gate_stage"] == GATE_STAGE_RAW
    assert stats["release_ready"] is False


def test_early_calibration_opens_stage_only_with_artifact(tmp_path):
    """``calibrated_early`` braucht n ≥ 30 **und** die Conformal-Abnahme."""
    entries = _informative_entries(40)
    key = gate_context_key(CTX)
    settings = _write_store(tmp_path, entries)

    result = run_calibration(settings, context_key=key)
    assert result["status"] == "accepted_early", result
    assert result["n"] == 40
    assert result["picp"] >= result["picp_target"]
    assert result["conformal_q"] is not None

    store = load_store(settings)
    artifact = store_early_calibration(store, key)
    assert artifact and artifact["status"] == "accepted_early"

    stats = compute_advice_stats(store)
    assert stats["calibrated_early"] is True
    assert stats["calibrated"] is False
    assert stats["release_ready"] is True
    assert stats["gate_stage"] == GATE_STAGE_EARLY
    assert "vorläufig kalibriert" in stats["gate_stage_label"]
    assert "vorläufig kalibriert" in stats["gate_status"]

    # Die Freigabe hängt am Kontext: eine fremde Kohorte erbt sie nicht.
    other = dict(CTX, regime_ref="2025-01-01T00:00")
    cohort = select_gate_cohort(stats, other)
    assert cohort["match"] is False
    assert cohort["release_ready"] is False


def test_calibration_refuses_below_threshold(tmp_path):
    """Unter n = 30 gibt es kein Artefakt — kein weichgespültes „fast“."""
    settings = _write_store(tmp_path, _informative_entries(12))
    result = run_calibration(settings)
    assert result["status"] == "insufficient_evidence"
    assert result["gate_n"] == 12
    assert load_store(settings).get("calibration") in (None, {})


def test_rejected_validation_keeps_stage_closed(tmp_path):
    """Ein Regimebruch macht die Kurve ungültig — Stufe bleibt raw.

    Die ersten zwei Drittel zeigen P = 0,9 mit Treffern, das letzte Drittel
    kippt ins Gegenteil. Genau dafür gibt es die zeitliche Trennung: Eine
    In-Sample-Kurve wäre hier „akzeptiert“, die Prüfmenge entlarvt sie.
    """
    entries = []
    for index in range(40):
        day = dt.date(2026, 7, 1) + dt.timedelta(days=index)
        outcome = "win" if index < 27 else "loss"
        entries.append(_replay_entry(day.isoformat(), 0.9, outcome))
    settings = _write_store(tmp_path, entries)
    result = run_calibration(settings)
    assert result["status"] in ("rejected_validation", "insufficient_evidence"), result
    stats = compute_advice_stats(load_store(settings))
    assert stats["calibrated_early"] is False
    assert stats["release_ready"] is False
    assert stats["gate_stage"] == GATE_STAGE_RAW


def test_full_stage_still_requires_hundred(tmp_path):
    """Die vorläufige Stufe ersetzt die volle nicht — 100 bleibt die Grenze."""
    entries = _informative_entries(100)
    settings = _write_store(tmp_path, entries, calibration={})
    key = gate_context_key(CTX)
    run_calibration(settings, context_key=key)
    stats = compute_advice_stats(load_store(settings))
    assert stats["gate_n"] == 100
    # Statistik und Herkunft fehlen hier (keine Tagesblock-Intervalle) — die
    # volle Stufe bleibt ehrlich zu; die vorläufige ist bei n ≥ 100 nicht
    # mehr zuständig.
    assert stats["calibrated_early"] is False
    assert stats["gate_stage"] == GATE_STAGE_RAW


def test_validate_from_date_bounds():
    """Startdatum: Bodenkante 01.04.2026, nicht heute, kein Unsinn."""
    assert validate_from_date("2026-07-01", today=dt.date(2026, 11, 29)) == "2026-07-01"
    assert (
        validate_from_date("2026-04-01", today=dt.date(2026, 11, 29))
        == REPLAY_FROM_EARLIEST
    )
    with pytest.raises(ValueError):
        validate_from_date("2026-03-31", today=dt.date(2026, 11, 29))
    with pytest.raises(ValueError):
        validate_from_date("2026-11-29", today=dt.date(2026, 11, 29))
    with pytest.raises(ValueError):
        validate_from_date("gestern", today=dt.date(2026, 11, 29))


def test_replay_window_is_exclusive_and_guarded():
    """Der Stop ist ``letzter Tag + 1`` — sonst fehlt der letzte Tag."""
    first, last = replay_window(
        "2026-07-01", to_date="2026-07-03", today=dt.date(2026, 11, 29)
    )
    assert (first, last) == ("2026-07-01", "2026-07-04")
    with pytest.raises(ValueError):
        replay_window("2026-07-05", to_date="2026-07-05", today=dt.date(2026, 11, 29))


def _cfg():
    return engine_config(
        Settings(
            data=Path("/tmp/replay-unused"),
            archive=Path("/tmp/replay-unused"),
            polling=Path("/tmp/replay-unused/polling.json"),
            influx_env=Path("/tmp/replay-unused/influx.env"),
            netrc=Path("/tmp/replay-unused/netrc"),
        )
    )


def _factory(dataset: pd.DataFrame):
    def factory(workdir: Path) -> Settings:
        workdir.mkdir(parents=True, exist_ok=True)
        stations = sorted(dataset["station_id"].unique())
        sets = {
            "Replay-Stadt": {
                "label": "Replay-Stadt",
                "batch": list(stations),
                "stations": [
                    {"uuid": uid, "name": uid, "lat": 50.11, "lon": 8.68}
                    for uid in stations
                ],
            }
        }
        polling = workdir / "polling.json"
        polling.write_text(json.dumps({"sets": sets}), encoding="utf-8")
        env = workdir / "influx.env"
        env.write_text(
            "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\n"
            "TANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=dummy\n",
            encoding="utf-8",
        )
        return Settings(
            data=workdir / "data",
            archive=workdir / "archive",
            polling=polling,
            influx_env=env,
            netrc=workdir / "netrc",
            model_fuels=("e10",),
        )

    return factory


def test_day_origins_use_decision_hour_per_day():
    """Genau ein Ursprung je lokalem Tag, auf der Entscheidungsstunde."""
    from engine.config import Config

    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=3)
    origins = day_origins(
        "2026-07-01",
        to_date="2026-07-03",
        cfg=cfg,
        decision_hour=12,
        today=dt.date(2026, 11, 29),
    )
    assert len(origins) == 3
    local = [ts.tz_convert(BERLIN).hour for ts in origins]
    assert local == [12, 12, 12]
    assert len({ts.tz_convert(BERLIN).date() for ts in origins}) == 3


def test_replay_job_writes_source_replay_entries(tmp_path, monkeypatch):
    """End-to-End: Fold → Evidenz-Eintrag mit ``source="replay"`` im Store."""
    from engine.config import Config

    cheap = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=11)
    monkeypatch.setattr("app.refresh.engine_config", lambda settings: cheap)
    dataset = synthetic_holdout(days=40, stations=2, seed=3, start="2026-06-01")
    dataset["timestamp"] = pd.to_datetime(dataset["timestamp"], utc=True)
    settings = _settings(tmp_path)

    result = run_replay_job(
        settings,
        from_date="2026-07-05",
        to_date="2026-07-07",
        dataset=dataset,
        settings_factory=_factory(dataset),
        cfg=cheap,
        calibrate=True,
        today=dt.date(2026, 11, 29),
    )

    assert result["status"] == "ok"
    # ``to_date`` ist der letzte **eingeschlossene** Tag: 05., 06., 07.
    assert result["days"] == 3
    assert result["folds_failed"] == 0
    # Jeder Tag endet in genau einer Kategorie: Evidenz oder begründeter
    # Verzicht (z. B. „no_advice“ der Tabelle) — nichts verschwindet still.
    assert (
        result["evidence"]["written"] + sum(result["skip_reasons"].values())
        == result["days"]
    )
    # Schweigen wird begründet: ``decline_reasons`` nennt für die
    # ``no_advice``-Tage den Grund aus der Tabelle (z. B. Güte-Gate), damit
    # der Laufbericht nicht nur „keine Empfehlung“ zählt.
    if result["skip_reasons"].get("no_advice"):
        assert (
            sum(result["decline_reasons"].values())
            == result["skip_reasons"]["no_advice"]
        )
    else:
        assert result["decline_reasons"] == {}
    store = load_store(settings)
    entries = (store.get("replay") or {}).get("settlements") or []
    assert len(entries) == result["evidence"]["written"]
    for entry in entries:
        assert entry["source"] == "replay"
        assert entry["snapshot"]["source"] == "replay"
        assert entry["outcome"] in ("win", "loss", "tie")

    # Zweiter Lauf über dieselben Tage: keine doppelte Evidenz.
    again = run_replay_job(
        settings,
        from_date="2026-07-05",
        to_date="2026-07-07",
        dataset=dataset,
        settings_factory=_factory(dataset),
        cfg=cheap,
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert again["evidence"]["written"] == 0
    assert again["evidence"]["skipped"] == result["evidence"]["written"]


def test_fold_evidence_reports_decline_reason(monkeypatch, tmp_path):
    """``no_advice`` wird mit Grund gezählt, nicht als verlorener Tag."""
    from engine.config import Config

    cheap = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=5)
    monkeypatch.setattr("app.refresh.engine_config", lambda settings: cheap)
    dataset = synthetic_holdout(days=40, stations=2, seed=4, start="2026-06-01")
    dataset["timestamp"] = pd.to_datetime(dataset["timestamp"], utc=True)
    origin = fold_origins("2026-07-06", "2026-07-07", cheap, origin_hours=(12.0,))[0]

    fold = run_fold(
        dataset=dataset,
        settings_factory=_factory(dataset),
        origin=origin,
        cfg=cheap,
        workdir=tmp_path / "fold",
    )
    assert fold.error is None
    evidence = fold.evidence or {}
    snapshot = evidence.get("snapshot")
    if snapshot is None:
        # Die Tabelle hat abgelehnt: Grund muss benannt sein.
        assert evidence.get("reason") == "no_advice"
        assert evidence.get("decline_reason")
    else:
        # Oder es gibt eine echte Aktion mit Verteilungs-P und Abrechnung.
        assert snapshot["action"] in ("wait", "refuel_now", "refuel_elsewhere")
        assert snapshot["p_source"] in ("verteilung", "basisrate", "keine")
        assert evidence["outcome"] in ("win", "loss", "tie")


def test_advice_gate_rows_merges_both_sources(tmp_path):
    """Der Lesehelfer des Kalibrierungs-Jobs sieht Live **und** Replay."""
    entries = _informative_entries(5)
    settings = _write_store(tmp_path, entries)
    store = load_store(settings)
    rows = advice_gate_rows(store)
    assert len(rows) == 5
    assert {row["source"] for row in rows} == {"replay"}
