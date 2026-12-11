---
name: tankapp-release
description: Führt ein TankApp-App-Release von der Versionsanhebung bis zum Push aus — SemVer in app/version.py, Changelog-Eintrag in docs/releases/CHANGELOG.md, betroffene Stand-Zeilen und Prüfstände, frisches rp2-Bundle, vollständiger CI-Spiegel, Commit und Push. Wenn der Nutzer ein Release, eine neue Version, einen Changelog-Eintrag oder „fertig zum Ausliefern“ verlangt, diesen Ablauf laden.
---

# TankApp-Release (Verweis)

> Stand: 11.12.2026

Die verbindlichen Arbeitsregeln stehen in
[AGENTS.md](../../../AGENTS.md). Der vollständige Ablauf liegt an genau
einer Stelle; lies ihn vor dem ersten Schritt:

[.agents/skills/tankapp-release/SKILL.md](../../../.agents/skills/tankapp-release/SKILL.md)

Kurz: Version in `app/version.py`, Changelog-Block, Stand-Zeilen über
`tests/test_ledger_drift.py`, bei Web-Änderungen `rp2/dist/` neu bauen,
kompletter CI-Spiegel, Commit und Push auf den Arbeitsbranch. Kein
„fertig“, wo nur Softwaretests grün sind.
