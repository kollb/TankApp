#!/usr/bin/env python3
"""Read-only Diagnose der Reliability-Kennzahlen aus dem Advice-Ledger.

Frage: Wie verteilen sich Vorhersage und realisiertes Ergebnis in einer
exakt benannten Vertragskohorte? Dieses Werkzeug liest **nur** den
Feedback-Store (``runtime/feedback/store.json``) und die veröffentlichte
Prognose (``runtime/engine/current.json``) und gibt vier Tabellen nach
``stdout``:

1. Aktion × P-Bin (0–20/20–40/40–60/60–80/80–100 %): n, mittleres P,
   beobachteter y-Mittelwert, Bias = mean(y − P), Brier = mean((y − P)²),
   Anteil y = 0 / 0,5 / 1.
2. Entscheidungs-Uhrzeit (Ortszeit, Europe/Berlin) × Aktion: n, mean P,
   mean y, Bias.
3. Detailauszug: alle Fälle im Bin 20–40 % plus die 15 teuersten Fälle im
   Bin 80–100 % (größtes (y − P)²) mit Timestamp, Station, Aktion, Quelle,
   P, p_now, realisiert, δ, y, Fensterende.
4. Regime-Alarm: Stationen mit ``law_rise_profile`` der Veröffentlichung;
   mit ``--history-csv`` zusätzlich die konkreten Sprungtage/-zeiten/-höhen
   der letzten 14 Tage, neu berechnet aus dem Export (12-Uhr-Regel).

Das Skript schreibt **nichts** in ``runtime/`` — es ruft bewusst nicht
``app.feedback.load_store`` auf (das kann bei einem defekten Store eine
Quarantäne-Kopie schreiben) und liest die JSON-Dateien direkt. Ein
``--json``-Protokoll ist optional und liegt außerhalb von ``runtime/``.

Aufruf (NAS-Container, siehe REPLAY.md)::

    python3 /app/data-tools/diagnose_reliability.py \\
        --runtime /data/runtime --fuel e10 \\
        --calibration-mode raw --decision-contract decision-v2-sliding-60m \\
        --model-contract 'profile_ar2+day_pair=1+shared=1+bootstrap=default' \\
        --history-csv /data/runtime/training/e10.csv.gz

``--model-contract`` ist erforderlich: Die Diagnose mischt keine fremden
Modellkohorten. Die ID muss aus dem Ledger-/Gate-Kontext übernommen werden.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.feedback import gate_row_from, snapshot_source  # noqa: E402
from app.gate_context import gate_context_key, normalize_gate_context  # noqa: E402

BERLIN = "Europe/Berlin"
P_BINS = ((0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0))
P_BIN_LABELS = ("0–20 %", "20–40 %", "40–60 %", "60–80 %", "80–100 %")
# Nur Aktionen mit einer prognostizierten Verteilungs-P gehören in diese
# Diagnose. ``refuel_elsewhere`` vergleicht zwei bekannte Preise und wäre ein
# triviales, nicht kalibrierbares M7-Ereignis.
ACTIONS = ("wait", "refuel_now")
DEFAULT_DECISION_CONTRACT = "decision-v2-sliding-60m"
DEFAULT_CALIBRATION_MODE = "raw"
REGIME_WINDOW_DAYS = 14
JUMP_THRESHOLD_CT = 1.0


# ---------------------------------------------------------------------------
# Eingabe
# ---------------------------------------------------------------------------


def read_json(path: Path) -> Any:
    """JSON lesen — defekte Dateien sind ein Ergebnis, kein Absturz."""
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None


def load_store(runtime: Path) -> dict[str, Any]:
    """Feedback-Store **schreibgeschützt** lesen (keine Quarantäne, kein Write)."""
    raw = read_json(runtime / "feedback" / "store.json")
    if not isinstance(raw, dict):
        return {}
    return raw


def snapshots_by_id(store: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Nur echte Live-Snapshots aus den Episoden indizieren.

    Replay-Snapshots können aus Migrationen auch in ``episodes`` stehen. Sie
    gehören ausschließlich zu ``store[\"replay\"][\"settlements\"]`` und dürfen
    nicht zusätzlich als Live-Beleg erscheinen.
    """
    return {
        snap.get("id"): snap
        for ep in store.get("episodes") or []
        if isinstance(ep, dict)
        for snap in (ep.get("snapshots") or [])
        if isinstance(snap, dict)
        and snap.get("id") is not None
        and snapshot_source(snap) != "replay"
    }


