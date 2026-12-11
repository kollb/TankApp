---
name: tankapp-doku-pflege
description: Legt TankApp-Dokumente an, verschiebt, benennt um oder archiviert sie und zieht Index, Stand-Zeilen, Anker, PRUEFSTAENDE und Codeverweise nach. Wenn der Nutzer Dokumentation ändern, eine Datei in docs/ anlegen, Links reparieren, einen Prüfbericht archivieren oder die Doku-Struktur aufräumen will, diesen Ablauf laden.
---

# TankApp-Dokumentationspflege

> Stand: 11.12.2026 · Verbindliche Regeln:
> [AGENTS.md](../../../AGENTS.md)

Es gilt „ein Ort, ein Index“: Fachliches liegt thematisch in `docs/`,
`docs/README.md` ist der einzige Gesamtindex. Im Root bleiben nur
`README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `CLAUDE.md`, die
Agent-Skills und technisch erforderliche Dateien.

## Neue Datei

1. Passenden Ordner wählen (`betrieb/`, `referenz/`, `produkt/`, …);
   Dateiname in ASCII-Großbuchstaben, z. B. `NEUE-REFERENZ.md`.
2. Kopf: `# Titel`, `> Stand: TT.MM.JJJJ · App-Version **x.y.z**`
   (nur behaupten, was geprüft ist), `## Inhaltsverzeichnis`.
3. Zeile in `docs/README.md` mit Zuständigkeit in einem Satz.
4. Ist die Stand-Zeile nicht die aktuelle App-Version, gehört die Datei
   zusätzlich in die Tabelle von `docs/entwicklung/PRUEFSTAENDE.md`.

## Verschieben oder umbenennen

1. Nach altem Pfad **und** Anker suchen — in `docs/`, `README.md`,
   `CONTRIBUTING.md`, `AGENTS.md`, CLI-Hilfen, Fehlermeldungen,
   Kommentaren, Tests und `ops/`.
2. Links reparieren; Anker folgen der Überschrift. Historische
   Messwerte werden nicht auf den heutigen Stand „umgeschrieben“.
3. Prüfen:

```bash
python -m pytest -q tests/test_operations.py tests/test_ledger_drift.py
```

## Archivieren

1. Nach `docs/archiv/` verschieben; Kopfzeile „Historischer
   Prüfbericht“, Stand und Nachfolger (`../planung/TODO.md`) nennen.
2. Eintrag in `docs/archiv/README.md` ergänzen.
3. Verweise auf den Nachfolger umbiegen, nicht still löschen.

## Pflege der Planungsdateien

- `docs/planung/TODO.md`: nur offene, jetzt ausführbare Aufgaben mit
  stabiler ID, `**Abnahme:**`, `P0/P1/P2` und Checkbox.
- `docs/planung/LUECKEN.md`: vier feste Abschnitte; Betriebsnachweis
  und bewusste Grenzen mit Begründung.
- `docs/releases/CHANGELOG.md`: nur mit einem Release; redaktionelle
  Änderungen sind kein Release.

## Grenzen

`tests/test_operations.py` prüft lokale Links und Anker,
`tests/test_ledger_drift.py` Stand-Zeilen, Index und Root-Reinheit.
Beide laufen in der Python-Suite mit. Rot heißt: ein Verweis fehlt —
nicht „Test zu streng“.
