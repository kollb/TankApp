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

function validIsoDate(value: string | null | undefined): string | null {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const year = Number(value.slice(0, 4));
  const month = Number(value.slice(5, 7));
  const day = Number(value.slice(8, 10));
  if (month < 1 || month > 12 || day < 1) return null;
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return day <= days[month - 1] ? value : null;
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
  const validDate = validIsoDate(date);
  const dated =
    validDate && day && validDate !== day
      ? ` · ${validDate.slice(8, 10)}.${validDate.slice(5, 7)}.`
      : "";
  return `${hh} Uhr${dated}`;
}

export const PRICE_CHART_HOUR_MS = 60 * 60 * 1000;

/** Bildet einen Apex-Scale-Tick auf seine linke echte Stundenzelle ab. */
export function priceChartScaleTickIndex(
  tickTime: number,
  start: number | undefined,
  cellCount: number,
): number {
  if (
    start === undefined ||
    !Number.isFinite(tickTime) ||
    !Number.isFinite(start) ||
    !Number.isInteger(cellCount) ||
    cellCount <= 0
  ) {
    return -1;
  }
  const offset = (tickTime - start) / PRICE_CHART_HOUR_MS;
  // Nur die Scale selbst darf beschriftet werden. Der Endpunkt darf auf der
  // letzten Zelle liegen; weiter außerhalb liegende Werte sind keine Tick-
  // Zellen und dürfen nicht still auf einen Endpunkt projiziert werden.
  if (offset < -1e-6 || offset > cellCount + 1e-6) return -1;
  return Math.max(
    0,
    Math.min(cellCount - 1, Math.floor(offset + 1e-6)),
  );
}

export type PriceChartHour = {
  hour: string;
  date?: string | null;
  /** Absoluter Beginn der Zelle; disambiguiert insbesondere die DST-Fold-Stunde. */
  start?: string | null;
  value?: number | null;
};
export type PriceChartPoint = { x: number; y: number | null };
export type PriceChartModel = {
  start: number | undefined;
  end: number | undefined;
  points: PriceChartPoint[];
  reportCount: number;
  hasReports: boolean;
  hasDrawableData: boolean;
  hasError: boolean;
};

function finiteTimestamp(value: string | null | undefined): number | undefined {
  const candidate = value?.trim() ?? "";
  const match = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$/.exec(candidate);
  if (!match) return undefined;
  const [, date, hour, minute, second = "0", offset] = match;
  if (!validIsoDate(date) || Number(hour) > 23 || Number(minute) > 59 || Number(second) > 59) {
    return undefined;
  }
  if (offset && offset !== "Z") {
    if (Number(offset.slice(1, 3)) > 23 || Number(offset.slice(-2)) > 59) return undefined;
  }
  const parsed = Date.parse(candidate);
  return Number.isFinite(parsed) ? parsed : undefined;
}

function localHourTimestamp(
  hour: PriceChartHour | undefined,
  day: string | null | undefined,
): number | undefined {
  const date = hour?.date == null ? validIsoDate(day) : validIsoDate(hour.date);
  const hh = hour?.hour;
  if (
    !date ||
    !hh ||
    !/^\d{1,2}$/.test(hh) ||
    Number(hh) > 23
  ) {
    return undefined;
  }
  const timestamp = finiteTimestamp(`${date}T${hh.padStart(2, "0")}:00:00`);
  if (timestamp === undefined) return undefined;
  // Date.parse normalisiert etwa den 31. Februar still in den März. Das
  // wäre eine erfundene Zeitachse; solche Zellen werden lieber nicht
  // gezeichnet, bis die API einen gültigen Fensterstart liefert.
  const parsed = new Date(timestamp);
  return parsed.getFullYear() === Number(date.slice(0, 4)) &&
    parsed.getMonth() === Number(date.slice(5, 7)) - 1 &&
    parsed.getDate() === Number(date.slice(8, 10)) &&
    parsed.getHours() === Number(hh)
    ? timestamp
    : undefined;
}

/**
 * Baut die absolute Timestamp-Achse aus dem rollenden API-Fenster. Die 25
 * Stundenzellen bleiben erhalten; der zusätzliche Punkt wiederholt lediglich
 * den letzten Stufenwert bis `window.to` und erfindet keine Meldung. Leere
 * oder unlesbare Zeitangaben erzeugen keinen künstlichen 1970er-Chart.
 */
