"""Rolling origins, strictly past-only fits, real open observations as truth."""

from dataclasses import replace

import numpy as np
import pandas as pd

from .config import Config
from .data import PriceSeries, dst_transition_days, local_day_hours, scheduled
from .models import (
    QUANTILES,
    fit,
    predict,
    utc_time,
    wall_clock_hour,
)
from .regimes import (
    break_summary,
    breaks_within,
    distorting_breaks,
    regime_breaks_utc,
)

PENDING = [
    "M3-Zweitmodell (ETS/Local-Level) und inverse-MASE-Ensemble",
    "CUSUM-Sprungtage und gesonderte MASE-Abnahme sprungfreier Tage",
    "Out-of-sample-Kalibrierung / ACI nach ausreichender Live-Historie",
    "Echt-Daten-Abnahme aller M3-Kriterien auf NAS/PC",
]

# Horizont-Vertrag (M1): ``horizon_hours`` in den Backtest-Zeilen ist der
# **Vorlauf des Zieltags** — die Stunden vom Prognose-Origin bis zum Beginn
# des bewerteten Fensters —, nicht die Fensterlänge. Jedes bewertete Fenster
# ist 24 h lang; sie unterscheiden sich nur im Vorlauf:
#   * ``DAILY_LEAD_HOURS = 0``: das klassische Tagesfenster [origin, +24 h).
#     Das ist die Prognose, die live veröffentlicht und 24-h-rekalibriert
#     wird (die Hülle heißt nach der *Fensterlänge* ``24h``).
#   * ``HORIZON_HOURS = (72, 168)``: dieselben 24-h-Fenster am Anfang des
#     +3-d- bzw. +7-d-Horizonts (Konzept §3.4) — eigene Vorhersage-
#     verteilung, eigene Messung, nie Teil der 24-h-Kurve.
# Vorlauf (0/72/168) und Fensterlänge (immer 24 h) sind damit getrennt und
# eindeutig; vorher selektierte der NAS-Kandidat ``horizon_hours == 24`` und
# bekam null Zeilen, weil der Produzent für das Tagesfenster 0 schreibt.
DAILY_LEAD_HOURS = 0

# Mehrtage-Backtests (Konzept §3.4): zusätzlich zum 24-h-Tag je Origin wird
# das 24-h-Fenster am Anfang des +3-d- bzw. +7-d-Horizonts bewertet.
HORIZON_HOURS = (72, 168)

# Rolling-PICP je Station (Konzept §3.3.3): 7-Tage-Fenster, nominal 95 %.
# Grün ≥ nominal − 2 pp, gelb ≥ nominal − 5 pp, rot darunter → §4.4-Modus.
# O4 (0.45.0): Die Fallzahl sind Tage mit bewerteten Punkten, nicht
# 5-Minuten-Punkte — 3 volle Tage minimum, wie der Kommentar der alten
# Punktschwelle (72) es meinte.
ROLLING_PICP_WINDOW_DAYS = 7
ROLLING_PICP_NOMINAL_PCT = 95.0
ROLLING_PICP_MIN_DAYS = 3
# O4: Halbe Hysterese-Breite des Badge-Wechsels in Prozentpunkten — halber
# Schwellenabstand (Grün/Gelb liegen 3 pp auseinander). Der Wechsel über eine
# Schwelle braucht 1,5 pp Abstand jenseits der Schwelle; Rauschen allein kippt
# das Badge nicht. Bewusst kein noise_band-Muster (app/thresholds.py): Bei
# n = 7 Tagen wäre 2σ ≈ ±22 pp — größer als jeder Schwellenabstand, das Badge
# würde als Latch kleben (insbesondere Rot → permanente §4.4-Blockade).
ROLLING_PICP_HYSTERESIS_PP = 1.5

# Issue 47: asymmetrischer Pinball-Loss. Warten in eine Preiserhöhung
# (tatsächlich teurer als prognostiziert) kostet Vertrauen; 2 ct zu früh
# tanken schmerzt weniger. Mit τ=0,75 wird Unterschätzung des Preises
# (actual > q50) dreimal so stark bestraft wie Überschätzung:
#   L = τ·(y−q) falls y ≥ q, sonst (1−τ)·(q−y).
PINBALL_TAU_ASYM = 0.75


# B0 (Befund Teil 4, §5.7): PIT-Paare. Für jeden bewerteten Punkt der
# Mittelrang der Beobachtung unter den Bootstrap-Pfaden — bei perfekter
# Kalibrierung gleichverteilt auf [0, 1]. Der Bericht verdichtet sie je
# Station und Horizont zu einem Histogramm mit 40 Klassen à 0,025 (die
# veröffentlichten Quantilstufen 2,5/10/50/90/97,5 % liegen genau auf
# Klassengrenzen) und zur Abdeckung je Stufe. Die Paare selbst stehen als
# Spalte ``pit`` in den Vorhersagezeilen (predictions.csv.gz).
PIT_BINS = 40
PIT_METHOD = "mid_rank_of_actual_among_bootstrap_paths"


def pit_values(paths: np.ndarray, actual: np.ndarray) -> np.ndarray:
    """Mittelrang-PIT je Spalte: (#Pfade < y + ½·#Pfade = y) / #endliche Pfade.

    ``paths`` hat die Form (n_pfade, n_punkte), ``actual`` (n_punkte,).
    Punkte ohne endlichen Pfad oder ohne Beobachtung bekommen NaN. Der
    Mittelrang ist die randomisierungsfreie Wahl für die diskrete Bootstrap-
    Verteilung (Bindungen zählen halb) — dieselbe Zahl in jedem Lauf.
    """
    paths = np.asarray(paths, dtype=float)
    actual = np.asarray(actual, dtype=float)
    if paths.ndim != 2 or paths.shape[1] != actual.shape[0]:
        raise ValueError("pit_values: Pfade (n, k) und Beobachtungen (k,) erwartet.")
    finite = np.isfinite(paths)
    count = finite.sum(axis=0)
    with np.errstate(invalid="ignore"):
        below = (finite & (paths < actual)).sum(axis=0)
        equal = (finite & (paths == actual)).sum(axis=0)
    out = np.full(actual.shape, np.nan)
    ok = (count > 0) & np.isfinite(actual)
    out[ok] = (below[ok] + 0.5 * equal[ok]) / count[ok]
    return out


def pit_summary(pit: np.ndarray) -> dict:
    """Histogramm (40 × 0,025) und Abdeckung je veröffentlichter Quantilstufe.

    ``coverage[q]`` ist der Anteil der Punkte mit PIT ≤ q — kalibriert wäre
    er gleich q. ``interval_95`` ist der Anteil in (0,025, 0,975], also die
    PIT-Fassung der PICP.
    """
    values = np.asarray(pit, dtype=float)
    values = values[np.isfinite(values)]
    n = int(values.size)
    if n == 0:
        return {
            "n": 0,
            "bins": PIT_BINS,
            "bin_width": 1.0 / PIT_BINS,
            "histogram": [0] * PIT_BINS,
            "coverage": {f"{q:g}": None for q in QUANTILES},
            "interval_95": None,
            "mean": None,
        }
    edges = np.linspace(0.0, 1.0, PIT_BINS + 1)
    histogram, _ = np.histogram(np.clip(values, 0.0, 1.0), bins=edges)
    return {
        "n": n,
        "bins": PIT_BINS,
        "bin_width": 1.0 / PIT_BINS,
        "histogram": [int(count) for count in histogram],
        "coverage": {
            f"{q:g}": round(float(np.mean(values <= q)), 4) for q in QUANTILES
        },
        "interval_95": round(
            float(np.mean((values > QUANTILES[0]) & (values <= QUANTILES[-1]))), 4
        ),
        "mean": round(float(values.mean()), 4),
    }


