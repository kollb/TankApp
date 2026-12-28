"""M3 first increment: robust daily structure + stable AR(2) residual follow-up.

Residual day blocks provide explicitly *uncalibrated* bootstrap intervals.
These are not ACI, not live probabilities, and never an automatic release gate.
"""

import dataclasses
import datetime as dt
import hashlib
import json
import math
import warnings

import numpy as np
import pandas as pd

from .config import Config
from .data import PriceSeries
from .holidays import holiday_flags
from .regimes import (
    REGIME_ALIGN_MIN_DAYS,
    REGIME_ALIGN_PROOF_SHARE,
    REGIME_ALIGN_WINDOW_DAYS,
    REGIME_STEP_MAX_DAYS,
    REGIME_STABLE_DAYS,
    REGIME_STABLE_RANGE_EUR,
    align_regime_levels,
    align_training,
    regime_breaks_utc,
)
from .storage import json_safe

QUANTILES = (0.025, 0.10, 0.50, 0.90, 0.975)
Q_COLUMNS = ("q025", "q10", "q50", "q90", "q975")
# A10 (0.31.0): Fenster am Ende des Trainings, auf dem die inversen
# MASE-Gewichte des Ensembles bestimmt werden (Konzept §3.2 M3).
VALIDATION_WINDOW_DAYS = 14
# Schema 2 (Konzept §3.2): X trägt zusätzlich zum Kalender-Satz (12 Spalten)
# den gepoolten Feiertags-Dummy und die Zeit seit dem letzten Preissprung.
# beta wächst damit von 12 auf 13 Spalten (Feiertag läuft als eigener,
# gepoolt geschätzter Koeffizient nebenher); alte Artefakte werden neu gefittet.
SCHEMA_VERSION = 3

# A1 (0.90.0): Modellstand-Identität. ``model_version`` benennt das
# Artefakt-/Modellformat (Schema-Generation), ``model_id`` ist die
# deterministische Inhalts-ID eines Fits — ohne Wall-Clock, ohne
# ``trained_at``. Beides ist reine Provenienz für Historie und Alt/Neu-
# Vergleich; die einzige Kohorten-Identität für Gate und Kalibrierung
# bleibt ``app.gate_context.model_contract_id``.
MODEL_VERSION = f"harmonic_ar2-schema{SCHEMA_VERSION}"

# Felder, die in die Fit-ID einfließen. Enthalten sind der Fit-Inhalt
# selbst (Parameter, Residuen, Profile), das Trainingsfenster
# (``training_start``/``training_end_exclusive``/``last_observation``) und
# die gelernten Holiday-/Sprung-Felder — was sich darin unterscheidet,
# bekommt eine eigene ID. Bewusst draußen: ``trained_at``/Wall-Clock und
# ``model_version`` (Anzeige), die nach dem Fit veränderbaren
# Kalibrier-Felder ``calibration``/``calibrated``/``decision_ready``
# (das Modell bleibt bis zum Refit dieselbe Fit-ID) sowie die reinen
# Diagnosen und das konstante Methoden-Label (``training_days``,
# ``training_points``, ``status_known_fraction``, ``law_rise_outside_noon``,
# ``pre_law_points_excluded``, ``ar_shrink_events``, ``ar_state_reset``,
# ``ar_detail``, ``mase_scale_detail``, ``interval_method``).
MODEL_ID_FIELDS = (
    "schema_version",
    "model",
    "identity",
    "origin",
    "config",
    "training_start",
    "training_end_exclusive",
    "last_observation",
    "beta",
    "holiday_beta",
    "holiday_subdiv",
    "holiday_source",
    "holiday_pool_days",
    "ar_phi",
    "ar_state",
    "residual_blocks",
    "profile_level",
    "profile_phi",
    "profile_state",
    "profile_blocks",
    "ensemble",
    "naive_profile",
    "mase_scale",
    "market_drift",
    "jump_age_hours",
    "jump_age_cap_hours",
    "jump_threshold_eur",
    "law_floor",
    "law_floor_active",
)

# Sprung-Hazard-Feature: Preissprung = |Δp| ≥ 1 ct zwischen zwei beobachteten
# Punkten (dieselbe Zählschwelle wie die 12-Uhr-Regel). Die Zeit seit dem
# letzten Sprung ist auf 168 h gekappt: „länger als 7 Tage (oder im Blickfeld
# unbekannt)“ ist ein Zustand, kein weiter laufender Zähler.
JUMP_THRESHOLD_EUR = 0.01
JUMP_AGE_CAP_HOURS = 168.0

# P1 (Mehr-Tages-Marktdrift): robuster, gedämpfter Tagesdrift aus den Tages-
# Medianen der letzten abgeschlossenen Kalendertage. Ein Tag gilt nur als
# abgeschlossen, wenn er vor dem lokalen Kalendertag des Cutoffs liegt —
# damit ist die Schätzung point-in-time (Backtests verwenden nur Daten vor
# ihrem Entscheidungszeitpunkt).
MARKET_DRIFT_WINDOW_DAYS = 5
MARKET_DRIFT_MIN_DAYS = 3
MARKET_DRIFT_CAP_EUR_PER_DAY = 0.03
MARKET_DRIFT_DAMPING = 0.5
# Plausibilitätsgrenze der Niveau-Lücke (Ausreißer-Schutz, kein Trend).
MARKET_LEVEL_GAP_CAP_EUR = 0.10
# Rauschschwelle: Steigungen/Lücken darunter (< 1 ct je Tag) sind Tagesrauschen
# der Medianen und bleiben wirkungslos — kein Drift aus Zufall.
MARKET_DRIFT_NOISE_FLOOR_EUR = 0.01


def market_drift(price: pd.Series, origin: pd.Timestamp, cfg: Config) -> dict:
    """Gedämpfter Mehr-Tages-Drift in €/L pro Tag (Theil-Sen über Tages-Mediane).

    Theil-Sen (Median aller paarweisen Steigungen) ist gegen einzelne
    Ausreißertage robust. Die Steigung wird auf ±``MARKET_DRIFT_CAP_EUR_PER_DAY``
    gedeckelt und mit ``MARKET_DRIFT_DAMPING`` gedämpft, damit ein Tagessprung
    nicht ungebremst in die Zukunft fortgeschrieben wird. Unter
    ``MARKET_DRIFT_MIN_DAYS`` abgeschlossenen Tagen gilt null (ehrlich: keine
    Trendaussage).
    """
    tz = cfg.timezone
    origin_day = origin.tz_convert(tz).normalize()
    observed = price.dropna()
    if observed.empty:
        return _drift_result(0.0, None, 0, "no_history")
    local_days = observed.index.tz_convert(tz).normalize()
    completed = local_days < origin_day
    if not completed.any():
        return _drift_result(0.0, None, 0, "no_completed_day")
    daily = (
        pd.Series(observed.to_numpy()[completed], index=local_days[completed])
        .groupby(level=0)
        .median()
        .iloc[-MARKET_DRIFT_WINDOW_DAYS:]
    )
    n_days = int(len(daily))
    if n_days < MARKET_DRIFT_MIN_DAYS:
        return _drift_result(0.0, None, n_days, "insufficient_days")
    x = np.arange(n_days, dtype=float)
    y = daily.to_numpy(dtype=float)
    slopes = [
        (y[j] - y[i]) / (x[j] - x[i])
        for i in range(n_days)
        for j in range(i + 1, n_days)
    ]
    raw = float(np.median(slopes))
    if abs(raw) < MARKET_DRIFT_NOISE_FLOOR_EUR:
        return _drift_result(0.0, raw, n_days, "below_noise_floor")
    return _drift_result(
        MARKET_DRIFT_DAMPING
        * float(
            np.clip(raw, -MARKET_DRIFT_CAP_EUR_PER_DAY, MARKET_DRIFT_CAP_EUR_PER_DAY)
        ),
        raw,
        n_days,
        "theil_sen",
    )


def level_gap(
    residual: np.ndarray,
    index: pd.DatetimeIndex,
    origin: pd.Timestamp,
    cfg: Config,
    *,
    local_days: pd.DatetimeIndex | None = None,
) -> dict:
    """Niveau-Lücke: Median der In-Sample-Residuen des letzten abgeschlossenen Tages.

    Die Struktur lernt den Mittelwert des Trainingsfensters. Liegt der letzte
    vollständige Tag darüber oder darunter, bleibt die Prognose für Folgetage
    um genau diese Differenz hinter dem Niveau zurück. Die Lücke wird wie der
    Drift gedeckelt und gedämpft und nur für Segmente nach dem Cutoff addiert.
    """
    tz = cfg.timezone
    origin_day = origin.tz_convert(tz).normalize()
    days = local_days if local_days is not None else index.tz_convert(tz).normalize()
    mask = np.asarray(days == origin_day - pd.Timedelta(days=1)) & np.isfinite(residual)
    if not mask.any():
        return {"eur": 0.0, "raw_eur": None, "n": 0}
    raw = float(np.median(np.asarray(residual, dtype=float)[mask]))
    if abs(raw) < MARKET_DRIFT_NOISE_FLOOR_EUR:
        return {"eur": 0.0, "raw_eur": round(raw, 6), "n": int(mask.sum())}
    return {
        # Ungedämpft, nur gedeckelt: Die Lücke ist eine Messung des Niveaus
        # (wo steht der Markt gestern), die Dämpfung gilt dem Trend (Drift).
        "eur": round(
            float(np.clip(raw, -MARKET_LEVEL_GAP_CAP_EUR, MARKET_LEVEL_GAP_CAP_EUR)), 6
        ),
        "raw_eur": round(raw, 6),
        "n": int(mask.sum()),
    }


# ---------------------------------------------------------------------------
# Phase 2: Entkopplung von Tagesform g(s) und adaptivem Niveau ΔL_t
# ---------------------------------------------------------------------------
# Der strukturelle Niveauversatz entstand, weil die frühere ``level_gap()`` das
# Niveau als **Tagesgröße** behandelte: Median der In-Sample-Residuen des
# letzten *abgeschlossenen* Tages, wirksam erst ab ``steps > 0`` (also nie im
# laufenden Mittagssegment) und mit voller Rückkehr am nächsten Morgen. Damit
# brauchte jeder Marktsprung einen vollen Tag Verzug — 4–6 ct/L Fehler, genau
# in den Stunden, in denen der Sprung schon sichtbar war.
#
# Die Zerlegung ist jetzt sauber getrennt:
#   * **Tagesform g(s)** — 42-Tage-Slot-Profil (Wochentag/Stunde/Feiertag),
#     unverändert in ``_profile_level``/``features``.
#   * **Niveau ΔL_t** — kausaler, robuster Zustand aus den profilbereinigten
#     Residuen rτ = yτ − g(sτ) der letzten 72 h (Huber-gedämpftes EWMA mit
#     Zeitlücken-Gewicht). Er wirkt **sofort ab ``steps >= 0``** auf den
#     Punktpfad und klingt mit dem Alter der letzten Beobachtung sanft gegen 0
#     ab (``age_based_decay``) — ein veraltetes Niveau ist kein Niveau.
#   * **Restprozess eτ = rτ − ΔL_τ** — nur darauf wird AR(2) gefittet und nur
#     daraus zieht der Tagesblock-Bootstrap. Historische Niveau-Drifts kommen
#     damit nicht ein zweites Mal auf den bereits niveau-korrigierten Pfad.
ADAPTIVE_LEVEL_WINDOW_HOURS = 72.0
# Halbwertszeit des EWMA-Zustands in Minuten: Ein 5-Minuten-Tick wiegt 7,4 %,
# ein 3-h-Nachtspalt 94 %. Der Zustand folgt einem Marktsprung damit in
# ∼3 h zu ∼95 %, springt aber nicht auf einen einzelnen Tick — genau der
# Unterschied zwischen „Niveau folgt dem Markt“ und „Niveau folgt dem Rauschen“.
ADAPTIVE_LEVEL_HALF_LIFE_MINUTES = 45.0
# Altersabhängiger Decay: Niveau einer 3 h alten Beobachtung wiegt halb, nach
# 12 h sind es 6 % — dann trägt die Tagesform allein.
ADAPTIVE_LEVEL_AGE_HALF_LIFE_MINUTES = 180.0
# Startfenster für den Seed des Zustands (robuster gewichteter Median), damit
# ein einzelner Ausreißer am Reihenanfang nicht das Niveau setzt.
ADAPTIVE_LEVEL_SEED_HOURS = 3.0
# Plausibilitätsgrenze des Niveau-Zustands. Bewusst *nicht* die 10-ct-Grenze
# der früheren Tages-Lücke (``MARKET_LEVEL_GAP_CAP_EUR``): Die Lücke maß den
# Abstand zum gestrigen Tagesmedian (ein Tag → 10 ct ist schon Extrem), der
# adaptive Zustand misst den Abstand zum **42-Tage-Mittelprofil** g(s). Ein
# Markt kann sich über sechs Wochen um 20–30 ct bewegen, ohne dass daran
# etwas unplausibel wäre — die Grenze ist ein Artefakt-Schutz, keine
# Modellannahme über Tagesbewegungen (dafür gilt der Drift-Deckel).
ADAPTIVE_LEVEL_CAP_EUR = 0.30
# Zaun für den Tagesniveau-Baustein der Bootstrap-Pfade: Ein *Tages*niveau
# springt plausibel in dieser Größenordnung. Ein Unterschied zwischen zwei
# Marktregimen über sechs Wochen gehört in das (deterministische) Niveau,
# nicht in die gezogene Tagesstreuung — sonst erklärt die Verteilung eine
# Regimefrage zur Tagesunsicherheit. Der Wert ist derselbe untere Zaun, den
# ``_sanitize_residual_blocks`` für die Tagesblöcke verwendet (9 ct), damit
# Niveau- und Residuenbaustein dieselbe Plausibilitätsgrenze haben und die
# 95-%-Quantile zusammen im Produktrahmen bleiben (≤ 15 ct über dem Median).
ADAPTIVE_LEVEL_OFFSET_FENCE_EUR = 0.09
# Stufenbereinigung der Tagesniveau-Offsets (0.92.0): Ein Niveaubruch (Steuer-
# schritt, Rohölsturz) ist keine Tagesstreuung. Der Zaun allein begrenzte ihn
# nur auf 9 ct; solange die Tage **vor** dem Bruch noch die Mehrheit der
# Ziehgewichte stellten, hob das den veröffentlichten Median tagelang um
# 8–9 ct über den (richtigen) Punktpfad — die Überschätzung am Abend nach
# einem Preisrutsch. Eine Stufe zählt, wenn die Mediane der drei Tage davor
# und danach um mehr als 5 ct auseinanderliegen (dieselbe Schwelle wie die
# „letzte drei Tage“-Regel in ``_weighted_level_center``). Reihen ohne Stufe
# bleiben bitgleich.
#
# Ein **wanderndes** Niveau ist keine Stufe: Dort liegen Dreitages-Mediane
# ebenfalls oft über 5 ct auseinander, aber die Bewegung ist die echte
# Tagesunsicherheit und gehört ins Band. Eine Stufe muss deshalb zusätzlich
# (a) ein Vielfaches der gewöhnlichen Tag-zu-Tag-Änderung dieser Reihe sein
# und (b) zum größten Teil binnen zwei Tagen entstehen.
#
# B56 (0.92.5): Eine **mehrtägige Weitergabe** an einer deklarierten
# Steuerkante (Rampe statt Sprung) erfüllte (b) nie — der gemessene Anker
# (Punktpfad) trug den neuen Stand schon, die gezogenen Tagesoffsets
# zählten denselben Bruch ein zweites Mal (angekündigte Teil-Weitergabe
# wird auf Preisebene bewusst nicht angeglichen, A14). Der Rampen-Zweig
# (``_calendar_ramp_levels``) gleicht deshalb **nur an deklarierten
# Kanten** (``Config.regimes`` mit Kalendertagen aus dem Fit) und nur mit
# dem dort gemessenen Schritt an — eine Rampe ohne Kante bleibt, wie
# bisher, ehrliche Wanderungsunsicherheit im Band (A11-Kopplung und
# Wanderungsfälle bleiben bitgleich).
#
# Die Methodenbezeichnung bleibt bewusst ``step_adjusted``: Sie ist Teil
# der Gate-Kohortenkennung (``model_contract_id``) und der Replay-
# Fallauswahl. Ein Wechsel der Kennung machte gespeicherte Fälle einer
# anderen Verteilung unsichtbar *und* bräche den gepaarten Vorher/Nachher-
# Nachweis (``--pair`` verlangt dieselbe Kohorte in beiden Bäumen). Die
# Invalidierung alter Ergebnisse trägt stattdessen der Backtest-Cache
# (Schema 13, ``app/backtest_cache.py``) und die Code-Hashes im Replay-
# Schlüssel (``plan_key``) — dort ändert sich mit dem Baum ohnehin alles.
LEVEL_STEP_THRESHOLD_EUR = 0.05
LEVEL_STEP_NOISE_MULTIPLE = 5.0
LEVEL_STEP_SUDDEN_SHARE = 0.7
LEVEL_STEP_WINDOW_DAYS = 3
LEVEL_STEP_MAX = 4
LEVEL_OFFSETS_METHOD = "step_adjusted"
# Mittagssprung-Schutz: 12:00–13:30 Uhr ist der volatile Peak. Ein einzelner
# Tick zählt dort nur mit 35 % — eine echte, anhaltende Niveauanhebung lernt
# der Zustand in den Stunden danach trotzdem, eine steile 12-Uhr-Spitze wird
# nicht als dauerhafter Niveauwechsel in den Abend fortgeschrieben.
ADAPTIVE_LEVEL_NOON_START_MINUTE = 12 * 60
ADAPTIVE_LEVEL_NOON_END_MINUTE = 13 * 60 + 30
ADAPTIVE_LEVEL_NOON_WEIGHT = 0.35
ADAPTIVE_LEVEL_HUBER_K = 1.345
ADAPTIVE_LEVEL_TRIM_SIGMA = 2.0
ADAPTIVE_LEVEL_MIN_OBSERVATIONS = 6
ADAPTIVE_LEVEL_SCALE_FLOOR_EUR = 0.002
ADAPTIVE_LEVEL_SCALE_MAX_EUR = 0.05
# Robuste Skala der **Dämpfung** (Huber/Trim), bewusst mit Boden 3 ct/L: Ein
# datengetriebenes MAD der Residuen kollabiert genau dann, wenn das Niveau die
# Störung *ist* (72 h Fenster, davon 1,5 h verschoben ⇒ MAD ≈ 0) — die
# Dämpfung würde das Signal wegdefinieren. 3 ct/L ist die Größenordnung, in
# der Tankstellenpreise tatsächlich springen (ganze Cent).
ADAPTIVE_LEVEL_HUBER_SCALE_EUR = 0.03
# Feinschliff Phase 2: Unsicherheit der Niveau-*Drift*. Der adaptive Anker
# misst das Niveau am Cutoff („wo steht der Markt gerade“); wie weit es in den
# nächsten Stunden weiterwandert, ist eine **Verteilung**, kein Punkt. Ohne
# diesen Baustein fehlt genau diese Unsicherheit in den Bootstrap-Pfaden: Im
# 28-Tage-Holdout (Frankfurt/E10) sank PICP95 bei +6 h von 64,10 % auf
# 61,54 %, weil ``sharpness95`` von 16,54 auf 16,12 ct/L schrumpfte — die
# niveau-bereinigten Residuen tragen die Anker-Drift nicht mehr mit.
#
# Die Streuung wird robust aus den historischen Niveau-Änderungen über sechs
# Stunden geschätzt (MAD der Differenzen ΔL_τ − ΔL_{τ−6h}, normal-äquivalent
# skaliert) und auf ``[0,4; 2,5] ct/L`` gekappt:
#   * Untergrenze 0,4 ct/L — ganz ohne Drift wäre die Hülle bei +6 h
#     systematisch zu schmal; ein ruhiger Markt ist nicht „driftfrei“.
#   * Obergrenze 2,5 ct/L — ein Sechs-Stunden-Fenster mit einem Regimewechsel
#     oder einem Datenausreißer soll die 95-%-Hülle nicht aufblähen; die
#     Differenz der beiden Halbtage mittelt solche Kanten bereits heraus.
# Der Anstieg beginnt erst **nach** einer Stunde
# (``sqrt(max(0, h − 1) / 5)``): Bei +1 h bleibt die bislang abgenommene
# Schärfe bitgleich, bei +6 h erreicht die Zusatzstreuung σ̂_ΔL.
LEVEL_DRIFT_HORIZON_HOURS = 6.0
LEVEL_DRIFT_SIGMA_MIN_EUR = 0.004
LEVEL_DRIFT_SIGMA_MAX_EUR = 0.025
# Rückfall ohne belastbare Schätzung (zu kurze Reihe, nur Nachtstunden): die
# Mitte des zulässigen Intervalls — sichtbar als ``reason`` im Artefakt.
LEVEL_DRIFT_SIGMA_DEFAULT_EUR = 0.010
LEVEL_DRIFT_MIN_PAIRS = 12
# Eigener Salz-Wert, damit die Drift-Störung **ableitbar** bleibt wie die
# gemeinsamen Tagesblöcke (``shared_day_uniforms``): gleicher Samen, gleicher
# Horizont → identische ε je Station, also derselbe Marktgleichlauf (A11).
LEVEL_DRIFT_SALT = 0x5D71
LEVEL_ANCHOR_MODES = ("adaptive", "legacy")
LEVEL_ANCHOR_DEFAULT = "adaptive"


@dataclasses.dataclass(frozen=True)
class Ablation:
    """Benannte Schalter für **gepaarte Diagnosen** — kein Produktivverhalten.

    Ein ``Ablation()``-Standard schaltet nichts ab: ``fit`` und ``predict``
    rechnen dann bitgleich zum Stand ohne diese Klasse. Die Schalter existieren
    ausschließlich für den Stations-Replay
    (``data-tools/replay_station_probability.py``), der damit denselben Fall,
    denselben Seed und dieselbe Ziehung mit genau einer geänderten Komponente
    vergleicht. Ein Ablations-Fit wird **nie** veröffentlicht: ``app/model_jobs``
    ruft ``fit``/``predict`` ohne Argument auf.

    * ``level_anchor`` — adaptiver Niveau-Anker (``True``). ``False`` entspricht
      exakt ``Config(level_anchor="legacy")``: ``fit`` berechnet den Zustand
      nicht, AR(2) und Tagesblöcke laufen auf den unbereinigten Residuen, und
      ``predict`` addiert die frühere Tages-Lücke statt des Niveaus.
    * ``level_offsets`` — gezogene Tagesniveau-Offsets der Bootstrap-Pfade
      (Median 0, wirken nie auf den Punktpfad).
    * ``block_residuals`` — gezogene Residuen-Tagesblöcke. ``False`` setzt die
      gezogene Abweichung je Zeitpunkt auf 0; Pfade tragen dann nur den
      Punktpfad (plus ggf. Offsets/Drift, falls diese aktiv sind).
    * ``adaptive_drift`` — horizontabhängige Niveau-Drift-Störung der Pfade.
    * ``drift_floor`` — Untergrenze der Drift-Streuung
      (``LEVEL_DRIFT_SIGMA_MIN_EUR``). ``False`` lässt eine gemessene MAD von 0
      als 0 stehen, statt sie auf den Boden von 0,4 ct/L zu heben.
    """

    level_anchor: bool = True
    level_offsets: bool = True
    block_residuals: bool = True
    adaptive_drift: bool = True
    drift_floor: bool = True

    def is_default(self) -> bool:
        """Sind alle Komponenten wie im Produktivpfad?"""
        return self == Ablation()

    def to_dict(self) -> dict:
        """JSON-fähige Beschreibung (Reihenfolge = Feldreihenfolge)."""
        return {
            field.name: getattr(self, field.name) for field in dataclasses.fields(self)
        }

    @classmethod
    def from_dict(cls, values: dict | None) -> "Ablation":
        """Aus ``to_dict()`` zurücklesen; unbekannte Felder sind ein Fehler."""
        if not values:
            return cls()
        known = {field.name for field in dataclasses.fields(cls)}
        unknown = set(values) - known
        if unknown:
            raise ValueError(f"Unbekannte Ablationsfelder: {sorted(unknown)}")
        return cls(**{key: bool(value) for key, value in values.items()})


#: Komponenten der unkonditionierten Pfad-Streuung, die **nicht** in den
#: Entscheidungspfad gehören (siehe ``predict_decision_paths``). Die
#: Preisbänder (``q025…q975``) behalten beide Komponenten unverändert.
DECISION_EXCLUDED_COMPONENTS = ("level_offsets", "block_residuals")

#: Der Entscheidungspfad als benannte Ablation: Tagesniveau-Offsets und
#: Residuen-Tagesblöcke aus, alles andere (Niveau-Anker, Drift-Untergrenze)
#: wie produktiv. Die horizontabhängige Drift-Störung bleibt bewusst
#: enthalten: Sie ist je Zeitpunkt median-zentriert/antithetisch und um
#: eine Größenordnung kleiner als die beiden ausgeschlossenen Bausteine —
#: sie beschreibt die Wanderung des *heute gemessenen* Niveaus, keine
#: unkonditionierte Historie fremder Tage.
DECISION_ABLATION = Ablation(level_offsets=False, block_residuals=False)


def _minutes_between(later, earlier) -> np.ndarray:
    """Zeitdifferenz in Minuten als float-Array — auflösungsunabhängig.

    ``asi8``/``.value`` tragen in pandas 3 nicht mehr garantiert Nanosekunden
    (Raster können in µs/s vorliegen); die Division durch einen ``Timedelta``
    ist von der Auflösung des Index unabhängig.
    """
    delta = later - earlier
    return np.asarray(delta / pd.Timedelta(minutes=1), dtype=float).reshape(-1)


