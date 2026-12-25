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
(voll/lueckig/duenn/unbekannt am Trainingsfenster; `unbekannt` = keine
belastbare Tageszahl, seit 0.89.0 nicht mehr als `voll` gezählt).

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
# Backfill im Betrieb: echte Preise, Evidenz ins Tagebuch (auf dem NAS)
APP="$(docker ps -q -f label=com.docker.compose.project=tankapp-web \
    -f label=com.docker.compose.service=app)"
docker exec -d "$APP" sh -c '
  LOG=/data/runtime/jobs/replay-konsole.log
  python3 -u data-tools/run_replay.py --backfill --first-day 2026-07-01 >"$LOG" 2>&1
  echo "Ende, Exit-Code $?" >>"$LOG"'

# Zusehen (Strg+C beendet nur die Anzeige, nicht den Lauf)
docker exec "$APP" tail -F /data/runtime/jobs/replay.log /data/runtime/jobs/replay-konsole.log
```

`replay.log` zeigt den Fortschritt je Tag, `replay-konsole.log` die volle Ausgabe
samt Fehlern. Beide liegen im Laufzeitordner und überleben einen Neustart des
Containers, der Lauf selbst nicht.

`--backfill` (seit 0.92.0) ist derselbe Lauf wie der Labor-Knopf „Historie
nachrechnen“: Preise aus InfluxDB und davor aus dem Preisarchiv, letzter Tag
gestern, Zustand und Protokoll unter `runtime/jobs/replay.*`. Ausstiegscode 0 =
alle Tage gerechnet, 2 = Tage mit Fehler oder Teilausfall (`degraded`), 3 = es
läuft bereits einer. Der Lauf dauert auf dem NAS Stunden. Er speichert alle zehn
Belege einen Zwischenstand (Temp-Datei, `fsync`, Umbenennen); nach einem Abbruch
mit späterem `--first-day` fortsetzen. Bereits gespeicherte Tage zählen nie doppelt.
`--record` mit `--synthetic` oder `--holdout` bleibt der Weg für einen
übergebenen Bestand.

- **Ein Modell, vier Entscheidungen je Tag** (seit 0.92.1): Der Fit läuft um
  08:00 Uhr mit den Preisen davor. Entschieden wird um 08:00, 13:00, 17:00 und
  20:00 Uhr mit dem jeweils letzten Preis **vor** diesem Zeitpunkt, wie im
  Betrieb (`app/replay_job.py::REPLAY_DECISION_HOURS`). Preise danach dienen
  nur der Abrechnung. Bis 0.92.0 gab es nur 12:00 Uhr: Dort war die
  Mittagserhöhung noch nicht im letzten bekannten Preis, und 30 von 30
  synthetischen Tagen endeten mit „Jetzt tanken“.
- **Abrechnung wie im Betrieb:** `app/replay.py::fold_evidence` liest den
  Ledger-Snapshot in-memory und verwendet dieselbe Station (bei Alternativen
  die Alternativstation) und dasselbe Ereignis wie `_settle_one_snapshot`.
  Beide lesen es aus `app/decision_event.py`, demselben Modul wie P
  ([Engine](ENGINE.md#ein-ereignis-für-p-und-abrechnung-seit-0921)). Eine
  Meldung gilt 30 min weiter, eine Meldung ohne Preis (etwa „geschlossen“)
  beendet sie. Das gilt auch für den Preis „jetzt“: Hat die Station um 19:50 Uhr
  geschlossen, gibt es um 20:00 Uhr keine Empfehlung für sie. Ohne Preis im
  Fenster gibt es keine Evidenz; ein beliebiger späterer Preis ersetzt sie
  nicht.
- **Gemessen wird die Tabellenaktion** (`action` im Snapshot, Shadow-Betrieb),
  nicht die durch M7 gesperrte Anzeige. Tage ohne Tabellenaktion bleiben
  `no_advice`; der Laufbericht zählt sie unter `skip_reasons` **und** nennt in
  `decline_reasons`, warum die Tabelle schwieg (`quality_gate`,
  `no_anchor`, `no_window`, `gray_zone` …). Ohne diese zweite Zählung bliebe
  „viele Tage `no_advice`“ eine Antwort ohne Ursache.
- **Ablage:** `store["replay"]["settlements"]`, jede Zeile mit
  `source="replay"` und `settlement_contract="decision-event-v4"`.
  Das Ende des Fensters muss vor dem letzten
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
  `decline_reasons`). Beide Bereiche sind gedeckelt (2.400 Zeilen, 50 Läufe):
  Der Store hat eine harte 10-MB-Grenze, und ein Replay darf den Live-Ledger
  nicht dorthin treiben. Eine Zeile trägt deshalb nur die Felder für Gate und
  Nachprüfung (`REPLAY_SNAPSHOT_FIELDS`, 2,2 KB); 265 Tage × 4 Uhrzeiten ×
  2 Kohorten belegen 4,7 MB. Beim Kürzen weichen zuerst Zeilen eines alten
  Settlement-Vertrags.
- **Güte je Uhrzeit:** `calibration_by_hour` stellt je Kohorte und Uhrzeit
  vorhergesagt gegen eingetroffen, `decisions_by_hour` zählt die Aktionen.
  Im Labor stehen beide unter „Details und Laufmeldungen“.
- **Grauzone:** Zwischen 40 und 60 % entsteht kein Beleg. Die
  Wahrscheinlichkeit wird im Schatten geprüft und steht unter
  `gray_zone_shadow`.
- **Wirkung:** `compute_advice_stats` zählt Live- und Replay-Zeilen über
  dieselbe Messdefinition (`gate_row_from`) **gemeinsam** ins Gate und weist
  die Aufteilung als `gate_n_live`/`gate_n_replay` aus. Tagebuch, Wallet und
  die 30-Tage-Anzeige bleiben Live.
- **Danach automatisch:** `app/calibration_job.py::run_calibration` ab
  `n ≥ 30`, mit zwei möglichen Abnahmewegen (siehe
  [Engine](ENGINE.md#früh-kalibrierung-seit-0810)).

Start aus der App: `POST /api/lab/replay` (Labor-Knopf „Historie
nachrechnen“), Fortschritt unter `GET /api/v1/jobs`
(`jobs.replay.progress`, „Tag 45/150 · …“).

### Was ein Lauf erledigt (seit 0.92.0)

1. **Archiv vor Live.** Bis 0.91.x las der Replay nur InfluxDB. Lag der
   simulierte Tag weniger als 28 Tage nach dem ersten Live-Preis, fehlte die
   Trainingshistorie, und der Tag endete als Fold-Fehler
   (`insufficient_history`). Jetzt werden Archivereignisse vor dem ersten
   Live-Poll je Station als Polls nachgestellt (`app/replay_archive.py`):
   höchstens vier Stunden fortgeschrieben, nur im Polling-Fenster, Live-Daten
   werden nie ersetzt. `status` und `fuel` bleiben beim Einlesen erhalten;
   numerische Preise auf geschlossenen/unbekannten Zeilen und andere Sorten
   erzeugen keine Archivpreise.
2. **Ein Fit, optional kalibrierter Zusatzbeweis.** Der erste Durchgang
   liefert den `raw`-Beleg und den `pit_24h`-Kandidaten aus dem
   Point-in-Time-Backtest. Ist der Kandidat abgenommen, wird ohne zweiten
   Refresh, Fit oder Publikations-Commit aus dem vorhandenen Modellartefakt
   eine flüchtige 24-h-Prognose mit aktiver Kurve erzeugt. Der eigene Beleg
   landet in der Kohorte `pit_24h`; beide Kohorten werden nie gemischt.
   `evidence_by_mode` und `calibrated_pass` im Bericht zeigen, wie viele Tage
   das betraf.
3. **Übersprungen ist kein Fehler.** Tage ohne tragfähige Historie stehen als
   `insufficient_data` unter `skipped_days`. Echte Fehler tragen Phase,
   Fehlertyp und Codestelle, sichtbar unter „Details und Laufmeldungen“.
4. **Ein abgestürzter Prozess kostet einen Tag.** Vorher riss ein vom System
   beendeter Rechenprozess alle offenen Tage mit.
5. **Danach** baut `run_calibration` ein Artefakt für **jede** Kohorte mit
   n ≥ 30, nicht nur für die größte.

### Was zu erwarten ist (01.07. bis 22.12.2026, 175 Tage)

| Größe | Erwartung | Grundlage |
|---|---|---|
| `gate_n` in `raw` | höchstens 700 (vier Belege je Tag), wirksam höchstens 175 Tage (`gate_n_effective`) | 120 von 120 synthetischen Entscheidungen an 30 Tagen lieferten einen Beleg |
| Belege in `pit_24h` | **unsicher**, frühestens ab etwa Mitte August. Bei 10–40 % der Tage wären es rund 15–50 Tage mit je bis zu vier Belegen; die vorläufige Stufe braucht 30 Belege | Synthetisch 1 von 8 Tagen (08.–15.11.) bis 41 % der Prüfungen. Bis Mitte August sperrt die bestätigte Kante vom 01.07. |
| `n_pit` je Station und Lauf | etwa 1700–2700, nötig sind 500 | synthetisch, 21 Tage Prüfzeitraum |
| Laufzeit auf dem NAS | grob 10 h, mit zweitem Durchgang bis etwa 20 h | Der Lauf vom 06.12. brauchte 214 min für 63 gerechnete Tage (≈ 3,4 min je Tag); Fold-Fehler kosteten fast nichts. Synthetisch mit 4 Stationen auf 2 Kernen: 92 s je Tag. Vier statt einer Entscheidung kosten rund 3 % mehr: Synthetisch entfielen 0,3 von 12,1 s je Tag auf alle vier Entscheidungen, der Rest auf Fit und Backtest |

Das sind Schätzungen, keine Zusagen: Am echten Bestand ist der Lauf noch nicht
gefahren.

### Probelauf vor dem langen Lauf (seit 0.92.1)

Der Betrieb rechnet das Modell einmal am Tag. Abends ist es Stunden alt, P wird
aber gegen den aktuellen Preis gebildet. Auf 30 **synthetischen** Tagen lag P
damit abends deutlich zu hoch:

| Entscheidung | Modell von 08:00: P → eingetroffen | Modell zur selben Uhrzeit |
|---|---|---|
| 08:00 | 50 % → 42 % | – |
| 13:00 | 82 % → 88 % | – |
| 17:00 | 72 % → 57 % | 74 % → 83 % |
| 20:00 | 71 % → 42 % | 49 % → 42 % |

Der echte Markt kann sich anders verhalten; die Synthetik kennt keine
Rückkehr zum üblichen Niveau. Trifft es zu, bleibt das Gate nach dem langen
Lauf zu Recht geschlossen, und die Stunden wären umsonst. Deshalb zuerst
30 Tage rechnen (auf dem NAS grob 2 bis 3,5 h):

```bash
docker exec -d "$APP" sh -c '
  LOG=/data/runtime/jobs/replay-konsole.log
  python3 -u data-tools/run_replay.py --backfill --first-day 2026-11-22 --last-day 2026-12-22 >"$LOG" 2>&1'
