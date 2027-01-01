"""Entscheidungs-API für das Frontend — GET /api/v1/decide (Konzept §4, §11.1).

Der eine Endpunkt fürs Frontend: liefert alles, was das UI für die
Startkarte und Detail-Aufklappungen braucht.

Grundsätze:
- Kein erfundener Ankerpreis: Ohne frischen/letzten Preis gibt es keine
  Ersparnis-Rechnung (expected_saving 0, keine Alternativen, action no_advice).
- Kein erfundenes Fenster: Ohne Prognose gibt es keine Fenster
  (windows_today leer, recommended_window null).
- Die €/P-Entscheidungstabelle folgt Konzept §4.1/§4.2/§4.4. Der Advice-Ledger
  misst die Tabellen-Qualität ab Tag 1 (Shadow-Betrieb); angezeigt wird die
  Empfehlung erst nach dem M7-Gate (Konzept §0.4).
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import statistics
from typing import Any, Callable

from .data import haversine_km, metadata, publication
from . import metrics
from .benefit import build_benefit_contract
from .read_state import ReadBundle, load_bundle
from .feedback import (
    M7_MIN_RECOMMENDATIONS,
    load_store,
    record_snapshot,
    select_gate_cohort,
)
from .station_realism import (
    closing_buffer_status,
    stability_discount_eur,
)
from engine.holidays import calendar_hints
from .freshness import FRESH_PRICE_FALLBACK_MINUTES, fresh_threshold_minutes
from .reason_codes import (
    CLOSING_SOON_FILTERED,
    DETOUR_UNFAVORABLE,
    EVENING_DROP_EXPECTED,
    HYSTERESIS_HOLD,
    LOW_TANK_RESERVE,
    UPWARD_MARKET_DRIFT,
    reason_entry,
)
from .decision_policy import (
    HYSTERESIS_EUR,
    policy_summary,
    hysteresis,
    risk_adjusted_saving,
    risk_weight,
    tank_fraction,
    worst_case_saving,
)
from .gate_context import (
    PRICE_STEP_UNSETTLED_CODE,
    price_step_state,
    forecast_calibration_mode,
    normalize_gate_context,
    regime_notice_for,
    statistical_gate_context,
)
from .quantity import QUANTITY_MODES, resolve_quantity
from .regime_monitor import REGIME_WARNING_CODE, station_blocked, station_warning
from .pside import (
    THETA_CT,
    action_p_better,
    expected_net_saving,
    expected_saving,
    expected_window_min_price,
    p_lohnt,
    window_p_details,
)
from .decision_probability import (
    MODE_RAW,
    decision_artifact_for,
    resolve_decision_probability,
)
from .route import (
    AUTO_TIME_VALUE_RULE,
    CIRCUITY,
    _auto_time_value,
    _berlin_hour,
    _parse_float,
    net_economics,
)
from .thresholds import DEFAULT_THRESHOLDS
from engine.timeblocks import REACHABLE_QUANTILES, block_key_utc

FUELS = {"e10", "e5", "diesel"}

# Eine Entscheidung darf nie still scheitern: Was fail-closed abgewiesen wird,
# steht im Log des Dienstes (nicht im Nutzertext — der bleibt knapp).
logger = logging.getLogger("tankapp.decide")

# A2 (F3 „Tank bei ¼ — kann ich warten?“): Reserve als Literzahl, nicht als
# feste km-Zahl — dieselbe Restmenge ist beim Benziner (6 l/100 km) deutlich
# mehr Reichweite als im SUV (10 l/100 km). Faustwert: ~5 l Reserve entspricht
# der typischen Reserveanzeige; daraus wird mit dem persönlichen Verbrauch die
# Reserve-Reichweite. „empty“ = Rest ≤ Reserve → Warten wird blockiert,
# „low“ = Rest ≤ 2 × Reserve → ehrlicher Hinweis, Fenster bleibt machbar.
TANK_RESERVE_LITERS = 5.0
TANK_CAPACITY_DEFAULT_L = 50.0
TANK_PERCENT_MIN, TANK_PERCENT_MAX = 0.0, 100.0
TANK_CAPACITY_MIN, TANK_CAPACITY_MAX = 20.0, 120.0
RANGE_KM_MAX = 1500.0

# B1-Fix: Frische-Schwelle nicht mehr hardcodiert 15 min, sondern aus
# polling.json abgeleitet (``app/freshness.py``). Fallback 15 min.
try:
    from zoneinfo import ZoneInfo

    BERLIN_TZ = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover
    BERLIN_TZ = dt.timezone.utc


def _fresh_threshold_minutes(settings) -> float:
    """Frische-Schwelle der Entscheidung (``app/freshness.py``)."""
    return fresh_threshold_minutes(settings)


def _is_price_fresh(station: dict[str, Any], threshold_minutes: float) -> bool:
    """Ist der Live-Preis dieser Station frisch (< threshold)?"""
    if station.get("price") is None:
        return False
    age = station.get("age_minutes")
    if age is None:
        # Kein Alter → als frisch werten (Server liefert gerade, aber ohne
        # age Feld – konservativ frisch, damit nicht unnötig verrauscht).
        return True
    try:
        age_f = float(age)
    except (TypeError, ValueError):
        return False
    return age_f <= threshold_minutes


# A21-B1.4: Zentrale Aktionsverwendbarkeit (Issue 201). Ein bestandenes,
# **historisches** M7-Gate ersetzt keine aktuelle Evidenz: Eine prädiktive
# Handlung wird nur freigegeben, wenn die gesamte Kette trägt —
#   frisch (Preis) → Station nutzbar → Prognose/Horizont → Herkunft →
#   Pfade → statistisches Gate → Modellvertrag → KHPV/Cap → Regime →
#   zulässige Handlung (M7).
# Die Codes sind der API-/UI-Vertrag (``blocking_reasons``), stabil und
# maschinenlesbar; die Tupelreihenfolge ist die Priorität, in der der erste
# Sperrgrund ``reason_short`` trägt. Bewusst **kein** Kriterium: „PIT
# active“ — eine rohe Veröffentlichung ist freigebbar, nur die Herkunft
# (``origin``) muss bekannt und das Modell aktuell sein.
ACTION_BLOCKING_REASONS = (
    "price_missing",
    "price_stale",
    "station_unusable",
    "data_stale",
    "forecast_missing",
    "forecast_expired",
    "origin_unknown",
    "paths_missing",
    "paths_invalid",
    "quality_missing",
    "quality_gate",
    "model_not_released",
    "price_cap_unknown",
    "price_cap_stale",
    "price_cap_exceeded",
    "regime_check_pending",
    "price_step",
    "m7_pending",
    "tank_full",
    "what_if_only",
)

# Menschliche Sperrgrund-Texte — dieselbe Sprache wie die Tabelle (§4.5).
_BLOCK_REASON_TEXT = {
    "price_missing": (
        "Kein aktueller Preis für diese Station — ohne Anker keine Empfehlung."
    ),
    "price_stale": (
        "Der Preis dieser Station ist nicht mehr frisch — "
        "Empfehlungen brauchen aktuelle Preise."
    ),
    "station_unusable": (
        "Diese Station hat derzeit geschlossen oder ist nicht nutzbar."
    ),
    "data_stale": (
        "Die Prognose beruht auf veralteten Eingangsdaten — keine Handlungsempfehlung."
    ),
    "forecast_missing": ("Keine Prognose verfügbar — Empfehlung erst mit Modelldaten."),
    "forecast_expired": (
        "Der Prognosezeitraum ist abgelaufen — "
        "Empfehlung erst mit dem nächsten Modell-Lauf."
    ),
    "origin_unknown": (
        "Die Prognose nennt keinen Datenstand — Herkunft unbekannt, keine Freigabe."
    ),
    "paths_missing": (
        "Die Prognoseverteilung fehlt — ohne sie keine belastbare Empfehlung."
    ),
    "paths_invalid": (
        "Die Prognoseverteilung enthält ungültige Werte — ohne gültige "
        "Pfade keine belastbare Empfehlung."
    ),
    "quality_missing": (
        "Keine ausreichende Güteinfo (7-Tage-Intervallquote) — "
        "nicht belegt ist keine Aussage."
    ),
    "quality_gate": (
        "Keine klare Empfehlung — Prognose derzeit unsicher "
        "(7-Tage-Intervallquote außerhalb Toleranz). Tank nach Bedarf."
    ),
    "model_not_released": (
        "Dieses Modell ist nicht für Empfehlungen freigegeben — nur der "
        "produktive Vertrag (profile_ar2, gemeinsame Ziehung, Day-Pair) "
        "trägt eine Handlung. Die Preise bleiben vergleichbar."
    ),
    "price_cap_unknown": (
        "Der amtliche Höchstpreis (KHPV) ist aktiv, aber für diese Sorte fehlt "
        "ein gültiger Wert — keine Handlungsempfehlung, bis der Cap eingetragen ist."
    ),
    "price_cap_stale": (
        "Der amtliche Höchstpreis (KHPV) ist aktiv, aber der letzte Wert ist "
        "zu alt — keine Handlungsempfehlung, bis ein aktueller Cap eingetragen ist."
    ),
    "price_cap_exceeded": (
        "Der beobachtete Stationspreis liegt über dem geltenden Höchstpreis (KHPV) — "
        "keine Handlungsempfehlung auf dieser Basis."
    ),
    "regime_check_pending": (
        "An den meisten der letzten 14 Tage stieg der Preis hier außerhalb "
        "von 12 Uhr — die Prognose rechnet mit der 12-Uhr-Regel, deshalb "
        "keine Empfehlung."
    ),
    "price_step": (
        "Rund um eine Steueränderung springt der Preis. Die Prognose lernt "
        "das neue Niveau erst noch — bis dahin keine Empfehlung."
    ),
    # UI-Neugestaltung (2026-09-26): Handlung zuerst, dann der Grund,
    # dann das Nützliche — „Kalibrierung“ bleibt als Fachbegriff stehen
    # (test_b4 prüft auf das Wort).
    "m7_pending": (
        "Keine Empfehlung — die Kalibrierung steht noch aus. "
        "Die Preismeldungen sind unverfälscht, der Preisvergleich bleibt."
    ),
    "tank_full": "Der Tank ist voll — für diese Planung ist keine Tankmenge verfügbar.",
    "what_if_only": (
        "Was-wäre-wenn: Diese Menge ist ein Szenario und gibt keine reale "
        "Aktionsfreigabe."
    ),
}

# Gültigkeitsfenster einer Freigabe — dieselbe 24-h-Altersgrenze wie die
# Anzeigeprüfung des Pi (``rp2.fallback_gui.forecast_valid_for_display``).
FORECAST_MAX_AGE_HOURS = 24
# O4: Unter dieser Fallzahl ist das Rolling-PICP-Badge keine Aussage.
QUALITY_MIN_DAYS = 3


def _has_future_point(points: list[dict[str, Any]], now: dt.datetime) -> bool:
    for point in points or []:
        stamp = _parse_ts(point.get("timestamp"))
        if stamp is not None and stamp > now:
            return True
    return False


def _paths_reason(draws_24h: Any) -> str | None:
    """``paths_missing``/``paths_invalid``/None — Pfade = veröffentlichte Draws.

    Die Minima sind die Simulationspfade der Fensterminima (2-D: Ziehung ×
    Block). Fehlende Pfade sind **kein** Freigabegrund mehr (Issue 201:
    „fehlende Pfade → Median-Potenzial trotzdem prädiktive Aktion“ war der
    Bug) — nichtendliche Werte sind ein eigener Sperrgrund statt einer
    stillen ``None`` in der Prozent-Rechnung.

    O44: Komplette ``None``-Blockspalten (z. B. geschlossene Nachtstunden
    oder Polling-Lücken) sind zulässig — sie tragen für diese Uhrzeit
    keine Aussage. Teilweise ``None``/nichtendliche Werte innerhalb eines
    gestützten Blocks bleiben dagegen ``paths_invalid``.
    """
    minima = draws_24h.get("minima") if isinstance(draws_24h, dict) else None
    if not minima:
        return "paths_missing"
    if not isinstance(minima, (list, tuple)):
        return "paths_invalid"
    rows: list[list[Any]] = []
    width: int | None = None
    for draw in minima:
        entries = list(draw) if isinstance(draw, (list, tuple)) else [draw]
        if not entries:
            return "paths_invalid"
        if width is None:
            width = len(entries)
        elif len(entries) != width:
            return "paths_invalid"
        rows.append(entries)
    if not rows or not width:
        return "paths_missing"
    any_supported_block = False
    for col in range(width):
        none_count = 0
        for row in rows:
            value = row[col]
            if value is None:
                none_count += 1
                continue
            if isinstance(value, bool):
                return "paths_invalid"
            try:
                number = float(value)
            except (TypeError, ValueError):
                return "paths_invalid"
            if not math.isfinite(number):
                return "paths_invalid"
        if none_count == len(rows):
            continue
        if none_count > 0:
            return "paths_invalid"
        any_supported_block = True
    if not any_supported_block:
        return "paths_invalid"
    return None


def _action_blocking_reasons(
    station: dict[str, Any],
    forecast_data: dict[str, Any],
    *,
    fresh_threshold_minutes: float,
    now: dt.datetime,
    fuel: str | None = None,
    khpv_config: dict[str, Any] | None = None,
) -> list[str]:
    """A21-B1.4: Trägt die **aktuelle** Evidenz eine prädiktive Handlung?

    Zentrale Verwendbarkeitsprüfung für jede Handlungsausgabe — auch aus
    Caches und Wiederkehr-Pfaden. Preis- und Potenzialanzeige bleiben davon
    unberührt (Ankerpreis darf der ``last_price``-Fallback sein, die
    Fenster zeigen ihr Median-Potenzial) — nur die **Freigabe** hängt an
    dieser Kette. Ohne Prognose sind die Folgeprüfungen subsumiert; die
    Rückgabe ist in ``ACTION_BLOCKING_REASONS``-Reihenfolge sortiert.
    """
    found: set[str] = set()
    # 1 — frisch: Nur ein frischer Live-Preis trägt die Freigabe. ``price``
    #     ist bereits ``None``, sobald die Beobachtung alt oder die Station
    #     geschlossen ist (``stations()``) — mit ``last_price`` ist der Preis
    #     also *vorhanden, aber alt*.
    if station.get("price") is None:
        if station.get("last_price") is None:
            found.add("price_missing")
        else:
            found.add("price_stale")
    elif not _is_price_fresh(station, fresh_threshold_minutes):
        found.add("price_stale")
    # 2 — Station nutzbar: geschlossene Stationen empfehlen nichts.
    if (station.get("status") or "open") != "open":
        found.add("station_unusable")
    points = forecast_data.get("points") or []
    if not forecast_data or not points:
        found.add("forecast_missing")
        return [r for r in ACTION_BLOCKING_REASONS if r in found]
    # 3 — Prognose/Horizont: gültiger Zeitraum und frische Eingangsdaten.
    if forecast_data.get("stale_data_at_origin") is True:
        found.add("data_stale")
    origin = _parse_ts(forecast_data.get("origin"))
    if origin is None:
        # 4 — Herkunft: ohne bekannten Datenstand ist nichts belegt.
        found.add("origin_unknown")
    else:
        age = now - origin
        if not dt.timedelta(0) <= age <= dt.timedelta(hours=FORECAST_MAX_AGE_HOURS):
            found.add("forecast_expired")
    if not _has_future_point(points, now):
        found.add("forecast_expired")
    # 5 — Pfade: die veröffentlichte Verteilung muss da und reell sein.
    paths = _paths_reason(forecast_data.get("draws_24h"))
    if paths:
        found.add(paths)
    # 6 — statistisches Gate: nicht belegt ist keine Aussage (O4), rot ist
    #     eine aktive Sperre — „kein roter PICP“ ist keine positive Güte.
    rolling = (forecast_data.get("rolling_picp_7d") or {}).get("current") or {}
    badge = rolling.get("badge") if isinstance(rolling, dict) else None
    days = rolling.get("n_days") if isinstance(rolling, dict) else None
    if badge not in ("green", "yellow", "red"):
        found.add("quality_missing")
    else:
        try:
            enough_days = days is not None and int(days) >= QUALITY_MIN_DAYS
        except (TypeError, ValueError):
            enough_days = False
        if not enough_days:
            found.add("quality_missing")
        elif badge == "red":
            found.add("quality_gate")
    # 7 — Modellvertrag (M1/Priorität 7): Nur der produktive Vertrag
    # (profile_ar2, gemeinsame Ziehung, Day-Pair) trägt eine Empfehlung.
    # Ensemble ist deaktiviert (keine Pfadparität), harmonic_ar2 ist
    # experimentell; Alt-Artefakte ohne Vertragsfeld öffnen nichts
    # rückwirkend (A21-B5.1).
    try:
        from .model_contracts import is_forecast_released

        if not is_forecast_released(forecast_data):
            found.add("model_not_released")
    except Exception:
        found.add("model_not_released")
    # 8 — KHPV (Höchstpreis): Im Modus enforce blockiert ein fehlender,
    #     veralteter oder überschrittener Cap die Handlung. In observe nur
    #     Hinweis, kein Blocker. Vor dem Regime-Monitor, damit der Cap-Grund
    #     sichtbar bleibt.
    if khpv_config is not None and fuel:
        try:
            from .khpv import decision_blockers as khpv_blockers

            for code in khpv_blockers(
                khpv_config,
                fuel,
                station.get("price"),
                now,
            ):
                found.add(code)
        except Exception:
            # Defekte KHPV-Konfiguration darf eine enforce-Absicht nicht stumm
            # freigeben; observe/off bleiben harmlos.
            try:
                mode = str((khpv_config or {}).get("mode") or "off").strip().lower()
                if mode == "enforce":
                    found.add("price_cap_unknown")
            except Exception:
                pass
    # 9 — Regime (Priorität 6.4): Nur ein **beharrliches** Muster von
    # 12-Uhr-Verletzungen an dieser Station (mindestens die Hälfte der Tage
    # im 14-Tage-Fenster) sperrt deren Empfehlung. Einzelne Verstöße sind
    # unbestätigt und erscheinen als Hinweis (``_regime_warning``).
    if station_blocked(forecast_data):
        found.add("regime_check_pending")
    return [r for r in ACTION_BLOCKING_REASONS if r in found]


def _regime_warning(forecast_data: dict[str, Any]) -> bool:
    """Unbestätigter Regime-Hinweis an Station oder Kalibrierhülle."""
    if not forecast_data or station_blocked(forecast_data):
        return False
    calibration = forecast_data.get("calibration")
    return station_warning(forecast_data) or bool(
        isinstance(calibration, dict) and calibration.get("regime_warning")
    )


def _action_valid_until(
    station: dict[str, Any],
    forecast_data: dict[str, Any],
    *,
    fresh_threshold_minutes: float,
    now: dt.datetime,
    fuel: str | None = None,
    khpv_config: dict[str, Any] | None = None,
) -> str:
    """Ende der Freigabe-Gültigkeit (ISO) — min(Preisfrische, Modellalter, Cap-Gültigkeit).

    KHPV (enforce+aktiv): die Freigabe endet spätestens an der nächsten
    Cap-Änderung / KHPV-Endkante (``next_change_at``). Damit wird keine
    auf einem Cap basierende Empfehlung über dessen Gültigkeit hinaus
    als gültig ausgewiesen.
    """
    bounds: list[dt.datetime] = []
    age = station.get("age_minutes")
    try:
        age_f = float(age) if age is not None else None
    except (TypeError, ValueError):
        age_f = None
    if age_f is not None:
        remaining = max(0.0, fresh_threshold_minutes - age_f)
        bounds.append(now + dt.timedelta(minutes=remaining))
    origin = _parse_ts(forecast_data.get("origin"))
    if origin is not None:
        bounds.append(origin + dt.timedelta(hours=FORECAST_MAX_AGE_HOURS))

    # KHPV: Cap-Gültigkeit / Cap-Wechsel begrenzt die Freigabe.
    if khpv_config and fuel:
        try:
            from . import khpv as _khpv

            mode = str((khpv_config or {}).get("mode") or "off").strip().lower()
            if mode == "enforce" and _khpv.is_active(khpv_config, now):
                st = _khpv.state_for(khpv_config, fuel, now)
                # next_change_at covers both cap-valid_from changes and endkante.
                # These are Berlin wall-clock local strings (khpv._iso_local) —
                # parse with khpv's parser, NOT _parse_ts (which assumes UTC for naive).
                for key in ("next_change_at", "effective_until"):
                    raw = st.get(key)
                    if not raw:
                        continue
                    cap_bound = None
                    try:
                        cap_bound = _khpv._parse_local(str(raw), field=key)
                    except Exception:
                        cap_bound = _parse_ts(str(raw))
                    if cap_bound is not None:
                        bounds.append(cap_bound)
        except Exception:
            # Defekte KHPV-Konfiguration darf keine bestehende Freigabe
            # verlängern; im Zweifel gilt die strengere (nicht-KHPV) Grenze.
            pass

    if not bounds:
        bounds.append(now + dt.timedelta(minutes=fresh_threshold_minutes))
    return min(bounds).isoformat()


def release_still_valid(decide_res: dict[str, Any] | None, now: dt.datetime) -> bool:
    """A21-B1.4: Darf eine gecachte Freigabe noch gezeigt werden?

    Eine freigegebene Aktion trägt ``valid_until``; abgelaufen darf sie aus
    **keinem** Cache erneut erscheinen (Overview-Cache-Hit, Übergabe,
    Wiederkehr). ``no_advice`` ohne ``valid_until`` altert nicht — eine
    Ablehnung ist zeitunabhängig gültig. Unlesbare Gültigkeit wird als
    abgelaufen gewertet (fail-safe, im Zweifel neu berechnen).
    """
    if not isinstance(decide_res, dict):
        return True
    raw = decide_res.get("valid_until")
    if not raw:
        return True
    until = _parse_ts(raw)
    if until is None:
        return False
    return now < until


def _parse_ts(value: Any) -> dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp


def _q50(point: dict[str, Any]) -> float | None:
    try:
        value = float(point.get("q50"))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _parse_deadline(value: Any) -> dt.datetime | None:
    """Spätestmöglicher Tankzeitpunkt ``latest_by`` (Konzept §4.1/§4.3/§11.1).

    ISO-Zeitstempel (mit Zone) oder naive ISO-Zeit — naive wird als
    Europe/Berlin gelesen, weil die App Zeiten lokal anzeigt und UTC
    speichert. ``None`` bei leerem Wert, ``False`` bei Müll (Aufrufer
    antwortet dann mit 400 statt still zu ignorieren).
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        stamp = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False  # type: ignore[return-value]
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=BERLIN_TZ)
    return stamp


