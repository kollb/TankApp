# Arbeitsauftrag: KHPV als schaltbares Rechtsregime in TankApp integrieren

> Stand: 13.12.2026 · **Arbeitsauftrag, keine Rechtsauskunft.**
> Grundlage: Entwurf der Kraftstoffhöchstpreisverordnung (KHPV) vom
> 02.12.2026. Der Entwurf ist nicht die bestätigte Rechtslage; die App bildet
> ihn technisch ab und erfindet keine Werte.

## Inhaltsverzeichnis

- [1. Ziel](#1-ziel)
- [2. Rechtslage, die die App abbilden muss](#2-rechtslage-die-die-app-abbilden-muss)
- [3. Ein einziges Steuerungsmodell](#3-ein-einziges-steuerungsmodell)
- [4. Integration in den bestehenden Regime-Kalender](#4-integration-in-den-bestehenden-regime-kalender)
- [5. Entscheidungslogik](#5-entscheidungslogik)
- [6. API, Health und UI](#6-api-health-und-ui)
- [7. CLI `tankapp.py khpv`](#7-cli-tankapppy-khpv)
- [8. Optionale Formel (nur mit lizenzierten Daten)](#8-optionale-formel-nur-mit-lizenzierten-daten)
- [9. Tests (mindestens)](#9-tests-mindestens)
- [10. Doku](#10-doku)
- [11. Abnahmekriterien](#11-abnahmekriterien)
- [12. Arbeitsweise](#12-arbeitsweise)
## 1. Ziel

Baue **eine einzige, schaltbare KHPV-Schicht** in TankApp:

- Die KHPV gilt zunächst **01.01.2027 bis 31.03.2027** und kann verlängert
  oder vorzeitig beendet werden.
- Die Schicht lässt sich **ohne Codeänderung und ohne Dienstneustart**
  aktivieren, beobachten, verlängern und abschalten.
- Sie kontrolliert **eine** Konfigurationsdatei und **eine** CLI:
  `runtime/khpv.json` und `python tankapp.py khpv ...`.
- Sie wirkt konsistent in **Regime-Kalender, Entscheidung, API, UI, Health,
  Doku und Tests**.
- **Kein Autobahn-Sonderfall:** Der Zuschlag von 0,35 €/L und die
  Autobahn-Erkennung werden bewusst **nicht** implementiert. Das ist eine
  dokumentierte Grenze, keine stille Annahme.

**Nicht Ziel:** Argus-O.M.R.-Daten scrapen, einen amtlichen Cap raten, die
12-Uhr-Regel ändern oder eine Rechtsberatung ersetzen.

## 2. Rechtslage, die die App abbilden muss

Relevante Eckpunkte aus dem KHPV-Entwurf:

- Gilt für **Super E5, Super E10 und Diesel B7** an öffentlichen Tankstellen.
- Kein Angebot und kein Forderpreis **oberhalb** des jeweils geltenden
  Höchstpreises.
- MTS-K/Bundeskartellamt ermittelt werktäglich (Mo–Fr) je Sorte einen
  Höchstpreis und veröffentlicht ihn.
- Wirksamkeit: **12:00 Uhr des Folgetags**, wenn seit der Veröffentlichung
  mindestens 20 Stunden vergangen sind; sonst 12:00 Uhr des übernächsten
  Tages. Gilt bis zum nächsten Höchstpreis oder bis zum Außerkrafttreten.
- Länder können abweichende Höchstpreise festlegen. **Diese Version
  implementiert keine Länder-/PLZ-Abweichungen**; sie sind als Grenze zu
  dokumentieren, nicht zu erfinden.
- Autobahn-Tankstellen haben nach Entwurf einen pauschalen Zuschlag von
  0,35 €/L. **Nicht implementieren.** Autobahn-Stationen werden wie
  Bundes-Stationen behandelt; dadurch kann der Cap zu niedrig sein. Das muss
  in `docs/planung/LUECKEN.md` als offene Grenze stehen.
- Der amtliche Cap ist die **einzige Wahrheit**. TankApp berechnet ihn nicht
  aus eigenen Preisen und leitet ihn nicht aus Stationspreisen ab.

## 3. Ein einziges Steuerungsmodell

### 3.1 Neue Datei `app/khpv.py`

Neue, nur von der Standardbibliothek abhängige Schicht. Keine Imports aus
`app.config`, `app.decide`, `app.regimes` oder `app.data` (Importzyklen
vermeiden).

Öffentliche API (Namen als Vorschlag, konsistent halten):

```python
KHPV_SCHEMA = 1
MODES = ("off", "observe", "enforce")
LEGAL_STATUS = ("announced", "confirmed", "ended")
FUELS = ("e5", "e10", "diesel")

def default_config_path(settings) -> Path: ...
def load_config(path: Path | None = None) -> dict: ...
def save_config(config: dict, path: Path) -> None: ...       # atomar
def validate_config(config: dict) -> dict: ...               # normalisiert
def effective_until(config: dict) -> datetime: ...
def is_active(config: dict, at: datetime) -> bool: ...
def cap_for(config: dict, fuel: str, at: datetime) -> dict | None: ...
def state_for(config: dict, fuel: str, at: datetime) -> dict: ...
def regime_entries(config: dict) -> tuple[dict, ...]: ...
def notice_for(config: dict, fuel: str, at: datetime) -> dict | None: ...
def decision_blockers(config, fuel, station_price, at) -> list[str]: ...
def clip_minima(minima, cap_floor): ...
def clip_window_item(item, cap_floor): ...
```

### 3.2 Konfigurationsdatei `runtime/khpv.json`

Eine Datei, ein Schema, atomar geschrieben. Beispiel:

```json
{
  "schema": 1,
  "mode": "off",
  "legal_status": "announced",
  "valid_from": "2027-01-01T00:00",
  "valid_until": "2027-03-31T23:59",
  "extended_until": null,
  "fuels": ["e5", "e10", "diesel"],
  "max_cap_age_days": 7,
  "cap_source": {"kind": "manual"},
  "caps": [
    {
      "fuel": "e10",
      "value_eur_l": 1.799,
      "valid_from": "2027-01-01T12:00",
      "published_at": "2026-12-31T14:00",
      "source": "MTS-K/Bundeskartellamt, veröffentlichte Fassung"
    }
  ],
  "updated_at": "2026-12-13T10:00:00+01:00",
  "updated_by": "operator"
}
```

Regeln:

- `mode=off`: keine Wirkung, keine Notices, keine Blocker, keine
  Regime-Einträge. Verhalten identisch zu vor der Änderung.
- `mode=observe`: Status/Notices in API/UI/Health, aber **keine** harte
  Sperre und **kein** Clipping. Zum Prüfen vor der Aktivierung.
- `mode=enforce`: Cap wird angewendet; fehlt ein belastbarer Cap, wird die
  Handlung gesperrt (siehe Abschnitt 5).
- `legal_status` ist Anzeige-/Sicherheitsfeld. `enable` setzt
  `legal_status=confirmed` nur mit explizitem `--confirmed`; ohne den
  Schalter wird `observe` gesetzt.
- `effective_until = extended_until or valid_until`. `extend` ändert nur
  `extended_until`; `disable` setzt `mode=off`; `enable` ändert `mode` und
  optional `legal_status`.
- `caps` ist eine **Historie**, nicht ein Einzelwert. Je Sorte gilt der
  jüngste Eintrag mit `valid_from <= at`. Alte Einträge bleiben für Replay
  und Nachvollziehbarkeit erhalten.
- `cap_source.kind`:
  - `manual` (Default): Werte werden über die CLI aus der amtlichen
    Veröffentlichung eingetragen.
  - `argus_csv` (optional): liest eine vom Betreiber bereitgestellte CSV mit
    Argus-O.M.R.-Tagesendnotierungen und berechnet den Cap nach Anlage 1.
    Nur wenn die Daten lizenziert vorliegen; kein Scraping.
  - `http_json` (optional): nur mit dokumentierter, stabiler URL und
    explizitem Feld-Mapping; keine HTML-Schatzsuche.
- Keine Secrets in `runtime/khpv.json`. HTTP-Zugangsdaten nur über
  Umgebungsvariablen.
- Zeitangaben sind lokale Wanduhrzeiten in `Europe/Berlin`; mehrdeutige oder
  nicht existierende DST-Zeiten werden wie in
  `engine/config.py::normalize_regimes` abgelehnt.
- Validierung: `value_eur_l` endlich und plausibel (0,5–5,0 €/L),
  `valid_from < valid_until`, `extended_until > valid_until`, `fuels` ⊆
  `{"e5","e10","diesel"}`, `max_cap_age_days` ganzzahlig 1–31, keine
  unbekannten Felder.
- `load_config` cached nach Datei-Mtime, damit CLI-Änderungen im laufenden
  NAS-Dienst ohne Neustart wirken.

### 3.3 Umgebungsvariablen

- `TANKAPP_KHPV`:
  - ungesetzt/leer: `runtime/khpv.json`; fehlt sie, ist der Zustand `off`.
  - `off`: erzwingt `mode=off` unabhängig von der Datei.
  - `observe`/`enforce`: erzwingt diesen Modus (für Tests/Betrieb).
  - Pfad zu einer `.json`: verwendet genau diese Datei.
- `TANKAPP_KHPV_PATH` (optional): Default-Pfad überschreiben.
- `TANKAPP_REGIMES=off` bleibt der Forschungs-Schalter für **alle**
  Regime-Marker. Dokumentieren: Er unterdrückt auch die KHPV-Regime-Einträge,
  aber nicht die Entscheidungslogik; für einen vollständigen Gegenmesslauf
  beide Schalter (`TANKAPP_KHPV=off` und `TANKAPP_REGIMES=off`) setzen.

## 4. Integration in den bestehenden Regime-Kalender

In `app/regimes.py`:

- Den bisherigen 2027-01-01-Eintrag mit `kind="tax_step"` und
  `announced_value=17.0` **behalten**: Er beschreibt weiterhin das Ende des
  befristeten Tankrabatts (31.12.2026), nicht die KHPV. Nur seine `source`
  bereinigen: „Ende des Tankrabatts 2026“; die Formulierung „Spritpreisdeckel
  … angekündigt“ gehört ab jetzt ausschließlich in die KHPV-Schicht.
- Die 2026er-Steuerschritte (Mai/Juni-Rabatt, Oktober-Rabatt) unverändert
  lassen.
- `regime_entries(config)` erzeugt für die KHPV zusätzliche Kanten; sie
  stehen **neben** dem `tax_step` am selben Tag und werden von
  `normalize_regimes` wegen der unterschiedlichen `kind` nicht dedupliziert:
  - Startkante am ersten tatsächlich wirksamen Cap-Zeitpunkt
    (`caps[].valid_from`, frühester Eintrag; ohne Cap derzeit `valid_from`)
    mit `kind="price_cap"`, `fuel=None`, `announced_value=None`,
    `status="announced"` (bzw. `"in_force"` nur nach bestätigter Rechtslage),
    `source="KHPV-Entwurf 02.12.2026"`.
  - Endkante am ersten Zeitpunkt **nach** `effective_until` (z. B.
    `2027-04-01T00:00`, nicht `23:59`) mit `kind="price_cap"`, `fuel=None`,
    `announced_value=None`, `status="announced"`, Quelle „KHPV-Ende“.
  - Bei `extend` wandert nur die Endkante; bei `disable` entfallen beide.
  - Die Kante markiert den **Preisniveau-Bruch**, nicht den bloßen
    Rechtsbeginn: Ein Cap, der erst ab 12:00 gilt, erzeugt die Kante um
    12:00, nicht um 00:00.
- `TANKAPP_REGIMES=off` unterdrückt alle Einträge, auch die KHPV-Kanten.
- `Settings.from_env()` kombiniert `regimes_from_env()` mit
  `khpv.regime_entries(...)`; `engine_config()` reicht das Ergebnis wie
  bisher an `engine.config.Config` weiter.
- `app/gate_context.py::regime_notice_for` muss Cap-Einträge mit
  `announced_value=None` nicht mehr stillschweigend verwerfen. Ergänze
  `kind`, `source`, `cap_known` und eine verständliche Meldung. Der
  bestehende `regime_notice`-Vertrag bleibt rückwärtskompatibel.
- Der `regime_ref` bleibt die bestätigte Kante; `announced` bleibt Szenario.
  Die KHPV darf keine alte Gate-Evidenz öffnen.

## 5. Entscheidungslogik

In `app/decide.py`:

- Neue stabile Blocking-Codes in `ACTION_BLOCKING_REASONS` und
  `_BLOCK_REASON_TEXT`:
  - `price_cap_unknown` — KHPV aktiv im Modus `enforce`, aber für diese
    Sorte liegt kein gültiger Cap vor.
  - `price_cap_stale` — der jüngste gültige Cap ist zu alt. Default **7
    Kalendertage**, konfigurierbar über `max_cap_age_days` in
    `runtime/khpv.json`; Wochenende und Feiertage dürfen die Frist nicht
    fälschlich auslösen.
  - `price_cap_exceeded` — beobachteter Stationspreis liegt oberhalb des
    geltenden Caps (Toleranz 0,005 €/L für Rundung).
- Priorität: unmittelbar **vor** `regime_check_pending` (also nach
  `model_not_released`). Die Codes sind maschinenlesbar, stabil und werden in
  `app/decision_metrics.py` als technische Sperren geführt.
- Verhalten:
  - `mode=off`: keine neuen Codes, keine Änderung.
  - `mode=observe`: keine Blockierung; nur `khpv`-Status/Notice.
  - `mode=enforce`, Cap vorhanden: keine Blockierung wegen des Caps;
    Entscheidung rechnet mit dem Cap als Obergrenze.
  - `mode=enforce`, Cap fehlt/zu alt: `decision_ready=false` mit
    `price_cap_unknown` bzw. `price_cap_stale`; Preisanzeige bleibt.
  - beobachteter Preis > Cap + Toleranz: `price_cap_exceeded`; nicht still
    auf den Cap kürzen, weil der beobachtete Preis dann nicht als real
    gelten kann.
- Cap-Anwendung auf Fenster:
  - Ermittle für jedes Fenster `[start, end)` den **kleinsten gültigen Cap**
    (`cap_floor`) über den Zeitraum. Wechselt der Cap im Fenster, gilt der
    niedrigste Wert.
  - Clippe die effektive Minima-Matrix vor `expected_saving`,
    `expected_net_saving`, `expected_window_min_price` und vor
    `_window_p_value`/`p_lohnt`. Keine p-Werte aus ungeclippten Minima.
  - Clippe auch `expected_price` des Fensters, aber nur als **Obergrenze**
    `min(mean, cap_floor)`. Das ist keine exakte Erwartung unter der
    Kappung; kennzeichne den Wert entsprechend, statt Scheinpräzision zu
    veröffentlichen. Die aktuelle Beobachtung (`anchor`) wird **nicht**
    geclippt.
  - Ist der Cap im Fenster nicht durchgehend bekannt, keine
    Verteilungs-Minima/Savings ausgeben; in `enforce` blockieren, in
    `observe` nur Hinweis.
- `valid_until` der Entscheidung bleibt `min(Preisfrische, Modellalter,
  Cap-Gültigkeit)`; ein Cap-Wechsel ist ein zusätzliches Gültigkeitsende.

## 6. API, Health und UI

### 6.1 `/api/v1/decide`

Ergänze einen Block:

```json
"khpv": {
  "mode": "enforce",
  "active": true,
  "legal_status": "confirmed",
  "valid_from": "2027-01-01T00:00",
  "valid_until": "2027-03-31T23:59",
  "cap_known": true,
  "cap_eur_l": 1.799,
  "cap_valid_from": "2027-01-01T12:00",
  "cap_source": "MTS-K/Bundeskartellamt",
  "cap_exceeded": false,
  "notice": "Höchstpreis aktiv: 1,799 €/L (Super E10), gültig ab 01.01.2027 12:00."
}
```

- Bei `mode=off`: `khpv` fehlt oder ist `{"mode":"off","active":false}`;
  keine Verhaltensänderung für alte Clients.
- `regime_notice` bleibt erhalten; bei Cap-Einträgen zusätzlich
  `kind="price_cap"` und `cap_known`.
- `blocking_reasons` enthält die neuen Codes nur, wenn sie tatsächlich
  blockieren.

### 6.2 `/api/v1/health`

Ergänze unter `khpv`:

- `mode`, `active`, `legal_status`, `valid_until`, `cap_known`,
  `last_cap_update`, `fuels_with_cap`, `status` (`ok`/`warn`/`blocked`).
- `status=blocked`, wenn `enforce` aktiv und für eine konfigurierte Sorte
  kein gültiger Cap vorliegt; `warn` bei `observe` oder nahendem Ablauf.

### 6.3 Web-GUI

- `web/src/api/types.ts`: `khpv`-Typ ergänzen.
- `OverviewPage`/Entscheidungsansicht: sichtbarer, knapper Hinweis:
  - aktiv + Cap bekannt: „Höchstpreis gilt: 1,799 €/L (E10), ab …“.
  - aktiv + Cap unbekannt: „Höchstpreis ist aktiv, amtlicher Wert fehlt —
    keine Handlungsempfehlung.“
  - `observe`: „Höchstpreis wird beobachtet (noch nicht freigegeben).“
  - `off`: kein Hinweis.
- `formatBlockingReason` um die drei neuen Codes ergänzen.
- Keine neue zweite Ansicht; nur die bestehende Oberfläche erweitern.
- Microcopy nach `docs/produkt/MICROCOPY.md`: ehrlich, knapp,
  handlungsleitend; keine Ersparnisgarantie.

### 6.4 Systemkonfiguration und Systemseite

Die KHPV-Konfiguration ist **Systemkonfiguration**, keine persönliche
Einstellung. Sie gehört nicht in „Fahrzeug & Tank“ oder „Profile“, sondern in
die bestehende Systemseite und in die Laufzeitkonfiguration des Dienstes.

**Eine Quelle, drei Zugänge:**

| Zugang | Zweck | Wirkung |
|---|---|---|
| `runtime/khpv.json` | dauerhafte Systemkonfiguration | maßgeblich; Mtime-Cache, Änderung ohne Neustart |
| `TANKAPP_KHPV` | System-/Container-Override | `off`/`observe`/`enforce` oder Pfad; Vorrang vor der Datei |
| `python tankapp.py khpv …` | kontrollierte Änderung | schreibt atomar in die Datei |

- `nas-up` legt die Datei unter `runtime/` an — nicht ins Image, nicht nach
  `data/raw`. Sie ist **kein Secret** und darf in die Laufzeit-Sicherung.
- Die Systemseite (`web/src/features/system/SystemPage.tsx`) zeigt im Tab
  „Status & Jobs“ einen **schreibgeschützten** KHPV-Block: Modus,
  Rechtsstatus, Fenster, `effective_until`, je Sorte Cap + Quelle + Alter,
  `cap_known`, `cap_exceeded`, `status` (`ok`/`warn`/`blocked`) und den
  nächsten Wechsel.
- **Kein freies Editieren der Cap-Werte in der GUI.** Cap-Werte sind
  Rechtsdaten; sie kommen aus der amtlichen Veröffentlichung und werden nur
  über die CLI eingetragen. Ein Tippfehler im Browser darf keine Empfehlung
  scharf stellen.
- **Optionaler, standardmäßig ausgeschalteter Schreibweg:** ein
  **deeskalierender** Moduswechsel in der Systemseite über
  `POST /api/v1/system/khpv` — nur `enforce → observe`, `observe → off`
  bzw. `disable`. Eskalation (`off → observe → enforce`), Verlängerung und
  Cap-Werte bleiben der CLI vorbehalten. Der Endpunkt verlangt
  `TANKAPP_READ_TOKEN`, einen expliziten Bestätigungstext im Body und
  schreibt `runtime/khpv-audit.jsonl` (Zeit, Akteur/Quelle, alt → neu).
  Ohne gesetztes Token bleibt der Endpunkt aus (`404`, wie ein unbekannter
  POST-Pfad).
- `--confirmed` bleibt der einzige Weg zu `enforce`; die GUI kann eine
  rechtskräftige Schranke nicht scharf stellen, nur entschärfen.

## 7. CLI `tankapp.py khpv`

Neuer Subcommand in `tankapp.py` (Standardbibliothek, atomare Writes auf
`runtime/khpv.json` — dieselbe Systemkonfiguration, die die Systemseite nur
liest):

```bash
python tankapp.py khpv status
python tankapp.py khpv observe
python tankapp.py khpv enable --confirmed --until 2027-03-31
python tankapp.py khpv extend --until 2027-06-30
python tankapp.py khpv disable
python tankapp.py khpv cap set --fuel e10 --value 1.799 \
  --valid-from 2027-01-01T12:00 --source "MTS-K/Bundeskartellamt"
python tankapp.py khpv cap list
python tankapp.py khpv cap clear --fuel e10
```

Anforderungen:

- `status` zeigt Modus, Fenster, `effective_until`, je Sorte den letzten
  Cap mit Quelle und Alter, sowie den nächsten Wechsel.
- `enable` ohne `--confirmed` setzt `observe`; mit `--confirmed` setzt
  `enforce` und `legal_status=confirmed`.
- `extend` validiert `> valid_until`; `disable` setzt `mode=off`, löscht
  aber keine Cap-Historie.
- Alle Schreibvorgänge atomar (Temp-Datei + `os.replace`), keine Secrets
  ausgeben.
- Änderungen wirken im laufenden Dienst ohne Neustart (Mtime-Cache).

## 8. Optionale Formel (nur mit lizenzierten Daten)

Lege `app/khpv_formula.py` nur an, wenn `cap_source.kind="argus_csv"`
unterstützt wird:

- Eingabe: CSV mit `date,region,fuel,price_eur_l` (Argus-O.M.R.
  Tagesendnotierungen, vDIP); 11 Tanklagerregionen.
- Berechnung nach Anlage 1: 7-Tage-Mittel je Region, Sortierung, Mittel der
  zweit- bis vierthöchsten Regionen, 10-%-Dämpfungsregel, Bruttomarge
  (E5 0,153; E10 0,122; Diesel 0,161 €/L), Umsatzsteuer, Rundung auf zwei
  Nachkommastellen.
- Fehlende Tage: letzter verfügbarer Wert; vor dem 08.01.2027 Mittel der
  vorhandenen 2027er-Werte.
- Keine Netzwerk-/Scraping-Abhängigkeit im Default. Formel-Tests mit
  Fixtures und Grenzfällen (zu wenige Tage, 10-%-Schwelle, Rundung).
- Wenn die Formel nicht zweifelsfrei belegt ist: `manual` bleibt Default
  und die Formel ist nicht produktiv.

## 9. Tests (mindestens)

- `tests/test_khpv_config.py`: Schema, Defaults, Validierung, atomares
  Schreiben, unbekannte Felder, DST-Fehler, `effective_until`.
- `tests/test_khpv_state.py`: active/inactive, `off`/`observe`/`enforce`,
  Cap-Historie, `cap_for` vor/nach 12:00, Verlängerung, vorzeitiges Ende.
- `tests/test_khpv_regime.py`: Start-/Endkante, `extend` verschiebt nur das
  Ende, `off` erzeugt keine Einträge, 2026er-Einträge unverändert.
- `tests/test_khpv_decision.py`:
  - `off` = bitgleiches Verhalten (Regression).
  - `observe` = Notice, keine Blocker.
  - `enforce` + Cap = Fenster-Minima/Savings ≤ Cap, p-Werte aus geclippten
    Minima.
  - `enforce` ohne Cap = `price_cap_unknown`.
  - veralteter Cap = `price_cap_stale`.
  - beobachteter Preis > Cap = `price_cap_exceeded`.
- `tests/test_khpv_cli.py`: status/enable/extend/disable/cap set, ohne
  Neustart sichtbar, keine Secrets im Output.
- `tests/test_khpv_api.py`: Decide-/Health-Schema, Rückwärtskompatibilität.
- `web/src/features/...test.tsx`: Banner, Blocking-Text, `off` ohne Banner,
  Systemseite zeigt den KHPV-Block schreibgeschützt, ohne Token kein
  Schreibendpunkt.
- `tests/test_khpv_admin.py` (nur falls GUI-Schreibweg): Token-Pflicht,
  Bestätigungstext, nur deeskalierend, Audit-Zeile, kein `caps`-Schreiben.
- `tests/test_khpv_formula.py` (nur falls Formel): Fixtures und
  Grenzfälle.
- Bestehende Tests dürfen nicht rot werden; `off` ist der Default.

## 10. Doku

- `docs/betrieb/BETRIEB.md`: Regime-Kalender-Abschnitt ersetzen:
  KHPV-Fenster, `runtime/khpv.json`, CLI, Verlängerung/Abschaltung,
  Verhalten ohne Cap, Grenze Autobahn/Länder. Die bisherige Checkliste
  „**Nicht tun:** den Spritpreisdeckel als `price_cap` eintragen …“ wird
  abgelöst: Ein `price_cap`-Eintrag mit `announced_value=None` ist ein
  **Markierungseintrag ohne Wirkung**; erst `mode=enforce` zusammen mit einem
  belegten Cap schneidet Pfade. Kein geratener Wert, kein automatisches
  Scharfstellen durch den bloßen Kalendereintrag.
- `docs/planung/REGIME.md`: A15 von „offen“ auf „Entwurf bekannt,
  Cap-Quelle/Formel und Autobahn/Länder bewusst begrenzt“ aktualisieren;
  R4/R5-Bezug herstellen.
- `docs/planung/LUECKEN.md`: offene Grenzen (Autobahn, Länder-/PLZ,
  amtlicher Cap-Feed, Formel nur mit lizenzierten Daten).
- `docs/referenz/API.md`: `khpv`-Block, neue Blocking-Codes,
  Health-Felder; optionaler `POST /api/v1/system/khpv` (nur deeskalierend,
  Token, Audit) und der schreibgeschützte Systemseiten-Zustand.
- `docs/produkt/MICROCOPY.md`: neue Hinweise.
- `docs/releases/CHANGELOG.md`: Eintrag; `app/version.py` nur bei einem
  echten Release anheben (Repo-Regel).
- `docs/planung/TODO.md`: nur konkrete offene Aufgaben, keine
  Doppelpflege.

## 11. Abnahmekriterien

1. `mode=off` verhält sich exakt wie vor der Änderung; bestehende Tests und
   Golden Files bleiben grün.
2. `observe` zeigt Status/Notices, blockiert aber nie.
3. `enforce` mit gültigem Cap:
   - keine Cap-Blocker,
   - alle Fenster-Minima ≤ `cap_floor`; Savings und p-Werte stammen aus
     genau diesen geclippten Minima,
   - `cap`-Block in Decide/Health/UI sichtbar.
4. `enforce` ohne/zu alten Cap: `decision_ready=false` mit dem richtigen
   Code; Preisanzeige bleibt.
5. `enable`/`extend`/`disable` wirken ohne Neustart; Verlängerung ändert
   nur die Endkante.
6. Kein Autobahn-Code, kein +0,35-Zuschlag, keine Länder-/PLZ-Logik.
7. Die Systemseite zeigt Modus, Cap, Quelle, Alter und `status`
   schreibgeschützt; ohne `TANKAPP_READ_TOKEN` gibt es keinen
   KHPV-Schreibendpunkt. Die GUI kann nur deeskalieren, nie `enforce`,
   verlängern oder Cap-Werte setzen.
8. Keine Secrets in Git oder `runtime/khpv.json`.
9. Doku und Tests sind aktualisiert; der CI-Spiegel aus
   `.github/workflows/tests.yml` ist lokal grün.

## 12. Arbeitsweise

- Zuerst `AGENTS.md`/`CLAUDE.md` lesen und die dortigen Regeln einhalten.
- Änderungen klein und in einer Kohorte halten; keine zweite GUI.
- Nach der Implementierung den vollständigen CI-Spiegel lokal fahren:

```bash
python -m ruff check app tankapp.py data-tools/polling_plan.py data-tools/collect_prices.py engine data-tools/export_influx.py data-tools/upload_influx.py data-tools/ab_backtest.py tests
python -m ruff format --check app tankapp.py data-tools/polling_plan.py engine data-tools/export_influx.py data-tools/ab_backtest.py tests
python -m pytest -q -n auto
npm --prefix web test && npm --prefix web run build
npm --prefix web run test:e2e
npm --prefix web run test:e2e:demo
```

- Bei Web-Änderungen `npm --prefix web run build:rp2` und `rp2/dist/`
  mitcommitten.
- Erst committen und den Arbeitsbranch pushen, wenn alles grün ist; im
  Abschluss Commit und Push-Status nennen. Kein Force-Push.
