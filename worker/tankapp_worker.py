"""TankApp-Rechen-Worker — ein Programm, kein Repo auf dem Client.

Der Worker ist das Gegenstück zu ``app/worker_registry.py`` /
``app/replay_job.py`` (Remote-Teil): Er läuft auf einem PC im Heimnetz
(Windows-``.exe`` oder Linux-Binary, per PyInstaller aus dieser einen Datei
gebaut), meldet sich beim NAS („Hallo, ich bin frei, N Kerne“), holt sich ein
Replay-Bundle (Rohpreise + Konfiguration + ggf. Pause-Checkpoint), rechnet
die Tage in einem **temporären** Ordner mit der gebündelten Engine und lädt
Evidenz + Checkpoint als ein geprüftes Ergebnis-Bundle zurück.

``python tankapp_worker.py --help`` zeigt alle Schalter; ohne Konfiguration
und mit Terminal fragt das Programm NAS-URL und Token interaktiv ab und
speichert sie in ``tankapp-worker.json`` neben der .exe (Doppelklick auf
Windows). Es gibt keinen persistenten Datenbestand auf dem Client — der
temporäre Arbeitsordner wird nach jedem Job gelöscht.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import multiprocessing
import os
import signal
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

if not getattr(sys, "frozen", False):
    # Entwicklungsstart direkt aus dem Repo (``python worker/tankapp_worker.py``):
    # ``app``/``engine`` liegen im Elternordner, ``polling_plan`` in data-tools.
    # Eingefroren (PyInstaller) sind alle Module bereits im Bundle.
    _here = Path(__file__).resolve().parent
    for _candidate in (_here.parent, _here.parent / "data-tools"):
        if _candidate.is_dir() and str(_candidate) not in sys.path:
            sys.path.insert(0, str(_candidate))

WORKER_VERSION = "0.94.0"
CONFIG_NAME = "tankapp-worker.json"
HEARTBEAT_SECONDS = 10
POLL_SECONDS = 5


def log(message: str) -> None:
    print(message, flush=True)


# --- Konfiguration ---------------------------------------------------------------


def base_dir() -> Path:
    """Ordner der .exe (eingefroren) bzw. dieses Skripts (Entwicklung)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def default_config_path() -> Path:
    return base_dir() / CONFIG_NAME


@dataclasses.dataclass
class WorkerConfig:
    nas_url: str = ""
    token: str = ""
    worker_id: str = ""
    heartbeat_seconds: int = HEARTBEAT_SECONDS
    auto_update: bool = False