export function priceChartModel(
  hours: readonly PriceChartHour[],
  timeWindow?: { from?: string | null; to?: string | null } | null,
  day?: string | null,
): PriceChartModel {
  const reportCount = hours.filter(
    (hour) => typeof hour.value === "number" && Number.isFinite(hour.value),
  ).length;
  const hasReports = reportCount > 0;
  const invalid = (): PriceChartModel => ({
    start: undefined,
    end: undefined,
    points: [],
    reportCount,
    hasReports,
    hasDrawableData: false,
    hasError: true,
  });
  if (!hours.length) {
    return {
      start: undefined,
      end: undefined,
      points: [],
      reportCount,
      hasReports,
      hasDrawableData: false,
      hasError: false,
    };
  }

  const validCellLabels = hours.every((hour) => {
    const validDate = hour.date == null || validIsoDate(hour.date) !== null;
    return (
      validDate &&
      /^\d{1,2}$/.test(hour.hour) &&
      Number(hour.hour) <= 23 &&
      (day == null || validIsoDate(day) !== null)
    );
  });
  if (!validCellLabels) return invalid();

  const rawStart = timeWindow?.from;
  const windowStart = finiteTimestamp(rawStart);
  if (rawStart != null && windowStart === undefined) return invalid();
  const firstCellStart = finiteTimestamp(hours[0].start);
  const start = windowStart ?? firstCellStart ?? localHourTimestamp(hours[0], day);
  if (start === undefined) return invalid();

  const validCellStarts = hours.every((hour, index) => {
    if (hour.start == null) return true; // ältere Pi-Payloads ohne Zellbeginn
    return finiteTimestamp(hour.start) === start + index * PRICE_CHART_HOUR_MS;
  });
  if (!validCellStarts) return invalid();

  const points: PriceChartPoint[] = hours.map((hour, index) => ({
    x: start + index * PRICE_CHART_HOUR_MS,
    y:
      typeof hour.value === "number" && Number.isFinite(hour.value)
        ? hour.value
        : null,
  }));
  const lastHourStart = start + (hours.length - 1) * PRICE_CHART_HOUR_MS;
  const latestEnd = lastHourStart + PRICE_CHART_HOUR_MS;
  const rawEnd = timeWindow?.to;
  const windowEnd = finiteTimestamp(rawEnd);
  if (rawEnd != null && windowEnd === undefined) return invalid();
  const end = windowEnd ?? latestEnd;
  // Ein Endpunkt außerhalb der letzten echten Zelle gehört zu einem anderen
  // oder veralteten Fenster. Still auf eine Phantomgrenze zu klemmen, wäre
  // keine echte Fensterendarstellung mehr.
  if (end < lastHourStart || end > latestEnd) return invalid();

  const last = points[points.length - 1];
  const withEnd = last && end > last.x ? [...points, { x: end, y: last.y }] : points;
  return {
    start,
    end,
    points: withEnd,
    reportCount,
    hasReports,
    hasDrawableData: hasReports && withEnd.length > 0,
    hasError: false,
  };
}

/**
 * Volles Stundenlabel für den Chart-Tooltip mit hourLabel-Semantik. Das
 * Datum wird auch am Fensterendtag ergänzt, damit jede Meldung für sich
 * eindeutig bleibt; das Detail-Raster mit hourLabel bleibt unverändert.
 */
export function priceChartTooltipLabel(
  hour: string,
  date?: string | null,
  day?: string | null,
): string {
  const cellDate = date == null ? validIsoDate(day) : validIsoDate(date);
  const label = hourLabel(hour, null, day).replace(
    /^(\d{2}) Uhr/,
    "$1:00 Uhr",
  );
  return cellDate
    ? `${label} · ${cellDate.slice(8, 10)}.${cellDate.slice(5, 7)}.${cellDate.slice(0, 4)}`
    : label;
}

function isoOffsetLabel(value: string | null | undefined): string | null {
  const offset = /(Z|[+-]\d{2}:?\d{2})$/.exec(value?.trim() ?? "")?.[1];
  if (!offset) return null;
  if (offset === "Z") return "UTC";
  const hours = Number(offset.slice(1, 3));
  const minutes = Number(offset.slice(-2));
  return hours <= 23 && minutes <= 59
    ? `UTC${offset[0]}${offset.slice(1, 3)}:${offset.slice(-2)}`
    : null;
}

