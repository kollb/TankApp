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
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from app.calibration_job import run_calibration
from app.config import Settings, engine_config
from app.feedback import (
    REPLAY_SETTLEMENT_CONTRACT,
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
# Kalenderstand der Fixtures (Juli–November 2026): Die 01.10.2026-Kante war
# damals nur angekündigt, der aktive Replay-Start folgte der 01.07.2026-
# Kante. Seit der Betreiberbestätigung vom 26.12.2026 steht sie in
# ``DEFAULT_REGIMES`` auf ``in_force`` — ein Juli-Replay mit ``today`` im
# November würde dann vollständig als ``pre_regime`` übersprungen statt die
# hier geprüfte Mechanik (Skip-Gründe, Fehlerzählung, Persistenz) zu zeigen.
# Die Fixtures pinnen deshalb ihren Kalender; das neue Verhalten (Start
# folgt der bestätigten Kante) deckt ``test_replay_...pre_regime`` mit
# explizitem Kalender sowie die ``regime_ref``-Prüfungen in
# ``test_release_deadlock``/``test_replay_ablation_and_regime_fixes`` ab.
_FIXTURE_REGIMES = (
    {
        "announced_local": "2026-05-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": -17.0,
        "status": "in_force",
        "source": "Fixture-Kalender (Mai-Juni-Rabatt, Start)",
    },
    {
        "announced_local": "2026-07-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": 17.0,
        "status": "in_force",
        "source": "Fixture-Kalender (Mai-Juni-Rabatt, Ende)",
    },
    {
        "announced_local": "2026-10-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": -17.0,
        "status": "announced",
        "source": "Fixture-Kalender (Okt-Kante damals angekündigt)",
    },
    {
        "announced_local": "2027-01-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": 17.0,
        "status": "announced",
        "source": "Fixture-Kalender (Rabatt-Ende angekündigt)",
    },
)
CTX = {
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
        model_fuels=("e10",),
        regimes=_FIXTURE_REGIMES,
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
    # Kanonische ID wie ``evidence_entry`` sie bildet (Emit|Station|Fuel|
    # Kohorte|Vertrag) — der Remote-Import rechnet sie zur Prüfung nach.
    _key = (
        f"{stamp}|{station}|e10|{gate_context_key(snap['gate_context'])}|"
        f"{REPLAY_SETTLEMENT_CONTRACT}"
    )
    return {
        "id": "replay-" + hashlib.sha1(_key.encode("utf-8")).hexdigest()[:16],
        "source": source,
        "settlement_contract": REPLAY_SETTLEMENT_CONTRACT,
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

    # Nicht nur der rohe Store: Die echte Produktionslesekette muss sowohl
    # Replay-Zeilen als auch das Artefakt an die Entscheidung durchreichen.
    from app.read_state import _compute

    bundle = _compute(settings, dt.datetime.now(dt.timezone.utc), "test|revision")
    assert bundle.advice["gate_n_replay"] == 40
    assert bundle.advice["calibrated_early"] is True
    assert bundle.advice["release_ready"] is True

    # Ein Alt-Artefakt ohne garantierte Ereignis-Herkunft darf nicht öffnen.
    del store["calibration"][key]["evidence_contract"]
    assert compute_advice_stats(store)["release_ready"] is False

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
    # volle Stufe bleibt ehrlich zu. Das zeitlich angenommene Früh-Artefakt
    # bleibt aber sichtbar; es darf die volle Freigabe nicht ersetzen.
    assert stats["calibrated_early"] is True
    assert stats["calibrated"] is False
    assert stats["gate_stage"] == GATE_STAGE_EARLY


def _mixed_store(
    tmp_path: Path,
    *,
    replay_n: int = 30,
    live_days: tuple[str, ...] = (),
    replay_start: str = "2026-07-01",
) -> Settings:
    """Store mit Replay-Evidenz **und** optionalem Live-Ledger.

    Die Live-Zeilen liegen als echte Episoden/Settlements im Store (so wie im
    Betrieb), die Replay-Zeilen im eigenen Bereich. Beide tragen denselben
    Vertragskontext — sonst wären es zwei Kohorten.
    """
    settings = _settings(tmp_path)
    store = {
        "schema_version": 5,
        "episodes": [],
        "fills": [],
        "settlements": [],
        "audit": [],
        "replay": {"schema_version": 1, "settlements": [], "runs": []},
    }
    start = dt.date.fromisoformat(replay_start)
    for index in range(replay_n):
        day = (start + dt.timedelta(days=index)).isoformat()
        p_value = 0.85 if index % 2 == 0 else 0.15
        store["replay"]["settlements"].append(
            _replay_entry(day, p_value, "win" if p_value > 0.5 else "loss")
        )
    for offset, day in enumerate(live_days):
        entry = _replay_entry(day, 0.8, "win", source="live", station="live-a")
        snapshot = {**entry["snapshot"], "source": "live"}
        snapshot.pop("source")  # Altbestand/Live trägt keinen source-Marker
        store["episodes"].append(
            {
                "id": f"ep-{day}",
                "snapshots": [snapshot],
                "settlements": [],
            }
        )
        store["settlements"].append(
            {
                "id": f"live-{day}",
                "snapshot_id": snapshot["id"],
                "outcome": "win",
                "settled_at": snapshot["emitted_at"],
            }
        )
        del offset
    path = settings.runtime / "feedback" / "store.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, ensure_ascii=False), encoding="utf-8")
    return settings


def test_settlement_rebuilds_early_calibration_once_a_day(tmp_path, monkeypatch):
    """Auch ohne Replay öffnet die Früh-Kalibrierung — höchstens täglich.

    Ohne diesen Haken bliebe eine Kohorte mit 30 Live-Empfehlungen für immer
    ``raw``, weil nur der Replay-Job kalibriert.
    """
    import dataclasses

    import app.calibration_job as calibration_job
    from app.settlement import _calibrate_once_a_day

    calls: list[int] = []
    monkeypatch.setattr(
        calibration_job,
        "run_calibration",
        lambda settings, **_: (
            calls.append(1) or {"status": "accepted_early", "gate_n": 40}
        ),
    )
    settings = dataclasses.replace(_settings(tmp_path), gui_job_start=True)
    settings.runtime.mkdir(parents=True, exist_ok=True)

    # 1) Kein Artefakt → bauen.
    monkeypatch.setattr(calibration_job, "latest_calibration_at", lambda settings: None)
    assert _calibrate_once_a_day(settings) == {
        "status": "accepted_early",
        "gate_n": 40,
    }
    assert len(calls) == 1

    # 2) Artefakt von heute → nichts tun.
    today = dt.datetime.now(dt.timezone.utc).isoformat()
    monkeypatch.setattr(
        calibration_job,
        "latest_calibration_at",
        lambda settings: today,
    )
    assert _calibrate_once_a_day(settings) is None
    assert len(calls) == 1

    # 3) Artefakt von gestern → neu prüfen (Daten wachsen weiter).
    yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)).isoformat()
    monkeypatch.setattr(
        calibration_job,
        "latest_calibration_at",
        lambda settings: yesterday,
    )
    assert _calibrate_once_a_day(settings) is not None
    assert len(calls) == 2


def test_settlement_job_runs_the_calibration_hook(tmp_path, monkeypatch):
    """Der Abrechnungslauf ruft den Haken und bleibt bei Fehlern erfolgreich."""
    import app.settlement as settlement

    seen: list[int] = []

    class _Live:
        def __init__(self, settings):
            self.settings = settings

    monkeypatch.setattr("app.data.LiveData", _Live)
    monkeypatch.setattr(
        settlement,
        "settle_snapshots",
        lambda settings, live_data=None, progress=None: {
            "settled_count": 2,
            "due_count": 0,
            "total_settlements": 9,
        },
    )
    monkeypatch.setattr(
        settlement,
        "_calibrate_once_a_day",
        lambda settings: seen.append(1) or {"status": "insufficient_evidence"},
    )
    # Der Lauf bleibt erfolgreich; der Jobstatus trägt zusätzlich die
    # Früh-Kalibrierung und ihre Warnungen (P1-3: Diagnose statt Schlucken).
    result = settlement.run_settlement_job(_settings(tmp_path))
    assert result["state"] == "success"
    assert result["error_code"] is None
    assert result["early_calibration"] == "insufficient_evidence"
    assert result["warnings"] == []
    assert seen == [1]

    # Ein Kalibrierungsfehler ist kein Abrechnungsfehler — aber er steht im
    # Jobstatus, statt spurlos zu verschwinden.
    def boom(settings):
        raise RuntimeError("kaputt")

    monkeypatch.setattr(settlement, "_calibrate_once_a_day", boom)
    result = settlement.run_settlement_job(_settings(tmp_path))
    assert result["state"] == "success"
    assert result["error_code"] is None
    assert result["early_calibration"] is None
    assert result["warnings"] == [
        {
            "component": "early_calibration",
            "error_code": "early_calibration_failed",
            "detail": "RuntimeError",
        }
    ]


def test_replay_entry_reaches_the_gate_row(tmp_path):
    """Fold-Ausgabe → ``evidence_entry`` → Store → Gate-Zeile.

    Die Folds selbst enden im Ersatzbestand regelmäßig mit ``no_advice``
    (Güte-Gate) — der Pfad „eine echte Aktion wird Evidenz“ braucht deshalb
    einen eigenen Beleg: dieselbe Zeile, die ``fold_evidence`` liefert, muss
    über ``record_evidence`` als Gate-Zeile mit ``source="replay"`` ankommen.
    """
    from types import SimpleNamespace

    from app.replay_job import evidence_entry, record_evidence

    snapshot = _replay_entry("2026-07-05", 0.8, "win")["snapshot"]
    snapshot["action"] = "wait"
    fold = SimpleNamespace(
        day="2026-07-05",
        origin="2026-07-05T10:00:00+00:00",
        data_quality={"tier": "synthetic"},
        model_contract=CTX["model_contract"],
        evidence={
            "snapshot": snapshot,
            "action": "wait",
            "p_emit": 1.8,
            "p_realized": 1.78,
            "saving_ct": 2.0,
            "outcome": "win",
        },
    )
    entry = evidence_entry(fold)
    assert entry and entry["source"] == "replay"
    settings = _settings(tmp_path)
    stored = record_evidence(settings, [entry], run={"days": 1})
    assert stored["written"] == 1

    stats = compute_advice_stats(load_store(settings))
    assert stats["gate_n"] == 1
    assert stats["gate_n_replay"] == 1
    assert stats["replay_n"] == 1
    assert stats["replay_brier_n"] == 1
    assert stats["brier_all"] is not None
    assert stats["gate_stage"] == GATE_STAGE_RAW
    # Zweiter Lauf derselben Zeile: keine Doppelzählung.
    again = record_evidence(settings, [entry])
    assert again == {"written": 0, "skipped": 1, "total": 1}
    assert compute_advice_stats(load_store(settings))["gate_n"] == 1

    # Historie desselben Zeitpunkts unter einem anderen Modellvertrag darf
    # das Replay der neuen Kohorte nicht als Duplikat blockieren.
    fold.evidence["snapshot"] = {
        **snapshot,
        "gate_context": {**CTX, "model_contract": "profile_ar2+level_anchor=legacy"},
    }
    other = evidence_entry(fold)
    assert other and other["id"] != entry["id"]
    assert record_evidence(settings, [other])["written"] == 1
    assert record_evidence(settings, [other])["skipped"] == 1


def test_legacy_replay_settlement_is_not_gate_evidence():
    entry = _replay_entry("2026-07-05", 0.8, "win")
    assert len(advice_gate_rows({"replay": {"settlements": [entry]}})) == 1
    del entry["settlement_contract"]
    assert advice_gate_rows({"replay": {"settlements": [entry]}}) == []


def test_label_names_missing_calibration_instead_of_endless_collecting():
    """n ≥ 30 ohne Urteil heißt „ausstehend“, nicht „Sammeln (36/30)“."""
    assert gate_stage_label(GATE_STAGE_RAW, 12) == "Sammeln läuft (n=12/30)"
    assert gate_stage_label(GATE_STAGE_RAW, 36) == "Kalibrierung ausstehend (n=36)"
    assert gate_stage_label(GATE_STAGE_RAW, 0) == "Sammeln läuft (n=0/30)"


def test_all_time_brier_includes_replay_and_ab_block_stays_live(tmp_path):
    """Allzeitbilanz und Gate messen dieselbe Grundgesamtheit.

    Der A/B-Block der PIT-Kurve bleibt bewusst Live: Ein historischer
    Replay-Block würde die rohe Seite der Messung überdecken. Der Beitrag
    steht getrennt in ``replay_brier``.
    """
    live_days = ("2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13")
    settings = _mixed_store(tmp_path, replay_n=30, live_days=live_days)
    stats = compute_advice_stats(
        store=load_store(settings),
        now=dt.datetime(2026, 11, 14, tzinfo=dt.timezone.utc),
    )

    assert stats["gate_n"] == 34
    assert stats["gate_n_replay"] == 30
    assert stats["gate_n_live"] == 4
    # Allzeit-n und Allzeit-Brier zählen dieselben Zeilen.
    assert stats["n_all"] == 34
    assert stats["n_brier_all"] == 34
    assert stats["brier_all_by_source"]["verteilung"]["n"] == 34
    assert stats["replay_brier_n"] == 30
    assert stats["replay_brier"] is not None
    # A/B der PIT-Kurve: Live bleibt Live (4 Tage = 4 Zeilen).
    assert stats["brier_all_by_calibration"]["raw"]["n"] == 4
    # Der 30-Tage-Block bleibt Live-only.
    assert stats["n"] == 4


def test_days_until_full_gate_use_the_live_rate(tmp_path):
    """Ein Replay-Block ist keine Tagesrate — die Schätzung bleibt Live.

    4 Live-Zeilen über 4 Tage bis zum Stichtag = 1 Zeile/Tag; bei n=34 fehlen
    66 → 66 Tage. Mit den 30 historischen Replay-Zeilen im Nenner stünde dort
    ein Vielfaches, obwohl kein Tag mehr Live-Evidenz bringt.
    """
    from app.feedback import _estimated_days_remaining

    now = dt.datetime(2026, 11, 14, 12, 0, tzinfo=dt.timezone.utc)
    settings = _mixed_store(
        tmp_path,
        replay_n=30,
        live_days=("2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"),
    )
    store = load_store(settings)
    stats = compute_advice_stats(store=store, now=now)
    assert stats["gate_n"] == 34

    rows = advice_gate_rows(store)
    live_rows = [row for row in rows if row.get("source") != "replay"]
    expected = _estimated_days_remaining(
        live_rows, len({row["day"] for row in live_rows}), now=now
    )
    mixed = _estimated_days_remaining(rows, len({row["day"] for row in rows}), now=now)
    assert stats["estimated_days_remaining"] == expected
    # Gegenprobe: Mit den 150 historischen Tagen im Nenner stünde ein
    # Vielfaches — genau diese Verzerrung ist ausgeschlossen.
    assert mixed is not None and expected is not None and mixed > expected


def _http_settings(tmp_path: Path) -> Settings:
    """Settings mit vorhandener Static-Datei — der Server braucht sie zum Start."""
    polling = tmp_path / "polling.json"
    polling.write_text(json.dumps({"sets": {}}), encoding="utf-8")
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<html>t</html>", encoding="utf-8")
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
        static=static,
        model_fuels=("e10",),
    )


