"""B1: Fold-Inkremental-Cache des 21-Tage-Backtests (B0-Baseline danach).

Was der Plan zusagt und hier gegen die Implementierung geprüft wird:

1. Kalter und warmer Lauf am selben Endtag liefern **exakt** dieselben
   Zahlen (Bericht nach dem Entfernen der ``cached``-Markierung, Zeilen
   bitgleich).
2. Am Folgetag werden nur die Folds wiederverwendet, deren
   Bewertungsfenster (``origin + 192h``) bereits vollständig in der
   Vergangenheit lag — 11 bis 14 von 21; der Rest wird neu gerechnet und
   der Bericht ist identisch zum ungecachten Referenzlauf.
3. Eine Änderung in der Vergangenheit kippt die betroffenen Folds (der
   Bericht ändert sich wie im ungecachten Lauf).
4. Eine Änderung **im** Bewertungsfenster eines Folds (nach ``origin``,
   vor ``origin + 192h``) kippt genau diesen Fold — nur dank
   ``score_digest`` im Fingerabdruck.
5. Alte Cache-Dateien (Schema 7) werden einmal sauber verfehlt.
6. Ein Schreibfehler im Cache lässt den Backtest unverändert grün.
"""

import json

import numpy as np
import pandas as pd

from app.backtest_cache import CACHE_SCHEMA_VERSION, FoldStore, fold_cache_path
from engine.backtest import last_complete_day, run_backtest
from engine.data import normalize_observations, prepare_series
from engine.storage import json_safe

DAYS = 21
# 38 Tage, aber ohne die letzte Stunde: der letzte Datentag endet um 23:00,
# ``last_complete_day`` ist damit der Beginn dieses Tags, und der Folgetag
# des Warm-Laufs hat echte (wenn auch unvollständige) Daten.
POINTS = 38 * 288 - 12
KIND = "profile_ar2"


def _frame(points=POINTS, start="2026-07-01", seed=123):
    index = pd.date_range(start, periods=points, freq="5min", tz="Europe/Berlin")
    hour = np.asarray(index.hour + index.minute / 60)
    time = np.arange(len(index)) / 288
    rng = np.random.default_rng(seed)
    price = (
        1.70
        + 0.04 * np.cos(hour * 2 * np.pi / 24)
        + 0.005 * np.sin(time)
        + rng.normal(0, 0.001, len(index))
    )
    return pd.DataFrame(
        {
            "timestamp": index.astype(str),
            "city": "Testmarkt",
            "station_id": "station-1",
            "station_name": "Teststation",
            "fuel": "E10",
            "price": price,
            "status": np.where(hour >= 6, "open", "closed"),
            "source": "influxdb",
        }
    )


def _series(frame, cfg):
    normalized, _ = normalize_observations(frame, cfg)
    return prepare_series(normalized, cfg)[0]


def _store(cache_dir, series, cfg, end):
    return FoldStore(
        cache_dir,
        series,
        cfg,
        end=end,
        model_kind=KIND,
        shared_draws=True,
        day_pair=True,
    )


def _run(series, cfg, until, store=None):
    report, rows = run_backtest(
        [series],
        cfg,
        days=DAYS,
        until=until,
        strict_end=True,
        kind=KIND,
        fold_cache=store,
    )
    return report, rows


def _report_json(report):
    """Bericht wie publiziert (``json_safe``), ohne ``cached``-Markierungen."""
    stripped = dict(report)
    stripped["folds"] = [
        {key: value for key, value in fold.items() if key != "cached"}
        for fold in report["folds"]
    ]
    return json.dumps(json_safe(stripped), sort_keys=True)


def _reused(report):
    return sum(1 for fold in report["folds"] if fold.get("cached"))


def _fold_by_origin(report, origin):
    wanted = origin.isoformat()
    matches = [fold for fold in report["folds"] if fold["origin"] == wanted]
    assert len(matches) == 1
    return matches[0]


