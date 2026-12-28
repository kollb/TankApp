"""Historisches Replay als Kohorten-Evidenz (A21-B5.4).

Die Replay-Maschine gibt es seit A21-B5.3 (``app/replay.py``): pro Tag ein
Ursprung um ``TANKAPP_DECISION_HOUR``, Dateneingänge strikt **vor** dem
Ursprung, danach die unveränderte Produktionskette bis
``app.decide.evaluate_decide``. Bisher endete der Lauf aber im Bericht
(``results/replay/report.json``) — die Entscheidungen erreichten den
Advice-Ledger nie, und damit auch nicht das Kalibrierungs-Gate.

Dieses Modul schließt die Lücke:

1. **Point-in-Time je Tag**: ``day_origins`` legt je lokalem Kalendertag genau
   einen Ursprung auf ``decision_hour`` (Standard 12 Uhr = 12-Uhr-Regel).
   ``run_fold`` schneidet Historie und Live-Eingänge vor diesem Zeitpunkt;
   Preise danach dienen ausschließlich der Abrechnung.
2. **Abrechnung wie im Betrieb**: ``app.replay.fold_evidence`` übernimmt
   Snapshot-Aktion, Verteilungs-P und Fenster aus dem Ledger und rechnet mit
   derselben θ-Regel und derselben Gleichstandsregel ab wie
   ``_settle_one_snapshot``. Der Replay braucht deshalb keinen
   InfluxDB-Lesezugriff zur Abrechnungszeit.
3. **Eigener, auditierbarer Speicherbereich** ``store["replay"]``: Das Gate
   zählt Live und Replay gemeinsam (dieselbe Kohorte, derselbe
   Entscheidungsvertrag), Tagebuch und 30-Tage-Anzeige bleiben Live. Jede
   Zeile trägt ``source="replay"``.
4. **Früh-Kalibrierung automatisch**: Ab ``n ≥ 30`` läuft am Ende
   ``run_calibration`` (Isotonic + Conformal, zeitgetrennt abgenommen), das
   die vorläufige Stufe öffnet — oder mit Grund ablehnt.

Warum so viele Tage früher ``no_advice`` waren: Die Anzeige-Sperre
(``m7_pending``) fällt **nach** der Tabellenrechnung. Gemessen wird deshalb
die Tabellenaktion (``action`` im Snapshot), nicht die gesperrte Anzeige —
sonst würde sich der Replay mit der Kalibrierung selbst blockieren. Fälle
ohne Tabellenaktion bleiben ``no_advice`` und werden mit ihrem
``decline_reason`` gezählt, damit das Labor den Grund sieht.

Grenze: Der Job schreibt ausschließlich in den Replay-Bereich; er erzeugt
keine Belege, keine Episoden und keine Wallet-Zahlen. Ein Lauf mit
vorhandenen Daten überschreibt keine bestehende Zeile (Schlüssel ist der
Emit-Zeitpunkt je Station) — Wiederholungen sind idempotent.

**Pause und Fortsetzen (A21-B5.5, seit 0.93.0):** Ein Lauf über 150–240 Tage
dauert Stunden. ``request_pause`` setzt den Zustand ``pausing``; der Worker
prüft das an jedem Tages-Checkpoint (``pause_check``), rechnet den laufenden
Fold zu Ende, schreibt die Evidenz und hält an. ``run_replay_job`` legt dabei
einen **Checkpoint** an (``runtime/jobs/replay.checkpoint.json``: Fenster,
``cursor``, ``done``/``total``, ``processed_days``, Laufzähler);
``resume_replay`` setzt genau dort wieder auf — gerechnete Tage werden
übersprungen, nicht doppelt geschrieben. Der Zustand überlebt einen
Frontend-Reload, weil er in ``runtime/jobs/replay.json`` steht.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import gzip
import json
import math
import secrets
import shutil
import hashlib
import multiprocessing as mp
import os
import unicodedata
from concurrent.futures import (
    FIRST_COMPLETED,
    BrokenExecutor,
    ProcessPoolExecutor,
    wait,
)
from functools import partial
import threading
import time
from pathlib import Path
import uuid
from typing import Any, Callable

import pandas as pd

from .replay import (
    DECISION_PARAMS,
    REPLAY_SEED,
    dedupe_dataset,
    fold_origins,
    load_holdout,
    run_fold,
)

UTC = dt.timezone.utc

REPLAY_SOURCE = "replay"
# Standard ab der aktiven Regime-Kante; der Boden der 12-Uhr-Regel
# (``price_law_local`` = 2026-04-01) ist die früheste zulässige Grenze —
# Beobachtungen davor beschreiben eine andere Rechtslage.
REPLAY_FROM_DEFAULT = "2026-07-01"
REPLAY_FROM_EARLIEST = "2026-04-01"
# Obergrenze je Lauf: mehr als ein Jahr Historie ist keine Replay-Aufgabe
# mehr, sondern ein Datenexport. Der Wert ist großzügig, aber endlich.
MAX_REPLAY_DAYS = 400


def validate_from_date(value: Any, *, today: dt.date | None = None) -> str:
    """Startdatum prüfen und als ISO-Datum zurückgeben.

    Erlaubt ist der Bereich ``2026-04-01`` (Bodenkante der 12-Uhr-Regel) bis
    gestern: Der heutige Tag ist nicht abgerechnet, ein Replay darauf wäre
    eine Prognose und keine Messung. Unbekannte Formate werden abgelehnt —
    kein stiller Fallback auf „irgendwann“.
    """
    today = today or dt.date.today()
    text = str(value).strip()
    try:
        start = dt.date.fromisoformat(text)
    except ValueError:
        raise ValueError("from_date muss ein ISO-Datum (JJJJ-MM-TT) sein.") from None
    floor = dt.date.fromisoformat(REPLAY_FROM_EARLIEST)
    if start < floor:
        raise ValueError(
            f"from_date darf nicht vor {REPLAY_FROM_EARLIEST} liegen "
            "(Bodenkante der 12-Uhr-Regel)."
        )
    if start >= today:
        raise ValueError("from_date muss vor heute liegen (nur abgerechnete Tage).")
    return start.isoformat()


def replay_window(
    from_date: str,
    *,
    to_date: str | None = None,
    today: dt.date | None = None,
) -> tuple[str, str]:
    """``(first_day, last_day)`` für ``fold_origins`` — letzter Tag exklusiv.

    ``fold_origins`` iteriert ``day < stop``; der Stop ist deshalb **morgen**
    relativ zum letzten gewünschten Tag. Gestern ist der Default, weil der
    heutige Tag noch keine Abendpreise hat.
    """
    today = today or dt.date.today()
    start = dt.date.fromisoformat(validate_from_date(from_date, today=today))
    if to_date:
        try:
            stop = dt.date.fromisoformat(str(to_date).strip())
        except ValueError:
            raise ValueError("to_date muss ein ISO-Datum (JJJJ-MM-TT) sein.") from None
    else:
        stop = today - dt.timedelta(days=1)
    if stop >= today:
        raise ValueError("to_date muss vor heute liegen (nur abgerechnete Tage).")
    if stop < start:
        raise ValueError("to_date darf nicht vor from_date liegen.")
    if (stop - start).days + 1 > MAX_REPLAY_DAYS:
        raise ValueError(f"Zeitraum ist länger als {MAX_REPLAY_DAYS} Tage.")
    return start.isoformat(), (stop + dt.timedelta(days=1)).isoformat()


def day_origins(
    from_date: str,
    *,
    to_date: str | None = None,
    cfg,
    decision_hour: float = 12,
    today: dt.date | None = None,
) -> list[pd.Timestamp]:
    """Ein Point-in-Time-Ursprung je lokalem Tag um ``decision_hour``."""
    first, last = replay_window(from_date, to_date=to_date, today=today)
    return fold_origins(
        first,
        last,
        cfg,
        origin_hours=(float(decision_hour),),
    )


# Entscheidungszeitpunkte je Replay-Tag (Ortszeit). Bis 0.92.0 gab es nur
# 12:00, den Augenblick des täglichen Preissprungs: In der synthetischen
# Prüfung ergab das 30-mal ``refuel_now`` und kein einziges ``wait``. Das Gate
# hätte damit genau die Empfehlung nie geprüft, um die es geht. Die vier Zeiten
# decken Morgenspitze, Zeit nach dem Mittagssprung, Berufsverkehr und Abend ab.
# Das Modell rechnet einmal zum ersten Zeitpunkt; die übrigen nutzen denselben
# Fit, wie im Betrieb (dort läuft der Modelljob einmal am Tag).
REPLAY_DECISION_HOURS = (8.0, 13.0, 17.0, 20.0)


def later_decision_times(
    origin: pd.Timestamp, cfg, hours: tuple[float, ...] = REPLAY_DECISION_HOURS
) -> tuple[pd.Timestamp, ...]:
    """Weitere Zeitpunkte desselben Ortstags nach ``origin`` (DST-sicher)."""
    from engine.models import wall_clock_hour

    day = origin.tz_convert(cfg.timezone).normalize()
    times = (
        pd.Timestamp(wall_clock_hour(day, hour)).tz_convert("UTC") for hour in hours
    )
    return tuple(sorted(when for when in times if when > origin))


def _scratch_settings(settings, workdir):
    """Settings für einen Fold: Daten/Archiv im Arbeitsverzeichnis.

    Polling-Datei und Influx-Konfiguration bleiben die echten (der Fold
    braucht dieselbe Stationsliste), aber Veröffentlichung, Store und Cache
    landen im Scratch-Verzeichnis — der Live-Bestand bleibt unberührt.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    return dataclasses.replace(
        settings,
        data=workdir / "data",
        archive=workdir / "archive",
        model_workers=1,
    )


def load_dataset(settings, from_date: str, to_date: str, *, fuel: str = "e10"):
    """Historie aus InfluxDB exportieren und als Replay-Datensatz lesen.

    Rückgabe ``(dataset, summary)``. Der Export geht in den Laufzeitordner
    (gitignoriert) und trägt dieselben Spalten wie das Abnahmeset
    (``load_holdout``) — ein Datenformat, kein zweites Schema.
    """
    import export_influx

    start, stop = replay_window(from_date, to_date=to_date)
    env = export_influx.load_config(settings.influx_env, timeout=60)
    env.validate()
    lookup = export_influx.station_lookup(settings.polling)
    export_influx.wait_until_ready(env, timeout=30)
    target = settings.runtime / "replay" / f"history_{fuel}.csv.gz"
    # Auch der erste Fold braucht dieselbe Vorgeschichte wie der Live-Refresh.
    # Ein zusätzlicher Tag deckt die lokale Kalenderkante (DST) ab.
    export_start = dt.datetime.fromisoformat(start).replace(tzinfo=UTC) - dt.timedelta(
        days=max(0, int(settings.model_days)) + 1
    )
    # Auch der letzte Ursprung kann ein Fenster jenseits der Tagesgrenze
    # empfehlen. Zusätzliche Realisierungstage nur zur späteren Abrechnung,
    # niemals als Fold-Ursprünge oder Training nach dem jeweiligen Ursprung.
    export_stop = dt.datetime.fromisoformat(stop).replace(tzinfo=UTC) + dt.timedelta(
        days=2
    )
    try:
        summary = (
            export_influx.export_prices(
                env,
                export_start,
                export_stop,
                lookup,
                fuel,
                target,
                uuid_only=True,
            )
            or {}
        )
    except export_influx.NoDataError:
        # Zeitraum ganz vor dem ersten Livepreis: Dafür ist das Archiv da. Die
        # Exportdatei eines früheren Laufs gehört zu einem anderen Zeitraum
        # und wird hier nicht gelesen.
        summary = {"rows": 0, "open_prices": 0, "source": "influxdb"}
    try:
        if not summary.get("rows", 1):
            raise pd.errors.EmptyDataError
        frame = load_holdout(target, fuel=fuel)
    except pd.errors.EmptyDataError:
        frame = pd.DataFrame(
            columns=["timestamp", "city", "station_id", "station_name", "price", "fuel"]
        )
    except ValueError as exc:
        if "enthält keine Zeilen für" not in str(exc):
            raise
        frame = pd.DataFrame(
            columns=["timestamp", "city", "station_id", "station_name", "price", "fuel"]
        )
    summary = dict(summary)
    summary["checked_station_ids"] = [str(value) for value in lookup]
    summary["history_file"] = target.name
    summary["history_from"] = export_start.isoformat()
    summary["history_until_exclusive"] = export_stop.isoformat()
    frame, summary["archive"] = _with_archive(
        settings, frame, fuel=fuel, start=export_start, stop=export_stop
    )
    frame, summary["duplicates_removed"] = dedupe_dataset(frame)
    if summary["duplicates_removed"]:
        print(
            f"replay: {summary['duplicates_removed']} doppelte Meldungen "
            "(Station/Zeitstempel) entfernt",
            flush=True,
        )
    return frame, summary


