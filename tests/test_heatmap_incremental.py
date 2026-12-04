import datetime as dt
import random

import pytest

from app.heatmap import build_heatmap_incremental
from heatmap_reference import build_heatmap as reference


@pytest.mark.parametrize(
    "kind,basis,station",
    [
        ("level", "overall", None),
        ("level", "hour", "a"),
        ("level", "overall", "missing"),
        ("probability", "overall", None),
        ("probability", "hour", None),
        ("probability", "overall", "a"),
        ("probability", "hour", "missing"),
    ],
)
def test_incremental_matches_legacy_after_corrections_and_deletions(
    kind, basis, station
):
    rng = random.Random(41)
    start = dt.datetime(2026, 10, 20, tzinfo=dt.timezone.utc)
    points = [
        {
            "timestamp": start + dt.timedelta(hours=rng.randrange(36)),
            "station_id": rng.choice(["a", "b", None]),
            "price": rng.choice([1.5, 1.501, 1.699, 1.7]),
        }
        for _ in range(120)
    ]
    floor = start + dt.timedelta(hours=2)
    state = None
    for iteration in range(4):
        result, state = build_heatmap_incremental(
            points, kind, station, basis, floor, state
        )
        assert result == reference(points, kind, station, basis, floor)
        if iteration == 1:
            assert state["recomputed_cells"] == 0
        if iteration == 0:
            continue  # unchanged input, including duplicates
        if iteration == 1:
            points = points[1:]  # retention/window expiration
            points[10] = {**points[10], "price": 1.947}  # late correction
            points.append(dict(points[4]))  # duplicate is a separate sample
        if iteration == 2:
            points = []  # no evidence / no comparator


def test_changing_global_median_invalidates_unchanged_cells():
    start = dt.datetime(2026, 10, 20, tzinfo=dt.timezone.utc)
    points = [
        {"timestamp": start, "station_id": "a", "price": 1.5},
        {"timestamp": start + dt.timedelta(days=1), "station_id": "a", "price": 1.7},
    ]
    _, state = build_heatmap_incremental(points, "probability")
    points.append(
        {"timestamp": start + dt.timedelta(days=2), "station_id": "b", "price": 1.0}
    )
    result, next_state = build_heatmap_incremental(
        points, "probability", previous=state
    )
    assert result == reference(points, "probability")
    assert next_state["recomputed_cells"] == 3


def test_reordering_and_corrupt_cell_state():
    stamp = dt.datetime(2026, 10, 20, tzinfo=dt.timezone.utc)
    rows = [
        {"timestamp": stamp, "station_id": sid, "price": price}
        for sid, price in [("a", 1.5), ("b", 1.6), ("a", 1.5)]
    ]
    expected, state = build_heatmap_incremental(rows)
    actual, state = build_heatmap_incremental(list(reversed(rows)), previous=state)
    assert actual == expected
    assert state["recomputed_cells"] == 0
    cell = next(iter(state["cells"].values()))
    cell["value"] = 999.0
    actual, state = build_heatmap_incremental(rows, previous=state)
    assert actual == expected
    assert state["recomputed_cells"] == 1


def test_dst_null_samples_and_empty_station_filter_match_reference():
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    repeated = dt.datetime(2026, 10, 25, 2, 30, tzinfo=berlin)
    rows = [
        {"timestamp": repeated, "station_id": "a", "price": 1.699},
        {"timestamp": repeated.replace(fold=1), "station_id": "b", "price": 1.701},
        {"timestamp": None, "station_id": "a", "price": 2},
        {"timestamp": repeated, "station_id": "a", "price": float("nan")},
        {"timestamp": repeated, "station_id": None, "price": None},
    ]
    for kind in ("level", "probability"):
        for station in (None, "", "a", "missing"):
            for basis in ("overall", "hour"):
                result, state = build_heatmap_incremental(rows, kind, station, basis)
                assert result == reference(rows, kind, station, basis)
                again, state = build_heatmap_incremental(
                    rows, kind, station, basis, previous=state
                )
                assert again == result
                assert state["recomputed_cells"] == 0
