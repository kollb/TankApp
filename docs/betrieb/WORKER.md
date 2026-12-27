# Externer Rechen-Worker — Replay auf dem eigenen Rechner rechnen

Stand: 27.12.2026 · App-Version 0.94.0. Der Worker nimmt dem NAS das
„Historie nachrechnen“ ab, ohne dass auf dem Zielrechner ein Repo, Python
oder Docker nötig wäre. Grundlage:

- NAS: Worker-Registry/Auth `app/worker_registry.py`, Remote-Anteile in
  `app/replay_job.py`, Endpunkte in `app/server.py` (Liste in
  [API.md](../referenz/API.md)).
- Client: `worker/tankapp_worker.py`, gebaut per PyInstaller zu *einer*
  Datei (`.github/workflows/worker.yml`).
- GUI: Labor → „Gate-Status & Pipeline“ (Status, Rechner-Auswahl,
  Downloads).

## Inhaltsverzeichnis

- [Einrichten (einmalig)](#einrichten-einmalig)
- [Starten und Protokoll](#starten-und-protokoll)
- [Pause, Fortsetzen, Versionen](#pause-fortsetzen-versionen)
- [Grenzen](#grenzen)

## Einrichten (einmalig)

1. In der TankApp-GUI im Labor „Worker für Windows (.exe)“ oder „Worker
   für Linux“ laden — je nach Rechner. Die Dateien kommen aus dem
   GitHub-Release; wer sie selbst ablegt, legt sie unter
   `data/runtime/worker-downloads/` auf dem NAS ab, dann liefert der NAS
   sie direkt aus.
2. „Einrichtungsdatei (NAS-URL + Token)“ laden und die
   `tankapp-worker.json` **neben die .exe/das Binary** legen. Sie enthält
   das Worker-Token — nur auf dem eigenen Rechner ablegen, nicht teilen.
   Alternativ startet das Programm ohne Datei und fragt NAS-URL + Token
   interaktiv ab (Doppelklick auf die `.exe` genügt; gespeichert wird
   `tankapp-worker.json` neben dem Programm).
3. Programm starten. Es meldet sich („Hallo, ich bin frei, N Kerne“):
   Herzschlag alle 10 s mit Hostname, OS und Kernzahl. In der GUI
   erscheint der Worker grün: „Worker verbunden: <Hostname> · <N> Kerne“
   (N = Kerne − 2, mindestens 1 — zwei Kerne bleiben für den Menschen vor
   der Maschine).

Token: `TANKAPP_WORKER_TOKEN` auf dem NAS setzen, sonst erzeugt der NAS
beim ersten Worker-Kontakt einen Schlüssel unter
`runtime/worker/token` (Dateirechte 0600). Alle Worker-Endpunkte
verlangen `Authorization: Bearer <token>`; die GUI-Liste und die
Downloads sind die einzigen offenen Seiten und enthalten kein Geheimnis.

## Starten und Protokoll

Im Labor beim „Historie nachrechnen“ den Rechner wählen: „Lokal auf NAS“
(bisheriges Verhalten) oder „Auf <Hostname> rechnen“. Der NAS stellt den
Lauf in dieselbe Job-Datei wie einen lokalen Lauf; der Worker:

1. pollt (`GET /api/lab/worker/poll`) — die Zuweisung ist atomar, genau
   ein Worker bekommt einen Lauf;
2. lädt das Bundle (`GET /api/lab/replay/bundle`): Rohpreis-Zeitreihen
   inkl. Vorlauf, Engine-Konfiguration (`regimes` u. a.), Polling-Stand,
   ggf. Pause-Checkpoint, dazu Plan-Key und Hashes;
3. rechnet in einem temporären Ordner mit der Prozesspool-Parallelität
   `cpu_count - 2` und meldet Fortschritt (`POST /api/lab/worker/progress`)
   in denselben Fortschritts-Stand, den die GUI liest;
4. lädt das Ergebnis (`POST /api/lab/replay/import`): Evidenz-Zeilen,
   Laufbericht und ggf. Checkpoint.

Der NAS prüft vor jedem Schreiben: Zuweisung (dieser Worker?), `job_id`,
Plan-Key, Schema-Hash, Engine-Stand und Ergebnis-Hash. Erst dann geht die
Evidenz über dieselbe idempotente Ablage wie beim lokalen Replay in den
Ledger; ein ungültiges Bundle wird komplett abgelehnt (kein Teilimport).
Die Kalibrierung danach bleibt NAS-Arbeit.

## Pause, Fortsetzen, Versionen

Pause ist kooperativ wie lokal: Die GUI setzt `pausing`, der Worker liest
den Wunsch aus Heartbeat-/Progress-Antworten, rechnet den laufenden Tag
zu Ende und liefert Checkpoint + Evidenz als pausierten Import. Auf dem
NAS steht `paused`; „Fortsetzen“ stellt denselben Lauf erneut in die
Warteschlange, das Bundle trägt den Checkpoint mit, und der Worker setzt
ab dem Cursor fort. `Strg+C` am Worker heißt dasselbe (zweites `Strg+C`
beendet sofort; höchstens der laufende Tag geht dann verloren, der NAS
verbucht den Lauf nach 120 s ohne Lebenszeichen ehrlich als unterbrochen).

Versionen: Beim Start und per Heartbeat prüft der Worker
`GET /api/lab/worker/version`. Ist er älter als `min_worker_version`
(Env `TANKAPP_WORKER_MIN_VERSION`), verweigert der NAS die Vergabe. Die
feinere Sicherung ist der Engine-Hash im Bundle: Stimmen NAS- und
Worker-Engine nicht überein, rechnet der Worker nicht, sondern meldet
den Lauf als fehlgeschlagen (mit `--auto-update` lädt er vorher eine
neuere, prüfsummen-geprüfte Binary und startet neu). Download-Adressen
und Prüfsummen kommen aus `TANKAPP_WORKER_{DOWNLOAD_URL,REPO,SHA256}_*`
bzw. den `latest/download`-Release-Assets des Repos.

## Grenzen

- Der Worker rechnet **nur** Replay-Tage. Er liefert Evidenz an den NAS;
  er veröffentlicht keine Prognosen, keine Belege, keine Wallet-Zahlen.
- Er führt auf dem Client **nichts persistent** aus: temporärer
  Arbeitsordner, danach gelöscht. Lokal bleibt nur die
  `tankapp-worker.json` neben dem Programm.
- Ein abgebrochener Worker (Rechner aus, Programm zu) unterbricht den
  Lauf nach der Stale-Frist; bereits importierte Segmente (Pause) sind
  idempotent und werden beim Fortsetzen nicht doppelt gezählt, ein hart
  beendeter Tag ist verloren und wird nachgerechnet.
- Das Binary ist nicht signiert (kein Code-Signing-Zertifikat im Heimnetz
  verfügbar): Die Prüfsumme (`.sha256` neben dem Release-Asset) ist der
  Integritätsanker, Windows SmartScreen kann einmalig nachfragen.