def test_replay_endpoint_contract(tmp_path, monkeypatch):
    """``POST /api/lab/replay``: 404, 400, 202, 409 — und kein zweiter Start.

    Der Endpunkt ist der einzige Weg, den ein Nutzer für die historische
    Evidenz hat; ein falscher Statuscode wäre hier kein Schönheitsfehler.
    """
    import dataclasses
    import threading
    import urllib.error
    import urllib.request

    from app.data import LiveData
    from app.server import Scheduler, make_server

    calls: list[dict] = []

    def fake_start(settings, *, from_date=None, to_date=None):
        calls.append({"from_date": from_date, "to_date": to_date})
        return {"status": "started", "job": "replay", "from_date": from_date}

    monkeypatch.setattr("app.replay_job.start_replay", fake_start)

    settings = _http_settings(tmp_path)
    data = LiveData(
        settings,
        query=lambda *_: [],
        clock=lambda: dt.datetime(2026, 11, 29, 10, 0, tzinfo=dt.timezone.utc),
    )
    data.jobs_enabled = True
    data.scheduler = Scheduler(settings)
    server = make_server(settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(path, body=None):
        request = urllib.request.Request(
            base + path,
            data=json.dumps(body or {}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.load(response), response.status
        except urllib.error.HTTPError as error:
            return json.load(error), error.code

    try:
        payload, status = post("/api/lab/replay", {"from_date": "2026-07-01"})
        assert status == 202
        assert payload["status"] == "started"
        assert calls[-1]["from_date"] == "2026-07-01"
        # Dieselbe Route unter /api/v1 (der GUI-Client präfixt so).
        payload, status = post("/api/v1/lab/replay", {"from_date": "2026-04-01"})
        assert status == 202 and calls[-1]["from_date"] == "2026-04-01"

        # Vor der Bodenkante der 12-Uhr-Regel gibt es kein Replay.
        payload, status = post("/api/lab/replay", {"from_date": "2026-01-05"})
        assert status == 400 and payload["error_code"] == "invalid_from_date"
        assert len(calls) == 2

        # Ein laufender Lauf ist ein Zustand (409), kein zweiter Start.
        monkeypatch.setattr(
            "app.replay_job.start_replay",
            lambda settings, *, from_date=None, to_date=None: {
                "status": "running",
                "job": "replay",
                "from_date": from_date,
                "progress": {"pct": 40.0, "label": "Tag 45/150 · 2026-08-14"},
            },
        )
        payload, status = post("/api/lab/replay", {"from_date": "2026-07-01"})
        assert status == 409 and payload["error_code"] == "job_already_running"

        # Ohne Job-Betrieb existiert der Knopf nicht.
        data.jobs_enabled = False
        payload, status = post("/api/lab/replay", {"from_date": "2026-07-01"})
        assert status == 404 and payload["error_code"] == "not_found"
        data.jobs_enabled = True

        # Abschaltbarer GUI-Start gilt auch hier.
        data.settings = dataclasses.replace(settings, gui_job_start=False)
        payload, status = post("/api/lab/replay", {"from_date": "2026-07-01"})
        assert status == 404 and payload["error_code"] == "not_found"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_replay_job_state_is_written_and_unlocks(tmp_path, monkeypatch):
    """Der Hintergrund-Lauf schreibt Zustand + Ergebnis und gibt die Sperre frei."""
    import dataclasses
    import threading
    import time

    from app.replay_job import replay_running, start_replay

    settings = dataclasses.replace(_settings(tmp_path), gui_job_start=True)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    done = threading.Event()

    def fake_job(settings, *, from_date=None, to_date=None, progress=None, **_):
        if progress:
            progress.phase("replay_simulate", total=1, message="1 Tag")
            progress.step(1, label="Tag 1/1 · 2026-07-01")
        done.set()
        return {
            "status": "ok",
            "days": 1,
            "folds_ok": 1,
            "folds_failed": 0,
            "actions": {"no_advice": 1},
            "skip_reasons": {"no_advice": 1},
            "decline_reasons": {"quality_gate": 1},
            "evidence": {"written": 0, "skipped": 0, "total": 0},
            "calibration": {"status": "not_applicable", "gate_n": 0},
        }

    monkeypatch.setattr("app.replay_job.run_replay_job", fake_job)

    first = start_replay(settings, from_date="2026-07-01")
    assert first["status"] == "started"
    assert done.wait(timeout=20)
    for _ in range(100):
        state = json.loads((settings.runtime / "jobs" / "replay.json").read_text())
        if state.get("state") != "running":
            break
        time.sleep(0.05)
    assert state["state"] == "success"
    assert state["last_result"]["decline_reasons"] == {"quality_gate": 1}
    assert state["runs"][-1]["from_date"] == "2026-07-01"
    assert state["runs"][-1]["status"] == "success"
    from app.data import public_job

    assert public_job(settings, "replay")["runs"][-1]["decline_reasons"] == {
        "quality_gate": 1
    }
    assert replay_running(settings) is False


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
        replay_window("2026-07-05", to_date="2026-07-04", today=dt.date(2026, 11, 29))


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
            regimes=_FIXTURE_REGIMES,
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
    # Vier Entscheidungen je Tag. Jede endet in genau einer Kategorie:
    # Evidenz oder begründeter Verzicht (z. B. „no_advice“ der Tabelle) —
    # nichts verschwindet still.
    assert result["decision_hours"] == ["08:00", "13:00", "17:00", "20:00"]
    assert sorted(result["decisions_by_hour"]) == result["decision_hours"]
    assert result["decisions"] == 4 * result["days"]
    assert (
        result["evidence_by_mode"].get("raw", 0) + sum(result["skip_reasons"].values())
        == result["decisions"]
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

    # Laufbericht: Der Store trägt beide Läufe (erster schreibt, zweiter
    # überspringt) — auditierbar, ohne den Live-Ledger zu berühren.
    store = load_store(settings)
    runs = (store.get("replay") or {}).get("runs") or []
    assert [entry["written"] for entry in runs] == [result["evidence"]["written"], 0]
    assert runs[-1]["days"] == 3
    assert "decline_reasons" in runs[-1]

    # Aufräumen: Ein Fold hinterlässt ~8 MB (Archiv, veröffentlichte
    # Prognosen, Backtest-Cache). 150–240 Tage wären sonst bis zu 2 GB toter
    # Bestand im Laufzeitordner. Erfolgreiche Folds werden entfernt;
    # gescheiterte bleiben zum Nachsehen (hier gibt es keine).
    assert not list((settings.runtime / "replay" / "folds").glob("fold-*"))


def test_replay_job_stops_immediately_when_export_is_empty(tmp_path, monkeypatch):
    """Leere Influx-Historie meldet Zeitraum/Kraftstoff/Stationen vor Fold 1."""
    from engine.config import Config

    settings = _settings(tmp_path)
    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=9)
    monkeypatch.setattr(
        "app.replay_job.load_dataset",
        lambda *_args, **_kwargs: (
            pd.DataFrame(columns=["timestamp", "station_id", "price"]),
            {"checked_station_ids": ["station-a", "station-b"]},
        ),
    )
    monkeypatch.setattr(
        "app.replay_job.run_fold",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("Fold darf nicht laufen")
        ),
    )

    result = run_replay_job(
        settings,
        from_date="2026-07-01",
        to_date="2026-07-03",
        cfg=cfg,
        today=dt.date(2026, 11, 29),
        calibrate=False,
    )

    assert result["status"] == "failed"
    assert result["error_code"] == "replay_dataset_empty"
    assert "e10" in result["detail"]
    assert "2026-07-01 bis 2026-07-03" in result["detail"]
    assert "station-a, station-b" in result["detail"]


def test_fold_evidence_reports_decline_reason(monkeypatch, tmp_path):
    """``no_advice`` wird mit Grund gezählt, nicht als verlorener Tag."""
    from engine.config import Config

    cheap = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=5)
    monkeypatch.setattr("app.refresh.engine_config", lambda settings: cheap)
    dataset = synthetic_holdout(days=40, stations=2, seed=4, start="2026-06-01")
    dataset["timestamp"] = pd.to_datetime(dataset["timestamp"], utc=True)
    origin = fold_origins("2026-07-06", "2026-07-07", cheap, origin_hours=(12.0,))[0]

    def no_influx(*_args, **_kwargs):
        raise AssertionError("Ein Replay-Fold darf InfluxDB nicht erneut aufrufen.")

    monkeypatch.setattr("export_influx.export_prices", no_influx)
    monkeypatch.setattr("export_influx.wait_until_ready", no_influx)
    monkeypatch.setattr("export_influx.load_config", no_influx)
    base_factory = _factory(dataset)

    def multi_fuel_factory(workdir):
        import dataclasses

        return dataclasses.replace(
            base_factory(workdir), model_fuels=("e10", "e5", "diesel")
        )

    fold = run_fold(
        dataset=dataset,
        settings_factory=multi_fuel_factory,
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


def test_replay_skips_only_before_confirmed_active_regime(tmp_path, monkeypatch):
    from dataclasses import replace
    from app.replay import ReplayFold
    from engine.config import Config

    settings = replace(
        _settings(tmp_path),
        regimes=(
            {
                "announced_local": "2026-10-01T13:00",
                "status": "in_force",
                "fuel": "e10",
            },
            {
                "announced_local": "2026-11-01T00:00",
                "status": "announced",
                "fuel": "e10",
            },
            {
                "announced_local": "2026-11-20T00:00",
                "status": "in_force",
                "fuel": "diesel",
            },
        ),
    )
    calls = []

    def fake_fold(**kwargs):
        origin = kwargs["origin"]
        day = origin.tz_convert(BERLIN).date().isoformat()
        calls.append(day)
        return ReplayFold(
            origin.isoformat(),
            day,
            12,
            "e10",
            "shared",
            "default",
            168,
            "voll",
            None,
            evidence={"reason": "no_advice"},
        )

    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "1")
    monkeypatch.setattr("app.replay_job.run_fold", fake_fold)
    data = pd.DataFrame(
        [{"timestamp": "2026-09-30T00:00Z", "station_id": "a", "price": 1.7}]
    )
    result = run_replay_job(
        settings,
        from_date="2026-09-30",
        to_date="2026-10-03",
        dataset=data,
        cfg=Config(),
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert calls == ["2026-10-02", "2026-10-03"]
    assert result["skip_reasons"] == {"no_advice": 2, "pre_regime": 2}
    assert result["days_ok"] == 2 and result["days_error"] == 0


def test_replay_spawn_pool_runs_folds_and_reports_errors(tmp_path, monkeypatch):
    from dataclasses import replace
    from engine.config import Config

    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "2")
    settings = replace(_settings(tmp_path), regimes=())
    data = pd.DataFrame(
        [
            {
                "timestamp": "2026-07-01T00:00Z",
                "station_id": "a",
                "price": 1.7,
                "fuel": "E10",
            }
        ]
    )

    class Progress:
        def __init__(self):
            self.steps = []

        def phase(self, *args, **kwargs):
            pass

        def step(self, count, **kwargs):
            self.steps.append(count)

        def note(self, *args, **kwargs):
            pass

        def finish(self, *args, **kwargs):
            pass

    progress = Progress()
    result = run_replay_job(
        settings,
        from_date="2026-07-01",
        to_date="2026-07-02",
        dataset=data,
        cfg=Config(),
        progress=progress,
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert result["days_ok"] + result["days_error"] == 2
    assert progress.steps == [1, 2]
    assert all(
        "mixed_bootstrap_modes" not in error["error"] for error in result["errors"]
    )


def test_mixed_station_bootstrap_modes_use_selected_station(tmp_path, monkeypatch):
    from engine.config import Config

    origin = pd.Timestamp("2026-10-02T10:00:00Z")
    points = [
        {
            "timestamp": origin.isoformat(),
            "q025": 1.5,
            "q10": 1.6,
            "q50": 1.7,
            "q90": 1.8,
            "q975": 1.9,
        }
    ]
    rows = [
        {
            "station_id": "a",
            "fuel": "e10",
            "model_kind": "profile_ar2",
            "level_anchor": "adaptive",
            "day_pair": True,
            "draws_24h": {"shared": True},
            "bootstrap_mode": "default",
            "points": points,
        },
        {
            "station_id": "b",
            "fuel": "e10",
            "model_kind": "profile_ar2",
            "level_anchor": "adaptive",
            "day_pair": True,
            "draws_24h": {"shared": True},
            "bootstrap_mode": "regime_short",
            "points": points,
        },
    ]
    monkeypatch.setattr(
        "app.refresh.refresh", lambda *args, **kwargs: {"state": "success"}
    )
    monkeypatch.setattr("app.data.publication", lambda settings: {"forecasts": rows})
    monkeypatch.setattr(
        "app.decide.evaluate_decide",
        lambda *args, **kwargs: {"primary": {"station": {"id": "b", "price_now": 1.7}}},
    )
    monkeypatch.setattr("app.feedback.load_store", lambda settings: {})
    data = pd.DataFrame(
        [
            {
                "timestamp": origin - pd.Timedelta(hours=1),
                "station_id": station,
                "price": 1.7,
            }
            for station in ("a", "b")
        ]
        + [
            {"timestamp": origin, "station_id": station, "price": price}
            for station, price in (("a", 2.1), ("b", 1.7))
        ]
    )
    fold = run_fold(
        dataset=data,
        settings_factory=lambda path: _settings(path),
        origin=origin,
        cfg=Config(),
        workdir=tmp_path / "fold",
    )
    assert fold.error is None
    assert "bootstrap=regime_short" in fold.model_contract
    assert fold.picp95 == 1.0


def test_export_includes_training_lookback_without_changing_replay_window(
    tmp_path, monkeypatch
):
    import export_influx
    from app.replay_job import load_dataset
    from dataclasses import replace

    settings = replace(_settings(tmp_path), model_days=90)
    captured = {}

    class Env:
        def validate(self):
            pass

    monkeypatch.setattr(export_influx, "load_config", lambda *args, **kwargs: Env())
    monkeypatch.setattr(
        export_influx, "station_lookup", lambda *args: {"station-a": {}}
    )
    monkeypatch.setattr(export_influx, "wait_until_ready", lambda *args, **kwargs: None)

    def export(_env, start, stop, _lookup, fuel, target, **kwargs):
        captured.update(start=start, stop=stop)
        target.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            [
                {
                    "timestamp": "2026-06-15T00:00:00Z",
                    "station_id": "station-a",
                    "fuel": fuel,
                    "price": 1.7,
                }
            ]
        ).to_csv(target, index=False, compression="gzip")
        return {"rows": 1}

    monkeypatch.setattr(export_influx, "export_prices", export)
    frame, summary = load_dataset(settings, "2026-07-01", "2026-07-03")
    assert captured["start"] == dt.datetime(2026, 4, 1, tzinfo=dt.timezone.utc)
    assert captured["stop"] == dt.datetime(2026, 7, 6, tzinfo=dt.timezone.utc)
    assert summary["history_from"] == captured["start"].isoformat()
    assert summary["history_until_exclusive"] == captured["stop"].isoformat()
    assert len(frame) == 1


def test_fold_reports_refresh_waiting_and_does_not_patch_archive(tmp_path, monkeypatch):
    from engine.config import Config
    import app.history

    original = app.history.prepare_archive
    observed = {}

    def refresh(settings, **kwargs):
        observed.update(kwargs)
        assert app.history.prepare_archive is original
        assert kwargs["offline_dataset"]["timestamp"].max() < kwargs["now"]
        return {"state": "waiting", "error_code": "insufficient_history"}

    monkeypatch.setattr("app.refresh.refresh", refresh)
    origin = pd.Timestamp("2026-07-02T10:00:00Z")
    data = pd.DataFrame(
        [
            {
                "timestamp": origin + pd.Timedelta(hours=1),
                "station_id": "a",
                "price": 1.6,
            },
            {
                "timestamp": origin - pd.Timedelta(hours=1),
                "station_id": "a",
                "price": 1.7,
            },
        ]
    )
    cfg = Config()
    fold = run_fold(
        dataset=data,
        settings_factory=lambda path: _settings(path),
        origin=origin,
        cfg=cfg,
        workdir=tmp_path / "fold",
    )
    # 0.92.0: fehlende Historie ist ein übersprungener Tag, kein Fold-Fehler.
    assert fold.error is None
    assert fold.skip_reason == "insufficient_data"
    assert "Minimum 28" in fold.skip_detail
    assert observed["offline_config"] is cfg
    assert app.history.prepare_archive is original


def test_replay_parallel_and_serial_produce_same_results(tmp_path, monkeypatch):
    from dataclasses import replace
    from engine.config import Config

    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=11)
    dataset = synthetic_holdout(days=40, stations=1, seed=3, start="2026-06-01")
    settings = replace(_factory(dataset)(tmp_path / "common"), regimes=())
    results = []
    for workers in ("1", "2"):
        monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", workers)
        s = replace(settings, data=tmp_path / f"data-{workers}")
        result = run_replay_job(
            s,
            from_date="2026-07-05",
            to_date="2026-07-06",
            dataset=dataset,
            cfg=cfg,
            calibrate=False,
            today=dt.date(2026, 11, 29),
        )
        assert result["days_ok"] == 2, result["errors"]
        assert result["days_error"] == 0
        results.append(result)
    for key in (
        "days",
        "days_ok",
        "days_error",
        "actions",
        "skip_reasons",
        "decline_reasons",
        "evidence_written",
    ):
        assert results[0][key] == results[1][key]


