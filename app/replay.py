"""A21-B5.3 (#213): deterministischer Walk-forward-/Operational-Replay-Harness.

Reproduzierbare Abnahme der Prognose- und Entscheidungskette über mehrere
Ursprungsstunden, 23-/25-Stunden-Tage, Regime und Datenqualitäten:

* **Echter Produktionsoperator** je Fold: Aufbereitung (``app.refresh.refresh``
  inkl. Gapfill/Archiv) → Fit → Tagesblock-Bootstrap → PIT-Kandidatur (echter
  21-/72-/168-h-Backtest) → finale Projektion → Veröffentlichung →
  ``app.decide.evaluate_decide`` (nutzbares Fenster, Nettoentscheidung). Nur
  die **Dateneingänge** werden injiziert (Historie/Live strekt vor dem
  Ursprung — kein Blick in die Zukunft); die Kette selbst bleibt unangetastet.
* **Zeitlich unangetastetes äußeres Abnahmeset**: Der Harness wertet nur das
  übergebene Set aus und trainiert strikt auf den Daten vor dem Fold-Ursprung.
  Ein echtes Produktions-Abnahmeset ist ein eigener, späterer Lauf (Rolle
  ``acceptance`` im Report) — bis dahin bleibt die Hardware-/Datenabnahme
  offen (docs/planung/LUECKEN.md).
* **Kennzahlen getrennt**: Quantilgüte (q50-MAE, PICP 50/95, PIT), Schärfe
  (PI95-Breite), Ereignis-Brier (P_correct), Reliability (Bins + ECE),
  sowie rückblickende Fenster-/Vergleichsminima als Orakel-Kennzahlen.
  Slices: Fuel/Pooling/Modellvertrag/Horizont/Datenqualität.
* **Unsicherheit** in Tages- und Regimeblöcken (Block-Bootstrap-KIs).
* **Maschinenlesbarer Report** (``report.json`` + ``report.md``) mit den
  **vorab definierten Akzeptanzmargen** ``REPLAY_ACCEPTANCE`` — das Ergebnis
  darf negativ ausfallen; ein Fehlschlag ändert nichts automatisch.
* **Gate-Vergleich**: jede Entscheidung weist das bisherige gemischte Gate
  (alle Historie gepoolt, vor 0.68.0) gegen das Vertragskohorten-Gate
  (A21-B5.1) aus.

Aufruf: ``.venv/bin/python data-tools/run_replay.py --help``.
"""

from __future__ import annotations

import json
import math
import shutil
import traceback
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from engine.config import Config
from engine.data import drop_duplicate_observations
from engine.models import utc_time

from .model_contracts import BOOTSTRAP_MODE_DEFAULT

BERLIN = "Europe/Berlin"
REPLAY_SEED = 20260922
DECISION_PARAMS: dict[str, Any] = {
    "fuel": "e10",
    "liters": 40.0,
    "consumption": 7.0,
    "speed": 45.0,
    "mode": "onroute",
}

# A21-B5.3: Akzeptanzmargen — **vor** jedem Lauf festgelegt (Engineering-
# Defaults, keine nachträglich gesetzten Tore). ``band`` = Zielwert ± Toleranz;
# ``max`` = Obergrenze. Der Report prüft nur die Gesamtkennzahlen, nicht
# einzelne Slices oder eine Mindestzahl von Folds; kein Freigabenachweis.
REPLAY_ACCEPTANCE: dict[str, dict[str, float]] = {
    "picp50": {"target": 0.50, "tolerance": 0.15},
    "picp95": {"target": 0.95, "tolerance": 0.10},
    "sharpness95_ct_max": {"max": 30.0},
    "event_brier_max": {"max": 0.25},
    "ece_max": {"max": 0.15},
    "regret_median_ct_max": {"max": 8.0},
}
BLOCK_BOOTSTRAP_SAMPLES = 1000
RELIABILITY_BINS = (0.0, 0.4, 0.6, 0.8, 1.0001)


def _mean_or_none(values: list, digits: int = 4) -> float | None:
    """Mittel der nicht-leeren Werte oder ehrlich ``None``."""
    present = [v for v in values if v is not None]
    if not present:
        return None
    return round(float(np.mean(present)), digits)


@dataclass
class ReplayFold:
    """Eine Walk-forward-Entscheidung samt Bewertung."""

    origin: str
    day: str
    origin_hour: float
    fuel: str
    pooling: str
    model_contract: str
    horizon_hours: int
    data_quality: str
    regime_ref: str | None
    mae_q50_ct: float | None = None
    picp50: float | None = None
    picp95: float | None = None
    sharpness95_ct: float | None = None
    pit_values: list[float] = field(default_factory=list)
    event_p: float | None = None
    event_outcome: float | None = None
    net_benefit_ct: float | None = None
    regret_ct: float | None = None
    action: str | None = None
    gate_new_calibrated: bool | None = None
    gate_new_context: dict[str, Any] | None = None
    gate_legacy_calibrated: bool | None = None
    gate_legacy_n: int | None = None
    # A21-B5.4: Beweisstück des Tages — der Ledger-Snapshot (Tabellenaktion,
    # Verteilungs-P, Fenster) plus die aus den historischen Preisen
    # abgerechnete Realisierung. ``app/replay_job.py`` schreibt daraus die
    # Replay-Evidenz in den Store; im Report steht nur die Bewertung, nicht
    # der ganze Snapshot.
    evidence: dict[str, Any] | None = None
    # 0.92.0: Zweiter Beweis desselben Tages aus dem kalibrierten Durchgang
    # (``calibration_mode=pit_24h``) — eigene Kohorte, nie mit ``evidence``
    # gemittelt.
    evidence_calibrated: dict[str, Any] | None = None
    # Spätere Entscheidungen desselben Tages auf demselben Fit
    # (``run_fold(later_decisions=…)``). ``evidence`` ist die erste.
    later_evidence: list[dict[str, Any]] = field(default_factory=list)
    later_evidence_calibrated: list[dict[str, Any]] = field(default_factory=list)
    calibration_note: str | None = None
    research: dict[str, Any] | None = None
    error: str | None = None
    # Strukturierte Diagnose: Phase, Fehlertyp, letzte Traceback-Zeilen.
    error_detail: dict[str, Any] | None = None
    # Kein Fehler, sondern ein Tag ohne tragfähige Datenbasis.
    skip_reason: str | None = None
    skip_detail: str | None = None

    def raw_evidence(self) -> list[dict[str, Any]]:
        """Alle Entscheidungen des Tages ohne Kurve, in Tagesreihenfolge."""
        return [self.evidence or {}, *self.later_evidence]

    def calibrated_evidence(self) -> list[dict[str, Any]]:
        """Alle Entscheidungen des Tages aus dem kalibrierten Durchgang."""
        first = [self.evidence_calibrated] if self.evidence_calibrated else []
        return [*first, *self.later_evidence_calibrated]

    def as_dict(self) -> dict[str, Any]:
        out = {
            key: value
            for key, value in self.__dict__.items()
            if key != "pit_values" and "evidence" not in key
        }
        out["pit_values"] = list(self.pit_values)

        def without_snapshot(proof: dict[str, Any]) -> dict[str, Any]:
            return {key: value for key, value in proof.items() if key != "snapshot"}

        for name in ("evidence", "evidence_calibrated"):
            if proof := getattr(self, name):
                out[name] = without_snapshot(proof)
        for name in ("later_evidence", "later_evidence_calibrated"):
            if proofs := getattr(self, name):
                out[name] = [without_snapshot(proof) for proof in proofs]
        return out


# ``refresh``-Codes, die einen Tag ohne Datenbasis beschreiben — kein Defekt
# der Kette, also übersprungen statt fehlgeschlagen.
SKIP_REFRESH_CODES = {"insufficient_history": "insufficient_data"}
TRACEBACK_LINES = 6


