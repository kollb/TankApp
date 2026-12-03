"""A2: Tankstand / Restreichweite als Eingabe für F3.

Konzept-F3 („Tank bei ¼ — kann ich warten?“) bekommt eine ehrliche Antwort:
Aus Füllstand (Prozent × Tankgröße ÷ Verbrauch) oder Rest-km wird die
Restreichweite bestimmt; liegt sie im Reservebereich, wird eine Warte-
Empfehlung blockiert — „Warten riskant, Reserve reicht ~X km“ statt nur
„bestes Fenster morgen“. Getestet werden die Grenzen der Einordnung und der
Weg durch ``evaluate_decide`` bis in den Snapshot (der Ledger bekommt die
Aktion, die wirklich angezeigt wurde).
"""

import datetime as dt
import json

import pytest

from app.config import Settings
from app.data import LiveData
from app.decide import (
    TANK_RESERVE_LITERS,
    evaluate_decide,
    tank_context,
)
from app.feedback import load_store

UID = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
NOW = dt.datetime(2026, 9, 10, 14, 0, tzinfo=dt.timezone.utc)  # 16:00 Berlin


@pytest.fixture
def tank_settings(tmp_path):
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
                                "name": "Station Alpha",
                                "brand": "ARAL",
                                "lat": 50.12,
                                "lon": 8.69,
                            },
                            {
                                "uuid": OTHER,
                                "name": "Station Beta",
                                "brand": "SHELL",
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
        "TANKAPP_INFLUX_URL=http://nas:8086\nTANKAPP_INFLUX_ORG=local\n"
        "TANKAPP_INFLUX_BUCKET=tankapp\nTANKAPP_INFLUX_TOKEN=dummy\n"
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


def _live_with_wait_forecast(settings, *, calibrated: bool = False):
    """Zwei frische Preise plus Prognose, die ein „Warten“-Fenster ausspielt."""

    def query(cfg, flux):
        return [
            {
                "_time": (NOW - dt.timedelta(minutes=5)).isoformat(),
                "city": "Frankfurt",
                "station_id": uid,
                "station": "Station",
                "status": "open",
                "e10": str(price),
            }
            for uid, price in ((UID, 1.689), (OTHER, 1.729))
        ]

    live = LiveData(settings, query=query, clock=lambda: NOW)
    path = settings.runtime / "engine/current.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "published_at": NOW.isoformat(),
                "forecasts": [
                    {
                        "station_id": UID,
                        "city": "Frankfurt",
                        "fuel": "e10",
                        "origin": NOW.isoformat(),
                        "calibrated": calibrated,
                        "calibration": (
                            {
                                "status": "active",
                                "by_horizon": {
                                    "24h": {
                                        "schema_version": 1,
                                        "method": "isotonic_pit_quantile_recalibration",
                                        "levels": [0.0, 1.0],
                                        "cdf": [0.0, 1.0],
                                    }
                                },
                            }
                            if calibrated
                            else None
                        ),
                        "points": [
                            {
                                "timestamp": "2026-09-10T20:00:00+02:00",
                                "q50": 1.60,
                            },
                            {
                                "timestamp": "2026-09-10T21:55:00+02:00",
                                "q50": 1.61,
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return live


# --- tank_context: Einordnung und Grenzen ------------------------------------


def test_tank_context_computes_range_from_percent():
    tank = tank_context(25, 50, None, 7.0)
    # 50 l × 25 % = 12,5 l ÷ 7 l/100 km → ~179 km; Reserve 5/7 → ~71 km.
    assert tank["range_km"] == 178.6
    assert tank["reserve_range_km"] == 71.4
    assert tank["state"] == "ok"
    assert tank["blocks_wait"] is False
    assert tank["message"] is None
    assert tank["input"] == "computed"


def test_tank_context_state_boundaries_follow_reserve():
    # Genau die Reserve-Reichweite → noch „empty“ (≤, nicht <).
    at_reserve = TANK_RESERVE_LITERS / 7.0 * 100.0
    assert tank_context(None, None, at_reserve, 7.0)["state"] == "empty"
    assert tank_context(None, None, at_reserve * 1.01, 7.0)["state"] == "low"
    assert tank_context(None, None, at_reserve * 2.01, 7.0)["state"] == "ok"
    # Diesel mit hohem Verbrauch: dieselbe Restmenge ist weniger Reichweite.
    assert (
        tank_context(10, 50, None, 10.0)["state"]
        == "empty"  # 5 l ÷ 10 l/100 km = 50 km ≤ Reserve (50 km)
    )


def test_tank_context_range_input_wins_and_reports_source():
    tank = tank_context(10, 50, 300, 7.0)
    assert tank["input"] == "input"
    assert tank["range_km"] == 300.0
    assert tank["state"] == "ok"


def test_tank_context_none_without_input():
    assert tank_context(None, None, None, 7.0) is None


def test_tank_context_messages_name_the_reserve():
    empty = tank_context(None, None, 40, 7.0)
    assert empty["state"] == "empty"
    assert "Warten riskant" in empty["message"]
    assert "71 km" in empty["message"]
    low = tank_context(None, None, 100, 7.0)
    assert low["state"] == "low"
    assert "Tankstand knapp" in low["message"]


# --- Parameterprüfung --------------------------------------------------------


def test_decide_rejects_out_of_range_tank_params(tank_settings):
    live = _live_with_wait_forecast(tank_settings)
    with pytest.raises(ValueError) as exc:
        evaluate_decide(live, {"city": "Frankfurt", "fuel": "e10", "tank_percent": 150})
    assert str(exc.value) == "invalid_tank"
    with pytest.raises(ValueError) as exc:
        evaluate_decide(live, {"city": "Frankfurt", "fuel": "e10", "range_km": 5000})
    assert str(exc.value) == "invalid_tank"
    with pytest.raises(ValueError) as exc:
        evaluate_decide(
            live, {"city": "Frankfurt", "fuel": "e10", "tank_capacity_l": 5}
        )
    assert str(exc.value) == "invalid_tank"


# --- Verdrahtung in evaluate_decide ------------------------------------------


def test_decide_carries_tank_block_without_input_noise(tank_settings):
    live = _live_with_wait_forecast(tank_settings)
    body = evaluate_decide(live, {"city": "Frankfurt", "fuel": "e10", "liters": 40})
    assert body["tank"] is None

    body = evaluate_decide(
        live,
        {
            "city": "Frankfurt",
            "fuel": "e10",
            "liters": 40,
            "tank_percent": 25,
            "tank_capacity_l": 50,
        },
    )
    assert body["tank"]["state"] == "ok"
    assert body["tank"]["range_km"] == 178.6


def test_decide_ledgers_the_forecast_calibration_ab_state(tank_settings):
    """B2: Der Ledger-Brier kennt die technische Verteilung beim Emit."""
    from app.decide import _forecast_calibration_state

    # Ein einzelnes Artefakt-Flag darf den Ledger nicht auf die PIT-Seite
    # legen; maßgeblich ist dieselbe valide Hülle wie im Modellpfad.
    assert _forecast_calibration_state({"calibrated": True}) == "raw"
    live = _live_with_wait_forecast(tank_settings, calibrated=True)
    evaluate_decide(live, {"city": "Frankfurt", "fuel": "e10", "liters": 40})
    store = load_store(tank_settings)
    snapshot = store["episodes"][0]["snapshots"][0]
    assert snapshot["forecast_calibration_state"] == "pit_24h"


def test_empty_tank_blocks_wait_recommendation_and_is_ledgered(tank_settings):
    live = _live_with_wait_forecast(tank_settings)
    # Ohne Tankstand: die Tabelle sagt „warten“ (Snapshot im Shadow-Betrieb).
    evaluate_decide(live, {"city": "Frankfurt", "fuel": "e10", "liters": 40})
    store = load_store(tank_settings)
    first_actions = [
        snap["action"] for ep in store["episodes"] for snap in ep["snapshots"]
    ]
    assert "wait" in first_actions

    # Mit leerem Tank wird dieselbe Lage als „jetzt tanken“ geführt —
    # auch vor dem M7-Gate (Physik, kein Modellwert).
    live2 = _live_with_wait_forecast(tank_settings)
    body = evaluate_decide(
        live2,
        {
            "city": "Frankfurt",
            "fuel": "e10",
            "liters": 40,
            "tank_percent": 5,
            "tank_capacity_l": 50,
        },
    )
    assert body["tank"]["state"] == "empty"
    assert body["tank"]["blocks_wait"] is True
    assert body["tank"]["message"].startswith("Warten riskant")

    store = load_store(tank_settings)
    snapshots = [
        snap
        for ep in store["episodes"]
        for snap in ep["snapshots"]
        if snap.get("tank_state")
    ]
    assert snapshots, "Tankstand muss im Ledger ankommen (Auswertbarkeit)"
    assert all(snap["action"] == "refuel_now" for snap in snapshots)
    assert all(snap["tank_state"] == "empty" for snap in snapshots)


def test_low_tank_keeps_wait_but_adds_note(tank_settings):
    live = _live_with_wait_forecast(tank_settings)
    body = evaluate_decide(
        live,
        {
            "city": "Frankfurt",
            "fuel": "e10",
            "liters": 40,
            "tank_percent": 18,
            "tank_capacity_l": 50,
        },
    )
    # 9 l ÷ 7 l/100 km ≈ 129 km → knapp (≤ 2 × Reserve), aber machbar.
    assert body["tank"]["state"] == "low"
    assert body["tank"]["blocks_wait"] is False
    assert body["tank"]["message"].startswith("Tankstand knapp")


# --- Phase 0: Hysterese-Kontextfilter -----------------------------------------
#
# Die Episode ist global (ein offenes Tagebuchkapitel), die Hysterese-
# Vorgeschichte aber nicht: Vorher las ``_previous_recommendation_action`` den
# letzten Snapshot der ersten offenen Episode **ungefiltert** — ein Stations-
# oder Sortenwechsel erbte damit den Haltebereich einer fremden Entscheidung.


def _hysteresis(body):
    return body["decision_policy"]["hysteresis"]


def test_station_switch_does_not_inherit_hysteresis_state(tank_settings):
    """Erst Alpha („warten“), dann Beta: Beta startet ohne Vorgeschichte."""
    from app.decide import _previous_recommendation_action

    live = _live_with_wait_forecast(tank_settings)
    first = evaluate_decide(
        live, {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": UID}
    )
    assert first["primary"]["station"]["id"] == UID
    store = load_store(tank_settings)
    open_episode = store["episodes"][0]
    assert open_episode["status"] in ("open", "waiting", "due")
    assert open_episode["last_snapshot"]["station_id"] == UID
    assert open_episode["last_snapshot"]["action"] == "wait"

    # Die offene Episode trägt „warten“ für Alpha — Beta darf das nicht erben.
    assert (
        _previous_recommendation_action(tank_settings, station_id=UID, fuel="e10")
        == "wait"
    )
    assert (
        _previous_recommendation_action(tank_settings, station_id=OTHER, fuel="e10")
        is None
    )

    second = evaluate_decide(
        _live_with_wait_forecast(tank_settings),
        {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": OTHER},
    )
    assert second["primary"]["station"]["id"] == OTHER
    info = _hysteresis(second)
    assert info["previous_action"] is None
    assert info["applied"] is False
    assert info["held"] is False

    # Zurück zu Alpha: Die eigene Vorgeschichte bleibt trotz der Beta-Abfrage
    # dazwischen erhalten (Rückwärtssuche im offenen Kapitel).
    third = evaluate_decide(
        _live_with_wait_forecast(tank_settings),
        {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": UID},
    )
    assert _hysteresis(third)["previous_action"] == "wait"


def test_fuel_switch_does_not_inherit_hysteresis_state(tank_settings):
    """Dieselbe Station, andere Sorte: kein geerbter Haltebereich."""
    from app.decide import _previous_recommendation_action

    live = _live_with_wait_forecast(tank_settings)
    evaluate_decide(
        live, {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": UID}
    )
    assert (
        _previous_recommendation_action(tank_settings, station_id=UID, fuel="E10")
        == "wait"
    ), "Sorte vergleicht unabhängig von Groß-/Kleinschreibung"
    assert (
        _previous_recommendation_action(tank_settings, station_id=UID, fuel="e5")
        is None
    )
    assert (
        _previous_recommendation_action(tank_settings, station_id=UID, fuel="diesel")
        is None
    )
    # Ohne Kontextangabe gibt es keine Vorgeschichte mehr (vorher: der
    # ungefilterte letzte Snapshot).
    assert _previous_recommendation_action(tank_settings) is None

    body = evaluate_decide(
        _live_with_wait_forecast(tank_settings),
        {"city": "Frankfurt", "fuel": "e5", "liters": 40, "station_id": UID},
    )
    info = _hysteresis(body)
    assert info["previous_action"] is None
    assert info["applied"] is False


def test_profile_context_separates_hysteresis_history(tank_settings):
    """Profil-Kennung trennt nur, wenn beide Seiten eines nennen."""
    from app.decide import _previous_recommendation_action

    live = _live_with_wait_forecast(tank_settings)
    evaluate_decide(
        live,
        {
            "city": "Frankfurt",
            "fuel": "e10",
            "liters": 40,
            "station_id": UID,
            "profile_id": "pendler",
        },
    )
    store = load_store(tank_settings)
    assert store["episodes"][0]["last_snapshot"]["profile_id"] == "pendler"
    # Gleiches Profil oder kein Profil auf einer Seite: vergleichbar.
    assert (
        _previous_recommendation_action(
            tank_settings, station_id=UID, fuel="e10", profile_id="pendler"
        )
        == "wait"
    )
    assert (
        _previous_recommendation_action(tank_settings, station_id=UID, fuel="e10")
        == "wait"
    )
    # Anderes benanntes Profil: eigener Kontext, keine Vorgeschichte.
    assert (
        _previous_recommendation_action(
            tank_settings, station_id=UID, fuel="e10", profile_id="familie"
        )
        is None
    )


def test_previous_action_ignores_foreign_context_in_crafted_store():
    """Reine Kontextprüfung auf einem gebauten Store (ohne LiveData)."""
    from app.decide import _same_decision_context

    snap = {"station_id": UID, "fuel": "e10", "action": "wait", "profile_id": None}
    assert _same_decision_context(snap, station_id=UID, fuel="e10", profile_id=None)
    assert not _same_decision_context(
        snap, station_id=OTHER, fuel="e10", profile_id=None
    )
    assert not _same_decision_context(snap, station_id=UID, fuel="e5", profile_id=None)
    # Ohne Station oder Sorte in der Anfrage gibt es keinen Kontext.
    assert not _same_decision_context(
        snap, station_id=None, fuel="e10", profile_id=None
    )
    assert not _same_decision_context(snap, station_id=UID, fuel=None, profile_id=None)
    # Altzeile ohne Felder: nie ein Treffer.
    assert not _same_decision_context({}, station_id=UID, fuel="e10", profile_id=None)


def test_snapshot_carries_decline_code_and_blocking_reasons(tank_settings):
    """Phase 0: Ursache je „keine Empfehlung“ landet maschinenlesbar im Ledger."""
    live = _live_with_wait_forecast(tank_settings)
    evaluate_decide(
        live, {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": UID}
    )
    evaluate_decide(
        _live_with_wait_forecast(tank_settings),
        {"city": "Frankfurt", "fuel": "e10", "liters": 40, "station_id": OTHER},
    )
    store = load_store(tank_settings)
    by_station = {
        snap["station_id"]: snap for ep in store["episodes"] for snap in ep["snapshots"]
    }
    alpha = by_station[UID]
    # Tabelle: „warten“ — keine Ablehnung, aber die Anzeige ist vor dem
    # M7-Gate gesperrt: die Kette steht als Liste am Snapshot.
    assert alpha["action"] == "wait"
    assert alpha["decline_code"] is None
    assert "m7_pending" in alpha["blocking_reasons"]
    beta = by_station[OTHER]
    # Beta hat keine Prognose: Tabellen-Code und Kettengrund stimmen überein.
    assert beta["action"] == "no_advice"
    assert beta["decline_code"] == "no_forecast"
    assert beta["blocking_reasons"][0] == "forecast_missing"
    assert beta["profile_id"] is None


def test_research_actionable_old_new_and_quantiles_share_publication(
    tank_settings, monkeypatch
):
    """Controlled paths exercise the real decision and causal simulator, not an oracle."""
    import pandas as pd

    from app.data import publication
    from app.policy_ab import evaluate_fold, summarize
    from types import SimpleNamespace

    live = _live_with_wait_forecast(tank_settings)
    path = tank_settings.runtime / "engine/current.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    forecast = bundle["forecasts"][0]
    forecast["draws_24h"] = {
        "n": 10,
        "blocks": [{"start": "2026-09-10T18:00:00Z", "end": "2026-09-10T20:00:00Z"}],
        "minima": [[1.55]] * 7 + [[1.85]] * 3,
        "quantile_25": [[1.67]] * 7 + [[1.86]] * 3,
        "quantile_50": [[1.70]] * 7 + [[1.87]] * 3,
    }
    path.write_text(json.dumps(bundle), encoding="utf-8")
    monkeypatch.setattr("app.decide._action_blocking_reasons", lambda *a, **kw: [])

    def no_write(*args, **kwargs):
        raise AssertionError("research must not write")

    monkeypatch.setattr("app.decide.record_snapshot", no_write)
    monkeypatch.setattr("app.decision_metrics.observe_decision", no_write)
    dataset = pd.DataFrame(
        [
            {
                "timestamp": pd.Timestamp(stamp),
                "station_id": UID,
                "fuel": "e10",
                "status": "open",
                "price": price,
            }
            for stamp, price in [
                ("2026-09-10T13:55:00Z", 1.689),
                ("2026-09-10T18:00:00Z", 1.60),
                ("2026-09-10T19:55:00Z", 1.78),
            ]
        ]
    )
    research = evaluate_fold(
        live=live,
        publication=publication(tank_settings),
        params={
            "city": "Frankfurt",
            "station_id": UID,
            "fuel": "e10",
            "liters": 40,
            "tank_percent": 20,
            "tank_capacity_l": 50,
        },
        origin=pd.Timestamp(NOW),
        dataset=dataset,
        fuel="e10",
    )
    arms = research["arms"]
    assert arms["legacy_risk"]["snapshot"]["action"] == "wait"
    assert arms["minimum"]["snapshot"]["action"] == "refuel_now"
    assert arms["q25"]["snapshot"]["action"] != "wait"
    assert arms["legacy_risk"]["risk"]["worst_case_saving_eur"] == 0
    assert arms["minimum"]["risk"]["worst_case_saving_eur"] < 0
    assert arms["legacy_risk"]["result"]["saving_eur"] == pytest.approx(-3.64)
    assert arms["minimum"]["result"]["saving_eur"] == 0
    fold = SimpleNamespace(day="2026-09-10", error=None, research=research)
    summary = summarize([fold], role="synthetic", samples=10)
    assert summary["risk_comparison"]["action_disagreement_count"] == 1
    assert summary["risk_comparison"]["paired_mean_delta_eur"] == pytest.approx(3.64)
    assert not summary["automatic_release"]

    changed_future = dataset.copy()
    changed_future.loc[changed_future["timestamp"] > pd.Timestamp(NOW), "price"] = 1.72
    replay = evaluate_fold(
        live=live,
        publication=publication(tank_settings),
        params={
            "city": "Frankfurt",
            "station_id": UID,
            "fuel": "e10",
            "liters": 40,
            "tank_percent": 20,
            "tank_capacity_l": 50,
        },
        origin=pd.Timestamp(NOW),
        dataset=changed_future,
        fuel="e10",
    )
    for policy in arms:
        assert replay["arms"][policy]["snapshot"] == arms[policy]["snapshot"]
    assert replay["arms"]["legacy_risk"]["result"]["saving_eur"] == pytest.approx(-1.24)
