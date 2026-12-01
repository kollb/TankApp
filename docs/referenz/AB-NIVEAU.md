# A/B-Backtest: Niveau-Lücke (A) gegen Niveau-entkoppelt (B)

> Stand: 01.12.2026 · App-Version 0.85.0 · Phase 2, gepaarter A/B-Lauf (erzeugt von `data-tools/ab_backtest.py`)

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
| Signed Bias (ct/L) | -2.03 | -0.84 |
| MAE (ct/L) | 2.46 | 1.18 |
| Preisänderungs-MAE (ct/L) | 2.83 | 0.30 |
| Pinball τ=0,5 (ct/L) | 1.23 | 0.59 |
| Pinball τ=0,75 (ct/L) | 1.74 | 0.80 |
| WIS (ct/L) | 1.10 | 0.83 |
| PICP95 (%) | 100.00 | 100.00 |
| sharpness95 (ct/L) | 14.38 | 14.04 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.27 | 0.24 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.18 | 0.18 |
| Netto-Ersparnis (ct/L) | 0.40 | 0.43 |
| Regret (ct/L) | 0.31 | 0.28 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -1.29 [-1.97; -0.65] | -3.03 [-4.22; -1.71] | -3.48 [-4.42; -2.59] |
| Signed Bias | +1.20 [+0.43; +1.99] | +3.06 [+1.73; +4.24] | +3.50 [+2.60; +4.43] |
| MAE | -1.29 [-1.97; -0.65] | -3.03 [-4.22; -1.71] | -3.48 [-4.42; -2.59] |
| Preisänderungs-MAE | -2.52 [-3.08; -1.96] | -2.34 [-3.32; -1.50] | -2.69 [-3.51; -2.01] |
| WIS | -0.27 [-0.41; -0.14] | -0.63 [-0.90; -0.34] | -0.71 [-0.92; -0.52] |
| Netto-Ersparnis | +0.03 [-0.10; +0.16] | +0.07 [+0.01; +0.16] | -0.00 [-0.08; +0.07] |
| Regret | -0.03 [-0.16; +0.10] | -0.06 [-0.14; -0.01] | +0.01 [-0.06; +0.09] |

## Horizont +3h