class ReplayDaySkipped(Exception):
    """Ein Tag ohne tragfähige Datenbasis; trägt Grund und Erklärung."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def error_detail(exc: BaseException, phase: str) -> dict[str, Any]:
    """Fehlerbild eines Folds: Phase, Typ, Text, Ende des Tracebacks.

    Pfade werden auf den Dateinamen gekürzt: Der Laufbericht steht in der
    Oberfläche, dort haben Verzeichnisse des Hosts nichts verloren.
    """
    frames = traceback.extract_tb(exc.__traceback__)[-TRACEBACK_LINES:]
    return {
        "phase": phase,
        "type": type(exc).__name__,
        "message": str(exc)[:300],
        "traceback_tail": [
            f"{Path(frame.filename).name}:{frame.lineno} {frame.name}"
            for frame in frames
        ],
    }


def usable_history_days(before: pd.DataFrame, origin: pd.Timestamp, cfg) -> int:
    """Beste Stationsabdeckung: Kalendertage mit Preis im Trainingsfenster."""
    if before.empty:
        return 0
    recent = before.loc[
        (before["timestamp"] >= origin - pd.Timedelta(days=cfg.train_days))
        & before["price"].notna()
    ]
    if recent.empty:
        return 0
    days = recent["timestamp"].dt.tz_convert(cfg.timezone).dt.normalize()
    return int(days.groupby(recent["station_id"]).nunique().max())


def _refresh_failure_detail(settings) -> str:
    """Ursachen je Station aus ``last-attempt.json`` — sonst leer."""
    try:
        payload = json.loads(
            (settings.runtime / "engine" / "last-attempt.json").read_text(
                encoding="utf-8"
            )
        )
        details = dict.fromkeys(
            str(row.get("detail") or row.get("reason") or "")
            for row in payload.get("failures") or []
        )
    except (OSError, ValueError, AttributeError):
        return ""
    return " · ".join(text for text in details if text)[:300]


def fold_origins(
    first_day: str,
    last_day: str,
    cfg: Config,
    *,
    origin_hours: tuple[float, ...] = (0.0, 6.0, 12.0, 18.0),
) -> list[pd.Timestamp]:
    """Walk-forward-Ursprünge (UTC) je lokalem Tag und Ursprungsstunde.

    Die Stunden werden als **Wanduhr** gesetzt (``wall_clock_hour``): an
    23-/25-Stunden-Tagen liegt der Ursprung auf der realen Ortszeit, nicht
    „Mitternacht + n verstrichene Stunden“. Ganztägige Ursprünge umfassen
    damit automatisch die DST-Tage des Fensters.
    """
    from engine.models import wall_clock_hour

    start = pd.Timestamp(first_day, tz=cfg.timezone).normalize()
    stop = pd.Timestamp(last_day, tz=cfg.timezone).normalize()
    out: list[pd.Timestamp] = []
    day = start
    while day < stop:
        for hour in origin_hours:
            # Wanduhr-Konstruktion über wall_clock_hour (M3): an 23-/25-h-
            # Tagen liegt der Ursprung auf der realen Ortszeit; die naive
            # tzinfo-Konstruktion ist an DST-Übergängen mehrdeutig.
            origin = wall_clock_hour(day, hour).tz_convert("UTC")
            out.append(pd.Timestamp(origin))
        # Kalender-Nächster Tag (DateOffset, keine absoluten 24 h) — sonst
        # driftet der Loop über den 25-h-Tag und erzeugt doppelte Tage.
        day = day + pd.DateOffset(days=1)
    return sorted(out)


def data_quality_label(
    frame: pd.DataFrame,
    start: pd.Timestamp,
    stop: pd.Timestamp,
    *,
    voll: float = 0.95,
    lueckig: float = 0.80,
) -> str:
    """Datenqualität des Trainingsfensters: voll / lueckig / duenn."""
    window = frame.loc[(frame.index >= start) & (frame.index < stop), "price"]
    share = float(window.notna().mean()) if len(window) else 0.0
    if share >= voll:
        return "voll"
    if share >= lueckig:
        return "lueckig"
    return "duenn"


def quantile_scores(frame: pd.DataFrame, truth: pd.Series) -> dict[str, Any]:
    """Quantilgüte und Schärfe gegen die Realisierung (5-Minuten-Raster)."""
    joined = pd.DataFrame(
        {
            "truth": truth.reindex(frame.index),
            "q025": frame.get("q025"),
            "q10": frame.get("q10"),
            "q50": frame.get("q50"),
            "q90": frame.get("q90"),
            "q975": frame.get("q975"),
        }
    ).dropna(subset=["truth", "q50"])
    if joined.empty:
        return {
            "mae_q50_ct": None,
            "picp50": None,
            "picp95": None,
            "sharpness95_ct": None,
            "pit_values": [],
        }
    err = (joined["q50"] - joined["truth"]).abs() * 100.0
    pit = quantile_pit(joined)
    return {
        "mae_q50_ct": round(float(err.mean()), 4),
        "picp50": round(
            float(
                (
                    (joined["truth"] >= joined["q10"])
                    & (joined["truth"] <= joined["q90"])
                ).mean()
            ),
            4,
        ),
        "picp95": round(
            float(
                (
                    (joined["truth"] >= joined["q025"])
                    & (joined["truth"] <= joined["q975"])
                ).mean(),
            ),
            4,
        ),
        "sharpness95_ct": round(
            float((joined["q975"] - joined["q025"]).mean() * 100.0), 4
        ),
        "pit_values": pit,
    }


def quantile_pit(joined: pd.DataFrame) -> list[float]:
    """PIT über die fünf veröffentlichten Quantilstufen (CDF-Interpolation)."""
    levels = np.asarray([0.025, 0.10, 0.50, 0.90, 0.975])
    out: list[float] = []
    for _, row in joined.iterrows():
        xs = np.asarray(
            [row["q025"], row["q10"], row["q50"], row["q90"], row["q975"]], dtype=float
        )
        if not np.isfinite(xs).all() or (np.diff(xs) < 0).any():
            continue
        out.append(round(float(np.interp(row["truth"], xs, levels)), 4))
    return out


def event_scores(p_values: list[float], outcomes: list[float]) -> dict[str, Any]:
    """Ereignis-Brier und Reliability (ECE) über gepaarte P-/Outcome-Werte."""
    if not p_values:
        return {"event_brier": None, "ece": None, "bins": []}
    p = np.asarray(p_values, dtype=float)
    o = np.asarray(outcomes, dtype=float)
    brier = float(np.mean((p - o) ** 2))
    bins = []
    ece = 0.0
    for lo, hi in zip(RELIABILITY_BINS[:-1], RELIABILITY_BINS[1:]):
        mask = (p >= lo) & (p < hi)
        if not mask.any():
            bins.append({"lo": lo, "hi": hi, "n": 0, "mean_p": None, "share": None})
            continue
        mean_p = float(p[mask].mean())
        share = float(o[mask].mean())
        ece += mask.mean() * abs(mean_p - share)
        bins.append(
            {
                "lo": lo,
                "hi": hi,
                "n": int(mask.sum()),
                "mean_p": round(mean_p, 4),
                "share": round(share, 4),
            },
        )
    return {
        "event_brier": round(brier, 4),
        "ece": round(float(ece), 4),
        "bins": bins,
    }


def decision_scores(
    action: str | None,
    window_start: Any,
    window_end: Any,
    anchor: float | None,
    truth: pd.Series,
    *,
    policy_truth: pd.Series | None = None,
) -> dict[str, float | None]:
    """Ex-post-Fensterpreis und Orakelabstand (ct), keine Policy-Abnahme.

    Der realisierte Preis wird über ``decision_event.realized_price`` gelesen:
    Verfügbarkeits-Grid, frischer Carry, Schließbarrieren und das inklusive
    Fenster sind damit identisch zur Live-Abrechnung. ``policy_truth`` kann
    zusätzliche Beobachtungen vor dem Ursprung liefern, ohne den Orakelvergleich
    nach hinten zu erweitern. ``jetzt`` erhält weiterhin den Anker; die
    historischen Orakelwerte bleiben ausdrücklich keine ausführbare Policy.
    """
    from .decision_event import realized_price

    if anchor is None or truth is None or not len(truth):
        return {"net_benefit_ct": None, "regret_ct": None}
    day = truth.dropna()
    if day.empty:
        return {"net_benefit_ct": None, "regret_ct": None}
    oracle_ct = (float(anchor) - float(day.min())) * 100.0
    policy_ct = 0.0
    if action in ("wait", "warten", "refuel_elsewhere") and (
        window_start is not None and window_end is not None
    ):
        start = utc_time(window_start, BERLIN)
        end = utc_time(window_end, BERLIN)
        source = truth if policy_truth is None else policy_truth
        if source is None or not len(source):
            return {"net_benefit_ct": None, "regret_ct": None}
        observations = [
            (
                stamp.to_pydatetime(),
                None if pd.isna(value) else float(value),
                pd.notna(value),
            )
            for stamp, value in source.items()
        ]
        realized = realized_price(action, observations, start, end)
        if realized is None:
            return {"net_benefit_ct": None, "regret_ct": None}
        policy_ct = (float(anchor) - realized) * 100.0
    regret = max(oracle_ct - policy_ct, 0.0)
    return {
        "net_benefit_ct": round(policy_ct, 3),
        "regret_ct": round(regret, 3),
    }


def block_bootstrap_ci(
    values_by_block: list[list[float]],
    *,
    n_boot: int = BLOCK_BOOTSTRAP_SAMPLES,
    seed: int = REPLAY_SEED,
    statistic: Callable[[np.ndarray], float] = np.mean,
) -> tuple[float | None, float | None]:
    """KI über Block-Ziehungen (Tages- oder Regimeblöcke), 2,5/97,5 %."""
    blocks = [np.asarray(block, dtype=float) for block in values_by_block if block]
    if len(blocks) < 2:
        return None, None
    rng = np.random.default_rng(seed)
    stats = np.empty(n_boot)
    for i in range(n_boot):
        pick = rng.integers(0, len(blocks), size=len(blocks))
        sample = np.concatenate([blocks[j] for j in pick])
        stats[i] = statistic(sample)
    lo, hi = np.percentile(stats, [2.5, 97.5])
    return round(float(lo), 4), round(float(hi), 4)


def legacy_mixed_verdict(store: dict[str, Any]) -> dict[str, Any]:
    """Bisheriges gemischtes Gate (vor 0.68.0): **alle** Historie gepoolt.

    Dieselbe M7-Statistik (``_gate_stats_for_rows``) über die Vereinigung
    aller Settlements ohne Kohortentrennung — der Vergleichsmaßstab des
    Replay-Berichts („wie hätte das alte Gate entschieden?“).
    """
    from app.feedback import (
        _emit_day_cell,
        _gate_stats_for_rows,
        outcome_credit,
        snapshot_p_source,
    )

    snapshots_by_id = {
        snap.get("id"): snap
        for ep in store.get("episodes", [])
        for snap in (ep.get("snapshots") or [])
    }
    pooled: list[dict[str, Any]] = []
    for settlement in store.get("settlements", []):
        snap = snapshots_by_id.get(settlement.get("snapshot_id"))
        if not snap or snapshot_p_source(snap) != "verteilung":
            continue
        p_correct = snap.get("p_correct")
        if p_correct is None or not math.isfinite(float(p_correct)):
            continue
        is_win = outcome_credit(settlement.get("outcome"))
        p_val = min(1.0, max(0.0, float(p_correct)))
        day, hour, weekday = _emit_day_cell(snap)
        pooled.append(
            {
                "day": day,
                "cell": (hour, weekday) if hour is not None else None,
                "outcome": is_win,
                "p": p_val,
                "sq": (p_val - is_win) ** 2,
            },
        )
    block = _gate_stats_for_rows({"fuel": "unknown"}, pooled, n_all=len(pooled))
    verdict = block.get("statistical_verdict")
    return {
        # Vor 0.68.0 gab es keine Herkunftsforderung — das alte „kalibriert“
        # war der reine Statistik-Ausgang.
        "calibrated": verdict,
        "statistical_verdict": verdict,
        "gate_n": block.get("gate_n"),
    }


def seed_legacy_history(
    store_file: Path,
    *,
    n_days: int = 30,
    rows_per_day: int = 4,
    seed: int = REPLAY_SEED,
    now: pd.Timestamp | None = None,
) -> int:
    """Migrationsbestand einsäen: settled ``verteilung``-Zeilen **ohne** Kontext.

    Genau das ist die Ausgangslage beim Deploy von 0.68.0: Monate gemischter
    Alt-Historie ohne Vertrags-Herkunft. Das alte Gate poolt sie (kann dadurch
    aufgehen); das Vertragskohorten-Gate sieht sie nur als ``unknown``-Legacy
    und lässt sich von ihnen nicht freigeben (A21-B5.1). Rückgabe: Anzahl
    gesäter Snapshot-Zeilen.
    """
    now = now or pd.Timestamp.now(tz="UTC")
    episodes: list[dict[str, Any]] = []
    settlements: list[dict[str, Any]] = []
    count = 0
    # Deterministisches Skill-Muster (wie die O6-Abnahme-Ledger): je Tag
    # 3×(0.75, win), 1×(0.75, loss), 1×(0.25, win), 3×(0.25, loss) —
    # Trefferquote passt zum P-Wert (Steigung 1), Bias 0, Brier ~0.19.
    pattern = (
        [(0.75, "win")] * 3 + [(0.75, "loss")] + [(0.25, "win")] + [(0.25, "loss")] * 3
    )
    for day in range(n_days):
        emitted = (now - pd.Timedelta(days=day + 1)).isoformat()
        for k, (p, outcome) in enumerate(pattern[:rows_per_day]):
            snap_id = f"legacy-{day}-{k}"
            episodes.append(
                {
                    "id": f"legacy-ep-{snap_id}",
                    "snapshots": [
                        {
                            "id": snap_id,
                            "action": "wait",
                            "p_correct": p,
                            "p_source": "verteilung",
                            "emitted_at": emitted,
                            # kein ``gate_context`` → unknown-Legacy
                        },
                    ],
                },
            )
            settlements.append(
                {
                    "snapshot_id": snap_id,
                    "outcome": outcome,
                },
            )
            count += 1
    if store_file.is_file():
        store = json.loads(store_file.read_text(encoding="utf-8"))
    else:
        store = {}
    store.setdefault("episodes", []).extend(episodes)
    store.setdefault("settlements", []).extend(settlements)
    store_file.parent.mkdir(parents=True, exist_ok=True)
    store_file.write_text(
        json.dumps(store, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return count


def load_holdout(path: Path, *, fuel: str = "e10") -> pd.DataFrame:
    """Äußeres Abnahmeset einlesen (Observations-Schema, eine Sorte)."""
    frame = pd.read_csv(path)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    frame = frame.sort_values("timestamp", kind="stable")
    frame = frame.loc[frame["fuel"].str.lower() == fuel.lower()]
    if frame.empty:
        raise ValueError(f"Abnahmeset {path} enthält keine Zeilen für {fuel}.")
    return frame.reset_index(drop=True)


def synthetic_holdout(
    *,
    days: int = 45,
    stations: int = 2,
    seed: int = REPLAY_SEED,
    start: str = "2026-09-01",
    fuel: str = "e10",
) -> pd.DataFrame:
    """Deterministischer Ersatzbestand zum Regressionstest des Harness.

    Tagesprofil + Wochenendniveau + AR(1)-Rauschen je Station (versetzte
    Niveaus) — gleicher Seed = identische Reihe. Der Ersatz ersetzt **kein**
    echtes Abnahmeset (Rolle ``synthetic`` im Report). Die ``source``-Spalte
    beschreibt den Transportpfad (``history``) — die Engine lehnt Demo-Labels
    zu Recht ab; die Ehrlichkeit über die Herkunft trägt der Report.
    """
    rng = np.random.default_rng(seed)
    index = pd.date_range(
        pd.Timestamp(start, tz=BERLIN),
        periods=days * 288,
        freq="5min",
    )
    hour = np.asarray(index.hour + index.minute / 60.0)
    rows: list[pd.DataFrame] = []
    for station in range(stations):
        # polling.json verlangt UUID-Formate (polling_plan.validate_sets).
        station_id = f"{(seed & 0xFFFFFFFF):08x}-0000-4000-8000-{station:012d}"
        noise = np.zeros(len(index))
        eps = rng.normal(0.0, 0.002, size=len(index))
        for i in range(1, len(index)):
            noise[i] = 0.85 * noise[i - 1] + eps[i]
        price = 1.65 + 0.05 * station + 0.04 * np.cos(hour * 2 * np.pi / 24) + noise
        rows.append(
            pd.DataFrame(
                {
                    "timestamp": index.astype(str),
                    "city": "Replay-Stadt",
                    "station_id": station_id,
                    "station_name": f"Replay-Station {station + 1}",
                    "fuel": fuel.upper(),
                    "price": np.round(price, 5),
                    "status": np.where(hour >= 6, "open", "closed"),
                    "source": "history",
                },
            ),
        )
    return pd.concat(rows, ignore_index=True)


def dedupe_dataset(dataset: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Je Station, Sorte und Zeitstempel eine Meldung; Rückgabe mit Anzahl.

    Der Replay rechnet auf dem rohen Export, nicht auf ``normalize_observations``.
    InfluxDB kann denselben Zeitpunkt doppelt liefern (Punkte vor 0.63.0 trugen
    Stadt und Name als Tags und bilden eine eigene Serie). Ohne diesen Schritt
    bricht ``truth.reindex`` jeden Fold ab, dessen Ursprung davor liegt. Die
    Stadt gehört nicht zum Schlüssel: Eine UUID gehört zu genau einem Set.
    """
    keys = ["station_id", "timestamp"]
    if "fuel" in dataset.columns:
        keys.insert(1, "fuel")
    if not dataset.duplicated(keys).any():
        return dataset, 0
    unique = drop_duplicate_observations(dataset, keys).sort_values(
        "timestamp", kind="stable", ignore_index=True
    )
    return unique, len(dataset) - len(unique)


