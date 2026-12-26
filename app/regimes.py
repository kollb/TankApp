"""Regime-Kalender der App (B0, Befund Teil 5): deklarierte Preisniveau-Kanten.

Eine Regime-Kante ist ein Steuerschritt oder Deckel, der das Preisniveau
bricht — Tankrabatt ab 01.10.2026, dessen Ende zum 01.01.2027, und im Archiv
der Mai-Juni-Rabatt 2026 (01.05. Start, 01.07. Ende). Der Kalender wird wie
``price_law_local`` durchgereicht
(``Settings`` → ``app/config.py::engine_config`` → ``engine.config.Config.
regimes``), und die Engine markiert und zählt (PIT-Paare, Backtest-Folds,
``regime_breaks_in_window``). Seit 0.92.0 gleicht der Fit an Steuerkanten das
Niveau an; den Betrag misst er selbst (``engine.regimes.align_regime_levels``).

**Eine Quelle.** Der wirksame Kalender kommt aus ``Settings.regimes``
(zusätzlich KHPV-Preisdeckel-Kanten aus ``app/khpv`` / ``TANKAPP_KHPV``,
dynamisch, ohne Neustart); ``TANKAPP_REGIMES`` überschreibt den Basiskalender:

- leer / nicht gesetzt → :data:`DEFAULT_REGIMES` (die vier bekannten Termine),
- ``0`` / ``off`` / ``none`` → kein Kalender (Gegenmessung ohne Marker,
  unterdrückt auch KHPV-Regime-Marker; die KHPV-Entscheidungslogik separat
  über ``TANKAPP_KHPV=off``),
- JSON-Liste (``[{"announced_local": "2026-10-01T00:00", ...}, ...]``) →
  genau diese Einträge,
- Pfad einer ``.json``-Datei mit einer solchen Liste → vom Betrieb gepflegter
  Kalender (kein Code-Fassen bei der nächsten Maßnahme).

Feldnamen und erlaubte Werte prüft ``engine.config.normalize_regimes`` —
mehrdeutige Wanduhrzeiten, unbekannte Felder oder Sorten werden abgelehnt,
nicht stillschweigend verschoben. Ein kaputter Kalender bricht deshalb den
Modell-Lauf mit Grund ab, statt ohne Marker weiterzulaufen: Genau das
unmarkierte Übergangsfenster ist der Fehler, vor dem §5.7 warnt.

Nur Standardbibliothek — ``app/config.py`` wird von jedem CLI- und API-Pfad
geladen.

Phase 3 (WP3): Der Kalender ist vom Modellvertrag unabhängig — ein
Vertragswechsel (``level_anchor``) ändert keine Regime-Kante und keinen
``regime_ref``. Der Rollout (Shadow → Aktivierung → Replay) steht in
``docs/betrieb/BETRIEB.md``; die Kohortentrennung selbst lebt in
``app/gate_context.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

# Bekannte Termine (Stand 26.12.2026, Befund Teil 5; die Kante vom
# 01.10.2026 hat der Betreiber am 26.12.2026 als ``in_force`` bestätigt,
# A14). Beträge sind die **angekündigten** Größen in ct/L brutto, Vorzeichen
# = Richtung der Kante; sie sind Prior, nicht Wahrheit (§5.3.2: die
# Durchgabe je Sorte ist offen, R2 schätzt Kante und Betrag aus den Daten).
# Sorte None = alle Sorten.
DEFAULT_REGIMES: tuple[dict, ...] = (
    {
        "announced_local": "2026-05-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": -17.0,
        "status": "in_force",
        "source": (
            "Mai-Juni-Tankrabatt 2026, Start — im eigenen Archiv; "
            "Befund §5.8, analysis/regime_check.py"
        ),
    },
    {
        "announced_local": "2026-07-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": 17.0,
        "status": "in_force",
        "source": (
            "Mai-Juni-Tankrabatt 2026, Ende — im eigenen Archiv; "
            "Befund §5.8, analysis/regime_check.py"
        ),
    },
    {
        "announced_local": "2026-10-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": -17.0,
        "status": "in_force",
        "source": (
            "Einigung der Koalition, Meldung 19.09.2026: Tankrabatt −17 ct/L "
            "(14 ct Energiesteuer + 3 ct USt-Effekt), befristet bis 31.12.2026; "
            "laut Presse (25.09.2026) von Bundestag und Bundesrat beschlossen — "
            "vom Betreiber am 26.12.2026 als in_force bestätigt (A14). "
            "Der Schritt wird je Station aus den Preisen gemessen "
            "(Angleichung mit proof=status), nie aus dem angekündigten "
            "Betrag übernommen."
        ),
    },
    {
        "announced_local": "2027-01-01T00:00",
        "kind": "tax_step",
        "fuel": None,
        "announced_value": 17.0,
        "status": "announced",
        "source": "Ende des Tankrabatts 2026",
    },
)

_OFF = {"0", "off", "none", "false", "no"}


def regimes_from_env(raw: str | None = None) -> tuple[dict, ...]:
    """Kalender aus ``TANKAPP_REGIMES`` (oder ``raw``); siehe Modul-Doku.

    Rückgabe sind die rohen Einträge — die inhaltliche Prüfung übernimmt
    ``engine.config.Config`` beim Bau der Engine-Konfiguration.
    """
    if raw is None:
        raw = os.environ.get("TANKAPP_REGIMES", "")
    text = (raw or "").strip()
    if not text:
        return DEFAULT_REGIMES
    if text.lower() in _OFF:
        return ()
    if text.startswith("["):
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"TANKAPP_REGIMES: kein gültiges JSON ({exc.msg} an Position {exc.pos})."
            ) from exc
        return _as_entries(loaded, "TANKAPP_REGIMES")
    path = Path(text)
    if path.suffix.lower() == ".json":
        if not path.is_file():
            raise ValueError(f"TANKAPP_REGIMES: Kalenderdatei {path} fehlt.")
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"TANKAPP_REGIMES: {path} nicht lesbar ({exc}).") from exc
        if isinstance(loaded, dict) and "regimes" in loaded:
            loaded = loaded["regimes"]
        return _as_entries(loaded, str(path))
    raise ValueError(
        "TANKAPP_REGIMES muss leer (Default), 0/off (kein Kalender), eine "
        "JSON-Liste oder der Pfad einer .json-Datei sein — "
        f"erhalten {text[:60]!r}."
    )


def _as_entries(loaded, origin: str) -> tuple[dict, ...]:
    if not isinstance(loaded, list) or not all(
        isinstance(item, (dict, str)) for item in loaded
    ):
        raise ValueError(
            f"{origin}: erwartet wird eine Liste aus Kalender-Einträgen "
            "(Wörterbücher mit announced_local … oder ISO-Zeitpunkte)."
        )
    return tuple(loaded)