def cohort_matches(context: Any, target: dict[str, Any]) -> bool:
    """Exakter Vergleich aller fünf Vertragsfelder (``unknown`` ist keine Kohorte)."""
    return gate_context_key(context) == gate_context_key(target)


def collect_rows(
    store: dict[str, Any],
    *,
    fuel: str,
    calibration_mode: str,
    decision_contract: str,
    model_contract: str,
    regime_ref: str | None,
) -> list[dict[str, Any]]:
    """Probability-Zeilen genau einer vollständigen Vertragskohorte.

    Die fünf Felder werden als Zielkontext normalisiert und anschließend
    vollständig verglichen. ``regime_ref=None`` bedeutet ausdrücklich "keine
    bestätigte Kante", nicht "alle Regime"; Legacy wird als ``unknown`` nicht
    mit einer bekannten Kohorte vermischt. Live und Replay kommen aus
    getrennten Quellen und werden nach ihrer stabilen Herkunft dedupliziert.
    """
    target = normalize_gate_context(
        {
            "fuel": fuel,
            "model_contract": model_contract,
            "calibration_mode": calibration_mode,
            "decision_contract": decision_contract,
            "regime_ref": regime_ref,
        }
    )
    snaps = snapshots_by_id(store)
    rows: list[dict[str, Any]] = []
    seen_replay: set[str] = set()

    def keep(context: Any) -> bool:
        return cohort_matches(context, target)

    def usable(snap: dict[str, Any]) -> bool:
        return snap.get("action") in ACTIONS

    for settlement in store.get("settlements") or []:
        if not isinstance(settlement, dict):
            continue
        snap = snaps.get(settlement.get("snapshot_id"))
        if snap is None or not usable(snap):
            continue
        # Ein denormalisierter fremder Kontext darf einen passenden Snapshot
        # nicht in die Kohorte ziehen.
        if settlement.get("gate_context") is not None and not keep(
            settlement.get("gate_context")
        ):
            continue
        row = gate_row_from(snap, settlement)
        if row is None or not keep(snap.get("gate_context")):
            continue
        row.update(
            {
                "source": "live",
                "snapshot_id": snap.get("id"),
                "p_emit": settlement.get("p_emit"),
                "p_realized": settlement.get("p_realized"),
                "window_start": snap.get("window_start"),
                "window_end": snap.get("window_end"),
                "station_id": snap.get("station_id"),
                "fuel": snap.get("fuel"),
            }
        )
        rows.append(row)

    replay = store.get("replay") or {}
    if not isinstance(replay, dict):
        replay = {}
    for entry in replay.get("settlements") or []:
        if not isinstance(entry, dict):
            continue
        snap = entry.get("snapshot")
        if not isinstance(snap, dict) or not usable(snap):
            continue
        entry_id = str(entry.get("id") or snap.get("id") or "")
        if entry_id in seen_replay:
            continue
        # Der Replay-Eintrag ist die Herkunftsquelle. Ein fehlender Kontext im
        # Snapshot kann aus dem denormalisierten Replay-Eintrag stammen; zwei
        # widersprüchliche bekannte Kontexte werden nicht vermischt.
        snap_context = snap.get("gate_context")
        entry_context = entry.get("gate_context")
        if (
            snap_context is not None
            and entry_context is not None
            and not cohort_matches(snap_context, entry_context)
        ):
            continue
        if snap_context is None and entry_context is not None:
            snap = {**snap, "gate_context": entry_context}
        # Auch ein Alt-Snapshot ohne source-Marker wird als Replay gelesen,
        # nicht als Live-Zeile.
        snap = {**snap, "source": "replay"}
        row = gate_row_from(snap, entry)
        if row is None or not keep(snap.get("gate_context")):
            continue
        if entry_context is not None and not keep(entry_context):
            continue
        seen_replay.add(entry_id)
        row.update(
            {
                "source": "replay",
                "snapshot_id": snap.get("id"),
                "entry_id": entry.get("id"),
                "p_emit": entry.get("p_emit"),
                "p_realized": entry.get("p_realized"),
                "window_start": snap.get("window_start"),
                "window_end": snap.get("window_end"),
                "station_id": snap.get("station_id"),
                "fuel": snap.get("fuel"),
            }
        )
        rows.append(row)

    # Ein Snapshot ist ein Ereignis, unabhängig davon, ob Live oder Replay es
    # geliefert hat. Die Quellenangabe allein darf deshalb keine Dublette
    # erzeugen. Bei unterschiedlichen Snapshot-IDs bleiben die Fälle getrennt:
    # gleiche Uhrzeit und P beweisen keine Identität. Live hat Vorrang, damit
    # ein späterer Replay-Durchlauf keinen bereits abgerechneten Live-Fall
    # mit anderem Outcome doppelt zählt.
    unique: dict[tuple, dict[str, Any]] = {}
    for row in rows:
        key = (
            row.get("snapshot_id") or row.get("entry_id"),
            row.get("emitted_at"),
            row.get("station_id"),
            row.get("action"),
            row.get("window_start"),
            row.get("window_end"),
            row.get("p"),
        )
        unique.setdefault(key, row)
    return list(unique.values())


