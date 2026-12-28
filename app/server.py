"""Single-origin read-only API + compiled GUI. No credentials or raw files served."""

import datetime as dt
import functools
import gzip
import hashlib
import hmac
import json
import math
import os
import secrets
import signal
import subprocess
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from polling_plan import collector_lock
from . import metrics
from .config import ROOT
from .data import LiveData, read_json
from .worker import INTERVALS, is_transient_error

# Konzept §11.3 / M5: Alte Alltags-Routen werden markiert, sobald
# /api/v1/decide alle Alltags-Fälle abdeckt (Ampel + Alternativen + Fenster).
# Werkstatt-Routen (series, forecast, heatmap, selection, collector/status,
# health) bleiben bewusst unmarkiert — sie sind Analyse, nicht Alltag.
# Einschränkung: Die eigene GUI liest die Stationsliste weiter über
# /api/v1/stations (kein StationsResponse-Nachfolger in /decide); der Sunset
# ist damit an die GUI-Migration gebunden (TODO D2, API.md §Deprecation).
DEPRECATED_ROUTES = {
    "/api/v1/stations": "/api/v1/decide",
    "/api/v1/day": "/api/v1/decide",
    "/api/v1/route/evaluate": "/api/v1/decide",
}
SUNSET_DATE = "Wed, 01 Sep 2027 00:00:00 GMT"

# O39: Lesbare persönliche Daten. Der Server bindet 0.0.0.0 — jeder Rechner im
# LAN konnte bisher die eigenen Tankvorgänge (Zeit, Ort, Preis, Menge), die
# Monatsbilanz, das Prognose-Tagebuch und die Profile lesen. Das bleibt die
# documented decision „LAN ohne Login“, ist aber seit 0.50.0 eine Entscheidung
# (docs/betrieb/BETRIEB.md) und nicht mehr eine Nebenwirkung der Bind-Zeile: Mit
# ``TANKAPP_READ_TOKEN`` antworten genau diese Routen nur noch mit
# ``Authorization: Bearer <Secret>``. Markt- und Modelldaten (health,
# stations, forecast, heatmap, selection) bleiben offen. Aggregierte Antworten
# sind nicht automatisch unpersönlich: /decide kann personal_stats und
# /stats/summary kann Wallet/live_advice enthalten.
PERSONAL_READ_ROUTES = (
    "/api/v1/fills",
    "/api/v1/fills.csv",
    "/api/v1/fills/summary",
    "/api/v1/advice/diary",
    "/api/v1/profiles",
    "/api/v1/episodes",
    # /overview bündelt Belege und Episoden — ohne es wäre der Schutz umgehbar.
    "/api/v1/overview",
    "/api/v1/stats/summary",
    "/api/v1/decide",
    # Read-only cohort report aggregates the personal advice ledger.
    "/api/lab/diagnose/cohort",
    "/api/v1/lab/diagnose/cohort",
    # In-memory, read-only component-ablation result for the same ledger.
    "/api/lab/diagnose/causes",
    "/api/v1/lab/diagnose/causes",
    # Worker-Flotte (Hostnamen/Job-IDs) und die Ticket-/Rotate-Endpunkte:
    # Mit gesetztem Read-Token gehören sie zum geschützten Bestand — die
    # GUI hängt das Bearer ohnehin an jede API-Anfrage.
    "/api/lab/workers",
    "/api/v1/lab/workers",
    "/api/lab/worker/download-ticket",
    "/api/v1/lab/worker/download-ticket",
    "/api/lab/worker/rotate-token",
    "/api/v1/lab/worker/rotate-token",
)

# A21-B1.3: Pfadmuster mit variabler ID — die zentrale Stelle für alle
# Beleg-Aliasse. Regeln, damit kein Alias den Read-Guard umgeht:
# * Jeder Pfad, der einen **Beleg** zurückgibt, steht hier — unabhängig vom
#   HTTP-Verb. POST/DELETE antworten mit dem Vollbeleg (Idempotenz-Rückgabe
#   von ``record_fill``, idempotente Storno-Rückgabe von ``void_fill``) und
#   sind damit dieselbe Lese-Fläche wie GET.
# * Neue Aliasse MÜSSEN hier ergänzt werden, nicht in einzelnen Handlern —
#   ``_gate_read`` hängt für GET, POST und DELETE an ``_is_personal_read``.
PERSONAL_READ_PREFIXES = (
    "/api/v1/profiles/",  # Profil-Detail (dieselben Daten wie die Liste)
    "/api/v1/fills/",  # Beleg-Detail UND Storno (void_fill liefert den Beleg)
)
PERSONAL_READ_ALIAS_MARKERS = (
    # B4-Alias von POST /api/v1/fills: POST .../recommendations/<id>/outcome
    # ruft record_fill() auf und antwortet im Idempotenzfall mit dem Vollbeleg
    # (A21-B1.3: war ohne Guard die offene Hintertür zum Ledger).
    ("/api/v1/recommendations/", "/outcome"),
)


def _is_personal_read(norm_path: str) -> bool:
    """Gehört die Route zum persönlichen Datenbestand (O39)?"""
    if norm_path in PERSONAL_READ_ROUTES:
        return True
    if norm_path.startswith(PERSONAL_READ_PREFIXES):
        return True
    return any(
        norm_path.startswith(prefix) and norm_path.endswith(suffix)
        for prefix, suffix in PERSONAL_READ_ALIAS_MARKERS
    )


# B7-Revalidierung: /overview antwortet mit 304 Not Modified, wenn der
# Datenstand (ETag = Datenversion + Parameter) unverändert ist — kein Body,
# keine Neuberechnung. Ein manueller Refresh kostet damit Millisekunden
# statt 5–10 s, solange sich die zugrunde liegenden Daten nicht geändert
# haben (höchstens alle 300 s möglich, Token-Bucket).
_ALREADY_ANSWERED = object()

# O25: Dieselbe Revalidierung für die übrigen read-only-Endpunkte, deren
# Inhalt an demselben Datenstempel hängt (`data_version`: Collector-
# Heartbeat, Engine-/Selektions-Artefakt, Feedback-Store, Polling-Set plus
# ein 60-s-Uhrzeitfenster). Vorher kannte nur /overview ein ETag — /decide,
# /stations, /heatmap, /stats/summary und /selection luden bei jedem Poll
# komplett, obwohl sich ihr Datenstand über denselben Mechanismus
# ausdrücken lässt. Die GUI revalidiert selbst (``web/src/data.ts``
# ``useResource``: If-None-Match aus der letzten Antwort), deshalb wirkt das
# unabhängig vom Browser-Cache; ``Cache-Control: no-store`` bleibt bewusst
# stehen (persönliche Zahlen gehören nicht in einen Festplatten-Cache).
#
# Bewusst **nicht** dabei: Endpunkte mit persönlichen Daten, die je Request
# neu gelten müssen (/fills, /profiles, /episodes, /advice/diary), und die
# Influx-Pfade mit frei wählbarem Fenster (/series, /forecast, /day) — dort
# wäre ein 304 eine Behauptung über Daten, die der Stempel nicht abdeckt.
REVALIDATED_ROUTES = frozenset(
    (
        "/api/v1/decide",
        "/api/v1/heatmap",
        "/api/v1/last_forecasts",
        "/api/v1/selection",
        "/api/v1/stations",
        "/api/v1/stations/selection",
        "/api/v1/stats/summary",
    )
)


def _sanitize_for_json(payload):
    """Nicht-endliche Floats (NaN/±inf) zu ``None`` — zentral vor der Serialisierung.

    Die Engine publiziert Quantil-Punkte bewusst mit NaN („Punkt nicht
    gestützt“, ``engine/models.py``). JSON kennt NaN nicht und
    ``allow_nan=False`` brach die ganze Antwort mit 400, sobald eine Station
    einen ungestützten Punkt hatte — ``last_forecasts`` (RP2-Cache),
    ``forecast`` (Labor) und ``day`` (Tageskurve) waren dann tot. ``null`` ist
    die ehrliche Darstellung von „kein Wert“; die Konsumenten können ``None``
    bereits (Fallback ``point_stats`` springt über NaN/None, die GUI-
    Sparklines filtern ``Number.isFinite``).
    """
    if isinstance(payload, float):
        return payload if math.isfinite(payload) else None
    if isinstance(payload, dict):
        return {key: _sanitize_for_json(value) for key, value in payload.items()}
    if isinstance(payload, (list, tuple)):
        return [_sanitize_for_json(value) for value in payload]
    return payload


def _etag_matches(if_none_match: str, etag: str) -> bool:
    """If-None-Match darf mehrere ETags tragen, mit optionalen Anführungszeichen/W-."""
    if if_none_match.strip() == "*":
        return True
    candidates = [
        token.strip().lstrip("W/").strip().strip('"')
        for token in if_none_match.split(",")
    ]
    return etag in candidates


# Issue 50: Der Uploader-Webhook darf ausschließlich diese Inferenz-Jobs
# anstoßen. Separation of Concerns: Der Webhook meldet nur „neue Daten liegen
# sicher in der InfluxDB“, ob/wann der Job läuft, entscheidet allein der
# Scheduler; ohne Webhook bleibt alles beim intervallo-basierten Betrieb.
TRIGGERABLE_JOBS = ("models", "selection")
# Debounce: Mindestabstand zwischen zwei webhook-ausgelösten Läufen.
TRIGGER_MIN_GAP_S = {"models": 900.0, "selection": 3600.0}
DEFAULT_TRIGGER_GAP_S = 600.0
# Mindestabstand zwischen zwei Starts per Knopf („Jetzt starten“). Deutlich
# kürzer als das Webhook-Debounce: Der Knopf soll nach einer Korrektur
# sofort wirken, aber Dauergeklicke keine Läufe stapeln.
MANUAL_MIN_GAP_S = 60.0


def merge_watermark(current, incoming):
    """Keep the highest pending watermark. ``None`` never overwrites a number."""
    if incoming is None:
        return current
    if current is None:
        return incoming
    try:
        return incoming if int(incoming) > int(current) else current
    except (TypeError, ValueError):
        return incoming


def watermark_ahead(left, right) -> bool:
    """True if ``left`` is a strictly newer watermark than ``right``."""
    if left is None:
        return False
    if right is None:
        return True
    try:
        return int(left) > int(right)
    except (TypeError, ValueError):
        return str(left) != str(right)


# Validierungs-/Fachfehler der Fill-Endpunkte → echter HTTP-Status statt
# 200 {"error_code": …} (Prüfstand §3.1). Alles Unbekannte ist ein
# Serverfehler (503), nie ein stiller Erfolg.
_FILL_STATUS = {
    "invalid_liters": 400,
    "invalid_price": 400,
    "invalid_fuel": 400,
    "invalid_tanked_at": 400,
    # O17: Preis-Herkunft ungültig bzw. Ein-Tipp-Beleg ohne Live-Preis.
    "invalid_price_source": 400,
    "prompt_price_not_live": 400,
    "price_not_available": 400,
    "unknown_station": 404,
    "store_too_large": 503,
    # B11: Belegter Feedback-Store — der Server kann gerade nicht schreiben,
    # der Request war aber korrekt. 503 (wiederholbar), nicht 400.
    "store_locked": 503,
    # S3: Defekter Feedback-Store — das Schreiben ist gesperrt, bis der
    # Bestand wiederhergestellt ist. 5xx statt 400: der Request war korrekt.
    "store_corrupted": 503,
    # A21-B3.1: Defektes Archiv — die Retention kann nicht auslagern; der
    # Schreibversuch kehrt wiederholbar zurück, bis wiederhergestellt ist.
    "archive_corrupted": 503,
}

# A1: Statuscodes der Profil-Endpunkte — Fach-Codes 4xx, Rest 503
# („Server kann gerade nicht schreiben“ statt stiller Erfolg).
_PROFILE_STATUS = {
    "invalid_query": 400,
    "invalid_profile_name": 400,
    "invalid_fuel": 400,
    "invalid_liters": 400,
    "invalid_consumption": 400,
    "invalid_time_value_eur_h": 400,
    "invalid_speed_kmh": 400,
    "invalid_tank_capacity_l": 400,
    "invalid_mode": 400,
    "profile_limit": 409,
    "profile_not_found": 404,
    "profiles_read_failed": 503,
    "profile_write_failed": 503,
    "store_too_large": 503,
    # S3: Defekter Profil-Store — Schreiben gesperrt, bis wiederhergestellt.
    "profiles_corrupted": 503,
}


def _profile_status(res) -> int:
    code = res.get("error_code") if isinstance(res, dict) else None
    if not code:
        return 200
    return _PROFILE_STATUS.get(code, 503)


# B5: Kleines Schreib-Budget — ausschließlich für die Ledger-Endpunkte
# (POST fills/intent/outcome, DELETE fills/{id}). Bewusst KEIN GET-Limit
# mehr (0.12.0): Das GUI-Polling mehrerer Geräte war zu Recht uneingeschränkt.
# Aber ein defekter Client, der Belege in Dauerschleife bucht, kann Wallet
# und Ledger sonst allein durch Volumen kippen. 20 Buchungen pro Minute sind
# für Menschen großzügig, für eine Flut ist es eine Grenze. Job-Knopf (hat
# eigenen Debounce), Heartbeat (Maschine) und Webhook (HMAC) bleiben außen
# vor — das Budget schützt Fehlbedienung ab, nicht Angreifer (LAN-only).
WRITE_BUDGET_PER_MINUTE = 20
_WRITE_RETRY_AFTER = 60
_WRITE_LOCK = threading.Lock()
_WRITE_HITS: dict[str, list[float]] = {}


