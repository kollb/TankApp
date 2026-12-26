"""One-command NAS start/update. Secrets are bind-mounted read-only, not image/env content."""

import ast
import datetime as dt
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import tankapp
import export_influx as influx
from polling_plan import atomic_json, collector_lock, validate_sets
from .config import ROOT
from .version import VERSION

ARCHIVE_RETENTION_DAYS = 180


def _robust_json_load(path: Path) -> dict:
    """Lese JSON robust: utf-8(-sig) primär, fallback cp1252/latin1 für alte latin1-Dateien,
    repariert zusätzlich doppelkodiertes UTF-8 (GÃ¼tersloh → Gütersloh). Gibt bei Fehler
    OSError/ValueError weiter, damit Aufrufer entscheiden kann."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8"):
        try:
            text = raw.decode(enc)
            return json.loads(text)
        except UnicodeDecodeError:
            continue
        except json.JSONDecodeError:
            raise
    # Fallback: Datei ist latin1/cp1252 gespeichert (0xfc für ü) → reparieren und als utf-8 neu bewerten
    for enc in ("cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            # Falls es eigentlich mojibake war (utf-8 Bytes als latin1 gespeichert: GÃ¼), noch einmal entwirren
            try:
                maybe = text.encode(enc).decode("utf-8")
                if maybe != text:
                    text = maybe
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
            data = json.loads(text)
            # Beim nächsten atomic_json wird automatisch utf-8 geschrieben → alte Datei still geheilt
            return data
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
    # Letzter Versuch: utf-8 mit replacement, um wenigstens Fehlermeldung sauber zu zeigen
    raise ValueError(
        f"{path}: ungültiges JSON/Encoding (utf-8 erwartet, auch latin1 versucht)"
    )


def _prune_historical_storage(
    archive_dir: Path, runtime_dir: Path, uid: int, gid: int
) -> dict:
    """Keep only the rolling 180-day source archive/cache and move its sync floor."""
    cutoff = dt.datetime.now(ZoneInfo("Europe/Berlin")).date() - dt.timedelta(
        days=ARCHIVE_RETENTION_DAYS
    )
    state_dirs = [runtime_dir / "jobs" / "archive-sync"]
    # Older standalone syncs may have put their state on the archive HDD. Keep
    # such an existing watermark in sync, but do not create new bookkeeping on
    # the HDD for the normal App-service path (which keeps state on SSD).
    legacy_state_dir = archive_dir / ".sync"
    if (legacy_state_dir / "state.json").is_file():
        state_dirs.append(legacy_state_dir)
    for state_dir in state_dirs:
        state_path = state_dir / "state.json"
        state_dir.mkdir(parents=True, exist_ok=True)
        with collector_lock(state_dir, label="Archiv-Retention"):
            state = _robust_json_load(state_path) if state_path.exists() else {}
            if not isinstance(state, dict):
                raise ValueError("Archiv-Sync-Zustand ist ungültig; nichts bereinigt.")
            state.update(
                archive_since=str(cutoff),
                archive_retention_days=ARCHIVE_RETENTION_DAYS,
            )
            atomic_json(state_path, state)
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(state_dir, uid, gid)
                os.chown(state_path, uid, gid)
                os.chown(state_dir / ".collector.lock", uid, gid)
    raw_removed = tankapp.prune_history_archive(archive_dir, cutoff)
    cache_removed = tankapp.prune_archive_cache(runtime_dir / "archive-cache", cutoff)
    return {
        "cutoff": cutoff,
        "raw_removed": raw_removed,
        "cache_removed": cache_removed,
    }


def _warn_if_model_job_active(runtime_dir: Path) -> None:
    """B24(c): Warnt, wenn der Modell-Job gerade läuft — Recreate tötet ihn.

    Ein frischer `running`-Zustand (jünger als die Staleness-Grenze aus
    app/progress.py) heißt: der Lauf ist noch aktiv und würde durch
    `compose up --force-recreate` hart beendet. Nur ein Hinweis — wer
    bewusst aktualisiert, darf das trotzdem tun (der Job wird dann beim
    nächsten Start als `aborted` verbucht statt ewig `running` zu bleiben).
    """
    path = runtime_dir / "jobs" / "models.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict) or raw.get("state") != "running":
        return
    started_at = raw.get("started_at")
    if not isinstance(started_at, str):
        return
    try:
        started = dt.datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError:
        return
    if started.tzinfo is None:
        started = started.replace(tzinfo=dt.timezone.utc)
    if (dt.datetime.now(dt.timezone.utc) - started).total_seconds() > 6 * 3600:
        return  # liegengebliebener Zustand, kein lebender Lauf
    print(
        "Warnung: Der Modell-Lauf läuft noch (running, gestartet "
        f"{started.astimezone(dt.timezone.utc).isoformat()}). "
        "`compose up --force-recreate` bricht ihn ab — der Abbruch wird "
        "als abgebrochen verbucht. Für ein Update: Lauf beenden lassen "
        "oder bewusst fortsetzen."
    )


def _health_fetch(url: str):
    """Ein Health-Abruf gegen den gerade gestarteten App-Dienst (localhost)."""
    with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - feste LAN-Localhost-URL
        return json.loads(response.read().decode("utf-8"))


def _version_block(payload: object) -> dict:
    """Versions-/Commit-Block aus dem Health-Payload (tolerant zur Form)."""
    if isinstance(payload, dict):
        block = payload.get("version")
        if isinstance(block, dict):
            return block
        if "commit" in payload:
            return payload
    return {}


def _checkout_version(root: Path | None = None) -> str:
    """Frische App-Version aus dem Checkout auf Platte (`app/version.py`).

    `VERSION` oben wird beim Import einmalig gelesen. `nas-update`
    pullt dagegen im selben Prozess per Fast-Forward neue Dateien auf
    die Platte und startet danach `up` — die importierte Konstante
    zeigt dann noch auf den Stand *vor* dem Pull, während das neu
    gebaute Image (Build-Kontext = Checkout) schon die neue Version
    meldet. Der Health-Nachweis vergliche also das neue Image mit
    einem veralteten Speicherwert und bräche falsch ab. Deshalb wird
    die Versionsangabe hier ohne Import frisch aus der Datei gelesen
    (einfache Literal-Zuweisung per AST; es wird nichts ausgeführt).
    Fehlt die Datei oder ist sie nicht als Literal lesbar (z. B.
    Tarball-Deploy ohne `app/version.py`), gilt die importierte
    Konstante als Rückfall.
    """
    path = (ROOT if root is None else root) / "app" / "version.py"
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return VERSION
    for node in tree.body:
        if not (
            isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "VERSION"
                for target in node.targets
            )
        ):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            return node.value.value
    return VERSION


def _wait_for_health(
    port: int,
    *,
    expect_version: str = "",
    expect_commit: str = "",
    timeout_s: float | None = None,
    interval_s: float = 2.0,
    fetch=None,
    sleep=None,
):
    """Wartet, bis der neue App-Dienst auf dem Host-Port antwortet — mit Nachweis.

    Erfolg heißt: HTTP 200 mit JSON *und* (soweit im Payload vorhanden)
    Version/Commit des frisch gebauten Images. Das ist der Unterschied
    zwischen "Compose lief durch" und "der neue Stand läuft": Ein
    abgestürzter oder noch alter Container fällt hier laut auf, statt
    erst in der GUI zu fehlen. ``TANKAPP_NAS_HEALTH_TIMEOUT`` (Sekunden,
    Default 180) begrenzt die Wartezeit.
    """
    if timeout_s is None:
        raw_timeout = os.environ.get("TANKAPP_NAS_HEALTH_TIMEOUT", "180") or "180"
        try:
            timeout_s = float(raw_timeout)
        except ValueError:
            print(
                f"Hinweis: TANKAPP_NAS_HEALTH_TIMEOUT={raw_timeout!r} ist keine "
                "Zahl — verwende 180 Sekunden."
            )
            timeout_s = 180.0
    fetch = fetch or _health_fetch
    sleep = sleep or time.sleep
    url = f"http://127.0.0.1:{port}/api/v1/health"
    deadline = time.monotonic() + max(timeout_s, 0.0)
    last_error: Exception | None = None
    while True:
        payload = None
        try:
            payload = fetch(url)
        except Exception as exc:  # noch nicht bereit / gerade im Neustart
            last_error = exc
        if isinstance(payload, dict):
            block = _version_block(payload)
            seen_version = str(block.get("version") or "")
            seen_commit = str(block.get("commit") or "")
            if expect_version and seen_version and seen_version != expect_version:
                raise ValueError(
                    f"Health-Nachweis: Läuft eine andere Version ({seen_version}) "
                    f"als erwartet ({expect_version}) — das Image meldet "
                    f"{seen_version}, erwartet wird {expect_version} (Stand "
                    "des Checkouts). Möglichkeiten: Image nicht neu gebaut, "
                    "alter Container noch aktiv — oder dieser Prozess kennt "
                    "noch den alten Stand (z. B. `nas-update` vor dem Pull "
                    "gestartet). Logs: "
                    "`docker ps --filter name=tankapp-web`, dann "
                    "`docker logs <container> --tail 80`."
                )
            if (
                expect_commit
                and seen_commit
                and not (
                    seen_commit.startswith(expect_commit)
                    or expect_commit.startswith(seen_commit)
                )
            ):
                raise ValueError(
                    f"Health-Nachweis: Läuft Commit {seen_commit}, erwartet "
                    f"{expect_commit} — Image nicht neu gebaut oder alter "
                    "Container noch aktiv. Logs: "
                    "`docker ps --filter name=tankapp-web`, dann "
                    "`docker logs <container> --tail 80`."
                )
            return payload
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            detail = f" (letzter Fehler: {last_error})" if last_error else ""
            raise ValueError(
                f"Health-Nachweis fehlgeschlagen: {url} antwortete nicht "
                f"innerhalb von {timeout_s:.0f} s{detail}. Der neue Stand "
                "läuft nicht nachweislich. Logs ansehen: "
                "`docker ps --filter name=tankapp-web`, dann "
                "`docker logs <container> --tail 80`. Mit "
                "TANKAPP_NAS_HEALTH_TIMEOUT=<Sekunden> lässt sich die "
                "Wartezeit verlängern."
            )
        sleep(min(interval_s, max(remaining, 0.05)))


def _git_output(*git_args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *git_args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def update(args):
    """Ein-Befehl-Update (Standardweg): Fast-Forward-Pull, dann ``nas-up``.

    B05/Deployment-Einfachheit: Vorher waren es zwei Handgriffe
    (``git pull`` von Hand, dann ``nas-up``) ohne Sauberkeits- oder
    Erfolgsnachweis. ``nas-update`` zieht nur per Fast-Forward, bricht
    bei lokalem Dreck oder Pull-Konflikt *vor* jedem Bauen ab und
    übergibt danach unverändert an ``up`` — inklusive dessen
    Health-Nachweis. Lokale Änderungen werden nie angefasst.
    """
    if not (ROOT / ".git").exists():
        raise ValueError(
            f"Kein Git-Checkout unter {ROOT}: nas-update braucht `git pull`. "
            "Manuell: neuen Stand einspielen (tar/zip), dann "
            "`python3 tankapp.py nas-up` ausführen."
        )
    status = _git_output("status", "--porcelain", "--untracked-files=no")
    if status.returncode != 0:
        raise ValueError(
            "git status fehlgeschlagen — kein nutzbarer Checkout. "
            "Manuell: `git pull` (+ Fehler lesen), dann "
            "`python3 tankapp.py nas-up`."
        )
    dirty = [line for line in status.stdout.splitlines() if line.strip()]
    if dirty:
        raise ValueError(
            f"Checkout ist nicht sauber ({len(dirty)} geänderte Dateien, "
            f"z. B. `{dirty[0].strip()}`). nas-update fasst lokale "
            "Änderungen nicht an: erst committen/stashen oder bewusst "
            "ohne Pull mit `python3 tankapp.py nas-up` arbeiten."
        )

    def head_short() -> str:
        proc = _git_output("rev-parse", "--short=12", "HEAD")
        return proc.stdout.strip() if proc.returncode == 0 else "unbekannt"

    before = head_short()
    print(f"Update: ziehe aktuellen Stand (vorher Commit {before}) …")
    try:
        pulled = _git_output("pull", "--ff-only", timeout=300)
    except subprocess.TimeoutExpired:
        raise ValueError(
            "git pull lief in 300 s nicht durch (Netz/Origin prüfen) — "
            "nichts gebaut, nichts gestartet. Danach erneut versuchen."
        ) from None
    if pulled.returncode != 0:
        tail = "\n".join((pulled.stderr or pulled.stdout or "").splitlines()[-5:])
        raise ValueError(
            "git pull --ff-only fehlgeschlagen — nichts gebaut, nichts "
            f"gestartet.\n{tail}\nManuell klären (`git status`), dann "
            "`python3 tankapp.py nas-update` erneut oder "
            "`git pull` + `python3 tankapp.py nas-up`."
        )
    after = head_short()
    if after == before:
        print(f"Stand bereits aktuell (Commit {after}); stelle Dienst sicher neu …")
    else:
        print(f"Stand aktualisiert: {before} → {after}. Baue und starte …")
    # Die importierte `VERSION`-Konstante stammt vom Prozessstart — also
    # von *vor* dem Pull. Nach dem Fast-Forward steht die neue Version
    # nur auf Platte (und im neu gebauten Image). Deshalb hier frisch
    # lesen und explizit an `up` durchreichen, statt dort die
    # Modulkonstante zu benutzen.
    return up(args, expect_version=_checkout_version())


def up(args, expect_version=None):
    """Baut/startet den App-Dienst und weist ihn per Health-Abruf nach.

    `expect_version` ist die für den Health-Nachweis erwartete App-Version.
    Ohne Angabe wird sie frisch aus dem Checkout gelesen
    (`_checkout_version`) — nicht aus der beim Import gelesenen
    `VERSION`-Konstante, die in einem `nas-update`-Prozess nach dem
    Pull noch den alten Stand kennt.
    """
    state_path = ROOT / "data/nas-settings.json"
    try:
        previous = _robust_json_load(state_path)
    except (OSError, ValueError):
        previous = {}
    if not isinstance(previous, dict):
        raise ValueError(
            "Ungültige nas-settings.json; keine bestehenden Einstellungen überschrieben."
        )

    def chosen(name, default):
        supplied = getattr(args, name, None)
        return supplied if supplied is not None else previous.get(name, default)

    paths = {
        name: Path(chosen(name, default)).expanduser().resolve()
        for name, default in {
            "archive_dir": ROOT / "data/raw",
            "runtime_dir": ROOT / "data/runtime",
            "polling": tankapp.ACTIVE,
            "influx_env": ROOT / "data/influx.env",
        }.items()
    }
    if not paths["polling"].is_file():
        raise ValueError(
            "Das gemeinsame polling.json fehlt auf dem NAS. Vorhandenes Set mit --polling einbinden."
        )
    validate_sets(_robust_json_load(paths["polling"]))
    if not paths["influx_env"].is_file():
        raise ValueError(
            "Vorhandene private influx.env mit Lesezugang auf dem NAS bereitstellen (--influx-env)."
        )
    cfg = influx.load_config(paths["influx_env"])
    cfg.validate()
    if urlsplit(cfg.url).hostname in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(
            "InfluxDB-URL muss aus dem App-Container erreichbar sein: NAS-LAN-Adresse statt localhost verwenden."
        )
    port = int(chosen("port", 1355))
    requested_history_days = int(chosen("history_days", ARCHIVE_RETENTION_DAYS))
    days = ARCHIVE_RETENTION_DAYS
    if requested_history_days != days:
        print(
            f"NAS-Archiv-Aufbewahrung ist auf {days} Tage begrenzt "
            f"(bisher/angefordert: {requested_history_days})."
        )
    fuels = str(chosen("model_fuels", "e10"))
    default_uid = os.environ.get(
        "SUDO_UID", str(os.getuid() if hasattr(os, "getuid") else 1000)
    )
    default_gid = os.environ.get(
        "SUDO_GID", str(os.getgid() if hasattr(os, "getgid") else 1000)
    )
    uid, gid = int(chosen("uid", default_uid)), int(chosen("gid", default_gid))
    if (
        not 1024 <= port <= 65535
        or not 0 <= uid <= 65534
        or not 0 <= gid <= 65534
        or not 1 <= days <= 7300
        or not set(fuels.split(",")) <= {"e10", "e5", "diesel"}
    ):
        raise ValueError(
            "Ungültiger Port, Container-UID/GID, Archivzeitraum oder Modell-Kraftstoff."
        )
    selected_netrc = chosen("netrc", None)
    access = tankapp.netrc_args(selected_netrc)
    netrc = Path(access[1]) if access else ROOT / "data/nas-empty-netrc"
    try:
        subprocess.run(
            ["docker", "compose", "version"], check=True, capture_output=True
        )
    except (OSError, subprocess.CalledProcessError):
        raise ValueError(
            "Docker mit Compose v2 wird auf dem NAS benötigt. Kein Python-venv-Setup erforderlich."
        ) from None

    # Ensure the existing Influx bucket is brought to the configured retention
    # before deploying the app; shortening retention also deletes old points.
    retention_env = {
        **os.environ,
        "TANKAPP_INFLUX_ORG": cfg.org,
        "TANKAPP_INFLUX_BUCKET": cfg.bucket,
        # The retention helper runs the Influx CLI inside the DB container;
        # Docker exec does not inherit this host process's auth environment.
        # Pass the already-validated configured token without logging it.
        "TANKAPP_INFLUX_TOKEN": cfg.token,
    }
    subprocess.run(
        [str(ROOT / "ops/nas/influxdb/set-retention.sh")],
        cwd=ROOT,
        env=retention_env,
        check=True,
    )

    for name in ("archive_dir", "runtime_dir"):
        path = paths[name]
        existed = path.exists()
        path.mkdir(parents=True, exist_ok=True)
        if not existed and hasattr(os, "geteuid") and os.geteuid() == 0:
            os.chown(path, uid, gid)

    cleanup = _prune_historical_storage(
        paths["archive_dir"], paths["runtime_dir"], uid, gid
    )
    print(
        f"Archiv bereinigt: Dateien vor {cleanup['cutoff']} entfernt "
        f"(Rohdaten: {cleanup['raw_removed']}, Cache: {cleanup['cache_removed']}); "
        f"behalten werden {ARCHIVE_RETENTION_DAYS} Tage."
    )

    if not access:
        netrc.parent.mkdir(parents=True, exist_ok=True)
        if not netrc.exists():
            netrc.touch(mode=0o600)

    # KHPV: dauerhafte (leere/off) Konfiguration im Runtime-Verzeichnis
    # anlegen, damit der Pfad im Volume existiert und Backups ihn mitnehmen.
    # Nie überschreiben — Operator-Konfiguration bleibt erhalten. Kein Secret.
    khpv_path = paths["runtime_dir"] / "khpv.json"
    if not khpv_path.exists():
        try:
            from . import khpv as _khpv

            _khpv.save_config(_khpv._default_config(), khpv_path)
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                os.chown(khpv_path, uid, gid)
        except Exception:
            # Best effort: fehlende Datei bedeutet weiterhin mode=off.
            pass

    # B13: Commit-Hash für /health → commit nicht null im Docker-Image (app/version.py liest Env).
    def _git_commit_short() -> str:
        env = os.environ.get("TANKAPP_BUILD_COMMIT", "").strip()
        if env:
            return env[:12]
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--short=12", "HEAD"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=2,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()[:12]
        except Exception:
            pass
        return ""

    build_commit = _git_commit_short()

    values = {
        "TANKAPP_ARCHIVE_DIR": str(paths["archive_dir"]),
        "TANKAPP_RUNTIME_DIR": str(paths["runtime_dir"]),
        "TANKAPP_POLLING_FILE": str(paths["polling"]),
        "TANKAPP_INFLUX_ENV": str(paths["influx_env"]),
        "TANKAPP_NETRC": str(netrc),
        "TANKAPP_WEB_PORT": str(port),
        "TANKAPP_HISTORY_DAYS": str(days),
        "TANKAPP_MODEL_FUELS": fuels,
        "TANKAPP_CITY_SUBDIVS": os.environ.get("TANKAPP_CITY_SUBDIVS", ""),
        "TANKAPP_UID": str(uid),
        "TANKAPP_GID": str(gid),
        # B5: Betriebsknöpfe des App-Dienstes (Defaults in app/config.py).
        # Keine Geheimnisse — Werte kommen aus der Umgebung des Aufrufs.
        "TANKAPP_MODEL_WORKERS": os.environ.get("TANKAPP_MODEL_WORKERS", "0"),
        "TANKAPP_M7_AUTO_APPLY": os.environ.get("TANKAPP_M7_AUTO_APPLY", "0"),
        # B2: An/Aus-Schalter für die PIT-Kurven (A/B-Messung), Default an.
        "TANKAPP_CALIBRATION": os.environ.get("TANKAPP_CALIBRATION", "1"),
        "TANKAPP_DECISION_HOUR": os.environ.get("TANKAPP_DECISION_HOUR", "12"),
        # B30: Bodenkante der 12-Uhr-Regel. Leer = Default aus app/law.py
        # (Spiegel von engine/config.py); TANKAPP_LAW_FLOOR=0 nur als
        # Gegenmessung.
        "TANKAPP_PRICE_LAW_LOCAL": os.environ.get(
            "TANKAPP_PRICE_LAW_LOCAL", ""
        ).strip(),
        "TANKAPP_LAW_FLOOR": os.environ.get("TANKAPP_LAW_FLOOR", "1"),
        # Straßen-Distanzen: GUI liest nur den lokalen Routen-Cache;
        # fehlende Routen holt sie im Hintergrund von OSRM. Eigener
        # Server (LAN-only) via TANKAPP_OSRM_URL, aus: TANKAPP_OSRM=0.
        "TANKAPP_OSRM": os.environ.get("TANKAPP_OSRM", "1"),
        "TANKAPP_OSRM_URL": os.environ.get("TANKAPP_OSRM_URL", ""),
        # O33: Backup-Überwachung ist optional. Die Variable nennt das Ziel
        # **auf dem NAS**; compose.backup.yml mountet es read-only nach
        # /backup und setzt dort den Container-Pfad. Ohne Variable: kein
        # Mount, backup.configured=false im Health-Payload (sichtbar, nicht
        # still).
        "TANKAPP_BACKUP_DIR": os.environ.get("TANKAPP_BACKUP_DIR", "").strip(),
        "TANKAPP_CONTAINER_BACKUP_DIR": "",
        "TANKAPP_BUILD_COMMIT": build_commit,
    }
    command = [
        "docker",
        "compose",
        "--project-name",
        "tankapp-web",
        "-f",
        str(ROOT / "ops/nas/app/compose.yml"),
    ]
    if values["TANKAPP_BACKUP_DIR"]:
        # Erst die Erweiterung anhängen, dann config/up: Die zweite Datei
        # setzt den Container-Pfad und den Bind-Mount.
        values["TANKAPP_CONTAINER_BACKUP_DIR"] = "/backup"
        command += ["-f", str(ROOT / "ops/nas/app/compose.backup.yml")]
    # B24(c): Vor dem Recreate warnen, wenn ein Modell-Lauf aktiv ist —
    # `compose up --force-recreate` ersetzt den Container und tötet den
    # laufenden Job; der Lauf würde sonst unbemerkt sterben (siehe Befund
    # 14:48/18:07). Nur eine Warnung: Ein bewusstes Update darf weiterlaufen.
    _warn_if_model_job_active(paths["runtime_dir"])
    # Process environment contains configuration paths, NEVER token contents.
    subprocess.run(
        [*command, "config", "--quiet"],
        env={**os.environ, **values},
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [*command, "up", "-d", "--build", "--force-recreate"],
        env={**os.environ, **values},
        cwd=ROOT,
        check=True,
    )
    # Jeder --build-Lauf hängt das alte App-Image als dangling ab — auf dem
    # NAS läuft die Platte sonst mit jedem Update voller. Nur dangling
    # Images (kein -a): benutzte Images (z. B. InfluxDB) bleiben unangetastet.
    # Best effort: schlägt prune fehl, läuft die App trotzdem.
    try:
        pruned = subprocess.run(
            ["docker", "image", "prune", "-f"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if pruned.returncode == 0:
            print("Alte dangling Images aufgeräumt (docker image prune -f).")
        else:
            print(
                "Hinweis: docker image prune meldete einen Fehler — "
                "App läuft trotzdem, bei Bedarf manuell aufräumen."
            )
    except (OSError, subprocess.SubprocessError):
        print(
            "Hinweis: docker image prune nicht möglich — App läuft "
            "trotzdem, bei Bedarf manuell aufräumen."
        )
    atomic_json(
        state_path,
        {
            **{name: str(path) for name, path in paths.items()},
            "netrc": str(netrc) if access else None,
            "port": port,
            "uid": uid,
            "gid": gid,
            "history_days": days,
            "model_fuels": fuels,
        },
    )
    # Health-Nachweis: Erst wenn der neue Dienst antwortet und Version/
    # Commit zum Checkout passen, gilt das Deploy als erfolgreich. Die
    # Einstellungen sind oben schon gespeichert, damit ein Retry mit
    # denselben Pfaden startet — aber der Befehl meldet klaren Fehler,
    # statt einen toten Stand als Erfolg zu verkaufen. Erwartete
    # Version: durchgereicht von `update` (frisch nach dem Pull) oder
    # hier frisch vom Checkout gelesen — nie die beim Import gelesene
    # Modulkonstante, die nach einem Pull noch den alten Stand kennt.
    if expect_version is None:
        expect_version = _checkout_version()
    _wait_for_health(port, expect_version=expect_version, expect_commit=build_commit)
    print(
        f"Health-Nachweis OK: Version {expect_version}, "
        f"Commit {build_commit or 'unbekannt'}."
    )
    print(f"TankApp gestartet: http://<NAS-Adresse>:{port}")
    print(
        "Archiv- und Modelljobs laufen im App-Dienst. Vorhandene zusätzliche cron-Jobs dafür deaktivieren."
    )
    print(
        "Nur im Heimnetz/VPN betreiben; keine ungeschützte Portfreigabe ins Internet."
    )
    if not access:
        print(
            "Archivzugang fehlt noch. Bestehende netrc bereitstellen und denselben nas-up-Befehl erneut ausführen."
        )
    print(
        "Datenstand und Job-Ergebnisse stehen in der GUI unter System; Start ist noch kein Echt-Daten-Nachweis."
    )
    return 0
