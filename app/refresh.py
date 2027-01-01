"""One model-refresh operation on NAS or optional PC; only publish completed results."""

import datetime as dt
import hashlib
import json
import uuid

from .config import Settings, engine_config
from .data import metadata, publication, write_split_publication
from .decision_probability import DEFAULT_DECISION_PROBABILITY_MODE
from .worker import JobAborted


# Aufgaben je Station: Fit+24 h, +3 d, +7 d, Backtest (siehe app/model_jobs.py).
TASKS_PER_STATION = 4

# M2: Version der veröffentlichten Prognosekurve je Station. Nachträgliche
# Auswertung („welche Kurve war wann sichtbar und entscheidungsrelevant“)
# braucht diese Version plus Kalibrierungsstatus, Fingerprint und
# Eingabedaten — sie stehen je Zeile in der Veröffentlichung.
FORECAST_VERSION = 1

# Prüfstand §1.3: Der NAS-Job fährt den 21-Tage-Backtest, damit das
# Kriterium `at_least_21_complete_test_days_per_station` aus dem
# automatischen Lauf erfüllbar ist (bei 7 Tagen war es strukturell offen).
BACKTEST_DAYS = 21
# B2: Tage nach einer Niveau-Kante (inklusive), in denen der Fit den Schritt
# noch nicht messen kann. Danach gleicht ``engine.regimes`` das Niveau an, und
# die PIT-Form ist dieselbe wie davor: Die abgenommene Kurve gilt weiter. Bis
# 0.91.x stand hier die Länge des Trainingsfensters (45 Tage).
CALIBRATION_REGIME_BLACKOUT_DAYS = 2


def active_regime_monitor(bundle, origin):
    """Nur ein frischer Monitor-Befund darf den nächsten Live-Fit beeinflussen."""
    from .regime_monitor import evaluate_publication

    if not isinstance(bundle, dict):
        return False
    try:
        stamp = dt.datetime.fromisoformat(
            str(bundle.get("published_at")).replace("Z", "+00:00")
        )
        if stamp.tzinfo is None:
            return False
        age = origin.to_pydatetime() - stamp
    except (TypeError, ValueError, AttributeError):
        return False
    if age < dt.timedelta(0) or age > dt.timedelta(days=2):
        return False
    status = evaluate_publication(bundle.get("forecasts"))["status"]
    # Nur der bestätigte (beharrliche) Bruch greift in den Fit ein. ``warn``
    # verkürzte hier früher den Bootstrap, warf die abgenommene PIT-Kurve weg
    # und verschob den Lauf in eine eigene, leere Kohorte — die Sperre hielt
    # sich damit selbst am Leben.
    return status == "blocked"


def publication_regime_warning(bundle) -> bool:
    """Trägt die Vorgänger-Veröffentlichung einen **unbestätigten** Hinweis?"""
    from .regime_monitor import evaluate_publication

    if not isinstance(bundle, dict):
        return False
    return evaluate_publication(bundle.get("forecasts"))["status"] == "warn"


def _regime_transition(origin, cfg, fuel: str, *, confirmed: bool) -> bool:
    """Liegt der Lauf in der Übergangsfrist einer (un)bestätigten Kante?"""
    from engine.regimes import regime_breaks_utc

    from .gate_context import CONFIRMED_REGIME_STATUSES

    current_day = origin.tz_convert(cfg.timezone).date()
    for regime in regime_breaks_utc(cfg, fuel):
        if (regime["status"] in CONFIRMED_REGIME_STATUSES) is not confirmed:
            continue
        break_day = regime["at"].tz_convert(cfg.timezone).date()
        if (
            break_day
            <= current_day
            <= break_day + dt.timedelta(days=CALIBRATION_REGIME_BLACKOUT_DAYS)
        ):
            return True
    return False


def calibration_regime_blackout(origin, cfg, fuel: str) -> bool:
    """Verwirft eine alte PIT-Kurve nach einer **bestätigten** Kante.

    Dieselbe Trennung wie ``gate_context.regime_ref_for`` (A14): Eine nur
    angekündigte Kante ist ein Szenario und sperrt nichts
    (``calibration_regime_warning``).
    """
    return _regime_transition(origin, cfg, fuel, confirmed=True)


def calibration_regime_warning(origin, cfg, fuel: str) -> bool:
    """Angekündigte, nicht bestätigte Kante im Übergangsfenster: nur Hinweis."""
    return _regime_transition(origin, cfg, fuel, confirmed=False)


def calibration_fingerprint(calibration: object) -> str | None:
    """Provenienz-Fingerabdruck der aktiven Kurve (M2) — sonst None."""
    if not isinstance(calibration, dict):
        return None
    provenance = calibration.get("provenance")
    if isinstance(provenance, dict) and provenance.get("fingerprint"):
        return str(provenance["fingerprint"])
    return None


# 0.95.0 Entkopplung: Zielmodus der Entscheidungswahrscheinlichkeit in der
# Veröffentlichung. ``platt_logistic`` kalibriert direkt auf der
# entkoppelten Kohorte; ohne valides Artefakt fällt die Zeile ehrlich auf
# ``decoupled`` zurück — nie still auf ``raw`` (Altbestände ohne Feld sind
# definitionsgemäß ``raw`` und bleiben es). Eine Quelle mit
# ``app/decision_probability.py``; der Modus geht in den Replay-Plan-Key
# (``app/replay_job.compute_plan_key``) und die Modellvertrags-ID ein.
DECISION_PROBABILITY_PRODUCT_MODE = DEFAULT_DECISION_PROBABILITY_MODE


