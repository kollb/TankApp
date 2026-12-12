"""A3/A5 — Modellstand-Historie: Store, Append-only, Vergleich, Routen.

Der Store unter ``data/runtime/model-history.sqlite3`` ist rein additiv:

* vier Fachtabellen + ``meta`` (Schema 1), WAL, eine Transaktion je
  ``generation``;
* ``forecast_snapshots`` ausschließlich ``INSERT OR IGNORE`` — alte
  Generationen bleiben byte-lesbar, idempotent je Generation;
* Lesen read-only, ohne die DB anzulegen;
* ``compare_models`` rechnet Alt/Neu/IST ausschließlich über die
  Schnittmenge gemeinsamer Zeitstempel mit endlichem Ist-Preis;
  ``delta = B − A``, ``insufficient_overlap`` statt Schätzung.
"""

import json
import sqlite3

import pytest

from app import model_history as history
from app.config import Settings
from app.server import _METRIC_KNOWN_ROUTES, REVALIDATED_ROUTES

ORIGIN = "2026-12-01T00:00:00+00:00"
ORIGIN_NEXT = "2026-12-02T00:00:00+00:00"


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=tmp_path / "polling.json",
        influx_env=tmp_path / "influx.env",
        netrc=tmp_path / "netrc",
    )


def _points(start_hour=1, count=4, base=1.70, step=0.001):
    return [
        {
            "timestamp": f"2026-12-01T{h:02d}:00:00+00:00",
            "q50": base + (h - start_hour) * step,
            "q025": None if h % 2 else base - 0.02,
            "q975": base + 0.02,
        }
        for h in range(start_hour, start_hour + count)
    ]


def _row(**overrides):
    row = {
        "city": "Frankfurt",
        "station_id": "s1",
        "station_name": "Alpha",
        "fuel": "E10",
        "origin": ORIGIN,
        "model_id": "mid_aaaaaaaaaaaaaaaa00000000",
        "model_version": "harmonic_ar2-schema3",
        "trained_at": ORIGIN,
        "points": _points(),
        "points_3d": None,
        "points_7d": None,
        "metrics": {"mae_ct": 1.2},
        "model_kind": "profile_ar2",
        "forecast_version": 1,
        "calibration_fingerprint": "fp1",
        "backtest_model_kind": "profile_ar2",
        "shared_draws": True,
        "day_pair": True,
        "bootstrap_mode": "default",
        "retained_previous": False,
        "calibrated": False,
        "decision_ready": False,
        "input_fingerprint": "ifp1",
    }
    row.update(overrides)
    return row


def _model(**overrides):
    model = {
        "city": "Frankfurt",
        "station_id": "s1",
        "station_name": "Alpha",
        "fuel": "E10",
        "origin": ORIGIN,
        "model_id": "mid_aaaaaaaaaaaaaaaa00000000",
        "model_version": "harmonic_ar2-schema3",
        "trained_at": ORIGIN,
        "metrics": {"fit_points": 4032},
    }
    model.update(overrides)
    return model


def _record(settings, generation, rows, models=None, origin=ORIGIN):
    return history.record_publication(
        settings,
        generation=generation,
        published_at=origin,
        origin=origin,
        forecasts=rows,
        models=models if models is not None else [_model()],
        model_file="models-test.json",
        app_version="0.90.0",
    )


def _db_path(settings):
    return settings.runtime / "model-history.sqlite3"


def _count(settings, table):
    conn = sqlite3.connect(_db_path(settings))
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


class _LiveStub:
    """Ersetzt ``LiveData.series`` — kann eine leere oder volle Kurve liefern."""

    def __init__(self, prices=None):
        self.prices = prices or {}
        self.calls = 0

    def series(self, uid, city, fuel, hours=24):
        self.calls += 1
        return {
            "points": [
                {"timestamp": stamp, "price": price}
                for stamp, price in self.prices.items()
            ]
        }


# --- A3: Schema und Schreibregeln -------------------------------------------


def test_schema_created_with_four_tables_and_indices(settings):
    _record(settings, "gen1", [_row()])
    conn = sqlite3.connect(_db_path(settings))
    try:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')"
            )
        }
    finally:
        conn.close()
    assert {
        "meta",
        "model_runs",
        "forecast_generations",
        "forecast_snapshots",
        "write_log",
        "idx_snap_station",
        "idx_snap_model",
    } <= names
    conn = sqlite3.connect(_db_path(settings))
    try:
        assert conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone() == ("1",)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_record_publication_is_idempotent(settings):
    rows = [_row()]
    _record(settings, "gen1", rows)
    counts_after_first = {
        table: _count(settings, table)
        for table in ("model_runs", "forecast_generations", "forecast_snapshots")
    }
    result = _record(settings, "gen1", rows)
    assert result["status"] == "ok"
    counts_after_second = {
        table: _count(settings, table)
        for table in ("model_runs", "forecast_generations", "forecast_snapshots")
    }
    assert counts_after_first == counts_after_second
    conn = sqlite3.connect(_db_path(settings))
    try:
        log = conn.execute(
            "SELECT generation, status, error_code FROM write_log"
        ).fetchall()
    finally:
        conn.close()
    assert log == [("gen1", "ok", None)]


