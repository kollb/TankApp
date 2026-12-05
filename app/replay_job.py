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
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import shutil
import hashlib
import multiprocessing as mp
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from functools import partial
import threading
import time
import uuid
from typing import Any, Callable

import pandas as pd

from .replay import DECISION_PARAMS, REPLAY_SEED, fold_origins, load_holdout, run_fold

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
    decision_hour: int = 12,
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
    try:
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
    return frame, summary


def evidence_entry(fold, *, fuel: str = "e10") -> dict[str, Any] | None:
    """Store-Eintrag eines Folds — oder ``None`` (mit Grund im Laufbericht)."""
    from .feedback import REPLAY_SETTLEMENT_CONTRACT
    from .gate_context import gate_context_key

    evidence = fold.evidence or {}
    snapshot = evidence.get("snapshot")
    if not isinstance(snapshot, dict):
        return None
    snap = {**snapshot, "source": REPLAY_SOURCE}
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
        "snapshot_id": snap.get("id"),
        "snapshot": snap,
        "episode_id": None,
        "settled_at": fold.origin,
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
# wird bei Überschreitung fail-closed unlesbar. Ein Replay-Eintrag wiegt
# ~2 KB; 500 Zeilen (~1 MB) decken zwei volle Fenster (01.04.–gestern ≈ 240
# Tage) und lassen Luft für eine zweite Kohorte. Mehr wäre kein Nachweis,
# sondern ein Risiko für den Live-Ledger.
REPLAY_MAX_SETTLEMENTS = 500
REPLAY_MAX_RUNS = 50