def adaptive_level_detail(
    residual: np.ndarray,
    index: pd.DatetimeIndex,
    origin: pd.Timestamp,
    cfg: Config,
    *,
    local_index: pd.DatetimeIndex | None = None,
) -> dict:
    """Kausaler, robuster Niveau-Zustand ΔL_t aus profilbereinigten Residuen.

    ``residual`` sind die **profilbereinigten** Residuen rτ = yτ − g(sτ) auf
    dem Trainingsraster ``index`` (NaN = keine Beobachtung). Zurück kommt
    ``(detail, trace)``-förmig ein Wörterbuch: der Skalar ``eur`` (das am
    Cutoff wirksame Niveau) und ``trace`` — ΔL_τ je Rasterpunkt, also der
    Zustand **nach** jeder Beobachtung. Der AR(2)-Fit und der Block-Bootstrap
    arbeiten auf eτ = rτ − trace[τ]; nur so sind Tagesform und Niveau getrennt.

    Schätzung (alles kausal, nur Vergangenheit):

    1. **Seed** — gewichteter Median der ersten ``ADAPTIVE_LEVEL_SEED_HOURS``
       (ein Ausreißer am Reihenanfang setzt das Niveau nicht).
    2. **Update** — Huber-gedämpftes EWMA mit Zeitlücken-Gewicht
       ``α = 1 − exp(−Δt/τ)`` (τ aus der Halbwertszeit): frische Daten
       dominieren, lange Lücken entkoppeln den alten Zustand, statt ihn hart
       auf 0 zu setzen. Die Innovation wird auf ``±3σ`` getrimmt und über
       ``min(1, 1,345·σ/|d|)`` zusätzlich gedämpft (Huber).
    3. **Mittagssprung-Schutz** — Beobachtungen zwischen 12:00 und 13:30 Uhr
       Ortszeit wiegen ``ADAPTIVE_LEVEL_NOON_WEIGHT``; die 12-Uhr-Spitze wird
       nicht als dauerhafter Niveauwechsel fortgeschrieben.
    4. **Alters-Decay** — der Zustand am Cutoff wird mit
       ``0,5 ** (age_minutes / age_half_life)`` abgeklungen; ohne frische
       Beobachtung bleibt die Tagesform allein.
    5. **Rauschschwelle/Deckel** — unter 1 ct/L gilt das Niveau als Rauschen
       der Medianen (0), darüber wird es auf ``ADAPTIVE_LEVEL_CAP_EUR``
       begrenzt.

    Der Schlüssel ``trace`` ist die einzige Nicht-JSON-Größe; die Artefakte
    speichern ``{k: v for k, v in detail.items() if k != "trace"}``.
    """
    values = np.asarray(residual, dtype=float).reshape(-1)
    size = int(len(values))
    trace = np.zeros(size, dtype=float)
    local = local_index if local_index is not None else index.tz_convert(cfg.timezone)
    detail = {
        "eur": 0.0,
        "raw_eur": None,
        "n": 0,
        "age_minutes": None,
        "freshness": 1.0,
        "scale_eur": None,
        "huber_scale_eur": ADAPTIVE_LEVEL_HUBER_SCALE_EUR,
        "capped": False,
        "reason": "no_observations",
        "applied": True,
        "method": "robust_causal_ewma",
        "window_hours": ADAPTIVE_LEVEL_WINDOW_HOURS,
        "half_life_minutes": ADAPTIVE_LEVEL_HALF_LIFE_MINUTES,
        "age_half_life_minutes": ADAPTIVE_LEVEL_AGE_HALF_LIFE_MINUTES,
        "noon_weight": ADAPTIVE_LEVEL_NOON_WEIGHT,
        "cap_eur": ADAPTIVE_LEVEL_CAP_EUR,
        "trace": trace,
    }
    if (
        size == 0
        or not np.isfinite(values).any()
        or len(index) != size
        or len(local) != size
    ):
        return detail
    from .selection import weighted_median

    finite = np.isfinite(values)
    if int(finite.sum()) < ADAPTIVE_LEVEL_MIN_OBSERVATIONS:
        detail["reason"] = "too_few_points"
        detail["n"] = int(finite.sum())
        return detail

    minutes = _minutes_between(index, index[0])
    horizon_minutes = _minutes_between(origin, index)
    hour_minute = np.asarray(local.hour, dtype=float) * 60.0 + np.asarray(
        local.minute, dtype=float
    )
    noon = (hour_minute >= ADAPTIVE_LEVEL_NOON_START_MINUTE) & (
        hour_minute < ADAPTIVE_LEVEL_NOON_END_MINUTE
    )
    noon_weight = np.where(noon, ADAPTIVE_LEVEL_NOON_WEIGHT, 1.0)

    recent = finite & (horizon_minutes <= ADAPTIVE_LEVEL_WINDOW_HOURS * 60.0)
    pool = recent if int(recent.sum()) >= ADAPTIVE_LEVEL_MIN_OBSERVATIONS else finite
    # Rauschskala aus Tick-Differenzen (diagnostisch) — robust über den Median
    # der absoluten Nachbar-Differenzen, nur über direkte Raster-Nachbarn.
    pool_positions = np.flatnonzero(pool)
    noise = 0.0
    if len(pool_positions) > 1:
        deltas = values[pool_positions[1:]] - values[pool_positions[:-1]]
        gaps = minutes[pool_positions[1:]] - minutes[pool_positions[:-1]]
        adjacent = gaps <= max(3.0 * cfg.step_minutes, 15.0)
        if int(adjacent.sum()) >= ADAPTIVE_LEVEL_MIN_OBSERVATIONS:
            # Var(Δ) = 2σ² ⇒ σ = 1,4826·MAD(Δ)/√2
            noise = 1.4826 * float(np.median(np.abs(deltas[adjacent]))) / math.sqrt(2.0)
    noise = float(
        np.clip(noise, ADAPTIVE_LEVEL_SCALE_FLOOR_EUR, ADAPTIVE_LEVEL_SCALE_MAX_EUR)
    )
    # Gedämpft wird gegen die *Markt*-Skala, nicht gegen das Restrauschen.
    scale = max(noise, ADAPTIVE_LEVEL_HUBER_SCALE_EUR)

    first = int(np.flatnonzero(finite)[0])
    seed_end = float(minutes[first] + ADAPTIVE_LEVEL_SEED_HOURS * 60.0)
    seed = finite & (minutes <= seed_end)
    state = weighted_median(values[seed], noon_weight[seed])
    if not np.isfinite(state):
        state = float(values[first])

    tau = ADAPTIVE_LEVEL_HALF_LIFE_MINUTES / math.log(2.0)
    last_minute: float | None = None
    for position in np.flatnonzero(finite):
        position = int(position)
        minute = float(minutes[position])
        if last_minute is not None and minute > seed_end:
            gap = max(minute - last_minute, float(cfg.step_minutes))
            alpha = 1.0 - math.exp(-gap / tau)
            innovation = float(
                np.clip(
                    values[position] - state,
                    -ADAPTIVE_LEVEL_TRIM_SIGMA * scale,
                    ADAPTIVE_LEVEL_TRIM_SIGMA * scale,
                )
            )
            huber = (
                1.0
                if innovation == 0.0
                else min(1.0, ADAPTIVE_LEVEL_HUBER_K * scale / abs(innovation))
            )
            state += alpha * float(noon_weight[position]) * huber * innovation
        trace[position] = state
        last_minute = minute

    last = int(np.flatnonzero(finite)[-1])
    age_minutes = float(max(0.0, horizon_minutes[last]))
    freshness = 0.5 ** (age_minutes / ADAPTIVE_LEVEL_AGE_HALF_LIFE_MINUTES)
    raw = float(state) * float(freshness)
    capped = abs(raw) > ADAPTIVE_LEVEL_CAP_EUR
    if abs(raw) < MARKET_DRIFT_NOISE_FLOOR_EUR:
        eur = 0.0
        reason = "below_noise_floor"
    else:
        eur = float(np.clip(raw, -ADAPTIVE_LEVEL_CAP_EUR, ADAPTIVE_LEVEL_CAP_EUR))
        reason = None
    detail.update(
        {
            "eur": round(eur, 6),
            "raw_eur": round(raw, 6),
            "n": int(recent.sum()),
            "age_minutes": round(age_minutes, 1),
            "freshness": round(float(freshness), 4),
            "scale_eur": round(noise, 6),
            "huber_scale_eur": round(scale, 6),
            "capped": bool(capped),
            "reason": reason,
        }
    )
    return detail


# Gleitendes Fenster des 12-Uhr-Monitors (``app/regime_monitor.py``).
LAW_RISE_WINDOW_DAYS = 14


def law_rise_profile(local_days, irregular, observed) -> dict:
    """Verletzungen der 12-Uhr-Regel je **Tag** im gleitenden 14-Tage-Fenster.

    ``days_observed`` zählt Kalendertage mit mindestens einem prüfbaren
    Beobachtungspaar, ``days_with_rise`` davon die mit mindestens einem Anstieg
    außerhalb 12:00. Erst die Quote sagt, ob ein Muster vorliegt: zehn
    Anstiege an einem Tag sind ein Datenfehler, einer an zehn Tagen nicht.
    """
    days = pd.DatetimeIndex(local_days)
    irregular = np.asarray(irregular, dtype=bool)
    observed = np.asarray(observed, dtype=bool)
    if not len(days):
        seen = hit = 0
        rises = 0
    else:
        recent = np.asarray(
            days > days[-1] - pd.DateOffset(days=LAW_RISE_WINDOW_DAYS), dtype=bool
        )
        seen = int(days[recent & observed].nunique())
        hit = int(days[recent & irregular].nunique())
        rises = int((recent & irregular).sum())
    return {
        "window_days": LAW_RISE_WINDOW_DAYS,
        "days_observed": seen,
        "days_with_rise": hit,
        "rises": rises,
        "rate": round(hit / seen, 4) if seen else None,
    }


def _remove_level_steps(levels: np.ndarray) -> np.ndarray:
    """Tagesniveaus auf das Niveau **nach** jedem Bruch umrechnen.

    Gesucht wird wiederholt die größte Stufe (Median der drei Tage danach
    minus Median der drei Tage davor); liegt sie über
    ``LEVEL_STEP_THRESHOLD_EUR`` **und** hebt sie sich als plötzliche Bewegung
    vom üblichen Wandern der Reihe ab, werden alle älteren Tage um sie
    verschoben.
    Die gewöhnliche Tag-zu-Tag-Streuung bleibt auf beiden Seiten erhalten.
    Ein Bruch, der jünger als drei Tage ist, bleibt unverändert — er ist noch
    nicht von einem Ausreißer zu unterscheiden, und das Zentrum liegt dann
    ohnehin bei den alten Tagen.
    """
    out = np.array(levels, dtype=float, copy=True)
    width = LEVEL_STEP_WINDOW_DAYS
    if len(out) < 2 * width:
        return out
    # Median der absoluten Tagesänderungen: robust gegen die Stufen selbst.
    noise = float(np.median(np.abs(np.diff(out))))
    threshold = max(LEVEL_STEP_THRESHOLD_EUR, LEVEL_STEP_NOISE_MULTIPLE * noise)
    for _ in range(LEVEL_STEP_MAX):
        steps = np.array(
            [
                np.median(out[cut : cut + width]) - np.median(out[cut - width : cut])
                for cut in range(width, len(out) - width + 1)
            ]
        )
        size = np.abs(steps)
        largest = float(size.max())
        if not largest > threshold:
            break
        # Eine harte Kante erreicht ihr Maximum an mehreren Schnitten; der
        # Schnitt mit dem größten direkten Tagessprung ist die Kante.
        candidates = np.flatnonzero(size >= largest - 0.01) + width
        cut = int(max(candidates, key=lambda day: abs(out[day] - out[day - 1])))
        sudden = max(
            abs(out[cut] - out[cut - 1]),
            abs(out[cut + 1] - out[cut - 1]),
            abs(out[cut] - out[cut - 2]),
        )
        if sudden < LEVEL_STEP_SUDDEN_SHARE * largest:
            break
        out[:cut] += steps[cut - width]
    return out


def _ramp_settled_start(
    levels: np.ndarray, after_idx: list[int], before_med: float, announced_eur: float
) -> int | None:
    """Erster Tag, ab dem der Schritt an einer Kante steht (Rampe, B56).

    Spiegel von ``engine.regimes._settled_since`` auf Tagesniveaus: drei
    aufeinanderfolgende verfügbare Tage, deren Schritte um höchstens
    ``REGIME_STABLE_RANGE_EUR`` auseinanderliegen und deren Median — bei
    genanntem Betrag — mindestens ``REGIME_ALIGN_PROOF_SHARE`` des
    angekündigten Schritts zeigt. ``None``, solange der Schritt läuft.
    """
    for pos in range(len(after_idx) - REGIME_STABLE_DAYS + 1):
        run_idx = after_idx[pos : pos + REGIME_STABLE_DAYS]
        run = levels[run_idx]
        visible = (
            announced_eur == 0
            or float(np.median(run) - before_med) / announced_eur
            >= REGIME_ALIGN_PROOF_SHARE
        )
        if visible and float(run.max() - run.min()) <= REGIME_STABLE_RANGE_EUR + 1e-9:
            return int(run_idx[0])
    return None


def _calendar_ramp_levels(
    day_level: np.ndarray,
    day_dates,
    cfg: Config | None,
    fuel: str | None,
) -> np.ndarray:
    """Tagesniveaus an deklarierten Steuerkanten rampenbereinigt (B56).

    Eine mehrtägig weitergegebene Steuer (Rampe) steht in den
    Tagesniveaus, obwohl der gemessene Anker den neuen Stand längst
    trägt: Ohne diesen Zweig zählten die gezogenen Offsets denselben
    Bruch ein zweites Mal. Angeglichen wird **nur an deklarierten
    Kanten** (``cfg.regimes``, Steuerkanten dieser Sorte) und nur um den
    **gemessenen** Schritt — dieselbe Messlogik wie
    ``engine.regimes.align_regime_levels`` (Fenster, Stillstand, Frist),
    auf Tagesniveaus statt auf Stundenmedianen:

    * Tage **vor** der Kante werden um den gemessenen Schritt auf das
      neue Niveau gehoben (ihre Tagesschwankung bleibt erhalten),
    * Rampentage von der Kante bis zum stehenden Schritt fallen auf das
      neue Niveau (``before_med + step``) — wie die rampenweise
      Angleichung auf Preisebene, nur ist das Tagesniveau selbst die
      Größe, die hier angeglichen wird,
    * der Kantentag gehört zur Rampe (er trägt oft beide Niveaus).

    Grenzen, bewusst wie auf Preisebene: Braucht es weniger als
    ``REGIME_ALIGN_MIN_DAYS`` volle Tage vor oder nach der Kante, bleibt
    alles unverändert (die Kante ist zu jung, um sie von einem
    Ausreißer zu trennen). Ein Schritt gegen die Ankündigung (falsches
    Vorzeichen) und ein Betrag unter ``LEVEL_STEP_THRESHOLD_EUR`` werden
    nicht angeglichen. Steht der Schritt binnen eines Tages nach der
    Kante, ist das ein harter Sprung: Der generische
    ``_remove_level_steps``-Pfad behandelt ihn bitgleich wie bisher,
    dieser Zweig greift erst ab zwei Rampentagen.

    Ohne ``day_dates`` (reine Einheitenaufrufe) oder ohne deklarierte
    Kante ist die Rückgabe bitgleich zur Eingabe — wandernde Niveaus
    ohne Kalenderbezug bleiben die ehrliche Tagesunsicherheit, die
    dieser Baustein abbilden soll. Bereits angeglichene (``in_force``,
    ``proof=status``) Reihen zeigen keinen Schritt mehr und bleiben
    ebenfalls unverändert.
    """
    out = np.array(day_level, dtype=float, copy=True)
    if cfg is None or day_dates is None or not getattr(cfg, "regimes", ()):
        return out
    dates = [str(day)[:10] for day in day_dates]
    if len(dates) != len(out):
        return out
    positions = {date: idx for idx, date in enumerate(dates)}
    breaks = [
        item
        for item in regime_breaks_utc(cfg, fuel)
        if str(item.get("kind") or "tax_step").strip().lower() == "tax_step"
    ]
    if not breaks:
        return out
    timezone = getattr(cfg, "timezone", "Europe/Berlin")
    newer = len(out)
    # Neueste Kante zuerst (wie align_regime_levels): Der Schritt der
    # älteren Kante wird gegen das bereits angeglichene Niveau gemessen,
    # und ihr Nachfenster endet an der jüngeren Kante.
    for item in sorted(breaks, key=lambda entry: entry["at"], reverse=True):
        edge_idx = positions.get(str(item["at"].tz_convert(timezone).date()))
        if edge_idx is None:
            continue
        seg_end = min(newer, len(out))
        newer = edge_idx
        before_idx = [
            day
            for day in range(max(0, edge_idx - 3), edge_idx)
            if np.isfinite(out[day])
        ]
        if len(before_idx) < REGIME_ALIGN_MIN_DAYS:
            continue
        before_med = float(np.median(out[before_idx]))
        first = edge_idx + 1
        limit = first + REGIME_STEP_MAX_DAYS
        after_idx = [
            day for day in range(first, min(seg_end, limit)) if np.isfinite(out[day])
        ]
        if len(after_idx) < REGIME_ALIGN_MIN_DAYS:
            continue
        announced = float(item.get("announced_value") or 0.0) / 100.0
        settled = _ramp_settled_start(out, after_idx, before_med, announced)
        if settled is not None:
            start = settled
        elif seg_end >= limit:
            start = limit - REGIME_ALIGN_WINDOW_DAYS
        else:
            start = seg_end - REGIME_STABLE_DAYS
        start = max(first, start)
        stop = min(start + REGIME_ALIGN_WINDOW_DAYS, seg_end)
        after_sel = [day for day in after_idx if start <= day < stop]
        if len(after_sel) < REGIME_ALIGN_MIN_DAYS:
            continue
        step = float(np.median(out[after_sel]) - before_med)
        if abs(step) <= LEVEL_STEP_THRESHOLD_EUR:
            continue
        if announced != 0.0 and np.sign(step) != np.sign(announced):
            continue
        if start - edge_idx < 2:
            # Harter Sprung binnen eines Tages: der generische Pfad
            # (_remove_level_steps) rechnet ihn wie bisher.
            continue
        out[:edge_idx] += step
        for day in range(edge_idx, start):
            if np.isfinite(out[day]):
                out[day] = before_med + step
    return out


