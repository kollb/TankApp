"""Phase 2: Tagesform g(s) und Niveau ΔL_t sind entkoppelt.

Der Testmarkt ist bewusst einfach: ein konstantes Tagesprofil plus ein
stückweise konstantes Niveau. Damit ist die Wahrheit bekannt und jede
Behauptung über Niveau, AR(2)-Zustand und Startanker prüfbar, ohne auf
Modellgüte zu hoffen (das macht der A/B-Backtest, ``data-tools/
ab_backtest.py``).
"""

from __future__ import annotations

import copy
import warnings
import importlib.util
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from engine.config import Config
from engine.data import normalize_observations, prepare_series
from engine.models import (
    ADAPTIVE_LEVEL_NOON_WEIGHT,
    LEVEL_DRIFT_SIGMA_DEFAULT_EUR,
    LEVEL_DRIFT_SIGMA_MAX_EUR,
    LEVEL_DRIFT_SIGMA_MIN_EUR,
    _level_drift_component,
    _path_median,
    fit,
    level_anchor_mode,
    level_drift_sigma,
    predict,
)

ROOT = Path(__file__).resolve().parents[1]


def _frame(days: int, level_ct: np.ndarray, *, start: str = "2026-06-01"):
    """Konstantes Tagesprofil (±1 ct) plus vorgegebenes Tagesniveau in ct.

    ``level_ct`` hat einen Eintrag je Kalendertag; das Niveau springt also
    um Mitternacht und ist am Morgen danach vollständig sichtbar.
    """
    index = pd.date_range(start, periods=days * 288, freq="5min", tz="Europe/Berlin")
    hour = np.asarray(index.hour + index.minute / 60, dtype=float)
    day = np.arange(len(index)) // 288
    price = (
        1.70
        + 0.01 * np.cos(hour * 2 * np.pi / 24)
        + np.asarray(level_ct, dtype=float)[day] / 100.0
    )
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": price,
            "status": "open",
            "source": "influxdb",
        }
    )


def _series(frame, cfg):
    normalized, _ = normalize_observations(frame, cfg)
    return prepare_series(normalized, cfg)[0]


def _level(model: dict) -> float:
    return float(model["market_drift"]["adaptive_level_eur"]["profile_ar2"]["eur"])


def _levels_equal(*, days: int, size_ct: float, start_day: int) -> np.ndarray:
    level = np.zeros(days)
    level[start_day:] = size_ct
    return level


@pytest.fixture
def jump_series(cfg):
    """Niveau +5 ct ab Tag 15, Ursprung zwei Tage später (Wechsel sichtbar)."""
    return _series(_frame(20, _levels_equal(days=20, size_ct=5.0, start_day=15)), cfg)


@pytest.fixture
def flat_series(cfg):
    return _series(_frame(20, np.zeros(20)), cfg)


def test_config_rejects_unknown_level_anchor():
    with pytest.raises(ValueError, match="level_anchor"):
        Config(level_anchor="irgendwas")
    assert Config(level_anchor="LEGACY").level_anchor == "legacy"
    assert level_anchor_mode(Config()) == "adaptive"


def test_adaptive_level_reads_the_visible_step(jump_series, cfg):
    """Ein **vor** dem Ursprung sichtbarer Sprung steht sofort im Niveau."""
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    model = fit(jump_series, origin, cfg)
    level = _level(model)
    assert model["market_drift"]["level_anchor"] == "adaptive"
    # Der Sprung ist zwei Tage alt: das Niveau kennt ihn vollständig.
    assert 4.0 <= level * 100.0 <= 5.5
    detail = model["market_drift"]["adaptive_level_eur"]["profile_ar2"]
    assert detail["applied"] is True
    assert detail["reason"] is None  # kein Deckel, keine Rauschschwelle
    assert detail["capped"] is False
    assert detail["freshness"] > 0.95


def test_legacy_fits_no_level(jump_series, cfg):
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    model = fit(jump_series, origin, replace(cfg, level_anchor="legacy"))
    assert model["market_drift"]["level_anchor"] == "legacy"
    assert _level(model) == 0.0
    # Die frühere Tages-Lücke bleibt als Messgröße im Artefakt — nur ohne
    # Wirkung auf den Punktpfad.
    assert model["market_drift"]["level_gap_eur"]["profile_ar2"]["eur"] > 0.03


