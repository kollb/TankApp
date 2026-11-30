# Replay-Benchmark der Engine-Optimierungen

> **Archiviert — Messstand 30.11.2026.** Aktuelle Modell- und Replay-Regeln:
> [Engine](../referenz/ENGINE.md) und [Replay](../referenz/REPLAY.md).
>
> **Folgeentscheidung (gleichentags):** Methode 2 + 3 sind der einzige
> Standardpfad, Methode 1 ist ausgebaut. Die hier beschriebenen
> Ablations-Schalter (`METHOD_1_*`/`METHOD_2_*`/`METHOD_3_*`) existieren nicht
> mehr — dieser Lauf ist damit **nicht mehr wiederholbar**. Das Skript
> `data-tools/benchmark_replay_optimizations.py` ist heute ein
> Paritäts-Werkzeug (Produktionspfad gegen Referenzlogik), kein
> Variantenvergleich:
> [REPLAY.md](../referenz/REPLAY.md#verifikation-der-numerischen-pfade).

## Inhaltsverzeichnis

- [Messaufbau](#messaufbau)
- [Ergebnisse](#ergebnisse)

## Messaufbau

Ein deterministischer **synthetischer** 14-Tage-Walk-forward-Replay mit vier
Stationen in Frankfurt, einem Ursprung pro Tag um 12:30 Uhr Ortszeit
(05.–18.10.2026), 42 Trainingstagen und 500 Bootstrap-Ziehungen. Jeder Fold
läuft durch `run_replay`/`run_fold` und die Produktionskette einschließlich
Backtest, Projektion, Veröffentlichung und Entscheidung. Die Eingaben vor dem
Ursprung bleiben zeitlich getrennt von der Auswertung danach. Eine **synthetische**
Vorgeschichte von 160 Settlements erfüllt das echte M7-Gate; sie dient nur
zum Test der Handlungsausgabe und ist kein Nachweis realer Kalibrierung.

Aufruf im Repository-Root:

```sh
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  .venv/bin/python data-tools/benchmark_replay_optimizations.py
```

Jeweils ein Lauf pro Variante, seriell, ein Modell-Worker. Der Referenzlauf
deaktiviert die drei Fast-Path-Schalter; er ist eine Ablation des geänderten
Codes, kein separater Checkout des Basis-Commits. Während rund 20 Sekunden des
Referenzlaufs liefen zusätzlich Frontend-Tests; die Zeiten sind deshalb nur
Orientierungswerte und kein isolierter Hardware-Benchmark. Insbesondere sind
kleine Unterschiede und die Geschwindigkeit von Methode 1 nicht belastbar.
Es wurden keine Konfidenzintervalle oder wiederholte Zeitmessungen erhoben.

## Ergebnisse

| Variante | Zeit (s) | Faktor gegen Referenz |
|---|---:|---:|
| Referenz | 408,611 | 1,000 |
| Methode 1 | 415,576 | 0,983 |
| Methode 2 | 310,536 | 1,316 |
| Methode 3 | 368,637 | 1,108 |
| Kombiniert | 259,135 | 1,577 |

Methode 1 beschleunigt diesen End-to-End-Lauf **nicht nachweislich**. Methode 2
kombiniert Block-Tensor, segmentweise PAVA-Deduplizierung und Quantile;
Methode 3 umfasst Gitter und Serialisierung. Die Varianten sind kombinierte
Pakete, keine isolierten Mikrobenchmarks ihrer einzelnen Bestandteile.

Alle fünf Varianten erzielten in diesem Szenario q50-MAE **0,3147 ct/L**,
PICP95 **0,9385** und Ereignis-Brier **0,0794**. Verglichen wurden 60.200
veröffentlichte, auf 0,001 €/L gerundete Quantilwerte und je 12 messbare
`p_besser`- und `p_correct`-Werte: maximale Differenz jeweils 0; die 14
angezeigten Aktionen stimmten überein. Zwei Entscheidungen hatten kein
messbares `p_correct` (keine freigegebene Empfehlung); sie werden nicht als
numerisch verglichen ausgegeben. Die B0-Goldentests prüfen zusätzlich
unveröffentlichte Quantile innerhalb ihrer vorgegebenen Toleranzen.

Diese Parität gilt für das verwendete synthetische Szenario und die
bestehenden Tests; sie beweist keine universelle Bitgleichheit oder
Qualitätsgleichheit auf echten Produktionsdaten. Die gemessene PICP50 von
0,7538 liegt außerhalb des im Replay definierten Zielbereichs von 0,50 ± 0,15;
der Lauf ist kein bestandener Produktions-Abnahmetest. Das vollständige,
maschinenlesbare Ergebnis steht in [REPLAY-OPTIMIERUNG-2026-11-30.json](REPLAY-OPTIMIERUNG-2026-11-30.json).