def record_evidence(
    settings,
    entries: list[dict[str, Any]],
    *,
    now: dt.datetime | None = None,
    run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Replay-Evidenz idempotent in ``store["replay"]`` schreiben.

    Schlüssel ist ``id`` (Emit-Zeitpunkt + Station + Kraftstoff + Kohorte +
    Settlement-Vertrag): Ein zweiter Lauf derselben Kohorte fügt nichts
    doppelt hinzu und überschreibt keine bestehende Zeile. Ein neuer Vertrag
    kann dieselbe Historie kohortenrein erneut abrechnen.

    ``run`` schreibt einen knappen Laufbericht nach ``replay["runs"]``
    (Zeitraum, Tage, geschriebene/übersprungene Zeilen). Beide Bereiche sind
    gedeckelt: Ein Replay darf den Live-Ledger nicht in die 10-MB-Grenze
    treiben.
    """
    from .feedback import locked_store

    now = now or dt.datetime.now(UTC)
    written = 0
    skipped = 0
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
        settlements = list(replay.get("settlements") or [])
        if len(settlements) > REPLAY_MAX_SETTLEMENTS:
            # Älteste zuerst — die jüngste Historie ist die nächste an der
            # aktuellen Regime-Kante.
            settlements.sort(key=lambda item: str(item.get("replay_day") or ""))
            replay["settlements"] = settlements[-REPLAY_MAX_SETTLEMENTS:]
            replay["truncated"] = True
        replay["updated_at"] = now.isoformat()
        replay["source"] = REPLAY_SOURCE
        store["replay"] = replay
    return {"written": written, "skipped": skipped, "total": written + skipped}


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


def _init_replay_worker(dataset, settings, cfg, params, fuel):
    _REPLAY_WORKER_DATA.update(
        dataset=dataset, settings=settings, cfg=cfg, params=params, fuel=fuel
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
    )


#: Speicherbedarf eines Replay-Workers, grob aber ehrlich: ein Fold hält
#: Pfade der Größe ``B × Horizont`` (2000 × 2016 float64 ≈ 32 MB) plus
#: Backtest-Zwischenstände, Projektions-Kopien und pandas-Rahmen. Gemessen
#: auf der Referenzbox: ~0,45 GB RSS je Arbeiter bei B=2000; für den NAS
#: wird mit 0,5 GB gerechnet, damit die Grenze nicht zu knapp sitzt.
REPLAY_WORKER_BYTES = 500 * 1024 * 1024


def replay_workers(*, memory_budget_bytes: int | None = None) -> int:
    """Worker für unabhängige Replay-Tage — CPU- **und** RAM-gedeckelt.

    ``TANKAPP_REPLAY_WORKERS`` setzt die Obergrenze (0 = automatisch). Der
    automatische Wert ist das Minimum aus CPU-Zahl und dem, was das
    Speicherbudget hergibt (``TANKAPP_REPLAY_MEMORY_MB``, Default 0/auto =
    halbe Systemspeichermenge). Ohne diese Grenze startet ein 4-Kern-NAS
    bei B=2000 vier Arbeiter à ~0,5 GB — auf einem 2-GB-Gerät der sichere
    Weg in den OOM-Killer, und der Replay stirbt mitten im Lauf.
    """
    from .model_jobs import available_cpu_count

    try:
        value = int(os.environ.get("TANKAPP_REPLAY_WORKERS", "0"))
    except ValueError:
        value = 0
    if value > 0:
        ceiling = value
    else:
        ceiling = min(8, available_cpu_count())
    if memory_budget_bytes is None:
        try:
            budget_mb = int(os.environ.get("TANKAPP_REPLAY_MEMORY_MB", "0"))
        except ValueError:
            budget_mb = 0
        if budget_mb > 0:
            memory_budget_bytes = budget_mb * 1024 * 1024
        else:
            try:
                total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            except (ValueError, OSError, AttributeError):
                total = 0
            # Die Hälfte des Systemspeichers ist für die Arbeiter reserviert;
            # der Rest bleibt für den Elternprozess, pandas und den Store.
            memory_budget_bytes = int(total * 0.5) if total else 0
    if memory_budget_bytes:
        by_memory = max(1, int(memory_budget_bytes // REPLAY_WORKER_BYTES))
        ceiling = min(ceiling, by_memory)
    return max(1, min(64, ceiling))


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
) -> dict[str, Any]:
    """Replay über die Historie, Evidenz in den Store, Kalibrierung danach.

    ``dataset``/``settings_factory`` sind für Tests und den synthetischen
    Lauf da; im Betrieb kommt der Datensatz aus InfluxDB und die
    Fold-Settings aus den laufenden Einstellungen (nur Daten/Archiv
    umgelenkt).
    """
    from .config import engine_config

    from_date = from_date or REPLAY_FROM_DEFAULT
    cfg = cfg or engine_config(settings)
    decision_hour = int(getattr(settings, "decision_hour", 12) or 12)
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
    total = len(origins)
    started = dt.datetime.now(UTC)
    started_clock = time.monotonic()
    run_id = uuid.uuid4().hex[:12]
    factory = settings_factory or (lambda workdir: _scratch_settings(settings, workdir))
    workdir = settings.runtime / "replay" / "folds" / run_id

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
                    "waiting", f"replay_export_failed: {type(exc).__name__}"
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
    dataset = dataset.dropna(subset=["timestamp", "price", "station_id"])
    if dataset.empty:
        return empty_dataset_result()

    actions: dict[str, int] = {}
    reasons: dict[str, int] = {}
    declines: dict[str, int] = {}
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    fold_days: set[str] = set()
    if progress:
        progress.phase(
            "replay_simulate",
            total=total,
            message=f"{total} Tage Punkt für Punkt nachrechnen",
        )
    now = (
        dt.datetime.combine(today, dt.time.max, tzinfo=UTC)
        if today
        else dt.datetime.now(UTC)
    )
    regime_start = active_regime_start(settings, fuel, now)
    pending = []
    completed = 0
    for index, origin in enumerate(origins, start=1):
        if regime_start is not None and origin < regime_start:
            reasons["pre_regime"] = reasons.get("pre_regime", 0) + 1
            completed += 1
            if progress:
                progress.step(
                    completed,
                    label=f"Tag {completed}/{total} · {origin.tz_convert(cfg.timezone).date()} · übersprungen (pre_regime)",
                )
        else:
            pending.append((index, origin))

    def collect(index, fold):
        nonlocal completed
        completed += 1
        evidence = fold.evidence or {}
        fold_dir = workdir / f"fold-{index:04d}"
        if fold.error:
            errors.append({"day": fold.day, "error": fold.error})
            reasons["fold_error"] = reasons.get("fold_error", 0) + 1
        else:
            fold_days.add(fold.day)
            action = evidence.get("action") or "no_advice"
            actions[action] = actions.get(action, 0) + 1
            entry = evidence_entry(fold, fuel=fuel)
            if entry is not None:
                entries.append(entry)
            else:
                reason = str(evidence.get("reason") or "no_evidence")
                reasons[reason] = reasons.get(reason, 0) + 1
                # Warum die Tabelle schwieg, ist die eigentliche Frage: Der
                # ``decline_reason`` steht im Snapshot und wird hier gezählt,
                # damit der Laufbericht "kein Vorteil ≥ θ" von "keine Daten"
                # trennt — sonst bleibt ``no_advice`` eine leere Antwort.
                decline = evidence.get("decline_reason")
                if decline:
                    declines[str(decline)] = declines.get(str(decline), 0) + 1
        # Ein Fold hinterlässt ~8 MB (Archiv-Kopie, veröffentlichte Prognosen,
        # Backtest-Cache). 150–240 Tage wären sonst bis zu 2 GB toter Bestand
        # im Laufzeitordner. Aufgeräumt wird **nach** dem Lesen der Evidenz und
        # nur nach Erfolg — ein fehlgeschlagener Fold bleibt zum Nachsehen.
        if not fold.error:
            shutil.rmtree(fold_dir, ignore_errors=True)
        if progress:
            label = f"Tag {completed}/{total} · {fold.day}"
            if fold.error:
                label += " · Fehler"
                progress.note(f"{label}: {fold.error[:160]}", sticky=False)
            progress.step(completed, label=label)

    workers = min(replay_workers(), len(pending))
    # Custom factories are frequently closures supplied by test/CLI callers;
    # they cannot be pickled and deliberately keep the serial path.
    if workers <= 1 or settings_factory is not None:
        for index, origin in pending:
            fold = run_fold(
                dataset=dataset,
                settings_factory=factory,
                origin=origin,
                cfg=cfg,
                workdir=workdir / f"fold-{index:04d}",
                params=params or DECISION_PARAMS,
                fuel=fuel,
            )
            collect(index, fold)
    else:
        pool = ProcessPoolExecutor(
            max_workers=workers,
            mp_context=mp.get_context("spawn"),
            initializer=_init_replay_worker,
            initargs=(dataset, settings, cfg, params or DECISION_PARAMS, fuel),
        )
        try:
            futures = {
                pool.submit(
                    _run_replay_worker, origin, workdir / f"fold-{index:04d}"
                ): (index, origin)
                for index, origin in pending
            }
            for future in as_completed(futures):
                index, origin = futures[future]
                try:
                    fold = future.result()
                except Exception as exc:
                    from .replay import ReplayFold

                    fold = ReplayFold(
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
                    )
                collect(index, fold)
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    entries.sort(
        key=lambda entry: (entry.get("replay_origin") or "", entry.get("id") or "")
    )
    errors.sort(key=lambda error: error.get("day") or "")

    if progress:
        progress.phase(
            "replay_store", total=1, message="Evidenz in den Ledger schreiben"
        )
    stored = record_evidence(
        settings,
        entries,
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
        message = f"{stored['written']} Replay-Tage geschrieben"
        if errors:
            message += f" · {len(errors)} Fold-Fehler"
        message += (
            f" · n={gate.get('gate_n', 0)} "
            f"(live {gate.get('gate_n_live', 0)} / replay {gate.get('gate_n_replay', 0)}) · "
            f"{gate.get('gate_stage_label') or gate.get('gate_stage') or 'Stufe unbekannt'}"
        )
        progress.finish("partial" if errors else "success", message)
    return summary


# --- Job-Betrieb (Labor-Knopf) -------------------------------------------
#
# Der Replay hat keinen Kalenderplatz: Er läuft auf Anforderung, meldet sich
# über dieselbe Fortschrittsdatei wie die Intervall-Jobs und schreibt seinen
# Zustand nach ``runtime/jobs/replay.json`` (``public_job`` liest dort).
REPLAY_JOB = "replay"
_REPLAY_LOCK = threading.Lock()
_REPLAY_ACTIVE = threading.Event()


def write_job_state(settings, **fields: Any) -> dict[str, Any]:
    """Job-Zustand atomar schreiben (dieselbe Datei wie die Intervall-Jobs)."""
    from polling_plan import atomic_json

    path = settings.runtime / "jobs" / f"{REPLAY_JOB}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    current: dict[str, Any] = {}
    try:
        import json

        current = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        current = {}
    for key, value in fields.items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    atomic_json(path, current)
    return current


def reclaim_orphaned_replay(settings) -> dict[str, Any]:
    """Verwaister ``running``-Stand nach Prozess-Tod → ``interrupted``.

    Der Replay läuft als Thread im Server, nicht als Worker-Prozess. Stirbt
    der Container, bleibt ``runtime/jobs/replay.json`` sonst auf ``running``
    stehen — die GUI zeigt dauerhaft „Läuft …“ und der Start-Knopf bleibt
    gesperrt. ``pid`` und der Thread-Flag entscheiden, ob der Schreiber
    noch lebt.
    """
    from .progress import reclaim_orphaned_running

    return reclaim_orphaned_running(
        settings, REPLAY_JOB, thread_alive=_REPLAY_ACTIVE.is_set()
    )


def replay_running(settings) -> bool:
    """Läuft gerade ein Replay? (Prozess-Flag **oder** ehrlicher Job-Stand.)"""
    if _REPLAY_ACTIVE.is_set():
        return True
    state = reclaim_orphaned_replay(settings)
    return state.get("state") == "running"


def start_replay(
    settings,
    *,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict[str, Any]:
    """Replay asynchron starten (Labor-Knopf, ``POST /api/lab/replay``).

    Doppelstart ist ein Zustand, kein Fehler: ``status="running"`` samt
    laufendem Fortschritt — die GUI pollt ohnehin dieselbe Datei.
    """
    from_date = validate_from_date(from_date or REPLAY_FROM_DEFAULT)
    if to_date is not None:
        replay_window(from_date, to_date=to_date)
    if replay_running(settings):
        from .progress import read_progress

        return {
            "status": "running",
            "job": REPLAY_JOB,
            "from_date": from_date,
            "progress": read_progress(settings, REPLAY_JOB),
        }
    with _REPLAY_LOCK:
        if _REPLAY_ACTIVE.is_set():
            return {"status": "running", "job": REPLAY_JOB, "from_date": from_date}
        _REPLAY_ACTIVE.set()
    write_job_state(
        settings,
        state="running",
        started_at=dt.datetime.now(UTC).isoformat(),
        finished_at=None,
        error_code=None,
        error_detail=None,
        from_date=from_date,
        to_date=to_date,
        pid=os.getpid(),
    )
    thread = threading.Thread(
        target=_run_replay_thread,
        args=(settings, from_date, to_date),
        name="tankapp-replay",
        daemon=True,
    )
    thread.start()
    return {"status": "started", "job": REPLAY_JOB, "from_date": from_date}


def _run_replay_thread(settings, from_date: str, to_date: str | None) -> None:
    """Hintergrund-Lauf: Fortschritt, Zustand, Fehlerbild — nie still."""
    from .progress import JobProgress

    progress = JobProgress(settings, REPLAY_JOB)
    run_started_stamp = progress.started.isoformat().replace("+00:00", "Z")
    state = "failed"
    try:
        result = run_replay_job(
            settings,
            from_date=from_date,
            to_date=to_date,
            progress=progress,
        )
        state = (
            "success"
            if result.get("status") == "ok" and not result.get("folds_failed")
            else "partial"
            if result.get("status") == "ok"
            else "failed"
            if result.get("status") == "failed"
            else "waiting"
        )
        finished_at = dt.datetime.now(UTC).isoformat()
        current = write_job_state(
            settings,
            state=state,
            finished_at=finished_at,
            error_code=result.get("error_code"),
            error_detail=result.get("detail"),
            last_result={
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
            },
        )
        result_data = current.get("last_result") or {}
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
            "started_at": result_data.get("started_at") or current.get("started_at"),
            "finished_at": finished_at,
            "duration_s": result_data.get("duration_s"),
            "from_date": result_data.get("from_date") or from_date,
            "to_date": result_data.get("to_date") or to_date,
            "status": state,
            "logs": run_logs,
        }
        runs = list(current.get("runs") or [])
        runs.append(run_entry)
        write_job_state(settings, runs=runs[-20:])
    except Exception as exc:  # ein Lauffehler darf den Job nicht unsichtbar lassen
        finished_at = dt.datetime.now(UTC).isoformat()
        current = write_job_state(
            settings,
            state="failed",
            finished_at=finished_at,
            error_code="replay_failed",
            error_detail=f"{type(exc).__name__}: {exc}"[:400],
        )
        runs = list(current.get("runs") or [])
        started_at = current.get("started_at")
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
        write_job_state(settings, runs=runs[-20:])
        try:
            progress.finish("failed", "replay_failed")
        except Exception:
            pass
    finally:
        # Ein früher Ausstieg (kein Tag im Fenster, Abbruch) darf keinen
        # „Läuft …“-Geist hinterlassen: Sonst beantwortet der Knopf jede
        # Anfrage mit 409, bis der Fortschritt veraltet ist.
        if not progress.done:
            try:
                progress.finish(state, "beendet")
            except Exception:
                pass
        _REPLAY_ACTIVE.clear()