def pit_report(
    rows: pd.DataFrame,
    horizon_rows: dict[int, pd.DataFrame],
    series: list[PriceSeries],
) -> dict:
    """PIT-Block des Berichts: je Station, je Horizont, ``all`` und
    ``break_free`` (Punkte, deren Fenster keine Regime-Kante überspannt)."""
    frames = {"24h": rows}
    for hours, frame in horizon_rows.items():
        frames[f"{hours}h"] = frame
    stations = []
    for item in series:
        horizons = {}
        for label, frame in frames.items():
            if len(frame):
                subset = frame.loc[
                    (frame.city == item.city)
                    & (frame.station_id == item.station_id)
                    & (frame.fuel == item.fuel)
                ]
                pit = subset.pit.to_numpy(dtype=float)
                free = ~subset.regime_break_spanned.to_numpy(dtype=bool)
            else:
                pit = np.array([], dtype=float)
                free = np.array([], dtype=bool)
            horizons[label] = {
                "all": pit_summary(pit),
                "break_free": pit_summary(pit[free]),
            }
        stations.append({**item.identity(), "horizons": horizons})
    return {
        "method": PIT_METHOD,
        "bins": PIT_BINS,
        "levels": list(QUANTILES),
        "note": (
            "PIT = Mittelrang der Beobachtung unter den Bootstrap-Pfaden; "
            "kalibriert wäre das Histogramm flach und coverage[q] = q. "
            "break_free lässt Punkte weg, deren Trainings- oder "
            "Bewertungsfenster eine deklarierte Regime-Kante überspannt."
        ),
        "stations": stations,
    }


def pinball_loss(actual, forecast, tau: float = PINBALL_TAU_ASYM):
    """Pinball-Verlust je Punkt (gleiche Einheit wie die Preise).

    Für τ=0,5 symmetrisch (0,5·|Fehler|); für τ>0,5 wird Unterschätzung
    (actual > forecast) stärker bestraft.
    """
    diff = np.asarray(actual, dtype=float) - np.asarray(forecast, dtype=float)
    return np.where(diff >= 0, tau * diff, (tau - 1.0) * diff)


def metrics(rows: pd.DataFrame) -> dict:
    if rows.empty:
        return {
            "points": 0,
            "mae_ct": None,
            "rmse_ct": None,
            "mase": None,
            "mase_points": 0,
            "mase_none_reason": "no_scored_points",
            "smape_pct": None,
            "pinball50_ct": None,
            "naive_pinball50_ct": None,
            "pinball_asym_ct": None,
            "naive_pinball_asym_ct": None,
            "picp95_pct": None,
            "mpiw95_ct": None,
        }
    error = rows.actual - rows.q50
    scaled = error.abs() / rows.mase_scale
    mase_points = int(scaled.notna().sum())
    # H5: kein stilles „None“. Ist MASE nicht bestimmbar, steht der Grund im
    # selben Feld wie die Zahl: keine bewerteten Punkte oder undefinierte
    # saisonale Skala (konstante Trainingsreihe).
    mase_none_reason = (
        None
        if mase_points
        else ("no_scored_points" if rows.empty else "naive_scale_undefined")
    )
    return {
        "points": len(rows),
        "mae_ct": 100 * float(error.abs().mean()),
        "rmse_ct": 100 * float(np.sqrt((error**2).mean())),
        "mase": float(scaled.mean()) if mase_points else None,
        "mase_points": mase_points,
        "mase_none_reason": mase_none_reason,
        "smape_pct": float(
            (200 * error.abs() / (rows.actual.abs() + rows.q50.abs())).mean()
        ),
        "pinball50_ct": 50 * float(error.abs().mean()),
        "naive_pinball50_ct": 50 * float((rows.actual - rows.naive).abs().mean()),
        "pinball_asym_ct": 100 * float(pinball_loss(rows.actual, rows.q50).mean()),
        "naive_pinball_asym_ct": 100
        * float(pinball_loss(rows.actual, rows.naive).mean()),
        "picp95_pct": 100
        * float(((rows.actual >= rows.q025) & (rows.actual <= rows.q975)).mean()),
        "mpiw95_ct": 100 * float((rows.q975 - rows.q025).mean()),
    }


def truncate_series(item: PriceSeries, end_utc: pd.Timestamp) -> PriceSeries:
    """Kopie der Reihe mit Raster strikt vor ``end_utc`` (exklusives Ende).

    Alles, was ein Backtest mit Ende ``end`` lesen darf. Kein Umbau der
    Daten — nur ein Zuschnitt; ``hampel_removed`` bleibt der Wert der
    vollen Reihe (Diagnostik, fließt nicht in den Bericht).
    """
    frame = item.frame
    if len(frame) and frame.index[-1] >= end_utc:
        frame = frame.loc[frame.index < end_utc]
    return replace(item, frame=frame)


def last_complete_day(series: list[PriceSeries], cfg: Config) -> pd.Timestamp:
    # Use a shared cutoff, not a different period for every station. Stations
    # whose data ended earlier get explicit missing folds, not flattering tests.
    last = max(item.frame.index.max() for item in series) + pd.Timedelta(
        minutes=cfg.step_minutes
    )
    return last.tz_convert(cfg.timezone).normalize()


DECISION_HOUR = 12
DECISION_THETA_CT = 1.0


def decision_row(
    truth: pd.DataFrame,
    forecast: pd.DataFrame,
    target: pd.DatetimeIndex,
    local_origin: pd.Timestamp,
    timezone: str,
    decision_hour: int = DECISION_HOUR,
) -> dict | None:
    """Eine Entscheidungszeile zum Tages-Anker (Konzept §6, Schicht A).

    Entscheidungsregel wie im Live-Betrieb: Zur Ankerstunde Ortszeit gilt der
    zuletzt beobachtete Preis als Anker; der Mitternachts-Fit (reines
    Vergangenheits-Training, identisch zum Produktiv-Regime mit nächtlichem
    Fit) liefert die Tageserwartung. Bewertet gegen realisierte offene Preise.
    None, wenn der Tag nicht entscheidbar ist (kein Anker, keine Erwartung
    oder keine Realisierung nach dem Anker) — solche Tage werden gezählt,
    nicht erfunden.

    Der Anker ist ``cfg.decision_hour`` (Default 12): Anhebungen gibt es nur
    mittags (12-Uhr-Regel) — um 12 Uhr weiß der hypothetische Entscheid, ob
    es heute teurer wurde; um 8 Uhr fehlt ihm genau diese Information.
    """
    if len(target) == 0:
        return None
    # M3: Anker auf echtem lokalem Mittag konstruieren (Wanduhr), nicht als
    # „Mitternacht + decision_hour verstrichene Stunden“ — sonst liegt der
    # Entscheidungs-Anker an 23-/25-Stunden-Tagen um eine Stunde daneben.
    cutoff = wall_clock_hour(local_origin, decision_hour).tz_convert("UTC")
    before = target <= cutoff
    after = target > cutoff
    if not bool(after.any()):
        return None
    anchor_sel = truth.loc[before & truth.observed, "price"].dropna()
    if anchor_sel.empty:
        return None
    expected_sel = forecast.loc[after, "q50"].dropna()
    if expected_sel.empty:
        return None
    realized_sel = truth.loc[after & truth.observed, "price"].dropna()
    if realized_sel.empty:
        return None
    anchor_price = float(anchor_sel.iloc[-1])
    exp_min = float(expected_sel.min())
    real_min = float(realized_sel.min())
    pred_ts = expected_sel.idxmin()
    pred_local = pd.Timestamp(pred_ts).tz_convert(timezone)
    pred_hour = round(pred_local.hour + pred_local.minute / 60.0, 2)
    mu = round((anchor_price - exp_min) * 100.0, 2)
    saving = round((anchor_price - real_min) * 100.0, 2)
    # Tageskurve der Erwartung (ct vs. Tages-Anker, x = Berlin-Stunde) fürs Labor.
    curve = []
    for ts, q50 in expected_sel.items():
        local = pd.Timestamp(ts).tz_convert(timezone)
        curve.append(
            {
                "x": round(local.hour + local.minute / 60.0, 2),
                "y": round((float(q50) - anchor_price) * 100.0, 2),
            }
        )
    return {
        "day": local_origin.date().isoformat(),
        "cls": 1 if local_origin.dayofweek >= 5 else 0,
        "mu": mu,
        "p": None,  # P(S>0): kein P-Modell in der Engine (ehrlich null)
        "s": saving,
        "best": round(max(saving, 0.0), 2),
        "predHour": pred_hour,
        "curve": curve,
    }


