#!/usr/bin/env python3
"""
RP2 Forecast Cache - Lädt und cached die letzten Prognosen vom NAS.
Läuft als systemd-Service auf dem RP2.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
import importlib.util

_RM_PATH = Path(__file__).resolve().parent / "read_model.py"
_spec = importlib.util.spec_from_file_location("read_model", _RM_PATH)
read_model = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(read_model)

# Konfiguration ueber Umgebungsvariablen (systemd: Environment=NAS_IP=...)
NAS_IP = os.environ.get("NAS_IP", "")
NAS_PORT = os.environ.get("NAS_PORT", "1355")
NAS_URL = os.environ.get("NAS_URL", f"http://{NAS_IP}:{NAS_PORT}/api/v1/last_forecasts")
POLL_SECONDS = int(os.environ.get("CACHE_INTERVAL_SECONDS", "300"))
CACHE_DIR = Path("/tmp/tankapp_cache")
CACHE_FILE = CACHE_DIR / "last_forecasts.json"
LOG_FILE = CACHE_DIR / "cache.log"

# G1: cache.log wächst sonst unbegrenzt (alle 5 min ein Anhang, auf der SD-Karte
# des RP2 zusätzlich Schreibverschleiß). Ring-Cap: ab dieser Größe wird nur die
# jüngere Hälfte behalten.
LOG_MAX_BYTES = int(os.environ.get("CACHE_LOG_MAX_BYTES", str(1024 * 1024)))

# G5: Antwortgroesse begrenzen — ein NAS, das versehentlich/kaputt eine riesige
# Antwort liefert, wuerde sonst komplett in den Speicher gelesen (und dann auf
# die SD-Karte geschrieben). 16 MiB ist grosszuegig (echte Payloads: wenige 100 KB).
MAX_RESPONSE_BYTES = int(
    os.environ.get("CACHE_MAX_RESPONSE_BYTES", str(16 * 1024 * 1024))
)

# Stelle sicher, dass Cache-Verzeichnis existiert
CACHE_DIR.mkdir(parents=True, exist_ok=True)


def cap_log_file(path: Path, max_bytes: int = LOG_MAX_BYTES) -> None:
    """Kappt eine Logdatei auf einen Ring (ältere Hälfte verwerfen).

    Überschreitet ``path`` die Größe ``max_bytes``, bleiben nur die letzten
    ``max_bytes // 2`` Bytes erhalten (mit Markierungszeile). Ein Anhang von
    288 Zeilen/Tag lässt die Datei so nie über die Grenze wachsen.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size <= max_bytes:
        return
    keep = max(max_bytes // 2, 1)
    try:
        with open(path, "rb") as f:
            f.seek(max(0, size - keep))
            tail = f.read()
        with open(path, "wb") as f:
            f.write(b"... (aeltere Zeilen verworfen, Log-Cap) ...\n" + tail)
    except OSError:
        # Nicht kaputt gehen, nur weil das Log nicht gekappt werden kann.
        pass


def boot_state_note(cache_file: Path = CACHE_FILE) -> str:
    """G4: Eine Zeile zum Cache-Zustand beim Start — ehrlich statt überrascht.

    ``/tmp`` ist nach einem Reboot leer. Bleibt es dabei (Entscheidung vom
    13.09.2026): Der häufigere Schreibzugriff auf die SD-Karte wäre teurer als
    ein leerer Puffer, und die Oberfläche erklärt den Zustand. Diese Funktion
    macht den Zustand in ``cache.log`` und im ``systemctl status`` sichtbar.
    """
    if cache_file.exists():
        return f"Cache vorhanden: {cache_file} — wird beim ersten Abruf ersetzt."
    return (
        "Kein Cache vorhanden: /tmp ist nach einem Reboot leer (bewusst, "
        "schont die SD-Karte). Bis zum ersten erfolgreichen Abruf zeigt die "
        "Fallback-GUI keine Prognose."
    )


def log(message):
    """Loggt Nachrichten mit Zeitstempel (Datei mit Größen-Cap)."""
    timestamp = datetime.now(timezone.utc).isoformat()
    with open(LOG_FILE, "a") as f:
        f.write(f"[{timestamp}] {message}\n")
    cap_log_file(LOG_FILE)
    print(f"[{timestamp}] {message}")


def cache_forecasts():
    """Lädt Prognosen vom NAS und cached sie lokal."""
    try:
        with urllib.request.urlopen(NAS_URL, timeout=10) as response:
            if response.status == 200:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    log(
                        f"[WARN] NAS-Antwort groesser als "
                        f"{MAX_RESPONSE_BYTES} Bytes — nichts gecacht."
                    )
                    return False
                data = json.loads(raw.decode("utf-8"))

                # Payload validieren, bevor gecacht wird: Ein Dict ohne die
                # „forecasts“-Liste (z. B. ein Fehler- oder halbes Payload)
                # würde andernfalls als Cache durchgehen und die Fallback-GUI
                # mit „Prognose-Cache fehlt“ verärgern — ohne dass das NAS
                # schuld ist.
                try:
                    data, stats = read_model.sanitize_forecasts(data)
                except ValueError as exc:
                    log(
                        f"[WARN] NAS-Antwort unbrauchbar ({exc}) — "
                        "nichts gecacht (NAS-Payload prüfen)."
                    )
                    return False
                if stats["dropped"]:
                    log(
                        f"[WARN] {stats['dropped']} Prognose-Eintraege "
                        f"verworfen (fehlende station_id/fuel), "
                        f"{stats['kept']} behalten."
                    )
                if stats["kept"] == 0 and stats["dropped"] > 0:
                    log("[WARN] Alle Prognose-Eintraege unbrauchbar — nichts gecacht.")
                    return False

                # Füge Metadaten hinzu
                data["_cached_at"] = datetime.now(timezone.utc).isoformat()
                data["_source"] = "NAS"

                # Atomar speichern, damit die GUI nie eine halbe Datei liest
                tmp = CACHE_FILE.with_suffix(".json.tmp")
                with open(tmp, "w") as f:
                    json.dump(data, f, indent=2)
                os.replace(tmp, CACHE_FILE)

                log(
                    f"[OK] Prognosen gecached: {stats['kept']} Stationen, "
                    f"generiert: {data.get('generated_at')}"
                )
                return True
            log(
                f"[WARN] NAS antwortete mit Status {response.status} — "
                f"nichts gecacht (Endpunkt: {NAS_URL})"
            )
            return False
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
        log(f"[WARN] NAS nicht erreichbar: {type(e).__name__}")
        return False
    except json.JSONDecodeError as e:
        log(f"[WARN] Ungueltige JSON-Antwort: {e}")
        return False
    except Exception as e:
        log(f"[ERROR] Unerwarteter Fehler: {type(e).__name__}: {e}")
        return False


def main():
    log("=== RP2 Forecast Cache gestartet ===")
    # G4: Reboot-Zustand benennen, bevor der erste Abruf läuft.
    log(boot_state_note())

    if not NAS_IP and "NAS_URL" not in os.environ:
        log(
            "[ERROR] Keine NAS-IP konfiguriert. Setze NAS_IP in "
            "/etc/systemd/system/tankapp-forecast-cache.service.d/nas.conf "
            "oder starte mit NAS_IP=192.168.x.y python3 cache_forecasts.py"
        )
        return 1

    log(f"NAS-Endpunkt: {NAS_URL}")

    # Initialer Cache
    cache_forecasts()

    # Endlosschleife
    while True:
        try:
            time.sleep(POLL_SECONDS)
            cache_forecasts()
        except KeyboardInterrupt:
            log("Cache-Service beendet")
            break
        except Exception as e:
            log(f"[ERROR] Fehler in Hauptschleife: {e}")
            time.sleep(60)  # Warte vor neuem Versuch
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
