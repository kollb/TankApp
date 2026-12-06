"""Unit-Tests für rp2/read_model.py — die gemeinsame Kernlogik von
fallback_gui und cache_forecasts. Reine Funktionen, kein HTTP."""

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

RM_PATH = Path(__file__).resolve().parents[1] / "rp2" / "read_model.py"
spec = importlib.util.spec_from_file_location("read_model", RM_PATH)
read_model = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = read_model
spec.loader.exec_module(read_model)

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def station(uid, price, age_min, status="open"):
    return {
        "station_id": uid,
        "name": uid,
        "status": status,
        "e10": price,
        "age_minutes": age_min,
        "last_seen_ts": iso(age_min),
    }


# --- rank_stations: fresh-first -------------------------------------------------


def test_rank_stations_fresh_first_and_price_sorted():
    rows = [
        station("alt", 1.500, 500),
        station("frisch-teuer", 1.800, 5),
        station("frisch-guenstig", 1.600, 10),
        station("amber", 1.550, 45),
    ]
    out = read_model.rank_stations(rows, "e10")
    assert [r["station_id"] for r in out[:2]] == ["frisch-guenstig", "frisch-teuer"]
    assert out[0]["rank_group"] == "fresh" and out[1]["rank_group"] == "fresh"
    assert {r["rank_group"] for r in out[2:]} == {"older_closed"}


def test_rank_stations_closed_or_priceless_never_fresh():
    rows = [
        station("zu", 1.500, 5, status="closed"),
        station("ohne-preis", None, 5),
        station("zu-alt", 1.400, 61),
    ]
    out = read_model.rank_stations(rows, "e10")
    assert all(r["rank_group"] == "older_closed" for r in out)


def test_rank_group_boundary_30_minutes():
    assert read_model.rank_group(station("a", 1.7, 30), "e10") == "fresh"
    assert read_model.rank_group(station("a", 1.7, 31), "e10") == "older_closed"


def test_freshness_bucket_boundaries():
    assert read_model.freshness_bucket("open", 30) == "fresh"
    assert read_model.freshness_bucket("open", 45) == "amber"
    assert read_model.freshness_bucket("open", 60) == "amber"
    assert read_model.freshness_bucket("open", 61) == "older"
    assert read_model.freshness_bucket("closed", 5) == "older"
    assert read_model.freshness_bucket("open", None) == "older"


def test_age_minutes_clamps_small_future_skew_to_zero():
    future = NOW + timedelta(minutes=1)  # innerhalb der Toleranz (Uhrentripper)
    assert read_model.age_minutes(future, NOW) == 0.0


def test_age_minutes_rejects_far_future_timestamps():
    future = NOW + timedelta(minutes=5)  # größer als FUTURE_TOLERANCE_MIN
    assert read_model.age_minutes(future, NOW) is None
    # … und wird damit nie als frisch gewertet
    assert (
        read_model.freshness_bucket("open", read_model.age_minutes(future, NOW))
        == "older"
    )
    assert (
        read_model.rank_group(
            {
                "status": "open",
                "e10": 1.65,
                "age_minutes": read_model.age_minutes(future, NOW),
            },
            "e10",
        )
        == "older_closed"
    )


def test_group_counts_sums_rank_groups():
    rows = [
        {"rank_group": "fresh"},
        {"rank_group": "fresh"},
        {"rank_group": "older_closed"},
        {},
    ]
    assert read_model.group_counts(rows) == {"fresh": 2, "older_closed": 2}


# --- day_extremes ----------------------------------------------------------------


def test_day_extremes_uses_all_reports_not_hour_endpoints():
    pts = [
        {
            "value": 1.700,
            "time": "07:05",
            "at": iso(300),
            "_at": NOW - timedelta(minutes=300),
        },
        {
            "value": 1.690,
            "time": "07:55",
            "at": iso(240),
            "_at": NOW - timedelta(minutes=240),
        },
        {
            "value": 1.666,
            "time": "00:15",
            "at": iso(720),
            "_at": NOW - timedelta(minutes=720),
        },
    ]
    day_min, day_max, last = read_model.day_extremes(pts)
    assert day_min["value"] == 1.666
    assert day_max["value"] == 1.700
    assert last["value"] == 1.690  # spaetester beobachteter Zeitstempel
    assert last["at"] == "07:55"


def test_day_extremes_earliest_wins_ties():
    pts = [
        {
            "value": 1.500,
            "time": "09:00",
            "at": iso(60),
            "_at": NOW - timedelta(minutes=60),
        },
        {
            "value": 1.500,
            "time": "08:00",
            "at": iso(120),
            "_at": NOW - timedelta(minutes=120),
        },
    ]
    day_min, _, _ = read_model.day_extremes(pts)
    assert day_min["at"] == "08:00"


def test_day_extremes_empty():
    assert read_model.day_extremes([]) == (None, None, None)


# --- classify_forecast ------------------------------------------------------------


def valid_row(**overrides):
    row = {
        "station_id": "s",
        "fuel": "e10",
        "origin": iso(60),
        "calibrated": True,
        "rolling_picp_7d": {"current": {"badge": "green"}},
        "points": [
            {
                "timestamp": (NOW + timedelta(hours=2)).isoformat(),
                "q025": 1.50,
                "q50": 1.60,
                "q975": 1.70,
            }
        ],
    }
    row.update(overrides)
    return row


def valid_package(**overrides):
    package = {"generated_at": iso(30)}
    package.update(overrides)
    return package


