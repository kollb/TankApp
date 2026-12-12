"""Modellstand-Historie (A, 0.90.0): Provenienz von Fits und Prognosen.

Append-only SQLite-Store unter ``data/runtime/model-history.sqlite3``:

* **Schreiben** nur über :func:`record_publication` — eine Transaktion je
  ``generation``, idempotent; Prognosen werden ausschließlich angehängt
  (``INSERT OR IGNORE``), nie aktualisiert oder entfernt. Alte Generationen
  bleiben byte-lesbar.
* **Lesen** nur read-only (``file:…?mode=ro``); ein Lesepfad legt die Datei
  nie an. Fehlt sie, liefert die Antwort ``error_code =
  "history_not_available"``.
* **Kein Gate, keine Freigabe:** Die Historie ist Anzeige-/Vergleichs-
  Provenenz. Die einzige Kohorten-Identität für Gate und Kalibrierung
  bleibt ``app.gate_context.model_contract_id``; ``model_id`` darf nie in
  den Gate-Kontext rutschen.

Die DB ist bewusst unbegrenzt wachsend (offener Punkt: externe
Archivierung, siehe ``docs/planung/LUECKEN.md``) — eine Löschroutine
gibt es hier absichtlich nicht.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sqlite3
from pathlib import Path

import pandas as pd

from engine.storage import json_safe

from .gate_context import model_contract_id

HISTORY_SCHEMA_VERSION = 1
HISTORY_DB_NAME = "model-history.sqlite3"

# Horizont der gespeicherten Kurven (Stunden) → Spalte in
# ``forecast_snapshots``. Die Veröffentlichung kennt genau diese drei.
HORIZON_COLUMNS = {24: "points_json", 72: "points_3d_json", 168: "points_7d_json"}

# DDL exakt so anlegen — ``IF NOT EXISTS``, vier Fachtabellen + ``meta``
# plus zwei Indizes. Jede Zeile ist ein eigenes ``execute``, damit die
# Anlage **innerhalb** der einen Schreibtransaktion läuft und bei einem
# Fehler vollständig zurückgerollt wird.
_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS meta (
      key TEXT PRIMARY KEY,
      value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS model_runs (
      model_id TEXT PRIMARY KEY,
      model_version TEXT,
      trained_at TEXT,
      origin TEXT NOT NULL,
      model_kind TEXT,
      contract_id TEXT,
      input_fingerprint TEXT,
      app_version TEXT,
      legacy INTEGER NOT NULL DEFAULT 0,
      metrics_json TEXT,
      identity_json TEXT NOT NULL,
      created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS forecast_generations (
      generation TEXT PRIMARY KEY,
      published_at TEXT NOT NULL,
      origin TEXT NOT NULL,
      model_file TEXT,
      forecast_version INTEGER,
      calibrated INTEGER,
      decision_ready INTEGER,
      row_count INTEGER NOT NULL,
      written_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS forecast_snapshots (
      generation TEXT NOT NULL,
      model_id TEXT,
      city TEXT,
      station_id TEXT,
      station_name TEXT,
      fuel TEXT NOT NULL,
      origin TEXT NOT NULL,
      model_version TEXT,
      trained_at TEXT,
      points_json TEXT NOT NULL,
      points_3d_json TEXT,
      points_7d_json TEXT,
      metrics_json TEXT,
      provenance_json TEXT NOT NULL,
      written_at TEXT NOT NULL,
      PRIMARY KEY (generation, city, station_id, fuel)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_snap_station"
    " ON forecast_snapshots(city, station_id, fuel, origin)",
    "CREATE INDEX IF NOT EXISTS idx_snap_model ON forecast_snapshots(model_id)",
    """
    CREATE TABLE IF NOT EXISTS write_log (
      generation TEXT PRIMARY KEY,
      status TEXT NOT NULL,
      error_code TEXT,
      written_at TEXT NOT NULL
    )
    """,
)

_IDENTITY_KEYS = ("city", "station_id", "station_name", "fuel")


class HistorySchemaTooNew(RuntimeError):
    """Die History-DB kennt eine neuere Schema-Version — nichts wird überschrieben."""


class HistoryWriteError(RuntimeError):
    """Ein Schreibvorgang der Historie ist fehlgeschlagen (Transaktion rollbackt)."""


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _db_path(settings) -> Path:
    return Path(settings.runtime) / HISTORY_DB_NAME


def _connect_write(settings) -> sqlite3.Connection:
    path = _db_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5.0)
    # Eigene Transaktionsführung (BEGIN IMMEDIATE … COMMIT) — keine
    # impliziten Transaktionen des python sqlite3-Moduls dazwischen.
    conn.isolation_level = None
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _connect_read(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", ("schema_version",)
    ).fetchone()
    if row is None:
        return HISTORY_SCHEMA_VERSION
    try:
        return int(row[0])
    except (TypeError, ValueError):
        # Unlesbarer Stand: nicht raten, nicht überschreiben.
        raise HistorySchemaTooNew(
            f"model-history: Schema-Version unlesbar ({row[0]!r})"
        ) from None


def _ensure_schema(conn: sqlite3.Connection) -> None:
    for statement in _DDL:
        conn.execute(statement)
    version = _schema_version(conn)
    if version > HISTORY_SCHEMA_VERSION:
        raise HistorySchemaTooNew(
            f"model-history: Schema-Version {version} ist neuer als "
            f"{HISTORY_SCHEMA_VERSION} — Schreiben verweigert, nichts überschrieben."
        )
    if version < HISTORY_SCHEMA_VERSION:
        # Nur die eigene Version schreiben; eine tiefere Zahl wäre kaputt.
        raise HistorySchemaTooNew(
            f"model-history: Schema-Version {version} unbekannt — Schreiben verweigert."
        )
    conn.execute(
        "INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
        ("schema_version", str(HISTORY_SCHEMA_VERSION)),
    )


def _identity_json(row: dict) -> str:
    identity = {key: row.get(key) for key in _IDENTITY_KEYS}
    return json.dumps(json_safe(identity), sort_keys=True, ensure_ascii=True)


def _identity_key(row: dict, origin: str) -> tuple:
    return (
        str(row.get("city") or ""),
        str(row.get("station_id") or ""),
        str(row.get("fuel") or "").lower(),
        origin,
    )


def _json_column(value) -> str | None:
    if value is None:
        return None
    return json.dumps(json_safe(value), separators=(",", ":"), ensure_ascii=True)


def _provenance(row: dict) -> dict:
    """Für den Vergleich nötige Herkunftsfelder (immer vollständig)."""
    return {
        "origin": row.get("origin"),
        "model_kind": row.get("model_kind"),
        "forecast_version": row.get("forecast_version"),
        "calibration_fingerprint": row.get("calibration_fingerprint"),
        "backtest_model_kind": row.get("backtest_model_kind"),
        "shared_draws": row.get("shared_draws"),
        "day_pair": row.get("day_pair"),
        "bootstrap_mode": row.get("bootstrap_mode"),
        "retained_previous": bool(row.get("retained_previous")),
        "calibrated": bool(row.get("calibrated")),
    }


def _parse_json(text, default):
    if text is None:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def record_publication(
    settings,
    *,
    generation: str,
    published_at: str,
    origin: str,
    forecasts: list[dict],
    models: list[dict],
    model_file: str | None,
    app_version: str,
) -> dict:
    """Eine Transaktion. Idempotent je ``generation``.

    Rückgabe: ``{"status": "ok", "models": int, "snapshots": int}``.
    """
    generation = str(generation or "")
    if not generation:
        raise HistoryWriteError("generation fehlt")
    rows = [row for row in (forecasts or []) if isinstance(row, dict)]
    model_dicts = [model for model in (models or []) if isinstance(model, dict)]
    try:
        conn = _connect_write(settings)
    except (OSError, sqlite3.Error) as exc:
        raise HistoryWriteError(f"History-DB nicht beschreibbar: {exc}") from exc
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            _ensure_schema(conn)
            counts = _write_rows(
                conn,
                generation=generation,
                published_at=str(published_at or ""),
                origin=str(origin or ""),
                rows=rows,
                model_dicts=model_dicts,
                model_file=model_file,
                app_version=str(app_version or ""),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.rollback()
            raise
    except HistorySchemaTooNew:
        raise
    except sqlite3.Error as exc:
        raise HistoryWriteError(f"History-Schreibung fehlgeschlagen: {exc}") from exc
    finally:
        conn.close()
    return {"status": "ok", **counts}


def _write_rows(
    conn: sqlite3.Connection,
    *,
    generation: str,
    published_at: str,
    origin: str,
    rows: list[dict],
    model_dicts: list[dict],
    model_file: str | None,
    app_version: str,
) -> dict:
    written_at = _now_iso()

    # Fit-Lookup je Identität + Cutoff: Frisch-Zeilen tragen seit 0.90.0
    # ``model_id`` selbst; Alt-/Demo-Zeilen holen die Identität aus dem Fit
    # desselben Laufs. Retained-Zeilen haben passend keinen Fit (sonst läge
    # eine frische Zeile vor) und bleiben damit Altbestand.
    fit_lookup: dict[tuple, dict] = {}
    for model in model_dicts:
        fit_lookup.setdefault(
            _identity_key(model, str(model.get("origin") or "")), model
        )

    model_attempts = 0
    snapshot_attempts = 0
    for row in rows:
        station_id = row.get("station_id")
        city = row.get("city")
        fuel = str(row.get("fuel") or "").lower()
        row_origin = str(row.get("origin") or "")
        if not station_id or not city or not fuel or not row_origin:
            # Ohne Station/Cutoff keine Identität — keine Zeile erfinden.
            continue
        fit = fit_lookup.get(_identity_key(row, row_origin))
        model_id = row.get("model_id") or (fit or {}).get("model_id")
        model_version = row.get("model_version") or (fit or {}).get("model_version")
        trained_at = row.get("trained_at") or (fit or {}).get("trained_at")

        # --- model_runs -------------------------------------------------
        model_attempts += 1
        identity_json = _identity_json(row)
        contract = model_contract_id(row)
        input_fingerprint = row.get("input_fingerprint")
        model_kind = row.get("model_kind")
        if model_id:
            # Kennzahlen der Publikationszeile (Backtest je Origin) — der
            # Fit selbst trägt keine ``metrics``; nur falls die Zeile keine
            # hat, greift der Fit als Rückfall (künftige Artefakte).
            metrics_source = row if row.get("metrics") is not None else (fit or {})
            conn.execute(
                """
                INSERT OR IGNORE INTO model_runs (
                  model_id, model_version, trained_at, origin, model_kind,
                  contract_id, input_fingerprint, app_version, legacy,
                  metrics_json, identity_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                """,
                (
                    str(model_id),
                    model_version,
                    trained_at,
                    row_origin,
                    model_kind,
                    contract,
                    input_fingerprint,
                    app_version,
                    _json_column(metrics_source.get("metrics")),
                    identity_json,
                    written_at,
                ),
            )
        else:
            # Altbestand (retained_previous/legacy): ein Eintrag je
            # Station+Cutoff, ``legacy=1``, ohne erfundene Fit-ID.
            exists = conn.execute(
                "SELECT 1 FROM model_runs WHERE model_id IS NULL"
                " AND origin = ? AND identity_json = ?",
                (row_origin, identity_json),
            ).fetchone()
            if not exists:
                conn.execute(
                    """
                    INSERT INTO model_runs (
                      model_id, model_version, trained_at, origin, model_kind,
                      contract_id, input_fingerprint, app_version, legacy,
                      metrics_json, identity_json, created_at
                    ) VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        model_version,
                        trained_at,
                        row_origin,
                        model_kind,
                        contract,
                        input_fingerprint,
                        app_version,
                        _json_column(row.get("metrics")),
                        identity_json,
                        written_at,
                    ),
                )

        # --- forecast_snapshots (ausschließlich anhängen) ----------------
        snapshot_attempts += 1
        conn.execute(
            """
            INSERT OR IGNORE INTO forecast_snapshots (
              generation, model_id, city, station_id, station_name, fuel,
              origin, model_version, trained_at, points_json, points_3d_json,
              points_7d_json, metrics_json, provenance_json, written_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                generation,
                str(model_id) if model_id else None,
                city,
                station_id,
                row.get("station_name"),
                fuel,
                row_origin,
                model_version,
                trained_at,
                _json_column(row.get("points") or []),
                _json_column(row.get("points_3d")),
                _json_column(row.get("points_7d")),
                _json_column(row.get("metrics")),
                json.dumps(
                    json_safe(_provenance(row)),
                    sort_keys=True,
                    ensure_ascii=True,
                    separators=(",", ":"),
                ),
                written_at,
            ),
        )

    # --- forecast_generations ------------------------------------------
    forecast_version = next(
        (
            row.get("forecast_version")
            for row in rows
            if row.get("forecast_version") is not None
        ),
        None,
    )
    calibrated = bool(rows) and all(bool(row.get("calibrated")) for row in rows)
    decision_ready = bool(rows) and all(
        row.get("decision_ready") is True for row in rows
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO forecast_generations (
          generation, published_at, origin, model_file, forecast_version,
          calibrated, decision_ready, row_count, written_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            generation,
            published_at,
            origin,
            model_file,
            forecast_version,
            1 if calibrated else 0,
            1 if decision_ready else 0,
            len(rows),
            written_at,
        ),
    )

    # --- write_log ------------------------------------------------------
    conn.execute(
        "INSERT OR REPLACE INTO write_log (generation, status, error_code, written_at)"
        " VALUES (?, ?, ?, ?)",
        (generation, "ok", None, written_at),
    )
    return {"models": model_attempts, "snapshots": snapshot_attempts}


def _read_available(settings) -> tuple[sqlite3.Connection | None, dict | None]:
    """Read-only-Verbindung oder die leere Standardantwort (kein Anlegen)."""
    path = _db_path(settings)
    if not path.is_file():
        return None, {"error_code": "history_not_available"}
    conn = None
    try:
        conn = _connect_read(path)
        version = _schema_version(conn)
    except HistorySchemaTooNew:
        if conn is not None:
            conn.close()
        return None, {"error_code": "history_schema_too_new"}
    except sqlite3.Error:
        if conn is not None:
            conn.close()
        return None, {"error_code": "history_not_available"}
    if version > HISTORY_SCHEMA_VERSION:
        conn.close()
        return None, {"error_code": "history_schema_too_new"}
    return conn, None


def read_index(
    settings,
    *,
    limit: int = 200,
    fuel: str | None = None,
    city: str | None = None,
    station_id: str | None = None,
) -> dict:
    """``{"generated_at", "models": [...], "generations": [...]}``.

    Die optionalen Filter (``fuel``/``city``/``station_id``) selektieren die
    Modellzeilen über ihre Stationsidentität; Generationen sind Lauf-weit
    und werden nicht gefiltert. Fehlt die DB: leere Antwort mit
    ``error_code="history_not_available"`` — ein Lesepfad legt sie nie an.
    """
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 200
    limit = max(1, min(limit, 500))
    conn, error = _read_available(settings)
    if conn is None:
        return {
            "generated_at": None,
            "models": [],
            "generations": [],
            "error_code": error.get("error_code"),
        }
    try:
        model_rows = conn.execute(
            """
            SELECT model_id, model_version, trained_at, origin, model_kind,
                   contract_id, input_fingerprint, app_version, legacy,
                   metrics_json, identity_json
            FROM model_runs
            ORDER BY origin DESC, trained_at DESC
            """
        ).fetchall()
        generation_rows = conn.execute(
            """
            SELECT generation, published_at, origin, forecast_version,
                   calibrated, decision_ready, row_count
            FROM forecast_generations
            ORDER BY published_at DESC, generation DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    except sqlite3.Error:
        return {
            "generated_at": None,
            "models": [],
            "generations": [],
            "error_code": "history_not_available",
        }
    finally:
        conn.close()

    want_fuel = str(fuel).lower() if fuel else None
    want_city = str(city) if city else None
    want_station = str(station_id) if station_id else None
    models: list[dict] = []
    for row in model_rows:
        identity = _parse_json(row[10], {}) or {}
        if want_fuel and str(identity.get("fuel") or "").lower() != want_fuel:
            continue
        if want_city and identity.get("city") != want_city:
            continue
        if want_station and identity.get("station_id") != want_station:
            continue
        models.append(
            {
                "model_id": row[0],
                "model_version": row[1],
                "trained_at": row[2],
                "origin": row[3],
                "model_kind": row[4],
                "contract_id": row[5],
                "app_version": row[7],
                "legacy": bool(row[8]),
                "metrics": _parse_json(row[9], None),
            }
        )
        if len(models) >= limit:
            break

    generations = [
        {
            "generation": row[0],
            "published_at": row[1],
            "origin": row[2],
            "forecast_version": row[3],
            "calibrated": bool(row[4]),
            "decision_ready": bool(row[5]),
            "row_count": row[6],
        }
        for row in generation_rows
    ]
    return {
        "generated_at": _now_iso(),
        "models": models,
        "generations": generations,
        "error_code": None,
    }


def read_points(
    settings,
    *,
    model_id: str | None,
    generation: str | None,
    city: str,
    station_id: str,
    fuel: str,
) -> dict:
    """Gespeicherte Kurven je Station/Kraftstoff — JSON-Roundtrip exakt.

    Nach ``model_id`` wird die jüngste Generation gewählt, die diesen Fit
    trägt; nach ``generation`` exakt diese. ``provenance`` kommt als Objekt,
    nicht als String. Fehlt die DB: ``error_code="history_not_available"``.
    """
    base = {
        "model_id": model_id,
        "generation": generation,
        "points": [],
        "points_3d": [],
        "points_7d": [],
        "provenance": {},
        "error_code": None,
    }
    if not city or not station_id or not fuel:
        return {**base, "error_code": "invalid_query"}
    if not model_id and not generation:
        return {**base, "error_code": "invalid_query"}
    conn, error = _read_available(settings)
    if conn is None:
        return {**base, "error_code": error.get("error_code")}
    try:
        if model_id:
            found = conn.execute(
                """
                SELECT generation, model_id, points_json, points_3d_json,
                       points_7d_json, provenance_json
                FROM forecast_snapshots
                WHERE model_id = ? AND city = ? AND station_id = ? AND fuel = ?
                ORDER BY origin DESC, written_at DESC
                LIMIT 1
                """,
                (str(model_id), city, station_id, str(fuel).lower()),
            ).fetchone()
        else:
            found = conn.execute(
                """
                SELECT generation, model_id, points_json, points_3d_json,
                       points_7d_json, provenance_json
                FROM forecast_snapshots
                WHERE generation = ? AND city = ? AND station_id = ? AND fuel = ?
                LIMIT 1
                """,
                (str(generation), city, station_id, str(fuel).lower()),
            ).fetchone()
    except sqlite3.Error:
        return {**base, "error_code": "history_not_available"}
    finally:
        conn.close()
    if found is None:
        return {**base, "error_code": "snapshot_not_found"}
    return {
        "model_id": found[1],
        "generation": found[0],
        "points": _parse_json(found[2], []),
        "points_3d": _parse_json(found[3], []),
        "points_7d": _parse_json(found[4], []),
        "provenance": _parse_json(found[5], {}),
        "error_code": None,
    }


def mae_rmse(pairs) -> dict:
    """Reine MAE/RMSE-Rechnung über ``(q50, actual)``-Paare in €/L → ct/L.

    Leere Menge oder ausschließlich nicht-finite Paare liefern
    ``{"mae_ct": None, "rmse_ct": None, "n": 0}`` — nichts schätzen,
    nichts auffüllen. ``None``-Preise (geschlossene/fehlende Messung) werden
    übersprungen, nicht als 0 gewertet.
    """
    usable: list[tuple[float, float]] = []
    for pair in pairs or ():
        try:
            q50, actual = pair
            q50 = float(q50)
            actual = float(actual)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(q50) and math.isfinite(actual)):
            continue
        usable.append((q50, actual))
    if not usable:
        return {"mae_ct": None, "rmse_ct": None, "n": 0}
    mae = sum(abs(q50 - actual) for q50, actual in usable) / len(usable) * 100.0
    rmse = (
        math.sqrt(sum((q50 - actual) ** 2 for q50, actual in usable) / len(usable))
        * 100.0
    )
    return {"mae_ct": mae, "rmse_ct": rmse, "n": len(usable)}


