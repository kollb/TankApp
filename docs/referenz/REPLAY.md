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
- [Varianten-Ablation und A/B: Identität erkennen, nicht deuten](#varianten-ablation-und-ab-identität-erkennen-nicht-deuten)
  - [Labor: read-only Ursachenlauf](#labor-read-only-ursachenlauf)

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
Tag ist zulässig. Bei einer Ausnahme werden noch nicht gestartete Pool-Aufgaben
abgebrochen; bereits laufende Folds werden beim Herunterfahren abgewartet.
Ein Containerabbruch kann nicht gespeicherte Ergebnisse verlieren.

### Pause und Fortsetzen (A21-B5.5, seit 0.93.0)

Seit 0.93.0 gibt es **Pause** und **Fortsetzen** statt eines Abbruchs
(`POST /api/v1/lab/replay/pause|resume`, Labor-Knöpfe). Die Pause ist
kooperativ und wirkt am Tages-Checkpoint:

1. Der Pause-Wunsch setzt den Zustand auf `pausing` (Prozess-Flag **und**
   `runtime/jobs/replay.json`). Eine Pause, die nur im Speicher lebte, wäre
   nach einem Worker-Neustart weg.
2. Der Pool gibt keinen neuen Tag mehr ab. Bereits laufende Folds (höchstens
   `REPLAY_WORKERS_DEFAULT_CAP` = 2) rechnen ihren Tag zu Ende und werden wie
   immer in den Ledger geschrieben — kein Abschuss mitten im Schreibvorgang.
3. Offene Belege werden geschrieben, dann der Checkpoint
   `runtime/jobs/replay.checkpoint.json`: festgehaltenes Fenster
   (`from_date`/`to_date`), `cursor` (zuletzt abgerechneter Tag), `done`/
   `total`, `processed_days` und die Laufzähler (Aktionen, Gründe, Fehler,
   Evidenz je Kohorte). Die Reihenfolge ist Absicht: erst Evidenz, dann
   Checkpoint — nie ein Checkpoint, der Zeilen verspricht, die nicht im Store
   stehen.
4. Der Zustand wird `paused`; der Fortschritt bleibt als `paused` stehen
   (`JobProgress.suspend`, **kein** `done`), damit der Balken nach einem
   Frontend-Reload wieder erscheint.

Fortsetzen liest den Checkpoint, verwendet dasselbe Fenster und überspringt
jeden Tag aus `processed_days` — inklusive der als `pre_regime` übersprungenen.
Der Lauf behält `run_id`, Zähler **und Bedingungen** (Entscheidungszeiten,
Kraftstoff) seines ersten Abschnitts, sodass der Bericht den ganzen Lauf mit
einer Kohorte beschreibt; die Evidenz bleibt idempotent (Schlüssel =
Emit-Zeitpunkt + Station + Kraftstoff + Kohorte + Settlement-Vertrag). Nach
dem Ende wird der Checkpoint gelöscht.

Ein Checkpoint gilt als vorhanden, sobald er ein Fenster (`from_date`) und
eine Tagesliste trägt — **auch wenn die Liste leer ist**. Wer sofort nach dem
Start pausiert, hat noch keinen Tag gerechnet; der Stand bleibt trotzdem
fortsetzbar („Pausiert vor dem ersten Tag“). Ohne diese Regel wäre genau der
Fall eine Sackgasse: pausiert, aber nicht fortsetzbar und nicht neu startbar.

Grenzen: Pausiert wird zwischen Tagen, nicht innerhalb eines Folds — ein
einzelner Fold bleibt unteilbar (eine Entscheidung je Station braucht den
vollständigen Datensatz). Ein harter Prozess-Tod bleibt ein `interrupted`
mit Verlust des laufenden Tages; der Live-Cursor (`cursor`, `done`, `total`)
steht dann bereits im Job-Zustand — ein vorhandener Checkpoint macht den Lauf
über „Fortsetzen“ weiterführbar. Pause und Fortsetzen wirken auf den Lauf
**dieses** Web-Prozesses; ein per CLI (`run_replay.py`) in einem anderen
Prozess gestarteter Backfill sieht den Pause-Wunsch nicht (die API antwortet
`409 not_running`) und läuft zu Ende.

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

### Gespeicherte Stations-Ereignisse: Punkt-in-Zeit-Parität und gepaarte Ablationen

`data-tools/replay_station_probability.py` beantwortet **drei getrennte**
Fragen auf denselben gespeicherten Fällen und hält sie im Bericht auseinander:

1. **Parität** — reproduziert die Rekonstruktion das gespeicherte P aus
   Anker, Fenster und Draws, und folgt das gespeicherte `y` aus denselben
   Beobachtungen, die `app/decision_event.py` abrechnet?
2. **Diagnose** — welche Komponente verschiebt die simulierten
   Fenster-Minima: Punktpfad (Niveau-Anker, Drift, Lücke), gezogene
   Tagesniveau-Offsets oder Residuen-Tagesblöcke?
3. **Ablation** — dieselben Fälle mit gleichem Seed und gleicher Ziehung, aber
   genau einer abgeschalteten Komponente (`engine.models.Ablation`).

`--pair VORHER NACHHER` lädt beide Quellbäume in separaten Python-Prozessen.
Verwendet werden der gespeicherte `replay_origin`, nur Beobachtungen davor,
eine gemeinsame Engine-Konfiguration und die rohen 24-h-Draws des
`profile_ar2`-Vertrags mit Day-Pair und Shared Draws. Live-Fälle werden nicht
nachgerechnet.

**Je Fall im Bericht** (`cases[]`): `entry_id`, `snapshot_id`, Aktion,
`emitted_at`, Fenstergrenzen, gespeichertes P mit fester Bin-Zuordnung
(`stored_bin`), `y`, gespeicherter Anker (`stored_p_emit`) und der für die
Parität benutzte Anker (`anchor`, `anchor_source`: voller
`snapshot.price_now` oder gerundeter Settlement-Wert), Fit-Cutoff, Beginn des
Trainingsfensters, benötigte/nutzbare Tage und Punkte, Anzahl Preisstufen,
Spannweite, **letztes verfügbares Poll vor dem Cutoff**, Fit-/Draw-Parameter
(Seed, `bootstrap_samples`, `DECISION_DRAWS`, Kern, Day-Pair, Shared Draws,
Zeitzone, Preiseinheit EUR/L, Dedup-Zähler des Loaders) sowie
`missing_metadata`: historische Angaben, die das Ledger **nicht** führt
(Point-in-Time-Export, damals verfügbare Zeilen, damalige Fit-Konfiguration,
Blockbeginn des Fensters, ggf. voller Snapshot-Anker). Fehlende Metadaten
stehen als solche da und sind kein Beweis für Abwesenheit einer Abweichung.

**Parität** (`parity`, je Fall zusätzlich `parity.raw` / `parity.grid`):
Dieselbe `app.decision_event`-Regel läuft auf zwei Wahrheiten — Rohbestand
(wie Live, `app.replay._settlement_truth`) und Engine-Raster (wie das
Replay-Settlement, `app.replay._engine_grid_truth`). Gemeldet werden
realisierter Preis, Ersparnis in ct/L, Outcome, Kredit (Gleichstand 0,5),
Schwelle, `tie`, Abdeckung des Fensters (Rasterpunkte, belegte und fehlende
Punkte, erstes/letztes belegtes Poll) und `matches_stored`.

Auf der P-Seite ordnet das Werkzeug das Fenster **so zu, wie die Produktion
liest** — nicht geometrisch: `app/decide.py::_today_windows` setzt
`_block_start = block_key_utc(start, TZ, 120)`, und
`_draws_for_window`/`_block_for_window` suchen genau diesen Start unter den
veröffentlichten Blöcken. `production.kind` sagt, was daraus folgt:

| `production.kind` | Bedeutung | Produktions-P |
|---|---|---|
| `whole_block` | Fensterbeginn ist Blockstart, Fenster endet am letzten Rasterpunkt | Blockminima-Spalte, reproduzierbar |
| `origin_suffix` | Fenster liegt im **Ursprungsblock** und endet an dessen Ende | Suffix-Artefakt, inhaltlich dieselbe Fensterscheibe (keine unabhängige Prüfung, `minima_match = null`) |
| `cut_block` | angeschnittenes Fenster (`latest_by`) oder Suffix außerhalb des Ursprungsblocks | **keine** Verteilungs-P (`partial_without_*_artifact`) |
| `no_block` | Kalenderblock nie veröffentlicht oder Quellbaum ohne Blockidentität | keine |

`action_p_better` zählt die Spalte so, wie `app/decide._p_besser_value` sie
zählt; die Fensterscheibe über `[window_start, window_end]` ist die
Gegenprobe. `parity` meldet `production_kinds`, `slice_matches_production_n`
(davon `slice_suffix_source_n` ohne unabhängige Prüfung) und
`p_matches_stored_1e4_n`; `parity.reasons` zählt jede Abweichung nach Ursache
(fehlende Punkte, Block nicht veröffentlicht, keine Verteilungs-P,
Fensterscheibe ≠ Block, `y` ≠ gespeichert).

Wer den Block für eine **andere** Regel hält (etwa „jedes 2-h-Fenster, das das
gespeicherte Fenster enthält“), findet hier den Unterschied: Die Produktion
liest den Kalenderblock und veröffentlicht Suffixe nur für den
Ursprungsblock. Genau diese Zuordnung entscheidet, ob eine P-Abweichung aus
dem Modell oder aus einem anderen Gelesenen stammt.

**Selbstkonsistenz, nicht Herkunftsnachweis:** Setzt man die rekonstruierte P
als gespeicherte P ein und lässt das Werkzeug erneut laufen, muss sie innerhalb
1e-4 wieder herauskommen (`tests/test_station_replay_ablation.py`). Das prüft
Anker, Fenster, Aktion, Ziehung und Abrechnung — es beweist **nicht**, dass das
historische P aus denselben Eingaben entstand.

**Ablationen** (`--variant NAME`, mehrfach; Standard `baseline`). Die
Schalter ändern **nur** den Diagnoselauf; `app/model_jobs` ruft `fit`/`predict`
ohne Argument auf, und ein Ablations-Fit wird nie veröffentlicht:

| Variante | Wirkung |
|---|---|
| `baseline` | Produktivpfad (kein Schalter) |
| `no_level_anchor` | kein adaptiver Niveau-Anker; bitgleich zu `Config(level_anchor="legacy")` |
| `no_level_offsets` | keine gezogenen Tagesniveau-Offsets (Median 0, wirken nie auf den Punktpfad) |
| `no_block_residuals` | gezogene Residuen-Tagesblöcke = 0 (Support-Zähler bleiben gemessen) |
| `no_adaptive_drift` | keine horizontabhängige Niveau-Drift-Störung der Pfade |
| `no_drift_floor` | Drift-Streuung ohne Untergrenze: eine MAD von 0 bleibt 0 statt 0,4 ct/L |
| `point_only` | ohne Residuen, Offsets und Drift — alle Draws tragen den Punktpfad |

Je Variante und Gruppe (`all`, `wait`, `refuel_now`, `wait_stored_80_100`)
stehen `mean_p`, signierter Bias und Brier für gespeichertes P, VORHER und
NACHHER, `delta_p` zwischen den Quellbäumen (bei zwei identischen Bäumen 0)
sowie `delta_vs_baseline` **innerhalb** von NACHHER — das ist der eigentliche
Ablationsbefund —, `share_wait_changed_n` und `drift_floor_active_n`.

Für die Ursachenprüfung einer flachen Reliabilität ergänzt der gepaarte Bericht
seit `frozen.schema_version = 2` **feste, gespeicherte** Strata; keine neue P
ordnet einen Fall um:

* `emitted_local_06_11` — die Emission lag lokal zwischen 06:00 (inklusive)
  und 12:00 Uhr (exklusive),
* `rest_horizon_0_1h`, `rest_horizon_1_6h`, `rest_horizon_6_12h` und
  `rest_horizon_12_24h` — Abstand von der gespeicherten Emission bis zum
  gespeicherten Fensterbeginn; 1 h und 6 h sind die vorab feststehenden
  Aktivierungs-/Sättigungsgrenzen der Niveau-Drift, **keine** nachträglich
  optimierten Policy-Schwellen,
* `stored_p_30_40` bis `stored_p_60_70` — vier 10-Prozentpunkt-Schnitte der
  gespeicherten P für den problematischen 30–70-%-Bereich.

`groups[STRATUM].case_structure` fasst dazu lokale Emissionsstunde,
Modellalter zur Emission, Rest- und Forecasthorizont sowie tatsächliche
Fensterlänge zusammen. Es zeigt außerdem unter
`q50_vs_path_minimum[before|after]` die Differenz in ct/L zwischen dem
**Median der Punkt-q50 im Fenster** (der `expected_price`-Preisanteil von
`_overlapping_windows`) und dem **Median der pfadweisen Fensterminima**
(Grundlage von P und Settlement). Die Größen sind reine
Vorhersage-Geometrie; sie verändern weder P, Policy, Gate noch den Store.
Der Fit-Cutoff ist nun Teil der eingefrorenen Fallliste, weil er die
Resthorizont-Gruppe bestimmt.

Per Fall liefert `variants[NAME]` P, Quantile der simulierten Minima,
`share_wait`/`share_refuel_now` (derselbe Zählcode wie P und Abrechnung, ohne
Rundung), Anker und Schwelle, die Produktionszuordnung und den Driftzustand
(`sigma_eur`, `raw_eur`, `floor_eur`, `floor_active`, `clipped`, `applied`).
`variants.baseline.q50_vs_path_minimum` enthält die beiden unaggregierten
Rang-/Minimum-Größen; sie sind auch dann sichtbar, wenn eine Ablation keine P
verändert.
Gruppenweit (`groups_diagnostics`) kommen Punktpfad vor/nach Niveau und Drift
(`level_stages.point_projected`/`point_raw`/`point`), der Niveau-Versatz
getrennt nach Trend und Anker (`level_shift_drift`/`level_shift_anchor`),
Quantile der Residuenblöcke, der Offsets (inkl. Zaun und ziehungsgewichtetem
Median) und der Drift hinzu.

**Fallliste einfrieren.** `--freeze PFAD` schreibt Fallliste, Bin-Verteilung,
`case_set_sha256` und Provenienz (Quellbaum, Commit, Version, Vertrag,
Regime-Referenz, Seed, Zahl der Decision-Draws, Hashes und Größen von Store
und Export, Export-Qualität, Instrumentierungsstand). `--frozen PFAD` prüft
jeden Lauf dagegen und endet bei Abweichung mit Fehlercode; `frozen_check` nennt
`missing`/`extra` (ein geänderter Fall steht in beiden), `expected_sha256`,
`expected_recomputed_sha256` und `frozen_self_consistent` — also ob die
eingefrorene Datei zu ihrem eigenen Hash passt. Die Diagnoseblöcke je Fit
stehen im Bericht unter
`groups_diagnostics[before|after][fit_key].variants[NAME].fit`
(`level_stages`, `level_shift`, `residual_blocks`, `level_offsets`,
`level_drift`). Rohdaten und Feedback-Store werden nie committet.

**Aufrufe (NAS, isolierter Testordner mit `vorher/`, `nachher/`, `repo/`):**

```bash
WORK=/mnt/user/appdata/tankapp-pr344.kMxT0u
# Referenzlauf (Produktivpfad beider Quellbäume)
bash "$WORK/repo/data-tools/run_station_probability_nas.sh" "$WORK"
# Instrumentierter Lauf mit allen Ablationen, dieselbe Ziehung
STATION_REPLAY_VARIANTS=baseline,no_level_anchor,no_level_offsets,no_block_residuals,no_adaptive_drift,no_drift_floor,point_only \
    bash "$WORK/repo/data-tools/run_station_probability_nas.sh" "$WORK"
# Optional gegen eine eingefrorene Fallliste
STATION_REPLAY_FROZEN="$WORK/frozen.json" \
    bash "$WORK/repo/data-tools/run_station_probability_nas.sh" "$WORK"
# Optional andere Stationsmenge (leer = alle Stationen des Stores)
STATION_REPLAY_STATIONS=id1,id2 \
    bash "$WORK/repo/data-tools/run_station_probability_nas.sh" "$WORK"
```

Das Skript prüft die Variantenliste **vor** dem teuren Export, schreibt den
Bericht erst nach erfolgreichem Lauf an seinen Platz und räumt die temporären
Eingaben wieder ab; ein abgebrochener Lauf hinterlässt keinen halben Bericht.

Das Hilfsskript liest Ledger, Engine-Konfiguration und den separaten
Replay-Export `runtime/replay/history_e10.csv.gz`, ergänzt wie der
Produktions-Replay Archivpolls vor der ersten Live-Meldung je Station (Cache
in einem temporären Verzeichnis) und rechnet mit Kopien ohne
Produktions-Volumes. Die temporären Eingaben werden nach dem Lauf entfernt;
der Bericht heißt `stations-replay.*.json` (nur `baseline`) bzw.
`stations-ablation.*.json` (mehrere Varianten) und liegt im Testordner.
Der kürzere Trainingsexport ist kein Ersatz für die Replay-Historie. Fehlende
Trainingsabdeckung ergibt kein P; der Report zeigt trotzdem Preisanzahl,
Spannweite und nutzbare Tage des vorliegenden Ausschnitts. Ein flacher
Teilausschnitt belegt kein konstantes vollständiges Trainingsfenster.

## Varianten-Ablation und A/B: Identität erkennen, nicht deuten

### Labor: read-only Ursachenlauf

Im Labor startet **„Ursache prüfen“** den einfachsten verfügbaren
Komponentenlauf: kein Shell-Aufruf, keine Exportdatei und kein
„Historie nachrechnen“. Die App liest ausschließlich den vorhandenen
Feedback-Store, `runtime/replay/history_e10.csv.gz`, einen bereits vorhandenen
Replay-Archivcache und die aktuelle Engine-Konfiguration. Der Ursachenlauf
**baut keinen kalten Archivcache nach**: nur ein vollständiger, gültiger
bestehender Cache wird in einen flüchtigen `/tmp`-Bereich kopiert und dort
lesend ergänzt. Fehlt er, rechnet die Diagnose mit der gespeicherten
Replay-Historie weiter und weist die engere Abdeckung aus, statt minutenlang
nationale Archivdateien umzuwandeln. Weder Store, Gate, Jobstatus noch Produktions-Volumes werden verändert. Der
Lauf hält Status und Aggregat ausschließlich im Speicher; ein Neustart verwirft
beides statt ein Artefakt im Runtime-Verzeichnis zu hinterlassen.

Unabhängige Station-/Fit-Cutoff-Gruppen rechnet der Ursachenlauf
**prozessparallel**. Die Zahl folgt der cgroup-/Konfigurationsgrenze des
Modelllaufs, ist zum Schutz des Live-NAS zusätzlich auf vier niedrig
priorisierte Prozesse begrenzt und setzt je Prozess eine einzelne BLAS-Spur.
Der Fortschritt nennt dabei „Mehrkern“ und die tatsächlich fertiggestellten
Fit-Gruppen. Kann ein eingeschränktes System keine Kindprozesse starten oder
keine Historie übertragen, rechnet es die noch offenen Gruppen seriell weiter;
dieser Fallback steht im kompakten Ergebnis. Beim Zeitbudget-Abbruch beendet
der Elternprozess die gesamte private Prozessgruppe, damit kein Fit-Worker
weiterläuft.

Der Status enthält beim Rechnen Phase, fertiggestellte/gesamte Fit-Gruppen,
bisherige Laufzeit und – erst nach der ersten Fit-Gruppe – eine vorsichtige
Restzeitschätzung. Die gleiche Quelle wird nur **einmal** rekonstruiert; der
same-source Vergleich fasst diesen unveränderten Bericht gegen sich selbst
zusammen. Das spart die zuvor doppelte NAS-Rechenzeit, ohne die
Komponentenablation zu verändern.

Der Laborlauf rechnet den installierten Quellstand bewusst als **gleiches
Vorher/Nachher-Paar** und schaltet auf den unveränderten, gespeicherten Fällen
jeweils genau eine Komponente aus: Niveau-Anker, Niveau-Offsets,
Residualblöcke, adaptive Drift und Drift-Boden sowie `point_only`. Dadurch ist
er ein Komponenten-Ablationslauf, **kein** Modell-Vorher/Nachher-Nachweis.
Die UI benennt das ausdrücklich und zeigt bei fehlender Replay-Historie,
fehlenden Ledger-Fit-Cutoffs oder ungepaarten Fällen keinen Ursachenbefund.
Auch **vollständig gepaarte Basisfälle** genügen nicht allein: Für jede
angekündigte Ablation muss auf allen identischen Basisfällen eine Wahrscheinlichkeit
und ein aggregierter Brier vorliegen. `ablation_coverage` weist deshalb je
Komponente `scored_n/eligible_n`, `brier_available` und ausschließlich
aggregierte Ursachen aus (nicht instrumentierter Modellpfad,
Komponenten-Score nicht rekonstruierbar oder fehlende Brier-Aggregation).
Fehlt dieser Block ganz, meldet die UI eine App-/Diagnoseversionsabweichung,
statt das Ergebnis als Modellursache zu deuten. Der spätere Fix-Nachweis
benötigt weiterhin zwei isolierte Quellbäume über `--pair VORHER NACHHER` und
eine eingefrorene Fallliste.

`data-tools/replay_station_probability.py` beantwortet seit 0.92.4 zwei Fragen,
die vorher stillschweigend dieselbe Antwort bekamen: **Warum sehen alle
Ablationsvarianten gleich aus?** und **warum ist der Vorher/Nachher-Bericht
bitgleich?**

### Cache-Schlüssel je Plan (seit 0.92.4)

Der Replay-Cache war über die Station adressiert. `plan_key()` bildet jetzt
einen Schlüssel über **alles**, was das Ergebnis ändern kann: Station,
Ursprung, Sorten/Ausschnitt, `kind`, die vollständige `Ablation`
(`level_anchor`, `level_offsets`, `block_residuals`, `adaptive_drift`,
`drift_floor`), Horizont, Regime-Stand, Kalibriermodus **und** die Hashes der
gerechneten Codedateien (`CODE_FILES`). Zwei Pläne mit unterschiedlichem
Schalter können damit nicht mehr denselben Cache-Eintrag treffen; ein Treffer
ist nachweislich derselbe Plan. Der Bericht weist die Hashes je Quellbaum unter
`provenance.code` aus (`{datei: sha256|null}`, `null` = Datei fehlt im Baum).
Der Test
`tests/test_replay_ablation_and_regime_fixes.py::test_plan_key_contains_every_ablation_flag`
hält fest, dass **jeder** Schalter den Schlüssel ändert — ein neuer Schalter
ohne Eintrag in `plan_key` fällt sofort auf.

### Paar-Lauf (`--pair VORHER NACHHER`)

Ein Vergleich zweier Bäume lief bisher als zwei Einzelläufe; ein vergessener
Schalter, ein alter `source_path` oder ein Cache-Treffer ergab einen
bitgleichen Bericht ohne Warnung. `--pair` rechnet beide Bäume **auf denselben
Fällen** und schreibt einen `pair`-Block:

| Schlüssel | Bedeutung |
| --- | --- |
| `code_identical` | sind die gerechneten Codedateien in beiden Bäumen gleich? |
| `code_files_differing` | welche Dateien unterscheiden sich (`engine/models.py` …) |
| `code_hashes_present` | trägt der Bericht überhaupt Hashes (ältere Bäume: nein) |
| `p_changed_n` / `p_identical_n` | wie viele Fälle haben wirklich ein anderes P? |

`p_identical_n == paired_n` bei `code_identical: false` heißt: der Fix liegt
nicht im Rechenpfad — oder die Fälle tragen ihn nicht. Mit
`--require-pair-delta` endet der Lauf dann mit Exitcode ≠ 0 und der Meldung
„bitgleiche P" plus der Liste der unterschiedlichen Dateien, statt einen
Bericht zu schreiben, der wie ein Nachweis aussieht.

### Kalibrierung wirklich anhängen (`--calibration`)

`calibration.applied: false` in jedem Fall hieß: Der Replay bewertete
**Rohpfade** und nannte das Ergebnis „Kalibrierung". `--calibration PFAD.json`
lädt die **aktive** Hülle (`status: "active"`, `by_horizon[f"{horizon}h"]`;
`engine/calibration.py::calibration_for_hours` prüft `schema_version` und
`method` je Kurve), hängt sie über `predict(..., calibration=...)` an und
protokolliert `provenance.calibration`:

| Schlüssel | Bedeutung |
| --- | --- |
| `attached`, `mode` | wurde eine Kurve angehängt (`raw`/`calibrated`) |
| `path`, `sha256` | welche Datei, welcher Inhalt |
| `model_kind`, `model_kind_matches` | Modellstand der Kurve gegen den Lauf |
| `status`, `method`, `n_pit`, `end_local`, `regime_ref` | Abnahme und Herkunft der Kurve |

Ein Modell-Artefakt mit `calibration_candidate` ist **nicht** diese Hülle und
wird zurückgewiesen; `applied` je Fall bleibt die Wahrheit. Der Kohortenmodus
(`raw`/`calibrated`) steht in `provenance.calibration_mode` und geht in den
`plan_key` ein; ein Lauf, der Roh- und Kalibrierfälle mischt, wird mit
„Kohorte" abgewiesen, statt still zwei Verteilungen zu mitteln.

### Regime-Stand ausweisen (`--regime-ref auto`)

`regime_ref` ist laut A14/Issue 211 der Bezug der letzten **bestätigten**
Kante. Ein angekündigter Termin verschiebt ihn nicht: `regime_ref_for()`
liefert weiter den alten Stand und meldet `scenario_pending = True`. Ein Replay
nach einer angekündigten Steuerkante rechnet damit gegen eine andere
Betriebsannahme als die veröffentlichte Kurve, ohne dass es im Bericht
auffällt. `--regime-ref auto` (Default) liest den Stand aus dem Ledger,
vergleicht ihn mit `regime_ref_for` zum Ursprung und schreibt:

* `regime_ref`, `regime_ref_source` (`argument` | `ledger` | `unresolved`),
* `regime_ref_calendar`, `regime_ref_stored` (Verteilung im Ledger),
* `regime_ref_mismatch_n` (Fälle, deren gespeicherter Stand abweicht),
* `regime_scenario_pending` (angekündigte Kante bekannt, nicht bestätigt).

Ein von Hand gesetzter Stand bleibt `source: "argument"` — der Bericht sagt
also, ob der Vergleich den Betrieb oder eine Annahme misst. Für **gepaarte**
Läufe die Fallauswahl mit einem Datum pinnen (`--regime-ref 2026-07-01T00:00`),
weil ein anderer Kalender eine andere Kohorte wählt und `compare()` sie
zurückweist.

### Gemessene Ablation (54 Fälle, synthetischer Steuerschritt, gleicher Store)

Gleiche Fälle, gleicher Regime-Stand (`--regime-ref 2026-07-01T00:00`), nur der
Baum unterscheidet sich. Gruppen `all`; `mean_p` / Bias (y−p) / Brier.

| Variante | vorher | nachher |
| --- | --- | --- |
| `baseline` | 0.5000 / +0.00 / 0.0313 | 0.5000 / +0.00 / 0.0313 |
| `no_level_anchor` | 0.5000 / +0.00 / 0.0290 | 0.5000 / +0.00 / 0.0290 |
| `no_level_offsets` | 0.5000 / +0.00 / **0.0313** | 0.5000 / +0.00 / **0.0001** |
| `no_block_residuals` | 0.5000 / +0.00 / **0.0313** | 0.5000 / +0.00 / 0.0311 |
| `no_adaptive_drift` | 0.5000 / +0.00 / **0.0313** | 0.5000 / +0.00 / 0.0313 |
| `no_drift_floor` | 0.5000 / +0.00 / **0.0313** | 0.5000 / +0.00 / 0.0313 |

Die fett gesetzten Zeilen sind im ersten Lauf **bitgleich zum Baseline** — der
Schalter wurde je Station nur einmal gerechnet, danach kam der Cache-Eintrag
der Station zurück. Genau das war der Befund „alle Varianten sehen gleich
aus": kein Modelleffekt, sondern ein Cache-Schlüssel ohne Variante. Nach dem
Fix trennt die Tabelle etwas: **Der Niveau-Offset-Baustein trägt auf diesen
Fällen den gesamten Fehler** (`no_level_offsets`: Brier 0.0313 → 0.0001). Die
Residuenblöcke, die adaptive Drift und der Drift-Boden ändern nichts
(0.0311/0.0313) — der Fehler sitzt also nicht in der Streuung, sondern im
Niveau, das zweimal gezählt wird: einmal als gemessener Anker (Punktpfad,
richtig) und einmal als Tagesoffset der Verteilung (falsch).

Dieselbe Ursache zeigt der Regime-Stand: Mit dem Stand **vor** der Kante
(`--regime-ref 2026-07-01T00:00`) liegt `wait` bei Bias −6,64 pp
(Brier 0.0313); mit der Kante als geltendem Recht (`status: "in_force"` über
`TANKAPP_REGIMES`, siehe A14) sind es +0,36 pp (Brier 0.0011), weil die
Niveaus dann vor dem Fit angeglichen werden (`engine/regimes.py`). Die Kante
selbst ist im Standardkalender nur **angekündigt** und wird laut A14/Issue 211
nicht angeglichen — das ist eine Betriebsannahme, keine Codeänderung, und der
Bericht weist sie jetzt aus (`regime_ref_source`, `regime_ref_mismatch_n`,
`regime_scenario_pending`).

Die Behebung des Bausteins ist seit 0.92.5 ausgeliefert — bewusst nicht als
generischer `_remove_level_steps`-Nachlauf (der senkte den Brier auf 0.0089,
erkannte aber auch wanderndes Niveau fälschlich als Rampe), sondern
kalendergeführt: `_calendar_ramp_levels` gleicht Tagesniveaus nur an
deklarierten Steuerkanten und nur um den dort gemessenen Schritt an;
Rampen ohne Kante und harte Sprünge bleiben unverändert. Die
A11-Kopplungszusage ist dafür differenziert (1,05 kantenlos, 1,15 an
deklarierten Kanten; Begründung und Messung in
[`tests/test_a11_shared_draws.py`](../../tests/test_a11_shared_draws.py)).
Gepaarter Synthetik-Nachweis (30 Fälle, `--pair`): angekündigte Kante
`all`-Brier 0,1826 → 0,1278 bei 12 geänderten P; bestätigte Kante
(`--regime-ref auto`) bitgleich. Offen bleibt der instrumentierte NAS-Lauf
als [B56](../planung/TODO.md#b56-stations-bias-im-e10-replay-isolieren).
[TODO B56](../planung/TODO.md#b56-stations-bias-im-e10-replay-isolieren).

**Grenzen — ehrlich benannt:**

- **Produktionsparität ist nicht garantiert.** Der Export ist eine heutige
  Rekonstruktion, nicht der Byte-Stand zum Entscheidungszeitpunkt. Fehlende
  historische Eingaben stehen in `missing_metadata`; ohne sie ist ein
  A/B- oder Ablationslauf ein Vergleich **innerhalb des rekonstruierten
  Modells**, kein Nachweis einer Produktionsverbesserung.
- **Ablation ≠ Ursachenbeweis.** Ein Schalter, der Bias oder Brier verbessert,
  zeigt einen Zusammenhang auf diesen Fällen. Wenige wiederholte
  Station-/Fenster-Episoden können das Ergebnis tragen; Fälle sind nicht
  unabhängig, Soft-Labels (`y = 0,5`) bleiben stehen.
- **Kein Holdout.** Ein Fix braucht eine zeitlich spätere, vorab festgelegte
  Prüfmenge; die bekannten Fälle dienen der Diagnose
  ([TODO](../planung/TODO.md#b56-stations-bias-im-e10-replay-isolieren)).
- **Ältere Quellbäume.** Fehlt im `vorher`-Baum `Ablation`,
  `minima_quantiles` oder `window_diagnostics`, meldet das
  `provenance.support`; dann läuft nur `baseline`, und die Parität bleibt
  verfügbar.
- `wait_stored_80_100` ist nach **gespeichertem** P ausgewählt; dadurch wandert
  kein Fall aus dem Vergleich, nur weil das neue P sinkt. Vergleiche
  `paired_n`, `flat_n` und `baseline_matches_stored_n`, bevor du Bias oder
  Brier deutest.
- Die Policy, Fensterwahl, Gate-Freigabe und ein neuer Vollkohorten-Replay
  sind nicht Teil dieses Tools.
