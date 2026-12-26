# Datenwerkzeuge — Referenz, keine Installationskette

> Stand: 28.11.2026 · App-Version 0.78.0. Nachschlagewerk für `data-tools/`
> und `analysis/`; der Ablauf steht in [INSTALL.md](../betrieb/INSTALL.md), der
> Dauerbetrieb in [BETRIEB.md](../betrieb/BETRIEB.md). Neu: der
> [Regime-Check](#regime-check-durchgabe-einer-steuer--oder-deckel-änderung).

## Inhaltsverzeichnis

- [Interne Einzelprogramme](#interne-einzelprogramme)
- [Datenformate](#datenformate)
- [Optionale vertiefte Stationsanalyse](#optionale-vertiefte-stationsanalyse)
- [12-Uhr-Regel-Check](#12-uhr-regel-check)
- [Niveaufehler-Diagnose in vier Stufen](#niveaufehler-diagnose-in-vier-stufen-phase-0-seit-0830)
- [Regime-Check](#regime-check-durchgabe-einer-steuer--oder-deckel-änderung)
- [Niveau-A/B (Phase 2)](#niveau-ab-phase-2-seit-0860)

## Interne Einzelprogramme

| Programm | Aufgabe |
|---|---|
| `collect_prices.py` | Ein Collector für alle Stadtsets, Round-Robin, ein Request-Budget, persistenter Zeitplan, JSONL-Puffer. `ring_prune()` löscht bestätigte Tage erst nach Dateibestätigung (v2-Cursor ≥ Größe) vorzeitig; die FIFO-Grenze (`RING_DAYS`) verwirft auch unbestätigte Dateien bewusst und protokolliert das in `meta/fifo_losses.jsonl` (A21-B1.1). |
| `polling_plan.py` | Gemeinsame Validierung, atomare JSON-Ausgaben, Prozesssperre und Request-Zeitplan. |
| `upload_influx.py` | Pi-Puffer nach InfluxDB auf dem NAS, UUID-Tags. Ack-Vertrag (A21-B1.1): Der Cursor je Tagesdatei in `meta/synced_until` (Schema v2) bestätigt nur **lückenlos verkettete Dateibereiche** in Datei-/Offsetordnung, mit `prefix_sha256` des bestätigten Präfixes — Ereigniszeit (`fetched_at_max`) ist Messgröße, nie Commit-Position; im Zweifel wird erneut gesendet (Punkt-Identität ist idempotent). Beschädigte vollständige Zeilen (ungültiges UTF-8, defektes JSON, falsches Schema) werden nach `meta/quarantine/` isoliert (Datei/Offset/Grund/Rohbytes), bevor der ACK an ihnen vorbeigeht; ein Dateischwanz ohne Zeilenumbruch bleibt unbestätigt (A21-B1.2). Weckt danach optional die NAS-Jobs (`POST /api/v1/jobs/trigger`, Issue 50): Die Antwort ist die Quittierung; bleibt sie aus, wird der Trigger mit Backoff (30 s … 15 min, höchstens 2 h) wiederholt und der Zustand über den Herzschlag gemeldet (B8, 0.38.0) — Details in [BETRIEB.md](../betrieb/BETRIEB.md#webhook-pi--nas-b8-seit-0380). |
| `fetch_history.py` | HTTP-Tagesdownload, gzip, Wiederholung und atomare `.part`-Übernahme. NAS-Zeitplanung bevorzugt über den Sync-Wrapper, nicht nur `--since yesterday`. |
| `discover_stations.py` | Vorläufige Auswahl aus Stationsmetadaten, ohne lange Preishistorie. |
| `ingest_history.py` | M2-Aufbereitung; gerasterte Daten sind nicht automatisch zeitgenaue Live-Beobachtungen. |
| `run_pipeline.py` | Optionale vertiefte Historien-/Stationsanalyse, kein Installationsbeginn mehr. Schützt Sets anderer Städte vor Überschreiben. |
| `export_influx.py` | Nur lesender Live-Export, bestehender Lesezugang über `--env-file`; `wait_until_ready()` prüft InfluxDB `/health` begrenzt und ohne Token, bevor Modell-Refresh oder Netzwerk-Prewarm lesen; keine InfluxDB-Einrichtung. |
| `road_route.py` | Routing für die vertiefte Umweg-/Kostenbewertung. |
| `swap_stations.py` | Tote oder ungeeignete Stationen 1:1 tauschen: liest die Modell-Fehler, sucht Ersatz aus der Kandidaten-CSV, validiert das ganze Set und schreibt **nur** den Vorschlag — Ablauf in [STATIONEN-TAUSCH.md](../betrieb/STATIONEN-TAUSCH.md). |
| `prune_influx.py` | InfluxDB verkleinern (Delete API per Zeitfenster oder Retention kürzen), damit die SSD nicht mit der 5-Jahre-Retention wächst — Hintergrund in [SPEICHER.md](../betrieb/SPEICHER.md). |
| `run_replay.py` | Walk-forward-/Operational-Replay über mehrere Ursprünge (A21-B5.3); `--record` schreibt Replay-Tage als Kohorten-Evidenz in den Store — Hintergrund in [REPLAY.md](REPLAY.md). |
| `replay_station_probability.py` | Punkt-in-Zeit-Parität und gepaarte Komponenten-Ablation auf gespeicherten Stations-Ereignissen (Anker, Niveau-Offsets, Residuenblöcke, adaptive Drift, Drift-Untergrenze, Punktpfad); feste Bins aus dem gespeicherten P, einfrierbare Fallliste, getrennte Parität für Rohbestand und Engine-Raster, seit 0.92.4 zusätzlich `--pair` mit Code-Hashes und `--require-pair-delta`, `--calibration` (aktive PIT-Hülle) und `--regime-ref auto` mit Herkunftsausweis — [REPLAY.md](REPLAY.md#gespeicherte-stations-ereignisse-punkt-in-zeit-parität-und-gepaarte-ablationen). |
| `ablation_missingness.py` | Reproduzierbare Missingness-Ablation der Engine (A21-B5.2, nur Engine-Imports) — [MISSINGNESS.md](MISSINGNESS.md). |
| `ops_acceptance.py` | NAS/Pi-Betriebsabnahme: Messrezept und maschinenlesbares Protokoll (A21-B5.4) — [BETRIEBSABNAHME.md](../betrieb/BETRIEBSABNAHME.md). |
| `ab_backtest.py` | Phase 2 (seit 0.86.0): gepaarter A/B-Backtest „Niveau-Lücke“ gegen „Niveau-entkoppelt“ auf denselben Ursprüngen — point-in-time-Label für sichtbare Niveauwechsel, Block-Bootstrap-KI, WIS/PICP95/sharpness/Brier sowie Ersparnis und Regret; Markdown- und JSON-Bericht, Abnahme in [LEVEL-ENTKOPPLUNG.md](LEVEL-ENTKOPPLUNG.md) → [Aufruf unten](#niveau-ab-phase-2-seit-0860). |
| `diagnose_level_gap.py` | Phase 0 (seit 0.83.0): Walk-forward über einen Influx-Export, der den veröffentlichten Median in vier Stufen (Profil → Punkt nach AR(2)/Drift/Lücke → roher Bootstrap-Median → `q50`) gegen beobachtete Preise bewertet; Bias/MAE je Horizont, Niveauwechsel-Tage und Mittagssegment — [Aufruf unten](#niveaufehler-diagnose-in-vier-stufen-phase-0-seit-0830), Methodik in [ANALYSE.md](ANALYSE.md#niveaufehler-in-vier-stufen-phase-0-seit-0830). |

Archiv und Polling kommen beide von Tankerkönig. Ein Modell kann die jüngsten
Polling-Daten allein verwenden, während das NAS trotzdem ein langes Archiv für
neue Städte, Vergleiche und Forschung erhält.

## Datenformate

Das NAS-Archiv enthält Tagesdateien als CSV oder CSV.gz:

```text
prices/YYYY/MM/YYYY-MM-DD-prices.csv.gz
  date,station_uuid,diesel,e5,e10,dieselchange,e5change,e10change
stations/YYYY/MM/YYYY-MM-DD-stations.csv.gz
  uuid,name,brand,street,house_number,post_code,city,latitude,longitude
```

Preisdateien sind Änderungsprotokolle, keine regelmäßigen Polling-Snapshots.
Original-Zeitstempel mit UTC-Offset und Änderungsflags aufbewahren; ein dichteres
Raster liefert keine zusätzlichen Beobachtungen. Unbekannter Öffnungsstatus
ist kein belegtes `open`. Der laufende NAS-Sync steht ausschließlich in
[INSTALL.md](../betrieb/INSTALL.md); Download-Optionen zeigt `fetch_history.py --help`.

Aufbereitete Analyse-CSVs verwenden folgendes Schema:

| Spalten | Verwendung |
|---|---|
| `timestamp`, `station_id`, `city`, `fuel`, `price` | Pflicht für die Engine; UUID, Stadtlabel, E5/E10/DIESEL, EUR/L. Zeitstempel möglichst mit UTC-Offset. |
| `station_name`, `brand`, `lat`, `lon` | Zusätzlich für die M2-Stationsselektion; Koordinaten in WGS84. |
| `status`, `source` | Optional; belegten Status und Bezugsweg erhalten. `history` und `influxdb` bezeichnen Bezugswege desselben Anbieters. |

## Optionale vertiefte Stationsanalyse

Nicht der Beginn der Installation: Für eine neue Stadt zuerst `tankapp.py add-city`
verwenden. Die historische Optimierung kann später auf dem NAS oder optional am
PC erfolgen. Dafür gelten `analysis/requirements.txt` und die Methodik in
[KONZEPT.md](../produkt/KONZEPT.md). `analysis/config.local.json` enthält Anker und
Bundesländer; diese private Datei nicht durch eine Beispielkonfiguration ersetzen.

- `analysis/station_selection.py --help`: Raster, Coverage-Gate (Default 85 %),
  Netto-Vorteil, Tankmenge, Zeit-/Spritkosten und Routing. Bei gerasterten M2-CSVs
  das Analyse-Raster passend wählen, etwa `--step-min 30`; fehlende Beobachtungen
  nicht durch beliebig lange Fortschreibung als Qualitätsnachweis ersetzen.
- **12-Uhr-Bodenkante (B30, seit 0.51.0):** Beide Offline-Werkzeuge
  (`analysis/station_selection.py`, `engine compare-stations`) werten nur
  Beobachtungen ab `price_law_local` aus — davor galt ein anderer Tagesrhythmus,
  und gemischt entsteht ein Muster, das es so nie gab. `--law-date` setzt die
  Kante (z. B. `2026-04-01T12:00`), `--ignore-law-floor` mischt bewusst für eine
  Gegenmessung; Konsolen- und Report-Zeile nennen Kante und Zähler. Liegt der
  ganze Bestand vor der Kante, bricht das Werkzeug mit Grund ab.
- `analysis/window_analysis.py --help`: Polling-Fenster auf vorhandenen Daten prüfen.
- Ausgaben bleiben lokal: `results/station_scores_<fuel>.csv`,
  `data/analysis/report_top10.md` und `data/analysis/figures/`.
- Preis-Zwillinge und explizite Ersatzvorschläge: [Engine-Referenz](ENGINE.md#preis-zwillinge).
  Ein Vorschlag ändert nicht das aktive Set und repariert keine Namenskollisionen.

Spezialfälle nur bei Bedarf: UUID-Migration und
[Engine-Diagnose](ENGINE.md).

## 12-Uhr-Regel-Check

`analysis/noon_rule_check.py --data <csv> --fuel E10` (seit 0.49.3).
Beantwortet auf dem echten Bestand die Frage, die am 17.09.2026 die
Tages-Panels in Zweifel zog: **Zeigen die beobachteten Preise überhaupt die
12-Uhr-Regel** (Erhöhung nur um 12:00, seit 2026-04-01 Gesetz,
`engine/config.py: price_law_local`) — oder trägt der Bestand noch das
Vorgesetzes-Muster, aus dem dann Zahlen wie „Günstigste Stunde 20–22 Uhr“
stammen?

**Ergebnis des Echteinsatzes (Live + Archiv-Kontrast):**
`BEFUND-12-UHR-REGEL.md` — Live regeltreu
(100 % am Mittagspunkt), Archiv zeigt den Regime-Wechsel 01.04.2026,
Folgearbeit als B30 ausgelagert.

### Welche Datenquelle?

Entscheidend ist die Ziel-Frage **vor/nach dem Gesetz** — und Influx allein
kann sie mit Ständen vor der UUID-Migration nicht beantworten:

- **Influx-Export** (`export_influx.py`) umfasst sicher nur die **UUID-Ära**:
  Der Uploader schreibt `station_id`-Tags erst seit der Migration
  (ca. 07.–09.09.2026,
  STATIONS-UUID-MIGRATION). Ältere
  Legacy-Punkte tragen nur den Stationsnamen; steht der mehrfach im aktiven
  Polling-Set (Namenszwilling wie „Aral Tankstelle“), bricht der Export
  bewusst ab — „mehrdeutig“, UUIDs werden nicht geraten, und weder darf ein
  Namenszwilling entfernt noch ein Punkt umgedeutet werden.
  `--uuid-only` exportiert sauber die UUID-Ära — das ist alles NACH dem
  Gesetz, der „vor“-Block bleibt also leer.
- **Archiv-M2-CSVs** (`data/ready/…` aus `ingest_history.py` /
  `run_pipeline.py`) tragen die Stations-UUID aus den Tankerkönig-Metadaten
  und reichen über den 01.04.2026 hinaus zurück — **das ist die Quelle für
  den Vorher/Nachher-Kontrast**. Fehlt der Zeitraum, aus den Rohdumps
  nachziehen (reine Standardbibliothek, kein venv nötig):

```bash
# Aus dem Repo-Wurzellauf: --raw nutzt automatisch data/raw/prices
# (find mit -name "*-prices.csv*" zeigt, dass es gefüllt ist); der Anker
# steht notfalls direkt am Aufruf, wenn analysis/config.local.json fehlt.
# Zeitraum vor den Gesetzesbeginn legen:
python data-tools/ingest_history.py \
    --since 2026-03-01 --out data/ready-noon --fuel e10 \
    --anchor "Frankfurt:50.11,8.68"
.venv-analysis/bin/python analysis/noon_rule_check.py \
    --data data/ready-noon/*.csv* --fuel E10
```

Der Ingest liest jeden Tagesdump mit reiner Standardbibliothek — für ein
halbes Jahr regionaler Bestand ist das ein Lauf auf Minuten, keiner auf
Sekunden. Fehlt der Raw-Baum doch, sagt der Fehlertext selbst, dass erst
`data-tools/fetch_history.py` laufen muss.

### Aufruf auf dem Daten-Host (NAS)

Drei Schritte; der Check braucht nur numpy/pandas, **keine** volle
Analyse-Werkstatt (matplotlib/holidays/engine werden nicht importiert):

```bash
cd /mnt/user/appdata/TankApp   # Repo-/appdata-Wurzel, dort liegen data/…

# 1) Export mit dem Influx-Lesezugang aus data/influx.env.
#    --since vor dem Gesetzesbeginn ansetzen, sonst fehlt der
#    Vorher/Nachher-Kontrast (Default deckt nur ~70 Tage ab — alles danach).
python data-tools/export_influx.py --fuel e10 \
    --env-file data/influx.env --since 2026-03-01 --out data/export_e10.csv

# 2) Analyse-Pakete einmalig (fehlen sie, sagt das Skript genau das).
python3 -m venv .venv-analysis
.venv-analysis/bin/pip install -r analysis/requirements.txt

# 3) Der Check — Konsole + data/analysis/report_noon_rule.md.
.venv-analysis/bin/python analysis/noon_rule_check.py \
    --data data/export_e10.csv --fuel E10
```

Ohne venv geht alternativ `python3 -m pip install --user -r
analysis/requirements.txt`; oder den Export auf den PC kopieren und dort
auswerten (die Analyse ist laut [INSTALL.md](../betrieb/INSTALL.md) ohnehin
NAS-oder-PC).

### Was gezählt wird

Vier Zählungen, getrennt nach Zeitraum vor/nach `--law-date`:

1. Anstiege ≥ Schwelle (Default 1 ct, wie die Engine) — am 12-Uhr-Punkt
   (± `--noon-tol-min`) vs. außerhalb; Intervalle über `--max-gap-min`
   sind nicht bewertbar (der Sprung könnte legal in der Lücke liegen) und
   werden separat ausgewiesen statt als Verstoß gezählt.
2. Stunde des Tagestiefs je Stationstag (Gates `--min-obs`/`--min-hours`,
   sonst misst man Polling-Lücken statt Preismuster).
3. Stunde des Tageshochs, gleiche Gates.
4. Medianer Sprung über die 12-Uhr-Kante (letzte Beobachtung davor →
   erste danach).

Erwartung unter der Regel: Anstiege konzentrieren sich auf den
12-Uhr-Punkt, das Tagestief wandert in den Block 6–12, das Hoch in
12–18, die Kante ist deutlich positiv (≈ Mittagssprung). Bleibt das
Abend-Tief stehen, stammen die Tages-Panels aus alten Mustern — dann ist
die Lektüre der App-Statistiken zu korrigieren, nicht das Panel.

Kein Modell, kein Schätzen; Ausgabe Konsole +
`data/analysis/report_noon_rule.md` (`--report`). Eingabe sind dieselben
CSVs wie für die Selektion (export via `data-tools/export_influx.py`).

## Niveaufehler-Diagnose in vier Stufen (Phase 0, seit 0.83.0)

`data-tools/diagnose_level_gap.py` beantwortet die Frage, **an welcher
Stelle** der Prognosekette der Niveaufehler entsteht — Methodik, Stufen und
Lesart in [ANALYSE.md](ANALYSE.md#niveaufehler-in-vier-stufen-phase-0-seit-0830).
Eingang ist ein Influx-Export im Observations-Schema (siehe
[Datenformate](#datenformate)); gelesen wird nur. Der Lauf braucht die
Engine-Abhängigkeiten (`requirements-dev.txt`, kein `analysis/`-venv).

```bash
cd /mnt/user/appdata/TankApp

# 1) Export: 42 Tage Training + Prüfzeitraum, also mindestens ~60 Tage.
python data-tools/export_influx.py --fuel e10 --env-file data/influx.env \
    --since 2026-10-01 --out data/engine/influx_e10.csv.gz

# 2) Diagnose: 14 Tage Walk-forward, drei Ursprünge je Tag, produktive
#    Modellparameter (profile_ar2, gemeinsame Ziehung, Day-Pair, B = 2000).
.venv/bin/python data-tools/diagnose_level_gap.py \
    --history-csv data/engine/influx_e10.csv.gz --fuel e10 \
    --station <uuid> --days 14 --origin-times 08:30,12:30,15:30 \
    --json results/diagnose_level_gap_e10.json

# optional: mit PIT-Kandidat je Tag wie der NAS-Lauf (teuer, ein Backtest je Tag)
#   --calibration-days 21
# optional: Rohzeilen (Ursprung × Ziel × Punkt × Stufen) als CSV
#   --rows-csv results/diagnose_level_gap_e10_rows.csv
```

Ohne `--station` laufen alle Stationen der Datei; `--until YYYY-MM-DD`
setzt das exklusive Ende (Default: letzter vollständiger Tag). Der
Konsolenbericht zeigt je Schnitt (alle / Niveauwechsel / stabil /
`steps == 0` / `steps > 0`) eine Tabelle Ziel × Stufe mit Bias und MAE in
ct/L; das JSON trägt Zusammenfassung, Ursprungsliste (`level_gap_eur`,
`drift_eur_per_day`, `ar_state_reset`, Dauer) und Tagesflags. Rückgabewert
0, wenn mindestens ein Ursprung bewertet wurde; Ursprünge mit zu kurzer
Historie werden übersprungen und im Bericht genannt, nicht geraten.
Bisher nur gegen synthetische Reihen gefahren (`tests/test_diagnose_level_gap.py`);
der Befund über den echten Bestand steht aus
([LUECKEN](../planung/LUECKEN.md#ausstehender-betriebsnachweis)).

## Niveau-A/B (Phase 2, seit 0.86.0)

`data-tools/ab_backtest.py` vergleicht die frühere Niveau-Lücke (A:
`level_anchor="legacy"`, `anchor_projection=False`) mit dem entkoppelten
Modell (B: `level_anchor="adaptive"`, `anchor_projection=True`) **gepaart** --
gleiche Ursprünge, gleiches Trainingsfenster, gleiche Policy; einziger
Unterschied ist der Niveau-Modus. Ohne `--history-csv` läuft ein
deterministischer Testmarkt (kein Echt-Daten-Nachweis). Methodik und
Abnahmeregel: [LEVEL-ENTKOPPLUNG.md](LEVEL-ENTKOPPLUNG.md).

```bash
# synthetischer Lauf (Default: 70 Tage Testmarkt, 28 Tage Holdout)
.venv/bin/python data-tools/ab_backtest.py \
    --markdown results/ab_synthetisch.md --json results/ab_synthetisch.json

# echter Lauf: Observations-Export, zeitlich unangetastetes Holdout
.venv/bin/python data-tools/ab_backtest.py --history-csv data/engine/influx_e10.csv.gz \
    --fuel e10 --station <uuid> --holdout-days 28 --bootstrap-samples 2000 \
    --markdown results/ab_e10.md --json results/ab_e10.json
```

`--holdout-days` steht auf 28, nicht auf 14: Die Abnahme braucht mindestens
fünf Tagesblöcke mit **sichtbarem** Niveauwechsel. Reicht die Stichprobe
nicht, lautet das Urteil `inconclusive` („ohne Aussage“) und der Lauf nennt
den Grund samt Abhilfe — er meldet dann ausdrücklich **kein** „nein“. Das
Werkzeug läuft **nicht** im Tagesbetrieb und nicht über `nas-up`;
Einordnung, Kadenz und die beiden automatisierten Teile (CI-Wächter
`tests/test_ab_guard.py`, wiederkehrender Timer-Beleg über `--record-dir` und
`--strict`): [LEVEL-ENTKOPPLUNG.md](LEVEL-ENTKOPPLUNG.md#was-automatisiert-ist--und-was-nicht).

Der Rückgabewert beschreibt den **Lauf**, nicht das Urteil: 0, sobald
mindestens ein Punkt bewertet wurde — auch wenn Modell B das Kriterium
verfehlt (`model_b_adopted: false` im Bericht). Fehlende Datei, keine
beobachteten Preise oder kein auswertbarer Punkt enden mit Exit-Code 1 und
einer Meldung. `--help` listet alle Schalter (Ursprünge, Horizontzeiten,
Niveauwechsel-Schwelle, Blockzahl des Bootstraps).

## Regime-Check: Durchgabe einer Steuer- oder Deckel-Änderung

`analysis/regime_check.py` (neu 19.09.2026). Anlass ist der Tankrabatt
(−17 ct/L ab 01.10.2026, befristet bis 31.12.2026) und der mögliche
Spritpreisdeckel (KHPV-Entwurf 02.12.2026; technischer KHPV-Layer in
`app/khpv.py`/`tankapp.py khpv`, kein amtlicher Wert hinterlegt).
Befund, Konzept und Messtabellen:
`BEFUND-UX-MATH-2026-09-19.md` **Teil 5**.

Der Check beantwortet die Frage, die jede Regime-Behandlung voraussetzt:
**Wie stark, wie schnell und wie unterschiedlich gibt der Bestand eine
angekündigte Preisänderung tatsächlich durch?** Geschätzt werden je Station und
Sorte der Kanten-Tag `t_hat`, der Betrag `delta_ct` (slot-gematchte robuste
Differenz — der Vergleich je 5-Minuten-Slot entfernt die Tagesform, die sonst
mit 17 ct Spanne in den Betrag hineinläuft), ein Tagesblock-Standardfehler, die
Verzögerung in Tagen und die Durchgabe in Prozent.

**Der eigene Bestand enthält bereits zwei Kanten.** Das Archiv reicht bis
2025-09-09 (`docs/referenz/API.md`: `archive_since`) und umfasst damit den
Mai-Juni-Tankrabatt 2026 mit Start (01.05., Senkung) und Ende (01.07.,
Erhöhung). Das Rabatt-**Ende** ist derselbe Schock in derselben Richtung wie
das Rabatt-Ende am 01.01.2027 — wer den Januar vorbereiten will, misst den
Juli. Deshalb ist dieser Check Phase 0 des Befunds und keine Vorstudie.

### Aufruf auf dem Daten-Host (NAS)

```bash
# Juli-Kante (Rabatt-Ende, Erhöhung um +17 ct) auf dem echten Bestand
python data-tools/export_influx.py --fuel e10 --env-file data/influx.env \
    --since 2026-06-15 --out data/export_e10_juni_juli.csv
python analysis/regime_check.py --data data/export_e10_juni_juli.csv \
    --fuel E10 --break 2026-07-01 --announced-ct 17.0

# Ohne --break wird die Kante je Station gesucht (--detect ist Default):
python analysis/regime_check.py --data data/export_e10_juni_juli.csv --fuel E10

# Diesel getrennt — die Energiesteuersätze unterscheiden sich je Sorte
# (Benzin 65,45 ct/L, Diesel 47,04 ct/L), eine globale Zahl wäre falsch.
python analysis/regime_check.py --data data/export_diesel_juni_juli.csv \
    --fuel DIESEL --break 2026-07-01 --announced-ct 14.04
```

`--announced-ct` ist **vorzeichenbehaftet**: `-17` für eine Senkung, `+17` für
eine Erhöhung; `durchgabe_pct = 100` bedeutet vollständige Durchgabe.
`--cutoff` begrenzt die Schätzung auf Daten vor einem Zeitpunkt — derselbe
Zukunftsleck-Schutz wie im Fit (`tests/test_regime_check.py` nagelt ihn).
Der Messpfad braucht nur numpy/pandas (`analysis/requirements.txt`), keine
Engine; Bericht nach `data/analysis/report_regime.md`.

### Befund-Zahlen nachrechnen

```bash
python -m pip install -r engine/requirements.txt   # einmalig
python analysis/regime_check.py --simulate         # Szenarien A, B, C
python analysis/regime_check.py --simulate --scenarios C
```

`--simulate` fährt Rolling-Origin-Läufe der **echten**
`engine.models.fit`/`predict`-Kette über einen Bruch: Status quo, der
hartkodierte Daten-Abzug, das Schritt-Dummy-Äquivalent und die Variante mit
geschätzter Kante, jeweils mit Bias, Intervallbreite und `P_besser` gegen die
Wahrheit — plus die Projektions-Lemmata (Regime-Kante gegen 12-Uhr-PAVA,
Deckel-Clip vor/nach der Projektion). **Die Reihen sind synthetisch**, auf die
Live-Messwerte der
12-Uhr-Regel kalibriert
(Tagesspanne 17 ct, Tief Median 7 Uhr, Hoch Median 12 Uhr, 44 % Mittagssprünge
≥ 2 ct); die Kalibrierung steht unter Test. Sie belegen Mechanismen und
Vorzeichen, keine Beträge für den Echtbestand — die liefert der Messpfad oben.
