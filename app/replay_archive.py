"""Archivpreise als nachgestellte Polls für den Replay (0.92.0).

Der Live-Refresh trainiert auf InfluxDB **und** dem Tankerkönig-Archiv, der
Replay-Export las bis 0.91.x nur InfluxDB. Reicht der Live-Bestand weniger
als 28 Trainingstage vor den simulierten Tag zurück, war dieser Tag deshalb
nicht fitbar (``insufficient_history``) — jeder Tag bis vier Wochen nach dem
ersten UUID-Poll endete als Fold-Fehler, obwohl die Historie im Archiv lag.

Das Archiv enthält Änderungsereignisse, keine Polls. Ein Fold braucht aber
beides: Trainingspunkte und einen **frischen** Preis zum Ursprung. Dieses
Modul stellt deshalb nach, was der Collector gesehen hätte: Zu jedem
Pollzeitpunkt gilt der letzte gemeldete Preis.

Regeln:

* Nur vor dem ersten Live-Poll je Station. Live-Daten werden nie ergänzt
  oder ersetzt (gleiche Eigentumsgrenze wie ``engine.bootstrap``).
* Nur im Polling-Fenster und höchstens ``ARCHIVE_CARRY_HOURS`` nach dem
  letzten Ereignis. Das Archiv nennt keine Öffnungszeiten; eine nächtliche
  Pause wird so zur Lücke statt zu einem durchgehend „offenen“ Preis.
* Ein Ereignis ohne gültigen Preis (Sorte abgemeldet) beendet das
  Fortschreiben.
* Ein Poll sieht nur Ereignisse bis zu seinem eigenen Zeitpunkt — der
  Bestand bleibt Point-in-Time.

Grenze: ``status="open"`` heißt hier „es galt ein gemeldeter Preis“, nicht
„die Station hatte nachweislich geöffnet“. Die Evidenz trägt deshalb
``price_basis="archive"``.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pandas as pd

from engine.data import scheduled

ARCHIVE_CARRY_HOURS = 4
ARCHIVE_SOURCE = "history"
POLL_CADENCES = (5, 10, 15, 20, 30, 60)
COLUMNS = [
    "timestamp",
    "city",
    "station_id",
    "station_name",
    "fuel",
    "price",
    "status",
    "source",
]


def poll_cadence_minutes(settings) -> int:
    """Poll-Abstand je Station aus ``polling.json`` (wie ``app/refresh.py``)."""
    try:
        payload = json.loads(settings.polling.read_text(encoding="utf-8-sig"))
        value = len(payload["sets"]) * payload.get("request_interval_seconds", 300) / 60
    except (OSError, ValueError, KeyError, TypeError):
        return 5
    return next((step for step in POLL_CADENCES if step >= value), 60)


def expand_events(
    events: pd.DataFrame,
    *,
    start: pd.Timestamp,
    stop: pd.Timestamp,
    cadence_minutes: int,
    cfg,
) -> pd.Series:
    """Änderungsereignisse **einer** Station → Preis je Pollzeitpunkt."""
    empty = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    if events.empty or stop <= start:
        return empty
    ordered = events.sort_values("timestamp", kind="stable").drop_duplicates(
        "timestamp", keep="last"
    )
    grid = pd.date_range(start, stop, freq=f"{cadence_minutes}min", inclusive="left")
    grid = grid[scheduled(grid, cfg)]
    if not len(grid):
        return empty
    prices = pd.to_numeric(ordered["price"], errors="coerce")
    if "status" in ordered.columns:
        # Ein numerischer Preis auf einer geschlossenen/unbekannten Zeile ist
        # weiterhin eine Barriere. Fehlender oder leerer Status bleibt wie in
        # ``engine.data`` ein Legacy-open.
        status = ordered["status"].fillna("open").astype(str).str.strip().str.lower()
        prices = prices.where(status.isin(("", "open")))
    known = pd.Series(
        prices.to_numpy(dtype=float),
        index=pd.DatetimeIndex(ordered["timestamp"]),
    )
    position = known.index.searchsorted(grid, side="right") - 1
    valid = position >= 0
    grid, position = grid[valid], position[valid]
    if not len(grid):
        return empty
    age = grid - known.index[position]
    prices = pd.Series(known.to_numpy()[position], index=grid)
    return prices.loc[age <= pd.Timedelta(hours=ARCHIVE_CARRY_HOURS)].dropna()


def archive_polls(
    settings,
    *,
    fuel: str,
    start: dt.date,
    stop: dt.date,
    live: pd.DataFrame,
    cfg,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Nachgestellte Polls vor dem Live-Beginn je Station samt Qualitätszählern."""
    from .data import metadata
    from .history import prepare_archive

    metas, error = metadata(settings)
    if error or not metas:
        return pd.DataFrame(columns=COLUMNS), {"error": error or "no_stations"}
    boundary = {}
    labels = {}
    if not live.empty and "fuel" in live.columns:
        live = live.loc[
            live["fuel"].fillna("").astype(str).str.strip().str.lower() == fuel.lower()
        ]
    if not live.empty:
        grouped = live.groupby(live["station_id"].astype(str), sort=False)
        boundary = grouped["timestamp"].min().to_dict()
        labels = grouped["city"].first().to_dict()
    window_start = pd.Timestamp(start, tz=cfg.timezone).tz_convert("UTC")
    window_stop = pd.Timestamp(stop, tz=cfg.timezone).tz_convert("UTC")
    ends = {
        uid: min(boundary.get(uid, window_stop), window_stop) for _city, uid in metas
    }
    latest = max(ends.values())
    archive_stop = min(
        stop, latest.tz_convert(cfg.timezone).date() + dt.timedelta(days=1)
    )
    paths, quality = prepare_archive(
        settings.archive,
        metas,
        (fuel,),
        start,
        archive_stop,
        settings.runtime / "archive-cache",
    )
    quality = {**quality, "from": start.isoformat(), "to": archive_stop.isoformat()}
    parts = [
        pd.read_csv(
            path,
            usecols=lambda col: (
                col in {"timestamp", "station_id", "price", "status", "fuel"}
            ),
        )
        for path in paths
    ]
    parts = [part for part in parts if not part.empty]
    if not parts:
        return pd.DataFrame(columns=COLUMNS), {**quality, "polls": 0, "stations": 0}
    events = pd.concat(parts, ignore_index=True)
    if "fuel" in events.columns:
        events = events.loc[
            events["fuel"].fillna("").astype(str).str.strip().str.lower()
            == fuel.lower()
        ].copy()
    events["timestamp"] = pd.to_datetime(
        events["timestamp"], utc=True, format="ISO8601"
    )
    cadence = poll_cadence_minutes(settings)
    by_station = dict(tuple(events.groupby("station_id", sort=False)))
    frames = []
    for (city, uid), meta in metas.items():
        own = by_station.get(uid)
        if own is None:
            continue
        prices = expand_events(
            own,
            start=window_start,
            stop=ends[uid],
            cadence_minutes=cadence,
            cfg=cfg,
        )
        if prices.empty:
            continue
        frames.append(
            pd.DataFrame(
                {
                    "timestamp": prices.index,
                    # ``engine.bootstrap`` verlangt je Station genau ein Label.
                    "city": labels.get(uid, city),
                    "station_id": uid,
                    "station_name": meta.get("name") or uid,
                    "fuel": fuel.upper(),
                    "price": prices.to_numpy(),
                    "status": "open",
                    "source": ARCHIVE_SOURCE,
                }
            )
        )
    frame = (
        pd.concat(frames, ignore_index=True)
        if frames
        else pd.DataFrame(columns=COLUMNS)
    )
    return frame, {
        **quality,
        "polls": int(len(frame)),
        "stations": len(frames),
        "cadence_minutes": cadence,
    }
