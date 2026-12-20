import csv
import datetime as dt
import email.message
import gzip
import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace

import pytest

from app.config import Settings
from app.data import LiveData, anchors_by_city, metadata
from app.history import convert_day, open_csv, prepare_archive
from app.server import Handler, _etag_matches, make_server

UID = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
THIRD = "00000000-0000-0000-0000-000000000003"
NOW = dt.datetime(2026, 9, 8, 10, tzinfo=dt.timezone.utc)


@pytest.fixture
def app_settings(tmp_path):
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "batch": [UID],
                        "stations": [
                            {
                                "uuid": UID,
                                "name": "Station One",
                                "lat": 50.1,
                                "lon": 8.6,
                                "maps": "javascript:evil",
                            }
                        ],
                    },
                    "Gütersloh": {
                        "label": "Gütersloh",
                        "batch": [OTHER],
                        "stations": [{"uuid": OTHER, "name": "Station Two"}],
                    },
                }
            }
        )
    )
    env = tmp_path / "influx.env"
    env.write_text(
        "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\nTANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=never-expose-me\n"
    )
    static = tmp_path / "web"
    static.mkdir()
    (static / "index.html").write_text("<html>TankApp test shell</html>")
    return Settings(
        data=tmp_path / "data",
        archive=tmp_path / "archive",
        polling=polling,
        influx_env=env,
        netrc=tmp_path / "netrc",
        static=static,
    )


def raw(status="open", value="1.729", age=5, uid=UID, city="Frankfurt"):
    return {
        "_time": (NOW - dt.timedelta(minutes=age)).isoformat(),
        "city": city,
        "station_id": uid,
        "station": "Station",
        "status": status,
        "e10": value,
    }


def test_live_uses_uuid_status_and_only_selected_stations(app_settings):
    queries = []

    def query(cfg, text):
        queries.append(text)
        return [raw()]

    live = LiveData(app_settings, query=query, clock=lambda: NOW)
    data = live.stations()
    one, two = data["stations"]
    assert one["station_id"] == UID and one["price"] == 1.729
    assert one["fresh"] and one["maps_url"].startswith("https://www.google.com/maps/")
    assert two["station_id"] == OTHER and two["price"] is None
    assert data["cities"] == ["Frankfurt", "Gütersloh"]
    assert data["decision_ready"] is False
    assert "exists r.station_id" in queries[0] and "tail(n: 1)" in queries[0]
    assert "never-expose-me" not in json.dumps(data)
    # Der Anker wandert nie in die Stations-Records; ohne konfigurierten
    # Anker ist auch das explizite Karten-Feld leer.
    assert "anchor" not in json.dumps(data["stations"])
    assert data["anchors"] == {}


@pytest.mark.parametrize(
    "status,value,age",
    [
        ("closed", "1.729", 5),
        ("no prices", "", 5),
        ("open", "false", 5),
        ("open", "", 5),
        ("open", "1.729", 31),
        ("open", "nan", 5),
    ],
)
def test_bad_or_stale_prices_never_rank(app_settings, status, value, age):
    live = LiveData(
        app_settings, query=lambda *_: [raw(status, value, age)], clock=lambda: NOW
    )
    data = live.stations()
    assert data["fresh_prices"] == 0
    assert all(item["price"] is None for item in data["stations"])


def test_cache_rechecks_age_and_failure_does_not_publish_partial_result(
    app_settings, monkeypatch
):
    clock = [NOW]
    monotonic = [1000]
    monkeypatch.setattr("app.data.time.monotonic", lambda: monotonic[0])

    def query(*_):
        yield raw()
        if monotonic[0] > 1000:
            raise ValueError("never-expose-me")

    live = LiveData(app_settings, query=query, clock=lambda: clock[0])
    assert live.stations()["fresh_prices"] == 1
    clock[0] += dt.timedelta(minutes=26)
    assert (
        live.stations()["fresh_prices"] == 0
    )  # cached payload is not automatically fresh
    clock[0] = NOW
    monotonic[0] += 31
    # Stale-While-Revalidate: Der Request antwortet sofort mit dem
    # bekannten Stand; der Fehler wird sichtbar, sobald der Hintergrund-
    # Re-Read gescheitert ist (hier Millisekunden, echter Zeitmesser —
    # time.monotonic ist gepatcht).
    deadline = time.time() + 5
    while True:
        data = live.stations()
        if data["connection_error"] == "influx_read_failed" or time.time() > deadline:
            break
        time.sleep(0.02)
    assert data["connection_error"] == "influx_read_failed"
    assert data["fresh_prices"] == 0
    assert data["stations"][0]["last_price"] == 1.729
    assert "never-expose-me" not in json.dumps(data)


def test_future_and_legacy_or_foreign_uuid_rows_are_rejected(app_settings):
    for row in [raw(age=-1), {**raw(), "station_id": ""}, raw(uid=OTHER)]:
        live = LiveData(app_settings, query=lambda *_: [row], clock=lambda: NOW)
        data = live.stations()
        assert data["connection_error"] == "influx_read_failed"
        assert data["fresh_prices"] == 0


def test_single_bad_row_does_not_hide_good_stations(app_settings):
    # Hybrid: Eine defekte Zeile neben einer guten verwirft nur die defekte —
    # Totalausfall gibt es nur, wenn ALLE Zeilen unbrauchbar sind.
    bad = raw(uid=THIRD)  # fremde UUID, nicht im Polling-Set
    live = LiveData(app_settings, query=lambda *_: [bad, raw()], clock=lambda: NOW)
    data = live.stations()
    assert data["connection_error"] is None
    assert data["fresh_prices"] == 1
    one = next(s for s in data["stations"] if s["station_id"] == UID)
    assert one["price"] == 1.729 and one["fresh"]
    assert all(s["station_id"] != THIRD for s in data["stations"])


def test_missing_setup_is_explicit_and_does_not_call_network(app_settings):
    settings = replace(app_settings, polling=app_settings.data / "missing.json")
    live = LiveData(settings, query=lambda *_: pytest.fail("network"))
    data = live.stations()
    assert data["connection_error"] == "polling_missing" and not data["stations"]
    health = live.health()
    assert health["app"] == "online"
    # Kein Polling-Set → keine Stadtoptionen (und kein erfundener Eintrag).
    assert health["city_options"] == []
    settings = replace(app_settings, influx_env=app_settings.data / "missing.env")
    live = LiveData(settings, query=lambda *_: pytest.fail("network"))
    assert live.stations()["connection_error"] == "influx_not_configured"


def test_anchor_distance_derived_metas_clean_anchor_exposed_separately(tmp_path):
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
                            {"uuid": UID, "name": "Nah", "lat": 50.12, "lon": 8.69},
                            {"uuid": OTHER, "name": "Ohne Koordinaten"},
                        ],
                    },
                    "Gütersloh": {
                        "label": "Gütersloh",
                        "batch": [THIRD],
                        "stations": [
                            {"uuid": THIRD, "name": "Weit", "lat": 51.9, "lon": 8.4}
                        ],
                    },
                }
            }
        )
    )
    settings = Settings(data=tmp_path / "data", polling=polling)
    metas, error = metadata(settings)
    assert error is None
    near = metas[("Frankfurt", UID)]["dist_km"]
    assert 1.0 < near < 2.0
    assert metas[("Frankfurt", UID)]["dist_mode"] == "air"
    # No coordinates or no anchor: no distance, never an invented one.
    assert metas[("Frankfurt", OTHER)]["dist_km"] is None
    assert metas[("Gütersloh", THIRD)]["dist_km"] is None
    # Die Stations-Metadaten selbst tragen den Anker weiterhin nicht — nur
    # die explizite, Karten-spezifische anchors_by_city-Funktion liefert ihn.
    assert "anchor" not in json.dumps(list(metas.values()))
    anchors = anchors_by_city(settings)
    assert anchors == {"Frankfurt": (50.11, 8.68)}
    # Der /stations-Payload trägt den Anker nur für die abgefragte Stadt.
    live = LiveData(settings, query=lambda *_: [], clock=lambda: NOW)
    frankfurt = live.stations(city="Frankfurt")
    assert frankfurt["anchors"] == {"Frankfurt": {"lat": 50.11, "lon": 8.68}}
    assert live.stations(city="Gütersloh")["anchors"] == {}


