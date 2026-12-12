"""A1 — Modellstand-Identität: ``model_id``/``model_version``/``trained_at``.

Der Fit trägt seit 0.90.0 drei Anzeigefelder:

* ``model_id`` — deterministische Inhalts-ID (kanonisches JSON über
  ``MODEL_ID_FIELDS`` + numpy/pandas-Version, ``mid_`` + sha256[:24]),
  **ohne** Wall-Clock;
* ``model_version`` — ``harmonic_ar2-schema{SCHEMA_VERSION}``;
* ``trained_at`` — UTC-Zeitpunkt des Fits, Sekundenauflösung.

Geprüft wird die Vertragsseite: gleiche Daten ⇒ gleiche ID (auch bei
verschiedenem ``trained_at``), geänderte Parameter ⇒ neue ID, Altmodelle
ohne die Felder bleiben gültig, und ``predict`` ist bitgleich zu vor A1.
"""

import datetime as dt
import types

import numpy as np
from pandas.testing import assert_frame_equal

from engine import models as models_module
from engine.models import (
    MODEL_VERSION,
    compute_model_id,
    fit,
    model_identity,
    predict,
    validate_model,
)

IDENTITY_FIELDS = ("model_id", "model_version", "trained_at")


def _without_identity(model: dict) -> dict:
    return {key: value for key, value in model.items() if key not in IDENTITY_FIELDS}


def test_fit_traegt_drei_identitaetsfelder(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    assert model["model_version"] == MODEL_VERSION == "harmonic_ar2-schema3"
    assert model["model_id"].startswith("mid_")
    assert len(model["model_id"]) == len("mid_") + 24
    # ISO-8601 mit Sekunden, UTC.
    stamp = dt.datetime.fromisoformat(model["trained_at"])
    assert stamp.tzinfo is not None
    assert model["trained_at"].endswith("+00:00")
    # Die ID ist aus dem Inhalt gerechnet und damit reproduzierbar.
    assert compute_model_id(model) == model["model_id"]


def test_zwei_fits_gleicher_daten_gleiche_id_trotz_verschiedenem_trained_at(
    series, cfg, monkeypatch
):
    real = models_module.dt
    calls = {"n": 0}

    class _Clock:
        @classmethod
        def now(cls, tz=None):
            calls["n"] += 1
            return real.datetime(2026, 3, calls["n"], 8, 30, tzinfo=tz)

    monkeypatch.setattr(
        models_module,
        "dt",
        types.SimpleNamespace(datetime=_Clock, timezone=real.timezone),
    )
    first = fit(series, "2026-08-01", cfg)
    second = fit(series, "2026-08-01", cfg)
    assert first["trained_at"] != second["trained_at"]
    assert first["model_id"] == second["model_id"]


def test_model_id_reagiert_auf_beta_und_residual_blocks(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    base = model["model_id"]

    beta = np.array(model["beta"], dtype=float)
    beta[0] += 0.001
    assert compute_model_id({**model, "beta": beta}) != base

    # Ganzer Block um einen Offset: ``NaN``-Einträge (fehlende Tage)
    # bleiben ``NaN``, alle endlichen Residuen verschieben sich.
    blocks = np.array(model["residual_blocks"], dtype=float) + 0.001
    assert compute_model_id({**model, "residual_blocks": blocks}) != base


def test_model_id_reagiert_auf_gelernte_und_fensterfelder(series, cfg):
    """Gelernte Holiday-Felder und das Trainingsfenster gehören zur Fit-ID.

    Beide können sich bei identischer ``config`` ändern (Fenster bzw.
    gelernte Quelle) und beeinflussen den Fit — ohne eigene ID wäre das
    ein stiller Treffer auf dieselbe ``mid_``.
    """
    model = fit(series, "2026-08-01", cfg)
    base = model["model_id"]
    assert compute_model_id({**model, "holiday_source": "other"}) != base
    assert compute_model_id({**model, "holiday_pool_days": 42}) != base
    assert (
        compute_model_id(
            {**model, "training_end_exclusive": "2026-08-02T00:00:00+00:00"}
        )
        != base
    )


def test_model_identity_ohne_felder_ist_durchgehend_none():
    empty = {"model_id": None, "model_version": None, "trained_at": None}
    assert model_identity({}) == empty
    assert model_identity(None) == empty
    assert model_identity({"origin": "2026-01-01T00:00:00+00:00"}) == empty


def test_validate_model_akzeptiert_schema2_ohne_identitaetsfelder(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    legacy = _without_identity(model)
    legacy["schema_version"] = 2
    checked = validate_model(legacy)
    assert checked.train_days == cfg.train_days
    # Und auch ein Schema-3-Artefakt ohne die Zusatzfelder bleibt gültig —
    # es gibt keine Pflichtfelder für Altmodelle.
    validate_model(_without_identity(model))


def test_predict_ist_bitgleich_mit_und_ohne_identitaetsfelder(series, cfg):
    model = fit(series, "2026-08-01", cfg)
    stripped = _without_identity(model)
    assert_frame_equal(predict(model), predict(stripped), check_exact=True)
    # ``trained_at``/``model_id``/``model_version`` sind nicht Teil des
    # Hash-Eingabes — ein reiner Zeitstempelwechsel ändert die Fit-ID nie.
    assert (
        compute_model_id({**model, "trained_at": "2000-01-01T00:00:00+00:00"})
        == (model["model_id"])
    )
