# Notwendige nächste Schritte

> Stand: 01.01.2027 · App-Version 0.96.0

## Inhaltsverzeichnis

- [A14: Rechts- und Terminbasis klären](#a14-rechts--und-terminbasis-klären)
- [N1: NAS/Pi-Integrationsfehler beheben](#n1-naspi-integrationsfehler-beheben)
- [B54: Replay-Evidenz im Betrieb erzeugen](#b54-replay-evidenz-im-betrieb-erzeugen)
- [B57: Worker-Ausbau nach Review-Härtung](#b57-worker-ausbau-nach-review-härtung)
- [B55: Modellalter am Abend](#b55-modellalter-am-abend)
- [B56: Stations-Bias im E10-Replay isolieren](#b56-stations-bias-im-e10-replay-isolieren)
- [D2: GUI von der als veraltet markierten Stationsroute trennen](#d2-gui-von-der-als-veraltet-markierten-stationsroute-trennen)

**Statusmodell:** Drei Zustände, keine vierte Liste. **Offen** sind A14 und
NP2 unten — die einzigen P0-Aufträge dieser Datei. **Zustandsgesperrt** ist
`decision_ready=false`, seit 0.70.0 dokumentierter Produkt-Blocker, kein
TODO-Punkt: Der Preisvergleich trägt „Jetzt“, die Sperrung ist in
`/v1/health` → `decision_availability` messbar. Seit 0.96.0 nennt die
Übersicht dafür drei getrennte Antworten (Marktvergleich, Umweg nur mit zwei
frischen Preisen, Warte-These pausiert mit einem Grund) statt einer Lücke —
die Sperre bleibt eine Sperre, nur keine leere Fläche mehr. Ein M7-Archiv je Schnitt
wurde nie umgesetzt — das Modul dafür ist mit 0.82.0 entfernt
([Engine](../referenz/ENGINE.md#entscheidungsfreigabe-als-produkt-blocker-a5m7-seit-0700)).
**Abgeschlossen** sind die Audit-Arbeit A70 aus
dem Prüfbericht — Vertragsmatrix, Abnahme-Manifest, Lücken-Ablation,
Verfügbarkeitsmessung — mit
[Release 0.70.0](../releases/CHANGELOG.md#0700--2026-09-24) sowie **D1**
(Archiv-Verweise ohne Datei) am 27.09.2026: Die zwei genannten Berichte
liegen in keinem Commit und bleiben es. `docs/archiv/README.md` führt die
Titel als Text, die Prüfregel in `tests/test_ledger_drift.py` scannt das
Archiv-Verzeichnis statt eine Namensliste zu führen, und die
Herkunftshinweise in `tests/test_b0_invariance.py` sowie
`tests/test_regime_check.py` nennen die Invariante ohne Datumsbeleg. Kein
Dokument verweist noch auf eine Datei, die es nicht gibt — seit 0.82.0 auch
kein Code-Kommentar und keine Fehlermeldung mehr (26 Zitate, siehe
[Legacy-Audit](LEGACY-AUDIT-REPORT.md)).
Betriebsnachweise, die nur Zeit oder Feldmessung brauchen, stehen in
[LUECKEN.md](LUECKEN.md#ausstehender-betriebsnachweis), nicht hier.

### A14: Rechts- und Terminbasis klären

**P0 · vor weiteren Regime-Eingriffen.**

- [ ] Rabatt-/Deckel-Termine und Geltungsbereich aus dem
  [Regime-Plan](REGIME.md#annahmen-und-grenzen) anhand einer belastbaren
  amtlichen Quelle prüfen. Insbesondere klären, ob ein steuerbedingter
  Preisanstieg um 00:00 Uhr von der 12-Uhr-Regel ausgenommen ist.
- [ ] Quelle und Ergebnis in `REGIME.md` festhalten und die im Betrieb
  verwendeten `TANKAPP_REGIMES` mit dem bestätigten Stand abgleichen.
- [ ] Rabatt vom 01.10.2026: Eintrag steht seit 26.12.2026 auf `in_force`
  (Betreiberbestätigung; Bundestag/Bundesrat laut Presse vom 25.09.2026
  beschlossen) — `regime_ref` folgt der Kante, die Angleichung trägt
  `proof=status` und misst den Betrag aus den Preisen. Offen bleibt der
  amtliche Beleg im Repo (erster Punkt oben) und die Prüfung, ob die
  Stationspreise den Schritt wie angekündigt zeigen (`regime_check.py`);
  das Rabattende zum 01.01.2027 bleibt `announced`.

**Abnahme:** Bestätigte Regeln sind von bloßen Szenarien getrennt; ungeklärte
Termine werden nicht als geltendes Recht oder feste Entwicklungsfrist
behandelt. Erst danach lässt sich der notwendige Regime-Code verbindlich
beauftragen.

### N1: NAS/Pi-Integrationsfehler beheben

**P0/P1/P2 · Priorität je bestätigter Vertragsverletzung wie unten benannt.**

Grundlage ist der NAS-/Pi-Befund vom 20.09.2026.
Die folgenden Punkte betreffen nachgewiesene Vertragsverletzungen, keine
neuen Features. NP1 ist umgesetzt (Release 0.60.0), NP5 mit 0.63.0, NP6 mit 0.63.1; NP2 ist noch offen. Alternative
Architekturen, neue Schreibauthentisierung, Hardwarebudgets und optionale
Pi-Inferenz sind damit nicht automatisch beauftragt.

NP1 (Belegpersistenz, Ledger-Integrität, Publikationskonsistenz — I1, S3, A1,
S4) ist mit [Release 0.60.0](../releases/CHANGELOG.md#0600--2026-09-20)
umgesetzt; NP5 (Nachreichen, Upload-Identität, Langzeitbilanz — I5, I3, F3)
mit [Release 0.63.0](../releases/CHANGELOG.md#0630--2026-09-21); NP6 (Feiertagseffekt
im Profilkern — M4) mit [Release 0.63.1](../releases/CHANGELOG.md#0631--2026-09-21). Die
Gegenproben des Befunds laufen als dauerhafte Regressionstests.

#### NP2 — P0: Bestehenden Leseschutz und Worker-Cache durchsetzen

- [ ] `TANKAPP_READ_TOKEN` im Compose-Pfad durchreichen, Authorization über
  den Pi erhalten und persönliche Inhalte in Aggregat-/Idempotenzantworten
  demselben Schutz unterstellen (S1). **Abnahme:** Negative Tests für
  `/stats/summary`, persönliche `/decide`-Felder und `POST /fills` mit
  bekannter ID; berechtigte Reads funktionieren direkt und über Pi.
- [ ] Den Read-Token auch für den Service-Worker-Pfad prüfen, nachdem der
  Worker seit 0.89.0 **keine** API-Antworten mehr cacht (nur die Shell;
  `/api/` geht immer ans Netz, `tankapp-api-v1` wird beim Activate gelöscht,
  Vertrag in `web/src/sw-contract.test.ts`). Offen ist damit nicht mehr der
  Cache-Ausschluss, sondern der Cold-Start ohne Token: Bei fehlender
  Berechtigung muss die Shell sichtbar bleiben und die App den
  Berechtigungsfehler zeigen. **Abnahme:** Browser-Lauf mit aktivem Worker —
  Erstabruf mit gültigem Token, dann Tokenentzug und Reload: keine
  persönlichen Daten aus dem Cache, sichtbarer Hinweis statt leerer Seite.
  Keine Abschaltung des Workers nur für diese Zusicherung.

### B54: Replay-Evidenz im Betrieb erzeugen

**P1 · einmalig, danach ist die vorläufige Stufe belegt oder begründet
abgelehnt.**

- [ ] Probelauf über 30 Tage auf dem NAS und `calibration_by_hour` lesen
  ([Anleitung](../referenz/REPLAY.md#probelauf-vor-dem-langen-lauf-seit-0921)).
  Abnahmekriterium: Der nächste Schritt ist nach der Tabelle dort gewählt
  (bis 10 Punkte Abweichung starten, bis 20 nachmessen, darüber zuerst B55).
- [ ] Auf dem NAS `POST /api/lab/replay` mit `{"from_date": "2026-07-01"}`
  auslösen (oder `data-tools/run_replay.py --backfill --first-day 2026-07-01`,
  ab 0.92.0). Der Lauf ist nach dem Update auf 0.92.1 **erneut** nötig, weil
  der Entscheidungsvertrag eine neue Kohorte beginnt. Abnahmekriterium:
  `GET /api/v1/jobs` → `jobs.replay.state` endet in `success`, und
  `stats/summary` meldet `gate_n_replay > 0` sowie `gate_n_live +
  gate_n_replay = gate_n`.
- [ ] Braucht der lange Lauf den NAS tagsüber: mit „Pause“ (0.93.0) am
  Tages-Checkpoint anhalten und später „Fortsetzen“
  ([API](../referenz/API.md#pause-und-fortsetzen-a21-b55-seit-0930)).
  Abnahmekriterium: `cursor` vor und nach der Pause nachvollziehbar, keine
  doppelte Ledger-Zeile (`evidence_skipped` zählt nur echte Duplikate).
- [ ] Laufbericht festhalten: `skip_reasons` (Tage ohne Tabellenaktion mit
  `decline_reason`) und `actions` (wait/refuel_now/refuel_elsewhere).
  Abnahmekriterium: Für jeden übersprungenen Tag steht ein Grund; kein Tag
  „verschwindet“.
- [ ] Stufe prüfen: `gate_stage` ist `calibrated_early` (mit
  `early_calibration.status = accepted_early`, `picp ≥ 0.90`) **oder**
  `raw` mit `early_calibration.status = rejected_validation` und
  nachvollziehbarem Grund. Abnahmekriterium: Beide Ausgänge sind zulässig —
  ein stilles „Aktiv“ ohne Artefakt ist es nicht.
- [ ] Ergebnis in `docs/planung/LUECKEN.md` (Zeile „A21-B5.4
  Replay-Evidenz“) durch die gemessenen Zahlen ersetzen.

**Abnahme:** `jobs.replay.state = success`, `gate_n = gate_n_live +
gate_n_replay > 0`, für jeden übersprungenen Tag ein `skip_reason`-Eintrag, und
`gate_stage` entweder `calibrated_early` mit `early_calibration.status =
accepted_early` und `picp ≥ 0.90` oder `raw` mit dokumentiertem
Ablehnungsgrund.

### B57: Worker-Ausbau nach Review-Härtung

**P2 · bewusste Reste aus dem Review von PR #350 (0.95.0).** Die dreizehn
Blocker sind umgesetzt (siehe CHANGELOG 0.95.0); offen bleiben Ausbau und
Betrieb:

- [ ] **CI-Lieferkette fertig härten**: `.github/workflows/worker.yml` hat
  schon getrennte Rechte (Build nur lesend, eigener Release-Job schreibend),
  lädt Release-Assets per `gh` statt Drittaktion hoch und fährt einen
  `--selftest`-Smoke im Binary (Engine-Hash gegen Repo-Stand geprüft).
  Offen bleibt nur das Pinnen der Actions per SHA statt Tag-Version.
  Abnahme: Workflow läuft grün, alle `uses:` mit vollem Commit-SHA.
- [ ] **Segment-Teilimporte / Outbox auf dem Client**: Der Worker importiert
  erst am Segment-Ende; ein hart beendeter Prozess verliert die Rechnung
  seit dem letzten Import. Optional: Tages-Teilimporte mit persistenter
  Outbox neben der Config. Abnahme: Kill -9/Test-Abbruch mitten im Segment
  verliert höchstens einen Tag statt des ganzen Segments.
- [ ] **HTTPS für den Worker-Pfad prüfen**: Fleet-Token und
  Selbst-Aktualisierung reisen über HTTP im LAN. Wenn der NAS je über
  Reverse-Proxy/VPN von außen erreichbar wird, TLS zur Pflicht machen oder
  Update-Manifest signieren. Abnahme: Entscheidung + Umsetzung dokumentiert
  in [WORKER.md](../betrieb/WORKER.md).
- [ ] **Betriebsnachweis Remote-Replay**: Ein echter Lauf über einen
  Windows-Worker (mit `.exe` aus dem Release) bis `success` fahren und in
  LUECKEN.md eintragen (Laufzeit, Zeilen, Fortschritts-Takt). Bis dahin ist
  der Remote-Pfad nur per Tests + CI-Smoke belegt.

**Abnahme:** CI-Workflow gehärtet und grün; ein echter Remote-Lauf (Windows
`.exe` aus dem Release) endet in `success` mit importierter Evidenz und ist
in LUECKEN.md nachgewiesen; die übrigen Punkte (Teilimporte/Outbox, HTTPS)
sind entschieden und dokumentiert — umgesetzt oder begründet verworfen.

### B55: Modellalter am Abend

**P1 · vor dem langen Backfill entscheiden.** Der Modell-Job läuft alle 24 h.
P vergleicht Pfade von diesem Lauf mit dem aktuellen Preis. Weicht der Tag vom
erwarteten Verlauf ab, ist P abends zu sicher (synthetisch 29 Punkte um
20:00 Uhr, siehe [LUECKEN](LUECKEN.md)).

- [ ] Am Probelauf aus B54 prüfen, ob der Fehler auch auf echten Preisen
  auftritt. Abnahmekriterium: `calibration_by_hour` je Uhrzeit mit n ≥ 25
  liegt vor und ist in `LUECKEN.md` festgehalten.
- [ ] Falls ja: einen der beiden Wege wählen, die Pfade vor P auf den aktuellen
  Preis beziehen oder den Modell-Job nachmittags erneut rechnen. Der erste Weg
  ändert den Entscheidungsvertrag und damit die Kohorte. Abnahmekriterium:
  Abstand um 17:00 und 20:00 Uhr höchstens 10 Punkte auf denselben Tagen.

**Abnahme:** Entscheidung mit Messwerten dokumentiert; erst danach startet der
lange Lauf aus B54.

### B56: Stations-Bias im E10-Replay isolieren

**P1 · Diagnose vor Fix.** Der NAS-Referenzlauf (PR #344) zeigte P(wait) = 0,95
im oberen gespeicherten Wait-Bin gegen y = 0,50 (44 von 264 Fällen). Seit
0.92.3 liegen Parität und gepaarte Ablationen je Fall vor
([REPLAY](../referenz/REPLAY.md#gespeicherte-stations-ereignisse-punkt-in-zeit-parität-und-gepaarte-ablationen)).
Die drei untersuchten Stationen sind Diagnose, kein Sonderfall.

- [ ] Referenz- und Ablationslauf auf demselben Export fahren
  (`STATION_REPLAY_VARIANTS=baseline,no_level_anchor,no_level_offsets,no_block_residuals,no_adaptive_drift,no_drift_floor,point_only`).
  Abnahmekriterium: `paired_n ≥ 40`, je Variante `delta_vs_baseline` und
  `drift_floor_active_n` im Bericht; `baseline_matches_stored_n` und
  `parity.reasons` sind vor jeder Deutung gelesen. Damit ist auch der
  unten synthetisch belegte Baustein-Fix (0.92.5) am NAS-Export zu
  bestätigen — bis dahin gilt der Bias im Betrieb als unbelegt.
- [ ] Parität ausweisen: Anteil Fälle, in denen P innerhalb 1e-4 liegt und `y`
  in Rohbestand **und** Engine-Raster übereinstimmt; jede Abweichung über
  `parity.reasons` einer Ursache zuordnen. Abnahmekriterium: Quote je Ursache
  genannt, keine unbenannte Restabweichung.
- [ ] Holdout **vor** der Parameterwahl festlegen: spätere Fenster, mehr
  Stationen, keine überlappenden Fenster auf beiden Seiten des Schnitts;
  Kriterien und tolerierte Verschlechterung je Aktion vorher notieren.
  Abnahmekriterium: Holdout-Definition steht im PR, bevor ein Fix läuft.
  *Zwischenstand 0.92.4 (synthetischer Steuerschritt, 54 Fälle, Diagnose — kein
  Abnahmebeleg):* Nach dem Cache-Fix trennt die Ablation den Baustein.
  `no_level_offsets` senkt den Brier von 0,0313 auf **0,0001**, `no_level_anchor`
  auf 0,0290, `no_block_residuals`/`no_adaptive_drift`/`no_drift_floor` ändern
  nichts (0,0311/0,0313). Der 0,99er-Wait-Block (n=18) fällt von 0,9900 auf
  0,9579. Mit bestätigter Kante (`status: "in_force"` statt „angekündigt“)
  gehen `wait`-Bias −6,64 → **+0,36 pp** und Brier 0,0313 → **0,0011**.
  Mechanismus, an einer Station gemessen: Der Niveau-Bruch steckt doppelt — im
  gemessenen Anker (Punktpfad, richtig) und in den gezogenen Tagesoffsets
  (Verteilung, falsch); die Pfad-Minima lagen q10 6,4 ct unter dem Punktpfad.
  *Stand 0.92.5 (Code-Fix, synthetisch gemessen, kein NAS-Beleg):* Der
  generische Rampe-Zweig wurde verworfen (Wanderungs-Fehlalarme); stattdessen
  gleicht `_calendar_ramp_levels` die Tagesniveaus **nur an deklarierten
  Steuerkanten** und nur um den dort gemessenen Schritt an (Messlogik wie
  `align_regime_levels`). Harte Sprünge und Rampen ohne Kante bleiben
  unverändert (Tests in `test_release_deadlock.py`). A11 wurde differenziert:
  1,05 kantenlos (gemessen 0,99), **1,15 an deklarierten Kanten**
  (Saatscan-Maximum 1,12; die alte Enge war das Rampen-Artefakt),
  Korrelationswächter unverändert. Gepaarter Nachweis (`--pair`,
  synthetischer Store, 30 Fälle): angekündigte Kante `all`-Brier
  0,1826 → **0,1278**, `refuel_now` 0,1565 → **0,0607**, 12/30 P geändert;
  bestätigte Kante (`--regime-ref auto`) bitgleich (keine Regression),
  `regime_ref_mismatch_n = 0`. Backtest-Cache-Schema 13.
- [ ] Fix nur bei belegter Ursache und als kleinste Änderung: kein pauschales
  Abschalten der Drift, keine globale Absenkung von P(wait), kein
  Stations-Sonderfall. Abnahmekriterium: auf dem Holdout kleinerer
  |wait-Bias| **und** besserer Brier ohne relevante Verschlechterung von
  `refuel_now` und der übrigen Stationen; trägt die Stichprobe das nicht, gilt
  der Punkt als unentschieden dokumentiert.
- [ ] Regressionstests mit **variabler** Trainingshistorie (flaches Profil,
  echte Sprünge, beide Aktionen, Gleichstand, Mittags- und Abendregel) in der
  Python-Suite und der 3.11-Teilmenge. Die Rampen-/Sprungfälle für die
  Offsets stehen seit 0.92.5 in `test_release_deadlock.py`; der Rest bleibt
  gegen die Suite zu prüfen.

**Abnahme:** Ursache und Größe je Komponente stehen im Bericht, der Holdout ist
vor dem Fix festgelegt, und der PR nennt, ob nur der Replay-Fix oder zusätzlich
ein holdout-validierter Stations-Fix ausgeliefert wird. Der Code-Fix ist seit
0.92.5 ausgeliefert und synthetisch gemessen; bis zum NAS-Lauf und Holdout
gilt der Stations-Bias im Betrieb als **nicht** behoben.

### D2: GUI von der als veraltet markierten Stationsroute trennen

**P2 · vor dem Sunset-Termin 01.09.2027.** Der Server markiert
`GET /api/v1/stations` mit `Deprecation: true` und `Sunset`
([API](../referenz/API.md#deprecation-alter-alltags-routen-b5-konzept-113)),
die eigene GUI liest Stationsliste und Anker aber weiter primär über diese
Route (`AppShell.tsx`, `StationsPage.tsx`, `SettingsPage.tsx`, `SystemPage.tsx`),
ebenso `rp2/fallback_gui.py`. `/decide` liefert kein `StationsResponse`.

- [ ] Decide, ob die GUI auf `/decide` (`alternatives_nearby`) umgestellt
  wird oder die Route aus `DEPRECATED_ROUTES` genommen wird. Abnahmekriterium:
  Die Entscheidung steht in [LUECKEN](LUECKEN.md#bewusste-grenzen).
- [ ] Entscheidung umsetzen: entweder vier GUI-Aufrufe plus Fallback-GUI auf
  den Nachfolger stellen (Browser-Suite `web/e2e/{app,mobile,demo}.spec.ts`
  bleibt grün), oder
  `Deprecation`/`Sunset` für `/api/v1/stations` entfernen und
  `tests/test_b5.py` entsprechend anpassen. Abnahmekriterium: Kein Client im
  Repo nutzt eine Route, die der Server selbst für abgekündigt erklärt.

**Abnahme:** `tests/test_b5.py` und die Browser-Suite sind grün, und die
API-Dokumentation beschreibt nur noch eine Route, die weder von der GUI noch
vom Fallback als abgekündigt verwendet wird.

### A3: Prognose-Features erst nach Point-in-Time-Nachweis

**P1 · kein Modell- oder Wahrscheinlichkeits-Change ohne baselinefähige
Holdout-Daten.** Diese Checkout-Umgebung enthält keine produktiven
Trainings-/Holdout-Daten (`runtime/`, `data/`); der archivierte Replay-Bericht
ist ausdrücklich synthetisch und kein Gütenachweis. Es wurden deshalb keine
Feature-Wirkungen behauptet und keine Features in das Modell aufgenommen.

- [ ] Auf dem NAS / in einem autorisierten, eingefrorenen Holdout pro Modell
  und Horizont (24/72/168 h) MAE, RMSE, Pinball und Brier plus Fallzahl,
  Datenfenster, Commit und Holdout-Hash exportieren. Replay-Bericht unter
  `results/` extern sichern; keine persönlichen Belege oder Wallet-Daten
  einbeziehen.
- [ ] Erst danach punktweise A/B-Replays für (a) ohnehin vorhandene
  Kalender-/Feiertagssignale und (b) weekday/weekend-Day-Type-Routineprofile
  erstellen. Akzeptanz: Verbesserung auf vorab gewählter Zielmetrik bei
  unveränderten Leakage-/Gate-Prüfungen; Nachtzeiten bleiben fehlende
  Beobachtungen, nie imputierte Preise.
- [ ] Rohöl-/Wholesale-Features nicht beauftragen, solange keine belastbare,
  lizenzklare und reproduzierbare lokale Quelle benannt ist.

**Abnahme:** Der baseline Export liegt vor, A/B-Ergebnisse sind pro Modell und
Horizont dokumentiert, und nur nachgewiesene Features werden separat freigegeben.
Bis dahin bleibt die bestehende Engine unverändert; entfernte Nachtstunden im
Chart beeinflussen weder Messung noch Lernkurve.