def test_replay_defaults_to_yesterday_and_allows_single_settled_day():
    today = dt.date(2026, 11, 29)
    assert replay_window("2026-11-28", today=today) == ("2026-11-28", "2026-11-29")
    assert replay_window("2026-11-28", to_date="2026-11-28", today=today) == (
        "2026-11-28",
        "2026-11-29",
    )
    with pytest.raises(ValueError, match="vor heute"):
        replay_window("2026-11-28", to_date="2026-11-29", today=today)


def test_spawn_worker_passes_shared_backtest_cache(tmp_path, monkeypatch):
    from app import replay_job
    from engine.config import Config

    settings = _settings(tmp_path)
    dataset = pd.DataFrame({"timestamp": ["2026-10-01T00:00Z"]})
    cache = tmp_path / "shared-cache"
    monkeypatch.setattr(replay_job, "_REPLAY_WORKER_DATA", {})
    replay_job._init_replay_worker(dataset, settings, Config(), {}, "e10", cache)
    captured = {}

    def fake_run_fold(**kwargs):
        captured.update(kwargs)
        return "fold"

    monkeypatch.setattr(replay_job, "run_fold", fake_run_fold)
    assert (
        replay_job._run_replay_worker(
            pd.Timestamp("2026-10-02T00:00Z"), tmp_path / "fold"
        )
        == "fold"
    )
    assert captured["_backtest_cache_dir"] == cache
    assert captured["settings_factory"](tmp_path / "other").model_workers == 1