def _write_budget_left(client: str) -> bool:
    """Rollendes 60-s-Fenster je Client; True = Schreiben erlaubt."""
    now = time.monotonic()
    with _WRITE_LOCK:
        window = [t for t in _WRITE_HITS.get(client, ()) if now - t < 60.0]
        allowed = len(window) < WRITE_BUDGET_PER_MINUTE
        if allowed:
            window.append(now)
        # Fenster weiterführen, damit Zähler und Retry-After stabil bleiben.
        _WRITE_HITS[client] = window
        return allowed


# B7: JSON-Antworten komprimieren, wenn der Client es versteht. Unterhalb
# des Schwellwerts schrumpft gzip kaum — Overhead lohnt nicht.
GZIP_MIN_BYTES = 512
# O25: Kompressionsstufe für API-Antworten. Gemessen im Sandkasten an einer
# Antwort in Veröffentlichungsgröße (2,08 MB JSON): Stufe 1 → 11,3 ms und
# 18,1 % der Rohgröße, Stufe 6 → 46,2 ms und 13,9 %. Faktor ~4 bei ~4
# Prozentpunkten Größe — und die CPU-Zeit fällt auf dem NAS an, bei jedem
# Poll, für jede große Antwort, während die zusätzliche Größe im LAN keine
# Rolle spielt. Stufe 6/9 bleibt bewusst ungenutzt: Statische Assets
# komprimiert dieser Server gar nicht (Vite liefert sie content-hashierte
# und ``immutable`` gecacht, einmal je Build), also gibt es hier keinen Pfad,
# für den sich die teurere Stufe lohnte.
GZIP_LEVEL_API = 1


def _gzip_if_accepted(
    accept_encoding: str | None, content: bytes, level: int = GZIP_LEVEL_API
) -> bytes:
    """Liefert gzip-gepackte Bytes — oder das Original, wenn nicht lohnend."""
    if not accept_encoding or "gzip" not in accept_encoding.lower():
        return content
    if len(content) < GZIP_MIN_BYTES:
        return content
    return gzip.compress(content, compresslevel=level)


def _fill_status(res) -> int:
    code = res.get("error_code") if isinstance(res, dict) else None
    if not code:
        return 200
    return _FILL_STATUS.get(code, 503)