def test_level_applies_in_the_running_segment(jump_series, cfg):
    """Kern des Fehlers von vorher: ``steps == 0`` hieß „kein Niveau“.

    Innerhalb des laufenden Mittagssegments — genau dort, wo ein Sprung
    sichtbar wird — muss das Niveau bereits wirken.
    """
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    diagnostics: dict = {}
    model = fit(jump_series, origin, cfg)
    forecast = predict(model, hours=2, kind="profile_ar2", diagnostics=diagnostics)
    stages = diagnostics["level_stages"]
    assert int(stages["steps"][0]) == 0
    assert stages["level_anchor"] == "adaptive"
    assert stages["level_shift"][0] == pytest.approx(_level(model), abs=1e-9)
    # Der erste veröffentlichte Punkt liegt am Markt, nicht auf dem
    # 14-Tage-Mittelprofil des Vorsprungsniveaus.
    assert forecast["q50"].iloc[0] == pytest.approx(1.75, abs=0.01)


def test_legacy_point_lags_inside_the_running_segment(jump_series, cfg):
    """Der alte Fehler in einer Zeile: im laufenden Segment fehlt das Niveau.

    Der Legacy-Modus setzt die Niveau-Lücke erst ab ``steps > 0`` — also erst
    an der nächsten 12-Uhr-Grenze. Von 08:30 bis 12:00 (dem Sprung schon zwei
    Tage hinterher) prognostiziert er deshalb auf dem alten Niveau.
    """
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    legacy = fit(jump_series, origin, replace(cfg, level_anchor="legacy"))
    adaptive = fit(jump_series, origin, cfg)
    lagging = predict(legacy, hours=2, kind="profile_ar2")["q50"]
    current = predict(adaptive, hours=2, kind="profile_ar2")["q50"]
    # +1 h liegt mitten im laufenden Segment (vor der 12-Uhr-Grenze).
    assert lagging.iloc[12] < current.iloc[12] - 0.02
    # Am Ursprung selbst trägt der Legacy-Modus einen Teil über den
    # AR(2)-Zustand (die Residuen enthalten den Sprung noch) — genau die
    # doppelte Zählung, die Phase 2 trennt.
    assert abs(float(np.asarray(legacy["profile_state"]).max())) > 0.02
    assert abs(float(np.asarray(adaptive["profile_state"]).max())) < 1e-9


def test_adaptive_level_is_zero_without_step(flat_series, cfg):
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    model = fit(flat_series, origin, cfg)
    assert abs(_level(model)) < 1e-9
    detail = model["market_drift"]["adaptive_level_eur"]["profile_ar2"]
    assert detail["applied"] is True
    assert detail["reason"] == "below_noise_floor"


def test_noon_spike_is_damped_against_a_sustained_step(cfg):
    """Ein einzelner 12-Uhr-Tick ist kein dauerhaftes Niveau."""
    days = 20
    spike = _frame(days, np.zeros(days))
    local = pd.DatetimeIndex(spike["timestamp"]).tz_convert("Europe/Berlin")
    minutes = local.hour * 60 + local.minute
    day4 = local.normalize() == pd.Timestamp("2026-06-18", tz="Europe/Berlin")
    window = day4 & (minutes >= 12 * 60 + 5) & (minutes < 12 * 60 + 20)
    spike.loc[window, "price"] = spike.loc[window, "price"] + 0.06
    origin = pd.Timestamp("2026-06-18 14:00", tz="Europe/Berlin")
    level_spike = _level(fit(_series(spike, cfg), origin, cfg))

    sustained = _frame(days, np.zeros(days))
    moved = day4 & (minutes >= 12 * 60 + 5)
    sustained.loc[moved, "price"] += 0.06
    level_step = _level(fit(_series(sustained, cfg), origin, cfg))

    assert level_step > 0.015
    assert level_spike <= ADAPTIVE_LEVEL_NOON_WEIGHT * level_step