def test_old_generation_survives_new_write(settings):
    first_points = _points(count=3, base=1.66)
    _record(settings, "gen1", [_row(points=first_points)])
    _record(
        settings,
        "gen2",
        [
            _row(
                model_id="mid_bbbbbbbbbbbbbbbb00000000",
                origin=ORIGIN_NEXT,
                trained_at=ORIGIN_NEXT,
                points=_points(count=5, base=1.75),
            )
        ],
        models=[
            _model(
                model_id="mid_bbbbbbbbbbbbbbbb00000000",
                origin=ORIGIN_NEXT,
                trained_at=ORIGIN_NEXT,
            )
        ],
        origin=ORIGIN_NEXT,
    )
    reread = history.read_points(
        settings,
        model_id=None,
        generation="gen1",
        city="Frankfurt",
        station_id="s1",
        fuel="E10",
    )
    assert reread["error_code"] is None
    assert reread["points"] == first_points
    assert reread["provenance"]["origin"] == ORIGIN
    assert reread["model_id"] == "mid_aaaaaaaaaaaaaaaa00000000"


def test_points_roundtrip_is_exact(settings):
    row = _row(
        points=_points(count=4),
        points_3d=_points(start_hour=1, count=6, base=1.71),
        points_7d=_points(start_hour=1, count=8, base=1.72),
    )
    _record(settings, "gen1", [row])
    loaded = history.read_points(
        settings,
        model_id="mid_aaaaaaaaaaaaaaaa00000000",
        generation=None,
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
    )
    assert loaded["error_code"] is None
    assert loaded["points"] == row["points"]
    assert loaded["points_3d"] == row["points_3d"]
    assert loaded["points_7d"] == row["points_7d"]
    # Nicht gespeicherter Horizont kommt als leere Liste, nicht als None.
    assert _row_and_read_without_horizons(settings)["points_3d"] == []


def _row_and_read_without_horizons(settings):
    _record(settings, "gen-ohne-3d", [_row(points_3d=None, points_7d=None)])
    return history.read_points(
        settings,
        model_id=None,
        generation="gen-ohne-3d",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
    )


def test_no_delete_statements():
    source = history.__file__
    with open(source, encoding="utf-8") as handle:
        text = handle.read()
    assert "DELETE FROM" not in text
    assert "DROP TABLE" not in text


def test_read_only_does_not_create_db(settings):
    missing = settings.runtime / "model-history.sqlite3"
    index = history.read_index(settings)
    assert index["error_code"] == "history_not_available"
    assert index["models"] == [] and index["generations"] == []
    points = history.read_points(
        settings,
        model_id="mid_x",
        generation=None,
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
    )
    assert points["error_code"] == "history_not_available"
    assert not missing.exists()


def test_schema_too_new_is_refused(settings):
    _record(settings, "gen1", [_row()])
    conn = sqlite3.connect(_db_path(settings))
    try:
        conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(history.HistorySchemaTooNew):
        _record(settings, "gen2", [_row(origin=ORIGIN_NEXT)])
    # Der Stand bleibt unverändert — nichts wurde überschrieben.
    assert _count(settings, "forecast_snapshots") == 1
    index = history.read_index(settings)
    assert index["error_code"] == "history_schema_too_new"


def test_model_runs_metrics_kommen_aus_der_publikationszeile(settings):
    """A3: Die Index-Kennzahlen sind die der Publikationszeile (Backtest).

    Der Fit selbst trägt kein ``metrics``-Feld — läge die Quelle am Fit,
    stünde im Index dauerhaft ``null``, obwohl die Zeile den Backtest
    ihres Origin mitbringt.
    """
    _record(settings, "gen1", [_row()], models=[_model()])
    index = history.read_index(settings)
    assert index["error_code"] is None
    assert index["models"][0]["metrics"] == {"mae_ct": 1.2}


