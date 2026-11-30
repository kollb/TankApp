"""Atomic, inspectable JSON; no pickle/joblib execution on the Pi.

Zwei Schreib-Varianten, eine Funktion (O22):

* ``indent=2`` (Default) für kleine, menschenlesbare Artefakte — Job-Stände,
  ``last-attempt.json``, Diagnose-Bündel.
* ``indent=None`` für große Maschinen-Artefakte — die Veröffentlichung der
  Prognosen. ``indent=2`` bläht sie gemessen um rund 50 % auf (eine Zeile je
  Wert plus Einrückung bei zehntausenden Werten); elf Stationen lagen damit
  bei 22,4 MB und somit jenseits des Leselimits von ``app.data.read_json``
  (docs/archiv/README.md — Optimierungs-Befund 18.09.2026 O22, nicht im Bestand).

``write_json`` gibt die geschriebene **Byte-Größe** zurück, weil der Schreiber
sie kennen muss: Eine Veröffentlichung über dem Leselimit fällt beim Lesen
sonst still als „keine Daten“ aus, während der Job Erfolg meldet.
"""

import json
import math
import os
import tempfile
from pathlib import Path

import numpy as np

# Method 3 (Fast Grids): typ-dispatched ``json_safe`` + gepuffertes ``write_json``.
# Bit-identisch zum isinstance-Pfad, nur schneller — das Flag existiert, damit
# der Replay-Benchmark Methode 3 isoliert an-/ausschalten kann.
METHOD_3_FAST_JSON_SAFE: bool = True


def _json_safe_classic(value):
    """Referenz-Pfad (isinstance-Kette) — bitgleich zum schnellen Pfad."""
    if isinstance(value, np.ndarray):
        return _json_safe_classic(value.tolist())
    if isinstance(value, dict):
        return {key: _json_safe_classic(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_classic(item) for item in value]
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    return value


def json_safe(value):
    if not METHOD_3_FAST_JSON_SAFE:
        return _json_safe_classic(value)
    t = type(value)
    if t is float:
        return value if math.isfinite(value) else None
    if t is str or t is int or t is bool or value is None:
        return value
    if t is list:
        return [json_safe(item) for item in value]
    if t is dict:
        return {key: json_safe(item) for key, item in value.items()}
    if t is tuple:
        return [json_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        if value.dtype.kind == "f":
            if value.dtype.itemsize <= 8 and np.isfinite(value).all():
                return value.tolist()
            return json_safe(value.tolist())
        if value.dtype.kind in ("i", "u", "b"):
            return value.tolist()
        return json_safe(value.tolist())
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        f = float(value)
        return f if math.isfinite(f) else None
    return value


def write_json(path: Path, value, *, indent: int | None = 2) -> int:
    """Schreibt ``value`` atomar als JSON; Rückgabe ist die Dateigröße in Byte.

    Kompakt (``indent=None``) heißt wirklich kompakt: ohne ``separators``
    schreibt ``json`` auch einzeilig ``", "`` und ``": "`` — bei den
    Zehntausenden Werten einer Veröffentlichung sind das Megabytes.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if not METHOD_3_FAST_JSON_SAFE:
        # Klassischer Streaming-Pfad (Referenz) — bytegleich zum gepufferten.
        name = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                name = handle.name
                json.dump(
                    json_safe(value),
                    handle,
                    ensure_ascii=False,
                    allow_nan=False,
                    indent=indent,
                    separators=None if indent else (",", ":"),
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
            name = None
            return path.stat().st_size
        finally:
            if name and os.path.exists(name):
                os.unlink(name)
    payload = (
        json.dumps(
            json_safe(value),
            ensure_ascii=False,
            allow_nan=False,
            indent=indent,
            separators=None if indent else (",", ":"),
        )
        + "\n"
    )
    data = payload.encode("utf-8")
    name = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            name = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        name = None
        return len(data)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)
