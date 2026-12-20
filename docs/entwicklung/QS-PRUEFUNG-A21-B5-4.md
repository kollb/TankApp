# QS-Prüfprotokoll A21-B5.4 — Replay-Evidenz und zweistufiges Gate

> Stand: 30.11.2026 · App-Version 0.81.0
> Zweck: Übergabe an eine **unabhängige** QS-Prüfung. Beschreibt Auftrag,
> Umsetzung, Abweichungen, durchgeführte Prüfungen und offene Grenzen — ohne
> Erfolgsversprechen. Alle Zeilenangaben beziehen sich auf Commit `6571622`;
> nachfolgende Änderungen können sie verschieben.

## Inhaltsverzeichnis

- [Auftrag](#auftrag)
- [Stand und Commits](#stand-und-commits)
- [Umsetzung je Baustein](#umsetzung-je-baustein)
- [Was die Nachprüfung geändert hat](#was-die-nachprüfung-geändert-hat)
- [Wie geprüft wurde](#wie-geprüft-wurde)
- [Was nicht geprüft wurde](#was-nicht-geprüft-wurde)
- [Prüfempfehlungen für QS](#prüfempfehlungen-für-qs)
- [Offene Grenzen](#offene-grenzen)

## Auftrag

Kalibrierung per historischem Replay ab 01.04.2026 sofort freischalten:

1. **AP1** Replay-Engine für die aktive Kohorte `e10 · raw ·
   decision-v1-sliding-60m` mit Modellvertrag
   `profile_ar2+day_pair=1+shared=1+bootstrap=regime_short`, strikt
   Point-in-Time; Ergebnisse in einen Calibration-/Outcome-Store mit
   `source="replay"`; das Gate zählt Live und Replay **gemeinsam**.
2. **AP2** Zweistufiges Gate: `n < 30` = `raw`, `30 ≤ n < 100` =
   `calibrated_early` (Isotonic + Conformal, PICP ≥ 90 %), `n ≥ 100` =
   `calibrated`; nach dem Replay automatisch `run_calibration`.
3. **AP3** `POST /api/lab/replay` mit `{"from_date": "2026-07-01"|"2026-04-01"}`,
   asynchron, Fortschritt 0–100 %, Labor-Knopf neben „Tagebis n = 100“.

Zusätzlich verlangt: prüfen, **warum** viele Tage `no_advice` liefern.

## Stand und Commits

Basis `4141171` (`main`), Branch `arena/bcebabc3-tankapp`, PR #281.

| Commit | Inhalt |
|---|---|
| `a169e8f` | Erster Stand: Replay-Job, Früh-Kalibrierung, zwei Stufen, Endpunkt, Labor-UI, Doku |
| `61bdcfe` | Nachprüfung: Gate-Messung, Label, Aufräumen, Endpunkt-Test, Formulierungen |
| `5f62aab`, `3f29328` | Labor-Markup ohne Layout-Sprung, Lighthouse-Budget mit lesbarer Ursache |
| `6571622` | Schriften per `preload` (CLS-Budget der Übersicht) |

Umfang: 35 Dateien, +3367/−52 Zeilen (`git diff --stat 4141171..6571622`, ohne dieses Protokoll).

## Umsetzung je Baustein

### AP1 — Replay als Evidenz

| Ort | Symbol | Aufgabe |
|---|---|---|
| `app/replay_job.py:74` | `validate_from_date` | Startdatum zwischen Bodenkante `2026-04-01` und gestern; sonst `ValueError` |
| `app/replay_job.py:99` | `replay_window` | Fenster `[from, to+1]` (Stop exklusiv) |
| `app/replay_job.py:129` | `day_origins` | genau ein Ursprung je lokalem Tag um `TANKAPP_DECISION_HOUR` |
| `app/replay_job.py:147` | `_scratch_settings` | Fold-Settings mit eigenem `data`/`archive` → `runtime` folgt als Property aus `data`, der Live-Bestand bleibt unberührt |
| `app/replay_job.py:162` | `load_dataset` | InfluxDB-Export in `runtime/replay/history_<fuel>.csv.gz`, gleiches Spaltenschema wie `load_holdout` |
| `app/replay_job.py:194` | `evidence_entry` | Replay-Zeile: `id` = `emitted_at|station|fuel`, `source="replay"`, Snapshot, Abrechnung |
| `app/replay_job.py:232` | `record_evidence` | idempotent in `store["replay"]`, zusätzlich Laufbericht in `runs`; Deckel 500 Zeilen / 50 Läufe |
| `app/replay_job.py:323` | `run_replay_job` | Schleife über Tage: Fold → Evidenz → Ablage → Kalibrierung; Fortschritt „Tag i/n“; Aufräumen je Fold |
| `app/replay.py` | `fold_evidence`, `run_fold` | Abrechnung mit θ = 1 ct/L und derselben Gleichstandsregel wie `_settle_one_snapshot`; Snapshot wird in-memory über `on_snapshot` mitgenommen (90-Tage-Retention lagert historische Tage beim Speichern aus) |
| `app/decide.py:1618` | `evaluate_decide(..., on_snapshot=…)` | Messhaken nach dem Ledger-Schreibvorgang; ein Fehler im Haken kippt die Antwort nicht |

**Warum `no_advice`:** Der Laufbericht zählt `skip_reasons` **und**
`decline_reasons` (`app/replay_job.py`, Zusammenfassung). Gemessen wird die
Tabellenaktion aus dem Ledger-Snapshot (`action`), nicht die durch M7
gesperrte Anzeige. Im Ersatzbestand schweigt die Tabelle wegen `quality_gate`
(Intervallquote außerhalb der Toleranz) — nicht wegen fehlender Daten.

### AP2 — Zweistufiges Gate

| Ort | Symbol | Aufgabe |
|---|---|---|
| `app/gate_context.py:116` | `gate_stage` | `raw` / `calibrated_early` / `calibrated` aus `n` **und** Urteil |
| `app/gate_context.py:141` | `gate_stage_label` | „Sammeln läuft (n=12/30)“, „Aktiv (vorläufig kalibriert · n=42/100)“, „Aktiv (voll kalibriert)“; `n ≥ 30` ohne Urteil → „Kalibrierung ausstehend (n=36)“ |
| `app/feedback.py:2864` | `_gate_stats_for_rows(..., calibration=…)` | Kohortenstatistik; `gate_n_live`/`gate_n_replay` getrennt, `calibrated_early` nur mit Vertragskontext + akzeptiertem Artefakt + Skill/Bias |
| `app/feedback.py:3183` | `gate_row_from` | **eine** Messdefinition für Live- und Replay-Zeilen (Verteilungs-P, win/loss/tie) |
| `app/feedback.py:3233` | `advice_gate_rows` | Lesehelfer für den Kalibrierungs-Job (Live + Replay) |
| `app/feedback.py:3263` | `compute_advice_stats` | Gate-Felder, `replay_n`/`replay_days`/`replay_brier`, Tage-Schätzung aus Live-Rate |
| `app/calibration_job.py:63` | `run_calibration` | PAVA + Split-Conformal, zeitgetrennt (2/3 Tage lernen, 1/3 prüfen), Artefakt je Kohorte |
| `engine/conformal.py:170` | `assess_early` | Status `accepted_early` / `rejected_validation` / `insufficient_evidence` / `missing_temporal_split` |
| `app/settlement.py:13` | `_calibrate_once_a_day` | Früh-Kalibrierung auch ohne Replay, höchstens einmal je lokalem Tag; Fehler sind kein Abrechnungsfehler |
| `app/feedback.py:2848` | `store_early_calibration` | liest das Artefakt **nur** der angefragten Kohorte |

Freigabe: `app/decide.py:1938` setzt `release_ready = calibrated or
calibrated_early`; `app/decide.py:2127` sperrt nur noch, wenn beides fehlt.

**Wichtige Grenze:** Die Isotonic-Kurve wird **nicht** auf die ausgespielte
`p_correct` angewendet. Sie ist der zeitgetrennte Nachweis (PICP ≥ 90 %, kein
schlechterer Brier auf der Prüfmenge) und begründet die Stufe; würde sie die
P vorher transformieren, prüfte das Gate seine eigene Ausgabe. Steht so in
`docs/referenz/ENGINE.md` und `docs/planung/LUECKEN.md`.

### AP3 — Endpunkt und Oberfläche

| Ort | Symbol | Aufgabe |
|---|---|---|
| `app/server.py:1352` | Handler | `POST /api/lab/replay` und `/api/v1/lab/replay`; 404 ohne Job-Betrieb/`TANKAPP_GUI_JOB_START=0`, 400 `invalid_from_date`, 202 `started`, 409 `job_already_running` |
| `app/replay_job.py:572` | `start_replay` | Doppelstart = Zustand, kein Fehler; Prozess-Event **und** Fortschrittsdatei als Sperre |
| `app/replay_job.py:619` | `_run_replay_thread` | Zustand + Ergebnis nach `runtime/jobs/replay.json`, Fortschritt immer beendet (kein „Läuft …“-Geist) |
| `app/progress.py` | `JOB_PHASE_SCHEDULES["replay"]` | Phasen Export/Simulation/Ablage/Kalibrierung mit Gewichten |
| `app/data.py:2022` | `jobs_status` | Replay erscheint neben den Intervall-Jobs (`ON_DEMAND_JOBS`) |
| `web/src/features/lab/logic.ts:328` | `gateStageLabel` | dieselbe Stufen-Sprache wie der Server |
| `web/src/features/lab/logic.ts:347` | `REPLAY_OPTIONS` | `2026-07-01` (einzige Option; `2026-04-01` nur noch API/CLI) |
| `web/src/features/lab/LabDiagnosis.tsx:112` | `startReplay` | `api.post("lab/replay")`; 409 → „Es läuft bereits ein Replay“ |
| `web/src/features/lab/LabDiagnosis.tsx:313` | Chip | Stufe + Herkunftszeile („davon 30 aus dem Replay, 12 live“) |
| `web/src/features/lab/LabDiagnosis.tsx:336` | Knopfgruppe | immer im DOM, `disabled` ohne Job-Betrieb (Layout-Sprung vermeiden) |
| `web/vite.config.ts:69` | `preloadFonts` | `preload` für Inter 400/500/600/700 + Mono 400 im gebauten HTML |

## Was die Nachprüfung geändert hat

Der erste Stand war nicht fertig. Diese Punkte wurden nachgemessen, nicht
geschätzt:

| Fund | Beleg vorher | Behebung |
|---|---|---|
| `gate_stage_label` bei `n ≥ 30` ohne Urteil | `gate_stage_label(RAW, 36) == "Sammeln läuft (n=36/30)"` | „Kalibrierung ausstehend (n=36)“, Python und TS gleich |
| Allzeitbilanz inkonsistent | `n_all=36`, `n_brier_all=6`, `brier_all_by_source.verteilung.n=6` | Replay zählt in `n_all`, `brier_all`, `n_brier_all`, `brier_all_by_source`; A/B-Block bleibt Live, neu `replay_brier`/`replay_brier_n` |
| Tage bis n = 100 | Nenner enthielt 150 Replay-Tage → Schätzung in Monaten | Rate aus Live-Zeilen, Replay nur im Zähler |
| Fold-Arbeitsverzeichnisse | 7,8 MB je Fold blieben liegen (gemessen), 240 Tage ≈ 1,9 GB | erfolgreiche Folds werden entfernt, gescheiterte bleiben |
| Früh-Ausstieg im Replay-Thread | Fortschritt blieb `running` → jeder Start 409 bis Stale-Timeout | `progress.finish` in jedem Fall |
| Knopf ohne Job-Betrieb | aktiv, Klick → 404 | `disabled` + Grund in der Karte |
| Früh-Kalibrierung nur per Replay | 30 Live-Empfehlungen blieben für immer `raw` | Abrechnungslauf prüft täglich neu |
| „Isotonic-Kurve … aktiv“ | behauptete eine Transformation, die nicht stattfindet | Formulierung „zeitgetrennt abgenommen“ in Gate-Text, CHANGELOG, ENGINE, LUECKEN |
| Endpunkt ohne Test | 202/409/400 waren nur behauptet | `test_replay_endpoint_contract` (echter HTTP-Server) |
| Lighthouse-CLS | 0,104 > 0,1 auf der Übersicht; Ursache nur im Blob-Log | Font-`preload`; Budget schreibt Assertions jetzt als Annotation |
| `conformal.early_validation` Trainingsminimum | bei n=40 immer `insufficient_evidence` | `max(10, ceil(early_min_n·2/3))` |
| `load_store` verwarf `replay`/`calibration` | Evidenz war nach dem ersten Neuladen weg | beide Bereiche werden geprüft übernommen |

## Wie geprüft wurde

Lokal (CI-Spiegel aus `AGENTS.md`, Python 3.11 im Sandkasten, CI fährt 3.12):

```bash
.venv/bin/python -m ruff check app tankapp.py data-tools/polling_plan.py \
    data-tools/collect_prices.py engine data-tools/export_influx.py \
    data-tools/upload_influx.py tests        # All checks passed
.venv/bin/python -m ruff format --check app tankapp.py \
    data-tools/polling_plan.py engine data-tools/export_influx.py tests  # 179 files
.venv/bin/python -m pytest -q -n auto        # 1627 passed
npm --prefix web test                        # 157 passed (20 Dateien)
npm --prefix web run build                   # grün, 5 Font-Preloads im HTML
```

CI am Commit `6571622`: `engine (3.12)`, `web`, `lighthouse`, `load` grün;
`nas-image` läuft nur auf `main`.

Neu bzw. erweitert: `tests/test_b5_replay_calibration.py` (20 Tests) und
`web/src/features/lab/{logic,labDiagnosis}.test.ts(x)`.

Die 20 Python-Tests decken:

- Stufen/Grenzen/Labels (`test_gate_stages_follow_one_source_of_truth`,
  `test_label_names_missing_calibration_instead_of_endless_collecting`)
- Replay zählt im Gate, nicht im Tagebuch
  (`test_replay_evidence_counts_in_gate_but_not_in_diary`)
- Früh-Kalibrierung: nur mit Artefakt, Ablehnung hält die Stufe zu, n=100
  öffnet keine vorläufige Stufe (`test_early_calibration_opens_stage_only_with_artifact`,
  `test_calibration_refuses_below_threshold`,
  `test_rejected_validation_keeps_stage_closed`,
  `test_full_stage_still_requires_hundred`)
- Abrechnungslauf-Haken (`test_settlement_rebuilds_early_calibration_once_a_day`,
  `test_settlement_job_runs_the_calibration_hook`)
- Zeile → Gate (`test_replay_entry_reaches_the_gate_row`)
- Messkonsistenz und Tage-Schätzung
  (`test_all_time_brier_includes_replay_and_ab_block_stays_live`,
  `test_days_until_full_gate_use_the_live_rate`)
- Endpunkt und Job-Betrieb (`test_replay_endpoint_contract`,
  `test_replay_job_state_is_written_and_unlocks`)
- Fenster/Grenzen (`test_validate_from_date_bounds`,
  `test_replay_window_is_exclusive_and_guarded`,
  `test_day_origins_use_decision_hour_per_day`)
- Ende-zu-Ende mit Ersatzdaten inkl. Idempotenz und Aufräumen
  (`test_replay_job_writes_source_replay_entries`), Ablehnungsgrund
  (`test_fold_evidence_reports_decline_reason`), Lesepfad
  (`test_advice_gate_rows_merges_both_sources`)

## Was nicht geprüft wurde

1. **Echter Replay gegen InfluxDB.** Im Sandkasten gab es keinen Zugang. Ein
   Lauf ohne Influx endet sauber (`waiting`, `influx_unavailable`); ein Lauf
   gegen Ersatzdaten ist Regression, kein Betriebsnachweis. Trockenlauf mit
   Ersatzdaten (10 Tage): 10/10 Folds ohne Fehler, `evidence.written = 0`,
   `actions = {no_advice: 10}`, `decline_reasons = {quality_gate: 10}`.
   Ohne Influx (9 Tage): 9 `fold_error` („Keine Daten für e10 …“), 0 Evidenz,
   `gate_stage = raw`, `n = 0/30`.
2. **Browser-Suiten lokal.** `npm --prefix web run test:e2e` und `:demo` waren
   nicht ausführbar (Playwright-Browser-Download im Sandkasten blockiert, kein
   System-Chromium). Die CI fährt beide im `web`-Job — grün.
3. **Laufzeit im Betrieb.** Gemessen mit Ersatzdaten (2 Stationen): ≈ 20 s je
   Tag, also ≈ 1 h für 150 Tage. Mit mehr Stationen länger; das ist eine
   Hochrechnung, keine Messung auf dem NAS.
4. **Vollständige PICP-Abnahme auf echten Daten.** Die Früh-Kalibrierung ist
   nur mit echter Evidenz prüfbar (≥ 30 abgerechnete Tage).

## Prüfempfehlungen für QS

Gezielte Gegenproben, die einen falschen Stand aufdecken würden:

1. **Doppelstart:** `POST /api/lab/replay` zweimal kurz hintereinander →
   erwartet 202, dann 409 mit `job_already_running` und Fortschritt im Body.
2. **Zukunftsschnitt:** `run_replay_job(from_date=…, to_date=…)` mit einem
   Datensatz, dessen Preise nach dem Ursprung steigen — die Evidenz muss sich
   ändern, die Entscheidung nicht (Fold schneidet strikt vor `origin`).
3. **Idempotenz:** derselbe Lauf zweimal → zweiter Lauf `written = 0`,
   `skipped = written` des ersten; `runs` hat zwei Einträge.
4. **Kohortentrennung:** Replay-Zeilen mit fremdem `regime_ref` in den Store
   schreiben → `calibrated_early` bleibt `False`, `gate_cohorts` zeigt die
   fremde Kohorte getrennt (vgl. `test_gate_stages_follow_one_source_of_truth`
   und `select_gate_cohort`).
5. **Grenzen:** `from_date = 2026-03-31` → 400; `from_date = heute` → 400;
   `to_date == from_date` → `ValueError` aus `replay_window`.
6. **Store-Grenze:** `record_evidence` mit 600 Zeilen → höchstens 500 bleiben,
   `truncated = True`; der Live-Ledger bleibt unverändert.
7. **Kein Live-Eingriff:** Nach einem Replay prüfen, dass `n`, `n_void`,
   `brier_30d` und die Episoden unverändert sind (`gate_n` wächst allein).
8. **UI-Zustände:** Labor ohne Job-Betrieb (Knopf deaktiviert + Grund), während
   eines Laufs (Fortschritt, Knopf gesperrt), nach Erfolg (Kennzahlen neu
   geladen), bei 409 („Es läuft bereits ein Replay“).

## Offene Grenzen

- Ein echter Replay-Lauf gegen InfluxDB steht aus — `B54` in
  [TODO](../planung/TODO.md), Begründung in [LUECKEN](../planung/LUECKEN.md).
- Die vorläufige Stufe misst die Ereigniswahrscheinlichkeit, nicht die
  Quantilsverteilung; ab `n ≥ 100` gilt die volle PIT-Stufe.
- Die Früh-Kalibrierung transformiert die ausgespielte P nicht (Begründung
  oben) — wer das ändern will, ändert die Messdefinition des Gates und braucht
  eine eigene Abnahme.
- Das CLS-Budget der Übersicht lag vor dieser Änderung im Grenzbereich
  (0,104 gemessen); der Font-`preload` bringt Luft, beseitigt aber nicht jede
  Ursache eines Layout-Sprungs.
