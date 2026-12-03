"""P-Seite im Live-API-Pfad: app/pside.py (Konzept §4.1–4.3).

Reine Python-Rechnung über die veröffentlichten Draws — keine
numpy/pandas-Abhängigkeit. Alle P sind relative Häufigkeiten über dieselben
Draws; ``None`` heißt „keine Aussage“ (keine Draws / kein gestützter Block).
"""

from app.pside import (
    expected_net_saving,
    expected_saving,
    expected_window_min_price,
    p_better,
    p_lohnt,
    window_p_details,
)


def _raw(minima, block_idx):
    """Rohwert der Fenster-P — bis 0.82.0 hieß dieser Wrapper ``window_p``."""
    details = window_p_details(minima, block_idx)
    return None if details is None else details["raw"]


def test_p_better_threshold_and_none_cases():
    # θ = 1 ct: Ein Draw zählt, wenn p_jetzt − p_min ≥ 0,01. Spalte 0:
    # 1.67, 1.65, 1.60 sind ≥ 1 ct unter 1.689 → 3/4 = 0.75.
    minima = [[1.67, 1.70], [1.65, 1.71], [1.70, 1.72], [1.60, 1.73]]
    assert p_better(minima, 0, 1.689) == 0.75
    # Genau 1 ct unter dem Anker ist ein Gleichstand mit halbem Credit (O7):
    # 0.5 Credit bei zwei Draws = 0.25 statt still als Erfolg zu zählen.
    assert p_better([[1.679], [1.70]], 0, 1.689) == 0.25
    # Kein Draw unter der Schwelle → 0.0 (nicht None).
    assert p_better([[1.70], [1.71]], 0, 1.689) == 0.0
    # Ohne Draws / ohne Block / ohne Anker: keine Aussage.
    assert p_better(None, 0, 1.689) is None
    assert p_better(minima, None, 1.689) is None
    assert p_better(minima, 0, None) is None


def test_p_better_all_nan_block_is_none():
    assert p_better([[float("nan")], [float("nan")]], 0, 1.689) is None


def test_window_p_surrounding_half_window():
    # Drei Blöcke. Block 1 gewinnt, wenn sein Minimum ≤ Minimum(Block 0, Block 2).
    minima = [
        [1.60, 1.55, 1.62],  # Draw 0: Block 1 (1.55) schlägt 1.60 und 1.62 → win
        [1.50, 1.58, 1.56],  # Draw 1: Block 1 (1.58) schlägt weder 1.50 noch … → loss
    ]
    # half_hours=6 → ±3 Blöcke; hier nur 3 Blöcke, Umfeld = {0, 2}.
    assert _raw(minima, 1) == 0.5
    # Ohne Nachbarn (nur ein Block) oder ohne Draws: keine Aussage.
    assert _raw([[1.0]], 0) is None
    assert _raw(None, 0) is None
    assert _raw(minima, None) is None


def test_window_p_nan_draw_is_skipped():
    minima = [[float("nan"), float("nan"), 1.0], [1.0, 0.9, 1.1]]
    # Draw 0 übersprungen (Fenster NaN); Draw 1: 0.9 ≤ min(1.0, 1.1) → win.
    assert _raw(minima, 1) == 1.0


def test_p_lohnt_basic_netto_share():
    # netto = ref·L − alt·(L + d·c/100) − (d/v)·z. L=40, d=2 km, c=7, v=45, z=10.
    # alt=1.60 → netto = 1.70·40 − 1.60·(40+0.14) − (2/45)·10 = 68 − 64.224 − 0.444 = 3.33 > 0
    # alt=1.72 → netto = 68 − 1.72·40.14 − 0.444 = 68 − 69.04 − 0.444 < 0
    ref = [1.70, 1.70]
    alt = [1.60, 1.72]
    assert p_lohnt(ref, alt, 40.0, 2.0, 7.0, 45.0, 10.0) == 0.5
    # Kein Draw → None; ohne Liter/Tempo → None.
    assert p_lohnt(None, alt, 40.0, 2.0, 7.0, 45.0, 10.0) is None
    assert p_lohnt(ref, alt, 40.0, 2.0, 7.0, 0.0, 10.0) is None


def test_p_lohnt_nan_draws_skipped():
    ref = [1.70, float("nan")]
    alt = [1.60, 1.72]
    assert p_lohnt(ref, alt, 40.0, 2.0, 7.0, 45.0, 10.0) == 1.0


def test_window_probability_is_normalized_against_edge_baseline():
    # The first block has only three neighbours, so raw 25 % is exactly its
    # 1/(k+1) chance baseline and normalizes to 100 %, like a middle block.
    minima = [
        [1.0, 2.0, 2.0, 2.0],  # win
        [3.0, 2.0, 2.0, 2.0],  # loss
        [3.0, 2.0, 2.0, 2.0],  # loss
        [3.0, 2.0, 2.0, 2.0],  # loss
    ]
    edge = window_p_details(minima, 0)
    assert edge == {"raw": 0.25, "normalized": 1.0, "competitors": 3, "baseline": 0.25}


