"""0.92.1: P, Abrechnung und Replay beantworten dieselbe Frage.

Vor diesen Tests lag die Abrechnung neben der Wahrscheinlichkeit: Ein perfekt
kalibriertes Modell bestand das M7-Gate bei ``wait`` nie. Alle Daten hier sind
synthetisch — sie prüfen die Rechnung, nicht die Güte des echten Modells.
"""

from __future__ import annotations

import datetime as dt
from math import erf

import numpy as np
import pandas as pd
import pytest

import test_a70_release_blocker as a70
import test_b5_replay_calibration as b5
from app.data import LiveData
from app.decision_event import event_outcome, window_minimum
from app.feedback import (
    FEEDBACK_MAX_BYTES,
    _gate_stats_for_rows,
    _settle_one_snapshot,
    compute_advice_stats,
    gate_row_from,
    load_store,
    record_snapshot,
    settle_snapshots,
    shadow_statistics,
)
from app.pside import p_better
from engine.calibration import MIN_CALIBRATED_PICP, assess_candidate, candidate_accepted

UTC = dt.timezone.utc
decide_settings = a70.settings  # Fixture unter eigenem Namen
STATION = "00000000-0000-4000-8000-000000000001"


class _Series:
    """Livequelle mit einem festen Preisverlauf."""

    def __init__(self, points):
        self.points = [
            {
                "timestamp": stamp.isoformat(),
                "price": price,
                "status": "closed" if price is None else "open",
            }
            for stamp, price in points
        ]

    def series(self, _station, _city, _fuel, hours):
        return {"points": self.points}


# --- Aufgabe 1: ein Ereignis für P und Abrechnung -----------------------------


def _perfect_wait_cases(n: int, seed: int = 20260923):
    """``wait`` nach 12 Uhr; das Modell kennt die wahre Verteilung.

    Der Preis fällt nach der Mittagserhöhung in Schritten von 1 ct, auch noch
    nach dem Fensterende. Die Tagesstärke wechselt, damit P streut.
    """
    rng = np.random.default_rng(seed)
    slots = 48  # 14:00 bis 18:00 im 5-Minuten-Raster
    window = slice(12, 24)  # Fenster 15:00–15:55
    for index in range(n):
        emitted = dt.datetime(2026, 7, 1, 12, tzinfo=UTC) + dt.timedelta(days=index)
        rate = rng.uniform(0.01, 0.16)

        def paths(count):
            drops = rng.random((count, slots)) < rate
            return 1.80 - 0.01 * np.cumsum(drops, axis=1)

        minima = paths(400)[:, window].min(axis=1)
        p = p_better([[value] for value in minima.tolist()], 0, 1.80)
        truth = paths(1)[0]
        yield (
            {
                "id": f"s{index}",
                "emitted_at": emitted.isoformat(),
                "action": "wait",
                "station_id": STATION,
                "city": "Stadt",
                "fuel": "e10",
                "price_now": 1.80,
                "window_start": (emitted + dt.timedelta(minutes=60)).isoformat(),
                "window_end": (emitted + dt.timedelta(minutes=115)).isoformat(),
                "expected_min_price": 1.78,
                "p_besser": p,
                "p_correct": p,
                "p_source": "verteilung",
                "gate_context": dict(b5.CTX),
            },
            [
                (emitted + dt.timedelta(minutes=5 * slot), round(float(price), 3))
                for slot, price in enumerate(truth)
            ],
        )


