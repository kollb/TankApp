# MICROCOPY — Regelwerk für alle Texte in der App

> Stand: 28.11.2026 · App-Version **0.78.0** · gilt für `web/src/**`,
> `web/rp2/**`, Fehlertexte in `app/**` und die
> Push-Texte in `app/notify.py`. Neu mit 0.74.0 (UX-NEUENTWURF Batch 2):
> die Labor-Methodik hat drei Blöcke, Rohdaten und CSV wohnen in „System“, Stationen
> und Einstellungen sind verdichtet. Neu mit 0.75.0 (Batch 3): Profil und seltene
> App-Aktionen liegen auf schmalen Displays gebündelt im Kopfzeilen-Blatt.
> Neu mit 0.76.0: Übersicht + Stationen sind die Alltagsnavigation; alte
> Woche- und Ich-Links leiten auf Übersicht bzw. Einstellungen um.
> Neu mit 0.77.0: Das Labor zeigt die Beweise oben (Wochen-Heatmap,
> Trefferquote/Kalibrierung, Stations-Pool) und legt Tagebuch, Prognosekurve
> und Rechenweg hinter „Warum & Rechenweg“ — die Zählung bleibt **ein** Satz
> und steht nur einmal (in der Karte, nicht noch einmal in Block 1).
> Neu mit 0.88.0 (keine Vollabnahme, Prüfstand bleibt 0.78.0): §4a ist gegen
> die RP2-v6.0-Leseausgabe geprüft — `web/rp2/**` sind die einzigen
> RP2-Oberflächen-Texte; die eingebettete Python-Notausgabe ist entfallen;
> Prognose-Gültigkeit erscheint einzeln benannt statt pauschal
> „Modellstand veraltet“; der Tagesverlauf nennt `day_min`/`day_max` und
> `last_reported_price` mit Alter.
> Neu mit 0.96.0 (keine Vollabnahme, Prüfstand bleibt 0.78.0): Die
> gesperrte Freigabe bekommt **drei getrennte Antworten** (§4b), das Labor
> **sechs ruhige Abschnitte** mit einem einzigen Technik-Bereich (§4d), und
> Freigabe-Stufe und Ereignis-P tragen eigene Namen (§10) — zwei verschiedene
> `raw` stehen nicht mehr unbeschriftet nebeneinander.
> **Entfallen:** Sub-Tabs, Spielplatz, Experimente, Tankprofil-Rechner,
> Einflüsse-Balken, eingebettetes Glossar, Heatmap-Schalter,
> Fachjargon im Alltag.

## Inhaltsverzeichnis

