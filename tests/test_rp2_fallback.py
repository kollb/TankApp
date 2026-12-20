"""Tests für die RP2 Fallback-GUI + NAS-Proxy (rp2/fallback_gui.py).

Deckt ab:
  * Stationen-Metadaten aus polling.json (Namen statt UUIDs)
  * Live-Preise aus dem JSONL-Ringpuffer (neueste Zeile je Station, echtes Alter)
  * Verlauf der letzten 24 Stunden je Station (`read_series` + `/api/v1/series`)
  * Snapshot-TTL-Cache (ein Puffer-Read je GUI-Zyklus statt vier)
  * F1/F2/F3-Entscheidung aus echten Quantil-Prognosen (q025/q975-Logik)
  * Proxy-Verhalten: NAS online -> transparente Weiterleitung,
    NAS offline -> Fallback-GUI, ?fallback=1 erzwingt Fallback
"""

import datetime as dt
import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

RP2_PATH = Path(__file__).resolve().parents[1] / "rp2" / "fallback_gui.py"

UID_A = "11111111-2222-3333-4444-555555555555"
UID_B = "6a7fe9a1-e30d-422e-a6a9-00bea6621c6f"
UID_C = "99999999-8888-7777-6666-555555555555"


def load_rp2_module():
    spec = importlib.util.spec_from_file_location("tankapp_rp2_fallback", RP2_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


rp2 = load_rp2_module()

UTC = dt.timezone.utc

# Test-Ersatz fuer das deployte React-Bundle (web/rp2, gebaut nach rp2/dist).
TEST_BUNDLE_HTML = "<!doctype html><title>test bundle</title>"


def now_iso(minutes_ago: float = 0.0) -> str:
    return (dt.datetime.now(UTC) - dt.timedelta(minutes=minutes_ago)).isoformat()


def write_poll_file(poll_dir: Path, lines: list[dict], day_offset: int = 0) -> Path:
    poll_dir.mkdir(parents=True, exist_ok=True)
    day = (dt.datetime.now() - dt.timedelta(days=day_offset)).strftime("%Y-%m-%d")
    path = poll_dir / f"{day}.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


POLLING_JSON = {
    "sets": {
        "Gütersloh": {
            "label": "Gütersloh",
            "batch": [UID_A],
            "stations": [
                {
                    "uuid": UID_A,
                    "name": "Station Alpha",
                    "brand": "Aral",
                    "lat": 51.9,
                    "lon": 8.36,
                    "group": "Nähe",
                    "dist_km": 2.1,
                    "drive_min": 7.0,
                    "maps": "https://maps.example/alpha",
                }
            ],
        },
        "Frankfurt": {
            "label": "Frankfurt",
            "batch": [UID_B, UID_C],
            "stations": [
                {
                    "uuid": UID_B,
                    "name": "Station Beta",
                    "brand": "Esso",
                    "lat": 50.11,
                    "lon": 8.68,
                    "group": "Nähe",
                    "dist_km": 4.2,
                    "drive_min": 11.0,
                },
                {
                    "uuid": UID_C,
                    "name": "Station Gamma",
                    "brand": "Jet",
                    "lat": 50.10,
                    "lon": 8.70,
                    "group": "Umweg",
                    "dist_km": 9.9,
                    "drive_min": 20.0,
                },
            ],
        },
    }
}


def write_polling_json(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(POLLING_JSON, ensure_ascii=False), encoding="utf-8")
    return path


def forecast_points(base: float, origin: dt.datetime, hours: int = 26) -> list[dict]:
    """Stündliche Punkte: q025 < q10 < q50 < q90 < q975, danach leichter Dip."""
    out = []
    for h in range(hours):
        ts = origin + dt.timedelta(hours=h)
        dip = 0.0 if h < 14 else min(0.03, (h - 14) * 0.004)
        out.append(
            {
                "timestamp": ts.isoformat(),
                "q025": round(base - 0.02 - dip, 3),
                "q10": round(base - 0.01 - dip, 3),
                "q50": round(base - dip, 3),
                "q90": round(base + 0.01 - dip, 3),
                "q975": round(base + 0.02 - dip, 3),
            }
        )
    return out


def write_forecast_cache(
    cache_dir: Path, entries: list[dict], age_hours: float = 1.0
) -> Path:
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / "last_forecasts.json"
    payload = {
        "generated_at": (
            dt.datetime.now(UTC) - dt.timedelta(hours=age_hours)
        ).isoformat(),
        "_cached_at": dt.datetime.now(UTC).isoformat(),
        "count": len(entries),
        "forecasts": entries,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def make_ctx(
    tmp_path,
    *,
    nas_base=None,
    poll_lines=None,
    poll_day_offset=0,
    with_meta=True,
    with_forecast=True,
    ttl_offline=0.2,
    ttl_online=0.2,
):
    poll_dir = tmp_path / "poll"
    cache_dir = tmp_path / "cache"
    meta_path = tmp_path / "polling.json"
    template_dir = tmp_path / "templates"
    template_dir.mkdir(parents=True, exist_ok=True)
    (template_dir / "index.html").write_text(TEST_BUNDLE_HTML, encoding="utf-8")
    if poll_lines is not None:
        write_poll_file(poll_dir, poll_lines, day_offset=poll_day_offset)
    meta_candidates = [meta_path] if with_meta else [tmp_path / "missing.json"]
    if with_meta:
        write_polling_json(meta_path)
    if with_forecast:
        origin = dt.datetime.now(UTC) - dt.timedelta(hours=1)
        write_forecast_cache(
            cache_dir,
            [
                {
                    "station_id": UID_A,
                    "city": "Gütersloh",
                    "fuel": "E10",
                    "origin": origin.isoformat(),
                    "points": forecast_points(1.71, origin),
                },
                {
                    "station_id": UID_B,
                    "city": "Frankfurt",
                    "fuel": "E10",
                    "origin": origin.isoformat(),
                    "points": forecast_points(1.76, origin),
                },
            ],
        )
    nas_state = (
        rp2.NasState(
            nas_base, ttl_online=ttl_online, ttl_offline=ttl_offline, timeout=1.0
        )
        if nas_base
        else rp2.NasState(None, ttl_online=ttl_online, ttl_offline=ttl_offline)
    )
    return rp2.Context(
        poll_dir=poll_dir,
        cache_file=cache_dir / "last_forecasts.json",
        meta_candidates=meta_candidates,
        template_dir=template_dir,
        nas_base=nas_base,
        nas_health=f"{nas_base}/api/v1/health" if nas_base else None,
        nas_state=nas_state,
    )


def default_poll_lines():
    return [
        {
            "fetched_at": now_iso(12),
            "source": "test",
            "city": "Gütersloh",
            "prices": {
                UID_A: {"status": "open", "e10": 1.699, "e5": 1.819, "diesel": 1.489},
                UID_B: {"status": "open", "e10": 1.749, "diesel": 1.539},
            },
        },
        {
            "fetched_at": now_iso(3),
            "source": "test",
            "city": "Frankfurt",
            "prices": {
                UID_B: {"status": "open", "e10": 1.739, "diesel": 1.529},
                UID_C: {"status": "closed"},
            },
        },
    ]


def get_json(base: str, path: str):
    with urllib.request.urlopen(base + path, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# Metadaten + Puffer
# ---------------------------------------------------------------------------


def test_meta_loads_names_from_polling_json(tmp_path):
    meta_path = write_polling_json(tmp_path / "p.json")
    meta = rp2.StationMeta([meta_path])
    loaded = meta.load()
    assert loaded[UID_A]["name"] == "Station Alpha"
    assert loaded[UID_A]["brand"] == "Aral"
    assert loaded[UID_A]["maps"] == "https://maps.example/alpha"
    assert loaded[UID_B]["city"] == "Frankfurt"


def test_meta_preserves_city_key_for_short_filters(tmp_path):
    payload = {
        "sets": {
            "GT": {"label": "Gütersloh", "stations": [{"uuid": UID_A, "name": "A"}]},
            "FRA": {"label": "Frankfurt", "stations": [{"uuid": UID_B, "name": "B"}]},
        }
    }
    meta_path = tmp_path / "p.json"
    meta_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    loaded = rp2.StationMeta([meta_path]).load()
    assert loaded[UID_A]["city_key"] == "GT"
    assert loaded[UID_A]["city_label"] == "Gütersloh"
    assert loaded[UID_B]["city_key"] == "FRA"
    assert loaded[UID_B]["city_label"] == "Frankfurt"


def test_meta_missing_falls_back_to_uuid_and_reports_error(tmp_path):
    ctx = make_ctx(
        tmp_path, with_meta=False, poll_lines=default_poll_lines(), with_forecast=False
    )
    snap = ctx.snapshot()
    names = {s["station_id"]: s["name"] for s in snap["stations"]}
    assert names[UID_A] == UID_A  # UUID statt Name
    assert ctx.meta.error


def test_snapshots_use_latest_line_per_station(tmp_path):
    ctx = make_ctx(tmp_path, poll_lines=default_poll_lines(), with_forecast=False)
    snap = ctx.snapshot()
    by_id = {s["station_id"]: s for s in snap["stations"]}
    assert set(by_id) == {UID_A, UID_B, UID_C}
    # UID_B in beiden Zeilen -> neuere Zeile (1.739) gewinnt, nicht die alte
    assert by_id[UID_B]["e10"] == 1.739
    assert by_id[UID_A]["e10"] == 1.699
    assert by_id[UID_C]["status"] == "closed"
    # echtes Datenalter, keine hartcodierten Werte
    assert by_id[UID_A]["age_minutes"] >= 11
    assert by_id[UID_B]["age_minutes"] < 5
    assert by_id[UID_B]["fresh"] is True


def test_snapshots_fall_back_to_yesterday_at_night(tmp_path):
    # Heutige Datei fehlt -> vorgestrige? Nein: gestern wird genommen.
    ctx = make_ctx(
        tmp_path,
        poll_lines=default_poll_lines(),
        poll_day_offset=1,
        with_forecast=False,
    )
    snap = ctx.snapshot()
    assert len(snap["stations"]) == 3


# ---------------------------------------------------------------------------
# Prognose-Zusammenfassung + Entscheidung
# ---------------------------------------------------------------------------


def test_symmetric_quantiles_do_not_claim_expected_saving():
    now = dt.datetime.now(UTC)
    point = {
        "q025": 1.60,
        "q50": 1.70,
        "q975": 1.80,
        "timestamp": (now + dt.timedelta(hours=1)).isoformat(),
    }
    # The removed uniform heuristic gave E[max(1.70-X,0)] = .025/L,
    # i.e. EUR 1 per 40 L, despite E[1.70-X] = 0. No such statistic remains.
    summary = rp2.summarize_forecast([point], now, 1.70)
    assert summary["timeline"][0]["q50"] == 1.70
    assert not {"best", "windows", "price_score", "expected_saving"} & summary.keys()
    assert "expected_saving" not in json.dumps(summary)


def test_summarize_forecast_ignores_past_points():
    now = dt.datetime.now(UTC)
    origin = now - dt.timedelta(hours=3)
    points = forecast_points(1.70, origin)  # 3 Punkte in der Vergangenheit
    summary = rp2.summarize_forecast(points, now, 1.70)
    assert summary is not None
    assert summary["timeline"][0]["at"] >= now.replace(microsecond=0).isoformat()[:16]
    # Fenster: Dip kommt ab h=14 (also jetzt+11 h)
    assert summary["timeline"][0]["time"]


def test_summarize_forecast_none_when_only_past():
    now = dt.datetime.now(UTC)
    origin = now - dt.timedelta(hours=30)
    summary = rp2.summarize_forecast(forecast_points(1.70, origin, hours=26), now, 1.7)
    assert summary is None


# ---------------------------------------------------------------------------
# Server: Fallback-Modus
# ---------------------------------------------------------------------------


def start_fallback_server(tmp_path, **kwargs):
    ctx = make_ctx(tmp_path, **kwargs)
    server = rp2.make_server(ctx, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, ctx


def test_fallback_api_endpoints(tmp_path):
    server, _ = start_fallback_server(tmp_path, poll_lines=default_poll_lines())
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        health = get_json(base, "/api/v1/health")
        assert health["status"] == "fallback"
        assert health["prices"]["available"] is True
        assert health["prices"]["stations"] == 3
        assert health["prices"]["stations_with_name"] == 3
        assert health["forecasts"]["available"] is True
        assert health["nas"]["configured"] is False
        assert health["city_options"] == [
            {"value": "Frankfurt", "label": "Frankfurt"},
            {"value": "Gütersloh", "label": "Gütersloh"},
        ]

        stations = get_json(base, "/api/v1/stations?fuel=e10")
        names = [s["name"] for s in stations["stations"]]
        assert "Station Alpha" in names and "Station Beta" in names
        # keine UUID als Name mehr
        assert UID_A not in names
        # sortiert nach Preis; Alpha (1.699) zuerst
        assert stations["stations"][0]["station_id"] == UID_A
        # Gamma geschlossen -> nach hinten, Preis null
        gamma = [s for s in stations["stations"] if s["station_id"] == UID_C][0]
        assert gamma["price"] is None
        assert stations["stations"][-1]["station_id"] == UID_C

        decide = get_json(base, "/api/v1/decide?fuel=e10&liters=40")
        assert decide["available"] is True
        assert decide["f2"]["station"]["name"] == "Station Alpha"
        assert decide["f2"]["price"] == 1.699
        assert decide["f1"]["available"] is False
        assert decide["f1"]["recommendation"] == "no_advice"
        assert decide["action"] == "no_advice"
        assert decide["decision_ready"] is False
        assert decide["windows"] == []
        assert "expected_saving" not in json.dumps(decide)
    finally:
        server.shutdown()
        server.server_close()


def test_fallback_index_served_and_forced(tmp_path):
    server, _ = start_fallback_server(tmp_path, poll_lines=default_poll_lines())
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            body = resp.read().decode("utf-8")
        assert TEST_BUNDLE_HTML in body
    finally:
        server.shutdown()
        server.server_close()


def test_city_filter_accepts_short_polling_keys(tmp_path):
    poll_dir = tmp_path / "poll"
    cache_dir = tmp_path / "cache"
    meta_path = tmp_path / "polling.json"
    template_dir = tmp_path / "templates"
    template_dir.mkdir(parents=True, exist_ok=True)
    (template_dir / "index.html").write_text(TEST_BUNDLE_HTML, encoding="utf-8")
    meta_path.write_text(
        json.dumps(
            {
                "sets": {
                    "GT": {
                        "label": "Gütersloh",
                        "stations": [{"uuid": UID_A, "name": "GT A"}],
                    },
                    "FRA": {
                        "label": "Frankfurt",
                        "stations": [{"uuid": UID_B, "name": "FRA B"}],
                    },
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    write_poll_file(
        poll_dir,
        [
            {
                "fetched_at": now_iso(1),
                "city": "Gütersloh",
                "prices": {UID_A: {"status": "open", "e10": 1.699}},
            },
            {
                "fetched_at": now_iso(1),
                "city": "Frankfurt",
                "prices": {UID_B: {"status": "open", "e10": 1.759}},
            },
        ],
    )
    ctx = rp2.Context(
        poll_dir=poll_dir,
        cache_file=cache_dir / "last_forecasts.json",
        meta_candidates=[meta_path],
        template_dir=template_dir,
        nas_state=rp2.NasState(None),
    )
    server = rp2.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        health = get_json(base, "/api/v1/health")
        assert health["cities"] == ["FRA", "GT"]
        assert health["city_options"] == [
            {"value": "FRA", "label": "Frankfurt"},
            {"value": "GT", "label": "Gütersloh"},
        ]
        gt = get_json(base, "/api/v1/stations?fuel=e10&city=GT")
        assert [row["station_id"] for row in gt["stations"]] == [UID_A]
        fra = get_json(base, "/api/v1/decide?fuel=e10&city=FRA&liters=40")
        assert fra["f2"]["station"]["station_id"] == UID_B
        # Der ausgeschriebene Name bleibt aus Kompatibilität ebenfalls gültig.
        assert (
            get_json(base, "/api/v1/stations?fuel=e10&city=Frankfurt")["fresh_prices"]
            == 1
        )
    finally:
        server.shutdown()
        server.server_close()


def test_decide_without_open_prices_503(tmp_path):
    lines = [
        {"fetched_at": now_iso(1), "city": "X", "prices": {UID_A: {"status": "closed"}}}
    ]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            get_json(base, "/api/v1/decide?fuel=e10")
        assert exc.value.code == 503
    finally:
        server.shutdown()
        server.server_close()


def test_forecasts_endpoint_503_without_cache(tmp_path):
    server, _ = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), with_forecast=False
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            get_json(base, "/api/v1/forecasts?fuel=e10")
        assert exc.value.code == 503
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Tagesverlauf (`read_series` + /api/v1/series) + Snapshot-TTL-Cache
# ---------------------------------------------------------------------------

LOCAL_TZ = rp2.local_tz()


def local_iso(day: dt.date, hour: int, minute: int = 5) -> str:
    """UTC-Zeitstempel für eine Ortszeit-Stunde (der Collector schreibt UTC)."""
    return (
        dt.datetime.combine(day, dt.time(hour % 24, minute), tzinfo=LOCAL_TZ)
        .astimezone(UTC)
        .isoformat()
    )


def poll_line(
    day: dt.date, hour: int, minute: int, rec: dict, uid: str = UID_A
) -> dict:
    return {
        "fetched_at": local_iso(day, hour, minute),
        "source": "test",
        "city": "Gütersloh",
        "prices": {uid: rec},
    }


def write_day_file(poll_dir: Path, day: dt.date, lines: list[dict]) -> Path:
    """Tag-Datei mit frei wählbarem Datum (gestern, heute, morgen)."""
    poll_dir.mkdir(parents=True, exist_ok=True)
    path = poll_dir / f"{day.strftime('%Y-%m-%d')}.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def fixed_now() -> dt.datetime:
    """Deterministischer Prüfzeitpunkt: 17.03.2026, 14:37 Ortszeit.

    Bewusst kein Zeitumstellungsdatum — die Fenster-Tests laufen unabhängig
    von der tatsächlichen Uhrzeit der Suite.
    """
    return dt.datetime(2026, 3, 17, 14, 37, tzinfo=LOCAL_TZ)


def window_history(poll_dir: Path) -> dict:
    """Fenster-Fixture zu ``fixed_now()``: Das rollende Fenster beginnt am
    16.03.14:00 und endet in der laufenden Stunde 17.03.14:00.

    Enthalten: gestern Nachmittag/Abend, die Nachtstunde 03:15, der Morgen
    und der Mittag. Ausgeschlossen bleiben gestern 09:00 (vor dem Fenster),
    heute 18:20 (spätere Stunde als „jetzt“) und eine Folgetags-Datei.
    """
    today = dt.date(2026, 3, 17)
    yesterday = today - dt.timedelta(days=1)
    tomorrow = today + dt.timedelta(days=1)
    write_day_file(
        poll_dir,
        yesterday,
        [
            poll_line(yesterday, 9, 0, {"status": "open", "e10": 1.999}),
            poll_line(yesterday, 15, 10, {"status": "open", "e10": 1.699}),
            poll_line(yesterday, 20, 0, {"status": "open", "e10": 1.680}),
        ],
    )
    write_day_file(
        poll_dir,
        today,
        [
            poll_line(today, 3, 15, {"status": "open", "e10": 1.655}),
            poll_line(today, 7, 5, {"status": "open", "e10": 1.700}),
            poll_line(today, 7, 55, {"status": "open", "e10": 1.690}),
            poll_line(today, 8, 30, {"status": "closed"}),
            poll_line(today, 12, 10, {"status": "open", "e5": 1.800}),
            poll_line(today, 18, 20, {"status": "open", "e10": 1.684}),
        ],
    )
    # Folgetags-Datei: außerhalb des Fensters — sie wird nicht gelesen.
    write_day_file(
        poll_dir,
        tomorrow,
        [poll_line(tomorrow, 0, 15, {"status": "open", "e10": 1.111})],
    )
    return {"today": today, "yesterday": yesterday}


def recent_line(minutes_ago: float, rec: dict, uid: str = UID_A) -> dict:
    """Poll-Zeile vor ``minutes_ago`` Minuten — für Endpunkte-Tests, die zur
    Laufzeit der Suite im Fenster liegen müssen (egal wann sie laufen)."""
    stamp = dt.datetime.now(LOCAL_TZ) - dt.timedelta(minutes=minutes_ago)
    return poll_line(stamp.date(), stamp.hour, stamp.minute, rec, uid)


def test_read_series_rolls_the_last_24_hours(tmp_path):
    """25 Ortszeit-Stunden von vor 24 h bis jetzt, inkl. 00–06 Uhr; Meldungen
    vor dem Fenster oder in einer späteren Stunde bleiben draußen."""
    poll_dir = tmp_path / "poll"
    window_history(poll_dir)
    out = rp2.read_series(poll_dir, UID_A, "e10", now=fixed_now())
    assert out["station_id"] == UID_A
    assert out["fuel"] == "e10"
    assert out["day"] == "2026-03-17"
    assert out["window"]["from"].startswith("2026-03-16T14:00")
    assert out["window"]["to"].startswith("2026-03-17T14:37")
    assert len(out["hours"]) == 25
    cells = [(h["date"], h["hour"]) for h in out["hours"]]
    assert cells[0] == ("2026-03-16", "14")
    assert cells[10] == ("2026-03-17", "00")  # Mitternacht beginnt den heutigen Tag
    assert cells[-1] == ("2026-03-17", "14")  # laufende Stunde
    by_cell = dict(zip(cells, out["hours"]))
    assert by_cell[("2026-03-16", "15")]["value"] == 1.699
    assert by_cell[("2026-03-16", "20")]["value"] == 1.680
    assert ("2026-03-16", "09") not in by_cell  # vor dem Fenster: keine Zelle
    assert ("2026-03-17", "18") not in by_cell  # spätere Stunde als jetzt
    assert by_cell[("2026-03-17", "03")]["value"] == 1.655  # Nachtstunde sichtbar
    assert by_cell[("2026-03-17", "07")]["value"] == 1.690  # letzte Meldung gewinnt
    assert by_cell[("2026-03-17", "07")]["at"] == local_iso(dt.date(2026, 3, 17), 7, 55)
    assert by_cell[("2026-03-17", "08")]["value"] is None  # geschlossen -> Lücke
    assert by_cell[("2026-03-17", "12")]["value"] is None  # nur E5 gemeldet
    assert by_cell[("2026-03-17", "14")]["value"] is None  # laufende Stunde leer
    # Lücken tragen weder Zahl noch Zeitstempel (nichts wird erfunden).
    assert by_cell[("2026-03-17", "08")] == {
        "hour": "08",
        "date": "2026-03-17",
        "start": dt.datetime(2026, 3, 17, 8, tzinfo=LOCAL_TZ).isoformat(),
        "value": None,
        "at": None,
    }
    # Extrema über das ganze Fenster; „letzte Meldung“ mit ehrlichem Alter.
    assert out["day_min"]["value"] == 1.655
    assert out["day_min"]["at"] == "03:15"
    assert out["day_max"]["value"] == 1.700
    assert out["day_max"]["at"] == "07:05"
    assert out["last_reported_price"]["value"] == 1.690
    assert out["last_reported_price"]["at"] == "07:55"
    assert out["last_reported_price"]["age_minutes"] == 402.0


def test_read_series_at_night_keeps_the_previous_evening(tmp_path):
    """Um 00:20 Uhr zeigt das Fenster den kompletten Vortag bis zur
    Mitternachtsstunde — 00–06 Uhr sind nie künstlich versteckt."""
    poll_dir = tmp_path / "poll"
    today = dt.date(2026, 3, 18)
    yesterday = today - dt.timedelta(days=1)
    write_day_file(
        poll_dir,
        yesterday,
        [
            poll_line(yesterday, 15, 0, {"status": "open", "e10": 1.710}),
            poll_line(yesterday, 22, 30, {"status": "open", "e10": 1.666}),
        ],
    )
    write_day_file(
        poll_dir,
        today,
        [poll_line(today, 0, 15, {"status": "open", "e10": 1.111})],
    )
    night = dt.datetime(2026, 3, 18, 0, 20, tzinfo=LOCAL_TZ)
    out = rp2.read_series(poll_dir, UID_A, "e10", now=night)
    assert len(out["hours"]) == 25
    cells = [(h["date"], h["hour"]) for h in out["hours"]]
    assert cells[0] == ("2026-03-17", "00")
    assert cells[-1] == ("2026-03-18", "00")
    by_cell = dict(zip(cells, out["hours"]))
    assert by_cell[("2026-03-17", "15")]["value"] == 1.710
    assert by_cell[("2026-03-17", "22")]["value"] == 1.666
    assert by_cell[("2026-03-18", "00")]["value"] == 1.111
    # Die Mitternachtsstunde gehört zum Fenster und zu seinen Extrema.
    assert out["day_min"]["value"] == 1.111
    assert out["day_min"]["at"] == "00:15"
    assert out["day_max"]["value"] == 1.710
    assert out["last_reported_price"]["value"] == 1.111
    assert out["last_reported_price"]["age_minutes"] == 5.0


def test_read_series_filters_fuel(tmp_path):
    poll_dir = tmp_path / "poll"
    window_history(poll_dir)
    e5 = rp2.read_series(poll_dir, UID_A, "e5", now=fixed_now())
    by_cell = {(h["date"], h["hour"]): h for h in e5["hours"]}
    assert by_cell[("2026-03-17", "12")]["value"] == 1.800
    assert by_cell[("2026-03-17", "07")]["value"] is None  # die Stunde hatte nur E10
    assert e5["day_min"]["value"] == 1.800
    assert e5["day_min"]["at"] == "12:10"
    assert e5["day_max"]["value"] == 1.800
    assert e5["last_reported_price"]["value"] == 1.800
    assert e5["last_reported_price"]["age_minutes"] == 147.0  # 14:37 − 12:10


def test_read_series_without_any_report_is_empty(tmp_path):
    poll_dir = tmp_path / "poll"
    poll_dir.mkdir(parents=True, exist_ok=True)
    out = rp2.read_series(poll_dir, UID_A, "e10", now=fixed_now())
    assert len(out["hours"]) == 25
    assert all(h["value"] is None and h["at"] is None for h in out["hours"])
    assert out["day_min"] is None and out["day_max"] is None
    assert out["last_reported_price"] is None


def test_local_tz_preserves_berlin_dst_rules(monkeypatch):
    """Die Systemzone darf nicht zu einem festen Winter-/Sommeroffset erstarren."""
    from zoneinfo import ZoneInfo

    monkeypatch.setenv("TZ", "Europe/Berlin")
    zone = rp2.local_tz()
    assert isinstance(zone, ZoneInfo)
    assert zone.key == "Europe/Berlin"
    assert dt.datetime(2026, 1, 15, tzinfo=zone).utcoffset() == dt.timedelta(hours=1)
    assert dt.datetime(2026, 7, 15, tzinfo=zone).utcoffset() == dt.timedelta(hours=2)


def test_read_series_spring_dst_uses_absolute_hours_and_all_touched_days(
    tmp_path, monkeypatch
):
    """Am 29.03.2026 fehlt 02:00 in Berlin; der 30.03. erreicht den Vortag."""
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    monkeypatch.setattr(rp2, "local_tz", lambda: berlin)
    poll_dir = tmp_path / "poll"
    report_day = dt.date(2026, 3, 29)
    report_at = dt.datetime(2026, 3, 29, 12, 30, tzinfo=berlin)
    write_day_file(
        poll_dir,
        report_day,
        [
            {
                "fetched_at": report_at.astimezone(UTC).isoformat(),
                "prices": {UID_A: {"status": "open", "e10": 1.777}},
            }
        ],
    )
    now = dt.datetime(2026, 3, 30, 0, 30, tzinfo=berlin)

    out = rp2.read_series(poll_dir, UID_A, "e10", now=now)

    assert len(out["hours"]) == 25
    assert out["window"]["from"] == "2026-03-28T23:00:00+01:00"
    transition_day = [h for h in out["hours"] if h["date"] == "2026-03-29"]
    assert len(transition_day) == 23
    assert "02" not in {h["hour"] for h in transition_day}
    assert next(h for h in transition_day if h["hour"] == "12")["value"] == 1.777
    starts = [rp2.parse_ts(h["start"]) for h in out["hours"]]
    assert all(
        later - earlier == dt.timedelta(hours=1)
        for earlier, later in zip(starts, starts[1:])
    )


def test_read_series_autumn_dst_keeps_both_fold_hours_distinct(tmp_path, monkeypatch):
    """Beide realen 02:00-Stunden am 25.10.2026 behalten ihre eigene Meldung."""
    from zoneinfo import ZoneInfo

    berlin = ZoneInfo("Europe/Berlin")
    monkeypatch.setattr(rp2, "local_tz", lambda: berlin)
    poll_dir = tmp_path / "poll"
    first = dt.datetime(2026, 10, 25, 2, 30, fold=0, tzinfo=berlin)
    second = dt.datetime(2026, 10, 25, 2, 30, fold=1, tzinfo=berlin)
    write_day_file(
        poll_dir,
        first.date(),
        [
            {
                "fetched_at": stamp.astimezone(UTC).isoformat(),
                "prices": {UID_A: {"status": "open", "e10": value}},
            }
            for stamp, value in [(first, 1.111), (second, 1.222)]
        ],
    )
    now = dt.datetime(2026, 10, 25, 4, 30, tzinfo=berlin)

    out = rp2.read_series(poll_dir, UID_A, "e10", now=now)

    fold_cells = [
        h for h in out["hours"] if h["date"] == "2026-10-25" and h["hour"] == "02"
    ]
    assert len(fold_cells) == 2
    assert [h["value"] for h in fold_cells] == [1.111, 1.222]
    assert [h["start"] for h in fold_cells] == [
        "2026-10-25T02:00:00+02:00",
        "2026-10-25T02:00:00+01:00",
    ]
    assert [h["at"] for h in fold_cells] == [
        first.astimezone(UTC).isoformat(),
        second.astimezone(UTC).isoformat(),
    ]
    assert out["day_min"]["value"] == 1.111
    assert out["day_max"]["value"] == 1.222
    assert out["last_reported_price"]["value"] == 1.222
    assert out["last_reported_price"]["age_minutes"] == 120.0
    assert out["window"]["from"] == "2026-10-24T05:00:00+02:00"


def test_series_endpoint_returns_rolling_strip(tmp_path):
    lines = [
        recent_line(150, {"status": "open", "e10": 1.700}),
        recent_line(120, {"status": "open", "e10": 1.690}),
        recent_line(90, {"status": "closed"}),
    ]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        data = get_json(base, f"/api/v1/series?station={UID_A}&fuel=e10")
        assert data["station_id"] == UID_A
        assert len(data["hours"]) == 25
        now_utc = dt.datetime.now(UTC)
        now = now_utc.astimezone(LOCAL_TZ)
        first = (
            now_utc.replace(minute=0, second=0, microsecond=0) - dt.timedelta(hours=24)
        ).astimezone(LOCAL_TZ)
        assert data["hours"][0] == {
            "hour": f"{first.hour:02d}",
            "date": first.date().isoformat(),
            "start": first.isoformat(),
            "value": None,
            "at": None,
        }
        assert data["hours"][-1]["date"] == now.date().isoformat()
        assert data["hours"][-1]["hour"] == f"{now.hour:02d}"
        stamp = dt.datetime.now(LOCAL_TZ) - dt.timedelta(minutes=120)
        by_cell = {(h["date"], h["hour"]): h for h in data["hours"]}
        assert (
            by_cell[(stamp.date().isoformat(), f"{stamp.hour:02d}")]["value"] == 1.690
        )
        # Extrema über alle offenen Meldungen im Fenster (inkl. beliebiger
        # Zwischenmeldungen, nicht nur Stunden-Endpunkte).
        assert data["day_max"]["value"] == 1.700
        assert data["day_min"]["value"] == 1.690
    finally:
        server.shutdown()
        server.server_close()


def test_series_endpoint_errors(tmp_path):
    today = dt.datetime.now(LOCAL_TZ).date()
    lines = [poll_line(today, 7, 5, {"status": "open", "e10": 1.700})]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"

    def status_of(path: str) -> int:
        with pytest.raises(urllib.error.HTTPError) as exc:
            get_json(base, path)
        return exc.value.code

    try:
        # unbekannte Station -> 404
        assert status_of(f"/api/v1/series?station={'9' * 36}&fuel=e10") == 404
        # ungültiges fuel -> 400 (kein stilles E10)
        assert status_of(f"/api/v1/series?station={UID_A}&fuel=super") == 400
        # fehlende Station -> 400
        assert status_of("/api/v1/series?fuel=e10") == 400
        assert status_of(f"/api/v1/series?station={UID_A}") == 400
    finally:
        server.shutdown()
        server.server_close()


def test_series_endpoint_503_on_empty_buffer(tmp_path):
    server, _ = start_fallback_server(tmp_path, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            get_json(base, f"/api/v1/series?station={UID_A}&fuel=e10")
        assert exc.value.code == 503
        body = json.loads(exc.value.read().decode("utf-8"))
        assert "Preis-Puffer ist leer" in body["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_snapshot_ttl_cache_keeps_state_short(tmp_path):
    today = dt.datetime.now(LOCAL_TZ).date()
    ctx = make_ctx(
        tmp_path,
        poll_lines=[poll_line(today, 7, 5, {"status": "open", "e10": 1.700})],
        with_forecast=False,
    )
    first = ctx.snapshot()
    assert first["stations"][0]["e10"] == 1.700
    # Neue Zeile im Puffer: innerhalb der TTL bleibt der Stand stehen ...
    write_day_file(
        ctx.poll_dir,
        today,
        [poll_line(today, 7, 10, {"status": "open", "e10": 1.555})],
    )
    cached = ctx.snapshot()
    assert cached is first
    assert cached["stations"][0]["e10"] == 1.700
    # ... erzwungen liest der Cache neu.
    fresh = ctx.snapshot(force=True)
    assert fresh["stations"][0]["e10"] == 1.555


def test_snapshot_ttl_collapses_parallel_endpoints(tmp_path, monkeypatch):
    """Ein GUI-Refresh fragt vier Endpunkte parallel ab — zusammen mit dem
    Tagesstreifen darf der Puffer nur einmal gelesen werden (Checkliste 1.3)."""
    calls = {"n": 0}
    real = rp2.read_snapshots

    def counting(*args, **kwargs):
        calls["n"] += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(rp2, "read_snapshots", counting)
    today = dt.datetime.now(LOCAL_TZ).date()
    lines = [
        poll_line(today, 7, 5, {"status": "open", "e10": 1.700}),
        poll_line(today, 12, 5, {"status": "open", "e10": 1.690}),
    ]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        get_json(base, "/api/v1/health")
        get_json(base, "/api/v1/stations?fuel=e10")
        get_json(base, "/api/v1/forecasts?fuel=e10")
        get_json(base, "/api/v1/decide?fuel=e10&liters=40")
        get_json(base, f"/api/v1/series?station={UID_A}&fuel=e10")
        assert calls["n"] == 1
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Server: NAS-Proxy
# ---------------------------------------------------------------------------


class FakeNasHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/api/v1/health":
            body = json.dumps({"app": "online"}).encode()
            ctype = "application/json"
        elif self.path.startswith("/api/v1/stations"):
            body = json.dumps({"stations": [], "cities": []}).encode()
            ctype = "application/json"
        else:
            body = b"NAS-GUI-PROXIED"
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET


def start_fake_nas():
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeNasHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def test_proxy_forwards_gui_and_api_when_nas_online(tmp_path):
    nas, nas_base = start_fake_nas()
    try:
        server, _ = start_fallback_server(
            tmp_path, poll_lines=default_poll_lines(), nas_base=nas_base
        )
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            # GUI-Root wird proxied (nicht die Fallback-Seite)
            with urllib.request.urlopen(base + "/", timeout=5) as resp:
                assert resp.read() == b"NAS-GUI-PROXIED"
                assert resp.headers.get("X-TankApp-Proxy") == "nas"
            # API wird proxied
            assert get_json(base, "/api/v1/health") == {"app": "online"}
            # ?fallback=1 erzwingt trotzdem die lokale Seite
            with urllib.request.urlopen(base + "/?fallback=1", timeout=5) as resp:
                body = resp.read().decode("utf-8")
            assert TEST_BUNDLE_HTML in body
        finally:
            server.shutdown()
            server.server_close()
    finally:
        nas.shutdown()
        nas.server_close()


def test_proxy_falls_back_to_local_when_nas_dies(tmp_path):
    nas, nas_base = start_fake_nas()
    server, _ = start_fallback_server(
        tmp_path,
        poll_lines=default_poll_lines(),
        nas_base=nas_base,
        ttl_online=5.0,
        ttl_offline=0.2,
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            assert resp.read() == b"NAS-GUI-PROXIED"
        nas.shutdown()
        nas.server_close()
        # nächsten Request: Proxy schlägt fehl -> Fallback-GUI wird gesendet
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            body = resp.read().decode("utf-8")
        assert TEST_BUNDLE_HTML in body
        health = get_json(base, "/api/v1/health")
        assert health["nas"]["online"] is False
        assert health["nas"]["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_nas_check_endpoint_forces_reprobe(tmp_path):
    nas, nas_base = start_fake_nas()
    server, ctx = start_fallback_server(
        tmp_path,
        poll_lines=default_poll_lines(),
        nas_base=nas_base,
        ttl_online=5.0,
        ttl_offline=5.0,
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        result = get_json(base, "/api/v1/nas-check")
        assert result["online"] is True
        nas.shutdown()
        nas.server_close()
        result = get_json(base, "/api/v1/nas-check")
        assert result["online"] is False
        assert result["nas"]["error"]
        del ctx
    finally:
        server.shutdown()
        server.server_close()


def test_nas_unconfigured_always_fallback(tmp_path):
    server, _ = start_fallback_server(tmp_path, poll_lines=default_poll_lines())
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        health = get_json(base, "/api/v1/health")
        assert health["nas"]["configured"] is False
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            assert TEST_BUNDLE_HTML in resp.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------


def test_nas_config_from_env(monkeypatch):
    monkeypatch.setenv("NAS_HEALTH_URL", "http://nas.lan:9999/api/v1/health")
    base, health = rp2.nas_config_from_env()
    assert base == "http://nas.lan:9999"
    assert health == "http://nas.lan:9999/api/v1/health"
    monkeypatch.delenv("NAS_HEALTH_URL")
    monkeypatch.setenv("NAS_IP", "192.168.178.61")
    monkeypatch.setenv("NAS_PORT", "1355")
    base, health = rp2.nas_config_from_env()
    assert base == "http://192.168.178.61:1355"
    assert health.endswith("/api/v1/health")
    monkeypatch.delenv("NAS_IP")
    assert rp2.nas_config_from_env() == (None, None)


# ---------------------------------------------------------------------------
# G4: leerer Cache nach dem Reboot wird erklärt, nicht nur gemeldet
# ---------------------------------------------------------------------------


def test_forecasts_error_names_the_volatile_tmp_cache(tmp_path):
    server, _ = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), with_forecast=False
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with pytest.raises(urllib.error.HTTPError) as exc:
            get_json(base, "/api/v1/forecasts?fuel=e10")
        body = json.loads(exc.value.read().decode("utf-8"))
        assert "Prognose-Puffer leer" in body["error"]
        assert "SD-Karte" in body["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_summarize_forecast_reports_local_time_not_utc(monkeypatch):
    """B3: Cache-Punkte sind UTC; „time“/„date“ im API-Contract sind für
    Menschen → Europe/Berlin. Ein UTC-Stempel um 23:30 ist in Berlin
    Mitternacht/00:30 am Folgetag — nicht „23:30“ am selben Tag."""
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(rp2, "local_tz", lambda: ZoneInfo("Europe/Berlin"))
    # Winterzeit (CET, UTC+1): 15.01. 22:00 UTC = 15.01. 23:00 Berlin.
    now = dt.datetime(2026, 1, 15, 22, 0, tzinfo=UTC)
    # 23:30 UTC = 00:30 Berlin am 16.01. — Tagesgrenze überschritten.
    points = [
        {
            "timestamp": "2026-01-15T23:30:00+00:00",
            "q025": 1.50,
            "q50": 1.52,
            "q975": 1.60,
        },
        {
            "timestamp": "2026-01-16T08:20:00+00:00",
            "q025": 1.50,
            "q50": 1.56,
            "q975": 1.62,
        },
    ]
    summary = rp2.summarize_forecast(points, now, current_price=1.70)
    # best = erster Punkt (Ersparnis 0.15 > 0.14)
    assert summary["timeline"][0]["time"] == "00:30"
    assert summary["timeline"][0]["date"] == "2026-01-16"
    # Der ISO-Stempel bleibt UTC — die GUI rendert ihn selbst in Berlin.
    assert summary["timeline"][0]["at"] == "2026-01-15T23:30:00+00:00"
    assert summary["timeline"][1]["time"] == "09:20"
    assert summary["timeline"][1]["date"] == "2026-01-16"


def test_summarize_forecast_local_time_in_summer(monkeypatch):
    """Sommerzeit (CEST, UTC+2): 22:30 UTC = 00:30 Berlin am Folgetag."""
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(rp2, "local_tz", lambda: ZoneInfo("Europe/Berlin"))
    now = dt.datetime(2026, 7, 15, 22, 0, tzinfo=UTC)
    points = [
        {
            "timestamp": "2026-07-15T22:30:00+00:00",
            "q025": 1.40,
            "q50": 1.45,
            "q975": 1.55,
        }
    ]
    summary = rp2.summarize_forecast(points, now, current_price=1.70)
    assert summary["timeline"][0]["time"] == "00:30"
    assert summary["timeline"][0]["date"] == "2026-07-16"


# ---------------------------------------------------------------------------
# B4: Schreibaktionen (POST/PUT/DELETE/PATCH) über den Proxy
# ---------------------------------------------------------------------------


class EchoNasHandler(BaseHTTPRequestHandler):
    """NAS-Doppel: beantwortet /api/v1/health und gibt Schreib-Requests echo."""

    def log_message(self, *args):
        pass

    def _echo(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        payload = json.dumps(
            {
                "method": self.command,
                "path": self.path,
                "body": body.decode("utf-8"),
                "content_type": self.headers.get("Content-Type"),
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == "/api/v1/health":
            body = json.dumps({"app": "online"}).encode()
        elif self.path.startswith("/api/v1/stations"):
            body = json.dumps({"stations": [], "cities": []}).encode()
        else:
            body = b"NAS-GUI-PROXIED"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self._echo()

    do_PUT = do_POST
    do_DELETE = do_POST
    do_PATCH = do_POST


def _post_json(base: str, path: str, payload: dict, method: str = "POST") -> dict:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_proxy_forwards_write_methods_when_nas_online(tmp_path):
    """B4: Beleg/Intent/Profil über die Pi-Adresse — transparent zur NAS."""
    nas = ThreadingHTTPServer(("127.0.0.1", 0), EchoNasHandler)
    threading.Thread(target=nas.serve_forever, daemon=True).start()
    nas_base = f"http://127.0.0.1:{nas.server_port}"
    server, _ = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), nas_base=nas_base
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            result = _post_json(
                base, "/api/v1/fills", {"liters": 40, "price": 1.699}, method=method
            )
            assert result["method"] == method
            assert result["path"] == "/api/v1/fills"
            assert result["body"] == json.dumps({"liters": 40, "price": 1.699})
            assert result["content_type"] == "application/json"
        # GET bleibt unverändert proxied.
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            assert resp.read() == b"NAS-GUI-PROXIED"
    finally:
        server.shutdown()
        server.server_close()
        nas.shutdown()
        nas.server_close()


def test_write_without_nas_gets_honest_503(tmp_path):
    """B4: NAS offline → keine 501-Fehlerseite, sondern eine ehrliche
    JSON-Antwort: der Fallback ist nur lesend."""
    nas, nas_base = start_fake_nas()
    server, _ = start_fallback_server(
        tmp_path,
        poll_lines=default_poll_lines(),
        nas_base=nas_base,
        ttl_online=5.0,
        ttl_offline=0.2,
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        nas.shutdown()
        nas.server_close()
        request = urllib.request.Request(
            base + "/api/v1/fills",
            data=b'{"liters": 40}',
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with pytest.raises(urllib.error.HTTPError) as excinfo:
            urllib.request.urlopen(request, timeout=5)
        assert excinfo.value.code == 503
        payload = json.loads(excinfo.value.read().decode("utf-8"))
        assert "NAS nicht bereit" in payload["error"]
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# B7/B8/B9: Antwort-Karte (Fakt-Label, Freshness-Gate, Frische-Zähler)
# ---------------------------------------------------------------------------


def test_decide_marks_stale_set_as_snapshot(tmp_path):
    """B8: Alle Preismeldungen veraltet → f2 meldet fresh_in_set=0; die
    Antwort-Karte kippt auf „Momentaufnahme“ statt zu empfehlen."""
    stale_lines = [
        {
            "fetched_at": now_iso(240),  # 4 Stunden alt
            "source": "test",
            "city": "Gütersloh",
            "prices": {
                UID_A: {"status": "open", "e10": 1.699},
                UID_B: {"status": "open", "e10": 1.749},
            },
        }
    ]
    server, _ = start_fallback_server(tmp_path, poll_lines=stale_lines)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        decide = get_json(base, "/api/v1/decide?fuel=e10")
        assert decide["available"] is True
        assert decide["f2"]["fresh_in_set"] == 0
        assert decide["f2"]["fresh"] is False
        assert decide["f2"]["oldest_age_minutes"] >= 240
        assert decide["f2"]["station"]["station_id"] == UID_A
    finally:
        server.shutdown()
        server.server_close()


def test_decide_reports_fresh_set(tmp_path):
    """B8: Frische Meldungen → fresh_in_set zählt, fresh=True bei günstigster."""
    server, _ = start_fallback_server(tmp_path, poll_lines=default_poll_lines())
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        decide = get_json(base, "/api/v1/decide?fuel=e10")
        assert decide["available"] is True
        assert decide["f2"]["fresh_in_set"] >= 1
        assert decide["f2"]["fresh"] is True
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# O44: Der Fallback spricht die Form der gebauten App (web/dist)
# ---------------------------------------------------------------------------
#
# Befund 17.09.2026: Im Browser lief die gebaute App (SPA, Index-Chunk aus
# ``web/dist``), während die Anfragen der Pi (Port 8000) beantwortete — der
# Proxy hielt das NAS für offline. Die SPA las daraufhin ``data.cities`` aus
# einer Antwort, die kein ``cities`` trug (TypeError, weiße Seite), und der
# Verlauf antwortete auf ``station_id`` mit 400, weil der Fallback nur
# ``station`` kannte. Beides ist derselbe Sachverhalt: Die gleichnamigen
# Endpunkte müssen die Form liefern, die die App dort liest.


def test_stations_payload_carries_the_fields_the_app_reads(tmp_path):
    """``cities`` in der Schreibweise der Zeilen, ``observed_at`` je Station."""
    server, _ = start_fallback_server(tmp_path, poll_lines=default_poll_lines())
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        data = get_json(base, "/api/v1/stations?fuel=e10")
        # Die App wählt ihre aktive Stadt aus ``cities`` und filtert dann über
        # ``row.city`` — beide müssen dieselbe Schreibweise tragen (Label),
        # sonst findet sie ihre eigenen Stationen nicht mehr.
        assert data["cities"] == sorted(data["cities"], key=data["cities"].index)
        assert set(data["cities"]) == {s["city"] for s in data["stations"]}
        assert "Frankfurt" in data["cities"]
        # Alter/Frische je Zeile: der Puffer führt den Poll-Stempel als
        # ``fetched_at``, die App liest ``observed_at``.
        for row in data["stations"]:
            assert row["observed_at"] == row["fetched_at"]
            assert row["observed_at"]
        # Die App-Form verlangt diese Felder; ohne sie fällt sie in den
        # Leerzustand, obwohl Preise da sind.
        for key in ("generated_at", "fuel", "fresh_prices", "nas_status"):
            assert key in data
        assert data["calibrated"] is False and data["decision_ready"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_stations_cities_stay_label_city_even_with_short_set_key(tmp_path):
    """Kurzer Set-Key („FRA“) darf die Labels der Zeilen nicht verdrängen."""
    meta_path = tmp_path / "polling.json"
    meta_path.write_text(
        json.dumps(
            {
                "sets": {
                    "FRA": {
                        "label": "Frankfurt",
                        "batch": [UID_B],
                        "stations": [{"uuid": UID_B, "name": "Station Beta"}],
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    today = dt.datetime.now(LOCAL_TZ).date()
    lines = [
        {
            "fetched_at": local_iso(today, 7, 5),
            "source": "test",
            "city": "Frankfurt",
            "prices": {UID_B: {"status": "open", "e10": 1.700}},
        }
    ]
    # Ohne Metadaten kennt der Puffer nur UUID und Stadt; Namen und Set-Key
    # kommen aus der polling.json — genau der Weg, der „FRA“ und „Frankfurt“
    # auseinanderhält.
    ctx = make_ctx(tmp_path, poll_lines=lines, with_forecast=False, with_meta=False)
    ctx.meta.paths = [meta_path]
    server = rp2.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        data = get_json(base, "/api/v1/stations?fuel=e10")
        assert data["cities"] == ["Frankfurt"]
        assert data["stations"][0]["city"] == "Frankfurt"
        # Das Fallback-Template behält seine eigene Liste mit dem Set-Key.
        health = get_json(base, "/api/v1/health")
        assert health["city_options"] == [{"value": "FRA", "label": "Frankfurt"}]
    finally:
        server.shutdown()
        server.server_close()


def test_health_lists_configured_cities_without_live_prices(tmp_path):
    """Ortswahl vor dem ersten Poll: der RAM-Puffer ist nach einem Reboot leer.

    Vorher leitete `/api/v1/health` die Optionen nur aus den Preiszeilen ab —
    ohne Puffer blieb allein „Alle Städte“ übrig, obwohl `polling.json` beide
    Sets kennt. Jetzt zählt das Polling-Set (wie beim NAS-Fix), die Zeilen
    liefern weiterhin nur die tatsächlich beobachteten Städte.
    """
    server, _ = start_fallback_server(tmp_path, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        health = get_json(base, "/api/v1/health")
        assert health["prices"]["available"] is False
        assert health["city_options"] == [
            {"value": "Frankfurt", "label": "Frankfurt"},
            {"value": "Gütersloh", "label": "Gütersloh"},
        ]
        assert health["cities"] == ["Frankfurt", "Gütersloh"]
        # Die Stations-Antwort bleibt ehrlich: keine Zeilen, keine `cities`.
        data = get_json(base, "/api/v1/stations?fuel=e10")
        assert data["stations"] == []
        assert data["cities"] == []
    finally:
        server.shutdown()
        server.server_close()


def test_health_lists_unpolled_sets_with_short_keys(tmp_path):
    """Kurzkeys (FRA/GT) aus dem Set bleiben Option, auch ohne Preiszeile."""
    meta_path = tmp_path / "polling.json"
    meta_path.write_text(
        json.dumps(
            {
                "sets": {
                    "FRA": {
                        "label": "Frankfurt",
                        "stations": [{"uuid": UID_B, "name": "Station Beta"}],
                    },
                    "GT": {
                        "label": "Gütersloh",
                        "stations": [{"uuid": UID_A, "name": "Station Alpha"}],
                    },
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # Nur Frankfurt hat inzwischen einen Preis; Gütersloh ist noch nicht dran.
    lines = [
        {
            "fetched_at": now_iso(5),
            "city": "Frankfurt",
            "prices": {UID_B: {"status": "open", "e10": 1.740}},
        }
    ]
    ctx = make_ctx(tmp_path, poll_lines=lines, with_forecast=False, with_meta=False)
    ctx.meta.paths = [meta_path]
    server = rp2.make_server(ctx, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        health = get_json(base, "/api/v1/health")
        assert health["city_options"] == [
            {"value": "FRA", "label": "Frankfurt"},
            {"value": "GT", "label": "Gütersloh"},
        ]
        assert health["cities"] == ["FRA", "GT"]
        # Filter über Kurzkey und ausgeschriebenes Label bleiben gültig.
        fra = get_json(base, "/api/v1/stations?fuel=e10&city=FRA")
        assert [row["station_id"] for row in fra["stations"]] == [UID_B]
        assert get_json(base, "/api/v1/stations?fuel=e10&city=GT")["stations"] == []
    finally:
        server.shutdown()
        server.server_close()


def test_series_accepts_the_app_station_id(tmp_path):
    """``station_id`` (App) und ``station`` (Template) meinen dieselbe UUID."""
    lines = [
        recent_line(60, {"status": "open", "e10": 1.700}),
        recent_line(30, {"status": "open", "e10": 1.690}),
    ]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        by_id = get_json(base, f"/api/v1/series?station_id={UID_A}&fuel=e10")
        by_name = get_json(base, f"/api/v1/series?station={UID_A}&fuel=e10")
        # Nur die Antwort-Zeitstempel (``generated_at``, ``window.to``)
        # dürfen sich unterscheiden — das Fenster beginnt sonst identisch.
        volatile = {"generated_at", "window"}
        assert {k: v for k, v in by_id.items() if k not in volatile} == {
            k: v for k, v in by_name.items() if k not in volatile
        }
        assert by_id["window"]["from"] == by_name["window"]["from"]
        assert by_id["day_max"]["value"] == 1.700
        # Ohne beide Namen bleibt es der 400er — kein stilles Raten.
        with pytest.raises(urllib.error.HTTPError) as exc:
            get_json(base, "/api/v1/series?fuel=e10")
        assert exc.value.code == 400
    finally:
        server.shutdown()
        server.server_close()


def test_client_disconnect_while_reading_request_line_stays_silent(tmp_path, capsys):
    """Abgebrochene Keep-Alive-Verbindungen erzeugen keinen Journald-Traceback."""
    ctx = make_ctx(tmp_path, with_forecast=False)
    server = rp2.make_server(ctx, "127.0.0.1", 0)
    try:
        try:
            raise ConnectionResetError(104, "Connection reset by peer")
        except ConnectionResetError:
            server.handle_error(None, ("127.0.0.1", 12345))

        captured = capsys.readouterr()
        assert "ConnectionResetError" not in captured.err
        assert "Exception occurred" not in captured.err
    finally:
        server.server_close()


@pytest.mark.parametrize("quality", ["red", "missing", "green", "expired"])
def test_fallback_never_grants_actions_for_cached_quantiles(tmp_path, quality):
    lines = [
        {"fetched_at": now_iso(40), "prices": {UID_A: {"status": "open", "e10": 1.70}}},
        {"fetched_at": now_iso(1), "prices": {UID_B: {"status": "open", "e10": 1.80}}},
    ]
    server, ctx = start_fallback_server(tmp_path, poll_lines=lines)
    now = dt.datetime.now(UTC)
    payload = json.loads(ctx.cache_file.read_text())
    for fc in payload["forecasts"]:
        fc["points"] = [
            {
                "timestamp": (now + dt.timedelta(hours=1)).isoformat(),
                "q025": 1.60,
                "q50": 1.70,
                "q975": 1.80,
            }
        ]
        if quality != "missing":
            fc.update(
                decision_ready=quality == "green",
                calibrated=quality == "green",
                stale_data_at_origin=quality != "green",
                rolling_picp_status="green" if quality == "green" else "red",
            )
    if quality == "expired":
        payload["generated_at"] = (now - dt.timedelta(days=2)).isoformat()
    ctx.cache_file.write_text(json.dumps(payload))
    try:
        result = get_json(f"http://127.0.0.1:{server.server_port}", "/api/v1/decide")
        assert result["f2"]["fresh_in_set"] == 1
        assert result["f2"]["fresh"] is False
        assert result["f1"]["recommendation"] == "no_advice"
        assert result["decision_ready"] is False
        assert result["windows"] == []
        assert "expected_saving" not in json.dumps(result)
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def readiness_nas():
    """Real HTTP failure injection, including chunked/lengthless framing."""
    state = {
        "health": b'{"app":"online"}',
        "api_status": 200,
        "framing": "length",
        "request_status": 200,
        "requests": 0,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state["requests"] += 1
            if self.path == "/api/v1/health":
                body, status = state["health"], 200
            elif self.path.startswith("/api/v1/stations"):
                body, status = (
                    state.get("api_body", b'{"stations":[],"cities":[]}'),
                    state["api_status"],
                )
            else:
                body, status = (
                    state.get("request_body", b'{"primary":{}}'),
                    state["request_status"],
                )
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Retry-After", "37")
            self.send_header("ETag", '"fixture"')
            if state["framing"] == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            elif state["framing"] != "absent":
                extra = 10 if state["framing"] == "truncated" else 0
                self.send_header("Content-Length", str(len(body) + extra))
            self.send_header("Connection", "close")
            self.end_headers()
            if state["framing"] == "chunked":
                self.wfile.write(
                    f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
                )
            else:
                self.wfile.write(body)
            self.close_connection = True

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.do_GET()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "body", [b"hello", b"{}", b"[]", b"null", b'{"app":"offline"}', b'{"app":']
)
def test_readiness_rejects_invalid_health(readiness_nas, body):
    base, state = readiness_nas
    state["health"] = body
    nas = rp2.NasState(base)
    assert nas.is_online() is False
    assert nas.info()["state"] == "pi_prices_only"


@pytest.mark.parametrize("framing", ["absent", "chunked", "length", "truncated"])
def test_readiness_framing(readiness_nas, framing):
    base, state = readiness_nas
    state["framing"] = framing
    assert rp2.NasState(base).is_online() is (framing != "truncated")


def test_health_200_api_503_is_degraded_and_returns_local_prices(
    tmp_path, readiness_nas
):
    nas_base, state = readiness_nas
    state["api_status"] = 503
    server, ctx = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), nas_base=nas_base
    )
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        prices = get_json(base, "/api/v1/stations")
        assert len(prices["stations"]) == 3
        assert prices["nas_status"] == "offline"
        assert ctx.nas.info()["state"] == "nas_degraded"
    finally:
        server.shutdown()
        server.server_close()


def test_proxy_503_after_ready_falls_back_without_second_response(
    tmp_path, readiness_nas
):
    nas_base, state = readiness_nas
    server, ctx = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), nas_base=nas_base, ttl_online=60
    )
    try:
        assert ctx.nas.is_online()
        state["api_status"] = 503
        base = f"http://127.0.0.1:{server.server_port}"
        with urllib.request.urlopen(base + "/api/v1/stations") as response:
            assert response.status == 200
            assert len(json.load(response)["stations"]) == 3
        assert ctx.nas.info()["state"] == "nas_degraded"
    finally:
        server.shutdown()
        server.server_close()


def test_readiness_recovery_hysteresis_and_stable_timestamp(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(rp2.time, "monotonic", lambda: now[0])
    nas = rp2.NasState("http://nas", recovery_interval=2)
    monkeypatch.setattr(nas, "_probe", lambda: (True, None))
    assert nas.is_online()
    nas.mark_offline("api:http_503")
    assert not nas.is_online(force=True)
    assert nas.info()["state"] == "recovering"
    stamp = nas.info()["last_check"]
    assert nas.info()["last_check"] == stamp
    # Hammering the button is not independent proof of recovery.
    assert not nas.is_online(force=True)
    now[0] += 2
    assert nas.is_online(force=True)
    assert nas.info()["state"] == "nas_ready"


def test_probe_singleflight_and_proxy_failure_fences_older_result(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    nas = rp2.NasState("http://nas")
    entered, release = threading.Event(), threading.Event()
    calls = []
    all_waiting = threading.Event()
    wait_count = []
    original_wait = nas._lock.wait_for

    def wait_for(predicate):
        wait_count.append(1)
        if len(wait_count) == 7:
            all_waiting.set()
        return original_wait(predicate)

    monkeypatch.setattr(nas._lock, "wait_for", wait_for)

    def probe():
        calls.append(1)
        entered.set()
        assert release.wait(3)
        return True, None

    monkeypatch.setattr(nas, "_probe", probe)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(nas.is_online, True) for _ in range(8)]
        assert entered.wait(3)
        assert all_waiting.wait(3)
        # This newer failure must win over the old successful probe.
        nas.mark_offline("proxy:newer_failure")
        release.set()
        assert not any(f.result() for f in futures)
    assert len(calls) == 1
    assert nas.info()["error"] == "proxy:newer_failure"


def test_versioned_tabs_do_not_change_api_schema(tmp_path, readiness_nas):
    nas_base, state = readiness_nas
    server, ctx = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), nas_base=nas_base
    )
    base = f"http://127.0.0.1:{server.server_port}"

    def get(path, mode):
        req = urllib.request.Request(base + path, headers={"X-TankApp-UI": mode})
        return urllib.request.urlopen(req)

    try:
        # Even with a ready NAS a Pi tab gets its own health and decide.
        with get("/api/v1/health", "pi-v1") as response:
            assert json.load(response)["nas"]["online"] is True
            assert response.headers["Cache-Control"] == "no-store"
        with get("/api/v1/decide", "pi-v1") as response:
            assert json.load(response)["f1"]["recommendation"] == "no_advice"
        with get("/api/v1/decide", "nas-v1") as response:
            assert "primary" in json.load(response)
        state["api_status"] = 503
        ctx.nas.is_online(force=True)
        for path in (
            "/api/v1/health",
            "/api/v1/decide",
            "/api/v1/series?station_id=x&fuel=e10",
            "/api/v1/overview",
        ):
            with pytest.raises(urllib.error.HTTPError) as error:
                get(path, "nas-v1")
            assert error.value.code == 503
            assert "f1" not in json.load(error.value)
        with get("/api/v1/stations", "nas-v1") as response:
            assert len(json.load(response)["stations"]) == 3
    finally:
        server.shutdown()
        server.server_close()


def test_proxy_never_falls_back_after_downstream_write_starts(
    tmp_path, readiness_nas, monkeypatch
):
    from email.message import Message

    nas_base, _ = readiness_nas
    ctx = make_ctx(tmp_path, nas_base=nas_base)
    server = rp2.make_server(ctx, "127.0.0.1", 0)
    handler = object.__new__(server.RequestHandlerClass)
    handler.path, handler.command, handler.headers = "/api/v1/decide", "GET", Message()
    handler._response_started = False
    statuses, fallbacks = [], []
    handler.send_response = statuses.append
    handler.send_header = lambda *args: None

    def end_headers():
        handler._response_started = True

    class BrokenWriter:
        def write(self, body):
            raise OSError("downstream write failed")

    handler.end_headers = end_headers
    handler.wfile = BrokenWriter()
    handler._api = lambda *args: fallbacks.append(args)
    try:
        handler._handle()
        assert statuses == [200]
        assert fallbacks == []
        assert handler.close_connection is True
        assert ctx.nas.info()["online"] is True  # downstream is not NAS failure
    finally:
        server.server_close()


def test_proxy_truncated_body_falls_back_before_headers(tmp_path, readiness_nas):
    nas_base, state = readiness_nas
    server, ctx = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), nas_base=nas_base, ttl_online=60
    )
    try:
        assert ctx.nas.is_online()
        state["framing"] = "truncated"
        base = f"http://127.0.0.1:{server.server_port}"
        with urllib.request.urlopen(base + "/api/v1/stations") as response:
            assert response.headers["X-TankApp-Contract"] == "pi-v1"
            assert len(json.load(response)["stations"]) == 3
    finally:
        server.shutdown()
        server.server_close()


def test_cached_forecast_validity_is_not_action_permission(tmp_path):
    now = dt.datetime.now(UTC)
    package = {"generated_at": now.isoformat()}
    row = {
        "origin": now.isoformat(),
        "calibrated": True,
        "stale_data_at_origin": False,
        "rolling_picp_7d": {"current": {"badge": "green"}},
        "points": [
            {
                "timestamp": (now + dt.timedelta(hours=1)).isoformat(),
                "q025": 1.60,
                "q50": 1.70,
                "q975": 1.80,
            }
        ],
    }
    assert rp2.forecast_valid_for_display(package, row, now)
    ctx = make_ctx(tmp_path, with_forecast=False)
    ctx.cache_file.parent.mkdir(exist_ok=True)
    ctx.cache_file.write_text(json.dumps({**package, "forecasts": [row]}))
    assert ctx.failover_info()["state"] == "pi_forecast_valid"
    assert ctx.failover_info()["decision_ready"] is False
    for patch in (
        {"calibrated": False},
        {"stale_data_at_origin": True},
        {"rolling_picp_7d": {"current": {"badge": "red"}}},
        {"origin": (now - dt.timedelta(days=2)).isoformat()},
        {"origin": (now + dt.timedelta(minutes=1)).isoformat()},
    ):
        assert not rp2.forecast_valid_for_display(package, {**row, **patch}, now)
    assert not rp2.forecast_valid_for_display(
        {**package, "valid_until": now.isoformat()}, row, now
    )
    assert not rp2.forecast_valid_for_display({}, row, now)


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"stations": null, "cities":[]}',
        b'{"stations":[],"cities":[],"connection_error":"influx_read_failed"}',
        b'{"stations":[],"cities":[],"error_code":"unavailable"}',
    ],
)
def test_api_200_with_error_payload_is_not_ready(readiness_nas, tmp_path, body):
    nas_base, state = readiness_nas
    server, ctx = start_fallback_server(
        tmp_path, nas_base=nas_base, poll_lines=default_poll_lines(), ttl_online=60
    )
    try:
        assert ctx.nas.is_online()
        state["api_body"] = body
        # A live request also rejects this, even inside a cached ready period.
        result = get_json(f"http://127.0.0.1:{server.server_port}", "/api/v1/stations")
        assert result["source"] == "pi"
        assert result["nas_status"] == "offline"
        assert not ctx.nas.is_online(force=True)
        assert ctx.nas.info()["state"] == "nas_degraded"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [401, 403, 404, 429, 304])
def test_proxy_preserves_auth_cache_and_retry_errors(tmp_path, readiness_nas, status):
    nas_base, state = readiness_nas
    state["request_status"] = status
    server, ctx = start_fallback_server(tmp_path, nas_base=nas_base)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(
                f"http://127.0.0.1:{server.server_port}/api/v1/decide"
            )
        response = error.value
        assert response.code == status
        assert response.headers["X-TankApp-Proxy"] == "nas"
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.headers["Retry-After"] == "37"
        assert response.headers["ETag"] == '"fixture"'
        assert "X-TankApp-UI" in response.headers["Vary"]
        if status == 304:
            assert response.read() == b""
        assert ctx.nas.info()["online"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_bounded_response_rejects_oversize_and_bad_lengths():
    import io

    for length in ("abc", "-1", "999", "1", None):
        response = io.BytesIO(b"abcdefgh")
        response.headers = {} if length is None else {"Content-Length": length}
        with pytest.raises(ValueError):
            rp2.read_bounded_response(response, 4)


def test_nas_station_contract_keeps_city_label_and_nulls_stale_price(tmp_path):
    lines = [
        {
            "city": "GT",
            "fetched_at": now_iso(40),
            "prices": {UID_A: {"status": "open", "e10": 1.7}},
        }
    ]
    server, ctx = start_fallback_server(tmp_path, poll_lines=lines)
    # Also ensure a manually pinned local reply never masquerades as NAS data.
    ctx.nas.online = True
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/v1/stations",
            headers={"X-TankApp-UI": "nas-v1", "X-Force-Fallback": "1"},
        )
        with urllib.request.urlopen(request) as response:
            result = json.load(response)
        assert result["nas_status"] == "offline"
        assert result["cities"] == ["Gütersloh"]
        assert result["stations"][0]["city"] == "Gütersloh"
        assert result["stations"][0]["price"] is None
        assert result["stations"][0]["last_price"] == 1.7
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("status", [500, 503])
def test_complete_write_rejections_keep_outbox_error_codes(
    tmp_path, readiness_nas, status
):
    nas_base, state = readiness_nas
    state["request_status"] = status
    state["request_body"] = b'{"error_code":"store_corrupted"}'
    server, ctx = start_fallback_server(tmp_path, nas_base=nas_base)
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            _post_json(
                f"http://127.0.0.1:{server.server_port}",
                "/api/v1/fills",
                {"liters": 40},
            )
        assert error.value.code == status
        assert json.load(error.value) == {"error_code": "store_corrupted"}
        assert ctx.nas.info()["state"] == "nas_degraded"
    finally:
        server.shutdown()
        server.server_close()


def test_read_edition_install_keeps_current_and_previous_generation(tmp_path):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text("// new", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-new.js"></script>', encoding="utf-8"
    )
    target = tmp_path / "templates"
    (target / "pi-assets").mkdir(parents=True)
    # Bereits laufende Installation einer älteren Generation — die bleibt
    # für offene Tabs erhalten, ältere Generationen werden geprunt.
    (target / "index.html").write_text(
        '<script src="/pi-assets/read-old.js"></script>', encoding="utf-8"
    )
    (target / "pi-assets/read-old.js").write_text("// old", encoding="utf-8")
    (target / "pi-assets/read-older.js").write_text("// older", encoding="utf-8")
    assert rp2.install_read_edition(target, build)
    assert (target / "index.html").read_bytes() == (build / "index.html").read_bytes()
    assert (target / "pi-assets/read-new.js").is_file()
    # Vorherige Generation bleibt für offene Tabs liegen …
    assert (target / "pi-assets/read-old.js").is_file()
    # … aber alles, was weder aktuell noch vorher referenziert ist, geht weg.
    assert not (target / "pi-assets/read-older.js").exists()
    # Ein drittes Deployed ersetzt die älteste Generation.
    (assets / "read-newer.js").write_text("// newer", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-newer.js"></script>', encoding="utf-8"
    )
    assert rp2.install_read_edition(target, build)
    assert (target / "pi-assets/read-newer.js").is_file()
    assert (target / "pi-assets/read-new.js").is_file()  # vorherige Generation
    assert not (target / "pi-assets/read-old.js").exists()  # jetzt zu alt
    assert not rp2.install_read_edition(target, tmp_path / "missing")
    assert (target / "index.html").read_bytes() == (build / "index.html").read_bytes()


def test_read_edition_install_keeps_lazy_chunks_of_current_build(tmp_path):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text(
        'import("./read-new-lazy.js")', encoding="utf-8"
    )
    (assets / "read-new-lazy.js").write_text("// ApexCharts", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-new.js"></script>', encoding="utf-8"
    )
    target = tmp_path / "templates"
    (target / "pi-assets").mkdir(parents=True)
    (target / "pi-assets/read-older-lazy.js").write_text("// alt", encoding="utf-8")

    assert rp2.install_read_edition(target, build)

    # Dynamische Imports stehen nicht in index.html. Sie dürfen beim
    # Aufräumen nicht als verwaiste Dateien gelöscht werden.
    assert (target / "pi-assets/read-new.js").is_file()
    assert (target / "pi-assets/read-new-lazy.js").is_file()
    assert not (target / "pi-assets/read-older-lazy.js").exists()


def test_read_edition_install_keeps_lazy_chunks_of_previous_generation(tmp_path):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text("// new", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-new.js"></script>', encoding="utf-8"
    )
    target = tmp_path / "templates"
    (target / "pi-assets").mkdir(parents=True)
    (target / "index.html").write_text(
        '<script src="/pi-assets/read-old.js"></script>', encoding="utf-8"
    )
    (target / "pi-assets/read-old.js").write_text(
        "import(`./chunks/read-old-lazy.js`)", encoding="utf-8"
    )
    (target / "pi-assets/chunks").mkdir()
    (target / "pi-assets/chunks/read-old-lazy.js").write_text(
        "// old Apex", encoding="utf-8"
    )
    (target / "pi-assets/read-older-lazy.js").write_text("// older", encoding="utf-8")

    assert rp2.install_read_edition(target, build)

    assert (target / "pi-assets/read-old.js").is_file()
    assert (target / "pi-assets/chunks/read-old-lazy.js").is_file()
    assert not (target / "pi-assets/read-older-lazy.js").exists()
    (target / "pi-assets/chunks/read-orphan.js").write_text(
        "// orphan", encoding="utf-8"
    )
    # Ein Neustart mit demselben Build darf die noch offene ältere Generation
    # nicht löschen; eine nicht referenzierte Datei wird trotzdem aufgeräumt.
    assert rp2.install_read_edition(target, build)
    assert (target / "pi-assets/chunks/read-old-lazy.js").is_file()
    assert not (target / "pi-assets/chunks/read-orphan.js").exists()

    # Erst der nächste echte Build-Wechsel darf die älteste Generation
    # entfernen; die unmittelbar vorherige bleibt für ihre offenen Tabs.
    (assets / "read-newer.js").write_text("// newer", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-newer.js"></script>', encoding="utf-8"
    )
    assert rp2.install_read_edition(target, build)
    assert (target / "pi-assets/read-new.js").is_file()
    assert not (target / "pi-assets/read-old.js").exists()
    assert not (target / "pi-assets/chunks/read-old-lazy.js").exists()


def test_read_edition_retention_follows_static_and_nested_imports(tmp_path):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text("// new", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-new.js"></script>', encoding="utf-8"
    )
    target = tmp_path / "templates"
    (target / "pi-assets/entries").mkdir(parents=True)
    (target / "pi-assets/chunks/nested").mkdir(parents=True)
    (target / "index.html").write_text(
        '<script src="/pi-assets/entries/read-old.js"></script>', encoding="utf-8"
    )
    (target / "pi-assets/entries/read-old.js").write_text(
        'import { helper } from "../chunks/read-old-helper.js";', encoding="utf-8"
    )
    (target / "pi-assets/chunks/read-old-helper.js").write_text(
        'import("./nested/read-old-lazy.js")', encoding="utf-8"
    )
    (target / "pi-assets/chunks/nested/read-old-lazy.js").write_text(
        "// old lazy", encoding="utf-8"
    )
    (target / "pi-assets/chunks/nested/orphan.js").write_text(
        "// orphan", encoding="utf-8"
    )

    assert rp2.install_read_edition(target, build)

    assert (target / "pi-assets/entries/read-old.js").is_file()
    assert (target / "pi-assets/chunks/read-old-helper.js").is_file()
    assert (target / "pi-assets/chunks/nested/read-old-lazy.js").is_file()
    assert not (target / "pi-assets/chunks/nested/orphan.js").exists()


@pytest.mark.parametrize(
    "stored",
    [None, [], {}, {"references": None}, {"references": 42}, {"references": {}}],
)
def test_read_edition_install_ignores_malformed_retention(tmp_path, stored):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text("// new", encoding="utf-8")
    index = '<script src="/pi-assets/read-new.js"></script>'
    (build / "index.html").write_text(index, encoding="utf-8")
    target = tmp_path / "templates"
    (target / "pi-assets").mkdir(parents=True)
    (target / "index.html").write_text(index, encoding="utf-8")
    (target / "pi-assets/read-orphan.js").write_text("// alt", encoding="utf-8")
    (target / ".read-edition-retention.json").write_text(
        json.dumps(stored), encoding="utf-8"
    )

    assert rp2.install_read_edition(target, build)

    assert (target / "pi-assets/read-new.js").is_file()
    assert not (target / "pi-assets/read-orphan.js").exists()
    assert json.loads(
        (target / ".read-edition-retention.json").read_text(encoding="utf-8")
    ) == {"references": ["read-new.js"]}


def test_read_edition_retention_filters_entries_and_keeps_nested_imports(tmp_path):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text("// new", encoding="utf-8")
    index = '<script src="/pi-assets/read-new.js"></script>'
    (build / "index.html").write_text(index, encoding="utf-8")
    target = tmp_path / "templates"
    (target / "pi-assets/entries").mkdir(parents=True)
    (target / "pi-assets/chunks").mkdir()
    (target / "index.html").write_text(index, encoding="utf-8")
    (target / "pi-assets/entries/read-old.js").write_text(
        'import("../chunks/read-old-lazy.js")', encoding="utf-8"
    )
    (target / "pi-assets/chunks/read-old-lazy.js").write_text(
        "// old Apex", encoding="utf-8"
    )
    outside = target / "outside.js"
    outside.write_text("// outside", encoding="utf-8")
    (target / ".read-edition-retention.json").write_text(
        json.dumps(
            {
                "references": [
                    "entries/read-old.js",
                    None,
                    42,
                    "../outside.js",
                    "/absolute.js",
                ]
            }
        ),
        encoding="utf-8",
    )

    assert rp2.install_read_edition(target, build)

    assert (target / "pi-assets/entries/read-old.js").is_file()
    assert (target / "pi-assets/chunks/read-old-lazy.js").is_file()
    assert outside.read_text(encoding="utf-8") == "// outside"
    retained = json.loads(
        (target / ".read-edition-retention.json").read_text(encoding="utf-8")
    )["references"]
    assert set(retained) == {"entries/read-old.js", "read-new.js"}


def test_read_edition_install_prunes_previous_symlink_escaping_assets(tmp_path):
    build = tmp_path / "bundle"
    assets = build / "pi-assets"
    assets.mkdir(parents=True)
    (assets / "read-new.js").write_text("// new", encoding="utf-8")
    (build / "index.html").write_text(
        '<script src="/pi-assets/read-new.js"></script>', encoding="utf-8"
    )
    target = tmp_path / "templates"
    (target / "pi-assets").mkdir(parents=True)
    (target / "index.html").write_text(
        '<script src="/pi-assets/escape.js"></script>', encoding="utf-8"
    )
    outside = tmp_path / "outside.js"
    outside.write_text("// outside", encoding="utf-8")
    (target / "pi-assets/escape.js").symlink_to(outside)

    assert rp2.install_read_edition(target, build)

    assert not (target / "pi-assets/escape.js").is_symlink()
    assert outside.read_text(encoding="utf-8") == "// outside"
    assert (target / "pi-assets/read-new.js").is_file()


def test_read_edition_rejects_incomplete_bundle(tmp_path):
    build = tmp_path / "build"
    (build / "pi-assets").mkdir(parents=True)
    (build / "index.html").write_text(
        '<script src="/pi-assets/missing.js"></script>', encoding="utf-8"
    )
    target = tmp_path / "templates"
    assert not rp2.install_read_edition(target, build)
    assert not (target / "index.html").exists()


def test_forecasts_empty_but_valid_cache_is_not_reported_as_missing(tmp_path):
    """Ein gültiger, leerer Cache (NAS lieferte keine Prognosen) ist kein
    fehlender Puffer: 200 mit available=false und einer eigenen Aussage —
    nicht der „Kein Prognose-Cache … Reboot“-Text."""
    server, ctx = start_fallback_server(
        tmp_path, poll_lines=default_poll_lines(), with_forecast=False
    )
    now = dt.datetime.now(UTC)
    ctx.cache_file.parent.mkdir(parents=True, exist_ok=True)
    ctx.cache_file.write_text(
        json.dumps(
            {
                "forecasts": [],
                "generated_at": now.isoformat(),
                "_cached_at": now.isoformat(),
            }
        ),
        encoding="utf-8",
    )
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        result = get_json(base, "/api/v1/forecasts?fuel=e10")
        assert result["available"] is False
        assert result["count"] == 0
        assert result["forecasts"] == []
        assert "leer" in result["error"]
        assert "Reboot" not in result["error"]
    finally:
        server.shutdown()
        server.server_close()


def test_forecasts_endpoint_only_serves_valid_points(tmp_path):
    """Rohe Cache-Punkte verlassen den Server nicht: Vergangenheit,
    verletzte Quantil-Ordnung und außerhalb des 24-h-Horizonts werden
    verworfen — angezeigt wird genau das Geprüfte."""
    server, ctx = start_fallback_server(tmp_path, poll_lines=default_poll_lines())
    now = dt.datetime.now(UTC)
    payload = json.loads(ctx.cache_file.read_text())
    fc = payload["forecasts"][0]
    good = {
        "timestamp": (now + dt.timedelta(hours=1)).isoformat(),
        "q025": 1.60,
        "q50": 1.70,
        "q975": 1.80,
    }
    garbage = {
        "timestamp": (now + dt.timedelta(hours=2)).isoformat(),
        "q025": 9.99,
        "q50": 1.00,
        "q975": 0.01,
    }
    past = {
        "timestamp": (now - dt.timedelta(hours=1)).isoformat(),
        "q025": 1.60,
        "q50": 1.70,
        "q975": 1.80,
    }
    beyond = {
        "timestamp": (now + dt.timedelta(hours=30)).isoformat(),
        "q025": 1.60,
        "q50": 1.70,
        "q975": 1.80,
    }
    fc["points"] = [garbage, past, good, beyond]
    fc.update(
        calibrated=True,
        stale_data_at_origin=False,
        rolling_picp_7d={"current": {"badge": "green"}},
    )
    ctx.cache_file.write_text(json.dumps(payload), encoding="utf-8")
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        result = get_json(base, "/api/v1/forecasts?fuel=e10")
        entry = next(
            e for e in result["forecasts"] if e["station_id"] == fc["station_id"]
        )
        assert [p["timestamp"] for p in entry["points"]] == [good["timestamp"]]
        assert entry["valid_for_display"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_station_with_far_future_timestamp_is_not_fresh(tmp_path):
    """Uhrentripper in die Zukunft (> FUTURE_TOLERANCE_MIN): Alter unbekannt,
    nicht frisch — die Meldung wirkt nie frischer als belegt."""
    future = (dt.datetime.now(UTC) + dt.timedelta(minutes=30)).isoformat()
    lines = [
        {
            "fetched_at": future,
            "source": "test",
            "city": "Gütersloh",
            "prices": {UID_A: {"status": "open", "e10": 1.70}},
        }
    ]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        stations = get_json(base, "/api/v1/stations?fuel=e10")["stations"]
        row = next(s for s in stations if s["station_id"] == UID_A)
        assert row["fresh"] is False
        assert row["age_minutes"] is None
        assert row["freshness"] == "older"
        assert row["rank_group"] == "older_closed"
    finally:
        server.shutdown()
        server.server_close()


def test_series_endpoint_spans_two_day_files(tmp_path):
    """Das rollende Fenster liest beide Tag-Dateien: eine Meldung von gestern
    (in der gestrigen Datei) steht in der ersten Zelle des Fensters und zählt
    — Zellen tragen Datum und Stunde, nicht nur die Stundenzahl."""
    now = dt.datetime.now(LOCAL_TZ)
    yesterday = now.date() - dt.timedelta(days=1)
    write_day_file(
        tmp_path / "poll",
        yesterday,
        [poll_line(yesterday, now.hour, 5, {"status": "open", "e10": 1.999})],
    )
    lines = [recent_line(20, {"status": "open", "e10": 1.640})]
    server, _ = start_fallback_server(tmp_path, poll_lines=lines, with_forecast=False)
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        data = get_json(base, f"/api/v1/series?station={UID_A}&fuel=e10")
        assert len(data["hours"]) == 25
        by_cell = {(h["date"], h["hour"]): h for h in data["hours"]}
        assert by_cell[(yesterday.isoformat(), f"{now.hour:02d}")]["value"] == 1.999
        stamp = dt.datetime.now(LOCAL_TZ) - dt.timedelta(minutes=20)
        assert (
            by_cell[(stamp.date().isoformat(), f"{stamp.hour:02d}")]["value"] == 1.640
        )
        first = now.replace(minute=0, second=0, microsecond=0) - dt.timedelta(hours=24)
        dates = {h["date"] for h in data["hours"]}
        assert dates == {first.date().isoformat(), now.date().isoformat()}
        assert data["day_max"]["value"] == 1.999
        assert data["last_reported_price"]["value"] == 1.640
    finally:
        server.shutdown()
        server.server_close()