def test_perfect_model_on_wait_after_noon_passes_the_gate():
    """n = 400, nur ``wait`` nach 12 Uhr: Bias ~0, Steigung ~1, volle Freigabe."""
    rows, old_rows = [], []
    for snap, points in _perfect_wait_cases(400):
        settled_at = dt.datetime.fromisoformat(snap["window_end"]) + dt.timedelta(
            hours=3
        )
        settlement = _settle_one_snapshot(
            {"settlements": []},
            {"id": "ep"},
            snap,
            settled_at,
            settled_at.isoformat(),
            _Series(points),
        )
        row = gate_row_from(snap, settlement)
        assert row is not None
        rows.append(row)
        # Gegenprobe: das alte Fenster mit 60 Minuten Nachlauf.
        start = dt.datetime.fromisoformat(snap["window_start"])
        end = dt.datetime.fromisoformat(snap["window_end"])
        late = window_minimum(
            [(stamp, price, True) for stamp, price in points],
            start,
            end + dt.timedelta(minutes=60),
        )
        outcome = event_outcome("wait", 1.80, late, snapshot=snap)[0]
        old_rows.append(gate_row_from(snap, {**settlement, "outcome": outcome}))

    stats = _gate_stats_for_rows(dict(b5.CTX), rows, n_all=len(rows))
    assert stats["gate_n"] == 400
    assert abs(stats["gate_bias"]) < 0.03
    assert stats["gate_reliability_slope"] == pytest.approx(1.0, abs=0.1)
    assert stats["gate_bias_ok"] and stats["gate_reliability_ok"]
    assert stats["gate_skill_ok"] and stats["calibrated"]
    # Mit dem alten Nachlauf fiele dasselbe Modell durch: 5 Punkte Bias.
    old = _gate_stats_for_rows(dict(b5.CTX), old_rows, n_all=len(old_rows))
    assert old["gate_bias"] > 0.04
    assert old["gate_bias_ok"] is False and old["calibrated"] is False


@pytest.mark.parametrize(
    ("low", "wait", "now"),
    [(1.780, "win", "loss"), (1.790, "tie", "tie"), (1.795, "loss", "win")],
)
def test_wait_and_refuel_now_are_exact_complements(low, wait, now):
    """Gleiche Schwelle θ = 1 ct, keine neutrale Zone dazwischen."""
    assert event_outcome("wait", 1.80, low)[0] == wait
    assert event_outcome("refuel_now", 1.80, low)[0] == now
    credit = {"win": 1.0, "tie": 0.5, "loss": 0.0}
    assert p_better([[low]], 0, 1.80) == credit[wait]


# --- Aufgabe 2: Replay zu mehreren Uhrzeiten ----------------------------------


def _falling_market(days: int, start: str, seed: int = 5) -> pd.DataFrame:
    """Erhöhung um 12 Uhr, danach fallende Preise — das deutsche Tagesmuster."""
    rng = np.random.default_rng(seed)
    first = pd.Timestamp(start, tz="Europe/Berlin")
    index = pd.date_range(first, first + pd.DateOffset(days=days), freq="5min")[:-1]
    hours = np.asarray(index.hour)
    noon = (hours == 12) & (np.asarray(index.minute) == 0)
    frames = []
    for station in range(2):
        price, prices = 173, []
        for at_noon in noon:
            if at_noon:
                price = max(price, 177 + station + int(rng.integers(-1, 2)))
            elif rng.random() < 0.032:
                price -= 1
            prices.append(price / 100)
        frames.append(
            pd.DataFrame(
                {
                    "timestamp": index,
                    "city": "Replay-Stadt",
                    "station_id": f"{seed:08x}-0000-4000-8000-{station:012d}",
                    "station_name": f"R{station}",
                    "fuel": "E10",
                    "price": prices,
                    "status": np.where(hours >= 6, "open", "closed"),
                    "source": "history",
                }
            )
        )
    frame = pd.concat(frames, ignore_index=True)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    return frame