# ---------------------------------------------------------------------------
# Auswertung
# ---------------------------------------------------------------------------


def _bin_index(p: float) -> int:
    for index, (lo, hi) in enumerate(P_BINS):
        if lo <= p < hi:
            return index
    return len(P_BINS) - 1


def _fmt(value: float | None, digits: int = 3) -> str:
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Kreuztabellen und Detailauszug — rein aus den Gate-Zeilen."""
    table1: dict[str, dict[str, Any]] = {}
    for action in ACTIONS:
        for label in P_BIN_LABELS:
            table1.setdefault(action, {})[label] = []
    for row in rows:
        action = str(row.get("action") or "")
        if action not in table1:
            continue
        p = float(row.get("p") or 0.0)
        y = float(row.get("outcome") or 0.0)
        table1[action][P_BIN_LABELS[_bin_index(p)]].append((p, y))

    table1_out: dict[str, Any] = {}
    for action in ACTIONS:
        cells = []
        for label in P_BIN_LABELS:
            pairs = table1[action][label]
            n = len(pairs)
            ps = [p for p, _ in pairs]
            ys = [y for _, y in pairs]
            mean_p = _mean(ps)
            mean_y = _mean(ys)
            cell = {
                "n": n,
                "mean_p": mean_p,
                "mean_y": mean_y,
                "bias": (mean_y - mean_p) if n else None,
                "brier": (sum((p - y) ** 2 for p, y in pairs) / n if n else None),
                "share_y0": (sum(1 for y in ys if y == 0.0) / n) if n else None,
                "share_y05": (sum(1 for y in ys if y == 0.5) / n) if n else None,
                "share_y1": (sum(1 for y in ys if y == 1.0) / n) if n else None,
            }
            cells.append({"bin": label, **cell})
        table1_out[action] = cells

    # Tabelle 2: lokale Entscheidungsstunde × Aktion
    table2: dict[int, dict[str, list[tuple[float, float]]]] = {}
    for row in rows:
        action = str(row.get("action") or "")
        if action not in ACTIONS:
            continue
        hour = local_hour(row.get("emitted_at"))
        if hour is None:
            continue
        table2.setdefault(hour, {}).setdefault(action, []).append(
            (float(row.get("p") or 0.0), float(row.get("outcome") or 0.0))
        )
    table2_out = []
    for hour in sorted(table2):
        for action in ACTIONS:
            pairs = table2[hour].get(action) or []
            if not pairs:
                continue
            mean_p = _mean([p for p, _ in pairs])
            mean_y = _mean([y for _, y in pairs])
            table2_out.append(
                {
                    "hour": hour,
                    "action": action,
                    "n": len(pairs),
                    "mean_p": mean_p,
                    "mean_y": mean_y,
                    "bias": mean_y - mean_p,
                }
            )

    # Tabelle 3: Extremfälle
    low_bin = [
        row
        for row in rows
        if str(row.get("action") or "") in ACTIONS
        and 0.2 <= float(row.get("p") or 0.0) < 0.4
    ]
    high_bin = [
        row
        for row in rows
        if str(row.get("action") or "") in ACTIONS
        and 0.8 <= float(row.get("p") or 0.0) <= 1.0
    ]
    high_sorted = sorted(
        high_bin,
        key=lambda row: (
            -((float(row.get("outcome") or 0.0) - float(row.get("p") or 0.0)) ** 2)
        ),
    )[:15]
    details = []
    for row in low_bin + high_sorted:
        p_emit = _float(row.get("p_emit"))
        p_real = _float(row.get("p_realized"))
        details.append(
            {
                "timestamp": row.get("emitted_at"),
                "station_id": row.get("station_id"),
                "action": row.get("action"),
                "source": row.get("source"),
                "p": float(row.get("p") or 0.0),
                "p_now": p_emit,
                "p_realized": p_real,
                "delta_ct": (
                    round((p_real - p_emit) * 100.0, 2)
                    if p_emit is not None and p_real is not None
                    else None
                ),
                "outcome_y": float(row.get("outcome") or 0.0),
                "window_end": row.get("window_end"),
                "loss": (float(row.get("outcome") or 0.0) - float(row.get("p") or 0.0))
                ** 2,
            }
        )
    details.sort(key=lambda item: -float(item["loss"]))
    return {
        "n": len(rows),
        "table1": table1_out,
        "table2": table2_out,
        "details": details,
    }


def _float(value: Any) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def local_hour(stamp: Any) -> int | None:
    """Ortsstunde des Emits in Europe/Berlin — ``None`` bei unparsebarem Stempel."""
    if not stamp:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        return parsed.astimezone(ZoneInfo(BERLIN)).hour
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Regime-Alarm (Tabelle 4)
# ---------------------------------------------------------------------------


def publication_forecasts(runtime: Path) -> list[dict[str, Any]]:
    """Forecasts der aktuellen Veröffentlichung — Index plus Split-Dateien.

    Im Split-Layout stehen in ``current.json`` nur Metadaten und ``file``-
    Zeiger. Ein früherer Kurzschluss über ``forecasts`` hätte deshalb genau die
    Zeilen ohne ``law_rise_profile`` gelesen. Inline-Zeilen und der ältere
    ``files``-Form werden ebenfalls unterstützt.
    """
    engine_dir = runtime / "engine"
    index = read_json(engine_dir / "current.json")
    if not isinstance(index, dict):
        return []
    out: list[dict[str, Any]] = []

    def add_part(ref: Any) -> None:
        if isinstance(ref, str):
            rel = ref
            entry: dict[str, Any] = {}
        elif isinstance(ref, dict):
            rel = ref.get("file") or ref.get("path")
            entry = ref
        else:
            return
        if rel:
            part = read_json(engine_dir / str(rel))
            if not isinstance(part, dict):
                return
            row = (
                part.get("forecast") if isinstance(part.get("forecast"), dict) else part
            )
            if isinstance(row, dict):
                out.append({**row, "file": str(rel)})
            return
        # Altformat: Die Indexzeile ist bereits die vollständige Prognose.
        if entry.get("station_id") is not None or entry.get("points") is not None:
            out.append(entry)

    rows = index.get("forecasts")
    if isinstance(rows, list):
        for row in rows:
            add_part(row)
    # Sehr alte Exporte können nur eine separate files-Liste tragen.
    if not out:
        for ref in index.get("files") or []:
            add_part(ref)
    return out


def regime_from_publication(forecasts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stationen mit ``law_rise_profile`` — Aggregat, ohne Tagesdetails."""
    from app.regime_monitor import station_blocked, station_warning

    out = []
    for row in forecasts:
        profile = row.get("law_rise_profile")
        if not isinstance(profile, dict):
            continue
        hit = int(profile.get("days_with_rise") or 0)
        seen = int(profile.get("days_observed") or 0)
        if hit <= 0 and int(row.get("law_rise_outside_noon") or 0) <= 0:
            continue
        out.append(
            {
                "station_id": row.get("station_id"),
                "days_with_rise": hit,
                "days_observed": seen,
                "rate": profile.get("rate"),
                "rises": int(profile.get("rises") or 0),
                "persistent": station_blocked(row),
                "warning": station_warning(row),
            }
        )
    return sorted(
        out, key=lambda item: (-int(item["days_with_rise"]), str(item["station_id"]))
    )


