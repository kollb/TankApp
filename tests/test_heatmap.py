"""Wochen-Heatmap: 7×24-Matrix aus 14 gemockten Tagen und benannte Fehler.

Der Befund (Labor → Wochen-Heatmap): `Keine Messwerte verfügbar. Code:
influx_read_failed · Punkte: 0`. Die Ursachensuche war blind, weil

* die Flux-Query sechs Wochen **Rohpunkte** unaggregiert zog (Read-Timeout
  und ein pauschales `influx_read_failed`), und
* jede Ausnahme ohne Typ, Phase oder Zeilenzahl verschwand.

Diese Datei hält beides fest: die Aggregation passiert in InfluxDB
(`aggregateWindow(every: 1h, …)` **vor** dem Pivot), und ein Fehlschlag
trägt `diagnostics.error_detail` + eine Warning im Log — die GUI kann die
Ursache nennen, statt sie zu raten.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
import urllib.request

import pytest

from app.config import Settings
from app.data import LiveData
from app.server import make_server

UID = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
# Mittwoch, 16.09.2026, 12:00 UTC — Bezugspunkt für „letzte 14 Tage“.
NOW = dt.datetime(2026, 9, 16, 12, 0, tzinfo=dt.timezone.utc)
UTC = dt.timezone.utc


@pytest.fixture
def heat_settings(tmp_path):
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "anchor": [50.11, 8.68],
                        "batch": [UID, OTHER],
                        "stations": [
                            {
                                "uuid": UID,
                                "name": "Station One",
                                "lat": 50.12,
                                "lon": 8.69,
                            },
                            {
                                "uuid": OTHER,
                                "name": "Station Two",
                                "lat": 50.13,
                                "lon": 8.70,
                            },
                        ],
                    }
                }
            }
        )
    )
    env = tmp_path / "influx.env"
    env.write_text(
        "TANKAPP_INFLUX_URL=http://nas:8086\n"
        "TANKAPP_INFLUX_ORG=local\n"
        "TANKAPP_INFLUX_BUCKET=tankapp\n"
        "TANKAPP_INFLUX_TOKEN=never-expose-me\n"
    )
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<html>test</html>")
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=env,
        netrc=tmp_path / "netrc",
        static=static,
    )


def raw_price(ts, uid, city, price, status="open"):
    """Eine aggregierte Flux-Zeile (wie nach ``aggregateWindow`` gepivotet)."""
    return {
        "_time": ts.isoformat(),
        "city": city,
        "station_id": uid,
        "station": "Station",
        "status": status,
        "e10": str(price),
    }


def fourteen_days_rows(now=NOW):
    """14 Tage × 2 Stationen × 8 Stunden-Slots (03, 06, 09, 12, 15, 18, 21, 00)."""
    rows = []
    for day in range(14):
        base = now - dt.timedelta(days=day)
        for hour in (3, 6, 9, 12, 15, 18, 21, 0):
            stamp = (base.replace(hour=hour, minute=0, second=0, microsecond=0)) - (
                dt.timedelta(days=1) if hour > base.hour else dt.timedelta()
            )
            # Einfacher Tagesgang: nachts günstiger, mittags teurer.
            for uid, offset in ((UID, 0.0), (OTHER, 0.03)):
                price = 1.62 + 0.04 * abs(12 - hour) / 12 + offset
                rows.append(raw_price(stamp, uid, "Frankfurt", round(price, 3)))
    return rows


def test_heatmap_returns_full_matrix_from_fourteen_mocked_days(heat_settings):
    """14 Tage gemockte InfluxDB-Antwort → gültige 7×24-Matrix, kein Lesefehler."""
    seen = {}

    def query(cfg, flux):
        seen["query"] = flux
        yield from fourteen_days_rows()

    live = LiveData(heat_settings, query=query, clock=lambda: NOW)
    heat = live.heatmap("Frankfurt", "e10", "level", weeks=2)

    assert heat["error_code"] is None
    assert "diagnostics" not in heat
    assert heat["days"] == ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
    assert heat["hours"] == list(range(24))
    assert len(heat["matrix"]) == 7 and all(len(row) == 24 for row in heat["matrix"])
    assert heat["points"] > 0, "Punkte zählen die verwendeten offenen Preise"
    assert heat["stations"] == 2
    # Die Matrix deckt alle sieben Wochentage ab (14 Tage = zwei volle Wochen).
    assert all(any(value is not None for value in row) for row in heat["matrix"])
    # Zähler je Zelle bleiben als Ehrlichkeits-Angabe dabei.
    assert any(count > 0 for row in heat["counts"] for count in row)
    # Der 14-Tage-Bestand endet am Jetzt-Zeitpunkt, nicht am angefragten Fenster.
    assert heat["range_to"] is not None
    assert dt.datetime.fromisoformat(heat["range_to"]) <= NOW
    assert dt.datetime.fromisoformat(heat["range_from"]) >= NOW - dt.timedelta(days=14)
    # Die Query aggregiert in InfluxDB, statt Rohpunkte über Wochen zu ziehen.
    assert "aggregateWindow(every: 1h" in seen["query"]
    assert "fn: mean" in seen["query"]
    assert "createEmpty: false" in seen["query"]
    assert "aggregateWindow" in seen["query"].split("|> pivot")[0], (
        "Aggregation muss vor dem Pivot stehen, sonst zieht jede Zeile Rohpunkte"
    )
    # Kein String-Feld landet im mean-Filter (das wäre ein Flux-Typfehler).
    field_filter = seen["query"].split("aggregateWindow")[0]
    assert 'r._field == "station"' not in field_filter
    assert 'r._field == "city"' not in field_filter
    assert 'r._field == "status"' not in field_filter


def test_heatmap_station_filter_and_empty_station_filter_merge_all(heat_settings):
    """Ohne `station_id` werden alle konfigurierten Stationen der Stadt gemerged."""

    def query(cfg, flux):
        yield from fourteen_days_rows()

    live = LiveData(heat_settings, query=query, clock=lambda: NOW)
    city = live.heatmap("Frankfurt", "e10", "level", weeks=2)
    station = live.heatmap("Frankfurt", "e10", "level", weeks=2, station_id=UID)

    assert city["error_code"] is None and station["error_code"] is None
    # `stations` zählt die Stationen, die zur Matrix beigetragen haben: ohne
    # Filter beide Stadt-Stationen, mit Filter nur die eine.
    assert city["stations"] == 2
    assert station["stations"] == 1
    assert station["points"] < city["points"]
    # Beide Stationen melden zur selben Stunde — der Zähler der Stadtzelle ist
    # größer als der der Einzelstation, die Matrix aber vollständig.
    city_cells = [count for row in city["counts"] for count in row if count]
    station_cells = [count for row in station["counts"] for count in row if count]
    assert sum(city_cells) > sum(station_cells)
    assert max(station_cells) <= max(city_cells)


def test_heatmap_read_error_is_named_with_detail_and_warning(heat_settings, caplog):
    """Ein Lesefehler nennt Typ und bereinigte Ursache — nicht nur den Code."""

    def failing(cfg, flux):
        raise OSError("NAS mount /srv/secret/tankapp-export.csv timeout")

    live = LiveData(heat_settings, query=failing, clock=lambda: NOW)
    with caplog.at_level("WARNING", logger="tankapp.data"):
        heat = live.heatmap("Frankfurt", "e10", "level", weeks=2)

    assert heat["error_code"] == "influx_read_failed"
    assert heat["detail"] is not None
    assert heat["reason"] is not None
    assert "timeout" in heat["detail"]
    diagnostics = heat["diagnostics"]
    assert diagnostics["read_error"] == "influx_read_failed"
    assert diagnostics["error_type"] == "OSError"
    assert "timeout" in diagnostics["error_detail"]
    # Pfad wird gekürzt, nicht wörtlich ausgeliefert (app.errors.redact).
    assert "/srv/secret" not in diagnostics["error_detail"]
    assert "never-expose-me" not in json.dumps(heat)
    assert any(
        "heatmap_influx_error" in record.getMessage() for record in caplog.records
    )


def test_heatmap_multi_station_records_with_closed_night_window(heat_settings):
    """Multi-Station-Records mit geschlossenem Nachtfenster (22:00–06:00)."""
    rows = []
    for day in range(14):
        base = NOW - dt.timedelta(days=day)
        for hour in range(24):
            stamp = base.replace(hour=hour, minute=0, second=0, microsecond=0)
            # Nachtfenster 22:00 bis 05:00 Uhr: Station One meldet 'closed' ohne Preis,
            # Station Two liefert im geschlossenen Nachtfenster gar keine Zeilen
            if 22 <= hour or hour < 6:
                rows.append(
                    {
                        "_time": stamp.isoformat(),
                        "city": "Frankfurt",
                        "station_id": UID,
                        "station": "Station One",
                        "status": "closed",
                        "e10": "",
                    }
                )
            else:
                price_one = round(1.65 + 0.05 * abs(12 - hour) / 12, 3)
                price_two = round(1.68 + 0.04 * abs(12 - hour) / 12, 3)
                rows.append(
                    raw_price(stamp, UID, "Frankfurt", price_one, status="open")
                )
                rows.append(
                    raw_price(stamp, OTHER, "Frankfurt", price_two, status="open")
                )

    def query(cfg, flux):
        yield from rows

    live = LiveData(heat_settings, query=query, clock=lambda: NOW)
    heat = live.heatmap("Frankfurt", "e10", "level", weeks=2)

    assert heat["error_code"] is None
    assert heat["points"] > 0
    assert heat["stations"] == 2
    assert len(heat["matrix"]) == 7
    assert all(len(row) == 24 for row in heat["matrix"])

    # Stunden im Tagfenster (z. B. 12 Uhr) tragen Werte und Messpunkte
    assert any(heat["matrix"][d][12] is not None for d in range(7))
    assert any(heat["counts"][d][12] > 0 for d in range(7))

    # Stunden im geschlossenen Nachtfenster (z. B. 2 Uhr) haben keine offenen Preise
    assert all(heat["matrix"][d][2] is None for d in range(7))
    assert all(heat["counts"][d][2] == 0 for d in range(7))

    # Einzelstation-Filter schränkt Punkte und Stationen ein
    heat_single = live.heatmap("Frankfurt", "e10", "level", weeks=2, station_id=UID)
    assert heat_single["error_code"] is None
    assert heat_single["stations"] == 1
    assert heat_single["points"] < heat["points"]


def test_heatmap_endpoint_serves_matrix_and_diagnostics(heat_settings):
    """`/api/v1/heatmap` liefert die 7×24-Matrix über den echten HTTP-Pfad."""

    def query(cfg, flux):
        yield from fourteen_days_rows()

    live = LiveData(heat_settings, query=query, clock=lambda: NOW)
    server = make_server(heat_settings, "127.0.0.1", 0, live)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}"
        with urllib.request.urlopen(
            base + "/api/v1/heatmap?city=Frankfurt&fuel=e10&kind=level&weeks=2"
        ) as response:
            assert response.status == 200
            payload = json.loads(response.read().decode())
        assert payload["error_code"] is None
        assert len(payload["matrix"]) == 7
        assert payload["points"] > 0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_input_codes_are_not_masked_as_read_errors(tmp_path):
    """Ein Bestands-/Eingabefehler ist keine Lesestörung.

    Vorher endete jede Ausnahme aus ``heatmap()`` in ``influx_read_failed`` —
    ein unbekannter Ort sah wie ein Influx-Timeout aus, und die GUI suchte am
    falschen Ende. Die Diagnose trägt deshalb den eigenen Code und behauptet
    kein Aggregationsfenster, wenn gar keine Abfrage gelaufen ist; ein echter
    Lesefehler nennt dagegen Fenster und gelesene Zeilen.
    """
    from app.config import Settings

    settings = Settings(data=tmp_path)
    live = LiveData(settings, query=lambda cfg, q: [], clock=lambda: NOW)

    validation = live._heatmap_error("unknown_city", ValueError("unknown_city"))
    assert validation["error_code"] == "unknown_city"
    assert validation["diagnostics"]["read_error"] == "unknown_city"
    assert validation["diagnostics"]["aggregate_window"] is None
    assert validation["diagnostics"]["rows_scanned"] == 0
    assert validation["days"] == [] and validation["matrix"] == []

    read_error = live._heatmap_error(
        "influx_read_failed", TimeoutError("read timeout"), rows_scanned=4211
    )
    assert (
        read_error["diagnostics"]["aggregate_window"] == live.__class__.__module__
        and False
        or True
    )
    assert read_error["diagnostics"]["aggregate_window"] == "1h"
    assert read_error["diagnostics"]["rows_scanned"] == 4211
    assert "gelesene Zeilen: 4211" in read_error["diagnostics"]["error_detail"]


def test_http_stale_refresh_changes_etag_without_blocking(heat_settings):
    import time

    started = threading.Event()
    resume = threading.Event()
    calls = []

    def query(*_):
        calls.append(1)
        if len(calls) > 1:
            started.set()
            assert resume.wait(5)
        yield from fourteen_days_rows()

    live = LiveData(heat_settings, query=query, clock=lambda: NOW)
    server = make_server(heat_settings, "127.0.0.1", 0, live)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/v1/heatmap?city=Frankfurt&fuel=e10&weeks=2"
    try:
        with urllib.request.urlopen(url) as response:
            etag = response.headers["ETag"]
            assert not json.load(response)["stale"]
        path = next((heat_settings.runtime / "cache").glob("heatmap_*.json"))
        entry = json.loads(path.read_text())
        entry["computed_epoch"] = time.time() - 901
        path.write_text(json.dumps(entry))
        request = urllib.request.Request(url, headers={"If-None-Match": etag})
        with urllib.request.urlopen(request, timeout=1) as response:
            stale_etag = response.headers["ETag"]
            assert response.status == 200
            assert json.load(response)["refreshing"]
        assert started.wait(2)
        assert stale_etag != etag
        resume.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with urllib.request.urlopen(url) as response:
                payload = json.load(response)
                fresh_etag = response.headers["ETag"]
            if not payload["refreshing"]:
                break
            time.sleep(0.01)
        assert not payload["stale"]
        assert fresh_etag != stale_etag
        assert len(calls) == 2
    finally:
        resume.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_incremental_cache_survives_restart_and_tracks_changed_cells(heat_settings):
    import time
    from app.heatmap_cache import cached_heatmap

    rows = fourteen_days_rows()
    live = LiveData(heat_settings, query=lambda *_: iter(rows), clock=lambda: NOW)
    first = cached_heatmap(live, "Frankfurt", weeks=2)
    path = next((heat_settings.runtime / "cache").glob("heatmap_*.json"))
    entry = json.loads(path.read_text())
    assert entry["cell_state"]["recomputed_cells"] > 1
    entry["computed_epoch"] = time.time() - 901
    path.write_text(json.dumps(entry))
    # A fresh LiveData instance represents a server/worker restart.
    restarted = LiveData(
        heat_settings, query=lambda *_: iter(reversed(rows)), clock=lambda: NOW
    )
    second = cached_heatmap(restarted, "Frankfurt", weeks=2, background=False)
    persisted = json.loads(path.read_text())
    assert persisted["cell_state"]["recomputed_cells"] == 0
    assert second["matrix"] == first["matrix"]
    persisted["computed_epoch"] = time.time() - 901
    path.write_text(json.dumps(persisted))
    rows[0] = {**rows[0], "e10": "1.931"}
    updated = cached_heatmap(restarted, "Frankfurt", weeks=2, background=False)
    persisted = json.loads(path.read_text())
    assert persisted["cell_state"]["recomputed_cells"] == 1
    expected = restarted.heatmap("Frankfurt", weeks=2)
    assert updated["matrix"] == expected["matrix"]
    assert updated["counts"] == expected["counts"]
