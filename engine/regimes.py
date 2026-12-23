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


def align_regime_levels(
    price: pd.Series, origin: pd.Timestamp, cfg: Config, fuel: str | None = None
) -> tuple[pd.Series, list[dict]]:
    """Hebt die Preise **vor** einer belegten Kante auf das neue Niveau.

    Ein Steuerschritt verschiebt das Preisniveau, nicht den Tagesverlauf. Ohne
    Angleichung schätzt der Fit ein Niveau zwischen beiden Regimen, bis die
    Kante aus dem Trainingsfenster gefallen ist. Der Schritt wird **gemessen**:
    Median der Differenzen je Tagesstunde, bis zu sieben Tage davor gegen bis
    zu sieben Tage danach. Der Kantentag bleibt außen vor, er enthält oft noch
    beide Niveaus. Verschoben wird immer um den gemessenen Betrag, nie um den
    angekündigten: Die Weitergabe an der Säule ist offen.

    Belegt ist eine Kante durch ihren Status (``CONFIRMED_STATUSES``) oder
    durch die Preise selbst (``REGIME_ALIGN_PROOF_SHARE``). Die Kohorte der
    Freigabe hängt davon nicht ab (``app/gate_context.py``).

    Es zählen nur Preise vor ``origin``. Rückgabe: angeglichene Reihe und je
    Kante im Fenster ein Eintrag; ``aligned`` ist ``False``, solange zu wenige
    Tage vorliegen oder die Preise eine Ankündigung nicht belegen.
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
        stop = min(first + pd.DateOffset(days=REGIME_ALIGN_WINDOW_DAYS), newer)
        newer = edge_day
        values = out.to_numpy(dtype=float)
        known = np.isfinite(values)
        after = known & np.asarray((day >= first) & (day < stop))
        before = known & np.asarray(
            (day >= edge_day - pd.DateOffset(days=REGIME_ALIGN_WINDOW_DAYS))
            & (day < edge_day)
        )
        confirmed = item.get("status") in CONFIRMED_STATUSES
        entry = {
            "announced_local": item["announced_local"],
            "at_utc": at.isoformat(),
            "confirmed": confirmed,
            "aligned": False,
            "step_eur": None,
            "days_before": int(day[before].nunique()),
            "days_after": int(day[after].nunique()),
        }
        detail.append(entry)
        if min(entry["days_before"], entry["days_after"]) < REGIME_ALIGN_MIN_DAYS:
            continue
        differences = []
        for value in range(24):
            old = values[before & (hour == value)]
            new = values[after & (hour == value)]
            if min(len(old), len(new)) >= _ALIGN_MIN_SLOTS:
                differences.append(float(np.median(new) - np.median(old)))
        if len(differences) < _ALIGN_MIN_HOURS:
            continue
        step = float(np.median(differences))
        entry["step_eur"] = round(step, 5)
        announced = float(item.get("announced_value") or 0.0) / 100
        proven = announced != 0 and step / announced >= REGIME_ALIGN_PROOF_SHARE
        if not (confirmed or proven):
            continue
        out = out.where(out.index >= at, out + step)
        entry["aligned"] = True
    detail.reverse()
    return (pd.concat([out, tail]) if len(tail) else out), detail


def distorting_breaks(
    breaks: list[dict], detail: list[dict], origin: pd.Timestamp
) -> list[dict]:
    """Kanten, die eine Prognose ab ``origin`` noch verzerren.

    Angeglichene Kanten verzerren nichts mehr. Übrig bleiben bestätigte ohne
    Messung und jede Kante, deren Übergang noch läuft oder erst bevorsteht:
    Dort kennt der Fit das neue Niveau nicht, gleich welchen Status sie trägt.
    """
    aligned = {entry["at_utc"] for entry in detail if entry.get("aligned")}
    settling = pd.Timedelta(days=REGIME_ALIGN_MIN_DAYS + 1)
    return [
        item
        for item in breaks
        if item["at"].isoformat() not in aligned
        and (item.get("status") in CONFIRMED_STATUSES or origin < item["at"] + settling)
    ]