def test_replay_decides_four_times_a_day_with_one_fit(tmp_path, monkeypatch):
    """08/13/17/20 Uhr, beide Aktionen, aber nur ein Modell je Tag."""
    import app.refresh
    from app.replay_job import RUN_BREAKDOWN_FIELDS, run_replay_job
    from engine.config import Config

    cfg = Config(train_days=35, min_train_days=28, bootstrap_samples=100, seed=11)
    monkeypatch.setattr("app.refresh.engine_config", lambda _settings: cfg)
    fits = []
    refresh = app.refresh.refresh
    monkeypatch.setattr(
        app.refresh,
        "refresh",
        lambda *args, **kwargs: (fits.append(1), refresh(*args, **kwargs))[1],
    )
    data = _falling_market(42, "2026-06-01")
    settings = b5._settings(tmp_path)
    result = run_replay_job(
        settings,
        from_date="2026-07-07",
        to_date="2026-07-10",
        dataset=data,
        settings_factory=b5._factory(data),
        cfg=cfg,
        calibrate=False,
        today=dt.date(2026, 11, 29),
    )
    assert result["errors"] == []
    assert set(RUN_BREAKDOWN_FIELDS) <= set(result)
    assert result["decision_hours"] == ["08:00", "13:00", "17:00", "20:00"]
    assert result["decisions"] == 16
    # Ein Fit je Tag; ein zweiter nur, wenn die Kurve abgenommen wurde.
    assert len(fits) <= 4 + 4 * bool(result["evidence_by_mode"].get("pit_24h"))

    totals: dict[str, int] = {}
    for counts in result["decisions_by_hour"].values():
        assert sum(counts.values()) == 4
        for action, count in counts.items():
            totals[action] = totals.get(action, 0) + count
    assert totals.get("wait", 0) >= 3
    assert totals.get("refuel_now", 0) >= 3

    entries = load_store(settings)["replay"]["settlements"]
    raw = [e for e in entries if e["gate_context"]["calibration_mode"] == "raw"]
    assert len({e["id"] for e in entries}) == len(entries)
    assert {e["replay_day"] for e in raw} == {f"2026-07-{d:02d}" for d in range(7, 11)}
    hours = result["calibration_by_hour"]["raw"]
    assert sum(row["n"] for row in hours.values()) == len(raw)

    # Mehrere Messungen eines Tages bilden **einen** Block im Bootstrap.
    rows = [gate_row_from(e["snapshot"], e) for e in raw]
    stats = _gate_stats_for_rows(raw[0]["gate_context"], rows, n_all=len(rows))
    assert stats["n_day_blocks"] == 4 < len(rows)
    assert stats["gate_n_effective"] <= 4


def test_replay_job_keeps_reports_without_a_price(tmp_path, monkeypatch):
    """Wie im Betrieb zählt die letzte Meldung, auch wenn sie keinen Preis trägt."""
    import app.replay_job as job
    from engine.config import Config

    data = _falling_market(3, "2026-07-01")
    data.loc[data["status"] == "closed", "price"] = None
    gap = data.index[data["status"] == "open"][0]
    data.loc[gap, "price"] = None
    seen = {}

    def fold(**kwargs):
        seen["data"] = kwargs["dataset"]
        raise RuntimeError("genügt")

    monkeypatch.setattr(job, "run_fold", fold)
    with pytest.raises(RuntimeError, match="genügt"):
        job.run_replay_job(
            b5._settings(tmp_path),
            from_date="2026-07-02",
            to_date="2026-07-02",
            dataset=data,
            settings_factory=b5._factory(data),
            cfg=Config(),
            calibrate=False,
            today=dt.date(2026, 11, 29),
        )
    unpriced = seen["data"].loc[seen["data"]["price"].isna()]
    assert set(unpriced["status"]) == {"open", "closed"}
    assert len(unpriced) == int(data["price"].isna().sum())