def decision_probability_fields(
    row: dict,
    *,
    fuel: str,
    cfg,
    origin,
    settings,
    decision_draws: dict | None,
    decision_detail: str | None = None,
) -> dict:
    """Publikationsfelder der entkoppelten Entscheidungswahrscheinlichkeit.

    * ``decision_probability_mode`` — tatsächlich wirksamer Modus; geht in
      die Modellvertrags-ID ein (eigene Kohorte, Cache-Invalidierung).
    * ``decision_draws_24h`` — Fenster-Minima des Entscheidungspfads
      (Punktpfad + Drift, ohne ``level_offsets``/``block_residuals``).
      Die Preisbänder (``draws_24h``) bleiben unverändert aus dem Vollpfad.
    * ``decision_calibration`` — Platt-Artefakt (``platt_logistic``),
      gefittet ausschließlich auf Ledger-Zeilen **strikt vor** dem lokalen
      Ursprungstag (``decision_calibration_before_day``) — kein Datenleck.
      Der Modus fällt ohne belastbaren Fit auf ``decoupled`` zurück und
      veröffentlicht den Grund (``decision_calibration_skip``) mit.

    ``row`` ist die bereits aufgebaute Stations-Zeile: Die Kohorten-
    Identität des Artefakts (Basis-Modellvertrag, PIT-Modus,
    Entscheidungsvertrag, Regime) wird aus genau den Feldern gelesen, die
    auch der Live-Pfad (``app/decide.py``) liest.
    """
    from .cohort_diagnose import decision_calibration_rows
    from .decision_probability import (
        MODE_DECOUPLED,
        MODE_PLATT,
        MODE_RAW,
        build_decision_calibration,
        calibration_identity,
        validate_decision_calibration,
    )
    from .gate_context import (
        decision_contract_id,
        forecast_calibration_mode,
        model_contract_id,
        regime_ref_for,
    )

    regime_ref, _pending = regime_ref_for(
        fuel, origin.to_pydatetime(), getattr(cfg, "regimes", None)
    )
    before_day = origin.tz_convert(cfg.timezone).date().isoformat()
    fields: dict = {
        "decision_probability_mode": DECISION_PROBABILITY_PRODUCT_MODE,
        "decision_draws_24h": decision_draws
        if isinstance(decision_draws, dict)
        else {},
        "decision_calibration": None,
        "decision_calibration_before_day": before_day,
        "decision_regime_ref": regime_ref,
    }
    if decision_detail:
        fields["decision_detail"] = decision_detail
    if not isinstance(decision_draws, dict) or not decision_draws.get("minima"):
        # Ohne Entscheidungspfad-Artefakt ist die entkoppelte P nicht
        # belegbar — die Zeile bleibt definitionsgemäß ``raw`` (identisches
        # Verhalten zu allen Veröffentlichungen vor 0.95.0).
        fields["decision_probability_mode"] = MODE_RAW
        fields["decision_calibration_skip"] = "decision_path_unavailable"
        return fields
    skip: str | None = None
    if DECISION_PROBABILITY_PRODUCT_MODE == MODE_PLATT:
        # Zielkohorte des Fits — dieselbe Identität, die das Artefakt später
        # trägt und die der Live-Pfad (``decision_artifact_for``) prüft.
        identity = {
            "fuel": fuel,
            "base_model_contract": model_contract_id(row),
            "calibration_mode": forecast_calibration_mode(row),
            "decision_contract": decision_contract_id(row),
            "regime_ref": regime_ref,
        }
        target_identity = calibration_identity(
            fuel=identity["fuel"],
            base_model_contract=identity["base_model_contract"],
            calibration_mode=identity["calibration_mode"],
            decision_contract=identity["decision_contract"],
            regime_ref=identity["regime_ref"],
        )
        try:
            # Kohortenrein: Der Fit sieht nur Zeilen derselben Basis-Kohorte.
            # Ohne diesen Filter mischten zwei Regime oder zwei
            # Kalibrierungsmodi dieselbe Kurve — belegt wäre sie für keine.
            rows = decision_calibration_rows(
                settings, fuel=fuel, identity=target_identity
            )
        except Exception as exc:  # Kalibrierung ist Opt-in: Der Modell-Lauf
            # darf an einem lesbaren, aber kaputten Ledger nicht scheitern.
            rows, skip = [], f"{type(exc).__name__}: {exc}"
        artifact, skip_reason = build_decision_calibration(
            rows,
            before_day=before_day,
            identity=identity,
            built_at=origin.isoformat(),
        )
        if skip is None and skip_reason:
            skip = skip_reason
        if artifact is not None and validate_decision_calibration(
            artifact, identity=target_identity, before_day=before_day
        ):
            fields["decision_calibration"] = artifact
        else:
            fields["decision_probability_mode"] = MODE_DECOUPLED
            if skip is None and artifact is not None:
                # Gefittet, aber von der Prüfung verworfen (Kohorte,
                # Tagesgrenze, Schema): Der Rückfall auf ``decoupled`` bekommt
                # einen Namen statt eines stillen Moduswechsels.
                skip = "artifact_rejected"
    if skip:
        fields["decision_calibration_skip"] = skip
    return fields


def input_fingerprint(parts: dict) -> str:
    """Stabiler SHA-256 über die Eingabedaten einer Prognose (M2)."""
    payload = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _mb(size: int) -> str:
    """Byte als MB in de-DE — die Zeile landet im Job-Log der GUI."""
    return f"{size / 1_000_000:.1f} MB".replace(".", ",")


def _report_publication_size(
    size: int,
    progress=None,
    *,
    largest_file_bytes: int | None = None,
    file_count: int | None = None,
) -> str:
    """O22: Die Größe der Veröffentlichung ins Job-Log — laut statt still.

    Der Alarm selbst kommt aus ``/api/v1/health`` (``app/alarms.py``): Dort ist
    er auch für eine Datei sichtbar, die ein älterer Lauf geschrieben hat, und
    er erreicht die Zustellung (``app/notify.py``). Das Log nennt die Zahl
    trotzdem — wer dem Lauf zuschaut, soll die Klippe kommen sehen, bevor
    ``read_json`` die Datei nicht mehr liest.

    Seit O22(d) ist die Veröffentlichung aufgeteilt (Index + eine Datei je
    Station); ``largest_file_bytes`` kennzeichnet diesen Modus, und die Klippe
    gilt der **einzelnen** Datei, nicht der Summe.

    Rückgabe ist die Log-Zeile (Tests prüfen sie, ohne ``capsys`` zu brauchen).
    """
    from .data import PUBLICATION_BUDGET_BYTES, READ_JSON_MAX_BYTES

    if largest_file_bytes is not None:
        if largest_file_bytes > READ_JSON_MAX_BYTES:
            text = (
                f"Veröffentlichung {_mb(size)} in {file_count} Stations-Dateien "
                f"plus Index — die größte Datei ({_mb(largest_file_bytes)}) liegt "
                f"über dem Leselimit {_mb(READ_JSON_MAX_BYTES)}: Die App kann "
                "sie nicht lesen und zeigt für diese Station „keine Prognose“."
            )
            sticky = True
        else:
            text = (
                f"Veröffentlichung {_mb(size)} gesamt: {file_count} "
                f"Stations-Dateien plus Index, größte Datei "
                f"{_mb(largest_file_bytes)} (Leselimit "
                f"{_mb(READ_JSON_MAX_BYTES)} je Datei)."
            )
            sticky = False
    elif size > READ_JSON_MAX_BYTES:
        text = (
            f"Veröffentlichung {_mb(size)} — über dem Leselimit "
            f"{_mb(READ_JSON_MAX_BYTES)}: Die App kann sie nicht lesen und "
            "zeigt überall „keine Prognose“."
        )
        sticky = True
    elif size > PUBLICATION_BUDGET_BYTES:
        text = (
            f"Veröffentlichung {_mb(size)} — über dem Budget "
            f"{_mb(PUBLICATION_BUDGET_BYTES)}, Leselimit {_mb(READ_JSON_MAX_BYTES)}."
        )
        sticky = True
    else:
        text = f"Veröffentlichung {_mb(size)} (Budget {_mb(PUBLICATION_BUDGET_BYTES)})."
        sticky = False
    print(f"models: {text}", flush=True)
    if progress:
        progress.note(text, sticky=sticky)
    return text


_HISTORY_STATE_NAME = "model-history-state.json"


def _history_state_path(settings: Settings):
    return settings.runtime / "engine" / _HISTORY_STATE_NAME