def _q50_by_stamp(points) -> dict[pd.Timestamp, float]:
    out: dict[pd.Timestamp, float] = {}
    for point in points or ():
        if not isinstance(point, dict):
            continue
        raw = point.get("q50")
        if raw is None:
            continue
        try:
            value = float(raw)
            stamp = pd.Timestamp(point.get("timestamp"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value) or pd.isna(stamp):
            continue
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        else:
            stamp = stamp.tz_convert("UTC")
        out[stamp] = value
    return out


def _actual_by_stamp(series_payload) -> dict[pd.Timestamp, float]:
    out: dict[pd.Timestamp, float] = {}
    if not isinstance(series_payload, dict):
        return out
    for point in series_payload.get("points") or ():
        if not isinstance(point, dict):
            continue
        raw = point.get("price")
        if raw is None:
            continue
        try:
            value = float(raw)
            stamp = pd.Timestamp(point.get("timestamp"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value) or pd.isna(stamp):
            continue
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        else:
            stamp = stamp.tz_convert("UTC")
        out[stamp] = value
    return out


def _model_meta(conn: sqlite3.Connection, model_id: str) -> dict | None:
    row = conn.execute(
        """
        SELECT model_id, model_version, trained_at, origin
        FROM model_runs WHERE model_id = ?
        """,
        (model_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "model_id": row[0],
        "model_version": row[1],
        "trained_at": row[2],
        "origin": row[3],
    }


def _stored_curve(
    conn: sqlite3.Connection,
    model_id: str,
    city: str,
    station_id: str,
    fuel: str,
    hours: int,
) -> dict[pd.Timestamp, float]:
    column = HORIZON_COLUMNS.get(int(hours), "points_json")
    row = conn.execute(
        f"""
        SELECT {column}
        FROM forecast_snapshots
        WHERE model_id = ? AND city = ? AND station_id = ? AND fuel = ?
        ORDER BY origin DESC, written_at DESC
        LIMIT 1
        """,
        (model_id, city, station_id, str(fuel).lower()),
    ).fetchone()
    if row is None:
        return {}
    return _q50_by_stamp(_parse_json(row[0], []))


def compare_models(
    settings,
    live_data,
    *,
    model_id_a: str,
    model_id_b: str,
    city: str,
    station_id: str,
    fuel: str,
    hours: int,
) -> dict:
    """Alt/Neu/IST auf demselben Zeitraum (A5-Vertrag).

    Nur gemeinsame Zeitstempel mit endlichem ``q50`` **und** endlichem
    Ist-Preis zählen; ``delta = B − A`` (positiv = B schlechter). Unter zwei
    gemeinsamen Punkten gibt es keine Zahl, sondern
    ``error_code="insufficient_overlap"`` — nichts schätzen.
    """
    if int(hours) not in HORIZON_COLUMNS:
        raise ValueError("invalid_query")
    if not city or not station_id or not fuel:
        raise ValueError("invalid_query")

    def _answer(models, delta, window, error_code, actual_source=None):
        payload = {
            "window": window,
            "models": models,
            "delta": delta,
            "error_code": error_code,
        }
        if actual_source is not None:
            payload["actual_source"] = actual_source
        return payload

    if str(model_id_a) == str(model_id_b):
        return _answer([], {"mae_ct": None, "rmse_ct": None}, None, "same_model")

    conn, error = _read_available(settings)
    if conn is None:
        return _answer(
            [{"model_id": model_id_a}, {"model_id": model_id_b}],
            {"mae_ct": None, "rmse_ct": None},
            None,
            error.get("error_code"),
        )
    try:
        meta_a = _model_meta(conn, str(model_id_a))
        meta_b = _model_meta(conn, str(model_id_b))
        if meta_a is None or meta_b is None:
            return _answer(
                [{"model_id": model_id_a}, {"model_id": model_id_b}],
                {"mae_ct": None, "rmse_ct": None},
                None,
                "model_not_found",
            )
        curve_a = _stored_curve(conn, str(model_id_a), city, station_id, fuel, hours)
        curve_b = _stored_curve(conn, str(model_id_b), city, station_id, fuel, hours)
    except sqlite3.Error:
        return _answer(
            [{"model_id": model_id_a}, {"model_id": model_id_b}],
            {"mae_ct": None, "rmse_ct": None},
            None,
            "history_not_available",
        )
    finally:
        conn.close()

    # Schritt 3: gemeinsame Zeitstempel mit endlichem q50 beider Kurven.
    common = sorted(set(curve_a) & set(curve_b))
    actual: dict[pd.Timestamp, float] = {}
    actual_source = None
    if common:
        # Erst jetzt die Ist-Kurven holen — bei leerer Schnittmenge keine
        # Influx-Abfrage.
        actual = _actual_by_stamp(live_data.series(station_id, city, fuel, hours=168))
        actual_source = "series"

    menge = [stamp for stamp in common if stamp in actual]
    n = len(menge)
    model_a = {
        **meta_a,
        "mae_ct": None,
        "rmse_ct": None,
        "n": n,
    }
    model_b = {
        **meta_b,
        "mae_ct": None,
        "rmse_ct": None,
        "n": n,
    }
    delta = {"mae_ct": None, "rmse_ct": None}
    if n < 2:
        return _answer(
            [model_a, model_b],
            delta,
            None,
            "insufficient_overlap",
            actual_source,
        )

    scores_a = mae_rmse([(curve_a[t], actual[t]) for t in menge])
    scores_b = mae_rmse([(curve_b[t], actual[t]) for t in menge])
    model_a.update(mae_ct=scores_a["mae_ct"], rmse_ct=scores_a["rmse_ct"])
    model_b.update(mae_ct=scores_b["mae_ct"], rmse_ct=scores_b["rmse_ct"])
    delta = {
        "mae_ct": scores_b["mae_ct"] - scores_a["mae_ct"],
        "rmse_ct": scores_b["rmse_ct"] - scores_a["rmse_ct"],
    }
    window = {
        "from": min(menge).isoformat(),
        "to": max(menge).isoformat(),
        "n": n,
    }
    return _answer([model_a, model_b], delta, window, None, actual_source)