@pytest.mark.parametrize(
    ("status", "price", "expected"),
    [("closed", None, None), ("open", None, None), ("open", 1.77, 1.77)],
)
def test_replay_price_now_is_the_last_report_not_the_last_price(
    decide_settings, status, price, expected
):
    """Um 19:50 geschlossen: um 20:00 gibt es keinen Preis, also keinen Rat."""
    from app.replay import _last_prices

    station = a70._evidence_row()["station_id"]
    when = pd.Timestamp("2026-09-10T18:00", tz="UTC")
    reports = pd.DataFrame(
        {
            "timestamp": [when - pd.Timedelta(minutes=m) for m in (15, 10)],
            "station_id": station,
            "city": a70._evidence_row()["city"],
            "status": ["open", status],
            "price": [1.80, price],
        }
    )
    live = LiveData(
        decide_settings,
        query=lambda *_a, **_k: _last_prices(reports, [station], when, "e10"),
        clock=lambda: when.to_pydatetime(),
    )
    rows = [r for r in live.stations("e10")["stations"] if r["station_id"] == station]
    assert [row["price"] for row in rows] == [expected]


@pytest.mark.parametrize("status", [None, float("nan"), "", " Open ", "OPEN"])
def test_settlement_reads_the_status_like_the_engine(status):
    from app.replay import _settlement_truth

    data = pd.DataFrame(
        {
            "timestamp": pd.date_range("2026-07-01", periods=2, freq="5min", tz="UTC"),
            "station_id": "a",
            "status": [status, "closed"],
            "price": [1.70, 1.60],
        }
    )
    prices = _settlement_truth(data, "a")
    assert prices.iloc[0] == 1.70 and np.isnan(prices.iloc[1])


def test_lab_protocol_carries_the_figures_per_hour(tmp_path, monkeypatch):
    """Der Probelauf wird im Labor beurteilt; dort fehlten die Uhrzeiten."""
    import app.replay_job as job
    from app.data import public_job

    breakdown = {name: {"08:00": 1} for name in job.RUN_BREAKDOWN_FIELDS}
    monkeypatch.setattr(
        job, "run_replay_job", lambda *_a, **_k: {"status": "ok", **breakdown}
    )
    settings = b5._settings(tmp_path)
    settings.runtime.mkdir(parents=True, exist_ok=True)
    job.start_replay(settings, from_date="2026-11-22", wait=True)
    run = public_job(settings, "replay")["runs"][-1]
    assert {name: run.get(name) for name in breakdown} == breakdown
    assert {"decisions_by_hour", "calibration_by_hour", "gray_zone_shadow"} <= set(run)


def test_repeated_measurements_of_a_day_do_not_narrow_the_interval():
    """Vier gleiche Zeilen je Tag sind ein Beleg, nicht vier."""
    once = [
        gate_row_from(entry["snapshot"], entry) for entry in b5._informative_entries(60)
    ]
    single = _gate_stats_for_rows(dict(b5.CTX), once, n_all=60)
    repeated = _gate_stats_for_rows(dict(b5.CTX), once * 4, n_all=240)
    assert repeated["gate_n"] == 4 * single["gate_n"]
    assert repeated["gate_n_effective"] == single["gate_n_effective"] == 60
    for field in ("gate_bias_ci", "gate_reliability_slope_ci"):
        assert repeated[field] == pytest.approx(single[field], abs=0.01)


