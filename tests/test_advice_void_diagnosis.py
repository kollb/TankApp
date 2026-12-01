"""AP4 — Void-Diagnose im Advice-Ledger.

Das M7-Gate zählt nur abgeschlossene, bewertbare Empfehlungen
(``outcome`` in win/loss/tie). Viele ``void``-Settlements lassen ``n``
stehen, obwohl täglich Empfehlungen laufen. Die Statistik liefert deshalb
neben ``n_void`` die Gründe (Fenster + Allzeit) und den Zeitpunkt der
letzten Abrechnung — die Lab-Diagnose erklärt damit *warum* n nicht steigt,
statt nur „n = 13“ zu zeigen.
"""

import datetime as dt

from app.feedback import compute_advice_stats

NOW = dt.datetime(2026, 9, 10, 14, 0, tzinfo=dt.timezone.utc)


def _settlement(snapshot_id, outcome, *, days_ago=0, reason=None):
    row = {
        "snapshot_id": snapshot_id,
        "episode_id": snapshot_id,
        "settled_at": (NOW - dt.timedelta(days=days_ago)).isoformat(),
        "p_emit": 1.70,
        "p_realized": None if outcome == "void" else 1.68,
        "outcome": outcome,
        "regret_eur": 0.0,
        "gate_context": {},
    }
    if reason:
        row["void_reason"] = reason
    return row


def _store(settlements):
    return {"episodes": [], "settlements": settlements, "fills": []}


def test_void_reason_counts_explain_stalled_n():
    store = _store(
        [
            _settlement("s1", "win"),
            _settlement("s2", "loss", days_ago=1),
            _settlement("s3", "void", reason="no_advice"),
            _settlement("s4", "void", reason="no_advice"),
            _settlement("s5", "void", reason="no_realized_price", days_ago=2),
            _settlement("s6", "void", reason="no_advice", days_ago=45),
        ]
    )
    stats = compute_advice_stats(store, now=NOW)
    assert stats["n"] == 2
    assert stats["n_void"] == 3
    assert stats["void_reason_counts"]["no_advice"] == 2
    assert stats["void_reason_counts"]["no_realized_price"] == 1
    # Allzeit zählt auch den Void außerhalb des 30-Tage-Fensters.
    assert stats["n_void_all"] == 4
    assert stats["void_reason_counts_all"]["no_advice"] == 3


def test_void_reason_counts_are_sorted_and_keep_unknown_rows():
    store = _store(
        [
            _settlement("s1", "void", reason="no_city"),
            _settlement("s2", "void", reason="no_advice"),
            _settlement("s3", "void", reason="no_advice"),
            # Altbestand ohne ``void_reason`` bleibt sichtbar statt zu fehlen.
            {**_settlement("s4", "void"), "void_reason": None},
        ]
    )
    stats = compute_advice_stats(store, now=NOW)
    assert list(stats["void_reason_counts"].items()) == [
        ("no_advice", 2),
        ("no_city", 1),
        ("unknown", 1),
    ]


def test_last_settled_at_is_the_newest_settlement():
    store = _store(
        [
            _settlement("s1", "win", days_ago=3),
            _settlement("s2", "win", days_ago=1),
        ]
    )
    stats = compute_advice_stats(store, now=NOW)
    assert stats["last_settled_at"] == (NOW - dt.timedelta(days=1)).isoformat()


def test_empty_ledger_reports_empty_diagnosis():
    stats = compute_advice_stats(_store([]), now=NOW)
    assert stats["void_reason_counts"] == {}
    assert stats["void_reason_counts_all"] == {}
    assert stats["last_settled_at"] is None


# --- Phase 0: ``no_advice`` nach konkreter Ursache ----------------------------
#
# Das Settlement kennt nur ``void_reason = no_advice``. Die Ursache steht am
# Snapshot: seit Schema 8 als Tabellen-Code (``decline_code``) plus die
# Sperrgründe der Freigabekette (``blocking_reasons``); Altzeilen tragen nur
# den Klartext und werden über den Text-Anker zugeordnet, sonst ``unknown``.


def _snapshot(
    snap_id,
    action,
    *,
    days_ago=0,
    decline_code=None,
    decline_reason=None,
    blocking_reasons="missing",
):
    snap = {
        "id": snap_id,
        "emitted_at": (NOW - dt.timedelta(days=days_ago)).isoformat(),
        "action": action,
        "station_id": "00000000-0000-0000-0000-000000000001",
        "fuel": "e10",
        "decline_reason": decline_reason,
        "p_source": "verteilung",
    }
    if decline_code is not None:
        snap["decline_code"] = decline_code
    if blocking_reasons != "missing":
        snap["blocking_reasons"] = blocking_reasons
    return snap


