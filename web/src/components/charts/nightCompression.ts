/**
 * Compresses the 00:00?06:00 (Europe/Berlin) night window on datetime charts.
 *
 * The night hours carry little price action but consume ~25% of a day-width on a
 * proportional time axis. For display we collapse that window to a short fixed
 * gap so daytime detail keeps the space. The mapping is monotonic and only used
 * for chart x-coordinates (display only ? never for data, backtests, or storage).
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

function berlinWallClockMs(ts: number): { year: number; month: number; day: number; timeOfDayMs: number } {
  const p = BERLIN_PARTS.formatToParts(new Date(ts));
  const get = (type: Intl.DateTimeFormatPartTypes) => Number(p.find((x) => x.type === type)?.value ?? 0);
  const hour = get("hour") % 24; // defensive: some runtimes return 24 for midnight
  const minute = get("minute");
  const second = get("second");
  return {
    year: get("year"),
    month: get("month"),
    day: get("day"),
    timeOfDayMs: ((hour * 60 + minute) * 60 + second) * 1000,
  };
}

/** UTC instant of Berlin local midnight for the given calendar day. */
function berlinMidnightUtc(year: number, month: number, day: number): number {
  let guess = Date.UTC(year, month - 1, day, 0, 0, 0);
  for (let i = 0; i < 3; i++) {
    const p = berlinWallClockMs(guess);
    const tod = p.timeOfDayMs;
    if (tod === 0 && p.year === year && p.month === month && p.day === day) break;
    // If we landed on previous local day (late evening), step forward; else step back.
    const delta = tod > 12 * 3600_000 ? tod - 24 * 3600_000 : tod;
    guess -= delta;
    // Day mismatch (e.g. landed on previous calendar day): adjust by whole days.
    const p2 = berlinWallClockMs(guess);
    if (p2.year !== year || p2.month !== month || p2.day !== day) {
      const dayDelta = Date.UTC(year, month - 1, day) - Date.UTC(p2.year, p2.month - 1, p2.day);
      guess += dayDelta;
    }
  }
  return guess;
}

function parts(ts: number): { dayStartUtc: number; timeOfDayMs: number } {
  const { year, month, day, timeOfDayMs } = berlinWallClockMs(ts);
  return { dayStartUtc: berlinMidnightUtc(year, month, day), timeOfDayMs };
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

/**
 * Inverse of compressNight for axis/tooltip formatting.
 * Returns a timestamp that formats to the correct Berlin wall-clock time.
 */
export function expandNight(displayTs: number): number {
  if (!Number.isFinite(displayTs)) return displayTs;
  const { year, month, day } = berlinWallClockMs(displayTs);
  const dayStartUtc = berlinMidnightUtc(year, month, day);
  const displayTod = Math.max(0, Math.min(displayTs - dayStartUtc, 24 * 3600_000 - 1));
  const realTod =
    displayTod < COMPRESSED_NIGHT_MS
      ? (displayTod / COMPRESSED_NIGHT_MS) * REAL_NIGHT_MS
      : REAL_NIGHT_MS + ((displayTod - COMPRESSED_NIGHT_MS) / POST_NIGHT_DISPLAY_MS) * POST_NIGHT_REAL_MS;
  // Map wall-clock offset back to a UTC instant (DST-safe).
  let real = dayStartUtc + realTod;
  for (let i = 0; i < 2; i++) {
    const actualTod = berlinWallClockMs(real).timeOfDayMs;
    const diff = realTod - actualTod;
    if (Math.abs(diff) < 1000) break;
    // Handle day wrap on DST boundaries.
    const adjusted = diff > 12 * 3600_000 ? diff - 24 * 3600_000 : diff < -12 * 3600_000 ? diff + 24 * 3600_000 : diff;
    real += adjusted;
  }
  return real;
}

/** True when the timestamp falls into the compressed night window (00:00?05:59 Berlin). */
export function isNightHour(ts: number): boolean {
  if (!Number.isFinite(ts)) return false;
  return berlinWallClockMs(ts).timeOfDayMs < REAL_NIGHT_MS;
}

export function berlinHour(ts: number): number {
  return Math.floor(berlinWallClockMs(ts).timeOfDayMs / 3600_000);
}
