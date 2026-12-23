"""Read real CSV observations, preserving status barriers and information time.

Nothing in this module estimates statistics from future prices. Grid labels are
*availability* times (ceiling, not flooring); a 06:03 poll cannot inform 06:00.
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .config import Config

REQUIRED = {"timestamp", "station_id", "city", "fuel", "price"}
OPTIONAL = {"status", "source", "station_name"}


def parse_times(values: pd.Series, timezone: str) -> pd.Series:
    """Offset timestamps are absolute; legacy naive history is Berlin time.

    Legacy files lost their DST offset. Ambiguous/nonexistent wall times are
    deliberately NaT rather than assigning invented UTC instants.
    """
    text = values.astype("string").str.strip()
    aware = text.str.contains(r"(?:Z|[+-]\d{2}:?\d{2})$", case=False, na=False)
    out = pd.Series(pd.NaT, index=values.index, dtype="datetime64[ns, UTC]")
    out.loc[aware] = pd.to_datetime(
        text[aware], format="mixed", errors="coerce", utc=True
    )
    naive = pd.to_datetime(text[~aware], format="mixed", errors="coerce")
    out.loc[~aware] = naive.dt.tz_localize(
        timezone, ambiguous="NaT", nonexistent="NaT"
    ).dt.tz_convert("UTC")
    return out


def drop_duplicate_observations(df: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Eine Meldung je Schlüssel, für Training und Replay nach derselben Regel.

    Influx schlägt Archiv, ein gemeldeter Status schlägt einen fehlenden; bei
    Gleichstand gewinnt die letzte Eingabezeile (stabile Sortierung). Das
    Ergebnis ist nach ``keys`` sortiert.
    """
    rank = pd.Series(0, index=range(len(df)))
    if "source" in df.columns:
        source = df["source"].astype("string").str.strip().str.lower()
        rank += 2 * source.eq("influxdb").fillna(False).to_numpy(dtype=int)
    if "status_known" in df.columns:
        rank += df["status_known"].to_numpy(dtype=int)
    elif "status" in df.columns:
        status = df["status"].astype("string").str.strip()
        rank += status.ne("").fillna(False).to_numpy(dtype=int)
    return (
        df.assign(_priority=rank.to_numpy())
        .sort_values(keys + ["_priority"], kind="stable")
        .drop_duplicates(keys, keep="last")
        .drop(columns="_priority")
    )


def normalize_observations(raw: pd.DataFrame, cfg: Config) -> tuple[pd.DataFrame, dict]:
    missing = REQUIRED - set(raw.columns)
    if missing:
        raise ValueError(f"CSV-Spalten fehlen: {', '.join(sorted(missing))}")
    df = raw.copy()
    quality = {"input_rows": len(df)}
    for col in ("station_id", "city", "fuel"):
        df[col] = df[col].fillna("").astype(str).str.strip()
        if df[col].eq("").any():
            raise ValueError(f"Leere Werte in Pflichtspalte {col}.")
    df["fuel"] = df.fuel.str.upper()
    if not df.fuel.isin(["E5", "E10", "DIESEL"]).all():
        raise ValueError("Unbekannter Kraftstoff; erwartet E5, E10 oder DIESEL.")
    df["timestamp"] = parse_times(df.timestamp, cfg.timezone)
    quality["invalid_or_ambiguous_timestamps"] = int(df.timestamp.isna().sum())
    df = df.loc[df.timestamp.notna()].copy()
    if df.empty:
        raise ValueError(
            "Keine gültigen Zeitstempel (UTC-Offset bzw. Zeitzone prüfen)."
        )
    df["status_known"] = df.get(
        "status", pd.Series(index=df.index, dtype="string")
    ).notna()
    status = df.get("status", pd.Series("open", index=df.index)).fillna("open")
    df["status"] = status.astype(str).str.strip().str.lower()
    df["status_known"] &= df.status.ne("")
    df.loc[df.status.eq(""), "status"] = "open"
    df["source"] = df.get("source", pd.Series("history", index=df.index)).fillna(
        "history"
    )
    df["source"] = df.source.astype(str).str.strip().str.lower()
    if df.source.str.contains(r"demo|synthetic|sample", regex=True).any():
        raise ValueError(
            "Demo-/synthetische Daten sind kein Eingang für die Echt-Daten-Engine."
        )
    df["station_name"] = df.get("station_name", df.station_id).fillna(df.station_id)
    # A bad/missing price is still an observation: it must stop forward fill.
    price = pd.to_numeric(df.price, errors="coerce")
    valid_price = (price.between(0.4, 5.0) & np.isfinite(price)).fillna(False)
    # bool True is a Python number, but is never a fuel price.
    valid_price &= ~df.price.map(lambda value: isinstance(value, (bool, np.bool_)))
    quality["invalid_open_prices"] = int((~valid_price & df.status.eq("open")).sum())
    df["price"] = price.where(valid_price & df.status.eq("open"))
    quality["rows_without_status"] = int((~df.status_known).sum())
    keys = ["city", "station_id", "fuel", "timestamp"]
    before = len(df)
    df = drop_duplicate_observations(df, keys)
    quality["duplicates_removed"] = before - len(df)
    df = df.sort_values("timestamp", kind="stable").reset_index(drop=True)
    quality["rows"] = len(df)
    quality["sources"] = sorted(df.source.unique().tolist())
    quality["first_timestamp"] = df.timestamp.min().isoformat()
    quality["last_timestamp"] = df.timestamp.max().isoformat()
    return df, quality


