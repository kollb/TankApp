"""KHPV — schaltbare Höchstpreis-Schicht (Kraftstoffhöchstpreisverordnung).

Eine Konfigurationsdatei (``runtime/khpv.json``) und eine CLI
(``python tankapp.py khpv ...``) steuern den Modus.  Der Code liest die
Datei mit Mtime-Cache, damit Änderungen im laufenden Dienst ohne Neustart
wirken.

Modi
----
``off``     — keine Wirkung (Default, identisch zu vor der Änderung).
``observe`` — Status/Notices sichtbar, aber keine Sperre und kein Clipping.
``enforce`` — Cap wird angewendet; fehlender/veralteter Cap sperrt die
              Handlung.

Nur Standardbibliothek.  Keine Imports aus ``app.config``, ``app.decide``,
``app.regimes`` oder ``app.data`` (Importzyklen vermeiden).
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

KHPV_SCHEMA = 1
MODES = ("off", "observe", "enforce")
LEGAL_STATUS = ("announced", "confirmed", "ended")
FUELS = ("e5", "e10", "diesel")
CAP_SOURCE_KINDS = ("manual", "argus_csv", "http_json")

# Plausibilitätsgrenzen für den amtlichen Cap (€/L).
CAP_MIN_EUR_L = 0.5
CAP_MAX_EUR_L = 5.0
# Rundungstoleranz beim Vergleich beobachteter Stationspreis vs. Cap.
CAP_TOLERANCE_EUR_L = 0.005
# Default-Staleness: 7 Kalendertage (deckt Wochenende/Feiertage ab).
DEFAULT_MAX_CAP_AGE_DAYS = 7

_BERLIN = ZoneInfo("Europe/Berlin")

# Mtime-basierter Cache: Pfad -> (mtime_ns, size, config).
_CACHE: dict[str, tuple[int, int, dict[str, Any]]] = {}


def _now_berlin() -> dt.datetime:
    return dt.datetime.now(_BERLIN)


def default_config_path(settings: Any = None) -> Path:
    """Default-Pfad ``runtime/khpv.json`` unter dem Datenverzeichnis."""
    override = os.environ.get("TANKAPP_KHPV_PATH", "").strip()
    if override:
        return Path(override)
    if settings is not None:
        explicit = getattr(settings, "khpv_path", None)
        if explicit is not None:
            return Path(explicit)
        runtime = getattr(settings, "runtime", None)
        if runtime is not None:
            return Path(runtime) / "khpv.json"
        data = getattr(settings, "data", None)
        if data is not None:
            return Path(data) / "runtime" / "khpv.json"
    root = Path(__file__).resolve().parents[1]
    return root / "data" / "runtime" / "khpv.json"


def _is_naive_local_text(text: str) -> bool:
    # Explicit offset or trailing Z means not naive local wall-clock.
    if text.endswith("Z"):
        return False
    # Check for +HH:MM / -HH:MM offset after the time part.
    if len(text) >= 6:
        tail = text[-6:]
        if (
            (tail[0] in "+-")
            and tail[3] == ":"
            and tail[1:3].isdigit()
            and tail[4:6].isdigit()
        ):
            # Avoid mistaking "2027-01-01" as having an offset.
            if "T" in text or " " in text:
                return False
    return True


def _parse_local(text: Any, *, field: str) -> dt.datetime:
    """Parse a Berlin wall-clock time; reject ambiguous/nonexistent DST times."""
    raw = str(text or "").strip()
    if not raw:
        raise ValueError(f"khpv: {field} fehlt oder ist leer.")
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"khpv: {field} ist kein gültiger Zeitpunkt ({raw!r})."
        ) from exc
    if parsed.tzinfo is None:
        naive = parsed
        # Reject ambiguous local times (fall-back hour exists twice).
        fold0 = naive.replace(tzinfo=_BERLIN, fold=0)
        fold1 = naive.replace(tzinfo=_BERLIN, fold=1)
        if fold0.utcoffset() != fold1.utcoffset():
            raise ValueError(
                f"khpv: {field} ist mehrdeutig (Zeitumstellung) — "
                "eindeutigen Zeitpunkt mit UTC-Offset angeben."
            )
        # Reject nonexistent local times (spring-forward gap).
        back = fold0.astimezone(dt.timezone.utc).astimezone(_BERLIN)
        if back.replace(tzinfo=None) != naive:
            raise ValueError(
                f"khpv: {field} existiert nicht (Zeitumstellung) — "
                "eindeutigen Zeitpunkt angeben."
            )
        return fold0
    # Explicit offset: normalize to Berlin but keep the instant.
    return parsed.astimezone(_BERLIN)


def _parse_optional_local(value: Any, *, field: str) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return _parse_local(value, field=field)


def _parse_iso(value: Any, *, field: str) -> dt.datetime:
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(f"khpv: {field} fehlt oder ist leer.")
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            f"khpv: {field} ist kein gültiger Zeitpunkt ({raw!r})."
        ) from exc
    if parsed.tzinfo is None:
        # Treat naive timestamps as Berlin local for consistency.
        parsed = _parse_local(raw, field=field)
    return parsed


def _iso_local(value: dt.datetime) -> str:
    """Format a Berlin datetime as local ISO without offset (wall-clock form)."""
    local = value.astimezone(_BERLIN)
    # Drop microseconds for stable JSON; keep minutes/seconds when present.
    if local.second == 0 and local.microsecond == 0:
        return local.strftime("%Y-%m-%dT%H:%M")
    if local.microsecond == 0:
        return local.strftime("%Y-%m-%dT%H:%M:%S")
    return local.isoformat()


def _iso_aware(value: dt.datetime) -> str:
    local = value.astimezone(_BERLIN)
    if local.microsecond == 0:
        return local.isoformat()
    return local.isoformat()


def _default_config() -> dict[str, Any]:
    return {
        "schema": KHPV_SCHEMA,
        "mode": "off",
        "legal_status": "announced",
        "valid_from": "2027-01-01T00:00",
        "valid_until": "2027-03-31T23:59",
        "extended_until": None,
        "fuels": list(FUELS),
        "max_cap_age_days": DEFAULT_MAX_CAP_AGE_DAYS,
        "cap_source": {"kind": "manual"},
        "caps": [],
        "updated_at": None,
        "updated_by": None,
    }


def _clean_text(value: Any, *, field: str, allow_empty: bool = False) -> str | None:
    if value is None:
        if allow_empty:
            return None
        raise ValueError(f"khpv: {field} fehlt.")
    text = str(value).strip()
    if not text:
        if allow_empty:
            return None
        raise ValueError(f"khpv: {field} fehlt oder ist leer.")
    return text


def _normalize_cap_source(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {"kind": "manual"}
    if not isinstance(raw, dict):
        raise ValueError("khpv: cap_source muss ein Objekt sein.")
    unknown = set(raw) - {"kind", "path", "url", "field_map", "headers_env"}
    if unknown:
        raise ValueError(f"khpv: cap_source hat unbekannte Felder {sorted(unknown)}.")
    kind = str(raw.get("kind") or "manual").strip().lower()
    if kind not in CAP_SOURCE_KINDS:
        raise ValueError(
            f"khpv: cap_source.kind muss eines von {CAP_SOURCE_KINDS} sein."
        )
    out: dict[str, Any] = {"kind": kind}
    if kind == "manual":
        # No extra fields allowed beyond kind.
        return out
    if kind == "argus_csv":
        path = _clean_text(raw.get("path"), field="cap_source.path")
        out["path"] = path
        return out
    # http_json
    url = _clean_text(raw.get("url"), field="cap_source.url")
    if not (url.startswith("https://") or url.startswith("http://")):
        raise ValueError("khpv: cap_source.url muss mit http(s):// beginnen.")
    out["url"] = url
    field_map = raw.get("field_map")
    if field_map is not None:
        if not isinstance(field_map, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in field_map.items()
        ):
            raise ValueError(
                "khpv: cap_source.field_map muss ein String-zu-String-Objekt sein."
            )
        out["field_map"] = {str(k): str(v) for k, v in field_map.items()}
    headers_env = raw.get("headers_env")
    if headers_env is not None:
        headers_env = _clean_text(headers_env, field="cap_source.headers_env")
        out["headers_env"] = headers_env
    return out


def _normalize_cap_entry(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"khpv: caps[{index}] muss ein Objekt sein.")
    allowed = {"fuel", "value_eur_l", "valid_from", "published_at", "source"}
    unknown = set(raw) - allowed
    if unknown:
        raise ValueError(
            f"khpv: caps[{index}] hat unbekannte Felder {sorted(unknown)}."
        )
    fuel = _clean_text(raw.get("fuel"), field=f"caps[{index}].fuel")
    fuel = fuel.lower()
    if fuel not in FUELS:
        raise ValueError(f"khpv: caps[{index}].fuel muss eines von {FUELS} sein.")
    value = raw.get("value_eur_l")
    try:
        value_f = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"khpv: caps[{index}].value_eur_l muss eine Zahl sein."
        ) from exc
    if not math.isfinite(value_f) or not (CAP_MIN_EUR_L <= value_f <= CAP_MAX_EUR_L):
        raise ValueError(
            f"khpv: caps[{index}].value_eur_l muss endlich und zwischen "
            f"{CAP_MIN_EUR_L} und {CAP_MAX_EUR_L} liegen."
        )
    valid_from = _parse_local(raw.get("valid_from"), field=f"caps[{index}].valid_from")
    published_at = raw.get("published_at")
    published_at_iso = None
    if published_at is not None and not (
        isinstance(published_at, str) and not published_at.strip()
    ):
        published_at_iso = _iso_aware(
            _parse_iso(published_at, field=f"caps[{index}].published_at")
        )
    source = raw.get("source")
    source_text = None
    if source is not None:
        source_text = str(source).strip() or None
    out: dict[str, Any] = {
        "fuel": fuel,
        "value_eur_l": round(value_f, 4),
        "valid_from": _iso_local(valid_from),
    }
    if published_at_iso is not None:
        out["published_at"] = published_at_iso
    if source_text is not None:
        out["source"] = source_text
    return out


def _normalize_caps(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("khpv: caps muss eine Liste sein.")
    caps = [_normalize_cap_entry(entry, i) for i, entry in enumerate(raw)]
    # Stable order: fuel, then valid_from, then value.
    caps.sort(key=lambda c: (c["fuel"], c["valid_from"], c["value_eur_l"]))
    return caps


def _normalize_fuels(raw: Any) -> list[str]:
    if raw is None:
        return list(FUELS)
    if not isinstance(raw, list) or not raw:
        raise ValueError("khpv: fuels muss eine nicht-leere Liste sein.")
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        fuel = str(item or "").strip().lower()
        if fuel not in FUELS:
            raise ValueError(f"khpv: fuels darf nur {FUELS} enthalten.")
        if fuel not in seen:
            seen.add(fuel)
            out.append(fuel)
    return out


def validate_config(config: dict) -> dict:
    """Validate and normalize a KHPV config dict.

    Raises ``ValueError`` on invalid input. Unknown fields are rejected.
    The returned dict is normalized (stable field order/values) but does not
    include runtime-only cache metadata.
    """
    if not isinstance(config, dict):
        raise ValueError("khpv: Konfiguration muss ein JSON-Objekt sein.")

    allowed = {
        "schema",
        "mode",
        "legal_status",
        "valid_from",
        "valid_until",
        "extended_until",
        "fuels",
        "max_cap_age_days",
        "cap_source",
        "caps",
        "updated_at",
        "updated_by",
    }
    unknown = set(config) - allowed
    if unknown:
        raise ValueError(f"khpv: unbekannte Felder {sorted(unknown)}.")

    schema = config.get("schema", KHPV_SCHEMA)
    try:
        schema_int = int(schema)
    except (TypeError, ValueError) as exc:
        raise ValueError("khpv: schema muss eine ganze Zahl sein.") from exc
    if schema_int != KHPV_SCHEMA:
        raise ValueError(f"khpv: schema muss {KHPV_SCHEMA} sein.")

    mode = str(config.get("mode") or "off").strip().lower()
    if mode not in MODES:
        raise ValueError(f"khpv: mode muss eines von {MODES} sein.")

    legal_status = str(config.get("legal_status") or "announced").strip().lower()
    if legal_status not in LEGAL_STATUS:
        raise ValueError(f"khpv: legal_status muss eines von {LEGAL_STATUS} sein.")

    valid_from = _parse_local(config.get("valid_from"), field="valid_from")
    valid_until = _parse_local(config.get("valid_until"), field="valid_until")
    if not (valid_from < valid_until):
        raise ValueError("khpv: valid_from muss vor valid_until liegen.")

    extended_until = _parse_optional_local(
        config.get("extended_until"), field="extended_until"
    )
    if extended_until is not None and not (extended_until > valid_until):
        raise ValueError("khpv: extended_until muss nach valid_until liegen.")

    fuels = _normalize_fuels(config.get("fuels"))
    max_cap_age_days = config.get("max_cap_age_days", DEFAULT_MAX_CAP_AGE_DAYS)
    try:
        max_cap_age_days_int = int(max_cap_age_days)
    except (TypeError, ValueError) as exc:
        raise ValueError("khpv: max_cap_age_days muss eine ganze Zahl sein.") from exc
    if not (1 <= max_cap_age_days_int <= 31):
        raise ValueError("khpv: max_cap_age_days muss zwischen 1 und 31 liegen.")

    cap_source = _normalize_cap_source(config.get("cap_source"))
    caps = _normalize_caps(config.get("caps"))
    # Caps must only reference configured fuels.
    fuel_set = set(fuels)
    for cap in caps:
        if cap["fuel"] not in fuel_set:
            raise ValueError(
                f"khpv: caps enthält fuel={cap['fuel']!r}, das nicht in fuels konfiguriert ist."
            )

    updated_at = config.get("updated_at")
    updated_at_iso = None
    if updated_at is not None and not (
        isinstance(updated_at, str) and not updated_at.strip()
    ):
        updated_at_iso = _iso_aware(_parse_iso(updated_at, field="updated_at"))

    updated_by = config.get("updated_by")
    updated_by_text = None
    if updated_by is not None:
        updated_by_text = str(updated_by).strip() or None

    out: dict[str, Any] = {
        "schema": KHPV_SCHEMA,
        "mode": mode,
        "legal_status": legal_status,
        "valid_from": _iso_local(valid_from),
        "valid_until": _iso_local(valid_until),
        "extended_until": _iso_local(extended_until)
        if extended_until is not None
        else None,
        "fuels": fuels,
        "max_cap_age_days": max_cap_age_days_int,
        "cap_source": cap_source,
        "caps": caps,
    }
    if updated_at_iso is not None:
        out["updated_at"] = updated_at_iso
    if updated_by_text is not None:
        out["updated_by"] = updated_by_text
    return out


def _env_raw() -> str:
    return os.environ.get("TANKAPP_KHPV", "").strip()


def _env_mode_override() -> str | None:
    raw = _env_raw()
    if not raw:
        return None
    low = raw.lower()
    if low in MODES:
        return low
    return None


def _env_path_override() -> Path | None:
    raw = _env_raw()
    if not raw:
        return None
    low = raw.lower()
    if low in MODES:
        return None
    # Treat anything else as a path (including .json paths).
    return Path(raw)


def resolve_config_path(path: Path | None = None, *, settings: Any = None) -> Path:
    """Resolve the effective KHPV config path (without loading)."""
    if path is not None:
        return Path(path)
    env_path = _env_path_override()
    if env_path is not None:
        return env_path
    return default_config_path(settings)


def _resolve_source(
    path: Path | None = None, *, settings: Any = None
) -> tuple[Path | None, str | None]:
    mode_override = _env_mode_override()
    # Forced off ignores the file content but we still resolve path for status.
    if mode_override == "off":
        # "unabhängig von der Datei" — do not read it.
        return None, "off"
    if path is not None:
        return Path(path), mode_override
    env_path = _env_path_override()
    if env_path is not None:
        return env_path, mode_override
    return default_config_path(settings), mode_override


def _load_file_cached(path: Path) -> dict[str, Any]:
    key = str(path)
    try:
        st = path.stat()
    except FileNotFoundError:
        _CACHE.pop(key, None)
        return validate_config(_default_config())
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _CACHE.get(key)
    if cached is not None and cached[0] == stamp[0] and cached[1] == stamp[1]:
        return cached[2]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _CACHE.pop(key, None)
        return validate_config(_default_config())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"khpv: {path} nicht lesbar ({exc}).") from exc
    cfg = validate_config(raw)
    _CACHE[key] = (stamp[0], stamp[1], cfg)
    return cfg


def clear_cache() -> None:
    """Clear the mtime cache (tests)."""
    _CACHE.clear()


def load_config(path: Path | None = None, *, settings: Any = None) -> dict:
    """Load and validate the KHPV config.

    Resolution:
    - ``path`` argument wins (CLI / explicit use).
    - ``TANKAPP_KHPV=off|observe|enforce`` forces the mode.
    - ``TANKAPP_KHPV=/path.json`` selects that file.
    - ``TANKAPP_KHPV`` unset/empty uses ``TANKAPP_KHPV_PATH`` or the default
      ``runtime/khpv.json``; a missing file means ``mode=off``.

    The file content is cached by mtime so changes apply without restart.
    """
    source_path, mode_override = _resolve_source(path=path, settings=settings)
    if source_path is None:
        cfg = validate_config(_default_config())
    else:
        try:
            cfg = _load_file_cached(source_path)
        except ValueError:
            if mode_override in ("observe", "enforce"):
                # Forced mode must still take effect even with a broken file.
                cfg = validate_config(_default_config())
            else:
                raise
    if mode_override is not None:
        cfg = dict(cfg)
        cfg["mode"] = mode_override
        cfg = validate_config(cfg)
    return cfg


def save_config(config: dict, path: Path) -> None:
    """Atomically write a validated KHPV config as JSON."""
    normalized = validate_config(config)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".",
        suffix=".tmp",
        dir=str(target.parent),
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(normalized, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise
    # Invalidate cache for this path so the next load sees the new content.
    _CACHE.pop(str(target), None)


def effective_until(config: dict) -> dt.datetime:
    """The configured end moment (extended_until or valid_until), Berlin-aware."""
    cfg = (
        config
        if isinstance(config, dict) and "valid_until" in config
        else validate_config(config)
    )
    ext = _parse_optional_local(cfg.get("extended_until"), field="extended_until")
    if ext is not None:
        return ext
    return _parse_local(cfg["valid_until"], field="valid_until")


def _endkante_dt(config: dict) -> dt.datetime:
    """First local midnight strictly after the effective end date.

    The spec defines the end edge as the first moment after ``effective_until``
    (example: 2027-03-31T23:59 -> 2027-04-01T00:00). We use the start of the
    next local calendar day after the effective_until date, which matches that
    convention and keeps the whole effective_until day active.
    """
    eff = effective_until(config).astimezone(_BERLIN)
    next_day = eff.date() + dt.timedelta(days=1)
    return dt.datetime.combine(next_day, dt.time(0, 0), tzinfo=_BERLIN)


def _start_dt(config: dict) -> dt.datetime:
    cfg = config
    return _parse_local(cfg["valid_from"], field="valid_from")


def is_active(config: dict, at: dt.datetime) -> bool:
    """True when KHPV is in effect at ``at`` (mode != off and within window)."""
    cfg = config
    mode = str(cfg.get("mode") or "off").strip().lower()
    if mode not in MODES or mode == "off":
        # Still validate mode value if it's present but weird.
        if mode not in MODES:
            validate_config(cfg)
        return False
    start = _start_dt(cfg)
    endkante = _endkante_dt(cfg)
    moment = (
        at.astimezone(_BERLIN) if at.tzinfo is not None else at.replace(tzinfo=_BERLIN)
    )
    return start <= moment < endkante


def _norm_fuel(fuel: Any) -> str:
    text = str(fuel or "").strip().lower()
    # Accept common variants.
    if text == "diesel b7":
        text = "diesel"
    if text not in FUELS:
        return text
    return text


def cap_for(config: dict, fuel: str, at: dt.datetime) -> dict | None:
    """Youngest cap entry for ``fuel`` with ``valid_from <= at``.

    Returns the normalized cap dict or ``None``.
    """
    fuel_norm = _norm_fuel(fuel)
    moment = (
        at.astimezone(_BERLIN) if at.tzinfo is not None else at.replace(tzinfo=_BERLIN)
    )
    caps = config.get("caps") or []
    best: dict[str, Any] | None = None
    best_from: dt.datetime | None = None
    for entry in caps:
        if not isinstance(entry, dict):
            continue
        if _norm_fuel(entry.get("fuel")) != fuel_norm:
            continue
        try:
            cap_from = _parse_local(entry.get("valid_from"), field="caps[].valid_from")
        except ValueError:
            continue
        if cap_from <= moment and (best_from is None or cap_from >= best_from):
            best = entry
            best_from = cap_from
    return dict(best) if best is not None else None


def _cap_age_days(cap: dict[str, Any], at: dt.datetime) -> int | None:
    """Age of a cap in local calendar days since its valid_from."""
    try:
        cap_from = _parse_local(cap.get("valid_from"), field="cap.valid_from")
    except ValueError:
        return None
    moment = (
        at.astimezone(_BERLIN) if at.tzinfo is not None else at.replace(tzinfo=_BERLIN)
    )
    return (moment.date() - cap_from.astimezone(_BERLIN).date()).days


def cap_is_stale(config: dict, cap: dict[str, Any], at: dt.datetime) -> bool:
    max_age = config.get("max_cap_age_days", DEFAULT_MAX_CAP_AGE_DAYS)
    try:
        max_age_int = int(max_age)
    except (TypeError, ValueError):
        max_age_int = DEFAULT_MAX_CAP_AGE_DAYS
    age = _cap_age_days(cap, at)
    if age is None:
        return True
    # Calendar days: a cap from Monday is 7 days old next Monday. Default 7
    # means > 7 is stale (covers a weekend/holiday gap without false alarm).
    return age > max_age_int


def _next_cap_change(config: dict, fuel: str, at: dt.datetime) -> str | None:
    """Next cap valid_from strictly after `at` for this fuel, or the endkante."""
    fuel_norm = _norm_fuel(fuel)
    moment = (
        at.astimezone(_BERLIN) if at.tzinfo is not None else at.replace(tzinfo=_BERLIN)
    )
    candidates: list[dt.datetime] = []
    for entry in config.get("caps") or []:
        if not isinstance(entry, dict):
            continue
        if _norm_fuel(entry.get("fuel")) != fuel_norm:
            continue
        try:
            vf = _parse_local(entry.get("valid_from"), field="caps[].valid_from")
        except ValueError:
            continue
        if vf > moment:
            candidates.append(vf)
    # The endkante is also a relevant next change.
    try:
        endkante = _endkante_dt(config)
        if endkante > moment:
            candidates.append(endkante)
    except ValueError:
        pass
    if not candidates:
        return None
    nxt = min(candidates)
    return _iso_local(nxt)


def state_for(config: dict, fuel: str, at: dt.datetime) -> dict[str, Any]:
    """Normalized KHPV state for one fuel at one moment."""
    cfg = validate_config(config) if not _looks_normalized(config) else config
    mode = str(cfg.get("mode") or "off").strip().lower()
    active = is_active(cfg, at)
    fuel_norm = _norm_fuel(fuel)
    cap = cap_for(cfg, fuel_norm, at) if active or mode != "off" else None
    # When not active (outside window) but mode != off, cap_for is still useful
    # for display; but "active" is the window+mode flag.
    cap_known = cap is not None
    stale = cap_is_stale(cfg, cap, at) if cap is not None else False
    age_days = _cap_age_days(cap, at) if cap is not None else None
    next_change = _next_cap_change(cfg, fuel_norm, at) if mode != "off" else None
    cap_source = None
    if cap is not None:
        cap_source = cap.get("source") or cfg.get("cap_source", {}).get("kind")
    return {
        "mode": mode,
        "active": active,
        "legal_status": cfg.get("legal_status") or "announced",
        "valid_from": cfg.get("valid_from"),
        "valid_until": cfg.get("valid_until"),
        "effective_until": _iso_local(effective_until(cfg)),
        "fuel": fuel_norm,
        "cap_known": cap_known,
        "cap_eur_l": cap["value_eur_l"] if cap is not None else None,
        "cap_valid_from": cap.get("valid_from") if cap is not None else None,
        "cap_published_at": cap.get("published_at") if cap is not None else None,
        "cap_source": cap_source,
        "cap_age_days": age_days,
        "cap_stale": stale,
        "next_change_at": next_change,
    }


def _looks_normalized(config: dict) -> bool:
    # Cheap guard to avoid re-validating on hot paths.
    return (
        isinstance(config, dict)
        and config.get("schema") == KHPV_SCHEMA
        and isinstance(config.get("mode"), str)
        and isinstance(config.get("caps"), list)
        and isinstance(config.get("fuels"), list)
    )


def _fuel_label(fuel: str) -> str:
    labels = {"e5": "Super E5", "e10": "Super E10", "diesel": "Diesel"}
    return labels.get(_norm_fuel(fuel), str(fuel))


def _fmt_local_human(iso_local: str | None) -> str | None:
    if not iso_local:
        return None
    try:
        parsed = _parse_local(iso_local, field="time")
    except ValueError:
        return str(iso_local)
    return parsed.astimezone(_BERLIN).strftime("%d.%m.%Y %H:%M")


def notice_for(config: dict, fuel: str, at: dt.datetime) -> dict | None:
    """Human-readable KHPV notice for UI/API, or None when mode=off."""
    st = state_for(config, fuel, at)
    mode = st["mode"]
    if mode == "off":
        return None
    fuel_name = _fuel_label(st["fuel"])
    if not st["active"]:
        # Mode is configured but outside the time window.
        start = _fmt_local_human(st.get("valid_from"))
        end = _fmt_local_human(st.get("effective_until"))
        return {
            "kind": "price_cap",
            "mode": mode,
            "active": False,
            "cap_known": st["cap_known"],
            "message": (
                f"Höchstpreisregelung ist konfiguriert ({mode}), aber außerhalb "
                f"des Gültigkeitsfensters ({start}–{end})."
            ),
        }
    if mode == "observe":
        if st["cap_known"]:
            cap = st["cap_eur_l"]
            msg = (
                f"Höchstpreis wird beobachtet (noch nicht freigegeben): "
                f"{cap:.3f} €/L ({fuel_name})"
            )
            vf = _fmt_local_human(st.get("cap_valid_from"))
            if vf:
                msg += f", gültig ab {vf}."
            else:
                msg += "."
        else:
            msg = (
                "Höchstpreis wird beobachtet (noch nicht freigegeben). "
                "Amtlicher Wert fehlt noch."
            )
        return {
            "kind": "price_cap",
            "mode": mode,
            "active": True,
            "cap_known": st["cap_known"],
            "cap_eur_l": st["cap_eur_l"],
            "cap_valid_from": st.get("cap_valid_from"),
            "message": msg,
        }
    # enforce
    if not st["cap_known"]:
        return {
            "kind": "price_cap",
            "mode": mode,
            "active": True,
            "cap_known": False,
            "message": (
                "Höchstpreis ist aktiv, amtlicher Wert fehlt — "
                "keine Handlungsempfehlung."
            ),
        }
    if st["cap_stale"]:
        return {
            "kind": "price_cap",
            "mode": mode,
            "active": True,
            "cap_known": True,
            "cap_stale": True,
            "cap_eur_l": st["cap_eur_l"],
            "cap_valid_from": st.get("cap_valid_from"),
            "message": (
                f"Höchstpreis ist aktiv, aber der amtliche Wert ist veraltet "
                f"({st['cap_eur_l']:.3f} €/L, {fuel_name}) — keine Handlungsempfehlung."
            ),
        }
    cap = st["cap_eur_l"]
    vf = _fmt_local_human(st.get("cap_valid_from"))
    msg = f"Höchstpreis aktiv: {cap:.3f} €/L ({fuel_name})"
    if vf:
        msg += f", gültig ab {vf}."
    else:
        msg += "."
    return {
        "kind": "price_cap",
        "mode": mode,
        "active": True,
        "cap_known": True,
        "cap_eur_l": cap,
        "cap_valid_from": st.get("cap_valid_from"),
        "message": msg,
    }


def decision_blockers(
    config: dict,
    fuel: str,
    station_price: float | None,
    at: dt.datetime,
) -> list[str]:
    """Blocking reason codes for KHPV (empty when off/observe/inactive)."""
    cfg = config if _looks_normalized(config) else validate_config(config)
    mode = str(cfg.get("mode") or "off").strip().lower()
    if mode != "enforce":
        return []
    if not is_active(cfg, at):
        return []
    fuel_norm = _norm_fuel(fuel)
    # Only enforce for configured fuels.
    fuels = cfg.get("fuels") or list(FUELS)
    if fuel_norm not in fuels:
        return []
    cap = cap_for(cfg, fuel_norm, at)
    if cap is None:
        return ["price_cap_unknown"]
    if cap_is_stale(cfg, cap, at):
        return ["price_cap_stale"]
    if station_price is not None:
        try:
            price = float(station_price)
        except (TypeError, ValueError):
            price = None
        if price is not None and math.isfinite(price):
            if price > float(cap["value_eur_l"]) + CAP_TOLERANCE_EUR_L:
                return ["price_cap_exceeded"]
    return []


def cap_enforcement_for(
    config: dict,
    fuel: str,
    at: dt.datetime,
) -> dict[str, Any] | None:
    """Return the enforceable cap for clipping, or None.

    Only returns a cap when mode is enforce, KHPV is active, the fuel is
    configured, and a fresh (non-stale) cap is known.  Observe/off => None.
    """
    cfg = config if _looks_normalized(config) else validate_config(config)
    mode = str(cfg.get("mode") or "off").strip().lower()
    if mode != "enforce":
        return None
    if not is_active(cfg, at):
        return None
    fuel_norm = _norm_fuel(fuel)
    fuels = cfg.get("fuels") or list(FUELS)
    if fuel_norm not in fuels:
        return None
    cap = cap_for(cfg, fuel_norm, at)
    if cap is None or cap_is_stale(cfg, cap, at):
        return None
    return cap


def _parse_dt_any(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return (
            value.astimezone(_BERLIN) if value.tzinfo else value.replace(tzinfo=_BERLIN)
        )
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=_BERLIN)
    return parsed.astimezone(_BERLIN)


def window_cap_status(
    config: dict,
    fuel: str,
    start: Any,
    end: Any,
    at: dt.datetime,
) -> dict[str, Any]:
    """Cap status for a time window [start, end).

    Returns a dict with:
    - ``applicable``: True when enforce mode is active (clipping/blocking applies)
    - ``mode`` / ``active``
    - ``cap_floor``: minimum cap value over the window (when known throughout)
    - ``known_throughout``: a valid non-stale cap exists for every moment
    - ``unknown_reason``: ``price_cap_unknown`` / ``price_cap_stale`` / None
    """
    cfg = config if _looks_normalized(config) else validate_config(config)
    mode = str(cfg.get("mode") or "off").strip().lower()
    active = is_active(cfg, at)
    base = {
        "mode": mode,
        "active": active,
        "applicable": mode == "enforce" and active,
        "cap_floor": None,
        "known_throughout": False,
        "unknown_reason": None,
    }
    if mode == "off" or not active:
        return base
    fuel_norm = _norm_fuel(fuel)
    fuels = cfg.get("fuels") or list(FUELS)
    if fuel_norm not in fuels:
        # Fuel not covered by KHPV (should not happen for e5/e10/diesel).
        return base

    start_dt = _parse_dt_any(start)
    end_dt = _parse_dt_any(end)
    if start_dt is None or end_dt is None:
        base["unknown_reason"] = "price_cap_unknown"
        return base
    if end_dt <= start_dt:
        # Empty/point window: just check start.
        end_dt = start_dt + dt.timedelta(seconds=1)

    # Collect change points: start + any cap valid_from inside (start, end).
    change_points = [start_dt]
    for entry in cfg.get("caps") or []:
        if not isinstance(entry, dict):
            continue
        if _norm_fuel(entry.get("fuel")) != fuel_norm:
            continue
        try:
            vf = _parse_local(entry.get("valid_from"), field="caps[].valid_from")
        except ValueError:
            continue
        if start_dt < vf < end_dt:
            change_points.append(vf)
    change_points.sort()

    floor: float | None = None
    for point in change_points:
        cap = cap_for(cfg, fuel_norm, point)
        if cap is None:
            base["unknown_reason"] = "price_cap_unknown"
            return base
        if cap_is_stale(cfg, cap, at):
            base["unknown_reason"] = "price_cap_stale"
            return base
        value = float(cap["value_eur_l"])
        floor = value if floor is None else min(floor, value)

    base["cap_floor"] = floor
    base["known_throughout"] = floor is not None
    return base


def clip_minima(
    minima: list[list[Any]] | None, cap_floor: float | None
) -> list[list[Any]] | None:
    """Clip a minima matrix at ``cap_floor`` (upper bound).

    Returns a new matrix; ``None`` entries remain ``None``.  If
    ``cap_floor`` is None or minima is None, returns minima unchanged.
    """
    if minima is None or cap_floor is None:
        return minima
    cap = float(cap_floor)
    out: list[list[Any]] = []
    for row in minima:
        if not isinstance(row, list):
            out.append(row)
            continue
        new_row: list[Any] = []
        for value in row:
            if value is None:
                new_row.append(None)
                continue
            try:
                v = float(value)
            except (TypeError, ValueError):
                new_row.append(value)
                continue
            if not math.isfinite(v):
                new_row.append(value)
                continue
            new_row.append(min(v, cap))
        out.append(new_row)
    return out


def clip_window_item(item: dict[str, Any], cap_floor: float | None) -> dict[str, Any]:
    """Clip window expected price at cap_floor (upper bound) and mark it.

    The current anchor/observed price is not part of the window item and is
    never clipped here.  Only ``expected_price`` is capped as an upper bound.
    """
    if not isinstance(item, dict) or cap_floor is None:
        return item
    out = dict(item)
    cap = float(cap_floor)
    expected = out.get("expected_price")
    if expected is not None:
        try:
            exp_f = float(expected)
        except (TypeError, ValueError):
            exp_f = None
        if exp_f is not None and math.isfinite(exp_f) and exp_f > cap:
            out["expected_price"] = round(cap, 3)
            out["capped_by_price_cap"] = True
            out["price_cap_eur_l"] = cap
    if out.get("capped_by_price_cap"):
        # Mark even if the value was already at cap (idempotent).
        out["price_cap_eur_l"] = cap
    return out


def regime_entries(config: dict) -> tuple[dict, ...]:
    """Regime calendar entries (price_cap markers) for the KHPV window.

    Returns () when mode is off.  Entries are engine-compatible dicts.
    """
    cfg = config if _looks_normalized(config) else validate_config(config)
    mode = str(cfg.get("mode") or "off").strip().lower()
    if mode == "off":
        return ()

    fuels = set(cfg.get("fuels") or FUELS)
    caps = [
        c
        for c in (cfg.get("caps") or [])
        if isinstance(c, dict) and _norm_fuel(c.get("fuel")) in fuels
    ]

    # Startkante: erster tatsächlich wirksamer Cap-Zeitpunkt, sonst valid_from.
    start = _parse_local(cfg["valid_from"], field="valid_from")
    if caps:
        cap_starts: list[dt.datetime] = []
        for c in caps:
            try:
                cap_starts.append(
                    _parse_local(c.get("valid_from"), field="caps[].valid_from")
                )
            except ValueError:
                continue
        if cap_starts:
            start = min(cap_starts)

    endkante = _endkante_dt(cfg)
    if endkante <= start:
        # Defensive: keine invertierte Kante erzeugen.
        endkante = _endkante_dt(cfg)

    legal = str(cfg.get("legal_status") or "announced").strip().lower()
    start_status = "in_force" if legal == "confirmed" else "announced"

    start_entry = {
        "announced_local": _iso_local(start),
        "kind": "price_cap",
        "fuel": None,
        "announced_value": None,
        "status": start_status,
        "source": "KHPV-Entwurf 02.12.2026",
    }
    end_entry = {
        "announced_local": _iso_local(endkante),
        "kind": "price_cap",
        "fuel": None,
        "announced_value": None,
        "status": "announced",
        "source": "KHPV-Ende",
    }
    return (start_entry, end_entry)
