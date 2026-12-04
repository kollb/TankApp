# A/B-Backtest: Niveau-Lücke (A) gegen Niveau-entkoppelt (B)

> Stand: 04.12.2026 · App-Version 0.87.0 · Phase 2, gepaarter A/B-Lauf (erzeugt von `data-tools/ab_backtest.py`)

## Inhaltsverzeichnis

- [Abnahme](#abnahme)
- [Horizont +1h](#horizont-1h)
- [Horizont +3h](#horizont-3h)
- [Horizont +6h](#horizont-6h)
- [Horizont +12h](#horizont-12h)
- [Lesart](#lesart)

- Datensatz: `synthetic` — deterministischer Testmarkt (42-Tage-Form, Tagesniveau-Random-Walk, 12-Uhr-Sprünge, Stationsrauschen) — kein Echt-Daten-Nachweis
- Station: `Testmarkt` / `E10` (`synthetic-1`)
- Holdout: 28 Tage (2026-06-15 – 2026-07-12), 3 Ursprünge je Tag (08:30, 12:30, 15:30 Ortszeit)
- Trainingsfenster je Ursprung: 42 Tage, streng vor dem Ursprung; Bootstrap 300 Ziehungen, Seed 7
- Punkte je Variante: 280 (28 Tage), davon 70 Punkte an Kalendertagen mit Niveauwechsel und 43 an Ursprüngen, an denen der Wechsel **vor** dem Ursprung sichtbar war
- Niveauwechsel-Label: point-in-time — Median des letzten 2.0-h-Fensters vor dem Ursprung gegen den Median des Fensters 8.0–10.0 h davor; Schwelle 3.0 ct/L

## Abnahme

**Modell B als Standard: ja**

Begründung: Abnahmekriterium erfüllt

| Kriterium | Ergebnis |
|---|---|
| Signed Bias und MAE an Niveauwechsel-Ursprüngen | ja |
| PICP95 nicht schlechter (±1.00 pp) | ja |
| Ereignis-Brier nicht schlechter (+0.005) | ja |

Das erste Kriterium wird je Horizont auf Niveauwechsel-Ursprüngen geprüft; Signifikanz (95-%-Block-KI ohne 0 in Richtung B) wird auf den primären Horizonten verlangt, auf den sekundären genügt „nicht schlechter“.

| Horizont | Rolle | Tagesblöcke | Evidenz | Kriterium erfüllt |
|---|---|---|---|---|
| +1h | primary | 7 | sufficient | ja |
| +3h | primary | 7 | sufficient | ja |
| +6h | primary | 7 | sufficient | ja |
| +12h | secondary | 7 | sufficient | ja |

Paarweise Differenzen sind **B − A** je Ursprungstag (Block-Bootstrap, 95 %). Negative Werte bedeuten: B ist besser (kleinerer Fehler).

## Horizont +1h

- Punkte: 84 (12 an Niveauwechsel-Ursprüngen, 21 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | -2.03 | -0.66 |
| MAE (ct/L) | 2.46 | 1.06 |
| Preisänderungs-MAE (ct/L) | 2.83 | 0.29 |
| Pinball τ=0,5 (ct/L) | 1.23 | 0.53 |
| Pinball τ=0,75 (ct/L) | 1.74 | 0.70 |
| WIS (ct/L) | 1.10 | 0.80 |
| PICP95 (%) | 100.00 | 100.00 |
| sharpness95 (ct/L) | 14.38 | 14.28 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.27 | 0.23 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.18 | 0.19 |
| Netto-Ersparnis (ct/L) | 0.40 | 0.40 |
| Regret (ct/L) | 0.31 | 0.31 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -1.40 [-2.09; -0.77] | -3.09 [-4.27; -1.76] | -3.56 [-4.48; -2.67] |
| Signed Bias | +1.38 [+0.62; +2.15] | +3.13 [+1.79; +4.30] | +3.59 [+2.69; +4.51] |
| MAE | -1.40 [-2.09; -0.77] | -3.09 [-4.27; -1.76] | -3.56 [-4.48; -2.67] |
| Preisänderungs-MAE | -2.54 [-3.10; -1.98] | -2.33 [-3.29; -1.52] | -2.70 [-3.50; -2.02] |
| WIS | -0.29 [-0.43; -0.17] | -0.64 [-0.91; -0.36] | -0.73 [-0.93; -0.54] |
| Netto-Ersparnis | -0.00 [-0.13; +0.12] | +0.04 [+0.01; +0.07] | -0.01 [-0.09; +0.05] |
| Regret | +0.00 [-0.12; +0.13] | -0.04 [-0.06; -0.01] | +0.02 [-0.04; +0.09] |

## Horizont +3h

- Punkte: 84 (12 an Niveauwechsel-Ursprüngen, 21 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | -3.52 | -0.97 |
| MAE (ct/L) | 3.85 | 1.32 |
| Preisänderungs-MAE (ct/L) | 4.40 | 0.53 |
| Pinball τ=0,5 (ct/L) | 1.93 | 0.66 |
| Pinball τ=0,75 (ct/L) | 2.81 | 0.90 |
| WIS (ct/L) | 1.49 | 0.86 |
| PICP95 (%) | 95.24 | 100.00 |
| sharpness95 (ct/L) | 14.36 | 14.69 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.33 | 0.21 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.22 | 0.18 |
| Netto-Ersparnis (ct/L) | 1.26 | 1.23 |
| Regret (ct/L) | 0.30 | 0.34 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -2.53 [-3.42; -1.72] | -4.43 [-6.11; -2.64] | -4.92 [-6.29; -3.64] |
| Signed Bias | +2.56 [+1.58; +3.56] | +4.45 [+2.66; +6.13] | +4.97 [+3.66; +6.33] |
| MAE | -2.53 [-3.42; -1.72] | -4.43 [-6.11; -2.64] | -4.92 [-6.29; -3.64] |
| Preisänderungs-MAE | -3.86 [-4.72; -2.98] | -3.82 [-5.26; -2.48] | -4.16 [-5.42; -3.05] |
| WIS | -0.63 [-0.91; -0.39] | -1.13 [-1.80; -0.59] | -1.39 [-1.99; -0.87] |
| Netto-Ersparnis | -0.03 [-0.18; +0.12] | +0.11 [+0.04; +0.17] | +0.00 [-0.11; +0.11] |
| Regret | +0.03 [-0.12; +0.18] | -0.10 [-0.15; -0.04] | +0.00 [-0.10; +0.11] |

## Horizont +6h

- Punkte: 84 (12 an Niveauwechsel-Ursprüngen, 21 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | -2.09 | -0.96 |
| MAE (ct/L) | 3.92 | 1.82 |
| Preisänderungs-MAE (ct/L) | 3.79 | 1.16 |
| Pinball τ=0,5 (ct/L) | 1.96 | 0.91 |
| Pinball τ=0,75 (ct/L) | 2.48 | 1.15 |
| WIS (ct/L) | 1.49 | 0.97 |
| PICP95 (%) | 94.05 | 100.00 |
| sharpness95 (ct/L) | 14.26 | 15.12 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.40 | 0.24 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.14 | 0.13 |
| Netto-Ersparnis (ct/L) | 1.40 | 1.56 |
| Regret (ct/L) | 0.80 | 0.63 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -2.10 [-2.70; -1.52] | -1.95 [-3.07; -0.83] | -3.54 [-4.48; -2.71] |
| Signed Bias | +1.13 [+0.32; +1.94] | +1.93 [+0.84; +3.00] | +3.53 [+2.73; +4.43] |
| MAE | -2.10 [-2.70; -1.52] | -1.95 [-3.07; -0.83] | -3.54 [-4.48; -2.71] |
| Preisänderungs-MAE | -2.63 [-3.31; -1.92] | -1.85 [-2.92; -0.76] | -3.14 [-4.02; -2.38] |
| WIS | -0.52 [-0.73; -0.34] | -0.51 [-0.86; -0.22] | -1.08 [-1.58; -0.65] |
| Netto-Ersparnis | +0.17 [-0.08; +0.44] | -0.29 [-1.52; +0.57] | -0.08 [-0.52; +0.26] |
| Regret | -0.17 [-0.44; +0.08] | +0.29 [-0.57; +1.52] | +0.08 [-0.26; +0.52] |

## Horizont +12h

- Punkte: 28 (7 an Niveauwechsel-Ursprüngen, 7 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | 1.51 | 0.12 |
| MAE (ct/L) | 3.12 | 1.94 |
| Preisänderungs-MAE (ct/L) | 2.19 | 1.92 |
| Pinball τ=0,5 (ct/L) | 1.56 | 0.97 |
| Pinball τ=0,75 (ct/L) | 1.18 | 0.94 |
| WIS (ct/L) | 1.23 | 1.01 |
| PICP95 (%) | 100.00 | 100.00 |
| sharpness95 (ct/L) | 14.23 | 15.81 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.20 | 0.12 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.11 | 0.04 |
| Netto-Ersparnis (ct/L) | 3.84 | 4.44 |
| Regret (ct/L) | 1.56 | 0.96 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -1.18 [-1.90; -0.53] | +0.17 [-0.07; +0.43] | +0.17 [-0.07; +0.43] |
| Signed Bias | -1.39 [-2.18; -0.63] | -0.25 [-0.48; -0.04] | -0.25 [-0.48; -0.04] |
| MAE | -1.18 [-1.90; -0.53] | +0.17 [-0.07; +0.43] | +0.17 [-0.07; +0.43] |
| Preisänderungs-MAE | -0.27 [-0.60; +0.07] | -0.19 [-0.76; +0.52] | -0.19 [-0.76; +0.52] |
| WIS | -0.22 [-0.36; -0.08] | +0.03 [-0.05; +0.10] | +0.03 [-0.05; +0.10] |
| Netto-Ersparnis | +0.61 [-0.13; +1.43] | +0.06 [-1.34; +1.27] | +0.06 [-1.34; +1.27] |
| Regret | -0.61 [-1.43; +0.13] | -0.06 [-1.27; +1.34] | -0.06 [-1.27; +1.34] |

## Lesart

- Die Ersparnis ist in ct/L angegeben; × 40 L ergibt den Betrag je Tankfüllung (Regel: warten ab 1 ct/L erwarteter Ersparnis).
- Regret ist der Abstand zur nachträglich besten Entscheidung (Kauf zum realisierten Tief bis zum Horizont) — kleiner ist besser.
- PICP95 und sharpness95 werden nach der **finalen** Projektion (12-Uhr-Regel, Kalibrierung, Quantil-Ordnung) gemessen.
- Der abgenommene Brier gehört zum Ereignis **„Warten lohnt sich“** (Preis am Horizont mindestens 1 ct/L unter dem Anker) — das Ereignis, auf das Kaufregel und Decision-Layer antworten. Das rein algebraische Ereignis „Preis über dem Anker“ steht im JSON als ``brier_above_anchor``; es ist am Anker als lokalem Hoch systematisch schief (Basisrate 13–31 % statt 50 %) und deshalb nicht abnahmegeeignet.
- Ein Horizont ohne einen einzigen Niveauwechsel-Block ist **ohne Aussage**; er zählt weder als bestanden noch als durchgefallen.

