"""Fortschritts-Protokoll der NAS-Jobs (Konzept §8.2 Nr. 8 System-Status).

Ein Modell-Lauf dauert je nach Datenbestand viele Minuten (Export, Archiv,
Bootstrap, je Station Fit + Backtest, Selektion, Publikation). Ein
``state: running`` in ``runtime/jobs/models.json`` sagt „läuft“, aber nicht
**wo** es gerade hängt. Deshalb schreibt jeder Job eine zweite, kleine Datei:

    runtime/jobs/<job>.progress.json

Inhalt (klein, atomar geschrieben, keine Zugangsdaten):

    {
      "job": "models", "state": "running",
      "phase": "fit", "phase_label": "Modelle fitten",
      "step": 7, "total": 22, "label": "Frankfurt – Aral Hauptstr.",
      "pct": 31.8, "started_at": "...", "updated_at": "...",
      "elapsed_s": 421.5, "eta_s": 902.0, "message": "..."
    }

Zwei Abnehmer:

1. **Mensch am Terminal**: ``journalctl -u tankapp -f`` bzw.
   ``docker compose -p tankapp-web logs -f app`` — jede Phase und jeder Schritt erscheint
   als eine Zeile (Phase/Schritt/Dauer).
2. **GUI/API**: ``GET /api/v1/health`` liefert je laufendem Job den Block
   ``progress``; der System-Tab zeigt Phase, Schritt x/y, Balken und
   Restschätzung.

Die Datei ist bewusst ein **Status**, kein Log: sie enthält nur den letzten
Stand. Wer die Historie braucht, liest das Journal.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import sys
import threading
import uuid
from typing import Any

from polling_plan import atomic_json

UTC = dt.timezone.utc

# Phasen des Modell-Jobs (Reihenfolge wie in app/refresh.py).
PHASE_LABELS = {
    "start": "Start",
    "export": "InfluxDB-Export",
    "coverage": "Live-Abdeckung prüfen",
    "archive": "Archiv aufbereiten",
    "gapfill": "Polling-Lücken schließen",
    "bootstrap": "Bootstrap & Trainingsdaten",
    "fit": "Modelle fitten + Backtest",
    "selection": "Selektion (δ̂)",
    "publish": "Veröffentlichen",
    "sync": "Archiv-Sync",
    "settle": "Empfehlungen abrechnen",
    # A21-B5.4: Replay-Job (historische Tage nachrechnen + Kalibrierung).
    "replay_export": "Historie exportieren",
    "replay_simulate": "Tage simulieren",
    "replay_store": "Evidenz schreiben",
    "calibration": "Kalibrierung bauen",
    "settle_load": "Daten laden",
    "settle_match": "Empfehlungen abgleichen",
    "settle_calibrate": "Kalibrierungskurve berechnen",
    "done": "Fertig",
}

# Startgewicht je Phase des Modell-Jobs. Der lange Fit-Block bekommt 60 % des
# Balkens (35–95 %) statt wie bisher nur 10 % (85–95 %). ``gapfill`` fehlte
# vorher ganz und sprang deshalb von 35 % auf 0 %. Die zusätzliche monotone
# Untergrenze in JobProgress schützt auch optionale/wiederholte Phasen.
# Nur für den Balken, nicht für Aussagen über Restlaufzeiten.
PHASE_WEIGHTS = {
    "start": 0.0,
    "export": 0.0,
    "coverage": 0.10,
    "archive": 0.15,
    "gapfill": 0.25,
    "bootstrap": 0.30,
    "fit": 0.35,
    "selection": 0.95,
    "publish": 0.99,
    "done": 1.0,
}

JOB_PHASE_SCHEDULES: dict[str, tuple[dict[str, float], list[str]]] = {
    "settlement": (
        {
            "start": 0.0,
            "settle_load": 0.10,
            "settle_match": 0.40,
            "settle": 0.40,
            "settle_calibrate": 0.75,
            "done": 1.0,
        },
        ["start", "settle_load", "settle_match", "settle_calibrate", "done"],
    ),
    "archive": (
        {"start": 0.0, "sync": 0.15, "done": 1.0},
        ["start", "sync", "done"],
    ),
    "selection": (
        {"start": 0.0, "selection": 0.10, "publish": 0.90, "done": 1.0},
        ["start", "selection", "publish", "done"],
    ),
    # A21-B5.4: Der Replay-Job arbeitet die Tage seriell ab; der Löwenanteil
    # des Balkens gehört der Simulation, Kalibrierung und Ablage sind kurz.
    "replay": (
        {
            "start": 0.0,
            "replay_export": 0.05,
            "replay_simulate": 0.10,
            "replay_store": 0.95,
            "calibration": 0.97,
            "done": 1.0,
        },
        [
            "start",
            "replay_export",
            "replay_simulate",
            "replay_store",
            "calibration",
            "done",
        ],
    ),
}

# Ohne Lebenszeichen gilt ein Job nach dieser Zeit als abgebrochen
# (z. B. hart beendeter Container) — die GUI zeigt dann keinen Fortschritt
# mehr statt eine Geister-Anzeige zu konservieren.
STALE_SECONDS = 6 * 3600

# Zustände, in denen noch ein Schreiber erwartet wird. ``pausing`` gehört
# dazu: Ein Lauf, der am nächsten Tages-Checkpoint anhalten soll, rechnet
# gerade weiter — er ist nicht beendet. Stirbt der Prozess in dieser Phase,
# gilt derselbe Aufräumweg wie bei ``running`` (sonst bliebe der Labor-Knopf
# dauerhaft auf „pausiert nach aktuellem Schritt …“ stehen).
LIVE_STATES = ("running", "pausing")

# Persistierter ``running``-Stand ohne lebenden Prozess (Container-Recreate):
# der Start-Knopf im Labor muss sofort wieder frei sein, nicht erst nach
# STALE_SECONDS.
INTERRUPTED_BY_RESTART = (
    "Lauf durch Server-Neustart unterbrochen — kann neu gestartet werden"
)


def _now() -> dt.datetime:
    return dt.datetime.now(UTC)


def _pct(weight_done: float) -> float:
    return round(min(100.0, max(0.0, weight_done * 100.0)), 1)


class JobProgress:
    """Schreibt den Fortschritt eines Jobs (atomar, ein Status pro Zeitpunkt)."""

    def __init__(self, settings, job: str, verbose: bool = True) -> None:
        self.settings = settings
        self.job = job
        self.verbose = verbose
        self.path = settings.runtime / "jobs" / f"{job}.progress.json"
        self.started = _now()
        self.phase_key = "start"
        self.phase_label = PHASE_LABELS["start"]
        self.step_index = 0
        self.total = 0
        self.label = ""
        self.message = ""
        self.state = "running"
        self.done = False
        self._weight_floor = 0.0

    # -- setzen -----------------------------------------------------------
    def phase(
        self,
        phase: str,
        total: int | None = None,
        message: str = "",
        *,
        completed: int = 0,
    ) -> None:
        """Neue Phase; ``total`` = erwartete Schritte dieser Phase.

        ``completed`` übernimmt einen phasenübergreifenden Zähler beim
        erneuten Eintritt (mehrere Kraftstoffe). Ohne Schrittzahl werden alte
        Werte bewusst gelöscht — sonst erbte z. B. ``gapfill`` den Export-
        Zähler und zeigte einen sachlich falschen Prozentwert.
        """
        self.phase_key = phase
        self.phase_label = PHASE_LABELS.get(phase, phase)
        self.total = int(total) if total is not None else 0
        self.step_index = max(0, int(completed)) if self.total else 0
        if message:
            self.message = message
        self._emit(f"Phase {self.phase_label}")

    def step(self, index: int | None = None, label: str = "") -> None:
        """Ein Arbeitsschritt ist fertig (oder läuft, wenn index vorgegeben)."""
        if index is not None:
            self.step_index = int(index)
        else:
            self.step_index += 1
        if label:
            self.label = label
        self._emit(None)

    def retotal(self, total: int) -> None:
        """Gesamtzahl der Schritte nachziehen, ohne den Zähler zurückzusetzen.

        Fällt eine Station in Phase A aus, entfallen ihre Folgeaufgaben (+3 d,
        +7 d, Backtest). Bliebe die Gesamtzahl bei der Vorschätzung, endet der
        Lauf bei „77/80“ und sieht aus, als habe der Zähler drei Aufgaben
        verschluckt. Der Zähler darf dabei nie kleiner werden als der schon
        erreichte Stand — der Balken soll nicht zurückspringen.
        """
        self.total = max(int(total), self.step_index)
        self._emit(f"Gesamtzahl auf {self.total} Schritte korrigiert")

    def note(self, message: str, *, sticky: bool = True) -> None:
        """Freitext (z. B. Zwischenergebnisse, Trefferzahlen).

        ``sticky=True`` (Default) setzt die Meldung als bleibenden Status —
        sinnvoll für Zwischensummen, die bis zur nächsten Phase gelten.
        ``sticky=False`` schreibt **nur eine Log-Zeile**: für die Ursache
        eines einzelnen Fehlers, die nicht an jedem folgenden Schritt hängen
        soll (0.25.1).
        """
        if sticky:
            self.message = message
        self._emit(message)

    def finish(self, state: str = "success", message: str = "") -> None:
        self.state = state
        self.done = True
        self.phase_key = "done"
        self.phase_label = PHASE_LABELS["done"]
        if message:
            self.message = message
        self._emit(f"beendet: {state}")

    def suspend(self, state: str = "paused", message: str = "") -> None:
        """Lauf hält am Checkpoint an — Fortschritt bleibt sichtbar.

        Anders als :meth:`finish` setzt ``suspend`` **kein** ``done``: Ein
        pausierter Lauf ist nicht beendet, sein Balken und der zuletzt
        gerechnete Tag sollen im Labor sichtbar bleiben und nach einem
        Frontend-Reload wieder auftauchen. Erst ``finish`` schließt ab.
        """
        self.state = state
        if message:
            self.message = message
        self._emit(f"angehalten: {state}")

    # -- schreiben ---------------------------------------------------------
    def payload(self) -> dict[str, Any]:
        now = _now()
        elapsed = (now - self.started).total_seconds()
        weights, order = _job_schedule(self.job)
        base = weights.get(self.phase_key, 0.0)
        nxt = weights.get(_next_phase_for(self.phase_key, order), base)
        if self.total > 0 and self.step_index > 0:
            frac = min(1.0, max(0.0, self.step_index / self.total))
            weight = base + (nxt - base) * frac
        else:
            weight = base
        # Optionale Phasen (Archiv) und mehrere Kraftstoffe dürfen den Balken
        # nie zurücksetzen. Die Untergrenze wird nach jedem Emit fortgeschrieben.
        weight = max(self._weight_floor, weight)
        eta = None
        if self.total and 0 < self.step_index < self.total:
            per_step = elapsed / max(1, self._steps_done())
            remaining = self.total - self.step_index
            if math.isfinite(per_step):
                eta = round(per_step * remaining, 0)
        return {
            "job": self.job,
            "state": self.state,
            "phase": self.phase_key,
            "phase_label": self.phase_label,
            "step": self.step_index,
            "total": self.total,
            "label": self.label,
            "pct": _pct(weight),
            "started_at": self.started.isoformat(),
            "updated_at": now.isoformat(),
            "elapsed_s": round(elapsed, 1),
            "eta_s": eta,
            "message": self.message,
            "done": self.done,
            "pid": os.getpid(),
        }

    def _steps_done(self) -> int:
        """Fortschritt über alle Phasen hinweg (für die ETA-Schätzung)."""
        return max(1, self.step_index)

    def _emit(self, text: str | None) -> None:
        payload = self.payload()
        self._weight_floor = max(self._weight_floor, payload["pct"] / 100.0)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(self.path, payload)
        except OSError:
            return  # Fortschritt ist Komfort, kein Grund einen Lauf zu brechen
        parts = [f"{self.job}: [{payload['pct']:.0f} %] {self.phase_label}"]
        if self.total:
            parts.append(f"{self.step_index}/{self.total}")
        if self.label:
            parts.append(f"– {self.label}")
        if text:
            parts.append(f"– {text}")
        if self.message and not (text and self.message in text):
            parts.append(f"– {self.message}")
        parts.append(f"({payload['elapsed_s'] / 60:.1f} min)")
        line = " ".join(parts)
        stamp = payload["updated_at"].replace("+00:00", "Z")
        append_log(
            self.path.with_suffix("").with_name(f"{self.job}.log"),
            f"{stamp} {line}",
        )
        if self.verbose:
            print(line, flush=True)


def append_log(path, line: str, max_lines: int = 500) -> None:
    """Hängt eine Zeile an das Job-Log an (älteste Zeilen fallen heraus).

    Dasselbe wie ``docker logs``/``journalctl``, nur ohne Docker und ssh:
    ``cat data/runtime/jobs/models.log``. Kein Rotieren nach Größe — 500
    Zeilen sind wenige kB, und der letzte Lauf interessiert am meisten.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = (
            path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        )
    except OSError:
        return
    existing.append(line)
    if len(existing) > max_lines:
        existing = existing[-max_lines:]
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text("\n".join(existing) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _job_schedule(job: str) -> tuple[dict[str, float], list[str]]:
    if job in JOB_PHASE_SCHEDULES:
        return JOB_PHASE_SCHEDULES[job]
    return (
        PHASE_WEIGHTS,
        [
            "start",
            "export",
            "coverage",
            "archive",
            "gapfill",
            "bootstrap",
            "fit",
            "selection",
            "publish",
            "done",
        ],
    )


def _next_phase_for(phase: str, order: list[str]) -> str:
    if phase == "settle" and "settle_calibrate" in order:
        return "settle_calibrate"
    if phase not in order:
        return phase
    index = order.index(phase)
    return order[index + 1] if index + 1 < len(order) else "done"


def process_is_alive(pid: Any) -> bool:
    """True, wenn ``pid`` noch ein existierender Prozess ist.

    ``os.kill(pid, 0)`` signalisiert nicht, prüft nur die Existenz. Fehlt die
    PID oder ist sie nicht positiv, gilt der Prozess als tot — ein
    ``running``-Stand ohne Schreiber ist ein Geist.
    """
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _inproc_job_alive(job: str) -> bool:
    """Läuft der Job als Thread in *diesem* Prozess?"""
    name = f"tankapp-{job}"
    if any(t.name == name and t.is_alive() for t in threading.enumerate()):
        return True
    if job == "replay":
        mod = sys.modules.get("app.replay_job")
        flag = getattr(mod, "_REPLAY_ACTIVE", None) if mod is not None else None
        if flag is not None and flag.is_set():
            return True
    return False


def job_writer_is_live(
    state: dict[str, Any],
    job: str,
    *,
    thread_alive: bool = False,
) -> bool:
    """True, wenn der ``running``-Stand noch einen Schreiber hat.

    Replay läuft als Thread im Server, nicht als eigener Prozess. Nach einem
    Container-Recreate bekommt Python oft dieselbe kleine PID (mit
    ``init: true`` typisch PID 2). ``os.kill(pid, 0)`` allein würde den
    Geist dann als lebendig missverstehen. Deshalb:

    * ein aktiver Thread / das In-Prozess-Flag zählt immer;
    * eine **fremde**, noch lebende PID (Worker sieht den Server) zählt;
    * dieselbe PID wie dieser Prozess ohne Thread ist ein Neustart.
    """
    if thread_alive or _inproc_job_alive(job):
        return True
    pid = state.get("pid")
    if not process_is_alive(pid):
        return False
    try:
        return int(pid) != os.getpid()
    except (TypeError, ValueError):
        return False


def _read_job_dict(path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def reclaim_orphaned_running(
    settings,
    job: str,
    *,
    thread_alive: bool = False,
    detail: str = INTERRUPTED_BY_RESTART,
) -> dict[str, Any]:
    """``running``/``pausing`` ohne lebenden Prozess → ``interrupted``.

    Wird beim Start von Server/Worker und beim Lesen des Job-Status
    aufgerufen. Ein aktiver Thread (``thread_alive``) oder eine noch
    existierende **fremde** ``pid`` lässt den Stand unberührt. ``pausing``
    zählt mit: Wer am Checkpoint anhalten *will*, rechnet noch — ein toter
    Schreiber in dieser Phase ist genauso ein Geist wie ein toter
    ``running``-Stand.
    """
    jobs_dir = settings.runtime / "jobs"
    path = jobs_dir / f"{job}.json"
    current = _read_job_dict(path)
    if current.get("state") not in LIVE_STATES:
        return current
    if job_writer_is_live(current, job, thread_alive=thread_alive):
        return current
    now = _now()
    now_iso = now.isoformat()
    runs = list(current.get("runs") or [])
    runs.append(
        {
            "run_id": uuid.uuid4().hex[:12],
            "status": "interrupted",
            "started_at": current.get("started_at"),
            "finished_at": now_iso,
            "from_date": current.get("from_date"),
            "to_date": current.get("to_date"),
            "error_code": "interrupted",
            "error_detail": detail,
        }
    )
    current.update(
        {
            "state": "interrupted",
            "finished_at": now_iso,
            "error_code": "interrupted",
            "error_detail": detail,
            "pid": 0,
            "runs": runs[-20:],
        }
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, current)
    except OSError:
        return current
    progress_path = jobs_dir / f"{job}.progress.json"
    progress = _read_job_dict(progress_path)
    if progress and not progress.get("done"):
        progress.update(
            {
                "state": "interrupted",
                "done": True,
                "phase": "done",
                "phase_label": PHASE_LABELS.get("done", "Fertig"),
                "message": detail,
                "updated_at": now_iso,
                "pid": 0,
            }
        )
        try:
            atomic_json(progress_path, progress)
        except OSError:
            pass
    append_log(
        jobs_dir / f"{job}.log",
        f"{now_iso.replace('+00:00', 'Z')} {job}: {detail}",
    )
    return current


def read_progress(settings, job: str) -> dict[str, Any] | None:
    """Fortschritt eines **laufenden** Jobs, sonst ``None``.

    Abgeschlossene oder verwaiste Stati (Prozess hart beendet) werden nicht
    zurückgegeben — die GUI soll „Läuft …“ nicht endlos zeigen.
    """
    from .data import read_json

    path = settings.runtime / "jobs" / f"{job}.progress.json"
    raw = read_json(path, None)
    if not isinstance(raw, dict):
        return None
    if raw.get("done"):
        return None
    if raw.get("state") in LIVE_STATES:
        pid = raw.get("pid")
        if pid is not None and not process_is_alive(pid):
            return None
    stamp = raw.get("updated_at")
    if isinstance(stamp, str):
        try:
            updated = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        if (_now() - updated).total_seconds() > STALE_SECONDS:
            return None
    visible = dict(raw)
    visible.pop("pid", None)
    return visible