def _settle_all(snapshots, *, skip=()):
    """Void-/Win-Zeilen für alle Snapshots — die Grundgesamtheit von Schicht B.

    ``no_advice`` wird wie im Settlement-Job als ``void/no_advice`` verbucht,
    Empfehlungen als ``win``; ``settled_at`` folgt dem Emit-Tag.
    """
    rows = []
    for snap in snapshots:
        if snap["id"] in skip:
            continue
        emitted = dt.datetime.fromisoformat(snap["emitted_at"])
        days_ago = (NOW - emitted).days
        if snap["action"] == "no_advice":
            rows.append(
                _settlement(snap["id"], "void", days_ago=days_ago, reason="no_advice")
            )
        else:
            rows.append(_settlement(snap["id"], "win", days_ago=days_ago))
    return rows


def _episode(snapshots):
    return {
        "id": "ep-1",
        "status": "expired",
        "opened_at": snapshots[0]["emitted_at"],
        "closed_at": None,
        "intent": "none",
        "first_snapshot": snapshots[0],
        "last_snapshot": snapshots[-1],
        "snapshots": snapshots,
    }


def test_no_advice_reason_counts_break_down_the_sum_by_cause():
    snapshots = [
        _snapshot("a", "no_advice", decline_code="quality_gate", blocking_reasons=[]),
        _snapshot("b", "no_advice", decline_code="quality_gate", blocking_reasons=[]),
        _snapshot("c", "no_advice", decline_code="gray_zone", blocking_reasons=[]),
        _snapshot(
            "d",
            "no_advice",
            decline_code="no_forecast",
            blocking_reasons=["forecast_missing", "m7_pending"],
        ),
        # Empfehlung der Tabelle, aber Anzeige gesperrt: zählt nicht als
        # Ablehnung, wohl aber in die Sperrgründe der Freigabekette.
        _snapshot("e", "wait", blocking_reasons=["m7_pending"]),
        _snapshot("f", "wait", blocking_reasons=["price_stale", "m7_pending"]),
        # Freigegebene Empfehlung: Kette frei, keine Zählung.
        _snapshot("g", "refuel_now", blocking_reasons=[]),
        # Außerhalb des 30-Tage-Fensters: nur Allzeit.
        _snapshot(
            "h", "no_advice", decline_code="no_anchor", blocking_reasons=[], days_ago=40
        ),
        # Noch nicht abgerechnet (pending): zählt in keiner Aufschlüsselung —
        # Schicht B zählt erst nach dem Settlement, wie die Void-Liste daneben.
        _snapshot(
            "i",
            "no_advice",
            decline_code="quality_gate",
            blocking_reasons=["m7_pending"],
        ),
    ]
    store = {
        "episodes": [_episode(snapshots)],
        "settlements": _settle_all(snapshots, skip={"i"}),
        "fills": [],
    }
    stats = compute_advice_stats(store, now=NOW)

    assert list(stats["no_advice_reason_counts"].items()) == [
        ("quality_gate", 2),
        ("gray_zone", 1),
        ("no_forecast", 1),
    ]
    assert stats["no_advice_n"] == 4
    assert stats["no_advice_reason_counts_all"]["no_anchor"] == 1
    assert stats["no_advice_n_all"] == 5
    assert sum(stats["no_advice_reason_counts"].values()) == stats["no_advice_n"]

    assert list(stats["release_block_counts"].items()) == [
        ("m7_pending", 3),
        ("forecast_missing", 1),
        ("price_stale", 1),
    ]
    assert stats["release_blocked_n"] == 3
    assert stats["release_blocked_n_all"] == 3
    assert stats["release_block_unknown_n"] == 0
    # Exakte Zerlegung der Void-Zeile ``no_advice`` — Fenster und Allzeit.
    assert stats["void_reason_counts"] == {"no_advice": 4}
    assert stats["no_advice_n"] == stats["void_reason_counts"]["no_advice"]
    assert stats["no_advice_n_all"] == stats["void_reason_counts_all"]["no_advice"]