def test_legacy_row_without_model_id_is_recorded_once(settings):
    legacy = _row(
        model_id=None,
        model_version=None,
        trained_at=None,
        retained_previous=True,
        input_fingerprint=None,
    )
    _record(settings, "gen1", [legacy], models=[])
    _record(settings, "gen1", [legacy], models=[])
    conn = sqlite3.connect(_db_path(settings))
    try:
        runs = conn.execute("SELECT model_id, legacy FROM model_runs").fetchall()
        snapshots = conn.execute("SELECT model_id FROM forecast_snapshots").fetchall()
    finally:
        conn.close()
    assert runs == [(None, 1)]
    assert snapshots == [(None,)]
    index = history.read_index(settings)
    assert index["models"][0]["model_id"] is None
    assert index["models"][0]["legacy"] is True


# --- A5: Vergleich ----------------------------------------------------------


def test_mae_rmse_pure_function():
    assert history.mae_rmse([]) == {"mae_ct": None, "rmse_ct": None, "n": 0}
    # None-Preise werden übersprungen, nicht als 0 gewertet.
    only_none = history.mae_rmse([(1.0, None), (None, 1.0), ("x", 1.0)])
    assert only_none == {"mae_ct": None, "rmse_ct": None, "n": 0}
    scored = history.mae_rmse([(1.5, None), (1.5, 1.4), (1.6, 1.6)])
    assert scored["n"] == 2
    assert scored["mae_ct"] == pytest.approx(5.0)  # (0.1 + 0.0) / 2 · 100
    assert scored["rmse_ct"] == pytest.approx((0.1**2 / 2) ** 0.5 * 100)