def picp_badge(
    picp_pct: float | None, n_days: int, prev_badge: str | None = None
) -> str | None:
    """Konfidenz-Badge (Konzept §3.3.3) aus einer Rolling-PICP-Zahl.

    ``None`` bei zu wenig Tagen (keine Aussage, kein geratenes Grün). Mit
    Vorgänger-Badge gilt Hysterese (O4): Der Wechsel über eine Schwelle
    braucht 1,5 pp Abstand jenseits der Schwelle
    (``ROLLING_PICP_HYSTERESIS_PP``) — Rauschen allein kippt das Badge
    nicht. Ohne Vorgänger (erster Tag) gilt die rohe Schwelle: grün ≥
    nominal − 2 pp, gelb ≥ nominal − 5 pp, rot darunter.
    """
    if picp_pct is None or n_days < ROLLING_PICP_MIN_DAYS:
        return None
    green_at = ROLLING_PICP_NOMINAL_PCT - 2.0
    yellow_at = ROLLING_PICP_NOMINAL_PCT - 5.0
    band = ROLLING_PICP_HYSTERESIS_PP
    if prev_badge not in ("green", "yellow", "red"):
        if picp_pct >= green_at:
            return "green"
        if picp_pct >= yellow_at:
            return "yellow"
        return "red"
    if prev_badge == "green":
        if picp_pct < yellow_at - band:
            return "red"
        if picp_pct < green_at - band:
            return "yellow"
        return "green"
    if prev_badge == "yellow":
        if picp_pct >= green_at + band:
            return "green"
        if picp_pct < yellow_at - band:
            return "red"
        return "yellow"
    # prev_badge == "red" (oben auf die drei Farben begrenzt).
    if picp_pct >= green_at + band:
        return "green"
    if picp_pct >= yellow_at + band:
        return "yellow"
    return "red"


def rolling_picp_7d(
    rows: pd.DataFrame,
    series: list[PriceSeries],
    timezone: str,
    test_days: list[pd.Timestamp],
) -> list[dict]:
    """7-Tage-Rolling-PICP je Station (Konzept §3.3.3).

    O4 (0.45.0): Für jeden Testtag ``d`` zählt jeder der letzten 7 Tage
    (inklusive ``d``) genau eine Stimme — Tagesquoten statt gepoolter
    Punkte; die Fallzahl sind Tage mit bewerteten Punkten. Tage ohne
    Punkte steuern ehrlich null Stimmen bei und aktualisieren die
    Hysterese-Kette nicht. ``current`` ist der zuletzt verlaufene
    Testtag — die Zahl, die das Güte-Gate (§4.4) in der Entscheidung
    nutzt.
    """
    if not len(rows):
        return [
            {
                **item.identity(),
                "window_days": ROLLING_PICP_WINDOW_DAYS,
                "nominal_pct": ROLLING_PICP_NOMINAL_PCT,
                "days": [],
                "current": None,
            }
            for item in series
        ]
    work = rows.copy()
    origin_days = (
        pd.to_datetime(work.origin, utc=True).dt.tz_convert(timezone).dt.normalize()
    )
    work["origin_day"] = origin_days
    covered = (work.actual >= work.q025) & (work.actual <= work.q975)
    results = []
    for item in series:
        sub = work[
            (work.city == item.city)
            & (work.station_id == item.station_id)
            & (work.fuel == item.fuel)
        ]
        day_entries = []
        prev_badge: str | None = None
        for day in test_days:
            pool = sub[
                (
                    sub.origin_day
                    >= day - pd.DateOffset(days=ROLLING_PICP_WINDOW_DAYS - 1)
                )
                & (sub.origin_day <= day)
            ]
            points = int(len(pool))
            # O4: Ein Tag, eine Stimme — Mittel der Tagesquoten im Fenster;
            # Fallzahl = Tage mit bewerteten Punkten, nicht Punkte.
            day_pcts = []
            for back in range(ROLLING_PICP_WINDOW_DAYS):
                slot_day = day - pd.DateOffset(days=back)
                slot = pool[pool.origin_day == slot_day]
                if len(slot):
                    day_pcts.append(100.0 * float(covered[slot.index].mean()))
            n_days = len(day_pcts)
            picp = sum(day_pcts) / n_days if n_days else None
            rounded = round(picp, 2) if picp is not None else None
            if n_days >= ROLLING_PICP_MIN_DAYS:
                prev_badge = picp_badge(rounded, n_days, prev_badge)
            day_entries.append(
                {
                    "day": day.tz_convert(timezone).strftime("%Y-%m-%d"),
                    "picp_pct": rounded,
                    "points": points,
                    "n_days": n_days,
                    "badge": prev_badge if n_days >= ROLLING_PICP_MIN_DAYS else None,
                }
            )
        current = day_entries[-1] if day_entries else None
        results.append(
            {
                **item.identity(),
                "window_days": ROLLING_PICP_WINDOW_DAYS,
                "nominal_pct": ROLLING_PICP_NOMINAL_PCT,
                "days": day_entries,
                "current": current,
            }
        )
    return results


def _spanned(
    breaks: list[dict], training_start: pd.Timestamp, stamps: pd.DatetimeIndex
) -> np.ndarray:
    """Je Zeitstempel: liegt eine Kante in [training_start, stamp]? (B0)"""
    flags = np.zeros(len(stamps), dtype=bool)
    if not breaks or not len(stamps):
        return flags
    # Vergleich über pandas, nicht über Rohwerte: Index und Timestamp können
    # verschiedene Auflösungen tragen (µs vs. ns) — asi8/.value sind dann
    # nicht dieselbe Einheit.
    for item in breaks:
        at = item["at"]
        if at < training_start:
            continue
        flags |= np.asarray(stamps >= at, dtype=bool)
    return flags


