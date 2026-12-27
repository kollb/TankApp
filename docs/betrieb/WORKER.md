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

Token: `TANKAPP_WORKER_TOKEN` auf dem NAS setzen (mindestens 16 Zeichen),
sonst erzeugt der NAS beim ersten Worker-Kontakt einen Schlüssel unter
`runtime/worker/token` (Dateirechte 0600, parallel-sicher). Dieses
Fleet-Token dient nur der **Einschreibung**: Beim ersten Heartbeat stellt
der NAS dem Worker ein eigenes Credential aus (auf dem NAS nur der
SHA-256-Hash gespeichert; der Klartext steht einmal in der Heartbeat-
Antwort und der Worker speichert ihn in seiner Config). Danach verlangen
Poll, Bundle, Fortschritt und Import das **gebundene** Credential — die
`worker_id` leitet der NAS daraus ab, eine geleakte Einrichtungsdatei
allein kann also keine fremde Identität übernehmen. Ist ein `TANKAPP_READ_TOKEN`
gesetzt, hängen auch die Worker-Liste, die Einrichtungsdatei und lokal
abgelegte Binaries hinter diesem Schutz (GUI lädt dafür ein kurzlebiges
10-Minuten-Download-Ticket); die öffentlichen GitHub-Release-Assets
bleiben offen. Das Fleet-Token erneuert die GUI per „Worker-Token
erneuern“ (bestehende Worker behalten ihr Credential). Transport ist
HTTP im Heimnetz — wer den Pfad zum NAS über ein VPN/einen Reverse-Proxy
mit TLS führt, sollte das nutzen; Token und Updates reisen sonst im Klartext.

## Starten und Protokoll

Im Labor beim „Historie nachrechnen“ den Rechner wählen: „Lokal auf NAS“
(bisheriges Verhalten) oder „Auf <Hostname> rechnen“. Der NAS stellt den
Lauf in dieselbe Job-Datei wie einen lokalen Lauf; der Worker:

1. pollt (`GET /api/lab/worker/poll`) — die Zuweisung ist atomar, genau
   ein Worker bekommt einen Lauf; der NAS prüft dabei serverseitig die
   Worker-Version und stellt ein Sitzungs-Token aus, das alle weiteren
   Aufrufe dieses Versuchs vorlegen müssen (eine kopierte Config allein
   bekommt keinen zweiten Schreiber auf den Lauf);
2. lädt das Bundle (`GET /api/lab/replay/bundle`): Rohpreis-Zeitreihen
   inkl. Vorlauf, Engine-Konfiguration (`regimes` u. a.), Polling-Stand,
   ggf. Pause-Checkpoint, dazu Plan-Key und Hashes. Der Export entsteht
   einmal je Versuch und liegt als gz-Cache auf dem NAS — Wiederholungen
   (gleicher Versuch) lesen von dort, statt Influx erneut zu befragen;
3. rechnet in einem temporären Ordner mit der Prozesspool-Parallelität
   `cpu_count - 2` und meldet Fortschritt (`POST /api/lab/worker/progress`)
   in denselben Fortschritts-Stand, den die GUI liest;
4. lädt das Ergebnis (`POST /api/lab/replay/import`): Evidenz-Zeilen,
   Laufbericht und ggf. Checkpoint.

Der NAS fixiert beim ersten Bundle eines Versuchs die Soll-Hashes
(Bundle, Datensatz, Config, Polling-Stand, Engine) im Job-Zustand und
prüft den Import gegen **diese** Werte — nicht gegen Angaben des Workers.
Vor jedem Schreiben validiert er tief: Zuweisung + Sitzungs-Token,
`job_id`, Plan-Key, Schema-Hash, Bundle-Bindung, Ergebnis-Hash, jede
Evidenz-Zeile (Vertrag, Fenster, ID wird aus dem Inhalt nachgerechnet),
Checkpoint-Typen und -Fenster sowie den Laufbericht. Erst dann geht die
Evidenz als eine Transaktion unter Sperre in dieselbe idempotente Ablage
wie beim lokalen Replay; ein ungültiges Bundle wird komplett abgelehnt
(kein Teilimport). Dieselbe Lieferung darf der Worker nach einer
verlorenen Antwort unverändert wiederholen und bekommt die gespeicherte
Antwort zurück (kein Doppelabschluss). Die Kalibrierung danach bleibt
NAS-Arbeit; scheitert sie direkt am Import, holt sie der Scheduler nach.

## Pause, Fortsetzen, Versionen

Pause ist kooperativ wie lokal: Die GUI setzt `pausing`, der Worker liest
den Wunsch aus Heartbeat-/Progress-Antworten, rechnet den laufenden Tag
zu Ende und liefert Checkpoint + Evidenz als pausierten Import. Auf dem
NAS steht `paused`; „Fortsetzen“ stellt denselben Lauf erneut in die
Warteschlange, das Bundle trägt den Checkpoint mit, und der Worker setzt
ab dem Cursor fort. `Strg+C` am Worker heißt dasselbe (zweites `Strg+C`
beendet sofort). `SIGTERM` (Dienst-Stopp) und das Schließen des
Windows-Konsolenfensters übergeben den Stand ebenfalls noch an den NAS
und enden dann sauber.

Zählt ein Worker gar nicht mehr (Rechner aus, Prozess weg), verbucht der
NAS den Lauf nach 120 s ohne **Fortschritt** als `interrupted` — der
Heartbeat allein hält ihn nicht am Leben, weil er in einem eigenen Thread
läuft und eine hängende Rechnung sonst verdecken würde; ein Watchdog im
Scheduler schließt solche Läufe auch ohne GUI-Leser. `interrupted` ist
keine Sackgasse: „Fortsetzen“ greift den Checkpoint wie bei `paused`
auf (ohne Checkpoint beginnt der Lauf als frischer Versuch mit neuer
Identität). Ehrliche Grenze: Der Worker rechnet im temporären Ordner und
importiert erst am Segment-Ende (Tag-Checkpoint bei Pause oder Laufende).
Wird er mitten im Segment hart beendet, geht die Rechnung **seit dem
letzten Import** verloren und wird beim Fortsetzen wiederholt — die
bereits importierte Evidenz dedupliziert der NAS per Zeilen-ID.

Versionen: Beim Start und per Heartbeat prüft der Worker
`GET /api/lab/worker/version`. Die Untergrenze (`min_worker_version`,
Env `TANKAPP_WORKER_MIN_VERSION`) erzwingt aber der **NAS**: Poll und
Bundle verweigern einen zu alten (oder gar nicht gemeldeten) Worker mit
409 `worker_version_too_old`, statt sich auf dessen Selbstprüfung zu
verlassen. Die feinere Sicherung ist der Engine-Hash: Der NAS fixiert
ihn mit den übrigen Soll-Hashes im Job-Zustand, der Worker vergleicht
ihn mit seiner Engine und rechnet bei Abweichung nicht, sondern meldet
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
  idempotent und werden beim Fortsetzen nicht doppelt gezählt. Harte
  Beendigung **innerhalb** eines Segments verliert dessen Rechnung seit
  dem letzten Import (kein Teil-Import-Zwischenspeicher auf dem Client);
  sie wird beim Fortsetzen wiederholt. Segment-Teilimporte mit Outbox
  wären ein Ausbau, sind aber nicht gebaut.
- Das Binary ist nicht signiert (kein Code-Signing-Zertifikat im Heimnetz
  verfügbar): Die Prüfsumme (`.sha256` neben dem Release-Asset) ist der
  Integritätsanker, Windows SmartScreen kann einmalig nachfragen.
