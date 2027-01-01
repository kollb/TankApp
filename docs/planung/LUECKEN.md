# Projektstand und Grenzen

> Stand: 01.01.2027 · App-Version 0.96.0
> Abgleich von Produktkonzept, Konfiguration und Release-Stand.
> Kein Nachweis eines neuen Hardwaretests oder einer neuen Live-Daten-Messung.

## Inhaltsverzeichnis

- [Implementierter Stand](#implementierter-stand)
- [Offene Arbeit](#offene-arbeit)
- [Ausstehender Betriebsnachweis](#ausstehender-betriebsnachweis)
- [Bewusste Grenzen](#bewusste-grenzen)
- [Verworfene Performance-Kandidaten (Paket B)](#verworfene-performance-kandidaten-paket-b-0900)
- [Belege und Zuständigkeiten](#belege-und-zuständigkeiten)

## Implementierter Stand

| Bereich | Aktueller Stand | Maßgebliche Beschreibung |
|---|---|---|
| Datenerhebung | Mehrstadt-Collector, RAM-Ring, Heartbeat, Upload mit Ack und Wiederholung | [Architektur](../architektur/ARCHITEKTUR.md) |
| NAS | Archiv-Nachholung, Modell- und Selektionsjobs, Fortschritt, Alarme, Backup; `/health`-Readiness vor Modell-Refresh und Hintergrund-Prewarm mit maximal 30 s Wartezeit | [Betrieb](../betrieb/BETRIEB.md) |
| Oberfläche | Seit 0.96.0 beantwortet die Übersicht bei gesperrter Freigabe drei Fragen getrennt (Preis-Einordnung als Marktvergleich, Umweg-Vergleich nur mit zwei frischen Preisen, Warte-These pausiert mit genau einem Grund) — das Gate wird nie umgangen, keine angedeutete Empfehlung. Seit 0.91.0: Übersicht + Stationen in der Alltagsnavigation, dahinter Labor/System/Einstellungen/Glossar. „Belege & Bilanz“, Belegformular, Outbox und Wallet-Anzeige entfernt; alte `?tab=belege`-Links führen zur Übersicht. Die Übersicht beantwortet eine Frage; der Atlas nutzt ausgewählte → angeheftete → nächste frische Referenz. Vorteil nach Fahrtkosten erfordert dieselbe Referenz-ID und `ref_price_fresh=true`; veraltete Alternativpreise sind markiert. | [UI](../produkt/UI.md) |
| Labor | Seit 0.96.0 sechs ruhige Abschnitte: Banner (Freigabe-Stufe und Ereignis-P getrennt), Kernzahlen mit Freigabe-Checkliste, Diagnostik-Charts, Allzeitbilanz mit Aktionen, „Verlauf & Modellvergleich“ als eigener Abschnitt, **ein** eingeklappter Technik-Bereich; Kalibrierungs-Bins, Prognose-vs.-Ist (24 h/3 Tage/7 Tage), Wochen-Heatmap, gefiltertes Tagebuch | [UI](../produkt/UI.md#labor-aktuelle-datenansichten) |
| Modell | Default `profile_ar2`, gemeinsame Ziehung, Day-Pair; bei frischem Regime-Monitoralarm verkürzte Bootstrap-Halbwertszeit nur in der Live-Prognose, ohne alte PIT-Kalibrierung. Die Verkürzung ist als `bootstrap_mode` veröffentlicht und bildet eine **eigene M7-Kohorte** (`…+bootstrap=regime_short`), damit zwei verschiedene Ziehverteilungen nicht in einer Statistik landen | [Engine](../referenz/ENGINE.md) |
| Kalibrierung | PIT-Kandidaten-/Aktivierungspfad vorhanden; 24-h-Horizontfilter und Herkunftsprüfung noch fehlerhaft, siehe NAS-/Pi-Befund M1/M6 (Bericht nicht im Bestand). Seit 0.96.0 ist die Ereignis-Kalibrierung fit-/serverseitig dieselbe Funktion (Zwei-Parameter-Platt, `logit_p`), auf derselben Eingangsgröße (entkoppelte P statt publizierter P) und der Fit kohortenrein; Artefakte der alten 6-Feature-Domäne werden abgelehnt (Rückfall `decoupled`). OOF-Zahlen für `platt_logistic` aus 0.95.1/0.95.2 sind wegen der alten Domäne nicht mit neuen vergleichbar | [Offene Arbeit](#offene-arbeit) |
| Produktfreigabe | M7-Ledger-Gate getrennt vom technischen `calibrated`; kein automatisches Nachregeln der Prozent-Gates; `decision_ready=false` seit 0.70.0 dokumentierter Produkt-Blocker (Preisvergleich trägt die Übersicht, Verfügbarkeit in `/v1/health`; ein M7-Archiv je Gate-Schnitt wurde nie umgesetzt, Modul mit 0.82.0 entfernt — siehe [Bewusste Grenzen](#bewusste-grenzen)) | [Konzept](../produkt/KONZEPT.md#ehrlichkeits-regel) |
| Entscheidung | `latest_by`, DST-sichere UTC-Blockidentität, exakt geschnittene Restfenster und getrennte €-Semantik; `/decide` liefert maximal fünf Alternativen plus `price_fresh`/`ref_price_fresh` | [API](../referenz/API.md) |
| Mengen-/Nutzenvertrag | Physische freie Menge, explizites What-if, benanntes Medianpotenzial, ausführbare Strategie und Oracle-Untergrenze getrennt; historische Belege bleiben unverändert | [API](../referenz/API.md) |
| Persönliche Daten | Folgen, Intents, Belege, Storno, CSV-Export, Profile und Offline-Queue | [API](../referenz/API.md) |
| RP2 | React-Leseausgabe mit lokalem Build (einzige Oberfläche; ohne Bundle ehrlicher 503); Readiness-geprüfter NAS-Proxy, versionierte Tab-Verträge; Pi nur Preisvergleich, keine Aktionen | [RP2](../betrieb/RP2.md) |
| Qualität | Unit-Tests, Browser-Suite mit Mocks und eigene Demo-Suite ohne Mocks | [Qualität](../entwicklung/QUALITAET.md) |
| Externer Worker (0.95.0) | Replay auf eigenem Rechner (Zero-Repo-Binary): Per-Worker-Einschreibung mit Credential-Hash, Sitzungs-Token je Versuch, NAS-fixierte Soll-Hashes (Bundle/Daten/Config/Polling/Engine), ein Export je Versuch (gz-Cache), Fortschritts-Lebendigkeit + Watchdog, `interrupted` per Fortsetzen; Review-Härtung B1–B13 umgesetzt, QA-Runde zur Starttauglichkeit (Windows/.exe + Linux, `--selftest` im CI-Smoke, Startanleitung + Release-Ablauf in WORKER.md; SHA-Pinning offen, B57). Noch **kein Betriebsnachweis** mit echter Windows-.exe | [Worker](../betrieb/WORKER.md) |

Die frühere Abweichung zwischen Backtest-Kern und veröffentlichtem Modell ist
kein offener Codepunkt mehr. Die Referenzmessung auf dem echten Bestand bleibt Voraussetzung, bevor
eine neue Güteabnahme behauptet wird; sie ist kein unabhängiger Ausbauauftrag.

## Offene Arbeit

**Phase 3, Vorher-/Nachher-Vergleich:** Der isolierte Replay vergleicht die
alte Risikokappung mit der signierten Regel auf derselben Veröffentlichung;
ein kontrollierter Regressionstest enthält unterschiedliche Empfehlungen und
simulierte Kaufpreise. Ein Vergleich auf echten Daten steht aus. Die
Rekonstruktion ändert nur die Risikokappung und vergleicht nicht zwei gesamte
Softwarestände; ohne Tankstand unter 50 % ist der Risikoabschlag null. Ein
synthetischer Lauf ist kein Ersatz für den echten Vergleich.

**Phase 3, erreichbares Fenster-Quantil:** Ein gepaarter Backtest auf echten
beobachteten Preisen steht aus. `data-tools/paired_policy_replay.py` rechnet
Prognosen point-in-time neu und vergleicht die Policies auf denselben Pfaden
mit einer kausalen, simulierten Kaufregel. Der isolierte Evaluator schreibt
kein Gate; seine Annahmen und Grenzen stehen in der Engine-Referenz. Ein
synthetischer Lauf und der reine Prognosevergleich
`data-tools/ab_policy_backtest.py` ersetzen keinen echten Holdout-Nachweis;
das Minimum bleibt produktiver Default. Auch Shadow-Prüfung, Aktivierung und Replay auf
dem Unraid-NAS sind ohne Zugriff auf dessen Daten noch nicht nachgewiesen.
Siehe [Engine](../referenz/ENGINE.md#erreichbares-fenster-quantil-phase-3-wp2-seit-0860)
und [Betrieb](../betrieb/BETRIEB.md#modellvertrag-rollout-phase-3-wp3-seit-0860).

**Überlappende Zeitfenster:** Neue Modellläufe veröffentlichen zusätzlich zum
unveränderten Altformat vollständige 2-Stunden-Minima im 60-Minuten-Raster.
Die Entscheidung verwendet diese Fenster und eine getrennte M7-Kohorte;
Altbestände bleiben bei den disjunkten Blöcken. Angeschnittene Fenster haben
mangels Suffix-/Prefix-Draws keine Verteilungs-P. Die Größe wird im produktiven
Stationsdatei-Layout je Datei geprüft; ein neuer Gesamt-Monolith für elf
Stationen würde das alte 8-MB-Budget überschreiten und wird nicht geschrieben.
Eine neue statistische Gütefreigabe aus Betriebsdaten ist damit nicht belegt.

**Regime-Gewichtung:** Ein aktueller Monitor-Alarm oder eine einzelne gesperrte
Station begrenzt die Halbwertszeit neuer Live-Draws auf sieben Tage und
verwendet keine alte PIT-Kurve. Seit 0.77.0 trägt jede Veröffentlichung ihren
wirksamen `bootstrap_mode`; die Vertrags-ID trennt `default` und
`regime_short`, damit die 500-Draw-Verteilung des verkürzten Laufs nicht in
derselben M7-Statistik wie der Standardlauf landet (A21-B5.1). Altbestände ohne
Feld bilden die Kohorte `unknown` und öffnen nichts rückwirkend. Die
historischen Backtest-Folds behalten ihren bisherigen Pfad; eine zeitgetrennte
Gegenmessung der veränderten Live-Prognose und der Nachweis auf Betriebsdaten
stehen aus — die Kohortentrennung macht die beiden Verteilungen vergleichbar,
sie belegt keine Güte. Ein Monitoralarm kann auch ein Datenproblem bedeuten und
ist kein Beweis eines Marktsprungs.

**UX-Neuentwurf, Batches 1–3 (0.73.0–0.75.0).** Jetzt und Woche, Labor,
Stationen und Ich sind verdichtet; Rohdaten sind Betreiber-Sicht in „System“.
Batch 3 setzt die zuvor ausgeklammerte Verdichtung der globalen Kopfzeile
(C13) um: Unter 1280 px bleibt die Shell einzeilig, die Antwort-Überschrift
passt bei 320 × 720 in den ersten Viewport. Die 390-px- und Desktop-Abnahmen
bleiben bestehen. Aus diesem Neuentwurf ist kein UX-Auftrag mehr offen.

In [TODO](TODO.md) stehen unmittelbar ausführbare Korrekturen:
**A14** klärt die Rechts-/Terminbasis vor weiteren Regime-Eingriffen.
Der Labor-Umbau einschließlich des schmalen Kartenumbruchs ist implementiert;
B5 ist im [Release 0.59.2](../releases/CHANGELOG.md#0592--2026-09-20) dokumentiert
und wird nicht erneut beauftragt.

Der NAS-/Pi-Befund vom 20.09.2026
ergänzt bestätigte Integrationsfehler. Die UX-Batches 1–3 sowie der
konservative Failover aus **NAS/Pi Batch 3** sind im Code korrigiert;
verbleibende Arbeit steht in
[TODO](TODO.md#n1-naspi-integrationsfehler-beheben). Es gelten folgende Grenzen:

- **Datenintegrität:** Outbox, fail-closed Stores und konsistente Publikation
  sind implementiert. Die 90-Tage-Retention lagert in `archive.jsonl` aus;
  Jahres-/Allzeitbilanz und die M7-Grundgesamtheit lesen Hot-Store plus Archiv
  (0.63.0, F3). Der 90-Tage-Live-Fenster-Handover bleibt unverändert.
- **Schutz:** Der optionale Lesetoken schützt keine unverschlüsselte
  Verbindung; Betrieb und Zugriffsschutz bleiben Betreiberaufgabe.
- **Failover:** Der Pi ist ausdrücklich kein gleichwertiger Decision Layer:
  keine eigene Aktionsfreigabe, keine lokale Modellinferenz, kein zweiter
  Ledger-Schreiber. Readiness, gebundene API-Verträge und Wiederkehr-Flush
  sind mit echten Handlern im Browser geprüft; Zielhardware-Latenzen und
  Stromausfall nicht. Offene NAS-Formulare bleiben im selben Tab erhalten;
  ungebuchte Entwürfe sind kein versprochener persistenter Beleg. Alte Tabs
  vor 0.61.0 benötigen einmalig ein Update/Reload. Backoff begrenzt, wann eine
  wartende Outbox tatsächlich erneut sendet.
- **Modelle:** Die Batch-4-Verträge (0.62.0) sind im Code korrigiert:
  Horizont-Vorlauf statt Fensterlänge im NAS-Kandidaten (M1), kausale
  Hampel-Aufbereitung mit getrennter Datenqualitätsdiagnostik (M2),
  DST-sichere Mittagsgrenzen (M3), Gapfill-Priorität je
  Verfügbarkeits-Bucket (I4), Bias-/Mittel-Prüfung mit gemeinsam
  block-resamptem Skill-Gate (M5) und Day-Pair-/Regime-Provenienz der
  Kalibrierungsaktivierung (M6). Offen bleibt der **Betriebsnachweis auf
  NAS-Daten** (ausstehender Betriebsnachweis unten) und zwei ehrliche
  Grenzen: (1) Die *endgültige veröffentlichte Prognose* wird nicht selbst
  out-of-sample replayt — der Kalibrierungsnachweis läuft auf dem
  zeitgetrennten PIT-Holdout des Backtests, ein Live-Replay der
  publizierten Kurve braucht Betriebshistorie; (2) der kausale Hampel-Filter
  entfernt den ersten Poll eines echten Sprungs (ein Bucket FFill) —
  Trainingspreise starten bestätigte Sprünge einen Bucket später, die
  Diagnostik (`price_raw`) bleibt ungefiltert. Außerdem entwertet der
  M6-Vertrag veröffentlichte Kurven des Altvertrags (ohne `day_pair`):
  Der erste Lauf nach dem Update bleibt sichtbar unkalibriert, bis der
  Backtest einen Kandidaten mit ausgewiesenem Modus liefert.
- **Nachreichen:** Mit 0.63.0 nachgezogen (I5/I3): ein höherer Watermark
  während eines Jobs erzeugt genau einen Folgelauf; der Uploader-ACK ist ein
  Datei-Offset plus Event-Zeit, Stationsname/Stadt sind Felder. Der
  Betriebsnachweis bleibt die echte ACK-Datei und der Pi-Heartbeat, nicht nur
  der Unit-Test.

Die Bestandsübersicht oben bezeichnet implementierte Komponenten, nicht deren
Fehlerfreiheit. Synthetische Gegenproben belegen die beschriebenen Fehler,
aber keine neue Hardware-, Influx-Restore- oder Feldqualitätsabnahme.
Ein zweiter Ledger-Schreiber, eine Datenbankmigration, neue Schreibauthentisierung
oder Pi-Modelltraining sind Vorschläge bzw. gesonderte Architekturentscheidungen,
keine beschlossenen Funktionen.

**Noch nicht beauftragter Regime-Ausbau:** A15 und H6–H10 hängen von der
bestätigten Rechtslage, dem betroffenen Bestand und der Entscheidung für
weitere Eingriffe ab. Voraussetzungen und Abnahme bleiben im
[Regime-Plan](REGIME.md#aktivierungsbedingungen) erhalten. Die Punkte sind
nicht erledigt, aber auch keine voraussetzungslose Pflichtliste.

**Unverbindliche Review-Vorschläge** (Konditionierung beider Stationen,
dynamische Frischeschwelle, engeres Slope-Gate, PIT-Tail-Gitter, Mehrtage-
Hinweis und Regime-Dedup) bleiben unverbindliche
Vorschläge.
Sie sind keine zugesagten Features und erzeugen ohne konkrete Entscheidung
keinen Eintrag in TODO. Dasselbe gilt für zusätzliche Ensemble-Gewichte.

## Ausstehender Betriebsnachweis

**Heatmap und CI:** Die Zell-Fortschreibung liest weiter das vollständige
Influx-Fenster. Ihre Laufzeit und Cache-Treffer sind bisher nur mit Mock-Daten
belegt, nicht auf dem NAS mit echtem Bestand. Ein GitHub-Actions-Lauf unter
**drei Minuten** ist ebenfalls nicht nachgewiesen; kalte Image-/Browser-Builds
und Runner-Downloads können ihn überschreiten. Vor der Abnahme reale Laufzeiten
und Cache-Hits messen; die vollständige Bildsuite läuft planmäßig und auf Abruf,
auf `main` nur ein Smoke-Test ([Qualität](../entwicklung/QUALITAET.md#ci-und-bildparität)).

Diese Grenzen gelten für spätere Freigaben oder Erweiterungen. Sie sind keine
laufenden Handlungsaufträge: Reine Betriebszeit (B6), noch fehlende Füllungen,
optionale ACI-Aktivierung und Winterbeobachtung stehen deshalb nicht in TODO.
Solange Nachweise fehlen, bleiben die betreffenden Gates und Zusagen begrenzt.
Parameteränderungen benötigen weiterhin einen Ablationsvergleich; diese
Qualitätsregel erzeugt ohne Parameteränderung keine zusätzliche Aufgabe.

| Thema | Was fehlt oder den Start begrenzt |
|---|---|
| M7 und Kalibrierung | Genügend abgerechnete echte Advice, bestandene Brier-/Reliability-Gates und Beobachtung über Betriebszeit; technische PIT-Kalibrierung allein reicht nicht. A21-B5.1 (0.68.0) bindet die Freigabe an Vertragskohorten — strenge Kohorten starten die Statistik neu (bis n ≥ 100 je Kohorte vergehen real Wochen/Monate); das ist der eingegangene Trade-off gegen unsauberes Pooling fremder Historie |
| Modellgüte | Vergleich auf echtem Bestand je Station/Horizont, einschließlich alternativer Kerne; keine neue Abnahme durch diese Dokuänderung |
| Modellgüte — Phase 2 Niveau-Drift (0.87.0) | Die horizontabhängige Niveau-Drift-Streuung (`level_drift_sigma`, `[0,4; 2,5] ct/L`, ab +1 h wirksam, ab +6 h auf `σ̂_ΔL` gesättigt, Median 0) ist synthetisch abgenommen: `q50_raw` bitgleich (der veröffentlichte `q50` kann durch die 12-Uhr-Projektion um bis zu ~0,6 ct/L, Median ~0,1, wandern), +6-h-Hülle messbar breiter, Legacy und Altartefakte bitgleich. Der vorgelegte 28-Tage-Befund (Frankfurt/E10, 02.–29.11.2026) ist der **Anlass**, nicht der Nachweis der Korrektur: Der erneute Lauf von `data-tools/ab_backtest.py --holdout-days 28` auf `/tmp/clean_e10.csv.gz` mit allen Kriterien auf „ja“ (Signed Bias & MAE, PICP95 ±1,00 pp, Ereignis-Brier) braucht den NAS-Export und steht aus. Bis dahin ist +6 h PICP95 eine Erwartung aus der Mechanik, keine Messung |
| Phase 0 Niveaufehler-Diagnose | `data-tools/diagnose_level_gap.py` (0.83.0) zerlegt den veröffentlichten Median in vier Stufen (Profil → Punkt nach AR(2)/Drift/Lücke → roher Bootstrap-Median → `q50`) und bewertet sie point-in-time gegen beobachtete Preise ([ANALYSE](../referenz/ANALYSE.md#niveaufehler-in-vier-stufen-phase-0-seit-0830)). Technisch abgenommen (Stufe 4 bitgleich `q50`, keine Prognosezahl verändert), aber **nur gegen synthetische Reihen gefahren** — im Sandkasten fehlt der Influx-Export. Offen: ein Lauf über ≥ 14 Tage echten Bestand je Station (`--days 14`, Ursprünge 08:30/12:30/15:30, optional `--calibration-days 21`); erst dessen Bias-Tabelle sagt, **welche** Stufe den Niveaufehler trägt. Bis dahin gibt es keinen Befund, nur das Messwerkzeug |
| A21-B5.4 Replay-Evidenz | Der Replay-Job (0.81.0) ist technisch abgenommen (Tests: Ablage, Idempotenz, gemeinsame Zählung, Stufen), aber **noch nicht gegen echte InfluxDB-Historie gefahren** — im Sandkasten fehlt der Zugang. Erwartung: ~150–240 abgerechnete Tage je Kohorte; tatsächliches `n`, Verteilung der Aktionen und `decline_reason`s stehen erst nach dem Betriebslauf fest. Trockenlauf im Sandkasten (Ersatzdaten, 10 Tage): 10/10 Folds ohne Fehler, aber `no_advice` an jedem Tag mit `decline_reasons = {quality_gate: 10}` — der Rolling-PICP des Ersatzbestands liegt außerhalb der Toleranz, die Tabelle schweigt also zu Recht. Ohne InfluxDB: 9 Tage, 9 `fold_error` (`Keine Daten für e10 …`), 0 Evidenz. Ein Lauf gegen Ersatzdaten ist Regression, kein Betriebsnachweis |
| Freigabe-Deadlock (0.92.0) | Alle Ursachen sind an **synthetischen** Reihen reproduziert und behoben. Am echten Bestand offen: (1) Backfill-Lauf (B54); (2) ob die 38 „Preis veraltet“-Fälle an der alten Frischegrenze lagen; (3) ob die Spätabend-Überschätzung vom 20./21.12. ein Niveaubruch war; (4) ob `pit_24h` auf Echtdaten angenommen wird. Synthetisch nahm die Abnahme eine Kurve bei 2 ct Bias in 33 % und bei „zu breit plus 3 ct“ in 10 % der Fenster an; angenommene Kurven halbierten den Fehler, ihr PICP95 lag mit 86–92 % unter dem Soll. Seit 0.92.1 verlangt die Abnahme mindestens 90 % auf den Prüftagen; auf neuen Tagen kann eine Kurve trotzdem darunter liegen. Grund ist die Stichprobe: Die Kurve lernt aus 14 Tagen, und selbst ein fehlerfreies Modell erreicht so nur 92 % (60 zufällige Tage: 94,5 %). Ein Refit auf allen 21 Tagen oder ein längeres Fenster brachte keinen Gewinn. Der CRPS-Nachweis gelingt in 99 % der Fenster; abgelehnt wird wegen PICP oder innerer Quantile auf sieben Prüftagen. Die Schranken bleiben, weil ein zu enges Band zu sichere Wahrscheinlichkeiten erzeugt |
| Steuerkanten | Seit 0.92.1 endet `price_step`, wenn der gemessene Schritt drei volle Tage steht, spätestens 15 Tage nach der Kante. Alle Zahlen dazu sind **synthetisch**. Offen: (1) Bei langsamer Weitergabe kann der Schritt zu früh als stabil gelten; über 14 oder 21 Tage blieb am Ende im Mittel ein Niveaufehler von 1,7 bis 1,8 ct. (2) Kommt eine Steuer gar nicht an, sperrt `price_step` trotzdem die vollen 15 Tage. (3) Wird eine Kante auf `in_force` gesetzt (A14), beginnt die Kohorte dort bei null und der Replay überspringt die Tage davor. Mit `announced` passiert das nicht. (4) Die Kante am 01.01.2027 ist die erste, die im Betrieb so behandelt wird. (5) Belege aus der Sperrzeit zählen im Gate mit, obwohl dort nie freigegeben wird; das macht die Freigabe eher strenger. (6) Die Rolling-PICP zählt die Tage um die Kante sieben Tage lang mit, `quality_gate` kann deshalb länger sperren als `price_step` (Simulation +17 ct: bis zum 08.01.2027). (7) Steigt der Preis zunächst zu weit (130 % für vier Tage), misst der Fit den Schritt 5 ct zu hoch und behält ihn, bis die Kante das Trainingsfenster verlässt. (8) Folgt eine zweite Kante nach wenigen Tagen, sind die Tage dazwischen zu kurz für eine Messung: Es bleibt bei Sperre und Hinweis der ersten Kante. Im Kalender liegen die Termine mindestens 61 Tage auseinander |
| Modellalter am Abend | Das Modell läuft einmal am Tag, P wird gegen den aktuellen Preis gebildet. Synthetisch (30 Tage, Modell von 08:00) lag P um 17:00 Uhr 16 ± 12 und um 20:00 Uhr 29 ± 16 Punkte über der Trefferquote; mit frischem Modell waren es −10 ± 9 und 8 ± 15. Das passt zur Spätabend-Überschätzung vom 20./21.12., ist am echten Bestand aber nicht gemessen. Trifft es zu, bleibt das Gate zu Recht zu. Aufgabe: [B55](TODO.md#b55-modellalter-am-abend) |
| Stations-Bias im E10-Replay (0.92.3) | Der NAS-Referenzlauf zu PR #344 zeigte im oberen gespeicherten Wait-Bin P(wait) = 0,950 gegen y = 0,500 (44 von 264 Fällen, Brier 0,444) — auf **drei** Stationen und 40 paarigen Fällen, die als Diagnose dienen, nicht als Stichprobe. Seit 0.92.3 zerlegt `data-tools/replay_station_probability.py` dieselben Fälle in Punkt-in-Zeit-Parität (Anker, Fenster, `y` aus Rohbestand **und** Engine-Raster) und gepaarte Ablationen (Niveau-Anker, Offsets, Residuenblöcke, adaptive Drift, Drift-Untergrenze, Punktpfad) mit gleichem Seed und gleicher Ziehung. **Offen:** der instrumentierte NAS-Lauf (der Bericht von PR #344 kennt die Ablationen noch nicht), die Zuordnung jeder Paritätsabweichung zu einer Ursache und ein **vor** der Parameterwahl festgelegter Holdout aus späteren Fenstern und weiteren Stationen. `raw_eur = 0` bei aktivem Floor 0,004 EUR ist ein Prüfhinweis, kein Ursachenbeweis. Bis dahin gilt der Bias als **nicht** behoben; kein pauschales Abschalten der Drift, keine globale Absenkung von P(wait), kein Stations-Sonderfall. **Stand 0.92.4 (gemessen, synthetischer Steuerschritt):** Die Ablation trennt den Baustein — `no_level_offsets` senkt den Brier von 0,0313 auf 0,0001, während Residuenblöcke, adaptive Drift und Drift-Untergrenze nichts ändern (0,0311/0,0313). Der Niveau-Bruch steckt also doppelt: im gemessenen Anker (Punktpfad, richtig) und in den gezogenen Tagesoffsets (Verteilung, falsch). Mit bestätigter Kante (`status: "in_force"`) statt „angekündigt" gehen `wait`-Bias −6,64 → +0,36 pp und Brier 0,0313 → 0,0011. Die Angleichung selbst bleibt Vertragssache (A14). **Stand 0.92.5:** Der Baustein-Fix ist ausgeliefert und synthetisch gemessen (Rampen-Angleichung nur an deklarierten Kanten; `all`-Brier 0,1826 → 0,1278, bestätigte Kante bitgleich, A11 an Kanten 1,15 statt 1,05) — der instrumentierte NAS-Lauf als Betriebsnachweis bleibt offen. Aufgabe: [B56](TODO.md#b56-stations-bias-im-e10-replay-isolieren) |
| Grauzone | Die Schattenwertung (0.92.1) ist nur an konstruierten Fällen geprüft; in 30 synthetischen Replay-Tagen kam die Grauzone nicht vor. Ob 40–60 % im Betrieb stimmen, zeigt erst `gray_zone_shadow` |
| A21-B5.4 Früh-Kalibrierung | Die vorläufige Stufe kalibriert die **Ereigniswahrscheinlichkeit** der Entscheidung (Split-Conformal, PICP ≥ 90 %, zeitgetrennt; seit 0.92.0 über die Isotonic-Kurve oder die ausgespielte P selbst, `accepted_by`). Sie ersetzt die PIT-Kurve der Pfade nicht: Die volle Stufe verlangt weiter `n ≥ 100` und ein Intervall komplett unter beiden Referenzen. Die Conformal-Weitung weitet die Vorhersagemenge, nicht die Entscheidungsschwelle — der Schwellenregler (M7) bleibt unverändert. Die Isotonic-Kurve wird **nicht** auf die ausgespielte `p_correct` angewendet: Das Gate misst die Verteilungs-P, und eine vorher kalibrierte P würde die Messung zirkulär machen. Die Kurve begründet die vorläufige Stufe, sie verändert die Zahl nicht |
| A21-B5.3 Replay-Freigabe | Der Walk-forward-/Replay-Harness misst Produktionsketten-Ausgänge gegen vorab festgelegte Margen; der Ersatzbestand (Rolle synthetic) ist Regression, **kein** Abnahmebeweis. Offen: einmaliger Freigabelauf mit äußerem, zeitlich unangetastetem Abnahmeset (Rolle acceptance) — bis dahin sind alle Replay-Zahlen Entwicklungsstand |
| A21-B5.4 NAS/Pi-Betriebsabnahme | **Blocker: fehlender Zugang ist ein Blocker, kein erfolgreicher Test.** Messrezept/Tooling liegen vor (`docs/betrieb/BETRIEBSABNAHME.md`, `data-tools/ops_acceptance.py`); gemessen ist nichts — weder p95 ≤ 300 ms LAN noch Pollkadenz noch RPO/RTO. Der Audit-Befund Overview p95 2,00 s bleibt die einzige bekannte Messung |
| A21-B5.2 Missingness | Die Ablation ist reproduzierbar, aber synthetisch (Einzelrealisierung, PICP unter Nominal); seit 0.70.0 fährt sie echte Lückenmuster (`--gap-pattern-from`, `real_gaps`) und mehrere Seeds, und die Publikation trägt `data_quality`. Kein Policy-Wechsel ohne robusten Nachweis über echte Lückenmuster — Default bleibt zero_fill |
| Stadtauswahl Frankfurt + Gütersloh (0.91.1) | `/api/v1/health` nennt `city_options` (NAS aus `polling.json`, RP2 zusätzlich aus dem Polling-Set), und die GUI liest sie vor `cities` und den Stationszeilen. Belegt sind Unit-/API-Tests und ein lokaler HTTP-Lauf; **offen** bleiben der Feldnachweis nach `nas-up` (`curl …/health | jq .city_options`, „Alle Städte“ = 20 Stationen, je Stadt 10) sowie die Pi-Prüfung mit zwei Sets — Softwaretests sind kein Betriebsnachweis. |
| A21-B4 Betriebsabnahme | DST-/Restfenster-/Mengen-/Nutzenverträge sind synthetisch regressionsgeprüft. Eine Hardware-/NAS-Feldabnahme, reale Draw-Abdeckung und ein belastbarer Live-Nettonutzen bleiben separat offen; der Code-Fix ist kein Betriebsnachweis. |
| B0-Referenz | PICP/MASE je Station und Brier global nach P-Quelle; ein stationsweiser Brier ist bei geringer Advice-Zahl nicht belastbar |
| ACI | Mindestens vier Wochen Live-Betrieb und belastbare Scores vor einer Aktivierungsentscheidung |
| `w(h)` | Mindestens acht Füllungen für eine belastbare persönliche Rückkopplung |
| Winter/Regime | Erster Regel-Winter separat prüfen; Simulationen nicht als Live-Messung verbuchen |
| Ledger-Persistenz | Überschreiben beschädigter Stores ist seit 0.60.0 fail-closed (NP1/S3); Archivzeilen gehören seit 0.63.0 zur Jahres-/Allzeitbilanz und zur M7-Grundgesamtheit (NP5/F3); die serverseitige Speichertechnik bleibt gesondert zu entscheiden (die Browser-Queue ist seit 0.60.0 eine Outbox in IndexedDB) |
| NAS-/Pi-Betrieb | Zielhardware-Latenzen, Speicher-/Threadbudgets, Watchdog, Stromausfall und tatsächlicher Cache-Mount nicht neu abgenommen; seit 0.68.0 mit fester Messlatte und Messrezept vorbereitet (siehe A21-B5.4 oben), Feldabnahme weiter offen |
| Backup/Restore | Runtime-Backups sind seit 0.66.0 validiert veröffentlicht (Erfolgsmanifest) und der Restore per `ops/nas/restore.sh` + Verifizierer gegen die Quelle nachgewiesen (A21-B3.2); offen bleiben die datenbankkonsistente Influx-Sicherung, ein Restore-Nachweis mit Produktionsdaten im Feld und die RPO/RTO-Stopuhr (A21-B5.4) |
| NAS-Kampagnenquote | 6/2/2 nur offline; Bedarf am realen Mehrstadtbetrieb messen, nicht als NAS-Funktion behaupten |

Die Juli-Generalprobe **A16 ist gemessen**: Frankfurt, E10 und Diesel,
Ergebnisse und Grenzen im [Regime-Plan](REGIME.md#messstand).
Das schließt weder die Regime-Implementierung noch deren Backtest-Abnahme ab.

## Bewusste Grenzen

**Eine Oberfläche (0.78.0):** Der M3-Prototyp (`/?konzept=1`,
`web/src/concept/`, `sample/good gui`) ist mit der UI-Konsolidierung entfernt.
Die übernommenen Leitplanken sind in `web/src/styles.css` und
`web/src/components/ui/` umgesetzt, der ausführbare Stand ist die Live-App
unter `/` mit den Bereichen aus
[UI](../produkt/UI.md). Eine zweite, parallel gepflegte Konzept-Ansicht kehrt
nicht zurück.

| Thema | Entscheidung |
|---|---|
| Öffentlicher Betrieb, Benutzerverwaltung, Mehrsprachigkeit | Nicht im Produktumfang; eigener deutschsprachiger Haushalt im LAN |
| Preis-Ticker | Kein zusätzlicher Kursalarm; vorhandene System- und Empfehlungsfenster-Meldungen bleiben |
| Markenrabatte, E5/E10-Verbrauchsfaktor | Ohne echte Fahrzeug-/Rabattdaten kein verlässlicher Ranking-Eingriff |
| Freie Standortsuche | Kuratiertes Polling-Set statt zusätzlicher API-Requests ohne Kontingentmodell |
| Tankrabatt und andere Preisniveau-Sprünge | Die Engine rechnet nicht mit dem angekündigten Betrag, sondern misst den Schritt nach zwei vollen Tagen ([Regime-Plan](REGIME.md)). Seit 0.72.1 warnt `regime_notice` in der Übersicht und unterdrückt den Abstand „günstiger als jetzt“ über einen bevorstehenden Stichtag; Gates und Kohorten ändert das nicht (A14 bleibt menschliche Bestätigung) |
| Top-3-Trefferquote | Keine Kennzahl über nicht veröffentlichte Kandidatenfenster |
| OpenAPI | Markdown-API bleibt der Vertrag; Generator erst bei weiterem API-Verbraucher neu bewerten |
| Ensemble-Gewichte | Horizontgewichte nicht geschätzt; das optionale Ensemble erhält keine unbelegte zweite Mischung |
| M7-Kohorte und Niveau-Drift (0.87.0) | Die Drift-Unsicherheit verändert die Verteilung, aber **nicht** `model_contract_id`: die Vertrags-ID trägt `kind`, `day_pair`, `shared`, `bootstrap` und `level_anchor`, nicht die Drift-Streuung. Eine vor 0.87.0 gemessene M7-/PIT-Evidenz liegt damit formal in derselben Kohorte wie ein Lauf mit breiteren +6-h-Bändern. Bewusst so belassen, weil eine Erweiterung der ID alle veröffentlichten Kohorten umbenennt und bestehende Evidenz schließt; die Gate-Evidenz muss nach dem Rollout ohnehin neu gemessen werden. Ein Nachtrag (`+level_drift=on|off`) bleibt offen und braucht eigene Abnahme |
| Ledger-Fallback | Laplace `(hits + 5)/(n + 10)` entspricht dem Beta(5,5)-Mittelwert; kein unbegründeter Schätzerwechsel |
| Live-only-Handover | 90 Tage bleiben; die Regel ist kein M7-Zeitgeber und wird nicht zur künstlichen Gate-Beschleunigung verkürzt |
| Stationslebenszyklus | Ranking darf tote Stationen ausblenden; Polling-Tausch bleibt bestätigt |
| Archivierte Stichtagsberichte | Die datierten Berichte unter `docs/archiv/` (`BEFUND-…`, `ANALYSE-…`, `GUTACHTEN-…`, `PRUEFSTAND-…`, `TIEFENANALYSE-…`, `UMSETZUNG-…`, `GUI-UX-BEFUND`, `RP2-…`) sowie `planung/UI-NEUGESTALTUNG-2026-09-26.md` und `sample/good statistic gui` liegen in **keinem** Commit dieses Repositories. Ihre Verweise sind am 27.09.2026 entfernt (D1 in [TODO](TODO.md)): Ein Prüfbericht lässt sich nicht rekonstruieren, und ein nachträglich geschriebener wäre erfundene Evidenz (§1). Das Archiv-Verzeichnis führt ihre Titel als Text, nicht als Verweis |
| UX-Neuentwurf, Batches 1–3 (0.73.0–0.75.0) | Historische Abnahme: **Jetzt** und **Woche** (§3/§4), Labor in drei Blöcken (§5), Stationen/Ich verdichtet (§6/§7), Rohdaten als Betreiber-Sicht in „System“ und kompakte globale Kopfzeile (C13/§13). Die gestrichenen Annahmen, Raster und Feedback-Elemente bleiben gestrichen. Für diese Batches blieb der Serververtrag unverändert; Release 0.76.0 ergänzt separat Alternativenlimit und Frischefelder und migriert die Navigation auf Übersicht/Stationen + Mehr. C13 bleibt abgenommen: bei 320 × 720 endet die Antwort-Überschrift im ersten Viewport; unter 1280 px liegen Profil und Aktionen im Kopfzeilen-Blatt |
| Modellstand-Historie (0.90.0) | **History ist Provenienz, keine Modellgüte/Freigabe.** `model_id`/`model_version`/`trained_at` machen jeden Fit und jede veröffentlichte Prognose nachvollziehbar und tragen den Alt/Neu/Ist-Vergleich im Labor (`data/runtime/model-history.sqlite3`, Append-only); sie ändern weder `contract_id` noch Gate, Kalibrierung, Kohortenbildung oder Entscheidungslogik — ein neuer Fit ist keine neue Freigabe. Offen: die DB wächst unbegrenzt (eine Zeile je Station/Kraftstoff/Generation); Löschen ist bewusst nicht vorgesehen, Größe ausweisen und externe Archivierung planen bleibt Betriebsaufgabe |
| M7-Archiv je Gate-Schnitt | **Nicht umgesetzt, mit 0.82.0 entfernt.** `app/m7_release.py` (0.70.0) konnte Einträge bauen, anhängen und lesen, hatte aber keinen Produktions-Aufrufer — nur zwei Tests. Entscheidung des Maintainers am 30.11.2026 ([Legacy-Audit](LEGACY-AUDIT-REPORT.md)): entfernen, nicht verdrahten. Die Freigabe-Sperre selbst (`decision_ready=false` unter n < 100 je Kohorte) ist unberührt; Beleg der Gate-Schnitte ist der Advice-Ledger unter `runtime/feedback/`. ENGINE, TODO und diese Datei sagen das jetzt offen; der Changelog-Eintrag 0.70.0 bleibt als Historie |
| Stabilitätsabschlag (P3) | **Berechnung nie in den Live-Pfad verdrahtet, mit 0.82.0 entfernt.** `LiveData.stations()` liefert kein `stability`; `decide` reicht `cand.get("stability")` (immer leer) an `stability_discount_eur` — der Abschlag war in Produktion stets 0. Die Berechnungsfunktionen (`price_stability`, `effective_price`, `closed_night_outlier_mask`) sind entfernt. Im Vertrag bleiben `stability` (derzeit `null`), `risk_discount_eur` (0,0) und `effective_net_eur` (= `net_eur`), siehe [API](../referenz/API.md#decide-b4-primär); der Schließzeit-Puffer (`closing_buffer_status`) ist unverändert aktiv. Hinweis für eine spätere Verdrahtung: `effective_net_eur` zieht den €/L-Abschlag direkt vom €-Nettobetrag ab, nicht mal Liter — vor einer Befüllung von `stability` zu klären |
| Worker: Segment-Verlust bei hartem Abbruch (0.95.0) | Der Client rechnet im Temp-Ordner und importiert erst am Segment-Ende (Pause-Checkpoint oder Laufende). Harte Beendigung (Kill, Stromausfall) verliert die Rechnung **seit dem letzten Import**; sie wird beim Fortsetzen wiederholt, Evidenz dedupliziert der NAS per Zeilen-ID. Teilimporte/Outbox sind Ausbau (B57), bewusst nicht gebaut |
| Worker: HTTP im LAN (0.95.0) | Token-Verkehr und Selbst-Aktualisierung laufen über HTTP zum NAS im Heimnetz; Prüfsumme und Download-URL kommen aus derselben Antwort. TLS/Reverse-Proxy ist Betreibersache, solange der NAS nur im LAN/VPN hängt; bei externer Erreichbarkeit nachrüsten (B57) |
| Worker-CI: Lieferkette (0.95.0) | `.github/workflows/worker.yml` baut die Release-Binaries (Linux fest auf ubuntu-22.04/glibc 2.35, Build-Job nur lesend, Release-Upload per `gh` im eigenen Job, `--selftest`-Smoke mit Hash-Vergleich). Offen bleibt nur das Pinnen der Actions per SHA (B57) |
| Worker: Linux/glibc + SmartScreen (0.95.0) | Das Linux-Binary braucht glibc ≥ 2.35 (Ubuntu 22.04/Debian 12+) — auf älteren Systemen startet es nicht; die Windows-.exe ist unsigniert (SmartScreen fragt einmalig). Beides ist in [WORKER.md](../betrieb/WORKER.md) dokumentiert (inkl. Fehlerhilfe); ein signiertes/älteres Binary bleibt Ausbau, solange der Nutzerkreis der eigene Haushalt ist |
| ~~M3-Kartenflächen der Entscheidung~~ | **Erledigt 27.09.2026 (GUI v2):** Die Entscheidungskarte trägt `CARD_TONE` auf M3-Basis (`m3-now`/`m3-relaxed`/`m3-wait`/`m3-neutral` in styles.css), Buttons/Chips sind M3-Pills, die Shell (Kopf, Navigation) folgt der M3-Vorlage. Die Vorlage selbst ist mit 0.78.0 entfernt; die Token bleiben in `styles.css` |

## Verworfene Performance-Kandidaten (Paket B, 0.90.0)

Der Plan erlaubte für die PAVA-Beschleunigung (B2) **genau einen** der drei
Kandidaten — und verwarf den Schritt, wenn die Messschwelle von 1,3× nicht
erreicht wurde (ausdrücklich: nicht heimlich kombinieren). Erreicht wurde
sie nicht; der PAVA-Zweig (`_isotonic_decreasing_rows`) in `engine/models.py`
liegt unverändert auf dem Basis-Zustand. Die Datei selbst ist es nicht: B3
(Peak-RAM) ändert `predict()` derselben Datei — gemeint ist der PAVA-Pfad,
nicht die Datei.

Kontrolliert gemessen (gemischt-reihenfolgige, interleaved A/B-Messung im
selben Prozess, aufgewärmt, 15 Wiederholungen je Variante,
`default_rng(7)`, `(2000, 169)`, Vergleich gegen die alte Implementierung
aus dem Basis-Commit, alle Varianten bitgleich zur Referenz):

| Kandidat | Idee | Median | Speedup |
|---|---|---|---|
| Referenz (Basis) | — | 54,75 ms | 1,00× |
| K1 | `counts`/`top` als `int32` | 61,04 ms | **0,90×** (langsamer) |
| K2 | gebatchte Expansion statt je Zeile `np.repeat` + Fancy-Zuweisung | 53,25 ms | **1,03×** |
| K3 | flache Indizes (`base + pos`) in der Merge-Kernschleife | 47,50 ms | **1,15×** |

Messfalle (dokumentiert, damit sie nicht erneut überrascht): naive
Reihenfolge-Messungen (Variante für Variante, erst die alte Funktion)
lieferten Schein-Speedups von 1,36–1,41× — die CPU-taktramppe am
Prozessbeginn traf die zuerst gemessene Variante. Erst die verteilte
interleaved-Messung zeigte die echten Werte; maßgeblich sind die obigen.
Die Kombination K2+K3 (in der verfälschten Messung 1,38×) war durch den
Plan untersagt und wurde nicht umgesetzt.

Der Profiling-Befund dazu: Der Merge-Kern (≈ 47 ms) dominiert die alte
PAVA-Funktion (≈ 55 ms); die Expansions-Schleife kostet nur ≈ 4,3 ms —
K2 konnte die Schwelle rechnerisch nie erreichen. Offen bleibt die
Schwelle als Messstand: `bench_model_runtime.py --mode pava` weiterhin bei
≈ 53 ms (Baseline `daf6fa8b…`). Ein späterer Anlauf muss die
1,3×-Messung zuerst im interleaved-Verfahren bestätigen, bevor Code
eingesetzt wird.

Betriebsentscheidungen (flüchtiger Cache, Speicher, Backup), zurückgestellte
UI-/Laufzeitoptimierungen und Modellfreigabe sind in den
[ADRs](../adr/README.md) begründet. Sie sind keine offenen TODO-Zeilen.

## Belege und Zuständigkeiten

- [Konzept](../produkt/KONZEPT.md): gültige Produktregeln.
- [TODO](TODO.md): nur offene Aufgaben und deren Abnahme.
- [Release-Historie](../releases/CHANGELOG.md): abgeschlossene Änderungen.
- [Archiv](../archiv/README.md): Messprotokolle und stichtagsbezogene Prüfungen.

Historische Laufzeitwerte sind keine heutigen Leistungszusagen. Messrezepte
und Betriebswerte gehören in [Betrieb](../betrieb/BETRIEB.md) bzw.
[Qualität](../entwicklung/QUALITAET.md), nicht in eine zweite Erledigt-Chronik.
