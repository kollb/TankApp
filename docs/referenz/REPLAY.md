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
- [Quantile-vor-PAVA im Replay (S2, seit 0.82.0)](#quantile-vor-pava-im-replay-s2-seit-0820)
- [Verifikation der numerischen Pfade](#verifikation-der-numerischen-pfade)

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
Deckung (PICP 50/95), Schärfe (PI95-Breite), Ereignis-Brier (`p_correct`
gegen das abgerechnete Ereignis der jeweiligen Snapshot-Aktion; Gleichstand
zählt halb, nicht abrechenbare Fälle fehlen), Reliability (Bins + ECE), sowie die historischen
Felder `net_benefit_ct` und `regret_ct`. **Diese letzten beiden sind
Orakel-Kennzahlen, keine ausführbare Kaufstrategie:** Der Wartepreis ist
rückblickend das Minimum im Fenster und das Vergleichsminimum wird ebenfalls
mit Zukunftswissen bestimmt, derzeit über den gesamten nach dem Ursprung
übergebenen Bestand statt nur einen Kalendertag. Sie belegen weder einen
erzielbaren Nutzen noch sind sie ein gepaarter Policy-A/B-Freigabetest. Unsicherheit als
Block-Bootstrap-KI über Tagesblöcke. Slices: Fuel, Pooling, Modellvertrag
(`profile_ar2+day_pair=1+shared=1`), Horizont (24/72/168 h), Datenqualität
(voll/lueckig/duenn am Trainingsfenster).

## Akzeptanzmargen

`REPLAY_ACCEPTANCE` in `app/replay.py` — **vor** jedem Lauf festgelegt
(Engineering-Defaults): PICP50 0,50 ± 0,15; PICP95 0,95 ± 0,10; PI95-Breite
≤ 30 ct; Ereignis-Brier ≤ 0,25; ECE ≤ 0,15; Regret-Median ≤ 8 ct. Der
aktuelle Bericht prüft die Margen ausschließlich auf den Gesamtkennzahlen;
eine Prüfung je Slice und eine Mindestzahl von Folds sind nicht implementiert.
Das Gesamturteil ist deshalb kein belastbarer Policy- oder Slice-Freigabenachweis.
Fehlschläge bleiben sichtbar („NICHT erfüllt“), ohne automatische Gegenmaßnahme.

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
    --holdout data/acceptance/holdout.csv --role acceptance \
    --first-day 2026-10-01 --last-day 2026-10-04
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
- Das Ereignis bewertet die Tabellenaktion anhand des beobachteten
  Fensterminimums und des Ankers; es ist kein ausgeführter Kauf. Fahrtkosten
  verändern die Empfehlung, aber nicht das hier abgerechnete Bruttoereignis.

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
  Ledger-Snapshot in-memory und verwendet dieselbe Station (bei Alternativen
  die Alternativstation), dieselben Grenzen (Start − 30 min bis Ende + 60 min),
  nur offene beobachtete Preise sowie dieselbe θ- und Gleichstandsregel wie
  `_settle_one_snapshot`. Ohne Beobachtung innerhalb dieser Grenzen gibt es
  keine Evidenz; ein beliebiger späterer Preis ersetzt sie nicht.
- **Gemessen wird die Tabellenaktion** (`action` im Snapshot, Shadow-Betrieb),
  nicht die durch M7 gesperrte Anzeige. Tage ohne Tabellenaktion bleiben
  `no_advice`; der Laufbericht zählt sie unter `skip_reasons` **und** nennt in
  `decline_reasons`, warum die Tabelle schwieg (`quality_gate`,
  `no_anchor`, `no_window`, `gray_zone` …). Ohne diese zweite Zählung bliebe
  „viele Tage `no_advice`“ eine Antwort ohne Ursache.
- **Ablage:** `store["replay"]["settlements"]`, jede Zeile mit
  `source="replay"` und `settlement_contract="minimum-open-slack-complete-v3"`.
  Das Ende des Fensters einschließlich 60 Minuten Nachlauf muss vor dem letzten
  Zeitstempel des übergebenen Bestands liegen; sonst wird der Fold mit
  `incomplete_settlement_window` ausgelassen. Dieser Zeitstempel ist keine
  Garantie für lückenlose Daten einzelner Stationen.
  Der Schlüssel umfasst Emit-Zeitpunkt, Station, Kraftstoff, Kohorte und
  Settlement-Vertrag. Ein zweiter Lauf desselben Vertrags fügt nichts doppelt
  hinzu; ein neuer Modellvertrag kann dieselben Tage neu abrechnen. Ältere
  Replay-Zeilen ohne diesen Settlement-Vertrag bleiben erhalten, zählen aber
  nicht zum Gate und müssen bei Bedarf neu berechnet werden.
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
Tage und denselben Vertrag schreibt nichts doppelt (`ids` aus Emit-Zeitpunkt,
Station, Kraftstoff, Kohorte und Settlement-Vertrag).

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

## Quantile-vor-PAVA im Replay (S2, seit 0.82.0)

Die 12-Uhr-Projektion (`engine.models.isotonic_decreasing`, PAVA) lief
bisher **je Bootstrap-Pfad**: bei B=2000 und acht Tagessegmenten sind das
rund 963.000 Projektionsaufrufe je Fold. Seit 0.82.0 projiziert der Replay
stattdessen nur die **Quantil-Kurven** (q025…q975) über die Segmente.

### Was gemessen wurde

14 Tage (2026-10-05 … 10-18), B=2000, vier Stationen, Ersatzbestand,
seriell, ein Ursprung je Tag (12:30 UTC):

| | s je Fold | 60 Folds (Hochrechnung) |
|---|---:|---:|
| pfadweise Projektion | 42,62 | ≈ 42,6 min |
| Quantile vor PAVA | **33,16** | **≈ 33,2 min** |

**1,285×** schneller, 0 Fehler in beiden Armen. Bei 240 Folds (echtes
Replay, vier Ursprünge je Tag) sind das ≈ 170 statt ≈ 213 min seriell;
mit vier Arbeitern ≈ 43 statt ≈ 53 min. Die Hochrechnung ist eine
Extrapolation (per Fold × 60), kein gemessener 60-Tage-Lauf.

**Aktionen 14/14 identisch.** Die veröffentlichte 24-h-Prognose bleibt
**bitgleich** (max|Δq| = 0,0000 ct/L über 56 Frames), und der PICP-Δ ist
**0,00** — aus einem strukturellen Grund, der unten steht, nicht als
Zufall.

### Warum der Gewinn nur im 168-h-Pfad liegt

Der Backtest hat zwei Pfade mit unterschiedlichem Bedarf an den rohen
Pfaden:

- **24 h** — die Pfade fließen in `rows["pit"]` und von dort über
  `assess_candidate` in die **Kalibrierung**. Hier bleibt es beim
  Pfadpfad; `predict` bekommt bewusst kein `paths_not_needed`.
- **168 h** — der PIT ist reines Diagnosefeld. Hier läuft der
  Quantil-Modus. Er ist auch der teure Pfad (2.016 statt 288 Punkte).

Weil die veröffentlichte 24-h-Prognose den Pfadpfad nimmt, bleibt sie
bitgleich. Deshalb ist der Speedup (1,285×) kleiner als die
Projektionsersparnis (167× weniger PAVA-Aufrufe): nur der 168-h-Anteil
wird schneller.

### Wo genau die 0,061 ct/L auftreten (Messergebnis)

Die obige Messreihe entstand mit dem Modus auf dem **24-h-Pfad** (Stand vor
der finalen Verdrahtung). Der heutige Replay-Default lässt den 24-h-Pfad
pfadweise, weil sein PIT die Kalibrierung speist — dort ist die Abweichung
deshalb **0,0000 ct/L** und die Aktionen bleiben zwangsläufig identisch.
Die 0,061 ct/L sind der **Fehler des Verfahrens selbst** und bleiben die
relevante Fehlerschranke: Wer den Modus auf weitere Pfade ausdehnt (oder
`predict(..., paths_not_needed=True)` in einem neuen Aufrufer setzt), muss
mit bis zu 0,061 ct/L auf der 24-h-Prognose rechnen.

Im 168-h-Pfad, wo der Modus heute läuft, ist der PIT reine Diagnose. Er
wird im Quantil-Modus **nicht** aus unprojizierten Pfaden berechnet,
sondern bleibt leer (`NaN`): eine Zahl aus nicht projizierten Pfaden wäre
still eine andere Verteilung.

### Die Abweichung — 0,061 ct/L, nicht null

Die Projektion ist **kein Gitter-Homomorphismus**. Formal:

```
P(min(x, y)) ≠ min(P(x), P(y))        P(max(x, y)) ≠ max(P(x), P(y))
```

Gemessen über 3.000 Zufallsreihen: bitgleich in **488/3000** Fällen,
größte Abweichung **79 ct/L** auf adversen Reihen. Der Grund ist
strukturell: Die PAVA poolt einen Anstieg über die *vorhergehenden*
Punkte, und wer gepoolt wird, hängt von der ganzen Zeile ab — nicht nur
von der Rangposition. Quantile-vor-PAVA ist damit eine **Approximation**,
keine Identität.

Auf echten Bootstrap-Pfaden einer 24-h-Prognose gemessen (frühere
Messreihe, 56 Paare = 14 Tage × 4 Stationen, B=2000; der **heutige**
Replay-Default lässt diesen Pfad bitgleich, siehe nächster Abschnitt):

| Kennzahl | Wert |
|---|---:|
| max \|Δq\| | **0,0612 ct/L** |
| Median | 0,0324 ct/L |
| p90 | 0,0419 ct/L |
| Paare ≤ 0,05 ct/L | **52/56 (92,9 %)** |
| PICP-Δ | 0,0000 |
| Aktionen | 14/14 identisch |

**Ehrlich benannt:** Die selbst gesetzte Schwelle von 0,05 ct/L wird an
**4 von 56** Paaren (7,1 %) **überschritten**; der schlechteste Fall ist
0,0612 ct/L (2026-10-13, Station 1). Der Modus wurde dennoch als
Replay-Default gewählt, weil 0,061 ct/L zwei Größenordnungen unter der
Preisauflösung der Anzeige (0,1 ct/L) liegt, Aktionen und PICP unberührt
bleiben und der Replay der einzige Pfad ist, der hunderte Ursprünge
rechnet. Ein enges Fehlerband ist damit **kein** Beweis für Exaktheit —
die Konstruktion ist approximativ.

Eine dichtere Quantil-Staffel hilft nicht: 41 statt 5 Leitern ergaben im
Fold **0,2746 ct/L** (schlechter), weil die Interpolation zwischen vielen
Kurven die Ausreißer verstärkt. Der Schalter
`Config.quantile_projection_levels` existiert, ist aber per Default leer
(= die fünf veröffentlichten Leitern).

### Trennung Replay / Live

| Pfad | `quantiles_before_projection` | Begründung |
|---|---|---|
| Live (`refresh` ohne Replay, ein Ursprung) | **`False`** (Default) | Die veröffentlichten Pfade bleiben bitgleich zum Referenzvertrag; 0,2 s Projektionszeit fallen bei *einem* Lauf nicht ins Gewicht. |
| Replay (`app.replay.run_fold`) | **`True`** via `replay_config` | Hunderte Ursprünge; hier zählt jede Sekunde. |

Die Umschaltung passiert in `app/replay.py::replay_config` **an der
Wurzel**: `run_fold` reicht dieselbe Config als `offline_config` an
`refresh` durch, damit sie für Fit, Backtest und Prognose des Folds
gleichermaßen gilt. Ein späteres Setzen am `predict`-Aufruf wäre
wirkungslos.

Abschalten für Abnahmeläufe:

```bash
# Replay mit pfadweiser Projektion (Bitgleichheit zum alten Vertrag)
TANKAPP_REPLAY_QUANTILE_PROJECTION=0 .venv/bin/python data-tools/run_replay.py ...
```

`app/replay.py::replay_config` liest die Variable: `0`/`false`/`off`/`nein`
schaltet ab, alles andere erzwingt den Modus.

### Schutz gegen stille Fehlmessung

`predict` wirft einen `ValueError`, wenn `return_paths=True` gesetzt ist,
`paths_not_needed` fehlt **und** der Quantil-Modus aktiv ist: Die
zurückgegebenen Pfade wären dann nicht projiziert, und ein Aufrufer, der
sie für den PIT verwendet, bekäme still eine andere Verteilung. Genau
dieser Fehler war bei der ersten Messung unbemerkt geblieben (die
bewerteten Frames stammten aus `published`, nicht aus dem Backtest — das
Ergebnis „Δq = 0" war vakuum-gültig).

## Verifikation der numerischen Pfade

Der Replay misst Güte. Ob die **Optimierungen** der Modellkette noch dieselben
Zahlen rechnen wie ihre Definition, prüft ein eigenes Werkzeug:
`data-tools/benchmark_replay_optimizations.py`.

Hintergrund: Methode 2 (Block-Tensor, segmentweise PAVA-Deduplizierung &
Quantile) und Methode 3 (Gitter & Serialisierung) sind der einzige
Standardpfad, Methode 1 (IRLS-Warm-Start/Cholesky) ist verworfen und ausgebaut
— Einzelheiten in [ENGINE.md](ENGINE.md#numerische-pfade-produktionsstand-seit-abschluss-teil-b-30112026).
Weil es im Produktivcode keinen Referenz-Zweig mehr gibt, **liegt die
Referenzlogik im Skript**: Es fährt die unveränderte Produktionskette und
rechnet jeden optimierten Baustein zusätzlich mit seiner naiven Definition
nach (PAVA, `np.nanquantile`, zeilenweise 12-Uhr-Projektung, Slot-Mediane,
Tageskalender, Konkatenieren + Median, isinstance-JSON, Feiertags-Cache
kalt/warm).

```bash
# Default ohne externe Daten: deterministischer Ersatzbestand
# (CI-fähig; das Skript selbst läuft heute in keinem Workflow.)
OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    .venv/bin/python data-tools/benchmark_replay_optimizations.py

# Reale Daten: CSV-/Parquet-Export über 7–14 Tage
.venv/bin/python data-tools/benchmark_replay_optimizations.py \
    --history-csv data/exports/history.csv --days 14

# Reine Laufzeitmessung ohne Referenz-Nachrechnung
.venv/bin/python data-tools/benchmark_replay_optimizations.py --timing
```

**Exit-Codes:** `0` = Parität, `1` = Abweichung oder Fold-Fehler, `2` = falsche
Benutzung (Datei fehlt, Fenster außerhalb 7–14 Tage, unlesbares Schema).
`--out PFAD` legt den Bericht zusätzlich als JSON ab.

Geprüft werden acht Bausteine; der Bericht nennt je Baustein die Anzahl der
geprüften Aufrufe und die maximale absolute Abweichung. Alles muss exakt `0.0`
sein, mit einer benannten Ausnahme: `_fast_path_quantiles` kann im **letzten
Bit** von `np.nanquantile` abweichen, weil NumPy zweigeteilt interpoliert und
der schnelle Pfad einseitig (Budget `QUANTILE_ULP_BUDGET = 8` ulp der
Preisskala, absolut statt relativ — sonst schlägt es bei einem
Interpolationsergebnis nahe 0 grundlos an; auf 0,1 ct/L gerundet ist die
Differenz null).

**Grenzen — ehrlich benannt:**

- **Parität ≠ Qualität.** Das Werkzeug beweist, dass die Optimierung dieselbe
  Zahl rechnet. Es sagt nichts über PICP, Brier oder Regret; dafür ist der
  Replay oben da.
- **Nicht erreichte Bausteine sind kein Nachweis.** Der Bericht weist sie als
  `nicht erreicht` aus. Ein Export mit weniger als vier Stationen erreicht
  `day_block_bootstrap` nie, weil die Leave-one-out-Basis der Stationsauswahl
  ≥ 4 Stationen verlangt.
- **Serielle Ausführung ist Voraussetzung** (`model_workers=1`, vom Skript
  gesetzt): Die Prüfhüllen leben im Elternprozess und überleben keinen
  `ProcessPoolExecutor`.
- **Kein Abnahmebeleg.** Ein Lauf auf dem Ersatzbestand ist Regression; ein
  Lauf auf einem Export ist Paritätsnachweis auf diesen Daten. Beides ersetzt
  nicht den `acceptance`-Lauf mit zeitlich unangetastetem Holdout
  ([LUECKEN](../planung/LUECKEN.md)).
- Der historische Einzelvergleich (Referenz / Methode 1 / 2 / 3, 1,577× für
  Methode 2+3 bei 0,0 maximaler Abweichung) ist archiviert und wird nicht neu
  geschrieben: [REPLAY-OPTIMIERUNG-2026-11-30.md](../archiv/REPLAY-OPTIMIERUNG-2026-11-30.md).
