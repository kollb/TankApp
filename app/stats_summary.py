"""Stats Summary API — GET /api/v1/stats/summary (Konzept §5.5, §8.2).

Liefert die drei getrennten Schichten der TankApp-Statistik:
  - Schicht A: Markt-Labor (echter Backtest aus engine/, kein Demo)
  - Schicht B: Live-Advice (gesettelte Snapshots, Brier, M7-Gate)
  - Schicht C: Wallet (echte Tankbelege, Ersparnis, w(h)-Profil)
  - Güte-Kacheln (echte Werte aus engine/current.json, sonst null)

Wichtig: Diese API erfindet NICHTS. Fehlende Daten werden als
``error_code`` oder leerem Wert zurückgegeben, nicht durch Demo-Zahlen
ersetzt. Das schützt das Kalibrierungs-Gate (§0.4) und die
Produkt-Ehrlichkeits-Regel (Konzept §14).
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from .data import metadata
from .feedback import (
    M7_MIN_RECOMMENDATIONS,
    PROVISIONAL_MIN_RECOMMENDATIONS,
    advice_for_context,
)
from .gate_context import statistical_gate_context
from .read_state import ReadBundle, load_bundle

# O18: Die CUSUM-Schwelle kommt aus der Engine — hier stand 3,0, während
# `engine.selection.cusum_break` bei h = 2,0 flaggt. Die GUI zeigte also eine
# Schwelle, die keine Entscheidung trifft.
from engine.selection import CUSUM_THRESHOLD

UTC = dt.timezone.utc


# Provider-Hook für die Engine-Veröffentlichung. Wird in
# evaluate_stats_summary() je Request auf die echte settings-gebundene
# Funktion gesetzt. Das verhindert einen circular import (data ↔ stats_summary)
# und macht die Funktion für Tests überschreibbar.
def _publication_provider() -> dict:
    return {}


def set_publication_provider(fn) -> None:
    """Tests / app/data.py können hier den echten publication(settings)-Wrapper einsetzen."""
    global _publication_provider
    _publication_provider = fn


def _read_publication() -> dict:
    """**Ein** Lesevorgang je Anfrage (O23).

    Drei Baufunktionen brauchen dieselbe Veröffentlichung (Backtest,
    Güte-Kacheln, Live-Phase); vorher rief jede den Provider selbst auf und
    parste die Datei damit dreimal je ``/stats/summary``. Der Provider bleibt
    der einzige Zugang — ``app/data.py`` setzt ihn auf das memoisierte
    ``publication(settings)``, ein circular import entsteht dadurch nicht.
    """
    pub = _publication_provider()
    return pub if isinstance(pub, dict) else {}


# O21: ε hat keine Profil-Quelle (die Engine kennt keine ε-Voreinstellung),
# deshalb bleibt 1,0 ct/L der **benannte** Default — aber er steht jetzt in
# jedem Score-Block, statt still mitzurechnen.
DEFAULT_EPS = 1.0
DEFAULT_LITERS = 40.0


def _empty_backtest() -> dict[str, Any]:
    """Struktur des leeren Backtest-Felds — UI kann Felder abfragen ohne Fehler.

    Zähler sind null (nicht 0,0): 0,00 € sähe nach gemessener Null aus,
    tatsächlich wurde nichts gemessen.
    """
    return {
        "daysTrain": None,
        "daysEval": None,
        "decisionHour": 12,
        "defaultEps": DEFAULT_EPS,
        "defaultLiters": DEFAULT_LITERS,
        "litersSource": "default",
        "days": [],
        "stations": [],
        "stationScores": [],
        "totals": {
            "smart": None,
            "commit": None,
            "best": None,
            "regretEur": None,
            "n": 0,
            "hitFreq": None,
            "pAvg": None,
            "potShare": None,
        },
        "calibration": [],
        "evalRows": {},
        "models": {},
        "p8Series": {},
        "scan": {"eps": [], "commitEur": [], "smartEur": [], "waits": []},
        "contract": {
            "strategy_id": "backtest-threshold-v1",
            "strategy_saving_eur": None,
            "realized_policy_delta_eur": None,
            "oracle_lower_bound_eur": None,
            "potential_is_expectation": False,
            "oracle_reachable": False,
        },
        "error_code": "backtest_not_available",
    }


def _score_rows(
    rows: list[dict[str, Any]],
    eps: float,
    liters: float,
    *,
    include_contract: bool = False,
) -> dict[str, Any]:
    """Server-Spiegel von web/src/data.ts scoreRows (gleiche Formeln).

    wait = mu ≥ eps; hit = (s > 0) bei wait, (s ≤ 0) bei now;
    smart = Ersparnis nur bei korrektem wait; commit = gebuchte Ersparnis;
    regret = best − smart. p ist null, solange die Engine kein P-Modell hat.
    """
    n_wait = hit_wait = n_now = hit_now = 0
    sum_smart = sum_commit = sum_best = sum_regret = 0.0
    sum_p = 0.0
    n_p = 0
    s_pos = 0
    for r in rows:
        mu = float(r.get("mu") or 0.0)
        s = float(r.get("s") or 0.0)
        best = float(r.get("best") or 0.0)
        wait = mu >= eps
        hit = (s > 0) if wait else (s <= 0)
        if wait:
            n_wait += 1
            hit_wait += 1 if hit else 0
            smart_ct = max(s, 0.0)
            commit_ct = s
        else:
            n_now += 1
            hit_now += 1 if hit else 0
            smart_ct = 0.0
            commit_ct = 0.0
        sum_smart += smart_ct
        sum_commit += commit_ct
        sum_best += max(best, 0.0)
        sum_regret += max(best - smart_ct, 0.0)
        p = r.get("p")
        if p is not None:
            try:
                sum_p += float(p)
                n_p += 1
            except (TypeError, ValueError):
                pass
        if s > 0:
            s_pos += 1
    n = len(rows)

    def to_eur(ct: float) -> float:
        return round((ct / 100.0) * liters, 2)

    result = {
        # O21: Die Parameter gehören zur Zahl. „+12,40 €“ ohneTankmenge und
        # Schwelle ist keine Aussage — beide stehen jetzt je Score-Block dabei.
        "eps": eps,
        "liters": liters,
        "n": n,
        "n_wait": n_wait,
        "hit_wait": round(hit_wait / n_wait, 4) if n_wait else None,
        "n_now": n_now,
        "hit_now": round(hit_now / n_now, 4) if n_now else None,
        "sum_smart_eur": to_eur(sum_smart),
        "sum_commit_eur": to_eur(sum_commit),
        "sum_best_eur": to_eur(sum_best),
        "avg_regret_ct": round(sum_regret / n, 3) if n else 0.0,
        "avg_regret_eur": round(to_eur(sum_regret) / n, 3) if n else 0.0,
        "p_avg": round(sum_p / n_p, 4) if n_p else None,
        "hit_freq": round(s_pos / n, 4) if n else 0.0,
        "pot_share": round(sum_smart / sum_best, 4)
        if sum_best > 0
        else (0.0 if n else None),
    }
    if include_contract:
        # A21-B4.4: compatible aliases with an explicit semantic contract.
        result.update(
            strategy_saving_eur=to_eur(sum_smart),
            realized_policy_delta_eur=to_eur(sum_commit),
            oracle_lower_bound_eur=to_eur(sum_best),
            potential_is_expectation=False,
            oracle_reachable=False,
        )
    return result


def _build_backtest_from_publication(
    metas: dict,
    target_city: str | None,
    pub: dict | None = None,
    liters: float | None = None,
    liters_source: str = "default",
) -> dict[str, Any]:
    """Baut das Backtest-Feld aus der Engine-Veröffentlichung (runtime/engine/current.json).

    Die Engine schreibt dort je Station ``metrics`` (mae_ct, mase, picp95_pct)
    und ``backtest_days``. Wenn keine Veröffentlichung existiert oder die
    Engine-Fits fehlen, wird das leere Backtest-Feld zurückgegeben — keine
    Demo-Daten, keine erfundenen Bewertungen.
    """
    # publication(settings) braucht das Settings-Objekt, nicht metas — der
    # Aufrufer (evaluate_stats_summary) reicht das einmal gelesene Bundle
    # durch (O23); ohne Angabe gilt der Provider (Tests, Einzelaufrufe).
    if pub is None:
        pub = _read_publication()
    if not pub or not pub.get("forecasts"):
        return _empty_backtest()

    rows = [r for r in pub.get("forecasts", []) if r.get("metrics")]
    if not rows:
        return _empty_backtest()

    # Stationen, die tatsächlich einen Backtest haben
    stations_info: list[dict[str, Any]] = []
    station_scores: list[dict[str, Any]] = []
    eval_rows: dict[str, list[dict[str, Any]]] = {}

    backtest_days = rows[0].get("backtest_days", 7) or 7
    train_days = rows[0].get("train_days") or 42
    decision_hour = rows[0].get("decision_hour", 12) or 12
    default_eps = DEFAULT_EPS
    # O21: eine Tankmenge aus dem Profil — nicht mehr fest 40 L neben einer
    # GUI, die mit der persönlichen Menge rechnet.
    default_liters = float(liters) if liters is not None else DEFAULT_LITERS
    all_eval: list[dict[str, Any]] = []

    for row in rows:
        if target_city and row.get("city") != target_city:
            continue
        sid = row.get("station_id", "")
        city = row.get("city", "")
        meta = metas.get((city, sid), {})
        name = meta.get("name") or sid
        brand = meta.get("brand") or ""
        metrics = row.get("metrics") or {}

        stations_info.append(
            {
                "id": sid,
                "city": city,
                "name": name,
                "brand": brand,
                "lat": meta.get("lat"),
                "lon": meta.get("lon"),
                "dist_km": meta.get("dist_km"),
            }
        )

        # Echte Entscheidungszeilen der Engine zum Tages-Anker (Schicht A).
        station_rows = [
            {
                "day": r.get("day"),
                "cls": r.get("cls", 0),
                "mu": r.get("mu"),
                "p": r.get("p"),
                "s": r.get("s"),
                "best": r.get("best"),
                "predHour": r.get("predHour"),
                "curve": r.get("curve") or [],
            }
            for r in (row.get("decision_rows") or [])
            if r.get("mu") is not None and r.get("s") is not None
        ]
        eval_rows[sid] = station_rows
        all_eval.extend(station_rows)

        # Reale Engine-Metriken (MAE, MASE, PICP) + Entscheidungs-Scores.
        score = _score_rows(
            station_rows, default_eps, default_liters, include_contract=True
        )
        station_scores.append(
            {
                "station_id": sid,
                "name": name,
                "brand": brand,
                "city": city,
                "mae_ct": metrics.get("mae_ct"),
                "mase": metrics.get("mase"),
                "picp_95": metrics.get("picp95_pct"),
                **score,
            }
        )

    total_score = _score_rows(
        all_eval, default_eps, default_liters, include_contract=True
    )
    n_total = total_score["n"]
    totals_mae_ct = _safe_median([s["mae_ct"] for s in station_scores])
    totals: dict[str, Any] = {
        "smart": total_score["sum_smart_eur"] if n_total else None,
        "commit": total_score["sum_commit_eur"] if n_total else None,
        "best": total_score["sum_best_eur"] if n_total else None,
        "strategy_saving_eur": total_score["strategy_saving_eur"] if n_total else None,
        "realized_policy_delta_eur": total_score["realized_policy_delta_eur"]
        if n_total
        else None,
        "oracle_lower_bound_eur": total_score["oracle_lower_bound_eur"]
        if n_total
        else None,
        "potential_is_expectation": False,
        "oracle_reachable": False,
        "regretEur": total_score["avg_regret_eur"] if n_total else None,
        "n": n_total,
        "hitFreq": total_score["hit_freq"] if n_total else None,
        "pAvg": total_score["p_avg"],
        "potShare": total_score["pot_share"],
        "mae_ct": totals_mae_ct,
        "provisional": bool(
            totals_mae_ct is not None and n_total < M7_MIN_RECOMMENDATIONS
        ),
        "mase": _safe_median([s["mase"] for s in station_scores]),
        "picp_95": _safe_median([s["picp_95"] for s in station_scores]),
    }

    return {
        "daysTrain": train_days,
        "daysEval": backtest_days,
        "decisionHour": decision_hour,
        "defaultEps": default_eps,
        "defaultLiters": default_liters,
        "litersSource": liters_source,
        "days": sorted({r["day"] for r in all_eval if r.get("day")}),
        "stations": stations_info,
        "stationScores": station_scores,
        "totals": totals,
        # calibration/models/p8Series/scan: kein P-/Form-Modell in der Engine —
        # ehrlich leer, bis die Engine sie liefert (Konzept §6, offen).
        "calibration": [],
        "evalRows": eval_rows,
        "models": {},
        "p8Series": {},
        "scan": {"eps": [], "commitEur": [], "smartEur": [], "waits": []},
        "source": "engine",
        "published_at": pub.get("published_at"),
    }


def _safe_median(values: list) -> float | None:
    """Median über nicht-None-Werte; None wenn alle None/empty."""
    clean = [v for v in values if v is not None]
    if not clean:
        return None
    s = sorted(clean)
    n = len(s)
    if n % 2 == 1:
        return s[n // 2]
    return round((s[n // 2 - 1] + s[n // 2]) / 2, 4)


def _quality_metrics_from_publication(pub: dict | None = None) -> dict[str, Any]:
    """Liest reale Engine-Qualitäts-Metriken aus dem publizierten Bundle.

    Liefert ``None`` für alle Felder, wenn keine Engine-Veröffentlichung
    existiert. Das ist explizit — die GUI darf keine Demo-Zahlen
    anzeigen, sondern soll "noch keine Daten" rendern.
    """
    if pub is None:
        pub = _read_publication()
    if not pub or not pub.get("forecasts"):
        return {
            "top3_hit_rate": None,
            "mase_sprungfrei": None,
            "picp_95": None,
            "cusum_drift": {
                "status": "unknown",
                "max_cusum": None,
                "threshold": CUSUM_THRESHOLD,
            },
        }
    rows = [r for r in pub.get("forecasts", []) if r.get("metrics")]
    if not rows:
        return {
            "top3_hit_rate": None,
            "mase_sprungfrei": None,
            "picp_95": None,
            "cusum_drift": {
                "status": "unknown",
                "max_cusum": None,
                "threshold": CUSUM_THRESHOLD,
            },
        }
    picp = _safe_median([r["metrics"].get("picp95_pct") for r in rows])
    return {
        # top3_hit_rate: erst aus echtem Backtest/Settlement (Konzept §6, offen).
        "top3_hit_rate": None,
        # mase_sprungfrei: die Engine berechnet bewusst keine sprungfreie MASE
        # (engine/backtest.py: kein Ad-hoc-Sprunglabel) — die Gesamt-MASE hier
        # zu zeigen wäre Etikettenschwindel.
        "mase_sprungfrei": None,
        "picp_95": picp,
        "cusum_drift": {
            "status": "unknown",
            "max_cusum": None,
            "threshold": CUSUM_THRESHOLD,
        },
    }


def _int_or_none(value: Any) -> int | None:
    """Nicht-negative Ganzzahl aus einem Publikationsfeld; sonst ``None``.

    Ein fehlender Zähler wird zu ``None`` und nicht zu 0: „0 bewertete Tage“
    wäre eine Aussage, die niemand getroffen hat (§0.4).
    """
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _live_phase_from_publication(pub: dict | None = None) -> dict[str, Any] | None:
    """Übergangsregel (bewertete Live-Tage) aus der Engine-Veröffentlichung.

    Gezählt wird pro Station/Kraftstoff aus ``runtime/engine/current.json`` →
    ``policies`` (engine/bootstrap.py): vollständige Kalendertage mit
    Tagesabdeckung ≥ Zielwert. Der aktuelle (angebrochene) Tag zählt nicht,
    die Zahl ist also der Datenstand des letzten Modell-Laufs (``as_of``) —
    kein Browser-Tag und kein Countdown, der von selbst weiterläuft.

    ``None`` wenn nichts publiziert ist: die GUI zeigt dann „noch keine
    Live-Abdeckungsdaten“ statt einer erfundenen Tageszahl. Die Schwelle
    kommt aus der Engine (Default 90 Tage), nicht aus der Oberfläche.
    """
    if pub is None:
        pub = _read_publication()
    rows = [p for p in (pub.get("policies") or []) if isinstance(p, dict)]
    if not rows:
        return None
    good = [
        value
        for value in (_int_or_none(r.get("good_complete_live_days")) for r in rows)
        if value is not None
    ]
    required = {
        value
        for value in (_int_or_none(r.get("required_complete_live_days")) for r in rows)
        if value is not None
    }
    # Uneinheitliche Schwellen (gemischte Konfigurationen) lassen sich nicht zu
    # einem ehrlichen Nenner verdichten — lieber keine Zahl als eine falsche.
    if not good or len(required) != 1:
        return None
    need = required.pop()
    if need <= 0:
        return None
    # Die schwächste Station entscheidet: live_only gilt erst, wenn jede
    # Station die vollständige Tagesabdeckung erreicht hat.
    worst = min(good)
    coverage = {
        r.get("min_daily_coverage")
        for r in rows
        if isinstance(r.get("min_daily_coverage"), (int, float))
    }
    return {
        "as_of": pub.get("published_at"),
        "stations": len(rows),
        "good_complete_days": worst,
        "best_complete_days": max(good),
        "required_complete_days": need,
        "days_missing": max(0, need - worst),
        "min_daily_coverage": min(coverage) if len(coverage) == 1 else None,
        "live_only_stations": sum(1 for r in rows if r.get("mode") == "live_only"),
        "complete": worst >= need,
    }


def evaluate_stats_summary(
    live_data, params: dict[str, Any], read: ReadBundle | None = None
) -> dict[str, Any]:
    """Drei-Schichten-Statistik ohne Demo-Daten.

    Felder, die noch nicht aus echten Daten abgeleitet werden können, sind
    ``None`` (statt fester Demo-Werte). Das ist die ehrliche Form: die
    Web-GUI zeigt "—" oder "noch keine Daten" und keine erfundenen
    Zahlen, solange die Engine nicht läuft.
    """
    fuel = (params.get("fuel") or "e10").lower()
    city = params.get("city")

    metas, problem = metadata(live_data.settings)
    # O23: Die Veröffentlichung wird **einmal** gelesen und an die drei
    # Baufunktionen weitergereicht — vorher parste jede der drei die Datei.
    pub = _read_publication()

    # O21: eine Tankmenge für alle Euro-Kennzahlen — die des aktiven Profils.
    # Vorher rechnete der Server-Score fest mit 40 L, während die GUI mit der
    # persönlichen Menge rechnete: zwei Zahlen nebeneinander, die nicht
    # dieselbe Frage beantworten.
    from .profiles import active_liters
    from .profiles import load_store as load_profile_store

    profile_liters, liters_source = active_liters(
        load_profile_store(live_data.settings)
    )

    # Schicht A: Backtest — aus engine/current.json, sonst leer
    if problem:
        backtest = _empty_backtest()
        backtest["error_code"] = problem
        backtest["defaultLiters"] = profile_liters
        backtest["litersSource"] = liters_source
    else:
        backtest = _build_backtest_from_publication(
            metas, city, pub, liters=profile_liters, liters_source=liters_source
        )

    # Schicht B & C: Live-Advice & Wallet (immer echt, nie Demo).
    # A21-B2.2 (#203): aus dem gemeinsamen Lesezustand der Revision — die
    # Spans ``ledger``/``advice``/``wallet`` entstehen dort, und ``/overview``
    # teilt genau dieses Ergebnis mit ``decide`` (dieselben Dicts, dieselben
    # Schwellen, ein Stand).
    bundle = read or load_bundle(live_data.settings, live_data.clock())
    live_advice = bundle.advice
    wallet = bundle.wallet
    thresholds, tuning = bundle.thresholds, bundle.tuning

    # A21-B5.1 (#211): Die M7-Kachel zeigt die Güte im Gültigkeitsbereich
    # der angefragten Sorte **und** der aktuellen Veröffentlichung — nicht
    # still über alle Vertragskohorten gemischt. Die historische Gesamtgüte
    # bleibt in ``live_advice.gate_cohorts``/``brier_all_*`` sichtbar; ohne
    # Veröffentlichung bleibt die automatische Auswahl des Lesezustands.
    gate_source = live_advice.get("gate_context_source", "current")
    forecast_rows = [
        row
        for row in (pub.get("forecasts") or [])
        if isinstance(row, dict) and str(row.get("fuel") or "").strip().lower() == fuel
    ]
    if forecast_rows:
        live_advice = advice_for_context(
            live_advice,
            statistical_gate_context(
                forecast_rows[0],
                fuel,
                live_data.clock(),
                getattr(live_data.settings, "regimes", ()) or (),
            ),
        )
        gate_source = "requested"

    # Güte-Kacheln: aus engine/current.json + vorläufige Metriken (n >= 5)
    quality_metrics = _quality_metrics_from_publication(pub)
    bt_totals = backtest.get("totals") or {}
    bt_mae = bt_totals.get("mae_ct")
    bt_n = bt_totals.get("n") or 0
    if bt_mae is not None:
        qm_mae_ct = bt_mae
    else:
        qm_mae_ct = live_advice.get("mae_ct")
    qm_brier = live_advice.get("brier_score")
    gate_n_val = int(live_advice.get("gate_n") or 0)
    effective_sample_n = max(
        gate_n_val,
        int(live_advice.get("n_brier") or 0)
        if int(live_advice.get("n_brier") or 0) >= PROVISIONAL_MIN_RECOMMENDATIONS
        else 0,
        int(bt_n) if bt_mae is not None else 0,
    )
    qm_provisional = bool(
        (qm_mae_ct is not None or qm_brier is not None)
        and effective_sample_n < M7_MIN_RECOMMENDATIONS
    )
    quality_metrics["mae_ct"] = qm_mae_ct
    quality_metrics["brier_score"] = qm_brier
    quality_metrics["provisional"] = qm_provisional

    # Live-Abdeckung (Übergangsregel): aus den publizierten Policies, sonst None.
    # Die GUI darf daraus keinen Kalender-Countdown ableiten, wenn die Engine
    # nichts geliefert hat — fehlende Daten bleiben fehlende Daten.
    live_phase = _live_phase_from_publication(pub)

    estimated_days_remaining = live_advice.get("estimated_days_remaining")
    raw_gate_ctx = live_advice.get("gate_context")
    gate_context_out = (
        {**raw_gate_ctx, "estimated_days_remaining": estimated_days_remaining}
        if isinstance(raw_gate_ctx, dict)
        else raw_gate_ctx
    )

    return {
        "generated_at": live_data.clock().isoformat(),
        "fuel": fuel,
        "city": city,
        "backtest": backtest,
        "benefit_contract": {
            "version": 1,
            "strategy_id": "backtest-threshold-v1",
            "ranking_metric": "median_q50_day_forecast",
            "strategy_saving_metric": "realized_threshold_policy_saving",
            "potential_metric": "clipped_positive_strategy_saving",
            "oracle_metric": "realized_day_minimum_lower_bound",
            "potential_is_expectation": False,
            "loss_side": "realized_policy_delta_eur",
            "oracle_reachable": False,
            "liters": profile_liters,
            "liters_source": liters_source,
        },
        "live_advice": live_advice,
        "wallet": wallet,
        "threshold_tuning": tuning,
        "thresholds": thresholds,
        "quality_metrics": quality_metrics,
        "live_phase": live_phase,
        "calibrated": live_advice.get("calibrated", False),
        # A21-B5.1: Gültigkeitsbereich der M7-Kachel — historische Güte,
        # Vertragsfreigabe und Aktionsfreigabe bleiben getrennt benannt.
        "gate_context": gate_context_out,
        "gate_context_source": gate_source,
        "estimated_days_remaining": estimated_days_remaining,
        "decision_ready": False,
        "error_code": None,
    }