def test_ar_state_and_blocks_run_on_level_cleaned_residuals(jump_series, cfg):
    """AR(2) und Tagesblöcke dürfen den Sprung nicht ein zweites Mal tragen."""
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    adaptive = fit(jump_series, origin, cfg)
    legacy = fit(jump_series, origin, replace(cfg, level_anchor="legacy"))
    assert abs(float(np.asarray(adaptive["profile_state"]).max())) < abs(
        float(np.asarray(legacy["profile_state"]).max())
    )
    # Die Tages-Offsets sind zentriert: der Tages-Niveauunterschied steckt im
    # Niveau, nicht in den gezogenen Blöcken.
    offsets = np.asarray(
        adaptive["market_drift"]["level_offsets_eur"]["profile_ar2"], dtype=float
    )
    assert offsets.size >= 5
    assert float(np.median(offsets)) == pytest.approx(0.0, abs=1e-9)
    assert float(np.ptp(offsets)) <= 0.05


def test_anchor_projection_never_lifts_the_start_anchor(jump_series, cfg):
    """Der Startanker bleibt, was er war; nur die Projektion nach unten ist frei."""
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    on = fit(jump_series, origin, cfg)
    off = fit(jump_series, origin, replace(cfg, anchor_projection=False))
    with_anchor = predict(on, hours=4, kind="profile_ar2")["q50"].to_numpy()
    without = predict(off, hours=4, kind="profile_ar2")["q50"].to_numpy()
    # Bis zur nächsten 12-Uhr-Grenze (dem erlaubten Sprung) gilt: gehalten
    # heißt nicht angehoben.
    until_noon = pd.DatetimeIndex(predict(on, hours=4, kind="profile_ar2").index)
    local = until_noon.tz_convert("Europe/Berlin")
    before_noon = np.asarray(local.hour < 12)
    assert np.all(with_anchor[before_noon] <= without[before_noon] + 1e-12)


# ---------------------------------------------------------------------------
# Feinschliff: horizontabhängige Niveau-Drift-Unsicherheit (+6 h PICP95).
#
# Der adaptive Anker misst das Niveau am Cutoff; seine *Wanderung* über die
# nächsten Stunden war in den niveau-bereinigten Residuen nicht mehr enthalten.
# Der Baustein ergänzt sie ausschließlich auf den Bootstrap-Pfaden — der
# Punktpfad q50 darf sich nicht bewegen, +1 h nicht aufgehen, +6 h messbar
# breiter werden.
# ---------------------------------------------------------------------------
def _wander_frame(days: int, *, step_ct: float = 0.25) -> pd.DataFrame:
    """Tagesprofil plus **nicht wiederholendes** Niveau-Wandern (Random Walk).

    Ein rein tagesperiodisches Wandern (Sinus) würde das Slot-Profil g(s)
    aufsaugen — es wäre keine Niveau-Unsicherheit, sondern Tagesform. Erst der
    Zufallspfad je Tag ist das, was der adaptive Anker als ΔL_t führt und was
    über sechs Stunden wandert.
    """
    index = pd.date_range(
        "2026-06-01", periods=days * 288, freq="5min", tz="Europe/Berlin"
    )
    hour = np.asarray(index.hour + index.minute / 60, dtype=float)
    rng = np.random.default_rng(11)
    walk = np.cumsum(rng.normal(0.0, step_ct, len(index))) / 100.0
    walk -= walk.mean()
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": 1.70 + 0.01 * np.cos(hour * 2 * np.pi / 24) + walk,
            "status": "open",
            "source": "influxdb",
        }
    )


def _sigma_of(model: dict, kernel: str = "profile_ar2") -> float:
    return float(model["market_drift"]["level_drift_sigma_eur"][kernel]["sigma_eur"])


def _with_sigma(model: dict, sigma: float) -> dict:
    """Kopie des Artefakts mit vorgegebener Drift-Streuung (Gegenprobe)."""
    clone = copy.deepcopy(model)
    for key in ("harmonic_ar2", "profile_ar2"):
        clone["market_drift"]["level_drift_sigma_eur"][key]["sigma_eur"] = sigma
    return clone


