# Externer Rechen-Worker — Replay auf dem eigenen Rechner rechnen

Stand: 01.01.2027 · App-Version 0.96.0. Der Worker nimmt dem NAS das
„Historie nachrechnen“ ab, ohne dass auf dem Zielrechner ein Repo, Python
oder Docker nötig wäre. Grundlage:

- NAS: Worker-Registry/Auth `app/worker_registry.py`, Remote-Anteile in
  `app/replay_job.py`, Endpunkte in `app/server.py` (Liste in
  [API.md](../referenz/API.md)).
- Client: `worker/tankapp_worker.py`, gebaut per PyInstaller zu *einer*
  Datei (`.github/workflows/worker.yml`).
- GUI: Labor → „Freigabe-Stufe, Stichprobe & Aktionen“ (Status, Rechner-Auswahl,
  Downloads).

## Inhaltsverzeichnis

- [Einrichten (einmalig)](#einrichten-einmalig)
- [Startanleitung Windows (.exe)](#startanleitung-windows-exe)
- [Startanleitung Linux](#startanleitung-linux)
- [Erster Offload in der GUI](#erster-offload-in-der-gui)
- [Fehlerhilfe](#fehlerhilfe)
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

## Startanleitung Windows (.exe)

Einmalig auf dem Windows-Rechner (z. B. dem Ryzen-PC):

1. TankApp-GUI im Browser öffnen: `http://<NAS-IP>:1355` — die Adresse
   merken, sie wandert in die Einrichtungsdatei (NAS muss mit
   Hintergrundjobs laufen, sonst bleiben die Labor-Knöpfe grau; das
   Docker-Image tut das per Default).
2. **Labor** → Karte **„Freigabe-Stufe, Stichprobe & Aktionen"** → Zeile
   **„Rechner einrichten:"** → **„Worker für Windows (.exe)"** klicken.
3. Ebendort **„Einrichtungsdatei (NAS-URL + Token)"** klicken. Beide
   Dateien landen in `Downloads`.
4. Eigenen Ordner anlegen und beide Dateien hineinverschieben
   (PowerShell):
   ```powershell
   mkdir $env:USERPROFILE\Desktop\TankAppWorker
   Move-Item $env:USERPROFILE\Downloads\tankapp-worker.exe, $env:USERPROFILE\Downloads\tankapp-worker.json $env:USERPROFILE\Desktop\TankAppWorker\
   explorer $env:USERPROFILE\Desktop\TankAppWorker
   ```
   `.exe` und `.json` gehören in **denselben** Ordner — und nicht nach
   `C:\Program Files` (dort darf das Programm die Config nicht schreiben
   und bricht mit erklärter Meldung ab). Die JSON enthält das Token:
   nur auf dem eigenen Rechner ablegen, nicht teilen.
5. `tankapp-worker.exe` per **Doppelklick** starten. Beim ersten Start
   kann das Fenster einige Sekunden schwarz bleiben (das Binary entpackt
   sich) — nicht mehrfach klicken. Fragt Windows („Windows hat Ihren PC
   geschützt", das Binary ist unsigniert): **„Weitere Informationen" →
   „Trotzdem ausführen"**.
6. Erfolgskontrolle im Konsolenfenster: `[Verbunden] NAS erreichbar ·
   Bereit (<N> Kerne) · <PC-Name>`. In der GUI erscheint nach wenigen
   Sekunden der Chip „Worker verbunden: \<PC-Name\> · \<N\> Kerne"
   (N = Threads − 2, mindestens 1).
7. **Alltag:** Das Konsolenfenster offen lassen — es *ist* der Worker.
   Optional Autostart: `Win+R` → `shell:startup` → Verknüpfung auf die
   exe dort ablegen. Beenden: `Strg+C` (zweites `Strg+C` beendet sofort)
   oder Fenster schließen — der Stand geht in beiden Fällen an den NAS.
8. **Spätere Updates:** Worker-Fenster schließen → neue exe aus der GUI
   in denselben Ordner laden, alte ersetzen → **JSON behalten** → neu
   starten. Die neue exe nicht als zweite Kopie (z. B. „(1)") parallel
   starten — das erzeugt einen zweiten, fremden Worker.

## Startanleitung Linux

Einmalig auf dem Linux-Rechner (z. B. dem Fujitsu Lifebook):

1. GUI wie oben öffnen, **„Worker für Linux"** + Einrichtungsdatei laden
   (beide Dateien landen in `~/Downloads`).
2. Im Terminal einrichten und starten:
   ```bash
   mkdir -p ~/tankapp-worker
   mv ~/Downloads/tankapp-worker ~/Downloads/tankapp-worker.json ~/tankapp-worker/
   cd ~/tankapp-worker
   chmod +x tankapp-worker
   ./tankapp-worker --version    # muss "tankapp-worker 0.96.0" zeigen
   ./tankapp-worker              # läuft im Terminal; Strg+C = Stand übergeben + Pause
   ```
   Das Binary ist ab **Ubuntu 22.04 / Debian 12** (glibc ≥ 2.35) lauffähig;
   ältere Systeme melden beim `--version`-Check eine fehlende
   `GLIBC_2.x`-Version (siehe Fehlerhilfe).
3. **Alltag ohne offenes Terminal** (empfohlen) — als Nutzer-Dienst mit
   Autostart:
   ```bash
   mkdir -p ~/.config/systemd/user
   cat > ~/.config/systemd/user/tankapp-worker.service <<'EOF'
   [Unit]
   Description=TankApp Rechen-Worker
   After=network-online.target

   [Service]
   WorkingDirectory=%h/tankapp-worker
   ExecStart=%h/tankapp-worker/tankapp-worker
   Restart=on-failure

   [Install]
   WantedBy=default.target
   EOF
   systemctl --user daemon-reload
   systemctl --user enable --now tankapp-worker.service
   loginctl enable-linger $USER            # startet auch ohne Bildschirm-Anmeldung
   journalctl --user -u tankapp-worker.service -f   # Live-Protokoll (Strg+C beendet nur die Anzeige)
   ```
   Entweder Dienst **oder** Terminal — nicht beides gleichzeitig.
   Stoppen mit `systemctl --user stop tankapp-worker.service` übergibt
   den Stand sauber an den NAS (SIGTERM-Pfad).

## Erster Offload in der GUI

1. GUI → **Labor** → Karte **„Freigabe-Stufe, Stichprobe & Aktionen"**.
2. Warten, bis der Chip „Worker verbunden: \<Hostname\> · \<N\> Kerne"
   erscheint (sonst: am Rechner die Konsole prüfen, siehe Fehlerhilfe).
   Ohne Worker steht dort ehrlich „Kein Rechen-PC verbunden — … läuft
   lokal auf dem NAS".
3. Bei **„Historie nachrechnen"** das Dropdown **„Rechner"** auf
   **„Auf \<Hostname\> rechnen (N Kerne)"** stellen.
4. Button **„Historie nachrechnen (seit 01.07.2026)"** klicken (das
   Datum ist der aktuell eingebaute Startpunkt).
5. Ablauf: Notiz „Replay an \<Hostname\> übergeben", Fortschrittsbalken
   oben, am Worker-Chip „· rechnet gerade" und die Zeile „Rechnet auf
   \<Hostname\>", in der Worker-Konsole `[Job] Tag x/y …`. **Pause** per
   Knopf (der Tag wird zu Ende gerechnet, dann „Fortsetzen"). Geht der
   Rechner mitten im Lauf verloren, meldet die GUI nach kurzer Zeit
   „unterbrochen" mit gesichertem Stand — „Fortsetzen" greift ihn wieder
   auf. Nach dem Lauf macht die Kalibrierung der NAS selbst.

## Fehlerhilfe

| Symptom | Ursache & Lösung |
|---|---|
| Fenster schließt sofort, Meldung nicht lesbar (Windows) | Konsole öffnen: `cd $env:USERPROFILE\Desktop\TankAppWorker` und `.\tankapp-worker.exe` — die Meldung bleibt in der Konsole stehen. (Bei echtem Fehlercode hält das Doppelklick-Fenster seit 0.95.0 ohnehin an.) |
| „Token abgelehnt (401)" | Worker beenden → `tankapp-worker.json` im Programm-Ordner **löschen** → Einrichtungsdatei aus der GUI frisch laden, danebenlegen → neu starten. Nur das Token in der alten Datei zu ersetzen reicht nicht (alte `worker_id` bleibt sonst abgewiesen). |
| Endlosschleife „NAS nicht erreichbar" | JSON öffnen: `nas_url` muss mit `http://` beginnen und exakt die IP **mit Port 1355** der GUI-Adresse sein (kein `https`, kein Text davor). Wird die URL interaktiv erfragt, ergänzt der Worker fehlendes `http://` selbst und fragt Leereingaben erneut ab. |
| Linux: `GLIBC_2.x not found` | `ldd --version \| head -1` notieren und dem Maintainer melden — das Binary braucht mindestens Ubuntu 22.04/Debian 12. Kein Fehler am Rechner. |
| „Engine-Stand alt" / „Version zu alt" im Worker | Neue Version aus der GUI laden: Worker **beenden**, exe im Ordner ersetzen, **JSON behalten**, neu starten. |
| Worker in der GUI nicht sichtbar | Läuft das Konsolenfenster/der Dienst? Erreicht der Rechner den NAS unter der `nas_url` (Browser-Test mit der IP:1355)? Erscheint der Chip erst nach ~10–20 s (Listen-Takt)? |
| Zwei gleiche Hostnamen in der GUI | Eine zweite Kopie der exe (z. B. aus `Downloads`) wurde parallel gestartet oder mit eigener JSON. Nur **eine** Kopie pro Rechner laufen lassen; die fremde beenden und ihre JSON mitlöschen. |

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
neuere, prüfsummen-geprüfte Binary und startet neu — die Prüfsummen
liefert die NAS-Umgebung, ohne sie wird nichts ersetzt, s.
[Release ausliefern](#release-ausliefern-maintainer)). Download-Adressen
und Prüfsummen kommen aus `TANKAPP_WORKER_{DOWNLOAD_URL,REPO,SHA256}_*`
bzw. den `latest/download`-Release-Assets des Repos.

## Release ausliefern (Maintainer)

Die GUI-Downloads zeigen auf die Assets des jeweils letzten
GitHub-Releases (`releases/latest/download`). Damit die Links nicht auf
eine 404-Seite laufen, **vor dem Bekanntgeben der neuen Version ein
Release publishen**:

1. Tag `v<Version>` auf dem Release-Commit erstellen und pushen
   (z. B. `git tag v0.95.0 && git push origin v0.95.0`) **oder** im
   GitHub-UI ein Release zu diesem Tag veröffentlichen.
2. Der Workflow `Worker-Binary bauen` baut dann `.exe` + Linux-Binary
   (inkl. Selbsttest-Smoke, s. u.) und hängt beide Dateien samt
   `.sha256` an das Release. Prüfen: `gh release view v<Version>`.
3. Optional, für Auto-Update der Worker: die Prüfsummen der beiden
   Assets als `TANKAPP_WORKER_SHA256_WINDOWS` / `TANKAPP_WORKER_SHA256_LINUX`
   in der NAS-Umgebung setzen. Ohne diese Werte lädt ein Worker auch mit
   `--auto-update` **keine** neue Binary herunter (ehrlich abgewiesen:
   „Keine Prüfsumme bekannt") — das manuelle Neuladen aus der GUI bleibt
   dann der Weg. Download-Ziele lassen sich per
   `TANKAPP_WORKER_DOWNLOAD_URL_*` / `TANKAPP_WORKER_REPO` überschreiben.
4. Alternativ (ohne Release): Binaries unter `data/runtime/worker-downloads/`
   auf dem NAS ablegen (`tankapp-worker.exe`, `tankapp-worker`) — der NAS
   liefert sie dann direkt aus (hinter Read-Token/Ticket) statt zu
   GitHub umzuleiten.

Der Linux-Binary entsteht auf `ubuntu-22.04` (glibc 2.35 als Untergrenze).
Der CI-Smoke fährt zusätzlich `--selftest` im gebauten Binary (Zeitzone,
Engine-Import, Feiertage, Spawn-Pool) und vergleicht dessen Engine-Hash
mit dem Repo-Stand — so fallen Windows-spezifische Stolpersteine
(CRLF-Zeilenenden, fehlende `tzdata`-Daten, Spawn-Start) schon beim Bau auf.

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
- Das Linux-Binary braucht glibc ≥ 2.35 (Ubuntu 22.04/Debian 12+) und
  einmalig `chmod +x`; als onefile-Binary entpackt es sich nach `/tmp` —
  auf einem System mit `noexec`-`/tmp` startet es nicht (dann `TMPDIR`
  auf einen ausführbaren Ordner zeigen lassen).