def test_full_backfill_keeps_the_store_readable(tmp_path):
    """265 Tage × 4 Uhrzeiten × 2 Kohorten passen in den Live-Speicher."""
    from types import SimpleNamespace

    from app.replay_job import REPLAY_MAX_SETTLEMENTS, evidence_entry, record_evidence

    settings = b5._settings(tmp_path)
    snapshot = {
        **b5._replay_entry("2026-07-01", 0.7, "win")["snapshot"],
        # Das trägt der echte Snapshot zusätzlich: rund 1,5 KB für die Kachel.
        "benefit_contract": {"text": "x" * 1400},
        "gate_context": {**b5.CTX, "model_contract": "m" * 100},
    }
    entries = []
    for index in range(2120):
        day = dt.date(2026, 4, 1) + dt.timedelta(days=index // 8)
        fold = SimpleNamespace(
            day=day.isoformat(),
            origin=f"{day}T06:00:00+00:00",
            evidence=None,
            data_quality="voll",
            model_contract="m" * 100,
        )
        evidence = {
            "snapshot": {**snapshot, "station_id": f"{index:036d}"},
            "decided_at": f"{day}T06:00:00+00:00",
            "p_emit": 1.8,
            "p_realized": 1.78,
            "saving_ct": 2.0,
            "outcome": "win",
        }
        entries.append(evidence_entry(fold, evidence=evidence))
    assert "benefit_contract" not in entries[0]["snapshot"]
    old = {**b5._replay_entry("2026-12-01", 0.7, "win"), "settlement_contract": "alt"}
    old = [{**old, "id": f"alt-{index}"} for index in range(800)]
    record_evidence(settings, old)
    record_evidence(settings, entries)
    kept = load_store(settings)["replay"]["settlements"]
    assert len(kept) == REPLAY_MAX_SETTLEMENTS
    # Beim Kürzen weichen zuerst Zeilen, die das Gate nicht mehr zählt.
    assert sum(1 for entry in kept if entry["settlement_contract"] != "alt") == 2120
    size = (settings.runtime / "feedback" / "store.json").stat().st_size
    assert size < 0.7 * FEEDBACK_MAX_BYTES


# --- Aufgabe 3: Grauzone nur im Schatten --------------------------------------

EMIT = dt.datetime(2026, 9, 10, 10, 0, tzinfo=UTC)


def _gray(at: dt.datetime, p: float = 0.52, **extra) -> dict:
    return {
        "emitted_at": at.isoformat(),
        "action": "no_advice",
        "decline_code": "gray_zone",
        "decline_reason": f"Preislage unentschieden ({p:.0%}).",
        "shadow_p_wait": p,
        "city": "Frankfurt",
        "fuel": "e10",
        "station_id": STATION,
        "price_now": 1.80,
        "window_start": "2026-09-10T15:00:00+00:00",
        "window_end": "2026-09-10T15:55:00+00:00",
        "window_block_start": "2026-09-10T15:00:00+00:00",
        **extra,
    }


def _record(settings, snapshot):
    at = dt.datetime.fromisoformat(snapshot["emitted_at"])
    record_snapshot(settings, snapshot, clock=lambda: at)


def test_gray_zone_is_scored_in_the_shadow_without_a_live_recommendation(tmp_path):
    settings = b5._settings(tmp_path)
    _record(settings, _gray(EMIT, 0.52))
    # Eine Stunde später: dieselbe Messung. Nach zwei Stunden: eine neue.
    _record(settings, _gray(EMIT + dt.timedelta(minutes=60), 0.53))
    _record(settings, _gray(EMIT + dt.timedelta(minutes=120), 0.55))
    # Ablehnung ohne prüfbare Aussage: bleibt „keine Empfehlung“.
    _record(
        settings,
        _gray(
            EMIT + dt.timedelta(minutes=130),
            decline_code="no_forecast",
            decline_reason="Keine Prognose.",
            shadow_p_wait=None,
        ),
    )
    now = EMIT + dt.timedelta(hours=9)
    prices = _Series(
        [
            (EMIT + dt.timedelta(minutes=5 * i), 1.80 if i < 65 else 1.77)
            for i in range(90)
        ]
    )
    settle_snapshots(settings, live_data=prices, clock=lambda: now)

    store = load_store(settings)
    gray = [s for s in store["settlements"] if s.get("void_reason") == "gray_zone"]
    assert [s["outcome"] for s in gray] == ["void", "void"]
    assert [(s["shadow"]["p"], s["shadow"]["outcome"]) for s in gray] == [
        (0.52, "win"),
        (0.55, "win"),
    ]
    stats = compute_advice_stats(store, now=now)
    assert stats["void_reason_counts"] == {"gray_zone": 2, "no_advice": 1}
    # „Nicht bewertbar“ zählt die Grauzone nicht mit, das Gate auch nicht.
    assert stats["n_void"] == 1
    assert stats["n"] == 0 and stats["gate_n"] == 0
    assert stats["gray_zone_shadow"] == {
        "n": 2,
        "unscored": 0,
        "mean_p": 0.535,
        "wait_paid_rate": 1.0,
        "bias": 0.465,
        "brier": 0.2164,
    }

    # Im Tagebuch steht die Ablehnung einmal, im Wochenrückblick gar nicht.
    diary = LiveData(settings, query=lambda *_: [], clock=lambda: now).diary()
    assert [row["void_reason"] for row in diary["entries"]].count("gray_zone") == 1
    assert diary["settled_total"] == 2
    from app.recap import _outcome_counts

    assert _outcome_counts(store, now)["total"] == 1


def test_decision_in_the_gray_zone_gives_no_advice_but_keeps_its_probability(
    decide_settings,
):
    """Der Nutzer sieht keine Empfehlung, die Wahrscheinlichkeit wird geprüft."""
    from app.decide import evaluate_decide

    row = a70._evidence_row()
    # Preis jetzt 1,689: Zwei von vier Pfaden fallen im Fenster deutlich.
    row["draws_24h"]["minima"] = [[low, 1.71, 1.72] for low in (1.60, 1.61, 1.70, 1.72)]
    a70._publish(decide_settings, row)
    seen: dict = {}
    body = evaluate_decide(
        a70._live(decide_settings),
        dict(a70.CITY_PARAMS),
        on_snapshot=lambda _store, ep: seen.update(ep["last_snapshot"]),
    )
    assert body["primary"]["action"] == "no_advice"
    assert body["decision_ready"] is False
    assert seen["action"] == "no_advice" and seen["decline_code"] == "gray_zone"
    assert seen["shadow_p_wait"] == 0.5
    assert seen["price_now"] and seen["window_start"] and seen["window_end"]


def test_gray_zone_waits_for_the_window_and_names_missing_prices(tmp_path):
    settings = b5._settings(tmp_path)
    _record(settings, _gray(EMIT))
    settle_snapshots(
        settings, live_data=_Series([]), clock=lambda: EMIT + dt.timedelta(hours=2)
    )
    assert load_store(settings)["settlements"] == []
    late = EMIT + dt.timedelta(days=9)
    settle_snapshots(settings, live_data=_Series([]), clock=lambda: late)
    (row,) = load_store(settings)["settlements"]
    assert row["void_reason"] == "gray_zone"
    assert "outcome" not in row["shadow"] and row["shadow"]["void_reason"]
    stats = compute_advice_stats({**load_store(settings)}, now=late)
    assert stats["gray_zone_shadow"]["n"] == 0
    assert stats["gray_zone_shadow"]["unscored"] == 1
    assert stats["gray_zone_shadow"]["mean_p"] is None


def test_gray_zone_without_probability_stays_plain_no_advice(tmp_path):
    """Altbestand vor 0.92.1 trägt keine Wahrscheinlichkeit — nichts zu prüfen."""
    settings = b5._settings(tmp_path)
    _record(settings, _gray(EMIT, shadow_p_wait=None))
    now = EMIT + dt.timedelta(hours=9)
    settle_snapshots(settings, live_data=_Series([]), clock=lambda: now)
    assert [s["void_reason"] for s in load_store(settings)["settlements"]] == [
        "no_advice"
    ]


def test_lasting_gray_zone_keeps_the_store_small(tmp_path):
    """Offene Anzeige, zwei Tage im 5-Minuten-Takt: 90 Tage bleiben unter 4 MB."""
    settings = b5._settings(tmp_path)
    path = settings.runtime / "feedback" / "store.json"
    sizes = []
    for poll in range(2 * 288):
        at = EMIT + dt.timedelta(minutes=5 * poll)
        window = {
            name: (at + dt.timedelta(hours=8)).replace(minute=0).isoformat()
            for name in ("window_start", "window_end")
        }
        block = at.replace(hour=at.hour // 6 * 6, minute=0).isoformat()
        contract = {"text": "x" * 1400}
        _record(
            settings,
            _gray(at, benefit_contract=contract, window_block_start=block, **window),
        )
        if poll % 288 == 287:
            sizes.append(path.stat().st_size)
    assert (sizes[1] - sizes[0]) * 90 < 4_000_000 < FEEDBACK_MAX_BYTES
    snaps = [s for e in load_store(settings)["episodes"] for s in e["snapshots"]]
    assert [bool(s["benefit_contract"]) for s in snaps[:3]] == [True, False, False]


def test_gray_zone_of_another_fuel_is_its_own_diary_entry(tmp_path):
    settings = b5._settings(tmp_path)
    for minutes, fuel in ((0, "e10"), (5, "diesel"), (130, "diesel")):
        _record(settings, _gray(EMIT + dt.timedelta(minutes=minutes), fuel=fuel))
    snaps = [s for e in load_store(settings)["episodes"] for s in e["snapshots"]]
    assert [(s["fuel"], s["shadow_repeat"]) for s in snaps] == [
        ("e10", False),
        ("diesel", False),
        ("diesel", True),
    ]


def test_shadow_statistics_compare_prediction_and_outcome():
    result = shadow_statistics(
        [(0.5, "win"), (0.5, "loss"), (0.6, "tie"), (0.4, None), (None, "win")]
    )
    assert (result["n"], result["unscored"]) == (3, 2)
    assert result["wait_paid_rate"] == 0.5
    assert result["bias"] == pytest.approx(0.5 - 1.6 / 3, abs=1e-4)


def test_replay_scores_the_gray_zone_but_keeps_it_out_of_the_evidence():
    from app.replay import fold_evidence

    snap = {**_gray(EMIT), "id": "g"}
    times = pd.date_range(EMIT, periods=90, freq="5min")
    truth = pd.Series([1.80] * 65 + [1.795] * 25, index=times)
    evidence = fold_evidence(
        snap, pd.Timestamp(EMIT), {STATION: truth}, observed_through=times[-1]
    )
    assert evidence["reason"] == "gray_zone"
    assert "snapshot" not in evidence and "outcome" not in evidence
    assert (evidence["shadow"]["p"], evidence["shadow"]["outcome"]) == (0.52, "loss")


# --- Aufgabe 4: absolute Untergrenze der Kalibrierung -------------------------


def _undercovering(seed: int):
    """Halb so breite Rohpfade wie nötig, 21 Tage mit Tagesfehler."""
    rng = np.random.default_rng(seed)
    pits, origins = [], []
    for day in range(21):
        truth = 0.6 * rng.normal() + 0.8 * np.repeat(rng.normal(size=24), 9)
        pits += [0.5 * (1 + erf(value / 0.5 / 2**0.5)) for value in truth]
        origins += [f"2026-08-{day + 1:02d}T10:00:00+00:00"] * len(truth)
    return pits, origins


def test_curve_covering_77_percent_is_rejected_even_if_raw_is_worse():
    curve = assess_candidate(*_undercovering(112))
    checks = curve["validation"]
    # Alles andere stimmt: besser als roh, Skill belegt, innere Quantile passen.
    assert checks["raw_picp95"] < 0.60
    assert checks["calibrated_picp95"] == pytest.approx(0.77, abs=0.01)
    assert checks["inner_quantiles_in_band"] and checks["holdout_skill_proven"]
    assert checks["min_calibrated_picp95"] == MIN_CALIBRATED_PICP == 0.90
    assert checks["picp_release_gate"] is False
    assert curve["status"] == "rejected_validation"


def test_curves_accepted_before_the_floor_are_not_activated():
    """Auf der Platte liegen Kurven, die ohne Untergrenze abgenommen wurden."""
    curve = {**assess_candidate(*_undercovering(112)), "status": "accepted"}
    assert candidate_accepted({"24h": curve}) is False
    good = {**curve["validation"], "calibrated_picp95": 0.91}
    assert candidate_accepted({"24h": {**curve, "validation": good}}) is True