class Scheduler:
    def __init__(self, settings):
        self.settings = settings
        self.stop_event = threading.Event()
        self.processes = {}
        self.lock = threading.Lock()
        self.threads = []
        self.errors = {}
        # Issue 50: pro Job ein Wake-Event + vorgemerkte Daten-Watermark.
        self.wake = {name: threading.Event() for name in INTERVALS}
        self.pending = {}
        self.trigger_counts = {name: 0 for name in INTERVALS}
        self.trigger_skips = {}
        self.last_start = {}
        # B6: Startwunsch aus dem GUI (POST /api/v1/jobs/{job}/run).
        self.manual_flags: set[str] = set()

    def _since_start(self, name: str) -> float | None:
        """Sekunden seit dem letzten Start — ``None``, wenn es keinen gab.

        ``time.monotonic()`` zählt ab Systemstart (Linux: Bootzeit), nicht ab
        Prozessstart. Ein Sentinel ``0.0`` für „nie gestartet“ machte damit
        jeden noch nie gelaufenen Job auf einem frisch gebooteten Rechner zu
        einem „gerade eben gelaufen“: Auf einem CI-Runner mit < 60 s Uptime
        fiel der manuelle Start still in den Debounce (Befund 28.11.2026 —
        der Push-Lauf von 0.78.0 scheiterte genau daran, während derselbe
        Commit Minuten später grün war).
        """
        started = self.last_start.get(name)
        return None if started is None else time.monotonic() - started

    @staticmethod
    def _due_in(waited: float | None, gap: float) -> float:
        """Restzeit bis zum nächsten erlaubten Start (0.0 = sofort)."""
        return 0.0 if waited is None else max(0.0, gap - waited)

    def start(self):
        for name in INTERVALS:
            thread = threading.Thread(target=self.loop, args=(name,), daemon=True)
            thread.start()
            self.threads.append(thread)
        # Remote-Watchdog: hängende Worker-Läufe werden auch ohne GUI-Leser
        # als ``interrupted`` geschlossen, und eine nach dem Import
        # liegengebliebene Kalibrierung wird nachgeholt (Review B7/B12).
        watchdog = threading.Thread(
            target=self._remote_watchdog, name="tankapp-remote-watchdog", daemon=True
        )
        watchdog.start()
        self.threads.append(watchdog)

    def _remote_watchdog(self):
        while not self.stop_event.wait(30):
            try:
                from .replay_job import (
                    reclaim_stale_remote_jobs,
                    run_pending_calibration,
                )

                reclaim_stale_remote_jobs(self.settings)
                run_pending_calibration(self.settings)
            except Exception:
                pass

    def request(self, name, watermark=None):
        """Webhook-Eingang: Watermark vormerken und die Job-Schleife aufwecken."""
        if name not in TRIGGERABLE_JOBS:
            return {"status": "rejected", "reason": "unknown_job"}
        with self.lock:
            self.pending[name] = merge_watermark(self.pending.get(name), watermark)
        # A successful uploader signal is useful before the model job finishes.
        from .heatmap_cache import note_watermark

        note_watermark(self.settings, watermark)
        self.wake[name].set()
        return {"status": "queued", "job": name}

    def manual(self, name):
        """Start aus dem GUI — sofort, aber nie doppelt und nicht im Takt.

        Anders als der Webhook ist der Knopf ein **Wille**, keine „neue Daten
        liegen bereit“-Meldung: Er überspringt Debounce und Idempotenz, weil
        sonst genau der Fall blockiert würde, für den er gedacht ist — nach
        einer Korrektur den letzten Fehlschlag sofort nachholen. Zwei Dinge
        gelten trotzdem: ein laufender Job wird nicht ein zweites Mal
        gestartet, und innerhalb von ``MANUAL_MIN_GAP_S`` gilt der letzte
        Start noch als „gerade eben“.
        """
        if name not in INTERVALS:
            return {"status": "rejected", "reason": "unknown_job"}
        with self.lock:
            process = self.processes.get(name)
            if process is not None and process.poll() is None:
                return {"status": "running", "job": name}
        waited = self._since_start(name)
        if waited is not None and waited < MANUAL_MIN_GAP_S:
            return {
                "status": "debounced",
                "job": name,
                "retry_after": round(MANUAL_MIN_GAP_S - waited),
            }
        with self.lock:
            self.pending.pop(name, None)
            self.manual_flags.add(name)
        self.wake[name].set()
        return {"status": "queued", "job": name}

    def job_state(self, name):
        return read_json(self.settings.runtime / "jobs" / f"{name}.json", {})

    def stale(self, name, state):
        """True, wenn der letzte Erfolg älter als das Job-Intervall ist."""
        try:
            finished = dt.datetime.fromisoformat(str(state.get("last_success_at")))
        except (TypeError, ValueError):
            return True
        if finished.tzinfo is None:
            finished = finished.replace(tzinfo=dt.timezone.utc)
        age = (dt.datetime.now(dt.timezone.utc) - finished).total_seconds()
        return age >= INTERVALS[name]

    def admit_trigger(self, name, watermark):
        """Entscheidet über einen Webhook-Trigger: Debounce + Idempotenz."""
        gap = TRIGGER_MIN_GAP_S.get(name, DEFAULT_TRIGGER_GAP_S)
        waited = self._since_start(name)
        if waited is not None and waited < gap:
            return "debounced"
        state = self.job_state(name)
        if (
            watermark is not None
            and isinstance(state, dict)
            and state.get("state") == "success"
            and str(state.get("data_watermark")) == str(watermark)
            and not self.stale(name, state)
        ):
            # Gleicher Datenstand wie beim letzten erfolgreichen Lauf:
            # Idempotenz — kein erneutes Trainieren für identische Eingabe.
            return "duplicate"
        return "run"

    def next_delay(self, name, state):
        if name in self.errors:
            return 3600
        if not isinstance(state, dict):
            return 3600
        if state.get("state") == "success":
            return INTERVALS[name]
        # B18: dauerhafte von flüchtigen Ursachen trennen. Eine strukturell
        # unfitbare Station (some_models_unavailable) darf keinen Stundentakt
        # auslösen — nächster Versuch erst im regulären Job-Intervall.
        if is_transient_error(state.get("error_code")):
            return 3600
        return INTERVALS[name]

    def loop(self, name):
        wake = self.wake[name]
        state = self.job_state(name)
        first = True
        follow_delay = None
        while not self.stop_event.is_set():
            # Erster Lauf im Prozess: sofort (bisheriges Verhalten), danach
            # Intervall bzw. Fehler-Backoff — unterbrochen durch Webhook-Triggers.
            # I5: ein Nachlauf nach einem Job wartet nur die Rest-Debounce-
            # Lücke (oder das Intervall, was kürzer ist), nicht den vollen Takt.
            if follow_delay is not None:
                delay = follow_delay
                follow_delay = None
            else:
                delay = 0.0 if first else self.next_delay(name, state)
            fired = wake.wait(delay)
            first = False
            if self.stop_event.is_set():
                break
            watermark = None
            if fired or wake.is_set():
                wake.clear()
                with self.lock:
                    watermark = self.pending.pop(name, None)
                    self.trigger_counts[name] += 1
                    # Vom Knopf aus gewollt: Debounce/Idempotenz überspringen.
                    manual = name in self.manual_flags
                    self.manual_flags.discard(name)
                decision = "run" if manual else self.admit_trigger(name, watermark)
                if decision != "run":
                    with self.lock:
                        self.trigger_skips[name] = decision
                        if decision == "debounced":
                            # Die Daten sind nicht verarbeitet — Watermark
                            # nicht verwerfen, sonst fehlt der Folgelauf.
                            self.pending[name] = merge_watermark(
                                self.pending.get(name), watermark
                            )
                    continue
            else:
                # Intervall-Tick: eine vorgemerkte Watermark mitnehmen, ohne
                # sie als Webhook-Trigger zu zählen.
                with self.lock:
                    watermark = self.pending.pop(name, None)
            input_wm = watermark
            try:
                code = self.run_once(name, watermark=watermark)
                if code not in (None, 0, 2):
                    self.errors[name] = "job_start_failed"
                else:
                    self.errors.pop(name, None)
            except OSError:
                self.errors[name] = "job_start_failed"
            # I5: Ein Wake während des Laufs ist *nicht* erledigt, wenn die
            # vorgemerkte Watermark neuer ist als der Input dieses Laufs.
            # wake.clear() allein würde den Folgelauf bis zum Intervall
            # verschieben und die Pending-Marke ungenutzt liegen lassen.
            wake.clear()
            leftover = None
            with self.lock:
                leftover = self.pending.get(name)
                if leftover is not None and not watermark_ahead(leftover, input_wm):
                    self.pending.pop(name, None)
                    leftover = None
            state = self.job_state(name)
            if leftover is not None:
                gap = TRIGGER_MIN_GAP_S.get(name, DEFAULT_TRIGGER_GAP_S)
                remaining = self._due_in(self._since_start(name), gap)
                follow_delay = min(self.next_delay(name, state), max(0.0, remaining))
                # Kein wake.set(): sonst kehrt wait() sofort zurück, admit_trigger
                # debounce't, und die Pending-Marke liegt bis zum Intervall.
                # Der Timeout-Pfad nimmt die Watermark ohne Extra-Trigger mit.

    def run_once(self, name, watermark=None):
        path = self.settings.runtime / "logs" / f"{name}.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 2_000_000:
            path.replace(path.with_suffix(".previous.log"))
        env = {
            **os.environ,
            "TANKAPP_DATA_DIR": str(self.settings.data),
            "TANKAPP_ARCHIVE_DIR": str(self.settings.archive),
            "TANKAPP_POLLING_FILE": str(self.settings.polling),
            "TANKAPP_INFLUX_ENV": str(self.settings.influx_env),
            "TANKAPP_NETRC": str(self.settings.netrc),
            "TANKAPP_HISTORY_DAYS": str(self.settings.history_days),
            "TANKAPP_MODEL_FUELS": ",".join(self.settings.model_fuels),
            "OPENBLAS_NUM_THREADS": "1",
        }
        if watermark is not None:
            # Watermark mitgeben, damit der Worker sie bei Erfolg im
            # Job-Status verankert (Grundlage der Idempotenz über Neustarts).
            env["TANKAPP_TRIGGER_WATERMARK"] = str(watermark)
        with path.open("ab") as log:
            with self.lock:
                if self.stop_event.is_set():
                    return
                self.last_start[name] = time.monotonic()
                process = subprocess.Popen(
                    [sys.executable, "-m", "app.worker", name],
                    cwd=ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                self.processes[name] = process
            code = process.wait()
            with self.lock:
                self.processes.pop(name, None)
        return code

    def stop(self):
        self.stop_event.set()
        for wake in self.wake.values():
            wake.set()
        with self.lock:
            for process in self.processes.values():
                if process.poll() is None:
                    try:
                        if os.name == "posix":
                            os.killpg(process.pid, signal.SIGTERM)
                        else:
                            process.terminate()
                    except ProcessLookupError:
                        pass
        for thread in self.threads:
            thread.join(timeout=5)
        with self.lock:
            for process in self.processes.values():
                if process.poll() is None:
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()


class _TrackedReader:
    """Delegiert an den Socket-Leser und stempelt den Eingang der Requestzeile.

    ``BaseHTTPRequestHandler.handle_one_request`` liest die Requestzeile mit
    ``self.rfile.readline(...)`` — diese Zeile ist der ehrliche Startpunkt der
    Bearbeitung. Ein Handler, der erst nach dem Lesen anfängt zu messen,
    verpasst den Body; einer, der vorher misst, zählt den Clientleerlauf
    (Audit 21.09.2026). Deshalb sitzt der Stempel genau an dieser Stelle.
    Nur die **erste** nicht-leere Zeile je Request zählt: die folgenden
    ``readline``-Aufrufe lesen Header bzw. den Body.
    """

    __slots__ = ("_handler", "_reader")

    def __init__(self, handler, reader):
        self._handler = handler
        self._reader = reader

    def __getattr__(self, name):
        return getattr(self._reader, name)

    def readline(self, *args, **kwargs):
        line = self._reader.readline(*args, **kwargs)
        if line and getattr(self._handler, "_awaiting_request_line", False):
            self._handler._awaiting_request_line = False
            self._handler._request_received = time.monotonic()
        return line


# A21-B2.1: Die Routen, die als eigener Metrikname erlaubt sind. Alles andere
# unter /api/… landet in ``/api/v1/*``; Pfadanfänge mit variabler ID
# (``/api/v1/fills/<id>``) werden zu ``…/*``. Diese Tabellen sind der
# einzige Ort, an dem ein Label entsteht — Tests halten sie mit der
# Routentabelle in ``api()`` zusammen (tests/test_a21_b2_latency.py).
_METRIC_KNOWN_ROUTES = frozenset(
    (
        "/api/v1/health",
        "/api/v1/stations",
        "/api/v1/stations/selection",
        "/api/v1/series",
        "/api/series",
        "/api/v1/forecast",
        "/api/forecast",
        "/api/v1/last_forecasts",
        # A5: Modellstand-Historie (drei Leserouten; nicht revalidiert).
        "/api/v1/model_history",
        "/api/v1/model_history/points",
        "/api/v1/model_history/compare",
        "/api/v1/heatmap",
        "/api/v1/selection",
        "/api/v1/collector/status",
        "/api/v1/route/evaluate",
        "/api/v1/overview",
        "/api/v1/decide",
        "/api/v1/episodes",
        "/api/v1/advice/diary",
        "/api/v1/fills",
        "/api/v1/fills.csv",
        "/api/v1/fills/summary",
        "/api/v1/profiles",
        "/api/v1/stats/summary",
        "/api/v1/day",
        "/api/v1/jobs",
        "/api/lab/replay",
        "/api/v1/lab/replay",
        "/api/lab/replay/status",
        "/api/v1/lab/replay/status",
        "/api/lab/replay/pause",
        "/api/v1/lab/replay/pause",
        "/api/lab/replay/resume",
        "/api/v1/lab/replay/resume",
        "/api/v1/jobs/run",
    )
)
_METRIC_ROUTE_PREFIXES = (
    "/api/v1/jobs/",
    "/api/v1/episodes/",
    "/api/v1/fills/",
    "/api/v1/profiles/",
    "/api/v1/recommendations/",
)


class Handler(SimpleHTTPRequestHandler):
    # O24: HTTP/1.1 statt des Defaults HTTP/1.0. Ohne Keep-Alive zahlt jede
    # der vielen parallelen GUI-Anfragen (/overview, /decide, /stations,
    # /heatmap, /health, /selection …) einen neuen TCP-Handshake; die
    # Fallback-GUI auf dem Pi macht es seit jeher richtig
    # (rp2/fallback_gui.py). Voraussetzung ist eine korrekte Länge auf jeder
    # Antwort: ``json``/``csv`` setzen ``Content-Length``, ``send_error`` und
    # der Static-Pfad tun es ebenfalls, ``_not_modified`` (304) trägt bewusst
    # keinen Body. Wo eine Antwort den Request-Body ungelesen lässt, wird die
    # Verbindung beendet (``_end_keep_alive``) — sonst verschieben die
    # restlichen Bytes den nächsten Request derselben Verbindung.
    protocol_version = "HTTP/1.1"
    # Keep-Alive-Verbindungen dürfen nicht ewig offen bleiben: Jede Verbindung
    # belegt einen Thread (ThreadingHTTPServer). 65 s liegen über dem längsten
    # GUI-Poll (60 s im System-Tab), normale Polls halten die Verbindung also
    # warm, ein vergessenes Tab endet nach gut einer Minute.
    timeout = 65.0
    # Obergrenze für Request-Bodies (Belege, Profile) — unverändert zu vorher,
    # nur benannt: ``_payload`` und ``_discard_body`` teilen sie sich.
    MAX_REQUEST_BODY = 100_000
    # Worker-Ergebnis-Bundles (Evidenz eines Segments) sind MB-groß — das
    # allgemeine Limit bleibt, nur die authentifizierten Worker-Endpunkte
    # bekommen ihr eigenes, großzügiges, aber endliches Budget.
    MAX_WORKER_BODY = 64_000_000

    def setup(self):
        # A21-B2.1: Der Timer darf **nicht** vor dem Warten auf die nächste
        # Keep-Alive-Anfrage starten. Der Audit maß einen Health-Aufruf mit
        # 1,8 ms echter Arbeit, während ``X-Process-Time`` nach 300 ms
        # Clientpause 301,7 ms meldete — und dieselbe Zahl floss in die
        # Routenstatistik. Deshalb wird der Socket-Leser verpackt: Sobald die
        # Requestzeile wirklich da ist, fällt der Startstempel
        # (``_request_received``), alles davor ist ``idle``.
        super().setup()
        self._reader = self.rfile
        self.rfile = _TrackedReader(self, self._reader)

    def handle_one_request(self):
        # Bei Keep-Alive lebt derselbe Handler über mehrere Requests; die
        # Antwort-Zustände müssen je Request neu beginnen.
        self._response_started = False
        self._connection_header = False
        self._status_code = None
        self._head_seconds = None
        self._send_seconds = None
        self._request_received = None
        # ``_TrackedReader`` stempelt die **erste** nicht-leere Zeile dieses
        # Requests — alles Folgende sind Header/Body.
        self._awaiting_request_line = True
        # „Idle“ ist die Spanne zwischen Ende der letzten Antwort (bzw.
        # Verbindungsaufbau) und Eingang der Requestzeile — gemessen, aber
        # nicht als Bearbeitungszeit gebucht (sie steht nur im Server-Timing
        # als ``idle``, damit die Trennung sichtbar ist).
        self._wait_started = time.monotonic()
        # Die Request-ID des Clients kennt erst ``parse_request`` (``headers``
        # entstehen dort); hier beginnt der Sammler mit einer erzeugten ID.
        spans = metrics.RequestSpans(metrics.new_request_id())
        self._spans = spans
        token = metrics.activate(spans)
        try:
            super().handle_one_request()
        finally:
            metrics.deactivate(token)
            if getattr(self, "_response_started", False):
                # Beide Zahlen sind dieselbe Messung: Eingang der Requestzeile
                # bis Antwortkopf. Der Socket-Schreibvorgang liegt danach und
                # wird getrennt geführt (``observe_send``).
                seconds = (
                    self._head_seconds
                    if self._head_seconds is not None
                    else max(0.0, time.monotonic() - self._request_received_start())
                )
                metrics.observe(self._metric_route(), seconds, self._status_code)
            else:
                # Kein Fehler, keine Route: Verbindung ohne Antwort beendet
                # (Leerlauf-Timeout oder Client-Abbruch). Gezählt, nicht als
                # Latenz gebucht — sonst stünde ein 65-s-Ausreißer unter dem
                # Namen der vorherigen Route.
                metrics.note_keep_alive_timeout()

    def parse_request(self) -> bool:
        """Request-Zeile/Header lesen und die Request-ID des Clients übernehmen.

        Erst hier existiert ``self.headers``; die ID wird deshalb nicht beim
        Anlegen des Sammlers gelesen. Ein ungültiger Wert wird verworfen und
        durch die erzeugte ID ersetzt (keine Header-Injektion, kein
        hochkardinaler Fremdwert im Antwortkopf).
        """
        ok = super().parse_request()
        provided = metrics.sanitize_request_id(
            getattr(self, "headers", None) and self.headers.get("X-Request-ID")
        )
        if provided:
            self._spans.request_id = provided
        return ok

    def _request_received_start(self) -> float:
        return self._request_received if self._request_received else self._wait_started

    def _metric_route(self) -> str:
        """Route für die Latenz-Messung (O37, A21-B2.1) — begrenztes Label.

        Query und Stationsinhalte gehören nicht hinein; ID-Segmente werden
        durch ``*`` ersetzt und unbekannte API-Pfade zu ``/api/v1/*``
        zusammengefasst (``app/metrics.route_label``) — ein Client, der
        beliebige Pfade anfragt, erzeugt damit keine neuen Metriknamen.
        """
        try:
            path = urlsplit(self.path or "").path
        except ValueError:
            return "static"
        return metrics.route_label(
            path, known=_METRIC_KNOWN_ROUTES, prefixes=_METRIC_ROUTE_PREFIXES
        )

    def send_response_only(self, code, message=None):
        # Merkt, dass dieser Request bereits eine Antwort angefangen hat.
        self._response_started = True
        self._status_code = code
        super().send_response_only(code, message)

    def send_header(self, keyword, value):
        if keyword.lower() == "connection":
            self._connection_header = True
        super().send_header(keyword, value)

    def __init__(self, *args, data, **kwargs):
        self.data = data
        self._successor = None
        # B7: pro Antwort setzbare Cache-Politik (None = klassische Regeln).
        self._cache_policy: str | None = None
        # B7/O25: ETag der laufenden Antwort — von json() mitgeliefert, damit
        # der Client den nächsten Poll revalidieren kann (If-None-Match).
        self._response_etag: str | None = None
        # A21-B2.1: Messzustand des Requests. ``_request_received`` setzt
        # ``_TrackedReader`` in dem Moment, in dem die Requestzeile da ist;
        # ``_head_seconds`` ist die Bearbeitungszeit bis zum Antwortkopf
        # (identisch zu ``X-Process-Time`` und zur Routenstatistik).
        self._request_received = None
        self._wait_started = time.monotonic()
        self._head_seconds = None
        self._send_seconds = None
        self._status_code = None
        self._awaiting_request_line = False
        self._spans = metrics.RequestSpans(metrics.new_request_id())
        super().__init__(*args, directory=str(data.settings.static), **kwargs)

    def log_message(self, format, *args):
        pass

    def _end_keep_alive(self) -> None:
        """Verbindung nach dieser Antwort beenden (O24).

        Nötig, sobald der Request-Body nicht gelesen wird (zu groß, Länge
        unbekannt/chunked, Antwort vor dem Lesen): Bei HTTP/1.1 lägen die
        übrigen Bytes sonst vor dem nächsten Request derselben Verbindung.
        """
        self.close_connection = True

    def _body_length(self) -> int | None:
        """``Content-Length`` als int — ``None`` bei chunked/ungültig/unbekannt."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return None
        try:
            return int(self.headers.get("Content-Length", "0") or "0")
        except (TypeError, ValueError):
            return None

    def _discard_body(self) -> None:
        """Request-Body lesen und verwerfen, damit Keep-Alive sauber bleibt.

        Für Antworten, die den Body inhaltlich nicht brauchen (501, 429,
        GET/HEAD mit unerwartetem Body). Über der Obergrenze oder ohne
        bekannte Länge wird nicht gelesen, sondern die Verbindung beendet.
        A21-B2.1: Der Body-Eingang ist ein eigener Span — auf dem Pi/NAS
        hängt er am Netz und ist keine Rechenzeit.
        """
        length = self._body_length()
        if length is None or length < 0 or length > self.MAX_REQUEST_BODY:
            self._end_keep_alive()
            return
        try:
            if length:
                with metrics.measure("body"):
                    self.rfile.read(length)
        except (OSError, ValueError):
            self._end_keep_alive()

    def _payload(self, limit: int | None = None) -> dict | None:
        """Request-Body als JSON-Dict — oder ``None`` (Antwort ist gesendet).

        Liest den Body **immer zuerst**, auch wenn der Request danach
        abgelehnt wird: Bei Keep-Alive darf kein Byte im Strom bleiben
        (dasselbe Muster wie ``rp2/fallback_gui.py::_handle_write``). Die
        Fehlercodes sind unverändert zu HTTP/1.0-Zeiten: ``invalid_request``
        (400) bei unlesbarer Länge, ``payload_too_large`` (413),
        ``invalid_json`` (400), ``invalid_query`` (400) für Nicht-Objekte.
        """
        length = self._body_length()
        if length is None:
            # Chunked oder unlesbare Länge: nicht raten, Verbindung beenden.
            self._end_keep_alive()
            self.json({"error_code": "invalid_request"}, 400)
            return None
        if length < 0 or length > (limit or self.MAX_REQUEST_BODY):
            self._end_keep_alive()
            self.json({"error_code": "payload_too_large"}, 413)
            return None
        try:
            if length:
                with metrics.measure("body"):
                    body = self.rfile.read(length)
            else:
                body = b"{}"
            payload = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            # Der Body ist gelesen, die Verbindung bleibt nutzbar.
            self.json({"error_code": "invalid_json"}, 400)
            return None
        if not isinstance(payload, dict):
            self.json({"error_code": "invalid_query"}, 400)
            return None
        return payload

    # Hinweis: Die App läuft ausschließlich im eigenen LAN (Pi ↔ NAS ↔
    # Browser, Konzept §12 P1 „keine öffentliche API“). Ein API-Rate-Limit
    # (früher 60/min anonym, 429 + X-RateLimit-*) ist seit 0.12.0 entfernt:
    # Das normale GUI-Polling mehrerer Haushaltsgeräte lag bereits über dem
    # Tagesbudget und erzeugte 429er im Normalbetrieb — das Limit schützte
    # vor niemandem, sondern störte nur. Missbrauchsschutz bleibt der
    # Festschreibung „nur Heimnetz/VPN, keine Portfreigabe“ überlassen.

    def end_headers(self):
        # O37/A21-B2.1: Bearbeitungszeit dieser Antwort — Sekunden mit
        # Mikrosekunden-Auflösung, dieselbe Konvention wie gunicorn/nginx
        # (``$request_time``). Ein Header, keine Infrastruktur: Wer wissen
        # will, warum die GUI hängt, sieht es in den DevTools, und /health
        # fasst dasselbe als p95 zusammen.
        #
        # Der Startpunkt ist der Eingang der Requestzeile (``_TrackedReader``)
        # — nicht der Beginn des Wartens auf die nächste Keep-Alive-Anfrage.
        # Die Clientpause steht als eigener Span ``idle`` im ``Server-Timing``,
        # ausdrücklich **außerhalb** von ``total``/``X-Process-Time``.
        received = self._request_received
        if received is not None:
            self._head_seconds = time.monotonic() - received
            self._spans.add("total", self._head_seconds)
            idle = max(0.0, received - self._wait_started)
            self._spans.idle_seconds = idle
            self.send_header("X-Process-Time", f"{self._head_seconds:.6f}")
            self.send_header("Server-Timing", self._spans.header_value())
        self.send_header("X-Request-ID", self._spans.request_id)
        # O24: Beendet diese Antwort die Verbindung, sagt der Server es —
        # sonst schreibt der Client seinen nächsten Request in einen bereits
        # geschlossenen Socket. ``send_error`` setzt den Header selbst, dann
        # steht er nicht zweimal da.
        if self.close_connection and not getattr(self, "_connection_header", False):
            self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        # 0.31.0: nicht mehr `no-referrer`. Die OSM-Kachel-Server verlangen
        # für Browser-Anwendungen einen **Referer** (Tile Usage Policy,
        # „Misidentification“); ohne ihn antworten sie mit 403
        # „Access blocked — App is not following the Usage Policy“ und die
        # Karte bleibt leer. `strict-origin-when-cross-origin` ist der
        # Browser-Default und der kleinste mögliche Schritt: gleicher Ursprung
        # → volle URL, fremder Ursprung → nur der Ursprung (kein Pfad, keine
        # Query), Abstieg https → http → gar nichts. Es geht also keine
        # Seitenadresse nach außen, sondern nur „diese App“.
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        # API und Dokumente bleiben no-store; content-hashierte Vite-Assets
        # dürfen (und sollen) cachen — sonst bremst no-store das
        # Lighthouse-Ziel aus §13 M4 (Prüfstand §3.8).
        cache_policy = getattr(self, "_cache_policy", None)
        if cache_policy is not None:
            # B7: pro Antwort gesetzte Politik (semi-statische Endpunkte).
            self.send_header("Cache-Control", cache_policy)
        elif self.path.startswith("/assets/"):
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
        else:
            self.send_header("Cache-Control", "no-store")
        # OSM-Kacheln lädt die Karte (web/src/features/stations/StationLeafletMap.tsx) als
        # <img> von a/b/c.tile.openstreetmap.org — ohne den Host in img-src
        # blockiert der Browser jede Kachel (nur der Radar bleibt nutzbar).
        # `script-src 'self'` bleibt absichtlich ohne 'unsafe-inline': der
        # Theme-Bootstrap vor dem ersten Paint liegt deshalb als eigene Datei
        # in web/public/theme-boot.js (C4, 0.31.0) — inline wäre er gesperrt.
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://*.tile.openstreetmap.org; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'",
        )
        successor = getattr(self, "_successor", None)
        if successor:
            # RFC 8594 (Deprecation) + RFC 8594-kompatibler Sunset.
            self.send_header("Deprecation", "true")
            self.send_header("Sunset", SUNSET_DATE)
            self.send_header("Link", f'<{successor}>; rel="successor-version"')
        super().end_headers()

    def list_directory(self, path):
        self.send_error(404)
        return None

    def _not_modified(self, etag: str):
        """304 Not Modified — ohne Body. Der Client behält seine Anzeige:
        Der Datenstand (ETag) hat sich nicht geändert, es muss nichts
        neu berechnet werden (B7-Revalidierung)."""
        self.send_response(304)
        self.send_header("ETag", etag)
        self.end_headers()

    def json(self, payload, status=200, extra_headers=None):
        if getattr(self, "_response_started", False):
            # O24: Bei Keep-Alive würde eine zweite Antwort denselben Strom
            # weiterschreiben — der Client läse Müll. Lieber keine Antwort
            # als eine verdorbene Verbindung (Fehlerpfade, die nach einer
            # Antwort auslösen, enden hier).
            return
        with metrics.measure("serialize"):
            content = json.dumps(
                _sanitize_for_json(payload), ensure_ascii=False, allow_nan=False
            ).encode()
        headers = getattr(self, "headers", None)
        with metrics.measure("gzip"):
            body = _gzip_if_accepted(
                headers.get("Accept-Encoding") if headers else None, content
            )
        if status == 200 and self.path.startswith(
            ("/api/v1/heatmap", "/api/v1/last_forecasts")
        ):
            # B7: semi-statisch — beide Antworten ändern sich nur mit dem
            # Modelllauf (30-min-/Stunden-Takt), nicht je Anfrage. 15 min
            # max-age liegen bewusst unter dem kleinsten Job-Intervall; alles
            # andere (live Preise, Wallet, Health) bleibt no-store.
            self._cache_policy = "public, max-age=900"
        self.send_response(status)
        path = urlsplit(self.path).path
        if path == "/api/v1/fills" or path.startswith("/api/v1/fills/"):
            self.send_header("Deprecation", "true")
            self.send_header(
                "Warning",
                '299 TankApp "Receipt and wallet endpoints are deprecated; use learning/outcome endpoints for model feedback."',
            )
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if status == 200 and self._response_etag:
            # B7/O25: ETag mitliefern — der Client revalidiert damit den
            # nächsten Refresh (If-None-Match) statt neu zu laden.
            self.send_header("ETag", self._response_etag)
        self.send_header("Content-Length", str(len(body)))
        if body is not content:
            self.send_header("Content-Encoding", "gzip")
        # Cache-Trennzeichen: Proxies dürfen gzip/unzip nicht verwechseln.
        self.send_header("Vary", "Accept-Encoding")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self._write_body(body)

    def csv(self, content: str, filename: str, status=200):
        if getattr(self, "_response_started", False):
            return  # siehe json(): eine Antwort je Request (O24)
        body = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        if urlsplit(self.path).path == "/api/v1/fills.csv":
            self.send_header("Deprecation", "true")
            self.send_header(
                "Warning", '299 TankApp "Receipt and wallet endpoints are deprecated."'
            )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self._write_body(body)

    def _write_body(self, body: bytes) -> None:
        """Antwort-Body schreiben und den Versand getrennt messen (A21-B2.1).

        Der Versand liegt hinter dem Antwortkopf und kann deshalb nicht mehr
        im ``Server-Timing`` **dieser** Antwort stehen; ``/api/v1/health``
        führt ihn als eigene Zahl (``send_p95_ms``). Ohne diese Trennung wäre
        ein langsamer Client als Serverarbeit lesbar.
        """
        started = time.monotonic()
        self.wfile.write(body)
        self._send_seconds = time.monotonic() - started
        metrics.observe_send(self._send_seconds)

    # --- Externer Worker: Auth + Auslieferung -------------------------------
    def _jobs_gate_open(self) -> bool:
        """Derselbe Gate wie beim Replay-Knopf (Jobs an, GUI-Start erlaubt)."""
        return bool(
            getattr(self.data, "jobs_enabled", False)
            and getattr(self.data.settings, "gui_job_start", True)
            and getattr(self.data, "scheduler", None) is not None
        )

    def _worker_auth(self, worker_id: str | None = None):
        """``(kind, worker_id)`` der Bearer-Identität — oder ``None``.

        ``kind="worker"``: gebundenes Per-Worker-Credential (``worker_id``
        daraus abgeleitet, nie aus dem Payload geglaubt).
        ``kind="fleet"``: Einschreibe-Token (nur erster Heartbeat).
        """
        from .worker_registry import authenticate_bearer

        auth = self.headers.get("Authorization", "") if self.headers else ""
        return authenticate_bearer(self.data.settings, auth, worker_id)

    def _worker_authorized(self) -> bool:
        return self._worker_auth() is not None

    def _worker_reject(self, *, unread_body: bool = False):
        if unread_body:
            # Auth **vor** dem Body-Lesen (Review B3): Die Verbindung wird
            # geschlossen statt bis zu 64 MB ungeprüft zu parsen.
            self._end_keep_alive()
        self.json(
            {"error_code": "unauthorized"},
            401,
            extra_headers={"WWW-Authenticate": 'Bearer realm="tankapp-worker"'},
        )
        return _ALREADY_ANSWERED

    # Download-Tickets: Browser-Klicks können kein Bearer senden. Die GUI
    # mintet per API (Jobs-Gate + Read-Token) ein kurzlebiges HMAC-Ticket
    # und hängt es an die Download-URL — gilt nur mit gesetztem Read-Token;
    # ohne Read-Token bleibt die LAN-Auslieferung wie bisher (Jobs-Gate
    # beim Config-Endpunkt).
    def _mint_download_ticket(self, kind: str) -> str:
        from .worker_registry import worker_token

        expires = int(time.time()) + 600
        message = f"{kind}:{expires}".encode("utf-8")
        signature = hmac.new(
            worker_token(self.data.settings).encode("utf-8"),
            message,
            hashlib.sha256,
        ).hexdigest()[:32]
        return f"{expires}.{signature}"

    def _ticket_ok(self, kind: str, ticket: str) -> bool:
        from .worker_registry import worker_token

        parts = str(ticket or "").split(".", 1)
        if len(parts) != 2:
            return False
        try:
            expires = int(parts[0])
        except ValueError:
            return False
        if expires < int(time.time()):
            return False
        message = f"{kind}:{expires}".encode("utf-8")
        try:
            expected = hmac.new(
                worker_token(self.data.settings).encode("utf-8"),
                message,
                hashlib.sha256,
            ).hexdigest()[:32]
        except ValueError:
            return False
        return hmac.compare_digest(parts[1].encode("utf-8"), expected.encode("utf-8"))

    def _download_allowed(self, kind: str, ticket: str = "") -> bool:
        """Config/privates Binary ausliefern? (Siehe Ticket-Kommentar oben.)"""
        expected = str(getattr(self.data.settings, "read_token", "") or "")
        if not expected:
            return True
        auth = self.headers.get("Authorization", "") if self.headers else ""
        if hmac.compare_digest(
            str(auth).encode("utf-8"), ("Bearer " + expected).encode("utf-8")
        ):
            return True
        return self._ticket_ok(kind, ticket)

    def _download_bytes(self, body: bytes, filename: str, content_type: str) -> None:
        if getattr(self, "_response_started", False):
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self._write_body(body)

    def api(self, path, query):
        def value(key, default=None):
            values = query.get(key, [default])
            if len(values) != 1:
                raise ValueError("invalid_query")
            return values[0]

        fuel, city = value("fuel", "e10"), value("city")
        norm_path = path if path.startswith("/api/") else f"/api{path}"
        self._successor = DEPRECATED_ROUTES.get(norm_path)

        # O39: Persönliche Daten nur mit Secret, wenn eines gesetzt ist.
        if not self._gate_read(norm_path):
            return _ALREADY_ANSWERED

        # B7/O25: Revalidierung. Unveränderter Datenstand → 304 ohne Body und
        # ohne Neuberechnung. Läuft **nach** dem Lese-Schutz (O39): Ohne
        # Secret gibt es auch keinen Datenstands-Nachweis.
        etag = None
        if norm_path == "/api/v1/overview" or (
            norm_path in REVALIDATED_ROUTES and norm_path != "/api/v1/heatmap"
        ):
            params = {k: v[0] if len(v) == 1 else v for k, v in query.items()}
            etag = self.data.read_etag(norm_path, params)
            if etag:
                match = self.headers.get("If-None-Match") if self.headers else None
                if match and _etag_matches(match, etag):
                    self._not_modified(etag)
                    return _ALREADY_ANSWERED
                self._response_etag = etag

        if norm_path == "/api/v1/health":
            return self.data.health()
        if norm_path == "/api/v1/stations":
            return self.data.stations(fuel, city)
        if norm_path in ("/api/v1/series", "/api/series"):
            # P0 (IST-Preise in Charts): Die Antwort nennt die Station, deren
            # Preise sie tatsächlich zeigt. Ohne ``station_id``/``city`` wählt
            # ``series`` selbst die erste Station des Sets — vorher erfuhr das
            # GUI das nie und zeichnete diese Kurve unter dem Namen einer
            # anderen (z. B. der günstigsten) Station. Die Auflösung liest nur
            # Metadaten; ist sie nicht möglich (kein Polling-Set), bleiben die
            # Felder der Antwort unverändert.
            result = self.data.series(
                value("station_id"), city, fuel, int(value("hours", "24"))
            )
            if isinstance(result, dict):
                resolved = self.data.resolve_series_identity(value("station_id"), city)
                if resolved is not None:
                    result = {**result, **resolved}
            return result
        if norm_path in ("/api/v1/forecast", "/api/forecast"):
            return self.data.forecast(value("station_id"), city, fuel)
        if norm_path == "/api/v1/last_forecasts":
            return self.data.last_forecasts()

        # --- A5 (0.90.0): Modellstand-Historie ---
        # Drei reine Leserouten auf data/runtime/model-history.sqlite3.
        # Bewusst NICHT in REVALIDATED_ROUTES: Die DB ist kein Teil von
        # data_version() — ein falsches 304 wäre schlimmer als eine frische
        # Antwort.
        if norm_path == "/api/v1/model_history":
            from .model_history import read_index

            limit_raw = value("limit", "200")
            try:
                limit = int(limit_raw)
            except (TypeError, ValueError):
                raise ValueError("invalid_query")
            if not 1 <= limit <= 500:
                raise ValueError("invalid_query")
            return read_index(
                self.data.settings,
                limit=limit,
                fuel=value("fuel", None),
                city=value("city", None),
                station_id=value("station_id", None),
            )
        if norm_path == "/api/v1/model_history/points":
            from .model_history import read_points

            model_id = value("model_id")
            generation = value("generation")
            city = value("city")
            station_id = value("station_id")
            fuel = value("fuel")
            if not city or not station_id or not fuel:
                raise ValueError("invalid_query")
            if not model_id and not generation:
                raise ValueError("invalid_query")
            return read_points(
                self.data.settings,
                model_id=model_id or None,
                generation=generation or None,
                city=city,
                station_id=station_id,
                fuel=fuel,
            )
        if norm_path == "/api/v1/model_history/compare":
            from .model_history import compare_models

            hours_raw = value("hours", "24")
            try:
                hours = int(hours_raw)
            except (TypeError, ValueError):
                raise ValueError("invalid_query")
            if hours not in (24, 72, 168):
                raise ValueError("invalid_query")
            model_id_a = value("model_id_a")
            model_id_b = value("model_id_b")
            city = value("city")
            station_id = value("station_id")
            fuel = value("fuel")
            if (
                not model_id_a
                or not model_id_b
                or not city
                or not station_id
                or not fuel
            ):
                raise ValueError("invalid_query")
            return compare_models(
                self.data.settings,
                self.data,
                model_id_a=model_id_a,
                model_id_b=model_id_b,
                city=city,
                station_id=station_id,
                fuel=fuel,
                hours=hours,
            )

        # --- B3 neue Endpunkte ---
        if norm_path == "/api/v1/heatmap":
            kind = value("kind", "level")
            weeks_raw = value("weeks", "6")
            try:
                weeks = int(weeks_raw) if weeks_raw is not None else 6
            except (TypeError, ValueError):
                raise ValueError("invalid_query")
            station_id = value("station_id")
            # B12: Vergleichs-Basis der Cheap-Probability ohne Station
            # (overall = Gesamtmedian des Fensters, hour = Median derselben Stunde)
            basis = value("basis", "overall") or "overall"
            # city is required for heatmap
            if not city:
                raise ValueError("invalid_query")
            from .heatmap_cache import cached_heatmap

            result = cached_heatmap(
                self.data, city, fuel, kind, weeks, station_id, basis
            )
            # The cache can change without the collector data-version changing.
            # Revalidate the actual response, including stale/refreshing state.
            etag = hashlib.sha256(
                json.dumps(result, sort_keys=True, default=str).encode()
            ).hexdigest()
            match = self.headers.get("If-None-Match") if self.headers else None
            if match and _etag_matches(match, etag):
                self._not_modified(etag)
                return _ALREADY_ANSWERED
            self._response_etag = etag
            return result

        if norm_path in ("/api/v1/selection", "/api/v1/stations/selection"):
            return self.data.selection(fuel, city)

        if norm_path == "/api/v1/collector/status":
            return self.data.collector_status()

        # --- A21-B5.6: Kohorten-Diagnose (nur Lesen, keine Jobs/Locks) ---
        # Der Bericht liest Store und Archiv direkt, ohne ``load_store()``:
        # Das Labor kann ihn deshalb auch während eines Live-Jobs gefahrlos
        # kopieren; bei leerem Store liefert er eine ehrliche leere Kohorte.
        if norm_path in ("/api/lab/diagnose/cohort", "/api/v1/lab/diagnose/cohort"):
            from .cohort_diagnose import diagnose_cohort

            return diagnose_cohort(self.data.settings)

        # --- A21-B5.7: Komponenten-Ablation (read-only, in-memory) ------
        # Unlike ``/api/lab/replay`` this endpoint never starts a replay
        # backfill and never writes job/evidence state.  It only reports the
        # status/result of the explicitly requested, low-priority diagnostic.
        if norm_path in ("/api/lab/diagnose/causes", "/api/v1/lab/diagnose/causes"):
            from .causal_diagnose import causal_diagnosis_status

            return causal_diagnosis_status(self.data.settings)

        # --- A21-B5.5: Status des Replay-Laufs (Pause/Fortsetzen) ---
        # Knappe, autoritative Sicht auf ``status``, ``progress``, ``cursor``
        # und ``paused_at``. Ohne Job-Betrieb existiert der Endpunkt nicht —
        # dieselbe Regel wie beim Startknopf.
        if norm_path in ("/api/lab/replay/status", "/api/v1/lab/replay/status"):
            scheduler = getattr(self.data, "scheduler", None)
            if (
                not getattr(self.data, "jobs_enabled", False)
                or not getattr(self.data.settings, "gui_job_start", True)
                or scheduler is None
            ):
                return None
            from .replay_job import replay_status

            return replay_status(self.data.settings)

        # --- Externer Worker: GUI-Liste (ohne Token, ohne Geheimnisse) ---
        # Hostname/Kerne/Status sind LAN-Anzeige wie der Job-Status; das
        # Token selbst steht hier nie (nur in der Einrichtungsdatei).
        if norm_path in ("/api/lab/workers", "/api/v1/lab/workers"):
            from .worker_registry import list_workers, worker_version_info

            info = worker_version_info(self.data.settings)
            return {
                "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                "workers": list_workers(self.data.settings),
                "worker_version": info["latest_version"],
                "min_worker_version": info["min_worker_version"],
                "release_url": info["release_url"],
                "downloads": {
                    "windows": info["download_url_windows"],
                    "linux": info["download_url_linux"],
                    "windows_local": "/api/lab/worker/download/windows",
                    "linux_local": "/api/lab/worker/download/linux",
                },
            }

        # --- Externer Worker: Version-Check (token-pflichtig) ---------------
        if norm_path in ("/api/lab/worker/version", "/api/v1/lab/worker/version"):
            if not self._worker_authorized():
                return self._worker_reject()
            from .worker_registry import worker_version_info

            return worker_version_info(self.data.settings, value("version"))

        # --- Externer Worker: Job-Poll (atomare Zuweisung) ------------------
        # Identität kommt aus dem Credential, nicht aus der Query: der
        # ``worker_id``-Parameter wird nur noch gegen das Credential
        # geprüft (fremde ID → 401). Fleet-Token allein pollt nicht —
        # erst der Heartbeat schaltet das eigene Credential frei.
        if norm_path in ("/api/lab/worker/poll", "/api/v1/lab/worker/poll"):
            claimed = value("worker_id")
            if not claimed:
                raise ValueError("invalid_query")
            identity = self._worker_auth(claimed)
            if identity is None or identity[0] != "worker":
                return self._worker_reject()
            from .replay_job import poll_worker_job

            try:
                return {"job": poll_worker_job(self.data.settings, identity[1])}
            except ValueError as exc:
                code = str(exc) or "invalid_query"
                status = 409 if code == "worker_version_too_old" else 400
                self.json({"error_code": code}, status)
                return _ALREADY_ANSWERED

        # --- Externer Worker: Snapshot-Bundle abholen -----------------------
        if norm_path in ("/api/lab/replay/bundle", "/api/v1/lab/replay/bundle"):
            claimed = value("worker_id")
            identity = self._worker_auth(claimed or None)
            if identity is None:
                return self._worker_reject()
            job_id = value("job_id")
            if not job_id:
                raise ValueError("invalid_query")
            from .replay_job import build_replay_bundle

            worker_id = identity[1] or claimed or ""
            session = (
                self.headers.get("X-TankApp-Worker-Session", "") if self.headers else ""
            ) or value("session")
            try:
                return build_replay_bundle(
                    self.data.settings,
                    job_id,
                    worker_id=worker_id,
                    session_id=session or "",
                )
            except ValueError as exc:
                code = str(exc) or "invalid_query"
                status = (
                    409
                    if code
                    in (
                        "job_not_remote",
                        "job_mismatch",
                        "not_assigned",
                        "job_not_running",
                        "worker_version_too_old",
                    )
                    else 403
                    if code == "assignment_mismatch"
                    else 400
                )
                self.json({"error_code": code}, status)
                return _ALREADY_ANSWERED
            except Exception:
                self.json({"error_code": "bundle_unavailable"}, 503)
                return _ALREADY_ANSWERED

        # --- Job-Log: dieselben Zeilen wie `tail -f runtime/jobs/<job>.log` ---
        # Nur die vier bekannten Jobs, nur deren Logdatei, zeilenweise bereinigt
        # (app/errors.redact). Damit ist „fehlgeschlagen“ im GUI erklärbar,
        # ohne Pfade, Token oder Konfigurationsinhalte herauszugeben.
        if norm_path == "/api/v1/jobs":
            raw_lines = value("lines", "100")
            try:
                lines = int(raw_lines) if raw_lines is not None else 100
            except (TypeError, ValueError):
                raise ValueError("invalid_query")
            return self.data.jobs_status(lines=lines)

        if norm_path.startswith("/api/v1/jobs/") and norm_path.endswith("/log"):
            name = norm_path[len("/api/v1/jobs/") : -len("/log")]
            if name not in INTERVALS:
                return None
            raw_lines = value("lines", "200")
            try:
                lines = int(raw_lines) if raw_lines is not None else 200
            except (TypeError, ValueError):
                raise ValueError("invalid_query")
            return self.data.job_log(name, lines)

        if norm_path == "/api/v1/route/evaluate":
            # Sammelt alle Query-Parameter in ein dict (max 15 Felder)
            params = {k: v[0] if len(v) == 1 else v for k, v in query.items()}
            return self.data.route_evaluate(params)

        # --- B7: Alltags-Aggregat — eine Anfrage statt sechs Parallel-Polls ---
        if norm_path == "/api/v1/overview":
            params = {k: v[0] if len(v) == 1 else v for k, v in query.items()}
            # ``etag`` kommt aus dem Revalidierungs-Block oben; das
            # Antwort-Memo von ``overview`` ist damit je Datenstand gefüllt —
            # auch für Anfragen ohne If-None-Match.
            return self.data.overview(params, etag)

        # --- B4 M5/M7 neue Endpunkte ---
        if norm_path == "/api/v1/decide":
            params = {k: v[0] if len(v) == 1 else v for k, v in query.items()}
            return self.data.decide(params)

        if norm_path == "/api/v1/episodes":
            status = value("status")
            return self.data.episodes(status)

        # --- Labor: Prognose-Tagebuch (echte Settlements des Advice-Ledgers) ---
        if norm_path == "/api/v1/advice/diary":
            try:
                limit = int(value("limit") or 50)
            except ValueError:
                limit = 50
            return self.data.diary(limit=limit, outcome=value("outcome"))

        if norm_path == "/api/v1/fills":
            # A3/A6: Wallet-Verlauf (Liste) — JSON-Variante; CSV unter /fills.csv.
            return self.data.fills()

        # --- A4: Monats-/Jahresbilanz des Wallet-Ledgers (Bereich „Ich“) ---
        if norm_path == "/api/v1/fills/summary":
            return self.data.fills_summary()

        # --- A1: Fahrzeug-/Haushaltsprofile (ohne Login, serverseitig) ---
        if norm_path == "/api/v1/profiles":
            return self.data.profiles()

        if norm_path == "/api/v1/stats/summary":
            params = {k: v[0] if len(v) == 1 else v for k, v in query.items()}
            return self.data.stats_summary(params)

        if norm_path in ("/api/v1/day", "/api/day"):
            st_id = value("station") or value("station_id")
            day_str = value("day")
            if not st_id or not day_str:
                raise ValueError("invalid_query")
            return self.data.day_series(st_id, day_str)

        return None

    def do_GET(self):
        try:
            self.serve_get()
        except (BrokenPipeError, ConnectionError):
            pass

    def serve_get(self):
        # O24: GET/HEAD haben normalerweise keinen Body — falls doch einer
        # geschickt wird, muss er weg, sonst liegt er vor dem nächsten
        # Request derselben Keep-Alive-Verbindung.
        self._discard_body()
        url = urlsplit(self.path)
        # A6: CSV-Export der eigenen Tankbelege — eigene Antwortform, deshalb
        # vor dem generischen JSON-Pfad behandelt.
        if url.path == "/api/v1/fills.csv":
            # O39: Der CSV-Export trägt dieselben Belege wie /api/v1/fills —
            # derselbe Lese-Schutz, sonst wäre er die offene Hintertür.
            if not self._gate_read("/api/v1/fills.csv"):
                return
            self.csv(self.data.fills_csv(), "tankapp-fills.csv")
            return
        # --- Externer Worker: Binary-Download + Einrichtungsdatei ----------
        # Eigene Antwortformen (Redirect/Datei), deshalb vor dem JSON-Pfad.
        # Download ohne Token: Der Browser-Klick kann kein Bearer senden, und
        # das Binary ist öffentlich (GitHub-Release) — Schutz trägt das
        # Worker-Token an den API-Endpunkten, nicht die Auslieferung.
        if url.path in (
            "/api/lab/worker/download/windows",
            "/api/v1/lab/worker/download/windows",
            "/api/lab/worker/download/linux",
            "/api/v1/lab/worker/download/linux",
        ):
            platform = url.path.rsplit("/", 1)[-1]
            from .worker_registry import local_binary, worker_version_info

            local = local_binary(self.data.settings, platform)
            if local is not None:
                # Privates Binary **hinter** dem Read-Token (oder Ticket):
                # Es ist zwar kein Geheimnis wie das Token, gehört aber zur
                # Auslieferung an die eigenen Rechner. Öffentliche
                # GitHub-Assets (Redirect unten) bleiben offen.
                ticket = (parse_qs(url.query).get("ticket") or [""])[0]
                if not self._download_allowed(platform, ticket):
                    self.json(
                        {"error_code": "unauthorized"},
                        401,
                        extra_headers={"WWW-Authenticate": 'Bearer realm="tankapp"'},
                    )
                    return
                try:
                    size = local.stat().st_size
                    handle = open(local, "rb")
                except OSError:
                    self.json({"error_code": "not_found"}, 404)
                    return
                filename = (
                    "tankapp-worker.exe" if platform == "windows" else "tankapp-worker"
                )
                # Streamen statt ``read_bytes`` — die .exe wiegt zweistellige
                # MB und darf den NAS-Speicher nicht erst füllen (Review).
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{filename}"'
                )
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    try:
                        while True:
                            chunk = handle.read(1024 * 1024)
                            if not chunk:
                                break
                            self._write_body(chunk)
                    except (BrokenPipeError, ConnectionError, OSError):
                        pass
                    finally:
                        handle.close()
                else:
                    handle.close()
                return
            info = worker_version_info(self.data.settings)
            target = (
                info["download_url_windows"]
                if platform == "windows"
                else info["download_url_linux"]
            )
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if url.path in (
            "/api/lab/worker/config",
            "/api/v1/lab/worker/config",
        ):
            # Einrichtungsdatei mit Token: hinter dem Jobs-Gate **und** —
            # mit gesetztem Read-Token — hinter Bearer oder Ticket. Ohne
            # Read-Token bleibt das bisherige LAN-Modell (Besitzer holt sie
            # im eigenen Netz). Sie trägt das Geheimnis — ``no-store`` und
            # nur als Download, nie als JSON-Antwort im DOM.
            if not self._jobs_gate_open():
                self.json({"error_code": "not_found"}, 404)
                return
            config_ticket = (parse_qs(url.query).get("ticket") or [""])[0]
            if not self._download_allowed("config", config_ticket):
                self.json(
                    {"error_code": "unauthorized"},
                    401,
                    extra_headers={"WWW-Authenticate": 'Bearer realm="tankapp"'},
                )
                return
            from .worker_registry import worker_token, worker_version_info

            host = (self.headers.get("Host", "") if self.headers else "").strip()
            safe_host = (
                host
                if host and all(char.isalnum() or char in ".-:[]" for char in host)
                else ""
            )
            config = {
                "nas_url": f"http://{safe_host}" if safe_host else "",
                "token": worker_token(self.data.settings),
                "worker_version": worker_version_info(self.data.settings)[
                    "latest_version"
                ],
            }
            body = json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8")
            self._download_bytes(body, "tankapp-worker.json", "application/json")
            return
        if url.path.startswith("/api/") or url.path.startswith("/v1/"):
            try:
                payload = self.api(
                    url.path,
                    parse_qs(url.query, keep_blank_values=True, max_num_fields=15),
                )
                if payload is _ALREADY_ANSWERED:
                    # api() hat bereits geantwortet (304 Not Modified) —
                    # kein zweiter Body.
                    return
                self.json(
                    payload if payload is not None else {"error_code": "not_found"},
                    200 if payload is not None else 404,
                )
            except ValueError as exc:
                # Bekannte Fach-Codes (unknown_station, invalid_fuel, …)
                # passieren, alles andere bleibt pauschal invalid_query, damit
                # keine Interna (Flux-/Datei-Details) nach außen dringen.
                code = str(exc) or "invalid_query"
                if code in ("unknown_station", "unknown_city"):
                    self.json({"error_code": code}, 404)
                elif code in (
                    "invalid_query",
                    "invalid_fuel",
                    "invalid_liters",
                    "invalid_consumption",
                    "invalid_speed",
                    "invalid_when",
                    "invalid_value_of_time",
                    "invalid_mode",
                    "invalid_detour",
                    "invalid_latest_by",
                    "invalid_home",
                    "invalid_basis",
                    "invalid_tank",
                    "invalid_quantity_mode",
                    "reachable_quantile_not_released",
                    "invalid_profile_name",
                    "invalid_time_value_eur_h",
                    "invalid_speed_kmh",
                    "invalid_tank_capacity_l",
                ):
                    self.json({"error_code": code}, 400)
                else:
                    self.json({"error_code": "invalid_query"}, 400)
            except TypeError:
                self.json({"error_code": "invalid_query"}, 400)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
            return
        parts = unquote(url.path).replace("\\", "/").split("/")
        if any(part.startswith(".") for part in parts if part) or "\x00" in unquote(
            url.path
        ):
            self.send_error(404)
            return
        resolved = (self.data.settings.static / unquote(url.path).lstrip("/")).resolve()
        if not resolved.is_relative_to(self.data.settings.static.resolve()):
            self.send_error(404)
            return
        target = resolved / "index.html" if resolved.is_dir() else resolved
        accept_enc = self.headers.get("Accept-Encoding") if self.headers else None
        if (
            target.is_file()
            and target.suffix.lower()
            in (".js", ".mjs", ".css", ".html", ".svg", ".json")
            and accept_enc
            and "gzip" in accept_enc.lower()
            and not self.headers.get("Range")
        ):
            try:
                raw = target.read_bytes()
            except OSError:
                self.send_error(404)
                return
            if len(raw) >= GZIP_MIN_BYTES:
                with metrics.measure("gzip"):
                    body = _gzip_if_accepted(accept_enc, raw)
                ctype = self.guess_type(str(target))
                if ctype.startswith("text/") or ctype in (
                    "application/javascript",
                    "application/json",
                ):
                    ctype = f"{ctype}; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                if body is not raw:
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
                self.end_headers()
                if self.command != "HEAD":
                    self._write_body(body)
                return
        if self.command == "HEAD":
            super().do_HEAD()
        else:
            super().do_GET()

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        try:
            self.serve_post()
        except (BrokenPipeError, ConnectionError):
            pass

    def _gate_write(self) -> bool:
        """B5: Schreib-Budget für Ledger-Endpunkte; antwortet 429 bei Überschreitung.

        Zählt je Client-IP und rollender Minute. Antwort ohne Body-Lektüre:
        Seit O24 spricht der Handler HTTP/1.1 — deshalb wird die Verbindung
        nach der 429 beendet, sonst läge der ungelesene Request-Body vor dem
        nächsten Request derselben Verbindung.
        """
        if _write_budget_left(self.client_address[0]):
            return True
        self._end_keep_alive()
        content = json.dumps({"error_code": "write_rate_limited"}).encode()
        self.send_response(429)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Retry-After", str(_WRITE_RETRY_AFTER))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)
        return False

    def _gate_read(self, norm_path: str) -> bool:
        """O39: Lese-Schutz für den persönlichen Datenbestand; 401 ohne Secret.

        Ohne ``TANKAPP_READ_TOKEN`` passiert nichts — die App bleibt so offen
        wie bisher (LAN ohne Login). Mit gesetztem Secret antworten die
        Routen aus ``PERSONAL_READ_ROUTES`` nur noch mit
        ``Authorization: Bearer <Secret>``; derselbe Vergleich wie beim
        Uploader-Webhook (``hmac.compare_digest``, kein Timing-Seitenkanal).
        401 (nicht 403) mit ``WWW-Authenticate``, damit ein Client weiß, dass
        ein Secret fehlt und nicht etwa die Route.
        """
        expected = str(getattr(self.data.settings, "read_token", "") or "")
        if not expected or not _is_personal_read(norm_path):
            return True
        auth = self.headers.get("Authorization", "") if self.headers else ""
        if hmac.compare_digest(
            str(auth).encode("utf-8"), ("Bearer " + expected).encode("utf-8")
        ):
            return True
        self.json(
            {"error_code": "unauthorized"},
            401,
            extra_headers={"WWW-Authenticate": 'Bearer realm="tankapp"'},
        )
        return False

    def _handle_khpv_deescalate(self, payload):
        import datetime as _dt
        from pathlib import Path as _Path
        from zoneinfo import ZoneInfo as _ZoneInfo

        from . import khpv as khpv_mod

        if not isinstance(payload, dict):
            return self.json({"error_code": "bad_request"}, 400)
        confirm = str(payload.get("confirm") or "").strip()
        if confirm != "KHPV deeskalieren":
            return self.json({"error_code": "confirm_required"}, 400)
        target = (
            str(
                payload.get("target_mode")
                or payload.get("mode")
                or payload.get("action")
                or ""
            )
            .strip()
            .lower()
        )
        if target == "disable":
            target = "off"
        if target not in ("off", "observe"):
            return self.json({"error_code": "deescalation_only"}, 400)

        path = khpv_mod.resolve_config_path(settings=self.data.settings)
        try:
            cfg = khpv_mod.load_config(path=path)
        except Exception:
            cfg = khpv_mod.validate_config(khpv_mod._default_config())

        current = str(cfg.get("mode") or "off").strip().lower()
        order = {"off": 0, "observe": 1, "enforce": 2}
        if order.get(target, 99) >= order.get(current, 99):
            # no-op or attempted escalation
            return self.json(
                {
                    "error_code": "deescalation_only",
                    "detail": "Nur Deeskalation (enforce→observe, observe→off).",
                },
                400,
            )

        new_cfg = dict(cfg)
        new_cfg["mode"] = target
        new_cfg["updated_at"] = (
            _dt.datetime.now(_dt.timezone.utc)
            .astimezone(_ZoneInfo("Europe/Berlin"))
            .isoformat(timespec="seconds")
        )
        new_cfg["updated_by"] = "gui-deescalate"
        khpv_mod.save_config(new_cfg, path)

        # Audit (runtime/khpv-audit.jsonl)
        try:
            audit_path = _Path(path).parent / "khpv-audit.jsonl"
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            row = {
                "at": new_cfg["updated_at"],
                "actor": "gui-deescalate",
                "action": "deescalate",
                "from_mode": current,
                "to_mode": target,
            }
            with open(audit_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except Exception:
            pass

        effective = khpv_mod.load_config(settings=self.data.settings)
        return self.json(
            {
                "ok": True,
                "previous_mode": current,
                "mode": effective.get("mode"),
                "khpv": {
                    "mode": effective.get("mode"),
                    "active": khpv_mod.is_active(
                        effective, _dt.datetime.now(_ZoneInfo("Europe/Berlin"))
                    ),
                    "legal_status": effective.get("legal_status"),
                },
            }
        )

    def _serve_worker_post(self, norm_path):
        """Worker-POSTs (Heartbeat/Fortschritt/Pause/Import) — Auth zuerst.

        Reihenfolge je Endpunkt: Bearer prüfen (ohne Body!), dann Body
        mit Endpunkt-Limit lesen, erst dann Fachlogik. Der Heartbeat ist
        der einzige Weg für das Fleet-Token: Er schreibt ein Per-Worker-
        Credential in die Registry (nur Hash) und gibt es **einmal** in der
        Antwort zurück — danach kennt der NAS den Worker an seinem eigenen
        Secret, und eine geleakte Einrichtungsdatei kann keine fremde
        Identität mehr übernehmen (Review B1). Fortschritt/Pause-Import
        verlangen das gebundene Credential; die ``worker_id`` kommt aus
        ihm, nie aus dem Payload, und die Sitzungs-Token des Laufs reist
        im Feld ``assignment_token`` (oder Header) mit.
        """
        settings = self.data.settings
        is_heartbeat = norm_path.endswith("/worker/heartbeat")
        is_import = norm_path.endswith("/replay/import")
        if is_heartbeat:
            identity = self._worker_auth()
            if identity is None:
                return self._worker_reject(unread_body=True)
            payload = self._payload(limit=64 * 1024)
            if payload is None:
                return
            kind, derived_id = identity
            from .worker_registry import (
                candidate_worker_id,
                credential_hash,
                register_heartbeat,
                worker_has_credential,
                worker_version_info,
            )

            issued = None
            try:
                if kind == "worker":
                    payload["worker_id"] = derived_id
                    record = register_heartbeat(settings, payload)
                else:
                    candidate = candidate_worker_id(payload)
                    if not candidate:
                        raise ValueError("worker_identity_missing")
                    if worker_has_credential(settings, candidate):
                        # Bereits eingeschrieben: Das Fleet-Token allein
                        # genügt nicht mehr — eigenes Credential nötig.
                        return self._worker_reject()
                    issued = secrets.token_urlsafe(32)
                    payload["worker_id"] = candidate
                    record = register_heartbeat(
                        settings,
                        payload,
                        credential_hash_value=credential_hash(issued),
                    )
            except ValueError as exc:
                code = str(exc) or "invalid_query"
                status = 409 if code == "worker_identity_missing" else 400
                self.json({"error_code": code}, status)
                return
            from .replay_job import remote_pause_requested

            answer = {
                **record,
                "server_time": dt.datetime.now(dt.timezone.utc).isoformat(),
                "pause_requested": remote_pause_requested(
                    settings, record["worker_id"]
                ),
                "update": worker_version_info(settings, payload.get("worker_version")),
            }
            if issued:
                answer["worker_credential"] = issued
            self.json(answer, 200)
            return
        identity = self._worker_auth()
        if identity is None or identity[0] != "worker":
            return self._worker_reject(unread_body=True)
        worker_id = identity[1]
        # Limits je Endpunkt: Fortschritt klein, Pause-Ack trägt einen
        # Checkpoint (mehr Luft), Import das volle Ergebnis-Bundle.
        if is_import:
            limit = self.MAX_WORKER_BODY
        elif norm_path.endswith("/worker/pause-ack"):
            limit = 4 * 1024 * 1024
        else:
            limit = 256 * 1024
        payload = self._payload(limit=limit)
        if payload is None:
            return
        session_header = (
            self.headers.get("X-TankApp-Worker-Session", "") if self.headers else ""
        )
        session_id = str(payload.get("assignment_token") or session_header or "")
        try:
            if norm_path.endswith("/worker/progress"):
                from .replay_job import apply_worker_progress

                self.json(
                    apply_worker_progress(
                        settings, worker_id, payload, session_id=session_id
                    ),
                    200,
                )
                return
            if norm_path.endswith("/worker/pause-ack"):
                from .replay_job import worker_pause_ack

                self.json(
                    worker_pause_ack(
                        settings, worker_id, payload, session_id=session_id
                    ),
                    200,
                )
                return
            from .replay_job import import_worker_result

            self.json(
                import_worker_result(
                    settings, worker_id, payload, session_id=session_id
                ),
                200,
            )
            return
        except ValueError as exc:
            code = str(exc) or "invalid_query"
            if code == "store_locked":
                status = 503
            elif code == "assignment_mismatch":
                status = 403
            elif code in (
                "not_assigned",
                "job_mismatch",
                "job_not_remote",
                "job_not_running",
                "job_already_final",
                "worker_version_too_old",
            ):
                status = 409
            else:
                status = 400
            self.json({"error_code": code}, status)
            return
        except Exception:
            self.json({"error_code": "server_error"}, 503)
            return

    def serve_post(self):
        url = urlsplit(self.path)
        norm_path = url.path if url.path.startswith("/api/") else f"/api{url.path}"

        # O24: ein Leser für alle POST-Pfade — liest den Body immer, damit die
        # Keep-Alive-Verbindung sauber bleibt (Fehlercodes unverändert).
        # Worker-Ergebnisse sind die einzige Ausnahme beim Limit (s. o.).
        _worker_post = norm_path in (
            "/api/lab/worker/heartbeat",
            "/api/v1/lab/worker/heartbeat",
            "/api/lab/worker/progress",
            "/api/v1/lab/worker/progress",
            "/api/lab/worker/pause-ack",
            "/api/v1/lab/worker/pause-ack",
            "/api/lab/replay/import",
            "/api/v1/lab/replay/import",
        )
        if _worker_post:
            # Auth **vor** dem Body (Review B3): ``_serve_worker_post``
            # prüft zuerst das Bearer (Per-Worker-Credential oder Fleet-
            # Token nur für den ersten Heartbeat) und liest den Body erst
            # danach — mit Limit je Endpunkt statt pauschal 64 MB.
            return self._serve_worker_post(norm_path)
        payload = self._payload()
        if payload is None:
            return
        # --- A21-B5.7: read-only Ursachenlauf, kein Replay-Job ---------
        if norm_path in ("/api/lab/diagnose/causes", "/api/v1/lab/diagnose/causes"):
            if not self._gate_read(norm_path):
                return
            from .causal_diagnose import start_causal_diagnosis

            result = start_causal_diagnosis(self.data.settings)
            self.json(result, 202 if result.get("status") == "running" else 200)
            return

        # --- Externer Worker: Download-Ticket + Token-Rotation (GUI) ---
        if norm_path in (
            "/api/lab/worker/download-ticket",
            "/api/v1/lab/worker/download-ticket",
        ):
            if not self._gate_read(norm_path):
                return
            if not self._jobs_gate_open():
                self.json({"error_code": "not_found"}, 404)
                return
            kind = str(payload.get("kind") or "")
            if kind not in ("config", "windows", "linux"):
                self.json({"error_code": "invalid_query"}, 400)
                return
            try:
                ticket = self._mint_download_ticket(kind)
            except ValueError:
                self.json({"error_code": "server_error"}, 503)
                return
            self.json({"ticket": ticket, "expires_in": 600}, 200)
            return
        if norm_path in (
            "/api/lab/worker/rotate-token",
            "/api/v1/lab/worker/rotate-token",
        ):
            if not self._gate_read(norm_path):
                return
            if not self._jobs_gate_open():
                self.json({"error_code": "not_found"}, 404)
                return
            from .worker_registry import rotate_worker_token

            configured = bool(
                os.environ.get("TANKAPP_WORKER_TOKEN", "").strip()
                or str(getattr(self.data.settings, "worker_token", "") or "").strip()
            )
            try:
                new_token = rotate_worker_token(self.data.settings)
            except ValueError:
                self.json({"error_code": "server_error"}, 503)
                return
            self.json(
                {
                    "token": new_token,
                    "source": "configured" if configured else "file",
                },
                200,
            )
            return
        # --- KHPV: nur deeskalierender Moduswechsel (optional, token-geschützt) ---
        # Ohne TANKAPP_READ_TOKEN bleibt der Endpunkt aus (404).
        if norm_path == "/api/v1/system/khpv":
            expected = str(getattr(self.data.settings, "read_token", "") or "")
            if not expected:
                return self.json({"error_code": "not_found"}, 404)
            auth = self.headers.get("Authorization", "") if self.headers else ""
            if not hmac.compare_digest(
                str(auth).encode("utf-8"), ("Bearer " + expected).encode("utf-8")
            ):
                return self.json(
                    {"error_code": "unauthorized"},
                    401,
                    extra_headers={"WWW-Authenticate": 'Bearer realm="tankapp"'},
                )
            if not self._gate_write():
                return _ALREADY_ANSWERED
            return self._handle_khpv_deescalate(payload)

        # --- A21-B5.4: Historie nachrechnen (Labor-Knopf) --------------
        # ``POST /api/lab/replay`` mit ``{"from_date": "2026-07-01"}`` (oder
        # ``"2026-04-01"``) startet den Replay-Job asynchron. Fortschritt,
        # Log und Zustand laufen über dieselben Dateien wie die
        # Intervall-Jobs (``runtime/jobs/replay.*``), damit das Labor keinen
        # zweiten Statuskanal braucht.
        if norm_path in ("/api/lab/replay", "/api/v1/lab/replay"):
            scheduler = getattr(self.data, "scheduler", None)
            if (
                not getattr(self.data, "jobs_enabled", False)
                or not getattr(self.data.settings, "gui_job_start", True)
                or scheduler is None
            ):
                # Ohne Job-Betrieb existiert der Knopf nicht (dieselbe Regel
                # wie beim GUI-Startknopf): ein Replay braucht die
                # Modellkette, nicht nur den Lesepfad.
                self.json({"error_code": "not_found"}, 404)
                return
            from .replay_job import (
                REPLAY_FROM_DEFAULT,
                start_replay,
                validate_from_date,
            )

            raw_from = payload.get("from_date") or REPLAY_FROM_DEFAULT
            raw_to = payload.get("to_date")
            try:
                from_date = validate_from_date(raw_from)
                options = {
                    "from_date": from_date,
                    "to_date": str(raw_to).strip() if raw_to else None,
                }
                if payload.get("restart"):
                    # ``restart`` verwirft einen Pause-Checkpoint bewusst —
                    # ohne den Schalter bleibt ein pausierter Lauf stehen.
                    options["restart"] = True
                if payload.get("target_worker_id"):
                    # Remote: der Lauf geht an diesen Worker statt an den
                    # NAS-Thread (``None``/fehlend = lokal, wie bisher).
                    options["target_worker_id"] = str(
                        payload.get("target_worker_id")
                    ).strip()
                res = start_replay(self.data.settings, **options)
            except ValueError as exc:
                self.json({"error_code": "invalid_from_date", "detail": str(exc)}, 400)
                return
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            status = 202 if res.get("status") == "started" else 200
            if res.get("status") == "running":
                self.json({**res, "error_code": "job_already_running"}, 409)
                return
            if res.get("status") == "paused":
                # Ein pausierter Lauf wird nicht stillschweigend neu gestartet:
                # Erst „Fortsetzen“ (oder ein bewusster Neustart per API).
                self.json({**res, "error_code": "job_paused"}, 409)
                return
            if res.get("status") == "interrupted":
                # Unterbrochen mit Checkpoint heißt ebenfalls „Fortsetzen“ —
                # ein stiller Neustart würde den gespeicherten Stand verwerfen.
                self.json({**res, "error_code": "job_interrupted"}, 409)
                return
            if res.get("status") in ("worker_offline", "worker_unknown"):
                self.json({**res, "error_code": res["status"]}, 409)
                return
            self.json(res, status)
            return

        # --- A21-B5.5: Replay pausieren und fortsetzen ------------------
        # Zwei schmale Kommandos auf denselben Job-Zustand. Beide sind
        # idempotent: Pause auf einem bereits pausierten Lauf ist kein
        # Fehler, sondern derselbe Zustand; Fortsetzen ohne Checkpoint sagt
        # ehrlich „nichts fortzusetzen“ statt einen leeren Lauf zu starten.
        if norm_path in (
            "/api/lab/replay/pause",
            "/api/v1/lab/replay/pause",
            "/api/lab/replay/resume",
            "/api/v1/lab/replay/resume",
        ):
            scheduler = getattr(self.data, "scheduler", None)
            if (
                not getattr(self.data, "jobs_enabled", False)
                or not getattr(self.data.settings, "gui_job_start", True)
                or scheduler is None
            ):
                self.json({"error_code": "not_found"}, 404)
                return
            if norm_path.endswith("/pause"):
                from .replay_job import request_pause

                res = request_pause(self.data.settings)
                if res.get("status") == "not_running":
                    self.json({**res, "error_code": "not_running"}, 409)
                    return
                self.json(res, 200)
                return
            from .replay_job import resume_replay

            res = resume_replay(self.data.settings)
            if res.get("status") == "running":
                self.json({**res, "error_code": "job_already_running"}, 409)
                return
            if res.get("status") == "nothing_to_resume":
                self.json({**res, "error_code": "nothing_to_resume"}, 409)
                return
            self.json(res, 202)
            return

        # --- Startknopf im GUI: POST /api/v1/jobs/{job}/run (B6) ---
        # Bewusst ohne Token: der Knopf wirkt nur im selben NAS-Webauftritt,
        # und nur wenn der Dienst überhaupt Jobs fährt (--jobs). Der Body wird
        # ignoriert — der Ablauf entscheidet, nicht der Aufrufer. Wer den
        # Knopf abschalten will: TANKAPP_GUI_JOB_START=0.
        if norm_path == "/api/v1/jobs/run":
            name = str(payload.get("job") or "models").strip()
            scheduler = getattr(self.data, "scheduler", None)
            if (
                not getattr(self.data, "jobs_enabled", False)
                or not getattr(self.data.settings, "gui_job_start", True)
                or scheduler is None
            ):
                self.json({"error_code": "not_found"}, 404)
                return
            if name not in INTERVALS:
                self.json({"error_code": "invalid_query"}, 400)
                return
            res = scheduler.manual(name)
            if res.get("status") == "running":
                self.json({**res, "error_code": "job_already_running"}, 409)
                return
            if res.get("status") == "debounced":
                self.json({**res, "error_code": "debounced"}, 429)
                return
            self.json(res, 200)
            return

        if norm_path.startswith("/api/v1/jobs/") and norm_path.endswith("/run"):
            name = norm_path[len("/api/v1/jobs/") : -len("/run")]
            scheduler = getattr(self.data, "scheduler", None)
            if (
                name not in INTERVALS
                or scheduler is None
                or not getattr(self.data, "jobs_enabled", False)
                or not getattr(self.data.settings, "gui_job_start", True)
            ):
                # Ohne Job-Betrieb (oder abgeschaltet) existiert der Knopf
                # nicht — dieselbe Regel wie beim Webhook-Endpunkt.
                self.json({"error_code": "not_found"}, 404)
                return
            res = scheduler.manual(name)
            if res.get("status") == "running":
                self.json({**res, "error_code": "job_already_running"}, 409)
                return
            self.json(res, 200)
            return

        if norm_path == "/api/v1/collector/heartbeat":
            allowed = {
                "timestamp",
                "last_poll",
                "city",
                "open_count",
                "total_count",
                "tmpfs_used_mb",
                "tmpfs_total_mb",
                "oldest_file_age_days",
                "poll_interval_s",
            }
            cleaned = {k: payload[k] for k in allowed if k in payload}
            # timestamp may arrive as "timestamp" or "last_poll"; normalize to
            # "timestamp" so the response and the stored file always have it.
            ts_raw = cleaned.get("timestamp") or cleaned.get("last_poll")
            if not isinstance(ts_raw, str) or not ts_raw:
                ts_raw = dt.datetime.now(dt.timezone.utc).isoformat()
            cleaned["timestamp"] = ts_raw
            try:
                from polling_plan import atomic_json

                out_path = self.data.settings.runtime / "collector/heartbeat.json"
                out_path.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(out_path, cleaned)
                self.json({"status": "ok", "received_at": cleaned["timestamp"]}, 200)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
            return

        # --- Issue 50: Uploader-Webhook — Trigger nach sicherem InfluxDB-Write ---
        if norm_path == "/api/v1/jobs/trigger":
            expected = getattr(self.data.settings, "webhook_token", "")
            scheduler = getattr(self.data, "scheduler", None)
            endpoint_live = (
                bool(expected)
                and scheduler is not None
                and bool(getattr(self.data, "jobs_enabled", False))
            )
            if not endpoint_live:
                # Ohne Secret/Job-Betrieb existiert der Endpoint bewusst nicht.
                self.json({"error_code": "not_found"}, 404)
                return
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, "Bearer " + expected):
                self.json({"error_code": "unauthorized"}, 403)
                return
            job = payload.get("job")
            raw_watermark = payload.get("watermark")
            if job not in TRIGGERABLE_JOBS:
                self.json({"error_code": "invalid_query"}, 400)
                return
            watermark = None
            if raw_watermark is not None:
                try:
                    watermark = int(raw_watermark)
                except (TypeError, ValueError):
                    self.json({"error_code": "invalid_query"}, 400)
                    return
            self.json(scheduler.request(job, watermark), 200)
            return

        # --- B4 Intent Endpoint: POST /api/v1/episodes/{id}/intent ---
        if norm_path.startswith("/api/v1/episodes/") and norm_path.endswith("/intent"):
            parts = norm_path.split("/")
            # /api/v1/episodes/<id>/intent => parts = ['', 'api', 'v1', 'episodes', '<id>', 'intent']
            if len(parts) == 6:
                if not self._gate_write():
                    return
                episode_id = parts[4]
                intent = payload.get("intent")
                if not intent or intent not in (
                    "wait",
                    "navigate",
                    "refuel_now",
                    "dismiss",
                    "none",
                ):
                    self.json({"error_code": "invalid_query"}, 400)
                    return
                try:
                    res = self.data.set_intent(episode_id, intent)
                    if (
                        isinstance(res, dict)
                        and res.get("error_code") == "episode_not_found"
                    ):
                        self.json(res, 404)
                    else:
                        self.json(res, 200)
                except Exception:
                    self.json({"error_code": "server_error"}, 503)
                return

        # --- B4 Fills Endpoint: POST /api/v1/fills ---
        if norm_path == "/api/v1/fills":
            # Idempotenz anhand einer bekannten ID darf keinen Beleg als
            # Lesebypass zurückgeben. Auch neue Belege folgen dem gleichen
            # Vertrag, sobald ein Read-Token aktiviert ist.
            if not self._gate_read(norm_path):
                return
            if not self._gate_write():
                return
            try:
                res = self.data.record_fill(payload)
                self.json(res, _fill_status(res))
            except Exception:
                self.json({"error_code": "server_error"}, 503)
            return

        # --- B4 Outcome Alias: POST /api/v1/recommendations/{id}/outcome ---
        if norm_path.startswith("/api/v1/recommendations/") and norm_path.endswith(
            "/outcome"
        ):
            # A21-B1.3: Der Alias ruft record_fill() auf — dieselbe
            # Idempotenz-Rückgabe mit Vollbeleg wie POST /fills. Der
            # Read-Guard geht **jedem** Store-Zugriff voran (auch Fehler- und
            # Retry-Pfade): Ohne ihn liefert eine bekannte Beleg-ID ohne
            # Token 200 + vollständigen Beleg.
            if not self._gate_read(norm_path):
                return
            if not self._gate_write():
                return
            try:
                res = self.data.record_fill(payload)
                self.json(res, _fill_status(res))
            except Exception:
                self.json({"error_code": "server_error"}, 503)
            return

        # --- A1: Profil anlegen / aktivieren ---
        if norm_path == "/api/v1/profiles":
            if not self._gate_write():
                return
            try:
                res = self.data.create_profile(payload)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            self.json(res, _profile_status(res))
            return

        # A1: „Kein Profil mehr aktiv“ — Body {"active": null}; bewusst
        # vor dem {id}/activate-Muster, sonst würde „activate“ als ID gelesen.
        if norm_path == "/api/v1/profiles/activate":
            if not self._gate_write():
                return
            try:
                res = self.data.activate_profile(None)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            self.json(res, 200)
            return

        if norm_path.startswith("/api/v1/profiles/") and norm_path.endswith(
            "/activate"
        ):
            if not self._gate_write():
                return
            profile_id = norm_path[len("/api/v1/profiles/") : -len("/activate")]
            if not profile_id or "/" in profile_id:
                self.json({"error_code": "invalid_query"}, 400)
                return
            try:
                res = self.data.activate_profile(profile_id)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            self.json(res, _profile_status(res))
            return

        # Unknown POST -> 501 to keep read-only contract. JSON statt HTML
        # (Prüfstand §1.5: „Alle Endpunkte liefern error_code“).
        self.json({"error_code": "not_implemented"}, 501)

    def do_PUT(self):
        try:
            self.serve_put()
        except (BrokenPipeError, ConnectionError):
            pass

    def serve_put(self):
        url = urlsplit(self.path)
        norm_path = url.path if url.path.startswith("/api/") else f"/api{url.path}"
        # --- A1: Profil aktualisieren (partiell) ---
        if norm_path.startswith("/api/v1/profiles/") and not norm_path.endswith(
            "/activate"
        ):
            profile_id = norm_path[len("/api/v1/profiles/") :].strip("/")
            if not profile_id or "/" in profile_id:
                self.json({"error_code": "invalid_query"}, 400)
                return
            if not self._gate_write():
                return
            payload = self._payload()
            if payload is None:
                return
            try:
                res = self.data.update_profile(profile_id, payload)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            self.json(res, _profile_status(res))
            return
        self._discard_body()  # O24: 501 antwortet, ohne den Body zu brauchen
        self.json({"error_code": "not_implemented"}, 501)

    def do_DELETE(self):
        try:
            self.serve_delete()
        except (BrokenPipeError, ConnectionError):
            pass

    def serve_delete(self):
        # O24: DELETE trägt selten einen Body — wenn doch, verwerfen.
        self._discard_body()
        url = urlsplit(self.path)
        norm_path = url.path if url.path.startswith("/api/") else f"/api{url.path}"
        # A1: Profil löschen — war es aktiv, ist danach keins aktiv.
        if norm_path.startswith("/api/v1/profiles/"):
            profile_id = norm_path[len("/api/v1/profiles/") :].strip("/")
            if not profile_id or "/" in profile_id:
                self.json({"error_code": "invalid_query"}, 400)
                return
            if not self._gate_write():
                return
            try:
                res = self.data.delete_profile(profile_id)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            if not isinstance(res, dict):
                self.json({"error_code": "server_error"}, 503)
                return
            self.json(res, _profile_status(res))
            return
        # A3: Beleg-Storno — DELETE /api/v1/fills/{id} setzt voided statt zu löschen.
        if norm_path.startswith("/api/v1/fills/"):
            fill_id = norm_path[len("/api/v1/fills/") :].strip("/")
            if not fill_id or "/" in fill_id:
                self.json({"error_code": "invalid_query"}, 400)
                return
            # A21-B1.3: void_fill() ist idempotent und antwortet mit dem
            # (stornierten) Vollbeleg — dieselbe Lese-Fläche wie GET. Ohne
            # Token darf weder ein Beleg erscheinen noch das Storno ziehen.
            if not self._gate_read(norm_path):
                return
            if not self._gate_write():
                return
            try:
                res = self.data.void_fill(fill_id)
            except Exception:
                self.json({"error_code": "server_error"}, 503)
                return
            if not isinstance(res, dict):
                self.json({"error_code": "server_error"}, 503)
                return
            code = res.get("error_code")
            if code == "fill_not_found":
                self.json(res, 404)
            elif code:
                # Store zu groß o. ä. — kein stiller Erfolg.
                self.json(res, 503)
            else:
                self.json(res, 200)
            return
        self.json({"error_code": "not_implemented"}, 501)

    def do_PATCH(self):
        # O24: PATCH ist nicht implementiert, der Body wird trotzdem
        # gelesen/verworfen — sonst bleibt er in der Verbindung stehen.
        try:
            self._discard_body()
            self.json({"error_code": "not_implemented"}, 501)
        except (BrokenPipeError, ConnectionError):
            pass


def make_server(settings, host="0.0.0.0", port=1355, data=None):
    data = data or LiveData(settings)
    return ThreadingHTTPServer((host, port), functools.partial(Handler, data=data))


def serve(settings, host="0.0.0.0", port=1355, jobs=False):
    if not (settings.static / "index.html").is_file():
        raise ValueError(
            "GUI-Build fehlt. NAS: tankapp.py nas-up; Entwicklung: npm --prefix web run build."
        )
    from .progress import reclaim_orphaned_running

    reclaim_orphaned_running(settings, "replay")
    scheduler = Scheduler(settings)
    live = LiveData(settings)
    live.jobs_enabled = jobs
    live.job_errors = scheduler.errors
    live.scheduler = scheduler
    # Stations-Cache (e10/e5/diesel) im Hintergrund erwärmen: Der erste
    # GUI-Request nach dem Neustart zahlt keinen InfluxDB-Read mehr
    # (Stale-While-Revalidate, app/data.py).
    live.prewarm()
    server = make_server(settings, host, port, live)
    # B4: Alarm-Zustellung läuft nebenher — nur wenn TANKAPP_NTFY_URL gesetzt
    # ist, ohne Effekt auf Anfragen, Jobs oder den Shutdown.
    notifier = None
    if settings.notify_url:
        from .notify import Notifier
        from .version import VERSION

        notifier = Notifier(
            settings,
            lambda: live.health().get("alarms") or [],
            version=VERSION,
        )
    context = (
        collector_lock(settings.runtime / "scheduler", label="NAS-Jobs")
        if jobs
        else None
    )
    if context:
        context.__enter__()
    try:
        if jobs:
            scheduler.start()
        if notifier is not None:
            notifier.start()
        print(
            f"TankApp GUI/API auf {host}:{server.server_port}; Hintergrundjobs {'an' if jobs else 'aus'}.",
            flush=True,
        )

        def stop(_signum, frame):
            threading.Thread(target=server.shutdown, daemon=True).start()

        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
        server.serve_forever(poll_interval=0.2)
    finally:
        if notifier is not None:
            notifier.stop()
        scheduler.stop()
        server.server_close()
        if context:
            context.__exit__(None, None, None)
