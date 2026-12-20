#!/usr/bin/env python3
"""
RP2 Fallback-GUI + NAS-Proxy auf Port 8000 (nur Python-Standardbibliothek).

Verhalten:
  * NAS bereit  -> neue GUI-Aufrufe und NAS-API-Requests werden weitergeleitet.
                   Offene Tabs binden ihre API per X-TankApp-UI (nas-v1/pi-v1). Unter der RP2-Adresse (Port 8000) erscheint
                   dann die vollwertige TankApp-GUI vom NAS.
  * NAS offline -> lokale Fallback-GUI mit
                   - Live-Preisen aus dem RAM-Puffer (/dev/shm/tankapp),
                   - Stationen-Metadaten (Name, Marke, Koordinaten) aus
                     polling.json (die JSONL-Snapshots enthalten nur UUID+Preis),
                   - gecachten, beschreibenden Prognosen aus /tmp/tankapp_cache.

Konfiguration (Umgebungsvariablen, systemd-Drop-in):
  NAS_IP / NAS_PORT      NAS-Adresse (Default: http://<NAS_IP>:1355)
  NAS_HEALTH_URL         kompletter Health-URL (überschreibt NAS_IP/PORT)
  FALLBACK_GUI_PORT      Port der RP2-GUI (Default 8000)
  POLL_DIR               Puffer des Collectors (Default /dev/shm/tankapp)
  CACHE_DIR              Prognose-Cache (Default /tmp/tankapp_cache)
  STATION_META           Pfad zu polling.json (Default: bekannte Orte)
  TEMPLATE_DIR           Template-Verzeichnis (Default: <rp2>/templates;
                         muss das Read-Edition-Bundle enthalten)
  FORCE_FALLBACK=1       erzwingt die Read-Edition (auch bei NAS online)

API-Endpunkte (Fallback-Modus):
  GET /                        Read-Edition (React-Bundle; 503 ohne Build, ?fallback=1 erzwingt sie)
  GET /api/v1/health           Status (NAS, Preise, Prognosen, Metadaten)
  GET /api/v1/stations?fuel=   Stationen mit allen Preisen, sortiert
  GET /api/v1/forecasts?fuel=  gecachte Prognosen + Zusammenfassung je Station
  GET /api/v1/decide?fuel=&liters=  Preisvergleich, immer no_advice
  GET /api/v1/series?station=&fuel= Verlauf der letzten 24 Stunden (rollend,
                                 Ortszeit-Stunden inkl. 00–06 Uhr) aus dem
                                 Puffer (day_min/day_max über alle offenen
                                 Meldungen im Fenster, letzte Meldung als
                                 last_reported_price)
  GET /api/v1/nas-check        NAS-Status sofort neu prüfen

Die eingebettete Notausgabe (HTML/JS im selben Modul) wurde mit Fallback-GUI
v6.0 entfernt — die einzige Oberfläche ist die React-Leseausgabe
(web/rp2/ReadEdition.tsx, gebaut als rp2/dist und per install_read_edition
installiert). Ohne gebautes Bundle antwortet „/“ mit einem ehrlichen 503.

Der Puffer wird je Anfrage nur einmal gelesen: `Context.snapshot()` hält den
Stand 5 s (SNAPSHOT_TTL_S) — vorher baute jeder der vier Endpunkte pro
GUI-Refresh denselben Stand neu. Der `series`-Endpunkt liest die Tag-Dateien
zusätzlich (er braucht die Stunden, nicht nur den letzten Stand je Station).
"""

from __future__ import annotations

import gzip
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# ---------------------------------------------------------------------------
# Gemeinsame Kernlogik (rp2/read_model.py): Fresh-first-Ranking,
# unabhängige Altersberechnung, Tages-Extrema und Prognose-Validität.
# Wird pfadbasiert geladen — das Verzeichnis rp2/ ist kein Paket, und der
# Aufrufkontext (systemd, pytest, Import via spec) darf den Import nicht
# von der aktuellen Arbeitskopie abhängig machen.
# ---------------------------------------------------------------------------
_READ_MODEL_PATH = Path(__file__).resolve().parent / "read_model.py"
_read_model_spec = importlib.util.spec_from_file_location(
    "tankapp_rp2_read_model", _READ_MODEL_PATH
)
assert _read_model_spec is not None and _read_model_spec.loader is not None
read_model = importlib.util.module_from_spec(_read_model_spec)
sys.modules[_read_model_spec.name] = read_model
_read_model_spec.loader.exec_module(read_model)

VERSION = "6.0"

FUELS = read_model.FUELS
FRESH_MAX_MIN = read_model.FRESH_MAX_MIN  # Frische-Grenze fürs Ranking (O44/§RP2)
SNAPSHOT_TTL_S = 5.0  # Kurzzeit-Cache für Context.snapshot()
# Der Verlaufs-Streifen deckt die letzten 24 Stunden rollend ab: 25
# Ortszeit-Stunden von „jetzt − 24 h“ (auf die Stunde gerundet) bis zur
# laufenden Stunde — auch 00–06 Uhr sind Teil der Anzeige.
SERIES_WINDOW_HOURS = 24
DEFAULT_LITERS = 40
MIN_LITERS = 10
MAX_LITERS = 100
NAS_CHECK_TIMEOUT_S = 2.0
# G4: Der Prognose-Cache liegt bewusst in /tmp (tmpfs) und ist damit nach
# jedem Reboot leer — das schont die SD-Karte des Pi. Statt den Cache auf
# Platte zu spiegeln, sagt die Oberfläche den Grund und wann es weitergeht.
# Ein Satz, drei Stellen (F1-Erklärung, Prognose-Raster, API-Fehler).
CACHE_REBOOT_HINT = (
    "Nach einem Neustart ist der Prognose-Puffer leer — er liegt bewusst im "
    "RAM (/tmp), damit die SD-Karte geschont wird. Der Cache füllt sich "
    "automatisch mit dem nächsten Abruf (alle 5 Minuten)."
)
PROXY_TIMEOUT_S = 15.0
HEALTH_TTL_ONLINE_S = 15.0  # Probe-Cache, keine garantierte Umschaltzeit
HEALTH_TTL_OFFLINE_S = 30.0  # wie oft wird nach einem Offline-Zustand neu geprüft
SNAPSHOT_DAYS_BACK = 2  # letzte N Tag-Dateien berücksichtigen (Nacht-Puffer)
MAX_PROXY_BODY = 32 * 1024 * 1024


# ---------------------------------------------------------------------------
# A21-B2.1: Requestmessung und Diagnoseheader
# ---------------------------------------------------------------------------
# Der Pi war blind für NAS-Latenz: ``X-Process-Time`` und Spans der NAS
# wurden nicht weitergereicht, und die eigene Wartezeit auf die NAS stand in
# keiner Zahl. Der Proxy misst deshalb getrennt:
#
# * ``X-Process-Time`` — Bearbeitung **auf dem Pi** (bis zum Antwortkopf),
# * ``X-TankApp-NAS-Process-Time`` — der Wert der NAS, unverändert,
# * ``Server-Timing`` — Pi-Einträge ``pi_total``/``pi_proxy`` plus die
#   NAS-Einträge mit Präfix ``nas_`` (keine Vermischung, eine Korrelation
#   über dieselbe ``X-Request-ID``).
MAX_REQUEST_ID_CHARS = 64
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,%d}$" % MAX_REQUEST_ID_CHARS)
# Namen der NAS-Spans (app/metrics.py SPANS) — unbekannte Einträge werden
# verworfen, damit kein Fremdheader die Pi-Antwort mit Labels flutet.
_NAS_SPAN_NAMES = frozenset(
    (
        "idle",
        "body",
        "history",
        "decide",
        "ledger",
        "advice",
        "wallet",
        "stats",
        "publication",
        "snapshot",
        "serialize",
        "gzip",
        "total",
    )
)


def new_request_id() -> str:
    return uuid.uuid4().hex[:16]


def sanitize_request_id(value) -> str | None:
    """Client-/NAS-Request-ID übernehmen — nur im erlaubten Zeichenvorrat."""
    if not value or not isinstance(value, str):
        return None
    value = value.strip()
    return value if _REQUEST_ID_RE.match(value) else None


def _split_server_timing(value: str) -> list[str]:
    """``Server-Timing`` in Einträge zerlegen — Kommas in ``desc="…"`` zählen nicht."""
    entries: list[str] = []
    current: list[str] = []
    quoted = False
    for char in value:
        if char == '"':
            quoted = not quoted
        if char == "," and not quoted:
            entry = "".join(current).strip()
            if entry:
                entries.append(entry)
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        entries.append(tail)
    return entries


def _prefix_server_timing(value: str | None, prefix: str) -> list[str]:
    """NAS-Einträge mit ``prefix`` versehen — nur bekannte Span-Namen.

    Ein von der NAS gelieferter Eintrag, der nicht in der festen Namensliste
    (``app/metrics.SPANS``) steht, wird verworfen: Der Pi reicht ein
    Messvertrag weiter, nicht einen beliebigen Header.
    """
    if not value:
        return []
    out = []
    for entry in _split_server_timing(value):
        name = entry.split(";")[0].strip()
        if name in _NAS_SPAN_NAMES:
            out.append(f"{prefix}{entry}")
    return out


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# Geteilter Vertrag: parse_ts/is_number liegen in read_model (eine einzige
# deterministische Logik) und werden hier re-exportiert, damit bestehende
# Aufrufer und Tests sie unter dem etablierten Namen finden.
parse_ts = read_model.parse_ts
is_number = read_model.is_number


# ---------------------------------------------------------------------------
# Stationen-Metadaten aus polling.json
# ---------------------------------------------------------------------------


