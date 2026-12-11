# AGENTS.md — TankApp: Kurzanleitung für KI-Agenten

> Stand: 11.12.2026 · App-Version **0.89.0**
> Diese Datei ist der Projektüberblick und die verbindliche
> Arbeitsanleitung für Agenten. Werkzeuge, die nur `CLAUDE.md` lesen,
> finden dort einen Zeiger hierher. Menschlicher Einstieg:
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

## Produkt und Entscheidungen

- **Jetzt oder warten:** aktueller Preis gegen mögliche Minima im zulässigen
  Zeitraum bis `latest_by`; Draws liefern Ereigniswahrscheinlichkeit und
  ein mit Tankmenge skaliertes Potenzial. Dieses ist keine garantierte oder
  arithmetisch erwartete Ersparnis.
- **Hier oder woanders:** Preisvorteil abzüglich Sprit- und Zeitkosten des
  Umwegs; gemeinsame Draws modellieren Abhängigkeiten zwischen Stationen.
  Bei frischer Referenz kann deren beobachteter Preis konstant eingehen.
- **Heute oder später:** verfügbare Zeitfenster bis zum Tankbedarf; längere
  Prognosebänder sind nicht automatisch kalibriert. Ein physischer Tankstand
  begrenzt die nutzbare Menge; `what_if` ist keine ausführbare Empfehlung.
- **Feedback:** Markt-Backtest, abgerechnete Advice-Snapshots und tatsächliche
  Tankbelege/Wallet sind getrennt. Ein Intent oder guter Advice beweist keine
  persönliche Ersparnis. Episoden bündeln Snapshots bis Beleg oder Verfall.

## Statistisches Modell und Freigabe

1. **Daten:** Der Pi pollt Stadtsets im Round-Robin; ein Request pro 300 s
   ist ein gemeinsames Budget, keine Frischegarantie pro Stadt. NAS-Archiv
   und Live-Polls sind getrennte Bezugswege; Archiv ersetzt verlorene eigene
   Polls nicht. Das Training nutzt standardmäßig die letzten 42 Tage.
2. **Modell:** Default `profile_ar2`: zeitliches Preisprofil plus AR(2) für
   Residuen und adaptiver Niveauanker. `harmonic_ar2` und `ensemble` sind
   Alternativen, nicht der Default. Für Modell und publizierte Pfade gilt die
   implementierte 12-Uhr-Regel; die Projektion ist keine Datenkorrektur.
3. **Unsicherheit:** Block-Bootstrap erzeugt gemeinsame Pfade über Stationen;
   Day-Pair zieht benachbarte Tage und fällt ohne zulässige Paare auf
   unabhängige Tage zurück. 24-, 72- und 168-h-Quantile und Fensterereignisse
   entstehen aus Pfaden, nicht aus einer angenommenen Normalverteilung um
   den Median. Fehlende Bootstrap-Residuen werden aktuell mit 0 imputiert.
4. **Kalibrierung:** Optionale monotone PIT-Rekalibrierung gilt nur für 24 h,
   nach zeitgetrennter Prüfung und frühestens im Folgelauf; Herkunft und
   Regime-Blackout zählen. 72/168 h bleiben unkalibriert; ACI ist nicht aktiv.
   Technische `calibrated`-Pfade allein erlauben noch keine Handlung.
5. **Güte und Handlung:** Das Ledger-Gate trennt Vertragskohorten nach
   Kraftstoff, Modell, Kalibrierungsmodus, Entscheidungsvertrag und Regime.
   Live und zulässiger Point-in-Time-Replay zählen als Gate-Evidenz, werden
   aber getrennt ausgewiesen; Wallet und 30-Tage-Bilanz bleiben live. Ab
   30 Fällen ist eine **vorläufige**, gesondert validierte Kalibrierung
   möglich, ab 100 die volle Gate-Prüfung — Stückzahlen allein geben nichts
   frei. Brier-Referenzen, Unsicherheit und weitere Prüfungen sind relevant.
   Zusätzlich braucht die Handlung aktuelle Evidenz (u. a. frischer Preis,
   offene Station, gültiges Modell, vollständige Pfade, veröffentlichte
   Güte). Sonst `decision_ready=false` mit `blocking_reasons`; freigegebene
   Handlungen enden mit `valid_until`. Physische Tankwarnungen bleiben möglich.

**Grenzen:** Keine Modellgüte oder Betriebsabnahme aus Softwaretests ableiten;
für reale Freigabe und offene Nachweise [Projektstand](docs/planung/LUECKEN.md)
prüfen. Methodik und Details: [Konzept](docs/produkt/KONZEPT.md),
[Engine](docs/referenz/ENGINE.md), [Replay](docs/referenz/REPLAY.md),
[Modell-ADR](docs/adr/0003-MODELL-UND-FREIGABE.md). Bei Änderungen gilt der
Code und die jeweilige Fachreferenz; dieser Überblick ersetzt sie nicht.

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
- **Skills: Regeln hier, Abläufe dort.** Dauerhaft geltende Fakten und
  Regeln stehen in dieser Datei. Mehrschrittige Task-Abläufe liegen als
  Skill in `.agents/skills/<name>/SKILL.md` (offener Agent-Skills-Standard,
  `name` und `description` im Frontmatter). `CLAUDE.md` bleibt ein
  Zeiger auf diese Datei; Claude Code findet die Skills über Verweise in
  `.claude/skills/`. `tests/test_agent_skills.py` prüft Form, Größe und
  Erreichbarkeit beider Pfade.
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
  Den Ablauf führt der Skill
  [`tankapp-release`](.agents/skills/tankapp-release/SKILL.md).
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

## Skills für wiederkehrende Abläufe

Dauerhaftes Wissen steht in dieser Datei; nur echte Task-Abläufe werden
Skills. Sie liegen unter `.agents/skills/` (Codex, Copilot, Cursor und
viele weitere lesen diesen Pfad direkt) und sind für Claude Code über
`.claude/skills/` verlinkt.

| Skill | Wann laden |
|---|---|
| [tankapp-release](.agents/skills/tankapp-release/SKILL.md) | Release: `app/version.py`, Changelog, Stand-Zeilen, Bundle, CI-Spiegel, Push |
| [tankapp-doku-pflege](.agents/skills/tankapp-doku-pflege/SKILL.md) | Dokument anlegen, verschieben, umbenennen oder archivieren |