/** Tooltip-Texte aller Zellen; nur echte Doppelstunden erhalten einen Offset. */
export function priceChartTooltipLabels(
  hours: readonly PriceChartHour[],
  day?: string | null,
): string[] {
  const counts = new Map<string, number>();
  for (const hour of hours) {
    const key = `${hour.date ?? day ?? ""}\u0000${hour.hour}`;
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return hours.map((hour) => {
    const label = priceChartTooltipLabel(hour.hour, hour.date, day);
    const key = `${hour.date ?? day ?? ""}\u0000${hour.hour}`;
    const offset = (counts.get(key) ?? 0) > 1 ? isoOffsetLabel(hour.start) : null;
    return offset ? `${label} · ${offset}` : label;
  });
}

/**
 * Labelvorrat für die sparsamen X-Ticks des rollenden Stundenstreifens.
 * Standardmäßig tragen der Fensterbeginn und der erste planmäßige Tick eines
 * neuen Kalenderdatums ein Datum. So bleibt der Tageswechsel eindeutig, ohne
 * das Datum bei jedem Tick zu wiederholen.
 * `includeDates = false` lässt das Datum weg, `shortHours = true` verkürzt
 * die Achsenzeit zusätzlich zu HHh; der Tooltip behält die volle Angabe.
 */
export function priceChartTickLabels(
  hours: readonly { hour: string; date?: string | null }[],
  day?: string | null,
  interval = 3,
  includeDates = true,
  shortHours = false,
): string[] {
  const step = Number.isFinite(interval)
    ? Math.max(1, Math.floor(interval))
    : 3;
  let previousTickDate: string | null = null;
  let hasPreviousTick = false;

  return hours.map((hour, index) => {
    const scheduled = index % step === 0 || index === hours.length - 1;
    const date = hour.date == null ? validIsoDate(day) : validIsoDate(hour.date);
    const validDate = date;
    const time = priceChartTooltipLabel(hour.hour, date, day)
      .split(" · ")[0]
      .replace(/ Uhr$/, "");
    const tickTime = shortHours ? time.replace(/:00$/, "h") : time;
    // Zwischenzellen behalten einen Zeittext als Labelvorrat. Der Chart-
    // Formatter wählt über den absoluten Scale-Tick, nicht über einen
    // Datenpunktindex; Datum gibt es nur an planmäßigen Ticks.
    if (!scheduled || !includeDates) return tickTime;
    const showDate =
      validDate && (!hasPreviousTick || validDate !== previousTickDate);
    const label = `${tickTime}${showDate ? ` · ${validDate.slice(8, 10)}.${validDate.slice(5, 7)}.` : ""}`;
    previousTickDate = validDate;
    hasPreviousTick = true;
    return label;
  });
}

/**
 * Preisachse aus ausschließlich echten Meldungen. Der kleine Puffer verhindert
 * dass Werte auf der Achse kleben; bei sehr kleinen Spannen bleiben drei
 * Nachkommastellen nötig, sonst reichen zwei für ruhige, eindeutige Ticks.
 */
export function priceChartYBounds(
  values: readonly (number | null | undefined)[],
): { min: number | undefined; max: number | undefined; decimals: 2 | 3 } {
  const finite = values.filter(
    (value): value is number =>
      typeof value === "number" && Number.isFinite(value),
  );
  if (!finite.length) return { min: undefined, max: undefined, decimals: 3 };
  const low = Math.min(...finite);
  const high = Math.max(...finite);
  const span = high - low;
  const padding = Math.max(span * 0.12, 0.004);
  const round = (value: number) => Math.round(value * 1000) / 1000;
  return {
    // Auch ein ungewöhnlicher negativer Messwert darf nicht durch eine
    // auf 0 geklemmte Untergrenze aus dem sichtbaren Wertebereich fallen.
    min: round(low - padding),
    max: round(high + padding),
    decimals: span < 0.03 ? 3 : 2,
  };
}

/**
 * Stundenzelle unter dem Zeiger; außerhalb des Plots gibt es keinen Treffer.
 * Wie bei einer Stepline gilt der linke Wert bis zur nächsten Zellgrenze. Die
 * Zeitstempel können am Fensterende ein verkürztes Intervall haben (laufende
 * Stunde), deshalb wird nicht starr durch 24 geteilt.
 */
export function priceChartPointerIndex(
  clientX: number,
  plotLeft: number,
  plotWidth: number,
  timestamps: readonly number[],
): number {
  if (
    !timestamps.length ||
    plotWidth <= 0 ||
    !Number.isFinite(clientX) ||
    !Number.isFinite(plotLeft) ||
    !Number.isFinite(plotWidth) ||
    timestamps.some(
      (timestamp, index) =>
        !Number.isFinite(timestamp) ||
        (index > 0 && timestamp <= timestamps[index - 1]),
    )
  ) {
    return -1;
  }
  const position = (clientX - plotLeft) / plotWidth;
  if (position < 0 || position > 1) return -1;
  const first = timestamps[0];
  const last = timestamps[timestamps.length - 1];
  if (last < first) return -1;
  if (last === first) return 0;
  const target = first + (last - first) * position;
  for (let index = 1; index < timestamps.length; index += 1) {
    if (target < timestamps[index]) return index - 1;
  }
  return timestamps.length - 1;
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