def run_backtest(
    series: list[PriceSeries],
    cfg: Config,
    days: int = 21,
    until=None,
    strict_end: bool | None = None,
    kind: str = "profile_ar2",
    shared_draws: bool = True,
    day_pair: bool = True,
    horizon_rows: bool = False,
    fold_cache=None,
) -> tuple[dict, pd.DataFrame]:
    """Rolling-Origin-Backtest über ``days`` lokale Tage bis ``until`` (exklusiv).

    ``strict_end`` (B17): Reihe und Mehrtage-Fenster hart am Ende abschneiden,
    damit der Bericht eine reine Funktion der Daten **vor** dem Ende ist.
    Default: an, wenn das Ende automatisch aus den Daten bestimmt wird (der
    letzte Tag ist dann angebrochen und darf nicht als Wahrheit dienen);
    aus bei explizitem ``until`` (CLI-Auswertung mit bekannter Zukunft).

    ``kind``/``shared_draws``/``day_pair`` (B3): das gemessene Punktmodell
    und die Ziehungsart. Default ist seit 0.58.0 derselbe Pfad wie die
    Veröffentlichung (``profile_ar2``, gemeinsame Ziehung, Day-Pair).
    Gegenprobe: ``harmonic_ar2`` / ``shared_draws=False`` / ``day_pair=False``.

    ``horizon_rows=True`` (B0) hängt die bewerteten Zeilen der +3-d/+7-d-
    Fenster an die Rückgabe an (Spalte ``horizon_hours`` = 72/168; die
    24-h-Zeilen tragen 0) — die PIT-Paare aller drei Horizonte landen so in
    ``predictions.csv.gz``. Der Bericht ist davon unabhängig; Default aus,
    damit ``rows`` für bestehende Aufrufer die 24-h-Zeilen bleiben.

    ``fold_cache`` (B1): optionaler Duck-Typ mit ``get(origin)`` /
    ``put(origin, payload)``; ein Store darf zusätzlich ``accepts(item)``
    anbieten (Schutz bei mehreren Serien in einem Aufruf). Ein Treffer
    rekonstruiert den Fold vollständig aus dem Cache (Fold-Dict,
    Entscheidungszeile, bewertete Zeilen aller Horizonte mit gespeicherten
    dtypes, Horizont-Zähler) statt ihn neu zu rechnen; ``fold["cached"] =
    True`` weist das im Bericht aus. ``put`` läuft nur bei erfolgreicher
    Fold-Berechnung, Schreibfehler (``OSError``) werden geschluckt — der
    Cache ist Beschleunigung, keine Voraussetzung. Default ``None`` ist
    exakt das heutige Verhalten.
    """
    kind = (kind or "harmonic_ar2").strip().lower()
    if kind not in ("harmonic_ar2", "profile_ar2", "ensemble"):
        raise ValueError(
            "Backtest-kind muss harmonic_ar2, profile_ar2 oder ensemble sein."
        )
    if not 1 <= days <= 90:
        raise ValueError("Backtest-Zeitraum muss 1 bis 90 Tage betragen.")
    end = (
        utc_time(until, cfg.timezone).tz_convert(cfg.timezone)
        if until
        else last_complete_day(series, cfg)
    )
    if end != end.normalize():
        raise ValueError(
            "Backtest --until muss eine lokale Mitternacht sein (exklusives Ende)."
        )
    origins = pd.date_range(
        end - pd.DateOffset(days=days), end, freq="D", inclusive="left"
    )
    # H5 — DST-Kante: An Zeitumstellungen hat ein lokaler Kalendertag 23 h
    # (Frühjahr) bzw. 25 h (Herbst). Der Testtag ist dann kein 288-Slot-Raster,
    # und der Vortages-Anker der saisonalen Skala ist für die 02:xx-Slots
    # nicht existent bzw. doppeldeutig (``NaT``). Der Backtest schließt diese
    # Tage nicht aus — er weist sie aus: je Fold ``dst_day``/``local_day_hours``,
    # im Bericht die Tagesliste und die Zahl der fehlenden Anker. So bleibt
    # eine nicht bestimmbare MASE erklärbar statt still.
    test_days = [
        local_origin.tz_convert(cfg.timezone).normalize() for local_origin in origins
    ]
    test_day_hours = {day: local_day_hours(day) for day in test_days}
    dst_days = dst_transition_days(test_days)
    dst_day_set = set(dst_days)
    # B17: Der Bericht endet exklusiv an ``end`` — auch die Mehrtage-Fenster.
    # Vorher wurden +3-d/+7-d-Fenster der letzten Folds gegen den *laufenden*
    # (unvollständigen) Tag bewertet, obwohl ``test_end_exclusive`` Mitternacht
    # nannte; damit hing der Bericht untertägig von jeder neuen Stunde ab.
    # Mit dem Zuschnitt ist er eine reine Funktion der Daten vor ``end`` —
    # Voraussetzung für den Tages-Cache (app/backtest_cache.py) und ehrlicher:
    # bewertet wird nur, was innerhalb des Testzeitraums liegt.
    if strict_end is None:
        strict_end = until is None
    end_utc = end.tz_convert("UTC")
    if strict_end:
        series = [truncate_series(item, end_utc) for item in series]
    folds, predictions = [], []
    decision_rows: list[dict] = []
    decision_skipped = 0
    # Mehrtage-Horizonte (Konzept §3.4): je Origin wird zusätzlich das
    # 24-h-Fenster am Horizontbeginn bewertet (+3 d: [origin+72h, +96h),
    # +7 d: [origin+168h, +192h)). Selbes Modell, selbe Wahrheit, selbe
    # gemeinsame Abdeckung — die Güte der +3/+7-d-Prognose, die das Frontend
    # als Fan-Chart zeigt, bekommt damit ihre eigene Messzahl.
    horizon_predictions: dict[int, list[pd.DataFrame]] = {h: [] for h in HORIZON_HOURS}
    horizon_folds: dict[int, dict[str, int]] = {
        h: {"evaluated": 0, "no_common_observations": 0, "beyond_test_end": 0}
        for h in HORIZON_HOURS
    }
    declared_breaks = regime_breaks_utc(cfg)
    for item in series:
        # B0: Kanten dieser Sorte (oder aller Sorten) — Marker je Fold/Zeile.
        station_breaks = regime_breaks_utc(cfg, item.fuel)
        # B1: Ein Fold-Cache ist je Station gebaut (eine Ablage je
        # Kraftstoff). ``accepts`` verhindert, dass ein Store einer anderen
        # Serie Folds liest oder schreibt; ohne die Methode gilt der Store
        # für jede Serie (Duck-Typ, produktiv immer stationsgleich).
        item_cache = None
        if fold_cache is not None:
            accepts = getattr(fold_cache, "accepts", None)
            if accepts is None or accepts(item):
                item_cache = fold_cache
        for local_origin in origins:
            origin = local_origin.tz_convert("UTC")
            if item_cache is not None:
                cached = item_cache.get(origin)
                if cached is not None:
                    # Erst vollständig rekonstruieren, dann anhängen: ein
                    # defekter Eintrag darf keinen halben Fold hinterlassen.
                    try:
                        cached_fold = {**cached["fold"], "cached": True}
                        cached_decision_rows = list(cached.get("decision_rows") or [])
                        cached_skipped = int(cached.get("decision_skipped") or 0)
                        cached_records = cached.get("predictions") or []
                        cached_dtypes = cached.get("predictions_dtypes") or {}
                        cached_daily = (
                            pd.DataFrame(cached_records).astype(cached_dtypes)
                            if cached_records
                            else None
                        )
                        cached_horizon_records = cached.get("horizon_predictions") or {}
                        cached_horizon_dtypes = (
                            cached.get("horizon_predictions_dtypes") or {}
                        )
                        cached_horizon_frames = {}
                        for horizon_hours in HORIZON_HOURS:
                            records_h = (
                                cached_horizon_records.get(str(horizon_hours)) or []
                            )
                            cached_horizon_frames[horizon_hours] = (
                                pd.DataFrame(records_h).astype(
                                    cached_horizon_dtypes.get(str(horizon_hours)) or {}
                                )
                                if records_h
                                else None
                            )
                        cached_counts = cached.get("horizon_folds") or {}
                    except (KeyError, TypeError, ValueError):
                        cached = None  # unbrauchbarer Eintrag: neu rechnen
                    if cached is not None:
                        folds.append(cached_fold)
                        decision_rows.extend(cached_decision_rows)
                        decision_skipped += cached_skipped
                        if cached_daily is not None:
                            predictions.append(cached_daily)
                        for horizon_hours, frame_h in cached_horizon_frames.items():
                            if frame_h is not None:
                                horizon_predictions[horizon_hours].append(frame_h)
                        for horizon_hours in HORIZON_HOURS:
                            for key, value in (
                                cached_counts.get(str(horizon_hours)) or {}
                            ).items():
                                horizon_folds[horizon_hours][key] = (
                                    horizon_folds[horizon_hours].get(key, 0) + value
                                )
                        continue
            stop = (local_origin + pd.DateOffset(days=1)).tz_convert("UTC")
            target = pd.date_range(
                origin, stop, freq=f"{cfg.step_minutes}min", inclusive="left"
            )
            target = target[scheduled(target, cfg)]
            truth = item.frame.reindex(target)
            observed = truth.observed.eq(True)
            responses = truth.response_observed.eq(True)
            fold = {
                **item.identity(),
                "origin": origin.isoformat(),
                "training_end_exclusive": origin.isoformat(),
                # H5: 23/25-h-Tage sind gekennzeichnet, nicht entfernt.
                "local_day": local_origin.date().isoformat(),
                "dst_day": local_origin.normalize() in dst_day_set,
                "local_day_hours": test_day_hours[local_origin.normalize()],
                "target_points": len(target),
                "observed_prices": int(observed.sum()),
                "response_coverage_pct": 100 * float(responses.mean()),
                "status_known_fraction": float(
                    truth.loc[observed, "status_known"].mean()
                )
                if observed.any()
                else None,
            }
            try:
                model = fit(item, origin, cfg)
                # B0: Pfade mitnehmen — die Quantile sind mit und ohne
                # ``return_paths`` dieselben; aus den Pfaden kommt der PIT.
                forecast, paths = predict(
                    model,
                    index=target,
                    kind=kind,
                    shared_draws=shared_draws,
                    day_pair=day_pair,
                    return_paths=True,
                )
            except ValueError as exc:
                folds.append(
                    {
                        **fold,
                        "status": "skipped",
                        "reason": str(exc),
                        **metrics(pd.DataFrame()),
                    }
                )
                continue
            # Entscheidungszeile zum Tages-Anker (Schicht A): Mitternachts-Fit
            # als Erwartung, realisierte offene Preise als Wahrheit.
            decision = decision_row(
                truth, forecast, target, local_origin, cfg.timezone, cfg.decision_hour
            )
            if decision is None:
                decision_skipped += 1
                fold_decision_rows = []
                fold_skipped = 1
            else:
                decision_entry = {**item.identity(), **decision}
                decision_rows.append(decision_entry)
                fold_decision_rows = [decision_entry]
                fold_skipped = 0
            # Same support for every comparison. Engine-added fill is never
            # scored as truth. Legacy inputs may already contain reconstructed
            # rows; keep that provenance explicit and block live-evidence gates.
            valid = observed & forecast.q50.notna() & forecast.naive.notna()
            rows = forecast.loc[valid].copy()
            rows["actual"] = truth.loc[valid, "price"]
            rows["source"] = truth.loc[valid, "source"]
            rows["status_known"] = truth.loc[valid, "status_known"]
            rows["mase_scale"] = (
                model["mase_scale"] if model["mase_scale"] is not None else np.nan
            )
            for key, value in item.identity().items():
                rows[key] = value
            rows["origin"] = origin.isoformat()
            rows["timestamp"] = rows.index.map(lambda time: time.isoformat())
            # B0: PIT je Punkt und Regime-Marker — eine Zeile ist markiert,
            # wenn zwischen Trainingsbeginn und Bewertungszeitpunkt eine
            # deklarierte Kante liegt (Training oder Bewertung überspannt sie).
            valid_positions = np.flatnonzero(valid.to_numpy())
            rows["pit"] = pit_values(
                paths[:, valid_positions], rows["actual"].to_numpy(dtype=float)
            )
            training_start = utc_time(model["training_start"], cfg.timezone)
            fold_distortions = distorting_breaks(
                station_breaks, model.get("regime_alignment") or [], origin
            )
            rows["regime_break_spanned"] = _spanned(
                station_breaks, training_start, rows.index
            )
            # B2: Aus der Kalibrierung fällt eine Zeile nur, wenn der Fit den
            # Schritt nicht herausrechnen konnte (Kantentag und die zwei Tage
            # danach). Vorher fiel jede Zeile weg, deren Trainingsfenster die
            # Kante berührte, also sechs Wochen.
            rows["regime_confirmed_spanned"] = _spanned(
                fold_distortions, training_start, rows.index
            )
            # M1: Tagesfenster = Vorlauf 0 (Fensterlänge 24 h). Siehe
            # ``DAILY_LEAD_HOURS``; der NAS-Kandidat selektiert denselben Wert.
            rows["horizon_hours"] = DAILY_LEAD_HOURS
            fold_breaks = breaks_within(station_breaks, training_start, stop)
            scale_detail = model.get("mase_scale_detail") or {}
            folds.append(
                {
                    **fold,
                    "status": "scored" if len(rows) else "no_common_observations",
                    "training_days": model["training_days"],
                    "mase_scale": model["mase_scale"],
                    "mase_scale_points": scale_detail.get("points"),
                    "mase_scale_anchors_nat": scale_detail.get("anchors_nat"),
                    "mase_scale_anchors_outside": scale_detail.get("anchors_outside"),
                    "mase_scale_none_reason": scale_detail.get("reason"),
                    "law_rise_outside_noon": model["law_rise_outside_noon"],
                    "training_status_known_fraction": model["status_known_fraction"],
                    "comparison_coverage_pct": 100 * len(rows) / int(observed.sum())
                    if observed.any()
                    else 0,
                    # B0: AR(2)-Stauchung und Zustands-Reset je Fold (aus dem
                    # Artefakt), Regime-Kanten im Fenster dieses Folds.
                    "ar_shrink_events": int(model.get("ar_shrink_events") or 0),
                    "ar_fallback": (model.get("ar_detail") or {})
                    .get("harmonic_ar2", {})
                    .get("fallback"),
                    "ar_state_reset": bool(model.get("ar_state_reset", False)),
                    "training_start": model["training_start"],
                    "regime_break_spanned": bool(fold_breaks),
                    "regime_breaks": [
                        item_["announced_local"] for item_ in fold_breaks
                    ],
                    **metrics(rows),
                }
            )
            if len(rows):
                predictions.append(rows)
            # B1: Vor den Mehrtage-Fenstern Stand merken — der Fold-Cache
            # speichert die **Deltas** dieses Folds (Frames und Zähler),
            # nicht den kumulierten Stand der Liste.
            fold_h_lengths = None
            fold_h_counts_before = None
            if item_cache is not None:
                fold_h_lengths = {
                    horizon_hours: len(frames)
                    for horizon_hours, frames in horizon_predictions.items()
                }
                fold_h_counts_before = {
                    horizon_hours: dict(counts)
                    for horizon_hours, counts in horizon_folds.items()
                }
            # Selbes Modell für die Mehrtage-Fenster; die 12-Uhr-Projektion
            # und die AR-Fortsetzung laufen über dasselbe Raster wie live.
            for horizon_hours in HORIZON_HOURS:
                h_start = origin + pd.Timedelta(hours=horizon_hours)
                if strict_end and h_start >= end_utc:
                    # Fenster liegt ganz außerhalb des Testzeitraums (Zukunft
                    # aus Sicht des Berichts) — zählen, nicht als „keine
                    # gemeinsame Beobachtung“ tarnen.
                    horizon_folds[horizon_hours]["beyond_test_end"] += 1
                    continue
                h_target = pd.date_range(
                    h_start,
                    h_start + pd.Timedelta(days=1),
                    freq=f"{cfg.step_minutes}min",
                    inclusive="left",
                )
                h_target = h_target[scheduled(h_target, cfg)]
                h_truth = item.frame.reindex(h_target)
                h_observed = h_truth.observed.eq(True)
                # B20/2: Ohne eine einzige Beobachtung kann es unabhängig von
                # der Prognose keine gemeinsame Testwahrheit geben. Vorher
                # wurden dafür trotzdem bis zu 7 Tage × 2.000 Pfade gerechnet.
                if not h_observed.any():
                    horizon_folds[horizon_hours]["no_common_observations"] += 1
                    continue
                h_forecast, h_paths = predict(
                    model,
                    index=h_target,
                    kind=kind,
                    shared_draws=shared_draws,
                    day_pair=day_pair,
                    return_paths=True,
                )
                h_valid = h_observed & h_forecast.q50.notna() & h_forecast.naive.notna()
                h_rows = h_forecast.loc[h_valid].copy()
                if not len(h_rows):
                    horizon_folds[horizon_hours]["no_common_observations"] += 1
                    continue
                h_rows["actual"] = h_truth.loc[h_valid, "price"]
                h_rows["source"] = h_truth.loc[h_valid, "source"]
                h_rows["status_known"] = h_truth.loc[h_valid, "status_known"]
                h_rows["mase_scale"] = (
                    model["mase_scale"] if model["mase_scale"] is not None else np.nan
                )
                for key, value in item.identity().items():
                    h_rows[key] = value
                h_rows["origin"] = origin.isoformat()
                h_rows["timestamp"] = h_rows.index.map(lambda time: time.isoformat())
                h_rows["horizon_hours"] = horizon_hours
                h_positions = np.flatnonzero(h_valid.to_numpy())
                h_rows["pit"] = pit_values(
                    h_paths[:, h_positions], h_rows["actual"].to_numpy(dtype=float)
                )
                h_rows["regime_break_spanned"] = _spanned(
                    station_breaks, training_start, h_rows.index
                )
                h_rows["regime_confirmed_spanned"] = _spanned(
                    fold_distortions, training_start, h_rows.index
                )
                horizon_predictions[horizon_hours].append(h_rows)
                horizon_folds[horizon_hours]["evaluated"] += 1
            # B1: Fold abschließen — speichern, wenn die Rechnung durchlief.
            # Der Skipped-Pfad oben ist der ``except ValueError``-Pfad
            # (status "skipped"); der macht ``continue`` und wird nie
            # gespeichert. Ein Fold ohne Entscheidungszeile (`decision is
            # None`, ``fold_skipped = 1``) bricht dagegen **nicht** ab — er
            # rechnet weiter und landet mit seinem Flag im Payload
            # (``decision_skipped``). Schreibfehler dürfen den Lauf nicht
            # kippen.
            if item_cache is not None:
                horizon_records: dict[str, list] = {}
                horizon_dtypes: dict[str, dict] = {}
                horizon_counts: dict[str, dict] = {}
                for horizon_hours in HORIZON_HOURS:
                    frames_h = horizon_predictions[horizon_hours][
                        (fold_h_lengths or {}).get(horizon_hours, 0) :
                    ]
                    horizon_records[str(horizon_hours)] = [
                        record
                        for frame_h in frames_h
                        for record in frame_h.to_dict("records")
                    ]
                    horizon_dtypes[str(horizon_hours)] = (
                        {
                            column: str(dtype)
                            for column, dtype in frames_h[0].dtypes.items()
                        }
                        if frames_h
                        else {}
                    )
                    before_h = (fold_h_counts_before or {}).get(horizon_hours, {})
                    horizon_counts[str(horizon_hours)] = {
                        key: value - before_h.get(key, 0)
                        for key, value in horizon_folds[horizon_hours].items()
                    }
                fold_payload = {
                    "fold": folds[-1],
                    "decision_rows": fold_decision_rows,
                    "decision_skipped": fold_skipped,
                    "predictions": rows.to_dict("records") if len(rows) else [],
                    "predictions_dtypes": (
                        {column: str(dtype) for column, dtype in rows.dtypes.items()}
                        if len(rows)
                        else {}
                    ),
                    "horizon_predictions": horizon_records,
                    "horizon_predictions_dtypes": horizon_dtypes,
                    "horizon_folds": horizon_counts,
                }
                try:
                    item_cache.put(origin, fold_payload)
                except OSError:
                    # Cache ist Beschleunigung, keine Voraussetzung:
                    # voller/readonly Datenträger darf den Lauf nicht kippen.
                    pass
    rows = pd.concat(predictions, ignore_index=True) if predictions else pd.DataFrame()
    aggregate = metrics(rows)
    horizon_report = {}
    horizon_rows_by_hours: dict[int, pd.DataFrame] = {}
    for horizon_hours in HORIZON_HOURS:
        h_rows_all = (
            pd.concat(horizon_predictions[horizon_hours], ignore_index=True)
            if horizon_predictions[horizon_hours]
            else pd.DataFrame()
        )
        horizon_rows_by_hours[horizon_hours] = h_rows_all
        horizon_report[f"{horizon_hours}h"] = {
            "window": "24 h am Horizontbeginn (origin + "
            f"{horizon_hours} h bis origin + {horizon_hours + 24} h)",
            "days_evaluated": horizon_folds[horizon_hours]["evaluated"],
            "days_no_common_observations": horizon_folds[horizon_hours][
                "no_common_observations"
            ],
            "days_beyond_test_end": horizon_folds[horizon_hours]["beyond_test_end"],
            "metrics": metrics(h_rows_all),
        }
    # Evidence needs >=21 days for EACH requested station, enough actual polls,
    # and a benchmark over essentially the same observed opening times.
    enough = days >= 21 and all(
        fold["status"] == "scored"
        and fold["points"] >= 24
        and fold["response_coverage_pct"] >= 85
        and fold.get("comparison_coverage_pct", 0) >= 85
        for fold in folds
    )
    criteria = {
        "at_least_21_complete_test_days_per_station": enough,
        "all_test_prices_have_live_status": bool(len(rows))
        and bool(rows.status_known.all() and rows.source.eq("influxdb").all()),
        "mase_24h_below_0_95": aggregate["mase"] < 0.95
        if aggregate["mase"] is not None
        and aggregate["mase_points"] == aggregate["points"]
        else None,
        "mase_jump_free_below_0_80": None,  # not approximated with an ad-hoc jump label
        "pinball50_better_than_naive": aggregate["pinball50_ct"]
        < aggregate["naive_pinball50_ct"]
        if len(rows)
        else None,
        "pinball_asym_better_than_naive": aggregate["pinball_asym_ct"]
        < aggregate["naive_pinball_asym_ct"]
        if len(rows)
        else None,
        "picp95_between_90_and_98": 90 <= aggregate["picp95_pct"] <= 98
        if len(rows)
        else None,
    }
    per_station = []
    for item in series:
        subset = (
            rows.loc[
                (rows.city == item.city)
                & (rows.station_id == item.station_id)
                & (rows.fuel == item.fuel)
            ]
            if len(rows)
            else rows
        )
        per_station.append({**item.identity(), **metrics(subset)})
    # Rolling-PICP je Station (Konzept §3.3.3): 7-Tage-Fenster als Mittel der
    # Tagesquoten (O4: ein Tag, eine Stimme, Fallzahl = Tage); Basis des
    # Güte-Gates (§4.4) und des Konfidenz-Badges.
    rolling = rolling_picp_7d(rows, series, cfg.timezone, test_days)
    # H5: DST-Ausweisung als eigener Block — Tagesliste, betroffene Folds und
    # die Zahl der Vortages-Anker, die an der Zeitumstellung fehlen (``NaT``)
    # oder außerhalb der Reihe liegen. Die Skala selbst bleibt unverändert.
    scored_folds = [fold for fold in folds if fold["status"] == "scored"]
    dst_report = {
        "timezone": cfg.timezone,
        "policy": "flagged_not_excluded",
        "policy_note": (
            "23/25-h-Tage bleiben im Backtest; sie sind gekennzeichnet "
            "(dst_day/local_day_hours). Ausgeschlossen wird nichts, damit "
            "Kennzahlen und Fold-Zahl vergleichbar bleiben."
        ),
        "days": [day.date().isoformat() for day in dst_days],
        "day_hours": {day.date().isoformat(): test_day_hours[day] for day in dst_days},
        "folds": sum(1 for fold in folds if fold.get("dst_day")),
        "folds_scored": sum(1 for fold in scored_folds if fold.get("dst_day")),
        "anchors_missing_nat": int(
            sum(fold.get("mase_scale_anchors_nat") or 0 for fold in scored_folds)
        ),
        "anchors_outside_series": int(
            sum(fold.get("mase_scale_anchors_outside") or 0 for fold in scored_folds)
        ),
        "mase_none_reasons": sorted(
            {
                fold["mase_none_reason"]
                for fold in scored_folds
                if fold.get("mase_none_reason")
            }
        ),
    }
    # B0 (§5.4.3): Regime-Kanten im Fenster — gezählt und markiert, nicht
    # ausgeschlossen. „Fenster“ ist der Zeitraum, den irgendein Fold gesehen
    # hat: vom frühesten Trainingsbeginn bis zum Ende des Testzeitraums.
    window_start = min(
        (
            utc_time(fold["training_start"], cfg.timezone)
            for fold in scored_folds
            if fold.get("training_start")
        ),
        default=origins[0].tz_convert("UTC") - pd.Timedelta(days=cfg.train_days),
    )
    in_window = breaks_within(declared_breaks, window_start, end_utc)
    flagged_rows = (
        rows.regime_break_spanned.to_numpy(dtype=bool)
        if len(rows)
        else np.zeros(0, dtype=bool)
    )
    regime_report = {
        "policy": "flagged_not_excluded",
        "policy_note": (
            "Deklarierte Kanten (Config.regimes) werden gezählt und je Fold/"
            "Zeile markiert (regime_break_spanned: Kante zwischen Trainings-"
            "beginn und Bewertungszeitpunkt). Ausgeschlossen wird nichts — "
            "Kennzahlen über eine Kante sind als Modellgüte nicht "
            "interpretierbar (Befund §5.4.3); metrics_break_free zeigt den "
            "Rest."
        ),
        "window_start": window_start.isoformat(),
        "window_end_exclusive": end_utc.isoformat(),
        "declared": [break_summary(item) for item in declared_breaks],
        "in_window": [break_summary(item) for item in in_window],
        "count": len(in_window),
        "folds_scored": len(scored_folds),
        "folds_spanning": sum(
            1 for fold in scored_folds if fold.get("regime_break_spanned")
        ),
        "points": int(len(rows)),
        "points_spanning": int(flagged_rows.sum()),
        "metrics_break_free": metrics(rows.loc[~flagged_rows])
        if len(rows) and flagged_rows.any()
        else None,
    }
    ar_report = {
        "folds_scored": len(scored_folds),
        "folds_shrunk": sum(
            1 for fold in scored_folds if fold.get("ar_shrink_events", 0) > 0
        ),
        "shrink_events_total": int(
            sum(fold.get("ar_shrink_events", 0) for fold in scored_folds)
        ),
        "folds_state_reset": sum(
            1 for fold in scored_folds if fold.get("ar_state_reset")
        ),
        "fallbacks": {
            reason: sum(1 for fold in scored_folds if fold.get("ar_fallback") == reason)
            for reason in sorted(
                {fold.get("ar_fallback") for fold in scored_folds} - {None}
            )
        },
    }
    report = {
        "schema_version": 1,
        "status": "preliminary",
        # B0: das gemessene Punktmodell und die Ziehungsart — bewusst neben
        # den Kennzahlen, weil die App ein anderes Modell veröffentlicht.
        "model_kind": kind,
        "shared_draws": bool(shared_draws),
        "day_pair": bool(day_pair),
        "m3_complete": False,
        "decision_ready": False,
        "calibrated": False,
        "interval_method": "residual_day_bootstrap_uncalibrated",
        "test_start": origins[0].isoformat(),
        "test_end_exclusive": end.isoformat(),
        "config": cfg.to_dict(),
        "law_rise_outside_noon": int(
            sum(
                fold.get("law_rise_outside_noon", 0)
                for fold in folds
                if fold["status"] == "scored"
            )
        ),
        "requested_test_days": days,
        "test_sources": sorted(rows.source.unique().tolist()) if len(rows) else [],
        # H5: Zeitumstellung — betroffene Tage und Anker-Lücken, ausgewiesen
        # statt still (Details an jedem Fold, Liste hier).
        "dst": dst_report,
        # 7-Tage-Rolling-PICP je Station (Konzept §3.3.3): Konfidenz-Badge
        # grün/gelb/rot; „current“ ist der zuletzt verlaufene Testtag und
        # die Größe, die das Güte-Gate (§4.4) in der Entscheidung prüft.
        "rolling_picp_7d": rolling,
        # Mehrtage-Backtests (Konzept §3.4): Güte der +3-d/+7-d-Prognose.
        # Kein M3-Abnahmekriterium (diese gelten für 24 h) — ehrlich
        # ausgewiesen, damit die Fan-Chart-Horizonte messbar sind.
        "horizons": horizon_report,
        "horizon_kernel": {
            "kind": kind,
            "status": "measured",
            "note": (
                "MASE/PICP je Horizont gelten für denselben Kern wie model_kind. "
                "Eine zweite Mischung nach Horizont (M4) ist Folgepunkt — "
                "ensemble.horizon_weights bleibt not_estimated."
            ),
            "mase": {
                "24h": aggregate.get("mase"),
                "72h": (horizon_report.get("72h") or {}).get("metrics", {}).get("mase"),
                "168h": (horizon_report.get("168h") or {})
                .get("metrics", {})
                .get("mase"),
            },
        },
        # B0: PIT-Histogramme je Station/Horizont (all / break_free), die
        # Regime-Kanten im Fenster und die AR(2)-Stauchungen über alle Folds.
        "pit": pit_report(rows, horizon_rows_by_hours, series),
        "regime_breaks_in_window": regime_report,
        "ar_shrink": ar_report,
        "decision": {
            "decision_hour": cfg.decision_hour,
            "theta_ct": DECISION_THETA_CT,
            "days_evaluated": len(decision_rows),
            "days_skipped": decision_skipped,
            "rows": decision_rows,
        },
        "metrics": aggregate,
        "pinball_asym_tau": PINBALL_TAU_ASYM,
        "pinball_asym_note": (
            "τ=0,75: Unterschätzung des Preises (actual > q50, "
            "Warten in eine Erhöhung) wird 3× so stark bestraft wie "
            "Überschätzung. Gate: asym-Pinball < asym-Pinball der Naiven."
        ),
        "criteria": criteria,
        "pending": PENDING,
        "stations": per_station,
        "folds": folds,
    }
    if horizon_rows:
        extra = [frame for frame in horizon_rows_by_hours.values() if len(frame)]
        if extra:
            rows = pd.concat([rows, *extra], ignore_index=True)
    return report, rows


