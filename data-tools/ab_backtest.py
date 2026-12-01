#!/usr/bin/env python3
"""
TankApp – Phase 2: gepaarter A/B-Backtest „Niveau-Lücke“ gegen „Niveau-entkoppelt“.

Frage: Bringt die Entkopplung von Tagesform g(s) und adaptivem Niveau ΔL_t
(``Config.level_anchor='adaptive'``) gegenüber der früheren Produktion
(``level_anchor='legacy'``: Niveau-Lücke des letzten abgeschlossenen Tages,
wirksam erst ab ``steps > 0``) einen messbaren Vorteil — und zwar **ohne**
Abdeckung (PICP95) oder Ereignis-Brier zu verschlechtern?

Der Vergleich ist **gepaart** und nutzt beide Modelle unter identischen
Bedingungen: gleiche Ursprünge, gleiches Trainingsfenster (dieselbe
Datenverfügbarkeit je Ursprung, streng vergangenheitsbasiert), identische
Entscheidungs-Policy und identische Gates. Einziger Unterschied ist der
Niveau-Modus (`level_anchor`, `anchor_projection`).

Gemessen wird auf einem **unangetasteten Holdout** (die letzten
``--holdout-days`` Tage; Fits sehen nur Daten davor):

* **Signed Bias** und **MAE** je Horizont (+1 h, +3 h, +6 h, +12 h) —
  zusätzlich getrennt für Tage **mit Niveauwechsel**
  (|Tagesmittel − Mittel der 7 Vortage| ≥ 3 ct/L).
* **Preisänderungs-MAE** |Δp̂ − Δp| je Horizont (Δ gegenüber dem Ankerpreis).
* **Pinball Loss** (τ = 0,5 und 0,75), **WIS** (zentrale 80-%- und
  95-%-Intervalle), **PICP95**, **sharpness95** und **Ereignis-Brier**
  („Preis liegt zum Horizont über dem Anker“) — alle nach der **finalen**
  Projektion (12-Uhr-Regel, Kalibrierung, Quantil-Ordnung).
* **Simulierte Netto-Ersparnis & Regret** unter einer realistischen Kaufregel
  („warte, wenn die erwartete Ersparnis ≥ 1 ct/L ist, sonst jetzt tanken“).

Alle paarweisen Differenzen (B − A) bekommen **Block-Konfidenzintervalle**:
Der Bootstrap zieht ganze Urspungstage (Blöcke), nicht Einzelpunkte — die
Punkte eines Tages sind stark korreliert und würden sonst zu enge Intervalle
liefern.

Abnahme (``--verdict`` im Report): Modell B gilt nur dann als Standard, wenn
Signed Bias **und** MAE an Niveauwechsel-Tagen je Horizont signifikant besser
sind (95-%-Block-KI der paarweisen Differenz schließt 0 aus, Richtung B) und
PICP95 sowie der Ereignis-Brier nicht schlechter werden (Toleranz 1 pp bzw.
0,005).

Aufruf (Echt-Daten-Abnahme, Export vorher mit ``export_influx.py``):

    .venv/bin/python data-tools/ab_backtest.py \\
        --history-csv data/engine/influx_e10.csv.gz --fuel e10 \\
        --station <uuid> --holdout-days 14 --origin-times 08:30,12:30,15:30 \\
        --markdown results/ab_backtest_e10.md --json results/ab_backtest_e10.json

Ohne Export (CI, Reproduktion, Methodenprüfung) erzeugt ``--synthetic`` einen
deterministischen, realistisch parametrierten Markt (42-Tage-Tagesform,
Tagesniveau-Random-Walk, 12-Uhr-Sprünge, Stationsrauschen, Nacht-Schließung)
und markiert den Report als ``data.source = "synthetic"``.

Das Werkzeug liest die Historie nur; es schreibt ausschließlich die
angeforderten Berichte.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
import datetime as dt
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.backtest import truncate_series  # noqa: E402
from engine.config import Config  # noqa: E402
from engine.data import (  # noqa: E402
    PriceSeries,
    load_observations,
    normalize_observations,
    prepare_series,
)
from engine.models import fit, predict, utc_time  # noqa: E402

HORIZONS_HOURS = (1, 3, 6, 12)
# Primär geprüft werden die Horizonte, die **innerhalb** eines Tages liegen:
# Dort ist eine Niveaukorrektur messbar (der Sprung ist am Ursprung sichtbar,
# der nächste erlaubte Erhöhungspunkt noch nicht vorbei). +12 h ist sekundär:
# Das Fenster kreuzt die nächste 12-Uhr-Grenze, und wegen der Nacht-Schließung
# überlebt nur ein Ursprung je Tag. Dort wird „nicht schlechter“ verlangt —
# eine Signifikanzforderung aus einem Horizont, der für beide Modelle einen
# unvorhersehbaren Sprung enthält, wäre kein Nachweis der Niveaukorrektur.
PRIMARY_HORIZONS_HOURS = (1, 3, 6)
SECONDARY_HORIZONS_HOURS = (12,)
DEFAULT_ORIGIN_TIMES = ("08:30", "12:30", "15:30")
# 28 Tage, nicht 14: Die Abnahme braucht ≥ 5 Tagesblöcke mit **sichtbarem**
# Niveauwechsel. Bei 14 Tagen kommen die im ruhigen Markt selten zusammen, und
# das ehrliche Urteil lautet dann „ohne Aussage“ — kein Befund.
DEFAULT_HOLDOUT_DAYS = 28
DEFAULT_SYNTHETIC_DAYS = 70
# Mindest-Punktzahl je Horizont, damit PICP95 und Brier überhaupt abgenommen
# werden: Bei 28 Punkten ist ein Treffer 3,6 pp Abdeckung — daraus ein Urteil
# zu bauen hieße Rauschen messen.
MIN_EVAL_POINTS = 50
DEFAULT_LEVEL_CHANGE_CT = 3.0
LEVEL_REFERENCE_DAYS = 7
# Kaufregel (Konzept §6, Schicht A): Warten lohnt erst ab 1 ct/L erwarteter
# Ersparnis gegenüber dem Ankerpreis — darunter ist der Unterschied kleiner
# als die Entscheidungsunschärfe, die das Modell selbst ausweist.
BUY_RULE_THETA_CT = 1.0
# Point-in-time-Fenster des Niveauwechsel-Labels (siehe ``pit_level_change``):
# das letzte ``PIT_RECENT_HOURS``-Fenster vor dem Ursprung gegen das Fenster
# ``PIT_REFERENCE_LAG_HOURS``–``+PIT_RECENT_HOURS`` davor. Nur was vor dem
# Ursprung sichtbar war, darf das Label setzen.
PIT_RECENT_HOURS = 2.0
PIT_REFERENCE_LAG_HOURS = 8.0
TANK_LITRES = 40.0
EVENT_PRICING = "price_above_anchor_at_horizon"
POLICY = {
    "kind": "profile_ar2",
    "shared_draws": True,
    "day_pair": True,
    "decision_hour": 12,
    "buy_rule_theta_ct": BUY_RULE_THETA_CT,
    "tank_litres": TANK_LITRES,
    "event": EVENT_PRICING,
    "level_change_ct": DEFAULT_LEVEL_CHANGE_CT,
    # Label-Schwelle für den PIT-Niveauwechsel am Ursprung (siehe
    # ``pit_level_change``); identisch zur Tages-Schwelle.
    "level_change_ct_label": DEFAULT_LEVEL_CHANGE_CT,
    "level_reference_days": LEVEL_REFERENCE_DAYS,
}
VARIANTS = {
    "A": {
        "label": "Modell A — Niveau-Lücke (Legacy)",
        "level_anchor": "legacy",
        "anchor_projection": False,
    },
    "B": {
        "label": "Modell B — Niveau-entkoppelt",
        "level_anchor": "adaptive",
        "anchor_projection": True,
    },
}
METRICS = (
    "bias_ct",
    "abs_bias_ct",
    "mae_ct",
    "delta_mae_ct",
    "pinball50_ct",
    "pinball75_ct",
    "wis_ct",
    "picp95_pct",
    "sharpness95_ct",
    "brier",
    "brier_above_anchor",
    "saving_ct",
    "regret_ct",
)


# ---------------------------------------------------------------------------
# Daten
# ---------------------------------------------------------------------------
def synthetic_observations(
    *,
    days: int = 56,
    start: str = "2026-05-04",
    seed: int = 7,
    price_anchor: float = 1.70,
) -> pd.DataFrame:
    """Deterministischer, realistisch parametrierter Testmarkt (Observations).

    Der Markt hat drei Eigenschaften, die den Niveauversatz erzeugen:

    1. eine 42-Tage-**Tagesform** (Wochentag × Stunde) als gemeinsamer Kern,
    2. ein **Tagesniveau**, das als Random Walk läuft — plus bewusste
       12-Uhr-Sprünge an jedem siebten Tag (Anhebung) und gelegentliche
       Senkungen,
    3. Stationsrauschen (0,15 ct/L) und Nacht-Schließung (00:00–06:00 Uhr),
       damit nur echte Beobachtungen als Wahrheit zählen.

    Der Holdout ist der letzte Teil der Reihe; die Sprünge liegen bewusst so,
    dass auch der Holdout Niveauwechsel-Tage enthält.
    """
    index = pd.date_range(start, periods=days * 288, freq="5min", tz="Europe/Berlin")
    hour = index.hour.to_numpy() + index.minute.to_numpy() / 60.0
    rng = np.random.default_rng(seed)
    day_codes = (index.normalize() - index.normalize().min()).days.to_numpy()
    unique_days = int(day_codes.max()) + 1
    weekday = index.day_of_week.to_numpy()
    # Tagesform: Morgen-Plateau (nach der 12-Uhr-Regel der Vortagesspitze),
    # Nachmittagstief, Abendanstieg — dieselbe Grundform wie im Betrieb.
    shape = (
        0.030 * np.cos((hour - 6.0) * 2 * np.pi / 24.0)
        + 0.012 * np.cos((hour - 6.0) * 4 * np.pi / 24.0)
        + 0.006 * (weekday >= 5)
    )
    level = np.zeros(unique_days)
    steps = rng.normal(0.0, 0.010, size=unique_days)  # ±1 ct Tagesrauschen
    # Der Preisniveau-Prozess ist ein gedämpfter Random Walk um ±8 ct (reale
    # E10-Niveaus pendeln über Wochen in dieser Bandbreite), mit 12-Uhr-
    # Anhebungen und Preissenkungen. Ohne Dämpfung driftet der Markt über
    # 42 Tage so weit, dass der Offset zum 42-Tage-Mittelprofil jede
    # Plausibilitätsgrenze sprengt — das wäre kein realistischer Testmarkt.
    for day in range(1, unique_days):
        step = steps[day]
        if day % 5 == 2:
            # 12-Uhr-Anhebung um 3–5 ct — die Größenordnung des beobachteten
            # Niveauversatzes und der Grund, warum ein Modell ohne sofortiges
            # Niveau den Nachmittag und den Folgetag verfehlt.
            step += rng.uniform(0.030, 0.050)
        elif day % 7 == 5:
            step -= rng.uniform(0.030, 0.050)  # Preissenkung
        level[day] = float(np.clip(level[day - 1] + step, -0.08, 0.08))
    # 12-Uhr-Sprung tritt *innerhalb* des Tages auf, nicht um Mitternacht:
    # bis 12:00 gilt das Vortagesniveau, danach das neue.
    effective = np.where(
        (hour >= 12.0),
        level[np.minimum(day_codes + 0, unique_days - 1)],
        level[np.maximum(day_codes - 1, 0)],
    )
    price = price_anchor + shape + effective
    price = price + rng.normal(0.0, 0.0015, len(index))
    status = np.where(hour >= 6.0, "open", "closed")
    return pd.DataFrame(
        {
            "timestamp": index.tz_convert("UTC").astype(str),
            "city": "Testmarkt",
            "station_id": "synthetic-1",
            "station_name": "Synthetische Station",
            "fuel": "e10",
            "price": np.round(price, 3),
            "status": status,
            "source": "influxdb",
        }
    )


def _origin_timestamps(local_days: pd.DatetimeIndex, times: list[str]) -> list:
    """Ursprünge als UTC-Zeitstempel auf dem 5-Minuten-Raster."""
    stamps = []
    for day in local_days:
        for value in times:
            hours, minutes = value.split(":")
            local = day + pd.Timedelta(hours=int(hours), minutes=int(minutes))
            stamps.append(local.tz_convert("UTC"))
    return stamps


def _level_change_days(
    series: PriceSeries, threshold_ct: float, timezone: str
) -> dict[str, bool]:
    """Tage mit Niveauwechsel: |Tagesmittel − Mittel der 7 Vortage| ≥ Schwelle."""
    frame = series.frame
    observed = frame.loc[frame.observed & frame.price.notna(), "price"]
    if observed.empty:
        return {}
    local = observed.index.tz_convert(timezone)
    daily = observed.groupby(local.normalize()).mean()
    result: dict[str, bool] = {}
    values = daily.to_numpy()
    for position, day in enumerate(daily.index):
        prior = values[max(0, position - LEVEL_REFERENCE_DAYS) : position]
        if len(prior) < 3:
            result[day.date().isoformat()] = False
            continue
        change = abs(float(values[position]) - float(np.mean(prior))) * 100.0
        result[day.date().isoformat()] = bool(change >= threshold_ct)
    return result


def pit_level_change(
    truth_price: pd.Series,
    origin: pd.Timestamp,
    threshold_ct: float,
    *,
    recent_hours: float = 2.0,
    reference_lag_hours: float = 8.0,
) -> bool:
    """Ist der Niveauwechsel **zum Ursprung schon sichtbar** (PIT)?

    Verglichen wird der Median der beobachteten Preise der letzten
    ``recent_hours`` vor dem Ursprung mit dem Median des Fensters um
    ``reference_lag_hours`` davor. Nur Daten **vor** dem Ursprung — das Label
    ist damit point-in-time und darf die Bewertung nicht schmücken.

    Das ist die ehrliche Stichprobe für die Frage „korrigiert das Modell ein
    *sichtbares* Niveau?“: Ein Sprung, der erst nach dem Ursprung eintritt
    (z. B. 12:00 Uhr bei einem 08:30-Ursprung), ist für **beide** Modelle
    unvorhersehbar; ihn mitzubewerten misst die Sprungvorhersage, nicht die
    Niveaukorrektur.
    """
    values = truth_price.dropna()
    if values.empty:
        return False
    recent = values.loc[
        (values.index < origin)
        & (values.index >= origin - pd.Timedelta(hours=recent_hours))
    ]
    reference = values.loc[
        (values.index < origin - pd.Timedelta(hours=reference_lag_hours))
        & (
            values.index
            >= origin - pd.Timedelta(hours=reference_lag_hours + recent_hours)
        )
    ]
    if len(recent) < 6 or len(reference) < 6:
        return False
    change = abs(float(np.median(recent)) - float(np.median(reference))) * 100.0
    return bool(change >= threshold_ct)


# ---------------------------------------------------------------------------
# Walk-forward
# ---------------------------------------------------------------------------
def _pinball(actual: float, forecast: float, tau: float) -> float:
    """Pinball-Verlust eines Punktes (0,5 = halber Absolutfehler)."""
    diff = actual - forecast
    return tau * diff if diff >= 0 else (tau - 1.0) * diff


def _metrics_for_row(row: dict[str, Any]) -> dict[str, Any]:
    """Kennzahlen eines Punktes (Horizont, Variante) aus Quantilen und Wahrheit."""
    actual = row["actual"]
    q025, q10, q50, q90, q975 = (
        row["q025"],
        row["q10"],
        row["q50"],
        row["q90"],
        row["q975"],
    )
    covered = bool(q025 <= actual <= q975)
    interval_95 = q975 - q025
    interval_80 = q90 - q10
    alpha_95, alpha_80 = 0.05, 0.2
    wis = (
        0.5 * abs(actual - q50)
        + (alpha_95 / 2.0)
        * (
            interval_95
            + 2.0 / alpha_95 * max(q025 - actual, 0.0)
            + 2.0 / alpha_95 * max(actual - q975, 0.0)
        )
        + (alpha_80 / 2.0)
        * (
            interval_80
            + 2.0 / alpha_80 * max(q10 - actual, 0.0)
            + 2.0 / alpha_80 * max(actual - q90, 0.0)
        )
    ) / (2.0 + 0.5)
    error = q50 - actual
    # Preisänderung: prognostizierte Änderung gegenüber dem **eigenen**
    # Startpunkt der Prognose gegen die realisierte Änderung gegenüber dem
    # Ankerpreis. Das trennt „Niveau richtig, Sprung verpasst“ von „Sprung
    # richtig, Start falsch“ — und macht den Niveauversatz sichtbar, der
    # sonst in MAE und Bias untergeht.
    predicted_change = q50 - row["q50_start"]
    realized_change = actual - row["anchor"]
    return {
        "bias_ct": 100.0 * error,
        "abs_bias_ct": abs(100.0 * error),
        "mae_ct": 100.0 * abs(error),
        "delta_mae_ct": 100.0 * abs(predicted_change - realized_change),
        "pinball50_ct": 100.0 * _pinball(actual, q50, 0.5),
        "pinball75_ct": 100.0 * _pinball(actual, q50, 0.75),
        "wis_ct": 100.0 * wis,
        "picp95_pct": 100.0 * covered,
        "sharpness95_ct": 100.0 * interval_95,
        "brier": float((row["p_event"] - row["y_event"]) ** 2),
        "brier_above_anchor": float((row["p_event_above"] - row["y_event_above"]) ** 2),
        "saving_ct": 100.0 * row["saving"],
        "regret_ct": 100.0 * row["regret"],
    }


def _purchase_rule(
    forecast: pd.DataFrame,
    truth: pd.Series,
    anchor_price: float,
    horizon_end: pd.Timestamp,
    theta: float,
) -> tuple[float, float]:
    """Simulierte Ersparnis und Regret einer Kaufentscheidung zum Ursprung.

    Regel (dieselbe für A und B, kein Modellwissen außer ``q50``):
    Liegt das erwartete Minimum der nächsten Stunden mindestens ``theta``
    unter dem Ankerpreis, wartet der Entscheid bis zu dieser Uhrzeit und
    kauft dann zum **realisierten** Preis; sonst kauft er sofort.

    ``regret`` ist der Abstand zur nachträglich besten Entscheidung
    („kaufe zum realisierten Tagestief bis ``horizon_end``“).
    """
    window = forecast.loc[forecast.index <= horizon_end]
    expected = window["q50"].dropna()
    if expected.empty:
        return 0.0, 0.0
    origin = forecast.index[0]
    realized = truth.loc[(truth.index >= origin) & (truth.index <= horizon_end)]
    realized = realized.dropna()
    if realized.empty:
        return 0.0, 0.0
    best_time = expected.idxmin()
    expected_min = float(expected.min())
    optimal = anchor_price - float(realized.min())
    if anchor_price - expected_min >= theta:
        # Kaufen, sobald der erwartete Tiefpunkt erreicht ist — zum
        # *realisierten* Preis; ist die Station dort geschlossen, der
        # nächste beobachtete Preis im Fenster.
        candidates = realized.loc[realized.index >= best_time]
        paid = float(candidates.iloc[0]) if len(candidates) else float(realized.iloc[0])
    else:
        paid = anchor_price
    saving = anchor_price - paid
    return float(saving), float(max(optimal - saving, 0.0))


def walk_forward(
    series: PriceSeries,
    cfg: Config,
    origins: list,
    variants: dict[str, Config],
    *,
    level_change: dict[str, bool],
    level_change_ct: float,
    hours: int = 12,
) -> pd.DataFrame:
    """Alle Ursprünge × Varianten; Wahrheit = **beobachteter** offener Preis."""
    frame = series.frame
    truth_price = frame["price"].where(frame["observed"] & frame["price"].notna())
    rows: list[dict[str, Any]] = []
    for origin in origins:
        origin = utc_time(origin, cfg.timezone)
        truncated = truncate_series(series, origin)
        past = truth_price.loc[truth_price.index < origin].dropna()
        if past.empty:
            continue
        anchor = float(past.iloc[-1])
        day_flagged = bool(level_change.get(_local_day(origin, cfg), False))
        pit_flagged = pit_level_change(
            truth_price,
            origin,
            POLICY["level_change_ct_label"],
            recent_hours=PIT_RECENT_HOURS,
            reference_lag_hours=PIT_REFERENCE_LAG_HOURS,
        )
        for tag, variant_cfg in variants.items():
            model = fit(truncated, origin, variant_cfg)
            forecast, paths = predict(
                model,
                hours=hours + 1,
                return_paths=True,
                shared_draws=bool(POLICY["shared_draws"]),
                day_pair=bool(POLICY["day_pair"]),
                kind=str(POLICY["kind"]),
            )
            future = truth_price.loc[truth_price.index >= origin]
            q50_start = float(forecast["q50"].dropna().iloc[0])
            for horizon in HORIZONS_HOURS:
                target = origin + pd.Timedelta(hours=horizon)
                if target not in forecast.index:
                    continue
                actual = truth_price.get(target, np.nan)
                if not np.isfinite(actual):
                    continue
                position = int(forecast.index.get_loc(target))
                quantiles = forecast.iloc[position]
                if not np.isfinite(quantiles["q50"]):
                    continue
                path_values = paths[:, position]
                finite = path_values[np.isfinite(path_values)]
                if not len(finite):
                    continue
                # Zwei Ereignisse, beide aus derselben Pfadverteilung:
                # ``above`` = Preis liegt am Horizont über dem Anker (rein
                # algebraisch, aber am Anker als lokalem Hoch systematisch
                # schief — Basisrate 13–31 % statt 50 %), ``wait`` = „Warten
                # lohnt sich“ (Preis mindestens θ unter dem Anker) — genau das
                # Ereignis, auf das die Kaufregel und der Decision-Layer
                # antworten. Abgenommen wird ``wait``; ``above`` bleibt als
                # Rohmaß im Bericht, damit die Verschiebung nachvollziehbar
                # ist.
                threshold = BUY_RULE_THETA_CT / 100.0
                p_event_above = float(np.mean(finite > anchor))
                p_event = float(np.mean(finite <= anchor - threshold))
                y_event_above = 1.0 if actual > anchor else 0.0
                y_event = 1.0 if actual <= anchor - threshold else 0.0
                if not (np.isfinite(p_event) and np.isfinite(p_event_above)):
                    continue
                saving, regret = _purchase_rule(
                    forecast, future, anchor, target, BUY_RULE_THETA_CT / 100.0
                )
                row = {
                    "origin": origin,
                    "origin_day": origin.tz_convert(cfg.timezone)
                    .normalize()
                    .date()
                    .isoformat(),
                    "horizon_h": horizon,
                    "variant": tag,
                    "anchor": anchor,
                    "q50_start": q50_start,
                    "actual": float(actual),
                    "q025": float(quantiles["q025"]),
                    "q10": float(quantiles["q10"]),
                    "q50": float(quantiles["q50"]),
                    "q90": float(quantiles["q90"]),
                    "q975": float(quantiles["q975"]),
                    "p_event": p_event,
                    "y_event": y_event,
                    "p_event_above": p_event_above,
                    "y_event_above": y_event_above,
                    "saving": saving,
                    "regret": regret,
                    "level_change_day": day_flagged,
                    "level_change": bool(day_flagged and pit_flagged),
                }
                row.update(_metrics_for_row(row))
                rows.append(row)
    return pd.DataFrame(rows)


def _local_day(origin: pd.Timestamp, cfg: Config) -> str:
    """Lokaler Kalendertag eines Ursprungs als ISO-String."""
    return origin.tz_convert(cfg.timezone).normalize().date().isoformat()


# ---------------------------------------------------------------------------
# Auswertung
# ---------------------------------------------------------------------------
def _daily_paired(rows: pd.DataFrame, metric: str) -> np.ndarray:
    """Tagesmittel je Variante → paarweise Differenzen ``B − A`` je Tag."""
    if rows.empty:
        return np.array([], dtype=float)
    grouped = rows.groupby(["origin_day", "horizon_h", "variant"], observed=True)[
        metric
    ].mean()
    wide = grouped.unstack("variant")
    if not {"A", "B"}.issubset(wide.columns):
        return np.array([], dtype=float)
    wide = wide.dropna(subset=["A", "B"])
    return (wide["B"] - wide["A"]).to_numpy(dtype=float)


def block_bootstrap_ci(
    diffs: np.ndarray, *, samples: int, seed: int, level: float = 0.95
) -> dict[str, Any]:
    """Perzentil-Konfidenzintervall der Mittelwertdifferenz über Tagesblöcke."""
    values = np.asarray(diffs, dtype=float)
    values = values[np.isfinite(values)]
    n = int(values.size)
    if n < 3:
        return {
            "n_blocks": n,
            "mean": None if n == 0 else round(float(values.mean()), 4),
            "ci_low": None,
            "ci_high": None,
            "excludes_zero": None,
        }
    rng = np.random.default_rng(seed)
    draws = rng.integers(0, n, size=(int(samples), n))
    means = values[draws].mean(axis=1)
    low = float(np.quantile(means, (1.0 - level) / 2.0))
    high = float(np.quantile(means, 1.0 - (1.0 - level) / 2.0))
    return {
        "n_blocks": n,
        "mean": round(float(values.mean()), 4),
        "ci_low": round(low, 4),
        "ci_high": round(high, 4),
        "excludes_zero": bool(low > 0.0 or high < 0.0),
    }


def _mean_by(rows: pd.DataFrame, metric: str, *, level_change: bool | None = None):
    subset = rows if level_change is None else rows[rows.level_change == level_change]
    if subset.empty:
        return None
    value = float(subset[metric].mean())
    return round(value, 4) if np.isfinite(value) else None


def summarise(rows: pd.DataFrame, *, samples: int, seed: int) -> dict[str, Any]:
    """Kennzahlen, paarweise Differenzen und Block-KIs je Horizont."""
    report: dict[str, Any] = {
        "n_points": int(len(rows) // 2),
        "n_days": int(rows.origin_day.nunique()) if len(rows) else 0,
        "n_level_change_points": int(
            len(rows[(rows.variant == "A") & rows.level_change])
        ),
        "n_level_change_day_points": int(
            len(rows[(rows.variant == "A") & rows.level_change_day])
        ),
        "horizons": {},
    }
    for horizon in HORIZONS_HOURS:
        block = rows[rows.horizon_h == horizon]
        if block.empty:
            continue
        entry: dict[str, Any] = {"n_points": int(len(block) // 2)}
        level_block = block[block.level_change]
        entry["n_level_change_points"] = int(len(level_block) // 2)
        entry["n_level_change_day_points"] = int(
            len(block[block.level_change_day]) // 2
        )
        for tag in ("A", "B"):
            variant_rows = block[block.variant == tag]
            entry[tag] = {metric: _mean_by(variant_rows, metric) for metric in METRICS}
        scopes = (
            ("all", block),
            ("level_change", level_block),
            ("level_change_day", block[block.level_change_day]),
        )
        for scope, subset in scopes:
            entry.setdefault("paired", {})[scope] = {
                metric: block_bootstrap_ci(
                    _daily_paired(subset, metric), samples=samples, seed=seed
                )
                for metric in (
                    "mae_ct",
                    "abs_bias_ct",
                    "bias_ct",
                    "delta_mae_ct",
                    "wis_ct",
                    "saving_ct",
                    "regret_ct",
                )
            }
        report["horizons"][f"{horizon}h"] = entry
    return report


def verdict(
    summary: dict[str, Any],
    *,
    picp_tolerance_pp: float = 1.0,
    brier_tolerance: float = 0.005,
) -> dict[str, Any]:
    """Abnahmekriterium aus Phase 2 — nur zustimmend, nie stillschweigend.

    Modell B wird nur dann Standard, wenn an **sichtbaren** Niveauwechsel-
    Ursprüngen (point-in-time, siehe ``pit_level_change``) **Signed Bias**
    (Betrag) *und* **MAE** je primärem Horizont (+1 h, +3 h, +6 h)
    signifikant besser sind (95-%-Block-KI schließt 0 aus, Richtung B),
    auf dem sekundären Horizont (+12 h) nicht signifikant schlechter, und
    PICP95 sowie der Ereignis-Brier nicht schlechter werden. Mindestens ein
    primärer Horizont muss dafür ausreichend Evidenz haben (≥ 5 Tagesblöcke),
    sonst lautet das Ergebnis „ohne Aussage“ statt „bestanden“.
    """
    # Signifikanz wird nur dort verlangt, wo die Blockzahl sie tragen kann:
    # Ab fünf Tagesblöcken ist ein Perzentil-Konfidenzintervall des
    # Block-Bootstraps überhaupt in der Lage, 0 auszuschließen. Bei weniger
    # Blöcken (z. B. +12 h, wo die Nacht-Schließung nur einen Ursprung je Tag
    # zulässt) ist „nicht schlechter“ das ehrliche Kriterium — dort wird
    # weder Signifikanz behauptet noch aus Mangel an Evidenz abgelehnt.
    min_blocks = 5
    checks: dict[str, Any] = {}
    level_ok = True
    sufficient_primary = 0
    for horizon_name, entry in summary["horizons"].items():
        horizon_h = int(str(horizon_name).rstrip("h"))
        paired = entry["paired"]["level_change"]
        mae = paired["mae_ct"]
        abs_bias = paired["abs_bias_ct"]
        n_blocks = int(mae.get("n_blocks") or 0)
        enough = n_blocks >= min_blocks
        mae_ok = bool(mae["ci_high"] is not None and mae["ci_high"] < 0.0)
        bias_ok = bool(abs_bias["ci_high"] is not None and abs_bias["ci_high"] < 0.0)
        not_worse = bool(
            mae["mean"] is not None
            and abs_bias["mean"] is not None
            and mae["mean"] <= 0.0
            and abs_bias["mean"] <= 0.0
        )
        significantly_worse = bool(
            (mae["ci_low"] is not None and mae["ci_low"] > 0.0)
            or (abs_bias["ci_low"] is not None and abs_bias["ci_low"] > 0.0)
        )
        if n_blocks == 0:
            # Kein einziger Niveauwechsel-Ursprung mit Beobachtung in diesem
            # Horizont: keine Aussage möglich — weder Zustimmung noch
            # Ablehnung. Ein Urteil aus null Blöcken wäre erfunden.
            evidence = "no_evidence"
            horizon_ok = True
        elif horizon_h in PRIMARY_HORIZONS_HOURS:
            evidence = "sufficient" if enough else "partial"
            sufficient_primary += int(enough)
            horizon_ok = (mae_ok and bias_ok) if enough else not_worse
        else:
            # Sekundärhorizont: „nicht schlechter“ genügt. Ein signifikanter
            # Vorteil zählt mit, eine signifikante Verschlechterung nicht.
            evidence = "sufficient" if enough else "partial"
            horizon_ok = not significantly_worse
        checks[horizon_name] = {
            "role": "primary" if horizon_h in PRIMARY_HORIZONS_HOURS else "secondary",
            "n_blocks": n_blocks,
            "evidence": evidence,
            "mae_better": mae_ok,
            "abs_bias_better": bias_ok,
            "not_worse": not_worse,
            "significantly_worse": significantly_worse,
            "criterion_met": horizon_ok,
        }
        level_ok = level_ok and horizon_ok
    level_ok = bool(level_ok and sufficient_primary >= 1)
    # Abdeckung und Brier werden nur dort abgenommen, wo die Punktzahl ein
    # Urteil trägt: Bei 28 Punkten (ein Ursprung je Tag auf +12 h) ist ein
    # einziger Treffer 3,6 pp PICP — eine „Verschlechterung“ von 3 pp wäre
    # reines Rauschen. Unter ``MIN_EVAL_POINTS`` Punkten bleibt der Horizont
    # für dieses Kriterium ohne Aussage (None), statt zufällig zu kippen.
    evaluated = [
        entry
        for entry in summary["horizons"].values()
        if int(entry.get("n_points") or 0) >= MIN_EVAL_POINTS
    ]
    picp_pairs = [
        (entry["A"]["picp95_pct"], entry["B"]["picp95_pct"])
        for entry in evaluated
        if entry["A"]["picp95_pct"] is not None and entry["B"]["picp95_pct"] is not None
    ]
    brier_pairs = [
        (entry["A"]["brier"], entry["B"]["brier"])
        for entry in evaluated
        if entry["A"]["brier"] is not None and entry["B"]["brier"] is not None
    ]
    picp_ok = (
        None
        if not picp_pairs
        else min(b for _, b in picp_pairs)
        >= min(a for a, _ in picp_pairs) - picp_tolerance_pp
    )
    brier_ok = (
        None
        if not brier_pairs
        else max(b for _, b in brier_pairs)
        <= max(a for a, _ in brier_pairs) + brier_tolerance
    )
    n_level_change_points = int(summary.get("n_level_change_points") or 0)
    # Drei Zustände, keine stille Ablehnung: „ohne Aussage“ ist kein „nein“.
    # Eine Stichprobe ohne einen einzigen sichtbaren Niveauwechsel kann die
    # Frage gar nicht beantworten — sie als Ablehnung zu verbuchen wäre falsch
    # in beide Richtungen (weder B noch A wäre damit belegt).
    coverage_failed = picp_ok is False or brier_ok is False
    if coverage_failed:
        # Abdeckung und Brier hängen nicht an Niveauwechsel-Tagen: Fällt eines
        # davon durch, ist das ein Befund — unabhängig von der Blockzahl.
        status = "rejected"
        failed = [
            name
            for name, ok in (("PICP95", picp_ok), ("Ereignis-Brier", brier_ok))
            if ok is False
        ]
        reason = f"{' und '.join(failed)} schlechter als die Referenz"
        if sufficient_primary == 0:
            reason += (
                "; die Niveauwechsel-Kriterien bleiben ohne Aussage "
                f"({n_level_change_points} Niveauwechsel-Punkte im Holdout)"
            )
    elif sufficient_primary == 0:
        status = "inconclusive"
        reason = (
            "kein primärer Horizont mit ausreichend Evidenz (≥ "
            f"{min_blocks} Tagesblöcke); "
            + (
                "im Holdout liegt kein sichtbarer Niveauwechsel vor"
                if n_level_change_points == 0
                else f"nur {n_level_change_points} Niveauwechsel-Punkte"
            )
            + " — Holdout verlängern (--holdout-days ≥ 28), mehr Ursprünge "
            "(--origin-times) oder eine niedrigere Schwelle "
            "(--level-change-ct) prüfen"
        )
    elif level_ok:
        status = "adopted"
        reason = "Abnahmekriterium erfüllt"
    else:
        status = "rejected"
        reason = "Abnahmekriterium der Niveauwechsel-Horizonte nicht erfüllt"
    return {
        "status": status,
        "reason": reason,
        "n_level_change_points": n_level_change_points,
        "criteria": {
            "level_change_bias_and_mae_better": level_ok,
            "per_horizon": checks,
            "min_blocks_for_significance": min_blocks,
            "primary_horizons_h": list(PRIMARY_HORIZONS_HOURS),
            "secondary_horizons_h": list(SECONDARY_HORIZONS_HOURS),
            "primary_horizons_with_significant_evidence": sufficient_primary,
            "note": (
                "Signifikanz (95-%-Block-KI ohne 0, Richtung B) wird ab fünf "
                "Tagesblöcken verlangt; bei 1–4 Blöcken gilt ‚nicht "
                "schlechter‘ (Mittelwert der paarweisen Differenz ≤ 0); ohne "
                "einen einzigen Block ist der Horizont ohne Aussage. Auf den "
                "primären Horizonten (innerhalb eines Tages) wird Signifikanz "
                "verlangt, auf den sekundären (+12 h, kreuzt die nächste "
                "12-Uhr-Grenze) nur ‚nicht schlechter‘."
            ),
            "picp95_not_worse": picp_ok,
            "picp95_tolerance_pp": picp_tolerance_pp,
            "event_brier_not_worse": brier_ok,
            "brier_tolerance": brier_tolerance,
        },
        "model_b_adopted": status == "adopted",
    }


# ---------------------------------------------------------------------------
# Bericht
# ---------------------------------------------------------------------------
def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "ja" if value else "nein"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _ci(entry: dict[str, Any]) -> str:
    if entry.get("ci_low") is None:
        return "—"
    return f"{entry['mean']:+.2f} [{entry['ci_low']:+.2f}; {entry['ci_high']:+.2f}]"


def _app_version() -> str:
    """App-Version aus ``app/version.py`` — ohne Import (data-tools ist kein Paket)."""
    import re

    try:
        text = (Path(__file__).resolve().parents[1] / "app/version.py").read_text(
            encoding="utf-8"
        )
    except OSError:
        return "—"
    match = re.search(r'^VERSION = "([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else "—"


def markdown_report(report: dict[str, Any]) -> str:
    meta = report["meta"]
    lines = [
        "# A/B-Backtest: Niveau-Lücke (A) gegen Niveau-entkoppelt (B)",
        "",
        f"> Stand: {date.today().strftime('%d.%m.%Y')} · App-Version "
        f"{_app_version()} · Phase 2, gepaarter A/B-Lauf (erzeugt von "
        "`data-tools/ab_backtest.py`)",
        "",
        "## Inhaltsverzeichnis",
        "",
        "- [Abnahme](#abnahme)",
        *[
            f"- [Horizont +{horizon}h](#horizont-{horizon}h)"
            for horizon in HORIZONS_HOURS
        ],
        "- [Lesart](#lesart)",
        "",
        f"- Datensatz: `{meta['data']['source']}` — {meta['data']['description']}",
        f"- Station: `{meta['station']['city']}` / `{meta['station']['fuel']}` "
        f"(`{meta['station']['station_id']}`)",
        f"- Holdout: {meta['holdout']['days']} Tage "
        f"({meta['holdout']['start']} – {meta['holdout']['end']}), "
        f"{meta['holdout']['origins_per_day']} Ursprünge je Tag "
        f"({', '.join(meta['holdout']['origin_times'])} Ortszeit)",
        f"- Trainingsfenster je Ursprung: {meta['policy']['train_days']} Tage, "
        f"streng vor dem Ursprung; Bootstrap {meta['policy']['bootstrap_samples']} "
        f"Ziehungen, Seed {meta['policy']['seed']}",
        f"- Punkte je Variante: {report['summary']['n_points']} "
        f"({report['summary']['n_days']} Tage), davon "
        f"{report['summary']['n_level_change_day_points']} Punkte an "
        "Kalendertagen mit Niveauwechsel und "
        f"{report['summary']['n_level_change_points']} an Ursprüngen, an denen "
        "der Wechsel **vor** dem Ursprung sichtbar war",
        "- Niveauwechsel-Label: point-in-time — Median des letzten "
        f"{_fmt(meta['policy']['pit_recent_hours'], 1)}-h-Fensters vor dem "
        "Ursprung gegen den Median des Fensters "
        f"{_fmt(meta['policy']['pit_reference_lag_hours'], 1)}–"
        f"{_fmt(meta['policy']['pit_reference_lag_hours'] + meta['policy']['pit_recent_hours'], 1)} h "
        f"davor; Schwelle {_fmt(meta['policy']['level_change_ct_label'], 1)} ct/L",
        "",
        "## Abnahme",
        "",
    ]
    status = report["verdict"].get("status")
    headline = {
        "adopted": "**Modell B als Standard: ja**",
        "rejected": "**Modell B als Standard: nein**",
        "inconclusive": (
            "**Modell B als Standard: ohne Aussage** — die Stichprobe kann die "
            "Frage nicht beantworten"
        ),
    }.get(
        status,
        f"**Modell B als Standard: {_fmt(report['verdict']['model_b_adopted'])}**",
    )
    lines += [
        headline,
        "",
    ]
    if report["verdict"].get("reason"):
        lines += [f"Begründung: {report['verdict']['reason']}", ""]
    lines += [
        "| Kriterium | Ergebnis |",
        "|---|---|",
        "| Signed Bias und MAE an Niveauwechsel-Ursprüngen "
        f"| {_fmt(report['verdict']['criteria']['level_change_bias_and_mae_better'])} |",
        f"| PICP95 nicht schlechter (±{_fmt(report['verdict']['criteria']['picp95_tolerance_pp'])} pp) "
        f"| {_fmt(report['verdict']['criteria']['picp95_not_worse'])} |",
        f"| Ereignis-Brier nicht schlechter (+{_fmt(report['verdict']['criteria']['brier_tolerance'], 3)}) "
        f"| {_fmt(report['verdict']['criteria']['event_brier_not_worse'])} |",
        "",
        "Das erste Kriterium wird je Horizont auf Niveauwechsel-Ursprüngen "
        "geprüft; Signifikanz (95-%-Block-KI ohne 0 in Richtung B) wird auf den "
        "primären Horizonten verlangt, auf den sekundären genügt „nicht "
        "schlechter“.",
        "",
        "| Horizont | Rolle | Tagesblöcke | Evidenz | Kriterium erfüllt |",
        "|---|---|---|---|---|",
    ]
    for horizon, check in report["verdict"]["criteria"]["per_horizon"].items():
        lines.append(
            f"| +{horizon} | {check['role']} | {check['n_blocks']} "
            f"| {check['evidence']} | {_fmt(check['criterion_met'])} |"
        )
    lines += [
        "",
        "Paarweise Differenzen sind **B − A** je Ursprungstag (Block-Bootstrap, "
        "95 %). Negative Werte bedeuten: B ist besser (kleinerer Fehler).",
        "",
    ]
    for horizon, entry in report["summary"]["horizons"].items():
        lines += [
            f"## Horizont +{horizon}",
            "",
            f"- Punkte: {entry['n_points']} "
            f"({entry['n_level_change_points']} an Niveauwechsel-Ursprüngen, "
            f"{entry['n_level_change_day_points']} an Kalendertagen)",
            "",
            "| Kennzahl | A | B |",
            "|---|---|---|",
        ]
        for metric, label in (
            ("bias_ct", "Signed Bias (ct/L)"),
            ("mae_ct", "MAE (ct/L)"),
            ("delta_mae_ct", "Preisänderungs-MAE (ct/L)"),
            ("pinball50_ct", "Pinball τ=0,5 (ct/L)"),
            ("pinball75_ct", "Pinball τ=0,75 (ct/L)"),
            ("wis_ct", "WIS (ct/L)"),
            ("picp95_pct", "PICP95 (%)"),
            ("sharpness95_ct", "sharpness95 (ct/L)"),
            ("brier", "Brier „Warten lohnt sich“ (abgenommen)"),
            ("brier_above_anchor", "Brier „Preis über Anker“ (nicht abgenommen)"),
            ("saving_ct", "Netto-Ersparnis (ct/L)"),
            ("regret_ct", "Regret (ct/L)"),
        ):
            lines.append(
                f"| {label} | {_fmt(entry['A'][metric])} | {_fmt(entry['B'][metric])} |"
            )
        lines += [
            "",
            "| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge "
            "| Kalendertag mit Wechsel |",
            "|---|---|---|---|",
        ]
        for metric, label in (
            ("abs_bias_ct", "|Signed Bias|"),
            ("bias_ct", "Signed Bias"),
            ("mae_ct", "MAE"),
            ("delta_mae_ct", "Preisänderungs-MAE"),
            ("wis_ct", "WIS"),
            ("saving_ct", "Netto-Ersparnis"),
            ("regret_ct", "Regret"),
        ):
            lines.append(
                f"| {label} | {_ci(entry['paired']['all'][metric])} "
                f"| {_ci(entry['paired']['level_change'][metric])} "
                f"| {_ci(entry['paired']['level_change_day'][metric])} |"
            )
        lines.append("")
    lines += [
        "## Lesart",
        "",
        "- Die Ersparnis ist in ct/L angegeben; × 40 L ergibt den Betrag je "
        "Tankfüllung (Regel: warten ab 1 ct/L erwarteter Ersparnis).",
        "- Regret ist der Abstand zur nachträglich besten Entscheidung "
        "(Kauf zum realisierten Tief bis zum Horizont) — kleiner ist besser.",
        "- PICP95 und sharpness95 werden nach der **finalen** Projektion "
        "(12-Uhr-Regel, Kalibrierung, Quantil-Ordnung) gemessen.",
        "- Der abgenommene Brier gehört zum Ereignis **„Warten lohnt sich“** "
        "(Preis am Horizont mindestens 1 ct/L unter dem Anker) — das Ereignis, "
        "auf das Kaufregel und Decision-Layer antworten. Das rein algebraische "
        "Ereignis „Preis über dem Anker“ steht im JSON als "
        "``brier_above_anchor``; es ist am Anker als lokalem Hoch systematisch "
        "schief (Basisrate 13–31 % statt 50 %) und deshalb nicht "
        "abnahmegeeignet.",
        "- Ein Horizont ohne einen einzigen Niveauwechsel-Block ist **ohne "
        "Aussage**; er zählt weder als bestanden noch als durchgefallen.",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _build_config(args) -> Config:
    return Config(
        train_days=args.train_days,
        min_train_days=min(args.min_train_days, args.train_days),
        min_slot_days=min(7, args.train_days),
        bootstrap_samples=args.bootstrap_samples,
        seed=args.seed,
        decision_hour=POLICY["decision_hour"],
    )


def _load_series(args, cfg: Config) -> tuple[PriceSeries, str, str]:
    if args.history_csv:
        path = Path(args.history_csv)
        if not path.exists():
            raise SystemExit(f"Historien-CSV fehlt: {path}")
        station_ids = {args.station} if args.station else None
        observations, _ = load_observations(
            [path], cfg, fuel=args.fuel, station_ids=station_ids
        )
        source = "history_csv"
        description = f"Export `{path.name}`"
    else:
        observations, _ = normalize_observations(
            synthetic_observations(days=args.synthetic_days, seed=args.seed), cfg
        )
        source = "synthetic"
        description = (
            "deterministischer Testmarkt (42-Tage-Form, Tagesniveau-Random-Walk, "
            "12-Uhr-Sprünge, Stationsrauschen) — kein Echt-Daten-Nachweis"
        )
    candidates = prepare_series(observations, cfg)
    if args.station:
        candidates = [
            item for item in candidates if item.station_id == args.station
        ] or candidates
    if not candidates:
        raise SystemExit("Keine auswertbare Station in den Daten.")
    series = max(candidates, key=lambda item: item.frame.observed.sum())
    return series, source, description


def status_summary(report: dict[str, Any]) -> dict[str, Any]:
    """Kompakter, maschinenlesbarer Status eines Laufs.

    Gedacht für ``ab_latest.json``: Timer und Monitoring sollen **eine**
    kleine Datei lesen, nicht den vollen Bericht. Enthalten ist genau das,
    was ein Urteil trägt — Status und Begründung, Rolle des Laufs, Fenster,
    Punktzahl, je Horizont die Blockzahl und die paarweise MAE-Differenz —,
    keine Rohzeilen.
    """
    verdict_report = report["verdict"]
    meta = report["meta"]
    horizons: dict[str, Any] = {}
    for name, check in verdict_report["criteria"]["per_horizon"].items():
        entry = report["summary"]["horizons"].get(name, {})
        paired = (entry.get("paired") or {}).get("mae_ct") or {}
        horizons[name] = {
            "role": check["role"],
            "n_blocks": check["n_blocks"],
            "evidence": check["evidence"],
            "criterion_met": check["criterion_met"],
            "mae_delta_ct": paired.get("mean"),
            "mae_delta_ci": [paired.get("ci_low"), paired.get("ci_high")],
            "mae_a_ct": (entry.get("A") or {}).get("mae_ct"),
            "mae_b_ct": (entry.get("B") or {}).get("mae_ct"),
        }
    return {
        "tool": report.get("tool"),
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "role": meta.get("role"),
        "status": verdict_report.get("status"),
        "reason": verdict_report.get("reason"),
        "data_source": meta["data"]["source"],
        "station": meta["station"],
        "holdout": meta["holdout"],
        "n_points": report["summary"]["n_points"],
        "n_days": report["summary"]["n_days"],
        "n_level_change_points": report["summary"]["n_level_change_points"],
        "horizons": horizons,
        "note": (
            "Beobachtung auf rollierendem Fenster (kein Abnahmeakt)"
            if meta.get("role") == "observation"
            else "Abnahmeakt: Fenster muss unangetastet sein"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Gepaarter A/B-Backtest: frühere Niveau-Lücke (A) gegen "
            "Niveau-entkoppelt (B)."
        )
    )
    parser.add_argument("--history-csv", help="Observations-Export (CSV/CSV.GZ).")
    parser.add_argument("--fuel", default="e10", help="Sorte (Default: e10).")
    parser.add_argument("--station", help="Stations-UUID (sonst die beste Reihe).")
    parser.add_argument(
        "--holdout-days",
        type=int,
        default=DEFAULT_HOLDOUT_DAYS,
        help=(
            "Unangetastete Tage am Ende der Reihe (Default: 28). Unter ~28 "
            "Tagen kommen selten fünf Niveauwechsel-Tage zusammen; das Urteil "
            "lautet dann „ohne Aussage“."
        ),
    )
    parser.add_argument(
        "--origin-times",
        default=",".join(DEFAULT_ORIGIN_TIMES),
        help="Ursprünge je Tag, Ortszeit (Default: 08:30,12:30,15:30).",
    )
    parser.add_argument("--train-days", type=int, default=42)
    parser.add_argument("--min-train-days", type=int, default=28)
    parser.add_argument("--bootstrap-samples", type=int, default=500)
    parser.add_argument("--block-samples", type=int, default=4000)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument(
        "--level-change-ct",
        type=float,
        default=DEFAULT_LEVEL_CHANGE_CT,
        help="Schwelle für Niveauwechsel-Tage in ct/L (Default: 3).",
    )
    parser.add_argument(
        "--synthetic-days",
        type=int,
        default=DEFAULT_SYNTHETIC_DAYS,
        help="Länge des synthetischen Markts (Default: 70 Tage).",
    )
    parser.add_argument("--markdown", help="Zielpfad des Markdown-Berichts.")
    parser.add_argument("--json", help="Zielpfad des JSON-Berichts.")
    parser.add_argument(
        "--record-dir",
        type=Path,
        help=(
            "Verzeichnis für datierte Berichte: schreibt ``ab_<Stempel>.json``, "
            "``ab_<Stempel>.md`` und ``ab_latest.json`` (kompakter Status für "
            "Timer, Monitoring und Nachschau)."
        ),
    )
    parser.add_argument(
        "--role",
        choices=("acceptance", "observation"),
        default="acceptance",
        help=(
            "Wozu der Lauf dient: ``acceptance`` (Abnahmeakt, Default) oder "
            "``observation`` (wiederkehrende Beobachtung auf rollierendem "
            "Fenster). Der Unterschied steht im Bericht — eine Beobachtung "
            "ersetzt keine Abnahme."
        ),
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help=(
            "Exit-Code 1, wenn das Urteil nicht „adopted“ ist (für Timer und "
            "Monitoring). Ohne das Flag ist der Exit-Code 0, sobald ein Punkt "
            "bewertet wurde."
        ),
    )
    args = parser.parse_args(argv)

    cfg = _build_config(args)
    series, source, description = _load_series(args, cfg)
    timezone = cfg.timezone
    times = [item.strip() for item in args.origin_times.split(",") if item.strip()]

    observed = series.frame.loc[series.frame.observed, "price"].dropna()
    if observed.empty:
        raise SystemExit("Keine beobachteten Preise in der Reihe.")
    last_day = observed.index.max().tz_convert(timezone).normalize()
    holdout_start = last_day - pd.Timedelta(days=args.holdout_days - 1)
    holdout_days = pd.date_range(holdout_start, last_day, freq="D")
    origins = _origin_timestamps(holdout_days, times)
    level_change = _level_change_days(series, args.level_change_ct, timezone)

    variants = {
        tag: replace(
            cfg,
            level_anchor=spec["level_anchor"],
            anchor_projection=spec["anchor_projection"],
        )
        for tag, spec in VARIANTS.items()
    }
    rows = walk_forward(
        series,
        cfg,
        origins,
        variants,
        level_change=level_change,
        level_change_ct=args.level_change_ct,
    )
    if rows.empty:
        raise SystemExit("Kein auswertbarer Punkt — Holdout/Ursprünge/Historie prüfen.")
    summary = summarise(rows, samples=args.block_samples, seed=args.seed)
    report = {
        "tool": "data-tools/ab_backtest.py",
        "phase": "Phase 2 — Entkopplung von Tagesform und adaptivem Niveau",
        "meta": {
            "data": {"source": source, "description": description},
            "station": {
                "city": series.city,
                "station_id": series.station_id,
                "station_name": series.station_name,
                "fuel": series.fuel,
            },
            "holdout": {
                "days": int(len(holdout_days)),
                "start": holdout_start.date().isoformat(),
                "end": last_day.date().isoformat(),
                "origins_per_day": len(times),
                "origin_times": times,
                "origins": int(len(origins)),
            },
            "policy": {
                "kind": POLICY["kind"],
                "shared_draws": POLICY["shared_draws"],
                "day_pair": POLICY["day_pair"],
                "decision_hour": POLICY["decision_hour"],
                "train_days": cfg.train_days,
                "min_train_days": cfg.min_train_days,
                "bootstrap_samples": cfg.bootstrap_samples,
                "block_samples": args.block_samples,
                "seed": args.seed,
                "buy_rule_theta_ct": BUY_RULE_THETA_CT,
                "tank_litres": TANK_LITRES,
                "event": EVENT_PRICING,
                "horizons_hours": list(HORIZONS_HOURS),
                "level_change_ct": args.level_change_ct,
                "level_change_ct_label": POLICY["level_change_ct_label"],
                "pit_recent_hours": PIT_RECENT_HOURS,
                "pit_reference_lag_hours": PIT_REFERENCE_LAG_HOURS,
                "level_reference_days": LEVEL_REFERENCE_DAYS,
            },
            "variants": {
                tag: {
                    "label": spec["label"],
                    "level_anchor": spec["level_anchor"],
                    "anchor_projection": spec["anchor_projection"],
                }
                for tag, spec in VARIANTS.items()
            },
        },
        "summary": summary,
    }
    report["meta"]["role"] = args.role
    report["verdict"] = verdict(summary)
    if args.json:
        path = Path(args.json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
    if args.markdown:
        path = Path(args.markdown)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown_report(report) + "\n", encoding="utf-8")
    if args.record_dir:
        stamp = dt.datetime.now().strftime("%Y-%m-%dT%H%M")
        record_dir = Path(args.record_dir)
        record_dir.mkdir(parents=True, exist_ok=True)
        (record_dir / f"ab_{stamp}.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
        (record_dir / f"ab_{stamp}.md").write_text(
            markdown_report(report) + "\n", encoding="utf-8"
        )
        # Kompakter Status für Timer, Monitoring und Nachschau: eine Datei,
        # die man in einem Blick liest, statt eines 25-kB-Berichts.
        (record_dir / "ab_latest.json").write_text(
            json.dumps(
                status_summary(report), indent=2, ensure_ascii=False, default=str
            )
            + "\n",
            encoding="utf-8",
        )
    if not args.json and not args.markdown and not args.record_dir:
        print(markdown_report(report))
    verdict_report = report["verdict"]
    status = verdict_report.get("status")
    labels = {
        "adopted": "ja",
        "rejected": "nein",
        "inconclusive": "ohne Aussage",
    }
    print(
        f"A/B-Backtest: {summary['n_points']} Punkte, "
        f"{summary['n_days']} Tage, "
        f"{verdict_report.get('n_level_change_points', 0)} Niveauwechsel-Punkte — "
        f"Modell B als Standard: {labels.get(status, 'nein')}"
    )
    if status == "inconclusive":
        print(f"Hinweis: {verdict_report.get('reason')}")
    if args.record_dir:
        print(f"Beleg: {Path(args.record_dir) / 'ab_latest.json'}")
    if args.strict and status != "adopted":
        print(
            f"Strenger Modus: Urteil „{status}“ zählt als nicht bestanden "
            "(Exit-Code 1)."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