def test_station_metadata_decodes_html_entities_for_display(tmp_path):
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "batch": [UID],
                        "stations": [
                            {
                                "uuid": UID,
                                "name": "Globus GmbH &amp; Co. KG",
                                "brand": "Marke &amp; Partner",
                            }
                        ],
                    }
                }
            }
        )
    )

    metas, error = metadata(Settings(data=tmp_path / "data", polling=polling))

    assert error is None
    assert metas[("Frankfurt", UID)]["name"] == "Globus GmbH & Co. KG"
    assert metas[("Frankfurt", UID)]["brand"] == "Marke & Partner"


def test_discover_format_anchor_lat_lon_also_derives_distances(tmp_path):
    """discover_stations schreibt lat/lon auf Set-Ebene; add-city nutzt 'anchor'.

    Beide bezeichnen denselben privaten Referenzpunkt — beide liefern
    Entfernungen, sonst würde dieselbe Stadt je nach Herkunft des Sets
    mit oder ohne km-Badge angezeigt (z. B. Frankfurt ohne Gütersloh).
    """
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Gütersloh": {
                        "label": "Gütersloh",
                        "anchor": [51.9, 8.4],
                        "batch": [UID],
                        "stations": [
                            {"uuid": UID, "name": "A", "lat": 51.91, "lon": 8.41}
                        ],
                    },
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "lat": 50.11,
                        "lon": 8.68,
                        "radius_km": 25,
                        "batch": [OTHER],
                        "stations": [
                            {"uuid": OTHER, "name": "B", "lat": 50.12, "lon": 8.69}
                        ],
                    },
                }
            }
        )
    )
    settings = Settings(data=tmp_path / "data", polling=polling)
    metas, error = metadata(settings)
    assert error is None
    assert 0.5 < metas[("Gütersloh", UID)]["dist_km"] < 2.0
    assert 0.5 < metas[("Frankfurt", OTHER)]["dist_km"] < 2.0
    # In den Metadaten bleibt der Referenzpunkt unsichtbar …
    payload = json.dumps(list(metas.values()))
    assert "50.11" not in payload and "8.68" not in payload
    # … anchors_by_city kennt beide Anker-Schreibweisen (anchor vs. lat/lon).
    anchors = anchors_by_city(settings)
    assert anchors["Gütersloh"] == (51.9, 8.4)
    assert anchors["Frankfurt"] == (50.11, 8.68)


def test_driving_distance_uses_osrm_not_air(tmp_path, monkeypatch):
    monkeypatch.setenv("TANKAPP_OSRM", "1")

    def fake_driving(anchor, targets, cache_path):
        assert anchor == (50.11, 8.68)
        assert cache_path.name == "road_route_cache.json"
        return [(3.4, "road") for _ in targets]

    monkeypatch.setattr("app.data.driving_km", fake_driving)
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "anchor": [50.11, 8.68],
                        "batch": [UID],
                        "stations": [
                            {"uuid": UID, "name": "Nah", "lat": 50.12, "lon": 8.69}
                        ],
                    }
                }
            }
        )
    )
    metas, error = metadata(Settings(data=tmp_path / "data", polling=polling))
    assert error is None
    assert metas[("Frankfurt", UID)]["dist_km"] == 3.4
    assert metas[("Frankfurt", UID)]["dist_mode"] == "road"
    assert "50.11" not in json.dumps(list(metas.values()))


def test_invalid_anchor_is_ignored_instead_of_guessing(tmp_path):
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "anchor": [0, 0],
                        "batch": [UID],
                        "stations": [
                            {"uuid": UID, "name": "Nah", "lat": 50.12, "lon": 8.69}
                        ],
                    }
                }
            }
        )
    )
    settings = Settings(data=tmp_path / "data", polling=polling)
    metas, error = metadata(settings)
    assert error is None and metas[("Frankfurt", UID)]["dist_km"] is None
    # Ein ungültiger Anker taucht auch nicht als Karten-Pin auf.
    assert anchors_by_city(settings) == {}


# --- 0.24.0: Straßen-Distanzen ohne Request-Blockade -------------------------
# Vorher: jeder Request (inkl. /health) holte fehlende OSRM-Routen live —
# auf einem NAS mit wackeligem Internet/DNS 54–67 s Antwortzeit. Jetzt:
# Request-Pfad nur lokaler Cache, Fetch im Hintergrund.


def _write_anchored_polling(tmp_path, anchor=(50.11, 8.68)):
    """Ein Stadtset mit Anker + Koordinaten → der Routing-Pfad wird aktiv."""
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "anchor": list(anchor),
                        "batch": [UID],
                        "stations": [
                            {"uuid": UID, "name": "Nah", "lat": 50.12, "lon": 8.69}
                        ],
                    }
                }
            }
        )
    )
    return polling


def test_metadata_is_memoized_until_inputs_change(tmp_path, monkeypatch):
    polling = _write_anchored_polling(tmp_path)
    settings = Settings(data=tmp_path / "data", polling=polling)
    calls = []

    def fake_driving(anchor, targets, cache_path):
        calls.append(tuple(targets))
        return [(3.4, "road") for _ in targets]

    monkeypatch.setattr("app.data.driving_km", fake_driving)
    first, error = metadata(settings)
    second, _ = metadata(settings)
    third, _ = metadata(settings)
    assert error is None
    assert len(calls) == 1  # Memo: Ableitung nur beim ersten Zugriff
    assert first == second == third
    # Unabhängige Kopien: Mutation des Aufrufers vergiftet nicht das Memo.
    first[("Frankfurt", UID)]["name"] = "mutiert"
    again, _ = metadata(settings)
    assert again[("Frankfurt", UID)]["name"] == "Nah"
    assert len(calls) == 1
    # polling.json geändert (frische mtime) → Neuberechnung.
    stamp = polling.stat()
    os.utime(polling, (stamp.st_atime + 2, stamp.st_mtime + 2))
    metadata(settings)
    assert len(calls) == 2


def test_request_path_never_waits_for_osrm_and_background_fills_cache(
    tmp_path, monkeypatch
):
    import road_route

    monkeypatch.setenv("TANKAPP_OSRM", "1")
    monkeypatch.delenv("TANKAPP_OSRM_URL", raising=False)
    polling = _write_anchored_polling(tmp_path)
    settings = Settings(data=tmp_path / "data", polling=polling)
    cache_file = settings.runtime / "road_route_cache.json"

    state = {"batches": 0}

    def slow_batch(self, src, targets, want_duration):
        state["batches"] += 1
        time.sleep(3.0)  # simuliert einen empfindlich langsamen OSRM-Server
        return [
            {
                "dist_km": road_route.haversine_km(src[0], src[1], t[0], t[1]) * 1.3,
                "dur_min": None,
            }
            for t in targets
        ]

    monkeypatch.setattr(road_route.RoadRouter, "_table_batch", slow_batch)
    monkeypatch.setattr(
        road_route.RoadRouter, "check_anchor_snap", lambda self, *a, **k: None
    )

    start = time.monotonic()
    metas, error = metadata(settings)
    elapsed = time.monotonic() - start
    assert error is None
    # Der Request wird beantwortet, obwohl der Router „hängt“.
    assert elapsed < 2.0
    entry = metas[("Frankfurt", UID)]
    assert entry["dist_mode"] == "air"  # ehrlicher Fallback, nie erfunden
    assert entry["dist_km"] is not None

    # Der Hintergrund-Fetch (3 s) schreibt die Cache-Datei nach.
    deadline = time.monotonic() + 15
    while not cache_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert cache_file.is_file()

    # Neue mtime → nächstes metadata() nutzt die Straßen-Distanz,
    # ohne einen neuen Netz-Call.
    metas2, _ = metadata(settings)
    assert metas2[("Frankfurt", UID)]["dist_mode"] == "road"
    assert state["batches"] == 1  # Route wurde genau einmal geholt


