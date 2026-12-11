# CLAUDE.md — TankApp: Kurzanleitung für KI-Agenten

> Stand: 11.12.2026 · App-Version **0.89.0**
> Diese Datei ist der Projektüberblick für Agenten (z. B. Claude Code).
> Verbindliche Arbeitsregeln stehen in [AGENTS.md](AGENTS.md) — bei
> Widerspruch gilt: Code > `AGENTS.md` > diese Datei. Menschlicher Einstieg:
> [README.md](README.md), Gesamtindex der Doku: [docs/README.md](docs/README.md).

## Was ist TankApp?

TankApp beantwortet mit echten Tankstellenpreisen drei Fragen:
**Jetzt oder warten? Hier oder woanders? Heute oder später?**
Preisbeobachtung, Modellprognose und persönliche Tankbilanz bleiben
dabei getrennt. Preisdaten stammen von MTS-K über Tankerkönig
(**CC BY 4.0**); Polling läuft 06:00–24:00 Uhr mit einem gemeinsamen
Budget von einem Request pro 300 Sekunden.

## Systemarchitektur

- **Pi/RP2:** Collector, RAM-Puffer, Upload zum NAS. Optional Port 8000
  als NAS-Proxy mit lesender Fallback-Oberfläche (`rp2/`).
- **NAS:** Archiv, InfluxDB, Aufbereitung, Modell-Läufe, API und Web-GUI
  auf Port 1355. Persönliche Belege und Jobzustände liegen in `runtime/`.
- **PC/Handy:** nur Browser; der PC ist kein Dauerdienst.

Modell-Default ist `profile_ar2` (gemeinsame Bootstrap-Ziehung,
Day-Pair-Blöcke). Empfehlungen brauchen das M7-Ledger-Gate und die
Freigabekette (frische Preise, gültiger Prognosezeitraum, produktiver
Modellvertrag, Regime-Prüfung, vollständige Pfade, veröffentlichte
Güte). Ohne diese Evidenz bleibt `decision_ready=false` — messbar in
`/v1/health`, Sperrgründe in `blocking_reasons`. Eine freigegebene
Handlung ist befristet (`valid_until`). Details:
[Konzept](docs/produkt/KONZEPT.md), [Projektstand](docs/planung/LUECKEN.md).

## Repository-Struktur

```text
app/          NAS-App, API, Decision Layer, Ledger und Jobs
engine/       Aufbereitung, Modelle, Bootstrap und Backtest
data-tools/   Collector, Upload, Archiv-Sync und Datenpflege
analysis/     Offline-Selektion und Analysewerkzeuge
web/          React-GUI (web/src/) sowie Unit- und Browser-Tests
rp2/          NAS-Proxy, Prognose-Cache und Leseausgabe (einzige RP2-Oberfläche)
ops/          Deployment (ops/nas/), Backup und Qualitätsmessung
tests/        Python-Tests
docs/         Thematische Dokumentation; Einstieg: docs/README.md
tankapp.py    CLI-Einstieg (serve, nas-up, refresh-models, history-sync, …)
```

## Technik

- **Python 3.12** (NAS-Bild und CI), **3.11** (Pi-Collector, Teilmenge in
  `tests/o27_py311_suite.txt`); **Node 22** für das Frontend.
- Backend: Standardbibliothek plus `app/requirements.txt` /
  `engine/requirements.txt` (u. a. numpy, pandas, holidays).
  Frontend: React 19, TypeScript, Vite, Tailwind 4, Vitest, Playwright.
- Version steht in einer Stelle: `app/version.py` (`VERSION`, daneben
  `BUILD_COMMIT` für `/v1/health`).

## Starten und Entwickeln

```bash
python -m pip install -r requirements-dev.txt
npm --prefix web ci
npx --prefix web playwright install chromium   # einmalig, für E2E

python tankapp.py serve        # lokale Vorschau nach dem Web-Build
python tankapp.py serve --jobs # mit Hintergrundjobs
python tankapp.py nas-up       # NAS-Dauerbetrieb (GUI, API, Jobs)
```

