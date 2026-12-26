"""Regime-Kanten lesen und Zeiträume dagegen prüfen (B0, Befund Teil 5).

Eine Regime-Kante ist ein deklarierter Zeitpunkt, an dem ein Steuerschritt
oder ein Deckel das Preisniveau bricht (Tankrabatt 01.10.2026, Rabatt-Ende
01.01.2027, im Archiv der Mai-Juni-Rabatt 2026 mit 01.05. und 01.07.). In
0.56.0 **rechnet** nichts damit — die Engine markiert nur: welche PIT-Paare
und Backtest-Folds ein Fenster überspannen, in dem eine Kante liegt.
Kalibrierung (B2) und Gates (G-R4) können diese Zeilen dann ausschließen,
statt einen Schock als Modellfehler zu lernen (§5.4.3, §5.7).

Der Kalender selbst steht in ``Config.regimes`` (durchgereicht wie
``price_law_local``: Settings → ``app/config.py::engine_config`` → Config).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import Config


def regime_breaks_utc(cfg: Config, fuel: str | None = None) -> list[dict]:
    """Deklarierte Kanten als UTC-Zeitpunkte, chronologisch.

    ``fuel`` filtert auf Einträge dieser Sorte oder ohne Sorte (None = alle).
    Jeder Eintrag trägt ``at`` (``pd.Timestamp`` UTC) plus die Kalenderfelder.
    """
    wanted = fuel.strip().upper() if isinstance(fuel, str) and fuel.strip() else None
    out: list[dict] = []
    for entry in cfg.regimes:
        if wanted is not None and entry["fuel"] not in (None, wanted):
            continue
        stamp = pd.Timestamp(entry["announced_local"])
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize(cfg.timezone)
        out.append({**entry, "at": stamp.tz_convert("UTC")})
    return out


# Nur diese Zustände belegen einen Bruch; ``announced`` ist ein Termin.
CONFIRMED_STATUSES = ("detected", "in_force")


def breaks_within(
    breaks: list[dict], start: pd.Timestamp, end_exclusive: pd.Timestamp
) -> list[dict]:
    """Kanten mit ``start <= at < end_exclusive`` (halboffen wie alle Fenster)."""
    return [item for item in breaks if start <= item["at"] < end_exclusive]


def break_summary(item: dict) -> dict:
    """Kalenderfelder ohne den Zeitstempel, JSON-fertig (für Berichte)."""
    return {
        "announced_local": item["announced_local"],
        "at_utc": item["at"].isoformat(),
        "kind": item["kind"],
        "fuel": item["fuel"],
        "announced_value": item["announced_value"],
        "status": item["status"],
        "source": item["source"],
    }


# Niveau-Angleichung: So viele vollständige Tage müssen nach der Kante
# vorliegen, bevor der Schritt aus den eigenen Preisen gemessen wird, und so
# viele Tage beiderseits der Kante gehen höchstens in die Messung ein.
REGIME_ALIGN_MIN_DAYS = 2
REGIME_ALIGN_WINDOW_DAYS = 7
# Eine bloß angekündigte Kante zählt erst, wenn die Preise sie zeigen:
# gleiches Vorzeichen und mindestens dieser Anteil des angekündigten Betrags.
REGIME_ALIGN_PROOF_SHARE = 0.5
_ALIGN_MIN_SLOTS = 12
_ALIGN_MIN_HOURS = 6
# Ein einzelner Tag zählt je Stunde ab der halben Stundenbelegung.
_ALIGN_DAY_SLOTS = 6
# Weitergabe abgeschlossen: So viele volle Tage in Folge liegen ihre Schritte
# höchstens so weit auseinander. Zieht der Handel noch nach, wächst der Schritt
# von Tag zu Tag weiter. Gemessen an synthetischen Märkten (Marktrauschen
# 0,6 ct/Tag): bei sofortiger Weitergabe im Mittel fünf Tage nach der Kante
# erfüllt, bei Weitergabe über sieben Tage nach acht, über 14 Tage nach elf.
REGIME_STABLE_DAYS = 3
REGIME_STABLE_RANGE_EUR = 0.02
# Längste Wartezeit in vollen Tagen nach dem Kantentag. Reicht der Handel nur
# einen Teil weiter, würde ``REGIME_ALIGN_PROOF_SHARE`` nie erreicht. Danach
# gilt das gemessene Niveau, und die App weist darauf hin
# (``app/gate_context.py::price_step_state``).
REGIME_STEP_MAX_DAYS = 14
# Vorlauf vor dem Trainingsfenster, nur zum Messen: Rutscht die Kante hinten
# aus dem Fenster, liegen die alten Preise schon davor. Ohne sie ginge die
# Messung am letzten Tag verloren, und eine langsame Weitergabe stünde danach
# bis zu zwei Wochen als Rampe im Fit.
REGIME_CONTEXT_DAYS = REGIME_STEP_MAX_DAYS + REGIME_ALIGN_WINDOW_DAYS + 1


def _hour_levels(values: np.ndarray, hour: np.ndarray, rows: np.ndarray) -> pd.Series:
    """Median je Tagesstunde; nur Stunden mit genug Preisen."""
    grouped = pd.Series(values[rows]).groupby(hour[rows])
    return grouped.median()[grouped.size() >= _ALIGN_MIN_SLOTS]


def _daily_steps(
    values: np.ndarray, day, hour: np.ndarray, rows: np.ndarray, old: pd.Series
) -> pd.Series:
    """Abstand zum alten Niveau je vollem Tag nach der Kante."""
    if not rows.any():
        return pd.Series(dtype=float)
    grouped = pd.Series(values[rows]).groupby([day[rows], hour[rows]])
    cells = grouped.median()[grouped.size() >= _ALIGN_DAY_SLOTS].unstack()
    gaps = cells.reindex(columns=old.index).sub(old, axis=1)
    return gaps.median(axis=1)[gaps.count(axis=1) >= _ALIGN_MIN_HOURS].sort_index()


def _settled_since(steps: pd.Series, announced: float) -> pd.Timestamp | None:
    """Erster Tag, ab dem der Schritt steht — ``None``, solange er noch läuft.

    Nur ein **sichtbarer** Schritt kann stehen: Reicht der Handel die Steuer
    erst nach drei Tagen weiter, sind die ersten drei Tage auch stabil, aber
    auf dem alten Niveau.
    """
    for first in range(len(steps) - REGIME_STABLE_DAYS + 1):
        run = steps.iloc[first : first + REGIME_STABLE_DAYS]
        visible = (
            announced == 0
            or float(run.median()) / announced >= REGIME_ALIGN_PROOF_SHARE
        )
        if visible and float(run.max() - run.min()) <= REGIME_STABLE_RANGE_EUR + 1e-9:
            return run.index[0]
    return None


def align_regime_levels(
    price: pd.Series, origin: pd.Timestamp, cfg: Config, fuel: str | None = None
) -> tuple[pd.Series, list[dict]]:
    """Hebt die Preise **vor** einer belegten Kante auf das neue Niveau.

    Ein Steuerschritt verschiebt das Preisniveau, nicht den Tagesverlauf. Ohne
    Angleichung schätzt der Fit ein Niveau zwischen beiden Regimen, bis die
    Kante aus dem Trainingsfenster gefallen ist. Der Schritt wird **gemessen**:
    Median der Differenzen je Tagesstunde, bis zu sieben Tage davor gegen das
    neue Niveau. Der Kantentag bleibt außen vor, er enthält oft noch beide
    Niveaus. Verschoben wird immer um den gemessenen Betrag, nie um den
    angekündigten: Die Weitergabe an der Säule ist offen.

    **Welche Tage das neue Niveau zeigen**, hängt von der Weitergabe ab:

    * Der Schritt steht (``_settled_since``): sieben Tage ab diesem Tag. Bei
      sofortiger Weitergabe sind das die ersten sieben Tage nach der Kante.
    * Er läuft noch: die letzten drei vollen Tage. Bis 0.92.0 galten immer die
      ersten sieben Tage; bei einer Weitergabe über sieben Tage blieb der
      gemessene Schritt deshalb dauerhaft bei zwei Dritteln stehen.
    * Er steht auch nach ``REGIME_STEP_MAX_DAYS`` nicht: die letzten sieben
      Tage dieser Frist, dauerhaft. Dann zählt auch eine Teilweitergabe unter
      der Belegschwelle, sofern das Vorzeichen stimmt.

    Tage zwischen Kante und Messfenster werden um ihren eigenen Abstand
    gehoben, damit die Rampe nicht als Verlauf in den Fit eingeht. Den
    Kantentag blendet die Angleichung aus: Er trägt oft beide Niveaus und
    ginge sonst als Tag mit Sprung in die Ziehungen ein.

    Belegt ist eine Kante durch ihren Status (``CONFIRMED_STATUSES``) **oder**
    durch die Preise selbst (``REGIME_ALIGN_PROOF_SHARE``). Eine angekündigte
    Kante mit bloßer Teil-Weitergabe bleibt unangeglichen: Ob der Bruch
    geltendes Recht ist, entscheidet der Kalender (``status``), nicht die
    Messung. ``proof`` im Ergebnis nennt den tragenden Grund.
    Die Kohorte der Freigabe hängt davon nicht ab (``app/gate_context.py``).

    Es zählen nur Preise vor ``origin``. Rückgabe: angeglichene Reihe und je
    Kante im Fenster ein Eintrag; ``aligned`` ist ``False``, solange zu wenige
    Tage vorliegen oder die Preise eine Ankündigung nicht belegen. ``stable``
    heißt: angeglichen **und** die Weitergabe ist abgeschlossen.
    """
    detail: list[dict] = []
    if price.empty:
        return price, detail
    inside = [
        item
        for item in regime_breaks_utc(cfg, fuel)
        if price.index[0] < item["at"] <= origin
    ]
    if not inside:
        return price, detail
    out = price.loc[price.index < origin].astype(float)
    tail = price.loc[price.index >= origin]
    local = out.index.tz_convert(cfg.timezone)
    day = local.normalize()
    hour = np.asarray(local.hour)
    today = origin.tz_convert(cfg.timezone).normalize()
    newer = today
    for item in sorted(inside, key=lambda entry: entry["at"], reverse=True):
        at = item["at"]
        edge_day = at.tz_convert(cfg.timezone).normalize()
        first = edge_day + pd.DateOffset(days=1)
        limit = first + pd.DateOffset(days=REGIME_STEP_MAX_DAYS)
        end, newer = newer, edge_day
        values = out.to_numpy(dtype=float)
        known = np.isfinite(values)
        before = known & np.asarray(
            (day >= edge_day - pd.DateOffset(days=REGIME_ALIGN_WINDOW_DAYS))
            & (day < edge_day)
        )
        settling = known & np.asarray((day >= first) & (day < min(end, limit)))
        announced = float(item.get("announced_value") or 0.0) / 100
        old = _hour_levels(values, hour, before)
        steps = _daily_steps(values, day, hour, settling, old)
        settled = _settled_since(steps, announced)
        expired = end >= limit
        if settled is not None:
            start = settled
        elif expired:
            start = limit - pd.DateOffset(days=REGIME_ALIGN_WINDOW_DAYS)
        else:
            start = end - pd.DateOffset(days=REGIME_STABLE_DAYS)
        start = max(first, start)
        stop = min(start + pd.DateOffset(days=REGIME_ALIGN_WINDOW_DAYS), end)
        after = known & np.asarray((day >= start) & (day < stop))
        confirmed = item.get("status") in CONFIRMED_STATUSES
        entry = {
            "announced_local": item["announced_local"],
            "at_utc": at.isoformat(),
            "status": item.get("status"),
            "confirmed": confirmed,
            "aligned": False,
            "stable": False,
            "proof": None,
            "step_eur": None,
            "days_before": int(day[before].nunique()),
            "days_after": int(day[after].nunique()),
        }
        detail.append(entry)
        if min(entry["days_before"], entry["days_after"]) < REGIME_ALIGN_MIN_DAYS:
            continue
        differences = (_hour_levels(values, hour, after) - old).dropna()
        if len(differences) < _ALIGN_MIN_HOURS:
            continue
        step = float(differences.median())
        entry["step_eur"] = round(step, 5)
        share = step / announced if announced != 0 else 0.0
        proven = share > 0 if expired else share >= REGIME_ALIGN_PROOF_SHARE
        # ``proof`` hält fest, **warum** eine Kante angeglichen wurde:
        # Status (bestätigt) oder Preisbeleg mit der vollen Belegquote. Eine
        # angekündigte Kante mit Teil-Weitergabe bleibt bewusst unangeglichen
        # (tests/test_release_deadlock.py) — ihre Wirkung hängt am Kalender:
        # Ist die Kante geltendes Recht, trägt sie ``status: in_force``.
        if confirmed:
            entry["proof"] = "status"
        elif proven:
            entry["proof"] = "share"
        if not (confirmed or proven):
            continue
        out = out.where(out.index >= at, out + step)
        for ramp_day, ramp_step in steps.loc[steps.index < start].items():
            out = out.where(day != ramp_day, out + step - ramp_step)
        out = out.where(day != edge_day)
        entry["aligned"] = True
        entry["stable"] = settled is not None
    detail.reverse()
    return (pd.concat([out, tail]) if len(tail) else out), detail


def align_training(
    price: pd.Series,
    index: pd.DatetimeIndex,
    origin: pd.Timestamp,
    cfg: Config,
    fuel: str | None = None,
) -> tuple[pd.Series, list[dict]]:
    """Angeglichene Preise auf dem Trainingsraster ``index``.

    Misst mit ``REGIME_CONTEXT_DAYS`` Vorlauf, gibt aber nur das
    Trainingsfenster und die Kanten darin zurück.
    """
    if index.empty:  # Ursprung vor der 12-Uhr-Regel: ``fit`` nennt den Grund
        return price.reindex(index), []
    start = index[0] - pd.Timedelta(days=REGIME_CONTEXT_DAYS)
    wide = pd.date_range(start, index[-1], freq=index.freq)
    aligned, detail = align_regime_levels(price.reindex(wide), origin, cfg, fuel)
    inside = [entry for entry in detail if pd.Timestamp(entry["at_utc"]) > index[0]]
    return aligned.reindex(index), inside


def distorting_breaks(
    breaks: list[dict], detail: list[dict], origin: pd.Timestamp
) -> list[dict]:
    """Kanten, die eine Prognose ab ``origin`` noch verzerren.

    Eine angeglichene Kante mit abgeschlossener Weitergabe verzerrt nichts
    mehr. Übrig bleiben:

    * bestätigte Kanten ohne Messung,
    * jede Kante, die bevorsteht oder erst zwei volle Tage zurückliegt,
    * jede Kante mit sichtbarem, aber noch laufendem Schritt, längstens
      ``REGIME_STEP_MAX_DAYS``.

    Ein bloßer Termin ohne sichtbaren Schritt zählt nach der ersten Frist
    nicht mehr: Er verzerrt nichts.
    """
    measured = {entry["at_utc"]: entry for entry in detail}
    out = []
    for item in breaks:
        entry = measured.get(item["at"].isoformat()) or {}
        if entry.get("stable"):
            continue
        confirmed = item.get("status") in CONFIRMED_STATUSES
        running = abs(entry.get("step_eur") or 0.0) > REGIME_STABLE_RANGE_EUR
        days = 1 + (REGIME_STEP_MAX_DAYS if running else REGIME_ALIGN_MIN_DAYS)
        unmeasured = confirmed and not entry.get("aligned")
        if unmeasured or origin < item["at"] + pd.Timedelta(days=days):
            out.append(item)
    return out