def test_level_drift_sigma_reads_the_intraday_wander(cfg):
    """MAD der Sechs-Stunden-Änderung misst die Wanderung, nicht den Rauschpegel."""
    index = pd.date_range(
        "2026-06-01", periods=5 * 288, freq="5min", tz="Europe/Berlin"
    )
    minutes = np.arange(len(index), dtype=float) * float(cfg.step_minutes)
    trace = 0.008 * np.sin(2 * np.pi * minutes / (24 * 60))
    detail = level_drift_sigma(trace, index, cfg)
    assert detail["applied"] is True
    assert detail["reason"] is None
    assert detail["method"] == "robust_mad_level_change"
    # Nur Paare innerhalb eines lokalen Kalendertags — 5 Tage × (288 − 72).
    assert detail["n_pairs"] == 5 * (288 - 72)
    assert LEVEL_DRIFT_SIGMA_MIN_EUR < detail["sigma_eur"] < LEVEL_DRIFT_SIGMA_MAX_EUR
    assert detail["clipped"] is False
    # Doppelte Wanderung → doppelte Streuung (maßstabsgetreu, keine Schwelle).
    doubled = level_drift_sigma(2 * trace, index, cfg)
    assert doubled["sigma_eur"] == pytest.approx(2 * detail["sigma_eur"], rel=0.02)
    assert doubled["clipped"] is False
    huge = level_drift_sigma(10 * trace, index, cfg)
    assert huge["sigma_eur"] == LEVEL_DRIFT_SIGMA_MAX_EUR
    assert huge["clipped"] is True


def test_level_drift_sigma_falls_back_honestly(cfg):
    """Ruhige Reihe → Untergrenze; ohne Daten wird **nichts** modelliert.

    Ein ruhiger Markt ist nicht driftfrei (Untergrenze 0,4 ct/L), aber eine zu
    kurze Reihe oder ein fehlendes Niveau ist keine Schätzung: dann bleibt der
    Baustein aus (`applied=False`) und der Rückfallwert dokumentiert nur, was
    gegolten hätte — dieselbe Regel wie beim Feiertags-Dummy („nicht geraten“).
    """
    index = pd.date_range(
        "2026-06-01", periods=3 * 288, freq="5min", tz="Europe/Berlin"
    )
    calm = level_drift_sigma(np.zeros(len(index)), index, cfg)
    assert calm["sigma_eur"] == LEVEL_DRIFT_SIGMA_MIN_EUR
    assert calm["raw_eur"] == 0.0
    assert calm["clipped"] is True
    assert calm["applied"] is True
    assert calm["reason"] is None
    # Zu kurze Reihe (weniger Paare als die Mindestmenge) → aus, nicht raten.
    short = level_drift_sigma(
        np.zeros(24), pd.date_range("2026-06-01", periods=24, freq="5min"), cfg
    )
    assert short["reason"] == "too_few_pairs"
    assert short["applied"] is False
    assert short["sigma_eur"] == LEVEL_DRIFT_SIGMA_DEFAULT_EUR
    assert short["n_pairs"] == 0
    # Kein Niveau im Trace → ebenfalls aus.
    none = level_drift_sigma(np.full(len(index), np.nan), index, cfg)
    assert none["reason"] == "no_level"
    assert none["applied"] is False