def _break_line(item: dict) -> str:
    """Eine Regime-Kante als Berichtszeile: Termin, Art, Sorte, Betrag, Quelle."""
    value = item.get("announced_value")
    amount = "Betrag unbekannt" if value is None else f"{value:+.1f} ct/L"
    fuel = "alle Sorten" if item.get("fuel") is None else item["fuel"]
    return (
        f"{item['announced_local']} ({item['kind']}, {fuel}, {amount}, "
        f"{item.get('status')}, Quelle: {item.get('source') or '—'})"
    )


def markdown_report(report: dict) -> str:
    def number(value, decimals=3):
        return "nicht bestimmbar" if value is None else f"{value:.{decimals}f}"

    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    m = report["metrics"]
    lines = [
        "# TankApp – M3-Backtest (vorläufig)",
        "",
        "**M3 ist nicht abgenommen. Keine kalibrierten Empfehlungen oder Erfolgsprozente.**",
        "",
        f"Zeitraum: {report['test_start']} bis {report['test_end_exclusive']} (exklusiv).",
        "Täglicher Cutoff: lokale Mitternacht; jeder Fit sieht ausschließlich frühere Preise.",
        "Bewertet wird der folgende lokale Tag (00–24 h, innerhalb des konfigurierten Poll-Fensters).",
        "Nur Eingangszeilen mit gültigem Preis, auf gemeinsamer Datenbasis mit der saisonalen Naiven.",
        "Bei Live-Daten muss status=open sein; bei Alt-Historie ohne Status bleibt die Öffnung unbekannt.",
        "",
        "| Kennzahl | Messwert |",
        "|---|---:|",
        f"| Vergleichspunkte | {m['points']} |",
        f"| MAE [ct/L] | {number(m['mae_ct'])} |",
        f"| RMSE [ct/L] | {number(m['rmse_ct'])} |",
        f"| MASE (Skala nur aus Training) | {number(m['mase'])} |",
        f"| MASE auswertbare Punkte | {m['mase_points']} |",
        f"| MASE nicht bestimmbar, Grund | {m.get('mase_none_reason') or '—'} |",
        f"| Vortages-Anker ohne Wanduhr-Zeitpunkt (DST) | "
        f"{(report.get('dst') or {}).get('anchors_missing_nat', 0)} |",
        f"| sMAPE [%] | {number(m['smape_pct'])} |",
        f"| Pinball τ=0,5 [ct/L] | {number(m['pinball50_ct'])} |",
        f"| Naive Pinball τ=0,5 [ct/L] | {number(m['naive_pinball50_ct'])} |",
        f"| Pinball τ=0,75 asym [ct/L] | {number(m.get('pinball_asym_ct'))} |",
        f"| Naive Pinball τ=0,75 asym [ct/L] | {number(m.get('naive_pinball_asym_ct'))} |",
        f"| PICP 95 % [%] | {number(m['picp95_pct'])} |",
        f"| MPIW 95 % [ct/L] | {number(m['mpiw95_ct'])} |",
        "",
        "## Kriterien (kein automatischer M3-Abschluss)",
        "",
    ]
    for key, value in report["criteria"].items():
        state = (
            "offen / nicht bestimmbar"
            if value is None
            else "erfüllt"
            if value
            else "nicht erfüllt"
        )
        lines.append(f"- `{key}`: **{state}**")
    lines += [
        "",
        "## Je Station",
        "",
        "| Stadt | Station | Punkte | MAE ct/L | MASE | PICP 95 % |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for station in report["stations"]:
        lines.append(
            f"| {cell(station['city'])} | {cell(station['station_name'])} | {station['points']} | "
            f"{number(station['mae_ct'])} | {number(station['mase'])} | {number(station['picp95_pct'])} |"
        )
    horizons = report.get("horizons") or {}
    if horizons:
        lines += ["", "## Mehrtage-Horizonte (Konzept §3.4)", ""]
        lines.append(
            "24-h-Fenster am Horizontbeginn, bewertet gegen beobachtete offene "
            "Preise — kein M3-Abnahmekriterium (diese gelten für 24 h)."
        )
        lines += [
            "",
            "| Horizont | Tage bewertet | MAE ct/L | MASE | PICP 95 % |",
            "|---|---:|---:|---:|---:|",
        ]
        for label, horizon in horizons.items():
            hm = horizon["metrics"]
            lines.append(
                f"| {label} | {horizon['days_evaluated']} "
                f"({horizon['days_no_common_observations']} ohne gemeinsame Beobachtung, "
                f"{horizon.get('days_beyond_test_end', 0)} außerhalb des Testzeitraums) "
                f"| {number(hm['mae_ct'])} | {number(hm['mase'])} | {number(hm['picp95_pct'])} |"
            )
    rolling = report.get("rolling_picp_7d") or []
    if rolling:
        lines += [
            "",
            "## Rolling-PICP 7 Tage je Station (Konzept §3.3.3)",
            "",
            "Badge: grün ≥ 93 %, gelb ≥ 90 %, rot < 90 % (nominal 95 %), mit "
            "Hysterese (Wechsel erst 1,5 pp jenseits der Schwelle, O4); Fallzahl "
            "sind Tage mit bewerteten Punkten, weniger als 3 Tage im Fenster "
            "= keine Aussage. Rot löst den "
            "§4.4-Modus („Keine klare Empfehlung“) aus.",
            "",
            "| Stadt | Station | Letzter Testtag | PICP 7 d [%] | Tage | Punkte | Badge |",
            "|---|---|---|---:|---:|---:|---:|",
        ]
        for entry in rolling:
            current = entry.get("current") or {}
            badge = current.get("badge")
            lines.append(
                f"| {cell(entry['city'])} | {cell(entry['station_name'])} "
                f"| {current.get('day', '—')} "
                f"| {number(current.get('picp_pct'))} "
                f"| {current.get('n_days', 0)} "
                f"| {current.get('points', 0)} "
                f"| {'—' if badge is None else badge} |"
            )
    regime = report.get("regime_breaks_in_window")
    pit = report.get("pit") or {}
    if regime is not None:
        # B0: Messgrundlagen — gemessenes Modell, Kanten im Fenster, PIT.
        in_window = regime.get("in_window") or []
        lines += [
            "",
            "## Messgrundlagen (B0)",
            "",
            f"Gemessenes Punktmodell: `{report.get('model_kind', 'harmonic_ar2')}`"
            f"{' (gemeinsame Ziehung)' if report.get('shared_draws') else ' (unabhängige Ziehung)'}"
            f"{' · Day-Pair' if report.get('day_pair') else ' · unabhängige Tage'}"
            " — Kennzahlen gelten für das gemessene Modell (Default seit 0.58.0: "
            "profile_ar2, gemeinsame Ziehung, Day-Pair).",
            f"Regime-Kanten im Fenster ({regime.get('window_start')} bis "
            f"{regime.get('window_end_exclusive')}): **{regime.get('count', 0)}**"
            + (
                " — " + "; ".join(_break_line(item) for item in in_window)
                if in_window
                else ""
            )
            + f". Folds mit Kante im Fenster: {regime.get('folds_spanning', 0)} von "
            f"{regime.get('folds_scored', 0)}; Punkte: {regime.get('points_spanning', 0)} "
            f"von {regime.get('points', 0)}. Markiert, nicht ausgeschlossen "
            "(`regime_break_spanned`).",
        ]
        ar = report.get("ar_shrink") or {}
        if ar:
            lines.append(
                f"AR(2)-Stabilisierung: {ar.get('folds_shrunk', 0)} von "
                f"{ar.get('folds_scored', 0)} Folds gestaucht "
                f"({ar.get('shrink_events_total', 0)} Schritte), "
                f"{ar.get('folds_state_reset', 0)} Zustands-Resets, Rückfälle: "
                f"{ar.get('fallbacks') or 'keine'}."
            )
        if pit.get("stations"):
            lines += [
                "",
                "PIT (Mittelrang der Beobachtung unter den Bootstrap-Pfaden; "
                "kalibriert: Anteil ≤ q gleich q, 95-%-Intervall 0,95):",
                "",
                "| Stadt | Station | Horizont | n | ≤ 0,025 | ≤ 0,5 | ≤ 0,975 | im 95-%-Band | n bruchfrei | 95-%-Band bruchfrei |",
                "|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
            for station in pit["stations"]:
                for label, horizon in (station.get("horizons") or {}).items():
                    all_ = horizon["all"]
                    free = horizon["break_free"]
                    cov = all_.get("coverage") or {}
                    lines.append(
                        f"| {cell(station['city'])} | {cell(station['station_name'])} "
                        f"| {label} | {all_['n']} | {number(cov.get('0.025'))} "
                        f"| {number(cov.get('0.5'))} | {number(cov.get('0.975'))} "
                        f"| {number(all_.get('interval_95'))} | {free['n']} "
                        f"| {number(free.get('interval_95'))} |"
                    )
    dst = report.get("dst") or {}
    if dst:
        days = dst.get("days") or []
        lines += [
            "",
            "## Zeitumstellung (DST)",
            "",
            f"Zeitzone: `{dst.get('timezone')}`. Tage im Prüfzeitraum mit 23 h "
            f"(Frühjahr) bzw. 25 h (Herbst) Wanduhr: "
            f"**{len(days)}** — {', '.join(days) if days else 'keine'}.",
            "Diese Tage bleiben im Backtest und sind an jedem Fold als "
            "`dst_day` mit `local_day_hours` gekennzeichnet "
            f"({dst.get('folds_scored', 0)} bewertete Folds), "
            "damit Fold-Zahl und Kennzahlen vergleichbar bleiben.",
            f"Fehlende Vortages-Anker der saisonalen MASE-Skala in diesen Folds "
            f"(02:xx-Slots an der Umstellung, lokal nicht existent bzw. "
            f"doppeldeutig, daher `NaT`): **{dst.get('anchors_missing_nat', 0)}** "
            f"Punkte. Sie fallen aus dem Skalen-Mittel, statt die Stichprobe "
            f"still zu verkleinern; zusätzlich außerhalb der Reihe: "
            f"{dst.get('anchors_outside_series', 0)}.",
        ]
    lines += [
        "",
        "## Datenlücken und Grenzen",
        "",
        "Intervalle: Residuen-Tagesblock-Bootstrap aus dem Training (exponentiell gewichtet, "
        "neuere Tage höheres Ziehgewicht), **unkalibriert**, nicht ACI.",
        "Asymmetrie: Pinball τ=0,75 bestraft Unterschätzung des Preises (Warten in eine "
        "Erhöhung) 3× stärker als Überschätzung; Gate `pinball_asym_better_than_naive` "
        "ergänzt MASE/PICP95, ersetzt sie nicht.",
        f"12-Uhr-Regel: {report['law_rise_outside_noon']} beobachtete Erhöhung(en) > 1 ct "
        "außerhalb des erlaubten 12-Uhr-Zeitpunkts im Training der bewerteten Folds "
        "(seit 2026-04-01) — mögliche Datenartefakte, im Fit verbleibend; Median und "
        "Bänder werden auf nicht-steigende [12:00, nächste 12:00)-Segmente projiziert.",
        "Fehlende Nacht-/Öffnungszeiten werden nicht erfunden. Geschlossene und veraltete Preise",
        "gehen nicht in den Fit ein; von der Engine ergänzte Forward-Fill-Zeilen nicht in die Testwahrheit.",
        "MASE bei konstanter saisonaler Trainingsreihe ist undefiniert, nicht 0; "
        "`mase_none_reason` nennt den Grund (`no_scored_points`, "
        "`naive_scale_undefined`) statt eines stillen Nullwerts.",
        "Alt-Historie kann bereits rekonstruierte Stand-Zeilen enthalten, nicht einzelne Polls.",
        "Das ersetzt keinen Live-Nachweis: siehe Datenquellen, QA und Statusanteile je Fold.",
        "Lücken, gemeinsame Vergleichsabdeckung und übersprungene Tage stehen vollständig in `report.json`.",
        "",
    ]
    skipped = [fold for fold in report["folds"] if fold["status"] != "scored"]
    lines.append(
        f"Nicht auswertbare Stationstage: **{len(skipped)} / {len(report['folds'])}**."
    )
    decision = report.get("decision", {})
    anchor = decision.get("decision_hour", DECISION_HOUR)
    lines.append(
        f"Entscheidungszeilen zum {anchor:02d}:00-Anker (Schicht A): "
        f"**{decision.get('days_evaluated', 0)}** "
        f"auswertbar, {decision.get('days_skipped', 0)} übersprungen "
        f"(kein Anker/keine Erwartung/keine Realisierung nach {anchor:02d}:00)."
    )
    for fold in skipped[:20]:
        lines.append(
            f"- {cell(fold['station_id'])} / {fold['origin']}: {cell(fold.get('reason', fold['status']))}"
        )
    if len(skipped) > 20:
        lines.append("- Weitere Gründe in `report.json`.")
    lines += ["", "## Noch offen in M3", ""] + [
        f"- {item}" for item in report["pending"]
    ]
    return "\n".join(lines) + "\n"
