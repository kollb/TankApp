# Oberfläche und Interaktion

> **Aktualisierung 16.12.2026:** Der Bereich „Belege & Bilanz“, Belegformular,
> Offline-Receipt-Outbox und Wallet-Anzeige sind aus der aktuellen Oberfläche
> entfernt. Alte `?tab=belege`-Links führen zur Übersicht. Die nachfolgenden
> Erwähnungen dieses Bereichs dokumentieren ausschließlich historische Releases
> und sind keine aktuelle UI-Spezifikation. Modell-Lern- und Bewertungsdaten
> (Forecast-Snapshots, Actuals, Decision-Outcomes, Replay/Gate) bleiben aktiv.

> Stand: 29.11.2026 · App-Version 0.81.0
> Beschreibt die implementierte Navigation, die Atlas-Referenz und die drei Labor-Blöcke.
> Neu in 0.60.0: Outbox-Karte in „System“ → Diagnose und Header-Banner für
> wartende Einträge (I1, [Release 0.60.0](../releases/CHANGELOG.md#0600--2026-09-20)).
> Neu in 0.70.2: der Tank-Guide — eine Frage, eine Antwort, drei Fallback-Stufen
> ([Release 0.70.2](../releases/CHANGELOG.md#0702--2026-09-27)).
> Neu in 0.71.0: GUI v2 — helles Material-You-Design nach der M3-Vorlage
> als Standard; der bisherige dunkle Stand bleibt als Thema „Dunkel“
> ([Release 0.71.0](../releases/CHANGELOG.md#0710--2026-09-27)).
> Neu in 0.73.0: „Jetzt“ und „Woche“ antworten statt zu berichten — eine
> Frage, eine Antwort ([Release 0.73.0](../releases/CHANGELOG.md#0730--2026-10-04)).
> Neu in 0.75.0: kompakte Kopfzeile unter 1280 px — Profil und seltene
> Aktionen liegen in einem zugänglichen Blatt ([Release 0.75.0](../releases/CHANGELOG.md#0750--2026-10-05)).
> Neu in 0.76.0: Übersicht + Stationen als Alltagsnavigation, Atlas-Referenz
> nur mit frischem Preis und bis zu fünf Server-Alternativen ([Release 0.76.0](../releases/CHANGELOG.md#0760--2026-11-27)).
> Neu in 0.77.0: Labor zweistufig — Beweise (Wochen-Heatmap,
> Trefferquote/Kalibrierung, Stations-Pool) oben, Tagebuch, Prognose und
> Rechenweg hinter „Warum & Rechenweg“ ([Release 0.77.0](../releases/CHANGELOG.md#0770--2026-11-28)).
> Neu in 0.78.0: „Ich“ ist in „Einstellungen“ aufgegangen (Belege und Bilanz
> als eingeklapptes Blatt, kein vierter Untertab), der Konzept-Einstieg ist
> entfernt, und die Übersicht endet mit „Alle X Stationen & Karte anzeigen“
> ([Release 0.78.0](../releases/CHANGELOG.md#0780--2026-11-28)).
> Neu in 0.84.0 (seit 0.84.0): Belege & Bilanz als eigener Bereich
> (`?tab=belege`), Preisverlauf als Stufenlinie mit getrennten
> Datenlücken-Flächen/„Preis unverändert“-Phasen und Details-Schalter,
> Chart-Empfehlungsfenster nur bei freigegebener Handlung, „Vorteil nach
> Fahrtkosten“ statt „Server-Netto“, Tankstand „Unbekannt“ statt 50 %
> ([Release 0.84.0](../releases/CHANGELOG.md#0840--2026-12-01)).
>
> Prüfhinweis (28.11.2026): Navigation, Kopfzeile, Bereichsübersicht,
> Entscheidungskarte, Labor und Testverzeichnis wurden mit der 0.79-Shell
> abgeglichen. Die übrigen visuellen und Interaktions-Entwurfsabschnitte sind
> weiterhin der 0.78-Stand und keine vollständige Abnahme der aktuellen
> Oberfläche; siehe [Prüfstände](../entwicklung/PRUEFSTAENDE.md).

## Inhaltsverzeichnis

- [Navigation](#navigation)
  - [Kompakte Kopfzeile](#kompakte-kopfzeile)
- [Bereiche](#bereiche)
- [Tank-Guide: eine Frage, eine Antwort](#tank-guide-eine-frage-eine-antwort)
- [Übersicht: eine Antwort, ein Tipp in die Tiefe](#übersicht-eine-antwort-ein-tipp-in-die-tiefe)
- [Wochenblick: kein eigener Bereich](#wochenblick-kein-eigener-bereich)
- [Stationen: Atlas-Referenz und Vorteil nach Fahrtkosten](#stationen-atlas-referenz-und-vorteil-nach-fahrtkosten)
- [Labor: aktuelle Datenansichten](#labor-aktuelle-datenansichten)
- [Antwort, Begründung und Beweis](#antwort-begründung-und-beweis)
- [Urteilstöne und Elevation](#urteilstöne-und-elevation)
- [Zustände und Datenwahrheit](#zustände-und-datenwahrheit)
- [Mobil, Desktop und Barrierefreiheit](#mobil-desktop-und-barrierefreiheit)
- [Änderungen abnehmen](#änderungen-abnehmen)

## Navigation

Die aktuelle Kopfzeile (`web/src/components/layout/TopBar.tsx`) bietet
beschriftete Auswahlfelder für Stadt und Kraftstoff, den Profilwechsel, den
Datenstands-/Offline-Hinweis und „Daten aktualisieren“. Die Stadtliste kommt
aus `health.city_options`, danach aus `cities` der Stations-Antwort (beides
ungefiltert), erst zuletzt aus den Stationszeilen — eine gespeicherte Stadt
verdrängt deshalb keine andere aus der Auswahl. Sie enthält weder den
früheren Kontext-Chip noch ein separates Auswahlblatt für diese Filter. Der
Tagesverlauf steht als Karte direkt auf der Übersicht; ohne Stadt- und
Stationsfilter bleibt er als ehrlicher Leerzustand sichtbar.

Die RP2-Leseausgabe (`web/rp2`) teilt Formatter, Theme-Helfer und Sheet-
Komponente mit der Vollversion, bleibt aber ausdrücklich beim lesenden
`pi-v1`-Vertrag. Navigation: Übersicht · Stationen · Mehr. Python bleibt
nur Server (kein eigener UI-Fallback — ohne React-Build antwortet `/` mit
einem ehrlichen 503);
[Deployment](../betrieb/RP2.md#template-updates).

Die Desktop-Seitenleiste zeigt alle sieben Bereiche. Mobil bleiben Übersicht
und Stationen in der unteren Navigation direkt erreichbar; „Menü“ öffnet die
übrigen Bereiche:

```text
Übersicht · Stationen · Menü
├── Belege & Bilanz
├── Labor
├── System
├── Einstellungen
└── Glossar
```

Das mobile Bereiche-Blatt ist ein modales Dialogfenster mit Fokusführung.
Escape schließt es und stellt den Fokus am Menü-Auslöser wieder her. Auf dem
Desktop stehen dieselben Bereiche in der Seitenleiste.

Die kanonischen URLs sind `?tab=stationen`, `?tab=belege`,
`?tab=einstellungen`, `?tab=labor`, `?tab=system` und `?tab=glossar`; beim
Bereichswechsel bleiben
andere Query-Parameter und der Hash erhalten. `?section=…` wird derzeit nicht
als Sprungziel im Labor ausgewertet. Alte Links `?tab=woche`/`?tab=week`
führen zur Übersicht, `?tab=ich` zur Einstellungen-Seite. Das Update-Banner
bleibt global.

### Kompakte Kopfzeile

Die aktuelle Kopfzeile ist in `web/src/components/layout/TopBar.tsx` umgesetzt.
Sie zeigt Stadt und Kraftstoff immer direkt; Profil, Datenstand und
Aktualisieren stehen daneben. Unter 1024 px blendet CSS nur das Profilfeld aus,
damit die übrigen Steuerungen in schmalen Viewports erreichbar bleiben. Es gibt
hier kein Profil-und-Aktionen-Blatt und keinen Teilen-Knopf; Profilverwaltung
liegt in „Einstellungen“.

Die Responsive-Browserprüfung misst bei 390 px und 320 px, dass alle sieben
Bereiche und die zwei Einstellungen-Unterbereiche ohne horizontalen
Seitenüberlauf bleiben. Sie prüft außerdem, dass das modale Bereiche-Blatt per
Escape schließt und den Fokus an den Menü-Auslöser zurückgibt. Die alte
Abnahme der 80-px-Kopfzeile und der Antwort-Überschrift im ersten Viewport ist
kein aktueller Testvertrag.

## Bereiche

| Bereich | Verantwortung | Abgrenzung |
|---|---|---|
| Übersicht | Entscheidung, Tagesverlauf, fünf günstigste frische Stationen sowie Reichweiten- und Datenstatus | Ungefilterter Tagesverlauf bleibt ehrlich leer, wenn keine Tagesdaten vorliegen |
| Stationen | Karte, Liste mit Frische-Gruppierung, Frischfilter, Stationsreferenz und aufklappbarem A-gegen-B-Vergleich | Vorteil nach Fahrtkosten nur bei passender Referenz und bestätigten frischen Preisen |
| Belege & Bilanz | Beleg-Erfassung (auch offline in die Outbox) und Tankbilanz | Eigener Alltagsbereich, kein Einstellungen-Unterbereich; Receipt-Schreibfehler 400 wird nicht in die Offline-Queue übernommen |
| Einstellungen | Fahrzeug/Tankstand und Profile in zwei Unterbereichen | Tankstand wird lokal gespeichert; ohne gespeicherten Wert steht „Unbekannt“ statt eines 50-%-Scheinwerts |
| Labor | Gütekennzahlen, Modell-Pipeline, Reliability-Bins, Prognose/Beobachtung, Heatmap und Tagebuch | Diagnoseansicht; keine Freigabe einer gesperrten Entscheidung |
| System | Jobs, Datenstand, Outbox-Synchronisierung, Exporte und API-Explorer | Betreiberfunktionen getrennt von den Alltagskarten |
| Glossar | Begriffe mit verständlicher Kurz- und Langform | Fachwörter erst erklären, dann vertiefen |

Die Übersicht (`web/src/features/overview/OverviewPage.tsx`) zeigt eine
Entscheidungskarte, die Tagesverlauf-Karte, eine Liste der fünf günstigsten
frischen Stationen und Reichweiten-/Datenstatus. Für einen ungefilterten Tag
ohne konkrete Stationsreferenz bleibt die Tageskarte sichtbar und zeigt den
ehrlichen Leerzustand; der Browservertrag dafür steht in
`web/e2e/demo.spec.ts`. Alte Woche-Links führen zur Übersicht. Die
Stationsseite ist der separate Ort für Atlas und Stationsdetails.

## Tank-Guide: eine Frage, eine Antwort

Die aktuelle Entscheidung wird von `web/src/features/overview/decision.ts`
aufbereitet und in `web/src/features/overview/OverviewPage.tsx` dargestellt.
Der Server bleibt maßgeblich: Ein gesperrter Datensatz darf weder eine
Handlung noch eine erwartete Ersparnis freigeben.

| Eingabezustand | Darstellung |
|---|---|
| `refuel_now` oder `wait` mit einer Primärentscheidung | Titel, Begründung, Preis, Station, Ablaufzeit und — nur falls geliefert — erwarteter Vorteil. „Route“ erscheint bei Kartenlink; sonst kann „Warum?“ die Begründung einblenden. |
| `decision_ready=false` oder `action=no_advice` | Neutrale Preisvergleichsvariante aus frischen Stationspreisen; kein erwarteter Vorteil und keine Handlungsfreigabe. Ohne frische Preise: „Keine Prognose“. |
| Backend offline | Neutrale Offline-Karte mit Hinweis, dass angezeigte Daten veraltet sein können; keine Handlung oder Ersparnis. |
| Keine Primärentscheidung / keine Overview-Antwort | „Keine Prognose“ ohne erfundenen Preis oder Stationsnamen. |

Die Branches sind in `web/src/features/overview/decision.test.ts` abgedeckt;
der Browserfall „gesperrt“ ist zusätzlich in `web/e2e/app.spec.ts` sichtbar.
Die Ablaufzeit wird als Berliner Uhrzeit oder Countdown dargestellt. Zahlen
werden über `web/src/utils/format.ts` mit deutscher Formatierung ausgegeben.

**Reihenfolge (seit 0.89.0):** Empfehlung, Top-Stationen, Verlauf,
Marktkontext — als eine flache Grid-Reihenfolge, nicht mehr als zwei
Spalten-Wrapper. Auf 390 × 844 entscheidet damit der DOM-Fluss, was im ersten
Bildschirm steht: Handlungsempfehlung mit Preisvorteil und **Preisalter der
Messung** („Preis vor 12 Minuten“, aus `observed_at` der gelisteten Station)
und darunter die fünf günstigsten frischen Stationen.
Auf großen Bildschirmen stellen Grid-Areas die frühere Zwei-Spalten-Anordnung
wieder her: Die Top-Liste steht rechts neben Empfehlung und Verlauf. Die
Top-Tabelle blendet „Δ Best“ und „Vorteil“ unter 600 px aus; Station, Distanz
und Preis bleiben stehen.

Der Tagesverlauf steht als eigene Karte direkt auf der Übersicht. Die
Umschaltung „Heute · 3 Tage · 7 Tage“ lädt den Ist-Verlauf über die ganze
Spannweite (24 h / 72 h / 168 h über `/api/v1/series`), nicht nur die letzten
24 Stunden; die Prognose wird unabhängig davon auf höchstens 24 h (Heute) bzw.
48 h (3/7 Tage) ab „jetzt“ begrenzt. Ist oder Prognose fehlen, benennt die
Karte das mit Fehlercode („Verlauf nicht lesbar — Code: …“) und zeichnet keine
Ersatzlinie. Eine Lücke von mehr als sechs Stunden im Verlauf wird als Satz
ausgewiesen („Bestandslücke im Verlauf: 9 h ohne Messung“). Liegt die letzte
echte Messung über zwei Stunden zurück, nennt die Legende zusätzlich ihr Alter
(„Stand 09:00 · letzte Messung vor 4 Stunden“) — der gezeichnete Stand ist dann
eine Beobachtung, keine Fortschreibung bis „jetzt“. „Jetzt“,
12:00-Marken je sichtbarem Tag und das Empfehlungsfenster sitzen exakt auf
ihrer Zeit und werden am Rand nicht abgeschnitten. Wenn keine Punkte vorhanden
sind, zeigt sie „Noch kein Tagesverlauf vorhanden.“; sie erfindet weder Stunden
noch Preise. Stationsangebote darunter kommen aus frischen, endlichen Preisen.
Ein globaler Statushinweis erklärt eine Gesperrt- oder Offline-Situation ohne
`role="alert"`.

### Labor: Kalibrierungsstufe und „Historie nachrechnen“ (seit 0.81.0)

Seit 0.96.0 heißt die Karte „Freigabe-Stufe, Stichprobe & Aktionen“ und der
Zähler „Stichprobe der Freigabe“ (vorher „Gate-Status & Pipeline“ /
„Gate-Stichprobe“); sie nennt den Gate-Stand dort;
die Tageshochrechnung endet mit erreichter Stichprobe. Dann steht dort
„Statistik offen — keine Tagesprognose“, solange `release_ready` nicht wahr
ist. In der Labor-Hauptfläche benennt „Lernfortschritt“ die Zustände
„Sammelt Daten“, „Prüfung offen“ und „Freigegeben“; die Stückzahl allein wird
nie als Freigabe ausgegeben. Die Freigabe-Checkliste zeigt sieben Nachweise,
fehlende Werte bleiben `—`. Einzelheiten: §8 der
[Microcopy](MICROCOPY.md#8-kalibrierungsstufen-und-historie-nachrechnen-seit-0810).

Unter der Stufe steht ein Startknopf („Historie nachrechnen (seit
01.07.2026)“); frühere Zeiträume wie 01.04.2026 bleiben der API/CLI
vorbehalten. Ein Lauf zeigt den Fortschritt als
„Historie nachrechnen: Tag 45/150 · 2026-08-14“ mit Prozentbalken — derselbe
Balken wie bei den Modell-Jobs — und lädt die Kennzahlen (n, Kalibrierungs-
Chart, PICP, Stufe) nach Abschluss automatisch neu. Die Herkunft der Zählung
steht als Satz darunter („davon 30 aus dem Replay, 12 live“), damit ein
gemeinsamer Zähler nicht als reiner Live-Betrieb gelesen wird.

Ohne Job-Betrieb (oder mit `TANKAPP_GUI_JOB_START=0`) existiert der Knopf
nicht; ein zweiter Start meldet statt eines Fehlers „Es läuft bereits ein
Replay — Fortschritt oben.“.

Seit 0.93.0 lässt sich der Lauf **anhalten und fortsetzen** (A21-B5.5). Bei
laufendem Replay steht statt des Startknopfs **„Pause“**; ein Klick fordert die
Pause an und der Knopf wird gesperrt mit dem Hinweis „Pausiert nach aktuellem
Schritt…“ — der laufende Tag wird zu Ende gerechnet. Danach steht dort
**„Fortsetzen“** mit dem erreichten Stand („Pausiert bei 14.08.2026 · Tag
45/150“). Ein pausierter Lauf startet nicht neu: Der Startknopf ist ausgeblendet,
das Fortsetzen nimmt den gespeicherten Stand. Nach einem Neuladen der Seite
steht derselbe Zustand wieder da, weil er im Job-Zustand liegt; das
Replay-Protokoll zeigt den angehaltenen Lauf mit Balken und „Pausiert“.
Wer sofort nach dem Start pausiert, hat noch keinen Tag gerechnet: Dann steht
dort „Pausiert vor dem ersten Tag“ (nie „Pausiert bei —“), und Fortsetzen
beginnt beim ersten Tag. Im System-Tab trägt der angehaltene Lauf dieselbe
„wartet“-Farbe wie ein laufender, nicht die neutrale eines ruhenden Jobs.

### Labor: das Angebot bleibt freiwillig

Das Labor ist ein Angebot, kein Pfad zur Empfehlung — der Guide funktioniert
ohne jede Zahl von dort. Die früheren Beta-Blöcke (Einflüsse, Treffsicherheit,
Tankprofil-Rechner, Experimente) sind entfallen: Die Einflüsse ersetzt der eine
Satz in Block 2, die Treffsicherheit ist Block 1, die Tankprofil-Frage beantwortet
eine Zeile in „Einstellungen“ → Fahrzeug, und Experimente hatten keinen Nutzerpfad (§7).

## Übersicht: eine Antwort, ein Tipp in die Tiefe

Der Aufbau ist fest (Befund UX/Mathe 2026-09-19, Neuentwurf §3):

```text
Kopf        Ort · Kraftstoff · Frische-Chip
Banner      höchstens einer (offline → keine Prognose → Tankrabatt)
Antwort     Chip · Überschrift · Vorteil in € und ct/L · eine Handlung · „Warum?“
Tageszeile  Mini-Kurve + Tief + „Heute: …“ — ein Tipp auf die große Kurve
```

**Lernphase statt „kaum einschätzbar“:** Solange das Kalibrierungs-Gate
sammelt (`calibrated !== true`), trägt die Entscheidungskarte das Wort
„Lernphase · Roh-Prognose“ — und darunter zwei Zeilen mit Inhalt:

1. **Vorteil gegenüber jetzt** als Satz mit Zahl und Zeitfenster, z. B.
   „Im Fenster 17:00–19:00 Uhr voraussichtlich ~3,2 ct/L günstiger.“ Liegt der
   Unterschied unter 0,5 ct/L oder erwartet die Empfehlung keinen Vorteil,
   steht dort „Aktuell bereits nahe am Tagestief; bis 18:00 Uhr kaum Ersparnis
   erwartet.“ — kein erfundener Vorteil.
2. **Lernstand** aus dem Gate-Zähler: „Kalibrierung sammelt Daten (13 / 100
   Tage) · bis dahin Roh-Prognose.“ Ohne Zähler entfällt die Zeile.

Der Knopf „Details & Modell-Status im Labor“ führt als Deep-Link zu
`?tab=labor#lab-calibration`. Die Anker sitzen auf den Labor-Karten und
beachten die Kopfzeilenhöhe (`scroll-margin-top`); interne Anker
(`#lab-status`, `#lab-heatmap`) werden aus der Alltagskarte nicht verlinkt.
Ist die Kohorte kalibriert, verschwindet
die Lernphasen-Kennzeichnung und das Wort nennt das Ergebnis
(„belastbar“ / „sehr sicher“).

Was 0.73.0 gestrichen hat und **nicht** zurückkehrt (§7):

| Entfällt | Warum | Wohin stattdessen |
|---|---|---|
| Was-wäre-wenn-Annahmen (Tankmenge, Zeitwert, Spätestens) | die App rechnet mit der Menge, die der Server nutzt (`used_liters`) | „Einstellungen“ → Fahrzeug |
| Feedback-Intents („Ich warte“), Fällig-Prompt | eine Bestätigung ist kein Beleg; Belege werden gepflegt, nicht bestätigt (Entscheidung 04.10.2026) | „Belege & Bilanz“ (eigener Bereich) |
| „Nächste Schritte“, drei Fakten, Benefit-Block | die Antwort steht oben; darunter stand dreimal dieselbe Zahl | „Warum?“ (≤ 5 Zeilen), Labor |
| „Heute im Blick“ mit 19 Zellen und Stundenbalken | die Entscheidung braucht kein Raster | Tageszeile, ein Tipp entfernt |
| Konfidenz-Balken, Prozentwerte | eine Prozentzahl ist keine Handlung | Sicherheit als **ein Wort** (`ziemlich sicher` · `eher sicher` · `unsicher` · `noch nicht messbar`) |
| Frische-Fußzeile unter der Ansicht | doppelter Ort für das Alter | Frische-Chip im Kopf |

Der Serververtrag bleibt unberührt: Intents, Fenster, p-Felder und
`regime_notice` werden weiter geliefert — die GUI zeigt weniger davon.

## Wochenblick: kein eigener Bereich

Seit 0.76.0 gibt es keinen eigenen Woche-Tab und keine separate Wochen-
Bestenliste in der Oberfläche. Die Entscheidungs-API behält `windows_week`
für kompatible Clients und Datenverträge; die App zeigt die Antwort im
Alltagsbereich „Übersicht“. Alte `?tab=woche`- und `?tab=week`-Links landen
auf dieser Übersicht, nicht auf einer leeren Seite.

Der Tankstand wird in der Übersicht nicht gepflegt. Die einzige Pflege-Stelle
ist „Einstellungen“ → „Fahrzeug“. Ohne gespeicherten Wert steht er als
„Unbekannt“; die Eingabe ist optional, ein 50-%-Scheinwert wird nie
vorgelegt.

## Stationen: Atlas-Referenz und Vorteil nach Fahrtkosten

Der Atlas verwendet genau eine Bezugsstation und zeigt sie sichtbar als
„Referenz“:

1. ausgewählte Station, sofern sie einen frischen Preis hat;
2. sonst die erste angeheftete Station mit frischem Preis;
3. sonst die nächste Station mit frischem Preis (Entfernung zum Zuhause-Anker).

Die gewählte ID geht im Stations-Tab als `station_id` an `/api/v1/overview`
(und damit an `/decide`). `primary.station.id` muss mit der lokalen
Referenz-ID übereinstimmen. Vorteil nach Fahrtkosten (in Fassungen bis
0.83.0 „Server-Netto“), Umweg und Urteil erscheinen nur,
wenn zusätzlich `ref_price_fresh === true` vorliegt. Andernfalls zeigt die
Liste nur den Preisunterschied × Tankmenge („ohne Umweg“); Karte und A-gegen-B
bleiben ebenfalls beim Preisvergleich. Eine Alternative mit `last_price`
bleibt zulässig, trägt aber `price_fresh: false` und wird im Atlas als
„Serverpreis nicht frisch“ markiert. Die Liste gruppiert frische, geöffnete
Stationen vor veralteten oder geschlossenen; der A-gegen-B-Vergleich liegt
hinter einem aufklappbaren Detailbereich („Zwei Stationen direkt vergleichen“).
Die Serverantwort enthält höchstens fünf
Alternativen zusätzlich zur Referenz, absteigend nach `net_eur`.

## Labor: aktuelle Datenansichten

Die aktuelle Implementierung liegt in `web/src/features/lab/LabPage.tsx`;
`web/src/features/lab/logic.ts` übersetzt die Reliability-Bins der API in
Anzeige-Felder. Die Seite enthält:

- Kennzahlen zur empirischen Güte und Modell-Pipeline.
- **Kalibrierungs-Bins mit adaptiver Breite:** Unter 40 Beobachtungen werden
  die zehn 10-%-Bins zu **vier Quartilen** (0–25 / 25–50 / 50–75 / 75–100 %)
  zusammengefasst (stichprobengewichtet, nichts wird verworfen); ab 40 gilt
  wieder das 10-%-Raster. Jede Säule trägt ihr `n` im Datenlabel
  („67 % (n=3)“) und im Tooltip. Unter 30 Beobachtungen sagt die Unterzeile:
  „Vorläufige Kurve (n=13) — stabilisiert sich ab ca. 30–50 Tagen.“ Fehlende
  oder ungültige Werte bleiben leer statt durch erfundene Zahlen ersetzt zu
  werden.
- **„Freigabe-Stufe, Stichprobe & Aktionen“** (`#lab-status`, seit 0.96.0):
  Freigabe-Stufe (`Sammeln` / `Vorläufig` / `Aktiv`) und Ereignis-P
  (`roh (Altbestand)` / `entkoppelt` / `kalibriert (Platt)`) stehen getrennt,
  dazu Stichprobe, Resttage bis `n = 100`, die Void-Gründe des Ledgers und die
  Einordnung „PICP 77,8 % im raw-Modus ist normal“ (das Conformal-Gate weitet
  die Intervalle erst nach der Kalibrierung).
- Prognose-vs.-Ist-Sparkline mit Horizonten 24 h, 3 Tage und 7 Tage.
- Wochen-Heatmap (`#lab-heatmap`), filterbares Prognose-Tagebuch und
  eingeklappte Parameter.

**Sechs ruhige Abschnitte (seit 0.96.0, keine Vollabnahme — Prüfstand bleibt
0.81.0).** (1) Status-Banner mit Freigabe-Stufe, Ereignis-P und erstem offenen
Nachweis, (2) Kernzahlen und direkt darunter die Freigabe-Checkliste mit
**einem** offenen Grund, (3) die drei Diagnostik-Charts, (4) Allzeitbilanz
neben der Diagnose samt Aktionen (`Diagnose kopieren`, `Ursache prüfen`),
(5) Verlauf & Modellvergleich als eigener Abschnitt (`#lab-secondary`, nicht
mehr eingeklappt), (6) **ein** eingeklappter Technik-Bereich
(`details#lab-technical`) mit Laufzeiten, Rechner-Einrichtung, Replay-Protokoll
und Modellvertrag. Bezeichner aus der API (`TANKAPP_DECISION_HOUR`, `δ̂`,
`law_floor`) stehen ausschließlich dort und im Klartext; die Lab-Karte
„Laufzeiten & Rechner“ liegt ebenfalls im Technik-Bereich.

`web/src/features/lab/logic.test.ts` und der Browserfall in
`web/e2e/app.spec.ts` halten die Zuordnung `lo`/`hi`, `p`/`rate` und `n` fest.
Das aktuelle Labor hat keine alten drei `LAB_BLOCKS`, die Legacy-Subtabs oder
jene alten Sprung-IDs. `?section=…` bleibt beim URL-Bereichswechsel erhalten,
wird aber nicht als Scrollziel implementiert.

## Antwort, Begründung und Beweis

1. **Antwort:** eine klare Aussage mit handlungsrelevanten Zahlen.
2. **Begründung:** Datenalter, Quelle, Bedingungen und relevante Unsicherheit.
3. **Beweis:** gezielter Sprung in Labor, Diagramm oder Rohdaten.

Tooltips ergänzen bekannte Begriffe; sie ersetzen keine notwendige Erklärung.
Preise verwenden €/L, Differenzen ct/L, Tankbeträge €. Zeitangaben folgen
Europe/Berlin. Formatierung erfolgt über `web/src/utils/format.ts`; aktuelle
Entscheidungstexte werden von `web/src/features/overview/decision.ts`
abgeleitet. Fachliche Muster in [Microcopy](MICROCOPY.md) sind zum Stand
0.78 dokumentiert.

Fenster-Vorteil („bis zu“) und Median-Erwartung sind verschiedene Größen.
Die GUI darf sie weder sprachlich noch rechnerisch austauschen. Ebenso bleiben
Prognosekalibrierung und Produktfreigabe getrennt sichtbar.

## Urteilstöne und Elevation

Seit 26.09.2026 trägt jede Urteils-Karte vier Töne mit fester Bedeutung:

| Ton | Bedeutung | Beispiel |
|---|---|---|
| Grün (primary) | jetzt handeln | `Jetzt tanken` bei Preisvorteil |
| Blau (tertiary) | warten bis Fenster — die geplante, Geld sparende Handlung | `Warten bis 18–20 Uhr` · `Woanders tanken` |
| Rot (error) | echtes Risiko — Tankrest blockiert das Warten | `Jetzt tanken` bei `tank.blocks_wait` |
| Grau (neutral) | ehrlich unentschieden — oder keine freigegebene Aktion | `Tanken, wann’s passt` · `Günstigste gerade: <Station>` · `Letzter Stand: <Station>` · abgelaufene Freigabe |

Rot ist keine Dekoration und kein Wartungs-Alarm: Es markiert genau die
eine Situation, in der das Warten physisch riskant ist. Grau (keine
Empfehlung) ist ein regulärer Produktzustand — bewusst ohne Elevation.

Die Antwort-Karte ist die **einzige Karte der Seite mit Elevation**
(Glow nach Urteilston: `glow-emerald` / `glow-blue` / `glow-rose`);
Tageszeile und Blätter bleiben flach (Tonal). Der Blick auf die Übersicht
erreicht die Antwort deshalb ohne Suchen.

Seit 0.73.0 trägt die Antwortkarte **fünf** Ausgänge — mehr gibt es nicht,
und jeder heißt immer gleich:

| Chip | Ton | Wann |
|---|---|---|
| `Jetzt tanken` | grün (rot bei `tank.blocks_wait`) | jetzt ist der günstigste Weg |
| `Warten` | blau | Fenster mit spürbarem Vorsprung (`> 0,50 €`) |
| `Kaum Unterschied` | grau | „Tanken, wann’s passt“ — der Vorsprung ist kleiner als die Schwelle |
| `Preisvergleich` | grau | keine freigegebene Aktion (`no_advice`, abgelaufene Freigabe, nicht entscheidungsbereit) — die Tatsache statt eines Urteils |
| `Offline` | grau | keine Verbindung — letzter Stand, „Der Preis an der Säule zählt.“ |

Zu den Tönen gehören zwei Zustands-Chips:

- **Gültigkeit** `bis 17:45` in kleiner Schrift neben dem Chip — die
  Freigabe trägt ihr `valid_until` (A21-B1.4); Tageszeit über
  `timeOfDayLabel`. In den letzten 30 Minuten steht zusätzlich
  `· noch <n> min` (`countLabel`). Eine Ablehnung altert nicht und trägt
  keine Gültigkeit.
- **Abgelaufene Freigabe** — liegt `valid_until` in der Vergangenheit
  (offene Seite, gecachte Antwort), wechselt die Karte in die graue
  Tatsachenvariante (`Preisvergleich`): Chip, Überschrift und die
  Gültigkeitszeile verschwinden, der günstigste bekannte Preis bleibt.
  Das ist ein Inhaltswechsel, kein Fehler — und bewusst **keine** eigene
  „abgelaufen“-Karte: Sie würde eine Freigabe zeigen, die es nicht mehr
  gibt.
- **Frische** — ein Chip im Kopf (`vor 4 Min` · `alt` · `kein Stand`),
  nicht als Fußzeile unter der Antwort (§6: ein Ort je Sache).

Die Lernphase (S1) benennt, was schon funktioniert:
`Vergleich und Umweg-Rechnung funktionieren bereits.` — die App ist in
der Lernphase keine tote Fläche (Muster in [Microcopy](MICROCOPY.md) §4b).

Die RP2-Fallback-Oberfläche heißt **Lesemodus** (Badge `Lesemodus · RP2`):
dieselbe Marke, reduzierte Edition, kein Fehlerbild. Solange das NAS
nicht erreichbar ist, trägt die Seite ihren eigenen Status: Unter dem Badge
sagt eine Zeile den Zustand geradeheraus — `NAS ist gerade nicht erreichbar —
die Preise zeigen den letzten gemeldeten Stand. Zur Orientierung, nicht zur
Entscheidung.` bzw. `NAS ist nicht konfiguriert — diese Ansicht zeigt lokale
Preise. Zur Orientierung, nicht zur Entscheidung.` (Muster in
[Microcopy](MICROCOPY.md) §4a). Fehlt das gebaute Bundle komplett, ist `/`
kein Fehlerbild mehr, sondern eine Bauanleitungs-Seite: HTTP 503 mit den
Befehlen `git pull` + Service-Neustart (seit 0.88.0 ist `rp2/dist`
versioniert; ein lokaler `npm --prefix web run build:rp2` bleibt der
Notfall-/Commit-Weg für Web-Änderungen).

## Zustände und Datenwahrheit

- **Einrichtung:** fehlende Daten erklären und nächste Schritte nennen.
- **Laden:** Ladezustand statt fälschlicher Behauptung, es gebe keine Preise.
- **Veraltet:** vorhandene Daten mit Alter kennzeichnen, nicht als frisch
  empfehlen.
- **Fehler:** Grund und Handlung nennen; ein HTTP-200-Fehlerkörper ist keine
  gültige Summary.
- **Nicht entscheidungsbereit:** reine Preise zeigen, keine erfundene
  Empfehlung oder Sicherheitsquote.
- **Offline:** Belege/Vorsätze, die ohne Verbindung erfasst werden, liegen
  in der Outbox (IndexedDB): offene Einträge mit 30-s-Nachreich-Takt,
  sichtbare Endzustände (`rejected`/`expired`), Export und Entfernung in
  „System“ → Diagnose — nichts wird still verworfen. `queued=true` steht nur
  für persistiert. RP2-Fallback ist dagegen eine eigene, lesende
  Betriebsoberfläche.

Forecast, Backtest, Live-Advice und Wallet müssen als unterschiedliche
Datenquellen erkennbar bleiben. Diagramme brauchen eine Textalternative mit
Werten, nicht nur Reihennamen.

## Mobil, Desktop und Barrierefreiheit

- Fokusführung, Tastaturbedienung und aktive Navigation sind testbare Zusagen.
- Auf 390 px dürfen Stationskarten und Tabellen keinen unnötigen horizontalen
  Seiten-Scroll erzeugen.
- Die Scrolltiefen-Grenze von 1,5 Viewports gilt für den „Jetzt“-Abschnitt bei
  390 × 844, nicht für die gesamte Seite einschließlich globalem Kopf.
- Ein Desktop-Zweispalter und eine zusätzliche Verdichtung der mobilen
  Steuerzeilen sind keine offenen Implementierungszusagen:
  [ADR 0002](../adr/0002-PRODUKTUMFANG.md).
- Dark/Light, Typografie und Komponenten übernehmen die gestalterische Basis
  aus `web/src/styles.css` und `web/src/components/ui/`, aber keine
  Demo-Datenlogik.

## Änderungen abnehmen

Die gemockte Browser-Suite prüft Interaktionsfälle; die Demo-Suite prüft die
Oberfläche gegen echte Serverantworten. Beides ist erforderlich. Zusätzlich
bleiben Microcopy-Ratchet, mobile Layout-Prüfungen und die
[Qualitätsbudgets](../entwicklung/QUALITAET.md) maßgeblich.

Für das Labor bleiben alle historischen Abschnittssprünge (über
`sectionFromLegacySubTab` auf die drei Blöcke abgebildet) sowie der Umbruch
langer Bezeichner in den acht Bausteinen Teil der Demo-Browser-Suite. Eine
bestandene Layoutprüfung ersetzt keine Modell- oder Hardwareabnahme.

Die Tests aus der alten `web/src/views/*`-Shell (`Jetzt.test.tsx`,
`Woche.test.tsx` und `web/src/microcopy.test.ts`) gehörten zu entfernten Views
und wurden im Frontend-Audit entfernt. Sie sind **keine** Regressionstests der
heutigen Oberfläche und ihre alten Ratchets sind keine aktuellen Zusagen.

Die aktuelle Shell wird stattdessen durch folgende aktive Tests abgedeckt:

- `web/src/routing.test.ts` und `web/e2e/app.spec.ts`: kanonische Routen,
  alter `ich`-Alias, Browser-History und aktive Navigation.
- `web/src/features/overview/decision.test.ts` sowie der gemockte Browserfall:
  eine gesperrte Entscheidung gibt weder Handlung noch erwartete Ersparnis
  frei.
- `web/src/api/client.test.ts` und `web/e2e/app.spec.ts`: ETag-Cache,
  `If-None-Match`/304 und Trennung der UI-Verträge.
- `web/src/settings.test.tsx` und `web/e2e/app.spec.ts`: aktuelle
  Einstellungen-Bereiche, lokaler Tankstand, Profilbearbeitung und -aktivierung,
  Kraftstoffwechsel, Stadt-/Kraftstoffpräferenzen und retrybare 503-Belegqueue
  (400 bleibt abgewiesen).
- `web/e2e/demo.spec.ts`, `web/e2e/mobile.spec.ts` und
  `web/e2e/failover.spec.ts`: echte Demo-Antworten, ehrlicher Tageszustand
  ohne Stadt-/Stationsfilter, Stationsnamen, schmale Layouts, mobile
  Fokuswiederherstellung und Outbox-Sync nach NAS-Rückkehr.

Die konkrete Browserabnahme und ihr Laufstand stehen in
[QUALITAET.md](../entwicklung/QUALITAET.md).