def test_level_drift_component_is_zero_until_one_hour_and_antithetic(cfg):
    """δ(h) wirkt erst nach 1 h, wächst bis σ̂ bei 6 h und ist mittelwertfrei."""
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    index = pd.date_range(origin, periods=24 * 12, freq="5min")
    sigma = 0.01
    component = _level_drift_component(cfg, origin, index, sigma, hours=24)

    def column(hours: float) -> np.ndarray:
        return component[
            :, int(np.flatnonzero(index == origin + pd.Timedelta(hours=hours))[0])
        ]

    assert np.all(column(0) == 0.0)
    assert np.all(column(1) == 0.0)
    # Antithetische Paare: Summe **und** Median bleiben exakt 0 — der
    # Punktpfad kann durch die Störung nicht wandern.
    assert np.allclose(component.mean(axis=0), 0.0, atol=1e-12)
    assert np.allclose(np.median(component, axis=0), 0.0, atol=1e-12)
    # Skalierung sqrt((h−1)/5): bei 3 h die halbe Varianz, bei 6 h σ̂.
    nonzero = column(3) != 0.0
    ratio = column(6)[nonzero] / column(3)[nonzero]
    assert np.allclose(ratio, np.sqrt(5.0 / 2.0))
    assert np.max(np.abs(column(6))) <= 4.0 * sigma
    # Ab +6 h **sättigt** die Störung: Kein unbelegtes Weiterwachsen mit
    # sqrt(h) — die 72-h-Hülle würde sonst um die Hälfte aufgebläht.
    assert np.array_equal(column(12), column(6))
    assert np.array_equal(column(18), column(6))
    # Ableitbar statt zustandsbehaftet: derselbe Samen liefert dieselbe Störung
    # (Marktgleichlauf über Stationen, A11) — kein verbrauchter RNG-Zustand.
    again = _level_drift_component(cfg, origin, index, sigma, hours=24)
    assert np.array_equal(component, again)
    # Auch eine andere Station (andere Config, gleicher Samen/Horizont) zieht
    # dieselben ε: genau die comonotone Kopplung, die A11 verlangt.
    other_station = replace(cfg, train_days=21, min_train_days=14, seed=cfg.seed)
    assert np.array_equal(
        component, _level_drift_component(other_station, origin, index, sigma, hours=24)
    )
    assert not np.array_equal(
        component, _level_drift_component(cfg, origin, index, sigma, hours=12)
    )
    # Ungerade Ziehung: die mittlere Karte ist exakt 0, damit der Mittelwert
    # trotz fehlendem Partner null bleibt (Config erlaubt 101 Ziehungen).
    odd = replace(cfg, bootstrap_samples=101)
    odd_component = _level_drift_component(odd, origin, index, sigma, hours=24)
    assert odd_component.shape == (101, len(index))
    assert np.allclose(odd_component.mean(axis=0), 0.0, atol=1e-15)
    assert np.allclose(np.median(odd_component, axis=0), 0.0, atol=1e-15)
    # Ein-Stunden-Horizont: der Baustein ist komplett wirkungslos.
    one_hour = pd.date_range(origin, periods=12, freq="5min")
    assert not _level_drift_component(cfg, origin, one_hour, sigma, hours=1).any()


def test_drift_sigma_is_part_of_the_adaptive_artifact(jump_series, cfg):
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    adaptive = fit(jump_series, origin, cfg)
    spec = adaptive["market_drift"]["level_drift_sigma_eur"]
    assert spec["method"] == "robust_mad_six_hour_level_change"
    assert LEVEL_DRIFT_SIGMA_MIN_EUR <= _sigma_of(adaptive) <= LEVEL_DRIFT_SIGMA_MAX_EUR
    # Legacy fittet kein Niveau — dann gibt es auch keine Drift-Streuung.
    legacy = fit(jump_series, origin, replace(cfg, level_anchor="legacy"))
    assert "level_drift_sigma_eur" not in legacy["market_drift"]


def test_drift_keeps_the_point_path_and_widens_the_six_hour_band(cfg):
    """Kernauflage: q50_raw bleibt, +6 h wird breiter, +1 h geht nicht auf."""
    origin = pd.Timestamp("2026-06-16 08:30", tz="Europe/Berlin")
    series = _series(_wander_frame(20), cfg)
    model = fit(series, origin, cfg)
    sigma = _sigma_of(model, "harmonic_ar2")
    # Über dem Boden geschätzt: dieses Niveau wandert real, nicht nur im Rauschen.
    assert sigma > LEVEL_DRIFT_SIGMA_MIN_EUR
    on_diag: dict = {}
    on, _ = predict(model, 24, return_paths=True, diagnostics=on_diag)
    off_diag: dict = {}
    off, _ = predict(
        _with_sigma(model, 0.0), 24, return_paths=True, diagnostics=off_diag
    )
    assert on_diag["level_drift"]["applied"] is True
    assert on_diag["level_drift"]["sigma_eur"] == sigma
    assert off_diag["level_drift"]["applied"] is False

    def position(hours: float) -> int:
        return int(np.flatnonzero(on.index == origin + pd.Timedelta(hours=hours))[0])

    # 1. Der Punktpfad ist unverändert — die halbierte Bias bleibt erhalten.
    # ``q50_raw`` ist bitgleich (die Störung ist je Zeitpunkt median-zentriert).
    a = np.asarray(on_diag["level_stages"]["q50_raw"], dtype=float)
    b = np.asarray(off_diag["level_stages"]["q50_raw"], dtype=float)
    both = np.isfinite(a) & np.isfinite(b)
    assert both.any()
    assert np.max(np.abs(a[both] - b[both])) < 0.0005  # 0,05 ct/L
    # Der **veröffentlichte** Median läuft durch die 12-Uhr-Projektion, und eine
    # breitere Verteilung wird dort häufiger gepoolt: ein kleiner, gemessener
    # Resthub (hier < 1 ct/L) — dokumentiert in LEVEL-ENTKOPPLUNG.md. Der
    # gepaarte A/B-Lauf zeigt, dass Signed Bias und MAE davon unberührt bleiben.
    fa = np.asarray(on_diag["level_stages"]["q50_final"], dtype=float)
    fb = np.asarray(off_diag["level_stages"]["q50_final"], dtype=float)
    finite = np.isfinite(fa) & np.isfinite(fb)
    assert np.max(np.abs(fa[finite] - fb[finite])) < 0.01  # 1 ct/L

    def width(frame, hours: float) -> float:
        row = frame.iloc[position(hours)]
        return float(row["q975"] - row["q025"])

    # 2. +6 h messbar breiter, +1 h praktisch unverändert.
    widen_6h = width(on, 6) - width(off, 6)
    widen_1h = width(on, 1) - width(off, 1)
    assert widen_6h > 0.01  # ≥ 1 ct/L Zugewinn auf der 95-%-Hülle
    assert abs(widen_1h) < 0.003  # < 0,3 ct/L — +1 h bleibt scharf
    assert abs(widen_1h) < widen_6h / 4
    assert width(on, 6) > width(on, 1)