def _daily_level_offsets(
    trace: np.ndarray,
    day_codes: np.ndarray,
    cfg: Config | None = None,
    *,
    day_dates=None,
    fuel: str | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Tagesniveau und zentrierte Niveau-Offsets je Trainingstag.

    ``trace`` ist der kausale Niveau-Zustand ΔL_τ, ``day_codes`` die
    chronologischen Tagesschlüssel (0 = ältester Tag). Zurück kommen

    * ``day_level[d]`` — Median des Niveau-Zustands am Tag ``d`` (NaN ohne
      Beobachtung). Damit werden die Tagesblöcke **tagesweise** bereinigt:
      ``r_τ − day_level[Tag(τ)]``. Der Tag bringt so keine Niveau-Differenz
      zum heutigen Stand mehr mit.
    * ``offsets[d]`` — ``day_level[d] − day_level[heute]``, zentriert um den
      **ziehungsgewichteten** Median der Tagesniveaus (dieselben
      Exponentialgewichte wie die Tagesblöcke, mit derselben Regel für einen
      frischen Regimewechsel wie ``_sanitize_residual_blocks``) und an
      fehlenden Tagen 0. Niveaubrüche sind vorher herausgerechnet
      (``_remove_level_steps`` für harte Sprünge,
      ``_calendar_ramp_levels`` für mehrtägige Weitergaben an deklarierten
      Steuerkanten, B56 — nur mit ``day_dates`` aus dem Fit wirksam).
      Das ist die ehrliche *Unsicherheit* über das
      Tagesniveau: Streuung wie die historische Streuung der Tagesniveaus,
      Median 0 **unter der Ziehung** — sie verschiebt also keinen Punktpfad,
      sondern nur die Verteilung.

    Die Zentrierung ist nicht kosmetisch: Ein ungewichteter Tagesmedian ist
    bei einem Regimewechsel *nicht* der Median der gezogenen Tage (die
    Ziehung bevorzugt die jüngeren). Genau daran verschob sich der
    Pfad-Median um den vollen Niveauunterschied — der Punkt war richtig, die
    veröffentlichten Quantile lagen 30 ct darunter. Der Zaun
    (``ADAPTIVE_LEVEL_OFFSET_FENCE_EUR``) begrenzt den Baustein auf die
    Größenordnung, die ein *Tagesniveau* plausibel springt; ein Sechs-Wochen-
    Regimeunterschied gehört in das Niveau, nicht in die Tagesstreuung.

    Die Trennung ist der Kern von Phase 2: Das **Niveau** ist eine Messung
    (deterministisch, sofort wirksam), die **Unsicherheit über das künftige
    Niveau** bleibt eine Verteilung (gezogen, wie die Profilabweichung).
    """
    codes = np.asarray(day_codes)
    n_days = int(codes.max()) + 1 if codes.size else 0
    day_level = np.full(n_days, np.nan, dtype=float)
    offsets = np.zeros(n_days, dtype=float)
    if not n_days:
        return day_level, offsets
    values = np.asarray(trace, dtype=float)
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=RuntimeWarning)
        for day in range(n_days):
            mask = (codes == day) & np.isfinite(values)
            if mask.any():
                day_level[day] = float(np.median(values[mask]))
    finite = np.isfinite(day_level)
    if not finite.any():
        return day_level, offsets
    adjusted = np.full(n_days, np.nan, dtype=float)
    # B56: Mehrtägige Weitergaben an deklarierten Kanten zuerst auf das
    # neue Niveau heben (nur mit Kalendertagen aus ``fit`` wirksam), dann
    # den generischen Sprung-Pfad unverändert darüberlaufen lassen.
    # Ohne ``day_dates`` bleibt alles bitgleich zum bisherigen Stand.
    ramped = _calendar_ramp_levels(day_level, day_dates, cfg, fuel)
    adjusted[finite] = _remove_level_steps(ramped[finite])
    current = float(adjusted[finite][-1])
    raw = np.where(finite, adjusted - current, np.nan)
    center = _weighted_level_center(raw[finite], cfg)
    centered = np.clip(
        raw - center, -ADAPTIVE_LEVEL_OFFSET_FENCE_EUR, ADAPTIVE_LEVEL_OFFSET_FENCE_EUR
    )
    # Median 0 **unter der Ziehung** ist die Zusage dieses Bausteins. Die
    # „letzte drei Tage“-Regel oben legt das Zentrum nach einem Bruch auf die
    # neuen Tage, gezogen wird aber weiter mehrheitlich aus den alten: Deren
    # am Zaun gekappte Offsets (+9 ct) wurden so selbst zum Median und hoben
    # q50 tagelang über den Punktpfad. Der Rest wird deshalb nachzentriert.
    residual = _draw_weighted_median(centered[finite], cfg)
    if abs(residual) > 1e-9:
        centered = centered - residual
    offsets = np.where(finite, centered, 0.0)
    return day_level, offsets


def level_drift_sigma(
    trace: np.ndarray,
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    local_index: pd.DatetimeIndex | None = None,
    horizon_hours: float = LEVEL_DRIFT_HORIZON_HOURS,
    flat_price: bool = False,
    floor_eur: float = LEVEL_DRIFT_SIGMA_MIN_EUR,
) -> dict:
    """Robuste Sechs-Stunden-Streuung des Niveau-Zustands ΔL_τ (in €/L).

    ``trace`` ist derselbe kausale Niveau-Zustand, den
    ``adaptive_level_detail`` je Rasterpunkt führt. Gemessen wird, wie stark
    das Niveau **innerhalb eines Halbtags** wandert: Für jedes Paar
    (τ, τ + 6 h) auf demselben lokalen Kalendertag wird die Differenz
    ``ΔL_τ − ΔL_{τ−6 h}`` gebildet, daraus der Median und die median-absolute
    Abweichung (MAD) um diesen Median. ``1,4826 · MAD`` ist die
    normal-äquivalente Standardabweichung — robust gegen die einzelnen
    Preissprünge, die in Tankstellendaten den Mittelwert sonst dominieren.

    Der Tagesschnitt allein genügt hier nicht: Die Niveau-Offsets je
    gezogenem Tag (``_daily_level_offsets``) beschreiben die Streuung der
    *Tagesniveaus*, nicht die Wanderung *innerhalb* des Prognosetags. Genau
    diese Wanderung fehlt den niveau-bereinigten Residuen bei +6 h.

    Ergebnis (JSON-fähig, ohne Vektoren): ``sigma_eur`` (gekappt),
    ``raw_eur`` (ungekappt), ``n_pairs``, ``clipped``, ``horizon_hours``,
    ``floor_eur``, ``floor_active``, ``cap_eur`` und ``reason`` (``None``,
    ``"too_few_pairs"`` oder ``"no_level"`` bzw. ``"flat_price"``). Ein
    ``legacy``-Fit ruft die Funktion nicht auf: dort fehlt
    ``market_drift.level_drift_sigma_eur`` ganz, und ``predict``
    prognostiziert unverändert (kein stilles Niveau, keine stille Streuung).

    ``floor_eur`` ist der untere Zaun der Schätzung. Er ist ein Parameter und
    keine Konstante, weil die Diagnose „ohne Drift-Boden“ genau diese
    Untergrenze abschalten muss (``Ablation(drift_floor=False)``): Eine MAD
    von 0 heißt dann 0 und nicht 0,4 ct/L. ``floor_active`` weist aus, ob der
    Boden den gemessenen Wert tatsächlich angehoben hat — der Prüfhinweis
    „``raw_eur = 0`` bei angewandtem Boden“ ist damit direkt ablesbar.
    """
    values = np.asarray(trace, dtype=float).reshape(-1)
    horizon = float(horizon_hours)
    step_minutes = float(getattr(cfg, "step_minutes", 5) or 5)
    lag = int(round(horizon * 60.0 / step_minutes))
    floor = max(0.0, float(floor_eur if floor_eur is not None else 0.0))
    detail = {
        "sigma_eur": LEVEL_DRIFT_SIGMA_DEFAULT_EUR,
        "raw_eur": None,
        "n_pairs": 0,
        "clipped": False,
        "horizon_hours": horizon,
        "floor_eur": round(floor, 6),
        "floor_active": False,
        "cap_eur": [round(floor, 6), LEVEL_DRIFT_SIGMA_MAX_EUR],
        "method": "robust_mad_level_change",
        # Ohne belastbare Schätzung wird **nichts** modelliert: Der Rückfallwert
        # dokumentiert nur, was gegolten hätte. Dieselbe Regel wie beim
        # Feiertags-Dummy — der Effekt wird nicht geraten.
        "applied": False,
        "reason": "too_few_pairs",
    }
    if flat_price:
        # Eine flache *Preisreihe* ist stärker als MAD=0: Bei bewegten
        # Preisen kann der robuste MAD auch nur wegen vieler Nullen null sein.
        detail.update(sigma_eur=0.0, reason="flat_price")
        return detail
    if not np.isfinite(values).any():
        detail["reason"] = "no_level"
        return detail
    if lag <= 0 or len(values) <= lag or len(index) != len(values):
        return detail
    local = local_index if local_index is not None else index.tz_convert(cfg.timezone)
    if len(local) != len(values):
        return detail
    later = values[lag:]
    earlier = values[:-lag]
    # Nur Paare **innerhalb** eines lokalen Kalendertags: Über Mitternacht
    # misst die Differenz den Tageswechsel (und den Nachtspalt), nicht die
    # Intraday-Wanderung des Niveaus.
    same_day = np.asarray(local[lag:].normalize()) == np.asarray(
        local[:-lag].normalize()
    )
    changes = (later - earlier)[same_day]
    changes = changes[np.isfinite(changes)]
    detail["n_pairs"] = int(changes.size)
    if changes.size < LEVEL_DRIFT_MIN_PAIRS:
        return detail
    center = float(np.median(changes))
    mad = float(np.median(np.abs(changes - center)))
    raw = 1.4826 * mad
    capped = float(np.clip(raw, floor, LEVEL_DRIFT_SIGMA_MAX_EUR))
    detail.update(
        {
            "sigma_eur": round(capped, 6),
            "raw_eur": round(raw, 6),
            "clipped": bool(raw < floor or raw > LEVEL_DRIFT_SIGMA_MAX_EUR),
            # Der Boden hat den gemessenen Wert angehoben (nicht nur formal
            # gekappt): genau der Fall „raw_eur ≈ 0, angewandt 0,4 ct/L“.
            "floor_active": bool(raw < floor),
            "applied": True,
            "reason": None,
        }
    )
    return detail


def quantile_key(level: float) -> str:
    """Stabiler Berichtsschlüssel eines Quantils: ``0,025 -> q2_5``."""
    return "q" + f"{float(level) * 100:g}".replace(".", "_")


def _value_quantiles(
    values, quantiles: tuple[float, ...] = (0.1, 0.5, 0.9)
) -> dict[str, float] | None:
    """Robuste Kennzahlen eines Messvektors für den Diagnosebericht.

    Nur Anzeige: ``NaN`` (unbelegte Zelle) zählt nicht mit. Leer → ``None``,
    damit „keine Messung“ nicht als 0 erscheint.
    """
    array = np.asarray(values, dtype=float).reshape(-1)
    finite = array[np.isfinite(array)]
    if not finite.size:
        return None
    out = {quantile_key(q): round(float(np.quantile(finite, q)), 6) for q in quantiles}
    out["mean"] = round(float(np.mean(finite)), 6)
    out["min"] = round(float(np.min(finite)), 6)
    out["max"] = round(float(np.max(finite)), 6)
    out["n"] = int(finite.size)
    return out


def _path_median(paths: np.ndarray, *, overwrite_input: bool = False) -> np.ndarray:
    """Spaltenweise Median der Pfade; ungestützte (All-NaN-)Spalten bleiben NaN.

    ``np.nanmedian`` kostet auf dem Vollraster (2000 Pfade × 7 Tage) ein
    Vielfaches von ``np.median``, weil jeder Wert auf Endlichkeit geprüft wird.
    Gemischte Spalten sind selten (Lücken entstehen spaltenweise), deshalb
    läuft der schnelle Weg über die vollständig endlichen Spalten und nur der
    Rest über ``np.nanmedian`` — gleiches Ergebnis, ein Bruchteil der Zeit.

    ``overwrite_input=True`` erlaubt NumPy, die Eingabe zu verbrauchen (nur
    für wegwerfbare Zwischenpuffer wie ``paths + level_drift``); das spart
    die Kopie vor dem Partitionieren. Das Ergebnis ist bitgleich — dieselben
    Ordnungsstatistiken, nur ohne Kopie. Die Eingabe darf danach nicht mehr
    verwendet werden.
    """
    if paths.size == 0:
        return np.array([], dtype=float)
    pure = np.isfinite(paths).all(axis=0)
    medians = np.full(paths.shape[1], np.nan, dtype=float)
    if pure.all():
        # B3: Kein gemischtes Schema nötig — ohne ``paths[:, pure]``-Kopie
        # direkt auf dem (ggf. wegwerfbaren) Puffer rechnen.
        medians[:] = np.median(paths, axis=0, overwrite_input=overwrite_input)
        return medians
    if pure.any():
        block = paths[:, pure]
        medians[pure] = np.median(block, axis=0, overwrite_input=overwrite_input)
    mixed = ~pure
    if mixed.any():
        block = paths[:, mixed]
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="All-NaN slice encountered", category=RuntimeWarning
            )
            medians[mixed] = np.nanmedian(
                block, axis=0, overwrite_input=overwrite_input
            )
    return medians


def _level_drift_scale(index: pd.DatetimeIndex, origin: pd.Timestamp) -> np.ndarray:
    """Anteil von ``σ̂_ΔL``, den ein Zeitpunkt trägt: ``sqrt((h−1)/5)``, gedeckelt.

    Null bei ``h ≤ 1 h``, eins ab ``+6 h``. Jenseits von sechs Stunden **sättigt**
    die Störung: Gemessen ist der Sechs-Stunden-Baustein; eine Random-Walk-
    Fortschreibung darüber hinaus ist unbelegt und bläht die Hülle messbar auf
    (synthetischer 28-Tage-Holdout, 300 Ziehungen: `sharpness95` bei +72 h
    15,04 → 23,01 ct/L, WIS 1,42 → 1,59, PICP95 96,0 → 98,7 %). Die
    Mehr-Tages-Unsicherheit des Niveaus trägt bereits der gezogene
    Tagesniveau-Offset (``level_offsets_eur``).
    """
    hours = _minutes_between(index, origin) / 60.0
    span = LEVEL_DRIFT_HORIZON_HOURS - 1.0
    return np.minimum(1.0, np.sqrt(np.maximum(0.0, hours - 1.0) / span))


def _level_drift_component(
    cfg: Config,
    origin: pd.Timestamp,
    index: pd.DatetimeIndex,
    sigma_eur: float,
    *,
    hours: int,
    salt: int = LEVEL_DRIFT_SALT,
) -> np.ndarray:
    """Horizontabhängige Niveau-Drift-Störung je Bootstrap-Pfad, ``(n, m)``.

    ``δ_b(h) = ε_b · σ̂_ΔL · min(1, sqrt(max(0, h − 1) / 5))`` mit ``h`` in
    Stunden ab dem Cutoff. Drei Eigenschaften sind Absicht:

    * **Null bei h ≤ 1 h, Sättigung ab +6 h** — die bei +1 h abgenommene
      Schärfe (und der dort gewonnene Bias-Vorteil) bleibt bitgleich; bei +3 h
      trägt die Störung die halbe Varianz, bei +6 h erreicht sie σ̂_ΔL und
      bleibt dort. Höher fortschreiben wäre unbelegt (siehe
      ``_level_drift_scale``).
    * **Zentriert und antithetisch** — ``ε`` kommt als Paar ``±z``, also ist
      Summe **und** Median der Störung über die Pfade exakt 0: Der Punktpfad
      und der Pfad-Median (``q50``) wandern nicht, nur die Breite.
    * **Ableitbar statt zustandsbehaftet** — ``SeedSequence([seed, hours,
      salt])`` liefert in jedem Prozess dieselben ε. Damit bleibt der
      Marktgleichlauf über Stationen erhalten (A11), auch wenn die Drift
      hier nicht als Tagesblock, sondern als eine Störung je Pfad gezogen
      wird.

    Die Störung ist **eine** Zahl je Pfad über den ganzen Horizont: Die
    Frage „wie weit wandert das Niveau in diesem Szenario?“ ist ein
    Szenarienzug, kein Tick-Rauschen. Sie wirkt in ``predict`` vor der
    12-Uhr-Projektion, damit jedes Szenario danach wieder rechtlich zulässig
    ist (die Projektion poolt den Anstieg) — der Lageanteil wird vorher je
    Zeitpunkt entfernt.
    """
    sigma = float(sigma_eur or 0.0)
    n_samples = int(cfg.bootstrap_samples)
    size = len(index)
    component = np.zeros((n_samples, size), dtype=float)
    if sigma <= 0.0 or n_samples <= 0 or size == 0:
        return component
    scale = _level_drift_scale(index, origin)
    if not np.any(scale > 0.0):
        return component
    # Antithetische Paare. Bei ungerader Ziehung bleibt in der Mitte eine
    # exakte 0 stehen — sonst wäre nach dem Abschneiden ein +z ohne Partner
    # übrig und der Mittelwert der Störung nicht mehr null (Config erlaubt
    # jede Zahl zwischen 100 und 10000, nicht nur gerade).
    seed = np.random.SeedSequence([int(cfg.seed), int(hours), int(salt)])
    half = np.random.default_rng(seed).standard_normal(n_samples // 2)
    epsilon = np.concatenate([half, -half])
    if n_samples % 2:
        epsilon = np.concatenate([epsilon, [0.0]])
    return epsilon[:, None] * (sigma * scale)[None, :]


def _draw_weighted_median(values: np.ndarray, cfg: Config | None) -> float:
    """Median unter den Ziehgewichten der Tagesblöcke — ohne Regime-Regel."""
    from .selection import weighted_median

    half_life = getattr(cfg, "bootstrap_ew_half_life_days", None) if cfg else None
    weights = exp_block_weights(len(values), half_life)
    if weights is None:
        weights = np.ones(len(values), dtype=float)
    center = float(weighted_median(values, weights))
    return center if np.isfinite(center) else 0.0


def _weighted_level_center(values: np.ndarray, cfg: Config | None) -> float:
    """Zentrum der Tagesniveaus — so gewichtet, wie die Tagesblöcke gezogen werden.

    ``_sanitize_residual_blocks`` zentriert die Residuen bereits so; die
    Tagesniveau-Offsets müssen derselben Verteilung folgen, sonst verschiebt
    die Ziehung den Pfad-Median. Die Regel für einen frischen Regimewechsel
    (die letzten drei Tage weichen geschlossen um mehr als 5 ct ab → das
    Zentrum folgt der Gegenwart) ist dieselbe wie dort: Ein alter Block darf
    nicht die Gegenwart bestimmen.
    """
    from .selection import weighted_median

    finite = np.isfinite(values)
    if not finite.any():
        return 0.0
    half_life = getattr(cfg, "bootstrap_ew_half_life_days", None) if cfg else None
    weights = exp_block_weights(len(values), half_life)
    if weights is None:
        weights = np.ones(len(values), dtype=float)
    center = float(weighted_median(values[finite], weights[finite]))
    if not np.isfinite(center):
        return 0.0
    recent = values[finite][-3:]
    if len(recent) == 3:
        if np.all(recent - center < -0.05) or np.all(recent - center > 0.05):
            center = float(np.median(recent))
    return center


def level_anchor_mode(cfg: Config) -> str:
    """Wirksamer Niveau-Modus einer Config (``adaptive`` | ``legacy``)."""
    mode = str(getattr(cfg, "level_anchor", LEVEL_ANCHOR_DEFAULT) or "").strip().lower()
    return mode if mode in LEVEL_ANCHOR_MODES else LEVEL_ANCHOR_DEFAULT


def _level_detail_disabled(size: int, reason: str) -> dict:
    """Niveau-Eintrag für den Modus ``legacy``: explizit nicht angewandt.

    ``applied=False`` ist die Markierung, an der ``predict`` erkennt, dass
    kein adaptives Niveau im Artefakt steckt (Altartefakt oder Legacy-Fit)
    und deshalb die frühere Niveau-Lücke gilt — nie ein stilles Niveau 0.
    """
    return {
        "eur": 0.0,
        "raw_eur": None,
        "n": 0,
        "age_minutes": None,
        "freshness": 1.0,
        "scale_eur": None,
        "huber_scale_eur": ADAPTIVE_LEVEL_HUBER_SCALE_EUR,
        "capped": False,
        "reason": reason,
        "applied": False,
        "method": "disabled",
        "window_hours": ADAPTIVE_LEVEL_WINDOW_HOURS,
        "half_life_minutes": ADAPTIVE_LEVEL_HALF_LIFE_MINUTES,
        "age_half_life_minutes": ADAPTIVE_LEVEL_AGE_HALF_LIFE_MINUTES,
        "noon_weight": ADAPTIVE_LEVEL_NOON_WEIGHT,
        "cap_eur": ADAPTIVE_LEVEL_CAP_EUR,
        "trace": np.zeros(int(size), dtype=float),
    }


def _drift_result(eur_per_day: float, raw, n_days: int, method: str) -> dict:
    return {
        "eur_per_day": round(float(eur_per_day), 6),
        "raw_eur_per_day": None if raw is None else round(float(raw), 6),
        "n_days": int(n_days),
        "method": method,
        "cap_eur_per_day": MARKET_DRIFT_CAP_EUR_PER_DAY,
        "damping": MARKET_DRIFT_DAMPING,
        "window_days": MARKET_DRIFT_WINDOW_DAYS,
    }


def drift_steps(
    index: pd.DatetimeIndex, origin: pd.Timestamp, cfg: Config
) -> np.ndarray:
    """Anzahl der Mittags-Segmente nach dem Cutoff (0 = Segment des Cutoffs).

    Die 12-Uhr-Regel legt Preissprünge genau auf die Segmentgrenze. Der Drift
    wirkt deshalb als konstanter Schritt je Segment: innerhalb eines Segments
    bleibt der Verlauf nicht steigend, die Projektion bleibt gültig.
    """
    shift = pd.Timedelta(hours=cfg.decision_hour)
    tz = cfg.timezone
    seg = (index.tz_convert(tz).tz_localize(None) - shift).normalize()
    origin_seg = (origin.tz_convert(tz).tz_localize(None) - shift).normalize()
    return np.clip(np.asarray((seg - origin_seg).days, dtype=float), 0.0, None)


# A21-B5.2 (#212): Missingness-Policy für NaN-Residuen im Tagesblock-Bootstrap.
# Default bleibt die 0-Füllung (Struktur allein) — der 12-Uhr-Fix braucht
# endliche Pfade. Ein Policy-Wechsel braucht robusten Ablations-Beweis
# (data-tools/ablation_missingness.py, docs/referenz/MISSINGNESS.md); ein
# negatives Ablationsergebnis lässt die Sperre/Default einfach stehen.
MISSINGNESS_POLICY_DEFAULT = "zero_fill"
MISSINGNESS_POLICIES = ("zero_fill", "coherent_block", "no_release")
# Unterhalb dieses Anteils effektiver Draws je Zeitpunkt gilt der Punkt in der
# Baseline ``no_release`` als nicht freigegeben (kein Release bei zu wenig
# Support — die ehrliche Referenz zur stillen 0-Füllung).
MIN_EFFECTIVE_DRAWS_SHARE = 0.5


def exp_block_weights(n_blocks: int, half_life_days: float | None) -> np.ndarray | None:
    """Exponentielle Ziehgewichte für Tagesblöcke (Issue 46).

    Blöcke sind chronologisch sortiert (ältester zuerst, neuester zuletzt).
    Gewicht des Blocks mit Alter ``a`` (Tage, 0 = neuester):
    ``0.5 ** (a / half_life_days)``, normiert auf Summe 1.
    ``None`` (oder ungültig) bedeutet uniform — der Aufrufer zieht dann
    ungewichtet.
    """
    if n_blocks <= 0:
        return None
    if half_life_days is None:
        return None
    try:
        half_life = float(half_life_days)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(half_life) or half_life <= 0:
        return None
    ages = np.arange(n_blocks - 1, -1, -1, dtype=float)
    weights = 0.5 ** (ages / half_life)
    total = float(weights.sum())
    if total <= 0 or not np.isfinite(total):
        return None
    return weights / total


def utc_time(value, timezone: str = "Europe/Berlin") -> pd.Timestamp:
    result = pd.Timestamp(value)
    if pd.isna(result):
        raise ValueError("Ungültiger Zeitpunkt.")
    if result.tzinfo is None:
        result = result.tz_localize(timezone, ambiguous="NaT", nonexistent="NaT")
        if pd.isna(result):
            raise ValueError(
                "Mehrdeutige/nicht existente lokale Zeit; UTC-Offset explizit angeben."
            )
    return result.tz_convert("UTC")


def calendar_before(origin: pd.Timestamp, days: int, cfg: Config) -> pd.Timestamp:
    """Past local-day boundary; clamp DST holes, prefer the later repeated hour.

    This only defines a training boundary, never manufactures observations.
    Actual price comparisons at ambiguous legacy wall times remain masked.
    """
    naive = origin.tz_convert(cfg.timezone).tz_localize(None) - pd.DateOffset(days=days)
    return naive.tz_localize(
        cfg.timezone, ambiguous=False, nonexistent="shift_forward"
    ).tz_convert("UTC")


# Produktionsstand der numerischen Optimierungen (Teil B, Abschluss 30.11.2026):
# Die vektorisierten Pfade sind der einzige Standardpfad — es gibt keine
# experimentellen Schalter mehr. Methode 2 (Block-Tensor, segmentweise
# PAVA-Deduplizierung & Quantile) und Methode 3 (Gitter & Serialisierung)
# sind produktiv fest verdrahtet; Methode 1 (IRLS-Warm-Start/Cholesky) wurde
# verworfen (kein Speedup, unnötige Komplexität) und ist vollständig
# ausgebaut. Der Huber-IRLS-Solver läuft auf dem Referenzpfad (lstsq).
# Siehe docs/referenz/ENGINE.md und docs/referenz/REPLAY.md.

_LAW_SINCE_CACHE: dict[tuple[str, str], pd.Timestamp] = {}


def slots(
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    local: pd.DatetimeIndex | None = None,
) -> np.ndarray:
    loc = local if local is not None else index.tz_convert(cfg.timezone)
    return np.asarray((loc.hour * 60 + loc.minute) // cfg.step_minutes)


def law_since_utc(cfg: Config) -> pd.Timestamp:
    """Erster gesetzlich zulässiger Preiserhöhungspunkt, als UTC-Instanz."""
    key = (cfg.price_law_local, cfg.timezone)
    cached = _LAW_SINCE_CACHE.get(key)
    if cached is not None:
        return cached
    ts = pd.Timestamp(cfg.price_law_local).tz_localize(cfg.timezone).tz_convert("UTC")
    _LAW_SINCE_CACHE[key] = ts
    return ts


def features(
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    local: pd.DatetimeIndex | None = None,
) -> np.ndarray:
    loc = local if local is not None else index.tz_convert(cfg.timezone)
    hour = np.asarray(loc.hour + loc.minute / 60)
    columns = [np.ones(len(index))]
    for harmonic in (1, 2):
        angle = 2 * np.pi * harmonic * hour / 24
        columns.extend([np.cos(angle), np.sin(angle)])
    dow = np.asarray(loc.day_of_week)
    columns.extend([np.asarray(dow == day, dtype=float) for day in range(1, 7)])
    # 12-Uhr-Regel (seit 2026-04-01): Erhöhungen nur um 12:00, danach nur
    # noch Senkungen. Der Nachmittag liegt deshalb strukturell auf einem
    # eigenen Niveau; das trägt der Schritt ab, statt die Harmonischen einen
    # glatten, unrechtmäßigen Tagesanstieg kurven zu lassen.
    after_law = np.asarray(loc >= law_since_utc(cfg))
    columns.append(np.asarray(after_law & (np.asarray(loc.hour) >= 12), dtype=float))
    return np.column_stack(columns)


def jump_age_hours(
    price: pd.Series, threshold: float = JUMP_THRESHOLD_EUR
) -> np.ndarray:
    """Stunden seit dem letzten Preissprung je Rasterpunkt (Konzept §3.2).

    Sprung = |Δp| ≥ ``threshold`` (Default 1 ct) zwischen zwei *beobachteten*
    Punkten; Lücken (NaN) brechen die Kette. Punkte vor dem ersten Sprung —
    und Punkte, deren letzter Sprung weiter zurückliegt als
    ``JUMP_AGE_CAP_HOURS`` — tragen den Deckel: „länger als 7 Tage (oder im
    Blickfeld unbekannt)“ ist ein Zustand, kein unbeschränkter Zähler.
    """
    values = price.to_numpy(dtype=float)
    n = len(values)
    finite = np.isfinite(values)
    jump = np.zeros(n, dtype=bool)
    if n > 1:
        delta = np.abs(np.diff(values))
        both = finite[1:] & finite[:-1]
        jump[1:] = both & (delta >= threshold)
    # A missing price invalidates knowledge of the last jump.  Do not carry a
    # pre-outage jump through the gap: when observations resume at the same
    # level we cannot know whether another jump happened while the station was
    # closed/offline.  The capped "unknown" state remains in force until a new
    # jump is directly observed between adjacent finite points.
    age = np.full(n, JUMP_AGE_CAP_HOURS, dtype=float)
    events = jump | ~finite
    event_positions = np.where(events, np.arange(n), -1)
    last_event = np.maximum.accumulate(event_positions)
    lookup = np.maximum(last_event, 0)
    known = finite & (last_event >= 0) & jump[lookup]
    if known.any():
        index = np.asarray(price.index, dtype="datetime64[ns]")
        elapsed = (index[known] - index[last_event[known]]) / np.timedelta64(1, "h")
        age[known] = np.minimum(elapsed, JUMP_AGE_CAP_HOURS)
    return age


def isotonic_decreasing(values: np.ndarray) -> np.ndarray:
    """Pool-adjacent-violators: L2-Projektion auf die nicht-steigenden Verläufe.

    Wichtig: die Projektion ist ein Ganzheitsproblem — ein späterer Anstieg
    wird zusammen mit den vorhergehenden Punkten zu einem flachen Pool und
    schreibt deren Werte mit um. Der Kontext muss also genau der zusammen-
    hängende Ausschnitt sein, über den projektiert werden soll (hier: ein
    vollständiges [12:00-Uhr-Segment], siehe ``noon_law_projection``).
    """
    values = np.asarray(values, dtype=float)
    size = values.size
    if size < 2:
        return values.copy()
    # Liste statt NumPy-Iteration: ein bereits monoton fallender Verlauf
    # (der Regelfall nach der 12-Uhr-Projektion) kostet nur einen
    # Vorwärtsvergleich, und PAVA selbst läuft auf reinen Python-Floats
    # (bitgleich zu float64) ohne Elementzugriff pro Schleifendurchlauf.
    vals_list = values.tolist()
    prev = vals_list[0]
    violated = False
    for v in vals_list[1:]:
        if v > prev:
            violated = True
            break
        prev = v
    if not violated:
        return values.copy()
    b_vals: list[float] = []
    b_cnts: list[int] = []
    append_v = b_vals.append
    append_c = b_cnts.append
    pop_v = b_vals.pop
    pop_c = b_cnts.pop
    for v in vals_list:
        c = 1
        while b_vals and b_vals[-1] < v:
            pv = pop_v()
            pc = pop_c()
            tot = pc + c
            v = (pv * pc + v * c) / tot
            c = tot
        append_v(v)
        append_c(c)
    if len(b_cnts) == size:
        return np.array(b_vals, dtype=float)
    return np.repeat(np.array(b_vals, dtype=float), b_cnts)


def _isotonic_decreasing_rows(values: np.ndarray) -> np.ndarray:
    """PAVA for finite rows, preserving the scalar kernel's operation order."""
    values = np.asarray(values, dtype=float)
    result = values.copy()
    if values.shape[0] == 0 or values.shape[1] < 2:
        return result
    changed = np.flatnonzero(np.any(values[:, 1:] > values[:, :-1], axis=1))
    if not len(changed):
        return result
    # Small batches are faster in the scalar kernel than in NumPy's masked
    # block machinery; duplicate-day keys frequently yield only a few rows.
    if len(changed) < 512:
        for row in changed:
            result[row] = isotonic_decreasing(values[row])
        return result
    work = values[changed]
    n, width = work.shape
    blocks = np.empty((n, width), dtype=float)
    counts = np.zeros((n, width), dtype=np.int64)
    top = np.zeros(n, dtype=np.int64)
    rows = np.arange(n)
    for column in range(width):
        blocks[rows, top] = work[:, column]
        counts[rows, top] = 1
        top += 1
        active = rows[top > 1]
        while len(active):
            right = top[active] - 1
            active = active[blocks[active, right - 1] < blocks[active, right]]
            if not len(active):
                break
            right = top[active] - 1
            left = right - 1
            lc = counts[active, left]
            rc = counts[active, right]
            total = lc + rc
            blocks[active, left] = (
                blocks[active, left] * lc + blocks[active, right] * rc
            ) / total
            counts[active, left] = total
            top[active] -= 1
            active = active[top[active] > 1]
    for row, dest in enumerate(changed):
        result[dest] = np.repeat(blocks[row, : top[row]], counts[row, : top[row]])
    return result


def wall_clock_hour(times, hour: int = 12, days_back=0):
    """Wanduhr-``hour``:00 des lokalen Kalendertags von ``times`` (M3).

    Gerechnet wird auf dem **naiven lokalen Kalender**
    (``tz_localize(None)``), erst das Ergebnis wird lokalisiert.
    ``normalize() + Timedelta(hours=…)`` rechnet stattdessen in
    *verstrichenen* Stunden und landet an einem 25-Stunden-Tag (Herbst-
    umstellung, z. B. 25.10.2026) bei 11:00 bzw. an einem 23-Stunden-Tag
    bei 13:00 Uhr. Der Segmentierer erzeugte dadurch über Mitternacht zwei
    verschiedene „Mittags“-Schlüssel — eine unerlaubte Anhebungsgrenze
    exakt um 00:00 Uhr, an der ein Preisanstieg unprojiziert durchging.
    Auch ``days_back`` wird als Kalendertag (naiv) abgezogen, damit der
    Vortages-Mittag über eine Umstellung hinweg stimmt.

    Mittags-Stunden existieren in Europe/Berlin immer (Umstellung 02:00/
    03:00 Uhr); ``nonexistent="shift_forward"`` ist nur ein Sicherheitsnetz
    für exotische Zeitzonen. Akzeptiert ``Timestamp`` oder
    ``DatetimeIndex`` (tz-bewusst oder naiv) und gibt denselben Typ zurück.
    """
    if getattr(times, "tz", None) is None:
        return (
            times.normalize()
            + pd.Timedelta(hours=hour)
            - pd.to_timedelta(days_back, unit="D")
        )
    naive = (
        times.tz_localize(None).normalize()
        + pd.Timedelta(hours=hour)
        - pd.to_timedelta(days_back, unit="D")
    )
    return naive.tz_localize(times.tz, nonexistent="shift_forward")


def _segment_bounds(
    local: pd.DatetimeIndex,
) -> list[tuple[int, int, pd.Timestamp]]:
    """Segmente [12:00 Uhr, nächste 12:00 Uhr) auf dem Raster.

    Segment-Key ist der lokale 12:00-Uhr-Beginn: Ein Punkt vor 12:00 Uhr
    gehört zum Segment, das um 12:00 Uhr des Vortags begonnen hat.
    Mitternacht ist KEINE Segmentgrenze — Nachmittag und Folgevormittag
    werden gemeinsam projiziert (ein Anstieg über Mitternacht ist
    außerhalb des 12-Uhr-Punkts ebenfalls unzulässig).
    Liefert (start, stop, segment_beginn_noon).

    M3: Die Mittags-Schlüssel entstehen auf dem lokalen Kalenderdatum
    (``wall_clock_hour``) — nicht aus verstrichenen Stunden. An 23-/25-
    Stunden-Tagen bleibt die Segmentgrenze dadurch die *modellierte*
    Mittagsgrenze; vorher spaltete die Zeitumstellung ein Segment über
    Mitternacht in zwei Schlüssel (11:00/12:00) und ließ einen Anstieg
    1,50 → 1,70 €/L um 00:00 Uhr unverändert durch.

    Vektorisiert über die int64-Rohwerte: Der frühere Skalarvergleich
    ``seg[position] != seg[start]`` baute je Punkt ein ``pd.Timestamp``
    (ca. 8 Mio. Boxing-Operationen pro 7-Tage-Prognose) und war damit der
    mit Abstand teuerste Teil des Modell-Laufs.
    """
    if len(local) == 0:
        return []
    before_noon = local.hour < 12
    seg = wall_clock_hour(local, 12, before_noon.astype(int))
    values = _asi8(seg)
    starts = np.flatnonzero(np.concatenate(([True], values[1:] != values[:-1])))
    stops = np.concatenate((starts[1:], [len(values)]))
    # Nur die Segment-Anfänge werden als Zeitstempel gebraucht (<< Punkte).
    heads = seg[starts]
    return [
        (int(start), int(stop), heads[position])
        for position, (start, stop) in enumerate(zip(starts, stops))
    ]


def _asi8(index: pd.DatetimeIndex) -> np.ndarray:
    """int64-Rohwerte eines DatetimeIndex ohne Timestamp-Boxing."""
    values = getattr(index, "asi8", None)
    if values is not None:
        return np.asarray(values, dtype="int64")
    return np.asarray(index, dtype="datetime64[ns]").astype("int64")


def noon_law_projection(
    values: np.ndarray,
    index: pd.DatetimeIndex,
    cfg: Config,
    segments: list[tuple[int, int, pd.Timestamp]] | None = None,
    *,
    anchor: tuple[int, float] | None = None,
) -> np.ndarray:
    """Projektiert einen Preisverlauf auf die 12-Uhr-Regel.

    Innerhalb jedes Segments [12:00 Uhr, nächste 12:00 Uhr) darf der Preis
    nur gleich bleiben oder sinken; der erlaubte Sprung liegt exakt an der
    Segmentgrenze. Segmente, die vor dem Gesetzesbeginn (lokale Zeit)
    begannen, bleiben unverändert; NaN bleibt NaN, wird aber nicht als
    Barriere behandelt — ein Anstieg über eine Schließungs-/Nachtlücke
    hinweg (z. B. 22:00 → 06:00) ist nach dem Gesetz ebenfalls unzulässig,
    weil kein 12:00-Punkt dazwischen liegt. Die Projektion läuft deshalb
    über die endlichen Werte des Segments hinweg.

    ``segments`` erlaubt es, die Segmentgrenzen einmal zu berechnen und für
    alle Bootstrap-Pfade wiederzuverwenden (predict() projiziert bis zu
    2000 Pfade auf dasselbe Raster).

    ``anchor`` (Phase 2, ``(position, wert)``) hält den **Startanker** fest:
    Der Wert an ``position`` bleibt unverändert, alle späteren endlichen
    Punkte seines Segments werden auf ``≤ anker`` begrenzt, bevor die
    nicht-steigende PAVA läuft. Ohne Anker konnte ein späterer Anstieg den
    ersten Punkt über das beobachtete Niveau heben (Pooling-Mittel liegt
    zwischen den Werten) — die Projektion verschob damit genau den Anker,
    den die Prognose treffen soll. Das Begrenzen-vor-Projizieren ist die
    L2-Projektion auf die zulässige Menge {y ≤ anker, nicht steigend}
    (Box- dann Ordnungsprojektion; die PAVA lässt den größten, ersten Block
    unberührt).
    """
    result = np.asarray(values, dtype=float).copy()
    if len(index) < 2:
        return result
    law = law_since_utc(cfg).tz_convert(cfg.timezone)
    if segments is None:
        segments = _segment_bounds(index.tz_convert(cfg.timezone))
    for start, stop, boundary in segments:
        if boundary < law:
            continue
        chunk = result[start:stop]
        finite_mask = np.isfinite(chunk)
        if (
            anchor is not None
            and np.isfinite(anchor[1])
            and start <= int(anchor[0]) < stop
        ):
            rel = int(anchor[0]) - start
            anchor_value = float(anchor[1])
            chunk[rel] = anchor_value
            finite_mask[rel] = True
            above = finite_mask & (chunk > anchor_value)
            above[rel] = False
            chunk[above] = anchor_value
            finite_mask = np.isfinite(chunk)
        if not np.any(finite_mask):
            continue
        finite_vals = chunk[finite_mask]
        projected = isotonic_decreasing(finite_vals)
        chunk[finite_mask] = projected
        result[start:stop] = chunk
    return result


def pipeline_check(
    quantiles: np.ndarray,
    point_raw: np.ndarray,
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    supported: np.ndarray,
    segments: list[tuple[int, int, pd.Timestamp]] | None = None,
    at_origin: bool = False,
    calibration_applied: bool = False,
    anchor_projection: bool = False,
) -> dict:
    """Abnahmeprüfung der **finalen** Pipeline (Phase 2).

    Geprüft wird, was die Veröffentlichung tatsächlich liefert — nach
    nicht-steigender Projektion, Kalibrierung und Quantil-Ordnung:

    * **Startanker** — der erste veröffentlichte Punkt (``q50`` an der ersten
      gestützten Position) gegen den unprojizierten Punktpfad an derselben
      Position. ``retained`` heißt: Differenz ≤ 1 ct/L. Der Anker beschreibt
      das Niveau, von dem die Prognose losläuft; ein verschobener Anker wäre
      ein Niveaufehler direkt am Entscheidungspunkt.
    * **Quantil-Ordnung** ``q025 ≤ q10 ≤ q50 ≤ q90 ≤ q975`` auf allen
      gestützten Punkten (Sicherheitsnetz der unabhängigen Spaltenprojektion).
    * **12-Uhr-Regel** — innerhalb jedes Segments [12:00, nächste 12:00 Uhr)
      darf kein veröffentlichter Quantilwert steigen.
    * **Kalibrierungstreue** — ob eine PIT-Kurve angewandt wurde und ob die
      Projektion danach weiter gilt (Reihenfolge und Regel unverletzt).

    Es sind Messwerte, keine Prognosezahlen: ``predict`` ruft die Funktion nur
    mit ``diagnostics`` auf.
    """
    q = np.asarray(quantiles, dtype=float)
    sup = np.asarray(supported, dtype=bool)
    report = {
        "anchor": {
            "position": None,
            "at_origin": bool(at_origin),
            "anchor_projection": bool(anchor_projection),
            "point_raw_eur": None,
            "q50_eur": None,
            "delta_eur": None,
            "retained": None,
        },
        "quantile_order_ok": None,
        "noon_law_ok": None,
        "calendar": {},
        "calibration_applied": bool(calibration_applied),
        "calibration_faithful": None,
    }
    if not len(q) or not sup.any():
        return report
    columns = [Q_COLUMNS.index(name) for name in Q_COLUMNS]
    ordered = q[np.ix_(sup, columns)]
    report["quantile_order_ok"] = bool(np.all(np.diff(ordered, axis=1) >= -1e-12))
    if segments is None:
        segments = _segment_bounds(index.tz_convert(cfg.timezone))
    law = law_since_utc(cfg).tz_convert(cfg.timezone)
    noon_ok = True
    for start, stop, boundary in segments:
        if boundary < law or stop - start < 2:
            continue
        chunk = q[start:stop, columns]
        finite = np.isfinite(chunk)
        if not finite.any():
            continue
        for column in range(chunk.shape[1]):
            mask = finite[:, column]
            if mask.sum() < 2:
                continue
            values = chunk[mask, column]
            if np.any(np.diff(values) > 1e-12):
                noon_ok = False
                break
        if not noon_ok:
            break
    report["noon_law_ok"] = bool(noon_ok)
    position = int(np.flatnonzero(sup)[0])
    q50_index = Q_COLUMNS.index("q50")
    raw_value = float(np.asarray(point_raw, dtype=float)[position])
    published = float(q[position, q50_index])
    delta = published - raw_value
    report["anchor"].update(
        {
            "position": position,
            "point_raw_eur": round(raw_value, 6),
            "q50_eur": round(published, 6),
            "delta_eur": round(delta, 6),
            "retained": bool(abs(delta) <= 0.01),
        }
    )
    report["calendar"] = {
        "first_hour_local": int(index[position].tz_convert(cfg.timezone).hour),
        "segments": int(len(segments)),
    }
    report["calibration_faithful"] = bool(
        report["quantile_order_ok"] and report["noon_law_ok"]
    )
    return report


def _start_anchor(values: np.ndarray, enabled: bool) -> tuple[int, float] | None:
    """``(position, wert)`` des ersten endlichen Punktes — oder ``None``.

    Der Startanker ist der erste veröffentlichte Punkt einer Prognose: Er
    beschreibt das Niveau, von dem der Pfad losläuft, und darf durch die
    nicht-steigende Projektion nicht verschoben werden (Phase 2,
    ``Config.anchor_projection``). Ohne endlichen Punkt gibt es keinen Anker.
    """
    if not enabled:
        return None
    array = np.asarray(values, dtype=float).reshape(-1)
    finite = np.flatnonzero(np.isfinite(array))
    if not len(finite):
        return None
    position = int(finite[0])
    return position, float(array[position])


def project_paths(
    paths: np.ndarray,
    index: pd.DatetimeIndex,
    cfg: Config,
    segments: list[tuple[int, int, pd.Timestamp]] | None = None,
    *,
    day_codes: np.ndarray | None = None,
    day_draws: np.ndarray | None = None,
    key_dedup: bool = True,
) -> np.ndarray:
    """12-Uhr-Projektion aller Bootstrap-Pfade, dedupliziert je Segment (B15).

    Innerhalb eines Segments [12:00 Uhr, nächste 12:00 Uhr) hängt der
    projizierte Pfad nur von den gezogenen Tagesblöcken dieses Segments ab:
    bei ``n`` Tagesblöcken gibt es je Segment höchstens ``n²`` verschiedene
    Zeilen (bei Mitternachts-Origin oder ``day_pair=True`` sogar nur ``≤ n``)
    statt ``bootstrap_samples`` projizierter Vollpfade. Eindeutige Zeilen
    werden einmal projiziert und über ``inverse`` auf alle Pfade zurück-
    geschrieben — bitgleich zur skalaren Projektion jedes einzelnen Pfads.

    Wenn ``day_codes``/``day_draws`` mitgegeben werden (der Bootstrap liefert
    beides), ersetzt eine Ganzzahl-Schlüssel-Deduplizierung über die gezogenen
    Tagesblöcke das teure ``np.unique(axis=0)`` über alle Pfade: ein Segment
    berührt höchstens zwei Kalendertage, also trägt das Paar
    ``(Draw erster Tag, Draw zweiter Tag)`` bereits die ganze Information der
    Zeile.

    Das gilt **nur ohne pfadweises Rauschen**: Die Niveau-Drift-Unsicherheit
    addiert je Pfad eine eigene Störung, dann sind Zeilen mit gleichem
    Schlüssel nicht mehr gleich, und die Schlüssel-Deduplizierung würde die
    Projektion eines Pfads still auf seine Schlüsselgruppe schreiben (die
    Streuung verschwände teilweise). ``key_dedup=False`` schaltet sie ab;
    ``predict`` tut das genau dann, wenn der Drift-Baustein wirkt.
    """
    paths = np.asarray(paths, dtype=float)
    law = law_since_utc(cfg).tz_convert(cfg.timezone)
    if segments is None:
        segments = _segment_bounds(index.tz_convert(cfg.timezone))
    n_samples = paths.shape[0]
    can_key_dedup = (
        key_dedup
        and day_codes is not None
        and day_draws is not None
        and day_draws.shape[0] == n_samples
        and len(day_codes) == len(index)
        and n_samples > 0
    )
    max_draw_base = int(day_draws.max()) + 1 if can_key_dedup and day_draws.size else 1
    for start, stop, boundary in segments:
        # ``stop - start < 2``: über einen einzelnen Punkt ist die Projektion
        # die Identität (``isotonic_decreasing`` kopiert ab Größe < 2).
        if boundary < law or stop - start < 2:
            continue
        chunk = paths[:, start:stop]
        if can_key_dedup:
            seg_days = day_codes[start:stop]
            first_d = int(seg_days[0])
            last_d = int(seg_days[-1])
            if first_d == last_d:
                keys = day_draws[:, first_d]
            elif last_d == first_d + 1 and bool(
                np.all((seg_days == first_d) | (seg_days == last_d))
            ):
                keys = day_draws[:, first_d] * max_draw_base + day_draws[:, last_d]
            else:
                keys = None
            if keys is not None:
                _, first_idx, inverse = np.unique(
                    keys, return_index=True, return_inverse=True
                )
                unique_rows = chunk[first_idx].copy()
                finite_mask = np.isfinite(unique_rows[0])
                if finite_mask.all():
                    unique_rows = _isotonic_decreasing_rows(unique_rows)
                elif np.array_equal(
                    np.isfinite(unique_rows),
                    np.broadcast_to(finite_mask, unique_rows.shape),
                ):
                    if finite_mask.any():
                        unique_rows[:, finite_mask] = _isotonic_decreasing_rows(
                            unique_rows[:, finite_mask]
                        )
                else:
                    for row in range(len(unique_rows)):
                        fm = np.isfinite(unique_rows[row])
                        if fm.any():
                            unique_rows[row, fm] = isotonic_decreasing(
                                unique_rows[row, fm]
                            )
                paths[:, start:stop] = unique_rows[inverse]
                continue
        # NaN als endlichen Stellvertreter kodieren: ``np.unique`` vergleicht
        # NaN != NaN und würde Zeilen mit identischem NaN-Muster (gleiche
        # Ziehung) nie zusammenführen — die Deduplizierung liefe sonst für
        # Segmente mit Nacht-/Schließzeiten ins Leere. Der Stellvertreter
        # kommt in echten Preisen/Residuen nicht vor und wird vor der
        # Projektion wieder zu NaN.
        dedup_input = np.where(np.isnan(chunk), np.inf, chunk)
        unique, inverse = np.unique(dedup_input, axis=0, return_inverse=True)
        unique[unique == np.inf] = np.nan
        if len(unique):
            mask = np.isfinite(unique)
            if np.all(mask == mask[0]):
                if mask[0].any():
                    unique[:, mask[0]] = _isotonic_decreasing_rows(unique[:, mask[0]])
            else:
                for row, fm in enumerate(mask):
                    if fm.any():
                        unique[row, fm] = isotonic_decreasing(unique[row, fm])
        paths[:, start:stop] = unique[inverse]
    return paths


def huber_fit(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Huber-IRLS über den numerisch stabilen Referenzpfad (``lstsq``).

    Jedes IRLS-Schritt löst das gewichtete Ausgleichsproblem mit
    ``np.linalg.lstsq`` (SVD) — das ist auch bei nahezu kollinearen
    Eingaben (z. B. konstantes ``jump_age = 168`` ohne beobachteten Sprung)
    die Minimum-Norm-Lösung und braucht keinen Sonderpfad. Der früher
    vorhandene Warm-Start/Cholesky-Zweig (Methode 1) ist ausgebaut: Er
    brachte im Benchmark keinen Speedup (0,983×) und zusätzliche
    Komplexität.
    """
    tol = 1e-8
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    for _ in range(30):
        residual = y - x @ beta
        scale = max(
            1.4826 * float(np.median(np.abs(residual - np.median(residual)))), 0.0005
        )
        weight = np.minimum(1.0, 1.345 * scale / np.maximum(np.abs(residual), 1e-12))
        root = np.sqrt(weight)
        updated = np.linalg.lstsq(x * root[:, None], y * root, rcond=None)[0]
        if np.max(np.abs(updated - beta)) < tol:
            return updated
        beta = updated
    return beta


# AR(2)-Stabilisierung (B0, Befund §5.12/M4): Yule-Walker aus lückenhaften
# Tripeln ist nicht garantiert stationär. Liegt eine Wurzel des
# charakteristischen Polynoms außerhalb von ``AR_STABILITY_RADIUS``, werden
# beide Koeffizienten um ``AR_SHRINK_FACTOR`` gestaucht — bis zu
# ``AR_SHRINK_MAX_STEPS`` Mal, danach fällt der Fit auf φ = 0 zurück. Vor B0
# geschah das stumm; jetzt zählt jeder Fit seine Stauch-Schritte
# (``ar_shrink_events``) und nennt den Grund eines Rückfalls.
AR_SHRINK_FACTOR = 0.9
AR_STABILITY_RADIUS = 0.98
AR_SHRINK_MAX_STEPS = 100
AR_MIN_TRIPLES = 30


def _ar2_detail(**overrides) -> dict:
    detail = {
        # Zahl der ×0,9-Schritte in diesem Fit (0 = Yule-Walker war stabil).
        "shrink_events": 0,
        # Grund, wenn φ = 0 zurückgegeben wurde; None = echter Fit.
        "fallback": None,
        # Zusammenhängende endliche Tripel, aus denen r0/r1/r2 kamen.
        "triples": 0,
        # Größter Wurzelbetrag vor bzw. nach dem Stauchen (None ohne Fit).
        "root_radius_raw": None,
        "root_radius": None,
        "shrink_factor": AR_SHRINK_FACTOR,
        "stability_radius": AR_STABILITY_RADIUS,
    }
    detail.update(overrides)
    return detail


def fit_ar2_detail(residual: np.ndarray) -> tuple[np.ndarray, dict]:
    """Yule-Walker using only contiguous valid triples, never across closures.

    Pairwise covariance estimates with missing observations need not be positive
    definite. Shrink coefficients toward zero until the recursion is stable.

    Liefert ``(phi, detail)``; ``detail`` (B0) zählt die Stauch-Schritte und
    benennt Rückfälle — die Zahlen selbst sind bitgleich zu ``fit_ar2`` vor
    0.56.0 (gleiche Reihenfolge, gleiche In-place-Multiplikation).
    """
    if len(residual) < 3:
        return np.zeros(2), _ar2_detail(fallback="too_few_points")
    triples = np.lib.stride_tricks.sliding_window_view(residual, 3)
    triples = triples[np.isfinite(triples).all(axis=1)]
    if len(triples) < AR_MIN_TRIPLES:
        return np.zeros(2), _ar2_detail(
            fallback="too_few_triples", triples=int(len(triples))
        )
    r0 = np.mean(triples**2)
    if r0 < 1e-12:
        return np.zeros(2), _ar2_detail(
            fallback="zero_variance", triples=int(len(triples))
        )
    r1 = np.mean((triples[:, 0] * triples[:, 1] + triples[:, 1] * triples[:, 2]) / 2)
    r2 = np.mean(triples[:, 0] * triples[:, 2])
    matrix = np.array([[r0, r1], [r1, r0]]) + np.eye(2) * r0 * 1e-6
    phi = np.linalg.solve(matrix, [r1, r2])
    detail = _ar2_detail(triples=int(len(triples)))
    for step in range(AR_SHRINK_MAX_STEPS):
        radius = float(np.max(np.abs(np.roots([1, -phi[0], -phi[1]]))))
        if step == 0:
            detail["root_radius_raw"] = radius
        if radius < AR_STABILITY_RADIUS:
            detail["shrink_events"] = step
            detail["root_radius"] = radius
            return phi, detail
        phi *= AR_SHRINK_FACTOR
    detail["shrink_events"] = AR_SHRINK_MAX_STEPS
    detail["fallback"] = "not_stabilised"
    return np.zeros(2), detail


def fit_ar2(residual: np.ndarray) -> np.ndarray:
    """Nur die Koeffizienten — Signatur wie vor B0 (Tests, analysis/)."""
    return fit_ar2_detail(residual)[0]


def seasonal_scale_detail(price: pd.Series, cfg: Config) -> dict:
    """MASE-Nenner mit ausgewiesenen Gründen für fehlende Anker (H5).

    Die saisonale Skala ist der mittlere absolute Abstand zum selben Slot des
    Vortags. Der Vortages-Anker wird über lokale Wanduhr minus einen Tag
    gebildet; an Zeitumstellungen existiert bzw. eindeutig ist diese Uhrzeit
    nicht (02:00–02:59 fehlt im Frühjahr, ist im Herbst doppelt). Solche
    Anker sind ``NaT`` und fallen aus dem Mittel — sichtbar ist bisher nur
    ein kleinerer Stichprobenumfang.

    Diese Funktion liefert deshalb neben der Skala die Zählung der fehlenden
    Anker. ``anchors_nat`` sind die Wanduhr-Fälle (Zeitumstellung), getrennt
    von ``anchors_outside`` (Anker liegt außerhalb der vorhandenen Reihe,
    z. B. am Reihenanfang). ``scale`` ist ``None``, wenn die Skala undefiniert
    ist — dann nennt ``reason`` den Grund, statt still ``None`` zu liefern.
    """
    local = price.index.tz_convert(cfg.timezone).tz_localize(None)
    previous = (
        (local - pd.Timedelta(days=1))
        .tz_localize(cfg.timezone, ambiguous="NaT", nonexistent="NaT")
        .tz_convert("UTC")
    )
    anchors_nat = int(previous.isna().sum())
    lagged = price.reindex(previous).to_numpy()
    available = np.isfinite(lagged)
    error = np.abs(price.to_numpy() - lagged)
    error = error[np.isfinite(error)]
    # ``reindex`` liefert auch für die NaT-Anker NaN — nicht doppelt zählen.
    anchors_outside = int((~available).sum()) - anchors_nat
    scale = float(error.mean()) if len(error) else 0.0
    if len(error) == 0:
        reason = "no_reference_points"
    elif scale <= 1e-8:
        reason = "constant_series"
    else:
        reason = None
    return {
        "scale": scale if reason is None else None,
        "points": int(len(error)),
        "anchors_nat": anchors_nat,
        "anchors_outside": anchors_outside,
        "reason": reason,
    }


def _residual_blocks(
    index: pd.DatetimeIndex,
    residual: np.ndarray,
    cfg: Config,
    *,
    day_codes: np.ndarray | None = None,
    slot_index: np.ndarray | None = None,
) -> np.ndarray:
    """Residuen-Tagesblöcke als (Tag, Slot)-Matrix (B16 a+c, bitgleich).

    (Tag, Slot) ist je Gitterpunkt eindeutig; die frühere
    ``pivot_table(aggfunc="median")`` reduzierte deshalb genau einen Wert
    je Zelle und verwarf NaN. Tagesschlüssel über ``factorize`` — die
    Auftretensreihenfolge ist chronologisch, weil das Raster sortiert ist
    (dieselbe Ziehreihenfolge wie die frühere ``strftime``-Sortierung).
    """
    codes = (
        day_codes
        if day_codes is not None
        else pd.factorize(index.tz_convert(cfg.timezone).normalize())[0]
    )
    s_idx = slot_index if slot_index is not None else slots(index, cfg)
    blocks = np.full((int(codes.max()) + 1, 288), np.nan)
    blocks[codes, s_idx] = residual
    return blocks


def _naive_profile(recent: pd.Series, cfg: Config) -> np.ndarray:
    """Letzter Wert je Slot des Vortags-Profils (B16 d, bitgleich).

    Stabiler Sortierindex + ``searchsorted`` statt
    ``groupby(…).agg(lambda g: g.iloc[-1])``: der letzte Gitterpunkt eines
    Slots ist sein zeitlich jüngster Wert.
    """
    recent_slots = slots(recent.index, cfg)
    order = np.argsort(recent_slots, kind="stable")
    sorted_slots = recent_slots[order]
    starts = np.searchsorted(sorted_slots, np.arange(288))
    ends = np.searchsorted(sorted_slots, np.arange(288), side="right")
    naive = np.full(288, np.nan)
    present = starts < ends
    naive[present] = recent.to_numpy()[order[ends[present] - 1]]
    return naive


def _profile_level(values: np.ndarray, slot_index: np.ndarray) -> np.ndarray:
    """Median je Tages-Slot (288) — das Zweitmodell (A10).

    Nicht-parametrisch: statt einer Sinusform wird der beobachtete
    Tagesverlauf je Slot genommen. Ein Slot ohne Beobachtung bleibt NaN —
    kein Auffüllen aus Nachbarstunden, sonst wäre das „Profil“ erfunden.

    Einmal stabil nach Slot sortiert, dann je Slot mit ``searchsorted`` die
    Grenzen bestimmen und den exakten Median aus den sortierten Werten
    nehmen — bitgleich zu ``np.nanmedian`` je Slot-Maske, aber ohne 288
    Boolean-Masken über das volle Fenster.
    """
    level = np.full(288, np.nan)
    present = ~np.isnan(values)
    if not present.any():
        return level
    s = slot_index[present]
    v = values[present]
    order = np.argsort(s, kind="stable")
    s_sorted = s[order]
    v_sorted = v[order]
    starts = np.searchsorted(s_sorted, np.arange(288))
    ends = np.searchsorted(s_sorted, np.arange(288), side="right")
    for slot in range(288):
        a = int(starts[slot])
        b = int(ends[slot])
        if a < b:
            chunk = np.sort(v_sorted[a:b])
            m = b - a
            half = m >> 1
            level[slot] = (
                chunk[half] if (m & 1) else 0.5 * (chunk[half - 1] + chunk[half])
            )
    return level


def ensemble_detail(
    adjusted: np.ndarray,
    harmonic: np.ndarray,
    profile: np.ndarray,
    residual_h: np.ndarray,
    residual_p: np.ndarray,
    phi_h: np.ndarray,
    phi_p: np.ndarray,
    window_days: int = VALIDATION_WINDOW_DAYS,
    *,
    level_h: np.ndarray | None = None,
    level_p: np.ndarray | None = None,
) -> dict:
    """Gewichte ∝ 1/MASE aus einem Validierungsfenster (A10, Konzept §3.2 M3).

    Verglichen wird die **Eine-Schritt-Prognose** (5 min im Voraus, AR(2)-
    Zustand aus den beiden Vorpunkten) beider Modelle auf den letzten
    ``window_days`` Trainingstagen; Nenner ist die saisonale Naive
    (derselbe Slot am Vortag) — damit ist es ein echter MASE, nicht nur ein
    MAE-Vergleich.

    ``level_h``/``level_p`` (Phase 2): Der Niveau-Zustand ΔL_τ, auf dem die
    übergebenen Restresiduen bereits bereinigt sind. Die Eine-Schritt-
    Prognose ist ``g + ΔL_τ + φ·e``; ohne die Niveau-Spalte wäre der
    Vergleich beider Kerne auf einer um das Niveau verschobenen Skala.

    Ausgewiesen wird alles, was das Gewicht trägt: MAE, MASE, Stichprobe und
    Fenster. Ist ein MASE nicht bestimmbar (zu wenig Daten, Naive konstant),
    trägt das Modell nichts bei — der Hauptpfad bleibt dann allein.
    """
    n = len(adjusted)
    empty = {
        "weights": {"harmonic_ar2": 1.0, "profile_ar2": 0.0},
        "mase": {"harmonic_ar2": None, "profile_ar2": None},
        "mae": {"harmonic_ar2": None, "profile_ar2": None},
        "n_eval": 0,
        "window_days": int(window_days),
        "method": "inverse_mase_one_step_validation",
        "horizon_weights": {
            "status": "not_estimated",
            "note": (
                "Gewichte je Horizont (24/72/168 h) gehören in den Rolling-"
                "Origin-Backtest. Der Fit kennt nur den Eine-Schritt-MASE."
            ),
            "24h": None,
            "72h": None,
            "168h": None,
        },
    }
    if n <= 288 + 2:
        return empty
    start = max(288, n - int(window_days) * 288)
    idx = np.arange(start, n)

    def errors(
        structure: np.ndarray,
        residual: np.ndarray,
        phi: np.ndarray,
        level: np.ndarray | None = None,
    ):
        base = structure[idx]
        if level is not None:
            base = base + np.asarray(level, dtype=float)[idx]
        prediction = base + phi[0] * residual[idx - 1] + phi[1] * residual[idx - 2]
        return np.abs(adjusted[idx] - prediction)

    naive = np.abs(adjusted[idx] - adjusted[idx - 288])
    usable = np.isfinite(adjusted[idx]) & np.isfinite(naive)
    if not usable.any():
        return empty
    scale = float(np.mean(naive[usable]))
    if not np.isfinite(scale) or scale <= 0:
        return empty
    errs = {
        "harmonic_ar2": errors(harmonic, residual_h, phi_h, level_h),
        "profile_ar2": errors(profile, residual_p, phi_p, level_p),
    }
    mae: dict[str, float | None] = {}
    mase: dict[str, float | None] = {}
    for name, err in errs.items():
        mask = usable & np.isfinite(err)
        if not mask.any():
            mae[name], mase[name] = None, None
            continue
        mae[name] = round(float(np.mean(err[mask])), 6)
        mase[name] = round(mae[name] / scale, 4)
    inverse = {
        name: (1.0 / value if value and value > 0 else 0.0)
        for name, value in mase.items()
    }
    total = sum(inverse.values())
    weights = (
        {name: round(value / total, 4) for name, value in inverse.items()}
        if total > 0
        else {"harmonic_ar2": 1.0, "profile_ar2": 0.0}
    )
    return {
        "weights": weights,
        "mase": mase,
        "mae": mae,
        "n_eval": int(mask_count(usable)),
        "window_days": int(window_days),
        "method": "inverse_mase_one_step_validation",
        "naive_mae": round(scale, 6),
        # B0: Streuung der Gewichte über das Fenster — reine Diagnose, die
        # veröffentlichten Gewichte oben bleiben die des Gesamtfensters.
        "weight_spread": ensemble_weight_spread(
            idx, n, errs["harmonic_ar2"], errs["profile_ar2"], naive, usable
        ),
        "horizon_weights": {
            "status": "not_estimated",
            "note": (
                "Gewichte je Horizont (24/72/168 h) gehören in den Rolling-"
                "Origin-Backtest. Der Fit kennt nur den Eine-Schritt-MASE."
            ),
            "24h": None,
            "72h": None,
            "168h": None,
        },
    }


# B0 (Befund M4): Blocklänge, über die die Ensemble-Gewichte einzeln
# nachgerechnet werden. 288 Slots = ein 24-h-Tag auf dem 5-Minuten-Raster,
# gezählt vom Fensterende rückwärts — bewusst Slot-Blöcke, keine Kalender-
# tage (an DST-Tagen wäre der Kalendertag 276/300 Slots lang; für eine
# Streuungs-Diagnose ist die Stunde Versatz unerheblich, und es braucht
# keine Zeitzone im Rechenkern).
ENSEMBLE_SPREAD_BLOCK_SLOTS = 288


def ensemble_weight_spread(
    idx: np.ndarray,
    n: int,
    err_h: np.ndarray,
    err_p: np.ndarray,
    naive: np.ndarray,
    usable: np.ndarray,
    block_slots: int = ENSEMBLE_SPREAD_BLOCK_SLOTS,
) -> dict:
    """Ensemble-Gewichtsstreuung (B0): dieselben inversen MASE-Gewichte wie
    ``ensemble_detail``, aber je 288-Slot-Block des Validierungsfensters.

    Der Befund (M4) nennt Gewichte von 0,51/0,49 „ohne Trennschärfe“ — ob
    das ein stabiles Unentschieden ist oder ein Mittel aus wild wechselnden
    Tagesgewinnern, sagt erst die Streuung. Ausgewiesen werden je Block das
    Harmonik-Gewicht (Profil = 1 − Harmonik), Standardabweichung, Spanne und
    die Zahl der Blöcke, in denen ein Kern vorn lag. Blöcke ohne
    auswertbaren Punkt oder ohne gültige Naive zählen nicht. Reine Diagnose:
    Nichts hiervon fließt in ``weights`` oder in die Prognose.
    """
    empty = {
        "block_slots": int(block_slots),
        "blocks": 0,
        "harmonic_per_block": [],
        "std": None,
        "min": None,
        "max": None,
        "range": None,
        "blocks_favouring": {"harmonic_ar2": 0, "profile_ar2": 0, "tie": 0},
    }
    if len(idx) == 0:
        return empty
    block_of = (n - 1 - np.asarray(idx)) // int(block_slots)
    per_block: list[float] = []
    favouring = {"harmonic_ar2": 0, "profile_ar2": 0, "tie": 0}
    for block in sorted(set(int(b) for b in block_of), reverse=True):
        in_block = block_of == block
        base = in_block & usable
        if not base.any():
            continue
        scale = float(np.mean(naive[base]))
        if not np.isfinite(scale) or scale <= 0:
            continue
        mase_h = mase_p = None
        mask_h = base & np.isfinite(err_h)
        mask_p = base & np.isfinite(err_p)
        if mask_h.any():
            mase_h = float(np.mean(err_h[mask_h])) / scale
        if mask_p.any():
            mase_p = float(np.mean(err_p[mask_p])) / scale
        inv_h = 1.0 / mase_h if mase_h and mase_h > 0 else 0.0
        inv_p = 1.0 / mase_p if mase_p and mase_p > 0 else 0.0
        total = inv_h + inv_p
        if total <= 0:
            continue
        w_h = inv_h / total
        per_block.append(round(w_h, 4))
        if abs(w_h - 0.5) < 0.005:
            favouring["tie"] += 1
        elif w_h > 0.5:
            favouring["harmonic_ar2"] += 1
        else:
            favouring["profile_ar2"] += 1
    if not per_block:
        return empty
    values = np.asarray(per_block, dtype=float)
    return {
        "block_slots": int(block_slots),
        "blocks": int(len(values)),
        "harmonic_per_block": per_block,
        "std": round(float(values.std()), 4),
        "min": round(float(values.min()), 4),
        "max": round(float(values.max()), 4),
        "range": round(float(values.max() - values.min()), 4),
        "blocks_favouring": favouring,
    }


def mask_count(mask: np.ndarray) -> int:
    """Anzahl nutzbarer Vergleichspunkte (Hilfsfunktion, keine Fachlogik)."""
    return int(np.count_nonzero(mask))


def compute_model_id(parts: dict) -> str:
    """Deterministische Fit-ID. Keine Wall-Clock, kein ``trained_at``.

    Kanonisches JSON (sortierte Schlüssel, ASCII, ``default=str``) über
    :data:`MODEL_ID_FIELDS`, mit :func:`engine.storage.json_safe` normalisiert
    plus den Interpreter-Versionen von numpy/pandas; Ausgabe ist
    ``"mid_" + sha256(...)[:24]``. Zwei Fits auf identischen Daten und
    identischem Cutoff liefern dieselbe ID — auch wenn ``trained_at``
    differiert.
    """
    bucket: dict = {}
    for field in MODEL_ID_FIELDS:
        if field == "identity":
            # Die Identität liegt im Fit als flache Felder (``series.identity()``).
            bucket[field] = {
                key: parts.get(key)
                for key in ("city", "station_id", "station_name", "fuel")
            }
        else:
            bucket[field] = parts.get(field)
    bucket["numpy_version"] = np.__version__
    bucket["pandas_version"] = pd.__version__
    payload = json.dumps(
        json_safe(bucket), sort_keys=True, ensure_ascii=True, default=str
    )
    return "mid_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def model_identity(model: dict) -> dict:
    """Liest ``model_id``/``model_version``/``trained_at``; Altbestand -> alle ``None``."""
    if not isinstance(model, dict):
        return {"model_id": None, "model_version": None, "trained_at": None}
    return {
        "model_id": model.get("model_id"),
        "model_version": model.get("model_version"),
        "trained_at": model.get("trained_at"),
    }


def _law_rise_mask(
    frame: pd.DataFrame,
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    diag_price=None,
) -> tuple[
    np.ndarray,
    pd.DatetimeIndex,
    np.ndarray,
    np.ndarray,
    pd.DatetimeIndex,
    pd.DatetimeIndex,
]:
    """Gemeinsame 12-Uhr-Maske für Fit und Offline-Diagnose.

    Die Rückgabe enthält die unregelmäßigen Intervalle sowie die Endpunkte und
    Rohwerte, damit die Diagnose dieselben Ereignisse auch als Tabelle ausgeben
    kann. ``index`` ist das Verfügbarkeitsraster; ``observed_at`` bleibt der
    tatsächliche Poll-Zeitpunkt.
    """
    index = pd.DatetimeIndex(index)
    if index.tz is None:
        index = index.tz_localize(cfg.timezone)
    local_index = index.tz_convert(cfg.timezone)
    local_norm = local_index.normalize()
    if diag_price is None:
        diag_price = (
            frame["price_raw"] if "price_raw" in frame.columns else frame["price"]
        )
    price_values = np.asarray(diag_price, dtype=float)
    finite = np.isfinite(price_values)
    if "observed_at" in frame.columns:
        observed_at = pd.DatetimeIndex(
            pd.to_datetime(frame["observed_at"], utc=True, errors="coerce")
        )
    else:
        observed_at = pd.DatetimeIndex([pd.NaT] * len(index))
    if len(index) <= 1:
        empty = np.asarray([], dtype=bool)
        return (
            empty,
            local_norm[:0],
            empty,
            price_values,
            index[:0],
            observed_at[:0],
        )
    both_finite = finite[1:] & finite[:-1]
    risen = price_values[1:] > price_values[:-1] + 0.01
    # Verfügbarkeit ist ceil, nicht der Poll-Zeitpunkt. Ein Intervall darf nur
    # dann als 12-Uhr-Sprung gelten, wenn beide tatsächlichen Poll-Zeiten
    # plausibel und geordnet sind.
    candidate = both_finite & risen
    valid_times = (
        observed_at[:-1].notna()
        & observed_at[1:].notna()
        & (observed_at[:-1] <= index[:-1])
        & (observed_at[1:] <= index[1:])
        & (observed_at[:-1] <= observed_at[1:])
    )
    if (candidate & ~valid_times).any():
        raise ValueError("12-Uhr-Diagnose: ungültige Beobachtungszeit")
    # Wanduhr-Mittag statt normalize()+12h: Auch an 23-/25-Stunden-Tagen liegt
    # die erlaubte Grenze wirklich bei lokaler 12:00 Uhr.
    noon = wall_clock_hour(local_index[1:]).tz_convert(index.tz)
    law = law_since_utc(cfg).tz_convert(index.tz)
    after_law = noon >= law
    # Nutze den tatsächlichen Poll, nicht das aufgerundete Raster:
    # Die Erhöhung muss bis 12:30 gesehen worden sein; ein langes
    # Intervall, das Mittag überspannt und erst abends endet, genügt nicht.
    in_noon_window = (observed_at[1:] >= noon - pd.Timedelta(minutes=5)) & (
        observed_at[1:] <= noon + pd.Timedelta(minutes=30)
    )
    irregular = np.asarray(candidate & after_law & ~in_noon_window)
    return (
        irregular,
        local_norm[1:],
        both_finite,
        price_values,
        index[1:],
        observed_at[1:],
    )


def law_rise_diagnostic(
    frame: pd.DataFrame,
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    diag_price=None,
) -> dict:
    """Zähler und 14-Tage-Profil mit exakt der Fit-Definition."""
    irregular, local_days, observed, *_ = _law_rise_mask(
        frame, index, cfg, diag_price=diag_price
    )
    return {
        "law_rise_outside_noon": int(irregular.sum()),
        "law_rise_profile": law_rise_profile(local_days, irregular, observed),
    }


def law_rise_events(
    frame: pd.DataFrame,
    index: pd.DatetimeIndex,
    cfg: Config,
    *,
    diag_price=None,
) -> list[dict]:
    """Einzelne unregelmäßige Anstiege für die read-only History-Diagnose."""
    (
        irregular,
        _local_days,
        _observed,
        price_values,
        end_index,
        observed_at,
    ) = _law_rise_mask(frame, index, cfg, diag_price=diag_price)
    events = []
    for position in np.flatnonzero(irregular):
        end = end_index[position]
        local = end.tz_convert(cfg.timezone)
        actual = observed_at[position]
        events.append(
            {
                "day": local.date().isoformat(),
                "time": local.strftime("%H:%M"),
                "delta_ct": round(
                    float(
                        (price_values[position + 1] - price_values[position]) * 100.0
                    ),
                    2,
                ),
                "grid_time": end.isoformat(),
                "observed_at": actual.isoformat() if pd.notna(actual) else None,
            }
        )
    return events


def fit(
    series: PriceSeries,
    origin,
    cfg: Config,
    *,
    ablation: Ablation | None = None,
) -> dict:
    """Fit am Cutoff. ``ablation`` ist ausschließlich Diagnose (siehe :class:`Ablation`).

    Ohne ``ablation`` (bzw. mit ``Ablation()``) ist das Ergebnis bitgleich zum
    Produktivpfad. Ein Ablations-Fit wird nie veröffentlicht.
    """
    plan = ablation or Ablation()
    # A1: Einmal pro Fit, ausschließlich zur Anzeige — nie Teil der
    # ``model_id`` (die wäre sonst bei jedem Lauf anders) und nie Teil
    # des Gate-Kontextes.
    trained_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    origin = utc_time(origin, cfg.timezone)
    if origin != origin.floor(f"{cfg.step_minutes}min"):
        raise ValueError("Fit-Cutoff muss auf dem 5-Minuten-Raster liegen.")
    nominal_start = calendar_before(origin, cfg.train_days, cfg)
    # B30: Bodenkante der 12-Uhr-Regel. Intraday-Struktur (Harmonische,
    # Mittags-Schritt, Slot-Profil) lernt nur aus Beobachtungen **ab**
    # ``price_law_local``: Vor dem Gesetz lag das Tagestief am Abend, danach
    # im Vormittag (docs/archiv/README.md — 12-Uhr-Regel-Befund 18.09.2026 §2, nicht im Bestand) — ein Fenster über beide
    # Rechtslagen mittet zwei Tagesrhythmen zu einem, den es nie gab.
    # Reicht der Nach-Gesetz-Bestand nicht für ``min_train_days``, scheitert
    # der Fit mit Grund, statt still den alten Rhythmus mitzulernen.
    law = law_since_utc(cfg)
    start = max(nominal_start, law.floor(f"{cfg.step_minutes}min"))
    law_floor_active = start > nominal_start
    if law_floor_active:
        window = series.frame.index
        excluded = (window >= nominal_start) & (window < start)
        pre_law_points = int(series.frame.loc[excluded, "price"].notna().sum())
    else:
        pre_law_points = 0
    # Reindex to the full training range so trailing outages reset AR state.
    index = pd.date_range(
        start, origin, freq=f"{cfg.step_minutes}min", inclusive="left"
    )
    frame = series.frame.reindex(index)
    price, regime_alignment = align_training(
        series.frame.price, index, origin, cfg, series.fuel
    )
    valid = price.notna().to_numpy()
    drift = market_drift(price, origin, cfg)
    # Lokales Raster einmal bauen und weiterreichen (``features``, ``slots``,
    # ``level_gap``, ``_day_blocks``): die frühere Variante konvertierte je
    # Aufruf neu und boxte dabei Millionen von ``pd.Timestamp``-Objekten.
    local_index = index.tz_convert(cfg.timezone)
    local_norm = local_index.normalize()
    days = local_norm[valid].nunique()
    if days < cfg.min_train_days or valid.sum() < cfg.min_train_days * 24:
        raise ValueError(
            f"{series.station_id}: nur {days} nutzbare Tage mit "
            f"{int(valid.sum())} offenen 5-Minuten-Preisen in "
            f"{cfg.train_days} Tagen; mindestens {cfg.min_train_days} Tage "
            f"mit {cfg.min_train_days * 24} Punkten erforderlich."
            + (
                f" Der Trainingsbeginn ist die 12-Uhr-Bodenkante "
                f"{start.isoformat()} — Beobachtungen davor beschreiben die "
                f"Rechtslage vor dem Gesetz ({pre_law_points} ausgeblendet)."
                if law_floor_active
                else ""
            )
        )
    base = features(index, cfg, local=local_index)
    jump_train = jump_age_hours(price)
    x = np.column_stack([base, jump_train])
    price_values = price.to_numpy()
    observed_prices = price_values[valid]
    flat_price = bool(np.all(observed_prices == observed_prices[0]))
    # Gepoolter Feiertags-Dummy (Konzept §3.2): Der Koeffizient kommt aus
    # einem bis zu einem Jahr breiten Fenster, nicht aus dem 42-Tage-Fit —
    # 0–1 Feiertage je 6 Wochen wären dort unidentifizierbar. Ohne Subdiv,
    # ohne Paket oder ohne Feiertag im Pool bleibt der Beitrag ehrlich 0.
    subdiv = (cfg.city_subdivs or {}).get(series.city)
    holiday_beta = 0.0
    holiday_source = "none"
    holiday_pool_days = 0
    hol_train, holiday_source = holiday_flags(index, subdiv, cfg.timezone)
    if flat_price:
        # Ein älterer Feiertagspool darf einem konstanten Trainingsfenster
        # keine künstlichen Niveauwechsel und Bootstrap-Residuen aufprägen.
        holiday_source = "none"
    if holiday_source != "none":
        pool_start = max(
            calendar_before(origin, cfg.holiday_pool_days, cfg),
            series.frame.index.min(),
        )
        pool_index = pd.date_range(
            pool_start, origin, freq=f"{cfg.step_minutes}min", inclusive="left"
        )
        pool_frame = series.frame.reindex(pool_index)
        # Der Pool reicht bis zu ein Jahr zurück und damit über mehrere
        # Steuerschritte. Ohne Angleichung trüge der Feiertags-Koeffizient den
        # Tankrabatt: Fast alle Feiertage im Mai und Juni 2026 lagen darin.
        pool_aligned, _ = align_regime_levels(
            pool_frame.price, origin, cfg, series.fuel
        )
        pool_price = pool_aligned.to_numpy()
        pool_valid = pool_aligned.notna().to_numpy()
        if pool_valid.sum() >= cfg.min_train_days * 24:
            hol_pool, _ = holiday_flags(pool_index, subdiv, cfg.timezone)
            if hol_pool.sum() > 0:
                x_pool = np.column_stack([features(pool_index, cfg), hol_pool])
                pool_beta = huber_fit(x_pool[pool_valid], pool_price[pool_valid])
                holiday_beta = float(pool_beta[12])
                holiday_pool_days = (
                    origin.tz_convert(cfg.timezone).normalize()
                    - pool_start.tz_convert(cfg.timezone).normalize()
                ).days + 1
        else:
            holiday_source = "none"
    adjusted = price_values - holiday_beta * hol_train
    if flat_price:
        # Reines Stationsniveau, keine numerischen Kurven aus einem
        # rangdefizienten Fit (insbesondere Intercept vs. Sprung-Alter).
        beta = np.zeros(x.shape[1], dtype=float)
        beta[0] = observed_prices[0]
    else:
        beta = huber_fit(x[valid], adjusted[valid])
    residual = adjusted - x @ beta
    # A10: Zweitmodell „profile_ar2“ — Tagesprofil je Slot (Median) statt
    # Harmonischer, sonst dieselbe Kette (Holiday-Bereinigung, AR(2),
    # Tagesblock-Bootstrap). Es ist bewusst **nicht** eine zweite Variante
    # derselben Sinusform, sondern ein anderer Modellkern (Konzept §3.2 M3).
    slot_train = slots(index, cfg, local=local_index)
    day_codes_train = pd.factorize(local_norm)[0]
    profile_level = _profile_level(adjusted, slot_train)
    profile_structure = profile_level[slot_train]
    profile_residual = adjusted - profile_structure
    # Phase 2: Tagesform g(s) und Niveau ΔL_t werden getrennt geschätzt. Der
    # AR(2)-Fit und die Bootstrap-Blöcke arbeiten ausschließlich auf den
    # **niveau-bereinigten Restresiduen** eτ = rτ − ΔL_τ; sonst käme ein
    # historischer Niveau-Drift auf dem bereits niveau-korrigierten Pfad ein
    # zweites Mal an. ``legacy`` fit das frühere, unbereinigte Modell
    # (A/B-Backtest und Regressionsanker).
    # Ein Ablations-Fit ohne Niveau-Anker muss **denselben** Fit rechnen wie
    # ``Config(level_anchor="legacy")`` — inklusive unbereinigter Residuen,
    # unbereinigter Tagesblöcke und ohne Offsets. Nur den Punktpfad in
    # ``predict`` umzuschalten wäre ein anderer Vergleich.
    anchor_mode = level_anchor_mode(cfg)
    if anchor_mode == "adaptive" and not plan.level_anchor:
        anchor_mode = "legacy"
    if anchor_mode == "adaptive":
        level_h = adaptive_level_detail(
            residual, index, origin, cfg, local_index=local_index
        )
        level_p = adaptive_level_detail(
            profile_residual, index, origin, cfg, local_index=local_index
        )
    else:
        level_h = _level_detail_disabled(len(index), "legacy_config")
        level_p = _level_detail_disabled(len(index), "legacy_config")
    # AR(2) lernt auf dem **kontinuierlichen** Rest eτ = rτ − ΔL_τ (jede
    # Beobachtung rechnet gegen den Zustand von damals), der Tagesblock-
    # Bootstrap dagegen auf der **tagesweise** bereinigten Profilabweichung
    # r − Median(ΔL_τ am selben Tag). Grund: Die Blöcke dürfen den
    # Tages-Niveauunterschied nicht mitbringen (er würde auf dem bereits
    # niveau-korrigierten Pfad doppelt zählen), die *Unsicherheit* über das
    # künftige Tagesniveau bleibt aber real — sie wird als eigener,
    # zentrierter Baustein ``level_offsets`` je gezogenem Tag mitgezogen
    # (``predict``), statt in den Residuen versteckt zu sein.
    rest_h = residual - level_h["trace"]
    rest_p = profile_residual - level_p["trace"]
    # B56: Kalendertage je Tagescode für den Rampen-Zweig der Offsets
    # (``local_norm`` läuft chronologisch über das volle Trainingsraster,
    # die Codes sind seine Faktorisierung in derselben Reihenfolge).
    day_dates_train = local_norm.unique()
    day_level_h, offsets_h = _daily_level_offsets(
        level_h["trace"],
        day_codes_train,
        cfg,
        day_dates=day_dates_train,
        fuel=series.fuel,
    )
    day_level_p, offsets_p = _daily_level_offsets(
        level_p["trace"],
        day_codes_train,
        cfg,
        day_dates=day_dates_train,
        fuel=series.fuel,
    )
    block_source_h = residual - day_level_h[day_codes_train]
    block_source_p = profile_residual - day_level_p[day_codes_train]
    if anchor_mode != "adaptive":
        block_source_h = residual
        block_source_p = profile_residual
        offsets_h = np.zeros(int(day_codes_train.max()) + 1, dtype=float)
        offsets_p = np.zeros(int(day_codes_train.max()) + 1, dtype=float)
    phi, ar_detail_h = fit_ar2_detail(rest_h)
    # [epsilon(t-1), epsilon(t-2)] at the forecast origin. No stale carryover.
    # B0: Der stille Zustands-Reset (Lücke direkt vor dem Cutoff → AR startet
    # bei 0) wird als ``state_reset`` ausgewiesen (Befund §5.12: ohne die
    # letzten beiden Residuen läuft die AR-Korrektur die ersten Stunden leer).
    # Phase 2: Das Niveau wird **nicht** mit zurückgesetzt — sein Zustand läuft
    # über Datenlücken weiter und klingt nur mit dem Alter der letzten
    # Beobachtung ab (``adaptive_level_detail``).
    ar_state_reset = not bool(np.isfinite(rest_h[-2:]).all())
    state = rest_h[-2:][::-1] if not ar_state_reset else np.zeros(2)
    profile_phi, ar_detail_p = fit_ar2_detail(rest_p)
    profile_state_reset = not bool(np.isfinite(rest_p[-2:]).all())
    profile_state = rest_p[-2:][::-1] if not profile_state_reset else np.zeros(2)
    profile_blocks = _residual_blocks(
        index,
        block_source_p,
        cfg,
        day_codes=day_codes_train,
        slot_index=slot_train,
    )
    # P1/Phase 2: Die frühere Tages-Lücke bleibt als Messgröße im Artefakt
    # (Vergleichbarkeit, Diagnose); wirksam ist sie nur im Modus ``legacy``.
    drift["level_gap_eur"] = {
        "harmonic_ar2": level_gap(residual, index, origin, cfg, local_days=local_norm),
        "profile_ar2": level_gap(
            profile_residual, index, origin, cfg, local_days=local_norm
        ),
    }
    drift["level_anchor"] = anchor_mode
    # Feinschliff Phase 2: Streuung der Intraday-Niveau-Drift, robust aus den
    # historischen Niveau-Änderungen geschätzt. Sie wirkt **nur** auf die
    # Bootstrap-Pfade (``predict``) und nur im adaptiven Modus; der Punktpfad
    # q50 bleibt unverändert. Im Legacy-Modus wird nichts geschätzt — dort
    # trägt der unbereinigte Tagesblock die Niveau-Unsicherheit wie bisher.
    if anchor_mode == "adaptive":
        # Der Drift-Boden ist ein eigener Ablationsschalter: ``drift_floor=False``
        # lässt eine gemessene MAD von 0 als 0 stehen, statt sie auf
        # 0,4 ct/L zu heben. Produktiv bleibt es beim Boden.
        drift_floor = LEVEL_DRIFT_SIGMA_MIN_EUR if plan.drift_floor else 0.0
        drift["level_drift_sigma_eur"] = {
            "harmonic_ar2": level_drift_sigma(
                level_h["trace"],
                index,
                cfg,
                local_index=local_index,
                flat_price=flat_price,
                floor_eur=drift_floor,
            ),
            "profile_ar2": level_drift_sigma(
                level_p["trace"],
                index,
                cfg,
                local_index=local_index,
                flat_price=flat_price,
                floor_eur=drift_floor,
            ),
            "method": "robust_mad_six_hour_level_change",
        }
    drift["level_offsets_eur"] = {
        "harmonic_ar2": [round(float(value), 6) for value in offsets_h],
        "profile_ar2": [round(float(value), 6) for value in offsets_p],
        "method": "daily_level_offsets_centered_median_zero",
        "steps": LEVEL_OFFSETS_METHOD if anchor_mode == "adaptive" else None,
        "n_days": int(len(offsets_h)),
    }
    drift["adaptive_level_eur"] = {
        "harmonic_ar2": {
            key: value for key, value in level_h.items() if key != "trace"
        },
        "profile_ar2": {key: value for key, value in level_p.items() if key != "trace"},
    }
    ensemble = ensemble_detail(
        adjusted,
        x @ beta,
        profile_structure,
        rest_h,
        rest_p,
        phi,
        profile_phi,
        level_h=level_h["trace"],
        level_p=level_p["trace"],
    )
    # B16(a)+(c): Residuen-Tagesblöcke als direkte (Tag, Slot)-Index-Zuweisung
    # statt pivot_table(aggfunc="median") — bitgleich, siehe _residual_blocks.
    # Phase 2: gezogen werden die niveau-bereinigten Restresiduen.
    blocks = _residual_blocks(
        index,
        block_source_h,
        cfg,
        day_codes=day_codes_train,
        slot_index=slot_train,
    )
    # Previous local day's observed profile, repeated for multi-day outlooks.
    # Missing night hours remain missing; no fallback disguised as a naive.
    # B16(d): letzter Wert je Slot statt groupby(…).agg(lambda g: g.iloc[-1]).
    last_day = calendar_before(origin, 1, cfg)
    recent = price.loc[price.index >= last_day]
    naive = _naive_profile(recent, cfg)
    # 12-Uhr-Regel als Datenqualitäts-Signal: derselbe Code wie in der
    # read-only History-Diagnose. Der Zähler liest weiterhin die
    # vor-Hampel-Beobachtungen (``price_raw``), damit Artefakt-Filterung die
    # Anstiegsflanke nicht unsichtbar macht.
    diag_price = frame["price_raw"] if "price_raw" in frame.columns else price
    rise = law_rise_diagnostic(frame, index, cfg, diag_price=diag_price)
    irregular_rises = rise["law_rise_outside_noon"]
    rise_profile = rise["law_rise_profile"]
    last_observation = frame.observed_at.dropna()
    ew_half_life = getattr(cfg, "bootstrap_ew_half_life_days", None)
    interval_method = (
        "residual_day_bootstrap_ew_uncalibrated"
        if ew_half_life
        else "residual_day_bootstrap_uncalibrated"
    )
    # H5: Die saisonale Skala weist ihre fehlenden Vortages-Anker aus. An
    # Zeitumstellungen sind das Wanduhr-Fälle (``anchors_nat``) — sie bleiben
    # aus dem Mittel, statt still die Stichprobe zu verkleinern.
    scale_detail = seasonal_scale_detail(price, cfg)
    model = {
        "schema_version": SCHEMA_VERSION,
        "model": "harmonic_ar2",
        **series.identity(),
        "config": cfg.to_dict(),
        # P1: gedämpfter Mehr-Tages-Drift (optional; fehlt bei Altartefakten = 0).
        "market_drift": drift,
        "origin": origin.isoformat(),
        "training_start": start.isoformat(),
        # Je Regime-Kante im Fenster: gemessener Schritt, angeglichen ja/nein.
        "regime_alignment": regime_alignment,
        "training_end_exclusive": origin.isoformat(),
        "last_observation": last_observation.iloc[-1].isoformat()
        if len(last_observation)
        else None,
        "training_days": int(days),
        "training_points": int(valid.sum()),
        "status_known_fraction": float(frame.loc[price.notna(), "status_known"].mean()),
        "law_rise_outside_noon": int(irregular_rises),
        # Relativer Tagesbezug der letzten 14 Tage: Der absolute Zähler oben
        # wächst mit dem Trainingsfenster und taugt nicht als Schwelle.
        "law_rise_profile": rise_profile,
        # B30: Bodenkante der 12-Uhr-Regel im Fit — wirksamer Beginn, ob sie
        # gegriffen hat und wie viele Beobachtungen sie ausgeblendet hat.
        # ``law_floor_active`` ist heute (Fenster 42 Tage, Gesetz seit
        # 01.04.2026) durchgehend False: Die Kante ist eine Garantie, keine
        # Reparatur — sichtbar statt behauptet.
        "law_floor": law.isoformat(),
        "law_floor_active": bool(law_floor_active),
        "pre_law_points_excluded": int(pre_law_points),
        "beta": beta,
        # Schema 2 (Konzept §3.2): Feiertagseffekt gepoolt geschätzt (γ),
        # Sprung-Hazard als Feature (Zeit seit letztem Sprung, gedeckelt).
        "holiday_beta": holiday_beta,
        "holiday_subdiv": subdiv.strip().upper() if subdiv else None,
        "holiday_source": holiday_source,
        "holiday_pool_days": holiday_pool_days,
        "jump_age_hours": float(jump_train[-1]) if len(price) else JUMP_AGE_CAP_HOURS,
        "jump_age_cap_hours": JUMP_AGE_CAP_HOURS,
        "jump_threshold_eur": JUMP_THRESHOLD_EUR,
        "ar_phi": phi,
        "ar_state": state,
        # B0 (Befund Teil 4): Was bisher stumm geschah, steht im Artefakt —
        # Stauch-Schritte der AR(2)-Stabilisierung je Kern, Rückfallgrund,
        # Wurzelradius und der Zustands-Reset am Cutoff. ``ar_shrink_events``
        # ist der flache Zähler des Hauptkerns (Name aus dem Befund).
        "ar_shrink_events": int(ar_detail_h["shrink_events"]),
        "ar_state_reset": bool(ar_state_reset),
        "ar_detail": {
            "harmonic_ar2": {**ar_detail_h, "state_reset": bool(ar_state_reset)},
            "profile_ar2": {
                **ar_detail_p,
                "state_reset": bool(profile_state_reset),
            },
        },
        "residual_blocks": blocks,
        # A10: Zweitmodell samt Gewichten (Konzept §3.2 M3). Fehlen die
        # Felder (Alt-Artefakt), rechnet predict allein mit dem Hauptpfad.
        "profile_level": profile_level,
        "profile_phi": profile_phi,
        "profile_state": profile_state,
        "profile_blocks": profile_blocks,
        "ensemble": ensemble,
        "naive_profile": naive,
        "mase_scale": scale_detail["scale"],
        "mase_scale_detail": scale_detail,
        "interval_method": interval_method,
        # B2: Ein frisch gefittetes Modell kennt noch keine zeitlich getrennte
        # PIT-Kurve. Der Modell-Lauf hängt nur eine im *vorigen* Backtest
        # abgenommene Kurve an; bis dahin bleibt dies explizit unkalibriert.
        "calibration": {
            "schema_version": 1,
            "method": "isotonic_pit_quantile_recalibration",
            "enabled": False,
            "status": "not_available",
            "by_horizon": {},
        },
        "calibrated": False,
        "decision_ready": False,
        # A1: Modellstand-Identität für Historie/Anzeige. ``model_id`` wird
        # aus dem Fit-Inhalt gerechnet (ohne diese drei Felder selbst);
        # ``contract_id`` bleibt die einzige Kohorten-Identität.
        "model_version": MODEL_VERSION,
        "trained_at": trained_at,
    }
    if not plan.is_default():
        # Reine Provenienz des Diagnose-Fits: bewusst **nicht** in
        # ``MODEL_ID_FIELDS``, weil ``model_id`` die veröffentlichte
        # Fit-Identität ist und Ablations-Fits nie publiziert werden.
        model["ablation"] = plan.to_dict()
    model["model_id"] = compute_model_id(model)
    return model


def validate_model(model: dict) -> Config:
    # Schema 3 ergänzt ausschließlich die optionale, aus früheren PITs
    # gelernte Kalibrierung. Schema-2-Artefakte bleiben lesbar und sind per
    # Definition unkalibriert — ein Refit ist dafür nicht nötig.
    # A1: ``model_id``/``model_version``/``trained_at`` sind reine
    # Zusatzfelder (Anzeige/Historie) — Altmodelle ohne sie bleiben gültig,
    # unbekannte Zusatzfelder werden toleriert.
    schema = model.get("schema_version")
    if schema not in (2, SCHEMA_VERSION) or model.get("model") != "harmonic_ar2":
        raise ValueError("Unbekannte Modell-/Artefakt-Version; neu fitten.")
    cfg = Config(**model["config"])
    for key, shape in (("beta", (13,)), ("ar_phi", (2,)), ("ar_state", (2,))):
        value = np.asarray(model[key], dtype=float)
        if value.shape != shape or not np.isfinite(value).all():
            raise ValueError(f"Ungültiger Modellzustand: {key}.")
    for key in (
        "holiday_beta",
        "holiday_subdiv",
        "holiday_source",
        "holiday_pool_days",
        "jump_age_hours",
        "jump_age_cap_hours",
        "jump_threshold_eur",
    ):
        if key not in model:
            raise ValueError(
                f"Modell-Feld '{key}' fehlt — Schema 1-Artefakt, neu fitten."
            )
    if not np.isfinite(float(model["holiday_beta"])):
        raise ValueError("Ungültiger Modellzustand: holiday_beta.")
    if not np.isfinite(float(model["jump_age_hours"])):
        raise ValueError("Ungültiger Modellzustand: jump_age_hours.")
    if not isinstance(model["holiday_source"], str):
        raise ValueError("Ungültiger Modellzustand: holiday_source.")
    phi = np.asarray(model["ar_phi"], dtype=float)
    if np.max(np.abs(np.roots([1, -phi[0], -phi[1]]))) >= 1:
        raise ValueError("Instabile AR-Koeffizienten im Artefakt.")
    blocks = np.asarray(model["residual_blocks"], dtype=float)
    if (
        blocks.ndim != 2
        or blocks.shape[1] != 288
        or not 1 <= len(blocks) <= cfg.train_days + 1
    ):
        raise ValueError("Ungültige Residuen-Tagesblöcke.")
    naive = np.asarray(model["naive_profile"], dtype=float)
    if naive.shape != (288,) or np.isinf(naive).any() or np.isinf(blocks).any():
        raise ValueError("Ungültiges saisonales Profil.")
    origin = utc_time(model["origin"], cfg.timezone)
    if origin != origin.floor(f"{cfg.step_minutes}min"):
        raise ValueError("Modell-Cutoff liegt nicht auf dem 5-Minuten-Raster.")
    if utc_time(model["training_start"], cfg.timezone) >= origin:
        raise ValueError("Ungültiger Trainingsbeginn.")
    if model.get("last_observation") and utc_time(model["last_observation"]) >= origin:
        raise ValueError("Beobachtung darf nicht nach dem Trainings-Cutoff liegen.")
    if utc_time(model["training_end_exclusive"], cfg.timezone) != origin:
        raise ValueError("Inkonsistenter Trainings-Cutoff.")
    calibrated = model.get("calibrated", False)
    if not isinstance(calibrated, bool):
        raise ValueError("Ungültiger Kalibrierungsstatus im Artefakt.")
    if model.get("decision_ready") is not False:
        raise ValueError("Die M7-Freigabe liegt im Advice-Ledger, nicht im Modell.")
    if schema == 2:
        if calibrated:
            raise ValueError("Schema-2-Artefakte dürfen nicht als kalibriert gelten.")
        return cfg
    from .calibration import calibration_active

    envelope = model.get("calibration")
    if not isinstance(envelope, dict):
        raise ValueError("Schema-3-Artefakt ohne Kalibrierungsstatus.")
    if calibrated != calibration_active(envelope):
        raise ValueError("Kalibrierungsstatus und PIT-Kurve sind inkonsistent.")
    return cfg


def with_calibration(model: dict, envelope: dict) -> dict:
    """Hängt eine geprüfte B2-Kurve an ein Modell, ohne den Fit zu verändern."""
    from .calibration import calibration_active

    out = dict(model)
    out["schema_version"] = SCHEMA_VERSION
    out["calibration"] = dict(envelope)
    out["calibrated"] = calibration_active(envelope)
    # Die Kurve korrigiert die Verteilung; die Produktfreigabe bleibt M7.
    out["decision_ready"] = False
    return out


# A11: gemeinsamer Tages-Uniform. B3: Day-Pair-Uniform (anderer Salz, damit
# ein ausgeschaltetes Day-Pair die A11-Ziehung bitgleich lässt).
SHARED_DRAW_SALT = 0xA11
DAY_PAIR_SALT = 0xD2B3


def shared_day_uniforms(
    cfg: Config,
    hours: int,
    day_position: int,
    samples: int | None = None,
    salt: int = SHARED_DRAW_SALT,
) -> np.ndarray:
    """Gemeinsame Ziehungs-Zufallszahlen eines Tagesblocks (A11).

    Konzept §4.2: Der Marktgleichlauf darf nicht wegkorreliert werden.
    ``P_lohnt`` (F2) vergleicht zwei Stationen — zieht jede Station ihre
    Tagesblöcke unabhängig, fällt der gemeinsame Markt aus der Differenz
    heraus und die Wahrscheinlichkeit wird zu selbstsicher.

    Statt eines gemeinsamen Zustands (der im Prozess-Pool nicht überlebt)
    steht hier eine **ableitbare** Zahlenfolge: gleicher Samen, gleicher
    Horizont, gleiche Tagesposition → identische Zufallszahlen in jedem
    Prozess. Jede Station bildet sie über ihre **eigene** Verteilung ab
    (comonotone Kopplung): ein „teurer Tag“ der gezogenen Zahl trifft alle
    Stationen gleichzeitig.

    ``salt`` trennt A11 (Einzel-Tag) von B3 (Day-Pair). Default bleibt
    ``SHARED_DRAW_SALT``, damit Aufrufer ohne Day-Pair bitgleich zu 0.57 sind.
    """
    samples = int(samples or cfg.bootstrap_samples)
    seed = np.random.SeedSequence(
        [int(cfg.seed), int(hours), int(day_position), int(salt)]
    )
    return np.random.default_rng(seed).random(samples)


def blocks_from_uniform(
    uniform: np.ndarray, n_blocks: int, weights: np.ndarray | None = None
) -> np.ndarray:
    """Tagesblock-Indizes aus gemeinsamen Zufallszahlen (A11).

    Gleichverteilte Ziehung ohne Gewichte, sonst Inversion der
    kumulierten Gewichte (Issue-46-Halbwertszeit). Das Ergebnis liegt
    immer in ``[0, n_blocks)``.
    """
    if n_blocks <= 0:
        raise ValueError("Keine Tagesblöcke zum Ziehen vorhanden.")
    if weights is None:
        indexes = np.floor(np.asarray(uniform, dtype=float) * n_blocks).astype(int)
    else:
        cumulative = np.cumsum(np.asarray(weights, dtype=float))
        indexes = np.searchsorted(
            cumulative, np.asarray(uniform, dtype=float), side="right"
        )
    return np.clip(indexes, 0, n_blocks - 1)


def _regime_break_dates(cfg: Config, fuel: str | None = None) -> set[str]:
    """Lokale Kalendertage mit deklarierter Regime-Kante (R2/B3)."""
    out: set[str] = set()
    timezone = getattr(cfg, "timezone", "Europe/Berlin")
    for entry in getattr(cfg, "regimes", ()) or ():
        if not isinstance(entry, dict):
            continue
        announced = entry.get("announced_local")
        if not announced:
            continue
        kind_fuel = entry.get("fuel")
        if kind_fuel and fuel and str(kind_fuel).lower() != str(fuel).lower():
            continue
        try:
            stamp = pd.Timestamp(announced)
            if stamp.tzinfo is None:
                stamp = stamp.tz_localize(timezone)
            out.add(stamp.tz_convert(timezone).strftime("%Y-%m-%d"))
        except (TypeError, ValueError):
            continue
    return out


def _training_block_dates(model: dict, cfg: Config) -> np.ndarray | None:
    """Kalendertage der Residuen-Blöcke — dieselbe Reihenfolge wie im Fit."""
    try:
        start = utc_time(model["training_start"], cfg.timezone)
        origin = utc_time(model["origin"], cfg.timezone)
    except (KeyError, ValueError, TypeError):
        return None
    # Direkt über das Tagesraster statt über das 5-Minuten-Raster: dieselbe
    # chronologische Folge lokaler Kalendertage (``start``/``origin`` liegen
    # beide auf dem 5-Minuten-Raster, der letzte trainierte Schritt ist
    # ``origin - step_minutes``), aber ohne ~12.000 Zeilen zu formatieren.
    local_start = start.tz_convert(cfg.timezone).normalize()
    last_step = (
        (origin - pd.Timedelta(minutes=cfg.step_minutes))
        .tz_convert(cfg.timezone)
        .normalize()
    )
    if last_step < local_start:
        return None
    days = pd.date_range(
        local_start.tz_localize(None), last_step.tz_localize(None), freq="D"
    )
    return np.asarray(days.strftime("%Y-%m-%d"))


def _day_pair_starts(
    n_blocks: int, block_dates: np.ndarray | None, break_dates: set[str]
) -> np.ndarray:
    """Start-Indizes erlaubter aufeinanderfolgender Trainings-Tage.

    Paar ``s`` zieht Blöcke ``(s, s+1)``. Liegt die Regime-Kante auf dem
    späteren Tag, wäre das Paar über den Bruch gezogen (R2) — es fällt
    heraus. Ohne gültiges Paar fällt der Aufrufer auf unabhängige Tage.
    """
    if n_blocks < 2:
        return np.empty(0, dtype=int)
    starts = np.arange(n_blocks - 1, dtype=int)
    if block_dates is None or len(block_dates) != n_blocks or not break_dates:
        return starts
    keep = []
    for start in starts:
        later = str(block_dates[start + 1])
        if later not in break_dates:
            keep.append(int(start))
    return np.asarray(keep, dtype=int)


def _stratified_antithetic_uniforms(
    n_samples: int, rng: np.random.Generator
) -> np.ndarray:
    """Geschichtete antithetische Gleichverteilungs-Züge auf ``[0, 1)``.

    Für gerade ``2m`` Ziehungen werden ``m`` geschichtete Punkte
    ``u_k = (k + ε_k) / m`` mit ``1 - u_k`` gepaart und permutiert —
    exakte Gleichverteilungs-Marginalen mit negativer Paarkovarianz zur
    Monte-Carlo-Varianzreduktion bei kleineren ``B``.
    """
    if n_samples <= 0:
        return np.empty(0, dtype=float)
    half = n_samples // 2
    if half == 0:
        return rng.random(n_samples)
    base = (np.arange(half, dtype=float) + rng.random(half)) / float(half)
    paired = np.concatenate([base, np.clip(1.0 - base, 0.0, 1.0 - 1e-16)])
    if n_samples & 1:
        paired = np.concatenate([paired, rng.random(1)])
    return rng.permutation(paired)


def _sample_block_indexes(
    n_choices: int,
    n_samples: int,
    weights: np.ndarray | None,
    *,
    rng,
    shared: bool,
    cfg: Config,
    hours: int,
    position: int,
    salt: int,
    antithetic: bool = False,
) -> np.ndarray:
    """Eine Ziehung aus ``n_choices`` (Tage oder Paar-Starts)."""
    if n_choices <= 0:
        raise ValueError("Keine Blöcke zum Ziehen vorhanden.")
    if shared:
        if antithetic:
            seed = np.random.SeedSequence(
                [int(cfg.seed), int(hours), int(position), int(salt)]
            )
            uniform = _stratified_antithetic_uniforms(
                n_samples, np.random.default_rng(seed)
            )
        else:
            uniform = shared_day_uniforms(
                cfg, hours, position, samples=n_samples, salt=salt
            )
        return blocks_from_uniform(uniform, n_choices, weights)
    if antithetic:
        uniform = _stratified_antithetic_uniforms(n_samples, rng)
        return blocks_from_uniform(uniform, n_choices, weights)
    if weights is None:
        return rng.integers(0, n_choices, size=n_samples)
    # Genau der Algorithmus, den ``Generator.choice(…, p=…)`` intern fährt
    # (kumulierte Gewichte + ``searchsorted`` auf denselben Uniforms) —
    # bitgleiche Ziehung bei identischem RNG-Verbrauch, nur ohne den
    # Aufruf- und Prüf-Overhead der allgemeinen API.
    cumulative = np.cumsum(np.asarray(weights, dtype=float))
    cumulative /= cumulative[-1]
    return np.searchsorted(cumulative, rng.random(n_samples), side="right")


def draw_day_blocks(
    *,
    n_forecast_days: int,
    n_blocks: int,
    n_samples: int,
    block_weights: np.ndarray | None,
    shared_draws: bool,
    day_pair: bool,
    cfg: Config,
    hours: int,
    rng,
    pair_starts: np.ndarray | None = None,
    antithetic: bool = False,
) -> np.ndarray:
    """Block-Indizes je Prognose-Kalendertag, Form ``(n_samples, n_forecast_days)``.

    ``day_pair=False``: unabhängige Tage — RNG-Verbrauch und A11-Salz wie
    vor 0.58.0, also bitgleich.

    ``day_pair=True``: nicht-überlappende Paare aufeinanderfolgender
    Prognose-Tage ziehen aufeinanderfolgende Trainingsblöcke. Ein
    überschüssiger letzter Tag bleibt unabhängig. Weniger als zwei Blöcke
    oder kein erlaubtes Paar (Regime-Kante) fällt auf unabhängig zurück.
    """
    draws = np.empty((n_samples, n_forecast_days), dtype=int)
    use_pairs = bool(day_pair) and n_blocks >= 2 and n_forecast_days >= 2
    starts = (
        np.asarray(pair_starts, dtype=int)
        if pair_starts is not None
        else np.arange(max(n_blocks - 1, 0), dtype=int)
    )
    if use_pairs and len(starts) == 0:
        use_pairs = False
    pair_weights = None
    if use_pairs:
        # Recency des Paars = Recency des späteren Blocks.
        later_ages = np.asarray(
            [n_blocks - 1 - int(start) - 1 for start in starts], dtype=float
        )
        half_life = getattr(cfg, "bootstrap_ew_half_life_days", None)
        if half_life:
            try:
                hl = float(half_life)
            except (TypeError, ValueError):
                hl = 0.0
            if np.isfinite(hl) and hl > 0:
                raw = 0.5 ** (later_ages / hl)
                total = float(raw.sum())
                if total > 0 and np.isfinite(total):
                    pair_weights = raw / total
        n_pairs_forecast = n_forecast_days // 2
        for pair_k in range(n_pairs_forecast):
            choice = _sample_block_indexes(
                len(starts),
                n_samples,
                pair_weights,
                rng=rng,
                shared=shared_draws,
                cfg=cfg,
                hours=hours,
                position=pair_k,
                salt=DAY_PAIR_SALT,
                antithetic=antithetic,
            )
            start = starts[choice]
            draws[:, 2 * pair_k] = start
            draws[:, 2 * pair_k + 1] = start + 1
        leftover_from = n_pairs_forecast * 2
    else:
        leftover_from = 0
    for day_position in range(leftover_from, n_forecast_days):
        draws[:, day_position] = _sample_block_indexes(
            n_blocks,
            n_samples,
            block_weights,
            rng=rng,
            shared=shared_draws,
            cfg=cfg,
            hours=hours,
            position=day_position,
            salt=SHARED_DRAW_SALT,
            antithetic=antithetic,
        )
    return draws


def pool_summary(original: np.ndarray, projected: np.ndarray) -> dict:
    """PAVA-Pools eines projizierten Verlaufs (B0).

    Ein Pool ist ein maximaler Lauf gleicher projizierter Werte, in dem
    mindestens ein Punkt gegenüber dem Original verändert wurde — genau die
    Blöcke, die der Pool-Adjacent-Violators-Lauf zu einem Mittel verschmolzen
    hat. Bereits gleiche Nachbarn im Original bilden keinen Pool (PAVA
    verschmilzt nur bei strikter Verletzung). NaN-Punkte werden übersprungen,
    wie in ``noon_law_projection``.
    """
    original = np.asarray(original, dtype=float)
    projected = np.asarray(projected, dtype=float)
    finite = np.isfinite(original) & np.isfinite(projected)
    empty = {"pools": 0, "pooled_points": 0, "max_pool_size": 0, "max_shift_ct": 0.0}
    if not finite.any():
        return empty
    orig = original[finite]
    proj = projected[finite]
    changed = orig != proj
    if not changed.any():
        return empty
    breaks = np.flatnonzero(np.diff(proj) != 0) + 1
    starts = np.concatenate(([0], breaks))
    stops = np.concatenate((breaks, [len(proj)]))
    sizes: list[int] = []
    for start, stop in zip(starts, stops):
        if changed[start:stop].any():
            sizes.append(int(stop - start))
    return {
        "pools": len(sizes),
        "pooled_points": int(sum(sizes)),
        "max_pool_size": max(sizes) if sizes else 0,
        "max_shift_ct": round(100.0 * float(np.max(np.abs(orig - proj))), 4),
    }


def pava_pool_stats(
    cfg: Config,
    segments: list[tuple[int, int, pd.Timestamp]],
    kernels: dict[str, tuple[np.ndarray | None, np.ndarray | None]],
    paths: tuple[np.ndarray | None, np.ndarray | None],
    quantiles: tuple[np.ndarray | None, np.ndarray | None],
) -> dict:
    """PAVA-Pool-Statistik je 12-Uhr-Segment (B0, Befund Teil 4).

    Sichtbar wird, wie stark die 12-Uhr-Projektion in eine Prognose
    eingreift: je Segment die Pools der Punktpfade beider Kerne, der Anteil
    veränderter Bootstrap-Pfade und -Punkte sowie die veränderten Punkte je
    Quantilspalte. Segmente vor dem Gesetzesbeginn werden nicht projiziert
    und erscheinen nicht. Reine Diagnose — keine Prognosezahl hängt davon ab.
    """
    law = law_since_utc(cfg).tz_convert(cfg.timezone)
    raw_paths, projected_paths = paths
    raw_q, projected_q = quantiles
    per_segment = []
    totals: dict = {
        name: {"pools": 0, "pooled_points": 0, "max_pool_size": 0, "max_shift_ct": 0.0}
        for name, (raw, _proj) in kernels.items()
        if raw is not None
    }
    paths_changed_total = 0
    path_points_changed = 0
    path_points_finite = 0
    q_changed_total = {column: 0 for column in Q_COLUMNS}
    for start, stop, boundary in segments:
        if boundary < law:
            continue
        entry: dict = {
            "segment_start_local": boundary.isoformat(),
            "points": int(stop - start),
        }
        for name, (raw, proj) in kernels.items():
            if raw is None or proj is None:
                entry[name] = None
                continue
            summary = pool_summary(raw[start:stop], proj[start:stop])
            entry[name] = summary
            total = totals[name]
            total["pools"] += summary["pools"]
            total["pooled_points"] += summary["pooled_points"]
            total["max_pool_size"] = max(
                total["max_pool_size"], summary["max_pool_size"]
            )
            total["max_shift_ct"] = max(total["max_shift_ct"], summary["max_shift_ct"])
        if raw_paths is not None and projected_paths is not None:
            raw_chunk = raw_paths[:, start:stop]
            proj_chunk = projected_paths[:, start:stop]
            finite = np.isfinite(raw_chunk) & np.isfinite(proj_chunk)
            changed = finite & (raw_chunk != proj_chunk)
            n_paths = int(raw_chunk.shape[0])
            paths_changed = int(changed.any(axis=1).sum())
            entry["paths"] = {
                "paths": n_paths,
                "paths_changed": paths_changed,
                "paths_changed_fraction": round(paths_changed / n_paths, 4)
                if n_paths
                else 0.0,
                "points_changed_fraction": round(
                    float(changed.sum()) / float(finite.sum()), 4
                )
                if finite.any()
                else 0.0,
                "max_shift_ct": round(
                    100.0
                    * float(np.max(np.abs(raw_chunk[finite] - proj_chunk[finite]))),
                    4,
                )
                if finite.any()
                else 0.0,
            }
            paths_changed_total += paths_changed
            path_points_changed += int(changed.sum())
            path_points_finite += int(finite.sum())
        if raw_q is not None and projected_q is not None:
            q_entry = {}
            for qi, column in enumerate(Q_COLUMNS):
                raw_col = raw_q[start:stop, qi]
                proj_col = projected_q[start:stop, qi]
                finite = np.isfinite(raw_col) & np.isfinite(proj_col)
                changed = int((finite & (raw_col != proj_col)).sum())
                q_entry[column] = changed
                q_changed_total[column] += changed
            entry["quantiles_points_changed"] = q_entry
        per_segment.append(entry)
    n_segments = len(per_segment)
    n_paths_total = int(raw_paths.shape[0]) if raw_paths is not None else 0
    return {
        "segments": per_segment,
        "law_segments": n_segments,
        "totals": {
            **totals,
            "paths_changed_fraction": round(
                paths_changed_total / (n_paths_total * n_segments), 4
            )
            if n_paths_total and n_segments
            else 0.0,
            "path_points_changed_fraction": round(
                path_points_changed / path_points_finite, 4
            )
            if path_points_finite
            else 0.0,
            "quantiles_points_changed": q_changed_total,
        },
    }


def _sanitize_residual_blocks(
    block: np.ndarray,
    counts: np.ndarray,
    cfg: Config,
    *,
    profile_level: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Bereinigt Closed-/Nacht-Ausreißer und extreme Regime-Ausreißer im Bootstrap-Block.

    1. Spärlich besetzte Nacht-/Schließ-Slots (``0 < counts < min_slot_days``)
       sowie vereinzelte Nacht-/Schließöffnungen (< 50 % der regulären
       Tagesabdeckung), deren Niveau/Residuum deutlich über dem regulären
       Tagesniveau liegt, werden als ``NaN``/``rare_outlier`` ausgeblendet,
       damit sie per 12-Uhr-PAVA nicht den Nachmittag nach oben ziehen.
    2. Extreme historische Residuen-Tagesblöcke (z. B. nach einem Preissturz
       oder kurzen Preisschub innerhalb des 42-Tage-Fensters) werden um den
       exponentiell gewichteten Median auf ``±fence`` (4,5·σ, geklemmt auf
       [0,09, 0,14] €/L) begrenzt. Saubere Reihen ohne Ausreißer bleiben
       unberührt (bitgleich zu ``b0_invariance``).
    """
    out = np.array(block, dtype=float, copy=True)
    n_days, n_slots = out.shape
    rare_outlier = np.zeros(n_slots, dtype=bool)
    if n_days == 0 or n_slots == 0:
        return out, rare_outlier

    sparse = (counts > 0) & (counts < cfg.min_slot_days)
    if sparse.any():
        out[:, sparse] = np.nan

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", category=RuntimeWarning)
        day_meds = np.nanmedian(out, axis=1)
    finite_days = np.isfinite(day_meds)
    if not finite_days.any():
        return out, rare_outlier

    from .selection import weighted_median

    half_life = getattr(cfg, "bootstrap_ew_half_life_days", None)
    w = exp_block_weights(n_days, half_life)
    if w is None:
        w = np.ones(n_days, dtype=float) / n_days

    center = float(weighted_median(day_meds[finite_days], w[finite_days]))
    if not np.isfinite(center):
        return out, rare_outlier

    # Wenn die jüngsten 3 gültigen Tage geschlossen vom EW-Zentrum abweichen
    # (frischer Preissturz/-sprung), folgt das Zentrum dem aktuellen Niveau,
    # damit alte Regime-Blöcke begrenzt werden statt der Gegenwart.
    recent_days = day_meds[finite_days]
    if len(recent_days) >= 5:
        last3 = recent_days[-3:]
        if np.all(last3 - center < -0.05) or np.all(last3 - center > 0.05):
            center = float(np.median(last3))

    mad_days = float(
        weighted_median(np.abs(day_meds[finite_days] - center), w[finite_days])
    )
    within = out - day_meds[:, None]
    mad_within = (
        float(np.nanmedian(np.abs(within))) if np.isfinite(within).any() else 0.0
    )
    sigma = 1.4826 * max(
        mad_days if np.isfinite(mad_days) else 0.0,
        mad_within if np.isfinite(mad_within) else 0.0,
    )
    fence = min(max(4.5 * sigma, 0.09), 0.14)

    max_count = int(counts.max()) if counts.size else 0
    if max_count >= cfg.min_slot_days:
        rare = (counts > 0) & (counts < 0.5 * max_count)
        if rare.any():
            regular = counts >= 0.5 * max_count
            if profile_level is not None and regular.any():
                reg_vals = profile_level[regular]
                if np.isfinite(reg_vals).any():
                    ref_level = float(np.nanmedian(reg_vals))
                    rare_outlier |= (
                        rare
                        & np.isfinite(profile_level)
                        & (profile_level > ref_level + fence)
                    )
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", category=RuntimeWarning)
                slot_meds = np.nanmedian(out, axis=0)
            rare_outlier |= rare & np.isfinite(slot_meds) & (slot_meds > center + fence)
            if rare_outlier.any():
                out[:, rare_outlier] = np.nan

    lo, hi = center - fence, center + fence
    finite_cells = np.isfinite(out)
    if finite_cells.any():
        out = np.where(finite_cells, np.clip(out, lo, hi), out)
    return out, rare_outlier


def fill_residual_draws(
    drawn: np.ndarray,
    *,
    policy: str = MISSINGNESS_POLICY_DEFAULT,
    min_effective_draws: int | None = None,
) -> tuple[np.ndarray, dict]:
    """NaN-Residuen des gezogenen Tages auffüllen und Wirkung messen (A21-B5.2).

    Grund ist der 12-Uhr-Fix: Ein fehlender Tagesblock an einem Slot (z. B.
    Nachtlücke) führte zu NaN-Pfaden, die aus dem Quantil herausfielen — das
    Quantil konnte steigen, obwohl jeder einzelne Pfad fallend war. Die
    0-Füllung (Struktur allein) hält alle Ziehungen endlich, imputiert aber
    stille Nullresiduen, die Varianz und Schärfe verzerren können. Die Policy
    ist deshalb austauschbar und ihre Wirkung je Zeitpunkt messbar
    (``effective_draws``/``null_fill_share``); Ablation und Aktivierungs-
    bedingungen: ``data-tools/ablation_missingness.py``,
    ``docs/referenz/MISSINGNESS.md``.

    - ``zero_fill`` (A, Default, Verhalten wie bisher): 0 je fehlender Zelle.
    - ``coherent_block`` (C, Baseline): ein gezogener Tag mit irgendeiner Lücke
      wird als Ganzes fallengelassen (ganzer Tag reine Struktur) — nie ein halb
      echter, halb gefüllter Tag.
    - ``no_release`` (B, Baseline): wie A, aber Zeitpunkte mit weniger als
      ``min_effective_draws`` endlichen Zellen sind nicht freigegeben.

    Rückgabe ``(filled, info)``; ``info`` nennt ``effective_draws`` und
    ``null_fill_share`` je Zeitpunkt, ``release_ok`` je Zeitpunkt sowie die
    verwendete Policy/Schwelle. Ziehungen und RNG-Verbrauch ändern sich nie —
    die Ablation vergleicht paarweise bei identischem Seed.
    """
    drawn = np.asarray(drawn, dtype=float)
    if drawn.ndim != 2:
        raise ValueError("fill_residual_draws erwartet (n_samples, n_slots).")
    policy = (policy or MISSINGNESS_POLICY_DEFAULT).strip().lower()
    if policy not in MISSINGNESS_POLICIES:
        raise ValueError(
            f"Unbekannte Missingness-Policy {policy!r}; erlaubt: {MISSINGNESS_POLICIES}."
        )
    missing = ~np.isfinite(drawn)
    n_samples = int(drawn.shape[0])
    if min_effective_draws is None:
        min_effective_draws = max(1, int(round(MIN_EFFECTIVE_DRAWS_SHARE * n_samples)))
    filled = np.where(missing, 0.0, drawn)
    if policy == "coherent_block":
        bad_rows = missing.any(axis=1)
        filled[bad_rows] = 0.0
    null_fills = missing.sum(axis=0).astype(int)
    effective = n_samples - null_fills
    info = {
        "policy": policy,
        "effective_draws": effective,
        "null_fill_share": (
            null_fills.astype(float) / n_samples
            if n_samples
            else null_fills.astype(float)
        ),
        "release_ok": effective >= int(min_effective_draws),
        "min_effective_draws": int(min_effective_draws),
        "n_samples": n_samples,
    }
    return filled, info


def _fast_path_quantiles(
    paths: np.ndarray, quantiles_spec: tuple[float, ...] = QUANTILES
) -> np.ndarray:
    """Spaltenweise Quantile ``(len(index), len(quantiles_spec))`` ohne
    1D-Python-Schleife von ``np.nanquantile``.

    Auf TankApp-Gittern sind Spalten entweder vollständig endlich (offener
    gestützter Slot) oder vollständig ``NaN`` (Nacht-/Schließzeit); gemischte
    Spalten fallen auf ``np.nanquantile`` zurück.

    **Genauigkeit — nicht bitgleich zu ``np.nanquantile``.** Die
    Interpolation hier ist einseitig (``lo + (hi − lo)·t``), NumPy rechnet
    zweigeteilt (für ``t ≥ 0,5``: ``hi − (hi − lo)·(1 − t)``). Beide Formeln
    sind algebraisch gleich, aber nicht in jedem Fall bitgleich: Für
    ``t = 0,8`` und Nachbarn um ``1,026437230553480`` liefert die einseitige
    Form ``…804``, NumPy ``…801`` — ein letztes Bit (2,2e-16). Ob eine
    konkrete Spalte abweicht, hängt von den Daten ab; viele Gitter sind
    bitgleich. Maßgeblich ist die Veröffentlichung: Auf 0,1 ct/L gerundet
    (``QUANTILE_DECIMALS``, O10) ist die Differenz null. Wer Rohwerte
    vergleicht, braucht eine Toleranz in der Größenordnung weniger ulp der
    Preisskala — siehe ``data-tools/benchmark_replay_optimizations.py``.
    """
    n_samples, n_steps = paths.shape
    qs = np.asarray(quantiles_spec, dtype=float)
    if n_samples == 0 or n_steps == 0:
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="All-NaN slice encountered", category=RuntimeWarning
            )
            return np.nanquantile(paths, quantiles_spec, axis=0).T
    isnan = np.isnan(paths)
    any_nan = isnan.any(axis=0)
    all_nan = isnan.all(axis=0)
    mixed = any_nan & ~all_nan
    out = np.full((n_steps, len(qs)), np.nan, dtype=float)
    pure_finite = np.isfinite(paths).all(axis=0)
    mixed |= ~any_nan & ~pure_finite
    if pure_finite.any():
        # B3: Bei vollständig endlichen Spalten (Normalfall) direkt sortieren
        # — die ``paths[:, pure_finite]``-Kopie entfällt; dieselben
        # Spalten-Werte, nur ohne Zwischenpuffer.
        sub = (
            np.sort(paths, axis=0)
            if pure_finite.all()
            else np.sort(paths[:, pure_finite], axis=0)
        )
        v_idx = qs * (n_samples - 1)
        lo = np.floor(v_idx).astype(np.intp)
        hi = np.ceil(v_idx).astype(np.intp)
        frac = (v_idx - lo)[:, None]
        lo_val = sub[lo]
        hi_val = sub[hi]
        out[pure_finite] = (lo_val + frac * (hi_val - lo_val)).T
    if mixed.any():
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message="All-NaN slice encountered", category=RuntimeWarning
            )
            out[mixed] = np.nanquantile(paths[:, mixed], qs, axis=0).T
    return out


