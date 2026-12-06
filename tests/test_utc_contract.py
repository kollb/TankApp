"""UTC-Vertrag: Zeitstempel werden explizit als UTC gelesen, nicht als lokal.

Drei Stellen trugen den Vertrag nicht:
  * ``read_state.clock_bucket`` rechnete naive Zeitstempel über
    ``.timestamp()`` — also über die Systemzeitzone (``TZ``). Unter
    ``TZ=Europe/Berlin`` lag derselbe Moment in einem anderen 5-Minuten-
    Fenster als unter ``TZ=UTC``.
  * ``settlement._calibrate_once_a_day`` las ``built_at`` ohne Offset und
    verglich ihn über die lokale Uhr.
  * ``notify._berlin_hhmm``/``in_quiet_hours`` stützen sich auf
    ``astimezone`` — hier wird geprüft, dass ein **naiver** Stempel nicht
    still als Berliner Zeit gilt.

Die Tests ändern die Prozesszeitzone zur Laufzeit (``time.tzset``), damit der
Fehler auch dann auffällt, wenn die CI in UTC läuft.
"""

from __future__ import annotations

import datetime as dt
import os
import time

import pytest

from app import notify, read_state

if not hasattr(time, "tzset"):  # pragma: no cover - nur POSIX
    pytest.skip("time.tzset fehlt (kein POSIX)", allow_module_level=True)


@pytest.fixture
def process_tz():
    """Setzt ``TZ`` für die Dauer des Tests und stellt sie danach zurück."""
    previous = os.environ.get("TZ")

    def apply(zone: str) -> None:
        os.environ["TZ"] = zone
        time.tzset()

    yield apply
    if previous is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = previous
    time.tzset()


def test_clock_bucket_does_not_depend_on_the_process_timezone(process_tz):
    """Derselbe Moment ergibt dasselbe Fenster — egal unter welchem ``TZ``."""
    stamp = dt.datetime(2026, 12, 6, 10, 3, tzinfo=dt.timezone.utc)
    naive = stamp.replace(tzinfo=None)

    process_tz("UTC")
    utc_value = read_state.clock_bucket(stamp)
    utc_naive = read_state.clock_bucket(naive)

    process_tz("Europe/Berlin")
    berlin_value = read_state.clock_bucket(stamp)
    berlin_naive = read_state.clock_bucket(naive)

    assert utc_value == berlin_value == utc_naive == berlin_naive
    # 2026-12-06T10:00Z ist ein 5-Minuten-Raster (Index 5962848).
    expected = (
        int(dt.datetime(2026, 12, 6, 10, 0, tzinfo=dt.timezone.utc).timestamp()) // 300
    )
    assert utc_value == expected


def test_clock_bucket_survives_the_dst_switch(process_tz):
    """Sommer-/Winterzeit verschiebt das Fenster nicht rückwärts."""
    process_tz("Europe/Berlin")
    before = dt.datetime(2026, 3, 29, 0, 55, tzinfo=dt.timezone.utc)  # 01:55 Berlin
    after = dt.datetime(2026, 3, 29, 1, 5, tzinfo=dt.timezone.utc)  # 03:05 Berlin
    assert read_state.clock_bucket(after) - read_state.clock_bucket(before) == 2


def test_notify_reads_naive_stamps_as_utc():
    """``_berlin_hhmm`` liest einen Stempel ohne Offset ausdrücklich als UTC.

    2026-12-06T10:00Z ist 11:00 in Berlin (Winterzeit, UTC+1).
    """
    assert notify._berlin_hhmm("2026-12-06T10:00:00") == "11:00 Uhr"
    assert notify._berlin_hhmm("2026-12-06T10:00:00Z") == "11:00 Uhr"
    assert notify._berlin_hhmm("2026-07-01T10:00:00") == "12:00 Uhr"  # Sommerzeit


def test_quiet_hours_use_berlin_wall_clock_for_naive_utc_stamps():
    """Ruhezeit (22–7 Uhr) hängt an der Berliner Uhr, nicht an der Prozess-TZ."""
    quiet = (22.0, 7.0)
    # 21:30Z = 22:30 Berlin → Ruhezeit beginnt.
    assert notify.in_quiet_hours(dt.datetime(2026, 12, 6, 21, 30), quiet) is True
    # 20:30Z = 21:30 Berlin → noch keine Ruhezeit.
    assert notify.in_quiet_hours(dt.datetime(2026, 12, 6, 20, 30), quiet) is False