def _write_history_state(
    settings: Settings,
    *,
    ok: bool,
    generation: str | None = None,
    error_code: str | None = None,
) -> None:
    """Atomarer Schreib-Zustand der Modell-Historie (A4) für ``/v1/health``.

    ``last_ok_at`` überlebt jeden Fehler — die Datei sagt, wann zuletzt
    erfolgreich geschrieben wurde, nicht nur, was zuletzt schiefging.
    Best effort: Ein Defekt dieser Beobachtungsdatei darf den Job nicht
    kosten.
    """
    from engine.storage import write_json

    from .data import read_json

    path = _history_state_path(settings)
    previous = read_json(path, None)
    if not isinstance(previous, dict):
        previous = {}
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    state = {
        "ok": bool(ok),
        "generation": generation,
        "last_attempt_at": now,
        "last_ok_at": now if ok else previous.get("last_ok_at"),
        "error_code": None if ok else (error_code or "unknown"),
    }
    write_json(path, state)


def refresh(
    settings: Settings,
    now=None,
    progress=None,
    *,
    offline_dataset=None,
    offline_history_csv=None,
    offline_config=None,
    offline_backtest_cache_dir=None,
):
    # Heavy numerical dependencies are confined to this worker, not the live API.
    import pandas as pd
    import export_influx as influx
    from engine.bootstrap import bootstrap, write_csv
    from engine.data import load_observations, prepare_series
    from engine.models import SCHEMA_VERSION, law_since_utc
    from engine.calibration import calibration_envelope
    from engine.selection import (
        SelectionConfig,
        bootstrap_floor_note,
        compute_all as compute_selection,
    )
    from engine.storage import write_json
    from polling_plan import collector_lock
    from .selection import publish_selection
    from .gapfill import fill_gaps
    from .history import prepare_archive
    from .model_jobs import ModelTaskPool, model_parameter_fields, resolve_workers

    # B2 lernt nie auf der eben zu veröffentlichenden Zukunft: Die Fit-Aufgaben
    # erhalten ausschließlich den im *vorigen* Backtest gespeicherten,
    # zeitlich getrennt abgenommenen Kandidaten. Der aktuelle Backtest erzeugt
    # wiederum erst die Kandidatur für den nächsten Modell-Lauf.
    prior_publication = publication(settings)
    prior_calibration_candidates = {
        (
            row.get("city"),
            row.get("station_id"),
            str(row.get("fuel") or "").lower(),
        ): row.get("calibration_candidate")
        for row in prior_publication.get("forecasts", [])
        if isinstance(row, dict)
    }

    metas, error = metadata(settings)
    if error or (offline_dataset is None and not settings.influx_env.is_file()):
        if progress:
            progress.finish("waiting", error or "influx_not_configured")
        return {"state": "waiting", "error_code": error or "influx_not_configured"}
    # O36: eine Quelle — dieselbe Factory nutzt der standalone Selektions-Job
    # (Konzept §3.2 Feiertags-Dummy, §5.5 Schicht-A-Anker aus den Settings).
    if offline_config is not None and offline_dataset is None:
        raise ValueError("offline_config benötigt offline_dataset")
    if offline_backtest_cache_dir is not None and offline_dataset is None:
        raise ValueError("offline_backtest_cache_dir benötigt offline_dataset")
    cfg = offline_config if offline_config is not None else engine_config(settings)
    origin = (
        (pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz="UTC"))
        .tz_convert("UTC")
        .floor("5min")
    )
    local_day = origin.tz_convert(cfg.timezone).date()
    if offline_dataset is None:
        env = influx.load_config(settings.influx_env, timeout=60)
        env.validate()
        if progress:
            progress.note("Warte auf InfluxDB-Bereitschaft (Health ohne Token).")
        print("models: warte auf InfluxDB /health (bis zu 30 s) ...", flush=True)
        influx.wait_until_ready(env, timeout=30)
        lookup = influx.station_lookup(settings.polling)
    else:
        # Replay-Folds sind vollständig Point-in-Time aus der bereits
        # exportierten Historie gespeist. In diesem Zweig darf weder InfluxDB
        # noch ein Collector-Abgleich aufgerufen werden.
        env = lookup = None
    payload = json.loads(settings.polling.read_text(encoding="utf-8-sig"))
    cadence = len(payload["sets"]) * payload.get("request_interval_seconds", 300) / 60
    output = settings.runtime / "engine"
    output.mkdir(parents=True, exist_ok=True)
    # B17: Tages-Cache des 21-Tage-Backtests (app/backtest_cache.py).
    # TANKAPP_BACKTEST_CACHE=0 rechnet jeden Lauf neu (Gegenprobe).
    backtest_cache_dir = (
        (offline_backtest_cache_dir or output / "backtest-cache")
        if getattr(settings, "backtest_cache", True)
        else None
    )
    ids = {uid for _, uid in metas}
    if progress:
        progress.phase(
            "export",
            total=len(settings.model_fuels),
            message=f"{len(metas)} Stationen, "
            f"{len(settings.model_fuels)} Kraftstoff(e)",
        )
    print(
        f"models: {len(metas)} Stationen, Kraftstoffe "
        f"{','.join(settings.model_fuels)}, Cutoff {origin.isoformat()}",
        flush=True,
    )
    with collector_lock(output, label="Modellaktualisierung"):
        live_paths = []
        for fuel in settings.model_fuels:
            path = settings.runtime / "exports" / f"influx_{fuel}.csv.gz"
            if offline_dataset is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
                # Letzte Modellhistorie relativ zu diesem simulierten Ursprung,
                # nicht relativ zur Systemuhr. Die vollständige, bereits
                # geschnittene Fold-CSV speist Abdeckung und Modelltraining.
                offline = offline_dataset.loc[
                    offline_dataset["timestamp"]
                    >= origin - pd.Timedelta(days=settings.model_days)
                ]
                offline.to_csv(path, index=False)
                summary = {"rows": len(offline), "open_prices": None}
                print(
                    f"models: Offline-CSV {fuel}: {len(offline)} Zeilen "
                    f"(bis {origin.isoformat()})",
                    flush=True,
                )
            else:
                print(
                    f"models: exportiere InfluxDB {fuel} "
                    f"(letzte {settings.model_days} Tage) ...",
                    flush=True,
                )
                # Failure preserves the prior export and must not masquerade as a current update.
                summary = (
                    influx.export_prices(
                        env,
                        origin.to_pydatetime() - dt.timedelta(days=settings.model_days),
                        origin.to_pydatetime(),
                        lookup,
                        fuel,
                        path,
                        uuid_only=True,
                    )
                    or {}
                )
                print(
                    f"models: Export {fuel}: {summary.get('rows', '?')} Zeilen, "
                    f"{summary.get('open_prices', '?')} offene Preise",
                    flush=True,
                )
            if progress:
                progress.step(label=f"{fuel}: {summary.get('rows', '?')} Zeilen")
            live_paths.append(path)
        if progress:
            progress.phase(
                "coverage",
                total=max(1, len(settings.model_fuels)),
                message="Live-Abdeckung (90-Tage-Regel)",
            )
        print("models: prüfe Live-Abdeckung (90-Tage-Regel) ...", flush=True)
        all_live = True
        # Einmal geladen, zweimal genutzt: Die Live-Frames prüfen hier die
        # Abdeckung und liefern danach die Lückenfenster für die
        # Archiv-Füllung (kein doppelter Export-Parse).
        live_by_fuel = {}
        for fuel in settings.model_fuels:
            live, _ = load_observations(live_paths, cfg, fuel, ids)
            live_by_fuel[fuel] = live
            _, policy = bootstrap(live, cfg, origin, expected_poll_minutes=cadence)
            all_live &= ids == set(live.station_id) and all(
                item["mode"] == "live_only" for item in policy["stations"]
            )
            if progress:
                progress.step(label=f"Abdeckung {fuel}")
        print(
            f"models: alle Stationen live_only: {'ja' if all_live else 'nein'}",
            flush=True,
        )
        history_paths, archive_quality = [], {}
        if not all_live:
            start = local_day - dt.timedelta(days=settings.model_days)
            if progress:
                progress.phase("archive", message=f"Archiv {start} bis {local_day}")
            print(
                f"models: bereite Archiv {start} bis {local_day} auf ...",
                flush=True,
            )
            if offline_history_csv is not None:
                if offline_dataset is None:
                    raise ValueError("offline_history_csv benötigt offline_dataset")
                history_paths = [offline_history_csv]
                archive_quality = {"events": 1, "missing_days": 0}
            else:
                history_paths, archive_quality = prepare_archive(
                    settings.archive,
                    metas,
                    settings.model_fuels,
                    start,
                    local_day,
                    settings.runtime / "archive-cache",
                )
            print(
                f"models: Archiv: {archive_quality.get('events', '?')} Ereignisse, "
                f"{archive_quality.get('missing_days', '?')} fehlende Tage",
                flush=True,
            )
            if progress:
                progress.note(
                    f"Archiv: {archive_quality.get('events', '?')} Ereignisse, "
                    f"{archive_quality.get('missing_days', '?')} fehlende Tage"
                )
        # Polling-Lücken (z. B. gestern 12–13 Uhr) automatisch aus dem
        # Tankerkönig-Archiv schließen — echte Ereignisse, nur vergangene
        # Tage, nur Lückenfenster; Live behält immer Vorrang. Läuft auch bei
        # all_live: Eine Stundenlücke bricht die 90-Tage-Regel nicht, soll
        # aber trotzdem nicht als Loch ins Training.
        gapfill_paths, gapfill_quality = [], {}
        if progress:
            progress.phase("gapfill", message="Polling-Lücken aus Archiv schließen")
        print("models: suche Polling-Lücken für Archiv-Füllung ...", flush=True)
        try:
            if offline_dataset is not None:
                gapfill_quality = {"skipped": True, "reason": "offline_replay"}
            else:
                gapfill_paths, gapfill_quality = fill_gaps(
                    settings,
                    cfg,
                    metas,
                    list(settings.model_fuels),
                    live_by_fuel,
                    origin,
                    cadence,
                    progress=progress,
                )
        except JobAborted:
            # S4: Abbruch läuft durch — kein „Lückenfüllung übersprungen“,
            # das den Lauf nach SIGTERM weiterlaufen lassen würde.
            raise
        except Exception as exc:
            # Die Füllung ist Kür: Scheitert sie, läuft das Training mit den
            # Lücken weiter statt ganz auszufallen — ehrlich vermerkt.
            print(f"models: Lückenfüllung übersprungen ({exc})", flush=True)
            gapfill_quality = {"skipped": True, "reason": str(exc)[:200]}
            if progress:
                progress.note("Lückenfüllung übersprungen — Training mit Lücken")
        forecasts, models, policies, failures = [], [], [], []
        selections = {}
        # B30: Messung zur 12-Uhr-Bodenkante. Der Befund verlangt, vor dem
        # Schnitt zu zählen, wie viel vorgesetzliches Muster im Bestand
        # steckt — sonst ist „die Kante ändert heute nichts" eine Behauptung.
        law_floor_stamp = law_since_utc(cfg)
        law_quality = {
            "law_floor": law_floor_stamp.isoformat(),
            "points_total": 0,
            "points_before_law": 0,
            "gapfill_events_before_law": int(
                gapfill_quality.get("events_before_law", 0) or 0
            ),
            "by_fuel": {},
        }
        # Der Fit-Block ist der lange Teil: je Station laufen vier Aufgaben
        # (24 h, +3 d, +7 d, Backtest) — der Fortschritt zählt sie einzeln,
        # damit „Schritt x/y“ die Wartezeit erklärt.
        fit_total = len(metas) * len(settings.model_fuels) * TASKS_PER_STATION
        fit_done = 0
        # Prozessparallel (Konzept §9.4): 0/None = automatisch (CPU-Kerne).
        workers = resolve_workers(getattr(settings, "model_workers", 0) or None)
        if workers > 1:
            print(f"models: {workers} Prozesse für Fit/Prognose/Backtest", flush=True)
        for fuel_index, fuel in enumerate(settings.model_fuels):
            if progress:
                progress.phase("bootstrap", total=3, message=f"Bootstrap {fuel}")
            print(
                f"models: Training {fuel}: Bootstrap + Fit "
                f"für {len(metas)} Stationen ...",
                flush=True,
            )
            observations, _ = load_observations(
                history_paths + gapfill_paths + live_paths, cfg, fuel, ids
            )
            if progress:
                progress.step(1, label=f"{fuel}: Beobachtungen geladen")
            # B30: Vor-Gesetz-Anteil dieses Trainingsbestands.
            if not observations.empty:
                before_law = int((observations["timestamp"] < law_floor_stamp).sum())
            else:
                before_law = 0
            law_quality["points_total"] += int(len(observations))
            law_quality["points_before_law"] += before_law
            law_quality["by_fuel"][fuel] = {
                "points": int(len(observations)),
                "points_before_law": before_law,
            }
            print(
                f"models: {fuel}: 12-Uhr-Bodenkante "
                f"{law_floor_stamp.date()}: {before_law} von "
                f"{len(observations)} Beobachtungen davor",
                flush=True,
            )
            data, policy = bootstrap(
                observations, cfg, origin, expected_poll_minutes=cadence
            )
            if progress:
                progress.step(2, label=f"{fuel}: Trainingsdaten erzeugt")
            policies.extend(policy["stations"])
            # Datenstand je Station für die Prognose: aus dem Bootstrap dieses
            # Kraftstoffs (identisches Stationslabel in einem anderen Fuel darf
            # nicht dazwischenfunken) und einmal nachgeschlagen statt je Station
            # linear gesucht.
            policy_by_identity = {
                (row["city"], row["station_id"]): row for row in policy["stations"]
            }
            path = settings.runtime / "training" / f"{fuel}.csv.gz"
            write_csv(path, data)
            # Reload preserves missing historical status; never serialize assumed open as evidence.
            normalized, _ = load_observations([path], cfg, fuel, ids)
            series = {
                (item.city, item.station_id): item
                for item in prepare_series(normalized, cfg)
            }
            if progress:
                progress.step(3, label=f"{fuel}: Zeitreihen vorbereitet")
                # Der Zähler läuft über alle Kraftstoffe hinweg. Beim erneuten
                # Eintritt übernimmt ``completed`` den erreichten Stand; so
                # bleibt auch der Prozentwert monoton (B20/6).
                progress.phase(
                    "fit",
                    total=fit_total,
                    message=f"Fit + Backtest {fuel}",
                    completed=fit_done,
                )
            # --- Fit, Horizonte und Backtest (prozessparallel, §9.4) ---
            # Je Station sind 24 h, +3 d, +7 d und der 7-Tage-Backtest
            # voneinander unabhängig; seriell bliebe ein Kern ungenutzt.
            series_map = {
                identity: series[identity] for identity in metas if identity in series
            }
            # Fehler je Station sammeln und in Stationsreihenfolge anhängen —
            # die Reihenfolge der Veröffentlichung soll stabil bleiben.
            station_failures: dict[tuple, dict] = {}
            labels = {
                identity: f"{identity[0]} – {metas[identity].get('name', identity[1])}"
                for identity in metas
            }
            for identity in metas:
                if identity in series_map:
                    continue
                fit_done += 1
                if progress:
                    progress.step(
                        fit_done, label=f"{labels[identity]}: fehlende Historie"
                    )
                print(
                    f"models: {labels[identity]} ({fuel}): FEHLER missing_history",
                    flush=True,
                )
                station_failures[identity] = {
                    "city": identity[0],
                    "station_id": identity[1],
                    "fuel": fuel,
                    "reason": "missing_history",
                }
                if progress:
                    # 0.25.1: Der Grund stand bisher nur auf Container-stdout,
                    # nicht im Job-Log — dort sucht man ihn aber zuerst.
                    progress.note(
                        f"{labels[identity]}: keine Historie — kein Fit, "
                        f"{TASKS_PER_STATION - 1} Folgetasks entfallen",
                        sticky=False,
                    )

            def note(result):
                """Fortschritt je fertiger Teilaufgabe (auch im Fehlerfall)."""
                nonlocal fit_done
                fit_done += 1
                if progress:
                    suffix = "" if result.get("ok") else " – Fehler"
                    progress.step(
                        fit_done,
                        label=f"{labels.get(result['key'], '')} · {result['kind']}"
                        f"{result.get('hours') or ''}{suffix}",
                    )

            # B2/M6: Kandidaten sind an Station, Kraftstoff, Modellkern und
            # die Verteilungsmodi (Shared-Draws, Day-Pair) gebunden. Eine
            # andere Verteilung bekommt nie still dieselbe Kurve; ein
            # Moduswechsel entwertet alte Kurven nachweisbar
            # (siehe engine.calibration).
            calibration_by_identity = {
                identity: calibration_envelope(
                    prior_calibration_candidates.get((identity[0], identity[1], fuel)),
                    enabled=bool(getattr(settings, "calibration", True)),
                    model_kind=getattr(settings, "model_kind", "profile_ar2"),
                    shared_draws=bool(getattr(settings, "shared_draws", True)),
                    day_pair=bool(getattr(settings, "day_pair", True)),
                    activation_blocked=calibration_regime_blackout(origin, cfg, fuel),
                    regime_warning=calibration_regime_warning(origin, cfg, fuel)
                    or publication_regime_warning(prior_publication),
                )
                for identity in series_map
            }

            # B19: derselbe explizite fork-Pool bleibt für Phase A und B
            # stehen; series_map wird genau einmal als schlanke Worker-Sicht
            # initialisiert. Das spart den zweiten Pool-Start je Kraftstoff.
            with ModelTaskPool(
                series_map,
                cfg,
                origin,
                workers,
                cache_dir=backtest_cache_dir,
                # A11: gemeinsame Ziehung (§4.2); TANKAPP_SHARED_DRAWS=0
                # schaltet für Gegenmessungen zurück auf unabhängig.
                shared_draws=getattr(settings, "shared_draws", True),
                # A10: Ensemble aus Haupt- und Zweitmodell (§3.2 M3);
                # TANKAPP_MODEL_KIND stellt auf ein Einzelmodell um.
                model_kind=getattr(settings, "model_kind", "profile_ar2"),
                day_pair=getattr(settings, "day_pair", True),
                regime_active=active_regime_monitor(prior_publication, origin),
            ) as task_pool:
                # Phase A: Fit + 24-h-Prognose — liefert die Modelle.
                first = task_pool.run(
                    [
                        ("fit", identity, 24, calibration_by_identity[identity])
                        for identity in series_map
                    ],
                    on_done=note,
                )
                fitted = {}
                for result in first:
                    if result.get("ok"):
                        fitted[result["key"]] = result
                        continue
                    detail = result.get("detail", "")
                    print(
                        f"models: {labels[result['key']]} ({fuel}): FEHLER "
                        f"unzureichende Trainingsdaten – {detail}",
                        flush=True,
                    )
                    station_failures[result["key"]] = {
                        **series_map[result["key"]].identity(),
                        "reason": "insufficient_or_invalid_training_data",
                        "detail": detail,
                    }
                    if progress:
                        # 0.25.1: Dieselbe Ursache ins Job-Log — ohne sie bleibt
                        # offen, ob die Station je fitbar wird oder dauerhaft tot
                        # ist (A12). Nicht klebend: sie gilt nur für diese Station.
                        progress.note(
                            f"{labels[result['key']]} · fit24 – FEHLER: "
                            f"{(detail or 'unbekannte Ursache')[:200]}",
                            sticky=False,
                        )

                # 0.25.1: Jede Station ohne Modell kostet ihre drei Folgeaufgaben
                # (+3 d, +7 d, Backtest). Die Gesamtzahl wird nachgezogen, sonst
                # endet der Lauf bei „77/80“ — das sieht aus wie verschluckte
                # Aufgaben. Noch folgende Kraftstoffe bleiben geschätzt.
                dropped = len(metas) - len(fitted)
                if dropped:
                    fit_total = (
                        fit_done
                        + (TASKS_PER_STATION - 1) * len(fitted)
                        + (len(settings.model_fuels) - fuel_index - 1)
                        * len(metas)
                        * TASKS_PER_STATION
                    )
                    if progress:
                        progress.note(
                            f"{dropped} Station"
                            f"{'en' if dropped != 1 else ''} ohne Modell — "
                            f"{dropped * (TASKS_PER_STATION - 1)} Folgetasks entfallen",
                            sticky=False,
                        )
                        progress.retotal(fit_total)

                # Phase B: erweiterte Horizonte + Backtest je Station.
                following = []
                for identity in fitted:
                    following.extend(
                        [
                            ("wide", identity, 72, calibration_by_identity[identity]),
                            ("wide", identity, 168, calibration_by_identity[identity]),
                            ("backtest", identity, BACKTEST_DAYS),
                        ]
                    )
                second = task_pool.run(
                    following,
                    on_done=note,
                )
            cached_hits = sum(
                1
                for result in second
                if result.get("kind") == "backtest" and result.get("backtest_cached")
            )
            if backtest_cache_dir is not None:
                print(
                    f"models: Backtest {fuel}: {cached_hits} aus Tages-Cache, "
                    f"{len(fitted) - cached_hits} neu gerechnet",
                    flush=True,
                )
                if progress:
                    progress.note(
                        f"Backtest: {cached_hits} aus Tages-Cache, "
                        f"{len(fitted) - cached_hits} neu gerechnet"
                    )
            horizons_by_station: dict[tuple, dict[int, list]] = {}
            draws_by_station: dict[tuple, dict[int, dict]] = {}
            backtests: dict[tuple, dict] = {}
            broken = set()
            for result in second:
                identity = result["key"]
                if not result.get("ok"):
                    broken.add(identity)
                    station_failures[identity] = {
                        **series_map[identity].identity(),
                        "reason": "horizon_or_backtest_failed",
                        "detail": result.get("detail", ""),
                    }
                    if progress:
                        # 0.25.1: Ursache auch hier ins Job-Log (bisher nur
                        # im Artefakt unter ``failures``).
                        progress.note(
                            f"{labels[identity]} · {result['kind']}"
                            f"{result.get('hours') or ''} – FEHLER: "
                            f"{(result.get('detail') or 'unbekannte Ursache')[:200]}",
                            sticky=False,
                        )
                    continue
                if result["kind"] == "wide":
                    # B20/4: Der Worker schickt bereits ausschließlich die
                    # veröffentlichten Quantile + Zeitstempel zurück.
                    horizons_by_station.setdefault(identity, {})[result["hours"]] = (
                        result["points"]
                    )
                    draws_by_station.setdefault(identity, {})[result["hours"]] = (
                        result.get("draws") or {}
                    )
                else:
                    backtests[identity] = result

            for position, identity in enumerate(metas, start=1):
                if identity not in fitted or identity in broken:
                    continue
                item = series_map[identity]
                model = fitted[identity]["model"]
                report = backtests.get(identity) or {}
                models.append(model)
                last = model.get("last_observation")
                age = (
                    (origin - pd.Timestamp(last)).total_seconds() / 60 if last else None
                )
                wide = horizons_by_station.get(identity, {})
                draws_wide = draws_by_station.get(identity, {})
                # Einmal lesen: Die Parameterfelder tragen auch den wirksamen
                # Bootstrap-Modus (Regime-Verkürzung, A21-B5.1).
                parameter_fields = model_parameter_fields(model)
                row = {
                    **item.identity(),
                    "origin": origin.isoformat(),
                    "last_observation": last,
                    "data_age_minutes_at_origin": age,
                    "stale_data_at_origin": age is None or age > cfg.ffill_minutes,
                    "points": fitted[identity]["points"],
                    "points_3d": wide.get(72, []),
                    "points_7d": wide.get(168, []),
                    # P-Seite (Konzept §4.1–4.3): Fenster-Minima + Nowcast-Draws
                    # je Horizont; daraus rechnet der Decision Layer
                    # P_besser/P_lohnt/F3-Fenster-P (app/pside.py).
                    "draws_24h": fitted[identity].get("draws") or {},
                    "draws_7d": draws_wide.get(168) or {},
                    "metrics": report.get("metrics"),
                    # H5: DST-Tage des Prüfzeitraums (ausgewiesen, nicht
                    # ausgeschlossen) — die Werkstatt nennt sie.
                    "dst": report.get("dst"),
                    "backtest_days": BACKTEST_DAYS,
                    # B17: Herkunft und Alter des Backtests ehrlich
                    # ausweisen — der Bericht gilt für den lokalen
                    # Endtag, nicht für den Zeitpunkt dieses Laufs.
                    "backtest_cached": bool(report.get("backtest_cached", False)),
                    "backtest_computed_at": report.get("backtest_computed_at"),
                    "train_days": cfg.train_days,
                    # C11: Datenreichweite des Fits — worauf diese
                    # Prognose beruht. Der Fit kennt die Werte längst
                    # (engine/models.py), sie standen bisher nur im
                    # Modell-Artefakt, nicht in der Publikation; ohne sie
                    # kann die GUI nicht sagen, wie breit die Grundlage ist.
                    "range_from": model.get("training_start"),
                    "range_to": model.get("last_observation"),
                    "n_points": model.get("training_points"),
                    "n_days": model.get("training_days"),
                    # Rolling-PICP 7 d je Station (Konzept §3.3.3):
                    # Konfidenz-Badge + letzte 7 Testtage; „current“ ist
                    # die Zahl fürs Güte-Gate (§4.4) in /v1/decide.
                    # Befund N1 (23.09.2026, Runde 2): Beta-Vektor,
                    # AR(2)-Koeffizienten, Feiertags- und Rechtslage-
                    # Felder kommen über ``model_parameter_fields`` in
                    # die Veröffentlichung — die Labor-Karten lesen sie
                    # aus dem Payload, nicht aus dem Modell-Artefakt.
                    **parameter_fields,
                    "model_kind": getattr(settings, "model_kind", "profile_ar2"),
                    "day_pair": bool(getattr(settings, "day_pair", True)),
                    "shared_draws": bool(getattr(settings, "shared_draws", True)),
                    # A21-B5.1: Der wirksame Bootstrap-Modus kommt aus dem
                    # Fit (``model_parameter_fields`` → Config nach einer
                    # Regime-Verkürzung), nicht aus der Settings-Datei —
                    # sonst behauptete die Zeile den Standardlauf, während
                    # die Pfade mit sieben Tagen gezogen wurden.
                    "bootstrap_mode": parameter_fields.get("bootstrap_mode", "default"),
                    # B2: angewandte Kurve (falls eine frühere Abnahme
                    # sie freigegeben hat) und der neue Kandidat für den
                    # nächsten Lauf bleiben getrennt sichtbar.
                    "calibration": model.get("calibration"),
                    "calibrated": bool(model.get("calibrated", False)),
                    "calibration_candidate": report.get("calibration_candidate"),
                    # M2: versionierte Kurve — welche Prognose zu welchem
                    # Zeitpunkt sichtbar und entscheidungsrelevant war.
                    "forecast_version": FORECAST_VERSION,
                    "calibration_status": (model.get("calibration") or {}).get("status")
                    if isinstance(model.get("calibration"), dict)
                    else None,
                    "calibration_fingerprint": calibration_fingerprint(
                        model.get("calibration")
                    ),
                    "input_fingerprint": input_fingerprint(
                        {
                            "station_id": item.identity().get("station_id"),
                            "city": item.identity().get("city"),
                            "fuel": fuel,
                            "origin": origin.isoformat(),
                            "train_days": cfg.train_days,
                            "model_kind": getattr(
                                settings, "model_kind", "profile_ar2"
                            ),
                            "day_pair": bool(getattr(settings, "day_pair", True)),
                            "shared_draws": bool(
                                getattr(settings, "shared_draws", True)
                            ),
                            "last_observation": last,
                            "range_from": model.get("training_start"),
                            "range_to": model.get("last_observation"),
                        }
                    ),
                    # B0 (Messgrundlagen): Zähler aus Fit und Backtest —
                    # PAVA-Pools der 24-h-Prognose, PIT-Histogramme,
                    # Regime-Kanten im Prüffenster und das Punktmodell,
                    # das der Backtest tatsächlich gemessen hat. Der
                    # produktive Vertrag ist profile_ar2 (paritätisch);
                    # ensemble ist deaktiviert (M1, app/model_contracts.py).
                    # Die Fit-Zähler (ar_shrink_events/ar_state_reset/
                    # ar_detail) liegen in ``model_parameter_fields`` oben.
                    "pava_pool_stats": fitted[identity].get("pava_pool_stats"),
                    "pit": report.get("pit"),
                    "regime_breaks_in_window": report.get("regime_breaks_in_window"),
                    "ar_shrink": report.get("ar_shrink"),
                    "backtest_model_kind": report.get("model_kind"),
                    "backtest_shared_draws": report.get("shared_draws"),
                    "backtest_day_pair": report.get("day_pair"),
                    "rolling_picp_7d": report.get("rolling_picp_7d"),
                    # Mehrtage-Horizonte +3 d/+7 d (Konzept §3.4):
                    # MASE/PICP der Fan-Chart-Horizonte, ehrlich
                    # ausgewiesen (kein M3-Kriterium).
                    "horizons": report.get("horizons") or {},
                    "decision_rows": [
                        row
                        for row in report.get("decision_rows", [])
                        if (row.get("city"), row.get("station_id")) == identity
                    ],
                    "decision_hour": report.get("decision_hour", 12),
                    "operational_replay": False,
                    "data_policy": policy_by_identity.get(identity),
                    # M7 bleibt unabhängig von der technischen
                    # Verteilungs-Rekalibrierung die Produktfreigabe.
                    "decision_ready": False,
                    "retained_previous": False,
                }
                # 0.95.0 Entkopplung: Modus, Entscheidungspfad-Artefakt und
                # Platt-Kalibrierung je Stations-Zeile — erst **nach** dem
                # Aufbau der Vertragsfelder, denn die Kohorten-Identität des
                # Artefakts liest genau diese Zeile (Basis-Modellvertrag,
                # PIT-Modus, Entscheidungsvertrag, Regime).
                row.update(
                    decision_probability_fields(
                        row,
                        fuel=fuel,
                        cfg=cfg,
                        origin=origin,
                        settings=settings,
                        decision_draws=fitted[identity].get("decision_draws"),
                        decision_detail=fitted[identity].get("decision_detail"),
                    )
                )
                forecasts.append(row)
                print(
                    f"models: [{position}/{len(metas)}] {labels[identity]} "
                    f"({fuel}): ok",
                    flush=True,
                )
            failures.extend(
                station_failures[identity]
                for identity in metas
                if identity in station_failures
            )

            # --- Selektion (δ̂, KI, AV, billigste Stunde) je Kraftstoff ---
            try:
                if progress:
                    if fuel_index == len(settings.model_fuels) - 1:
                        progress.phase("selection", message=f"δ̂-Ranking {fuel}")
                    else:
                        # Selektion ist je Kraftstoff nötig, darf aber vor dem
                        # nächsten Kraftstoff nicht vorzeitig auf 95 % springen.
                        progress.note(f"δ̂-Ranking {fuel}", sticky=False)
                # metas gruppiert nach Stadt für die Selektion
                metas_by_city: dict[str, dict[str, dict]] = {}
                for (city, uid), meta in metas.items():
                    metas_by_city.setdefault(city, {})[uid] = meta
                # O36: Die gemeinsamen Knöpfe (Ziehungen, Raster,
                # Lückenfüllung, Polling-Fenster, Zeitzone) kommen aus der
                # Engine-Konfiguration — kein zweites Literal. B21: Das
                # Coverage-Gate misst damit im selben Fenster wie der Rest des
                # Laufs, sonst zählt die Selektion Nachtzellen als fehlende
                # Daten. A12: dead_after_days bleibt eine App-Einstellung.
                sel_cfg = SelectionConfig.from_engine_config(
                    cfg,
                    fuel=fuel.upper(),
                    dead_after_days=getattr(settings, "dead_after_days", 7),
                )
                note = bootstrap_floor_note(cfg.bootstrap_samples, sel_cfg.n_boot)
                if note:
                    print(f"models: {note}", flush=True)
                sel_result = compute_selection(normalized, sel_cfg, metas_by_city)
                selections[fuel] = sel_result
                # B21: „0 Stationen“ ohne Grund ist nicht debuggbar — Diagnose loggen
                top_n = len(sel_result.get("top_global", []))
                city_n = len(sel_result.get("cities", []))
                diag = sel_result.get("diagnostics", [])
                if top_n == 0 and diag:
                    reasons = "; ".join(d.get("reason", "") for d in diag[:3])
                    print(
                        f"models: Selektion {fuel}: 0 Stationen — Diagnose: {reasons} — "
                        f"{city_n} Städte (alle ohne Ranking)",
                        flush=True,
                    )
                else:
                    print(
                        f"models: Selektion {fuel}: {top_n} Top-Stationen, {city_n} Städte",
                        flush=True,
                    )
            except JobAborted:
                # S4: Abbruch läuft durch — „übersprungen“ wäre
                # Weiterlaufen nach SIGTERM.
                raise
            except Exception as exc:
                print(
                    f"models: Selektion {fuel} übersprungen ({type(exc).__name__}: {exc})",
                    flush=True,
                )
        print(
            f"models: {len(forecasts)} Prognosen, {len(failures)} Fehler",
            flush=True,
        )
        # I4: Die Erfolgsmeldung „Lücken geschlossen“ hängt an der echten
        # Nutzung — nur der Bootstrap weiß, welche Füll-Ereignisse im Training
        # landeten (Live-Vorrang je Verfügbarkeits-Bucket). Geschriebene, aber
        # ungenutzte Ereignisse werden ehrlich benannt, nicht als Erfolg.
        gapfill_used = sum(
            int(row.get("gapfill_rows_used", 0) or 0) for row in policies
        )
        gapfill_dropped = sum(
            int(row.get("gapfill_rows_excluded", 0) or 0) for row in policies
        )
        if gapfill_quality and not gapfill_quality.get("skipped"):
            gapfill_quality["rows_used_in_training"] = gapfill_used
            gapfill_quality["rows_dropped_live_priority"] = gapfill_dropped
            if gapfill_used:
                gapfill_note = (
                    f"Lücken geschlossen: {gapfill_used} Archiv-Ereignisse "
                    f"im Training genutzt"
                )
            elif gapfill_quality.get("gap_events"):
                gapfill_note = (
                    "Lückenfüllung: Ereignisse geschrieben, aber ungenutzt — "
                    "Live-Polls decken alle Buckets"
                )
            else:
                gapfill_note = ""
            if gapfill_note:
                print(f"models: {gapfill_note}", flush=True)
                if progress:
                    progress.note(gapfill_note)
        if not forecasts:
            print(
                "models: keine Station fittbar; Details in engine/last-attempt.json",
                flush=True,
            )
            write_json(
                output / "last-attempt.json",
                {
                    "at": origin.isoformat(),
                    "failures": failures,
                    "archive_quality": archive_quality,
                    "gapfill_quality": gapfill_quality,
                    "law_quality": law_quality,
                },
            )
            if progress:
                progress.finish(
                    "waiting", "keine Station fittbar (insufficient_history)"
                )
            return {"state": "waiting", "error_code": "insufficient_history"}
        # A new station must not block updates for mature stations. Keep old successful
        # forecasts only for still-selected identities, with original origin + explicit flag.
        fresh_keys = {
            (row["city"], row["station_id"], row["fuel"].lower()) for row in forecasts
        }
        for prior in publication(settings).get("forecasts", []):
            key = (
                prior.get("city"),
                prior.get("station_id"),
                prior.get("fuel", "").lower(),
            )
            if (
                key[:2] in metas
                and key[2] in settings.model_fuels
                and key not in fresh_keys
            ):
                # O22(d): Der Lese-Pfad bringt je Zeile den Dateizeiger der
                # aufgeteilten Veröffentlichung mit — er gehört nicht in die
                # neu geschriebene Stations-Datei. A1: Auch der ``sha256``-Wert
                # gilt nur der alten Datei; die neue Generation bekommt ihren
                # eigenen Hash. Modell-Origin und Veröffentlichungs-Generation
                # sind nicht dasselbe — ``retained_previous`` trägt das.
                retained = {
                    k: v for k, v in prior.items() if k not in ("file", "sha256")
                }
                forecasts.append({**retained, "retained_previous": True})
        if progress:
            progress.phase(
                "publish",
                message=f"{len(forecasts)} Prognosen, {len(failures)} Fehler",
            )
        print("models: publiziere ...", flush=True)
        model_name = "models-" + uuid.uuid4().hex + ".json"
        # Das Bundle-Schema muss der von ``engine forecast`` geprüften
        # Modellversion entsprechen.  Nach dem Schema-2-Sprung darf hier kein
        # historisch fest verdrahtetes ``1`` stehen, sonst ist das soeben vom
        # NAS erzeugte Artefakt für die CLI sofort ungültig.
        write_json(
            output / model_name,
            {"schema_version": SCHEMA_VERSION, "models": models},
        )
        # This is the sole publication point. Partial files or failed fits never replace it.
        # O22: kompakt (eine Zeile, enge Separatoren) statt ``indent=2``. Die
        # Veröffentlichung ist ein Maschinen-Artefakt. Mit Einrückung lag sie bei
        # elf Stationen gemessen über dem Leselimit von ``app.data.read_json``,
        # und die App fiel lautlos in den „keine Prognose“-Zustand, während
        # dieser Job Erfolg meldete.
        #
        # O22 Maßnahme (d): **Aufgeteilte Veröffentlichung.** Mit 20 Stationen
        # wuchs selbst die kompakte, gerundete Monolith-Datei auf 13,5 MB und
        # damit über das 10-MB-Leselimit (17.09.2026) — die App zeigte überall
        # „keine Prognose“, während dieser Job Erfolg meldete. Die Klippe ist
        # eine Eigenschaft der *einzelnen* Datei; deshalb liegt jetzt jede
        # Stations-Prognose in einer eigenen Datei unter ``forecasts/``, und
        # ``current.json`` ist ein kleiner Index mit Zeigern. ``publication()``
        # (app/data.py) fügt Index + Stations-Dateien zur gewohnten Bundle-Form
        # zusammen, sodass die Leser (``/forecast``, ``/decide``,
        # ``/stats/summary``, ``/last_forecasts`` → RP2-Cache) unverändert
        # bleiben. Reihenfolge: erst die Stations-Dateien, dann der Index —
        # der Index ist der Commit-Zeiger; schlägt sein Schreiben fehl, bleibt
        # der vorige Stand gültig (``test_failed_publication_write_...``).
        # Das Index-Feld ist nur dann wahr, wenn jede veröffentlichte Station
        # eine aktive 24-h-Kurve trägt. Eine einzelne alte/retained Zeile darf
        # den Gesamtzustand nicht schöner machen als er ist.
        publication_calibrated = bool(forecasts) and all(
            bool(row.get("calibrated", False)) for row in forecasts
        )
        sizes = write_split_publication(
            output,
            origin.isoformat(),
            forecasts,
            index_extra={
                "failures": failures,
                "policies": policies,
                "archive_quality": archive_quality,
                "gapfill_quality": gapfill_quality,
                "law_quality": law_quality,
                "model_file": model_name,
                "calibrated": publication_calibrated,
                "decision_ready": False,
                # M2: Kurvenversion des Laufs (je Station in der Zeile).
                "forecast_version": FORECAST_VERSION,
            },
        )
        # A4: Modell-Historie nach dem Publikations-Commit anhängen, vor dem
        # Pruning der Modell-Dateien. Die Veröffentlichung (current.json) ist
        # bereits committet — ein History-Fehler darf den Job nicht rot
        # machen und keine Datei zurückrollen: Die Historie ist Beobachtung,
        # keine Publikationsbedingung.
        try:
            from .model_history import record_publication
            from .version import VERSION as APP_VERSION

            record_publication(
                settings,
                generation=sizes["generation"],
                published_at=origin.isoformat(),
                origin=origin.isoformat(),
                forecasts=forecasts,
                models=models,
                model_file=model_name,
                app_version=APP_VERSION,
            )
            _write_history_state(settings, ok=True, generation=sizes["generation"])
        except Exception as exc:  # History ist Beobachtung, nicht Publikationsbedingung
            try:
                _write_history_state(
                    settings,
                    ok=False,
                    generation=sizes.get("generation"),
                    error_code=type(exc).__name__,
                )
            except Exception:
                pass  # Zustandsdatei ist selbst nur Beobachtung.
            print(
                f"models: Modell-Historie nicht geschrieben: {type(exc).__name__}",
                flush=True,
            )
        _report_publication_size(
            sizes["total_bytes"],
            progress,
            largest_file_bytes=sizes["largest_file_bytes"],
            file_count=sizes["file_count"],
        )
        # Bounded model diagnostics; raw archive and current publication are not pruned.
        for old in sorted(
            output.glob("models-*.json"), key=lambda p: p.stat().st_mtime, reverse=True
        )[3:]:
            if old.name != model_name:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass  # Publication succeeded; cleanup must not turn it into a failed update.

        # --- Selektions-Artefakte publizieren (für „Meine Stationen“) ---
        try:
            # O41: eine Form für beide Schreiber — der eigenständige
            # selection-Job (app/worker.py) veröffentlicht über dieselbe
            # Funktion, keine zweite Wahrheit über das Artefakt.
            publish_selection(settings, origin.isoformat(), selections)
            print(
                f"models: Selektion publiziert nach "
                f"{settings.runtime / 'selection'}/current.json",
                flush=True,
            )
        except JobAborted:
            # S4: Abbruch läuft durch — kein Publish, kein „success“ nach
            # SIGTERM.
            raise
        except Exception as exc:
            print(
                f"models: Selektion-Publish übersprungen ({type(exc).__name__})",
                flush=True,
            )

        return {
            "state": "partial" if failures else "success",
            "error_code": "some_models_unavailable" if failures else None,
        }
