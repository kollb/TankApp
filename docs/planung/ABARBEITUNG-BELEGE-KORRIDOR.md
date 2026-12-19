# Abarbeitung: Belege/Bilanz entfernen, Prognose verbessern, 0-6-Uhr-Korridor

> Stand: 16.12.2026 · App-Version 0.90.0
> Arbeits-Checkliste. Kanonische Aufgabenliste bleibt `docs/planung/TODO.md`.

## Inhaltsverzeichnis

- [Ziel](#ziel)
- [Nicht verhandelbar](#nicht-verhandelbar)
- [Befund aus Code](#befund-aus-code)
- [A1: Belege und Bilanz aus dem Produktpfad entfernen](#a1-belege-und-bilanz-aus-dem-produktpfad-entfernen)
- [A2: 0-6-Uhr-Korridor in Prognose vs. Ist entfernen](#a2-0-6-uhr-korridor-in-prognose-vs-ist-entfernen)
- [A3: Prognose-Features mit echtem Hebel](#a3-prognose-features-mit-echtem-hebel)
- [Abnahme](#abnahme)

## Ziel

Drei Änderungen sauber abgrenzen, damit keine unbeabsichtigte Nebenwirkung die
Modellbewertung beschädigt:

1. Belege/Bilanz entfernen, weil sie nicht genutzt werden.
2. Den störenden 0-6-Uhr-Korridor im Chart „Prognose vs. Ist-Preise“ entfernen.
3. Nur solche Statistik-Features planen, die die Preisprognose real verbessern
   können.

## Nicht verhandelbar

- **Lernfortschritt / Trefferquote dürfen nicht verlorengehen.** Dazu gehören
  mindestens: Forecast-Snapshots, `actuals.jsonl`/Backtest-Istwerte,
  `decision_outcomes.jsonl`, Modellhistorie, Replay-/Gate-Evidenz und die
  bestehenden Güte-/Trefferquoten-Anzeigen.
- Belege/Bilanz sind **nicht** dasselbe wie Forecast-Lernprotokoll. Entfernen
  darf nur die persönliche Beleg-/Wallet-/Bilanz-Funktion, nicht die
  Modellbewertung.
- Keine neue Scheingenauigkeit: entfernte Nachtstunden im Chart nicht als
  fehlende Messung „glätten“; sie werden nur nicht angezeigt.

## Befund aus Code

### Belege/Bilanz wirken nicht auf die Preisprognose

- Die Preisprognose wird im Engine-Pfad erzeugt (`engine/models.py`,
  `engine/bootstrap.py`, Forecast-Build in `app/`). Dort gibt es keine
  Abhängigkeit zu Belegen/Wallet.
- `app/decide.py` liest `wallet`/Receipt-Statistik nur für
  **Personalisierung der Fenster-Rangfolge** (`wh_profile`/`wh_hours` in
  `_rank_windows`/Fenster-Auswahl) und für die Anzeige (`personalization`,
  `wallet`-Block). Das gewichtet, welches Zeitfenster zum Nutzer passt, **nicht**
  die vorhergesagte Preisverteilung oder p_best/Quantile der Tankpreise.
- `engine/selection.py` nutzt bereits ein Default-Zeitprofil
  (`default_weekday_profile` / `normalized_profile`) für Verfügbarkeitsgewichte;
  Receipts sind dafür nur optionaler Personalisierungs-Input.

**Folge:** Belege/Bilanz können entfernt werden, ohne die Prognose oder die
Preis-Wahrscheinlichkeiten zu ändern. Entfernt wird nur Personalisierung/UX
(„Belege & Bilanz“, Wallet-Zusammenfassung, Receipt-Outbox/API/Store-Pfade).

### 0-6-Uhr-Korridor

- `web/src/features/lab/ForecastVsActualChart.tsx` zeigt Prognose und Ist über
  die komplette Zeitachse (`xaxis.type=datetime`, keine Stundenfilterung).
- `web/src/components/charts/historySeries.ts` verbindet in 3d/7d gültige
  Ist-Punkte über Nachtlücken bis `gapLimitHours` (Default 16 h). Das kann
  nachts einen optisch flachen „Korridor“/Strich erzeugen, obwohl 0-6 Uhr für
  den Nutzer kein relevanter Tankzeitraum ist.
- Der Wochen-Heatmap-Chart hat bereits einen separaten Nacht-Toggle
  (`00–05 Uhr`); „Prognose vs. Ist“ nicht.

## A1: Belege und Bilanz aus dem Produktpfad entfernen

- [ ] **Umfang festziehen (vor Code):** Entfernen = UI-Tab „Belege & Bilanz“,
  Receipt-Formular/Outbox-Flow, Wallet/Bilanz-Anzeige, zugehörige API-Calls.
  Nicht entfernen = `actuals`, Forecast-Snapshots, Decision-Log/Outcomes,
  Backtest/Gate, Modellhistorie.
- [ ] Frontend: Route/Tab `belege` aus `AppShell`/Navigation entfernen;
  `FillsPage` und nur dafür nötige UI-Texte/Tests entfernen oder ersetzen.
- [ ] Frontend API/State: `fills`/`wallet`/receipt-outbox Aufrufe aus
  `web/src/api/*` und `web/src/api/outbox.ts` nur soweit entfernen, wie sie
  ausschließlich Belege/Bilanz bedienen.
- [ ] Backend: Fills/Wallet-Endpunkte und Store-Nutzung prüfen. Wenn keine
  anderen Nutzer existieren, Endpunkte/Store-Funktionen entfernen; sonst sauber
  deprecaten. Keine Forecast-/Actual-/Outcome-Pfade anfassen.
- [ ] `app/decide.py`: Personalisierung aus Receipts (`wh_profile` aus Wallet,
  `personalization`/`wallet`-Antwortblöcke) entfernen oder auf neutrales
  Default-Profil vereinfachen. Entscheidungskern darf gleich bleiben.
- [ ] `engine/personalization.py` + zugehörige Tests: entfernen nur wenn nach
  A1 kein Produktpfad mehr darauf zeigt.
- [ ] Doku/Microcopy: „Belege & Bilanz“/„Tankbeleg“ aus README/UI/BETRIEB/
  MICROCOPY/API entfernen oder als entfernt markieren.
- [ ] Tests: betroffene UI-/API-/Decide-Tests an neuen Umfang anpassen;
  Snapshot/Actual/Outcome/Gate-Tests unverändert grün.

**Risiko:** Wallet/Receipt-Strukturen hängen an `savings_ledger`/Store; beim
Entfernen keine Outcome-/Replay-Dateien löschen.

## A2: 0-6-Uhr-Korridor in Prognose vs. Ist entfernen

- [ ] Produktentscheidung festhalten: sichtbarer Zeitraum für
  „Prognose vs. Ist-Preise“ standardmäßig **06:00–23:59** lokal (Europe/Berlin)
  oder „nur Stunden mit regulärer Beobachtung“. Keine Werte erfinden.
- [ ] `ForecastVsActualChart.tsx`: Punkte außerhalb des sichtbaren
  Tagesfensters aus Prognose-, Ist- und Vergleichsserie filtern (Darstellung),
  nicht aus dem Backend löschen.
- [ ] `historySeries.ts`: Für diesen Chart keine Nachtbrücke zeichnen, die wie
  ein echter Preisverlauf wirkt. Entweder Stundenfilter vor `mapHistoryPoints`
  oder eine Option, die Nachtlücken nicht als durchgehende Linie darstellt.
- [ ] Achse/Tooltip klar lassen: bei 24h ggf. Start bei 06:00; bei 3d/7d
  Tagesfenster je Tag konsistent. Kein „Korridor“-Flächenband einführen.
- [ ] Tests ergänzen (`forecastVsActualChart.test.tsx` / `historySeries.test.ts`):
  Punkte zwischen 00:00–05:59 erscheinen nicht; 06:00-Punkt erscheint;
  Lern-/Vergleichsdaten außerhalb des Charts bleiben unberührt.

**Risiko:** Nicht die zugrunde liegenden `actuals`/Forecast-Punkte filtern,
  sonst würden Trefferquote/Backtest beschädigt.

## A3: Prognose-Features mit echtem Hebel

Nur nach Messung gegen bestehenden Backtest/Point-in-Time-Replay umsetzen.

- [ ] **Baseline zuerst sichern:** bestehende Trefferquote/MAE/RMSE/Pinball/
  Brier pro Horizont und Modell als Referenz exportieren (kein Lernfortschritt
  löschen).
- [ ] **Kalender-/Regime-Features (niedriges Risiko):** Feiertag/Brückentag,
  Wochentag-Profil, Schulferien optional — nur wenn als bestehendes Signal
  sauber verfügbar (`holidays` ist bereits dependency). Wirkung per Replay A/B
  nachweisen.
- [ ] **Beobachtungsfenster sauber modellieren:** Nacht-Schließzeiten als
  fehlende Beobachtung behandeln (bereits teilweise vorhanden), nicht als
  Preis-Signal. Kein 0-6-„Preis“ imputieren.
- [ ] **Robuste Tagesform:** weekday/weekend oder day-type Profile für
  Routine/AR-Profile prüfen; nur bei Gate/Backtest-Verbesserung.
- [ ] **Exogene Daten nur mit Quelle:** Rohöl/Wholesale nur bei belastbarer,
  lizenzklarer, lokal verfügbarer Quelle und nachweisbarem Nutzen; sonst nicht
  einbauen.
- [ ] **Nicht tun ohne Evidenz:** mehr Modellkomplexität, längere Horizons als
  „kalibriert“ darstellen, oder personenbezogene Belegdaten als Prognosefeature.

## Abnahme

- [ ] „Belege & Bilanz“ ist entfernt oder klar deaktiviert; kein toter UI-Pfad.
- [ ] Forecast-/Preiswahrscheinlichkeit unverändert belegt durch gleiche
  Engine-Pfade/Tests.
- [ ] `ForecastVsActualChart` zeigt keinen 0-6-Uhr-Korridor mehr.
- [ ] Trefferquote/Lernfortschritt/Backtest-Daten unverändert vorhanden.
- [ ] `npm --prefix web test`, `npm --prefix web run build`,
  `npm --prefix web run test:e2e` (soweit Umgebung vorhanden) grün; Python-Tests
  für geänderte Backend-Pfade grün.