def _assert_rows_bitwise(left, right):
    """Spaltenweise bitgleiche Zeilen (Plan: „numpy-Arrays bitgleich“)."""
    assert list(left.columns) == list(right.columns)
    assert left.index.equals(right.index)
    assert len(left) == len(right)
    for column in left.columns:
        assert left[column].dtype == right[column].dtype, column
        a = left[column].to_numpy()
        b = right[column].to_numpy()
        if a.dtype.kind in ("O", "U", "S") or str(left[column].dtype) == "str":
            # Zeichenketten: Werte vergleichen, nicht Speicherzeiger.
            assert list(a) == list(b), column
        else:
            assert a.tobytes() == b.tobytes(), column


def test_cold_and_warm_report_are_identical(cfg, tmp_path):
    """21 Folds kalt, dann warm am selben Endtag: exakt dieselben Zahlen."""
    series = _series(_frame(), cfg)
    end = last_complete_day([series], cfg)
    cache_dir = tmp_path / "backtest-cache"

    cold_report, cold_rows = _run(series, cfg, end, _store(cache_dir, series, cfg, end))
    assert _reused(cold_report) == 0

    warm_report, warm_rows = _run(series, cfg, end, _store(cache_dir, series, cfg, end))
    assert _reused(warm_report) == DAYS
    assert _report_json(cold_report) == _report_json(warm_report)
    _assert_rows_bitwise(cold_rows, warm_rows)


def test_next_day_reuses_only_immutable_folds(cfg, tmp_path):
    """Folgetag: nur Folds mit vollständig vergangenem Fenster bleiben liegen."""
    series = _series(_frame(), cfg)
    end = last_complete_day([series], cfg)
    following = end + pd.DateOffset(days=1)
    cache_dir = tmp_path / "backtest-cache"

    cold_report, _ = _run(series, cfg, end, _store(cache_dir, series, cfg, end))
    assert _reused(cold_report) == 0

    warm_report, warm_rows = _run(
        series, cfg, following, _store(cache_dir, series, cfg, following)
    )
    reused = _reused(warm_report)
    # 21 Ursprünge: geteilt sind 20; immutable sind die mit
    # origin + 192h <= altem Ende, also 13 — Plan: 11 bis 14.
    assert 11 <= reused <= 14, reused

    reference_report, reference_rows = _run(series, cfg, following, None)
    assert _report_json(warm_report) == _report_json(reference_report)
    _assert_rows_bitwise(warm_rows, reference_rows)


def test_past_change_invalidates_affected_fold(cfg, tmp_path):
    """Archiv-Nachholung: betroffene Folds werden neu gerechnet, Rest bleibt."""
    base = _frame()
    series_a = _series(base, cfg)
    end = last_complete_day([series_a], cfg)
    cache_dir = tmp_path / "backtest-cache"
    first_report, _ = _run(series_a, cfg, end, _store(cache_dir, series_a, cfg, end))

    # Preis drei Tage vor Ende ändern (12:00 Ortszeit, beobachteter Slot).
    edited = base.copy()
    stamp = (end - pd.Timedelta(days=3)) + pd.Timedelta(hours=12)
    mask = pd.to_datetime(edited.timestamp).eq(stamp)
    assert int(mask.sum()) == 1
    edited.loc[mask, "price"] += 0.05
    series_b = _series(edited, cfg)

    second_report, second_rows = _run(
        series_b, cfg, end, _store(cache_dir, series_b, cfg, end)
    )
    reference_report, reference_rows = _run(series_b, cfg, end, None)

    # Der Bericht ändert sich wie im ungecachten Lauf — und die Folds vor
    # der Änderung (origin + 192h <= Änderungszeitpunkt) bleiben gültig:
    # Ursprünge end-21d .. end-11d = 11 Folds.
    assert _report_json(second_report) == _report_json(reference_report)
    assert _report_json(second_report) != _report_json(first_report)
    _assert_rows_bitwise(second_rows, reference_rows)
    assert _reused(second_report) == 11, _reused(second_report)


