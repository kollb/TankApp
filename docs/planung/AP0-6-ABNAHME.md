# AP 0–6 — Umsetzung und Abnahme

Stand: 2026-12-25  
Branch: `arena/e71949dd-tankapp`, Basis: `a6ddfe6` (TankApp 0.92.2).

## Inhaltsverzeichnis

- [AP 0 — Read-only Reliability-Diagnose](#ap-0--read-only-reliability-diagnose)
- [AP 1 — Eine Ereignisfunktion für P und Abrechnung](#ap-1--eine-ereignisfunktion-für-p-und-abrechnung)
- [AP 2 — Vier Entscheidungszeiten, ein Fit je Tag](#ap-2--vier-entscheidungszeiten-ein-fit-je-tag)
- [AP 3 — Grauzone nur im Schatten](#ap-3--grauzone-nur-im-schatten)
- [AP 4 — `price_step` endet mit dem gemessenen Niveau](#ap-4--price_step-endet-mit-dem-gemessenen-niveau)
- [AP 5 — Absolute PICP-Untergrenze](#ap-5--absolute-picp-untergrenze)
- [AP 6 — Punktschätzer und Intervall aus derselben Statistik](#ap-6--punktschätzer-und-intervall-aus-derselben-statistik)
- [Verifikation](#verifikation)
- [Offene operative Nachweise](#offene-operative-nachweise)

## Daten- und Nachweisgrenze

Die Tests verwenden synthetische Daten und temporäre Laufzeitverzeichnisse. Sie
belegen die Implementierung und ihre Regressionen, nicht die Güte eines
produktiven Modells. In dieser Umgebung stehen weder NAS-Laufzeitdaten noch ein
genuiner Produktiv-Kalibrierungslauf zur Verfügung. Es wurde kein echter
24-h-Backfill und keine produktive Reliability-Messung als bestanden
ausgewiesen.

## AP 0 — Read-only Reliability-Diagnose

`data-tools/diagnose_reliability.py` liest `runtime/feedback/store.json`
direkt und ohne den schreibenden Quarantäne-Pfad von `app.feedback.load_store`.
Die Diagnose bündelt Live- und Replay-Settlements, filtert nach Fuel,
Kalibrierungsmodus, Entscheidungsvertrag und optional Regime und erzeugt
Aktion-/P-Bins, Bias, Brier-Werte sowie Detailauszüge. Sie schreibt standardmäßig
nur nach stdout; `--json` ist optional.

Die gemeinsame 12-Uhr-Diagnose liegt in `engine/models.py`:
`_law_rise_mask`, `law_rise_diagnostic` und `law_rise_events` werden von Fit und
Offline-Diagnose gemeinsam benutzt. Der Zähler liest die Rohbeobachtung
(`price_raw`, sofern vorhanden) und prüft die tatsächlichen Beobachtungszeiten;
der Hampel-Filter des Trainings verändert diesen retrospektiven Zähler nicht.

`tests/test_diagnose_reliability.py` deckt Kohorten-/Live-/Replay-Zählung,
Bins und Details, die 12-Uhr-Regel, den read-only Main-Lauf und einen fehlenden
Store ab. Der Main-Test prüft ausdrücklich, dass unter `runtime/feedback/`
nur `store.json` liegt; es entsteht keine Quarantäne- oder Protokolldatei.

Für einen späteren NAS-Lauf ist der Befehl bewusst read-only:

```bash
docker exec "$(docker ps -q -f label=com.docker.compose.project=tankapp-web -f label=com.docker.compose.service=app)" python3 /app/data-tools/diagnose_reliability.py --runtime /data/runtime --fuel e10 --calibration-mode raw --decision-contract decision-v2-sliding-60m --history-csv /data/runtime/training/e10.csv.gz
```

Der History-Export ist optional. Ohne ihn werden die Ledger-Tabellen und die
veröffentlichten Regime-Aggregate ausgegeben; konkrete Sprungtage benötigen einen
lesbaren History-Export im Observations-Schema. Die NAS-Ausführung steht hier
noch aus und wird nicht als Produktionsnachweis behauptet.

## AP 1 — Eine Ereignisfunktion für P und Abrechnung

`app/decision_event.py::evaluate_decision_outcome` ist die gemeinsame
Zählregel für `wait` und `refuel_now`: Win = 1, exakt auf θ = 0,5 Credit,
Loss = 0. `app/pside.py::action_p_better` mittelt dieselbe Regel über die
Monte-Carlo-Fensterminima; `event_outcome` benutzt sie auch für die reale
Abrechnung. Dadurch sind beide Aktionen an der θ-Grenze exakte Komplemente,
ohne eine gerundete Komplementärwahrscheinlichkeit zu erfinden.

Das Settlement liest den beobachteten Rohpreis auf dem Verfügbarkeitsgrid.
Grid availability, frischer Carry, Schließbarrieren und das inklusive Fenster
`[start, end]` entsprechen der Engine. Der kausale Hampel-Filter gehört zur
Trainingsaufbereitung und ersetzt keine reale Abrechnungsbeobachtung.

Fehlende Statusangaben und `NaN` werden wie in der Engine als Altbestand
`open` behandelt. Ein ausdrücklich unbekannter Status bleibt dagegen eine
Barriere und erzeugt keinen Preis-Carry. Auch numerische Werte außerhalb der
Engine-Grenzen sowie boolesche Preise werden als Barriere gelesen. Live- und
Replay-Pfade haben dafür Regressionstests in `tests/test_decision_event.py`,
`tests/test_phase3_replay_evidence.py` und `tests/test_statistical_contract.py`.

## AP 2 — Vier Entscheidungszeiten, ein Fit je Tag

`app/replay.py::run_fold` führt pro Fold genau einen Refresh aus. Die späteren
Entscheidungszeiten 08/13/17/20 Uhr verwenden dieselbe Veröffentlichung und
derselbe Modellstand; sie benötigen keinen neuen Fit.

Der kalibrierte Replay-Zusatzbeweis erzeugt aus dem bereits geschriebenen
Modellartefakt eine flüchtige 24-h-Prognose mit der abgenommenen Kurve. Modell-
Identität, Origin/Training-Cutoff und Regime-Provenienz werden geprüft. Es gibt
weder einen zweiten Fit noch einen zweiten Publikations-Commit; der produktive
Veröffentlichungspfad bleibt unverändert.

Die Abrechnung verwendet pro Station ihre eigene Datenreichweite
(`observed_through`). Eine andere Station darf ein unvollständiges Fenster nicht
verlängern. Fehlende Status-spalten bleiben Legacy-`open`; unbekannte Status
sperren die Abrechnung, statt still als offen zu gelten.

Die Tests in `tests/test_statistical_contract.py` und
`tests/test_phase3_replay_evidence.py` prüfen unter anderem einmaligen Refresh,
Kausalität des Origins, mehrere Entscheidungszeiten, stationsabhängige
Coverage, status-masked Prognose-/Orakeltruth und die Paarung von Aktion,
Station, Fenster und Ergebnis. Auch ein numerischer Preis auf einer geschlossenen
oder unplausiblen Zeile wird nicht als reale Beobachtung gewertet. Der
Archiv-Adapter behält `status` und `fuel` beim Einlesen; numerische Werte auf
geschlossenen/unbekannten Zeilen und fremde Sorten werden nicht zu Preisen.
Ein fehlender, in der Zukunft liegender oder naiver `end_local`-Cutoff eines
Kandidaten wird für den kalibrierten Zusatzbeweis mit
`calibrated_candidate_cutoff_mismatch` abgelehnt.

## AP 3 — Grauzone nur im Schatten

Bei einer Grauzone wird keine Live-Empfehlung ausgespielt. Der reale
Ergebnismoment wird nur als Schattenfall bewertet und nicht als Gate-Stichprobe
gezählt. `app/feedback.py`, `app/replay.py` und die Labor-Diagnose trennen daher
`gray_zone` von nicht bewertbaren Fällen. Die Tests prüfen, dass ein
Grauzonenfall genau einmal im Schatten landet und keine Live-Empfehlung erzeugt.

## AP 4 — `price_step` endet mit dem gemessenen Niveau

`price_step` ist eine operative Sperre, keine weitere statistische
Reliability-Kennzahl. Die Backend-Regeln aus `app/gate_context.py` bleiben die
Quelle für den Zustand; der Labor-Checklist liest den konkreten Sperrgrund.

`web/src/features/lab/releaseGate.ts`, `ReleaseChecklist.tsx` und `LabPage.tsx`
unterscheiden:

- volle Freigabe nur bei vollständig grünen Nachweisen,
- statistische oder vorläufige Freigabe ohne vollständige operative Freigabe,
- aktive `price_step`-Pause, auch wenn der statistische Freigabestatus bereits
  gesetzt ist,
- unbekannte Nachweise als offen statt als erfüllt.

Der Countdown bezeichnet `release_ready` entsprechend als statistische
Freigabe. Die API-Typen und die Labor-Anzeige führen `delta_ew_ct` separat;
das `delta_ct`-Konfidenzintervall wird nicht an den EW-Punktschätzer gehängt.

## AP 5 — Absolute PICP-Untergrenze

`engine/calibration.py::MIN_CALIBRATED_PICP` ist eine absolute Untergrenze von
**0,90** für die kalibrierte 95-%-Abdeckung, unabhängig vom Lernumfang. Sie gilt
zusätzlich zum relativen Holdout-Vergleich und zu den übrigen Quantilen- und
Skill-Prüfungen bei `assess_candidate`.

Auch `candidate_accepted` und die Aktivierung gespeicherter Altartefakte verwenden
diese aktuelle konstante Regel. Ein im Artefakt gespeicherter Schwellenwert kann
die Untergrenze weder senken noch erhöhen; boolesche, nicht endliche oder
fehlende Abdeckungen werden nicht als Erfolg gewertet.

Die Tests in `tests/test_statistical_contract.py` prüfen eine abgelehnte 77-%-
Kurve trotz besserem Rohwert, die absolute Grenze für jeden Lernumfang und die
Nichtaktivierung älterer Kurven. Das ist ein synthetischer Vertrags-Test, kein
genuiner Kalibrierungsnachweis für Produktivdaten.

## AP 6 — Punktschätzer und Intervall aus derselben Statistik

Der klassische `delta_ct` bleibt der Median über die Zeitpunkte. Sein
`ci_lo`/`ci_hi` und die einseitigen p-/q-Werte kommen aus dem **ungewichteten
Tagesblock-Bootstrap** (B=2000) desselben Medians. Die Legacy-Konfiguration für
eine EW-Bootstrap-Halbwertszeit steuert nicht mehr das klassische Intervall.

`delta_ew_ct` ist ein separater EW-Median über Tages-δ̂ für das aktuelle Regime
und das Ranking. Für ihn wird kein EW-Konfidenzintervall und keine EW-p/q-Aussage
behauptet. Ein Perzentil-Bootstrap muss den Punktschätzer nicht strikt
enthalten; der Vertrag prüft stattdessen die tatsächlich verwendeten Ziehungen.

Beide Pfade (`engine/selection.py` und `analysis/station_selection.py`) sind
gleich gesetzt. `web/src/api/types.ts` typisiert `delta_ew_ct` optional, und das
Labor zeigt klassische Inferenz und EW-Ranking separat an. Die Referenzdokumente
`docs/referenz/ANALYSE.md` und `docs/referenz/API.md` beschreiben dieselbe
Trennung.

## Verifikation

Die folgenden Ergebnisse stammen aus den tatsächlich ausgeführten Läufen in
dieser Arbeitsumgebung:

| Prüfung | Ergebnis |
| --- | --- |
| `pytest -q tests/test_phase3_replay_evidence.py tests/test_decision_event.py tests/test_diagnose_reliability.py` | **38 passed**, 0 failed |
| `pytest -q tests/test_release_deadlock.py -k 'archive_polls_preserve_status_and_fuel_barriers or archive_events_become_point_in_time_polls or withdrawn_price_ends_the_archive_carry or live_polls_end_the_archive_part'` | **4 passed**, 125 deselected |
| `pytest -q tests/test_statistical_contract.py -k calibrated_replay_reuses_first_model` | **1 passed**, 39 deselected |
| `npm --prefix web test` (`vitest run src`) | **39 Dateien / 367 Tests passed** |
| `npm --prefix web run typecheck` (`tsc --noEmit`) | **clean** |
| `ruff check` und `ruff format --check` auf den geänderten Python-/Testdateien | **clean, 18 Dateien** |
| `py_compile` auf den geänderten Python-Modulen und `git diff --check` | **clean** |
| `pytest -q` (vollständiger Python-Lauf) | **2197 passed**, 0 failed; 5434 Warnungen (u. a. Pandas4-Deprecation) |

## Offene operative Nachweise

1. AP0 mit dem obigen One-Liner auf dem NAS ausführen und die Tabellen aus den
   echten Ledger-/Replay-Daten auswerten. Eine Produktionssteigung wird ohne
   diesen Lauf nicht behauptet.
2. Erst nach einem klar positiven Reliability-Verlauf den neuen 24-h-Backfill
   für den vorgesehenen Zeitraum starten. Ein echter Daten-Schnelllauf und ein
   echtes kalibriertes Produktivartefakt liegt in dieser Umgebung nicht vor.
