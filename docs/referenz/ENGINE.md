# Engine-Referenz — optionale Modellwerkstatt

> Stand: 22.09.2026 · App-Version 0.67.0. Werkstatt-Referenz für `engine/` —
> **keine Installations-Checkliste**. Einrichtung: [INSTALL.md](../betrieb/INSTALL.md),
> Betrieb: [BETRIEB.md](../betrieb/BETRIEB.md), Methodik im Überblick:
> [ANALYSE.md](ANALYSE.md). Früher lag diese Datei als `engine/README.md` neben
> dem Code; Dokumentation hat jetzt einen Ort (`docs/`).

## Inhaltsverzeichnis

- [A21-B4 Zeitblöcke und Draw-Veröffentlichung](#a21-b4-zeitblöcke-und-draw-veröffentlichung)
- [Bezugsweg-Regel](#bezugsweg-regel-für-die-entwicklung)
- [12-Uhr-Regel](#12-uhr-regel-preiserhöhungen-nur-um-1200-uhr)
- [Schlüssel-Übersicht](#welcher-schlüssel-wird-wofür-verwendet)
- [HTTP 401](#bereits-eingerichtet-aber-http-401)
- [RPi schreibt, PC scheitert](#rpi-schreibt-erfolgreich-aber-der-pc-scheitert-beim-lesen)
- [Browser-Abfrage](#browser-abfrage-funktioniert--anderes-projekt-schreibt-erfolgreich)
- [Preis-Zwillinge](#preis-zwillinge)
- [PowerShell & Python](#1-powershell-und-python-vorbereiten)
- [Softwaretests](#2-optionale-softwaretests-ohne-daten--schlüssel--nas)
- [Echte Daten wählen](#3-echte-daten-auswählen--a-oder-b)
- [Datenqualität & Backtest](#4-datenqualität-und-backtest-auf-dem-pc)
- [Modell fitten](#5-modell-fitten-und-prognose-erzeugen)
- [Messgrundlagen B0](#messgrundlagen-b0-seit-0560)
- [Modellstand-Identität (seit 0.90.0)](#modellstand-identität-seit-0900)
- [Fold-Cache-Vertrag (seit 0.90.0)](#fold-cache-vertrag-seit-0900)
- [Modell-Vertragsmatrix M1](#modell-vertragsmatrix-m1-seit-0700)
- [Abnahme der 24-h-Kurve](#abnahme-der-24-h-kurve-seit-0920)
- [Signierter Nutzen (Phase 3, WP1)](#signierter-nutzen-phase-3-wp1-seit-0860)
- [Erreichbares Fenster-Quantil (Phase 3, WP2)](#erreichbares-fenster-quantil-phase-3-wp2-seit-0860)
- [Entscheidungsfreigabe als Produkt-Blocker](#entscheidungsfreigabe-als-produkt-blocker-a5m7-seit-0700)
- [Häufige Probleme](#6-häufige-probleme-am-windows-pc)
- [Collector am PC prüfen](#7-optional-collector-am-pc-mit-dataapikeytxt-prüfen)
- [Noch offen M3](#noch-offen-in-m3)
- [Numerische Pfade: Produktionsstand](#numerische-pfade-produktionsstand-seit-abschluss-teil-b-30112026)

---


**Keine Installations-Checkliste.** Der einzige Einstieg und die Reihenfolge
stehen in [INSTALL.md](../betrieb/INSTALL.md): Gütersloh sammeln, Live-GUI anbinden,
NAS-Archiv parallel füllen, danach automatische Berechnung/Empfehlungen.

Der gebündelte NAS-App-Dienst führt Archivabruf, Aufbereitung und Fits aus. Der Windows-PC
kann optional schneller rechnen; dafür vorhandenes Python 3.11+ verwenden,
**keine neue venv erforderlich**. Für `tankapp.py add-city` und `history-sync`
sind auch die untenstehenden Python-Pakete nicht nötig.

## A21-B4 Zeitblöcke und Draw-Veröffentlichung

`engine.timeblocks.block_key_utc` bildet die lokale Kalendergrenze auf einen
UTC-Identitätsstempel ab. Die IDs in `engine.probabilities.block_ids` sind
chronologisch sortierte numerische Codes; `block_starts` liefert dieselben
Grenzen als monotone UTC-Timestamps. Die Berechnung ist timezone-aware und
behandelt den fehlenden Frühjahrs-Slot, Mitternacht und beide Folds der
Herbststunde ohne naive lokale `floor`-Vergleiche. Das gilt für 24-, 72- und
168-Stunden-Indizes.

Die 24-h-Entscheidungsveröffentlichung enthält zusätzlich `suffix_minima` für
den ersten Block. Das Artefakt enthält die echten Restblock-Minima je Draw;
im Produktions-JSON ist die Matrix als `uint16_delta_1e4_from_block_minimum`
platzsparend serialisiert. Ein Fenster nach `now` ersetzt damit nicht mehr ein
Ganzblock-Minimum durch eine unmarkierte Schätzung. Für einen Deadline-Schnitt
fehlt absichtlich ein Präfix-Artefakt; die API setzt die P dann auf `null` und
nennt die fehlende Evidenz. Alte Veröffentlichungen werden als
`legacy_whole_block` markiert, nicht rückwirkend als exakte Suffixe ausgegeben.

## Bezugsweg-Regel für die Entwicklung

`engine bootstrap` erzeugt eine abgeleitete CSV samt `.policy.json` aus vorhandenen
Archiv- und Influx-CSV-Dateien. Ein Datenanbieter, zwei Bezugswege. Archiv nur
vor dem ersten Live-Verfügbarkeitsbucket; danach Polling, ohne Archiv-Reparatur
von Live-Lücken oder Öffnungsstatus-Sperren. Unbekannter Archivstatus bleibt unbekannt.
Nach standardmäßig 90 vollständigen lokalen Tagen mit täglich mindestens 95 %
verwertbaren Antworten und frischer letzter Antwort entfällt die Archiv-Vorgeschichte
je UUID/Kraftstoff aus der abgeleiteten Datei. `--polling` berücksichtigt die
Kadenz des gemeinsamen Stadtplans; bei abweichendem Collector-Intervall oder
explizitem Ein-Stadt-Collector `--expected-poll-minutes` passend angeben.
Das Modell verwendet standardmäßig nur die letzten 42 Tage. **Das NAS-Roharchiv
und sein Sync laufen unabhängig davon weiter**, auch für ein Jahr oder mehr.

Die M2-CSVs können bereits rückwärts beschriftete Median-Buckets und Fortschreibungen
enthalten. Bootstrap macht daraus keinen zeitgenauen Live-Replay. Der NAS-Dienst
verwendet deshalb `app/history.py`: rohe Änderungsereignisse mit exakten,
offsetbehafteten Zeitstempeln, Änderungsflags und Löschsperren, keine M2-Median-
Buckets. Der Rohbestand wird nicht gelöscht. `app/refresh.py` bündelt Export,
Bootstrap, Fits, retrospektiven Backtest und atomare Veröffentlichung; diese
kann mit `python tankapp.py refresh-models` auch optional lokal angestoßen werden.
Out-of-sample-Kalibrierung, Betriebs-Replay und echte Güteabnahme bleiben offen.
`decision_ready=false` und `calibrated=false` bleiben deshalb richtig.

Entwicklerbeispiel (kein täglicher Bedienablauf):

```powershell
py -3 -m pip install -r engine/requirements.txt
py -3 -m engine bootstrap --data "data/ready/*_hist.csv*" data/engine/influx_e10.csv.gz --polling data/analysis/stations/polling.json
```

Zielsystem ist das **Linux-NAS** (und jedes Linux/PC-Entwicklungssystem):
dort lauten dieselben Befehle `python3` mit Schrägstrichen —

```bash
python3 -m pip install -r engine/requirements.txt
python3 -m engine bootstrap --data "data/ready/*_hist.csv*" data/engine/influx_e10.csv.gz --polling data/analysis/stations/polling.json
```

Die weiteren `py -3`-Befehle dieses Dokuments sind Windows-PC-Schreibweise
(optionaler schneller Rechenweg); jede Zeile läuft auf Linux als
`python3 <dieselbe Aufrufzeile>` ohne `py -3`-Prefix.

Ohne Live-Export nur die vorhandenen Archiv-CSVs angeben. Zum Nachweis von 90
Tagen mindestens diesen Zeitraum exportieren; der Exporter-Default von 70 Tagen
reicht dafür nicht. Beispielsweise mit `--since` einen Zeitpunkt 120 Tage vor
jetzt wählen. Exporte sind nicht der dauerhafte Archivspeicher: der liegt auf dem NAS.

## 12-Uhr-Regel: Preiserhöhungen nur um 12:00 Uhr

Seit 2026-04-01 dürfen Tankstellen in Deutschland den Preis nur um 12:00 Uhr
erhöhen; Senkungen sind jederzeit möglich (`price_law_local` in der
`Config`). Die Engine überträgt das auf drei Ebenen:

1. **Strukturmodell:** Neben den Harmonischen und Wochentags-Dummies trägt ein
   Mittags-Schritt („nach 12:00 Uhr, ab Gesetzesbeginn“) das eigene
   Nachmittag-Niveau direkt ab. Die Harmonischen müssen den täglichen
   Sprung dadurch nicht mehr als glatte Kurve nachzeichnen — eine Prognose
   zeigt deshalb keinen unrechtmäßigen intraday-Anstieg mehr.
2. **Prognose-Projektion:** Median und jede Bootstrap-Path werden je Segment
   [12:00 Uhr, nächste 12:00 Uhr) auf *nicht-steigend* projiziert
   (Pool-adjacent-violators). Der erlaubte Sprung liegt exakt an der
   Segmentgrenze und bleibt erhalten; Segmente, die vor dem Gesetzesbeginn
   begannen (z. B. in alten Backtests), werden nicht projiziert. NaN bleibt
   NaN — über Lücken hinweg wird nicht gekoppelt.
3. **Datenqualität statt stiller Korrektur:** Beobachtete Anstiege von
   mehr als 1 ct, deren neuer Preis außerhalb von **11:55–12:30 Uhr
   Ortszeit** (inklusive) gepollt wurde, werden im Fit als
   `law_rise_outside_noon` gezählt und im Backtest-Report ausgewiesen.
   Die aufgerundeten Verfügbarkeits-Rasterpunkte sind nicht die Poll-Zeitpunkte:
   Das Diagnosefenster toleriert verspätete Polls und verschiebt nicht die
   Segmentgrenze der Prognose-Projektion.
   Fehlende oder ungültige Zeit-Herkunft bei einem zu prüfenden Preisanstieg
   bricht den Fit ab. Der Vergleich überbrückt keine ungültigen/geschlossenen
   Preiszustände; der wahre Änderungszeitpunkt zwischen zwei Polls bleibt
   unbekannt. Solche Punkte sind mögliche Datenartefakte (z. B. gemeldete
   Zwischenstände) oder Regelverstöße; sie verbleiben im Modell und werden
   nicht still gelöscht. Backtest-Cache-Schema 6 invalidiert ältere Diagnosen;
   Schema 7 (0.87.0) tut dasselbe für die neue Niveau-Drift-Unsicherheit der
   Bootstrap-Pfade, weil sich die Verteilung ohne Änderung von Kern oder
   Config verschiebt. Schema 10 (0.92.0): stufenbereinigte Tagesniveaus und
   Niveau-Angleichung an Steuerkanten. Schema 12: Polling-Toleranz und
   konstante Trainingspreise ohne künstliche Feiertags- oder Drift-Amplitude.

<details>
<summary>Entwicklerdiagnose und manuelle Einzelwerkzeuge — nur bei Bedarf</summary>

## Welcher Schlüssel wird wofür verwendet?

| Was du am PC machen willst | Zugangsdaten |
|---|---|
| Automatisierte Tests ausführen | **Keine**; die Tests verwenden temporäre Testdaten und kontaktieren das NAS nicht. |
| Vorhandene Analyse-CSVs prüfen / backtesten / fitten | **Keine**; die Dateien liegen bereits auf deinem PC. |
| Aktuelle Preise mit dem Collector abfragen | **`data\apikey.txt`**: vorhandener Tankerkönig-Schlüssel, wird automatisch gelesen (§7). |
| Live-Historie aus InfluxDB exportieren | **Separater InfluxDB-Lese-Token**. Empfohlen: vier Konfigurationswerte in `data\influx.env`, mit `--env-file` laden (§3B). Für diesen PC-Ablauf keine zweite Token-Datei verwenden. |

**`data\apikey.txt` nicht mit einem InfluxDB-Token überschreiben.** Es sind zwei
verschiedene Zugänge. Schlüsseldateien bleiben privat; `data\` ist gitignored.
Die Schlüssel nicht in Chat, Git oder ausgeschriebene Terminal-Befehle kopieren.

## Bereits eingerichtet, aber HTTP 401?

**Bei `--env-file data/influx.env` bleiben.** Ein 401 ist eine Antwort eines
HTTP-Dienstes, keine fehlende lokale Datei. Der Zugriff wird verweigert: möglich
sind ein falscher/deaktivierter Token, fehlendes Leserecht, die falsche
Organisation/Instanz oder ein vorgeschalteter Proxy. Ein zwischenzeitlicher
Timeout ist ein zusätzlicher Transportfehler; bloßes Wiederholen oder Wechseln
zwischen `python` und `python.exe` löst die Berechtigung nicht.

Unter §3B steht der genaue Klickpfad zum **neuen InfluxDB-Lese-Token** und der
kurze Test `--check-connection`, der Health und Bucket-Zugriff getrennt prüft.
`data/influx-token.txt`, `$env:TANKAPP_INFLUX_TOKEN` und `Get-Content data/apikey.txt`
werden für diesen Ablauf **nicht benötigt**. Die Engine bekommt weder den
Tankerkönig-Key noch das Passwort deiner Browser-Anmeldung.

## RPi schreibt erfolgreich, aber der PC scheitert beim Lesen?

Das ist kein Widerspruch: Der RPi-**Uploader** benutzt `POST /api/v2/write`,
der PC-**Exporter** `POST /api/v2/query`. Ein InfluxDB-Token kann für denselben
Bucket nur Schreibrechte haben. Die Datenansicht im Browser verwendet zudem
die Rechte deiner Browser-Anmeldung, nicht zwingend diesen API-Token.
Gemeint ist hier `TANKAPP_INFLUX_TOKEN` des Uploaders; der Tankerkönig-Key des
Collectors ist ein anderer Zugang.

**Bei einem Netz-/Lesefehler den Token aber nicht erneut blind wechseln.**
`/health` ist ein eigener GET ohne Token. Sein Erfolg beweist, dass dieser
Aufruf klappt, nicht dass auch der POST und dessen komplette Antwort ankommen.
Der Windows-PC kann andere Proxy-/VPN-/Netzfilter-Einstellungen nutzen als der Pi.
Vergleiche URL, Organisation und Bucket lokal mit der Uploader-Konfiguration,
ohne deren Inhalte oder Schlüssel zu posten.

Der aktualisierte Verbindungstest zeigt deshalb zusätzlich den von `urllib`
vorgesehenen HTTP-Weg sowie bei Fehlern **Phase, HTTP-Status, Fehlerklasse,
`errno` und gegebenenfalls `winerror`**. Rohe Fehlermeldungen, Proxy-Adressen und
Zugangsdaten bleiben ausgeblendet. Details und ein gezielter Proxy-Vergleich
stehen in §3B; zunächst denselben Standard-Test mit unverändertem Token ausführen.

## Browser-Abfrage funktioniert / anderes Projekt schreibt erfolgreich

Eine Data-Explorer-Antwort mit `prices`, den numerischen Feldern `e10`, `e5`,
`diesel` und einem getrennten String-Feld `status=open` passt zum vorhandenen
Datenmodell. Mehrere Tabellen sind bei `limit(n: 1)` normal: Das Limit gilt
**pro Serie/Tabelle**, nicht einmal über alle Kraftstoffe zusammen.

Der Authorization-Header bleibt bei beiden Operationen **`Authorization: Token …`**.
Der Unterschied liegt in Ziel und Datenformat:

| Zweck | Endpunkt | Content-Type / Inhalt |
|---|---|---|
| Schreiben, wie im RPi-/Smarthome-Projekt | `/api/v2/write?org=…&bucket=…&precision=s` | `text/plain`, Influx Line Protocol |
| Lesen für TankApp | `/api/v2/query?org=…` | `application/vnd.flux`, Flux-Abfrage als UTF-8-Text; Antwort CSV |

In `data/influx.env` bleibt **nur die Basisadresse** bei `TANKAPP_INFLUX_URL`;
keine vollständige `/api/v2/write?...`-URL hineinkopieren. Der Bucket `tankapp`
steht bei Leseabfragen im Flux-Code. Rechte für `smarthome` gelten nicht automatisch
auch für `tankapp` – bei einem Verbindungs-Reset den Token trotzdem nicht blind tauschen.

Der Exporter verwendet jetzt den
[dokumentierten Flux-Textmodus](https://docs.influxdata.com/influxdb/v2/query-data/execute-queries/influx-api/)
und im Verbindungstest dieselbe einfache Abfrage wie im Data Explorer:
`from` → `range` → `filter` → `limit(n: 1)`. Die bisherige JSON-Form mit
Dialekt-Einstellungen ist ebenfalls Bestandteil der API; die Vereinfachung ist
**ein gezielter Kompatibilitätstest**, kein Beweis für die Ursache von WinError 10054.
Es sind keine neue Schlüsseldatei, andere Berechtigungen oder Änderungen am NAS nötig.

## Preis-Zwillinge

Optionale Analyse, keine Installationsaufgabe: `engine compare-stations` vergleicht
originale UUID-getrennte Historien, nicht Stationsnamen oder einzelne aktuelle Preise.
Mit vorhandenen Engine-Paketen beispielsweise:

```powershell
py -3 -m engine compare-stations --data "data/ready/*.csv*" --polling data/analysis/stations/polling.json --poll-city Frankfurt --brand ARAL
```

Ausgabe: `results/engine/price_twins/report.md` und `report.json`. Seit 0.51.0
zählt der Vergleich nur Beobachtungen ab der 12-Uhr-Bodenkante (`--law-date`,
Default `price_law_local`; `--ignore-law-floor` mischt bewusst für eine
Gegenmessung) — Report und Konsole nennen Kante und ausgeblendete Punkte.
Zu kurze oder lückenhafte gemeinsame Historie ist kein Beleg für Preisgleichheit. Bei
unterschiedlichen Preisverläufen beide Stationen vorerst behalten. Eine mögliche
Redundanz ist ein Prüfhinweis, keine automatische Ausschlussentscheidung; auch
Nutzbarkeit und Standort zählen.

Nach manueller Prüfung kann `run_pipeline.py` mit `--exclude-uuid` und einem
**separaten** `--out-stations` einen Ersatzvorschlag aus bestehenden Kandidaten
berechnen. Die bisherigen Routing-/Kostenparameter beibehalten; `--skip-select`
nur bei passenden, unveränderten Scores/Metadaten. Dafür gelten zusätzlich die
Pakete aus `analysis/requirements.txt`. Ohne separates Ziel wird der Ausschluss
abgelehnt. Keine Kandidaten erfinden oder Grenzen lockern, um das Set aufzufüllen.

**Nicht als Reparatur vermischter Influx-Namensserien aktivieren.** Erst die
UUID-Identität der Stationen klären; Vergleich und Vorschlag migrieren
keine Daten. Alte Daten oder Ack-Dateien nicht löschen/zurücksetzen. Der gebündelte
Aktivierungsbefehl `tankapp.py activate-polling` ist ausdrücklich nur für die
Addition neuer Stadtsets gedacht und weist Änderungen bestehender Sets ab.

## 1. PowerShell und Python vorbereiten

Öffne **PowerShell im TankApp-Ordner** (z. B. über das Terminal von VS Code).
Alle folgenden Befehle laufen dort, nicht im Unterordner `engine`:

```powershell
Get-Location
Test-Path .\engine\requirements.txt
py -3 --version
```

`Test-Path` muss `True` liefern. Python muss **3.11 oder neuer** sein.
Falls `py` fehlt, Python mit Python-Launcher installieren und PowerShell neu öffnen.
Falls `py -3` eine ältere Version auswählt, eine aktuelle Version installieren
oder beim Aufruf gezielt z. B. `py -3.11` statt `py -3` verwenden.

Vorhandenes Python verwenden; eine freiwillige bestehende Umgebung darf bleiben.
Für Softwareentwicklung (nicht den normalen Betrieb) die Testpakete installieren:

```powershell
py -3 -m pip install -r requirements-dev.txt
```

Keine `Activate.ps1`, keine Änderung der ExecutionPolicy. Bei Paketkonflikten
nicht mit `--break-system-packages` erzwingen; das verwendete Python prüfen.

## 2. Optionale Softwaretests (ohne Daten / Schlüssel / NAS)

```powershell
py -3 -m pytest -q -n auto
py -3 -m ruff check engine data-tools/export_influx.py tests
py -3 -m ruff format --check engine data-tools/export_influx.py tests
```

Erwartet: Tests erfolgreich, Lint/Formatprüfung ohne Fehler. Die Fixtures werden
nur in temporären Testverzeichnissen erzeugt, nicht im Live-Puffer oder Bucket.
**Grüne Softwaretests sind noch kein Gütenachweis deiner Preisprognosen.**

## 3. Echte Daten auswählen – A oder B

Für die folgenden Auswertungen brauchst du das **aktive Polling-Set aus M2**
auf dem PC. Es wird nicht mit Git heruntergeladen, weil es private Daten enthält:

```powershell
Test-Path .\data\analysis\stations\polling.json
```

Erwartet: `True`. Falls es fehlt, deine vorhandene Originaldatei an diesen Ort
kopieren; den laufenden Collector dafür nicht neu konfigurieren. Mit `--polling`
werden genau die ausgewählten UUIDs geprüft. Fehlende Stationen werden nicht
still aus der Auswertung ausgeschlossen.

### A. Vorhandene M2-Historie auf dem PC – empfohlener Einstieg

Wenn deine aufbereiteten CSV-Dateien noch unter `data\ready\` liegen, kannst du
**direkt ohne API-Key und ohne InfluxDB-Verbindung** weitermachen:

```powershell
Get-ChildItem .\data\ready\*.csv* | Select-Object Name, Length
$Daten = @('data/ready/*.csv*')
```

Es müssen tatsächliche `.csv`/`.csv.gz`-Dateien im Analyse-Schema vorhanden sein,
nicht nur rohe Tankerkönig-Tagesdateien oder der JSONL-Puffer des Collectors.
Wenn sie woanders liegen, den Pfad in `$Daten` entsprechend anpassen.
Die Engine löst das Muster `*.csv*` selbst auf.

**Jetzt mit §4 fortfahren.** Abschnitt B ist nur nötig, wenn du zusätzlich oder
stattdessen die laufende InfluxDB-Historie verwenden willst.

### B. Optional: Live-Historie vom NAS auf den Windows-PC exportieren

Der PC muss das NAS erreichen können (im selben Netz oder über eine bereits
vorhandene VPN-Verbindung). Die folgende Adresse entspricht der bestehenden
Installation; falls dein NAS anders erreichbar ist, hier und in der URL anpassen:

```powershell
Test-NetConnection -ComputerName 192.168.178.61 -Port 8086
```

Erwartet: `TcpTestSucceeded : True`. Den Port nicht dafür ins Internet freigeben.

#### Bei HTTP 401: den richtigen Token erzeugen und prüfen

1. **Die bestehende InfluxDB auf dem NAS** im Browser öffnen (Adresse oben),
   nicht die Tankerkönig-Webseite und nicht die NAS-Verwaltungsoberfläche.
   Mit deinem vorhandenen InfluxDB-Benutzer anmelden. Eine erfolgreiche
   Browser-Anmeldung ersetzt **keinen API-Token**.
2. In InfluxDB die **bestehende Organisation `gtwrlab`** wählen und unter
   **Data / Load Data → Buckets** prüfen, dass dort `tankapp` vorhanden ist.
   Falls Namen abweichen, die tatsächlichen Namen in `data/influx.env` verwenden.
   **Keine neue Organisation/DB anlegen, keine bestehende Installation zurücksetzen.**
3. **Data / Load Data → API Tokens → Generate API Token** öffnen. Je nach
   UI-Version heißt der passende Typ **Custom API Token** oder **Read/Write Token**.
4. Beschreibung z. B. `TankApp-PC-Lesen`; im Bereich **Read / Lesen** ausschließlich
   den vorhandenen Bucket **`tankapp`** auswählen. **Write / Schreiben leer lassen.**
   Kein All-Access-/Admin-Token nötig. Ein nur zum Schreiben berechtigter
   Uploader-Token reicht zum Exportieren nicht unbedingt aus.
5. **Generate / Save** klicken und sofort den **vollständigen Token-Wert** kopieren
   und privat sichern. Nicht seine ID, Beschreibung, Benutzername oder Passwort.
   Bei neueren Versionen lässt sich der volle Wert später nicht erneut anzeigen;
   wenn du ihn nicht mehr hast, einen neuen Lese-Token erzeugen.
6. In **`data/influx.env` nur den Wert hinter `TANKAPP_INFLUX_TOKEN=`** ersetzen,
   Datei speichern und den Verbindungstest unten starten. In dieses Feld kommt
   weder der Tankerkönig-Key noch die gesamte Konfigurationsdatei.

**Collector und die bisherigen Zugangsdaten bleiben unverändert.**
Für den PC einen eigenen Lese-Token erstellen, nicht den laufenden Dienst
mit dem PC-Token umkonfigurieren. Die Stations-ID-Migration aktualisiert nur den
Uploader-Code und verwendet beim Replay dessen vorhandenen Schreibzugang. Anleitung des Herstellers:
[InfluxDB-API-Token anlegen](https://docs.influxdata.com/influxdb/v2/admin/tokens/create-token/).

#### Empfohlen: komplette Konfiguration als Datei laden

Die vier Werte gehören zusammen in eine eigene private Datei **`data\influx.env`**.
Nicht die Collector-Datei `data\apikey.txt` dafür verwenden oder überschreiben:

```powershell
New-Item -ItemType Directory -Force -Path .\data | Out-Null
notepad .\data\influx.env
```

Diesen Aufbau als **Klartext / UTF-8** speichern (auch UTF-8 mit BOM ist erlaubt).
Nur den Platzhalter für den Token durch deinen tatsächlichen InfluxDB-Lese-Token
ersetzen; NAS-Adresse/Org/Bucket gegebenenfalls anpassen:

```dotenv
TANKAPP_INFLUX_URL=http://192.168.178.61:8086
TANKAPP_INFLUX_ORG=gtwrlab
TANKAPP_INFLUX_BUCKET=tankapp
TANKAPP_INFLUX_TOKEN=<DEIN-INFLUXDB-LESE-TOKEN>
```

Vier `NAME=WERT`-Zeilen, keine PowerShell-Befehle (`$env:`), kein `Token `-Präfix,
keine Markdown-Links mit `[]()` um die URL. Die Datei muss `influx.env` heißen,
nicht `influx.env.txt`. Leere Zeilen, ganze Kommentarzeilen mit `#` und passende
äußere Anführungszeichen sind erlaubt. Keine weiteren Variablen/Inline-Kommentare
hineinkopieren. Die Datei ist über `data\` gitignored; privat halten, nicht teilen.

#### Erst Verbindung prüfen – noch keinen 70-Tage-Export starten

Nach dem Aktualisieren des Repository-Stands im TankApp-Ordner **diesen einen
Aufruf** verwenden. `python` funktioniert bei dir bereits; für den reinen Exporter
reicht Python 3.9+ mit Standardbibliothek:

```powershell
python .\data-tools\export_influx.py --env-file .\data\influx.env --check-connection --timeout 15
```

Der Test braucht
weder `polling.json` noch Trainingsdaten, schreibt keine Exportdatei und gibt
keine Token-Inhalte aus. Er prüft nacheinander:

| Schritt | Bedeutung bei Erfolg / Vorgehen bei Fehler |
|---|---|
| **1/3 Konfiguration** | Datei/Format ist plausibel. Das ist **noch keine** erfolgreiche Authentifizierung. Platzhalter durch den vollständigen Token-Wert ersetzen. |
| **2/3 InfluxDB /health** | Der Dienst meldet sich bereit; dieser Request enthält **keinen Token**. Bei Fehler: URL/Port, InfluxDB-Version, NAS/VPN/Proxy prüfen. Ein Health-401 sagt noch nichts über die Token-Rechte aus. |
| **3/3 Bucket-Lesezugriff** | Eine echte begrenzte Flux-Abfrage wurde akzeptiert. Ein 401/403 **hier**: Token aus der richtigen Instanz, vollständiger Wert, Organisation und Read-Recht für `tankapp` prüfen; Schritte 1–6 oben. |

Erwartet am Ende: **`3/3 Lesezugriff: OK`** und **`Verbindungstest erfolgreich`**.
Die Probe fragt nur die letzte Stunde des `prices`-Measurements ab und liefert
höchstens eine Zeile **je Serie/Tabelle**, wie die funktionierende Browser-Abfrage.
Numerische Kraftstofftabellen und die separate String-Statustabelle sind erlaubt;
Preise werden nicht im Diagnoseprotokoll ausgegeben. Bei mehr als 4096 Ergebniszeilen
bricht der Test mit einem Größenhinweis ab. Auch ein leerer Zeitraum kann lesbar sein;
ein entsprechender Hinweis ist **kein Nachweis**, dass der Collector gerade Daten liefert.
Es werden keine Token-/Organisationslisten mit zusätzlichen Adminrechten abgefragt.

#### Abbruch eingrenzen, statt den Token immer wieder zu wechseln

Die Ausgabe `HTTP-Weg: …` beschreibt die Einstellungen, die Python/`urllib`
für den Zielhost vorfindet. Unter Windows können diese auch aus den
System-/Registry-Proxy-Einstellungen stammen. **Das ist ein Hinweis auf den
vorgesehenen Weg, kein Beweis für einen Proxy-Fehler.** Transparente Filter oder
Firewalls lassen sich dadurch nicht ausschließen.

| Zusatz in der Fehlermeldung | Aussage / nächster Schritt |
|---|---|
| `Phase=POST senden / HTTP-Header empfangen; HTTP=unbekannt` | Der POST hat noch keinen auswertbaren HTTP-Status geliefert. Nicht als falschen Key interpretieren; Fehlerklasse/Code beachten. |
| `Phase=CSV-Antwort lesen; HTTP=200` | Der Server hat eine HTTP-200-Antwort begonnen, der Abbruch liegt danach beim Lesen. Noch kein vollständiger Query-Erfolg; Stream-/Verbindungsproblem untersuchen statt blind den Token zu tauschen. |
| `ConnectionResetError` oder `winerror=10054` | Verbindung wurde zurückgesetzt. NAS, Proxy oder andere Zwischenstation kommen als Ursache infrage; der Code allein benennt den Verursacher nicht. |
| `ConnectionAbortedError` oder `winerror=10053` | Verbindung wurde abgebrochen. Windows-Netzfilter/Sicherheitssoftware, Netzwerk und NAS kontrollieren; nicht pauschal Schutzfunktionen deaktivieren. |
| `RemoteDisconnected` / `BrokenPipeError` | Gegenstelle/Verbindung wurde geschlossen, ohne den Austausch regulär abzuschließen. |
| HTTP 401/403 | Eine echte Antwort verweigert Zugriff. Hier sind Token-Rechte, Organisation/Bucket/Instanz oder Proxy-Zugriff zu prüfen. |
| Unbekannter Netz-/Lesefehler | Die sicheren Typ-/Code-/Phasenangaben weitergeben. Die alte pauschale Meldung „Netz-/Proxyfehler“ reichte nicht zur Ursachenzuordnung. |

Bei einer Zeitüberschreitung nennt die Ausgabe den betroffenen Schritt. Bei
tatsächlich langsamer Verbindung kann `--timeout 60` helfen; **mehr Timeout
behebt keinen 401 oder Verbindungs-Reset**. Keine Portfreigabe ins Internet und
keine pauschale Proxy-/TLS-Abschaltung vornehmen.

**Nur wenn ein Proxy vorgesehen ist und direkter NAS-Zugriff im eigenen LAN
zulässig ist:** ein kontrollierter Vergleich mit **denselben vier Werten in
`data/influx.env`**, ohne Key-Wechsel:

```powershell
python .\data-tools\export_influx.py --env-file .\data\influx.env --check-connection --timeout 15 --no-proxy
```

`--no-proxy` gilt nur für diesen Aufruf, verändert keine Windows-/Umgebungs-
Einstellungen und lässt die TLS-Zertifikatsprüfung sowie den Redirect-Schutz
aktiv. Nicht zum Umgehen verbindlicher Netzrichtlinien verwenden. Klappt nur
der direkte Test, spricht das für den unterschiedlichen Proxy-Weg; bei gleichem
Fehler nicht wahllos weitere Varianten ausprobieren, sondern die Diagnosezeilen
vergleichen. Für einen anschließend bewusst direkten Export denselben Schalter
auch beim Export mitgeben.

Wenn der Test weiterhin fehlschlägt, nur seine **Status-/Fehlerzeilen** zur
Fehlersuche weitergeben, **nicht den Inhalt von `influx.env` oder Schlüsseldateien**.
Wenn insbesondere die Browser-Abfrage funktioniert, der PC aber weiterhin mit
10054 vor den HTTP-Headern scheitert, beim nächsten Versuch zeitgleich die
InfluxDB-/Container-Logs auf dem NAS prüfen. Ein passender Fehler/Neustart hilft
bei der Zuordnung; fehlende Logzeilen beweisen bei deaktivierten Zugriffslogs
nicht, dass der Request das NAS nie erreicht hat. Keine vollständigen Token- oder
Header-Dumps veröffentlichen. Der Browser verwendet zudem seine eigene Anmeldung.
Die NAS-Verbindung/Berechtigung muss auf deinem PC geprüft werden; erfolgreiche
Softwaretests im Repository prüfen nicht deinen echten NAS-Token.

**Mit `--env-file` zählt nur diese Datei.** Falsch gesetzte `TANKAPP_INFLUX_…`-Werte
in der PowerShell-Sitzung werden ignoriert; fehlende Werte werden nicht ergänzt.
Deshalb jetzt keine weiteren `$env:…`-/`Get-Content`-Varianten ausprobieren.
Der Exporter führt die Datei nicht als Code aus. Der technische Umgebungsvariablen-
Modus bleibt für bestehende Aufrufe erhalten, ist aber **nicht Teil dieses PC-Ablaufs**.

#### Erst nach erfolgreichem Zugriff: eigentlichen Export starten

```powershell
py -3 .\data-tools\export_influx.py --env-file .\data\influx.env
Test-Path .\data\engine\influx_e10.csv.gz
```

Bei einem Fehler hier anhalten. Eine alte Exportdatei kann weiterhin existieren;
`Test-Path : True` allein beweist deshalb keinen erfolgreichen neuen Export.
Nach Erfolg meldet das Skript die exportierten Zeilen und gültigen Preise.

Optional mit festem Zeitraum (`--until` ist **exklusiv**, Datumsgrenzen ohne
Offset sind Berliner Ortszeit); das `--env-file` auch hier mitgeben:

```powershell
py -3 .\data-tools\export_influx.py --env-file .\data\influx.env --since 2026-07-01 --until 2026-09-07
```

#### Fehlerfall: `Invalid header value` nach `Get-Content -Raw`

Wenn die Datei mehrere Zeilen wie `TANKAPP_INFLUX_URL=…`, `…_ORG=…`,
`…_BUCKET=…`, `…_TOKEN=…` enthält, ist sie eine **Konfigurationsdatei**, kein einzelner
Token. `Get-Content -Raw` liest den gesamten Inhalt; `.Trim()` entfernt nur
Leerzeichen/Zeilenumbrüche an den Rändern, nicht die inneren Zeilenumbrüche.
Die ganze Datei landet dann fälschlich im Authorization-Header.

- **Vier Konfigurationszeilen:** wie oben in `data\influx.env` speichern und
  mit `--env-file .\data\influx.env` laden. Nicht per `Get-Content -Raw` in
  `$env:TANKAPP_INFLUX_TOKEN` schreiben.
- **Nur ein einzelner InfluxDB-Token:** seinen Wert hinter `TANKAPP_INFLUX_TOKEN=`
  in `data/influx.env` eintragen. Für diesen Ablauf keine zweite Token-Datei anlegen.
- **`data\apikey.txt`:** ist für den Tankerkönig-Collector vorgesehen. Falls dort
  versehentlich die Influx-Konfiguration gespeichert wurde, diese in einer eigenen
  Datei ablegen und für den Collector wieder dessen tatsächlichen Schlüssel
  bereitstellen. Ein Tankerkönig-Key authentifiziert nicht bei InfluxDB.

Der aktualisierte Exporter erkennt mehrzeilige/ungültige Token **vor dem
HTTP-Aufruf**, nennt den passenden Dateimodus und gibt den Token-Inhalt dabei
nicht aus. Auch rohe Header-/Kodierungsfehler der HTTP-Bibliothek werden nicht
mehr ungefiltert ins Terminal geschrieben.

**Falls eine ältere Fehlermeldung einen echten Schlüssel vollständig angezeigt
hat und er in Chat, Log oder Screenshot geteilt wurde:** den betroffenen Schlüssel
beim jeweiligen Dienst ersetzen. Auch Linkziele in formatierten Fehlertexten
prüfen: geschwärzter sichtbarer Text allein entfernt einen Token dort nicht.
Keine ungeschwärzten Fehlertexte mit Tokens posten.

`--dry-run` bleibt eine reine Query-Vorschau ohne Netzwerk und ohne
Authentifizierung. Zur Diagnose der Verbindung **`--check-connection`** verwenden;
die beiden Schalter sind unterschiedliche Modi und nicht kombinierbar.

Für §4 **eine** Datenvariante wählen – nur Dateien aufnehmen, die existieren:

```powershell
# Nur der Live-Export
$Daten = @('data/engine/influx_e10.csv.gz')
```

Oder, wenn die Live-Serie noch jung ist und deine M2-Dateien vorhanden sind:

```powershell
# M2-Historie plus Live-Export
$Daten = @('data/ready/*.csv*', 'data/engine/influx_e10.csv.gz')
```

Der Export verwendet ausschließlich `POST /api/v2/query`, keine Writes/Deletes.
Leere Abfragen oder Teil-Downloads ersetzen nicht den letzten guten Export.
`closed`, `no prices` und fehlende Sorten bleiben Statuszeilen, niemals Preis 0.
Neue Uploader-Punkte enthalten den **`station_id`-Tag**. Dieser wird direkt mit
dem ausgewählten Polling-Set abgeglichen; der Anzeigename `station` bleibt erhalten.
Nur alte Punkte ohne UUID benötigen die Namenszuordnung. **Unbekannte/mehrdeutige
Legacy-Namen führen zum Abbruch**, nicht zu geratenen IDs.

Bei `Aral Tankstelle: mehrdeutig` und unterschiedlichen Preisverläufen im Vergleich:
zuerst die Stations-UUIDs eindeutig zuordnen. Danach bewusst nur
UUID-getaggte Punkte lesen:

```powershell
python .\data-tools\export_influx.py --env-file .\data\influx.env --uuid-only
```

Das filtert alte Namensserien aus dem Export, **löscht sie aber nicht**. Für frühere
Daten sind Original-JSONL oder bereits UUID-getrennte Historien nötig. Ein bloßes
Entfernen einer Station aus `polling.json` repariert alte Namensserien nicht.

## 4. Datenqualität und Backtest auf dem PC

Im **selben PowerShell-Fenster** weiterarbeiten. `$Daten` enthält die gewählte
Dateiliste aus §3; `@Daten` übergibt ihre Einträge als einzelne Argumente an Python.
Nach einem Terminal-Neustart zuerst wieder in den TankApp-Ordner gehen und eine
der passenden `$Daten = @(...)`-Zeilen ausführen.

```powershell
# Funktioniert auch mit wenigen Live-Tagen
py -3 -m engine inspect --data @Daten --polling .\data\analysis\stations\polling.json

# Qualitätsbericht ansehen
Get-Content .\results\engine\quality.json -Encoding UTF8

# Anschließend täglich rollierend prüfen, nicht zufällig Training/Test mischen
py -3 -m engine backtest --data @Daten --polling .\data\analysis\stations\polling.json --days 21

# Direkt nach dem Backtest: 0 = berechnet, 1 = Eingabefehler, 2 = keine Vergleichspunkte
$LASTEXITCODE

# Bericht im Editor öffnen (oder report.md in VS Code ansehen)
notepad .\results\engine\backtest\report.md
```

- `quality.json`: Tage mit nutzbaren Preisen, Abdeckung, Datenquellen,
  Fortschreibungen, ungültige Zeitstempel/Preise und unbekannte Öffnungsstatus.
- `results\engine\backtest\report.md`: Messwerte, Kriterien und offene Punkte.
- Daneben: `report.json` mit allen Stationstagen/Skip-Gründen und
  `predictions.csv.gz` mit den einzelnen Out-of-sample-Vergleichen.

**Noch zu wenig Historie?** Ein Fit benötigt mindestens 28 nutzbare Tage mit
ausreichend offenen Preisen; das Trainingsfenster umfasst 42 Tage. Für 21 Prüf-Tage
mit jeweils vollem Training mindestens **63 Tage** bereitstellen. Ein Export der
letzten 70 Tage erzeugt keine fehlende Vergangenheit, wenn InfluxDB erst seit
Kurzem gefüllt wird. Weiter sammeln oder vorhandene Historie ergänzen, nicht die
Mindesttage zum Erzwingen eines Erfolgs herabsetzen.

Alte M2-Dateien (`--resample 30 --density 60`) sind kein dichtes Live-Raster.
Rekonstruierte Stand-Zeilen und fehlende Öffnungsstatus bleiben Einschränkungen;
`open` ist bei Historie ohne Status nur eine Annahme. Bei Bedarf vorhandene
Rohdateien separat mit `ingest_history.py --resample 0 --density 5` aufbereiten
([Datenformate](DATENWERKZEUGE.md#datenformate)), nicht die M2-Dateien überschreiben.
Das erzeugt **keine zusätzlichen echten Polls**. Exakt überlappende Live-Statuszeilen
haben Vorrang. Mehrdeutige/nicht existente lokale Sommerzeit-Zeitstempel werden
verworfen und gezählt, nicht erfunden.

`Exit 0` bedeutet **nicht „M3 bestanden“**. Der Backtest bewertet den folgenden
lokalen Tag im Poll-Fenster 06–24 Uhr auf gemeinsamer Datenbasis mit der saisonalen
Naiven. Engine-Forward-Fill wird nicht als Testbeobachtung gezählt. MASE nutzt nur
die saisonale Fehlerskala aus dem Training und ist bei konstanten Reihen undefiniert.
Zusätzlich bewertet der Report die **Mehrtage-Horizonte** (+3 d/+7 d: 24-h-Fenster
am Horizontbeginn, `horizons`) und das **Rolling-PICP 7 d je Station** mit
Konfidenz-Badge (grün ≥ 93 %, gelb ≥ 90 %, rot < 90 %, nominal 95 %;
weniger als 72 Punkte im Fenster = keine Aussage) — Grundlage des Güte-Gates
in der Entscheidung (Konzept §3.3.3/§3.4/§4.4).

**Zeitumstellung im Prüfzeitraum (H5):** Ein Zeitraum kann 23-h- und 25-h-Tage
enthalten (Frühjahr/Herbst). Sie bleiben im Backtest — ausgeschlossen oder auf
24 h gerechnet wird nichts, damit Kennzahlen und Fold-Zahl vergleichbar
bleiben. Stattdessen wird jeder solche Tag ausgewiesen: je Fold `dst_day` und
`local_day_hours`, im `report.json` der Block `dst` (`days`, `day_hours`,
`folds`, `folds_scored`, `anchors_missing_nat`, `anchors_outside_series`,
`mase_none_reasons`), im `report.md` der Abschnitt „Zeitumstellung (DST)“. Die
saisonale MASE-Skala verliert an diesen Tagen ihre 02:xx-Vortagesanker
(lokal nicht existent bzw. doppeldeutig → `NaT`); die Zahl steht als
`anchors_missing_nat` im Bericht, statt die Stichprobe still zu verkleinern.
Weil das Poll-Fenster 06–24 Uhr die 02:xx-Stunden nicht enthält, ändert das die
Kennzahlen im Regelfall nicht. Bleibt eine Skala trotzdem leer, ist
`mase: null` mit `mase_none_reason` (`no_scored_points`, `naive_scale_undefined`)
statt eines stillen Nullwerts ausgewiesen.

**Feiertags-Dummy (§3.2, M4):** Mit `--city-subdivs "Frankfurt:HE;Gütersloh:NW"`
bekommt das Modell den gepoolten Feiertags-Dummy je Bundesland
(Paket `holidays` aus `engine/requirements.txt`); ohne Angabe trägt der
Dummy null. Der Koeffizient wird aus bis zu 365 Tagen geschätzt
(`holiday_pool_days`), nicht aus dem 42-Tage-Fenster. Der Feiertagseffekt
wirkt konsistent auf alle Modellkerne (`profile_ar2`, `harmonic_ar2` und
`ensemble`).

**Gate-Metriken (Schwellen, Issue 47):** MASE und PICP95 bleiben; ergänzt um
asymmetrischen Pinball-Loss τ=0,75 — Unterschätzung des Preises (tatsächlich
teurer als prognostiziert, also Warten in eine Erhöhung) wird 3× so stark
bestraft wie Überschätzung. Kriterien in `report.json`/`report.md`:
`mase_24h_below_0_95` (MASE < 0,95), `pinball50_better_than_naive`,
`pinball_asym_better_than_naive` (τ=0,75 besser als saisonale Naive),
`picp95_between_90_and_98` (PICP 95 % ∈ [90, 98] %).

**Abdeckung vs. Reaktionszeit (Issue 46):** Der Residuen-Tagesblock-Bootstrap
zieht neuere Tagesblöcke exponentiell höher gewichtet (Default-Halbwertszeit
14 Tage, `--bootstrap-ew-half-life`; `0` = uniform). Das 42-Tage-Fenster wird
nicht pauschal verdoppelt. Zum Vergleich drei Backtests mit denselben Daten:

```powershell
# 42 Tage, exponentiell gewichtet (Default, empfohlen)
py -3 -m engine backtest --data @Daten --polling .\data\analysis\stations\polling.json --days 21 --out .\results\engine\backtest-42d-ew
# 42 Tage, uniform (Vergleich)
py -3 -m engine backtest --data @Daten --polling .\data\analysis\stations\polling.json --days 21 --bootstrap-ew-half-life 0 --out .\results\engine\backtest-42d-uniform
# 84 Tage, uniform (Trägheits-Vergleich; braucht 105+ Tage Historie)
py -3 -m engine backtest --data @Daten --polling .\data\analysis\stations\polling.json --days 21 --train-days 84 --min-train-days 28 --bootstrap-ew-half-life 0 --out .\results\engine\backtest-84d-uniform
```

Vergleiche `pinball_asym_ct` und `mase` je Variante: 42d-EW sollte nach
Preiswechseln schneller aufholen als 42d-uniform und weniger träge sein als 84d.

**Übergangsregel: 90 vs. 42 Tage Live-Input (offene Konzeptentscheidung):**
`live_only_days` (`bootstrap`, Default 90) entscheidet, ab wann das Archiv aus
dem Modell-Input fällt — sie liegt **nicht** im M7-Pfad (das Kalibrierungs-Gate
zählt abgeschlossene Empfehlungen, nicht Tage). Eine Senkung ist deshalb keine
Zeitersparnis für M7, sondern ein Eingriff in die Trainingsdatenmenge: Ab
Handover trainiert der Fit nur noch auf Live-Polling, sein Fenster ist
`train_days` (Default 42), die harte Untergrenze `min_train_days` (28,
`engine/models.py::fit`). Wer senken will, misst es auf **live-only**
exportierten Daten — zwei Backtests, dieselben Tage:

```powershell
# Status quo: 42-Tage-Fenster (entspricht live_only_days = 90)
py -3 -m engine backtest --data @LiveOnly --polling .\data\analysis\stations\polling.json --days 21 --train-days 42 --min-train-days 28 --out .\results\engine\handover-42d
# Untergrenze: 28-Tage-Fenster (entspricht einer Handover-Schwelle von 28)
py -3 -m engine backtest --data @LiveOnly --polling .\data\analysis\stations\polling.json --days 21 --train-days 28 --min-train-days 28 --out .\results\engine\handover-28d
```

**Entscheidungsregel:** Nur wenn die 28-Tage-Variante in `report.json` weiterhin
`mase_24h_below_0_95` **und** `picp95_between_90_and_98` erfüllt und ihr
`pinball_asym_ct` nicht über dem der 42-Tage-Variante liegt, ist eine Senkung
vertretbar — und dann auf höchstens `train_days`, nie darunter: Bei 28 Tagen
liegt der Fit exakt auf `min_train_days`, ein einziger Tag ohne Daten (Umbau,
Collector-Ausfall) lässt ihn mit `ValueError` scheitern, während bei 90 Tagen 62
Tage Puffer bleiben. Bleibt die Messung aus oder ist sie knapp, gilt der Default
90. Der Offline-Vergleich bildet nur die Datenmenge ab, nicht die
Abdeckungssicherheit: 28 Tage × ≥ 95 % Tagesabdeckung sind dünner belegt als 90.

## 5. Modell fitten und Prognose erzeugen

Nach ausreichender Datenprüfung, weiterhin mit derselben Dateiliste:

```powershell
py -3 -m engine fit --data @Daten --polling .\data\analysis\stations\polling.json --out .\data\models\forecast.json

# Nur nach erfolgreichem Fit: Inference aus dem gespeicherten Modell, ohne Netzwerk / Refit
py -3 -m engine forecast --model .\data\models\forecast.json --hours 24

# Ausgabe ansehen
Get-Content .\data\engine\forecast.json -Encoding UTF8
```

Alles bleibt lokal auf dem PC; es gibt noch kein automatisches Deployment auf
Pi/NAS. Fehlgeschlagene Fits ersetzen das letzte gültige Modell nicht. Die Prognose
beginnt am **Fit-Cutoff**, nicht stillschweigend bei „jetzt“. Modelle älter als 24 h
und bereits am Cutoff veraltete Eingangsdaten werden gekennzeichnet.

Optional: Backtest-Ende mit `--until 2026-09-07`, Fit-Cutoff mit
`--at 2026-09-07T00:00:00+02:00` festlegen. Die Beispieltermine durch den gewünschten
Zeitraum ersetzen. `--hours 72` / `168` liefert nur vorläufige Mehrtage-Ausblicke.

Die JSON-Artefakte enthalten robuste Tagesform/Wochentags-Dummies, AR(2)-Nachlauf
und einen exponentiell gewichteten Residuen-Tagesblock-Bootstrap (neuere Tage
höheres Ziehgewicht, Halbwertszeit 14 Tage, `interval_method:
residual_day_bootstrap_ew_uncalibrated`). q.025/.10/.50/.90/.975 sind
zunächst **unkalibrierte Intervalle**, keine ACI-Erfolgswahrscheinlichkeiten.
Seit B2 kann ein neuer Fit eine *zuvor* abgenommene PIT-Kurve tragen;
`decision_ready` bleibt davon unabhängig immer M7-Sache. Ohne gültige frühere
Kurve oder bei ausgeschaltetem B2-Schalter bleibt `calibrated: false`. Preise
werden höchstens 30 Minuten fortgeschrieben, geschlossene/veraltete Preise
nicht gefittet.

## Messgrundlagen (B0, seit 0.56.0)

> Dieser Abschnitt ist gegen 0.56.0 geschrieben; die übrigen Abschnitte dieser
> Datei stehen auf 0.11.0 (siehe [README.md](../entwicklung/PRUEFSTAENDE.md#nicht-gegen-die-aktuelle-version-geprüft)).

Batch B0 des UX/Mathe-Befunds
macht sichtbar, was die Engine bis 0.55.2 stumm tat, und legt die Datenbasis
für die Kalibrierungsschicht (B2). **Keine Prognosezahl ändert sich:**
`tests/test_b0_invariance.py` vergleicht Fit, Prognose (beide Kerne, Ensemble,
gemeinsame und unabhängige Ziehung) und Backtest-Kennzahlen Bit für Bit gegen
`tests/fixtures/b0_invariance.json`, das vor der ersten B0-Änderung erzeugt
wurde. Wer den Fit absichtlich ändert, erzeugt die Fixture neu und schreibt in
den Commit, warum — die Fixture ist der Zeuge, nicht die Behauptung.

### Zähler im Modell-Artefakt (`engine fit`)

Je Modell in `data/models/forecast.json` (Schema 2, nur ergänzt):

| Feld | Inhalt |
|---|---|
| `ar_shrink_events` | Zahl der ×0,9-Schritte des Stabilitätsnetzes im Haupt-AR(2) (`AR_SHRINK_FACTOR` 0,9, `AR_STABILITY_RADIUS` 0,98, höchstens `AR_SHRINK_MAX_STEPS` 100). 0 = Yule-Walker war stabil. Vor B0 geschah das Stauchen stumm. |
| `ar_state_reset` | `true`, wenn die letzten zwei Residuen am Cutoff nicht endlich waren und der AR-Zustand auf 0 gesetzt wurde — der Nachlauf startet dann aus dem Nichts. |
| `ar_detail.harmonic_ar2` / `ar_detail.profile_ar2` | Je Kern: `shrink_events`, `fallback` (`null` = echter Fit, sonst `too_few_points`, `too_few_triples`, `zero_variance`, `not_stabilised`), `triples` (zusammenhängende Tripel der Yule-Walker-Schätzung), `root_radius_raw`/`root_radius` (größter Wurzelbetrag vor/nach dem Stauchen), `shrink_factor`, `stability_radius`, `state_reset`. |
| `market_drift.level_drift_sigma_eur` | Je Kern (`harmonic_ar2`, `profile_ar2`) die Streuung, mit der das gemessene Niveau über sechs Stunden weiterwandert: `sigma_eur`, `raw_eur`, `n_pairs`, `clipped`, `horizon_hours`, `cap_eur`, `method` (`robust_mad_six_hour_level_change` auf Gruppenebene, `robust_mad_level_change` je Kern), `applied`, `reason`. Robust aus den Sechs-Stunden-Änderungen des Niveau-Zustands geschätzt (1,4826 · MAD, nur Paare innerhalb eines lokalen Kalendertags, mindestens 12 Paare), gekappt auf 0,4–2,5 ct/L; `applied = false` bei zu kurzer Reihe (`too_few_pairs`) oder ohne Niveau (`no_level`) — dann wird nichts modelliert. Siehe [LEVEL-ENTKOPPLUNG](LEVEL-ENTKOPPLUNG.md). |
| `ensemble.weight_spread` | Ensemble-Gewichtsstreuung (Befund M4): dieselben inversen MASE-Gewichte wie `ensemble.weights`, aber je 288-Slot-Block (ein Tag auf dem 5-Minuten-Raster) des 14-Tage-Validierungsfensters — `harmonic_per_block`, `std`, `min`/`max`/`range`, `blocks_favouring` (`harmonic_ar2`/`profile_ar2`/`tie`, Unentschieden bei < 0,005 Abstand zu 0,5). Reine Diagnose; `weights` bleiben die des Gesamtfensters. |

`pava_pool_stats` ist **kein** Artefakt-Feld, sondern eine Prognose-Diagnose:
`predict(model, hours, diagnostics={})` füllt das übergebene Dict; die
Prognose ist mit und ohne Dict identisch (Test). `engine forecast` schreibt sie
je Prognose in `data/engine/forecast.json`, die App veröffentlicht sie je
Station. Inhalt: je 12-Uhr-Segment ab Gesetzesbeginn (`segments[]`:
`segment_start_local`, `points`, je Kern `pools`/`pooled_points`/
`max_pool_size`/`max_shift_ct`, dazu `paths` mit `paths_changed_fraction`/
`points_changed_fraction`/`max_shift_ct` und `quantiles_points_changed` je
Quantilspalte) und `totals` über alle Segmente. Ein Pool ist eine Folge von
Punkten, die die 12-Uhr-Projektion (PAVA) auf einen gemeinsamen Wert gezogen
hat; bereits gleiche Nachbarn zählen nicht.

Die Prognose-Diagnose `level_drift` (nicht das Artefaktfeld
`market_drift.level_drift_sigma_eur` oben, und keine Veröffentlichung) führt
`applied`, `median_centered`, `sigma_eur`, `horizon_hours`,
`method`, `raw_eur`, `clipped` und `max_scale` — der Anteil der
Sechs-Stunden-Streuung, den der Horizont erreicht (0 bei +1 h, 1 bei +6 h).
Sie beantwortet die Frage, ob der Baustein wirkte, und mit welcher Streuung.
`max_scale` sättigt bei 1: Der Baustein wirkt ab +1 h, erreicht bei +6 h
`σ̂_ΔL` und bleibt darüber auf diesem Wert.

### Backtest-Bericht (`engine backtest`)

Neu in `report.json` (und als Abschnitt „Messgrundlagen (B0)“ in `report.md`):

- `model_kind`, `shared_draws` und `day_pair` benennen den gemessenen Pfad.
  Default von App und Backtest ist `profile_ar2` mit gemeinsamer Ziehung und
  Day-Pair. `harmonic_ar2` und `ensemble` bleiben explizite Alternativen;
  `backtest_model_kind` und `model_kind` müssen zur Veröffentlichung passen.
  Die Veröffentlichung führt zusätzlich `bootstrap_mode`
  (`default`|`regime_short`) — der Backtest misst immer den Standardlauf,
  ein regimeverkürzter Live-Lauf ist eine eigene Kohorte.

- `pit` — PIT-Paare als Histogramm je Station und Horizont (`24h`, `72h`,
  `168h`), jeweils `all` und `break_free`. PIT = Mittelrang der Beobachtung
  unter den Bootstrap-Pfaden, `(#Pfade < y + ½ · #Pfade = y) / #endliche Pfade`;
  40 Klassen, `coverage[q]` für q ∈ {0,025, 0,1, 0,5, 0,9, 0,975},
  `interval_95` (Anteil in (0,025; 0,975]) und `mean`. Kalibriert wäre das
  Histogramm flach und `coverage[q] = q`. Die Rohpaare stehen je Zeile in
  `predictions.csv.gz` (Spalte `pit`) — das ist der Trainingsstoff von B2.
- `regime_breaks_in_window` — deklarierte Regime-Kanten (`Config.regimes`,
  CLI `--regime-break 2026-10-01T00:00`, mehrfach möglich; in der App
  `TANKAPP_REGIMES`, [BETRIEB.md](../betrieb/BETRIEB.md#regime-kalender-b0-seit-0560)): `declared`
  und `in_window` mit Datum (`announced_local`/`at_utc`), Art (`kind`), Sorte,
  Betrag (`announced_value`, ct/L, Vorzeichen = Richtung), `status` und
  `source`; `count`, `folds_spanning`/`points_spanning` und
  `metrics_break_free`. **Politik `flagged_not_excluded`:** markiert und
  gezählt, nichts ausgeschlossen — Kennzahlen über eine Kante sind als
  Modellgüte nicht interpretierbar (Befund §5.4.3), aber sie verschwinden
  nicht stillschweigend.
- `ar_shrink` — über alle bewerteten Folds: `folds_shrunk`,
  `shrink_events_total`, `folds_state_reset`, `fallbacks` je Grund. Je Fold
  stehen `ar_shrink_events`, `ar_fallback`, `ar_state_reset`,
  `training_start`, `regime_break_spanned` und `regime_breaks`.

`predictions.csv.gz` trägt neben `pit` die Spalten `regime_break_spanned`
(Kante zwischen Trainingsbeginn und Bewertungszeitpunkt) und `horizon_hours`.

**Horizont-Vertrag (M1, seit 0.62.0):** `horizon_hours` ist der **Vorlauf des
Zieltags** — die Stunden vom Prognose-Origin bis zum Beginn des bewerteten
Fensters —, nicht die Fensterlänge. Jedes bewertete Fenster ist 24 h lang;
die Zeilen unterscheiden sich nur im Vorlauf: `0` = das klassische Tagesfenster
`[origin, +24 h)` (`DAILY_LEAD_HOURS` in `engine/backtest.py` — die live
veröffentlichte, 24-h-rekalibrierte Prognose), `72`/`168` = dieselben 24-h-Fenster
am Anfang des +3-d- bzw. +7-d-Horizonts (Konzept §3.4). Wer die Datei selbst
auswertet, filtert auf `horizon_hours == 0`, sonst mischt er drei Horizonte —
und der NAS-Kandidat (`app/model_jobs.py`) selektiert denselben Vorlauf 0. Der
Kalibrierungs-Hüllenschlüssel `24h` ist dagegen die **Fensterlänge** (`predict(hours=24)`
schlägt die Kurve darüber nach); Vorlauf und Fensterlänge sind bewusst zwei
benannte Größen, seit ein `== 24`-Filter an dieser Stelle genau null Zeilen traf
und die 24-h-Rekalibrierung nie zustande kam (Befund M1).
`run_backtest()` liefert ohne `horizon_rows=True` weiterhin nur die 24-h-Zeilen.

Seit 0.92.0 **rechnet** der Fit mit dem Kalender, aber nur mit dem Termin,
nie mit dem angekündigten Betrag (`engine/regimes.py::align_regime_levels`):
Ab zwei vollen Tagen nach einer Steuerkante misst er den Schritt je Station
aus den Tagesniveaus und hebt die Preise davor auf das neue Niveau. Tagesform
und Kalibrierung bleiben erhalten. Ist der Schritt nicht klar größer als die
übliche Bewegung, bleibt die Reihe unverändert. Das Ergebnis steht im
Modellartefakt unter `regime_alignment`. Ein leerer Kalender ändert nichts.

Gemessen auf synthetischen Reihen mit −17 ct über Nacht: Bias an Tag 7–13
+0,2 statt −3,3 ct, PICP95 97 % statt 36 %.

**Wann der Schritt steht (seit 0.92.1).** Der Handel kann eine Steuer über
mehrere Tage weitergeben. `regime_alignment[].stable` ist wahr, sobald die
Tagesschritte dreier voller Tage in Folge höchstens 2 ct auseinanderliegen und
mindestens die Hälfte des angekündigten Betrags zeigen. Ab diesem Tag misst der
Fit das neue Niveau über bis zu sieben Tage; davor gelten die letzten drei
vollen Tage. Bis 0.92.0 zählten immer die ersten sieben Tage nach der Kante:
Bei sieben Tagen Weitergabe blieb der Schritt dauerhaft bei 11 von 17 ct.

Den Kantentag blendet der Fit aus, weil er oft beide Niveaus trägt. Blieb er
drin, zogen die Bootstrap-Pfade ihn als Tag mit Sprung: Bei sieben Tagen
Weitergabe war das 95-%-Band am zehnten Tag 8,3 statt 2,4 ct breit (eine
synthetische Reihe). Gemessen wird mit 22 Tagen Vorlauf vor dem
Trainingsfenster (`align_training`), damit die Messung hält, bis die Kante das
Fenster ganz verlassen hat.

Bis der Schritt steht, sperrt `price_step` die Empfehlung und die Tage fehlen
im PIT-Training. Steht er nach 14 vollen Tagen nicht, gilt das gemessene
Niveau, auch bei Teilweitergabe. Die Sperre endet, und
`warnings: ["price_step_unsettled"]` weist darauf hin, solange die Kante im
Trainingsfenster liegt. Synthetisch (+17 ct, 30 Reihen je Fall,
Marktrauschen 0,6 ct je Tag):

| Weitergabe | Sperre endet (Tage nach der Kante, Median, 10–90 %) | Schritt steht | Mittlerer Niveaufehler am Ende |
|---|---|---|---|
| sofort, 100 % | 5 (4–8) | 100 % | 0,9 ct |
| drei Tage verspätet | 7 (6–11) | 100 % | 1,0 ct |
| über 7 Tage | 9 (6–12) | 97 % | 1,4 ct |
| über 14 Tage | 11 (8–15) | 87 % | 1,7 ct |
| sofort, nur 40 % | 15 (9–15) | 47 % | 1,2 ct |
| gar nicht | 15 (15–15) | 0 % | 1,5 ct |

Die Kohorte der Freigabe hängt nicht daran: Sie beginnt nur bei `detected` oder
`in_force` neu.

### Referenzmessung vor B2/B3 (Rezept, noch nicht gelaufen)

Der Befund verlangt PICP/Brier/MASE **je Station vor jeder Änderung** als
Vergleichsbasis. In der Entwicklungsumgebung liegen keine NAS-Daten; die
Messung gehört auf den PC mit dem Export aus §3 und wird in der
Erledigt-Zeile des Befunds (B0-Status) und in [LUECKEN.md](../planung/LUECKEN.md)
festgehalten — **nicht** hier vorab mit erfundenen Zahlen.

```powershell
# Dieselben 21 Tage, zwei Läufe je Datenbestand: das bisher Gemessene und das Veröffentlichte.
py -3 -m engine backtest --data @Daten --polling .\data\analysis\stations\polling.json --days 21 --regime-break 2026-10-01T00:00 --regime-break 2027-01-01T00:00 --out .\results\engine\ref-harmonic
py -3 -m engine backtest --data @Daten --polling .\data\analysis\stations\polling.json --days 21 --kind ensemble --shared-draws --regime-break 2026-10-01T00:00 --regime-break 2027-01-01T00:00 --out .\results\engine\ref-ensemble
```

Festzuhalten je Lauf und Station (`report.json → stations[]`): `picp95_pct`,
`mase` (mit `mase_points`), `pinball_asym_ct`; aus `pit → stations[]`
`horizons.24h.all.interval_95` und `coverage`; dazu global `model_kind`,
`shared_draws`, `regime_breaks_in_window.count` und `ar_shrink`. Liegt eine
Kante im Fenster, gilt zusätzlich `metrics_break_free`. **Brier je Station
gibt es im Backtest nicht** — der Brier-Score misst abgerechnete
Empfehlungen und kommt aus dem Advice-Ledger (`app/feedback.py::
compute_advice_stats`, `/api/v1/stats/summary`), global je P-Quelle; eine
Stations-Aufteilung wäre ein eigener Schritt und bei ~1 Empfehlung/Tag lange
nicht belastbar. Das steht so im Befund-Status, statt es zu behaupten.

## PIT-Rekalibrierung (B2, seit 0.57.0)

B2 kalibriert nicht den Punktpfad, sondern die **empirische Verteilung der
24-h-Bootstrap-Pfade**. Ein Rolling-Origin-Backtest liefert für jede 24-h-Wahrheit den
PIT-Mittelrang `u = F_roh(y)`. Aus den früheren, out-of-sample PITs lernt PAVA
eine monotone empirische CDF `H`; für jede Pfadspalte werden die Draw-Ränge mit
`H⁻¹` umgelegt. So gilt `F_kalibriert(y) = H(F_roh(y))`, während Rangordnung
und gemeinsame Draw-Kopplung erhalten bleiben. Anschließend gilt die
12-Uhr-Projektion erneut — eine bessere marginale Kalibrierung darf nie eine
Rechtsregel verletzen.

Der Kandidat wird **station-, sorten-, Modellkern- und Ziehungsmodusgenau**
gespeichert (`model_kind`, `shared_draws`). Er nimmt nur 24-h-PITs, deren
Fit den Schritt einer Kante herausrechnen konnte (`regime_confirmed_spanned`,
seit 0.92.1: Kantentag und Folgetage fallen weg, bis der Schritt steht; vor 0.92.0 fiel jedes
Fenster weg, dessen Training die Kante berührte, also rund sieben Wochen); frühere zwei Drittel der Backtest-Origins trainieren
die Kurve, das letzte Drittel nimmt sie ab. Die Abnahme veröffentlicht
`raw_coverage`/`calibrated_coverage` für die Quantilniveaus 2,5 %, 10 %,
50 %, 90 % und 97,5 %, Zielbänder, `raw_picp95`/`calibrated_picp95` und das explizite
`picp_release_gate`. Die Annahmeregel steht unter
[Abnahme der 24-h-Kurve](#abnahme-der-24-h-kurve-seit-0920). Fehlende Roh-PITs, zu kleine oder nicht zeitlich
trennbare Stichproben sind ein benannter unkalibrierter Zustand, nie ein
stilles Akzeptieren.

Die Veröffentlichung arbeitet absichtlich mit einem Lauf Verzögerung: Ein
akzeptierter Kandidat aus dem *vorigen* Backtest kann beim jetzigen Fit aktiv
werden; der aktuelle Backtest schreibt nur `calibration_candidate` für den
nächsten Lauf. `calibration` ist daher die tatsächlich angewandte Hülle,
`calibrated` ihr validierter Modellzustand und nicht die M7-Freigabe. Schema-2-
Modelle bleiben lesbar, gelten aber ausdrücklich als unkalibriert; neue
Artefakte sind Schema 3. Der Tages-Cache ist Schema 4, damit Kurven nie bei
anderem Kern oder anderem Shared-Draw-Modus wiederverwendet werden.

`TANKAPP_CALIBRATION=0` ist die A/B-Gegenprobe: Kandidaten und Messfelder
werden weiter erzeugt, Pfade bleiben aber roh. Standard ist `1`. Zusätzlich
blockiert der deklarierte Regime-Kalender jede Aktivierung vom Kanten-Tag bis
zwei lokale Kalendertage danach (bei der Kante 01.10.2026: einschließlich
03.10.; bis 0.91.x 45 Tage); die Hülle meldet dann `status: "regime_blackout"`. So kann eine vor
der Kante akzeptierte Kurve nicht über den Bruch hinweg veröffentlicht werden.
Die Labor-Kachel „PIT-Rekalibrierung der Prognose“ zeigt aktive Kurve und
24-h-Kandidat; sie zeigt außerdem den getrennten Allzeit-Ledger-Brier für
`raw` und `pit_24h`. Alt-Snapshots bleiben eine explizite dritte Gruppe
`unknown`; der Vergleich ist zeitgetrennt, kein Kausalbeweis. 72-/168-h-Pfade
bleiben ohne ihren eigenen Holdout-Kandidaten bewusst roh. Die Kachel ist vom
Ledger-M7-Gate getrennt.

## 6. Häufige Probleme am Windows-PC

| Meldung / Situation | Was du tun solltest |
|---|---|
| `py` nicht gefunden / Python <3.11 | Aktuelles Python samt Launcher installieren; PowerShell neu öffnen. Bei mehreren Versionen die gewünschte beim Aufruf von Python ausdrücklich auswählen. |
| `python.exe` / Modul `engine` nicht gefunden | Repository-Wurzel und aktuellen Code-Stand prüfen; §1 ausführen. Dasselbe Python für Paketinstallation und Ausführung verwenden. |
| `Activate.ps1` wird blockiert | Keine ExecutionPolicy ändern. Die Anleitung braucht keine Aktivierung. |
| `polling.json` fehlt | Originales aktives M2-Set auf den PC kopieren. Private Dateien kommen nicht mit Git. |
| Keine Dateien für `data/ready/*.csv*` | Aufbereitete Historie bereitstellen oder erfolgreich exportieren und `$Daten` auf die tatsächlich vorhandenen Dateien umstellen. |
| Fehlende ausgewählte UUIDs | CSV-Zeitraum und gewähltes Polling-Set abgleichen; bei mehreren Sets gezielt `--poll-city Frankfurt` (oder tatsächlichen Set-Namen) ergänzen. |
| `$Daten` ist leer / neue PowerShell geöffnet | Eine passende Dateiliste aus §3 erneut setzen. Für den Export weiterhin nur `--env-file data/influx.env` verwenden; keine Sitzungsvariablen nötig. |
| NAS nicht erreichbar | `Test-NetConnection` prüfen; Netz/VPN/Adresse kontrollieren. Für Variante A ist das NAS nicht nötig. |
| `Invalid header value` / Token enthält Konfigurationszeilen | Ganze `NAME=WERT`-Datei mit `--env-file data/influx.env` laden, nicht mit `Get-Content -Raw` als Token. Siehe Fehlerfall in §3B. |
| `--env-file` / `--check-connection` nicht erkannt | Repository auf den aktuellen Stand bringen; ältere Exporter kannten diese Schalter noch nicht. |
| Konfigurationsdatei, Zeile … | Nur die vier dokumentierten Namen verwenden; UTF-8, doppelte Einträge und Anführungszeichen prüfen. Keine PowerShell-Befehle, keine reine Token-Datei. |
| Influx HTTP 401/403 bei Schritt 3 oder Export | Vollständigen neuen API-Token aus der richtigen InfluxDB-Instanz und Organisation verwenden, Read-Recht für `tankapp` setzen. Kein Token-ID/Name/Passwort/Tankerkönig-Key. Genauer Klickpfad in §3B. |
| Health HTTP 401/404 oder anderer Dienst erkannt | Schritt 2 hat noch keinen Token gesendet. URL/Port/InfluxDB-Version und vorgeschalteten Proxy prüfen, nicht andere Schlüsseldateien durchprobieren. |
| Netz-/Lesefehler, obwohl der RPi schreibt | Schreib- und Lesezugriff sowie Rechner-/Proxy-Weg unterscheiden. Phase, HTTP-Status, Fehlerklasse und `errno`/`winerror` aus dem neuen Check beachten; Token zunächst unverändert lassen. |
| Timeout, DNS-, Verbindungs- oder TLS-Fehler | Betroffenen Schritt beachten und Verbindung/Dienst prüfen. Ein sporadischer Timeout erklärt nicht gleichzeitig wiederkehrende HTTP 401. |
| Influx HTTP 404 / keine Zeilen | Organisation, Bucket und Zeitraum prüfen. Eine alte Exportdatei ist kein Nachweis, dass der neue Lauf erfolgreich war. |
| Stationsname mehrdeutig | Nicht als Preis-Zwilling löschen. Uploader auf UUID-Tags aktualisieren, Original-JSONL aus einer Sicherung nachliefern, danach `--uuid-only` exportieren. |
| Replay: `TIME_OFFSET_MISSING` | Ursprüngliche Collector-Zeitzone auf dem RPi klären; anschließend ausdrücklich `--replay-timezone` im Dry-Run und tatsächlichen Replay verwenden. Keine feste Uhrzeit/Quelle in der Sicherung umschreiben. |
| Replay-Prüfung: JSONL-Zeile abgelehnt | Gemeint ist die Preisdatei unter `$BACKUP/poll`, nicht die Stationsliste. Neue Fehlercodes mit Feldursache. Kein `source` umschreiben, keine Zeile/Ack-Datei löschen. |
| Zu wenig Training / Exit 2 | QA und Skip-Gründe lesen, mehr Historie bereitstellen; keine Demo-Daten als Ersatz einspeisen. |

Für Diesel/E5 beim Export `--fuel diesel` / `--fuel e5` zusätzlich setzen
(bei der Dateivariante weiterhin mit `--env-file`). Danach die
entsprechende Datei (`influx_diesel.csv.gz` / `influx_e5.csv.gz`) in `$Daten`
aufnehmen und bei `inspect`, `backtest` und `fit` `--fuel DIESEL` / `--fuel E5`
ergänzen. Vorhandene Historie muss ebenfalls diese Sorte enthalten.

## 7. Optional: Collector am PC mit `data\apikey.txt` prüfen

**Kein notwendiger M3-Schritt.** Für einen einzelnen Test der Tankerkönig-Anbindung
kannst du deine vorhandene Schlüsseldatei unverändert verwenden. Sie enthält
nur den Tankerkönig-Key in einer Zeile (UTF-8 ohne BOM, keine Anführungszeichen).
Den Inhalt nicht im Terminal ausgeben.

Wenn der Pi denselben Key verwendet, seinen Collector für diesen **optionalen**
Einzeltest pausieren: mindestens **300 Sekunden nach dem letzten Pi-Request**
warten, dann den PC-Test durchführen und wieder mindestens 300 Sekunden bis zum
nächsten Request einhalten. Keinen zweiten Dauer-Collector daneben starten.
Für die normalen M3-Schritte oben bleibt der Pi unverändert in Betrieb.

```powershell
Test-Path .\data\apikey.txt
Test-Path .\data\analysis\stations\polling.json

# Nur in dieser PC-Sitzung: eine eventuell gesetzte Variable würde die Datei übersteuern
Remove-Item Env:\TANKERKOENIG_API_KEY -ErrorAction SilentlyContinue

# Separater Testpuffer, nie der produktive Pi-/Uploader-Puffer
py -3 .\data-tools\collect_prices.py --once --out .\data\pc-test-poll
```

Beide `Test-Path`-Abfragen müssen `True` sein. Bei mehreren Polling-Sets
`--poll-city Frankfurt` bzw. den tatsächlichen Set-Schlüssel ergänzen.
Erfolg: eine Preistabelle, `Poll ok: …` und eine JSONL-Datei in `data\pc-test-poll\`;
der Collector beendet sich nach einem erfolgreichen Poll. Bei API-Fehlern kann
auch `--once` erneut versuchen; bei Bedarf mit **Strg+C** abbrechen.

Der produktive Uploader darf diesen Testpuffer nicht einlesen. Ein einzelner
Snapshot ist außerdem noch keine Trainingshistorie; die M3-Engine liest die
Analyse-CSVs aus §3, nicht direkt diese JSONL-Datei.

## Modellstand-Identität (seit 0.90.0)

`engine.models.fit` liefert drei Anzeigefelder zusätzlich zum Artefakt —
reine Provenienz, keine Rechenänderung (`predict` liest sie nicht):

| Feld | Definition |
|---|---|
| `model_version` | Artefakt-/Modellformat-Generation: `"harmonic_ar2-schema{SCHEMA_VERSION}"` (`MODEL_VERSION`, heute Schema 3) |
| `model_id` | Deterministische Inhalts-ID eines Fits: `"mid_" + sha256(kanonisches JSON über `MODEL_ID_FIELDS` + numpy/pandas-Version)[:24]` (`compute_model_id`) — **ohne** `trained_at`, **ohne** Wall-Clock. Zwei Fits auf identischen Daten und identischem Cutoff tragen dieselbe ID |
| `trained_at` | UTC-Zeitpunkt des Fits (ISO 8601, Sekunden); nie Teil der `model_id` |

`model_identity(model)` liest die drei Felder; Altmodelle (Bestand vor
0.90.0) liefern alle drei `None` — `validate_model` kennt keine
Pflichtfelder für sie und toleriert die Zusatzfelder bei Schema 2 wie 3.

**Abgrenzung zu `contract_id`:** `app.gate_context.model_contract_id`
bleibt die **einzige** Kohorten-Identität für Gate und Kalibrierung —
Modellkern, Ziehungsmodi und Niveau-Verfahren, aber keine Fit-ID, keinen
Origin, keine Parameter eines einzelnen Fits. `model_id` darf nie in
`gate_context_key`/`normalize_gate_context` rutschen (sonst fragmentiert
jeder Refit die Kohorte und vernichtet die Lernstand-Evidenz); sie ist
Anzeige-/Vergleichs-Provenienz für die Modellstand-Historie
(`data/runtime/model-history.sqlite3`, [API](API.md#model-history-a-seit-0900))
und steht zusätzlich im Ledger-Snapshot (`model_identity`, Schema 9).

## Fold-Cache-Vertrag (seit 0.90.0)

Der inkrementelle Fold-Cache beschleunigt den 21-Tage-Backtest: Folds, die
unter **identischen Daten und identischem Fenster** schon gerechnet wurden,
werden aus einer JSON-Datei je Station/Kraftstoff wiederverwendet. Er
ändert **keine fachliche Zahl** — kalte und warme Läufe liefern denselben
Bericht: die Reihen (`predictions`, `decision_rows`, Horizont-Frames)
bitgleich, die publizierte Form byte-identisch (`fold["cached"]`
ausgenommen). Nur das **In-Memory**-Report-Dict kann bei NaN abweichen:
Metrikwerte, die kalt als `NaN` berechnet werden, liegen nach dem
JSON-Roundtrip des Cache-Treffers als `None` vor (`write_json` serialisiert
über `json_safe` mit `allow_nan=False`) — veröffentlicht (ebenfalls über
`json_safe`) sind beide Formen identisch. Verifiziert durch
`tests/test_backtest_fold_cache.py` (vergleicht über `json_safe`) und das
Gate `bench_model_runtime.py --mode fold-cache`.

### Vertragsfelder (`app/backtest_cache.py`)

| Konstante/Funktion | Vertrag |
|---|---|
| `CACHE_SCHEMA_VERSION = 10` | Schema-Version des Gesamt-Caches; **jeder** Cache-Eintrag (Tages- und Fold-Cache) trägt sie. Einträge mit abweichender Zahl gelten als Miss — auch alte oder defekte Dateien. Die erste Speicherung nach einem Miss überschreibt die Datei |
| `FOLD_CACHE_SUBDIR = "folds"` | Unterverzeichnis unter dem Cache-Verzeichnis; Datei `<fuel>-<sha24>.json` |
| `FOLD_HORIZON_SPAN = timedelta(hours=192)` | Bewertungsfenster eines Folds: `scoring_end = min(end_utc, origin + 192 h)` — die Auswertung eines Folds endet frühestens 192 h nach dessen Origin, auch wenn der Lauf weiterläuft |
| `fold_cache_path(directory, fuel, fingerprint)` | Pfad ohne `origin` — derselbe Speicherplatz für alle Folds eines Kraftstoffs; die Fingerprint-Prüfung trennt die Folds |
| `fold_fingerprint(...)` | sha256 über den Header (`cache_schema`, `engine_schema`, numpy/pandas-Version, Item-Identität, `origin`, `scoring_end`, `config`, `model_kind`, `shared_draws`, `day_pair`) plus `fit_digest` (Frame bis `origin`) und `score_digest` (Frame bis `scoring_end`). Jede Vergangenheits- oder Fensteränderung erzeugt einen anderen Fingerprint → Neuberechnung |
| `load_fold` / `store_fold` | Lesen/Schreiben eines Fold-Dateieintrags; Payload-Keys sind in `FOLD_PAYLOAD_KEYS` festgelegt — `fold`, `decision_rows`, `decision_skipped`, `predictions`, `predictions_dtypes`, `horizon_predictions`, `horizon_predictions_dtypes`, `horizon_folds`. Die `_dtypes`-Karten je Pfad stellen den JSON-Roundtrip bitgleich her; fehlt einer der acht Schlüssel, gilt der Eintrag als unbrauchbar |
| `FoldStore` | Duck-typierter Store: `accepts(item)`, `get(key)`, `put(key, payload)`. Konstruktor `FoldStore(directory, item, cfg, *, end, model_kind, shared_draws, day_pair)` — **`end` ist Pflicht**: der Store gehört immer zu genau einem Lauf-Stand. `scoring_end = min(self.end, origin + FOLD_HORIZON_SPAN)` |

### Nutzung in `run_backtest` (`engine/backtest.py`)

- Parameter `fold_cache=None` (Default: unveränderte Rechnung ohne Cache);
  `app/model_jobs.py::_backtest` baut je Lauf einen frischen `FoldStore`
  mit `end=end_local` und reicht ihn weiter.
- **Hit:** Der Fold-Block wird erst vollständig im `try` rekonstruiert und
  erst danach angehängt (`continue`) — ein defekter Eintrag führt zur
  Neuberechnung, nie zu einem halben Fold.
- **Miss** (Schema ≠ 8, Fingerprint-Mismatch, unlesbare Datei): Rechnung wie
  bisher; nur Erfolgsfolds werden gespeichert (Skip-Folds mit
  `ValueError` laufen vorher `continue`).
- **Put:** Am Fold-Ende, `OSError` wird geschluckt — ein voller/datensatz-
  geschützter Speicher lässt den Lauf fehlschlagen-frei weiterrechnen.
- `fold["cached"]` steht **nur** im Fold-Dict des Berichts; die Paritäts-
  Prüfung im Bench strippt es (`_strip_report`), Produktionsvergleiche
  achten darauf, es nicht mitzuführen.

### Messstand (0.90.0, synthetik 4 Stationen × 21 Tage)

Belege: `runtime/bench/fold-before.json` (Baseline) und
`runtime/bench/fold-after.json` (Paket B).

| Lauf | Dauer | Folds wiederverwendet |
|---|---|---|
| kalt (Store schreibt 84 Folds) | 49,3 s | 0 |
| warm (+1 Tag) | **21,1 s** (0,43 × kalt ≤ 0,45) | 52 (13 von 21 je Station) |
| Referenz ohne Store | 38,3 s (Baseline 36,76 s) | — |

Parität warm == Referenz == kalt: `b09388d2…` (identisch zur Baseline).
Details und Gates in
[QUALITAET](../entwicklung/QUALITAET.md#rechenpfad-paket-b-0900-vorhernachher).

## Modell-Vertragsmatrix (M1, seit 0.70.0)

Normativ ist `app/model_contracts.py` — diese Datei fasst zusammen. Der
Prüfbericht (§6.3) fand in der Doku zwei Veröffentlichungsmodelle
(`ensemble` in ANALYSE/API, `profile_ar2` in ENGINE); seit 0.70.0 gilt
genau eines:

| Pfad | Status | `shared_draws` | `day_pair` | `decision_release` |
|---|---|---|---|---|
| `profile_ar2` | produktiv | ja | ja | **ja** (einziger Freigabepfad) |
| `harmonic_ar2` | Forschung | nein | nein | nein |
| `ensemble` | Holdout | ja | ja | nein (Vergleichspfad, keine Entscheidung) |

**Bootstrap-Modus als Kohortenglied (0.77.0, A21-B5.1):** Die
Bootstrap-Halbwertszeit ist verteilungsrelevant (Issue 46). Ein frischer
Regime-Monitoralarm oder eine gesperrte Einzelstation verkürzt sie in der
Live-Prognose auf sieben Tage (`app/config.py::regime_adjusted_half_life`);
der Backtest-Pfad bleibt unberührt. Jede Veröffentlichung trägt deshalb
`bootstrap_mode` (`default` | `regime_short`, aus
`app/model_contracts.py::bootstrap_mode` gegen die Basis 14 Tage), und die
Vertrags-Kohorte lautet
`{kind}+day_pair=…+shared=…+bootstrap=…+level_anchor=…` (seit 0.86.0 mit
dem Niveau-Verfahren, seit 0.92.0 zusätzlich `+level_offsets=step_adjusted`; siehe [Rollout](../betrieb/BETRIEB.md#modellvertrag-rollout-phase-3-wp3-seit-0860)).
Zwei verschiedene Ziehverteilungen landen damit nicht in einer M7-Statistik.
Altbestände ohne Feld ergeben `model_contract = unknown` und öffnen keine
Freigabe rückwirkend.

- `is_forecast_released(model_kind)` ist die einzige Stelle, die der
  Freigabekette die Antwort gibt; ein nicht freigegebener Pfad sperrt mit
  `model_not_released` (§6.5 der Kette, vor M7). Der Bootstrap-Modus ist
  **kein** Freigabegrund, sondern eine Kohortengrenze — ein älteres, aber
  gültiges Artefakt ohne das Feld bleibt freigabefähig, trifft aber keine
  gemessene Evidenz.
- Die 12-Uhr-Regime-Auffälligkeit sperrt mit `regime_check_pending`
  (`app/regime_monitor.py`), seit 0.92.0 nur noch bei einem **anhaltenden
  Muster**: Eine Station gilt als auffällig, wenn im gleitenden
  14-Tage-Fenster an mindestens 50 % der beobachteten Tage (mindestens 7
  Tage) ein Anstieg außerhalb von 12:00 Uhr lag. Der Markt sperrt ab 3
  auffälligen Stationen, die zugleich mindestens 30 % ausmachen. Darunter
  erscheint nur der Hinweis `regime_scenario_pending`; er sperrt weder die
  Aktionsfreigabe noch die 24-h-Kurve. Vorher genügten 10 Anstiege in 42
  Tagen, also eine Zahl, die mit Zeitraum und Stationszahl von selbst wuchs.
  Der Monitor steht in `/v1/health` unter `models.regime_monitor`.

## Ein Ereignis für P und Abrechnung (seit 0.92.1)

`app/decision_event.py` legt als einzige Stelle fest, was „eingetroffen“ heißt.
P, Live-Abrechnung und Replay lesen es dort:

| Aktion | Zeitraum | Eingetroffen, wenn |
|---|---|---|
| `wait` | Rasterpunkte im empfohlenen Fenster | `p_jetzt − Minimum > 1 ct` |
| `refuel_now` | dieselben | `p_jetzt − Minimum < 1 ct` |
| `refuel_elsewhere` | Ankunft an der Alternative (Umweg ÷ Tempo, höchstens 45 min) | Nettovorteil über 0 € |

Genau 1 ct ist ein Gleichstand und zählt halb. Eine Meldung gilt 30 min weiter,
eine Schließung beendet sie. Die Kulanz von 30 und 60 min gilt nur noch für
Belege und Erinnerungen.

`refuel_elsewhere` trägt keine Verteilungs-P: Beide Preise sind beim Ausspielen
bekannt. Diese Zeilen zählen in der Trefferquote, aber nicht im M7-Gate.

Gemessen mit einem perfekten synthetischen Modell, nur `wait` nach 12 Uhr,
n = 400: Bias −0,1 pp, Steigung 0,98, volle Freigabe in 90 % der Reihen.
Mit der alten Abrechnung waren es 0 %. Bei n = 200 sind es 60 %.

## Abnahme der 24-h-Kurve (seit 0.92.0)

`engine/calibration.py::assess_candidate` lernt auf den früheren zwei Dritteln
der Ursprungstage und prüft auf dem letzten Drittel:

- **Innere Quantile** (0,10 / 0,50 / 0,90) müssen einzeln in ihrem
  Tagesblock-Bootstrap-Band liegen.
- **Flanken** (0,025 / 0,975) prüft die gemeinsame Abdeckung:
  `PICP95 ≥ min(PICP95_roh; 95 %) − 2 pp` **und** `PICP95 ≥ 90 %`. Eine Kurve
  darf zu breite Rohbänder also auf das Soll verengen. Die Untergrenze gilt
  seit 0.92.1 (`min_calibrated_picp95`): Vorher bestand eine Kurve mit 77 %,
  wenn das Rohmodell noch schlechter war. Synthetisch sinkt die Annahme bei
  halb so breiten Rohpfaden von 30 auf 9 %, bei passenden und zu breiten bleibt
  sie gleich. Auf neuen Tagen lagen die verbliebenen Kurven bei 86 bis 92 %.
- **Holdout-Gewinn:** Der integrierte Brier-Score muss im Holdout belegt
  sinken. Belegt heißt: Das einseitige 95-%-Limit über ganze Tage liegt unter
  null (`holdout_skill_upper95`, `holdout_skill_proven`).
- `validation` nennt `failed_quantiles` sowie den Brier-Score vor und nach
  der Kurve.
- Ein Preis unter allen Rohpfaden zählt auch nach der Kurve als nicht
  abgedeckt. Die Kurve kann dort keine Pfade erzeugen.

Gemessen auf 72 rollierenden Fenstern je Fall (synthetisch, CRPS über **alle**
Fenster, roh → mit dieser Regel):

| Fehler der Rohpfade | Angenommen | CRPS in ct |
|---|---|---|
| keiner | 3 % | 0,76 → 0,76 |
| 2 ct zu hoch | 33 % | 1,47 → 1,23 |
| dreifach zu breit | 14 % | 1,44 → 1,36 |
| dreifach zu breit und 3 ct zu hoch | 10 % | 2,09 → 1,98 |
| zu eng | 10 % | 0,76 → 0,76 |

Ohne systematischen Fehler lehnt die Regel fast immer ab, weil es nichts zu
gewinnen gibt. Mit Fehler halbiert eine angenommene Kurve ihn ungefähr. Sie
wird aber auch dann nur in einem Teil der Fenster angenommen.

Ein **unbestätigter** Regime-Hinweis verwirft eine abgenommene Kurve nicht mehr;
die Hülle trägt dann `regime_warning: true`. Verworfen wird erst bei `detected`
oder `in_force`.

## Signierter Nutzen (Phase 3, WP1, seit 0.86.0)

Die Entscheidungs-Policy optimiert keine einseitig geschönten Risiken mehr:
Ein Preis**anstieg** während des Wartens zählt als echter negativer Verlust —
in ct/L und in € — statt auf 0 gekappt zu werden. Zwei Größen stehen
nebeneinander und dürfen nicht verwechselt werden (beide aus denselben
Bootstrap-Pfaden, je Pfad `m = min_{t∈Fenster} p(t)` bzw. das gewählte
Fenster-Quantil, siehe WP2):

| Größe | Formel | Kappung | Bedeutung |
|---|---|---|---|
| `expected_saving_eur` (`app/pside.expected_saving`, historischer API-Name) | `max(0, (Anker − Median(m)) × Liter)` | bei 0 gekappt | **Typischer** Vorteil (Median): „im günstigsten Moment bis zu …“. Kein Erwartungswert, keine Verlustbilanz. Bleibt die €-Basis der Entscheidungstabelle und des Settlements. |
| `expected_net_saving_eur` (`app/pside.expected_net_saving`, Phase 3) | `Mittel((Anker − m) × Liter)` über alle Pfade | **signiert** (negativ erlaubt) | **Echter Erwartungswert** des Nutzens: gewichtete Gewinn-/Verlustbilanz. Ein Anstieg zählt negativ, ein kleiner Vorteil positiv. |
| `worst_case_saving_eur` (`app/decision_policy.worst_case_saving`) | `(Anker − q90(m)) × Liter`, `q90` = 90-%-Quantil der Fensterminima | **signiert** (seit Phase 3) | Ersparnis im ungünstigen Zehntel der Pfade. Liegt `q90` über dem Anker, ist das Ergebnis ein negativer Verlust (z. B. −19 ct/L → −7,60 € bei 40 L). |
| `worst_case_saving_ct_per_liter` | `(Anker − q90(m)) × 100` | **signiert** | Dasselbe ungünstige Quantil als Preisabstand in ct/L; direkt aus den Draws berechnet, nicht aus gerundeten Euro zurückgerechnet. |
| `risk_adjusted_saving_eur` (`app/decision_policy.risk_adjusted_saving`) | `Erwartung − Gewicht × max(0, Erwartung − Worst-Case)` | Ergebnis darf negativ werden | Tankstand-gewichteter Abschlag (Gewicht 0 ab 50 % Füllstand, 1 ab 10 %). Bei vollem Tank unverändert; bei knappem Tank kann ein schweres Warterisiko das Ergebnis negativ drücken. |

Wo sie stehen: `primary.expected_saving_eur` / `primary.expected_net_saving_eur`,
je Fenster `windows_today[].expected_saving_eur` / `expected_net_saving_eur`,
`decision_policy.risk.{expected_saving_eur, expected_net_saving_eur,
worst_case_saving_eur, worst_case_saving_ct_per_liter, risk_adjusted_saving_eur}` und im Advice-Snapshot
(`expected_saving_eur`, `expected_net_saving_eur`, `reachable_quantile`).
Der `benefit_contract.potential` beschreibt weiterhin nur die gekappte
Median-Größe (`losses_included: false`) — der signierte Erwartungswert ist
eine eigene, zusätzliche Größe, kein Ersatz für `p_better`.

## Erreichbares Fenster-Quantil (Phase 3, WP2, seit 0.86.0)

Das ex-post-Pfad-Minimum `min_{u∈W} P_u` ist die theoretische Untergrenze,
aber kein im Alltag treffbarer Preis — ein einzelner 5-Min-Dip bestimmt das
Fenster. Als realistischere Größe dient das **erreichbare Fenster-Quantil**
innerhalb des 60–120-Min-Fensters, je Pfad:

- `None` = ex-post-Minimum (klassisch, **produktiv**),
- `0.25` = 25-%-Perzentil (Kandidat, tatsächliche Erreichbarkeit nicht belegt),
- `0.50` = Fenster-Median (konservativer).

Berechnung in `engine/probabilities.py` (`block_quantile`,
`sliding_block_quantile`), Konstanten in `engine/timeblocks.py`
(`REACHABLE_QUANTILES`). `app/model_jobs._draws` publiziert
`quantile_25`/`quantile_50` (komprimiert) plus `sliding_q25`/`sliding_q50`
neben den Minima. **Nicht freigegeben:** `app/decide` lehnt Quantil-Anfragen
über Settings, `TANKAPP_REACHABLE_QUANTILE` und Request-Parameter mit
`reachable_quantile_not_released` ab, bevor ein Snapshot geschrieben wird.
Das Settlement bewertet derzeit das Minimum-Ereignis, nicht ein Zeitquantil;
ein experimentelles Quantil darf deshalb weder live noch im Replay Evidenz
für diesen Vertrag erzeugen. Bereits gespeicherte Quantil-Snapshots werden
bei Gate und Frühkalibrierung ausgeschlossen. Die Quantilmatrizen bleiben
für isolierte Diagnose verfügbar; bei angeschnittenen Blöcken gibt es keine
Quantil-Suffix-Draws.

**A/B-Status:** `data-tools/ab_policy_backtest.py` vergleicht die
prognostizierten Größen paarweise auf denselben Draws. Es simuliert weder
Kaufentscheidungen noch tatsächliche Kaufpreise und ist **kein** Nachweis für
realisierte Ersparnis, Verlust- oder Empfehlungsquote. Sein exploratives
Zeilen-Bootstrap berücksichtigt Abhängigkeiten zwischen Stationen und
Zeitfenstern nicht. Prognosen ohne Preisanker (`last_price` oder `price`)
werden übersprungen, statt einen Preis zu erfinden. Daher kann das Werkzeug
keine Übernahme begründen.

**Isolierter gepaarter Replay:** `data-tools/paired_policy_replay.py` passt
je Ursprung einmal auf strikt davor liegende Daten, veröffentlicht einmal und
rechnet Minimum, q25, q50 sowie ein Minimum mit der alten Risikokappung auf
exakt diesem Stand. Die alte Risikoregel wird nur als Forschungsarm nach
Commit `aa26d1389f2b35948b13d5f166af99d1e2f66d9e` rekonstruiert: Worst-Case und
risikogewichtete Ersparnis werden jeweils bei null gekappt; alle übrigen
Eingaben und Regeln sind aktuell und identisch. Dies ist kein vollständiger
Vergleich zweier Softwarestände. `risk_comparison` zeigt die beiden Kennzahlen,
Differenz, Paarabdeckung und Anzahl abweichender Aktionen rein deskriptiv.
Ohne Tankstand unter 50 % bleibt das Risikogewicht null. Fehlende oder nicht
übereinstimmende Draw-Artefakte sowie angeschnittene Quantilfenster werden
nicht still durch Minima ersetzt. Der private Forschungspfad schreibt weder
Advice-Snapshots noch Verfügbarkeitsmetriken oder Kalibrierung. Im Shadow wird
nur M7 hypothetisch freigegeben, die übrigen Sperren gelten. Jeder Fold hat
leere Scratch-Hysterese und keine persönlichen Belege.

Die **vorab feste Kaufregel** kauft bei „jetzt“ bzw. ohne Empfehlung am
frischen Anker; bei „warten“ beim ersten beobachteten offenen Preis im Fenster,
der den zum Ursprung berechneten Zielpreis erreicht, sonst zum festen
Fensterende mit maximal zehn Minuten alter offener Beobachtung. Bei einer
Alternative wird der Preis am konservativ berechneten Ankunftszeitpunkt und
der Umweg berücksichtigt. Ohne hinreichende Beobachtung wird die gesamte
Paarung ausgeschlossen, niemals der spätere Tiefstpreis gewählt. Das Ergebnis
ist ein **simulierter**, kein durch einen Tankbeleg nachgewiesener Kauf.

Der Bericht vergleicht mittlere Ersparnis in € und ct/L, Verlust-, Empfehlungs-
und Wartequote sowie Fehlfälle nach einem beobachteten kurzen Dip (Erholung
innerhalb zehn Minuten bis zum simulierten Kauf, Kauf verfehlt 1 ct/L). Das 97,5-%-Intervall je
Kandidat korrigiert die zwei Kandidatenvergleiche nach Bonferroni und
resampelt Tage, nicht einzelne Fenster; längere zeitliche Abhängigkeiten sind
damit nicht vollständig erfasst. `positive_evidence` verlangt
einen als eingefroren bestätigten echten Holdout, mindestens 30 bewertbare
Tage, mindestens 90 % Paarabdeckung und eine positive untere Intervallgrenze;
die Bestätigung der Unberührtheit ist eine Betreiberangabe, keine automatisch
verifizierte Tatsache. Auch ein solcher Befund schaltet **nichts automatisch**
frei und ersetzt weder Datenqualitätsprüfung noch einen zum Quantilereignis
passenden Gate-/Settlement-Vertrag. Beispieldaten und fehlende Abdeckung bleiben
`inconclusive`. Der Default bleibt `None`, solange der echte NAS-Lauf und die
Freigabe ausstehen. Ablauf: [Betrieb](../betrieb/BETRIEB.md#modellvertrag-rollout-phase-3-wp3-seit-0860).

## Entscheidungsfreigabe als Produkt-Blocker (A5/M7, seit 0.70.0)

Der Prüfbericht (§6.2) stuft `decision_ready=false` als Produkt-Blocker
ein, nicht als Technik-Detail: Solange die Freigabe fehlt, trägt der
Preisvergleich die Ansicht „Jetzt“ (UI.md/MICROCOPY.md §4b) und keine
Fenster-Prognose. Die Technik dazu:

- **M7-Archiv (A5) — nie umgesetzt:** Der Prüfbericht (§6.2) verlangte einen
  Datensatz je Gate-Schnitt in `runtime/m7/archive.jsonl`. Einen Schreibpfad
  gab es nicht: `app/m7_release.py` (0.70.0) konnte Einträge bauen, anhängen
  und lesen, hatte aber keinen Produktions-Aufrufer — nur zwei Tests. Mit
  0.82.0 (Legacy-Audit, Phase 2) sind Modul und Tests entfernt. Die Sperre
  selbst ist davon unberührt: Unter n < 100 abgerechneten Empfehlungen je
  Kohorte (`M7_MIN_RECOMMENDATIONS` = `GATE_FULL_MIN_N`, `app/feedback.py`)
  bleibt `decision_ready=false` mit der Begründung „Keine klare Empfehlung —
  …“ (`app/decide.py`). Beleg der Gate-Schnitte ist der Advice-Ledger unter
  `runtime/feedback/`, kein separates Archiv.
- **Verfügbarkeit messen (M5):** `app/decision_metrics.py` zählt über ein
  rollierendes Fenster (500 Antworten) den Ready-Anteil, die
  Sperrhäufigkeiten und die Trennung M7-Sperre vs. technische Sperre.
  `/v1/health` trägt `decision_availability` mit `ready_share`,
  `m7_blocked_share` und `technical_blocked_share`.
- **Datenqualität der Veröffentlichung (M3):** Jede Publikation trägt
  `data_quality` (Stationen voll/lückig/dünn/unbekannt, `weak_share`);
  `THIN_TRAIN_DAYS = 35` unter den 42 Trainingstagen heißt dünn, ein
  fehlendes oder ungültiges `n_days` heißt `unbekannt` und zählt in
  `weak_share` mit (seit 0.89.0; vorher fiel es als `voll` durch).
  Die Ablation kennt `--seeds` und `--gap-pattern-from` (`real_gaps`
  aus echten Lücken-CSVs); Details in
  [MISSINGNESS.md](MISSINGNESS.md#lücken-ablation-seit-0700).
- **Replay-Abnahme (M2):** `run_replay.py` schreibt ein
  `acceptance_manifest` (Holdout-Pfad, SHA-256, Bytes, Rolle,
  Frozen-Hinweis); synthetische Replays tragen explizit keinen Hash und
  sind kein Abnahmebeleg. Details in [REPLAY.md](REPLAY.md#abnahme-manifest-seit-0700).

## Noch offen in M3

1. Zweitmodell (ETS/Local-Level) und inverse-MASE-Ensemble aus vorangehenden Tests.
2. CUSUM-Sprungtage, gesonderte MASE <0,80 an sprungfreien Tagen.
3. Out-of-sample-Intervallkalibrierung / ACI nach ausreichender Live-Historie.
4. Echt-Daten-Abnahme: MASE <0,95 gesamt, Pinball (τ=0,5 und asym τ=0,75)
   besser als Naive, PICP 95 % zwischen 90–98 %. Keine alten Demo-Messwerte
   übernehmen.

*(Geschlossen 11.09.2026: gepoolter Feiertags-Dummy je Bundesland und
Sprung-Hazard im Strukturmodell (§3.2); Hampel-Filter (§3.1);
Mehrtage-Backtests +3 d/+7 d und Rolling-PICP 7 d mit Badge (§3.3.3/§3.4);
NAS-Job Backtest 21 d statt 7 d.)*

</details>

## Früh-Kalibrierung (seit 0.81.0)

Die PIT-Kalibrierung (`engine/calibration.py`) braucht 500 PIT-Punkte und
eine zeitgetrennte Abnahme. Für die vorläufige Stufe gilt ein kleineres, aber
nicht weicheres Verfahren (`engine/conformal.py`, `app/calibration_job.py`):

- **Isotonic (PAVA)** über `(p, y)`-Paare der Gate-Evidenz: monoton nicht
  fallende Zuordnung der ausgespielten Wahrscheinlichkeit auf die beobachtete
  Trefferquote, ohne Glättung (Pooling benachbarter Verletzer).
- **Split-Conformal** über die Nichtkonformität `s = 1 − p(y)`: Das
  `⌈(n+1)·(1−α)⌉`-Quantil `q` der Lernmenge bestimmt die Vorhersagemengen;
  auf der Prüfmenge wird die Abdeckung gemessen (Ziel **PICP ≥ 90 %**).
  `conformal_threshold = 1 − q` beschreibt, wie weit die Zuordnung weiten
  musste — er ersetzt keine Entscheidungsschwelle.
- **Zeitliche Trennung:** frühere zwei Drittel der **Tage** lernen, das
  letzte Drittel prüft. Ohne diese Trennung bleibt das Artefakt abgelehnt
  (`missing_temporal_split`); eine In-Sample-Abdeckung ist kein Nachweis.
- **Zwei Wege zur Abnahme** (seit 0.92.0, `accepted_by`):
  `isotonic` = die Kurve verschlechtert den Brier auf der Prüfmenge nicht und
  die Abdeckung liegt bei mindestens 90 %; `published_probability` = die
  ausgespielte Wahrscheinlichkeit erreicht die Abdeckung selbst und schlägt
  auf der Prüfmenge die Trefferquote der Lernmenge. Vorher zählte nur der
  erste Weg. Eine bereits passende Wahrscheinlichkeit scheiterte daran meist,
  weil es nichts zu verbessern gab.
- **Schranke gegen zu sichere Wahrscheinlichkeiten** (beide Wege, auf der
  Prüfmenge): Spiegelhalter-z ≤ 0,5 und die mittlere Wahrscheinlichkeit
  höchstens 5 pp über der Trefferquote (`overconfidence_z`, `overstatement`).
  Zu vorsichtige Werte sperren nicht. Ohne die Schranke ließ der zweite Weg
  bei n = 35 auch 38 % der zu sicheren Reihen durch, mit ihr 10 % wie vor
  0.92.0. Passende Reihen: 13 % vor 0.92.0, jetzt 40 %.
- **Zwischen zwei Knoten** wird linear interpoliert. Bis 0.91.x galt der Wert
  des oberen Knotens, die Kurve war dadurch systematisch zu hoch.
- **Ablehnung ist ein Ergebnis:** `rejected_validation`, wenn keiner der
  beiden Wege trägt. Die Stufe bleibt dann `raw`.
- **Ablage:** `store["calibration"][<context_key>]` mit Status, Kurve,
  Quantil, PICP, Brier vor/nach und Herkunft (`source: replay|live`).

Die Abnahme betrifft die **Ereigniswahrscheinlichkeit** der Entscheidung,
nicht die Quantilsverteilung der Pfade. Die Vollfreigabe verlangt weiter
`n ≥ 100` und ein 95-%-Intervall komplett unter beiden Referenzen. In der
Kohorte `pit_24h` bleibt die vorläufige Stufe ab n = 100 bestehen, bis dieser
Nachweis steht; `raw` behält die Obergrenze. Widerlegen die Belege die
Kalibrierung (Bias-Intervall ohne 0 oder Steigung sicher unter 1), endet sie.

Das Intervall der Brier-Differenz zieht ganze Tage mit Zurücklegen. Die
Klimatologie-Referenz lässt dabei **alle** Kopien der bewerteten Zeile weg
(`_loo_reference_briers`, `copies`), sonst bewertet sie sich an ihrer eigenen
Antwort.

**Was die Kurve nicht tut:** Sie wird nicht auf die ausgespielte `p_correct`
angewendet. Das Gate misst die Verteilungs-P; würde man sie vorher durch die
Isotonic-Kurve schicken, prüfte das Gate seine eigene Ausgabe (zirkulär) und
die Abrechnung wäre nicht mehr dieselbe Größe wie im Live-Ledger. Die Kurve
und das Conformal-Quantil sind der **Nachweis** dafür, dass die
Ereigniswahrscheinlichkeit trägt (PICP ≥ 90 %, kein schlechterer Brier auf der
Prüfmenge) — sie begründen die vorläufige Stufe, sie verändern die Zahl nicht.
Grenze: [LUECKEN](../planung/LUECKEN.md).

## Numerische Pfade: Produktionsstand (seit Abschluss Teil B, 30.11.2026)

Die Modellkette rechnet auf **einem** Pfad. Experimentelle Schalter
(`METHOD_1_*`/`METHOD_2_*`/`METHOD_3_*`) gibt es nicht mehr — weder als
Modulkonstante noch als Umgebungsvariable. Was hier steht, ist der einzige
Weg, den `fit`, `predict`, Backtest und Veröffentlichung nehmen.

**Aktiv — Methode 2 (Vektorisierung des Bootstrap).**

- **Block-Tensor:** gezogene Tagesblöcke werden als ein Fancy-Index
  `block[day_draws[:, day_codes], slot]` über alle Pfade gelesen, statt Tag
  für Tag in einer Python-Schleife.
- **Segmentweise PAVA-Deduplizierung** (`models.project_paths`): Innerhalb
  eines Segments `[12:00 Uhr, nächste 12:00 Uhr)` hängt der projizierte Pfad
  nur von den gezogenen Tagesblöcken ab. Liegen `day_codes`/`day_draws` vor,
  dedupliziert ein Ganzzahlschlüssel `(Draw erster Tag, Draw zweiter Tag)`
  statt `np.unique(axis=0)` über alle Pfade.
- **PAVA** (`models.isotonic_decreasing`) läuft auf reinen Python-Floats
  (bitgleich zu float64) mit Kurzschluss für bereits fallende Verläufe.
- **Schnelle Quantile** (`models._fast_path_quantiles`): vollständig endliche
  Spalten über `np.sort(axis=0)` + lineare Ordnungsstatistik, gemischte
  Spalten über `np.nanquantile`. **Grenze:** NumPy interpoliert Quantile
  zweigeteilt (`a + (b−a)·t` für `t < 0,5`, sonst `b − (b−a)·(1−t)`); der
  schnelle Pfad rechnet nur die erste Form und kann deshalb im **letzten Bit**
  abweichen. Belegt (`test_fast_path_quantiles_last_bit_is_known_not_hidden`):
  bei `t = 0,8` und Nachbarn um `1,026437230553480` liefert die einseitige
  Form `…804`, NumPy `…801` — 2,2e-16. Ob eine Spalte abweicht, hängt von den
  Daten ab; viele Gitter sind bitgleich. In der auf 0,1 ct/L gerundeten
  Veröffentlichung ist die Differenz null — bitgleich auf Rohwerten ist sie
  nicht.
- **Exakte diskrete Ordnungsstatistik** im Tages-Block-Bootstrap
  (`engine/selection.py::_day_block_bootstrap`): Block-Histogramme statt
  2000× Konkatenieren + Sortieren, bei > 1024 eindeutigen Werten fällt der
  Lauf auf die direkte Median-Berechnung zurück. Die Ziehfolge ist die von
  `Generator.choice(…, p=…)` (kumulierte Gewichte + `searchsorted` auf
  denselben Uniforms), also identischer RNG-Verbrauch.

**Aktiv — Methode 3 (Gitter & Serialisierung).**

- Lokale Raster (`index.tz_convert(cfg.timezone)`, `.normalize()`) werden
  **einmal** gebaut und an `features`, `slots`, `level_gap` und die
  Tagesblöcke weitergereicht — die frühere Variante boxte Millionen
  `pd.Timestamp`-Objekte.
- `engine/holidays.py` cachet Feiertagsmasken je `(Raster, Bundesland,
  Zeitzone)`; der Schlüssel trägt nur regelmäßige Raster (`freq` gesetzt),
  und herausgegeben wird immer eine Kopie.
- `engine/storage.py::json_safe` dispatcht über `type(value) is …` vor der
  `isinstance`-Kette; `write_json` puffert den Text und schreibt ihn binär.
- Die Veröffentlichung serialisiert spaltenweise über `tolist()` statt
  `itertuples`/`.iloc`; die Rundung auf `QUANTILE_DECIMALS` (0,1 ct/L, O10)
  ist inline dieselbe Regel.

**Verworfen — Methode 1 (IRLS-Warm-Start / Cholesky).** Vollständig ausgebaut:
`_wls_cholesky`, `beta_init`/`pool_beta_init`/`prev_beta` und die sortierten
Slot-Mediane sind entfernt. Der Benchmark maß **0,983×**, also keinen Speedup
([Archiv](../archiv/REPLAY-OPTIMIERUNG-2026-11-30.md)), dafür einen
Kollinearitäts-Sonderpfad: `X^T W X` ist bei nahezu kollinearen Eingaben
(z. B. konstantes `jump_age = 168` ohne beobachteten Sprung) schlecht
konditioniert und brauchte einen Rückfall auf die SVD.

**`huber_fit` läuft auf dem Referenzpfad.** Jedes IRLS-Schritt löst das
gewichtete Ausgleichsproblem mit `np.linalg.lstsq` (SVD) — das ist von Anfang
an die Minimum-Norm-Lösung, braucht keinen Kollinearitäts-Sonderfall und ist
bitgleich zum Verhalten vor Methode 1. Abbruch bei `max|Δβ| < 1e-8`.

**Nachweis.** `data-tools/benchmark_replay_optimizations.py` fährt die
unveränderte Produktionskette und rechnet jeden dieser Bausteine mit seiner
naiven Definition nach (Referenzlogik liegt im Skript, nicht im Produktivcode);
Exit-Code 0 bei Parität. Aufruf und Grenzen:
[REPLAY.md](REPLAY.md#verifikation-der-numerischen-pfade).
