# Replay-Harness — Walk-forward und Operational Replay

> Stand: 22.09.2026 · Aufgabe A21-B5.3 (Issue #213) · Deterministische
> Abnahme der Prognose- und Entscheidungskette über Zeit, Regime und
> Datenqualität

## Inhaltsverzeichnis

- [Zweck](#zweck)
- [Operator](#operator)
- [Folds und Abnahmeset](#folds-und-abnahmeset)
- [Kennzahlen und Slices](#kennzahlen-und-slices)
- [Akzeptanzmargen](#akzeptanzmargen)
- [Gate-Vergleich](#gate-vergleich)
- [Aufruf](#aufruf)
- [Abnahme-Manifest (seit 0.70.0)](#abnahme-manifest-seit-0700)
- [Grenzen](#grenzen)

## Zweck

Der Harness beantwortet: Wie gut sind Prognose (Quantile/PIT) und
Nettoentscheidung (Fenster, Regret) **auf der Zeitachse** — über mehrere
Ursprungsstunden, 23-/25-Stunden-Tage, Regime-Kanten und Datenqualitäten —
und hält das die **vor dem Lauf festgelegten** Akzeptanzmargen? Ein negatives
Ergebnis ist zulässig und ändert nichts automatisch (`app/replay.py`,
`data-tools/run_replay.py`).

## Operator

Je Fold läuft die **unveränderte Produktionskette**:

1. Aufbereitung → Fit → Tagesblock-Bootstrap → PIT-Kandidatur (echter
   21-/72-/168-h-Backtest) → finale 12-Uhr-Projektion → Veröffentlichung
   (`app.refresh.refresh`).
2. Nutzbares Fenster und Nettoentscheidung (`app.decide.evaluate_decide`).

Injiziert werden ausschließlich die **Dateneingänge** (Historie/Live-Export)
— beide strikt vor dem Fold-Ursprung geschnitten (kein Blick in die Zukunft).
Kosten drosselt nur der Aufrufer (z. B. `bootstrap_samples` in Tests); die
Kette bleibt vollständig.

## Folds und Abnahmeset

- Folds: je lokalem Tag und Ursprungsstunde (Wanduhr — an 23-/25-h-Tagen
  liegt der Ursprung auf der realen Ortszeit, `fold_origins`).
- **Äußeres Abnahmeset**: Der Harness wertet nur übergebene Daten aus;
  `--holdout` lädt einen Observations-Export. Ein echter Freigabelauf
  (Rolle `acceptance`) nutzt ein zeitlich **unangetastetes** Set einmalig —
  bis dieser Lauf stattgefunden hat, ist die Abnahme offen
  (docs/planung/LUECKEN.md).
- Rolle `synthetic` (Ersatzbestand, `synthetic_holdout`) sichert die
  dauerhafte Regression: gleicher Seed = byte-identische Kennzahlen.

## Kennzahlen und Slices

Getrennt ausgewiesen (nie vermischt): Quantilgüte (q50-MAE, PIT),
Deckung (PICP 50/95), Schärfe (PI95-Breite), Ereignis-Brier (p_correct
gegen „Warten lohnt“), Reliability (Bins + ECE), Nettonutzen und Regret der
Tagesentscheidung (ct, Orakel-Vergleich). Unsicherheit als Block-Bootstrap-
KI über Tagesblöcke. Slices: Fuel, Pooling, Modellvertrag
(`profile_ar2+day_pair=1+shared=1`), Horizont (24/72/168 h), Datenqualität
(voll/lueckig/duenn am Trainingsfenster).

## Akzeptanzmargen

`REPLAY_ACCEPTANCE` in `app/replay.py` — **vor** jedem Lauf festgelegt
(Engineering-Defaults): PICP50 0,50 ± 0,15; PICP95 0,95 ± 0,10; PI95-Breite
≤ 30 ct; Ereignis-Brier ≤ 0,25; ECE ≤ 0,15; Regret-Median ≤ 8 ct. Gültig je
Slice mit n ≥ 3 Folds; Gesamturteil = Konjunktion. Fehlschläge bleiben im
Report sichtbar („NICHT erfüllt“), ohne automatische Gegenmaßnahme.

## Gate-Vergleich

Jeder Fold weist beide Gates aus (Report-Abschnitt „Gate-Vergleich“):

- **bisher gemischtes Gate** (vor 0.68.0): M7-Statistik über alle Historie
  gepoolt (`legacy_mixed_verdict`) — ohne Herkunftsforderung.
- **Vertragskohorten-Gate** (A21-B5.1): Kontext aus der Prognose, fremde
  Kohorten öffnen nicht; `calibrated` = Statistik **und** Herkunft.

Mit `--legacy-history-rows N` säht der Harness Migrationsbestand
(kontextlose Alt-Historie) — das Szenario des 0.68.0-Deploys: das alte Gate
kann dadurch aufgehen, das Kohorten-Gate bleibt ehrlich gesperrt
(`tests/test_a21_b5_replay.py`).

## Aufruf

```bash
# Ersatzdaten (Regression; Rolle synthetic)
.venv/bin/python data-tools/run_replay.py --synthetic --days 45 \
    --first-day 2026-10-01 --last-day 2026-10-04 --origin-hours 0,12

# Echtes äußeres Abnahmeset (Freigabelauf; Rolle acceptance)
.venv/bin/python data-tools/run_replay.py \
    --holdout data/acceptance/holdout.csv --role acceptance
```

Report: `results/replay/report.json` (maschinenlesbar) und `report.md`.
Exit-Code 2 = mindestens eine Marge NICHT erfüllt.

## Abnahme-Manifest (seit 0.70.0)

Der Prüfbericht (§6.4) verlangt einen fälschungssicheren Abnahmebeleg:
Jeder Replay-Lauf schreibt `acceptance_manifest` in `report.json` —
Holdout-Pfad, **SHA-256** und Bytezahl der Holdout-Datei, die Rolle des
Laufs und einen Frozen-Hinweis (`holdout_sha256`, `holdout_bytes`,
`role`, `frozen_note`; fehlt die Datei, stehen Hash und Bytes auf
`null`, nie auf einem erfundenen Wert). **Synthetische Läufe tragen
explizit keinen Hash und sind kein Abnahmebeleg** — der Manifest-Text
sagt das im Report plain. Kalibriert ist nur der 24-h-Pfad
(PIT-Hülle); 72-/168-h-Fenster sind unkalibrierte Szenarioprognosen
und tragen in der App nie die Kalibrierungs-Sprache (UI.md, Woche).

## Grenzen

- Bis zum ersten `acceptance`-Lauf mit echtem Holdout sind alle gezeigten
  Zahlen Ersatz-/Entwicklungsstand — offene Grenzen:
  [docs/planung/LUECKEN.md](../planung/LUECKEN.md).
- Das Ereignis-„Warten lohnt“ bewertet den Tagesverlauf nach Anker; die
  VOT-/Fahrtkostenlogik steht im Ledger-Settlement, nicht im Replay.

## Replay als Kohorten-Evidenz (A21-B5.4, seit 0.81.0)

Der Harness oben bewertet einen Lauf und schreibt einen Bericht. Seit 0.81.0
kann derselbe Lauf zusätzlich **Evidenz** liefern:

```bash
# Historie ab der aktiven Regime-Kante bis gestern, Evidenz in den Store
.venv/bin/python data-tools/run_replay.py --synthetic --first-day 2026-07-01 \
    --last-day 2026-11-29 --origin-hours 12 --record --days 200
```

- **Ein Ursprung je Tag** auf `TANKAPP_DECISION_HOUR` (Standard 12 Uhr). Der
  Fold schneidet Historie und Live-Eingänge vor dem Ursprung; Preise danach
  dienen nur der Abrechnung — kein Blick in die Zukunft.
- **Abrechnung wie im Betrieb:** `app/replay.py::fold_evidence` liest den
  Ledger-Snapshot in-memory (die 90-Tage-Retention lagert historische Tage
  beim Speichern aus) und rechnet mit derselben θ = 1 ct/L-Regel und
  derselben Gleichstandsregel ab wie `_settle_one_snapshot`.
- **Gemessen wird die Tabellenaktion** (`action` im Snapshot, Shadow-Betrieb),
  nicht die durch M7 gesperrte Anzeige. Tage ohne Tabellenaktion bleiben
  `no_advice`; der Laufbericht zählt sie unter `skip_reasons` **und** nennt in
  `decline_reasons`, warum die Tabelle schwieg (`quality_gate`,
  `no_anchor`, `no_window`, `gray_zone` …). Ohne diese zweite Zählung bliebe
  „viele Tage `no_advice`“ eine Antwort ohne Ursache.
- **Ablage:** `store["replay"]["settlements"]`, jede Zeile mit
  `source="replay"`. Schlüssel ist Emit-Zeitpunkt + Station + Kraftstoff →
  ein zweiter Lauf über dieselben Tage fügt nichts doppelt hinzu.
  `store["replay"]["runs"]` führt je Lauf einen knappen Bericht (Zeitraum,
  Tage, geschrieben/übersprungen, Aktionen, `skip_reasons`,
  `decline_reasons`). Beide Bereiche sind gedeckelt (500 Zeilen, 50 Läufe):
  Der Store hat eine harte 10-MB-Grenze, und ein Replay darf den Live-Ledger
  nicht dorthin treiben.
- **Wirkung:** `compute_advice_stats` zählt Live- und Replay-Zeilen über
  dieselbe Messdefinition (`gate_row_from`) **gemeinsam** ins Gate und weist
  die Aufteilung als `gate_n_live`/`gate_n_replay` aus. Tagebuch, Wallet und
  die 30-Tage-Anzeige bleiben Live.
- **Danach automatisch:** `app/calibration_job.py::run_calibration` ab
  `n ≥ 30` (Isotonic + Split-Conformal, siehe
  [Engine](ENGINE.md#früh-kalibrierung-seit-0810)).

Start aus der App: `POST /api/lab/replay` (Labor-Knopf „Historie
nachrechnen“), Fortschritt unter `GET /api/v1/jobs`
(`jobs.replay.progress`, „Tag 45/150 · …“).

**Laufzeit und Platz.** Ein Fold fährt die volle Modellkette (Fit, Bootstrap,
Backtest, Veröffentlichung); gemessen mit dem Ersatzbestand (2 Stationen)
≈ 20 s je Tag — 150 Tage sind also gut eine Stunde, mit mehr Stationen länger.
Deshalb läuft der Job im Hintergrund und der Knopf ist währenddessen gesperrt.
Jeder Fold braucht ~8 MB Arbeitsverzeichnis; **erfolgreiche** Folds räumen
ihr Verzeichnis nach dem Schreiben der Evidenz auf, gescheiterte bleiben unter
`runtime/replay/folds/fold-XXXX/` zum Nachsehen. Ein zweiter Lauf über dieselben
Tage schreibt nichts doppelt (`ids` aus Emit-Zeitpunkt, Station und Kraftstoff).

**Grenze:** Der Evidenz-Lauf braucht echte InfluxDB-Historie. Ein Lauf ohne
Zugang endet als `waiting` mit `influx_unavailable`; ein Lauf gegen den
Ersatzbestand ist Regression, kein Betriebsnachweis
([LUECKEN](../planung/LUECKEN.md)).

### Labor-Replay: Kohorte und Prozessbudget

Der Labor-Job überspringt Ursprünge vor der letzten für den Kraftstoff
bestätigten und bereits wirksamen Regime-Kante als `pre_regime`; angekündigte
Szenarien verschieben diese Grenze nicht. Der Export beginnt vor dem Replay-Zeitraum um `model_days` plus einen
Kalendertag, damit die ersten Folds Trainingsvorgeschichte haben. Für jeden
Fold werden ausschließlich Beobachtungen vor seinem Ursprung an die
Produktionskette übergeben; spätere Daten dienen der Abrechnung. Unterschiedliche Bootstrap-Modi einzelner
Stationen sind zulässig: Der Vertrag und die Quantilgüte des Folds beziehen
sich auf die gewählte Station, nicht auf einen Mischwert aller Stationen.

Die Tages-Folds laufen in isolierten Prozessen und Scratch-Verzeichnissen;
Fortschritt und Ledger-Ablage erfolgen im Hauptprozess. Standardmäßig werden
höchstens vier und nicht mehr als die verfügbaren CPUs genutzt.
`TANKAPP_REPLAY_WORKERS` überschreibt diese Zahl (1 = seriell, Maximum 64).
Bei parallelem Replay rechnet jeder Fold seine internen Modellaufgaben seriell,
um verschachtelte Worker-Pools zu vermeiden. Die tatsächliche Beschleunigung
hängt von CPU-Quote, Speicher und Datenträger ab. Eigene Settings-Factories
laufen aus Kompatibilitätsgründen seriell.

Der letzte Replay-Tag ist standardmäßig gestern; ein einzelner abgerechneter
Tag ist zulässig. Es gibt derzeit keinen Replay-Abbruchknopf oder eine
Abbruch-API. Bei einer Ausnahme werden noch nicht gestartete Pool-Aufgaben
abgebrochen; bereits laufende Folds werden beim Herunterfahren abgewartet.
Ein Containerabbruch kann nicht gespeicherte Ergebnisse verlieren.
