"""Dual-Ledger Feedback & Episode Tracking for TankPuls (Konzept §5.2, §5.4, §5.5).

Trennt strikt:
  1. Advice-Ledger  (Modell-Qualität, kein Nutzer-Input nötig):
     Snapshots kollabiert (30-min-Regel), Auto-Settlement nach Fensterende (Brier, Trefferquote).
  2. Wallet-Ledger  (Persönliche Tank-Bilanz, Nutzer meldet Füllung):
     Fills werden offener Episode zugeordnet (Slack-Matching), persönliche €-Ersparnis.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import math
import os
import random
import tempfile
import threading
import time
import uuid
from collections import Counter, OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from polling_plan import atomic_json, collector_lock
from .data import PRICE_PLAUSIBLE_MAX, PRICE_PLAUSIBLE_MIN, metadata
from .gate_context import (
    GATE_CONTRACT_FIELDS,
    GATE_EARLY_MIN_N,
    GATE_FULL_MIN_N,
    POOLING_POLICY,
    STATISTICAL_CONTRACT_VERSION,
    UNKNOWN,
    describe_gate_context,
    gate_context_key,
    gate_stage,
    gate_stage_label,
    normalize_gate_context,
    same_gate_context,
)
from .decision_event import (
    CARRY_MINUTES,
    event_outcome,
    event_station,
    event_window,
    observation_price,
    price_at,
    shadow_view,
    window_minimum,
)
from .outcomes import outcome_credit
from .route import net_economics
from engine.personalization import hourly_profile, weekday_profile

UTC = dt.timezone.utc

try:
    from zoneinfo import ZoneInfo

    BERLIN_TZ = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover
    BERLIN_TZ = UTC

FUELS = {"e10", "e5", "diesel"}
# Füllungs-Validierung (§11.2, Prüfstand §3.1): ein Beleg außerhalb dieser
# Grenzen ist kein Messwert, sondern Eingabemüll — 4xx statt still verbuchen.
MIN_LITERS = 5.0
MAX_LITERS = 100.0
# O35: dieselben Grenzen wie der Trainings- und der Live-Pfad — eine Quelle
# (``app/data.py``), drei Aliasse. Ein Beleg außerhalb dieser Grenzen ist
# kein Messwert, ein Live-Wert außerhalb ist kein Preis.
MIN_PRICE_PAID = PRICE_PLAUSIBLE_MIN
MAX_PRICE_PAID = PRICE_PLAUSIBLE_MAX
# Feedback-Store-Grenze: darüber wird nicht mehr still geleert, sondern
# explizit ``store_too_large`` gemeldet (Prüfstand §3.5). Rotation 90 Tage
# verhindert, dass der Store überhaupt dort ankommt.
FEEDBACK_MAX_BYTES = 10_000_000
FEEDBACK_RETENTION_DAYS = 90
# B5: Plausibilitätsfenster für ``tanked_at`` — eine Beleg-Zeit darf wenige
# Minuten in der Zukunft liegen (Uhrversatz), aber nie weiter zurück als die
# Retention (älter wäre beim nächsten Retention-Lauf sofort archiviert).
TANKED_AT_FUTURE_GRACE_MINUTES = 15
# B5: Freitext-Caps. ``station_name``/``source`` sind Anzeige-Metadaten, keine
# Fachdaten — ein defekter Client darf das Ledger nicht mit Riesen-Zeilen
# füllen (das 100-kB-Body-Cap schützt nicht gegen viele mittelgroße Strings).
MAX_STATION_NAME_CHARS = 120
MAX_SOURCE_CHARS = 40

# B2: Schema-Version des Feedback-Stores. Ohne Versionsfeld bricht die nächste
# Feldänderung Altbestände **still** (alte store.json, neuer Code — fehlende
# Schlüssel führen zu leeren Bilanzen statt zu einem Fehler). Regel ab jetzt:
#   1 = Ursprungsfassung (0.10–0.12, Datei ohne ``schema_version``)
#   2 = A3-Felder als feste Sammlungen (``audit``, ``voided`` je Beleg)
#   3 = Ablehnungsgrund am Snapshot (``decline_reason``): Das Tagebuch nennt je
#       „keine Empfehlung“ den Grund der Tabelle; eine bestätigte Ablehnung
#       bleibt eine Zeile. Eine Bestätigung schreibt den Store nicht neu — sie
#       ist keine neue Entscheidung (siehe ``record_snapshot``).
#   4 = O1: Tankuhrzeit je Beleg samt Herkunft (``clock_hour`` aus ``tanked_at``
#       in Europe/Berlin, ``clock_hour_source``). Altbestände werden nicht
#       still umgeschrieben: Die Migration rekonstruiert die Stunde aus dem
#       gespeicherten Zeitstempel und kennzeichnet sie als ``abgeleitet``;
#       Belege ohne Zeitstempel bleiben bei 12 Uhr und tragen ``default``.
#   5 = O5/O17: Herkunft der P-Schätzung je Snapshot (``p_source``:
#       ``verteilung``|``basisrate``|``keine``) und Herkunft des Belegpreises
#       (``price_source``: ``live``|``manuell``|``prognose``|``nowcast``).
#       Altbestände werden rekonstruiert und gekennzeichnet, nicht
#       umgeschrieben: Snapshots mit gespeicherter Verteilungs-P gelten als
#       ``verteilung``, Snapshots nur mit ``p_correct`` als ``basisrate``
#       (der alte Fallback); Ein-Tipp-Belege (``source == "prompt"``) aus der
#       Zeit des gebuchten Prognose-Medians gelten als ``prognose``.
#   6 = O8/O9/O43: striktes Fenster vs. Kulanz je Beleg (``settled``),
#       reproduzierbare Woanders-Nettoökonomie samt Distanz-Herkunft und eine
#       serverzeitliche Uhrzeit (``clock_hour_source: server``), wenn kein
#       Belegzeitstempel vorliegt.
#   7 = B2: technischer Forecast-Zustand je Advice-Snapshot
#       (``forecast_calibration_state``: ``raw``|``pit_24h``|``unknown``),
#       damit der Ledger-Brier vor/nach PIT-Rekalibrierung vergleichbar bleibt.
#       Altbestand ist ausdrücklich ``unknown``, nicht nachträglich „roh".
#   8 = Phase 0: Ursache je „keine Empfehlung“ maschinenlesbar
#       (``decline_code``: ``quality_gate``|``no_anchor``|``no_forecast``|
#       ``no_window``|``gray_zone``), die Sperrgründe der Freigabekette zum
#       Emit-Zeitpunkt (``blocking_reasons``, Liste der Codes aus
#       ``app/decide.py::ACTION_BLOCKING_REASONS``) und der optionale
#       Profil-Bezug des Entscheidungskontexts (``profile_id``). Altbestand:
#       ``decline_code`` wird nur aus einem **bekannten** Tabellen-Klartext
#       rekonstruiert (sonst None → zählt als ``unknown``),
#       ``blocking_reasons`` bleibt None (unbekannt, nicht „leer“),
#       ``profile_id`` None.
#   9 = A2 (0.90.0): Modellstand je Advice-Snapshot
#       (``model_identity``: ``model_id``/``model_version``/``trained_at``/
#       ``forecast_version``/``origin``/``model_kind``/
#       ``calibration_fingerprint``) — reine Provenienz für Historie und
#       Alt/Neu-Vergleich, nie Teil der Kohorte. Rein additiv: Altzeilen
#       erhalten ``model_identity: None``, alle übrigen Werte bleiben
#       unverändert.
# Jeder weitere Sprung: ``FEEDBACK_SCHEMA_VERSION`` anheben und eine
# Schritt-Funktion in ``_STORE_MIGRATIONS`` ergänzen — nie wieder still.
FEEDBACK_SCHEMA_VERSION = 9

# Phase 0: Ablehnungscodes der €/P-Tabelle (``app/decide.py::_table_action``)
# und ihre stabilen Text-Anker. Die Anker dienen ausschließlich der
# Rekonstruktion von Altzeilen (Schema < 8), die nur den Klartext tragen —
# neue Zeilen bringen den Code selbst mit. Unbekannter Text bleibt ``unknown``.
DECLINE_CODES = ("quality_gate", "no_anchor", "no_forecast", "no_window", "gray_zone")
_DECLINE_TEXT_ANCHORS: tuple[tuple[str, str], ...] = (
    ("Keine klare Empfehlung — Prognose derzeit unsicher", "quality_gate"),
    ("Kein aktueller Preis für diese Station", "no_anchor"),
    ("Keine Prognose verfügbar", "no_forecast"),
    ("Kein Fenster mehr vor deinem spätesten Tankzeitpunkt", "no_window"),
    ("Warte-Signal zu unsicher", "gray_zone"),
    ("Preislage unentschieden", "gray_zone"),
)


def decline_code_from_text(text: Any) -> str | None:
    """Code einer Tabellen-Ablehnung aus ihrem gespeicherten Klartext.

    Nur für Altzeilen ohne ``decline_code``: Der Anker muss am Anfang stehen
    (die Texte der Tabelle sind feste Sätze, nur der Grauzonen-Satz trägt
    eine Zahl hinter dem Anker). Kein Treffer → ``None`` — nie geraten.
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    for anchor, code in _DECLINE_TEXT_ANCHORS:
        if stripped.startswith(anchor):
            return code
    return None


def snapshot_decline_code(snapshot: dict[str, Any]) -> str:
    """Ursache einer ``no_advice``-Zeile: Code, sonst Text-Anker, sonst ``unknown``."""
    code = snapshot.get("decline_code")
    if isinstance(code, str) and code in DECLINE_CODES:
        return code
    return decline_code_from_text(snapshot.get("decline_reason")) or "unknown"


SNAPSHOT_COLLAPSE_MINUTES = 30
# Schattenwertung der Grauzone: höchstens alle zwei Stunden je Fenster. Eine
# Anzeige, die den ganzen Tag offen steht, schriebe sonst 48 Zeilen am Tag für
# eine Ablehnung — in 90 Tagen über die 10-MB-Grenze des Speichers. Dichtere
# Messungen desselben Fensters sagen auch nichts Neues.
SHADOW_COLLAPSE_MINUTES = 120
EPISODE_MAX_HOURS = 72
NOW_GRACE_MINUTES = 45
WAIT_SLACK_BEFORE_MINUTES = 30
WAIT_SLACK_AFTER_MINUTES = 60
SETTLEMENT_LAG_MINUTES = 30
SETTLEMENT_VOID_AFTER_HOURS = 6
# Laplace-Glättung der internen P-Schätzung (Schrumpfung zu 0,5 bei wenig Daten).
P_PRIOR_WEIGHT = 10

# M7-Kalibrierungs-Gate (Konzept §0.4, §13): ein **Zähl-Gate** über
# abgeschlossene Advice-Settlements — keine Kalendergröße. Die 90-Tage-
# Übergangsregel (engine/bootstrap.py → ``live_only_days``, CLI
# ``--live-only-days``, Default 90) regelt nur die Datenhygiene
# Archiv → Live-Polling und ist kein Nenner für M7: bei ~1 Empfehlung/Tag
# wären 100 Settlements ~100 Tage, M7 soll aber nach ~4 Wochen Live-Betrieb
# schaltbar sein (§13). Beide Schwellen gehen über ``stats_summary`` an die
# GUI, damit dort keine zweite Wahrheit entsteht.
# A21-B5.4: Die volle Freigabe ist genau die Grenze aus
# ``app/gate_context.py`` (``GATE_FULL_MIN_N``) — eine Quelle für Nenner,
# Gate-Status und GUI (``GATE_EARLY_MIN_N`` = 30 ist die vorläufige Stufe).
M7_MIN_RECOMMENDATIONS = GATE_FULL_MIN_N
PROVISIONAL_MIN_RECOMMENDATIONS = 5
# A9 (0.31.0): Ab so vielen aktiven Füllungen ist das persönliche
# Tankzeit-Profil w(h) belastbar (Konzept §5.5 Schicht C) — darunter
# bleibt der Default die ehrlichere Wahl.
WH_MIN_FILLS = 8
# O1 (0.44.0): Tankuhrzeit eines Belegs. Vorher buk jeder Beleg ohne
# explizite ``clock_hour``-Angabe auf 12 Uhr — die GUI sendet das Feld nie,
# also lernte das w(h)-Histogramm ab dem achten Beleg aus einer erfundenen
# Uhrzeit (zugleich die Projektionsregel der Engine,
# ``engine/config.py:decision_hour``; der Ausreißer fiel deshalb nicht auf).
# Jetzt wird die Stunde serverseitig aus ``tanked_at`` in Europe/Berlin
# abgeleitet und die Herkunft je Beleg ausgewiesen.
CLOCK_HOUR_DEFAULT = 12.0
# Herkunft der Stunde: ``beleg`` = aus dem Beleg selbst (sein ``tanked_at``
# oder eine explizite Angabe), ``abgeleitet`` = nachträglich aus dem
# gespeicherten Zeitstempel rekonstruiert (Migration von Altbeständen),
# ``default`` = kein Zeitstempel, also die erfundene 12-Uhr-Projektion.
CLOCK_HOUR_SOURCES = ("beleg", "server", "abgeleitet", "default")
# O5 (0.45.0): Herkunft der P-Schätzung je Snapshot. Vorher buk
# ``record_snapshot`` die Verteilungs-P und die selbstkalibrierte
# Ledger-Quote (``estimate_p``) in eine Zahl (``p_correct``) — der Brier
# mischte zwei Quellen und das M7-Gate konnte sich selbst erfüllen.
# Jetzt trägt jede Zeile ihre Quelle: ``verteilung`` (P aus den
# Prognose-Draws, Konzept §4.1/§4.2), ``basisrate`` (Ledger-Quote als
# Fallback, wenn keine Draws veröffentlicht sind) oder ``keine``
# (keine Schätzung — fällt aus Zähler und Nenner). Das M7-Gate rechnet
# ausschließlich über ``verteilung``.
P_SOURCES = ("verteilung", "basisrate", "keine")
# A21-B5.4: Herkunft der Evidenz je Snapshot/Settlement. ``live`` (Default für
# Altbestand) = im Betrieb ausgespielt, ``replay`` = aus dem historischen
# Point-in-Time-Replay nachgerechnet. Das Gate zählt beide **gemeinsam**
# (dieselbe Verteilungs-P, derselbe Entscheidungsvertrag) — die Trennung
# bleibt im Audit und in der Laboranzeige sichtbar, damit „n=120“ nicht
# verschweigt, dass ein Teil davon Historie ist.
ADVICE_SOURCES = ("live", "replay")
DEFAULT_ADVICE_SOURCE = "live"
# B2: Zeitpunktgebundene technische Forecast-Schicht im Advice-Ledger. Nur
# ``raw`` und ``pit_24h`` sind A/B-Messgruppen; Altbestand bleibt ``unknown``.
FORECAST_CALIBRATION_STATES = ("raw", "pit_24h", "unknown")
# O17 (0.45.0): Herkunft des Belegpreises. ``live`` = Ein-Tipp-Beleg mit
# frischem Live-Preis; ``manuell`` = eingetragen, nicht live-verifiziert;
# ``prognose`` = Altbestand aus der Zeit, als der Prognose-Median gebucht
# wurde (nur via Migration, nie für neue Belege); ``nowcast`` = der Server
# hat den Preis aus dem frischen Poll ergänzt (live-äquivalent,
# historischer Name aus record_fill).
PRICE_SOURCES = ("live", "manuell", "prognose", "nowcast")
M7_BRIER_THRESHOLD = 0.25
# O6 (0.45.0): Das M7-Gate vergleicht kein Punkt-Brier mehr gegen 0,25
# (Münz-Niveau — das Feld bleibt als dokumentierte Referenz in der Antwort),
# sondern die Obergrenze eines Block-Bootstrap-Intervalls über Tagesblöcke
# gegen zwei Referenzen (konstante Basisrate, Klimatologie). 1000 Ziehungen
# mit festem Samen: Das Intervall ist über Läufe stabil und damit
# testbar; die Blöcke sind Kalendertage in Europe/Berlin. Unter 10 Blöcken
# ist das Intervall degeneriert (ein Block hätte Varianz null) und bleibt
# None — das Gate meldet dann „nicht messbar“ statt „kalibriert“.
GATE_BOOTSTRAP_SAMPLES = 1000
GATE_BOOTSTRAP_SEED = 20260917
GATE_MIN_DAY_BLOCKS = 10
GATE_BLOCK_DAYS = 1
# B2: Eine gut aussehende Brier-Zahl kann eine zu flache/steile
# Zuverlässigkeitskurve verdecken. Die Steigung von Ergebnis auf versprochene
# Wahrscheinlichkeit soll 1 sein; ihr Tagesblock-Intervall wird gegen diesen
# Referenzwert geprüft, nicht ihr Punktwert gegen eine frei gewählte Grenze.
# B2-Fix: Zusätzlich |slope-1|<0.3 und CI-Breite<1.0 – sonst wäre ein
# Intervall [-5, 5] immer „ok“ (enthält 1), aber ohne Aussagekraft.
# A21-B5.4: Toleranz des Mittel-Bias auf der vorläufigen Stufe. +10 pp bei
# Steigung 1 war schon vorher kein „kalibriert“ (M5) — die vorläufige Freigabe
# übernimmt dieselbe Grenze, statt das alte Urteil zu unterbieten.
GATE_EARLY_MAX_BIAS = 0.10
GATE_RELIABILITY_SLOPE_TARGET = 1.0
GATE_RELIABILITY_SLOPE_MAX_ABS_DEV = 0.3
GATE_RELIABILITY_SLOPE_MAX_CI_WIDTH = 1.0

_STORE_THREAD_LOCK = threading.Lock()

# B11: Lock-Wartezeit des Feedback-Stores. Server (decide/fills/intent) und
# Worker (settlement) teilen sich eine Datei; auf der NAS-Platte braucht ein
# Lese-/Schreibzyklus länger als im Sandkasten. 100 × 0,05 s = 5 s Obergrenze,
# danach ``store_locked`` (503, wiederholbar) statt eines irreführenden 400.
LOCK_ATTEMPTS = 100
LOCK_RETRY_SECONDS = 0.05


class StoreTooLarge(RuntimeError):
    """Feedback-Store überschreitet die Größen-Grenze (Prüfstand §3.5).

    Bewusst KEIN ``ValueError``: ``locked_store`` fängt ``ValueError`` ab und
    würde sonst endlos neu laden. Der Aufrufer muss das als expliziten
    Fehlerzustand behandeln statt still mit einem leeren Store
    weiterzurechnen — sonst wären Advice-Historie, Brier-Grundlage und
    Wallet ohne Warnung weg.
    """


class StoreSchemaTooNew(RuntimeError):
    """Store wurde von einer **neueren** App-Version geschrieben (B2).

    Wird bewusst nicht als leerer Store behandelt — sonst würde der nächste
    Schreibvorgang den neueren Bestand wegpeitschen. Der Fehler fällt als
    503 auf („Server kann den Store nicht lesen“), nicht als Datenverlust;
    Abhilfe ist das App-Update, nicht ein Überschreiben.
    """


class StoreCorrupted(RuntimeError):
    """Bestehender Feedback-Store ist unlesbar oder ungültig (S3).

    „Datei fehlt“ (Erststart) und „Datei existiert, aber ist kaputt“ sind
    zwei verschiedene Zustände. Der Defekt wird **fail-closed** behandelt:
    Alle Writes schlagen mit diesem Fehler fehl, der Bestand bleibt
    unverändert und wird unverändert in einer Quarantäne-Kopie aufbewahrt —
    statt ein leerer Store den nächsten Schreibvorgang darüberzuschieben
    (stiller Datenverlust). Abhilfe ist Wiederherstellung aus einer
    Sicherung, nicht ein Überschreiben.
    """


class ArchiveCorrupted(RuntimeError):
    """Bestehendes Feedback-Archiv ist unlesbar oder beschädigt (A21-B3.1).

    Der Store ist seit S3 fail-closed; das Archiv (``archive.jsonl`` der
    90-Tage-Retention) wurde dagegen still verderbt gelesen: Kaputte
    JSON-Zeilen fielen aus der Bilanz, manche Lesefehler sahen aus wie ein
    leerer Bestand (Audit 21.09.2026, #197 §1.5). Der Vertrag jetzt —
    fünf Zustände, klar getrennt:

    * **fehlend** → Erststart bzw. „Retention hat noch nie ausgelagert“:
      leere Sammlungen, gesund (:func:`load_archive_records`).
    * **unlesbar** (OSError: Rechte, I/O) und **defekt** (ungültiges UTF-8,
      ungültige JSON-Zeile, kein Objekt, unbekannte ``collection`` — auch
      ein abgebrochener Teil-Write am Dateiende) →
      :class:`ArchiveCorrupted`: der Bestand bleibt unverändert am Ort und
      liegt zusätzlich als Quarantäne-Kopie mit Report. Keine noch so
      erlaubte Teilansicht: Eine Allzeitbilanz, die beschädigte Belege
      still auslässt, wäre eine vollständige Bilanz ohne deren Inhalt —
      deshalb leitet dieser Zustand auch keine normale M7-Freigabe ab.
    * **zu neu** (Schema-Stempel über dem des Codes) →
      :class:`StoreSchemaTooNew`: kein Defekt, Abhilfe ist das App-Update.

    Writes schlagen fehl, sobald die Retention das Archiv anfassen würde
    (``_append_archive``); der heiße Store bleibt dabei unangetastet — der
    ausgelagerte Bestand geht nicht verloren, der Schreibversuch kehrt mit
    diesem Fehler zurück.
    """


def _hour_from_stamp(stamp: dt.datetime) -> float:
    """Ganze Stunde eines Zeitstempels in Europe/Berlin — Bucket von w(h).

    Die App denkt Tankzeiten lokal (Anzeige, Bilanz, Heatmap): Ein Beleg um
    18:40 Uhr MESZ gehört in die 18-Uhr-Spalte, nicht in die 16-Uhr-Spalte
    (UTC) und nicht in die erfundene 12-Uhr-Spalte der Projektionsregel.
    """
    return float(stamp.astimezone(BERLIN_TZ).hour)


def _local_hour_fraction(stamp: dt.datetime) -> float:
    """Stunde mit Minutenanteil (18:40 → 18,6667) für den Stunden-Fallback.

    ``classify_compliance`` vergleicht im Fallback-Pfad (Altdaten ohne
    ISO-Zeiten) Beleg-Stunde und Snapshot-Stunde mit einer 45-Minuten-Toleranz
    — dafür ist die ganze Stunde zu grob. Gespeichert wird trotzdem die ganze
    Stunde: ``clock_hour`` ist der Bucket des w(h)-Histogramms.
    """
    local = stamp.astimezone(BERLIN_TZ)
    return round(local.hour + local.minute / 60 + local.second / 3600, 4)


def clock_hour_from_fill(
    fill_data: dict[str, Any], tanked_at: str | None, *, server_timestamp: bool = False
) -> tuple[float, str]:
    """(Tankuhrzeit, Herkunft) eines Belegs — O1: gemessen statt erfunden.

    Reihenfolge: ``tanked_at`` (serverseitig validiert, Europe/Berlin) →
    explizite ``clock_hour``-Angabe des Clients → Default 12 Uhr. Der
    Zeitstempel gewinnt, weil Beleg-Zeit und Beleg-Stunde sonst zwei
    Wahrheiten wären: Ein Client, der beides schickt, dürfte sich
    widersprechen, und das Histogramm wüsste nicht, welcher Wert gilt.

    Die Herkunft (``CLOCK_HOUR_SOURCES``) wird je Beleg gespeichert, damit
    das w(h)-Histogramm sagt, worauf es steht — ein Beleg ohne Zeitstempel
    bleibt die erfundene 12-Uhr-Projektion der Engine und ist als solche
    gekennzeichnet, statt als Messung durchzugehen.
    """
    stamp = _parse_ts(tanked_at)
    if stamp is not None:
        return _hour_from_stamp(stamp), "server" if server_timestamp else "beleg"
    explicit = _to_float(fill_data.get("clock_hour"))
    if explicit is not None:
        return explicit % 24.0, "beleg"
    return CLOCK_HOUR_DEFAULT, "default"


def _migrate_store_v1_to_v2(store: dict[str, Any]) -> dict[str, Any]:
    """1 → 2 (0.10–0.12 → neu): A3-Felder als feste Sammlungen sichern.

    Altbestände kennen ``audit`` nicht und tragen ``voided`` je Beleg nur
    lückenhaft. Die Migration ergänzt die Schlüssel mit Neutralwerten;
    Einzelfelder, die in alten Belegen fehlen (``tanked_at``,
    ``price_source``), bleiben weg — der Lese-Code arbeitet dort ohnehin
    mit ``.get()``-Defaults, und Werte zu erfinden wäre schlimmer als
    „feld fehlt“.
    """
    store.setdefault("audit", [])
    for fill in store.get("fills", []) or []:
        if isinstance(fill, dict):
            fill.setdefault("voided", False)
    return store


def _migrate_store_v2_to_v3(store: dict[str, Any]) -> dict[str, Any]:
    """2 → 3 (0.39 → 0.40): Ablehnungsgrund je Snapshot.

    ``decline_reason`` bleibt bei Altbeständen ``None`` — der Grund einer
    damaligen Ablehnung ist nicht rekonstruierbar, und ihn zu erfinden wäre
    schlimmer als „Feld fehlt“.
    """
    for ep in store.get("episodes", []) or []:
        if not isinstance(ep, dict):
            continue
        for snap in ep.get("snapshots", []) or []:
            if not isinstance(snap, dict):
                continue
            snap.setdefault("decline_reason", None)
        # ``first_snapshot``/``last_snapshot`` tragen dieselben Zeilen wie
        # ``snapshots`` — sie werden mitgezogen, sonst driften die drei
        # Sichten nach einer Migration auseinander.
        for key in ("first_snapshot", "last_snapshot"):
            snap = ep.get(key)
            if isinstance(snap, dict):
                snap.setdefault("decline_reason", None)
    return store