def test_drift_widening_needs_an_adaptive_artifact(jump_series, cfg):
    """Ohne Drift-Eintrag (Altartefakt) bleibt die Prognose bitgleich."""
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    model = fit(jump_series, origin, cfg)
    stripped = copy.deepcopy(model)
    stripped["market_drift"].pop("level_drift_sigma_eur")
    diag: dict = {}
    with_key = predict(model, 24, kind="profile_ar2")
    without = predict(stripped, 24, kind="profile_ar2", diagnostics=diag)
    assert diag["level_drift"]["applied"] is False
    # Die Punktspalten sind identisch; nur die Bänder werden breiter.
    for column in ("structure", "profile_ar2", "harmonic_ar2", "ensemble"):
        pd.testing.assert_series_equal(with_key[column], without[column], obj=column)
    with_width = with_key["q975"] - with_key["q025"]
    without_width = without["q975"] - without["q025"]
    assert float(with_width.max()) > float(without_width.max()) + 0.001
    # Ein Artefakt, das die Schätzung selbst als „nicht anwendbar“ markiert
    # (zu kurze Reihe, kein Niveau), prognostiziert exakt wie ohne Feld.
    unavailable = copy.deepcopy(model)
    for kernel in ("harmonic_ar2", "profile_ar2"):
        unavailable["market_drift"]["level_drift_sigma_eur"][kernel]["applied"] = False
    diag_unavailable: dict = {}
    pd.testing.assert_frame_equal(
        predict(unavailable, 24, kind="profile_ar2", diagnostics=diag_unavailable),
        without,
    )
    assert diag_unavailable["level_drift"]["applied"] is False


def test_drift_keeps_the_projection_from_folding_paths_together(jump_series, cfg):
    """Die Schlüssel-Deduplizierung der 12-Uhr-Projektion (B15) darf mit Drift
    **nicht** greifen.

    Sie ist nur zulässig, solange Zeilen mit gleichem Tageszugs-Schlüssel
    bitgleich sind. Die Drift-Störung ist je Pfad verschieden — mit Dedup
    würde die Projektion *eines* Pfads still auf seine ganze Schlüsselgruppe
    geschrieben (gemessen: 63 von 400 Pfaden überschrieben, bis zu 15 ct/L
    Unterschied). Gegenprobe: ohne Drift bleibt die Dedup aktiv.
    """
    origin = pd.Timestamp("2026-06-18 08:30", tz="Europe/Berlin")
    model = fit(jump_series, origin, cfg)
    with_drift = predict(model, 24, kind="profile_ar2", return_paths=True)[1]
    assert len(np.unique(with_drift, axis=0)) == with_drift.shape[0]
    without = predict(
        _with_sigma(model, 0.0), 24, kind="profile_ar2", return_paths=True
    )[1]
    # Ohne Drift wiederholen sich die Zeilen je Schlüssel — die Dedup läuft.
    assert len(np.unique(without, axis=0)) < without.shape[0]


