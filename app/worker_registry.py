"""Registry der externen Rechen-Worker („Zero-Repo-Replay-Offloading“).

Ein Worker ist ein einzelnes, eigenständiges Programm auf einem PC des
Haushalts (Windows-``.exe`` oder Linux-Binary, siehe ``worker/``). Er braucht
kein Git-Repo, kein Python und keinen Docker auf dem Client: Er meldet sich
per Heartbeat beim NAS, holt sich bei Bedarf ein abgegrenztes Replay-Bundle
ab, rechnet Tage in einem temporären Ordner und lädt die Evidenz zurück.

Dieses Modul ist die **NAS-Seite** dieses Vertrags:

* **Auth:** ein einfaches Bearer-Token (``TANKAPP_WORKER_TOKEN`` oder ein beim
  ersten Start erzeugter Schlüssel unter ``runtime/worker/token``). Das Token
  ist ein LAN-Geheimnis wie das Webhook-Secret — es steht nie im GUI-Payload
  der Worker-Liste, nur in der bewusst herunterladbaren Einrichtungsdatei.
* **Heartbeat/Registry:** ``worker_id``, Hostname, OS, Kernzahl, empfohlene
  Parallelität (``cpu_count - 2``, mindestens 1 — der Rechner bleibt für die
  Person benutzbar), Status und Version. Persistiert als
  ``runtime/workers.json``; ein Worker ohne Heartbeat seit >30 s gilt als
  ``offline``.
* **Version:** Der NAS-Stand sagt dem Worker, ob es eine neuere Worker-Version
  gibt und wo sie liegt (GitHub-Release oder eine lokal abgelegte Datei).
  Die eigentliche Aktualisierung (Checksum-geprüfter Download) passiert im
  Worker selbst; hier steht nur der Soll-Stand.

Die Job-Vergabe selbst (Poll/Zuweisung, Bundle, Fortschritt, Import) liegt in
``app/replay_job.py`` — die Registry kennt nur „wer ist da“, nicht „was läuft“.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import os
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any

UTC = dt.timezone.utc

# Ohne Heartbeat seit dieser Dauer gilt ein Worker als offline. Der Worker
# sendet alle 10 s einen Heartbeat; 30 s sind drei verpasste Takte (Netzruckler
# tolerant, aber ehrlich genug, dass die GUI einen abgestürzten Rechner nicht
# stundenlang grün zeigt).
HEARTBEAT_OFFLINE_SECONDS = 30

# Standard-Herkunft der Worker-Binaries: GitHub-Releases dieses Repos. Die
# „latest/download“-URL ist stabil (kein Tag im Pfad) und funktioniert, sobald
# ein Release mit den Assets ``tankapp-worker.exe`` / ``tankapp-worker``
# existiert. Per Env überschreibbar (z. B. firmeneigener Spiegel).
_DEFAULT_REPO = "kollb/TankApp"

_LOCK = threading.Lock()
_TOKEN_LOCK = threading.Lock()
_ENGINE_HASH_CACHE: dict[str, tuple[tuple[Any, ...], str]] = {}

_TOKEN_FILENAME = "token"
# Manuell per Env/Settings gesetzte Token müssen eine Mindestlänge haben —
# ein kurzes/dummes Secret würde sonst die ganze Worker-API öffnen.
MIN_CONFIGURED_TOKEN_LENGTH = 16
# Registry-Hygiene: steinalte Einträge fliegen beim nächsten Heartbeat raus.
REGISTRY_MAX_WORKERS = 512
REGISTRY_PRUNE_AFTER_SECONDS = 30 * 24 * 3600


def _now(now: dt.datetime | None = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(UTC)
    return now if now.tzinfo else now.replace(tzinfo=UTC)


def _iso(value: dt.datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse_stamp(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


# --- Token --------------------------------------------------------------------


def _check_configured_token(value: str) -> str:
    if len(value) < MIN_CONFIGURED_TOKEN_LENGTH:
        raise ValueError("worker_token_too_short")
    return value


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_token_file(path: Path, value: str) -> None:
    """Token atomar und von Anfang an mit 0600 schreiben (kein Race-Fenster)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=".token-",
        suffix=".tmp",
        delete=False,
    )
    tmp = Path(handle.name)
    try:
        handle.write(value + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    _fsync_dir(path.parent)


def worker_token(settings) -> str:
    """Das Fleet-Token des NAS — Env, Settings oder erzeugte Datei.

    Reihenfolge: ``TANKAPP_WORKER_TOKEN`` (explizit konfiguriert) →
    ``Settings.worker_token`` → Datei ``runtime/worker/token`` (einmalig
    erzeugt, Rechte 0600, ab dann stabil). Das Fleet-Token dient nur noch
    der **Einschreibung** (erster Heartbeat): Der NAS stellt jedem Worker
    danach ein eigenes Credential aus, das an seine `worker_id` gebunden
    ist — ein geleaktes Fleet-Token kann keine fremde Identität übernehmen.
    Konfigurierte Token müssen mindestens 16 Zeichen lang sein.
    """
    env = os.environ.get("TANKAPP_WORKER_TOKEN", "").strip()
    if env:
        return _check_configured_token(env)
    configured = str(getattr(settings, "worker_token", "") or "").strip()
    if configured:
        return _check_configured_token(configured)
    path = settings.runtime / "worker" / _TOKEN_FILENAME
    with _TOKEN_LOCK:
        try:
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            pass
        value = secrets.token_urlsafe(32)
        _write_token_file(path, value)
        return value


def bearer_token(authorization: str | None) -> str:
    """Token aus ``Authorization: Bearer …`` ziehen (Schema egal-groß)."""
    parts = str(authorization or "").strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def credential_hash(token: str) -> str:
    """Speicherform eines Worker-Credentials — der NAS hält nie das Klartext."""
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def authenticate_bearer(
    settings, authorization: str | None, worker_id: str | None = None
) -> tuple[str, str] | None:
    """Bearer gegen Worker-Credentials oder Fleet-Token prüfen.

    Rückgabe ``("worker", worker_id)`` bei einem gebundenen Credential,
    ``("fleet", worker_id)`` beim Einschreibe-Token, sonst ``None``. Mit
    gesetztem ``worker_id`` gilt ein Credential nur für genau diesen Worker.
    Der Vergleich läuft über Hashes/Bytes, damit Nicht-ASCII im Header
    kein `TypeError` wird.
    """
    token = bearer_token(authorization)
    if not token:
        return None
    digest = credential_hash(token)
    with _LOCK:
        workers = _load_registry(settings)
    for candidate_id, record in workers.items():
        stored = str(record.get("credential_hash") or "")
        if stored and hmac.compare_digest(
            stored.encode("utf-8"), digest.encode("utf-8")
        ):
            if worker_id is not None and candidate_id != worker_id:
                return None
            return ("worker", candidate_id)
    try:
        fleet = worker_token(settings)
    except ValueError:
        return None
    if hmac.compare_digest(token.encode("utf-8"), fleet.encode("utf-8")):
        return ("fleet", worker_id or "")
    return None


def is_authorized(
    settings, authorization: str | None, worker_id: str | None = None
) -> bool:
    """``Authorization: Bearer <token>`` — Credential oder Fleet-Token."""
    return authenticate_bearer(settings, authorization, worker_id) is not None


def rotate_worker_token(settings) -> str:
    """Neues Token erzeugen (GUI-Knopf „Token erneuern“).

    Ein gesetztes ``TANKAPP_WORKER_TOKEN`` gilt weiter (Env schlägt Datei) —
    rotieren heißt dann: Env ändern und Dienst neu starten. Das steht so in
    der Rückgabe ``source``, damit die GUI nichts verspricht, was der NAS
    nicht hält.
    """
    if (
        os.environ.get("TANKAPP_WORKER_TOKEN", "").strip()
        or str(getattr(settings, "worker_token", "") or "").strip()
    ):
        return worker_token(settings)
    path = settings.runtime / "worker" / _TOKEN_FILENAME
    with _TOKEN_LOCK:
        value = secrets.token_urlsafe(32)
        _write_token_file(path, value)
        return value


# --- Versionen ------------------------------------------------------------------


def version_tuple(value: Any) -> tuple[int, ...]:
    """``"0.94.0"`` → ``(0, 94, 0)``; Unlesbares → ``()`` (kleiner als alles)."""
    parts: list[int] = []
    for chunk in str(value or "").strip().split("."):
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
    """Ist ``candidate`` strikt neuer als ``current`` (punktweise, kurz=0)."""
    left = version_tuple(candidate)
    right = version_tuple(current)
    width = max(len(left), len(right))
    left += (0,) * (width - len(left))
    right += (0,) * (width - len(right))
    return left > right


def _app_version() -> str:
    from .version import VERSION

    return VERSION


def _download_urls() -> tuple[str, str]:
    repo = os.environ.get("TANKAPP_WORKER_REPO", "").strip() or _DEFAULT_REPO
    windows = os.environ.get("TANKAPP_WORKER_DOWNLOAD_URL_WINDOWS", "").strip()
    linux = os.environ.get("TANKAPP_WORKER_DOWNLOAD_URL_LINUX", "").strip()
    base = f"https://github.com/{repo}/releases/latest/download"
    return (
        windows or f"{base}/tankapp-worker.exe",
        linux or f"{base}/tankapp-worker",
    )


def worker_version_info(settings, worker_version: str | None = None) -> dict[str, Any]:
    """Soll-Stand der Worker — Basis für Version-Check und GUI-Download.

    ``latest_version`` ist der Stand, den ein neu geladener Worker aus dem
    Download trägt (die App-Version, aus der das Release gebaut wird).
    ``min_worker_version`` (optional, Env): Darunter verweigert der NAS die
    Job-Vergabe — ein zu alter Worker rechnet mit einer Engine, deren
    Ergebnisse der NAS nicht mehr übernehmen will (Engine-Hash im Bundle
    ist die zweite, feinere Sicherung).
    """
    latest = os.environ.get("TANKAPP_WORKER_VERSION", "").strip() or _app_version()
    minimum = os.environ.get("TANKAPP_WORKER_MIN_VERSION", "").strip()
    windows_url, linux_url = _download_urls()
    info: dict[str, Any] = {
        "latest_version": latest,
        "worker_version": latest,
        "min_worker_version": minimum or None,
        "update_available": bool(
            worker_version and version_is_newer(latest, worker_version)
        ),
        "too_old": bool(
            minimum
            and worker_version
            and version_tuple(worker_version) < version_tuple(minimum)
        ),
        "download_url_windows": windows_url,
        "download_url_linux": linux_url,
        "release_url": f"https://github.com/{_repo()}/releases/latest",
        "sha256_windows": os.environ.get("TANKAPP_WORKER_SHA256_WINDOWS", "").strip()
        or None,
        "sha256_linux": os.environ.get("TANKAPP_WORKER_SHA256_LINUX", "").strip()
        or None,
        "engine_hash": engine_hash(),
    }
    return info


def _repo() -> str:
    return os.environ.get("TANKAPP_WORKER_REPO", "").strip() or _DEFAULT_REPO


def download_dir(settings) -> Path:
    """Ablage für lokal bereitgestellte Worker-Binaries (Admin-Upload)."""
    return settings.runtime / "worker-downloads"


def local_binary(settings, platform: str) -> Path | None:
    """Lokal abgelegtes Binary — ``windows``/``linux``, sonst ``None``.

    Der Pfad wird aufgelöst und muss **innerhalb** des Download-Ordners
    bleiben — ein Symlink nach draußen wird nicht ausgeliefert.
    """
    name = {"windows": "tankapp-worker.exe", "linux": "tankapp-worker"}.get(platform)
    if not name:
        return None
    base = download_dir(settings).resolve()
    path = (base / name).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        return None
    return path


# --- Engine-Hash ------------------------------------------------------------------
# Der Bundle-Vertrag („rechne nur mit genau dieser Engine“) braucht eine
# prüfbare Identität des Rechenkerns. Der Hash läuft über die Dateien, die
# einen Fold ausmachen: engine/ komplett plus die app-Module, die der Replay
# auf dem Worker importiert. __pycache__ ist kein Quellstand.

_ENGINE_HASH_FILES = (
    "app/replay.py",
    "app/replay_job.py",
    "app/feedback.py",
    "app/gate_context.py",
    "app/model_contracts.py",
    "app/config.py",
    "app/regimes.py",
    "app/law.py",
    "app/khpv.py",
    "app/worker_registry.py",
    # 0.95.0 Entkopplung: Der Entscheidungs-Modus (und damit die P-Definition
    # der Replays) hängt an diesem Modul — Änderungen invalidieren den Plan.
    "app/decision_probability.py",
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def engine_hash(root: Path | None = None) -> str:
    """SHA-256 (gekürzt) über Engine- und Replay-Quellen — Stand-Identität.

    Das Ergebnis wird über einen Fingerabdruck (Pfad, Größe, Änderungszeit)
    gecacht: Version- und Heartbeat-Endpunkte rufen den Hash häufig auf,
    Dateien lesen aber nur bei echter Änderung.
    """
    base = Path(root) if root else _repo_root()
    paths: list[Path] = []
    engine_dir = base / "engine"
    if engine_dir.is_dir():
        paths.extend(sorted(engine_dir.rglob("*.py")))
    for relative in _ENGINE_HASH_FILES:
        candidate = base / relative
        if candidate.is_file():
            paths.append(candidate)
    fingerprint_parts: list[tuple[str, int, int, str]] = []
    for path in paths:
        try:
            stat = path.stat()
            # Kopf+Ende-Schnellprobe: mtime-Auflösung ist auf manchen
            # Dateisystemen grob — eine gleich große Änderung im selben
            # Tick darf den Cache nicht blind machen.
            with open(path, "rb") as handle:
                head = handle.read(2048)
                if stat.st_size > 2048:
                    handle.seek(max(0, stat.st_size - 2048))
                    tail = handle.read(2048)
                else:
                    tail = b""
            probe = hashlib.sha256(head + b"\0" + tail).hexdigest()[:16]
            fingerprint_parts.append((str(path), stat.st_size, stat.st_mtime_ns, probe))
        except OSError:
            fingerprint_parts.append((str(path), -1, -1, ""))
    fingerprint = tuple(fingerprint_parts)
    cache_key = str(base)
    cached = _ENGINE_HASH_CACHE.get(cache_key)
    if cached is not None and cached[0] == fingerprint:
        return cached[1]
    digest = hashlib.sha256()
    for path in paths:
        try:
            relative = path.relative_to(base).as_posix()
        except ValueError:
            relative = path.name
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        # Zeilenenden normalisieren: Ein Windows-Checkout (CRLF) darf
        # denselben Quellstand nicht anders hashen als der NAS (LF) —
        # sonst gilt jede Windows-Engine als „veraltet" (QA B2).
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
        digest.update(b"\0")
    value = digest.hexdigest()[:24]
    _ENGINE_HASH_CACHE[cache_key] = (fingerprint, value)
    return value


# --- Registry ---------------------------------------------------------------------


def _registry_path(settings) -> Path:
    return settings.runtime / "workers.json"


def _load_registry(settings) -> dict[str, dict[str, Any]]:
    try:
        import json

        raw = json.loads(_registry_path(settings).read_text(encoding="utf-8"))
    except Exception:
        return {}
    workers = raw.get("workers") if isinstance(raw, dict) else None
    if not isinstance(workers, dict):
        return {}
    return {
        str(key): value for key, value in workers.items() if isinstance(value, dict)
    }


def _save_registry(settings, workers: dict[str, dict[str, Any]]) -> None:
    from polling_plan import atomic_json

    atomic_json(_registry_path(settings), {"schema_version": 1, "workers": workers})


def recommended_workers(cpu_count: int) -> int:
    """Parallelität des Workers: alle Kerne bis auf zwei — mindestens einer.

    Der Rechner gehört einer Person; der Worker ist Gast. Zwei Kerne bleiben
    für das Betriebssystem und den Menschen davor (Empfehlung aus der
    Aufgabenstellung, hier als eine Stelle für NAS-Anzeige und Worker-Start,
    die beide dieselbe Zahl zeigen müssen).
    """
    try:
        count = int(cpu_count)
    except (TypeError, ValueError):
        count = 1
    return max(1, count - 2)


def _clean_text(value: Any, limit: int = 120) -> str:
    return " ".join(str(value or "").split())[:limit]


def _public_record(record: dict[str, Any], now: dt.datetime) -> dict[str, Any]:
    seen = _parse_stamp(record.get("last_seen_at"))
    age = None
    if seen is not None:
        age = max(0.0, (now - seen).total_seconds())
    online = age is not None and age <= HEARTBEAT_OFFLINE_SECONDS
    cpu = record.get("cpu_count")
    try:
        cpu_int = int(cpu)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        cpu_int = 0
    stored_status = str(record.get("status") or "idle")
    if not online:
        status = "offline"
    elif stored_status in ("busy", "idle"):
        status = stored_status
    else:
        status = "idle"
    return {
        "worker_id": str(record.get("worker_id") or ""),
        "hostname": str(record.get("hostname") or "Unbekannt"),
        "os": str(record.get("os") or ""),
        "cpu_count": cpu_int or None,
        "recommended_workers": recommended_workers(cpu_int or 1),
        "status": status,
        "online": online,
        "active_job_id": record.get("active_job_id"),
        "worker_version": record.get("worker_version"),
        "last_seen_at": record.get("last_seen_at"),
        "seen_age_s": round(age, 1) if age is not None else None,
    }


def candidate_worker_id(payload: dict[str, Any]) -> str:
    """Worker-ID, die `register_heartbeat` aus diesem Payload ableiten würde."""
    worker_id = _clean_text(payload.get("worker_id"), 64)
    if worker_id:
        return worker_id
    hostname = _clean_text(payload.get("hostname"), 80)
    if not hostname:
        return ""
    digest = hashlib.sha256(hostname.encode("utf-8")).hexdigest()[:16]
    return f"host-{digest}"


def worker_has_credential(settings, worker_id: str) -> bool:
    """Hat dieser Worker bereits ein gebundenes Credential? (nur Hash im NAS)"""
    with _LOCK:
        record = _load_registry(settings).get(str(worker_id or ""))
    return bool(record and record.get("credential_hash"))


def _prune_workers(
    workers: dict[str, dict[str, Any]], now: dt.datetime
) -> dict[str, dict[str, Any]]:
    """Steinalte Registry-Einträge verwerfen und die Zahl deckeln."""
    cutoff = now.timestamp() - REGISTRY_PRUNE_AFTER_SECONDS
    kept: dict[str, dict[str, Any]] = {}
    for worker_id, record in workers.items():
        seen = _parse_stamp(record.get("last_seen_at"))
        if seen is not None and seen.timestamp() < cutoff:
            continue
        kept[worker_id] = record
    if len(kept) > REGISTRY_MAX_WORKERS:

        def _stamp_of(item: tuple[str, dict[str, Any]]) -> float:
            seen = _parse_stamp(item[1].get("last_seen_at"))
            return seen.timestamp() if seen is not None else 0.0

        newest = sorted(kept.items(), key=_stamp_of, reverse=True)[
            :REGISTRY_MAX_WORKERS
        ]
        kept = dict(newest)
    return kept


def register_heartbeat(
    settings,
    payload: dict[str, Any],
    *,
    now: dt.datetime | None = None,
    credential_hash_value: str | None = None,
) -> dict[str, Any]:
    """Worker anmelden/aktualisieren; Rückgabe = öffentlicher Registry-Eintrag.

    Validierung ist defensiv: Ein Worker mit kaputtem Payload bekommt einen
    abgelehnten Heartbeat (``ValueError`` mit Code), keinen stillen
    Halb-Eintrag. Hostname/OS werden auf Anzeigelänge gekürzt — sie landen in
    der GUI und im Job-Status.
    """
    if not isinstance(payload, dict):
        raise ValueError("invalid_payload")
    worker_id = _clean_text(payload.get("worker_id"), 64)
    hostname = _clean_text(payload.get("hostname"), 80)
    if not worker_id and not hostname:
        raise ValueError("worker_identity_missing")
    if not worker_id:
        # Stabiler Fallback für einen Worker ohne persistierte ID: aus dem
        # Hostnamen abgeleitet, damit dieselbe Maschine dieselbe Identität
        # behält (der echte Worker speichert seine ID in der Config).
        digest = hashlib.sha256(hostname.encode("utf-8")).hexdigest()[:16]
        worker_id = f"host-{digest}"
    try:
        cpu_count = int(payload.get("cpu_count") or 0)
    except (TypeError, ValueError):
        cpu_count = 0
    if cpu_count < 0 or cpu_count > 1024:
        raise ValueError("invalid_cpu_count")
    os_name = _clean_text(payload.get("os"), 32).lower()
    status = _clean_text(payload.get("status"), 16).lower()
    if status not in ("idle", "busy"):
        status = "busy" if payload.get("active_job_id") else "idle"
    stamp = _now(now)
    record = {
        "worker_id": worker_id,
        "hostname": hostname or worker_id,
        "os": os_name,
        "cpu_count": cpu_count,
        "status": status,
        "active_job_id": payload.get("active_job_id") or None,
        "worker_version": _clean_text(payload.get("worker_version"), 32) or None,
        "last_seen_at": _iso(stamp),
    }
    with _LOCK:
        workers = _load_registry(settings)
        existing = workers.get(worker_id) or {}
        # Credential-Hash bleibt über Heartbeats erhalten; neu gesetzt wird
        # er nur bei der Einschreibung (Server übergibt den Hash).
        record["credential_hash"] = (
            credential_hash_value or existing.get("credential_hash") or None
        )
        workers[worker_id] = record
        workers = _prune_workers(workers, stamp)
        _save_registry(settings, workers)
    return _public_record(record, stamp)


def list_workers(settings, *, now: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Aktive (und kürzlich aktive) Worker für die GUI, nach Hostname sortiert."""
    stamp = _now(now)
    with _LOCK:
        workers = _load_registry(settings)
    records = [_public_record(record, stamp) for record in workers.values()]
    records.sort(key=lambda item: (item["hostname"].lower(), item["worker_id"]))
    return records


def get_worker(
    settings, worker_id: str, *, now: dt.datetime | None = None
) -> dict[str, Any] | None:
    """Ein Worker-Eintrag (mit Online-Ableitung) — ``None``, wenn unbekannt."""
    stamp = _now(now)
    with _LOCK:
        record = _load_registry(settings).get(str(worker_id or ""))
    if record is None:
        return None
    return _public_record(record, stamp)


def forget_worker(settings, worker_id: str) -> bool:
    """Worker aus der Registry entfernen (Hygiene; kein Endpunkt nötig)."""
    with _LOCK:
        workers = _load_registry(settings)
        if str(worker_id) not in workers:
            return False
        del workers[str(worker_id)]
        _save_registry(settings, workers)
    return True