def _migrate_store_v3_to_v4(store: dict[str, Any]) -> dict[str, Any]:
    """3 → 4 (0.43 → 0.44): Tankuhrzeit je Beleg samt Herkunft (O1).

    Vor 0.44.0 buk jeder Beleg ohne explizite ``clock_hour``-Angabe auf 12 Uhr
    — die GUI sendet das Feld nie, also stand das persönliche Zeitprofil ab dem
    achten Beleg auf einer Uhrzeit, die nie gemessen war. Altbestände werden
    nicht still umgeschrieben, sondern **mit Kennzeichnung** rekonstruiert:

    * Beleg mit ``tanked_at`` → Stunde in Europe/Berlin, Herkunft
      ``"abgeleitet"`` (nachträglich aus dem gespeicherten Zeitstempel; ob das
      damals die Tank- oder die Buchungszeit war, ist nicht mehr zu trennen).
    * Beleg ohne Zeitstempel, aber mit einer Stunde, die nicht der Default ist
      → Wert bleibt, Herkunft ``"beleg"`` (ein Client hat ihn angegeben).
    * Beleg ohne Zeitstempel und ohne eigene Stunde → 12 Uhr, Herkunft
      ``"default"``: ausdrücklich die erfundene Projektions-Uhrzeit.

    Idempotent: Belege, die ``clock_hour_source`` schon tragen, bleiben
    unverändert (ein zweiter Lauf schreibt nichts um).
    """
    for fill in store.get("fills", []) or []:
        if not isinstance(fill, dict) or "clock_hour_source" in fill:
            continue
        stamp = _parse_ts(fill.get("tanked_at"))
        if stamp is not None:
            fill["clock_hour"] = _hour_from_stamp(stamp)
            fill["clock_hour_source"] = "abgeleitet"
            continue
        explicit = _to_float(fill.get("clock_hour"))
        if explicit is not None and explicit % 24.0 != CLOCK_HOUR_DEFAULT:
            fill["clock_hour"] = explicit % 24.0
            fill["clock_hour_source"] = "beleg"
        else:
            fill["clock_hour"] = CLOCK_HOUR_DEFAULT
            fill["clock_hour_source"] = "default"
    return store


def _migrate_store_v4_to_v5(store: dict[str, Any]) -> dict[str, Any]:
    """4 → 5 (0.44 → 0.45): Herkunft je Ledger-Zeile (O5, O17).

    Snapshots bekommen ``p_source``: Wer eine gespeicherte Verteilungs-P
    (``p_besser``) trägt, gilt als ``verteilung``; wer nur ``p_correct``
    trägt, als ``basisrate`` (genau das war der alte Fallback in
    ``record_snapshot``); ohne beide als ``keine``. Belege bekommen
    ``price_source``: Ein-Tipp-Belege (``source == "prompt"``) aus der Zeit
    des gebuchten Prognose-Medians gelten als ``prognose`` — das ist
    Rekonstruktion aus dem Buchungsweg, kein Messwert; explizit
    mitgeschickte Preise (``explicit``, auch fehlende Angaben) gelten als
    ``manuell``; ``nowcast`` bleibt (serverseitig aus dem Poll ergänzt).

    Idempotent: Zeilen, die ihre Herkunft schon tragen, bleiben unverändert.
    """
    for ep in store.get("episodes", []) or []:
        if not isinstance(ep, dict):
            continue
        seen: list[dict[str, Any]] = []
        for snap in ep.get("snapshots", []) or []:
            if isinstance(snap, dict):
                seen.append(snap)
        for key in ("first_snapshot", "last_snapshot"):
            snap = ep.get(key)
            if isinstance(snap, dict) and all(snap is not s for s in seen):
                seen.append(snap)
        for snap in seen:
            if snap.get("p_source") in P_SOURCES:
                continue
            if _to_float(snap.get("p_besser")) is not None:
                snap["p_source"] = "verteilung"
            elif _to_float(snap.get("p_correct")) is not None:
                snap["p_source"] = "basisrate"
            else:
                snap["p_source"] = "keine"
    for fill in store.get("fills", []) or []:
        if not isinstance(fill, dict):
            continue
        if fill.get("price_source") in PRICE_SOURCES:
            continue
        if fill.get("source") == "prompt":
            fill["price_source"] = "prognose"
        else:
            fill["price_source"] = "manuell"
    return store


def _migrate_store_v5_to_v6(store: dict[str, Any]) -> dict[str, Any]:
    """5 → 6: explicit receipt/window and detour-economic provenance (O8/O9/O43)."""
    for fill in store.get("fills", []) or []:
        if not isinstance(fill, dict):
            continue
        fill.setdefault("settled", None)
        fill.setdefault("elsewhere_net_eur", None)
        fill.setdefault("elsewhere_net_provenance", None)
        # Old fills without an origin retain the documented old default rather
        # than being falsely promoted to a server-time measurement.
        fill.setdefault("clock_hour_source", "default")
    for ep in store.get("episodes", []) or []:
        if not isinstance(ep, dict):
            continue
        seen: list[dict[str, Any]] = []
        for snap in ep.get("snapshots", []) or []:
            if isinstance(snap, dict):
                seen.append(snap)
        for key in ("first_snapshot", "last_snapshot"):
            snap = ep.get(key)
            if isinstance(snap, dict) and all(snap is not prior for prior in seen):
                seen.append(snap)
        for snap in seen:
            snap.setdefault("elsewhere_economics", None)
    return store


def _migrate_store_v6_to_v7(store: dict[str, Any]) -> dict[str, Any]:
    """6 → 7 (B2): A/B-Herkunft für den Ledger-Brier, ohne Altwerte zu raten."""
    for ep in store.get("episodes", []) or []:
        if not isinstance(ep, dict):
            continue
        seen: list[dict[str, Any]] = []
        for snap in ep.get("snapshots", []) or []:
            if isinstance(snap, dict):
                seen.append(snap)
        for key in ("first_snapshot", "last_snapshot"):
            snap = ep.get(key)
            if isinstance(snap, dict) and all(snap is not prior for prior in seen):
                seen.append(snap)
        for snap in seen:
            # Der alte Store kennt den technischen Zustand nicht. Ihn anhand
            # heutiger Artefakte zu erraten wäre Zeit-Leakage in der A/B-Bilanz.
            if (
                snap.get("forecast_calibration_state")
                not in FORECAST_CALIBRATION_STATES
            ):
                snap["forecast_calibration_state"] = "unknown"
    return store


def _migrate_store_v7_to_v8(store: dict[str, Any]) -> dict[str, Any]:
    """7 → 8 (Phase 0): Ursache je Ablehnung als Code, ohne Altwerte zu raten.

    ``decline_code`` entsteht nur aus einem bekannten Tabellen-Klartext
    (``decline_code_from_text``); ``blocking_reasons`` der Altzeilen ist
    **unbekannt** (None) — eine leere Liste hieße „Freigabekette war frei“,
    und das weiß der alte Store nicht. ``profile_id`` bleibt None.
    """
    for ep in store.get("episodes", []) or []:
        if not isinstance(ep, dict):
            continue
        seen: list[dict[str, Any]] = []
        for snap in ep.get("snapshots", []) or []:
            if isinstance(snap, dict):
                seen.append(snap)
        for key in ("first_snapshot", "last_snapshot"):
            snap = ep.get(key)
            if isinstance(snap, dict) and all(snap is not prior for prior in seen):
                seen.append(snap)
        for snap in seen:
            if snap.get("decline_code") not in DECLINE_CODES:
                snap["decline_code"] = (
                    decline_code_from_text(snap.get("decline_reason"))
                    if snap.get("action") == "no_advice"
                    else None
                )
            snap.setdefault("blocking_reasons", None)
            snap.setdefault("profile_id", None)
    return store


def _migrate_store_v8_to_v9(store: dict[str, Any]) -> dict[str, Any]:
    """8 → 9 (A2): Modellidentität je Snapshot — rein additiv.

    Altzeilen kennen den Modellstand nicht; ihn aus heutigen Artefakten zu
    erraten wäre eine rückwirkende Behauptung. Jeder Snapshot (inklusive
    ``first_snapshot``/``last_snapshot``) erhält deshalb exakt
    ``model_identity: None``, falls das Feld fehlt — keine Werte geändert,
    keine Zeilen zusammengefasst, keine Reihenfolge angefasst.
    """
    for ep in store.get("episodes", []) or []:
        if not isinstance(ep, dict):
            continue
        seen: list[dict[str, Any]] = []
        for snap in ep.get("snapshots", []) or []:
            if isinstance(snap, dict):
                seen.append(snap)
        for key in ("first_snapshot", "last_snapshot"):
            snap = ep.get(key)
            if isinstance(snap, dict) and all(snap is not prior for prior in seen):
                seen.append(snap)
        for snap in seen:
            snap.setdefault("model_identity", None)
    return store


# Jeder Versionssprung genau eine Funktion; ``migrate_store`` läuft sie der
# Reihe nach ab. Schlüssel = Version, **von der** die Funktion hochführt.
_STORE_MIGRATIONS = {
    1: _migrate_store_v1_to_v2,
    2: _migrate_store_v2_to_v3,
    3: _migrate_store_v3_to_v4,
    4: _migrate_store_v4_to_v5,
    5: _migrate_store_v5_to_v6,
    6: _migrate_store_v6_to_v7,
    7: _migrate_store_v7_to_v8,
    8: _migrate_store_v8_to_v9,
}


def migrate_store(raw: dict[str, Any]) -> dict[str, Any]:
    """Bringt einen geladenen Store auf ``FEEDBACK_SCHEMA_VERSION`` (B2).

    Rein im Speicher: gesichert wird beim nächsten Schreibvorgang über
    ``locked_store`` (Digest-Vergleich) — reine Lese-Pfade ändern die Datei
    nie. Ein Store ohne ``schema_version`` gilt als Version 1; kaputtes
    Versionsfeld ebenso (Migrationen sind idempotent). Ein Store aus einer
    *neueren* Version ist ein harter Fehler (``StoreSchemaTooNew``).
    """
    try:
        version = int(raw.get("schema_version", 1))
    except (TypeError, ValueError):
        version = 1
    version = max(1, version)
    if version > FEEDBACK_SCHEMA_VERSION:
        raise StoreSchemaTooNew(
            f"Feedback-Store hat Schema-Version {version}, der Code kennt nur "
            f"{FEEDBACK_SCHEMA_VERSION}. Erst die App aktualisieren — der "
            "Store wird nicht überschrieben."
        )
    store = dict(raw)
    while version < FEEDBACK_SCHEMA_VERSION:
        step = _STORE_MIGRATIONS.get(version)
        if step is None:  # defensiv: Lücke in der Migrationstabelle
            break
        store = step(store)
        version += 1
    store["schema_version"] = FEEDBACK_SCHEMA_VERSION
    return store


# O26/O37: Beobachtbarkeit der Sperre. Wer misst, sieht den Konflikt, bevor
# er wehtut: ``acquired`` zählt jede Akquise der Store-Sperre, ``wait_seconds``
# die dabei verlorene Zeit (Thread- **und** Dateisperre). Der reine Lesepfad
# (``/decide``-Poll) darf den Zähler nicht bewegen — das ist der Nachweis,
# dass er sperrenfrei ist (``tests/test_o26_read_path_lock.py``).
_LOCK_STATS = {"acquired": 0, "wait_seconds": 0.0}
_LOCK_STATS_LOCK = threading.Lock()


def lock_stats() -> dict[str, Any]:
    """Sperren-Zähler des Feedback-Stores als JSON-taugliche Kopie (O26/O37).

    ``/api/v1/health`` zeigt den Block (``store_lock``), damit ein wachsender
    Zähler im Dauerbetrieb auffällt — und ein Test kann beweisen, dass ein
    Lese-Poll keine Sperre nimmt.
    """
    with _LOCK_STATS_LOCK:
        return {
            "acquired": _LOCK_STATS["acquired"],
            "wait_ms": round(_LOCK_STATS["wait_seconds"] * 1000.0, 1),
        }


@contextmanager
def locked_store(settings, *, now: dt.datetime | None = None):
    """Thread- + prozessübergreifend essicheres Lesen/Schreiben des Feedback-Stores.

    Server (decide/fills/intent) und Worker (settlement) schreiben dieselbe
    Datei; ohne Sperre gingen Snapshots bei gleichzeitigen Requests verloren.

    Schreibt nur bei echter Änderung (Digest-Vergleich) und kappt dabei die
    Retention (90 Tage) — ausgelagerte Einträge landen im JSONL-Archiv.

    Die Lock-Akquise wird bei Kollision retryt; ein ``ValueError`` aus dem
    Rumpf (z. B. Fill-Validierung) wird dagegen unverändert durchgereicht —
    sonst würde die Validierung als „Lock belegt" verschluckt und endlos neu
    versucht.

    B11: Wartezeit und Fehlerbild. Der Store liegt auf der NAS-Platte; Lesen,
    Retention-Schnitt und Schreiben dauern dort länger als im Sandkasten, und
    50 × 0,05 s reichten nicht. Jetzt ``LOCK_ATTEMPTS`` × ``LOCK_RETRY_SECONDS``
    (5 s), und beim Aufgeben kommt ``ValueError("store_locked")`` — ein
    maschinenlesbarer, wiederholbarer Code (HTTP 503 in ``app/server.py``,
    Text in ``web/src/data.ts``) statt des Rohtexts „in diesem Verzeichnis
    läuft bereits ein Prozess", den die API als ``invalid_query`` (400)
    ausgegeben hat: klingt nach falscher Eingabe, war aber belegter Speicher.

    O26: Diese Sperre ist ein **Schreib**-Werkzeug. Reine Lesepfade nehmen sie
    nicht: ``record_snapshot`` prüft vorher sperrenfrei, ob der Aufruf den
    Store überhaupt ändert (``_peek_confirmation``), und bleibt sonst ohne
    Sperre. Sonst wartet ein Beleg hinter einem Poll, der nichts schreibt.

    A21-B3.1 — Publikationsvertrag des Hotstore-/Archiv-Handovers. Innerhalb
    dieser Sperre wird in **dieser** Reihenfolge veröffentlicht:

    1. ``_append_archive`` ersetzt das Archiv atomar (``os.replace``) und
       **vor** dem Store — der Archivbestand wächst als Menge nur.
    2. ``save_store`` schreibt danach den Store ohne die ausgelagerten
       Einträge, ebenfalls atomar.

    Leser (``ledger_from_store``) lesen umgekehrt: **erst** den Store, dann
    das Archiv. Damit sieht jeder Lesevorgang einen vollständigen Ledger:
    Was vor dem Store-Lesen bereits ausgelagert war, steht im danach
    gelesenen, nur gewachsenen Archiv; umgekehrt gewinnt bei Duplikaten der
    heiße Stand. Ein Abbruch zwischen 1 und 2 lässt die Einträge in beiden
    Dateien — ohne Verlust, ohne Verdopplung in der Bilanz; der nächste Lauf
    erkennt die Identität wieder. Deshalb darf diese Reihenfolge nicht
    gedreht und das Archiv nicht im Anhang-Modus geschrieben werden.
    """
    started = time.monotonic()
    with _STORE_THREAD_LOCK:
        lock = None
        last_error = None
        for _ in range(LOCK_ATTEMPTS):
            try:
                lock = collector_lock(
                    feedback_path(settings).parent, label="Feedback-Store"
                )
                lock.__enter__()
                break
            except ValueError as exc:
                last_error = exc
                lock = None
                time.sleep(LOCK_RETRY_SECONDS)
        if lock is None:
            raise ValueError("store_locked") from last_error
        with _LOCK_STATS_LOCK:
            _LOCK_STATS["acquired"] += 1
            _LOCK_STATS["wait_seconds"] += time.monotonic() - started
        try:
            store = load_store(settings)
            before = _store_digest(store)
            yield store
            archived = _prune_and_archive(store, now=now)
            if archived:
                _append_archive(settings, archived)
            if _store_digest(store) != before:
                save_store(settings, store)
        finally:
            lock.__exit__(None, None, None)


def _now_iso(clock=None) -> str:
    now = clock() if clock else dt.datetime.now(UTC)
    return now.isoformat()


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def feedback_path(settings) -> Path:
    p = settings.runtime / "feedback" / "store.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def feedback_archive_path(settings) -> Path:
    return feedback_path(settings).parent / "archive.jsonl"


def feedback_quarantine_dir(settings) -> Path:
    """S3: Ablage für unveränderte Defekt-Kopien des Feedback-Stores."""
    return feedback_path(settings).parent / "quarantine"


def _empty_feedback_store() -> dict[str, Any]:
    """Store eines Erststarts — die einzige Situation, in der „leer“ rechtens ist."""
    return {
        "schema_version": FEEDBACK_SCHEMA_VERSION,
        "episodes": [],
        "fills": [],
        "settlements": [],
        "audit": [],
        # A21-B5.4: leere Replay-/Kalibrierungsbereiche — ein Erststart hat
        # keine Historie, aber die Bereiche existieren, damit Schreibpfade
        # nicht raten müssen.
        "replay": {"schema_version": 1, "settlements": [], "runs": []},
        "calibration": {},
    }


