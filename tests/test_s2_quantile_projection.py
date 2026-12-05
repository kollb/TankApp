"""S2: Quantile-vor-PAVA im Replay — Trennung Replay/Live (seit 0.82.0).

Der Replay projiziert die 12-Uhr-Regel nur auf den Quantil-Kurven; der
Live-Pfad bleibt bitgleich beim pfadweisen Verfahren. Diese Tests nageln
den Vertrag fest, den ``docs/referenz/REPLAY.md`` beschreibt:

* ``Config`` bleibt im Live-Default **aus**,
* ``app.replay.replay_config`` schaltet **nur** dort an,
* ``predict`` verweigert Pfade, die im Quantil-Modus nicht projiziert sind,
* ``calibrate_quantiles`` ist bitgleich zur Pfad-Kalibrierung.
"""

from __future__ import annotations

import dataclasses

import numpy as np

from engine.calibration import calibrate_paths, calibrate_quantiles
from engine.config import Config
from engine.models import QUANTILES, project_quantiles


def test_live_default_bleibt_bitgleich():
    """Ohne Replay-Kontext darf nichts angeschaltet sein."""
    assert Config().quantiles_before_projection is False
    assert Config().quantile_projection_levels == ()


def test_replay_config_only_in_replay():
    from app.replay import replay_config

    base = Config()
    assert replay_config(base).quantiles_before_projection is True
    # Der Live-Default wird nicht mutiert (Config ist frozen).
    assert base.quantiles_before_projection is False


def test_replay_config_override_env(monkeypatch):
    from app.replay import replay_config

    base = Config()
    monkeypatch.setenv("TANKAPP_REPLAY_QUANTILE_PROJECTION", "0")
    assert replay_config(base).quantiles_before_projection is False
    monkeypatch.setenv("TANKAPP_REPLAY_QUANTILE_PROJECTION", "1")
    assert replay_config(base).quantiles_before_projection is True


def test_replay_config_is_idempotent():
    from app.replay import replay_config

    once = replay_config(Config())
    assert replay_config(once) == once


def test_quantile_projection_levels_sind_tupel():
    """Die Config wird gehasht — Liste und Tupel wären nicht mehr gleich."""
    cfg = Config(quantile_projection_levels=[0.025, 0.975])
    assert isinstance(cfg.quantile_projection_levels, tuple)
    assert cfg == dataclasses.replace(cfg)


def test_project_quantiles_haelt_nicht_steigende_form():
    index = __import__("pandas").date_range(
        "2026-10-05T10:30Z", periods=576, freq="5min"
    )
    rng = np.random.default_rng(4)
    raw = rng.normal(size=(index.size, 3)).cumsum(axis=0)
    projected = project_quantiles(raw, index, Config())
    assert projected.shape == raw.shape
    assert np.all(np.isfinite(projected))


def test_calibrate_quantiles_ist_bitgleich_zur_pfad_kalibrierung():
    """Monotone PIT-Abbildung auf Kurven == dieselbe auf Pfaden."""
    rng = np.random.default_rng(11)
    levels = np.asarray(QUANTILES, dtype=float)
    spec = {"n_pit": 200, "slope": 1.1, "offset": 0.02, "lo": -1.0, "hi": 1.0}
    paths = rng.normal(size=(2000, 50)).cumsum(axis=0)
    from_paths = np.percentile(calibrate_paths(paths, spec), levels * 100, axis=0).T
    from_curves = calibrate_quantiles(
        np.percentile(paths, levels * 100, axis=0).T, spec, levels
    )
    assert np.abs(from_paths - from_curves).max() == 0.0