def regime_from_history(
    history_csv: Path,
    *,
    fuel: str,
    days: int = REGIME_WINDOW_DAYS,
    cfg: Any = None,
) -> list[dict[str, Any]]:
    """Sprungtage/-zeiten/-höhen der letzten ``days`` Tage neu messen.

    Die Aufbereitung ist bewusst dieselbe wie im Fit:
    ``normalize_observations`` + ``prepare_series`` + ``law_rise_events``.
    Geschlossene und ungültige Meldungen bleiben als Barrieren erhalten; der
    12-Uhr-Vergleich nutzt die tatsächlichen ``observed_at``-Zeiten und die
    Wanduhr-Mittage statt ``normalize()+12h``. Der Zeitfensterzuschnitt erfolgt
    erst nach der Berechnung, damit auch ein Intervall über die Fenstergrenze
    hinweg den vorherigen Zustand sehen kann.
    """
    import pandas as pd

    from engine.config import Config
    from engine.data import normalize_observations, prepare_series
    from engine.models import law_rise_events

    frame = pd.read_csv(history_csv)
    required = {"timestamp", "station_id", "price"}
    if not required <= set(frame.columns):
        raise ValueError(
            f"Export braucht Spalten {sorted(required)}, hat {sorted(frame.columns)}."
        )
    if "fuel" in frame.columns:
        frame = frame[
            frame["fuel"].astype(str).str.strip().str.lower() == fuel.lower()
        ].copy()
    else:
        frame["fuel"] = fuel.upper()
    if frame.empty:
        return []
    # Ein History-Export muss nicht zwingend alle Engine-Metadaten tragen.
    # Fehlende Werte werden eindeutig ergänzt, nicht geraten.
    if "city" not in frame.columns:
        frame["city"] = frame["station_id"].astype(str)
    if "station_name" not in frame.columns:
        frame["station_name"] = frame["station_id"].astype(str)
    cfg = cfg or Config(timezone=BERLIN)
    normalized, _ = normalize_observations(frame, cfg)
    if normalized.empty:
        return []
    last = normalized["timestamp"].max()
    if pd.isna(last):
        return []
    window_start = last - pd.Timedelta(days=days)
    rows: list[dict[str, Any]] = []
    for series in prepare_series(normalized, cfg):
        for event in law_rise_events(series.frame, series.frame.index, cfg):
            grid_time = pd.Timestamp(event["grid_time"])
            if grid_time <= window_start:
                continue
            rows.append(
                {
                    "station_id": str(series.station_id),
                    "day": event["day"],
                    "time": event["time"],
                    "delta_ct": event["delta_ct"],
                    "grid_time": event["grid_time"],
                    "observed_at": event["observed_at"],
                }
            )
    rows.sort(key=lambda item: (item["day"], item["time"], item["station_id"]))
    return rows