def _with_archive(settings, frame, *, fuel: str, start, stop):
    """Archivpolls vor dem Live-Beginn je Station ergänzen (``replay_archive``).

    Ein fehlendes oder defektes Archiv darf den Lauf nicht verhindern — die
    betroffenen Tage werden dann mit Grund übersprungen. Der Zustand steht im
    Laufbericht, damit „übersprungen“ nicht ohne Erklärung bleibt.
    """
    from .config import engine_config
    from .replay_archive import archive_polls

    try:
        polls, quality = archive_polls(
            settings,
            fuel=fuel,
            start=start.date(),
            stop=stop.date(),
            live=frame,
            cfg=engine_config(settings),
        )
    except Exception as exc:
        return frame, {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    if polls.empty:
        return frame, quality
    if frame.empty:
        return polls, quality
    merged = pd.concat([polls, frame], ignore_index=True)
    return merged.sort_values("timestamp", kind="stable", ignore_index=True), quality


# Was eine Replay-Zeile vom Snapshot braucht: die Frage (Aktion, Station,
# Fenster, Preis), die Antwort (P und erwarteter Preis) und die Kohorte. Der
# volle Snapshot wiegt 5,7 KB auf der Platte und erklärt vor allem die
# Live-Kachel; bei vier Entscheidungen je Tag sprengte er die 10-MB-Grenze.
REPLAY_SNAPSHOT_FIELDS = frozenset(
    {
        "id",
        "source",
        "emitted_at",
        "action",
        "station_id",
        "station_name",
        "alt_station_id",
        "city",
        "fuel",
        "price_now",
        "liters_assumed",
        "elsewhere_economics",
        "window_start",
        "window_end",
        "window_block_start",
        "expected_price",
        "expected_min_price",
        "p_besser",
        "p_correct",
        "p_source",
        "reachable_quantile",
        "forecast_calibration_state",
        "gate_context",
    }
)


def _slim_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Nur die Felder, die eine Replay-Zeile braucht."""
    return {
        key: value
        for key, value in snapshot.items()
        if value is not None and key in REPLAY_SNAPSHOT_FIELDS
    }


def evidence_entry(
    fold, *, fuel: str = "e10", evidence: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Store-Eintrag eines Folds — oder ``None`` (mit Grund im Laufbericht).

    ``evidence`` überschreibt den rohen Tagesbeweis, z. B. mit dem des
    kalibrierten Durchgangs. Die Kohorte steht im Snapshot und im Schlüssel;
    beide Beweise eines Tages landen deshalb in getrennten Kohorten.
    """
    from .feedback import REPLAY_SETTLEMENT_CONTRACT
    from .gate_context import gate_context_key

    evidence = evidence or fold.evidence or {}
    snapshot = evidence.get("snapshot")
    if not isinstance(snapshot, dict):
        return None
    snap = _slim_snapshot({**snapshot, "source": REPLAY_SOURCE})
    # Identischer Ursprung je neuer Kohorte ist neue Evidenz, kein Duplikat
    # der Alt-Kohorte; Wiederholung desselben Vertrags bleibt idempotent.
    key = (
        f"{snap.get('emitted_at')}|{snap.get('station_id')}|{fuel}|"
        f"{gate_context_key(snap.get('gate_context'))}|{REPLAY_SETTLEMENT_CONTRACT}"
    )
    return {
        "id": "replay-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16],
        "source": REPLAY_SOURCE,
        "settlement_contract": REPLAY_SETTLEMENT_CONTRACT,
        "replay_day": fold.day,
        "replay_origin": fold.origin,
        "fuel": fuel,
        "decided_at": evidence.get("decided_at") or fold.origin,
        "snapshot_id": snap.get("id"),
        "snapshot": snap,
        "episode_id": None,
        "settled_at": evidence.get("decided_at") or fold.origin,
        "p_emit": evidence.get("p_emit"),
        "p_realized": evidence.get("p_realized"),
        "saving_ct": evidence.get("saving_ct"),
        "outcome": evidence.get("outcome"),
        "regret_eur": 0.0,
        "gate_context": snap.get("gate_context"),
        "data_quality": fold.data_quality,
        "model_contract": fold.model_contract,
    }


# Der Store hat eine harte Obergrenze (``FEEDBACK_MAX_BYTES`` = 10 MB) und
# wird bei Überschreitung fail-closed unlesbar. Eine Zeile wiegt rund 2,2 KB.
# Ein Tag liefert bis zu acht Zeilen (vier Uhrzeiten, je ``raw`` und
# ``pit_24h``); ein volles Fenster (01.04.–gestern ≈ 265 Tage) sind 2.120.
# 2.400 Zeilen belegen 5,3 MB, der Rest bleibt für den Live-Ledger.
REPLAY_MAX_SETTLEMENTS = 2400
# Nach so vielen neuen Zeilen wandert ein Zwischenstand ins Tagebuch. Ein
# Backfill rechnet Stunden; ein Neustart des Containers kostet so höchstens
# diese Zeilen statt den ganzen Lauf.
REPLAY_FLUSH_ROWS = 10
REPLAY_MAX_RUNS = 50


def record_evidence(
    settings,
    entries: list[dict[str, Any]],
    *,
    now: dt.datetime | None = None,
    run: dict[str, Any] | None = None,
    saved: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Replay-Evidenz idempotent in ``store["replay"]`` schreiben.

    Schlüssel ist ``id`` (Emit-Zeitpunkt + Station + Kraftstoff + Kohorte +
    Settlement-Vertrag): Ein zweiter Lauf derselben Kohorte fügt nichts
    doppelt hinzu und überschreibt keine bestehende Zeile. Ein neuer Vertrag
    kann dieselbe Historie kohortenrein erneut abrechnen.

    ``run`` schreibt einen knappen Laufbericht nach ``replay["runs"]``
    (Zeitraum, Tage, geschriebene/übersprungene Zeilen). Beide Bereiche sind
    gedeckelt: Ein Replay darf den Live-Ledger nicht in die 10-MB-Grenze
    treiben. ``saved`` sind die Zähler der Zwischenstände desselben Laufs; der
    Bericht nennt die Summe.
    """
    from .feedback import REPLAY_SETTLEMENT_CONTRACT, locked_store

    now = now or dt.datetime.now(UTC)
    written = int((saved or {}).get("written", 0))
    skipped = int((saved or {}).get("skipped", 0))
    with locked_store(settings) as store:
        replay = store.setdefault(
            "replay",
            {"schema_version": 1, "settlements": [], "runs": []},
        )
        known = {
            str(entry.get("id"))
            for entry in replay.get("settlements") or []
            if entry.get("id")
        }
        for entry in entries:
            if not entry or not entry.get("id"):
                continue
            if entry["id"] in known:
                skipped += 1
                continue
            replay["settlements"].append(entry)
            known.add(entry["id"])
            written += 1
        if run is not None:
            runs = list(replay.get("runs") or [])
            runs.append(
                {
                    **run,
                    "written": written,
                    "skipped": skipped,
                    "recorded_at": now.isoformat(),
                }
            )
            replay["runs"] = runs[-REPLAY_MAX_RUNS:]
        # Zeilen aus 0.92.0 tragen noch den vollen Snapshot (5,8 KB). 800 davon
        # neben einem neuen Backfill brächten den Speicher an die Grenze.
        for entry in replay["settlements"]:
            if isinstance(entry.get("snapshot"), dict):
                entry["snapshot"] = _slim_snapshot(entry["snapshot"])
        # Zwischenstände kommen in der Reihenfolge der Rechenprozesse an.
        settlements = sorted(
            replay.get("settlements") or [],
            key=lambda item: (
                str(
                    item.get("decided_at")
                    or item.get("replay_origin")
                    or item.get("replay_day")
                    or ""
                ),
                str(item.get("id") or ""),
            ),
        )
        replay["settlements"] = settlements
        if len(settlements) > REPLAY_MAX_SETTLEMENTS:
            # Zuerst weichen Zeilen eines alten Vertrags: Das Gate zählt sie
            # nicht mehr. Danach die ältesten — die jüngste Historie ist die
            # nächste an der aktuellen Regime-Kante.
            settlements.sort(
                key=lambda item: (
                    item.get("settlement_contract") == REPLAY_SETTLEMENT_CONTRACT,
                    str(item.get("replay_day") or ""),
                )
            )
            replay["settlements"] = settlements[-REPLAY_MAX_SETTLEMENTS:]
            replay["truncated"] = True
        replay["updated_at"] = now.isoformat()
        replay["source"] = REPLAY_SOURCE
        store["replay"] = replay
    return {"written": written, "skipped": skipped, "total": written + skipped}


def _hour_label(hour: float) -> str:
    return f"{int(hour):02d}:{int(round((hour % 1) * 60)):02d}"


def shadow_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Schattenwertung der Grauzone: Hätte Warten so oft gelohnt wie gesagt?"""
    from .feedback import shadow_statistics

    return shadow_statistics([(row.get("p"), row.get("outcome")) for row in rows])


def hourly_calibration(
    rows: list[tuple[str, str, float, float]],
) -> dict[str, dict[str, dict[str, Any]]]:
    """Vorhergesagt gegen eingetroffen je Kohorte und Uhrzeit.

    Ein Modell gilt den ganzen Tag. Passt P morgens und liegt abends daneben,
    mittelt der Gesamtwert das weg. Hier steht es getrennt.
    """
    groups: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for mode, hour, p, outcome in rows:
        groups.setdefault((mode, hour), []).append((p, outcome))
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for (mode, hour), pairs in sorted(groups.items()):
        n = len(pairs)
        mean_p = sum(p for p, _ in pairs) / n
        rate = sum(outcome for _, outcome in pairs) / n
        out.setdefault(mode, {})[hour] = {
            "n": n,
            "mean_p": round(mean_p, 4),
            "hit_rate": round(rate, 4),
            "bias": round(rate - mean_p, 4),
        }
    return out


def replay_gate_summary(
    store: dict[str, Any], *, now: dt.datetime | None = None
) -> dict:
    """Gate-Stand des Stores (Live + Replay gemeinsam, nach Stufe)."""
    from .feedback import compute_advice_stats

    stats = compute_advice_stats(store, now=now or dt.datetime.now(UTC))
    return {
        "gate_n": stats.get("gate_n") or 0,
        "gate_n_live": stats.get("gate_n_live") or 0,
        "gate_n_replay": stats.get("gate_n_replay") or 0,
        "replay_n": stats.get("replay_n") or 0,
        "replay_days": stats.get("replay_days") or 0,
        "calibrated": bool(stats.get("calibrated")),
        "calibrated_early": bool(stats.get("calibrated_early")),
        "release_ready": bool(stats.get("release_ready")),
        "gate_stage": stats.get("gate_stage"),
        "gate_stage_label": stats.get("gate_stage_label"),
        "gate_status": stats.get("gate_status"),
        "brier_score": stats.get("brier_score"),
        "estimated_days_remaining": stats.get("estimated_days_remaining"),
        "early_calibration": stats.get("early_calibration"),
    }


# Spawn statt Fork aus dem Web-Thread: keine geerbten Locks und kein
# gleichzeitiges Patchen der globalen Datenquelle in mehreren Threads.
_REPLAY_WORKER_DATA: dict[str, Any] = {}


def _init_replay_worker(
    dataset,
    settings,
    cfg,
    params,
    fuel,
    backtest_cache_dir,
    decision_hours=REPLAY_DECISION_HOURS,
):
    _REPLAY_WORKER_DATA.update(
        dataset=dataset,
        settings=settings,
        cfg=cfg,
        params=params,
        fuel=fuel,
        backtest_cache_dir=backtest_cache_dir,
        decision_hours=decision_hours,
    )


def _run_replay_worker(origin, workdir):
    state = _REPLAY_WORKER_DATA
    settings = dataclasses.replace(state["settings"], model_workers=1)
    return run_fold(
        dataset=state["dataset"],
        settings_factory=partial(_scratch_settings, settings),
        origin=origin,
        cfg=state["cfg"],
        workdir=workdir,
        params=state["params"],
        fuel=state["fuel"],
        _backtest_cache_dir=state["backtest_cache_dir"],
        calibrated_pass=True,
        later_decisions=later_decision_times(
            origin, state["cfg"], state["decision_hours"]
        ),
    )


def _lost_fold(origin, exc: BaseException, *, cfg, decision_hour: float, fuel: str):
    """Fold ohne Ergebnis: Der Prozess ist gestorben oder antwortet nicht."""
    from .replay import ReplayFold, error_detail

    return ReplayFold(
        origin=origin.isoformat(),
        day=origin.tz_convert(cfg.timezone).date().isoformat(),
        origin_hour=decision_hour,
        fuel=fuel,
        pooling="shared",
        model_contract="unknown",
        horizon_hours=168,
        data_quality="unknown",
        regime_ref=None,
        error=f"{type(exc).__name__}: {exc}",
        error_detail=error_detail(exc, "worker"),
    )


# So viele Prozessabbrüche verträgt der Einzelbetrieb, bevor der Rest als
# verloren gilt — ein dauerhaft zu kleiner Speicher soll nicht stundenlang
# neue Prozesse starten.
REPLAY_MAX_WORKER_LOSSES = 5


def _run_pool(
    pending,
    make_pool,
    submit,
    collect,
    lost,
    *,
    note=None,
    pause_check=None,
    window=None,
) -> bool:
    """Folds im Pool rechnen; ein gestorbener Prozess kostet nur seinen Tag.

    ``ProcessPoolExecutor`` ist nach einem Prozess-Tod (OOM-Killer) als Ganzes
    unbrauchbar und meldet **alle** offenen Tage als Fehler. Offene Tage laufen
    deshalb einzeln in einem frischen Pool weiter; erst wer dort noch einmal
    stirbt, gilt als verloren.

    ``pause_check`` macht den Lauf **kooperativ pausierbar**: Es werden nur so
    viele Tage gleichzeitig abgegeben, wie ``window`` erlaubt; nach jedem
    fertigen Tag wird geprüft, ob angehalten werden soll. Dann geht kein
    neuer Tag mehr in den Pool, die **laufenden** Folds rechnen ihren Tag
    zu Ende und werden wie immer gespeichert (``collect``) — kein Abschuss
    mitten in einem Schreibvorgang. Rückgabe ``True`` heißt: am Checkpoint
    angehalten; die nicht gestarteten Tage rechnet der nächste Aufruf ab dem
    gespeicherten Cursor.
    """
    items = list(pending)
    if not items:
        return False
    paused = False
    remaining: list = []
    pool = make_pool(None)
    size = max(1, int(window or len(items)))
    try:
        queue = list(items)
        in_flight: dict[Any, tuple] = {}
        while queue or in_flight:
            # Erst auffüllen, dann prüfen: Ein angefordertes Anhalten wirkt
            # am nächsten Tages-Checkpoint, nie mitten in einem Fold.
            while queue and len(in_flight) < size and not paused:
                if pause_check is not None and pause_check():
                    paused = True
                    break
                index, origin = queue.pop(0)
                try:
                    in_flight[submit(pool, index, origin)] = (index, origin)
                except BrokenExecutor:
                    # Stirbt schon der erste Prozess, lehnt der Pool jede
                    # weitere Aufgabe ab. Auch diese Tage laufen einzeln weiter.
                    remaining.append((index, origin))
            if not in_flight:
                break
            done, _ = wait(list(in_flight), return_when=FIRST_COMPLETED)
            for future in done:
                index, origin = in_flight.pop(future)
                try:
                    fold = future.result()
                except BrokenExecutor:
                    remaining.append((index, origin))
                    continue
                except Exception as exc:
                    fold = lost(origin, exc)
                collect(index, fold)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if not remaining:
        return paused
    remaining.sort(key=lambda item: item[0])
    if note and not paused:
        # Bei angefordertem Halt ist die Einzelrunde keine Rettungsaktion —
        # die restlichen Tage rechnet der nächste Aufruf ab dem Cursor.
        note(
            f"Rechenprozess abgebrochen (vermutlich Speicher) — {len(remaining)} "
            "Tage laufen einzeln weiter"
        )
    losses = 0
    pool = make_pool(1)
    try:
        for index, origin in remaining:
            if pause_check is not None and pause_check():
                paused = True
                break
            if losses >= REPLAY_MAX_WORKER_LOSSES:
                exc = RuntimeError("worker_lost: Rechenprozess mehrfach abgebrochen")
                collect(index, lost(origin, exc))
                continue
            try:
                fold = submit(pool, index, origin).result()
            except BrokenExecutor as exc:
                losses += 1
                fold = lost(origin, exc)
                pool.shutdown(wait=True, cancel_futures=True)
                pool = make_pool(1)
            except Exception as exc:
                fold = lost(origin, exc)
            collect(index, fold)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return paused


# RAM-Deckel für den NAS-Betrieb. Jeder Fold lädt den vorbereiteten Datensatz
# (Spawn: eigener Prozess, keine geteilte copy-on-write-Seite) und schreibt
# ~8 MB Zwischenstand; vier gleichzeitige Folds waren auf einem NAS mit 4 GB
# die Grenze, ab der der OOM-Killer den Job abräumte. Zwei Prozesse halten den
# Speicherbedarf klein und bringen gegenüber seriell noch den Cache-Gewinn.
REPLAY_WORKERS_DEFAULT_CAP = 2
REPLAY_WORKERS_HARD_CAP = 4


def replay_workers() -> int:
    """Worker-Zahl des Replay-Jobs — konservativ für den NAS (RAM-Schutz).

    Ohne Überschreibung höchstens :data:`REPLAY_WORKERS_DEFAULT_CAP` Prozesse
    und nie mehr als die halbe CPU-Zahl (mindestens einer). Ein explizites
    ``TANKAPP_REPLAY_WORKERS`` gilt bis :data:`REPLAY_WORKERS_HARD_CAP`:
    Mehr Prozesse als das bringen gegenüber dem Tages-Cache keinen Laufzeit-
    Gewinn, kosten aber RAM pro Fold.
    """
    from .model_jobs import available_cpu_count

    try:
        value = int(os.environ.get("TANKAPP_REPLAY_WORKERS", "0"))
    except ValueError:
        value = 0
    cpus = available_cpu_count()
    if value > 0:
        return max(1, min(REPLAY_WORKERS_HARD_CAP, value))
    return max(1, min(REPLAY_WORKERS_DEFAULT_CAP, max(1, cpus // 2)))


def active_regime_start(settings, fuel: str, now: dt.datetime):
    """Nur bestätigte, bereits wirksame Kanten der aktuellen Kohorte."""
    from .gate_context import regime_ref_for
    from zoneinfo import ZoneInfo

    ref, _ = regime_ref_for(fuel, now, getattr(settings, "regimes", ()))
    if not ref:
        return None
    stamp = dt.datetime.fromisoformat(ref)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=ZoneInfo("Europe/Berlin"))
    return pd.Timestamp(stamp).tz_convert("UTC")


def run_replay_job(
    settings,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    dataset: pd.DataFrame | None = None,
    settings_factory: Callable[[Any], Any] | None = None,
    progress=None,
    fuel: str = "e10",
    calibrate: bool = True,
    cfg=None,
    params: dict[str, Any] | None = None,
    today: dt.date | None = None,
    decision_hours: tuple[float, ...] = REPLAY_DECISION_HOURS,
    pause_check: Callable[[], bool] | None = None,
    checkpoint: dict[str, Any] | None = None,
    on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
    n_workers: int | None = None,
) -> dict[str, Any]:
    """Replay über die Historie, Evidenz in den Store, Kalibrierung danach.

    ``dataset``/``settings_factory`` sind für Tests und den synthetischen
    Lauf da; im Betrieb kommt der Datensatz aus InfluxDB und die
    Fold-Settings aus den laufenden Einstellungen (nur Daten/Archiv
    umgelenkt).

    ``pause_check`` (A21-B5.5) prüft zwischen zwei Tagen, ob angehalten
    werden soll: Der laufende Tag wird zu Ende gerechnet, seine Evidenz
    geschrieben und der Stand als ``paused`` zurückgegeben — kein harter
    Abbruch mitten im Schreibvorgang. ``checkpoint`` setzt genau dort wieder
    auf: Bereits abgerechnete Tage stehen in ``processed_days`` und werden
    nicht ein zweites Mal gerechnet oder überschrieben. ``on_checkpoint``
    meldet nach jedem Tag ``{cursor, done, total}`` (Live-Cursor im
    Job-Zustand).
    """
    from .config import engine_config
    from .feedback import gate_row_from

    from_date = from_date or REPLAY_FROM_DEFAULT
    cfg = cfg or engine_config(settings)
    decision_hours = tuple(sorted(float(hour) for hour in decision_hours))
    decision_hour = decision_hours[0]
    origins = day_origins(
        from_date,
        to_date=to_date,
        cfg=cfg,
        decision_hour=decision_hour,
        today=today,
    )
    if not origins:
        return {
            "status": "invalid_window",
            "detail": "kein abgerechneter Tag im Zeitraum",
            "from_date": from_date,
            "days": 0,
        }
    # Letzter eingeschlossener Tag — auch dann festgehalten, wenn der Aufrufer
    # kein ``to_date`` nannte: Ein pausierter Lauf darf nach dem Fortsetzen
    # nicht plötzlich ein anderes (mit dem Kalender gewachsenes) Fenster haben.
    _, window_stop = replay_window(from_date, to_date=to_date, today=today)
    last_day = (dt.date.fromisoformat(window_stop) - dt.timedelta(days=1)).isoformat()
    total = len(origins)
    resumed = _checkpoint_state(checkpoint)
    prior_active = resumed.active_seconds
    started = resumed.started or dt.datetime.now(UTC)
    started_clock = time.monotonic()
    run_id = resumed.run_id or uuid.uuid4().hex[:12]
    factory = settings_factory or (lambda workdir: _scratch_settings(settings, workdir))
    workdir = settings.runtime / "replay" / "folds" / run_id
    # Shared only within this run. Fingerprints guard cache hits, while atomic
    # file replacement makes concurrent writers safe (misses may still race).
    backtest_cache_dir = workdir / "backtest-cache"

    export_summary: dict[str, Any] = {}
    if dataset is None:
        if progress:
            progress.phase("replay_export", total=1, message="Historie exportieren")
        try:
            dataset, export_summary = load_dataset(
                settings,
                from_date,
                to_date
                or ((today or dt.date.today()) - dt.timedelta(days=1)).isoformat(),
                fuel=fuel,
            )
        except Exception as exc:
            if progress:
                progress.finish(
                    "waiting",
                    f"replay_export_failed: {type(exc).__name__}: {str(exc)[:200]}",
                )
            return {
                "status": "waiting",
                "error_code": "influx_unavailable",
                "detail": f"{type(exc).__name__}: {exc}",
                "from_date": from_date,
                "days": 0,
            }

    def empty_dataset_result() -> dict[str, Any]:
        checked = export_summary.get("checked_station_ids") or []
        checked_text = (
            ", ".join(checked[:20]) if checked else "keine Stations-IDs ermittelt"
        )
        period_end = (
            to_date or origins[-1].tz_convert(cfg.timezone).date().isoformat()
            if origins
            else to_date or from_date
        )
        detail = (
            f"Keine gültigen Daten für Kraftstoff {fuel} im Zeitraum "
            f"{from_date} bis {period_end}; geprüfte Stationen "
            f"({len(checked)}): {checked_text}. "
            f"Quelle: runtime/replay/history_{fuel}.csv.gz."
        )
        if progress:
            progress.finish("failed", detail)
        finished = dt.datetime.now(UTC)
        return {
            "status": "failed",
            "error_code": "replay_dataset_empty",
            "detail": detail,
            "run_id": run_id,
            "started_at": started.isoformat(),
            "finished_at": finished.isoformat(),
            "duration_s": round(time.monotonic() - started_clock, 2),
            "from_date": from_date,
            "to_date": period_end,
            "fuel": fuel,
            "days": total,
            "days_total": total,
            "days_ok": 0,
            "days_error": total,
            "evidence_written": 0,
            "evidence_skipped": 0,
            "skip_reasons": {},
            "decline_reasons": {},
            "errors": [{"error": detail}],
            "export": export_summary,
        }

    if not isinstance(dataset, pd.DataFrame) or dataset.empty:
        return empty_dataset_result()
    dataset = dataset.copy()
    dataset["timestamp"] = pd.to_datetime(
        dataset["timestamp"], utc=True, errors="coerce"
    )
    dataset["price"] = pd.to_numeric(dataset["price"], errors="coerce")
    dataset = dataset.dropna(subset=["timestamp", "station_id"])
    # Meldungen ohne Preis bleiben: Sie beenden wie im Livebetrieb die
    # Gültigkeit des vorherigen Preises (``run_fold``, ``engine/data.py``).
    if dataset["price"].isna().all():
        return empty_dataset_result()

    actions: dict[str, int] = dict(resumed.actions)
    reasons: dict[str, int] = dict(resumed.reasons)
    declines: dict[str, int] = dict(resumed.declines)
    entries: list[dict[str, Any]] = []
    saved = {"written": 0, "skipped": 0, **resumed.saved}
    errors: list[dict[str, Any]] = list(resumed.errors)
    skipped_days: list[dict[str, Any]] = list(resumed.skipped_days)
    calibration_notes: dict[str, int] = dict(resumed.calibration_notes)
    calibrated_errors: list[dict[str, Any]] = list(resumed.calibrated_errors)
    decision_errors: list[dict[str, Any]] = list(resumed.decision_errors)
    entries_by_mode: dict[str, int] = dict(resumed.entries_by_mode)
    archive_days: set[str] = set(resumed.archive_days)
    fold_days: set[str] = set(resumed.fold_days)
    decisions_by_hour: dict[str, dict[str, int]] = {
        hour: dict(counts) for hour, counts in resumed.decisions_by_hour.items()
    }
    shadow_rows: list[dict[str, Any]] = list(resumed.shadow_rows)
    scored_rows: list[tuple[str, str, float, float]] = list(resumed.scored_rows)
    # Schon abgerechnete Tage des Checkpoints: kein zweiter Durchlauf, keine
    # zweite Zählung, kein Überschreiben vorhandener Zeilen.
    processed_days: set[str] = set(resumed.processed_days)
    completed = resumed.completed
    if progress:
        progress.phase(
            "replay_simulate",
            total=total,
            completed=completed,
            message=f"{total} Tage Punkt für Punkt nachrechnen"
            + (f" · {completed} bereits gerechnet" if completed else ""),
        )
    now = (
        dt.datetime.combine(today, dt.time.max, tzinfo=UTC)
        if today
        else dt.datetime.now(UTC)
    )
    regime_start = active_regime_start(settings, fuel, now)
    # Ab hier je Station: echte Polls statt nachgestellter Archivpreise.
    live_rows = (
        dataset.loc[dataset["source"].astype(str).str.lower() == "influxdb"]
        if "source" in dataset.columns
        else dataset.iloc[:0]
    )
    live_start = (
        live_rows.groupby(live_rows["station_id"].astype(str))["timestamp"]
        .min()
        .to_dict()
    )

    pending = []
    for index, origin in enumerate(origins, start=1):
        day = origin.tz_convert(cfg.timezone).date().isoformat()
        if day in processed_days:
            # Checkpoint: Dieser Tag ist abgerechnet und im Ledger — ein
            # zweiter Durchlauf würde nur Zeit kosten (und Zähler doppeln).
            continue
        if regime_start is not None and origin < regime_start:
            reasons["pre_regime"] = reasons.get("pre_regime", 0) + 1
            completed += 1
            processed_days.add(day)
            if progress:
                progress.step(
                    completed,
                    label=f"Tag {completed}/{total} · {day} · übersprungen (pre_regime)",
                )
        else:
            pending.append((index, origin))

    def run_counters() -> dict[str, Any]:
        """Zähler des Laufs, JSON-fest — Grundlage des Pause-Checkpoints.

        Der Checkpoint ist die Wahrheit für „was ist schon gerechnet“: Ohne
        diese Zähler begänne ein fortgesetzter Lauf bei 0 und der Laufbericht
        verlöre die Tage vor der Pause.
        """
        return {
            "actions": dict(actions),
            "reasons": dict(reasons),
            "declines": dict(declines),
            "saved": dict(saved),
            "errors": list(errors),
            "skipped_days": list(skipped_days),
            "calibration_notes": dict(calibration_notes),
            "calibrated_errors": list(calibrated_errors),
            "decision_errors": list(decision_errors),
            "entries_by_mode": dict(entries_by_mode),
            "archive_days": sorted(archive_days),
            "fold_days": sorted(fold_days),
            "decisions_by_hour": {
                hour: dict(counts) for hour, counts in decisions_by_hour.items()
            },
            "shadow_rows": list(shadow_rows),
            "scored_rows": [list(row) for row in scored_rows],
        }

    def tally(fold, evidence):
        """Zähler des Laufberichts — je Entscheidung, nicht je Tag."""
        action = evidence.get("action") or "no_advice"
        actions[action] = actions.get(action, 0) + 1
        gray = evidence.get("shadow")
        when = pd.Timestamp(evidence.get("decided_at") or fold.origin)
        hour = when.tz_convert(cfg.timezone).strftime("%H:%M")
        slot = decisions_by_hour.setdefault(hour, {})
        name = "gray_zone" if gray else action
        slot[name] = slot.get(name, 0) + 1
        if gray:
            shadow_rows.append(gray)
        if isinstance(evidence.get("snapshot"), dict):
            return
        reason = str(evidence.get("reason") or "no_evidence")
        reasons[reason] = reasons.get(reason, 0) + 1
        # Warum die Tabelle schwieg, ist die eigentliche Frage: Der
        # ``decline_reason`` steht im Snapshot und wird hier gezählt, damit der
        # Laufbericht "kein Vorteil ≥ θ" von "keine Daten" trennt — sonst
        # bleibt ``no_advice`` eine leere Antwort. Die Grauzone hat ihren
        # eigenen Grund und eine Schattenwertung (``gray_zone_shadow``).
        decline = evidence.get("decline_reason")
        if decline and not gray:
            declines[str(decline)] = declines.get(str(decline), 0) + 1

    def keep(fold, evidence):
        """Abgerechnete Entscheidung als Store-Zeile vormerken."""
        row = evidence_entry(fold, fuel=fuel, evidence=evidence)
        if row is None:
            return
        scored = gate_row_from(row["snapshot"], row)
        if scored is not None:
            when = pd.Timestamp(row["decided_at"]).tz_convert(cfg.timezone)
            mode = str(scored["context"].get("calibration_mode") or "unknown")
            scored_rows.append(
                (mode, when.strftime("%H:%M"), scored["p"], scored["outcome"])
            )
        station = str(row["snapshot"].get("station_id") or "")
        first_live = live_start.get(station)
        from_archive = (
            first_live is None or pd.Timestamp(row["decided_at"]) < first_live
        )
        row["price_basis"] = "archive" if from_archive else "live"
        if from_archive:
            archive_days.add(fold.day)
        mode = str((row.get("gate_context") or {}).get("calibration_mode") or "unknown")
        entries_by_mode[mode] = entries_by_mode.get(mode, 0) + 1
        entries.append(row)

    def collect(index, fold):
        nonlocal completed
        completed += 1
        processed_days.add(fold.day)
        fold_dir = workdir / f"fold-{index:04d}"
        if fold.error:
            errors.append(
                {
                    "day": fold.day,
                    "error": fold.error,
                    **(fold.error_detail or {}),
                }
            )
            reasons["fold_error"] = reasons.get("fold_error", 0) + 1
        elif fold.skip_reason:
            reasons[fold.skip_reason] = reasons.get(fold.skip_reason, 0) + 1
            skipped_days.append(
                {
                    "day": fold.day,
                    "reason": fold.skip_reason,
                    "detail": fold.skip_detail,
                }
            )
        else:
            fold_days.add(fold.day)
            if fold.calibration_note:
                calibration_notes[fold.calibration_note] = (
                    calibration_notes.get(fold.calibration_note, 0) + 1
                )
                if fold.calibration_note.startswith("calibrated_pass_failed"):
                    calibrated_errors.append(
                        {
                            "day": fold.day,
                            "error": fold.calibration_note,
                            **(fold.error_detail or {}),
                        }
                    )
            for evidence in fold.raw_evidence():
                tally(fold, evidence)
                keep(fold, evidence)
            for evidence in fold.calibrated_evidence():
                keep(fold, evidence)
            decision_errors.extend(
                {
                    "day": fold.day,
                    "error": "{type}: {message}".format(**failed["detail"]),
                    **failed["detail"],
                }
                for failed in (*fold.raw_evidence(), *fold.calibrated_evidence())
                if failed.get("reason") == "decision_error"
            )
            if len(entries) >= REPLAY_FLUSH_ROWS:
                try:
                    interim = record_evidence(settings, entries, saved=saved)
                except Exception as exc:
                    # Die Zeilen bleiben im Speicher; der nächste
                    # Zwischenstand oder das Laufende schreibt sie.
                    if progress:
                        progress.note(
                            f"Zwischenstand nicht gespeichert: {type(exc).__name__}",
                            sticky=False,
                        )
                else:
                    saved.update(written=interim["written"], skipped=interim["skipped"])
                    entries.clear()
        # Ein Fold hinterlässt ~8 MB (Archiv-Kopie, veröffentlichte Prognosen,
        # Backtest-Cache). 150–240 Tage wären sonst bis zu 2 GB toter Bestand
        # im Laufzeitordner. Aufgeräumt wird **nach** dem Lesen der Evidenz und
        # nur nach Erfolg — ein fehlgeschlagener Fold bleibt zum Nachsehen.
        if not fold.error:
            shutil.rmtree(fold_dir, ignore_errors=True)
        if progress:
            label = f"Tag {completed}/{total} · {fold.day}"
            if fold.skip_reason:
                label += f" · übersprungen ({fold.skip_reason})"
            if fold.error:
                label += " · Fehler"
                progress.note(f"{label}: {fold.error[:160]}", sticky=False)
            progress.step(completed, label=label)
        if on_checkpoint is not None:
            # Live-Cursor im Job-Zustand: Auch ein harter Prozess-Tod verliert
            # so höchstens den laufenden Tag, nicht den ganzen Stand.
            try:
                on_checkpoint({"cursor": fold.day, "done": completed, "total": total})
            except Exception:
                pass

    def pause_result() -> dict[str, Any]:
        """Am Tages-Checkpoint anhalten — alles Gerechnete ist persistiert.

        Reihenfolge ist Absicht: erst die offenen Evidenzzeilen schreiben,
        dann den Checkpoint, dann den Fortschritt auf ``paused`` setzen. Ein
        Abbruch dazwischen hinterlässt höchstens einen Lauf ohne Checkpoint —
        nie einen Checkpoint mit noch nicht geschriebener Evidenz.
        """
        pause_at = dt.datetime.now(UTC)
        active_seconds = round(prior_active + time.monotonic() - started_clock, 2)
        if entries:
            try:
                flushed = record_evidence(settings, entries, saved=saved)
            except Exception as exc:
                if progress:
                    progress.note(
                        f"Pause-Zwischenstand nicht gespeichert: {type(exc).__name__}",
                        sticky=False,
                    )
            else:
                saved.update(written=flushed["written"], skipped=flushed["skipped"])
                entries.clear()
        errors.sort(key=lambda error: error.get("day") or "")
        skipped_days.sort(key=lambda row: row.get("day") or "")
        cursor = max(processed_days) if processed_days else None
        payload = {
            "schema_version": 1,
            "from_date": from_date,
            "to_date": last_day,
            "fuel": fuel,
            "decision_hours": list(decision_hours),
            "run_id": run_id,
            "started_at": started.isoformat(),
            "active_seconds": active_seconds,
            "total": total,
            "done": completed,
            "cursor": cursor,
            "processed_days": sorted(processed_days),
            "paused_at": pause_at.isoformat(),
            **run_counters(),
        }
        write_checkpoint(settings, payload)
        if progress:
            progress.suspend(
                "paused",
                f"Pausiert bei {cursor or '—'} (Tag {completed}/{total})",
            )
        return {
            "status": "paused",
            "run_id": run_id,
            "from_date": from_date,
            "to_date": last_day,
            "fuel": fuel,
            "started_at": started.isoformat(),
            "paused_at": pause_at.isoformat(),
            "cursor": cursor,
            "done": completed,
            "total": total,
            "active_seconds": active_seconds,
            "days": total,
            "days_total": total,
            "days_ok": len(fold_days),
            "days_error": len(errors),
            "folds_ok": len(fold_days),
            "folds_failed": len(errors),
            "evidence": dict(saved),
            "evidence_written": saved.get("written", 0),
            "evidence_skipped": saved.get("skipped", 0),
            "actions": dict(sorted(actions.items())),
            "skip_reasons": dict(sorted(reasons.items())),
            "decline_reasons": dict(sorted(declines.items())),
            "errors": errors[-20:],
            "degraded": [],
        }

    # ``n_workers`` ist der Weg des externen Workers: Der NAS-deckel
    # (``replay_workers``, RAM-Schutz mit harter Obergrenze 4) gilt für den
    # NAS-Prozess, nicht für einen dedizierten Rechner mit 16 Kernen. Der
    # Worker meldet seine empfohlene Zahl selbst (cpu_count - 2); ohne
    # Vorgabe bleibt es beim bisherigen NAS-Verhalten — kein stiller Wechsel.
    try:
        requested = int(n_workers) if n_workers else 0
    except (TypeError, ValueError):
        requested = 0
    workers = min(requested or replay_workers(), len(pending)) if pending else 1
    paused_here = False
    # Custom factories are frequently closures supplied by test/CLI callers;
    # they cannot be pickled and deliberately keep the serial path.
    if workers <= 1 or settings_factory is not None:
        for index, origin in pending:
            if pause_check is not None and pause_check():
                # Kooperativer Halt: Der vorige Tag ist fertig und persistiert,
                # der nächste beginnt nicht mehr. Kein Abschuss mitten im Fold.
                paused_here = True
                break
            fold = run_fold(
                dataset=dataset,
                settings_factory=factory,
                origin=origin,
                cfg=cfg,
                workdir=workdir / f"fold-{index:04d}",
                params=params or DECISION_PARAMS,
                fuel=fuel,
                _backtest_cache_dir=backtest_cache_dir,
                calibrated_pass=True,
                later_decisions=later_decision_times(origin, cfg, decision_hours),
            )
            collect(index, fold)
    else:

        def make_pool(size):
            return ProcessPoolExecutor(
                max_workers=size or workers,
                mp_context=mp.get_context("spawn"),
                initializer=_init_replay_worker,
                initargs=(
                    dataset,
                    settings,
                    cfg,
                    params or DECISION_PARAMS,
                    fuel,
                    backtest_cache_dir,
                    decision_hours,
                ),
            )

        paused_here = _run_pool(
            pending,
            make_pool,
            lambda pool, index, origin: pool.submit(
                _run_replay_worker, origin, workdir / f"fold-{index:04d}"
            ),
            collect,
            partial(_lost_fold, cfg=cfg, decision_hour=decision_hour, fuel=fuel),
            note=(lambda text: progress.note(text)) if progress else None,
            pause_check=pause_check,
            window=workers,
        )
    shutil.rmtree(backtest_cache_dir, ignore_errors=True)
    if paused_here:
        return pause_result()
    entries.sort(
        key=lambda entry: (entry.get("decided_at") or "", entry.get("id") or "")
    )
    errors.sort(key=lambda error: error.get("day") or "")
    skipped_days.sort(key=lambda row: row.get("day") or "")
    # Jeder Tag steht in genau einer Spalte: gerechnet, übersprungen, Fehler.
    days_skipped = total - len(fold_days) - len(errors)
    # Ausfälle, die keinen Tag als Fehler zählen, das Ergebnis aber schmälern.
    # Sie enden nicht als „success“, sonst fiele das fehlende Archiv erst auf,
    # wenn das Gate Wochen später immer noch zu wenig Fälle hat.
    archive_error = (export_summary.get("archive") or {}).get("error")
    degraded = []
    if archive_error:
        degraded.append(f"Archiv nicht lesbar ({archive_error})")
    if calibrated_errors:
        degraded.append(
            f"kalibrierter Durchgang an {len(calibrated_errors)} Tagen gescheitert"
        )
    if decision_errors:
        degraded.append(f"{len(decision_errors)} Entscheidungen gescheitert")
    breakdown = {
        "days_skipped": days_skipped,
        "days_archive": len(archive_days),
        "decisions": sum(actions.values()),
        "decision_hours": [_hour_label(hour) for hour in decision_hours],
        "decisions_by_hour": {
            hour: dict(sorted(counts.items()))
            for hour, counts in sorted(decisions_by_hour.items())
        },
        "calibration_by_hour": hourly_calibration(scored_rows),
        "gray_zone_shadow": shadow_summary(shadow_rows),
        "evidence_by_mode": dict(sorted(entries_by_mode.items())),
        "calibrated_pass": dict(sorted(calibration_notes.items())),
        "skipped_days": skipped_days[-20:],
        "calibrated_errors": calibrated_errors[-20:],
        "decision_errors": decision_errors[-20:],
        "degraded": degraded,
    }

    if progress:
        progress.phase(
            "replay_store", total=1, message="Evidenz in den Ledger schreiben"
        )
    stored = record_evidence(
        settings,
        entries,
        saved=saved,
        run={
            "run_id": run_id,
            "started_at": started.isoformat(),
            "finished_at": dt.datetime.now(UTC).isoformat(),
            "duration_s": round(time.monotonic() - started_clock, 2),
            "fuel": fuel,
            "from_date": from_date,
            "to_date": origins[-1].date().isoformat() if origins else None,
            "days": total,
            "days_total": total,
            "days_ok": len(fold_days),
            "days_error": len(errors),
            "folds_ok": len(fold_days),
            "folds_failed": len(errors),
            "actions": dict(sorted(actions.items())),
            "skip_reasons": dict(sorted(reasons.items())),
            "decline_reasons": dict(sorted(declines.items())),
            "errors": errors[-20:],
            **breakdown,
        },
    )

    calibration: dict[str, Any] | None = None
    if calibrate:
        from .calibration_job import run_calibration

        if progress:
            progress.phase("calibration", total=1, message="Früh-Kalibrierung prüfen")
        calibration = run_calibration(settings, progress=None)
        if progress:
            progress.step(
                1,
                label=(
                    f"{calibration.get('status')} · n={calibration.get('gate_n', 0)}"
                ),
            )

    summary = {
        "status": "ok",
        "run_id": run_id,
        "started_at": started.isoformat(),
        "finished_at": dt.datetime.now(UTC).isoformat(),
        "duration_s": round(time.monotonic() - started_clock, 2),
        "fuel": fuel,
        "source": REPLAY_SOURCE,
        "from_date": from_date,
        "to_date": (origins[-1].date().isoformat() if origins else None),
        "days": total,
        "days_total": total,
        "days_ok": len(fold_days),
        "days_error": len(errors),
        "folds_ok": len(fold_days),
        "folds_failed": len(errors),
        "errors": errors[:20],
        **breakdown,
        "actions": dict(sorted(actions.items())),
        "skip_reasons": dict(sorted(reasons.items())),
        "decline_reasons": dict(
            sorted(declines.items(), key=lambda item: (-item[1], item[0]))
        ),
        "evidence": stored,
        "evidence_written": stored["written"],
        "evidence_skipped": stored["skipped"],
        "export": export_summary,
        "calibration": calibration,
        "seed": REPLAY_SEED,
    }
    from .feedback import load_store

    try:
        summary["gate"] = replay_gate_summary(load_store(settings))
    except Exception as exc:
        summary["gate"] = {"error": f"{type(exc).__name__}: {exc}"}
    if progress:
        gate = summary.get("gate") or {}
        message = f"{stored['written']} Replay-Zeilen geschrieben"
        if days_skipped:
            message += f" · {days_skipped} Tage übersprungen"
        if errors:
            message += f" · {len(errors)} Fold-Fehler"
        message += (
            f" · n={gate.get('gate_n', 0)} "
            f"(live {gate.get('gate_n_live', 0)} / replay {gate.get('gate_n_replay', 0)}) · "
            f"{gate.get('gate_stage_label') or gate.get('gate_stage') or 'Stufe unbekannt'}"
        )
        message += "".join(f" · {text}" for text in degraded)
        progress.finish("partial" if errors or degraded else "success", message)
    return summary


# --- Job-Betrieb (Labor-Knopf) -------------------------------------------
#
# Der Replay hat keinen Kalenderplatz: Er läuft auf Anforderung, meldet sich
# über dieselbe Fortschrittsdatei wie die Intervall-Jobs und schreibt seinen
# Zustand nach ``runtime/jobs/replay.json`` (``public_job`` liest dort).
REPLAY_JOB = "replay"

# Aufschlüsselung eines Laufs. Dieselbe Liste geht in das Ergebnis und in das
# Protokoll für das Labor; vorher fehlten dort die Werte je Uhrzeit.
RUN_BREAKDOWN_FIELDS = (
    "days_skipped",
    "days_archive",
    "decisions",
    "decision_hours",
    "decisions_by_hour",
    "calibration_by_hour",
    "gray_zone_shadow",
    "evidence_by_mode",
    "calibrated_pass",
    "skipped_days",
    "calibrated_errors",
    "decision_errors",
    "degraded",
)
# RLock statt Lock: ``reclaim_orphaned_replay`` läuft auch *innerhalb*
# gesperrter Abschnitte (Pause/Fortsetzen/Status) und schreibt dabei über
# ``write_job_state`` denselben Lock — mit einem plain Lock war genau das
# ein Deadlock (Review B10). Rekursion ist hier ehrlich: derselbe Thread
# hält die Sperre bereits.
_REPLAY_LOCK = threading.RLock()
# Eine Import-Transaktion zu einer Zeit: Evidence-Commit, Checkpoint und
# Job-Ende sind eine CAS-Einheit (Review B7) — parallele Importe desselben
# oder zweier Worker dürfen einander nicht mit halben Ständen überholen.
_IMPORT_LOCK = threading.RLock()
# Bundle-Aufbau serialisieren (Singleflight): Der Export aus Influx ist der
# teure Teil; parallele Bundle-Abrufe warten und lesen danach den Cache.
_BUNDLE_BUILD_LOCK = threading.Lock()
_REPLAY_ACTIVE = threading.Event()
# Kooperativer Pause-Wunsch (A21-B5.5). Das Event wirkt im laufenden Thread;
# der ``pausing``-Stand in ``replay.json`` ist derselbe Wunsch für alle, die
# gerade nicht im Speicher nachsehen (zweiter Prozess, Diagnose am Terminal).
_PAUSE = threading.Event()

# Zustände, die einen lebenden Schreiber erwarten (``pausing`` rechnet noch).
REPLAY_LIVE_STATES = ("running", "pausing")
REPLAY_CHECKPOINT = "replay.checkpoint.json"


@dataclasses.dataclass
class _ResumeState:
    """Wiederhergestellte Zähler eines pausierten Laufs.

    Nur eine Übergabeform: Der Checkpoint wird JSON gelesen und hier defensiv
    in die Typen gebracht, die ``run_replay_job`` erwartet. Ist der Checkpoint
    unlesbar, bleibt alles auf dem Startwert — ein Lauf beginnt dann von vorn,
    statt an einem halben Zustand zu scheitern.
    """

    run_id: str | None = None
    started: dt.datetime | None = None
    active_seconds: float = 0.0
    completed: int = 0
    processed_days: tuple[str, ...] = ()
    actions: dict[str, int] = dataclasses.field(default_factory=dict)
    reasons: dict[str, int] = dataclasses.field(default_factory=dict)
    declines: dict[str, int] = dataclasses.field(default_factory=dict)
    saved: dict[str, int] = dataclasses.field(default_factory=dict)
    errors: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    skipped_days: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    calibration_notes: dict[str, int] = dataclasses.field(default_factory=dict)
    calibrated_errors: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    decision_errors: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    entries_by_mode: dict[str, int] = dataclasses.field(default_factory=dict)
    archive_days: tuple[str, ...] = ()
    fold_days: tuple[str, ...] = ()
    decisions_by_hour: dict[str, dict[str, int]] = dataclasses.field(
        default_factory=dict
    )
    shadow_rows: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    scored_rows: tuple[tuple[str, str, float, float], ...] = ()


def _int_map(value: Any) -> dict[str, int]:
    if not isinstance(value, dict):
        return {}
    return {
        str(key): int(item)
        for key, item in value.items()
        if isinstance(item, (int, float)) and not isinstance(item, bool)
    }


def _row_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _str_tuple(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


def _checkpoint_state(checkpoint: dict[str, Any] | None) -> _ResumeState:
    """Checkpoint lesen — unbekannte oder kaputte Felder fallen auf Startwerte."""
    if not isinstance(checkpoint, dict):
        return _ResumeState()
    state = _ResumeState()
    run_id = checkpoint.get("run_id")
    state.run_id = str(run_id) if isinstance(run_id, str) and run_id else None
    started = checkpoint.get("started_at")
    if isinstance(started, str):
        try:
            state.started = dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
        except ValueError:
            state.started = None
        if state.started is not None and state.started.tzinfo is None:
            state.started = state.started.replace(tzinfo=UTC)
    try:
        state.active_seconds = max(0.0, float(checkpoint.get("active_seconds") or 0))
    except (TypeError, ValueError):
        state.active_seconds = 0.0
    try:
        state.completed = max(0, int(checkpoint.get("done") or 0))
    except (TypeError, ValueError):
        state.completed = 0
    state.processed_days = _str_tuple(checkpoint.get("processed_days"))
    state.actions = _int_map(checkpoint.get("actions"))
    state.reasons = _int_map(checkpoint.get("reasons"))
    state.declines = _int_map(checkpoint.get("declines"))
    state.saved = {
        key: value
        for key, value in _int_map(checkpoint.get("saved")).items()
        if key in ("written", "skipped")
    }
    state.errors = _row_list(checkpoint.get("errors"))
    state.skipped_days = _row_list(checkpoint.get("skipped_days"))
    state.calibration_notes = _int_map(checkpoint.get("calibration_notes"))
    state.calibrated_errors = _row_list(checkpoint.get("calibrated_errors"))
    state.decision_errors = _row_list(checkpoint.get("decision_errors"))
    state.entries_by_mode = _int_map(checkpoint.get("entries_by_mode"))
    state.archive_days = _str_tuple(checkpoint.get("archive_days"))
    state.fold_days = _str_tuple(checkpoint.get("fold_days"))
    hours = checkpoint.get("decisions_by_hour")
    if isinstance(hours, dict):
        state.decisions_by_hour = {
            str(hour): _int_map(counts) for hour, counts in hours.items()
        }
    state.shadow_rows = _row_list(checkpoint.get("shadow_rows"))
    scored = checkpoint.get("scored_rows")
    if isinstance(scored, list):
        rows: list[tuple[str, str, float, float]] = []
        for row in scored:
            if (
                isinstance(row, list)
                and len(row) == 4
                and isinstance(row[0], str)
                and isinstance(row[1], str)
                and isinstance(row[2], (int, float))
                and isinstance(row[3], (int, float))
            ):
                rows.append((row[0], row[1], float(row[2]), float(row[3])))
        state.scored_rows = tuple(rows)
    return state


def checkpoint_path(settings):
    return settings.runtime / "jobs" / REPLAY_CHECKPOINT


def read_checkpoint(settings) -> dict[str, Any] | None:
    """Gespeicherter Pause-Stand — ``None``, wenn es keinen (lesbaren) gibt.

    Erkannt wird der Stand an seiner Struktur (``from_date`` +
    ``processed_days``-Liste), **nicht** an gefüllten Tagen: Wer sofort nach
    dem Start pausiert, hat noch keinen Tag gerechnet. Ein Checkpoint mit
    leerer Tagesliste ist trotzdem ein gültiger Stand — ohne diese Regel
    stünde der Lauf auf ``paused``, „Fortsetzen“ meldete „nichts
    fortzusetzen“ und ein neuer Start wäre gesperrt: eine Sackgasse.
    """
    try:
        import json

        value = json.loads(checkpoint_path(settings).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(value, dict):
        return None
    if not isinstance(value.get("from_date"), str) or not value.get("from_date"):
        return None
    if not isinstance(value.get("processed_days"), list):
        return None
    return value


def write_checkpoint(settings, payload: dict[str, Any]) -> dict[str, Any]:
    """Checkpoint atomar schreiben (Leser sehen nie eine halbe Datei)."""
    from polling_plan import atomic_json

    path = checkpoint_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, payload)
    return payload


def clear_checkpoint(settings) -> None:
    try:
        checkpoint_path(settings).unlink(missing_ok=True)
    except OSError:
        pass


def _read_job_state(settings) -> dict[str, Any]:
    path = settings.runtime / "jobs" / f"{REPLAY_JOB}.json"
    try:
        import json

        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def _write_job_state_locked(settings, **fields: Any) -> dict[str, Any]:
    """Job-Zustand atomar schreiben — Aufrufer hält ``_REPLAY_LOCK``."""
    from polling_plan import atomic_json

    path = settings.runtime / "jobs" / f"{REPLAY_JOB}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    current = _read_job_state(settings)
    for key, value in fields.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    atomic_json(path, current)
    return current


def write_job_state(settings, **fields: Any) -> dict[str, Any]:
    """Job-Zustand atomar schreiben (dieselbe Datei wie die Intervall-Jobs).

    Der Lock verhindert, dass ein Pause-Wunsch (``pausing``) und das Ende
    eines Laufs (``success``/``failed``) einander überschreiben: Lesen,
    Ändern und Schreiben sind eine Einheit.
    """
    with _REPLAY_LOCK:
        return _write_job_state_locked(settings, **fields)


def reclaim_orphaned_replay(settings) -> dict[str, Any]:
    """Verwaister ``running``/``pausing``-Stand → ``interrupted``.

    Der Replay läuft als Thread im Server, nicht als Worker-Prozess. Stirbt
    der Container, bleibt ``runtime/jobs/replay.json`` sonst auf ``running``
    stehen — die GUI zeigt dauerhaft „Läuft …“ und der Start-Knopf bleibt
    gesperrt. ``pausing`` ist derselbe Geist mit anderem Etikett: Wer
    anhalten *will*, rechnet noch. ``pid`` und der Thread-Flag entscheiden,
    ob der Schreiber noch lebt.
    """
    from .progress import reclaim_orphaned_running

    state = _read_job_state(settings)
    if (
        str(state.get("execution") or "") == "remote"
        and str(state.get("state") or "") in REPLAY_LIVE_STATES
    ):
        # Ein Remote-Lauf hat keinen Schreiber-Thread und keine PID auf dem
        # NAS — der generische Weg würde ihn sofort als Geist verbuchen.
        # Lebendig ist er, solange der zugewiesene (oder Ziel-)Worker einen
        # frischen Heartbeat/Fortschritt hat; danach ist er ehrlich
        # ``interrupted`` (der Worker kann sich neu verbinden und der Lauf
        # wird neu gestellt statt für immer „läuft“ zu zeigen).
        if _remote_job_alive(settings, state):
            return state
        return _interrupt_remote_job(settings, state)
    return reclaim_orphaned_running(
        settings, REPLAY_JOB, thread_alive=_REPLAY_ACTIVE.is_set()
    )


def replay_running(settings) -> bool:
    """Läuft gerade ein Replay? (Prozess-Flag **oder** ehrlicher Job-Stand.)

    ``pausing`` zählt als laufend: Der Lauf rechnet den aktuellen Tag noch zu
    Ende. Nur ``paused`` ist ein Stand, den „Fortsetzen“ aufgreift.
    """
    if _REPLAY_ACTIVE.is_set():
        return True
    state = reclaim_orphaned_replay(settings)
    return str(state.get("state") or "") in REPLAY_LIVE_STATES


def _claim_run_locked() -> bool:
    """Lauf-Sperre setzen — Aufrufer hält ``_REPLAY_LOCK``."""
    if _REPLAY_ACTIVE.is_set():
        return False
    _REPLAY_ACTIVE.set()
    _PAUSE.clear()
    return True


def _claim_run() -> bool:
    """Lauf-Sperre setzen — ``True``, wenn dieser Aufruf sie bekommt."""
    with _REPLAY_LOCK:
        return _claim_run_locked()


def _release_run(settings, final_state: str) -> None:
    """Lauf-Sperre freigeben und einen knapp zu späten Pause-Wunsch abfangen.

    Hält der Lauf bereits seinen Endzustand, darf ein parallel eingetroffenes
    ``pausing`` ihn nicht überdecken: Beides passiert unter demselben Lock,
    also entweder vorher (dann schreibt der Lauf den Endzustand) oder
    nachher (dann sieht :func:`request_pause` längst „nicht mehr laufend“).
    """
    with _REPLAY_LOCK:
        current = str(_read_job_state(settings).get("state") or "")
        if current in REPLAY_LIVE_STATES:
            _write_job_state_locked(
                settings, state=final_state, pause_requested_at=None
            )
        _PAUSE.clear()
        _REPLAY_ACTIVE.clear()


def start_replay(
    settings,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    wait: bool = False,
    restart: bool = False,
    target_worker_id: str | None = None,
) -> dict[str, Any]:
    """Replay asynchron starten (Labor-Knopf, ``POST /api/lab/replay``).

    ``wait=True`` ist der Weg der Kommandozeile
    (``data-tools/run_replay.py --backfill``): derselbe Lauf mit demselben
    Zustand und Protokoll, der Aufruf kehrt erst nach dem Ende zurück.

    Doppelstart ist ein Zustand, kein Fehler: ``status="running"`` samt
    laufendem Fortschritt — die GUI pollt ohnehin dieselbe Datei. Ein
    **pausierter** Lauf wird nicht stillschweigend von vorn gestartet: Der
    Aufruf meldet ``status="paused"`` (409 in der API) und verweist auf
    „Fortsetzen“. ``restart=True`` ist der bewusste Neuanfang (Checkpoint
    verwerfen); die bereits geschriebene Evidenz bleibt idempotent, es wird
    keine Zeile doppelt angelegt.
    """
    from_date = validate_from_date(from_date or REPLAY_FROM_DEFAULT)
    if to_date is not None:
        replay_window(from_date, to_date=to_date)
    if target_worker_id:
        # Remote: kein Thread auf dem NAS, derselbe Job-Zustand. ``wait``
        # gilt nur für den CLI-Weg und wird remote ignoriert (der Aufrufer
        # pollt den Fortschritt wie die GUI).
        return start_remote_replay(
            settings,
            from_date=from_date,
            to_date=to_date,
            target_worker_id=str(target_worker_id),
            restart=restart,
        )
    if replay_running(settings):
        from .progress import read_progress

        return {
            "status": "running",
            "job": REPLAY_JOB,
            "from_date": from_date,
            "progress": read_progress(settings, REPLAY_JOB),
        }
    state = reclaim_orphaned_replay(settings)
    if str(state.get("state") or "") == "paused" and not restart:
        return {
            "status": "paused",
            "job": REPLAY_JOB,
            "from_date": from_date,
            "cursor": state.get("cursor"),
            "done": state.get("done"),
            "total": state.get("total"),
            "paused_at": state.get("paused_at"),
            "error_code": "job_paused",
        }
    if not _claim_run():
        return {"status": "running", "job": REPLAY_JOB, "from_date": from_date}
    # Frischer Lauf: ein alter Checkpoint gehört zu einem anderen Fenster und
    # würde sonst Tage als „schon gerechnet“ überspringen.
    clear_checkpoint(settings)
    write_job_state(
        settings,
        state="running",
        started_at=dt.datetime.now(UTC).isoformat(),
        finished_at=None,
        error_code=None,
        error_detail=None,
        from_date=from_date,
        to_date=to_date,
        cursor=None,
        done=0,
        total=None,
        paused_at=None,
        pause_requested_at=None,
        resumed_at=None,
        pid=os.getpid(),
    )
    thread = threading.Thread(
        target=_run_replay_thread,
        args=(settings, from_date, to_date),
        name="tankapp-replay",
        daemon=True,
    )
    thread.start()
    if wait:
        thread.join()
        job = _read_job_state(settings)
        return {
            "status": job.get("state"),
            "job": REPLAY_JOB,
            "from_date": from_date,
            "error_code": job.get("error_code"),
            "error_detail": job.get("error_detail"),
            "result": job.get("last_result"),
        }
    return {"status": "started", "job": REPLAY_JOB, "from_date": from_date}


def request_pause(settings) -> dict[str, Any]:
    """Pause anfordern — kooperativ, idempotent, ohne Abschuss.

    Der Worker prüft den Wunsch am nächsten Tages-Checkpoint: Der laufende
    Tag wird zu Ende gerechnet und persistiert, dann wechselt der Zustand
    nach ``paused``. Bis dahin steht ``pausing`` — ehrlich, weil noch
    gerechnet wird.

    Rückgabe ``status``: ``pausing`` (angenommen bzw. schon unterwegs),
    ``paused`` (war schon angehalten) oder ``not_running`` (nichts zu
    pausieren). ``already=True`` unterscheidet den wiederholten Aufruf.
    """
    # Aufräumen vor der Sperre (s. ``resume_replay``): Der Stale-Remote-Fall
    # darf nicht unter gehaltener Sperre in denselben Lock zurücklaufen.
    reclaim_orphaned_replay(settings)
    with _REPLAY_LOCK:
        state = _read_job_state(settings)
        current = str(state.get("state") or "idle")
        if current == "pausing":
            return {
                "status": "pausing",
                "job": REPLAY_JOB,
                "already": True,
                "cursor": state.get("cursor"),
                "done": state.get("done"),
                "total": state.get("total"),
                "pause_requested_at": state.get("pause_requested_at"),
            }
        if current == "paused":
            return {
                "status": "paused",
                "job": REPLAY_JOB,
                "already": True,
                "cursor": state.get("cursor"),
                "done": state.get("done"),
                "total": state.get("total"),
                "paused_at": state.get("paused_at"),
            }
        if str(state.get("execution") or "") == "remote" and current == "running":
            # Remote-Pause: Kein Flag im NAS-Prozess nötig — der Worker liest
            # den Wunsch aus Heartbeat-/Progress-Antwort (``pausing``) und
            # hält an seinem Tages-Checkpoint an. Der Zustand ist derselbe,
            # die GUI zeigt denselben Ablauf (``running → pausing → paused``).
            requested_at = dt.datetime.now(UTC).isoformat()
            _write_job_state_locked(
                settings,
                state="pausing",
                pause_requested_at=requested_at,
            )
            return {
                "status": "pausing",
                "job": REPLAY_JOB,
                "execution": "remote",
                "already": False,
                "pause_requested_at": requested_at,
                "cursor": state.get("cursor"),
                "done": state.get("done"),
                "total": state.get("total"),
            }
        if not _REPLAY_ACTIVE.is_set():
            return {
                "status": "not_running",
                "job": REPLAY_JOB,
                "error_code": "not_running",
                "state": current,
            }
        requested_at = dt.datetime.now(UTC).isoformat()
        _PAUSE.set()
        _write_job_state_locked(
            settings,
            state="pausing",
            pause_requested_at=requested_at,
            cursor=state.get("cursor"),
            done=state.get("done"),
            total=state.get("total"),
        )
    return {
        "status": "pausing",
        "job": REPLAY_JOB,
        "already": False,
        "pause_requested_at": requested_at,
        "cursor": state.get("cursor"),
        "done": state.get("done"),
        "total": state.get("total"),
    }


def resume_replay(settings, *, wait: bool = False) -> dict[str, Any]:
    """Pausierten Lauf ab dem gespeicherten Cursor fortsetzen.

    Ohne Checkpoint gibt es nichts fortzusetzen (``nothing_to_resume``);
    läuft bereits etwas, bleibt es bei ``running`` (kein zweiter Schreiber).
    Bereits gerechnete Tage stehen im Checkpoint und werden nicht erneut
    berechnet.
    """
    checkpoint = read_checkpoint(settings)
    # Aufräumen **vor** der Sperre: Ein verwaister Stand (Prozess tot,
    # Worker weg) fällt sonst unter der Sperre auf — mit RLock wäre das
    # zwar kein Deadlock mehr, aber die Reihenfolge bleibt die lesbare.
    reclaim_orphaned_replay(settings)
    with _REPLAY_LOCK:
        state = _read_job_state(settings)
        if _REPLAY_ACTIVE.is_set():
            return {
                "status": "running",
                "job": REPLAY_JOB,
                "error_code": "job_already_running",
            }
        if str(state.get("execution") or "") == "remote":
            # Remote-Fortsetzen: kein Thread, nur erneut in die Warteschlange.
            # ``paused`` **und** ``interrupted`` sind fortsetzbar — der
            # Status meldet ``resumable`` für beide, und der Checkpoint
            # (falls vorhanden) geht mit dem Bundle an den Worker. Ohne
            # Checkpoint (Pause/ Abbruch vor dem ersten Tag) beginnt der
            # Lauf als frischer Versuch mit neuer Identität.
            if str(state.get("state") or "") not in ("paused", "interrupted"):
                return {
                    "status": "running",
                    "job": REPLAY_JOB,
                    "error_code": "job_already_running",
                }
            if not _claim_run_locked():
                return {
                    "status": "running",
                    "job": REPLAY_JOB,
                    "error_code": "job_already_running",
                }
            fresh = (
                checkpoint is None and str(state.get("state") or "") == "interrupted"
            )
            return _queue_remote_job_locked(settings, state, checkpoint, fresh=fresh)
        if checkpoint is None:
            return {
                "status": "nothing_to_resume",
                "job": REPLAY_JOB,
                "error_code": "nothing_to_resume",
                "state": state.get("state") or "idle",
            }
        if not _claim_run_locked():
            return {
                "status": "running",
                "job": REPLAY_JOB,
                "error_code": "job_already_running",
            }
    from_date = str(checkpoint.get("from_date") or REPLAY_FROM_DEFAULT)
    to_date = checkpoint.get("to_date")
    resumed_at = dt.datetime.now(UTC).isoformat()
    write_job_state(
        settings,
        state="running",
        resumed_at=resumed_at,
        paused_at=None,
        pause_requested_at=None,
        finished_at=None,
        error_code=None,
        error_detail=None,
        from_date=from_date,
        to_date=to_date,
        cursor=checkpoint.get("cursor"),
        done=checkpoint.get("done"),
        total=checkpoint.get("total"),
        pid=os.getpid(),
    )
    # Der Checkpoint bleibt bis zum regulären Ende liegen. Stirbt der Prozess
    # mitten im fortgesetzten Lauf, ist er zwar älter als der Live-Cursor in
    # ``replay.json`` — ein erneutes Fortsetzen rechnet dann höchstens ein paar
    # Tage erneut. Das ist der Preis dafür, dass ein Checkpoint nie Zähler
    # verspricht, die er nicht hat (Evidenz bleibt idempotent).
    thread = threading.Thread(
        target=_run_replay_thread,
        args=(settings, from_date, to_date, checkpoint),
        name="tankapp-replay",
        daemon=True,
    )
    thread.start()
    if wait:
        thread.join()
        job = _read_job_state(settings)
        return {
            "status": job.get("state"),
            "job": REPLAY_JOB,
            "from_date": from_date,
            "result": job.get("last_result"),
        }
    return {
        "status": "resumed",
        "job": REPLAY_JOB,
        "from_date": from_date,
        "to_date": to_date,
        "cursor": checkpoint.get("cursor"),
        "done": checkpoint.get("done"),
        "total": checkpoint.get("total"),
        "resumed_at": resumed_at,
    }


def replay_status(settings) -> dict[str, Any]:
    """Status des Replay-Laufs: Zustand, Fortschritt, Cursor, Pause-Zeitpunkt.

    Der Endpunkt ersetzt keinen Poll auf ``GET /api/v1/jobs`` — er ist die
    knappe, autoritative Sicht für Pause/Fortsetzen. ``cursor`` ist der
    zuletzt abgerechnete Tag, ``done``/``total`` der Fortschritt, ``resumable``
    sagt, ob „Fortsetzen“ etwas zu tun hätte.
    """
    from .progress import read_progress

    state = reclaim_orphaned_replay(settings)
    current = str(state.get("state") or "idle")
    checkpoint = read_checkpoint(settings) or {}
    cursor = state.get("cursor") or checkpoint.get("cursor")
    done = state.get("done")
    if done is None:
        done = checkpoint.get("done")
    total = state.get("total")
    if total is None:
        total = checkpoint.get("total")
    progress = None
    if current in (*REPLAY_LIVE_STATES, "paused"):
        try:
            progress = read_progress(settings, REPLAY_JOB)
        except Exception:
            progress = None
    return {
        "job": REPLAY_JOB,
        "state": current,
        "status": current,
        "progress": progress,
        "cursor": cursor,
        "done": done,
        "total": total,
        "paused_at": state.get("paused_at"),
        "pause_requested_at": state.get("pause_requested_at"),
        "resumed_at": state.get("resumed_at"),
        "from_date": state.get("from_date") or checkpoint.get("from_date"),
        "to_date": state.get("to_date") or checkpoint.get("to_date"),
        "fuel": checkpoint.get("fuel"),
        "resumable": bool(checkpoint) and current not in REPLAY_LIVE_STATES,
        "checkpoint": (
            {
                "cursor": checkpoint.get("cursor"),
                "done": checkpoint.get("done"),
                "total": checkpoint.get("total"),
                "paused_at": checkpoint.get("paused_at"),
            }
            if checkpoint
            else None
        ),
        "error_code": state.get("error_code"),
        "error_detail": state.get("error_detail"),
        # Remote (externer Worker): Wo läuft der Lauf? Die GUI zeigt Ziel- und
        # zugewiesenen Worker; lokal bleibt alles ``None``/``local``.
        "execution": state.get("execution") or "local",
        "target_worker_id": state.get("target_worker_id"),
        "assigned_worker_id": state.get("assigned_worker_id"),
        "worker_hostname": state.get("worker_hostname"),
        "job_id": state.get("job_id"),
        "plan_key": state.get("plan_key"),
        "calibration_pending": bool(state.get("calibration_pending")),
    }


# --- Externer Worker (Zero-Repo-Replay-Offloading) ----------------------------
# Derselbe Job-Zustand (``replay.json``/``replay.progress.json``), ein anderer
# Schreiber: Der Worker rechnet in einem temporären Ordner und meldet
# Fortschritt/Evidenz über die Endpunkte in ``app/server.py``. Der GUI sieht
# keinen Unterschied — ``execution="remote"`` ist ein Zusatzfeld, kein zweiter
# Statuskanal.
REMOTE_STALE_SECONDS = 120
REMOTE_SCHEMA_VERSION = 1
# Obergrenze einer Import-Lieferung: Ein Segment (bis zur Pause oder bis zum
# Ende) trägt höchstens so viele Zeilen wie der Store-Deckel des Replays.
REMOTE_MAX_ENTRIES = 10_000


def _canonical_json(payload: Any) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    ).encode("utf-8")


def _json_safe(payload: Any) -> Any:
    """JSON-runde Trip — entfernt Pfade/Timestamps, die nicht serialisieren."""
    return json.loads(_canonical_json(payload))


def replay_schema_hash() -> str:
    """Identität des Evidenz-Schemas (Feldliste + Settlement-Vertrag)."""
    from .feedback import REPLAY_SETTLEMENT_CONTRACT

    core = {
        "schema_version": REMOTE_SCHEMA_VERSION,
        "snapshot_fields": sorted(REPLAY_SNAPSHOT_FIELDS),
        "settlement_contract": REPLAY_SETTLEMENT_CONTRACT,
    }
    return hashlib.sha256(_canonical_json(core)).hexdigest()[:24]


def dataset_hash(records: list[dict[str, Any]]) -> str:
    """Hash über den Datensatz-Träger (vor der Kompression/Übertragung)."""
    return hashlib.sha256(_canonical_json(records)).hexdigest()


def bundle_hash(core: dict[str, Any], records_digest: str) -> str:
    """Integrität des Bundles: Manifest-Kern + Datensatz-Hash."""
    payload = {"core": core, "dataset_hash": records_digest}
    return hashlib.sha256(_canonical_json(payload)).hexdigest()


def result_hash(
    entries: list[dict[str, Any]],
    summary: Any,
    checkpoint: Any,
    *,
    job_id: str,
    plan_key: str,
    bundle_digest: str,
) -> str:
    """Integrität des Ergebnis-Bundles (Evidenz + Bericht + Checkpoint)."""
    payload = {
        "job_id": job_id,
        "plan_key": plan_key,
        "bundle_hash": bundle_digest,
        "entries": entries,
        "summary": summary,
        "checkpoint": checkpoint,
    }
    return hashlib.sha256(_canonical_json(payload)).hexdigest()


def _polling_hash(settings) -> str:
    """Hash über den Polling-Stand (Stationen/Zeitreihen-Katalog des NAS)."""
    try:
        raw = Path(settings.polling).read_bytes()
    except (OSError, TypeError, ValueError):
        return ""
    return hashlib.sha256(raw).hexdigest()[:24]


def _config_hash(config: Any) -> str:
    return hashlib.sha256(_canonical_json(config)).hexdigest()[:24]


def _decision_probability_product_mode() -> str:
    """Publizierter Entscheidungs-Modus (Code-Standard, 0.95.0 Entkopplung).

    Der Modus hängt am Code, nicht an den Settings: ``app.refresh`` wählt
    ihn je Veröffentlichung (Platt nur mit valide m Fit, sonst ehrlich
    ``decoupled``). Für den Plan-Key zählt der Zielmodus — er entscheidet,
    welche P-Definition die Replays messen.
    """
    from .refresh import DECISION_PROBABILITY_PRODUCT_MODE

    return str(DECISION_PROBABILITY_PRODUCT_MODE)


def compute_plan_key(
    settings,
    from_date: str,
    to_date: str,
    fuel: str,
    decision_hours: tuple[float, ...] = REPLAY_DECISION_HOURS,
) -> str:
    """Der Plan, den ein Remote-Lauf ausführt — Import vergleicht ihn exakt.

    Bindet Fenster, Kraftstoff, Entscheidungszeiten, Engine-Stand und die
    wirksame Konfiguration. Ändert sich eine davon zwischen Start und
    Import, ist der Import ein anderer Plan und wird abgelehnt — sonst
    könnte ein alter Worker Evidenz eines alten Vertrags in den neuen
    Lauf mischen.
    """
    from .config import effective_regimes
    from .worker_registry import engine_hash

    core = {
        "from_date": from_date,
        "to_date": to_date,
        "fuel": fuel,
        "decision_hours": [float(hour) for hour in decision_hours],
        "engine_hash": engine_hash(),
        # Der Polling-Plan (welche Stationen wann pollten) gehört zum Plan:
        # Ändert er sich zwischen Start und Import, rechnet der Worker mit
        # einem anderen Stations-Universum als der NAS beim Start annahm.
        "polling_hash": _polling_hash(settings),
        "regimes": _json_safe(list(effective_regimes(settings))),
        "decision_hour": getattr(settings, "decision_hour", 12),
        "price_law_local": getattr(settings, "price_law_local", ""),
        "model_days": getattr(settings, "model_days", 120),
        "model_kind": getattr(settings, "model_kind", "profile_ar2"),
        "day_pair": getattr(settings, "day_pair", True),
        "shared_draws": getattr(settings, "shared_draws", True),
        # 0.95.0 Entkopplung: Der Modus der Entscheidungswahrscheinlichkeit
        # ist ein Code-Standard (``app.refresh.
        # DECISION_PROBABILITY_PRODUCT_MODE``) und geht nicht aus den
        # Settings hervor — er gehört explizit in den Plan, sonst könnte
        # ein gecachter Lauf der alten Vollpfad-P mit einem neuen Plan der
        # entkoppelten/kalibrierten P gemischt werden.
        "decision_probability_mode": _decision_probability_product_mode(),
    }
    return hashlib.sha256(_canonical_json(core)).hexdigest()[:24]


def _stamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def _write_remote_progress(
    settings,
    *,
    state_value: str,
    phase: str = "replay_simulate",
    step: int = 0,
    total: int = 0,
    label: str = "",
    message: str = "",
    done: bool = False,
    eta_s: float | None = None,
    started_at: str | None = None,
) -> None:
    """Denselben Fortschritts-Block schreiben, den ``JobProgress`` schreibt.

    Form und Phasen sind identisch zum lokalen Lauf (``replay.progress.json``),
    damit ``public_job``/GUI unverändert lesen. Der Balken folgt der
    Replay-Phasenlogik grob: ``replay_export`` 5 %, Simulation 5–95 %.
    """
    from polling_plan import atomic_json

    started = _stamp(started_at)
    now = dt.datetime.now(UTC)
    elapsed = 0.0
    if started is not None:
        elapsed = max(0.0, (now - started).total_seconds())
    if done:
        pct = 100.0
    elif total and step:
        pct = round(min(95.0, 5.0 + 90.0 * min(1.0, step / total)), 1)
    elif phase == "replay_export":
        pct = 5.0
    else:
        pct = 5.0
    payload = {
        "job": REPLAY_JOB,
        "state": state_value,
        "phase": phase,
        "phase_label": {
            "replay_export": "Historie exportieren",
            "replay_simulate": "Tage simulieren",
            "replay_store": "Evidenz schreiben",
            "calibration": "Kalibrierung bauen",
            "done": "Fertig",
        }.get(phase, phase),
        "step": int(step or 0),
        "total": int(total or 0),
        "label": label or "",
        "pct": pct,
        "started_at": started_at or now.isoformat(),
        "updated_at": now.isoformat(),
        "elapsed_s": round(elapsed, 1),
        "eta_s": eta_s,
        "message": message or "",
        "done": bool(done),
        "pid": os.getpid(),
    }
    path = settings.runtime / "jobs" / f"{REPLAY_JOB}.progress.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, payload)


def _remote_job_alive(settings, state: dict[str, Any]) -> bool:
    """Lebt der Remote-Schreiber noch? Entscheidend ist der **Fortschritt**.

    Der Heartbeat läuft in einem eigenen Thread des Workers — ein Worker
    mit hängender Rechnung meldet sich trotzdem brav als online. Lebendig
    ist ein zugewiesener Lauf darum nur, wenn der Worker Fortschritt
    liefert (``last_progress_at`` frisch). Zwei Gnadenfristen bleiben:
    ein noch nicht zugewiesener Lauf zählt über ``started_at`` (der Worker
    pollt alle paar Sekunden) und frisch Zugewiesenes über ``assigned_at``
    (erster Fortschritt kommt nach Bundle + erstem Tag).
    """
    now = dt.datetime.now(UTC)

    def fresh(key: str) -> bool:
        stamp = _stamp(state.get(key))
        return (
            stamp is not None and (now - stamp).total_seconds() <= REMOTE_STALE_SECONDS
        )

    if fresh("last_progress_at"):
        return True
    if not state.get("assigned_worker_id"):
        return fresh("started_at")
    return fresh("assigned_at")


def _interrupt_remote_job(settings, state: dict[str, Any]) -> dict[str, Any]:
    """Remote-Lauf ohne lebenden Worker ehrlich als unterbrochen verbuchen."""
    from .progress import append_log

    finished = dt.datetime.now(UTC).isoformat()
    runs = list(state.get("runs") or [])
    runs.append(
        {
            "run_id": state.get("run_id") or state.get("job_id"),
            "status": "interrupted",
            "started_at": state.get("started_at"),
            "finished_at": finished,
            "from_date": state.get("from_date"),
            "to_date": state.get("to_date"),
            "error_code": "worker_offline",
            "error_detail": (
                "Worker seit über "
                f"{REMOTE_STALE_SECONDS} s ohne Lebenszeichen — Lauf unterbrochen"
            ),
        }
    )
    updated = write_job_state(
        settings,
        state="interrupted",
        finished_at=finished,
        error_code="worker_offline",
        error_detail=(
            "Worker nicht mehr erreichbar — der Lauf wurde unterbrochen. "
            "Mit „Fortsetzen“ geht es am gespeicherten Stand weiter, sobald "
            "ein Worker verbunden ist."
        ),
        runs=runs[-20:],
        pause_requested_at=None,
        # Die Sitzung des toten Versuchs ist vorbei: Ein neuer Versuch
        # bekommt beim nächsten Poll ein frisches Zuweisungs-Token.
        assignment_token=None,
    )
    _write_remote_progress(
        settings,
        state_value="interrupted",
        phase="done",
        step=int(state.get("done") or 0),
        total=int(state.get("total") or 0),
        message="Worker nicht mehr erreichbar — unterbrochen",
        done=True,
        started_at=str(state.get("started_at") or finished),
    )
    append_log(
        settings.runtime / "jobs" / f"{REPLAY_JOB}.log",
        f"{finished.replace('+00:00', 'Z')} replay: Worker offline — Lauf unterbrochen",
    )
    with _REPLAY_LOCK:
        _PAUSE.clear()
        _REPLAY_ACTIVE.clear()
    return updated


def reclaim_stale_remote_jobs(settings) -> dict[str, Any] | None:
    """Watchdog: hängender Remote-Lauf → ``interrupted`` (Scheduler-Takt).

    Bisher passierte die Unterbrechung nur auf Lesepfaden — hing der
    Worker, ohne dass jemand den Status las, blieb der Lauf für immer
    „running“. Der Scheduler ruft das periodisch auf; der GUI-Status liest
    denselben Weg über :func:`reclaim_orphaned_replay`.
    """
    state = _read_job_state(settings)
    if str(state.get("execution") or "") != "remote":
        return None
    if str(state.get("state") or "") not in REPLAY_LIVE_STATES:
        return None
    if _remote_job_alive(settings, state):
        return None
    return _interrupt_remote_job(settings, state)


def run_pending_calibration(settings) -> dict[str, Any] | None:
    """Nachholen, was ein Import nicht geschafft hat (Scheduler-Takt).

    Schlägt die Kalibrierung direkt nach dem Import fehl, steht sie als
    ``calibration_pending`` im Job-Zustand — der Import selbst ist längst
    committed und wird nie wiederholt; nur die Kalibrierung wird es.
    """
    state = _read_job_state(settings)
    if str(state.get("execution") or "") != "remote" or not state.get(
        "calibration_pending"
    ):
        return None
    try:
        from .calibration_job import run_calibration

        result = run_calibration(settings, progress=None)
    except Exception:
        return {"status": "failed"}
    write_job_state(settings, calibration_pending=None)
    return result if isinstance(result, dict) else {"status": "ok"}


def start_remote_replay(
    settings,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
    target_worker_id: str,
    restart: bool = False,
) -> dict[str, Any]:
    """Remote-Lauf stellen: claimen, Zustand schreiben, kein Thread auf dem NAS.

    Gleiche Sperrsemantik wie der lokale Start (Doppelstart → ``running``,
    pausierter Lauf → ``paused`` bis „Fortsetzen“/bewusster Neustart). Der
    Lauf wartet ab dann in ``replay.json`` auf den Poll des Ziel-Workers.
    """
    from .worker_registry import get_worker

    from_date = validate_from_date(from_date or REPLAY_FROM_DEFAULT)
    _, window_stop = replay_window(from_date, to_date=to_date)
    last_day = (dt.date.fromisoformat(window_stop) - dt.timedelta(days=1)).isoformat()
    worker = get_worker(settings, str(target_worker_id or ""))
    if worker is None:
        return {
            "status": "worker_unknown",
            "job": REPLAY_JOB,
            "error_code": "worker_unknown",
            "target_worker_id": str(target_worker_id or ""),
        }
    if not worker.get("online"):
        return {
            "status": "worker_offline",
            "job": REPLAY_JOB,
            "error_code": "worker_offline",
            "target_worker_id": worker["worker_id"],
            "hostname": worker.get("hostname"),
        }
    # Hängender Remote-Lauf ehrlich schließen, bevor über einen Start
    # entschieden wird (sonst blockiert ein Geist den Knopf für immer).
    reclaim_stale_remote_jobs(settings)
    if replay_running(settings):
        from .progress import read_progress

        return {
            "status": "running",
            "job": REPLAY_JOB,
            "from_date": from_date,
            "progress": read_progress(settings, REPLAY_JOB),
        }
    state = reclaim_orphaned_replay(settings)
    if str(state.get("state") or "") == "paused" and not restart:
        return {
            "status": "paused",
            "job": REPLAY_JOB,
            "from_date": from_date,
            "cursor": state.get("cursor"),
            "done": state.get("done"),
            "total": state.get("total"),
            "paused_at": state.get("paused_at"),
            "error_code": "job_paused",
        }
    if str(state.get("state") or "") == "interrupted" and not restart:
        # Unterbrochen mit Checkpoint heißt „Fortsetzen“ (derselbe Stand
        # wie pausiert) — ein stiller Neustart würde den Server-Checkpoint
        # verwerfen und Tage doppelt rechnen.
        return {
            "status": "interrupted",
            "job": REPLAY_JOB,
            "from_date": from_date,
            "cursor": state.get("cursor"),
            "done": state.get("done"),
            "total": state.get("total"),
            "error_code": "job_interrupted",
        }
    if not _claim_run():
        return {"status": "running", "job": REPLAY_JOB, "from_date": from_date}
    clear_checkpoint(settings)
    job_id = uuid.uuid4().hex[:16]
    started_at = dt.datetime.now(UTC).isoformat()
    plan_key = compute_plan_key(settings, from_date, last_day, "e10")
    write_job_state(
        settings,
        state="running",
        started_at=started_at,
        finished_at=None,
        error_code=None,
        error_detail=None,
        from_date=from_date,
        to_date=last_day,
        cursor=None,
        done=0,
        total=None,
        paused_at=None,
        pause_requested_at=None,
        resumed_at=None,
        pid=os.getpid(),
        execution="remote",
        assignment="queued",
        job_id=job_id,
        run_id=job_id,
        plan_key=plan_key,
        target_worker_id=worker["worker_id"],
        worker_hostname=worker.get("hostname"),
        assigned_worker_id=None,
        assigned_at=None,
        last_progress_at=None,
        fuel="e10",
        # Neue Lauf-Identität: Hashes der Bundle-Ausstellung, Sitzungs-Token
        # und Import-Idempotenz des alten Laufs werden verworfen (``None``
        # löscht den Schlüssel — ``_write_job_state_locked``).
        assignment_token=None,
        bundle_hash=None,
        dataset_hash=None,
        config_hash=None,
        polling_hash=None,
        engine_hash=None,
        last_import_result_hash=None,
        last_import_response=None,
        last_import_session=None,
        calibration_pending=None,
    )
    _write_remote_progress(
        settings,
        state_value="running",
        phase="replay_export",
        label=f"Auf {worker.get('hostname') or 'Worker'} warten",
        message=f"Remote-Lauf an {worker.get('hostname') or 'Worker'} übergeben",
        started_at=started_at,
    )
    return {
        "status": "started",
        "job": REPLAY_JOB,
        "execution": "remote",
        "job_id": job_id,
        "plan_key": plan_key,
        "from_date": from_date,
        "to_date": last_day,
        "target_worker_id": worker["worker_id"],
        "hostname": worker.get("hostname"),
    }


def poll_worker_job(settings, worker_id: str) -> dict[str, Any] | None:
    """Atomar zuweisen: genau ein Worker bekommt den Job, alle anderen ``None``.

    Der Poll ist der einzige Übergang ``queued → assigned`` und läuft unter
    dem Job-Lock — zwei Worker (oder ein doppeltes Pollen desselben Workers
    nach einem Retry) können nie beide denselben Lauf „haben“. Erneutem
    Pollen des zugewiesenen Workers wird derselbe Deskriptor zurückgegeben
    (idempotent nach Verbindungsabbruch).

    Mit der Zuweisung stellt der NAS ein Sitzungs-Token aus: Alle weiteren
    Aufrufe (Bundle, Fortschritt, Import) müssen es vorlegen — eine kopierte
    Config allein (gleiche ``worker_id``, fremder Prozess) bekommt damit
    keinen zweiten Schreiber auf denselben Lauf. Die Worker-Version wird
    **serverseitig** gegen das Mindestmaß geprüft: Ein zu alter Worker
    bekommt gar keinen Deskriptor, statt dass nur er selbst es merkt.
    """
    worker_id = str(worker_id or "")
    if not worker_id:
        return None
    with _REPLAY_LOCK:
        state = _read_job_state(settings)
        if str(state.get("execution") or "") != "remote":
            return None
        if str(state.get("state") or "") not in REPLAY_LIVE_STATES:
            return None
        if str(state.get("target_worker_id") or "") != worker_id:
            return None
        assigned = state.get("assigned_worker_id")
        if assigned and str(assigned) != worker_id:
            return None
        from .worker_registry import get_worker, version_tuple, worker_version_info

        record = get_worker(settings, worker_id)
        version = str((record or {}).get("worker_version") or "")
        minimum = str(worker_version_info(settings).get("min_worker_version") or "")
        if not version or version_tuple(version) < version_tuple(minimum):
            raise ValueError("worker_version_too_old")
        if not assigned:
            _write_job_state_locked(
                settings,
                assigned_worker_id=worker_id,
                assignment="assigned",
                assigned_at=dt.datetime.now(UTC).isoformat(),
                assignment_token=secrets.token_urlsafe(24),
            )
            state = _read_job_state(settings)
    return {
        "job_id": state.get("job_id"),
        "run_id": state.get("run_id"),
        "from_date": state.get("from_date"),
        "to_date": state.get("to_date"),
        "fuel": state.get("fuel") or "e10",
        "plan_key": state.get("plan_key"),
        "assignment_token": state.get("assignment_token"),
        "pause_requested": str(state.get("state") or "") == "pausing",
    }


def remote_pause_requested(settings, worker_id: str) -> bool:
    """Soll dieser Worker anhalten? (Heartbeat-Antwort, ``pausing``-Stand)."""
    state = _read_job_state(settings)
    if str(state.get("execution") or "") != "remote":
        return False
    if str(state.get("state") or "") != "pausing":
        return False
    owner = state.get("assigned_worker_id") or state.get("target_worker_id")
    return bool(owner) and str(owner) == str(worker_id or "")


def _bundle_cache_path(settings, job_id: str, token: str) -> Path:
    safe = "".join(ch for ch in str(token) if ch.isalnum() or ch in "-_")[:48]
    return settings.runtime / "worker-bundles" / f"{job_id}-{safe or 'x'}.json.gz"


def _load_cached_bundle(settings, job_id: str, token: str) -> dict[str, Any] | None:
    path = _bundle_cache_path(settings, job_id, token)
    try:
        raw = gzip.decompress(path.read_bytes())
        value = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def _store_cached_bundle(
    settings, job_id: str, token: str, bundle: dict[str, Any]
) -> None:
    """Bundle einmal je Versuch auf die Platte — Wiederholung ohne Influx."""
    path = _bundle_cache_path(settings, job_id, token)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(
            gzip.compress(
                json.dumps(bundle, ensure_ascii=False, default=str).encode("utf-8"),
                compresslevel=6,
            )
        )
        os.replace(tmp, path)
    except OSError:
        pass


def build_replay_bundle(
    settings,
    job_id: str,
    *,
    worker_id: str | None = None,
    session_id: str | None = None,
    dataset=None,
    export_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Snapshot-Bundle für den zugewiesenen Worker (Daten + Config + Stand).

    Enthält die Rohpreis-Zeitreihen inkl. Vorlauf (``load_dataset`` exportiert
    bereits ``model_days`` Tage davor und zwei Realisierungstage danach),
    die wirksame Engine-Konfiguration, den Polling-Stand (Stationen), einen
    ggf. vorhandenen Pause-Checkpoint und die Integritäts-Hashes. Kein
    Schreibzugriff auf den Live-Store — der Worker rechnet in seinem
    temporären Ordner und liefert die Evidenz als Ergebnis zurück.

    **Zugriff:** ``worker_id`` ist Pflicht und muss der zugewiesene (oder
    noch unzugewiesene Ziel-)Worker sein; liegt ein Sitzungs-Token vor,
    muss ``session_id`` passen. Der erste Aufbau eines Versuchs persistiert
    die Hashes (Bundle/Datensatz/Config/Polling/Engine) im Job-Zustand —
    der Import vergleicht gegen **diese** Werte, nicht gegen das, was der
    Worker im Ergebnis behauptet (Review B2/B5). Wiederholte Abrufe desselben
    Versuchs kommen aus dem gz-Cache (ein Export je Versuch, kein
    Influx-Neulauf je Retry).
    """
    from .config import effective_regimes
    from .worker_registry import engine_hash

    if not worker_id:
        raise ValueError("worker_id_required")
    worker_id = str(worker_id)
    state = _read_job_state(settings)
    if str(state.get("execution") or "") != "remote" or not state.get("job_id"):
        raise ValueError("job_not_remote")
    if str(job_id) != str(state.get("job_id")):
        raise ValueError("job_mismatch")
    if str(state.get("state") or "") not in REPLAY_LIVE_STATES:
        raise ValueError("job_not_running")
    # Versions-Untergrenze serverseitig (B6) — vor jeder Bindung, damit ein
    # zu alter Worker gar nicht erst zugewiesen wird.
    from .worker_registry import get_worker, version_tuple, worker_version_info

    record = get_worker(settings, worker_id)
    version = str((record or {}).get("worker_version") or "")
    minimum = str(worker_version_info(settings).get("min_worker_version") or "")
    if not version or version_tuple(version) < version_tuple(minimum):
        raise ValueError("worker_version_too_old")
    assigned = str(state.get("assigned_worker_id") or "")
    token = str(state.get("assignment_token") or "")
    # Das Token muss schon vor diesem Abruf existiert haben — prägt dieser
    # Abruf es erst (Erstkontakt), gibt es keinen Vergleichsmaßstab.
    had_token = bool(token)
    if assigned != worker_id:
        if assigned or str(state.get("target_worker_id") or "") != worker_id:
            raise ValueError("not_assigned")
        # Noch unzugewiesen, aber Ziel-Worker: wie ein Poll zuweisen (der
        # direkte Bundle-Abruf ist der zweite legitime Bindungs-Weg).
        with _REPLAY_LOCK:
            current = _read_job_state(settings)
            if str(current.get("job_id")) != str(job_id):
                raise ValueError("job_mismatch")
            if str(current.get("assigned_worker_id") or ""):
                assigned = str(current.get("assigned_worker_id"))
                token = str(current.get("assignment_token") or "")
                if assigned != worker_id:
                    raise ValueError("not_assigned")
            else:
                token = secrets.token_urlsafe(24)
                _write_job_state_locked(
                    settings,
                    assigned_worker_id=worker_id,
                    assignment="assigned",
                    assigned_at=dt.datetime.now(UTC).isoformat(),
                    assignment_token=token,
                )
                assigned = worker_id
            state = current
    if had_token and token and session_id is not None and str(session_id) != token:
        raise ValueError("assignment_mismatch")
    from_date = str(state.get("from_date") or REPLAY_FROM_DEFAULT)
    last_day = str(state.get("to_date") or from_date)
    fuel = str(state.get("fuel") or "e10")
    if dataset is None and token:
        cached = _load_cached_bundle(settings, str(job_id), token)
        expected = str(_read_job_state(settings).get("bundle_hash") or "")
        if (
            cached is not None
            and expected
            and str((cached.get("manifest") or {}).get("bundle_hash") or "") == expected
        ):
            return {**cached, "assignment_token": token}

    def _assemble() -> dict[str, Any]:
        records: list[dict[str, Any]] = []
        if isinstance(dataset, pd.DataFrame) and not dataset.empty:
            for row in dataset.to_dict("records"):
                price = row.get("price")
                try:
                    price_value = (
                        None if price is None or pd.isna(price) else float(price)
                    )
                except (TypeError, ValueError):
                    price_value = None
                stamp = row.get("timestamp")
                try:
                    stamp_text = pd.Timestamp(stamp).isoformat()
                except Exception:
                    stamp_text = str(stamp or "")
                record: dict[str, Any] = {
                    "timestamp": stamp_text,
                    "station_id": str(row.get("station_id") or ""),
                    "price": price_value,
                }
                for key in ("city", "station_name", "fuel", "source", "status"):
                    if row.get(key) is not None:
                        record[key] = str(row.get(key))
                records.append(record)
        records.sort(key=lambda item: (item["timestamp"], item["station_id"]))
        config = {
            "decision_hour": getattr(settings, "decision_hour", 12),
            "price_law_local": getattr(settings, "price_law_local", ""),
            "law_floor": bool(getattr(settings, "law_floor", True)),
            "regimes": _json_safe(list(effective_regimes(settings))),
            "city_subdivs": dict(getattr(settings, "city_subdivs", {}) or {}),
            "model_days": getattr(settings, "model_days", 120),
            "model_kind": getattr(settings, "model_kind", "profile_ar2"),
            "day_pair": bool(getattr(settings, "day_pair", True)),
            "shared_draws": bool(getattr(settings, "shared_draws", True)),
            "backtest_cache": bool(getattr(settings, "backtest_cache", True)),
            "calibration": bool(getattr(settings, "calibration", True)),
        }
        polling: Any = None
        try:
            polling = json.loads(Path(settings.polling).read_text(encoding="utf-8"))
            if not isinstance(polling, dict):
                polling = None
        except Exception:
            polling = None
        core = {
            "schema_version": REMOTE_SCHEMA_VERSION,
            "job_id": str(state.get("job_id")),
            "run_id": str(state.get("run_id") or state.get("job_id")),
            "plan_key": str(state.get("plan_key") or ""),
            "from_date": from_date,
            "to_date": last_day,
            "fuel": fuel,
            "decision_hours": list(REPLAY_DECISION_HOURS),
            "engine_hash": engine_hash(),
            # Kanonischer Hash des mitgelieferten Polling-Standes — der
            # Client prüft sein Top-Level-``polling`` dagegen (Review B5).
            "polling_hash": (
                hashlib.sha256(_canonical_json(polling)).hexdigest()[:24]
                if isinstance(polling, dict)
                else ""
            ),
            "config": config,
        }
        digest = dataset_hash(records)
        manifest = {
            **core,
            "dataset_hash": digest,
            "bundle_hash": bundle_hash(core, digest),
            "generated_at": dt.datetime.now(UTC).isoformat(),
            "export": _json_safe(export_summary or {}),
        }
        return {
            "manifest": manifest,
            "job": {
                "job_id": core["job_id"],
                "from_date": from_date,
                "to_date": last_day,
                "fuel": fuel,
                "decision_hours": list(REPLAY_DECISION_HOURS),
            },
            "config": config,
            "dataset": {"rows": len(records), "records": records},
            "polling": polling,
            "checkpoint": read_checkpoint(settings),
        }

    def _persist_hashes(bundle: dict[str, Any]) -> None:
        """Erste Ausstellung dieses Versuchs: Soll-Hashes im Job-Zustand fixieren.

        Nur wenn der Versuch noch der aktuelle ist (Token unverändert) und
        noch keine Hashes stehen — der Import vergleicht später gegen diese
        Werte, nie gegen die Behauptung des Workers.
        """
        with _REPLAY_LOCK:
            current = _read_job_state(settings)
            if (
                str(current.get("job_id") or "") == str(job_id)
                and str(current.get("assignment_token") or "") == token
                and not current.get("bundle_hash")
            ):
                manifest = bundle.get("manifest") or {}
                _write_job_state_locked(
                    settings,
                    bundle_hash=str(manifest.get("bundle_hash") or ""),
                    dataset_hash=str(manifest.get("dataset_hash") or ""),
                    config_hash=_config_hash(manifest.get("config")),
                    polling_hash=str(manifest.get("polling_hash") or ""),
                    engine_hash=str(manifest.get("engine_hash") or ""),
                )

    if dataset is None:
        # Echter Weg: ein Export je Versuch (Singleflight + gz-Cache). Wer
        # parallel wartete, findet seinen Cache nach dem Sperr-Ende.
        with _BUNDLE_BUILD_LOCK:
            current = _read_job_state(settings)
            expected = str(current.get("bundle_hash") or "")
            if token and expected:
                cached = _load_cached_bundle(settings, str(job_id), token)
                if (
                    cached is not None
                    and str((cached.get("manifest") or {}).get("bundle_hash") or "")
                    == expected
                ):
                    return {**cached, "assignment_token": token}
            dataset, export_summary = load_dataset(
                settings, from_date, last_day, fuel=fuel
            )
            built = _assemble()
            _persist_hashes(built)
            if token:
                _store_cached_bundle(settings, str(job_id), token, built)
            return {**built, "assignment_token": token}
    built = _assemble()
    _persist_hashes(built)
    return {**built, "assignment_token": token}


def _parse_day(value: Any) -> dt.date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return dt.date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _job_window(state: dict[str, Any]) -> tuple[dt.date | None, dt.date | None]:
    return _parse_day(state.get("from_date")), _parse_day(state.get("to_date"))


def _window_days(state: dict[str, Any]) -> int:
    start, end = _job_window(state)
    if start is not None and end is not None and end >= start:
        return (end - start).days + 1
    return 0


def _strict_json_ok(value: Any) -> bool:
    """Streng JSON-fähig (kein NaN/Infinity, keine fremden Objekte)."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True


def _clean_log_text(value: Any, limit: int) -> str:
    """Log-Zeile auf eine Zeile ziehen: Steuerzeichen raus, Länge deckeln.

    Was der Worker als Log meldet, landet in der Logdatei des NAS — eine
    Zeile mit Zeilenumbrüchen könnte dort fremde „Einträge“ vortäuschen
    (Log-Injection). Kanonische Form: ein Text, ein Absatz.
    """
    text = str(value or "")
    cleaned = "".join(
        char if char == "\t" or unicodedata.category(char) != "Cc" else " "
        for char in text
    )
    return " ".join(cleaned.split())[:limit]


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _remote_state_for_worker(
    settings, worker_id: str, job_id: Any, session_id: str | None = None
) -> dict[str, Any]:
    """Job-Zustand + Zuweisungsprüfung — gemeinsame Hürde aller Worker-Posts.

    Pflichten: ``job_id`` muss vorhanden sein und passen (kein „irgendein
    laufender Job“), der Aufrufer muss der zugewiesene Worker sein, und —
    sobald der NAS ein Sitzungs-Token ausgestellt hat — muss ``session_id``
    passen (HTTP-Schicht gibt ``""`` durch, wenn keins kam; ``None`` heißt
    „in-prozess“, nur Tests und interne Aufrufer).
    """
    state = _read_job_state(settings)
    if str(state.get("execution") or "") != "remote":
        raise ValueError("job_not_remote")
    if not job_id or str(job_id) != str(state.get("job_id") or ""):
        raise ValueError("job_mismatch")
    if str(state.get("assigned_worker_id") or "") != str(worker_id or ""):
        raise ValueError("not_assigned")
    expected_token = str(state.get("assignment_token") or "")
    if session_id is not None and expected_token and str(session_id) != expected_token:
        raise ValueError("assignment_mismatch")
    return state


def _validate_checkpoint(checkpoint: Any, state: dict[str, Any]) -> dict[str, Any]:
    """Checkpoint vollständig typ- und bindungsprüfen — vor jedem Schreiben.

    Der alte Shape-Check (``from_date`` + Liste) ließ ``done="kaputt"`` durch
    und der Import schrieb erst halb, dann crashte er (Review B8). Jetzt
    gilt: Typen, Fensterbindung an **diesen** Job, Zähler plausibel, streng
    JSON. Jede Verletzung → ``invalid_checkpoint``, null Schreibzugriffe.
    """
    if not isinstance(checkpoint, dict):
        raise ValueError("invalid_checkpoint")
    if not _strict_json_ok(checkpoint):
        raise ValueError("invalid_checkpoint")
    start, end = _job_window(state)
    window = _window_days(state)
    fuel = str(state.get("fuel") or "e10")
    if _parse_day(checkpoint.get("from_date")) != start:
        raise ValueError("invalid_checkpoint")
    if _parse_day(checkpoint.get("to_date")) != end:
        raise ValueError("invalid_checkpoint")
    if str(checkpoint.get("fuel") or "") != fuel:
        raise ValueError("invalid_checkpoint")
    processed = checkpoint.get("processed_days")
    if not isinstance(processed, list) or len(processed) > window + 2:
        raise ValueError("invalid_checkpoint")
    seen: set[str] = set()
    for day in processed:
        parsed = _parse_day(day)
        if parsed is None or parsed in seen:
            raise ValueError("invalid_checkpoint")
        if start is not None and end is not None and not (start <= parsed <= end):
            raise ValueError("invalid_checkpoint")
        seen.add(parsed)
    done_raw, total_raw = checkpoint.get("done"), checkpoint.get("total")
    for counter in (done_raw, total_raw):
        if counter is None:
            continue
        if isinstance(counter, bool) or not isinstance(counter, int):
            raise ValueError("invalid_checkpoint")
        if counter < 0 or counter > window + 2:
            raise ValueError("invalid_checkpoint")
    if (
        isinstance(done_raw, int)
        and isinstance(total_raw, int)
        and done_raw > total_raw
    ):
        raise ValueError("invalid_checkpoint")
    cursor = checkpoint.get("cursor")
    if cursor is not None:
        parsed_cursor = _parse_day(cursor)
        if parsed_cursor is None:
            raise ValueError("invalid_checkpoint")
        if (
            start is not None
            and end is not None
            and not (start <= parsed_cursor <= end)
        ):
            raise ValueError("invalid_checkpoint")
    for key in (
        "actions",
        "reasons",
        "declines",
        "saved",
        "calibration_notes",
        "entries_by_mode",
    ):
        value = checkpoint.get(key)
        if value is None:
            continue
        if not isinstance(value, dict):
            raise ValueError("invalid_checkpoint")
        for item in value.values():
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError("invalid_checkpoint")
            if isinstance(item, float) and not math.isfinite(item):
                raise ValueError("invalid_checkpoint")
    for key in (
        "errors",
        "skipped_days",
        "calibrated_errors",
        "decision_errors",
        "shadow_rows",
    ):
        value = checkpoint.get(key)
        if value is not None and not isinstance(value, list):
            raise ValueError("invalid_checkpoint")
    run_id = checkpoint.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or len(run_id) > 64):
        raise ValueError("invalid_checkpoint")
    active = checkpoint.get("active_seconds")
    if active is not None:
        active_value = _finite_float(active)
        if active_value is None or active_value < 0:
            raise ValueError("invalid_checkpoint")
    return checkpoint


def _validate_summary(summary: Any) -> dict[str, Any]:
    """Laufbericht typprüfen, bevor er in den Job-Zustand geschrieben wird."""
    if summary is None:
        return {}
    if not isinstance(summary, dict) or not _strict_json_ok(summary):
        raise ValueError("invalid_summary")
    for key in (
        "days_total",
        "days",
        "days_ok",
        "days_error",
        "folds_ok",
        "folds_failed",
        "duration_s",
        "evidence_written",
        "evidence_skipped",
    ):
        value = summary.get(key)
        if value is None:
            continue
        number = _finite_float(value)
        if number is None or number < 0:
            raise ValueError("invalid_summary")
    for key in (
        "actions",
        "skip_reasons",
        "decline_reasons",
        "decisions_by_hour",
        "evidence_by_mode",
        "calibration_by_hour",
    ):
        value = summary.get(key)
        if value is not None and not isinstance(value, dict):
            raise ValueError("invalid_summary")
    for key in ("errors", "skipped_days", "gray_zone_shadow"):
        value = summary.get(key)
        if value is not None and not isinstance(value, list):
            raise ValueError("invalid_summary")
    return summary


def apply_worker_progress(
    settings, worker_id: str, payload: dict[str, Any], session_id: str | None = None
) -> dict[str, Any]:
    """Fortschritt des Workers in denselben Job-/Progress-Zustand falten.

    Der GUI-Pfad (``public_job``) liest exakt diese Dateien — der Remote-Lauf
    ist im Labor nicht von einem lokalen zu unterscheiden. Die Antwort trägt
    ``pause_requested``: derselbe kooperative Vertrag wie lokal
    (``running → pausing → paused``), nur über die HTTP-Antwort statt über
    die Statusdatei.

    Vor jedem Schreiben geprüft: Job läuft (``running``/``pausing`` —
    Fortschritt nach ``paused``/Ende wird ehrlich abgewiesen statt den
    Endstand zu überschreiben), Zähler/Type konsistent mit dem Fenster,
    ETA endlich, Log-Zeile einzeilig. Innerhalb von zwei Sekunden bei
    gleichem Zählerstand wird das Schreiben übersprungen (Schreib-
    Amplifikation runter; die 120-s-Lebensregel bleibt locker erfüllt).
    """
    from .progress import append_log

    if not isinstance(payload, dict):
        raise ValueError("invalid_payload")
    state = _remote_state_for_worker(
        settings, worker_id, payload.get("job_id"), session_id
    )
    current = str(state.get("state") or "")
    if current not in REPLAY_LIVE_STATES:
        raise ValueError("job_not_running")
    window = _window_days(state)

    def as_int(value: Any, *, default: int = 0) -> int:
        if isinstance(value, bool):
            raise ValueError("invalid_progress")
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return default

    done = as_int(payload.get("done"))
    total = as_int(payload.get("total")) or int(state.get("total") or 0)
    if window and total > window + 2:
        raise ValueError("invalid_progress")
    if total and done > total:
        raise ValueError("invalid_progress")
    if not total and window and done > window + 2:
        raise ValueError("invalid_progress")
    cursor = payload.get("cursor") or payload.get("current_date")
    cursor_text = ""
    if cursor:
        parsed_cursor = _parse_day(cursor if isinstance(cursor, str) else "")
        start, end = _job_window(state)
        if parsed_cursor is None or (
            start is not None
            and end is not None
            and not (start <= parsed_cursor <= end)
        ):
            raise ValueError("invalid_progress")
        cursor_text = parsed_cursor.isoformat()
    eta_raw = payload.get("eta_s", payload.get("eta"))
    eta_value = _finite_float(eta_raw) if eta_raw is not None else None
    if eta_raw is not None and eta_value is None:
        # NaN/Infinity/garbage wird nicht still zu „kein ETA“ — wer so
        # liefert, liefert falsch (und schrieb früher den Zustand kaputt).
        raise ValueError("invalid_progress")
    if eta_value is not None and not (0 <= eta_value <= 30 * 24 * 3600):
        raise ValueError("invalid_progress")
    phase_raw = payload.get("phase")
    phase = _clean_log_text(phase_raw, 32) if phase_raw else "replay_simulate"
    label = _clean_log_text(payload.get("label"), 200)
    if not label and cursor_text:
        label = (
            f"Tag {done}/{total} · {cursor_text}" if total else f"Tag · {cursor_text}"
        )
    message = _clean_log_text(
        payload.get("message") or payload.get("log_line") or "", 400
    )
    now_dt = dt.datetime.now(UTC)
    now = now_dt.isoformat()
    # Schreib-Drossel: keine neue Sekunde, gleicher Stand → nur antworten.
    last_stamp = _stamp(state.get("last_progress_at"))
    if (
        last_stamp is not None
        and (now_dt - last_stamp).total_seconds() < 2.0
        and int(state.get("done") or 0) == done
        and int(state.get("total") or 0) == total
    ):
        return {
            "ok": True,
            "job_id": state.get("job_id"),
            "state": current,
            "pause_requested": current == "pausing",
            "server_time": now,
        }
    write_job_state(
        settings,
        done=done,
        total=total or state.get("total"),
        cursor=cursor_text or state.get("cursor"),
        last_progress_at=now,
    )
    _write_remote_progress(
        settings,
        state_value=current,
        phase=phase or "replay_simulate",
        step=done,
        total=total,
        label=label,
        message=message,
        eta_s=eta_value,
        started_at=str(state.get("started_at") or now),
    )
    log_line = _clean_log_text(payload.get("log_line"), 300)
    if log_line:
        append_log(
            settings.runtime / "jobs" / f"{REPLAY_JOB}.log",
            f"{now.replace('+00:00', 'Z')} replay: {log_line}",
        )
    return {
        "ok": True,
        "job_id": state.get("job_id"),
        "state": current,
        "pause_requested": current == "pausing",
        "server_time": now,
    }


def worker_pause_ack(
    settings, worker_id: str, payload: dict[str, Any], session_id: str | None = None
) -> dict[str, Any]:
    """Pause-Bestätigung des Workers entgegennehmen (``pausing → paused``).

    Der eingetragene Checkpoint (falls mitgeliefert) wird **vollständig**
    gegen diesen Job geprüft und erst dann — zusammen mit dem Zustands-
    wechsel — geschrieben: „Fortsetzen“ findet exakt den Stand, den der
    Worker verlassen hat, nie einen halben. Ohne Checkpoint (Pause vor dem
    ersten Tag) ist der Lauf pausiert-unbegonnen und wird beim Fortsetzen
    frisch zugewiesen. Ein bereits pausierter Lauf antwortet idempotent,
    ohne den Checkpoint erneut zu schreiben.
    """
    if not isinstance(payload, dict):
        raise ValueError("invalid_payload")
    state = _remote_state_for_worker(
        settings, worker_id, payload.get("job_id"), session_id
    )
    checkpoint = payload.get("checkpoint")
    if checkpoint is not None:
        _validate_checkpoint(checkpoint, state)
    current = str(state.get("state") or "")
    if current == "paused":
        return {"status": "paused", "already": True, "job_id": state.get("job_id")}
    if current not in REPLAY_LIVE_STATES:
        raise ValueError("job_not_running")
    if checkpoint is not None:
        write_checkpoint(settings, checkpoint)
    paused_at = dt.datetime.now(UTC).isoformat()
    cursor = (checkpoint or {}).get("cursor") if isinstance(checkpoint, dict) else None
    write_job_state(
        settings,
        state="paused",
        paused_at=paused_at,
        pause_requested_at=None,
        cursor=cursor or state.get("cursor"),
        done=(checkpoint or {}).get("done", state.get("done"))
        if isinstance(checkpoint, dict)
        else state.get("done"),
        total=(checkpoint or {}).get("total", state.get("total"))
        if isinstance(checkpoint, dict)
        else state.get("total"),
    )
    _write_remote_progress(
        settings,
        state_value="paused",
        phase="replay_simulate",
        step=int(state.get("done") or 0),
        total=int(state.get("total") or 0),
        label=str(state.get("cursor") or ""),
        message="Pausiert — Stand auf dem NAS gespeichert",
        started_at=str(state.get("started_at") or paused_at),
    )
    _release_run(settings, "paused")
    return {"status": "paused", "already": False, "job_id": state.get("job_id")}


# Kanonische Felder einer Evidenz-Zeile (``evidence_entry`` plus das von
# ``run_replay_job`` nachträglich gesetzte ``price_basis``). Alles andere ist
# kein Feld, das ein ehrlicher Worker je liefert.
_ENTRY_FIELDS = frozenset(
    {
        "id",
        "source",
        "settlement_contract",
        "replay_day",
        "replay_origin",
        "fuel",
        "decided_at",
        "snapshot_id",
        "snapshot",
        "episode_id",
        "settled_at",
        "p_emit",
        "p_realized",
        "saving_ct",
        "outcome",
        "regret_eur",
        "gate_context",
        "data_quality",
        "model_contract",
        "price_basis",
    }
)
_OUTCOME_VALUES = frozenset({"win", "loss", "tie"})


def _validate_result_entries(
    entries: Any, state: dict[str, Any]
) -> list[dict[str, Any]]:
    """Jede Zeile vor dem Import tief prüfen — ein Fehler verwirft die Lieferung.

    Geprüft wird, was ``evidence_entry`` auf dem Worker erzeugt hätte:
    Vertrag/Source/Kraftstoff, Replay-Tag im Job-Fenster, Snapshot nur mit
    bekannten Feldern und endlichem ``p_besser`` — und die **ID wird aus
    Emit-Zeitpunkt, Station, Kraftstoff, Kohorte und Vertrag neu berechnet**
    und verglichen. Eine Zeile, deren ID nicht zu ihrem Inhalt passt, ist
    entweder verbastelt oder von einem fremden Vertrag; beides landet nicht
    im Ledger.
    """
    from .feedback import REPLAY_SETTLEMENT_CONTRACT
    from .gate_context import gate_context_key

    if not isinstance(entries, list):
        raise ValueError("invalid_entries")
    if len(entries) > REMOTE_MAX_ENTRIES:
        raise ValueError("invalid_entries")
    start, end = _job_window(state)
    fuel = str(state.get("fuel") or "e10")
    for entry in entries:
        if not isinstance(entry, dict) or not _strict_json_ok(entry):
            raise ValueError("invalid_entry")
        if not set(entry) <= _ENTRY_FIELDS:
            raise ValueError("invalid_entry")
        if entry.get("source") != REPLAY_SOURCE:
            raise ValueError("invalid_entry")
        if entry.get("settlement_contract") != REPLAY_SETTLEMENT_CONTRACT:
            raise ValueError("invalid_entry")
        if entry.get("fuel") != fuel:
            raise ValueError("invalid_entry")
        replay_day = _parse_day(entry.get("replay_day"))
        if replay_day is None:
            raise ValueError("invalid_entry")
        if start is not None and end is not None and not (start <= replay_day <= end):
            raise ValueError("invalid_entry")
        snapshot = entry.get("snapshot")
        if (
            not isinstance(snapshot, dict)
            or not set(snapshot) <= REPLAY_SNAPSHOT_FIELDS
        ):
            raise ValueError("invalid_entry")
        emitted_at = snapshot.get("emitted_at")
        station_id = snapshot.get("station_id")
        if not isinstance(emitted_at, str) or not emitted_at:
            raise ValueError("invalid_entry")
        try:
            dt.datetime.fromisoformat(emitted_at.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("invalid_entry") from None
        if not isinstance(station_id, str) or not station_id or len(station_id) > 64:
            raise ValueError("invalid_entry")
        if snapshot.get("id") is not None and entry.get("snapshot_id") is not None:
            if str(snapshot.get("id")) != str(entry.get("snapshot_id")):
                raise ValueError("invalid_entry")
        p_besser = snapshot.get("p_besser")
        if p_besser is not None:
            probability = _finite_float(p_besser)
            if probability is None or not (0.0 <= probability <= 1.0):
                raise ValueError("invalid_entry")
        outcome = entry.get("outcome")
        if outcome is not None:
            if isinstance(outcome, str):
                if outcome not in _OUTCOME_VALUES:
                    raise ValueError("invalid_entry")
            elif isinstance(outcome, dict):
                marker = outcome.get("outcome", outcome.get("status"))
                if marker not in _OUTCOME_VALUES:
                    raise ValueError("invalid_entry")
            else:
                raise ValueError("invalid_entry")
        try:
            key = (
                f"{emitted_at}|{station_id}|{fuel}|"
                f"{gate_context_key(snapshot.get('gate_context'))}|"
                f"{REPLAY_SETTLEMENT_CONTRACT}"
            )
        except Exception:
            raise ValueError("invalid_entry") from None
        expected_id = "replay-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        if entry.get("id") != expected_id:
            raise ValueError("invalid_entry")
    return entries


def import_worker_result(
    settings, worker_id: str, payload: dict[str, Any], session_id: str | None = None
) -> dict[str, Any]:
    """Ergebnis-Bundle übernehmen: prüft Plan/Hash/Schema, schreibt atomar.

    Reihenfolge ist der Vertrag: **erst validieren, dann schreiben** — und
    das alles als eine Transaktion unter ``_IMPORT_LOCK``:

    1. Identität (Zuweisung + Sitzungs-Token), Plan, Schema.
    2. Bundle-Bindung gegen die **vom NAS ausgestellten** Hashes
       (``bundle_hash`` im Job-Zustand) — eine vom Worker erfundene
       Bundle-Identität zählt nicht, auch mit frisch gerechnetem
       ``result_hash`` nicht.
    3. ``result_hash`` über die gelieferten Bytes nachrechnen.
    4. Idempotenz: derselbe Hash dieser Sitzung → gespeicherte Antwort
       zurück (der Client darf nach einer verlorenen Antwort gefahrlos
       exakt dieselbe Lieferung wiederholen).
    5. Zustandsmatrix: ``paused``/``ok``/``failed`` nur aus einem lebenden
       Lauf heraus.
    6. Tiefe Validierung von Einträgen, Checkpoint und Bericht.

    Erst dann wird geschrieben (Evidenz idempotent über ``record_evidence``,
    Checkpoint, Endzustand, gespeicherte Import-Antwort). Scheitert ein
    Schreiben halbwegs, bleibt die Spur (``last_import_error``) sichtbar und
    derselbe Import kann wiederholt werden — Evidence-Zeilen deduplizieren
    per ID, der Endzustand wird nie doppelt verbucht. Die Kalibrierung ist
    kein Teil der Transaktion: Scheitert sie, merkt sich der Job
    ``calibration_pending`` und der Scheduler holt sie nach.
    """
    if not isinstance(payload, dict):
        raise ValueError("invalid_payload")
    with _IMPORT_LOCK:
        state = _remote_state_for_worker(
            settings, worker_id, payload.get("job_id"), session_id
        )
        status = str(payload.get("status") or "")
        if status not in ("ok", "paused", "failed"):
            raise ValueError("invalid_status")
        if str(payload.get("plan_key") or "") != str(state.get("plan_key") or ""):
            raise ValueError("plan_mismatch")
        if str(payload.get("schema_hash") or "") != replay_schema_hash():
            raise ValueError("schema_mismatch")
        expected_bundle = str(state.get("bundle_hash") or "")
        claimed_bundle = str(payload.get("bundle_hash") or "")
        if expected_bundle and claimed_bundle != expected_bundle:
            raise ValueError("bundle_hash_mismatch")
        entries_raw = payload.get("entries") or []
        if not isinstance(entries_raw, list) or len(entries_raw) > REMOTE_MAX_ENTRIES:
            raise ValueError("invalid_entries")
        checkpoint_raw = payload.get("checkpoint")
        expected_hash = result_hash(
            entries_raw,
            payload.get("summary"),
            checkpoint_raw,
            job_id=str(state.get("job_id")),
            plan_key=str(state.get("plan_key") or ""),
            bundle_digest=claimed_bundle or expected_bundle,
        )
        if str(payload.get("result_hash") or "") != expected_hash:
            raise ValueError("result_hash_mismatch")
        # Idempotente Wiederholung (Antwort verloren): dieselbe Lieferung,
        # dieselbe Antwort — kein zweiter Abschluss, kein zweiter Bericht.
        if str(state.get("last_import_result_hash") or "") == expected_hash and (
            session_id is None
            or str(state.get("last_import_session") or "") in ("", str(session_id))
        ):
            stored_response = state.get("last_import_response")
            if isinstance(stored_response, dict):
                return dict(stored_response)
        if str(state.get("state") or "") not in REPLAY_LIVE_STATES:
            raise ValueError("job_already_final")
        entries = _validate_result_entries(entries_raw, state)
        summary = _validate_summary(payload.get("summary"))
        checkpoint = (
            _validate_checkpoint(checkpoint_raw, state) if status == "paused" else None
        )
        finished_at = dt.datetime.now(UTC).isoformat()
        try:
            if status == "paused":
                stored = record_evidence(settings, entries)
                write_checkpoint(settings, checkpoint)
                response = {
                    "ok": True,
                    "status": "paused",
                    "job_id": state.get("job_id"),
                    "written": stored["written"],
                    "skipped": stored["skipped"],
                }
                write_job_state(
                    settings,
                    state="paused",
                    paused_at=finished_at,
                    pause_requested_at=None,
                    cursor=checkpoint.get("cursor"),
                    done=checkpoint.get("done"),
                    total=checkpoint.get("total"),
                    last_result={
                        "status": "paused",
                        "run_id": state.get("job_id"),
                        "from_date": state.get("from_date"),
                        "to_date": state.get("to_date"),
                        "cursor": checkpoint.get("cursor"),
                        "done": checkpoint.get("done"),
                        "total": checkpoint.get("total"),
                        "evidence_written": stored["written"],
                        "evidence_skipped": stored["skipped"],
                    },
                    last_import_result_hash=expected_hash,
                    last_import_session=str(session_id or ""),
                    last_import_response=response,
                )
                _write_remote_progress(
                    settings,
                    state_value="paused",
                    phase="replay_simulate",
                    step=int(checkpoint.get("done") or 0),
                    total=int(checkpoint.get("total") or 0),
                    label=str(checkpoint.get("cursor") or ""),
                    message="Pausiert — Stand auf dem NAS gespeichert",
                    started_at=str(state.get("started_at") or finished_at),
                )
                _release_run(settings, "paused")
                return response
            # ``ok``/``failed``: Laufbericht wie beim lokalen Ende, danach
            # Kalibrierung (als nachholbarer Folgeschritt, s. o.).
            run_entry: dict[str, Any] = {
                "run_id": state.get("job_id"),
                "started_at": state.get("started_at"),
                "finished_at": finished_at,
                "from_date": summary.get("from_date") or state.get("from_date"),
                "to_date": summary.get("to_date") or state.get("to_date"),
                "fuel": summary.get("fuel") or state.get("fuel") or "e10",
                "status": status,
                "execution": "remote",
                "worker_hostname": state.get("worker_hostname"),
                "days_total": summary.get("days_total") or summary.get("days"),
                "days_ok": summary.get("days_ok") or summary.get("folds_ok"),
                "days_error": summary.get("days_error") or summary.get("folds_failed"),
                "actions": summary.get("actions") or {},
                "skip_reasons": summary.get("skip_reasons") or {},
                "decline_reasons": summary.get("decline_reasons") or {},
                "errors": (summary.get("errors") or [])[:20],
                "duration_s": summary.get("duration_s"),
            }
            for key in RUN_BREAKDOWN_FIELDS:
                if summary.get(key) is not None:
                    run_entry[key] = summary.get(key)
            stored = record_evidence(settings, entries, run=run_entry)
            clear_checkpoint(settings)
            calibration = None
            calibration_pending = False
            if status == "ok":
                try:
                    from .calibration_job import run_calibration

                    calibration = run_calibration(settings, progress=None)
                except Exception:
                    calibration = {"status": "failed"}
                    calibration_pending = True
            gate: dict[str, Any] = {}
            try:
                from .feedback import load_store

                gate = replay_gate_summary(load_store(settings))
            except Exception as exc:
                gate = {"error": f"{type(exc).__name__}: {exc}"}
            if status == "failed":
                final_state = "failed"
            elif run_entry.get("days_error") or run_entry.get("degraded"):
                final_state = "partial"
            else:
                final_state = "success"
            runs = [
                *list(state.get("runs") or []),
                {**run_entry, "status": final_state},
            ]
            result_data = {
                **run_entry,
                "status": final_state,
                "evidence": stored,
                "evidence_written": stored["written"],
                "evidence_skipped": stored["skipped"],
                "calibration": calibration,
                "gate": gate,
            }
            response = {
                "ok": True,
                "status": final_state,
                "job_id": state.get("job_id"),
                "written": stored["written"],
                "skipped": stored["skipped"],
                "calibration": calibration,
            }
            write_job_state(
                settings,
                state=final_state,
                finished_at=finished_at,
                error_code="remote_failed" if status == "failed" else None,
                error_detail=str(summary.get("detail") or "")[:400] or None,
                last_result=result_data,
                runs=runs[-20:],
                paused_at=None,
                pause_requested_at=None,
                assignment="done",
                done=run_entry.get("days_total") or state.get("total"),
                total=run_entry.get("days_total") or state.get("total"),
                cursor=run_entry.get("to_date") or state.get("cursor"),
                calibration_pending=True if calibration_pending else None,
                last_import_result_hash=expected_hash,
                last_import_session=str(session_id or ""),
                last_import_response=response,
            )
            _write_remote_progress(
                settings,
                state_value=final_state,
                phase="done",
                step=int(run_entry.get("days_total") or 0),
                total=int(run_entry.get("days_total") or 0),
                message=f"{stored['written']} Replay-Zeilen geschrieben (Worker)",
                done=True,
                started_at=str(state.get("started_at") or finished_at),
            )
            _release_run(settings, final_state)
            return response
        except Exception as exc:
            # Halb geschriebene Transaktion sichtbar machen, nie still
            # klemmen: Der Lauf bleibt lebendig (gleicher Import ist
            # wiederholbar, Evidence dedupliziert), die Spur sagt warum.
            try:
                write_job_state(
                    settings,
                    last_import_error=f"{type(exc).__name__}: {exc}"[:300],
                )
            except Exception:
                pass
            raise


def _queue_remote_job_locked(
    settings,
    state: dict[str, Any],
    checkpoint: dict[str, Any] | None,
    *,
    fresh: bool = False,
) -> dict[str, Any]:
    """Remote-Lauf erneut in die Warteschlange stellen (Lock gehalten).

    ``fresh=True`` (unterbrochen **ohne** Checkpoint): neuer ``job_id`` und
    neuer Plan-Key — der alte Versuch ist Geschichte, seine Hashes und
    Import-Idempotenz dürfen nicht in den neuen Lauf ragen. Mit Checkpoint
    bleibt die Identität (derselbe Lauf, gleicher Plan, neuer Versuch:
    Sitzungs-Token und ausgestellte Hashes werden verwerfen, das Bundle
    wird mit dem Checkpoint neu aufgebaut).
    """
    resumed_at = dt.datetime.now(UTC).isoformat()
    fields: dict[str, Any] = {
        "state": "running",
        "assignment": "queued",
        "assigned_worker_id": None,
        "assigned_at": None,
        "assignment_token": None,
        "resumed_at": resumed_at,
        "paused_at": None,
        "pause_requested_at": None,
        "finished_at": None,
        "error_code": None,
        "error_detail": None,
        "bundle_hash": None,
        "dataset_hash": None,
        "config_hash": None,
        "polling_hash": None,
        "engine_hash": None,
        "last_import_result_hash": None,
        "last_import_response": None,
        "last_import_session": None,
        "last_progress_at": None,
        "cursor": (checkpoint or {}).get("cursor", state.get("cursor")),
        "done": (checkpoint or {}).get("done", state.get("done")),
        "total": (checkpoint or {}).get("total", state.get("total")),
    }
    if fresh:
        job_id = uuid.uuid4().hex[:16]
        from_date = str(state.get("from_date") or REPLAY_FROM_DEFAULT)
        last_day = str(state.get("to_date") or from_date)
        fuel = str(state.get("fuel") or "e10")
        fields.update(
            job_id=job_id,
            run_id=job_id,
            plan_key=compute_plan_key(settings, from_date, last_day, fuel),
            cursor=None,
            done=0,
            total=None,
        )
        clear_checkpoint(settings)
    updated = _write_job_state_locked(settings, **fields)
    return {
        "status": "resumed",
        "job": REPLAY_JOB,
        "execution": "remote",
        "job_id": updated.get("job_id"),
        "target_worker_id": updated.get("target_worker_id"),
        "from_date": updated.get("from_date"),
        "to_date": updated.get("to_date"),
        "cursor": updated.get("cursor"),
        "done": updated.get("done"),
        "total": updated.get("total"),
        "resumed_at": resumed_at,
    }


def _run_replay_thread(
    settings,
    from_date: str,
    to_date: str | None,
    checkpoint: dict[str, Any] | None = None,
) -> None:
    """Hintergrund-Lauf: Fortschritt, Zustand, Fehlerbild — nie still.

    ``checkpoint`` setzt einen pausierten Lauf am gespeicherten Tages-Cursor
    fort: derselbe ``run_id``, dieselben Zähler, keine zweite Rechnung für
    Tage, die schon im Ledger stehen.
    """
    from .progress import JobProgress

    progress = JobProgress(settings, REPLAY_JOB)
    run_started_stamp = progress.started.isoformat().replace("+00:00", "Z")
    state = "failed"
    paused = False

    def pause_check() -> bool:
        """Pause-Wunsch: Prozess-Flag **oder** ehrlicher ``pausing``-Stand.

        Der Datei-Weg fängt den Fall ab, dass der Wunsch aus einem anderen
        Prozess kam (z. B. Neustart des Webprozesses bei laufendem Worker).
        """
        if _PAUSE.is_set():
            return True
        try:
            return str(_read_job_state(settings).get("state")) == "pausing"
        except Exception:
            return False

    def note_checkpoint(info: dict[str, Any]) -> None:
        """Live-Cursor in den Job-Zustand schreiben (Tag für Tag)."""
        try:
            if str(_read_job_state(settings).get("state")) in REPLAY_LIVE_STATES:
                write_job_state(settings, **info)
        except Exception:
            pass

    try:
        # Ein fortgesetzter Lauf behält die Bedingungen seines ersten
        # Abschnitts: gleiche Entscheidungszeiten, gleicher Kraftstoff. Sonst
        # entstünden in einem Lauf zwei Kohorten (z. B. nach einem Update der
        # ``REPLAY_DECISION_HOURS``), und der Bericht vergliche Äpfel mit
        # Birnen.
        resumed_options: dict[str, Any] = {}
        if checkpoint:
            hours = checkpoint.get("decision_hours")
            if isinstance(hours, list) and hours:
                resumed_options["decision_hours"] = tuple(
                    float(hour) for hour in hours if isinstance(hour, (int, float))
                )
            fuel = checkpoint.get("fuel")
            if isinstance(fuel, str) and fuel:
                resumed_options["fuel"] = fuel
        result = run_replay_job(
            settings,
            from_date=from_date,
            to_date=to_date,
            progress=progress,
            pause_check=pause_check,
            checkpoint=checkpoint,
            on_checkpoint=note_checkpoint,
            **resumed_options,
        )
        if result.get("status") == "paused":
            # Checkpoint liegt bereits (run_replay_job schreibt ihn vor dem
            # Fortschritt). Hier nur noch der ehrliche Job-Zustand.
            paused = True
            state = "paused"
            paused_at = result.get("paused_at") or dt.datetime.now(UTC).isoformat()
            write_job_state(
                settings,
                state="paused",
                paused_at=paused_at,
                pause_requested_at=None,
                finished_at=None,
                cursor=result.get("cursor"),
                done=result.get("done"),
                total=result.get("total"),
                pid=os.getpid(),
                last_result={
                    "status": "paused",
                    "run_id": result.get("run_id"),
                    "started_at": result.get("started_at"),
                    "from_date": result.get("from_date"),
                    "to_date": result.get("to_date"),
                    "fuel": result.get("fuel"),
                    "days_total": result.get("days_total"),
                    "days_ok": result.get("days_ok"),
                    "days_error": result.get("days_error"),
                    "evidence_written": result.get("evidence_written"),
                    "evidence_skipped": result.get("evidence_skipped"),
                    "actions": result.get("actions"),
                    "skip_reasons": result.get("skip_reasons"),
                    "decline_reasons": result.get("decline_reasons"),
                    "cursor": result.get("cursor"),
                    "done": result.get("done"),
                    "total": result.get("total"),
                },
            )
            if progress and progress.state != "paused":
                # ``run_replay_job`` hat den Fortschritt schon auf ``paused``
                # gesetzt (auch für den CLI-Weg ohne Thread). Kein zweiter
                # Eintrag im Job-Log für denselben Halt.
                try:
                    progress.suspend(
                        "paused",
                        f"Pausiert bei {result.get('cursor') or '—'} "
                        f"(Tag {result.get('done')}/{result.get('total')})",
                    )
                except Exception:
                    pass
            return
        state = (
            "success"
            if result.get("status") == "ok"
            and not result.get("folds_failed")
            and not result.get("degraded")
            else "partial"
            if result.get("status") == "ok"
            else "failed"
            if result.get("status") == "failed"
            else "waiting"
        )
        finished_at = dt.datetime.now(UTC).isoformat()
        result_data = {
            key: result.get(key)
            for key in (
                "status",
                "run_id",
                "started_at",
                "finished_at",
                "duration_s",
                "fuel",
                "from_date",
                "to_date",
                "days",
                "days_total",
                "days_ok",
                "days_error",
                *RUN_BREAKDOWN_FIELDS,
                "export",
                "evidence_written",
                "evidence_skipped",
                "folds_ok",
                "folds_failed",
                "actions",
                "skip_reasons",
                "decline_reasons",
                "evidence",
                "calibration",
                "gate",
                "errors",
            )
        }
        previous_state = _read_job_state(settings)
        log_path = settings.runtime / "jobs" / "replay.log"
        try:
            run_logs = [
                line
                for line in log_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if line.split(" ", 1)[0] >= run_started_stamp
            ][-100:]
        except OSError:
            run_logs = []
        run_entry = {
            **result_data,
            "run_id": result_data.get("run_id") or uuid.uuid4().hex[:12],
            "started_at": result_data.get("started_at")
            or previous_state.get("started_at"),
            "finished_at": finished_at,
            "duration_s": result_data.get("duration_s"),
            "from_date": result_data.get("from_date") or from_date,
            "to_date": result_data.get("to_date") or to_date,
            "status": state,
            "logs": run_logs,
        }
        runs = list(previous_state.get("runs") or [])
        runs.append(run_entry)
        # Der Lauf ist zu Ende: Ein Checkpoint aus einer früheren Pause würde
        # beim nächsten „Fortsetzen“ Tage überspringen, die dieser Lauf schon
        # gerechnet hat. Deshalb hier aufräumen — und den Cursor auf dem
        # letzten Tag stehen lassen (lesbarer Abschluss).
        clear_checkpoint(settings)
        write_job_state(
            settings,
            state=state,
            finished_at=finished_at,
            error_code=result.get("error_code"),
            error_detail=result.get("detail"),
            last_result=result_data,
            runs=runs[-20:],
            paused_at=None,
            pause_requested_at=None,
            cursor=result.get("to_date") or previous_state.get("cursor"),
            done=result.get("days_total"),
            total=result.get("days_total"),
        )
    except Exception as exc:  # ein Lauffehler darf den Job nicht unsichtbar lassen
        finished_at = dt.datetime.now(UTC).isoformat()
        previous_state = _read_job_state(settings)
        runs = list(previous_state.get("runs") or [])
        started_at = previous_state.get("started_at")
        try:
            duration_s = max(
                0.0,
                (
                    dt.datetime.fromisoformat(finished_at)
                    - dt.datetime.fromisoformat(str(started_at))
                ).total_seconds(),
            )
        except (TypeError, ValueError):
            duration_s = None
        log_path = settings.runtime / "jobs" / "replay.log"
        try:
            run_logs = [
                line
                for line in log_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if line.split(" ", 1)[0] >= run_started_stamp
            ][-100:]
        except OSError:
            run_logs = []
        runs.append(
            {
                "run_id": uuid.uuid4().hex[:12],
                "status": "failed",
                "started_at": started_at,
                "finished_at": finished_at,
                "duration_s": duration_s,
                "from_date": from_date,
                "to_date": to_date,
                "fuel": "e10",
                "days_total": 0,
                "days_ok": 0,
                "days_error": 0,
                "evidence_written": 0,
                "evidence_skipped": 0,
                "decline_reasons": {},
                "skip_reasons": {},
                "errors": [{"error": f"{type(exc).__name__}: {exc}"[:400]}],
                "logs": run_logs,
            }
        )
        write_job_state(
            settings,
            state="failed",
            finished_at=finished_at,
            error_code="replay_failed",
            error_detail=f"{type(exc).__name__}: {exc}"[:400],
            runs=runs[-20:],
            pause_requested_at=None,
        )
        try:
            progress.finish("failed", "replay_failed")
        except Exception:
            pass
    finally:
        # Ein früher Ausstieg (kein Tag im Fenster, Abbruch) darf keinen
        # „Läuft …“-Geist hinterlassen: Sonst beantwortet der Knopf jede
        # Anfrage mit 409, bis der Fortschritt veraltet ist. Eine Pause ist
        # kein Ausstieg — ihr Fortschritt bleibt absichtlich stehen.
        if not paused and not progress.done:
            try:
                progress.finish(state, "beendet")
            except Exception:
                pass
        _release_run(settings, "paused" if paused else state)