def test_quantil_modus_greift_nur_mit_paths_not_needed(series, monkeypatch):
    """Die Kette Config -> fit -> predict: der Modus haengt am Aufrufer.

    ``predict`` liest die Config aus dem **Modell** (``validate_model``),
    nicht aus einem Parameter. Deshalb wird hier ein Modell mit
    ``quantiles_before_projection=True`` gefittet und dann geprueft, dass
    der Modus **nur** ohne Pfadbedarf aktiv wird.
    """
    import pandas as pd

    from engine import models

    cfg = dataclasses.replace(
        Config(train_days=14, min_train_days=7, min_slot_days=2, bootstrap_samples=100),
        quantiles_before_projection=True,
    )
    origin = series.frame.index[-1]
    model = models.fit(series, origin, cfg)
    assert model["config"]["quantiles_before_projection"] is True
    index = pd.date_range(origin, periods=37, freq="5min")

    calls = {"paths": 0, "quantiles": 0}
    original_paths, original_quantiles = models.project_paths, models.project_quantiles
    monkeypatch.setattr(
        models, "project_paths",
        lambda *a, **k: (calls.__setitem__("paths", calls["paths"] + 1),
                         original_paths(*a, **k))[1],
    )
    monkeypatch.setattr(
        models, "project_quantiles",
        lambda *a, **k: (calls.__setitem__("quantiles", calls["quantiles"] + 1),
                         original_quantiles(*a, **k))[1],
    )

    # Mit Pfadbedarf: pfadweise Projektion, kein Quantil-Modus.
    models.predict(model, hours=3, index=index, return_paths=True)
    assert calls == {"paths": 1, "quantiles": 0}

    # Ohne Pfadbedarf: Quantil-Modus, Pfade bleiben unprojiziert.
    calls.update(paths=0, quantiles=0)
    models.predict(
        model, hours=3, index=index, return_paths=True, paths_not_needed=True
    )
    assert calls == {"paths": 0, "quantiles": 1}


def test_live_modell_projiziert_pfadweise(series):
    """Ohne Replay-Kontext bleibt es beim bitgleichen Pfadverfahren."""
    import pandas as pd

    from engine import models

    cfg = Config(train_days=14, min_train_days=7, min_slot_days=2, bootstrap_samples=100)
    origin = series.frame.index[-1]
    model = models.fit(series, origin, cfg)
    frame, paths = models.predict(
        model, hours=3, index=pd.date_range(origin, periods=37, freq="5min"),
        return_paths=True, paths_not_needed=True,
    )
    assert np.isfinite(paths).any()
    assert np.isfinite(frame["q50"].to_numpy(dtype=float)).any()


def test_replay_workers_deckelt_cpu_und_ram(monkeypatch):
    """S5: Der NAS-Deckel gilt fuer Job **und** CLI (eine Wahrheit).

    Ohne RAM-Grenze startet ein 4-Kern-NAS bei B=2000 vier Arbeiter a
    ~0,5 GB und stirbt im OOM-Killer. Beide Waehler muessen dieselbe Zahl
    liefern.
    """
    from app.replay import replay_parallel_workers
    from app.replay_job import REPLAY_WORKER_BYTES, replay_workers

    monkeypatch.delenv("TANKAPP_REPLAY_WORKERS", raising=False)
    monkeypatch.delenv("TANKAPP_REPLAY_MEMORY_MB", raising=False)
    # 1 GB Budget -> hoechstens zwei Arbeiter (0,5 GB je Arbeiter).
    assert replay_workers(memory_budget_bytes=1024**3) == 2
    # Weniger als ein Arbeiter-Budget -> mindestens einer (nie 0).
    assert replay_workers(memory_budget_bytes=REPLAY_WORKER_BYTES // 4) == 1
    # Umgebungs-Deckel schlaegt die CPU-Zahl, die RAM-Grenze schlaegt ihn.
    monkeypatch.setenv("TANKAPP_REPLAY_WORKERS", "6")
    assert replay_workers(memory_budget_bytes=2 * REPLAY_WORKER_BYTES) == 2
    # Der CLI-Waehler delegiert (sonst gaebe es wieder zwei Grenzen).
    assert replay_parallel_workers(1) == 1
    monkeypatch.delenv("TANKAPP_REPLAY_WORKERS", raising=False)
    assert replay_parallel_workers() == replay_workers()