def _calendar_block_key(stamp: dt.datetime) -> dt.datetime:
    """Kanonische UTC-Identität desselben DST-sicheren 2-h-Blocks wie der Worker."""
    return block_key_utc(stamp, "Europe/Berlin", 120)


def _reachable_quantile_setting(settings) -> float | None:
    """Welches Fenster-Quantil die Policy nutzt — None = ex-post-Minimum."""
    raw = getattr(settings, "reachable_quantile", None)
    # Settings trägt den Wert bereits via TANKAPP_REACHABLE_QUANTILE — Env-
    # Fallback nur für Ad-hoc-A/B ohne Settings-Neustart.
    if raw is None:
        import os

        env = os.environ.get("TANKAPP_REACHABLE_QUANTILE", "").strip().lower()
        if not env or env in ("none", "null", "min", "minimum", "off"):
            return None
        try:
            raw = float(env.replace(",", "."))
        except ValueError:
            return None
    try:
        value = float(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None
    if value is None:
        return None
    if value in REACHABLE_QUANTILES:
        return value
    if value in (0.0, 1.0):
        return None
    return None


def _decode_quantile_payload(payload: dict[str, Any] | None) -> list[list[Any]] | None:
    """Dekodiere komprimierte Block-Quantil-Payload (O22-kompakt)."""
    if not isinstance(payload, dict):
        return None
    try:
        if payload.get("version") != 1 or payload.get("encoding") != "zlib-int32-1e4":
            return None
        rows = payload.get("rows")
        cols = payload.get("columns")
        b64 = payload.get("minima_b64")
        if (
            not isinstance(rows, int)
            or not isinstance(cols, int)
            or not isinstance(b64, str)
        ):
            return None
        if not 0 <= rows <= 500 or not 0 <= cols <= 200 or len(b64) > 500_000:
            return None
        import base64
        import struct
        import zlib

        packed = base64.b64decode(b64, validate=True)
        expected = rows * cols * 4
        inflater = zlib.decompressobj()
        raw = inflater.decompress(packed, expected + 1)
        if len(raw) != expected or not inflater.eof or inflater.unused_data:
            return None
        flat = struct.unpack(f"<{rows * cols}i", raw)
        matrix: list[list[Any]] = []
        for r in range(rows):
            row = []
            for c in range(cols):
                val = flat[r * cols + c]
                row.append(None if val == -2147483648 else val / 10000)
            matrix.append(row)
        return matrix
    except Exception:
        return None


def _effective_draw_minima(
    draws: dict[str, Any] | None, quantile: float | None
) -> list[list[Any]] | None:
    """Wähle minima vs. erreichbares Quantil je Policy — fallback auf minima."""
    if not isinstance(draws, dict):
        return None
    if quantile == 0.25:
        val = draws.get("quantile_25")
        if isinstance(val, list):
            return val
        decoded = _decode_quantile_payload(val) if isinstance(val, dict) else None
        if decoded is not None:
            return decoded
    if quantile == 0.50:
        val = draws.get("quantile_50")
        if isinstance(val, list):
            return val
        decoded = _decode_quantile_payload(val) if isinstance(val, dict) else None
        if decoded is not None:
            return decoded
    return draws.get("minima")


def _sliding_draws_for_quantile(
    draws: dict[str, Any] | None, quantile: float | None
) -> dict[str, Any] | None:
    """Sliding-Payload für das gewählte Quantil — fallback auf klassisch."""
    if not isinstance(draws, dict):
        return None
    if quantile == 0.25 and isinstance(draws.get("sliding_q25"), dict):
        # Temporär als „sliding“ umverpacken, damit _sliding_draws es versteht.
        return _sliding_draws(
            {"sliding": draws.get("sliding_q25"), "n": draws.get("n")}
        )
    if quantile == 0.50 and isinstance(draws.get("sliding_q50"), dict):
        return _sliding_draws(
            {"sliding": draws.get("sliding_q50"), "n": draws.get("n")}
        )
    return _sliding_draws(draws)


def _sliding_draws(draws: dict[str, Any] | None) -> dict[str, Any] | None:
    """Decode and validate the additive hourly-grid artifact with strict bounds."""
    import base64
    import struct
    import zlib

    if not isinstance(draws, dict) or not isinstance(draws.get("sliding"), dict):
        return None
    data = draws["sliding"]
    try:
        starts = data["starts"]
        rows = data["rows"]
        if (
            data["version"] != 1
            or data["encoding"] != "zlib-int32-1e4"
            or data["stride_minutes"] != 60
            or data["block_minutes"] != 120
            or type(data["step_minutes"]) is not int
            or data["step_minutes"] <= 0
            or 60 % data["step_minutes"] != 0
            or type(rows) is not int
            or not 0 <= rows <= 500
            or not isinstance(starts, list)
            or len(starts) > 168
            or rows != draws.get("n")
        ):
            return None
        parsed = [_parse_ts(item) for item in starts]
        if any(stamp is None for stamp in parsed):
            return None
        if any(b - a != dt.timedelta(hours=1) for a, b in zip(parsed, parsed[1:])):
            return None
        if any(block_key_utc(stamp, "Europe/Berlin", 60) != stamp for stamp in parsed):
            return None
        encoded = data["minima_b64"]
        if not isinstance(encoded, str) or len(encoded) > 500_000:
            return None
        packed = base64.b64decode(encoded, validate=True)
        expected = rows * len(starts) * 4
        inflater = zlib.decompressobj()
        raw = inflater.decompress(packed, expected + 1)
        if len(raw) != expected or not inflater.eof or inflater.unused_data:
            return None
        flat = struct.unpack(f"<{rows * len(starts)}i", raw)
        matrix = [
            [
                None if x == -2147483648 else x / 10000
                for x in flat[i * len(starts) : (i + 1) * len(starts)]
            ]
            for i in range(rows)
        ]
        return {
            "blocks": [
                {
                    "start": stamp.isoformat(),
                    "end": (stamp + dt.timedelta(hours=2)).isoformat(),
                }
                for stamp in parsed
            ],
            "minima": matrix,
            "stride_minutes": 60,
            "step_minutes": data["step_minutes"],
            "suffix_minima": None,
        }
    except (KeyError, ValueError, TypeError, OverflowError, struct.error, zlib.error):
        return None


def _block_for_window(draws: dict[str, Any], window_start: str) -> int | None:
    """Index des veröffentlichten Blocks zu einem Fensterbeginn.

    Worker und API verwenden beide die UTC-Identität des lokalen
    Kalenderblocks. Das ist absichtlich kein ``floor`` auf der lokalisieren
    Zeit: Bei der zweiten 02:00-Stunde wäre diese Operation mehrdeutig.
    """
    stamp = _parse_ts(window_start)
    if stamp is None:
        return None
    target = stamp if draws.get("stride_minutes") == 60 else _calendar_block_key(stamp)
    for index, block in enumerate(draws.get("blocks", []) or []):
        if _parse_ts(block.get("start")) == target:
            return index
    return None


def _event_p_draws(
    *,
    requested_mode: str,
    rec_decision_view: dict[str, Any] | None,
    rec_draw_view: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, str]:
    """Die **eine** Verteilung der Event-P: ``(draws, domäne)``.

    Domäne ist ``decoupled`` (Fensterminima des Entscheidungspfads) oder
    ``raw`` (Vollpfad-Minima). Tabelle, Hysterese, Schattenmessung und die
    Veröffentlichung lesen **dieselbe** Wahl aus dieser Funktion — der
    einzige verbleibende Unterschied ist die dokumentierte Temperatur-/Platt-
    Abbildung der publizierten Zahl (``resolve_decision_probability``).

    Ehrlicher Rückfall statt stiller Umdeutung: Fehlt der Entscheidungspfad
    (``rec_decision_view is None``) oder gilt der historische Modus ``raw``,
    zählt die Tabelle den Vollpfad — genau die Verteilung, die in diesem Fall
    auch publiziert wird (``decoupled_unavailable`` → ``raw``). Es gibt keinen
    Pfad, auf dem Handlung und gemeldete Zahl aus zwei Verteilungen stammen.
    """
    if requested_mode != MODE_RAW and rec_decision_view is not None:
        return rec_decision_view, "decoupled"
    return rec_draw_view, MODE_RAW


def _p_besser_value(
    draws: dict[str, Any] | None,
    window_start: str | None,
    anchor: float | None,
    action: str = "wait",
) -> float | None:
    """Aktions-P aus der bereits auf das Fenster begrenzten Matrix."""
    if not draws or not window_start or anchor is None:
        return None
    minima = draws.get("minima")
    if not minima:
        return None
    return action_p_better(
        minima, _block_for_window(draws, window_start), anchor, action, THETA_CT
    )


def _window_p_value(
    draws: dict[str, Any] | None, window_start: str | None
) -> dict[str, Any] | None:
    """F3 probability including the comparable, baseline-normalized display value."""
    if not draws or not window_start:
        return None
    minima = draws.get("minima")
    if not minima:
        return None
    return window_p_details(
        minima,
        _block_for_window(draws, window_start),
        block_hours=1.0 if draws.get("stride_minutes") == 60 else 2.0,
    )


def _policy_draws(
    draws: dict[str, Any] | None, quantile: float | None, *, sliding: bool = False
) -> dict[str, Any] | None:
    """Draws mit der Policy-Entscheidung: ex-post-Minimum vs. erreichbares Quantil.

    Gibt eine Kopie der Draws zurück, deren ``minima``-Matrix dem gewählten
    Zeit-Quantil entspricht (Phase 3, WP2). Altveröffentlichungen ohne
    Quantil-Felder fallen ehrlich auf das klassische Minimum zurück.
    """
    if not isinstance(draws, dict):
        return None
    if sliding:
        decoded = _sliding_draws_for_quantile(draws, quantile)
        return decoded
    # Nicht-sliding: Block-Quantil über ``quantile_25``/``quantile_50`` oder Fallback.
    effective = _effective_draw_minima(draws, quantile)
    if effective is None:
        return None
    # Nur die Minima-Matrix tauschen — Blöcke, Scope etc. identisch.
    return {**draws, "minima": effective}


def _draws_for_window(
    window: dict[str, Any],
    draws: dict[str, Any] | None,
    latest_by: dt.datetime | None = None,
    *,
    quantile: float | None = None,
) -> tuple[dict[str, Any] | None, int | None, str]:
    """Return draw minima only when they cover the *same* usable time range.

    A published block minimum includes every point in that block. It must not
    be reused after the current point or a deadline has cut the block. Until a
    point-level/suffix artifact is published, the API deliberately returns no
    distribution-based minimum for such a partial block; the q50 median still
    describes the visible usable points. This is a missing-evidence state, not
    an invented partial minimum.

    Phase 3 (WP2): bei überlappenden 2-h-Fenstern (sliding) wird je Policy
    das passende Zeit-Quantil gewählt — ex-post-Minimum oder erreichbares
    Quantil (25 %/Median). Altveröffentlichungen ohne Quantil-Feld fallen
    auf das klassische Minimum zurück.
    """
    if not draws:
        return None, None, "unavailable"
    # Sliding-Fenster brauchen die decodierte Quantil-Payload, nicht-sliding
    # die Block-Quantil-Matrix. Die Policy-Quantile werden über den
    # ``quantile``-Parameter gesteuert; None = klassisches Minimum.
    if window.get("_sliding"):
        draws = _policy_draws(draws, quantile, sliding=True)
        if draws is None:
            return None, None, "unavailable"
    elif quantile is not None:
        draws = _policy_draws(draws, quantile, sliding=False)
        if draws is None:
            return None, None, "unavailable"
    block_idx = _block_for_window(
        draws,
        window.get("_block_start") if window.get("_sliding") else window.get("start"),
    )
    if block_idx is None:
        return None, None, "unavailable"
    blocks = draws.get("blocks") or []
    try:
        block_start = _parse_ts(blocks[block_idx].get("start"))
        block_end = _parse_ts(blocks[block_idx].get("end"))
        window_start = _parse_ts(window.get("start"))
    except (IndexError, AttributeError):
        return None, None, "unavailable"
    if block_start is None or block_end is None or window_start is None:
        return None, None, "unavailable"
    if latest_by is not None and latest_by < block_end:
        return None, None, "partial_without_prefix_artifact"
    if window.get("_sliding"):
        window_end = _parse_ts(window.get("end"))
        # Der Block endet regulär am letzten Punkt, für den es überhaupt eine
        # Prognose gibt. Vor der Nachtlücke (Polling-Ende) liegt der vor dem
        # Rasterende; die Pfade haben dort ebenfalls keine Werte, das Minimum
        # deckt also exakt dieses Fenster ab. Vorher galt jedes 23-Uhr-Fenster
        # als gekürzt, verlor seine Verteilungs-P und fiel aus dem M7-Gate.
        regular_end = _parse_ts(window.get("_block_last")) or (
            block_end - dt.timedelta(minutes=draws["step_minutes"])
        )
        if window_end != regular_end:
            return None, None, "partial_without_prefix_artifact"
    if window_start != block_start:
        # Das Suffix-Artefakt speichert nur Minima, keine Zeitquantile.
        # Es darf nie auf eine Quantilmatrix aufaddiert werden.
        if quantile is not None:
            return None, None, "partial_without_suffix_artifact"
        suffix = draws.get("suffix_minima")
        if isinstance(suffix, dict) and suffix.get("block") == block_idx:
            return draws, block_idx, "suffix_artifact"
        # Publications before A21-B4.2 have no partial-range artifact. Read
        # them compatibly but label the evidence instead of pretending it is
        # an exact suffix; fresh worker publications always take the branch
        # above or expose an honest missing-evidence scope.
        if "suffix_minima" not in draws:
            return draws, block_idx, "legacy_whole_block"
        return None, None, "partial_without_suffix_artifact"
    return draws, block_idx, "whole_published_block"


def _scoped_minima(
    window: dict[str, Any],
    draws: dict[str, Any] | None,
    block_idx: int | None,
    draw_scope: str,
) -> tuple[list[list[Any]] | None, int | None]:
    """Read whole-block or exact origin-block suffix draw minima."""
    if not draws or block_idx is None:
        return None, None
    if draw_scope in {"whole_published_block", "legacy_whole_block"}:
        return draws.get("minima"), block_idx
    if draw_scope != "suffix_artifact":
        return None, None
    suffix = draws.get("suffix_minima")
    if not isinstance(suffix, dict) or suffix.get("block") != block_idx:
        return None, None
    starts = suffix.get("starts") or []
    target = _parse_ts(window.get("start"))
    if target is None:
        return None, None
    offset = next(
        (
            position
            for position, value in enumerate(starts)
            if _parse_ts(value) == target
        ),
        None,
    )
    if offset is None:
        return None, None
    rows = suffix.get("minima")
    if rows is None and suffix.get("encoding") == "uint16_delta_1e4_from_block_minimum":
        import base64
        import struct

        try:
            row_count = int(suffix.get("rows"))
            column_count = int(suffix.get("columns"))
            raw = base64.b64decode(suffix.get("minima_b64", ""), validate=True)
            deltas = struct.unpack(
                f"<{row_count * column_count}H",
                raw,
            )
        except (TypeError, ValueError, struct.error):
            return None, None
        rows = []
        original = draws.get("minima") or []
        missing = int(suffix.get("missing", 65535))
        for row_number in range(row_count):
            base = (
                original[row_number][block_idx]
                if row_number < len(original)
                and isinstance(original[row_number], list)
                and block_idx < len(original[row_number])
                else None
            )
            row = []
            for delta in deltas[
                row_number * column_count : (row_number + 1) * column_count
            ]:
                if delta == missing or not isinstance(base, (int, float)):
                    row.append(None)
                else:
                    row.append(round(float(base) + delta / 10000.0, 4))
            rows.append(row)
    rows = rows or []
    column = [
        row[offset] for row in rows if isinstance(row, list) and offset < len(row)
    ]
    original = draws.get("minima") or []
    replaced = [list(row) for row in original if isinstance(row, list)]
    for position, value in enumerate(column):
        if position < len(replaced) and block_idx < len(replaced[position]):
            replaced[position][block_idx] = value
    return replaced, block_idx


def _khpv_window_args(
    khpv_config: dict[str, Any] | None,
    fuel: str,
    window: dict[str, Any],
    at: dt.datetime,
) -> dict[str, Any]:
    """KHPV-Clipping-Args für ein Fenster (enforce: clip/suppress; observe: nichts)."""
    if not khpv_config or not isinstance(khpv_config, dict):
        return {}
    mode = str(khpv_config.get("mode") or "off").strip().lower()
    if mode == "off":
        return {}
    try:
        from . import khpv as _khpv_mod

        if not _khpv_mod.is_active(khpv_config, at):
            return {}
        st = _khpv_mod.window_cap_status(
            khpv_config, fuel, window.get("start"), window.get("end"), at
        )
    except Exception:
        if mode == "enforce":
            return {"khpv_cap_floor": None, "khpv_suppress_draws": True}
        return {}
    if mode == "enforce":
        if st.get("known_throughout") and st.get("cap_floor") is not None:
            return {
                "khpv_cap_floor": float(st["cap_floor"]),
                "khpv_suppress_draws": False,
            }
        # Nicht durchgehend bekannt im enforce-Modus: keine Draw-Minima/Savings.
        return {"khpv_cap_floor": None, "khpv_suppress_draws": True}
    # observe: keine Blocker, kein Clipping.
    return {}


def _format_window_item(
    w: dict[str, Any],
    draws: dict[str, Any] | None,
    anchor: float | None,
    liters: float,
    latest_by: dt.datetime | None = None,
    *,
    quantile: float | None = None,
    khpv_cap_floor: float | None = None,
    khpv_suppress_draws: bool = False,
) -> dict[str, Any]:
    """Formatiert ein Fenster aus genau seinem ausführbaren Restzeitraum."""
    scoped_draws, block_idx, draw_scope = _draws_for_window(
        w, draws, latest_by, quantile=quantile
    )
    minima, minima_idx = _scoped_minima(w, scoped_draws, block_idx, draw_scope)
    if khpv_suppress_draws:
        minima, minima_idx = None, None
    elif khpv_cap_floor is not None:
        try:
            from .khpv import clip_minima as _clip_minima

            minima = _clip_minima(minima, khpv_cap_floor)
        except Exception:
            pass
    saving_draws = (
        expected_saving(minima, minima_idx, anchor, liters)
        if minima and block_idx is not None and anchor is not None
        else None
    )
    net_draws = (
        expected_net_saving(minima, minima_idx, anchor, liters)
        if minima and block_idx is not None and anchor is not None
        else None
    )
    expected_price = w["expected_price"]
    capped = False
    if (
        khpv_cap_floor is not None
        and not khpv_suppress_draws
        and expected_price is not None
    ):
        try:
            ep = float(expected_price)
            cap = float(khpv_cap_floor)
            if math.isfinite(ep) and math.isfinite(cap) and ep > cap:
                expected_price = round(cap, 3)
                capped = True
        except (TypeError, ValueError):
            pass
    saving_median = (
        round(max(0.0, (anchor - expected_price) * liters), 2)
        if anchor is not None and expected_price is not None
        else None
    )
    min_price = (
        expected_window_min_price(minima, minima_idx)
        if minima and minima_idx is not None
        else None
    )
    draw_view = (
        {**scoped_draws, "minima": minima}
        if scoped_draws and minima is not None
        else None
    )
    p_info = (
        _window_p_value(
            draw_view, w.get("_block_start") if w.get("_sliding") else w["start"]
        )
        if draw_view
        else None
    )
    item = {
        "start": w["start"],
        "end": w["end"],
        "expected_price": expected_price,
        "draw_scope": draw_scope,
        "expected_min_price": min_price,
        "expected_saving_eur": (
            saving_draws if saving_draws is not None else saving_median
        ),
        "expected_saving_median_eur": saving_median,
        "expected_net_saving_eur": net_draws,
        "p": (p_info or {}).get("normalized"),
        "p_raw": (p_info or {}).get("raw"),
        "p_competitors": (p_info or {}).get("competitors"),
        "p_baseline": (p_info or {}).get("baseline"),
        "wh_weight": w.get("wh_weight"),
    }
    if capped:
        item["capped_by_price_cap"] = True
        item["price_cap_eur_l"] = float(khpv_cap_floor)
    if khpv_suppress_draws:
        item["price_cap_unknown"] = True
    return item


def _wh_weight(
    profile: list[Any] | None,
    start: Any,
    end: Any,
) -> float | None:
    """Mean receipt availability of a window from a 24h or 7×24 profile.

    The 24-vector path remains for old callers/tests. New decision windows use
    local weekday + hour from their ISO timestamps, so Saturday 10:00 is not
    accidentally scored with Monday's commuter weight (O2).
    """
    if not profile or start is None or end is None:
        return None
    is_weekday = len(profile) == 7 and all(
        isinstance(day, list) and len(day) == 24 for day in profile
    )
    if is_weekday:
        start_stamp, end_stamp = _parse_ts(start), _parse_ts(end)
        if start_stamp is None or end_stamp is None:
            return None
        if end_stamp <= start_stamp:
            end_stamp = start_stamp + dt.timedelta(minutes=15)
        total, count = 0.0, 0
        stamp = start_stamp
        while stamp < end_stamp:
            local = stamp.astimezone(BERLIN_TZ)
            total += float(profile[local.weekday()][local.hour])
            count += 1
            stamp += dt.timedelta(minutes=15)
        return round(total / count, 6) if count else None
    if len(profile) != 24:
        return None
    try:
        start_hour, end_hour = float(start), float(end)
    except (TypeError, ValueError):
        return None
    if end_hour <= start_hour:
        end_hour = start_hour + 0.25
    total, count = 0.0, 0
    hour = start_hour
    while hour < end_hour - 1e-9:
        total += float(profile[int(hour) % 24])
        count += 1
        hour += 0.25
    return round(total / count, 6) if count else None


def _rank_windows(
    windows: list[dict[str, Any]],
    wh_hours: list[float] | None = None,
    anchor: float | None = None,
) -> list[dict[str, Any]]:
    """Reihenfolge der F3-Fenster: Preis — ab ≥ 8 Füllungen gewichtet (A9).

    Ohne persönliches Profil bleibt es bei der reinen Preisreihenfolge
    (bitgleich zur Version vor 0.31.0). Mit Profil zählt die **erwartet
    realisierte** Ersparnis: ``w̄(Fenster) · (Referenz − erwarteter Preis)``.
    Ein 3-Uhr-Fenster, in dem der Nutzer nie tankt, steht damit hinter einem
    geringfügig teureren Feierabend-Fenster. Referenz ist der Ankerpreis,
    fehlt er, das teuerste Fenster der Auswahl.
    """
    if not windows:
        return windows
    for window in windows:
        window["wh_weight"] = _wh_weight(
            wh_hours, window.get("start"), window.get("end")
        )
    if not wh_hours:
        windows.sort(key=lambda w: (w["expected_price"], w["start"]))
        return windows

    reference = (
        float(anchor)
        if anchor is not None
        else max(float(w["expected_price"]) for w in windows)
    )

    def score(window: dict[str, Any]) -> float:
        weight = window.get("wh_weight") or 0.0
        return weight * max(0.0, reference - float(window["expected_price"]))

    windows.sort(
        key=lambda w: (
            -score(w),
            float(w["expected_price"]),
            str(w.get("start") or ""),
        )
    )
    return windows


def _overlapping_windows(
    points: list[dict[str, Any]],
    clock_now: dt.datetime,
    latest_by: dt.datetime | None,
    sliding: dict[str, Any],
    *,
    today_only: bool,
    wh_hours: list[float] | None,
    anchor: float | None,
) -> list[dict[str, Any]]:
    entries = sorted(
        (stamp, value)
        for p in points
        if (stamp := _parse_ts(p.get("timestamp"))) is not None
        and (value := _q50(p)) is not None
    )
    windows = []
    today = clock_now.astimezone(BERLIN_TZ).date()
    for block in sliding["blocks"]:
        start = _parse_ts(block["start"])
        end = _parse_ts(block["end"])
        if today_only and start.astimezone(BERLIN_TZ).date() != today:
            continue
        usable = [
            (t, v)
            for t, v in entries
            if start <= t < end
            and t >= clock_now
            and (latest_by is None or t <= latest_by)
        ]
        if not usable:
            continue
        first, last = usable[0][0], usable[-1][0]
        block_last = max(t for t, _ in entries if start <= t < end)
        local_start, local_end = first.astimezone(BERLIN_TZ), last.astimezone(BERLIN_TZ)
        windows.append(
            {
                "_block_last": block_last.isoformat(),
                "start": first.isoformat(),
                "end": last.isoformat(),
                "expected_price": round(statistics.median(v for _, v in usable), 3),
                "start_hour": round(local_start.hour + local_start.minute / 60, 2),
                "end_hour": round(local_end.hour + local_end.minute / 60, 2),
                "_block_start": start.isoformat(),
                "_sliding": True,
            }
        )
    return _rank_windows(windows, wh_hours=wh_hours, anchor=anchor)[:3]


def _today_windows(
    points: list[dict[str, Any]],
    clock_now: dt.datetime,
    latest_by: dt.datetime | None = None,
    wh_hours: list[float] | None = None,
    anchor: float | None = None,
) -> list[dict[str, Any]]:
    """2-h-Blöcke (Berlin) des Heute-Forecasts, billigste zuerst.

    Fenstergrenzen sind echte Prognose-Zeitstempel (ISO), keine erfundenen
    Stunden. Nur Blöcke, die noch nicht vollständig vergangen sind.
    ``latest_by`` **verkürzt** die Blöcke auf die Rasterpunkte ≤ latest_by
    (``usable``): Das Fenster bleibt sichtbar, solange sein Anfang recht-
    zeitig erreichbar ist; erst wenn ``latest_by`` vor dem Fensterbeginn
    liegt, entfällt es (Kipp-Punkt = Fensterbeginn, Befund A7 vom
    23.09.2026 — frühere Texte behaupteten „endet vor", das Verhalten war
    immer die Kürzung).

    ``wh_hours`` (persönliches Tankzeit-Profil, A9) gewichtet die Reihenfolge;
    ohne Profil zählt allein der Preis.
    """
    blocks: dict[dt.datetime, list[tuple[dt.datetime, float]]] = {}
    for point in points:
        stamp = _parse_ts(point.get("timestamp"))
        q50 = _q50(point)
        if stamp is None or q50 is None:
            continue
        key = _calendar_block_key(stamp)
        blocks.setdefault(key, []).append((stamp, q50))
    today_key = clock_now.astimezone(BERLIN_TZ).date()
    windows = []
    for block_start, entries in blocks.items():
        if block_start.astimezone(BERLIN_TZ).date() != today_key:
            continue
        usable = [
            (stamp, q50)
            for stamp, q50 in sorted(entries, key=lambda entry: entry[0])
            if stamp >= clock_now and (latest_by is None or stamp <= latest_by)
        ]
        if not usable:
            continue  # Kein tatsächlich noch erreichbarer Rasterpunkt.
        start, end = usable[0][0], usable[-1][0]
        median = round(statistics.median(q for _, q in usable), 3)
        start_berlin = start.astimezone(BERLIN_TZ)
        end_berlin = end.astimezone(BERLIN_TZ)
        windows.append(
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "expected_price": median,
                "start_hour": round(start_berlin.hour + start_berlin.minute / 60.0, 2),
                "end_hour": round(end_berlin.hour + end_berlin.minute / 60.0, 2),
                "_block_start": block_start.isoformat(),
            }
        )
    return _rank_windows(windows, wh_hours=wh_hours, anchor=anchor)[:3]