def test_route_refresh_is_debounced_while_failing(tmp_path, monkeypatch):
    import road_route

    monkeypatch.setenv("TANKAPP_OSRM", "1")
    polling = _write_anchored_polling(tmp_path)
    settings = Settings(data=tmp_path / "data", polling=polling)

    state = {"batches": 0}

    def failing_batch(self, src, targets, want_duration):
        state["batches"] += 1
        raise TimeoutError("simulierter Internet-Ausfall")

    monkeypatch.setattr(road_route.RoadRouter, "_table_batch", failing_batch)
    monkeypatch.setattr(
        road_route.RoadRouter, "check_anchor_snap", lambda self, *a, **k: None
    )

    metadata(settings)  # Versuch 1
    time.sleep(0.3)  # Versuch 1 läuft zu Ende (Fail ist schnell)
    stamp = polling.stat()  # Neuberechnung erzwingen → würde neu kicken
    os.utime(polling, (stamp.st_atime + 2, stamp.st_mtime + 2))
    metadata(settings)  # Versuch 2 muss vom Cooldown unterdrückt werden
    time.sleep(0.3)
    assert state["batches"] == 1  # kein Anstapeln beim Internet-Ausfall


def test_osrm_url_env_is_honored(tmp_path, monkeypatch):
    import road_route

    monkeypatch.setenv("TANKAPP_OSRM", "1")
    monkeypatch.setenv("TANKAPP_OSRM_URL", "http://192.168.178.10:5000")
    polling = _write_anchored_polling(tmp_path)
    settings = Settings(data=tmp_path / "data", polling=polling)

    seen = []

    class SpyRouter(road_route.RoadRouter):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            seen.append(self.base_url)

        def _table_batch(self, src, targets, want_duration):
            return [{"dist_km": 1.0, "dur_min": None} for _ in targets]

        def check_anchor_snap(self, *args, **kwargs):
            return None  # Test: kein echtes HTTP

    monkeypatch.setattr(road_route, "RoadRouter", SpyRouter)
    metas, error = metadata(settings)
    assert error is None
    assert seen, "Router wurde gar nicht instanziiert"
    assert all(url == "http://192.168.178.10:5000" for url in seen)
    assert metas[("Frankfurt", UID)]["dist_mode"] == "air"  # vor dem Refresh

    cache_file = settings.runtime / "road_route_cache.json"
    deadline = time.monotonic() + 10
    while not cache_file.is_file() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert cache_file.is_file()
    metas2, _ = metadata(settings)
    assert metas2[("Frankfurt", UID)]["dist_mode"] == "road"
    assert metas2[("Frankfurt", UID)]["dist_km"] == 1.0


def test_health_does_not_wait_for_router(tmp_path, monkeypatch):
    import road_route

    monkeypatch.setenv("TANKAPP_OSRM", "1")
    polling = _write_anchored_polling(tmp_path)
    settings = Settings(data=tmp_path / "data", polling=polling)

    def slow_batch(self, src, targets, want_duration):
        time.sleep(5.0)
        return [{"dist_km": 1.0, "dur_min": None} for _ in targets]

    monkeypatch.setattr(road_route.RoadRouter, "_table_batch", slow_batch)
    monkeypatch.setattr(
        road_route.RoadRouter, "check_anchor_snap", lambda self, *a, **k: None
    )

    live = LiveData(settings, query=lambda *_: [raw()], clock=lambda: NOW)
    start = time.monotonic()
    health = live.health()
    assert time.monotonic() - start < 2.0  # Healthcheck-Budget: 3–5 s
    assert health["app"] == "online"
    assert health["station_count"] == 1


def test_health_nennt_alle_staedte_auch_bei_stadtfilter(app_settings):
    """`city_options` kommt aus dem Polling-Set, nicht aus den Preiszeilen.

    Vorher leitete die GUI ihre Stadtauswahl nur aus den (gefilterten)
    Stations-Antworten ab: Mit gespeicherter Stadt `Frankfurt` verschwand
    `Gütersloh` aus dem Dropdown. `/api/v1/health` nennt deshalb alle Städte
    des Polling-Sets — unabhängig davon, welche Stadt gerade abgefragt wird.
    """
    live = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)

    # Gegenprobe: Die gefilterte Antwort zeigt nur Frankfurt, kennt aber beide
    # Städte weiterhin in `cities`.
    filtered = live.stations("e10", "Frankfurt")
    assert filtered["cities"] == ["Frankfurt", "Gütersloh"]
    assert {station["city"] for station in filtered["stations"]} == {"Frankfurt"}

    health = live.health()
    assert health["station_count"] == 2
    assert health["city_options"] == [
        {"value": "Frankfurt", "label": "Frankfurt"},
        {"value": "Gütersloh", "label": "Gütersloh"},
    ]


def test_api_health_und_stations_nennen_beide_staedte(app_settings):
    """Abnahme am HTTP-Rand: Genau das liefert die GUI ihre zwei Ebenen.

    `/api/v1/health` nennt `city_options` (Städte des Polling-Sets, unabhängig
    vom Filter), `/api/v1/stations?city=Frankfurt` bleibt bei einer gefilterten
    Zeilenliste, trägt aber weiterhin beide `cities`. Der Test prüft den schon
    serialisierten Payload — nicht nur die Python-Rückgabe.
    """
    live = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(app_settings, "127.0.0.1", 0, live)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/api/v1/health", timeout=10) as response:
            health = json.load(response)
        assert health["city_options"] == [
            {"value": "Frankfurt", "label": "Frankfurt"},
            {"value": "Gütersloh", "label": "Gütersloh"},
        ]
        with urllib.request.urlopen(
            base + "/api/v1/stations?fuel=e10&city=Frankfurt", timeout=10
        ) as response:
            stations = json.load(response)
        assert stations["cities"] == ["Frankfurt", "Gütersloh"]
        assert {row["city"] for row in stations["stations"]} == {"Frankfurt"}
    finally:
        server.shutdown()
        server.server_close()


def test_city_options_use_the_set_key_when_a_label_is_missing(tmp_path):
    """Ohne `label` ist der Set-Key die sichtbare Stadt — wie in `stations()`."""
    polling = tmp_path / "polling.json"
    polling.write_text(
        json.dumps(
            {
                "sets": {
                    "GT": {"stations": [{"uuid": UID, "name": "Ohne Label"}]},
                    "Frankfurt": {
                        "label": "Frankfurt",
                        "stations": [{"uuid": OTHER, "name": "Mit Label"}],
                    },
                }
            }
        )
    )
    settings = Settings(data=tmp_path / "data", polling=polling)
    health = LiveData(settings, query=lambda *_: []).health()
    assert health["city_options"] == [
        {"value": "Frankfurt", "label": "Frankfurt"},
        {"value": "GT", "label": "GT"},
    ]


# --- 0.24.0: Stations-Preise, Stale-While-Revalidate ------------------------
# Steady-State: veralteter Cache → sofortiger Antwort mit bekanntem Stand,
# InfluxDB-Read im Hintergrund (Single-Flight). Erst-Ladung bleibt synchron.


def _stale_cache_entry(live, key=None):
    """Cache-Eintrag künstlich veralten (Zeitstempel in die Vergangenheit)."""
    if key is None:
        key = next(iter(live.cache))
    mono, rows, error, loading = live.cache[key]
    live.cache[key] = (0.0, rows, error, False)
    return key


def test_stations_never_wait_for_influx_on_stale_cache(app_settings):
    phase = {"slow": False}
    state = {"queries": 0}

    def query(cfg, text):
        state["queries"] += 1
        if phase["slow"]:
            time.sleep(2.0)  # langsamer NAS-InfluxDB-Scan
        return [raw()]

    live = LiveData(app_settings, query=query, clock=lambda: NOW)
    first = live.stations()  # Erst-Ladung: synchron (wie bisher)
    assert first["fresh_prices"] == 1

    # Cache veraltern + Read verlangsamen: der Request darf nicht warten.
    key = _stale_cache_entry(live)
    phase["slow"] = True
    before = state["queries"]

    start = time.monotonic()
    stale = live.stations()
    assert time.monotonic() - start < 1.0  # bekannter Stand, kein 2-s-Warten
    assert stale["fresh_prices"] == 1  # bekannter Preis bleibt stehen
    assert stale["connection_error"] is None  # während des Refresh: kein Fehler

    # Hintergrund-Revalidation läuft ein: Eintrag frisch, genau ein Read.
    wait_until = time.monotonic() + 10
    while time.monotonic() < wait_until:
        entry = live.cache[key]
        if not entry[3] and time.monotonic() - entry[0] < LiveData.STALE_AFTER_S:
            break
        time.sleep(0.05)
    assert state["queries"] == before + 1  # Single-Flight