def _reported_open(status: pd.Series) -> pd.Series:
    """Offen gemeldet? Leerer Status gilt wie in ``engine/data.py`` als offen."""
    text = status.fillna("open").astype(str).str.strip().str.lower()
    return text.isin(("open", ""))


def _station_observations(
    dataset: pd.DataFrame, station: str, *, fuel: str | None = None
) -> pd.DataFrame:
    """Rohbestand einer Station, optional auf eine Sorte geschnitten."""
    selected = dataset.loc[dataset["station_id"] == station].copy()
    if fuel is not None and "fuel" in selected.columns:
        selected = selected.loc[
            selected["fuel"].fillna("").astype(str).str.strip().str.lower()
            == fuel.lower()
        ]
    return selected.sort_values("timestamp", kind="stable")


def _settlement_truth(
    dataset: pd.DataFrame, station: str, *, fuel: str | None = None
) -> pd.Series:
    """Rohbeobachtungen einer Station für die nachträgliche Abrechnung.

    Nicht offene Meldungen bleiben als ``NaN`` stehen: Sie sind kein Preis,
    beenden aber die Gültigkeit des vorherigen (``decision_event``). Diese
    Rohzeitstempel sind bewusst *nicht* auf das Prognose-Raster übertragen;
    settlement und Forecast-Güte brauchen unterschiedliche Repräsentationen.
    """
    selected = _station_observations(dataset, station, fuel=fuel).set_index("timestamp")
    # engine.data.normalize_observations liest einen fehlenden Status und einen
    # leeren Status als legacy "open". Nur ein ausdrücklich unbekannter Status
    # bleibt eine Barriere; ohne die Spalte darf keine ganze Historie verloren
    # gehen (Live und Replay müssen hier dieselbe Normalisierung lesen).
    status = (
        selected["status"]
        if "status" in selected.columns
        else pd.Series("open", index=selected.index, dtype="string")
    )
    from .decision_event import observation_price

    prices = selected["price"].map(observation_price)
    return prices.where(_reported_open(status))


def _engine_grid_truth(
    observed: pd.DataFrame,
    station: str,
    origin: pd.Timestamp,
    cfg: Config,
    *,
    fuel: str | None = None,
) -> pd.Series:
    """Tatsächlich beobachtete Preise auf dem Engine-Verfügbarkeitsgrid.

    ``prepare_series`` bildet einen rohen Poll um ``ceil(Zeitstempel)`` auf sein
    Grid ab. Wie im Engine-Backtest wird nur ``response_observed`` bewertet:
    Engine-FFill ist keine neue reale Beobachtung und darf die Quantilgüte nicht
    künstlich mit zusätzlichem Gewicht versorgen. ``price.where(observed)``
    behält geschlossene, ungültige und vom Hampel-Filter entfernte Zeilen als
    NaN-Barrieren; sie werden von ``quantile_scores`` nicht als Truth gezählt.
    """
    from engine.data import normalize_observations, prepare_series

    selected = _station_observations(observed, station, fuel=fuel)
    if selected.empty:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    selected = selected.copy()
    # Ein Replay-Export muss nicht zwingend alle Engine-Metadaten enthalten.
    # Fehlende Werte werden eindeutig ergänzt, nicht geraten.
    selected["city"] = (
        selected["city"].fillna(selected["station_id"])
        if "city" in selected.columns
        else selected["station_id"]
    )
    selected["station_name"] = (
        selected["station_name"].fillna(selected["station_id"])
        if "station_name" in selected.columns
        else selected["station_id"]
    )
    selected["fuel"] = (
        selected["fuel"].fillna(fuel or "E10")
        if "fuel" in selected.columns
        else fuel or "E10"
    )
    selected["source"] = (
        selected["source"].fillna("history")
        if "source" in selected.columns
        else "history"
    )
    normalized, _ = normalize_observations(selected, cfg)
    parts: list[pd.Series] = []
    for series in prepare_series(normalized, cfg):
        if str(series.station_id) != str(station):
            continue
        frame = series.frame
        # response_observed markiert die Gridzelle einer echten Meldung,
        # observed zusätzlich einen gültigen offenen Preis nach Hampel.
        values = frame["price"].where(frame["observed"])
        # Die Gridzelle allein ist kein Cutoff: Eine Meldung um 09:59 wäre
        # zwar erst um 10:00 sichtbar, gehört bei einem 10:00-Origin aber
        # noch zur strikt vergangenen Trainingsinput-Seite. ``observed_at``
        # behält den rohen Poll-Zeitstempel und verhindert diesen Cutoff-Leak.
        response = frame["response_observed"] & (frame["observed_at"] >= origin)
        parts.append(values.loc[response])
    if not parts:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    truth = pd.concat(parts).sort_index(kind="stable")
    truth = truth.loc[~truth.index.duplicated(keep="last")]
    return truth.loc[truth.index >= origin]