def test_compare_uses_only_common_timestamps(settings):
    stamps_a = [
        "2026-12-01T01:00:00+00:00",
        "2026-12-01T02:00:00+00:00",
        "2026-12-01T03:00:00+00:00",
    ]
    stamps_b = stamps_a[1:] + ["2026-12-01T04:00:00+00:00"]

    def _curve(stamps, value):
        return [
            {"timestamp": stamp, "q50": value, "q025": None, "q975": None}
            for stamp in stamps
        ]

    _record(settings, "genA", [_row(points=_curve(stamps_a, 1.70))])
    _record(
        settings,
        "genB",
        [
            _row(
                model_id="mid_bbbbbbbbbbbbbbbb00000000",
                origin=ORIGIN_NEXT,
                trained_at=ORIGIN_NEXT,
                points=_curve(stamps_b, 1.70),
            )
        ],
        models=[
            _model(
                model_id="mid_bbbbbbbbbbbbbbbb00000000",
                origin=ORIGIN_NEXT,
                trained_at=ORIGIN_NEXT,
            )
        ],
        origin=ORIGIN_NEXT,
    )
    live = _LiveStub(
        {stamp: 1.70 for stamp in stamps_a + ["2026-12-01T04:00:00+00:00"]}
    )
    result = history.compare_models(
        settings,
        live,
        model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
        model_id_b="mid_bbbbbbbbbbbbbbbb00000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    # Nur die Schnittmenge {02, 03} zählt — 01 (nur A) und 04 (nur B) nicht.
    assert result["error_code"] is None
    assert result["window"]["n"] == 2
    assert result["window"]["from"] == "2026-12-01T02:00:00+00:00"
    assert result["window"]["to"] == "2026-12-01T03:00:00+00:00"
    assert result["models"][0]["n"] == result["models"][1]["n"] == 2
    assert live.calls == 1


def test_compare_insufficient_overlap(settings):
    _record(settings, "genA", [_row(points=_points(count=3))])
    _record(
        settings,
        "genB",
        [
            _row(
                model_id="mid_bbbbbbbbbbbbbbbb00000000",
                points=_points(start_hour=10, count=3),
            )
        ],
        models=[_model(model_id="mid_bbbbbbbbbbbbbbbb00000000")],
    )
    live = _LiveStub()
    result = history.compare_models(
        settings,
        live,
        model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
        model_id_b="mid_bbbbbbbbbbbbbbbb00000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    assert result["error_code"] == "insufficient_overlap"
    assert result["window"] is None
    assert result["delta"] == {"mae_ct": None, "rmse_ct": None}
    for entry in result["models"]:
        assert entry["mae_ct"] is None and entry["rmse_ct"] is None
    # Keine gemeinsamen Zeitstempel ⇒ keine Influx-/Series-Abfrage.
    assert live.calls == 0

    # Ein gemeinsamer Zeitpunkt reicht nicht (n < 2).
    _record(
        settings,
        "genC",
        [_row(model_id="mid_cccccccccccccccc00000000", points=_points(count=1))],
        models=[_model(model_id="mid_cccccccccccccccc00000000")],
    )
    live_one = _LiveStub(
        {
            "2026-12-01T01:00:00+00:00": 1.70,
            "2026-12-01T02:00:00+00:00": 1.70,
            "2026-12-01T03:00:00+00:00": 1.70,
        }
    )
    result_one = history.compare_models(
        settings,
        live_one,
        model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
        model_id_b="mid_cccccccccccccccc00000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    assert result_one["error_code"] == "insufficient_overlap"
    assert live_one.calls == 1


def test_compare_same_model_returns_error_code(settings):
    _record(settings, "genA", [_row()])
    result = history.compare_models(
        settings,
        _LiveStub(),
        model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
        model_id_b="mid_aaaaaaaaaaaaaaaa00000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    assert result["error_code"] == "same_model"
    assert result["window"] is None
    assert result["delta"] == {"mae_ct": None, "rmse_ct": None}


def test_compare_model_not_found(settings):
    _record(settings, "genA", [_row()])
    result = history.compare_models(
        settings,
        _LiveStub(),
        model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
        model_id_b="mid_missing00000000000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    assert result["error_code"] == "model_not_found"
    assert result["window"] is None


def test_compare_delta_sign_is_b_minus_a(settings):
    stamps = [f"2026-12-01T{h:02d}:00:00+00:00" for h in range(1, 5)]

    def _curve(value):
        return [
            {"timestamp": stamp, "q50": value, "q025": None, "q975": None}
            for stamp in stamps
        ]

    _record(settings, "genA", [_row(points=_curve(1.70))])
    _record(
        settings,
        "genB",
        [_row(model_id="mid_bbbbbbbbbbbbbbbb00000000", points=_curve(1.72))],
        models=[_model(model_id="mid_bbbbbbbbbbbbbbbb00000000")],
    )
    live = _LiveStub({stamp: 1.70 for stamp in stamps})
    result = history.compare_models(
        settings,
        live,
        model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
        model_id_b="mid_bbbbbbbbbbbbbbbb00000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    assert result["error_code"] is None
    assert result["delta"]["mae_ct"] == pytest.approx(2.0)
    assert result["delta"]["rmse_ct"] == pytest.approx(2.0)
    assert result["actual_source"] == "series"
    # Vorzeichen dreht sich mit der Reihenfolge — B minus A, nie versteckt.
    swapped = history.compare_models(
        settings,
        live,
        model_id_a="mid_bbbbbbbbbbbbbbbb00000000",
        model_id_b="mid_aaaaaaaaaaaaaaaa00000000",
        city="Frankfurt",
        station_id="s1",
        fuel="e10",
        hours=24,
    )
    assert swapped["delta"]["mae_ct"] == pytest.approx(-2.0)


def test_compare_rejects_unknown_hours(settings):
    _record(settings, "genA", [_row()])
    with pytest.raises(ValueError, match="invalid_query"):
        history.compare_models(
            settings,
            _LiveStub(),
            model_id_a="mid_aaaaaaaaaaaaaaaa00000000",
            model_id_b="mid_bbbbbbbbbbbbbbbb00000000",
            city="Frankfurt",
            station_id="s1",
            fuel="e10",
            hours=48,
        )


def test_routes_known():
    for route in (
        "/api/v1/model_history",
        "/api/v1/model_history/points",
        "/api/v1/model_history/compare",
    ):
        assert route in _METRIC_KNOWN_ROUTES
        assert route not in REVALIDATED_ROUTES


def test_read_index_filters_by_station(settings):
    other_id = "mid_s2s2s2s2s2s2s2s2s20000"
    other = _row(station_id="s2", station_name="Beta", model_id=other_id)
    _record(
        settings,
        "gen1",
        [_row(), other],
        models=[
            _model(),
            _model(station_id="s2", station_name="Beta", model_id=other_id),
        ],
    )
    only_s1 = history.read_index(settings, station_id="s1")
    assert [entry["origin"] for entry in only_s1["models"]] == [ORIGIN]
    assert only_s1["models"][0]["model_id"] == "mid_aaaaaaaaaaaaaaaa00000000"
    # Ohne Filter kommen beide Stationen; der Kraftstofffilter ist
    # groß-/kleinschreibungsunabhängig (Normalform in der DB).
    assert len(history.read_index(settings)["models"]) == 2
    assert len(history.read_index(settings, fuel="e10")["models"]) == 2
    assert len(history.read_index(settings, fuel="E10")["models"]) == 2
    assert len(history.read_index(settings, fuel="diesel")["models"]) == 0
    assert len(history.read_index(settings, city="Frankfurt")["models"]) == 2
    assert len(history.read_index(settings, city="Anders")["models"]) == 0


def test_read_index_without_db_has_no_error_detail(settings):
    payload = history.read_index(settings)
    assert payload == {
        "generated_at": None,
        "models": [],
        "generations": [],
        "error_code": "history_not_available",
    }
    assert json.dumps(payload)  # JSON-tauglich