def test_stations_influx_refresh_is_single_flight(app_settings):
    state = {"queries": 0}

    def slow_query(cfg, text):
        state["queries"] += 1
        time.sleep(1.5)
        return [raw()]

    live = LiveData(app_settings, query=slow_query, clock=lambda: NOW)
    live.stations()  # Erst-Ladung (synchron)
    key = _stale_cache_entry(live)
    before = state["queries"]

    results = []
    threads = [
        threading.Thread(target=lambda: results.append(live.stations()))
        for _ in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert len(results) == 3  # alle Requests sofort beantwortet

    deadline = time.monotonic() + 10
    while live.cache[key][3] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert state["queries"] == before + 1  # 3 parallele Requests, 1 Read


def test_stations_influx_failure_keeps_known_rows(app_settings):
    phase = {"fail": False}

    def query(cfg, text):
        if phase["fail"]:
            raise OSError("InfluxDB unerreichbar (simuliert)")
        return [raw()]

    live = LiveData(app_settings, query=query, clock=lambda: NOW)
    assert live.stations()["fresh_prices"] == 1  # Erst-Ladung ok

    # Cache veraltern, Read brechen lassen: bekannter Stand bleibt,
    # Fehler erscheint, sobald der Hintergrund-Read gescheitert ist.
    _stale_cache_entry(live)
    phase["fail"] = True
    deadline = time.monotonic() + 5
    while True:
        data = live.stations()
        if (
            data["connection_error"] == "influx_read_failed"
            or time.monotonic() > deadline
        ):
            break
        time.sleep(0.05)
    assert data["connection_error"] == "influx_read_failed"
    assert data["fresh_prices"] == 0  # Fehler → nichts „frisch“
    assert data["stations"][0]["last_price"] == 1.729  # bekannter Preis bleibt


def test_prewarm_waits_for_influx_health_before_reads(app_settings, monkeypatch):
    order = []
    done = threading.Event()

    def ready(_cfg, *, timeout):
        order.append(("ready", timeout))

    live = LiveData(app_settings, clock=lambda: NOW)

    def load(fuel, _metas):
        order.append(("load", fuel))
        if len(order) == 4:
            done.set()

    monkeypatch.setattr("app.data.influx.wait_until_ready", ready)
    monkeypatch.setattr(live, "_load", load)
    live.prewarm()

    assert done.wait(5)
    assert order[0] == ("ready", 30)
    assert {fuel for kind, fuel in order[1:] if kind == "load"} == {
        "e10",
        "e5",
        "diesel",
    }


def test_prewarm_warms_all_fuels(app_settings):
    calls = []

    def slow_query(cfg, text):
        calls.append(1)
        time.sleep(0.2)
        return [raw()]

    live = LiveData(app_settings, query=slow_query, clock=lambda: NOW)
    live.prewarm()  # e10/e5/diesel im Hintergrund
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if len(calls) >= 3 and {key[0] for key in live.cache} == {
            "e10",
            "e5",
            "diesel",
        }:
            break
        time.sleep(0.05)
    assert len(calls) == 3  # alle drei Kraftstoffe, kein Mehrfach-Start
    assert {key[0] for key in live.cache} == {"e10", "e5", "diesel"}


def test_series_does_not_forward_fill_closed_or_missing_fuel(app_settings):
    live = LiveData(
        app_settings,
        query=lambda *_: [raw(age=20), raw("closed", age=10), raw(value="", age=5)],
        clock=lambda: NOW,
    )
    points = live.series(UID, "Frankfurt", "e10")["points"]
    assert [point["price"] for point in points] == [1.729, None, None]
    with pytest.raises(ValueError):
        live.series("not-selected", "Frankfurt", "e10")
    with pytest.raises(ValueError):
        live.series(UID, "Frankfurt", "e10", 999)


def test_forecast_never_releases_calibration_from_artifact_flags(app_settings):
    path = app_settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "forecasts": [
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "E10",
                        "origin": (NOW - dt.timedelta(days=2)).isoformat(),
                        "points": [],
                        "decision_ready": True,
                        "calibrated": True,
                    }
                ]
            }
        )
    )
    live = LiveData(app_settings, clock=lambda: NOW)
    forecast = live.forecast(UID, "Frankfurt", "e10")
    assert forecast["stale"] is True
    assert forecast["calibrated"] is False and forecast["decision_ready"] is False


def test_series_reports_reach_of_actual_prices_not_requested_window(app_settings):
    """C11: Reichweite und Bestand kommen aus den Daten, nicht aus ``hours``.

    Angefragt sind 24 Stunden, geliefert werden drei Meldungen über 20 Minuten,
    davon eine geschlossene. Die Linie darf nicht so wirken, als deckte sie den
    ganzen Tag ab — und die geschlossene Meldung ist eine Beobachtung, aber kein
    Preis, zaehlt also nicht in ``n_points`` und begrenzt die Reichweite nicht.
    """
    live = LiveData(
        app_settings,
        query=lambda *_: [raw(age=20), raw(age=10), raw("closed", age=5)],
        clock=lambda: NOW,
    )
    res = live.series(UID, "Frankfurt", "e10", 24)
    assert res["error_code"] is None
    assert len(res["points"]) == 3
    assert res["n_points"] == 2
    assert res["range_from"] == (NOW - dt.timedelta(minutes=20)).isoformat()
    assert res["range_to"] == (NOW - dt.timedelta(minutes=10)).isoformat()


def test_series_without_any_price_reports_empty_reach(app_settings):
    """Nur geschlossene Meldungen: kein Bestand, also keine erfundene Spanne."""
    live = LiveData(
        app_settings,
        query=lambda *_: [raw("closed", age=20)],
        clock=lambda: NOW,
    )
    res = live.series(UID, "Frankfurt", "e10", 24)
    assert res["n_points"] == 0
    assert res["range_from"] is None and res["range_to"] is None


def test_forecast_passes_fit_reach_through_and_defaults_to_none(app_settings):
    """C11: Die Fit-Reichweite steht im Modell; sie muss in der Antwort ankommen.

    Zweiter Eintrag ist eine aeltere Publikation ohne die Felder — dort darf
    nichts geschaetzt werden, die Antwort nennt ``None``.
    """
    path = app_settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True)
    origin = (NOW - dt.timedelta(hours=2)).isoformat()
    path.write_text(
        json.dumps(
            {
                "forecasts": [
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "E10",
                        "origin": origin,
                        "points": [],
                        "range_from": "2026-07-28T00:00:00+00:00",
                        "range_to": "2026-09-08T07:55:00+00:00",
                        "n_points": 11712,
                        "n_days": 41,
                    },
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "E5",
                        "origin": origin,
                        "points": [],
                    },
                ]
            }
        )
    )
    live = LiveData(app_settings, clock=lambda: NOW)
    fresh = live.forecast(UID, "Frankfurt", "e10")
    assert fresh["range_from"] == "2026-07-28T00:00:00+00:00"
    assert fresh["n_points"] == 11712 and fresh["n_days"] == 41
    old = live.forecast(UID, "Frankfurt", "e5")
    assert old["range_from"] is None and old["n_points"] is None