# ---------------------------------------------------------------------------
# Ausgabe
# ---------------------------------------------------------------------------


def print_table1(summary: dict[str, Any]) -> None:
    print("=== Tabelle 1: Aktion × P-Bin ===")
    header = (
        f"{'Aktion':<18}{'Bin':<10}{'n':>5}{'mean P':>9}{'mean y':>9}"
        f"{'Bias':>9}{'Brier':>9}{'y=0':>7}{'y=0,5':>7}{'y=1':>7}"
    )
    print(header)
    for action in ACTIONS:
        for cell in summary["table1"].get(action) or []:
            print(
                f"{action:<18}{cell['bin']:<10}{cell['n']:>5}"
                f"{_fmt(cell['mean_p']):>9}{_fmt(cell['mean_y']):>9}"
                f"{_fmt(cell['bias']):>9}{_fmt(cell['brier']):>9}"
                f"{_fmt(cell['share_y0'], 2):>7}{_fmt(cell['share_y05'], 2):>7}"
                f"{_fmt(cell['share_y1'], 2):>7}"
            )
    total = sum(
        cell["n"] for action in ACTIONS for cell in summary["table1"].get(action) or []
    )
    print(f"{'Summe':<28}{total:>5}")
    print()


def print_table2(summary: dict[str, Any]) -> None:
    print("=== Tabelle 2: Entscheidungs-Uhrzeit (Ortszeit) × Aktion ===")
    print(f"{'Stunde':<8}{'Aktion':<18}{'n':>5}{'mean P':>9}{'mean y':>9}{'Bias':>9}")
    for cell in summary["table2"]:
        print(
            f"{cell['hour']:>3}:00   {cell['action']:<18}{cell['n']:>5}"
            f"{_fmt(cell['mean_p']):>9}{_fmt(cell['mean_y']):>9}"
            f"{_fmt(cell['bias']):>9}"
        )
    print()


