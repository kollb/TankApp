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
