import datetime as dt
import random

import pytest

from app.heatmap import build_heatmap
from heatmap_reference import build_heatmap as reference


@pytest.mark.parametrize("kind", ["level", "probability"])
@pytest.mark.parametrize("station", [None, "a", "missing"])
@pytest.mark.parametrize("basis", ["hour", "overall"])
def test_randomized_heatmap_parity(kind, station, basis):
    randomizer = random.Random(17)
    start = dt.datetime(2026, 10, 20, tzinfo=dt.timezone.utc)
    points = [
        {
            "timestamp": start + dt.timedelta(minutes=randomizer.randrange(12000)),
            "price": randomizer.choice([1.5, 1.51, 1.7, None]),
            "station_id": randomizer.choice(["a", "b", None]),
        }
        for _ in range(800)
    ]
    points.extend(
        [{"timestamp": None, "price": 2}, {"timestamp": start, "price": float("nan")}]
    )
    for rows, floor in [
        (points, None),
        (points, start + dt.timedelta(days=2)),
        ([], None),
    ]:
        assert build_heatmap(rows, kind, station, basis, floor) == reference(
            rows, kind, station, basis, floor
        )