Umgebung und Prüfsequenz im Detail: [CONTRIBUTING.md](CONTRIBUTING.md).

## Prüfungen vor Commit/Push

Vor jedem Commit den kompletten CI-Spiegel aus
`.github/workflows/tests.yml` lokal fahren und erst pushen, wenn alles
grün ist — rote CI-Läufe durch Pushen „testen“ ist verboten. Kurzform
(ausführlich in [AGENTS.md](AGENTS.md)):

```bash
python -m ruff check app tankapp.py data-tools/polling_plan.py data-tools/collect_prices.py engine data-tools/export_influx.py data-tools/upload_influx.py data-tools/ab_backtest.py tests
python -m ruff format --check app tankapp.py data-tools/polling_plan.py engine data-tools/export_influx.py data-tools/ab_backtest.py tests
python -m pytest -q -n auto
npm --prefix web test && npm --prefix web run build
npm --prefix web run test:e2e
npm --prefix web run test:e2e:demo
```

Danach committen **und** den Arbeitsbranch pushen; im Abschluss Commit
und tatsächlichen Push-Status nennen. Kein Force-Push.

## Regeln, die nie verletzt werden

- **Keine Secrets in Git:** `config.local.json`, `data/`, `runtime/`,
  API-Keys, `.env`-Dateien und private Koordinaten sind ausgeschlossen
  (`.gitignore`) und bleiben es.
- **Doku: ein Ort, ein Index.** Fachliches steht in `docs/`-Unterordnern,
  `docs/README.md` ist der einzige Gesamtindex. Im Root bleiben nur
  `README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `CLAUDE.md` und
  technisch erforderliche Dateien. Dateinamen in ASCII-Großbuchstaben,
  Stand-Zeile und Inhaltsverzeichnis oben. Offene Aufgaben nur in
  `docs/planung/TODO.md`, Grenzen in `docs/planung/LUECKEN.md`.
- **Nutzertexte** folgen [MICROCOPY](docs/produkt/MICROCOPY.md):
  „ehrlich, knapp, handlungsleitend“, `„…“`, Zahlen/Einheiten nur über
  `web/src/utils/format.ts` (€/L, ct/L, Europe/Berlin).
- **Eine GUI:** Die Live-App in `web/src/` ist die einzige Oberfläche;
  keine zweite Konzept-Ansicht zurückbringen.
- **`rp2/dist/` frisch halten:** Nach Web-Änderungen
  `npm --prefix web run build:rp2` und das Bundle mitcommitten —
  sonst wird die CI rot.
- **Release:** `app/version.py` und `docs/releases/CHANGELOG.md`
  gemeinsam pflegen. Redaktionelle Änderungen sind kein App-Release.
- **Kein „fertig“ ohne Abnahme:** Ein Softwaretest ist weder Nachweis
  für Modellgüte noch Geräteabnahme.

## Wo finde ich was?

| Aufgabe | Dokument |
|---|---|
| Pi und NAS einrichten | [Installation](docs/betrieb/INSTALL.md) |
| Dienste, Backup, Fehlersuche | [Betrieb](docs/betrieb/BETRIEB.md) |
| Produkt und Grenzen | [Konzept](docs/produkt/KONZEPT.md) |
| Navigation und Anzeige | [UI](docs/produkt/UI.md) |
| Nutzertexte | [Microcopy](docs/produkt/MICROCOPY.md) |
| Architektur und Datenfluss | [Architektur](docs/architektur/ARCHITEKTUR.md) |
| Endpunkte und Payloads | [API](docs/referenz/API.md) |
| Implementierung und offene Abnahmen | [Projektstand](docs/planung/LUECKEN.md) |
| Offene Aufgaben | [TODO](docs/planung/TODO.md) |
| Test- und Qualitätsstandards | [Qualität](docs/entwicklung/QUALITAET.md) |
| Release-Historie | [Changelog](docs/releases/CHANGELOG.md) |