def load_observations(
    paths: list[Path],
    cfg: Config,
    fuel: str = "E10",
    station_ids: set[str] | None = None,
) -> tuple[pd.DataFrame, dict]:
    chunks = []
    for path in paths:
        for chunk in pd.read_csv(
            path,
            usecols=lambda col: col in REQUIRED | OPTIONAL,
            dtype="string",
            chunksize=200_000,
        ):
            if "fuel" not in chunk:
                raise ValueError(f"{path.name}: Spalte fuel fehlt.")
            chunk = chunk.loc[chunk.fuel.str.upper().eq(fuel.upper())]
            if station_ids is not None:
                if "station_id" not in chunk:
                    raise ValueError(f"{path.name}: Spalte station_id fehlt.")
                chunk = chunk.loc[chunk.station_id.isin(station_ids)]
            if not chunk.empty:
                chunks.append(chunk)
    if not chunks:
        raise ValueError(f"Keine Daten für {fuel} / die gewählten Stationen gefunden.")
    return normalize_observations(pd.concat(chunks, ignore_index=True), cfg)


# Hampel-Filter (Konzept §3.1 Schritt 3), M2 **kausal**: 120-min-Fenster der
# *Vergangenheit* (25 Punkte auf dem 5-Minuten-Raster), Schranke
# max(5 · 1,4826 · MAD, 1 ct). Zwei Schutzstufen:
# - Der 1-ct-Boden: bei flachem Fenster (MAD → 0) fällt nur, was über einer
#   ganzen Cent-Abweichung liegt — Rauschen und die glatte Tageskurve bleiben.
# - Isolation: entfernt wird nur der *einzelne* Punkt, dessen unmittelbarer
#   Vorgänger innerhalb der Schranke bleibt. Ein API-Artefakt (Einzel-Poll
#   mit falscher Dezimalstelle) reitet im nächsten Poll zurück und wird als
#   isoliert erkannt; ein persistenter Preissprung bleibt ab dem zweiten Poll
#   stehen (der Vorgänger weicht dann ebenso ab).
#
# Warum kausal (nachlaufend) statt zentriert: Die zentrierte Maske wurde auf
# dem gesamten Bestand gerechnet, bevor die Backtest-Folds ihre Vergangenheit
# abschneiden — die Maske eines früheren Cutoffs hing damit von späteren
# Beobachtungen ab (Befund M2), und live steht der „zukünftige“ Nachbar am
# Datenrand ohnehin nie zur Verfügung. Nachlaufend hängt die Entscheidung für
# einen Punkt nur von Daten ≤ diesem Punkt ab: Live und Backtest sehen
# dieselbe Aufbereitung, und ein angehängter Suffix ändert keine frühere
# Maske. Preis der Kausalität: Der *erste* Poll eines echten Sprungs ist vom
# Vorgänger allein nicht von einem Artefakt zu unterscheiden und fällt
# ggf. aus (FFill überbrückt einen Bucket); ab der Bestätigung bleibt der
# Sprung vollständig erhalten. Retrospektive Datenqualitätsdiagnostik, die
# bewusst beide Nachbarn nutzt, gehört nicht in diesen Trainingspfad.
HAMPEL_WINDOW_POINTS = 25
HAMPEL_ABS_FLOOR_EUR = 0.01