- Punkte: 84 (12 an Niveauwechsel-Ursprüngen, 21 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | -3.52 | -0.98 |
| MAE (ct/L) | 3.85 | 1.33 |
| Preisänderungs-MAE (ct/L) | 4.40 | 0.47 |
| Pinball τ=0,5 (ct/L) | 1.93 | 0.66 |
| Pinball τ=0,75 (ct/L) | 2.81 | 0.91 |
| WIS (ct/L) | 1.49 | 0.86 |
| PICP95 (%) | 95.24 | 100.00 |
| sharpness95 (ct/L) | 14.36 | 14.03 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.33 | 0.21 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.22 | 0.17 |
| Netto-Ersparnis (ct/L) | 1.26 | 1.21 |
| Regret (ct/L) | 0.30 | 0.35 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -2.52 [-3.42; -1.71] | -4.43 [-6.14; -2.62] | -4.93 [-6.30; -3.62] |
| Signed Bias | +2.55 [+1.56; +3.55] | +4.48 [+2.65; +6.16] | +4.98 [+3.66; +6.35] |
| MAE | -2.52 [-3.42; -1.71] | -4.43 [-6.14; -2.62] | -4.93 [-6.30; -3.62] |
| Preisänderungs-MAE | -3.93 [-4.80; -3.03] | -3.88 [-5.32; -2.51] | -4.20 [-5.46; -3.06] |
| WIS | -0.63 [-0.92; -0.40] | -1.13 [-1.82; -0.59] | -1.40 [-2.01; -0.88] |
| Netto-Ersparnis | -0.05 [-0.20; +0.11] | +0.09 [-0.03; +0.17] | -0.02 [-0.11; +0.08] |
| Regret | +0.05 [-0.11; +0.20] | -0.08 [-0.16; +0.03] | +0.02 [-0.07; +0.11] |

## Horizont +6h

- Punkte: 84 (12 an Niveauwechsel-Ursprüngen, 21 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | -2.09 | -0.93 |
| MAE (ct/L) | 3.92 | 1.77 |
| Preisänderungs-MAE (ct/L) | 3.79 | 1.04 |
| Pinball τ=0,5 (ct/L) | 1.96 | 0.89 |
| Pinball τ=0,75 (ct/L) | 2.48 | 1.12 |
| WIS (ct/L) | 1.49 | 0.95 |
| PICP95 (%) | 94.05 | 100.00 |
| sharpness95 (ct/L) | 14.26 | 13.90 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.40 | 0.23 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.14 | 0.13 |
| Netto-Ersparnis (ct/L) | 1.40 | 1.58 |
| Regret (ct/L) | 0.80 | 0.62 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -2.14 [-2.76; -1.55] | -1.96 [-3.12; -0.81] | -3.57 [-4.52; -2.74] |
| Signed Bias | +1.16 [+0.34; +1.97] | +1.93 [+0.80; +3.02] | +3.55 [+2.75; +4.47] |
| MAE | -2.14 [-2.76; -1.55] | -1.96 [-3.12; -0.81] | -3.57 [-4.52; -2.74] |
| Preisänderungs-MAE | -2.74 [-3.44; -2.01] | -1.93 [-3.03; -0.76] | -3.20 [-4.11; -2.40] |
| WIS | -0.54 [-0.76; -0.37] | -0.51 [-0.88; -0.19] | -1.10 [-1.60; -0.66] |
| Netto-Ersparnis | +0.18 [-0.06; +0.45] | -0.16 [-1.24; +0.62] | +0.00 [-0.41; +0.30] |
| Regret | -0.18 [-0.45; +0.06] | +0.16 [-0.62; +1.24] | -0.00 [-0.30; +0.41] |

## Horizont +12h

- Punkte: 28 (7 an Niveauwechsel-Ursprüngen, 7 an Kalendertagen)

| Kennzahl | A | B |
|---|---|---|
| Signed Bias (ct/L) | 1.51 | 0.17 |
| MAE (ct/L) | 3.12 | 1.94 |
| Preisänderungs-MAE (ct/L) | 2.19 | 1.92 |
| Pinball τ=0,5 (ct/L) | 1.56 | 0.97 |
| Pinball τ=0,75 (ct/L) | 1.18 | 0.93 |
| WIS (ct/L) | 1.23 | 0.98 |
| PICP95 (%) | 100.00 | 100.00 |
| sharpness95 (ct/L) | 14.23 | 13.93 |
| Brier „Warten lohnt sich“ (abgenommen) | 0.20 | 0.12 |
| Brier „Preis über Anker“ (nicht abgenommen) | 0.11 | 0.04 |
| Netto-Ersparnis (ct/L) | 3.84 | 4.45 |
| Regret (ct/L) | 1.56 | 0.95 |

| Paarweise Differenz B − A | alle Tage | Niveauwechsel-Ursprünge | Kalendertag mit Wechsel |
|---|---|---|---|
| |Signed Bias| | -1.18 [-1.90; -0.54] | +0.17 [-0.05; +0.42] | +0.17 [-0.05; +0.42] |
| Signed Bias | -1.34 [-2.13; -0.59] | -0.21 [-0.44; -0.01] | -0.21 [-0.44; -0.01] |
| MAE | -1.18 [-1.90; -0.54] | +0.17 [-0.05; +0.42] | +0.17 [-0.05; +0.42] |
| Preisänderungs-MAE | -0.26 [-0.58; +0.06] | -0.20 [-0.74; +0.49] | -0.20 [-0.74; +0.49] |
| WIS | -0.25 [-0.40; -0.12] | +0.03 [-0.01; +0.08] | +0.03 [-0.01; +0.08] |
| Netto-Ersparnis | +0.61 [-0.13; +1.43] | +0.06 [-1.33; +1.26] | +0.06 [-1.33; +1.26] |
| Regret | -0.61 [-1.43; +0.13] | -0.06 [-1.26; +1.33] | -0.06 [-1.26; +1.33] |

## Lesart

- Die Ersparnis ist in ct/L angegeben; × 40 L ergibt den Betrag je Tankfüllung (Regel: warten ab 1 ct/L erwarteter Ersparnis).
- Regret ist der Abstand zur nachträglich besten Entscheidung (Kauf zum realisierten Tief bis zum Horizont) — kleiner ist besser.
- PICP95 und sharpness95 werden nach der **finalen** Projektion (12-Uhr-Regel, Kalibrierung, Quantil-Ordnung) gemessen.
- Der abgenommene Brier gehört zum Ereignis **„Warten lohnt sich“** (Preis am Horizont mindestens 1 ct/L unter dem Anker) — das Ereignis, auf das Kaufregel und Decision-Layer antworten. Das rein algebraische Ereignis „Preis über dem Anker“ steht im JSON als ``brier_above_anchor``; es ist am Anker als lokalem Hoch systematisch schief (Basisrate 13–31 % statt 50 %) und deshalb nicht abnahmegeeignet.
- Ein Horizont ohne einen einzigen Niveauwechsel-Block ist **ohne Aussage**; er zählt weder als bestanden noch als durchgefallen.