def print_details(summary: dict[str, Any]) -> None:
    print("=== Tabelle 3: Extremfälle (Bin 20–40 % komplett, Top-15 Bin 80–100 %) ===")
    print(
        f"{'timestamp':<26}{'station':<38}{'action':<17}{'src':<7}"
        f"{'P':>7}{'p_now':>8}{'real':>8}{'δ ct':>7}{'y':>5}  window_end"
    )
    for row in summary["details"]:
        print(
            f"{str(row['timestamp']):<26}{str(row['station_id'])[:36]:<38}"
            f"{str(row['action']):<17}{str(row['source']):<7}"
            f"{row['p']:>7.3f}"
            f"{_fmt(row['p_now']):>8}{_fmt(row['p_realized']):>8}"
            f"{_fmt(row['delta_ct'], 2):>7}{row['outcome_y']:>5.1f}  "
            f"{row['window_end']}"
        )
    print()


def print_regime(
    publication: list[dict[str, Any]], history: list[dict[str, Any]]
) -> None:
    print("=== Tabelle 4: Regime-Alarm (12-Uhr-Regel) ===")
    if publication:
        print(
            "-- Veröffentlichung: Stationen mit Anstiegen außerhalb des Mittagsfensters (11:55–12:30 Ortszeit) --"
        )
        print(
            f"{'station':<38}{'Tage mit Sprung':>15}{'beobachtet':>11}"
            f"{'Rate':>8}{'Sprünge':>9}  Status"
        )
        for row in publication:
            status = (
                "bestätigt"
                if row["persistent"]
                else ("Hinweis" if row["warning"] else "—")
            )
            print(
                f"{str(row['station_id'])[:36]:<38}{row['days_with_rise']:>15}"
                f"{row['days_observed']:>11}{_fmt(row['rate'], 2):>8}"
                f"{row['rises']:>9}  {status}"
            )
    else:
        print("-- Veröffentlichung: keine Forecast-Zeilen mit law_rise_profile --")
    if history:
        print("-- History: konkrete Sprünge der letzten 14 Tage --")
        print(f"{'Tag':<12}{'Zeit':<7}{'station':<38}{'Sprunghöhe (ct/L)':>18}")
        for row in history:
            print(
                f"{row['day']:<12}{row['time']:<7}{str(row['station_id'])[:36]:<38}"
                f"{row['delta_ct']:>18.2f}"
            )
    else:
        print("-- History: keine --history-csv angegeben oder keine Sprünge --")
    print()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path("/data/runtime"),
        help="Runtime-Verzeichnis (NAS-Container: /data/runtime)",
    )
    parser.add_argument("--fuel", default="e10", choices=["e5", "e10", "diesel"])
    parser.add_argument(
        "--calibration-mode",
        default=DEFAULT_CALIBRATION_MODE,
        help=f"Kalibrierungsmodus der Kohorte (Default {DEFAULT_CALIBRATION_MODE})",
    )
    parser.add_argument(
        "--decision-contract",
        default=DEFAULT_DECISION_CONTRACT,
        help=f"Entscheidungsvertrag der Kohorte (Default {DEFAULT_DECISION_CONTRACT})",
    )
    parser.add_argument(
        "--model-contract",
        required=True,
        help="Exakte Modellvertrags-ID aus gate_context (keine Fit-ID)",
    )
    parser.add_argument(
        "--regime-ref",
        default=None,
        help="Exakter Regime-Bezug; omitted/None = keine bestätigte Kante",
    )
    parser.add_argument(
        "--history-csv",
        type=Path,
        default=None,
        help="Optionaler Preisexport für die Sprungdetails (Tabelle 4)",
    )
    parser.add_argument(
        "--step-minutes",
        type=int,
        default=None,
        help="Engine-Verfügbarkeitsraster (Default: Engine-Config; aktuell 5)",
    )
    parser.add_argument(
        "--ffill-minutes",
        type=int,
        default=None,
        help="Frischer Carry in Minuten (Default: Engine-Config)",
    )
    parser.add_argument(
        "--price-law-local",
        default=None,
        help="Lokaler 12-Uhr-/Law-Floor (Default: Engine-Config)",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=None,
        help="Optionales Protokoll außerhalb von runtime/ (Default: nur stdout)",
    )
    return parser