def predict(
    model: dict,
    hours: int = 24,
    *,
    index: pd.DatetimeIndex | None = None,
    return_paths: bool = False,
    shared_draws: bool = False,
    day_pair: bool = False,
    kind: str = "harmonic_ar2",
    diagnostics: dict | None = None,
    missingness_policy: str = MISSINGNESS_POLICY_DEFAULT,
    min_effective_draws: int | None = None,
    antithetic: bool = False,
    ablation: Ablation | None = None,
) -> pd.DataFrame | tuple[pd.DataFrame, np.ndarray]:
    """Prognose ab Cutoff. Das Raster muss eindeutig, sortiert und auf dem
    5-Minuten-Raster liegen. Die 12-Uhr-Regel-Projektion verwendet das
    übergebene Raster als Kontext: Teilraster sind mit dem Vollraster
    identisch, wenn sie ganze Segmente [12:00 Uhr, nächste 12:00 Uhr)
    überdecken (Pools koppeln nur innerhalb eines Segments).

    ``return_paths=True`` liefert zusätzlich die Bootstrap-Pfade
    ``(n_samples, n_timesteps)`` — die Grundlage der P-Seite des Decision
    Layers (Konzept §4.1–4.3): P_besser/P_lohnt/F3-Fenster-P werden aus der
    Verteilung gerechnet, nicht aus einer Ledger-Trefferquote. NaN bedeutet
    „Punkt nicht gestützt“ (wie bei den Quantilen).

    ``shared_draws=True`` zieht die Tagesblöcke **gemeinsam** über alle
    Stationen eines Laufs (A11, Konzept §4.2): gleiche Zufallszahlen je
    (Horizont, Tagesposition), je Station über die eigene Blockverteilung
    abgebildet. Ohne das Flag bleibt die Ziehung unabhängig wie vor 0.31.0.

    ``day_pair=True`` (B3) zieht aufeinanderfolgende Prognose-Kalendertage
    als Paar aus aufeinanderfolgenden Trainingsblöcken. Aus ist bitgleich
    zum Stand vor 0.58.0. Paare über eine Regime-Kante (R2) werden
    ausgelassen; fehlt jedes Paar, fällt die Ziehung auf unabhängige Tage.

    ``kind`` wählt das Punktmodell (A10, Konzept §3.2 M3): ``profile_ar2``
    (produktiver Default seit 0.58.0), ``harmonic_ar2`` (das frühere
    Defaultmodell, jetzt experimenteller Vergleich) oder ``ensemble``
    (inverse-MASE-gewichtete Mischung beider Punktprognosen, deaktiviert).
    Der Default dieser Funktion bleibt aus Kompatibilitätsgründen
    ``harmonic_ar2``; der produktive Pfad setzt den Kern explizit
    (``app/model_jobs.py``, normativ ``app/model_contracts.py``).
    Die Verteilungsform kommt in allen drei Fällen aus dem Tagesblock-
    Bootstrap; das Ensemble verschiebt sie auf den gewichteten Punktwert.

    ``diagnostics`` (B0): Wird ein Wörterbuch übergeben, legt ``predict``
    darin ``pava_pool_stats`` ab — Anzahl und Größe der PAVA-Pools der
    12-Uhr-Projektion je Segment (Punktpfade beider Kerne, Bootstrap-Pfade,
    Quantilspalten). Ohne Wörterbuch entsteht keinerlei Mehrarbeit; mit
    Wörterbuch ändert sich keine einzige Prognosezahl (nur Kopien vor der
    Projektion werden verglichen).

    ``missingness_policy``/``min_effective_draws`` (A21-B5.2, #212): steuern
    die Auffüllung fehlender Residuen (Default ``zero_fill`` = Verhalten wie
    bisher, siehe ``fill_residual_draws``) und die Freigabe bei zu wenig
    Support; jede Prognose misst zusätzlich ``effective_draws`` und
    ``null_fill_share`` je Zeitpunkt.

    ``ablation`` (``Ablation``) schaltet **nur für eine gepaarte Diagnose**
    einzelne Verteilungskomponenten ab (Niveau-Anker, Tagesniveau-Offsets,
    Residuenblöcke, adj. Drift). Ohne das Argument ist die Prognose bitgleich
    zum Produktivpfad; die Ablationsvariante wird nie veröffentlicht.
    """
    plan = ablation or Ablation()
    cfg = validate_model(model)
    origin = utc_time(model["origin"], cfg.timezone)
    if not 1 <= hours <= 168:
        raise ValueError("Prognosehorizont muss 1 bis 168 Stunden betragen.")
    if index is None:
        index = pd.date_range(
            origin,
            periods=hours * 60 // cfg.step_minutes,
            freq=f"{cfg.step_minutes}min",
        )
    if (
        not len(index)
        or index.tz is None
        or not index.is_monotonic_increasing
        or not index.is_unique
        or index[0] < origin
        or index[-1] >= origin + pd.Timedelta(days=8)
        or not index.equals(index.floor(f"{cfg.step_minutes}min"))
    ):
        raise ValueError(
            "Prognoseraster muss eindeutig, sortiert und innerhalb Cutoff + 8 Tage "
            "liegen (7-Tage-Horizont plus ein 24-h-Entscheidungsfenster darüber "
            "für die Mehrtage-Backtests, Konzept §3.4)."
        )
    beta = np.asarray(model["beta"], dtype=float)
    phi = np.asarray(model["ar_phi"], dtype=float)
    state = list(np.asarray(model["ar_state"], dtype=float))
    offsets = np.asarray(
        (index - origin).total_seconds() / (cfg.step_minutes * 60), dtype=int
    )
    correction = np.zeros(int(offsets[-1]) + 1)
    for i in range(len(correction)):
        following = phi[0] * state[0] + phi[1] * state[1]
        correction[i] = following
        state = [following, state[0]]
    # Konzept §3.2: Struktur = Kalender (12 Spalten) + Zeit-seit-Sprung +
    # gepoolter Feiertags-Dummy (γ aus dem Pool-Fenster, hier nur ausgewiesen).
    # Nach dem Cutoff passiert kein neuer beobachteter Sprung mehr, deshalb
    # läuft das Sprung-Alter vom Cutoff-Wert weiter (gedeckelt).
    # Lokales Raster einmal bauen und an alle Gitter-Bausteine weiterreichen.
    local_index = index.tz_convert(cfg.timezone)
    base = features(index, cfg, local=local_index)
    jump_forecast = np.minimum(
        float(model["jump_age_hours"]) + (offsets * cfg.step_minutes / 60.0),
        float(model.get("jump_age_cap_hours", JUMP_AGE_CAP_HOURS)),
    )
    hol_forecast, _ = holiday_flags(index, model.get("holiday_subdiv"), cfg.timezone)
    structure = (
        base @ beta[:12]
        + jump_forecast * beta[12]
        + float(model["holiday_beta"]) * hol_forecast
    )
    # Segmentgrenzen des 12-Uhr-Gesetzes einmal je Raster bestimmen (statt
    # je Bootstrap-Pfade erneut) — das war der zeitaufwendige Teil.
    segments = _segment_bounds(local_index)
    # 12-Uhr-Regel: Median und Struktur dürfen innerhalb der Segmente
    # [12:00 Uhr, nächste 12:00 Uhr) nicht steigen; der erlaubte Sprung liegt
    # an der Segmentgrenze. Segmente vor dem Gesetzesbeginn bleiben unverändert.
    raw_harmonic = structure + correction[offsets]
    # Phase 2: Der Startanker (Wert am Cutoff) wird nur dann festgehalten,
    # wenn das Raster am Cutoff beginnt — genau der produktive Aufruf. Ein
    # Ausschnitt-Raster (Mehrtage-Fenster, Teilraster im Backtest) hat keinen
    # „jetzt“-Anker; dort gilt weiter die reine 12-Uhr-Projektion, damit
    # Teilraster bitgleich zum Ausschnitt des Vollrasters bleiben.
    anchor_enabled = bool(getattr(cfg, "anchor_projection", False)) and (
        index[0] == origin
    )
    point_harmonic = noon_law_projection(
        raw_harmonic,
        index,
        cfg,
        segments=segments,
        anchor=_start_anchor(raw_harmonic, anchor_enabled),
    )
    # A10: Zweitmodell und Ensemble-Punkt. Ohne Profil im Artefakt (Altbestand
    # oder Schema-1-Fit) bleibt der Hauptpfad allein — nie ein halbes Ensemble.
    raw_profile = model.get("profile_level")
    profile_level = np.asarray(
        raw_profile if raw_profile is not None else [], dtype=float
    )
    ensemble = model.get("ensemble") or {}
    weights = dict(ensemble.get("weights") or {})
    w_harmonic = float(weights.get("harmonic_ar2", 1.0) or 0.0)
    w_profile = float(weights.get("profile_ar2", 0.0) or 0.0)
    kind = (kind or "harmonic_ar2").strip().lower()
    raw_block = np.asarray(model["residual_blocks"], dtype=float)
    if kind == "profile_ar2":
        raw_blocks = model.get("profile_blocks")
        profile_block = np.asarray(
            raw_blocks if raw_blocks is not None else [], dtype=float
        )
        if profile_block.shape == raw_block.shape:
            raw_block = profile_block
    slot = slots(index, cfg, local=local_index)
    counts = np.isfinite(raw_block).sum(axis=0)
    block, rare_outlier = _sanitize_residual_blocks(
        raw_block,
        counts,
        cfg,
        profile_level=profile_level if profile_level.shape == (288,) else None,
    )
    sparse_or_rare_slot = (
        (counts[slot] > 0) & (counts[slot] < cfg.min_slot_days)
    ) | rare_outlier[slot]
    point_profile = None
    raw_profile_point = None
    if profile_level.shape == (288,) and np.isfinite(profile_level).any():
        profile_phi = np.asarray(
            model["profile_phi"]
            if model.get("profile_phi") is not None
            else (0.0, 0.0),
            dtype=float,
        )
        profile_state = list(
            np.asarray(
                model["profile_state"]
                if model.get("profile_state") is not None
                else (0.0, 0.0),
                dtype=float,
            )
        )
        profile_correction = np.zeros(int(offsets[-1]) + 1)
        for i in range(len(profile_correction)):
            following = (
                profile_phi[0] * profile_state[0] + profile_phi[1] * profile_state[1]
            )
            profile_correction[i] = following
            profile_state = [following, profile_state[0]]
        raw_profile_point = (
            profile_level[slot]
            + profile_correction[offsets]
            + float(model["holiday_beta"]) * hol_forecast
        )
        if sparse_or_rare_slot.any():
            raw_profile_point = np.where(sparse_or_rare_slot, np.nan, raw_profile_point)
        point_profile = noon_law_projection(
            raw_profile_point,
            index,
            cfg,
            segments=segments,
            anchor=_start_anchor(raw_profile_point, anchor_enabled),
        )
    if kind == "ensemble" and point_profile is not None:
        total = w_harmonic + w_profile
        share_h = w_harmonic / total if total > 0 else 1.0
        share_p = w_profile / total if total > 0 else 0.0
        point = share_h * point_harmonic + share_p * point_profile
    elif kind == "profile_ar2" and point_profile is not None:
        point = point_profile
    else:
        point = point_harmonic
    # P1/Phase 2: Niveau und Drift. Der **Drift** ist ein Trend und wirkt je
    # Segment nach dem Cutoff (steps > 0). Das **Niveau** ist eine Messung
    # („wo steht der Markt gerade“) und wirkt deshalb sofort — auch im
    # laufenden Mittagssegment (steps == 0), in dem ein Marktsprung sichtbar
    # wird, aber der nächste erlaubte Erhöhungspunkt noch aussteht.
    drift_model = model.get("market_drift") or {}
    drift_rate = float(drift_model.get("eur_per_day") or 0.0)
    gap_map = drift_model.get("level_gap_eur") or {}
    adaptive_map = drift_model.get("adaptive_level_eur") or {}
    gap_key = "profile_ar2" if kind == "profile_ar2" else "harmonic_ar2"
    if kind == "ensemble":
        gap_key = "harmonic_ar2"
    gap = float((gap_map.get(gap_key) or {}).get("eur") or 0.0)
    level_spec = adaptive_map.get(gap_key) or {}
    # Fehlt der Eintrag oder ist er als „nicht angewandt“ markiert
    # (Altartefakt, Legacy-Fit), gilt die frühere Niveau-Lücke.
    adaptive_active = (
        level_anchor_mode(cfg) == "adaptive"
        and bool(level_spec)
        and bool(level_spec.get("applied", True))
        and plan.level_anchor
    )
    level = float(level_spec.get("eur") or 0.0) if adaptive_active else 0.0
    if not adaptive_active:
        level = 0.0
    if not np.isfinite(drift_rate):
        drift_rate = 0.0
    if not np.isfinite(gap):
        gap = 0.0
    if not np.isfinite(level):
        level = 0.0
    steps = drift_steps(index, origin, cfg)
    # Diagnosezerlegung (keine andere Rechnung): Der Versatz besteht aus dem
    # Trendanteil je Segment und dem Niveauanteil. ``drift_part + level`` ist
    # bitgleich zur bisherigen Klammerung ``(drift_rate * steps) + level``.
    drift_part = drift_rate * steps
    if adaptive_active:
        anchor_part = np.full(steps.shape, level, dtype=float)
    else:
        anchor_part = gap * (steps > 0)
    level_shift = drift_part + anchor_part
    # Der projizierte Punkt **vor** Niveau/Drift: die Stufe, die den Anteil
    # des Ankers sichtbar macht, ohne eine zweite Projektion zu rechnen.
    point_projected = None
    if diagnostics is not None:
        point_projected = np.array(point, dtype=float, copy=True)
    if np.any(level_shift):
        point = point + level_shift
    if diagnostics is not None:
        # Phase 0 (``data-tools/diagnose_level_gap.py``): die Stufen des
        # Punktpfads **vor** dem Bootstrap, aus derselben Rechnung wie die
        # Veröffentlichung — keine Nachbildung außerhalb der Engine.
        #   profile    Stufe 1: reines Slot-Median-Profil g(s) des Kerns
        #              (``profile_ar2``; für ``harmonic_ar2`` die Struktur)
        #   point_raw  Stufe 2: Punktpfad nach AR(2), Drift & Niveau,
        #              **unprojiziert** (vor 12-Uhr-Projektion/Bootstrap)
        #   point      der produktive Punkt (projiziert + Drift/Niveau), auf
        #              dem die Pfade aufsetzen
        # Keine Prognosezahl ändert sich: Es sind Kopien bzw. Nebenrechnungen.
        steps_diag = steps
        if kind == "profile_ar2" and raw_profile_point is not None:
            stage_profile = profile_level[slot]
            stage_raw = raw_profile_point
        elif kind == "ensemble" and raw_profile_point is not None:
            total = w_harmonic + w_profile
            share_h = w_harmonic / total if total > 0 else 1.0
            share_p = w_profile / total if total > 0 else 0.0
            stage_profile = share_h * structure + share_p * profile_level[slot]
            stage_raw = share_h * raw_harmonic + share_p * raw_profile_point
        else:
            stage_profile = structure
            stage_raw = raw_harmonic
        diagnostics["level_stages"] = {
            "kind": kind,
            "profile": np.array(stage_profile, dtype=float, copy=True),
            # Stufe 2a: Punkt nach AR(2) und 12-Uhr-Projektion, **vor** Niveau
            # und Drift. Stufe 2b (``point_raw``) trägt den Versatz bereits.
            "point_projected": point_projected,
            "point_raw": np.asarray(stage_raw, dtype=float) + level_shift,
            "point": np.array(point, dtype=float, copy=True),
            "level_shift": np.asarray(level_shift, dtype=float),
            "level_shift_drift": np.asarray(drift_part, dtype=float),
            "level_shift_anchor": np.asarray(anchor_part, dtype=float),
            "steps": steps_diag,
            "drift_eur_per_day": drift_rate,
            "level_gap_eur": gap,
            "level_anchor": "adaptive" if adaptive_active else "legacy",
            "adaptive_level_eur": level,
            "ablation_level_anchor": bool(plan.level_anchor),
        }
    supported = (counts[slot] >= cfg.min_slot_days) & ~rare_outlier[slot]
    policy_norm = (missingness_policy or MISSINGNESS_POLICY_DEFAULT).strip().lower()
    if policy_norm not in MISSINGNESS_POLICIES:
        raise ValueError(
            f"Unbekannte Missingness-Policy {missingness_policy!r}; erlaubt: {MISSINGNESS_POLICIES}."
        )
    # B3: Der NaN-Vorbelegungs-Puffer (bootstrap_samples × index, float64)
    # ist nur im ``coherent_block``-Zweig nötig. ``zero_fill``/``no_release``
    # bauen die Pfade weiter unten direkt im ``drawn_all``-Block auf — das
    # spart den zweiten gleich großen Puffer im Peak (Parität: dieselben
    # Rechenoperationen, nur ohne die tote Vorbelegung).
    paths = (
        np.full((cfg.bootstrap_samples, len(index)), np.nan)
        if policy_norm == "coherent_block"
        else None
    )
    # A21-B5.2 (#212): Wirkungsmessung der Residuen-Auffüllung je Zeitpunkt.
    effective_draws = np.full(len(index), int(cfg.bootstrap_samples), dtype=int)
    null_fill_share = np.zeros(len(index), dtype=float)
    release_ok = np.ones(len(index), dtype=bool)
    rng = np.random.default_rng(cfg.seed)
    # Tages-Codes über ``factorize`` auf dem lokalen Raster: dieselbe
    # chronologische Zuordnung wie ``searchsorted`` über formatierte
    # Datumsstrings, ohne einen String je Gitterpunkt zu bauen.
    day_codes, unique_day_stamps = pd.factorize(local_index.normalize())
    n_unique_days = len(unique_day_stamps)
    # A single draw supplies a whole day's error path, not independent ticks.
    # Issue 46: neuere Tagesblöcke werden exponentiell höher gewichtet
    # (Halbwertszeit aus der Config, Default 14 Tage); None = uniform.
    block_weights = exp_block_weights(
        len(block), getattr(cfg, "bootstrap_ew_half_life_days", None)
    )
    pair_starts = _day_pair_starts(
        len(block),
        _training_block_dates(model, cfg),
        _regime_break_dates(cfg, model.get("fuel")),
    )
    day_draws = draw_day_blocks(
        n_forecast_days=n_unique_days,
        n_blocks=len(block),
        n_samples=cfg.bootstrap_samples,
        block_weights=block_weights,
        shared_draws=shared_draws,
        day_pair=day_pair,
        cfg=cfg,
        hours=hours,
        rng=rng,
        pair_starts=pair_starts,
        antithetic=antithetic,
    )
    # Phase 2: gezielte Niveau-Unsicherheit je Prognosetag. Der gezogene
    # Tagesblock liefert die tagesweise bereinigte Profilabweichung; der
    # Offset-Baustein liefert die Streuung der Tagesniveaus um den heutigen
    # Stand (Median 0, siehe ``_daily_level_offsets``). Zusammen ergibt das
    # dieselbe Verteilungsbreite wie der frühere, unbereinigte Tagesblock —
    # nur ohne den Niveau-Versatz doppelt zu zählen.
    level_extra = np.zeros((cfg.bootstrap_samples, len(index)), dtype=float)
    offset_values = np.asarray(
        (drift_model.get("level_offsets_eur") or {}).get(gap_key) or [],
        dtype=float,
    )
    offsets_usable = bool(
        offset_values.size == len(block) and np.isfinite(offset_values).all()
    )
    if adaptive_active and plan.level_offsets:
        if offsets_usable:
            level_extra = offset_values[day_draws][:, day_codes]
    if policy_norm != "coherent_block":
        # ``zero_fill`` und ``no_release`` füllen beide je Zelle mit 0 auf und
        # unterscheiden sich nur in der Freigabeschwelle — das lässt sich als
        # ein einziger Fancy-Index über alle Pfade rechnen, statt Tag für Tag
        # eine Schleife zu fahren.
        drawn_all = block[day_draws[:, day_codes], slot[None, :]]
        missing_all = ~np.isfinite(drawn_all)
        n_samp = int(cfg.bootstrap_samples)
        min_eff = (
            max(1, int(round(MIN_EFFECTIVE_DRAWS_SHARE * n_samp)))
            if min_effective_draws is None
            else int(min_effective_draws)
        )
        null_fills = missing_all.sum(axis=0).astype(int)
        effective_draws = n_samp - null_fills
        null_fill_share = (
            null_fills.astype(float) / n_samp if n_samp else null_fills.astype(float)
        )
        release_ok = effective_draws >= min_eff
        # B3: Aufbau im ``drawn_all``-Puffer statt als Kette von
        # Teil-Ergebnissen (``np.where`` + zwei Summen-Arrays à
        # bootstrap_samples × index). ``0.0`` an den Lücken und die
        # anschließenden In-Place-Summen liefern dieselben Bits wie
        # ``point + np.where(...) + level_extra`` — IEEE-Addition ist
        # kommutativ, die Klammerung (linksassoziiert) bleibt erhalten.
        drawn_all[missing_all] = 0.0
        del missing_all
        if not plan.block_residuals:
            # Diagnose „ohne Residuen“: Support/Fehlzellen bleiben gemessen
            # (dieselben Zähler), die gezogene Abweichung ist 0.
            drawn_all[...] = 0.0
        drawn_all += point[None, :]
        drawn_all += level_extra
        paths = drawn_all
    else:
        # ``coherent_block`` verwirft gezogene Tage **zeilenweise** (ein Tag
        # mit irgendeiner Lücke wird ganz zu Struktur) — das ist keine
        # Zellen-Operation und bleibt deshalb je Tages-Position.
        for day_position in range(n_unique_days):
            positions = np.flatnonzero(day_codes == day_position)
            draws = day_draws[:, day_position]
            drawn = block[draws[:, None], slot[positions]]
            drawn, miss_info = fill_residual_draws(
                drawn,
                policy=missingness_policy,
                min_effective_draws=min_effective_draws,
            )
            effective_draws[positions] = miss_info["effective_draws"]
            null_fill_share[positions] = miss_info["null_fill_share"]
            release_ok[positions] = miss_info["release_ok"]
            if not plan.block_residuals:
                drawn = np.zeros_like(drawn)
            paths[:, positions] = point[positions] + drawn + level_extra[:, positions]
    # B3: ``level_extra`` (bootstrap_samples × index) wird in keinem Zweig
    # mehr gebraucht — vor Projektion/Quantilen freigeben, damit der Puffer
    # nicht den Peak trägt.
    del level_extra
    # Feinschliff Phase 2: horizontabhängige Niveau-Drift-Unsicherheit. Der
    # adaptive Anker misst das Niveau am Cutoff (ΔL_t); ob es bis +6 h noch
    # wandert, steckte bisher nur in den Tagesblöcken — und die sind
    # niveau-bereinigt. Die Streuung steht als robuste Größe im Artefakt
    # (``market_drift.level_drift_sigma_eur``, aus den historischen
    # Niveau-Änderungen geschätzt); hier wird sie je Pfad gezogen. Sie wirkt
    # **nur auf die Pfade**, nie auf den Punktpfad ``q50``.
    drift_sigma_eur = 0.0
    drift_spec: dict = {}
    if adaptive_active:
        drift_spec = (drift_model.get("level_drift_sigma_eur") or {}).get(gap_key) or {}
        if bool(drift_spec.get("applied", True)) and plan.adaptive_drift:
            drift_sigma_eur = float(drift_spec.get("sigma_eur") or 0.0)
        if not np.isfinite(drift_sigma_eur) or drift_sigma_eur < 0.0:
            drift_sigma_eur = 0.0
    if diagnostics is not None:
        # Messwert, nicht Prognosezahl: welche Streuung ist aktiv, und wie
        # weit trägt der Horizont sie (0 bei +1 h, σ̂ bei +6 h)?
        diagnostics["level_drift"] = {
            "applied": bool(drift_sigma_eur > 0.0),
            "enabled": bool(plan.adaptive_drift and adaptive_active),
            "median_centered": True,
            "sigma_eur": drift_sigma_eur,
            "horizon_hours": LEVEL_DRIFT_HORIZON_HOURS,
            "method": drift_spec.get("method"),
            "raw_eur": drift_spec.get("raw_eur"),
            "floor_eur": drift_spec.get("floor_eur"),
            "floor_active": drift_spec.get("floor_active"),
            "clipped": drift_spec.get("clipped"),
            "max_scale": float(
                _level_drift_scale(index, origin).max() if len(index) else 0.0
            ),
        }
        # Die beiden gezogenen Bausteine als Messwerte: Was wäre je Pfad
        # hinzugekommen, und was ist tatsächlich angekommen? ``applied`` sagt,
        # ob der Schalter im Produktivpfad an ist; ``used``, ob diese Prognose
        # den Baustein gerechnet hat.
        diagnostics["draw_components"] = {
            "ablation": plan.to_dict(),
            "block_residuals": {
                "applied": bool(plan.block_residuals),
                "n_blocks": int(len(block)),
                "n_slots": int(block.shape[1]) if block.ndim == 2 else 0,
                "finite_n": int(np.isfinite(block).sum()),
                "share_missing": (
                    float(1.0 - np.isfinite(block).mean()) if block.size else 1.0
                ),
                "quantiles_eur": _value_quantiles(block),
            },
            "level_offsets": {
                "applied": bool(plan.level_offsets and adaptive_active),
                "usable": offsets_usable,
                "n_days": int(offset_values.size),
                "n_nonzero": int(np.count_nonzero(offset_values)),
                "quantiles_eur": _value_quantiles(offset_values),
                "fence_eur": ADAPTIVE_LEVEL_OFFSET_FENCE_EUR,
                "draw_weighted_median_eur": (
                    _draw_weighted_median(offset_values, cfg)
                    if offsets_usable
                    else None
                ),
            },
        }
    # Feinschliff Phase 2: horizontabhängige Niveau-Drift-Unsicherheit auf den
    # **Pfaden** (nie auf dem Punktpfad ``q50``), **vor** Pfad-Projektion,
    # Quantil-Ordnung und Kalibrierung — jede Stufe danach sieht die
    # vollständige Verteilung, und der Startanker (h = 0 ⇒ δ = 0) sowie die
    # Quantil-Ordnung bleiben erhalten. Die Störung ist bei ``h ≤ 1 h`` null
    # und wächst danach mit ``sqrt((h − 1)/5)`` bis σ̂_ΔL bei +6 h.
    if drift_sigma_eur > 0.0:
        level_drift = _level_drift_component(
            cfg,
            origin,
            index,
            drift_sigma_eur,
            hours=hours,
        )
        # Lageanteil je Zeitpunkt entfernen: Die antithetische Paarung macht
        # den Mittelwert der Störung exakt 0; der Median der **Summe** aus
        # Residuum und Störung ist bei endlicher, schiefer (und hier
        # diskreter) Residuenstichprobe dennoch nicht der Median des
        # Residuums. Ohne diesen Schritt wanderte der Punktpfad um bis zu
        # 1,7 ct/L — genau der Hub, den die Entkopplung vermeiden soll.
        # Dieselbe Idee wie ``_weighted_level_center``: gezogen, aber um die
        # Ziehung zentriert; die anschließende Projektion fängt auf, was der
        # (stetige) Versatz an Monotonie kostet.
        median_before = _path_median(paths)
        # B3: Die Summe ist ein Wegwerf-Puffer — ``overwrite_input`` spart
        # die Median-Kopie darauf (bitgleich, dieselben Ordnungsstatistiken).
        median_after = _path_median(paths + level_drift, overwrite_input=True)
        center = np.where(
            np.isfinite(median_before) & np.isfinite(median_after),
            median_before - median_after,
            0.0,
        )
        level_drift = level_drift + center[None, :]
        # B3: In-Place — spart ein zweites volles Pfad-Array im Peak;
        # dieselbe Elementweise-Addition, also bitgleich.
        paths += level_drift
    if sparse_or_rare_slot.any():
        paths[:, sparse_or_rare_slot] = np.nan
    # Die 12-Uhr-Regel gilt für jedes Szenario, nicht nur für den Median.
    # B15: Pfade je Segment deduplizieren statt jeden Vollpfad einzeln zu
    # projizieren — bitgleich, aber deutlich weniger Projektionsarbeit.
    # B0: Nur mit Diagnose-Wunsch wird eine Kopie der rohen Pfade gehalten.
    raw_paths = paths.copy() if diagnostics is not None else None
    if diagnostics is not None and raw_paths is not None:
        # Stufe 3: roher Bootstrap-Median — nach Residuen-Addition, vor
        # 12-Uhr-Projektion der Pfade und vor der PIT-Kalibrierung.
        diagnostics["level_stages"]["q50_raw"] = _fast_path_quantiles(
            raw_paths, (0.5,)
        )[:, 0]
    paths = project_paths(
        paths,
        index,
        cfg,
        segments=segments,
        day_codes=day_codes,
        day_draws=day_draws,
        # Die Drift-Störung ist je Pfad verschieden: Zeilen mit gleichem
        # Tageszugs-Schlüssel sind dann **nicht** gleich, eine Deduplizierung
        # über den Schlüssel würde die Streuung der Gruppe auf einen Pfad
        # zusammenfalten (gemessen: 63 von 400 Pfaden überschrieben, bis zu
        # 15 ct/L Unterschied). Deshalb nur ohne Drift deduplizieren.
        key_dedup=drift_sigma_eur <= 0.0,
    )
    # B2: Eine nur aus früheren, zeitlich getrennten PITs abgenommene Kurve
    # verschiebt die Rang-Quantile der Bootstrap-Pfade. Danach wird die
    # Rechtsprojektion erneut angewandt: Eine marginal korrekte Verteilung
    # darf niemals einen unzulässigen Preisanstieg in einen einzelnen Pfad
    # zurückbringen. Fehlt/versagt die Kurve, bleibt der Pfad bitgleich.
    from .calibration import calibrate_paths, calibration_for_hours

    calibration = calibration_for_hours(model.get("calibration"), hours)
    if calibration is not None:
        paths = calibrate_paths(paths, calibration)
        paths = project_paths(paths, index, cfg, segments=segments)
        if diagnostics is not None:
            diagnostics["calibration"] = {
                "applied": True,
                "horizon_hours": int(hours),
                "n_pit": calibration.get("n_pit"),
            }
    elif diagnostics is not None:
        diagnostics["calibration"] = {"applied": False, "horizon_hours": int(hours)}
    quantiles = _fast_path_quantiles(paths, QUANTILES)
    supported &= np.isfinite(quantiles).all(axis=1)
    if (
        missingness_policy or MISSINGNESS_POLICY_DEFAULT
    ).strip().lower() == "no_release":
        # Baseline „kein Release bei zu wenig Support" (A21-B5.2): Punkte mit
        # zu wenigen effektiven Draws sind ehrlich nicht freigegeben.
        supported &= release_ok
    quantiles[~supported] = np.nan
    if diagnostics is not None:
        # Alle Stufen auf dieselbe Stützmenge wie die Veröffentlichung legen;
        # Stufe 4 (``q50_final``) folgt unten nach Projektion und Ordnung.
        stages = diagnostics["level_stages"]
        for key in (
            "profile",
            "point_projected",
            "point_raw",
            "point",
            "q50_raw",
            "level_shift_drift",
            "level_shift_anchor",
        ):
            values = np.array(stages[key], dtype=float, copy=True)
            values[~supported] = np.nan
            stages[key] = values
    # Fix 12-Uhr-Verstöße durch wechselnde NaN-Mengen: Selbst wenn jeder
    # Pfad einzeln nicht-steigend ist, kann das Quantil steigen, wenn die
    # Teilmenge der endlichen Pfade wechselt (z. B. Nachtlücke). Die finale
    # Veröffentlichung muss deshalb selbst projiziert werden. Zusätzlich wird
    # die Quantil-Ordnung (q025 ≤ q10 ≤ q50 ≤ q90 ≤ q975) erhalten — min/max
    # zweier fallender Folgen bleibt fallend, daher bleibt die 12-Uhr-Regel
    # nach dem Clippen erhalten.
    raw_quantiles = quantiles.copy() if diagnostics is not None else None
    for qi in range(quantiles.shape[1]):
        column = quantiles[:, qi]
        quantiles[:, qi] = noon_law_projection(
            column,
            index,
            cfg,
            segments=segments,
            anchor=_start_anchor(column, anchor_enabled),
        )
    if diagnostics is not None:
        diagnostics["pava_pool_stats"] = pava_pool_stats(
            cfg,
            segments,
            kernels={
                "harmonic_ar2": (raw_harmonic, point_harmonic),
                "profile_ar2": (raw_profile_point, point_profile),
            },
            paths=(raw_paths, paths),
            quantiles=(raw_quantiles, quantiles),
        )
    # Ordnung je Zeitpunkt wahren (Sicherheitsnetz für unabhängige Projektion)
    # q50 ist Anker, untere Quantile ≤ Anker, obere ≥ Anker.
    # NaN bleibt NaN (ungestützt).
    q50_idx = Q_COLUMNS.index("q50")
    q10_idx = Q_COLUMNS.index("q10")
    q025_idx = Q_COLUMNS.index("q025")
    q90_idx = Q_COLUMNS.index("q90")
    q975_idx = Q_COLUMNS.index("q975")
    # Untere: min erhält fallend
    quantiles[:, q10_idx] = np.where(
        np.isfinite(quantiles[:, q10_idx]) & np.isfinite(quantiles[:, q50_idx]),
        np.minimum(quantiles[:, q10_idx], quantiles[:, q50_idx]),
        quantiles[:, q10_idx],
    )
    quantiles[:, q025_idx] = np.where(
        np.isfinite(quantiles[:, q025_idx]) & np.isfinite(quantiles[:, q10_idx]),
        np.minimum(quantiles[:, q025_idx], quantiles[:, q10_idx]),
        quantiles[:, q025_idx],
    )
    # Obere: max erhält fallend
    quantiles[:, q90_idx] = np.where(
        np.isfinite(quantiles[:, q90_idx]) & np.isfinite(quantiles[:, q50_idx]),
        np.maximum(quantiles[:, q90_idx], quantiles[:, q50_idx]),
        quantiles[:, q90_idx],
    )
    quantiles[:, q975_idx] = np.where(
        np.isfinite(quantiles[:, q975_idx]) & np.isfinite(quantiles[:, q90_idx]),
        np.maximum(quantiles[:, q975_idx], quantiles[:, q90_idx]),
        quantiles[:, q975_idx],
    )
    result = pd.DataFrame(quantiles, index=index, columns=Q_COLUMNS)
    result.index.name = "timestamp"
    result["structure"] = np.where(supported, structure, np.nan)
    result["harmonic_ar2"] = np.where(supported, point_harmonic, np.nan)
    result["profile_ar2"] = (
        np.where(supported, point_profile, np.nan)
        if point_profile is not None
        else np.nan
    )
    result["ensemble"] = np.where(supported, point, np.nan)
    result["naive"] = np.asarray(model["naive_profile"], dtype=float)[slot]
    result["support_days"] = counts[slot]
    result["supported"] = supported
    result["effective_draws"] = effective_draws
    result["null_fill_share"] = null_fill_share
    if diagnostics is not None:
        # Stufe 4: der veröffentlichte Median (nach Projektion, Kalibrierung
        # und Quantil-Ordnung) — identisch zur Spalte ``q50``.
        diagnostics["level_stages"]["q50_final"] = np.array(
            quantiles[:, q50_idx], dtype=float, copy=True
        )
        # Die Kennzahlen gelten in zwei Bezügen, weil der erste allein
        # irreführt: Über **alle** Rasterpunkte liegt ``null_fill_share`` bei
        # 1,0 und ``effective_draws`` bei 0, sobald Nacht-/Schließzeiten im
        # Index stehen — dort gibt es keine Beobachtung und damit auch keine
        # Aussage (``supported`` ist dort schon False). Für die Kalibrierung
        # zählt der zweite Bezug: die **freigegebenen** Zeitpunkte.
        released = np.asarray(supported, dtype=bool)
        diagnostics["missingness"] = {
            "policy": (missingness_policy or MISSINGNESS_POLICY_DEFAULT)
            .strip()
            .lower(),
            "null_fill_share_max": float(null_fill_share.max()) if len(index) else 0.0,
            "effective_draws_min": (
                int(effective_draws.min()) if len(index) else int(cfg.bootstrap_samples)
            ),
            "release_ok_all": bool(release_ok.all()),
            "slots_total": int(len(index)),
            "slots_released": int(released.sum()),
            "released_null_fill_share_max": (
                float(null_fill_share[released].max()) if released.any() else None
            ),
            "released_effective_draws_min": (
                int(effective_draws[released].min())
                if released.any()
                else int(cfg.bootstrap_samples)
            ),
            "released_below_threshold_n": int((~release_ok[released]).sum()),
            # Freigegebene Punkte ohne eine einzige echte Ziehung: Sie tragen
            # nur die 0-Füllung und damit den Punktpfad als Scheinverteilung
            # (Schärfe 0 bei voller Sicherheit). Die Stützmenge der
            # Blockstütze (``counts >= min_slot_days``) sagt dazu nichts: Sie
            # zählt finite Zellen der **Trainingsblöcke**, nicht die
            # tatsächlich gezogenen. Bleibt als Evidenz im Bericht, weil die
            # Freigabe-Regel bewusst Sache der Policy ist.
            "released_without_evidence_n": int((effective_draws[released] == 0).sum()),
        }
        # Phase 2 / Abnahmeprotokoll: die **finale** Pipeline wird nach der
        # nicht-steigenden Projektion und der Kalibrierung geprüft, nicht
        # behauptet. Gemessen werden (a) die Erhaltung des Startankers —
        # der erste veröffentlichte Punkt darf durch die Projektion nicht
        # verschoben werden —, (b) die Quantil-Ordnung, (c) die 12-Uhr-Regel
        # auf der Veröffentlichung und (d) ob die Kalibrierung wirkt, ohne
        # (b)/(c) zu brechen.
        diagnostics["pipeline_check"] = pipeline_check(
            quantiles,
            stages["point_raw"],
            index,
            cfg,
            supported=supported,
            segments=segments,
            at_origin=bool(index[0] == origin),
            calibration_applied=calibration is not None,
            anchor_projection=bool(anchor_enabled),
        )
    if return_paths:
        # P-Seite (Konzept §4.1–4.3): die volle Verteilung mitliefern. An
        # ungestützten Punkten gibt es keine definierte Wahrscheinlichkeit —
        # dort wie bei den Quantilen NaN, damit der Decision Layer sauber
        # zwischen „P=0“ und „keine Aussage“ unterscheiden kann.
        paths[:, ~supported] = np.nan
        return result, paths
    return result


