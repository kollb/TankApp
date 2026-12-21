# Abarbeitung: RP2-Fallback-GUI (Index-Graph, 24h-Sicht, Mehr)

> Stand: 17.12.2026 · App-Version 0.90.0
> Arbeits-Checkliste. Kanonische Aufgabenliste bleibt `docs/planung/TODO.md`.

## Inhaltsverzeichnis

- [Ziel](#ziel)
- [Nicht verhandelbar](#nicht-verhandelbar)
- [Befund aus Code](#befund-aus-code)
- [A1: Statuszeile Fallback klar und ehrlich](#a1-statuszeile-fallback-klar-und-ehrlich)
- [A2: Kleiner Preisgraph direkt in Übersicht](#a2-kleiner-preisgraph-direkt-in-übersicht)
- [A3: Tagesverlauf auf letzte 24 Stunden statt 06-24 Uhr](#a3-tagesverlauf-auf-letzte-24-stunden-statt-06-24-uhr)
- [A4: Mehr-Tab entlärmen](#a4-mehr-tab-entlärmen)
- [Abnahme](#abnahme)

## Ziel

Die RP2-Leseausgabe soll im NAS-Ausfall sofort nützlich sein: lokaler
Puffer-Status sichtbar, aktueller Preisvergleich direkt auf der Übersicht,
und ein echter 24-Stunden-Verlauf (inkl. Randzeiten) statt einer
06-24-Uhr-Sicht, die um 0-6 Uhr leer wirkt.

## Nicht verhandelbar

- **Keine Bewertung/Empfehlung im Fallback.** Nur gemeldete Preise aus lokalem
  Puffer, klar beschriftet.
- **Keine Architekturänderung.** Keine neue Datenbank, kein neuer Dienst, keine
  NAS-Abhängigkeit für die Leseausgabe. Bestehende Endpunkte
  (`/api/v1/health`, `/stations`, `/series`, `/forecasts`) nutzen.
- **Lernfortschritt / Trefferquote nicht verlieren.** Diese Änderung betrifft
  nur die RP2-Leseausgabe/Anzeige. Forecast-Snapshots, `actuals`,
  `decision_outcomes.jsonl`, Backtest/Gate/Modellhistorie nicht anfassen.
- **Keine Scheingenauigkeit:** fehlende Nachtmeldungen als Lücke lassen, nicht
  interpolieren/als Korridor zeichnen.

## Befund aus Code

- UI-Quelle: `web/rp2/ReadEdition.tsx` (gebaut nach `rp2/dist/`, ausgeliefert
  von `rp2/fallback_gui.py`). Änderungen müssen danach mit
  `npm --prefix web run build:rp2` ins Bundle übernommen werden.
- Statuszeile enthält bereits „Anzeige aus lokalem Puffer – keine Bewertung.“
  und `Preisstand ${ageLabel(...)}` (`web/rp2/ReadEdition.tsx`, Zeile ~274/362).
  Falls auf dem Gerät alter Text erscheint, ist wahrscheinlich `rp2/dist` alt.
- Übersicht zeigt aktuell nur Preis/Karten/Text, keinen Graph.
- Detail-„Tagesverlauf“ lädt `/api/v1/series?station=...&fuel=...` und rendert
  Stunden-Kacheln (`series.hours`) plus Tages-Tief/Hoch/letzte Meldung.
- Backend begrenzt Serie auf **06–24 Uhr Ortszeit** (`rp2/read_model.py`:
  `read_series`; `rp2/fallback_gui.py` `_api_series` meldet
  „Tagesverlauf 06–24 Uhr“). Deshalb wirkt die Sicht um 0-6 Uhr leer/nutzlos.
- „Mehr“ listet alle Forecast-Einträge; wenn `valid_for_display` falsch ist,
  wird pro Station derselbe Warnblock wiederholt („Modellstand nicht für die
  Anzeige freigegeben?“, Gründe). Das ist meist Rauschen.

## A1: Statuszeile Fallback klar und ehrlich

- [ ] Prüfen, ob deployed `rp2/dist` den aktuellen Quelltext enthält; bei
  Abweichung Rebuild.
- [ ] Wortlaut bei Bedarf schärfen: NAS-Status + „Anzeige aus lokalem Puffer –
  keine Bewertung.“ + „Preisstand vor X Minuten“ in einem Block.
- [ ] Keine neue Semantik: Alter aus `health.prices.fetched_at`, nicht raten.

## A2: Kleiner Preisgraph direkt in Übersicht

- [ ] Machbarkeit: **ja, ohne Architekturänderung**. Datenquelle ist der
  vorhandene lokale Puffer über `/api/v1/series` (gleiche Datenbasis wie
  Detail-Sheet).
- [ ] In Übersicht einen kompakten Graph für die aktuell relevante Station
  (günstigste offene/frische Station — auch bei einer Auswahl in der
  Stationen-Ansicht; diese beeinflusst den Übersichtsgraphen nicht)
  anzeigen.
- [ ] Umsetzung leichtgewichtig: einfache SVG-Sparkline/Step-Line in
  `ReadEdition.tsx` (kein ApexCharts-Import, damit RP2-Bundle klein bleibt).
- [ ] Leere Stunden als Lücken (`null`) darstellen, nicht verbinden.
- [ ] Beschriftung ehrlich: „Letzte 24 Stunden (lokaler Puffer)“ /
  „gemeldete Preise, keine Bewertung“.
- [ ] Klick/Detail weiterhin möglich; Graph darf den Index nicht blockieren.

## A3: Tagesverlauf auf letzte 24 Stunden statt 06-24 Uhr

- [ ] `rp2/read_model.py::read_series` von fixer 06–24-Ortszeit-Sicht auf
  rollende letzte 24 Stunden umstellen (bevorzugt: letzte 24h relativ zu jetzt;
  alternativ lokaler Kalendertag 00:00–23:59, aber dann Label klar).
- [ ] `rp2/fallback_gui.py` Docstring/API-Text anpassen („letzte 24 Stunden“).
- [ ] `web/rp2/ReadEdition.tsx` Stundenraster/Labels an neue Daten anpassen.
- [ ] 00:00–05:59 einschließen; fehlende Werte bleiben `null`.
- [ ] Keine Nacht-Korridor-Linie: Lücken nicht über lange fehlende Nachtstunden
  als scheinbarer Preisverlauf verbinden.
- [ ] Tests: `tests/test_rp2_*`/`web/src/rp2/readModel.test.ts` um 24h-Fall und
  00-06-Uhr-Fall ergänzen.

**Hinweis:** Das ist Anzeige lokaler Ist-Meldungen (Fakten). Nicht die
Hauptapp-„Prognose vs. Ist“-Korridor-Ansicht; dort gilt separat
`ABARBEITUNG-BELEGE-KORRIDOR.md`.

## A4: Mehr-Tab entlärmen

- [ ] Wenn keine Prognose anzeigbar ist: einen kompakten Sammelhinweis statt
  pro Station denselben Block zu wiederholen (z. B. „Kein anzeigbarer
  Modellstand (X Stationen)“ + Gründe-Liste einmal).
- [ ] Nur Stationen mit `valid_for_display` einzeln als Tabelle/Detail
  ausklappen.
- [ ] Modellstand-Alter/Cache-Status oben behalten.
- [ ] Keine neuen Bewertungsbegriffe; weiter „beschreibende Quantile, keine
  Tankempfehlung“.

## Abnahme

- [ ] Fallback-Übersicht zeigt Puffer-Hinweis + Preisstand-Alter.
- [ ] Übersicht zeigt kleinen 24h-Ist-Graph (lokaler Puffer) ohne Architekturwechsel.
- [ ] Detail/Serie deckt letzte 24h ab; 00-06 Uhr nicht künstlich versteckt.
- [ ] „Mehr“ ist bei ungültigem Cache nicht mehr seitenlang repetitiv.
- [ ] Python-Tests für `rp2/read_model.py`/Fallback grün.
- [ ] `npm --prefix web run build:rp2` ausgeführt, `rp2/dist` aktualisiert,
  Frontend-Tests grün.
- [ ] Keine Forecast-/Actual-/Outcome-/Gate-Daten verändert.

## Offene Produktentscheidung

- Soll „letzte 24 Stunden“ rolling (ab jetzt minus 24h) sein oder lokaler
  Kalendertag 00:00–23:59? Empfehlung: rolling 24h, weil der Nutzer „gerade
  jetzt“ schaut; Label entsprechend eindeutig.
