# TankApp API — Endpunkte & Spezifikation

> Stand: 28.11.2026 · App-Version **0.78.0** — vollständiger Spezifikationsstand (Legacy-/Deprecated-Routen zuletzt am 16.12.2026 gegengeprüft).

> Aktualisiert 16.12.2026: Die persönlichen Receipt-/Wallet-Routen (`/fills`,
> `/fills.csv`, `/fills/summary`) sind **deprecated** und liefern den HTTP-Header
> `Deprecation: true`; sie bleiben vorerst aus Kompatibilitätsgründen verfügbar.
> Die Web-App ruft sie nicht mehr auf. `/overview` enthält kein `fills`-Feld;
> `/decide` und `/stats/summary` enthalten keine Wallet-Zusammenfassung.
> `POST /recommendations/{id}/outcome` ist davon verschieden und bleibt als
> Lern-/Decision-Outcome-Pfad erhalten. Nachfolgende Legacy-Details sind keine
> aktuelle Produkt- oder Response-Spezifikation, soweit dieser Hinweis sie
> ausdrücklich ersetzt.

## Inhaltsverzeichnis

- [Auth & Limits](#auth--limits)
- [Übersicht](#übersicht)
- [Decide (B4 Primär)](#decide-b4-primär)
- [Episodes & Intent (B4)](#episodes--intent-b4)
- [Fills (B4 Belege)](#fills-b4-belege)
  - [Beleg-Verlauf (GET)](#beleg-verlauf-get)
  - [Beleg stornieren (DELETE, A3)](#beleg-stornieren-delete-a3)
  - [CSV-Export (A6)](#csv-export-a6)
- [Stats Summary (B4 Markt und Advice)](#stats-summary-b4-markt-und-advice)
- [Health](#health)
- [Stations](#stations)
- [Series](#series)
- [Forecast](#forecast)
  - [Forecast-Messfelder (B0, seit 0.56.0)](#forecast-messfelder-b0-seit-0560)
- [Last Forecasts (RP2)](#last-forecasts-rp2)
- [Model History (A, seit 0.90.0)](#model-history-a-seit-0900)
- [Heatmap (B3.9)](#heatmap-b39)
- [Selection / Meine Stationen (B3.10)](#selection--meine-stationen-b310)
- [Collector Status (B3.11)](#collector-status-b311)
- [Collector Heartbeat (POST, B3.11)](#collector-heartbeat-post-b311)
- [Jobs Trigger (POST, Issue 50)](#jobs-trigger-post-issue-50)
- [Job starten (POST, B6 — Startknopf)](#job-starten-post-b6--startknopf)
  - [Externer Rechen-Worker (seit 0.94.0)](#externer-rechen-worker-seit-0940)
- [Job-Log (GET, B6)](#job-log-get-b6)
- [KHPV (Spritpreisdeckel)](#khpv-spritpreisdeckel-deeskalierender-gui-endpunkt)
- [Route Evaluate (B3.12)](#route-evaluate-b312)
- [Deprecation alter Alltags-Routen (B5, Konzept §11.3)](#deprecation-alter-alltags-routen-b5-konzept-113)
- [Fehlercodes](#fehlercodes)
- [Beispiele](#beispiele)

> Historische Release-Notizen folgen. Neu seit 0.91.1: `/health` nennt `city_options` — die Städte des Polling-Sets, unabhängig vom Stadtfilter (NAS und RP2-Fallback). Neu seit 0.77.0: jede Veröffentlichung trägt `bootstrap_mode` (`default`|`regime_short`), der als `+bootstrap=…` in `model_contract` eingeht. Neu seit 0.76.0: `/decide` liefert höchstens fünf Alternativen, mit `price_fresh` und `ref_price_fresh`; `station_id` setzt den Bezugsanker. InfluxDB-Readiness ist eine interne Betriebswartefunktion, kein API-Endpunkt. Neu seit 0.70.0 (A70): Vertrags-/Regime-Gates, Health-Verfügbarkeit. Neu seit 0.68.1: Modell-Parameter
> im Forecast-Payload (`beta`, `ar_phi` u. a.). Neu seit 0.68.0 (A21-B5):
> Vertragskohorten-Gate (`gate_context`), Vertrags-Pooling in stats/summary und Schicht-B-Provenienz. Neu seit 0.67.0 (A21-B4):
> DST-sichere lokale Forecast-Blöcke mit UTC-Identität, echte Restfenster bis
> `latest_by`, getrennte physische/What-if-Mengen und ein expliziter
> Nutzenvertrag (`benefit_contract`). Partial-Block-Draws werden als
> `suffix_minima` veröffentlicht; ältere Publikationen bleiben mit
> `draw_scope: "legacy_whole_block"` lesbar, sind aber entsprechend markiert.
> Davor seit 0.66.0 (A21-B3):
> das Archiv ist fail-closed in den Ledger eingebunden (Alarm
> `archive_corrupted`, A21-B3.1), und der Backup-Herzschlag hängt an der
> Verifiziertheit (Alarm `backup_unverified`, A21-B3.2). Davor neu seit 0.65.0 (A21-B2,
> Issues #202–#204): die **Messung beginnt an der Requestzeile**
> (Client-Leerlauf steht als `idle` im `Server-Timing`, außerhalb von
> `total`/`X-Process-Time`; jede Antwort trägt eine `X-Request-ID`, der
> Pi-Proxy die Spans `pi_*`/`nas_*`), **ein Lesezustand je Revision** für
> `/overview` (`data_version`, `partial_errors`, Singleflight) und
> **Ablagen an der Datenabhängigkeit** (Verlauf am Preisstand statt an
> Litern; Dateistempel mit Inode und Inhaltsabdruck statt `int(mtime)`).
> Neu seit 0.64.0 (A21-B1,
> Issues #198–#201): die **Freigabekette** von `decide`
> (`blocking_reasons`, `valid_until`, `decision_ready = (action !=
> "no_advice")`, siehe [Decide](#decide-b4-primär)) und die
> **Beleg-Aliasse** unter dem O39-Leseschutz (`POST /fills`,
> `POST …/outcome`, `DELETE /fills/{id}` und `GET /fills/{id}` nur noch mit
> `Authorization: Bearer <TANKAPP_READ_TOKEN>`, siehe
> [Auth & Limits](#auth--limits)). Davor seit 0.52.0 (Batch 7 des
> Optimierungs-Befunds):
> jede Antwort trägt `X-Process-Time` und `/health` einen
> [`performance`](#health)-Block (O37); `If-None-Match` → `304` gilt nicht mehr
> nur für `/overview`, sondern auch für `decide`, `stations`, `heatmap`,
> `stats/summary`, `selection` und `last_forecasts` (O25, siehe
> [Auth & Limits](#auth--limits)); gzip fährt API-Antworten mit Stufe 1.
> Davor seit 0.50.1: die
> 12-Uhr-Bodenkante (B30) fährt in [Heatmap](#heatmap-b39) und
> [Selection](#selection--meine-stationen-b310) mit (`law_floor`,
> `points_before_law`, `days_before_law`) — Beobachtungen vor
> `price_law_local` zählen dort nicht mehr mit. Davor seit 0.50.0: der
> Lese-Schutz für persönliche Daten (O39, `TANKAPP_READ_TOKEN`) und der
> Wochen-Rückblick (O31), der in `health.notify` seine letzte Woche nennt.
> Davor seit 0.49.1: die
> Stations-Antwort ist die verbindliche Form für die App (siehe
> [Stations](#stations)); der RP2-Fallback liefert sie seit RP2 v4.3 mit
> `cities` und je Zeile `observed_at`, und ein Fehlerpayload trägt bei
> unerwarteten Ursachen bereinigten Klartext in `detail` (O44, siehe
> [Fehlercodes](#fehlercodes)). Neu seit 0.49.0: die
> Prognose-Veröffentlichung ist aufgeteilt (eine Datei je Station, Index mit
> Zeigern, O22 Maßnahme d); der `publication`-Block im Health-Payload nennt
> zusätzlich `index_bytes`/`file_count`/`largest_file_bytes` und den Grund
> `incomplete`, die Endpunkte liefern dieselbe Struktur wie vorher.
> Davor neu seit 0.48.0 (Batch 5 des
> Optimierungs-Befunds):
> normierte Fenstersterne mit Rohwert/Basisrate (O12), 0,5-Gleichstände (O7),
> strikte Belegfenster und Netto-Umweg-Provenienz (O8/O9), 7×24-
> Personalisierung (O2/O3), Forecast-Support (O10), LOO-Heatmap (O11),
> benannte Strecken/Zeitwertstufe (O14/O15) sowie Server-Uhrzeit für Belege
> ohne `tanked_at` (O43). Seit 0.47.0: `backup` (Alter der Laufzeit-Backups,
> O33) in `/health`, und der Server antwortet mit **HTTP/1.1** statt HTTP/1.0 —
> mehrere Anfragen teilen sich eine Verbindung (O24). Seit 0.46.0:
> `notify.mode` (Push-Modus, O42),
> `price_implausible`-Zähler (O35) in `/health`,
> `implausible_price` je Station (O35), Fenster-Meldungen über den
> ntfy-Kanal (O29). Davor: B3/B4/B5, Ereignis-Pipeline
> (`POST /api/v1/jobs/trigger`, Issue 50) und die Endpunkte aus 0.10.0:
> Beleg-Storno (`DELETE /api/v1/fills/{id}`, A3), Beleg-Verlauf
> (`GET /api/v1/fills`), CSV-Export (`GET /api/v1/fills.csv`, A6),
> `alarms[]` + `version`/`commit` in `/health` (B4/B9). Seit 0.40.0 nennt das
> Advice-Tagebuch den Grund einer Ablehnung (`decline_reason`) und den Namen der
> Station (`station_name`). Seit **0.44.0** (Batch 1 des
> Optimierungs-Befunds)
> trägt jeder Beleg die Herkunft seiner Tankuhrzeit (`clock_hour_source`, O1),
> der Feedback-Store trägt `schema_version` (damals 4, seit 0.83.0 **8**; Alt-
> bestände werden beim Laden migriert, [BETRIEB.md](../betrieb/BETRIEB.md)), und `/health` nennt Größe und
> Lesbarkeit der Prognose-Veröffentlichung (`publication`, O22) samt der Alarme
> `publication_large`/`publication_unreadable`.
> Alles serverseitig, keine Demo-Fallbacks (Ehrlichkeits-Regel, Konzept §0.4).

## Auth & Limits

Kein App-weites Rate-Limit: Die App läuft im Heimnetz (LAN-only) — keine
`X-RateLimit-*`-Header, kein `429` auf Lesen, keine API-Keys
(`TANKAPP_API_KEYS` und `TANKAPP_RATE_*` sind ersatzlos entfernt,
`app/ratelimit.py` gelöscht). Auth gibt es an zwei Stellen, beide optional und
beide dasselbe Schema (`Authorization: Bearer <Secret>`):

- **Uploader-Webhook** (`POST /api/v1/jobs/trigger`, nur mit konfiguriertem
  `TANKAPP_WEBHOOK_TOKEN`; ohne Secret existiert der Endpunkt nicht → `404`,
  falsches Secret → `403`).
- **Lese-Schutz für persönliche Daten (O39, seit 0.50.0, ausgeweitet auf
  Beleg-Aliasse A21-B1.3/0.64.0):** Mit gesetztem
  `TANKAPP_READ_TOKEN` antworten `GET /api/v1/fills`, `/api/v1/fills.csv`,
  `/api/v1/fills/summary`, `/api/v1/advice/diary`, `/api/v1/profiles`
  (+ `/api/v1/profiles/{id}`), `/api/v1/episodes` und `/api/v1/overview` nur
  noch mit `Authorization: Bearer <Secret>`; sonst `401` mit
  `{"error_code": "unauthorized"}` und `WWW-Authenticate: Bearer`. **Seit
  0.64.0** sitzen auch die Beleg-Aliasse hinter demselben Guard, weil sie
  einen Vollbeleg zurückgeben oder einen Lesebypass erlauben würden:
  `GET /api/v1/fills/{id}` (Detail), `POST /api/v1/fills`
  (Idempotenz-Retry mit bekannter `id` liefert den Vollbeleg),
  `POST /api/v1/recommendations/{id}/outcome` (Alias zu `record_fill`,
  Antwort ist der Beleg) und `DELETE /api/v1/fills/{id}` (idempotentes
  Storno, antwortet mit dem Beleg). Der Read-Guard geht **jedem**
  Store-Zugriff und der Schreib-Budget-Prüfung voran: ohne Secret kein
  State-Change, `401` statt `400`/`404` — auch im Fehlerpfad und über den
  Pi-Proxy, der den `Authorization`-Header unverändert durchreicht.
  Bewusst **ohne** Read-Guard bleiben `PUT/POST /api/v1/profiles*` und
  `POST /api/v1/episodes/{id}/intent` (ohne `outcome`): sie antworten nicht
  mit einem Vollbeleg (Restgrenze, benannt im PR #198–#201). Ohne die
  Variable bleiben alle Routen unverändert offen — die Entscheidung (was im
  LAN lesbar
  ist und für wen) steht in
  [BETRIEB.md](../betrieb/BETRIEB.md#zugriff-im-lan-was-lesbar-ist-o39-seit-0500), der
  Stand in `/api/v1/health` → `personal_data.read_protected`. Markt- und
  Modelldaten (`health`, `stations`, `series`, `forecast`, `heatmap`,
  `selection`, `stats/summary`, `collector/status`, `jobs/*/log`) sind nie
  betroffen.

**Schreib-Budget (B5):** Die Ledger-Endpunkte `POST /api/v1/fills`,
`POST /api/v1/episodes/{id}/intent` (+ `outcome`-Alias) und
`DELETE /api/v1/fills/{id}` teilen sich ein Budget von **20 Schreibungen
je Client-IP und Minute** (rollendes 60-s-Fenster). Darüber hinaus: `429`
mit `{"error_code": "write_rate_limited"}` und `Retry-After: 60`. Das
Budget schützt das Ledger vor einem defekten Client, nicht vor Angreifern;
Heartbeat, Job-Knopf und Webhook zählen nicht mit, und Lesen bleibt immer
frei (GUI-Polling).

- **Protokoll (O24, seit 0.47.0):** Der Server antwortet mit `HTTP/1.1` —
  aufeinanderfolgende Anfragen teilen sich eine Verbindung (Keep-Alive),
  jede Antwort trägt `Content-Length`. Antworten, die den Request-Body nicht
  lesen (429 Schreib-Budget, 413 zu großer Body, chunked, unlesbare Länge),
  beenden die Verbindung und sagen es mit `Connection: close`: Ein ungelesener
  Body läge sonst vor dem nächsten Request derselben Verbindung. Eine
  Keep-Alive-Verbindung ohne Anfrage endet nach 65 s
  (`Handler.timeout`), damit ein vergessenes Tab keinen Thread hält.
  Nachweis: `curl -sv --http1.1 …/api/v1/health …/api/v1/health` zeigt
  „Re-using existing connection“.
- JSON/UTF-8, Zeiten Europe/Berlin angezeigt, UTC gespeichert; `Cache-Control: no-store`
  überall außer: content-hashierte Assets (`/assets/…`, `immutable`) und die
  semi-statischen Antworten `heatmap`/`last_forecasts`
  (`public, max-age=900` — sie ändern sich nur mit dem Modelllauf, B7).
  `no-store` bleibt bewusst stehen, auch wo ein ETag fährt: Die Revalidierung
  macht die GUI selbst (`web/src/api/client.ts`), persönliche Zahlen gehören nicht in
  einen Festplatten-Cache.
- **Revalidierung (B7, ausgeweitet mit O25/0.52.0):** `200`-Antworten auf
  `/api/v1/overview`, `/decide`, `/stations`, `/heatmap`, `/stats/summary`,
  `/selection` (+ `/stations/selection`) und `/last_forecasts` tragen ein
  `ETag` (Datenstand + Route + Parameter). Schickt der Client es als
  `If-None-Match` und hat sich der Datenstand nicht geändert, antwortet der
  Server `304 Not Modified` **ohne Body und ohne Neuberechnung** — der
  Datenstand ist derselbe Stempel wie beim Overview (Collector-Heartbeat,
  Engine-/Selektions-Artefakt, Feedback-Store, Polling-Set plus ein
  60-s-Uhrzeitfenster). Persönliche Endpunkte (`fills`, `profiles`,
  `episodes`, `advice/diary`) und die Influx-Pfade mit frei wählbarem Fenster
  (`series`, `forecast`, `day`) revalidieren bewusst nicht.
- JSON-Antworten werden ab 512 Byte als `Content-Encoding: gzip` ausgeliefert,
  wenn der Client `Accept-Encoding: gzip` schickt (B7); `Vary: Accept-Encoding`
  ist immer gesetzt. **Stufe 1** statt 6 (O25/0.52.0): gemessen an 2,08 MB JSON
  11,3 ms/18,1 % der Rohgröße gegen 46,2 ms/13,9 % — die CPU-Zeit fällt auf dem
  NAS bei jedem Poll an, die paar Prozent Größe im LAN nicht.
- **`X-Process-Time` (O37, seit 0.52.0):** Jede Antwort — auch `304`, `404` und
  statische Dateien — trägt die Bearbeitungszeit in Sekunden
  (`X-Process-Time: 0.004182`), dieselbe Konvention wie gunicorn/nginx. Die
  Zusammenfassung (p95, Maximum, langsamste Route) steht in
  `/api/v1/health` → [`performance`](#health); das Budget in
  [QUALITAET.md](../entwicklung/QUALITAET.md#selbstmessung-des-servers-seit-0520).
  **Seit 0.65.0 (A21-B2.1) beginnt die Zahl mit dem Eingang der Requestzeile.**
  Clientleerlauf zwischen zwei Keep-Alive-Anfragen zählt nicht mehr mit; er
  steht als eigener Span `idle` im `Server-Timing`.
- **`Server-Timing` (A21-B2.1, seit 0.65.0):** Benannte Dauerabschnitte
  **derselben** Antwort in Millisekunden, damit eine langsame Antwort ohne
  Attach-Profiler erklärbar ist:

  | Span | Bedeutung |
  |---|---|
  | `idle` | Clientpause vor der Anfrage — **nicht** in `total` |
  | `body` | Request-Body lesen |
  | `history` | Influx-Verlauf (inkl. 7-Tage-Kurve/Band des Overview) |
  | `ledger` / `advice` / `wallet` / `stats` | Ledger lesen, Advice-Statistik (inkl. Bootstrap), Wallet-Statistik, Statistik-Ebene gesamt |
  | `publication` | Modell-Veröffentlichung parsen |
  | `snapshot` | Entscheidungs-Snapshot (Store-Sperre/Pfad) |
  | `serialize` / `gzip` | JSON-Serialisierung, Kompression |
  | `total` | Bearbeitung bis zum Antwortkopf (= `X-Process-Time`) |

  Die Namen sind eine **Whitelist** (`app/metrics.py::SPANS`); unbekannte
  Namen werden verworfen. Der Versand (Socket-Schreiben) liegt **nach** dem
  Antwortkopf und steht deshalb nicht im Header dieser Antwort, sondern als
  `performance.send_p95_ms` in `/health`.
- **`X-Request-ID` (A21-B2.1, seit 0.65.0):** Korrelations-ID je Anfrage.
  Ein Client-Wert wird nur übernommen, wenn er
  `[A-Za-z0-9._:-]{1,64}` genügt (sonst zufällig erzeugt) — der Wert landet im
  Antwortkopf, nie im Log, und erzeugt kein hochkardinales Metrik-Label.
  Der Pi sendet dieselbe ID an die NAS und legt die NAS-Antwortwerte
  `X-Process-Time`/`Server-Timing` **unverändert** als
  `X-TankApp-NAS-Process-Time`/`X-TankApp-NAS-Server-Timing` daneben.
  Sein eigenes `Server-Timing` trägt `pi_total`, `pi_proxy` (Wartezeit auf die
  NAS, inklusive Lesen der Antwort) und die NAS-Spans mit Präfix `nas_`:

  ```
  Server-Timing: pi_total;dur=182.400, pi_proxy;dur=180.100,
                 nas_history;dur=120.000, nas_total;dur=150.000
  X-TankApp-NAS-Process-Time: 0.150000
  X-TankApp-NAS-Server-Timing: history;dur=120.000, total;dur=150.000
  ```

- Schreib-Endpunkte:
  - `POST /api/v1/collector/heartbeat` (Collector-Herzschlag, B3.11)
  - `POST /api/v1/jobs/trigger` (Uploader-Webhook, Issue 50; nur mit konfiguriertem `TANKAPP_WEBHOOK_TOKEN`, Auth per `Authorization: Bearer <Token>`)
  - `POST /api/v1/episodes/{episode_id}/intent` (Nutzer-Intent setzen, B4) bzw. `POST /api/v1/recommendations/{id}/outcome` (Alias, schreibt ein Fill gegen den letzten Snapshot; die Beleg-Antwort steht seit 0.64.0 hinter dem O39-Leseschutz, A21-B1.3)
  - `POST /api/v1/fills` (Persönliche Tankbelege für Wallet-Ledger, B4; seit 0.64.0 mit O39-Leseschutz, A21-B1.3)
  - `DELETE /api/v1/fills/{id}` (Beleg stornieren: `voided`-Flag statt Löschen, A3; seit 0.64.0 mit O39-Leseschutz, A21-B1.3)
  - `POST /api/v1/profiles`, `PUT /api/v1/profiles/{id}`, `POST /api/v1/profiles/{id}/activate`, `POST /api/v1/profiles/activate`, `DELETE /api/v1/profiles/{id}` (Fahrzeug-/Haushaltsprofile ohne Login, A1)
- Lesend, aber persönlich: `GET /api/v1/fills` (Verlauf), `GET /api/v1/fills.csv` (Export, A6), `GET /api/v1/fills/summary` (Monats-/Jahresbilanz, A4), `GET /api/v1/profiles` (Profil-Liste, A1), `GET /api/v1/advice/diary`, `GET /api/v1/episodes` und `GET /api/v1/overview` — seit 0.50.0 mit `TANKAPP_READ_TOKEN` geschützt (O39, siehe oben)
- Nicht implementierte Schreib-Endpunkte → `501` mit JSON `{"error_code": "not_implemented"}` (außer RP2 Fallback lokal)

## Übersicht

| Endpunkt | Neu | Aufgabe |
|---|---|---|
| `GET /api/v1/decide?city=...&fuel=...&liters=40` | **B4** | Handlungsempfehlung + 3-Wege-Vergleich + Snapshot-Emission |
| `GET /api/v1/episodes?status=due` | **B4** | Offene / fällige Episoden für Due-Prompts |
| `GET /api/v1/advice/diary?limit=50&outcome=` | **GUI 3** | Prognose-Tagebuch: echte Settlements des Advice-Ledgers (Fenster, Preis, Ergebnis) |
| `POST /api/v1/episodes/{episode_id}/intent` | **B4** | Nutzer-Intent setzen (`wait`, `navigate`, `dismiss`) |
| `POST /api/v1/fills` | **DEPRECATED** | Legacy-Receipt-API; Antwort trägt `Deprecation: true` |
| `GET /api/v1/fills` | **DEPRECATED** | Legacy-Receipt-Verlauf; Antwort trägt `Deprecation: true` |
| `DELETE /api/v1/fills/{id}` | **DEPRECATED** | Legacy-Receipt-Storno; nicht mehr von der Web-App genutzt |
| `GET /api/v1/fills.csv` | **DEPRECATED** | Legacy-Receipt-Export; Antwort trägt `Deprecation: true` |
| `GET /api/v1/fills/summary` | **DEPRECATED** | Legacy-Wallet-Zusammenfassung; nicht mehr Teil der Web-App |
| `GET /api/v1/profiles` | **A1** | Fahrzeug-/Haushaltsprofile (ohne Login, serverseitig) |
| `GET /api/v1/stats/summary?city=...&fuel=...` | **B4** | Markt-Backtest, Advice-Lernkennzahlen und Güte-Kacheln; keine persönliche Wallet-Bilanz |
| `GET /api/v1/health` | erweitert | App online, **`version`/`commit` (B9)**, **`alarms[]` (B4)**, Jobs (inkl. `settlement`), Archiv, Modelle, Selektion, Collector |
| `GET /api/v1/stations?fuel=e10&city=...` |  | Aktuelle Preise, frisch ≤30 Min |
| `GET /api/v1/series?city=...&station_id=...&fuel=...&hours=24` |  | Verlauf 1–168h |
| `GET /api/v1/forecast?city=...&station_id=...&fuel=...` |  | Modell-Ausblick 24h + 3d/7d |
| `GET /api/v1/last_forecasts` |  | Für RP2-Cache, nur 24h Horizonte |
| `GET /api/v1/heatmap?city=...&fuel=...&kind=...&weeks=6&basis=…&station_id=...` | **B3.9** | DoW×Stunde Niveau + Cheap-Prob, Vergleichs-Basis wählbar (B12) |
| `GET /api/v1/selection?fuel=...&city=...` | **B3.10** | Meine Stationen mit δ̂ |
| `GET /api/v1/collector/status` | **B3.11** | Pi/tmpfs Livestatus (Influx → NAS-File → lokal) |
| `POST /api/v1/collector/heartbeat` | **B3.11** | Collector-Herzschlag ans NAS (ohne InfluxDB) |
| `POST /api/v1/jobs/trigger` | **Issue 50** | Uploader-Webhook: Inferenz-Job nach sicherem InfluxDB-Write (Debounce + Idempotenz) |
| `GET /api/v1/jobs/{job}/log?lines=200` | **B6** | Letzte Zeilen von `runtime/jobs/{job}.log` — dieselbe Datei wie `tail -f` auf dem NAS |
| `POST /api/v1/jobs/{job}/run` | **B6** | Startknopf des GUI: Job jetzt ausführen (ohne Passwort; nur bei laufendem Job-Betrieb, abschaltbar per `TANKAPP_GUI_JOB_START=0`) |
| `POST /api/v1/jobs/run` | **B6** | Dieselbe Aktion mit Job im Body: `{"job": "models"}` (ohne `job`: `models`); unbekannter Name → `400 invalid_query`, läuft bereits → `409 job_already_running`. Das ist die Form, die der System-Tab tatsächlich aufruft (`SystemPage.tsx`) |
| `POST /api/lab/replay` | **A21-B5.4** | Historie nachrechnen: `{"from_date": "2026-07-01"` \| `"2026-04-01"}` startet den Replay-Job (202 = gestartet, 409 = läuft bereits bzw. `job_paused`, 400 = `invalid_from_date`); Fortschritt über `GET /api/v1/jobs` |
| `GET` / `POST /api/lab/diagnose/causes` | **A21-B5.7** | In-memory Ursachenablauf: `POST {}` startet eine niedrig priorisierte, same-source gepaarte Komponentenablationsmessung; `GET` liefert Status/kompakte Aggregate und während `running` `progress` (Phase, Fit-Gruppen, Laufzeit, vorsichtige Restzeit). Unabhängige Fit-Gruppen laufen cgroup-begrenzt prozessparallel (max. vier); bei Pool-Fehler serieller, ausgewiesener Fallback. Das Ergebnis enthält je Ablation `ablation_coverage` (`scored_n/eligible_n`, Brier-Aggregation, sichere aggregierte Gründe) und `execution` (parallel/seriell/Fallback). Liest Replay-Store, Historie, vorhandenen Archivcache und Config, schreibt weder Gate/Evidenz noch Job-/Runtime-Datei und baut keinen kalten Archivcache. Fehlende Eingaben → `status: "unavailable"`, keine Ursachenbehauptung bei fehlender Paar- **oder Komponenten-Brier-Abdeckung**. |
| `GET /api/v1/lab/replay/status` | **A21-B5.5** | Stand des Replay-Laufs: `status`, `progress`, `cursor` (zuletzt gerechneter Tag), `done`/`total`, `paused_at`, `resumable` |
| `POST /api/v1/lab/replay/pause` | **A21-B5.5** | Pause anfordern (kooperativ am Tages-Checkpoint): `200 pausing`, bei bereits pausiertem Lauf `200 paused` mit `already: true`, sonst `409 not_running` |
| `POST /api/v1/lab/replay/resume` | **A21-B5.5** | Ab dem gespeicherten Cursor fortsetzen: `202 resumed`, `409 job_already_running` / `409 nothing_to_resume` |
| `GET /api/v1/route/evaluate?...` | **B3.12** | Umweg-Ökonomie serverseitig |

## Decide (B4 Primär)

`GET /api/v1/decide?city=Frankfurt&fuel=e10&liters=40&value_of_time=12` (auch als `/v1/decide` erreichbar)

Parameter (Ergänzung zu B4, Konzept §11.1):

| Parameter | Bedeutung |
|---|---|
| `latest_by` | ISO-Zeit (naiv = Europe/Berlin); spätester akzeptabler Tankzeitpunkt. Fenster (`windows_today`/`windows_week`) und die F1-Entscheidung enden spätestens hier (§4.1 H, §4.3 T_max). Unlesbar → `400 invalid_latest_by`. |
| `station_id` | Optionale Bezugsstation für `/decide`: alle Alternativen und Umwegkosten werden gegen diese ID gerechnet. Unbekannte ID → `400 unknown_station`. Ohne Angabe wählt der Server die günstigste frische Station (sonst den ersten Set-Eintrag). Die GUI sendet im Atlas nur die aktuell gewählte, angeheftete oder nächste Station mit frischem Preis. |
| `mode` | `onroute` (Default, nur Mehrweg gegenüber der Vergleichsstation) oder `dedicated` (Extrafahrt ab Zuhause: Hin + Rück, §10) |
| `home_lat`, `home_lon` | Heimatkoordinate für `mode=dedicated`; ohne Angabe nutzt die App die Ankerdistanz aus dem Polling-Set. Ungültig → `400 invalid_home`. |
| `value_of_time`, `consumption`, `speed` | wie B4; der verwendete Zeitwert steht in `context` |
| `tank_percent` | **A2**: Füllstand 0–100 (F3 „Tank bei ¼ — kann ich warten?“). Übersetzt über `tank_capacity_l` und Verbrauch in Restreichweite. Außerhalb 0–100 → `400 invalid_tank`. |
| `tank_capacity_l` | **A2**: Tankgröße 20–120 l (Default 50), nur zusammen mit `tank_percent` wirksam. Außerhalb → `400 invalid_tank`. |
| `range_km` | **A2**: Restreichweite direkt (z. B. Bordcomputer), 0–1500 km; schlägt `tank_percent` vor. Außerhalb → `400 invalid_tank`. |
| `quantity_mode` | **A21-B4.3**: `physical` (Default) begrenzt die verwendete Menge auf die freie Tankkapazität; `what_if` hält die angefragten Liter als ausdrücklich hypothetisches Szenario fest und sperrt jede reale Aktionsfreigabe. Ungültig → `400 invalid_quantity_mode`. |
| `profile_id` | **Phase 0 (seit 0.83.0)**: optionale Profil-Kennung (≤ 64 Zeichen, nur als Kontext). Trennt die Hysterese-Vorgeschichte zusätzlich zu Station und Kraftstoff und wird im Advice-Snapshot gespeichert; sie ändert keine Schwelle und lädt kein Profil (Profilwerte wie `liters`/`consumption` kommen weiter als eigene Parameter). Die eigene GUI sendet sie nicht. |

**Bezugsstation und Alternativen (Atlas):** `primary.station.id` ist die Bezugs-ID,
gegen die jede Zeile in `alternatives_nearby` gerechnet wurde. Der Server liefert
höchstens **fünf Alternativen zusätzlich** zur Bezugsstation, absteigend nach
`net_eur` (größte Netto-Ersparnis zuerst). Die vorhandene Kandidatenregel bleibt:
Es zählt `price`, sonst `last_price`; der letztere Wert bleibt sichtbar, wird
aber nicht als frisch ausgegeben. Jede Alternative trägt `price_fresh`, und
`ref_price_fresh` kennzeichnet die Frische des für alle Zeilen verwendeten
Referenzpreises. Das Feld ist auch bei `false` gesetzt, damit alte Preise nicht
als Live-Meldung missverstanden werden. Ein Client, der Netto-€ an einer
separaten Stationsliste darstellt, muss die ID mit der eigenen Referenz
abgleichen und bei fehlender oder nicht frischer Referenz auf den reinen
Preisvergleich zurückfallen.

**Schließzeit-Puffer und Risiko-Abschlag (P3, seit 0.79.0):** Jede Alternative
trägt `closing` (`status` `ok` / `closing_soon` / `unknown`, `remaining_min`,
`required_min`) und `closing_soon`; eine Station, die vor Ankunft schließt,
wird herabgestuft und nie beste Alternative. Dazu stehen `risk_discount_eur`
(€/L, höchstens 0,01), `effective_net_eur` (Netto abzüglich des Abschlags)
und `stability` je Alternative. **`stability` ist derzeit immer `null`** — die
Stabilitätskennzahl wird im Live-Pfad nicht berechnet (die Berechnung war nie
verdrahtet, die Funktionen sind mit 0.82.0 entfernt,
[LUECKEN](../planung/LUECKEN.md#bewusste-grenzen)). Damit gilt aktuell
`risk_discount_eur = 0,0` und `effective_net_eur = net_eur`; die Felder bleiben
im Vertrag, damit Clients nichts neu lernen müssen, sobald eine Kennzahl
existiert.

**Mengenvertrag (A21-B4.3):** `context.liters_requested` ist die angefragte Menge,
`context.liters` und `quantity.used_liters` die tatsächlich für Rechnung,
Ranking und Anzeige verwendete Menge. Bei bekanntem Füllstand ist
`quantity.available_liters = capacity × (1 − percent / 100)` und die verwendete
Menge höchstens diese freie Kapazität; zum Beispiel ergeben 55 L, 25 % und
55 L Kapazität **41,25 L**, nicht 55 L. Bei `quantity_mode=what_if` bleibt die
Szenariomenge erhalten, `quantity.mode` lautet `what_if`,
`benefit_contract.action.hypothetical_only` ist `true` und
`primary.action` bleibt `no_advice`. 0 % (leer), 100 % (voll), unbekannt sowie
NaN/Inf sind getrennte Fälle; ein voller Tank setzt `tank_full`, unbekannter
Füllstand setzt keine erfundene Kapazität.

**Tankstand (A2):** Mit `tank_percent`/`range_km` antwortet `decide` zusätzlich
mit einem `tank`-Block: `range_km` (Restreichweite), `reserve_range_km`
(Reserve = 5 l ÷ Verbrauch × 100), `state` (`empty` ≤ Reserve, `low` ≤ 2 ×
Reserve, `ok`), `blocks_wait` und `message` (Klartext). `state: "empty"`
blockiert eine Warte-Empfehlung: Die angezeigte Aktion kippt von `wait` zu
`refuel_now` mit dem Tank-Begründungstext („Warten riskant, Reserve reicht
~X km“), und der Snapshot im Ledger erhält genau diese angezeigte Aktion plus
`tank_state` — die Tabelle selbst bleibt unangetastet (Güte-Gate, Shadow).
Der Block ist Physik und erscheint unabhängig vom M7-Gate; ohne Tankstand-
Eingabe ist `tank` `null`.

Antwort (Ergänzung): `context` enthält `trip_mode`, `home_used`, `latest_by`,
`horizon_cut`, `liters`, `consumption_l_100km`, `speed_kmh`,
`value_of_time_eur_h`, `z_auto`, `is_peak`, `time_value_rule`. Bei Auto benennt
`time_value_rule` die feste Stufe 16 €/h von 16:30–20:00 Uhr, sonst 10 €/h (O15);
es gibt keinen unsichtbaren Zwischenwert. `thresholds` zeigt die aktiven
Entscheidungsschwellen und den M7-Vorschlag (siehe
[Stats Summary](#stats-summary-b4-markt-und-advice)). Liegt kein Fenster mehr vor
`latest_by`, lautet die Aktion `no_advice` mit dem Hinweis auf den
spätesten Tankzeitpunkt.

**Restfenster und DST (A21-B4.1/.2):** Vergangenheitswerte und Starts vor
`now` sind aus Median, Ranking, Wahrscheinlichkeit und Potenzial entfernt;
der Grenzpunkt bei `now` bleibt ausführbar. `latest_by` ist inklusiv, spätere
Punkte werden ausgeschlossen. Ein Fenster enthält nur noch tatsächlich
verfügbare Forecast-Zeitstempel und trägt `draw_scope`. `whole_published_block`
ist ein vollständiger Block, `suffix_artifact` eine exakte Restblock-Verteilung,
`partial_without_prefix_artifact`/`partial_without_suffix_artifact` fehlt
bewusst Evidenz, und `legacy_whole_block` kennzeichnet eine vor B4.2 erzeugte
Veröffentlichung, die aus Kompatibilitätsgründen nicht still umgedeutet wird.
Der Worker verwendet lokale Kalenderblöcke, serialisiert deren UTC-Start und
trennt beide Herbst-Folds; deshalb bleiben 23-/25-Stunden-Tage und Mitternacht
monoton und identifizierbar.

`personalization` (O2/O3) sagt, ob die Fensterreihenfolge schon nach dem
persönlichen **Wochentag×Stunden**-Profil gewichtet ist: `active`, `n_fills`,
`min_fills` (= 8, die Stärke des Standardprofil-Priors, nicht mehr eine
Aktivierungsschwelle) und `missing_fills`. Jeder Beleg mit Zeitstempel wirkt ab
dem ersten vorsichtig über `(n · empirisch + 8 · Standard) / (n + 8)`; ohne
Belege bleibt die reine Preisreihenfolge. Dieselbe Profilquelle gewichtet auch
die Top-3-Verfügbarkeit der Stationsselektion. `measured_fills` umfasst
Beleg-, Server- und rekonstruierte Zeitstempel; `default_fills` bleibt nur für
nicht rekonstruierbare Altzeilen mit markierter 12-Uhr-Projektion. Die React-GUI
wertet den Baustein derzeit nicht aus (kein Leser in `web/src`, Legacy-Audit
30.11.2026); er bleibt für Drittleser im Payload.

`quality` weist die Engine-Qualität der ausgewählten Station aus
(Konzept §3.3.3): `rolling_picp_7d_pct` (Mittel der Tagesquoten über die
letzten 7 Backtest-Tage, O4), `rolling_picp_7d_points`,
`rolling_picp_7d_days` (Fallzahl: Tage mit bewerteten Punkten),
`rolling_picp_7d_badge` (`green` ≥ 93 %, `yellow` ≥ 90 %, `red` < 90 %,
nominal 95 %, mit Hysterese: Wechsel erst 1,5 pp jenseits der Schwelle;
`null` bei weniger als 3 Tagen oder ohne veröffentlichten Backtest) und `gate`
(`"picp"`, wenn das Güte-Gate greift). Ist `gate` gesetzt, lautet die
Tabellen-Aktion `no_advice` („Keine klare Empfehlung — Prognose derzeit
unsicher …“), egal wie gut die €-Seite aussieht (§4.4/§4.5 Schritt 1);
`primary.action` selbst bleibt vor M7 durch das Kalibrierungs-Gate auf
`no_advice`.

Ermittelt die primäre Handlungsempfehlung nach der €/P-Entscheidungstabelle (Konzept §4.1/§4.2/§4.4, Auswertungsreihenfolge §4.5: F2 → Grauzone → F1). Die Prozent-Gates sind jetzt die **Verteilungs-P** (§4.1–4.3):
- `refuel_now`: Warten brächte < 1,00 € Ersparnis, oder `p_besser` < 50 %
- `wait`: Fenster-Ersparnis ≥ 2 € bei `p_besser` ≥ 70 % (grün) bzw. ≥ 1 € bei ≥ 60 % (gelb)
- `refuel_elsewhere`: Alternative spart netto ≥ 1,50 € trotz Umweg (`p_lohnt` ≥ 50 %)
- `no_advice`: kein Ankerpreis, keine Prognose, Grauzone `p_besser` ∈ [40, 60] % — oder M7-Gate steht aus

`p_besser` = P(min über dem empfohlenen Fenster ≤ p_jetzt − 1 ct) aus den
Bootstrap-Draws; `p_lohnt` je F2-Zeile = P(€_netto > 0); F3 liefert je
Fenster `p_raw` = P(Fenster ≤ Minimum im ±6-h-Umfeld), die Konkurrenzzahl
`p_competitors`, `p_baseline` und `p` für die Sterne. `p` ist gegen die
zufällige Basisrate `p_baseline = 1 / (p_competitors + 1)` normiert (`min(1, p_raw × (k+1))`), damit
Randfenster mit weniger Nachbarn nicht mechanisch höhere Sterne erhalten (O12).
Ohne veröffentlichte Draws
(Altbestand, kein Modell) entfällt das Prozent-Gate ehrlich — es wird keine
Zahl geraten, die €-Seite entscheidet allein.

**Gleichstands-Konvention (O7):** Ein Ergebnis exakt auf der 1,0-ct/L-Schwelle
ist `tie` und zählt als **0,5 Treffer**. Das gilt einheitlich für `p_besser`,
Settlement, Gesamt- und Aktions-Trefferquote, Brier-Ziel und Reliability-Bins.
Eine neutrale Zone gibt es seit 0.92.1 nicht mehr: Bei `wait` ist alles unter
1,0 ct/L Ersparnis `loss`. `refuel_elsewhere` wird am Nettovorteil bei der
Ankunft gemessen, Gleichstand ist genau 0 €
([Engine](ENGINE.md#ein-ereignis-für-p-und-abrechnung-seit-0921)).

M7-Gate (§0.4): Vor der Ledger-Kalibrierung (weniger als 100 Empfehlungen mit Verteilungs-P, kein Brier-Intervall unter beiden Referenzen **oder** kein Reliability-Steigungsintervall, das 1 enthält) antwortet `primary.action` immer mit `no_advice` und `p_correct: null`. Die technische B2-PIT-Kalibrierung eines Forecasts ist davon getrennt. Der Advice-Ledger misst die Tabellen-Aktion trotzdem ab Tag 1 (Shadow-Betrieb): der Snapshot speichert die Verteilungs-P (`p_besser`), Brier misst sie gegen das Settlement — ohne Draws fällt die gespeicherte Schätzung auf die interne Ledger-Quote zurück. Jede Zeile trägt ihre Quelle (`p_source`: `verteilung`|`basisrate`|`keine`); das Gate rechnet ausschließlich über `verteilung` (O5) — die Basisrate wird getrennt ausgewiesen, öffnet das Gate aber nicht. `alternatives_nearby[].p_lohnt` und `windows_today/week[].p` sind Informationswerte aus der Verteilung und hängen nicht am Gate.

**Freigabekette (A21-B1.4, seit 0.64.0):** Eine Handlung wird nur
freigegeben, wenn die **gesamte** aktuelle Evidenz trägt — nicht nur das M7.
Die Kette prüft in Prioritätsreihenfolge: frischer Preis (ein fehlender
Preis mit `last_price`-Fallback ist `price_stale`, kein Anker ohne
Nachweis), offene Station, frische Herkunft (`stale_data_at_origin`), ein
gültiges Modell (`origin` höchstens 24 h alt, mindestens ein
Zukunfts-Punkt), den Modellvertrag (nicht freigegebener Pfad →
`model_not_released`, z. B. `ensemble`/`harmonic_ar2`; normative Matrix
in `app/model_contracts.py`, nur `profile_ar2` mit `decision_release`),
die 12-Uhr-Regime-Prüfung (anhaltendes Muster: Anstiege außerhalb von 12:00
an ≥ 50 % der Tage im 14-Tage-Fenster → `regime_check_pending`; darunter nur
der Hinweis `regime_scenario_pending` im Feld `warnings`), die Pfade (fehlende Draws/Minima →
`paths_missing`, nicht-numerische/NaN/Inf → `paths_invalid`), die
veröffentlichte Güte (`rolling_picp_7d` mit ≥ 3 Tagen; rotes Badge →
`quality_gate`) und als Letztes M7 (`m7_pending`). Ohne Prognosepunkte
zählt allein `forecast_missing`. Die Antwort trägt dazu:

| Feld | Bedeutung |
|---|---|
| `blocking_reasons` | stabile Codes der gebrochenen Glieder, in Prioritätsreihenfolge, ohne Duplikate; `[]` genau bei Freigabe |
| `valid_until` | ISO-Ende der Gültigkeit (min aus Preisfrische und `origin` + 24 h) oder `null` ohne freigegebene Aktion |
| `decision_ready` | genau `true`, wenn `primary.action != "no_advice"` — sonst `false` |

Ohne Freigabe bleibt `primary.action` bei `no_advice`, `p_correct` ist
`null`, und `reason_short` nennt den Evidenzgrund (überstimmt die Kette eine
Tabellen-Aktion) bzw. den Tabellenablehnungsgrund (bei eigener
Tabellen-Ablehnung — an diesem Text hängt der Ledger-Kollaps). Preisspanne
und Fenster bleiben als **Fakten** sichtbar, unabhängig von der Freigabe.
Eine gecachte Antwort darf eine abgelaufene Aktion nicht erneut freigeben:
`/overview` prüft jeden Cache-Treffer gegen `valid_until` (`release_still_valid`)
und baut bei Ablauf neu auf. PIT-Kalibrierung ist kein Universal-Kriterium —
rohe und `pit_24h`-Pfade können freigegeben werden; eine kaputte PIT-Hülle
lässt `raw` zu, eine unbekannte Herkunft sperrt (`origin_unknown`).

**Semantik der Ersparnisfelder (F2, Phase 3 WP1):** `expected_saving_eur` ist aus
Fensterminimum-Draws `max(0, (Preisanker − Median(Fensterminima)) × Liter)`.
Der historische Feld-/Funktionsname bleibt kompatibel; er bezeichnet **keinen
arithmetischen Erwartungswert** und keine gesicherte Nettoersparnis. Ohne
Draws wird auf die ebenfalls bei null abgeschnittene Median-Preis-Differenz
(`expected_saving_median_eur`) zurückgegriffen. Diese beiden Kennzahlen
schneiden Verluste ab und sind daher weder eine Gewinn-/Verlustbilanz noch
ein Ersatz für `p_better`. Daneben steht seit Phase 3 der **signierte
Erwartungswert** `expected_net_saving_eur` (arithmetisches Mittel über alle
Pfade, ohne Kappung — ein Preisanstieg zählt negativ) sowie
`decision_policy.risk.worst_case_saving_eur` und
`worst_case_saving_ct_per_liter` (90-%-Quantil der Fensterminima,
beide signiert) sowie `risk_adjusted_saving_eur` (kann negativ werden). Der Pi erzeugt keine solche Kennzahl aus Randquantilen.
`reachable_quantile` im Advice-Snapshot ist `null` (ex-post-Minimum).
Quantil-Anfragen (`0.25`/`0.50`) sind nicht freigegeben und werden mit
`reachable_quantile_not_released` abgelehnt, bevor ein Snapshot entsteht.
Siehe [ENGINE.md](ENGINE.md#erreichbares-fenster-quantil-phase-3-wp2-seit-0860).

**Nutzenvertrag (A21-B4.4):** `benefit_contract.potential` benennt diese
abgeschnittene Mediangröße als Potenzial (`arithmetic_expectation: false`,
`guaranteed: false`, `losses_included: false`). Sie ist getrennt von
`benefit_contract.ranking` (Median der noch nutzbaren q50-Punkte), der
`probability` (Draw-Wahrscheinlichkeit), `action` (ausführbare oder
hypothetische Strategie) und `strategy_utility` (erst nach Replay/Settlement
verfügbarer realisierter Netto-Nutzen). `oracle.reachable_by_strategy` ist
explizit `false`: Das reale Fensterminimum ist eine Untergrenze, kein
versprochener Erfolg. Diese Benennung gilt auch im `stats/summary`-Feld
`benefit_contract`; Score-Aliasse heißen dort `strategy_saving_eur`,
`realized_policy_delta_eur` und `oracle_lower_bound_eur`.

**O45 — beide Basen, benannt.** `expected_saving_eur` (Fensterminima) und
`expected_saving_median_eur` (Medianpreis `expected_price`) sind verschiedene
Größen und können weit auseinanderliegen: Bei 2,229 €/L aktuell, 2,221 €/L
Medianpreis und 2,191 €/L Median der Fensterminima sind das 2,09 € gegen
0,44 € (55 L). Die €-Gates der Tabelle rechnen mit `expected_saving_eur` —
derselben Größe, gegen die `p_besser` und das Settlement (`_realized_min`)
rechnen. `reason_short` nennt deshalb beide Basen, sobald sie
auseinanderfallen („im günstigsten Moment bis zu 2,09 €, im Mittel 0,44 €“),
und die GUI stellt den €-Betrag nur neben einen ct/L-Abstand aus derselben
Basis. Beträge in `reason_short` sind de-DE (Komma).

**Vertragskohorten-Gate (A21-B5.1, seit 0.68.0):** Die statistische
Freigabe (`calibrated`) der Entscheidung gilt nur im **Gültigkeitsbereich**
der Prognose — `gate_context` (Kraftstoff, Modellvertrag ohne Fit-ID,
Kalibrierungsmodus, Entscheidungsvertrag, bestätigter Regime-Zustand) und
`gate_context_source` (`requested`|`current`|`legacy`) stehen in der
Antwort. `calibrated` = statistisches Urteil (`statistical_verdict`) **und**
vollständige Herkunft (`gate_provenance_complete`); Altbestand ohne
Vertragsangaben ist „historische Güte“ und öffnet keine Aktionsfreigabe
(`gate_status` nennt das ausdrücklich). `regime_scenario_pending` weist
angekündigte Regime-Termine als reinen Szenario-Hinweis aus.
`regime_notice` (seit 0.72.1) nennt den **nächsten** Preisniveau-Termin im
Sichtfeld der Prognose — 7 Tage voraus bis 14 Tage zurück, sonst `null`:
`at` (UTC-ISO), `announced_local`, `announced_ct` (ct/L, Vorzeichen =
Richtung), `status`, `phase` (`upcoming`|`recent`) und `days` (ganze Tage bis
bzw. seit der Kante). Reiner Anzeige-Hinweis: Die Engine rechnet nicht mit dem
angekündigten Betrag, die GUI warnt damit vor „günstiger als jetzt“ über die Kante hinweg;
Gates und Kohorten bleiben unberührt. Davon getrennt sperrt `price_step`
(seit 0.92.0) die Empfehlung ab 24 h vor einer Steuerkante, bis der gemessene
Preisschritt steht (seit 0.92.1), höchstens bis 15 Tage danach. Die Sperre endet
ohne Quittierung. Steht der Schritt bis dahin nicht, etwa bei nur teilweiser
Weitergabe, trägt `warnings` den Code `price_step_unsettled`; er sperrt nicht.
Ein
Vertragswechsel braucht eine eigens belegte Freigabe; das GUI nennt den
Gültigkeitsbereich (Labor „Ueberblick“, Microcopy: keine rohen IDs/Daten).
KHPV-Preisdeckel-Kanten (`kind="price_cap"`, `announced_value`/`announced_ct`
`null`) werden ebenfalls gemeldet und tragen zusätzlich `kind`, `source`,
`cap_known` und `message`; `decide` reichert einen aktiven KHPV-Hinweis mit
dem aktuellen Cap-Status an (kein erfundener amtlicher Wert).

**KHPV / Spritpreisdeckel (schaltbare Schicht):** `decide` liefert ein
additives Feld `khpv` (`mode`, `active`, `legal_status`, `valid_from`,
`valid_until`, `effective_until`, `cap_known`, `cap_eur_l`, `cap_valid_from`,
`cap_source`, `cap_exceeded`, `notice`; bei `mode=off` minimal
`{mode:"off",active:false}`). Modi: `off` = keine Wirkung; `observe` =
Hinweis sichtbar, keine Sperre/kein Clipping; `enforce` = Cap als Obergrenze.
Neue Blocking-Codes (vor `regime_check_pending`): `price_cap_unknown`,
`price_cap_stale`, `price_cap_exceeded` (Stationspreis > Cap + 0,005 €/L).
Bei fehlendem/veraltetem Cap im Enforce-Modus bleibt der Preis sichtbar,
aber `decision_ready=false` mit dem passenden Code; Fenster-Minima/Savings/P
werden nur bei durchgehend bekanntem Cap geclippt (Cap-Floor, obere Grenze),
der Ankerpreis nie. `valid_until` der Aktion ist zusätzlich durch
Cap-Gültigkeit/Cap-Wechsel begrenzt.

**Hysterese mit Kontext (Phase 0, seit 0.83.0):** `decision_policy.hysteresis`
(`applied`, `previous_action`, `raw_action`, `margin_eur`, `saving_eur`,
`threshold_eur`, `held`; Haltebereich 0,50 €, `app/decision_policy.py`)
liest die „vorige Aktion“ nur aus Snapshots **derselben Station, desselben
Kraftstoffs und — wenn Anfrage und Snapshot eines nennen — desselben
Profils** (`profile_id`, optionaler Anfrageparameter, höchstens 64 Zeichen;
die eigene GUI sendet ihn nicht). Ein Stations- oder Kraftstoffwechsel erbt
keinen Haltezustand; ohne passenden Vorgänger ist `applied = false` und
`previous_action = null`. Vorher galt die letzte Empfehlung der Episode
unabhängig von Station und Sorte. Dieselbe Profilregel gilt beim
Kollabieren im Tagebuch (`_same_advice`): zwei verschiedene **benannte**
Profile sind zwei Aussagen, Anfragen ohne Profil bleiben mit allem
vergleichbar. Maßgeblich ist die **aufgelöste** Station: Ohne `station_id`
wählt `decide` die günstigste frische Station der Stadt, und genau deren
Vorgeschichte zählt.

**Ehrlichkeits-Regeln:** Ohne frischen/letzten Preis ist `station.price_now` null (kein erfundener Anker, keine Ersparnis-Rechnung). Ohne Prognose sind `windows_today` leer und `recommended_window` null (kein erfundenes Fenster). Fenstergrenzen sind echte Prognose-Zeitstempel (ISO). Neue Veröffentlichungen liefern überlappende 2-h-Fenster mit stündlichen Starts; Altveröffentlichungen behalten ihre disjunkten 2-h-Blöcke. Bei angeschnittenen neuen Fenstern fehlt die Verteilungs-P, solange keine exakten Draws für den Rest vorliegen; `windows_today` und `windows_week` liefern je Fenster `expected_price`, `expected_saving_eur` (vs. jetzt tanken), `p` sowie die auditierbaren F3-Felder `p_raw`/`p_competitors`/`p_baseline`. Alternativen tragen `detour_km_source`: nur `road` bezeichnet eine Straßenstrecke; `estimated_air_circuity` bzw. `estimated_anchor_*` sind klar benannte Schätzungen (O14). Ihre ungerundete Formel für Brutto-, Sprit-, Zeit- und Netto-€ wird identisch bei Entscheidung, Draw-Wahrscheinlichkeit und Beleg-Abrechnung verwendet (O9).

Emittiert automatisch einen Advice-Snapshot im Persistent Store (mit 30-Minuten-Collapse zur Vermeidung von Dubletten). Das Settlement erfolgt durch den Worker-Job gegen *beobachtete* Preise nach Fensterende + 30 min Lag; ohne beobachtete Preise bleibt der Snapshot `pending`, nicht bewertbare Snapshots werden `void` (zählen weder zu n noch zu Brier).

## Overview (B7 Alltags-Aggregat)

`GET /api/v1/overview?city=Frankfurt&fuel=e10&station_id=<uuid>&liters=40&…`

Eine Anfrage statt sechs paralleler GUI-Polls: `decide`, `fills`,
`stats/summary`, fällige `episodes` und die Tageskurve (`day`, inklusive
Tonlagen-Skala `band`) in einer Antwort.

```json
{
  "generated_at": "2026-09-21T17:58:25+00:00",
  "data_version": "9cd4a15b21487971d9fbb02b26b14f96327ed784",
  "partial_errors": [],
  "decide": { "…": "wie /decide, ohne Wallet-Personalisierung" },
  "stats_summary": { "…": "wie /stats/summary, ohne Wallet-Block" },
  "episodes": { "count": 0, "episodes": [] },
  "day": { "points": [], "band": null, "error_code": null },
  "error_code": null
}
```

- **Ein Lesezustand je Revision (A21-B2.2, seit 0.65.0).** `decide` und
  `stats_summary` teilen Ledger, Advice-/Wallet-Statistik und Schwellen — die
  Tageskurve eingeschlossen. Die Revision ergibt sich aus
  `data_version()` (Store, Archiv, Engine-/Selektionsartefakt, Profil,
  Polling-Set), einem 5-Minuten-Zeitfenster und `m7_auto_apply`. Innerhalb der Revision
  dient die Berechnung aus dem Prozessspeicher (auch für Anfragen ohne
  `If-None-Match`); ein neuer Beleg, ein neuer Snapshot, ein neues
  Uhr-/Tagesfenster oder eine geänderte Policy rechnen neu. Parallele
  Anfragen derselben Revision warten auf **eine** Rechnung (Singleflight),
  Fehler werden nicht gespeichert.
- **`data_version`** nennt den Stand, aus dem **alle** Teile der Antwort
  stammen. Sie ist nicht das ETag (das ist `sha1(data_version|route|params)`),
  sondern dessen sichtbarer Anteil: Ein Client kann damit zwei Antworten
  vergleichen, ohne die Kennzahl der Komponenten zu deuten.
- **`partial_errors[]`** benennt Teilausfälle je Komponente — `day`,
  `decide`, `stats_summary`, `fills`, `episodes`
  (`{"component": "…", "error_code": "…"}`).
  `error_code: null` auf oberster Ebene heißt nur „die Anfrage ist nicht
  gescheitert“ — es ist **kein** Vollständigkeitsnachweis (Auditbefund §4.3:
  ohne Influx-Konfiguration stand innen `influx_read_failed`, außen `null`).
  Leere Liste = alle Komponenten haben geantwortet.
- **ETag/304:** Dieselbe Revalidierung wie `decide`/`stats/summary` (O25);
  ein 304 ist eine gültige Antwort und trägt `X-Process-Time`,
  `Server-Timing` und `X-Request-ID` (A21-B2.1). Ein Cache-Treffer wird
  zusätzlich gegen `valid_until` der mitgelieferten Aktion geprüft
  (`release_still_valid`, A21-B1.4) — eine abgelaufene Freigabe erscheint aus
  keinem Speicher erneut.
- Die Teile tragen die Feldformen der Einzelendpunkte, **ohne** neue
  Semantik: `decide` bleibt die Empfehlung mit Snapshot-Emission, `fills` und
  `episodes` bleiben lesend.

## Episodes & Intent (B4)

`GET /api/v1/episodes?status=due`

Liefert fällige Episoden nach Fensterende für den Due-Prompt Banner in der GUI.

`POST /api/v1/episodes/{episode_id}/intent`

Setzt die Nutzer-Absicht (`wait` | `navigate` | `refuel_now` | `dismiss`):
```json
{
  "intent": "wait"
}
```

Unbekannte Episoden-IDs liefern strikt `404 episode_not_found` (kein stilles Umschreiben einer anderen Episode).

## Advice-Tagebuch (GET, GUI Phase 3)

`GET /api/v1/advice/diary?limit=50&outcome=win` (Tab „Labor“, Abschnitt 4
„Wie lernt die App aus Fehlern?“)

Prognose-Tagebuch: je **abgerechneter** Empfehlung (Worker-Job
`settlement`, siehe Stats Summary Schicht B) eine Zeile mit dem, was
versprochen war und was eingetroffen ist. Quelle ist das **Settlement
selbst** (`app/feedback.py`, `settlements[]`), verbunden mit dem Snapshot,
der es ausgelöst hat (`snapshots[]` desselben Episoden-Eintrags) — kein
zweiter Zähler, keine Demo-Zeile.

Parameter:

- `limit` (Default 50, 1–500): neueste zuerst (nach `settled_at`).
- `outcome` (optional): `win`, `loss`, `tie` oder `void`.

```json
{
  "generated_at": "2026-09-14T12:04:11+00:00",
  "count": 12,
  "entries": [
    {
      "snapshot_id": "snap_1a2b",
      "episode_id": "ep_1a2b",
      "settled_at": "2026-09-13T17:35:00+00:00",
      "emitted_at": "2026-09-13T14:00:00+00:00",
      "action": "wait",
      "station_id": "uuid",
      "station_name": "Esso Frankfurt Ost",
      "city": "Frankfurt",
      "fuel": "e10",
      "window_start": "2026-09-13T16:00:00+00:00",
      "window_end": "2026-09-13T18:00:00+00:00",
      "price_then": 1.789,
      "price_window": 1.749,
      "outcome": "win",
      "void_reason": null,
      "regret_eur": null,
      "p_correct": null,
      "p_besser": 0.62,
      "p_source": "verteilung",
      "decline_reason": null,
      "decline_code": null,
      "liters": 40,
      "intent": "wait"
    }
  ],
  "settled_total": 12,
  "reason": null,
  "error_code": null
}
```

Ehrlichkeits-Regeln:

- `price_then` ist der Preis beim Aussprechen (`p_emit` des Settlements),
  `price_window` der **realisierte** Fensterpreis (`p_realized`); bei
  `outcome: "void"` ist `price_window` null und `void_reason` nennt den Grund
  (`no_advice`, `no_emit_price`, `legacy_no_window`, `beyond_series_range`,
  `no_alt_station`, `no_station`, `no_city`, `no_realized_price`).
- `p_correct` bleibt null, solange das M7-Gate aussteht (§0.4);
  `p_besser` ist die Verteilungs-P des Snapshots und unabhängig davon.
- `p_source` nennt die Herkunft der versprochenen P (`verteilung` = aus den
  Prognose-Draws, `basisrate` = Ledger-Quote als Fallback, `keine` = keine
  Schätzung); der Brier wird je Quelle getrennt ausgewiesen, das M7-Gate
  rechnet nur über `verteilung` (O5).
- Leere Liste **mit Grund** statt einer stillen Leere: `reason`
  `no_settlements` (Snapshots da, noch nichts abgerechnet) oder
  `no_advice_history` (noch keine Empfehlung abgegeben).
- `liters` ist die angenommene Tankmenge des Snapshots, nicht der echte Beleg.
- `station_name` kommt aus dem Snapshot und steht im Tagebuch **statt** der
  rohen `station_id`, wenn die Station nicht mehr im aktuellen Set liegt
  (Altbestände ohne Namen fallen auf die ID zurück).
- `decline_reason` ist der Grund der Entscheidungstabelle, wenn die Empfehlung
  „keine“ war (Güte-Gate, fehlender Anker, kein Fenster, Grauzone) — sonst
  `null`. Seit 0.83.0 (Phase 0, Ledger-Schema 8) steht daneben der stabile
  Code `decline_code` (`quality_gate`, `no_anchor`, `no_forecast`,
  `no_window`, `gray_zone`; `unknown` für einen Altbestand ohne eindeutigen
  Textanker, `null` bei jeder echten Empfehlung) — derselbe Code, nach dem
  `stats/summary` die `no_advice`-Voids aufschlüsselt.
- Grauzone (seit 0.92.1): `outcome` ist `void`, `void_reason` ist `gray_zone`.
  Das Tagebuch zeigt dieselbe Ablehnung einmal, auch wenn der Schatten sie alle
  zwei Stunden misst; `settled_total` und `release_block_counts` zählen ebenso.
- Eine erneut bestätigte Entscheidung ist **keine neue Zeile** und schreibt
  auch nichts in den Store (`_same_advice` in `app/feedback.py`): Ablehnungen
  kollabieren ohne Zeitfenster, Handlungsempfehlungen innerhalb von 30
  Minuten. `emitted_at` bleibt dabei der erste Emit-Zeitpunkt (daran hängen
  Fenster, Ankerpreis und P-Schätzung), `settled_at` die Abrechnung. Ein
  **gewechselter Grund** ist dagegen eine neue Aussage und ergibt eine eigene
  Zeile. Der Schreibverzicht ist die Bedingung der ETag-Revalidierung von
  `/overview` (`data_version()` stempelt je Quelle
  `Gerät:Inode:mtime_ns:Größe:Inhaltsabdruck`, B7/A21-B2.3 — gelesen werden
  höchstens 64 KiB je Datei, darüber Kopf und Ende).

Fehler:

- `invalid_query` (400, `limit` außerhalb 1–500)
- `store_too_large`, `diary_read_failed` (500)

Frontend: Tab „Labor“ → Abschnitt 4, Filter „Alle/Warten/Jetzt tanken/
Woanders tanken“ (Filter läuft client-seitig über `action`, der Serverfilter
`outcome` bleibt für gezielte Auswertungen). Gleiche, direkt
aufeinanderfolgende Ablehnungen waren in der früheren GUI zu **einer** Zeile
zusammengefasst (Anzahl „3×“ bzw. „mehrfach“); die aktuelle Labor-Tabelle
(`web/src/features/lab/DecisionLogTable.tsx`) zeigt die Einträge einzeln.
Die Zeitspanne einer Zeile nennt die erste Bestätigung (`emitted_at`) und die
Abrechnung (`settled_at`).

## Fills (B4 Belege)

`POST /api/v1/fills`

Erfasst einen echten Tankbeleg im persönlichen Wallet-Ledger:
```json
{
  "station_id": "uuid",
  "station_name": "Aral Hauptstr.",
  "liters": 40.0,
  "price_paid": 1.689,
  "price_source": "live",
  "fuel": "e10",
  "source": "prompt",
  "episode_id": "ep_123456"
}
```

Der Endpunkt **validiert** (§11.2): `liters` 5–100, `price_paid` 0,40–5,00 €/L,
`fuel` ∈ {e10, e5, diesel}, `station_id` ∈ Polling-Set. Fehlt `price_paid`,
wird der Nowcast-Preis der Station zur Tankzeit gesucht; ohne bestimmbaren
Preis antwortet der Server `400 price_not_available` — es wird **kein**
erfundener Default-Preis verbucht. `tanked_at` (optional, ISO-8601) muss im
plausiblen Fenster liegen — höchstens 90 Tage (Retention) zurück, höchstens
15 Minuten in der Zukunft —, sonst `400 invalid_tanked_at` (B5); ohne Angabe
gilt „jetzt“. Freitext-Felder werden gekappt: `station_name` auf 120, `source`
auf 40 Zeichen (B5). Fehler kommen als 4xx/503
(`invalid_liters`/`invalid_price`/`invalid_fuel`/`invalid_tanked_at`/`price_not_available`/
`invalid_price_source`/`prompt_price_not_live` → 400,
`unknown_station` → 404, `store_too_large`/`store_locked` → 503), nicht
mehr als `200 {"error_code": …}`. `store_locked` heißt: Der
Feedback-Store war während der Wartezeit von 5 s durchgehend belegt
(B11) — derselbe Request darf wiederholt werden.

**Tankuhrzeit (O1, 0.44.0):** `clock_hour` wird serverseitig aus `tanked_at` in
Europe/Berlin abgeleitet — die GUI sendet den Zeitstempel (UTC-ISO), nicht die
Stunde. Der Zeitstempel gewinnt gegen eine widersprechende `clock_hour`-Angabe
(eine Wahrheit je Beleg); ohne Zeitstempel darf ein Client die Stunde weiter
selbst nennen. Ohne beides bleibt der Default 12 Uhr — die Projektionsregel der
Engine (`decision_hour`) — und ist über `clock_hour_source` als erfunden
gekennzeichnet. Vor 0.44.0 war 12 Uhr der Wert **jedes** GUI-Belegs, das
w(h)-Profil lernte also ab dem achten Beleg aus einer Uhrzeit, die nie gemessen
wurde.

**Preis-Herkunft (O17, 0.45.0):** Der Client deklariert je Beleg
`price_source` — `live` (frischer Poll zur Tipp-Zeit, nur der
Ein-Tipp-Beleg „Ja, wie empfohlen“) oder `manuell` (eingetragen, die
Erfassungs-Maske); alles andere ist `400 invalid_price_source`. Ein
expliziter Preis ohne Angabe gilt als `manuell`, ein fehlender Preis mit
Server-Nowcast als `nowcast`. `prognose` vergibt nur die Migration 4 → 5
für Altbestände — neue Belege mit Prognosepreis werden nicht mehr gebucht:
Ein Ein-Tipp-Beleg (`source == "prompt"`) ohne Live-Nachweis wird mit
`400 prompt_price_not_live` abgewiesen statt gebucht, und die GUI fragt
dann in der Maske nach. Vor 0.45.0 trug „Ja, wie empfohlen“ den
**erwarteten** Preis (Median der Prognose) als `price_paid` ein.

Ermittelt automatisch den Compliance-Grad (`followed`, `partial`, `ignored`, `unrelated`) per Zeitstempel-Matching (`tanked_at` vs. Emit-/Fensterzeiten mit 45-min- bzw. −30/+60-min-Slack) und die realisierte Ersparnis im Vergleich zu sofortigem Tanken. Die offene Advice-Folge wird nur durch einen Beleg geschlossen, der die Empfehlung betrifft (`followed`/`partial` bzw. `ignored` an der Emit-Station) — ein fachlich fremder Beleg beendet die Folge nicht.

### Beleg-Verlauf (GET)

`GET /api/v1/fills`

```json
{
  "generated_at": "2026-09-12T08:15:00+02:00",
  "count": 2,
  "fills": [
    {
      "id": "f_2026…",
      "episode_id": "ep_123456",
      "station_id": "6a7fe9a1-…",
      "station_name": "Aral Hauptstr.",
      "tanked_at": "2026-09-12T07:58:00+02:00",
      "clock_hour": 7,
      "clock_hour_source": "beleg",
      "liters": 41.2,
      "price_paid": 1.679,
      "price_source": "live",
      "fuel": "e10",
      "source": "prompt",
      "compliance": "followed",
      "settled": "im_fenster",
      "saved_vs_always_now_eur": 1.84,
      "elsewhere_net_eur": null,
      "elsewhere_net_provenance": null
    }
  ],
  "error_code": null
}
```

Feldbedeutung: `price_source` = `explicit` (Preis selbst eingegeben) oder
`nowcast` (Preis zur Tankzeit aus den Daten ermittelt, weil `price_paid`
fehlte); `saved_vs_always_now_eur` = realisierte Ersparnis gegen „immer
sofort getankt“ (Referenz: `price_now` des ersten Snapshots der Folge, sonst
`price_paid`). `compliance` ∈ `followed`, `partial`, `ignored`, `unrelated`
(Zeitstempel-Matching, siehe [Fills](#fills-b4-belege)). Storno-Felder:
`voided`, `voided_at`. `clock_hour` ist die ganze Stunde der Tankzeit in
Europe/Berlin (Bucket des w(h)-Histogramms), `clock_hour_source` ∈ `beleg`
(aus `tanked_at`) · `server` (kein `tanked_at`: aus dem dokumentierten
Server-Buchungszeitstempel, O43) · `abgeleitet` (nachträglich aus einem
Alt-Zeitstempel rekonstruiert) · `default` (nur nicht rekonstruierbare
Altzeile). Ein `wait`-Beleg trägt zusätzlich `settled: im_fenster` für das
strikte veröffentlichte Fenster oder `kulanz` für die erlaubten −30/+60 Minuten;
Kulanz bleibt sichtbar, zählt aber nur als `partial`, nicht als Qualitäts-Treffer
(O8). Bei einer passenden `refuel_elsewhere`-Folge kann der Client
`actual_detour_km_total` (gefahrene Gesamt-km) mitschicken. Dann enthält der
Beleg `elsewhere_net_eur` und die Annahmen in `elsewhere_net_provenance` mit
`distance_source: actual_receipt`; ohne Angabe wird die gespeicherte
`estimated_snapshot` ausdrücklich so bezeichnet (O9).

Stornierte Belege bleiben mit `voided: true` und `voided_at` in der Liste —
gezählt wird sie in Wallet-Bilanz und w(h)-Profil **nicht** mehr. Fehler:
`store_too_large` (503-Pfad), `fills_read_failed`.

### Beleg stornieren (DELETE, A3)

`DELETE /api/v1/fills/{id}`

Setzt `voided` statt zu löschen und schreibt eine Audit-Zeile
(`{"at", "action": "void_fill", "fill_id"}`) in den Store. Idempotent: ein
zweites Storno desselben Belegs ändert nichts und liefert denselben Beleg.
Seit 0.64.0 (A21-B1.3) verlangt die Beleg-Antwort bei gesetztem
`TANKAPP_READ_TOKEN` den Bearer-Secret (`401 unauthorized` ohne — kein
Storno, kein Beleg, `401` geht `400`/`404` vor, siehe
[Auth & Limits](#auth--limits)).

| Antwort | Bedeutung |
|---|---|
| `200` + Beleg | storniert (oder war schon storniert) |
| `401 {"error_code":"unauthorized"}` | `TANKAPP_READ_TOKEN` gesetzt, Secret fehlt/falsch (A21-B1.3) |
| `404 {"error_code":"fill_not_found"}` | `id` nicht im Store |
| `400 {"error_code":"invalid_query"}` | leere `id` oder Pfad mit weiterem `/` |
| `503 {"error_code":"store_too_large"}` | Store über der Größen-Grenze |
| `503 {"error_code":"store_locked"}` | Store 5 s belegt — wiederholen (B11) |
| `503 {"error_code":"void_fill_failed"}` | Store nicht schreibbar o. ä. |

GUI: Tankbelege-Verlauf im Alltag mit „Stornieren“-Knopf. Ein Storno ist kein
Löschen — die Audit-Spur bleibt, damit die Bilanz nachvollziehbar bleibt.

### CSV-Export (A6)

`GET /api/v1/fills.csv` → `Content-Type: text/csv; charset=utf-8`,
`Content-Disposition: attachment; filename="tankapp-fills.csv"`.

Trennzeichen `;`, Dezimalkomma, zwei Nachkommastellen bei `liter`,
`preis_eur_l` und `ersparnis_eur`; `storniert` = `ja` oder leer. Spalten
(in dieser Reihenfolge):

```text
id;getankt_am;station_id;station;liter;preis_eur_l;kraftstoff;quelle;compliance;ersparnis_eur;storniert
```

`getankt_am` = `tanked_at`, `station` = `station_name`, `quelle` = `source`,
`ersparnis_eur` = `saved_vs_always_now_eur`.

Download-Link im System-Tab. Der Export ist dieselbe Datenbasis wie
`GET /api/v1/fills` — keine zusätzliche Aggregation, keine erfundenen Spalten.

### Monats-/Jahresbilanz (GET, A4)

`GET /api/v1/fills/summary`

Gruppiert die **aktiven** (nicht stornierten) Belege je Kalendermonat und
-jahr in Europe/Berlin — die „Jahresbilanz“ in „Einstellungen“ → Bilanz (Konzept §12).
Belege ohne interpretierbares `tanked_at` fließen in `overall`, aber in keine
Zeile; die Differenz steht in `overall.n_without_date`.

```json
{
  "generated_at": "2026-09-12T12:00:00+00:00",
  "n_fills_total": 14,
  "months": [
    {
      "key": "2026-09",
      "fills": 2,
      "liters": 75.0,
      "total_eur": 126.55,
      "avg_eur_per_fill": 63.28,
      "avg_eur_per_liter": 1.687,
      "saved_eur": 2.0,
      "saved_net_eur": 1.34,
      "detour_cost_eur": 0.66,
      "n_detour_fills": 1,
      "n_detour_estimated": 0,
      "saved_verified_eur": 2.0,
      "n_prognosis_price": 0,
      "baseline_eur": 128.55
    }
  ],
  "years": [ { "key": "2026", "fills": 14, "…": "…" } ],
  "overall": {
    "fills": 14, "liters": 610.5, "total_eur": 1024.9,
    "avg_eur_per_fill": 73.21, "avg_eur_per_liter": 1.679,
    "saved_eur": 18.4, "saved_net_eur": 17.1,
    "detour_cost_eur": 1.3, "n_detour_fills": 3, "n_detour_estimated": 1,
    "saved_verified_eur": 18.4,
    "n_prognosis_price": 0, "baseline_eur": 1043.3,
    "n_without_date": 0, "saved_pct": 1.8
  },
  "error_code": null
}
```

`baseline_eur` ist die „immer sofort getankt“-Referenz: pro Beleg
Referenzpreis (`price_now` des ersten Snapshots der Folge, sonst `price_paid`)
× Liter — rechnerisch `total_eur + saved_eur`. `saved_eur` kann negativ sein
(wer teurer als die Referenz tankt, hat gegen die Baseline verloren);
`saved_pct` bleibt `null`, solange die Baseline nicht positiv ist. Zeilen sind
absteigend sortiert (jüngste zuerst), nur Monate/Jahre mit Belegen — keine
erfundenen Leerzeilen. `saved_verified_eur` (O17, 0.45.0) ist die zweite,
ausdrücklich so benannte Spalte: die Ersparnis ohne Belege mit Prognosepreis
(`price_source == "prognose"`, Altbestand, kein gezahlter Preis) — deren
Anzahl nennt `n_prognosis_price` je Zeile.

`saved_net_eur` (O30, 0.50.0) ist dieselbe Ersparnis **nach** den bekannten
Umwegkosten: `saved_eur − detour_cost_eur`. Die Umwegkosten werden je Beleg
aus `elsewhere_net_provenance` neu gerechnet — `net_economics(ref, paid,
liters, detour_km, consumption_l_100km, speed_kmh, time_value_eur_h)`, also
dieselbe Formel und dieselben Parameter wie in der Entscheidung (`p_lohnt`,
O9) — nicht aus `elsewhere_net_eur` (das ist der Bruttovorteil). Belege ohne
Herkunft kosten nichts und zählen nicht mit (`n_detour_fills`);
`n_detour_estimated` nennt davon die mit geschätzter Strecke
(`distance_source == "estimated_snapshot"`). Ohne Umweg ist netto = brutto —
keine pauschale Schätzung. Dieselben Felder stehen in
`personal_stats.wallet` (30-Tage-Blick).

## Profiles (A1 — Fahrzeug-/Haushaltsprofile, ohne Login)

Verbrauch, Zeitwert, Tankmenge, Kraftstoffart, Tempo und Tankgröße liegen
serverseitig unter `runtime/profiles/profiles.json` — ein Haushalt, kein
Account (LAN-only per Vorgabe). Die GUI liest daraus und schreibt Änderungen
zurück; `city`/`station` bleiben Gerätesache (localStorage).

| Endpunkt | Aufgabe |
|---|---|
| `GET /api/v1/profiles` | `{"profiles": [...], "active": "prof_…" \|\| null}` |
| `POST /api/v1/profiles` | Profil anlegen. Body: `name` (Pflicht, ≤ 40 Zeichen) + optional `fuel`, `liters`, `consumption`, `time_value_eur_h` (0 = Automatik), `speed_kmh`, `detour_mode`, `tank_capacity_l`; Fehlendes bekommt die GUI-Defaults. Das erste Profil wird automatisch aktiv. |
| `PUT /api/v1/profiles/{id}` | Felder partiell aktualisieren (nur gesetzte Schlüssel). |
| `POST /api/v1/profiles/{id}/activate` | Profil aktiv setzen (dieses Gerät folgt ihm). |
| `POST /api/v1/profiles/activate` mit `{"active": null}` | Kein Profil aktiv — Einstellungen gelten nur noch gerätelokal. |
| `DELETE /api/v1/profiles/{id}` | Profil löschen; war es aktiv, ist danach keins aktiv. |

Grenzen wie die GUI-Slider (gleiche Prüfung serverseitig): `liters` 10–100,
`consumption` 4–15, `time_value_eur_h` 0–30, `speed_kmh` 25–80,
`tank_capacity_l` 20–120, `fuel` ∈ {e10, e5, diesel}, `detour_mode` ∈
{onroute, dedicated}. Höchstens **8** Profile.

| Antwort | Bedeutung |
|---|---|
| `200` | Erfolg (angelegtes/aktualisiertes Profil bzw. `{"active": …}` / `{"deleted": …}`) |
| `400` | `invalid_profile_name`, `invalid_fuel`, `invalid_liters`, `invalid_consumption`, `invalid_time_value_eur_h`, `invalid_speed_kmh`, `invalid_tank_capacity_l`, `invalid_mode`, `invalid_query`, `invalid_json` |
| `404 {"error_code": "profile_not_found"}` | Profil-ID unbekannt |
| `409 {"error_code": "profile_limit"}` | mehr als 8 Profile |
| `429` / `503` | Schreib-Budget (B5) bzw. Store nicht lesbar/schreibbar (`profile_write_failed`, `profiles_read_failed`) |

Alle schreibenden Profil-Endpunkte teilen sich das B5-Schreib-Budget der
Ledger-Endpunkte. Der Store trägt eine `schema_version` (Startwert 1) — ein
Sprung braucht eine Migrationsfunktion, kein stiller Reset (B2-Muster).

## Stats Summary (B4: Markt und Advice)

> Aktueller Payload-Stand: Markt-Backtest, Live-Advice und Güte-Kacheln.
> Der frühere dritte Wallet-Block ist entfernt. Die historische Detailbeschreibung
> unten kennzeichnet frühere Feldverträge und ist nicht Teil des aktuellen Schemas.

`GET /api/v1/stats/summary?city=Frankfurt&fuel=e10` (auch als `/v1/stats/summary` erreichbar)

Liefert die 3 strikt getrennten Schichten gemäß Konzept §5.5:
1. **Schicht A (Markt-Labor Backtest)**: 7 Tage Out-of-Sample Evaluation (`daysEval` aus der Engine-Publikation, `daysTrain` dito) mit echten Anker-Entscheidungszeilen je Stationstag (`evalRows`: μ/s/best/predHour + Erwartungskurve, Anker = letzter Preis ≤ Tages-Anker, Wahrheit = realisierte offene Preise). Der Tages-Anker ist `TANKAPP_DECISION_HOUR` (Default 12, `decisionHour` im Report; Engine-CLI: `--decision-hour`) — 12:00, weil Anhebungen nur mittags stattfinden und der hypothetische Entscheid erst dann weiß, ob es heute teurer wurde. Server-Scores spiegeln exakt die Frontend-Formeln (`rowOutcome`/`scoreRows`, Default ε = 1,0 ct, 40 L). `p` ist null, solange die Engine kein P-Modell hat; `calibration`/`models`/`p8Series`/`scan` sind ehrlich leer.
2. **Schicht B (Live-Advice Ledger)**: Gesettelte Live-Snapshots mit Trefferquoten für Warten/Jetzt/Woanders, Brier-Score (30d, nur über Snapshots mit gespeicherter P-Schätzung) und Kalibrierungs-Bins. `void`-Settlements zählen weder zu n noch zu Brier (`n_void`, `n_brier` werden ausgewiesen); noch laufende Empfehlungen zählen erst nach der Abrechnung (`n_pending`, `snapshots_total`, `n_void_all`). Seit O5 (0.45.0) trägt jede Zeile ihre P-Quelle (`p_source`: `verteilung`|`basisrate`|`keine`): `brier_by_source`/`brier_all_by_source` weisen den Score je Quelle getrennt aus, `p_source_counts`/`p_source_counts_all` zählen die Zeilen. Seit B2 zeichnen neue Snapshots zusätzlich ihren technischen Forecast-Zustand beim Emit auf (`forecast_calibration_state`: `raw`|`pit_24h`|`unknown`); `brier_by_calibration`/`brier_all_by_calibration` machen den Brier vor/nach der PIT-Kurve vergleichbar. Altbestand bleibt ehrlich `unknown` und wird nicht rückwirkend einer A/B-Seite zugeschlagen. Das M7-Gate ist ein **Zähl-Gate** (§0.4) über die Verteilungs-P allein: `calibrated` gilt ab `min_recommendations` (= 100, `app.feedback.M7_MIN_RECOMMENDATIONS`) abgeschlossenen Empfehlungen mit Verteilungs-P (`gate_n`), wenn die Obergrenze des Block-Bootstrap-Brier-Intervalls (`gate_brier_ci`, Tagesblöcke, 95 %) unter beiden naiven Referenzen auf derselben Grundgesamtheit liegt — `gate_ref_base` (konstante Basisrate) und `gate_ref_climate` (Leave-one-out-Klimatologie je Stunde/Wochentag) — **und** das unabhängige Tagesblock-Intervall `gate_reliability_slope_ci` die Referenz `gate_reliability_target = 1` enthält. Der Punktwert steht in `gate_reliability_slope`, der explizite zweite Gate-Ausgang in `gate_reliability_ok`; `brier_threshold` (= 0,25, `M7_BRIER_THRESHOLD`) ist seit O6 (0.45.0) nur noch das dokumentierte Münz-Niveau, kein Kriterium. Unter `min_day_blocks` (= 10) Tagesblöcken bleibt das Intervall `null` („nicht messbar“ statt „kalibriert“); die Antwort nennt Intervall, Fenstergröße (`block_days`, `n_day_blocks`, `bootstrap_samples` = 1000) und beide Referenzen. `gate_status` unterscheidet „steht aus (n < 100)“, „nicht messbar“ (keine Verteilungs-P oder zu wenige Tagesblöcke), „nicht erreicht“ (Obergrenze ≥ Referenz) und „kalibriert“. Die 90-Tage-Übergangsregel (Punkt 6) ist **kein** Bestandteil dieses Gates. Seit O38 (0.45.0) meldet Schicht B zusätzlich die Fensterbilanz: `episodes_used_7d`/`episodes_expired_7d` und `episodes_used_30d`/`episodes_expired_30d` (genutzte vs. verstrichene Fenster, nur Folgen mit echter Empfehlung, datiert nach `closed_at`) plus `episodes_open` (laufende Folgen, in keiner der beiden Seiten). Das Labor zeigt daraus „x von y Fenstern genutzt“ mit abgerechneten Empfehlungen gegen verstrichene Fenster — die Gegenprobe zur Trefferquote. **Seit 0.68.0 (A21-B5.1, #211)** rechnet das M7-Gate je **Vertragskohorte**: (Kraftstoff, Modellvertrag ohne Fit-ID — `model_contract` = `{kind}+day_pair=…+shared=…+bootstrap=…` (`default`|`regime_short`|`unknown`), Kalibrierungsmodus `raw`|`pit_24h`|`unknown`, Entscheidungsvertrag `decision_contract` = `decision-v{n}`, `regime_ref` = letzte bestätigte Regime-Kante oder `None`; exakter Vergleich). Erlaubtes Pooling: Stationen/Städte **innerhalb** der Kohorte; fremde Kohorten werden nie beigemischt (bei zu wenig passender Evidenz bleibt das Gate ehrlich gesperrt). `calibrated` = `statistical_verdict` **und** `gate_provenance_complete` (alle Vertragsfelder bekannt — unknown-Legacy öffnet keine Vertragsfreigabe, bleibt aber als `gate_cohorts`/`brier_all_*`/Allzeitbilanz sichtbar). Neue Top-Level-Felder: `gate_context`/`gate_context_key`/`gate_context_source` (`requested`|`current`|`legacy`), `gate_provenance_complete`, `gate_pooling_policy`, `gate_contract_version`, `gate_cohorts` (alle Kohorten mit je eigenem Gate-Block), `gate_rows_total`, `statistical_verdict`. Zwei neue `gate_status`-Zweige: „Kalibrierung steht aus … fremde Kohorten öffnen ihn nicht“ (leere Kohorte, fremde Evidenz vorhanden) und „Historisch kalibriert … — Herkunft unvollständig: öffnet keine Aktionsfreigabe“ (Statistik erfüllt, Provenance unvollständig). Deploy/Refit startet die Statistik-Zeit einer Kohorte neu (kein Fit-ID-Vergleich), ein Vertragswechsel nicht. `stats/summary` und `decide` nennen den verwendeten Kontext als `gate_context`/`gate_context_source`; `decide` ergänzt `regime_scenario_pending` (angekündigte, noch nicht bestätigte Regime-Termine — reiner Szenario-Hinweis). **Seit 0.83.0 (Phase 0, Ledger-Schema 8)** schlüsselt Schicht B den Void-Grund `no_advice` nach Ursache auf — über dieselbe Grundgesamtheit wie `void_reason_counts` (abgerechnete Snapshots, 30-Tage-Fenster nach `settled_at`): `no_advice_reason_counts` / `no_advice_reason_counts_all` mit den Codes `quality_gate`, `no_anchor`, `no_forecast`, `no_window`, `gray_zone`, `unknown`; die Summe `no_advice_n` / `no_advice_n_all` ist exakt `void_reason_counts.no_advice` bzw. `…_all.no_advice`. Dazu `release_block_counts`/`release_block_counts_all` (gebrochene Glieder der Freigabekette je Vorkommen, über abgerechnete Snapshots aller Aktionen; `release_blocked_n` Zeilen, `release_block_unknown_n` = Zeilen ohne Information: Altbestand oder Snapshot nicht mehr im Store). Grundlage sind die Snapshot-Felder `decline_code`, `blocking_reasons` und `profile_id`; Altbestand wird bei der Migration nur bei eindeutigem Textanker zugeordnet, sonst `unknown` ([ANALYSE](ANALYSE.md#gate-kohorte-abrechnung-und-void-gründe-ap4)). Seit 0.92.1 trennt `void_reason_counts` die Grauzone (`gray_zone`) von `no_advice`; sie zählt nicht in `n_void`. `gray_zone_shadow` (30 Tage) und `gray_zone_shadow_all` tragen ihre Schattenwertung: `n`, `unscored`, `mean_p` (vorhergesagt), `wait_paid_rate` (eingetroffen), `bias`, `brier`. Das Gate liest sie nicht.
3. **Schicht C (Wallet Ledger)**: Persönliche Füllungen, Befolgungsgrad und Netto-Ersparnis. `saved_verified_eur` (O17, 0.45.0) ist die zweite, ausdrücklich so benannte Spalte: die Ersparnis ohne Belege mit Prognosepreis (`n_prognosis_price`, Altbestand, kein gezahlter Preis). Das Profil ist seit O2/O3 als `wallet.wh_weekday` (7×24, Montag=0) veröffentlicht; `wallet.wh_hours` bleibt die Summierung für ältere Leser. Ab dem ersten nutzbaren Beleg wird es gegen den festen Acht-Beleg-Standardprior geschrumpft. `wh_clock_sources` zählt `beleg`/`server`/`abgeleitet`/`default`; `wh_measured_n` fasst die drei zeitlich bestimmbaren Quellen zusammen, und nur `wh_default_n` sind nicht rekonstruierbare Altzeilen mit markierter 12-Uhr-Projektion (O43). `settled_in_window` und `settled_grace` trennen den strikten Fenster-Treffer von Kulanz (O8).
4. **M7-Schwellen-Nachzug** (Konzept §5.5 Schicht B Schritt 4, §13 M7): `threshold_tuning` liefert `targets` (Trefferquote WARTEN 70 %, JETZT 85 %, WOANDERS 60 %), die `sample`-Größen je Aktion, `reasons` und den `thresholds`-Vorschlag; `thresholds` sind die **aktiven** Schwellen der Entscheidungstabelle. Nachgezogen wird erst ab `min_n` = 25 ausgespielten Empfehlungen je Aktion; wirksam wird der Vorschlag nur mit `TANKAPP_M7_AUTO_APPLY=1` (Default aus). Seit B2 darf der Nachzug ausschließlich die Euro-/Zeit-/Umweg-Schwellen ändern; `wait_p_high`, `wait_p_mid`, `elsewhere_p` und `now_p` bleiben unverändert, denn Wahrscheinlichkeitskalibrierung ist Aufgabe der PIT-/Ledger-Nachweise, nicht eines Reglers.
5. **Güte-Kacheln**: Nur `picp_95` ist echt (Median aus der Engine-Publikation). `top3_hit_rate`, `mase_sprungfrei` und `cusum_drift` sind null/`unknown` (Konzept §6, offen) — die Gesamt-MASE als „sprungfrei“ zu etikettieren wäre Etikettenschwindel.
6. **`live_phase` (bewertete Live-Tage der Übergangsregel)**: gezählt aus den publizierten Bootstrap-Policies (`runtime/engine/current.json` → `policies`), nicht aus dem Browserdatum: `good_complete_days` (schwächste Station/Kraftstoff), `best_complete_days`, `required_complete_days` (Engine-Schwelle `live_only_days`, Default 90), `days_missing`, `min_daily_coverage`, `stations`, `live_only_stations`, `as_of` (Datenstand des Modell-Laufs), `complete`. Ohne Veröffentlichung oder bei uneinheitlichen Schwellen ist das Feld `null` — die GUI zeigt dann „noch keine Live-Abdeckungsdaten“ statt eines erfundenen Countdowns (§0.4). Achtung: Die Tageszahl ist die Übergangsregel (Archiv → Polling), **nicht** das M7-Gate; dieses bleibt „≥ 100 Verteilungs-P-Empfehlungen, Brier-KI unter Basis/Klima und Steigungs-KI enthält 1“ (Punkt 2). Beide Freigaben haben deshalb in der GUI eigene Kacheln und eigene Nenner: `live_only_days` (Engine-Schwelle, `engine/cli.py --live-only-days`, Default 90) für die Datenhygiene, `min_recommendations` für M7 — bei ~1 Empfehlung/Tag wären 100 Settlements ~100 Tage, M7 soll aber nach ~4 Wochen Live-Betrieb schaltbar sein (Konzept §13). Das Stationsdetail `data_policy` je Prognose (`GET /api/v1/forecast`) bleibt unverändert.

**B4.4-Vertrag in Schicht A:** Score-Zeilen tragen die kompatiblen, aber
fachlich benannten Felder `strategy_saving_eur` (realisierter Nutzen der
Threshold-Policy), `realized_policy_delta_eur` (inklusive Verlustseite) und
`oracle_lower_bound_eur` (beobachtetes Minimum, nicht erreichbar durch die
Strategie). `potential_is_expectation` ist immer `false`,
`oracle_reachable` immer `false`; der Top-Level-`benefit_contract` nennt
Ranking, Potenzial, Strategie- und Oracle-Metrik gemeinsam. Kein Feld darf
als garantierte oder arithmetische Erwartungsersparnis beschriftet werden.


## Health

`GET /api/v1/health`

Antwort:

```json
{
  "app": "online",
  "generated_at": "2026-09-10T14:00:00+02:00",
  "version": "0.15.0",
  "commit": "35c737234d9d",
  "polling_error": null,
  "station_count": 20,
  "city_options": [
    {"value": "Frankfurt", "label": "Frankfurt"},
    {"value": "Gütersloh", "label": "Gütersloh"}
  ],
  "influx_configured": true,
  "archive_configured": true,
  "jobs_enabled": true,
  "alarms": [
    {"code": "collector_stale", "severity": "warn",
     "message": "Collector-Herzschlag ist veraltet (Preise können eingefroren sein)."}
  ],
  "notify": {"configured": true, "mode": "public",
             "open_errors": ["collector_no_heartbeat"],
             "last_ok_at": "2026-09-11T08:05:00+00:00",
             "last_sent_at": "2026-09-11T08:00:00+00:00",
             "recap_last_week": "2026-W37",
             "recap_last_sent_at": "2026-09-14T07:05:00+00:00"},
  "archive": {"archive_since": "2025-09-09", "last_complete_until": "2026-09-09", "missing_files": 0, "status": "complete"},
  "jobs": {
    "archive": {"state": "success", "last_success_at": "...", "next_run_at": "..."},
    "models": {"state": "success", "last_success_at": "...", "next_run_at": "...", "data_watermark": "1757584800", "triggers": 12, "last_trigger_skip": "debounced"},
    "selection": {"state": "success", ...}
  },
  "models": {"published_at": "...", "count": 20, "calibrated": false, "decision_ready": false,
             "contracts": {"productive": {"model_kind": "profile_ar2", "shared_draws": true, "day_pair": true},
                           "contracts": {"profile_ar2": {"status": "productive", "decision_release": true},
                                         "harmonic_ar2": {"status": "research", "decision_release": false},
                                         "ensemble": {"status": "holdout", "decision_release": false}}},
             "data_quality": {"stations_total": 20, "stations_voll": 17, "stations_lueckig": 1, "stations_duenn": 1, "stations_unbekannt": 1, "weak_share": 0.15},
             "regime_monitor": {"status": "ok", "stations_affected": 0}},
  "decision_availability": {"count": 500, "ready_count": 0, "ready_share": 0.0, "m7_blocked_share": 0.86, "technical_blocked_share": 0.14,
                            "by_reason": {"m7_pending": 430}},
  "publication": {"bytes": 13500000, "index_bytes": 4200, "file_count": 20,
                  "largest_file_bytes": 720000,
                  "budget_bytes": 6000000, "max_bytes": 10000000,
                  "over_budget": false, "readable": true,
                  "error_code": null, "reason": null,
                  "parse_ms": 18.4, "parsed_at": "2026-09-18T12:04:11+00:00"},
  "performance": {"window": 200, "count": 200, "p95_ms": 6.1, "max_ms": 240.8,
                  "budget_ms": 300.0, "slowest_route": "/api/v1/stats/summary",
                  "slowest_p95_ms": 41.3,
                  "by_route": {"/api/v1/health": {"count": 61, "p95_ms": 3.2}},
                  "store_lock": {"acquired": 7, "wait_ms": 12.5}},
  "price_implausible": {"count_24h": 0, "last_at": null},
  "backup": {"configured": true, "count": 14, "monthly_count": 6,
             "newest_at": "2026-09-17T01:30:04+00:00", "age_hours": 10.5,
             "stale_hours": 36.0, "stale": false, "reason": null,
             "verified": true, "verified_count": 13, "unverified_count": 1,
             "verified_newest_at": "2026-09-17T01:30:04+00:00"},
  "selection": {"published_at": "...", "count": 20},
  "khpv": {"mode": "off", "active": false, "legal_status": "announced",
           "valid_from": "2027-01-01T00:00", "valid_until": "2027-03-31T23:59",
           "effective_until": "2027-03-31T23:59", "cap_known": false,
           "last_cap_update": null, "fuels_with_cap": [], "next_change_at": null,
           "cap_exceeded": null, "status": "ok", "caps": {"e5": {"cap_known": false}}},
  "model_history": {"ok": true, "generation": "001797027600000-7debdcd7",
                    "last_attempt_at": "2026-09-18T10:00:03+00:00",
                    "last_ok_at": "2026-09-18T10:00:03+00:00",
                    "error_code": null},
  "history_write_failed": false,
  "collector": {
    "available": true,
    "source": "nas",
    "last_poll_at": "2026-09-10T14:12:03+02:00",
    "age_minutes": 2.5,
    "fresh": true,
    "tmpfs_used_bytes": 1234567,
    "tmpfs_total_bytes": 33554432,
    "oldest_age_days": 6.2,
    "influx": {"available": false, "error_code": "influx_not_queried"}
  }
}
```

**Version und Build-Hash** (B9): `version` kommt aus `app/version.py`
(`VERSION`, je Release angehoben), `commit` ist der Kurzhash des Checkouts bzw.
`TANKAPP_BUILD_COMMIT`. Im Docker-Image ist `commit` `null`, solange niemand
`TANKAPP_BUILD_COMMIT` setzt — das Image enthält weder `.git` noch `git`;
`ops/nas/app/compose.yml` reicht die Variable als Build-Argument durch, der
CI-Job `nas-image` setzt `$GITHUB_SHA`. Beide Werte stehen im GUI-Footer; sie beantworten bei drei
Oberflächen (NAS, RP2-Proxy/Fallback, Pi) die Frage „was läuft hier?“.

**`city_options`** (0.91.1): wählbare Städte des Polling-Sets als
`[{"value": …, "label": …}]`, alphabetisch sortiert und ohne Dubletten. Die
Quelle sind die Metadaten aus `polling.json` (`label`, sonst der Set-Key), nicht
die Preiszeilen einer Anfrage — die Werte sind deshalb unabhängig vom
Stadtfilter und nennen immer **alle** Städte des Sets, auch wenn gerade
`?city=` gesetzt ist. Der RP2-Fallback liefert dasselbe Feld, dort mit dem
Set-Key als `value` (`FRA`, `GT`). Fehlt oder bricht `polling.json`, ist die
Liste leer (`[]`) und `polling_error` nennt den Grund. `stations()` liefert
dieselben Labels als `cities`; die GUI (`web/src/components/layout/TopBar.tsx`)
liest `city_options` zuerst, dann `cities`, dann die Zeilen.

**`model_history` / `history_write_failed`** (A, 0.90.0): Schreibzustand der
Modellstand-Historie (`data/runtime/model-history.sqlite3`). Die Historie ist
Beobachtung, keine Publikationsbedingung — ein Fehler lässt `current.json`
unberührt und den Lauf grün, steht aber hier sichtbar statt nur im Job-Log.
Fehlt die Zustandsdatei (noch kein Versuch): `model_history = {"ok": null}`
und `history_write_failed: false`. `history_write_failed` ist genau dann
`true`, wenn `ok == false`; `last_ok_at` überlebt Fehler und nennt den
zuletzt erfolgreichen Schreibversuch.

**`publication`** (O22, 0.44.0; aufgeteilt seit 0.49.0): Größe und Lesbarkeit
der Veröffentlichung der Prognosen (`data/runtime/engine/`) — die Stations-
Dateien bleiben bei reinem `stat`, damit das Healthcheck-Budget bleibt. Seit
0.49.0 ist die Veröffentlichung aufgeteilt: `current.json` ist ein kleiner
Index mit Zeigern, jede Stations-Prognose liegt unter `forecasts/` (O22
Maßnahme d); die Klippe gilt der **einzelnen** Datei. `bytes` (Summe aller
Dateien, `null` wenn kein Index), `budget_bytes` (= 6 MB,
`app.data.PUBLICATION_BUDGET_BYTES`), `max_bytes` (= 15 MB,
`READ_JSON_MAX_BYTES` — darüber liest `read_json` eine Datei nicht),
`over_budget` (seit der Aufteilung: die größte Datei über dem Budget),
`readable`, `error_code` (`publication_unreadable` oder `null`) und `reason`
(`missing` · `too_large` · `invalid` · `incomplete` — Letzteres heißt: eine
Stations-Datei fehlt, die übrigen Prognosen bleiben verfügbar). Bei
aufgeteilter Veröffentlichung zusätzlich `index_bytes`, `file_count` und
`largest_file_bytes`. Ein **fehlender** Index ist kein Fehler: Vor dem ersten
Modell-Lauf gibt es keine Veröffentlichung (`reason: "missing"`,
`error_code: null`). Der Modell-Lauf nennt dieselben Zahlen im Job-Log
(`models: Veröffentlichung 13,5 MB gesamt: 20 Stations-Dateien plus Index,
größte Datei 0,7 MB …`). Seit 0.52.0 (O37) zusätzlich `parse_ms` und
`parsed_at`: Dauer und Zeitpunkt des letzten Pars **dieses** Datenstands — das
Lese-Memo (O23) macht den Parse selten, und wenn er teuer wird (wachsende
Veröffentlichung, O22), steht es hier. `null` heißt „für den aktuellen Stand hat
noch niemand geparst", nie „0 ms".

**`performance`** (O37, seit 0.52.0; erweitert in 0.65.0): Selbstmessung des
Servers — was `X-Process-Time` je Antwort sagt, als Zusammenfassung über die
letzten **200** Antworten (`app/metrics.py`): `count`, `p95_ms`, `max_ms`,
`budget_ms` (= 300 ms, das Budget aus
[QUALITAET.md](../entwicklung/QUALITAET.md#selbstmessung-des-servers-seit-0520)), dazu
`slowest_route`/`slowest_p95_ms` und je Route mit mindestens fünf Antworten ein
eigener Wert in `by_route`. `store_lock` zählt Akquisen und Wartezeit der
Feedback-Store-Sperre (O26): Steigt `acquired`, obwohl niemand Belege bucht,
nimmt ein Lesepfad wieder die Sperre. Seit 0.65.0 (A21-B2.1) zusätzlich:
`by_status` (2xx/304/4xx/5xx im Fenster, ohne Doppelzählung),
`send_p95_ms`/`send_max_ms` (Socket-Schreibvorgang nach dem Antwortkopf),
`keep_alive_timeouts` (Verbindungen ohne Anfrage — gezählt, keiner Route
zugeschrieben), `requests` (Zähler über die Prozesslebenszeit) und `spans`
(die erlaubten `Server-Timing`-Namen). Kein Monitoring, kein Alarm — die
Frage, die der Block beantwortet, ist „warum hängt das gerade?", auf dem Gerät,
auf dem es hängt.

**`models.contracts` / `models.data_quality` / `models.regime_monitor` /
`decision_availability`** (A70, seit 0.70.0): Der Prüfbericht stuft
`decision_ready=false` als Produkt-Blocker ein — diese Felder machen die
Sperre messbar. `contracts` spiegelt die normative Vertragsmatrix
(`app/model_contracts.py`): den Produktivvertrag und je Pfad Status und
`decision_release`. `data_quality` zählt die Veröffentlichung nach
`voll`/`lueckig`/`duenn`/`unbekannt` und nennt `weak_share` (lückig+dünn+
unbekannt durch alle). Ein fehlendes oder ungültiges `n_days` gilt als
`unbekannt` — seit 0.89.0 **nicht** mehr als `voll`, denn eine nicht gemessene
Trainingsbasis ist keine volle Stütze.
`regime_monitor` meldet `ok`/`warn`/`blocked` mit der Zahl betroffener
Stationen (12-Uhr-Regel). `decision_availability` zählt über die letzten
**500** `/v1/decide`-Antworten: `ready_share` sowie die Trennung
`m7_blocked_share` (M7-Sperre) vs. `technical_blocked_share` (Technik)
und `by_reason` (Sperrhäufigkeiten). Leeres Fenster: Anteile `null`,
keine erfundene Null.

**`alarms[]`** (B4): Aggregation der vorhandenen Prüfungen, **ohne** neue Netz-
oder InfluxDB-Zugriffe (das 3–5-s-Budget des Docker-Healthchecks bleibt). Jeder
Eintrag: `code`, `severity` (`error` | `warn`), `message` (deutscher Klartext),
bei Job-Alarmen zusätzlich `job`. Die GUI zeigt rot bei `error`, gelb bei `warn`,
grün ohne Alarm.

| `code` | Schwere | Auslöser |
|---|---|---|
| `polling_missing` / `polling_invalid` | error | gemeinsames Polling-Set fehlt bzw. ist ungültig |
| `collector_no_heartbeat` | error | noch kein Herzschlag des Pi auf dem NAS |
| `collector_stale` | warn | Herzschlag älter als 15 min |
| `job_failed` (+ `job`) | error | Job `archive`, `models`, `selection` oder `settlement` fehlgeschlagen |
| `job_partial` (+ `job`) | warn | Lauf unvollständig (mindestens eine Station ohne neues Modell); nächster Versuch im regulären Intervall, nicht stündlich |
| `job_aborted` (+ `job`) | warn | Lauf hart beendet (z. B. Container-Neustart); letzte Ergebnisse bleiben erhalten |
| `store_too_large` | error | Feedback-Store über `FEEDBACK_MAX_BYTES` — Belege werden abgelehnt |
| `store_growing` | warn | Feedback-Store über 80 % der Grenze |
| `publication_unreadable` | error | Eine Datei der Prognose-Veröffentlichung über `READ_JSON_MAX_BYTES` (`reason: "too_large"`), nicht parsebar (`reason: "invalid"`) oder eine Stations-Datei fehlt (`reason: "incomplete"`, die übrigen Prognosen bleiben verfügbar) — seit 0.49.0 gilt die Klippe der einzelnen Datei (O22) |
| `publication_large` | warn | Eine Datei der Veröffentlichung über `PUBLICATION_BUDGET_BYTES` (6 MB), aber noch lesbar — seit der Aufteilung (0.49.0) praktisch unerreichbar, eine Stations-Datei ist ~0,7 MB (O22) |
| `backup_stale` | warn | letztes **verifiziertes** Laufzeit-Backup älter als `BACKUP_STALE_HOURS` (36 h), Backup-Ziel leer oder nicht erreichbar (O33, A21-B3.2) |
| `backup_unverified` | error | jüngster Tagesstand ohne gültiges Erfolgsmanifest — leer, abgebrochen, gekürzt, umbenannt oder vor 0.66.0 erzeugt; frisches Alter allein ist kein Herzschlag (A21-B3.2) |

Reihenfolge und Aktionen: [BETRIEB.md](../betrieb/BETRIEB.md#system-alarme-lesen).

**`notify`** (B4): Sichtbarkeit der ntfy-Zustellung, die `severity: "error"`
an `TANKAPP_NTFY_URL` schickt — `configured` (Variable gesetzt?),
`mode` (Push-Modus `public`|`lan`, O42: bestimmt die Datentiefe der
Fenster-Meldungen, Default `public`), `open_errors` (welche Codes sind als
gemeldet gespeichert), `last_ok_at` (Stempel der letzten „wieder
betriebsbereit“-Meldung, `null` wenn nie), `last_sent_at` (jüngste tatsächlich
zugestellte Fehlermeldung). Seit 0.50.0 dazu `recap_last_week` und
`recap_last_sent_at` (O31): welche ISO-Woche der Wochen-Rückblick zuletzt
zusammengefasst hat und wann — `null`, solange noch keiner rausging.
Der Block liest nur die Zustandsdateien `data/runtime/notify/state.json` und
`notify/recap.json`, kein Netz. Einrichten und Verhalten:
[BETRIEB.md](../betrieb/BETRIEB.md#alarm-zustellung-über-ntfy-b4).

**`price_implausible`** (O35, seit 0.46.0): Zähler der Live-Preise außerhalb
0,40–5,00 €/L in den letzten 24 Stunden — `count_24h` und `last_at`
(jüngste Beobachtung, `null` ohne Vorfall). Solche Werte werden nicht als
`price` veröffentlicht, sondern als `implausible_price` gekennzeichnet
(siehe Stationen); ab dem ersten Wert schlägt Alarm `price_implausible`
(warn) an. Der Zähler liest nur `data/runtime/quality/implausible_prices.json`
(je Beobachtung einmal, Dedupe über Station + Zeitstempel).

**`backup`** (O33, seit 0.47.0): Alter der Laufzeit-Backups, die
`ops/nas/backup.sh` schreibt — nur `stat` über das Zielverzeichnis, kein Netz.
`configured` ist `false`, wenn `TANKAPP_BACKUP_DIR` nicht gesetzt **oder** das
Verzeichnis nicht erreichbar ist; `count` zählt die Tagesstände
(`tankapp-runtime-<JJJJ-MM-TT>.tar.gz`), `monthly_count` die Monatsstände
(`tankapp-runtime-monthly-<JJJJ-MM>.tar.gz`), `newest_at`/`age_hours` das Alter
des jüngsten **Tagesstands** — Monatsstände zählen bewusst nicht als
Herzschlag, sonst deckte ein bis zu 31 Tage alter Monatsstand einen toten Cron
einen Monat lang zu. `stale` (und damit Alarm `backup_stale`, warn) gilt ab
`stale_hours` = 36, bei leerem Ziel (`reason: "no_backup"`) und bei nicht
erreichbarem Ziel (`reason: "directory_missing"`). Ohne konfiguriertes Ziel
gibt es **keinen** Alarm (`reason: "not_configured"`) — die App weiß nicht, ob
anderswo gesichert wird; unsichtbar ist der Zustand damit nicht.

Seit 0.66.0 (A21-B3.2) ist der Herzschlag an die **Verifiziertheit** gebunden:
`ops/nas/backup.sh` schreibt erst nach bestandener Inhaltsprüfung das
Erfolgsmanifest `<name>.manifest.json` neben jedes Tar, und die App vergleicht
Name, Größe und Bestätigungsfelder des Manifests mit dem jüngsten Tagesstand
(`verified`). Passt es nicht — leer, abgebrochen, gekürzt, umbenannt oder aus
Zeiten vor 0.66.0 — gilt `reason: "unverified"` und damit Alarm
`backup_unverified` (error, schärfer als `backup_stale`, denn der Betrieb
glaubt sonst an eine Sicherung, die niemand geprüft hat). `verified_count` /
`unverified_count` zählen die Tagesstände nach Manifestzustand,
`verified_newest_at` nennt den jüngsten geprüften Stand (Kontext für die
Fehlermeldung). Die App liest dafür nur das kleine JSON neben dem Tar — sie
öffnet und prüft bewusst **keine** Tar-Inhalte im Requestpfad.
Einrichten, Aufbewahrung und Restore:
[BETRIEB.md](../betrieb/BETRIEB.md#nas-laufzeitdaten-runtime-backup).

**`archive_corrupted`-Alarm** (A21-B3.1, seit 0.66.0): Der Alarm folgt der
ersten Diagnose eines Ledger-Lesevorgangs (z. B. der nächste
`/overview`-Poll): Sie legt den Quarantäne-Report an, und `/health`
vergleicht nur dann — billig, im Healthcheck-Budget — den aktuellen
Archivbestand (SHA-256) mit dem gemerkten Defekt. Gleiche Bytes heißt
weiterhin defekt, andere Bytes (z. B. nach einem Restore aus der
Laufzeit-Sicherung) hebt den Alarm auf. Ein fehlendes Archiv ist der
Erststart-Zustand und kein Alarm. Der Zustand der Endpunkte:
[feedback.py](../../app/feedback.py) (`ArchiveCorrupted`), Wiederherstellung:
[BETRIEB.md](../betrieb/BETRIEB.md#feedback-archiv-und-ledger-integrität-a21-b31).

**Job-Fortschritt** (B5): Läuft ein Job (`state: "running"`), liefert
`progress` Phase, Schritt `x/y`, aktuelles Label, Prozent, Laufzeit und
Restschätzung — der System-Tab zeigt daraus Balken und Text. Nach dem Lauf
(oder ohne Lebenszeichen seit 6 h) ist `progress` wieder `null`, damit die
GUI kein „Läuft …“ konserviert.

```json
{"state": "running", "phase": "fit", "phase_label": "Modelle fitten + Backtest",
 "step": 7, "total": 22, "label": "Frankfurt – Aral Hauptstr.", "pct": 31.8,
 "elapsed_s": 421.5, "eta_s": 902.0, "updated_at": "2026-09-10T15:02:11+00:00"}
```

Job-Felder: `data_watermark` = Datenstand (Epochensekunden) des letzten erfolgreichen Webhook-Triggerlaufs, `null` solange kein Webhook eingetroffen ist (Issue 50, Idempotenz-Anker); `triggers` / `last_trigger_skip` = Webhook-Trigger-Statistik des laufenden App-Prozesses (nur `models`/`selection`, siehe [Jobs Trigger](#jobs-trigger-post-issue-50)).

Collector frisch = Herzschlag ≤15 Min. **Wichtig:** `/health` evaluiert den Collector nur aus lokalen Quellen (NAS-Heartbeat-File, lokales tmpfs) und fragt InfluxDB **nicht** ab — der Docker-Healthcheck (3–5 s Budget) darf nicht an InfluxDB-Antwortzeiten scheitern. Volle Details (inkl. Influx-Felder wie `poll_count`) liefert `GET /api/v1/collector/status`, den der GUI-System-Tab nutzt.

## Stations

`GET /api/v1/stations?fuel=e10&city=Frankfurt`

- `fuel`: e10|e5|diesel
- `city`: optional Filter

Antwort sortiert nach Preis (frisch zuerst):

```json
{
  "generated_at": "...",
  "cities": ["Frankfurt", "Gütersloh"],
  "fuel": "e10",
  "city": "Frankfurt",
  "stations": [
    {
      "station_id": "uuid",
      "city": "Frankfurt",
      "name": "Aral ...",
      "brand": "ARAL",
      "lat": 50.1, "lon": 8.6,
      "dist_km": 1.2, "dist_mode": "road|air",
      "maps_url": "https://www.google.com/maps/dir/?api=1&destination=...",
      "status": "open|closed|no prices|unknown",
      "observed_at": "...",
      "age_minutes": 5.2,
      "fresh": true,
      "last_price": 1.729,
      "price": 1.729,
      "implausible_price": null
    }
  ],
  "anchors": {
    "Frankfurt": {"lat": 50.11, "lon": 8.68}
  },
  "fresh_prices": 8,
  "decision_ready": false,
  "calibrated": false
}
```

`price` nur wenn fresh (≤30 Min) und open, sonst null. `last_price` immer letzte Meldung.

**Eine Form, zwei Antwortflächen (O44, seit 0.49.1):** Dieselbe Stations-Form
antwortet auf dem Pi auch der RP2-Fallback (`<RP2-IP>:8000`,
[rp2/fallback_gui.py](../../rp2/fallback_gui.py)) — aus seinem Live-Puffer, mit
`cities` (deduplizierte Ortslabel seiner Zeilen), je Zeile `observed_at` als
Alias auf `fetched_at` und ausdrücklich `calibrated`/`decision_ready: false`
(Quantile statt M7-Posterior). Die React-App liest `cities` für die Ortswahl
(`TopBar.tsx` als Rückfall hinter `health.city_options`, `SystemPage.tsx`,
`LabPage.tsx`); die frühere Erkennung „Antwort kommt vom
Pi-Fallback“ (`usableStations`, `nas_status`) hat keinen Leser mehr in
`web/src`. Der Fallback beantwortet nur seine sieben Pfade — alles
andere ist `404`; im Fallback-Modus (gebaute GUI per `TEMPLATE_DIR`) steht das
in der Browser-Konsole:
[RP2.md](../betrieb/RP2.md#fallback-api-und-umschaltzeiten), [BETRIEB.md](../betrieb/BETRIEB.md).

**Plausibilität (O35, seit 0.46.0):** Ein gemeldeter Wert außerhalb
0,40–5,00 €/L (oder nicht endlich) ist eine Beobachtung, aber kein Preis —
`price` und `last_price` bleiben null, der rohe Wert steht in
`implausible_price` (sonst null). Die Station bleibt sichtbar und sortiert
sich hinter alle Stationen mit Preis; der Vorfall wird in
`/api/v1/health` → `price_implausible` gezählt und ab dem ersten Wert als
gleichnamiger Alarm (warn) gemeldet. Dieselben Grenzen gelten im
Belegpfad (`MIN_PRICE_PAID`/`MAX_PRICE_PAID`) und im Trainingspfad
(`engine/data.py`).

`anchors` (0.22.0): der Anker (Heimat-Startpunkt) je Stadt aus dem Polling-Set
(`anchor` bzw. `lat`/`lon` auf Set-Ebene). Bei `city`-Filter ist nur die
abgefragte Stadt enthalten, ohne Filter alle. Die Kartenansicht zeichnet ihn
als Startpunkt (Radar-Zentrum, Ursprung der `dist_km`-Angaben); die
Stations-Records selbst tragen die Koordinate weiterhin nicht. Ohne
konfigurierten oder bei ungültigem Anker entfällt der Eintrag.

## Series

`GET /api/v1/series?city=Frankfurt&station_id=uuid&fuel=e10&hours=24`

- `hours`: 1–168

Antwort:

```json
{"points": [{"timestamp": "...", "status": "open", "price": 1.729}, ...], "n_points": 118, "range_from": "2026-09-11T06:00:00+00:00", "range_to": "2026-09-12T06:00:00+00:00", "error_code": null, "station_id": "uuid", "city": "Frankfurt", "skipped_points": {"foreign_station": 0, "out_of_window": 0, "unreadable": 0}}
```

Geschlossen/fehlend trennt Linie, offener Preis bleibt als Stufe stehen.

- `station_id`/`city` (P0, IST-Preise in Charts): die **tatsächlich gelieferte**
  Identität. Ohne `station_id` löst `series` die fehlende Auswahl still auf die
  erste Station des Sets auf — richtig für einen Client ohne Auswahl, falsch für
  ein Chart, das die Kurve unter dem Namen einer anderen Station zeichnet. Die
  Oberfläche bindet Ist-Verlauf und Prognose an diese Felder; fehlen sie (ältere
  Zwischenstände), gilt die angefragte Identität. Im Overview-Pfad vererbt
  `band` dieselben Felder.
- `skipped_points` (P0): warum einzelne Influx-Zeilen nicht in der Kurve stehen —
  `foreign_station` (andere Station als die angefragte), `out_of_window`
  (Zeitstempel außerhalb des `hours`-Fensters, z. B. Uhrenversatz) und
  `unreadable` (Zeile ohne parsebaren Zeitstempel/Preis). Verworfen wird **nur
  die betroffene Zeile**; vorher kippte eine einzige solche Zeile den ganzen
  Read in `influx_read_failed`, und der Chart verlor den Ist-Preis, obwohl
  dutzende gültige Messungen vorlagen. Bleibt nach dem Filtern **keine**
  verwendbare Zeile, ist das weiterhin `error_code: "influx_read_failed"` — ein
  Lesefehler, kein leerer Bestand.
- Der Antwortvertrag bleibt sonst unverändert; `null`-Preise bleiben `null`
  (Messlücke), werden nie durch den letzten Preis ersetzt.

- `range_from`/`range_to`/`n_points` (0.18.0, C11): tatsächliche Reichweite der
  gelieferten Preise und ihre Anzahl, oder `null` bei leerem Bestand. Gezählt
  werden nur Punkte **mit** Preis — geschlossene Meldungen sind Beobachtungen,
  kein Preis-Bestand. Das angefragte Fenster (`hours`) ist in der Anlaufphase
  größer als der Bestand; die GUI nennt darum die echte Reichweite, statt die
  Achse als volle Abdeckung erscheinen zu lassen.
- **Ablage an der Datenabhängigkeit (A21-B2.3, seit 0.65.0).** Das Ergebnis
  hängt an Station, Stadt, Kraftstoff, `hours` und dem **Preisstand**
  (Collector-Heartbeat, local Heartbeat, Polling-Set, 60-s-Uhrfenster) —
  nicht an Litern, Zeitwert, Tankstand oder Belegen. Eine Literänderung im
  GUI kostet deshalb keine neue Influx-Query. Neuer Poll oder neues
  Uhrfenster lesen neu; ein Fehler wird höchstens 5 s ausgeliefert (danach
  versucht es der nächste Abruf erneut), parallele identische Abrufe erzeugen
  **eine** Query (Singleflight), die Ablage ist begrenzt und verdrängt den
  ältesten Stand gezielt. Der Tagesstreifen in
  [Übersicht](#overview-b7-alltags-aggregat) nutzt dieselbe Ablage; die
  Antwort bleibt ansonsten unverändert (`points`, `n_points`, `range_from`,
  `range_to`, `error_code`, mit `band` nur im Overview-Pfad).

## Forecast

`GET /api/v1/forecast?city=Frankfurt&station_id=uuid&fuel=e10`

Liefert letzten publizierten Ausblick:

```json
{
  "station_id": "uuid",
  "city": "Frankfurt",
  "fuel": "e10",
  "origin": "2026-09-10T00:00:00Z",
  "points": [{"timestamp": "...", "q025": 1.6, "q10": 1.65, "q50": 1.7, "q90": 1.75, "q975": 1.8, "support_days": 7, "supported": true}, ...],
  "points_3d": [...],
  "points_7d": [...],
  "metrics": {"points": 1234, "mae_ct": 1.2, "mase": 0.85, "picp95_pct": 94.5},
  "range_from": "2026-07-30T00:00:00+00:00",
  "range_to": "2026-09-09T23:55:00+00:00",
  "n_points": 11712,
  "n_days": 41,
  "stale": false,
  "calibrated": false,
  "decision_ready": false
}
```

- `points`, `points_3d` und `points_7d` enthalten `timestamp`, die fünf auf
  **0,1 ct/L** gerundeten Quantile `q025`/`q10`/`q50`/`q90`/`q975` sowie seit
  O10 `support_days` und `supported`. `support_days` ist die Zahl der nutzbaren
  Tage für den lokalen Wochentag/Stunden-Slot; die GUI markiert gestützte Slots
  mit höchstens sieben Tagen hohl im Band. Bei `supported: false` sind Quantile
  `null`, keine scheinpräzise Bandkante. Alte Publikationen dürfen die beiden
  Support-Felder fehlen lassen.
- `range_from`/`range_to`/`n_points`/`n_days` (0.18.0, C11): Datenreichweite des
  **Fits** — Trainingsfenster, letzte verwendete Beobachtung, Zahl der offenen
  5-Minuten-Preise und nutzbaren Tage. Die Werte stammen unverändert aus dem
  Modell (`training_start`, `last_observation`, `training_points`,
  `training_days`); bisher standen sie nur im Modell-Artefakt. Ältere
  Publikationen ohne die Felder liefern `null` — die GUI zeigt dann keine Zeile.

`stale` wenn Alter >24h. Bänder projiziert auf 12-Uhr-Regel (Erhöhungen nur 12:00).

### Forecast-Messfelder (B0, seit 0.56.0)

Batch B0 des UX/Mathe-Befunds
hängt jeder Prognose Messfelder an — **Diagnose, keine Nutzerzahl:**
`points`/Quantile sind bitgleich zu 0.55.2 (Invarianz-Test
`tests/test_b0_invariance.py`). Sie stehen in `runtime/engine/forecasts/*.json`,
in `GET /api/v1/forecast` und (ohne `points_3d`/`points_7d`) in
`GET /api/v1/last_forecasts`. Ältere Publikationen lassen sie fehlen; Leser
behandeln fehlende Felder wie `null`. **Die Labor-Karten „Modell &
Parameter“ lesen einen Teil davon (Befund N1, 23.09.2026, Runde 2)** —
vorher standen die Felder nur im Modell-Artefakt und die Karten blieben
leer. Definitionen:
[ENGINE.md](ENGINE.md#messgrundlagen-b0-seit-0560).

| Feld | Quelle | Inhalt |
|---|---|---|
| `beta` | Fit | Beta-Vektor des Strukturmodells (13 Koeffizienten, Huber-IRLS): Tagesform/Wochentage + Sprung-Hazard. Karte 1 des Parameterschranks zeigt die ersten 48 (bzw. alle 13). |
| `ar_phi` | Fit | AR(2)-Koeffizienten (φ₁, φ₂) der Residuenfollow-up-Karte (Karte 2). |
| `holiday_beta`, `holiday_source` | Fit | Gepoolter Feiertagseffekt (Schema 2) und seine Quelle. |
| `law_floor`, `law_floor_active`, `pre_law_points_excluded`, `law_rise_outside_noon` | Fit | Rechtslage im Fit: Bodenkante der 12-Uhr-Regel, ob sie griff, wie viele Beobachtungen davor liegen, unregelmäßige Anhebungen. |
| `bootstrap_samples` | Fit-Config | Ziehungszahl des Laufs — die Labor-Karte „Bootstrap“ zeigt sie statt einer festen 2000. |
| `shared_draws` | Lauf | Ziehungsmodus der veröffentlichten Prognose (Einstellung); neben `backtest_shared_draws` (was der Backtest maß). |
| `ar_shrink_events` | Fit | Zahl der ×0,9-Stauchungen des AR(2)-Stabilitätsnetzes in diesem Fit (0 = stabil). |
| `ar_state_reset` | Fit | `true`, wenn der AR-Zustand am Cutoff auf 0 gesetzt wurde (letzte Residuen nicht endlich). |
| `ar_detail` | Fit | Je Kern (`harmonic_ar2`, `profile_ar2`): `shrink_events`, `fallback` (`null` oder Grund), `triples`, `root_radius_raw`/`root_radius`, `state_reset`. |
| `pava_pool_stats` | Prognose | PAVA-Pools der 12-Uhr-Projektion je Segment (`segments[]`) und `totals` — wie stark die Projektion in diese Prognose eingegriffen hat. |
| `pit` | Backtest | PIT-Histogramme **dieser Station** je Horizont (`24h`/`72h`/`168h`), `all` und `break_free`: `n`, `histogram` (40 Klassen), `coverage[q]`, `interval_95`, `mean`. |
| `regime_breaks_in_window` | Backtest | Deklarierte Regime-Kanten: `declared`, `in_window`, `count`, `folds_spanning`, `points_spanning`, `metrics_break_free`, Politik `flagged_not_excluded`. |
| `ar_shrink` | Backtest | Stauchungen über alle Folds: `folds_shrunk`, `shrink_events_total`, `folds_state_reset`, `fallbacks`. |
| `backtest_model_kind`, `backtest_shared_draws` | Backtest | **Was der Backtest gemessen hat** (`harmonic_ar2`, unabhängige Ziehung — Stand vor 0.56.0). Das bestehende `model_kind` ist das **veröffentlichte** Modell; normativ trägt seit 0.70.0 nur `profile_ar2` die Entscheidungsfreigabe, `harmonic_ar2`/`ensemble` sind Forschungs- und Vergleichspfade ohne `decision_release` ([LUECKEN.md](../planung/LUECKEN.md#ausstehender-betriebsnachweis), Vertragsmatrix `app/model_contracts.py`). |
| `ensemble.weight_spread` | Fit | Streuung der Ensemble-Gewichte je 288-Slot-Block des Validierungsfensters (`std`, `range`, `blocks_favouring`); `ensemble.weights` unverändert. |
| `bootstrap_mode` | Fit | **A21-B5.1 (0.77.0):** wirksamer Bootstrap-Modus der veröffentlichten Pfade — `default` oder `regime_short` (Regime-Monitoralarm/gesperrte Station verkürzt die Halbwertszeit auf 7 Tage). Geht als `+bootstrap=…` in `model_contract`; zwei verschiedene Ziehverteilungen bilden zwei M7-Kohorten. Alt-Artefakte ohne Feld = `unknown` und öffnen keine Freigabe rückwirkend. |
| `calibration` / `calibrated` | B2-Modell | Validierte, **aktuell auf 24-h-Pfade angewandte** PIT-Hülle bzw. ihr boolescher Zustand. `calibrated` hier ist technische Pfadkalibrierung, nicht M7/`decision_ready`; weitere Horizonte bleiben roh, bis sie einen eigenen zeitlich validierten Kandidaten haben. Schema-2-/Alt-Publikationen bleiben `false`. |
| `calibration_candidate` | B2-Backtest | Kandidat für den **nächsten** Lauf, einschließlich Herkunft (`model_kind`, `shared_draws`) und `24h.validation`: rohe/kalibrierte Quantilabdeckung sowie PICP95-Holdout-Gate. Ein Status `accepted` ist noch keine Anwendung im selben Lauf. |

Der Backtest-Cache (`runtime/engine/backtest-cache/`) trägt Schema **4**;
Einträge aus 0.56.0 (Schema 3) werden einmal neu gerechnet, danach greift der
Cache wieder.

## Last Forecasts (RP2)

`GET /api/v1/last_forecasts`

Für RP2 Fallback-GUI Cache, nur 24h Horizonte (ohne 3d/7d):

```json
{"generated_at": "...", "count": 20, "forecasts": [{"station_id": "...", "city": "...", "fuel": "e10", "origin": "...", "points": [...]}, ...]}
```

Der RP2-Fallback berechnet seit RP2 v6.0 aus diesem Payload je Prognose
neben `valid_for_display` zusätzlich `validity` und `validity_reasons`
(Anzeigegründe, deterministisch angeordnet): `stale_forecast`,
`no_calibration`, `low_coverage`, `missing_points`. Das sind
Anzeige-Gründe, keine Entscheidungsfreigabe — `decision_ready` bleibt
`false`. Der Cache-Dienst (`rp2/cache_forecasts.py`) verwirft fehlerhafte
Einträge (fehlende `station_id`/`fuel`) bereits vor dem Schreiben und
begrenzt die Antwortgröße. Details:
[RP2.md](../betrieb/RP2.md#fallback-api-und-umschaltzeiten).

## Model History (A, seit 0.90.0)

Drei reine Leserouten auf `data/runtime/model-history.sqlite3`
(Append-only, WAL; siehe [Architektur](../architektur/ARCHITEKTUR.md)).
Die Historie ist **Provenienz** — welches Modell wann trainiert wurde und
welche Prognose wann veröffentlicht wurde — und die Grundlage für den
Alt/Neu/Ist-Vergleich im Labor. Sie ist **keine** Modellgüte-Aussage und
keine Freigabe; die Kohorte für Gate und Kalibrierung bleibt
`contract_id` ([ENGINE](ENGINE.md#modellstand-identität-seit-0900)).
Keine dieser Routen ist revalidiert (kein 304 aus `data_version()`).

`GET /api/v1/model_history?fuel=e10&city=Frankfurt&station_id=uuid&limit=12`

- Filter `fuel`/`city`/`station_id` selektieren die Modellzeilen über ihre
  Stationsidentität (Kraftstoff groß-/kleinschreibungsunabhängig);
  Generationen sind laufweit und werden nicht gefiltert.
- `limit`: 1–500, Default 200 (je Liste).
- Antwort:
  `{"generated_at", "models": [{model_id, model_version, trained_at, origin, model_kind, contract_id, app_version, legacy, metrics}], "generations": [{generation, published_at, origin, forecast_version, calibrated, decision_ready, row_count}], "error_code": null}`
- `model_id: null` + `legacy: true` kennzeichnet Altbestand vor 0.90.0
  (kein Fit-ID-Feld) — ehrlich benannt, nicht nachträglich erfunden.

`GET /api/v1/model_history/points?model_id=mid_…|generation=…&city=…&station_id=…&fuel=…`

- Pflicht: `city`, `station_id`, `fuel` sowie **entweder** `model_id`
  (jüngste Generation dieses Fits) **oder** `generation`.
- Antwort:
  `{"model_id", "generation", "points", "points_3d", "points_7d", "provenance": {…}, "error_code": null}`
  — gespeicherte JSON-Roundtrips, exakt wie geschrieben; fehlende Horizonte
  sind `[]`, `provenance` kommt als Objekt.
- Fehler: `invalid_query` (400), `history_not_available` (keine DB),
  `snapshot_not_found` (kein Eintrag für diese Station), `history_schema_too_new`.

`GET /api/v1/model_history/compare?model_id_a=mid_…&model_id_b=mid_…&city=…&station_id=…&fuel=…&hours=24`

- `hours`: 24|72|168 (Default 24) — wählt die gespeicherte Kurve.
- Vertrag: nur **gemeinsame** Zeitstempel mit endlichem `q50` beider Kurven
  **und** endlichem Ist-Preis (`series`, letzte 168 h) zählen;
  `mae_ct`/`rmse_ct` in ct/L mit voller Genauigkeit (Rundung erst in der
  GUI); `delta = B − A` (positiv = B schlechter, Vorzeichen nie versteckt).
  Unter zwei gemeinsamen Punkten gibt es keine Zahl, sondern
  `error_code: "insufficient_overlap"` mit allen Kennzahlen `null` und
  `window: null` — nichts geschätzt, nichts aufgefüllt. Bei leerer
  Schnittmenge wird `series` **nicht** abgefragt.
- Antwort (Erfolg):
  `{"window": {from, to, n}, "models": [{model_id, model_version, trained_at, origin, mae_ct, rmse_ct, n}, …], "delta": {mae_ct, rmse_ct}, "actual_source": "series", "error_code": null}`
- Weitere Codes (HTTP 200): `same_model` (`model_id_a == model_id_b`),
  `model_not_found` (beide Modelle müssen in der DB existieren),
  `insufficient_overlap`, `history_not_available`, `history_schema_too_new`.
  `invalid_query` (fehlende Pflichtfelder, unbekanntes `hours`) liefert 400.

## Heatmap (B3.9)

`GET /api/v1/heatmap?city=Frankfurt&fuel=e10&kind=probability&weeks=6&basis=hour&station_id=uuid`

- `city`: Pflicht
- `fuel`: e10|e5|diesel, Default e10
- `kind`: level|probability, Default level
  - `level`: Median €/L je (Wochentag, Stunde)
  - `probability`: Cheap-Probability in % je Zelle:
    - mit `station_id`: P(Station ≤ **Leave-one-out**-Stadtmedian der Zelle) — die Vergleichsbasis enthält nur andere Stationen desselben (DoW, Stunde); auch mehrere eigene Preise dürfen den Median nicht zu sich ziehen (O11)
    - ohne `station_id`, `basis=overall` (Default): P(Preis ≤ **Gesamtmedian des Zeitfensters**) — Anteil der offenen Preise der Stadt, die unter dem Gesamtmedian liegen
    - ohne `station_id`, `basis=hour` (**B12**): P(Preis ≤ **Median derselben Stunde**) — Spalten-Basis, rechnet den Tagesgang heraus und macht die Wochentage vergleichbar; die GUI nutzt ohne Station diesen Modus
- `weeks`: 1–12, Default 6 (GUI-Wahl: 4/6/12)
- `basis`: overall|hour, Default overall — wirkt nur bei `kind=probability` **ohne** `station_id`, sonst ignoriert (Antwort liefert den wirksamen Wert)
- `station_id`: optional, wenn gesetzt nur diese Station, sonst Stadt

Antwort:

```json
{
  "generated_at": "...",
  "city": "Frankfurt",
  "fuel": "e10",
  "kind": "probability",
  "weeks": 6,
  "station_id": "uuid",
  "basis": "hour",
  "days": ["Mo","Di","Mi","Do","Fr","Sa","So"],
  "hours": [0,1,2,...,23],
  "matrix": [
    [null, null, ..., 45.2, 78.1],
    ...
  ],
  "counts": [
    [0, 0, ..., 71, 68],
    ...
  ],
  "reference_counts": [
    [0, 0, ..., 312, 298],
    ...
  ],
  "range_from": "2026-08-01T04:05:00+00:00",
  "range_to": "2026-09-12T05:55:00+00:00",
  "points": 12345,
  "stations": 10,
  "law_floor": "2026-04-01T10:00:00+00:00",
  "points_before_law": 0,
  "error_code": null
}
```

- `computed_at`, `data_watermark` (neuester gelesener Preispunkt, auch vor der Gesetzeskante) und `window_days` dokumentieren den Cache-Stand. `stale` kennzeichnet ein altes Ergebnis, `refreshing` einen laufenden Refresh. Bei einem parallelen Kaltstart kann die Antwort zunächst eine leere Matrix mit `refreshing: true` enthalten; Clients sollten nach einigen Sekunden erneut abfragen.
- Der Cache liegt unter `runtime/cache/heatmap_*.json`; er wird nach 15 Minuten oder einem neueren bekannten Uploader-Webhook-Datenstand aktualisiert. Ohne Webhook ist der tatsächliche neueste Influx-Zeitstempel bis zum nächsten Refresh unbekannt. Ein fehlgeschlagener Refresh behält den letzten guten Stand; die erste Berechnung ohne Cache kann weiterhin auf den historischen Read warten. Die Influx-Abfrage bleibt unverändert und liest weiterhin das gesamte Fenster. Die Aggregation verwendet persistente, pro Zelle geprüfte Zwischenstände: Nur geänderte Zellen bzw. Zellen mit geänderter Vergleichsbasis werden neu berechnet; Korrekturen, Duplikate und aus dem Fenster gefallene Punkte werden berücksichtigt.
- Matrix 7×24, Zeilen Mo–So, Spalten 0–23 Uhr (Europe/Berlin)
- level: Werte €/L (z. B. 1.689) oder null
- probability: Werte 0–100 % (z. B. 73.5) oder null
- `counts`: Stichprobe je Zelle (7×24) — die GUI blendet Zellen unter 8 Preisen aus (sonst kürt ein einzelner Nacht-Preis die „günstigste Stunde“) und lässt Tages-Zeilen unter 3 belastbaren Zellen leer
- `reference_counts` (0.14.0, P0): Stichprobe der **Vergleichs-Basis** je Zelle (7×24), nur bei `kind=probability`, sonst `null`. Mit `station_id` = Zahl der Preise **anderer** Stationen derselben Zelle (LOO-Stadtmedian, O11), bei `basis=hour` = Zahl der Preise derselben Stunde über alle Wochentage (in jeder Zeile gleich), bei `basis=overall` = Gesamtzahl der Preise (überall gleich). Eine Zelle kann 8+ eigene Preise haben und trotzdem ein Artefakt zeigen — die GUI kennzeichnet Stunden, deren Basis unter 30 Preisen liegt, als „dünn“ und kürt daraus keine „typisch günstigste Stunde“
- `range_from`/`range_to` (0.14.0, P0): echte Reichweite der verwendeten Preise (ISO-8601, UTC) oder `null` bei leerem Bestand. Das angefragte Fenster (`weeks`) ist gerade in der Anlaufphase größer als der Bestand; die GUI nennt Reichweite und Bestand und erklärt leere Wochentags-Zeilen als fehlende Tage statt als Datenverlust
- `points`: Anzahl **verwendeter** offener Preise (geschlossene Meldungen und Preise `null` zählen nicht, 0.14.0); mit `station_id` nur die Preise dieser Station
- `stations`: Zahl der Stationen, deren Preise verwendet wurden
- `law_floor`/`points_before_law` (0.51.0, B30): 12-Uhr-Bodenkante der
  Beobachtungs-Panels (ISO-8601, UTC) und Zahl der Preise **vor** ihr, die nicht
  mitzählen. `law_floor: null` heißt: Kante abgeschaltet (`TANKAPP_LAW_FLOOR=0`),
  der Bestand mischt Vor- und Nach-Gesetz-Preise. Fehlen beide Felder (alte
  Version), ist die Kante unbekannt — die GUI behauptet dann keine. Auf dem
  heutigen Bestand ist `points_before_law` 0: Alle Beobachtungsfenster beginnen
  hinter dem 01.04.2026.
- Berechnung: aus InfluxDB letzte N Wochen, nur offene Preise; Berlin-Zeit je Zelle

Fehler:

- `influx_not_configured`, `influx_read_failed`, `too_many_points` (>200k), `polling_missing`, `polling_invalid`, `invalid_basis` (400, bei `basis` außer `overall`/`hour`), `invalid_query` (u. a. bei unbekannter Stadt/Station, ungültigem fuel/kind/weeks)

Frontend: Tab Labor → Abschnitt 3 „Warum ist eine Station „meist günstig“?“,
Heatmaps mit Umschalter Niveau/Probability, Wochen-Wahl 4/6/12 (E5),
Basis-Umschalter für die Cheap-Probability ohne Station (B12).

## Selection / Meine Stationen (B3.10)

`GET /api/v1/selection?fuel=e10&city=Frankfurt`

- `fuel`: e10|e5|diesel
- `city`: optional Filter

Antwort:

```json
{
  "generated_at": "2026-09-10T02:00:00Z",
  "fuel": "e10",
  "city": "Frankfurt",
  "cities": ["Frankfurt", "Gütersloh"],
  "count": 10,
  "total_count": 20,
  "stations": [
    {
      "rank": 1,
      "station_id": "uuid",
      "city": "Frankfurt",
      "fuel": "e10",
      "name": "Aral ...",
      "brand": "ARAL",
      "coverage": 0.97,
      "delta_ct": -3.8,
      "delta_ew_ct": -3.1,
      "ci_lo": -4.5,
      "ci_hi": -3.1,
      "p_value": 0.001,
      "q_value": 0.005,
      "significant": true,
      "avail": 0.42,
      "best_hour": 19.5,
      "vol_ct": 2.1,
      "rank_std": 1.3,
      "dist_km": 1.2,
      "dist_mode": "road",
      "maps_url": "...",
      "score": 1.23
    }
  ],
  "range_from": "2026-07-01T00:00:00+00:00",
  "range_to": "2026-09-11T23:55:00+00:00",
  "n_points": 284310,
  "n_days": 73,
  "law_floor": "2026-04-01T10:00:00+00:00",
  "points_before_law": 0,
  "days_before_law": 0,
  "error_code": null,
  "calibrated": false,
  "decision_ready": false
}
```

Felder:

- `range_from`/`range_to`/`n_points`/`n_days` (0.18.0, C11): Datenreichweite des
  Rankings über alle Städte des Kraftstoffs (frühester Anfang, spätestes Ende,
  Summe der Beobachtungen, längste Tagesreihe). „Rang 1“ aus zehn Tagen ist eine
  andere Aussage als „Rang 1“ aus drei Monaten; die GUI weist das aus. Je Stadt
  stehen dieselben Felder im Stadt-Eintrag. Altbestände ohne die Felder: `null`.

- `law_floor`/`points_before_law`/`days_before_law` (0.51.0, B30): 12-Uhr-Bodenkante
  der Selektion und was davor liegt (Beobachtungen, Berliner Kalendertage). δ̂,
  Coverage und `best_hour` entstehen nur aus Nach-Gesetz-Beobachtungen; der
  Schnitt liegt vor der Raster-Matrix, damit `ffill` keine Vor-Gesetz-Preise als
  erste Zelle hinter der Kante wieder auftauchen lässt. `law_floor: null` =
  Kante abgeschaltet (`TANKAPP_LAW_FLOOR=0`), fehlende Felder = alte Version.

- `delta_ct` (δ̂): Median(p_i − LOO-Stadtmedian) ct/L, negativ = günstiger
- `delta_ew_ct`: EW-Median über Tages-δ̂ (Halbwertszeit 7 Tage, F5 — reagiert bei
  Betreiber-/Strategiewechsel schneller als der 42-Tage-Median; Ranking-Grundlage),
  `delta_recent5_ct`: Median der letzten 5 Tage, `delta_days`: Anzahl Tages-δ̂,
  `break_flag`/`break_stat`: retrospektiver CUSUM-Changepoint (Schwelle h=2,0)
- `ci_lo`, `ci_hi`: 95% KI zum klassischen `delta_ct` aus dem ungewichteten
  Tages-Block-Bootstrap B=2000 (Seed 42). Der separate EW-Punktschätzer
  `delta_ew_ct` hat kein eigenes EW-KI.
- `p_value`: einseitig H0: δ≥0 für `delta_ct` (small = signifikant günstiger),
  `q_value`: Benjamini-Hochberg FDR, `significant`: q<0.05; ebenfalls für
  `delta_ct`, nicht für den separaten EW-Median
- `avail`: AV-Score = Σ w_h·P(Top-3|h); w = Pendlerprofil Mo–Fr 06–09/16–20 (Gewicht 5/7, Wochenende gleichmäßig 2/7)
- `best_hour`: günstigste Stunde aus robuster harmonischer Regression auf δ (2. Ordnung, Huber-IRLS), z. B. 19.5 = 19:30
- `vol_ct`: 1.4826·MAD(Δ) Volatilität
- `rank_std`: Std täglicher Mittelränge
- `coverage`: Anteil nutzbarer Preise
- `dist_km`, `dist_mode`, `maps_url`: aus polling.json + OSRM-Cache (`air` = Luftlinie-Fallback)

`count` = Anzahl aller gerankten Stationen des Kraftstoffs (nicht `top_global`, das ist auf 10 gekappt). `/api/v1/health` und `/api/v1/selection` zeigen dieselbe Zahl.

Artefakt fehlt auf dem NAS bis ersten Modell-Job: `selection_not_available` → Frontend zeigt Hinweis, keine erfundenen Rankings.

Quelle: `runtime/training/*.csv.gz` (aus InfluxDB + Archiv), Job `selection` täglich, auch nach Modell-Job best-effort.

## Collector Status (B3.11)

`GET /api/v1/collector/status`

Liefert Pi/tmpfs Livestatus (Collector-Herzschlag ans NAS).

Quellen in dieser Reihenfolge (`source`): `influx` (Measurement `collector_status`) → `nas` (File `runtime/collector/heartbeat.json`, vom Collector per POST abgelegt) → `local` (`meta/heartbeat.json`, nur wenn NAS selbst Pi ist bzw. `TANKAPP_POLL_DIR`). `influx.fields` enthält die letzten Influx-Felder (u. a. `poll_count`).

Antwort:

```json
{
  "generated_at": "2026-09-10T14:13:00+02:00",
  "available": true,
  "last_poll_at": "2026-09-10T14:12:03+02:00",
  "age_minutes": 1.2,
  "fresh": true,
  "tmpfs_used_bytes": 1234567,
  "tmpfs_total_bytes": 33554432,
  "tmpfs_free_bytes": 32319865,
  "oldest_age_days": 6.2,
  "influx": {
    "available": true,
    "last_heartbeat_at": "2026-09-10T14:12:30Z",
    "age_minutes": 0.5,
    "fresh": true,
    "fields": {
      "last_poll_at": "2026-09-10T14:12:03+02:00",
      "tmpfs_used_bytes": 1234567,
      "tmpfs_total_bytes": 33554432,
      "oldest_age_days": 6.2,
      "poll_count": 1234,
      "city": "Frankfurt",
      "webhook_pending": 0,
      "webhook_attempts": 2,
      "webhook_last_status": "queued",
      "webhook_last_ok_age_s": 240
    }
  },
  "webhook": {
    "pending": false,
    "attempts": 2,
    "pending_age_s": null,
    "last_status": "queued",
    "last_ok_age_s": 240,
    "gave_up": null
  },
  "webhook_source": "influx",
  "local": {
    "last_poll_at": "2026-09-10T14:12:03+02:00",
    "city": "Frankfurt",
    "poll_count": 1234,
    "tmpfs": {"total_bytes": 33554432, "used_bytes": 1234567, "free_bytes": 32319865},
    "oldest_file": {"name": "2026-09-03.jsonl", "age_days": 6.2}
  }
}
```

- `available`: true wenn Influx-Punkt, NAS-Heartbeat-File oder lokales heartbeat.json vorhanden
- `fresh`: Herzschlag ≤15 Min
- `webhook` (B8): Zustand des Triggers Pi → NAS, aus den `webhook_*`-Feldern des Uploader-Herzschlags herausgehoben — `pending` (wartet auf Quittierung), `attempts`, `pending_age_s`, `last_status` (`queued`/`debounced`/`duplicate`/`rejected`/`retry_wait`/`abandoned`/`http_4xx`/`http_5xx`), `last_ok_age_s`, `gave_up`. `null` heißt **keine Angabe** (kein Ziel eingerichtet, älterer Uploader oder Quelle `nas`/`local`) — nicht „in Ordnung“
- tmpfs: belegte Bytes, gesamt, frei, älteste Datei Alter
- `nas`: Herzschlag-File des NAS (siehe POST-Endpunkt unten), `local`: nur wenn NAS selbst Pi ist oder TANKAPP_POLL_DIR gesetzt (Tests)
- Fehler: `influx_not_configured`, `collector_no_heartbeat`, `collector_check_failed`, `influx_read_failed`

Frontend: System-Tab → Pi/tmpfs Livestatus (holt diesen Endpunkt; `/api/v1/health` enthält denselben Status **ohne** Influx-Query, damit der Docker-Healthcheck nicht von InfluxDB-Antwortzeiten abhängt).

Collector schreibt `meta/heartbeat.json` nach jedem Poll, Uploader schreibt `collector_status` Measurement alle 60s.

## Collector Heartbeat (POST, B3.11)

`POST /api/v1/collector/heartbeat` — optionaler, InfluxDB-freier Weg: Der Collector POSTet den Herzschlag direkt ans NAS (`TANKAPP_NAS_URL` oder `TANKAPP_NAS_HEARTBEAT_URL` setzen; Base-URL oder volle Endpunkt-URL).

- Erlaubte Felder (Übriges wird verworfen): `timestamp`, `last_poll`, `city`, `open_count`, `total_count`, `tmpfs_used_mb`, `tmpfs_total_mb`, `oldest_file_age_days`, `poll_interval_s`
- `timestamp` fehlt → `last_poll` wird übernommen; fehlt auch → Server-Zeit (UTC)
- Antwort: `{"status": "ok", "received_at": "…"}` (200); Fehler: `400 invalid_json` / `400 invalid_request` (u. a. defekter Content-Length) / `413 payload_too_large` (>10 kB) / `503 server_error`
- Das File liegt unter `runtime/collector/heartbeat.json` und wird von `GET /api/v1/collector/status` als Fallback-Quelle `nas` ausgewertet (ohne InfluxDB)
- Alle anderen POST/PUT/DELETE/PATCH auf dem Server: `501` (Nur-Lese-Vertrag, ausgenommen die oben gelisteten Schreib-Endpunkte)

## Jobs Trigger (POST, Issue 50)

`POST /api/v1/jobs/trigger` — Uploader-Webhook der Ereignis-Pipeline (Detaillierung: `ARCHITEKTUR.md`, Abschnitt „Ereignis-Pipeline: Webhook statt reinem Polling“). Der Uploader sendet ihn **nach dem sicheren InfluxDB-Write**; der NAS-Scheduler entscheidet allein, ob ein Lauf startet (Separation of Concerns). Die Antwort ist die **Quittierung** (B8): Bleibt sie aus, wiederholt der Uploader den Trigger mit Backoff (30 s … 15 min) und meldet den Zustand über den Herzschlag; nach 2 h gibt er ehrlich auf, dann übernimmt der Intervaljob.

```bash
curl -s -X POST http://nas:1355/api/v1/jobs/trigger \
  -H "Authorization: Bearer <TANKAPP_WEBHOOK_TOKEN>" \
  -H "Content-Type: application/json" \
  -d '{"job": "models", "watermark": 1757584800}'
```

- Body: `{"job": "models"|"selection", "watermark": <Epochensekunden>}` — `watermark` optional (Datenstand des sicheren Writes)
- Auth: `Authorization: Bearer <TANKAPP_WEBHOOK_TOKEN>` — derselbe Secret, den der Uploader auf dem Pi als `TANKAPP_NAS_WEBHOOK_TOKEN` sendet; verglichen per `hmac.compare_digest` (kein Timing-Leak)
- Ohne konfiguriertes `TANKAPP_WEBHOOK_TOKEN` oder ohne laufenden Job-Betrieb (`--jobs`) existiert der Endpoint bewusst nicht: `404 not_found`
- Fehler: `403 unauthorized` (Token fehlt/stimmt nicht), `400 invalid_query` (Job außerhalb `models`/`selection` oder `watermark` keine Zahl)
- Erfolg: `200 {"status": "queued", "job": "models"}` — der Trigger ist nur vorgemerkt; die Job-Schleife wird aufgeweckt und entscheidet:
  - **Debounce:** Mindestabstand 15 min für `models`, 1 h für `selection` → Übersprung `debounced`
  - **Idempotenz:** gleiche `watermark` wie beim letzten erfolgreichen Lauf (verankert in `runtime/jobs/<job>.json → data_watermark`, sichtbar in `GET /api/v1/health`) und letzter Erfolg jünger als das Job-Intervall → Übersprung `duplicate`; letzter Erfolg älter als das Job-Intervall → Lauf trotzdem (Prognosefenster bleiben am aktuellen Tag verankert)
- Mehrere Trigger während eines Laufs werden zusammengeführt (nur die neueste `watermark` bleibt gemerkt); fehlschlägt der Webhook beim Uploader, läuft alles unverändert intervallbasiert weiter (keine neue harte Abhängigkeit)

## Job starten (POST, B6 — Startknopf)

### Historie nachrechnen (A21-B5.4, seit 0.81.0)

`POST /api/lab/replay` startet den Replay-Job asynchron. Der Body ist optional;
`from_date` liegt zwischen `2026-04-01` (Bodenkante der 12-Uhr-Regel) und
gestern, `to_date` (optional) ist der letzte eingeschlossene Tag.

```bash
curl -s -X POST http://nas:1355/api/lab/replay \
  -H 'Content-Type: application/json' -d '{"from_date":"2026-07-01"}'
# {"status":"started","job":"replay","from_date":"2026-07-01"}
```

Fortschritt und Log laufen über dieselben Dateien wie die Intervall-Jobs:
`GET /api/v1/jobs` → `jobs.replay` (`state`, `progress_pct`,
`current_step` = „Tag 45/150 · 2026-08-14“, `logs`), Dateien
`runtime/jobs/replay.json`, `runtime/jobs/replay.progress.json`,
`runtime/jobs/replay.log`. Ein `running`-Stand, dessen `pid` nach
Server-/Worker-Start nicht mehr lebt, wird auf `interrupted` gesetzt
(„Lauf durch Server-Neustart unterbrochen — kann neu gestartet werden“) —
sonst bliebe der Labor-Knopf gesperrt. Fehlerfälle: `404 not_found` (Job-Betrieb oder
`TANKAPP_GUI_JOB_START=0`), `400 invalid_from_date`, `409
job_already_running`. Nach dem Lauf läuft die Früh-Kalibrierung automatisch,
sobald `n ≥ 30`; das Ergebnis steht in `store["calibration"]` und im
`gate_stage` der Statistik (`raw` / `calibrated_early` / `calibrated`).

Felder seit 0.92.0:

- Laufbericht: `skipped_days` (Tag und Grund, z. B. `insufficient_data`),
  `errors[]` mit Phase, Fehlertyp und Codestelle, `evidence_by_mode`
  (Belege je `raw`/`pit_24h`) und `calibrated_pass` (Ausgang des zweiten
  Durchgangs). `degraded` nennt Teilausfälle ohne verlorenen Tag (Archiv nicht
  lesbar, kalibrierter Durchgang oder einzelne Entscheidungen gescheitert),
  `calibrated_errors` und `decision_errors` (seit 0.92.1) deren Einzelfehler;
  der Lauf endet dann mit `partial` statt `success`.
- Statistik je Kohorte: `gate_n_effective` (wirksame Zahl der Tage; viele
  Snapshots an einem Abend zählen kaum mehr als einer) und
  `gate_max_day_share` (Anteil des stärksten Tages). Beide sind Anzeige, kein
  Kriterium. Das Gate-Intervall zieht ohnehin ganze Tage.
- `early_calibration.accepted_by`: `isotonic` oder `published_probability`
  ([Engine](ENGINE.md#früh-kalibrierung-seit-0810)).
- Kalibrierungshülle der Prognose: `regime_warning` bei unbestätigtem
  Regime-Hinweis. Die Kurve bleibt dabei aktiv.

### Pause und Fortsetzen (A21-B5.5, seit 0.93.0)

Ein Replay über 150–240 Tage läuft Stunden. Er lässt sich anhalten und später
fortsetzen, ohne den Fortschritt zu verlieren.

```bash
curl -s -X POST http://nas:1355/api/v1/lab/replay/pause             # Pause anfordern
curl -s http://nas:1355/api/v1/lab/replay/status                    # Stand lesen
curl -s -X POST http://nas:1355/api/v1/lab/replay/resume            # fortsetzen
```

Zustände (`runtime/jobs/replay.json → state`, sichtbar in
`GET /api/v1/jobs → jobs.replay.state`):

| Zustand | Bedeutung |
|---|---|
| `running` | rechnet |
| `pausing` | Pause angefordert; der **aktuelle** Tag wird noch zu Ende gerechnet und geschrieben |
| `paused` | angehalten am Checkpoint; `cursor` = zuletzt abgerechneter Tag, `done`/`total` = Fortschritt, `paused_at` = Zeitpunkt |
| `success` / `partial` / `failed` / `waiting` | wie bisher |
| `interrupted` | Schreiber tot (`running` **oder** `pausing` ohne lebenden Prozess) — fortsetzbar, wenn ein Checkpoint existiert |

- **Pause ist kooperativ.** Kein Prozess wird abgeschossen: Der laufende
  Tag/Block wird fertig gerechnet, seine Evidenz in den Ledger geschrieben,
  dann hält der Worker am nächsten Tages-Checkpoint an. Zwei gleichzeitig
  laufende Folds (RAM-Deckel) werden eingesammelt, kein neuer mehr abgegeben.
- **Checkpoint** liegt in `runtime/jobs/replay.checkpoint.json` (atomar
  geschrieben): `from_date`, `to_date` (festgehaltenes Fenster), `cursor`,
  `done`, `total`, `processed_days` und die Laufzähler.
- **Fortsetzen** rechnet ab `cursor`: Tage aus `processed_days` werden
  übersprungen, nicht neu berechnet. Der Abschlussbericht zählt den ganzen
  Lauf (auch die Tage vor der Pause), die Evidenz bleibt idempotent — eine
  doppelt gerechnete Zeile wird nicht zweimal geschrieben.
- **Status überlebt einen Frontend-Reload:** Er steht in
  `runtime/jobs/replay.json` und `replay.progress.json`, nicht im Browser.
- **`resumable`** ist `true`, sobald ein Checkpoint existiert und gerade kein
  Lauf aktiv ist (`running`/`pausing`) — also auch nach `interrupted` oder
  einem Absturz. Ein Checkpoint ohne gerechneten Tag (Pause direkt nach dem
  Start) zählt mit: `done: 0`, `cursor: null`, „Fortsetzen“ rechnet das ganze
  Fenster. `409 nothing_to_resume` heißt: es gibt **keinen** Checkpoint.
- **Pause wirkt auf den Lauf dieses Prozesses.** Ein per CLI in einem anderen
  Prozess gestarteter Backfill lässt sich nicht pausieren — die Antwort ist
  dann `409 not_running`, der Backfill läuft zu Ende (siehe
  [REPLAY](REPLAY.md#pause-und-fortsetzen-a21-b55-seit-0930)).
- **Idempotente Antworten:** Pause auf einem pausierten Lauf → `200` mit
  `{"status": "paused", "already": true}`; Pause ohne Lauf → `409 not_running`;
  Fortsetzen ohne Checkpoint → `409 nothing_to_resume`; Fortsetzen während
  eines Laufs → `409 job_already_running`. Ein **Start** auf einem pausierten
  Lauf antwortet `409 job_paused` (kein stiller Neuanfang bei Tag 1); der
  bewusste Neuanfang ist `POST /api/lab/replay` mit `{"restart": true}`.

### Externer Rechen-Worker (seit 0.94.0)

`POST /api/lab/replay` nimmt zusätzlich `target_worker_id` (optional): ohne
(oder leer) läuft der Replay lokal auf dem NAS wie bisher, mit Ziel-Worker
wird er in die Warteschlange gestellt (`execution: "remote"` im selben
Job-Zustand). Unbekannter Worker → `409 worker_unknown`, offline
(`> 30 s` ohne Heartbeat) → `409 worker_offline`. Einrichtungs- und
Betriebsseite stehen in [WORKER.md](../betrieb/WORKER.md); der Client ist
`worker/tankapp_worker.py` (als eine `.exe`/ein Binary per PyInstaller).

Alle Worker-Endpunkte verlangen `Authorization: Bearer <token>`
(`401 unauthorized` sonst) — geprüft **vor** dem Lesen des Bodys. Das
Fleet-Token (`TANKAPP_WORKER_TOKEN` oder `runtime/worker/token`) gilt nur
für den ersten Heartbeat (Einschreibung): Er stellt ein an die
`worker_id` gebundenes Per-Worker-Credential aus (NAS speichert nur den
Hash; der Klartext kommt einmal als `worker_credential` in der Antwort).
Poll/Bundle/Fortschritt/Import verlangen dieses Credential; die
`worker_id` wird daraus abgeleitet, nie aus Payload/Query geglaubt.
Der Poll stellt außerdem ein Sitzungs-Token (`assignment_token`) aus,
das Bundle/Fortschritt/Import dieses Versuchs mitsenden müssen
(`403 assignment_mismatch` sonst). Limits je Endpunkt: Heartbeat 64 KB,
Fortschritt/Pause-Ack 256 KB, Import 64 MB.

| Endpunkt | Bedeutung |
|---|---|
| `POST /api/lab/worker/heartbeat` | Anmeldung: `worker_id`, `hostname`, `os`, `cpu_count`, `status`, `active_job_id`, `worker_version`. Antwort mit `recommended_workers` (`cpu_count − 2`), `pause_requested` und `update` (Version-Check); beim ersten Kontakt mit Fleet-Token einmalig `worker_credential`. Für bereits eingeschriebene Worker ist das Fleet-Token allein `401`. |
| `GET /api/lab/worker/poll?worker_id=…` | Atomare Zuweisung: `{"job": {job_id, from_date, to_date, plan_key, assignment_token, …} \| null}`. Zu alte/fehlende Worker-Version → `409 worker_version_too_old` (serverseitig). |
| `GET /api/lab/replay/bundle?job_id=…&worker_id=…&session=…` | Snapshot: Rohpreise, Config, Polling-Stand, Checkpoint, `manifest` (u. a. `polling_hash`) mit `plan_key`/Engine-/Daten-/Bundle-Hash. `worker_id` Pflicht (`400 worker_id_required`), fremder Worker `409 not_assigned`; erster Abruf eines Versuchs fixiert die Soll-Hashes im Job-Zustand, Wiederholungen kommen aus dem gz-Cache. |
| `POST /api/lab/worker/progress` | `done`, `total`, `cursor`, `eta_s`, `log_line` → derselbe Progress-Stand wie lokal; Antwort trägt `pause_requested`. Nur aus `running`/`pausing` (`409 job_not_running` sonst); Zähler/ETA/Cursor werden plausibilisiert (`400 invalid_progress`), Log-Zeilen einzeilig sanitized. |
| `POST /api/lab/worker/pause-ack` | Pause-Bestätigung (optional mit Checkpoint) → `paused`; der Checkpoint wird vollständig gegen den Job geprüft, bevor geschrieben wird. |
| `POST /api/lab/replay/import` | Ergebnis-Bundle (`status`: `ok`/`paused`/`failed`, `entries`, `summary`, `checkpoint`, `result_hash`): eine Transaktion unter Sperre — Zuweisung/Session, Plan-Key, Schema-, Bundle-Bindung gegen die vom NAS ausgestellten Hashes (`400 bundle_hash_mismatch`), Ergebnis-Hash, tiefe Eintrags-/Checkpoint-Prüfung, dann alles oder nichts. Dieselbe Lieferung (gleicher Hash + Session) antwortet idempotent mit der gespeicherten Antwort. `store_locked` → `503` (wiederholbar). |
| `GET /api/lab/worker/version?version=…` | Soll-Stand: `latest_version`, `min_worker_version`, Download-URLs, Prüfsummen, Engine-Hash. |

GUI-Seiten: `GET /api/lab/workers` (Registry), `GET
/api/lab/worker/download/{windows|linux}` (lokale Datei aus
`runtime/worker-downloads/` — gestreamt —, sonst 302 auf das
Release-Asset) und `GET /api/lab/worker/config` (Einrichtungsdatei mit
dem Fleet-Token; nur hinter demselben Gate wie der Replay-Knopf:
Job-Betrieb an). Mit gesetztem `TANKAPP_READ_TOKEN` verlangen alle drei
zusätzlich das Read-Bearer **oder** ein 10-Minuten-Ticket aus
`POST /api/lab/worker/download-ticket` (`{"kind": "config"|"windows"|"linux"}`
→ `{"ticket": …}`, statt `?ticket=…`); ohne Read-Token bleiben sie wie
bisher offen. `POST /api/lab/worker/rotate-token` (Jobs-Gate, read-gated)
erneuert das Fleet-Token und meldet `source: "file" | "configured"` —
bei Env-/Settings-Token heißt das ehrlich: dort ändern und neu starten;
eingeschriebene Worker-Credentials bleiben gültig.

`POST /api/v1/jobs/{job}/run` — der Startknopf der Job-Karten im System-Tab.
**Bewusst ohne Passwort**: Er wirkt nur im selben NAS-Webauftritt und nur,
wenn der Dienst überhaupt Jobs fährt (`tankapp.py nas-up` / `serve --jobs`).
Wer ihn abschalten will: `TANKAPP_GUI_JOB_START=0` in der Compose-Umgebung —
dann antwortet der Endpunkt `404 not_found` (wie der Webhook ohne Secret).

```bash
curl -s -X POST http://nas:1355/api/v1/jobs/models/run -H 'Content-Type: application/json' -d '{}'
```

- `{job}`: `archive`, `models`, `selection`, `settlement`; anderes → `404 not_found`
- Der Body wird ignoriert — der Ablauf entscheidet, nicht der Aufrufer
- **Body-Variante** `POST /api/v1/jobs/run` mit `{"job": "models"}`: gleiche
  Wirkung und gleiche Antworten, der Job steht im JSON-Body (ohne `job`:
  `models`); ein unbekannter Name antwortet `400 invalid_query` statt `404`.
  Der System-Tab nutzt diese Form.
- Antworten (immer `200`, solange der Endpunkt existiert):
  - `{"status": "queued", "job": "models"}` — vorgemerkt, der Lauf startet sofort
  - `{"status": "running", "job": "models"}` — läuft bereits; kein zweiter Start
  - `{"status": "debounced", "job": "models", "retry_after": 37}` — vor weniger
    als 60 s gestartet; `retry_after` in Sekunden
- Unterschied zum Webhook (`POST /api/v1/jobs/trigger`): der Knopf ist ein
  **Wille**, keine „neue Daten liegen bereit“-Meldung. Er überspringt deshalb
  Debounce (15 min/1 h) und Idempotenz — sonst wäre genau der Fall blockiert,
  für den er gedacht ist: nach einer Korrektur den Fehlschlag sofort nachholen.
  Zwei Grenzen bleiben: nie zwei Läufe desselben Jobs gleichzeitig, und
  mindestens 60 s Abstand (Schutz gegen Dauergeklicke).

## Job-Log (GET, B6)

`GET /api/v1/jobs/{job}/log?lines=200` — liefert die letzten Zeilen des
Job-Logs, das `app/progress.py` je Job fortschreibt
(`tail -f data/runtime/jobs/<job>.log` zeigt dieselben Zeilen).

```bash
curl -s "http://nas:1355/api/v1/jobs/models/log?lines=200" | jq
```

- `{job}`: nur `archive`, `models`, `selection`, `settlement`; alles andere →
  `404 not_found` (keine beliebigen Pfade, kein Directory-Listing)
- `lines`: 1–500, Standard 200; keine Zahl → `400 invalid_query`
- Antwort: `{"job": "models", "available": true, "count": 200, "total": 300,
  "lines": ["2026-09-11T06:10:00Z models: [31 %] …", …], "updated_at": "…",
  "error_code": null}`
- Fehlt die Datei (noch kein Lauf): `200` mit
  `{"available": false, "count": 0, "lines": [], "error_code": "log_missing"}`
  — kein 500, damit die GUI einen ehrlichen Leerzustand zeigen kann
- Jede Zeile wird beim Auslesen bereinigt (`app/errors.redact`): absolute
  Pfade werden auf den Dateinamen gekürzt, `token=…`/`password=…`/`Bearer …`,
  URL-Zugangsdaten und lange Schlüssel-Blobs entfernt
- Die **Ursache** eines Fehlschlags steht zusätzlich als ein Satz im Status:
  `GET /api/v1/health → jobs.<job>.error_detail` (z. B.
  `"ValueError: zu wenig Historie für current.json"`), geschrieben von
  `app/worker.py` bei `state: failed`

## KHPV (Spritpreisdeckel, deeskalierender GUI-Endpunkt)

`POST /api/v1/system/khpv` — nur verfügbar, wenn `TANKAPP_READ_TOKEN` gesetzt ist; sonst `404` (Endpoint wirkt nicht vorhanden). Erfordert `Authorization: Bearer <TANKAPP_READ_TOKEN>` und die normale Write-Gate. Body: `{"target_mode":"observe"|"off"|"disable","confirm":"KHPV deeskalieren"}`. Erlaubt **nur** Deeskalation (`enforce→observe`, `observe→off`); Aktivierung/Bestätigung/Verlängerung/Cap-Setzung sind nicht möglich (CLI-only). Schreibt atomar `runtime/khpv.json` und hängt einen Audit-Eintrag an `runtime/khpv-audit.jsonl` an (`at,actor,action,from_mode,to_mode`). Antwort: `{ok, previous_mode, mode, khpv:{mode,active,legal_status}}`.

In `GET /api/v1/health` steht `khpv` mit Modus/Fenster/Cap-Status (`mode,active,legal_status,valid_from,valid_until,effective_until,cap_known,last_cap_update,fuels_with_cap,next_change_at,cap_exceeded,status,caps`). `status=blocked`, wenn enforce aktiv ist und ein konfigurierter Kraftstoff keinen gültigen Cap hat; `warn` bei observe oder nahe am Ablauf.

## Route Evaluate (B3.12)

`GET /api/v1/route/evaluate?city=Frankfurt&fuel=e10&station_id=uuid&ref_station_id=uuid&liters=40&detour_km=3&consumption=7&speed=45&value_of_time=12&when=2026-09-10T18:00:00+02:00&mode=onroute`

- `city`: optional, für Stadtmedian als Referenz
- `fuel`: e10|e5|diesel, Default e10
- `station_id`: Ziel-Station (Alternative)
- `ref_station_id`: Referenz-Station (z. B. aktuell ausgewählte), optional — falls fehlt, Stadtmedian frischer Preise als Referenz
- `liters`: Tankmenge 5–100, Default 40
- `detour_km`: angegebene einfache Mehrweg-Distanz km (onroute) bzw. einfache Entfernung (dedicated). Ohne Angabe wird zwischen Stationskoordinaten mit Luftlinie × 1,3 geschätzt; eine cached Anker-`road`-Distanz wird nur im dedicated-Modus ohne eigene Home-Koordinate als Straßenstrecke übernommen. `detour_km_source` benennt das zwingend: `declared` | `road` | `estimated_air_circuity` | `estimated_anchor_air_circuity` | `estimated_anchor_difference` | `unavailable`. Nur `road` ist eine Straßenstrecke. Die reine Anker-Differenz bleibt eine markierte Schätzung, keine Fahrroute (O14).
- `consumption`: L/100km 3–20, Default 7
- `speed`: km/h 10–130, Default 45
- `value_of_time`: €/h 0–100, 0/entfällt = Auto
- `when`: ISO-Zeitstempel, `HH:MM[:SS]` (Berlin) oder Stunde 0–23 (Dezimal) — nur für die Zeitwert-Automatik relevant; fehlt → offpeak
- `mode`: onroute|dedicated, Default onroute
  - onroute: nur Mehrweg zählt (einmalig)
  - dedicated: Extrafahrt Hin+Rück (doppelt)
- `price`/`target_price`/`alt_price`: Ziel-Preis explizit (Was-wäre-wenn) — **explizite Preise haben immer Vorrang vor Live-Preisen**, sonst Live-Preis (frisch > zuletzt beobachtet)
- `ref_price`: Referenz-Preis explizit, sonst Live-Preis der Referenzstation, sonst Stadtmedian frischer Preise. Ohne jeden bestimmbaren Referenzpreis: `price_not_available` (kein erfundener +5-ct-Referenzpreis)

Antwort:

```json
{
  "city": "Frankfurt",
  "fuel": "e10",
  "station_id": "uuid-ziel",
  "station_name": "Shell ...",
  "ref_station_id": "uuid-ref",
  "ref_station_name": "Aral ...",
  "ref_price": 1.729,
  "alt_price": 1.689,
  "target_price": 1.689,
  "delta_ct": 4.0,
  "gross_eur": 1.6,
  "detour_km_oneway": 3.0,
  "detour_km_total": 3.0,
  "detour_km_source": "declared",
  "mode": "onroute",
  "fuel_cost_eur": 0.35,
  "time_cost_eur": 0.8,
  "detour_cost_eur": 1.15,
  "net_eur": 0.45,
  "critical_delta_ct": 2.88,
  "worth_it": false,
  "verdict": "borderline",
  "z_used": 12.0,
  "z_auto": true,
  "is_peak": false,
  "time_value_rule": "Automatik: 16 €/h von 16:30 bis 20:00 Uhr, sonst 10 €/h.",
  "consumption_l_100km": 7.0,
  "speed_kmh": 45.0,
  "liters": 40.0,
  "generated_at": "2026-09-10T14:00:00Z"
}
```

`alt_price` = `target_price` (die günstigere Station, zu der gefahren wird); `ref_price` ist die teurere Referenz. `z_auto=true` wenn `value_of_time` 0/fehlte. Preis-Herkunft in `target_price_source`/`ref_price_source` (`query` | `live` | `live_stale` | `city_min` | `city_median`).

Formel: K = d·(c/100)·p + (d/v)·z, brutto = (p_ref − p_alt)·L, netto = brutto − K, kritisch Δp* = K/L

Verdict: worth ab 1.50€ netto, borderline ab 0.50€, sonst not_worth

Zeitwert-Automatik: 0/fehlend = auto, sonst explizit. Auto: Peak 16:30–20:00 = 16€/h, sonst 10€/h (Berlin Zeit). Die GUI sendet `when=<jetzt>` mit, damit Server- und lokale Rechnung dieselbe Zeit verwenden.

UI rechnet lokal (schnell), kann optional Server-Endpunkt zur Validierung nutzen (Button „Server prüfen“).

Fehler: `invalid_fuel`, `invalid_liters`, `invalid_detour`, `invalid_consumption`, `invalid_speed`, `invalid_mode`, `invalid_value_of_time`, `invalid_when`, `unknown_station`, `price_not_available`, `polling_missing`, `polling_invalid`, `route_evaluate_failed`

## Deprecation alter Alltags-Routen (B5, Konzept §11.3)

Sobald `/api/v1/decide` alle Alltags-Fälle abdeckt, markiert die App die
alten Alltags-Routen mit RFC-8594-Headern:

| Route | Header | Nachfolger |
|---|---|---|
| `GET /api/v1/stations` | `Deprecation: true`, `Sunset`, `Link` | `/api/v1/decide` (für die Alltagsfrage; **nicht** als Stationslisten-Ersatz) |
| `GET /api/v1/day` | dto. | `/api/v1/decide` (Fenster „Heute später“) |
| `GET /api/v1/route/evaluate` | dto. | `/api/v1/decide` (`alternatives_nearby`) |

Analyse-Routen (`series`, `forecast`, `heatmap`, `selection`,
`collector/status`, `health`) bleiben bewusst unmarkiert — sie sind Analyse,
nicht Alltag.

**Einschränkung (Legacy-Audit 30.11.2026):** `/decide` liefert kein
`StationsResponse`. Die eigene GUI liest die Stationsliste und den Anker weiter
primär über `GET /api/v1/stations` (`AppShell.tsx`, `StationsPage.tsx`,
`SettingsPage.tsx`, `SystemPage.tsx`), ebenso `rp2/fallback_gui.py`. Der
`Sunset`-Termin (01.09.2027) ist damit an die GUI-Migration gebunden
([TODO](../planung/TODO.md)); solange sie offen ist, bleibt die Route in
Funktion — veraltet ist ihr Gebrauch für die Alltagsfrage, nicht die Route
selbst.

## Fehlercodes

Zusätzlich zu den bekannten Codes: `invalid_latest_by`, `invalid_mode`,
`invalid_home` (400, `/api/v1/decide`).

Die Codes stammen aus `app/data.py` bzw. `app/server.py`; die GUI zeigt sie
roh (`Code: …`), eine Übersetzungstabelle gibt es nicht mehr:

- polling_missing, polling_invalid
- influx_not_configured, influx_read_failed
- archive_not_configured, archive_incomplete
- insufficient_history, some_models_unavailable, model_not_available
- dependencies_missing, job_start_failed, job_failed
- selection_not_available, selection_failed
- collector_no_heartbeat, collector_check_failed
- too_many_points, invalid_query, not_found
- unknown_station (404), unknown_city (404), invalid_fuel, invalid_liters, invalid_price, invalid_tanked_at, invalid_consumption, invalid_speed, invalid_when, invalid_value_of_time, invalid_mode, invalid_detour (400)
- write_rate_limited (429, Schreib-Budget der Ledger-Endpunkte mit `Retry-After: 60`, B5)
- price_not_available (400 beim Fill), decide_failed, backtest_not_available
- episode_not_found (404), episodes_read_failed, set_intent_failed, record_fill_failed, settlement_failed, stats_summary_failed
- store_too_large (503), store_locked (503, Feedback-Store 5 s belegt — wiederholbar, B11), not_implemented (501)
- archive_corrupted (503 bei Schreibwegen, sonst 200 + Code im Body): Beleg-Archiv unlesbar/beschädigt — Decide/Overview/Summary/Fills-Summary liefern den Code mit Quarantäne- und Backup-Hinweis statt einer Teilbilanz; Schreibwege, deren Retention das Archiv fortsetzen müsste, scheitern wiederholbar, ohne den Bestand zu verändern (A21-B3.1)
- fill_not_found (404, `DELETE /api/v1/fills/{id}`), void_fill_failed (503), fills_read_failed
- invalid_tank (400, `/api/v1/decide` — Tankstand außerhalb 0–100 % bzw. 20–120 l bzw. 0–1500 km)
- profile_not_found (404), profile_limit (409), invalid_profile_name, invalid_time_value_eur_h, invalid_speed_kmh, invalid_tank_capacity_l (400, Profil-Endpunkte), profile_write_failed / profiles_read_failed / fills_summary_failed (503)
- unauthorized (403, nur `POST /api/v1/jobs/trigger` ohne oder mit falschem Bearer-Token)
- payload_too_large (413), invalid_json, invalid_request, server_error

Alle Endpunkte liefern `error_code` statt Exception-Text, nie Tokens. Unbekannte Stationen/Städte liefern 404 mit spezifischem Code (kein pauschales `invalid_query`).

**`detail` — die Ursache zum Code (O44, seit 0.49.1):** Antwortet
`GET /api/v1/decide` mit `{"error_code": "decide_failed"}`, trägt der Payload
zusätzlich `detail`: den bereinigten Klartext der unerwarteten Ursache
(`app/errors.public_detail`, höchstens 240 Zeichen, ohne absolute Pfade,
Tokens oder Stacktrace). Dieselbe Ursache steht im Serverlog
(`decide: fehlgeschlagen — …`). Die GUI zeigt sie als „Ursache:“ unter dem
Fehlercode — die Steuerung hängt weiter an `error_code`, `detail` ist
Diagnose für den Betreiber. Maschinenlesbare Alternative für Jobs:
`GET /api/v1/health → jobs.<job>.error_detail`.

## Beispiele

```bash
curl -s http://nas:1355/api/v1/health | jq
curl -s "http://nas:1355/api/v1/stations?fuel=e10&city=Frankfurt" | jq
curl -s "http://nas:1355/api/v1/heatmap?city=Frankfurt&fuel=e10&kind=probability&weeks=12&basis=hour" | jq
curl -s "http://nas:1355/api/v1/selection?fuel=e10&city=Frankfurt" | jq
curl -s http://nas:1355/api/v1/collector/status | jq
curl -s "http://nas:1355/api/v1/route/evaluate?city=Frankfurt&fuel=e10&detour_km=3&liters=40" | jq
curl -s -X POST http://nas:1355/api/v1/jobs/trigger -H "Authorization: Bearer <TANKAPP_WEBHOOK_TOKEN>" -H "Content-Type: application/json" -d '{"job":"models","watermark":1757584800}' | jq
```
