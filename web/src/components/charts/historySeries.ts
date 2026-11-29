export interface RawHistoryPoint {
  timestamp?: string | null;
  ts?: string | number | null;
  time?: string | number | null;
  stamp?: string | number | null;
  price?: number | null;
  min?: number | null;
  median?: number | null;
  value?: number | null;
  status?: string;
  [key: string]: unknown;
}

export interface MappedHistoryPoint {
  x: number;
  y: number | null;
  timestamp: string;
}

export interface HistoryStats {
  min: number | null;
  minPt: { x: number; y: number; timestamp: string } | null;
  median: number | null;
  current: number | null;
  validCount: number;
}

function finiteOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * Map raw backend history/series points to ApexCharts `{ x, y }` points.
 * - Preserves each timestamp's actual `price` (or `min` / `median` if present).
 * - Keeps `y: null` when no measurement is available so ApexCharts renders a gap
 *   instead of copying a constant fallback price into the past.
 * - Optionally filters to the last `hours` relative to the latest timestamp.
 */
export function mapHistoryPoints(
  rawPoints: RawHistoryPoint[] | undefined | null,
  hours?: number,
): MappedHistoryPoint[] {
  if (!rawPoints?.length) return [];

  const parsed: MappedHistoryPoint[] = [];
  for (const pt of rawPoints) {
    const rawTimestamp = pt.timestamp ?? pt.ts ?? pt.time ?? pt.stamp;
    const epochMs = typeof rawTimestamp === "number"
      ? (Math.abs(rawTimestamp) < 1_000_000_000_000 ? rawTimestamp * 1000 : rawTimestamp)
      : null;
    const timestamp = epochMs != null && Number.isFinite(epochMs) && Math.abs(epochMs) <= 8.64e15
      ? new Date(epochMs).toISOString()
      : typeof rawTimestamp === "string" ? rawTimestamp : "";
    const x = Date.parse(timestamp);
    if (!Number.isFinite(x)) continue;
    const y =
      finiteOrNull(pt.price) ??
      finiteOrNull(pt.min) ??
      finiteOrNull(pt.median) ??
      finiteOrNull(pt.value);
    parsed.push({ x, y, timestamp });
  }

  parsed.sort((a, b) => a.x - b.x);

  if (hours != null && hours > 0 && parsed.length > 0) {
    const latestX = parsed[parsed.length - 1].x;
    const minTs = latestX - hours * 3600_000;
    return parsed.filter((pt) => pt.x >= minTs);
  }

  return parsed;
}

export function computeHistoryStats(points: MappedHistoryPoint[]): HistoryStats {
  const valid = points.filter(
    (pt): pt is { x: number; y: number; timestamp: string } =>
      pt.y != null && Number.isFinite(pt.y),
  );
  if (!valid.length) {
    return {
      min: null,
      minPt: null,
      median: null,
      current: null,
      validCount: 0,
    };
  }
  let minPt = valid[0];
  for (const pt of valid) {
    if (pt.y < minPt.y) minPt = pt;
  }
  const sorted = valid.map((p) => p.y).sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  const median =
    sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
  const current = valid[valid.length - 1].y;
  return {
    min: minPt.y,
    minPt,
    median,
    current,
    validCount: valid.length,
  };
}

/**
 * Compute dynamic Y-axis bounds with +/- 0.015 €/L padding around the true
 * min/max of the visible series.
 */
export function computeDynamicYBounds(
  values: Array<number | null | undefined>,
  padding = 0.015,
): { min: number | undefined; max: number | undefined } {
  const finite = values.filter(
    (v): v is number => typeof v === "number" && Number.isFinite(v),
  );
  if (!finite.length) return { min: undefined, max: undefined };
  const rawMin = Math.min(...finite);
  const rawMax = Math.max(...finite);
  return {
    min: Math.floor((rawMin - padding) * 1000) / 1000,
    max: Math.ceil((rawMax + padding) * 1000) / 1000,
  };
}