def save_config(path: Path, config: WorkerConfig) -> None:
    """Config atomar schreiben (Token darin — Rechte 0600, wo das OS es kann)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dataclasses.asdict(config)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def load_config(
    path: Path,
    *,
    nas_url: str | None = None,
    token: str | None = None,
    interactive: bool = True,
    input_fn: Callable[[str], str] = input,
    output: Callable[[str], None] = log,
) -> tuple[WorkerConfig, bool]:
    """Config lesen; fehlende Werte interaktiv erfragen (Ersteinrichtung).

    Rückgabe ``(config, created)`` — ``created`` sagt der Aufrufer, ob er das
    Fenster nach dem Beenden offen halten soll (Doppelklick-Freundlichkeit).
    Flags schlagen die Datei; die Datei schlägt die Rückfrage.
    """
    config = WorkerConfig()
    created = False
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            config = WorkerConfig(
                nas_url=str(raw.get("nas_url") or ""),
                token=str(raw.get("token") or ""),
                worker_id=str(raw.get("worker_id") or ""),
                heartbeat_seconds=int(
                    raw.get("heartbeat_seconds") or HEARTBEAT_SECONDS
                ),
                auto_update=bool(raw.get("auto_update", False)),
            )
    except (OSError, ValueError, TypeError):
        created = True
    if nas_url:
        config.nas_url = nas_url.rstrip("/")
    if token:
        config.token = token
    if not config.worker_id:
        config.worker_id = uuid.uuid4().hex[:16]
        created = True
    if not config.nas_url or not config.token:
        if not interactive:
            missing = [
                name for name in ("nas_url", "token") if not getattr(config, name)
            ]
            raise ValueError("config_missing:" + ",".join(missing))
        output("TankApp-Worker einrichten (einmalig):")
        output("  NAS-URL und Token stehen in der TankApp-GUI unter")
        output("  „Historie nachrechnen“ → „Einrichtungsdatei laden“")
        output("  (dort liegt die tankapp-worker.json schon fertig).")
        if not config.nas_url:
            config.nas_url = (
                input_fn("NAS-URL (z. B. http://192.168.1.10:1355): ")
                .strip()
                .rstrip("/")
            )
        if not config.token:
            config.token = input_fn("Worker-Token: ").strip()
        created = True
    if created:
        save_config(path, config)
        if created and interactive:
            output(f"Einrichtung gespeichert: {path}")
    return config, created


# --- HTTP-Client -------------------------------------------------------------------


class WorkerUnavailable(RuntimeError):
    """NAS nicht erreichbar (Netz/Timeout) — der Worker wartet und versucht es erneut."""


class WorkerApiError(RuntimeError):
    def __init__(self, status: int, payload: Any) -> None:
        self.status = status
        self.payload = payload
        code = payload.get("error_code") if isinstance(payload, dict) else None
        super().__init__(f"API {status} ({code or 'unbekannt'})")


class HttpClient:
    """Minimaler JSON-Client (nur Standardbibliothek — kein pip auf dem Client)."""

    def __init__(
        self,
        nas_url: str,
        token: str,
        *,
        timeout: float = 30.0,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self.base = nas_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[int, Any]:
        url = self.base + path
        data = None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
                status = int(getattr(response, "status", 200) or 200)
        except urllib.error.HTTPError as error:
            raw = error.read() if hasattr(error, "read") else b""
            status = int(error.code)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise WorkerUnavailable(str(exc)[:200]) from exc
        if not raw:
            return status, None
        try:
            return status, json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return status, None

    def call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        status, payload = self.request(method, path, body, timeout=timeout)
        if status >= 400:
            raise WorkerApiError(status, payload)
        return payload

    # Fach-Endpunkte (Namen wie im NAS-Vertrag) ---------------------------------
    def heartbeat(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.call("POST", "/api/lab/worker/heartbeat", payload) or {}

    def version(self) -> dict[str, Any]:
        query = urllib.parse.urlencode({"version": WORKER_VERSION})
        return self.call("GET", f"/api/lab/worker/version?{query}") or {}

    def poll(self, worker_id: str) -> dict[str, Any] | None:
        query = urllib.parse.urlencode({"worker_id": worker_id})
        payload = self.call("GET", f"/api/lab/worker/poll?{query}") or {}
        return payload.get("job") if isinstance(payload, dict) else None

    def bundle(self, job_id: str, worker_id: str) -> dict[str, Any]:
        query = urllib.parse.urlencode({"job_id": job_id, "worker_id": worker_id})
        # Der NAS-Export kann dauern (Influx) — großzügiges Timeout.
        return self.call("GET", f"/api/lab/replay/bundle?{query}", timeout=600) or {}

    def progress(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.call("POST", "/api/lab/worker/progress", payload) or {}

    def pause_ack(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.call("POST", "/api/lab/worker/pause-ack", payload) or {}

    def import_result(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.call("POST", "/api/lab/replay/import", payload, timeout=300) or {}


# --- Maschinenfakten ---------------------------------------------------------------


def os_name() -> str:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform


def recommended_workers(cpu_count: int | None = None) -> int:
    """Alle Kerne bis auf zwei — wie die NAS-Anzeige (eine Regel, zwei Orte)."""
    count = cpu_count or os.cpu_count() or 1
    return max(1, int(count) - 2)


def version_tuple(value: Any) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(value or "").split("."):
        digits = ""
        for char in chunk:
            if char.isdigit():
                digits += char
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def version_is_newer(candidate: Any, current: Any) -> bool:
    left, right = version_tuple(candidate), version_tuple(current)
    width = max(len(left), len(right))
    left += (0,) * (width - len(left))
    right += (0,) * (width - len(right))
    return left > right


def heartbeat_payload(
    config: WorkerConfig,
    *,
    status: str = "idle",
    active_job_id: str | None = None,
) -> dict[str, Any]:
    cpu = os.cpu_count() or 1
    return {
        "worker_id": config.worker_id,
        "hostname": socket.gethostname(),
        "os": os_name(),
        "cpu_count": cpu,
        "recommended_workers": recommended_workers(cpu),
        "status": status,
        "active_job_id": active_job_id,
        "worker_version": WORKER_VERSION,
    }


# --- Fortschritt + Heartbeat ---------------------------------------------------------


class RemoteProgress:
    """``JobProgress``-Form für den NAS: drucken **und** an den NAS melden.

    ``run_replay_job`` kennt nur diese Oberfläche (``phase/step/note/finish/
    suspend``). Jeder Schritt wird gedruckt; an den NAS geht er gedrosselt
    (höchstens alle zwei Sekunden) — Fortschritt ist Anzeige, kein
    Nachrichtenstrom. Die Antwort des NAS trägt das Pause-Flag.
    """

    def __init__(
        self,
        client: HttpClient,
        config: WorkerConfig,
        job_id: str,
        pause_event: threading.Event,
        *,
        output: Callable[[str], None] = log,
    ) -> None:
        self.client = client
        self.config = config
        self.job_id = job_id
        self.pause_event = pause_event
        self.output = output
        self.done = 0
        self.total = 0
        self.cursor: str | None = None
        self.phase_key = "replay_simulate"
        self.started = time.monotonic()
        self._last_post = 0.0

    def _eta(self) -> float | None:
        if not self.total or not self.done or self.done >= self.total:
            return None
        per_day = (time.monotonic() - self.started) / max(1, self.done)
        return round(per_day * (self.total - self.done), 1)

    def _post(self, *, force: bool = False, log_line: str = "") -> None:
        now = time.monotonic()
        if not force and now - self._last_post < 2.0:
            return
        self._last_post = now
        try:
            answer = self.client.progress(
                {
                    "worker_id": self.config.worker_id,
                    "job_id": self.job_id,
                    "done": self.done,
                    "total": self.total,
                    "cursor": self.cursor,
                    "current_date": self.cursor,
                    "phase": self.phase_key,
                    "eta_s": self._eta(),
                    "log_line": log_line,
                }
            )
        except (WorkerUnavailable, WorkerApiError) as exc:
            self.output(f"[Hinweis] Fortschritt nicht gemeldet: {exc}")
            return
        if isinstance(answer, dict) and answer.get("pause_requested"):
            self.pause_event.set()

    def phase(
        self,
        phase: str,
        total: int | None = None,
        message: str = "",
        *,
        completed: int = 0,
    ) -> None:
        self.phase_key = phase
        if total is not None:
            self.total = int(total)
        if completed:
            self.done = int(completed)
        self.output(f"[Job] {message or phase}")
        self._post(force=True)

    def step(self, index: int | None = None, label: str = "") -> None:
        if index is not None:
            self.done = int(index)
        else:
            self.done += 1
        if label:
            # „Tag 14/86 · 2026-10-01“ → Cursor aus der Zeile ziehen.
            tail = label.rsplit("·", 1)[-1].strip()
            if len(tail) == 10 and tail[4] == "-":
                self.cursor = tail
            self.output(f"[Job] {label} …")
        self._post(log_line=label)

    def note(self, message: str, *, sticky: bool = True) -> None:
        self.output(f"[Job] {message}")
        self._post(log_line=message)

    def finish(self, state: str = "success", message: str = "") -> None:
        self.output(f"[Job] beendet ({state}) {message}".rstrip())
        self._post(force=True, log_line=message)

    def suspend(self, state: str = "paused", message: str = "") -> None:
        self.output(f"[Pause] {message or state}")
        self._post(force=True, log_line=message)


class HeartbeatThread(threading.Thread):
    """Alle ``heartbeat_seconds`` ein Lebenszeichen — auch während eines Jobs.

    Läuft neben der Rechnung: Er erkennt den Pause-Wunsch des NAS (Flag in
    der Heartbeat-Antwort) und hält die Registry frisch, damit die GUI den
    Worker nicht für offline hält, während er Tag für Tag rechnet.
    """

    def __init__(
        self,
        client: HttpClient,
        config: WorkerConfig,
        pause_event: threading.Event,
        *,
        job_ref: dict[str, Any] | None = None,
        output: Callable[[str], None] = log,
    ) -> None:
        super().__init__(name="tankapp-worker-heartbeat", daemon=True)
        self.client = client
        self.config = config
        self.pause_event = pause_event
        self.job_ref = job_ref if job_ref is not None else {}
        self.output = output
        self.stop_event = threading.Event()
        self._was_down = False

    def stop(self) -> None:
        self.stop_event.set()

    def beat_once(self) -> dict[str, Any]:
        active = self.job_ref.get("active_job_id")
        payload = heartbeat_payload(
            self.config,
            status="busy" if active else "idle",
            active_job_id=active,
        )
        answer = self.client.heartbeat(payload)
        if self._was_down:
            self._was_down = False
            self.output("[Verbunden] NAS wieder erreichbar")
        if isinstance(answer, dict) and answer.get("pause_requested"):
            if not self.pause_event.is_set():
                self.output(
                    "[Pause] NAS bittet um Pause — halte am Tages-Checkpoint an"
                )
            self.pause_event.set()
        return answer

    def run(self) -> None:
        while not self.stop_event.wait(self.config.heartbeat_seconds):
            try:
                self.beat_once()
            except (WorkerUnavailable, WorkerApiError) as exc:
                if not self._was_down:
                    self.output(
                        f"[Warten] NAS nicht erreichbar ({exc}) — neuer Versuch folgt"
                    )
                self._was_down = True


# --- Bundle-Prüfung --------------------------------------------------------------------


def verify_bundle(bundle: dict[str, Any]) -> None:
    """Integrität des Bundles nachrechnen — bei Abweichung kein Rechnen.

    Der Hash bindet Manifest-Kern (Fenster, Plan-Key, Engine-Stand, Config)
    und den Datensatz aneinander. Ein vertauschter oder beschädigter
    Transport wird hier sichtbar, nicht erst als falsche Evidenz auf dem NAS.
    """
    from app.replay_job import bundle_hash, dataset_hash

    manifest = bundle.get("manifest") or {}
    records = (bundle.get("dataset") or {}).get("records") or []
    digest = dataset_hash(records)
    if digest != manifest.get("dataset_hash"):
        raise ValueError("bundle_dataset_hash_mismatch")
    core = {
        key: manifest.get(key)
        for key in (
            "schema_version",
            "job_id",
            "run_id",
            "plan_key",
            "from_date",
            "to_date",
            "fuel",
            "decision_hours",
            "engine_hash",
            "config",
        )
    }
    if bundle_hash(core, digest) != manifest.get("bundle_hash"):
        raise ValueError("bundle_hash_mismatch")


def local_engine_hash() -> str:
    from app.worker_registry import engine_hash

    return engine_hash()


# --- Ein Job -----------------------------------------------------------------------------


def _json_safe(payload: Any) -> Any:
    return json.loads(json.dumps(payload, ensure_ascii=False, default=str))


def run_job(
    client: HttpClient,
    config: WorkerConfig,
    assignment: dict[str, Any],
    bundle: dict[str, Any],
    pause_event: threading.Event,
    *,
    job_ref: dict[str, Any] | None = None,
    output: Callable[[str], None] = log,
) -> dict[str, Any]:
    """Einen zugewiesenen Job rechnen; Ergebnis als Bundle an den NAS liefern.

    Arbeitet ausschließlich in einem temporären Ordner (``TemporaryDirectory``):
    Daten und Archivkopien des Folds landen dort, der Store des Scratch-Laufs
    liefert am Ende die Evidenz-Zeilen. Lokal geschrieben wird nur die
    Config neben der .exe — sonst nichts.
    """
    import pandas as pd

    from app.config import Settings, engine_config
    from app.feedback import load_store
    from app.replay_job import (
        read_checkpoint,
        result_hash,
        replay_schema_hash,
        run_replay_job,
    )

    manifest = bundle.get("manifest") or {}
    job = bundle.get("job") or {}
    job_id = str(assignment.get("job_id") or manifest.get("job_id") or "")
    plan_key = str(manifest.get("plan_key") or assignment.get("plan_key") or "")
    bundle_digest = str(manifest.get("bundle_hash") or "")
    from_date = str(job.get("from_date") or manifest.get("from_date") or "")
    to_date = str(job.get("to_date") or manifest.get("to_date") or "")
    fuel = str(job.get("fuel") or manifest.get("fuel") or "e10")
    output(f"[Job] {from_date} .. {to_date} · {fuel.upper()} · Plan {plan_key[:8]}")
    cfg_bundle = bundle.get("config") or {}
    records = (bundle.get("dataset") or {}).get("records") or []
    dataset = pd.DataFrame(records)
    if dataset.empty:
        # Wichtig: ein leeres Bundle ist ein (ehrlich) leerer Datensatz —
        # niemals ``None``, sonst wollte ``run_replay_job`` selbst aus
        # InfluxDB exportieren, was es auf dem Client nicht gibt.
        dataset = pd.DataFrame(columns=["timestamp", "station_id", "price"])
    else:
        dataset["timestamp"] = pd.to_datetime(
            dataset["timestamp"], utc=True, errors="coerce"
        )
        dataset["price"] = pd.to_numeric(dataset["price"], errors="coerce")
        dataset = dataset.dropna(subset=["timestamp", "station_id"])
    progress = RemoteProgress(client, config, job_id, pause_event, output=output)
    with tempfile.TemporaryDirectory(prefix="tankapp-worker-") as tmp:
        root = Path(tmp)
        polling_path = root / "polling.json"
        polling_path.write_text(
            json.dumps(bundle.get("polling") or {"sets": {}}, ensure_ascii=False),
            encoding="utf-8",
        )
        settings = Settings(
            data=root / "data",
            archive=root / "archive",
            polling=polling_path,
            influx_env=root / "influx.env",
            netrc=root / "netrc",
            decision_hour=int(cfg_bundle.get("decision_hour", 12)),
            price_law_local=str(cfg_bundle.get("price_law_local") or ""),
            law_floor=bool(cfg_bundle.get("law_floor", True)),
            regimes=tuple(cfg_bundle.get("regimes") or ()),
            city_subdivs=dict(cfg_bundle.get("city_subdivs") or {}),
            model_days=int(cfg_bundle.get("model_days", 120)),
            model_kind=str(cfg_bundle.get("model_kind") or "profile_ar2"),
            day_pair=bool(cfg_bundle.get("day_pair", True)),
            shared_draws=bool(cfg_bundle.get("shared_draws", True)),
            backtest_cache=bool(cfg_bundle.get("backtest_cache", True)),
            calibration=bool(cfg_bundle.get("calibration", True)),
            model_workers=1,
        )
        result = run_replay_job(
            settings,
            from_date=from_date,
            to_date=to_date or None,
            dataset=dataset,
            progress=progress,
            fuel=fuel,
            calibrate=False,  # Kalibrierung bleibt NAS-Arbeit (nach dem Import)
            cfg=engine_config(settings),
            pause_check=pause_event.is_set,
            checkpoint=bundle.get("checkpoint"),
            on_checkpoint=lambda info: progress.step(
                int(info.get("done") or 0),
                label=f"Tag {info.get('done')}/{info.get('total')} · {info.get('cursor') or ''}",
            ),
            n_workers=recommended_workers(),
        )
        entries: list[dict[str, Any]] = []
        try:
            store = load_store(settings)
            entries = list((store.get("replay") or {}).get("settlements") or [])
        except Exception:
            entries = []
        checkpoint = (
            read_checkpoint(settings) if result.get("status") == "paused" else None
        )
    status_map = {"ok": "ok", "paused": "paused"}
    status = status_map.get(str(result.get("status") or ""), "failed")
    summary_keys = (
        "status",
        "detail",
        "error_code",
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
        "folds_ok",
        "folds_failed",
        "errors",
        "actions",
        "skip_reasons",
        "decline_reasons",
        "evidence_written",
        "evidence_skipped",
        "degraded",
    )
    summary = {key: result.get(key) for key in summary_keys if key in result}
    summary["status"] = status
    for key in (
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
    ):
        if result.get(key) is not None:
            summary[key] = result.get(key)
    entries = _json_safe(entries)
    summary = _json_safe(summary)
    checkpoint = _json_safe(checkpoint) if checkpoint else None
    payload = {
        "worker_id": config.worker_id,
        "job_id": job_id,
        "plan_key": plan_key,
        "bundle_hash": bundle_digest,
        "schema_hash": replay_schema_hash(),
        "status": status,
        "entries": entries,
        "summary": summary,
        "checkpoint": checkpoint,
    }
    payload["result_hash"] = result_hash(
        entries,
        summary,
        checkpoint,
        job_id=job_id,
        plan_key=plan_key,
        bundle_digest=bundle_digest,
    )
    answer = client.import_result(payload)
    if status == "paused":
        output(
            f"[Pause] Stand bei {result.get('cursor') or '—'} an den NAS übergeben "
            f"({len(entries)} Zeilen) — mit Strg+C oder Fenster schließen beenden, "
            "weiterrechnen nach „Fortsetzen“ im Labor"
        )
    elif status == "ok":
        output(
            f"[Fertig] Ergebnis an den NAS übergeben · {answer.get('written', len(entries))} neue Zeilen"
        )
    else:
        output(
            f"[Fehler] Lauf fehlgeschlagen — NAS weiß Bescheid ({result.get('detail') or result.get('error_code') or 'unbekannt'})"
        )
    return {"status": status, "answer": answer, "result": result}


# --- Selbst-Aktualisierung --------------------------------------------------------------


def attempt_self_update(version_info: dict[str, Any]) -> bool:
    """Neuere .exe/Binary laden, Prüfsumme vergleichen, austauschen, neu starten.

    Nur eingefroren (echte .exe/Binary) und nur mit Prüfsumme aus dem
    token-geschützten Version-Endpunkt: Ohne Hash wird nichts ersetzt —
    ein Update ohne Integritätsanker läuft nicht. Der Tausch lässt die alte
    Datei als ``.old`` liegen (Windows sperrt die laufende .exe).
    """
    if not getattr(sys, "frozen", False):
        return False
    platform_name = os_name()
    url = version_info.get(
        "download_url_windows" if platform_name == "windows" else "download_url_linux"
    )
    expected = version_info.get(
        "sha256_windows" if platform_name == "windows" else "sha256_linux"
    )
    if not url or not expected:
        log(
            "[Update] Keine Prüfsumme bekannt — kein automatisches Ersetzen (bitte aus der GUI neu laden)."
        )
        return False
    exe = Path(sys.executable).resolve()
    tmp = exe.with_name(exe.name + ".new")
    try:
        digest = hashlib.sha256()
        with (
            urllib.request.urlopen(url, timeout=300) as response,
            open(tmp, "wb") as handle,
        ):
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                handle.write(chunk)
        if digest.hexdigest().lower() != str(expected).lower():
            log("[Update] Prüfsumme stimmt nicht — Download verworfen.")
            tmp.unlink(missing_ok=True)
            return False
        try:
            os.chmod(tmp, 0o755)
        except OSError:
            pass
        if platform_name == "windows":
            old = exe.with_name(exe.name + ".old")
            os.replace(exe, old)
            os.replace(tmp, exe)
        else:
            os.replace(tmp, exe)
        import subprocess

        subprocess.Popen([str(exe), *sys.argv[1:]])
        log("[Update] Neue Version gestartet — dieser Prozess endet jetzt.")
        return True
    except (OSError, urllib.error.URLError) as exc:
        log(
            f"[Update] Aktualisierung fehlgeschlagen ({exc}) — alte Version läuft weiter."
        )
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


# --- Hauptschleife -----------------------------------------------------------------------


def check_version(client: HttpClient, config: WorkerConfig) -> dict[str, Any]:
    info = client.version()
    if info.get("too_old"):
        log(
            f"[Update] Worker {WORKER_VERSION} ist zu alt (mindestens "
            f"{info.get('min_worker_version')}) — bitte die neue Version aus der "
            "TankApp-GUI laden und neu starten."
        )
        raise SystemExit(2)
    if info.get("update_available"):
        log(
            f"[Update] Version {info.get('latest_version')} ist verfügbar "
            f"(hier: {WORKER_VERSION})."
        )
        if config.auto_update and attempt_self_update(info):
            raise SystemExit(0)
    return info


def initial_heartbeat(
    client: HttpClient,
    config: WorkerConfig,
    pause_event: threading.Event,
    stop_event: threading.Event,
) -> dict[str, Any]:
    """Bis zur ersten Verbindung warten (NAS startet evtl. gerade)."""
    while not stop_event.is_set():
        try:
            answer = client.heartbeat(heartbeat_payload(config))
            log(
                f"[Verbunden] NAS erreichbar · Bereit "
                f"({recommended_workers()} Kerne) · {socket.gethostname()}"
            )
            if isinstance(answer, dict) and answer.get("pause_requested"):
                pause_event.set()
            return answer
        except WorkerUnavailable:
            log("[Warten] NAS nicht erreichbar — neuer Versuch in 5 s (Strg+C beendet)")
            stop_event.wait(5)
        except WorkerApiError as exc:
            if exc.status == 401:
                log(
                    "[Fehler] Token abgelehnt (401) — Token in der GUI-Einrichtungsdatei prüfen."
                )
                raise SystemExit(2) from exc
            log(f"[Warten] NAS fehlerhaft ({exc}) — neuer Versuch in 5 s")
            stop_event.wait(5)
    raise SystemExit(130)


def _report_failed(
    client: HttpClient,
    config: WorkerConfig,
    job_id: str,
    manifest: dict[str, Any],
    detail: str,
    *,
    error_code: str = "worker_failed",
    output: Callable[[str], None] = log,
) -> None:
    """Dem NAS einen ehrlichen Fehlschlag melden (best effort).

    Ohne diese Meldung bliebe der Lauf „zugewiesen“ stehen, bis der NAS ihn
    per Offline-Zeit als unterbrochen verbucht — mit ihr endet er sofort und
    sichtbar in der GUI. Schlägt auch die Meldung fehl (NAS weg), bleibt
    es bei der Offline-Regel des NAS.
    """
    from app.replay_job import result_hash, replay_schema_hash

    summary = {"status": "failed", "error_code": error_code, "detail": detail[:400]}
    payload = {
        "worker_id": config.worker_id,
        "job_id": job_id,
        "plan_key": str(manifest.get("plan_key") or ""),
        "bundle_hash": str(manifest.get("bundle_hash") or ""),
        "schema_hash": replay_schema_hash(),
        "status": "failed",
        "entries": [],
        "summary": summary,
        "checkpoint": None,
    }
    payload["result_hash"] = result_hash(
        [],
        summary,
        None,
        job_id=job_id,
        plan_key=payload["plan_key"],
        bundle_digest=payload["bundle_hash"],
    )
    try:
        client.import_result(payload)
    except (WorkerUnavailable, WorkerApiError) as exc:
        output(f"[Fehler] Fehlmeldung nicht übermittelt: {exc}")


def process_assignment(
    client: HttpClient,
    config: WorkerConfig,
    assignment: dict[str, Any],
    pause_event: threading.Event,
    job_ref: dict[str, Any],
    *,
    output: Callable[[str], None] = log,
) -> str:
    """Bundle holen, prüfen, rechnen. Rückgabe: ``done`` | ``updated`` | ``failed`` | ``retry``."""
    job_id = str(assignment.get("job_id") or "")
    job_ref["active_job_id"] = job_id
    try:
        output(
            f"[Job] Zugewiesen {assignment.get('from_date')} .. {assignment.get('to_date')} — Bundle laden …"
        )
        try:
            bundle = client.bundle(job_id, config.worker_id)
        except WorkerUnavailable as exc:
            output(f"[Warten] Bundle nicht erreichbar ({exc}) — neuer Versuch folgt")
            return "retry"
        except WorkerApiError as exc:
            output(f"[Fehler] Bundle abgelehnt ({exc})")
            return "retry"
        manifest = bundle.get("manifest") or {}
        try:
            verify_bundle(bundle)
        except ValueError as exc:
            output(
                f"[Fehler] Bundle ungültig ({exc}) — nicht gerechnet, NAS wird informiert."
            )
            _report_failed(
                client,
                config,
                job_id,
                manifest,
                f"Bundle-Integrität verletzt: {exc}",
                output=output,
            )
            return "failed"
        engine_local = local_engine_hash()
        if manifest.get("engine_hash") and manifest["engine_hash"] != engine_local:
            output(
                f"[Update] Engine-Stand alt (Bundle {str(manifest['engine_hash'])[:8]}, "
                f"hier {engine_local[:8]}) — versuche Aktualisierung …"
            )
            try:
                info = client.version()
            except (WorkerUnavailable, WorkerApiError):
                info = {}
            if config.auto_update and attempt_self_update(info):
                return "updated"
            # Ohne Update kein Rechnen mit fremder Engine: ehrlich als
            # fehlgeschlagen melden statt still Evidenz eines alten Vertrags
            # in den neuen Plan zu mischen.
            _report_failed(
                client,
                config,
                job_id,
                manifest,
                "Engine-Stand des Workers veraltet — bitte aus der GUI neu laden.",
                error_code="engine_outdated",
                output=output,
            )
            return "failed"
        try:
            run_job(
                client,
                config,
                assignment,
                bundle,
                pause_event,
                job_ref=job_ref,
                output=output,
            )
        except Exception as exc:  # ein kaputter Lauf darf den Worker nicht umwerfen
            output(f"[Fehler] Lauf abgestürzt: {type(exc).__name__}: {exc}")
            _report_failed(
                client,
                config,
                job_id,
                manifest,
                f"{type(exc).__name__}: {exc}"[:400],
                output=output,
            )
            return "failed"
        return "done"
    finally:
        job_ref["active_job_id"] = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tankapp-worker",
        description="TankApp-Rechen-Worker: meldet sich beim NAS, rechnet Replay-Tage, liefert Evidenz zurück.",
    )
    parser.add_argument(
        "--nas-url", default=None, help="NAS-Basis-URL, z. B. http://192.168.1.10:1355"
    )
    parser.add_argument(
        "--token", default=None, help="Worker-Token (aus der GUI-Einrichtungsdatei)"
    )
    parser.add_argument(
        "--config",
        default=None,
        help=f"Config-Datei (Standard: {CONFIG_NAME} neben dem Programm)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Einmal pollen (und ggf. einen Job rechnen), dann beenden",
    )
    parser.add_argument(
        "--auto-update",
        action="store_true",
        help="Neuere Version mit Prüfsumme automatisch laden und neu starten",
    )
    parser.add_argument(
        "--version", action="store_true", help="Nur eigene Version zeigen"
    )
    args = parser.parse_args(argv)
    if args.version:
        print(f"tankapp-worker {WORKER_VERSION}")
        return 0
    config_path = Path(args.config) if args.config else default_config_path()
    interactive = sys.stdin.isatty() if hasattr(sys.stdin, "isatty") else False
    try:
        config, created = load_config(
            config_path,
            nas_url=args.nas_url,
            token=args.token,
            interactive=interactive,
        )
    except ValueError as exc:
        log(f"[Fehler] Einrichtung unvollständig ({exc}).")
        log(
            "Bitte mit --nas-url/--token starten oder die Einrichtungsdatei aus der GUI danebenlegen."
        )
        return 2
    if args.auto_update:
        config.auto_update = True
    client = HttpClient(config.nas_url, config.token)
    pause_event = threading.Event()
    stop_event = threading.Event()
    job_ref: dict[str, Any] = {}

    def _interrupt(_signum: int, _frame: Any) -> None:
        # Erstes Strg+C/SIGTERM: kooperativ pausieren (der Tag wird fertig,
        # der Stand geht an den NAS). Zweites Signal: hart raus.
        if pause_event.is_set():
            raise KeyboardInterrupt
        pause_event.set()
        log(
            "[Pause] Wunsch notiert — haltiere am nächsten Tages-Checkpoint (erneutes Strg+C beendet sofort)"
        )

    try:
        previous_int = signal.signal(signal.SIGINT, _interrupt)
        previous_term = signal.signal(signal.SIGTERM, _interrupt)
    except ValueError:  # nicht im Haupt-Thread (z. B. eingebettet/testweise)
        previous_int = previous_term = None
    heartbeat_thread: HeartbeatThread | None = None
    try:
        try:
            check_version(client, config)
        except WorkerUnavailable as exc:
            # NAS startet evtl. gerade — ``initial_heartbeat`` wartet geduldig;
            # der Version-Check läuft danach noch einmal.
            log(f"[Warten] NAS noch nicht erreichbar ({exc})")
        initial_heartbeat(client, config, pause_event, stop_event)
        try:
            check_version(client, config)
        except WorkerUnavailable:
            pass
        heartbeat_thread = HeartbeatThread(client, config, pause_event, job_ref=job_ref)
        heartbeat_thread.start()
        while not stop_event.is_set():
            try:
                assignment = client.poll(config.worker_id)
            except WorkerUnavailable:
                stop_event.wait(POLL_SECONDS)
                continue
            except WorkerApiError as exc:
                if exc.status == 401:
                    log(
                        "[Fehler] Token abgelehnt (401) — bitte Token prüfen und neu starten."
                    )
                    return 2
                log(f"[Warten] Poll fehlgeschlagen ({exc}) — neuer Versuch folgt")
                stop_event.wait(POLL_SECONDS)
                continue
            if not assignment:
                if args.once:
                    log("[Bereit] Kein Job zugeteilt.")
                    return 0
                stop_event.wait(POLL_SECONDS)
                continue
            if assignment.get("pause_requested"):
                pause_event.set()
            outcome = process_assignment(
                client, config, assignment, pause_event, job_ref
            )
            pause_event.clear()
            if outcome == "updated":
                return 0
            if args.once:
                return 0
            if outcome in ("failed", "retry"):
                # Nicht sofort wieder denselben Job ziehen (Bundle-Aufbau auf
                # dem NAS ist teuer) — kurz durchatmen, dann normal weiter.
                stop_event.wait(10)
    except KeyboardInterrupt:
        log(
            "[Beendet] — ein laufender Tag wurde ggf. nicht übernommen; der NAS-Stand bleibt ehrlich."
        )
        return 130
    except SystemExit:
        raise
    finally:
        stop_event.set()
        if heartbeat_thread is not None:
            heartbeat_thread.stop()
        try:
            if previous_int is not None:
                signal.signal(signal.SIGINT, previous_int)
            if previous_term is not None:
                signal.signal(signal.SIGTERM, previous_term)
        except ValueError:
            pass
        if created and getattr(sys, "frozen", False) and sys.platform.startswith("win"):
            try:
                input("Enter zum Schließen …")
            except EOFError:
                pass
    return 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