def _replay_truth(
    observed: pd.DataFrame,
    stations: list[str],
    origin: pd.Timestamp,
    *,
    cfg: Config | None = None,
    fuel: str | None = None,
) -> tuple[dict[str, pd.Series], dict[str, pd.Series]]:
    """Getrennte Truth-Repräsentationen für Prognosegüte und Settlement.

    ``truth_by_station`` enthält ab dem Ursprung nur reale Beobachtungen auf dem
    Engine-Grid (mit NaN-Barrieren). ``settlement_truth`` behält den vollständigen
    Rohbestand, damit ein frischer Preis vor dem Ursprung Carry und Schließbarrieren
    korrekt liefern kann. Keine der beiden Mapping verwendet später verfügbare
    Preise als Trainingsinput.
    """
    cfg = cfg or Config()
    truth_by_station: dict[str, pd.Series] = {}
    settlement_truth: dict[str, pd.Series] = {}
    for station in stations:
        settlement_truth[station] = _settlement_truth(observed, station, fuel=fuel)
        truth_by_station[station] = _engine_grid_truth(
            observed, station, origin, cfg, fuel=fuel
        )
    return truth_by_station, settlement_truth


def fold_evidence(
    snapshot: dict[str, Any] | None,
    origin: pd.Timestamp,
    truth_by_station: dict[str, pd.Series],
    *,
    observed_through: pd.Timestamp | dict[str, pd.Timestamp] | None,
) -> dict[str, Any]:
    """Tagesbeweis aus dem Ledger-Snapshot + historischer Realisierung.

    Der Snapshot trägt die **Tabellenaktion** (``action``) und die
    Verteilungs-P (``p_correct``/``p_source``), also genau das, was im
    Shadow-Betrieb gemessen wird. Die Realisierung kommt aus den
    historischen Preisen — der Replay braucht dafür keinen
    InfluxDB-Lesezugriff zur Abrechnungszeit.

    Zeitraum, Station und Schwelle legt ``app/decision_event.py`` fest,
    dieselbe Stelle wie im Live-Settlement
    (``app/feedback.py::_settle_one_snapshot``): Nur so sind Replay- und
    Live-Zeilen im Gate vergleichbar.
    """
    from .decision_event import shadow_view
    from .feedback import _parse_ts, snapshot_calibration_state

    newest = snapshot
    if not isinstance(newest, dict) or not newest.get("emitted_at"):
        return {"reason": "no_snapshot", "decided_at": origin.isoformat()}
    stamped = _parse_ts(newest.get("emitted_at"))
    if stamped is None or abs((stamped - origin.to_pydatetime()).total_seconds()) > 60:
        # Die 30-Minuten-Kollapsregel hat keinen neuen Snapshot geschrieben —
        # derselbe Tag zweimal zu zählen wäre doppelte Evidenz.
        return {"reason": "collapsed", "decided_at": origin.isoformat()}
    head = {
        "action": newest.get("action"),
        "decided_at": origin.isoformat(),
        "calibration_mode": snapshot_calibration_state(newest),
    }
    if newest.get("action") == "no_advice":
        declined = {**head, "decline_reason": newest.get("decline_reason")}
        shadow = shadow_view(newest)
        if shadow is None:
            return {**declined, "reason": "no_advice"}
        # Grauzone: kein Beleg für das Gate, aber eine prüfbare Aussage.
        return {
            **declined,
            "reason": "gray_zone",
            "shadow": {
                "p": shadow["shadow_p_wait"],
                **_settle_observed(shadow, truth_by_station, observed_through),
            },
        }
    settled = _settle_observed(newest, truth_by_station, observed_through)
    if "reason" in settled:
        return {**head, **settled}
    return {**head, "snapshot": newest, **settled}


def _settle_observed(
    snapshot: dict[str, Any],
    truth_by_station: dict[str, pd.Series],
    observed_through: pd.Timestamp | dict[str, pd.Timestamp] | None,
) -> dict[str, Any]:
    """Abrechnung eines Snapshots gegen die Historie — oder ``{"reason": …}``."""
    from .decision_event import (
        event_outcome,
        event_station,
        event_window,
        realized_price,
    )
    from .feedback import _finite_price, _parse_ts

    action = snapshot.get("action")
    if action not in ("wait", "refuel_now", "refuel_elsewhere"):
        return {"reason": f"unknown_action:{action}"}
    station_id = event_station(snapshot)
    if not station_id:
        return {"reason": "no_station"}
    truth = truth_by_station.get(station_id)
    if truth is None or truth.empty:
        return {"reason": "no_truth"}
    event = event_window(snapshot, _parse_ts)
    if event is None:
        return {"reason": "no_window"}
    start, end = event
    # Ein abgeschnittener Export darf nicht als vollständiges Fenster gelten:
    # sonst kann ein späterer Preis fehlen und die Gate-Evidenz verzerrt sein.
    # Der letzte Zeitstempel ist nur eine konservative Untergrenze der
    # Datenreichweite, kein Beweis für Lückenfreiheit einzelner Stationen.
    # Im produktiven Replay kommt ein Mapping je Station; ein späterer Export
    # einer anderen Station darf das eigene Fenster nicht verlängern.
    covered_through = (
        observed_through.get(station_id)
        if isinstance(observed_through, dict)
        else observed_through
    )
    if covered_through is None or pd.isna(covered_through) or covered_through < end:
        return {"reason": "incomplete_settlement_window"}
    near = truth.loc[
        (truth.index >= start - pd.Timedelta(hours=1)) & (truth.index <= end)
    ]
    prices = ((stamp, _finite_price(value)) for stamp, value in near.items())
    p_real = realized_price(
        action,
        [(stamp.to_pydatetime(), price, price is not None) for stamp, price in prices],
        start,
        end,
    )
    if p_real is None:
        return {"reason": "no_realized_price"}
    anchor_value = _finite_price(snapshot.get("price_now"))
    if anchor_value is None:
        return {"reason": "no_emit_price"}
    scored = event_outcome(action, anchor_value, p_real, snapshot=snapshot)
    assert scored is not None  # Aktion oben geprüft
    return {
        "p_realized": round(p_real, 3),
        "p_emit": round(anchor_value, 3),
        "saving_ct": round((anchor_value - p_real) * 100.0, 2),
        "outcome": scored[0],
    }


def _event_pair_from_evidence(
    evidence: dict[str, Any],
) -> tuple[float | None, float | None]:
    """Gepaarte Wahrscheinlichkeit und Kredit des Gate-Ereignisses."""
    from .feedback import gate_row_from

    row = gate_row_from(evidence.get("snapshot"), evidence)
    return (row["p"], row["outcome"]) if row is not None else (None, None)


