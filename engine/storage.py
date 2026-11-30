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


def json_safe(value):
    """JSON-fähige Kopie: NumPy-Skalare/-Arrays → Python, ``nan``/``inf`` → ``None``.

    Der Typ-Dispatch (``type(value) is …``) trifft die reinen Python-Typen vor
    der ``isinstance``-Kette — eine Veröffentlichung besteht fast nur aus
    ``float``/``str``/``list``/``dict``, und die Subklass-Prüfungen waren der
    gemessen teuerste Teil des Schreibens.
    """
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