def test_forecast_carries_model_parameters_for_labor_cards(app_settings):
    """Befund N1 (23.09.2026, Runde 2): Die Labor-Karten „Modell & Parameter“
    lesen Beta-Vektor, AR(2)-Koeffizienten, Feiertags- und Rechtslage-Felder
    aus dem Forecast-Payload. Vor 0.68.1 lebten sie nur im Modell-Artefakt
    (``models-*.json``); die Karten zeigten „Kein Beta-Vektor im Forecast-
    Payload“. Die Antwort reicht jede veröffentlichte Zeile unverändert
    durch — dieser Test hält das fest.
    """
    path = app_settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True)
    origin = (NOW - dt.timedelta(hours=2)).isoformat()
    path.write_text(
        json.dumps(
            {
                "forecasts": [
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "E10",
                        "origin": origin,
                        "points": [],
                        "beta": [0.0] * 13,
                        "ar_phi": [0.5, 0.1],
                        "holiday_beta": 0.02,
                        "holiday_source": "none",
                        "law_floor": "2026-04-01T12:00:00+02:00",
                        "law_floor_active": False,
                        "pre_law_points_excluded": 0,
                        "law_rise_outside_noon": 1,
                        "bootstrap_samples": 2000,
                        "shared_draws": True,
                    }
                ]
            }
        )
    )
    live = LiveData(app_settings, clock=lambda: NOW)
    forecast = live.forecast(UID, "Frankfurt", "e10")
    assert forecast["beta"] == [0.0] * 13
    assert forecast["ar_phi"] == [0.5, 0.1]
    assert forecast["holiday_beta"] == 0.02
    assert forecast["holiday_source"] == "none"
    assert forecast["law_floor"] == "2026-04-01T12:00:00+02:00"
    assert forecast["law_floor_active"] is False
    assert forecast["pre_law_points_excluded"] == 0
    assert forecast["law_rise_outside_noon"] == 1
    assert forecast["bootstrap_samples"] == 2000
    assert forecast["shared_draws"] is True


def test_nan_quantile_points_do_not_break_public_endpoints(app_settings):
    """B1: Die Engine publiziert Quantil-Punkte mit NaN („Punkt nicht gestützt“).

    Mit ``allow_nan=False`` brach ein einzelner NaN die ganze Antwort mit
    400 ``invalid_query``: ``/last_forecasts`` (der RP2-Cache konnte sich nie
    füllen), ``/forecast`` (Labor) und ``/day`` (Tageskurve). Jetzt kommen
    ungestützte Punkte als ``null`` an, und die Tageskurve lässt sie aus.
    """
    nan = float("nan")
    path = app_settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True)
    unsupported_ts = (NOW - dt.timedelta(hours=20)).isoformat()
    supported_ts = (NOW - dt.timedelta(hours=19)).isoformat()
    path.write_text(
        json.dumps(
            {
                "published_at": (NOW - dt.timedelta(hours=2)).isoformat(),
                "forecasts": [
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "E10",
                        "origin": (NOW - dt.timedelta(hours=2)).isoformat(),
                        "points": [
                            {
                                "timestamp": unsupported_ts,
                                "q025": nan,
                                "q10": nan,
                                "q50": nan,
                                "q90": nan,
                                "q975": nan,
                            },
                            {
                                "timestamp": supported_ts,
                                "q025": 1.5,
                                "q10": 1.52,
                                "q50": 1.55,
                                "q90": 1.59,
                                "q975": 1.62,
                            },
                        ],
                    }
                ],
            }
        )
    )
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(app_settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        # RP2-Cache-Quelle: 200 statt 400, der NaN-Punkt ist null.
        with urllib.request.urlopen(base + "/api/v1/last_forecasts") as response:
            assert response.status == 200
            payload = json.loads(response.read())
        points = payload["forecasts"][0]["points"]
        assert points[0]["q50"] is None
        assert points[1]["q50"] == 1.55

        # Labor: 200 trotz ungestütztem Punkt.
        with urllib.request.urlopen(
            base + f"/api/v1/forecast?station_id={UID}&city=Frankfurt&fuel=e10"
        ) as response:
            assert response.status == 200
            forecast = json.loads(response.read())
        assert forecast["points"][0]["q025"] is None
        assert forecast["points"][1]["q50"] == 1.55

        # Tageskurve: der ungestützte Punkt ist kein Preis — er fehlt, der
        # gestützte Punkt bleibt (Berlin 16 vs. 17 Uhr am 2026-09-07).
        with urllib.request.urlopen(
            base + f"/api/v1/day?station={UID}&day=2026-09-07"
        ) as response:
            assert response.status == 200
            day = json.loads(response.read())
        assert day["ok"] is True
        assert day["points"] == [{"h": 17, "ct": 155.0, "open": True}]
    finally:
        server.shutdown()


def test_http_client_disconnect_stays_silent(app_settings):
    # Browser-Reload mitten in der Antwort: erst ConnectionReset, dann
    # BrokenPipe bei der Fehlerantwort — beides ohne Traceback schlucken.
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)

    class Disconnecting:
        def __init__(self):
            self.calls = 0

        def write(self, chunk):
            self.calls += 1
            if self.calls == 1:
                raise ConnectionResetError(104, "Connection reset by peer")
            raise BrokenPipeError(32, "Broken pipe")

    handler = Handler.__new__(Handler)
    handler.command = "GET"
    handler.path = "/api/v1/stations?fuel=e10"
    handler.requestline = "GET /api/v1/stations?fuel=e10 HTTP/1.1"
    handler.request_version = "HTTP/1.1"
    handler._headers_buffer = []
    # O24: Seit HTTP/1.1 prüft serve_get den Request-Body (Keep-Alive darf
    # keinen ungelesenen Body im Strom lassen) — der Fake-Handler braucht
    # deshalb Header, im echten Request sind sie immer gesetzt.
    handler.headers = email.message.Message()
    handler.close_connection = False
    handler.data = data
    handler.wfile = Disconnecting()
    handler.do_GET()


def test_http_serves_gui_and_read_only_api_but_never_secrets(app_settings):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(app_settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/") as response:
            assert b"TankApp test shell" in response.read()
            assert response.headers["Cache-Control"] == "no-store"
            # CSP muss die OSM-Kacheln der Karte erlauben, sonst blockiert
            # der Browser jedes <img> von *.tile.openstreetmap.org.
            csp = response.headers["Content-Security-Policy"]
            assert "https://*.tile.openstreetmap.org" in csp
            assert "img-src" in csp
            # Kein 'unsafe-inline': der Theme-Bootstrap liegt als eigene
            # Datei in web/public/theme-boot.js (C4, 0.31.0).
            assert "'unsafe-inline'" not in csp.split("style-src")[0]
            # OSM-Tile-Usage-Policy: für Browser-Anwendungen ist ein Referer
            # Pflicht. `no-referrer` (bis 0.30.0) lieferte 403 „Access
            # blocked — App is not following the Usage Policy“.
            assert (
                response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
            )
        with urllib.request.urlopen(base + "/api/v1/stations?fuel=e10") as response:
            assert json.load(response)["fresh_prices"] == 1
        for path in [
            "/data/influx.env",
            "/.env",
            "/%2e%2e/influx.env",
            "/api/v1/unknown",
            "/assets/",
        ]:
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(base + path)
            assert error.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(base + "/api/v1/stations?fuel=invalid")
        assert error.value.code == 400
        with urllib.request.urlopen(
            urllib.request.Request(base + "/", method="HEAD")
        ) as response:
            assert response.read() == b""
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                urllib.request.Request(
                    base + "/api/v1/restart", data=b"{}", method="POST"
                )
            )
        assert error.value.code == 501
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_overview_bundles_the_daily_payload_in_one_call(app_settings):
    # B7: Eine Anfrage statt sechs Parallel-Polls — jeder Teil muss dieselbe
    # Antwort liefern wie der jeweilige Einzelpfad (keine neue Semantik).
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    params = {"fuel": "e10", "city": "Frankfurt", "station_id": UID}
    overview = data.overview(params)
    assert set(overview) == {
        "generated_at",
        # A21-B2.2 (#203): Revisionsangabe und explizite Teilfehler sind
        # additiv — der Vertrag wächst, die Teile bleiben formgleich.
        "data_version",
        "partial_errors",
        "decide",
        "stats_summary",
        "episodes",
        "day",
        "error_code",
    }
    assert overview["error_code"] is None
    # Alle Teile haben geantwortet → leere Liste (nicht: „unbekannt“).
    assert overview["partial_errors"] == []
    assert isinstance(overview["data_version"], str) and overview["data_version"]
    assert overview["decide"] == data.decide(params)
    assert "fills" not in overview
    assert overview["stats_summary"] == data.stats_summary(
        {"fuel": "e10", "city": "Frankfurt"}
    )
    assert overview["episodes"] == data.episodes("due")
    # O20: Die Tageskurve bleibt die Antwort des Einzelpfads — neu ist
    # ausschließlich die feste Farbskala (`band`), die nur das Bundle trägt.
    day = overview["day"]
    single = data.series(UID, "Frankfurt", "e10", 24)
    # P0 (IST-Preise): ``band`` (O20-Farbskala) ist der einzige Zusatz des
    # Bundles — die Identität der Kurve (``station_id``/``city``) steht jetzt
    # in **beiden** Antworten und muss zur Station gehören.
    assert set(day) - set(single) == {"band"}
    assert (day["station_id"], day["city"]) == (UID, "Frankfurt")
    assert (single["station_id"], single["city"]) == (UID, "Frankfurt")
    assert {key: value for key, value in day.items() if key != "band"} == single


