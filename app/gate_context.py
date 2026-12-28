"""Gültigkeitsbereich des M7-Gates (A21-B5.1, Issue 211).

Vor 0.68.0 rechnete das M7-Gate über **alle** ``verteilung``-Settlements des
Lebenszeit-Ledgers — Stadt, Kraftstoff, Modellgeneration und Regime bildeten
keine bindende Freigabegrenze (Audit 21.09.2026, §3.2). Gute Historie aus
einer anderen Daten- oder Modellphase konnte damit einen schwachen aktuellen
Zustand überdecken: „kalibriert“ hieß faktisch „eine gemischte historische
Sammlung hat einen Test bestanden“.

Dieses Modul definiert den **Vertragskontext** einer statistischen Freigabe —
fünf Felder, exakt verglichen (Issue 211):

* ``fuel`` — Kraftstoff. Harte Grenze: E10-Evidenz öffnet kein Diesel-Gate.
* ``model_contract`` — **fachliche** Modell-Vertrags-ID (Kern, Day-Pair- und
  Shared-Draws-Modus). Bewusst **keine** Fit-ID: ein stündlicher Refresh mit
  neuem Fit ist derselbe Vertrag und verwirft die Historie nicht (Issue 211,
  Umsetzungspunkt 3). Erst ein fachlich relevanter Vertragswechsel (anderer
  Kern, anderer Ziehungsmodus) bildet eine neue Kohorte.
* ``calibration_mode`` — technischer Kalibrierungsmodus der veröffentlichten
  Pfade (``raw``/``pit_24h``/``unknown``), dieselbe Zustandsmaschine wie
  ``forecast_calibration_state``. Die A/B-Trennung ist bindend: eine auf
  rohen Pfaden gemessene Trefferquote belegt keine PIT-Kurve und umgekehrt.
* ``decision_contract`` — Version des Entscheidungs-/Ereignisvertrags
  (Fenstermin-Ereignis mit θ = 1 ct/L, Abrechnungsregeln,
  Restfenster-Zuschnitt, Mengenvertrag). Ein fachlicher Wechsel dieser
  Definition hebt die Aussagekraft früherer Settlements auf — deshalb zwingt
  eine Anhebung von :data:`STATISTICAL_CONTRACT_VERSION` in eine neue Kohorte.
* ``regime_ref`` — Bezug des letzten **bestätigten** Regime-Bruchs
  (``detected``/``in_force``) bei Emit-Zeit, als Ablauf-/Drift-/Resetregel:
  Evidenz vor einer bestätigten Preisniveau-Kante gehört zu einem anderen
  Regime und öffnet das Gate danach nicht mehr (Issue 211, Umsetzungspunkt 5).
  ``None`` heißt „noch keine bestätigte Kante“, ``\"unknown"`` heißt
  „Altbestand ohne Herkunft“. **Angekündigte** Termine (``announced``) sind
  Szenarien (A14, Grenze in Issue 211): Sie verschieben die Grenze bewusst
  **nicht** und dürfen nur als ``regime_scenario_pending`` sichtbar mitlaufen.

Zulässiges Pooling (Issue 211, Umsetzungspunkt 4): Stationen und Städte
poolen **innerhalb** derselben Kohorte (fünf Felder gleich) — die
Wahrscheinlichkeit misst denselben Verteilungs-/Entscheidungsvertrag an
denselben Marktinstitutionen (Mittagsgesetz, Polling-Raster), und eine
Stadt allein erreicht die Mindestfallzahl nie. Fremde Kohorten werden nie
beigemischt; bei zu wenig passender Evidenz bleibt das Gate ehrlich gesperrt.

Legacy/unknown (Snapshots ohne ``gate_context``) bildet die eigene Kohorte
``unknown``. Sie wird ausgewiesen und zählt in die Allzeitbilanz, erklärt
aber die aktuelle Kohorte **nicht** rückwirkend für nachgewiesen (Issue 211,
Umsetzungspunkt 2).

Nur Standardbibliothek — ``app/feedback.py`` wird von jedem API-Pfad geladen.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from typing import Any
from zoneinfo import ZoneInfo

from .decision_probability import (
    MODE_RAW,
    normalize_mode,
)
from .model_contracts import BOOTSTRAP_MODES

# A21-B5.1: Version des Entscheidungs-/Ereignisvertrags des M7-Gates.
# Anheben, wenn sich fachlich ändert: das Abrechnungsereignis (Fenstermin
# vs. Anker − θ), θ, die Symmetrie der Win-/Loss-Regeln, der
# Restfenster-Zuschnitt oder der Mengenvertrag. Nicht anheben für Fixes ohne
# Änderung dieser Definition — sonst startet das Gate bei jedem Release neu.
#   1 = Abrechnung mit Kulanz (−30/+60 Minuten) und neutraler Zone ±θ
#   2 = ein Ereignis für P und Abrechnung (``app/decision_event.py``)
STATISTICAL_CONTRACT_VERSION = 2

# Reihenfolge ist die Anzeige-Reihenfolge des Gültigkeitsbereichs.
GATE_CONTRACT_FIELDS = (
    "fuel",
    "model_contract",
    "calibration_mode",
    "decision_contract",
    "regime_ref",
)

# Herkunftsmarker für Felder, die ein Altbestand nie belegt hat. ``unknown``
# ist bewusst kein Joker: Es gleicht keinem Live-Wert und bildet deshalb eine
# eigene Kohorte, die eine Freigabe nie öffnet.
UNKNOWN = "unknown"

# Kalibrierungsmodi — dieselben Zustände wie ``forecast_calibration_state``
# (app/feedback.py FORECAST_CALIBRATION_STATES; hier ohne Importzyklus).
CALIBRATION_MODES = ("raw", "pit_24h", "unknown")

# Zulässiges Pooling dieser Policy (an ``compute_advice_stats`` und die GUI):
# Stationen/Städte innerhalb einer Kohorte. Harte Grenzen sind die fünf
# Vertragsfelder selbst.
POOLING_POLICY = "stations_cities_within_contract_cohort"

# Nur bestätigte Regime-Kanten wirken als Drift-/Resetgrenze. ``announced``
# bleibt Szenario (A14) — siehe Moduldocstring.
CONFIRMED_REGIME_STATUSES = ("detected", "in_force")

# A21-B5.4: Zwei-Stufen-Freigabe. Die M7-Evidenz reift in drei Stufen; die
# Zahlen sind die **einzige** Quelle für Nenner und UI-Text (``app/feedback.py``
# leitet ``M7_MIN_RECOMMENDATIONS`` hieraus ab, ``app/thresholds.py`` und die
# GUI lesen dieselben Konstanten über die API).
#
# * ``raw``            — unkalibriert, Sammeln läuft (n < 30).
# * ``calibrated_early`` — vorläufig kalibriert (30 ≤ n < 100): Isotonic-Kurve
#   und Conformal-Weitung sind aktiv, die Freigabe ist ausdrücklich als
#   vorläufig gekennzeichnet. Ein historischer Replay füllt diese Stufe in
#   einem Lauf, statt Monate Live-Betrieb abzuwarten.
#   Über n = 100 hinaus bleibt sie nur der **rekalibrierten** Kohorte
#   (``pit_24h``) erhalten, solange der Vollnachweis (Intervall komplett
#   unter 0) noch fehlt. Vorher fiel die Stufe bei n = 100 auf ``raw`` zurück:
#   mehr Evidenz nahm eine bestehende Freigabe weg.
# * ``calibrated``     — voll kalibriert (n ≥ 100): volle Freigabe.
GATE_EARLY_MIN_N = 30
GATE_FULL_MIN_N = 100

GATE_STAGE_RAW = "raw"
GATE_STAGE_EARLY = "calibrated_early"
GATE_STAGE_FULL = "calibrated"


def gate_stage(
    gate_n: Any,
    *,
    calibrated: bool = False,
    calibrated_early: bool = False,
) -> str:
    """Stufe des Gates aus Fallzahl und Freigabe-Urteil.

    Die Stufe folgt der **Fallzahl**, die Freigabe dem Urteil: Ein n ≥ 30
    ohne vollständigen Vertragskontext bleibt ``raw`` (die GUI zeigt dann
    „Kalibrierung ausstehend“ statt einer Freigabe, die es nicht gibt).
    """
    try:
        n = int(gate_n or 0)
    except (TypeError, ValueError):
        n = 0
    if calibrated:
        return GATE_STAGE_FULL
    # ``n`` allein öffnet keine Stufe: Ohne vollständige Herkunft bleibt es
    # beim Sammeln, auch wenn der Zähler schon über der Schwelle liegt.
    if calibrated_early and n >= GATE_EARLY_MIN_N:
        return GATE_STAGE_EARLY
    return GATE_STAGE_RAW


def gate_stage_label(
    stage: str,
    gate_n: Any,
    *,
    early_min: int = GATE_EARLY_MIN_N,
    full_min: int = GATE_FULL_MIN_N,
) -> str:
    """Menschliche Stufenbezeichnung — dieselbe Sprache wie ``MICROCOPY.md``.

    Ehrlich und knapp: Die vorläufige Stufe nennt ihren Nenner und ihre
    Vorläufigkeit im selben Satz, damit „Aktiv“ nicht wie eine Vollfreigabe
    aussieht.
    """
    try:
        n = int(gate_n or 0)
    except (TypeError, ValueError):
        n = 0
    if stage == GATE_STAGE_FULL:
        return "Aktiv (voll kalibriert)"
    if stage == GATE_STAGE_EARLY and n >= full_min:
        return f"Aktiv (vorläufig kalibriert · n={n}, Vollnachweis offen)"
    if stage == GATE_STAGE_EARLY:
        return f"Aktiv (vorläufig kalibriert · n={n}/{full_min})"
    if n >= early_min:
        # Zähler reicht, aber das Urteil fehlt (Kontext unvollständig,
        # Früh-Kalibrierung abgelehnt oder noch nicht gebaut). „Sammeln läuft
        # (n=36/30)“ wäre falsch: Gesammelt ist genug, entschieden nicht.
        return f"Kalibrierung ausstehend (n={n})"
    return f"Sammeln läuft (n={n}/{early_min})"


_BERLIN = ZoneInfo("Europe/Berlin")


def decision_contract_id(forecast: Any = None) -> str:
    """Separate hourly-overlap observations from historical disjoint windows."""
    draws = forecast.get("draws_24h") if isinstance(forecast, dict) else None
    sliding = draws.get("sliding") if isinstance(draws, dict) else None
    if isinstance(sliding, dict) and sliding.get("version") == 1:
        return f"decision-v{STATISTICAL_CONTRACT_VERSION}-sliding-60m"
    return f"decision-v{STATISTICAL_CONTRACT_VERSION}"


LEVEL_ANCHOR_MODES = ("adaptive", "legacy")


def model_contract_id(forecast: Any) -> str:
    """Fachliche Modell-Vertrags-ID einer Veröffentlichung.

    Enthält Modellkern und die verteilungsrelevanten Ziehungsmodi
    (Day-Pair, Shared Draws, Bootstrap-Halbwertszeit) **plus** das
    Preisniveau-Verfahren (``level_anchor``: ``adaptive`` vs. ``legacy``) —
    **keine** Fit-ID, keinen Origin, keine Parameter eines einzelnen Fits.
    Ein Refresh im selben statistischen Vertrag verwirft damit die Historie
    nicht (Issue 211); ein Wechsel des Kerns, der Ziehungslogik, der
    Regime-Verkürzung **oder des Niveau-Verfahrens** bildet eine neue Kohorte.

    Die Regime-Halbwertszeit (sieben statt vierzehn Tage) ist
    verteilungsrelevant: Sie verschiebt die Ziehgewichte der Tagesblöcke und
    damit die Pfadabdeckung. Solche Settlements gehören deshalb nicht in
    dieselbe Kohorte wie der Standardlauf — und eine vor der Verkürzung
    gemessene M7-Freigabe öffnet den verkürzten Lauf nicht. Gleiches gilt
    seit Phase 2 für das Niveau-Verfahren: ``adaptive`` (Tagesform und
    Niveau entkoppelt) vs. ``legacy`` (Tages-Lücke) tragen verschiedene
    Punktlagen und werden als eigene Kohorte geführt (Phase 3, WP3).
    """
    if not isinstance(forecast, dict):
        return UNKNOWN
    kind = str(forecast.get("model_kind") or "").strip().lower()
    day_pair = forecast.get("day_pair")
    draws = forecast.get("draws_24h")
    shared = draws.get("shared") if isinstance(draws, dict) else None
    mode = forecast.get("bootstrap_mode")
    level_anchor = forecast.get("level_anchor")
    if level_anchor is None:
        # Alt-Artefakte vor 0.85.0 ohne Niveau-Feld — ebenfalls keine
        # belegte Kohorte (kohortenrein, Phase 3).
        return UNKNOWN
    if isinstance(level_anchor, str):
        level_anchor = level_anchor.strip().lower()
    if level_anchor not in LEVEL_ANCHOR_MODES:
        return UNKNOWN
    if not kind or day_pair is None or shared is None or mode not in BOOTSTRAP_MODES:
        # Teilweise bekannte Alt-Artefakte erklären keinen Vertrag.
        return UNKNOWN
    contract = (
        f"{kind}+day_pair={int(bool(day_pair))}+shared={int(bool(shared))}"
        f"+bootstrap={mode}+level_anchor={level_anchor}"
    )
    # 0.92.0: Artefakte mit stufenbereinigten Tagesniveau-Offsets haben eine
    # andere Pfadverteilung. Alt-Artefakte ohne das Feld behalten ihre ID.
    offsets = forecast.get("level_offsets")
    if offsets:
        contract += f"+level_offsets={str(offsets).strip().lower()}"
    # 0.95.0 Entkopplung: Der Modus der Entscheidungswahrscheinlichkeit
    # gehört zum Modellvertrag — ein Wechsel bildet eine neue Kohorte und
    # invalidiert damit alle Caches (Replay-Plan-Key, M7-Gate, Diagnose).
    # Alt-Artefakte **ohne** das Feld behalten ihre historische ID: Ihre P
    # wurde aus den Vollpfad-Minima gezählt, sie werden nicht umgedeutet.
    decision_mode = forecast.get("decision_probability_mode")
    if decision_mode is not None:
        normalized = normalize_mode(decision_mode)
        if normalized != MODE_RAW:
            contract += f"+decision_probability={normalized}"
    return contract


def decision_probability_mode(forecast: Any) -> str:
    """Modus der Entscheidungswahrscheinlichkeit einer Veröffentlichung.

    ``raw`` (Vollpfad-Minima, historische Definition), ``decoupled``
    (Entscheidungspfad ohne ``level_offsets``/``block_residuals``) oder
    ``platt_logistic`` (entkoppelt + Platt-Kalibrierung). Nur das
    Publikationsfeld ``decision_probability_mode`` definiert den Modus;
    Altbestände ohne Feld sind ``raw`` — keine stillschweigende Umdeutung.
    """
    if not isinstance(forecast, dict):
        return MODE_RAW
    return normalize_mode(forecast.get("decision_probability_mode"))


def forecast_calibration_mode(forecast: Any) -> str:
    """Kalibrierungsmodus der veröffentlichten Pfade (``raw``/``pit_24h``/``unknown``).

    Spiegelt exakt ``app/decide.py::_forecast_calibration_state`` (B2): Nur
    eine valide aktive PIT-Hülle markiert ``pit_24h``; ein fehlerhaftes oder
    älteres Artefakt beansprucht keine A/B-Seite und fällt auf ``raw``. Ein
    leeres/fehlendes Artefakt bleibt ``unknown`` — ohne Veröffentlichung gibt
    es keine Messbedingung.
    """
    if not forecast:
        return "unknown"
    try:
        from engine.calibration import calibration_active

        if calibration_active(forecast.get("calibration")):
            return "pit_24h"
    except Exception:
        # Ein Defekt darf keine Messgruppe beanspruchen.
        return "raw"
    return "raw"


def _fuel_matches(entry_fuel: Any, fuel: Any) -> bool:
    """Regime-Eintrag gilt für die Sorte — ``None``/leer heißt alle Sorten."""
    if not entry_fuel:
        return True
    if not fuel:
        return False
    return str(entry_fuel).strip().lower() == str(fuel).strip().lower()


def _regime_stamp(entry: dict[str, Any]) -> dt.datetime | None:
    raw = entry.get("announced_local")
    if not raw:
        return None
    try:
        stamp = dt.datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=_BERLIN)
    return stamp


def regime_ref_for(
    fuel: Any, now: dt.datetime, regimes: Any
) -> tuple[str | None, bool]:
    """Drift-Bezug zum Zeitpunkt ``now``: ``(regime_ref, scenario_pending)``.

    ``regime_ref`` ist die ``announced_local``-ID der letzten **bestätigten**
    Kante (``detected``/``in_force``) für diese Sorte oder alle Sorten — die
    Resetregel der Kohorte. ``None`` = noch keine bestätigte Kante.
    ``scenario_pending`` ist True, sobald ein **angekündigtes** Szenario
    (``announced``) bekannt ist: Es verschiebt den Bezug bewusst nicht, darf
    aber nicht unbemerkt mit einer gesicherten Betriebsannahme zusammenfallen
    (Audit §3.3.6).
    """
    best: tuple[dt.datetime, str] | None = None
    scenario_pending = False
    for entry in regimes or ():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "").strip().lower()
        if status not in CONFIRMED_REGIME_STATUSES and status != "announced":
            continue
        if not _fuel_matches(entry.get("fuel"), fuel):
            continue
        stamp = _regime_stamp(entry)
        if stamp is None:
            continue
        if status == "announced":
            scenario_pending = True
            continue
        if stamp <= now and (best is None or stamp > best[0]):
            best = (stamp, str(entry.get("announced_local")))
    return (best[1] if best else None), scenario_pending


# So lange vor und nach einer Steuerkante ist „günstiger als jetzt“ kein
# Modellurteil: Vorher überspannt die 24-h-Prognose den Schritt, danach fehlen
# dem Fit noch die Tage, um ihn zu messen (``engine/regimes.py``).
PRICE_STEP_AHEAD_HOURS = 24
PRICE_STEP_SETTLING_DAYS = 3
#: Hinweis nach Ablauf der Schutzfrist: Die Steuer kam nur teilweise oder nicht
#: erkennbar an der Säule an. Sperrt nicht.
PRICE_STEP_UNSETTLED_CODE = "price_step_unsettled"


def price_step_state(
    fuel: Any,
    now: dt.datetime,
    regimes: Any,
    *,
    model_origin: dt.datetime | None = None,
    alignment: Any = None,
) -> str | None:
    """``"blocked"``, ``"unsettled"`` (Hinweis) oder ``None`` für ``now``.

    Gesperrt ist von 24 Stunden vor einer Steuerkante, gleich welchen Status,
    bis der gemessene Schritt **steht** (``alignment[].stable`` der gewählten
    Prognose, ``engine.regimes.align_regime_levels``). Bis 0.92.0 endete die
    Sperre nach drei Tagen, auch wenn der Preis noch jeden Tag weiter stieg.

    Die Uhr allein genügt nicht: Das Modell rechnet einmal am Tag.
    ``model_origin`` hält die Sperre bis zum ersten Lauf, der die nötigen Tage
    gesehen hat.

    Steht der Schritt auch nach ``REGIME_STEP_MAX_DAYS`` vollen Tagen nicht,
    endet die Sperre trotzdem: Das Modell rechnet dann mit dem gemessenen
    Niveau, und ``"unsettled"`` weist darauf hin, solange die Kante im
    Trainingsfenster liegt.

    Kohorten und Kalibrierung hängen nicht daran. Preisdeckel haben eigene
    Sperrgründe (``price_cap_*``).
    """
    from engine.regimes import REGIME_STEP_MAX_DAYS

    measured = {
        str(entry.get("announced_local")): entry
        for entry in alignment or ()
        if isinstance(entry, dict)
    }
    seen = now if model_origin is None else min(now, model_origin)
    state = None
    for entry in regimes or ():
        if not isinstance(entry, dict) or not _fuel_matches(entry.get("fuel"), fuel):
            continue
        if str(entry.get("kind") or "tax_step").strip().lower() != "tax_step":
            continue
        if not entry.get("announced_value"):
            continue
        stamp = _regime_stamp(entry)
        if stamp is None or now < stamp - dt.timedelta(hours=PRICE_STEP_AHEAD_HOURS):
            continue
        if seen < stamp + dt.timedelta(days=PRICE_STEP_SETTLING_DAYS):
            return "blocked"
        level = measured.get(str(entry.get("announced_local")))
        if level is not None and level.get("stable") is True:
            continue
        if seen < stamp + dt.timedelta(days=REGIME_STEP_MAX_DAYS + 1):
            return "blocked"
        if level is not None:
            state = "unsettled"
    return state


# Wie weit voraus / zurück ein Regime-Termin in der Oberfläche auftaucht: die
# Wochenprognose reicht 7 Tage, nach der Kante braucht das Modell Tage bis
# Wochen, bis sein Trainingsbestand das neue Niveau trägt (Detektionsfenster
# der Regime-Messung: ±14 Tage, docs/planung/REGIME.md).
REGIME_NOTICE_AHEAD_DAYS = 7
REGIME_NOTICE_BEHIND_DAYS = 14


def regime_notice_for(
    fuel: Any,
    now: dt.datetime,
    regimes: Any,
    *,
    ahead_days: int = REGIME_NOTICE_AHEAD_DAYS,
    behind_days: int = REGIME_NOTICE_BEHIND_DAYS,
) -> dict[str, Any] | None:
    """Nächster Preisniveau-Termin im Sichtfeld der Prognose — oder ``None``.

    Die Engine rechnet nicht mit dem angekündigten Betrag; sie misst den
    Schritt erst nach zwei vollen Tagen aus den Preisen
    (``engine/regimes.py``). Eine Prognose, die eine Kante überspannt, trägt
    deshalb das alte Niveau weiter, und „günstiger als jetzt“ über die Kante
    hinweg ist kein Modellurteil. Dieser Hinweis macht das für die GUI
    sichtbar, ohne an Gates oder Kohorten etwas zu ändern (A14 bleibt die
    menschliche Bestätigung).

    Rückgabe: ``at`` (UTC-ISO), ``announced_local``, ``announced_ct`` (ct/L,
    Vorzeichen = Richtung, oder ``None`` bei Cap-Markern), ``status``,
    ``phase`` (``upcoming``/``recent``) und ``days`` (Tage bis zur bzw. seit
    der Kante, ganzzahlig, ≥ 0). Cap-Einträge (``kind="price_cap"``) tragen
    zusätzlich ``kind``, ``source``, ``cap_known`` und ``message``. Bei
    mehreren Terminen gewinnt der Termin, der der Gegenwart am nächsten liegt
    — ein bevorstehender vor einem zurückliegenden.
    """
    best: tuple[tuple[int, float], dict[str, Any]] | None = None
    for entry in regimes or ():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "").strip().lower()
        if status not in CONFIRMED_REGIME_STATUSES and status != "announced":
            continue
        if not _fuel_matches(entry.get("fuel"), fuel):
            continue
        kind = str(entry.get("kind") or "tax_step").strip().lower()
        value = entry.get("announced_value")
        has_value = type(value) in (int, float) and math.isfinite(value) and value != 0
        # Cap-Marker ohne Betrag sind sichtbar (KHPV); Tax-Einträge ohne
        # brauchbaren Betrag bleiben wie bisher unsichtbar.
        if not has_value and kind != "price_cap":
            continue
        stamp = _regime_stamp(entry)
        if stamp is None:
            continue
        delta = stamp - now
        if delta >= dt.timedelta(0):
            if delta > dt.timedelta(days=ahead_days):
                continue
            phase, rank = "upcoming", 0
        else:
            if -delta > dt.timedelta(days=behind_days):
                continue
            phase, rank = "recent", 1
        item: dict[str, Any] = {
            "at": stamp.astimezone(dt.timezone.utc).isoformat(),
            "announced_local": str(entry.get("announced_local")),
            "announced_ct": float(value) if has_value else None,
            "status": status,
            "phase": phase,
            "days": int(abs(delta) / dt.timedelta(days=1)),
            "kind": kind,
            "source": str(entry.get("source") or "").strip() or None,
        }
        if kind == "price_cap":
            # Regime-Kalender kennt nur die Kante, nicht den amtlichen Cap-Wert.
            # Ein bereits angereicherter Eintrag (z. B. aus decide.py) kann
            # cap_known/cap_eur_l/message mitbringen.
            cap_known = bool(entry.get("cap_known")) if "cap_known" in entry else False
            item["cap_known"] = cap_known
            if "cap_eur_l" in entry and entry.get("cap_eur_l") is not None:
                item["cap_eur_l"] = entry.get("cap_eur_l")
            if entry.get("message"):
                item["message"] = str(entry["message"])
            elif cap_known:
                item["message"] = (
                    "Preisobergrenze (KHPV) ist im Zeitfenster — amtlicher Cap steht fest."
                )
            elif phase == "upcoming":
                item["message"] = (
                    "Preisobergrenze (KHPV) steht bevor — die Prognose kennt den "
                    "amtlichen Höchstpreis noch nicht."
                )
            else:
                item["message"] = (
                    "Preisobergrenze (KHPV) ist im Zeitfenster aktiv — Preise können "
                    "gedeckelt sein; der amtliche Cap gilt nur, wenn er eingetragen ist."
                )
        key = (rank, abs(delta.total_seconds()))
        if best is None or key < best[0]:
            best = (key, item)
    return best[1] if best else None


def normalize_gate_context(raw: Any) -> dict[str, Any]:
    """Exakt fünf Vertragsfelder; fehlende Teile werden ``unknown``, nie geraten.

    ``regime_ref`` kennt drei Zustände: ``None`` = ausdrücklich „noch keine
    bestätigte Kante“ (gilt nur für einen Kontext, der insgesamt bekannt ist),
    ``"unknown"`` = Altbestand ohne Herkunft, sonst die Kanten-ID. Ein
    unbekannter Kontext (``raw=None`` oder leeres Wort) bleibt durchgehend
    ``unknown`` — auch im ``regime_ref``.
    """
    source = raw if isinstance(raw, dict) else {}
    known = bool(source) and any(
        str(source.get(field)).strip()
        for field in GATE_CONTRACT_FIELDS
        if source.get(field) is not None
    )
    out: dict[str, Any] = {}
    for field in GATE_CONTRACT_FIELDS:
        if field == "regime_ref":
            if not known:
                out[field] = UNKNOWN
            elif "regime_ref" in source and source.get("regime_ref") is None:
                out[field] = None
            else:
                text = str(source.get("regime_ref") or "").strip()
                out[field] = text if text else UNKNOWN
            continue
        value = source.get(field)
        text = str(value).strip() if value is not None else ""
        out[field] = text if text else UNKNOWN
    return out


def gate_context_key(context: Any) -> str:
    """Stabiler, kanonischer Kohortenschlüssel (sortiertes JSON)."""
    return json.dumps(
        normalize_gate_context(context), sort_keys=True, ensure_ascii=True
    )


def same_gate_context(a: Any, b: Any) -> bool:
    """Zwei Kontexte sind nur bei exakter Vertragsgleichheit dieselbe Kohorte."""
    return gate_context_key(a) == gate_context_key(b)


def statistical_gate_context(
    forecast: Any,
    fuel: Any,
    now: dt.datetime,
    regimes: Any,
    *,
    calibration_mode: str | None = None,
) -> dict[str, Any]:
    """Vollständiger Vertragskontext einer Veröffentlichung zum Emit-Zeitpunkt.

    ``regime_ref`` und ``scenario_pending`` sind zeitabhängig — sie werden aus
    dem Emit-Zeitpunkt ``now`` abgeleitet und damit reproduzierbar (dasselbe
    ``now`` ergibt denselben Kontext).
    """
    ref, scenario_pending = regime_ref_for(fuel, now, regimes)
    mode = calibration_mode or forecast_calibration_mode(forecast)
    if mode not in CALIBRATION_MODES:
        mode = "unknown"
    context = normalize_gate_context(
        {
            "fuel": str(fuel).strip().lower() if fuel else UNKNOWN,
            "model_contract": model_contract_id(forecast),
            "calibration_mode": mode,
            "decision_contract": decision_contract_id(forecast),
            "regime_ref": ref,
        }
    )
    context["_scenario_pending"] = bool(scenario_pending)
    return context


def describe_gate_context(context: Any) -> str:
    """Kompakte deutsche Bezeichnung des Gültigkeitsbereichs (Gate-Status)."""
    ctx = normalize_gate_context(context)
    parts = [
        f"Kraftstoff {ctx['fuel']}",
        f"Modellvertrag {ctx['model_contract']}",
        f"Kalibrierung {ctx['calibration_mode']}",
        ctx["decision_contract"],
    ]
    if ctx["regime_ref"] and ctx["regime_ref"] != UNKNOWN:
        parts.append(f"Regime seit {ctx['regime_ref']}")
    elif ctx["regime_ref"] is None:
        parts.append("ohne bestätigte Regime-Kante")
    return ", ".join(parts)
