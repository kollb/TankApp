---
name: tankapp-release
description: Führt ein TankApp-App-Release von der Versionsanhebung bis zum Push aus — SemVer in app/version.py, Changelog-Eintrag in docs/releases/CHANGELOG.md, betroffene Stand-Zeilen und Prüfstände, frisches rp2-Bundle, vollständiger CI-Spiegel, Commit und Push. Wenn der Nutzer ein Release, eine neue Version, einen Changelog-Eintrag oder „fertig zum Ausliefern“ verlangt, diesen Ablauf laden.
---

# TankApp-Release

> Stand: 11.12.2026 · Verbindliche Regeln:
> [AGENTS.md](../../../AGENTS.md)

Ein Release ist eine Auslieferung der App, keine Dokumentationsrunde.
Reine Text-, Link- oder Formatänderungen bleiben redaktionell: keine
Versionsanhebung, kein Changelog-Eintrag.

## 1. Umfang festlegen

1. `git status` und `git log --oneline` lesen. Nur committete, geprüfte
   Änderungen sind Release-Inhalt.
2. Versionsstufe nach [Changelog](../../../docs/releases/CHANGELOG.md)
   bestimmen: P0 (falsche oder fehlende Nutzerdaten), P1 (Verträge,
   Datenqualität, Betrieb), P2 (Komfort). SemVer: Breaking = Major,
   neue Funktion = Minor, Korrektur = Patch.
3. Prüfen, ob der Stand schon released ist: `VERSION` in
   `app/version.py` und die oberste `## [x.y.z]`-Zeile im Changelog
   nennen den letzten Release.

## 2. Version und Changelog

1. `app/version.py`: `VERSION` auf die neue Zahl setzen — die einzige
   Stelle. `BUILD_COMMIT` bleibt unverändert.
2. `docs/releases/CHANGELOG.md`: direkt nach dem Intro einen Block
   `## [x.y.z] – JJJJ-MM-TT` einfügen (Halbgeviertstrich `–`, ISO-Datum),
   mit kurzem Fett-Titel und Aufzählung je Priorität. Jeder Punkt nennt
   Ursache, Behebung und die betroffene Referenz als Link.
3. Nichts behaupten, was nicht belegt ist: Softwaretests sind weder
   Modellgüte noch Geräteabnahme.

## 3. Stand-Zeilen und Prüfstände

`tests/test_ledger_drift.py` erzwingt: die Stand-Zeilen von
`docs/planung/TODO.md`, `docs/planung/LUECKEN.md` und `README.md`
nennen die App-Version; alle abweichenden Doku-Stand-Zeilen stehen in
`docs/entwicklung/PRUEFSTAENDE.md`. Nach der Anhebung zuerst laufen
lassen und jede gemeldete Zeile wahrheitsgemäß nachziehen:

```bash
python -m pytest -q tests/test_ledger_drift.py
```

Nicht geprüfte Referenzen behalten ihre alte Stand-Zeile und bleiben in
der Tabelle; eine neue Version ist keine Vollabnahme.

## 4. Web-Bundle

Nur wenn `web/` geändert wurde:

```bash
npm --prefix web run build:rp2
```

`rp2/dist/` mitcommitten, sonst wird die CI rot — der Pi deployt per
`git pull` und liefert genau dieses Bundle aus.

## 5. Vollständiger CI-Spiegel

Die Sequenz aus `AGENTS.md` („Prüfungen vor Commit/Push“) komplett
fahren: Ruff Check und Format, gesamte pytest-Suite, Web-Unit-Tests,
Web-Build, beide Browser-Suiten. Rot heißt beheben, nicht pushen.

## 6. Commit und Push

1. `app/version.py` und `docs/releases/CHANGELOG.md` gehören in
   denselben Commit, z. B. `release 0.90.0: <Kurztitel>`.
2. Auf den Arbeitsbranch pushen. Kein Force-Push, kein Push auf `main`.
3. Ehrlich abschließen: Version, Commit-Hash, tatsächlicher Push-Status,
   gefahrene Prüfungen, offene Grenzen. Kein „fertig“, wo nur
   Softwaretests grün sind.

## Fehlerfälle

- **CI rot nach dem Push:** sofort beheben, nicht durch weitere Pushes
  „testen“.
- **Version doppelt angehoben:** `VERSION` und oberste Changelog-Zeile
  gegeneinander prüfen — es gibt nur eine Wahrheit.
- **Kein Release gewünscht:** Änderungen redaktionell committen,
  `VERSION` und Changelog bleiben unangetastet.
