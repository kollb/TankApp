# Changelog

Alle nennenswerten Änderungen ab jetzt. Format lose an
[Keep a Changelog](https://keepachangelog.com/de/1.1.0/) angelehnt;
Version folgt [Semantic Versioning](https://semver.org/lang/de/).

## [0.96.0] – 2027-01-01

**Stufe 1 (ML-/Code-Integrität): Ziel-Leck, Kohortenreinheit, Parität, fail-closed
— und Stufe 2 (Klarheit): gesperrte Freigabe in drei Antworten, Labor in sechs
Abschnitten**

- **Ziel-Leck im Platt-Fit geschlossen.** `cohort_diagnose.decision_calibration_rows`
  und `decision_probability._usable_rows`/`oof_predictions` lasen das Fit-Feature
  `decision_saving_ct` mit Rückfall auf die **realisierte** Settlement-Ersparnis
  (`row.get("decision_saving_ct", row.get("saving_ct"))`). Damit stand die
  Zielgröße im Training. Jetzt gilt ausschließlich
  `snapshot.get("decision_saving_ct")`; fehlt der Wert (Altbestand), bleibt er
  `None`. `_saving_ct()` für die ausgewiesene Siedlungs-Ersparnis bleibt
  unverändert — dort ist die realisierte Zahl die richtige. Regressionstest:
  Snapshot `decision_saving_ct = 1.5` bei Settlement `saving_ct = 99.0` liefert
  1.5 und niemals 99.0.
- **Fit ist kohortenrein.** `decision_calibration_rows(..., identity=…)` filtert
  über `decision_probability.calibration_identity` (Kraftstoff,
  Basis-Modellvertrag, Kalibrierungsmodus, Entscheidungsvertrag, Regime-Bezug);
  `app/refresh.py` übergibt die Ziel-Identität und validiert das Artefakt mit
  derselben Identität plus Zeitvorlauf. Vorher konnte ein Fit zwei Regime oder
  zwei Kalibrierungsmodi mischen — belegt war die Kurve dann für keine der
  beiden Kohorten. Regressionstest: gleicher Kraftstoff, abweichendes
  `regime_ref`/`calibration_mode` landet nicht im Fit.
- **Fit-Domäne = Serving-Domäne.** Es gibt genau eine Fit- (`assess_platt_fit`)
  und eine Predict-Funktion (`apply_platt`). Das veröffentlichte Modell ist das
  **Zwei-Parameter-Platt** (`intercept` + `logit_p`); Ersparnis- und
  Tageszeit-Terme entfallen, weil sie im OOF nicht dasselbe Objekt wie im
  Serving-Pfad waren. Das Labor-OOF ruft dieselbe Funktion mit eigenen
  Schwellen (`OOF_MIN_*`) auf — und seit dem Nachtrag unten mit derselben
  Eingangsgröße. Artefakt `schema_version` 2 mit
  `feature_set = "intercept+logit_p"`; **Artefakte der 6-Feature-Domäne
  (Schema 1) werden nicht umgedeutet**, sondern abgelehnt — der Modus fällt
  ehrlich auf `decoupled` zurück (`calibration_unavailable`).
- **Nachtrag zur Parität: gleiche Formel hieß noch nicht gleiche Eingangsgröße.**
  Das Labor-OOF fittete `platt_logistic` auf der **publizierten** P
  (`p_correct`) — live geht aber `decision_probability_decoupled` in
  `assess_platt_fit`/`apply_platt`. Die publizierte Zahl ist je nach Modus
  temperaturgedämpft oder bereits kalibriert; der Labor-Fit maß damit eine
  Doppelkalibrierung und nicht das ausgelieferte Modell. `_platt_domain`
  liest jetzt genau das Feld, das live in den Kalibrator geht; Zeilen ohne
  entkoppelte P (Altbestand vor 0.95.0) lassen die Platt-Spalte leer, statt
  still auf die publizierte P zurückzufallen. `raw`/`isotonic` bewerten
  weiter die publizierte P („was haben wir tatsächlich publiziert“), die
  Spaltentrennung steht als Satz in der Diagnose und in
  `out_of_fold.split` (`raw_input`/`platt_input`). **Die OOF-Brierzahlen für
  `platt_logistic` aus 0.95.1/0.95.2 sind dadurch nicht mit den neuen
  vergleichbar** — sie wurden auf der falschen Domäne gemessen.
- **Fallende Kalibrierkurve wird nie ausgeliefert (Monotonie-Gate).** Das
  penalisierte MLE ist frei, die Steigung negativ zu schätzen — bei flacher
  Trefferquote und wenigen Zeilen (dem heutigen Regelfall) ist das häufig:
  Gemessen an 60 synthetischen 20-Tage-Kohorten (y ≈ 78 % unabhängig von p,
  genau die Live-Mindestmengen) ergaben **23 von 60** Fits eine negative
  Steigung, und **alle 23** wurden zuvor als gültiges Artefakt akzeptiert und
  publiziert. Folge: Die Kurve drehte die Reihenfolge um und behauptete für die
  *unsichersten* Zeilen die höchste Wahrscheinlichkeit (Beispiel: p = 0,10 →
  0,9611, p = 0,90 → 0,7285). Eine invertierte Kurve ist schlechter als keine.
  Jetzt gilt an drei Stellen dieselbe Bedingung `logit_p > 0`: beim Fit
  (`non_monotone_fit` statt Artefakt), bei der Validierung (auch für schon
  ausgelieferte Artefakte) und am Serving-Knoten
  (`resolve_decision_probability` prüft selbst — ein `artifact_valid`-Flag
  eines Aufrufers ist keine Prüfung). Rückfall: die gedämpfte entkoppelte P,
  die von Konstruktion monoton ist, mit sichtbarem Grund
  (`decision_calibration_skip = "non_monotone_fit"`).
- **Publizierte P behauptet nie Sicherheit.** `apply_platt` liefert jetzt
  höchstens 0,9999 und mindestens 0,0001. Vorher traf `p = 1,0` mit jedem
  positiven `logit_p` die Sigmoid-Sättigung (≈ 1 − 4·10⁻⁸ → gerundet **1,0**),
  während die entkoppelte P aus genau diesem Grund auf [0,01; 0,99] geklemmt
  wird, bevor sie gedämpft wird. Eine publizierte 1,0 ist ein
  Wahrscheinlichkeitsversprechen, das der Settle widerlegen kann; die
  4-Nachkommastellen-Grenze hält die Aussage „nie ganz sicher“ ein.
- **Labor-Domäne mit denselben Grenzen wie live.** `_platt_domain` akzeptiert
  `p` jetzt **inklusiv** in [0, 1] wie der Live-Fit (`_probability`,
  `_logit` klemmt den Randwert). Vorher hätte eine einzige Zeile mit
  gerundeter 0,0/1,0 die Platt-Spalte der ganzen Kohorte stillschweigend
  geleert, obwohl live weitergefittet wird.
- **Verworfener Fit bekommt einen Grund.** Lehnte
  `validate_decision_calibration` ein gefittetes Artefakt ab (Kohorte,
  Tagesgrenze, Schema), wechselte der Modus bisher ohne Begründung auf
  `decoupled`. Jetzt steht `decision_calibration_skip = "artifact_rejected"`
  in der Zeile — derselbe Rückfall, aber benannt.
- **Entscheidungspfad fail-closed.** `p_better_own` (Tabelle, Hysterese) und
  `shadow_p_wait` beziehen ihre Verteilung aus **einer** Funktion
  (`_event_p_draws`): entkoppelter Entscheidungspfad, sonst dokumentierter
  Rückfall auf den Vollpfad (`raw`) — kein Pfad mischt zwei Verteilungen.
  Das stille `except Exception: pass` beim KHPV-Clipping des Entscheidungspfads
  ist ersetzt: Scheitert das Clipping, gibt es **keine** Entscheidungspfad-Minima
  und einen Log-Eintrag (`KHPV-Clipping des Entscheidungspfads fehlgeschlagen …`);
  die Publikation fällt auf `raw` zurück. Die beiden verbliebenen
  Clipping-`except`-Zweige des Vollpfads (Bänder/Ersparnis) behalten ihr
  Verhalten, loggen aber statt zu schweigen.
- **Tabellenreihenfolge korrigiert.** `_table_action` prüft jetzt zuerst
  `expected_saving_eur < now_eur` und erst danach `p_besser < now_p`: Eine
  Ersparnis von 0,10 € heißt „Warten brächte < 1,00 € Ersparnis — jetzt tanken“
  (`medium`) statt „Warte-Empfehlung zu unsicher“ (`low`). Die Aussage über die
  Zahl schlägt die Aussage über die Unsicherheit — vorher wurde ein Urteil über
  die Prognose gefällt, obwohl die Zahl selbst schon entschieden hatte.
- **Übersicht: gesperrte Freigabe beantwortet drei Fragen getrennt**
  (`blockedAnswers` in `web/src/features/overview/decision.ts`). Das Gate wird
  nie umgangen, es entsteht keine angedeutete Warte-Empfehlung: (a)
  `Preis-Einordnung jetzt` — Marktvergleich der beobachteten Preise (genau der
  Preis, den die Waage zeigt — gesperrt ist das der günstigste frische), kein
  Modellanteil; (b) `Hier oder woanders?` — nur mit **zwei** frischen Preisen,
  ohne Fahrtkosten und ohne Vorteilsbehauptung; (c) `Heute oder später?` —
  `Pausiert` mit genau **einem** Grund aus `blocking_reasons`. Fehlt ein
  gemeldeter Grund, steht „Freigabe steht aus — Grund nicht gemeldet.“
- **Labor: sechs ruhige Abschnitte** statt drei Blöcke. (1) Banner mit
  **getrennten** Namen: `Freigabe-Stufe: Sammeln|Vorläufig|Aktiv` und
  `Ereignis-P: roh (Altbestand)|entkoppelt|kalibriert (Platt)` — zwei
  verschiedene `raw` stehen nicht mehr unbeschriftet nebeneinander.
  (2) Kacheln + Freigabe-Checkliste nach oben (ein Nachweis je Zeile, der
  offene Punkt steht einmal im Banner).
  (3) Diagnostik-Charts. (4) Allzeitbilanz neben der Diagnose samt `Diagnose
  kopieren`/`Ursache prüfen`. (5) `Verlauf & Modellvergleich` als eigener
  Abschnitt (`#lab-secondary`). (6) **ein** eingeklappter Technik-Bereich für
  Laufzeiten, Rechner-Einrichtung, Replay-Protokoll und Modellvertrag;
  Bezeichner wie `TANKAPP_DECISION_HOUR`, `δ̂`, `law_floor` sind dort durch
  Klartext ersetzt. Deep-Links (`#lab-status`, `#lab-calibration`,
  `#lab-heatmap`, `#lab-decisionlog`, `#lab-modelhistory`,
  `#lab-release-checklist`, `#lab-technical`) bleiben registriert.
- **Bewusst unverändert.** `THETA_CT = 1.0` und `DEFAULT_THRESHOLDS` bleiben
  unangetastet: Beide sind Produktvertrag; eine Änderung würde eine neue
  Kohorte erzwingen und die laufende Evidenz entwerten. Ebenso unverändert:
  Preisbänder `q025…q975`, Fenster-Saving, Worst-Case-Risiko und der
  0.95.0-Vertrag „volle Preisunsicherheit“.
- **Betriebsfolge (einmalig, erwartet).** Nach dem Update sind die
  ausgelieferten Kalibrier-Artefakte ungültig (Schema 1 bzw. alte Domäne): Der
  Modus steht bis zum ersten belastbaren Fit auf `decoupled`, die
  Freigabe-Stufe zählt ihre Kohorte neu (`n = 0`) und veröffentlicht den
  Grund (`decision_calibration_skip`). Ein Fit braucht mindestens zehn
  gestufte Vortage, zwanzig Zeilen und beide Ausgangsklassen **innerhalb der
  gefilterten Kohorte** — und eine **positive Steigung** (Monotonie-Gate): Ist
  die Trefferquote flach, bleibt der Modus bei `decoupled`, bis die Daten eine
  echte Steigung zeigen. Kein Nachweis einer neuen Live-Messung, keiner
  Modellgüte und keiner Geräteabnahme — die Zahlen bleiben so ehrlich wie
  vorher, nur sauberer gerechnet.

## [0.95.2] – 2027-01-01

**Entkopplungs-Bugfix: Aktionswahl zählt dieselbe Verteilung wie die gemeldete P**

- **Befund.** In `app/decide.py` steuerte `p_better_own` weiterhin die
  Vollpfad-Minima (`rec_draw_view`, inkl. `level_offsets`/`block_residuals`,
  Jensen-Bias) — und damit die Entscheidungstabelle (`_table_action`) und die
  Hysterese. Die publizierte Event-P (`p_besser`/`p_correct`) kam seit 0.95.0
  aus dem entkoppelten Entscheidungspfad (`rec_decision_view`). Aktionswahl
  und gemeldete Wahrscheinlichkeit stammten damit aus **zwei verschiedenen
  Verteilungen**: Eine reine Null-Median-Störung im Vollpfad konnte die
  Aktion kippen (z. B. in die Grauzone), während die angezeigte P unverändert
  blieb — und umgekehrt.
- **Fix.** `p_better_own` zählt jetzt dieselbe Verteilung wie
  `resolve_decision_probability`: Im Modus `decoupled`/`platt_logistic` mit
  verfügbarem Entscheidungspfad dessen Minima (die gemeldete P ist deren
  Temperatur-/Platt-Abbildung); bei `raw` oder fehlendem Entscheidungspfad
  der Vollpfad — derselbe Rückfall, den auch die Publikation nimmt
  (`decoupled_unavailable`). Tabelle, Hysterese und gemeldete P stammen in
  jedem Modus aus exakt einer Verteilung; gemischt wird nie.
- **Unverändert (0.95.0-Vertrag).** Preisbänder `q025…q975`, Fenster-Saving
  und Worst-Case-Risiko bleiben aus dem Vollpfad (volle Preisunsicherheit,
  PICP-/Saving-Verträge). Historische `raw`-Snapshots bleiben bitgleich.
- **Regressionstests.** End-to-End-Nachweis im Live-Pfad: Eine reine
  Null-Median-Störung im Vollpfad (gleicher Median → wertgleiche €-Seite,
  Vollpfad-p_wait 1.0 → 0.5) ändert Aktionswahl und Hysterese nicht mehr;
  Tabelle und publizierte P zählen dieselbe Entscheidungspfad-Verteilung.
  Zusätzlich gepinnt: der ehrliche gemeinsame `raw`-Rückfall (fehlender
  Entscheidungspfad, `raw`-Modus mit Payload) und die Band-/Risiko-Seite im
  Vollpfad.

## [0.95.1] – 2026-12-30

**Platt-Fits numerisch stabilisiert + Temperatur-Dämpfung der entkoppelten P (NAS-Nachbefund)**

- **Befund.** Die Kohorten-Diagnose (n = 294, Gesamt-Brier 0.1410) entkoppelt
  sauber (0.1728 → 0.1410), zeigte aber drei Restposten: (1) Der Diagnose-Platt
  (`platt_logistic`, OOF) explodierte auf 0.3219 (Δ +0.1912, Basisreferenz
  0.1307); (2) der 90–100 %-Bin war überkonfident (mean_p 0.9759 vs.
  Trefferquote 0.8812, Bias −9,5 pp, 23,3 % des Gesamt-Briers; `decoupled`
  n = 11: 0.9534 vs. 0.8182); (3) `wait` blieb überkonfident (0.7965 vs.
  0.6754) — dieselbe Ursache: Der varianz-reduzierte Entscheidungspfad
  (ohne `level_offsets`/`block_residuals`) konzentriert die Zählung nahe 0/1.
  `wait · exakt 0,0 ct/L` (n = 12, mean_y 0,0) bleibt davon getrennt zu
  beobachten; `THETA_CT` wurde nicht blind verändert.
- **Wurzelursache Platt-Crash.** Beide Newton-Fits (`cohort_diagnose._fit_platt`,
  Live-`decision_probability.assess_platt_fit`) liefen ungedämpft: Bei extremen
  `logit(p)` saturiert die Sigmoid, die Hessische kollabiert auf die
  Penalty-Matrix, und der Fit springt ewig zwischen den ±20-Clamp-Ecken.
  Jetzt Trust-Region (max. 5 Logit-Einheiten/Schritt) plus Backtracking — nur
  Schritte mit besserer penalized Log-Likelihood werden akzeptiert (monotone
  Aszension). Regressionstests mit p = 0.97–0.99 halten den Diagnose-OOF
  unter 0.15 (alt 0.3333 auf der Testkonstruktion) und den Live-Fit ohne
  Clamp-Koeffizienten. Reproduziert: extreme Konstellation neu Brier 0.09–0.15
  statt 0.21–0.37.
- **Temperatur-Dämpfung.** Solange kein echter Platt-Fit vorliegt, halbiert
  `DECOUPLED_TEMPERATURE = 2.0` die Log-Odds der effektiven entkoppelten P
  (0.98 → 0.875, 0.9534 → 0.819, 0.7965 → 0.664 — nahe den beobachteten
  Trefferquoten 0.8812/0.8182/0.6754). `p_decoupled_raw` bleibt die rohe
  Pfad-Zählung (Platt-Fit- und Serving-Domäne); ein gültiges Platt-Artefakt
  kalibriert auf der Roh-Domäne und umgeht die Temperatur. Einstimmige
  Zählungen (p = 1,0) werden vorher auf [0,01; 0,99] geclippt, sodass ohne
  Fit nichts über ~0,91 publiziert wird (1,0 → 0,9087). Preisbänder und
  alle PICP-Verträge bleiben unverändert bitgleich.

## [0.95.0] – 2026-12-28

**Entscheidungswahrscheinlichkeit entkoppelt (Jensen-Befund) + direkte Platt-Kalibrierung**

- **Befund.** Die NAS-Diagnose (Kohorte `e10 · raw · decision-v2-sliding-60m`,
  n = 300) zeigte: Die Ereignis-Wahrscheinlichkeit wurde aus den
  Fensterminima der vollen Bootstrap-Pfade gezählt. Zentrierte
  Null-Median-Störungen (`level_offsets` bis ±9 ct/L, `block_residuals`
  bis ±9–14 ct/L) sind für den Punktpfad neutral, drücken aber das
  Horizont-Minimum systematisch nach unten (Jensen-Ungleichung) — Bias
  +23,7 pp bei `refuel_now`, flache Reliability-Bins (echte Trefferquote
  77,8–79,6 % egal ob das Modell 35 % oder 64 % sagt). Zeitliches OOF:
  `platt_logistic` senkt den Brier von 0.1740 auf 0.1304 (Bias +0.1794 →
  +0.0087).
- **Saubere Entkopplung.** Ein zweiter Entscheidungspfad
  (`engine/models.predict_decision_paths`, Ablation
  `level_offsets=False + block_residuals=False`, Drift bleibt) wird je
  Fit aus derselben Ziehung publiziert (`decision_draws_24h`, kompakt
  ohne Band-Payloads). Die Preisbänder `q025…q975` bleiben **bitgleich**
  aus dem Vollpfad — reale Preisunsicherheit und alle PICP-/Band-Verträge
  unverändert. Beide Ablationsschalter bleiben einzeln schaltbar.
- **Direkte Kalibrierung ohne Datenleck.** Neue Modulstrecke
  `app/decision_probability.py`: Modi `raw` (historisch,
  Altbestände ohne Feld bleiben raw), `decoupled` und `platt_logistic`
  (Platt/logistische Abbildung auf `logit(p)`, Fenster-Ersparnis in ct/L
  und Tageszeit-Block, L2, stdlib-only). Gefittet wird ausschließlich auf
  Ledger-Zeilen **strikt vor** dem Ursprungstag (expanding prior days,
  min. 10 Vortage/20 Zeilen/beide Klassen); ohne belastbaren Fit fällt
  die Veröffentlichung ehrlich auf `decoupled` zurück — nie still auf
  `raw`. Im Replay verhindert der Emit-Tag als Cutoff, dass eine später
  gefittete Kurve in die Vergangenheit wirkt.
- **Vertrag & Kohorten.** Der Modus steht in der Modellvertrags-ID
  (`+decision_probability=…`) und im Replay-Plan-Key — Moduswechsel
  invalidieren Caches und trennen die Kohorte. Der Snapshot trägt die
  getrennten Werte (`decision_probability_raw/decoupled/calibrated`,
  `decision_saving_ct`); die gemessene Event-P folgt dem publizierten
  Modus (`raw` zählt exakt den historischen Wert weiter). Die
  PIT-Kurven-Überlagerung des Replays rechnet den Entscheidungspfad
  mit derselben Kalibrierung nach.
- **Diagnose & GUI.** `GET /api/lab/diagnose/cohort` zeigt neue Sektion
  „Entscheidungswahrscheinlichkeit (getrennte Definitionen)“ (raw vs.
  entkoppelt vs. kalibriert je Zeile) und läuft fehlerfrei auf alten
  (nur `raw`) und neuen Einträgen; das Labor zeigt bei aktivem
  entkoppeltem Modus einen knappen Hinweis, dass die Bänder weiter mit
  voller Unsicherheit laufen.
- **Tests.** Neue Suite `tests/test_decision_decoupling.py` (24 Tests):
  Bit-Invarianz der Vollpfad-Bänder, Jensen-Schutz am synthetischen
  Markt (±9-ct-Null-Median-Störung), Leck-Freiheit des OOF-Fits,
  Plan-Key-/Vertrags-Wechsel, Snapshot-Trennung, Diagnose-Robustheit.
  Bestehende Band-, PICP-, Ablations- und Vertragstests unverändert grün.

## [0.94.0] – 2026-12-27

**„Historie nachrechnen“ darf ein eigener Rechner rechnen (Zero-Repo-Worker)**

- **Neuer externer Worker.** Ein einzelnes Programm (`tankapp-worker.exe`
  für Windows, `tankapp-worker` für Linux, in GitHub Actions gebaut) meldet
  sich per Heartbeat beim NAS, holt sich ein Replay-Bundle (Rohpreise,
  Konfiguration, Pause-Checkpoint) und rechnet die Tage in einem
  temporären Ordner mit der gebündelten Engine — kein Git-Repo, kein
  Python, kein Docker auf dem Client. Parallelität: alle Kerne bis auf
  zwei. Fortschritt, Pause/Resume und Evidenz laufen über denselben
  Job-Zustand wie der lokale NAS-Lauf; die GUI zeigt keinen Unterschied.
- **Einrichtung aus der GUI.** Im Labor steht jetzt der verbundene Worker
  grün („Worker verbunden: <Hostname> · <N> Kerne“), die Auswahl „Lokal
  auf NAS“ / „Auf <Hostname> rechnen“ beim Start und der Download von
  Binary + Einrichtungsdatei (NAS-URL + Token). Das Token
  (`TANKAPP_WORKER_TOKEN` oder automatisch erzeugt unter
  `runtime/worker/token`) schützt alle Worker-Endpunkte (Bearer).
- **Integrität.** Bundle und Ergebnis sind gehasht (Plan-Key, Daten-,
  Ergebnis-Hash, Schema-Hash, Engine-Stand); der NAS-Import prüft alles
  vor dem Schreiben und übernimmt die Evidenz atomar über dieselbe
  Ablage wie der lokale Replay. Ein Worker mit veraltetem Engine-Stand
  wird mit Grund abgewiesen statt fremde Evidenz zu liefern.
- **Tests.** Neue Suites für Registry/Auth, das Remote-Protokoll
  (Zuweisung, Bundle, Pause/Resume, Import-Ablehnung), den Worker-Client
  und die HTTP-Oberfläche sowie GUI-Auswahl/-Status.
- **Review-Härtung (vor Release).** Unabhängiges Review mit dreizehn
  Blocker-Befunden, umgesetzt: Per-Worker-Credential statt nur
  Fleet-Token (Einschreibung per erstem Heartbeat, NAS speichert nur
  Hashes); Sitzungs-Token je Laufversuch gegen Doppel-Schreiber;
  Auth-Prüfung **vor** Body-Lektüre mit Limits je Endpunkt; NAS fixiert
  die Soll-Hashes (Bundle/Daten/Config/Polling/Engine) beim ersten
  Bundle und vergleicht den Import dagegen; Mindestversion
  serverseitig in Poll **und** Bundle; Import als gesperrte Transaktion
  mit idempotenter Wiederholung und gespeicherter Antwort,
  Kalibrierung als nachholbarer Folgeschritt; tiefe Validierung von
  Einträgen (ID wird nachgerechnet), Checkpoint und Fortschritt vor
  jedem Schreiben; Zustandsmatrix für alle Worker-Posts; Stale-Pfade
  ohne Deadlock; `interrupted` ist per „Fortsetzen“ fortsetzbar;
  Lebendigkeit zählt Fortschritt statt Heartbeat (plus Scheduler-
  Watchdog); Bundle-Export einmal je Versuch (gz-Cache statt
  Influx-Neulauf je Retry). Kleinere Punkte: Token-Erzeugung
  parallel-sicher, Mindestlänge konfigurierter Token, Byte-Vergleiche
  ohne Nicht-ASCII-Crash, Download-Tickets + Token-Rotation in der GUI,
  gestreamte Binary-Auslieferung, Client mit Import-Retry (dieselben
  Bytes), verdeckter Token-Eingabe und sauberem SIGTERM-/Konsolen-Stopp.
- **QA-Runde Windows/Linux-Start.** Unabhängige Prüfung „Nutzer ohne
  Repo/Python/Docker" mit Start-Anleitung in `WORKER.md` (Schritt für
  Schritt für Windows-`.exe` und Linux-Binary, Fehlerhilfe, Maintainer-
  Release-Ablauf): Engine-Hash normalisiert Zeilenenden (CRLF-Checkout
  hashte sonst anders als der NAS) und `.gitattributes` pinnt LF;
  `tzdata`/`holidays` werden ins Binary gesammelt; neuer
  `--selftest` (Zeitzone, Engine-Import, Spawn-Pool) läuft im CI-Smoke
  beider Plattformen; Linux-Binary fest auf `ubuntu-22.04` gebaut
  (glibc-Untergrenze), Release-Assets per eigenem Job mit `gh` statt
  Drittaktion; Doppelklick-Fenster bleibt bei **jedem** Fehlercode lesbar
  stehen (nicht nur beim ersten Start); NAS-URL-Eingaben fehlertolerant
  (fehlendes `http://` wird ergänzt, Leereingaben erfragt statt
  gespeichert); 401-Meldungen nennen den echten Recovery-Weg
  (JSON löschen + frische Einrichtungsdatei); GUI benennt „Kein
  Rechen-PC verbunden", den unterbrochenen Lauf mit Rechnername und den
  Rechner im laufenden Fortschritt und löst Downloads ohne Seitenwechsel
  aus; System-Seite zeigt die Worker-Flotte. Ausgenommen bleibt nur das
  Pinnen der CI-Actions per SHA (TODO B57).

## [0.93.1] – 2026-12-26

**NAS-Update meldet nach dem Pull keinen falschen Versionsfehler mehr**

- **Ursache: veralteter Prozesswert.** `nas-update` (`app/nas.py`)
  importiert `VERSION` einmal beim Prozessstart, pullt dann im selben
  Prozess per Fast-Forward und startet `up`. Das neu gebaute Image
  meldete folgerichtig die neue Version, der Health-Nachweis verglich
  sie aber mit der importierten Konstante vom *alten* Stand und brach
  mit „Läuft eine andere Version … als der Checkout“ ab — falsch
  herum: alt war der Prozess, nicht der Checkout. Das Deployment
  selbst (Image gebaut, Container gestartet, Einstellungen vorher
  gespeichert) war durchgelaufen; nur der Nachweis meldete Rot.
  Der Commit wurde dagegen schon immer live per `git rev-parse`
  geholt und war frisch.
- **Fix: Version frisch von Platte, explizit durchgereicht.**
  `update` liest die Version nach dem Pull aus `app/version.py` im
  Checkout (AST-Literal, ohne Import/Reload-Nebeneffekte) und gibt
  sie als `expect_version` an `up` weiter. Auch `up` selbst liest
  ohne Angabe frisch vom Checkout statt der Import-Konstante —
  Rückfall auf die Konstante nur, wenn die Datei fehlt/unlesbar ist
  (Tarball-Deploy). Die Erfolgsmeldung zeigt denselben Wert wie die
  Prüfung.
- **Fehlermeldung nennt beide Richtungen.** Sie weist jetzt aus,
  welche Version das Image meldet und welche erwartet wird, und
  zählt neben „Image nicht neu gebaut / alter Container“ auch den
  veralteten Prozess als Möglichkeit auf, statt den Checkout
  pauschal als alt zu behaupten.
- **Tests.** `tests/test_nas_update.py`: Pull-Wechsel der Version
  auf Platte wird an `up` durchgereicht und besteht den
  Health-Nachweis gegen die neue Version; `_checkout_version` liest
  von Platte (inkl. Rückfall); Fehlermeldung nennt beide Versionen
  und die Prozess-Richtung. `tests/test_app_jobs.py`: echtes `up`
  nutzt frische Checkout-Version statt gestubbter alter Import-
  Konstante und respektiert ein explizites `expect_version`.

## [0.93.0] – 2026-12-26

**„Historie nachrechnen“ lässt sich pausieren und fortsetzen (A21-B5.5)**

- **Echte Pause mit Checkpoint.** Ein Replay über 150–240 Tage lief bisher
  entweder durch oder wurde abgebrochen — mitsamt Fortschritt. Jetzt hält er
  kooperativ am **Tages-Checkpoint** an: Der laufende Tag/Block wird zu Ende
  gerechnet, seine Evidenz in den Ledger geschrieben, dann beginnt kein
  weiterer Tag. Kein Abschuss mitten in einem Schreibvorgang.
  Zustände: `running → pausing → paused` (plus `paused_at`, `cursor` =
  zuletzt abgerechneter Tag, `done`/`total`); `pausing` wird in API und UI
  ausgewiesen, solange noch gerechnet wird. Stirbt der Prozess in `pausing`,
  gilt derselbe Geist-Aufräumweg wie bei `running` (`interrupted`).
- **Fortsetzen ab dem Cursor.** `runtime/jobs/replay.checkpoint.json` hält
  Fenster (`from_date`/`to_date`), `processed_days` und die Laufzähler.
  Bereits gerechnete Tage werden übersprungen, nicht neu berechnet; der
  Abschlussbericht zählt den ganzen Lauf. Der fortgesetzte Abschnitt behält
  die Bedingungen des ersten (Entscheidungszeiten, Kraftstoff) — sonst
  entstünden zwei Kohorten in einem Bericht. Evidenz bleibt idempotent — ein
  doppelt gerechneter Tag schreibt keine zweite Ledger-Zeile.
- **Kein toter Winkel am Anfang.** Ein Checkpoint gilt als vorhanden, sobald
  Fenster und Tagesliste da sind — auch mit leerer Liste. Wer direkt nach dem
  Start pausiert, sieht „Pausiert vor dem ersten Tag“ und kann fortsetzen;
  vorher galt so ein Stand als „nicht vorhanden“: pausiert, aber weder
  fortsetzbar noch neu startbar.
- **Status überlebt den Reload.** `GET /api/v1/lab/replay/status` und
  `GET /api/v1/jobs` liefern `status`, `progress`, `cursor`, `done`/`total`,
  `paused_at` und `resumable` aus den Job-Dateien; im Labor steht nach dem
  Neuladen derselbe Stand samt Fortschrittsbalken („Pausiert bei 14.08.2026 ·
  Tag 45/150“).
- **Zwei Knöpfe, ein Zustand.** `POST /api/v1/lab/replay/pause` (idempotent:
  `200 pausing`, `200 paused` mit `already`, sonst `409 not_running`) und
  `POST /api/v1/lab/replay/resume` (`202 resumed`, `409 job_already_running`
  bzw. `409 nothing_to_resume`). Ein Start auf einem pausierten Lauf ist
  `409 job_paused` statt eines stillen Neuanfangs bei Tag 1; der bewusste
  Neustart ist `{"restart": true}`.
- **UI.** Bei laufendem Replay steht dort **„Pause“**, während des Anhaltens
  gesperrt mit „Pausiert nach aktuellem Schritt…“, danach **„Fortsetzen“**
  mit erreichtem Stand. Doppelklick ist gesperrt (ein Auftrag, ein
  Sperrzustand); nach `idle`/`completed`/`failed` gibt es keinen toten
  Pause-Knopf.
- **Tests.** `tests/test_replay_pause_resume.py` (19 Fälle) hält Pause am
  Checkpoint, Resume ab Cursor, Fenster-Stabilität, idempotente Pause/Resume-API,
  den Reload-Fall, den Halt **vor dem ersten Tag** (inklusive echtem
  Hintergrund-Faden und `resume_replay`) und die übernommenen
  Entscheidungszeiten fest; `labDiagnosis.test.tsx` prüft Knopfzustände,
  Doppelklick-Sperre und die Texte, `paket5-ui.test.tsx` die System-Tab-Farbe
  für `paused`. Bestehende Tests unverändert grün.

## [0.92.5] – 2026-12-26

**Regime-Kante 2026-10-01 bestätigt; Offset-Doppelzählung behoben (B56)**

- **Kalender (A14):** Die Steuerkante vom 01.10.2026 (−17 ct) steht auf
  `in_force` (Betreiberbestätigung 26.12.2026). Die Angleichung trägt sie
  damit per Status (`proof=status`), gemessen wird weiterhin der
  tatsächliche Schritt je Station — der angekündigte Betrag wird nie
  gerechnet. Die Kante 01.01.2027 bleibt `announced`.
- **B56-Fix:** Mehrtägig weitergegebene Steuern (Rampe statt Sprung)
  standen bisher doppelt in der Prognose — im gemessenen Anker
  (Punktpfad, richtig) und in den gezogenen Tagesoffsets (falsch).
  `engine.models._calendar_ramp_levels` gleicht die Tagesniveaus jetzt
  **nur an deklarierten Steuerkanten** und nur um den dort gemessenen
  Schritt an (dieselbe Messlogik wie `align_regime_levels`: Fenster,
  Stillstand, Frist). Rampen ohne Kante bleiben ehrliche
  Wanderungsunsicherheit; harte Sprünge rechnet unverändert
  `_remove_level_steps`. Gemessen (synthetischer Store, 30 Fälle,
  `--pair`, angekündigte Kante): `all`-Brier 0,1826 → 0,1278,
  `refuel_now`-Brier 0,1565 → 0,0607, 12 von 30 P geändert (nur
  Ursprünge mit belegter Weitergabe); bestätigte Kante (`auto`):
  bitgleich, keine Regression. Die Ablation `no_level_offsets` bleibt
  bitgleich bedienbar. Der instrumentierte NAS-Lauf als
  Betriebsnachweis bleibt offen ([B56](../planung/TODO.md#b56-stations-bias-im-e10-replay-isolieren)).
- **A11-Vertrag differenziert:** Die 1,05-Schranke bleibt für den
  kantenlosen Fall bestehen (gemessen 0,99). An deklarierten Kanten
  gilt 1,15: Die alte Enge (0,93) war das Artefakt der gemeinsamen
  falschen Rampe; ehrlich gemessen bis 1,12 (Saat-Scan), Korrelation
  bleibt > 0,99. Begründung am Test
  (`tests/test_a11_shared_draws.py`).
- **Cache:** Backtest-Cache-Schema 13 — Schema-12-Berichte gehören zu
  einem anderen Verteilungsvertrag und werden verfehlt.
- **Deployment vereinfacht:** `python3 tankapp.py nas-update` ist der
  neue Standardweg auf dem NAS — ein Befehl zieht per Fast-Forward,
  baut neu, startet und weist den Stand über `/api/v1/health`
  (Version + Commit) nach; Fehler brechen laut mit Log-Hinweis ab,
  lokaler Dreck im Checkout wird nie angefasst. Auch `nas-up` endet
  jetzt erst mit dem Health-Nachweis.

## [0.92.4] – 2026-12-25

**Replay-Diagnose: Varianten-Cache, Paar-Lauf, Kalibrierung und Herkunft**

- **Warum alle Ablationsvarianten gleich aussahen:** Der Replay-Cache war je
  Station adressiert, die Variante stand nicht im Schlüssel — der
  Baseline-Lauf beantwortete jeden weiteren Schalter. `plan_key()` umfasst
  jetzt die vollständige `Ablation`, Horizont, Regime-Stand, Kalibriermodus und
  die Hashes der gerechneten Codedateien (`provenance.code`). Im gemessenen
  Lauf (54 Fälle) waren vorher vier von sechs Varianten bitgleich zu
  `baseline`; nachher trennt die Tabelle: `no_level_offsets` senkt den Brier
  von 0,0313 auf 0,0001, `no_level_anchor` auf 0,0290, Residuenblöcke/Drift
  ändern nichts.
- **Paar-Lauf mit Identitätsnachweis:** `--pair VORHER NACHHER` rechnet beide
  Bäume auf denselben Fällen und schreibt `pair.code_identical`,
  `code_files_differing`, `p_changed_n`/`p_identical_n`. `--require-pair-delta`
  bricht mit Exitcode ≠ 0 ab, statt einen bitgleichen Bericht als Nachweis
  auszugeben.
- **Kalibrierung wird wirklich angehängt:** `--calibration` lädt die aktive
  Hülle (`status: "active"`, Kurve je Horizont geprüft) und protokolliert
  `provenance.calibration` (Datei, `sha256`, `model_kind`/`model_kind_matches`,
  `n_pit`, `end_local`). Der Kohortenmodus `raw`/`calibrated` geht in den
  Schlüssel ein; gemischte Kohorten werden mit „Kohorte" abgewiesen. Ein
  Modell-Artefakt mit `calibration_candidate` ist nicht die Hülle und wird
  zurückgewiesen.
- **Regime-Stand ausgewiesen:** `--regime-ref auto` (Default) folgt dem Ledger
  und stellt ihm den Kalender gegenüber (`regime_ref_source`,
  `regime_ref_calendar`, `regime_ref_stored`, `regime_ref_mismatch_n`,
  `regime_scenario_pending`). Damit ist sichtbar, wenn ein Lauf nach einer nur
  **angekündigten** Kante gegen eine andere Betriebsannahme rechnet als die
  veröffentlichte Kurve (A14/Issue 211).
- **Missingness-Kennzahlen in zwei Bezügen:** `slots_total`/`slots_released`,
  `released_null_fill_share_max`, `released_effective_draws_min`,
  `released_below_threshold_n`, `released_without_evidence_n`. Die alten Zahlen
  (0 Ziehungen, `null_fill_share` 1,0) beschrieben den ganzen Rasterindex
  inklusive Nachtstunden und sahen wie Modellversagen aus; für die 24-h-Ausgabe
  gemessen: `released_effective_draws_min` 1751,
  `released_null_fill_share_max` 0,1245, `released_without_evidence_n` 0.
- **Angleich-Bericht:** `engine/regimes.py` weist je Kante `proof`
  (`"status"` | `"share"`) aus; angekündigte Kanten bleiben unangeglichen.
- **Nicht behoben (gemessen, offen):** der Offset-Baustein zählt das Regime-
  Niveau doppelt. Ein Rampe erkennender `_remove_level_steps`-Nachlauf senkt
  den Brier auf 0,0089 und den `wait`-Bias von −6,64 auf −0,96 pp, verletzt
  aber die A11-Kopplungszusage (`spread ≤ 1,05×`) — als
  [B56](../planung/TODO.md#b56-stations-bias-im-e10-replay-isolieren)
  dokumentiert.

## [0.92.3] – 2026-12-25

**Replay: Parität und Ursache je Fall statt einer Sammelzahl**

- **Werkzeug ausgebaut:** `data-tools/replay_station_probability.py` trennt
  jetzt drei Fragen auf denselben gespeicherten Ereignissen — reproduziert die
  Rekonstruktion P und `y` (Parität), welche Komponente verschiebt die
  simulierten Fenster-Minima (Diagnose), und was ändert genau ein Schalter
  (gepaarte Ablation). Bisher stand dort nur ein P-Vergleich je Fall.
- **Parität doppelt geprüft:** Dieselbe `app.decision_event`-Regel läuft auf
  Rohbestand und Engine-Raster; Abweichungen werden nach Ursache gezählt
  (`parity.reasons`), Anker-Herkunft, letztes Poll vor dem Cutoff,
  Trainingsabdeckung und nicht rekonstruierbare Metadaten stehen je Fall im
  Bericht (`missing_metadata`). Fehlende Historie ist damit als solche
  erkennbar und nicht als „keine Abweichung“.
- **Blockzuordnung wie in der Produktion:** Das Fenster wird nicht
  geometrisch irgendeinem 2-h-Fenster zugeordnet, sondern über seinen
  Kalenderblock (`block_key_utc`, `app/decide.py`). Daraus folgen
  `whole_block`, `origin_suffix` (nur der Ursprungsblock hat ein
  Suffix-Artefakt), `cut_block` (dort gibt es bewusst **keine**
  Verteilungs-P) und `no_block`. Die ersten beiden Fälle sind mit der
  Produktion vergleichbar, die letzten beiden werden als solche gezählt, statt
  eine Abweichung zu behaupten. `parity` nennt zusätzlich `production_kinds`.
- **Gepaarte Ablationen:** Sieben Varianten (`baseline`, `point_only`,
  `no_level_anchor`, `no_level_offsets`, `no_block_residuals`,
  `no_adaptive_drift`, `no_drift_floor`) mit gleichem Seed und identischer
  Ziehung. Je Gruppe stehen `delta_vs_baseline`, Bias und Brier für
  gespeichertes P und beide Quellbäume, `share_wait_changed_n` und
  `drift_floor_active_n`; `groups_diagnostics` zerlegt den Punktpfad vor/nach
  Niveau und Drift und zeigt Quantile von Residuenblöcken, Offsets und Drift.
  `delta_p` allein verglich nur die beiden Quellbäume und ist bei zwei
  identischen Bäumen 0 — der Ablationsbefund steht in `delta_vs_baseline`.
- **Fallliste einfrierbar:** `--freeze`/`--frozen` halten Fall-IDs, Bin-
  Verteilung und Provenienz (Commit, Version, Vertrag, Regime, Seed, Draws,
  Datei-Hashes) fest und brechen bei Abweichung ab; der eingefrorene Hash wird
  gegen die Datei selbst nachgerechnet.
- **Fit-Artefakt:** `market_drift.level_drift_sigma` trägt zusätzlich
  `floor_eur` und `floor_active` (der Prüfhinweis „gemessene Streuung 0,
  angewandter Boden 0,4 ct/L“). Die Prognose bleibt bitgleich, `sigma_eur` und
  `cap_eur` unverändert; weil `market_drift` in `MODEL_ID_FIELDS` steht,
  bildet sich `model_id` beim nächsten Lauf einmalig neu (normaler Refit).
- **NAS-Lauf gebündelt:** `data-tools/run_station_probability_nas.sh` liest
  Ledger, Engine-Config und den Replay-Export (`runtime/replay/history_e10.csv.gz`,
  kein Ersatz durch den Trainings-Export), ergänzt Archivpolls vor der ersten
  Live-Meldung, rechnet ohne Produktions-Volumes (`--network none
  --read-only`) und validiert `STATION_REPLAY_VARIANTS` **vor** dem Export.
  Neu: `STATION_REPLAY_STATIONS` (leer = alle Stationen), `STATION_REPLAY_FROZEN`,
  getrennte Berichte `stations-replay.*.json`/`stations-ablation.*.json`, und
  ein abgebrochener Lauf hinterlässt keinen halben Bericht.
- **Nur Diagnose:** `engine.models.Ablation` ist ein reiner Diagnose-Pfad.
  `app/model_jobs` ruft `fit`/`predict` ohne Argument auf, ein Ablations-Fit
  wird nie veröffentlicht, und ohne Ablationsargument bleibt jeder Pfad
  bitgleich (`tests/test_station_replay_ablation.py`). Am Stations-Bias ist
  damit nichts behoben — der Holdout steht aus
  ([TODO](../planung/TODO.md#b56-stations-bias-im-e10-replay-isolieren)).

## [0.92.2] – 2026-12-23

**Replay: doppelte Zeitstempel brechen keinen Tag mehr ab**

- **Behoben:** `ValueError: cannot reindex on an axis with duplicate labels`.
  Der Replay rechnete auf dem rohen Export. Ein einziger doppelter Zeitstempel
  je Station ließ jeden Tag davor scheitern.
- **Regel wie im Training:** Je Station, Sorte und Zeitstempel bleibt eine
  Meldung. InfluxDB schlägt Archiv, ein gemeldeter Status schlägt einen
  fehlenden, sonst gewinnt die letzte Zeile. Der Lauf meldet die Zahl der
  entfernten Meldungen im Log und als `export.duplicates_removed`.

## [0.92.1] – 2026-12-23

**Statistik: P, Abrechnung und Replay messen dasselbe**

- **Nach dem Update nötig:** Der Entscheidungsvertrag heißt jetzt
  `decision-v2-sliding-60m`. Die Freigabe zählt damit in einer **neuen Kohorte
  ab null**; bisherige Belege bleiben als Historie. Vor dem langen Backfill
  zuerst den Probelauf über 30 Tage fahren
  ([REPLAY](../referenz/REPLAY.md#probelauf-vor-dem-langen-lauf-seit-0921)).
- **Ein Ereignis für P und Abrechnung:** `wait` und `refuel_now` werden im
  selben Fenster und an derselben Schwelle (1 ct/L) abgerechnet, für die P
  berechnet wurde. Vorher zählten 30 min davor und 60 min danach mit, und
  Ersparnisse zwischen −1 und +1 ct galten bei `wait` als halber Treffer. Ein
  perfektes Modell konnte so nie freigegeben werden. `refuel_elsewhere` zählt
  den Preis bei der Ankunft statt eines späteren Fensters und geht nicht mehr
  in das Gate ein, weil dafür keine Prognose nötig ist
  (`app/decision_event.py`).
- **Replay zu vier Uhrzeiten:** 08:00, 13:00, 17:00 und 20:00 statt nur
  12:00 Uhr. Um 12:00 Uhr fehlte die Mittagserhöhung im letzten bekannten
  Preis, deshalb kam fast immer „Jetzt tanken“ heraus. Das Modell wird weiter
  nur einmal je Tag gerechnet; der Lauf dauert rund 3 % länger. Der Bericht
  nennt Aktionen und Güte je Uhrzeit (`decisions_by_hour`,
  `calibration_by_hour`).
- **Replay-Zeilen sind kleiner:** 2,2 statt 5,8 KB je Beleg. Mit vier
  Uhrzeiten wäre der Speicher sonst über die 10-MB-Grenze gewachsen und
  unlesbar geworden. Der Deckel steigt von 800 auf 2.400 Zeilen.
- **Grauzone im Schatten:** Zwischen 40 und 60 % gibt es weiter keine
  Empfehlung. Ob die Wahrscheinlichkeit stimmte, wird jetzt trotzdem gegen den
  echten Preis geprüft (`gray_zone_shadow`), höchstens alle zwei Stunden je
  Fenster. Labor und `void_reason_counts` trennen `gray_zone` von „nicht
  bewertbar“.
- **Kalibrierungskurve braucht mindestens 90 % Abdeckung:** Vorher genügte der
  Vergleich mit dem Rohmodell. Eine Kurve mit 77 % ging durch, wenn das
  Rohmodell noch schlechter war. Früher so abgenommene Kurven werden nicht
  aktiviert.
- **Steuerkante endet nach Messung, nicht nach Kalender:** `price_step`
  sperrt, bis das gemessene Preisniveau drei volle Tage innerhalb von 2 ct
  steht, höchstens bis 15 Tage nach dem Stichtag. Vorher endete die Sperre
  nach drei Tagen, auch wenn der Preis noch stieg. Kommt die Steuer nur
  teilweise an, warnt danach `price_step_unsettled`. Die Zählung der Freigabe
  läuft am 01.01.2027 weiter.
- **Niveau nach langsamer Weitergabe:** Der Fit misst den Schritt ab dem Tag,
  an dem er steht. Vorher blieb er bei einer Weitergabe über sieben Tage bei
  zwei Dritteln stehen. Der Kantentag selbst fällt aus dem Fit, weil er oft
  beide Niveaus trägt.
- **Vorläufige Stufe bei Gleichstand:** Liegt der Preis genau 1 ct tiefer, zählte
  das beim Lernen als Treffer und beim Prüfen als Fehlschlag. Bei Preisen in
  Cent-Schritten ist das häufig; ein perfektes Testmodell bestand mit 20 %
  Gleichständen nur in 14 statt 41 % der Fälle.
- **Replay nach Ladenschluss:** Hat eine Station vor der Entscheidung
  geschlossen, gibt es für sie wie im Betrieb keine Empfehlung.
- **Labor:** Die Checkliste zeigt „Steuerkante“ als eigene Prüfung.

## [0.92.0] – 2026-12-22

**Freigabe-Deadlock: Replay, Kalibrierung und Gate**

- **Nach dem Update nötig:** Der Modellvertrag heißt jetzt
  `…+level_offsets=step_adjusted`. Damit beginnt eine **neue Kohorte bei
  null**; die bisherigen Belege bleiben als Historie sichtbar, öffnen aber
  keine Freigabe. Auffüllen: „Historie nachrechnen“ im Labor oder
  `data-tools/run_replay.py --backfill --first-day 2026-07-01`
  ([REPLAY](../referenz/REPLAY.md#replay-als-kohorten-evidenz-a21-b54-seit-0810)).
- **Replay ohne Fold-Fehler am Bestandsanfang:** Der Replay liest jetzt auch
  das Preisarchiv. Vorher fehlten bis vier Wochen nach dem ersten Live-Preis
  die 28 Trainingstage, jeder dieser Tage endete als Fehler. Tage ohne
  Historie heißen jetzt „übersprungen“; echte Fehler nennen Phase und
  Codestelle. Ein abgestürzter Rechenprozess kostet nur noch seinen Tag.
- **Replay vor dem ersten Livepreis:** Ein Zeitraum ganz ohne Punkte in InfluxDB
  rechnet jetzt aus dem Archiv, statt mit `waiting` zu enden. Bei echten
  Zugriffsfehlern nennen Log und Kommandozeile den Grund.
- **Replay meldet Teilausfälle:** Ist das Archiv nicht lesbar oder scheitert
  der kalibrierte Durchgang, endet der Lauf mit `partial` und nennt den Grund
  (`degraded`). Vorher stand dort `success`.
- **Replay übersteht einen Abbruch:** Belege werden alle zehn Zeilen
  gespeichert. Vorher ging bei einem Neustart der ganze Lauf verloren. Die
  Anleitung nennt jetzt den richtigen Container.
- **Zweiter Durchgang mit aktiver 24-h-Kurve:** Ein Replay-Tag liefert
  zusätzlich einen Beleg für `pit_24h`, wenn die Kurve abgenommen ist. Beide
  Kohorten bleiben getrennt.
- **Steuerkanten kosten Tage statt Wochen:** Der Fit misst den Preisschritt
  je Station nach zwei vollen Tagen und hebt die Historie auf das neue Niveau
  (`regime_alignment`). Tagesform und 24-h-Kurve bleiben gültig; die
  45-Tage-Sperre sinkt auf zwei Tage. Von 24 h vor der Kante bis zum ersten
  Modelllauf ab dem dritten Tag danach gibt es keine Empfehlung
  (`price_step`). Die Sperre endet von selbst. Das greift auch bei nur
  angekündigten Terminen, als Nächstes am 01.01.2027.
- **12-Uhr-Prüfung:** Statt „10 Anstiege in 42 Tagen“ zählt ein anhaltendes
  Muster (Anstiege an ≥ 50 % der Tage im 14-Tage-Fenster). Einzelfälle sind
  ein Hinweis ohne Sperre.
- **Kurvenabnahme:** Drei Rechenfehler behoben: Preise unter allen Rohpfaden
  zählten als abgedeckt, die Prüfbänder kamen aus den rohen statt den
  kalibrierten Werten, und zu breite Rohbänder durften nicht auf 95 % verengt
  werden. Neu verlangt die Abnahme einen belegten Gewinn auf den Prüftagen.
  `failed_quantiles` nennt die Verfehlungen. Kurven, die nach der alten Regel
  abgenommen wurden, aktiviert der erste Lauf nach dem Update nicht mehr
  (`outdated_validation`).
- **Vollfreigabe war rechnerisch kaum erreichbar:** Das Brier-Intervall zieht
  Tage mehrfach, und die Klimatologie-Referenz kannte dabei die eigene Antwort.
  Ein gut kalibriertes Testmodell bestand mit n = 200 in 0 % der Fälle, jetzt in
  84 %. Ohne echten Vorsprung liegt die Fehlfreigabe bei 1 bis 3 %. Die Bedingung
  „95-%-Intervall komplett unter 0“ ist unverändert. Das Intervall im Labor
  ändert sich dadurch auch für bestehende Belege.
- **Vorläufige Stufe:** Die Isotonic-Kurve war zwischen zwei Stützstellen
  systematisch zu hoch und lehnte gute Reihen ab. Außerdem genügt jetzt, dass
  die ausgespielte Wahrscheinlichkeit die Prüfung selbst besteht
  (`accepted_by`). Zu sichere Wahrscheinlichkeiten scheitern auf beiden Wegen
  (`overconfidence_z`, `overstatement`). In `pit_24h` bleibt die Stufe ab n = 100 erhalten, bis der
  Vollnachweis steht. Sie endet, sobald die Belege Bias 0 ausschließen oder die
  Steigung sicher unter 1 liegt. Gleiche Wahrscheinlichkeiten zählen als ein
  Punkt; vorher hing die Kurve von der Zeilenreihenfolge ab. Jede Kohorte mit
  n ≥ 30 bekommt ihr eigenes Artefakt, und die tägliche Kalibrierung läuft
  wieder nur einmal am Tag.
- **Überschätzung nach Preisrutschen:** Alte Tagesniveaus hoben den Median
  nach einem Sprung um bis zu 10 ct. Niveaubrüche werden jetzt vorher
  herausgerechnet.
- **Labor springt beim Laden nicht mehr:** Kennzahlentext und Stationsauswahl
  reservieren ihren Platz (Layout-Verschiebung bis 0,26, jetzt 0,03).
- **Nachtfenster:** Das letzte Fenster vor der Nachtlücke galt als gekürzt und
  verlor seine Wahrscheinlichkeit. Es zählt jetzt wieder.
- **Preisfrische:** Schwelle = zwei Pollperioden plus 5 min Lieferweg
  (10–30 min), gemeinsam für Entscheidung und Collector-Anzeige.
- **Schattenmessung:** Bei rotem Güte-Gate wird weiter gemessen; angezeigt
  wird weiterhin keine Empfehlung (`shadow_quality_gate`).
- **Labor:** „Vorläufig“ und „Freigegeben“ sind getrennt. Reliability ist nur
  grün, wenn auch der Bias passt. Das Diagramm nennt Kohorte oder
  „Allzeitbilanz“ (213 gegen 123). Die Stichprobe zeigt zusätzlich die
  wirksame Zahl der Tage. Die Modellauswahl nennt den Modellkern statt des
  festen Formatnamens `harmonic_ar2-schema3`. Jeder Sperrgrund hat eigenen
  Text. Die Heatmap bleibt nicht mehr auf „wird aktualisiert“ stehen.

## [0.91.2] – 2026-12-21

- **RP2-Übersichtsgraph:** Der 24-h-Preisgraph der Übersicht zeigt immer
  die günstigste frische Station, auch wenn in der Stationen-Ansicht eine
  andere Station gewählt ist. Vorher wechselte der Graph mit der Auswahl
  (`selected ?? cheapest`). Nachtstunden 00:00–06:00 Uhr bleiben komprimiert,
  das Stations-Detail zeigt weiterhin `—` bei fehlenden Meldungen.

## [0.91.1] – 2026-12-20

- **Stadtauswahl:** `/api/v1/health` nennt `city_options`
  (`[{"value", "label"}]`, alphabetisch, ohne Dubletten) aus dem Polling-Set.
  Vorher leitete das Dropdown die Städte aus den bereits gefilterten
  Stations-Zeilen ab: Mit gespeicherter Stadt (`tankapp.v2.city`) oder
  `?city=…` verschwand die jeweils andere Stadt aus der Auswahl. „Alle Städte“
  bleibt unverändert und zeigt weiterhin alle Stationen.
- **GUI-Rückfall:** `TopBar` nutzt `health.city_options` → `cities` der
  Stations-Antwort → `stations[].city` → gespeicherte Stadt (getrimmt, nach
  Wert dedupliziert). Damit greift wieder der dokumentierte Vertrag
  „Die React-App liest `cities` für die Ortswahl“ auch gegen ein älteres NAS.
  Die gespeicherte/verlinkte Stadt wird beim Laden ebenfalls getrimmt, sonst
  stünde das Select auf einem Wert ohne Option und der Request liefe in
  `unknown_city`.
- **RP2-Fallback:** `city_options` kommen zusätzlich aus `polling.json`. Ein
  leerer RAM-Puffer (Reboot) oder ein noch nicht gepolltes Set ließ die andere
  Stadt bisher aus dem Dropdown verschwinden; Filter über Set-Key (`FRA`) und
  Label (`Frankfurt`) bleiben gleichwertig.

## [0.91.0] – 2026-12-16

- **Belege/Walletoverview entfernt:** Navigation, Füllformular, Receipt-Outbox,
  System-CSV-Export und Wallet-Zusammenfassung in den aktuellen Decide-/Stats-
  Antworten entfallen. Receipt-Endpunkte bleiben aus Rückwärtskompatibilität
  vorerst deprecated (`Deprecation: true`); `POST /recommendations/{id}/outcome`
  und sämtliche Snapshot-/Actual-/Replay-/Gate-Evidenz bleiben erhalten.
- **Entscheidungsfenster neutralisiert:** Belegbasierte Zeitprofil-Gewichtung
  ist entfernt; es greift das vorhandene neutrale Engine-Defaultprofil.
- **Prognose vs. Ist:** Chart zeigt lokale Berliner Stunden nur ab 06:00 Uhr;
  Forecast-/Actual-Daten werden weder verändert noch aus Lernpfaden entfernt.
- **Prognose-Features:** Keine Modellkomplexität ergänzt. Weitere Kandidaten
  bleiben bis zu Point-in-Time-Replay-Auswertung mit realem Holdout gesperrt.

## [0.90.0] – 2026-12-12

**KHPV / Spritpreisdeckel als schaltbare Regime-Schicht (technisch, Draft)**

- **Konfiguration & CLI.** Neue Konfiguration `runtime/khpv.json` (Schema v1,
  atomar geschrieben) und CLI `python tankapp.py khpv ...`
  (`status|observe|enable [--confirmed] [--until]|extend --until|disable|cap set|cap list|cap clear`).
  Modi `off|observe|enforce`, Rechtsstatus `announced|confirmed|ended`,
  Caps je Kraftstoff (E5/E10/Diesel) mit `value_eur_l`, `valid_from`,
  Quelle; Default `off` (identisches Verhalten).
- **Entscheidung & API.** Im `enforce`-Modus wird ein bekannter, frischer Cap
  als Obergrenze angewendet (Fenster-Minima/Savings/P aus geclippten Minima,
  Anker nie geclippt); fehlender/veralteter Cap oder Stationspreis über
  Cap+0,005 €/L blockiert mit `price_cap_unknown`/`price_cap_stale`/
  `price_cap_exceeded` (Preis bleibt sichtbar). `observe` zeigt nur Hinweis.
  `decide` liefert `khpv`-Block; `health` liefert KHPV-Status.
  `valid_until` berücksichtigt Cap-Gültigkeit/Cap-Wechsel.
- **Regime-Kalender & GUI.** KHPV-Kanten (`price_cap`, ohne erfundenen Betrag)
  ergänzen den Regime-Kalender dynamisch (kein Neustart); `TANKAPP_REGIMES=off`
  unterdrückt alle Marker. Übersicht zeigt KHPV-Banner, System zeigt
  read-only KHPV-Status. Optionaler deeskalierender
  `POST /api/v1/system/khpv` nur mit `TANKAPP_READ_TOKEN` (kein GUI-Pfad zur
  Aktivierung/Bestätigung/Cap-Setzung), Audit `runtime/khpv-audit.jsonl`.
- **Hinweis:** technischer Draft nach KHPV-Entwurf 02.12.2026, keine
  Rechtsberatung, keine erfundenen Cap-Werte, kein Autobahn-/PLZ-Sonderfall.

**Modellstand nachvollziehbar — Herkunft statt Behauptung (Paket A);
Rechenpfad-Paket B „Backtest/Prognose beschleunigen, RAM senken“;
GUI/RP2 „Alt gegen Neu gegen Ist im Labor, RP2 gehärtet“ (Paket C)**

- **A1 — Modellidentität im Fit.** `engine.models.fit` liefert
  `model_id` (deterministische Inhalts-ID: `mid_` + sha256 über
  `MODEL_ID_FIELDS` + numpy/pandas-Version, **ohne** Wall-Clock),
  `model_version` (`harmonic_ar2-schema3`) und `trained_at` (UTC,
  Sekunden). `predict` bleibt bitgleich; `validate_model` kennt weiterhin
  keine Pflichtfelder für Altmodelle. Die `model_id` ist reine
  Provenienz — die einzige Kohorten-Identität für Gate und Kalibrierung
  bleibt `contract_id` ([ENGINE](../referenz/ENGINE.md#modellstand-identität-seit-0900)).
- **A2 — Ledger-Schema 9.** Jeder Advice-Snapshot trägt `model_identity`
  (Fit-ID, Format, Trainingszeitpunkt, Kurvenversion, Herkunft,
  Kalibrierungs-Fingerprint) der wirklich verwendeten Prognose; ohne
  Prognose `None`. Die Migration 8 → 9 ist rein additiv (`setdefault`),
  ändert keine bestehenden Werte, und `_same_decision_context`/der
  Gate-Kontext bleiben unverändert — `model_id` rutscht nicht in
  `gate_context_key`.
- **A3 — Modellstand-Historie.** Neuer Append-only-Store
  `data/runtime/model-history.sqlite3` (vier Fachtabellen + `meta`, WAL,
  eine idempotente Transaktion je `generation`, keine Löschroutine):
  Fits, Veröffentlichungs-Generationen und gespeicherte Kurven bleiben
  dauerhaft lesbar, alte Generationen byte-identisch
  ([Architektur](../architektur/ARCHITEKTUR.md)).
- **A4/A6 — Schreib-Hook und Health.** Die Historie wird nach dem
  Publikations-Commit angehängt; ein History-Fehler macht den Lauf nicht
  rot und lässt `current.json` unberührt — der Zustand steht sichtbar in
  `runtime/engine/model-history-state.json` und in `/v1/health`
  (`model_history`, `history_write_failed`).
- **A5 — Drei Leserouten.** `/api/v1/model_history` (Index mit
  Stationsfilter), `…/points` (gespeicherte Kurven, exakter Roundtrip)
  und `…/compare`: Alt gegen Neu gegen IST auf **demselben Zeitraum** mit
  ΔMAE/ΔRMSE in ct/L — nur gemeinsame Zeitstempel mit endlichem
  Ist-Preis, `delta = B − A`, und bei zu wenig Overlap
  `insufficient_overlap` statt einer geschätzten Zahl
  ([API](../referenz/API.md#model-history-a-seit-0900)).
- **B0 — Messbasis Rechenpfad.** Neues Tool
  `ops/quality/bench_model_runtime.py` mit den Modi `pava`, `peak-ram`,
  `read-path` und `fold-cache`; je Modus Paritäts-Hash, Golden-Artefakte
  unter `runtime/bench/` (gitignored) und ausführbare Gates
  (`--min-speedup`, `--max-peak-mb`, `--max-warm-ratio`), vor jeder
  Messung gegen den Basis-Commit.
- **B1 — Inkrementeller Fold-Cache.** `CACHE_SCHEMA_VERSION` 8,
  Unterverzeichnis `folds/`, Bewertungsfenster
  `scoring_end = min(end, origin + 192 h)`, `fold_fingerprint` mit
  Fit-/Score-Digest und `FoldStore` (Duck-Typ, über
  `run_backtest(fold_cache=…)`, in `app/model_jobs._backtest` je Lauf frisch
  mit `end=end_local` gebaut). Gemessen (4 Stationen × 21 Tage): warm
  **21,1 s** statt 49,3 s kalt (0,43 × kalt ≤ 0,45), 13 von 21 Folds am
  Folgetag wiederverwendet (`reused_folds` 52), Bericht identisch
  (`b09388d2…`; Reihen bitgleich, publizierte Form byte-identisch — nur im
  In-Memory-Report-Dict kann aus einer NaN-Metrik durch den
  Cache-JSON-Roundtrip `None` werden); Schema-7-Einträge, defekte Dateien und
  Schreibfehler
  fallen sicher auf Neuberechnung zurück. Vertrag in der
  [ENGINE](../referenz/ENGINE.md#fold-cache-vertrag-seit-0900), Abnahme in
  `tests/test_backtest_fold_cache.py`.
- **B2 — verworfen.** Für die PAVA-Beschleunigung war genau einer von drei
  Kandidaten erlaubt; kontrolliert interleaved gemessen erreichte keiner
  die geforderten 1,3× (K1 0,90×, K2 1,03×, K3 1,15× — alle bitgleich).
  Der PAVA-Zweig (`_isotonic_decreasing_rows`) ist unverändert; die
  Datei selbst ist es nicht (B3 `predict()`, s. unten), Zahlen und
  Messfalle in
  [LUECKEN](../planung/LUECKEN.md#verworfene-performance-kandidaten-paket-b-0900).
- **B3 — Peak-RAM der Prognose halbiert.** `predict()` baut die Pfade im
  `drawn_all`-Puffer statt in einer Kette von Teil-Resultaten, gibt
  `level_extra` vor Projektion/Quantilen frei, rechnet die Niveau-Drift
  in-place und verzichtet auf Zwischenkopien in `_path_median`
  (`overwrite_input` für Wegwerf-Puffer) und `_fast_path_quantiles`.
  Gemessen (`fit()` + `predict(168 h)`, tracemalloc): **252,16 →
  125,25 MiB** bei exakt gleicher Parität (`ae07ecbc…`); Gate < 150 MiB.
- **B4 — nur Messung.** Read-Path kalt p50/p95 **26,50 / 43,98 ms**
  (Baseline 27,47 / 48,50 ms), warm p50 0,047 ms — unter der
  300-ms-Schwelle, also keine
  Lücke und kein Code.
- **C1 — Alt/Neu/IST im Labor.** Neue Karte `#lab-modelhistory`
  („Modellstand: Alt gegen Neu gegen Ist“): lädt spät über `loadPlan`
  (Anker `#lab-modelhistory` hebt die Ressource sofort), wählt „Neu“ = Fit
  der laufenden Prognose und „Alt“ = jüngster älterer Stand, holt
  `model_history/compare` im **aktuellen Chart-Horizont** (24/72/168 h) und
  die Alt-Kurve über `model_history/points`. ΔMAE/ΔRMSE (Neu − Alt) als
  `centsPerLiter` mit Ton nur nach Vorzeichen (go < 0, risk > 0), gemeinsamer
  Zeitraum mit `n`, Ergebnisblock `aria-live="polite"` + `aria-atomic`.
  `ForecastVsActualChart` zeichnet zusätzlich „Vergleich (Median)“ (amber,
  dünner, ohne Band) und bleibt ohne `comparison` unverändert; der Horizont
  liegt im Labor, damit Vergleichszahl und Chart dasselbe Fenster zeigen.
- **C2 — Ehrlichkeit (N1–N6).** Kein Empfehlungstext in der Karte; alle
  Zahlen über `utils/format` (Ratchet erweitert); beide Selects mit
  sichtbarem Label; Δ-Werte als Text, nicht nur Farbe; vier benannte
  Leerzustände (keine Historie, kein Overlap, Netzfehler, Altbestand ohne
  Fit-ID) statt „0 Verbesserung“; die Karte reserviert ihre Höhe (CLS-Budget
  0,1); keine zweite Chart-Bibliothek, `web/package.json` unverändert.
- **C3 — RP2-Härtung (R1/R3/R5).** Kontraste der RP2-Sonderfälle
  (`--rp2-slate-300/400` ≥ 4,5:1, `500/600` ≥ 3:1 auf `slate-900/950`) in
  beiden Themes als Messung in `a11y.test.ts` — ohne Token-Änderung
  bestanden; Preisbereich und Preisliste tragen `aria-live="polite"` +
  `aria-atomic="true"` (Aktualisierungen werden angesagt, das Kopf-
  `role="status"` bleibt); „Nur Preisvergleich — keine Empfehlung“ bleibt
  Überschrift, keine Empfehlungsfelder aus der Vollversion;
  `rp2/dist` neu gebaut und mitcommittet.
- **C4 — Tests.** `ModelHistoryCard.test.tsx` (Auswahl, Format, Ton, vier
  Leerzustände, `onComparisonChange`), `forecastVsActualChart.test.tsx`
  (mit/ohne `comparison`, Horizont schneidet beide Kurven),
  `loadPlan.test.ts` (späte Ladung + Anker), R1-Kontraste in
  `a11y.test.ts`, Ratchet um die neue Anzeigedatei; E2E mit
  `model_history`-Fixtures: `#lab-modelhistory` sichtbar, ΔMAE-Text, keine
  Konsolenfehler (`app.spec.ts`, `lab-swr.spec.ts`), RP2-Assertions ohne
  Empfehlung (`failover.spec.ts`).
- **Kein Lernstand angefasst:** Kalibrierung, Conformal, Settlement,
  Personalisierung, Profile und die Entscheidungslogik sind unverändert;
  die Historie ist Provenienz, keine Modellgüte und keine Freigabe
  ([LUECKEN](../planung/LUECKEN.md)). Backtest- und Prognosezahlen sind
  vor/nach Paket B bitgleich (Vorher/Nachher in
  [QUALITAET](../entwicklung/QUALITAET.md#rechenpfad-paket-b-0900-vorhernachher)).

## [0.89.0] – 2026-12-06

**Ist-Preise wieder echt, Einheit für Zeitstempel, ruhigeres NAS — und ein
ehrlicher Lückenvertrag in den Charts**

- **P0 — falsche/fehlende/flache Ist-Preise in den Diagrammen.** Drei
  Ursachen, alle im Datenpfad, alle drei behoben:
  1. **Eine einzige fremde oder unparsebare Influx-Zeile kippte den ganzen
     Read** in `influx_read_failed`; der Chart verlor den Ist-Verlauf, obwohl
     dutzende gültige Messungen vorlagen. Jetzt fällt nur die betroffene Zeile
     weg, die Quote steht als `skipped_points {foreign_station, out_of_window,
     unreadable}` in der Antwort, und erst wenn *nichts* verwendbar bleibt,
     gilt der Read als gescheitert ([API](../referenz/API.md#series)).
  2. **Die Antwort nannte ihre Station nicht.** `series` löst eine fehlende
     Auswahl still auf die erste Station des Sets auf — das Chart zeichnete
     dann die Kurve einer anderen Station unter dem Prognosekopf. Die Antwort
     trägt jetzt `station_id`/`city` (auch im Overview-Pfad über `band`), und
     die Oberfläche bindet Ist-Verlauf und Prognose an diese Identität.
  3. **Lücken blieben unsichtbar.** `null`-Preise erscheinen weiterhin als
     Unterbrechung (nie als flache Fortschreibung); zusätzlich nennt der
     Verlaufs-Chart die größte Bestandslücke im Text und das Alter der letzten
     echten Messung, sobald sie über zwei Stunden zurückliegt.
- **P1 — Datenqualität, Zeitvertrag, Abrechnung, Replay-Prozessbudget.**
  Fehlende/ungültige Läufe und `n_days < 35` heißen nicht mehr `"voll"`
  (Klasse `"unbekannt"`, in `weak_share` enthalten). Einheitlicher
  UTC-Vertrag in `read_state`, `notify` und `settlement`: naive Zeitstempel
  gelten ausdrücklich als UTC, nie als Prozess-Zeitzone (Tests mit
  abweichender `TZ` und DST-Wechsel). Die Früh-Kalibrierung des
  Abrechnungslaufs bleibt nicht ausfallend, aber **benennt** ihren Fehler im
  Jobstatus (`warnings`, `early_calibration`) statt ihn zu schlucken. Der
  Replay-Job startet standardmäßig höchstens zwei Fold-Prozesse (halbe
  CPU-Zahl, hartes Maximum 4 per `TANKAPP_REPLAY_WORKERS`) — vier gleichzeitige
  Spawn-Prozesse waren auf dem 4-GB-NAS die OOM-Grenze
  ([REPLAY](../referenz/REPLAY.md#labor-replay-kohorte-und-prozessbudget)).
- **Service Worker und Browser-Cache.** Der SW cacht nur noch die Shell;
  `/api/`-Antworten gehen immer ans Netz, die Altlast `tankapp-api-v1` wird
  beim Activate gelöscht. Der ETag-Ablage im API-Client sind Grenzen gesetzt
  (24 Einträge, 10 Minuten TTL, LRU-Verdrängung) — ältere Stände erzeugen
  wieder einen echten 200 statt eines 304 auf veraltete Daten.
- **Weniger Last beim Öffnen.** Das Labor lädt beim Mount nur noch den Kern
  (Güte, Stationen, Prognose, Verlauf) und holt Tagebuch, Heatmap, Selektion
  und Diagnose erst beim Scrollen unter den ersten Bildschirm oder über einen
  Anker; Heatmap-Modus und Auswertungsfilter laden ihre Daten sofort, sobald
  der Nutzer sie wählt. In einem versteckten Tab pollt das Labor nicht weiter
  und lädt beim Zurückkehren sofort neu (NAS-Entlastung, P2-1). Die
  Stationen-Seite stellt keinen doppelten `/decide`-Request mehr. ApexCharts, Labor-, Einstellungs-,
  Glossar- und Stationen-Seite sind per `React.lazy` abgespalten: Das
  Hauptbundle schrumpft von ~1,3 MB auf ~290 KB, das Chart-Paket (~940 KB)
  lädt erst mit dem ersten Diagramm. Belege & Bilanz und System bleiben eager —
  das sind die Pfade, die man bei einer Störung braucht — und ihr Nachladen
  darf nicht an Reacts Timer für lazy-Grenzen hängen.
- **Mobile-UX (390 × 844).** Die Übersicht ist eine flache Grid-Reihenfolge
  (Empfehlung → Top-Stationen → Verlauf → Marktkontext statt zweier
  Spalten-Wrapper), die Empfehlungskarte nennt das Preisalter der Messung
  („Preis vor 12 Minuten“ — ausschließlich aus dem Beobachtungszeitpunkt der
  gelisteten Station; ein `fresh`-Feld sendet `decide.primary.station` nicht), die
  Top-Liste blendet „Δ Best“ und „Vorteil“ unter 600 px aus. Doppelte
  Offline-/Prognosehinweise sind zusammengeführt: Das Statusbanner schweigt,
  wenn die Entscheidungskarte denselben Satz schon trägt.
- **RP2-Lesemodus.** Kopfzeile bündelt Verbindung, Preisstand und Alter der
  letzten Meldung in einer Zeile; „Nur Preisvergleich — keine Empfehlung“
  bleibt die Überschrift des Preisbereichs, ohne den Satz ein zweites Mal zu
  wiederholen. Sortierung und Frische-Grenzen sind über eine gemeinsame
  Fixture (`tests/fixtures/rp2_station_order.json`) gegen
  `rp2/read_model.py::rank_stations` abgesichert — Lesemodus und Vollversion
  können nicht mehr auseinanderlaufen.
- **Nachbesserungen aus dem kritischen Selbst-Audit dieser Änderung.** Vier
  Lücken waren trotz grüner Suiten offen und sind jetzt geschlossen:
  (a) `warnings`/`early_calibration` fehlten in der Whitelist von
  `public_job` — die Diagnose der Früh-Kalibrierung wäre im Betrieb nie
  sichtbar geworden (`GET /api/v1/jobs`); (b) der Chart verschwieg verworfene
  Einzelzeilen, wenn daraus keine Lücke *zwischen* zwei Punkten entstand
  (Kurve beginnt nur später) — jetzt eigener Satz mit den Zählern;
  (c) der 24-h-Bestand aus `/overview` wurde nicht gegen die gewählte Station
  geprüft (der Mismatch-Fix deckte nur 3/7 Tage) — jetzt beide Horizonte;
  (d) ein toter `UTC`-Alias und eine falsche Rückgabetyp-Angabe in
  `settlement.py`. Zusätzlich entfernt: ein „nicht frisch“-Zweig im
  Preisalter, der ein Feld (`decide.primary.station.fresh`) las, das der
  Server nicht sendet — also nie sichtbar gewesen wäre.

## [0.88.0] – 2026-12-04

**RP2-Leseausgabe v6.0: eine Oberfläche, gemeinsame Kernlogik, gehärteter Cache**

- **Lesemodus ist die einzige RP2-Oberfläche.** Die eingebettete
  Python-Notausgabe (`DEFAULT_INDEX_HTML`, Inline-`<script>`) ist entfernt;
  ohne gebautes Bundle antwortet `/` mit einem ehrlichen 503 (mit
  Git-Pull-Hinweis) — die JSON-API läuft trotzdem.
  `install_default_template` ist entfallen.
- **`rp2/dist/` ist versioniert** (seit 0.88.0; Build deterministisch,
  ~270 KB). Der Deploy auf dem RP2 ist damit ein `git pull` plus
  `systemctl restart tankapp-fallback-gui` — kein Node/npm auf dem
  Gerät, kein rsync-Schritt mehr. Die CI baut bei jeder `web/`-Änderung
  frisch und bricht ab, wenn das eingecheckte Bundle abweicht
  („RP2-Bundle ist frisch eingecheckt“).
- **Gemeinsame Kernlogik** in `rp2/read_model.py` (reine Funktionen, ohne
  I/O): dynamische Altersberechnung (Uhrentripper geklemmt), Frische-Ampel
  grün/amber/grau (≤ 30 / 31–60 / älter oder geschlossen), Fresh-first-Ranking
  (`fresh` = offen + Preis + ≤ 30 Min, Preis aufsteigend; alles andere in
  `older_closed`, angezeigt als „Ältere / geschlossene Meldungen“ und nie als
  aktuelles Bestangebot), Tages-Extrema `day_min`/`day_max` über **alle**
  gültigen offenen Meldungen (früher: nur Stunden-Endpunkte) und
  `last_reported_price` mit Alter. `/api/v1/forecasts` trägt je Prognose
  `validity` und `validity_reasons` (`stale_forecast`, `no_calibration`,
  `low_coverage`, `missing_points` — Anzeigetiefe, nie Entscheidungsfreigabe).
  Stationen-Payload trägt `age_minutes`, `last_seen_ts`, `freshness`,
  `rank_group`, `fresh_max_minutes` und die Zählung `groups`
  (`{fresh, older_closed}`) (statt des veralteten `fresh_minutes`; der
  alte Name bleibt in `/api/v1/stations` als Alias erhalten).
- **Cache-Härtung** (`rp2/cache_forecasts.py`): Antwortgröße begrenzt
  (`CACHE_MAX_RESPONSE_BYTES`, Standard 16 MiB), Einträge ohne
  `station_id`/`fuel` werden vor dem Schreiben verworfen (alle unbrauchbar →
  kein Cache-Schreiben), Log-Ausgabe ASCII-sicher.
- **ReadEdition neu gebaut** (`web/rp2/ReadEdition.tsx`): Fresh-first-
  Stationenraster mit Frische-Punkt und getrenntem, eingeklappten Abschnitt
  „Ältere / geschlossene Meldungen“; Antwortkarte zählt nur frische Preise;
  Gültigkeitsgründe der Prognose werden einzeln benannt statt pauschal
  „Modellstand veraltet“; der Tagesstreifen zeigt `day_min`/`day_max` und
  `last_reported_price`. Darstellungslogik geteilt und getestet
  (`web/src/rp2/readModel.ts`).
- **Abhängigkeiten** (Sammelaktualisierung, Dependabot): pandas ≥ 3.1.1
  (analysis/engine), tzdata ≥ 2026.6, holidays ≥ 0.109, pytest ≥ 9.2.0,
  ruff ≥ 0.17.6, react/react-dom 19.3.1, tailwindcss/@tailwindcss/vite
  4.3.5, @types/node 26.6.11, @types/react 19.3.3.
- **Test-Robustheit:** `test_e2e_demo.py::test_selection_liefert_delta_mit_konfidenzintervall`
  verlangte strikt `ci_lo ≤ δ̂ ≤ ci_hi` — ein Theorem, das das
  Perzentil-Bootstrap-KI (Interpolation zwischen Ordnungsstatistiken auf
  einem 0,0005-ct-Gitter) nicht garantiert; der Demobestand ankert am
  Wandkalender, also war das ein Kalenderzufall, der auf der CI-Linie
  unter Python 3.12 riss. Assertion jetzt: KI deckt δ̂ auf ±5 · 10⁻³ ct ab
  (zehn Gitterstufen) — O16-Intent („Werte statt null“) bleibt, die
  Kalenderflakiness ist weg.
- **Implementierungs-Audit der Leseausgabe (Nachbesserung zu 0.88.0):**
  - Der NAS-Rückwechsel schrieb `tankapp.fuel`/`tankapp.city`/`tankapp.liters` —
    Keys, die in der Vollversion nirgends gelesen werden (die Vollversion
    nutzt `tankapp.v2.*`; Tankmengen kommen aus dem Profil). Jetzt
    `tankapp.v2.fuel`/`tankapp.v2.city` mit deren Semantik (Stadtname als
    Wert). Das e2e prüft diese Keys.
  - Das Prognose-Panel zeigte `points` ungefiltert; die geprüfte Teilmenge
    (24-h-Horizont, Quantil-Ordnung) floss nur in `summary`, das nirgends
    gerendert wird. Der Server liefert jetzt ausschließlich validierte,
    zeitsortierte Punkte — was angezeigt wird, ist was geprüft wurde.
  - Ein gültiger, aber leerer Cache (`forecasts: []`) wurde als „Kein
    Prognose-Cache … Reboot“ mit 503 gemeldet; jetzt 200 mit
    `available: false` und eigener, zutreffender Aussage (Health und
    Forecasts sind konsistent).
  - Uhrentripper in die Zukunft (> 2 Min): `age_minutes` liefert `None`
    (unbekannt) statt 0.0 — eine Meldung in der Zukunft wirkt nie frischer
    als belegt. Kleine Abweichungen bis 2 Min bleiben „gerade eben“.
  - Tages-Extrema `day_min`/`day_max` beziehen sich jetzt strikt auf den
    heutigen Tag; die Slot-24-Meldung (Mitternachtsstunde) bleibt im
    Streifen und in der letzten Meldung, nicht in den Tages-Extrema.
  - `/api/v1/forecasts` und `/api/v1/health`: negative `age_hours` bei
    Zukunfts-`generated_at` geklemmt.
  - `install_read_edition`: nach einem Deploy bleiben nur die aktuelle und
    die vorherige Bundle-Generation liegen (vorher: unbegrenztes Wachstum
    der Chunks).

## [0.87.0] – 2026-12-04

**Feinschliff Phase 2: Horizontabhängige Niveau-Drift-Unsicherheit**

Der adaptive Anker misst das Niveau am Cutoff; seine **Wanderung** über die
nächsten Stunden fehlte in den niveau-bereinigten Residuen. Im 28-Tage-
Holdout (Frankfurt/E10, 02.–29.11.2026) senkte Modell B Bias und MAE auf
allen primären Horizonten, verlor aber bei +6 h Überdeckung (PICP95 64,10 →
61,54 %, `sharpness95` 16,54 → 16,12 ct/L). Seit 0.87.0 trägt jeder
Bootstrap-Pfad eine horizontabhängige Drift-Störung
`δ_b(h) = ε_b · σ̂_ΔL · min(1, sqrt(max(0, h − 1) / 5))`:

- **Schätzung.** `level_drift_sigma` misst robust (MAD der
  Sechs-Stunden-Änderungen des Niveau-Zustands, nur innerhalb eines lokalen
  Kalendertags, normal-äquivalent skaliert) und kappt auf `[0,4; 2,5] ct/L`;
  das Ergebnis steht je Kern im Artefakt
  (`market_drift.level_drift_sigma_eur`) samt `applied`, `raw_eur`, `n_pairs`,
  `clipped` und `reason`; ohne belastbare Schätzung bleibt der Baustein aus
  (`applied = false`), statt eine Streuung zu raten.
- **Projektion.** Solange der Baustein wirkt, ist die Schlüssel-Deduplizierung
  der 12-Uhr-Projektion (B15) abgeschaltet: Die Störung ist je Pfad
  verschieden, die Dedup setzt aber bitgleiche Zeilen je Tageszug-Schlüssel
  voraus und würde die Streuung einer Gruppe auf einen Pfad zusammenfalten.
  Ohne Drift dedupliziert die Projektion unverändert (bitgleich, Test). Preis
  ist Laufzeit (2000 Pfade, 168 h: 0,71 s → 1,69 s je Prognose); eine
  vektorisierte PAVA wäre ein eigener Schritt.
- **Ziehung.** Antithetisch (`±z`) und je Zeitpunkt median-zentriert, über
  `SeedSequence([seed, hours, LEVEL_DRIFT_SALT])` ableitbar — der
  Marktgleichlauf über Stationen (A11) und `shared_draws` bleiben erhalten.
- **Sättigung ab +6 h.** Der Baustein wächst bis +6 h mit `sqrt((h−1)/5)` und
  bleibt danach auf `σ̂_ΔL` stehen. Eine `sqrt(h)`-Fortschreibung darüber
  hinaus ist wieder verworfen: unbelegt, und sie bläht die lange Hülle messbar
  auf (synthetischer 28-Tage-Holdout, gesättigt gegen fortgeschrieben:
  `sharpness95` +72 h 15,04 → 23,01 ct/L, WIS 1,42 → 1,59, PICP95 96,0 →
  98,7 % bei Ziel 95 %). Die Mehr-Tages-Unsicherheit trägt bereits der
  gezogene Tagesniveau-Offset.
- **Wirkung.** Null bei `h ≤ 1 h` (die +1-h-Schärfe bleibt bitgleich), halbe
  Varianz bei +3 h, `σ̂_ΔL` ab +6 h. Der Baustein wirkt **nur** auf die
  Pfade: `q50_raw` ist bitgleich, damit der halbierte Bias erhalten bleibt; der
  veröffentlichte `q50` läuft durch die 12-Uhr-Projektion und kann dort um bis
  zu ~0,6 ct/L (Median ~0,1) wandern, weil eine breitere Verteilung häufiger
  gepoolt wird — im gepaarten A/B-Lauf bleiben Bias und MAE praktisch
  unberührt (+6 h Bias −2,09 → −0,99 ct/L, MAE 3,92 → 1,82) bei PICP95 94,1 →
  100 % und `sharpness95` 14,26 → 14,99 ct/L. Angewandt **vor**
  Pfad-Projektion, Quantil-Ordnung und Kalibrierung.
- **Rückwärtsvertrag.** Legacy-Modus und Altartefakte ohne das neue Feld
  prognostizieren bitgleich (`tests/test_b0_invariance.py` unverändert).
  Tests und Beleg: `tests/test_level_decoupling.py`,
  [LEVEL-ENTKOPPLUNG](../referenz/LEVEL-ENTKOPPLUNG.md#niveau-drift-unsicherheit-über-den-horizont).
  Der Abnahme-Lauf auf echten NAS-Daten steht aus (ausstehender
  Betriebsnachweis, [LUECKEN](../planung/LUECKEN.md#ausstehender-betriebsnachweis)).

- **Cache und Kohorte.** Backtest-Cache-Schema 7 verwirft Schema-6-Berichte:
  Die Verteilung ändert sich, ohne dass Kern, Config oder Fingerabdruck-Spalten
  anders wären — ein alter Bericht wäre eine Kurve aus einem anderen
  Verteilungsvertrag. `model_contract_id` bleibt unverändert; die Drift-Streuung
  ist (noch) kein Teil der Kohorten-ID, deshalb steht die M7-Evidenz vor
  0.87.0 in derselben Kohorte (bewusste Grenze, siehe
  [LUECKEN](../planung/LUECKEN.md#bewusste-grenzen)).
- **Repo-Hygiene.** Die versehentlich eingecheckte Datei `-` im
  Repository-Root (JSON-Bericht eines Werkzeuglaufs) ist entfernt.

## [0.86.0] – 2026-12-01

**Phase 3: Signierte Ersparnis + erreichbares Fenster-Quantil + kohortenreine Verträge**

Drei Arbeitspakete sowie eine Korrektur der Regime-Datenqualitätsdiagnose:

- **Regime-Monitor — Poll-Zeitpunkt statt Rasterpunkt.** Die 12-Uhr-Diagnose vergleicht tatsächliche Beobachtungszeitpunkte, damit eine Messung um 12:00:02 nicht als 12:05-Preissprung falsch sperrt. Die Schutzkette bleibt aktiv, unklare Zeit-Herkunft bricht den Fit ab; Backtest-Cache-Schema 6 berechnet alte Diagnosen neu.

- **WP1 — Signierte Ersparnis.** `app/pside.expected_net_saving` (arithmetisches Mittel, ohne Kappung) neben `expected_saving` (Median, bei 0 gekappt); `app/decision_policy.worst_case_saving` und `risk_adjusted_saving` verlieren ihre `max(0, …)`-Kappung und dürfen negativ werden (Warteverlust statt 0 €); `policy_summary` + Snapshot tragen `expected_net_saving_eur` und `reachable_quantile`; das ungünstige Quantil wird zusätzlich direkt in `worst_case_saving_ct_per_liter` ausgewiesen.
- **WP2 — Erreichbares Fenster-Quantil.** `engine/probabilities.block_quantile`/`sliding_block_quantile` und `engine/timeblocks.REACHABLE_QUANTILES=(0.25,0.50)` ergänzen das ex-post-Minimum um das 25-%-Perzentil/Median **innerhalb** des 2-h-Fensters; `app/model_jobs._draws` publiziert `quantile_25/50` + `sliding_q25/q50` (kompatibel: Altveröffentlichungen fallen auf Minimum zurück); die produktive Entscheidung lehnt Quantil-Anfragen ab, weil das Settlement das Minimum-Ereignis bewertet und kein Real-Backtest vorliegt; `data-tools/ab_policy_backtest.py` vergleicht prognostizierte Größen auf denselben Pfaden; sein exploratives Zeilen-Bootstrap ist kein Real-Backtest und begründet keine Übernahme.
- **WP2 — Isolierter Policy-Replay.** `data-tools/paired_policy_replay.py` vergleicht Minimum, q25, Median und die frühere Risikokappung auf einer Veröffentlichung pro Ursprung mit zeitlich ausführbarer simulierter Kaufregel und Tagesblock-Konfidenzintervallen. Er schreibt keine Gate-Evidenz und schaltet keine Policy frei; echte NAS-Daten und die Abnahme des Quantil-Ereignisvertrags stehen aus.
- **WP3 — Kohortenreine Verträge.** `level_anchor` (adaptive/legacy, seit 0.85.0) wird Teil von `model_contract_id` und `model_contracts` (`+level_anchor=…`); Alt-Artefakte ohne Feld → `unknown`-Kohorte (nie belegt), damit eine vor 0.85.0 gemessene M7-Freigabe keinen adaptiven Lauf öffnet. Alte Frühkalibrierung und Replay-Abrechnungen ohne die aktuellen Evidenzverträge öffnen das Gate nicht und müssen bei Bedarf neu berechnet werden.

## [0.85.0] – 2026-12-01

**Phase 2: Tagesform und Preisniveau entkoppelt**

Tagesform `g(s)` und Niveau `ΔL_t` werden getrennt geschätzt. Das Niveau ist
ab jetzt eine **Messung**, die sofort am Cutoff wirkt (auch im laufenden
Mittagssegment, `steps == 0`), statt einer Tagesgröße mit einem Tag Verzug.
Belegt und abgenommen in
[LEVEL-ENTKOPPLUNG](../referenz/LEVEL-ENTKOPPLUNG.md) und
[AB-NIVEAU](../referenz/AB-NIVEAU.md).

- **Adaptives Niveau.** Huber-gedämpftes EWMA (45 min Halbwertszeit,
  Zeitlücken-Gewicht) über die profilbereinigten Residuen der letzten 72 h,
  robust geseedet, mit Alters-Decay (180 min Halbwertszeit) und
  Plausibilitätsdeckel ±30 ct/L. Unter 1 ct/L gilt das Niveau als Rauschen.
- **Mittagssprung-Schutz.** Beobachtungen zwischen 12:00 und 13:30 Uhr Ortszeit
  wiegen bei der Zustandsbildung 35 % — eine einzelne 12-Uhr-Spitze wird nicht
  als dauerhafter Niveauwechsel fortgeschrieben.
- **AR(2) und Block-Bootstrap auf niveau-bereinigten Residuen.** Der
  AR(2)-Zustand trägt den Niveauversatz nicht mehr ein zweites Mal; die
  Unsicherheit über das künftige Tagesniveau steckt in einem eigenen,
  ziehungsgewichtet zentrierten und auf ±9 ct begrenzten Baustein
  (`level_offsets_eur`).
- **Startanker der 12-Uhr-Projektion.** Der erste veröffentlichte Punkt wird
  beim Poolen einer späteren Anhebung nicht mehr mit angehoben
  (`Config.anchor_projection`, Standard `True`).
- **PIT-sauberer Conformal-Split.** `assess_early` trennt jetzt dreifach
  zeitlich (Isotonic-Kurve auf der früheren Lernhälfte, Conformal-Quantil auf
  der späteren, Prüfmenge nur für die Abdeckung). Das frühere Quantil saß auf
  denselben Zeilen wie die Kurve; die Abdeckung war dadurch zu optimistisch.
- **A/B-Backtest.** Neues Werkzeug `data-tools/ab_backtest.py` vergleicht
  Referenz (frühere Tages-Lücke, Projektion ohne Anker) und neues Modell
  gepaart auf denselben Ursprüngen — mit point-in-time-Label für sichtbare
  Niveauwechsel, Block-Bootstrap-Konfidenzintervallen, WIS, PICP95,
  sharpness, Brier, Ersparnis und Regret; Markdown- und JSON-Bericht.
  Ergebnis auf dem synthetischen Testmarkt: Modell B wird Standard.
  Das Urteil kennt drei Zustände (`adopted`/`rejected`/`inconclusive`):
  Eine Stichprobe ohne sichtbaren Niveauwechsel meldet „ohne Aussage“ samt
  Abhilfe, statt fälschlich „nein“; PICP95 und Brier werden erst ab 50
  Punkten je Horizont abgenommen (bei 28 Punkten wäre ein Treffer 3,6 pp).
  `--holdout-days` steht deshalb auf 28. Für den Regelbetrieb: `--record-dir`
  schreibt datierte Berichte plus `ab_latest.json` (kompakter Status),
  `--strict` macht daraus einen Exit-Code für Timer, `--role observation`
  kennzeichnet den Lauf als wiederkehrende Beobachtung statt Abnahmeakt.
  Ein CI-Wächter (`tests/test_ab_guard.py`) hält den statistischen Kern fest.
- **Sichtbarkeit.** Die Modell-Parameter der Veröffentlichung tragen
  `level_anchor` und `level_anchor_eur` (Labor-Karten „Modell & Parameter“);
  das Artefakt führt `market_drift.level_anchor`. Ohne diese Felder wäre im
  Rückblick nicht zu sehen, welcher Modus gerechnet wurde.
- **Rückwärtsvertrag.** `Config.level_anchor="legacy"` plus
  `anchor_projection=False` fährt die Kette von vor 0.85.0 bitgleich weiter
  (Regressionsanker in `tests/test_b0_invariance.py`).

## [0.84.0] – 2026-12-01

**Phase 1: UX-Konsistenz, Chart-Semantik & Entschlackung der
Alltags-Oberfläche**

Fünf Arbeitspakete in der Web-Oberfläche; weder Prognosezahlen noch
Entscheidungsschwellen oder die Statistik-Engine ändern sich. Die
Nomenklatur folgt `docs/produkt/MICROCOPY.md`.

- **AP1 — Chart-Gate-Sync.** Die grüne Empfehlungs-Annotation
  (`Empf. …`) im Preisverlauf erscheint nur noch, wenn die Entscheidung
  freigegeben ist (`decision_ready === true`) **und** eine aktive Handlung
  mit gültigem Fenster vorliegt. Bei gesperrter Entscheidung oder
  `no_advice` bleibt ein neutrales „Modelliertes Preisfenster — keine
  Empfehlung“ oder das Fenster entfällt; „In dieser Zeit wird es nicht
  günstiger“ und der Diagramm-Block sind nicht mehr gleichzeitig grün.
  `comparisonView` der gesperrten Karte nennt nur noch Tatsachen.
- **AP2 — Semantik des Preisverlaufs.** Der Ist-Preis wird als
  Stufenlinie gezeichnet (diskrete Preisänderungen, keine Glättung).
  Lange unveränderte Preise („Preis unverändert“) und echte
  Meldungslücken („Datenlücke — keine Meldungen“) werden getrennt
  benannt; „Nachtruhe / keine Änderung“ entfällt. 12:00-Regelgrenzen,
  Median-Hilfslinie und Tiefpunkt-Pins liegen hinter einem
  `Details`-Schalter; die Standardansicht bleibt ruhig.
- **AP3 — Übersicht & Stationen entschlackt.** Die Hauptkarte zeigt genau
  fünf Kernelemente (Handlung/Status, Station mit Preisalter, Vorteil in
  € und ct/L, Zielzeitfenster, Route/Entfernung); interne Labor-Anker
  (`#lab-…`) werden nicht mehr verlinkt, „Details & Modell-Status im
  Labor“ bleibt. Die Stationenliste gruppiert frische, geöffnete
  Stationen vor veralteten/geschlossenen und nennt „Server-Netto“ jetzt
  **„Vorteil nach Fahrtkosten“**; der A-gegen-B-Vergleich liegt in einem
  aufklappbaren Detailbereich.
- **AP4 — Belege & Bilanz als eigener Bereich.** Belege und Tankbilanz
  sind aus den Einstellungen herausgelöst und über `?tab=belege`
  erreichbar (mobil hinter „Menü“, die untere Navigation bleibt
  „Übersicht · Stationen · Menü“). Die Einstellungen behalten „Fahrzeug &
  Tank“ und „Profile“. Ohne gespeicherten Tankstand steht „Unbekannt“
  mit optionaler Eingabe statt eines 50-%-Scheinwerts.
- **AP5 — Labor ohne Scheingenauigkeit.** Die Tages-Hochrechnung auf
  n=100 erscheint nur noch mit belastbarer positiver Tagesrate
  (`estimated_days_remaining > 0`); sonst bleibt ein neutraler Status
  ohne irreführende Resttage.

## [0.83.0] – 2026-12-01

**Phase 0: Messen statt raten — Niveaufehler-Diagnose, Hysterese-Kontext,
`no_advice` nach Ursache**

Drei Arbeitspakete, die der Fehlersuche an der Preisniveau-Prognose und der
Entscheidungstabelle erst eine belastbare Grundlage geben. Keine Prognosezahl
und keine Entscheidungsschwelle ändert sich.

- **WP1 — Vier-Stufen-Diagnose des Niveaufehlers.**
  `engine.models.predict(..., diagnostics=…)` liefert neu `level_stages`:
  `profile` (reines Slot-Median-Profil), `point_raw` (Punkt nach AR(2),
  Drift und Niveau-Lücke, unprojiziert), `q50_raw` (roher Bootstrap-Median
  vor Projektion/Kalibrierung) und `q50_final` (bitgleich `q50`), dazu
  `steps`, `level_shift`, `drift_eur_per_day`, `level_gap_eur` — Kopien
  und Nebenrechnungen derselben Prognose, auf der Stützmenge der
  Veröffentlichung maskiert. `data-tools/diagnose_level_gap.py` fährt
  damit einen point-in-time Walk-forward über einen Influx-Export
  (Ursprünge 08:30/12:30/15:30 Ortszeit, Horizonte +1/3/6/12 h und
  Abendfenster 18–20 Uhr) und weist Bias/MAE je Stufe aus — getrennt nach
  Tagen mit Niveauwechsel (≥ 3 ct/L gegen die 7 Vortage) und stabilen
  Tagen sowie nach aktuellem Mittagssegment (`steps == 0`) und
  Folgesegment; gemeinsame Stützmenge, Konsolentabelle + JSON, optional
  PIT-Kandidat je Tag wie der NAS-Lauf (`--calibration-days 21`). Wahrheit
  ist wie im Backtest nur ein **beobachteter** offener Preis
  (`observed`), nie der Forward-Fill der Engine.
  Methodik in [ANALYSE](../referenz/ANALYSE.md#niveaufehler-in-vier-stufen-phase-0-seit-0830),
  Aufruf in [DATENWERKZEUGE](../referenz/DATENWERKZEUGE.md#niveaufehler-diagnose-in-vier-stufen-phase-0-seit-0830).
  **Bisher nur gegen synthetische Reihen gefahren**
  ([LUECKEN](../planung/LUECKEN.md#ausstehender-betriebsnachweis)).
- **WP2 — Hysterese mit Kontext.** Die „vorige Aktion“ des Haltebereichs
  (`app/decision_policy.py::hysteresis`, 0,50 €) kam aus dem letzten
  Snapshot der Episode — unabhängig von Station und Sorte. Ein Wechsel
  Alpha → Beta erbte so den Haltezustand der anderen Station.
  `app/decide.py::_previous_recommendation_action` liest jetzt nur
  Snapshots derselben Station, desselben Kraftstoffs und — wenn beide
  Seiten eines nennen — desselben Profils (`profile_id`, optionaler
  Anfrageparameter); ohne passenden Vorgänger ist `hysteresis.applied =
  false`. Dieselbe Profilregel gilt beim Kollabieren im Tagebuch
  (`_same_advice`): zwei verschiedene benannte Profile sind zwei Aussagen.
  Vier Tests decken Stations-, Sorten- und Profilwechsel sowie
  einen gemischten Store ab ([API](../referenz/API.md#decide-b4-primär)).
- **WP3 — `no_advice` ist eine Summe, keine Ursache.** Ledger-Schema
  **8**: Snapshots tragen `decline_code` (`quality_gate`, `no_anchor`,
  `no_forecast`, `no_window`, `gray_zone`; nur bei `action = no_advice`),
  `blocking_reasons` (gebrochene Glieder der Freigabekette zum
  Entscheidungszeitpunkt; `[]` = frei, `null` = Altbestand) und
  `profile_id`. Die Migration v7 → v8 ordnet Altbestand nur bei
  eindeutigem `decline_reason`-Textanker zu, sonst `unknown` — nichts
  wird geraten; sie ist idempotent. `compute_advice_stats` liefert über
  die abgerechneten Snapshots (dieselbe Grundgesamtheit und dasselbe
  Fenster wie die Void-Liste) `no_advice_reason_counts`/`_all` — die
  Summe `no_advice_n` ist exakt `void_reason_counts.no_advice` — sowie
  `release_block_counts`/`_all`, `release_blocked_n`,
  `release_block_unknown_n`; das Settlement bucht unverändert
  `void_reason = no_advice`. Das Advice-Tagebuch (`/api/v1/advice/diary`)
  nennt den Code je Zeile als `decline_code`. Labor-Kachel „Gate-Status &
  Pipeline“: die Zeile `no_advice` nennt die Ursachen in Kurzform
  ([ANALYSE](../referenz/ANALYSE.md#gate-kohorte-abrechnung-und-void-gründe-ap4),
  [API](../referenz/API.md#stats-summary-b4-markt-und-advice)).
- **Tests/Doku:** `tests/test_diagnose_level_gap.py` (Stufe 4 bitgleich
  `q50`, point-in-time, Forward-Fill nie Wahrheit, PIT-Kurve wirkt nur in
  Stufe 4, Flags, gemeinsame Stützmenge, CLI), zwei
  Engine-Tests in `tests/test_models.py` (Diagnose ändert die Prognose
  nicht, alle drei Kerne), fünf Tests in `tests/test_decide_tank.py`
  und vier in `tests/test_advice_void_diagnosis.py` (Schema 8,
  Migration); Schema-Pins auf 8. [PRUEFSTAENDE](../entwicklung/PRUEFSTAENDE.md)
  führt den Legacy-Audit-Bericht als Stichtagsbericht zu 0.82.0.

## [0.82.0] – 2026-11-30

**Legacy-Audit Phase 2: Altlasten entfernt, Altdokumentation begradigt**

Inventur mit Belegen in [LEGACY-AUDIT-REPORT](../planung/LEGACY-AUDIT-REPORT.md)
(Phase 1, Nachprüfung mit zweiter Methode), Freigabe durch den Maintainer
am 30.11.2026. Phase 2 setzt die freigegebenen Klassen A1–A5, B und die
Nebenbefunde um; die Schutzliste (C) bleibt unangetastet.

- **A1 — 18 Python-Symbole ohne jede Referenz entfernt:**
  `CALIBRATION_SOURCES`, `calibration_context_key`, `publication_forecasts_dir`,
  `GATE_STAGES`, `gate_stage_note`, `public_context`, `STATUSES`,
  `_next_phase`, `MIN_FOLDS_PER_SLICE`, `gate_targets`, `stage_for_n`,
  `_active_elsewhere_net_eur`, `_step_p`, `ABORT_STALE_SECONDS`,
  `load_poll_set`, `CHEAP_BRANDS`, `STATIONS_KEEP`, `block_keys`.
- **A2 — M7-Archiv entfernt, weil nie verdrahtet.** `app/m7_release.py`
  (0.70.0) konnte Einträge bauen, anhängen und lesen, hatte aber keinen
  Produktions-Aufrufer — nur zwei Tests. Modul und Tests sind weg;
  [Engine](../referenz/ENGINE.md#entscheidungsfreigabe-als-produkt-blocker-a5m7-seit-0700),
  [TODO](../planung/TODO.md) und
  [LUECKEN](../planung/LUECKEN.md#bewusste-grenzen) sagen jetzt offen, dass es
  den Schreibpfad `runtime/m7/archive.jsonl` nie gab. Die Sperre selbst
  (`decision_ready=false` unter n < 100 je Kohorte) ist unberührt.
- **A2 — Stabilitätsabschlag: Berechnung entfernt, Vertrag bleibt.**
  `price_stability`, `effective_price`, `closed_night_outlier_mask` (und der
  interne `price_phases`) waren nur von Tests gerufen; `LiveData.stations()`
  liefert kein `stability`, der Abschlag war in Produktion stets 0. Entfernt.
  `closing_buffer_status` und `stability_discount_eur` bleiben, ebenso die
  API-Felder `stability` (derzeit `null`), `risk_discount_eur` (0,0) und
  `effective_net_eur` (= `net_eur`) — jetzt in
  [API](../referenz/API.md#decide-b4-primär) dokumentiert. Nachtrag bei 0.79.0.
- **A3 — acht Test-Shims aus dem Produktionscode entfernt:**
  `run_tasks`, `overview_etag`, `window_p`, `read_unsynced`, `spans_break`,
  `seasonal_scale`, `analysis_dir`, `law_floor_label`. Die Tests rufen die
  produktive Funktion (`ModelTaskPool` über `tests/model_jobs_shim.py`,
  `read_etag`, `window_p_details`, `scan_unsynced`, `breaks_within`,
  `seasonal_scale_detail`, `analysis_path`). `cache_info()` bleibt als
  lock-sichere Diagnose (Schutzliste).
- **A4/A5 — Frontend und Config:** `GateStage` und
  `formatChartEuros`/`Percent`/`Time` (kein Import) entfernt;
  `TANKAPP_RATE_ANON_PER_MIN/DAY` aus beiden Playwright-Konfigurationen
  (Rate-Limit seit 0.12.0 ersatzlos entfernt).
- **B — Dokumentation:** [AGENTS](../../AGENTS.md) nennt die realen
  Formatter- und UI-Pfade; [MICROCOPY](../produkt/MICROCOPY.md) §1/§3/§4e/§6/§7
  (acht nicht existierende Formatter ersetzt, die verloren gegangenen
  Ratchet-Tests ehrlich benannt); [API](../referenz/API.md) vier tote
  GUI-Pfade, die fehlende Body-Variante `POST /api/v1/jobs/run` und die
  P3-Felder; [ANALYSE](../referenz/ANALYSE.md) drei, [QUALITAET](../entwicklung/QUALITAET.md)
  eine Stelle; 25 Code-/Test-Zitate auf vier nicht existierende Archiv-Berichte
  verweisen jetzt auf das [Archiv-Verzeichnis](../archiv/README.md); die
  nutzergewandte Fehlermeldung in `data-tools/export_influx.py` nennt die
  Anleitung in [BETRIEB](../betrieb/BETRIEB.md#legacy-punkte-ohne-station_id-namens-zwillinge);
  fünf „CI prüft 3.11“-Aussagen korrigiert (Matrix ist 3.12-only); Dockerfile-
  Kommentar zu `tzdata`; [DATENWERKZEUGE](../referenz/DATENWERKZEUGE.md) um
  `run_replay.py`, `ablation_missingness.py`, `ops_acceptance.py` ergänzt;
  `.dockerignore` ohne das seit 0.78.0 fehlende `sample`. Nachprüfung am
  selben Tag: vier weitere Nennungen von `web/src/components/ui.tsx`
  (DOKUMENTATION, KONZEPT, UI, LUECKEN) auf `components/ui/` korrigiert, der
  Fehlercode-Verweis in API.md löst sich von `web/src/data.ts`, und ANALYSE.md
  kennzeichnet die Regeln zur „günstigsten Stunde“ (`MIN_HEATMAP_*`) als
  Historie — sie stehen in keinem Code mehr.
- **Neue Aufgabe D2:** Die eigene GUI liest Stationsliste und Anker weiter
  über `GET /api/v1/stations`, obwohl die Route als veraltet markiert ist
  (`Sunset` 01.09.2027). Der Sunset bleibt, die Ablösung ist jetzt als
  [Aufgabe](../planung/TODO.md#d2-gui-von-der-als-veraltet-markierten-stationsroute-trennen)
  eingestellt; [API](../referenz/API.md#deprecation-alter-alltags-routen-b5-konzept-113)
  nennt die Einschränkung.
- **Nebenbefunde (Vulture):** `TANKAPP_STATIC_DIR` in
  [BETRIEB](../betrieb/BETRIEB.md) dokumentiert; die zwei toten Parameter
  `build_alarms(station_count=…)` und `build_report(fig_dir=…)` entfernt,
  vier Protokollparameter nur umbenannt (`_traceback`, `_cfg`, `_signum` ×2,
  `_newurl`). `current_price` in `rp2/fallback_gui.py` bleibt als
  dokumentierter Kompatibilitätsparameter; die elf Treffer in Tests sind
  Signaturparameter von Stubs und bleiben bewusst.
- **Formatierung:** `ruff format` über den vollen Baum — zehn Dateien
  außerhalb des CI-Pfads waren driftig; reine Formatierung, AST-gleich.

## [0.81.0] – 2026-11-29

**Kalibrierung per historischem Replay — vorläufige Stufe ab n = 30**

- **Replay wird Evidenz (A21-B5.4).** `app/replay_job.py` fährt die
  vorhandene Point-in-Time-Kette (`app/replay.py`: Fit → Bootstrap → PIT →
  Projektion → Veröffentlichung → Entscheidung) je lokalem Tag um
  `TANKAPP_DECISION_HOUR` und schreibt jeden abgerechneten Tag als
  `source="replay"` in `store["replay"]`. Abgerechnet wird mit derselben
  θ-Regel und derselben Gleichstandsregel wie im Live-Settlement; gemessen
  wird die **Tabellenaktion** (Shadow), nicht die gesperrte Anzeige.
  Das Gate zählt Live und Replay **gemeinsam**, weist die Aufteilung aber
  getrennt aus (`gate_n_live`, `gate_n_replay`, `replay_n`, `replay_days`).
  Tagebuch, Belege und 30-Tage-Zahlen bleiben Live — Replay erzeugt keine
  Episoden.
- **Zwei-Stufen-Gate.** `app/gate_context.py` definiert die Grenzen einmal
  (`GATE_EARLY_MIN_N = 30`, `GATE_FULL_MIN_N = 100`); `M7_MIN_RECOMMENDATIONS`
  leitet sich daraus ab. Stufe 1 `< 30` = `raw` (sammeln), Stufe 2
  `30–99` = `calibrated_early` (Isotonic + Conformal zeitgetrennt
  abgenommen, Freigabe ausdrücklich vorläufig), Stufe 3 `≥ 100` =
  `calibrated`. Ausgespielt wird weiter die Verteilungs-P — die Kurve ändert
  das **Urteil**, nicht die Zahl. Die vorläufige
  Stufe öffnet nur mit vollständigem Vertragskontext, vorhandenem
  Kalibrierungsartefakt und Punkt-Brier unter der besseren naiven Referenz
  bei |Bias| ≤ 10 pp.
- **Früh-Kalibrierung als Job (`run_calibration`).** `app/calibration_job.py`
  baut aus der Gate-Evidenz einer Kohorte Isotonic (PAVA) und
  Split-Conformal (`engine/conformal.py`), nimmt zeitlich getrennt ab
  (frühere zwei Drittel lernen, letztes Drittel prüfen) und speichert das
  Artefakt unter `store["calibration"][<context_key>]`. Zielabdeckung ist
  PICP ≥ 90 %; eine Verschlechterung des Brier auf der Prüfmenge lehnt ab
  (`rejected_validation`) und lässt die Stufe zu.
- **Labor-Knopf „Historie nachrechnen“.** `POST /api/lab/replay` mit
  `{"from_date": "2026-07-01"}` (oder `"2026-04-01"` bis zur Bodenkante der
  12-Uhr-Regel) startet den Job asynchron, meldet Fortschritt als
  „Tag 45/150 · …“ über `runtime/jobs/replay.progress.json` und läuft nach
  Abschluss automatisch in die Früh-Kalibrierung. Die Karte
  „Gate-Status & Pipeline“ zeigt neben „Tage bis n = 100“ die Stufe
  („Aktiv (vorläufig kalibriert · n=42/100)“), die Replay-Herkunft und zwei
  Startknöpfe; nach dem Lauf lädt die Seite die Kennzahlen neu.
- **CLS auf der Übersicht.** Der GUI-Build setzt `preload`-Verweise für die
  Inter-Schnitte und die Mono-Grundschrift (`web/vite.config.ts`,
  `preloadFonts`): Die Schriften kamen bisher erst nach der CSS-Ausgabe und
  setzten den Text nach dem ersten Malen neu — genau im Messfenster des
  Lighthouse-Budgets (CLS ≤ 0,1). Geladen wird dieselbe Schrift, nur früher;
  `font-display: swap` bleibt, ein unsichtbarer Text entsteht nicht.
- **Kleine Ehrlichkeiten nach der Nachprüfung.** `n ≥ 30` ohne Urteil heißt
  „Kalibrierung ausstehend (n=36)“ statt „Sammeln läuft (n=36/30)“. Die
  Allzeitbilanz (`n_all`, `brier_all`, `brier_all_by_source`) zählt Live und
  Replay gemeinsam; der A/B-Block der PIT-Kurve bleibt Live (sonst überdeckt
  ein historischer Block die rohe Seite), der Replay-Beitrag steht getrennt
  als `replay_brier`. „Tage bis n = 100“ schätzt aus der **Live**-Rate — ein
  Replay-Block ist Evidenz, keine Tagesrate. Erfolgreiche Folds räumen ihr
  Arbeitsverzeichnis (~8 MB je Tag) auf, gescheiterte bleiben zum Nachsehen.
  Der Abrechnungslauf prüft die Früh-Kalibrierung einmal je lokalem Tag neu,
  damit die vorläufige Stufe auch **ohne** Replay erreichbar ist. Jeder Lauf
  trägt seinen Bericht in `store["replay"]["runs"]`; Replay-Settlements und
  Läufe sind auf 500/50 gedeckelt, damit sie die 10-MB-Grenze des Stores
  nicht verschieben.
- **e10 `raw` bleibt ehrlich.** Der Replay erfindet keine Empfehlung: Tage
  ohne Tabellenaktion erscheinen in `skip_reasons` **und** mit ihrem
  `decline_reason` in `decline_reasons` — der Laufbericht trennt „Modellgüte
  außerhalb Toleranz“ (`quality_gate`) von „keine Daten“. Ein Lauf ohne
  InfluxDB-Zugang endet als `waiting` mit `influx_unavailable` statt als
  „fertig“.

## [0.80.0] – 2026-11-29

**Wochen-Heatmap liest wieder, Verläufe reichen 7 Tage, Lernphase wird erklärt**

- **Wochen-Heatmap (`Code: influx_read_failed`) behoben.** `app/data.py`
  aggregiert den 6–8-Wochen-Lesepfad jetzt serverseitig
  (`aggregateWindow(every: 1h, fn: mean, createEmpty: false)`, zuerst die
  Feld-Verengung auf `status`/Sorte, dann Mittelwert, dann Pivot). Vorher
  wurden Rohpunkte gezogen und in Python zur DoW×Stunde-Matrix verdichtet.
  Fehler tragen `error_detail` (Exception-Typ und bereinigte Meldung, ohne
  Token/Pfade) und werden als `logger.warning("heatmap_influx_error: …")`
  protokolliert; `diagnostics.rows_scanned` und
  `diagnostics.aggregate_window` stehen in der Antwort. Ein leerer
  `station_id`-Filter fasst wie dokumentiert alle konfigurierten Stationen
  der Sorte zusammen (`used_stations` zählt dann keine Einzelstation).
- **„7 Tage“ im Preisverlauf zeigt 7 Tage.** Die Horizont-Umschaltung lädt
  den Ist-Verlauf über 72 h bzw. 168 h (`/api/v1/series`), begrenzt die
  Prognose auf 24/48 h ab „jetzt“ und meldet Ladezustand und Fehlercode
  sichtbar. „Jetzt“, 12:00-Marken je sichtbarem Tag und das
  Empfehlungsfenster sitzen exakt; Lücken über 6 h werden benannt.
- **Lernphase statt „kaum einschätzbar“.** Die Entscheidungskarte nennt
  „Lernphase · Roh-Prognose“ mit einem Satz zum ct/L-Vorteil gegenüber jetzt
  und dem Kalibrierungsstand (`n / 100`). „Details & Modell-Status im Labor“
  führt zu `?tab=labor#lab-calibration`; `#lab-status` und `#lab-heatmap`
  sind aus „Warum?“ verlinkt.
- **Kalibrierungs-Chart adaptiv.** Unter 40 Beobachtungen vier Quartil-Bins
  statt zehn 10-%-Bins (stichprobengewichtet), jedes Datenlabel mit
  `n=<Anzahl>`. Die Zuordnung läuft über die Wahrscheinlichkeitsposition,
  nicht über den Array-Index — der Server überspringt leere Bins, bei n = 13
  kommen also 4–6 statt zehn an. Unter 30 Beobachtungen nennt der **Subtitle**
  „Vorläufige Kurve (n=…) — stabilisiert sich ab ca. 30–50 Tagen.“
- **Lab-Diagnose „Gate-Status & Pipeline“.** Zeigt letzten Abrechnungs- und
  Kalibrierungslauf, Resttage bis `n = 100` (aus der Ledger-Rate, ohne Rate
  ohne Termin), die Void-Gründe (`void_reason_counts`) und die Einordnung,
  dass PICP 77,8 % im `raw`-Modus der erwartete Zwischenstand ist. Kohorte,
  Takt der Jobs und Void-Codes sind in
  [ANALYSE.md](../referenz/ANALYSE.md#gate-kohorte-abrechnung-und-void-gründe-ap4)
  dokumentiert.

## [0.79.0] – 2026-11-28

**Preisrealismus, Begründungscodes und Feiertagshinweise**

- **Schließende Stationen werden herabgestuft, nicht gelöscht.** Eine Station,
  die bald schließt, bleibt in den Alternativen sichtbar, sortiert nach hinten
  und trägt `closing_soon`. Die Entscheidung wählt sie nicht mehr aus.
- **Stabilitätsabschlag (höchstens 1 ct/L).** Stationen mit stabilem Preisverlauf
  bekommen einen kleinen Abschlag auf den Netto-Preis (`stability`,
  `risk_discount_eur`, `effective_net_eur`). Ohne Daten gibt es keinen Abschlag;
  der Status ist „unknown“ oder „insufficient“.
- **Begründungscodes.** Entscheidungen liefern `reason_codes` (z. B.
  `EVENING_DROP_EXPECTED`, `UPWARD_MARKET_DRIFT`, `LOW_TANK_RESERVE`,
  `DETOUR_UNFAVORABLE`, `CLOSING_SOON_FILTERED`, `HYSTERESIS_HOLD`). Push und
  Web zeigen dieselben Texte.
- **Haltebereich statt Hysterese.** Der Nutzertext heißt jetzt „Haltebereich“;
  „no_advice“ zählt nicht als Haltezustand.
- **Reserve-Regel.** Ist der Tank knapp, greift die Reserve-Physik auch bei
  „wait“ und „refuel_now“.
- **Nachtrag 0.82.0 zum Stabilitätsabschlag:** Die Kennzahl hinter dem
  Abschlag wurde nie in den Live-Pfad verdrahtet — `stability` war in
  Produktion stets `null`, der Abschlag stets 0. Die Berechnungsfunktionen
  sind mit 0.82.0 entfernt; `closing_buffer_status`,
  `stability_discount_eur` und die API-Felder bleiben (siehe 0.82.0).
- **Feiertags- und Brückentagshinweise.** `calendar_hints` nutzt das Bundesland
  der Stadt (Standard HE) und weist auf Brückentage in den nächsten 7 Tagen hin.

## [0.78.0] – 2026-11-28

**Eine Oberfläche, zwei Ansichten weniger — und ein Startbildschirm, der sich
auf das Urteil beschränkt**

- **Der Konzept-Einstieg ist entfernt.** `/?konzept=1`, `web/src/concept/`
  samt Tests und die Vorlagen-Demo sind gelöscht; `web/src/main.tsx` mountet
  nur noch `<Dashboard />`. Es gibt genau **eine** Oberfläche. `AGENTS.md`
  beschreibt das als Regel („eine Oberfläche“); `docs/produkt/GUI-VORLAGEN.md`
  führt die übernommenen Leitplanken.
- **„Ich“ ist in „Einstellungen“ aufgegangen.** Fahrzeug, Belege und
  Bilanz sowie App-Kontext stehen in **einer** Ansicht; die Buchhaltung
  liegt hinter „Belege und Bilanz“ (ein `<details>`, kein eigener Tab). Die
  Belegliste und die Bilanz werden erst geladen, wenn der Bereich offen ist
  — kein Poll für eine Fläche, die niemand sieht. Die Einstiege
  „Stationen → Buchen“ und „Übersicht ohne Live-Preis“ öffnen das Blatt.
  `?tab=ich` bleibt als Alias gültig und landet auf „Einstellungen“
  („Einstellungen → Belege und Bilanz → Tanken erfassen“).
- **Startseite nach Ebenen.** Die Übersicht zeigt oben die Urteilskarte mit
  **einer** großen Zahl, darunter den gemeinsamen Chart-Rahmen
  („3 Tage zurück“ | „Heute“ | „Woche“) und die Top-5-Tabelle — sortiert
  nach dem, was die Tankmenge real kostet (Regalpreis plus Umwegkosten),
  jede Zeile am Bestpreis der ersten gemessen. Ein Knopf
  „Alle X Stationen & Karte anzeigen“ führt in die Stationen; Herleitung
  und Quellen stehen im eingeklappten „Warum & Rechenweg“.
- **Stationen und Labor trennen Karte von Methode.** Die Modell-Interna
  (AGW-Erklärungen, Quellsätze) stehen in `<details>` bzw. im
  Erklär-Sheet; im Labor stehen Wochen-Heatmap, Trefferquote/Kalibrierung
  und Stations-Pool als eigene Karten mit höchstens drei großen Zahlen
  oben, die Methodik liegt hinter „Warum & Rechenweg“.
- **Engine: überlappende Zwei-Stunden-Fenster.** Die Startzeiten laufen im
  Stundenraster (Schritt 60, Fenster 120). Eine Delle zwischen 11:30 und
  12:30 wird damit nicht mehr an der Stundengrenze zerschnitten; das
  JSON-Schema (`block_starts`, `minima (B, n_blocks)`) und die Verträge von
  pside, Settlement, Backtest-Cache und `model_contracts` bleiben
  unverändert.
- **Regime-Verkürzung deckelt die Halbwertszeit.** Bei aktivem
  `regime_notice` begrenzt der Live-Pfad `exp_block_weights` auf
  `min(halbwertszeit, 7,0)` Tage — die Verkürzung verändert keine
  Fensterliste, nur das Gewicht der Beobachtung.
- **Abhängigkeiten.** pandas ≥ 3.1,< 4 · numpy ≥ 2.5.4,< 3 · ruff ≥ 0.17.2
  · holidays ≥ 0.107 · tzdata ≥ 2026.5 · framer-motion ^14 (ungenutzt im
  Code). Dependabot-Vorschläge #249–#263 sind damit eingearbeitet.

## [0.77.0] – 2026-11-28

**Labor zeigt die Beweise zuerst, Regime-Verkürzung wird eine eigene Kohorte**

- **Labor zweistufig.** Wochen-Heatmap, „Trefferquote und Kalibrierung“
  (Zählung als Satz, Trefferquote, Brier-Score, Zahl der bewerteten
  Empfehlungen, Reliability-Balken) und der Stations-Pool stehen oben und
  ohne Klick. Das Prognose-Tagebuch, die Prognosekurve und der Rechenweg
  liegen hinter „Warum & Rechenweg“; die Zählung erscheint dort nicht
  erneut, Block 1 schlüsselt sie nur auf. `?section=…` öffnet den Rahmen
  automatisch. Damit fallen die frühere „Heatmap nur hinter dem Tipp“-Regel
  und der Ratchet gegen „Reliability“ weg — beides war seit 0.76.0 nicht mehr
  wahr.
- **Regime-Verkürzung als eigene M7-Kohorte (A21-B5.1).** Jede
  Veröffentlichung trägt ihren wirksamen `bootstrap_mode` (`default` |
  `regime_short`). Die Vertrags-ID lautet jetzt
  `{kind}+day_pair=…+shared=…+bootstrap=…`. Zuvor landete ein mit sieben
  Tagen gezogener Regime-Lauf in derselben M7-Statistik wie der
  Standardlauf, obwohl seine Pfadverteilung eine andere ist. Altbestände
  ohne Feld bilden `unknown` und öffnen nichts rückwirkend. Der Bootstrap-
  Modus ist eine **Kohortengrenze**, kein Freigabegrund: Ein älteres, aber
  gültiges Artefakt bleibt freigabefähig.
- **Replay weist den gemessenen Modus aus.** Der Fold-Vertrag kommt aus der
  tatsächlichen Veröffentlichung des Laufs; gemischte Modi im selben Fold
  werden als Fehler markiert statt gemittelt.
- **Doku-Korrekturen.** `engine/probabilities.py` behauptet nicht mehr, die
  gleitenden Fenster seien unveröffentlicht; `engine/models.py` nennt
  `profile_ar2` als produktiven Default und `harmonic_ar2` als
  experimentellen Vergleich. `UI.md` beschreibt den zweistufigen Laboraufbau
  statt der alten Drei-Block-Regel. `ENGINE.md`, `API.md`, `LUECKEN.md` und
  `MICROCOPY.md` führen den Bootstrap-Modus.
- **Regressionen.** Neue Unit-Tests für die Kohortentrennung
  (`test_regime_bootstrap_is_its_own_gate_cohort`), den Modus-Vergleich
  (`test_bootstrap_mode_reads_the_effective_half_life_against_the_base`) und
  die Labor-Anordnung (Beweise offen, drei Fragen zugeklappt, Zählung genau
  einmal, fehlende Kennzahl als `—`).

## [0.76.0] – 2026-11-27

**Frischer Preis-Atlas, aufgeräumte Navigation und InfluxDB-Readiness**

- **`/decide`: bis zu fünf Alternativen.** Das Limit zählt fünf zusätzliche
  Stationen neben der Bezugsstation; die bestehende Kandidatenregel
  (aktueller Preis, sonst markierter letzter Preis) und Sortierung nach
  `net_eur` bleiben erhalten. Jede Alternative trägt `price_fresh`, der
  verwendete Anker `ref_price_fresh`.
- **Atlas-Netto ist an den sichtbaren Anker gebunden.** Die Referenzfolge ist
  ausgewählt → erste angeheftete → nächste Station, jeweils mit frischem
  Preis. Die Referenz-ID geht als `station_id` in den Stations-Overview.
  Karte, Liste und A-gegen-B zeigen Server-Netto nur, wenn `primary.station.id`
  dazu passt und `ref_price_fresh` wahr ist; sonst bleibt es beim
  Preisvergleich ohne Umweg. Veraltete Alternativpreise sind sichtbar als
  „Serverpreis nicht frisch“ markiert.
- **Navigation 2+1.** Übersicht und Stationen sind die Alltagsbereiche;
  Labor, System, Einstellungen und Glossar liegen hinter „Mehr“ (mobil) bzw.
  in der Studio-Gruppe (Desktop). Alte `?tab=woche`-/`?tab=week`-Links führen
  zur Übersicht, `?tab=ich` zu Einstellungen. `windows_week` bleibt für
  kompatible API-Clients erhalten, ist aber keine sichtbare Woche-Seite.
- **InfluxDB-Readiness vor frühen Reads.** Modell-Refresh und Netzwerk-Prewarm
  prüfen `/health` ohne Token und warten höchstens 30 Sekunden, bevor sie
  Preise lesen. Der HTTP-Server startet unabhängig weiter; ein erfolgreicher
  Health-Check ersetzt nicht die anschließende Bucket-/Token-Leseprüfung.
- **Verträge und Regressionen.** Die API-Referenz dokumentiert
  `station_id`, das Fünfer-Limit und beide Frischefelder. Unit- und
  Browser-Tests sichern Referenzbindung, Frischeanzeige, Legacy-Routen,
  Prewarm-Reihenfolge und begrenzte Health-Retries.

## [0.75.0] – 2026-10-05

**UX-Neuentwurf, Batch 3 — kompakte mobile Kopfzeile (C13)**
([Planung](../archiv/UX-NEUENTWURF.md) §13; Freigabe vom 05.10.2026).

- **Eine kompakte Zeile unter 1280 px.** Marke, Stadt/Kraftstoff und ein
  vorhandener Alarmstatus bleiben in der Kopfzeile. Der Orts-/Kraftstoff-Chip
  öffnet die Auswahl weiterhin direkt; Profilwechsel, Profilverwaltung,
  Teilen und Aktualisieren liegen im benannten Blatt „Profil und Aktionen“.
  Ab 1280 px bleiben alle Steuerungen direkt sichtbar. Keine Funktion und
  kein API-Vertrag entfällt.
- **320 × 720 geprüft.** Die Kopfzeile bleibt höchstens 80 px hoch; im
  Prüfraster sind „Demostadt“ und „E10“ vollständig sichtbar und die Antwort-
  Überschrift endet im ersten Viewport. Der Alarmstatus bleibt farblich
  markiert; die schmale Darstellung zeigt den Zähler und erhält den vollen
  Status-Text für Screenreader.
- **Interaktion und Abnahme.** Das Aktionsblatt hat benannte Bedienelemente,
  Fokusführung und Escape-Rückkehr; Profilverwaltung öffnet keinen
  verschachtelten Dialog. Desktop-, 390-px- und 320-px-E2E-Abnahmen ergänzen
  die vorhandenen Mobil-Ratchets.

## [0.74.0] – 2026-10-05

**UX-Neuentwurf, Batch 2 — Vertrauen neu: das Labor beantwortet drei Fragen**
([Planung](../archiv/UX-NEUENTWURF.md) §5, §10; Entscheidungen vom
05.10.2026).

- **Labor: drei Blöcke, sonst nichts.** Block 1 „Kann ich vertrauen?“ trägt
  **einen** Satz als Zählung („An 26 von 30 Tagen lag die Empfehlung richtig.“,
  kein Prozent) und darunter das filterbare Prognose-Tagebuch
  (Alle/Richtig/Daneben/Unentschieden/Nicht bewertbar). Block 2 „Wie gut ist
  die Prognose?“ zeigt eine Kurve (erwartet vs. echt, Blickweite 24 h/3/7 Tage)
  und einen Satz mit dem mittleren Fehler in ct/L. Block 3 „Wie rechnet die
  App?“ nennt drei Schritte in Alltagssprache; Formeln, die acht Modell-
  Bausteine, die Fachwerte und die Heatmap liegen gebündelt hinter „Details
  für Neugierige“.
- **Labor: Streichliste.** Sub-Tabs (Überblick/Modell/Güte/Daten), Spielplatz,
  Experimente, Tankprofil-Rechner, Einflüsse-Balken, Güte-Panel (Reliability,
  Brier, CUSUM, zwei MASE-Werte, Beta-Intervall), Heatmap-Schalter und das
  eingebettete Glossar sind entfernt. Fachjargon steht nur noch hinter
  „Details für Neugierige“ oder im Tooltip.
- **Rohdaten als Betreiber-Sicht.** Die drei Roh-Tabellen, die vier
  CSV-Exporte (Tagebuch, Verlauf, Auswahl, Prognose), die Datenreichweite und
  der M8-Winter-Hinweis wohnen jetzt in „System“ (`views/SystemRohdaten.tsx`)
  über dem API-Explorer — ohne Neuaufbau, nur Umzug.
- **Stationen verdichtet.** Der δ̂-Beweis wohnt hier: das Detail der gewählten
  Station nennt den **Preis-Abstand zum Stadt-Median** (mit Signifikanz-Hinweis
  oder ehrlichem Messstand). Die Liste öffnet fest nach Preis; Netto-€ und
  Entfernung bleiben Zusätze in der Zeile, „Referenz“ steht nur noch an der
  gewählten Station. Frische bleibt die `FreshnessLine` im Fuß.
- **Ich verdichtet.** Die Frage des gestrichenen Tankprofil-Rechners
  („Was bringt es mir?“) beantwortet genau eine Zeile im Fahrzeug-Bereich;
  der Tankstand bleibt am einzigen Ort der Pflege.
- **Alte Links bleiben gültig.** `?tab=labor&section=…` springt weiter auf
  den passenden Block; `?subtab=ueberblick|modell|guete|daten` übersetzt
  `sectionFromLegacySubTab`. **Kein API-Vertragsbruch:** der Server liefert
  unverändert, nur die GUI zeigt weniger davon.
- **Abnahme:** Labor-Unit-Tests auf die drei Blöcke umgeschrieben,
  Streichlisten-Ratchets für die entfernten Bausteine, E2E-Suiten
  (mobil 390 px und Desktop) auf Block-Anker und neue Überschriften
  ausgerichtet; MICROCOPY auf unter 150 Zeilen verdichtet (§4c neu).

## [0.73.0] – 2026-10-04

**UX-Neuentwurf, Batch 1 — „Jetzt“ und „Woche“ antworten statt zu berichten**
([Planung](../archiv/UX-NEUENTWURF.md) §3, §4, §9; Entscheidungen vom
04.10.2026).

- **„Jetzt“: eine Frage, eine Antwort.** Die Karte trägt einen von fünf
  Chips (`Jetzt tanken` · `Warten` · `Kaum Unterschied` · `Preisvergleich` ·
  `Offline`), eine Überschrift von höchstens 25 Wörtern, **eine** Zahl in
  Euro (`spart ca. 1,60 €`) und genau eine Handlung („Route“). Daneben
  „Warum?“ — höchstens **fünf** Zeilen (Fenster, Ersparnis, Sicherheit,
  Tank, Stand), danach der Weg ins Labor.
- **„Jetzt“: Streichliste.** Was-wäre-wenn-Annahmen, Feedback-Intents
  („Ich warte“), Fällig-Prompt („Ja, wie empfohlen“), „Nächste Schritte“,
  die drei Fakten, das 19-Zellen-Raster „Heute im Blick“ mit Stundenbalken,
  der Benefit-Block, der Konfidenz-Balken und die Frische-Fußzeile sind
  entfernt. Die Tageszeile (Mini-Kurve + Tief) ist der einzige Weg in die
  Tiefe; die große Kurve liegt einen Tipp entfernt im Blatt.
- **Frische als Chip im Kopf** (`vor 4 Min` · `alt` · `kein Stand`) statt
  einer Fußzeile unter der Antwort; **höchstens ein Banner** gleichzeitig
  (Rangfolge offline → keine Prognose → Tankrabatt). Die Gültigkeit steht
  klein daneben (`bis 17:45`, in den letzten 30 Minuten `· noch 12 min`);
  eine abgelaufene Freigabe fällt auf die graue Tatsachenkarte
  (`Günstigste gerade: …`) statt auf eine eigene „abgelaufen“-Karte.
- **„Woche“: Bestenliste statt Raster.** Höchstens drei Einträge, sortiert
  nach Ersparnis — je Tag und Uhrzeit, erwarteter Preis, Ersparnis in Euro
  und die Sicherheit als **ein Wort** (keine Sterne, keine Prozentwerte).
  Ein Satz statt Kalibrierungs-Etiketten: `Ab Tag 5 wird die Prognose
  unsicher.` 7-Tage-Raster, Detailkarte, zweite Fensterliste und
  Wochenlinie („höher = günstiger“) sind entfernt.
- **Ein Ort je Sache (§6).** Der Tankstand wird nur in **„Ich“ → Fahrzeug**
  gepflegt (Schnellauswahl + Feineinstellung); „Woche“ zeigt ihn als Chip
  mit „Ändern“, „Jetzt“ gar nicht.
- **Kein API-Vertragsbruch.** Der Server liefert Intents, Fenster, p-Felder
  und `regime_notice` weiter — die GUI zeigt weniger davon. RP2-Leseausgabe
  und Python-Notausgabe bleiben unberührt.
- **Abnahme:** Unit-Tests für die neue Antwortlogik (`now.ts`, `week.ts`),
  Streichlisten in den View-Tests, verschärfte Ratchets in
  `microcopy.test.ts` (fünf Chips, Frische-Baustein) und
  `web/e2e/mobile.spec.ts` (Antwort im ersten Viewport bei 390 × 844).

## [0.72.2] – 2026-10-03

- **Wochenfenster immer als Uhrzeit.** Raster, Auswahl, Ersparnisliste und
  Erklärung formatieren die ISO-Zeitstempel direkt in `Europe/Berlin` —
  `07:40–07:55 Uhr` statt der internen Dezimalstunden `7.6666…–7.9166…`.
  Eine Regression deckt den Samstag-Fall aus der Nutzeransicht in allen
  sichtbaren Wochenbereichen ab.
- **Aktualisierbare PWA-Shell.** Die Patch-Version ändert den Service-Worker-
  Cache-Namen, damit installierte Ansichten den aktualisierten Frontend-Stand
  erkennen und übernehmen können.

## [0.72.1] – 2026-09-30

- **Faustregel folgt der 12-Uhr-Regel.** „Abends zwischen 18 und 22 Uhr ist
  Tanken meist am günstigsten, morgens am teuersten“ beschrieb die Zeit vor dem
  01.04.2026 und war seitdem falsch. Jetzt: `Kurz vor 12 Uhr ist Tanken meist am
  günstigsten, direkt nach 12 Uhr am teuersten — danach sinken die Preise
  wieder.` mit den Balken Vormittag (tief) · Nach 12 (hoch) · Nachmittag ·
  Abend (mittel). Dieselbe Korrektur in den Erklärtexten von Labor und
  Design-Lab (`morgens teuer, abends billig` entfällt).
- **Uhrzeiten von Fenstern mit Minuten, nie als Dezimalzahl.** `hourRangeLabel`
  rundet Dezimalstunden auf Minuten (`06:10–07:55 Uhr`); Woche und
  Auswahl-Detail schnitten beide Seiten auf die Stunde ab (`06–07 Uhr`, das
  Ende 07:55 wurde zu 07). Die Aufrufer geben die Dezimalstunde unverändert
  durch.
- **Tankrabatt-Hinweis (`regime_notice`).** `decide` meldet den nächsten
  Preisniveau-Termin im Sichtfeld der Prognose (7 Tage voraus bis 14 Tage
  zurück; `app/gate_context.py::regime_notice_for`). Die Engine rechnet nicht
  mit dem angekündigten Betrag — Woche und Jetzt zeigen deshalb ein Inline-Banner,
  und Fenster hinter dem Stichtag tragen keinen Abstand „günstiger als jetzt“.
  Gates, Kohorten und Sperrgründe bleiben unverändert (A14 bleibt die
  menschliche Bestätigung).
  Das Banner zählt – wie das Fensterende-Feedback – nicht zur Scrolltiefe-Messung
  von „Jetzt“ (B4-Ratchet in `web/e2e/mobile.spec.ts`, ≤ 1,5 Viewports), weil
  es zeitlich begrenzt ist.
- **Stationen: einheitliche Filter-Boxen.** Mobil stehen Suche, „alle
  Stationen“, Marke und Zeitwert als gleich breite Boxen untereinander
  (vorher: Suche über die volle Breite, die Filter darunter nur so breit wie
  ihr Inhalt). Der Hinweistext steht unter der Zeile statt als dritte Spalte
  daneben.
- **Stationen: Standard-Sortierung nach Preis.** Die Liste öffnet mit der
  günstigsten Station zuerst; `Netto-€` steht als zweiter Knopf. Die
  Vorauswahl „Top 1 gegen Top 2“ folgt derselben Reihenfolge.

## [0.72.0] – 2026-09-27

- **Interaktives M3-Design-Lab:** `/?konzept=1` übernimmt `sample/good gui`
  als isolierten React-/TypeScript-Prototyp mit Framer Motion, Smartphone-Rahmen,
  Guide, ergänztem Labor, bedienbarer Demo-Karte und Demo-Alarmen.
- **Konzept-Panel:** Szenarien für drei Datenlagen und drei Empfehlungen,
  Nummerierung, Aufbau, Microcopy, Komponenten und Fallback-Matrix. Auf Mobil
  schaltet „Konzept & Steuerung“ zwischen Vorschau und Panel um.
- **Funktionserhalt:** Die bisherige Live-App bleibt unter `/` und ihren
  bestehenden Tab-URLs erhalten. „Neue GUI“ öffnet den Prototyp; Rücklinks
  führen zu allen bestehenden Funktionsbereichen. Das ist keine Migration
  der Live-API in das Smartphone-Mockup.
- **Ehrliche Demo-Grenze:** Beispielpreise, Modellgüte und MAE sind kein
  Live-Nachweis. Alarme und Experimente schreiben nur in einen eigenen lokalen
  Namensraum; keine produktiven Mutationen oder Push-Nachrichten.
- **Interaktion:** persistente Profilwerte, Sparrechner, wirksames Rückgängig,
  SVG-Zeitpunkte per Tastatur, echte externe Routen und simulierter Offline-Retry.

## [0.71.0] – 2026-09-27

**GUI v2: Die Oberfläche spricht jetzt Material You — das Konzept aus
`sample/good gui` wird die GUI.** Alle Funktionen, Texte und Abläufe
bleiben; geändert wird ausschließlich, wie die App aussieht.

- **Helles M3 als Standard:** Die Farbwelt des Konzepts ist jetzt das
  Grundthema — Seite `#f5fbf5`, Karten weiß mit Elevation 1, Primary
  `#006c4c` / Container `#89f8c7`, Tertiary `#3d6373`, Error `#ba1a1a`,
  Warn `#7c5800`. Der bisherige dunkle Stand bleibt als Thema „Dunkel“
  unverändert wählbar (gerätelokal, C4).
- **Design-Basis über Tokens:** Die gesamte Farbfläche liegt in
  `styles.css` (`--color-m3-*`-Rollen je Thema); keine Komponente trägt
  eigene Hexwerte. `kein dunkel-first mehr`: `:root` ist hell,
  `html.dark` ist das bisherige Design.
- **App-Shell:** Kopfzeile mit runder Brand-Fläche in Primary,
  Stadt-/Profil-Auswahl als M3-Pills, Sprit-Wahl als M3-Filter-Chips
  (Secondary Container + Häkchen); Navigation mit ActivePill (aktives
  Ziel in einer Secondary-Container-Pille) mobil wie desktop.
- **Tank-Kompass:** Urteilskarten tragen M3-Container-Töne statt
  Farbverläufen mit Glow — „jetzt tanken“ grün (Primary-Container),
  „warten“ blau (Tertiary-Container), „Rot bleibt dem Tankrest“
  (Error-Container), unklar als Outlined Card. Route, „Warum?“,
  Einrichten und alle Primär-Handlungen sind M3-Pill-Buttons (48 px);
  Chips sind gefüllte M3-Pills.
- **Alle übrigen Bereiche:** `text-white` ist ersetzt (im hellen Thema
  unsichtbar), CTAs als Pills, Kraftstoff-Wahl in den Einstellungen als
  M3-Segmented-Control.
- **Behoben:** `m3-neutral`/`m3-chip-neutral`/`m3-btn-tonal` trugen
  weißen Text auf weißer Fläche — jetzt On-Surface. Der Wechsel der
  Entscheidungskarte auf die M3-Rollen (in 0.70.2 dokumentiert
  zurückgestellt) ist damit abgeschlossen (LUECKEN.md).

### Geändert

- Die Kraftstoff-Pillen und weitere kleine Handlungen nutzen durchgängig
  die Pill-Form (`rounded-full`); Inhalt und Verhalten unverändert.

## [0.70.2] – 2026-09-27

**Tank-Guide: eine Frage, eine Antwort — und drei Fallback-Stufen, die
nichts erfinden.**

- **Erfassungsreihenfolge:** Farbe → Handlungs-Headline → günstigster Preis
  in der Nähe → Handlung. Alles Statistische ordnet sich dem unter und
  wohnt im Labor.
- **Geld in Nutzer-Einheiten:** Unterschiede stehen als Betrag auf die
  Tankmenge (`ca. 3,60 € pro Tankfüllung`), Zeitangaben als konkrete
  Uhrzeit (`Gegen 19 Uhr ca. 8 Cent günstiger`) — nie als Cent je Liter,
  nie als Spanne oder Dichte.
- **Drei Fallback-Stufen:** Stufe 1 live mit Prognose, Stufe 2 ohne
  Prognose (Preise weiter live), Stufe 3 offline. Statt Modal oder
  Alert-Dialog ein Inline-Banner über der Karte: erst was weiter geht,
  dann was fehlt, mit genau einer Handlung „Erneut versuchen“. Stufe 2 und
  3 zeigen die Faustregel (vier Tageszeiten) anstelle der Stundenbalken.
- **Heute im Überblick:** die nächsten acht Stunden als Ampel-Balken aus
  `windows_today` — kein zweiter Aufruf; ein Tipp nennt den cent-genauen
  Preis.
- **Sicherheit:** drei Balken (`Sehr sicher` / `Ziemlich sicher` /
  `Kaum einschätzbar`) statt einer Konfidenz-Prozentzahl; die Treffsicherheit
  nennt die Zählung (`An 26 von 30 Tagen …`) oder den Lernstand.
- **Labor:** vier freiwillige Blöcke — „Was den Preis gerade bewegt“
  (Balken nur mit echtem Messwert), Treffsicherheit als Punkte-Raster aus
  dem Advice-Ledger, persönliches Tankprofil (Tankmenge × Wartebereitschaft)
  und Experimente (offline deaktiviert mit Grund). Beta-Badge und Leitsatz
  machen klar: Der Guide funktioniert ohne das Labor.
- **Rot bleibt dem Tankrest:** Der Entwurf ordnet „Warten“ Rot zu; in dieser
  App warnt Rot vor einer knappen Reserve. Die Reihenfolge des Entwurfs ist
  übernommen, nicht seine Farbe gegen eine bestehende Warnung.
- **M3-Farbrollen:** Urteilstöne, Chips, Banner und Ampel stehen als Rollen
  in `styles.css` (beide Themen, Kontrast je Paar geprüft).
- **Der Entscheidungsbildschirm bleibt kurz (B4):** Die Stundenbalken bzw.
  die Faustregel liegen im Blatt „Heute im Blick“ statt offen auf der
  Startseite, „Was bringt Warten?“ ist eine Zeile, und die graue Karte
  trägt die Antwort statt vier Absätzen: Kategorie und Zustand in einer
  Reihe, Spanne/Preisalter/Bestätigung hinter „Mehr zum Vergleich“.
  Ausnahme: Was der Antwort widerspricht (eine andere Station ist netto
  günstiger), bleibt sichtbar. Gemessen im echten Chromium: 1,41
  Viewports (Ratchet: ≤ 1,5).
- **D1 aufgelöst — kein Verweis mehr ins Leere:** 96 Verweise in 16
  Dokumenten zeigten auf Archiv-Berichte, auf
  `planung/UI-NEUGESTALTUNG-2026-09-26.md` und auf
  `sample/good statistic gui` — alles Dateien, die in keinem Commit liegen.
  Sie sind entfernt; wo der Titel als Beleg zählt (Archiv-Verzeichnis,
  Änderungsliste), steht er als Text. `docs/archiv/README.md` sagt das
  ausdrücklich, [LUECKEN](../planung/LUECKEN.md#bewusste-grenzen) führt es
  als bewusste Grenze, und
  `tests/test_operations.py::test_local_documentation_links_exist` ist damit
  grün. Die Prüfregel für künftige Prüfberichte
  (`tests/test_ledger_drift.py`) scannt das Archiv-Verzeichnis statt eine
  Namensliste zu führen; die Herkunftshinweise in
  `tests/test_b0_invariance.py` und `tests/test_regime_check.py` nennen die
  Invariante und ihren Grund ohne Datumsbeleg.
- **Ersparnis nur mit Zeit-Aussage:** „Was bringt Warten?“ rechnet nur,
  wenn die Karte selbst Zeiten vergleicht („Warten bis …“, „Jetzt
  tanken“). Bei „Woanders tanken“ und „Keine klare Empfehlung“ behauptete
  der Vergleich sonst eine Differenz, die die Entscheidung nicht trifft.

## [0.70.1] – 2026-09-27

- **Gültigkeit auf „Jetzt“:** In den letzten 30 Minuten ergänzt ein
  amberfarbener Chip die Berliner Ablaufzeit um aufgerundete Restminuten.
  Die geöffnete Ansicht aktualisiert sich auch ohne neue Serverantwort;
  exakt ab `valid_until` ersetzt die neutrale Ablaufkarte die Empfehlung.
- **Kontext und Tagesdetails:** Stadt/Kraftstoff und Tagesstreifen als
  zugängliche Bottom Sheets mit Fokusbegrenzung, Escape und Fokusrückgabe.
- **RP2-React-Leseausgabe:** Separater Vite-Build, gleiche Formatierer und
  Theme, lokale Preise/Verläufe/Cache-Quantile. Python bleibt Server und
  Notausgabe ohne Bundle. `pi-v1` und lokale Assets bleiben nach NAS-Rückkehr
  stabil; Wechsel nur per Klick mit erhaltenen Eingaben. Hardwarefreigabe
  laut Auftraggeber, keine neue Messung in dieser Änderung.
- **Konzeptpflege:** FAB- und Lernfortschritts-Angaben an die dokumentierten
  Umsetzungsentscheidungen angeglichen; verbleibende Ausbaugrenzen benannt.

## [0.70.0] – 2026-09-24

**Audit-Umsetzung: Sperrung messbar, Verträge eindeutig, Preisvergleich trägt
„Jetzt“** — die Prüfbericht-Punkte §6.2 (A5/M7-Blocker), §6.3 (M1-Vertrag),
§6.4 (M2-Kalibrierung/Replay), §6.5 (M3-Missingness), §7.2 (M5-Verfügbarkeit),
§8.1 (N1-Statusmodell) und die Prioritäten 1/5/6/7. Die Engine rechnet
unverändert; neu sind Freigabelogik, Messung, GUI-Ehrlichkeit und Doku.

- **M1-Vertragsmatrix:** `app/model_contracts.py` ist normativ —
  `decision_release=true` nur für `profile_ar2` (gemeinsame Ziehung,
  Day-Pair); `harmonic_ar2`/`ensemble` sind Forschungs-/Holdout-Pfade und
  sperren mit `model_not_released`. Doku-Widerspruch ANALYSE/API gegen ENGINE
  behoben ([ENGINE](../referenz/ENGINE.md#modell-vertragsmatrix-m1-seit-0700)).
- **A5/M7-Blocker:** Jeder M7-Gate-Schnitt hängt ans Archiv
  `runtime/m7/archive.jsonl` (Kohorte, Brier, Quote, Referenzen,
  Verlässlichkeit, Ausschlüsse; Mindest-n 100). `decision_ready=false` ist
  dokumentierter Produkt-Blocker — kein Technik-Detail.
- **M5-Verfügbarkeit:** `app/decision_metrics.py` zählt 500 Antworten
  (Ready-Anteil, Sperrhäufigkeiten, M7- vs. Technik-Trennung);
  `/v1/health` trägt `decision_availability`, `models.contracts`,
  `models.data_quality`, `models.regime_monitor`
  ([API](../referenz/API.md#health)).
- **M2-Replay/Kalibrierung:** `run_replay.py` schreibt `acceptance_manifest`
  (Holdout-SHA-256, Rolle, Frozen-Hinweis; synthetisch ohne Hash, kein
  Abnahmebeleg). Woche etikettiert jeden Tag (`24-h-Fenster
  (PIT-kalibriert)` nur heute, danach `Szenarioprognose (unkalibriert)`).
- **M3-Missingness:** Ablation mit `--seeds` und `--gap-pattern-from`
  (`real_gaps` aus echten Lücken); Publikation trägt `data_quality`
  (voll/lückig/dünn, `THIN_TRAIN_DAYS = 35`, `weak_share`).
- **Regime-Monitor:** 12-Uhr-Häufung ok/warn/blocked (Schwellen 2/5/10),
  Sperrcode `regime_check_pending` in der Kette vor M7.
- **„Jetzt“ trägt der Preisvergleich (Priorität 1):** Graue Karte mit Titel
  `Jetzt günstig tanken`, Abdeckung (`<n> von <m> eingerichteten Stationen
  mit frischem Preis`), Netto-Zeile für die Fahrt und ehrlicher Grenze
  (`Günstigste bekannte Station unter den beobachteten Stationen`);
  Headline `Jetzt am günstigsten: <Station>` bleibt.
- **N1-Statusmodell:** TODO kennt offen/zustandsgesperrt/abgeschlossen
  (A14/NP2 bleiben die einzigen P0-Punkte); Prüfstände für ENGINE, ADR 0003,
  MICROCOPY, UI, ANALYSE auf 0.70.0.

## [0.69.0] – 2026-09-23

**Labor-Ehrlichkeit: zwei Zähler, zwei MASE, echte Mediane** — die fünf
offenen Punkte der dritten Befundrunde
(BEFUND-PARAMETERSCHRANK-R3-2026-09-23)
plus eigene Befunde derselben Prüfung. GUI und Dokumentation; die Engine
rechnet unverändert.

- **Fensterbilanz (R3 §4.1):** `episodes_used/expired` zählen **Fenster**,
  `advice.n` zählt **abgerechnete Empfehlungen** — standen als ein Bruch
  („0 von 1 Fenstern genutzt (4 Empfehlungen)“). `windowsBalance()` liefert
  je Zähler eine eigene Zeile und einen Beziehungssatz; die Güte rendert
  drei Aufzählungspunkte statt einer Mischzahl. Muster in
  [MICROCOPY §4d](../produkt/MICROCOPY.md#4d-bereich-labor-feste-muster).
- **Zwei MASE, zwei Namen (R3 §4.4):** `MASE_1step` (Eine-Schritt-
  Validierung des Fits, trägt die Ensemble-Gewichte) und `MASE_24h`
  (Roll-Backtest auf das 24-h-Fenster, trägt die Güte-Aussage) heißen jetzt
  überall so — GUI, Glossar und
  [ANALYSE](../referenz/ANALYSE.md#mase-fehler-gegen-die-naive). Vorher stand
  auf zwei Karten „MASE“ mit Werten 0,19 und 2,75, was wie ein Widerspruch
  aussah und keiner war.
- **`pot_share` gegen `hit_freq` (R3 §4.3):** Die Backtest-Bilanz zeigt drei
  Verhältnis-Kacheln (`Geholtes Potenzial`, `Richtige Entscheidungen`,
  `Tage mit Vorteil`) und erklärt darunter die drei Nenner — hohes
  Potenzial neben wenigen richtigen Tagen ist kein Widerspruch.
  `labTotals.hitRate` kam dazu; alle Verhältnisse liefern `null` statt 0,
  wenn keine Tage vorliegen (Gleichlauf mit `app/stats_summary.py`, A8).
- **Wochenrhythmus (R3 §4.2):** Eine dünne Vergleichs-Basis stand nur als
  `title` und als Chip an der Zeile. `heatmapThinReference()` sammelt die
  betroffenen Wochentage, die Warnbox steht jetzt **über** der Matrix mit
  `n=`, Mindestmaß und dem Satz, dass die „günstigste Stunde“ dort Mechanik
  ist und keine Empfehlung.
- **Datenreichweite (R3 §4.5):** „fehlende Tage, kein Datenverlust“ ohne
  Zahl war zu ungenau. Der Hinweis nennt Bestand, Fenster und die Zahl der
  fehlenden Tage; die 90-Tage-Regel der Datenumstellung hängt nur an, wenn
  eine Live-Phase vorliegt.
- **Echter Median (eigener Befund):** `heatmapDaySummaries`,
  `dayMedianPoints` und das Tagesmedian in „Jetzt“ nahmen bei gerader
  Stichprobe den **oberen** der beiden mittleren Werte — jede Median-Anzeige
  war systematisch einen halben Schritt zu hoch. `medianOf()` ist jetzt die
  eine Quelle (Mittelwert der beiden mittleren Werte), mit Regressionstests.
- **System → Modelle:** Die Kachel „Sprungfreie Tage · MASE“ formatierte
  eine dimensionslose Kennzahl mit `euro()` (0,60 €) und hängte den
  Kalibrier-Hinweis an eine Metrik, die die Engine bewusst nie
  veröffentlicht (`mase_sprungfrei` ist immer `null`). Die Kachel sagt jetzt,
  warum sie leer ist. Im Daten-Tab liefen `PICP95` und `Top3` als Rohwerte;
  beide gehen über `percentLabel`.
- **Parameterschrank:** Karte 5 hieß „Diagramm: Gewichte je Horizont“,
  obwohl der Fit nur globale Gewichte kennt (`not_estimated`); ihr
  „Für Neugierige“-Text nannte Zahlen aus einem Dump. Karte 6 behauptete
  `B=2000` und „6 Wochen“, obwohl der Selektions-Payload weder Ziehungszahl
  noch Fenster trägt — jetzt steht das Fenster aus `DataReach` da und die
  Ziehungszahl wird als nicht publiziert benannt. Sichtbare Labor-Texte
  laufen wieder mit Umlauten und „…“-Anführungen; die doppelte
  Delta-Balken-Lesehilfe ist ein Baustein.
- **Tests/Ratchets:** Die Microcopy- und Format-Ratchets prüfen jetzt auch
  die fünf Labor-Views (§7-Auftrag), neue Render-Tests decken
  Fensterbilanz, Backtest-Kacheln, MASE-Namen, dünne Basis und
  Reichweiten-Hinweis ab; ein `it` außerhalb seines `describe` in
  `HeatmapGrid.test.tsx` ist eingerückt.

## [0.68.1] – 2026-09-23

**Labor-Payload und Demo-Vertrag (Befunde der zweiten Tiefenanalyse,
23.09.2026)** — Behebt die leeren Karten in **Labor → Modell & Parameter**
(„Kein Beta-Vektor im Forecast-Payload") und den abweichenden
Demo-Ziehungsvertrag. Befund-Dokument:
BEFUND-GUI-MATHE-R2-2026-09-23.

- **N1 — Modell-Parameter im Forecast-Payload:** `beta` (13 Koeffizienten),
  `ar_phi`, `holiday_beta`/`holiday_source`, die Rechtslage-Felder
  (`law_floor`, `law_floor_active`, `pre_law_points_excluded`,
  `law_rise_outside_noon`), `bootstrap_samples` und `shared_draws` stehen
  jetzt in jeder veröffentlichten Stations-Prognose (`app/refresh.py` über
  den gemeinsamen Helfer `app.model_jobs.model_parameter_fields`). Vorher
  lebten sie nur im Modell-Artefakt; Karten 1–4 fielen auf
  „Kein … im Payload" zurück.
- **N1 (GUI) — falsche Payload-Schlüssel:** Die Karten lasen Felder, die
  der Server so nie trug — `ar_detail.root_modulus`/`stable` (echt:
  `root_radius`, je Modellkern verschachtelt), `pit.n`/`pit.status` (echt:
  `pit.horizons["24h"].all.n`), `pava_pool_stats.n_pools`/`pooled_steps`
  (echt: `totals` je Kern plus `law_segments`), `shared_draws` (Produktion:
  `backtest_shared_draws`), `training_days`/`training_points` (echt:
  `n_days`/`n_points`) und das festgenagelte „B=2000 Blöcke" (jetzt die
  echte Ziehungszahl). Die Beta-Balken skalieren relativ zum größten
  Koeffizienten statt an |β|·10 zu clippen. Unit-Fixtures halten jetzt die
  echte Payload-Form fest.
- **N1e — Querlauf mit gefülltem Payload (CI-Nachtrag):** Karte 4
  dumpfte `pava_pool_stats` als umbruchlosen JSON-Block (~930 px),
  Karte 5 brach `inverse_mase_one_step_validation` nicht um — beides
  kam erst mit dem gefüllten Payload zum Tragen und fiel nur in der
  Demo-Browser-Suite (Mobil-Ratchet 320/390 px) auf. Kompakte benannte
  Summary statt JSON, `overflow-wrap:anywhere` auf Karte 5 und den
  „Für Neugierige"-Kästen.
- **N2 — Demo-Vertrag gleichlaufig:** `ops/quality/demo_data.py` baut die
  Zeile über denselben Helfer und rechnet `predict`/`_draws` mit dem
  Betriebsvertrag (`profile_ar2`, gemeinsame Ziehung, Day-Pair) — vorher
  griffen die Engine-Defaults (`harmonic_ar2`, unabhängige Ziehung, kein
  Day-Pair), der Demo-Stack sprach also einen anderen statistischen
  Vertrag als der NAS-Lauf.
- Dokumentation: [API](../referenz/API.md) führt die neuen Payload-Felder
  auf und korrigiert „die GUI liest sie nicht"; `README.md` nennt wieder
  die echte App-Version (stand dort noch 0.59.1).

## [0.68.0] – 2026-09-22

**A21-B5 (Gate-Gültigkeit, Missingness, Replay, Betriebsabnahme)** —
Issues [#211](https://github.com/kollb/TankApp/issues/211) bis
[#214](https://github.com/kollb/TankApp/issues/214).

- **#211 — M7-Gate an Vertragskohorten und Regime:** Die Freigabe gilt nur
  für (Kraftstoff, Modellvertrag ohne Fit-ID, Kalibrierungsmodus,
  Entscheidungsvertrag, bestätigter Regime-Zustand) — harter exakter
  Vergleich ohne Beimischen fremder Historie. Stations-/Städte-Pooling
  bleibt innerhalb der Kohorte erlaubt. `calibrated` = statistisches Urteil
  **und** vollständige Herkunft; unknown-Legacy bleibt als `gate_cohorts`/
  Allzeitbilanz sichtbar, öffnet aber keine Vertragsfreigabe. Deploy/Refit
  startet die Statistik-Zeit neu, Vertragswechsel nicht. Snapshots und
  Settlements stempeln Herkunft (alias + roster); decide und
  `stats/summary` nennen `gate_context`/`gate_context_source`.
- **#212 — Missingness messbar und ablatiert:** NaN-Residuen→0 bleibt
  Default (12-Uhr-Integrität), wird aber je Zeitpunkt gemessen
  (`effective_draws`/`null_fill_share`) und gegen die Baselines
  `coherent_block` und `no_release` paarweise bei gleichem Seed verglichen
  (`data-tools/ablation_missingness.py`, `docs/referenz/MISSINGNESS.md`).
  Befund: kein Policy-Wechsel gerechtfertigt — Default bleibt; negatives
  Ergebnis ist zulässig und erzeugt kein automatisches neues Release.
- **#213 — Walk-forward-/Replay-Harness:** Produktionskette
  (refresh → evaluate_decide) über mehrere Ursprungsstunden, 23-/25-h-Tage,
  Regime und Datenqualitäten mit strikt vor dem Ursprung geschnittenen
  Dateneingängen; Kennzahlen getrennt (Quantil/PIT, PICP, Schärfe,
  Ereignis-Brier, Reliability, Nettonutzen, Regret) mit Tagesblock-KIs und
  Slices Fuel/Pooling/Modellvertrag/Horizont/Datenqualität. Vorab
  festgelegte Akzeptanzmargen (`REPLAY_ACCEPTANCE`), maschinenlesbarer
  Report mit Gate-Vergleich alt (gemischt) vs. neu (Kohorte). Der
  Freigabelauf mit äußerem, zeitlich unangetastetem Abnahmeset bleibt
  offen (LUECKEN).
- **#214 — NAS/Pi-Betriebsabnahme vorbereitet, NICHT abgenommen:**
  Messlatte (p95 ≤ 300 ms LAN, Pollkadenz 300 s/Set, RPO ≤ 30 min,
  RTO ≤ 240 min), Messrezept (`docs/betrieb/BETRIEBSABNAHME.md`) und
  Tooling (`data-tools/ops_acceptance.py`) mit Blocker-Regel: fehlender
  Zugang ist ein Blocker, kein erfolgreicher Test — die Feldabnahme ist
  offen und wird nicht behauptet.
- Regressionen (52 Tests über die vier Themen) und reproduzierbare
  Messartefakte (`results/`); CI-Spiegel grün. Hardware-/Docker- und
  echte Holdout-Abnahmen bleiben explizit offen:
  [LUECKEN.md](../planung/LUECKEN.md).

## [0.67.0] – 2026-09-22

**A21-B4 (Zeitfenster, DST und fachliche Mengen-/Nutzenverträge)** —
Issues [#207](https://github.com/kollb/TankApp/issues/207) bis
[#210](https://github.com/kollb/TankApp/issues/210).

- **#207 — DST-sichere Draw-Kompression:** Lokale Kalenderblöcke werden mit
  einer kanonischen UTC-Identität serialisiert. Frühjahrs-/Herbstwechsel,
  Mitternacht und beide Herbst-Folds bleiben monoton; die IDs und Starts von
  23-/25-Stunden- sowie 24-/168-h-Forecasts sind konsistent. Der erste
  Forecast-Block veröffentlicht exakte Rest-Minima als platzsparendes
  `suffix_minima`-Artefakt.
- **#208 — ausführbares Restfenster:** Punkte vor `now` und nach `latest_by`
  beeinflussen weder Median/Rangfolge noch P, Potenzial oder Handlung. Der
  Deadline-Grenzpunkt bleibt inklusiv; ein fehlendes Präfixartefakt erzeugt
  keine erfundene Ganzblock-Wahrscheinlichkeit. Snapshot-Identitäten benutzen
  die stabile Block-ID statt des sichtbaren Suffixstarts.
- **#209 — Mengenvertrag:** Angefragte Liter, freie physische Menge und
  hypothetische What-if-Menge sind getrennt. Ein voller Tank sperrt Aktionen;
  What-if ist stets nicht ausführbar. API, Feedback-Snapshot und GUI nennen
  dieselbe verwendete Menge; historische Belege bleiben unverändert.
- **#210 — Nutzenvertrag:** Medianpotenzial, Medianpreis, Draw-Wahrscheinlichkeit,
  Threshold-Strategie und realisiertes Netto-Ergebnis sind benannt getrennt.
  Stats-Aliasse und `benefit_contract` tragen explizit, dass Potenzial keine
  arithmetische Erwartung, Garantie oder erreichte Oracle-Untergrenze ist.
- Regressionen decken DST-Folds, Restfenster-/Deadline-Grenzen, Mengen- und
  What-if-Fälle, NaN/Inf sowie Snapshot-/Score-Verträge ab. Diese Tests sind
  kein Hardware-, NAS- oder Live-Nutzen-Abnahmebeleg; offene Grenzen stehen in
  [LUECKEN.md](../planung/LUECKEN.md).

## [0.66.0] – 2026-09-21

**A21-B3 (Archivintegrität und wiederherstellbare Backups)** —
[Issue #205](https://github.com/kollb/TankApp/issues/205),
[#206](https://github.com/kollb/TankApp/issues/206), Audit vom 21.09.2026
([#197](https://github.com/kollb/TankApp/issues/197), §1.5/§4.4).

- **#205 (A21-B3.1) — Archivkorruption und Hotstore/Archiv-Handover
  konsistent behandeln.** Beschädigte Archivzeilen wurden bisher still
  übersprungen, ein unlesbares Archiv galt wie ein fehlendes — die Bilanz
  rechnete weiter, ohne dass jemand etwas merkte (Audit-Reproduktion:
  kaputte Zeile halbierte die Allzeitbilanz). Jetzt ist das Archiv
  fail-closed in den Ledger eingebunden: Unlesbar/UTF-8/JSON/Sammlung/Schema
  bricht mit `ArchiveCorrupted` (HTTP 503), es gibt keine Teilansicht, und
  eine Quarantäne-Kopie (`runtime/feedback/quarantine/`, dedupliziert nach
  SHA-256) sichert den Befund, bevor irgendetwas weiterschreibt. Der Alarm
  `archive_corrupted` (error) nennt Datei und Zeile; die Wiederherstellung
  läuft bewusst manuell über die Quarantäne. Der Handover Store↔Archiv ist
  ein Publikationsvertrag: Die Retention ersetzt das Archiv atomar und
  zuerst, danach erst den Store; Leser nehmen den Store zuerst und mergen
  mit heiß-gewinnt. Ein Abbruch dazwischen ist dadurch harmlos — kein Beleg
  geht verloren, keines wird doppelt gezählt. Der Beleg-Stempel wächst auf
  Schema 7; ein Stempel einer neueren App-Version bleibt `StoreSchemaTooNew`
  (kein Überschreiben). *Restgrenze:* kein Werkzeug zur automatischen
  Quarantäne-Reparatur (bewusst — Eingriff in die Bilanz bleibt menschlich),
  und die serverseitige Speichertechnik ist weiter A21-B4/#211.
- **#206 (A21-B3.2) — Backups erst nach Validierung veröffentlichen und
  Restore nachweisen.** `ops/nas/backup.sh` schrieb direkt in den
  endgültigen Tagesnamen: Ein abgebrochener Lauf (NAS voll, App schrieb mit)
  konnte eine leere oder halbe Datei unter gültigem Namen hinterlassen, und
  der Health-Check meldete „frisch“ (Audit-Reproduktion: 0-Byte-Tar galt als
  erfolgreiche Sicherung). Jetzt entsteht das Tar unter verstecktem
  eindeutigem Temporärnamen, wird geprüft (nicht leer, gzip entpackbar,
  erwartete Mitglieder) und erst dann atomar umbenannt; daneben schreibt das
  Skript das Erfolgsmanifest `<name>.manifest.json` (Größe, SHA-256,
  Sperrzustand). Die App bindet den Herzschlag an die Verifiziertheit:
  `backup` im Health-Payload vergleicht das Manifest des jüngsten
  Tagesstands (Name, Größe, Bestätigungsfelder — bewusst kein Tar-Lesen im
  Requestpfad) und alarmiert als `backup_unverified` (error), wenn es nicht
  passt; ein alter verifizierter Stand bleibt `backup_stale` (warn).
  Bestände aus Zeiten vor dem Manifest gelten ehrlich als ungeprüft
  (`unverified_count`), nicht als gültig. Das Skript nimmt dieselbe
  Feedback-Sperre wie die App und sichert `store.json` vor `archive.jsonl`;
  Temporärdateien der atomaren Schreiber (`*.tmp`) bleiben außen vor — eine
  zwischen Listing und Lesen umbenannte Temp-Datei hätte sonst gesunde Läufe
  fehlschlagen lassen (im Test gefunden und gefixt). Rotation löscht Tar und
  Manifest nur zusammen und nur auf fertigen Namen. Neu sind
  `ops/nas/restore.sh` (stellt nur in leere, isolierte Ziele wieder her,
  prüft das Tar vor dem Entpacken) und `ops/nas/verify_restore.py` (prüft
  Belegzahlen, Summen, Stornos, Archiv-Integrität und Schema-Stempel der
  wiederhergestellten Sicht; `--compare` rechnet sie gegen die Quelle,
  Fingerabdruck über die gemergte Sicht). Runtime- und Influx-Sicherung
  bleiben getrennte Vorgänge. *Restgrenze:* Der Verifizierer prüft die
  technische/fachliche Konsistenz des Laufzeitstands, aber es gab keinen
  Restore auf Produktionsdaten im Feld; die Abnahme der Zielhardware ist
  #214 (A21-B5), die Influx-seitige Sicherung bleibt bewusst unberührt.
- Doku: `docs/betrieb/BETRIEB.md` (Feedback-Archiv und Ledger-Integrität,
  Backup/Restore neu geschrieben, Alarmtabelle), `docs/referenz/API.md`
  (`archive_corrupted`, `backup`-Felder), `docs/betrieb/SPEICHER.md`
  (Dateivertrag inkl. Backup), `docs/planung/LUECKEN.md`.

## [0.65.0] – 2026-09-21

**A21-B2 (Overview-Latenz: messen und Lesepfad entlasten)** —
[Issue #202](https://github.com/kollb/TankApp/issues/202),
[#203](https://github.com/kollb/TankApp/issues/203),
[#204](https://github.com/kollb/TankApp/issues/204), Audit vom 21.09.2026
([#197](https://github.com/kollb/TankApp/issues/197), §3.4/§3.5).

- **#202 — die Messung beginnt an der Requestzeile.** Der Timer startete vor
  dem Warten auf die nächste Keep-Alive-Anfrage: 300 ms Clientpause standen
  als 301,7 ms Bearbeitungszeit in `X-Process-Time` (echte Arbeit: 1,8 ms) und
  verfälschten die Routen-Statistik. Jetzt stempelt der Reader den Eingang der
  Requestzeile; die Wartezeit steht getrennt als `idle` im `Server-Timing`
  (ausdrücklich außerhalb von `total`). Neu sind `X-Request-ID` (übernommen
  oder erzeugt, sanitisiert) und benannte Spans für History, Ledger, Advice,
  Wallet, Snapshot, Serialisierung, gzip und Body; `/health` weist p95/Max je
  Route und Verbindungen ohne Antwort aus. Der Pi-Proxy reicht die
  Diagnose-Header durch, führt `pi_proxy`/`pi_total` getrennt und stellt die
  NAS-Werte mit `nas_`-Präfix daneben. Metriknamen bleiben begrenzt (feste
  Route-/Span-Listen, ID-Segmente werden zu `*`); Tokens, Stations- oder
  Beleginhalte und private Querywerte stehen in keinem Label.
  *Restgrenze:* keine Millisekunden-Zusage im Test (langsame CI), und die
  Abnahme p95 ≤ 300 ms auf der Zielhardware ist #214 (A21-B5) — Docker,
  Influx, Pi und NAS wurden hier nicht gefahren.
- **#203 — ein Lesezustand je Revision.** `/overview` rief `decide` und
  `stats/summary`; beide luden Store und Archiv selbst und rechneten Advice-
  und Wallet-Statistik getrennt (bei 1 600 Settlements 1,82 s, davon 1,79 s
  doppelt), der Snapshot-Vorblick parste den Store ein drittes Mal. Jetzt
  liefert `app/read_state.py` **einen** Lesezustand je Revision (Datenstand +
  5-Minuten-Uhrfenster + `m7_auto_apply`) mit heißem Store, gemergtem Ledger,
  Statistik und daraus abgeleiteten Schwellen; `decide` und `stats_summary`
  lesen dieselben Dicts. Parallele Anfragen einer Revision rechnen genau
  einmal (Singleflight), Fehler werden nicht gespeichert, die Ablage ist auf
  vier Revisionen begrenzt und verdrängt gezielt. Die Antwort trägt additiv
  `data_version` und `partial_errors[{component,error_code}]`:
  `error_code: null` außen ist kein Vollständigkeitsnachweis mehr. Kein
  Ledger wird verkürzt und keine Zahl ersetzt — der Test vergleicht die
  Statistik mit der direkten Rechnung auf demselben Bestand.
- **#204 — Ablagen an der echten Datenabhängigkeit.** Der Verlauf hing an
  Litern, Zeitwert und Tankstand: eine Literänderung kostete eine neue
  Influx-Query und 3,76 s. Jetzt schlüsselt `prices_version()` die Verlaufs-
  Ablage auf die Preisquellen (Herzschläge, Polling-Set, Uhrfenster); eine
  Profiländerung invalidiert ETags und Lesezustand, aber nicht die
  Preishistorie. Identische parallele Misses erzeugen eine Query
  (Singleflight), Fehler verfallen nach 5 s, die Ablagen sind begrenzt und
  verdrängen gezielt statt zu leeren (die Overview-Ablage leerte früher bei
  64 Einträgen alles). Der Dateistempel ist jetzt
  `Gerät:Inode:mtime_ns:Größe:Inhaltsabdruck` statt `int(mtime):Größe` —
  gleich große Änderungen in derselben Sekunde invalidieren korrekt
  (Audit-Reproduktion). Eine warme Ablage umgeht den O39-Leseschutz nicht;
  das sichert ein Test am laufenden Server. *Restgrenze:* der Abdruck liest
  je Aufruf höchstens 64 KiB (darüber Kopf/Ende; die App ersetzt ihre
  Bestände atomar und fällt am Inode auf), und die Pi/NAS-Abnahme ist nicht
  gefahren.
- Doku: `docs/referenz/API.md` (Overview-Revision und Teilfehler,
  `X-Request-ID`/`Server-Timing`, Verlaufs-Ablage),
  `docs/entwicklung/QUALITAET.md` (Vorher/Nachher-Messung des Lesepfads,
  Sandkasten — keine NAS-Abnahme), `docs/betrieb/RP2.md` (Pi-Diagnose).

## [0.64.0] – 2026-09-21

**A21-B1 (Sofortschutz): Synchronisierung, Zugriff, Freigabe** —
[Issue #198](https://github.com/kollb/TankApp/issues/198),
[#199](https://github.com/kollb/TankApp/issues/199),
[#200](https://github.com/kollb/TankApp/issues/200),
[#201](https://github.com/kollb/TankApp/issues/201), NP7.

- **#198 — Upload-ACK ohne Lücken.** Die Bestätigung schließt nur
  zusammenhängende Dateibereiche ab (`advance_ack` nach Datei-Offset,
  nicht das Datums-Maximum des Batches); ein 5-Min-Uhrrücksprung in der
  Ereigniszeit überspringt keine Zeile mehr. Das Collector-Pruning räumt
  nur nach vollständigem Dateibestätigungs-Nachweis (Präfix-SHA-256 über
  Namensliste, Größe, cksum) — alte ACK-Versionen, Rotation, Truncation
  und Neustart senden im Zweifel erneut. FIFO-Verluste (rotierender
  tmpfs-Puffer) sind getrennt gezählt (`fifo_loss_rows/files`) und
  ausgewiesen.
- **#199 — Uploader frisst kaputte Zeilen nicht mehr.** Decode-,
  JSON- und Schema-Prüfung laufen in der Fehlerbehandlung: eine kaputte
  Zeile wird verworfen und in der `stamps`-Diagnose nach Datei und
  Byte-Offset protokolliert, gültige Nachbarzeilen laufen weiter. Ein
  Dateischwanz wird als Zwischenzustand geführt und später verarbeitet,
  eine endgültig kaputte Zeile zählt als `rejected`. Kein gültiger
  Datensatz wird je per ACK übersprungen; Zugangsdaten erscheinen in
  keiner Diagnose.
- **#200 — Beleg-Aliasse unter dem O39-Leseschutz.** Mit gesetztem
  `TANKAPP_READ_TOKEN` verlangen auch `GET /fills/{id}`, `POST /fills`
  (Idempotenz-Retry), `POST /recommendations/{id}/outcome` und
  `DELETE /fills/{id}` den Bearer-Secret — `401 unauthorized` ohne
  Beleg und ohne State-Change, der Read-Guard geht jedem Store-Zugriff
  voran. Der Pi-Proxy reicht `Authorization` durch. *Restgrenze:*
  `PUT/POST /profiles*` und `POST /episodes/{id}/intent` (ohne
  `outcome`) bleiben ohne Read-Guard — sie antworten nicht mit einem
  Vollbeleg.
- **#201 — nur ausreichende aktuelle Evidenz gibt eine Handlung frei.**
  Das bestandene M7-Gate ersetzte bisher fehlende aktuelle Evidenz; ein
  Preis von `null` fiel auf `last_price` zurück und ein Median-Potenzial
  ohne Draws wurde als Aktion ausgesprochen. Jetzt prüft die
  Freigabekette Preis-Frische (`price_missing`/`price_stale`), Station,
  Herkunft (`stale_data_at_origin`, `origin_unknown`), Modellalter und
  Zukunfts-Punkte (`forecast_missing`/`forecast_expired`), Pfade
  (`paths_missing`/`paths_invalid`), Güte (`quality_missing`/
  `quality_gate`) und als Letztes M7 (`m7_pending`) — maschinenlesbar als
  `blocking_reasons`, mit `valid_until` je Freigabe; `decision_ready`
  gilt exakt für `action != "no_advice"`. Ein Cache-Treffer darf eine
  abgelaufene Aktion nicht erneut freigeben (`release_still_valid` in
  `/overview`). Die graue Karte führt den Sperrgrund, der Lern-Zählstand
  steht genau einmal darunter. PIT bleibt kein Universal-Kriterium (roh
  und `pit_24h` freigebbar, kaputte Hülle → `raw`), physische
  Tankwarnungen (A2) bleiben getrennt. *Restgrenze:* der Feldbetrieb
  gegen echtes Influx/Pi/NAS ist hier nicht abgenommen — es gelten nur
  die Regressionstests.

## [0.63.1] – 2026-09-21

**Batch 7 (P2): Feiertagseffekt im Profilkern erhalten (M4)** —
[Issue #187](https://github.com/kollb/TankApp/issues/187), NP6.

- **M4 — Feiertagseffekt im Profilkern.** Der im Fit-Schritt von den Preisen
  abgezogene gepoolte Feiertagseffekt (`holiday_beta * hol_train`) wurde im
  harmonischen Prognosezweig wieder aufaddiert, fehlte jedoch im
  `profile_ar2`-Pfad. `predict` berücksichtigt nun `holiday_beta * hol_forecast`
  konsistent auch vor der 12-Uhr-Projektion des Profilkerns.
- **Invarianz und Randfälle.** Tage ohne Feiertag, Fits mit `holiday_beta=0`
  sowie Konfigurationen ohne Bundesland-Zuweisung (`city_subdivs`) bleiben
  exakt unverändert.
- **Sensitivitätsprobe.** Regressionstest `test_m4_holiday_effect_preserved_in_profile_kernel`
  in `tests/test_models.py` bildet die Befundprobe auf dem 03.10.2026 ab:
  `holiday_beta + 0,05 €/L` lässt den Median im harmonischen Kern wie im
  Standard-Profilkern um genau 0,05 steigen.

## [0.63.0] – 2026-09-21

**Batch 5 (P1): Nachreichen, Upload-Identität, Langzeitbilanz (I5, I3, F3)** —
[Issue #185](https://github.com/kollb/TankApp/issues/185), NP5.

- **I5 — Nachreichen.** Trifft während `run_once` ein höherer Watermark ein,
  bleibt die Pending-Marke erhalten und der Scheduler fährt genau einen
  Folgelauf nach der Rest-Debounce-Lücke (nicht erst beim nächsten Takt).
  `wake.clear()` nach dem Lauf verwirft denselben Datenstand nicht mehr
  still. Ein Lauf bekommt nur den Input-Watermark seines Starts.
- **I3 — Upload-Identität.** Der ACK ist Schema v2: Byte-Offset je JSONL-Datei
  plus `fetched_at_max` (nur Collector-Prune). Eine rückspringende Uhr oder
  eine spät angehängte ältere Zeile wird nicht übersprungen. `station_id` ist
  das einzige Influx-Tag; Name und Stadt sind Felder — ein Rename forkt die
  Serie nicht. Heartbeat-Write ist vom Preis-ACK unabhängig. Der Collector
  liest `fetched_at_max` aus v2-JSON; Live-`group` hängt nur an der UUID.
- **F3 — Langzeitbilanz.** `load_ledger` mischt `archive.jsonl` und den
  90-Tage-Hot-Store (Hot gewinnt bei gleicher ID). Jahres-/Allzeitbilanz,
  Wallet-Profil, M7-Gate und `fills_summary` lesen das Ledger; Schreiben,
  Tagebuch, Episodenliste und 7-Tage-Recap bleiben auf dem Hot-Store.
  Retention ändert Allzeitbelegzahl, Jahressummen und die M7-Grundgesamtheit
  nicht.

Gegenproben: `tests/test_app_jobs.py` (ein Folgelauf), `tests/test_influx_identity.py`
(Offset-ACK, Rename, späte ältere Zeile), `tests/test_batch5_ledger.py`
(Retention vs. Allzeit/M7). Betriebsnachweis bleibt die echte `synced_until`-
Datei und der unabhängige Pi-Heartbeat.

## [0.62.1] – 2026-09-21

**O45 — Ersparnis mit benannter Basis.** Befund aus der Nutzung: Die
Warten-Empfehlung las sich als Widerspruch — „Prognose rechnet bis 11:50 Uhr
mit ~2,221 € … erwartet ~2,09 € Ersparnis für 55 L“ neben 2,229 €/L aktuell.
2,229 − 2,221 sind 0,44 €, nicht 2,09 €: Beide Zahlen stimmten, rechneten aber
gegen verschiedene Größen.

- `expected_saving_eur` rechnet gegen den Median der **Fensterminima**
  (2,191 €/L → 2,09 €), `expected_saving_median_eur` gegen den Medianpreis des
  Fensters (`expected_price`, 2,221 €/L → 0,44 €). Die €-Gates der Tabelle
  bleiben bei der Minimums-Größe — sie ist die passende Größe zu `p_besser`
  (P(min ≤ Anker − 1 ct)) und zum Settlement (`_realized_min`).
- `reason_short` nennt beide Basen, sobald sie auseinanderfallen:
  „Warten spart im günstigsten Moment bis zu 2,09 €, im Mittel 0,44 €.“ Ohne
  Draws (beide Größen identisch) bleibt die kurze Fassung.
- GUI: Der €-Betrag der Ersparniszeile folgt jetzt demselben Preis wie der
  ct/L-Abstand daneben (`expected_saving_median_eur`). Trägt nur das
  Fensterminimum einen Vorsprung, steht „Im günstigsten Moment ≈ 2,09 €
  günstiger“ statt einer Zahl, die der gezeigte Fensterpreis nicht trägt; die
  „Warum?“-Erklärung benennt beide Basen im Satz. Dieselbe Basis gilt für den
  Fenster-Schritt unter „Nächste Schritte“ und für die Fensterliste im Bereich
  „Woche“ (`windowSavingEur` in `web/src/now.ts`) — beide standen bisher mit
  der Minimums-Ersparnis neben dem Medianpreis.
- Beträge in `reason_short` sind de-DE (2,09 €, vorher 2.09 € — MICROCOPY §3).
- Vertrag: [API.md](../referenz/API.md) „O45 — beide Basen, benannt“,
  Muster in [MICROCOPY.md](../produkt/MICROCOPY.md) §4b. Regressionen:
  `tests/test_o45_saving_basis.py` (Zahlen des Befunds über `/decide`,
  Satz der Tabelle) und `web/src/now.test.ts` (Ersparniszeile, Erklärung).

## [0.62.0] – 2026-09-21

**Batch 4 (P1): Modell- und Kalibrierungsverträge korrigiert (M1, M2, I4,
M3, M5, M6)** — [Issue #184](https://github.com/kollb/TankApp/issues/184).

- **M1 — Horizontvertrag.** `horizon_hours` in Backtest-Zeilen ist der
  Vorlauf des Zieltags (0/72/168), jedes Fenster 24 h lang. Der
  NAS-Kalibrierungskandidat selektiert Vorlauf 0 (`DAILY_LEAD_HOURS`) statt
  der Fensterlänge 24 — vorher traf der Filter null Zeilen und die
  24-h-Rekalibrierung kam nie zustande. E2E-Test mit echtem Engine-Backtest
  bis in den Kandidaten (n_pit > 0); Vertrag in ENGINE.md/ANALYSE.md.
- **M2 — Kausale Aufbereitung.** Der Hampel-Filter rechnet nachlaufend
  (120-min-Fenster der Vergangenheit, Isolation rückwärts): dieselbe Maske
  live und in jedem Backtest-Fold, ein späterer Suffix ändert keine frühere
  Maske (Abnahmetest gegen zentrierte Regression). Die
  12-Uhr-Regel-Diagnostik liest die neue vor-Hampel-Spalte `price_raw` und
  bleibt damit vom Trainingsfilter getrennt; `price_raw` gehört zum
  Backtest-Fingerabdruck.
- **I4 — Gapfill je Verfügbarkeits-Bucket.** Füll-Zeilen tragen
  `source=gapfill` und werden nur in Buckets zugelassen, die kein Live-Poll
  besitzt — Live-Closed-/No-Price-Zustände werden nie ersetzt, echte
  Dauerlücken hinter dem ersten Live-Poll werden geschlossen (auch im
  live_only-Modus). Unmarkiertes Archiv bleibt Präfix-only. Neue Zähler
  `gapfill_rows_used`/`gapfill_rows_excluded`; die Erfolgsmeldung „Lücken
  geschlossen" kommt erst nach dem Bootstrap und hängt an der echten
  Nutzung.
- **M3 — DST-sichere Mittagsgrenzen.** Segmentgrenzen, 12-Uhr-Zähler und
  Entscheidungsanker entstehen auf dem lokalen Kalenderdatum
  (`wall_clock_hour`) und werden erst danach lokalisiert — 23-/25-h-Tage
  bekommen keine falsche 11:00/13:00-Grenze mehr; Monotonie über Mitternacht
  ist getestet (beide Umstellungen, Pfade davor).
- **M5 — M7-Gate.** Drei getrennte Nachweise: Skill als gemeinsam
  block-resampte Brier-Differenz zur besseren naiven Referenz (Referenzen je
  Ziehung auf denselben Zeilen neu gerechnet), Reliability-Steigung mit
  Tagesblock-Intervall und **Kalibrierung im Mittel** — das Bias-Intervall
  mean(y)−mean(p) muss 0 enthalten. Das +10-pp-Gegenbeispiel (Steigung 1,0,
  Brier-Skill) bleibt geschlossen. Reliability je Wahrscheinlichkeits-Bin
  mit Binomialband steht als Diagnose im Payload.
- **M6 — Aktivierungsprovenienz.** `calibration_envelope` verlangt den
  ausgewiesenen Day-Pair-Modus; Alt-Kandidaten ohne `day_pair` aktivieren
  nichts mehr (ein Moduswechsel entwertet alte Kurven nachweisbar). Der
  Umschlag trägt einen SHA-256-Fingerabdruck über Modellkern, Modi,
  Horizontdefinition, Datenstand und Regime-Referenz. Die
  Kandidatenprüfung nutzt Tagesblock-Bootstrap-Bänder statt Tick-Zahlen und
  weist Holdout-Tage plus Kish-ESS aus. **Hinweis:** Der erste Lauf nach dem
  Update bleibt sichtbar unkalibriert, bis der Backtest Kandidaten im neuen
  Vertrag liefert.

## [0.61.0] – 2026-09-20

**Batch 3 (P1): Failover ohne Freigabeausweitung (F1, F2, A2, I2)** —
[Issue #183](https://github.com/kollb/TankApp/issues/183).

- Der Pi erzeugt aus gecachten Quantilen keine Tank-/Warteaktion und kein
  bestes Fenster. Die Preis-Momentaufnahme kennzeichnet insbesondere einen
  veralteten ausgewählten Preis, auch wenn andere Stationen frisch sind.
- Gleichverteilungs-Score und positive-Teil-„Ersparnis“ entfernt. Die Werkstatt
  zeigt nur beschreibende Quantile. NAS-`expected_saving` ist ausdrücklich
  abgeschnittene Medianersparnis der Fensterminima, kein Erwartungswert.
- Readiness verlangt gültigen Health-Body und Stations-API. Single-flight,
  geordnete Fehler und Rückkehr-Hysterese verhindern überholende Probes;
  Zustände und Nutzertexte trennen bereit, eingeschränkt, Wiederkehr und
  lokalen Datenstand. Kein TTL-/Timeout-Wert verspricht eine Umschaltfrist.
- Proxy-Antworten werden begrenzt vollständig gelesen, bevor Header starten.
  Fach-503 nutzt lokale Preise; nach Antwortbeginn gibt es keinen zweiten
  Antwortversuch. Auth-/Retry-/Cache-Header und 304 bleiben erhalten.
- `X-TankApp-UI: pi-v1/nas-v1` bindet offene Tabs an ihren Vertrag. NAS-Tabs
  behalten Formulare und Outbox ohne Reload, sperren alte Aktionen beim ersten
  Fehler und stoßen bei Wiederkehr das Nachreichen an. Pi-Tabs wechseln nur
  ausdrücklich; ihre Kraftstoff-/Ort-/Tankmengen-Eingaben bleiben erhalten.
- Regressionen: 40-/1-Minuten-Preise, symmetrische Quantile, ungültiger Health,
  Health 200/Fach-503, Chunked/abgeschnittene Antworten, konkurrierende Probes
  und echte Browser-Tabs samt wartendem Beleg und ungesendetem Entwurf.

## [0.60.0] – 2026-09-20

**Batch 1 (P0): Belegpersistenz, Ledger-Integrität, Publikationskonsistenz
(I1, S3, A1, S4)** — die P0-Korrekturgruppe des
NAS-/Pi-Befunds vom 20.09.2026,
ausgeführt als [Issue #181](https://github.com/kollb/TankApp/issues/181).

- **I1 — Outbox statt Offline-Queue.** Die Browser-Schreibwarteschlange wird
  eine transaktionale Outbox in IndexedDB (`tankapp.outbox.v1`, Stores
  `entries` + `history`) in `web/src/outbox.ts`. `queued=true` wird erst nach
  persistiertem Eintrag gemeldet; Quota- und Speicherfehler antworten ehrlich
  (`queue_full` / `storage_failed`), statt einen verlorenen Eintrag als
  gesichert zu bestätigen. Der Flush claimt Einträge über ein 30-s-Lease je Tab statt die
  Gesamtliste zurückzuschreiben — parallele Enqueues überleben. 429 bleibt
  retryfähig (`Retry-After`, Backoff 30 s bis 6 h); dauerhafte 4xx-Ablehnung
  und Alter über 7 Tage landen in sichtbaren Endzuständen `rejected` /
  `expired`, die exportierbar (JSON/CSV) und vom Nutzer entfernbar bleiben —
  nichts wird still verworfen. Mehrere Tabs koordinieren sich über
  BroadcastChannel; der Nachreich-Takt läuft im 30-Sekunden-Takt.
  Neu in der Oberfläche: Outbox-Karte in „System“ → Diagnose und ein
  Header-Banner, solange Einträge warten.
- **S3 — Beschädigte Stores fail-closed.** `app/feedback.py` (Ledger) und
  `app/profiles.py` (Profile) unterscheiden Erststart (Datei fehlt) von
  Defekt (unlesbar, ungültiges JSON, abgeschnittene Datei). Bei Defekt
  bleiben alle Writes gesperrt (`store_corrupted` / `profiles_corrupted`),
  der Bestand wird als `quarantine/store-<ts>.json` (bzw.
  `profiles-<ts>.json`) plus Fehlerbericht abgelegt, und die
  Laufzeit-Sicherung bietet den letzten validierten Stand an — IDs und Summen
  bleiben erhalten. Keine Mutation überschreibt mehr eine fehlerhafte
  Bestandsdatei.
- **A1 — Publikation generationskonsistent.** Stationsdateien werden
  unveränderlich nach `forecasts/generations/<generation>/` geschrieben; erst
  danach wechselt die Index atomar. Reader prüfen Hash, Schema und Identität
  gegen die Index, binden die Memoisierung an die Generation und löschen
  alte Generationen erst, wenn weder neue noch alte Index sie belegen;
  behaltene alte Modelle tragen `retained_previous`. Ein Mischstand ist nicht
  mehr darstellbar — kalte und warme Leser sehen nur eine vollständige
  Generation.
- **S4 — Abbruch bleibt Abbruch.** Der SIGTERM-Handler markiert den Lauf als
  `aborted` und wirft `JobAborted` in den Job-Code; von dort weg gibt es kein
  `success`, keine Veröffentlichung und keinen Commit mehr (Exitcode 3).
  Grace-Period und Worker-Pool folgen demselben Abbruchvertrag.
- **Dauerhafte Regressionstests aus den Gegenproben des Befunds:**
  `web/src/outbox.test.ts` (I1: voll/gesperrter Speicher, parallele Enqueues,
  429, Lease, Abgang nach 7 Tagen, Export), `tests/test_s3_store_integrity.py`
  (S3: unlesbar/ungültig/abgeschnitten, Recovery),
  `tests/test_o22_publication_size.py` (A1: Fehler-Injektion nach jeder
  Stationsdatei) und `tests/test_app_jobs.py` (S4: echtes SIGTERM).

## [0.59.2] – 2026-09-20

**B5 — Labor-Parameterkarten auf schmalen Bildschirmen umbrechen.**

- Der Kopf von `ParamCardShell` erlaubt `overflow-wrap: anywhere`, damit
  lange Modellbezeichner in Kette, Titel und Erklärung innerhalb ihrer
  verfügbaren Breite umbrechen. Kartentexte, Schriftgrößen und Inhalte bleiben
  unverändert; kein zusätzliches Abschneiden und keine horizontale Scrollbox.
- Der bestehende Demo-Browsertest für alle sechs Labor-Abschnitte bleibt
  unverändert. Ein zusätzlicher Test verlängert die Regime-Erklärung gezielt
  um einen ungetrennten Bezeichner und prüft Text-Erhalt, sichtbaren Overflow
  und dieselben geometrischen Layoutgrenzen bei 320 und 390 px.
- Der NAS-/Pi-Befund zum Stand 0.59.1
  ist archiviert und indiziert; seine offenen Integritäts-, Schutz-, Failover-
  und Modellkorrekturen sind mit Abnahmekriterien in TODO und Grenzen in
  LUECKEN übernommen. Dieser Release behebt nur den Labor-Layoutfehler,
  nicht die übrigen Audit-Befunde; keine neue Hardware-/Feldqualitätsabnahme.

## [0.59.1] – 2026-09-20

**A16 — Juli-Generalprobe vermessen (Phase 0 des Regime-Befunds; Messung +
Doku, kein Code).**

- **Gelaufen:** `analysis/regime_check.py --data <Juli-Export> --break
  2026-07-01 --announced-ct 17.0` für **E10 und Diesel** (Stadtset
  Frankfurt, Export ab 15.06.2026) auf dem Daten-Host; Berichte unter
  `data/analysis/` (E10: 586.297 gültige Beobachtungen / 282 Stationen,
  Diesel: 591.280 / 284). Die Echtzahlen sind in
  `BEFUND-UX-MATH-2026-09-19.md`
  §5.8 nachgetragen.
- **Betrag (robust):** δ Median **+21,0 ct E10** (p10–p90 17,0–23,0,
  Spread 11,0) bzw. **+25,0 ct Diesel** (22,5–28,0, Spread 10,5) gegen
  17,0 ct angekündigt — Durchgabe-Median 123,5 % / 147,1 %. **R2
  bestätigt:** Der Betrag muss aus den Daten geschätzt werden; ein Dummy
  auf die Ankündigung würde um 4–8 ct unterkorrigieren. E10 und Diesel
  brauchen getrennte δ.
- **Verzögerung (nicht übernommen):** bimodal und sortenverschieden
  (E10-Median 0 Tage mit Nebencluster +6, Diesel-Median +9 Tage mit
  Streuung bei 0) — synchron über Stationen, also ein Marktmerkmal,
  keine individuelle Trägheit. Ob ein zweites Ereignis Anfang Juli oder
  ein Detektions-Artefakt des langen Fensters (Detektion über den vollen
  Export, nicht nur ±14 d) dahintersteht, klärt der Tagesmedian-Plot —
  bis dahin trägt sie keine Szenario-Mischung (R5.1 wartet).
- **Substanz:** je Station exakt 24/24 Slots (de facto Stundenraster,
  kein Puffer); `se_ct` in rund einem Drittel der Zeilen nicht
  berechenbar (`nan`: Tagesblock-Bootstrap auf lückenhafter Slot-Matrix;
  δ als Median über gematchte Slots unberührt). R2 braucht dafür ein
  SE-Handling.
- **Simulation verifiziert:** `--simulate` reproduziert die
  §5.10-Tabellen (Szenario C, 01.01.: Bias −15,37 ct, `P_besser = 0,920`
  bei Wahrheit +10,0 ct; Projektions-Lemmata identisch) — Mechanik und
  Vorzeichen des Befunds stehen.
- **Dabei gefunden, nicht geändert** (Muster aus B0): `se_ct`-Darstellung
  `nan` statt `—` in `build_report`; Detektionsfenster auf das
  Messfenster begrenzen; Diesel-`announced-ct` 17,0 (Kalender) vs. 14,04
  (DATENWERKZEUGE-Beispiel) — betrifft nur die Prozent-Relation, die
  absoluten δ stehen. Alle drei warten auf die H-/R-Arbeit, nicht auf
  einen eigenen Patch.
- Nachweis: keine Code-Änderung — Messung auf dem NAS, Nachtrag im
  Befund, A16 in [TODO.md](../planung/TODO.md) geschlossen. Relevante Suites grün
  (`test_ledger_drift.py`, `test_operations.py`, `test_regime_check.py`).

## [0.59.0] – 2026-09-19

**B4 — Navigation 3+1 und „Jetzt“ entschlackt
(UX/Mathe-Befund, Teil 4).**

- **Bottom-Bar 3+1:** Die Haupt-Tab-Regel ist `Jetzt · Woche · Stationen`;
  `Labor`, `Ich`, `System` und `Glossar` leben hinter einem einzigen
  „Mehr“-Eintrag. Mobil öffnet er das Studio-Blatt (nicht-modal; Fokus springt
  auf die aktive Zeile, Escape schließt, Hintergrund bleibt bedienbar), am
  Desktop markiert eine „Studio“-Gruppe die vier Einträge in der Seitenleiste.
  Jede Blatt-Zeile trägt ihre Erklär-Note („Labor · Verstehen, warum die App
  das sagt“); der aktive Studio-Bereich zeigt am „Mehr“-Eintrag
  `aria-current`. Die Ansichten selbst bleiben unverändert und verlieren nur
  ihren Haupttab-Status; Alarm-Pille und Update-Banner bleiben im globalen
  Kopf. Das URL-Schema ist kompromisslos unangetastet: `?tab=labor`,
  `?tab=ich`, `?tab=system`, `?tab=glossar` (inkl. `?section=…`) bleiben
  auflösbar — der Routing-Code ist gar nicht angefasst.
- **„Jetzt“ entschlacken:** Die Stationszeilen-Liste verlässt die Ansicht
  (sie lebt nur noch in „Stationen“), der Tagesstreifen startet eingeklappt,
  die Umweg-Zeile bleibt. „Heute im Blick“ hält die drei Faktenzeilen
  sichtbar (Wireframe §1.4.1: nur der Streifen klappt); ohne Empfehlung fällt
  der Freitext-Satz weg, weil die Karte denselben Inhalt schon kompakter
  zeigt — mit Empfehlung bleibt er, weil er Referenz und persönliche
  Ersparnis benennt (O19).
- **Scrolltiefen-Ratchet, abschnittsweit:** Der „Jetzt“-Abschnitt
  (`section[aria-labelledby="jetzt-title"]`) bleibt bei 390×844 auf ≤ 1,5
  Viewports (gemessen 1,23); die gesamte Seitenhöhe wird protokolliert, aber
  nicht geratchtet. Eine Vollseiten-Lesung ist konstruktionsbedingt nicht
  erreichbar: Die ganze Seite inkl. des globalen Kopfes (C13: Titel,
  Alarm-Pille, Update-Banner; 271 px) misst 1,77 Viewports — der Überschuss
  über 1,5 liegt am Kopf und dem restlichen Inhalt, nicht am Abschnitt. C13
  ist am 18.09.2026 als *bewusst nicht verdichtet* geschlossen; der
  Befund-Verweis bleibt als Hinweis, dass die Zahl gegen die C13-Entscheidung
  zu lesen ist.
- **S0-Normalisierung (Nebenbefund des Batches):** Echte
  `stats_summary`-Ausfälle liefert der Server als HTTP-200-Fehler-Körper
  (`{"error_code": …}`) — die GUI ließ ihn als Summary durch, und „System“
  stürzte auf einem frischen Server an `data.quality_metrics`. Die
  Overview-Ebene normalisiert solche Körper jetzt zu einem Fehler-Zustand
  (kein `data`): „Labor“, „Ich“ und „System“ zeigen den ehrlichen
  Lade-Fehler mit Grund statt Weißbild oder unzutreffender Leere; der Gate
  sagt „kein Engine-Lauf“ genau dann, wenn es keine Summary gibt.
- Tests: 8 neue B4-Ratchet-Fälle in `AppNav.test.tsx`, „Jetzt“-Fälle in
  `now.test.ts`/`Jetzt.test.tsx`, der gemeinsame e2e-Helfer `e2e/nav.ts`
  (Klick auf die 3+1-Navigation inkl. Studio-Blatt), Alltag-e2e 38/38 gegen
  den leeren S0-Server, Demo-e2e 46 grün (14 bewusst übersprungen).
  Lighthouse: keine neuen Assets; das Blatt ist fest positioniert und der
  Streifen initial geschlossen — kein CLS, Budgets unangetastet.

## [0.58.0] – 2026-09-19

**B3 — Mehrtage & Kerne (M2, M4) des UX/Mathe-Befunds.**

- **Day-Pair-Bootstrap:** Aufeinanderfolgende Prognose-Kalendertage ziehen
  aufeinanderfolgende Trainingsblöcke (`TANKAPP_DAYPAIR`, Default an). Aus
  bleibt bitgleich zum Stand vor 0.58.0. Paare, deren späterer Trainingstag
  auf einer deklarierten Regime-Kante liegt, fallen heraus (R2); ohne gültiges
  Paar unabhängig. CLI: `--day-pair` / `--no-day-pair`.
- **Publizierter Kern `profile_ar2`:** Default von App, Backtest und CLI ist
  das Slot-Profil (gemessen besser als das Eine-Schritt-Ensemble). `ensemble`
  und `harmonic_ar2` bleiben Schalter. Backtest und Veröffentlichung messen
  denselben Pfad (`backtest_model_kind` = `model_kind`).
- **M4-Folgepunkt sichtbar:** `ensemble.horizon_weights` (`not_estimated`) und
  `horizon_kernel.mase` im Backtest-Bericht. Keine zweite Mischung nach
  Horizont.
- Cache-Schema 5 (Fingerprint `day_pair`). Compose reicht
  `TANKAPP_MODEL_KIND` / `TANKAPP_DAYPAIR` / `TANKAPP_SHARED_DRAWS` durch.

## [0.57.0] – 2026-09-19

**B2 — Kalibrierungsschicht des UX/Mathe-Befunds.**

- Neue monotone PIT-Rekalibrierung für **24-h**-Bootstrap-Pfade: PAVA lernt aus
  den B0-Rolling-Backtest-Paaren eine CDF und legt nur Draw-Ränge um; gemeinsame
  Ziehungen und die 12-Uhr-Regel bleiben erhalten. Ein zeitlicher 2/3-zu-1/3-
  Holdout prüft Quantil-Abdeckung und verbietet eine PICP95-Verschlechterung
  von mehr als 2 Prozentpunkten.
- Kein Leakage: Ein akzeptierter Kandidat gilt frühestens im folgenden
  Modell-Lauf. Herkunft (`model_kind`, `shared_draws`) muss exakt passen;
  Regime-Fenster bleiben aus dem Training und der Regime-Kalender blockiert
  die Anwendung bis 45 lokale Tage nach einer Kante (01.10.–15.11.2026).
  Modellartefakte sind Schema 3,
  der Backtest-Cache Schema 4; Schema-2-Artefakte bleiben lesbar und explizit
  unkalibriert.
- `TANKAPP_CALIBRATION=0` ermöglicht die dokumentierte A/B-Gegenmessung;
  Compose und `nas-up` reichen den Schalter durch. Forecasts veröffentlichen
  getrennt aktive `calibration`/`calibrated` und den neuen
  `calibration_candidate`; das Labor zeigt beides als PIT-Kachel. Advice-
  Snapshots tragen den technischen Zustand beim Emit, daher weist der Ledger
  den Brier für roh/PIT getrennt aus (Altbestand sichtbar als `unknown`).
- Das M7-Ledger-Gate braucht jetzt neben dem Brier-Intervall gegen Basis- und
  Klima-Referenz ein Tagesblock-Intervall der Reliability-Steigung, das 1
  enthält. Schwellen-Auto-Apply darf ausschließlich €-/Zeit-/Umweg-Schwellen
  verschieben; Prozent-Gates werden nicht mehr „zurechtgeregelt“.

## [0.56.0] – 2026-09-19

**B0 des UX/Mathe-Befunds: Messgrundlagen — unsichtbar, bitgleich.**
Die Engine tat bis 0.55.2 drei Dinge stumm: Sie stauchte instabile
AR(2)-Koeffizienten (×0,9, bis zu 100-mal, dann φ = 0), sie mischte zwei
Modellkerne mit Gewichten, deren Streuung niemand kannte, und die
12-Uhr-Projektion zog Punkte in Pools, ohne dass zu sehen war, wie viele.
Dazu warf der Backtest die Information weg, die eine Kalibrierung braucht:
**wo** die Beobachtung in der vorhergesagten Verteilung lag. Dieses Release
macht das sichtbar und ändert **keine Prognosezahl** — kein Nutzertext, kein
Band, keine Empfehlung bewegt sich.

### Bitgleich, bewiesen

- **Invarianz-Test** (`tests/test_b0_invariance.py`,
  `tests/fixtures/b0_invariance.json`): Fit-Artefakt, 24-h-Prognosen und
  Bootstrap-Pfade beider Kerne und des Ensembles (gemeinsame und unabhängige
  Ziehung), die 72-h-Prognose des veröffentlichten Ensembles und die
  Backtest-Kennzahlen werden gegen eine Fixture verglichen, die **vor** der
  ersten B0-Änderung aus dem alten Code erzeugt wurde. `predict` liefert mit
  und ohne `diagnostics`-Dict dieselben Zahlen; ein leerer Regime-Kalender
  (Engine-Default) ist bitgleich zu 0.55.2.

### Zähler im Modell-Artefakt (`engine/models.py`)

- **`ar_shrink_events`, `ar_state_reset`, `ar_detail`:** Zahl der
  ×0,9-Schritte des Stabilitätsnetzes, ob der AR-Zustand am Cutoff auf 0
  gesetzt wurde, und je Kern der Grund eines Rückfalls auf φ = 0
  (`too_few_points`, `too_few_triples`, `zero_variance`, `not_stabilised`)
  samt Wurzelradius vor/nach dem Stauchen. Vorher gab es dafür keine Spur.
- **`ensemble.weight_spread`:** dieselben inversen MASE-Gewichte wie
  `ensemble.weights`, aber je 288-Slot-Block des Validierungsfensters —
  `std`, `range`, und wie oft welcher Kern vorn lag. Antwort auf die Frage aus
  M4, ob 0,51/0,49 ein stabiles Unentschieden ist oder das Mittel wilder
  Tageswechsel. Die veröffentlichten Gewichte bleiben die des Gesamtfensters.
- **`pava_pool_stats`:** Anzahl und Größe der PAVA-Pools der 12-Uhr-Projektion
  je Segment, Anteil veränderter Bootstrap-Pfade und -Punkte, veränderte
  Punkte je Quantilspalte. **Abweichung vom Befund:** kein Artefakt-Feld,
  sondern eine `predict`-Diagnose (`predict(..., diagnostics={})`), weil PAVA
  erst in der Prognose läuft; `engine forecast` und die App-Veröffentlichung
  tragen sie je Prognose.

### Backtest: PIT-Paare mit Regime-Marker (`engine/backtest.py`)

- **PIT je Zeile:** Mittelrang der Beobachtung unter den Bootstrap-Pfaden
  (`(#Pfade < y + ½·#Pfade = y) / #endliche Pfade`) als Spalte `pit` in
  `predictions.csv.gz`, für 24 h **und** die Mehrtage-Fenster (72/168 h, neue
  Spalte `horizon_hours`; die CLI schreibt diese Zeilen jetzt zusätzlich —
  wer die Datei selbst liest, filtert auf `horizon_hours == 0`). Im Bericht je
  Station und Horizont als 40-Klassen-Histogramm mit `coverage[q]`,
  `interval_95` und `mean`, jeweils `all` und `break_free`. Das ist der
  Trainingsstoff für die Kalibrierungsschicht (B2).
- **Regime-Kalender statt bloßem Marker** (§5.7-Nachtrag des Befunds):
  `Config.regimes` mit `announced_local`, `kind` (`tax_step`/`price_cap`),
  `fuel`, `announced_value` (ct/L mit Vorzeichen), `status`
  (`announced`/`detected`/`in_force`/`unknown`) und `source`. Ein bloßer
  Zeitstempel hätte im Oktober die Frage „welche Kante, wie groß, woher
  gewusst“ nicht beantworten können; R1–R3 brauchen dieselben Felder.
  Normalisierung wie `price_law_local`: mehrdeutige Wanduhrzeiten, unbekannte
  Felder und Sorten werden abgelehnt, nicht verschoben.
- **`regime_breaks_in_window`:** deklarierte Kanten und die im Fenster
  (Datum, Art, Sorte, Betrag, Status, Quelle), `count`, überspannende Folds
  und Zeilen, `metrics_break_free`. Politik **`flagged_not_excluded`**:
  Kennzahlen über eine Kante sind als Modellgüte nicht lesbar (§5.4.3) — sie
  werden ausgewiesen, nicht stillschweigend entfernt. Jede Zeile trägt
  `regime_break_spanned`, jeder Fold `regime_break_spanned`/`regime_breaks`.
- **`ar_shrink`** summiert Stauchungen, Zustands-Resets und Rückfallgründe
  über alle Folds; **`model_kind`/`shared_draws`** nennen, was gemessen wurde.
- CLI: `--regime-break LOKALZEIT` (mehrfach) für alle Datenbefehle,
  `engine backtest --kind harmonic_ar2|profile_ar2|ensemble` und
  `--shared-draws`. Default ist der Stand vor 0.56.0.

### App: Kalender durchgereicht, Messfelder veröffentlicht

- **`TANKAPP_REGIMES`** (`app/regimes.py`, `Settings.regimes`,
  `engine_config`): leer = die vier bekannten Termine (Mai-Juni-Rabatt 2026
  Start/Ende im Archiv, 01.10.2026 −17 ct/L angekündigt, 01.01.2027 +17 ct/L
  angekündigt; Koalitionseinigung vom 19.09.2026), `0`/`off`
  = kein Kalender, JSON-Liste oder `.json`-Pfad = eigener Kalender. Der
  Spritpreisdeckel ist **kein** eigener Eintrag, solange seine Ausgestaltung
  offen ist (A15). Ein kaputter Kalender bricht `Settings.from_env` mit Grund
  ab — das unmarkierte Übergangsfenster ist der Fehler, vor dem §5.7 warnt.
  Gerechnet wird mit dem Kalender in 0.56.0 **nichts**; das sind R1–R3 mit
  eigenem Schalter. `ops/nas/app/compose.yml` reicht die Variable durch.
- **Veröffentlichung je Station** (`runtime/engine/forecasts/*.json`,
  `GET /api/v1/forecast`): `ar_shrink_events`, `ar_state_reset`, `ar_detail`,
  `pava_pool_stats`, `pit` (eigene Station), `regime_breaks_in_window`,
  `ar_shrink`, `backtest_model_kind`, `backtest_shared_draws`. Der
  Backtest-Cache steigt auf Schema 3 (Einträge aus 0.55.2 werden einmal neu
  gerechnet). Die GUI liest keines der Felder; Größenzuwachs der
  Veröffentlichung < 1 % des 7,28-MB-Bezugswerts (O22).

### Dabei gefunden — nicht in B0 geändert, weil B0 bitgleich sein muss

- **Der Backtest misst nicht das veröffentlichte Modell.** `run_backtest` und
  der Modell-Lauf messen per Default `harmonic_ar2` mit unabhängiger
  Tagesblock-Ziehung (Stand vor A10/A11); die App veröffentlicht seit 0.31.0
  das `ensemble` mit gemeinsamer Ziehung. PICP-Badge, Güte-Gate und
  Rolling-PICP beschreiben also ein anderes Modell als das gezeigte Band.
  Seit diesem Release nennt die Veröffentlichung beides
  (`backtest_model_kind` neben `model_kind`) und beide Läufe sind per CLI
  möglich; das Umschalten ist eine Messentscheidung für B3 und steht in
  [docs/planung/LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis).
- **Referenzmessung PICP/Brier/MASE je Station nicht gelaufen:** In der
  Entwicklungsumgebung liegen keine NAS-Daten; das Rezept (zwei Backtests je
  Bestand, Felder je Station) steht in
  [docs/referenz/ENGINE.md](../referenz/ENGINE.md#messgrundlagen-b0-seit-0560). Brier gibt es
  nur global je P-Quelle aus dem Advice-Ledger, nicht je Station — so benannt
  statt behauptet.

### Nachweis

- Neu: `tests/test_b0_invariance.py` (10), `tests/test_b0_counters.py` (16),
  `tests/test_b0_pit_regime.py` (21), `tests/test_b0_app.py` (11); die
  CLI-Rundreise prüft `pava_pool_stats` in `engine forecast`. Doku:
  [ENGINE.md](../referenz/ENGINE.md#messgrundlagen-b0-seit-0560) (neuer Abschnitt),
  [API.md](../referenz/API.md#forecast-messfelder-b0-seit-0560),
  [BETRIEB.md](../betrieb/BETRIEB.md#regime-kalender-b0-seit-0560),
  [LUECKEN.md](../planung/LUECKEN.md). Testzahlen stehen in der Erledigt-Zeile von
  [TODO.md](../planung/TODO.md) nach dem vollständigen Lauf.

## [0.55.2] – 2026-09-19

**Die Mobil-Suite maß die falsche Breite.** Beide Playwright-Konfigurationen
prüften ausschließlich 390 px — ausgerechnet die Breite, bei der die
gemeldeten Defekte aus 0.55.0 *nicht* auftraten. Der Nutzer meldete ein
Pixel 9 (412 px), gefunden wurden die Fehler bei 320/360/412. Sogar der Test
mit dem Namen „Echte Stationsnamen sprengen kein Raster (**Pixel 9**)" lief
auf 390 px. Die Suite konnte den gemeldeten Fehler also gar nicht sehen; dass
sie ihn nach dem Fix bestätigte, lag an den nachgereichten Messungen von Hand.

- **Neues Projekt `narrow` (320 × 720).** 320 statt 412 px, weil es der
  härtere Fall ist: Was dort trägt, trägt auf jedem breiteren Handy. Es ist
  die schmalste Breite, die im Feld noch vorkommt.
- **Beim ersten Lauf sofort einen echten Überlauf gefunden:** Die Job-Karte
  „Beleg-Verarbeitung" in „System" brauchte 207 px in einem 196-px-Kasten.
  Ursache ist das Flexbox-Standardverhalten — als Flex-Kinder haben Titel und
  Status `min-width: auto` und schrumpfen nicht unter ihren Inhalt, der
  längste Jobname sprengt damit die Karte. Jetzt `min-w-0` plus `truncate`
  für den Titel und `shrink-0` für Symbol und Status: Der Name wird sichtbar
  gekürzt, statt zu überlaufen.

### Ratchet

- **M2**: Die Demo-Konfiguration muss eine Breite ≤ 360 px messen. Ohne diese
  Zusage kann das schmale Projekt still wieder verschwinden — und genau dieser
  blinde Fleck hat die ursprüngliche Meldung erst nötig gemacht. Gegenprobe
  gefahren: Ohne `narrow` meldet der Test „schmalste geprüfte Breite ist
  390 px".

## [0.55.1] – 2026-09-19

**Tippziele durchgemessen statt geschätzt.** Nach den Layout- und
Textkorrekturen aus 0.55.0 habe ich alle sechs Bereiche am echten Browser
vermessen: Überlauf bei 320/375/412 px und im Querformat (915×412), dazu
jedes sichtbare Bedienelement gegen die 44-px-Regel. Kein Bereich scrollt
mehr waagerecht — aber zwei Tippziele waren zu klein, und beide fielen bisher
durch die Prüfung, weil die Regel sie gar nicht erfasste.

- **Das Logo in der Kopfzeile war 40×40 px — auf allen sechs Bereichen.** Auf
  dem Handy bleibt vom Startseiten-Link nur das Symbol übrig, die Wortmarke
  steht erst ab `sm`. Die 44-px-Regel fasst Links absichtlich nur über die
  Klasse `tap-44` (sonst würde jeder Fließtext-Link zum Klotz) — und genau die
  fehlte hier.
- **Die drei Aufklapper kamen nur auf 32–40 px.** `summary` stand nicht in der
  44-px-Liste, obwohl es ein Tippziel wie ein Knopf ist: „Annahmen“ in
  „Jetzt“, „Für Neugierige“ und „Selbst prüfen“ im „Labor“. Die Höhe kam
  allein aus der Polsterung. Jetzt steht `summary` in der Regel; damit der
  Text im gewachsenen Kasten mittig bleibt, zusätzlich `display: flex`.

### Ratchets

- **C5**: `summary` gehört in die 44-px-Selektorliste; der Startseiten-Link
  trägt `tap-44`. Beide Gegenproben gefahren — der wiederhergestellte Fehler
  fällt auf.
- **Zwei Fehlalarm-Lücken im bestehenden C5-Test geschlossen.** Er suchte die
  Selektoren im gesamten `pointer: coarse`-Block, ohne Kommentare zu
  entfernen: Mein eigener Begründungstext enthielt das Wort „summary“ und
  färbte die Prüfung grün, obwohl der Selektor fehlte. Zweite Lücke: Ein
  `summary`-Block weiter unten (`display: flex`) genügte dem `toContain`
  ebenfalls. Geprüft wird jetzt die Selektorliste **vor**
  `min-height: 44px`, auf kommentarfreiem CSS.

## [0.55.0] – 2026-09-18

**Mobil nachgebessert (Nutzer-Feedback 18.09.2026: „Die mobile Variante auf einem Pixel 9 ist noch nicht optimal — die Anzeige der 3 Stationen im Bereich ‚Jetzt‘ ist zu breit und ragt aus dem Bild“).** Gemessen wurde am echten Browser auf 320/360/390/412 px, nicht nur auf den 390 px der Suite. Der gemeldete Überlauf war ein Symptom von zwei Ursachen, die beide tiefer lagen als die betroffene Karte — und eine davon hatte die Testsuite bisher strukturell nicht sehen können.

### Die drei Stationen ragen nicht mehr aus dem Bild

- **Ursache: `grid` ohne Spaltenangabe.** Ein Raster mit `gap`, aber ohne
  `grid-cols-*`, legt eine implizite Spur an, deren Minimum `auto` ist — die
  Spur wächst also auf die `min-content`-Breite des breitesten Kindes, statt
  sich auf die Elternbreite zu beschränken. Ein langer Stationsname („ESSO
  STATION FRANKFURT MAIN FRIEDBERGER LANDSTR. 244“) zog das Raster damit über
  den Bildrand. Nachgemessen: 496 px Inhalt in einem 330 px breiten Kasten,
  nach dem Fix 330 in 330. Betroffen waren **30 Raster** in allen Bereichen,
  auch solche, die Spalten nur ab `sm:`/`lg:` definierten und mobil deshalb
  ohne Angabe dastanden.
- Die Namensspalte im 3er-Ranking bricht mobil jetzt zweizeilig um, statt die
  Preisspalte zu verdrängen.

### Warum das keine Prüfung gemerkt hat

- **Die Mobil-Suite maß sechsmal denselben Bereich.** `mobile.spec.ts` steuerte
  die Bereiche über `?tab=stations` und `?tab=week` an — die URL kennt aber
  `stationen` und `woche`. `tabFromUrlId()` fällt bei Unbekanntem still auf
  „Jetzt“ zurück, also lief die halbe Suite auf dem Einstieg und meldete
  trotzdem grün. Die Ids sind korrigiert, und `expectArea()` prüft vor jeder
  Messung, dass wirklich der gemeinte Bereich sichtbar ist.
- **Die Demo-Namen waren zu kurz**, um das Raster zu sprengen (14 statt bis zu
  56 Zeichen). Ein neuer Test schiebt echte Stationsnamen in Frankfurter Länge
  ein und misst 412 × 915 (Pixel 9) zusätzlich zu 390 × 844.
- **Leaflet-Kacheln sind kein Überlauf.** Sie liegen bauartbedingt weit
  außerhalb des Rahmens und werden vom `overflow: hidden` des Containers
  beschnitten; `inClipper()` nimmt sie deshalb aus, statt sie als Fund zu
  melden.

### Jede Größenklasse auf Knöpfen war wirkungslos

- **Ursache: ein ungeschichtetes `button, select, input { font: inherit }`.**
  Ungeschichtetes CSS gewinnt in der Kaskade gegen **jede** `@layer`, also auch
  gegen Tailwinds `utilities`; die Kurzform `font:` setzt `font-size` mit
  zurück. Am Demo-Stand zeigten dadurch **122 Bedienelemente** die geerbten
  16 px statt ihrer Klasse (`text-xs`, `text-sm`, `text-[0.625rem]`).
  Sichtbar war das unten in der Leiste: „Stationen“ brauchte 70 px in einer
  64-px-Zelle und stand als „Statio…“ da, „System“ zusätzlich bei 320 px.
- Die Regel liegt jetzt in `@layer base` und setzt `font-family` statt `font:`.
  Damit stimmen alle Größen wieder, und die Leiste zeigt bei **320 bis 412 px**
  alle sechs Namen vollständig — ohne ein Label zu kürzen.
- **Tippfelder halten auf Touch-Geräten ausdrücklich 16 px.** Safari auf iOS
  zoomt beim Fokus in jedes kleinere Feld. Das fiel vorher nicht auf, weil das
  fehlerhafte `font: inherit` ohnehin alles auf 16 px zwang — seit die Klassen
  wirken, wären es 12 px gewesen. `select` und Knöpfe bleiben kompakt, sie
  lösen den Zoom nicht aus.

### Karten-Pins halten ihren Text

- Preis- und Heimat-Pin hatten feste Kacheln (`iconSize` 60 × 26 bzw. 26 × 26).
  „Referenz“ braucht in 12-px-Monospace aber 57,8 px plus Polsterung: Die
  Schrift lief über die Pille aufs Kartenbild, das „€“ stand frei daneben
  (gemessen 69 px Inhalt in 60 px Kasten). Die Pins wachsen jetzt mit ihrem
  Inhalt (`width: max-content`) und sitzen per `translate` mittig auf der
  Koordinate — nachgemessen 0 px Abweichung bei allen sieben Pins.
- Das Touch-Ziel von 44 px steckt jetzt in der Polsterung des Pins statt in
  einem `::before` mit `inset: -9px`, das aus der eigenen Box ragte und in der
  Messung nicht von echtem Überlauf zu unterscheiden war.

### Texte aus Kundensicht

- **Ein Selbstwiderspruch ist weg.** Ohne Empfehlung sagte die Karte „Keine
  Prognose — Preise vergleichen“ und nannte drei Zeilen darunter als nächsten
  Schritt „Freitag 14:00–15:54 Uhr wäre noch besser (2,04 € weniger)“ — eine
  Prognosezahl auf zwei Nachkommastellen, also genau die Sicherheit, die die
  Karte gerade verneint hatte. Auf Stufe C nennt `nowSteps()` kein Fenster
  mehr (MICROCOPY §1: keine Sicherheit behaupten, die nicht gemessen ist); über
  den Bereich „Woche“ bleiben die Fenster erreichbar.
- „Tap“ → „Klick“ bzw. umformuliert (MICROCOPY §6 verbietet englische Wörter
  ohne Erklärung), „Tankstand nicht gepflegt“ → „nicht angegeben“ (Pflege ist
  Systemsprache), „Pflege in ‚Woche‘“ → „genauer einstellen in ‚Woche‘“,
  „Die Preise unten sind live.“ → „… sind gemessen.“ — das grenzt zugleich
  gegen die Prognose ab.

### „Set“ verlässt die Alltagsschirme

- **Das Wort war nirgends erklärt.** Das Polling-Set ist die Liste der
  Stationen, die der Collector abfragt — Einrichtungssprache. Auf dem
  Hauptschirm stand aber „Spanne im Set: 4,4 ct/L“, ohne dass irgendwo steht,
  welche Menge gemeint ist; im Glossar fehlte der Begriff. Jetzt benennt die
  Zeile ihre Fläche selbst: `Günstigste bis teuerste: <5,0> ct/L · <2,25> €
  bei <45> L`, ohne Empfehlung `… zwischen günstigster und teuerster Station
  liegen <5,0> ct/L`, und in der Belegmaske `Noch keine Station eingerichtet`.
  Das ist zugleich genauer — gerechnet wird über die Stationen mit **offenem
  Preis**, nicht über alles, was im Polling-Set steht.
- Auch der Leerzustand in „Stationen“ spricht deutsch: „Erst Stationen
  einrichten, dann der Atlas“ statt „Erst ein Set, dann der Atlas“.
- **In „System“ und „Labor“ bleibt „Polling-Set“ stehen.** Wer dort liest,
  richtet ein oder prüft nach; §6 lässt für diese Fläche ausdrücklich
  Betreibersprache zu. Die Regel steht als §5c in MICROCOPY.

### Widersprüche im Text (aus der Lesung am Gerät)

- **„Auto“ nannte eine Zahl, die die Automatik nie liefert.** Unter „Ich“ →
  „Fahrzeug“ stand `Auto (12 €/h · Nebenzeit)` und direkt darunter
  `0 = Auto: 10 €/h — gerade Nebenzeit`. Die Zwölf kam aus dem Profil, die
  Zehn aus der Uhrzeit-Regel. Ursache: Die Anzeige interpolierte
  `timeValueUsed` (= der gerechnete Wert, bei gesetztem Profil der manuelle)
  statt `autoZ.z` (= was die Automatik ergäbe). Dieselbe Verwechslung steckte
  in der Zeitwert-Auswahl unter „Stationen“ und in der Vorlesefassung des
  Schiebereglers. Jetzt zeigt jede „Auto“-Stelle den Automatik-Wert.
- **Der Hinweis beschrieb einen Zustand, der gar nicht galt.** Bei gesetztem
  Zeitwert greift die Automatik nicht — der Satz behauptete trotzdem im
  Präsens „gerade Nebenzeit“ und nannte die Regel „16 €/h von 16:30–20:00 Uhr,
  sonst 10 €/h“ als feste Zahlen. Jetzt trennt der Text die Fälle: „Fester
  Wert. Mit 0 rechnet die App nach Uhrzeit — gerade wären das 10 €/h
  (Nebenzeit).“
- **„4 Empfehlungen läuften noch und zählt erst nach der Abrechnung.“** Die
  Mehrzahl wurde als Suffix an den Singular gehängt (`läuft` + `en`); heraus
  kam ein erfundenes Verb neben einem Numerus-Bruch. Der Satz stand so in
  „Labor“ **und** in „System“. Unregelmäßige Verben brauchen die ganze Form:
  „4 Empfehlungen laufen noch und zählen erst nach der Abrechnung.“
- **„Erwartet 1,735 €/L · 0,2 ct/L günstiger erwartet ≈ 0,08 €“** — „erwartet“
  zweimal in einer Zeile, ohne dass der zweite Auftritt etwas hinzufügt. Die
  Zeile sagt jetzt, wogegen verglichen wird: „0,2 ct/L günstiger als jetzt“.

### Neue Ratchets

- **F3/§5d**: In `.tsx`-Nutzertext darf in der Nähe von „Auto“/„Automatik“
  nicht `timeValueUsed` interpoliert werden — dort gehört `autoZ.z` hin.
  Gegenprobe gefahren: Der wiederhergestellte Fehler fällt auf.
- **M1**: kein `grid` mit `gap`, aber ohne Spaltenangabe (nennt Datei, Zeile
  und Klassenliste).
- **U1**: kein ungeschichtetes `font:`-Kürzel; die Erbregel in `@layer base`
  darf keine `font-size` setzen; Tippfelder halten 16 px.
- **F3/§5c**: „Set“ steht in `now.ts`, `week.ts`, `stations.ts`, `strip.ts`
  und den vier Alltags-Views nicht mehr im Nutzertext (System/Labor
  ausgenommen). Der Ratchet fand beim ersten Lauf prompt eine Stelle, die ich
  übersehen hatte.
- **C5**: keine festen `iconSize`/`iconAnchor` an Karten-Pins; Links, die wie
  Knöpfe aussehen (runde Ecken **und** Hintergrund oder Rahmen), tragen
  `tap-44` — die 44-px-Regel greift bei `a` nur über diese Klasse, ein nackter
  Link bliebe auf Textzeilenhöhe. Alle sechs vorhandenen sind bereits richtig;
  der Ratchet hält den Stand.
- Die Dateisuche der Ratchets (U1, U6, M1, C5) stand dreimal wortgleich im
  Code und liegt jetzt einmal auf Modulebene.
- Alle neuen Ratchets sind per Gegenprobe geprüft: Wird der alte Stand
  wiederhergestellt, schlagen sie fehl.
- `playwright.demo.config.ts` akzeptiert wie die Hauptkonfiguration
  `PLAYWRIGHT_CHROMIUM_EXECUTABLE` — ohne diesen Haken war ausgerechnet die
  Mobil-Suite in abgeschotteten Umgebungen nicht lauffähig.

## [0.54.0] – 2026-09-18

**Batch 8 des Optimierungs-Befunds ist abgeschlossen — und damit der ganze Befund.** O28 und O41 kamen mit PR #154 auf `main`, ohne Versionswechsel; hier folgen die beiden ausstehenden Befunde **O32** und **O40** plus die Release-Arbeit, die der halbe Batch offen ließ. Vorab geprüft: Aus Batch 1–7 ist keine Folgeumsetzung offen — O22(d) ist mit 0.49.0 umgesetzt, das zweite automatische Backup-Ziel (B25) und das fehlende Form-Modell je Station stehen begründet in [TODO.md](../planung/TODO.md) bzw. [LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis).

### Die Belegmaske zeigt den Live-Preis (O32)

- **Preis und Alter stehen neben dem Feld.** Zwischen Empfehlung und Erfassung
  vergehen Minuten bis Stunden (Offline-Queue); das Preisfeld war aus dem
  Snapshot vorbefüllt und der Nutzer hatte keinen Vergleich — also entweder
  blind abtippen oder die Stationsanzeige suchen, zwei Wege, wo einer genügt.
  Jetzt sagt die Maske: „Jetzt an der Station: 1,719 €/L, gemeldet vor
  3 Minuten.“ Das Alter kommt aus `observed_at` der Meldung, ersatzweise aus
  `age_minutes` des Servers; fehlt **beides**, bleibt es ungenannt statt
  geschätzt, und ohne frischen Preis steht gar nichts da.
- **Eine Abweichung ab 1,0 ct/L ist markiert**, mit Richtung: „Deine Eingabe
  liegt 3,0 ct/L über dem gemeldeten Preis — gebucht wird, was du eingibst.“
  Die Schwelle ist bewusst grob: Sie soll das echte Auseinanderlaufen zeigen,
  nicht die dritte Nachkommastelle. Und sie korrigiert nichts — gezahlt hat
  der Nutzer, was an der Säule stand, nicht was die App weiß.
- Die Regel liegt als reine Funktion `fillPriceHint()` in `web/src/fills.ts`,
  nicht in der View (D1): Die Maske rendert, sie entscheidet nichts.

### Diagramme nennen ihre Werte (O40)

- **Die Textalternative beschreibt den Verlauf, nicht die Legende.** Vorher
  baute sie sich aus den Reihennamen — „Liniendiagramm: Erwarteter Preis,
  Band.“ Ein Screenreader erfuhr damit, **welche** Reihen ein Diagramm zeigt,
  aber nicht, wohin sie laufen. Neu: `web/src/chartAlt.ts` baut aus denselben
  Punkten, die gezeichnet werden, einen Satz mit Zahlen — Anfang, Ende,
  Richtung und Tief/Hoch bei Linien (`Erwarteter Preis fällt von 1,780 €/L
  auf 1,710 €/L`), Spanne bei Bändern, Umfang/Spanne/Mitte beim Histogramm,
  Verteilung und beide Ausschläge mit Stationsnamen bei den Balken, mittlere
  Abweichung von der Diagonalen samt Richtung beim Kalibrierungs-Plot.
- **Tief und Hoch nur, wenn sie nicht die Endpunkte sind** — sonst stünde
  dieselbe Zahl dreimal im Satz. Alle Zahlen laufen über die Formatter aus
  `data.ts` (MICROCOPY §3, de-DE mit Komma), und keine Funktion erfindet einen
  Wert: Ohne Punkte gibt es den ehrlichen Kurztext („Liniendiagramm ohne
  Werte.“) statt einer gerundeten Null.
- **Jedes Diagramm hat ein eigenes `aria-label`.** Vorher hießen alle
  „Diagramm“ — im Bereich „Labor“ liegen vier davon in einer Ansicht, für eine
  Vorleserin nicht unterscheidbar. Die fünf Aufrufstellen in „Labor“ und
  „Stationen“ benennen jetzt ihr Diagramm („Prognose-Fächer“, „Versprochen
  gegen eingetroffen“, „Preis-Abstand je Station · Frankfurt“, „Tageskurve der
  Backtest-Zeile“, „Preisverlauf der Station“).
- **Die Farbregel ist keine Textalternative mehr.** Der alte Balken-Rückfall
  sagte „grün = positiv, rot = negativ“ — eine Information, die genau dem
  fehlt, der die Beschreibung liest. Jetzt zählt der Satz die Seiten und nennt
  die Ausreißer, blasse (nicht signifikante) Balken ausdrücklich als solche.

### Nebenbefund aus der Umsetzung

- **`LineChart` hatte `xFmt` als Default-Parameter** (Datum/Uhrzeit). Für den
  Tooltip stimmt das — die meisten Reihen tragen Epoch-Millisekunden. Die
  Textalternative hätte damit aber auch die Stundenachse der Backtest-Tageskurve
  (0–24) als Datum vorgelesen. Der Default wandert deshalb an die eine Stelle,
  die ihn braucht; in der Beschreibung wird die x-Position nur genannt, wenn
  der Aufrufer sie ausdrücklich benennt.

### Doku und Prüfstand

- Der Optimierungs-Befund trägt den
  Umsetzungsvermerk je Check; [LUECKEN.md](../planung/LUECKEN.md) und
  [TODO.md](../planung/TODO.md) stehen auf 0.54.0. **Ehrlich dazu:** O28 und O41 lagen
  seit PR #154 auf `main`, ohne dass Version, CHANGELOG oder Befund es sagten —
  der Befund behauptete im Kopf weiterhin „offen ist damit nur noch Batch 8“.
  Das ist mit diesem Eintrag geradegezogen.
- Neu: `web/src/chartAlt.test.ts` (20 Fälle — die Regeln der Sätze, inklusive
  „erfindet ohne Daten nichts“), der O40-Ratchet in `web/src/a11y.test.ts`
  (5 Fälle gegen echtes SVG-Markup: jede Instanz mit mindestens einer
  formatierten Zahl, Labels einer Ansicht paarweise verschieden, kein
  `aria-label="Diagramm"` mehr in den Bausteinen), O32 in `web/src/fills.test.ts`
  (8) und `web/src/views/Ich.test.tsx` (3).
- Nachweis: **1129 Pytest**, **1180 Vitest** (vorher 1144), `ruff check` +
  `ruff format --check`, `npm --prefix web run build`, und beide
  Browser-Suiten über den in
  [QUALITAET.md](../entwicklung/QUALITAET.md#e2e-ohne-mocks-seit-0380) beschriebenen
  `@sparticuz/chromium`-Weg: Alltagssuite **38/38 grün** gegen einen leeren
  Server, Demo- plus Mobil-Suite **25 grün / 11 skipped** gegen den
  Demo-Stack.

### Arbeitsliste geschlossen, `docs/` aufgeräumt (Nachtrag am selben Tag)

- **Die vier verbliebenen Arbeitspunkte sind als *nicht nötig* geschlossen** —
  Entscheidung des Betreibers nach Abschluss des Befunds: **B25** (zweites
  automatisches Backup-Ziel: bräuchte ein zweites Gerät, das es im Haushalt
  nicht gibt — Alarm, Generationen und die manuelle Zweitkopie stehen),
  **C13** (mobile Kopfzeile: 0.53.0 hat die Verdichtung gebracht, die
  restlichen 197 px sind Steuerzeilen), **B22** (`bootstrap_samples`: würde
  MASE/PICP/MPIW verschieben und Laufzeit sparen, die niemanden stört) und
  **C12** (Desktop-Zweispalter: Umbau aller Ansichten ohne Beschwerde).
  Ebenso die vier Betriebsaufgaben — B30-DoD-Backtest (der Mischbestand, gegen
  den er zu rechnen wäre, existiert produktiv nicht mehr), die Nachher-Messung
  des Modell-Laufs, das Lighthouse-Budget (bleibt Warnung: gemessen 0,97–0,98,
  ein hartes Gate scheiterte irgendwann an der CI-Läufer-Auslastung) und die
  Pi-Sichtprüfung der Fallback-GUI. Gründe je Punkt in
  [TODO.md](../adr/0002-PRODUKTUMFANG.md#entscheidung); **`docs/planung/TODO.md` hat
  damit keine offene Zeile mehr**, und in
  [LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis) trägt keine
  Zeile mehr die Marke „Arbeit“.
- **Fünf Dokumente sind ins [Archiv](../archiv/README.md) ausgelagert**, weil
  sie ihre Aufgabe erfüllt haben: der Optimierungs-Befund (O1–O44), der
  12-Uhr-Befund samt B30-Checkliste, der Text-Befund (T1–T13) und die
  Fallback-GUI-v2-Checkliste — deren eigener Schritt 6.2 genau diese
  Auslagerung verlangte und damit erledigt ist. Jedes trägt einen Banner mit
  Archivdatum, Ergebnis und Verweis auf das lebende Dokument. Gelöscht wurde
  nichts: `docs/` führt jetzt 17 lebende Dokumente, alles andere bleibt lesbar,
  weil Commits und Kommentare darauf zeigen. Nachgezogen sind **alle**
  Verweise — Markdown, Python-Docstrings und TypeScript-Kommentare (26
  Code-Dateien); `test_local_documentation_links_exist` bleibt grün.
- **Abhängigkeiten:** `tzdata >= 2026.4` (#137) und `matplotlib >= 3.11.2`
  (#136) sind gemergt.

## [0.53.0] – 2026-09-18

**Zwei Nutzerurteile vom 18.09.2026 sind umgesetzt: Der Mini-Verlauf in der
Stationszeile ist weg („niemand kann was mit dem Graphen anfangen“), und der
Einstieg „Jetzt“ ist auf dem Handy verdichtet („Zu lang auf mobil“) — gemessen
statt geschätzt, mit dem Entwurf als Maßstab.**

### Der Graph ohne Aussage ist weg („Stationen“)

- **Die Mini-Sparkline der Zeile ist entfallen.** Sie war 96 × 24 px, ohne
  Achse, ohne Zeitbezug und ohne y-Skala — eine Linie, die man nur erraten
  konnte; sie stand genau in der Zeile der gewählten Station, direkt vor dem
  Preis in €/L. Der Verlauf bleibt erreichbar und wird dort gezeigt, wo er
  lesbar ist: als eigener Knopf je Zeile (`Verlauf von <Station> ansehen`) im
  Stations-Detail, mit Achsen, Zeitraum-Umschalter und Lesehilfe. Damit ist
  `stripSparkline` (samt Test) und die `Sparkline`-Komponente entfernt; ein
  Ratchet in `views/Stationen.test.tsx` hält fest, dass in der Liste keine
  Linie ohne Achse zurückkommt.
- **Die Stationszeile hat mobil zwei Zeilen.** Vorher teilten sich Rang, Name,
  Marke, Preis, Netto-€ und drei Knöpfe eine Zeile: Für „Demo-Tank Ost“ blieben
  79 px, die Liste zeigte „Demo-T…“. Jetzt steht der Name in der ersten Zeile
  (volle Breite), Preis/Netto und die Knöpfe in der zweiten; ab `sm`
  unverändert eine Zeile (`sm:flex-nowrap`). Derselbe Grund, dieselbe Stelle:
  Der Name ist die Information, der Rest die Sortierhilfe.
- **In der Rangliste der Entscheidungskarte** („Keine klare Empfehlung“)
  entfällt die Marke auf 390 px (`hidden … sm:inline`) — sie fraß den
  Stationsnamen („Demo-T…“) und steht ohnehin im Station-Detail.

### „Jetzt“ mobil verdichtet

Gemessen im Sandkasten (390 × 844, Demo-Stack): Einstieg **2 530 px** gegen
**1 223 px** des Entwurfs (`ui-neuentwurf-mockup`, den die Nutzer kennen). Die
zwei Ausreißer waren genau die Blöcke, die §5.1 als Reihe bzw. als „kompakter
Tagesstreifen“ beschreibt:

| Block | vorher | jetzt | Entwurf |
|---|---|---|---|
| ② Drei Fakten | 409 px (drei gestapelte Karten) | 190 px | 88 px |
| ④ Heute im Blick | 706 px | 504 px | 138 px |
| **Einstieg gesamt** | **2 530 px** | **2 118 px** | 1 223 px |

- **② Drei Fakten als 3er-Reihe (§5.1, mobil der Primärfall):** Die ersten
  beiden Fakten stehen nebeneinander, der Tank-Fakt darunter über die volle
  Breite — seine Schnellauswahl „¼ ½ ¾ voll“ bräuchte in einer halben Spalte
  fünf Zeilen für den Hinweissatz (deshalb zwei Reihen, nicht drei Spalten à
  drei Karten). Ab `sm` unverändert drei gleich breite Karten. Dieselben Werte
  aus `nowFacts`; `views/Jetzt.test.tsx` prüft, dass kein Fakt per `hidden`
  verschwindet.
- **④ „Heute im Blick“ mit Zeilenliste statt Kacheln:** Auf 390 px belegten
  die drei Kennzahlen je eine eigene Karte (260 px). Mobil sind sie jetzt eine
  Zeilenliste aus derselben Quelle `nowDayPanel` (günstigste Stunde,
  Tagesmedian, jetzt), Desktop behält die drei Karten — dieselben Zahlen in
  zwei Anordnungen.
- **Der Tagesstreifen selbst bleibt bei 5 Spalten.** Die 19 Zellen des
  Entwurfs brauchen ≥ 1 280 px, 10 Spalten ≥ 640 px (sonst läuft „1,784“ aus
  der Zelle — genau der Befund vom 16.09.2026, gesichert im Ratchet
  `a11y.test.ts`); bei 390 px bleiben deshalb die 5 Spalten. Die Verdichtung
  kommt aus den Blöcken darüber, nicht aus kleinerer Schrift.
- **Neu: eine Mobil-Zusage im Browser statt nur in Unit-Tests**
  (`web/e2e/mobile.spec.ts`): Die drei Fakten stehen in höchstens zwei Reihen
  (Fakt 1 und 2 in einer), die Kennzahlen-Zeilenliste ist sichtbar und die
  Desktop-Karten sind es nicht. Der erste Lauf dieses Tests hat gleich einen
  eigenen Denkfehler gefunden (er erwartete alle drei Fakten in einer Reihe).

### Bewusst nicht angefasst

- **Die Kopfzeile bleibt mobil 197 px in vier Steuerzeilen** (Stadt,
  Kraftstoff, Profil, Alarm/Teilen/Aktualisieren). Sie weiter zu verdichten
  hieße, Steuerungen auszulagern (Blattmenü statt Zeile) — das ändert §5.1
  „Gemeinsame Kopfzeile“ und braucht eine eigene Entscheidung. Als offener
  Punkt mit Grund benannt in [LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis).
- **`reportAllChanges`/`startTime` in der Konsole ist kein TankApp-Fehler.**
  Der Stack besteht nur aus `<anonymous>`-Frames; die Offsets (`:2:19429`,
  `n.timeout (:2:5652)`) sind identisch mit dem bekannten Fehler der
  `web-vitals`-Kopie, die Chrome DevTools selbst injiziert. Zum Nachlesen (und
  für die Abgrenzung „VM-Skript ≠ eigene Datei“) in
  [BETRIEB.md](../betrieb/BETRIEB.md#reportallchangesstarttime-in-der-browser-konsole).

### Prüfungen

- `ruff check` + `ruff format --check`, **1116 pytest**, `npm --prefix web test`
  (**1144 Vitest**, 44 Dateien) und `npm --prefix web run build`.
- **Beide Playwright-Suiten laufen in dieser Umgebung** (Chromium aus
  `@sparticuz/chromium` mit den passenden NSS-Bibliotheken, Start der Suiten
  mit `PLAYWRIGHT_CHROMIUM_EXECUTABLE` bzw. der nicht versionierten
  `web/playwright.demo.local.config.ts`): Alltagssuite **38/38 grün** gegen
  einen leeren Server (`TANKAPP_TEST_URL`), Demo- plus Mobil-Suite
  **25 grün / 11 skipped** gegen den Demo-Stack (`ops/quality/demo_server.py`)
  — inklusive der neuen Verdichtungs-Zusage und der bestehenden Mobil-Zusagen
  (kein Querlauf, nichts ragt heraus, keine Zelle malt über ihre Box).

## [0.52.0] – 2026-09-18

**Batch 7 des Optimierungs-Befunds ist umgesetzt:** Betrieb, Rest. Kosten sind messbar und budgetiert, Sperren sitzen nicht mehr im Lesepfad, und was getestet wird, ist was läuft. Vorab geprüft: Aus Batch 1–6 war keine Folgeumsetzung offen — O22(d) ist mit 0.49.0 umgesetzt, das zweite automatische Backup-Ziel (B25) und das fehlende Form-Modell je Station stehen begründet in [TODO.md](../planung/TODO.md) bzw. [LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis).

### Billigere Antworten (O25)

- **gzip-Stufe 1 statt 6** für API-Antworten (`GZIP_LEVEL_API` in
  `app/server.py`). Gemessen im Sandkasten an einer Antwort in
  Veröffentlichungsgröße (2,08 MB JSON): **11,3 ms / 18,1 %** der Rohgröße gegen
  46,2 ms / 13,9 % bei Stufe 6 (146,1 ms bei Stufe 9) — Faktor ~4 bei ~4
  Prozentpunkten. Die CPU-Zeit fiel auf dem NAS bei jedem Poll an. Statische
  Assets komprimiert dieser Server gar nicht (content-hashierte Vite-Dateien,
  `immutable`), die teurere Stufe hätte keinen Abnehmer.
- **Revalidierung auf sechs weiteren Endpunkten:** `/decide`, `/stations`,
  `/heatmap`, `/stats/summary`, `/selection` (+ `/stations/selection`) und
  `/last_forecasts` tragen ein `ETag` und antworten auf `If-None-Match` mit
  `304` ohne Body und ohne Neuberechnung — vorher kannte nur `/overview` das
  Muster (B7). `LiveData.read_etag(route, params)` ist die eine Quelle; die
  Route gehört in den Wert, damit zwei Endpunkte beim selben Datenstand nicht
  dasselbe ETag tragen. Persönliche Endpunkte (`fills`, `profiles`, `episodes`,
  `advice/diary`) und die Influx-Pfade mit frei wählbarem Fenster (`series`,
  `forecast`, `day`) revalidieren bewusst nicht. Die GUI revalidiert selbst
  (`useResource`), `Cache-Control: no-store` bleibt stehen.

### Lesepfad ohne Sperre (O26)

- `record_snapshot` prüft **vor** der Sperre (`_peek_confirmation`, sperrenfreies
  Lesen), ob der Aufruf den Store überhaupt ändert: offene Episode vorhanden,
  letzter Snapshot dieselbe Entscheidung, keine Episode läuft ab. Nur sonst
  bleibt der Pfad ohne Thread- und Dateisperre; jeder Zweifel läuft weiter unter
  Sperre mit erneuter Prüfung. Vorher nahm jeder `/decide`-Poll die exklusive
  Sperre auf dem persönlichen Speicher — ein Beleg wartete hinter einer Abfrage,
  die nichts schreibt. Gemessen: **3,7 ms** Buchung bei 12 nebenläufigen Polls,
  genau eine Sperren-Akquise.
- Neu: `app.feedback.lock_stats()` zählt Akquisen und Wartezeit; der Block steht
  als `performance.store_lock` in `/api/v1/health`.

### Der Server misst sich selbst (O37)

- **`X-Process-Time`** je Antwort (200, 304, 404, statisch) in Sekunden —
  dieselbe Konvention wie gunicorn/nginx. Nur beantwortete Requests zählen, ein
  Keep-Alive-Timeout wird kein 65-s-Ausreißer.
- **`app/metrics.py`:** rollierendes Fenster über die letzten 200 Antworten,
  als `performance` in `/api/v1/health` — `p95_ms`, `max_ms`, `slowest_route`,
  je Route ab fünf Antworten `by_route`, dazu `budget_ms`.
- **`publication.parse_ms`/`parsed_at`:** Dauer und Zeitpunkt des letzten Pars
  **dieses** Datenstands (O23 macht ihn selten; wird er teuer, steht es hier).
  `null` heißt „für den aktuellen Stand hat noch niemand geparst", nie „0 ms".
- Budget in [docs/entwicklung/QUALITAET.md](../entwicklung/QUALITAET.md#selbstmessung-des-servers-seit-0520):
  p95 einer API-Antwort im LAN ≤ **300 ms** — als Zahl im Code
  (`REQUEST_BUDGET_MS`) und damit in jedem Health-Payload, nicht nur in der Doku.

### Aufbewahrung entschieden (O34)

- Der InfluxDB-Cron **rotiert**: `find /backup … -mtime +56 -delete` hinter dem
  `tar` — acht Wochenstände statt unbegrenzt (jeder enthält die ganze Historie).
  Begründung und der Verzicht auf eine Monatsstufe stehen in
  [docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#nas-influxdb-backup).
- Das **Roharchiv** ist als bewusst **nicht** gesichert benannt: per
  `history-sync` regenerierbar (~730 Downloads × 0,4 s ≈ 5 min für ein Jahr
  Bestand). Nicht regenerierbar sind die live gepollten Preise im Volume und die
  Bilanz in `runtime/` — beide haben eine Sicherung.

### Getestet wird, was läuft (O27)

- `ops/nas/app/Dockerfile` nennt `ARG PYTHON_VERSION=3.12` und
  `ARG NODE_VERSION=22` — vorher lief das Bild auf `python:3.14` / `node:26`,
  während die Pipeline gegen 3.11/3.12 prüfte und der web-Job die Node-Version
  des CI-Runners nahm. Die Matrix behält 3.11 (Pi-Collector) **und** 3.12
  (Bild), `web`-Job und `quality.yml` pinnen Node 22.
- `web/package.json` trägt `engines.node = "^22.12.0"` (Untergrenze aus vite 8 /
  vitest 5). `tzdata` kommt in Bild **und** Pipeline über
  `app/requirements.txt`, nicht über das Debian-Paket.
- Der CI-Job `nas-image` fährt die Suite **im Bild**: `docker run … pytest` nach
  `pip install -r requirements-dev.txt` — derselbe Interpreter, dieselben
  Paket-Versionen wie im Betrieb. Der Quellbaum wird gemountet, weil
  `.dockerignore` `tests/` und `docs/` ausschließt (beide liest die Suite).
- Ratchet: `tests/test_o27_build_parity.py` hält Dockerfile, Matrix, Node-Pins,
  `engines` und den Job zusammen — eine Zahl allein driftet wieder.
- Der erste Lauf in der CI hat genau das geliefert, wofür der Job da ist — zwei
  Driften, die der Suite auf dem Runner nicht auffielen:
  1. `ARG PYTHON_VERSION` stand **hinter** dem ersten `FROM` und galt damit nur
     für die Web-Stufe; `FROM python:${PYTHON_VERSION}-slim-bookworm` expandierte
     zu `python:-slim-bookworm` und der Build starb in 4 s. Beide ARGs stehen
     jetzt vor dem ersten `FROM` (Ratchet
     `test_jedes_from_arg_steht_vor_dem_ersten_from`).
  2. Im Bild gibt es kein `git` und kein `.git`, also war `/health.commit`
     `null` — `tests/test_e2e_demo.py::test_health_ohne_erfundene_werte` fiel
     mit 1 failed / 1112 passed. Der Check-Build übergibt jetzt
     `--build-arg TANKAPP_BUILD_COMMIT="$GITHUB_SHA"`, denselben Weg geht der
     Betrieb über `compose.yml` (Ratchet `test_check_bild_nennt_seinen_commit`).
     Lokal nachgestellt: ohne `git` im `PATH` fällt der Test, mit gesetzter
     Variable besteht er.

**Prüfung:** `ruff check` + `ruff format --check`, `pytest -q` (**1116 passed**,
davon 37 neu in `tests/test_o25_revalidation.py`, `test_o26_read_path_lock.py`,
`test_o37_server_metrics.py`, `test_o34_retention.py`, `test_o27_build_parity.py`),
`npm --prefix web test` (**1142 passed**, 44 Dateien) und `npm --prefix web run
build`. Die beiden Playwright-Suiten konnten in der Arbeitsumgebung nicht laufen
(Browser-Download blockiert) — sie liefen in der CI, Job `web` grün. Ebenso der
neue Lauf der Suite **im Bild**: grün, nach den zwei obigen Funden.

## [0.51.0] – 2026-09-18

**Schritt 3 des 12-Uhr-Befunds (B30) ist umgesetzt: Beobachtungen vor dem
Gesetz zählen in keinem Beobachtungs-Pfad mehr mit — und jeder Pfad sagt, was
er ausgeblendet hat.**

### Boden-Kante statt Mischbestand

- **Eine Kante, ein Baustein (`app/law.py`, `engine/selection.py::law_floor_split`):**
  Die Grenze ist `price_law_local` (`engine/config.py`, heute
  `2026-04-01T12:00` Europe/Berlin), als UTC-Instanz und als Label. Kein Pfad
  kodiert das Gesetz selbst — es bleibt Konfiguration. `TANKAPP_LAW_FLOOR=0`
  stellt den alten Mischbestand für Gegenmessungen wieder her.
- **Heatmap (`/api/v1/heatmap`):** Zellen zählen nur Beobachtungen ab der Kante;
  `law_floor` und `points_before_law` fahren im Payload mit. Der Schnitt liegt
  **vor** der Raster-Matrix — `ffill(limit=…)` hätte eine Vor-Gesetz-Beobachtung
  sonst als erste Zelle hinter der Kante wieder auftauchen lassen und die
  „Bodenkante" wäre eine Behauptung statt eines Schnitts.
- **Selektion (`/api/v1/selection`):** δ̂, Coverage und „billigste Stunde" nur
  aus Nach-Gesetz-Daten; `law_floor`, `points_before_law`, `days_before_law` im
  Payload. Liegt ein Stadt-Bestand ganz vor der Kante, liefert die Stadt eine
  `reason` statt eines erfundenen Rankings.
- **Kalibrierung (`engine/models.py::fit`):** `training_start` ist
  `max(nominal, Kante)`. Reicht der Nach-Gesetz-Bestand nicht für
  `min_train_days`, nennt der Fehler Kante und ausgeblendete Punkte statt
  „zu wenige Daten". Das Artefakt trägt `law_floor_active` und
  `pre_law_points_excluded` (Schema-Version bleibt 2 — die Felder sind additiv).
- **Offline-Werkzeuge:** `engine/station_comparison.py` (Preis-Zwillinge) und
  `analysis/station_selection.py` hatten **kein** Zeitfenster und mischten als
  einzige Pfade wirklich. Beide zählen ab der Kante, beide nennen sie im Report;
  CLI-Flags `--law-date` und `--ignore-law-floor`. Nebenbei:
  `analysis/station_selection.py` legte den Repo-Root nicht auf `sys.path` —
  der in [DATENWERKZEUGE.md](../referenz/DATENWERKZEUGE.md) dokumentierte Aufruf brach
  mit `No module named 'engine'` ab.
- **Messung statt Behauptung:** Der Modell-Lauf schreibt `law_quality` in den
  Publikations-Index (`runtime/engine/current.json`, auch im Fehler-Fall):
  `points_total`, `points_before_law`, `gapfill_events_before_law`, `by_fuel`.
  `gapfill_quality.events_before_law` zählt, wie viel Vorsgesetzliches die
  Archiv-Auffüllung nachzieht.
- **GUI:** Heatmap (Datenreichweite-Zeile) und „Preis-Abstand je Station" sagen
  in Berliner Zeit, ab wann gezählt wird und wie viele Preise davor liegen
  (`lawFloorNote`, `web/src/data.ts`); fehlt das Feld, schweigt die Zeile, statt
  eine Kante zu behaupten.

### Nachgerechnet: die Prämisse war veraltet

- **`docs/BEFUND-12-UHR-REGEL.md` §4** kündigte an,
  die Panels „sagen sonst weiter die alte Welt". Alle Muster-Fenster beginnen
  heute hinter dem Gesetz (Kalibrierung 42 Tage → 2026-08-07, Heatmap 84 Tage →
  2026-06-26, Modell 120 Tage → 2026-05-21; das Gesetz ist 170 Tage her) — aus
  diesem Bestand kann kein Abend-Tipp mehr entstehen. Die Kante ist damit eine
  **Garantie**, keine Reparatur: beweisbar ein No-op auf heutigen Daten
  (`points_before_law = 0`), scharf bei verschobenem `price_law_local` und bei
  Archiv-Nachzug. §4.1 legt die Rechnung offen, §4.2 die Schnitte, §4.3 das
  Messen und Gegenmessen.
- Auf synthetischem Bestand ist der Unterschied sichtbar: Stations-Selektion
  δ̂ −3,0 ct mit Kante gegen +1,9 ct gemischt, „billigste Stunde" 02:30 gegen
  17:30.

**Offen:** der DoD-Backtest „ohne Qualitätsverlust" braucht echte NAS-Daten
über beide Rechtslagen. Er ist nicht gelaufen; das Runbook liegt in
`UMSETZUNG-B30-12-UHR-BODENKANTE.md`.

**Prüfung:** `ruff check` + `ruff format --check` (117 Dateien), `pytest -q`
(1079 passed, davon 28 neu in `tests/test_b30_law_floor.py`),
`npm --prefix web test` (1142 passed) und `npm --prefix web run build`. Die
beiden Playwright-Suiten sind lokal nicht gelaufen (Browser-Download in der
Arbeitsumgebung blockiert) — sie laufen in CI.


**Zwei parallele Arbeitsstränge sind zusammengeführt, und der 12-Uhr-Befund
liegt als Report vor (Schritt 3 bewusst ausgelagert).**

### Zusammengeführt

- **Merge der 0.49.2–0.49.5-Linie mit 0.49.1/0.50.0 (Batch 6):** In
  `web/src/strip.ts` tragen der Kalendertag-Schnitt (0.49.3: gestern
  erscheint nicht als heute) und O20 (feste Farbskala + Stunden-Minimum,
  0.50.0) denselben Streifen — beide Zusagen stehen im Kommentar-Kopf und
  in den Tests nebeneinander. CHANGELOG in Versionsfolge.

### Dokumentiert

- **`docs/BEFUND-12-UHR-REGEL.md`:** Der
  abgeschlossene Check in fünf Lagen — Problem („Abend günstig" trotz
  12-Uhr-Gesetz), Befund (Live: 100 % der 169 Anstiege am Mittagspunkt,
  Tief Median 7 Uhr; Archiv: Regime-Wechsel 01.04.2026 sichtbar —
  Tageshoch von 8 auf 14 Uhr gewandert), Erledigtes (0.49.2–0.49.5 +
  Merge), Ausgelagertes (Schritt 3, DoD in [TODO.md](../planung/TODO.md) B30),
  Nicht-Fixbares (Legacy-Namenszwillinge, gerasterter Bestand,
  Befristung bleibt Config-Entscheidung).

**Prüfung:** `pytest -q` (1047 passed), `ruff check`, `npm --prefix web test`
(1134 passed) und `npm --prefix web build`; der Merge-Stand trägt beide
Streifen-Testreihen (Kalendertag + Band) gemeinsam.

## [0.50.0] – 2026-09-17
**Batch 6 des Optimierungs-Befunds ist umgesetzt:** Anzeige und Alltag. Jede Zahl nennt ihre Referenz, jedes Labor-Werkzeug hat entweder Daten oder einen ehrlichen Text, und die persönliche Datenexposition ist eine Entscheidung statt einer Nebenwirkung. Vorab geprüft: Aus Batch 1–5 war keine Folgeumsetzung offen — die verbleibenden Punkte (zweites Backup-Ziel B25, numerische Hebel B22, Desktop-Zweispalter C12) stehen begründet in [LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis) bzw. im [Todo](../planung/TODO.md).
- **Eine Quelle für den Score, Tankmenge aus dem Profil (O21):** `app/stats_summary.py::_score_rows` ist die Referenz; `web/src/data.ts::scoreRows` rechnet dieselbe Formel nach — vorher teilte `pot_share` Euro durch ct/L und lag um `Liter/100` daneben. `tests/fixtures/score_parity.json` nagelt beide Seiten auf dieselben Eingaben fest. Die Tankmenge kommt jetzt aus dem Profil (10–100 L) und läuft bis in `SelectionConfig.tank_volume`; `liters`/`eps` und ihre Herkunft (`profile`/`default`) fahren in jedem Score-Block mit und stehen im Text.
- **Ersparnis rechnet gegen die Empfehlung (O19):** `nowBestNow` nannte die Differenz zur *teuersten* Station im Set „deine Ersparnis“. Anker ist jetzt dieselbe Referenz wie in `p_lohnt`/`ref_nowcast`, im Kleingedruckten benannt; „billigste bis teuerste“ bleibt sichtbar — als Spanne, nicht als persönlicher Gewinn.
- **Tagesstreifen mit fester Farbskala (O20):** Die Töne hingen am Min/Max des Tages, deshalb färbte eine neue günstige Meldung frühere Stunden um. Die Skala ist jetzt ein festes Band (25/75-Perzentil über höchstens 168 Stunden, ab drei Berliner Tagen), und je Stunde steht das **Minimum** statt der letzten Meldung — Streifen und Fenstersuche zeigen dieselbe Größe.
- **Die Bilanz rechnet netto (O30):** `compute_wallet_stats` wies die Ersparnis ohne Umwegkosten aus, während `p_lohnt` netto entscheidet. Beide Zeilen stehen jetzt da — brutto und netto nach Umweg — mit derselben Formel und denselben Profil-Parametern wie die Entscheidung.
- **Labor-Werkstätten zeigen echte Daten (O18):** ε-Scan, Rang-Streuung, Strukturbruch und Modellvergleich standen dauerhaft auf einem Text ohne Datenpfad. Der ε-Scan rechnet auf den Backtest-Zeilen nach (dieselbe `scoreRows` wie der Server), Rang-Streuung und Strukturbruch lesen `rank_std`/`break_flag`/`break_stat` aus dem Selektions-Artefakt, und der Modellvergleich nennt den Dauerzustand statt μ = 1,5 ct und Stunde 19 zu erfinden. Nebenbei korrigiert: `app/stats_summary.py` publizierte eine CUSUM-Schwelle von 3.0, während `cusum_break` bei 2.0 flaggt — jetzt eine Quelle (`engine.selection.CUSUM_THRESHOLD`).
- **Wochen-Rückblick (O31):** Die Woche endete ohne Zusammenfassung. Der Rückblick fährt auf dem ntfy-Kanal aus O29 mit — höchstens einmal je ISO-Woche, nie in der Ruhezeit — und fasst ausschließlich vorhandene Größen zusammen: abgerechnete Empfehlungen in den Wörtern des Tagebuchs, größte Verbesserung/Verschlechterung nach `delta_recent5_ct`, Datenqualität und Lernstand. `mode="public"` nennt weder Station noch Preis (O42); `/api/v1/health` zeigt `recap_last_week`.
- **Persönliche Daten sind eine Entscheidung (O39):** [BETRIEB.md](../betrieb/BETRIEB.md) benennt die LAN-Exposition — was ohne Anmeldung lesbar ist, für wen, in welchem Netz. Neu: `TANKAPP_READ_TOKEN` schützt die Ledger-Routen (`/fills`, `/advice/diary`, `/profiles`, `/episodes`, `/overview`, CSV-Export) mit demselben Mechanismus wie der Webhook; leer bedeutet bewusst „offen“. Markt- und Modelldaten bleiben offen.
**Prüfung:** `pytest -q` (**1045 passed**), `ruff check`, `npm --prefix web test` (**1129 passed**) und `npm --prefix web build`. Die Playwright-Suiten (`test:e2e`, `test:e2e:demo`) sind in dieser Arbeitsumgebung nicht installierbar und wurden **nicht** ausgeführt.

## [0.49.5] – 2026-09-17

**Der 12-Uhr-Regel-Check bricht nicht mehr an Tagen ohne gültigen Preis.**
Erster NAS-Lauf mit dem neuen `--uuid-only`-Export (17.09.2026) endete mit
`ValueError: All-NaN slice encountered`: Statuszeilen ohne gültigen Preis
(`valid=false` / leerer Preis — z. B. eine den ganzen Tag geschlossene
Station) gingen bis in die Tages-Extreme, wo der Schnitt nur aus NaN bestand.

### Behoben

- **`analysis/noon_rule_check.py` filtert jetzt zentral** in `_prepare`:
  nur `valid`-Zeilen (falls die Spalte exportiert wurde) mit endlichem
  Preis gehen in alle Zählungen. Offene Lücken zwischen Beobachtungen
  raten nicht mehr lautlos vorbei — sie stehen danach ehrlich in
  `gap_min` und landen oberhalb von `--max-gap-min` in „nicht bewertbar“.
- **Doku-Klarstellung:** Der Vorher/Nachher-Kontrast zum Gesetz kommt aus
  den Archiv-M2-CSVs, nicht aus Influx — UUID-Tags schreibt der Uploader
  erst seit der Migration (~09.09.2026), und `--uuid-only` umfasst
  entsprechend nur Tage *nach* dem Gesetz
  ([DATENWERKZEUGE.md#welche-datenquelle](../referenz/DATENWERKZEUGE.md)).

## [0.49.4] – 2026-09-17

**Der 12-Uhr-Regel-Check läuft auf der nackten NAS.** Erster Echteinsatz am
17.09.2026 zeigte zwei Hürden: Der Aufruf brach am fehlenden
Influx-Aufruf-Parameter ab, und das Skript scheiterte an `numpy` — weil es
`station_selection` importierte, zog es zusätzlich matplotlib, holidays und
engine nach: auf dem Daten-Host viel zu viel Werkstatt für ein Zähl-Skript,
und ohne Pakete kam nur ein roher ImportError.

### Geändert

- **`analysis/noon_rule_check.py` ist eigenständig** (nur numpy/pandas):
  Der CSV-Lader (gleiches Schema wie `station_selection.load_prices`,
  inkl. `.csv.gz`) ist lokal nachgebaut — kein Import der schweren
  Selektions-Abhängigkeiten mehr. Fehlen numpy/pandas trotzdem, sagt das
  Skript mit Klartext, wie sie installiert werden (venv- oder
  `--user`-Zeile), statt mit Traceback zu enden. Ergebnis unverändert —
  gegen den Referenzbestand bitgleich geprüft.
- **NAS-Ablauf dokumentiert**
  ([DATENWERKZEUGE.md#12-uhr-regel-check](../referenz/DATENWERKZEUGE.md)):
  Drei-Schritte-Anleitung inkl. `--env-file data/influx.env` und dem
  Hinweis, `--since` **vor** den Gesetzesbeginn zu legen — sonst liegt der
  ganze Export im „ab“-Zeitraum und der Vorher/Nachher-Kontrast fehlt.

## [0.49.3] – 2026-09-17

**Der Tagesstreifen lügt nicht mehr unbemerkt gestern hinein — und ein
neues Prüf-Skript klärt, ob die echten Daten die 12-Uhr-Regel zeigen.**
Auslöser ist die Nutzer-Rückfrage vom 17.09.2026 zu „Heute im Blick“:
„Günstigste Stunde 20–22 Uhr“ las sich wie ein Tipp für heute Abend,
stammte aber — weil das Server-Fenster 24 h rolliert — am Nachmittag aus
den Meldungen von **gestern** Abend. Gleiches galt für Tagesmedian und
„eher günstig am Abend“. Weil seit 01.04.2026 Erhöhungen nur noch um
12:00 Uhr erlaubt sind (Österreich-Modell), ist doppelt wichtig, was die
Panels eigentlich messen: Tagesstunden liegen unter der Regel in
**zwei** Zyklen (Vormittag = Ende des gestrigen Abtrags).

### Behoben

- **Tagesstreifen strikt auf den Berliner Kalendertag geschnitten**
  (`web/src/strip.ts::buildStripCells`, gilt für „Jetzt“ und
  „Stationen“): Meldungen von gestern fallen heraus, zukünftige Stunden
  bleiben ehrlich leer, statt das gestrige Abendniveau als „heute“
  auszugeben. „Günstigste Stunde“, Tagesmedian/Spanne und die
  Tagesrhythmus-Zeile beziehen sich damit wirklich auf den aktuellen Tag;
  die Abdeckungs-Zeile bleibt unverändert ehrlich („x von 19 Stunden mit
  offener Meldung“). Kein Gesetz festgeschrieben, keine Prognose geändert
  — nur die Anzeige misst jetzt, was sie ausgibt zu messen. Regression:
  `web/src/strip.test.ts` (gestrige Abendmeldungen erscheinen nicht als
  heutige Zellen; heutige Früh- und Mitternachtsmeldung zählen weiter).

### Neu

- **`analysis/noon_rule_check.py` — der 12-Uhr-Regel-Check für den echten
  Bestand.** Beantwortet auf exportierten Preis-CSVs (wie bei der
  Selektion) getrennt vor/nach `--law-date` (Default 2026-04-01 =
  `engine/config.py: price_law_local`): Wie viele Anstiege ≥ 1 ct laufen
  am 12-Uhr-Punkt vs. außerhalb (zu lange Beobachtungslücken sind „nicht
  bewertbar“ und werden separat ausgewiesen statt als Verstoß gezählt),
  in welcher Stunde Tagestief und -hoch liegen (nur Tage mit genug
  Beobachtungen — sonst misst man Polling-Lücken) und wie groß der Sprung
  über die 12-Uhr-Kante ist. Damit entscheidet ein Blick in die eigenen
  Daten, ob ein Panel wie „Günstigste Stunde 20–22 Uhr“ echtem aktuellem
  Verhalten entspringt oder Vorgesetzes-Mustern — erst dann lohnt die
  Debatte über Modell- oder Text-Anpassungen. Doku:
  [docs/referenz/DATENWERKZEUGE.md](../referenz/DATENWERKZEUGE.md#12-uhr-regel-check);
  `docs/README.md` führt DATENWERKZEUGE.md wieder als geprüft.

## [0.49.2] – 2026-09-17

**Lesbare Stations-Achse im Labor.** Nutzer-Feedback vom 17.09.2026: Bei
„Preis-Abstand je Station · Frankfurt“ standen die Stationsnamen der X-Achse
bei einem großen Stationsset übereinander — die Achse war nicht mehr lesbar.

### Behoben

- **`DeltaBars` kippt seine X-Beschriftung um 45°, sobald sie nicht mehr
  nebeneinander passt** (`web/src/components/LabCharts.tsx`): Bisher zeichnete
  das Diagramm jeden Stationsnamen waagrecht in die feste 720er-Skizze — bei
  vielen Stationen (Breite je Spur ~20 px, Name ~140 px) lagen alle Texte
  aufeinander. Gibt der längste Name nicht mehr Platz in einer Balkenspur,
  kippt die Beschriftung um −45°, der Fußraum wächst mit (das SVG wird höher,
  die Plotfläche bleibt gleich groß), zu lange Namen werden mit „…“ gekürzt
  und bleiben vollständig per `<title>` (Hover/Focus) erreichbar. Mit wenigen,
  kurzen Namen ändert sich nichts — die Achse bleibt waagrecht. Regression:
  `web/src/components/LabCharts.test.tsx` (3 Fälle: waagrecht unverändert,
  gekippt + gekürzt + vollständiger Name im `<title>`, Höhe wächst nur im
  gekippten Fall).

## [0.49.1] – 2026-09-17

**Zwei Abstürze aus dem Produktionsbetrieb vom 17.09.2026 sind behoben — und
die App bleibt bedienbar, wenn statt des NAS die Pi-Fallback-GUI antwortet.**
Nach dem Modell-Lauf (20 Prognosen, 0 Fehler) zeigte der Bereich „Stationen“
`Uncaught TypeError … (reading 'find')` und „Jetzt“ meldete nur
„Empfehlung konnte nicht berechnet werden. Code: decide_failed“; am Abend
antwortete `<RP2-IP>:8000` im Fallback-Modus und die Seite brach mit
`… (reading 'includes')` weiß ab. Beide Ursachen sind auf der Seite **und** in
der Fallback-Antwort behoben.

### Behoben

- **`null` in den Draws war der Grund für `decide_failed` (O44):** Die
  Engine füllt Fenster-Minima ohne Beobachtung mit `NaN`; auf dem Weg durch die
  Veröffentlichung (JSON) wird daraus `null` → in Python `None`.
  `app/pside.py::_supported` prüfte aber nur auf `NaN` (`value != value`) und
  hielt `None` für einen Messwert — die erste Sortierung im Fenster warf
  `TypeError: '<' not supported between instances of 'float' and 'NoneType'`,
  `decide` brach ab, und die GUI zeigte nur den Code. Jetzt liest `_supported`
  `None` wie `NaN` („keine Aussage“, nicht 0,0 €/L), `_finite` gibt die Regel
  weiter, und `app/data.py` fängt jeden unerwarteten Fehler im Decide-Pfad ab:
  er landet im Job-/Serverlog **und** als bereinigter Klartext in der Antwort
  (`detail`), die GUI zeigt ihn als „Ursache:“ unter dem Fehlercode. Regression:
  `tests/test_o44_null_draws.py` (6) — ohne den `pside`-Fix scheitern fünf
  Fälle mit genau diesem `TypeError`.
- **Fehlerpayloads sind keine Stationsdaten:** `web/src/views/Stationen.tsx`
  las `decide.alternatives_nearby.find(…)`. Antwortet `decide` mit
  `{error_code, detail}` (oder `null`), war das Feld `undefined` — der
  Bereich „Stationen“ stürzte beim Rendern ab **zusätzlich** zur fehlenden
  Empfehlung. Der Vergleich liest jetzt `(decide?.alternatives_nearby ?? [])`
  und rendert die Liste erst mit echten Daten; `LoadError` zeigt die Ursache.
  Regression in `web/src/views/Stationen.test.tsx`.
- **Die Pi-Fallback-Antwort trägt, was die gebaute App liest (O44):**
  `rp2/fallback_gui.py::_api_stations` lieferte `{fuel, stations,
  fresh_prices}` **ohne** `cities`. Die ausgelieferte React-App liest aber
  `data.cities.includes(city)` zur Ortswahl → `TypeError: Cannot read
  properties of undefined (reading 'includes')` im Entry-Chunk, die Seite
  blieb weiß. Die Antwort nennt jetzt `cities` (deduplizierte Ortslabel der
  Pufferzeilen), je Zeile `observed_at` (Alias auf `fetched_at`, die
  NAS-Schreibweise) und ausdrücklich `calibrated: false` /
  `decision_ready: false`. `_api_series` akzeptiert neben `station` auch den
  NAS-Parameter `station_id` — die App fragt ihn, der Fallback antwortete
  vorher mit `400`.
- **Fremde Payloads kosten nie mehr die Seite:** `web/src/data.ts` bekommt
  `usableStations()` — ein Payload gilt nur dann als Stations-Payload, wenn er
  `cities` **und** `stations` als Listen trägt; alles andere ist „kein
  Payload“ (ehrlicher Leerzustand statt Vermutung). `state/overview.tsx`
  filtert die Stations-Antwort einmal an dieser Stelle, alle Leser
  (`data?.cities`, `data?.stations`) sind damit sicher. Regression:
  `web/src/data.test.ts` und `web/src/state/pi-fallback.test.tsx` (3, gegen
  einen Fetch-Stub mit der echten Fallback-Antwort).
- **Die App sagt, woher die Zahlen kommen:** Antwortet der Pi-Fallback mit
  `nas_status: "offline"`, steht im Mitteilungs-Register „Antwort kommt vom
  Pi-Fallback: Das NAS ist für den Pi nicht erreichbar. Preise und Stationen
  sind der Live-Puffer des Pi; Prognosen, Empfehlungen und Belege brauchen das
  NAS.“ (`Dashboard.tsx`, Rang `warn`).

### Dokumentiert

- **Die 404-Wand im Fallback-Modus ist Absicht:** Die Pi-GUI implementiert
  genau sieben Pfade (`health`, `stations`, `forecasts`, `decide`, `series`,
  `nas-check`, plus die Oberfläche selbst); alles andere — `stats/summary`,
  `fills`, `selection`, `heatmap`, `jobs`, `log` … — antwortet `404`. Läuft im
  Fallback-Modus die gebaute NAS-GUI (per `TEMPLATE_DIR`), fragt der Browser
  diese Pfade und die Konsole füllt sich mit `404`/`400`. Das ist der
  Unterschied der beiden Antwortflächen, kein Serverfehler; die Einordnung
  steht in [RP2.md](../betrieb/RP2.md) und [BETRIEB.md](../betrieb/BETRIEB.md).

**Prüfung:** `pytest -q` (**982 passed**; neu `tests/test_o44_null_draws.py` (6)
und drei Fälle in `tests/test_rp2_fallback.py`, zusammen 58 in beiden Dateien),
`ruff check` und `ruff format --check` grün, `npm --prefix web test`
(**1097 passed** in 41 Dateien; neu `web/src/state/pi-fallback.test.tsx` (3)
und zwei Fälle in `data.test.ts`), `npm --prefix web run build` grün. E2E im
Browser hier nicht lauffähig (Chromium in der Sandbox nicht installierbar);
der Server-Teil läuft als `tests/test_e2e_demo.py` mit.

## [0.49.0] – 2026-09-17

**Zwei Produktionsbefunde aus dem Modell-Lauf vom 17.09.2026 (20 Stationen,
zwei Städte) sind behoben:** Die Selektion lieferte „0 Stationen —
Stadt-Bestwert 0 %“, obwohl dieselben Daten 20 Prognosen trugen; und die
Veröffentlichung wuchs mit der zweiten Stadt auf 13,5 MB — über das
10-MB-Leselimit, die App zeigte überall „keine Prognose“.

### Geändert

- **Selektion: Coverage zählt echte Zeitstempel (B21-Folgefehler):**
  `_to_matrix` in `engine/selection.py` pivotierte auf den
  **Roh**-Zeitstempeln und reindexte dann auf das 5-Minuten-Raster — der
  Collector schreibt `fetched_at` aber mit echter Latenz
  (Sekunden/Millisekunden), und Archiv-Ereignisse haben beliebige Uhrzeiten.
  Ohne exakten Raster-Treffer zählte die Coverage fast nichts („Stadt-Bestwert
  0 %“); das relative Gate behielt je Stadt 0–2 Stationen nach Zufall, und das
  δ̂-Ranking fiel aus, während der Trainingspfad dieselben Daten problemlos
  fittete (er snappt mit `ceil` aufs Raster — zwei Wahrheiten für dieselbe
  Lücke, genau das Problem aus O36). Jetzt snappt die Selektion identisch zum
  Trainingspfad (`ceil` + letzte Beobachtung je Bucket), gespiegelt in
  `analysis/station_selection.py::to_matrix`. Die Diagnose zeigt kleine
  Bestwerte mit einer Nachkommastelle („0,4 %“ statt gerundet „0 %“), damit
  „sehr dünn“ nicht mehr wie „nichts“ aussieht. Regressionstests: dichtes
  Polling mit Fetch-Latenz, Versatz-Invarianz (+2 s ⇒ dasselbe Ranking),
  Archiv-Präfix + Live mit Latenz ≙ rastergenauen Daten.
- **Veröffentlichung aufgeteilt (O22 Maßnahme d):** Das Polling-Set wuchs von
  11 auf 20 Stationen; die kompakte, gerundete Monolith-Datei erreichte
  13,5 MB und fiel über das Leselimit — `publication_unreadable`, „keine
  Prognose“ überall, während der Job Erfolg meldete. Die Klippe ist eine
  Eigenschaft der *einzelnen* Datei; deshalb schreibt der Modell-Lauf jetzt
  **eine Datei je Station/Kraftstoff** unter `runtime/engine/forecasts/`, und
  `runtime/engine/current.json` ist ein kleiner Index mit Zeigern
  (`layout: "split-forecast-files"`). `app/data.py::publication()` fügt Index
  und Stations-Dateien zur gewohnten Bundle-Form zusammen — die Leser
  (`/forecast`, `/decide`, `/stats/summary`, `/last_forecasts` → RP2-Cache)
  bleiben unverändert. Alt-Artefakte ohne `layout` bleiben lesbar (Demo-Stapel,
  Übergang). Der Index ist der Commit-Zeiger: erst Stations-Dateien, dann der
  Index; verwaiste Stations-Dateien werden best-effort abgeräumt.
  `publication_status()` prüft jede Datei einzeln (`bytes` = Summe, neu
  `index_bytes`/`file_count`/`largest_file_bytes`), das Budget gilt der
  einzelnen Datei, und eine fehlende Stations-Datei ist der neue Grund
  `incomplete` (eigener Alarm-Text) statt stiller Leere. Einziger Schreiber
  des Layouts ist `app/data.py::write_split_publication` (aufgerufen von
  `app/refresh.py`); die Größenzeile im Job-Log nennt Gesamtsumme, Dateianzahl
  und größte Datei. Messung: 20 Stationen ≈ 13,5 MB gesamt, größte Datei
  ≈ 0,7 MB — unter Budget und Limit.

**Prüfung:** `pytest -q` (**973 passed**, davon neu: 3 Selektions-Regressionen
gegen Fetch-Latenz/Versatz, 4 Split-Fälle in `test_o22_publication_size.py`,
Job-Tests auf Index+Zeiger umgestellt), `ruff check .` und `ruff format
--check` grün, `npm --prefix web test` (**1090 passed**) und `npm --prefix web
run build`. E2E im Browser hier nicht lauffähig (Chromium in der Sandbox nicht
installierbar); der Server-Teil läuft als `tests/test_e2e_demo.py` mit.

## [0.48.0] – 2026-09-17

**Batch 5 des Optimierungs-Befunds ist umgesetzt:** Rechnung und Statistik verwenden dieselben benannten Grundlagen statt still unterschiedlicher Näherungen.

### Geändert

- **Faire Wahrscheinlichkeiten und Gleichstände (O12/O7):** Fenstersterne sind gegen die jeweils verfügbare Vergleichsfenster-Basisrate normalisiert; `p_raw`, `p_competitors` und `p_baseline` bleiben im Decide-Payload prüfbar. Die neue gemeinsame 0,5-Trefferregel gilt für P-Seite, Settlement, Trefferquoten, Brier und Reliability.
- **Beleg-Abrechnung ist nachvollziehbar (O8/O9/O43):** Ein Wartungsbeleg ist nun explizit `im_fenster` oder `kulanz`; Kulanz wird nicht als Qualitäts-Treffer gezählt. `net_economics()` rechnet Route, Entscheidung, Draws und tatsächlichen/geschätzten Beleg-Umweg identisch. Fehlt `tanked_at`, wird die Berliner Stunde aus dem Server-Buchungszeitstempel abgeleitet und als `server` markiert.
- **Eine Personalisierung (O2/O3):** `engine/personalization.py` ist die gemeinsame, wochentagsspezifische 7×24-Quelle für Fenstersuche und Stationsverfügbarkeit. Sie glättet ab dem ersten gültig datierten Beleg gegen einen expliziten Acht-Beleg-Prior, statt an Beleg acht umzuschalten.
- **Ehrliche Anzeige und Daten-Provenienz (O10/O11/O13/O14/O15):** Vorhersagen veröffentlichen Support-Tage und auf 0,1 ct/L gerundete Quantile; dünne 7-Tage-Slots tragen hohle Band-Marker. Die Stations-Heatmap verwendet den stationsexkludierten Zellenmedian. Nur `road` heißt Straßenstrecke, die Zeitwert-Stufe 16:30 ist sichtbar benannt, und die doppelte Labor-Referenz „immer warten“ ist entfernt.

**Prüfung:** `pytest -q` (**966 passed**), `ruff check .`, `npm run --prefix web test` (**1090 passed**) und `npm run --prefix web build`.

## [0.47.0] – 2026-09-17

**Batch 4 des Optimierungs-Befunds
ist umgesetzt: Betrieb — Kosten, Haltbarkeit, Kohärenz. Der Dauerbetrieb kostet
messbar weniger (O23, O24), eine Konfigurationsänderung wirkt in der ganzen App
(O36), und ein ausfallendes Backup wird gelb statt unsichtbar (O33). Vorab
geprüft: Aus Batch 1–3 waren keine Folgeumsetzungen offen — O22-Maßnahme (d)
und O43 stehen begründet in
[LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis) bzw. Batch 5.**

### Geändert

- **Ein Parse je Datenstand statt einer je Anfrage (O23, P1):**
  `/api/v1/health` (Docker-Healthcheck alle 30 s **und** GUI-Poll) parste die
  komplette Veröffentlichung, `/api/v1/stats/summary` dieselbe Datei dreimal
  (Backtest, Güte-Kacheln, Live-Phase). `publication()` und
  `selection_publication()` memoisieren jetzt über `(Pfad, mtime_ns, Größe,
  Inode)` — das Muster aus `metadata()`, mit der Inode dazu, weil alle
  Schreiber atomar über `engine/storage.write_json` ersetzen und die `mtime`
  auf manchen Dateisystemen grob auflöst (gemessen: zwei Schreibvorgänge im
  Mikrosekunden-Abstand mit identischem `st_mtime_ns`). `app/alarms.py` nutzt
  denselben Leser statt eines eigenen Parses, `evaluate_stats_summary` liest
  einmal und reicht das Bundle an die drei Baufunktionen durch. Gemessen auf
  dem Demo-Stapel (2,52 MB, 6 Stationen, bester von 5 Läufen, dieselbe
  Maschine): `/health` **17,0 ms → 0,2 ms** (1 Parse + 1 Selektions-Parse →
  0), `/stats/summary` **53,0 ms → 0,1 ms** (3 Parses → 0); nach einem
  Datenstandswechsel 17,2 ms mit genau einem Parse. Kosten: eine geparste
  Veröffentlichung im Speicher, gemessen **3,8×** die Dateigröße
  (2,52 MB → 9,6 MB). `clear_publication_cache()` für Werkzeuge und Tests.
- **Server spricht HTTP/1.1 (O24, P1):** `app/server.py` setzte kein
  `protocol_version`, also galt der Default HTTP/1.0 — jede der vielen
  parallelen GUI-Anfragen zahlte einen neuen TCP-Handshake. Jetzt
  `protocol_version = "HTTP/1.1"` plus `timeout = 65 s` (Keep-Alive belegt je
  Verbindung einen Thread; 65 s liegen über dem längsten GUI-Poll von 60 s).
  Keep-Alive verlangt, dass kein ungelesener Request-Body im Strom bleibt:
  `_payload()` liest den Body immer zuerst (ein Leser für POST und PUT,
  Fehlercodes unverändert), `_discard_body()` räumt ihn bei GET/PATCH/501 ab,
  und wo nicht gelesen wird (429 Schreib-Budget, 413, chunked, unlesbare
  Länge) beendet `_end_keep_alive()` die Verbindung — sichtbar als
  `Connection: close`. `json()`/`csv()` schicken keine zweite Antwort mehr auf
  denselben Request, sonst würde ein Fehlerpfad den Strom verschieben.
- **Eine Konfigurationsquelle für Engine und Selektion (O36, P1):**
  `SelectionConfig.from_engine_config(cfg, **overrides)` übernimmt alle
  gemeinsamen Knöpfe (`bootstrap_samples` → `n_boot`, EW-Halbwertszeit, `seed`,
  Raster, `ffill_minutes`, Polling-Fenster, Zeitzone);
  `app/config.py::engine_config(settings)` ist die eine Stelle, an der die
  Engine-Konfiguration aus den Settings entsteht — vorher baute der
  Selektions-Job `Config()` ohne `city_subdivs` und `decision_hour`, die der
  Modell-Lauf sehr wohl übernahm. `app/worker.py` und `app/refresh.py` reichen
  die Konfiguration durch; das Ziehungs-Literal im Job-Dispatcher ist weg
  (`grep -n "n_boot=2000" app/worker.py` findet nichts mehr). `n_boot` bekommt
  `SELECTION_MIN_BOOTSTRAP = 1000`: `p_min = 1/(B+1)`, mit Benjamini-Hochberg
  über m ≈ 11 Stationen ist `q_min ≈ m/(B+1)` — unter B ≈ 220 wäre selbst die
  stärkste Station nie signifikant. Ein explizites Override (Demo-Stapel:
  B = 400) gilt, und `bootstrap_floor_note()` benennt die Abweichung im
  Job-Log statt sie still zu lassen.
- **`ffill_minutes` in beiden Flächen dieselbe Zahl (O36):** 30 Minuten auch in
  der Selektion, statt `None` („Kadenz raten“, `max(30, 3 × medianer
  Abstand)`, bei grober Kadenz bis 180 Minuten). Begründung: Der Collector
  pollt höchstens alle 5 Minuten (MTS-K-Regel), 30 Minuten decken sechs
  verpasste Polls; drei Stunden füllen würde Preise erfinden, die der
  Trainingspfad ablehnt. Gemessen auf dem Demo-Bestand (5-Minuten-Kadenz):
  δ̂, Konfidenzintervalle und q-Werte sind mit 30 bitgleich zum alten
  Kadenz-Raten — die alte Formel ergab dort `max(30, 3×5) = 30`. Direkt
  konstruierte Konfigurationen (Tests, Werkzeuge) behalten `None`.
- **Backup-Alterung wird gelb (O33, P1):** `app/backup.py` prüft per `stat`
  das Backup-Ziel (`TANKAPP_BACKUP_DIR`, im Container read-only gemountet über
  `ops/nas/app/compose.backup.yml` — `tankapp.py nas-up` hängt die Datei bei
  gesetzter Variable selbst an). `/api/v1/health` → `backup` nennt Alter,
  Anzahl Tages- und Monatsstände; ab **36 Stunden** ohne neues
  `tankapp-runtime-<datum>.tar.gz`, bei leerem Ziel (`no_backup`) und bei
  nicht erreichbarem Ziel (`directory_missing`) schlägt Alarm `backup_stale`
  (warn) an. Monatsstände zählen bewusst nicht als Herzschlag: Sie sind bis zu
  31 Tage alt, ohne dass etwas fehlt, und deckten einen toten Cron sonst einen
  Monat lang zu. Ohne konfiguriertes Ziel gibt es keinen Alarm — aber
  `configured: false` steht im Health-Payload, statt unsichtbar zu bleiben.
- **Aufbewahrung passt zur Fehlererkennungs-Dauer (O33):**
  `ops/nas/backup.sh` behält 14 Tagesstände (`TANKAPP_BACKUP_KEEP_DAYS`)
  **plus 6 Monatsstände** (`TANKAPP_BACKUP_KEEP_MONTHLY`,
  `tankapp-runtime-monthly-<JJJJ-MM>.tar.gz`); die Tages-Rotation nimmt die
  Monatsstände ausdrücklich aus. 14 Tage sind kürzer als die Zeit, die ein
  langsam zerstörender Fehler braucht, um aufzufallen. Das zweite Backup-Ziel
  steht als ausdrückliche Entscheidung in
  [BETRIEB.md](../betrieb/BETRIEB.md#nas-laufzeitdaten-runtime-backup): ein Ziel auf
  dem NAS plus eine Kopie der unersetzbaren Bestände (Bilanz als
  `fills.csv`, Polling-Set) außerhalb des Geräts; ein zweites automatisches
  Ziel bleibt offen und steht im Todo.

### Neu

- **`tests/test_o23_parse_budget.py`** (8 Fälle): Parse-Zahl je Endpunkt
  (stats/summary genau einer, health bei unverändertem Datenstand keiner),
  neuer Datenstand wird gelesen, geteilter Stand wird von Lesern nicht
  verändert, `publication_unreadable` bleibt bei unlesbarer Datei stehen.
- **`tests/test_o24_http11.py`** (10 Fälle) gegen einen echten Server:
  HTTP/1.1, `Content-Length` auf jedem Pfad (inkl. HEAD und 404), zwei
  Anfragen auf einer Verbindung, POST/PATCH lassen die Verbindung nutzbar,
  413/429/chunked beenden sie mit `Connection: close`, Fehlercodes unverändert.
- **`tests/test_o36_config_source.py`** (8 Fälle): `bootstrap_samples=4000`
  kommt durch `build_selection` in der Selektion an, Worker reicht `Config`
  statt Zahl, Ratchet gegen Ziehungs-Literale im Job-Pfad, `ffill_minutes` in
  beiden Flächen, `engine_config` übernimmt Feiertagsdummy und
  Entscheid-Stunde, Signifikanz-Untergrenze samt Hinweis.
- **`tests/test_o33_backup_stale.py`** (9 Fälle): 40 Stunden altes Tar →
  `backup_stale` (warn), frisches Tar → still, leeres und nicht erreichbares
  Ziel → Alarm, ohne Konfiguration kein Alarm aber Zustand, Monatsstand zählt
  nicht als Herzschlag, Health-Payload nennt den Stand, Aufbewahrungsregel in
  Skript und Doku, Mount read-only.
- **`ops/nas/app/compose.backup.yml`**: optionale Erweiterung, die das
  Backup-Ziel read-only nach `/backup` mountet.

### Prüfungen

- Lokal grün (Python 3.11, venv): `ruff check`, `ruff format --check`,
  **955 pytest** (vorher 920), **1089 Vitest**, `npm run build`.
- Umgestellt statt gelöscht: Die beiden Quellen-Ratchets in
  `tests/test_selection.py` pinnten genau die Literale, die O36 entfernt —
  sie prüfen jetzt die Wirkung (Fenster kommt an, Factory wird genutzt,
  Untergrenze greift). `tests/test_app.py` gibt dem Fake-Handler Header
  (Keep-Alive prüft den Request-Body).
- Batch-Checks mit Messung: `curl -sv --http1.1 …/api/v1/health
  …/api/v1/health` zeigt „Re-using existing connection #0“ und zwei
  `HTTP/1.1 200` mit `Content-Length`; `grep -n "n_boot=2000" app/worker.py`
  ist leer; `ops/nas/backup.sh` im Probelauf: Tages- plus Monatsstand,
  Rotation behält 6 Monatsstände und frisst sie nicht.
- Browser-Suiten (Alltag, Demo, Mobil) wie gehabt der CI vorbehalten —
  Chromium ist in der Sandbox nicht installierbar.

## [0.46.0] – 2026-09-17

**Batch 3 des Optimierungs-Befunds
ist umgesetzt: Was die GUI behauptet, ist belegt — und was sie empfehlen
will, meldet sich. Der δ̂-Balken im Labor zeichnet (O16), Live-Preise kennen
Plausibilitätsgrenzen (O35), das empfohlene Fenster schickt eine Meldung
(O29), und die Push-Kanal-Entscheidung ist dokumentiert statt offen (O42).**

### Geändert

- **Push-Grundsatz entschieden und konfiguriert (O42, vorgezogener P2):**
  `TANKAPP_NTFY_MODE` ∈ `public` (Default) · `lan`. Der Default behandelt den
  Endpunkt als fremden/öffentlichen Dienst (ntfy.sh-Beispiel in BETRIEB.md):
  Fenster-Meldungen bleiben bei neutralen Sätzen ohne Preis und Station — die
  URL ist ein Bearer-Secret, und schon die Zeitpunkte sind Metadaten.
  `lan` (selbst gehostetes ntfy) erlaubt Station, Fensterzeit und erwarteten
  Preis; Koordinaten und Pfade bleiben in beiden Modi verboten.
  Alarm-Meldungen sind unberührt (weiter nur Codes + Klartext). Der Modus
  steht in `/api/v1/health` → `notify.mode`; die Regel steht im
  `notify.py`-Docstring, MICROCOPY §4f und BETRIEB.md. Tests prüfen beide
  Payload-Regeln (`tests/test_o29_window_push.py`).
- **Fenster-Meldungen über den bestehenden Kanal (O29, P1):** Genau eine
  Meldung je `episode.id`, wenn das empfohlene Fenster öffnet
  (Verteilungs-P ≥ `WINDOW_PUSH_P_MIN = 0,60` — die Basisrate kann nie
  auslösen), eine Abschlussmeldung, wenn es ohne Beleg verstreicht (nur,
  wenn es vorher gemeldet war), und eine Änderungs-Meldung, wenn die
  Empfehlung auf ein anderes Fenster kippt. Ruhezeit 22–7 Uhr
  (Europe/Berlin) verschiebt Fenster-Meldungen auf den Morgen — Alarme
  kennen sie nicht. Entdupliziert über `runtime/notify/windows.json`;
  fehlgeschlagene Zustellung bleibt unmarkiert und wird erneut versucht.
  Zahlen über Formatter (de-DE), Zeiten in Europe/Berlin.
- **Live-Preise mit Plausibilitätsgrenzen (O35, P1):** Ein Paar Grenzen für
  alle Pfade aus einer Quelle (`PRICE_PLAUSIBLE_MIN/MAX` in `app/data.py`;
  `MIN_PRICE_PAID`/`MAX_PRICE_PAID` sind Aliasse): Werte außerhalb
  0,40–5,00 €/L erscheinen weder als `price` noch als `last_price`, stehen
  als `implausible_price` in der Stations-Antwort (die Station bleibt
  sichtbar), sortieren sich nicht an die Spitze und werden gezählt
  (`runtime/quality/implausible_prices.json`, je Beobachtung einmal,
  24-h-Fenster). `/api/v1/health` → `price_implausible` nennt den Zähler,
  ab dem ersten Wert schlägt Alarm `price_implausible` (warn) an. Vorher
  verschwand der Wert still in `normalized_row` — ohne Kennzeichnung, ohne
  Zähler. Der Archiv-Export behält sein Spaltenschema.
- **δ̂-Balken im Labor (O16, P1):** Die Balken lesen aus
  `/api/v1/selection` (δ̂, Konfidenzintervall als Whisker, Signifikanz aus
  `q_value`/`significant` — nicht-signifikante Balken blass) statt aus
  `stationScores.delta_ct`, einem Feld, das der Server nie sendet; der
  Balken war dauerhaft leer. `BacktestStationScore.delta_ct` ist aus dem
  Typ entfernt. Der Demo-Stapel bekommt ein echtes Selektions-Artefakt
  (derselbe Pfad wie der NAS-Lauf, B = 400), damit Labor, curl-Check und
  Demo-E2E echte Werte sehen.

### Nachweise

Neu: `tests/test_o29_window_push.py` (23 Fälle),
`tests/test_o35_live_price_limits.py` (7 Fälle), Selektions-Vertrags-Test in
`tests/test_e2e_demo.py`, Render-Tests in `web/src/views/Labor.test.tsx`
(3 Fälle) und Demo-Spec in `web/e2e/demo.spec.ts`. Angepasst: Health-Block
in `tests/test_notify.py`. Lokal grün: 920 pytest, 1089 vitest, ruff, Build;
Playwright-Suiten laufen in der CI (Chromium in der Sandbox nicht
installierbar).

## [0.45.0] – 2026-09-17

**Batch 2 des Optimierungs-Befunds
ist umgesetzt: Die Zahlen, auf denen M7 steht. Der Ledger misst jetzt, was er zu
messen behauptet — P-Quellen getrennt (O5), kein erfundener Belegpreis (O17),
Gate mit Intervall gegen Referenzen (O6), Rolling-PICP in Tagen mit Hysterese
(O4), verstrichene Fenster sichtbar (O38).**

### Geändert

- **P-Quelle je Ledger-Zeile (O5, P1):** `record_snapshot` speichert `p_source`
  je Zeile — Verteilungs-P aus den Draws (`verteilung`), sonst die Ledger-Quote
  (`basisrate`), sonst `keine`. `compute_advice_stats` weist den Brier je Quelle
  getrennt aus (`brier_by_source`, `brier_all_by_source`, `p_source_counts…`),
  und das Gate (`gate_n`/`gate_brier`) rechnet ausschließlich über Verteilungs-P:
  Die Basisrate ist per Konstruktion selbstkalibriert und darf das Gate nicht
  öffnen. Feedback-Store Schema 4 → 5 rekonstruiert die Quelle für Altbestände
  mit Kennzeichnung (idempotent); `LUECKEN.md` sagt wieder dasselbe wie der Code.
- **Ein-Tipp-Beleg bucht Live-Preis statt Median (O17, P1):** „Ja, wie empfohlen“
  buchte den Prognose-Median als `price_paid` — die Wallet-Bilanz rechnete mit
  einem Preis, den niemand gezahlt hat. Jetzt bucht der Tipp den frischen
  Live-Preis mit Herkunft (`price_source`); ohne Live-Preis öffnet sich die
  Maske und es wird **kein** Beleg angelegt. `expected_price` wird nie als
  `price_paid` gesendet (Unit-Test). Dazu die verifizierte Ersparnis als zweite,
  ausdrücklich so benannte Spalte (`saved_verified_eur`, ohne Belege mit
  Prognosepreis, `n_prognosis_price` für den Altbestand).
- **M7-Gate mit Intervall gegen zwei Referenzen (O6, P1):** Das Gate bestand bei
  Punkt-Brier < 0,25 — dem Score einer konstanten 50-Prozent-Vorhersage. Jetzt
  besteht es erst, wenn die Obergrenze des Block-Bootstrap-Intervalls
  (Tagesblöcke in Europe/Berlin, 95 %, 1000 Ziehungen mit festem Samen) unter
  beiden naiven Referenzen auf der Verteilungs-Grundgesamtheit liegt:
  konstanter Basisrate und Leave-one-out-Klimatologie je (Stunde, Wochentag).
  Unter 10 Tagesblöcken bleibt das Intervall `null` („nicht messbar“); die
  Antwort nennt Intervall, Fenstergröße und beide Referenzen (`gate_brier_ci`,
  `block_days`, `n_day_blocks`, `bootstrap_samples`, `gate_ref_base`,
  `gate_ref_climate`). `brier_threshold` (0,25) ist nur noch das dokumentierte
  Münz-Niveau. Die GUI zeigt Punkt, Intervall und Referenzen (`m7GateLine`,
  System-Metrik), KONZEPT §0.4/§5.1 nennt die neue Regel.
- **Rolling-PICP als Tagesmittel mit Hysterese (O4, P1):** `rolling_picp_7d`
  poolte autokorrelierte 5-Minuten-Punkte und kippte das Badge ohne Hysterese.
  Jetzt zählt jeder Tag genau eine Stimme (Mittel der Tagesquoten, Fallzahl =
  Tage mit bewerteten Punkten, Minimum 3) und das Badge läuft als Kette über die
  Tageshistorie: Wechsel erst 1,5 pp jenseits der Schwelle (halber
  Grün/Gelb-Abstand). Bewusst kein `noise_band`-Muster — bei n = 7 Tagen wäre
  2σ ≈ ±22 pp, größer als jeder Schwellenabstand; das Badge würde als Latch
  kleben und Rot die §4.4-Empfehlung permanent blockieren. Die Fallzahl steht in
  der Antwort (`current.n_days`, `quality.rolling_picp_7d_days`). Beispiel:
  200 Punkte/100 % plus drei Tage/50 % ergeben 62,5 % statt gepoolter 93,5 %.
- **Fensterbilanz statt unsichtbarer Wirkung (O38, P1):** `expired`-Episoden
  wurden erfasst, aber nie gezählt — sichtbar waren nur abgerechnete Fälle.
  `compute_advice_stats` zählt jetzt genutzte (`resolved`) gegen verstrichene
  (`expired`) Fenster je 7/30 Tage (`episodes_used_7d`, `episodes_expired_7d`,
  `episodes_used_30d`, `episodes_expired_30d`) plus laufende Folgen
  (`episodes_open`) — nur Folgen mit echter Empfehlung, datiert nach `closed_at`.
  Das Labor (Vertrauens-Konto) zeigt „x von y Fenstern genutzt“ mit abgerechneten
  Empfehlungen gegen verstrichene Fenster: die Gegenprobe zur Trefferquote.

### Neu

- **`tests/test_o5_p_source.py`** (11 Fälle): `p_source` je Zeile, Brier je
  Quelle, Gate nur über Verteilungs-P, Migration 4 → 5.
- **`tests/test_o17_prompt_fill.py`** (10 Fälle): Tipp bucht Live-Preis mit
  `price_source` (Server-Nowcast zählt als `live`), unbekannte Herkunft wird
  abgewiesen, Tipp ohne Preis wird nicht gebucht, `prognose` nie an neue
  Belege, verifizierte Ersparnis ohne Prognose-Belege (auch je Zeile). Dazu
  der Playwright-Fall in `web/e2e/demo.spec.ts` (Tipp bucht Live-Preis, nie
  Median).
- **`tests/test_o6_gate_interval.py`** (13 Fälle): Gate erst bei Obergrenze
  unter der Basisraten-Referenz (synthetische Fälle bekannter Güte), Blockzahl-
  Untergrenze, Determinismus (fester Samen), Helper-Exaktheit.
- **`tests/test_o4_picp_days.py`** (4 Fälle): Tagesstimme gegen Pooling,
  Hysterese-Kette, Lückentage; dazu die Hysterese-Parametrisierung in
  `tests/test_backtest.py` und der Fallzahl-Pin im B4-Güte-Test.
- **`tests/test_o38_windows.py`** (6 Fälle): expired-Folge in Wochen- und
  Monatszähler, `no_advice`-Ausschluss, offene Folgen, `closed_at`-Fallback.
  GUI-Seite: `windowsUsedLine`-Fälle in `web/src/data.test.ts`, Render-Tests
  in `web/src/views/Labor.test.tsx`; `format-convention.test.ts` bleibt grün.

### Prüfungen

- Lokal grün: `ruff check` + `ruff format --check`, **889 pytest**, **1086
  Vitest**, `tsc --noEmit`, `npm run build`.
- Bewusst **nicht** umgesetzt: O43 (Beleg ohne Zeitstempel lernt die Stunde
  nicht aus dem Server-Stempel) — als Nebenbefund aus der O17-Umsetzung
  dokumentiert und nach Batch 5 (P2, Rechnung und Statistik im Einzelnen)
  verwiesen, statt Batch-2-Scope-Creep. Siehe
  `OPTIMIERUNGS-BEFUND.md`.
- Browser-Suiten (Alltag, Demo, Mobil) wie gehabt der CI vorbehalten —
  Chromium ist in der Sandbox nicht installierbar.

## [0.44.0] – 2026-09-16

**Batch 1 des Optimierungs-Befunds
ist umgesetzt: zwei stille Falschaussagen. Die GUI-Buchung galt als 12-Uhr-Tankung
(O1), und die Veröffentlichung der Prognosen war ab rund fünf Stationen nicht
mehr lesbar — ohne Fehler, ohne Alarm (O22).**

### Geändert

- **Tankuhrzeit aus dem Beleg statt erfundener 12 Uhr (O1, P0):** `record_fill`
  las die Uhrzeit aus einem Feld, das die GUI nie sendet (`clock_hour`), und
  fiel auf 12 Uhr zurück. Damit landete jeder über die GUI erfasste Beleg im
  w(h)-Histogramm bei 12 — und ab dem achten Beleg stand die Personalisierung
  der Fensterreihenfolge auf der Mittagsspitze der Engine-Projektion, also auf
  einer Uhrzeit, die nie gemessen wurde. Jetzt wird `clock_hour` **serverseitig**
  aus `tanked_at` in Europe/Berlin abgeleitet (`clock_hour_from_fill` in
  `app/feedback.py`): kein GUI-Auftrag, keine Pflicht für RP2 oder CSV-Import.
  Der Zeitstempel gewinnt gegen eine widersprechende `clock_hour`-Angabe, damit
  Beleg-Zeit und Beleg-Stunde eine Wahrheit bleiben.
- **Herkunft je Beleg (O1):** Neues Feld `clock_hour_source` ∈ `beleg` (die GUI
  hat die Stunde selbst geschickt) · `abgeleitet` (aus dem Zeitstempel
  rekonstruiert) · `default` (kein Zeitstempel — die erfundene 12-Uhr-Projektion).
  `GET /api/v1/fills` liefert es mit, `POST /api/v1/fills` braucht es nicht: Wer
  nichts schickt, bekommt die abgeleitete Stunde.
- **Altbestände werden nicht still umgeschrieben (O1):** Feedback-Store
  Schema 3 → 4 (`_migrate_store_v4`): Belege aus Version 3 behalten ihre
  12-Uhr-Werte und tragen danach `default` als Herkunft, der Lauf ist
  idempotent. Die Zusammensetzung des Histogramms ist sichtbar:
  `wh_clock_sources`, `wh_measured_n`, `wh_default_n` in
  `GET /api/v1/stats/summary`, `personalization.measured_fills`/`default_fills`
  in `/api/v1/decide` — und die GUI hängt den Satz an:
  `3 Belege ohne Zeitstempel zählen als 12 Uhr.`
  ([MICROCOPY §4b](../produkt/MICROCOPY.md#4b-bereich-übersicht-feste-muster)).
- **Snapshots nennen keine erfundene Emit-Uhrzeit mehr (O1):** Fehlt
  `clock_hour` im Snapshot, ist der Emit-Zeitpunkt die Quelle; der
  Stunden-Fallback von `classify_compliance` bekommt den Minutenanteil
  (45-Minuten-Toleranz bleibt).
- **Veröffentlichung kompakt statt `indent=2` (O22, P0):**
  `data/runtime/engine/current.json` ist ein Maschinen-Artefakt und wuchs mit
  Einrückung und voller float-Präzision. `engine/storage.py::write_json` schreibt
  es jetzt kompakt (`indent=None`, enge Separatoren) und gibt die Byte-Größe
  zurück; `indent=2` bleibt Default für kleine, menschenlesbare Dateien.
- **Preise und Quantile gerundet (O22):** `PUBLICATION_DECIMALS = 4` in
  `app/model_jobs.py`, angewandt in `_records`/`_draws` — also vor der
  Prozessgrenze des Worker-Pools. 0,0001 €/L = 0,01 ct/L, feiner als jede
  Anzeige und jede Schwelle; die Ratchet-Tests verbieten sechs
  Nachkommastellen und Einrückung in der Veröffentlichung.
- **`read_json` unterscheidet „zu groß“ von „fehlt“ (O22):** Bisher gab es über
  dem 10-MB-Leselimit still `{}` zurück — denselben Wert wie „noch keine Daten“.
  Jetzt nennt `read_json_checked()` den Grund (`missing` · `too_large` ·
  `invalid`), `publication_status()` meldet Größe und Lesbarkeit **ohne Parse**
  (nur `stat`, das Healthcheck-Budget bleibt), und `app/alarms.py` schlägt an:
  `publication_large` (warn) über `PUBLICATION_BUDGET_BYTES` = 6 MB,
  `publication_unreadable` (error) über `READ_JSON_MAX_BYTES` = 10 MB oder bei
  ungültigem JSON — mit Grund in der Meldung und ohne Pfad (der Alarm geht auch
  über ntfy raus). Der Modell-Lauf nennt die Größe zusätzlich im Job-Log
  (`models: Veröffentlichung 7,3 MB (11 Stationen, 2 Kraftstoffe, …)`).

### Neu

- **`publication`-Block in `GET /api/v1/health`:** `bytes`, `budget_bytes`,
  `max_bytes`, `over_budget`, `readable`, `error_code`, `reason`
  ([API.md](../referenz/API.md#health)). Eine fehlende Datei ist kein Fehler — vor dem
  ersten Modell-Lauf gibt es keine Veröffentlichung (`reason: "missing"`,
  `error_code: null`). Betriebsanleitung mit `du -h`/`jq`-Checks:
  [BETRIEB.md](../betrieb/BETRIEB.md#größe-der-veröffentlichung-o22-seit-0440).
- **`tests/test_o1_clock_hour.py`** (15 Fälle): UTC → Berlin, Winterzeit,
  Widerspruch Beleg-Zeit gegen Beleg-Stunde, Migration 3 → 4 inkl. Idempotenz,
  Wirkung auf das w(h)-Histogramm, `clock_hour_source` in der API-Antwort.
- **`tests/test_o22_publication_size.py`** (9 Fälle): der Batch-Check —
  elf Stationen mit Produktionsparametern (`bootstrap_samples=2000`,
  `train_days=42`, 24 h/72 h/168 h, 500 publizierte Draws) über die
  Originalfunktionen `_records`/`_draws`/`write_json`, unter 8 MB **und** über
  dem Warn-Budget; Health-Payload nennt die Größe; künstlich zu große Datei →
  `publication_unreadable` mit Grund; ungültiges JSON als eigener Grund;
  fehlende Datei bleibt Zustand; Ratchets gegen Einrückung und gegen sechs
  Nachkommastellen. Dazu ein Echtlauf-Test in `tests/test_app_jobs.py`
  (kompakt, parsebar, `jq -e .failures`-fähig, Größe im Log).

### Messung

Elf Stationen, Produktionsparameter, dieselbe Veröffentlichung:

| Format | Größe | Lesbar? |
|---|---|---|
| `indent=2`, volle Präzision (bis 0.43.2) | 22,40 MB | nein — über dem 10-MB-Limit, still `{}` |
| `indent=2`, gerundet | 17,71 MB | nein |
| kompakt, gerundet (ab 0.44.0) | **7,28 MB** | ja — über 6 MB, also `publication_large` |

Eine einzelne Stations-Zeile: 2,04 MB → 0,66 MB.

### Prüfungen

- Lokal grün: `ruff check` + `ruff format --check`, **832 pytest**, **1067
  Vitest**, `npm run build`.
- Bewusst **nicht** umgesetzt: O22-Maßnahme (d), das Aufteilen der
  Veröffentlichung je Kraftstoff/Station — es ändert die Form des Artefakts und
  damit jeden Leser (`/forecast`, `/stats/summary`, `/decide`,
  `/last_forecasts` — darüber auch der RP2-Cache). Die
  Klippe ist durch (a)–(c) plus Alarm benannt und gemessen; der Rest steht als
  offene Entscheidung in
  [LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis).
- Browser-Suiten (Alltag, Demo, Mobil) wie gehabt der CI vorbehalten —
  Chromium ist in der Sandbox nicht installierbar.

## [0.43.2] – 2026-09-16

**Vier Befunde aus der Nutzersicht (Lernstand-Satz, Tagesstreifen, Karten-Anker,
Mobil-Robustheit) sind behoben — die Mobil-Zusagen misst jetzt eine eigene
Browser-Suite, statt sie zu behaupten.**

### Geändert

- **Lernstand-Satz einmal („Jetzt“):** `nowVerdict.detail` **ist** der
  Lernstand (`learning ?? reason_short`); die Karte rendert ihn darunter ein
  zweites Mal. Die zweite Zeile ist weg, `views/Jetzt.test.tsx` zählt das
  Vorkommen (genau einmal).
- **Tagesstreifen auf einer Linie („Heute im Blick“):** Der Balken wuchs als
  Fluss-Element über Stunden- und Wertzeile, je höher er war, desto tiefer
  rutschte die Zahl, und auf 390 px ragten die Preise aus der ~27-px-Zelle.
  Jetzt wächst er in einer festen 12-px-Spur von unten, und die Spaltenzahl
  folgt der Breite, die „1,725“ braucht (5 · 10 · 19 Spalten). Ratchet in
  `a11y.test.ts`, Geometrie-Messung in `e2e/demo.spec.ts`.
- **Karte hält den Anker in der Mitte („Stationen“):** OSM-Karte und Radar
  zentrierten unterschiedlich (Referenzstation bzw. Zuhause). Beide nutzen
  jetzt `mapCenter()` (Zuhause → Referenzstation → erste Station); die
  €-Pins bleiben unverändert Netto-€ gegenüber der Referenz.
- **Kopfzeile umbricht (alle Bereiche):** Die Steuerzeile war 748 px breit und
  scrollte in 209 px Fenster — sichtbar waren kaum zwei Steuerungen. Sie
  bricht jetzt um (`flex-wrap`), die Wortmarke entfällt mobil (Symbol bleibt),
  und sie klebt erst ab `sm` (`sm:sticky`).
- **Untere Navigation:** „Stationen“ war 2 px breiter als seine Zelle und
  malte über den Nachbarn; jetzt enger gesetzt (`tracking-tighter`) mit
  `truncate` als Rückfall.
- **Belege mobil als Karte („Ich → Belege“):** Die Tabelle brauchte 560 px
  Mindestbreite und musste seitlich geschoben werden. Mobil steht je Beleg
  eine Karte (Zeit/Punkt, Station, Menge·Preis, Ersparnis, Storno), ab `sm`
  unverändert die Tabelle — beide aus derselben Quelle `web/src/fills.ts`.
- **Preis-Zwillinge (System) und Entscheidungsschwellen (Ich →
  Einstellungen):** dieselbe Behandlung; `min-w-[26rem]` ist weg, die Zellen
  polstern mobil kleiner, Stations-Kennungen brechen in der Karte um.
- **JSON und Log umbrechen (System, Labor):** Beide `<pre>`-Blöcke waren
  breiter als ihr Kasten; mobil brechen sie um
  (`max-sm:whitespace-pre-wrap`), ab `sm` bleiben die Zeilen wie eingetippt.
- **„/?tab=ich“ zeigt den Belegverlauf:** Der Verlauf kam als Teil der
  Overview-Antwort, die nur Jetzt/Stationen/Woche holen — ein kalter Aufruf
  von „Ich“ (geteilter Link, PWA-Start) zeigte „Noch keine Belege“, obwohl
  der Ledger gefüllt war. Auf „Ich“ liest die Liste jetzt
  `GET /api/v1/fills` selbst.
- **Heatmap (Labor):** Die Matrix bleibt die eine bewusst schiebbare Fläche
  (24 Stunden × Wochentage); mobil sagt der Text darüber das vorher
  (MICROCOPY §4c, „Heatmap mobil“).
- **Abhängigkeiten (Dependabot #110/#104/#75):** ruff 0.16.7,
  react/react-dom 19.3.0, vite 8.3.0, lucide-react 1.45.0, @types/* —
  übernommen statt einzeln gemergt. Die numpy-Untergrenze der Engine hängt
  jetzt am Interpreter (`< 3.12` bleibt bei 2.4.x, darüber ≥ 2.5.3), weil
  numpy 2.5 Requires-Python ≥ 3.12 hat und die CI-Matrix bei 3.11 beginnt.

### Neu

- **`web/e2e/mobile.spec.ts` misst die Mobil-Zusagen** statt sie zu behaupten:
  an 390 px prüft sie je Zustand, dass das Dokument nicht seitlich scrollt,
  nichts über das Bild hinausragt, keine Zelle über ihre eigene Box malt —
  und hält die Liste der bewusst schiebbaren Kästen (nur die Heatmap-Matrix)
  als Gegenprobe fest. Gemessen werden alle sechs Bereiche, die vier
  Ich-Unterseiten (mit über die echte API angelegten Belegen), die sechs
  Labor-Abschnitte und jeder Dialog eines Bereichs; die Fundstellen landen als
  `[mobil] <Zustand>: {…}` im Log.

### Prüfungen

- Lokal grün: `ruff check` + `ruff format --check`, **806 pytest**, **1064
  Vitest** (neu: `web/src/fills.test.ts`), `npm run build`.
- Neu in der Alltagssuite: `e2e/app.spec.ts` öffnet `/?tab=ich` mit einer
  Attrappe für `GET /api/v1/fills` und erwartet den Beleg in der Liste.
- Browser-Suiten (Alltag, Demo, Mobil) wie gehabt der CI vorbehalten —
  Chromium ist in der Sandbox nicht installierbar.

## [0.43.1] – 2026-09-16

**Der Prüfbericht „neue GUI + neuer Fallback“ (PR #121) ist dort archiviert,
wo Doku liegt — und die Reste, die er offen ließ, sind geschlossen.**

### Geändert

- **Prüfbericht archiviert:**
  Der Prüfbericht `REVIEW-NEUE-GUI-FALLBACK-2026-09-15.md`
  enthält den Wortlaut der Tiefenanalyse aus
  [PR #121](https://github.com/kollb/TankApp/pull/121) unverändert (Prüfstand
  0.37.0); §9 ist der Erledigt-Nachweis je Befund — B1–B12, M1/M8 und der
  Demo-Stack in 0.37.2, die E2E ohne Mocks in 0.38.0, die Bundle-Aufteilung in
  0.41.0. `docs/archiv/README.md` führt ihn mit Nachfolger-Verweis auf
  [LUECKEN.md](../planung/LUECKEN.md). Vorher lag der Bericht nur in der Wurzel des
  offenen PR — außerhalb der Doku-Regel („alle Dokumente in `docs/`“).
- **`windowStars`-Vertrag:** Der Kommentar in `web/src/week.ts` behauptete,
  die Stern-Schwellen entsprächen den Wort-Stufen der Ampel-Karte; tatsächlich
  trennt der 35-%-Schnitt **nur** die Sterne (unter 55 % heißt beides
  „unsicher“). Jetzt exakt benannt und in `web/src/week.test.ts` als Test
  festgehalten, damit Kommentar und Code nicht wieder driften.
- **Tankmenge bis 100 L auch in der GUI (Rest aus §5 des Berichts):** Server
  und Beleg kannten die Obergrenze seit 0.37.2 (`app/profiles.py` 10–100 L,
  Beleg 5–100 L), die Slider in „Ich → Fahrzeug“ und die Was-wäre-wenn-Zeile
  in „Jetzt“ kappten aber weiter bei **80 L** — `PROFILE_BOUNDS` war dabei
  toter Code. Jetzt ziehen beide Stellen ihre Grenzen aus `PROFILE_BOUNDS`
  (eine Quelle mit dem Server), der Fehlertext sagt „zwischen 10 und 100 L“,
  und [MICROCOPY.md](../produkt/MICROCOPY.md)/[API.md](../referenz/API.md) nennen dieselbe
  Spanne. Tests: `web/src/settings.test.tsx` (Slider-Grenzen),
  `web/src/views/Jetzt.test.tsx` (Annahmen-Zeile),
  `tests/test_profiles.py` (100 L → 200, 101 L → 400).
- **[RP2.md](../betrieb/RP2.md) an die Realität gezogen:** `/api/v1/series` ist
  gegen das NAS-`/api/v1/series` abgegrenzt (`station` statt `station_id`,
  Stundenraster 06–24 Uhr aus dem Ringpuffer statt Rohreihe 1–168 h);
  „Fallback-GUI v3“ → v4; „Bestes Fenster heute“ → „Bestes Fenster“ mit Tag
  (B7); „🔄 NAS prüfen“ → „NAS prüfen“ (Emoji seit 0.42.0 entfernt).
- **Testname:** `tests/test_rp2_fallback.py::test_template_is_the_v4_gui_without_mock_data`
  (vorher „v3“ — Nachtrag zu B12).
- **M1-Nachweis ehrlich gemacht:** Der Filter-Chip „nur offene“ (0.37.2 gegen
  M1 gebaut) war ungeprüft — der Erledigt-Nachweis nannte eine Testdatei ohne
  Filter-Fall. Die Sichtbarkeits-Regeln (Suche, Marke, „offen“) liegen jetzt
  als `atlasMatchesFilter` in `web/src/stations.ts` und sind in
  `web/src/stations.test.ts` festgehalten (5 Fälle, inkl. „die drei Regeln
  greifen zusammen“); `web/src/views/Stationen.test.tsx` hält zusätzlich Chip
  und Regel-Text im Markup fest.

### Prüfungen

- `ruff check` + `ruff format --check` ✓, **806 pytest** ✓, **1053 Vitest**
  (vorher 1044) ✓, `npm --prefix web run build` ✓ ohne Chunk-Warnhinweis.
- `tests/test_ledger_drift.py` hält die Stand-Zeilen (TODO, LUECKEN, neueste
  CHANGELOG-Version = App-Version) und die Liste „nicht gegen die aktuelle
  Version geprüft“ konsistent; `test_local_documentation_links_exist` prüft
  den neuen Archiv-Eintrag.
- Browser-Suiten wie gehabt der CI vorbehalten (Chromium-Download in der
  Sandbox gesperrt).

## [0.43.0] – 2026-09-16

**GUI-Text-Befund V3–V5 umgesetzt (PR #125, Abschluss des Befunds): ein
Mitteilungs-Register mit Rang, eine Symbol-Sprache mit Worten und eine
Einheiten-/Zeitraum-Form je Größe — jede Regel wieder als Ratchet.**

### Geändert

- **V3 (P2): Meldungen geordnet statt gestapelt.** Die Root konnte acht
  Blöcke über den Inhalt setzen (Rückmeldung, Datenstand, Installation,
  Update, Offline-Queue, „Browser ist offline“, E5-Hinweis,
  Verbindungsproblem), jede mit eigener Dauer. Jetzt entscheidet
  `components/Notices.tsx` (`reduceNotices`) einen Rang
  (Störung > Zustand > Hinweis > Erfolg), behält die höchste Stufe, reiht
  Gleichrangige mit „ · “ aneinander und hängt den Handlungs-Knopf aus der
  gewinnenden Meldung an. `components/NoticesView.tsx` rendert genau einen
  Block (`role="alert"` nur bei `error`). Dauer: **6 s**, nur Störungen
  bleiben stehen; die lokalen `voidNote`/`pinNote`-Zeilen bleiben am
  Wirkungsort.
- **V4 (P3): Worte statt Zeichen.** `✓ ✗ ✎ ✕ ★ ▼ ●` sind als
  Textersatz entfernt: Ergebnis „richtig/daneben/unentschieden“ im
  Tagebuch, „Jetzt tanken/Warten/Woanders tanken“ als Chips, „nur
  offene/alle Stationen“ als Filter, „Ja, wie empfohlen/Anders
  buchen/Noch nicht“ als Due-Knöpfe, ein lucide-Häkchen (aria-hidden) im
  Einrichtungs-Assistenten, Sterne bleiben dekorativ mit Wort-`aria-label`.
  `→`, `·`, `—`, `×`, `…` bleiben Fließ-/Formelzeichen.
- **V5 (P3): eine Form je Größe.** `euroPerHour` (€/h),
  `kilometersPerHour`/`kilometersPerHourSpeech` (km/h + Langform nur für
  Screenreader) und `timeSpanLabel` (24 Stunden/3 Tage/7 Tage) entstehen in
  `data.ts`; die Schreibweisen „Euro pro Stunde“, „Kilometer pro Stunde“ und
  „letzte 24 Stunden“ ↔ „24 Stunden“ sind zusammengeführt (der Prognose-
  Horizont behält bewusst sein „+N Tage“ — Blick nach vorn, kein Rückblick).
  Das Queue-Alter läuft über `ageWord` („vor 3 Stunden“ statt „2 h“).

### Prüfungen

- `microcopy.test.ts` um Regel 11 (Symbol-Ratchet, V4) und Regel 12
  (Einheiten/Abkürzungen, V5) erweitert; `components/Notices.test.ts` neu
  (Rang, eine Meldung, Dauer); `data.test.ts` hält die neuen Formatter.
- Lokal grün: **1044 Vitest**, `ruff check` + `ruff format --check`,
  `python -m pytest -q`; Browser-Suite wie gehabt (Chromium-Download in der
  Sandbox gesperrt, in CI grün).

## [0.42.0] – 2026-09-16

**GUI-Text-Befund T1–T8 und V1–V2 umgesetzt (PR #125): Die Texte richten sich
nach [MICROCOPY.md](../produkt/MICROCOPY.md) — und die Regeln stehen jetzt als
Ratchet im Test, nicht nur im Regelwerk.**

### Geändert

- **T1/T2 (P0): Anrede raus, Ton in der Rückmeldung.** Die letzten fünf
  Stellen mit direkter Anrede sind umformuliert (der Possessiv bleibt —
  MICROCOPY §1); das `🔄` in der Fallback-GUI ist weg. Der Ratchet in
  `microcopy.test.ts` prüft `du`/`dir`/`dich` und die Höflichkeitsformen,
  `tests/test_rp2_fallback.py` dasselbe für die Pi-GUI.
- **T6 (P0): Technik raus aus dem Nutzertext.** Datei-, Endpunkt- und
  Umgebungs-Namen stehen nur noch im Bereich „System“ (MICROCOPY §6 mit
  Ausnahme §4d); der Widerspruch zwischen §6 und §4d ist aufgelöst. Neuer
  Ratchet gegen Pfade und Endpunkte im Text.
- **T4 (P1): Zahlen über die Formatter.** Kilometer, Prozent, Cent und
  Komma laufen durch `data.ts`; `format-convention.test.ts` verbietet neue
  `toFixed`-Anzeigen und `€`/`€/L` im Quelltext.
- **T5 (P3): Dubletten zusammengezogen.** Wiederholte Sätze liegen einmal in
  `data.ts` (`NO_DATA_LINE`, `FILL_BOOKED_LINE`, `SHARE_URL_LINE`,
  `queuedNote()`, `saveFailedNote()`); ein Ratchet meldet jeden Satz, der
  zweimal eingetragen wird.
- **T7 (P2): Klartext vor Rohcode.** Englische Zustände sind übersetzt,
  Abkürzungen ausgeschrieben („Min.“, „ggü.“, „14 d“), Fehlercodes stehen
  hinter ihrem Satz.
- **T8 (P2): eine Frische-Zeile, ein Wortlaut je Zustand.** Neu
  `components/FreshnessLine.tsx` — alle fünf Bereiche nutzen denselben
  Baustein (vier lokale Ton-Tabellen gelöscht), „Preise ohne Stand“ statt
  „kein Stand“, `freshCountLabel()` für „1 frischer Preis“/„12 frische
  Preise“, zwei Retry-Formen („Erneut laden“ · „<Sache> neu laden“). Tabelle
  in MICROCOPY §5a.
- **V1 (P2): Diagramm- und Kartenfarben folgen dem Thema.** Neu
  `chartTheme.ts` mit benannten Rollen und `DARK_CHART`/`LIGHT_CHART`;
  64 feste Hexwerte in `LineChart`, `LabCharts`, `StationMap`, `Labor` und
  `Stationen` sind ersetzt. Vorher war die Fläche dunkel verdrahtet —
  Achsentext auf weißer Karte hatte 2,4:1 (AA verlangt 4,5:1). Der dunkle
  Achsen-Tick ist von 2,4:1 auf 3,75:1 angehoben; `a11y.test.ts` prüft jetzt
  **beide** Paletten gegen ihre Fläche.
- **V2 (P2): Erklärungen raus aus dem Tooltip.** Acht `title=`-Attribute
  trugen die einzige Erklärung einer Regel — auf dem Telefon und für
  Screenreader-Nutzer:innen unsichtbar. Die Regeln stehen jetzt im Text, der
  Tooltip bleibt kurz (MICROCOPY §4e, Ratchet: ≤ 80 Zeichen, ein Satz).

### Offen aus dem Befund

- **V3** (Mitteilungs-Register mit Rang), **V4** (Symboltabelle,
  `aria-hidden`) und **V5** (Einheiten- und Zeitraumformen) sind dokumentiert,
  aber noch nicht umgesetzt.

## [0.41.1] – 2026-09-16

**CI-Folge aus PR #130: alle fünf roten Checks sind repariert — das
Lighthouse-Gate misst jetzt CLS ≈ 0 auf allen drei Zuständen.**

### Geändert

- **Lighthouse-CLS grün (vorher 0,47 / 0,83 / 0,49, Budget ≤ 0,1).** Drei
  Ursachen, drei Gegenmittel:
  - *Erst-Paint-Gate:* Die Ansicht rendert erst, wenn die Shell-Daten
    (Preise, Gesundheit, Profile), die primäre Antwort des aktiven Bereichs
    **und** dessen View-Chunk da sind. Dadurch steht beim ersten echten Paint
    sofort das fertige Layout — der frühere Tausch „Skeleton → Inhalt“ mitten
    im Sichtbaren war die Hauptquelle der Verschiebungen. Das Gate öffnet
    einmal und bleibt offen (Tab-Wechsel und Polls bleiben flüssig); eine
    12-Sekunden-Leine schützt vor klemmenden Antworten. Ohne Stadt wird der
    Overview gar nicht abgefragt — dann blockiert nichts, der
    Einrichtungszustand rendert sofort.
  - *`scrollbar-gutter: stable`:* Ohne den Gutter taucht die Scrollbar genau
    in dem Frame auf, in dem der Inhalt länger als der Viewport wird; der
    Viewport wird schlagartig schmaler und die zentrierte Hülle samt
    Kopfzeile verschiebt sich horizontal (im Trace ein einzelner Shift mit
    Score ≈ 0,95). Mit reserviertem Gutter bleibt die Breite konstant.
  - *Chunk-Prefetch:* Die `import()`-Aufrufe der Bereichs-Views laufen seit
    Modulstart parallel zum Daten-Gate (Code-Splitting pro Bereich bleibt —
    U7). Gemessen: CLS 0,00 / 0,00 / 0,03, Performance 0,97–0,98,
    Barrierefreiheit/Best Practices/SEO je 1,0; Messwerte in
    [docs/entwicklung/QUALITAET.md](../entwicklung/QUALITAET.md).
- **Mobile E2E-Emulation + Overflows.** Die CI-Mobile-Checks liefen mit
  `isMobile: true`, das im Headless-Layout-Viewport auf 573 px aufweitet —
  die Suites nutzen jetzt Viewport 390×844 + `hasTouch`. Dazu die echten
  Überläufe dahinter: AppHeader-Steuerzeile (`relative min-w-0`, Logo
  `shrink-0`), `flex-wrap` in „Stationen“, `[overflow-wrap:anywhere]` für
  unbrechbare Mono-Tokens im System-Log, `z-[60]` für Level-1-Sheet und
  Profil-Manager über der Bottom-Navigation, `isolate` für die Kartenansicht.
  Lokal: 36/36 (Haupt-Suite) und 8/8 (Demo-Suite) grün.
- **Demo-Suite: Nachtkante + Daten-Race.** Der Tagesstreifen-Check erwartete
  zur Stunde 0 einen Marker, den die App konstruktionsbedingt nicht setzt
  (06–24-Uhr-Fenster; „Heute im Blick“ markiert vor 06:00 nichts) — der Test
  prüft jetzt die 0-Marker-Logik selbst. Der U2-Desktop-Check maß die Zellen,
  bevor die Overview-Antwort da war (Rennen, kein leerer Zustand) und wartet
  jetzt auf die Preise.
- **Engine: `ruff format`** für `tests/test_quality_gates.py` (Format-Check
  im CI rot).

## [0.41.0] – 2026-09-16

**GUI-Release: die acht Befunde U1–U8 aus PR 124 sind umgesetzt — die
Oberfläche folgt dem eigenen Entwurf (Typografie, Geräte-Raster, Routing,
Erklär-Treppe, Designsystem) und misst sich ehrlich.**

Der GUI-UX-Befund (Stand 0.38.0) hatte der
gebauten GUI eine „nicht umgesetzte Hälfte des Entwurfs“ bescheinigt: zu kleine
Schrift, ein Navigations-Streifen statt der Geräte-Raster, Bereichszustand ohne
URL, eine Erklär-Treppe mit Sprüngen statt Sheets am Ort, ein Lighthouse-Gate,
das den Labor-Bereich nie sah, und Props-Drilling, das jede Änderung teuer
macht. Alle acht Punkte sind abgenommen; das Protokoll wandert mit
Erledigt-Vermerk ins Archiv.

### Geändert

- **U2 (P0) — Tagesstreifen mobil lesbar.** Die Zellen des Tagesstreifens
  sind auf 390 px nicht mehr abgeschnitten; die 390-px-Semantik ist in
  `views/Jetzt.test.tsx` festgehalten.
- **U7 (P0) — ehrliche Qualitäts-Gates.** Lighthouse misst jetzt drei echte
  Zustände statt zweimal denselben Startschirm: den gefüllten Einstieg, den
  Labor-Bereich über das U4-Routing (`?tab=labor`) und den
  Einrichtungszustand auf einem zweiten, leeren Server (Port 1356). Die
  Budgets für Übertragungsvolumen (≤ 1,5 MB) und CLS (≤ 0,1) sind scharf
  (Fehler statt Warnung); Code-Splitting pro Bereich (`views/*` laden als
  eigene Chunks, `lazy()` + Suspense-Skeleton). Messwerte und Budgets in
  [docs/entwicklung/QUALITAET.md](../entwicklung/QUALITAET.md), Ratchet in
  `tests/test_quality_gates.py`.
- **U1 (P1) — Typografie-Rampe.** Fließtext und Zahlen sind überall ≥ 12 px
  und in `rem` statt `px`; 8/9-px-Klassen bleiben reine Dekoration. Ratchet
  in `web/src/a11y.test.ts`.
- **U6 (P1) — Designsystem-Radius.** Alle Karten laufen über `panel` und die
  Radius-Rampe (`rounded-2xl`/`-lg`/`-md`) in `components/ui.tsx`; ein
  Ratchet verbietet wilde `rounded-*`-Klassen außerhalb der Bausteine.
- **U3 (P1) — Geräte-Raster für die Navigation.** Mobil Bottom-Navigation
  (sechs Bereiche, ≥ 44 px Zielhöhe, Safe-Area), desktop Seitenleiste
  (`components/AppNav.tsx`); die Kopfzeile bleibt eine Zeile, die globalen
  Steuerungen scrollen seitwärts statt umzubrechen. Das Glossar ist kein
  Hauptbereich mehr — sein Eingang liegt im Labor-Kopf. Bereichs-Ansichten
  laden weiter als eigene Chunks. *Bewusst offen:* der zweispaltige
  Desktop-Inhalt (§13) steht als C12 in [TODO.md](../planung/TODO.md).
- **U4 (P2) — Bereichs-Routing.** Bereich und Labor-Abschnitt stehen in der
  URL (`?tab=…&section=…`), `pushState`/`popstate` werken, Browser-Zurück
  fährt die Ansichten in umgekehrter Reihenfolge ab; ein Test pro Bereich in
  `web/src/routing.test.ts`.
- **U5 (P2) — Erklär-Treppe bleibt am Ort.** Jeder „Warum?“-Zugang öffnet
  das Ebene-1-Sheet am Wirkungsort (auch der A-gegen-B-Vergleich in
  „Stationen“); der Labor-Sprung ist erst Ebene 2 und ausdrücklich. Die
  `labReturn`-Buchhaltung (Zurück-Knopf, Herkunfts-Zeile) ist entfernt — der
  Rückweg ist das Browser-Zurück aus U4.
- **U8 (P2) — Props-Drilling aufgelöst.** Neuer `state/overview.tsx`:
  Der OverviewContext hält die geteilten Daten (Preise, Overview-Poll,
  Profile, Navigation, Offline-Queue, Feedback); Tests injizieren den
  Zustand über `<OverviewProvider value={…}>`. Bereichszustand wohnt in den
  Views: Das Labor besitzt Spielplatz (ε, Tagesindex) und Modell
  (`views/laborModel.ts`), der System-Bereich sein Log-Terminal (Refs,
  Scrollverhalten, Start-Kommandos). Ergebnis: LaborView 41 → 4 Props,
  SystemView 32 → 1 Prop, `Dashboard.tsx` 2 201 → 564 Zeilen; die Kopfzeile
  wandert nach `components/AppHeader.tsx`, totes Gewicht
  (`modelWindows`, `selectedIsCheapest`, u. a.) entfällt.

### Hinzugefügt

- **Ratchets und Tests gegen das Wiederkommen:** Typografie- und
  Radius-Ratchet in `web/src/a11y.test.ts`, `AppNav.test.tsx`
  (Geräte-Raster), `state/overview.test.tsx` (Provider), umgestellte
  View-Tests (`views/Labor.test.tsx`, `views/System.test.tsx`) auf den
  injizierten Overview-Zustand; das Quality-Gate-Ratchet
  (`tests/test_quality_gates.py`) prüft die drei Lighthouse-Zustände.

### Dokumentation

- GUI-UX-Befund mit Erledigt-Vermerk archiviert
  (`docs/archiv/GUI-UX-BEFUND.md`);
  docs/planung/TODO.md führt die Abnahme unter „C. GUI / UX“ und als offene Zeile C12
  (zweispaltiger Desktop-Inhalt).
## [0.40.0] – 2026-09-15

**Das Prognose-Tagebuch erzählt dieselbe Ablehnung nicht mehr im
Halbstundentakt: „keine Empfehlung“ ist eine Zeile mit Grund und Station.**

Der Befund kam aus dem Betrieb (Labor → Vertrauens-Konto/Prognose-Tagebuch):
Das Tagebuch füllte sich mit „nicht bewertbar“-Zeilen, alle mit dem Satz „Kein
Vergleichspreis — Grund: die Empfehlung war selbst schon ‚keine‘.“ Drei
Ursachen, alle drei behoben:

1. Der Ledger kollabierte nur innerhalb von 30 Minuten. Solange ein Fenster
   offen blieb, trug jede Abfrage eine eigene Zeile (bei 30 Minuten Abstand
   greift `delta_m < 30` nicht mehr) — 388 nicht bewertbare Settlements gegen
   4 bewertete.
2. Der Grund der Ablehnung (Güte-Gate, fehlender Anker, kein Fenster,
   Grauzone) wurde am M7-Gate verschluckt; übrig blieb der tautologische
   Void-Code `no_advice`.
3. Lag die Station nicht mehr im aktuellen Set, zeigte das Tagebuch ihre rohe
   UUID.

Die Zahlen werden nicht schöngerechnet — die Voids waren echt. Sie stehen
jetzt **einmal je Episode**, mit dem Grund der Tabelle und dem Namen der
Station.

### Behoben

- **Eine Ablehnung ist eine Zeile, kein Takt.** `_same_advice`
  (`app/feedback.py`) kollabiert `no_advice` zeitunabhängig: Solange dieselbe
  Aussage gilt, ändert der Aufruf **nichts** am Store — kein Merge, kein
  Schreiben. `emitted_at` bleibt der erste Emit-Zeitpunkt (daran hängen
  Fenster, Ankerpreis und P-Schätzung), ein **gewechselter Grund** ist eine
  neue Zeile. Die 30-Minuten-Regel gilt weiter für Handlungsempfehlungen, wo
  jeder Emit einen eigenen Ankerpreis und damit eine eigene Messung trägt.
- **Warum der Schreibverzicht dazugehört (B7).** Ein Bestätigungs-Aufruf darf
  den Store nicht anfassen: `data_version()` liest dessen mtime-Wert, und
  damit hinge das ETag der Antwort an der Antwort selbst. Ein Schreibvorgang
  pro Aufruf entwertet also jedes ETag schon beim Ausliefern — jede
  Aktualisierung liefe in ein 200 samt 5–10-s-Neuberechnung (genau das, was
  B7 abstellen sollte) und auf der NAS-Platte fiele pro Seitenaufruf eine
  Schreiblast an. Die Demo-Suiten beider Ebenen prüfen die Revalidierung
  jetzt ausdrücklich (`tests/test_e2e_demo.py`,
  `web/e2e/demo.spec.ts`; dort gegen den Stand der jeweils letzten Antwort),
  und `tests/test_b4.py::test_snapshot_collapse_rule` hält fest, dass eine
  Bestätigung den Zeitstempel der Store-Datei nicht ändert.
- **Der Grund reist mit.** `_table_action` (`app/decide.py`) gibt den
  Ablehnungsgrund maschinenlesbar zurück (`quality_gate`, `no_anchor`,
  `no_forecast`, `no_window`, `gray_zone`, sonst `None`); der Snapshot
  speichert ihn als `decline_reason`, die Tagebuch-API liefert ihn mit. Vor
  der M7-Freigabe erscheint die Grauzone ohne Zahl
  (`GRAY_ZONE_REASON_GATE_SAFE`: „Preislage unentschieden …“) — die Antwort
  auf „warum nichts empfohlen wird?“ bleibt sichtbar, auch wenn die Anzeige
  der Empfehlung selbst noch aussteht.
- **Station mit Namen.** Der Snapshot reicht `station_name`/
  `alt_station_name` an das Tagebuch durch; der Renderer fällt nicht mehr auf
  die rohe ID zurück.
- **Tagebuch gruppiert gleiche Zeilen.** `groupDiaryEntries`/`diaryCountLabel`
  (`web/src/lab.ts`) fassen aufeinanderfolgende gleiche Ablehnungen zusammen
  („3×“, bei gekürzter Liste „mehrfach“) und zeigen die Zeitspanne von der
  ersten Bestätigung (`emitted_at` der ältesten Zeile) bis zur Abrechnung
  (`diaryStamp` = `settled_at`) — auch für die Zeilen aus der Zeit vor dieser
  Regel.

### Geändert

- **Feedback-Store-Schema 3.** `decline_reason` (nur bei Ablehnungen) ist ein
  neues Feld; `_migrate_store_v2_to_v3` zieht `snapshots`, `first_snapshot`
  und `last_snapshot` mit — Altbestand erhält `decline_reason: null` (der
  damalige Grund ist nicht rekonstruierbar), sonst wird nichts angefasst. Ein
  Store aus einer neueren Version wird weiterhin mit 503 abgelehnt.
- **Tagebuch-Satz bei Ablehnung.** Mit gespeichertem Grund heißt es „Kein
  Vergleichspreis — die App hatte hier keine Empfehlung: <Grund>.“; ohne
  Grund (Altbestand) bleibt der Void-Satz. Beide Muster stehen in
  [MICROCOPY.md](../produkt/MICROCOPY.md) §4c.

### Tests

- `tests/test_b4.py`: Tabellenaktion als 4-Tupel über alle
  Ablehnungs-Codes, Ablehnung vor M7 sichtbar/Empfehlung stumm, Kollaps über
  10/45/300 Minuten (Ablehnung, **ohne** Schreiben) gegen Append nach 45
  Minuten (Empfehlung), Grund-Wechsel als neue Zeile, Tagebuch mit Grund,
  Stationsname und Zeitspanne.
- `tests/test_feedback.py`: Migration 2 → 3 inklusive Idempotenz und
  `first_snapshot`/`last_snapshot`.
- `web/src/lab.test.ts`: Gruppierung, Anzahl-Label, Zeitstempel aus
  Emit/Abrechnung, neuer Ablehnungssatz; `microcopy.test.ts`-Fixture um die
  Pflichtfelder erweitert.
- `tests/test_e2e_demo.py` und `web/e2e/demo.spec.ts`: die Revalidierung
  (304) wird nach einem Aufwärm-Aufruf geprüft bzw. gegen den Stand der
  letzten Antwort — vorher hing sie an der Reihenfolge der Testfunktionen und
  am 60-s-Fenster.

## [0.39.0] – 2026-09-15

**Text-Release: die dreizehn Befunde T1–T13 sind umgesetzt — die GUI sagt
wieder, was sie zeigt.**

Der Lektorats-Befund hatte zwei Stellen gefunden, an denen Nutzer:innen das
Falsche lesen: Die Wochenlinie zeichnete den teuersten Tag als höchsten
Balken, während die Legende „höher = günstiger“ versprach (T1), und der
Aktions-Kanal zeigte „Speichern fehlgeschlagen“ grün mit Häkchen (T2). Beides
ist repariert; dazu elf Punkte, in denen die GUI vom eigenen Regelwerk
[MICROCOPY.md](../produkt/MICROCOPY.md) abwich — Benennungen, Anglizismen, Pfade im
Fließtext, Anrede, Vorzeichen und Doppelungen.

### Geändert

- **T1 — Wochenlinie in einer Richtung.** Der höchste Balken ist jetzt der
  günstigste Tag (`max − value` statt `value − min`); Legende, `aria-label`
  und `title` nennen dieselbe Richtung, der günstigste Tag ist im `title`
  benannt. Festgehalten in `views/Woche.test.tsx` (Balkenhöhe ↔ günstigster
  Tag, Ersparnis ohne Vorzeichen).
- **T2 — Fehler sehen nicht mehr aus wie Erfolge.** Neuer Baustein
  `components/FeedbackBanner.tsx`: Jede Rückmeldung trägt ihren Ton — `ok`
  (grün, Häkchen, `role="status"`), `warn` (amber, „lokal vorgemerkt“),
  `error` (rose, Warnzeichen, `role="alert"`). Die `✓`/`!`-Präfixe und die
  vier Ausrufezeichen entfallen, Einschübe schreiben sich durchgehend mit `—`.
  Install-Hinweis und Queue-Notizen nutzen denselben Kanal.
- **T3 — zwei Tankmengen, zwei Namen.** *Tankmenge* ist die Rechengröße
  (10–80 L, ganze Liter), *getankte Liter* der gebuchte Vorgang (5–100 L).
  Der Fehlertext behauptet kein Verbot mehr, das die Eingabe nicht kennt, und
  das Feld zeigt den gerundeten Wert zurück statt still zu runden.
- **T4 — „A gegen B“ nennt die Seite, die fehlt.** Ein fehlender Preis ergibt
  „<Station> hat keinen frischen Preis …“; nur wenn beide fehlen, steht der
  Satz über „beide Seiten“. Testfall mit gemischtem Set.
- **T5 — Tagebuch in den §4c-Worten.** Filter-Chips kommen aus
  `DIARY_FILTERS` (`lab.ts`): Richtig · Daneben · Unentschieden · Nicht
  bewertbar; Einführungssatz ebenso, der Grau-Zustand heißt überall „Keine
  klare Empfehlung“.
- **T6 — ein Name je Größe.** δ̂ = „Preis-Abstand“ (statt „Hauspreis-Abstand“),
  Regret = „Mehrkosten zum perfekten Timing“, Orakel = „Perfektes Timing
  (Orakel)“, Heatmap-Modus = „Günstig-Chance“, Systemfarbe = „Alles ok“.
- **T7 — ausgemusterte Wörter ersetzt.** „Prüfstand“ → „Backtest“,
  „Statistik“ → „Kennzahlen/Schwellen der Engine“, „Zurück zum Alltag“ →
  „Zurück“, „Buchung“/„Füllung“/„Tankbeleg“ → „Beleg“.
- **T8 — Deutsch zuerst.** „Stoßzeit“/„Nebenzeit“ statt „Peak“/„offpeak“,
  „außerhalb der Stichprobe“ statt „out-of-sample“, Caption „Günstig-Chance:
  …“, das `LIVE`-Badge entfällt; das Fachwort steht im Tooltip.
- **T9 — keine Pfade im Alltagstext.** §6 nennt die einzige Ausnahme
  (Einrichtungs- und Diagnose-Texte im Bereich „System“); `polling_missing`
  verweist dorthin statt den Vorgang ein zweites Mal zu beschreiben, `->` wird
  `→`, JSON-Feld-Quellen und Doku-Pfade wandern in den Tooltip, Meta-Sätze
  über die „alte System-Ansicht“ entfallen.
- **T10 — Anrede geklärt.** §1 erlaubt den Possessiv, verbietet direkte
  Anrede und Imperativ und lässt Fragen nur im Fällig-Prompt zu; die vier
  betroffenen Stellen sind danach formuliert.
- **T11 — Wort-Familien festgezogen.** Ein Wort für den gebuchten Vorgang,
  „Ersparnis“ als Betrag ohne Vorzeichen mit Richtung im Wort („1,60 €
  günstiger“), Alter überall über `ageWord`/`ageLabel` („vor 12 Minuten“),
  Einheiten durchgehend „L“.
- **T12 — Frage und Antwort aus einer Quelle.** Knopf und Sheet-Titel der
  Sortier-Erklärung kommen aus `atlasExplanation().title`, der Labor-Kopf
  zeigt die Herkunft einmal, der Coverage-Satz folgt dem §4a-Muster, die
  Nachschlage-Seite heißt überall „Glossar“, der Tankstand wird überall mit
  „Keine Angabe“ zurückgenommen.
- **T13 — Kleinschliff.** „Schwellen im Labor“, „Kommastellen erlaubt
  (z. B. 6,3)“, „Dunkel (Standard)“/„Hell“, `≈` und `×` statt `~` und `·` im
  E5-Banner, Prozent im Diagramm-Tooltip über `percentLabel`, „Wochenende/
  Feiertag“, kein Emoji im Fehlertext der Fallback-GUI, „— jetzt tanken
  passt.“ statt „ist okay“.

### Hinzugefügt

- **Ratchets gegen das Wiederkommen** (`web/src/microcopy.test.ts`):
  ausgemusterte Wörter und Synonym-Paare (§4), die §4c-Ergebnis-Worte gegen
  `lab.ts`, keine Ausrufezeichen am Satzende, keine `✓`/`!`-Präfixe. Dazu
  `components/FeedbackBanner.test.tsx` (Ton der Rückmeldung).

## [0.38.0] – 2026-09-15

**Zwei stille Ausfälle bekommen eine Stimme: der Webhook Pi → NAS wird
quittiert und wiederholt (B8), und die App-Shell kennt ihre Version (B10).**

Beide Punkte standen in der Lückenliste, weil sie im Betrieb nichts kaputt
*aussehen* lassen: Ein verlorener Trigger kostet nur den Aktualitätsvorteil,
eine alte PWA-Shell sieht aus wie die neue. Jetzt sagt die App in beiden
Fällen, was Sache ist — statt es zu verschweigen.

### Hinzugefügt

- **B8 — Webhook Pi → NAS mit Quittierung und Wiederholung.** Der Uploader
  sendet `POST /api/v1/jobs/trigger` weiterhin nach dem sicheren
  InfluxDB-Write, merkt den Trigger aber vor und liest die Antwort als
  Quittierung (`queued`/`debounced`/`duplicate`). Bleibt sie aus, wiederholt
  er mit Backoff (30 s … 15 min, höchstens 2 h) und gibt danach ehrlich auf
  („aufgegeben“) — der Intervaljob bleibt die Rückfallebene. Dauerhafte
  Fehler (`rejected`, `403`) werden nicht wiederholt, sondern benannt
  (Token-Vergleich). Der Zustand reist als `webhook_*`-Felder im
  Uploader-Herzschlag mit (nie Token oder URL) und wird in
  `GET /api/v1/collector/status` als `webhook` herausgehoben; die System-Ansicht
  zeigt die Zeile „Trigger Pi → NAS“ mit Klartext je Status. Ohne Ziel heißt es
  „keine Angabe“ — nicht „in Ordnung“.
- **B10 — Service-Worker-Versionierung, Update-Anzeige und Offline-Queue.**
  Die Cache-Namen waren fix (`…-v1`): Ein GUI-Update bemerkte niemand. Jetzt
  trägt die Shell die App-Version (`app/version.py`, beim Vite-Build gestempelt;
  bleibt ein Platzhalter stehen, bricht der Build ab), der neue Worker wartet
  statt sich unter der laufenden Seite auszutauschen, und die Ansicht zeigt
  „Neue Version verfügbar — diese Ansicht läuft noch auf X“ mit „Jetzt neu
  laden“/„Später“ (pro Sitzung gemerkt).
  Dazu die Offline-Queue aus §5.4: Belege und Vorsätze, die ohne Verbindung
  anfallen (Fetch-Fehler oder 502/503/504), werden lokal vorgemerkt und beim
  nächsten Kontakt nachgereicht — mit sichtbarer Zeile über den Tabs statt
  „Speichern fehlgeschlagen“. Beleg-`id` und `tanked_at` entstehen beim Tanken
  (der Server ist über `id` idempotent), 4xx wird gemeldet statt wiederholt,
  Älteres als 7 Tage verworfen, mehr als 50 Einträge ehrlich abgelehnt.
  Ablage in `localStorage` statt IndexedDB: winzige JSON-Objekte ohne
  Binärinhalt, LAN-App ohne Transaktionsbedarf — die Abweichung vom Konzept
  steht in `docs/planung/LUECKEN.md`.

### Tests

- `tests/test_b8_webhook.py`: 10 Tests — Wiederholung mit Backoff, Kappe,
  dauerhafter Fehler, Aufgabe nach 2 h, Herzschlagfelder, Collector-Status und
  der komplette Weg gegen den echten NAS-Handler (inkl. falschem Token).
- `web/src/views/System.test.tsx` und `web/src/system.test.ts`: die
  Webhook-Zeile in Klartext, inklusive „3 Versuche“ und „keine Angabe“.
- `web/src/service-worker.test.ts` und `web/src/components/UpdateBanner.test.tsx`:
  Versionssatz, Zurückhaltung (kein Dauerbanner, „Später“ pro Sitzung) und die
  reinen Entscheidungen ohne Browser.
- `web/src/offline-queue.test.ts`: Vormerken, Deckel, Altersgrenze, Nachreichen
  in Eingangsreihenfolge, dauerhafte Ablehnung und die Anbindung an `postFill`
  (ID + Tankzeit) und `postIntent` (Episodenpfad).
- `tests/test_ledger_drift.py`: Stand-Zeilen (TODO/LUECKEN/CHANGELOG) nennen die
  App-Version, kein Punkt ist offen **und** erledigt, offene Zeilen behaupten
  nicht „erledigt“ zu sein, jede Zeile unter „Bewusst offen“ trägt eine
  Statusmarke, und die drei seit 0.38.0 gebauten Themen sind dort nicht mehr
  gelistet.

### Dokumentation

- `docs/referenz/API.md` (`webhook`-Feld), `docs/architektur/ARCHITEKTUR.md` (Ablauf mit Quittierung),
  `docs/betrieb/BETRIEB.md` (Webhook-Zustandstabelle statt „weiterhin Fire-and-Forget“
  und ein Abschnitt „GUI-Update und Offline-Queue“), `docs/produkt/MICROCOPY.md`
  (PWA-Zeile), `docs/produkt/KONZEPT.md` (Queue-Ablage).
- **Arbeitsliste gradegezogen:** [TODO.md](../planung/TODO.md) stand im Kopf auf 0.32.0,
  während die App 0.37.2 war; erledigte Punkte hingen mit „*(Erledigt in …)*“
  weiter in den offenen Tabellen. Jetzt gilt: oben steht, was offen ist (nur
  noch B22), unten die Erledigt-Tabelle; jedem Punkt ist seine Version
  zugeordnet. [docs/planung/LUECKEN.md](../planung/LUECKEN.md) ist auf 0.38.0 gezogen, hat den
  fehlenden GUI-Neuentwurf-Abschnitt (0.33.0–0.38.0) bekommen, und die Tabelle
  „Bewusst offen“ führt statt der drei erledigten Themen nur noch die
  verbleibenden — jede Zeile mit Status (`Arbeit` / `wartet auf Betrieb` /
  `entschieden`), die Offline-Queue-Abweichung (`localStorage`) ausgewiesen.
  `tests/test_ledger_drift.py` hält die drei Regeln fest.
- **Stand-Zeilen ehrlich gemacht und der Liste einen Ort gegeben:** Sieben
  Dokumente trugen im Kopf noch 0.11.0 bis 0.37.1, obwohl ihr Inhalt seither
  durchgesehen wurde (README, docs/README, ANALYSE, API, ARCHITEKTUR, BETRIEB,
  INSTALL, MICROCOPY, QUALITAET) — jetzt 15.09.2026 · 0.38.0. `docs/README.md`
  führt dafür die Liste „Nicht gegen die aktuelle Version geprüft“ (ENGINE,
  KONZEPT, RP2, UMSETZUNG-FALLBACK-GUI-V2 und die versionlosen
  UI-NEUENTWURF/GUI-VORLAGEN/SPEICHER); ein alter Stand ist damit eine
  Entscheidung mit Ort statt einer stillen Lücke.
- **Falsche Aussagen korrigiert:** README und KONZEPT beschrieben die GUI noch
  als Alltag/Werkstatt/System/Einstellungen (jetzt sechs Bereiche: Jetzt, Woche,
  Stationen, Labor, Ich, System), READMEs „Stand der Umsetzung“ nannte
  Rate-Limiting (LAN-only entfernt) und führte Zweitmodell/Ensemble als offen
  (seit 0.31.0 implementiert); `docs/referenz/DATENWERKZEUGE.md` hatte eine doppelte
  Überschrift und die Programme `swap_stations.py`/`prune_influx.py` nicht,
  `docs/betrieb/STATIONEN-TAUSCH.md` keine Stand-Zeile, `docs/entwicklung/QUALITAET.md` die Suite
  ohne Mocks nicht.
- **Ratchet erweitert:** `tests/test_ledger_drift.py` verlangt zusätzlich eine
  Stand-Zeile und ein Inhaltsverzeichnis im Kopf jedes Dokuments und gleicht die
  Audit-Liste in `docs/README.md` in **beiden** Richtungen gegen die tatsächlich
  zurückgefallenen Dokumente ab.
- **Browser-Rolle dokumentiert:** `docs/architektur/ARCHITEKTUR.md` beschreibt die PWA jetzt
  als eigenen Abschnitt (zwei Caches mit Versions-Stempel und 30-Minuten-Grenze,
  wartender Service Worker, Offline-Queue in `localStorage`); README, MICROCOPY,
  QUALITAET, SPEICHER und die Fallback-Checkliste haben ein
  Inhaltsverzeichnis im Kopf.

## [0.37.2] – 2026-09-15

**Sanity-Check-Fixes nach dem tiefen Audit von GUI und Fallback (B1–B12, M1/M8).**
Vier funktionale Mängel waren reproduziert, aber von keinem bestehenden Test
gefangen: NaN brach die Prognose-Endpunkte, „Spätestens tanken“ schickte
`latest_by` 2–4 h versetzt, der Fallback nannte Fenster-Zeiten in UTC, und
Schreibaktionen über die Pi-Adresse schlugen mit 501 fehl. Dazu die
Parität/Lücken zwischen den Oberflächen und der defekte Demo-Stack.

### Behoben

- **B1 — NaN brach `/api/v1/last_forecasts`, `/api/v1/forecast` und `/api/v1/day`.**
  Die Engine publiziert Quantil-Punkte bewusst mit NaN („Punkt nicht gestützt“);
  mit `allow_nan=False` brach die gesamte Antwort mit `400 invalid_query` —
  pro Station ~29 % der Punkte. Jetzt wandelt `_sanitize_for_json`
  (`app/server.py`) nicht-endliche Floats zentral vor der Serialisierung nach
  `null` (die Konsumenten können `None` bereits), und `day_series` lässt
  ungestützte Punkte aus der Tageskurve aus (NaN ist kein Preis).
  `cache_forecasts.py` validiert die Payload („forecasts“-Liste), bevor etwas
  gecacht wird, und benennt die Ursache in der Fehlermeldung; die Fallback-
  Meldung „NAS war nie erreichbar?“ wurde ersetzt — sie schob dem NAS die
  Schuld zu, wenn das NAS gesund war. Integrationstest mit NaN-Publikation
  über alle drei Endpunkte.
- **B2 — `timeInputToBerlinIso()` hatte das falsche Vorzeichen (und einen
  Mitternachts-Rollfall).** „Spätestens tanken“ schickte `latest_by` um
  2× das UTC-Offset verschoben (Sommerzeit +4 h, Winterzeit +2 h) — der
  Server schnitt Fenster an der falschen Grenze, und die Annahmen-Zeile
  bestätigte die **falsche** Zeit. Fix: `− offsetMs` plus Normalisierung der
  Offset-Messung, wenn die Probe über Mitternacht fällt (Eingabe 23:59 →
  Probe 01:59). Fünf neue Tests (Sommer/Winter/Mitternacht/Rundtrip/
  ungültig).
- **B3 — Fallback-F1: Fenster-Zeiten in Ortszeit statt UTC.** `summarize_
  forecast` baute `time`/`date` mit `strftime` aus den UTC-Punkten — die
  Antwort-Karte zeigte „bis 19:25 Uhr“, während der Chip darunter denselben
  Zeitpunkt korrekt als „Morgen · 21:25“ renderte. Jetzt `astimezone(
  local_tz())` für `time`/`date`; der ISO-Stempel `at` bleibt UTC (die GUI
  rendert ihn selbst mit `Europe/Berlin`).
- **B4 — Proxy war nur GET/HEAD: Schreibaktionen über die Pi-Adresse → 501.**
  Beleg buchen, Intent melden, Job starten, Profil pflegen — alles
  „Unsupported method“ mit roher HTML-Fehlerseite. `do_POST/PUT/DELETE/
  PATCH` leiten jetzt wie `do_GET` transparent zur NAS weiter (Body nach
  `Content-Length`, Deckel 32 MiB → 413, `Content-Type` durchgereicht);
  NAS offline → ehrliche `503`-JSON-Antwort statt 501 (der Fallback bleibt
  nur lesend). Doku [RP2.md](../betrieb/RP2.md) nachgezogen.
- **B5 — System-Fußzeile war fast immer rot.** `systemFreshness` wertete
  alle vier Zeitstempel mit der 30-min-Preisschwelle ab — Modelle und
  Selektion laufen aber **täglich** (worker `INTERVALS`: 86 400 s), ein
  gesundes 20-h-altes Modell zählte als „old“ → rot unter dem grünen
  „Alles ok“-Badge. Jetzt je Stempel die passende Schwellenart
  (Health/Collector → `prices`, Modelle → `model`, Selektion → `selection`)
  und `STALE_AFTER_MINUTES.model` korrigiert von 180 min auf 24 h — der
  180-min-Wert behauptete einen „30-min-/Stunden-Takt“, den es nie gab.
  Damit ist die Frische-Fußzeile von „Jetzt“ (`nowFreshness`) konsistent:
  ein 20-h-altes Modell ist frisch, 30 h veraltet, 48 h alt.
- **B6 — Fenster unter einer Stunde renderte „22–22 Uhr“.** `hourRangeLabel`
  floor-te beide Stunden; ein 5-Minuten-Fenster 22:00–22:55 wurde zur
  Verdict-Headline „Warten bis 22–22 Uhr“. Liegt ein Ende innerhalb der
  Stunde, werden beide mit Minuten angegeben („22:00–22:55 Uhr“), ein
  entartetes Null-Fenster als Einzelschicht („22 Uhr“).
- **B7 — „Bestes Fenster heute“ zeigte auf morgen.** Das Fenster kommt aus
  den nächsten 24 h und kann morgen liegen — das Label behauptete trotzdem
  „heute“ (Fallback-Fakt 2 **und** das NAS-Zwilling in `nowFacts`). Jetzt
  benennt das Label den echten Tag: Fallback über `dayWord()` („heute“ /
  „morgen“ / „15.09.“), NAS `„Bestes Fenster“ + Tag` im Wert.
- **B8 — Fallback „günstigste Station“ ohne Freshness-Gate.** Die NAS nullt
  veraltete Preise vor dem Ranking; der Fallback sortierte nach Preis, egal
  wie alt die Meldungen waren (Puffer hält 2 Tage). `f2` in `/decide` trägt
  jetzt `fresh`/`age_minutes`/`fresh_in_set`/`oldest_age_minutes`; ohne
  frische Meldung im Set kippt die Antwort-Karte auf „Preis-Momentaufnahme“
  (grau, ohne „warten“-Look) mit dem Satz, dass das nur ein Preisvergleich
  sei — keine Empfehlung.
- **B9 — Fakt „Frische Preise“ ignorierte den Kraftstoff-Filter.** Gezählt
  wurden alle frischen Meldungen; in der Diesel-Ansicht zählt jetzt nur, wer
  auch einen Diesel-Preis meldet (`row.fresh && isNum(row.price)`).
- **B10 — `var(--line)` war nie definiert.** `.fact`-Boxen hatten in beiden
  Themes keine Umrandung (Deklaration verworfen). Jetzt `var(--border)`.
- **B11 — Mitternachtsmeldung fiel aus dem NAS-Streifen; 18 vs. 19 Zellen.**
  `buildStripCells` hatte 18 Zellen (06–23) und eine Meldung um 00:10 fiel
  durch den Filter — stiller Datenverlust. Jetzt 19 Zellen wie der Fallback:
  Zelle „24“ = Mitternachtsmeldung (00:00–00:59), Stunden 1–5 bleiben
  außerhalb des 06–24-Fensters. Layout (19er-Reihe ab 640 px, zwei Reihen
  mobil, Querformat) und Sparkline-Zählung nachgezogen.
- **B12 — Template-Kommentar sagte noch „v3“.** Jetzt v4.
- **Zeitbombe in der Woche-Ansicht (latent, erst am 15.09. sichtbar):**
  `weekWindowSummary` nannte den Tag über `dayLabel(window.start)` **ohne**
  Referenzzeit — das Wort „Morgen“ kippte zur realen Uhrzeit im Moment des
  Renderns (und ließ Tests um Mitternacht scheitern). Jetzt `now`-Parameter
  aus der Ansicht (wie `weekDays` und `weekExplanation` schon hatten).

### Hinzugefügt

- **M1 — Filter-Chip „offen“ in „Stationen“** (UI-NEUENTWURF §5.2 versprach
  `[E10] [offen] [Marke]`): nur Stationen mit aktuellem Preis für den
  gewählten Kraftstoff; „—“-Zeilen bleiben sonst sichtbar und sortiert
  nach hinten.
- **M8 — Tagesstreifen-Zellen sind Screenreader-erreichbar:** jede Zelle in
  NAS (`Jetzt`) und Fallback (Template) trägt `role="img"` + `aria-label`
  (vorher nur `title` = Maus-Hover).
- **Demo-Stack liefert wieder die Tageskurve** (`ops/quality/demo_data.py`):
  `make_query` honoriert den Stations-Filter (und das Zeitfenster) aus dem
  Flux-Text. Vorher lieferte sie alle Stationen, `LiveData.series` brach mit
  „Wrong identity“ → `influx_read_failed` → „Heute im Blick“ war in jeder
  Sicht-/Qualitätsprüfung des Demo-Stacks leer. Test: Flux-Text mit
  Stations-Filter liefert nur diese Station.
- **Grenzen einseitig vereinheitlicht:** Profil-Tankmenge jetzt 10–**100** L
  (GUI `PROFILE_BOUNDS`, `app/profiles.py`, Share-Params) — ein 100-L-Tank
  (Transporter/Diesel) war vorher nicht darstellbar, obwohl Beleg-Erfassung
  (5–100 L) und Pi-Fallback (5–100 L) ihn kannten.

### Geändert

- **Health-Probe des RP2 liest das vollständige Body** (bis 128 KiB) statt
  der ersten 4096 Bytes — bei Wachstum des Health-Payloads (mehr Alarms,
  längere Fehler-Strings) brach die Truncation die JSON-Prüfung.
- **`compareStationsPair`: toter Zweig entfernt** (un erreichbares
  `else if (deltaCt === null)` hinter der Null-Preis-Prüfung; der Abstand
  wird im Else-Zweig lokal neu berechnet, was dem Compiler das Nachweisen
  erspart).
- **Fallback-GUI 4.0 → 4.1**, App-Version 0.37.1 → 0.37.2.

### Tests

- 555 Web-Tests (vorher 544): `timeInputToBerlinIso` (B2), `systemFreshness`
  mit Modelle-/Selektions-Stempeln (B5), `hourRangeLabel` mit
  5-Minuten-Fenstern (B6), `buildStripCells` mit Mitternachtszelle (B11),
  `weekWindowSummary` mit festem Referenzzeit (Zeitbombe).
- 776 Python-Tests (vorher 758): NaN-Integration über `last_forecasts`/
  `forecast`/`day` (B1), `summarize_forecast` in Winter-/Sommerzeit (B3),
  Proxy-Write-Forwarding + ehrliche 503 ohne NAS (B4), `decide`-Frische-
  Felder veraltet/frisch (B8), Template-Regressionen (B7/B9), Demo-Query mit
  Stations-Filter (Demo-Stack), `cache_forecasts`-Payload-Validierung (B1).
- **Strukturell weiter offen:** Die Browser-Suite mockt alle `/api/v1/*`-
  Pfade und beweist Rendering, nicht Server↔GUI-Integration — genau deshalb
  fielen B1/B3 und der Demo-Defekt hier auf, nicht in der CI. Eine echte
  End-to-End-Prüfung gegen den (behebteten) Demo-Stack gehört in
  `web/e2e/`, sobald ein Browser zur Verfügung steht (Playwright-Download in
  der Sandbox blockiert). Begründet in [LUECKEN.md](../planung/LUECKEN.md).

### Dokumentation

- [RP2.md](../betrieb/RP2.md): Stand/Version, Changelog 4.1, Proxy-Schreib-
  verhalten (inkl. 503 ohne NAS), `decide`-Frischekontext.
- [LUECKEN.md](../planung/LUECKEN.md): E2E-ohne-Mocks und PWA/Service-Worker als
  begründet offen eingetragen.

## [0.37.1] – 2026-09-14

**Abnahme-Fix nach der echten NAS/Pi-Prüfung:** Die NAS-GUI ist abgenommen;
in der Pi-Fallback-GUI war der Ortsfilter kaputt, wenn das Polling-Set mit
kurzen Stadt-Keys wie `FRA`/`GT` arbeitet. Zusätzlich ist der GUI-/Fallback-
Sanity-Check als archivierter Prüfbericht dokumentiert.

### Behoben

- **Fallback-Ortsfilter FRA/GT:** `rp2/fallback_gui.py` bewahrt jetzt neben dem
  sichtbaren Stadtlabel auch den stabilen Set-Key aus `polling.json`
  (`city_key`/`city_label`) und liefert `city_options` an das Template. Die
  Auswahl oben zeigt dadurch z. B. `FRA · Frankfurt` und `GT · Gütersloh`;
  die Fallback-API akzeptiert sowohl den Key als auch das ausgeschriebene
  Label. Der Fehlerzustand „20 Stationen gelistet, aber oben keine FRA/GT-
  Auswahl“ ist damit abgedeckt.

### Dokumentation

- Sanity-Check GUI/Fallback als Stichtagsbericht
  `docs/archiv/GUI-FALLBACK-SANITY-2026-09-14.md`.
- Die abgeschlossene Umsetzungs-Checkliste des GUI-Neuentwurfs wurde nach
  `docs/archiv/UMSETZUNG-GUI-NEUENTWURF-2026-09-14.md` verschoben.

### Tests

- `tests/test_rp2_fallback.py`: Regressionen für kurze Stadt-Keys, neue
  `city_options`, Filter per `city=GT`/`city=FRA` und weiter gültige
  ausgeschriebene Labels.

## [0.37.0] – 2026-09-14

**Phase 4 des GUI-Neuentwurfs steht: „System“ in den §5.5-Bausteinen —
Zustand, Daten, Läufe, Störungen, Diagnose — plus drei Korrekturen aus der
Nutzung.** Die Anlage bleibt vollständig (Collector, InfluxDB, Modelle, Jobs,
Alarme, ntfy, API-Explorer, Belege-CSV), nur die Reihenfolge ist neu. Der
Diagnose-Export bündelt Version, Zustand, Coverage und die letzten Log-Zeilen
als JSON, ohne Tokens. `/api/v1` bleibt die einzige API (kein v2-Baum);
UX-KPIs aus §15 sind ohne Realnutzung unmessbar; der Service-Worker existiert,
B10 (Versionierung, Update-Banner, Offline-Queue) bleibt offen. Dazu drei
Korrekturen: Zahlen wieder in den Streifen-Zellen von „Heute im Blick“,
günstigste Stunde als Spanne bei Gleichstand (06–12, nicht nur 06–07), OSM-Karte
mit der Referenz geometrisch in der Mitte. Ehrlich dazu: die manuelle Abnahme
am echten Stand (S0/S1/Stufe A/Fehler/Offline, Pi-Fallback, Vorleser, §7.2–7.5)
steht weiter aus.

### Hinzugefügt

- **Bereich „System“ 2.0** (`web/src/views/System.tsx` + Logik in
  `web/src/system.ts`) nach UI-NEUENTWURF §5.5 in fester Reihenfolge:
  **① Zustand** (vier Bausteine je eine Zeile: Collector, Datenbank, Modelle,
  App), **② Daten** (Abdeckung, Lebenszyklus, Preis-Zwillinge, Güte),
  **③ Läufe & Protokolle** (Job-Karten + Job-Log), **④ Störungen** (Alarme,
  ntfy, Checkliste), **⑤ Diagnose** (CSV, Diagnose-JSON, API-Explorer) —
  darunter die Frische-Fußzeile. Einrichtungsschritte, Collector-Details und
  Güte-Kacheln bleiben. „Warum?“ öffnet Ebene 1 und springt ins Labor
  (`onDeepen` → `openLabor`).
- **Diagnose als Datei** (`systemDiagnosticExport`): JSON mit App-Version,
  Commit, den vier Zustandszeilen, Coverage, Alarmen und den letzten
  Log-Zeilen — ohne Tokens, ohne Pfade mit Zugangsdaten.
- **Gleichstand im Tagesstreifen** (`nowDayPanel`): liegen mehrere Stunden
  auf dem Bestpreis (Toleranz 0,05 ct/L), nennt die Kachel die Spanne
  (`06–12 Uhr`), nicht die erste Stunde.

### Geändert

- **„Heute im Blick“**: jede offene Streifen-Zelle trägt den Preis
  (`euro(value, 3)`), die Kachel „Günstigste Stunde“ liest `bestLabel`.
- **Karte**: OSM zentriert auf der Referenzstation und `fitBounds` über eine
  an der Referenz gespiegelte Bounding-Box (`boundsCenteredOn`) — Pins bleiben
  Netto-€ gegenüber der Referenz; Radar bleibt Zuhause-zentriert (km-Ringe).
- **Coverage-Gate**: Fenstertext wie geliefert (kein zweites „Uhr“), Bestwert
  und Schwelle über `percentLabel`.

### Tests

- 544 Web-Tests in 30 Dateien (vorher 492 in 28): neu `system.test.ts`
  (33 — vier Bausteine, Töne, Diagnose-Export, Frische, Einrichtung) und
  `views/System.test.tsx` (10 — feste Reihenfolge, Lädt/Leer/Fehler,
  Formatter-only). `now.test.ts` und `Jetzt.test.tsx` decken Gleichstand
  06–12 und Zellpreise; `StationMap.test.tsx` die zentrierte Bounding-Box.
- Python 758 (unverändert). Bundle: index 530,16 kB / 157,40 kB gzip
  (vorher 507,83 / 152,19). Ratchets kennen `system.ts`. Version 0.36.0 →
  0.37.0. Browser-Suite unverändert (kein neuer Spec); im Sandbox kein
  Playwright-Browser, der Beleg kommt aus dem CI-Lauf.

## [0.36.0] – 2026-09-14

**Phase 3 des GUI-Neuentwurfs steht: „Labor“ ersetzt die Werkstatt — eine
Aufklapp-Seite mit fünf Abschnitten, Tagebuch, Spielplatz und Glossar; die
Erklär-Treppe geht jetzt bis Ebene 2 („Zurück zu: …“).** Die alte
Werkstatt-Ansicht ist gelöscht, kein Nebeneinander, und sie liest dieselbe
Server-Antwort wie vorher (`/api/v1/stats/summary`, kein zweiter Poll).
Dazu sechs Korrekturen aus der Nutzung: „Referenz“ statt „Vergleich“ auf der
Karte, Haus-Symbol statt „Anker“, ein anklickbarer 7-Tage-Verlauf in jeder
Atlas-Zeile, „A gegen B“ mit Vorauswahl, eine graue Preisvergleich-Karte in
„Jetzt“ (das Beste ist auch ohne Modell sichtbar) und „Heute im Blick“ mit
Zahlen statt nur Kästchen. Ehrlich dazu: die manuelle Abnahme am echten
Stand (S0/S1/Stufe A/Fehler/Offline, Pi-Fallback, Vorleser-Stichprobe,
§7.2–7.4) steht weiter aus; die Browser-Suite ist auf „Labor“ umgestellt und
läuft im CI 16/16 grün (Desktop 1440 px + Mobil 390 px) — im Sandbox fehlt
der Playwright-Browser, der Beleg kommt aus dem CI-Lauf.

### Hinzugefügt

- **Bereich „Labor“** (`web/src/views/Labor.tsx`, Adressraum in
  `web/src/lab.ts`) nach UI-NEUENTWURF §6: Kopf mit Herkunftszeile und
  „Zurück“, Vertrauens-Konto mit dem echten Kalibrierungs-Stand, dann fünf
  Aufklapp-Abschnitte in fester Reihenfolge — **1** Was sagt die App
  eigentlich vorher? (Horizont-Tabs 24 h/3 Tage/7 Tage, Fan-Schritte,
  ehrliche Prinzip-Skizze ohne eigenes Modell), **2** Was heißt „ziemlich
  sicher“? (PICP, MASE, Top-3-Treffer, CUSUM-Drift in Worten, MAE aus dem
  Roll-Backtest), **3** Warum ist eine Station „meist günstig“? (δ̂-Balken,
  DoW×Stunden-Heatmap, Weg in den „A gegen B“-Vergleich), **4** Wie lernt die
  App aus Fehlern? (Tagebuch, Bilanz, ε-Regler), **5** Glossar von A–Z —
  dazu der **Spielplatz** („Was wäre gewesen, wenn …?“ mit Orakel, ε-Scan,
  „Eine Station sezieren“, Rohpreisen 24/72/168 h und CSV/SVG-Export).
- **Tagebuch aus echten Settlements** (`app/data.py` `diary()`,
  `GET /api/v1/advice/diary?limit=&outcome=`): je Empfehlung Aktion,
  Fenster, Preis beim Aussprechen, realisierter Fensterpreis, `p_correct`,
  `regret_eur` und das Ergebnis (`win`/`loss`/`tie`/`void`) — aus dem
  Persistent Store, nicht aus einer zweiten Wahrheit. Leer mit Grund
  (`no_settlements`/`no_advice_history`), `void`-Gründe im Klartext.
  Zwei Tests in `tests/test_b4.py`.
- **Erklär-Treppe Ebene 2** (§7): `nowExplanation().labHint` zeigt nicht mehr
  „In der Werkstatt vertiefen“, sondern den Abschnitt, der die Zahl beweist.
  Der Sprung klappt genau diesen Abschnitt auf, scrollt ihn in die Sicht und
  merkt die Herkunft als „Zurück zu: <Bereich> · <Anlass>“; der Zurück-Knopf
  führt an den Ausgangsort (`Dashboard.tsx` `openLabor`/`laborReturn`).
- **„Jetzt“ ohne Modell** (`nowBestNow` in `web/src/now.ts`): Die graue Karte
  nennt die günstigste Station mit offenem Preis, ihren Abstand zum teuersten
  Preis im Set in ct/L **und** €, bis zu drei Plätze und den Kartenlink —
  ohne zweite Station steht ein Satz statt einer Zahl („für einen Vergleich
  fehlt eine zweite Station“). Kein „Erwartet“, kein Modell.
- **„Heute im Blick“ 2.0** (`nowDayPanel`): Headline (günstigste und
  teuerste offene Stunde mit Abstand), Kacheln (günstigste, teuerste,
  Tagesmedian, jetzt gegenüber dem Median, Spanne in ct/L und €), der
  Tagesstreifen und eine Abdeckungs-Zeile („x von 18 Stunden mit offener
  Meldung — leere Stunden werden nicht geschätzt“).
- **Verlauf je Atlas-Zeile** (`views/Stationen.tsx`): Jede Zeile hat einen
  eigenen „Verlauf“-Knopf — er wählt die Station und scrollt zum Diagramm,
  damit der Verlauf auch bei zehn Stationen erreichbar ist. Das Diagramm ist
  derselbe Baustein wie im Stations-Labor (`LineChart` mit Achsen und
  Skala) mit Umschalter **24 h / 3 Tage / 7 Tage** und eigenem
  `series`-Poll (60 s) nur für die gewählte Station.
- **„A gegen B“ mit Vorauswahl**: Der Vergleich startet mit Top 1 gegen
  Top 2 der aktuellen Sortierung, benennt das im Badge („Vorauswahl: Top 1
  gegen Top 2“) und bietet „Vorauswahl wiederherstellen“ an.

### Geändert

- **„Referenz“ statt „Vergleich“ auf der Karte** (`components/StationMap.tsx`):
  Der Pin der gewählten Station trug ein Wort, das eine Handlung beschreibt —
  er benennt jetzt eine Rolle. Badge, Legende, Radar, Kartenknöpfe
  („Als Referenz wählen“) und Erklärtext sprechen dieselbe Sprache wie Liste
  und Detailkarte; die Haus-Erklärung trennt „Zuhause“ und „Referenzstation“.
- **Haus-Symbol statt „Anker“**: Der eigene Startpunkt ist ein Pin ohne Wort
  (aria/title „Zuhause, Startpunkt der Stadt“), und die Einordnungs-Zeilen
  heißen „1,2 km ab Zuhause“ statt „zum Anker“ — „Anker“ ist Polling-Set-
  Fachsprache, nicht Alltag.
- **Drift und MAE sagen, was sie wissen**: `cusum_drift.status: "unknown"`
  heißt im Labor „noch nicht messbar“ (nicht „unauffällig“), und MASE/MAE
  ohne Messwerte nennen den Grund — „noch keine Vergleichspunkte — der
  Roll-Backtest füllt sie“ — statt einer leeren Zahl.
- **ProfileManager-Text**: „Stadt und gewählte Station bleiben Gerätesache“
  (vorher stand dort „Vergleichsstation … Gerätetzung“).
- **Abschnitts-Fragen sind Überschriften**: Der Titel im Aufklapp-Knopf trägt
  jetzt `role="heading" aria-level={2}` — der Knopf bleibt der Schalter, aber
  Vorleser (und die Browser-Suite) finden den Abschnitt als Überschrift unter
  dem Seitenkopf. Die Zusage steckt in `views/Labor.test.tsx`.
- **Ratchets**: `microcopy.test.ts` und `format-convention.test.ts` prüfen
  `lab.ts` und `views/Labor.tsx` mit; `playwright.config.ts` hängt CI-Fehler
  als GitHub-Annotation an den PR (statt nur ins Log-Archiv).

### Entfernt

- **`web/src/views/Statistics.tsx`** (1.367 Zeilen) ist gelöscht — die
  Werkstatt existiert nicht mehr, auch nicht als Nebeneinander (Checkliste
  3.3). Ihre Inhalte leben im Labor weiter (Heatmaps, δ̂-Ranking, Fan-Chart,
  Kalibrierung, Rohpreise/Export), die System-Teile bleiben in „System“.

### Tests

- 492 Web-Tests in 28 Dateien (vor Phase 3: 462 in 26): neu `lab.test.ts`
  (16 Tests — Abschnitts-Reihenfolge, Sprung, Tagebuch-Sprache, Void-Gründe,
  Trefferquote) und `views/Labor.test.tsx` (7 Tests — fünf Abschnitte,
  Spielplatz, Tagebuch-Grund, Sprung mit Herkunft).
- 758 Python-Tests (vorher 756): zwei Tagebuch-Tests in `tests/test_b4.py`.
- Bundle: index 507,83 kB / 152,19 kB gzip (vorher 493,80/146,58).
- **Browser-Suite 16/16 grün im CI** (8 Tests × Desktop 1440 px/Mobil
  390 px): `web/e2e/app.spec.ts` und `horizons.spec.ts` sind auf „Labor“
  umgeschrieben (Heading „Verstehen, warum die App das sagt“, Horizont-Tabs
  und Zeitraum-Umschalter im Labor). Lokal war das nicht prüfbar (der
  Browser-Download scheitert im Sandbox, ECONNRESET); die erste CI-Runde
  deckte dabei genau den Fehler auf, den der Sichtprüfer sonst gefunden
  hätte — die Abschnitts-Fragen waren (noch) keine Überschriften.

## [0.35.0] – 2026-09-14

**Phasen 1+2 des GUI-Neuentwurfs stehen: „Stationen“, „Woche“ und „Ich“ —
und die alten Tabs „Alltag“ und „Einstellungen“ sind ersetzt.** Der
Preis-Atlas (Karte, Liste mit Referenz, 7-Tage-Verlauf, A-gegen-B-Vergleich),
der Zeit-Planer (7-Tage-Fenster-Raster mit Sterne und Tank-Abgleich) und der
Ich-Bereich (Fahrzeug, Belege, Bilanz, Einstellungen am Wirkungsort) lesen
dieselben Server-Antworten wie der alte Alltag (`/api/v1/overview`, kein
zweiter Poll). Ehrlich dazu: die manuelle Abnahme am echten Stand (S0/S1/
Stufe A/Fehler/Offline, Pi-Fallback, Vorleser-Stichprobe) steht aus
(Checkliste §7); der CI-Spiegel läuft inklusive Browser-Suite grün.

### Hinzugefügt

- **Bereich „Stationen“** (`web/src/views/Stationen.tsx` + Logik in
  `web/src/stations.ts`/`web/src/strip.ts`): der Preis-Atlas nach
  UI-NEUENTWURF §5.2 in fester Reihenfolge — Karte mit Netto-€-Pins →
  sortierte Liste (Netto-€ | Preis | Entfernung) mit sichtbarer Referenz
  (gewählt → Stamm-Station → nächste frische) → Station-Detail (Preis,
  Tagesrhythmus, Einordnung, 7-Tage-Verlauf der gewählten Station) →
  A-gegen-B-Vergleich (Server-Netto wo vorhanden, sonst Preis × Tankmenge
  mit „ohne Umweg“) → Frische-Fußzeile. Suche/⌘K springt in die Liste.
  Ehrlichkeits-Grenzen: Server-Netto gilt nur gegen die aktuelle Referenz,
  Ranglisten nur unter frischen Preisen, ohne Route keine
  client-seitige Strecke. Bewusster Schnitt: die 24-h-Sparkline je Zeile
  kommt erst mit der v2-Atlas-Antwort (Checkliste 1.10).
- **Bereich „Woche“** (`web/src/views/Woche.tsx` + Logik in `web/src/week.ts`):
  der Zeit-Planer nach §5.3 — Tank-Zeile (eigener Bereich, Schnellauswahl
  „¼ / ½ / ¾ / voll“ + Slider), 7-Tage-Raster aus `decide.windows_week`
  (je Tag das günstigste erwartete Fenster), Sterne nur aus Server-p
  (ohne p: null Sterne), Tage 5–7 „noch unsicher“ (entsättigt), Auswahl-
  Detail mit erwartetem Preis, Abstand zu jetzt, Sicherheit in Worten
  (Prozent nur auf Stufe A) und Tank-Abgleich (`tankReach`: die Server-
  Prüfung `blocks_wait` gilt nur für heute, kommende Tage zeigen ehrlich
  Reichweite statt „reicht bis Do“). Leere Tage bleiben leer — die App rät
  nicht.
- **Bereich „Ich“** (`web/src/views/Ich.tsx`): vier Unterseiten als
  ARIA-Tabs nach §5.4 — **Fahrzeug** (alle Default-Fields an einem Ort:
  Tankmenge, Verbrauch, Tankgröße, Zeitwert, Tempo, Fahrtcharakter,
  Profile), **Belege** (Schnellerfassung + Verlauf mit Storno; Einordnung
  gegen den Median des Sets als Standard, die meistgenutzte Station als
  zweiter Maßstab darunter — erst ab zwei Belegen an derselben Station),
  **Bilanz** (Monat/Jahr aus `fills/summary`, Stadt-Median ehrlich als
  „noch nicht messbar“) und **Einstellungen** (Stadt/Kraftstoff am
  Wirkungsort, read-only-Schwellen aus `stats/summary`, Dark/Light, Über).
- **Tankstand als Fakt in „Jetzt“**: Schnellauswahl „¼ / ½ / ¾ / voll“
  unter der Entscheidung (`onTankQuick`); der Server bleibt die
  Physik-Quelle (`tank`-Block der Decide-Antwort).
- **Was-wäre-wenn in der „Jetzt“-Karte** (§5.1): Liter, spätester Zeitpunkt
  und Zeitwert ändern sich direkt neben der Empfehlung (lokal, kein
  Setting); `assumptionHint()` benennt die ausschlaggebende Annahme
  („Kippt zu ‚Jetzt‘, wenn du vor HH:MM tanken musst …“).
- **Entscheidung 2.4 (Alarme) in [BETRIEB.md](../betrieb/BETRIEB.md)**:
  §11 streicht Preis-Erinnerungen/Push (es wird dafür keine Komponente
  gebaut); der System-Alarmweg (`app/alarms.py`, `app/notify.py`/ntfy B4,
  bestehende Codes) bleibt unverändert aktiv; Störungen erscheinen in der
  neuen GUI nur als Anzeige (Header-Punkt + System-Tab).

### Geändert

- **Tab-Struktur (§16, Tab-für-Tab):** `views/Daily.tsx` (−2 072 Zeilen)
  und der alte Einstellungen-Tab sind entfernt; die Navigation führt
  Jetzt → Stationen → Woche → Ich → Werkstatt → System → Glossar.
  `handleNowNavigate` zielt auf die echten Bereiche. Die Werkstatt
  bleibt (Phase 3 ersetzt sie), das Glossar bleibt.
- **E2e-Suite auf die neue Tab-Struktur umgestellt** (`e2e/*.spec.ts`,
  8 Tests × Desktop/Mobil = 16 Läufe): „honest setup state and all
  views“ (frischer Server: „Jetzt“ S0 → „Stationen“-Set-Karte →
  Werkstatt → System), „city/fuel changes never mix prices, closures
  never win“ (Isolation über die neuen Bereiche), „Ich:
  Fahrzeug-Defaults, Schwellen read-only, Dark/Light“ (Unterseiten als
  ARIA-Tabs adressiert), Decide-Fluss decide → intent → fill → due
  (inkl. „Serverfehler zeigt keinen Erfolg“) und die Horizons-/
  Zeitwert-Automatik-Tests in `horizons.spec.ts`.
- `app/version.py` 0.34.0 → 0.35.0; `docs/archiv/UMSETZUNG-GUI-NEUENTWURF-2026-09-14.md`
  (Phasen 1+2 abgearbeitet, Messwerte, F4-Liste) und `docs/produkt/MICROCOPY.md`
  kennen die neuen Dateien/Bereiche.

### Behoben

- **Woche-Ansicht crashte zur Laufzeit** (`week.ts`): Der Tag-Anker
  parste das de-DE-datierte Berlin-Format („14.09.2026“) mit
  `Date.parse` — das liefert `NaN`, und `weekDays` warf
  `RangeError: Invalid time value`. Der Anker kommt jetzt über das
  ISO-Berlin-Datum (en-CA), dasselbe Muster wie `now.ts`; `week.test.ts`
  deckt es (7 Tage, bestes Fenster je Tag, „noch unsicher“-Tage).
- **Datenfolge ist kein Defekt (Stationen):** Ein decide-`error_code`
  (z. B. `polling_missing` auf einem frischen Server) mit HTTP 200 war
  früher ein roter Fehlerzustand in der Liste. Jetzt ist rot nur eine
  tote Datenquelle (`data === null && error`); der fehlende Polling-Set-
  Zustand zeigt die ehrliche Set-Karte „Erst ein Set, dann der Atlas“
  (Regressionstest in `views/Stationen.test.tsx`).

### Tests

- 458 Web-Tests in 26 Dateien (vorher 352 in 20): Logik `strip.test.ts`
  (7), `stations.test.ts` (30), `week.test.ts` (19); Rendering
  `views/Stationen.test.tsx` (7), `views/Woche.test.tsx` (7),
  `views/Ich.test.tsx` (9) — alle mit fester Uhr (2026-09-14 12:00
  Berlin) und `renderToStaticMarkup`; dazu `mostUsedStation` (zweiter
  Maßstab unter dem Median).
- Microcopy- und Formatierungs-Ratchet kennen die neuen Dateien.
- **Browser-Suite grün** (8 Tests × Desktop/Mobil = 16 Läufe): Setup-
  Zustände auf dem frischen Server, Stadt-/Kraftstoff-Isolation,
  Decide-Fluss, Werkstatt-Horizonte und Zeitwert-Automatik.

## [0.34.0] – 2026-09-14

**Der erste Bereich des GUI-Neuentwurfs steht: „Jetzt“. Eine Entscheidung,
drei Fakten, höchstens drei nächste Schritte, ein Tagesstreifen und die
Frische-Fußzeile — in genau dieser Reihenfolge.** Dazu die Arbeitsliste
(`docs/archiv/UMSETZUNG-GUI-NEUENTWURF-2026-09-14.md`), die reparierte Entscheidungsvorlage
(`docs/produkt/UI.md`) und der Gleichschritt in der Pi-Fallback-GUI.
Ehrlich dazu: **die Abnahme auf dem Pi steht noch aus** (Checkliste §7.3);
die Sichtprüfung auf Desktop (1440 px) und Smartphone (390 px) ist mit
Demo-Daten durchgeführt, die Browser-Suite läuft mit 16/16 grün.

### Hinzugefügt

- **Bereich „Jetzt“** (`web/src/views/Jetzt.tsx` + `web/src/now.ts`): die
  Ampel-Karte 2.0 mit vier Ausgängen (`Jetzt tanken` · `Warten bis 18–20 Uhr` ·
  `Woanders tanken` · `Keine klare Empfehlung`), drei Fakten in fester
  Reihenfolge („Jetzt hier“ · „Bestes Fenster heute“ · „Tank reicht?“),
  höchstens drei nächste Schritte, Tagesstreifen 06–24 Uhr und
  Frische-Fußzeile. „Jetzt“ ist der neue Einstieg; der Alltagstab bleibt
  vorerst daneben stehen (Phase 1 entlastet ihn, sobald „Stationen“ steht).
  Kein zweiter Poll: derselbe `/api/v1/overview` versorgt beide.
- **Erklär-Treppe Ebene 1** (`web/src/components/Level1Sheet.tsx`): „Warum?“
  öffnet ein Sheet mit höchstens drei Sätzen, der Herkunft der Zahlen und
  genau einem Weg in die Tiefe (bis Phase 3: die Werkstatt).
- **Ehrlichkeits-Stufen sichtbar gemacht** (§10): Prozent nur auf Stufe A
  (≥ 100 abgeschlossene Empfehlungen, Brier < 0,25). Stufe B nennt Worte plus
  Fortschritt („Noch 34 abgeschlossene Empfehlungen bis zur Prozent-Anzeige.“),
  Stufe C bleibt grau mit Begründung („Das Modell lernt noch — 12 von 100 …“)
  und zeigt darunter die aktuellen Preise, statt den Nutzer ohne Zahlen zu
  lassen.
- **Fallback-GUI v4.0** (`rp2/fallback_gui.py`) im Gleichschritt: dieselben
  drei Fakten in derselben Reihenfolge (dritter Fakt „Frische Preise“, weil
  der Tankstand NAS-Sache bleibt) und die Frische-Fußzeile
  „Preise … alt · Prognose … alt“. Template-Wechsel per Versionsmarker,
  altes Template wird als `index.html.old` gesichert.
- **Arbeits-Checkliste** `docs/archiv/UMSETZUNG-GUI-NEUENTWURF-2026-09-14.md`: die vier Phasen
  aus §16 als abhakbare Schritte mit Definition of Done je Bereich, Baseline
  der Messwerte und Fallback-Gleichschritt.

### Behoben

- **Absturz auf der leeren Anlage (leere Seite).** `/api/v1/overview` antwortet
  auch dann mit HTTP 200, wenn die Empfehlung nicht berechnet werden konnte —
  im `decide`-Feld steht dann ein Fehlerobjekt **ohne** `primary`
  (`{"error_code": "polling_missing"}`). `web/src/now.ts` griff ungeprüft auf
  `decide.primary.action` zu; die Ausnahme riss die ganze React-Wurzel mit, die
  Seite blieb weiß. Jetzt durchgehend optional (`nowVerdict`, `nowStage`,
  `nowFacts`, `nowSteps`, `nowExplanation`, `learningNote`) und die Ansicht
  zeigt einen benannten Fehler mit Rohcode statt einer weißen Fläche; ohne
  Stationen bleibt der Einrichtungs-Zustand (der Fehler gewinnt nur, wenn die
  Anlage unerreichbar ist). Drei Regressionstests in `now.test.ts` und
  `views/Jetzt.test.tsx`.
- **Frische-Fußzeile datierte die Prognose falsch.** Dort stand
  `stats_summary.generated_at` — der Zeitpunkt der Antwortberechnung, also bei
  jedem Refresh „gerade eben“. Der Modell-Lauf datiert aus der
  Engine-Publikation (`quality.rolling_picp_7d_as_of`) bzw. dem Fit
  (`debug.fitted_at`); neue reine Funktion `forecastStamp` mit Test. Fehlt
  beides, sagt die Fußzeile ehrlich „Prognose kein Stand“.
- **`docs/produkt/UI.md` repariert:** In §12 waren zwei API-Zeilen
  verschmolzen (`ops/runs/{job}/start` + `ops/diagnostics`), §18 endete mit
  ~15 Fragment-Wiederholungen. Die Entscheidungsvorlage ist wieder lesbar.

### Geändert

- `docs/produkt/MICROCOPY.md`: neue feste Muster für „Jetzt“ (§4b) und die
  Fallback-Fakten/Fußzeile (§4a, Markerversion 4.0); die Tabs-Zeile nennt
  jetzt „Jetzt“ als Einstieg.
- `docs/betrieb/RP2.md`: Fallback-Version 4.0, Antwort-Karte beschrieben.
- `docs/README.md`: Index um `UI-NEUENTWURF.md` und
  `UMSETZUNG-GUI-NEUENTWURF.md` ergänzt.

### Tests

- 352 Web-Tests in 20 Dateien (vorher 306 in 18): `web/src/now.test.ts`
  (25 Fälle — vier Ausgänge, drei Fakten, Schritte, Frische, Ebene-1-Sätze,
  Wort/Prozent-Widerspruch)
  und `web/src/views/Jetzt.test.tsx` (9 Fälle — feste Reihenfolge, S0/S1,
  Fehler, Laden, Sheet).
- Microcopy- und Formatierungs-Ratchet kennen die neuen Dateien;
  `tests/test_rp2_fallback.py` prüft die drei Fakten samt Reihenfolge und die
  Frische-Fußzeile der Fallback-GUI.
- **Browser-Suite (`npm --prefix web run test:e2e`, 16 Tests in Desktop und
  Mobil) repariert:** Die Specs gingen vom Alltagstab als Startansicht aus; seit
  „Jetzt“ der Einstieg ist, wechseln sie ausdrücklich dorthin (`gotoAlltag`).
  Der Setup-Test prüft zusätzlich den neuen Einstieg (S0-Karte „Einrichten in
  drei Schritten“). `AGENTS.md` nennt den e2e-Schritt jetzt im Prüf-Spiegel.

## [0.33.1] – 2026-09-14

**Der Kopf der Fallback-GUI passt jetzt zur Inhaltsspalte — und der Desktop
nutzt seine Breite, statt sie zu verschenken.** Auslöser war die Sichtprüfung
der Fallback-GUI v3 auf einem breiten Monitor: Schriftzug links am Fensterrand,
Status-Pills rechts, dazwischen 1892 px Leiste über einer 1060 px breiten
Inhaltsspalte.

### Behoben

- **Kopf- und Steuerleiste laufen in der Inhaltsspalte.** Hintergrund und
  Rahmen bleiben vollflächig, der Inhalt teilt jetzt dieselbe Spalte wie
  `<main class="wrap">` (`--content: 1060px`, `--gutter: 14px`). Bei 1920 px
  stand der Leisteninhalt vorher 416 px neben den Karten.

### Hinzugefügt (ab 1100 px, nur Desktop)

- **Inhaltsspalte 1280 px** wie `max-w-7xl` der NAS-GUI statt 1060 px.
- **Kopf- und Steuerleiste in einer Zeile:** rund 60 px statt ~185 px hoch; die
  drei Kraftstoff-Tabs strecken sich nicht mehr über die volle Breite (Deckel
  420 px). Bei wenig Platz bricht die Leiste um — dann immer noch flacher als
  vorher. Mehr Inhaltshöhe, die Antwort-Karte bleibt länger sichtbar.
- **Alltag zweispaltig (7/5):** links Antwort-Karte und Tagesverlauf, rechts
  Stationen und Prognosen. Die DOM-Reihenfolge bleibt 1→4, die Kicker-Zahlen
  („1 · Empfehlung“) entfallen ab 1100 px — sie sind eine Lesehilfe für die
  einspaltige Handy-Ansicht.
- **Werkstatt:** Prognose-Karten zweispaltig; Rohdaten-Tabelle bleibt über die
  volle Breite.
- **Sticky-Chip** sitzt am Rand der Inhaltsspalte statt am Fensterrand.

Unterhalb von 1100 px ändert sich kein Pixel: Handy und Tablet behalten das
bewährte Layout (Leisten untereinander, Inhalt einspaltig, Kicker mit Zahlen).
Kein neuer Endpunkt, keine neue Abhängigkeit; das Template ersetzt sich über
seinen Inhalts-Hash selbst (Sicherung `index.html.old`), die Fallback-API
bleibt byte-identisch.

## [0.33.0] – 2026-09-14

**Die Fallback-GUI auf dem Pi ist neu gebaut: Antwort zuerst, Karten statt
Tabelle, Alltag und Werkstatt getrennt — und sie liest den Preis-Puffer nur
noch einmal pro Zyklus.** Umgesetzt ist das gebilligte Konzept aus
[PR #112](https://github.com/kollb/TankApp/pull/112) nach der Arbeits-Checkliste
`docs/UMSETZUNG-FALLBACK-GUI-V2.md`.

### Hinzugefügt

- **Fallback-GUI v3 (`rp2/fallback_gui.py`, VERSION 3.0):** Antwort-Karte
  zuerst (Verdict „Jetzt tanken“ / „Bis <Zeit> Uhr warten lohnt sich“,
  günstigste Station, Ersparnis, Route-Button), F1 als Fenster-Chip und F2 als
  Zweitplatzierter-Chip, **Stations-Karten statt Tabelle** auf allen Breiten
  (Name einzeilig mit Ellipsis, voller Name im `title`, Marke/Stadt/Fahrzeit in
  der Meta-Zeile, Δ-Chip, 44-px-Route-Button, kein horizontales Scrollen),
  **Tagesstreifen 06–24 Uhr** aus dem Puffer (grün/rot = unteres/oberes
  Preisdrittel, Stunden ohne Meldung bleiben leer), **Alltag/Werkstatt-Trennung**
  (Werkstatt: Prognose-Sparklines, Rohdaten aller Treibstoffe, Datenstatus mit
  Cache-Alter), Sticky-Status- und Steuerleiste sowie Sticky-Aktions-Chip beim
  Scrollen. Leer- und Fehlerzustände (kein Cache, leerer Puffer, 503,
  `CACHE_REBOOT_HINT`) bleiben erhalten.
- **`GET /api/v1/series?station=<uuid>&fuel=<fuel>`:** Tagesverlauf aus dem
  JSONL-Puffer, je Stunde die letzte **offene** Meldung für den gewählten
  Kraftstoff (Ortszeit, Zelle „24“ = Mitternachtsstunde), Stunden ohne Meldung
  als `null`, dazu `min`/`max`/`now`. Fehler wie bei den übrigen Endpunkten:
  unbekannte Station 404, leerer Puffer 503, ungültiges `fuel` 400 (kein
  stilles E10). Namensgleichheit mit dem NAS-Endpunkt ist gewollt — antwortet
  das NAS, kommt von dort die vollständige Serie.
- **Snapshot-TTL-Cache (5 s, `SNAPSHOT_TTL_S`):** `Context.snapshot()` hält den
  Puffer-Stand kurz und baut ihn unter einem Lock auf. Vorher lasen die vier
  Endpunkte eines GUI-Refreshs denselben Puffer viermal neu.
- **Microcopy §4a** ([docs/produkt/MICROCOPY.md](../produkt/MICROCOPY.md)): die festen
  Muster der neuen Oberfläche (Verdict-Sätze, Tagesstreifen-Caption,
  „<Kraftstoff> nicht geführt“, Sortierungs-Labels, Sticky-Chip, Ehrlichkeits-Zeile).

### Messwerte (lokaler Lauf, 18 Stationen, 216 Polls/Tag, 406 KiB Puffer)

| Größe | Wert |
|---|---|
| Snapshot-Read je GUI-Zyklus | **1** statt 4 (mit `series` zusammen 2 statt 4) |
| Puffer-Read | 7,5 ms |
| `/api/v1/series` | 4,7 ms, ~2,1 KiB Antwort |
| `/api/v1/health`, `/api/v1/decide` | 0,8 ms (warmer Cache; vorher 7–8 ms je Anfrage) |
| Template im Speicher | 59 KiB (vorher 32 KiB) |
| Neue Abhängigkeiten | keine (RP2 bleibt Standardbibliothek) |

### Geändert

- Version 0.33.0, `docs/betrieb/RP2.md` (Stand-Zeile, Fallback-API-Tabelle,
  Funktionsliste der GUI, Abschnitt zum Tagesstreifen, Changelog) und
  `docs/produkt/MICROCOPY.md` nachgezogen.
- Dienst-Neustart installiert das neue Template automatisch; die alte Datei
  wird weiterhin als `templates/index.html.old` gesichert
  (Marker `<!-- tankapp-fallback-gui v3.0 sha:… -->`). Der Proxy-Pfad bleibt
  unverändert: bei erreichbarem NAS wird weiterhin transparent weitergeleitet.

### Tests

- `tests/test_rp2_fallback.py` (9 neu): Stunden-Buckets inkl. „letzte Meldung
  der Stunde“, `null` für geschlossene Meldungen und fremde Kraftstoffe,
  `min`/`max`/`now`, Mitternachtszelle aus der Folgetags-Datei, `fuel`-Filter,
  404/503/400 des Endpunkts, TTL-Cache (zweiter `snapshot()`-Aufruf liest
  nicht neu, `force=True` schon) und „ein Puffer-Read für fünf Endpunkte“
  sowie ein Marker-Test, dass Mock-Leiste und Beispieldaten aus dem Template
  verschwunden sind.

## [0.32.0] – 2026-09-13

**Abnahme-Release: A12, A13 und C7 waren implementiert, aber unbelegt —
jetzt sind sie getestet, dokumentiert und geschlossen.** Dazu zwei echte
Funde aus der Abnahme: Stationen ohne einzige Rasterzelle waren unsichtbar
statt tot, und „verbraucht kein Kontingent“ war falsch (weiter gepollt wird).
Der Footer spricht jetzt Doku-Vokabular (F3-Rest), H3 steht auch im TODO als
erledigt.

### Hinzugefügt

- **A12 — Abnahme Station-Lebenszyklus:** vier Zustände (`active`/`dead`/
  `closed`/`no_fuel` je Station und Kraftstoff, Fenster = letzte
  `dead_after_days` Kalendertage Europe/Berlin), Ausschluss toter Stationen
  vor dem Coverage-Gate, Schwelle `TANKAPP_DEAD_AFTER_DAYS` (Default 7,
  0 = aus), Alarme `stations_dead`/`stations_lifecycle`, Artefakt-Felder
  (`dead_stations`, `lifecycle_counts`, `lifecycles` je Zeile) und
  Unterscheidung in Werkstatt- und System-Tab. Doku-Abschnitt
  [ANALYSE.md](../referenz/ANALYSE.md#lebenszyklus-der-stationen).
- **A13 — Abnahme Preis-Zwillinge:** `_detect_price_twins` mit denselben
  Schwellen wie der manuelle Vergleich (≥ 28 Tage mit je ≥ 12 gemeinsamen
  Punkten, ≥ 90 % Überlappung, ≥ 99 % innerhalb 0,1 ct/L), Warnung im
  Artefakt (`price_twins`/`price_twin_count`, `auto_apply: false`), Alarm
  `price_twins` und Paar-Tabelle im System-Tab.
  [ANALYSE.md](../referenz/ANALYSE.md#preis-zwillinge).
- **C7 — Abnahme Hilfe/Glossar:** „Was heißt das?“-Tab mit 10 Begriffen
  (δ̂, MASE, PICP, Brier, ε, Regret, q-Wert, AV-Score, Lebenszyklus,
  Preis-Zwillinge), i-Tooltips (`InfoTooltip`) in Werkstatt und System,
  jeder Eintrag mit gültigem `docs/referenz/ANALYSE.md`-Anker — die Abschnitte
  MASE/PICP/Brier/ε/Regret/Lebenszyklus/Zwillinge sind neu in der Doku,
  q-Wert/AV-Score verweisen auf die bestehenden.
- **F3 (Rest) — Footer ans Regelwerk:** „Abfrage gedrosselt“ → „Abfrage
  höchstens alle 5 Minuten“ (konkret statt Jargon),
  „Beobachtungsfenster“ → „Polling-Fenster“ (Doku-Vokabular, Konzept §7).
  Die deutsche Kurzzeile („Keine Demo-Preise. …“) bleibt — eine pro
  Auftritt, kein Englisch, keine Behauptung ([MICROCOPY.md](../produkt/MICROCOPY.md) §6).

### Behoben

- **A12 — unsichtbar statt tot:** Stationen ohne einzige Rasterzelle
  (nie ein Preis im Fenster) fielen aus `pivot_table` und damit aus der
  Lebenszyklus-Schleife — kein Ranking-Ausschluss im Artefakt, kein Alarm,
  kein Tausch. Die Schleife läuft jetzt über Matrix-Spalten plus
  df-Rest (`engine/selection.py`), das `mat.drop` war bereits
  abgesichert. Reine Sichtbarkeits-Korrektur: Wer nie lieferte, stand
  auch vorher in keinem Ranking.
- **A12 — falsche Kontingent-Behauptung:** „verbraucht kein Kontingent
  mehr“ stand im Alarm, im Glossar und an zwei GUI-Stellen — der Collector
  pollt aber jede UUID im `batch`, tote Stationen kosten weiter (höchstens
  ein Zehntel Request je Poll, `prices.php`-Batch zu 10). Alle Stellen
  sagen jetzt die Wahrheit: Vergleichsplatz weg, Polling-Set stabil bis
  zum bestätigten Tausch. Die Entscheidung (keine Selbst-Tot-Schleife,
  Pfad = Alarm → [Tausch-Anleitung](../betrieb/STATIONEN-TAUSCH.md)) steht in
  [LUECKEN.md](../planung/LUECKEN.md) begründet.

### Dokumentation

- [ANALYSE.md](../referenz/ANALYSE.md): neue Abschnitte „Lebenszyklus der
  Stationen“, „Preis-Zwillinge“, „MASE (Fehler gegen die Naive)“,
  „PICP (Band-Trefferquote)“ und „Empfehlungs-Bilanz (Brier, Epsilon,
  Regret)“ mit Brier/ε/Regret-Unterabschnitten; Glossar-Wortlaut
  wortgleich in der Doku.
- [LUECKEN.md](../planung/LUECKEN.md): 0.32.0-Abschnitt; Polling-Set-Entscheidung
  als begründet-offen eingetragen.
- [TODO.md](../planung/TODO.md): A12/A13/C7/F3 erledigt (0.32.0), H3 als 0.31.0
  nachgetragen (Code, Tests und CHANGELOG waren da, das TODO lag).

### Tests

- `tests/test_lifecycle_twins.py` (16 Fälle): vier Zustände, Fenster-Regel,
  Abschaltung (0/`None`), Env-Schalter, Ausschluss aus dem Ranking
  (frischtot + nie geliefert), geschlossen/sortenlos unterscheidbar,
  Totals, Zwillinge positiv/negativ/kurz/einzeln/im Artefakt, drei
  Alarm-Codes plus Schweigen ohne Befund und Fuel-Datei-Fallback.
- `tests/test_glossary.py` (3 Fälle): Pflichtbegriffe, Anker-Existenz je
  Eintrag (derselbe Slugger wie der Doku-Link-Test), de-Wortlaut in der Doku.
- `web/src/glossary.test.ts` (8 Fälle): Tabellen-Invarianten,
  `glossaryById`, Lebenszyklus-Helfer, kein Kontingent-Versprechen.

## [0.31.0] – 2026-09-13

**Die Prognose hat jetzt zwei Modellkerne, und die Unsicherheit rechnet
zusammen statt getrennt.** Dazu: die Karte lädt wieder (CSP), die
Qualitäts-Gates sind automatisiert, die Schwellen pendeln nicht mehr und die
Fenster-Reihenfolge lernt aus deinen Tankzeiten.

### Hinzugefügt

- **A10 — Zweitmodell und inverse-MASE-Ensemble (Konzept §3.2 M3):**
  `engine/models.py` fittet neben der harmonischen Tagesform ein
  **Zweitmodell `profile_ar2`** — das Tagesprofil je 5-Minuten-Slot als
  Median über das Trainingsfenster, also ein anderer Modellkern und kein
  zweiter Sinus-Fit. Beide Punktprognosen werden mit Gewichten ∝ 1/MASE
  gemischt; MAE, MASE, Bewertungsfenster und Stichprobengröße stehen im
  Artefakt (`ensemble`) und werden je Prognose veröffentlicht. Schalter:
  `TANKAPP_MODEL_KIND=harmonic_ar2|profile_ar2|ensemble` (Default
  `ensemble`). Messung (Demo-Daten, 6 Stationen, 72-h-Holdout): MAE
  **2,53 → 1,93 ct/L** (−24 %), in 6/6 Stationen besser als der Hauptpfad.
- **A11 — gemeinsame Bootstrap-Ziehung (Konzept §4.2):** alle Stationen
  eines Laufs ziehen ihre Tagesblöcke aus denselben Zufallszahlen je
  (Horizont, Tagesposition), jede bildet sie über ihre eigene
  Blockverteilung ab — der Marktgleichlauf bleibt in `p_lohnt` statt
  herauszufallen. Ausgewiesen als `draws_24h.shared` / `draws_7d.shared`;
  `TANKAPP_SHARED_DRAWS=0` stellt das alte Verhalten für Gegenmessungen her.
- **A9 — persönliche Fensterreihenfolge (Konzept §5.5):** ab **8 Belegen**
  gewichtet die App die F3-Fenster mit deinem Tankzeit-Profil w(h);
  günstige Fenster zu Stunden, die du nie tankst, stehen weiter hinten.
  Darunter bleibt die preisliche Reihenfolge — und die Tagesansicht sagt,
  woran es liegt: „Noch nach Preis sortiert (5 Belege von 8) — es fehlen 3“.
- **H3 — Hysterese für die M7-Schwellen:** der Regler schlägt eine
  Anpassung nur vor, wenn sie über dem Rauschband liegt
  (`app/thresholds.py`: 2,0-σ-Band, Mindest-Abstand 0,02 bei
  Wahrscheinlichkeiten bzw. 0,05 €); die Werkstatt zeigt Band und
  Begründung — auch die, warum **nicht** nachgezogen wird.
- **D4 — Qualitäts-Gates automatisiert:** `ops/quality/gates.py` prüft
  Bundle-Größe (200 kB gzip), Lighthouse-Kategorien ≥ 0,7 und eine
  Lastprobe (25 RPS, p95 < 2 s, Fehlerquote < 5 %); Bericht als
  `ops/quality/gates_report.json`. Ergebnis: alle Gates grün, das
  B7-Restthema (Bundle-Aufteilung) ist damit **nicht** nötig.

### Geändert

- **Karte lädt wieder:** `Content-Security-Policy` lässt die OSM-Kacheln
  zu (`img-src … https://*.tile.openstreetmap.org`, `connect-src` für
  Tile- und Nominatim-Anfragen) und der Tile-Abruf sendet `Referer` sowie
  einen identifizierbaren `User-Agent` — ohne diese Kennung blockt die OSM
  Tile Usage Policy mit HTTP 403 („Access blocked“).
- Version 0.31.0, ToDo-Stand aktualisiert (A9/A10/A11 erledigt).
- **D4-Folge (CI):** das Lighthouse-Gate startet den Demo-Stack jetzt selbst
  (eigener Schritt mit Bereitschaftsschleife auf `/api/v1/health`) und
  Chrome läuft mit `--no-sandbox`. Vorher startete Lighthouse-CI den Server
  und wartete auf „bereit auf“ — auf dem CI-Läufer dauerte der Demo-Aufbau
  länger als diese Wartezeit, der Lauf brach **ohne Bericht** ab: ein rotes
  Gate ohne Befund. Begründung in [QUALITAET.md](../entwicklung/QUALITAET.md).

### Dokumentation

- [ANALYSE.md](../referenz/ANALYSE.md): P-Seite mit gemeinsamer Ziehung und
  Messwerten, neuer Abschnitt „Ensemble aus zwei Modellkernen (A10)“.
- [LUECKEN.md](../planung/LUECKEN.md): Punkt „gemeinsame Bootstrap-Ziehung“
  geschlossen; neu und begründet offen: Ensemble-Gewichte aus dem
  Rolling-Origin-Backtest statt aus dem Validierungsfenster.

## [0.30.0] – 2026-09-13

**Die Karte lädt wieder und beginnt am Anker.** Die OSM-Kacheln wurden von
der Content-Security-Policy blockiert (leere Karte, nur Pins), und die
0-€-Markierung war als Spritpreis missverständlich.

### Hinzugefügt

- **Anker-Pin auf der Karte:** `/api/v1/stations` liefert das neue, stadtweise
  gefilterte Feld `anchors` (`app/data.py::anchors_by_city`, Koordinate aus
  `anchor` bzw. `lat`/`lon` des Polling-Sets). Die Kartenansicht zeichnet den
  Anker als eigenen Pin (Haus-Symbol, „Anker“), das Luftlinien-Radar
  zentriert auf ihn und seine Ringe zeigen km ab Anker; Tipp/Klick öffnet eine
  Erklärung, was am Anker beginnt (Stationsentfernungen, Extrafahrt Hin &
  Rück). Die Stations-Records tragen die Koordinate weiterhin nicht.
- **Erklärtext unter der Karte:** die €-Pins nennen die Netto-Ersparnis
  gegenüber der Vergleichsstation; deren Pin heißt jetzt „Vergleich“ (0 €
  Unterschied, nicht 0 € Spritpreis), und der Text erklärt Anker sowie die
  Fahrtcharaktere „Auf dem Weg“ und „Extrafahrt“. Das Radar beschriftet sein
  Zentrum und was die Ringe messen.

### Geändert

- **CSP gibt die OSM-Kacheln frei:** `img-src` in `app/server.py` erlaubt
  zusätzlich `https://*.tile.openstreetmap.org`; vorher blockierte der Browser
  jede Kachel (`a/b/c.tile.openstreetmap.org`) und die Karte blieb leer.
- **Detailkarte der Vergleichsstation:** aus „0,00 € (Vergleich)“ wird
  „0,00 € Unterschied“ — die Rolle steht daneben.

### Tests

- `tests/test_app.py`: `anchors`-Feld stadtweise gefiltert, Anker auch im
  discover-Format (`lat`/`lon`), ungültiger Anker erscheint nicht; CSP-Header
  enthält den OSM-Kachel-Host; Stations-Records bleiben ankerfrei.
- `web/src/components/StationMap.test.tsx`: Anker-Legende/-Erklärung,
  Vergleichs-Pin ohne 0-€-Preis, keine Koordinaten im Nutzertext;
  `StationMap.tsx` in die Microcopy-/Format-Ratchets aufgenommen.

## [0.29.0] – 2026-09-13

**Batch 6 (Bedienung) und Batch 7 (Kanten) in einem PR.** Keine neuen
Fachzahlen, keine neue Fläche: die Oberfläche wird am Handy bedienbar (C5/C8),
und zwei Randfälle bekommen eine dokumentierte Entscheidung statt einer
offenen Frage (G4 Cache, H5 Zeitumstellung).

### Hinzugefügt

- **C8 — Install-/„Zum Homescreen“-Hinweis:** `components/InstallHint.tsx` +
  `install.ts`. Wo der Browser es anbietet, erscheint ein echter
  Installationsknopf (`beforeinstallprompt`, `appinstalled`); auf iOS-Safari,
  das kein solches Ereignis kennt, der Handgriff „Teilen → Zum Home-Bildschirm“.
  „Nicht jetzt“ schweigt 30 Tage (localStorage), in der installierten App und
  ohne Installationsweg erscheint nichts. Das Manifest erlaubt jetzt beide
  Ausrichtungen (`orientation: "any"`).
- **C8 — Querformat am Handy:** eigener Media-Block
  (`orientation: landscape and (max-height: 620px)`): Einleitung und Tagline
  entfallen, Kopfzeile und Abschnittsabstände werden flacher, die Tageskurve
  steht quer als zwei Neuner-Reihen über die volle Breite. Die Haken
  (`app-header`, `app-tagline`, `app-main`, `daily-flow`, `daily-intro`,
  `daystrip-cells`, `daily-action-chip`) sitzen im Markup.
- **C5 — Kontrast AA:** `slate-500`/`slate-600` sind angehoben
  (dunkel `#8598b0`/`#8295ad`, hell `#55677c`) — dieselben Klassen, dieselbe
  Rollenskala, nur lesbar auf den tatsächlichen Flächen. `web/src/a11y.test.ts`
  rechnet die Kontraste gegen Seite, Karte und Rand nach.
- **C5 — Touch-Ziele ≥ 44 px:** eigene Regel nur bei grober Zeigerart
  (`pointer: coarse`), damit die Maus-Ansicht kompakt bleibt; Karten-Zoomknöpfe
  und Pins ziehen unsichtbar auf 44 px nach.
- **C5 — Beleg ohne Maus:** die Schnellerfassung ist ein `<form>` (Enter bucht,
  der Knopf bleibt sichtbar), das „Anpassen“-Panel setzt den Fokus ins
  Literfeld, Escape schließt es und gibt den Fokus an den Auslöser zurück; die
  Radar-Pins sind per Tab/Enter/Space erreichbar (`role="button"`, `tabIndex`,
  Trefferfläche) wie die Leaflet-Marker (`keyboard: true`, `title`/`alt`).
- **H5 — Zeitumstellung im Backtest ausgewiesen:** `engine/data.py` kennt die
  Wanduhr-Länge eines lokalen Tages (`local_day_hours`, 23/24/25 h) und die
  betroffenen Tage (`dst_transition_days`). Jeder Fold trägt `dst_day` und
  `local_day_hours`, `report.json` den Block `dst` (Tage, Stunden, betroffene
  und bewertete Folds, fehlende Vortages-Anker `anchors_missing_nat`,
  `anchors_outside_series`, `mase_none_reasons`), `report.md` den Abschnitt
  „Zeitumstellung (DST)“. Ausgeschlossen oder auf 24 h gerechnet wird nichts —
  die Tage bleiben vergleichbar und sind nur gekennzeichnet.
- **H5 — sichtbar in der Werkstatt:** `dstLabel()` in `web/src/data.ts` und die
  Zeile über der Metrik-Kachel in der Werkstatt nennen die 23/25-h-Tage, die
  Zahl der Anker ohne Wanduhr-Zeitpunkt und die Politik („bleiben im Backtest
  und sind je Tag gekennzeichnet“).

### Geändert

- **H5 — kein stilles `None`:** `seasonal_scale_detail()` liefert Skala,
  Stichprobengröße, fehlende Anker (`NaT`, außerhalb der Reihe) und einen
  Grund (`no_reference_points`, `constant_series`); die Metriken ergänzen
  `mase_none_reason` (`no_scored_points`, `naive_scale_undefined`). Bleibt
  MASE undefinierbar, steht der Grund im selben Feld.
- **G4 — der Prognose-Cache bleibt bewusst flüchtig:** keine Spiegelung auf die
  SD-Karte (jeder Abruf alle 5 Minuten würde schreiben, der Puffer füllt sich
  nach einem Neustart von selbst). Stattdessen sagt der Start
  (`boot_state_note()`) den Zustand in `cache.log`/`systemctl status`, und die
  Fallback-GUI erklärt ihn an drei Stellen (`CACHE_REBOOT_HINT`: F1-Erklärung,
  Prognose-Raster, API-Fehlermeldung).
- **C8 — Pull-to-Refresh weicht nur der Geste:** `ptr.ts`/`usePtrOff.ts`
  sperren das Overscrollen an der Wurzel nur zwischen `pointerdown` und
  `pointerup`; Slider und Karte sind zusätzlich als `.no-ptr` markiert, die
  Leaflet-Fläche scrollt nie die Seite mit.
- **Dokumentation:** [docs/referenz/ENGINE.md](../referenz/ENGINE.md) beschreibt die
  DST-Ausweisung und die Gründe für `mase: null`;
  [docs/betrieb/RP2.md](../betrieb/RP2.md) und [docs/betrieb/SPEICHER.md](../betrieb/SPEICHER.md) halten
  die G4-Entscheidung fest (CACHE_DIR-Zeile, Reboot-Zeile, eigener Absatz).

### Tests

- `web/src/a11y.test.ts` (17 Fälle): Kontrast AA der gedämpften Töne auf allen
  Flächen, 44-px-Regel, Tastatur-Haken der Karte, `ptr-off`-Sperre,
  Querformat-Block samt Markup-Haken, Manifest-Ausrichtung und die
  Installations-Entscheidung (inkl. iOS-Erkennung und Snooze).
- `tests/test_data.py` (`local_day_hours`, `dst_transition_days`),
  `tests/test_models.py` (`seasonal_scale_detail`),
  `tests/test_backtest.py` (DST-Block, `dst_day`, Anker-Zählung),
  `tests/test_rp2_cache.py`/`test_rp2_fallback.py` (G4-Sätze),
  `web/src/data.test.ts` (`dstLabel`).

## [0.28.0] – 2026-09-13

### Hinzugefügt

- **C3 — Karten-/Umgebungsansicht für F2 („Hier oder woanders?“):** Interaktive
  OpenStreetMap-Kartenansicht (`StationMap`) mit Server-Netto-€-Pins (`verdict`,
  `detour_km_est`) in F2 („Hier oder woanders?“). Pins zeigen die vom Server
  berechnete Netto-Ersparnis/Nachteil sowie die Vergleichsstation.
- **Ehrlicher Offline/Luftlinien-Radar-Fallback:** Bei fehlendem Netz, Tile-Ladefehlern
  oder per Umschalter schaltet die Ansicht nahtlos auf ein leichtgewichtiges
  Luftlinien-Radar um, ohne Anfragen zu blockieren oder Client-seitig Haversine-€
  zu errechnen.

## [0.27.0] – 2026-09-13

### Hinzugefügt

- **F4 — klare Intent-Leiste:** Die empfohlene Handlung ist der einzige
  Primärbutton. Neutrale Aktionen bleiben sekundär; „Ich warte“ bzw. „Jetzt
  tanken“ werden bei einem Widerspruch bewusst zurückgenommen und erklären
  den Widerspruch im Tooltip. Die Intent-API und Entscheidungslogik bleiben
  unverändert.
- **C8 (Teil) — Sticky-Aktions-Chip:** „Jetzt tanken“, „Warten bis …“ oder die
  empfohlene Navigation bleibt im Alltag beim Scrollen erreichbar. Ohne
  belastbare Empfehlung erscheint kein Chip. Install-Prompt, Landscape und
  Pull-to-Refresh bleiben ausdrücklich außerhalb dieses Batches.

## [0.26.1] – 2026-09-13

**B11 abgeschlossen** — strenger Kaltlauf-Beleg auf der Zielhardware
(Stand **0.25.1**, vor Batch 4). TODO aufgeräumt (offen oben, erledigt
in der Mitte, Rest unten); A8 (Markenrabatte ohne Daten) gestrichen.

### Gemessen

Kaltlauf 13.09.2026 17:36:21–17:39:16 local (`ops/nas/b11-cold-run.sh`,
25 Stichproben à 5 s). Cache vorher gelöscht und verifiziert. Job-Log:
„Backtest: 0 aus Tages-Cache, 19 neu gerechnet“. 20 Stationen, e10,
Endzustand `partial (some_models_unavailable)`, Dauer **2,6 min**.

| Größe | Wert | Folge |
|---|---|---|
| Python-Prozesse | max **2** gezählt (`cmdline` `python*`) | Gegenprobe CPUS **381 %** ≈ 4 Worker; Forkserver-Kinder (`/usr/local/bin/python…`) fielen durch. Sammler zählt seitdem cmdline **und** `/proc/pid/comm`. Seit 0.26.0 ist die Startmethode `fork`, Forkserver entfällt. |
| Container-Speicher | max **1031 MiB (1,0 GiB)**, MEM % 6,6 | Peak am Ende von Phase B; Leerlauf ~110 MiB. 4 × ~150 MB passen |
| Host verfügbar | min **4212 MiB (4,1 GiB)**, Swap 0 | Weit über der Marke ~500 MiB |
| CPUS | max **381 %** (Phase B 248–381 %) | Pool mit ~4 Workern |
| `/dev/shm` | max **1 MiB** / 256 MiB | `shm_size: 256m` bleibt |

Damit ist der Ressourcen-Abgleich erledigt und die Kaltstart-Zahl für
B15/B16 da: 10,3 min (12.09.) → **2,6 min** kalt / 1,4–1,7 min warm.
Die **Nachher-Dauer von 0.26.0** (ein Pool, `fork`, Cache-Schema 2) bleibt
eine eigene Messung nach dem Deploy — sie hält B11 nicht offen.

### Betrieb

- Sammler `ops/nas/measure-phase-b.sh`: Python-Prozesse über `cmdline` **und**
  `/proc/pid/comm`.
- [docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#ressourcen-während-phase-b-messen-b11):
  B11 mit den fünf Zahlen; Kaltlauf nach B15/B16 **~2,6 min**.

## [0.26.0] – 2026-09-13

**Batch 4 des Laufzeit-Bündels — Feinschliff ohne Änderung der fachlichen
Modellzahlen.** B19 räumt den Prozess-Pool auf, B20 entfernt tote Arbeit und
macht den Fortschritt wahrheitsgetreu, B23 begrenzt die automatische
Worker-Zahl auf die CPUs, die der Container wirklich nutzen darf. Die bereits
gemessenen B11-Ressourcenwerte sind in der Betriebsanleitung eingeordnet.

### Geändert

- **B19 — ein Pool je Kraftstoff statt zwei** (`app/model_jobs.py::ModelTaskPool`,
  `app/refresh.py`): Fit/24 h (Phase A) und 72 h/168 h/Backtest (Phase B)
  laufen in denselben Worker-Prozessen. Der eigenständige Job-Prozess ist
  single-threaded; auf POSIX wird deshalb explizit `fork` gewählt statt des
  Python-3.14-Defaults `forkserver` (Fallback `spawn`, wenn `fork` nicht
  verfügbar ist). Fällt die Pool-Infrastruktur aus, werden nur noch offene
  Aufgaben seriell nachgerechnet; bereits gemeldete Ergebnisse und ihre
  Fortschrittszeilen bleiben erhalten.
- **B19 — schlanke Worker-Eingabe:** Von neun Rasterspalten gehen nur die sechs
  tatsächlich von Fit und Backtest gelesenen Spalten in die `initargs`
  (`price`, Beobachtungs-/Antwortmasken, Status-Herkunft, Quelle,
  Beobachtungszeit). Der B17-Fingerabdruck ist auf genau dieselben fachlichen
  Eingaben normalisiert. Cache-Schema **2** verwirft Schema-1-Dateien beim
  ersten Lauf einmalig; danach bleibt die Tages-Cache-Semantik unverändert.
- **B20/2 — keine Prognose ohne Testwahrheit:** Leere +3-d/+7-d-Fenster werden
  vor `predict()` als `no_common_observations` gezählt. Im gemessenen
  Produktionsmuster entfallen damit 8 von 63 Mehrtage-Aufrufen je Station
  (13 %), ohne eine Kennzahl zu ändern.
- **B20/4 — nur Publikationsfelder über die Prozessgrenze:** `_records` baut
  direkt `timestamp` + fünf Quantile, ohne Vollkopie, `index.map(lambda …)`
  und interne Diagnosefelder. Wide-Aufgaben schicken außerdem ihr nur lokal
  benötigtes Modellartefakt nicht mehr zum Parent zurück.
- **B20/5+7 — Fertigstellung heißt Fertigstellung:** Parallel ruft
  `as_completed` den Callback in echter Abschlussreihenfolge auf; die
  Ergebnisliste bleibt für eine deterministische Publikation in
  Einreichreihenfolge. Seriell folgt `on_done` unmittelbar auf jede Aufgabe
  statt erst nach der gesamten Phase — kein 22-Minuten-Fenster ohne
  Lebenszeichen mehr.
- **B20/6 — monotoner Fortschritt:** `gapfill` hat eine benannte Phase und ein
  Gewicht; der lange Fit-Block belegt jetzt 35–95 % statt 85–95 %. Eine
  monotone Untergrenze verhindert Rücksprünge bei optionalen Phasen und
  mehreren Kraftstoffen, `completed` übernimmt dabei den globalen
  Aufgabenzähler. Abschlusszustände enden bei 100 %.
- **B23 — Worker nach Prozesssicht und Container-Quota:** Automatik nutzt
  `os.process_cpu_count()` ab Python 3.13, auf 3.11/3.12 die CPU-Affinität,
  und zusätzlich cgroup v2 `cpu.max` bzw. v1
  `cpu.cfs_{quota,period}_us`. Docker `--cpus`/`NanoCpus` ist darin bereits
  abgebildet. Beispieltest: acht Host-Kerne, aber Affinität oder Quota für zwei
  CPUs ergeben zwei Worker. Ein positiver, expliziter
  `TANKAPP_MODEL_WORKERS`-Wert bleibt eine bewusste Betreiber-Vorgabe.
- **Doku-Integrität:** Der Merge vor diesem Batch hatte `docs/planung/TODO.md` mitten in der
  0.25.1-Zeile abgeschnitten (einschließlich Reihenfolge-Abschnitt); der
  verlorene, unveränderte Historienteil ist wiederhergestellt. Damit zeigt der
  bestehende Link aus `docs/planung/LUECKEN.md` wieder auf einen vorhandenen Anker.

### Gemessen

- **Sandkasten, 20 synthetische Stationen × 35 Tage:** Worker-Frame
  31,24 → **17,69 MiB** (−43 %), Pickle der `initargs` 10,50 → **7,32 MiB**
  (−30 %, 89 → 35 ms). Eine 168-h-Punktliste trägt 6 statt 11 Felder:
  Pickle 283,6 → **175,3 KiB** (−38 %), Serialisierung 7,9 → 6,7 ms. Das ist
  eine Struktur-/Transfermessung, keine übertragbare NAS-Laufzeit.
- **NAS vorher (13.09.2026, Stand bis 0.25.1):** warme Läufe mit komplettem
  Tages-Cache **1,4–1,7 min**, Phase B rund 50 s. Der erste B11-Messlauf mit
  9 Cache-Treffern/10 Neuberechnungen dauerte **2,1 min**; Peak 1,0 GiB
  Container, Host mindestens 4,1 GiB verfügbar, `/dev/shm` 1 MiB von
  256 MiB, CPU max. 370 %. Damit bleiben vier Worker und `shm_size: 256m`.
- **NAS nach 0.26.0 steht noch aus.** Die Batch-Regel verlangt die Dauer aus
  der Job-Log-Zeile `beendet: … Dauer …`; sie kann erst nach dem Deploy
  ergänzt werden. Durch Cache-Schema 2 ist der erste Lauf automatisch ein
  strenger Kaltlauf (0 Treffer erwartet). `ops/nas/b11-cold-run.sh` sammelt
  Laufzeit, Prozesszahl und Ressourcen in einem Report; bis dieser Beleg
  vorliegt, wird weder „~28 s“ noch ein neuer Speicher-Peak als Messwert
  behauptet.

### Tests

- Prozess-/Seriell-Fingerprints bleiben gleich; ein Fake-Pool beweist eine
  Instanz für zwei Aufgabenwellen, schlanke `initargs`, explizite Startmethode,
  echte Callback-Reihenfolge bei stabiler Ergebnisreihenfolge und genau einen
  Shutdown.
- Regressionen für sofortigen seriellen Callback, Affinität + cgroup-v1/v2-
  Quota, reine Publikationsspalten/kein Wide-Modell, leere Mehrtage-Fenster,
  Cache-Fingerabdruck und die monotone 15→25→30→35…95→99→100-Abbildung.
## [0.25.1] – 2026-09-13

**Begleitpunkte des Laufzeit-Bündels — ausdrücklich ohne Batch 4**
(B19/B20-Rest/B23 bleiben liegen). Auslöser war ein Job-Log vom 13.09.2026 mit
„1 Fehler“ und der Endzeile `77/80`: beides war nicht zuordnenbar, weil die
Ursache nur auf Container-stdout stand und der Zähler Aufgaben mitzählte, die
gar nicht mehr eingereicht werden.

### Behoben

- **Fehlerursache im Job-Log** (`app/refresh.py`, `app/progress.py::note`):
  Fällt der Fit einer Station aus (`insufficient_or_invalid_training_data`),
  fehlt ihre Historie (`missing_history`) oder scheitert ein Horizont/Backtest
  (`horizon_or_backtest_failed`), steht der Grund jetzt mit Stationsname und
  Engine-Text in `runtime/jobs/models.log` — z. B. „nur 12 nutzbare Tage mit
  344 offenen 5-Minuten-Preisen in 42 Tagen; mindestens 28 Tage mit 672
  Punkten erforderlich“. Bisher stand die Zeile nur in `docker logs`, zwischen
  hunderten anderen. Neu dafür: `note(…, sticky=False)` — eine Log-Zeile, die
  **nicht** als Status an jedem folgenden Schritt kleben bleibt. Erst mit der
  Zahl im Log ist entscheidbar, ob die Station je fitbar wird oder dauerhaft
  tot ist (A12).
- **Ehrlicher Fortschrittszähler** (`app/progress.py::retotal`): Die
  Gesamtzahl ist vorab als `Stationen × Kraftstoffe × 4 Aufgaben` geschätzt
  (heute 80). Fällt eine Station in Phase A aus, entfallen ihre drei
  Folgeaufgaben (+3 d, +7 d, Backtest) — die Zahl wird nachgezogen
  (Log-Zeilen „1 Station ohne Modell — 3 Folgetasks entfallen“ und
  „Gesamtzahl auf 77 Schritte korrigiert“), statt mit „77/80“ zu enden. Der
  Balken springt dabei nicht zurück (nie weniger als schon erreicht), und bei
  mehreren Kraftstoffen zählt er über alle hinweg — vorher begann jeder
  Kraftstoff wieder bei 0.

### Betrieb

- **B11-Messprotokoll auf den Kaltlauf umgestellt**
  ([docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#ressourcen-während-phase-b-messen-b11)):
  Der Tages-Cache des Backtests (B17) gilt für den ganzen lokalen Tag — sein
  Fingerabdruck enthält `end_local`, den letzten vollständigen Tag. Weil
  `models` nach B18 nur 1×/Tag läuft, ist **jeder Planlauf ein Kaltlauf**
  (~9 min Phase B, zugleich der Speicher-Worst-Case); warm (~40 s) sind nur
  zusätzliche Läufe am selben Tag, etwa nach einem Container-Recreate. Gemessen
  wird deshalb im Kaltlauf; kalt erzwingen geht per `TANKAPP_BACKTEST_CACHE=0`
  oder durch Löschen von `runtime/engine/backtest-cache/`.
- **Sammler statt Hand-Tippen**: `ops/nas/measure-phase-b.sh` schreibt alle 5 s
  eine Zeile (Speicher, `MEM %`, CPU, Python-Prozesse, Host verfügbar,
  `/dev/shm` — je mit der Phase aus dem Job-Log) und rechnet am Ende die
  Maxima/Minima zusammen. Die vier von Hand getippten Befehle treffen das
  40-s-Fenster eines Warm-Laufs nicht mehr.
- **Die Messung selbst steht weiterhin aus** — B11 bleibt offen, bis die fünf
  Zahlen in [TODO.md](../planung/TODO.md) eingetragen sind.

### Tests

- `tests/test_app_jobs.py`: nicht-klebende Notiz bleibt aus dem Status, aber
  steht im Log; `retotal` korrigiert die Gesamtzahl ohne Rücksprung; ein
  Refresh mit unfitbarer Station nennt den Grund im Job-Log und endet bei
  `5/5` statt `5/8`; ein harter Fit-Fehler (`engine.models.fit` wirft) landet
  mit seiner Meldung im Log.

## [0.25.0] – 2026-09-13

**Batch 0 des Laufzeit-Bündels** (docs/planung/TODO.md §B, „0 — ohne Code“): Ursachen
klären statt rechnen. Der Hauptbefund ist kein Laufzeit-Thema, aber ein
echter Fehler: „e10: **0 Stationen**“ im Modell-Lauf war weder ein
Eingabedaten-Problem noch ein stiller Fehler, sondern ein Coverage-Gate, das
gegen einen Nenner misst, den dieser Betrieb nie erreichen kann. „Meine
Stationen“ war damit dauerhaft leer.

### Behoben

- **B21 — die Selektion lieferte immer null Stationen**
  (`engine/selection.py::analyse_city_light`): Das Datenqualitäts-Gate
  (Konzept §2 Zeile 6, „Coverage ≥ 85 % je Station“) maß die Abdeckung gegen
  das **volle** 5-Minuten-Raster über die gesamte Datenreichweite. Zwei
  strukturelle Gründe machen 85 % dort unerreichbar — unabhängig davon, wie
  vollständig die Daten sind (Nachbau mit Produktions-Kadenz, 8 Stationen,
  40 Tage lückenlos, gemessen in dieser Version):
  1. **Nachtzellen.** Der Collector pollt 06–24 Uhr
     (`Config.poll_start`/`poll_end`); die übrigen 25 % des Rasters sind nie
     besetzt, und das 30-Minuten-ffill reicht nicht über die Lücke.
     Maximalwert bei lückenlosem 5-Minuten-Polling: **77,5 %**.
  2. **Archiv-/Bootstrap-Betrieb.** Das Tankerkönig-Archiv liefert
     Preis-*Ereignisse*, keine Rasterpunkte. Zusammen mit der dichten
     Live-Phase fällt der Median-Gap auf 5 min und damit das ffill auf
     30 min — ein Archiv-Ereignis deckt 30 von 216 Tageszellen ab. Gemessen
     **4,8 %** (30 Tage Archiv + 2 Tage Live) bzw. **1,3 %** (120 + 2 Tage).

  Beides zusammen heißt: `coverage >= 0.85` war für **jede** Station falsch,
  `mat.shape[1] < 4` griff, `top_global` blieb leer, `current.json` hatte kein
  Ranking, und das Job-Log sagte nur „e10: 0 Stationen“. Jetzt misst
  `scheduled_mask` die Abdeckung nur über die Zellen des Polling-Fensters
  (Fenster und Zeitzone kommen aus derselben `Config` wie der Rest des Laufs —
  `app/refresh.py` und `app/selection.py` reichen sie durch), und
  `coverage_gate` legt die Schwelle **relativ zum Bestwert der Stadt**
  (`min_coverage` × Referenz). Ausgeschlossen wird damit, wer deutlich
  seltener liefert als die Vergleichsstationen — genau die Datenqualität, die
  das Gate schützen soll — und nicht, wer eine andere Datenquelle hat.
  Gegenprobe im Test: Eine Station, die nach Tag 5 aufhört zu liefern, fällt
  weiter raus (`excluded: ["tot"]`), die anderen fünf bleiben im Ranking.
- **B21 — eine Stadt ohne Ranking verschwand kommentarlos**: Fand
  `analyse_city_light` keine einzige Zeile, kam `None` zurück und
  `compute_all` ließ die Stadt ganz fallen — derselbe blinde Fleck wie „0
  Stationen“, nur eine Ebene tiefer. Jetzt gibt es einen Diagnose-Eintrag mit
  Grund („n Station(en) ohne verwertbares δ̂ — zu wenig gleichzeitige Werte“),
  Reichweite und Punktzahl; `compute_all` führt ihn unter `diagnostics`.
- **B21 — NaN-Zeilen im Ranking**: Eine Station ohne einzigen verwertbaren
  Zeitpunkt (LOO braucht ≥ 4 Stationen mit Wert zur selben Zeit) hat kein
  δ̂ und wurde trotzdem als Zeile mit `delta_ct: NaN` publiziert. Solche
  Stationen fallen jetzt raus und stehen als `no_delta`/`no_delta_count` im
  Artefakt.
- **B11 — belegter Feedback-Store meldete „Ungültige Anfrageparameter“**
  (`app/feedback.py`, `app/data.py`, `app/server.py`): `locked_store` reichte
  nach 50 × 0,05 s den Rohtext der Sperre („Feedback-Store: in diesem
  Verzeichnis läuft bereits ein Prozess.“) als `ValueError` weiter,
  `record_fill` machte daraus den Fehlercode und die API daraus **400
  `invalid_query`** — klingt nach falscher Eingabe, war aber belegter
  Speicher auf der NAS-Platte. Jetzt: Wartezeit als benanntes Budget
  (`LOCK_ATTEMPTS` × `LOCK_RETRY_SECONDS` = 100 × 0,05 s = **5 s**, vorher
  2,5 s — B11: „bei NAS-HDD werden die File-Locks knapp“) und beim Aufgeben
  `ValueError("store_locked")` → **503** (wiederholbar) mit eigenem Text in
  der GUI: „Speicher ist gerade belegt — in ein paar Sekunden erneut
  versuchen.“ Gilt für alle drei Schreibpfade (`fills`, `fills/{id}`-Storno,
  Intent).

### Geändert

- **Ausweis des Coverage-Gates im Selektions-Artefakt**
  (`runtime/selection/{fuel}.json` je Stadt): `coverage_window`
  (z. B. `06-24`), `coverage_reference` (Bestwert der Stadt),
  `coverage_threshold` (wirksame Schwelle), `coverage_min`/`coverage_max` in
  Diagnose-Einträgen sowie `no_delta`/`no_delta_count`. Ohne diese Zahlen ist
  „warum ist Station X nicht dabei?“ nicht beantwortbar — der Grund für die
  B21-Suche.
- **Diagnose-Texte nennen Zahlen**: „nach Coverage-Gate (≥85 % vom
  Stadt-Bestwert 98 % im Fenster 06–24 Uhr) nur 2 Station(en) übrig — LOO
  braucht ≥4“ statt „nach Coverage ≥85% nur 2 Station(en) übrig“.
- `docs/referenz/ANALYSE.md`: Coverage-Gate (Zeile 6 der Selektions-Tabelle) mit der
  neuen Definition und dem Unterschied zur Offline-Pipeline
  `analysis/station_selection.py` (dort bleibt das absolute Gate mit
  `--min-coverage`, weil dort ein Operator auf die Fehlermeldung reagieren
  kann).
- `docs/betrieb/BETRIEB.md`: Messprotokoll „Ressourcen während Phase B messen (B11)“
  — die ausstehende NAS-Messung als Copy-Paste-Block statt als Erinnerungsnotiz.

### Gemessen

Nachbau der Produktions-Kadenz im Sandkasten (8 Stationen, 5-Minuten-Raster
06–24 Uhr, `SelectionConfig`-Defaults, B = 200):

| Datenstand | Coverage gegen Vollraster | Ranking vorher | Ranking nachher |
|---|---|---|---|
| 40 Tage lückenlos live | 77,5 % | 0 Stationen | 8 Stationen |
| 30 Tage Archiv + 2 Tage live | 4,8 % | 0 Stationen | 8 Stationen |
| 120 Tage Archiv + 2 Tage live | 1,3 % | 0 Stationen | 8 Stationen |
| 20 Tage live, eine Station ab Tag 5 tot | 77,5 % / 19 % | 0 Stationen | 5 Stationen, `excluded: ["tot"]` |

**Bitgleichheit, wo das Gate nicht bindet** (42 Tage dichte Stundenwerte,
24 h — Coverage alt wie neu 100 %): dieselben Stationen, dieselbe
Reihenfolge, alle Stationsfelder (`delta_ct`, `delta_ew_ct`, `ci_lo`, `ci_hi`,
`score`, `coverage`) unverändert; geprüft gegen die Implementierung vor dieser
Änderung und als Invarianz-Test hinterlegt (Fenster 06–24 gegen 00–24).
Wo das Gate bisher alles ausgeschlossen hat, gibt es keine „alten“ Zahlen, die
sich verschieben könnten — das Ranking erscheint dort zum ersten Mal.

**Beleg von der Zielhardware (Job-Log 13.09.2026, Stand 0.24.1 — dieser Fix
war dort noch nicht deployed):** drei Läufe, in jedem dauert die Phase
„Selektion (δ̂)“ **0,13–0,15 s** (07:52:38.343→.491, 10:15:44.663→.793,
10:50:14.125→.257). Ein δ̂-Ranking für 20 Stationen mit B = 2000 rechnet nicht
in einer Zehntelsekunde — das ist der Bail-out des Gates, und der Nachbau am
denselben Datenstand (20 Stationen, 2 Städte, 25 051 Archiv-Ereignisse,
10 748 Live-Zeilen) liefert mit dem Stand vor diesem Fix **0 Stationen in
0,05 s** samt Grund „nach Coverage ≥85% nur 0 Station(en) übrig“.

**Was der Fix kostet:** dieselbe Selektion mit echtem Ranking (20 Stationen,
2 Städte, B = 2000) dauert **1,5 s** statt 0,05 s — gemessen am NAS-Datenstand.
Gegen die 1,4–1,7 min Laufzeit des Modell-Laufs ist das vernachlässigbar, aber
es ist nicht null, und es steht hier, weil dies ein Laufzeit-Bündel ist.

> **Batch 0 hat planmäßig keine Laufzeitwirkung** („keine, aber
> Entscheidungsgrundlage“) — die einzige messbare Folge ist die eine
> tatsächlich gerechnete Selektion (+1,5 s). Aus demselben Job-Log lässt sich
> aber die bisher ausstehende Gegenmessung für **B15/B16 (0.20.0)** und
> **B17 (0.22.0)** ablesen: **1,4–1,7 min** je Lauf (07:52: 1,7 min,
> 10:15: 1,5 min, 10:50: 1,4 min) statt 10,3 min am 12.09.2026 — Backtest
> komplett aus dem Tages-Cache („19 aus Tages-Cache, 0 neu gerechnet“),
> Phase B nur noch ~50 s. Ein Kaltstart des Caches (erster Lauf des Tages)
> ist in diesem Log nicht enthalten. Nachgetragen in docs/planung/TODO.md, Batch 1 und 3.
>
> **Weiter offen: B11 auf der Zielhardware** — `docker top tankapp-web-app-1`
> und `docker stats --no-stream` **während Phase B** (nicht im Leerlauf),
> Protokoll in
> [docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#ressourcen-während-phase-b-messen-b11).
> Erwartet wird keine Beschleunigung, sondern der Beleg, ob 4 Worker ×
> pandas in `shm_size: 256m` und 4,2 Gi verfügbarem Host-Speicher passen.

### Tests

- `tests/test_selection.py` (6 neu): lückenloses 06–24-Polling ergibt ein
  Ranking und nennt `coverage_reference`/`coverage_window`/`coverage_threshold`;
  Archiv-Präfix + Live bleibt rankbar (mit Beleg, dass ein absolutes Gate
  ausgeschlossen hätte); tote Station wird weiterhin ausgeschlossen; Stadt
  ohne Überlappung liefert Diagnose statt `None` (`compute_all` →
  `diagnostics`, `top_global` leer); Fenster ändert keine Zahl, wenn nachts
  Daten liegen; beide NAS-Aufrufe reichen das Polling-Fenster durch
  (Quellenprüfung wie beim B = 2000-Test).
- `tests/test_b4.py` (2 neu): belegter Store liefert `store_locked` auf allen
  drei Schreibpfaden und 503 aus `_fill_status`, danach schreibt derselbe Pfad
  wieder; das Wartezeit-Budget ist benannt (100 × 0,05 s = 5 s).
- `web/src/data.test.ts` (1 neu): `messages.store_locked` existiert, nennt die
  Handlung („erneut versuchen“) und ist nicht der `invalid_query`-Text.
- Geprüft auf dem Stand **nach** PR 94 (0.24.1, Stations-Labor-Fix):
  `python -m pytest -q` **670 grün** (davon 8 neu), `npm --prefix web test`
  **244 grün** (davon 1 neu), `npm --prefix web run build` grün,
  `ruff check` + `ruff format --check` grün.

## [0.24.1] – 2026-09-13

**Regressionsfix Stations-Labor** — der Preisverlauf im Werkstatt-Tab
zeigte trotz vorhandener Polling-Beobachtungen immer „keine Daten“.

### Behoben

- **Stations-Labor 24 h / 3 Tage / 7 Tage: „keine Daten“ trotz N Preisen.**
  Der Verlaufs-Chart schnitt die Punkte gegen ein Fenster aus
  `performance.now()` (Seitenlaufzeit, Sekunden, ~10³) — die
  Punktkoordinaten sind aber Epoch-Millisekunden aus den
  Server-Zeitstempeln (`Date.parse`, ~10¹²). Jeder echte Punkt lag damit
  vor dem Fenster; der Chart renderte „keine Daten“, während die
  Datenreichweite-Notiz (serverseitig gezählt) die Preise korrekt
  auswies (im Regressionsfall: 108 Preise, Sa 12.09. 12:25 – So 13.09.
  12:15 Uhr). Das Fenster kommt jetzt aus `historyWindowMs()`
  (`web/src/data.ts`) — Wandzeit (`Date.now()`) bei der Länge des
  gewählten Zeitraums. Der Seitenlaufzeit-`now`-State bleibt erhalten und
  dient weiterhin nur dem Datenalter (elapsed).
- Regressionstest `web/src/stations-lab-window.test.ts`: Fensterende in
  Wandzeit (Epoch-Millisekunden), Beobachtungspunkte des letzten Tags im
  24-h-Fenster, zwei Tage alte Punkte erst im 72-h-Fenster.

## [0.24.0] – 2026-09-13

**C4** — Einstellungen-Tab zentral: alle Defaults an einer Stelle statt
verteilt über die Panels, dazu die aktiven Entscheidungsschwellen als
read-only-Tabelle und die Dark/Light-Umschaltung, die die Fallback-GUI
am RP2 schon hatte und die NAS-GUI (dunkles Slate) nicht.

### Hinzugefügt

- **C4 — Einstellungen-Tab** (`web/src/views/Settings.tsx`, neu; vierte
  Ansicht nach Alltag/Werkstatt/System). Verbrauch, Zeitwert
  (manuell/auto), Liter-Default, Kraftstoff und Stadt lagen verteilt in
  Panels (Alltag „3 · Was kostet die Füllung“ und „6 · Rechnet sich der
  Umweg?“, Kopfzeile) — jetzt ist der Tab der einzige Eingabeort für die
  Defaults: Kontext (Stadt, Kraftstoff), Fahrzeug & Füllung (Tankmenge,
  Verbrauch, Tankgröße), Zeit & Fahrtcharakter (Zeitwert mit Automatik,
  Tempo, Fahrtcharakter). Der Alltag zeigt die aktiven Werte read-only
  (Tankmenge-Kachel, Wertezeile in der Umweg-Sektion, Tankgrößen-Hinweis
  im Tankstand) mit Verlinkung „in ‚Einstellungen‘ ändern“ — dieselben
  Werte, ein Speicher (localStorage/Profil), keine Duplikate. Die
  Kopfzeile behält Stadt/Kraftstoff/Profil als Schnellwahl derselben
  Werte. Tankgröße war vorher nur editierbar, wenn ein Füllstand gesetzt
  war; jetzt immer.
- **C4 — Schwellen-Tabelle (read-only)**: der Tab zeigt die aktiven
  Entscheidungsschwellen aus `GET /api/v1/stats/summary` → `thresholds`
  (die neun Werte, mit denen die Engine entscheidet: Warten grün/gelb,
  Woanders tanken inkl. Grauzone, Jetzt tanken) plus den M7-Nachzug-
  Status (`threshold_tuning`: aktiv/aus, Stichprobe je Aktion,
  Begründung der Engine, wenn sich Werte ändern). Reine Anzeige — die
  GUI rechnet mit den Schwellen, ändert sie aber nicht; ohne
  Statistik-Lauf steht ein ehrlicher Leerstand. `StatsSummary`-Typ in
  `data.ts` um `thresholds`/`threshold_tuning` ergänzt (Server lieferte
  beides schon, die GUI wusste nicht darum).
- **C4 — Dark/Light-Umschaltung** (Darstellung-Panel im Tab): „Dunkles
  Slate (Standard)“ bleibt der Default (Design-Basis, docs/GUI-VORLAGEN);
  „Hell (Slate)“ ist eine helle Variante derselben Tailwind-Skala —
  Tailwind v4 kompiliert Farbklassen als CSS-Variablen-Verweis, deshalb
  kippt `html.light` in `styles.css` nur die Token-Werte
  (Slate-Skala umgedreht, Akzent-Texttöne dunkler, dunkle Box-Tönungen
  hell), jede Klasse im Code bleibt unverändert; die Werte folgen der
  Light-Palette der Fallback-GUI (rp2/fallback_gui.py), damit beide
  Oberflächen beieinander liegen. Die Wahl gilt gerätelokal
  (`tankapp.theme`), ein Bootstrap-Script in `index.html` wendet sie vor
  dem ersten Paint an (kein Theme-Flash) und hält `theme-color`
  synchron. Fallback-GUI: unverändert, hatte Dark/Light schon (v2.0).

### Geändert

- Alltagstabs: die Default-Regler (Tankmenge, Verbrauch, Tempo,
  Zeitwert, Fahrtcharakter, Tankgröße) sind raus — ersetzt durch
  read-only-Werte mit Link in den Einstellungen-Tab (C4).
- `docs/TODO.md`: C4 aus der offenen Liste gestrichen;
  Reihenfolge-Empfehlung angepasst.
- **Straßen-Distanzen ohne Request-Blockade** (`app/data.py`): Der
  Request-Pfad (alle Endpunkte, inkl. `/health`) liest für
  `dist_km`/`dist_mode` jetzt **nur den lokalen Routen-Cache**
  (`runtime/road_route_cache.json`); unbekannte Anker→Station-Paare
  bekommen sofort die Luftlinie (`dist_mode: "air"`, nie erfunden).
  Fehlende Routen holt ein Hintergrund-Thread (Debounce je Anker, hartes
  Wanduhr-Budget 20 s, 5-min-Cooldown bei Fehlschlag); der nächste
  Request nutzt die neuen Einträge über die Datei-mtime (invalidiert das
  Metadata-Memo). Vorher lief je Request je Anker eine Live-OSRM-Anfrage
  — bei wackeligem Internet/DNS am NAS blockierte das die komplette API
  (gemessen: `/health` 54 s, `/stations` 67 s).
- **Metadata-Memo** (`app/data.py`): `metadata()` ist auf die
  Datei-Stats von `polling.json` + Routen-Cache geschlüsselt (30-s
  Backstop): Wiederholte Requests zahlen eine Dict-Kopie statt
  Re-Parse/Re-Ableitung aller Distanzen.
- **OSRM-Server konfigurierbar**: `TANKAPP_OSRM_URL` (eigener
  OSRM, z. B. NAS-Docker — LAN-only statt Drittanbieter-Demo-Server),
  `TANKAPP_OSRM` (`0` = kein Netz, nur Luftlinie). Beide laufen über
  `tankapp.py nas-up` in die Compose-Umgebung (`ops/nas/app/compose.yml`).
- **Stations-Preise: Stale-While-Revalidate** (`app/data.py`): Sobald
  ein Cache-Eintrag existiert, antwortet `/api/v1/stations` (und damit
  alles, was darauf aufbaut: `decide`, `route/evaluate`, …) sofort mit
  dem letzten bekannten Stand; der InfluxDB-Read (2-Tage-Fenster,
  mehrere Sekunden auf der NAS) läuft im Hintergrund (Single-Flight je
  Kraftstoff, Daemon). 30-s-Intervall und Fehler-Semantik unverändert
  (fehlerhafter Read behält den bekannten Stand und meldet
  `influx_read_failed`, sobald der Hintergrund-Read gescheitert ist).
  Die Erst-Ladung je Stations-Menge bleibt synchron — der Server warmt
  alle drei Kraftstoffe beim Start im Hintergrund vor
  (`LiveData.prewarm()` in `app/server.py`), sodass der erste
  GUI-Request danach in der Praxis nie wartet.
- `docs/betrieb/BETRIEB.md`: Abschnitt „GUI-Responsivität“ mit
  OSRM-Empfehlung (eigener Server) und Verhalten bei Internet-Ausfall.

### Behoben

- **API-Antwortzeiten bei OSRM-Ausfall** (Produktiv-Meldung: `/health`
  54 s, `/stations` 67 s): Die Straßen-Distanz-Ableitung stand auf jedem
  Request (auch `/health`, dessen Docker-Healthcheck-Budget 3–5 s ist)
  und machte Live-OSRM-Calls mit 4-s-Socket-Timeout — dem Timeout
  unterliegt die DNS-Auflösung nicht (hängt bei wackeligem DNS beliebig
  lange), und Fallback-Ergebnisse wurden nicht gecacht,
  also versuchte jeder Request das Netz erneut. Jetzt: Request-Pfad
  cache-only (Millisekunden), Fetch nur im Hintergrund, Healthcheck
  wieder im Budget; Details unter „Geändert“.
- **Rest-Latenz von `/stations` (InfluxDB-Read)**: Nach dem OSRM-Fix
  blieb der 2-Tage-InfluxDB-Read im Request-Pfad (mehrere Sekunden je
  30-s-Cache-Zyklus auf der NAS). Jetzt Stale-While-Revalidate +
  Start-Prewarm: im Steady-State antwortet `/stations` aus dem Cache,
  der Read läuft im Hintergrund — Antwortzeit komplett entkoppelt von
  InfluxDB-Latenz (Einzelheiten unter „Geändert“).

### Tests

- `web/src/settings.test.tsx` (neu): die GUI kennt genau die neun
  Server-Schwellen, Formattierung über die Formatter (€/L in €, P in %),
  Status-/Stichprobe-Zeilen, Read-only-Tabelle ohne Eingabefelder,
  ehrlicher Leerstand ohne Statistik, Begründungs-Anzeige bei Nachzug;
  alle Default-Eingabeorte an einem Ort; Dark/Light (zwei Themen,
  `<html>`-Klasse + theme-color-Meta, aria-pressed je Stand).
- e2e: `app.spec.ts` — neuer Test „C4: Einstellungen-Tab“ (alle
  Eingabeorte, Schwellen-Zeilen mit Server-Werten, keine Inputs in der
  Tabelle, Theme-Wechsel übersteht den Reload) + die
  Tankmenge-Eingabe läuft jetzt über den Einstellungen-Tab;
  `horizons.spec.ts` — Zeitwert-Automatik wird im Tab gesetzt, der
  Alltag zeigt „Auto (… €/h Peak/offpeak)“ read-only.
- `tests/test_app.py` (Server-Latenz, 0.24.0): Metadata-Memo
  (bis zur Datei-Änderung stabil, Mutation-sicher), Request-Pfad wartet
  nie auf OSRM (Hintergrund-Fetch füllt die Cache-Datei, genau ein
  Netz-Call), Refresh-Debounce bei Internet-Ausfall, `TANKAPP_OSRM_URL`
  wird respektiert, `/health` ohne Router-Warten; dazu Stations-Preise:
  Stale-While-Revalidate wartet nie auf InfluxDB, Single-Flight bei
  parallelen Requests, Fehlschlag behält den bekannten Stand, Prewarm
  erwärmt e10/e5/diesel.

## [0.23.0] – 2026-09-12

**A1, A2, A4, C2** — die vier offenen P1-Punkte der Fach- und GUI-Listen:
Fahrzeug-/Haushaltsprofile ohne Login (serverseitig), Tankstand als
F3-Eingabe, Monats-/Jahresbilanz in der Werkstatt und Stamm-Stationen mit
Suche/Filter/Sortierung im Alltag.

### Hinzugefügt

- **A1 — Fahrzeug-/Haushaltsprofile** (`app/profiles.py`, neu). Verbrauch,
  Zeitwert, Tankmenge, Kraftstoffart, Stadt-/Pendel-Tempo und Tankgröße
  liegen statt nur im Geräte-localStorage jetzt serverseitig für den
  Haushalt — ohne Login, bewusst LAN-only. Endpunkte: `GET /api/v1/profiles`,
  `POST /api/v1/profiles`, `PUT /api/v1/profiles/{id}` (partiell),
  `POST /api/v1/profiles/{id}/activate`,
  `POST /api/v1/profiles/activate` mit `{"active": null}` (Deaktivieren) und
  `DELETE /api/v1/profiles/{id}`; höchstens 8 Profile, dieselben Grenzen wie
  die GUI-Slider, Schreib-Budget (B5) gilt mit. Profil-Store unter
  `runtime/profiles/profiles.json` mit `schema_version` (B2-Muster:
  Migrationstabelle statt stiller Feldsprünge), Digest-Vergleich schreibt nur
  bei echter Änderung, Prozess-Lock wie Feedback-Store. GUI: Profil-Umschalter
  im Header, Verwaltungs-Dialog (`components/ProfileManager.tsx`) für
  Anlegen/Umbenennen/Löschen/Aktivieren; Sync in beide Richtungen — Server →
  GUI bei Profilwechsel oder Fernänderung (120-s-Poll), GUI → Server
  entprellt (800 ms) für jedes geänderte Profil-Feld. Fällt der Server aus,
  gilt weiter der letzte localStorage-Stand (offen gesagt im Dialog). Stadt
  und Vergleichsstation bleiben bewusst Gerätesache. Tests
  `tests/test_profiles.py` (Statuscodes, Persistenz, Limit, 404-Fälle).
- **A2 — Tankstand / Restreichweite als F3-Eingabe** (`app/decide.py`).
  `decide` nimmt `tank_percent` (mit `tank_capacity_l`, Default 50 l) oder
  `range_km` (Bordcomputer) und antwortet mit einem `tank`-Block:
  Restreichweite, Reserve-Reichweite (5 l ÷ Verbrauch × 100 — Reichweite aus
  Menge und Verbrauch, nicht als feste km-Zahl), Zustand `empty`/`low`/`ok`
  und Klartext. `empty` (Rest ≤ Reserve) blockiert eine Warte-Empfehlung: Die
  angezeigte Aktion kippt von `wait` zu `refuel_now` mit „Warten riskant …
  Tank jetzt, nicht auf das Fenster warten“ — Physik statt Modell, der Block
  erscheint deshalb unabhängig vom M7-Gate. Der Ledger bekommt die wirklich
  angezeigte Aktion plus `tank_state` (sonst würde ein befolgtes „jetzt tanken
  (Reserve)“ später als „ignoriert“ zählen); die Tabellen-Aktion selbst bleibt
  unangetastet (Güte-Gate, Shadow-Messung). GUI: Tankstand-Karte in „1 ·
  Empfehlung“ (Füllstands-Slider mit Live-Restreichweite, Tankgrößen-Slider,
  Server-Bewertung als roter/amber Block bzw. ruhige Zeile). Ungültige Werte
  → `400 invalid_tank`. Tests `tests/test_decide_tank.py` (Grenzen, Override,
  Ledger, `invalid_tank`).
- **A4 — Monats-/Jahresbilanz in der Werkstatt** (`app/feedback.py::
  compute_wallet_balance`, Endpunkt `GET /api/v1/fills/summary`). Gruppiert
  aktive Belege je Kalendermonat/-jahr in Europe/Berlin (der Kalender des
  Nutzers, nicht UTC — ein Beleg am 1.1. 00:30 Berlin zählt zum Januar),
  je Zeile Füllungen, Liter, € gesamt, Ø €/Tankung, Ø €/l, Ersparnis und die
  „immer sofort getankt“-Baseline (`total + saved`, darf negativ sein);
  `overall` mit `saved_pct` und ehrlichem `n_without_date` für Belege ohne
  lesbares Datum. Stornierte Belege zählen nicht. GUI: Panel „Monats- &
  Jahresbilanz“ am Ende der Werkstatt — vier Kacheln (Tankungen, Ø pro
  Tankung, Gesamtsumme, Ersparnis gegen Baseline) plus umschaltbare Monats-/
  Jahrestabelle. Tests `tests/test_wallet_balance.py`.
- **C2 — Stamm-Stationen pinnen + Suche/Filter/Sortierung** (Alltag „5 ·
  Stationen“). Stern je Zeile pinnt die 2–3 Stammstationen nach oben
  (Pin-Reihenfolge, höchstens 8, localStorage — kein Account nötig), Suche
  über Name/Marke, Markenfilter aus dem aktuellen Set, Sortierung nach Preis
  (€/L), Distanz und „Netto-€ (Füllung)“ = Preis × Tankmenge mit
  Füllungs-Preis-Anzeige je Zeile. Die Beleg-Erfassung listet gepinnte
  Stationen zuerst. Bewusst **keine** client-seitige Netto-€-Rechnung mit
  Umweg: Die Ökonomie bleibt server-only (B6/H1) — die Sortierung „Netto-€“
  ist Preis × Tankmenge, Umweg-Fälle bleiben dem Decide/Route-Pfad
  vorbehalten. Reine Funktionen (`orderedStationList`,
  `togglePinnedStation`, …) mit Tests in `web/src/features.test.ts`.

### Geändert

- `POST /api/v1/profiles/activate` (Body `{"active": null}`) ist vor dem
  `POST /api/v1/profiles/{id}/activate`-Muster ausgewertet — sonst würde
  „activate“ als Profil-ID gelesen (404 statt Deaktivierung).
- Ratchet-Listen erweitert: `components/ProfileManager.tsx` steht jetzt in
  `microcopy.test.ts` (Anführungszeichen) und `format-convention.test.ts`
  (keine `toFixed`-Anzeigen).

### Tests

Backend: 19 neue Tests (`test_profiles.py`, `test_decide_tank.py`,
`test_wallet_balance.py`), Suite 652 grün. Frontend: `features.test.ts` mit
11 Fällen zu Tankstand-Rechnung, Pin-Liste, Stationsordnung, Bilanz-Labels
und Profil-Sync (228 Tests gesamt); bestehende Ratchets mitgezogen.

## [0.22.0] – 2026-09-12

**B17** (Batch 3 des Laufzeit-Bündels): der 21-Tage-Backtest wird je lokalem
Endtag gecacht statt je Lauf gerechnet. Untertägige Läufe überspringen damit
21 Folds × (1 Fit + 3 Prognosen) je Station — im Sandkasten 86 % der CPU-Zeit
eines Laufs.

### Hinzugefügt

- **B17 — Tages-Cache des Backtests** (`app/backtest_cache.py`). Schlüssel:
  Stations-Identität, lokaler Endtag (exklusiv), Testtage. Fingerabdruck:
  vollständige Engine-Config (`Config.to_dict()`), Inhalts-Hash der
  **gesamten** Preisreihe bis zum Endtag (alle Spalten + Index über
  `pd.util.hash_pandas_object`), Schema-Versionen von Engine und Cache sowie
  numpy/pandas-Version. Jede Änderung in der Vergangenheit — Archiv-Nachholung,
  Lückenfüllung, Hampel-Ergebnis, Status-Korrektur — kippt den Fingerabdruck
  und rechnet neu; neue Stundendaten am selben Tag treffen. Eine JSON-Datei
  je Station unter `runtime/engine/backtest-cache/`, atomar geschrieben,
  Schreibfehler kippen den Lauf nicht. `TANKAPP_BACKTEST_CACHE=0` schaltet
  den Cache aus (Gegenprobe).
- **Ehrlicher Ausweis:** jede Prognose in `current.json` trägt
  `backtest_cached` (bool) und `backtest_computed_at` (UTC, ISO) — das Alter
  des Berichts wird genannt, nicht verschwiegen. Job-Log und Fortschritt
  melden je Kraftstoff „Backtest: n aus Tages-Cache, m neu gerechnet“.
- **Tests** (`tests/test_backtest_cache.py`, `tests/test_app_jobs.py`):
  „gleicher Tag, +4 h/+10 h Stundendaten → byteidentischer Bericht“,
  „0,1 ct-Änderung zehn Tage zurück → neuer Fingerabdruck“, „Archiv-
  Nachholung → neuer Bericht, danach wieder Treffer“, „Treffer = dieselben
  Zahlen wie die Rechnung“, „zweiter `refresh` am selben Tag ruft
  `run_backtest` nicht“, kaputte Cache-Datei wird ignoriert, Abschaltung.

### Geändert

- **`engine/backtest.py::run_backtest` schneidet hart am Testende ab**
  (`strict_end`, Default an, wenn das Ende aus den Daten bestimmt wird).
  Befund bei der Vorbereitung: die Kernaussage aus der To-Do („eine Stunde
  mehr Live-Daten ändert den Bericht nicht“) galt für Kennzahlen,
  Vergleichszeilen und Fold-Origine — **nicht** für die Mehrtage-Horizonte:
  die +3-d/+7-d-Fenster der letzten Folds wurden gegen den *laufenden*,
  angebrochenen Tag bewertet (`horizons.72h.metrics.points` 912 um 10 Uhr,
  1032 um 20 Uhr), obwohl `test_end_exclusive` Mitternacht nannte. Jetzt
  wird die Reihe vor dem Backtest auf `< end` zugeschnitten, Fenster hinter
  dem Ende zählen als neues Feld `days_beyond_test_end` (Bericht, Markdown)
  statt bewertet zu werden. Die 24-h-Kennzahlen, Entscheidungszeilen und
  Rolling-PICP sind davon nicht betroffen (bitgleich). Mit explizitem
  `--until` (CLI, bekannte Zukunft) bleibt das alte Verhalten
  (`strict_end=False`).
- **Backtest-Task ohne toten Fit** (B20 Punkt 1): `app/model_jobs.py::_run`
  fittete vor jedem Backtest zusätzlich das Cutoff-Modell, das dann verworfen
  wurde. Das Modell kommt aus der Phase-A-Aufgabe.
- `Settings.backtest_cache` (Env `TANKAPP_BACKTEST_CACHE`, Default an);
  `run_tasks(..., cache_dir=None)` — ohne Verzeichnis wird immer gerechnet.

### Gemessen

Sandkasten, eine Station, 7 Testtage, `bootstrap_samples=100`: Backtest-Task
frisch 2,3 s, aus dem Cache < 10 ms (Fingerabdruck über 120 Tage Raster
≈ 5 ms). Auf dem NAS entfällt untertägig der Anteil `backtest21` von
Phase B; die NAS-Laufdauer vorher/nachher aus der `beendet: … Dauer`-Zeile
des Job-Logs steht — wie für 0.20.0 — noch aus. Erwartung laut To-Do:
Phase B untertägig ~1 min (nur `wide72`/`wide168`), der erste Lauf nach
Mitternacht rechnet wie bisher.

## [0.21.0] – 2026-09-12

**B18 + B24** (Batch 2 des Laufzeit-Bündels): Betrieb statt Rechnen — der NAS
wiederholt strukturell aussichtslose Läufe nicht mehr stündlich, und hart
beendete Läufe bleiben nicht mehr als „Läuft …“ hängen.

### Hinzugefügt

- **B18 — dauerhafte von flüchtigen Fehlern getrennt.** Strukturelle
  Fehlercodes (`some_models_unavailable`, `insufficient_history`,
  `archive_not_configured`, `influx_not_configured`, `selection_not_available`)
  setzen den nächsten Versuch jetzt auf das reguläre Intervall des Jobs
  (`models`: 1×/Tag statt stündlich) — `app/worker.py::is_transient_error`
  entscheidet, `Scheduler.next_delay` und der Retry in `finish()` folgen
  derselben Regel. Flüchtige Fehler behalten den schnellen
  Wiederholungsversuch (3600 s). Eigener Fehlercode je Station verhindert,
  dass eine unfitbare Station 24 erfolglose Läufe pro Tag auslöst.
- **B24 — Abbruch statt ewigem `running`.** Ein SIGTERM-Handler im
  Job-Prozess schreibt den Zustand als `state: aborted` samt `aborted_at`,
  `aborted_phase` (letzte protokollierte Phase) und `error_code: aborted`;
  ein liegengebliebener `running`-Vorgänger (Container-Recreate, SIGKILL)
  wird beim nächsten Start als abgebrochen verbucht
  (`_mark_prior_aborted`). `nas-up` warnt, solange ein Modell-Lauf aktiv ist,
  bevor `docker compose config`/Recreate den Job kippen.
- **Sichtbarkeit:** `public_job` exportiert `aborted_at`/`aborted_phase`;
  die Job-Karte zeigt „Abgebrochen“ mit Zeit und Phase; neue Warn-Alarme
  `job_partial` (bei `partial`) und `job_aborted` (bei `aborted`) in
  `/health`; Klartext `messages["aborted"]` im GUI.

### Gemessen

Keine Rechenzeit-Relevanz — B18/B24 ändern nur die Wiederholungs- und
Abbruch-Semantik der Job-Verwaltung, nicht die Modellrechnung. Die
NAS-Laufdauer vorher/nachher für 0.20.0 steht weiterhin aus (siehe dort).

## [0.20.0] – 2026-09-12

**B15 + B16** (Batch 1 des Laufzeit-Bündels aus der To-Do): die beiden
**bitgleichen** Hebel sind umgesetzt. Die 12-Uhr-Projektion dedupliziert
Bootstrap-Pfade je Segment (B15), und `fit()` ist von String-, Aggregator-
und Schleifen-Overhead befreit (B16 a–e). Publizierte Zahlen bleiben exakt
identisch — je ein Bitgleichheits-Test hält das fest. Die
Huber-Normalgleichungen aus B16 (nicht bitgleich, Δ ≤ 3,4e-12) bleiben
weiterhin **aus**.

### Hinzugefügt

- **B15 — Bootstrap-Pfade vor der 12-Uhr-Projektion dedupliziert.**
  `engine/models.py::project_paths` ersetzt die skalare Projektion jedes
  einzelnen Pfads. Innerhalb eines Segments [12:00, nächste 12:00) hängt der
  projizierte Pfad nur von den gezogenen Tagesblöcken ab — bei `n` Blöcken
  gibt es je Segment höchstens `n²` verschiedene Zeilen (bei
  Mitternachts-Origin genau `n`) statt `bootstrap_samples` Vollpfaden.
  Eindeutige Zeilen werden über `np.unique(…, axis=0, return_inverse=True)`
  einmal projiziert und per `inverse` zurückgeschrieben. NaN wird dabei als
  Stellvertreter kodiert, damit Zeilen mit identischem NaN-Muster (gleiche
  Ziehung) tatsächlich zusammenfallen — `NaN != NaN` würde die
  Deduplizierung sonst für Segmente mit Nacht-/Schließzeiten ins Leere
  laufen lassen.
- **B16 — `fit()` von String- und Aggregator-Overhead befreit (a–e, bitgleich).**
  (a)+(c) Residuen-Tagesblöcke als direkte (Tag, Slot)-Index-Zuweisung
  (`_residual_blocks`) statt `pivot_table(aggfunc="median")`, Tagesschlüssel
  über `pd.factorize` statt `strftime`; (b) Feiertagsmaske über sortierte
  int64-Tageswerte + `searchsorted` statt Timestamp-Iteration
  (`engine/holidays.py`); (d) Naiv-Profil über stabilen Sortierindex +
  `searchsorted` statt `groupby(…).agg(lambda g: g.iloc[-1])`
  (`_naive_profile`); (e) Zähler `law_rise_outside_noon` vektorisiert.
- **Bitgleichheits-Tests** in `tests/test_models.py`: `project_paths` gegen
  die skalare Referenz-Projektion, `_residual_blocks` gegen `pivot_table`,
  `_naive_profile` gegen `groupby`, `holiday_flags` gegen Set-Mitgliedschaft.

### Gemessen

Sandkasten-Gegenmessung (eine synthetische Station, Default-Config, ein Kern):
`predict` 24 h **0,13 s** / 72 h **1,03 s** / 168 h **2,81 s**, `fit`
**53 ms**, `run_backtest(21 d)` **6,7 s**. Zum Vergleich die Befund-Werte
*vor* B15/B16 (anderer Messaufbau): `predict` 24 h 0,41 s / 72 h 0,98 s /
168 h 2,18 s, `fit` 219 ms, `run_backtest(21 d)` 24,3 s. Absolute Zeiten
sind zwischen den Maschinen nicht übertragbar, Verhältnisse schon.

> **NAS-Messung steht noch aus.** Die Batch-Regel verlangt die
> vorher/nachher-Laufdauer aus der `beendet: … Dauer X min`-Zeile des
> Job-Logs auf der Zielhardware — die kann erst nach dem Deploy ergänzt
> werden. Erwartung aus dem Befund: Phase B 9,4 min → ~1,8 min, Gesamtlauf
> 10,3 min → ~2,3 min.

## [0.19.0] – 2026-09-12

B7 und D1: Der **Refresh ist nicht mehr tot** — der Alltagstabs holt seine
Daten jetzt in **einer** Anfrage aus `/api/v1/overview`, die Ansicht bleibt
während des Ladens bedienbar, und ein Refresh mit unverändertem Datenstand
revalidiert per ETag (304) statt die Antwort 5–10 s neu zu berechnen.
Daneben: D1 (zweiter `Dashboard`-Schnitt in Views), C9 (Formatierungs-Rest)
und der Fehlerbanner ohne Fehlalarm.

### Hinzugefügt

- **B7 — `GET /api/v1/overview` (Poll-Bündelung für den Alltag).**
  `DataApi.overview()` (app/data.py) liefert das, was die GUI für den
  Alltagstab sonst in sechs Parallel-Polls holte — `decide`, `fills`,
  `stats/summary`, die due-Episoden und die Tageskurve — in **einer** Antwort.
  Die Bausteine sind dieselben wie die Einzelpfade; die Antworten behalten
  exakt ihre Einzel-Form (keine neue Semantik, nur gebündelt), deshalb müssen
  die Panels keinen zweiten Datenpfad lernen.
  - `DataApi.overview()` ruft `decide`, `fills`, `stats_summary` und
    `episodes("due")` direkt auf und hängt die 24-h-Tageskurve
    (`series`) an, wenn die gewählte `station_id` in `metadata()` bekannt
    ist. Eine **unbekannte** Station (z. B. nach Stations-Tausch) entlädt nur
    die Tageskurve — `decide` wählt selbst, der Rest des Alltags bleibt
    funktionsfähig (keine `404` für den ganzen Tab).
  - `GET /api/v1/overview` (app/server.py): derselbe Status-Vertrag wie die
    Einzelrouten (inkl. `400 invalid_fuel`); `?city=&fuel=&station_id=&…`
    werden wie bei `decide` weitergereicht.
- **B7 — GUI bleibt während des Refresh bedienbar.** `useResource` bricht ein
  laufendes Laden **nie** ab: ein neuer Trigger (Refresh-Knopf, Tab-Wechsel,
  Buchungs-Aktion) **reih ein Reload ein** (`queuedReloadRef`), das nach dem
  laufenden läuft. Auf der NAS, wo ein Refresh 5–10 s dauert, würde das alte
  Abbrechen-jeden-Klick-Verhalten jede Anfrage umwerfen — die Ansicht kam nie
  an. Ein URL-Wechsel setzt Daten und Fehlerzählung der Ressource zurück
  (`failStreak`, `receivedAt`), damit ein Tab-Wechsel nicht den Fehlerzustand
  der alten URL mitnimmt.
- **B7 — Fehlerbanner ohne Fehlalarm** (`resourceErrorVisible`, C6-Teil).
  Ein **einzelner** fehlgeschlagener Poll, während bereits Daten angezeigt
  werden, ist eine kurze Unterbrechung — kein Ausfall: Die Zahlen bleiben
  stehen, erst der **zweite aufeinanderfolgende** Fehlversuch zeigt den
  Fehler. Ohne anzeigbare Daten bleibt der erste Fehlversuch sichtbar (sonst
  gäbe es gar nichts zu sehen). Damit verschwindet der Banner zwischen
  einzelnen lahmen Polls wieder — das war der Ursprung des „Nervig“-Berichts.
- **B7 — Refresh revalidiert statt neu zu laden (ETag/304).** Der
  Token-Bucket lässt maximal 1 Preis-Poll pro 300 s zu — die meisten
  Refreshes rechnen also dieselbe Antwort aus denselben Daten neu. Deshalb:
  - `data_version()` in `app/data.py`: billiges Datenstands-Signal aus
    reinen Datei-Stats (Collector-Heartbeat, Engine-/Selektions-Artefakte,
    Feedback-Store, Polling-Set) — keine InfluxDB-Queries. Dazu ein
    60-s-Uhrzeit-Fenster, weil das „due“-Status der Episoden und
    Fenster-/Stundenlogik in `decide` von der Uhr abhängen (uhrzeitabhängiger
    Inhalt ist damit höchstens 60 s alt — die Fenster-Slacks laufen in
    Minuten).
  - `GET /api/v1/overview` antwortet mit `ETag` und `304 Not Modified`
    (kein Body, kein Compute) auf `If-None-Match` bei unverändertem
    Datenstand; zusätzlich ein Antwort-Cache je (Datenstand, Parameter) für
    Anfragen ohne If-None-Match (zweites Gerät, Page-Reload).
  - `useResource` schickt das letzte ETag mit und behält bei 304 die
    Anzeige (Fehlerzähler zurückgesetzt, Stand als frisch bestätigt).
  - Effekt: Ein Refresh kostet fast immer Millisekunden; die eine teure
    Neuberechnung nach einer echten Datenänderung spürt man dank
    No-Abort/Alt-Daten sichtbar nicht mehr als Freeze.
- **D1 — Views-Schnitt (zweiter `Dashboard`-Schnitt).** Die drei Tabs werden
  aus `Dashboard.tsx` in eigene Dateien ausgelagert:
  `web/src/views/Daily.tsx`, `views/Statistics.tsx`, `views/System.tsx`. Der
  gemeinsame Zustand (`~100` `useState`/`useResource`) **bleibt** in
  `Dashboard` und wandert per **typisierten Props** in die Views (die
  D1-Entscheidung: Props statt Context — greifbarer Datenfluss, keine zweite
  Quelle). `Dashboard.tsx` schrumpft von ~4 700 auf ~1 600 Zeilen.
- **D1 — `JobCard` ausgelagert** (`web/src/components/JobCard.tsx`): die
  Job-Karte des System-Tabs (Startknopf + Status + Job-Log-Zeilen) ist jetzt
  ein eigener Baustein mit eigenen Imports; der System-Tab rendert sie.
- **C9 — Formatierungs-Rest (ct/L vs. €/L inhaltlich).** Die übrigen
  ct/L- und €/L-Anzeigen sind inhaltlich konsistent je Panel (Cent dort, wo
  Cent die richtige Größe ist, € sonst), alle Uhrzeiten sind auf
  Europe/Berlin geprüft und die Anführungszeichen laufen über den F3-Ratchet
  (`microcopy.test.ts`) — `„…“`, UTF-8, keine HTML-Entities.

### Geblieben wie vorher

- Die **Einzelpfade** (`/decide`, `/fills`, `/stats/summary`, `/episodes`,
  `/series`) sind unverändert; `/overview` bündelt nur, es ersetzt nichts.
  Die übrigen Tabs (Werkstatt, System) und die C11-Reichweiten-Felder sind
  von der Bündelung nicht betroffen.
- `route/evaluate` bleibt ein eigener Poll (nur im Alltag, nur bei
  Alternativ-Station) — ob sich auch er bündeln lohnt, ist der als „bewusst
  offen“ markierte Rest von B7.

### Tests

- Backend: acht Fälle in `tests/test_app.py` (vier zum Bundling: `overview`
  bündelt wie die Einzelpfade, unbekannte Station entlädt nur `day`,
  ungültiger Kraftstoff → `invalid_fuel` wie die Einzelrouten, HTTP-Status
  wie die Einzelroute; vier zur Revalidierung: ETag + 304 ohne Body bei
  gleichem Datenstand, Neuberechnung bei geänderter Datenversion
  (Heartbeat), Antwort-Cache spart die zweite Rechnung, ETag hängt an den
  Parametern + If-None-Match-Parser).
- Frontend: `web/src/data-resource.test.tsx` prüft die neue
  `failStreak`/`resourceErrorVisible`-Logik (einzelner Poll-Fehler bleibt
  unsichtbar, zweiter zeigt; ohne Daten zeigt der erste), dass ein
  URL-Wechsel den Fehlerzustand zurücksetzt, und das ETag/304-Protokoll
  end-zu-end (If-None-Match mitgeben, Daten bei 304 behalten, neuen ETag
  annehmen). Die Ratchet-Dateilisten (`format-convention.test.ts`,
  `microcopy.test.ts`) umfassen jetzt `views/*` und `components/JobCard.tsx`.
- Neue Test-Abhängigkeit: `happy-dom` (dev-only, für den Effekt-Test des
  304-Protokolls — Vitest läuft sonst in der Node-Umgebung ohne DOM).

## [0.18.0] – 2026-09-12

C11 und damit C6 komplett: Die drei verbliebenen Panels sagen jetzt ebenfalls,
**worauf** sie beruhen. Die Rechnungen selbst sind unverändert.

### Hinzugefügt

- **C11 — Datenreichweite in Preisverlauf, Modell-Ausblick und Ranking.** Die
  Heatmap nennt seit 0.14.0 Bestand und Zeitraum; die übrigen Panels konnten das
  nicht, weil die Endpunkte keinen Bestandsumfang zurückgaben. Eine
  24-Stunden-Achse aus vier Punkten sah damit genauso solide aus wie eine aus
  288, und „Rang 1“ aus zehn Tagen genauso belastbar wie „Rang 1“ aus drei
  Monaten.
  - `/api/v1/series`: `range_from`/`range_to`/`n_points`. Gezählt werden nur
    Punkte **mit** Preis — eine geschlossene Meldung ist eine Beobachtung, aber
    kein Preis-Bestand, und sie verlängert die Reichweite nicht.
  - `/api/v1/forecast`: `range_from`/`range_to`/`n_points`/`n_days` als
    Reichweite des **Fits**. Die Werte kannte das Modell längst
    (`training_start`, `last_observation`, `training_points`, `training_days`),
    sie standen bisher nur im Modell-Artefakt; `app/refresh.py` publiziert sie
    jetzt mit der Prognose.
  - `/api/v1/selection`: dieselben vier Felder je Kraftstoff, neu berechnet in
    `engine/selection.py` (je Stadt aus der Preis-Matrix, darüber aggregiert:
    frühester Anfang, spätestes Ende, Summe der Beobachtungen).
  - Frontend: `dataReachLabel()` in `web/src/data.ts` und
    `web/src/components/DataReach.tsx` — gleiche Beschriftung, gleiche
    Reihenfolge und gleiche Berliner Zeitangabe wie in der Heatmap.

### Ehrlich geblieben

- Gibt ein Payload keine Reichweite her — Altbestand ohne die Felder, leeres
  Ergebnis —, liefern Backend und Komponente `null` bzw. gar nichts. Keine
  geschätzte Spanne, keine aus dem angefragten Fenster abgeleitete Zahl.
- Die neuen Felder ändern keine Prognose, kein Ranking und keine Empfehlung.

### Tests

- Backend: drei Fälle in `tests/test_app.py` (Reichweite ≠ Fenster, nur
  geschlossene Meldungen, Fit-Reichweite inkl. Altbestand-`None`), einer in
  `tests/test_b3.py` (Ranking-Reichweite + Altformat).
- Frontend: vier Fälle in `web/src/components/states.test.tsx`; beide
  Ratchet-Dateilisten um `components/DataReach.tsx` erweitert.

## [0.17.0] – 2026-09-12

C6 zu Ende gebracht: Die Panels haben jetzt **eine** Sprache für alle vier
Zustände — lädt, leer, veraltet, kaputt. Reine GUI-Arbeit, keine Änderung an
Endpunkten oder Rechnungen.

### Hinzugefügt

- **C6 (Rest) — Skeletons statt Spinner/Text-Mix** (`web/src/components/Skeleton.tsx`):
  `SkeletonPanel`, `SkeletonChart`, `SkeletonRows` und `SkeletonLine` halten
  beim **ersten** Laden den Platz, den der Inhalt gleich braucht — vorher wuchs
  die Seite unter dem Finger weg. Verdrahtet in Empfehlung, Tagesverlauf,
  Umweg-Ökonomie, Preisverlauf, Modell-Ausblick, Heatmap, Ranking und im
  Entscheidungs-Scoreboard. Bewusst **nur** beim ersten Laden: Ein
  Aktualisierungs-Poll über vorhandenen Daten nimmt die Zahlen nicht weg, sonst
  flackert die Ansicht im Takt. Jedes Skelett meldet sich als
  `role="status"` + `aria-busy` mit einem Satz für Screenreader; die
  `animate-pulse`-Animation entschärft `prefers-reduced-motion` bereits global.
- **C6 (Rest) — „Datenstand älter als X“-Banner** (`web/src/components/DataAge.tsx`,
  Logik in `data.ts`): `STALE_AFTER_MINUTES` legt die Schwellen je Datenart
  fest (Preise 30 min, Modell 180 min, Selektion 36 h), `freshness` stuft
  frisch/veraltet/alt (alt = doppelte Schwelle), `ageLabel` schreibt das Alter
  aus („vor 45 Minuten“, „vor 2 Tagen“), `dataAgeNote` liefert den fertigen
  Satz mit Folge statt Schuldzuweisung. Der Banner steht über dem Tab-Inhalt
  (Preise) sowie an Modell-Ausblick, Heatmap und Ranking — und erscheint
  **nur**, wenn der Stand wirklich kippt: kein „alles in Ordnung“-Lärm, und
  bei unbekanntem Stand wird nichts behauptet (Ehrlichkeits-Regel §0.4).
- **C6 (Rest) — Fehler-Zustände in Tabellen** (`web/src/components/CellError.tsx`):
  `LoadError` ist eine Karte und in einer Tabellenzelle falsch; genau dort
  standen die letzten selbstgebauten Texte. `CellError` bringt dieselbe Sprache
  als Tabellenzeile über die volle Breite — Klartext aus `problem(error_code)`,
  Rohcode darunter, derselbe „Erneut laden“-Knopf — und trennt sauber
  „noch nichts da“ (kein Alarm-Ton, kein Knopf) von „Abruf fehlgeschlagen“.
  Verdrahtet im Entscheidungs-Scoreboard und bei den Tages-Entscheidungen.

### Tests

- `web/src/data-age.test.ts`: Schwellen je Datenart, Rundung der Wortform,
  Uhren-Versatz (Stand „aus der Zukunft“ ergibt kein negatives Alter),
  kaputte/fehlende Zeitstempel führen zu **keinem** Banner.
- `web/src/components/states.test.tsx`: Render-Tests gegen echtes Markup —
  `aria-busy`, Zeilen-/Spaltenzahl der Skelette, Schweigen des Banners bei
  frischen Daten, Ton-Wechsel bei doppelter Schwelle, Leerstand vs. Fehler
  in `CellError`.
- Die neuen Dateien sind in die beiden Ratchets aufgenommen
  (`format-convention.test.ts`: toFixed-frei; `microcopy.test.ts`: paarige
  Anführungszeichen).

## [0.16.0] – 2026-09-12

Aufräum-Runde aus der ToDo-Liste: die drei Punkte, die **ohne Live-Daten, ohne
Zielhardware und ohne Produktentscheidung** wirklich abschließbar waren —
Zustellung im System-Tab sichtbar (B4-Rest), Selektions-Daten raus aus dem
Doku-Ordner (B14), Microcopy-Regelwerk als eine Seite mit Ratchet-Test
(F3-Rest). Keine Logikänderung an bestehenden Rechnungen, kein neuer Endpunkt.

### Hinzugefügt

- **B4 (Rest) — Alarm-Zustellung im System-Tab sichtbar.** Die Daten lagen seit
  0.15.0 in `/api/v1/health` → `notify`, waren aber nur per API-Abruf lesbar.
  Neu: eine Kachel „Alarm-Zustellung · Push aufs Handy“ zwischen
  Collector-Status und API-Explorer mit Badge („Nicht eingerichtet“ /
  „Eingerichtet“ / „Fehler gemeldet“), Klartextsatz, den offenen Error-Codes
  als Chips (Tooltip = `problem(code)`) sowie „Zuletzt gemeldet“ und „Zuletzt
  Entwarnung“ in Berliner Zeit. Ohne konfigurierten Webhook steht dort die
  Tatsache, nicht ein Fehler: „Keine Push-Zustellung eingerichtet — Alarme
  stehen nur hier in der GUI“ plus Einrichtungshinweis auf
  `TANKAPP_NTFY_URL`/[docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md). Die Texte sind reine
  Funktionen in `web/src/data.ts` (`notifyTone`, `notifyStatusLine`,
  `notifyLastLine`) und in `web/src/notify.test.ts` getestet, damit kein Panel
  eine eigene Formulierung erfindet. Serverseitig kam dafür genau ein Feld
  dazu: `notify.last_sent_at` (jüngster Zeitstempel einer zugestellten
  Fehlermeldung) — die Webhook-URL bleibt wie bisher außen vor.
- **F3 (Rest) — Microcopy-Regelwerk** [docs/produkt/MICROCOPY.md](../produkt/MICROCOPY.md),
  eine Seite, verlinkt aus [docs/README.md](../README.md), der Repo-`README`
  und [AGENTS.md](../../AGENTS.md): Tonfall („ehrlich, knapp, handlungsleitend“, mit
  Ja/Nein-Tabelle), Anführungszeichen und Sonderzeichen (`„…“`, `—` vs. `–`,
  `·`, `…`), Zahlen/Einheiten (**Regel: Niveaus in €/L, Differenzen in ct/L**,
  Uhrzeiten immer Europe/Berlin, Formatter statt `toFixed`), Benennungen
  (Station, Beleg, Modell-Update, Alltag/Werkstatt/System), Muster für Leer-,
  Lade- und Fehlerzustände sowie die Liste dessen, was nie im Text steht
  (erfundene Zahlen, Pfade, Tokens, Koordinaten). Dazu ein Ratchet-Test
  `web/src/microcopy.test.ts`: paarige `„…“` je Datei, kein verirrtes `”`,
  keine HTML-Entities für Anführungszeichen — und die Doku-Verlinkung selbst.

### Geändert

- **B14 — `docs/analysis/` → `data/analysis/`.** Das gitignored
  Ausgabeverzeichnis der Selektion (aktives `polling.json`, Berichte,
  Abbildungen) lag als Datenverzeichnis mitten in der Dokumentation. Neuer
  Default ist `data/analysis/` — für `app/config.py`, `tankapp.py`, alle
  CLI-Defaults in `data-tools/` (`collect_prices`, `upload_influx`,
  `export_influx`, `swap_stations`, `discover_stations`, `run_pipeline`),
  `analysis/*`, `ops/nas/preflight.sh`, die Meta-Suchpfade der RP2-Fallback-GUI
  und die gesamte Doku. **Kein stiller Umzug privater Daten:** Die neuen
  Helfer `analysis_dir`/`analysis_path`/`active_polling` in
  `data-tools/polling_plan.py` benutzen weiter den alten Pfad, solange nur
  dieser existiert, und melden das einmal je Prozess auf stderr („neuer Ort ist
  …, von Hand verschieben“); `preflight.sh` gibt dieselbe Warnung aus. Ein
  bestehender Pi läuft nach dem Update unverändert weiter. `.gitignore`
  ignoriert beide Pfade. Test: `tests/test_analysis_path.py`.

## [0.15.0] – 2026-09-12

Backlog-Runde direkt nach dem Heatmap-P0 — alles, was **ohne Live-Daten und
ohne Produktentscheidung** fertig werden konnte: Alarme kommen aufs Handy (B4),
die Umweg-Ökonomie ist property-getestet (D3), die Werkstatt spricht im
Primärtext Deutsch (F2), und alle Panels teilen sich einen Fehler-Zustand mit
einem Knopf (C6-Teil). Kein P0, keine neue Datenquelle, keine Logikänderung an
bestehenden Rechnungen.

### Hinzugefügt

- **B4 — Alarm-Zustellung über ntfy** (`app/notify.py`, neu): Wer die GUI nicht
  offen hat, bekommt Alarme mit `severity: "error"` aufs Handy — ein Webhook,
  konfiguriert über `TANKAPP_NTFY_URL` (URL inklusive Topic), ohne
  `TANKAPP_NTFY_URL` bleibt alles wie bisher. Der Notifier läuft als
  Daemon-Thread in `serve()` und prüft alle 5 min (`NOTIFY_INTERVAL_S`) die
  bereits vorhandene Aggregation aus `app/alarms.py` — keine neue Prüfung, kein
  zusätzlicher InfluxDB- oder Netz-Zugriff. Gesendet werden **Zustandswechsel**,
  keine Dauerschleife: neuer Error-Code → eine Meldung mit allen offenen Codes
  (`priority: 4`, Ton/Vibration), derselbe Code nach `NOTIFY_REPEAT_S` = 6 h
  immer noch offen → **eine** Erinnerung, alle Errors weg → einmal „wieder
  betriebsbereit“ (`priority: 2`). Verschwinden einzelne Codes, während andere
  bleiben, wird der Zustand still nachgezogen; `severity: "warn"` wird bewusst
  nie gepusht (Warnungen bleiben im Header-Punkt). Datenschutz: Im Text stehen
  nur die stabilen Codes, ihre deutschen Klartexte aus `app/alarms.py` und die
  App-Version — keine Preise, keine Stationen, keine Koordinaten, keine Pfade,
  keine Zugangsdaten; Fehlermeldungen werden über `app/errors.redact`/
  `public_detail` bereinigt, bevor sie auf stderr landen. Zustellung
  fehlgeschlagen → bereinigte Zeile, Zustand unverändert, der nächste Tick
  versucht es erneut; eine Ausnahme im Tick erreicht die Server-Schleife nicht.
  Der gemeldete Zustand liegt atomar geschrieben in
  `runtime/notify/state.json` (kaputte Datei = leer = Neustart), und
  `/api/v1/health` zeigt `notify` (`configured`, `open_errors`, `last_ok_at`).
  `ops/nas/app/compose.yml` reicht die Variable durch, Einrichtung und
  Verhalten stehen in
  [docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#alarm-zustellung-über-ntfy-b4). Offen
  bleibt die Anzeige im System-Tab der GUI (TODO B4).
- **D3 — Property-Tests der Umweg-Ökonomie**
  (`web/src/data.property.test.ts`, neu; `fast-check` als devDependency): Die
  Umweg-Rechnung ist seit 0.10.0 server-only (`app/route.py::evaluate_route`),
  die GUI rechnet über `detourEconomics`/`detourVerdict` in `data.ts` nach —
  beide Seiten hatten bisher nur Beispielwerte. Jetzt gelten Eigenschaften über
  300 Zufallsfälle je Eigenschaft (fester Seed, über `TANKAPP_FC_SEED`
  umstellbar; gegen mehrere Seeds geprüft): Identität
  `netto = brutto − sprit − zeit`, gezielter Umweg = 2× Wegkosten, Monotonie in
  Litern/km/Verbrauch/Geschwindigkeit/Zeitwert, `criticalCtPerL` als **exakter**
  Break-even (dort ist `netto = 0`), Grenzfälle `zeitwert = 0`, `km = 0`,
  `liter → ∞` (kritischer Preisabstand → 0), `liter = 0` und `v ≤ 0` (Boden bei
  1 km/h, keine Division durch null) sowie die `worth_it`-Schwellenlogik in
  Server-Form: monoton, exakte `≥`-Kanten, bei gleichen Schwellen nur
  `worth_it`/`not_worth_it`. Die Eingabebereiche sind auf die Produktgrenzen
  genagelt (0,40–5,00 €/L, 5–100 L, 0–100 km, 4–15 L/100 km, 0–50 €/h), damit
  die Tests reale Fälle und keine Zahlenfriedhöfe abdecken. Reiner Testzuwachs,
  kein Produktcode geändert.
- **C6-Teil — ein gemeinsamer Fehler-Zustand** (`web/src/components/LoadError.tsx`,
  neu): Bisher unterschieden sich die Panels im Fehlerfall — Spinner, nackter
  Text, nichts — und keiner bot einen Weg zurück. Jetzt gilt für alle dieselbe
  Karte: Klartext aus dem bestehenden Problem-Mapping (`problem(error_code)` in
  `data.ts`), darunter der Rohcode (`Code: influx_read_failed`) für eine
  eindeutige Meldung an den Betrieb, daneben **ein** `Erneut laden`-Knopf
  (er nutzt den vorhandenen gemeinsamen Refresh-Zähler `refreshNow()`, den alle
  `useResource`-Aufrufe als Abhängigkeit haben), `role="alert"` und eine schmale
  Variante für Inline-Boxen. Verdrahtet in sechs Panels: Empfehlung im Alltag,
  Tagesverlauf, Tankbelege, Preisverlauf, Modell-Ausblick, Collector-Status.
  Ohne Handler erscheint kein toter Knopf. Render-Test daneben
  (`LoadError.test.tsx`, 7 Fälle: bekannter/unbekannter Code, Transport-Fehler
  ohne Code, genau ein Knopf, eigenes Knopf-Label, kompakte Variante,
  Zusatz-Hinweis).

### Geändert

- **F2 — deutsche Primär-Labels in der Werkstatt**: Die Jargon-Stellen heißen
  jetzt deutsch, Formel und Fachwort stehen im `title`/Tooltip (der Glossar-Layer
  C7 bleibt offen): „Wahrscheinlichkeit für günstig“ statt „Cheap-Probability
  P(p ≤ Median)“ (Heatmap-Umschalter), „Ranking nach Preis-Abstand“ statt
  „δ̂ Ranking“, „Preis-Abstand ct/L“ statt „δ̂ ct/L“, „Ampel-Stärke“ statt
  „AV-Score“, „Prüfzeitraum“ statt „Out-of-Sample“ (Entscheidungs-Scoreboard),
  „Ø Mehrkosten“ statt „Ø Regret“, „Billigste Stunde“ statt „Billigste Std“,
  „q-Wert“ statt „q“, „95-%-KI“ statt „95%-KI“, „Sprungfreie Tage · MASE“ statt
  „MASE sprungfrei“, „95-%-Band-Trefferquote · PICP“ statt „95-%-Band PICP“,
  „Drift-Status · CUSUM“ statt „CUSUM Drift-Status“; der `aria-label`
  „Due-Prompt“ heißt für Screenreader „Rückmeldung nach Fensterende“ (derselbe
  Text wie die sichtbare Augenbraue der Box). Neu erklärt zusätzlich:
  „P behauptet“, „S>0 real“, „Warten“/„Jetzt“, „Regel-€“/„Orakel-€“ —
  Spalten, die bisher nur mit Vorwissen lesbar waren. Reine Textarbeit, keine
  Logik geändert; die e2e-Specs hängen an keinem der alten Labels.
- **C9-Rest — Anzeige formatiert jetzt überall de-DE**: Die 21 `toFixed`-Stellen
  in `Dashboard.tsx` sind auf den Formatter-Satz umgestellt (`euro`,
  `percentLabel`, `centPerLiter`): „Intervallqualität (7 Tage): 87,5 %“ statt
  „87.5 %“, `δ̂`/Bootstrap-KI/`q`-Wert/Ampel-Stärke im Ranking mit Komma
  („+1,23 ct“, „[-2,10, 0,40]“, „0,0547“), Kalibrierfehler in Prozentpunkten,
  MASE/PICP/CUSUM-Kacheln, tmpfs in MiB, `aria-valuetext` der ε-Schwelle (das
  `.replace(".", ",")` von Hand ist damit überflüssig) sowie die
  Standard-Achsen- und Tooltip-Formatierer in `LineChart`/`LabCharts`.
  SVG-Pfad-Koordinaten bleiben `toFixed` (keine Anzeige), ebenso die
  Vorbelegung der beiden Preis-Eingabefelder — die normalisieren jede Eingabe
  mit `commaToDot`, Vorbelegung und Getipptes müssen gleich aussehen (Kommentar
  im Code). Neu schützt `web/src/format-convention.test.ts` die Konvention als
  Ratchet: `toFixed`-Stellen werden je Datei gezählt, eine neue Anzeige-Stelle
  fällt mit einem Hinweis auf den Formatter-Satz auf — die ESLint-Regel aus dem
  TODO ist damit ersetzt.
- **F3-Teil — Tageszahlen ausgeschrieben**: „Brier (30 Tage)“ statt „Brier 30d“,
  „Intervallqualität (7 Tage)“ statt „(7 d)“, „Top-3-Trefferquote (30 Tage)“
  statt „(30 d)“. Das Microcopy-Regelwerk und die ct/L-€/L-Einheitlichkeit
  bleiben offen (F3/C9-Rest).

### Umgebaut

- **D1-Teil — geteilte UI-Bausteine** (`web/src/components/ui.tsx`, neu):
  `panel` (die Karten-Grundklasse), `Empty` (Leer-/Hinweis-Zustand), `Badge`
  (Ampel-Kapsel) und `Metric` (Kennzahlen-Karte mit Pflicht-Erklärzeile,
  Tooltip am i-Symbol — per `tabindex`/`role` auch mit der Tastatur erreichbar —
  und Zusatz-Hinweis) waren lokale Funktionen in `Dashboard.tsx` und sind jetzt
  ein eigenes Modul mit Render-Test (`ui.test.tsx`, 6 Fälle). Damit haben die
  künftigen Views (`views/Daily.tsx`, `views/Statistics.tsx`, `views/System.tsx`)
  eine gemeinsame Basis, statt dass jede View eigene Karten baut; `Dashboard.tsx` sinkt
  auf 4 098 Zeilen. Verhalten unverändert — reine Umlagerung plus Test. Der
  Views-Schnitt selbst bleibt offen: Die drei Tabs teilen sich ~100
  `useState`/`useResource`-Aufrufe in einer Komponente, vorher ist zu
  entscheiden, ob gemeinsamer Zustand per Props oder Context wandert.

## [0.14.0] – 2026-09-12

Heatmap-Ehrlichkeit — der erste P0 aus echtem Tracking-Betrieb. Gemeldet war
„Typisch am günstigsten: Di 06–08 Uhr — 100 % Chance günstig. Wie kann es sein?
06–08 taucht da gar nicht auf“ plus die Frage „Zahlen verlorengegangen? Seit
Dienstag wird getrackt“. Beides gegen den Code geprüft: Die Zahlen waren nicht
weg (das Fenster ist 6 Wochen, der Bestand 4 Tage), aber die Heatmap hat es
nicht gesagt — und die „günstigste Stunde“ war tatsächlich nicht
wiederzufinden. Drei Ursachen, drei Korrekturen: Label-Semantik, Gleichstand,
Stichprobe der Vergleichs-Basis.

### Behoben

- **P0 — „günstigste Stunde“ im Raster nicht wiederfindbar**: Eine
  Heatmap-Spalte ist genau **eine** Stunde (06 = 06:00–06:59 Uhr), das Label
  nannte aber ein Zweistundenfenster (`blockLabel` → „06–08 Uhr“). Gesucht
  wurden die Spalten 06/07/08, gemeint war Spalte 06; im Niveau-Modus
  („17–19 Uhr“) lag die dritte Stunde sogar auf „·“ (zu wenig Daten), das
  genannte Fenster existierte also stellenweise gar nicht. Neu: `hourBucketLabel`
  nennt den Kasten „06–07 Uhr“, die Erklärzeile sagt zusätzlich, dass eine
  Spalte eine Stunde ist.
- **P0 — Gleichstand wurde verschwiegen**: Lagen zwölf Zellen gleichauf
  (Di 06–17 Uhr je 100 %), nannte der Fazit-Satz die Stunde, die die Schleife
  zufällig zuerst als besser sah — „06–08 Uhr“ war damit willkürlich. Neu
  werden alle gleichauf liegenden Stunden gesammelt, zu Bereichen gebündelt
  (`hourRunsOf`/`hourRunsLabel`) und genannt: „Di 06–18 Uhr — 100 % der Preise
  unter dem Median derselben Stunde, 12 Stunden gleichauf“. Lange Aufzählungen
  kürzen für die schmale Tabellenspalte („06–07 und 12–13 Uhr (+2 weitere)“),
  die volle Liste steht im `title`. Gleichstand ist der Normalfall, nicht die
  Ausnahme: Gerundet wird serverseitig auf 0,1 % bzw. 0,001 €/L, die
  Toleranz (`HEATMAP_TIE_EPS`) folgt dem.
- **P0 — „100 % günstig“ aus dünner Vergleichs-Basis**: Vier Tage Bestand
  reichten für 100 % über zwölf Stunden, weil der Stunden-Median selbst nur 16
  Preise trug (Di 8 günstige, Mi–Sa je 2 teurere) — jeder Dienstagspreis lag
  unter einer Referenz, die kaum Daten hatte. Die Zelle war formal belastbar
  (n = 9 ≥ 8), die **Referenz** war es nicht. `build_heatmap` liefert deshalb
  `reference_counts` (Stichprobe der Vergleichs-Basis je Zelle: mit Station der
  Stadtmedian derselben Zelle, bei `basis=hour` der Spalten-Median, bei
  `basis=overall` der Gesamtmedian; `null` für `kind=level`, das keine Basis
  hat). Die GUI kennzeichnet solche Stunden als „dünn“ und nimmt die Empfehlung
  zurück: statt „Typisch am günstigsten“ steht „Noch keine belastbare
  ‚günstigste Stunde‘ … Vergleichs-Basis n=16, Mindestmaß 30 — Mechanik, keine
  Empfehlung“. Der Zellwert bleibt unverändert sichtbar, nur die Deutung wird
  ehrlich. Schwelle `MIN_HEATMAP_REFERENCE = 30` — im Dauerbetrieb (6 Wochen ×
  5-Minuten-Takt × 18 Stationen) mühelos erfüllt, sie beißt nur in der
  Anlaufphase. Fehlt das Feld (alte API, `kind=level`), gilt die Basis als
  unbekannt, nicht als dünn.
- **`points`/`stations` zählten zu viel**: Beide nannten alle gelieferten
  Punkte, auch geschlossene Meldungen und Preise `null`/`NaN`, die in keine
  Zelle flossen. Gezählt werden jetzt nur die Preise, die wirklich verwendet
  wurden — dieselbe Zahl, die auch `range_from`/`range_to` begrenzen.

### Hinzugefügt

- **Datenreichweite im Heatmap-Panel** (P0, Teil von C6 „Reichweite der Daten
  je Panel“): `range_from`/`range_to` im Payload (ISO-8601 UTC, echte Grenzen
  der verwendeten Preise) und darunter die Zeile „Datenreichweite: 12.345
  Preise von 18 Stationen · Di 08.09. 05:10 – Sa 12.09. 07:55 Uhr“. Ist das
  Fenster größer als der Bestand, folgt amber der Grund für leere Zeilen:
  „Fenster 42 Tage (6 Wochen), Bestand aber nur 5 Tage — Di 08.09. 05:10 –
  Sa 12.09. 07:55 Uhr. Wochentage, die in dieser Zeit nicht vorkamen, bleiben
  leer: Das sind fehlende Tage, kein Datenverlust.“ Ohne `range_*` (alte API)
  bleibt die Zeile weg, statt ein Datum zu raten.
- **C9-Teil — Formatter-Satz in `web/src/data.ts`** mit vitest-Schutz:
  `euroPerLiter` (€/L, 3 Stellen), `centPerLiter` (ct/L, 1 Stelle),
  `euroToCentPerLiter`, `percentLabel`, `countLabel` (Tausenderpunkt),
  `hourRangeLabel` („18–20 Uhr“) und die Heatmap-Helfer `hourBucketLabel`,
  `hourRunsOf`, `hourRunsLabel`. Die Heatmap ist als erstes Panel umgestellt:
  „2,219 €/L“ statt „2.219“ (der Punkt las sich als Tausender-Trennzeichen) und
  „100 %“ statt „100%“. Die übrigen Panels folgen panelweise (C9-Rest).
- **Heatmap-Logik als reine Funktionen** (D1-Muster): `heatmapDaySummaries`,
  `heatmapBestDay`, `heatmapCellOk`, `heatmapCellCount`, `heatmapReferenceCount`,
  `heatmapCoverage`, `heatmapCoverageNote`, `heatmapRangeLabel`,
  `heatmapSampleLabel` liegen in `data.ts`, `HeatmapGrid.tsx` rendert nur noch.
- **Render-Tests der Heatmap** (`web/src/components/HeatmapGrid.test.tsx`,
  `react-dom/server`): Der gemeldete Befund ist als Fixture nachgebaut (Di
  06–17 Uhr 100 %, dünne Basis, Bestand seit Dienstag) und prüft das echte
  Markup — „06–08 Uhr“ darf nicht mehr vorkommen, „06–18 Uhr“,
  „12 Stunden gleichauf“, „n=16“, „dünn“ und „kein Datenverlust“ müssen. Dazu
  `tests/test_b3.py::test_heatmap_reports_reach_and_reference_sample` für
  Reichweite, Referenz-Zähler und die drei Basen (inkl. HTTP-Pfad).

### Geändert

- **Fazit-Satz trennt Stundenwert und Tagesmedian**: Vorher stand beim Niveau
  „Di 17–19 Uhr — Median 2.219 €/L“ direkt unter einer Zeile, deren
  Median-Spalte 2.239 zeigte — zwei „Mediane“ ohne Unterschied. Neu: „Di
  17–18 Uhr — 2,219 €/L in dieser Stunde (Tagesmedian 2,239 €/L)“.
- **Tabellen-`title` erklären statt raten lassen**: Stundenkopf („06–07 Uhr“),
  Median-Spalte (was hier der Median von was ist), Tagesname (n belastbare von
  24 Stunden) und die günstigste Stunde (Gleichstand, kleinste
  Zellen-Stichprobe, Vergleichs-Basis) haben Tooltips; die Zellen-Tooltips
  nutzen dieselben Formatter wie der sichtbare Text.

## [0.13.0] – 2026-09-12

Kalibrierte Quick-Wins-Runde: der letzte P0 (Feedback-Store-Versionierung),
die Schreib-Härtung, der messbare Teil der HTTP-Effizienz, der echte
A11y-Rest und der erste Dashboard-Schnitt. Alle Befunde vorher gegen den
Code geprüft — der 0.11-Kandidat „Fokus-Ring: zwei CSS-Zeilen“ stellte sich
als erledigt heraus; die echte Lücke war die `outline-none`-Überschreibung.

### Hinzugefügt

- **B2 — Schema-Version & Migration des Feedback-Stores** (P0):
  `runtime/feedback/store.json` trägt `schema_version`; Altbestände ohne
  Feld gelten als Version 1 und werden beim Laden migriert (je Sprung eine
  Funktion in `app/feedback.py::_STORE_MIGRATIONS`), gespeichert wird die
  migrierte Fassung beim nächsten Schreibvorgang. Damit brechen künftige
  Feldsprunge (Storno, `tanked_at`, `price_source` …) Altbestände nicht mehr
  still. Ein Store aus einer *neueren* Version wird mit
  `StoreSchemaTooNew` (503-Familie) abgelehnt, statt ihn still zu
  überschreiben. Tests inkl. „alter 0.10-Store → neuer Code“;
  Doku-Absatz in [docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#schema-version-des-feedback-stores-b2).
- **A6 — Share-URL**: `?city=…&fuel=…&station_id=…&liters=…&weeks=…&basis=…`
  wird beim Start in die Ansicht übernommen (einmalig, vor den
  localStorage-Preferences) — nötig spätestens seit `heatmapWeeks`/
  `heatmapBasis` echte Preferences sind, sonst restoren geteilte Ansichten
  falsch. Neu: Teilen-Knopf im Header — schreibt die aktuelle Sicht per
  `replaceState` in die Adresszeile und kopiert den Link (mit Fallback-Hinweis,
  wenn der Browser keine Zwischenablage erlaubt). Parameter-Reader und
  Builder sind reine Funktionen (`readShareParams`/`shareQuery`), ungetestete
  oder feindliche Parameter fallen still auf die Defaults zurück.
- **B5 — Schreib-Härtung**: `tanked_at` (optional, ISO-8601) wird jetzt auf
  ein Plausibilitätsfenster geprüft (≤ 90 Tage zurück = Retention, ≤ 15 min
  Zukunft = Uhrversatz), sonst `400 invalid_tanked_at` — vorher wurde jede
  Angabe ungeprüft gespeichert (1970/2100 inklusive). Freitext-Caps:
  `station_name` 120, `source` 40 Zeichen. Dazu ein **getrenntes
  Schreib-Budget** (20/min je Client-IP, rollende Minute) ausschließlich für
  die Ledger-Endpunkte (`POST /fills`, `POST …/intent` + `outcome`-Alias,
  `DELETE /fills/{id}`) mit `429 write_rate_limited` + `Retry-After: 60`;
  Lesen bleibt uneingeschränkt (0.12.0-Beschluss), Heartbeat/Knopf/Webhook
  zählen nicht mit.
- **B7 (Teil) — HTTP-Effizienz**: JSON-Antworten ab 512 Byte werden mit
  `Content-Encoding: gzip` ausgeliefert (immer `Vary: Accept-Encoding`); die
  semi-statischen Endpunkte `heatmap` und `last_forecasts` antworten mit
  `Cache-Control: public, max-age=900` — Fehler und alles Live-Pollbare
  bleiben `no-store`. Overview-Endpunkt und Poll-Bündelung bleiben offen
  (B7-Rest).

### Geändert

- **C5 (Rest)** — die A11y-Lüge aus 0.11 geschlossen: Die
  `outline-none`-Klassen (die den globalen `:focus-visible`-Ring an genau
  den Feldern überschrieben, die 0.11 angefasst hat) sind entfernt — der
  Ring gilt jetzt durchgängig. Alle Diagramme (`LineChart`, `LabLineChart`,
  `HistogramBars`, `DeltaBars`, `CalibChart`) sind `role="img"` **mit**
  `aria-describedby`-Textfassung (`<desc>` + optionales
  `ariaDescription`-Prop mit echten Inhaltsbeschreibungen je Einsatzort).
- **D1 (erster Schnitt)** — `PrecisionSlider`, `HeatmapGrid` und
  `ApiExplorer` sind aus `Dashboard.tsx` nach `web/src/components/`
  ausgelagert (−~420 Zeilen); der View-Schnitt bleibt offen (TODO D1).

## [0.12.0] – 2026-09-12

Nutzer-Feedback-Runde (11 Punkte): Alltag und Werkstatt neu geordnet, Anker
12:00 konfigurierbar, Archiv-Lückenfüllung, belastbare Heatmaps, Rate-Limit
entfernt.

### Hinzugefügt

- **„Tanken erfassen“** im Alltag (Sektion 2): Beleg jederzeit buchen (Station,
  Liter, Preis) — daneben die Tank-Bilanz; zusätzlich zur Due-Prompt- und
  Verlaufs-Erfassung.
- **Archiv-Lückenfüllung** (`app/gapfill.py`, Job-Phase „gapfill“): geschlossene
  Polling-Lücken vergangener Tage (z. B. gestern 12–13 Uhr) werden automatisch
  mit echten Tankerkönig-Archiv-Ereignissen geschlossen — nur Lückenfenster,
  nur Vergangenheit, Live behält per Engine-Dedup immer Vorrang; Ergebnis als
  `gapfill_quality` in der Publikation. Details:
  [docs/betrieb/BETRIEB.md](../betrieb/BETRIEB.md#polling-lücken-werden-automatisch-aus-dem-archiv-geschlossen).
- **`TANKAPP_DECISION_HOUR`** (Default 12, Engine-CLI `--decision-hour`):
  Der Schicht-A-Anker ist konfigurierbar und fließt in Backtest-Report
  (`decisionHour`), Werkstatt-Texte und Labor-Diagramm ein.
- **Advice-Ledger zählt ehrlich**: `snapshots_total`, `n_pending`
  (noch laufende Empfehlungen), `n_void_all`; M7-Kachel mit Warten/Jetzt/
  Woanders-Erklärung „pro Empfehlung, nicht pro Tag“.
- **Heatmap-Stichprobe**: Antwort liefert `counts` (7×24) je Zelle.

### Geändert

- **Alltag neu geordnet** (7 nummerierte Sektionen): 1 Empfehlung (+ schmale
  Vertrauens-Zeile statt Doppel-Karten), 2 Tanken, 3 Kosten, 4 Heute,
  5 Stationen, 6 Umweg, 7 Belege.
- **Werkstatt in 3 Fragegruppen**: A „Taugt das Modell?“ (Scoreboard,
  Kalibrierung), B „Warum empfiehlt es das?“ (Regel-Slider, Historie, Labor),
  C „Was zeigen die Daten?“ (Heatmaps, Ranking) — alle Funktionen bleiben.
- **Schicht-A-Anker 08:00 → 12:00**: Anhebungen gibt es nur mittags
  (12-Uhr-Regel) — erst um 12 Uhr weiß der hypothetische Entscheid, ob es
  heute teurer wurde.
- **Vergleichsstation** ist Default die nächste frische Station (statt der
  billigsten); ist die Auswahl selbst die billigste, zeigt die Differenz die
  Spanne zur teuersten („Teuerste statt billigste“ statt 0,00 €).
- **Heatmaps belastbar**: Zellen unter 8 Preisen (·) und Tages-Zeilen unter
  3 belastbaren Zellen bleiben leer — kein 100-%-Artefakt aus Nacht-Preisen.
- **Kalibrierungs- und Übergangs-Texte neu gefasst** („Stimmen die
  Prozentzahlen?“, „Freigabe 1/2 von 2“), Diagrammachsen ohne Jargon.
- **`nas-up` räumt auf**: `docker image prune -f` nach `compose up`.

### Entfernt

- **App-weites Rate-Limit ersatzlos gestrichen** (LAN-only): `app/ratelimit.py`
  gelöscht, `TANKAPP_API_KEYS`/`TANKAPP_RATE_*`, `X-RateLimit-*`-Header und
  `429` + `rate_limited` entfernt. Unberührt: Tankerkönig-429-Backoff des
  Collectors und `TANKAPP_WEBHOOK_TOKEN`.

## [0.11.0] – 2026-09-12

> Quick-Wins 0.11 komplett umgesetzt (7 von 7): ehrliche Beleg-Eingabe,
> wählbarer Heatmap-Zeitraum, präzise Slider, faire Cheap-Prob-Basis,
> begrenztes RP2-Journal. Baut auf **0.10.1** auf (Collector-Herzschlag lesbar,
> `export_influx.query_raw`).

### Hinzugefügt

- **B12** Heatmap-Vergleichs-Basis für die Cheap-Probability **ohne** Station:
  `GET /api/v1/heatmap?...&basis=hour` rechnet jede Zelle gegen den Median
  **derselben Stunde** (Spalten-Basis) statt gegen den Gesamtmedian — damit ist
  der Tagesgang herausgerechnet und die Wochentags-Zeilen sind vergleichbar.
  API-Default bleibt `overall` (bestehende Aufrufe ändern sich nicht), die GUI
  schaltet ohne Station auf `hour` und erklärt die Wahl; mit gewählter Station
  ist der Umschalter deaktiviert (dort vergleicht die Heatmap ohnehin je Zelle).
  Begründung und Grenzen: [docs/referenz/ANALYSE.md](../referenz/ANALYSE.md#cheap-probability).
- **G2** Journal-Cap für die RP2-Dienste: Drop-in-Beispiel
  `rp2/journald.conf.d/50-tankapp-journal.conf` (`SystemMaxUse=50M`,
  `SystemMaxFileSize=10M`) + `journalctl --vacuum-size=50M` als
  Wartungsschritt; Anleitung in [docs/betrieb/RP2.md](../betrieb/RP2.md#journal-gr%C3%B6%C3%9Fe-begrenzen-sd-karte-schonen).
- **E5** Heatmap-Zeitraum wählbar: Wochen-Select **4/6/12** (Default 6) neben
  „Heatmap Art“; die `heatmapWeeks`-Preference hatte bisher keinen Eingabeweg.
- **E6** Slider mit Begleit-Zahlenfeld: Verbrauch `step=0,5`, Tankmenge
  `step=1`, Zeitwert `step=0,5` — das Feld daneben nimmt exakte Werte
  (6,3 L/100 km) mit Komma oder Punkt und klemmt in den Bereich des Sliders;
  `aria-valuetext` bleibt (in €/h, L/100 km, km/h).
- **B13** Build-Commit im Docker-Image (bereits vor diesem Stand umgesetzt, hier
  erstmals dokumentiert): `tankapp.py nas-up` setzt `TANKAPP_BUILD_COMMIT` als
  Build-Arg + Env, `compose.yml`/`Dockerfile` übernehmen ihn, `/health` liefert
  damit `commit` statt `null`.

### Geändert

- **E3** Beleg-Eingabe ehrlich: Liter und Preis prüfen **vor** dem Roundtrip
  gegen dieselben Grenzen wie der Server (5–100 L / 0,40–5,00 €/L); die Grenzen
  stehen gemeinsam in `web/src/data.ts::FILL_LIMITS`, der erlaubte Bereich steht
  als Hinweis am Feld. Bewusst **keine** `min`/`max`/`step`-Attribute: die
  Eingaben sind seit E2 Textfelder mit `inputMode="decimal"` (Komma!), bei denen
  diese Attribute wirkungslos wären — ein Effekt-Attribut ohne Wirkung wäre
  unehrlicher als die geprüfte Konstante.
- **E4** Beleg ohne Station: Button „Beleg buchen“ ist deaktiviert, solange
  keine Station gewählt ist (Hinweis „Station wählen“ + Name der gewählten
  Station im Dialog). Die GUI schickt nicht länger `station_id: "custom"`, das
  der Server nur mit `unknown_station` ablehnen konnte.
- **E7** API-Explorer: „day (Beispiel)“ gibt es nur noch mit gewählter Station —
  sonst grauer, deaktivierter Knopf mit Hinweis „erst Station wählen“ statt eines
  Aufrufs mit leerem `station_id`. Die Heatmap-Beispiele nutzen Bauanleitung und
  Wochenwahl der Tabs (`heatmapPath`).
- **D1-Vorbereitung, Testbarkeit:** Heatmap-URL-Bau (`heatmapPath`),
  Beleg-Vorprüfung (`checkFillDraft`) und Slider-Commit (`sliderCommit`) liegen
  als reine Funktionen in `web/src/data.ts` und sind dort von vitest abgedeckt.

## [0.10.1] – 2026-09-12

### Behoben

- **B3.11** Collector-Herzschlag lesbar: `GET /api/v1/collector/status` las das
  Measurement `collector_status` mit dem Preis-Schema (`station`/`status` als
  Pflichtspalten) und verwarf die `_field`/`_value`-Antwort deshalb als
  „Unerwartetes InfluxDB-CSV-Format“ — `influx_read_failed`/`ExportError`, obwohl
  der Pi-Uploader den Herzschlag korrekt liefert. Ein generischer Leseweg
  (`export_influx.query_raw`, nur `_time` als Pflichtspalte) liest solche
  Messungen jetzt als rohe Zeilen; die credential-freie `ExportError`-Meldung
  steht zusätzlich in `message` des Status-Endpunkts.

## [0.10.0] – 2026-09-12

> Alle 14 Quick Wins gehören zu 0.10 – B6/H1 (server-only Umweg) wurde in 0.10.0 konsolidiert.

### Hinzugefügt

- **A3** Beleg-Storno: `DELETE /api/v1/fills/{id}` setzt `voided`-Flag statt zu
  löschen, mit Audit-Spur; stornierte Belege zählen nicht mehr in Wallet-Bilanz
  und w(h)-Profil. GUI: Tankbelege-Verlauf im Alltag mit „Stornieren“-Knopf.
- **A6** CSV-Export der eigenen Tankbelege: `GET /api/v1/fills.csv` + Download
  im System-Tab.
- **B1** Backup der Laufzeitdaten: `ops/nas/backup.sh` + Restore-Absatz in
  docs/betrieb/BETRIEB.md.
- **B4** Aggregierter Alarm-Block `alarms[]` in `GET /api/v1/health` + roter/
  gelber/grüner Punkt im Header.
- **B6/H1** Umweg server-only: Server liefert `detour_km_est`, `dist_mode`,
  `verdict`/`worth_it` + Schwellen `thresholds.active.elsewhere_net_eur`/
  `elsewhere_borderline_eur` (M7-tunebar, Bounds 0,25–1,0 €); GUI zeigt
  ausschließlich Server-Werte, entfernt `haversineKm*CIRCUITY`-Eigenrechnung und
  1,50/0,50-Konstanten in `data.ts`/`Dashboard.tsx`; `route/evaluate` liefert
  `thresholds.active` + `verdict`.
- **B9** App-Version + Commit-Hash in `/health` (app/version.py) + Anzeige im
  Footer.
- **C1** Geführte Einrichtungs-Checkliste im System-Tab (Status aus vorhandenen
  Endpunkten).
- **A7** M7-Fortschritts-Kachel im System-Tab (n/100 Empfehlungen, Brier gegen
  Ziel < 0,25).
- **C10** Heatmap: Tages-Zusammenfassung (Median + günstigste Stunde je Tag),
  Hervorhebung der heutigen Zeile, Fazit-Satz + Erklärzeile.
- **Doku-Umbau:** alle Dokumente in `docs/`, Index `docs/README.md`; Modul-READMEs
  eingezogen; Archiv `docs/archiv/` mit Legende; `docs/betrieb/BETRIEB.md`/`RP2.md`
  gerettet; Link-Test ausgeweitet auf alle Markdowns inkl. Anker.

### Geändert

- **F1** Tab „Statistik“ → „Werkstatt“ (inkl. Sekundär-Texte und Doku-Verweise).
- **E2** Beleg-Dialog: Dezimaleingabe mit Komma (`inputMode="decimal"`, String-
  State, `,`→`.`-Normalisierung), Sofort-Validierung am Feld.
- **C5** Ampel-Chip mit Symbol (▲/▼/●/→) zusätzlich zur Farbe; Slider mit
  `aria-valuetext` (€, L/100 km, km/h, €/h).
- **G1** `rp2/cache_forecasts.py`: `cache.log` wächst nicht mehr unbegrenzt
  (1-MB-Ring, ältere Hälfte wird verworfen).
- **Dokumentation an einem Ort:** Verweise in Python-Docstrings, CLI-Hilfen,
  `AGENTS.md`, `.github/dependabot.yml` und übrigen Dokumenten nachgezogen.
- **Inhalte auf Stand 0.10.x gebracht:** `docs/referenz/API.md`, `docs/betrieb/INSTALL.md`,
  `docs/referenz/ANALYSE.md`, `docs/architektur/ARCHITEKTUR.md`, `docs/planung/LUECKEN.md`, `README.md`,
  `docs/planung/TODO.md`.
