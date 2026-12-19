/**
 * Compresses the 00:00–06:00 (Europe/Berlin) night window on datetime charts.
 *
 * The night hours carry little price action but consume ~25% of a day-width on a
 * proportional time axis. For display we collapse that window to a short fixed
 * gap so daytime detail keeps the space. The mapping is monotonic and only used
 * for chart x-coordinates (display only — never for data, backtests, or storage).
 */

export const NIGHT_END_HOUR = 6;
const COMPRESSED_NIGHT_MS = 30 * 60_000; // 6 real hours -> 30 display minutes
const REAL_NIGHT_MS = NIGHT_END_HOUR * 3600_000;
const POST_NIGHT_REAL_MS = 24 * 3600_000 - REAL_NIGHT_MS;
const POST_NIGHT_DISPLAY_MS = 24 * 3600_000 - COMPRESSED_NIGHT_MS;

const BERLIN_PARTS = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Berlin",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});

function parts(ts: number): { dayStartUtc: number; timeOfDayMs: number } {
  const p = BERLIN_PARTS.formatToParts(new Date(ts));
  const get = (type: Intl.DateTimeFormatPartTypes) => Number(p.find((x) => x.type === type)?.value ?? 0);
  const year = get("year");
  const month = get("month");
  const day = get("day");
  const hour = get("hour");
  const minute = get("minute");
  const second = get("second");
  // Approximate UTC midnight of this Berlin calendar day by reconstructing local
  // time and correcting with the observed offset (handles DST).
  const localAsUtc = Date.UTC(year, month - 1, day, hour, minute, second);
  const offsetMs = localAsUtc - ts;
  const dayStartUtc = Date.UTC(year, month - 1, day, 0, 0, 0) + offsetMs;
  const timeOfDayMs = ts - dayStartUtc;
  return { dayStartUtc, timeOfDayMs: Math.max(0, Math.min(timeOfDayMs, 24 * 3600_000 - 1)) };
}

/** Map a real timestamp to a display timestamp with the night window compressed. */
export function compressNight(ts: number): number {
  if (!Number.isFinite(ts)) return ts;
  const { dayStartUtc, timeOfDayMs } = parts(ts);
  if (timeOfDayMs < REAL_NIGHT_MS) {
    return dayStartUtc + (timeOfDayMs / REAL_NIGHT_MS) * COMPRESSED_NIGHT_MS;
  }
  return dayStartUtc + COMPRESSED_NIGHT_MS + ((timeOfDayMs - REAL_NIGHT_MS) / POST_NIGHT_REAL_MS) * POST_NIGHT_DISPLAY_MS;
}

/** Inverse of compressNight for axis/tooltip formatting. */
export function expandNight(displayTs: number): number {
  if (!Number.isFinite(displayTs)) return displayTs;
  const { dayStartUtc, timeOfDayMs } = parts(displayTs);
  // timeOfDayMs here is in display space because we built display timestamps
  // around the same day start; clamp to the display-day range.
  const displayTod = Math.max(0, Math.min(timeOfDayMs, 24 * 3600_000 - 1));
  if (displayTod < COMPRESSED_NIGHT_MS) {
    return dayStartUtc + (displayTod / COMPRESSED_NIGHT_MS) * REAL_NIGHT_MS;
  }
  return dayStartUtc + REAL_NIGHT_MS + ((displayTod - COMPRESSED_NIGHT_MS) / POST_NIGHT_DISPLAY_MS) * POST_NIGHT_REAL_MS;
}

/** True when the timestamp falls into the compressed night window (00:00–05:59 Berlin). */
export function isNightHour(ts: number): boolean {
  if (!Number.isFinite(ts)) return false;
  const { timeOfDayMs } = parts(ts);
  return timeOfDayMs < REAL_NIGHT_MS;
}

export function berlinHour(ts: number): number {
  const { timeOfDayMs } = parts(ts);
  return Math.floor(timeOfDayMs / 3600_000);
}
