# Prüfstände der technischen Referenzen

> Stand: 01.01.2027 · App-Version 0.96.0

## Inhaltsverzeichnis

- [Nicht gegen die aktuelle Version geprüft](#nicht-gegen-die-aktuelle-version-geprüft)
- [Pflege](#pflege)

## Nicht gegen die aktuelle Version geprüft

Diese Dokumente behalten ihre ursprüngliche fachliche Stand-Zeile. Umzug,
Linkreparatur oder redaktionelle Neuordnung sind keine Vollabnahme gegen
0.90.0. Einzelne neuere Abschnitte können zusätzlich gekennzeichnet sein
(so die Legacy-Audit-Korrekturen vom 30.11.2026 in API, ANALYSE, MICROCOPY,
ENGINE, QUALITAET, BETRIEB und DATENWERKZEUGE: punktuelle Fehler korrigiert,
keine Vollabnahme; ebenso die mit „seit 0.83.0“ gekennzeichneten
Phase-0-Abschnitte in ANALYSE, API, DATENWERKZEUGE und BETRIEB
(Ledger-Schema 8) und die mit „seit 0.84.0“ gekennzeichneten Phase-1-Partien
in MICROCOPY und UI: UX-Konsistenz, Chart-Semantik, Belege & Bilanz — keine
Vollabnahme). Der Legacy-Audit-
Bericht ist ein datierter Stichtagsbericht zu 0.82.0 und wird nicht gegen
spätere Versionen nachgeführt. Mit 0.96.0 sind die Partien zu den drei
Antworten bei gesperrter Freigabe, zur Laborstruktur und zum Vokabular
„Freigabe-Stufe“/„Ereignis-P“ in MICROCOPY (§4b, §4d, §10 neu) und UI
(„Sechs ruhige Abschnitte“) ergänzt und dort mit „seit 0.96.0“ gekennzeichnet —
ebenfalls keine Vollabnahme dieser beiden Dokumente. `WORKER.md` ist auf
0.96.0 nachgezogen, weil sich nur die Versionskonstante des Workers ändert
(keine Verhaltensänderung).

| Dokument | Letzter angegebener Prüfstand |
|---|---|
| [0003-MODELL-UND-FREIGABE.md](../adr/0003-MODELL-UND-FREIGABE.md) | 0.70.0 |
| [ABARBEITUNG-BELEGE-KORRIDOR.md](../planung/ABARBEITUNG-BELEGE-KORRIDOR.md) | 0.90.0 |
| [ABARBEITUNG-RP2-FALLBACK.md](../planung/ABARBEITUNG-RP2-FALLBACK.md) | 0.90.0 |
| [AB-NIVEAU.md](../referenz/AB-NIVEAU.md) | 0.89.0 |
| [ANALYSE.md](../referenz/ANALYSE.md) | 0.80.0 |
| [API.md](../referenz/API.md) | 0.78.0 |
| [ARCHITEKTUR.md](../architektur/ARCHITEKTUR.md) | 0.65.0 |
| [BETRIEB.md](../betrieb/BETRIEB.md) | 0.78.0 |
| [CONTRIBUTING.md](../../CONTRIBUTING.md) | 0.59.1 |
| [DATENWERKZEUGE.md](../referenz/DATENWERKZEUGE.md) | 0.78.0 |
| [DOKUMENTATION.md](DOKUMENTATION.md) | 0.59.1 |
| [ENGINE.md](../referenz/ENGINE.md) | 0.67.0 |
| [INSTALL.md](../betrieb/INSTALL.md) | 0.78.0 |
| [KONZEPT.md](../produkt/KONZEPT.md) | 0.68.0 |
| [LEGACY-AUDIT-REPORT.md](../planung/LEGACY-AUDIT-REPORT.md) | 0.82.0 |
| [LEVEL-ENTKOPPLUNG.md](../referenz/LEVEL-ENTKOPPLUNG.md) | 0.89.0 |
| [MICROCOPY.md](../produkt/MICROCOPY.md) | 0.78.0 |
| [QS-PRUEFUNG-A21-B5-4.md](QS-PRUEFUNG-A21-B5-4.md) | 0.81.0 |
| [QUALITAET.md](QUALITAET.md) | 0.80.0 |
| [README.md](../adr/README.md) | 0.75.0 |
| [REGIME.md](../planung/REGIME.md) | 0.59.1 |
| [RP2.md](../betrieb/RP2.md) | 0.61.0 |
| [SPEICHER.md](../betrieb/SPEICHER.md) | 0.66.0 |
| [STATIONEN-TAUSCH.md](../betrieb/STATIONEN-TAUSCH.md) | 0.38.0 |
| [UI.md](../produkt/UI.md) | 0.81.0 |

## Pflege

Bei fachlicher Durchsicht Stand-Zeile und diese Tabelle gemeinsam aktualisieren.
`tests/test_ledger_drift.py` prüft beide Richtungen. Archiv und Release-Historie
sind bewusst historische Quellen und gehören nicht in diese Rückstandsliste.