class StationMeta:
    """Lädt uuid -> {name, brand, lat, lon, ...} aus polling.json.

    Liest die Datei nur bei mtime-Änderung; hält den letzten guten Stand,
    wenn die Datei einmal unlesbar ist.
    """

    def __init__(self, candidates: list[str | Path]):
        self.paths: list[Path] = [Path(p) for p in candidates if p]
        self._meta: dict[str, dict] = {}
        self._mtime: float | None = None
        self.path_used: str | None = None
        self.error: str | None = None

    def load(self) -> dict[str, dict]:
        for path in self.paths:
            if not path.is_file():
                continue
            try:
                mtime = path.stat().st_mtime
                if mtime == self._mtime and self._meta:
                    return self._meta
                payload = json.loads(path.read_text(encoding="utf-8"))
                meta: dict[str, dict] = {}
                for city_key, stset in (payload.get("sets") or {}).items():
                    # Der Pi arbeitet im Betrieb oft mit kurzen Set-Keys
                    # (z. B. FRA/GT), während ältere Dateien als Label den
                    # ausgeschriebenen Ort tragen. Beides ist eine gültige
                    # Identität: der sichtbare Text darf „Frankfurt“ sein,
                    # der Filter oben muss aber auch den stabilen Key
                    # „FRA“ anbieten und akzeptieren.
                    city_key = str(city_key).strip()
                    city_label = str(stset.get("label") or city_key).strip()
                    for st in stset.get("stations") or []:
                        uid = st.get("uuid")
                        if not uid:
                            continue
                        lat, lon = st.get("lat"), st.get("lon")
                        maps = st.get("maps")
                        if not maps and is_number(lat) and is_number(lon):
                            maps = (
                                "https://www.google.com/maps/dir/?api=1&"
                                f"destination={lat:.6f},{lon:.6f}"
                            )
                        meta[uid] = {
                            "name": st.get("name") or "",
                            "brand": st.get("brand") or "",
                            "group": st.get("group") or "",
                            "lat": lat,
                            "lon": lon,
                            "dist_km": st.get("dist_km"),
                            "drive_min": st.get("drive_min"),
                            "maps": maps,
                            "city": city_label,
                            "city_key": city_key or city_label,
                            "city_label": city_label,
                        }
                self._meta, self._mtime = meta, mtime
                self.path_used = str(path)
                self.error = None
                return self._meta
            except (OSError, json.JSONDecodeError) as exc:
                self.error = f"polling.json unlesbar ({path}): {exc}"
        if self._meta:
            return self._meta
        self.error = self.error or "polling.json nicht gefunden (Stationennamen fehlen)"
        return self._meta


# ---------------------------------------------------------------------------
# Live-Preise aus dem RAM-Puffer (JSONL)
# ---------------------------------------------------------------------------


def read_snapshots(
    poll_dir: Path, days_back: int = SNAPSHOT_DAYS_BACK
) -> dict[str, dict]:
    """Leset die letzten Tag-Dateien und liefert je Station den NEUESTEN Stand.

    Mehrere Stadtsets schreiben abwechselnd in dieselbe Datei; jede Station
    behält ihren eigenen Zeitstempel (je Zeile ein Snapshot einer Stadt).
    """
    today = datetime.now().date()
    files: list[Path] = []
    for i in range(days_back + 1):
        day = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        path = poll_dir / f"{day}.jsonl"
        if path.is_file():
            files.append(path)
    best: dict[str, dict] = {}
    for path in files:  # älteste zuerst; neuere Zeilen überschreiben
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                snap = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(snap, dict):
                continue
            fetched = parse_ts(snap.get("fetched_at"))
            if fetched is None:
                continue
            prices = snap.get("prices")
            if not isinstance(prices, dict):
                continue
            city = snap.get("city") or ""
            for uid, rec in prices.items():
                if not isinstance(rec, dict):
                    continue
                prev = best.get(uid)
                if prev is not None and prev["_fetched"] >= fetched:
                    continue
                best[uid] = {
                    "station_id": uid,
                    "status": rec.get("status") or "no prices",
                    "e5": rec.get("e5") if is_number(rec.get("e5")) else None,
                    "e10": rec.get("e10") if is_number(rec.get("e10")) else None,
                    "diesel": rec.get("diesel")
                    if is_number(rec.get("diesel"))
                    else None,
                    "city": city,
                    "fetched_at": fetched.isoformat(),
                    "_fetched": fetched,
                }
    return best


def local_tz():
    """IANA-Zeitzone des Systems (Pi/NAS: typischerweise Europe/Berlin).

    ``datetime.now().astimezone().tzinfo`` allein wäre nur der *aktuelle*
    feste Offset und wüsste im Juli nichts von der Winterzeit. TZ,
    ``/etc/timezone`` und ``/etc/localtime`` liefern dagegen die benannte
    Zone mit ihren DST-Regeln. Der Offset-Fallback gilt nur, wenn das System
    keinen lesbaren Zonennamen anbietet.
    """
    candidates: list[str] = []
    configured = os.environ.get("TZ", "").strip()
    if configured:
        candidates.append(configured.removeprefix(":"))
    try:
        candidates.append(Path("/etc/timezone").read_text(encoding="utf-8").strip())
    except OSError:
        pass
    try:
        localtime = Path("/etc/localtime").resolve()
        candidates.append(localtime.relative_to("/usr/share/zoneinfo").as_posix())
    except (OSError, ValueError):
        pass
    for candidate in candidates:
        if not candidate or candidate.startswith("/"):
            continue
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return datetime.now().astimezone().tzinfo or timezone.utc


def read_series(
    poll_dir: Path, uid: str, fuel: str, now: datetime | None = None
) -> dict:
    """Verlauf der **letzten 24 Stunden** (Ortszeit-Stunden) für EINE Station.

    Rollendes Fenster statt 06–24-Uhr-Tagessicht: Der Streifen hat
    ``SERIES_WINDOW_HOURS + 1`` (25) Zellen — die absoluten Stunden von
    ``jetzt − 24 h`` (auf die Stunde gerundet) bis zur laufenden Stunde,
    jeweils mit lokaler Datums-/Offset-Anzeige. Die
    Nachtstunden 00–05:59 gehören damit genauso dazu wie jeder andere Teil
    des Tages. Gelesen werden dieselben JSONL-Tag-Dateien wie in
    ``read_snapshots``; pro Zelle zählt die letzte **offene** Meldung für
    ``fuel``, sonst ``null`` — der Streifen erfindet keine Preise
    (Ehrlichkeits-Regel) und verbindet Lücken nicht. Meldungen vor dem
    Fenster oder in einer späteren Stunde als ``now`` fallen außerhalb jeder
    Zelle und bleiben draußen.

    ``day_min``/``day_max`` sind die echten beobachteten Extrema über **alle**
    gültigen offenen Meldungen im Fenster (Feldnamen aus der Tagessicht
    beibehalten, Bedeutung: Fenster-Tief/-Hoch). ``last_reported_price``
    benennt die letzte Meldung ehrlich mit Alter — es gibt keinen „Jetzt“-
    Preis.

    Rückgabe (bewusst nur die angefragte Station, damit der Payload klein
    bleibt): ``hours`` (25 Zellen mit ``date``, ``hour``, ``start``, ``value``,
    ``at``), ``window`` (``from``/``to``), ``day_min``/``day_max`` sowie
    ``last_reported_price``. ``start`` disambiguiert auch die DST-Fold-Stunde.
    ``now`` ist nur für Tests setzbar; ohne Wert gilt die laufende Uhr.
    """
    if now is None:
        now = utcnow()
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    tz = local_tz()
    now_local = now.astimezone(tz)
    # Stunden werden absolut in UTC gezählt, nicht als Wanduhrzeit addiert:
    # Sonst entsteht im Frühjahr eine nicht existierende 02:00-Zelle und im
    # Herbst überschreibt die zweite 02:00-Stunde die erste. Lokale Datum /
    # Offset-Angaben entstehen erst durch die Umrechnung jeder UTC-Grenze.
    now_utc = now.astimezone(timezone.utc)
    current_hour_utc = now_utc.replace(minute=0, second=0, microsecond=0)
    first_utc = current_hour_utc - timedelta(hours=SERIES_WINDOW_HOURS)
    bucket_starts_utc = [
        first_utc + timedelta(hours=k) for k in range(SERIES_WINDOW_HOURS + 1)
    ]
    bucket_starts = [start.astimezone(tz) for start in bucket_starts_utc]
    first_local = bucket_starts[0]
    bucket_keys = {start: i for i, start in enumerate(bucket_starts_utc)}
    # Auch die Kalendertage aller Zellen lesen: Rund um eine Zeitumstellung
    # kann ein 24-h-Fenster drei Datumswerte berühren (Vortag, kürzerer /
    # längerer Umstellungstag, Folgetag). Nur erste/letzte Datei zu lesen
    # würde sonst den kompletten mittleren Tag verlieren.
    days = sorted({start.date() for start in bucket_starts})
    slots: dict[int, dict] = {}
    reports: list[dict] = []  # alle Fenster-Meldungen — Extrema + letzte Meldung
    for day in days:
        path = poll_dir / f"{day.strftime('%Y-%m-%d')}.jsonl"
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                snap = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(snap, dict):
                continue
            fetched = parse_ts(snap.get("fetched_at"))
            prices = snap.get("prices")
            if fetched is None or not isinstance(prices, dict):
                continue
            rec = prices.get(uid)
            if not isinstance(rec, dict) or rec.get("status") != "open":
                continue
            value = rec.get(fuel)
            if not is_number(value):
                continue
            local = fetched.astimezone(tz)
            fetched_utc = fetched.astimezone(timezone.utc)
            hour_start_utc = fetched_utc.replace(minute=0, second=0, microsecond=0)
            idx = bucket_keys.get(hour_start_utc)
            if idx is None:
                continue  # außerhalb des Fensters (älter als 24 h, spätere Stunde)
            point = {
                "hour": f"{local.hour:02d}",
                "date": local.strftime("%Y-%m-%d"),
                "value": round(float(value), 3),
                "at": fetched.isoformat(),
                "time": local.strftime("%H:%M"),
                "_at": fetched,
            }
            reports.append(point)
            prev = slots.get(idx)
            if prev is None or prev["_at"] <= fetched:
                slots[idx] = point
    hours: list[dict] = []
    for idx, start in enumerate(bucket_starts):
        rec = slots.get(idx)
        cell = {
            "hour": f"{start.hour:02d}",
            "date": start.strftime("%Y-%m-%d"),
            "start": start.isoformat(),
            "value": rec["value"] if rec else None,
            "at": rec["at"] if rec else None,
        }
        hours.append(cell)

    day_min, day_max, last_reported = read_model.day_extremes(reports)
    if last_reported is not None:
        last_ts = parse_ts(last_reported.get("timestamp"))
        age = read_model.age_minutes(last_ts, now)
        last_reported = {
            **last_reported,
            "age_minutes": round(age, 1) if age is not None else None,
        }
    return {
        "station_id": uid,
        "fuel": fuel,
        "day": now_local.date().isoformat(),
        "window": {"from": first_local.isoformat(), "to": now.isoformat()},
        "generated_at": utcnow().isoformat(),
        "hours": hours,
        "day_min": day_min,
        "day_max": day_max,
        "last_reported_price": last_reported,
    }


