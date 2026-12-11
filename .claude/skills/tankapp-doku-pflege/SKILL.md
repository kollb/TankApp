---
name: tankapp-doku-pflege
description: Legt TankApp-Dokumente an, verschiebt, benennt um oder archiviert sie und zieht Index, Stand-Zeilen, Anker, PRUEFSTAENDE und Codeverweise nach. Wenn der Nutzer Dokumentation ändern, eine Datei in docs/ anlegen, Links reparieren, einen Prüfbericht archivieren oder die Doku-Struktur aufräumen will, diesen Ablauf laden.
---

# TankApp-Dokumentationspflege (Verweis)

> Stand: 11.12.2026

Die verbindlichen Arbeitsregeln stehen in
[AGENTS.md](../../../AGENTS.md). Der vollständige Ablauf liegt an genau
einer Stelle; lies ihn vor dem ersten Schritt:

[.agents/skills/tankapp-doku-pflege/SKILL.md](../../../.agents/skills/tankapp-doku-pflege/SKILL.md)

Kurz: ein Ort, ein Index; Stand-Zeile und Inhaltsverzeichnis im Kopf;
Abweichungen von der App-Version in
[docs/entwicklung/PRUEFSTAENDE.md](../../../docs/entwicklung/PRUEFSTAENDE.md)
eintragen; danach `tests/test_operations.py` und
`tests/test_ledger_drift.py` laufen lassen.