def _inside_runtime(path: Path, runtime: Path) -> bool:
    """Auch lexikalische und symlink-aufgelöste Runtime-Pfade erkennen."""
    for candidate, root in (
        (path.absolute(), runtime.absolute()),
        (path.resolve(), runtime.resolve()),
    ):
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.json is not None and _inside_runtime(args.json, args.runtime):
        print(
            "FEHLER: --json muss außerhalb von runtime/ liegen; "
            "die Diagnose ist read-only.",
            file=sys.stderr,
        )
        return 2
    store = load_store(args.runtime)
    if not store:
        print(
            f"FEHLER: kein Feedback-Store unter {args.runtime / 'feedback' / 'store.json'}"
        )
        return 2
    rows = collect_rows(
        store,
        fuel=args.fuel,
        calibration_mode=args.calibration_mode,
        decision_contract=args.decision_contract,
        model_contract=args.model_contract,
        regime_ref=args.regime_ref,
    )
    summary = summarize(rows)
    print(
        f"Reliability-Diagnose: Kohorte fuel={args.fuel} "
        f"calibration={args.calibration_mode} "
        f"decision={args.decision_contract} model={args.model_contract} "
        f"regime_ref={args.regime_ref if args.regime_ref is not None else None} — "
        f"n={summary['n']} Probability-Zeilen"
    )
    print()
    print_table1(summary)
    print_table2(summary)
    print_details(summary)
    publication = regime_from_publication(publication_forecasts(args.runtime))
    history: list[dict[str, Any]] = []
    if args.history_csv is not None:
        if not args.history_csv.is_file():
            print(f"FEHLER: {args.history_csv} existiert nicht.", file=sys.stderr)
            return 2
        try:
            from engine.config import Config

            config_values = {
                key: value
                for key, value in {
                    "step_minutes": args.step_minutes,
                    "ffill_minutes": args.ffill_minutes,
                    "price_law_local": args.price_law_local,
                }.items()
                if value is not None
            }
            history_cfg = Config(timezone=BERLIN, **config_values)
            history = regime_from_history(
                args.history_csv, fuel=args.fuel, cfg=history_cfg
            )
        except (ValueError, OSError) as exc:
            print(f"FEHLER: History-Export nicht lesbar: {exc}", file=sys.stderr)
            return 2
    print_regime(publication, history)
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(
                {
                    "cohort": {
                        "fuel": args.fuel,
                        "calibration_mode": args.calibration_mode,
                        "decision_contract": args.decision_contract,
                        "model_contract": args.model_contract,
                        "regime_ref": args.regime_ref,
                    },
                    "summary": summary,
                    "regime_publication": publication,
                    "regime_history": history,
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        print(f"Protokoll: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