def _week_windows(
    points_7d: list[dict[str, Any]],
    clock_now: dt.datetime,
    latest_by: dt.datetime | None = None,
    wh_hours: list[float] | None = None,
    anchor: float | None = None,
) -> list[dict[str, Any]]:
    """2-h-Blöcke (Berlin) über den 7-Tage-Horizont, billigste zuerst.

    Dieselbe Blockstruktur wie ``_today_windows`` — F3 zeigt über die ganze
    Woche echte Fenster (nicht nur den billigsten Punkt je Tag, Prüfstand
    §1.4). Nur Blöcke, die noch nicht vollständig vergangen sind, und mit
    ``latest_by`` nur Blöcke, die vor dem spätesten Tankzeitpunkt enden.
    """
    blocks: dict[dt.datetime, list[tuple[dt.datetime, float]]] = {}
    for point in points_7d:
        stamp = _parse_ts(point.get("timestamp"))
        q50 = _q50(point)
        if stamp is None or q50 is None:
            continue
        key = _calendar_block_key(stamp)
        blocks.setdefault(key, []).append((stamp, q50))
    windows = []
    for block_start, entries in blocks.items():
        usable = [
            (stamp, q50)
            for stamp, q50 in sorted(entries, key=lambda entry: entry[0])
            if stamp >= clock_now and (latest_by is None or stamp <= latest_by)
        ]
        if not usable:
            continue  # Kein tatsächlich noch erreichbarer Rasterpunkt.
        start, end = usable[0][0], usable[-1][0]
        median = round(statistics.median(q for _, q in usable), 3)
        start_berlin = start.astimezone(BERLIN_TZ)
        end_berlin = end.astimezone(BERLIN_TZ)
        windows.append(
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "expected_price": median,
                "start_hour": round(start_berlin.hour + start_berlin.minute / 60.0, 2),
                "end_hour": round(end_berlin.hour + end_berlin.minute / 60.0, 2),
                "_block_start": block_start.isoformat(),
            }
        )
    return _rank_windows(windows, wh_hours=wh_hours, anchor=anchor)[:3]


def _coords(station: dict[str, Any]) -> tuple[float, float] | None:
    lat, lon = station.get("lat"), station.get("lon")
    if (
        type(lat) in (int, float)
        and type(lon) in (int, float)
        and math.isfinite(lat)
        and math.isfinite(lon)
    ):
        return (float(lat), float(lon))
    return None


def _de_km(km: float) -> str:
    """Kilometer deutsch formatiert (ganzzahlig, Punkt als Tausendertrennzeichen)."""
    return f"{km:,.0f}".replace(",", ".")