def build_stations(
    best: dict[str, dict], meta: dict[str, dict], now: datetime | None = None
) -> list[dict]:
    """Merged Stationenliste (alle Treibstoffe, echtes Datenalter).

    Jede Station trägt ihren eigenen ``last_seen_ts``; ``age_minutes`` wird
    dynamisch gegen ``now`` gerechnet (nicht eingefroren bis zum nächsten
    Poll). ``fresh`` gilt bis FRESH_MAX_MIN, ``freshness`` kennzeichnet für
    das Frontend grün/amber/grau."""
    now = now or utcnow()
    out: list[dict] = []
    for uid, rec in best.items():
        m = meta.get(uid, {})
        age = read_model.age_minutes(rec["_fetched"], now)
        fetched_iso = rec["fetched_at"]
        out.append(
            {
                "station_id": uid,
                "name": m.get("name") or uid,
                "brand": m.get("brand", ""),
                "group": m.get("group", ""),
                "city": rec.get("city") or m.get("city_label") or m.get("city", ""),
                "city_key": m.get("city_key") or rec.get("city") or m.get("city", ""),
                "city_label": m.get("city_label")
                or rec.get("city")
                or m.get("city", ""),
                "status": rec["status"],
                "e5": rec["e5"],
                "e10": rec["e10"],
                "diesel": rec["diesel"],
                "lat": m.get("lat"),
                "lon": m.get("lon"),
                "dist_km": m.get("dist_km"),
                "drive_min": m.get("drive_min"),
                "maps_url": m.get("maps"),
                "fetched_at": fetched_iso,
                "last_seen_ts": fetched_iso,
                "age_minutes": round(age, 1) if age is not None else None,
                "fresh": age is not None and 0 <= age <= FRESH_MAX_MIN,
                "freshness": read_model.freshness_bucket(rec["status"], age),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Gecachte Prognosen
# ---------------------------------------------------------------------------


def load_forecasts(cache_file: Path) -> dict | None:
    if not cache_file.is_file():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def forecast_valid_for_display(package: dict | None, row: dict, now: datetime) -> bool:
    """Conservative cached-data validity; explicitly NOT decision readiness.

    Align with the NAS's 24-hour model age bound, require a non-stale origin
    and active calibration plus green rolling coverage. Missing evidence is
    not green. The NAS cache does not include personal constraints or a signed
    action envelope, so even valid display data never authorize an action.

    The graded reasons behind this boolean come from
    ``read_model.classify_forecast`` (``no_calibration``, ``low_coverage``,
    ``stale_forecast``, ``missing_points``) — the API surfaces them as
    ``validity``/``validity_reasons`` instead of a blanket verdict.
    """
    return bool(read_model.classify_forecast(package, row, now)["valid_for_display"])


def summarize_forecast(
    points: list[dict] | None, now: datetime, current_price: float | None
) -> dict | None:
    """Descriptive quantiles only: no CDF, savings or locally selected window.

    Marginal quantiles do not specify a distribution of window minima. In
    particular, a positive-part gain is not a signed expected net saving.
    ``current_price`` remains a compatibility argument, never a decision input.
    """
    future = []
    for point in read_model.valid_display_points(points, now):
        ts = point["_at"]
        local = ts.astimezone(local_tz())
        future.append(
            {
                "at": point["timestamp"],
                "time": local.strftime("%H:%M"),
                "date": local.strftime("%Y-%m-%d"),
                "q025": point["q025"],
                "q50": point["q50"],
                "q975": point["q975"],
            }
        )
    if not future:
        return None
    return {
        "timeline": future,
        "min_q50": min(point["q50"] for point in future),
        "max_q50": max(point["q50"] for point in future),
        "points": len(future),
    }


# ---------------------------------------------------------------------------
# NAS-Erreichbarkeit + Proxy
# ---------------------------------------------------------------------------


def read_bounded_response(resp, limit: int) -> bytes:
    """Read a complete, bounded response before committing downstream headers.

    Missing Content-Length is legal (chunked / close-delimited). A declared
    length must match; a truncated response must never look like success.
    """
    declared = resp.headers.get("Content-Length")
    length = int(declared) if declared is not None else None
    if length is not None and not 0 <= length <= limit:
        raise ValueError("response_length")
    body = resp.read(limit + 1)
    if len(body) > limit or (length is not None and len(body) != length):
        raise ValueError("response_length")
    return body


def stations_ready(data) -> bool:
    """A well-framed 200 can still carry a database/collector failure."""
    return (
        isinstance(data, dict)
        and isinstance(data.get("stations"), list)
        and isinstance(data.get("cities"), list)
        and all(isinstance(city, str) for city in data["cities"])
        and data.get("connection_error") is None
        and not data.get("error_code")
        and all(
            isinstance(row, dict) and isinstance(row.get("station_id"), str)
            for row in data["stations"]
        )
    )


STATE_HINTS = {
    "nas_ready": "NAS bereit — die vollständige Ansicht ist verfügbar.",
    "nas_degraded": "NAS antwortet, aber die Fach-API ist nicht bereit — lokale Preise bleiben verfügbar.",
    "pi_prices_only": "Nur lokale Preise — keine Tank- oder Warteempfehlung.",
    "pi_forecast_valid": "Lokale Preise und gültige Prognosedaten — keine Aktionsfreigabe.",
    "recovering": "NAS kehrt zurück — die Bereitschaft wird erneut geprüft.",
}


class NasState:
    """Single-flight readiness with ordered failures and recovery hysteresis.

    Initial success may serve the NAS immediately. After a failure, two
    successful probes separated by recovery_interval are required. A proxy
    failure invalidates an older in-flight probe (revision fence).
    """

    def __init__(
        self,
        base_url: str | None,
        health_url: str | None = None,
        ttl_online: float = HEALTH_TTL_ONLINE_S,
        ttl_offline: float = HEALTH_TTL_OFFLINE_S,
        timeout: float = NAS_CHECK_TIMEOUT_S,
        recovery_interval: float = 2.0,
    ):
        self.base_url = base_url
        self.health_url = health_url or (
            f"{base_url}/api/v1/health" if base_url else None
        )
        self.ttl_online, self.ttl_offline = ttl_online, ttl_offline
        self.timeout, self.recovery_interval = timeout, recovery_interval
        self._lock = threading.Condition()
        self._probing = False
        self._revision = 0
        self._needs_recovery = False
        self._recovery_at: float | None = None
        self.online: bool | None = None
        self.checked_at = 0.0
        self.checked_at_iso: str | None = None
        self.last_error: str | None = None
        self.state = "pi_prices_only"

    def _probe(self) -> tuple[bool, str | None]:
        stage = "health"
        try:
            for url, key in (
                (self.health_url, "app"),
                (f"{self.base_url}/api/v1/stations?fuel=e10", "stations"),
            ):
                stage = "health" if key == "app" else "api"
                with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                    data = json.loads(read_bounded_response(resp, 2 * 1024 * 1024))
                    valid = (
                        isinstance(data, dict) and data.get("app") == "online"
                        if key == "app"
                        else stations_ready(data)
                    )
                    if resp.status != 200 or not valid:
                        return False, f"{stage}:invalid_payload"
            return True, None
        except Exception as exc:
            return False, f"{stage}:{type(exc).__name__}"

    def is_online(self, force: bool = False) -> bool:
        if not self.base_url:
            return False
        with self._lock:
            if self._probing:
                # Simultaneous forced probes join this one, not another round.
                self._lock.wait_for(lambda: not self._probing)
                return bool(self.online)
            now = time.monotonic()
            ttl = (
                self.recovery_interval
                if self.state == "recovering"
                else (self.ttl_online if self.online else self.ttl_offline)
            )
            if not force and self.online is not None and now - self.checked_at < ttl:
                return bool(self.online)
            self._probing = True
            revision = self._revision
        try:
            ok, error = self._probe()
        except Exception as exc:
            ok, error = False, f"health:{type(exc).__name__}"
        with self._lock:
            if revision == self._revision:
                now = time.monotonic()
                self.checked_at, self.checked_at_iso = now, utcnow().isoformat()
                self.last_error = error
                if not ok:
                    self._fail(error or "probe_failed")
                elif self._needs_recovery:
                    if self._recovery_at is None:
                        self._recovery_at = now
                    elif now - self._recovery_at >= self.recovery_interval:
                        self._needs_recovery = False
                    self.online = not self._needs_recovery
                    self.state = "nas_ready" if self.online else "recovering"
                else:
                    self.online, self.state = True, "nas_ready"
            self._probing = False
            self._lock.notify_all()
            return bool(self.online)

    def _fail(self, reason: str):
        self.online = False
        self.last_error = reason
        self._needs_recovery = True
        self._recovery_at = None
        self.state = (
            "nas_degraded"
            if reason.startswith(("api:", "proxy:"))
            else "pi_prices_only"
        )

    def mark_offline(self, reason: str):
        with self._lock:
            self._revision += 1
            self._fail(reason)
            self.checked_at, self.checked_at_iso = (
                time.monotonic(),
                utcnow().isoformat(),
            )

    def info(self) -> dict:
        with self._lock:
            return {
                "configured": bool(self.base_url),
                "online": bool(self.online) if self.base_url else False,
                "state": self.state,
                "hint": STATE_HINTS[self.state],
                "last_check": self.checked_at_iso,
                "error": self.last_error,
            }


# ---------------------------------------------------------------------------
# Kontext (geteilter Zustand)
# ---------------------------------------------------------------------------


class Context:
    def __init__(
        self,
        *,
        poll_dir: str | Path,
        cache_file: str | Path,
        meta_candidates: list[str | Path],
        template_dir: str | Path,
        nas_base: str | None = None,
        nas_health: str | None = None,
        force_fallback: bool = False,
        nas_state: NasState | None = None,
        proxy_timeout: float = PROXY_TIMEOUT_S,
        snapshot_ttl: float = SNAPSHOT_TTL_S,
    ):
        self.poll_dir = Path(poll_dir)
        self.cache_file = Path(cache_file)
        self.meta = StationMeta(meta_candidates)
        self.template_dir = Path(template_dir)
        self.force_fallback = force_fallback
        self.proxy_timeout = proxy_timeout
        self.snapshot_ttl = snapshot_ttl
        self.nas = nas_state or NasState(nas_base, nas_health)
        self._snapshot_lock = threading.Lock()
        self._snapshot: dict | None = None
        self._snapshot_at = 0.0

    def failover_info(self) -> dict:
        snapshot = self.snapshot()
        package = snapshot["forecasts"] or {}
        rows = package.get("forecasts") or []
        valid = isinstance(rows, list) and any(
            isinstance(row, dict) and forecast_valid_for_display(package, row, utcnow())
            for row in rows
        )
        data_state = "pi_forecast_valid" if valid else "pi_prices_only"
        nas = self.nas.info()
        state = data_state if nas["state"] == "pi_prices_only" else nas["state"]
        return {
            "state": state,
            "hint": STATE_HINTS[state],
            "data_state": data_state,
            "decision_ready": False,
            "api_contract": "pi-v1",
        }

    def snapshot(self, force: bool = False) -> dict:
        """Puffer-Stand, kurz zwischengespeichert (SNAPSHOT_TTL_S).

        Ein GUI-Refresh fragt vier Endpunkte parallel ab — ohne Cache liest
        jeder den kompletten Puffer neu. Der Cache hält den Stand deshalb 5 s;
        der Collector tickt alle 5 min, die Frische bleibt also unberührt.

        Der Aufbau läuft **innerhalb** des Locks: nur so wird aus vier
        gleichzeitigen Anfragen wirklich ein Read pro Zyklus. Der Puffer liegt
        in /dev/shm, der kritische Abschnitt ist Millisekunden kurz.
        """
        with self._snapshot_lock:
            if (
                not force
                and self._snapshot is not None
                and time.monotonic() - self._snapshot_at < self.snapshot_ttl
            ):
                return self._snapshot
            meta = self.meta.load()
            best = read_snapshots(self.poll_dir)
            snapshot = {
                "stations": build_stations(best, meta),
                "forecasts": load_forecasts(self.cache_file),
                "meta_path": self.meta.path_used,
                "meta_error": self.meta.error,
            }
            self._snapshot, self._snapshot_at = snapshot, time.monotonic()
            return snapshot


# ---------------------------------------------------------------------------
# HTTP-Server
# ---------------------------------------------------------------------------


def _json_bytes(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode(
        "utf-8"
    )


def make_server(ctx: Context, host: str = "0.0.0.0", port: int = 8000):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"TankAppRP2/{VERSION}"
        protocol_version = "HTTP/1.1"

        # -- Basis ----------------------------------------------------------
        def log_message(self, fmt, *args):
            print(
                f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] "
                f"{self.address_string()} {fmt % args}",
                flush=True,
            )

        def _begin(self):
            """Requestmessung zurücksetzen und Request-ID festlegen (A21-B2.1).

            Die ID wird vom Client übernommen (erlaubter Zeichenvorrat),
            sonst erzeugt; im Proxyfall reicht der Pi sie an die NAS durch,
            damit beide Antworten dieselbe Korrelation tragen.
            """
            self._response_started = False
            self._request_started = time.monotonic()
            self._request_id = (
                sanitize_request_id(self.headers.get("X-Request-ID"))
                or new_request_id()
            )
            self._nas_process_time = None
            self._nas_server_timing = None
            self._proxy_seconds = None

        def end_headers(self):
            self._response_started = True
            # A21-B2.1: Pi-Zeit, NAS-Zeit und Proxywartezeit getrennt nennen.
            # ``X-Process-Time`` bleibt die Bearbeitung **dieses** Geräts; die
            # NAS-Zahl fährt unter eigenem Namen mit, sonst läse sich die
            # Proxywartezeit wie NAS-Rechenzeit.
            started = getattr(self, "_request_started", None)
            if started is not None:
                pi_seconds = time.monotonic() - started
                timing = [
                    f"pi_total;dur={pi_seconds * 1000.0:.3f};"
                    'desc="pi processing until head"'
                ]
                proxy_seconds = getattr(self, "_proxy_seconds", None)
                if proxy_seconds is not None:
                    timing.append(
                        "pi_proxy;dur="
                        f"{proxy_seconds * 1000.0:.3f};"
                        'desc="pi waiting for nas"'
                    )
                nas_timing = getattr(self, "_nas_server_timing", None)
                timing.extend(_prefix_server_timing(nas_timing, "nas_"))
                self.send_header("X-Process-Time", f"{pi_seconds:.6f}")
                self.send_header("Server-Timing", ", ".join(timing))
                nas_process_time = getattr(self, "_nas_process_time", None)
                if nas_process_time:
                    self.send_header("X-TankApp-NAS-Process-Time", nas_process_time)
                if nas_timing:
                    self.send_header("X-TankApp-NAS-Server-Timing", nas_timing)
            request_id = getattr(self, "_request_id", None)
            if request_id:
                self.send_header("X-Request-ID", request_id)
            super().end_headers()

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: dict | None = None,
        ):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-TankApp-Contract", "pi-v1")
            self.send_header("Vary", "X-TankApp-UI, X-Force-Fallback")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)

        def _json(self, payload: dict, status: int = 200):
            self._send(status, _json_bytes(payload), "application/json; charset=utf-8")

        def _error(self, status: int, message: str):
            self._json({"error": message}, status=status)

        # -- Routing ---------------------------------------------------------
        def do_GET(self):
            self._begin()
            self._handle()

        def do_HEAD(self):
            self._begin()
            self._handle()

        # B4: Schreibaktionen (Beleg buchen, Intent, Profil, …) werden wie
        # GET transparent zur NAS weitergeleitet — die Pi-Adresse ist kein
        # read-only-Einstiegspunkt mehr. Der Fallback selbst hat keine
        # Schreibendpunkte; bei offline NAS antwortet die GUI ehrlich.
        def do_POST(self):
            self._handle_write()

        def do_PUT(self):
            self._handle_write()

        def do_DELETE(self):
            self._handle_write()

        def do_PATCH(self):
            self._handle_write()

        def _read_body(self) -> bytes | None:
            """Request-Body nach Content-Length; ``None`` = Limit überschritten."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if length > MAX_PROXY_BODY:
                return None
            return self.rfile.read(length) if length > 0 else b""

        def _handle_write(self):
            self._begin()
            try:
                url = urllib.parse.urlsplit(self.path)
                # Body immer zuerst lesen: Keep-Alive-Verbindung bleibt
                # sauber, egal ob weitergeleitet oder lokal geantwortet.
                body = self._read_body()
                if body is None:
                    self._error(413, "Payload zu groß (Proxy-Limit 32 MiB).")
                    return
                query = urllib.parse.parse_qs(url.query)
                force_fb = (
                    ctx.force_fallback
                    or "fallback" in query
                    or self.headers.get("X-Force-Fallback") == "1"
                )
                if not force_fb and ctx.nas.base_url and ctx.nas.is_online():
                    if self._proxy(body):
                        return
                if url.path.startswith("/api/"):
                    self._error(
                        503,
                        "NAS nicht bereit — der Fallback ist nur lesend. "
                        "Vorgemerkte Belege werden nach bestätigter Rückkehr nachgereicht.",
                    )
                else:
                    self._error(405, "Methode wird hier nicht unterstützt.")
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:  # Server bleibt laufen
                if self._response_started:
                    self.close_connection = True
                    return
                try:
                    self._error(500, f"interner Fehler: {type(exc).__name__}")
                except Exception:
                    pass

        def _handle(self):
            try:
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                force_fb = (
                    ctx.force_fallback
                    or "fallback" in query
                    or self.headers.get("X-Force-Fallback") == "1"
                )
                ui_contract = self.headers.get("X-TankApp-UI")
                if ui_contract not in (None, "pi-v1", "nas-v1"):
                    self._error(
                        409, "API-Modus unbekannt — die Ansicht benötigt ein Update."
                    )
                    return
                force_fb = force_fb or ui_contract == "pi-v1"
                # nas-check ist ein RP2-eigener Steuer-Endpunkt (kein NAS-API-
                # Pfad) und wird daher auch im Proxy-Modus lokal beantwortet.
                if url.path == "/api/v1/nas-check":
                    self._api(url.path, query)
                    return
                # Dedicated local asset namespace: an open Pi tab must still
                # load its chunks when the NAS recovers during page loading.
                if url.path.startswith("/pi-assets/"):
                    self._static(url.path)
                    return
                if not force_fb and ctx.nas.base_url and ctx.nas.is_online():
                    if self._proxy():
                        return
                    # Proxy fehlgeschlagen -> NAS als offline markiert, Fallback senden
                if url.path.startswith("/api/"):
                    # Only stations share a schema. In particular series,
                    # health and decide MUST NOT change shape in a NAS tab.
                    if ui_contract == "nas-v1" and url.path != "/api/v1/stations":
                        self._error(
                            503,
                            "NAS nicht bereit — die Ansicht bleibt erhalten; lokale Preise sind verfügbar.",
                        )
                        return
                    if url.path == "/api/v1/health":
                        ctx.nas.is_online()
                    self._api(url.path, query)
                elif url.path in ("/", "/index.html"):
                    self._index()
                else:
                    self._static(url.path)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as exc:  # Server bleibt laufen
                if self._response_started:
                    self.close_connection = True
                    return
                try:
                    self._error(500, f"interner Fehler: {type(exc).__name__}")
                except Exception:
                    pass

        # -- NAS-Proxy -------------------------------------------------------
        def _proxy(self, body: bytes | None = None) -> bool:
            """Buffer and verify upstream completely; never retry a started reply.

            No write is replayed here. A lost write acknowledgement remains a
            retryable 503 for the idempotent browser outbox, never a Pi write.
            4xx/304 keep their auth/cache semantics rather than being hidden.
            """
            target = ctx.nas.base_url + self.path
            response_received = False
            try:
                headers = {}
                for name in (
                    "Authorization",
                    "If-None-Match",
                    "If-Modified-Since",
                    "Accept-Encoding",
                    "Accept",
                    "Content-Type",
                ):
                    value = self.headers.get(name)
                    if value:
                        headers[name] = value
                if body is None:
                    headers.pop("Content-Type", None)
                # A21-B2.1: Dieselbe Request-ID an die NAS — direkte und
                # durchgereichte Antwort sind damit korrelierbar.
                headers["X-Request-ID"] = (
                    getattr(self, "_request_id", None) or new_request_id()
                )
                req = urllib.request.Request(
                    target, method=self.command, data=body, headers=headers
                )
                upstream_started = time.monotonic()
                try:
                    response = urllib.request.urlopen(req, timeout=ctx.proxy_timeout)
                except urllib.error.HTTPError as exc:
                    response = exc
                with response as resp:
                    response_received = True
                    status = resp.status
                    # Die Wartezeit auf die NAS wird **am Ende** gestellt (sie
                    # enthält das Lesen der Antwort); die Diagnoseheader der
                    # NAS werden unverändert übernommen.
                    self._nas_process_time = resp.headers.get("X-Process-Time")
                    self._nas_server_timing = resp.headers.get("Server-Timing")
                    nas_request_id = sanitize_request_id(
                        resp.headers.get("X-Request-ID")
                    )
                    if nas_request_id:
                        self._request_id = nas_request_id
                    if status >= 500 and self.command in ("GET", "HEAD"):
                        raise ValueError(f"http_{status}")
                    payload = (
                        b""
                        if self.command == "HEAD" or status == 304
                        else read_bounded_response(resp, MAX_PROXY_BODY)
                    )
                    path = urllib.parse.urlsplit(self.path).path
                    json_endpoint = path in {
                        "/api/v1/health",
                        "/api/v1/stations",
                        "/api/v1/overview",
                        "/api/v1/decide",
                        "/api/v1/series",
                        "/api/v1/forecast",
                        "/api/v1/last_forecasts",
                    }
                    if self.command != "HEAD" and status == 200 and json_endpoint:
                        decoded = payload
                        if resp.headers.get("Content-Encoding") == "gzip":
                            with gzip.GzipFile(fileobj=io.BytesIO(payload)) as zipped:
                                decoded = zipped.read(MAX_PROXY_BODY + 1)
                        if len(decoded) > MAX_PROXY_BODY:
                            raise ValueError("api_payload")
                        data = json.loads(decoded)
                        if not isinstance(data, dict):
                            raise ValueError("api_payload")
                        if path == "/api/v1/stations" and not stations_ready(data):
                            raise ValueError("stations_not_ready")
                        if path == "/api/v1/health" and data.get("app") != "online":
                            raise ValueError("health_not_ready")
                    forwarded = {
                        name: resp.headers[name]
                        for name in (
                            "Content-Type",
                            "Content-Encoding",
                            "Cache-Control",
                            "ETag",
                            "Last-Modified",
                            "Vary",
                            "X-Content-Type-Options",
                            "X-Frame-Options",
                            "Content-Security-Policy",
                            "Referrer-Policy",
                            "WWW-Authenticate",
                            "Retry-After",
                        )
                        if resp.headers.get(name) is not None
                    }
                    # HEAD/304 length is the selected representation length,
                    # not the (empty) transfer body. Otherwise normalize framing.
                    length = (
                        resp.headers.get("Content-Length")
                        if self.command == "HEAD" or status == 304
                        else str(len(payload))
                    )
                    if length is not None:
                        if int(length) < 0:
                            raise ValueError("response_length")
                        forwarded["Content-Length"] = length
                    if status >= 500:
                        # A complete write rejection is not a lost ACK. Keep
                        # its error_code (e.g. store_corrupted) so Batch 1's
                        # outbox can distinguish permanent rejection from retry.
                        ctx.nas.mark_offline(f"api:http_{status}")
                    forwarded["Vary"] = ", ".join(
                        filter(
                            None,
                            (forwarded.get("Vary"), "X-TankApp-UI, X-Force-Fallback"),
                        )
                    )
            except Exception as exc:
                stage = "proxy" if response_received else "transport"
                ctx.nas.mark_offline(f"{stage}:{type(exc).__name__}")
                return False
            # A21-B2.1: Proxywartezeit = Zeit, bis die NAS-Antwort vollständig
            # gepuffert und geprüft ist. Sie wird **separat** ausgewiesen
            # (``pi_proxy``), nicht in die NAS-Zeit gerechnet.
            self._proxy_seconds = time.monotonic() - upstream_started
            # Nothing in this phase is allowed to return False: the response
            # has been selected. A client write failure closes the connection.
            self.send_response(status)
            for name, value in forwarded.items():
                self.send_header(name, value)
            self.send_header("X-TankApp-Proxy", "nas")
            self.send_header("X-TankApp-Contract", "nas-v1")
            self.end_headers()
            if payload:
                self.wfile.write(payload)
            return True

        # -- Fallback: Hauptseite ---------------------------------------------
        def _index(self):
            """Einstieg: das gebaute React-Bundle der Leseausgabe.

            Die eingebettete Notfall-GUI gibt es seit v6.0 nicht mehr — ein
            fehlendes Bundle ist ein Deploy-Fehler und bekommt einen
            ehrlichen 503 mit Bauanleitung statt einer still veralteten UI.
            Die JSON-API unter /api/v1/… läuft trotzdem.
            """
            index = ctx.template_dir / "index.html"
            try:
                html = index.read_bytes()
            except OSError:
                self._send(
                    503,
                    _READ_EDITION_MISSING_HTML.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
                return
            self._send(200, html, "text/html; charset=utf-8")

        def _static(self, path: str):
            decoded = urllib.parse.unquote(path)
            if decoded != path:
                path = decoded
            candidate = (ctx.template_dir / path.lstrip("/")).resolve()
            if (
                not candidate.is_relative_to(ctx.template_dir.resolve())
                or not candidate.is_file()
            ):
                self._error(404, "nicht gefunden")
                return
            ctype = {
                ".css": "text/css",
                ".js": "text/javascript",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon",
                ".json": "application/json",
            }.get(candidate.suffix.lower(), "application/octet-stream")
            self._send(
                200,
                candidate.read_bytes(),
                f"{ctype}; charset=utf-8"
                if candidate.suffix in (".css", ".js", ".json")
                else ctype,
            )

        # -- Fallback: API ------------------------------------------------------
        def _api(self, path: str, query: dict):
            if path == "/api/v1/health":
                self._api_health()
            elif path == "/api/v1/stations":
                self._api_stations(query)
            elif path == "/api/v1/forecasts":
                self._api_forecasts(query)
            elif path == "/api/v1/decide":
                self._api_decide(query)
            elif path == "/api/v1/series":
                self._api_series(query)
            elif path == "/api/v1/nas-check":
                online = ctx.nas.is_online(force=True)
                info = ctx.nas.info()
                self._json(
                    {
                        "online": online,
                        "nas": info,
                        "failover": ctx.failover_info(),
                        "hint": (
                            "NAS bereit — „NAS-Ansicht öffnen“ wechselt die Oberfläche."
                            if online
                            else info["hint"]
                        ),
                    }
                )
            else:
                self._error(404, "Endpunkt unbekannt")

        @staticmethod
        def _city(query: dict) -> str | None:
            """Normalisierte Stadtfilterung; leer bedeutet alle Städte."""
            values = query.get("city", [])
            value = values[0].strip() if values else ""
            return value or None

        @staticmethod
        def _filter_city(rows: list[dict], city: str | None) -> list[dict]:
            if not city:
                return rows
            wanted = city.casefold()
            return [
                row
                for row in rows
                if wanted
                in {
                    str(row.get("city", "")).casefold(),
                    str(row.get("city_key", "")).casefold(),
                    str(row.get("city_label", "")).casefold(),
                }
            ]

        @staticmethod
        def _city_options(rows: list[dict]) -> list[dict]:
            """Filteroptionen: stabiler Set-Key als Wert, Label als Hilfe.

            `cities` bleibt aus Kompatibilitätsgründen eine Stringliste. Das
            neue Feld `city_options` gibt dem Template zusätzlich den Wert, den
            die API sicher filtern kann (FRA/GT), auch wenn die Snapshots als
            sichtbares Label „Frankfurt“/„Gütersloh“ tragen.
            """
            by_value: dict[str, str] = {}
            for row in rows:
                label = str(row.get("city_label") or row.get("city") or "").strip()
                key = str(row.get("city_key") or row.get("city") or label).strip()
                value = key or label
                if not value:
                    continue
                by_value.setdefault(value, label or value)
            return [
                {"value": value, "label": label}
                for value, label in sorted(by_value.items(), key=lambda item: item[0])
            ]

        @staticmethod
        def _merge_city_options(*groups: list[dict]) -> list[dict]:
            """Optionslisten zusammenführen; der erste Wert je Key gewinnt.

            Reihenfolge der Gruppen = Priorität: Live-Zeilen vor dem
            Polling-Set. Ein Set, das noch keine Preise im Puffer hat, bleibt
            damit trotzdem wählbar.
            """
            by_value: dict[str, str] = {}
            for group in groups:
                for entry in group:
                    value = str(entry.get("value") or "").strip()
                    if not value:
                        continue
                    by_value.setdefault(value, str(entry.get("label") or "").strip())
            return [
                {"value": value, "label": label or value}
                for value, label in sorted(by_value.items(), key=lambda item: item[0])
            ]

        @staticmethod
        def _fuel(query: dict) -> str:
            values = query.get("fuel", ["e10"])
            fuel = values[0].lower() if values else "e10"
            return fuel if fuel in FUELS else "e10"

        def _api_health(self):
            snap = ctx.snapshot()
            stations = snap["stations"]
            forecasts = snap["forecasts"]
            # Dieselbe Herkunft wie beim NAS (`Data.health`): Die wählbaren
            # Städte stehen im Polling-Set, nicht nur in den Preiszeilen. Nach
            # einem Reboot ist der RAM-Puffer leer und ein noch nicht gepolltes
            # Set fehlt in den Zeilen — vorher schrumpfte das Dropdown dann auf
            # die Städte, für die gerade ein Preis vorlag.
            city_options = self._merge_city_options(
                self._city_options(stations),
                self._city_options(list(ctx.meta.load().values())),
            )
            cities = [entry["value"] for entry in city_options]
            price_now = utcnow()
            newest = None
            for st in stations:
                ts = parse_ts(st["fetched_at"])
                if ts and (newest is None or ts > newest):
                    newest = ts
            gen_ts = parse_ts(forecasts.get("generated_at")) if forecasts else None
            cached_ts = parse_ts(forecasts.get("_cached_at")) if forecasts else None
            with_names = sum(1 for st in stations if st["name"] != st["station_id"])
            self._json(
                {
                    "status": "fallback",
                    "version": VERSION,
                    "failover": ctx.failover_info(),
                    "cities": cities,
                    "city_options": city_options,
                    "fresh_max_minutes": FRESH_MAX_MIN,
                    "generated_at": price_now.isoformat(),
                    "nas": ctx.nas.info(),
                    "prices": {
                        "available": bool(stations),
                        "stations": len(stations),
                        "open": sum(1 for st in stations if st["status"] == "open"),
                        "fetched_at": newest.isoformat() if newest else None,
                        "age_minutes": max(
                            0.0,
                            round((price_now - newest).total_seconds() / 60.0, 1),
                        )
                        if newest
                        else None,
                        "meta_error": snap["meta_error"],
                        "stations_with_name": with_names,
                    },
                    "forecasts": {
                        "available": bool(forecasts and forecasts.get("forecasts")),
                        "count": (len(forecasts.get("forecasts") or []))
                        if forecasts
                        else 0,
                        "generated_at": forecasts.get("generated_at")
                        if forecasts
                        else None,
                        "cached_at": cached_ts.isoformat() if cached_ts else None,
                        "age_hours": max(
                            0.0,
                            round((price_now - gen_ts).total_seconds() / 3600.0, 1),
                        )
                        if gen_ts
                        else None,
                    },
                }
            )

        def _api_stations(self, query: dict):
            fuel = self._fuel(query)
            city = self._city(query)
            snap = ctx.snapshot()
            nas_client = self.headers.get("X-TankApp-UI") == "nas-v1"
            rows = self._filter_city(list(snap["stations"]), city)
            # Fresh-first-Ranking (read_model.rank_stations): frische offene
            # Angebote nach Preis aufsteigend; veraltete/geschlossene in der
            # Gruppe „older_closed“ mit — nie stillschweigend als bestes
            # aktuelles Angebot gewertet.
            rows = read_model.rank_stations(rows, fuel)
            out = []
            for s in rows:
                out.append(
                    {
                        **s,
                        "fuel": fuel,
                        "city": s["city_label"] if nas_client else s["city"],
                        "last_price": s.get(fuel),
                        "price": s.get(fuel)
                        if s["status"] == "open" and (s["fresh"] or not nas_client)
                        else None,
                        # O44: Die gebaute App (``web/dist``) liest je Zeile
                        # ``observed_at`` für Alter und Frische-Fußzeile; der
                        # Puffer führt den Poll-Zeitstempel als ``fetched_at``.
                        # Dieselbe Beobachtungszeit, zweiter Feldname — ohne
                        # sie stünde in der Oberfläche „Stand unbekannt“.
                        "observed_at": s.get("fetched_at"),
                    }
                )
            # O44: ``cities`` gehört in die Antwort, weil die gebaute App
            # daraus die aktive Stadt wählt und ihre Zeilen dann über
            # ``row.city`` filtert. Genannt werden deshalb die **Labels**,
            # die in den Zeilen stehen (das eigene Template nutzt weiter
            # ``city_options`` mit dem Set-Key als Wert).
            cities = list(
                dict.fromkeys(
                    str(s.get("city_label" if nas_client else "city") or "").strip()
                    for s in snap["stations"]
                    if str(s.get("city_label" if nas_client else "city") or "").strip()
                )
            )
            self._json(
                {
                    "generated_at": utcnow().isoformat(),
                    "fuel": fuel,
                    "cities": cities,
                    "fresh_minutes": FRESH_MAX_MIN,
                    "fresh_max_minutes": FRESH_MAX_MIN,
                    "connection_error": None,
                    "stations": out,
                    "groups": read_model.group_counts(out),
                    "fresh_prices": sum(
                        1 for s in out if s["fresh"] and s["price"] is not None
                    ),
                    "nas_status": "offline",
                    "source": "pi",
                    # Ehrlichkeit in der App-Form: Der Fallback kennt weder
                    # Kalibrierung noch Modell-Prognosen (die kommen aus dem
                    # RP2-Cache, nicht aus der Engine-Veröffentlichung).
                    "calibrated": False,
                    "decision_ready": False,
                }
            )

        def _api_forecasts(self, query: dict):
            fuel = self._fuel(query)
            city = self._city(query)
            snap = ctx.snapshot()
            forecasts = snap["forecasts"]
            forecast_rows = (
                forecasts.get("forecasts") if isinstance(forecasts, dict) else None
            )
            if forecasts is None or not isinstance(forecast_rows, list):
                self._json(
                    {
                        "available": False,
                        "count": 0,
                        "forecasts": [],
                        # Kein Cache hat drei mögliche Ursachen — statt die
                        # Schuld dem NAS zuzuschieben, auf das Log verweisen:
                        # NAS offline, fehlerhafte Antwort oder leerer /tmp
                        # nach Reboot.
                        "error": "Kein Prognose-Cache vorhanden — Ursache steht"
                        " im Cache-Log (/tmp/tankapp_cache/cache.log): NAS"
                        " offline, Fehler-Antwort oder Reboot. " + CACHE_REBOOT_HINT,
                    },
                    status=503,
                )
                return
            if not forecast_rows:
                # Cache existiert und ist valide — er enthält nur keine
                # Prognosen (z. B. hat das NAS aktuell keine geliefert). Das
                # ist kein fehlender Puffer und kein Reboot: 200 mit
                # ``available: false`` und einer eigenen Aussage, statt die
                # Meldung „Kein Prognose-Cache … Reboot“ auszugeben.
                gen_ts = parse_ts(forecasts.get("generated_at"))
                now = utcnow()
                self._json(
                    {
                        "available": False,
                        "fuel": fuel,
                        "count": 0,
                        "forecasts": [],
                        "generated_at": forecasts.get("generated_at"),
                        "cached_at": forecasts.get("_cached_at"),
                        "age_hours": max(
                            0.0, round((now - gen_ts).total_seconds() / 3600.0, 1)
                        )
                        if gen_ts
                        else None,
                        "error": "Prognose-Cache ist leer — das NAS hat zuletzt"
                        " keine Prognosen geliefert (Details im Cache-Log"
                        " /tmp/tankapp_cache/cache.log).",
                    }
                )
                return
            by_station = {
                s["station_id"]: s
                for s in self._filter_city(list(snap["stations"]), city)
            }
            # Strikter Stadt-/Aktivitätsfilter: Prognoseeinträge, deren
            # Station nicht zum aktiven Satz der gewählten Stadt gehört
            # (Fremdstadt, Set-Wechsel, Station ohne aktuellen Puffer),
            # werden verworfen — keine verwaisten Fremdstadt-Einträge.
            active_ids = set(by_station)
            now = utcnow()
            entries = []
            for fc in forecasts["forecasts"]:
                if not isinstance(fc, dict):
                    continue
                if str(fc.get("fuel", "")).lower() != fuel:
                    continue
                fc_station = fc.get("station_id")
                if fc_station not in active_ids:
                    continue
                st = by_station[fc_station]
                current = (
                    fc_price
                    if (fc_price := st.get(fuel)) is not None and st["status"] == "open"
                    else None
                )
                # Nur validierte Display-Punkte (24-h-Horizont, geordnete
                # Quantile, zeitsortiert) verlassen den Server — unveränderte
                # Durchreichung roher Cache-Punkte zeigte Müll-Zeilen neben
                # einem gültigen Modellstand. Die Anzeige darf genau das
                # zeigen, was geprüft wurde.
                display_points = [
                    {
                        "timestamp": point["timestamp"],
                        "q025": point["q025"],
                        "q50": point["q50"],
                        "q975": point["q975"],
                    }
                    for point in read_model.valid_display_points(fc.get("points"), now)
                ]
                validity = read_model.classify_forecast(forecasts, fc, now)
                entries.append(
                    {
                        "station_id": fc_station,
                        "name": st["name"],
                        "brand": st.get("brand", ""),
                        "city": st.get("city", ""),
                        "origin": fc.get("origin"),
                        "last_observation": fc.get("last_observation"),
                        "stale_data_at_origin": fc.get("stale_data_at_origin"),
                        "valid_for_display": validity["valid_for_display"],
                        "validity": validity["validity"],
                        "validity_reasons": validity["validity_reasons"],
                        "decision_ready": False,
                        "current_price": current,
                        "summary": summarize_forecast(display_points, now, current),
                        "points": display_points,
                    }
                )
            entries.sort(key=lambda e: (e["name"], e["station_id"]))
            gen_ts = parse_ts(forecasts.get("generated_at"))
            self._json(
                {
                    "available": True,
                    "fuel": fuel,
                    "count": len(entries),
                    "generated_at": forecasts.get("generated_at"),
                    "cached_at": forecasts.get("_cached_at"),
                    "age_hours": max(
                        0.0, round((now - gen_ts).total_seconds() / 3600.0, 1)
                    )
                    if gen_ts
                    else None,
                    "forecasts": entries,
                }
            )

        def _api_series(self, query: dict):
            """Verlauf der letzten 24 Stunden — gleichnamiger NAS-Endpunkt.

            Bewusst strenger als die anderen Fallback-Endpunkte: ein falsches
            ``fuel`` wird nicht still zu E10, sondern als 400 gemeldet — sonst
            zeigt der Verlaufs-Streifen Zahlen zu einem Kraftstoff, den niemand
            angefragt hat.
            """
            values = query.get("fuel", [])
            fuel = values[0].strip().lower() if values else ""
            if fuel not in FUELS:
                self._error(400, f"fuel muss einer von {', '.join(FUELS)} sein")
                return
            # O44: Die gebaute App fragt ``station_id`` (NAS-Schreibweise), das
            # eigene Template ``station``. Beide meinen dieselbe UUID — ohne
            # diesen Alias antwortete der Fallback der App mit 400 und der
            # Verlauf blieb leer, obwohl der Puffer die Reihe hat.
            station = (
                query.get("station", query.get("station_id", [""]))[0] or ""
            ).strip()
            if not station:
                self._error(400, "station fehlt (Station-UUID)")
                return
            snap = ctx.snapshot()
            if not snap["stations"]:
                self._error(
                    503,
                    "Preis-Puffer ist leer — der Collector hat noch nichts "
                    "gemeldet (nach einem Neustart füllt er sich mit dem "
                    "nächsten Poll, alle 5 Minuten).",
                )
                return
            if station not in {s["station_id"] for s in snap["stations"]}:
                self._error(404, "Station unbekannt (nicht im Preis-Puffer)")
                return
            self._json(read_series(ctx.poll_dir, station, fuel))

        def _api_decide(self, query: dict):
            fuel = self._fuel(query)
            city = self._city(query)
            try:
                liters = int(query.get("liters", [str(DEFAULT_LITERS)])[0])
            except (ValueError, TypeError):
                liters = DEFAULT_LITERS
            liters = max(MIN_LITERS, min(MAX_LITERS, liters))

            snap = ctx.snapshot()
            now = utcnow()
            open_stations = [
                s
                for s in self._filter_city(list(snap["stations"]), city)
                if s["status"] == "open" and is_number(s.get(fuel))
            ]
            if not open_stations:
                self._json(
                    {
                        "available": False,
                        "error": "Keine offenen Stationen mit Preisen "
                        f"({fuel.upper()}) im Puffer.",
                    },
                    status=503,
                )
                return
            open_stations.sort(key=lambda s: s[fuel])
            cheapest = open_stations[0]
            second = open_stations[1] if len(open_stations) > 1 else None
            priciest = open_stations[-1]
            # A snapshot, not a station decision: stale selected prices stay
            # visible and explicitly labelled, even if another station is fresh.
            fresh_in_set = sum(1 for s in open_stations if s["fresh"])
            # ``age_minutes`` kann jetzt ``None`` sein (Uhrentripper in die
            # Zukunft) — dann ist das älteste Alter unbekannt, nicht 0.
            oldest_age = max(
                (
                    s["age_minutes"]
                    for s in open_stations
                    if s["age_minutes"] is not None
                ),
                default=None,
            )
            # Fix: spart vs zweitgünstigste statt vs teuerste (Top1 vs Top10 nicht sinnvoll)
            ref_for_saving = second if second else priciest
            f2 = {
                "station": {
                    "station_id": cheapest["station_id"],
                    "name": cheapest["name"],
                    "brand": cheapest["brand"],
                    "city": cheapest["city"],
                    "maps_url": cheapest["maps_url"],
                },
                "price": cheapest[fuel],
                "second_price": second[fuel] if second else None,
                "second_name": second["name"] if second else None,
                "most_expensive": priciest[fuel],
                "saving_ct_per_l": round(
                    (ref_for_saving[fuel] - cheapest[fuel]) * 100, 1
                )
                if second
                else round((priciest[fuel] - cheapest[fuel]) * 100, 1),
                "saving_eur_tank": round(
                    (ref_for_saving[fuel] - cheapest[fuel]) * liters, 2
                )
                if second
                else round((priciest[fuel] - cheapest[fuel]) * liters, 2),
                "saving_vs": "second" if second else "most_expensive",
                "fresh": bool(cheapest["fresh"]),
                "age_minutes": cheapest["age_minutes"],
                "fresh_in_set": fresh_in_set,
                "oldest_age_minutes": oldest_age,
            }

            # Fail closed: the Pi has neither hard personal constraints nor
            # a validated NAS decision envelope. Cached quantiles cannot grant
            # an action, even if individual quality flags happen to be green.
            f1 = {
                "available": False,
                "recommendation": "no_advice",
                "reason": "Nur Preisvergleich — Tank- und Warteentscheidungen "
                "benötigen die geprüfte NAS-Entscheidung und das persönliche Profil.",
            }
            windows = []
            forecasts = snap["forecasts"] or {}
            forecast_info = {
                "available": bool(forecasts.get("forecasts")),
                "generated_at": forecasts.get("generated_at"),
            }

            self._json(
                {
                    "available": True,
                    "mode": "fallback",
                    "decision_ready": False,
                    "action": "no_advice",
                    "fuel": fuel,
                    "liters": liters,
                    "generated_at": now.isoformat(),
                    "f2": f2,
                    "f1": f1,
                    "windows": windows,
                    "forecast": forecast_info,
                    "nas_status": "offline",
                    "source": "pi",
                }
            )

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        """HTTP server that keeps routine client disconnects out of journald.

        ``BaseServer.handle_error`` prints a full traceback for exceptions that
        happen before our request handler reaches ``do_GET``/``do_POST`` — for
        example while ``http.server`` is still reading the next request line on
        a keep-alive connection. Browser reloads and aborted ``curl`` calls are
        expected there, so they should not look like application crashes.
        """

        def handle_error(self, request, client_address):  # noqa: D401 (stdlib hook)
            exc_type, _exc, _tb = sys.exc_info()
            if exc_type and issubclass(
                exc_type, (BrokenPipeError, ConnectionResetError)
            ):
                return
            super().handle_error(request, client_address)

    server = QuietThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


# ---------------------------------------------------------------------------
# Fehlendes React-Bundle: ehrlicher 503 statt Ersatz-UI
# ---------------------------------------------------------------------------

# Die eingebettete HTML/JS-Notausgabe wurde mit v6.0 entfernt. Ohne gebautes
# Bundle (web/rp2 -> rp2/dist -> TEMPLATE_DIR) gibt es bewusst keine zweite
# Oberfläche mehr — nur JSON-API + dieser statische Hinweiszug.
_READ_EDITION_MISSING_HTML = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#020617">
<title>TankApp · Lesemodus nicht gebaut</title>
<style>
body { background: #020617; color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; margin: 0; padding: 32px 16px; }
main { max-width: 560px; margin: 0 auto; }
h1 { font-size: 20px; margin: 0 0 12px; }
p, li { color: #94a3b8; line-height: 1.6; font-size: 14px; }
code, pre { background: #0f172a; border: 1px solid #1e293b; border-radius: 8px; color: #e2e8f0; }
code { padding: 2px 6px; font-size: 12.5px; }
pre { padding: 12px; overflow-x: auto; font-size: 12.5px; line-height: 1.5; }
</style>
</head>
<body>
<main>
<h1>TankApp Lesemodus ist nicht gebaut</h1>
<p>Der RP2 liefert seit v6.0 nur noch das gebaute React-Bundle aus
<code>web/rp2</code> (<code>rp2/dist</code>). Die fruehere eingebettete
Notausgabe wurde entfernt, damit es genau eine Oberflaeche gibt.</p>
<p>Normalerweise liefert das Repository das gebaute Bundle mit —
ein <code>git pull</code> und ein Service-Neustart reichen:</p>
<pre>git pull
sudo systemctl restart tankapp-fallback-gui</pre>
<p>Fehlt <code>rp2/dist</code> trotzdem (z. B. nach manuellem Verschieben),
helfen auf dem Build-Host:</p>
<pre>npm --prefix web ci
npm --prefix web run build:rp2</pre>
<p>und das Ergebnis nach <code>~/TankApp/rp2/dist/</code> bringen.
Die JSON-API laeuft trotzdem (<code>/api/v1/health</code>,
<code>/api/v1/stations</code>, …). Details: docs/betrieb/RP2.md.</p>
</main>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Read-Edition-Installation + Start (einzige Oberfläche)
# ---------------------------------------------------------------------------


def _html_asset_references(source: str) -> list[Path]:
    """Lokale Pfade unter pi-assets aus script/link-Referenzen."""
    references: list[Path] = []
    for ref in re.findall(r"(?:src|href)=[\"\'](/pi-assets/[^\"\'?#]+)[\"\']", source):
        # Unsichere Pfade bleiben hier sichtbar, damit die Installation eines
        # neuen Builds sie ablehnt; der Bestandsleser filtert sie separat.
        references.append(Path(ref.removeprefix("/pi-assets/")))
    return references


def _existing_asset_reference(
    asset_dir: Path, reference: Path
) -> tuple[Path, Path] | None:
    """Lexikalischen und realen Pfad einer Datei strikt unter ``asset_dir``.

    Der lexikalische Pfad erhält einen internen Symlink für offene Tabs, der
    reale Pfad verhindert dass sein Ziel beim Aufräumen verloren geht. Absolute
    Referenzen, ``..`` und Symlinks aus dem Asset-Verzeichnis heraus sind nie
    behaltenwert.
    """
    if reference.is_absolute() or ".." in reference.parts:
        return None
    root = asset_dir.resolve()
    try:
        resolved = (root / reference).resolve()
        resolved_relative = resolved.relative_to(root)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    return reference, resolved_relative


def _previous_asset_closure(asset_dir: Path, references: list[Path]) -> set[Path]:
    """Bestands-Assets einschließlich lokaler statischer/dynamischer JS-Imports.

    Vite schreibt dynamische Imports auch mit Backticks. Nur vorhandene,
    relative Referenzen innerhalb von pi-assets werden verfolgt; eine Datei
    wird dabei nie als Code ausgeführt.
    """
    keep: set[Path] = set()
    pending: list[Path] = []
    for reference in references:
        resolved = _existing_asset_reference(asset_dir, reference)
        if resolved is None:
            continue
        lexical, target = resolved
        keep.update((lexical, target))
        if lexical.suffix == ".js" or target.suffix == ".js":
            pending.append(lexical)

    scanned: set[Path] = set()
    root = asset_dir.resolve()
    while pending:
        relative = pending.pop()
        if relative in scanned:
            continue
        resolved = _existing_asset_reference(asset_dir, relative)
        if resolved is None:
            continue
        lexical, target = resolved
        scanned.add(lexical)
        keep.update((lexical, target))
        try:
            source = (root / lexical).read_text(encoding="utf-8")
        except (OSError, UnicodeError, ValueError):
            continue
        imports = re.findall(
            r"(?:\bimport\s*\(\s*|"
            r"\bimport\s*(?:[^;\"\'`]*?\s*from\s*)?|"
            r"\bexport\s+[^;]*?\bfrom\s*)"
            r"[\"\'`](\.{1,2}/[^\"\'`]+)[\"\'`]",
            source,
        )
        for ref in imports:
            try:
                # Browser-Imports werden relativ zur sichtbaren URL aufgelöst,
                # nicht relativ zum eventuais Symlink-Ziel. normpath entfernt
                # interne ../-Segmente vor der strikten Grenzprüfung.
                imported = Path(
                    os.path.normpath(str((root / lexical).parent / ref))
                ).relative_to(root)
            except (OSError, ValueError):
                continue
            resolved_import = _existing_asset_reference(asset_dir, imported)
            if resolved_import is None:
                continue
            imported_lexical, imported_target = resolved_import
            keep.update((imported_lexical, imported_target))
            if imported_lexical.suffix == ".js" or imported_target.suffix == ".js":
                pending.append(imported_lexical)
    return keep


def install_read_edition(template_dir: Path, build_dir: Path | None = None) -> bool:
    """Install a prebuilt React edition; the Pi ships no other UI.

    ``rp2/dist`` is committed to the repository (verified deterministic), so
    a Pi deploy is ``git pull`` + service restart — no Node runtime or
    network request on the Pi. If the dist is missing anyway, „/“ serves an
    honest 503 with the recovery path — never a stale embedded page.

    Asset-Bereinigung: nach der Installation bleiben alle Dateien des
    aktuellen Builds plus die direkt und indirekt referenzierten Assets der
    vorherigen ``index.html`` liegen. Wichtig sind dabei auch **nicht** in der
    HTML-Datei referenzierte Lazy-Chunks (z. B. ApexCharts): Ein offener Tab
    findet seine Chunks noch, ältere Build-Generationen werden aber nicht
    unbegrenzt älter (sonst wächst das Verzeichnis auf der SD-Karte mit jedem
    Deploy). Ein kleiner Bestandsvermerk hält diese eine Generation auch über
    einen Neustart mit unverändertem Build hinweg. Das Bereinigen ist
    Best-Effort; schlägt es fehl, bleibt die Installation trotzdem gültig.
    """
    build_dir = build_dir or Path(__file__).resolve().parent / "dist"
    index = build_dir / "index.html"
    assets = build_dir / "pi-assets"
    if not index.is_file() or not assets.is_dir():
        return False
    new_index_text = index.read_text(encoding="utf-8")
    references = _html_asset_references(new_index_text)
    if not references or any(
        _existing_asset_reference(assets, ref) is None for ref in references
    ):
        return False
    template_dir.mkdir(parents=True, exist_ok=True)
    previous_references: list[Path] = []
    previous_index = template_dir / "index.html"
    previous_index_text: str | None = None
    if previous_index.is_file():
        try:
            previous_index_text = previous_index.read_text(encoding="utf-8")
            previous_references = _html_asset_references(previous_index_text)
        except OSError:
            previous_references = []
    retention_path = template_dir / ".read-edition-retention.json"
    retained_references: list[Path] = []
    try:
        stored = json.loads(retention_path.read_text(encoding="utf-8"))
        stored_references = (
            stored.get("references") if isinstance(stored, dict) else None
        )
        if not isinstance(stored_references, list):
            raise ValueError("Retention-Metadaten ohne Referenzliste")
        for value in stored_references:
            if not isinstance(value, str):
                continue
            ref = Path(value)
            if not ref.is_absolute() and ".." not in ref.parts:
                retained_references.append(ref)
    except (OSError, UnicodeError, ValueError):
        retained_references = []
    if previous_index_text == new_index_text:
        # Ein Dienstneustart ohne neuen Build darf eine noch offene ältere
        # Generation nicht löschen. Bei einem echten Build-Wechsel zählt nur
        # die unmittelbar vorherige Generation; ältere Referenzen verfallen.
        retained_references.extend(previous_references)
    else:
        retained_references = previous_references
    retained_references = list(dict.fromkeys(retained_references))
    # Hashed assets first, entry point last; keep the previous generation
    # for open tabs — prune everything older than that.
    shutil.copytree(assets, template_dir / "pi-assets", dirs_exist_ok=True)
    temporary = template_dir / "index.html.new"
    shutil.copyfile(index, temporary)
    temporary.replace(template_dir / "index.html")
    # Die HTML-Referenzen allein reichen seit Code-Splitting nicht mehr:
    # dynamische Imports stehen nur im Entry-Chunk. Alle Dateien des frisch
    # kopierten Builds behalten, sonst löscht die Bereinigung genau diese
    # Lazy-Chunks und die Oberfläche bleibt mit einem leeren Chart-Rahmen stehen.
    asset_dir = template_dir / "pi-assets"
    keep = {child.relative_to(assets) for child in assets.rglob("*") if child.is_file()}
    # Ein bereits geöffneter Tab lädt Lazy-Chunks erst nach dem Deploy. Die
    # alten HTML-Referenzen allein schützen diese Imports nicht. Ein
    # fehlerhaftes Bestandskript verhindert allenfalls die alte Generation,
    # nie den neuen Build.
    keep.update(_previous_asset_closure(asset_dir, retained_references))
    try:
        retention_tmp = retention_path.with_suffix(".json.new")
        retention_tmp.write_text(
            json.dumps(
                {"references": [ref.as_posix() for ref in retained_references]},
                separators=(",", ":"),
            ),
            encoding="utf-8",
        )
        retention_tmp.replace(retention_path)
    except OSError:
        pass  # Auch der Bestandsvermerk ist nur eine Best-Effort-Aufbewahrung.
    try:
        children = sorted(
            asset_dir.rglob("*"), key=lambda path: len(path.parts), reverse=True
        )
        for child in children:
            relative = child.relative_to(asset_dir)
            if child.is_dir() and not child.is_symlink():
                try:
                    child.rmdir()  # nur bereits leere, verwaiste Ordner
                except OSError:
                    pass
            elif (child.is_file() or child.is_symlink()) and relative not in keep:
                child.unlink()
    except OSError:
        pass  # Aufräumen darf keinen sichtbaren Deploy blockieren
    return True


def nas_config_from_env() -> tuple[str | None, str | None]:
    health = os.environ.get("NAS_HEALTH_URL", "").strip()
    if health:
        parts = urllib.parse.urlsplit(health)
        return f"{parts.scheme}://{parts.netloc}", health
    ip = os.environ.get("NAS_IP", "").strip()
    if not ip:
        return None, None
    port = os.environ.get("NAS_PORT", "1355").strip()
    base = f"http://{ip}:{port}"
    return base, f"{base}/api/v1/health"


def default_meta_candidates() -> list[str]:
    repo = Path(__file__).resolve().parent.parent
    return [
        p
        # B14: neuer Ort data/analysis/, alter docs/analysis/ bleibt als
        # Fallback in der Liste — ein Pi mit altem Stand darf die
        # Stationsnamen nicht verlieren.
        for p in (
            os.environ.get("STATION_META", ""),
            str(
                Path.home()
                / "TankApp"
                / "data"
                / "analysis"
                / "stations"
                / "polling.json"
            ),
            str(repo / "data" / "analysis" / "stations" / "polling.json"),
            str(
                Path.home()
                / "TankApp"
                / "docs"
                / "analysis"
                / "stations"
                / "polling.json"
            ),
            str(repo / "docs" / "analysis" / "stations" / "polling.json"),
        )
        if p
    ]


def main():
    nas_base, nas_health = nas_config_from_env()
    template_dir = Path(
        os.environ.get(
            "TEMPLATE_DIR", str(Path(__file__).resolve().parent / "templates")
        )
    )
    poll_dir = Path(os.environ.get("POLL_DIR", "/dev/shm/tankapp"))
    cache_dir = Path(os.environ.get("CACHE_DIR", "/tmp/tankapp_cache"))
    cache_dir.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("FALLBACK_GUI_PORT", "8000"))
    force_fallback = os.environ.get("FORCE_FALLBACK", "").lower() in (
        "1",
        "true",
        "yes",
    )

    ctx = Context(
        poll_dir=poll_dir,
        cache_file=cache_dir / "last_forecasts.json",
        meta_candidates=default_meta_candidates(),
        template_dir=template_dir,
        nas_base=nas_base,
        nas_health=nas_health,
        force_fallback=force_fallback,
    )
    if not install_read_edition(template_dir):
        print(
            "HINWEIS: rp2/dist fehlt oder ist unvollstaendig — '/' antwortet "
            "mit 503. Das Bundle ist versioniert: 'git pull' sollte es "
            "herstellen; sonst lokal 'npm --prefix web run build:rp2' "
            "ausfuehren und committen.",
            flush=True,
        )
    else:
        print(
            f"Read-Edition installiert aus {Path(__file__).resolve().parent / 'dist'}"
        )

    print(f"Starte RP2 Fallback-GUI + NAS-Proxy auf 0.0.0.0:{port}")
    print(f"NAS: {ctx.nas.base_url or 'NICHT konfiguriert (immer Fallback)'}")
    print(
        f"Puffer: {poll_dir} | Prognose-Cache: {ctx.cache_file} | Metadaten: "
        f"{ctx.meta.paths}"
    )
    server = make_server(ctx, "0.0.0.0", port)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("Server wird beendet ...")
        server.shutdown()


if __name__ == "__main__":
    main()
