/**
 * ReadEdition (RP2) — reine Darstellungslogik, deckungsgleich mit
 * `rp2/read_model.py`. Die API liefert die Felder bereits mit; hier wird
 * defensiv abgeleitet, damit ein älterer Zwischenstand nicht still falsch
 * dargestellt wird. Keine Entscheidungen, keine Freigaben — nur Anzeige.
 */

export type Freshness = "fresh" | "amber" | "older";
export type RankGroup = "fresh" | "older_closed";

export const FRESH_MAX_MIN = 30;
export const STALE_WARN_MIN = 60;

export type ReadStation = {
  status: string;
  price?: number | null;
  age_minutes?: number | null;
  freshness?: Freshness;
  rank_group?: RankGroup;
  name?: string;
  station_id?: string;
};

export function isOpenPriced(s: ReadStation): boolean {
  return s.status === "open" && typeof s.price === "number" && Number.isFinite(s.price);
}

export function freshnessOf(s: ReadStation): Freshness {
  if (s.freshness === "fresh" || s.freshness === "amber" || s.freshness === "older") {
    return s.freshness;
  }
  const age = typeof s.age_minutes === "number" ? s.age_minutes : null;
  if (!isOpenPriced(s) || age === null) return "older";
  if (age <= FRESH_MAX_MIN) return "fresh";
  if (age <= STALE_WARN_MIN) return "amber";
  return "older";
}

export function rankGroupOf(s: ReadStation): RankGroup {
  if (s.rank_group === "fresh" || s.rank_group === "older_closed") {
    return s.rank_group;
  }
  const age = typeof s.age_minutes === "number" ? s.age_minutes : null;
  return isOpenPriced(s) && age !== null && age <= FRESH_MAX_MIN ? "fresh" : "older_closed";
}

export type StationGroups<T> = { fresh: T[]; olderClosed: T[] };

/**
 * Fresh-first-Aufteilung fürs Stationen-Raster. Frische Meldungen nach Preis
 * aufsteigend, danach Name; die Gruppe „Ältere / geschlossene Meldungen“
 * sortiert offene ältere Meldungen (nach Preis, dann Alter) vor geschlossenen.
 */
export function splitStations<T extends ReadStation>(stations: T[]): StationGroups<T> {
  const fresh: T[] = [];
  const olderClosed: T[] = [];
  for (const station of stations) {
    (rankGroupOf(station) === "fresh" ? fresh : olderClosed).push(station);
  }
  const name = (s: T) => (s.name ?? s.station_id ?? "").toLowerCase();
  const price = (s: T) =>
    isOpenPriced(s) ? (s.price as number) : Number.POSITIVE_INFINITY;
  const age = (s: T) =>
    typeof s.age_minutes === "number" ? s.age_minutes : Number.POSITIVE_INFINITY;
  fresh.sort((a, b) => price(a) - price(b) || name(a).localeCompare(name(b)));
  olderClosed.sort((a, b) => {
    const aClosed = a.status !== "open";
    const bClosed = b.status !== "open";
    if (aClosed !== bClosed) return aClosed ? 1 : -1;
    return price(a) - price(b) || age(a) - age(b) || name(a).localeCompare(name(b));
  });
  return { fresh, olderClosed };
}

const VALIDITY_LABELS: Record<string, string> = {
  stale_forecast: "Prognosedaten sind zu alt oder ihre Gültigkeit ist abgelaufen.",
  no_calibration: "Keine aktive Kalibrierung — die Quantile sind nicht abgesichert.",
  low_coverage: "Die Abdeckung der letzten sieben Tage lag unter dem Zielniveau.",
  missing_points: "Keine gültigen Punkte im Prognose-Horizont.",
};

export function validityReasonLabel(code: string): string {
  return VALIDITY_LABELS[code] ?? "Nicht belastbar — Grund nicht erfasst.";
}

export const VALIDITY_ORDER = [
  "stale_forecast",
  "no_calibration",
  "low_coverage",
  "missing_points",
] as const;