def _corrupt_feedback_store(settings, path, exc) -> StoreCorrupted:
    """S3: Bestand unlesbar/ungültig — quarantänisieren und fail-closed.

    Kopie statt Verschiebung: Die Quelldatei bleibt am Ort (der Fehler bleibt
    reproduzierbar und sichtbar), die quarantänierten Bytes bewahren den
    Bestand für die Wiederherstellung. Der Report legt Zeitstempel, Größe,
    Hash und Ursache daneben. Die Quarantäne darf nie den Lese-/Schreibpfad
    sprengen — gelingt die Kopie nicht, steht das im Fehler.
    """
    copied = False
    try:
        raw_bytes = path.read_bytes()
        stamp = dt.datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        quarantine = feedback_quarantine_dir(settings)
        quarantine.mkdir(parents=True, exist_ok=True)
        target = quarantine / f"store-{stamp}.json"
        target.write_bytes(raw_bytes)
        (quarantine / f"store-{stamp}.report.json").write_text(
            json.dumps(
                {
                    "at": dt.datetime.now(UTC).isoformat(),
                    "source": str(path),
                    "size_bytes": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    "error": str(exc) or type(exc).__name__,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        copied = True
    except OSError:
        pass
    note = (
        " Der Defekt liegt unverändert in der Quarantäne."
        if copied
        else " Der Defekt konnte nicht für die Quarantäne kopiert werden."
    )
    return StoreCorrupted(
        f"Feedback-Store ist unlesbar ({type(exc).__name__}: {exc}). "
        f"Der Bestand bleibt unverändert und wird nicht überschrieben.{note} "
        "Wiederherstellung aus einer Laufzeit-Sicherung (docs/betrieb/BETRIEB.md)."
    )


# A21-B3.1: Die Sammlungen, die die Retention ins Archiv schreibt. Eine Zeile
# mit einer anderen ``collection`` ist kein bekanntes Schema — früher wurde
# sie still übersprungen, jetzt ist sie ein benannter Defekt.
ARCHIVE_COLLECTIONS = ("episodes", "fills", "settlements")


def _archive_identity(item: dict[str, Any]) -> tuple[str, Any] | None:
    """Identität einer Archivzeile — dieselbe wie beim Merge in den Ledger.

    Episoden und Füllungen tragen ``id``, Settlements ``snapshot_id`` (wie
    :func:`_merge_by_id``). Zeilen ohne Identität (Altbestand) bleiben alle
    erhalten — sie zu deduplizieren hieße, sie ununterscheidbar zu machen.
    """
    key = item.get("collection")
    ident = item.get("snapshot_id") if key == "settlements" else item.get("id")
    if not ident:
        return None
    return (str(key), str(ident))


def _parse_archive_line(line: str, lineno: int) -> dict[str, Any]:
    """Eine JSONL-Zeile des Archivs — streng, ohne stillen Rückfall (A21-B3.1).

    Jede nicht-leere Zeile muss ein JSON-Objekt mit bekannter ``collection``
    sein; der optionale ``schema_version``-Stempel darf nicht über dem des
    Codes liegen (Zeilen ohne Stempel stammen aus Versionen ≤ 7 und laufen
    wie bisher durch die Migration). Alles andere ist
    :class:`ArchiveCorrupted` bzw. :class:`StoreSchemaTooNew`.
    """
    try:
        item = json.loads(line)
    except ValueError as exc:
        raise ArchiveCorrupted(
            f"Feedback-Archiv, Zeile {lineno}: ungültiges JSON ({exc})."
        ) from exc
    if not isinstance(item, dict):
        raise ArchiveCorrupted(f"Feedback-Archiv, Zeile {lineno}: kein JSON-Objekt.")
    key = item.get("collection")
    if key not in ARCHIVE_COLLECTIONS:
        raise ArchiveCorrupted(
            f"Feedback-Archiv, Zeile {lineno}: unbekannte collection {key!r}."
        )
    stamp = item.get("schema_version")
    if stamp is not None:
        try:
            version = int(stamp)
        except (TypeError, ValueError) as exc:
            raise ArchiveCorrupted(
                f"Feedback-Archiv, Zeile {lineno}: unparsebarer "
                f"schema_version-Stempel {stamp!r}."
            ) from exc
        if version > FEEDBACK_SCHEMA_VERSION:
            raise StoreSchemaTooNew(
                f"Feedback-Archiv trägt Schema-Stempel {version}, der Code "
                f"kennt nur {FEEDBACK_SCHEMA_VERSION}. Erst die App "
                "aktualisieren — das Archiv wird nicht überschrieben."
            )
    return item


def _corrupt_archive(settings, path, exc) -> ArchiveCorrupted:
    """A21-B3.1: Archiv-Defekt quarantänisieren und fail-closed melden.

    Anders als beim Store wird die Kopie **inhaltsdedupliziert** benannt
    (``archive-<sha16>.jsonl``): Das Archiv wird bei Defekt bei jedem Lese-
    Versuch neu diagnostiziert (Decide, Overview, …) — eine Kopie je Vorfall
    hätte die Quarantäne mit identischen Bytes gefüllt. Der Report wird je
    Inhalt einmal geführt und zählt die Vorfälle (``occurrences``,
    ``first_seen``/``at``). Die Quarantäne darf den Lese-/Schreibpfad nie
    sprengen; gelingt die Kopie nicht, steht das im Fehler.
    """
    copied = False
    occurrences = 1
    first_seen = None
    try:
        raw_bytes = path.read_bytes()
        digest = hashlib.sha256(raw_bytes).hexdigest()
        quarantine = feedback_quarantine_dir(settings)
        quarantine.mkdir(parents=True, exist_ok=True)
        target = quarantine / f"archive-{digest[:16]}.jsonl"
        if not target.exists():
            target.write_bytes(raw_bytes)
        copied = True
        report = quarantine / f"archive-{digest[:16]}.report.json"
        try:
            previous = json.loads(report.read_text(encoding="utf-8"))
            if isinstance(previous, dict):
                occurrences = int(previous.get("occurrences", 1)) + 1
                first_seen = previous.get("first_seen")
        except (OSError, ValueError, TypeError):
            pass
        now_iso = dt.datetime.now(UTC).isoformat()
        report.write_text(
            json.dumps(
                {
                    "at": now_iso,
                    "first_seen": first_seen or now_iso,
                    "source": str(path),
                    "size_bytes": len(raw_bytes),
                    "sha256": digest,
                    "error": str(exc) or type(exc).__name__,
                    "occurrences": occurrences,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except OSError:
        pass
    note = (
        " Der Defekt liegt unverändert in der Quarantäne."
        if copied
        else " Der Defekt konnte nicht für die Quarantäne kopiert werden."
    )
    return ArchiveCorrupted(
        f"Feedback-Archiv ist unlesbar oder beschädigt "
        f"({type(exc).__name__}: {exc}). Der Bestand bleibt unverändert und "
        f"wird nicht überschrieben; eine Bilanz ohne die betroffenen Belege "
        f"wäre eine scheinbar vollständige.{note} Wiederherstellung aus einer "
        "Laufzeit-Sicherung (docs/betrieb/BETRIEB.md)."
    )


def archive_corruption_status(settings) -> dict[str, Any]:
    """Billiger Gesundheitsblick auf das Archiv für ``/api/v1/health``.

    Im Normalfall kostet er nur ein Verzeichnislisting der (leeren)
    Quarantäne. Liegt dort ein Archiv-Report, wird **nur dann** der aktuelle
    Bestand gelesen und gehasht und mit dem gemerkten Defekt verglichen:
    gleiche Bytes heißt weiterhin defekt, andere Bytes (z. B. nach einem
    Restore) heißt wieder gesund. Ein fehlendes Archiv ist der
    Erststart-Zustand — kein Alarm. Health lügt so keinen Gesundzustand,
    ohne bei jedem Request das ganze Archiv zu prüfen.
    """
    status: dict[str, Any] = {
        "corrupted": False,
        "error": None,
        "last_seen": None,
        "quarantine": None,
    }
    try:
        reports = sorted(
            feedback_quarantine_dir(settings).glob("archive-*.report.json"),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return status
    for report in reports:
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        digest = data.get("sha256")
        if not isinstance(digest, str) or not digest:
            continue
        try:
            current = hashlib.sha256(
                feedback_archive_path(settings).read_bytes()
            ).hexdigest()
        except OSError:
            # Datei fehlt (Erststart/absichtlich entfernt) — kein Defekt.
            continue
        if current == digest:
            return {
                "corrupted": True,
                "error": data.get("error"),
                "last_seen": data.get("at"),
                "quarantine": report.name,
            }
    return status


def store_recovery_options(settings) -> dict[str, Any]:
    """S3/A21-B3.1: Was der Betrieb zur Wiederherstellung eines Defekts nutzen kann.

    ``quarantine``: die quarantänierten Defekt-Kopien (neueste zuerst, fünf)
    relativ zum Laufzeitverzeichnis — Store- **und** Archiv-Kopien (A21-B3.1).
    ``backup``: das neueste Laufzeit-Backup (``app/backup.py``) — darin liegt
    der letzte gute Store-Stand; nur, wenn ein Backup-Ziel eingerichtet ist
    (ohne Ziel weiß die App nichts).
    """
    options: dict[str, Any] = {"quarantine": [], "backup": None}
    try:
        quarantine = feedback_quarantine_dir(settings)
        copies = sorted(
            (
                path
                for pattern in ("store-*.json", "archive-*.jsonl")
                for path in quarantine.glob(pattern)
                if path.is_file() and ".report." not in path.name
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )[:5]
        runtime = Path(getattr(settings, "runtime", Path(".")))
        options["quarantine"] = [str(path.relative_to(runtime)) for path in copies]
    except OSError:
        pass
    try:
        from .backup import backup_status

        status = backup_status(settings)
        if status.get("configured"):
            options["backup"] = {
                "dir": status.get("dir"),
                "newest_at": status.get("newest_at"),
                "stale": status.get("stale"),
            }
    except Exception:
        pass
    return options


def _store_digest(store: dict[str, Any]) -> bytes:
    """Kanonischer Fingerabdruck des Stores — Grundlage des Write-Throttles."""
    payload = json.dumps(store, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).digest()


def _prune_and_archive(
    store: dict[str, Any], *, now: dt.datetime | None = None
) -> list[dict[str, Any]]:
    """Retention: Einträge älter als ``FEEDBACK_RETENTION_DAYS`` auslagern.

    Gibt die ausgelagerten Einträge zurück (der Aufrufer archiviert sie als
    JSONL). Felder ohne parsebaren Zeitstempel bleiben erhalten (Altdaten).
    """
    cutoff = (now or dt.datetime.now(UTC)) - dt.timedelta(days=FEEDBACK_RETENTION_DAYS)
    archived: list[dict[str, Any]] = []
    for key, field in (
        ("episodes", "opened_at"),
        ("settlements", "settled_at"),
        ("fills", "tanked_at"),
    ):
        kept = []
        for item in store.get(key, []):
            stamp = _parse_ts(item.get(field))
            if stamp is None or stamp >= cutoff:
                kept.append(item)
            else:
                archived.append({"collection": key, **item})
        store[key] = kept
    return archived


def _read_archive_text(settings, path: Path) -> str:
    """Archiv-Bytes streng lesen — fehlend, unlesbar und defekt getrennt.

    ``FileNotFoundError`` ist der Erststart-Zustand und wird als leerer Text
    zurückgegeben; jeder andere OSError und defektes UTF-8 werden über
    :func:`_corrupt_archive` diagnostiziert (Quarantäne + fail-closed).
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise _corrupt_archive(settings, path, exc) from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _corrupt_archive(settings, path, exc) from exc


def _append_archive(settings, items: list[dict[str, Any]]) -> None:
    """Retention-Einträge ins Archiv — atomar veröffentlicht (A21-B3.1).

    Publikationsvertrag des Hotstore-/Archiv-Handovers (siehe
    :func:`locked_store`): Das Archiv wird **zuerst** atomar ersetzt
    (``os.replace`` — Leser sehen entweder den alten oder den neuen
    vollständigen Bestand, nie eine halbe Zeile), danach erst der Store ohne
    die ausgelagerten Einträge. Früher wurde die Datei im Anhang-Modus
    geschrieben: Ein Abbruch mitten im Schreiben hinterließ eine
    abgeschnittene Zeile am Dateiende, die das Lesen still übersprang.

    Der neue Bestand wird aus dem alten **streng** neu gebaut — ein
    beschädigtes Archiv wird nicht fortgeschrieben (fail-closed), und
    Zeilen, deren Identität (``id``/``snapshot_id``) schon existiert, werden
    durch die letzte Fassung ersetzt („Wiederanlauf nach Unterbrechung“:
    Einträge, die archiviert, aber deren Store-Speicherung abgebrochen
    wurde, werden beim nächsten Lauf erkannt, statt das Archiv mit
    Dubletten wachsen zu lassen).
    """
    if not items:
        return
    path = feedback_archive_path(settings)
    text = _read_archive_text(settings, path)
    # Bestehende Zeilen unverändert übernehmen (kein Neu-Serialisieren der
    # Altbestände), dedupliziert über die Identität: erste Position,
    # letzter Inhalt — dieselbe Semantik wie _merge_by_id beim Lesen.
    lines: list[str] = []
    index: dict[tuple[str, Any], int] = {}
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = _parse_archive_line(line, lineno)
        except ArchiveCorrupted as exc:
            raise _corrupt_archive(settings, path, exc) from exc
        identity = _archive_identity(item)
        if identity is not None and identity in index:
            lines[index[identity]] = line
        else:
            if identity is not None:
                index[identity] = len(lines)
            lines.append(line)
    for item in items:
        stamped = {
            "collection": item["collection"],
            "schema_version": FEEDBACK_SCHEMA_VERSION,
            **{k: v for k, v in item.items() if k != "collection"},
        }
        line = json.dumps(stamped, ensure_ascii=False, default=str)
        identity = _archive_identity(stamped)
        if identity is not None and identity in index:
            lines[index[identity]] = line
        else:
            if identity is not None:
                index[identity] = len(lines)
            lines.append(line)
    payload = "".join(line + "\n" for line in lines)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".archive.jsonl.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = handle.name
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def load_archive_records(settings) -> dict[str, list]:
    """JSONL-Archiv der 90-Tage-Retention — streng gelesen (A21-B3.1).

    Fehlend → leere Sammlungen (Erststart; die Datei entsteht erst mit der
    ersten Auslagerung). Alles andere — unlesbar, defektes UTF-8, ungültige
    JSON-Zeile, unbekanntes Schema, zu neuer Stempel — ist ein benannter
    Zustand statt einer stillen Teilbilanz: :class:`ArchiveCorrupted` bzw.
    :class:`StoreSchemaTooNew` (Vertrag: :class:`ArchiveCorrupted`).
    """
    collections: dict[str, list] = {"episodes": [], "fills": [], "settlements": []}
    path = feedback_archive_path(settings)
    text = _read_archive_text(settings, path)
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = _parse_archive_line(line, lineno)
        except ArchiveCorrupted as exc:
            raise _corrupt_archive(settings, path, exc) from exc
        collections[item["collection"]].append(
            {k: v for k, v in item.items() if k not in ("collection", "schema_version")}
        )
    migrated = migrate_store(
        {
            "schema_version": 1,
            "episodes": collections["episodes"],
            "fills": collections["fills"],
            "settlements": collections["settlements"],
            "audit": [],
        }
    )
    return {
        "episodes": migrated.get("episodes") or [],
        "fills": migrated.get("fills") or [],
        "settlements": migrated.get("settlements") or [],
    }


def _merge_by_id(hot: list, archived: list, id_key: str) -> list:
    """Archive first, then hot — duplicate ``id_key`` keeps the hot row."""
    by_id: dict[Any, dict] = {}
    order: list[Any] = []
    anon = 0
    for item in list(archived) + list(hot):
        if not isinstance(item, dict):
            continue
        ident = item.get(id_key)
        if ident:
            if ident not in by_id:
                order.append(ident)
            by_id[ident] = item
        else:
            anon += 1
            order.append(("anon", anon, item))
    out = []
    for key in order:
        if isinstance(key, tuple):
            out.append(key[2])
        else:
            out.append(by_id[key])
    return out


def ledger_from_store(hot: dict[str, Any], settings) -> dict[str, Any]:
    """Hot store plus ``archive.jsonl`` — ohne den Store erneut zu lesen.

    A21-B2.2 (#203): ``load_ledger`` las den Store und das Archiv je Aufruf;
    ``/overview`` rief das über ``decide`` und ``stats_summary`` zweimal. Der
    gemeinsame Lesezustand (``app/read_state.py``) lädt den **heißen** Store
    einmal und baut daraus denselben Ledger wie :func:`load_ledger`.

    A21-B3.1: Die Reihenfolge ist Teil des Handover-Vertrags — **erst** der
    heiße Store (Parameter, schon gelesen), **dann** das Archiv. Zusammen mit
    der Schreibreihenfolge in :func:`locked_store` (Archiv zuerst, atomar)
    sieht jeder Lesevorgang einen vollständigen Ledger: kein Verlust, keine
    Vermischung unvereinbarer Stände, Duplikate gewinnt der heiße Stand.
    """
    archived = load_archive_records(settings)
    return {
        "schema_version": hot.get("schema_version"),
        "episodes": _merge_by_id(hot.get("episodes") or [], archived["episodes"], "id"),
        "fills": _merge_by_id(hot.get("fills") or [], archived["fills"], "id"),
        "settlements": _merge_by_id(
            hot.get("settlements") or [], archived["settlements"], "snapshot_id"
        ),
        "audit": hot.get("audit") or [],
        # Replay-Evidenz und Frühkalibrierung leben nur im Hot-Store; ohne
        # Weitergabe bliebe der reale Lese-/Entscheidungspfad dauerhaft blind.
        "replay": hot.get("replay") or {},
        "calibration": hot.get("calibration") or {},
    }


def load_ledger(settings) -> dict[str, Any]:
    """Hot store plus ``archive.jsonl`` for year/all-time/M7 (F3).

    Writes, diary and the live episode list stay on ``load_store`` (90-day
    hot window). Hot wins on duplicate ``id`` / ``snapshot_id``.
    """
    return ledger_from_store(load_store(settings), settings)


def load_store(settings) -> dict[str, Any]:
    """Lädt den Feedback-Store — trennt Erststart von Defekt (S3).

    * **Datei fehlt** → Erststart: leerer Store (wie bisher).
    * **Datei vorhanden, aber unlesbar, ungültiges JSON oder kein Store**
      → Defekt: ``StoreCorrupted``. Der Bestand wird unverändert in eine
      Quarantäne-Kopie gelegt (``feedback_quarantine_dir``) und bleibt, wo
      er liegt; alle weiteren Writes schlagen mit demselben Fehler fehl
      statt den Defekt mit einem leeren Zustand zu überschreiben (stiller
      Datenverlust).
    * **Datei größer als ``FEEDBACK_MAX_BYTES``** → ``StoreTooLarge``.
    """
    path = feedback_path(settings)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return _empty_feedback_store()
    except (OSError, ValueError) as exc:
        # Selbst das ``stat`` schlägt fehl (Rechte, Dateisystem-Zustand):
        # „fehlt“ von „defekt“ lässt sich nicht trennen — fail-closed,
        # kein leerer Store.
        raise _corrupt_feedback_store(settings, path, exc) from exc
    if stat.st_size > FEEDBACK_MAX_BYTES:
        raise StoreTooLarge(
            f"Feedback-Store zu groß ({stat.st_size} Bytes > "
            f"{FEEDBACK_MAX_BYTES}) — Retention/Archivierung prüfen."
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise _corrupt_feedback_store(settings, path, exc) from exc
    if not isinstance(raw, dict) or "episodes" not in raw:
        raise _corrupt_feedback_store(
            settings,
            path,
            ValueError("kein Feedback-Store (ungültige JSON-Struktur)"),
        )
    # B2: erst auf die aktuelle Schema-Version bringen — ein Altbestand
    # ohne ``schema_version`` wird dadurch nie mehr still falsch gelesen.
    store = migrate_store(raw)
    loaded = {
        "schema_version": store["schema_version"],
        "episodes": store.get("episodes") or [],
        "fills": store.get("fills") or [],
        "settlements": store.get("settlements") or [],
        # A3: Audit-Spur (Storno-Vermerke) bleibt beim Laden erhalten —
        # sonst ginge die Nachvollziehbarkeit eines Stornos still verloren.
        "audit": store.get("audit") or [],
    }
    # A21-B5.4: Replay-Evidenz und Früh-Kalibrierung sind eigene, auditierbare
    # Bereiche. Sie werden geprüft übernommen — nie in die Live-Sammlungen
    # gemischt und nie still verworfen.
    replay = store.get("replay")
    if isinstance(replay, dict):
        entries = replay.get("settlements")
        loaded["replay"] = {
            **replay,
            "settlements": (
                [entry for entry in entries if isinstance(entry, dict)]
                if isinstance(entries, list)
                else []
            ),
            "runs": (
                replay.get("runs") if isinstance(replay.get("runs"), list) else []
            ),
        }
    calibration = store.get("calibration")
    if isinstance(calibration, dict):
        loaded["calibration"] = {
            str(key): value
            for key, value in calibration.items()
            if isinstance(value, dict)
        }
    return loaded


def save_store(settings, store: dict[str, Any]) -> None:
    atomic_json(feedback_path(settings), store)


def _is_gray_zone(settlement: dict[str, Any]) -> bool:
    """Grauzone mit Schattenwertung — keine Empfehlung, aber auch kein Mangel."""
    return settlement.get("void_reason") == "gray_zone"


def _same_advice(a: dict, b: dict) -> bool:
    """Ist der neue Snapshot nur die **Bestätigung** der letzten Entscheidung?

    Gleiche Aktion, gleiche Station (und Ausweichstation), gleicher
    Kraftstoff, gleicher Ablehnungsgrund — und innerhalb von
    ``SNAPSHOT_COLLAPSE_MINUTES``. Ablehnungen (``no_advice``) kennen dieses
    Zeitfenster nicht: Sie tragen keine Messung, ihr wiederholtes Bestätigen
    ist kein neuer Eintrag. Ausnahme ist die Grauzone — sie wird im Schatten
    gemessen.
    """
    if not a or not b:
        return False
    action_match = a.get("action") == b.get("action")
    station_match = a.get("station_id") == b.get("station_id")
    alt_match = a.get("alt_station_id") == b.get("alt_station_id")
    fuel_match = a.get("fuel") == b.get("fuel")
    try:
        t_a = dt.datetime.fromisoformat(a.get("emitted_at", "").replace("Z", "+00:00"))
        t_b = dt.datetime.fromisoformat(b.get("emitted_at", "").replace("Z", "+00:00"))
        delta_m = abs((t_b - t_a).total_seconds()) / 60.0
    except Exception:
        delta_m = 999.0
    if not (action_match and station_match and alt_match and fuel_match):
        return False
    # Grauzone mit Schattenwertung: Hier wird gemessen, also zählen wie bei
    # einer Empfehlung Fenster und Zeitabstand (``SHADOW_COLLAPSE_MINUTES``). Der Text
    # trägt die Prozentzahl und wechselt mit jedem Prozentpunkt; er trennt
    # deshalb keine zwei Zeilen.
    shadow = shadow_view(a) is not None and shadow_view(b) is not None
    # Der Grund gehört zur Aussage: Wechselt er (etwa von „keine Prognose“ auf
    # „Preislage unentschieden“), ist das eine neue Zeile — in der alten stünde
    # sonst der falsche Grund.
    if not shadow and a.get("decline_reason") != b.get("decline_reason"):
        return False
    # Phase 0: Ein anderes **benanntes** Profil ist eine andere Aussage —
    # dieselbe Regel wie der Hysterese-Kontext
    # (``app.decide._same_decision_context``): Zeilen ohne Profil bleiben mit
    # allem vergleichbar, zwei verschiedene benannte Profile trennen. Sonst
    # schluckte die Zeile des ersten Profils die Bestätigung des zweiten, und
    # das zweite fände nie eine eigene Vorgeschichte.
    profile_a, profile_b = a.get("profile_id"), b.get("profile_id")
    if profile_a and profile_b and str(profile_a) != str(profile_b):
        return False
    # B4.2: the visible suffix start moves as the clock advances, but the
    # executable decision remains the same local block. Collapse on the
    # canonical block identity, not on a past/future sample label.
    if a.get("action") != "no_advice" or shadow:
        block_a = a.get("window_block_start") or a.get("window_start")
        block_b = b.get("window_block_start") or b.get("window_start")
        if block_a != block_b:
            return False
    # Ein A/B-Wechsel ist eine neue Messbedingung. Er darf nicht mit der
    # früheren Roh-/PIT-Zeile kollabieren, selbst wenn die Tabellen-Aktion
    # zufällig identisch blieb.
    if snapshot_calibration_state(a) != snapshot_calibration_state(b):
        return False
    # A21-B5.1: Dasselbe gilt für einen Vertragswechsel des Gültigkeits-
    # bereichs (Kraftstoff, Modellvertrag, Kalibrierungsmodus,
    # Entscheidungsvertrag, Regime-Bezug) — eine neue Messbedingung.
    if not same_gate_context(snapshot_gate_context(a), snapshot_gate_context(b)):
        return False
    # Eine erneut bestätigte Ablehnung ist keine neue Entscheidung: Es gibt
    # keinen Vergleichspreis, nichts zu messen. Sie wird ohne Zeitfenster
    # kollabiert — sonst schriebe jede Abfrage eines offenen Fensters einen
    # eigenen „keine Empfehlung“-Eintrag ins Ledger (bei 30 Minuten Abstand
    # greift die 30-Minuten-Regel nicht mehr: ``delta_m < 30``), und das
    # Tagebuch füllte sich mit Zeilen, die alle dasselbe sagen. Die
    # 30-Minuten-Regel gilt weiter für Handlungsempfehlungen, wo jeder
    # Emit-Zeitpunkt einen eigenen Ankerpreis und damit eine eigene Messung
    # trägt.
    if a.get("action") == "no_advice" and not shadow:
        return True
    return delta_m < (SHADOW_COLLAPSE_MINUTES if shadow else SNAPSHOT_COLLAPSE_MINUTES)


def _open_episode(store: dict[str, Any]) -> dict[str, Any] | None:
    for ep in store.get("episodes", []):
        if ep.get("status") in ("open", "waiting", "due"):
            return ep
    return None


def _parse_ts(value: Any) -> dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp


def estimate_p(store: dict[str, Any], action: str) -> float | None:
    """Interne sequenzielle P-Schätzung je Aktion (Konzept §5.1, §0.4).

    Schrumpfungs-Schätzer über bereits gesettelte Snapshots derselben Aktion:
    p = (hits + k·0,5) / (n + k), k = 10. Bei n = 0 also 0,5 (uninformativ),
    mit wachsendem n nähert sich p der empirischen Trefferquote. Die Schätzung
    wird zum Emit-Zeitpunkt aus *früheren* Settlements gebildet (expanding
    window) — der Brier-Score darüber ist damit ehrlich sequenziell, nicht
    in-sample. Angezeigt wird p erst nach dem M7-Gate (n ≥ 100, Brier < 0,25);
    gespeichert wird es immer, sonst könnte das Gate nie öffnen.
    """
    track = action_track_record(store, action)
    if track is None:
        return None
    return track["p"]


def action_track_record(store: dict[str, Any], action: str) -> dict[str, Any] | None:
    """Gibt {'p': Schätzer, 'n': bewertete Settlements} je Aktion zurück."""
    if action not in ("wait", "refuel_now", "refuel_elsewhere"):
        return None
    episodes = store.get("episodes", [])
    by_id = {s["id"]: s for ep in episodes for s in ep.get("snapshots", [])}
    n = 0
    hits = 0.0
    for s in store.get("settlements", []):
        if s.get("outcome") not in ("win", "loss", "tie"):
            continue
        snap = by_id.get(s.get("snapshot_id"))
        if not snap or snap.get("action") != action:
            continue
        n += 1
        hits += outcome_credit(s.get("outcome"))
    return {
        "p": round((hits + P_PRIOR_WEIGHT * 0.5) / (n + P_PRIOR_WEIGHT), 4),
        "n": n,
    }


def snapshot_p_source(snap: dict[str, Any] | None) -> str:
    """Herkunft der P-Schätzung eines Snapshots (O5) — defensiv.

    Migrierte Stores tragen ``p_source``; handgebaute Stores (Tests, alte
    Exporte) nicht. Die Rekonstruktion folgt derselben Regel wie die
    Migration 4 → 5: gespeicherte Verteilungs-P → ``verteilung``, nur
    ``p_correct`` → ``basisrate`` (der alte Fallback in ``record_snapshot``),
    sonst ``keine``. Eine explizit gespeicherte Quelle gewinnt immer.
    """
    if not isinstance(snap, dict):
        return "keine"
    stored = snap.get("p_source")
    if stored in P_SOURCES:
        return stored
    if _to_float(snap.get("p_besser")) is not None:
        return "verteilung"
    if _to_float(snap.get("p_correct")) is not None:
        return "basisrate"
    return "keine"


def snapshot_source(snap: dict[str, Any] | None) -> str:
    """Herkunft eines Snapshots (``live``/``replay``) — Altbestand ist ``live``.

    ``live`` heißt „im Betrieb ausgespielt“; das ist für Altbestand die
    einzige belegte Aussage (die Zeilen sind entstanden, als es keinen Replay
    gab). ``replay`` markiert nachgerechnete Historie.
    """
    if not isinstance(snap, dict):
        return DEFAULT_ADVICE_SOURCE
    source = str(snap.get("source") or "").strip().lower()
    return source if source in ADVICE_SOURCES else DEFAULT_ADVICE_SOURCE


def snapshot_calibration_state(snap: dict[str, Any] | None) -> str:
    """B2-A/B-Gruppe am Emit-Zeitpunkt, mit ehrlichem Altbestand-Fallback."""
    if not isinstance(snap, dict):
        return "unknown"
    state = snap.get("forecast_calibration_state")
    return state if state in FORECAST_CALIBRATION_STATES else "unknown"


def snapshot_gate_context(snap: dict[str, Any] | None) -> dict[str, Any]:
    """A21-B5.1: Vertragskontext eines Snapshots, Altbestand ehrlich ``unknown``.

    Neue Snapshots tragen ``gate_context`` (fünf Vertragsfelder); Altbestand
    ohne Feld wird **nicht** rückwirkend zu einer nachgewiesenen Kohorte
    erklärt, sondern bildet die eigene ``unknown``-Kohorte (Issue 211).
    """
    if not isinstance(snap, dict):
        return normalize_gate_context(None)
    return normalize_gate_context(snap.get("gate_context"))


def gate_provenance_complete(context: Any) -> bool:
    """Vollständige Herkunft = kein Vertragsfeld ist ``unknown``.

    ``regime_ref=None`` („noch keine bestätigte Kante“) ist dabei eine
    **bekannte** Angabe; nur der Altbestand-Marker ``unknown`` fehlt.
    """
    ctx = normalize_gate_context(context)
    return (
        all(
            ctx[field] != UNKNOWN
            for field in GATE_CONTRACT_FIELDS
            if field != "regime_ref"
        )
        and ctx["regime_ref"] != UNKNOWN
    )


def select_gate_cohort(advice: dict[str, Any], context: Any) -> dict[str, Any]:
    """Gate-Ergebnis einer ``compute_advice_stats``-Antwort für einen Kontext.

    Exakte Vertragsgleichheit — kein Beimischen fremder Kohorten. Ohne
    passende Evidenz liefert ein ehrlicher Leerblock (``match=False``,
    ``calibrated=False``) statt eines fremden Verdicts.
    """
    key = gate_context_key(context)
    for entry in advice.get("gate_cohorts") or []:
        if entry.get("context_key") == key:
            return {**entry, "match": True}
    empty = _empty_gate_block(
        normalize_gate_context(context),
        rows=[],
        has_other=bool(advice.get("gate_cohorts")),
        calibration=advice.get("early_calibration"),
    )
    return {
        "context": normalize_gate_context(context),
        "context_key": key,
        "provenance_complete": gate_provenance_complete(context),
        "match": False,
        **empty,
        "release_ready": False,
        "calibrated": False,
    }


_GATE_VIEW_KEYS = (
    "gate_n",
    "gate_brier",
    "gate_brier_ci",
    "gate_ref_base",
    "gate_ref_climate",
    "gate_reliability_slope",
    "gate_reliability_slope_ci",
    "gate_reliability_ok",
    "gate_bias",
    "gate_bias_ci",
    "gate_bias_ok",
    "gate_skill_diff",
    "gate_skill_diff_ci",
    "gate_skill_ok",
    "gate_reliability_bins",
    "n_day_blocks",
    "gate_n_effective",
    "gate_max_day_share",
    "statistical_verdict",
    "calibrated",
    "calibrated_early",
    "release_ready",
    "gate_stage",
    "gate_stage_label",
    "gate_n_live",
    "gate_n_replay",
    "gate_min_early",
    "gate_min_full",
    "early_calibration",
    "gate_status",
    "brier_score",
    "provisional",
    "estimated_days_remaining",
)


def advice_for_context(advice: dict[str, Any], context: Any) -> dict[str, Any]:
    """Kopie einer ``compute_advice_stats``-Antwort für einen Vertragskontext.

    Die Top-Level-Gate-Felder werden durch die Ergebnisse **dieser** Kohorte
    ersetzt (``gate_context_source="requested"``) — die GUI zeigt damit die
    Güte des Gültigkeitsbereichs der aktuellen Auswahl, getrennt von der
    historischen Gesamtgüte (``gate_cohorts``, ``brier_all_*``, ``n_all``).
    Der Cache-Lesezustand bleibt unangetastet (nur Kopie).
    """
    entry = select_gate_cohort(advice, context)
    view = dict(advice)
    for key in _GATE_VIEW_KEYS:
        if key in entry:
            view[key] = entry[key]
    view["gate_context"] = normalize_gate_context(context)
    view["gate_context_key"] = gate_context_key(context)
    view["gate_context_source"] = "requested"
    view["gate_provenance_complete"] = entry.get("provenance_complete", False)
    view["gate_match"] = entry.get("match", False)
    return view


def _decline_code_input(snapshot_data: dict[str, Any], action: Any) -> str | None:
    """Schema 8: Ablehnungscode nur bei ``no_advice`` und nur aus dem Vokabular.

    Fehlt der Code (Alt-Client), wird er — wie bei der Migration — aus dem
    mitgelieferten Klartext rekonstruiert, sonst bleibt er None.
    """
    if action != "no_advice":
        return None
    code = snapshot_data.get("decline_code")
    if isinstance(code, str) and code in DECLINE_CODES:
        return code
    return decline_code_from_text(snapshot_data.get("decline_reason"))


def _blocking_reasons_input(raw: Any) -> list[str] | None:
    """Schema 8: Sperrgründe der Freigabekette — Liste kurzer Codes oder None.

    None heißt „nicht übermittelt“ (Alt-Client); eine leere Liste heißt
    „Kette war frei“. Beides bleibt unterscheidbar. Fremde Typen und
    überlange Einträge fallen heraus, die Liste ist dedupliziert und auf
    32 Einträge begrenzt (Store-Hygiene).
    """
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        return None
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        code = item.strip()
        if not code or len(code) > 40 or code in out:
            continue
        out.append(code)
        if len(out) >= 32:
            break
    return out


def _profile_id_input(raw: Any) -> str | None:
    """Schema 8: optionale Profil-Kennung des Entscheidungskontexts (≤ 64 Zeichen)."""
    if raw is None:
        return None
    text = str(raw).strip()
    return text[:64] if text else None


def _peek_confirmation(
    settings,
    snapshot_data: dict[str, Any],
    clock=None,
    store: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """O26: Sperrenfreier Vorblick — ändert dieser Snapshot den Store nicht?

    Der ``/decide``-Poll läuft über diesen Aufruf, und die GUI pollt ihn.
    Vorher nahm jeder Poll die exklusive Store-Sperre, auch wenn am Ende
    ``_same_advice`` feststellte, dass nichts zu schreiben war: Ein Beleg
    (Schreibpfad) wartete dann hinter einer Abfrage, die nichts ändert.

    Der Vorblick liest den Store **ohne** Sperre (``atomic_json`` schreibt
    über ``os.replace``, ein Leser sieht also immer einen ganzen Stand) und
    prüft dieselben Bedingungen, unter denen der Pfad unter Sperre ohne
    Änderung zurückkehrt:

    - es gibt eine offene Episode (sonst entstünde eine neue — Schreibvorgang),
    - ihr letzter Snapshot ist dieselbe Entscheidung (``_same_advice``),
    - keine Episode läuft gerade ab (der Ablauf ändert ``status``/``closed_at``).

    Trifft alles zu, ist ``(store, episode)`` die Antwort — ohne Sperre.
    Sonst ``None``: Dann entscheidet der volle Pfad unter Sperre, inklusive
    erneuter Prüfung. Ein Wettlauf zwischen Vorblick und Schreibvorgang ist
    damit harmlos: Der Vorblick kann nur „keine Änderung" sagen, wenn sie zum
    Lesezeitpunkt galt; die Sperre übernimmt, sobald Zweifel bestehen.
    """
    if store is None:
        try:
            store = load_store(settings)
        except Exception:
            # Zu groß, unlesbar, Schema zu neu: Der Pfad unter Sperre meldet
            # es mit demselben Fehler — der Vorblick entscheidet nichts.
            return None
    now_str = _now_iso(clock)
    clock_now = clock() if clock else dt.datetime.now(UTC)
    for ep in store.get("episodes", []):
        if ep.get("status") not in ("open", "waiting", "due"):
            continue
        opened = _parse_ts(ep.get("opened_at"))
        if opened is None:
            continue
        age_h = (clock_now - opened).total_seconds() / 3600.0
        if age_h > EPISODE_MAX_HOURS:
            return None  # Ablauf setzt status/closed_at → Schreibvorgang
    ep = _open_episode(store)
    if not ep or not ep.get("last_snapshot"):
        return None  # neue Episode bzw. erster Snapshot → Schreibvorgang
    probe = {
        "action": snapshot_data.get("action", "no_advice"),
        "station_id": snapshot_data.get("station_id"),
        "alt_station_id": snapshot_data.get("alt_station_id"),
        "fuel": snapshot_data.get("fuel", "e10"),
        "decline_reason": snapshot_data.get("decline_reason"),
        "decline_code": snapshot_data.get("decline_code"),
        "shadow_p_wait": snapshot_data.get("shadow_p_wait"),
        "window_start": snapshot_data.get("window_start"),
        "window_block_start": snapshot_data.get("window_block_start"),
        "forecast_calibration_state": snapshot_data.get("forecast_calibration_state"),
        # A21-B5.1: Ein Vertragswechsel ist eine neue Messbedingung und darf
        # nicht als „dieselbe Entscheidung“ kollabieren.
        "gate_context": snapshot_data.get("gate_context"),
        "emitted_at": now_str,
    }
    if not _same_advice(ep["last_snapshot"], probe):
        return None
    return store, ep


def record_snapshot(
    settings,
    snapshot_data: dict[str, Any],
    clock=None,
    store: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Registriert einen Snapshot nach der 30-min-Kollabierungsregel (§5.4).

    Gibt (store, episode) zurück. Die interne P-Schätzung (estimate_p) wird
    aus früheren Settlements gebildet und immer gespeichert — angezeigt wird
    sie erst nach dem M7-Gate.

    Bestätigt der Aufruf die letzte Entscheidung (``_same_advice``), ändert
    das **nichts am Store**: kein Merge, kein Schreiben. Eine **Ablehnung**
    (``no_advice``) wird dabei zeitunabhängig kollabiert — sie ist kein
    Vorschlag, sondern der Zustand „diesmal nichts zu vergleichen“: genau
    eine Zeile je Episode. (Sonst füllte jede Abfrage eines offenen Fensters
    das Tagebuch mit identischen Zeilen, und der „nicht bewertbar“-Zähler
    zählte Abfragen statt Entscheidungen.)

    Der Schreibverzicht ist zugleich die Bedingung dafür, dass die
    ETag-Revalidierung von ``/overview`` greift: ``data_version`` liest den
    mtime-Wert dieses Stores — schriebe jeder Aufruf, wäre das ETag der
    Antwort schon beim Ausliefern veraltet und jede Aktualisierung liefe in
    ein 200 samt Neuberechnung (B7).

    O26: Derselbe Schreibverzicht gilt jetzt auch der **Sperre**. Eine
    Bestätigung läuft über ``_peek_confirmation`` sperrenfrei; die Sperre
    wird nur noch genommen, wenn der Aufruf den Store wirklich ändern kann.

    A21-B2.2 (#203): ``store`` ist der **bereits gelesene** heiße Store des
    Lesezustands. Der Vorblick benutzt ihn statt eines zweiten ``load_store``
    — Entscheidung und Snapshot-Zeile beschreiben damit denselben Stand. Der
    Schreibpfad lädt unter Sperre neu (ein fremder Beleg darf nicht
    überschrieben werden), der Vorblick bleibt wie zuvor unverbindlich.
    """
    confirmed = _peek_confirmation(settings, snapshot_data, clock, store=store)
    if confirmed is not None:
        return confirmed
    with locked_store(settings, now=clock() if clock else None) as store:
        now_str = _now_iso(clock)
        clock_now = clock() if clock else dt.datetime.now(UTC)

        # 1. Prüfe abgelaufene Episoden
        for ep in store.get("episodes", []):
            if ep.get("status") in ("open", "waiting", "due"):
                opened = _parse_ts(ep.get("opened_at"))
                if opened is None:
                    continue
                age_h = (clock_now - opened).total_seconds() / 3600.0
                if age_h > EPISODE_MAX_HOURS:
                    ep["status"] = "expired"
                    ep["closed_at"] = now_str

        ep = _open_episode(store)
        action = snapshot_data.get("action", "no_advice")

        # Verteilungs-P (§4.1/§4.2): dieselbe Zahl, die das UI nach dem
        # M7-Gate zeigt. Fehlt sie (Altbestand, kein Modell), fällt die
        # gespeicherte Schätzung auf die interne Ledger-Quote zurück.
        # O5: Die Quelle steht je Zeile dabei (``p_source``) — der Brier wird
        # je Quelle getrennt ausgewiesen und das M7-Gate rechnet nur über
        # Verteilungs-P. Eine nicht-finite Verteilungs-P ist keine Messung
        # und fällt ebenfalls auf die Basisrate zurück.
        p_dist = _to_float(snapshot_data.get("p_besser"))
        if p_dist is not None:
            p_besser = p_dist
            p_source = "verteilung"
        else:
            p_besser = estimate_p(store, action)
            p_source = "basisrate" if p_besser is not None else "keine"

        # O1: Auch der Snapshot nennt keine erfundene Uhrzeit. ``decide``
        # schickt die gemessene Stunde (Europe/Berlin, mit Minutenanteil);
        # fehlt sie, ist der Emit-Zeitpunkt die Quelle — nicht 12 Uhr.
        snap_hour = _to_float(snapshot_data.get("clock_hour"))
        if snap_hour is None:
            snap_hour = _local_hour_fraction(clock_now)

        state_raw = snapshot_data.get("forecast_calibration_state")
        calibration_state = (
            state_raw if state_raw in FORECAST_CALIBRATION_STATES else "unknown"
        )
        # A21-B5.1: Vertragskontext einmal normalisiert — fehlt die Angabe
        # (Alt-Clients, Tests), bleibt der Kontext ehrlich ``unknown``.
        gate_context = normalize_gate_context(snapshot_data.get("gate_context"))

        # Wiederholte Messung derselben Ablehnung: zählt in der Schattenwertung,
        # aber nicht als neue Zeile im Tagebuch.
        last_seen = (ep or {}).get("last_snapshot") or {}
        shadow_repeat = (
            shadow_view(last_seen) is not None
            and shadow_view({**snapshot_data, "action": action}) is not None
            and last_seen.get("station_id") == snapshot_data.get("station_id")
            and last_seen.get("fuel", "e10") == snapshot_data.get("fuel", "e10")
        )

        snap_id = _uid("snap")
        snap = {
            "id": snap_id,
            "emitted_at": now_str,
            "clock_hour": snap_hour,
            "action": action,
            "city": snapshot_data.get("city"),
            "station_id": snapshot_data.get("station_id"),
            "station_name": snapshot_data.get("station_name"),
            "alt_station_id": snapshot_data.get("alt_station_id"),
            "alt_station_name": snapshot_data.get("alt_station_name"),
            # O9: actual receipt economics must retain its original reference
            # price and estimated route assumptions; old snapshots remain null.
            "elsewhere_economics": snapshot_data.get("elsewhere_economics"),
            "price_now": snapshot_data.get("price_now"),
            "window_start": snapshot_data.get("window_start"),
            "window_end": snapshot_data.get("window_end"),
            "window_block_start": snapshot_data.get("window_block_start"),
            "window_start_hour": snapshot_data.get("window_start_hour"),
            "window_end_hour": snapshot_data.get("window_end_hour"),
            "expected_price": snapshot_data.get("expected_price"),
            "expected_min_price": snapshot_data.get("expected_min_price"),
            "expected_saving_eur": snapshot_data.get("expected_saving_eur", 0.0),
            "expected_saving_median_eur": snapshot_data.get(
                "expected_saving_median_eur", 0.0
            ),
            "expected_net_saving_eur": snapshot_data.get("expected_net_saving_eur"),
            "reachable_quantile": snapshot_data.get("reachable_quantile"),
            # Grund der Ablehnung in Klartext (nur bei ``no_advice``): Das
            # Tagebuch zeigt damit „warum“, nicht nur „keine Empfehlung“.
            "decline_reason": snapshot_data.get("decline_reason"),
            # Phase 0 (Schema 8): dieselbe Ablehnung als Code, die Sperrgründe
            # der Freigabekette zum Emit-Zeitpunkt und der optionale
            # Profil-Bezug des Kontexts. Nur bekannte Codes werden
            # übernommen; fehlt die Liste (Alt-Client), bleibt sie None.
            "decline_code": _decline_code_input(snapshot_data, action),
            # Grauzone: P(Warten lohnt), nur für die Schattenwertung.
            "shadow_p_wait": _to_float(snapshot_data.get("shadow_p_wait")),
            "shadow_repeat": shadow_repeat,
            "blocking_reasons": _blocking_reasons_input(
                snapshot_data.get("blocking_reasons")
            ),
            # Schattenmessung bei rotem Güte-Gate: Die Tabelle hat gerechnet,
            # der Nutzer hat die Handlung aber nicht als Empfehlung gesehen.
            "shadow_quality_gate": bool(snapshot_data.get("shadow_quality_gate")),
            "profile_id": _profile_id_input(snapshot_data.get("profile_id")),
            "p_besser": p_dist,
            "p_correct": p_besser,
            # O5: Herkunft der gespeicherten Schätzung — ``p_besser`` ist die
            # bereinigte Verteilungs-P (nicht-finite Angaben sind keine
            # Messung und landen nicht im Ledger).
            "p_source": p_source,
            # 0.95.0 Entkopplung: die Event-P aus dem Entscheidungspfad
            # (und optional Platt-kalibriert) wird **zusätzlich** festgehalten
            # — ``p_besser``/``p_correct`` tragen den effektiven Wert des
            # publizierten Modus (``raw`` zählt exakt den historischen Wert
            # weiter). Fehlen die Felder (Alt-Client), bleiben sie ``None``:
            # Keine stillschweigende Umdeutung historischer ``raw``-Zeilen.
            "decision_probability_mode": _decision_mode_input(
                snapshot_data.get("decision_probability_mode")
            ),
            "decision_probability_requested_mode": _decision_mode_input(
                snapshot_data.get("decision_probability_requested_mode")
            ),
            "decision_probability": _to_float(
                snapshot_data.get("decision_probability")
            ),
            "decision_probability_raw": _to_float(
                snapshot_data.get("decision_probability_raw")
            ),
            "decision_probability_decoupled": _to_float(
                snapshot_data.get("decision_probability_decoupled")
            ),
            "decision_probability_calibrated": _to_float(
                snapshot_data.get("decision_probability_calibrated")
            ),
            "decision_probability_fallback": (
                str(snapshot_data.get("decision_probability_fallback")).strip()
                if snapshot_data.get("decision_probability_fallback")
                else None
            ),
            "decision_saving_ct": _to_float(snapshot_data.get("decision_saving_ct")),
            # B2: Der Brier muss den technischen Zustand zum *damaligen*
            # Emit-Zeitpunkt tragen, sonst ist A/B nur eine nachträgliche
            # Behauptung. ``unknown`` bleibt von Altbeständen getrennt.
            "forecast_calibration_state": calibration_state,
            "liters_assumed": snapshot_data.get("liters_assumed", 40.0),
            "liters_requested": snapshot_data.get("liters_requested"),
            "quantity_mode": snapshot_data.get("quantity_mode", "physical"),
            "quantity_source": snapshot_data.get("quantity_source"),
            # Der Nutzenvertrag erklärt die Kachel und ist das größte Feld. Bei
            # einer Wiederholung steht er schon in der ersten Zeile.
            "benefit_contract": None
            if shadow_repeat
            else snapshot_data.get("benefit_contract"),
            "fuel": snapshot_data.get("fuel", "e10"),
            # Konzepteigene Felder (Prüfstand §3.7): Fahrtmodus und
            # Deadline müssen im Store landen, sonst sind spätere
            # Auswertungen (Dedicated? Deadline-Druck?) unmöglich.
            "trip_mode": snapshot_data.get("trip_mode"),
            "latest_by": snapshot_data.get("latest_by"),
            # A2: Tankstand-Zustand („empty“/„low“/„ok“/None) — rein
            # informativ für spätere Auswertungen; die Snapshot-
            # Kollabierung hängt weiter nur an Aktion/Station/Fenster.
            "tank_state": snapshot_data.get("tank_state"),
            # A21-B5.1 (#211): reproduzierbare Herkunft — Vertragskontext
            # (fünf Felder, app/gate_context.py) und der reine
            # Szenario-Hinweis auf angekündigte Regime-Termine (A14).
            # Altbestand ohne Angabe bleibt ``unknown`` und wird nicht
            # rückwirkend zur aktuellen Kohorte erklärt.
            "gate_context": gate_context,
            "regime_scenario_pending": bool(
                snapshot_data.get("regime_scenario_pending")
            ),
            # A2 (Schema 9): Modellstand der wirklich verwendeten Prognose —
            # reine Provenienz für Historie/Alt-Neu-Vergleich. Kein Bestandteil
            # des Entscheidungskontextes: ``_same_decision_context`` hängt
            # weiter nur an Aktion/Station/Fenster/Profil, und die Kohorte
            # bleibt ``contract_id``.
            "model_identity": (
                dict(snapshot_data["model_identity"])
                if isinstance(snapshot_data.get("model_identity"), dict)
                else None
            ),
            # P4: strukturierte Begründung (dieselben Codes wie Web und Push).
            "reason_codes": [
                code
                for code in (snapshot_data.get("reason_codes") or [])
                if isinstance(code, dict) and code.get("code")
            ],
        }

        if not ep:
            # Neue Episode
            ep_id = _uid("ep")
            ep = {
                "id": ep_id,
                "opened_at": now_str,
                "closed_at": None,
                "status": "open",
                "intent": "none",
                "first_snapshot": snap,
                "last_snapshot": snap,
                "snapshots": [snap],
            }
            store["episodes"].insert(0, ep)
        else:
            last = ep.get("last_snapshot")
            if last and _same_advice(last, snap):
                # Bestätigung derselben Entscheidung — es bleibt beim
                # vorhandenen Eintrag (Emit-Zeitpunkt, P-Schätzung, Fenster,
                # Ablehnungsgrund). Ein Merge würde nur Werte desselben
                # Vorschlags überschreiben und den Store neu schreiben; genau
                # das verhindert diese Regel.
                return store, ep
            # Advice gekippt, Grund gewechselt oder > 30 min vergangen ->
            # neuen Snapshot anhängen
            ep["last_snapshot"] = snap
            ep["snapshots"].append(snap)

        return store, ep


def set_intent(settings, episode_id: str, intent: str, clock=None) -> dict[str, Any]:
    """Nutzer setzt Intent: 'wait' | 'navigate' | 'refuel_now' | 'dismiss'.

    Strikt je Episode: Eine unbekannte ID liefert 404, statt still eine
    andere offene Episode umzuschreiben (falsche Intent-Zuordnung würde
    Due-Prompts und Wallet-Matching verfälschen).
    """
    with locked_store(settings, now=clock() if clock else None) as store:
        now_str = _now_iso(clock)

        for ep in store.get("episodes", []):
            if ep.get("id") == episode_id:
                ep["intent"] = intent
                if intent in ("wait", "navigate"):
                    if ep.get("status") == "open":
                        ep["status"] = "waiting"
                elif intent == "dismiss":
                    ep["status"] = "expired"
                    ep["closed_at"] = now_str
                return ep

        return {"error_code": "episode_not_found"}


def window_settlement_kind(
    ep: dict[str, Any] | None, station_id: str, tanked_at: Any
) -> str | None:
    """Classify a matching wait receipt as exact window or documented grace.

    ``im_fenster`` is intentionally stricter than compliance slack. A receipt
    in [start−30 min, end+60 min] remains visible as ``kulanz`` but cannot
    increase the strict followed/quality count (O8).
    """
    if not ep:
        return None
    snap = ep.get("last_snapshot")
    if not isinstance(snap, dict) or snap.get("action") != "wait":
        return None
    start = _parse_ts(snap.get("window_start"))
    end = _parse_ts(snap.get("window_end"))
    filled = _parse_ts(tanked_at)
    same_station = station_id in {snap.get("station_id"), snap.get("alt_station_id")}
    if not same_station or start is None or end is None or filled is None:
        return None
    if start <= filled <= end:
        return "im_fenster"
    grace_start = start - dt.timedelta(minutes=WAIT_SLACK_BEFORE_MINUTES)
    grace_end = end + dt.timedelta(minutes=WAIT_SLACK_AFTER_MINUTES)
    if grace_start <= filled <= grace_end:
        return "kulanz"
    return None


def classify_compliance(
    ep: dict[str, Any] | None,
    fill_hour: float,
    station_id: str,
    tanked_at: Any = None,
) -> str:
    """Slack-Matching (§5.4): followed | partial | ignored | unrelated.

    Primär über echte Zeitstempel (tanked_at vs. emitted_at/Fenster): Ein
    reiner Stundenvergleich würde über Mitternacht brechen (23:55 vs. 0:05)
    und Folgetage fälschlich matchen. Nur für Altdaten ohne ISO-Zeiten gilt
    die Stunden-Fallback-Regel.
    """
    if not ep:
        return "unrelated"
    snap = ep.get("last_snapshot")
    if not snap:
        return "unrelated"

    action = snap.get("action")
    snap_station = snap.get("station_id")
    alt_station = snap.get("alt_station_id")

    tanked = _parse_ts(tanked_at)
    emitted = _parse_ts(snap.get("emitted_at"))
    window_start = _parse_ts(snap.get("window_start"))
    window_end = _parse_ts(snap.get("window_end"))

    if tanked is not None and (emitted is not None or window_start is not None):
        at_emit_station = station_id == snap_station
        at_alt_station = bool(alt_station) and station_id == alt_station
        if action == "refuel_now" and emitted is not None:
            within = abs((tanked - emitted).total_seconds()) <= NOW_GRACE_MINUTES * 60
            if (at_emit_station or at_alt_station) and within:
                return "followed"
            if at_emit_station or at_alt_station:
                return "partial"
            return "ignored"
        if action == "wait" and window_start is not None and window_end is not None:
            # O8: Slack matches a receipt to the episode, not to its strict
            # quality signal. Only the published window itself is followed.
            settled = window_settlement_kind(ep, station_id, tanked_at)
            same = at_emit_station or at_alt_station
            if same and settled == "im_fenster":
                return "followed"
            if same or settled == "kulanz":
                return "partial"
            return "ignored"
        if action == "refuel_elsewhere":
            if at_alt_station:
                return "followed"
            if at_emit_station:
                return "ignored"
            return "partial"
        return "unrelated"

    # Fallback für Altdaten ohne ISO-Zeiten (stundenbasiert, tagblind).
    snap_hour = snap.get("clock_hour", CLOCK_HOUR_DEFAULT)
    try:
        snap_hour = float(snap_hour)
    except (TypeError, ValueError):
        snap_hour = CLOCK_HOUR_DEFAULT
    same_station = station_id == snap_station or station_id == alt_station

    if action == "refuel_now":
        if same_station and abs(fill_hour - snap_hour) * 60 <= NOW_GRACE_MINUTES:
            return "followed"
        if same_station:
            return "partial"
        return "ignored"

    if action == "wait":
        w_start = (snap.get("window_start_hour") or 17.5) - 0.5
        w_end = (snap.get("window_end_hour") or 20.5) + 1.0
        in_window = w_start <= fill_hour <= w_end
        if same_station and in_window:
            return "followed"
        if same_station or in_window:
            return "partial"
        return "ignored"

    if action == "refuel_elsewhere":
        if station_id == alt_station:
            return "followed"
        if station_id == snap_station:
            return "ignored"
        return "partial"

    return "unrelated"


def _to_float(value: Any) -> float | None:
    """Strikte Zahl ohne stillen Default: None bei Nicht-Zahl/NaN/∞."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _decision_mode_input(value: Any) -> str | None:
    """Entscheidungs-Modus einer Zeile — nur bekannte Modi, sonst ``None``.

    ``None`` unterscheidet bewusst „vor der Entkopplung“ (Feld fehlt,
    Alt-Client) von einem expliziten ``raw``: Kein Altbestand wird
    rückwirkend umgedeutet.
    """
    from .decision_probability import DECISION_PROBABILITY_MODES

    text = str(value or "").strip().lower()
    return text if text in DECISION_PROBABILITY_MODES else None


def _nowcast_price(
    live_data: Any, station_id: str, city: str, fuel: str
) -> float | None:
    """Frischer Live-Preis der Station (Nowcast, §11.2) — oder None."""
    if live_data is None:
        return None
    try:
        data = live_data.stations(fuel=fuel, city=city)
    except Exception:
        return None
    for s in data.get("stations", []):
        if s.get("station_id") == station_id and s.get("price") is not None:
            try:
                return float(s["price"])
            except (TypeError, ValueError):
                return None
    return None


def _closes_episode(compliance: str, ep: dict[str, Any], station_id: str) -> bool:
    """Nur ein Beleg, der die Empfehlung betrifft, schließt die Folge (§5.4).

    ``unrelated`` (Tanken ohne App) beendet die Advice-Folge NICHT — sonst
    killt ein fachlich fremder Beleg Due-Prompt und M7-Zählfolge
    (Prüfstand §3.2). ``ignored`` schließt nur an der Emit-/Alt-Station
    (z. B. „doch an der empfohlenen Station geblieben“).
    """
    if compliance in ("followed", "partial"):
        return True
    if compliance == "ignored":
        snap = ep.get("last_snapshot") or {}
        emit = snap.get("station_id")
        alt = snap.get("alt_station_id")
        return bool(station_id) and station_id in (emit, alt)
    return False


def _capped_text(value: Any, limit: int) -> str:
    """B5: Freitext-Felder hart kappen — Anzeige-Metadaten, keine Fachdaten."""
    if value is None:
        return ""
    return str(value)[:limit]


def _validated_tanked_at(value: Any, clock=None) -> str | None:
    """B5: Beleg-Zeit nur im Plausibilitätsfenster — kein 1970/2100 im Ledger.

    Bisher wurde ``tanked_at`` ungeprüft gespeichert; ein defekter Client
    konnte Bilanz und w(h)-Profil mit Müllzeiten kippen. Ohne Angabe gilt
    „jetzt“ (Rückgabe None, der Aufrufer setzt den Zeitstempel). Eine
    angegebene Zeit muss ISO-parsebar sein, darf höchstens
    ``FEEDBACK_RETENTION_DAYS`` zurückliegen (älter wäre beim nächsten
    Retention-Lauf sofort archiviert) und wenige Minuten in der Zukunft
    (Uhrversatz, nicht Tippfehler 2100). Sonst ``invalid_tanked_at`` (400).
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    stamp = _parse_ts(value)
    if stamp is None:
        raise ValueError("invalid_tanked_at")
    now = clock() if clock else dt.datetime.now(UTC)
    if stamp > now + dt.timedelta(minutes=TANKED_AT_FUTURE_GRACE_MINUTES):
        raise ValueError("invalid_tanked_at")
    if stamp < now - dt.timedelta(days=FEEDBACK_RETENTION_DAYS):
        raise ValueError("invalid_tanked_at")
    return stamp.isoformat()


def record_fill(
    settings, fill_data: dict[str, Any], live_data=None, clock=None
) -> dict[str, Any]:
    """Registriert einen Tankbeleg (Wallet-Ledger) — validiert (§11.2).

    Validierung (Prüfstand §3.1): ``liters`` 5–100, ``price_paid`` 0,40–5,00,
    ``fuel`` ∈ {e10, e5, diesel}, ``station_id`` ∈ Polling-Set. Fehlt
    ``price_paid``, wird der Nowcast-Preis der Station gesucht; ohne ihn
    ``ValueError("price_not_available")`` — kein erfundener 1,70-€-Default.
    O17: Der Client deklariert die Preis-Herkunft (``live``|``manuell``);
    ein Ein-Tipp-Beleg (``source == "prompt"``) ohne Live-Nachweis wird mit
    ``ValueError("prompt_price_not_live")`` abgewiesen statt gebucht.
    """
    with locked_store(settings, now=clock() if clock else None) as store:
        now_str = _now_iso(clock)

        fill_id = fill_data.get("id") or _uid("fill")

        # Idempotenz: derselbe Beleg wird nie doppelt verbucht.
        for existing in store.get("fills", []):
            if existing.get("id") == fill_id:
                return existing

        # --- Validierung (§11.2, Prüfstand §3.1) ---
        fuel = str(fill_data.get("fuel") or "e10").lower()
        if fuel not in FUELS:
            raise ValueError("invalid_fuel")

        station_id = fill_data.get("station_id") or ""
        metas, _problem = metadata(settings)
        city = next((c for (c, uid) in metas if uid == station_id), None)
        if city is None:
            raise ValueError("unknown_station")

        liters = _to_float(fill_data.get("liters"))
        if liters is None or not (MIN_LITERS <= liters <= MAX_LITERS):
            raise ValueError("invalid_liters")

        # O17: Herkunft des Preises. Der Client deklariert „live“ (frischer
        # Poll zur Tipp-Zeit) oder „manuell“ (eingetragen); alles andere ist
        # kein gültiger Nachweis. „prognose“ vergibt nur die Migration 4 → 5
        # für Altbestände — neue Belege mit Prognosepreis werden nicht mehr
        # gebucht (der Ein-Tipp-Beleg nimmt den Live-Preis oder fragt nach,
        # statt den Median zu buchen).
        price_source_raw = fill_data.get("price_source")
        if price_source_raw is None:
            price_source_declared = None
        elif price_source_raw in ("live", "manuell"):
            price_source_declared = price_source_raw
        else:
            raise ValueError("invalid_price_source")

        price_paid_raw = fill_data.get("price_paid")
        if price_paid_raw is None:
            # §11.2: fehlt price_paid → Nowcast/Poll der Station.
            price_paid = _nowcast_price(live_data, station_id, city, fuel)
            if price_paid is None:
                raise ValueError("price_not_available")
            price_source = "nowcast"
        else:
            price_paid = _to_float(price_paid_raw)
            if price_paid is None or not (
                MIN_PRICE_PAID <= price_paid <= MAX_PRICE_PAID
            ):
                raise ValueError("invalid_price")
            price_source = price_source_declared or "manuell"

        episode_id = fill_data.get("episode_id")
        ep = None
        if episode_id:
            for e in store.get("episodes", []):
                if e.get("id") == episode_id:
                    ep = e
                    break
        if not ep:
            ep = _open_episode(store)

        # B5: Freitext hart kappen — siehe _capped_text.
        station_name = _capped_text(
            fill_data.get("station_name"), MAX_STATION_NAME_CHARS
        )
        source = _capped_text(fill_data.get("source"), MAX_SOURCE_CHARS) or "manual"

        # B5: tanked_at nur im Plausibilitätsfenster — vorher wurde jede
        # Angabe ungeprüft gespeichert (1970/2100 inklusive). Ohne Belegzeit
        # ist ``now_str`` die serverseitig dokumentierte Buchungszeit (O43),
        # auch für die Uhrzeitlogik: nie mehr eine erfundene 12-Uhr-Zelle.
        tanked_at = _validated_tanked_at(fill_data.get("tanked_at"), clock)
        effective_tanked_at = tanked_at or now_str
        clock_hour, clock_hour_source = clock_hour_from_fill(
            fill_data, effective_tanked_at, server_timestamp=tanked_at is None
        )
        stamp = _parse_ts(effective_tanked_at)
        # Stunden-Fallback von ``classify_compliance`` (Altdaten ohne ISO-Zeiten
        # am Snapshot): mit Minutenanteil, die 45-Minuten-Toleranz ist sonst
        # bis zu eine Stunde blind.
        fill_hour = _local_hour_fraction(stamp) if stamp is not None else clock_hour

        compliance = classify_compliance(
            ep, fill_hour, station_id, tanked_at=effective_tanked_at
        )
        settled = window_settlement_kind(ep, station_id, effective_tanked_at)

        # Counterfactual = price_now des ersten Snapshots der Folge (oder price_paid wenn keine Folge)
        ref_price = ep.get("first_snapshot", {}).get("price_now") if ep else price_paid
        if ref_price is None or not math.isfinite(ref_price):
            ref_price = price_paid

        saved_eur = round((ref_price - price_paid) * liters, 2)

        # O9: A possible Woanders fill gets a receipt-based net result. The
        # user may provide actual *total* detour km; otherwise the snapshot's
        # estimate stays visibly an estimate. Do not invent driven kilometres.
        elsewhere_net_eur = None
        elsewhere_net_provenance = None
        actual_detour_km = _to_float(
            fill_data.get("actual_detour_km_total", fill_data.get("detour_km_total"))
        )
        if actual_detour_km is not None and not (0.0 <= actual_detour_km <= 200.0):
            raise ValueError("invalid_detour")
        snap = ep.get("last_snapshot") if ep else None
        assumed = snap.get("elsewhere_economics") if isinstance(snap, dict) else None
        if (
            isinstance(assumed, dict)
            and snap.get("action") == "refuel_elsewhere"
            and station_id == snap.get("alt_station_id")
        ):
            detour_km_total = actual_detour_km
            distance_source = (
                "actual_receipt"
                if detour_km_total is not None
                else "estimated_snapshot"
            )
            if detour_km_total is None:
                detour_km_total = _to_float(assumed.get("detour_km_total_est"))
            reference_price = _to_float(assumed.get("reference_price"))
            consumption = _to_float(assumed.get("consumption_l_100km"))
            speed = _to_float(assumed.get("speed_kmh"))
            time_value = _to_float(assumed.get("time_value_eur_h"))
            if all(
                v is not None
                for v in (
                    detour_km_total,
                    reference_price,
                    consumption,
                    speed,
                    time_value,
                )
            ):
                economy = net_economics(
                    reference_price,
                    price_paid,
                    liters,
                    detour_km_total,
                    consumption,
                    speed,
                    time_value,
                )
                elsewhere_net_eur = round(economy["net_eur"], 2)
                elsewhere_net_provenance = {
                    "distance_source": distance_source,
                    "detour_km_total": round(detour_km_total, 3),
                    "reference_price": round(reference_price, 4),
                    "consumption_l_100km": consumption,
                    "speed_kmh": speed,
                    "time_value_eur_h": time_value,
                }

        # O17: Der Ein-Tipp-Beleg („Ja, wie empfohlen“) steht und fällt mit
        # dem Live-Preis — frisch vom Client deklariert oder vom Server aus
        # dem Poll ergänzt. Ohne Live-Nachweis wird nichts gebucht, statt
        # still einen Prognose-Median als gezahlten Preis zu verbuchen.
        if source == "prompt" and price_source not in ("live", "nowcast"):
            raise ValueError("prompt_price_not_live")

        fill_event = {
            "id": fill_id,
            "episode_id": ep.get("id") if ep else None,
            "station_id": station_id,
            "station_name": station_name,
            "tanked_at": effective_tanked_at,
            "clock_hour": clock_hour,
            # O1: Herkunft der Stunde — das w(h)-Histogramm sagt damit, ob es
            # auf gemessenen Tankzeiten steht oder auf der 12-Uhr-Projektion.
            "clock_hour_source": clock_hour_source,
            "liters": liters,
            "price_paid": price_paid,
            "price_source": price_source,
            "fuel": fuel,
            "source": source,
            "compliance": compliance,
            # O8: only an exact window receipt is a followed quality signal;
            # grace remains traceable but is partial, never a hidden hit.
            "settled": settled,
            "saved_vs_always_now_eur": saved_eur,
            "elsewhere_net_eur": elsewhere_net_eur,
            "elsewhere_net_provenance": elsewhere_net_provenance,
        }

        store["fills"].insert(0, fill_event)

        # Episode abschließen — nur wenn der Beleg die Folge betrifft.
        # Das Snapshot-Settlement bleibt Sache des Settlement-Jobs
        # (Fensterende + Lag, gegen beobachtete Preise) — zum Tankzeitpunkt
        # ist das Fenster ggf. noch offen.
        if ep and ep.get("status") in ("open", "waiting", "due"):
            if _closes_episode(compliance, ep, station_id):
                ep["status"] = "resolved"
                ep["closed_at"] = now_str

        return fill_event


def void_fill(settings, fill_id: str, clock=None) -> dict[str, Any] | dict[str, str]:
    """Storniert einen Tankbeleg (A3): ``voided``-Flag statt Löschen + Audit-Zeile.

    Ein falsch gebuchter Beleg verzerrt Wallet, w(h)-Profil und Statistik —
    Löschen wäre Datenverlust und ohne Nachweis. Stattdessen bleibt der Beleg
    erhalten, zählt aber nicht mehr in die Bilanz; die Audit-Spur protokolliert
    das Storno. Idempotent: ein zweites Storno desselben Belegs ändert nichts.

    Rückgabe: der (stornierte) Beleg oder ``{"error_code": "fill_not_found"}``.
    """
    with locked_store(settings, now=clock() if clock else None) as store:
        for fill in store.get("fills", []):
            if fill.get("id") != fill_id:
                continue
            if fill.get("voided"):
                return fill
            now_str = _now_iso(clock)
            fill["voided"] = True
            fill["voided_at"] = now_str
            audit = store.setdefault("audit", [])
            audit.insert(
                0,
                {
                    "at": now_str,
                    "action": "void_fill",
                    "fill_id": fill_id,
                    "station_id": fill.get("station_id"),
                    "liters": fill.get("liters"),
                    "price_paid": fill.get("price_paid"),
                },
            )
            return fill
        return {"error_code": "fill_not_found"}


def _finite_price(value: Any) -> float | None:
    return observation_price(value)


def _status_missing(value: Any) -> bool:
    """Skalare fehlende Status wie ``engine.data`` als Altbestand lesen."""
    if value is None:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    try:
        import pandas as pd

        return bool(pd.isna(value))
    except (ImportError, TypeError, ValueError):
        # Ein nicht-skalarer Wert ist kein fehlender Status, sondern eine
        # ungültige Angabe und bleibt eine Barriere.
        return False


def _observations(
    live_data: Any,
    station_id: str,
    city: str,
    fuel: str,
    start: dt.datetime,
    now: dt.datetime,
) -> list[tuple[dt.datetime, float | None, bool]] | None:
    """Beobachtungen der Station ab kurz vor ``start`` — ``None`` ohne Bestand.

    Ein Snapshot bleibt ohne Beobachtung 'pending' und wird NIEMALS aus der
    Prognose abgerechnet (kein Self-Grading).
    """
    if live_data is None:
        return None
    hours_back = (now - start).total_seconds() / 3600.0 + 1.0
    if hours_back > 168:
        raise ValueError("unprovable")
    try:
        res = live_data.series(
            station_id, city, fuel, hours=max(1, min(168, math.ceil(hours_back)))
        )
    except Exception:
        return None
    if not isinstance(res, dict) or res.get("error_code"):
        return None
    out = []
    for point in res.get("points", []):
        stamp = _parse_ts(point.get("timestamp"))
        if stamp is None:
            continue
        price = _finite_price(point.get("price"))
        # ``engine.data.normalize_observations`` interpretiert fehlende/leer
        # Status als Altbestand "open". Ein ausdrücklich unbekannter Status
        # bleibt dagegen eine Barriere und erzeugt keinen Carry.
        status = point.get("status")
        # engine.data.normalize_observations fillna("open"): eine fehlende
        # Statusspalte und NaN sind Altbestand, ein ausdrücklich unbekannter
        # Status dagegen eine Schließbarriere.
        status_missing = _status_missing(status)
        status_text = "" if status_missing else str(status).strip().lower()
        is_open = status_text in ("", "open") and price is not None
        out.append((stamp, price, is_open))
    return out


def _realized_min(
    live_data: Any,
    station_id: str,
    city: str,
    fuel: str,
    start: dt.datetime,
    end: dt.datetime,
    now: dt.datetime,
) -> float | None:
    """Billigster frischer offener Preis im empfohlenen Fenster.

    Zeitraum, Verfügbarkeits-Grid und frischer Carry sind identisch zur
    Verteilungs-P (``app/decision_event.py::window_minimum``). Ein Preis nach
    Fensterende gehört nicht zum versprochenen Ereignis; ein frischer Preis
    vor Fensterbeginn gilt nur nach derselben Engine-Frischigkeitsregel.
    """
    points = _observations(live_data, station_id, city, fuel, start, now)
    return window_minimum(points, start, end) if points else None


def _realized_on_arrival(
    live_data: Any,
    station_id: str,
    city: str,
    fuel: str,
    arrival: dt.datetime,
    now: dt.datetime,
) -> float | None:
    """Offener Preis der Alternative bei der Ankunft („jetzt fahren“)."""
    since = arrival - dt.timedelta(minutes=CARRY_MINUTES)
    points = _observations(live_data, station_id, city, fuel, since, now)
    return price_at(points, arrival) if points else None


def _void_settlement(
    store: dict[str, Any],
    ep: dict[str, Any],
    snap: dict[str, Any],
    now_str: str,
    reason: str,
) -> dict[str, Any]:
    settlement = {
        "snapshot_id": snap.get("id"),
        "episode_id": ep.get("id"),
        "settled_at": now_str,
        "p_emit": snap.get("price_now"),
        "p_realized": None,
        "outcome": "void",
        "void_reason": reason,
        "regret_eur": 0.0,
        # A21-B5.1: Herkunft je Settlement (denormalisiert) — Altbestand
        # wird beim Settle-Zeitpunkt aus dem Snapshot gelesen und bleibt
        # ``unknown``, statt nachträglich einer Kohorte zugeschlagen.
        "gate_context": snapshot_gate_context(snap),
    }
    store["settlements"].append(settlement)
    return settlement


def _settle_one_snapshot(
    store: dict[str, Any],
    ep: dict[str, Any],
    snap: dict[str, Any],
    now: dt.datetime,
    now_str: str,
    live_data: Any = None,
) -> dict[str, Any] | None:
    """Rechnet einen Snapshot gegen *beobachtete* Preise ab (Konzept §11.2).

    Gibt das Settlement zurück oder None, wenn der Snapshot noch nicht
    abrechenbar ist ('pending': Fenster + Lag noch nicht vorüber, oder die
    realisierten Preise sind noch nicht verfügbar). 'void' bedeutet
    endgültig nicht bewertbar (kein Advice, kein Ankerpreis, Altdaten ohne
    Fenster, Fenster außerhalb der Series-Reichweite, Station geschlossen).

    Eine Ablehnung wegen der Grauzone bleibt für Trefferquote, Gate und
    Rückblick ``void``: Der Nutzer hat keine Empfehlung gesehen. Ihre
    Wahrscheinlichkeit wird aber nach denselben Regeln geprüft und steht unter
    ``shadow`` (Grund ``gray_zone`` statt ``no_advice``).
    """
    snap_id = snap.get("id")
    for s in store.get("settlements", []):
        if s.get("snapshot_id") == snap_id:
            return s

    shadow = shadow_view(snap)
    if shadow is not None:
        result = _observed_result(shadow, now, live_data)
        if result is None:
            return None
        row = _void_settlement(store, ep, snap, now_str, "gray_zone")
        row["shadow"] = {"p": shadow["shadow_p_wait"], **result}
        return row
    if snap.get("action", "no_advice") == "no_advice":
        return _void_settlement(store, ep, snap, now_str, "no_advice")
    result = _observed_result(snap, now, live_data)
    if result is None:
        return None
    if "void_reason" in result:
        return _void_settlement(store, ep, snap, now_str, result["void_reason"])

    settlement = {
        "snapshot_id": snap_id,
        "episode_id": ep.get("id"),
        "settled_at": now_str,
        "p_emit": result["p_emit"],
        "p_realized": result["p_realized"],
        "outcome": result["outcome"],
        "regret_eur": result["regret_eur"],
        # A21-B5.1: Herkunft je Settlement (denormalisiert) — derselbe
        # Vertragskontext wie beim Emit.
        "gate_context": snapshot_gate_context(snap),
    }
    store["settlements"].append(settlement)
    return settlement


def _observed_result(
    snap: dict[str, Any], now: dt.datetime, live_data: Any
) -> dict[str, Any] | None:
    """Ergebnis eines Snapshots gegen beobachtete Preise — ohne Store.

    ``None``: noch offen. ``{"void_reason": …}``: endgültig nicht bewertbar.
    """
    p_emit = _finite_price(snap.get("price_now"))
    if p_emit is None:
        return {"void_reason": "no_emit_price"}

    window = event_window(snap, _parse_ts)
    if window is None:
        # Altdaten ohne ISO-Fenster: nicht rekonstruierbar → void, sobald
        # die Episode sicher vorbei ist (Emit + 24 h).
        emitted = _parse_ts(snap.get("emitted_at"))
        if emitted is not None and now < emitted + dt.timedelta(hours=24):
            return None
        return {"void_reason": "legacy_no_window"}
    start, end = window

    if now < end + dt.timedelta(minutes=SETTLEMENT_LAG_MINUTES):
        return None  # Fenster + Lag noch nicht vorüber → pending

    if (now - start).total_seconds() / 3600.0 > 168:
        return {"void_reason": "beyond_series_range"}

    elsewhere = snap.get("action") == "refuel_elsewhere"
    station_id = event_station(snap)
    if not station_id:
        return {"void_reason": "no_alt_station" if elsewhere else "no_station"}

    city = snap.get("city")
    if not city:
        # Ohne Stadt wäre die Abrechnung gegen eine geratene Stadt gelaufen
        # (vorher still „Frankfurt", Prüfstand §3.8) — ehrlich void statt falsch.
        return {"void_reason": "no_city"}
    fuel = snap.get("fuel") or "e10"
    try:
        if elsewhere:
            p_real = _realized_on_arrival(live_data, station_id, city, fuel, end, now)
        else:
            p_real = _realized_min(live_data, station_id, city, fuel, start, end, now)
    except ValueError:
        return {"void_reason": "beyond_series_range"}
    if p_real is None:
        if now > end + dt.timedelta(hours=SETTLEMENT_VOID_AFTER_HOURS):
            return {"void_reason": "no_realized_price"}
        return None  # Influx-Lag o. ä. → später erneut versuchen

    # Ein Ereignis für P und Abrechnung (``app/decision_event.py``).
    scored = event_outcome(snap.get("action"), p_emit, p_real, snapshot=snap)
    if scored is None:
        return {"void_reason": "unknown_action"}
    outcome, regret = scored
    return {
        "p_emit": round(p_emit, 3),
        "p_realized": round(p_real, 3),
        "outcome": outcome,
        "regret_eur": regret,
    }


def settle_snapshots(
    settings, live_data=None, clock=None, progress=None
) -> dict[str, Any]:
    """Settlement-Job (NAS/Worker, §5.4): rechnet Snapshots nach Fensterende ab."""
    if progress:
        progress.phase("settle_load", total=1, message="Daten laden")
    with locked_store(settings, now=clock() if clock else None) as store:
        now_str = _now_iso(clock)
        clock_now = clock() if clock else dt.datetime.now(UTC)

        settled_count = 0
        due_count = 0

        settled_snap_ids = {s.get("snapshot_id") for s in store.get("settlements", [])}
        episodes = store.get("episodes", [])
        if progress:
            progress.step(1, label=f"{len(episodes)} Episoden geladen")
            progress.phase(
                "settle_match",
                total=max(1, len(episodes)),
                message="Empfehlungen abgleichen",
            )

        stride = max(1, len(episodes) // 20) if episodes else 1
        for idx, ep in enumerate(episodes, start=1):
            status = ep.get("status")
            intent = ep.get("intent", "none")
            last_snap = ep.get("last_snapshot")
            if last_snap:
                window_end = _parse_ts(last_snap.get("window_end"))

                # Wenn Intent 'wait' oder 'navigate' gesetzt war und Fenster vorbei
                # ist -> status wird 'due'. Altdaten ohne ISO-Fenster nutzen die
                # tagblinde Stundenregel nur noch für den Due-Prompt.
                window_over = False
                if window_end is not None:
                    window_over = clock_now >= window_end + dt.timedelta(
                        minutes=WAIT_SLACK_AFTER_MINUTES
                    )
                else:
                    window_over = _legacy_window_over(
                        last_snap.get("window_end_hour", 20.5), clock_now
                    )
                if intent in ("wait", "navigate") and status in ("open", "waiting"):
                    if window_over:
                        ep["status"] = "due"
                        due_count += 1

                # Generelles Snapshot-Settlement für alle abrechenbaren Fenster
                for snap in ep.get("snapshots", []):
                    if snap["id"] not in settled_snap_ids:
                        res = _settle_one_snapshot(
                            store, ep, snap, clock_now, now_str, live_data
                        )
                        if res is not None:
                            settled_snap_ids.add(snap["id"])
                            settled_count += 1

            if progress and (idx % stride == 0 or idx == len(episodes)):
                progress.step(idx, label=f"{settled_count} abgerechnet")

        if progress and not episodes:
            progress.step(1, label="Keine Episoden offen")
        total_settlements = len(store.get("settlements", []))
        if progress:
            progress.phase(
                "settle_calibrate",
                total=1,
                message="Kalibrierungskurve berechnen",
            )
            progress.step(1, label=f"{total_settlements} Settlements ausgewertet")

        return {
            "status": "ok",
            "settled_count": settled_count,
            "due_count": due_count,
            "total_settlements": total_settlements,
        }


def _legacy_window_over(window_end_hour: Any, clock_now: dt.datetime) -> bool:
    """Tagblinde Stundenregel — nur noch für Due-Prompts von Altdaten."""
    try:
        from zoneinfo import ZoneInfo

        berlin_dt = clock_now.astimezone(ZoneInfo("Europe/Berlin"))
        current_hour = berlin_dt.hour + berlin_dt.minute / 60.0
    except Exception:
        current_hour = clock_now.hour + clock_now.minute / 60.0
    try:
        end = float(window_end_hour)
    except (TypeError, ValueError):
        end = 20.5
    return current_hour >= end + WAIT_SLACK_AFTER_MINUTES / 60.0


def _de(value: float) -> str:
    """Zwei Dezimalstellen in deutscher Schreibweise (0,25 statt 0.25).

    Nur für Anzeigetexte — gerechnet wird weiterhin mit dem Float.
    """
    return f"{value:.2f}".replace(".", ",")


def _emit_day_cell(snap: dict[str, Any] | None) -> tuple[Any, Any, Any]:
    """(Tag, Stunde, Wochentag) des Emits in Europe/Berlin — O6-Blöcke.

    Der Tag ist der Blockschlüssel für den Tagesblock-Bootstrap, die
    (Stunde, Wochentag)-Zelle trägt die Klimatologie-Referenz. Ohne
    parsebaren Emit-Stempel (None, None, None): Die Zeile bildet einen
    eigenen Block und fällt in der Klimatologie auf die globale Basisrate
    zurück — kein Raten, kein Pooling von Unbekanntem.
    """
    if not snap:
        return None, None, None
    stamp = _parse_ts(snap.get("emitted_at"))
    if stamp is None:
        return None, None, None
    try:
        local = stamp.astimezone(BERLIN_TZ)
    except Exception:
        return None, None, None
    return local.date().isoformat(), local.hour, local.weekday()


def _reuse_interval(compute):
    """Merkt sich Bootstrap-Intervalle je Eingabe.

    Der Lese-Cache läuft alle fünf Minuten ab, die Belege ändern sich aber nur
    mit einer neuen Abrechnung. Mit vier Replay-Zeitpunkten je Tag kostet eine
    volle Rechnung über 1.000 Zeilen mehrere Sekunden; fester Samen, also
    gleiche Eingabe, gleiches Ergebnis.
    """
    known: OrderedDict[str, tuple[float | None, float | None]] = OrderedDict()
    lock = threading.Lock()

    @functools.wraps(compute)
    def wrapper(*args, **kwargs):
        key = hashlib.sha1(repr((args, kwargs)).encode("utf-8")).hexdigest()
        with lock:
            if key in known:
                known.move_to_end(key)
                return known[key]
        result = compute(*args, **kwargs)
        with lock:
            known[key] = result
            while len(known) > 32:
                known.popitem(last=False)
        return result

    return wrapper


@_reuse_interval
def _block_bootstrap_ci(
    blocks: list[list[float]],
    samples: int = GATE_BOOTSTRAP_SAMPLES,
    seed: int = GATE_BOOTSTRAP_SEED,
) -> tuple[float | None, float | None]:
    """Block-Bootstrap-Intervall (2,5 %/97,5 %-Perzentile) über Tagesblöcke.

    Dasselbe Verfahren wie der Residuen-Bootstrap der Engine
    (``engine/models.py``: Tagesblöcke, Ziehen mit Zurücklegen): Jede
    Ziehung mittelt die quadrierten Fehler der gezogenen Blöcke, das
    Intervall sind die Perzentile der Ziehungsmittel. Fester Samen — das
    Intervall ist über Läufe stabil und damit testbar. Leere Eingabe →
    (None, None); die Mindestblockzahl prüft der Aufrufer.
    """
    if not blocks or samples <= 0:
        return None, None
    rng = random.Random(seed)
    n_blocks = len(blocks)
    means: list[float] = []
    for _ in range(samples):
        pooled = 0.0
        count = 0
        for _ in range(n_blocks):
            for value in blocks[rng.randrange(n_blocks)]:
                pooled += value
                count += 1
        means.append(pooled / count if count else 0.0)
    means.sort()
    lo_idx = min(len(means) - 1, int(0.025 * len(means)))
    hi_idx = min(len(means) - 1, int(0.975 * len(means)))
    return round(means[lo_idx], 4), round(means[hi_idx], 4)


def _reliability_slope(rows: list[dict[str, float]]) -> float | None:
    """OLS-Steigung ``outcome ~ intercept + p`` einer Reliability-Kurve.

    Ohne Streuung der ausgegebenen Wahrscheinlichkeiten ist eine Steigung
    nicht identifizierbar. ``None`` ist dann ehrlicher als die scheinbar gute
    Steigung 1,0 einer Konstant-Prognose.
    """
    if len(rows) < 2:
        return None
    pairs = [
        (float(row["p"]), float(row["outcome"]))
        for row in rows
        if math.isfinite(float(row["p"])) and math.isfinite(float(row["outcome"]))
    ]
    if len(pairs) < 2:
        return None
    p_mean = sum(p for p, _ in pairs) / len(pairs)
    y_mean = sum(y for _, y in pairs) / len(pairs)
    denominator = sum((p - p_mean) ** 2 for p, _ in pairs)
    if denominator <= 1e-12:
        return None
    return sum((p - p_mean) * (y - y_mean) for p, y in pairs) / denominator


@_reuse_interval
def _block_bootstrap_reliability_ci(
    blocks: list[list[dict[str, float]]],
    samples: int = GATE_BOOTSTRAP_SAMPLES,
    seed: int = GATE_BOOTSTRAP_SEED,
) -> tuple[float | None, float | None]:
    """95-%-Tagesblock-Bootstrap-KI der Reliability-Steigung (B2)."""
    if not blocks or samples <= 0:
        return None, None
    rng = random.Random(seed)
    slopes: list[float] = []
    for _ in range(samples):
        drawn: list[dict[str, float]] = []
        for _ in range(len(blocks)):
            drawn.extend(blocks[rng.randrange(len(blocks))])
        slope = _reliability_slope(drawn)
        if slope is not None and math.isfinite(slope):
            slopes.append(slope)
    if len(slopes) < max(10, samples // 10):
        return None, None
    slopes.sort()
    lo_idx = min(len(slopes) - 1, int(0.025 * len(slopes)))
    hi_idx = min(len(slopes) - 1, int(0.975 * len(slopes)))
    return round(slopes[lo_idx], 4), round(slopes[hi_idx], 4)


def _reference_briers(
    outcomes: list[float], cells: list[tuple[Any, Any] | None]
) -> tuple[float | None, float | None]:
    """Naive Referenzen des Gates auf derselben Grundgesamtheit (O6).

    Basisrate: konstante Vorhersage der empirischen Trefferquote —
    ``mean((q − y)²)``. Klimatologie: Leave-one-out je (Stunde,
    Wochentag)-Zelle — jede Zeile wird mit der Quote der *anderen* Zeilen
    ihrer Zelle bewertet, Einzelzellen fallen auf die globale Quote zurück.
    Ohne LOO wäre die Klimatologie bei dünnen Zellen in-sample-perfekt und
    damit unschlagbar (derselbe Fehler wie O11). Leere Eingabe → (None, None).
    """
    if not outcomes:
        return None, None
    base_rate = sum(outcomes) / len(outcomes)
    ref_base = sum((base_rate - y) ** 2 for y in outcomes) / len(outcomes)
    by_cell: dict[tuple[Any, Any], list[int]] = {}
    for idx, cell in enumerate(cells):
        if cell is None:
            continue
        by_cell.setdefault(cell, []).append(idx)
    sq_sum = 0.0
    for idx, y in enumerate(outcomes):
        cell = cells[idx]
        peers = [i for i in by_cell.get(cell, [])] if cell is not None else []
        peers = [i for i in peers if i != idx]
        if peers:
            forecast = sum(outcomes[i] for i in peers) / len(peers)
        else:
            forecast = base_rate
        sq_sum += (forecast - y) ** 2
    ref_climate = sq_sum / len(outcomes)
    return round(ref_base, 4), round(ref_climate, 4)


def _loo_reference_briers(
    outcomes: list[float],
    cells: list[tuple[Any, Any] | None],
    copies: list[int] | None = None,
) -> tuple[float | None, float | None]:
    """O(n)-Variante von ``_reference_briers`` für die Bootstrap-Ziehung.

    Wertgleich (Leave-one-out über Zellsummen statt Peer-Listen), aber ohne
    quadratischen Term — pro Ziehung wird sie ``GATE_BOOTSTRAP_SAMPLES``-mal
    ausgewertet. Leere Eingabe → (None, None).

    ``copies`` nennt je Zeile, wie oft ihr Tagesblock gezogen wurde. „Leave one
    out“ muss dann **alle** Kopien der Zeile weglassen. Bis 0.91.x fiel nur
    eine weg: Die Klimatologie sah in jeder Mehrfachziehung die eigene Antwort
    und war fast unschlagbar. Das Intervall lag neben dem Messwert, und ein
    perfekt kalibriertes Modell (n = 200) bestand in 0 von 300 Fällen.
    """
    if not outcomes:
        return None, None
    if copies is None:
        copies = [1] * len(outcomes)
    n = len(outcomes)
    base_rate = sum(outcomes) / n
    ref_base = sum((base_rate - y) ** 2 for y in outcomes) / n
    cell_sum: dict[Any, float] = {}
    cell_count: dict[Any, int] = {}
    for y, cell in zip(outcomes, cells):
        if cell is None:
            continue
        cell_sum[cell] = cell_sum.get(cell, 0.0) + y
        cell_count[cell] = cell_count.get(cell, 0) + 1
    sq_sum = 0.0
    for y, cell, own in zip(outcomes, cells, copies):
        count = cell_count.get(cell, 0) if cell is not None else 0
        if count > own:
            forecast = (cell_sum[cell] - own * y) / (count - own)
        else:
            forecast = base_rate
        sq_sum += (forecast - y) ** 2
    return round(ref_base, 4), round(sq_sum / n, 4)


@_reuse_interval
def _block_bootstrap_skill_ci(
    blocks: list[list[dict[str, Any]]],
    samples: int = GATE_BOOTSTRAP_SAMPLES,
    seed: int = GATE_BOOTSTRAP_SEED,
) -> tuple[float | None, float | None]:
    """M5: gemeinsames Block-Bootstrap der Brier-*Differenz* zur Referenz.

    Punktvergleiche (Modell-KI-Obergrenze gegen Punkt-Referenz) mischen zwei
    Unsicherheitsquellen, die auf denselben Tagesblöcken sitzen. Hier wird
    die Differenz ``Brier(Modell) − min(Basisrate, LOO-Klimatologie)`` je
    Ziehung auf *denselben* gezogenen Zeilen neu gerechnet — Referenzen
    inbegriffen — und das 95-%-Intervall der Differenzen berichtet. Das Gate
    besteht erst, wenn die Obergrenze unter 0 liegt: Skill gegen beide
    naive Referenzen zugleich, nicht gegen deren Punktwerte.
    """
    if not blocks or samples <= 0:
        return None, None
    rng = random.Random(seed)
    diffs: list[float] = []
    for _ in range(samples):
        drawn: list[dict[str, Any]] = []
        copies: list[int] = []
        picks = [rng.randrange(len(blocks)) for _ in range(len(blocks))]
        times = Counter(picks)
        for pick in picks:
            drawn.extend(blocks[pick])
            copies.extend([times[pick]] * len(blocks[pick]))
        if not drawn:
            continue
        model = sum(row["sq"] for row in drawn) / len(drawn)
        ref_base, ref_climate = _loo_reference_briers(
            [row["outcome"] for row in drawn],
            [row["cell"] for row in drawn],
            copies,
        )
        refs = [value for value in (ref_base, ref_climate) if value is not None]
        if not refs:
            continue
        diffs.append(model - min(refs))
    if len(diffs) < max(10, samples // 10):
        return None, None
    diffs.sort()
    lo_idx = min(len(diffs) - 1, int(0.025 * len(diffs)))
    hi_idx = min(len(diffs) - 1, int(0.975 * len(diffs)))
    return round(diffs[lo_idx], 4), round(diffs[hi_idx], 4)


GATE_RELIABILITY_BIN_EDGES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


def _reliability_bins(
    rows: list[dict[str, Any]], edges=GATE_RELIABILITY_BIN_EDGES
) -> list[dict[str, Any]]:
    """M5: Reliability je Wahrscheinlichkeits-Bin (Diagnose, kein Gate).

    Die Steigung ist ein Globalmaß; sie kann lokale Fehlanpassungen über
    den relevanten Wahrscheinlichkeitsbereich mitteln. Die Bins zeigen je
    Abschnitt Trefferquote gegen mittleres P mit 95-%-Binomialband
    (Normalapproximation) — sichtbar im Payload, damit „kalibriert“ nicht
    nur global, sondern über den Bereich nachvollziehbar ist.
    """
    out: list[dict[str, Any]] = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        selected = [
            row
            for row in rows
            if (lo <= row["p"] < hi) or (hi == edges[-1] and row["p"] >= hi)
        ]
        n = len(selected)
        if n == 0:
            continue
        p_mean = sum(row["p"] for row in selected) / n
        rate = sum(row["outcome"] for row in selected) / n
        half = 1.96 * math.sqrt(max(rate * (1.0 - rate), 0.0) / n)
        out.append(
            {
                "lo": round(lo, 2),
                "hi": round(hi, 2),
                "n": n,
                "p": round(p_mean, 4),
                "rate": round(rate, 4),
                "band": [
                    round(max(0.0, rate - half), 4),
                    round(min(1.0, rate + half), 4),
                ],
            }
        )
    return out


def _estimated_days_remaining(
    rows: list[dict[str, Any]],
    n_day_blocks: int,
    *,
    now: dt.datetime | None = None,
) -> int | None:
    """Geschätzte verbleibende Tage bis zum M7-Gate (n = 100) oder None.

    Ohne belastbare Tagesrate (< 2 Empfehlungen, < 2 Tagesblöcke oder
    Zeitspanne < 1 Tag) bleibt der Wert ``None`` statt zu raten.
    """
    gate_n = len(rows)
    if gate_n >= M7_MIN_RECOMMENDATIONS:
        return 0
    if gate_n < 2 or n_day_blocks < 2:
        return None
    stamps = [
        stamp
        for row in rows
        for stamp in (_parse_ts(row.get("emitted_at")),)
        if stamp is not None
    ]
    if len(stamps) < 2:
        return None
    ref_now = now or max(stamps)
    span_days = (ref_now - min(stamps)).total_seconds() / 86400.0
    if span_days < 1.0:
        return None
    rate_per_day = gate_n / span_days
    if not math.isfinite(rate_per_day) or rate_per_day <= 0:
        return None
    return int(math.ceil((M7_MIN_RECOMMENDATIONS - gate_n) / rate_per_day))


def _empty_gate_block(
    context: dict[str, Any],
    *,
    rows: list[dict[str, Any]] | None = None,
    has_other: bool = False,
    n_all: int = 0,
    now: dt.datetime | None = None,
    calibration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Leeres Gate-Ergebnis — für Kohorten ohne jede passende Evidenz."""
    return _gate_stats_for_rows(
        context,
        rows or [],
        has_other=has_other,
        n_all=n_all,
        now=now,
        calibration=calibration,
    )


# Artefakte vor diesem Marker könnten experimentelle Quantil-Paare enthalten,
# die gegen das Minimum-Ereignis abgerechnet wurden. Neu kalibrieren statt
# möglicherweise fremde Evidenz rückwirkend freizugeben.
# v4: Zeitraum und Schwelle der Abrechnung sind die der Verteilungs-P
# (``app/decision_event.py``). Ältere Paare tragen Kulanz und neutrale Zone.
EARLY_CALIBRATION_EVIDENCE_CONTRACT = "decision-event-v4"
REPLAY_SETTLEMENT_CONTRACT = "decision-event-v4"


def store_early_calibration(
    store: dict[str, Any], context_key: str | None
) -> dict[str, Any] | None:
    """Früh-Kalibrierungsartefakt **dieser** Kohorte aus dem Store.

    Der Replay-Job legt je Kohorte ein Artefakt unter ``store["calibration"]``
    ab (``app/calibration_job.py``): Isotonic-Kurve, Conformal-Faktor und das
    gemessene PICP. Das Gate liest es hier — fremde Kohorten öffnen nichts.
    """
    entries = store.get("calibration") if isinstance(store, dict) else None
    if not isinstance(entries, dict) or not context_key:
        return None
    entry = entries.get(context_key)
    if not isinstance(entry, dict):
        return None
    if entry.get("evidence_contract") != EARLY_CALIBRATION_EVIDENCE_CONTRACT:
        return None
    return dict(entry)


def _gate_stats_for_rows(
    context: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    has_other: bool = False,
    n_all: int = 0,
    now: dt.datetime | None = None,
    calibration: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """M7-Gate über **eine** Vertragskohorte (A21-B5.1, Issue 211).

    Dieselbe Statistik wie zuvor (O5/O6/M5: Verteilungs-P, Block-Bootstrap
    über Tagesblöcke, Skill gegen Basis/Klima gemeinsam resampelt, Steigung
    und Bias) — aber nur über die Zeilen dieses Gültigkeitsbereichs. Fremde
    Kohorten werden nie beigemischt; bei zu wenig passender Evidenz bleibt
    das Gate ehrlich gesperrt.

    ``statistical_verdict`` ist der reine Statistik-Ausgang (was ``calibrated``
    vor 0.68.0 war). ``calibrated``/``release_ready`` sind erst erfüllt, wenn
    zusätzlich die Herkunft vollständig ist — Legacy/unknown erklärt die
    aktuelle Kohorte nicht rückwirkend für nachgewiesen (Issue 211).
    """
    gate_n = len(rows)
    # A21-B5.4: Live und Replay zählen **gemeinsam** (dieselbe Verteilungs-P,
    # derselbe Entscheidungsvertrag) — die Aufteilung bleibt sichtbar, damit
    # „n=140“ im Audit nicht als reiner Live-Betrieb gelesen wird.
    gate_n_replay = sum(1 for row in rows if row.get("source") == "replay")
    gate_n_live = gate_n - gate_n_replay
    gate_brier = round(sum(row["sq"] for row in rows) / gate_n, 4) if gate_n else None
    gate_wins = sum(float(row["outcome"]) >= 1.0 for row in rows)
    gate_mae_values = [row["mae_ct"] for row in rows if row.get("mae_ct") is not None]
    gate_mae_n = len(gate_mae_values)
    gate_mae_ct = round(sum(gate_mae_values) / gate_mae_n, 2) if gate_mae_n else None
    provenance_complete = gate_provenance_complete(context)
    day_blocks: dict[Any, list[float]] = {}
    reliability_blocks: dict[Any, list[dict[str, float]]] = {}
    bias_blocks: dict[Any, list[float]] = {}
    skill_blocks: dict[Any, list[dict[str, Any]]] = {}
    for pos, row in enumerate(rows):
        key = row["day"] if row["day"] is not None else f"unknown-{pos}"
        day_blocks.setdefault(key, []).append(row["sq"])
        reliability_blocks.setdefault(key, []).append(
            {"p": row["p"], "outcome": row["outcome"]}
        )
        # M5: Kalibrierung im Mittel — Vorzeichenfehler je Zeile; das
        # Block-Intervall muss 0 enthalten.
        bias_blocks.setdefault(key, []).append(row["outcome"] - row["p"])
        skill_blocks.setdefault(key, []).append(row)
    n_day_blocks = len(day_blocks)
    # Pseudoreplikation: 14 Empfehlungen aus einem Abend sind ein Beleg, nicht
    # 14. Die Intervalle rechnen längst über Tagesblöcke; der Zähler ``gate_n``
    # verschwieg es. Kish-Maß über die Blockgrößen: gleich große Tage ergeben
    # die Zahl der Tage, ein dominanter Tag drückt den Wert.
    block_sizes = [len(values) for values in day_blocks.values()]
    gate_n_effective = (
        round(sum(block_sizes) ** 2 / sum(size * size for size in block_sizes), 1)
        if block_sizes
        else None
    )
    if n_day_blocks >= GATE_MIN_DAY_BLOCKS:
        gate_ci_lo, gate_ci_hi = _block_bootstrap_ci(list(day_blocks.values()))
        gate_slope_ci_lo, gate_slope_ci_hi = _block_bootstrap_reliability_ci(
            list(reliability_blocks.values())
        )
        gate_bias_ci_lo, gate_bias_ci_hi = _block_bootstrap_ci(
            list(bias_blocks.values())
        )
        gate_skill_ci_lo, gate_skill_ci_hi = _block_bootstrap_skill_ci(
            list(skill_blocks.values())
        )
    else:
        gate_ci_lo, gate_ci_hi = None, None
        gate_slope_ci_lo, gate_slope_ci_hi = None, None
        gate_bias_ci_lo, gate_bias_ci_hi = None, None
        gate_skill_ci_lo, gate_skill_ci_hi = None, None
    gate_slope = _reliability_slope(
        [{"p": row["p"], "outcome": row["outcome"]} for row in rows]
    )
    gate_slope_ok = (
        gate_slope is not None
        and gate_slope_ci_lo is not None
        and gate_slope_ci_hi is not None
        and gate_slope_ci_lo <= GATE_RELIABILITY_SLOPE_TARGET <= gate_slope_ci_hi
        and abs(gate_slope - GATE_RELIABILITY_SLOPE_TARGET)
        < GATE_RELIABILITY_SLOPE_MAX_ABS_DEV
        and (gate_slope_ci_hi - gate_slope_ci_lo) < GATE_RELIABILITY_SLOPE_MAX_CI_WIDTH
    )
    # M5: Intercept-/Mittel-Nachweis neben der Steigung. Eine Steigung 1 mit
    # systematischem Versatz (+10 pp) war vorher „kalibriert“ — das Mittel
    # muss stimmen, nicht nur die Empfindlichkeit.
    gate_bias = (
        round(sum(row["outcome"] - row["p"] for row in rows) / gate_n, 4)
        if gate_n > 0
        else None
    )
    gate_bias_ok = (
        gate_bias_ci_lo is not None
        and gate_bias_ci_hi is not None
        and gate_bias_ci_lo <= 0.0 <= gate_bias_ci_hi
    )
    gate_ref_base, gate_ref_climate = _reference_briers(
        [row["outcome"] for row in rows],
        [row["cell"] for row in rows],
    )
    binding_ref = min(gate_ref_base, gate_ref_climate) if rows else None
    gate_skill_diff = (
        round(gate_brier - binding_ref, 4)
        if gate_brier is not None and binding_ref is not None
        else None
    )
    # M5: Skill-Differenz gemeinsam block-resampled (Referenzen je Ziehung
    # neu auf denselben Zeilen) statt Punkt-Referenz gegen KI-Obergrenze.
    gate_skill_ok = gate_skill_ci_hi is not None and gate_skill_ci_hi < 0
    # M5: Proper Scoring (Skill) und Kalibrierung (Steigung + Mittel) sind
    # getrennte Nachweise — alle drei müssen tragen, keiner ersetzt einen.
    statistical_verdict = (
        gate_n >= M7_MIN_RECOMMENDATIONS
        and gate_skill_ok
        and gate_slope_ok
        and gate_bias_ok
    )
    if not rows and has_other:
        # A21-B5.1: Evidenz liegt nur in fremden Kohorten — sie öffnet diesen
        # Gültigkeitsbereich nicht (Issue 211: kein Beimischen fremder Historie).
        gate_status = (
            f"Kalibrierung steht aus (n=0 < {M7_MIN_RECOMMENDATIONS} passende "
            "Empfehlungen im Gültigkeitsbereich "
            f"{describe_gate_context(context)}) — fremde Kohorten öffnen ihn nicht"
        )
    elif gate_n < M7_MIN_RECOMMENDATIONS and n_all < M7_MIN_RECOMMENDATIONS:
        gate_status = (
            f"Kalibrierung steht aus (n={gate_n} < {M7_MIN_RECOMMENDATIONS} "
            "Empfehlungen mit Verteilungs-P)"
        )
    elif gate_brier is None:
        # Zählstand reicht, aber keine Zeile trägt eine Verteilungs-P: Der
        # Score ist nicht messbar. „kalibriert\" wäre erfunden (§0.4).
        gate_status = (
            f"Kalibrierung nicht messbar (n={n_all}, keine Verteilungs-P im Ledger)"
        )
    elif gate_n < M7_MIN_RECOMMENDATIONS:
        # Gesamt-n reicht, aber die Verteilungs-Teilmenge nicht — der Brier
        # wäre über eine andere Grundgesamtheit gemessen als der Zähler
        # (Prüfstand §3.6), und die Basisrate öffnet das Gate nicht (O5).
        gate_status = (
            f"Kalibrierung nicht messbar (n={n_all}, nur {gate_n} "
            "mit Verteilungs-P im Ledger)"
        )
    elif (
        gate_ci_hi is None
        or binding_ref is None
        or gate_slope_ci_hi is None
        or gate_bias_ci_hi is None
        or gate_skill_ci_hi is None
    ):
        # Zählstand reicht, aber zu wenige Tagesblöcke oder keine P-Streuung
        # für ein belastbares Intervall. Eine konstante Wahrscheinlichkeit
        # bekommt ausdrücklich keine erfundene Steigung 1,0.
        gate_status = (
            f"Kalibrierung nicht messbar (n={gate_n}, {n_day_blocks} Tagesblöcke; "
            "Brier- und Steigungsintervall brauchen Streuung und mindestens "
            f"{GATE_MIN_DAY_BLOCKS} Blöcke)"
        )
    elif not gate_skill_ok:
        gate_status = (
            f"Kalibrierung nicht erreicht (Brier-Differenz zur besseren "
            f"Referenz {_de(gate_skill_diff)} "
            f"[{_de(gate_skill_ci_lo)}–{_de(gate_skill_ci_hi)}] ≥ 0; "
            f"Basis {_de(gate_ref_base)} / Klima {_de(gate_ref_climate)}, "
            "Verteilungs-P)"
        )
    elif not gate_slope_ok:
        gate_status = (
            "Kalibrierung nicht erreicht (Reliability-Steigung "
            f"{_de(gate_slope)} [{_de(gate_slope_ci_lo)}–{_de(gate_slope_ci_hi)}] "
            f"enthält Referenz {_de(GATE_RELIABILITY_SLOPE_TARGET)} nicht "
            f"oder |slope-1|≥{GATE_RELIABILITY_SLOPE_MAX_ABS_DEV} "
            f"oder CI-Breite≥{GATE_RELIABILITY_SLOPE_MAX_CI_WIDTH})"
        )
    elif not gate_bias_ok:
        # M5: +10-pp-Versatz mit Steigung 1 und Brier-Skill ist keine
        # Kalibrierung — das Mittel-Intervall muss 0 enthalten.
        gate_status = (
            "Kalibrierung nicht erreicht (Kalibrierung im Mittel: Bias "
            f"mean(y)−mean(p) {_de(gate_bias)} "
            f"[{_de(gate_bias_ci_lo)}–{_de(gate_bias_ci_hi)}] enthält 0 nicht, "
            "Verteilungs-P)"
        )
    elif not provenance_complete:
        # A21-B5.1: Die Statistik trägt, aber der Altbestand nennt seinen
        # Vertrag nicht. Historische Güte bleibt sichtbar — eine
        # Aktionsfreigabe für die **aktuelle** Kohorte darf das nicht
        # rückwirkend begründen (Issue 211).
        gate_status = (
            f"Historisch kalibriert (n={gate_n}, Brier {_de(gate_brier)} "
            f"[{_de(gate_ci_lo)}–{_de(gate_ci_hi)}], Verteilungs-P) — "
            "Herkunft unvollständig (Vertragskontext "
            f"{describe_gate_context(context)}): öffnet keine Aktionsfreigabe."
        )
    else:
        gate_status = (
            f"Kalibriert (n={gate_n}, Brier {_de(gate_brier)} "
            f"[{_de(gate_ci_lo)}–{_de(gate_ci_hi)}] < Basis {_de(gate_ref_base)} "
            f"/ Klima {_de(gate_ref_climate)}; Steigung {_de(gate_slope)} "
            f"[{_de(gate_slope_ci_lo)}–{_de(gate_slope_ci_hi)}] enthält "
            f"{_de(GATE_RELIABILITY_SLOPE_TARGET)}; Bias {_de(gate_bias)} "
            f"[{_de(gate_bias_ci_lo)}–{_de(gate_bias_ci_hi)}] enthält 0, "
            "Verteilungs-P)"
        )
    calibrated = statistical_verdict and provenance_complete
    # A21-B5.6: Die beobachtbare Frühstufe ist ausdrücklich vom rohen
    # In-Sample-Brier/Bias entkoppelt. Sonst entsteht ein Henne-Ei-Problem:
    # dieselben Rohwerte, die eine zeitlich OOF-validierte Isotonic-/Conformal-
    # Abnahme überhaupt erst verbessern soll, sperren deren Sichtbarkeit.
    # ``accepted_early`` ist deshalb das einzig statistische Früh-Artefakt. Es
    # stammt aus ``run_calibration`` und enthält die zeitgetrennte Abnahme;
    # Kontext-Herkunft und die Mindestmenge bleiben harte Vertragsgrenzen.
    #
    # Wichtig: Die *volle* Freigabe bleibt oben strikt
    # ``statistical_verdict and provenance_complete``. Ein Früh-Artefakt kann
    # diesen nachgelagerten kalibrierten Outcome-Pfad niemals öffnen.
    early_entry = calibration if isinstance(calibration, dict) else {}
    early_calibration_ready = early_entry.get("status") == "accepted_early"
    calibrated_early = bool(
        not calibrated
        and gate_n >= GATE_EARLY_MIN_N
        and provenance_complete
        and early_calibration_ready
    )
    stage = gate_stage(gate_n, calibrated=calibrated, calibrated_early=calibrated_early)
    if calibrated_early:
        gate_status = (
            f"{gate_stage_label(stage, gate_n)} — vorläufig kalibriert: "
            f"n={gate_n} (voll ab {M7_MIN_RECOMMENDATIONS}); "
            "die Wahrscheinlichkeit ist zeitgetrennt abgenommen "
            "(PICP ≥ 90 %). Die beobachtbare Frühstufe ist bewusst nicht an "
            "Raw-Brier/Bias gekoppelt. Ausgespielt wird weiter die "
            "Verteilungs-P — eine Kurve ändert das Urteil, nicht die Zahl. "
            "Das gilt bis zur vollen Stufe."
        )
    brier_score = gate_brier if gate_n >= PROVISIONAL_MIN_RECOMMENDATIONS else None
    provisional = (
        gate_n >= PROVISIONAL_MIN_RECOMMENDATIONS and gate_n < M7_MIN_RECOMMENDATIONS
    )
    # A21-B5.4: Die Tagesrate ist eine **Live**-Größe. Ein Replay-Block liefert
    # an einem Tag Evidenz für 150 Tage; würde er mitgezählt, schätzte die
    # Karte nach einem Lauf „noch 267 Tage“ statt der echten Live-Rate.
    live_rows = [row for row in rows if row.get("source") != "replay"]
    live_day_blocks = len(
        {
            (row["day"] if row["day"] is not None else f"unknown-{pos}")
            for pos, row in enumerate(live_rows)
        }
    )
    estimated_days_remaining = _estimated_days_remaining(
        live_rows, live_day_blocks, now=now
    )
    return {
        "gate_n": gate_n,
        "gate_wins": gate_wins,
        "gate_hit_rate": round(gate_wins / gate_n, 4) if gate_n else None,
        "gate_mae_ct": gate_mae_ct,
        "gate_mae_n": gate_mae_n,
        "gate_brier": gate_brier,
        "brier_score": brier_score,
        "provisional": provisional,
        "estimated_days_remaining": estimated_days_remaining,
        "gate_brier_ci": ([gate_ci_lo, gate_ci_hi] if gate_ci_hi is not None else None),
        "gate_ref_base": gate_ref_base,
        "gate_ref_climate": gate_ref_climate,
        "gate_reliability_slope": round(gate_slope, 4)
        if gate_slope is not None
        else None,
        "gate_reliability_slope_ci": (
            [gate_slope_ci_lo, gate_slope_ci_hi]
            if gate_slope_ci_hi is not None
            else None
        ),
        "gate_reliability_ok": gate_slope_ok,
        "gate_bias": gate_bias,
        "gate_bias_ci": (
            [gate_bias_ci_lo, gate_bias_ci_hi] if gate_bias_ci_hi is not None else None
        ),
        "gate_bias_ok": gate_bias_ok,
        "gate_skill_diff": gate_skill_diff,
        "gate_skill_diff_ci": (
            [gate_skill_ci_lo, gate_skill_ci_hi]
            if gate_skill_ci_hi is not None
            else None
        ),
        "gate_skill_ok": gate_skill_ok,
        "gate_reliability_bins": _reliability_bins(rows),
        "n_day_blocks": n_day_blocks,
        "gate_n_effective": gate_n_effective,
        "gate_max_day_share": (
            round(max(block_sizes) / gate_n, 4) if block_sizes else None
        ),
        "provenance_complete": provenance_complete,
        "statistical_verdict": statistical_verdict,
        "calibrated": calibrated,
        # A21-B5.4: Zwei-Stufen-Freigabe. ``release_ready`` ist die
        # Aktionsfreigabe der Entscheidungskette (vorläufig oder voll);
        # ``calibrated`` bleibt die volle Stufe, ``calibrated_early`` die
        # vorläufige — beide getrennt benannt, nie stillschweigend gleich.
        "calibrated_early": calibrated_early,
        "release_ready": calibrated or calibrated_early,
        "gate_stage": stage,
        "gate_stage_label": gate_stage_label(stage, gate_n),
        "gate_n_live": gate_n_live,
        "gate_n_replay": gate_n_replay,
        "gate_min_early": GATE_EARLY_MIN_N,
        "gate_min_full": M7_MIN_RECOMMENDATIONS,
        "early_calibration": (
            {
                "status": early_entry.get("status"),
                "accepted_by": early_entry.get("accepted_by"),
                "context_key": early_entry.get("context_key"),
                "picp": early_entry.get("picp"),
                "picp_target": early_entry.get("picp_target"),
                "conformal_factor": early_entry.get("conformal_factor"),
                "isotonic": early_entry.get("isotonic"),
                "built_at": early_entry.get("built_at"),
                "source": early_entry.get("source"),
            }
            if early_entry
            else None
        ),
        "gate_status": gate_status,
    }


def gate_row_from(
    snap: dict[str, Any] | None, settlement: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Eine Gate-Zeile aus Snapshot + Settlement — oder ``None``.

    Eine Zeile ist nur zulässig, wenn der Snapshot eine **Verteilungs-P**
    trägt und das Settlement abgerechnet ist (``win``/``loss``/``tie``).
    Dieselbe Regel gilt für Live- und Replay-Evidenz: Beide werden über
    diesen Helfer gebaut, damit das Gate nicht zwei Messdefinitionen
    nebeneinander hat (A21-B5.4).
    """
    if not isinstance(snap, dict) or not isinstance(settlement, dict):
        return None
    # Ältere experimentelle Quantil-Snapshots wurden mit dem Minimum-Event
    # abgerechnet. Ihre Wahrscheinlichkeit beschreibt ein anderes Ereignis;
    # sie dürfen weder Gate noch Kalibrierung kontaminieren (Live und Replay).
    if snap.get("reachable_quantile") is not None:
        return None
    # Ältere Replay-Zeilen nutzten andere Fenstergrenzen bzw. bei
    # Alternativen die falsche Station. Sie bleiben sichtbar, sind aber
    # keine vergleichbare M7-Evidenz und müssen neu berechnet werden.
    if (
        snapshot_source(snap) == "replay" or settlement.get("source") == "replay"
    ) and settlement.get("settlement_contract") != REPLAY_SETTLEMENT_CONTRACT:
        return None
    if settlement.get("outcome") not in ("win", "loss", "tie"):
        return None
    if snapshot_p_source(snap) != "verteilung":
        return None
    p_correct = _to_float(snap.get("p_correct"))
    if p_correct is None or not math.isfinite(p_correct):
        return None
    p_val = min(1.0, max(0.0, float(p_correct)))
    is_win = outcome_credit(settlement.get("outcome"))
    day, hour, weekday = _emit_day_cell(snap)
    row_context = snapshot_gate_context(snap)
    p_real = _finite_price(settlement.get("p_realized"))
    p_exp = _finite_price(snap.get("expected_min_price"))
    if p_exp is None:
        p_exp = _finite_price(snap.get("expected_price"))
    mae_ct = (
        abs(p_real - p_exp) * 100.0
        if p_real is not None and p_exp is not None
        else None
    )
    return {
        "day": day,
        "cell": (hour, weekday) if hour is not None else None,
        "outcome": is_win,
        "p": p_val,
        "sq": (p_val - is_win) ** 2,
        "mae_ct": mae_ct,
        "context": row_context,
        "context_key": gate_context_key(row_context),
        # A21-B5.4: Herkunft der Zeile (live/replay) — gezählt wird
        # gemeinsam, ausgewiesen getrennt.
        "source": snapshot_source(snap),
        "action": snap.get("action"),
        "emitted_at": snap.get("emitted_at"),
    }


def shadow_statistics(pairs: list[tuple[Any, Any]]) -> dict[str, Any]:
    """Schattenwertung der Grauzone: Paare aus P(Warten lohnt) und Ergebnis.

    ``mean_p`` ist die Vorhersage, ``wait_paid_rate`` das Beobachtete,
    ``bias`` die Differenz. Paare ohne Ergebnis zählen als ``unscored``. Die
    Werte stehen getrennt vom M7-Gate: Dort zählen nur Empfehlungen.
    """
    scored = [
        (float(p), outcome_credit(outcome))
        for p, outcome in pairs
        if _to_float(p) is not None and outcome in ("win", "loss", "tie")
    ]
    n = len(scored)
    mean_p = sum(p for p, _ in scored) / n if n else None
    rate = sum(y for _, y in scored) / n if n else None
    return {
        "n": n,
        "unscored": len(pairs) - n,
        "mean_p": round(mean_p, 4) if mean_p is not None else None,
        "wait_paid_rate": round(rate, 4) if rate is not None else None,
        "bias": round(rate - mean_p, 4) if n else None,
        "brier": round(sum((p - y) ** 2 for p, y in scored) / n, 4) if n else None,
    }


def advice_gate_rows(store: dict[str, Any]) -> list[dict[str, Any]]:
    """Alle Gate-Zeilen eines Stores — Live-Ledger **und** Replay-Bereich.

    Ein Lesehelfer für Kalibrierungs-Job und Diagnose: dieselbe
    Messdefinition wie ``compute_advice_stats`` (``gate_row_from``), ohne die
    Anzeige-Kennzahlen mitzurechnen.
    """
    snapshots_by_id = {
        snap.get("id"): snap
        for ep in store.get("episodes", [])
        for snap in (ep.get("snapshots") or [])
    }
    rows: list[dict[str, Any]] = []
    for settlement in (
        s
        for s in store.get("settlements", [])
        if s.get("outcome") in ("win", "loss", "tie")
    ):
        row = gate_row_from(
            snapshots_by_id.get(settlement.get("snapshot_id")), settlement
        )
        if row is not None:
            rows.append(row)
    for entry in (store.get("replay") or {}).get("settlements") or []:
        if entry.get("settlement_contract") != REPLAY_SETTLEMENT_CONTRACT:
            continue
        row = gate_row_from(entry.get("snapshot") or {}, entry)
        if row is not None:
            rows.append(row)
    return rows


def compute_advice_stats(
    store: dict[str, Any],
    now: dt.datetime | None = None,
    window_days: int = 30,
    *,
    gate_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Berechnet Advice-Ledger-KPIs (Brier, Trefferquoten, Reliability).

    'void'-Settlements (nicht bewertbar, z. B. no_advice oder Station
    geschlossen) zählen weder zu n noch zu Brier.

    Die angezeigten Kennzahlen (``n``, Trefferquoten, ``brier_30d``,
    Reliability) sind ein echtes 30-Tage-Fenster (Prüfstand §3.6) — vorher
    waren es Allzeit-Zahlen unter einem „30d"-Namen. Das M7-Gate selbst ist
    ein Allzeit-Zähl-Gate (§0.4, §13) und rechnet über dieselbe
    Grundgesamtheit wie der Brier (``n_brier_all``), statt Gesamt-n gegen
    die P-Teilmenge zu vergleichen.

    O5: Die P-Schätzung je Snapshot hat eine Quelle (``p_source``) —
    ``brier_30d``/``brier_all`` bleiben der gemischte Score über alle Zeilen
    mit gespeicherter Schätzung (Fortschreibung, als gemischt benannt),
    ``brier_by_source``/``brier_all_by_source`` weisen ihn je Quelle getrennt
    aus, und das Gate (``gate_n``/``gate_brier``) rechnet ausschließlich
    über Zeilen mit ``p_source == "verteilung"``: Die Basisrate ist per
    Konstruktion selbstkalibriert und darf das Gate nicht öffnen.

    O6: Das Gate vergleicht keinen Punkt-Brier gegen 0,25 mehr. Es besteht
    erst, wenn die Obergrenze des Block-Bootstrap-Intervalls (Tagesblöcke,
    95 %) unter beiden naiven Referenzen — konstanter Basisrate und
    Leave-one-out-Klimatologie je (Stunde, Wochentag) — auf derselben
    Grundgesamtheit liegt (``gate_brier_ci``, ``gate_ref_base``,
    ``gate_ref_climate``, ``n_day_blocks``). Unter 10 Tagesblöcken bleibt
    das Intervall None („nicht messbar“).

    A21-B5.1 (#211): Das Gate rechnet je **Vertragskohorte** (fünf
    Vertragsfelder in ``gate_context``, siehe ``app/gate_context.py``):
    Kraftstoff, Modellvertrag, Kalibrierungsmodus, Entscheidungsvertrag und
    Regime-Bezug. Die Top-Level-Gate-Felder beschreiben die ausgewählte
    Kohorte — mit ``gate_context`` explizit angefordert (Freigabepfade),
    sonst automatisch die Kohorte der jüngsten Gate-Zeile. ``gate_cohorts``
    weist jede Kohorte getrennt aus; Altbestand ohne Herkunft bleibt als
    ``unknown``-Kohorte sichtbar und zählt in die Allzeitbilanz, öffnet aber
    nie die Freigabe eines bekannten Vertrags. ``calibrated`` ist erst bei
    statistischem Erfolg **und** vollständiger Herkunft True — der reine
    Statistik-Ausgang steht in ``statistical_verdict``.
    """
    now = now or dt.datetime.now(UTC)
    cutoff = now - dt.timedelta(days=window_days)

    episodes = store.get("episodes", [])
    snapshots_by_id = {s["id"]: s for ep in episodes for s in ep.get("snapshots", [])}

    def in_window(settlement: dict[str, Any]) -> bool:
        stamp = _parse_ts(settlement.get("settled_at"))
        return stamp is None or stamp >= cutoff

    settlements_all = [
        s
        for s in store.get("settlements", [])
        if s.get("outcome") in ("win", "loss", "tie")
    ]
    settlements = [s for s in settlements_all if in_window(s)]
    n_void = sum(
        1
        for s in store.get("settlements", [])
        if s.get("outcome") not in ("win", "loss", "tie")
        and not _is_gray_zone(s)
        and in_window(s)
    )
    # Offene Empfehlungen: ausgespielt (wait/refuel_now/refuel_elsewhere),
    # aber noch ohne Settlement — Fenster läuft noch oder Lag läuft noch.
    # Sie zählen erst nach der Abrechnung zu n (sonst würde „n=4 am 5. Tag“
    # wie ein verlorener Tag aussehen, obwohl die 5. Empfehlung noch läuft).
    settled_ids = {s.get("snapshot_id") for s in store.get("settlements", [])}
    snapshots_total = 0
    n_pending = 0
    for ep in episodes:
        for snap in ep.get("snapshots", []) or []:
            if snap.get("action") not in ("wait", "refuel_now", "refuel_elsewhere"):
                continue
            snapshots_total += 1
            if snap.get("id") not in settled_ids:
                n_pending += 1
    # O38: Fensterbilanz — genutzte vs. verstrichene Fenster je Woche/Monat.
    # Nur Folgen mit mindestens einer echten Empfehlung sind „Fenster“ (reine
    # no_advice-Folgen hatten keines, das hätte verstreichen können).
    # „Genutzt“ = resolved (ein Beleg hat die Folge geschlossen), „verstrichen“
    # = expired (72 h ohne Fill oder dismiss) — beides datiert nach closed_at
    # (Fallback opened_at). Offene Folgen laufen noch und zählen in keine der
    # beiden Seiten. Das Settlement ist davon unabhängig: Auch verstrichene
    # Fenster werden abgerechnet (Konzept §5.4) — die Bilanz ist die
    # Gegenprobe zur Trefferquote, nicht ihre Zerlegung.
    cutoff_7d = now - dt.timedelta(days=7)
    episodes_used_7d = episodes_expired_7d = 0
    episodes_used_30d = episodes_expired_30d = 0
    episodes_open = 0
    for ep in episodes:
        if not any(
            s.get("action") in ("wait", "refuel_now", "refuel_elsewhere")
            for s in ep.get("snapshots", []) or []
        ):
            continue
        status = ep.get("status")
        if status in ("open", "waiting", "due"):
            episodes_open += 1
            continue
        if status not in ("resolved", "expired"):
            continue
        stamp = _parse_ts(ep.get("closed_at")) or _parse_ts(ep.get("opened_at"))
        if stamp is None:
            continue
        if stamp >= cutoff:
            if status == "resolved":
                episodes_used_30d += 1
            else:
                episodes_expired_30d += 1
        if stamp >= cutoff_7d:
            if status == "resolved":
                episodes_used_7d += 1
            else:
                episodes_expired_7d += 1
    n_void_all = sum(
        1
        for s in store.get("settlements", [])
        if s.get("outcome") not in ("win", "loss", "tie") and not _is_gray_zone(s)
    )

    # AP4-Diagnose: Warum ist eine Empfehlung „nicht bewertbar“? Die Zählung
    # je ``void_reason`` macht im Labor sichtbar, ob das Gate an der Datenlage
    # hängt (``no_realized_price``, ``beyond_series_range``) oder an der
    # Entscheidung selbst (``no_advice``) — aggregiert, ohne Personenbezug.
    # ``gray_zone`` steht hier als eigener Schlüssel und **nicht** in
    # ``n_void``: Diese Zeilen sind im Schatten bewertet, es gab nur keinen
    # Rat an den Nutzer.
    def _void_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for row in rows:
            if row.get("outcome") in ("win", "loss", "tie"):
                continue
            reason = str(row.get("void_reason") or "unknown")
            counts[reason] = counts.get(reason, 0) + 1
        return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))

    all_settlements = store.get("settlements", []) or []
    void_reason_counts = _void_counts(
        [row for row in all_settlements if in_window(row)]
    )
    void_reason_counts_all = _void_counts(all_settlements)

    def _shadow_block(rows: list[dict[str, Any]]) -> dict[str, Any]:
        shadows = [row.get("shadow") or {} for row in rows if _is_gray_zone(row)]
        return shadow_statistics([(s.get("p"), s.get("outcome")) for s in shadows])

    gray_zone_shadow = _shadow_block([row for row in all_settlements if in_window(row)])
    gray_zone_shadow_all = _shadow_block(all_settlements)
    # Phase 0: Die ``no_advice``-Summe nach konkreter Ursache. Grundgesamtheit
    # sind — wie bei ``void_reason_counts`` — die **abgerechneten** Snapshots
    # (Schicht B zählt nach dem Settlement, ``n_pending`` ist die einzige
    # vorausschauende Zahl). Das Settlement kennt nur ``void_reason =
    # no_advice``; den Tabellen-Code trägt der Snapshot (seit Schema 8
    # ``decline_code``, Altzeilen über den Text-Anker, sonst ``unknown``),
    # ebenso die Sperrgründe der Freigabekette zum Emit-Zeitpunkt. Zwei
    # getrennte Zählungen, weil es zwei Ebenen sind:
    #   * ``no_advice_reason_counts`` — Void-Zeilen mit Grund ``no_advice``,
    #     genau eine Ursache je Zeile; die Summe ist exakt
    #     ``void_reason_counts["no_advice"]`` (Fenster) bzw. ``…_all``.
    #   * ``release_block_counts`` — abgerechnete Snapshots **jeder** Aktion,
    #     deren Freigabekette die Anzeige gesperrt hat (``m7_pending``,
    #     ``price_stale``, ``data_stale``, ``regime_check_pending`` …), je
    #     Code gezählt (Mehrfachnennung je Zeile möglich; ``release_blocked_n``
    #     ist die Zeilenzahl). Zeilen ohne Liste (Altbestand, Snapshot nicht
    #     mehr im Store) bleiben außen vor und stehen in
    #     ``release_block_unknown_n``.
    # Fenster: ``settled_at`` im 30-Tage-Fenster (``in_window``), ``_all`` ist
    # die Allzeit-Zahl — dieselbe Fensterwahl wie die Void-Liste daneben.
    no_advice_window: dict[str, int] = {}
    no_advice_all: dict[str, int] = {}
    block_window: dict[str, int] = {}
    block_all: dict[str, int] = {}
    blocked_rows_window = blocked_rows_all = 0
    block_unknown_window = block_unknown_all = 0
    for row in all_settlements:
        if not isinstance(row, dict):
            continue
        fresh = in_window(row)
        snap = snapshots_by_id.get(row.get("snapshot_id"))
        if not isinstance(snap, dict):
            snap = None
        if (
            row.get("outcome") not in ("win", "loss", "tie")
            and str(row.get("void_reason") or "unknown") == "no_advice"
        ):
            code = snapshot_decline_code(snap) if snap is not None else "unknown"
            no_advice_all[code] = no_advice_all.get(code, 0) + 1
            if fresh:
                no_advice_window[code] = no_advice_window.get(code, 0) + 1
        if snap is not None and snap.get("shadow_repeat"):
            continue  # dieselbe Ablehnung noch einmal gemessen
        reasons = snap.get("blocking_reasons") if snap is not None else None
        if not isinstance(reasons, list):
            block_unknown_all += 1
            if fresh:
                block_unknown_window += 1
            continue
        codes = [str(code) for code in reasons if isinstance(code, str) and code]
        if not codes:
            continue
        blocked_rows_all += 1
        if fresh:
            blocked_rows_window += 1
        for code in codes:
            block_all[code] = block_all.get(code, 0) + 1
            if fresh:
                block_window[code] = block_window.get(code, 0) + 1

    def _sorted_counts(counts: dict[str, int]) -> dict[str, int]:
        return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))

    no_advice_reason_counts = _sorted_counts(no_advice_window)
    no_advice_reason_counts_all = _sorted_counts(no_advice_all)
    release_block_counts = _sorted_counts(block_window)
    release_block_counts_all = _sorted_counts(block_all)
    last_settled_at = max(
        (
            str(row.get("settled_at"))
            for row in all_settlements
            if row.get("settled_at")
        ),
        default=None,
    )

    n = len(settlements)
    wins = sum(1 for s in settlements if s.get("outcome") == "win")
    losses = sum(1 for s in settlements if s.get("outcome") == "loss")
    ties = sum(1 for s in settlements if s.get("outcome") == "tie")

    wait_n, wait_hits = 0, 0.0
    now_n, now_hits = 0, 0.0
    elsewhere_n, elsewhere_hits = 0, 0.0

    # Brier-Score Berechnung: BS = 1/N * sum((p_pred - actual)^2).
    # O7: actual = 1 für win, 0,5 für tie, 0 für loss. O5: zusätzlich je P-Quelle
    # getrennt (``p_source``) plus Zeilenzähler je Quelle — der gemischte
    # Score bleibt als Fortschreibung daneben stehen.
    brier_sq_errors = []
    brier_by_source: dict[str, list[float]] = {key: [] for key in P_SOURCES}
    brier_by_calibration: dict[str, list[float]] = {
        key: [] for key in FORECAST_CALIBRATION_STATES
    }
    source_counts: dict[str, int] = {key: 0 for key in P_SOURCES}

    # 10 Bins für Reliability Diagramm (0.0–0.1, 0.1–0.2, ..., 0.9–1.0)
    bins = [
        {
            "bin": i,
            "min_p": i * 0.1,
            "max_p": (i + 1) * 0.1,
            "count": 0,
            "p_sum": 0.0,
            "hits": 0,
        }
        for i in range(10)
    ]

    for s in settlements:
        snap = snapshots_by_id.get(s.get("snapshot_id"))
        action = snap.get("action") if snap else None
        p_correct = snap.get("p_correct") if snap else None
        outcome = s.get("outcome")
        source_counts[snapshot_p_source(snap)] += 1

        is_win = outcome_credit(outcome)

        if action == "wait":
            wait_n += 1
            wait_hits += is_win
        elif action == "refuel_now":
            now_n += 1
            now_hits += is_win
        elif action == "refuel_elsewhere":
            elsewhere_n += 1
            elsewhere_hits += is_win

        # Brier nur über Snapshots mit gespeicherter interner P-Schätzung.
        # Snapshots ohne p (Altdaten) würden mit einem erfundenen Default den
        # Score verzerren und fallen daher aus Zähler UND Nenner.
        if p_correct is not None and math.isfinite(p_correct):
            p_val = min(1.0, max(0.0, float(p_correct)))
            sq_error = (p_val - is_win) ** 2
            brier_sq_errors.append(sq_error)
            brier_by_source[snapshot_p_source(snap)].append(sq_error)
            brier_by_calibration[snapshot_calibration_state(snap)].append(sq_error)

            bin_idx = min(9, max(0, int(p_val * 10)))
            bins[bin_idx]["count"] += 1
            bins[bin_idx]["p_sum"] += p_val
            bins[bin_idx]["hits"] += is_win

    n_brier = len(brier_sq_errors)
    brier_30d = round(sum(brier_sq_errors) / n_brier, 4) if n_brier > 0 else None
    hit_rate = (
        round(sum(outcome_credit(s.get("outcome")) for s in settlements) / n, 3)
        if n > 0
        else None
    )
    hit_wait = round(wait_hits / wait_n, 3) if wait_n > 0 else None
    hit_now = round(now_hits / now_n, 3) if now_n > 0 else None
    hit_elsewhere = round(elsewhere_hits / elsewhere_n, 3) if elsewhere_n > 0 else None

    reliability = []
    for b in bins:
        count = b["count"]
        mean_p = (
            round(b["p_sum"] / count, 3)
            if count > 0
            else round((b["min_p"] + b["max_p"]) / 2, 3)
        )
        emp_hit = round(b["hits"] / count, 3) if count > 0 else None
        reliability.append(
            {
                "bin": b["bin"],
                "range": f"{int(b['min_p'] * 100)}–{int(b['max_p'] * 100)}%",
                "count": count,
                "mean_p": mean_p,
                "empirical_hit_rate": emp_hit,
            }
        )

    # Allzeit-Brier über dieselbe Grundgesamtheit wie das Zähl-Gate: nur
    # Settlements, deren Snapshot eine P-Schätzung trägt. O5: je Quelle
    # getrennt — das Gate steht auf der Verteilungs-Teilmenge allein.
    brier_all_sq: list[float] = []
    brier_all_by_source: dict[str, list[float]] = {key: [] for key in P_SOURCES}
    brier_all_by_calibration: dict[str, list[float]] = {
        key: [] for key in FORECAST_CALIBRATION_STATES
    }
    source_counts_all: dict[str, int] = {key: 0 for key in P_SOURCES}
    gate_rows: list[dict[str, Any]] = []
    for s in settlements_all:
        snap = snapshots_by_id.get(s.get("snapshot_id"))
        p_correct = snap.get("p_correct") if snap else None
        source = snapshot_p_source(snap)
        source_counts_all[source] += 1
        if p_correct is None or not math.isfinite(p_correct):
            continue
        is_win = outcome_credit(s.get("outcome"))
        p_val = min(1.0, max(0.0, float(p_correct)))
        sq_error = (p_val - is_win) ** 2
        brier_all_sq.append(sq_error)
        brier_all_by_source[source].append(sq_error)
        brier_all_by_calibration[snapshot_calibration_state(snap)].append(sq_error)
        # O6: Gate-Zeilen mit Block- und Zellenschlüssel für Intervall und
        # Referenzen — dieselbe Grundgesamtheit wie gate_sq (Verteilung).
        # A21-B5.1: plus Vertragskontext für die Kohortenbildung.
        # A21-B5.4: derselbe Zeilenbau wie für Replay-Evidenz
        # (``gate_row_from``) — eine Messdefinition, zwei Quellen.
        if source == "verteilung":
            gate_row = gate_row_from(snap, s)
            if gate_row is not None:
                gate_rows.append(gate_row)
    # A21-B5.4: Replay-Evidenz aus ``store["replay"]`` — eigener, auditierbarer
    # Bereich, damit historische Tage weder das Tagebuch noch die
    # 30-Tage-Anzeige füllen. Das **Gate** zählt sie mit: dieselbe
    # Verteilungs-P, derselbe Entscheidungsvertrag, derselbe Abrechnungsweg
    # (``gate_row_from``).
    replay_entries = (store.get("replay") or {}).get("settlements") or []
    replay_gate_rows: list[dict[str, Any]] = []
    for entry in replay_entries:
        if entry.get("settlement_contract") != REPLAY_SETTLEMENT_CONTRACT:
            continue
        row = gate_row_from(entry.get("snapshot") or {}, entry)
        if row is not None:
            replay_gate_rows.append(row)
    gate_rows.extend(replay_gate_rows)
    replay_days = len(
        {row["day"] for row in replay_gate_rows if row.get("day") is not None}
    )
    replay_wins = sum(1 for row in replay_gate_rows if float(row["outcome"]) >= 1.0)
    # A21-B5.4: Die Allzeitbilanz misst dieselbe Grundgesamtheit wie das
    # Zähl-Gate — sonst stünde ``n_all`` mit Replay-Zeilen da, der Allzeit-Brier
    # aber ohne sie. Die P-Quelle der Replay-Zeile ist ``verteilung``; in die
    # A/B-Auswertung der PIT-Kurve (``*_by_calibration``) gehen sie **nicht**
    # ein: Dort wird der Live-Pfad vor/nach der Kurve verglichen, und ein
    # historischer Block würde die rohe Seite überdecken. Der Beitrag steht
    # getrennt als ``replay_brier``.
    replay_sq = [row["sq"] for row in replay_gate_rows]
    if replay_sq:
        brier_all_sq.extend(replay_sq)
        brier_all_by_source["verteilung"].extend(replay_sq)
    n_brier_all = len(brier_all_sq)
    brier_all = round(sum(brier_all_sq) / n_brier_all, 4) if n_brier_all > 0 else None

    def _source_block(errors: dict[str, list[float]]) -> dict[str, dict[str, Any]]:
        return {
            key: {
                "brier": round(sum(values) / len(values), 4) if values else None,
                "n": len(values),
            }
            for key, values in errors.items()
        }

    # M7 Kalibrierungs-Gate (§0.4, §6): Allzeit-Zähl-Gate über die
    # Verteilungs-Teilmenge allein (O5) — die Basisrate ist per Konstruktion
    # selbstkalibriert und öffnet das Gate nicht. Die 90-Tage-Übergangsregel
    # (live_only_days) ist Datenhygiene und kein Nenner hier. O6: Kein
    # Punkt-Brier gegen 0,25 mehr — das Gate besteht erst, wenn die
    # Obergrenze des Block-Bootstrap-Intervalls unter beiden naiven
    # Referenzen (Basisrate, Klimatologie) liegt.
    #
    # A21-B5.1 (#211): Rechnung je Vertragskohorte (app/gate_context.py).
    # Zulässiges Pooling: Stationen/Städte innerhalb einer Kohorte; fremde
    # Kohorten werden nie beigemischt. Die Auswahl der **aktiven** Kohorte
    # erfolgt über ``gate_context`` (Freigabepfade) oder — ohne Angabe —
    # über die jüngste Gate-Zeile; Altbestand ohne Herkunft bleibt als
    # ``unknown``-Kohorte sichtbar, öffnet aber keine Vertragsfreigabe.
    n_all = len(settlements_all) + len(replay_gate_rows)
    mae_errors_ct: list[float] = []
    for s in settlements_all:
        snap = snapshots_by_id.get(s.get("snapshot_id"))
        p_real = _finite_price(s.get("p_realized"))
        p_exp = _finite_price((snap or {}).get("expected_min_price"))
        if p_exp is None:
            p_exp = _finite_price((snap or {}).get("expected_price"))
        if p_real is not None and p_exp is not None:
            mae_errors_ct.append(abs(p_real - p_exp) * 100.0)
    mae_n = len(mae_errors_ct)
    live_mae_ct = (
        round(sum(mae_errors_ct) / mae_n, 2)
        if mae_n >= PROVISIONAL_MIN_RECOMMENDATIONS
        else None
    )

    rows_by_cohort: dict[str, list[dict[str, Any]]] = {}
    for row in gate_rows:
        rows_by_cohort.setdefault(row["context_key"], []).append(row)
    cohort_entries: list[dict[str, Any]] = []
    for key in sorted(rows_by_cohort):
        rows = rows_by_cohort[key]
        entry_context = rows[0]["context"]
        cohort_entries.append(
            {
                "context": entry_context,
                "context_key": key,
                "gate_pooling_policy": POOLING_POLICY,
                **_gate_stats_for_rows(
                    entry_context,
                    rows,
                    has_other=False,
                    n_all=n_all,
                    now=now,
                    calibration=store_early_calibration(store, key),
                ),
            }
        )
    if gate_context is not None:
        want_context = normalize_gate_context(gate_context)
        context_source = "requested"
    elif gate_rows:
        newest = max(gate_rows, key=lambda row: str(row.get("emitted_at") or ""))
        want_context = newest["context"]
        context_source = "current"
    else:
        want_context = normalize_gate_context(None)
        context_source = "legacy"
    want_key = gate_context_key(want_context)
    selected = next(
        (entry for entry in cohort_entries if entry["context_key"] == want_key), None
    )
    if selected is None:
        selected = {
            "context": want_context,
            "context_key": want_key,
            "gate_pooling_policy": POOLING_POLICY,
            **_empty_gate_block(
                want_context,
                rows=[],
                has_other=bool(gate_rows),
                n_all=n_all,
                now=now,
                calibration=store_early_calibration(store, want_key),
            ),
        }
    fallback_brier = (
        brier_30d
        if n_brier >= PROVISIONAL_MIN_RECOMMENDATIONS
        else (brier_all if n_brier_all >= PROVISIONAL_MIN_RECOMMENDATIONS else None)
    )
    fallback_brier_n = (
        n_brier
        if n_brier >= PROVISIONAL_MIN_RECOMMENDATIONS
        else (n_brier_all if n_brier_all >= PROVISIONAL_MIN_RECOMMENDATIONS else 0)
    )
    brier_score = (
        selected["brier_score"]
        if selected["brier_score"] is not None
        else fallback_brier
    )
    provisional = (
        selected["provisional"]
        if selected["brier_score"] is not None
        else (fallback_brier is not None and fallback_brier_n < M7_MIN_RECOMMENDATIONS)
    )
    return {
        "n": n,
        "n_void": n_void,
        "n_void_all": n_void_all,
        "n_brier": n_brier,
        "n_all": n_all,
        # A21-B5.4: Replay-Evidenz getrennt ausgewiesen — ``n_all``/das Gate
        # zählen sie mit, das Tagebuch und die 30-Tage-Zahlen nicht.
        "replay_n": len(replay_gate_rows),
        "replay_days": replay_days,
        "replay_wins": replay_wins,
        "replay_settlements": len(replay_entries),
        "replay_brier": (
            round(sum(replay_sq) / len(replay_sq), 4) if replay_sq else None
        ),
        "replay_brier_n": len(replay_sq),
        "n_brier_all": n_brier_all,
        "brier_all": brier_all,
        "brier_score": brier_score,
        "provisional": provisional,
        "mae_ct": live_mae_ct,
        "mae_n": mae_n,
        "estimated_days_remaining": selected["estimated_days_remaining"],
        # O5: Brier je P-Quelle (30-Tage-Fenster und Allzeit) plus
        # Zeilenzähler je Quelle — und die Gate-Grundgesamtheit
        # (Verteilungs-P allein) als eigene Zahlen.
        "brier_by_source": _source_block(brier_by_source),
        "brier_all_by_source": _source_block(brier_all_by_source),
        # B2 A/B: Vor/nach PIT-Kurve getrennt; ``unknown`` (Altbestand) ist
        # sichtbar und darf nicht still in eine Seite der Messung fallen.
        "brier_by_calibration": _source_block(brier_by_calibration),
        "brier_all_by_calibration": _source_block(brier_all_by_calibration),
        "p_source_counts": dict(source_counts),
        "p_source_counts_all": dict(source_counts_all),
        # A21-B5.1 (#211): Diese Gate-Felder beschreiben die **ausgewählte
        # Vertragskohorte** (``gate_context``/``gate_context_source``) —
        # nicht mehr still den gemischten Lebenszeit-Ledger. Fremde
        # Kohorten stehen getrennt in ``gate_cohorts``; die Allzeitbilanz
        # (``n_all``, ``brier_all``, ``brier_all_by_source``, …) bleibt
        # unabhängig davon vollständig und zählt seit A21-B5.4 Live- und
        # Replay-Zeilen gemeinsam. Ausnahme mit Grund:
        # ``brier_all_by_calibration`` bleibt Live (A/B der PIT-Kurve).
        "gate_n": selected["gate_n"],
        "gate_wins": selected["gate_wins"],
        "gate_hit_rate": selected["gate_hit_rate"],
        "gate_mae_ct": selected["gate_mae_ct"],
        "gate_mae_n": selected["gate_mae_n"],
        "gate_brier": selected["gate_brier"],
        # O6: Intervall (Block-Bootstrap über Tagesblöcke, 95 %), beide naive
        # Referenzen auf derselben Grundgesamtheit und die Fenstergröße —
        # das Gate besteht erst, wenn die Obergrenze unter beiden liegt.
        "gate_brier_ci": selected["gate_brier_ci"],
        "gate_ref_base": selected["gate_ref_base"],
        "gate_ref_climate": selected["gate_ref_climate"],
        # B2: Zweiter unabhängiger M7-Nachweis — das KI muss die ideale
        # Reliability-Steigung 1 einschließen, sonst öffnet ein guter Brier
        # allein das Produkt-Gate nicht.
        "gate_reliability_slope": selected["gate_reliability_slope"],
        "gate_reliability_slope_ci": selected["gate_reliability_slope_ci"],
        "gate_reliability_target": GATE_RELIABILITY_SLOPE_TARGET,
        "gate_reliability_ok": selected["gate_reliability_ok"],
        # M5: Kalibrierung im Mittel (Intercept) — Block-Bootstrap-Intervall
        # des Vorzeichenfehlers mean(y)−mean(p); das Gate besteht nur, wenn
        # das Intervall 0 enthält. Steigung 1 allein reicht nicht (+10 pp).
        "gate_bias": selected["gate_bias"],
        "gate_bias_ci": selected["gate_bias_ci"],
        "gate_bias_ok": selected["gate_bias_ok"],
        # M5: Brier-Differenz zur besseren naiven Referenz, je Ziehung
        # gemeinsam block-resampled (Referenzen auf denselben Zeilen neu
        # gerechnet). Obergrenze < 0 = Skill-Nachweis.
        "gate_skill_diff": selected["gate_skill_diff"],
        "gate_skill_diff_ci": selected["gate_skill_diff_ci"],
        "gate_skill_ok": selected["gate_skill_ok"],
        # M5: Reliability über den Wahrscheinlichkeitsbereich (Diagnose mit
        # Binomialbändern) — die globale Steigung mittelt lokale Mängel.
        "gate_reliability_bins": selected["gate_reliability_bins"],
        "n_day_blocks": selected["n_day_blocks"],
        "gate_n_effective": selected.get("gate_n_effective"),
        "gate_max_day_share": selected.get("gate_max_day_share"),
        "min_day_blocks": GATE_MIN_DAY_BLOCKS,
        "block_days": GATE_BLOCK_DAYS,
        "bootstrap_samples": GATE_BOOTSTRAP_SAMPLES,
        # A21-B5.1: Gültigkeitsbereich, Kohortenübersicht und Vertragsrolle.
        # ``calibrated`` ist Freigabefähigkeit (Statistik **und** vollständige
        # Herkunft); ``statistical_verdict`` bleibt der reine Statistik-Ausgang.
        "gate_context": selected["context"],
        "gate_context_key": selected["context_key"],
        "gate_context_source": context_source,
        "gate_provenance_complete": selected["provenance_complete"],
        "gate_pooling_policy": POOLING_POLICY,
        "gate_contract_version": STATISTICAL_CONTRACT_VERSION,
        "gate_cohorts": cohort_entries,
        "gate_rows_total": len(gate_rows),
        # Zähl-Ehrlichkeit: ausgespielt vs. abgeschlossen vs. noch offen.
        # O6: ``brier_threshold`` (0,25) ist kein Gate-Kriterium mehr, sondern
        # das dokumentierte Münz-Niveau zum Einordnen — das Gate vergleicht
        # die Intervall-Obergrenze gegen Basis- und Klima-Referenz.
        "snapshots_total": snapshots_total,
        "n_pending": n_pending,
        # O38: Fensterbilanz — genutzte (resolved) vs. verstrichene (expired)
        # Fenster je Woche/Monat plus laufende Folgen (in keiner der Seiten).
        "episodes_used_7d": episodes_used_7d,
        "episodes_expired_7d": episodes_expired_7d,
        "episodes_used_30d": episodes_used_30d,
        "episodes_expired_30d": episodes_expired_30d,
        "episodes_open": episodes_open,
        # AP4: Void-Gründe (Fenster + Allzeit) und der Zeitstempel der letzten
        # Abrechnung — die Lab-Diagnose zeigt damit, *warum* n nicht steigt.
        "void_reason_counts": void_reason_counts,
        "void_reason_counts_all": void_reason_counts_all,
        # Schattenwertung der Grauzone (40–60 %): getrennt von Trefferquote
        # und Gate, weil der Nutzer dafür keine Empfehlung gesehen hat.
        "gray_zone_shadow": gray_zone_shadow,
        "gray_zone_shadow_all": gray_zone_shadow_all,
        # Phase 0: die ``no_advice``-Summe nach konkreter Ursache (Tabellen-
        # Code je Ablehnung) und die Sperrgründe der Freigabekette je Code.
        "no_advice_reason_counts": no_advice_reason_counts,
        "no_advice_reason_counts_all": no_advice_reason_counts_all,
        "no_advice_n": sum(no_advice_reason_counts.values()),
        "no_advice_n_all": sum(no_advice_reason_counts_all.values()),
        "release_block_counts": release_block_counts,
        "release_block_counts_all": release_block_counts_all,
        "release_blocked_n": blocked_rows_window,
        "release_blocked_n_all": blocked_rows_all,
        "release_block_unknown_n": block_unknown_window,
        "release_block_unknown_n_all": block_unknown_all,
        "last_settled_at": last_settled_at,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "hit_rate": hit_rate,
        "hit_wait": hit_wait,
        "hit_now": hit_now,
        "hit_elsewhere": hit_elsewhere,
        "wait_n": wait_n,
        "wait_hits": wait_hits,
        "now_n": now_n,
        "now_hits": now_hits,
        "elsewhere_n": elsewhere_n,
        "elsewhere_hits": elsewhere_hits,
        "brier_30d": brier_30d,
        "calibrated": selected["calibrated"],
        # A21-B5.4: Zwei-Stufen-Freigabe an der Oberfläche. ``release_ready``
        # ist die Aktionsfreigabe (vorläufig oder voll), ``gate_stage`` die
        # Stufe, ``gate_n_live``/``gate_n_replay`` die ehrliche Aufteilung.
        "calibrated_early": selected.get("calibrated_early", False),
        "release_ready": selected.get("release_ready", False),
        "gate_stage": selected.get("gate_stage"),
        "gate_stage_label": selected.get("gate_stage_label"),
        "gate_n_live": selected.get("gate_n_live", 0),
        "gate_n_replay": selected.get("gate_n_replay", 0),
        "gate_min_early": selected.get("gate_min_early", GATE_EARLY_MIN_N),
        "gate_min_full": selected.get("gate_min_full", M7_MIN_RECOMMENDATIONS),
        "early_calibration": selected.get("early_calibration"),
        "statistical_verdict": selected["statistical_verdict"],
        "gate_status": selected["gate_status"],
        # Schwellen des Zähl-Gates mitliefern: Die GUI zeigt damit „n von 100
        # Empfehlungen" aus demselben Wert, an dem auch hier gerechnet wird —
        # und muss nicht die 90-Tage-Übergangsregel als Nenner missbrauchen.
        "min_recommendations": M7_MIN_RECOMMENDATIONS,
        "brier_threshold": M7_BRIER_THRESHOLD,
        "reliability": reliability,
    }


def compute_wallet_stats(
    store: dict[str, Any], now: dt.datetime | None = None, window_days: int = 30
) -> dict[str, Any]:
    """Berechnet Wallet-Ledger-KPIs (Fills, Ersparnis, Compliance, w(h)-Profil).

    ``n_fills``/Compliance/``saved_eur`` sind ein echtes 30-Tage-Fenster
    (Prüfstand §3.6: die Felder hießen vorher ``…_30d``, zählten aber
    Allzeit). Das w(h)-Profil nutzt weiterhin alle Füllungen — es ist ein
    Langzeitprofil, kein 30-Tage-Wert.
    """
    now = now or dt.datetime.now(UTC)
    cutoff = now - dt.timedelta(days=window_days)

    # A3: stornierte Belege (voided) zählen nicht in Bilanz und Profil.
    fills_active = [f for f in store.get("fills", []) if not f.get("voided")]

    def in_window(fill: dict[str, Any]) -> bool:
        stamp = _parse_ts(fill.get("tanked_at"))
        return stamp is None or stamp >= cutoff

    fills = [f for f in fills_active if in_window(f)]
    n_fills = len(fills)

    followed = sum(1 for f in fills if f.get("compliance") == "followed")
    partial = sum(1 for f in fills if f.get("compliance") == "partial")
    ignored = sum(1 for f in fills if f.get("compliance") == "ignored")
    unrelated = sum(1 for f in fills if f.get("compliance") == "unrelated")
    # O8 reports strict receipt timing separately from slack. These values do
    # not alter model settlement; they only make wallet compliance auditable.
    settled_in_window = sum(1 for f in fills if f.get("settled") == "im_fenster")
    settled_grace = sum(1 for f in fills if f.get("settled") == "kulanz")

    saved_eur = round(sum(f.get("saved_vs_always_now_eur", 0.0) for f in fills), 2)
    # O30: Wer 3 km Umweg fährt, zahlt Sprit und Zeit — die Entscheidung
    # rechnete netto, die Bilanz wies brutto aus. Beide Zeilen, dieselbe
    # Formel (``net_economics``), dieselben Parameter wie im Profil.
    detour = _detour_totals(fills)

    # O17: Belege mit Prognosepreis (Altbestand, nur via Migration 4 → 5)
    # tragen keinen gezahlten Preis — die verifizierte Ersparnis rechnet
    # ohne sie und ist die zweite, ausdrücklich so benannte Spalte.
    verified_fills = [f for f in fills if f.get("price_source") != "prognose"]
    n_prognosis_price = len(fills) - len(verified_fills)
    saved_verified_eur = round(
        sum(f.get("saved_vs_always_now_eur", 0.0) for f in verified_fills), 2
    )

    # O2/O3: One weekday-aware receipt profile shared with engine selection.
    # A first receipt has a small, visible influence through the eight-fill
    # prior; no 7/8 activation cliff remains.
    time_profile = weekday_profile(fills_active, prior_strength=WH_MIN_FILLS)
    wh_weekday = time_profile["weights"]
    wh_hours = hourly_profile(wh_weekday)
    wh_n = time_profile["n_fills"]

    # O1: Herkunft der Tankuhrzeiten. Ein Beleg ohne Zeitstempel zählt weiter
    # mit der 12-Uhr-Projektion — aber gezählt und benannt, statt als Messung
    # durchzugehen. Altbestand ohne Kennzeichnung (vor Schema 4) gilt als
    # Default: Gebucht wurde dort immer 12 Uhr, egal wann getankt wurde.
    clock_sources = {key: 0 for key in CLOCK_HOUR_SOURCES}
    for f in fills_active:
        key = f.get("clock_hour_source")
        clock_sources[key if key in clock_sources else "default"] += 1

    return {
        "n_fills": n_fills,
        "followed": followed,
        "partial": partial,
        "ignored": ignored,
        "unrelated": unrelated,
        "settled_in_window": settled_in_window,
        "settled_grace": settled_grace,
        "saved_eur": saved_eur,
        # O30: dieselbe Ersparnis nach den bekannten Umwegkosten.
        "saved_net_eur": round(saved_eur - detour["detour_cost_eur"], 2),
        **detour,
        # O17: Ersparnis ohne Prognosepreis-Belege plus deren Anzahl.
        "saved_verified_eur": saved_verified_eur,
        "n_prognosis_price": n_prognosis_price,
        "wh_hours": wh_hours,
        # A9: Wieviel hinter dem Profil steckt — die GUI sagt damit, ab wann
        # die persönliche Fensterreihenfolge gilt (Konzept §5.5 Schicht C).
        "wh_n": wh_n,
        "wh_personalized": time_profile["source"] == "shrunk_receipts",
        "wh_min_fills": WH_MIN_FILLS,
        "wh_weekday": wh_weekday,
        "wh_profile_source": time_profile["source"],
        "wh_prior_strength": time_profile["prior_strength"],
        # O1: Worauf das Histogramm steht — Belege mit gemessener/rekonstruierter
        # Tankzeit und Belege mit der erfundenen Default-Stunde.
        "wh_clock_sources": clock_sources,
        "wh_measured_n": (
            clock_sources["beleg"]
            + clock_sources["server"]
            + clock_sources["abgeleitet"]
        ),
        "wh_default_n": clock_sources["default"],
        "last_fill": fills_active[0] if fills_active else None,
    }


def fill_detour_cost_eur(fill: dict[str, Any]) -> tuple[float, str | None]:
    """O30: Umwegkosten eines Belegs — dieselbe Formel wie die Entscheidung.

    Rückgabe ``(kosten_eur, quelle)``. ``quelle`` ist ``actual_receipt``
    (vom Nutzer eingegebene Kilometer), ``estimated_snapshot`` (die zur
    Empfehlung gehörende Schätzung, sichtbar als Schätzung) oder ``None``:
    Kein bekannter Umweg kostet nichts — erfundene Kilometer gibt es nicht.
    """
    provenance = fill.get("elsewhere_net_provenance")
    if not isinstance(provenance, dict):
        return 0.0, None
    km = _to_float(provenance.get("detour_km_total"))
    consumption = _to_float(provenance.get("consumption_l_100km"))
    speed = _to_float(provenance.get("speed_kmh"))
    time_value = _to_float(provenance.get("time_value_eur_h"))
    reference = _to_float(provenance.get("reference_price"))
    price_paid = _to_float(fill.get("price_paid"))
    liters = _to_float(fill.get("liters"))
    values = (km, consumption, speed, time_value, reference, price_paid, liters)
    if any(value is None for value in values):
        return 0.0, None
    economy = net_economics(
        float(reference),
        float(price_paid),
        float(liters),
        float(km),
        float(consumption),
        float(speed),
        float(time_value),
    )
    source = str(provenance.get("distance_source") or "estimated_snapshot")
    return float(economy["detour_cost_eur"]), source


def _detour_totals(fills: list[dict[str, Any]]) -> dict[str, Any]:
    """O30: Umwegkosten einer Beleggruppe, aufgeschlüsselt nach Herkunft."""
    total = 0.0
    known = 0
    estimated = 0
    for fill in fills:
        cost, source = fill_detour_cost_eur(fill)
        if source is None:
            continue
        total += cost
        known += 1
        if source == "estimated_snapshot":
            estimated += 1
    return {
        "detour_cost_eur": round(total, 2),
        "n_detour_fills": known,
        "n_detour_estimated": estimated,
    }


def _balance_row(key: str, fills: list[dict[str, Any]]) -> dict[str, Any]:
    """Eine Monats- oder Jahreszeile der Bilanz aus den zugehörigen Fills."""
    liters = sum(float(f.get("liters") or 0.0) for f in fills)
    total_eur = sum(
        float(f.get("liters") or 0.0) * float(f.get("price_paid") or 0.0) for f in fills
    )
    saved_eur = sum(float(f.get("saved_vs_always_now_eur") or 0.0) for f in fills)
    # „Immer sofort getankt“-Baseline: pro Beleg Referenzpreis × Liter —
    # rechnerisch total_eur + saved_eur (deshalb darf saved_eur auch negativ
    # sein: wer teurer als der Referenzpreis tankt, hat gegen die Baseline
    # verloren). Belege ohne saved-Feld (Altbestand) tragen 0 — kein Reim.
    baseline_eur = total_eur + saved_eur
    # O17: zweite Spalte ohne Prognosepreis-Belege (Altbestand, kein
    # gezahlter Preis) plus deren Anzahl — je Zeile, nicht nur overall.
    verified = [f for f in fills if f.get("price_source") != "prognose"]
    saved_verified_eur = sum(
        float(f.get("saved_vs_always_now_eur") or 0.0) for f in verified
    )
    # O30: Die Bilanz entschied netto (Umwegkosten), wies aber brutto aus.
    # Beide Zeilen stehen jetzt da, mit derselben Formel wie ``p_lohnt``.
    detour = _detour_totals(fills)
    return {
        "key": key,
        "fills": len(fills),
        "liters": round(liters, 1),
        "total_eur": round(total_eur, 2),
        "avg_eur_per_fill": round(total_eur / len(fills), 2) if fills else None,
        "avg_eur_per_liter": round(total_eur / liters, 3) if liters > 0 else None,
        "saved_eur": round(saved_eur, 2),
        "saved_verified_eur": round(saved_verified_eur, 2),
        "n_prognosis_price": len(fills) - len(verified),
        # O30: netto = brutto − bekannte Umwegkosten (Sprit + Zeitwert).
        "saved_net_eur": round(saved_eur - detour["detour_cost_eur"], 2),
        **detour,
        "baseline_eur": round(baseline_eur, 2),
    }


def compute_wallet_balance(
    store: dict[str, Any], now: dt.datetime | None = None
) -> dict[str, Any]:
    """A4: Monats-/Jahresbilanz des Wallet-Ledgers (Konzept §12).

    „Wallet-Ledger im Alltag, Jahresbilanz in der Werkstatt“: Gruppiert die
    aktiven (nicht stornierten) Belege je Kalendermonat und -jahr in
    Europe/Berlin (die App zeigt Uhrzeiten lokal, die Bilanz folgt dem
    Kalender des Nutzers — nicht UTC).

    Felder je Zeile: Füllungen, Liter, € gesamt, Ø €/Tankung, Ø €/l,
    Ersparnis und die „immer sofort getankt“-Baseline. Belege ohne
    interpretierbaren ``tanked_at`` fließen in ``overall`` ein, aber in keine
    Monats-/Jahreszeile — die Differenz wird als ``n_without_date`` genannt,
    nicht still verschwiegen.
    """
    now = now or dt.datetime.now(UTC)
    months: dict[str, list[dict[str, Any]]] = {}
    years: dict[str, list[dict[str, Any]]] = {}
    n_without_date = 0

    fills_active = [f for f in store.get("fills", []) if not f.get("voided")]
    n_total = len(fills_active)
    for fill in fills_active:
        stamp = _parse_ts(fill.get("tanked_at"))
        if stamp is None:
            n_without_date += 1
            continue
        local = stamp.astimezone(BERLIN_TZ)
        months.setdefault(local.strftime("%Y-%m"), []).append(fill)
        years.setdefault(local.strftime("%Y"), []).append(fill)

    month_rows = [
        _balance_row(key, group) for key, group in sorted(months.items(), reverse=True)
    ]
    year_rows = [
        _balance_row(key, group) for key, group in sorted(years.items(), reverse=True)
    ]
    overall = _balance_row("overall", fills_active)
    overall.pop("key", None)
    overall["n_without_date"] = n_without_date
    baseline = overall.get("baseline_eur") or 0.0
    overall["saved_pct"] = (
        round(100.0 * overall["saved_eur"] / baseline, 1) if baseline > 0 else None
    )

    return {
        "generated_at": now.isoformat(),
        "n_fills_total": n_total,
        "months": month_rows,
        "years": year_rows,
        "overall": overall,
    }