def test_no_advice_legacy_rows_map_text_anchor_or_stay_unknown():
    snapshots = [
        _snapshot(
            "a",
            "no_advice",
            decline_reason=(
                "Keine klare Empfehlung — Prognose derzeit unsicher "
                "(7-Tage-Intervallquote außerhalb Toleranz). Tank nach Bedarf."
            ),
        ),
        _snapshot(
            "b",
            "no_advice",
            decline_reason="Warte-Signal zu unsicher (P ≈ 52 %) — kein Advice, Preise bleiben unverfälscht.",
        ),
        _snapshot(
            "c",
            "no_advice",
            decline_reason=(
                "Preislage unentschieden — weder Warten noch Sofort-Tanken hat "
                "einen Vorsprung. Die App rät nicht."
            ),
        ),
        _snapshot(
            "d",
            "no_advice",
            decline_reason="Kein Fenster mehr vor deinem spätesten Tankzeitpunkt (10.09. 18:00 Uhr) — tank jetzt nach Bedarf.",
        ),
        _snapshot("e", "no_advice", decline_reason="Irgendein alter Freitext."),
        _snapshot("f", "no_advice"),
        # Code schlägt Text: ein gespeicherter Code gewinnt gegen den Anker.
        _snapshot(
            "g",
            "no_advice",
            decline_code="no_anchor",
            decline_reason="Keine Prognose verfügbar — Empfehlung erst mit Modelldaten.",
        ),
        # Unbekannter Code fällt auf den Text-Anker zurück.
        _snapshot(
            "h",
            "no_advice",
            decline_code="erfunden",
            decline_reason="Keine Prognose verfügbar — Empfehlung erst mit Modelldaten.",
        ),
    ]
    # Eine Void-Zeile, deren Snapshot nicht mehr im Store liegt (Archiv/
    # Bereinigung): bleibt ``unknown`` — nichts wird aus dem Settlement geraten.
    settlements = _settle_all(snapshots) + [
        _settlement("vanished", "void", reason="no_advice")
    ]
    store = {"episodes": [_episode(snapshots)], "settlements": settlements, "fills": []}
    stats = compute_advice_stats(store, now=NOW)
    assert stats["no_advice_reason_counts"] == {
        "unknown": 3,
        "gray_zone": 2,
        "no_anchor": 1,
        "no_forecast": 1,
        "no_window": 1,
        "quality_gate": 1,
    }
    assert list(stats["no_advice_reason_counts"])[:2] == ["unknown", "gray_zone"]
    assert stats["no_advice_n"] == stats["void_reason_counts"]["no_advice"] == 9
    # Altzeilen ohne ``blocking_reasons`` sind „unbekannt“, nicht „frei“ —
    # ebenso die Zeile ohne Snapshot.
    assert stats["release_block_counts"] == {}
    assert stats["release_blocked_n"] == 0
    assert stats["release_block_unknown_n"] == len(snapshots) + 1


def test_empty_ledger_reports_empty_no_advice_breakdown():
    stats = compute_advice_stats(_store([]), now=NOW)
    assert stats["no_advice_reason_counts"] == {}
    assert stats["no_advice_reason_counts_all"] == {}
    assert stats["no_advice_n"] == 0
    assert stats["release_block_counts"] == {}
    assert stats["release_blocked_n"] == 0
    assert stats["release_block_unknown_n"] == 0


def test_store_migration_v7_to_v8_reconstructs_codes_without_guessing():
    from app.feedback import FEEDBACK_SCHEMA_VERSION, migrate_store

    legacy = {
        "schema_version": 7,
        "episodes": [
            _episode(
                [
                    _snapshot(
                        "a",
                        "no_advice",
                        decline_reason="Kein aktueller Preis für diese Station — ohne Anker keine Empfehlung.",
                    ),
                    _snapshot("b", "no_advice", decline_reason="Unbekannter Satz."),
                    _snapshot("c", "wait"),
                ]
            )
        ],
        "settlements": [],
        "fills": [],
    }
    store = migrate_store(legacy)
    assert store["schema_version"] == FEEDBACK_SCHEMA_VERSION == 8
    a, b, c = store["episodes"][0]["snapshots"]
    assert a["decline_code"] == "no_anchor"
    assert b["decline_code"] is None
    assert c["decline_code"] is None
    for snap in (a, b, c):
        assert snap["blocking_reasons"] is None
        assert snap["profile_id"] is None
    # first_/last_snapshot sind dieselben Objekte oder gleich migriert.
    assert store["episodes"][0]["last_snapshot"]["decline_code"] is None
    assert store["episodes"][0]["first_snapshot"]["decline_code"] == "no_anchor"
    # Idempotent: ein zweiter Lauf ändert nichts.
    assert migrate_store(store) == store