def test_horizon_window_change_invalidates_fold(cfg, tmp_path):
    """Änderung nach origin, aber im 192-h-Fenster: genau dieser Fold kippt."""
    base = _frame()
    series_a = _series(base, cfg)
    end = last_complete_day([series_a], cfg)
    cache_dir = tmp_path / "backtest-cache"
    first_report, _ = _run(series_a, cfg, end, _store(cache_dir, series_a, cfg, end))

    # Ursprung zehn Tage vor Ende; Änderung im +3-d-Fenster dieses Folds
    # (origin + 3d 12:00 = end - 7d 12:00) — fit-Daten bleiben unberührt,
    # nur das Bewertungsfenster sieht die Änderung.
    origin0 = (end - pd.Timedelta(days=10)).tz_convert("UTC")
    edited = base.copy()
    stamp = origin0 + pd.Timedelta(days=3, hours=12)
    mask = pd.to_datetime(edited.timestamp).eq(stamp)
    assert int(mask.sum()) == 1
    edited.loc[mask, "price"] += 0.05
    series_b = _series(edited, cfg)

    second_report, second_rows = _run(
        series_b, cfg, end, _store(cache_dir, series_b, cfg, end)
    )
    reference_report, reference_rows = _run(series_b, cfg, end, None)

    assert _report_json(second_report) == _report_json(reference_report)
    assert _report_json(second_report) != _report_json(first_report)
    _assert_rows_bitwise(second_rows, reference_rows)
    # Genau dieser Fold wird neu gerechnet — ohne ``score_digest`` wäre er
    # ein Treffer mit den alten +3-d-Zeilen.
    assert not _fold_by_origin(second_report, origin0).get("cached")
    # Folds mit Fenster vor der Änderung (origin <= end - 15d) bleiben:
    # Ursprünge end-21d .. end-15d = 7 Folds.
    assert _reused(second_report) == 7, _reused(second_report)


def test_cache_schema_7_is_missed_once(cfg, tmp_path):
    """Eine alte Datei (Schema 7) wird genau einmal verfehlt."""
    series = _series(_frame(), cfg)
    end = last_complete_day([series], cfg)
    cache_dir = tmp_path / "backtest-cache"

    first_report, _ = _run(series, cfg, end, _store(cache_dir, series, cfg, end))
    assert _reused(first_report) == 0

    path = fold_cache_path(cache_dir, series, None)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["cache_schema"] == CACHE_SCHEMA_VERSION
    raw["cache_schema"] = 7
    path.write_text(json.dumps(raw), encoding="utf-8")

    second_report, _ = _run(series, cfg, end, _store(cache_dir, series, cfg, end))
    assert _reused(second_report) == 0, "Schema-7-Einträge dürfen nicht greifen"
    # Der zweite Lauf schreibt die Datei im aktuellen Schema neu.
    third_report, third_rows = _run(
        series, cfg, end, _store(cache_dir, series, cfg, end)
    )
    assert _reused(third_report) == DAYS
    assert _report_json(third_report) == _report_json(first_report)


def test_fold_cache_write_error_does_not_fail_backtest(cfg, tmp_path, monkeypatch):
    """Voller/readonly Datenträger: der Backtest läuft weiter, ohne Cache."""
    import engine.storage as storage

    series = _series(_frame(), cfg)
    end = last_complete_day([series], cfg)
    cache_dir = tmp_path / "backtest-cache"
    store = _store(cache_dir, series, cfg, end)

    def boom(*_args, **_kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(storage, "write_json", boom)
    report, rows = _run(series, cfg, end, store)
    monkeypatch.undo()

    assert len(report["folds"]) == DAYS
    assert _reused(report) == 0
    assert len(rows) > 0
    assert not fold_cache_path(cache_dir, series, None).exists()