def tank_context(
    tank_percent: float | None,
    tank_capacity_l: float | None,
    range_km_input: float | None,
    consumption: float,
) -> dict[str, Any] | None:
    """A2: Restreichweite und Warte-Risiko aus der Tankstand-Eingabe (F3).

    Eingabe ist entweder ``range_km`` (Rest-km direkt, z. B. aus dem
    Bordcomputer) oder ``tank_percent`` (Füllstand, der über Tankgröße und
    Verbrauch in Reichweite übersetzt wird). Ohne eine der beiden Angaben
    liefert die Funktion ``None`` — die App sagt dann nichts über den
    Tankstand statt etwas zu raten.

    ``state``:
    - ``empty``: Rest ≤ Reserve-Reichweite → Warten wird als riskant benannt
      und blockiert die Warte-Empfehlung („Reserve reicht ~X km“).
    - ``low``: Rest ≤ 2 × Reserve → Hinweis, Fenster bleibt machbar.
    - ``ok``: kein Tankstand-Hinweis.
    """
    capacity = (
        tank_capacity_l if tank_capacity_l is not None else TANK_CAPACITY_DEFAULT_L
    )
    if range_km_input is not None:
        range_km = float(range_km_input)
        source = "input"
    elif tank_percent is not None:
        range_km = (
            capacity * (float(tank_percent) / 100.0) / max(0.1, consumption) * 100.0
        )
        source = "computed"
    else:
        return None

    reserve_km = TANK_RESERVE_LITERS / max(0.1, consumption) * 100.0
    if range_km <= reserve_km:
        state = "empty"
    elif range_km <= 2.0 * reserve_km:
        state = "low"
    else:
        state = "ok"

    message = None
    if state == "empty":
        message = (
            f"Warten riskant: Der Tankrest reicht für etwa {_de_km(range_km)} km — "
            f"das ist Reservebereich (unter ~{_de_km(reserve_km)} km bei "
            f"{_de_km(consumption)} l/100 km). Tank jetzt, nicht auf das Fenster warten."
        )
    elif state == "low":
        message = (
            f"Tankstand knapp: Der Rest reicht für etwa {_de_km(range_km)} km. "
            "Das Fenster ist machbar, solange du bis dahin nicht deutlich mehr fährst."
        )

    return {
        "input": source,
        "tank_percent": tank_percent,
        "tank_capacity_l": capacity if tank_percent is not None else tank_capacity_l,
        "free_capacity_l": (
            round(max(0.0, capacity * (1.0 - tank_percent / 100.0)), 3)
            if tank_percent is not None
            else None
        ),
        "range_km": round(range_km, 1),
        "reserve_range_km": round(reserve_km, 1),
        "state": state,
        "blocks_wait": state == "empty",
        "message": message,
    }


def _detour_km(
    chosen: dict[str, Any],
    cand: dict[str, Any],
    mode: str = "onroute",
    home: tuple[float, float] | None = None,
) -> tuple[float, str]:
    """Umweg-Streckenlänge je Fahrtmodus (km, **einseitig**).

    - ``onroute`` (Default): an estimated station-to-station detour from
      aerial distance × 1.3; anchor-distance differences stay named estimates.
    - ``dedicated``: the road distance from the configured anchor is accepted
      only when metadata says ``dist_mode=road``. Coordinates and aerial
      anchor distances are estimates, never labelled road.

    Rückgabe: ``(km, quelle)`` with ``road``, ``estimated_*`` or
    ``unavailable``. The caller must show this provenance (O14).
    """
    if mode == "dedicated":
        home_coords = home
        cand_coords = _coords(cand)
        if home_coords and cand_coords:
            km = haversine_km(
                home_coords[0], home_coords[1], cand_coords[0], cand_coords[1]
            )
            return round(km * CIRCUITY, 2), "estimated_air_circuity"
        dist = cand.get("dist_km")
        if type(dist) in (int, float) and math.isfinite(dist) and dist >= 0:
            if cand.get("dist_mode") == "road":
                return round(float(dist), 2), "road"
            return round(float(dist) * CIRCUITY, 2), "estimated_anchor_air_circuity"
        return 0.0, "unavailable"

    from_coords, to_coords = _coords(chosen), _coords(cand)
    if from_coords and to_coords:
        km = haversine_km(from_coords[0], from_coords[1], to_coords[0], to_coords[1])
        return round(km * CIRCUITY, 2), "estimated_air_circuity"
    dist_cand = cand.get("dist_km")
    dist_self = chosen.get("dist_km")
    if isinstance(dist_cand, (int, float)) and isinstance(dist_self, (int, float)):
        # Befund A6 (23.09.2026): Gleichlauf mit app/route.py — der Mehrweg
        # gegenüber der Referenz ist einseitig: Liegt die Alternative näher
        # am Anker, beträgt er 0, nicht die Betragsdifferenz. Die abs()-
        # Fassung berechnete „Nähersein" als Umweg und minderte net_eur
        # um Fahrkosten, die physisch nie anfallen.
        return round(max(0.0, dist_cand - dist_self), 2), "estimated_anchor_difference"
    return 0.0, "unavailable"