```

Danach im Labor unter „Details und Laufmeldungen“ die Zeile „Vorhergesagt →
eingetroffen“ lesen. Maßgeblich ist die größere Abweichung von 17:00 und 20:00:

| Abweichung | Nächster Schritt |
|---|---|
| bis 10 Punkte | Langen Lauf starten; die 30 Tage zählen nicht doppelt |
| 10 bis 20 Punkte | Kann Zufall sein: Ein fehlerfreies Modell liegt bei 30 Tagen in 37 % der Fälle über 10 Punkten (simuliert). 30 weitere Tage davor rechnen (`--first-day 2026-10-23 --last-day 2026-11-22`) und beide Läufe mitteln; dann sind es 12 % |
| über 20 Punkte | Zuerst das Modellalter lösen ([TODO](../planung/TODO.md#b55-modellalter-am-abend)). Bei einem fehlerfreien Modell kommt das in 2 % der Fälle vor |

**Laufzeit und Platz.** Ein Fold fährt die volle Modellkette (Fit, Bootstrap,
Backtest, Veröffentlichung), mit abgenommener Kurve zweimal. Deshalb läuft der Job im Hintergrund und der Knopf ist währenddessen gesperrt.
Jeder Fold braucht ~8 MB Arbeitsverzeichnis; **erfolgreiche** Folds räumen
ihr Verzeichnis nach dem Schreiben der Evidenz auf, gescheiterte bleiben unter
`runtime/replay/folds/fold-XXXX/` zum Nachsehen. Ein zweiter Lauf über dieselben
Tage und denselben Vertrag schreibt nichts doppelt (`ids` aus Emit-Zeitpunkt,
Station, Kraftstoff, Kohorte und Settlement-Vertrag).

**Grenze:** Der Evidenz-Lauf braucht Zugang zur InfluxDB; ohne Punkte im
Zeitraum rechnet er aus dem Preisarchiv. Ein Lauf ohne Zugang endet als
`waiting` mit `influx_unavailable` und dem Grund im Log; ein Lauf gegen den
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
Fortschritt und Ledger-Ablage erfolgen im Hauptprozess. Standardmäßig laufen
höchstens **zwei** Folds gleichzeitig und nie mehr als die halbe CPU-Zahl
(mindestens einer): Jeder Fold lädt den vorbereiteten Datensatz im eigenen
Spawn-Prozess (keine geteilte Copy-on-write-Seite) und schreibt ~8 MB
Zwischenstand — vier gleichzeitige Folds waren auf dem 4-GB-NAS die Grenze,
ab der der OOM-Killer den Job abräumte. `TANKAPP_REPLAY_WORKERS` überschreibt
diese Zahl (1 = seriell, hartes Maximum 4). Bei parallelem Replay rechnet jeder
Fold seine internen Modellaufgaben seriell, um verschachtelte Worker-Pools zu
vermeiden. Die tatsächliche Beschleunigung
hängt von CPU-Quote, Speicher und Datenträger ab. Eigene Settings-Factories
laufen aus Kompatibilitätsgründen seriell.

Der letzte Replay-Tag ist standardmäßig gestern; ein einzelner abgerechneter
Tag ist zulässig. Es gibt derzeit keinen Replay-Abbruchknopf oder eine
Abbruch-API. Bei einer Ausnahme werden noch nicht gestartete Pool-Aufgaben
abgebrochen; bereits laufende Folds werden beim Herunterfahren abgewartet.
Ein Containerabbruch kann nicht gespeicherte Ergebnisse verlieren.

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

### Gespeicherte Stations-Ereignisse paarweise nachrechnen

`data-tools/replay_station_probability.py` misst getrennt von Backfill und Gate:
Ändert ein Fit-Patch das P für **dieselbe** gespeicherte Aktion, denselben
Anker und dasselbe Fenster? `--pair VORHER NACHHER` lädt beide Quellbäume in
separaten Python-Prozessen. Verwendet werden der gespeicherte `replay_origin`,
nur Beobachtungen davor, eine gemeinsame Engine-Konfiguration und die rohen
24-h-Draws des `profile_ar2`-Vertrags mit Day-Pair und Shared Draws. Die
Abrechnung `y` bleibt fix. Live-Fälle werden nicht nachgerechnet; fehlende
Cutoffs, Preise oder Prognose-Unterstützung stehen als Fehler je Fall im Report.

Das NAS-Hilfsskript `data-tools/run_station_probability_nas.sh TESTORDNER`
verwendet die Quellbäume `vorher/`, `nachher/` im Testordner. Es liest Ledger,
Engine-Konfiguration und den separaten Replay-Export `runtime/replay/history_e10.csv.gz`,
ergänzt wie der Produktions-Replay Archivpolls vor der ersten Live-Meldung je
Station (Cache in einem temporären Verzeichnis) und rechnet mit Kopien ohne
Produktions-Volumes. Die temporären Eingaben werden nach dem Lauf entfernt.
Der kürzere Trainingsexport ist kein Ersatz für die Replay-Historie.
Fehlende Trainingsabdeckung ergibt kein P; der Report zeigt trotzdem Preisanzahl,
Spannweite und nutzbare Tage des vorliegenden Ausschnitts. Ein flacher
Teilausschnitt belegt kein konstantes vollständiges Trainingsfenster. Die verwendete Konfiguration ist die
**aktuelle**, sofern sie nicht aus einem zeitgenössischen Export separat über
`--config` bereitgestellt wird.

`wait_stored_80_100` ist nach **gespeichertem** P ausgewählt; dadurch wandert
kein Fall aus dem Vergleich, nur weil das neue P sinkt. Vergleiche `paired_n`,
`flat_n` und `baseline_matches_stored_n`, bevor du Bias oder Brier deutest.
Wenn die Baseline das gespeicherte P nicht reproduziert, ist der A/B-Lauf eine
Diagnose im rekonstruierten Fenster, kein Nachweis für die ursprünglich
publizierte Empfehlung. Die Policy, Fensterwahl, Gate-Freigabe und ein neuer
Vollkohorten-Replay sind nicht Teil dieses Tools.