def test_exact_threshold_is_half_credit_in_p_side():
    # One exact 1 ct draw verifies the named O7 convention without dilution.
    assert p_better([[1.679]], 0, 1.689) == 0.5


def test_expected_saving_and_min_price_basic():
    # Minima in Spalte 0: 1.60, 1.62, 1.64, 1.66 -> Median = 1.63
    minima = [[1.60], [1.62], [1.64], [1.66]]
    # anchor = 1.70, liters = 40.0 -> (1.70 - 1.63) * 40 = 0.07 * 40 = 2.80 €
    assert expected_window_min_price(minima, 0) == 1.63
    assert expected_saving(minima, 0, 1.70, 40.0) == 2.80

    # Wenn der Median über dem Anker liegt, spart man nichts (0.0 €)
    assert expected_saving(minima, 0, 1.50, 40.0) == 0.0


def test_expected_saving_none_cases():
    minima = [[1.60], [1.62]]
    assert expected_saving(None, 0, 1.70, 40.0) is None
    assert expected_saving(minima, None, 1.70, 40.0) is None
    assert expected_saving(minima, 0, None, 40.0) is None
    assert expected_saving(minima, 0, 1.70, 0.0) is None
    assert expected_saving(minima, 0, 1.70, -10.0) is None
    assert expected_saving([[float("nan")]], 0, 1.70, 40.0) is None
    assert expected_window_min_price(None, 0) is None
    assert expected_window_min_price([[float("nan")]], 0) is None


def test_p_lohnt_conditioned_ref_price():
    # M5: Mit frischer Referenz (ref_price = 1.70) als Konstante
    alt = [1.60, 1.72]
    # alt = 1.60 -> netto 3.33 € > 0 (win)
    # alt = 1.72 -> netto < 0 (loss) -> 1/2 = 0.5
    assert p_lohnt(None, alt, 40.0, 2.0, 7.0, 45.0, 10.0, ref_price=1.70) == 0.5
    # Skalarer ref_nowcast verhält sich identisch
    assert p_lohnt(1.70, alt, 40.0, 2.0, 7.0, 45.0, 10.0) == 0.5
    # ref_price überschreibt ref_nowcast-Draws
    noisy_ref = [1.50, 1.90]
    assert p_lohnt(noisy_ref, alt, 40.0, 2.0, 7.0, 45.0, 10.0, ref_price=1.70) == 0.5


def test_expected_saving_is_clipped_median_not_arithmetic_expectation():
    # Same three minima: signed mean saving is negative, typical (median)
    # advantage is positive. The public legacy name must not redefine this.
    minima = [[1.60], [1.60], [2.00]]
    assert expected_saving(minima, 0, 1.70, 40) == 4.0
    assert sum((1.70 - row[0]) * 40 for row in minima) / 3 < 0
    # Symmetric gains/losses yield zero, not EUR 1 from a positive-part gain.
    assert expected_saving([[1.60], [1.70], [1.80]], 0, 1.70, 40) == 0.0


def test_expected_net_saving_is_signed_arithmetic_mean():
    # Phase 3 WP1: echter Erwartungswert — Mittel über alle Pfade, ohne
    # Kappung. Ein Preisanstieg zählt als negativer Nutzen (Verlust).
    minima = [[1.60], [1.60], [2.00]]
    # (0.10 + 0.10 - 0.30) * 40 / 3 = -0.10 * 40 / 3 = -1.333... -> -1.33
    assert expected_net_saving(minima, 0, 1.70, 40) == -1.33
    # Median-Variante bleibt gekappt (4.0) — beide stehen nebeneinander.
    assert expected_saving(minima, 0, 1.70, 40) == 4.0
    # Symmetrische Gewinne/Verluste: Mittel 0, Median gekappt 0.
    assert expected_net_saving([[1.60], [1.70], [1.80]], 0, 1.70, 40) == 0.0
    # Reiner Anstieg: negativ statt 0.
    assert expected_net_saving([[1.80], [1.90]], 0, 1.70, 40) == -6.0
    assert expected_saving([[1.80], [1.90]], 0, 1.70, 40) == 0.0
    # NaN/None-Draws werden übersprungen, nicht als 0 gezählt.
    assert expected_net_saving([[1.60], [float("nan")], [None]], 0, 1.70, 40) == 4.0


def test_expected_net_saving_none_cases():
    minima = [[1.60], [1.62]]
    assert expected_net_saving(None, 0, 1.70, 40.0) is None
    assert expected_net_saving(minima, None, 1.70, 40.0) is None
    assert expected_net_saving(minima, 0, None, 40.0) is None
    assert expected_net_saving(minima, 0, 1.70, 0.0) is None
    assert expected_net_saving(minima, 0, 1.70, -10.0) is None
    assert expected_net_saving([[float("nan")]], 0, 1.70, 40.0) is None
    assert expected_net_saving([[None]], 0, 1.70, 40.0) is None