def hampel_mask(price: pd.Series) -> tuple[pd.Series, int]:
    """0/1-Maske: 1, wenn der Punkt ein plausibles API-Artefakt ist.

    Rechnet über die beobachteten Preise (NaN = geschlossen/fehlt und bricht
    das Fenster nicht, liefert aber auch keine Schranke). Weniger als 3
    unterstützte Punkte im Fenster → keine Robuststatistik, kein Flag.

    Kausal (M2): Fenster und Isolation schauen ausschließlich zurück, die
    Maske eines Zeitpunkts ist damit unabhängig von jedem späteren Suffix —
    dieselbe Aufbereitung live und in jedem Backtest-Fold.
    """
    median = price.rolling(HAMPEL_WINDOW_POINTS, center=False, min_periods=3).median()
    mad = (
        (price - median)
        .abs()
        .rolling(HAMPEL_WINDOW_POINTS, center=False, min_periods=3)
        .median()
    )
    bound = np.maximum(5 * 1.4826 * mad, HAMPEL_ABS_FLOOR_EUR)
    deviation = (price - median).abs()
    deviated = (price.notna() & median.notna() & (deviation > bound)).fillna(False)
    neighbor = deviated.shift(1, fill_value=False)
    masked = deviated & ~neighbor
    return masked, int(masked.sum())


@dataclass
class PriceSeries:
    city: str
    station_id: str
    station_name: str
    fuel: str
    frame: pd.DataFrame
    hampel_removed: int = 0

    def identity(self) -> dict:
        return {
            key: getattr(self, key)
            for key in ("city", "station_id", "station_name", "fuel")
        }


def prepare_series(observations: pd.DataFrame, cfg: Config) -> list[PriceSeries]:
    result = []
    for (city, station_id, fuel), group in observations.groupby(
        ["city", "station_id", "fuel"], sort=True
    ):
        group = group.sort_values("timestamp", kind="stable").copy()
        name = str(group.station_name.iloc[-1])
        group["available_at"] = group.timestamp.dt.ceil(f"{cfg.step_minutes}min")
        # Last *row*, not last non-null value: closed/no-prices/unsupported fuel
        # must not resurrect the preceding open price.
        group = group.drop_duplicates("available_at", keep="last").set_index(
            "available_at"
        )
        # Hampel-Filter (Konzept §3.1 Schritt 3): gegen API-Artefakte *vor*
        # Raster/FFill — ein Artefakt-Preis darf nicht gefillt oder gefittet
        # werden. Entfernte Preise fallen aus; frische Nachbarn übernehmen
        # über den bestehenden FFill, weiter entfernt wird es ehrlich stale.
        # M2: vor-Hampel-Beobachtungen bleiben als eigene Spalte erhalten.
        # Der kausale Filter formt die Trainingspreise (``price``); die
        # retrospektive Datenqualitäts-Diagnostik (12-Uhr-Regel-Zähler in
        # ``fit``) liest dagegen ``price_raw`` und bleibt so vom Filter
        # getrennt — ein echter, anhaltender Sprung würde sonst an seiner
        # Anstiegsflanke maskiert und der Zähler blind.
        raw_observed = group.price.copy()
        artifact, removed = hampel_mask(group.price)
        group["price"] = group.price.mask(artifact)
        grid = pd.date_range(
            group.index.min(), group.index.max(), freq=f"{cfg.step_minutes}min"
        )
        state = group.reindex(grid, method="ffill")
        raw_state = raw_observed.reindex(grid, method="ffill")
        age = (pd.Series(grid, index=grid) - state.timestamp).dt.total_seconds() / 60
        fresh = age.le(cfg.ffill_minutes)
        valid = fresh & state.status.eq("open") & state.price.notna()
        # Diagnose-Gültigkeit ohne Hampel-Maske: ``price_raw`` soll die rohe
        # Beobachtung auch dort zeigen, wo der Filter sie als Artefakt
        # verworfen hat — sonst wäre der Zähler genau an der Anstiegsflanke
        # blind, die er prüfen soll.
        valid_raw = fresh & state.status.eq("open") & raw_state.notna()
        frame = pd.DataFrame(
            {
                "price": state.price.where(valid).astype(float),
                "price_raw": raw_state.where(valid_raw).astype(float),
                "observed": grid.isin(group.index) & valid,
                "response_observed": grid.isin(group.index),
                "available": fresh,
                "status": state.status.where(fresh, "stale"),
                "status_known": state.status_known & fresh,
                "source": state.source,
                "age_minutes": age,
                "observed_at": state.timestamp.where(fresh),
            },
            index=grid,
        )
        frame.index.name = "timestamp"
        result.append(PriceSeries(city, station_id, name, fuel, frame, removed))
    return result