def test_overview_unknown_station_keeps_the_rest_and_drops_only_the_day(
    app_settings,
):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    overview = data.overview(
        {"fuel": "e10", "city": "Frankfurt", "station_id": "keine-station"}
    )
    assert overview["day"] is None
    # decide bleibt rechenfähig (wählt die günstigste frische Station selbst).
    assert overview["decide"].get("error_code") is None
    assert "fills" not in overview


def test_overview_rejects_invalid_fuel_like_the_single_routes(app_settings):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    with pytest.raises(ValueError) as error:
        data.overview({"fuel": "benzin"})
    assert str(error.value) == "invalid_fuel"


def test_http_overview_is_one_get_with_the_single_route_status(app_settings):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(app_settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(
            base + "/api/v1/overview?fuel=e10&city=Frankfurt&station_id=" + UID
        ) as response:
            payload = json.load(response)
            assert response.status == 200
            assert "decide" in payload and "fills" not in payload
            assert payload["day"]["n_points"] == 1
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(base + "/api/v1/overview?fuel=invalid")
        assert error.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _start_server(app_settings, data):
    server = make_server(app_settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def _stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_receipt_endpoints_advertise_deprecation(app_settings):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server, thread, base = _start_server(app_settings, data)
    try:
        with urllib.request.urlopen(base + "/api/v1/fills") as response:
            assert response.status == 200
            assert response.headers.get("Deprecation") == "true"
            assert "deprecated" in response.headers.get("Warning", "").lower()
        with urllib.request.urlopen(base + "/api/v1/fills/summary") as response:
            assert response.headers.get("Deprecation") == "true"
        with urllib.request.urlopen(base + "/api/v1/fills.csv") as response:
            assert response.headers.get("Deprecation") == "true"
    finally:
        _stop_server(server, thread)


def test_overview_etag_and_304_when_data_unchanged(app_settings):
    # B7-Revalidierung: gleicher Datenstand + gleiche Parameter → 304 ohne
    # Body statt 5–10-s-Neuberechnung.
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server, thread, base = _start_server(app_settings, data)
    try:
        path = "/api/v1/overview?fuel=e10&city=Frankfurt&station_id=" + UID
        # Warm-up: der erste Request legt den Feedback-Store an (Episode) —
        # eine legitime, einmalige Datenstands-Änderung. Ab dem zweiten
        # Request ist der Zustand stationär.
        urllib.request.urlopen(base + path).read()
        with urllib.request.urlopen(base + path) as response:
            payload = json.load(response)
            assert response.status == 200
            etag = response.headers.get("ETag")
            assert etag
            assert "decide" in payload and "fills" not in payload
        # Dritter Request mit If-None-Match: 304, kein Body.
        request = urllib.request.Request(base + path, headers={"If-None-Match": etag})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request)
        assert error.value.code == 304
        assert error.value.headers.get("ETag") == etag
        assert error.value.read() == b""
        # Ohne If-None-Match bleibt es ein 200 mit identischem ETag
        # (Antwort-Cache, keine Neuberechnung).
        with urllib.request.urlopen(base + path) as response:
            assert response.status == 200
            assert response.headers.get("ETag") == etag
    finally:
        _stop_server(server, thread)


def test_overview_recomputes_when_data_version_changes(app_settings):
    # B7: ein neuer Collector-Poll (Heartbeat) ändert die Datenversion —
    # das alte ETag darf dann keine 304 mehr erzeugen.
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server, thread, base = _start_server(app_settings, data)
    try:
        path = "/api/v1/overview?fuel=e10&city=Frankfurt&station_id=" + UID
        # Warm-up (Store/Episode-Anlage) — dann stationärer Zustand.
        urllib.request.urlopen(base + path).read()
        with urllib.request.urlopen(base + path) as response:
            etag_old = response.headers.get("ETag")
        heartbeat = app_settings.runtime / "collector" / "heartbeat.json"
        heartbeat.parent.mkdir(parents=True)
        heartbeat.write_text(
            json.dumps(
                {
                    "timestamp": "2026-09-08T10:05:00+00:00",
                    "city": "Frankfurt",
                    "open_count": 1,
                    "total_count": 1,
                }
            )
        )
        request = urllib.request.Request(
            base + path, headers={"If-None-Match": etag_old}
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 200
            etag_new = response.headers.get("ETag")
            assert etag_new and etag_new != etag_old
    finally:
        _stop_server(server, thread)


def test_overview_cache_avoids_second_computation(app_settings):
    # B7: dasselbe ETag (Datenstand + Parameter) wird aus dem Antwort-Cache
    # bedient — decide & Co. laufen nur einmal.
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    params = {"fuel": "e10", "city": "Frankfurt", "station_id": UID}
    calls = []
    original_decide = data.decide

    # A21-B2.2: /overview reicht den gemeinsamen Lesezustand als ``read``
    # durch — der Zähler muss dieselbe Signatur annehmen.
    def counting_decide(p, read=None):
        calls.append(1)
        return original_decide(p, read=read)

    data.decide = counting_decide
    etag = data.read_etag("/api/v1/overview", params)
    assert etag
    first = data.overview(params, etag)
    second = data.overview(params, etag)
    assert first == second
    assert calls == [1]
    # Ohne ETag (Revalidierung unbrauchbar) bleibt jeder Call eine Rechnung;
    # der gemeinsame Lesezustand spart nur Ledger/Statistik, nicht decide.
    data.decide = counting_decide
    calls.clear()
    data.overview(params)
    data.overview(params)
    assert len(calls) == 2


def test_overview_etag_depends_on_params(app_settings):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    base_params = {"fuel": "e10", "city": "Frankfurt", "station_id": UID}
    etag = data.read_etag("/api/v1/overview", base_params)
    assert etag
    assert data.read_etag("/api/v1/overview", {**base_params, "liters": "55"}) != etag
    assert (
        data.read_etag("/api/v1/overview", {"fuel": "diesel", "city": "Frankfurt"})
        != etag
    )
    # If-None-Match-Parser: mehrere Tokens, Anführungszeichen und W- werden
    # verstanden — alles außer dem echten ETag verfehlt.
    assert _etag_matches(etag, etag)
    assert _etag_matches(f'W/"{etag}"', etag)
    assert _etag_matches(f'"{etag}"', etag)
    assert _etag_matches(f"abc, {etag}, def", etag)
    assert not _etag_matches("abc", etag)
    assert not _etag_matches(f"abc, {etag[: len(etag) - 1]}x", etag)


def test_health_prefers_nas_worker_archive_state_with_legacy_fallback(app_settings):
    worker_state = app_settings.runtime / "jobs" / "archive-sync" / "state.json"
    worker_state.parent.mkdir(parents=True)
    worker_state.write_text(
        json.dumps(
            {
                "archive_since": "2025-09-09",
                "requested_until": "2026-09-08",
                "status": "complete",
                "missing_files": 0,
                "last_complete_until": "2026-09-08",
            }
        )
    )
    live = LiveData(app_settings, query=lambda *_: [], clock=lambda: NOW)
    assert live.health()["archive"]["last_complete_until"] == "2026-09-08"
    worker_state.unlink()
    legacy = app_settings.archive / ".sync" / "state.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(
        json.dumps(
            {
                "archive_since": "2024-01-01",
                "requested_until": "2026-09-08",
                "status": "incomplete",
                "missing_files": 5,
                "last_complete_until": None,
            }
        )
    )
    assert live.health()["archive"]["missing_files"] == 5


# ---------------------------------------------------------------------------
# Archiv-Aufbereitung (app.history)
# ---------------------------------------------------------------------------


HEADER = "date,station_uuid,e10,e10change\n"
META = {UID: {"city": "Frankfurt", "name": "Station"}}


def test_archive_keeps_offsets_exact_events_and_removal_barriers(tmp_path):
    source = tmp_path / "prices.csv"
    source.write_text(
        HEADER
        + f"2026-10-25 02:03:07+02:00,{UID},1.7,1\n"
        + f"2026-10-25 02:03:07+01:00,{UID},1.8,1\n"
        + f"2026-10-25 03:05:00+01:00,{UID},1.8,0\n"
        + f"2026-10-25 03:07:00+01:00,{UID},0,2\n"
        + f"2026-10-25 04:02:00+01:00,{UID},1.6,3\n"
    )
    output = tmp_path / "normalized.csv.gz"
    stats = convert_day(source, output, META, ("e10",))
    with open_csv(output) as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 4  # flag 0 is not an additional price observation
    assert rows[0]["timestamp"] == "2026-10-25T00:03:07+00:00"
    assert rows[1]["timestamp"] == "2026-10-25T01:03:07+00:00"
    assert rows[0]["status"] == ""  # do not invent opening status
    assert rows[2]["status"] == "no prices" and rows[2]["price"] == ""
    assert rows[3]["price"] == "1.6"
    assert stats["barriers"] == 1


def test_naive_times_and_invalid_changed_prices_are_not_silently_reconstructed(
    tmp_path,
):
    source = tmp_path / "prices.csv"
    source.write_text(
        HEADER
        + f"2026-09-01 06:03:00,{UID},1.7,1\n"
        + f"2026-09-01 06:04:00+02:00,{UID},NaN,1\n"
        + f"2026-09-01 06:05:00+02:00,{UID},1.7,unknown\n"
    )
    output = tmp_path / "normalized.csv.gz"
    stats = convert_day(source, output, META, ("e10",))
    assert stats == {
        "events": 2,
        "barriers": 2,
        "invalid_timestamps": 1,
        "invalid_flags": 1,
    }
    with open_csv(output) as file:
        assert all(row["price"] == "" for row in csv.DictReader(file))


def test_archive_cache_skips_unchanged_raw_days_and_invalidates_on_selection(
    tmp_path, monkeypatch
):
    import app.history as history

    raw = tmp_path / "archive/prices/2026/09/2026-09-01-prices.csv.gz"
    raw.parent.mkdir(parents=True)
    with gzip.open(raw, "wt") as file:
        file.write(HEADER + f"2026-09-01 06:03:00+02:00,{UID},1.7,1\n")
    original = raw.read_bytes()
    metas = {("Frankfurt", UID): META[UID]}
    start, stop = dt.date(2026, 9, 1), dt.date(2026, 9, 3)
    cache = tmp_path / "cache"
    paths, quality = prepare_archive(
        tmp_path / "archive", metas, ("e10",), start, stop, cache
    )
    assert len(paths) == 1 and quality["missing_days"] == 1
    real = history.convert_day
    monkeypatch.setattr(
        history,
        "convert_day",
        lambda *a: (_ for _ in ()).throw(AssertionError("cached day reprocessed")),
    )
    assert (
        prepare_archive(tmp_path / "archive", metas, ("e10",), start, stop, cache)[0]
        == paths
    )
    monkeypatch.setattr(history, "convert_day", real)
    moved = {("Gütersloh", UID): {"city": "Gütersloh", "name": "Station"}}
    new_paths, _ = prepare_archive(
        tmp_path / "archive", moved, ("e10",), start, stop, cache
    )
    assert new_paths != paths
    assert raw.read_bytes() == original


def test_hashed_assets_are_immutable_cacheable(app_settings):
    """Content-hashierte Vite-Assets dürfen cachen — no-store nur fürs Übrige.

    Regression: ``Cache-Control: no-store`` auf ALLEN Antworten (auch auf die
    content-hashierten Assets) verhinderte Asset-Caching und stand dem
    Lighthouse-Ziel aus §13 M4 im Weg (Prüfstand §3.8).
    """
    assets = app_settings.static / "assets"
    assets.mkdir()
    (assets / "index-abc123.js").write_text("console.log('hi')")
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(app_settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/assets/index-abc123.js") as response:
            assert response.headers["Cache-Control"] == (
                "public, max-age=31536000, immutable"
            )
        with urllib.request.urlopen(base + "/") as response:
            assert response.headers["Cache-Control"] == "no-store"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_501_is_json_not_html(app_settings):
    """Unbekannte Schreib-Endpunkte liefern JSON mit error_code statt HTML.

    Vorher antwortete ``send_error(501)`` mit HTML — das widersprach der
    eigenen Regel „Alle Endpunkte liefern error_code" (Prüfstand §1.5).
    """
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(app_settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            req = urllib.request.Request(
                base + "/api/v1/restart", data=b"{}", method=method
            )
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(req)
            assert error.value.code == 501
            assert error.value.headers["Content-Type"].startswith("application/json")
            assert json.loads(error.value.read()) == {"error_code": "not_implemented"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _serve_live(settings):
    data = LiveData(settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server = make_server(settings, "127.0.0.1", 0, data)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def test_json_answers_are_gzipped_when_accepted(app_settings):
    """B7: große JSON-Antworten kommen gezippt, kleine unkomprimiert.

    Der LAN-Link zur Werkstatt transportiert sonst bei jedem Poll dieselben
    Kilobyte. Entscheidend: ``Vary: Accept-Encoding`` (Cache-Trennzeichen)
    und ein korrektes ``Content-Length`` des gepackten Körpers.
    """
    server, thread, base = _serve_live(app_settings)
    try:
        url = base + "/api/v1/stations?city=Frankfurt&fuel=e10"
        plain_req = urllib.request.Request(url)
        with urllib.request.urlopen(plain_req) as response:
            plain = response.read()
            assert "Content-Encoding" not in response.headers
            assert response.headers.get("Vary") == "Accept-Encoding"
        gz_req = urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(gz_req) as response:
            body = response.read()
            if len(plain) >= 512:
                assert response.headers["Content-Encoding"] == "gzip"
                assert gzip.decompress(body) == plain
                assert response.headers["Content-Length"] == str(len(body))
            else:
                # Unterhalb des Schwellwerts bleibt die Antwort unkomprimiert.
                assert "Content-Encoding" not in response.headers
                assert body == plain
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_semi_static_endpoints_are_short_term_cacheable(app_settings):
    """B7: heatmap/last_forecasts ändern sich nur mit dem Modelllauf.

    15 min ``max-age`` (unter dem kleinsten Job-Intervall); Fehler und alles
    Live-Pollbare bleiben ``no-store`` — sonst würde ein 503 oder ein alter
    Preisstand 15 Minuten festkleben.
    """
    server, thread, base = _serve_live(app_settings)
    try:
        with urllib.request.urlopen(base + "/api/v1/last_forecasts") as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "public, max-age=900"
        with urllib.request.urlopen(
            base + "/api/v1/heatmap?city=Frankfurt&fuel=e10&kind=level&weeks=6"
        ) as response:
            assert response.headers["Cache-Control"] == "public, max-age=900"
        # Fehlerantwort derselben Route: no-store, nicht cachebar.
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(base + "/api/v1/heatmap?fuel=e10&kind=level&weeks=6")
        assert error.value.code == 400
        assert error.value.headers["Cache-Control"] == "no-store"
        with urllib.request.urlopen(base + "/api/v1/health") as response:
            assert response.headers["Cache-Control"] == "no-store"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_forecast_exposes_only_a_valid_active_b2_calibration(app_settings):
    """B2: API trennt aktive Kurve, nächsten Kandidaten und M7-Freigabe."""
    spec = {
        "schema_version": 1,
        "method": "isotonic_pit_quantile_recalibration",
        "status": "accepted",
        "n_pit": 240,
        "levels": [0.0, 0.5, 1.0],
        "cdf": [0.0, 0.5, 1.0],
    }
    envelope = {
        "schema_version": 1,
        "method": "isotonic_pit_quantile_recalibration",
        "status": "active",
        "enabled": True,
        "by_horizon": {"24h": spec},
    }
    path = app_settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "forecasts": [
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "E10",
                        "origin": NOW.isoformat(),
                        "points": [],
                        # Das Flag allein genügt nie; nur die valide Hülle.
                        "calibrated": False,
                        "calibration": envelope,
                        "calibration_candidate": {"24h": {"status": "accepted"}},
                    }
                ]
            }
        )
    )
    live = LiveData(app_settings, clock=lambda: NOW)
    forecast = live.forecast(UID, "Frankfurt", "e10")
    assert forecast["calibrated"] is True
    assert forecast["calibration"] == envelope
    assert forecast["calibration_candidate"]["24h"]["status"] == "accepted"
    # Technische Pfadkalibrierung entriegelt niemals das Ledger-Produktgate.
    assert forecast["decision_ready"] is False
    assert live.last_forecasts()["calibrated"] is True


def test_series_day_and_heatmap_preserve_distinct_influx_prices(app_settings):
    later = NOW + dt.timedelta(hours=2)
    rows = [
        {
            **raw(value="1.729", age=15),
            "_time": (later - dt.timedelta(minutes=15)).isoformat(),
        },
        {
            **raw(value="1.869", age=10),
            "_time": (later - dt.timedelta(minutes=10)).isoformat(),
        },
        {
            **raw(value="1.799", age=5),
            "_time": (later - dt.timedelta(minutes=5)).isoformat(),
        },
    ]
    live = LiveData(app_settings, query=lambda *_: rows, clock=lambda: later)

    history = live.series(UID, "Frankfurt", "e10", 24)
    assert [point["price"] for point in history["points"]] == [1.729, 1.869, 1.799]

    day = live.day_with_band(UID, "Frankfurt", "e10")
    assert [point["price"] for point in day["points"]] == [1.729, 1.869, 1.799]

    heat = live.heatmap("Frankfurt", "e10", "level", weeks=1)
    assert heat["error_code"] is None
    assert heat["points"] == 3
    # The test clock is two hours later, so these observations are after
    # the noon-law floor and fall in the 13:00 Berlin cell.
    assert heat["matrix"][1][13] == 1.799


def test_series_and_forecast_fall_back_to_polling_reference_when_station_or_city_omitted(
    app_settings,
):
    data = LiveData(app_settings, query=lambda *_: [raw()], clock=lambda: NOW)
    server, thread, base = _start_server(app_settings, data)
    try:
        # /api/v1/series und /api/series ohne city / ohne station_id fallen sauber
        # auf die Referenzstation aus polling.json zurück.
        for url in (
            f"{base}/api/v1/series?hours=168&fuel=e10",
            f"{base}/api/series?hours=72&fuel=e10&station_id={UID}",
            f"{base}/api/v1/forecast?fuel=e10",
            f"{base}/api/forecast?fuel=e10&station_id={UID}",
        ):
            with urllib.request.urlopen(url) as response:
                assert response.status == 200
                payload = json.load(response)
                assert "points" in payload

        # Explizit unbekannte Station bleibt weiterhin 404 unknown_station.
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(
                f"{base}/api/v1/series?station_id=does-not-exist&hours=72"
            )
        assert err.value.code == 404

        # /api/v1/decide liefert primary.station.city explizit mit.
        with urllib.request.urlopen(
            f"{base}/api/v1/decide?fuel=e10&city=Frankfurt"
        ) as resp:
            decide = json.load(resp)
            assert decide["primary"]["station"]["city"] == "Frankfurt"
    finally:
        _stop_server(server, thread)


# ---------------------------------------------------------------------------
# P0: IST-Preise in Charts — eine schlechte Zeile kostet nicht die Kurve
# ---------------------------------------------------------------------------


def _priced(stamp, price, uid=UID, city="Frankfurt"):
    return {
        "_time": stamp.isoformat(),
        "city": city,
        "station_id": uid,
        "station": "Station",
        "status": "open",
        "e10": f"{price:.3f}",
    }


def test_series_keeps_valid_prices_when_a_single_row_is_foreign_or_out_of_window(
    app_settings,
):
    """P0: Fremde Station / Uhrenversatz verwirft **eine** Zeile, nicht alles.

    Vorher kippte jede solche Zeile den ganzen Read in
    ``influx_read_failed``; im Chart fehlte dann der komplette Ist-Preis,
    obwohl dutzende gültige Messungen vorlagen (Symptom „IST-Preis nicht
    angezeigt“ bei korrekter Datenlage). Jetzt bleibt die Kurve stehen, die
    verworfene Zeile wird gezählt.
    """
    rows = [
        _priced(NOW - dt.timedelta(hours=3), 1.641),
        _priced(NOW - dt.timedelta(hours=2), 1.659),
        # Fremde Station im Ergebnis derselben Query.
        _priced(NOW - dt.timedelta(hours=1), 1.812, uid=OTHER),
        # Meldung drei Minuten in der Zukunft (Uhrenversatz Collector/NAS).
        _priced(NOW + dt.timedelta(minutes=3), 1.700),
        _priced(NOW - dt.timedelta(minutes=5), 1.669),
    ]
    live = LiveData(app_settings, query=lambda *_: rows, clock=lambda: NOW)
    result = live.series(UID, "Frankfurt", "e10", 24)

    assert result["error_code"] is None
    assert [point["price"] for point in result["points"]] == [1.641, 1.659, 1.669]
    assert result["n_points"] == 3
    assert result["skipped_points"] == {
        "foreign_station": 1,
        "out_of_window": 1,
        "unreadable": 0,
    }
    # Die Station der Antwort ist die angefragte — nicht die erste des Sets.
    assert live.series(UID, "Frankfurt", "e10", 24)["points"][0]["price"] == 1.641


def test_series_reports_read_failure_only_when_no_row_is_usable(app_settings):
    """Alle Zeilen fremd/unlesbar bleibt ein Lesefehler — kein leerer Bestand."""
    live = LiveData(
        app_settings,
        query=lambda *_: [
            _priced(NOW - dt.timedelta(hours=1), 1.812, uid=OTHER),
            {"_time": "kaputt", "station_id": UID, "status": "open", "e10": "1.7"},
        ],
        clock=lambda: NOW,
    )
    result = live.series(UID, "Frankfurt", "e10", 24)
    assert result["error_code"] == "influx_read_failed"
    assert result["points"] == []
    assert result["skipped_points"]["foreign_station"] == 1
    assert result["skipped_points"]["unreadable"] == 1


def test_series_and_day_curve_name_the_station_they_really_show(app_settings):
    """P0: Kurve und Identität gehören zusammen — gleiche Station wie die Punkte.

    Ohne ``station_id`` im Request löst der Server selbst auf. Diese Auflösung
    wird jetzt als Feld mitgeliefert (Einzelpfad und ``/overview.day``), damit
    die Oberfläche den Ist-Verlauf an die angezeigte Station binden kann,
    statt ihn still unter dem Namen einer anderen zu zeichnen.
    """
    rows = [_priced(NOW - dt.timedelta(hours=2), 1.659)]
    live = LiveData(app_settings, query=lambda *_: rows, clock=lambda: NOW)

    resolved = live.series("", "Frankfurt", "e10", 24)
    assert resolved["station_id"] == UID and resolved["city"] == "Frankfurt"
    assert live.resolve_series_identity("", "Frankfurt") == {
        "station_id": UID,
        "city": "Frankfurt",
    }

    day = live.day_with_band("", "Frankfurt", "e10")
    assert day["station_id"] == UID and day["city"] == "Frankfurt"
    assert [point["price"] for point in day["points"]] == [1.659]


def test_series_identity_is_not_invented_without_metadata(app_settings):
    """Ohne Polling-Set gibt es keine erfundene Identität — nur ``None``."""
    live = LiveData(app_settings, query=lambda *_: [], clock=lambda: NOW)
    app_settings.polling.unlink()
    metadata(app_settings)  # Memo neu aufbauen (Datei ist weg)
    metadata(app_settings)
    assert live.resolve_series_identity("", "Frankfurt") is None