- [1. Tonfall](#1-tonfall)
- [2. Anführungszeichen und Sonderzeichen](#2-anführungszeichen-und-sonderzeichen)
- [3. Zahlen, Einheiten, Zeiten](#3-zahlen-einheiten-zeiten)
- [4. Benennungen](#4-benennungen)
  - [Kopfzeile: feste Muster](#4f-kopfzeile-feste-muster)
- [5. Zustände: leer, lädt, Fehler](#5-zustände-leer-lädt-fehler)
- [6. Was nie im Text steht](#6-was-nie-im-text-steht)
- [7. Prüfung](#7-prüfung)
- [8. Kalibrierungsstufen und Historie nachrechnen (seit 0.81.0)](#8-kalibrierungsstufen-und-historie-nachrechnen-seit-0810)
- [9. KHPV / Spritpreisdeckel (schaltbare Schicht)](#9-khpv--spritpreisdeckel-schaltbare-schicht)
- [10. Freigabe-Stufe und Ereignis-P (seit 0.96.0)](#10-freigabe-stufe-und-ereignis-p-seit-0960)

## 1. Tonfall

**Ehrlich, knapp, handlungsleitend** — in dieser Reihenfolge.

| Regel | Ja | Nein |
|---|---|---|
| Handlung zuerst | „Jetzt tanken — 4 ct unter Tagesmedian.“ | „Der Tagesmedian liegt über dem Preis, daher …“ |
| Keine Sicherheit behaupten, die nicht gemessen ist | „Noch nicht gemessen — die ersten Empfehlungen sind Lern-Fälle.“ | „82 % sicher“ |
| Kein Tadel an den Nutzer | „Getankte Liter außerhalb 5–100 L.“ | „Ungültige Eingabe!“ |
| Deutsch als Label, Fachwort im Tooltip | „Günstig-Chance“, `title="Fachwort: Cheap-Probability"` | „Cheap-Probability“ sichtbar |
| Zustände benennen, nicht bewerten | „Noch kein Lauf“ | „Leider noch nichts da“ |
| Possessiv erlaubt, Anrede und Imperativ nicht | „Beleg in deiner Bilanz verbucht.“ | „Du hast deinen Beleg gespeichert.“ |

„Sie“/„Du“ als Anrede, `du`/`dir`/`dich` und Höflichkeitsformen stehen in
keinem Nutzertext; Possessiv („deine Bilanz“) ist die etablierte Form.
Fragen stehen nur, wo die App auf ein Ereignis antwortet („Gerade getankt?“
im Fällig-Prompt); Imperative werden Aussagen über die Sache.
**Fehler sind keine Erfolge:** `ok` (grün, Häkchen, `role="status"`), `warn`
(amber, „lokal vorgemerkt“), `error` (rose, Warnzeichen, `role="alert"`);
Einschübe mit `—`; Baustein `components/UpdateBanner.tsx` (`role="status"`).

## 2. Anführungszeichen und Sonderzeichen

Jedes Zitat ist `„…“`; `'…'` und `"…"` stehen nie im Nutzertext (nur Code-
und JSX-Syntax). `—` Einschub · `–` Bereiche („18–20 Uhr“) · `·` Trenner ·
`…` Auslassung · `×` Malzeichen · `≤ ≥ ≈ ±` mit Sinn. Kein Zeichen als
Textersatz: `✓ ✗ ✎ ✕ ★ ▼ ●` stehen nie im Text — das **Wort** trägt die
Aussage („richtig“, „daneben“, „Jetzt tanken“), Icons bleiben dekorativ
(`aria-hidden`); kein Ausrufezeichen, kein Emoji. Typografie steht als
UTF-8 im Quelltext, nie als HTML-Entity.

## 3. Zahlen, Einheiten, Zeiten

Formatiert wird **ausschließlich** über `web/src/utils/format.ts`; `toFixed` in
Anzeigen ist verboten (`format-convention.test.ts`).

| Größe | Funktion | Darstellung |
|---|---|---|
| Preis je Liter (Niveau) | `euroPerLiter` | `1,749 €/L` |
| Preisunterschied | `centsPerLiter` | `4,2 ct/L` |
| Geldbetrag · Prozent | `euros` · `percentLabel` | `62,45 €` · `93 %` |
| Strecke · Stückzahl | `kilometers` · `countLabel` | `2,4 km` · `12.345` |
| Maßzahl | `deNumber` | `0,80` |
| Zeitpunkt · Uhrzeit | `timeLabel` · `clockLabel` | `12.09., 08:00` · `08:15 Uhr` |
| Tagesanzahl · Stundenbereich | `countLabel(n)` + `Tage` · `clockLabel(a)`–`clockLabel(b)` + `Uhr` (Template im Panel) | `3 Tage` · `18–20 Uhr` |

Für Tempo (`km/h`) und Zeitwert (`€/h`) gibt es keinen eigenen Formatter:
Die Einstellseite zeigt den Rohwert mit der Einheit als Text daneben
(`… km/h`) bzw. führt die Einheit im Label des Eingabefelds; eine Zahl mit
diesen Einheiten wird nirgends berechnet.

**Niveau in €/L, Unterschied in ct/L** — gemischt nur, wenn beides sichtbar
ist, das Niveau zuerst („1,749 €/L · 4,2 ct/L unter Tagesmedian“).
**Zwei Spannen:** *Tankmenge* 10–100 L (Profil/Übersicht), *getankte Liter*
5–100 L im Beleg, Schritt 0,5 — beide mit `L`, nie „Liter“ neben einer Zahl.
Dezimaltrennzeichen Komma, Tausenderpunkt; Eingabefelder akzeptieren beides,
zeigen Komma. Alle Zeiten sind Europe/Berlin über `timeLabel`/`clockLabel`
(der Rohwert bleibt ein Zeitstempel, formatiert wird erst zur Anzeige);
eine erfundene 12-Uhr-Projektion eines Belegs ohne Zeitstempel wird benannt:
`1 Beleg ohne Zeitstempel zählt als 12 Uhr.`

## 4. Benennungen

> **Aktualisierung 16.12.2026:** Receipt-/Wallet-Texte sind aus dem Produktpfad
> entfernt; ältere Beispiele unten sind historischer Bestand und dürfen nicht
> als aktuelle UI-Microcopy verwendet werden. Die Lern-/Trefferquoten-Texte
> bleiben gültig.

| Gemeint | Wort in der App |
|---|---|
| Bereiche | **Übersicht** · **Stationen** · **Einstellungen** · **Labor** · **System** · **Glossar** |
| Persönliche Tankvorgänge | kein aktueller Produktbereich |
| Rechengröße · gebuchte Menge | **Tankmenge** (10–100 L) · **Liter** (5–100 L) |
| Preis-Vorteil | **Ersparnis**, Betrag ohne Vorzeichen: „1,60 € günstiger“ |
| δ̂ · Regret · Orakel | **Preis-Abstand** · **Mehrkosten zum perfekten Timing** · **Perfektes Timing (Orakel)** |
| Heatmap-Modus · Tageszeit | **Günstig-Chance** (Fachwort nur im Tooltip) · **Stoßzeit**/**Nebenzeit** |
| Systemfarbe · Engine-Zahlen | **Alles ok** · **Hinweise** · **Störungen** · **Kennzahlen der Engine** · **Backtest** |
| Prognoselauf · Preisdaten · Fenster | **Modell-Update** · **Collector** · **Fenster** |
| Ampel-Aussage · Alter · Glossar | **Empfehlung** · `ageLabel` „vor 12 Minuten“ · **Glossar** |

Fachbegriffe (δ̂, MASE, PICP, Brier, ε, Regret) stehen nur in „Details für
Neugierige“ und im Tooltip hinter einem deutschen Label; der Alltag kommt
ohne sie aus. Der Tankstand wird nur in „Einstellungen“ → Fahrzeug gepflegt;
ohne gespeicherten Wert steht er ausdrücklich als **„Unbekannt“** — die
Eingabe ist optional, ein 50-%-Scheinwert wird nie vorgelegt. Eine persönliche
Beleg-/Wallet-Bilanz wird nicht mehr angeboten.

### 4a. ReadEdition (RP2): feste Muster

Diese Sätze stehen in der React-Leseausgabe (`web/rp2/ReadEdition.tsx`) — wiederverwenden, nicht neu formulieren: Badge `Lesemodus · RP2` · Status-Banner `NAS ist gerade nicht erreichbar — die Preise zeigen den letzten gemeldeten Stand. Zur Orientierung, nicht zur Entscheidung.` (bzw. `NAS ist nicht konfiguriert — diese Ansicht zeigt lokale Preise. Zur Orientierung, nicht zur Entscheidung.`) · Antwortzeile `Nur Preisvergleich — keine Empfehlung` · Frische-Unterzeile `Frische Preismeldung vor <n> Minuten — keine Freigabe` bzw. `Kein frischer Preis — letzte Meldung vor <n> Minuten — keine Freigabe` · Stationsgruppen `Frische Meldungen (<n>)` und einklappbar `Ältere / geschlossene Meldungen (<n>)` mit Hinweis `Keine davon ist ein aktuelles Angebot …` · Gültigkeitszeilen der Prognose aus `validity_reasons` (`stale_forecast`, `no_calibration`, `low_coverage`, `missing_points` → je ein deutscher Satz) · Frische-Ampel grün/amber/grau (≤ 30 / 31–60 / älter, geschlossen oder fehlendes Alter). Der 24-h-Graph trägt `Letzte 24 Stunden (lokaler Puffer)` und `Gemeldete Preise, keine Bewertung · <Station>`, die Achsen `Ortszeit · 24-h-Fenster` und `Preis in €/L`. Sein Tooltip nennt `<HH:00> Uhr · <TT.MM.JJJJ>` und den Preis oder `Keine Meldung`; bei der doppelten DST-Stunde folgt der Offset (`UTC+02:00` / `UTC+01:00`). Kompakte Achsen verwenden `HHh` im 2–3-Stunden-Rhythmus; bei der kleinsten Schriftstufe entfällt nur der optionale X-Achsentitel, damit er die Ticks nicht überdeckt. Ohne Berichte heißt es `Keine Meldungen in den letzten 24 Stunden.`, bei einem Darstellungsfehler `Preisverlauf gerade nicht darstellbar.`

### 4b. Bereich „Übersicht“: feste Muster

Genau fünf Chips, immer gleich benannt: `Jetzt tanken` (grün; rot, wenn der Tankrest das Warten blockiert) · `Warten` (blau, Überschrift `Warten bis ~18 Uhr`) · `Kaum Unterschied` (grau, `Tanken, wann’s passt`) · `Preisvergleich` (grau, `Günstigste gerade: <Station>`) · `Offline` (grau, `Letzter Stand: <Station>` + `Der Preis an der Säule zählt.`). Die Überschrift trägt höchstens 25 Wörter, die Karte trägt den erreichbaren Vorteil in beiden Einheiten (`spart ca. <1,60> €`, darunter `<3,2> ct/L`; sonst `1,709 €/L`) und genau **eine** Handlung (`Route`); „Warum?“ erklärt in höchstens fünf Zeilen. Die Kernzeile nennt Station, **Alter des letzten Preises** (`Preis vor 12 Minuten`), Zielzeitfenster und Entfernung. Sicherheit ist **ein Wort** (`sehr sicher` · `ziemlich sicher` · `kaum einschätzbar`); solange das Kalibrierungs-Gate sammelt (`calibrated !== true`), lautet es **`Lernphase · Roh-Prognose`** statt eines isolierten `kaum einschätzbar` — nie eine Prozentzahl. Unter dem Wort stehen höchstens zwei Zeilen: der Vorteil gegenüber jetzt als Satz mit Zahl (`Im Fenster 17:00–19:00 Uhr voraussichtlich ~3,2 ct/L günstiger.` · `Aktuell bereits nahe am Tagestief; bis 18:00 Uhr kaum Ersparnis erwartet.`) und der Lernstand (`Kalibrierung sammelt Daten (13 / 100 Tage)`). Die Antwort bleibt **eine** Handlung: `Route`, `Warum?` und der Sprung `Details & Modell-Status im Labor` sind Navigation, keine zweite Empfehlung; interne Labor-Anker (`#lab-…`) stehen nicht in der Hauptkarte. Gültigkeit: `bis <17:45>`, in den letzten 30 Minuten `· noch <12> min`; eine abgelaufene Freigabe fällt auf die graue Tatsachenvariante. Einen eigenen Woche-Tab gibt es nicht mehr; alte Woche-Links führen zur Übersicht. Der Zeitraum-Umschalter zeigt `3 Tage zurück`, `Heute` und `Woche`; in der Wochenliste stehen die besten Zeitfenster mit `windowTimeRangeLabel(..., true)` als `HH:MM–HH:MM Uhr`. Ersparnisse beziehen sich auf den aktuellen Bestpreis, fehlen ohne belastbare Referenz und hinter einer Regime-Kante. Der Preisverlauf zeichnet (seit 0.84.0) den Ist-Preis als **Stufenlinie** (Preise ändern sich diskret). Lange unveränderte Preise heißen **„Preis unverändert“** (Beschriftung rechtsbündig an der Phasenkante, nie in die Y-Achsen-Ticks). Lange Meldungspausen erscheinen nur als Fläche im Chart plus Hinweis unter dem Chart **„Bestandslücke im Verlauf: …“** — kein schwebender Text **„Datenlücke — keine Meldungen“** in der Plotfläche, nie „Nachtruhe / keine Änderung“ für beides. Liegen **Modellstand** und **Jetzt** unter 10 Minuten auseinander, ist es **eine** Fahne (`Modellstand & Jetzt · 12:19`). Das Fenster ist nur bei freigegebener Handlung grün **`Empf. …`**; gesperrt oder bei `no_advice` heißt es dezent **„Modelliertes Preisfenster — keine Empfehlung“**, ohne gültiges Fenster entfällt es. Regelgrenzen (12:00), Median-Hilfslinie und Tiefpunkt-Pins stehen hinter **`Details`** — die Standardansicht zeigt nur Ist-Preis, Prognose, 95-%-Band, Jetzt und ggf. das Empfehlungsfenster.

**Gesperrte Freigabe (seit 0.96.0).** Ist `decision_ready` falsch, entsteht
keine Warte- und keine Tank-Empfehlung — auch nicht angedeutet. Stattdessen
stehen drei Karten mit je einer Beweisart unter der Überschrift `Was jetzt
gilt — getrennt nach Beweisart`:

| Karte | Kicker | Inhalt |
|---|---|---|
| `Preis-Einordnung jetzt` | `Marktvergleich · keine Prognose` | **derselbe Preis, den die Waage darüber zeigt** (gesperrt: der günstigste frische) und der Rang im Feld hinter dem Stationsnamen (`A · Günstigster der 2 frischen Preise im Vergleich.` · `A · 1 von 2 frischen Preisen sind günstiger.` · ohne frische Preise `A · Kein frischer Vergleichspreis im Feld.` · mit nicht frischem Preis `A · Preis nicht frisch — kein Rang im Feld.`, dann pausiert die Karte) |
| `Hier oder woanders?` | `Preisvergleich · ohne Fahrtkosten` | nur mit **zwei** frischen Preisen; sonst `Eigener Preis nicht frisch — Vergleich pausiert.` bzw. `Keine zweite frische Station — Vergleich pausiert.` und `—` als Wert. Kein Vorteil nach Fahrtkosten, keine Empfehlung |
| `Heute oder später?` | `Warte-Empfehlung · pausiert` | Wert **`Pausiert`** und **genau ein** Grund aus `blocking_reasons`; ohne gemeldeten Grund `Freigabe steht aus — Grund nicht gemeldet.` |

Die Karten sind keine Handlungszeile: Der Preisvergleich trägt den Alltag, die
Freigabe bleibt geschlossen, und der Grund steht einmal.

### 4c. Preis-Atlas: feste Muster

Der **Vorteil nach Fahrtkosten** (seit 0.84.0; frühere Fassungen sagen „Server-Netto“) darf nur erscheinen, wenn die `station_id` der lokalen Referenz mit `primary.station.id` übereinstimmt und `ref_price_fresh` wahr ist. Fehlt dieser bestätigte frische Anker, bleibt es beim Preisvergleich „ohne Umweg“. Eine Alternative mit `price_fresh: false` wird neben ihrem Vorteil sichtbar mit **„Serverpreis nicht frisch“** markiert; nie als aktueller Live-Preis bezeichnen. Oben stehen die frischen, geöffneten Stationen; veraltete oder geschlossene folgen in einer eigenen Gruppe. Der A-gegen-B-Vergleich ist aufklappbar und trägt keine Daueraussage.

### 4d. Bereich „Labor“: feste Muster

**Sechs Abschnitte seit 0.96.0** (nicht mehr drei Blöcke): (1) eine
Bannerzeile mit `Freigabe-Stufe: Aktiv` / `Vorläufig` / `Sammeln`, der
Ereignis-P (`Ereignis-P: roh (Altbestand)` · `Ereignis-P: entkoppelt` ·
`Ereignis-P: kalibriert (Platt)`) und `Offen: <Nachweis>`; (2) drei Kacheln
(Brier gegen Basis, `95-%-Band (PICP)`, `Stichprobe`) und direkt darunter die
Freigabe-Checkliste — **ein** Nachweis je Zeile mit seinem Grund; der offene
Punkt steht genau einmal, im Banner (`Offen: <Nachweis>`), ohne zweite Zeile
in der Karte; (3) die
Diagnostik-Charts; (4) `Allzeitbilanz · Ergebnis-Aufschlüsselung` neben der
Diagnose-Karte (`Freigabe-Stufe, Stichprobe & Aktionen`) mit `Diagnose
kopieren` und `Ursache prüfen`; (5) `Verlauf & Modellvergleich` als eigener
Abschnitt; (6) **ein** eingeklappter Technik-Bereich (`Technische Details:
Laufzeiten, Nachrechnen-Protokoll & Modellvertrag`). Alltagsbegriffe:
`Stichprobe der Freigabe` (nicht „Gate-Stichprobe“), `Ereignis-Wahrscheinlichkeit`,
`Preis-Abstand zur Station`, `Entscheidungsstunde`.

Oben stehen Wochen-Heatmap, Trefferquote und Kalibrierung sowie Stations-Pool. Fehlende Kennzahlen stehen als `—`, nie als Null. Die Zählung bleibt ein Satz: `An <26> von <30> Tagen lag die Empfehlung richtig.` Ohne Messung: `Noch nicht gemessen — die ersten Empfehlungen sind Lern-Fälle.` Trefferquote, Brier-Score und Zahl der bewerteten Empfehlungen dürfen als Kennzahlen erscheinen; Ergebnisworte bleiben `richtig` · `daneben` · `unentschieden` (nie „Treffer“ oder „Fehler“). Unter „Warum & Rechenweg“ liegen die drei Fragen aus `lab.ts`, das Tagebuch, die Prognosekurve und die Methodik. Rohdaten, CSV und API-Explorer stehen in „System“.


### 4e. Bereich „System“: feste Muster

Hier dürfen Datei- und Endpunktnamen stehen (Regel dieses Abschnitts; ein automatischer Test dazu existiert nicht): Herkunft `Quelle: /api/v1/…`, Winter-Hinweis zur 12-Uhr-Regel, `Alles ok` · `Hinweise` · `Störungen` im Kopf. Rohdaten- und CSV-Blöcke nennen **was** exportiert wird und **woher** es kommt, nie nur „Export“.

### 4f. Kopfzeile: feste Muster

Unter 1280 px heißt der sichtbare Auslöser `Profil` (Screenreader-Name
`Fahrzeug-Profil und Aktionen`); das Blatt heißt `Profil und Aktionen`.
Darin stehen `Fahrzeug-Profil`, `Fahrzeug-Profile verwalten`, `Ansicht teilen`
und `Daten aktualisieren`. Der Stadt-/Kraftstoff-Chip bleibt mit
`Stadt und Kraftstoff auswählen` direkt erreichbar. Auf 320 px bleibt der
Stadt-/Kraftstoff-Wert im Prüfraster lesbar; der Alarmstatus zeigt dort visuell
den farbigen Zähler, sein vollständiger Text bleibt für Screenreader erhalten.
Auf breiten Displays bleiben die Aktionen direkt sichtbar. Verfügbare Updates
und andere Meldungen stehen weiter im Seitenfluss, nicht versteckt im Blatt.

## 5. Zustände: leer, lädt, Fehler

- **Lädt:** `… wird geladen` / `Läuft …` — nie ein leerer Rahmen ohne Text.
- **Leer:** den Grund nennen (`Noch kein Lauf`, `Kein Eintrag in dieser Auswahl`), nie eine Null-Verschönerung.
- **Fehler:** `LoadError` mit Code und „Erneut versuchen“; ein Fehler ist keine Erfolgsmeldung (Ton-Trias aus §1).
- **Ein Zustand, eine Zahl:** dieselbe Größe steht einmal auf der Fläche; Fehlendes steht als `—` mit Grund, nie als erfundene Zahl. **„Set“** ist Betriebssprache und steht nicht im Alltagstext.

## 6. Was nie im Text steht

Ausgemusterte Wörter (Prüfregel bei Review — der frühere Ratchet-Test dazu existiert nicht mehr, siehe §7): Draw-Potenzial, Medianbetrag, Fensterminima, Anker, `blocking_reasons`, `decision_ready`, M7-Gate, Brier, PICP, MASE, CUSUM, PIT, „brutto/netto“ in Alltagskarten, „Szenarioprognose“, „Episode“, „Snapshot“, „Settlement“, „Ledger“, „Orakel“ außer als „Perfektes Timing (Orakel)“. Keine internen Pfade außer in „System“, keine Abkürzung ohne Erklärung, kein Englisch als Label.

## 7. Prüfung

Automatisch geprüft ist nur die Zahlenkonvention: `web/src/format-convention.test.ts` prüft die Formatter aus `web/src/utils/format.ts` (de-DE, Einheit, ehrliche Leerwerte) und dass die aktiven Anzeigen kein `toFixed` verwenden. Die früheren Ratchets `web/src/microcopy.test.ts` (paarige `„…“`, Entities, ausgemusterte Wörter, Tagebuch-Ergebnisworte, Zeitwert-Automatik) und `web/src/guide.test.ts` (Technik → Alltag) existieren im aktuellen Quellbaum **nicht mehr** (zuletzt im Changelog 0.73.0 genannt; Feststellung im Legacy-Audit vom 30.11.2026, [Bericht](../planung/LEGACY-AUDIT-REPORT.md)). Die Regeln in §2, §4 und §6 gelten weiter, werden aber nur bei Review durchgesetzt; wer einen Ratchet wiederhaben will, führt ihn als eigenen Auftrag (mit Streichliste der heutigen Anzeigen) wieder ein. Wer eine Formulierung braucht, findet sie hier — oder ergänzt sie hier zuerst.

## 8. Kalibrierungsstufen und Historie nachrechnen (seit 0.81.0)

Die Stufe steht beim Zähler „Stichprobe der Freigabe“ (bis 0.95.2: „Gate-
Stichprobe“); die Stückzahl allein wird nie
als Freigabe ausgegeben. Unterhalb des Ziels darf eine belastbare Tagesrate
eine Hochrechnung zeigen. Ab erreichter Stichprobe endet die Tagesprognose;
bei offener Statistik steht „Statistik offen — keine Tagesprognose“.

| Situation | Text |
|---|---|
| `n < 100`, Gate sammelt | `Sammelt Daten` · `Aktuelle Stichprobe: 12 / 100 Empfehlungen · Hochrechnung: ~14 Tage` |
| `n ≥ 100`, Freigabe offen | `Prüfung offen` · `Statistik offen — keine Tagesprognose` plus erster fehlender Nachweis |
| Freigabe bestätigt (`release_ready`) | `Freigegeben` |
| Nachweis unbekannt | `—` in der Checkliste; nie grün oder als erfüllt dargestellt |
| Herkunft der Zählung | `davon 30 aus dem Replay, 12 live — gezählt wird gemeinsam, getrennt ausgewiesen.` |
| Startknopf (einziger) | `Historie nachrechnen (seit 01.07.2026)` |
| Nach dem Start | `Replay seit 2026-07-01 gestartet — Fortschritt oben.` |
| Schon aktiv | `Es läuft bereits ein Replay — Fortschritt oben.` |
| Fehlschlag | `Replay nicht gestartet (<Code>).` |
| Laufender Job | `Historie nachrechnen: Tag 45/150 · 2026-08-14` |
| Pause-Knopf bei `running` | `Pause` |
| Pause angefordert (`pausing`) | Knopf: `Pausiert nach aktuellem Schritt…` · Zeile: `Pause angefordert — der aktuelle Tag wird noch zu Ende gerechnet.` |
| Pausiert (`paused`) | Knopf: `Fortsetzen` · Zeile: `Pausiert bei 14.08.2026 · Tag 45/150 — der Stand bleibt nach dem Neuladen erhalten.` |
| Pausiert vor dem ersten Tag (`paused`, kein `cursor`) | Knopf: `Fortsetzen` · Zeile: `Pausiert vor dem ersten Tag · Tag 0/150` — nie `Pausiert bei —` |
| Fortsetzen bestätigt | `Replay wird ab dem gespeicherten Stand fortgesetzt.` |
| Nichts zu pausieren | `Es läuft gerade kein Replay — nichts zu pausieren.` |
| Nichts fortzusetzen | `Kein gespeicherter Stand vorhanden — bitte neu starten.` |

Ohne Job-Betrieb (`--jobs` fehlt oder `TANKAPP_GUI_JOB_START=0`) gibt es den
Knopf nicht — stattdessen steht der Grund („Hintergrundjobs sind in diesem
Dienst aus“). Ein Knopf, der nur 404 zurückgibt, wäre eine leere Zusage.

„Replay“ bleibt hier Fachwort der Laborfläche (wie „Kalibrierung“); in
Alltagstexten steht „Historie nachrechnen“. Kein Ausrufezeichen, keine
Prozentzahl ohne Nenner.
## 9. KHPV / Spritpreisdeckel (schaltbare Schicht)

Nur Status/Hinweis, keine Rechtsberatung, keine erfundenen Werte. Die GUI zeigt den Stand read-only (System) bzw. als kompakten Hinweis (Übersicht); kein GUI-Pfad zur Aktivierung/Bestätigung/Cap-Setzung.

| Situation | Text / Muster |
|---|---|
| Observe, kein Cap bekannt | `Höchstpreis wird beobachtet (noch nicht freigegeben). Keine Sperre, keine Clipping-Korrektur.` |
| Observe, Cap bekannt | `Höchstpreis wird beobachtet (noch nicht freigegeben): {cap} €/L ({Kraftstoff}). Keine Sperre, keine Clipping-Korrektur.` |
| Enforce aktiv, Cap bekannt | `Höchstpreis aktiv: {cap} €/L ({Kraftstoff}).` |
| Enforce aktiv, Cap fehlt | `Höchstpreis ist aktiv, amtlicher Wert fehlt — keine Handlungsempfehlung.` |
| Enforce aktiv, Cap veraltet | `Höchstpreis ist aktiv, aber der amtliche Wert ist veraltet ({cap} €/L, {Kraftstoff}) — keine Handlungsempfehlung.` |
| Sperrgrund (fehlend) | `Amtlicher Höchstpreis fehlt — keine Handlungsempfehlung.` |
| Sperrgrund (veraltet) | `Amtlicher Höchstpreis ist veraltet — keine Handlungsempfehlung.` |
| Sperrgrund (Preis über Cap) | `Preis liegt über dem amtlichen Höchstpreis — keine Handlungsempfehlung.` |

System-Seite (read-only): `Höchstpreis (KHPV)`, Hinweis `Read-only: Modus/Caps werden per CLI gesetzt (python tankapp.py khpv ...). Kein Schreibpfad im GUI.`

## 10. Freigabe-Stufe und Ereignis-P (seit 0.96.0)

Zwei verschiedene Aussagen, zwei verschiedene Namen — sie standen vorher beide
als `raw` nebeneinander:

| Aussage | Wo | Text |
|---|---|---|
| Wie weit ist die Kalibrierung? | Banner, Labor-Karte | `Freigabe-Stufe: Sammeln` · `Freigabe-Stufe: Vorläufig` · `Freigabe-Stufe: Aktiv` |
| Woher kommt die gemeldete Ereignis-Wahrscheinlichkeit? | Banner, Karte | `Ereignis-P: roh (Altbestand)` · `Ereignis-P: entkoppelt` · `Ereignis-P: kalibriert (Platt)` |

Die Stufe sagt nichts über die Güte der Zahl aus, der Modus nichts über die
Stichprobe. Beide stehen getrennt, nie als ein Satz. Der Zähler heißt
`Stichprobe der Freigabe`; die Stufenbeschreibung darunter bleibt ein Satz
(z. B. `Sammeln läuft (n=13/30)`). Der Wechsel von `entkoppelt` zu
`kalibriert (Platt)` setzt die Kohorte zurück (`n = 0`) — die Zahl wird neu
gemessen, nicht umetikettiert.