def run_fold(
    *,
    dataset: pd.DataFrame,
    settings_factory: Callable[[Path], Any],
    origin: pd.Timestamp,
    cfg: Config,
    workdir: Path,
    horizons: tuple[int, ...] = (24, 72, 168),
    params: dict[str, Any] | None = None,
    legacy_history_rows: int = 0,
    fuel: str = "e10",
    research_callback: Callable[..., dict[str, Any]] | None = None,
    _prepared_dataset: bool = False,
    _backtest_cache_dir: Path | None = None,
    calibrated_pass: bool = False,
    later_decisions: tuple[pd.Timestamp, ...] = (),
) -> ReplayFold:
    """Ein Fold: echte Produktionskette ab ``origin`` + Bewertung.

    Dateneingänge (Historie/Live) sind strikt vor ``origin`` geschnitten; die
    Realisierung danach dient ausschließlich der Bewertung. Ein Fehler in der
    Kette wird im Fold vermerkt (``error``), nicht verschluckt. Ein Tag ohne
    Trainingsbasis ist kein Fehler, sondern ``skip_reason``.

    ``calibrated_pass`` wertet zusätzlich den im Backtest vor dem Ursprung
    abgenommenen B2-Kandidaten aus. Dabei wird derselbe erste Refresh und
    dieselbe Veröffentlichung wiederverwendet: Die 24-h-Prognose wird aus dem
    vorhandenen Modellartefakt mit der neuen Kurve neu projiziert, aber es
    gibt keinen zweiten Fit und keinen zweiten Publikations-Commit. Live
    stammt die Kurve aus dem *vorigen* Lauf; der Replay-Beweis simuliert genau
    diese Kurvenüberlagerung ohne neue Daten oder einen neuen Modellstand.

    ``later_decisions`` sind weitere Entscheidungszeitpunkte desselben Tages.
    Sie nutzen die Veröffentlichung vom ``origin`` und den Preis, der zu ihrer
    Zeit bekannt war. Das kostet je Zeitpunkt nur die Entscheidung, keinen
    neuen Fit, und entspricht dem Betrieb: Dort läuft der Modelljob einmal am
    Tag, entschieden wird den ganzen Tag über.
    """
    from app.data import LiveData, publication
    from app.refresh import refresh

    workdir.mkdir(parents=True, exist_ok=True)
    if not _prepared_dataset:
        dataset = dataset.copy()
        dataset["timestamp"] = pd.to_datetime(dataset["timestamp"], utc=True)
        dataset = dataset.sort_values("timestamp", kind="stable")
    dataset, _ = dedupe_dataset(dataset)
    # NaN-/Statusmeldungen sind Beobachtungen und barrieren den Carry. Sie
    # dürfen weder im Refresh noch in der History-CSV verloren gehen: Ein
    # numerischer Preis auf einer geschlossenen Zeile ist in der Engine ebenso
    # wie ein NaN kein Preis, aber eben eine ausdrückliche Schließbarriere.
    # Für Stationsauswahl und die grobe Qualitätsanzeige verwenden wir weiterhin
    # nur numerische Preise; das Training erhält den vollständigen Bestand der
    # angeforderten Sorte. Ohne Fuel-Spalte bleibt der Legacy-Bestand lesbar.
    observed = dataset
    if "fuel" in observed.columns:
        observed = observed.loc[
            observed["fuel"].fillna("").astype(str).str.strip().str.lower()
            == fuel.lower()
        ].copy()
    dataset = observed.loc[observed["price"].notna()]
    before = dataset.loc[dataset["timestamp"] < origin]
    training_before = observed.loc[observed["timestamp"] < origin]
    stations = sorted(before["station_id"].unique())
    origin_str = origin.isoformat()
    local_origin = origin.tz_convert(cfg.timezone)
    fold = ReplayFold(
        origin=origin_str,
        day=local_origin.date().isoformat(),
        origin_hour=local_origin.hour + local_origin.minute / 60.0,
        fuel=fuel,
        pooling="shared",
        # A21-B5.1: Der Replay misst den Standardlauf. Sobald die
        # Regime-Verkürzung ins Spiel kommt, lautet die ID
        # ``…+bootstrap=regime_short`` — genau wie im Gate-Kontext
        # (``app/gate_context.py::model_contract_id``).
        model_contract=(
            f"profile_ar2+day_pair=1+shared=1+bootstrap={BOOTSTRAP_MODE_DEFAULT}"
        ),
        horizon_hours=max(horizons),
        data_quality=data_quality_label(
            before.set_index("timestamp"),
            origin - pd.Timedelta(days=cfg.train_days),
            origin,
        ),
        regime_ref=None,
    )
    phase = "prepare"
    try:
        if before.empty or training_before.empty:
            raise ReplayDaySkipped("insufficient_data", "keine Preise vor dem Ursprung")
        settings = settings_factory(workdir)
        # Der Live-Refresh kennt ebenfalls nur ``model_days`` Historie. Ohne
        # diesen Schnitt wüchse die Fold-CSV mit jedem Tag des Laufs. Der
        # Schnitt geschieht auf dem vollständigen Beobachtungsbestand; ein
        # numerischer Schnitt würde NaN- und Statusbarrieren wieder entfernen.
        training_before = training_before.loc[
            training_before["timestamp"]
            >= origin - pd.Timedelta(days=int(settings.model_days) + 1)
        ]
        history_csv = workdir / "history.csv"
        # ``status`` ist Teil des Observations-Schemas. Ohne diese Spalte würde
        # normalize_observations einen numerischen closed-Preis als Legacy-open
        # lesen und die Schließbarriere still in einen Trainingspreis verwandeln.
        training_before.to_csv(history_csv, index=False)
        # Ein Replay ist pro Kraftstoff isoliert. Die laufende App kann
        # mehrere Modell-Fuels konfiguriert haben, die Fold-CSV enthält aber
        # nur den vom Replay exportierten Fuel.
        settings = replace(settings, model_fuels=(fuel,))
        if legacy_history_rows > 0:
            seed_legacy_history(
                settings.runtime / "feedback" / "store.json",
                n_days=max(1, legacy_history_rows // 8),
                rows_per_day=8,
                now=origin,
            )

        def run_refresh() -> None:
            refresh_result = refresh(
                settings,
                now=origin,
                offline_dataset=training_before,
                offline_history_csv=history_csv,
                offline_config=cfg,
                **(
                    {"offline_backtest_cache_dir": _backtest_cache_dir}
                    if _backtest_cache_dir is not None
                    else {}
                ),
            )
            if not isinstance(refresh_result, dict) or refresh_result.get(
                "state"
            ) not in ("success", "partial"):
                detail = (
                    refresh_result.get("error_code")
                    if isinstance(refresh_result, dict)
                    else "invalid_result"
                )
                if detail in SKIP_REFRESH_CODES:
                    days = usable_history_days(training_before, origin, cfg)
                    raise ReplayDaySkipped(
                        SKIP_REFRESH_CODES[detail],
                        f"{days} Tage Historie im {cfg.train_days}-Tage-Fenster "
                        f"(Minimum {cfg.min_train_days}): "
                        + (_refresh_failure_detail(settings) or str(detail)),
                    )
                raise RuntimeError(f"replay_refresh_failed: {detail or 'unknown'}")

        phase = "refresh"
        run_refresh()
        phase = "score"
        published = publication(settings)
        fold.regime_ref = (published or {}).get("regime_ref")
        # A21-B5.1: Der Fold weist den Vertrag aus, den der Lauf tatsächlich
        # veröffentlicht hat. Ein frischer Monitoralarm verkürzt die
        # Bootstrap-Halbwertszeit auf sieben Tage — dieser Lauf gehört in eine
        # eigene Kohorte, und die Replay-Auswertung darf ihn nicht mit
        # Standardläufen mitteln.
        # Der Bootstrap-Modus kann je Station verschieden sein (lokale
        # Monitor-Sperre). Er wird erst nach der Stationswahl zugeordnet;
        # verschiedene Stationsverträge sind kein Fehler des gesamten Folds.
        forecast_rows = [
            row
            for row in published.get("forecasts", [])
            if str(row.get("fuel") or "").lower() == fuel.lower()
        ]

        truth_by_station, settlement_truth = _replay_truth(
            observed, stations, origin, cfg=cfg, fuel=fuel
        )
        per_station_scores: list[tuple[str, dict[str, Any]]] = []
        for row in published.get("forecasts", []):
            if str(row.get("fuel") or "").lower() != fuel:
                continue
            points = row.get("points") or []
            if not points:
                continue
            frame = pd.DataFrame(points)
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
            frame = frame.set_index("timestamp").sort_index()
            truth = truth_by_station.get(str(row.get("station_id")))
            if truth is None:
                continue
            scores = quantile_scores(frame, truth)
            per_station_scores.append((str(row.get("station_id")), scores))

        def query_at(when: pd.Timestamp) -> Callable[..., list]:
            return partial(_last_prices, observed, stations, when, fuel)

        if research_callback is not None:
            # Die Forschung erhält den exakt selben einmal gefitteten Stand;
            # sie läuft vor jedem Ledger-Schreibvorgang ausschließlich in Scratch.
            fold.research = research_callback(
                live=LiveData(
                    settings,
                    query=query_at(origin),
                    clock=lambda: origin.to_pydatetime(),
                ),
                publication=published,
                params=dict(params or DECISION_PARAMS),
                origin=origin,
                # Auch hier bleiben NaN-/Statusmeldungen als Barrieren erhalten;
                # nur so erkennt die kausale Ausführung einen veralteten Anker.
                dataset=observed,
                fuel=fuel,
            )
            return fold
        # A21-B5.4: Der Ledger-Snapshot wird **in-memory** mitgenommen — die
        # 90-Tage-Retention lagert historische Tage beim Speichern aus, auf
        # der Platte wäre der Tagesbeweis nach dem Lauf nicht mehr da.
        phase = "decide"
        decision, snapshot = _decide_at(
            settings, query_at(origin), origin, dict(params or DECISION_PARAMS)
        )
        primary = decision.get("primary") or {}
        fold.action = primary.get("action")
        anchor = (primary.get("station") or {}).get("price_now")
        window = primary.get("recommended_window") or {}
        best_id = (primary.get("station") or {}).get("id") or (
            stations[0] if stations else ""
        )
        selected_row = next(
            (
                row
                for row in forecast_rows
                if str(row.get("station_id")) == str(best_id)
            ),
            None,
        )
        from .gate_context import model_contract_id

        fold.model_contract = model_contract_id(selected_row)
        # Nur die ausgewählte Station bewerten, niemals unterschiedliche
        # Bootstrap-Kohorten zu einer einzigen Kennzahl zusammenmitteln.
        per_station_scores = [
            scores for station, scores in per_station_scores if station == str(best_id)
        ]
        for scores in per_station_scores:
            fold.pit_values.extend(scores["pit_values"])
        if per_station_scores:
            fold.mae_q50_ct = _mean_or_none(
                [s["mae_q50_ct"] for s in per_station_scores]
            )
            fold.picp50 = _mean_or_none([s["picp50"] for s in per_station_scores])
            fold.picp95 = _mean_or_none([s["picp95"] for s in per_station_scores])
            fold.sharpness95_ct = _mean_or_none(
                [s["sharpness95_ct"] for s in per_station_scores]
            )

        # Die Regret-/Nutzenscore ist eine historische Orakelmetrik, aber auch
        # sie muss dieselbe Station und denselben Ereigniszeitpunkt lesen wie
        # das Settlement. Bei „woanders“ ist das die Alternative und die
        # berechnete Ankunft, nicht das empfohlene Wartefenster der Ausgangs-
        # station. Die Prognosegüte bleibt bewusst bei `best_id`.
        from .decision_event import event_station, event_window, shadow_view
        from app.feedback import _finite_price, _parse_ts

        score_snapshot = snapshot if isinstance(snapshot, dict) else {}
        # Auch eine Grauzone ist im Ledger noch ``no_advice``. Für den
        # Schatten-Score ist aber ``shadow_view`` die scorebare ``wait``-Frage;
        # ohne diese Umwandlung würde decision_scores fälschlich 0 ct liefern.
        score_event = shadow_view(score_snapshot) or score_snapshot
        score_station = event_station(score_event) or best_id
        # Die numerische Score muss exakt dasselbe Ereignis lesen wie das
        # Settlement. Bei gesperrter Anzeige ist `primary.action` no_advice,
        # während der Snapshot bewusst die Tabellenaktion im Shadow misst.
        # Deshalb dürfen weder Aktion noch Anker/Fenster aus der Anzeige
        # stammen, wenn ein Snapshot vorhanden ist.
        score_action = score_event.get("action") or fold.action
        score_window = (
            {
                "start": score_event.get("window_start"),
                "end": score_event.get("window_end"),
            }
            if score_event
            else window
        )
        if score_action == "refuel_elsewhere":
            arrival = event_window(score_event, _parse_ts)
            score_window = (
                {"start": arrival[0].isoformat(), "end": arrival[1].isoformat()}
                if arrival is not None
                else {}
            )
        score_anchor = (
            _finite_price(score_event.get("price_now")) if score_event else anchor
        )
        truth = truth_by_station.get(score_station)
        anchor_ts = origin
        if truth is not None and score_anchor is not None:
            oracle = truth.loc[truth.index > anchor_ts].dropna()
            decision_result = decision_scores(
                score_action,
                score_window.get("start"),
                score_window.get("end"),
                float(score_anchor),
                oracle,
                policy_truth=settlement_truth.get(score_station),
            )
            fold.net_benefit_ct = decision_result["net_benefit_ct"]
            fold.regret_ct = decision_result["regret_ct"]
        fold.gate_new_calibrated = decision.get(
            "release_ready", decision.get("calibrated")
        )
        fold.gate_new_context = decision.get("gate_context")
        from app.feedback import load_store

        store = load_store(settings)
        # A21-B5.4: Der Tagesbeweis wird **vor** der Bewertung des Gates
        # abgeleitet — er beschreibt den Snapshot, nicht das Verdict.
        # Auch die letzte Schließ-/Fehlpreis-Meldung gehört zur Datenreichweite:
        # Sie ist eine Barrier, kein Preis, und darf das Fenster nicht künstlich
        # als unvollständig erscheinen lassen.
        observed_through = (
            observed.groupby("station_id")["timestamp"].max().to_dict()
            if not observed.empty
            else {}
        )
        fold.evidence = fold_evidence(
            snapshot, origin, settlement_truth, observed_through=observed_through
        )
        # P(correct) muss zur tatsächlich abgerechneten Aktion, Station,
        # Fenster- und Schwellenregel gehören. Fehlende Evidenz darf keinen
        # künstlichen Misserfolg erzeugen; Ties zählen wie im Gate halb.
        phase = "settle"
        fold.event_p, fold.event_outcome = _event_pair_from_evidence(fold.evidence)
        legacy = legacy_mixed_verdict(store)
        fold.gate_legacy_calibrated = legacy.get("calibrated")
        fold.gate_legacy_n = legacy.get("gate_n")

        def evidence_at(
            when: pd.Timestamp, *, forecast_publication: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            # Eigenes Tagebuch je Zeitpunkt: Sonst schluckte die Kollapsregel
            # eine wiederholte Ablehnung, und die Hysterese koppelte
            # Entscheidungen, die Stunden auseinanderliegen.
            shutil.rmtree(settings.runtime / "feedback", ignore_errors=True)
            _, taken = _decide_at(
                settings,
                query_at(when),
                when,
                dict(params or DECISION_PARAMS),
                forecast_publication=forecast_publication,
            )
            return fold_evidence(
                taken, when, settlement_truth, observed_through=observed_through
            )

        fold.later_evidence = [_guarded(evidence_at, when) for when in later_decisions]
    except ReplayDaySkipped as skipped:
        fold.skip_reason = skipped.reason
        fold.skip_detail = skipped.detail
        return fold
    except Exception as exc:  # ehrlich dokumentiert statt verschluckt
        fold.error = f"{type(exc).__name__}: {exc}"
        fold.error_detail = error_detail(exc, phase)
        return fold
    if calibrated_pass:
        # Scheitert nur dieser Zusatz, bleibt der rohe Tagesbeweis gültig.
        try:
            fold.calibration_note, calibrated = _calibrated_evidence(
                published=published,
                evidence_at=evidence_at,
                times=(origin, *later_decisions),
                fuel=fuel,
                settings=settings,
                origin=origin,
                cfg=cfg,
            )
            if calibrated:
                fold.evidence_calibrated, *fold.later_evidence_calibrated = calibrated
        except Exception as exc:
            fold.calibration_note = f"calibrated_pass_failed: {type(exc).__name__}"
            fold.error_detail = error_detail(exc, "calibrated_pass")
    return fold


def _last_prices(
    dataset: pd.DataFrame,
    stations: list[str],
    when: pd.Timestamp,
    fuel: str,
    _cfg: Any = None,
    _flux: Any = None,
) -> list[dict[str, str]]:
    """Letzte Meldung je Station **vor** ``when`` — der Live-Preis von damals.

    Die letzte Meldung, nicht der letzte Preis: Hat die Station um 19:50 Uhr
    geschlossen, gibt es um 20:00 Uhr wie im Betrieb keinen Preis und damit
    keine Empfehlung für sie.
    """
    known = dataset.loc[dataset["timestamp"] < when]
    if "fuel" in known.columns:
        known = known.loc[
            known["fuel"].fillna("").astype(str).str.strip().str.lower() == fuel.lower()
        ]
    newest = known.drop_duplicates("station_id", keep="last").set_index("station_id")
    rows = []
    for station in stations:
        if station not in newest.index:
            continue
        last = newest.loc[station]
        status = last.get("status")
        rows.append(
            {
                "_time": str(last["timestamp"]),
                "city": str(last.get("city") or "Replay-Stadt"),
                "station_id": station,
                "station": str(last.get("station_name") or station),
                "status": "open" if pd.isna(status) else str(status) or "open",
                fuel: "" if pd.isna(last["price"]) else str(last["price"]),
            },
        )
    return rows


def _decide_at(
    settings,
    query: Callable[..., list],
    when: pd.Timestamp,
    params: dict[str, Any],
    *,
    forecast_publication: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Produktionsentscheidung zum Zeitpunkt ``when`` samt Ledger-Snapshot.

    Ein optionales ``forecast_publication`` ist ein flüchtiger Replay-Stand.
    Es ändert weder die Produktions-API noch eine Datei auf dem Laufzeitmedium.
    """
    from app.data import LiveData
    from app.decide import evaluate_decide

    captured: dict[str, Any] = {}
    decision = evaluate_decide(
        LiveData(settings, query=query, clock=lambda: when.to_pydatetime()),
        params,
        # Der Snapshot selbst wird festgehalten, nicht der Store: Die
        # Retention archiviert alte Episoden beim Speichern aus dem
        # Store-Dict — der Snapshot-Knoten bleibt dabei erhalten.
        on_snapshot=lambda _store, ep: captured.update(
            snapshot=(ep or {}).get("last_snapshot") or captured.get("snapshot")
        ),
        forecast_publication=forecast_publication,
    )
    return decision, captured.get("snapshot")


def _guarded(
    evidence_at: Callable[[pd.Timestamp], dict[str, Any]], when: pd.Timestamp
) -> dict[str, Any]:
    """Scheitert ein späterer Zeitpunkt, bleiben die übrigen des Tages gültig."""
    try:
        return evidence_at(when)
    except Exception as exc:
        return {
            "reason": "decision_error",
            "decided_at": when.isoformat(),
            "detail": error_detail(exc, "decide"),
        }


def _calibrated_publication(
    *,
    settings,
    published: dict[str, Any],
    origin: pd.Timestamp,
    cfg: Config,
    fuel: str,
) -> dict[str, Any] | None:
    """Leitet ``pit_24h`` aus dem *ersten* Refresh ab, ohne ihn zu wiederholen.

    Der erste Lauf schreibt genau ein Modellartefakt und eine Veröffentlichung.
    Für den kalibrierten Replay-Beweis lesen wir dieses Artefakt und ersetzen
    nur die 24-h-Prognose durch ``predict`` mit der eben abgenommenen Kurve.
    Es gibt weder einen neuen Fit noch einen neuen Publikations-Commit. Die
    flüchtige Bundle ist bewusst kein Ersatz für die productive Veröffentlichung:
    Sie wird nur an die Entscheidung des Replays übergeben.

    Die Provenienz wird vor jeder kurvenüberlagerten Prognose geprüft. Ein
    fremdes Modell, ein anderer Origin oder ein anderer Fit wird nicht still
    durch die Kurve „korrigiert“; stattdessen scheitert der Zusatzdurchgang und
    der rohe Tagesbeweis bleibt gültig.
    """
    from app.data import read_json
    from app.model_jobs import _draws, _records
    from app.refresh import (
        active_regime_monitor,
        calibration_fingerprint,
        calibration_regime_blackout,
        calibration_regime_warning,
        publication_regime_warning,
    )
    from app.regime_monitor import station_blocked
    from engine.calibration import (
        calibration_active,
        calibration_envelope,
        candidate_accepted,
    )
    from engine.models import predict, predict_decision_paths, with_calibration

    model_name = published.get("model_file")
    if not isinstance(model_name, str) or not model_name:
        return None
    artifact = read_json(Path(settings.runtime) / "engine" / model_name)
    if not isinstance(artifact, dict) or not isinstance(artifact.get("models"), list):
        return None
    models_by_identity: dict[tuple[str, str, str], dict[str, Any]] = {}
    for model in artifact["models"]:
        if not isinstance(model, dict):
            continue
        key = (
            str(model.get("city") or ""),
            str(model.get("station_id") or ""),
            str(model.get("fuel") or "").lower(),
        )
        if all(key):
            models_by_identity[key] = model

    rows = list(published.get("forecasts") or [])
    calibrated_rows = list(rows)
    changed = False
    model_kind = str(getattr(settings, "model_kind", "profile_ar2"))
    shared = bool(getattr(settings, "shared_draws", True))
    day_pair = bool(getattr(settings, "day_pair", True))
    regime_warning = calibration_regime_warning(
        origin, cfg, fuel
    ) or publication_regime_warning(published)
    activation_blocked = calibration_regime_blackout(origin, cfg, fuel)
    monitor_blocked = active_regime_monitor(published, origin)

    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("retained_previous"):
            continue
        if str(row.get("fuel") or "").lower() != fuel.lower():
            continue
        candidate = row.get("calibration_candidate")
        if not candidate_accepted(candidate):
            continue
        # Der Kandidat darf nur Daten vor dem aktuellen Fit-Ursprung enthalten.
        # `end_local` ist sonst nur Provenienz-Deko und ein späterer Kandidat
        # könnte still einen Look-ahead in die flüchtige Prognose bringen.
        try:
            candidate_end = pd.Timestamp(candidate.get("end_local"))
            if pd.isna(candidate_end) or candidate_end.tzinfo is None:
                raise ValueError("missing candidate cutoff")
            if candidate_end.tz_convert("UTC") > origin.tz_convert("UTC"):
                raise ValueError("future candidate cutoff")
        except (TypeError, ValueError):
            raise ValueError("calibrated_candidate_cutoff_mismatch") from None
        key = (
            str(row.get("city") or ""),
            str(row.get("station_id") or ""),
            str(row.get("fuel") or "").lower(),
        )
        model = models_by_identity.get(key)
        if model is None:
            continue
        # Genau dasselbe Modell und derselbe Datencutoff wie in der ersten
        # Veröffentlichung. ``model_id`` ist zusätzlich als Fit-Fingerprint
        # vorhanden; Origin und Training-End sind die starke Cutoff-Prüfung.
        try:
            same_origin = pd.Timestamp(model.get("origin")) == pd.Timestamp(origin)
            same_training_end = pd.Timestamp(
                model.get("training_end_exclusive")
            ) == pd.Timestamp(origin)
            same_row_origin = pd.Timestamp(row.get("origin")) == pd.Timestamp(origin)
        except (TypeError, ValueError):
            same_origin = same_training_end = same_row_origin = False
        if not (same_origin and same_training_end and same_row_origin):
            raise ValueError("calibrated_model_cutoff_mismatch")
        if row.get("model_id") and row.get("model_id") != model.get("model_id"):
            raise ValueError("calibrated_model_identity_mismatch")
        # Ein bestätigter Regimebruch darf weder einen alten Fit mit neuer
        # Kurve noch eine un-alignierte Kurve freigeben. Das entspricht der
        # Sperre in ``ModelTaskPool._run`` und verhindert eine Schein-Provenienz.
        if (
            monitor_blocked
            or station_blocked(model)
            or any(
                entry.get("confirmed") and not entry.get("aligned")
                for entry in model.get("regime_alignment") or []
            )
        ):
            continue
        envelope = calibration_envelope(
            candidate,
            enabled=bool(getattr(settings, "calibration", True)),
            model_kind=model_kind,
            shared_draws=shared,
            day_pair=day_pair,
            activation_blocked=activation_blocked,
            regime_warning=regime_warning,
        )
        if not calibration_active(envelope):
            continue
        calibrated_model = with_calibration(model, envelope)
        diagnostics: dict[str, Any] = {}
        frame, paths = predict(
            calibrated_model,
            hours=24,
            return_paths=True,
            shared_draws=shared,
            day_pair=day_pair,
            kind=model_kind,
            diagnostics=diagnostics,
        )
        # 0.95.0 Entkopplung: Der Entscheidungspfad folgt derselben PIT-
        # Kalibrierung wie die Bänder — sonst wäre die kalibrierte Kurve
        # im Band, die P aber aus dem unkalierten Pfad gezählt. Ein Fehler
        # hier kippt nicht die Bänder: ``decide`` fällt dann ehrlich auf
        # ``raw`` zurück (Fallback ``decoupled_unavailable``).
        try:
            decision_paths = predict_decision_paths(
                calibrated_model,
                hours=24,
                shared_draws=shared,
                day_pair=day_pair,
                kind=model_kind,
            )
            decision_draws = _draws(
                frame.index,
                decision_paths,
                cfg,
                shared=shared,
                sliding=True,
                decision=True,
            )
        except Exception:
            decision_draws = {}
        calibrated_row = dict(row)
        calibrated_row.update(
            {
                "points": _records(frame),
                "draws_24h": _draws(
                    frame.index,
                    paths,
                    cfg,
                    shared=shared,
                    sliding=True,
                ),
                "decision_draws_24h": decision_draws,
                "pava_pool_stats": diagnostics.get("pava_pool_stats"),
                "calibration": envelope,
                "calibrated": True,
                "calibration_status": envelope.get("status"),
                "calibration_fingerprint": calibration_fingerprint(envelope),
            }
        )
        calibrated_rows[index] = calibrated_row
        changed = True

    if not changed:
        return None
    return {**published, "forecasts": calibrated_rows}


def _calibrated_evidence(
    *,
    published: dict[str, Any],
    evidence_at: Callable[..., dict[str, Any]],
    times: tuple[pd.Timestamp, ...],
    fuel: str,
    settings,
    origin: pd.Timestamp,
    cfg: Config,
) -> tuple[str, list[dict[str, Any]]]:
    """Kalibrierter Zusatzbeweis aus dem einmaligen Refresh des Folds.

    Der Kandidat kommt aus dem Backtest vor dem Ursprung. Er wird auf denselben
    Modellartefakt und denselben Cutoff angewendet; es gibt keinen zweiten Refresh
    und keine zweite Veröffentlichung. Trägt die gewählte Station zu einem
    Zeitpunkt keine aktive Kurve, gibt es dort keinen zweiten Beweis: Er wäre
    ein Duplikat des rohen.
    """
    from engine.calibration import candidate_accepted

    if not any(
        candidate_accepted(row.get("calibration_candidate"))
        for row in published.get("forecasts") or []
        if str(row.get("fuel") or "").lower() == fuel.lower()
    ):
        return "no_accepted_candidate", []
    calibrated_publication = _calibrated_publication(
        settings=settings,
        published=published,
        origin=origin,
        cfg=cfg,
        fuel=fuel,
    )
    if calibrated_publication is None:
        return "station_not_calibrated", []

    def calibrated_at(when: pd.Timestamp) -> dict[str, Any]:
        return evidence_at(when, forecast_publication=calibrated_publication)

    rows = [calibrated_at(times[0])]
    rows += [_guarded(calibrated_at, when) for when in times[1:]]
    kept = [row for row in rows if row.get("calibration_mode") == "pit_24h"]
    # Gescheiterte Zeitpunkte tragen keinen Beleg, stehen aber im Laufbericht.
    failed = [row for row in rows if row.get("reason") == "decision_error"]
    return "pit_24h" if kept else "station_not_calibrated", [*kept, *failed]


def run_replay(
    *,
    dataset: pd.DataFrame,
    settings_factory: Callable[[Path], Any],
    cfg: Config,
    workdir: Path,
    origins: list[pd.Timestamp],
    role: str = "development",
    seed: int = REPLAY_SEED,
    params: dict[str, Any] | None = None,
    legacy_history_rows: int = 0,
    fuel: str = "e10",
    horizons: tuple[int, ...] = (24, 72, 168),
) -> dict[str, Any]:
    """Walk-forward über alle Ursprünge + maschinenlesbarer Gesamtbericht."""
    dataset = dataset.copy()
    dataset["timestamp"] = pd.to_datetime(dataset["timestamp"], utc=True)
    dataset = dataset.sort_values("timestamp", kind="stable")
    folds: list[ReplayFold] = []
    for i, origin in enumerate(origins):
        fold = run_fold(
            dataset=dataset,
            settings_factory=settings_factory,
            origin=origin,
            cfg=cfg,
            workdir=workdir / f"fold-{i:03d}",
            horizons=horizons,
            params=params,
            legacy_history_rows=legacy_history_rows,
            fuel=fuel,
            _prepared_dataset=True,
            _backtest_cache_dir=workdir / "backtest-cache",
        )
        folds.append(fold)
    scored = [f for f in folds if not f.error and f.gate_new_calibrated is not None]
    divergences = sum(
        1
        for f in scored
        if bool(f.gate_new_calibrated) != bool(f.gate_legacy_calibrated)
    )
    overall = _overall_metrics(folds)
    result = {
        "schema_version": 1,
        "seed": seed,
        "role": role,
        "fuel": fuel,
        "operator": (
            "app.refresh.refresh (Aufbereitung→Fit→Bootstrap→PIT→Projektion→"
            "Veröffentlichung) → app.decide.evaluate_decide (Fenster/Netto)"
        ),
        "horizons": list(horizons),
        "legacy_history_rows": legacy_history_rows,
        "decision_score_contract": {
            "window_price": "ex_post_minimum",
            "executable_policy": False,
            "policy_ab_acceptance": False,
            "warning": "Fensterminimum mit Zukunftswissen; kein realer Kaufpreis.",
        },
        "overall": overall,
        "slices": _slice_overview(folds),
        "margins": evaluate_margins(overall),
        "gate_comparison": {
            "n_decisions": len(scored),
            "legacy_calibrated": sum(1 for f in scored if f.gate_legacy_calibrated),
            "new_calibrated": sum(1 for f in scored if f.gate_new_calibrated),
            "legacy_gate_n": max(
                (f.gate_legacy_n or 0 for f in folds),
                default=0,
            ),
            "divergences": divergences,
        },
        "folds": [f.as_dict() for f in folds],
        "limits": (
            "Rolle "
            + role
            + ": "
            + (
                "echtes äußeres Abnahmeset — einmaliger Freigabelauf; Ergebnis "
                "darf negativ ausfallen."
                if role == "acceptance"
                else "Entwicklungs-/Ersatzdaten; die echte Abnahme mit "
                "äußerem, zeitlich unangetastetem Set bleibt offen "
                "(docs/planung/LUECKEN.md)."
            )
        ),
    }
    return result


def evaluate_margins(
    metrics: dict[str, Any],
    *,
    margins: dict[str, dict[str, float]] = REPLAY_ACCEPTANCE,
) -> dict[str, Any]:
    """Vorab definierte Margen prüfen — ein Fehlschlag ist ein zulässiges Ergebnis."""

    def _fmt(value: float | None, digits: int = 3) -> str:
        return "—" if value is None else f"{value:.{digits}f}".replace(".", ",")

    verdicts: dict[str, Any] = {}
    for name, spec in margins.items():
        key = name.removesuffix("_max")
        value = metrics.get(key)
        if value is None:
            verdicts[name] = {"value": None, "ok": False, "note": "nicht messbar"}
            continue
        if "target" in spec:
            ok = abs(value - spec["target"]) <= spec["tolerance"]
            note = (
                f"Ziel {_fmt(spec['target'], 2)} ± {_fmt(spec['tolerance'], 2)} — "
                f"gemessen {_fmt(value)}"
            )
        else:
            ok = value <= spec["max"]
            note = f"Höchstens {_fmt(spec['max'])} — gemessen {_fmt(value)}"
        verdicts[name] = {"value": value, "ok": bool(ok), "note": note}
    judged = [item["ok"] for item in verdicts.values()]
    return {
        "margins": verdicts,
        "ok": all(judged) if judged else False,
        "judged": len(judged),
    }


def _slice_overview(folds: list[ReplayFold]) -> dict[str, Any]:
    """Slices Fuel/Pooling/Modellvertrag/Horizont/Datenqualität + Tages-KIs."""
    buckets: dict[str, dict[str, list[ReplayFold]]] = {}
    for fold in folds:
        if fold.error or fold.skip_reason:
            continue
        for axis, value in (
            ("fuel", fold.fuel),
            ("pooling", fold.pooling),
            ("model_contract", fold.model_contract),
            ("horizon", f"{fold.horizon_hours}h"),
            ("data_quality", fold.data_quality),
        ):
            buckets.setdefault(axis, {}).setdefault(value, []).append(fold)
    out: dict[str, Any] = {}
    for axis, groups in buckets.items():
        out[axis] = {}
        for value, group in sorted(groups.items()):
            p50 = [f.picp50 for f in group if f.picp50 is not None]
            p95 = [f.picp95 for f in group if f.picp95 is not None]
            regrets = [f.regret_ct for f in group if f.regret_ct is not None]
            by_day: dict[str, list[float]] = {}
            for fold in group:
                if fold.picp95 is not None:
                    by_day.setdefault(fold.day, []).append(fold.picp95)
            ci = block_bootstrap_ci(list(by_day.values()))
            out[axis][value] = {
                "n_folds": len(group),
                "picp50": round(float(np.mean(p50)), 4) if p50 else None,
                "picp95": round(float(np.mean(p95)), 4) if p95 else None,
                "picp95_block_ci": list(ci),
                "regret_median_ct": (
                    round(float(np.median(regrets)), 3) if regrets else None
                ),
                "sharpness95_ct": (
                    round(
                        float(
                            np.mean(
                                [
                                    f.sharpness95_ct
                                    for f in group
                                    if f.sharpness95_ct is not None
                                ],
                            ),
                        ),
                        4,
                    )
                    if any(f.sharpness95_ct is not None for f in group)
                    else None
                ),
            }
    return out


def _overall_metrics(folds: list[ReplayFold]) -> dict[str, Any]:
    ok = [f for f in folds if not f.error and not f.skip_reason]
    pits = [p for f in ok for p in f.pit_values]
    event_pairs = [
        (f.event_p, f.event_outcome)
        for f in ok
        if f.event_p is not None and f.event_outcome is not None
    ]
    events = event_scores(
        [p for p, _ in event_pairs], [outcome for _, outcome in event_pairs]
    )
    regrets = [f.regret_ct for f in ok if f.regret_ct is not None]
    nets = [f.net_benefit_ct for f in ok if f.net_benefit_ct is not None]
    p50 = [f.picp50 for f in ok if f.picp50 is not None]
    p95 = [f.picp95 for f in ok if f.picp95 is not None]
    sharp = [f.sharpness95_ct for f in ok if f.sharpness95_ct is not None]
    return {
        "n_folds": len(folds),
        "n_scored": len(ok),
        "n_failed": len(folds) - len(ok),
        "mae_q50_ct": (
            round(
                float(np.mean([f.mae_q50_ct for f in ok if f.mae_q50_ct is not None])),
                4,
            )
            if any(f.mae_q50_ct is not None for f in ok)
            else None
        ),
        "picp50": round(float(np.mean(p50)), 4) if p50 else None,
        "picp95": round(float(np.mean(p95)), 4) if p95 else None,
        "sharpness95_ct": round(float(np.mean(sharp)), 4) if sharp else None,
        "pit_mean": round(float(np.mean(pits)), 4) if pits else None,
        "event_brier": events["event_brier"],
        "ece": events["ece"],
        "reliability_bins": events["bins"],
        "net_benefit_ct_median": round(float(np.median(nets)), 3) if nets else None,
        "regret_median_ct": round(float(np.median(regrets)), 3) if regrets else None,
    }


def _manifest_md_line(manifest: Any) -> str:
    """Abnahme-Manifest als Lesezeile (M2) — ohne Hash kein Beleg."""
    if not isinstance(manifest, dict):
        return "- Abnahme-Manifest: fehlt (Lauf ohne Manifest)."
    holdout = manifest.get("holdout") or "—"
    sha = manifest.get("sha256") or "kein Hash — kein Abnahmebeweis"
    size = manifest.get("bytes")
    size_text = "—" if size is None else f"{size} Bytes"
    role = manifest.get("role") or "—"
    note = manifest.get("frozen_note") or ""
    line = f"- Bestand: {holdout} · SHA-256: {sha} · {size_text} · Rolle: {role}."
    return f"{line} {note}" if note else line


def write_replay_report(result: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """Maschinenlesbaren Report (JSON) + Lesefassung (Markdown) schreiben."""

    def _fmt(value: float | None, digits: int = 3) -> str:
        return "—" if value is None else f"{value:.{digits}f}".replace(".", ",")

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "report.json"
    json_path.write_text(
        json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    overall = result["overall"]
    margins = result["margins"]
    lines = [
        "# Replay-Bericht (A21-B5.3, #213)",
        "",
        f"- Stand: Seed {result['seed']}, Rolle {result['role']}, "
        f"{overall['n_folds']} Folds ({overall['n_failed']} fehlgeschlagen).",
        f"- Operator: {result['operator']} — Dateneingänge strikt vor dem "
        "Fold-Ursprung.",
        "- Margen prüfen nur Gesamtkennzahlen, ohne Mindestzahl oder Slice-Prüfung; "
        "kein Freigabenachweis.",
        "- Achtung: Nettonutzen und Regret verwenden rückblickend das "
        "Fensterminimum. Kein ausführbarer Kauf und kein Policy-A/B-Nachweis.",
        "",
        "## Abnahme-Manifest",
        "",
        _manifest_md_line(result.get("acceptance_manifest")),
        "",
        "## Gesamt",
        "",
        f"- q50-MAE {_fmt(overall['mae_q50_ct'])} ct · PICP50 "
        f"{_fmt(overall['picp50'])} · PICP95 {_fmt(overall['picp95'])} · "
        f"PI95-Breite {_fmt(overall['sharpness95_ct'])} ct",
        f"- Ereignis-Brier {_fmt(overall['event_brier'])} · ECE "
        f"{_fmt(overall['ece'])} · PIT-Mittel {_fmt(overall['pit_mean'])}",
        f"- Nettonutzen (Median) {_fmt(overall['net_benefit_ct_median'])} ct · "
        f"Regret (Median) {_fmt(overall['regret_median_ct'])} ct",
        "",
        "## Akzeptanzmargen",
        "",
        "| Marge | Wert | Urteil |",
        "|---|---|---|",
    ]
    for name, item in margins["margins"].items():
        lines.append(
            f"| {name} | {item['note']} | {'erfüllt' if item['ok'] else 'NICHT erfüllt'} |"
        )
    lines += [
        "",
        f"Gesamturteil: **{'erfüllt' if margins['ok'] else 'NICHT erfüllt'}**",
        "",
    ]

    lines += [
        "## Slices",
        "",
    ]
    for axis, groups in result["slices"].items():
        lines.append(f"### {axis}")
        lines.append("")
        lines.append("| Slice | Folds | PICP50 | PICP95 | KI (Tag) | Regret Ø |")
        lines.append("|---|---|---|---|---|---|")
        for value, item in groups.items():
            ci = item["picp95_block_ci"]
            ci_text = f"[{_fmt(ci[0])}–{_fmt(ci[1])}]" if ci[0] is not None else "—"
            lines.append(
                f"| {value} | {item['n_folds']} | {_fmt(item['picp50'])} | "
                f"{_fmt(item['picp95'])} | {ci_text} | "
                f"{_fmt(item['regret_median_ct'])} |",
            )
        lines.append("")
    gate = result["gate_comparison"]
    lines += [
        "## Gate-Vergleich (bisher gemischtes Gate vs. Vertragskohorte)",
        "",
        f"- Folds mit Empfehlung: {gate['n_decisions']} — davon nach bisher "
        f"gemischtem Gate freigegeben: {gate['legacy_calibrated']} (n="
        f"{gate['legacy_gate_n']}), nach Vertragskohorten-Gate: "
        f"{gate['new_calibrated']}.",
        f"- Abweichungen alt≠neu: {gate['divergences']} (Althistorie darf eine "
        "neue Kohorte nicht rückwirkend freigeben).",
        "",
        "## Grenzen",
        "",
        f"- {result['limits']}",
        "",
    ]
    md_path = out_dir / "report.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path