@pytest.mark.parametrize("gray_zone", [False, True])
def test_shadow_score_uses_snapshot_action_when_display_is_blocked(
    tmp_path, monkeypatch, gray_zone
):
    """Gesperrte Anzeige und Shadow-Settlement dürfen nicht auseinanderlaufen."""
    from engine.config import Config

    data = synthetic_holdout(days=40, stations=1, seed=4, start="2026-06-01")
    data["timestamp"] = pd.to_datetime(data["timestamp"], utc=True)
    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=5)
    origin = fold_origins("2026-07-06", "2026-07-07", cfg, origin_hours=(12.0,))[0]
    station = str(data["station_id"].iloc[0])
    start = origin + pd.Timedelta(hours=1)
    end = origin + pd.Timedelta(hours=2)
    snapshot = {
        "id": "shadow-probe",
        "emitted_at": origin.isoformat(),
        "action": "no_advice" if gray_zone else "wait",
        "station_id": station,
        "city": "Replay-Stadt",
        "price_now": 1.70,
        "liters_assumed": 40.0,
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "p_source": "verteilung",
        "p_correct": 0.8,
        "blocking_reasons": ["m7_pending"],
        "gate_context": {},
    }
    if gray_zone:
        snapshot.update(
            {
                "decline_code": "gray_zone",
                "decline_reason": "gray zone",
                "shadow_p_wait": 0.8,
            }
        )
    primary = {
        "action": "no_advice",
        "station": {"id": station, "price_now": 1.70},
        "recommended_window": {
            "start": start.isoformat(),
            "end": end.isoformat(),
        },
    }
    monkeypatch.setattr(
        "app.replay._decide_at",
        lambda *_args, **_kwargs: ({"primary": primary}, snapshot),
    )
    fold = run_fold(
        dataset=data,
        settings_factory=_factory(data),
        origin=origin,
        cfg=cfg,
        workdir=tmp_path / "shadow-fold",
        horizons=(24,),
    )

    assert fold.error is None
    assert fold.action == "no_advice"
    if gray_zone:
        # Auch ein Ledger-no_advice mit Grauzone wird als wait-Frage bewertet.
        assert fold.evidence["reason"] == "gray_zone"
        shadow = fold.evidence["shadow"]
        assert shadow["outcome"] in ("win", "loss", "tie")
        assert fold.net_benefit_ct == pytest.approx(shadow["saving_ct"], abs=0.02)
    else:
        assert fold.evidence["action"] == "wait"
        assert fold.evidence["outcome"] in ("win", "loss", "tie")
        # Der Shadow-Score muss denselben realisierten Preis und Anker wie das
        # Settlement verwenden, nicht 0 ct wegen der gesperrten Anzeige-Aktion.
        assert fold.net_benefit_ct == pytest.approx(
            fold.evidence["saving_ct"], abs=0.02
        )