# ---------------------------------------------------------------------------
# Der A/B-Backtest selbst: Label und Urteil sind prüfbar, nicht erzählt.
# ---------------------------------------------------------------------------
def _load_ab():
    path = ROOT / "data-tools/ab_backtest.py"
    spec = importlib.util.spec_from_file_location("tankapp_ab_backtest", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def ab():
    return _load_ab()


def test_pit_label_ignores_a_jump_after_the_origin(ab):
    """Ein 12-Uhr-Sprung ist um 08:30 nicht sichtbar — und zählt nicht."""
    index = pd.date_range(
        "2026-06-01", periods=6 * 288, freq="5min", tz="Europe/Berlin"
    )
    local = index
    price = np.full(len(index), 1.70)
    # Ab dem vierten Tag (12:00 Uhr) liegt der Preis 6 ct höher.
    noon_day = local.normalize()[0] + pd.Timedelta(days=4) + pd.Timedelta(hours=12)
    price[local >= noon_day] += 0.06
    truth = pd.Series(price, index=index)
    morning = (
        local.normalize()[0] + pd.Timedelta(days=4) + pd.Timedelta(hours=8, minutes=30)
    )
    afternoon = local.normalize()[0] + pd.Timedelta(days=4) + pd.Timedelta(hours=15)
    assert ab.pit_level_change(truth, morning, 3.0) is False
    assert ab.pit_level_change(truth, afternoon, 3.0) is True
    # Die Schwelle ist ein Parameter, kein Gefühl.
    assert ab.pit_level_change(truth, afternoon, 3.0, recent_hours=0.5) is True


def _horizon(*, blocks: int, mean: float, low: float, high: float) -> dict:
    entry = {
        "n_blocks": blocks,
        "mean": mean,
        "ci_low": low,
        "ci_high": high,
        "excludes_zero": (
            None if low is None or high is None else bool(low > 0 or high < 0)
        ),
    }
    return {"paired": {"level_change": {"mae_ct": entry, "abs_bias_ct": dict(entry)}}}


def _summary(
    horizons: dict[str, dict],
    *,
    picp: float = 95.0,
    brier: float = 0.2,
    n_points: int = 84,
    n_level_change: int = 20,
):
    return {
        "n_level_change_points": n_level_change,
        "horizons": {
            name: {
                "n_points": n_points,
                "A": {"picp95_pct": picp, "brier": brier},
                "B": {"picp95_pct": picp, "brier": brier},
                **entry,
            }
            for name, entry in horizons.items()
        },
    }


def test_verdict_requires_significance_not_just_a_sign(ab):
    """Ein Mittelwert unter 0 ohne KI ist kein Nachweis — die Regel bleibt hart."""
    weak = _summary(
        {
            f"{h}h": _horizon(blocks=7, mean=-0.2, low=-0.9, high=0.4)
            for h in (1, 3, 6, 12)
        }
    )
    assert ab.verdict(weak)["model_b_adopted"] is False

    strong = _summary(
        {
            f"{h}h": _horizon(blocks=7, mean=-2.0, low=-3.0, high=-1.0)
            for h in (1, 3, 6, 12)
        }
    )
    assert ab.verdict(strong)["model_b_adopted"] is True


def test_verdict_rejects_a_significant_regression_on_a_primary_horizon(ab):
    horizons = {
        f"{h}h": _horizon(blocks=7, mean=-2.0, low=-3.0, high=-1.0) for h in (1, 3, 12)
    }
    horizons["6h"] = _horizon(blocks=7, mean=0.8, low=0.2, high=1.4)
    result = ab.verdict(_summary(horizons))
    assert result["model_b_adopted"] is False
    assert result["criteria"]["per_horizon"]["6h"]["significantly_worse"] is True


def test_verdict_accepts_a_wash_on_the_secondary_horizon(ab):
    """+12 h kreuzt die nächste 12-Uhr-Grenze: dort genügt „nicht schlechter“."""
    horizons = {
        f"{h}h": _horizon(blocks=7, mean=-2.0, low=-3.0, high=-1.0) for h in (1, 3, 6)
    }
    horizons["12h"] = _horizon(blocks=7, mean=0.2, low=-0.5, high=0.9)
    result = ab.verdict(_summary(horizons))
    assert result["model_b_adopted"] is True
    assert result["criteria"]["per_horizon"]["12h"]["role"] == "secondary"


def test_verdict_changes_nothing_on_picp_or_brier(ab):
    horizons = {
        f"{h}h": _horizon(blocks=7, mean=-2.0, low=-3.0, high=-1.0)
        for h in (1, 3, 6, 12)
    }
    summary = _summary(horizons, picp=95.0, brier=0.2)
    summary["horizons"]["3h"]["B"]["picp95_pct"] = 93.0
    assert ab.verdict(summary)["model_b_adopted"] is False
    summary = _summary(horizons, picp=95.0, brier=0.2)
    summary["horizons"]["3h"]["B"]["brier"] = 0.30
    assert ab.verdict(summary)["model_b_adopted"] is False


def test_verdict_is_honest_without_evidence(ab):
    """Null Blöcke heißt „ohne Aussage“, nicht „bestanden“ — und nicht „nein“."""
    horizons = {
        f"{h}h": _horizon(blocks=0, mean=None, low=None, high=None)
        for h in (1, 3, 6, 12)
    }
    result = ab.verdict(_summary(horizons, n_level_change=0))
    assert result["criteria"]["per_horizon"]["1h"]["evidence"] == "no_evidence"
    assert result["criteria"]["primary_horizons_with_significant_evidence"] == 0
    assert result["model_b_adopted"] is False
    assert result["status"] == "inconclusive"
    assert "Holdout" in result["reason"]


def test_verdict_decides_when_coverage_fails_even_without_level_changes(ab):
    """PICP und Brier hängen nicht an Niveauwechsel-Tagen — sie entscheiden immer."""
    horizons = {
        f"{h}h": _horizon(blocks=0, mean=None, low=None, high=None)
        for h in (1, 3, 6, 12)
    }
    summary = _summary(horizons, picp=95.0, brier=0.2)
    summary["horizons"]["3h"]["B"]["picp95_pct"] = 90.0
    result = ab.verdict(summary)
    assert result["status"] == "rejected"
    assert "PICP95" in result["reason"]


def test_verdict_does_not_judge_coverage_on_too_few_points(ab):
    """28 Punkte auf +12 h: ein Treffer ist 3,6 pp — daraus kein Urteil bauen."""
    horizons = {
        f"{h}h": _horizon(blocks=7, mean=-2.0, low=-3.0, high=-1.0)
        for h in (1, 3, 6, 12)
    }
    summary = _summary(horizons, picp=100.0, brier=0.2)
    summary["horizons"]["12h"]["n_points"] = 28
    summary["horizons"]["12h"]["B"]["picp95_pct"] = 85.7
    summary["horizons"]["12h"]["A"]["picp95_pct"] = 89.3
    result = ab.verdict(summary)
    assert result["criteria"]["picp95_not_worse"] is True
    assert result["model_b_adopted"] is True


def test_block_bootstrap_reports_a_direction(ab):
    diffs = np.full(10, -2.0)
    ci = ab.block_bootstrap_ci(diffs, samples=200, seed=3)
    assert ci["n_blocks"] == 10
    assert ci["ci_high"] < 0.0
    assert ci["excludes_zero"] is True
    assert ab.block_bootstrap_ci(np.array([]), samples=10, seed=1)["mean"] is None


def test_path_median_matches_nanmedian_on_mixed_columns():
    """Der schnelle Weg (endliche Spalten) ist bitgleich zu ``np.nanmedian``."""
    rng = np.random.default_rng(3)
    paths = rng.normal(size=(64, 7))
    paths[:, 3] = np.nan  # ungestützte Spalte bleibt NaN
    paths[5:9, 5] = np.nan  # gemischte Spalte
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="All-NaN slice")
        expected = np.nanmedian(paths, axis=0)
    got = _path_median(paths)
    np.testing.assert_array_equal(np.isnan(got), np.isnan(expected))
    finite = np.isfinite(expected)
    np.testing.assert_array_equal(got[finite], expected[finite])
    assert _path_median(np.empty((0, 0), dtype=float)).size == 0