def scheduled(index: pd.DatetimeIndex, cfg: Config) -> np.ndarray:
    hours = index.tz_convert(cfg.timezone).hour
    return np.asarray((hours >= cfg.poll_start) & (hours < cfg.poll_end))


def local_day_hours(day: pd.Timestamp) -> float:
    """Wanduhr-Länge eines lokalen Kalendertags in Stunden (23, 24 oder 25).

    ``day`` ist ein zeitzonenbewusster, auf Mitternacht normalisierter
    Zeitpunkt (wie ``index.tz_convert(tz).normalize()``). Die Länge entsteht
    aus den beiden lokalen Mitternächten in UTC — an Zeitumstellungen 23 h
    (Frühjahr, Stunde fehlt) bzw. 25 h (Herbst, Stunde doppelt). Genau diese
    Tage bricht die Tagesblock-Logik (Vortages-Anker, 288 Slots je Tag), und
    genau diese Tage weist der Backtest aus (H5).

    Nicht definiert für Zeitzonen, deren Umstellung auf die lokale Mitternacht
    fällt: dort existiert die normalisierte Mitternacht nicht. Die Engine
    rechnet mit ``Europe/Berlin`` (Umstellung 02:00/03:00), dafür ist die
    Funktion exakt.
    """
    start = day.tz_convert("UTC")
    end = (day + pd.DateOffset(days=1)).tz_convert("UTC")
    return float((end - start).total_seconds() / 3600.0)


def dst_transition_days(days) -> list[pd.Timestamp]:
    """Die Tage aus ``days``, die keine 24 h Wanduhr haben — sortiert und unique.

    Rein auswählend: die Tage bleiben im Backtest enthalten und werden nur
    gekennzeichnet (H5). Ohne Zeitumstellung ist die Liste leer.
    """
    found = {
        day.normalize() for day in days if local_day_hours(day.normalize()) != 24.0
    }
    return sorted(found)


def describe(series: PriceSeries, cfg: Config) -> dict:
    frame = series.frame
    active = frame.loc[scheduled(frame.index, cfg)]
    return {
        **series.identity(),
        "first_grid_time": frame.index.min().isoformat(),
        "last_grid_time": frame.index.max().isoformat(),
        "open_days": int(
            frame.loc[frame.price.notna()]
            .index.tz_convert(cfg.timezone)
            .normalize()
            .nunique()
        ),
        "observed_prices": int(frame.observed.sum()),
        "filled_prices": int((frame.price.notna() & ~frame.observed).sum()),
        # Konzept §3.1 Schritt 3: vom Hampel-Filter entfernte Artefakt-Preise.
        "hampel_removed_points": int(series.hampel_removed),
        "scheduled_buckets": len(active),
        "response_coverage_pct": 100 * float(active.response_observed.mean())
        if len(active)
        else None,
        "usable_coverage_pct": 100 * float(active.available.mean())
        if len(active)
        else None,
        "unknown_status_buckets": int((~frame.status_known & frame.available).sum()),
    }
