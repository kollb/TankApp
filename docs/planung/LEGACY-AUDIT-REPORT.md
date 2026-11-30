# Legacy-Audit — Altlasten, Altdokumentationen, Altcode und Alttests

> Stand: 30.11.2026 · App-Version 0.82.0 · **Phase 1 (Analyse gegen `f806524`)
> und Phase 2 (freigegebene Entfernungen umgesetzt, Release 0.82.0)** —
> Umfang, Entscheidungen und Ergebnisse der Umsetzung stehen im
> [Umsetzungsprotokoll](#phase-2--umsetzungsprotokoll-30112026). Nach dem Merge
> gehört dieser Bericht mit Nachfolger-Banner nach
> [Archiv](../archiv/README.md) (Regel in
> [Dokumentationspflege](../entwicklung/DOKUMENTATION.md)).

## Inhaltsverzeichnis

- [Auftrag und Methode](#auftrag-und-methode)
- [Baseline vor jeder Änderung](#baseline-vor-jeder-änderung)
- [Klassen und Zählung](#klassen-und-zählung)
- [Bereich 1: Altcode und tote Pfade](#bereich-1-altcode-und-tote-pfade)
- [Bereich 2: Altdokumentationen](#bereich-2-altdokumentationen)
- [Bereich 3: Alttests und Fixtures](#bereich-3-alttests-und-fixtures)
- [Bereich 4: Betriebs- und CI-Altlasten](#bereich-4-betriebs--und-ci-altlasten)
- [Schutzliste Klasse C](#schutzliste-klasse-c)
- [Nebenbefunde außerhalb des Löschauftrags](#nebenbefunde-außerhalb-des-löschauftrags)
- [Freigabe-Vorlage für Phase 2](#freigabe-vorlage-für-phase-2)
- [Phase 2 — Umsetzungsprotokoll (30.11.2026)](#phase-2--umsetzungsprotokoll-30112026)
- [Nachweisprotokoll](#nachweisprotokoll)

## Auftrag und Methode

Geprüft wurden alle 362 versionierten Dateien (50 `app/`, 19 `engine/`,
14 `data-tools/`, 6 `analysis/`, 5 `rp2/`, 14 `ops/`, 109 `tests/`, 98 `web/`,
3 Workflows, 34 Markdown-Dokumente). Werkzeuge: `ruff 0.17.6`,
`vulture 2.16` (min-confidence 60 %), ein AST-Import-Graph über alle
Python-Module, eine Wortgrenzen-Referenzzählung je Symbol über alle
Git-Tracking-Dateien (Code, Tests, `ops/`, `.github/`, `rp2/`, `web/`,
`docs/`), ein TypeScript-Export-Scan über `web/src`, `web/rp2`, `web/e2e`
plus `tsc --listFilesOnly`, ein CSS-Klassen-Abgleich (Wortgrenze) und ein
Markdown-Link-/Anker-/Verwaisten-Scan. Die Befehle stehen im
[Nachweisprotokoll](#nachweisprotokoll).

**Gegenprobe auf dynamische Aufrufe (Pflicht):** `getattr`, `importlib`,
`import_module`, `globals()`, `locals()`, `eval`, `exec`, `__getattr__`,
`__import__` wurden über `app/`, `engine/`, `data-tools/`, `rp2/`, `analysis/`,
`ops/`, `tankapp.py` gezählt. Ergebnis: **kein** dynamischer Zugriff auf
Modul-Symbole. Alle 100+ `getattr`-Aufrufe zielen auf Attribute von
`settings`/`args`/Objekten (`getattr(settings, "model_kind", …)`); die einzige
`__getattr__` (app/server.py:593) delegiert auf den Socket-Reader. Registry-
und Dispatch-Tabellen existieren (app/server.py `DEPRECATED_ROUTES`,
`PERSONAL_READ_ROUTES`, `REVALIDATED_ROUTES`; app/progress.py
`PHASE_LABELS`/`PHASE_WEIGHTS`; app/feedback.py und app/profiles.py
`_STORE_MIGRATIONS`), keines davon referenziert ein Klasse-A-Symbol. Die
CLI-Dispatch-Maps (tankapp.py `main`, engine/cli.py `run`) und die Routen-
Literale (app/server.py, rp2/fallback_gui.py) enthalten kein Klasse-A-Symbol.

**Nachprüfung mit zweiter Methode (30.11.2026, auf Rückfrage):** Jedes
Klasse-A-Symbol wurde zusätzlich als **Teilstring** (ohne Wortgrenzen, also
Obermenge) über **alle** Git-Dateien gesucht — inklusive `docs/`, `ops/`,
`.github/`, `web/public/`, `web/rp2/`, JSON, Shell. Ergebnis: außerhalb der
Definitions- und Re-Export-Zeilen nur Teilstring-Nachbarn
(`CONFIRMED_REGIME_STATUSES` ≠ `STATUSES`, `_next_phase_for` ≠ `_next_phase`,
`_block_keys` in engine/probabilities.py ≠ `block_keys` in
engine/timeblocks.py, `test_step_poll` ≠ `_step_p`, `window_p_details` ≠
`window_p`). Aufrufstellen wurden zusätzlich mit exakten Mustern getrennt
(`\bwindow_p\(` → nur `tests/test_pside.py`; `\brun_tasks\(` → nur die
Definition; `\.overview_etag\(` → 0 in app/, Server ruft `read_etag`).
Für den Stabilitäts-Befund wurde die Station-Liste bis zur Quelle verfolgt:
`decide.py:1752` nimmt sie aus `LiveData.stations()`; ein AST-Scan dieser
Methode (app/data.py:1730–1815) liefert die gesetzten Dict-Schlüssel —
`stability` ist nicht dabei, und kein Code in `app/`/`engine/` schreibt ihn
(einziger Schreiber eines `stability`-Werts: engine/selection.py:1207, ein
Float auf Artefakt-Ebene, kein Station-Dict). Für den M7-Befund: jeder
`archive.jsonl`-Zugriff in Produktivcode zielt auf `runtime/feedback/`
(app/feedback.py, app/data.py:830, ops/nas/verify_restore.py), kein Pfad
fasst `runtime/m7/`. Alle 40 Symbole halten der Gegenprobe stand; korrigiert
wurden ausschließlich Zählungen (Zitate 30→26, A-Einträge 36→34/40,
B-Einträge 16→17, A3-Testzeilen 54→55, fehlende Formatter 6→8).

## Baseline vor jeder Änderung

| Prüfung | Ergebnis (30.11.2026, Python 3.11.2, Node 22.22.3, 2 Kerne) |
|---|---|
| `ruff check` (CI-Pfad und gesamtes Repo) | All checks passed |
| `ruff format --check` | 179 Dateien formatiert |
| `pytest -q -n 2` | **1636 passed**, 0 failed (5 min 21 s) |
| `vitest run src` | **161 passed** in 23 Dateien |
| `tsc --noEmit` | Exit 0 |
| `vite build` / `vite build --config vite.rp2.config.ts` | Exit 0 / Exit 0 |
| Markdown-Links und Anker (eigener Scan über alle 34 Dokumente) | 0 kaputt |
| Verwaiste Dokumente (von keinem anderen Markdown verlinkt) | 0 |

Phase 1 ändert ausschließlich Dokumentation (dieser Bericht, Indexeintrag).
Damit sind die Baselines zugleich der Vorher-Nachher-Beleg für Phase 2.

## Klassen und Zählung

| Klasse | Bedeutung | Anzahl Einträge |
|---|---|---|
| **A — SICHER LÖSCHBAR (Kandidat)** | 0 Referenzen im aktiven Code, in CI, Compose, Skripten, `rp2/`, aktiven Docs; kein dynamischer Aufruf; keine Laufzeit-Migration | 34 Tabelleneinträge / 40 Symbole in 5 Gruppen (Phase 2: 33 / 39 umgesetzt — `cache_info` ist bei der Umsetzung als C eingestuft, siehe Protokoll) |
| **B — KONSOLIDIEREN / ARCHIVIEREN** | aktive Dokumentation, die nicht mehr gilt (tote Pfade, behauptete Tests, behauptete Laufzeitpfade) | 18 Einträge (15 in Bereich 2, 1 in Bereich 3, 2 in Bereich 4) — die Zählung „17“ der ersten Fassung hatte die Tests-Zeile in Bereich 3 nicht erfasst; korrigiert am 30.11.2026. Die zweite Nachprüfung (Phase 2) kam auf 6 weitere Stellen derselben Art (ANALYSE „günstigste Stunde“, 4× `ui.tsx`, API-Fehlercode-Verweis) — im Umsetzungsprotokoll, nicht als eigene Zeilen |
| **C — BEHALTEN (Schutzliste)** | sieht alt aus, sichert aber Regression, Store-Kompatibilität oder Betrieb | 20 Einträge (kompakt) |

Zwei Gruppe-A2-Befunde sind **keine reinen Aufräumarbeiten**: Der Code ist
produktionsseitig nie aufgerufen, aber der Changelog beschreibt das Feature
als aktiv (M7-Archiv, Stabilitätsabschlag). Hier ist eine fachliche
Entscheidung nötig — verdrahten oder entfernen —, nicht bloß ein Löschen.

## Bereich 1: Altcode und tote Pfade

### A1 — Python: 0 Referenzen (auch nicht in Tests, Docs, Ops)

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Altcode | `app/calibration_job.py:44` `CALIBRATION_SOURCES` | A | Tupel `(„replay“, „live“)`, nie gelesen | `rg -w` → 1 Treffer (nur Definition); 0 in tests/ docs/ ops/ rp2/ web/; kein dynamischer Zugriff | keins |
| Altcode | `app/calibration_job.py:170` `calibration_context_key()` | A | Hülle um `gate_context_key()` ohne Aufrufer | `rg -w` → 1 (Definition); Modul-Importeur nur `app/replay_job.py`, das diese Funktion nicht importiert | keins |
| Altcode | `app/data.py:167` `publication_forecasts_dir()` | A | Pfad-Helfer der Generationen-Ablage; alle Leser nutzen `publication_path()`/Index | `rg -w` → 1 (Definition); `rg 'forecasts_dir'` → 0 Fremdaufrufe | keins |
| Altcode | `app/gate_context.py:113` `GATE_STAGES` | A | Tupel der drei Stufen; alle Konsumenten vergleichen gegen die Einzel-Konstanten | `rg -w` → 1 (Definition); Frontend-Gegenstück `GateStage` ebenfalls 0 Referenzen (A4) | keins |
| Altcode | `app/gate_context.py:170` `gate_stage_note()` | A | Docstring behauptet „API/Feld `note`“; kein API-Feld `note` in app/server.py oder [API](../referenz/API.md) | `rg -w` → 1 (Definition); `rg '"note"' app/server.py` → 0 | keins |
| Altcode | `app/gate_context.py:452` `public_context()` | A | Hülle um `normalize_gate_context()`; Aufrufer (server, replay_job, decide) rufen `normalize_gate_context` direkt | `rg -w` → 1 (Definition) | keins |
| Altcode | `app/model_contracts.py:37` `STATUSES` | A | Tupel der vier Status; Matrix-Auswertung nutzt die Einzel-Konstanten | `rg -w` → 1 (Definition); `tests/test_a70_release_blocker.py::test_matrix_gives_each_config_exactly_one_status` importiert es nicht | keins |
| Altcode | `app/progress.py:355` `_next_phase()` | A | Hülle um `_next_phase_for` mit festem Job „models“; kein Aufrufer | `rg -w` → 1 (Definition) | keins |
| Altcode | `app/replay.py:70` `MIN_FOLDS_PER_SLICE` | A | Konstante wird nur in einem Kommentar (Zeile 60) erwähnt, nie ausgewertet | `rg -w` → 2 (Definition + Kommentar) | keins; Kommentar in Zeile 60 mit anpassen |
| Altcode | `app/replay_job.py:741` `gate_targets()` | A | Hülle, „für API/UI“ — weder Server noch GUI rufen sie | `rg -w` → 1 (Definition); `web/` → 0 | keins |
| Altcode | `app/replay_job.py:746` `stage_for_n()` | A | Hülle um `gate_stage`/`gate_stage_label`, kein Aufrufer | `rg -w` → 1 (Definition) | keins |
| Altcode | `app/route.py:123` `_active_elsewhere_net_eur()` | A | Docstring „Kompatibilitätswrapper“ — es gibt keinen Aufrufer mehr, auch keinen Test | `rg -w` → 1 (Definition) | keins |
| Altcode | `app/thresholds.py:133` `_step_p()` | A | Prozent-Schritt; `_step_eur` wird genutzt, `_step_p` nicht | `rg -w` → 1 (Definition) | keins |
| Altcode | `app/worker.py:75` `ABORT_STALE_SECONDS` | A | Konstante „dieselbe Grenze wie app/progress.py“ — dort steht ein eigener Wert, hier keiner gelesen | `rg -w` → 1 (Definition); `rg STALE app/progress.py` → eigener Literalwert | keins |
| Altcode | `data-tools/collect_prices.py:154` `load_poll_set()` | A | alter Polling-Set-Lader; der Collector liest über `polling_plan` | `rg -w` → 1 (Definition); `tests/test_collect_prices.py` importiert es nicht | keins |
| Altcode | `data-tools/discover_stations.py:63` `CHEAP_BRANDS` | A | Markenliste „nur Vorzug“ — wird nie gelesen | `rg -w` → 1 (Definition) | keins |
| Altcode | `data-tools/ingest_history.py:47` `STATIONS_KEEP` | A | Spaltenliste ohne Leser | `rg -w` → 1 (Definition) | keins |
| Altcode | `engine/timeblocks.py:57` `block_keys()` | A | Listen-Hülle um `block_key_utc` („for worker/API reuse“); weder Worker noch API rufen sie | `rg -w` → 1 (Definition) | keins |

### A2 — Python-Module ohne Produktions-Aufrufer, aber von Tests am Leben gehalten (fachliche Entscheidung nötig)

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Altcode | `app/m7_release.py` (gesamt: `build_entry`, `append_entry`, `read_entries`, `release_blocked_reason`) | A | Das **M7-Evidenzarchiv** `runtime/m7/archive.jsonl` wird zur Laufzeit nie geschrieben: kein Produktionsmodul importiert `m7_release`. Nur `tests/test_a70_release_blocker.py` ruft die Funktionen. [ENGINE](../referenz/ENGINE.md) §6.3 („Jeder M7-Gate-Schnitt hängt einen Datensatz an …“), [TODO](TODO.md) („M7-Schnitte landen im Archiv“) und [LUECKEN](LUECKEN.md) beschreiben den Schreibpfad als aktiv. | `rg 'm7_release'` → einziger Importeur `tests/test_a70_release_blocker.py:28`; `rg -w append_entry` → 3 Treffer (Definition + 2 Test-Zeilen); kein `rg 'archive.jsonl'` in `app/` außerhalb des Moduls; keine Route, kein Job, kein CLI-Command | Fachlich: Either/Or — Schreibpfad in den Gate-Schnitt verdrahten (wie dokumentiert) **oder** Modul plus zwei Tests entfernen und ENGINE/TODO/LUECKEN korrigieren. Kein Laufzeitrisiko, da auch kein Leser existiert. |
| Altcode | `app/station_realism.py:90` `price_stability()`, `:128` `effective_price()`, `:133` `closed_night_outlier_mask()` | A | Der **Stabilitätsabschlag** (0.79.0) ist in Produktion inert: `app/decide.py:1271` liest `cand.get("stability")`, aber kein Produktionspfad ruft `price_stability()` und befüllt das Feld. `stability_discount_eur()` liefert damit immer `0,0`; `risk_discount_eur`/`effective_net_eur` = Netto ohne Abschlag. `engine/selection.py:1207` schreibt ein `stability`-**float** (Split-Half-Rangkorrelation) in das Selektionsartefakt — kein Station-Dict, wie `stability_discount_eur` es erwartet. | `rg -w price_stability` → app: 1 (Definition), tests: 3 (`test_station_realism.py`); `rg '"stability"' app engine` → nur `decide.py:1271/1352` (Leser) und `engine/selection.py:1207` (anderer Typ); kein Schreiber | Fachlich: Either/Or — Befüllung von `cand["stability"]` im Live-Pfad verdrahten **oder** die drei Funktionen plus die inert bleibenden Felder entfernen und den 0.79.0-Eintrag im Changelog als „nicht wirksam“ nachtragen. |

### A3 — Python: dünne Test-Shims (produktiv durch andere Funktion ersetzt)

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Altcode | `app/model_jobs.py:933` `run_tasks()` | A | Docstring „Kompatibler Ein-Wellen-Aufruf; Refresh nutzt einen Pool für zwei Wellen“ — `app/refresh.py:180` nutzt `ModelTaskPool`; `run_tasks` rufen nur Tests | `rg -w run_tasks` → app: 1 (Definition), tests: 21 (`test_b0_app`, `test_backtest_cache`, `test_model_jobs`), docs: 1 (Changelog) | 21 Test-Aufrufe in 3 Dateien auf `ModelTaskPool` umstellen müssen; kein Produktivrisiko. Alternativ als Test-Seam behalten (dann Klasse C). |
| Altcode | `app/pside.py:168` `window_p()` | A | Wrapper um `window_p_details()`; Docstring „bleibt für bestehende technische Leser erhalten“ — kein Leser außer `tests/test_pside.py` | `rg -w window_p` → app: 1 (Definition), tests: 6 | 6 Test-Zeilen in `test_pside.py` auf `window_p_details()[..]["raw"]` umstellen |
| Altcode | `engine/models.py:632` `seasonal_scale()` | A | Wrapper um `seasonal_scale_detail()` (Zeile 1057 produktiv) | `rg -w seasonal_scale` → engine: 1 (Definition + Docstring-Erwähnung in 547), tests: 2 | 2 Test-Zeilen in `test_models.py` |
| Altcode | `engine/regimes.py:47` `spans_break()` | A | Wrapper um `breaks_within()` (produktiv) | `rg -w spans_break` → engine: 1 (Definition), tests: 3 | 3 Test-Zeilen in `test_b0_pit_regime.py` |
| Altcode | `app/data.py:3319` `LiveData.overview_etag()` | A | Wrapper um `read_etag("/api/v1/overview")`; der Server ruft `read_etag` direkt (app/server.py:1039–1041). Docstring Zeile 3334 „vom Server-Handler via `overview_etag`“ ist falsch (siehe B11). | `rg -w overview_etag` → app: 2 (Definition + Docstring), tests: 12 | 12 Test-Aufrufe in `test_app`, `test_a21_b2_deps`, `test_a21_b2_readstate` auf `read_etag` umstellen |
| Altcode | `data-tools/upload_influx.py:472` `read_unsynced()` | A | Sicht `rows` auf `scan_unsynced()` (produktiv, Zeile 357) | `rg -w read_unsynced` → data-tools: 1 (Definition), tests: 5 | 5 Test-Zeilen in `test_a21_sync_ack.py`, `test_influx_identity.py` |
| Altcode | `data-tools/polling_plan.py:181` `analysis_dir()` | A | Nur `tests/test_analysis_path.py` ruft sie; `analysis_path()` (Zeile 192) dupliziert die Logik statt sie aufzurufen | `rg -w analysis_dir` → data-tools: 1 (Definition), tests: 2, docs: 1 (Changelog) | 2 Test-Zeilen; B14-Legacy-Hinweis-Pfad bleibt über `analysis_path` getestet |
| Altcode | `app/law.py:108` `law_floor_label()` | A | Nur `tests/test_b30_law_floor.py` und die Modul-Docstring (Zeile 13 „für Logs und Berichte“) nennen sie; kein Log, kein Bericht nutzt sie | `rg -w law_floor_label` → app: 2 (Definition + Docstring), tests: 3 | 3 Test-Zeilen; Docstring-Aufzählung in `app/law.py:13` entfernen |
| Altcode | `app/read_state.py:217` `cache_info()` | **C (seit Phase 2)** | Diagnose-Zugriff auf den Lese-Cache; nur `tests/test_a21_b2_readstate.py:365`. Bei der Umsetzung als C eingestuft: Die Funktion ist die einzige lock-sichere Sicht auf `_MEMO`/`_INFLIGHT`, und der Test prüft eine Produktionsinvariante (begrenzte Verdrängung statt Komplett-Leerung); die Alternative — `_MEMO` aus dem Test heraus lesen — wäre die schlechtere Kapselung | `rg -w cache_info` → app: 1 (Definition), tests: 1 | — (bleibt) |

### A4 — Frontend: exportierte Symbole ohne jeden Import (auch nicht in Tests, `web/rp2`, `web/e2e`)

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Frontend | `web/src/features/lab/logic.ts:322` `export type GateStage` | A | Typ ohne Verwendung (nicht einmal intern); Gegenstück zum toten Python-Tupel `GATE_STAGES` | `rg -w GateStage web/` → 1 (Definition); `gateStageLabel(stage: unknown, …)` nutzt ihn nicht | keins (`tsc` bleibt grün) |
| Frontend | `web/src/components/charts/apexTheme.ts:57` `formatChartEuros()` | A | Exportiert und in `charts/index.ts:7` re-exportiert, nirgends aufgerufen (auch nicht intern) | `rg -w formatChartEuros web/` → 2 (Definition + Re-Export) | keins |
| Frontend | `web/src/components/charts/apexTheme.ts:61` `formatChartPercent()` | A | dito | `rg -w formatChartPercent web/` → 2 (Definition + Re-Export) | keins |
| Frontend | `web/src/components/charts/apexTheme.ts:65` `formatChartTime()` | A | dito (`formatChartDateTime` wird dagegen intern genutzt, Zeile 156) | `rg -w formatChartTime web/` → 2 (Definition + Re-Export) | keins |

Nicht befundet: keine verwaiste Komponente (alle 26 Komponenten unter
`web/src/components` und `web/src/features` werden importiert oder per
`lazy()` geladen, `BottomSheet` durch `web/rp2/ReadEdition.tsx`), keine tote
CSS-Klasse (205 Klassen-Selektoren in `styles.css`, `feature-pages.css`,
`overview.css` — alle mit Wortgrenzen-Treffer im TSX), kein totes Feature-Flag
(einziger `import.meta.env`-Zugriff ist `DEV` in `main.tsx:20`), alle 42
exportierten Typen in `web/src/api/types.ts` werden mindestens intern verwendet.

### A5 — Config/Env: Variablen ohne Leser

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Config | `web/playwright.config.ts:23–24` und `web/playwright.demo.config.ts:46–47` `TANKAPP_RATE_ANON_PER_MIN` / `TANKAPP_RATE_ANON_PER_DAY` | A | Das anonyme API-Rate-Limit ist seit 0.12.0 ersatzlos entfernt (app/config.py:62–63, [API](../referenz/API.md) „Auth & Limits“, Changelog 5480). Die beiden Variablen haben **keinen Leser**; die Kommentare daneben („production anonymous quota“, „Rate-Limit hat eigene Python-Tests“) beschreiben das abgeschaffte Feature. | `rg 'RATE_ANON'` → ausschließlich die 4 Zeilen in den beiden Playwright-Konfigurationen; `rg 'TANKAPP_RATE_' app engine data-tools rp2 ops` → nur der Kommentar in `app/config.py:63` | keins — Playwright-Server startet identisch; E2E-Suiten unverändert |

Alle übrigen `TANKAPP_*`-Variablen sind entweder Leser (Python, `ops/nas/*.sh`,
Compose) oder als bewusst entfernt dokumentiert (`TANKAPP_API_KEYS`,
`TANKAPP_RATE_*`). Umgekehrt fehlt `TANKAPP_STATIC_DIR` (gelesen in
`app/config.py:139`, genutzt von `ops/quality/demo_server.py`) in
[INSTALL](../betrieb/INSTALL.md)/[BETRIEB](../betrieb/BETRIEB.md) — eine
Dokumentationslücke, keine Altlast (siehe Nebenbefunde).

## Bereich 2: Altdokumentationen

Alle 34 Markdown-Dokumente haben 0 kaputte Links/Anker und 0 Verwaiste. Die
folgenden Einträge sind **inhaltliche** Widersprüche zwischen aktiver
Dokumentation und Code (Backtick-Pfade sind keine Links, deshalb sieht der
Link-Test sie nicht).

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Doku | `AGENTS.md:70` (`web/src/data.ts` als **verbindlicher** Formatter-Ort) und `:80` (`web/src/components/ui.tsx` als Ort der M3-Regeln) | B | Beide Dateien existieren nicht. Formatter liegen in `web/src/utils/format.ts` (13 Exporte), M3-Primitivkomponenten in `web/src/components/ui/` (7 Dateien). Die Agenten-Regeln verweisen Agenten auf tote Pfade. | `ls web/src/data.ts web/src/components/ui.tsx` → nicht vorhanden; `rg -w 'euroPerLiter\|centsPerLiter' web/src` → nur `utils/format.ts` und Importeure | keins — Textkorrektur |
| Doku | `docs/produkt/MICROCOPY.md` §1 (Zeile 49 `components/FeedbackBanner.tsx`), §3 (Zeile 63 `web/src/data.ts`; Tabelle/Text nennen **acht** nicht existierende Formatter: `centPerLiter`, `euro`, `kilometersLabel`, `kilometersPerHour`, `timeSpanLabel`, `euroPerHour`, `hourRangeLabel`, `epochLabel`), §4e/§6 (`TECH_TEXT_ALLOWED` in `microcopy.test.ts`), §7 (`web/src/microcopy.test.ts`, `web/src/guide.test.ts`) | B | **Verbindliches** Regelwerk verweist auf einen Baustein, acht Formatter und zwei Ratchet-Tests, die es nicht gibt. Real: `UpdateBanner.tsx`, `centsPerLiter`/`euros`/`kilometers`/`clockLabel`/`timeLabel`/`dateLabel`/`ageLabel` in `utils/format.ts`, nur `format-convention.test.ts` existiert. Die in §6 aufgezählten „ausgemusterten Wörter“ haben damit **keinen durchsetzenden Test mehr**. | `rg -w` je Name über `web/src web/rp2` → 0 Produktivdateien für alle acht Namen und für `FeedbackBanner`/`TECH_TEXT_ALLOWED`; `ls web/src/microcopy.test.ts web/src/guide.test.ts` → nicht vorhanden | keins — Textkorrektur; **Entscheidung**: Ratchet-Test wiederherstellen oder §7 streichen |
| Doku | `docs/referenz/API.md:173` (`personalizationNote` in `web/src/data.ts`), `:362` (dito), `:655` (`groupDiaryEntries` in `web/src/lab.ts`), `:1230` (`web/src/state/pi-fallback.test.tsx`) | B | Genannte Funktionen/Dateien existieren nicht mehr | `rg -w 'personalizationNote\|groupDiaryEntries' web/` → 0; `ls web/src/lab.ts web/src/state/pi-fallback.test.tsx` → nicht vorhanden | keins |
| Doku | `docs/referenz/ANALYSE.md:321` (`heatmapDaySummaries`, `heatmapBestDay`, `hourRunsOf` in `web/src/data.ts`), `:324` (`web/src/components/HeatmapGrid.test.tsx`), `:584` (`avg_regret_ct` in `web/src/data.ts`) | B | dito | `rg -w 'heatmapDaySummaries\|heatmapBestDay\|hourRunsOf' web/` → 0; `rg -w HeatmapGrid web/` → 0 | keins |
| Doku | `docs/entwicklung/QUALITAET.md:48` (`src/data.ts`, `src/views/*`, `src/state/overview.tsx`) | B | Alte GUI-Struktur (vor 0.76/0.78); heute `features/*`, `state/useOverview.ts` | `ls web/src/views web/src/state/overview.tsx` → nicht vorhanden | keins |
| Doku | 26 Code-/Test-Zitate auf nicht existierende Archiv-Berichte: `docs/archiv/BEFUND-12-UHR-REGEL-2026-09-18.md` (11 Stellen: `app/law.py:7`, `app/heatmap.py:28`, `app/gapfill.py:123`, `engine/models.py:898`, `engine/selection.py:89`, `engine/station_comparison.py:17`, `analysis/regime_check.py:39,901`, `analysis/station_selection.py:88`, `tests/test_b30_law_floor.py:3`, `tests/test_o36_config_source.py:238`), `docs/archiv/OPTIMIERUNGS-BEFUND-2026-09-18.md` (13: `app/backup.py:9`, `app/data.py:144`, `app/worker.py:128`, `engine/storage.py:11`, 9 Test-Docstrings), `docs/archiv/BEFUND-UX-MATH-2026-09-19.md` (1: `analysis/regime_check.py:8`), `docs/archiv/STATIONS-UUID-MIGRATION.md` (1: `data-tools/export_influx.py:820`, siehe nächste Zeile) | B | D1 (27.09.2026) hat die Markdown-Dokumente bereinigt ([Archiv](../archiv/README.md) nennt die Berichte als Text, [TODO](TODO.md) „Kein Dokument verweist noch auf eine Datei, die es nicht gibt“) — Code-Kommentare und Test-Docstrings zitieren sie weiterhin als Beleg | `rg -o 'docs/archiv/[A-Za-z0-9_.-]+\.md' --include=*.py` über app/engine/data-tools/analysis/rp2/ops/tests → 26 Zitate auf 4 fehlende Ziele, `test -e` je Pfad; Quellbereiche: tests 11, app 6, analysis 4, engine 4, data-tools 1 | keins — Belege auf [Archiv](../archiv/README.md) (Herkunftsverweise, Commit `b1e60df`) umhängen |
| Doku | `data-tools/export_influx.py:820` Fehlermeldung „… und mit --uuid-only exportieren (docs/archiv/STATIONS-UUID-MIGRATION.md).“ | B | **Nutzergerichtete** Fehlermeldung zeigt auf eine nicht existierende Anleitung | dito; Nachfolger laut Archiv: [BETRIEB](../betrieb/BETRIEB.md#legacy-punkte-ohne-station_id-namens-zwillinge) | keins — `tests/test_influx_identity.py` prüft nur, dass der Hinweis `--uuid-only` enthält (Zeile 602 ff.) |
| Doku | `docs/referenz/ENGINE.md:995–1000` (M7-Archiv: „Jeder M7-Gate-Schnitt hängt einen Datensatz an `runtime/m7/archive.jsonl` (`app/m7_release.py)`“, Felder `M7_ARCHIVE_MIN_N`, `ref_model`, `beat_ref_by`, `reliability_gap_5`, `excluded`), `docs/planung/TODO.md:15` („M7-Schnitte landen im Archiv“), `docs/planung/LUECKEN.md:25` | B | Beschreibt einen Schreibpfad, den es zur Laufzeit nicht gibt (A2). Die genannten Feldnamen existieren auch nicht im Modul (dort: `MIN_RECOMMENDATIONS_PER_COHORT`, `references`, `reliability`, `exclusions`). | `rg -w 'M7_ARCHIVE_MIN_N\|beat_ref_by\|reliability_gap_5' app/` → 0; Importeur-Analyse siehe A2 | keins — folgt der A2-Entscheidung |
| Doku | `docs/releases/CHANGELOG.md` 0.79.0 „Stabilitätsabschlag (höchstens 1 ct/L) … bekommt einen kleinen Abschlag auf den Netto-Preis“ | B | Feature ist in Produktion inert (A2). Changelog ist Historie und wird nicht umgeschrieben; der Eintrag braucht einen **Nachtrag** (0.81.x), nicht eine Löschung. | siehe A2 | keins |
| Doku | `CONTRIBUTING.md:13` „Die CI prüft Python 3.11 und 3.12“; `engine/requirements.txt:5` „Die CI fährt beide Zweige (Matrix 3.11 + 3.12)“; `ops/nas/app/Dockerfile:11–12` „Python 3.11 bleibt in der Matrix“; `.github/dependabot.yml:26–27` „Engine-Jobs der CI auf 3.11“; `tests/test_o27_build_parity.py:162,184,199` „3.11-Bein“ | B | Die Matrix enthält nur noch `['3.12']` (`.github/workflows/tests.yml:31`); die 3.11-Aussagen stammen aus dem Stand vor O27. Die 3.11-Liste `tests/o27_py311_suite.txt` bleibt als „Pi-Fläche“-Ratchet gültig (Klasse C), nur die Bezeichnung „CI-Bein“ stimmt nicht mehr. | `rg "python-version: \[" .github/workflows/tests.yml` → `['3.12']` | keins — Textkorrektur an 5 Stellen (Changelog ausgenommen) |
| Doku | `ops/nas/app/Dockerfile:16–17` „`tzdata>=2026.3`“ | B | Tatsächlich `tzdata>=2026.5` (app/requirements.txt:2) | `rg tzdata app/requirements.txt` | keins |
| Doku | `app/data.py:3334` Docstring „vom Server-Handler via `overview_etag`“ | B | Server nutzt `read_etag` (app/server.py:1039–1041) | siehe A3 `overview_etag` | keins |
| Doku | `app/pside.py:175–177` Docstring „Der Wrapper bleibt für bestehende technische Leser erhalten“ | B | Es gibt keinen Leser außer Tests | siehe A3 `window_p` | keins |
| Doku | `web/playwright.config.ts:20–22`, `web/playwright.demo.config.ts:44–45` Kommentare zum anonymen Quotienten | B | Beschreiben das abgeschaffte Rate-Limit | siehe A5 | keins |
| Doku | `app/server.py:28–32` `DEPRECATED_ROUTES` markiert `GET /api/v1/stations` mit `Deprecation: true`/`Sunset: 01.09.2027`/Nachfolger `/decide`; [API](../referenz/API.md) §„Deprecation alter Alltags-Routen“ dokumentiert das | B | Die **eigene** GUI nutzt die Route als Primärquelle für Stationsliste und Anker: `web/src/components/layout/AppShell.tsx:65`, `StationsPage.tsx:69`, `SettingsPage.tsx:94`, `SystemPage.tsx:151`; ebenso `rp2/fallback_gui.py` (5 Aufrufe). `/decide` liefert kein `StationsResponse`. Entweder Sunset zurücknehmen oder die GUI-Migration einplanen — so kündigt der Server der eigenen Oberfläche das Ende einer Abhängigkeit. | `rg 'api\.get<StationsResponse>' web/src` → 4 Treffer; `rg -w 'DEPRECATED_ROUTES'` → server.py only | keins (reine Header-Markierung); **Entscheidung** |

## Bereich 3: Alttests und Fixtures

**Ergebnis: keine Klasse-A-Kandidaten im Testbereich.** Alle 109 Testmodule
(`test_a*` 15, `test_b*` 11, `test_o*` 29, übrige 54) testen heute gültige
Invarianten (Point-in-Time-Schnitt, Store-Integrität und Migrations-Reader,
HTTP/1.1, ETag/Revalidierung, RP2-Fallback, Backtest-Cache, Backup/Restore,
Compose-Weitergabe). 1636 Tests grün, 92 Fixtures definiert, keine ungenutzte
(5 scheinbar ungenutzte sind `autouse` oder per `name=` umbenannt). Vulture
(≥ 90 %) findet in `tests/` nur 11 ungenutzte lokale Variablen
(`want_duration`, `metas_by_city`, `settings_`, `price_now`, `announced`) —
Code-Sauberkeit, kein toter Test.

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Tests | `tests/o27_py311_suite.txt` | C | **kein Test-Log**, sondern die Liste der „Pi-Fläche“-Testmodule; `test_o27_build_parity.py::test_py311_teilmenge_deckt_collector_pfade_ab` erzwingt Deckungsgleichheit mit allen Tests mit `engine`-/`data_tools_shim`-/`rp2`-Bezug | `rg -w PY311_SUITE` → tests/test_o27_build_parity.py:28, 184–199 | Ratchet fällt; Prüflücke |
| Tests | `tests/test_a70_release_blocker.py::test_m7_archive_*`, `::test_m7_release_blocker_*` | folgt A2 | testen ausschließlich das unverdrahtete Modul | siehe A2 | mit A2 entscheiden; die 11 übrigen Tests der Datei bleiben |
| Tests | `tests/test_station_realism.py` (7 Tests) | folgt A2 | testen die drei inert bleibenden Funktionen | siehe A2 | mit A2 entscheiden |
| Tests | Test-Docstrings mit Zitaten nicht existierender `docs/archiv/*.md` (11 Zitate in 11 Testdateien — Teilmenge von B6) | B | Textkorrektur, keine Teständerung | siehe Bereich 2 | keins |

## Bereich 4: Betriebs- und CI-Altlasten

**Ergebnis: keine Klasse-A-Kandidaten.** Jedes Skript unter `ops/` hat einen
Aufrufer (CI, `tankapp.py nas-up`, Doku als Wiederholungsrezept, systemd-Unit
oder ein anderes Skript): `backup.sh` (27 Referenzen, `app/backup.py` liest
seine Dateinamen), `restore.sh` + `verify_restore.py` (12), `preflight.sh`
(10, `app/alarms.py:80` nennt ihn in einer Fehlermeldung), `b11-cold-run.sh`
und `measure-phase-b.sh` (4 bzw. 9, [BETRIEB](../betrieb/BETRIEB.md) als
Messrezept), `compose.backup.yml` (`app/nas.py:240` hängt sie an),
`demo_server.py`/`demo_data.py`/`bench_overview.py`/`web/load/overview.mjs`
(CI `quality.yml` bzw. [QUALITAET](../entwicklung/QUALITAET.md)). Die
Workflows referenzieren nichts Entferntes; `actions/checkout@v7`,
`setup-python@v7`, `setup-node@v7`, `upload-artifact@v7` sind konsistent.
`requirements-dev.txt` → `app/requirements.txt` → `engine/requirements.txt`
ist eine Kette ohne totes Paket (ruff, pytest, pytest-xdist, numpy, pandas,
holidays, tzdata — alle importiert). `web/package.json`: alle 8
Abhängigkeiten importiert (leaflet, lucide-react, apexcharts,
react-apexcharts, react, react-dom, 2× fontsource); alle 11
DevDependencies genutzt (happy-dom/fake-indexeddb in 10 bzw. 7 Dateien,
`@types/*` implizit über tsc). `.dockerignore` enthält `sample` (Verzeichnis
seit 0.78.0 weg) — harmlos.

| Bereich | Pfad / Symbol | Klasse | Warum Altlast / Status | Harter Nachweis (Grep / Call-Graph / CI / Docs) | Risiko bei Löschung |
|---|---|---|---|---|---|
| Betrieb | `.dockerignore:11` `sample` | B (harmlos) | Eintrag auf entferntes Verzeichnis | `ls sample` → nicht vorhanden | keins |
| Betrieb | `.github/workflows/tests.yml` `paths-ignore: docs/**, *.md` | C (Hinweis) | Ein reiner Phase-1-Doku-PR löst **keinen** CI-Lauf aus (auch `quality.yml` nicht: Pfade `web/**`, `app/**`). Phase 2 (Code) löst beide aus. | Workflow-Kopf | — |
| Betrieb | `docs/referenz/DATENWERKZEUGE.md` führt `run_replay.py`, `ablation_missingness.py`, `ops_acceptance.py` nicht | B (Indexlücke) | „Nachschlagewerk für `data-tools/`“ — drei Skripte fehlen; sie sind in [TODO](TODO.md)/[MISSINGNESS](../referenz/MISSINGNESS.md)/[BETRIEB](../betrieb/BETRIEB.md) beschrieben | `rg -c <name> docs/referenz/DATENWERKZEUGE.md` → 0 | keins |

## Schutzliste Klasse C

| Bereich | Pfad / Symbol | Klasse | Status | Harter Nachweis | Risiko bei Löschung |
|---|---|---|---|---|---|
| RP2 | `rp2/fallback_gui.py`, `rp2/cache_forecasts.py`, `rp2/*.service`, `rp2/journald.conf.d/*`, `web/rp2/*` | C | 24/7-Fallback; CI lädt `rp2/dist/` als Artefakt `rp2-read-edition` | 71 + 8 Tests (`test_rp2_fallback`, `test_rp2_cache`); [RP2](../betrieb/RP2.md) | Fallback ohne Test, Deployment-Artefakt fehlt |
| Store | `app/feedback.py:508` und `app/profiles.py:173` `_STORE_MIGRATIONS`, `tests/test_s3_store_integrity.py`, `tests/test_feedback.py` | C | Ledger-Migrations-Reader für alte JSON-Formate | `rg -w _STORE_MIGRATIONS` → je Modul Definition + Apply-Schleife | Altbestände unlesbar |
| Kompat | `app/server.py:28` `DEPRECATED_ROUTES`, `:45` `PERSONAL_READ_ROUTES`, `web/src/routing.ts` `?tab=woche/week/ich`-Aliase | C | dokumentierte Rückwärtskompatibilität (Sunset 2027); Aliase in README/UI versprochen | `rg -w DEPRECATED_ROUTES` → server.py; E2E `app.spec.ts` prüft Legacy-Routen | externe Clients/RP2 brechen |
| Tests | `tests/fixtures/b0_invariance.json` (`test_b0_invariance.py`), `tests/fixtures/score_parity.json` (`test_o21_score_parity.py`), `tests/fixtures/failover_stack.py` (`web/e2e/failover.spec.ts`) | C | Bitgleichheits-Fixture vor B0, Score-Paritäts-Vertrag, echter Failover-Stack für die Browser-Suite | je 1 Python-/TS-Leser; [ENGINE](../referenz/ENGINE.md) 731 | Invarianz-Regression weg |
| Tests | `tests/o27_py311_suite.txt`, `tests/data_tools_shim.py` | C | Pi-Teilmenge-Ratchet; lädt `data-tools/`-Skripte ohne Paket | siehe Bereich 3; `rg -w data_tools_shim` → 1 Test + Ratchet-Regel | 5 Testmodule ohne Loader |
| Code | `app/data.py:1322` `clear_publication_cache()` | C | von `tests/conftest.py` (autouse) und laut Changelog „für Werkzeuge und Tests“ | `rg -w` → 13 Treffer, 11 in Tests | Testisolation bricht |
| Code | `app/model_jobs.py:70` `HORIZON_COLUMNS` | C | Spaltenvertrag, von `test_model_jobs.py:108` asserted | `rg -w` → 3 | Vertragsprüfung weg |
| Code | `model_kind` `harmonic_ar2`/`ensemble`, Schalter `shared_draws`, `day_pair`, `calibration`, `law_floor`, `backtest_cache`, `m7_auto_apply` | C | dokumentierte Gegenprobe-/A/B-Schalter; `ensemble` bewusst gesperrt (`model_not_released`) | app/config.py-Kommentare, `app/model_contracts.py`, Compose-Weitergabe | Messpfad weg |
| Code | `app/config.py:62–63` Hinweis auf entfernte `TANKAPP_API_KEYS`/`TANKAPP_RATE_*` | C | dokumentiert die bewusste Entfernung (0.12.0) | siehe A5 | Historie geht verloren |
| Betrieb | `ops/nas/b11-cold-run.sh`, `ops/nas/measure-phase-b.sh`, `ops/quality/bench_overview.py`, `ops/nas/verify_restore.py` | C | Wiederholbare Messrezepte bzw. Restore-Verifizierer | siehe Bereich 4 | Betriebsabnahme ohne Werkzeug |
| Code | `app/station_realism.py:32` `closing_buffer_status`, `:114` `stability_discount_eur` | C | produktiv via `app/decide.py:36–39` | `rg -w closing_buffer_status` → decide.py:1269 | — (nur die drei A2-Funktionen sind zur Entscheidung gestellt) |

## Nebenbefunde außerhalb des Löschauftrags

Keine Altlasten, aber beim Audit aufgefallen (Phase 2 kann sie aufnehmen,
muss aber nicht):

- Vulture 100 %, Produktivcode (8): ungenutzte lokale Variablen bzw. Parameter
  `app/alarms.py:55 station_count`, `app/model_jobs.py:837 traceback`
  (`__exit__`-Parameter), `app/replay.py:711 cfg_`,
  `analysis/station_selection.py:929 fig_dir`, `rp2/fallback_gui.py:523 current_price`,
  `data-tools/export_influx.py:215 newurl` (`redirect_request`-Parameter),
  Signal-Handler-Parameter `signum` (app/server.py:1767, app/worker.py:219).
  Dazu 11 in `tests/` (nur im isolierten `tests/`-Lauf sichtbar: `want_duration`
  ×4, `metas_by_city` ×3, `settings_` ×2, `price_now`, `announced`).
- `web/tsconfig.json` enumeriert Einzeldateien (`src/readToken.ts`,
  `src/state/useOverview.ts`, …) statt `src`; alle Produktivdateien werden
  über Importe typgeprüft, **Testdateien und `e2e/` jedoch nicht** (24 Dateien
  laut `tsc --listFilesOnly`). Vitest prüft keine Typen.
- `web/src/features/overview/decision.ts`: `calibrationSample`,
  `calibrationTarget`, `priceBias` sind exportiert, aber nur intern genutzt
  (harmlos).
- `TANKAPP_STATIC_DIR` (gelesen in `app/config.py:139`) fehlt in den
  Betriebsdokumenten.
- `POST /api/v1/jobs/run` mit Body `{"job": name}` (app/server.py:1397) ist
  der Startknopf des System-Tabs (`SystemPage.tsx:128`), aber [API](../referenz/API.md)
  dokumentiert nur `POST /api/v1/jobs/{job}/run` — die Body-Variante fehlt
  in der Endpunkttabelle.
- `CONTRIBUTING.md` Stand 20.09.2026/0.59.1 — in
  [Prüfstände](../entwicklung/PRUEFSTAENDE.md) korrekt als „nicht gegen
  0.81.0 geprüft“ geführt; die 3.11-Aussage (B) ist der konkrete Fehler.

**Umsetzung (Phase 2):** siehe [Umsetzungsprotokoll](#phase-2--umsetzungsprotokoll-30112026) — einschließlich der Korrektur, dass die Env-Aussage zu `TANKAPP_STATIC_DIR` unvollständig war.

## Freigabe-Vorlage für Phase 2

Am 30.11.2026 hat der Maintainer (**kollb**) **alle** Kategorien freigegeben
(„Phase 1 und 2 komplett umsetzen“) und die zwei offenen A2-Fragen entschieden
(M7 → entfernen, P3 → entfernen). Abhaken = umgesetzt im Release 0.82.0; Details
im [Umsetzungsprotokoll](#phase-2--umsetzungsprotokoll-30112026).

- [x] **A1** — 18 Python-Symbole ohne jede Referenz entfernt (inkl. Kommentar
  `app/replay.py:60`).
- [x] **A2-M7** — M7-Archiv: ☑ Modul + 2 Tests entfernt, ENGINE/TODO/LUECKEN
  korrigiert. ☐ Schreibpfad verdrahten — **nicht gewählt**.
- [x] **A2-P3** — Stabilitätsabschlag: ☑ drei Funktionen + Tests entfernt,
  Changelog-Nachtrag; ☐ `cand["stability"]` im Live-Pfad befüllen — **nicht
  gewählt** (Vertrag `stability`/`risk_discount_eur`/`effective_net_eur` bleibt).
- [x] **A3** — 8 Test-Shims entfernt, Test-Zeilen umgestellt; `cache_info` bei
  der Umsetzung als C eingestuft (9. Shim bleibt).
- [x] **A4** — 4 Frontend-Exporte entfernt.
- [x] **A5** — `TANKAPP_RATE_ANON_*` aus beiden Playwright-Konfigurationen
  entfernt.
- [x] **B** — Dokumentation korrigiert (AGENTS.md 2, MICROCOPY §1/§3/§4e/§6/§7,
  API 4 + 2 Nebenbefunde, ANALYSE 3, QUALITAET 1, 26 Code-/Test-Zitate,
  1 Fehlermeldung, ENGINE/TODO/LUECKEN M7, 5× 3.11-Aussage, Dockerfile tzdata,
  2 Docstrings, DATENWERKZEUGE-Index, `.dockerignore`). Entscheidungen:
  MICROCOPY-Ratchet **nicht** wiederhergestellt (ehrlich dokumentiert);
  Sunset `/api/v1/stations` **nicht** zurückgenommen, Ablösung als TODO D2.
- [x] **Nebenbefunde** — `jobs/run` und `TANKAPP_*`-Pfade dokumentiert,
  zwei tote Parameter entfernt; `tsconfig`/`decision.ts` nur notiert.

## Phase 2 — Umsetzungsprotokoll (30.11.2026)

**Freigabe:** „Phase 1 und 2 komplett umsetzen“ (kollb, 30.11.2026). Die zwei
fachlich offenen A2-Punkte wurden vorab entschieden: **M7-Archiv → entfernen**,
**Stabilitätsabschlag → Berechnung entfernen, Vertrag behalten**. Umsetzung
als Release 0.82.0 auf `arena/f0b18644-tankapp` (PR #290). Jede Entfernung
war vorher mit dem Repo-weiten `rg` aus dem Nachweisprotokoll geprüft; nach
der Umsetzung lief derselbe `rg` für alle 40 Symbole → 0 Treffer in
Produktion, Tests, Doku, Ops, CI und `rp2/` (historische Erwähnungen im
Changelog ausgenommen).

### Umgesetzt nach Klasse

| Klasse | Umsetzung | Dateien |
|---|---|---|
| A1 (18) | Alle 18 Symbole per AST-genaus removal gelöscht; zwei verwaiste Kommentare (`app/worker.py` B24-Hinweis, `app/replay.py` Margen-Regel) auf die verbleibende Quelle umformuliert; fünf dadurch ungenutzte Importe (`calibration_job.py`, `replay_job.py`) via `ruff --fix` | `app/{calibration_job,data,gate_context,model_contracts,progress,replay,replay_job,route,thresholds,worker}.py`, `data-tools/{collect_prices,discover_stations,ingest_history}.py`, `engine/timeblocks.py` |
| A2-M7 | `app/m7_release.py` gelöscht; die zwei M7-Tests samt Import und Docstring-Punkt aus `tests/test_a70_release_blocker.py` entfernt (11 Tests bleiben) | ENGINE §„Entscheidungsfreigabe“, TODO (Statusmodell), LUECKEN (Implementierter Stand + neue Zeile „Bewusste Grenzen“), CHANGELOG 0.82.0 |
| A2-P3 | `price_stability`, `effective_price`, `closed_night_outlier_mask`, interner `price_phases` und die vier nur dort genutzten Konstanten entfernt; Modul besteht aus `closing_buffer_status` + `stability_discount_eur`; `tests/test_station_realism.py` auf den Verbraucher-Vertrag umgestellt (ein neuer Vertragstest statt drei Berechnungs-Tests, 16 Tests grün) | `app/station_realism.py`, `app/decide.py` (Kommentar), `tests/test_station_realism.py`, API.md (P3-Absatz), LUECKEN, CHANGELOG 0.82.0 + Nachtrag bei 0.79.0 |
| A3 (8) | `run_tasks`, `overview_etag`, `window_p`, `read_unsynced`, `spans_break`, `seasonal_scale`, `analysis_dir`, `law_floor_label` aus dem Produktionscode entfernt; Tests rufen die produktive Funktion (`ModelTaskPool` über den Test-Helfer `tests/model_jobs_shim.py` nach dem Vorbild `data_tools_shim.py`, `read_etag`, `window_p_details`, `scan_unsynced`, `breaks_within`, `seasonal_scale_detail`, `analysis_path`); Docstrings `app/data.py`/`app/law.py` korrigiert. **`cache_info` bleibt als C** | `app/{model_jobs,data,pside,law}.py`, `engine/{models,regimes}.py`, `data-tools/{upload_influx,polling_plan}.py`, 13 Testdateien |
| A4 (4) | `GateStage`, `formatChartEuros/Percent/Time`, ihre Re-Exports und der nur dort genutzte `percentFmt` entfernt; `tsc --noEmit` grün | `web/src/features/lab/logic.ts`, `web/src/components/charts/{apexTheme,index}.ts` |
| A5 (2) | Env-Zeilen und die sie begründenden Kommentare entfernt | `web/playwright.config.ts`, `web/playwright.demo.config.ts` |
| B (18) | AGENTS.md: zwei Pfade; MICROCOPY §1 Baustein `UpdateBanner.tsx`, §3 Tabelle mit den realen Formattern (`centsPerLiter`, `euros`, `kilometers`, `countLabel`, `deNumber`, `timeLabel`, `clockLabel`) und dem Hinweis, dass es keine km/h- und €/h-Formatter gibt, §4e/§6 ohne `TECH_TEXT_ALLOWED`, §7 ehrlich (nur `format-convention.test.ts` existiert); API.md vier tote GUI-Pfade, ANALYSE.md drei, QUALITAET.md eine; 25 Code-/Test-Zitate → `docs/archiv/README.md` mit Berichtsname und „nicht im Bestand“; nutzergewandte Fehlermeldung → BETRIEB-Abschnitt; M7-Texte; CHANGELOG-Nachtrag; 3.11-Aussagen ×5; Dockerfile-Kommentar; zwei Docstrings; Playwright-Kommentare; Sunset-Einschränkung in API.md | siehe Zeilen in Bereich 2–4 |
| Nebenbefunde | `POST /api/v1/jobs/run` in Endpunkttabelle und Detailabschnitt; Pfade-/Env-Variablen der App als Tabelle in BETRIEB (neuer Unterabschnitt, TOC-Eintrag); Vulture: `build_alarms(station_count)` und `build_report(fig_dir)` als tote Parameter entfernt (fünf Aufrufer), vier Protokollparameter nur umbenannt; `tsconfig`/`decision.ts` nur notiert | `docs/referenz/API.md`, `docs/betrieb/BETRIEB.md`, `app/alarms.py`, `app/data.py`, `analysis/station_selection.py`, 5 Testdateien |

### Entscheidungen bei offenen Alternativen

- **MICROCOPY-Ratchet nicht wiederhergestellt.** Ein neuer `microcopy.test.ts`
  mit Streichliste wäre ein eigener Auftrag (und würde die heutigen Anzeigen
  auf die ausgemusterten Wörter prüfen — ein Copy-Audit, keine Bereinigung).
  §6 und §7 sagen jetzt, dass die Regel nur bei Review greift.
- **Sunset `GET /api/v1/stations` nicht zurückgenommen.** Die Route bleibt
  in Funktion und markiert; API.md nennt die Einschränkung, und die Ablösung
  ist als Aufgabe **D2** in TODO eingestellt (vor 01.09.2027).
- **`cache_info` → C** (Begründung in der A3-Zeile).

### Korrekturen an Phase-1-Feststellungen

- **B zählt 18, nicht 17** — die Tests-Zeile in Bereich 3 war in der Legende
  nicht mitgezählt.
- **„Kein Env-Flag mit Leser ohne Doku außer `TANKAPP_STATIC_DIR`“ war falsch.**
  Beim Einlösen des Nebenbefunds zeigte sich, dass die gesamten Pfad-Overrides
  aus `app/config.py` (`TANKAPP_DATA_DIR`, `TANKAPP_ARCHIVE_DIR`,
  `TANKAPP_POLLING_FILE`, `TANKAPP_INFLUX_ENV`, `TANKAPP_NETRC`) und
  `TANKAPP_HISTORY_DAYS`, `TANKAPP_MODEL_FUELS`, `TANKAPP_DAYPAIR` in keinem
  Dokument stehen; ebenso die nur von `nas-up`/Compose gesetzten
  `TANKAPP_WEB_PORT`, `TANKAPP_UID`, `TANKAPP_GID`,
  `TANKAPP_CONTAINER_BACKUP_DIR`. Alle stehen jetzt in BETRIEB.
- **`current_price` in `rp2/fallback_gui.py`** ist ein dokumentierter
  Kompatibilitätsparameter („never a decision input“) → nicht angefasst.
- **`effective_net_eur`** zieht den €/L-Abschlag direkt vom €-Nettobetrag ab,
  nicht mal Liter — wirkungslos, solange der Abschlag 0 ist; als Hinweis in
  LUECKEN festgehalten, kein Code-Eingriff (keine Feature-Verdrahtung).
- **Vulture-Treffer in Tests** (11) sind Signaturparameter von Stubs, die die
  echte Signatur spiegeln müssen → bewusst nicht umbenannt.

### Zweite Nachprüfung (30.11.2026, auf Rückfrage „bist du dir sicher?“)

Unabhängige Methoden, nicht die Skripte der Umsetzung:

1. **AST-Scan aller 201 getrackten Python-Dateien** nach `Name`-, `Attribute`-,
   `FunctionDef`-Knoten und String-Literalen für die 36 Python-Symbole →
   **Produktionscode 0 Treffer**; Rest nur der Test-Helfer `run_tasks` in
   `tests/model_jobs_shim.py` und Docstring-Nennungen („entfernt“). Die vier
   TS-Symbole: `rg -w` über `web/src`, `web/rp2`, `web/e2e`, `web/*.ts` → 0.
2. **Ersatzsemantik gegen die entfernten Wrapper** (aus `59eebec` gelesen):
   `seasonal_scale` war `seasonal_scale_detail(...)["scale"]` ✓;
   `spans_break` war `bool(breaks_within(...))` ✓; `window_p_details` hat
   dieselben Defaults wie `window_p` (`SURROUNDING_HOURS`, `2.0`) ✓;
   `read_unsynced` war `scan_unsynced(...).rows` ✓. `ModelTaskPool.__init__`
   (`series_map, cfg, origin, workers, cache_dir, shared_draws, model_kind,
   day_pair, regime_active`) passt positionsgenau auf den Helfer ✓.
3. `python -m compileall` über app/engine/data-tools/analysis/rp2/ops/
   tankapp.py ✓; die geänderten data-tools-Skripte per
   `spec_from_file_location` importierbar ✓. Ein pauschaler Import aller
   `ops/`-Skripte ist **kein** geeignetes Prüfmittel (CLI-Module ohne
   `__main__`-Wache starten Messläufe/Dienste) — abgebrochen, keine
   Nebenwirkung geblieben (Arbeitsbaum sauber, keine Listener).
4. **Jede neue Doc-Aussage gegen den Code geprüft:** 160 Backtick-Pfade in
   den geänderten Docs auf Existenz (Rest = Historie-/„früher“-Nennungen);
   Formatter-Tabelle, P3-Felder, Env-Tabelle, Payload-Felder je am Code
   nachgelesen.

**Befunde — alle korrigiert:**

- **Erfundene Referenz:** TODO D2 nannte „E2E `stations.spec.ts`“; die Datei
  gibt es nicht (Specs: `app`, `demo`, `failover`, `mobile`). → korrigiert.
- **Eigene Fehlaussage:** ANALYSE.md behauptete nach meinem Edit, die
  `/heatmap`-Payload enthalte „die Texte der ‚günstigsten Stunde‘“. Falsch —
  `build_heatmap` liefert `matrix`, `counts`, `reference_counts`, `points`,
  `basis`, `range_from/to`, `law_floor`; weder `best_hour` noch Texte. Dabei
  zeigte sich: Der ganze Abschnitt „Günstigste Stunde, Gleichstand und
  Reichweite“ (`MIN_HEATMAP_POINTS/_CELLS_PER_DAY/_REFERENCE`, „dünn“-
  Markierung, Satzebene) hat **keinen Code mehr**, weder Server noch GUI —
  jetzt als Historie gekennzeichnet. **Neuer B-Fund, in Phase 1 nicht erfasst.**
- **Vier weitere Nennungen von `web/src/components/ui.tsx`**
  (DOKUMENTATION.md, KONZEPT.md, UI.md, LUECKEN.md) — Phase 1 hatte nur
  AGENTS.md erfasst → auf `components/ui/` korrigiert. Ebenso API.md
  „Siehe `web/src/data.ts` messages“ (Fehlercodes): die GUI zeigt Codes roh,
  es gibt keine Tabelle → korrigiert.
- **Zählungen:** CHANGELOG „26 Zitate → Archiv-Verzeichnis“ → 25 (+1
  Fehlermeldung → BETRIEB); A3-Zeile „12 Testdateien“ → 13; MICROCOPY-Satz zu
  km/h präzisiert (Rohwert + Einheit als Text, Eingabefeld mit Einheit im
  Label).
- **Bestätigt ohne Änderung:** alle 40 Symbole ohne Produktionsbezug;
  Shim-Signaturen; Ledger (Stand-Zeilen ↔ Prüfstandsliste); 0 kaputte Links;
  Docs-Guards 70 passed; CI-Runs 46412897799 und 46413534780 grün inklusive
  beider Browser-Suiten.

### Verifikation nach der Umsetzung

Alle Befehle vom Repository-Root, Python 3.11.2, ruff 0.17.6, Node 22.22.3.

| Prüfung | Ergebnis |
|---|---|
| `python -m ruff check .` | All checks passed |
| `python -m ruff format --check .` | 237 Dateien formatiert (vorher: 10 Dateien außerhalb des CI-Pfads driftig — reine Formatierung, AST-gleich geprüft) |
| `python -m pytest -q -n auto` | **1633 passed**, 0 failed (285 s). Vorher sammelte die Suite 1637 Tests; die Differenz −4 sind genau die entfernten Tests (2× M7-Archiv, netto 2× Stabilitätsberechnung) |
| `npm --prefix web test` (vitest) | 23 Dateien, **161 Tests passed** (wie Baseline) |
| `npm --prefix web run build` (tsc + vite + rp2) | tsc ohne Fehler, `vite build` ✓, `build:rp2` ✓ |
| `npm --prefix web run test:e2e` | **Im Sandkasten nicht ausführbar**: Playwright-Chromium fehlt, der Download vom Playwright-CDN ist in der Sandbox blockiert (nur 22 Launcher-Fehler, kein Test lief). Beide Suiten fährt der CI-Job `web` (`.github/workflows/tests.yml`, installiert Chromium selbst) nach dem Push: **Run 46412897799 → `test:e2e` ✓** (22 Spec-Dateien), `engine (3.12)` ✓ |
| `npm --prefix web run test:e2e:demo` | dito (27 Launcher-Fehler, kein Test lief). Die E2E-Specs importieren keines der entfernten Symbole (`rg` über `web/e2e`: 0). **CI-Run 46412897799 → `E2E ohne Mocks gegen den Demo-Stack` ✓**; `quality`-Workflows (Lighthouse, Load) ✓ |
| Link-/Anker-Prüfung (`/tmp/docaudit.py`, alle getrackten Markdown-Dateien) | 0 kaputte Links/Anker, 0 Verwaiste |
| Tabellenformat dieses Berichts (6 Spalten, Kopfzeile) | 13 Tabellen, 97 Zeilen, 0 abweichende Spaltenzahlen |
| Docs-Guards `tests/test_operations.py tests/test_ledger_drift.py tests/test_glossary.py` | 70 passed |
| `rg -w` über alle 40 A-Symbole (ohne Changelog, ohne dieser Bericht) | 0 Treffer in Code/Tests/Doku; `run_tasks` nur noch als Test-Helfer in `tests/model_jobs_shim.py` |

## Nachweisprotokoll

Alle Befehle vom Repository-Root, Python 3.11.2, ruff 0.17.6, vulture 2.16
(`pip install -r requirements-dev.txt vulture`), Node 22.22.3
(`npm --prefix web ci`).

```bash
# Basis
python -m ruff check . && python -m ruff format --check app tankapp.py data-tools/polling_plan.py engine data-tools/export_influx.py tests
python -m pytest -q -n 2
npm --prefix web test && npm --prefix web run build

# Statische Totcode-Suche
python -m vulture app engine data-tools analysis rp2 ops tankapp.py --min-confidence 60
python -m vulture tests --min-confidence 90

# Symbol-Referenzen (Wortgrenze) über alle Git-Dateien, je Bereich
git grep -n -w -- '<Symbol>' -- app engine data-tools rp2 ops tankapp.py   # Code
git grep -n -w -- '<Symbol>' -- tests                                        # Tests
git grep -n -w -- '<Symbol>' -- docs web .github                             # Doku/GUI/CI

# Dynamische Aufrufe (Gegenprobe)
rg -n "getattr\(|importlib|import_module|globals\(\)|locals\(\)|\beval\(|\bexec\(|__getattr__|__import__" app engine data-tools rp2 analysis ops tankapp.py

# Modul-Importeur-Graph (AST) und Test-only-Symbole: Skripte aus diesem Audit
# (AST über git ls-files; Zählung je Datei, Ausschluss der Definitionszeile)

# Frontend
cd web && npx tsc --noEmit --listFilesOnly | grep -E "/web/(src|rp2|e2e)/" | sort
rg -w 'GateStage|formatChartEuros|formatChartPercent|formatChartTime' src rp2 e2e

# Doku: Links, Anker, Verwaiste, Backtick-Pfade
python3 tests/test_operations.py::test_local_documentation_links_exist  # via pytest
rg -o 'docs/archiv/[A-Za-z0-9_.-]+\.md' --include=*.py --include=*.md . | sort -u | while read p; do [ -e "$p" ] || echo "MISSING $p"; done
rg -n "python-version: \[" .github/workflows/tests.yml
```

Gegenstände, die geprüft und **nicht** beanstandet wurden: alle 12 CLI-
Subcommands (tankapp.py: serve, nas-up, refresh-models, history-sync, add-city,
activate-polling; engine: bootstrap, inspect, fit, backtest, forecast,
compare-stations) haben Doku-/Ops-/Test-Referenzen; von 31 API-Routen-Literalen
in `app/server.py` stehen 30 in [API](../referenz/API.md) oder werden vom Client
genutzt (einzige Lücke: `POST /api/v1/jobs/run`, Nebenbefund); die 9 RP2-Routen
inklusive `nas-check`/`forecasts` sind in [RP2](../betrieb/RP2.md) beschrieben;
keine doppelte CSS-Datei; kein totes npm-Paket; kein Env-Flag mit Leser ohne
Doku außer `TANKAPP_STATIC_DIR` **(Phase-2-Korrektur: diese Aussage war
unvollständig — 13 weitere Variablen ohne Doku, siehe
Umsetzungsprotokoll → „Korrektur an Phase-1-Feststellungen“)**.
