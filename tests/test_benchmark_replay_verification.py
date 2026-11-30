"""Loader und CLI-Verträge des Paritäts-Werkzeugs.

``data-tools/benchmark_replay_optimizations.py`` fährt die Produktionskette
und rechnet die optimierten Bausteine gegen ihre Referenzlogik nach. Der
volle Lauf ist teuer und gehört nicht in die Suite; was hier steht, sind die
Verträge des **Eingangs** — Dateiformat, Schema, Kraftstofffilter und die
Exit-Codes der CLI. Genau dort lag ein Defekt: Ein String-Pfad brach die
Endungsprüfung mit ``AttributeError`` ab, bevor eine lesbare Meldung möglich
war.
"""

import pandas as pd
import pytest

from benchmark_replay_optimizations import (
    MAX_VERIFICATION_DAYS,
    MIN_VERIFICATION_DAYS,
    main,
)
from benchmark_replay_optimizations import load_history


def _export(tmp_path, *, fuel="E10", rows=48, drop=(), suffix=".csv"):
    frame = pd.DataFrame(
        {
            "timestamp": pd.date_range(
                "2026-09-01", periods=rows, freq="5min", tz="UTC"
            ).astype(str),
            "station_id": ["a", "b"] * (rows // 2),
            "price": 1.65,
            "fuel": fuel,
            "city": "Frankfurt",
            "station_name": ["Station A", "Station B"] * (rows // 2),
        }
    )
    for column in drop:
        frame = frame.drop(columns=[column])
    path = tmp_path / f"export{suffix}"
    frame.to_csv(path, index=False)
    return path, frame


def test_load_history_accepts_str_and_path(tmp_path):
    """String **und** ``Path`` — die CLI liefert ``Path``, Skripte oft ``str``."""
    path, frame = _export(tmp_path)
    from_path = load_history(path, fuel="e10")
    from_str = load_history(str(path), fuel="e10")
    assert len(from_path) == len(from_str) == len(frame)
    pd.testing.assert_frame_equal(from_path, from_str)


def test_load_history_filters_fuel_and_keeps_provenance(tmp_path):
    """Nur der gefragte Kraftstoff; ``source`` bleibt ehrlich ``history``."""
    path, _ = _export(tmp_path)
    diesel = pd.read_csv(path)
    diesel["fuel"] = "DIESEL"
    diesel.to_csv(tmp_path / "mixed.csv", index=False)
    pd.concat([pd.read_csv(path), diesel]).to_csv(tmp_path / "both.csv", index=False)
    frame = load_history(tmp_path / "both.csv", fuel="e10")
    assert set(frame["fuel"].str.upper()) == {"E10"}
    assert len(frame) == 48


def test_load_history_adds_missing_cosmetic_columns(tmp_path):
    """Fehlende Schmuckspalten werden ergänzt, keine Werte erfunden."""
    path, _ = _export(tmp_path, drop=("city", "station_name"))
    frame = load_history(path, fuel="e10")
    assert set(frame["city"]) == {"Export"}
    # Ohne Namensspalte ist die Stations-ID der ehrliche Anzeigewert.
    assert set(frame["station_name"]) == {"a", "b"}
    assert set(frame["source"]) == {"history"}


def test_load_history_names_missing_required_columns(tmp_path):
    path, _ = _export(tmp_path, drop=("price",))
    with pytest.raises(ValueError, match="price"):
        load_history(path, fuel="e10")


def test_load_history_rejects_unknown_suffix_with_readable_message(tmp_path):
    path, _ = _export(tmp_path)
    wrong = tmp_path / "export.json"
    path.rename(wrong)
    with pytest.raises(ValueError, match="weder CSV noch Parquet"):
        load_history(wrong, fuel="e10")


def test_load_history_reports_missing_parquet_engine(tmp_path, monkeypatch):
    """Ohne pyarrow/fastparquet: klare Meldung, kein stiller CSV-Versuch."""
    path, _ = _export(tmp_path, suffix=".parquet")

    def raise_import_error(*args, **kwargs):
        raise ImportError("pyarrow is required for parquet support")

    monkeypatch.setattr(pd, "read_parquet", raise_import_error)
    with pytest.raises(ValueError, match="pyarrow oder fastparquet"):
        load_history(path, fuel="e10")


def test_load_history_rejects_empty_fuel_selection(tmp_path):
    path, _ = _export(tmp_path)
    with pytest.raises(ValueError, match="keine Zeilen"):
        load_history(path, fuel="diesel")


def test_cli_exit_code_2_for_missing_file(tmp_path, capsys):
    code = main(["--history-csv", str(tmp_path / "nope.csv"), "--days", "7"])
    assert code == 2
    assert "existiert nicht" in capsys.readouterr().err


def test_cli_exit_code_2_for_window_outside_7_to_14_days(tmp_path, capsys):
    path, _ = _export(tmp_path)
    code = main(["--history-csv", str(path), "--days", str(MAX_VERIFICATION_DAYS + 1)])
    assert code == 2
    err = capsys.readouterr().err
    assert str(MIN_VERIFICATION_DAYS) in err and str(MAX_VERIFICATION_DAYS) in err