def test_classify_forecast_all_good():
    out = read_model.classify_forecast(valid_package(), valid_row(), NOW)
    assert out == {
        "valid_for_display": True,
        "validity": "ok",
        "validity_reasons": [],
    }


def test_classify_forecast_reports_each_reason_deterministically():
    out = read_model.classify_forecast(
        valid_package(generated_at="2000-01-01T00:00:00+00:00"),  # stale_forecast
        valid_row(
            calibrated=False,  # no_calibration
            rolling_picp_7d={"current": {"badge": "red"}},  # low_coverage
            points=[],  # missing_points
        ),
        NOW,
    )
    assert out["validity_reasons"] == [
        "stale_forecast",
        "no_calibration",
        "low_coverage",
        "missing_points",
    ]
    assert out["valid_for_display"] is False
    assert out["validity"] == "stale_forecast"  # erstes (deterministisch)


def test_classify_forecast_stale_origin_flag():
    out = read_model.classify_forecast(
        valid_package(), valid_row(stale_data_at_origin=True), NOW
    )
    assert "stale_forecast" in out["validity_reasons"]


def test_classify_forecast_valid_until_expired():
    out = read_model.classify_forecast(
        valid_package(valid_until=iso(5)), valid_row(), NOW
    )
    assert "stale_forecast" in out["validity_reasons"]


def test_classify_forecast_missing_points_when_timestamps_past():
    out = read_model.classify_forecast(
        valid_package(),
        valid_row(
            points=[
                {
                    "timestamp": (NOW - timedelta(hours=1)).isoformat(),
                    "q025": 1.5,
                    "q50": 1.6,
                    "q975": 1.7,
                }
            ]
        ),
        NOW,
    )
    assert "missing_points" in out["validity_reasons"]


def test_valid_display_points_filters_and_sorts():
    points = [
        {
            "timestamp": (NOW + timedelta(hours=5)).isoformat(),
            "q025": 1.4,
            "q50": 1.5,
            "q975": 1.6,
        },
        {
            "timestamp": (NOW + timedelta(hours=1)).isoformat(),
            "q025": 1.5,
            "q50": 1.6,
            "q975": 1.7,
        },
        {
            "timestamp": (NOW - timedelta(hours=1)).isoformat(),
            "q025": 1.1,
            "q50": 1.2,
            "q975": 1.3,
        },
        {
            "timestamp": (NOW + timedelta(hours=3)).isoformat(),
            "q025": 2.0,
            "q50": 1.9,
            "q975": 1.8,
        },  # q025 > q50 -> raus
    ]
    out = read_model.valid_display_points(points, NOW)
    assert [p["timestamp"] for p in out] == [
        (NOW + timedelta(hours=1)).isoformat(),
        (NOW + timedelta(hours=5)).isoformat(),
    ]


# --- sanitize_forecasts ------------------------------------------------------------


def test_sanitize_forecasts_filters_and_normalizes():
    payload = {
        "generated_at": "2026-12-04T06:00:00+00:00",
        "forecasts": [
            {"station_id": "  s1 ", "fuel": "E10", "points": []},
            {"station_id": "", "fuel": "e5"},
            {"fuel": "e5"},
            42,
        ],
    }
    clean, stats = read_model.sanitize_forecasts(payload)
    assert clean["forecasts"] == [{"station_id": "s1", "fuel": "e10", "points": []}]
    assert stats == {"dropped": 3, "kept": 1}


def test_sanitize_forecasts_rejects_unusable_payloads():
    import pytest

    with pytest.raises(ValueError):
        read_model.sanitize_forecasts(["kein dict"])
    with pytest.raises(ValueError):
        read_model.sanitize_forecasts({"forecasts": "nicht-liste"})


def test_sanitize_forecasts_passes_empty_valid_list():
    clean, stats = read_model.sanitize_forecasts({"forecasts": []})
    assert clean["forecasts"] == []
    assert stats == {"dropped": 0, "kept": 0}


# --- Parität zur Web-Implementierung (eine Fixture, zwei Leser) --------------

ORDER_FIXTURE = Path(__file__).parent / "fixtures" / "rp2_station_order.json"


def test_reihenfolge_stimmt_mit_der_geteilten_fixture_ueberein():
    """Dieselbe Fixture liest `web/src/rp2/readModel.test.ts`.

    Weicht die Python-Seite (``rank_stations``) von der Web-Seite
    (``splitStations``) ab, zeigen Lesemodus und Vollversion unterschiedliche
    Reihenfolgen — genau das soll dieser Test verhindern.
    """
    import json

    data = json.loads(ORDER_FIXTURE.read_text(encoding="utf-8"))
    rows = [dict(station) for station in data["stations"]]
    ranked = read_model.rank_stations(rows, data["fuel"])
    assert [row["station_id"] for row in ranked] == [
        "j-grenze-30",  # 30 min ist noch frisch, günstigster frischer Preis
        "f-frisch-guensig",
        "b-frisch-teuer",  # Gleichstand: Name entscheidet
        "h-frisch-teuer-2",
        "g-ohne-alter",  # ohne Alter nie frisch, aber offen
        "a-alt-billig",
        "i-gleichstand-alt",
        "c-amber",
        "e-ohne-preis",
        "d-zu",  # geschlossen zuletzt
    ]
    assert [row["rank_group"] for row in ranked] == ["fresh"] * 4 + ["older_closed"] * 6
    assert read_model.group_counts(ranked) == {"fresh": 4, "older_closed": 6}