def _closes_at(cand: dict[str, Any]) -> dt.datetime | None:
    """Schließzeit einer Station, falls die Quelle eine liefert (ISO, mit Zone)."""
    raw = cand.get("closes_at")
    if isinstance(raw, dt.datetime):
        return raw
    if isinstance(raw, str):
        try:
            return dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _alternatives(
    station_list: list[dict[str, Any]],
    chosen_station: dict[str, Any],
    anchor: float,
    liters: float,
    consumption: float,
    speed: float,
    z_used: float,
    th: dict[str, float],
    mode: str = "onroute",
    home: tuple[float, float] | None = None,
    nowcasts: dict[str, list[float]] | None = None,
    fresh_threshold_minutes: float = FRESH_PRICE_FALLBACK_MINUTES,
    now: dt.datetime | None = None,
    khpv_cap_floor: float | None = None,
    khpv_suppress_draws: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """F2-Liste: Netto-€ je Alternative (Konzept §4.2, Umweg-Ökonomie §10).

    ``mode``: ``onroute`` zählt nur den Mehrweg gegenüber der
    Vergleichsstation, ``dedicated`` den vollen Hin+Rückweg ab Zuhause
    (Konzept §10 „Betriebsmodi“).

    Mit ``nowcasts`` (Station → Nowcast-Draws) wird je Zeile zusätzlich
    ``p_lohnt = P(netto > 0)`` aus den Draws ausgewiesen (§4.2 — die
    „kritische Zusatzinformation“). Ohne Draws bleibt ``p_lohnt`` None.
    Frische (< threshold) → Konstante, stale → Draws (M5, beidseitig).
    Befund A2 (23.09.2026): Die Frische-Regel gilt nur für ``p_lohnt``;
    ``net_eur``/``verdict``/``worth_it`` rechnen deterministisch — ggf. auf
    einem abgelaufenen Preis. Darum bindet die F2-Freigabe in
    ``_decide_table_action`` zusätzlich ``price_fresh`` der Alternative;
    die Zeilen hier bleiben sichtbar, entscheiden aber nicht mehr allein.
    """

    alternatives = []
    best = None
    ref_nowcast = nowcasts.get(chosen_station["station_id"]) if nowcasts else None

    def _clip_nowcast(draws: list[float] | None) -> list[float] | None:
        if draws is None:
            return None
        if khpv_suppress_draws:
            return None
        if khpv_cap_floor is None:
            return draws
        cap = float(khpv_cap_floor)
        out: list[float] = []
        for v in draws:
            if v is None:
                out.append(v)  # type: ignore[arg-type]
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                out.append(v)  # type: ignore[arg-type]
                continue
            out.append(min(fv, cap) if math.isfinite(fv) else fv)
        return out

    ref_nowcast = _clip_nowcast(ref_nowcast)
    # P3: Schließzeit-Puffer und Stabilitäts-Abschlag. Ohne Schließzeit je
    # Station bleibt „unknown“ und nichts wird herabgestuft.
    clock = now or dt.datetime.now(dt.timezone.utc)

    # M5 beidseitig: frische Live-Preise als Konstante, nur stale Seite trägt Draws.
    is_ref_fresh = _is_price_fresh(chosen_station, fresh_threshold_minutes)
    ref_price_cond = anchor if is_ref_fresh else None

    for cand in station_list:
        if cand["station_id"] == chosen_station["station_id"]:
            continue
        cand_price = (
            cand.get("price")
            if cand.get("price") is not None
            else cand.get("last_price")
        )
        if cand_price is None:
            continue
        detour_km, detour_source = _detour_km(chosen_station, cand, mode, home)
        # onroute: der Mehrweg fällt einmal an. dedicated: Hin + Rück.
        total_km = detour_km * (2.0 if mode == "dedicated" else 1.0)
        economics = net_economics(
            anchor, cand_price, liters, total_km, consumption, speed, z_used
        )
        fuel_eur = economics["fuel_eur"]
        time_eur = economics["time_eur"]
        detour_cost = economics["detour_cost_eur"]
        gross_eur = economics["gross_eur"]
        net_eur = economics["net_eur"]
        alt_nowcast = _clip_nowcast(
            nowcasts.get(cand["station_id"]) if nowcasts else None
        )
        # P3: Anfahrtszeit aus dem Umweg (Reisegeschwindigkeit des Modells).
        travel_min = (total_km / max(1.0, speed)) * 60.0
        closing = closing_buffer_status(_closes_at(cand), clock, travel_min)
        closing_soon = closing["status"] == "closing_soon"
        # P3: ``stability`` wird im Live-Pfad derzeit von niemandem befüllt
        # (Legacy-Audit 0.82.0: die Kennzahl-Berechnung war nie verdrahtet) —
        # der Abschlag bleibt damit 0, die Felder stehen weiter im Vertrag.
        discount = stability_discount_eur(cand.get("stability"))
        effective_net = round(net_eur - discount, 2)

        is_alt_fresh = _is_price_fresh(cand, fresh_threshold_minutes)
        alt_price_cond = cand_price if is_alt_fresh else None

        # H1/B6: Verdict aus denselben Schwellen wie route.py — server ist einzige Quelle.
        worth_th = th.get("elsewhere_net_eur", 1.5)
        borderline_th = th.get("elsewhere_borderline_eur", 0.5)
        if net_eur >= worth_th:
            verdict = "worth"
        elif net_eur >= borderline_th:
            verdict = "borderline"
        else:
            verdict = "not_worth"

        # p_lohnt beidseitig konditioniert: frisch→Konstante, stale→Draws,
        # beide frisch→deterministisch.
        p_lohnt_val = None
        if (ref_nowcast is not None or ref_price_cond is not None) and (
            alt_nowcast is not None or alt_price_cond is not None
        ):
            p_lohnt_val = p_lohnt(
                ref_nowcast,
                alt_nowcast,
                liters,
                total_km,
                consumption,
                speed,
                z_used,
                ref_price=ref_price_cond,
                alt_price=alt_price_cond,
            )
        elif ref_price_cond is not None and alt_price_cond is not None:
            p_lohnt_val = p_lohnt(
                ref_nowcast,
                alt_nowcast,
                liters,
                total_km,
                consumption,
                speed,
                z_used,
                ref_price=ref_price_cond,
                alt_price=alt_price_cond,
            )

        entry = {
            "station_id": cand["station_id"],
            "name": cand.get("name") or cand["station_id"],
            "brand": cand.get("brand") or "",
            "price": round(cand_price, 3),
            "delta_ct": round((anchor - cand_price) * 100.0, 2),
            "detour_km": round(total_km, 2),
            "detour_km_est": round(total_km, 2),
            "detour_km_source": detour_source,
            "detour_mode": mode,
            "dist_mode": cand.get("dist_mode"),
            "trip_mode": mode,
            "fuel_cost_eur": round(fuel_eur, 2),
            "time_cost_eur": round(time_eur, 2),
            "detour_cost_eur": round(detour_cost, 2),
            "gross_eur": round(gross_eur, 2),
            "net_eur": round(net_eur, 2),
            "critical_delta_ct": round(economics["critical_delta_ct"], 2),
            "economics": {
                "reference_price": round(anchor, 4),
                "liters_assumed": liters,
                "detour_km_total_est": total_km,
                "consumption_l_100km": consumption,
                "speed_kmh": speed,
                "time_value_eur_h": z_used,
            },
            "worth_it": net_eur >= worth_th and not closing_soon,
            "verdict": verdict,
            "p_lohnt": p_lohnt_val,
            # P3: Schließzeit-Puffer (herabgestuft, nie beste Alternative)
            # und dezenter Stabilitätsabschlag im Vergleich.
            "closing": closing,
            "closing_soon": closing_soon,
            "risk_discount_eur": discount,
            "effective_net_eur": effective_net,
            "stability": cand.get("stability"),
            "maps_url": cand.get("maps_url"),
            "price_fresh": is_alt_fresh,
            "ref_price_fresh": is_ref_fresh,
        }
        alternatives.append(entry)
        if not closing_soon and (
            best is None or effective_net > best["effective_net_eur"]
        ):
            best = entry
    # Herabgestuft statt gelöscht: „Schließt bald“ bleibt sichtbar, steht aber
    # hinter allen offenen Stationen.
    alternatives.sort(key=lambda a: (a["closing_soon"], -a["effective_net_eur"]))
    # `primary.station.id` is the shared reference contract: these are the
    # five best alternatives *in addition to* that station. Keep the existing
    # candidate eligibility (fresh `price` or a flagged `last_price` fallback)
    # so stale observations remain inspectable without gaining freshness.
    return alternatives[:5], best


# §0.4 verbietet vor der Kalibrierung nicht nur die Empfehlung, sondern auch
# jeden Prozentwert. Die Grauzone nennt ihre Zahl deshalb erst nach der
# Freigabe — der Befund bleibt („unentschieden“), die Zahl kommt später.
GRAY_ZONE_REASON_GATE_SAFE = (
    "Preislage unentschieden — weder Warten noch Sofort-Tanken hat einen "
    "Vorsprung. Die App rät nicht."
)


def _eur(value: float) -> str:
    """Betrag in de-DE (MICROCOPY §3) — 2,09 € statt 2.09 €."""
    return f"{value:.2f}".replace(".", ",")


def _wait_saving_clause(saving_eur: float, saving_median_eur: float | None) -> str:
    """€-Teil des Warten-Grunds — mit benannter Basis (O45).

    Zwei verschiedene Größen tragen denselben Namen „Ersparnis“:
    ``saving_eur`` rechnet gegen den Median der **Fensterminima**
    (``app.pside.expected_saving`` — dieselbe Größe, gegen die das
    Settlement den beobachteten Mindestpreis im Fenster abrechnet),
    ``saving_median_eur`` gegen den Median des Fensterpreises
    (``expected_price``, die Zahl, die die Karte als „erwartet“ zeigt).

    Ohne die Basis im Satz standen beide nebeneinander: „erwartet ~2,221 €/L“
    neben „2,09 € Ersparnis für 55 L“ — die 2,09 € gehören aber zu 2,191 €/L,
    der Medianpreis trägt nur 0,44 €. Der Satz benennt deshalb beide, sobald
    sie auseinanderfallen (ohne Draws sind sie identisch, dann bleibt die
    kurze Fassung).
    """
    if saving_median_eur is None or abs(saving_median_eur - saving_eur) < 0.005:
        return f"bis zu {_eur(saving_eur)} €"
    if saving_median_eur <= 0.0:
        return (
            f"im günstigsten Moment bis zu {_eur(saving_eur)} €, "
            "im Mittel kein Vorsprung gegenüber jetzt"
        )
    return (
        f"im günstigsten Moment bis zu {_eur(saving_eur)} €, "
        f"im Mittel {_eur(saving_median_eur)} €"
    )


def _gate_safe_reason(reason_code: str | None, reason: str) -> str:
    """Der Tabellengrund, wie er **vor** der M7-Freigabe gezeigt werden darf.

    Nur der Grauzonen-Text trägt eine Zahl (``P ≈ 52 %``) und wird ersetzt;
    alle anderen Ablehnungsgründe der Tabelle sind bereits ohne Zahl
    formuliert und werden unverändert durchgereicht.
    """
    if reason_code == "gray_zone":
        return GRAY_ZONE_REASON_GATE_SAFE
    return reason


def _table_action(
    anchor: float | None,
    expected_price_later: float | None,
    expected_saving_eur: float,
    best_alt: dict[str, Any] | None,
    p_besser: float | None = None,
    th: dict[str, float] | None = None,
    no_window_reason: str | None = None,
    quality_gate: str | None = None,
    *,
    saving_median_eur: float | None = None,
) -> tuple[str, str, str, str | None]:
    """€/P-Entscheidungstabelle (Konzept §4.1, §4.2, §4.4, Auswertung §4.5).

    Gibt (action, confidence_badge, reason_short, reason_code) zurück. Die
    Aktion wird immer in den Advice-Ledger geschrieben (Shadow-Betrieb ab
    Tag 1); angezeigt wird sie erst nach dem M7-Gate. Der ``reason_code``
    benennt die **Ablehnung** maschinenlesbar (``quality_gate``,
    ``no_anchor``, ``no_forecast``, ``no_window``, ``gray_zone``) — die GUI
    braucht ihn, um den Grund einer „keine Empfehlung“ auch nach dem
    Grau-Zustand noch benennen zu können (Tagebuch); für Handlungs-
    empfehlungen ist er ``None``.

    Auswertungsreihenfolge (§4.5): Schritt 1 ist das **Güte-Gate** —
    ``quality_gate`` ist gesetzt, wenn der Rolling-PICP der Station rot ist
    (Konzept §3.3.3/§4.4: „Keine klare Empfehlung — tank nach Bedarf“).
    Dann läuft keine F1/F2-Empfehlung, egal wie gut die €-Seite aussieht:
    eine unzuverlässige Intervallqualität rechtfertigt keine Präzision.

    Die Prozent-Gates rechnen mit der **Prognoseverteilung**, nicht mit einer
    Ledger-Trefferquote: ``p_besser`` (§4.1) und, am F2-Zweig,
    ``best_alt[\"p_lohnt\"]`` (§4.2). Ist die Verteilung nicht verfügbar
    (``None``), entfallen die Prozent-Gates — dann entscheidet allein die
    €-Seite, ehrlich statt einer geratenen Zahl.

    Alle Schwellen kommen aus ``th`` (Konzept §4.5: „Alle Schwellen liegen in
    einer Config“; M7 zieht sie an gemessene Trefferquoten nach, §13).

    ``saving_median_eur`` ist die Medianpreis-Ersparnis zum selben Fenster
    (O45): Die €-Gates rechnen mit ``expected_saving_eur`` (Fensterminima,
    passend zu ``p_besser`` und zum Settlement), der Satz nennt aber beide
    Basen, sobald sie auseinanderfallen — sonst liest sich die Empfehlung
    neben dem angezeigten Medianpreis wie ein Widerspruch.
    """
    th = th or DEFAULT_THRESHOLDS
    # Güte-Gate (§4.5 Schritt 1, §4.4): Rot im Rolling-PICP → keine Ampel,
    # kein Prozentwert, keine €-Rechnung als Empfehlung.
    if quality_gate is not None:
        return (
            "no_advice",
            "low",
            "Keine klare Empfehlung — Prognose derzeit unsicher "
            "(7-Tage-Intervallquote außerhalb Toleranz). Tank nach Bedarf.",
            "quality_gate",
        )
    if anchor is None:
        return (
            "no_advice",
            "low",
            "Kein aktueller Preis für diese Station — ohne Anker keine Empfehlung.",
            "no_anchor",
        )
    if expected_price_later is None:
        return (
            "no_advice",
            "low",
            no_window_reason
            or "Keine Prognose verfügbar — Empfehlung erst mit Modelldaten.",
            "no_window" if no_window_reason else "no_forecast",
        )
    # F2 zuerst (§4.5 Schritt 2): Alternative bei netto ≥ Schwelle und
    # P_lohnt ≥ Schwelle (ohne Draws entfällt nur das Prozent-Gate).
    # Befund A2 (23.09.2026): die Freigabe braucht zusätzlich einen FRISCHEN
    # Alternativpreis — net_eur/verdict rechnen deterministisch, und ein
    # abgelaufener Preis (last_price) darf keine Fahrt auslösen (gleiche
    # Logik wie _action_blocking_reasons für die gewählte Station).
    alt_p = best_alt.get("p_lohnt") if best_alt is not None else None
    if (
        best_alt is not None
        and best_alt.get("price_fresh", False)
        and best_alt["net_eur"] >= th["elsewhere_net_eur"]
        and (alt_p is None or alt_p >= th["elsewhere_p"])
    ):
        badge = "high" if alt_p is not None and alt_p >= 0.7 else "medium"
        return (
            "refuel_elsewhere",
            badge,
            f"Fahre zu {best_alt['name']}: spart netto +{best_alt['net_eur']:.2f} € trotz Umweg.",
            None,
        )
    # Grauzone (§4.4): P_besser in [40, 60] % → kein Advice. Kein Kaltstart-
    # Schutz nötig: die Verteilung liefert P_besser direkt, ohne Stichprobe.
    if (
        p_besser is not None
        and 0.40 <= p_besser <= 0.60
        and expected_saving_eur >= th["now_eur"]
    ):
        return (
            "no_advice",
            "low",
            f"Warte-Signal zu unsicher (P ≈ {p_besser * 100:.0f} %) — kein Advice, Preise bleiben unverfälscht.",
            "gray_zone",
        )
    # F1 (§4.1). Ohne Verteilungs-P kann die grüne Ampel („≥ 70 %“) nicht
    # belegt werden → dann höchstens „gelb“ (ehrlich statt geraten).
    saving_clause = _wait_saving_clause(expected_saving_eur, saving_median_eur)
    if expected_saving_eur >= th["wait_eur_high"] and (
        p_besser is None or p_besser >= th["wait_p_high"]
    ):
        badge = "high" if p_besser is not None else "medium"
        return (
            "wait",
            badge,
            f"Preis fällt im Fenster voraussichtlich — Warten spart {saving_clause}.",
            None,
        )
    if expected_saving_eur >= th["wait_eur_mid"] and (
        p_besser is None or p_besser >= th["wait_p_mid"]
    ):
        return (
            "wait",
            "medium",
            f"Eher warten: Fenster spart voraussichtlich {saving_clause}.",
            None,
        )
    # Reihenfolge (0.96.0): Zuerst die **rechnerische** Aussage, dann die
    # Unsicherheit. Bringt Warten ohnehin weniger als ``now_eur`` (z. B. 0,10 €),
    # ist die Handlung klar — „jetzt tanken“ (medium). Vorher führte das
    # P-Gate zu „Warte-Empfehlung zu unsicher“ (low) und damit zu einem
    # Urteil über die Prognose, wo die Zahl selbst schon entschieden hatte.
    if expected_saving_eur < th["now_eur"]:
        return (
            "refuel_now",
            "medium",
            f"Warten brächte < {_eur(th['now_eur'])} € Ersparnis — jetzt tanken.",
            None,
        )
    if p_besser is not None and p_besser < th["now_p"]:
        # Befund B2 (23.09.2026): die genannte Schwelle muss die aktive sein
        # (M7-Regulatur kann sie vom Startwert 0,50 abrücken) — sonst
        # behauptet der Grundsatz einen Schwellwert, der nicht gilt.
        now_p_pct = int(round(th["now_p"] * 100))
        return (
            "refuel_now",
            "low",
            f"Warte-Empfehlung zu unsicher (P < {now_p_pct} %) — jetzt tanken.",
            None,
        )
    # Fallback (€-Gates ohne belastbares P): Ersparnis ≥ Schwelle → warten.
    return (
        "wait",
        "medium",
        f"Eher warten: Fenster spart voraussichtlich {saving_clause}.",
        None,
    )


def _forecast_calibration_state(forecast: dict[str, Any]) -> str:
    """B2: Nur eine valide aktive Hülle darf den Ledger als PIT-Lauf markieren.

    A21-B5.1: dieselbe Quelle wie der Kalibrierungsmodus des
    Vertragskontexts (``app/gate_context.py``) — eine Wahrheit.
    """
    return forecast_calibration_mode(forecast)


def _saving_ct_for_calibration(
    minima: list[list[Any]] | None, block_idx: int | None, anchor: float | None
) -> float | None:
    """Median-Ersparnis des Empfehlungsfensters in **ct/L** — ohne Kappung.

    Feature der Platt-Kalibrierung: Vorzeichen bleibt erhalten (negativ =
    Fenster median teurer als jetzt). Das Display-Saving wird weiter bei
    null abgeschnitten (``app/pside.expected_saving``); hier zählt die
    ehrliche Zielgröße.
    """
    if not minima or block_idx is None or anchor is None:
        return None
    column = [
        row[block_idx]
        for row in minima
        if isinstance(row, list) and block_idx < len(row)
    ]
    finite = [
        float(value)
        for value in column
        if isinstance(value, (int, float)) and math.isfinite(float(value))
    ]
    if not finite:
        return None
    return round((anchor - statistics.median(finite)) * 100.0, 2)


def _calendar_subdiv(settings, city: str | None) -> str:
    """Bundesland für Feiertagshinweise: Stadt-Konfiguration, sonst Hessen."""
    configured = dict(getattr(settings, "city_subdivs", {}) or {})
    return str(configured.get(city or "", "") or "HE")


def _same_decision_context(
    snapshot: dict[str, Any],
    *,
    station_id: str | None,
    fuel: str | None,
    profile_id: str | None,
) -> bool:
    """Trägt der Snapshot genau den Entscheidungskontext dieser Anfrage?

    Kontext = ``(station_id, fuel, profile_id)``. Station und Sorte müssen
    exakt übereinstimmen (Sorte unabhängig von Groß-/Kleinschreibung).
    Das Profil zählt nur, wenn **beide** Seiten eines nennen — Altzeilen
    ohne Profil und Anfragen ohne Profil bleiben vergleichbar; ein
    benanntes Profil gegen ein anderes benanntes Profil trennt.
    """
    snap_station = snapshot.get("station_id")
    if (
        not station_id
        or not isinstance(snap_station, str)
        or snap_station != station_id
    ):
        return False
    snap_fuel = snapshot.get("fuel")
    if not fuel or not isinstance(snap_fuel, str) or snap_fuel.lower() != fuel.lower():
        return False
    snap_profile = snapshot.get("profile_id")
    if profile_id and snap_profile and str(snap_profile) != str(profile_id):
        return False
    return True


def _previous_recommendation_action(
    settings,
    *,
    station_id: str | None = None,
    fuel: str | None = None,
    profile_id: str | None = None,
) -> str | None:
    """Letzte gespeicherte Empfehlung **desselben Kontexts** für die Hysterese.

    Die Hysterese braucht den Stand des Tagebuchs, nicht den der Anzeige:
    gespeichert wird genau das, was zuletzt angezeigt wurde. Fehlt der Store
    oder ist er defekt, gibt es keine Vorgeschichte — dann greift keine
    Hysterese (ehrlich, statt einen Zustand zu erfinden).

    Phase 0 (Hysterese-Kontextfilter): Die Episode ist global (ein offenes
    Tagebuchkapitel je Gerät), die Vorgeschichte aber nicht. Vorher wurde der
    letzte Snapshot der ersten offenen Episode **ungefiltert** gelesen — ein
    Stations- oder Sortenwechsel erbte damit den Haltebereich einer fremden
    Entscheidung („bleibt bei warten“ für eine Station, die nie bewertet
    wurde). Jetzt zählt nur ein letzter Snapshot, der dieselbe Station,
    dieselbe Sorte und — sofern beide Seiten eines nennen — dasselbe Profil
    trägt (``_same_decision_context``). Gesucht wird vom jüngsten Snapshot
    der offenen Episode rückwärts: Eine zwischenzeitliche Abfrage für eine
    andere Station löscht die eigene Vorgeschichte nicht, erbt sie aber auch
    nicht. Ohne Treffer gibt es keine Vorgeschichte (``None`` →
    ``hysteresis.applied = False``).
    """
    try:
        store = load_store(settings)
    except Exception:
        return None
    for episode in store.get("episodes", []) or []:
        if episode.get("status") not in ("open", "waiting", "due"):
            continue
        snapshots = [
            snap for snap in (episode.get("snapshots") or []) if isinstance(snap, dict)
        ]
        last = episode.get("last_snapshot")
        if isinstance(last, dict) and all(last is not snap for snap in snapshots):
            snapshots.append(last)
        for snap in reversed(snapshots):
            if _same_decision_context(
                snap, station_id=station_id, fuel=fuel, profile_id=profile_id
            ):
                action = snap.get("action")
                return action if isinstance(action, str) else None
        return None
    return None


def evaluate_decide(
    live_data,
    params: dict[str, Any],
    read: ReadBundle | None = None,
    on_snapshot: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    *,
    forecast_publication: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produktiver Entscheidungspfad; experimentelle Policys bleiben gesperrt.

    ``forecast_publication`` ist ausschließlich für den Replay gedacht: Er
    liefert eine bereits aus denselben Modellartefakten abgeleitete, flüchtige
    Prognose. Der produktive Aufruf liest unverändert aus ``publication``.
    """
    return _evaluate_decide(
        live_data,
        params,
        read=read,
        on_snapshot=on_snapshot,
        forecast_publication=forecast_publication,
    )


def _evaluate_decide(
    live_data,
    params: dict[str, Any],
    read: ReadBundle | None = None,
    on_snapshot: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    *,
    research_policy: str | None = None,
    forecast_publication: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Entscheidung rechnen.

    ``read`` ist der gemeinsame Lesezustand dieser Revision (A21-B2.2, #203).
    Ohne ihn wird er hier geladen — dann teilen sich nur die Kennzahlen
    innerhalb dieses Aufrufs einen Stand. ``/overview`` reicht denselben
    Zustand an ``stats_summary`` weiter, damit beide Antwortteile aus einer
    Rechnung stammen.

    ``on_snapshot`` ist der **Messhaken des Replays** (A21-B5.4): Er bekommt
    ``(store, episode)`` genau nach dem Ledger-Schreibvorgang. Der Replay
    braucht den Snapshot *in-memory*, weil die 90-Tage-Retention historische
    Tage beim nächsten Speichern auslagert — auf der Platte wäre der Beweis
    nach dem Lauf weg. Der Haken ändert keine Entscheidung; ein Fehler in
    ihm darf die Antwort nicht kippen (dieselbe Regel wie bei der
    Verfügbarkeitsmetrik).
    """
    # Der private Forschungspfad schreibt grundsätzlich keine Snapshots oder
    # Verfügbarkeitsmetriken. Er ist über die öffentliche API nicht aufrufbar.
    if research_policy not in (None, "minimum", "legacy_risk", "q25", "q50"):
        raise ValueError("invalid_research_policy")
    if research_policy is not None and on_snapshot is not None:
        raise ValueError("research_snapshot_callback_forbidden")
    # Ein Quantil-Experiment darf kein Live-/Replay-Ledger schreiben: Das
    # Settlement bewertet derzeit das Fensterminimum, nicht dieses Quantil.
    requested_quantile = params.get("reachable_quantile")
    if _reachable_quantile_setting(live_data.settings) is not None or (
        requested_quantile is not None
        and str(requested_quantile).strip().lower()
        not in ("", "none", "null", "min", "minimum", "off", "0", "0.0", "1", "1.0")
    ):
        raise ValueError("reachable_quantile_not_released")

    fuel = (params.get("fuel") or "e10").lower()
    if fuel not in FUELS:
        raise ValueError("invalid_fuel")

    liters_raw = params.get("liters")
    liters = (
        40.0
        if liters_raw is None or not str(liters_raw).strip()
        else _parse_float(liters_raw, None)
    )
    if liters is None or not (5.0 <= liters <= 100.0):
        raise ValueError("invalid_liters")

    quantity_mode = str(params.get("quantity_mode") or "physical").lower()
    if quantity_mode not in QUANTITY_MODES:
        raise ValueError("invalid_quantity_mode")

    consumption = _parse_float(params.get("consumption"), 7.0)
    if not (3.0 <= consumption <= 20.0):
        raise ValueError("invalid_consumption")

    speed = _parse_float(params.get("speed_kmh") or params.get("speed"), 45.0)
    if not (10.0 <= speed <= 130.0):
        raise ValueError("invalid_speed")

    when_raw = params.get("when")
    hour = _berlin_hour(when_raw)
    if when_raw is not None and str(when_raw).strip() and hour is None:
        raise ValueError("invalid_when")

    clock_now = live_data.clock()
    if hour is None:
        try:
            berlin_dt = clock_now.astimezone(BERLIN_TZ)
            hour = berlin_dt.hour + berlin_dt.minute / 60.0
        except Exception:
            hour = clock_now.hour + clock_now.minute / 60.0

    # KHPV (Höchstpreis): Konfiguration laden (Mtime-Cache, kein Neustart).
    try:
        from . import khpv as _khpv

        khpv_config = _khpv.load_config(settings=live_data.settings)
    except Exception:
        _khpv = None  # type: ignore[assignment]
        # Fail safe: ein defekter KHPV-Zustand darf keine Empfehlung freigeben.
        khpv_config = {
            "schema": 1,
            "mode": "enforce",
            "legal_status": "announced",
            "valid_from": "2027-01-01T00:00",
            "valid_until": "2099-12-31T23:59",
            "extended_until": None,
            "fuels": ["e5", "e10", "diesel"],
            "max_cap_age_days": 7,
            "cap_source": {"kind": "manual"},
            "caps": [],
        }

    vot_raw = params.get("value_of_time") or params.get("z")
    vot = _parse_float(vot_raw, None)
    z_auto = vot is None or vot == 0
    if z_auto:
        z_used, is_peak = _auto_time_value(hour)
    else:
        if not (0.0 <= vot <= 100.0):
            raise ValueError("invalid_value_of_time")
        z_used = vot
        _, is_peak = _auto_time_value(hour)

    # Konzept §10: Fahrtmodus. onroute = tanken ohnehin unterwegs (nur der
    # Mehrweg zählt, Default), dedicated = Extrafahrt ab Zuhause.
    mode = str(params.get("mode") or params.get("trip_mode") or "onroute").lower()
    if mode not in ("onroute", "dedicated"):
        raise ValueError("invalid_mode")
    home = None
    home_lat = _parse_float(params.get("home_lat"), None)
    home_lon = _parse_float(params.get("home_lon"), None)
    if home_lat is not None or home_lon is not None:
        if (
            home_lat is None
            or home_lon is None
            or not (47.0 <= home_lat <= 56.0 and 5.0 <= home_lon <= 16.0)
        ):
            raise ValueError("invalid_home")
        home = (home_lat, home_lon)

    # Konzept §4.1/§4.3/§11.1: spätestmöglicher Tankzeitpunkt.
    latest_by_raw = params.get("latest_by")
    latest_by = _parse_deadline(latest_by_raw)
    if latest_by is False:
        raise ValueError("invalid_latest_by")
    if latest_by is not None and latest_by.tzinfo is None:
        latest_by = latest_by.replace(tzinfo=BERLIN_TZ)

    # A2: Tankstand für F3 — Füllstand in Prozent (mit Tankgröße) oder
    # Rest-km direkt. Fehlt beides, bleibt tank None (keine Tankstand-Aussage).
    def optional_float(raw: Any) -> float | None:
        if raw is None or not str(raw).strip():
            return None
        value = _parse_float(raw, None)
        if value is None:
            raise ValueError("invalid_tank")
        return value

    tank_percent = optional_float(params.get("tank_percent"))
    if tank_percent is not None and not (
        TANK_PERCENT_MIN <= tank_percent <= TANK_PERCENT_MAX
    ):
        raise ValueError("invalid_tank")
    tank_capacity = optional_float(params.get("tank_capacity_l"))
    if tank_capacity is not None and not (
        TANK_CAPACITY_MIN <= tank_capacity <= TANK_CAPACITY_MAX
    ):
        raise ValueError("invalid_tank")
    range_km_input = optional_float(params.get("range_km"))
    if range_km_input is not None and not (0.0 <= range_km_input <= RANGE_KM_MAX):
        raise ValueError("invalid_tank")
    tank = tank_context(tank_percent, tank_capacity, range_km_input, consumption)
    quantity = resolve_quantity(
        liters,
        tank_percent,
        tank_capacity,
        mode=quantity_mode,
        default_capacity_l=TANK_CAPACITY_DEFAULT_L,
    )
    liters = float(quantity["used_liters"])

    city = params.get("city")
    station_id = params.get("station_id")
    # Phase 0: optionaler Profil-Bezug des Entscheidungskontexts. Die GUI
    # schickt heute die Profilwerte (Liter, Verbrauch, …), keine Kennung —
    # dann bleibt der Kontext ``(station_id, fuel)``. Nennt ein Client ein
    # Profil, trennt es die Hysterese-Vorgeschichte zusätzlich.
    profile_raw = params.get("profile_id")
    if isinstance(profile_raw, (list, tuple)):
        # Mehrfach übergeben (``?profile_id=a&profile_id=b``): der erste Wert
        # zählt — kein zusammengeklebter Listen-String als Kennung.
        profile_raw = profile_raw[0] if profile_raw else None
    profile_id = (
        str(profile_raw).strip()[:64]
        if profile_raw is not None and str(profile_raw).strip()
        else None
    )

    metas, problem = metadata(live_data.settings)
    if problem:
        return {"error_code": problem}

    # Stationen & Preise
    stations_data = live_data.stations(fuel=fuel, city=city)
    station_list = stations_data.get("stations", [])
    if not station_list:
        return {"error_code": "unknown_station" if station_id else "unknown_city"}

    # Zielstation auswählen
    chosen_station = None
    if station_id:
        for s in station_list:
            if s["station_id"] == station_id:
                chosen_station = s
                break
        if not chosen_station:
            raise ValueError("unknown_station")
    else:
        # Günstigste frische Station oder erste
        fresh = [s for s in station_list if s.get("price") is not None]
        if fresh:
            chosen_station = min(fresh, key=lambda s: s["price"])
        else:
            chosen_station = station_list[0]

    station_id = chosen_station["station_id"]
    station_name = chosen_station.get("name") or station_id
    station_city = chosen_station.get("city") or city
    if not station_city:
        # Die Station stammt aus dem Polling-Set (metadata) — city muss also
        # gesetzt sein. Ohne Stadt wäre die spätere Abrechnung gegen eine
        # geratene Stadt gelaufen (vorher still „Frankfurt\", Prüfstand §3.8).
        return {"error_code": "unknown_city"}

    # Ankerpreis: frisch > zuletzt beobachtet > unbekannt (None — nie erfunden).
    anchor = chosen_station.get("price")
    if anchor is None:
        anchor = chosen_station.get("last_price")

    # Prognosen laden — einmal die Veröffentlichung lesen, damit Draws und
    # Nowcasts aller Stationen für P_besser/P_lohnt/F3-P da sind, ohne je
    # Alternative erneut die Datei zu parsen.
    bundle = (
        publication(live_data.settings)
        if forecast_publication is None
        else forecast_publication
    )
    forecasts = [
        row
        for row in bundle.get("forecasts", [])
        if row.get("fuel", "").lower() == fuel
    ]
    by_station = {row.get("station_id"): row for row in forecasts}
    forecast_data = by_station.get(station_id) or {}
    points = forecast_data.get("points") or []
    points_7d = forecast_data.get("points_7d") or []
    draws_24h = forecast_data.get("draws_24h") or {}
    draws_7d = forecast_data.get("draws_7d") or {}
    # 0.95.0 Entkopplung: separates Entscheidungspfad-Artefakt der
    # Veröffentlichung (Punktpfad + Drift, ohne ``level_offsets``/
    # ``block_residuals``). Altbestände ohne dieses Feld haben **keine**
    # entkoppelte P — sie laufen weiter vollständig als ``raw``.
    decision_draws_24h = forecast_data.get("decision_draws_24h") or {}
    nowcasts: dict[str, list[float]] = {
        row.get("station_id"): (row.get("draws_24h") or {}).get("nowcast")
        for row in forecasts
        if (row.get("draws_24h") or {}).get("nowcast")
    }

    # A21-B2.2: Advice-Statistik kommt aus dem gemeinsamen Lesezustand.
    bundle = read or load_bundle(live_data.settings, clock_now)
    store = bundle.hot_store
    # Receipt-based ranking personalization is intentionally no longer part
    # of the product decision path. Selection falls back to its neutral,
    # normalized weekday/hour prior; forecast distributions are unchanged.
    wh_profile = None

    # Nur der private, nicht schreibende Forschungspfad variiert die Policy.
    reachable_quantile = {"q25": 0.25, "q50": 0.50}.get(research_policy)
    sliding_24h = _sliding_draws_for_quantile(draws_24h, reachable_quantile)
    if sliding_24h is None and "sliding" in draws_24h:
        sliding_24h = _sliding_draws(draws_24h)
    sliding_7d = _sliding_draws_for_quantile(draws_7d, reachable_quantile)
    if sliding_7d is None and "sliding" in draws_7d:
        sliding_7d = _sliding_draws(draws_7d)

    # Beste Fenster heute und über die Woche (echte 2-h-Blöcke).
    # latest_by schneidet den Horizont ab (Konzept §4.3: Fenster ⊆ [jetzt, T_max]).
    windows_today = (
        _overlapping_windows(
            points,
            clock_now,
            latest_by,
            sliding_24h,
            today_only=True,
            wh_hours=wh_profile,
            anchor=anchor,
        )
        if sliding_24h is not None
        else []
        if "sliding" in draws_24h
        else _today_windows(
            points, clock_now, latest_by, wh_hours=wh_profile, anchor=anchor
        )
    )
    windows_week = (
        _overlapping_windows(
            points_7d,
            clock_now,
            latest_by,
            sliding_7d,
            today_only=False,
            wh_hours=wh_profile,
            anchor=anchor,
        )
        if sliding_7d is not None
        else []
        if "sliding" in draws_7d
        else _week_windows(
            points_7d, clock_now, latest_by, wh_hours=wh_profile, anchor=anchor
        )
    )
    # „Es gäbe Prognosen, aber keins mehr vor deinem spätesten Zeitpunkt“ —
    # das ist eine andere Aussage als „keine Prognose vorhanden“.
    horizon_cut = bool(latest_by is not None and not windows_today and bool(points))

    khpv_window_blockers: list[str] = []
    if windows_today:
        rec_window = windows_today[0]
        rec_start = rec_window["start"]
        expected_price_later = rec_window["expected_price"]
        start_hour_later = rec_window["start_hour"]
        end_hour_later = rec_window["end_hour"]
        # KHPV: Cap-Floor für das Empfehlungsfenster bestimmen.
        _khpv_wargs = _khpv_window_args(khpv_config, fuel, rec_window, clock_now)
        _khpv_cap_floor = _khpv_wargs.get("khpv_cap_floor")
        _khpv_suppress = bool(_khpv_wargs.get("khpv_suppress_draws"))
        if (
            _khpv_cap_floor is not None
            and not _khpv_suppress
            and expected_price_later is not None
        ):
            try:
                if float(expected_price_later) > float(_khpv_cap_floor):
                    expected_price_later = round(float(_khpv_cap_floor), 3)
            except (TypeError, ValueError):
                pass
        if (
            _khpv_suppress
            and str((khpv_config or {}).get("mode") or "off").lower() == "enforce"
        ):
            # enforce + Cap im Fenster nicht durchgehend bekannt.
            try:
                from . import khpv as _khpv_mod

                _st = _khpv_mod.window_cap_status(
                    khpv_config,
                    fuel,
                    rec_window.get("start"),
                    rec_window.get("end"),
                    clock_now,
                )
                _reason = _st.get("unknown_reason") or "price_cap_unknown"
            except Exception:
                _reason = "price_cap_unknown"
            khpv_window_blockers.append(_reason)
        scoped_draws, rec_block_idx, rec_draw_scope = _draws_for_window(
            rec_window, draws_24h, latest_by, quantile=reachable_quantile
        )
        min_draws, min_draw_idx = _scoped_minima(
            rec_window, scoped_draws, rec_block_idx, rec_draw_scope
        )
        if _khpv_suppress:
            min_draws, min_draw_idx = None, None
        elif _khpv_cap_floor is not None:
            try:
                from .khpv import clip_minima as _khpv_clip_minima

                min_draws = _khpv_clip_minima(min_draws, _khpv_cap_floor)
            except Exception:
                logger.warning(
                    "KHPV-Clipping der Empfehlungs-Minima fehlgeschlagen — "
                    "Ersparnis läuft ungeclippt weiter.",
                    exc_info=True,
                )
        expected_min_price_later = expected_window_min_price(min_draws, min_draw_idx)
        saving_from_draws = (
            expected_saving(min_draws, min_draw_idx, anchor, liters)
            if min_draws and rec_block_idx is not None and anchor is not None
            else None
        )
        net_from_draws = (
            expected_net_saving(min_draws, min_draw_idx, anchor, liters)
            if min_draws and rec_block_idx is not None and anchor is not None
            else None
        )
        recommended_window = {
            "start": rec_start,
            "end": rec_window["end"],
            "expected_price": expected_price_later,
            "expected_min_price": expected_min_price_later,
        }
        if _khpv_cap_floor is not None and not _khpv_suppress:
            try:
                _orig = rec_window.get("expected_price")
                if _orig is not None and float(_orig) > float(_khpv_cap_floor):
                    recommended_window["capped_by_price_cap"] = True
                    recommended_window["price_cap_eur_l"] = float(_khpv_cap_floor)
            except (TypeError, ValueError):
                pass
    else:
        # Kein erfundenes Fenster: ohne Prognose keine Empfehlung.
        recommended_window = None
        expected_price_later = None
        expected_min_price_later = None
        start_hour_later = None
        end_hour_later = None
        saving_from_draws = None
        net_from_draws = None
        khpv_window_blockers = []

    if anchor is not None and expected_price_later is not None:
        expected_saving_median_eur = round(
            max(0.0, (anchor - expected_price_later) * liters), 2
        )
    else:
        expected_saving_median_eur = 0.0

    if saving_from_draws is not None:
        expected_saving_eur = saving_from_draws
    else:
        expected_saving_eur = expected_saving_median_eur
    expected_net_saving_eur = net_from_draws

    # M7-Schwellen (§13): Startwerte, optional an gemessene Trefferquoten
    # nachgezogen (nur wenn der Betreiber auto-apply gesetzt hat).
    auto_apply = bool(getattr(live_data.settings, "m7_auto_apply", False))

    # Ledger lesen: Tabellen-Qualität + interne P-Schätzung je Aktion
    # (Statistik und Schwellen stehen im Lesezustand, A9/A21-B2.2).
    advice_stats = bundle.advice
    # A21-B5.1 (#211): Die M7-Freigabe gilt nur im **Gültigkeitsbereich**
    # dieser Entscheidung — Kraftstoff, Modellvertrag, Kalibrierungsmodus,
    # Entscheidungsvertrag und Regime-Bezug. Fremde oder unvollständig
    # belegte Kohorten öffnen die Freigabe nicht; die historische Güte
    # bleibt in ``gate_cohorts`` sichtbar.
    from .config import effective_regimes as _effective_regimes

    gate_context = statistical_gate_context(
        forecast_data or None,
        fuel,
        clock_now,
        _effective_regimes(live_data.settings),
    )
    gate_entry = select_gate_cohort(advice_stats, gate_context)
    is_calibrated = bool(gate_entry.get("calibrated", False))
    # A21-B5.4: Die vorläufige Stufe (30 ≤ n < 100) trägt ebenfalls eine
    # Handlung — aber ausdrücklich als „vorläufig kalibriert“ gekennzeichnet
    # und nur solange der Vertragskontext vollständig ist. Sie ersetzt die
    # volle Stufe nicht: ``calibrated`` bleibt das starke Urteil.
    is_calibrated_early = bool(gate_entry.get("calibrated_early", False))
    release_ready = bool(is_calibrated or is_calibrated_early)

    thresholds, tuning = bundle.thresholds, bundle.tuning

    # Alternativen (F2 Umweg-Ökonomie) — nur mit Ankerpreis rechenbar.
    fresh_threshold = _fresh_threshold_minutes(live_data.settings)
    _khpv_alt_floor: float | None = None
    _khpv_alt_suppress = False
    if (
        khpv_config
        and str((khpv_config or {}).get("mode") or "off").lower() == "enforce"
    ):
        try:
            from . import khpv as _khpv_mod

            if _khpv_mod.is_active(khpv_config, clock_now):
                _cap_now = _khpv_mod.cap_enforcement_for(khpv_config, fuel, clock_now)
                if _cap_now is not None:
                    _khpv_alt_floor = float(_cap_now["value_eur_l"])
                else:
                    _khpv_alt_suppress = True
        except Exception:
            if str((khpv_config or {}).get("mode") or "off").lower() == "enforce":
                _khpv_alt_suppress = True
    if anchor is not None and liters > 0:
        alternatives_nearby, best_alt = _alternatives(
            station_list,
            chosen_station,
            anchor,
            liters,
            consumption,
            speed,
            z_used,
            thresholds,
            mode,
            home,
            nowcasts,
            fresh_threshold_minutes=fresh_threshold,
            now=clock_now,
            khpv_cap_floor=_khpv_alt_floor,
            khpv_suppress_draws=_khpv_alt_suppress,
        )
    else:
        alternatives_nearby, best_alt = [], None

    # P-Seite aus der Prognoseverteilung (Konzept §4.1–4.3), nicht aus der
    # Ledger-Grundrate. p_besser = P(min über Fenster ≤ p_jetzt − θ), θ = 1 ct.
    # Ohne Draws bleibt p None — dann entscheidet die €-Seite ohne Prozent-Gate.
    rec_start = recommended_window["start"] if recommended_window else None
    rec_draws, _rec_draw_idx, _rec_draw_scope = (
        _draws_for_window(
            windows_today[0], draws_24h, latest_by, quantile=reachable_quantile
        )
        if windows_today
        else (None, None, "unavailable")
    )
    rec_minima, _rec_min_idx = (
        _scoped_minima(windows_today[0], rec_draws, _rec_draw_idx, _rec_draw_scope)
        if windows_today
        else (None, None)
    )
    # KHPV: dieselbe Cap-Logik wie für das Empfehlungsfenster (Savings oben) —
    # p_besser/p_lohnt dürfen nicht aus ungeclippten Minima stammen.
    if windows_today and rec_minima is not None:
        try:
            _khpv_rw = _khpv_window_args(khpv_config, fuel, windows_today[0], clock_now)
            if _khpv_rw.get("khpv_suppress_draws"):
                rec_minima = None
            elif _khpv_rw.get("khpv_cap_floor") is not None:
                from .khpv import clip_minima as _khpv_clip_minima

                rec_minima = _khpv_clip_minima(rec_minima, _khpv_rw["khpv_cap_floor"])
        except Exception:
            # Vollpfad-Cap: Verhalten bleibt (Preisbänder/Savings unverändert),
            # aber nicht mehr still — ein ausgefallenes Clipping gehört ins Log.
            logger.warning(
                "KHPV-Clipping der Vollpfad-Minima fehlgeschlagen — "
                "Ersparnis/Bänder laufen ungeclippt weiter.",
                exc_info=True,
            )
    rec_draw_view = (
        {**rec_draws, "minima": rec_minima}
        if rec_draws and rec_minima is not None
        else None
    )
    rec_block_key = (
        windows_today[0].get("_block_start")
        if windows_today and windows_today[0].get("_sliding")
        else rec_start
    )
    # 0.95.0: dieselbe Fenster-Logik auf dem Entscheidungspfad — nur für die
    # Event-P (``p_besser``/``p_correct``). KHPV-Regeln greifen identisch,
    # damit auch die entkoppelte P nie aus ungeclippten Minima stammt.
    rec_decision_draws, _rec_decision_idx, _rec_decision_scope = (
        _draws_for_window(
            windows_today[0],
            decision_draws_24h,
            latest_by,
            quantile=reachable_quantile,
        )
        if windows_today and decision_draws_24h
        else (None, None, "unavailable")
    )
    rec_decision_minima, _rec_decision_min_idx = (
        _scoped_minima(
            windows_today[0],
            rec_decision_draws,
            _rec_decision_idx,
            _rec_decision_scope,
        )
        if windows_today and rec_decision_draws is not None
        else (None, None)
    )
    if windows_today and rec_decision_minima is not None:
        # Fail-closed (0.96.0): Scheitert die Cap-Anwendung auf dem
        # Entscheidungspfad, gibt es **keine** Entscheidungspfad-Minima —
        # statt ungeclippte Pfade als cap-konform weiterzureichen (die P wäre
        # dann über dem amtlichen Höchstpreis gerechnet, ohne dass es jemand
        # sieht). Der Rückfall ist der dokumentierte Weg: Ohne entkoppelte P
        # publiziert und zählt der Vollpfad (``decoupled_unavailable``).
        try:
            _khpv_dp = _khpv_window_args(khpv_config, fuel, windows_today[0], clock_now)
            if _khpv_dp.get("khpv_suppress_draws"):
                rec_decision_minima = None
            elif _khpv_dp.get("khpv_cap_floor") is not None:
                from .khpv import clip_minima as _khpv_clip_decision_minima

                rec_decision_minima = _khpv_clip_decision_minima(
                    rec_decision_minima, _khpv_dp["khpv_cap_floor"]
                )
        except Exception:
            logger.warning(
                "KHPV-Clipping des Entscheidungspfads fehlgeschlagen — "
                "keine entkoppelten Minima (fail-closed, Rückfall auf den "
                "Vollpfad).",
                exc_info=True,
            )
            rec_decision_minima = None
    rec_decision_view = (
        {**rec_decision_draws, "minima": rec_decision_minima}
        if rec_decision_draws and rec_decision_minima is not None
        else None
    )
    # 0.95.0 — Entkoppelte Entscheidungswahrscheinlichkeit (Jensen-Befund):
    # Die Event-P kommt aus dem Entscheidungspfad (Punktpfad + Drift, ohne
    # ``level_offsets``/``block_residuals``), nicht aus den Vollpfad-Minima.
    # Die Preisbänder und das Fenster-Saving bleiben **unverändert** aus dem
    # Vollpfad (reale Preisunsicherheit, PICP-Verträge, Saving-Vertrag).
    # Historische Snapshots (``raw``) bleiben unverändert gültig — keine
    # Umdeutung, die Kohorten trennen sich über ``decision_probability_mode``.
    #
    # Der angeforderte Modus steht **vor** der Tabellenrechnung fest: Tabelle,
    # Hysterese, Schattenmessung und die veröffentlichte P wählen ihre
    # Verteilung über dieselbe Funktion (``_event_p_draws``). Vor 0.95.2
    # steuerte hier der Vollpfad die Aktionswahl, während die Anzeige die
    # entkoppelte P zeigte — Handlung und gemeldete Zahl stammten aus zwei
    # Verteilungen. Preisbänder, Fenster-Saving und Worst-Case-Risiko
    # (``policy_worst``) bleiben weiter aus dem Vollpfad (0.95.0-Vertrag:
    # volle Preisunsicherheit, PICP-/Saving-Verträge).
    decision_artifact, decision_mode_requested = decision_artifact_for(
        forecast_data,
        fuel,
        # Lokaler Kalendertag des Emit-Zeitpunkts — dieselbe Tagesgrenze wie
        # beim Fit. Im Replay ist das der Fold-Tag: Eine später gefittete
        # Kurve darf nie in die Vergangenheit zurückwirken (kein Datenleck).
        decision_day=(
            clock_now.astimezone(BERLIN_TZ).date().isoformat()
            if clock_now is not None
            else None
        ),
    )
    event_p_draws, event_p_domain = _event_p_draws(
        requested_mode=decision_mode_requested,
        rec_decision_view=rec_decision_view,
        rec_draw_view=rec_draw_view,
    )
    p_better_own = _p_besser_value(event_p_draws, rec_block_key, anchor)
    no_window_reason = (
        "Kein Fenster mehr vor deinem spätesten Tankzeitpunkt "
        f"({latest_by.astimezone(BERLIN_TZ).strftime('%d.%m. %H:%M')} Uhr) — "
        "tank jetzt nach Bedarf."
        if horizon_cut
        else None
    )
    # Güte-Gate (§4.5 Schritt 1): Rolling-PICP 7 d der ausgewählten Station
    # (Konzept §3.3.3). Nur „red“ greift; ohne veröffentlichte Zahl bleibt
    # das Gate ehrlich aus — nicht belegt ist keine Aussage.
    rolling = (forecast_data.get("rolling_picp_7d") or {}).get("current") or {}
    rolling_badge = rolling.get("badge")
    quality_gate = "picp" if rolling_badge == "red" else None
    # P2 (Konzept: Worst-Case & Hysterese): Das 10-%-Quantil der ungünstigen
    # Pfade geht mit dem Tankstand-Gewicht in die Warte-Ersparnis ein. Ohne
    # Tankangabe oder ohne Fensterdraws bleibt die Ersparnis unverändert.
    policy_fraction = tank_fraction(
        tank_percent, range_km_input, tank_capacity, consumption
    )
    policy_weight = risk_weight(policy_fraction)
    policy_worst = (
        worst_case_saving(
            rec_minima,
            _block_for_window(rec_draw_view, rec_block_key),
            anchor,
            liters,
        )
        if rec_draw_view is not None and rec_block_key and anchor is not None
        else None
    )
    policy_worst_ct_per_liter = (
        worst_case_saving(
            rec_minima,
            _block_for_window(rec_draw_view, rec_block_key),
            anchor,
            100.0,
        )
        if rec_draw_view is not None and rec_block_key and anchor is not None
        else None
    )
    # Research-only reconstruction of the pre-Phase-3 clipping rule from
    # aa26d1389f2b35948b13d5f166af99d1e2f66d9e. Everything else (draws,
    # gates, quantity and thresholds) remains identical. Never public API.
    if research_policy == "legacy_risk":
        if policy_worst is not None:
            policy_worst = max(0.0, policy_worst)
        if policy_worst_ct_per_liter is not None:
            policy_worst_ct_per_liter = max(0.0, policy_worst_ct_per_liter)
    policy_adjusted = (
        risk_adjusted_saving(expected_saving_eur, policy_worst, policy_weight)
        if policy_worst is not None and policy_weight > 0
        else expected_saving_eur
    )
    if research_policy == "legacy_risk":
        policy_adjusted = max(0.0, policy_adjusted)
    table_action, badge, reason, reason_code = _table_action(
        anchor,
        expected_price_later,
        policy_adjusted,
        best_alt,
        p_better_own,
        thresholds,
        no_window_reason,
        # Schatten-Messung (0.92.0): Das Güte-Gate sperrt die **Anzeige** über
        # die Freigabekette (``_action_blocking_reasons``), nicht mehr die
        # Tabelle. Vorher schrieb ein roter Rolling-PICP „no_advice“ ins
        # Ledger; genau die Zeit, in der das Modell sich beweisen müsste,
        # blieb damit unbewertbar, und das M7-Gate konnte nicht reifen.
        None,
        saving_median_eur=expected_saving_median_eur,
    )
    # P2 Hysterese: gegen die zuletzt gespeicherte Empfehlung ein Deadband
    # von HYSTERESIS_EUR um die Warte-Schwelle. Die Tabelle bleibt Grundlage;
    # gehalten wird nur bei einem €-getriebenen Wechsel. Phase 0: Die
    # Vorgeschichte ist an den Entscheidungskontext gebunden — dieselbe
    # Station, dieselbe Sorte, dasselbe Profil (sofern benannt). Ein Wechsel
    # der Station oder Sorte startet ohne Haltebereich.
    policy_previous = _previous_recommendation_action(
        live_data.settings,
        station_id=station_id,
        fuel=fuel,
        profile_id=profile_id,
    )
    table_action, policy_hysteresis = hysteresis(
        table_action,
        policy_previous,
        policy_adjusted,
        wait_eur_mid=thresholds["wait_eur_mid"],
        wait_p_mid=thresholds["wait_p_mid"],
        p_besser=p_better_own,
    )
    if policy_hysteresis["held"]:
        if table_action == "refuel_now":
            reason = (
                "Bleibt bei „jetzt tanken“ — Warten lohnt erst ab "
                f"{_eur(thresholds['wait_eur_mid'] + HYSTERESIS_EUR)} € Vorteil "
                "(Haltebereich gegen Hin und Her)."
            )
        else:
            reason = (
                "Bleibt bei „warten“ — der Vorteil liegt im Haltebereich "
                f"(±{_eur(HYSTERESIS_EUR)} €), Empfehlung wird nicht gekippt."
            )
        badge = "medium"
        reason_code = None
    # A2: Physik vor Fenster. Sagt die Tabelle „warten“, der Tank ist aber im
    # Reservebereich, gewinnt der Tankstand — „bestes Fenster morgen“ wäre
    # hier eine gefährliche Antwort. Die Tabelle selbst bleibt unangetastet
    # (Güte-Gate, Shadow-Messung); nur die angezeigte Aktion kippt, und der
    # Ledger bekommt die Aktion, die wirklich angezeigt wurde — sonst würde
    # ein befolgtes „jetzt tanken (Reserve)“ später als „ignoriert“ zählen.
    # P2: Im Reservebereich ist „jetzt tanken“ Physik (auch wenn die Tabelle
    # durch das Tankstand-Risiko schon dorthin gekippt ist) — die Begründung
    # bleibt die Reserve-Meldung mit hoher Sicherheit.
    if (
        tank is not None
        and tank["blocks_wait"]
        and table_action in ("wait", "refuel_now")
    ):
        action_base = "refuel_now"
        badge = "high"  # Physik, keine Modellobschätzung
        reason = tank["message"]
    else:
        action_base = table_action
    # Die P, die zum Settlement-Ereignis passt (§5.2, ``decision_event``):
    # Beide Aktionen werden direkt aus denselben Draw-Credits gezählt. „Jetzt
    # woanders tanken“ vergleicht zwei **bekannte** Preise; die Prognose sagt
    # dazu nichts. Vorher stand hier die P eines Fensters Stunden später, also
    # die Antwort auf eine Frage, die niemand gestellt hat.
    if action_base in ("wait", "refuel_now"):
        p_decision = _p_besser_value(
            rec_draw_view, rec_block_key, anchor, action=action_base
        )
    else:
        p_decision = None

    # Dieselbe Verteilungswahl wie Tabelle/Hysterese (``_event_p_draws``):
    # Die entkoppelte P existiert genau dann, wenn der Entscheidungspfad die
    # Quelle der Event-P ist — sonst bleibt sie ``None`` und
    # ``resolve_decision_probability`` fällt ehrlich auf ``raw`` zurück.
    p_decision_decoupled = (
        _p_besser_value(rec_decision_view, rec_block_key, anchor, action=action_base)
        if action_base in ("wait", "refuel_now")
        and event_p_domain == "decoupled"
        and rec_decision_view is not None
        else None
    )
    saving_ct_for_calibration = _saving_ct_for_calibration(
        rec_decision_minima, _rec_decision_idx, anchor
    )
    decision_probability = resolve_decision_probability(
        requested_mode=decision_mode_requested,
        p_raw=p_decision,
        p_decoupled=p_decision_decoupled,
        artifact=decision_artifact,
    )

    # A21-B1.4: Freigabekette (Issue 201) — ein bestandenes, historisches
    # M7-Gate ersetzt keine aktuelle Evidenz. Die zentrale Verwendbarkeits-
    # prüfung geht **jeder** Handlungsausgabe voran; erst wenn die Kette frei
    # und M7 bestanden ist, erscheint die Tabelle (oder der A2-Physik-Kipp)
    # als Handlung. Der Ledger misst die Tabelle weiter im Shadow-Betrieb
    # (``action_base``), auch wenn die Anzeige gesperrt ist.
    chain_reasons = list(
        _action_blocking_reasons(
            chosen_station,
            forecast_data,
            fresh_threshold_minutes=fresh_threshold,
            now=clock_now,
            fuel=fuel,
            khpv_config=khpv_config,
        )
    )
    for code in khpv_window_blockers:
        if code not in chain_reasons:
            chain_reasons.append(code)
    # 10 — Steuerkante: Am Tag davor und bis der gemessene Schritt steht,
    # rechnet die Prognose mit dem falschen Niveau. „Morgen günstiger“ am
    # 31.12. wäre ein Rat gegen einen bekannten Aufschlag von bis zu 17 ct.
    price_step = price_step_state(
        fuel,
        clock_now,
        _effective_regimes(live_data.settings),
        model_origin=_parse_ts(forecast_data.get("origin")),
        alignment=forecast_data.get("regime_alignment"),
    )
    if price_step == "blocked":
        chain_reasons.append("price_step")
    if len(chain_reasons) > 1:
        _order = {c: i for i, c in enumerate(ACTION_BLOCKING_REASONS)}
        chain_reasons.sort(key=lambda c: _order.get(c, len(_order)))
    blocking_reasons = list(chain_reasons)
    if quantity["used_liters"] <= 0:
        blocking_reasons.append("tank_full")
    if quantity_mode == "what_if":
        blocking_reasons.append("what_if_only")
    if not release_ready:
        blocking_reasons.append("m7_pending")
    if blocking_reasons:
        action = "no_advice"
        p_correct = None
        confidence_badge = "low"
        # Drei Fälle — vorher waren es zwei (§4.5, Konzept §4.4):
        #   * Die **Evidenzkette** überstimmt eine Tabellen-Aktion (oder den
        #     A2-Physik-Kipp): ihr erster Sperrgrund führt den Text — auch
        #     wenn die Tabelle aus dem last_price-Fallback heraus „warten“
        #     gerechnet hätte (kein Median-Potenzial als Handlung).
        #   * Die **Tabelle** hat abgelehnt: Ihr Grund ist die stabile
        #     Aussage über die Datenlage (an ihrem Text hängen Kollapsregel
        #     und Schreibverzicht des Ledgers, B7) — er bleibt sichtbar,
        #     sonst sagt die App nur noch „Kalibrierung steht aus“ und
        #     verschweigt, warum sie nichts vorschlägt. Die weiteren
        #     Sperrgründe stehen maschinenlesbar in ``blocking_reasons``.
        #   * Nur M7 fehlt und die Tabelle hätte empfohlen: der
        #     Kalibrierungs-Hinweis. Eine Empfehlung ohne Freigabe als
        #     „Grund“ zu zeigen, wäre die Empfehlung selbst.
        quantity_blockers = [
            code for code in ("tank_full", "what_if_only") if code in blocking_reasons
        ]
        release_reasons = chain_reasons + quantity_blockers
        if release_reasons and action_base != "no_advice":
            # Ein roter Rolling-PICP führt den Text weiter an: Er beschreibt
            # das Modell, die übrigen Gründe meist nur den Abrufzeitpunkt.
            lead = (
                "quality_gate"
                if "quality_gate" in release_reasons
                else release_reasons[0]
            )
            reason_short = _BLOCK_REASON_TEXT[lead]
        elif quantity_blockers:
            reason_short = _BLOCK_REASON_TEXT[quantity_blockers[0]]
        elif action_base == "no_advice":
            reason_short = _gate_safe_reason(reason_code, reason)
        else:
            reason_short = _BLOCK_REASON_TEXT["m7_pending"]
    else:
        action = action_base
        # 0.95.0: Angezeigt wird die Event-P des publizierten Modus
        # (``decision_probability["p"]``); ``raw``-Veröffentlichungen zählen
        # exakt den historischen Wert weiter.
        p_correct = (
            decision_probability["p"]
            if decision_probability["p"] is not None
            else p_decision
        )
        confidence_badge = badge
        reason_short = reason
    # Bereitschaft ↔ Handlung: genau die freigegebene Aktion ist „ready“ —
    # nie ein Widerspruch zwischen beiden Feldern (API-/UI-/Failover-Vertrag).
    decision_ready = action != "no_advice"
    # Hinweise sperren nichts: Unbestätigte Regime-Signale stehen hier statt
    # in ``blocking_reasons`` (``app/regime_monitor.py``).
    decision_warnings: list[str] = []
    if _regime_warning(forecast_data):
        decision_warnings.append(REGIME_WARNING_CODE)
    if price_step == "unsettled":
        decision_warnings.append(PRICE_STEP_UNSETTLED_CODE)
    benefit_contract = build_benefit_contract(
        liters=liters,
        quantity=quantity,
        anchor_price=anchor,
        latest_by=latest_by.isoformat() if latest_by is not None else None,
        decision_ready=decision_ready,
        draw_scope=_rec_draw_scope,
    )
    valid_until = (
        _action_valid_until(
            chosen_station,
            forecast_data,
            fresh_threshold_minutes=fresh_threshold,
            now=clock_now,
            fuel=fuel,
            khpv_config=khpv_config,
        )
        if decision_ready
        else None
    )

    # P4: strukturierte Begründungs-Codes — dieselben für Web und Push. Jeder
    # Code folgt aus einer Messgröße dieser Entscheidung, nie aus Text.
    reason_codes_out: list[dict[str, Any]] = []
    if action == "wait" and start_hour_later is not None and start_hour_later >= 17:
        reason_codes_out.append(reason_entry(EVENING_DROP_EXPECTED))
    if (
        anchor is not None
        and expected_price_later is not None
        and expected_price_later > anchor + 0.005
    ):
        reason_codes_out.append(
            reason_entry(UPWARD_MARKET_DRIFT, value=expected_price_later - anchor)
        )
    if (
        tank is not None and tank.get("state") in ("empty", "low")
    ) or policy_weight > 0:
        reason_codes_out.append(reason_entry(LOW_TANK_RESERVE, value=policy_fraction))
    if (
        best_alt is not None
        and action in ("wait", "refuel_now")
        and best_alt["net_eur"] < thresholds["elsewhere_borderline_eur"]
    ):
        reason_codes_out.append(
            reason_entry(DETOUR_UNFAVORABLE, value=best_alt["net_eur"])
        )
    if any(alt.get("closing_soon") for alt in alternatives_nearby):
        reason_codes_out.append(reason_entry(CLOSING_SOON_FILTERED))
    if policy_hysteresis["held"]:
        reason_codes_out.append(reason_entry(HYSTERESIS_HOLD))

    # Snapshot im Feedback-Store erfassen (Tabellen-Aktion + Fenster-ISO).
    # p_besser ist die Verteilungs-P, die Brier gegen das Settlement misst —
    # dieselbe Zahl, die nach dem M7-Gate im UI erscheint.
    snapshot_input = {
        "clock_hour": hour,
        "action": action_base,
        "city": station_city,
        "station_id": station_id,
        "station_name": station_name,
        "alt_station_id": best_alt["station_id"]
        if table_action == "refuel_elsewhere" and best_alt
        else None,
        "alt_station_name": best_alt["name"]
        if table_action == "refuel_elsewhere" and best_alt
        else None,
        # A settlement needs the original benchmark and route assumption;
        # keeping the displayed alternative alone made net saving unknowable.
        "elsewhere_economics": best_alt.get("economics")
        if table_action == "refuel_elsewhere" and best_alt
        else None,
        "price_now": round(anchor, 3) if anchor is not None else None,
        "window_start": recommended_window["start"] if recommended_window else None,
        "window_end": recommended_window["end"] if recommended_window else None,
        "window_block_start": windows_today[0].get("_block_start")
        if windows_today
        else None,
        "window_start_hour": start_hour_later,
        "window_end_hour": end_hour_later,
        "expected_price": round(expected_price_later, 3)
        if expected_price_later is not None
        else None,
        "expected_min_price": round(expected_min_price_later, 3)
        if expected_min_price_later is not None
        else None,
        "expected_saving_eur": expected_saving_eur,
        "expected_saving_median_eur": expected_saving_median_eur,
        "expected_net_saving_eur": expected_net_saving_eur,
        "reachable_quantile": reachable_quantile,
        # Der Grund einer Ablehnung wandert mit ins Ledger: Das Tagebuch
        # zeigt damit je Zeile, **warum** nichts empfohlen wurde, statt nur
        # „keine Empfehlung“ zu wiederholen. Für Empfehlungen ist das Feld
        # leer (dort zählt das Settlement).
        "decline_reason": reason_short if action_base == "no_advice" else None,
        # Phase 0: dieselbe Ablehnung maschinenlesbar (``quality_gate``,
        # ``no_anchor``, ``no_forecast``, ``no_window``, ``gray_zone``) und
        # die Sperrgründe der Freigabekette zum Emit-Zeitpunkt — damit die
        # Ledger-Statistik die ``no_advice``-Summe je Ursache aufschlüsselt
        # (``compute_advice_stats`` → ``no_advice_reason_counts``).
        "decline_code": reason_code if action_base == "no_advice" else None,
        # Grauzone (40–60 %): kein Rat an den Nutzer, aber die Zahl war eine
        # Aussage. Sie wird im Schatten gegen den echten Preis geprüft
        # (``decision_event.shadow_view``). ``p_better_own`` stammt aus
        # derselben Verteilung wie Tabelle, Hysterese und die gemeldete P
        # (``_event_p_draws``) — der Schatten misst damit das Modell, das
        # wirklich entschieden hat, nicht eine zweite Verteilung.
        "shadow_p_wait": p_better_own
        if action_base == "no_advice" and reason_code == "gray_zone"
        else None,
        "blocking_reasons": list(blocking_reasons),
        # Schattenmessung: Die Tabelle hat gerechnet, angezeigt wurde die
        # Handlung wegen des roten Güte-Gates nicht.
        "shadow_quality_gate": quality_gate is not None,
        "profile_id": profile_id,
        # 0.95.0: Die gemessene Event-P folgt dem publizierten Modus —
        # ``raw`` zählt exakt den historischen Wert (gleiche Zahl, gleiche
        # Kohorte), ``decoupled``/``platt_logistic`` zählen die entkoppelte
        # bzw. kalibrierte P in ihrer eigenen (Vertragssuffix-)Kohorte.
        # Alle Komponenten stehen zusätzlich getrennt in den Feldern unten;
        # historische Snapshots bleiben unverändert.
        "p_besser": decision_probability["p"]
        if decision_probability["p"] is not None
        else p_decision,
        "decision_probability_mode": decision_probability["mode"],
        "decision_probability_requested_mode": decision_mode_requested,
        "decision_probability": decision_probability["p"],
        "decision_probability_raw": decision_probability["p_raw"],
        "decision_probability_decoupled": decision_probability["p_decoupled_raw"],
        "decision_probability_calibrated": decision_probability["p_calibrated"],
        "decision_probability_fallback": decision_probability["fallback_reason"],
        "decision_saving_ct": saving_ct_for_calibration,
        # B2 A/B: Der Advice-Snapshot hält die beim Emit wirklich veröffentlichte
        # 24-h-Verteilung fest. Ohne Forecast bleibt die Messgruppe unbekannt,
        # statt einen alten Ledger-Eintrag nachträglich „roh\" zu nennen.
        "forecast_calibration_state": _forecast_calibration_state(forecast_data),
        # A2 (0.90.0): Modellstand der im Entscheid wirklich verwendeten
        # Prognose — reine Provenienz (Historie, Alt/Neu-Vergleich). Ohne
        # Prognose bleibt das Feld ``None``; es verändert weder die Kohorte
        # (``gate_context``/``contract_id``) noch die Entscheidungslogik.
        "model_identity": (
            {
                "model_id": forecast_data.get("model_id"),
                "model_version": forecast_data.get("model_version"),
                "trained_at": forecast_data.get("trained_at"),
                "forecast_version": forecast_data.get("forecast_version"),
                "origin": forecast_data.get("origin"),
                "model_kind": forecast_data.get("model_kind"),
                "calibration_fingerprint": forecast_data.get("calibration_fingerprint"),
            }
            if forecast_data
            else None
        ),
        "liters_assumed": liters,
        "liters_requested": quantity["requested_liters"],
        "quantity_mode": quantity_mode,
        "quantity_source": quantity["source"],
        "fuel": fuel,
        "trip_mode": mode,
        "latest_by": latest_by.isoformat() if latest_by is not None else None,
        # A2: Tankstand-Zustand zum Entscheidungszeitpunkt — nur
        # Informationsträger (Auswertung „Deadline-Druck × Reserve“),
        # die Kollabierung hängt weiter nur an Aktion/Station/Fenster.
        "tank_state": tank.get("state") if tank else None,
        # A21-B5.1 (#211): Vertragskontext des Gültigkeitsbereichs (fünf
        # Felder) plus der reine Szenario-Hinweis auf angekündigte
        # Regime-Termine — reproduzierbare Herkunft für Ledger und Gate.
        "gate_context": gate_context,
        "regime_scenario_pending": gate_context.get("_scenario_pending"),
        "benefit_contract": benefit_contract,
        "reason_codes": reason_codes_out,
        # P4: Feiertage und Brückentage der nächsten 7 Tage (Hessen als Vorgabe,
        # sonst das konfigurierte Bundesland der Stadt).
        "calendar_hints": calendar_hints(
            clock_now.astimezone(BERLIN_TZ).replace(tzinfo=None),
            _calendar_subdiv(live_data.settings, station_city),
        ),
    }

    # M5: Verfügbarkeit der Entscheidung zählen (rollierendes Fenster) —
    # Anteil ready, Sperrgründe, M7- vs. Technik-Anteil. Nie ein Fehlerpfad:
    # Die Messung darf die Antwort nicht kippen.
    if research_policy is None:
        try:
            from .decision_metrics import observe_decision

            observe_decision(
                decision_ready=decision_ready,
                blocking_reasons=blocking_reasons,
                station_id=station_id,
                fuel=fuel,
                at=clock_now,
            )
        except Exception:
            pass

        # Nur der produktive Pfad darf das Ledger verändern.
        with metrics.measure("snapshot"):
            _, ep = record_snapshot(
                live_data.settings,
                snapshot_input,
                clock=live_data.clock,
                store=store,
            )
            if on_snapshot is not None:
                try:
                    on_snapshot(_, ep)
                except Exception:
                    pass
    else:
        ep = {}

    # KHPV-Block (Höchstpreis) für API/UI.
    khpv_block: dict[str, Any] | None = None
    try:
        from . import khpv as _khpv_mod

        _khpv_st = _khpv_mod.state_for(khpv_config, fuel, clock_now)
        _khpv_notice = _khpv_mod.notice_for(khpv_config, fuel, clock_now)
        if _khpv_st.get("mode") == "off":
            khpv_block = {"mode": "off", "active": False}
        else:
            _cap_exceeded = False
            _cap_val = _khpv_st.get("cap_eur_l")
            if (
                _khpv_st.get("active")
                and _khpv_st.get("cap_known")
                and anchor is not None
            ):
                try:
                    _cap_exceeded = (
                        float(anchor) > float(_cap_val) + _khpv_mod.CAP_TOLERANCE_EUR_L
                    )
                except (TypeError, ValueError):
                    _cap_exceeded = False
            khpv_block = {
                "mode": _khpv_st.get("mode"),
                "active": _khpv_st.get("active"),
                "legal_status": _khpv_st.get("legal_status"),
                "valid_from": _khpv_st.get("valid_from"),
                "valid_until": _khpv_st.get("valid_until"),
                "effective_until": _khpv_st.get("effective_until"),
                "cap_known": _khpv_st.get("cap_known"),
                "cap_eur_l": _khpv_st.get("cap_eur_l"),
                "cap_valid_from": _khpv_st.get("cap_valid_from"),
                "cap_source": _khpv_st.get("cap_source"),
                "cap_exceeded": _cap_exceeded,
                "notice": (_khpv_notice or {}).get("message"),
            }
    except Exception:
        khpv_block = {
            "mode": str((khpv_config or {}).get("mode") or "off"),
            "active": False,
        }

    regime_notice = regime_notice_for(
        fuel,
        clock_now,
        _effective_regimes(live_data.settings),
    )
    # Cap-Regime-Marker mit tatsächlichem KHPV-Status anreichern.
    if (
        isinstance(regime_notice, dict)
        and regime_notice.get("kind") == "price_cap"
        and isinstance(khpv_block, dict)
    ):
        regime_notice = {
            **regime_notice,
            "cap_known": bool(khpv_block.get("cap_known")),
        }
        if khpv_block.get("cap_eur_l") is not None:
            regime_notice["cap_eur_l"] = khpv_block.get("cap_eur_l")
        if khpv_block.get("notice"):
            regime_notice["message"] = khpv_block["notice"]

    return {
        **(
            {
                "_research_snapshot": snapshot_input,
                "_research_draw_scope": _rec_draw_scope,
            }
            if research_policy is not None
            else {}
        ),
        "primary": {
            "action": action,
            "station": {
                "id": station_id,
                "name": station_name,
                "city": station_city,
                "brand": chosen_station.get("brand") or "",
                "price_now": round(anchor, 3) if anchor is not None else None,
                "maps_url": chosen_station.get("maps_url"),
            },
            "recommended_window": recommended_window,
            "expected_saving_eur": expected_saving_eur,
            "expected_saving_median_eur": expected_saving_median_eur,
            "expected_net_saving_eur": expected_net_saving_eur,
            "p_correct": p_correct,
            # 0.95.0: Entscheidungswahrscheinlichkeit der freigegebenen
            # P-Kette (entsprechend dem publizierten Modus: ``raw``/
            # ``decoupled``/``platt_logistic``). Details in ``decision_p``.
            "decision_p": decision_probability,
            "confidence_badge": confidence_badge,
            "reason_short": reason_short,
        },
        "alternatives_nearby": alternatives_nearby,
        "windows_today": [
            _format_window_item(
                w,
                draws_24h,
                anchor,
                liters,
                latest_by,
                quantile=reachable_quantile,
                **_khpv_window_args(khpv_config, fuel, w, clock_now),
            )
            for w in windows_today
        ],
        "windows_week": [
            _format_window_item(
                w,
                draws_7d,
                anchor,
                liters,
                latest_by,
                quantile=reachable_quantile,
                **_khpv_window_args(khpv_config, fuel, w, clock_now),
            )
            for w in windows_week
        ],
        "episode": {
            "id": ep.get("id"),
            "status": ep.get("status"),
            "intent": ep.get("intent"),
            "opened_at": ep.get("opened_at"),
        },
        # A2: Tankstand-Bewertung als eigener Block — die GUI zeigt ihn
        # unabhängig von der Ampel (Physik, kein Modellwert). ``None``,
        # wenn keine Tankstand-Eingabe vorliegt.
        "tank": tank,
        "reason_codes": reason_codes_out,
        # P2: transparente Hysterese- und Risiko-Auskunft (zusätzlich, additiv).
        "decision_policy": policy_summary(
            hysteresis_info=policy_hysteresis,
            fraction=policy_fraction,
            weight=policy_weight,
            expected_eur=expected_saving_eur,
            worst_eur=policy_worst,
            adjusted_eur=policy_adjusted,
            expected_net_eur=expected_net_saving_eur,
            worst_ct_per_liter=policy_worst_ct_per_liter,
        ),
        # A21-B4.3: requested, usable and hypothetical amounts are never
        # collapsed into one unlabeled ``liters`` value.
        "quantity": quantity,
        "benefit_contract": benefit_contract,
        "personal_stats": {
            "advice": {
                "last_30d_hits": advice_stats.get("wins", 0),
                "last_30d_total": advice_stats.get("n", 0),
                # Befund A3 (23.09.2026): Die GUI soll im selben Satz Zähler
                # und Quote nennen können — ohne Ties würde „X trafen zu"
                # hinter der (halb zählenden) Quote zurückfallen. Und: Der
                # Countdown bis zum M7-Gate läuft auf dem Vertragsschnitt
                # (gate_n), nie auf dem 30-Tage-Fenster — beides war in der
                # GUI vermischt („X von 100 abgeschlossenen Empfehlungen").
                "last_30d_ties": advice_stats.get("ties", 0),
                "gate_n": gate_entry.get("gate_n") or 0,
                "min_recommendations": M7_MIN_RECOMMENDATIONS,
                "hit_rate": advice_stats.get("hit_rate"),
                "brier_30d": advice_stats.get("brier_30d"),
            },
        },
        "calibrated": is_calibrated,
        # A21-B5.4: Zwei-Stufen-Freigabe sichtbar machen — die GUI zeigt
        # „Aktiv (vorläufig kalibriert · n=XX/100)“ statt eines blanken
        # „kalibriert“, und ``release_ready`` ist die gemeinsame Wahrheit
        # für die Sperrkette.
        "calibrated_early": is_calibrated_early,
        "release_ready": release_ready,
        "gate_stage": gate_entry.get("gate_stage"),
        "gate_stage_label": gate_entry.get("gate_stage_label"),
        "gate_n_live": gate_entry.get("gate_n_live"),
        "gate_n_replay": gate_entry.get("gate_n_replay"),
        "early_calibration": gate_entry.get("early_calibration"),
        # A21-B5.1 (#211): Gültigkeitsbereich dieser M7-Entscheidung — die
        # Antwort unterscheidet historische Güte (``personal_stats``),
        # Vertragsfreigabe (``calibrated`` + ``gate_context``) und aktuelle
        # Verwendbarkeit (``blocking_reasons``/``decision_ready``).
        "gate_context": normalize_gate_context(gate_context),
        "gate_context_source": "requested",
        # Preisniveau-Termin im Sichtfeld der Prognose (z. B. Tankrabatt): die
        # Engine kennt den angekündigten Betrag nicht — die GUI warnt, dass
        # „günstiger als jetzt“ über die Kante hinweg kein Modellurteil ist.
        "regime_notice": regime_notice,
        # KHPV (Höchstpreis): amtlicher Cap-Status für diese Sorte/Entscheidung.
        "khpv": khpv_block,
        # A21-B1.4: Bereitschaft = freigegebene Handlung; die maschinenlesbaren
        # Sperrgründe und die Gültigkeitsgrenze der Freigabe stehen daneben
        # (API-/UI-Vertrag, Issue 201).
        "decision_ready": decision_ready,
        "blocking_reasons": blocking_reasons,
        "warnings": decision_warnings,
        "valid_until": valid_until,
        # Engine-Qualität der ausgewählten Station (Konzept §3.3.3):
        # Rolling-PICP 7 d aus dem 21-Tage-Backtest. „gate“ ist gesetzt,
        # wenn das Güte-Gate (§4.4/§4.5 Schritt 1) die Empfehlung blockiert.
        "quality": {
            "rolling_picp_7d_pct": rolling.get("picp_pct"),
            "rolling_picp_7d_points": rolling.get("points"),
            # O4: Fallzahl der Kennzahl in Tagen (Tage mit bewerteten
            # Punkten); unter 3 Tagen ist das Badge keine Aussage.
            "rolling_picp_7d_days": rolling.get("n_days"),
            "rolling_picp_7d_badge": rolling_badge,
            "rolling_picp_7d_as_of": rolling.get("day"),
            "rolling_picp_window_days": 7,
            "rolling_picp_nominal_pct": 95.0,
            "gate": quality_gate,
        },
        "context": {
            "fuel": fuel,
            "city": station_city,
            "liters": liters,
            "liters_requested": quantity["requested_liters"],
            "quantity_mode": quantity_mode,
            "quantity_source": quantity["source"],
            "available_liters": quantity["available_liters"],
            "consumption_l_100km": consumption,
            "speed_kmh": speed,
            "value_of_time_eur_h": z_used,
            "z_auto": z_auto,
            "is_peak": is_peak,
            "time_value_rule": AUTO_TIME_VALUE_RULE
            if z_auto
            else "Manuell gesetzter Zeitwert.",
            "trip_mode": mode,
            "home_used": home is not None,
            # Konzept §4.1/§4.3: Horizont [jetzt, latest_by].
            "latest_by": latest_by.isoformat() if latest_by is not None else None,
            "horizon_cut": horizon_cut,
            "fresh_threshold_minutes": fresh_threshold,
        },
        "thresholds": {
            "active": thresholds,
            "auto_apply": bool(auto_apply),
            "tuning": {
                "changed": tuning.get("changed", False),
                "reasons": tuning.get("reasons", []),
                "sample": tuning.get("sample", {}),
                "targets": tuning.get("targets", {}),
                "min_n": tuning.get("min_n"),
            },
        },
        "debug": {
            "forecast_url": f"/api/v1/forecast?city={station_city}&station_id={station_id}&fuel={fuel}",
            "fitted_at": forecast_data.get("origin"),
        },
        "error_code": None,
    }
