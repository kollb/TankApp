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

/**
 * Einmalige Gültigkeitsgründe über mehrere Prognosen hinweg, in der
 * bekannten Reihenfolge — für den Sammelhinweis „kein anzeigbarer
 * Modellstand“, statt pro Station denselben Block zu wiederholen. Unbekannte
 * Codes kommen deterministisch alphabetisch dahinter und bleiben sichtbar.
 */
export function validityReasonsOf(
  rows: readonly { validity_reasons?: string[] }[],
): string[] {
  const seen = new Set<string>();
  for (const row of rows) {
    for (const reason of row.validity_reasons ?? []) seen.add(reason);
  }
  const known = VALIDITY_ORDER.filter((reason) => seen.has(reason));
  const unknown = [...seen]
    .filter((reason) => !(VALIDITY_ORDER as readonly string[]).includes(reason))
    .sort();
  return [...known, ...unknown];
}

/**
 * Stunden-Label des rollenden 24-h-Streifens: „07 Uhr“ — und wenn die Zelle
 * zum Vortag gehört (25 Zellen können dieselbe Stundenzahl zweimal
 * enthalten) mit Datum: „07 Uhr · 16.12.“. `day` ist das Ortsdatum des
 * Fensterendes aus der API (`series.day`), `date` das der Zelle.
 */
export function hourLabel(
  hour: string,
  date?: string | null,
  day?: string | null,
): string {
  const hh = /^\d{1,2}$/.test(hour) ? hour.padStart(2, "0") : hour;
  const dated =
    date && day && date !== day && /^\d{4}-\d{2}-\d{2}$/.test(date)
      ? ` · ${date.slice(8, 10)}.${date.slice(5, 7)}.`
      : "";
  return `${hh} Uhr${dated}`;
}

/**
 * Step-Line der gemeldeten Stundenwerte (SVG-Pfad): waagerecht je Zelle,
 * Sprung an der Zellengrenze. `null` (keine Meldung) **bricht** die Linie —
 * Lücken bleiben offen und werden nie überbrückt. Ohne einen einzigen
 * Zahlenwert liefert der Pfad "" (die Oberfläche zeigt dann einen
 * ehrlichen Leerhinweis statt einer leeren Kurve).
 */
export function sparklineStep(
  values: readonly (number | null)[],
  width: number,
  height: number,
  pad = 2,
): string {
  const nums = values.filter(
    (value): value is number => typeof value === "number" && Number.isFinite(value),
  );
  if (!nums.length || width <= 0 || height <= 0 || pad * 2 >= width || pad * 2 >= height) {
    return "";
  }
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const span = max - min;
  const innerHeight = Math.max(1, height - 2 * pad);
  const y = (value: number): number =>
    span === 0 ? height / 2 : height - pad - ((value - min) / span) * innerHeight;
  const bucketWidth = (width - 2 * pad) / values.length;
  const x0 = (index: number): number => pad + index * bucketWidth;
  const x1 = (index: number): number => pad + (index + 1) * bucketWidth;
  const segments: string[] = [];
  let runStart = -1;
  const flush = (runEnd: number): void => {
    if (runStart < 0 || runEnd < runStart) {
      runStart = -1;
      return;
    }
    const commands = [
      `M ${x0(runStart).toFixed(2)} ${y(values[runStart] as number).toFixed(2)}`,
    ];
    for (let index = runStart; index <= runEnd; index += 1) {
      commands.push(`H ${x1(index).toFixed(2)}`);
      if (index < runEnd) {
        const nextY = y(values[index + 1] as number);
        if (nextY.toFixed(2) !== y(values[index] as number).toFixed(2)) {
          commands.push(`V ${nextY.toFixed(2)}`);
        }
      }
    }
    segments.push(commands.join(" "));
    runStart = -1;
  };
  for (let index = 0; index < values.length; index += 1) {
    const value = values[index];
    if (typeof value !== "number" || !Number.isFinite(value)) {
      flush(index - 1);
      continue;
    }
    if (runStart < 0) runStart = index;
  }
  flush(values.length - 1);
  return segments.join(" ");
}