def predict_decision_paths(
    model,
    hours: int = 24,
    *,
    index=None,
    shared_draws: bool = False,
    day_pair: bool = False,
    kind: str = "harmonic_ar2",
    diagnostics: dict | None = None,
    missingness_policy: str = MISSINGNESS_POLICY_DEFAULT,
    min_effective_draws: int | None = None,
    antithetic: bool = False,
) -> np.ndarray:
    """Bootstrap-Pfade des **Entscheidungspfads** (ohne ``level_offsets``/``block_residuals``).

    Saubere Entkopplung von Preisbändern und Entscheidungswahrscheinlichkeit
    (NAS-Befund 28.12.2026, n = 300): Die Quantilbänder bleiben aus dem
    Vollpfad (``predict`` ohne Ablation) — reale Preisunsicherheit und alle
    PICP-Verträge unverändert. Für die Ereignis-Wahrscheinlichkeit
    ``p_wait``/``p_refuel_now`` dagegen werden die Fensterminima nicht aus
    den mit unkonditionierten Komponenten verrauschten Pfaden gezählt:
    Zentrierte Null-Median-Störungen drücken das Horizont-Minimum
    systematisch (Jensen), ``wait`` wirkt künstlich attraktiv.

    Der Entscheidungspfad ist deshalb derselbe ``predict``-Ruf mit
    :data:`DECISION_ABLATION` (gleicher Fit, gleicher Seed, gleiche
    Ziehung): Punktpfad plus median-zentrierter Drift, ohne gezogene
    Tagesniveau-Offsets und ohne gezogene Residuen-Tagesblöcke. Die
    Ablationsschalter ``no_level_offsets``/``no_block_residuals`` bleiben
    damit einzeln wie in der Diagnose schaltbar — der Entscheidungspfad
    ist ihre Kombination. Zurückgegeben werden nur die Pfade; die
    Quantile dieses Laufs sind nicht die Veröffentlichung (die Bänder
    kommen allein aus dem Vollpfad). ``diagnostics`` wird — wenn
    übergeben — von ``predict`` mit ``draw_components`` gefüllt, damit
    die ausgeschlossenen Komponenten prüfbar ausgewiesen sind.
    """
    _frame, paths = predict(
        model,
        hours=hours,
        index=index,
        return_paths=True,
        shared_draws=shared_draws,
        day_pair=day_pair,
        kind=kind,
        diagnostics=diagnostics,
        missingness_policy=missingness_policy,
        min_effective_draws=min_effective_draws,
        antithetic=antithetic,
        ablation=DECISION_ABLATION,
    )
    return paths
