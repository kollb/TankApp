/**
 * Horizont-Aufbereitung des Preisverlaufs auf der Übersicht.
 *
 * Befund (Klick auf „7 Tage“): Die X-Achse zeigte `29.11` bis `05.12` —
 * links die ~108 Messpunkte der letzten 24 Stunden, rechts sechs Tage
 * Leerraum bis zur Prognose. Ursache war kein fehlender Abruf, sondern eine
 * **Darstellungsregel**: Ist-Punkte kamen aus `overview.day` (24 h), die
 * Prognose aus `points_7d` (168 h) — und die Achse spannte beides zusammen.
 *
 * Zwei Regeln folgen daraus, hier als reine Funktionen testbar:
 *
 * 1. **Ein Horizont, zwei Teile.** Ist und Prognose decken dasselbe Fenster
 *    ab: `days` Tage zurück bis `forecastHours` Stunden voraus (48 h ab
 *    „jetzt“). Die Prognose wird deshalb nie über den Horizont hinaus
 *    gezeichnet — ein 7-Tage-Fenster zeigt 7 Tage zurück und 2 Tage voraus,
 *    nicht 7 Tage Zukunft.
 * 2. **Kein Leerraum.** Fehlt der historische Teil (Request gescheitert),
 *    wird er benannt (`Störung`), nicht als leere Fläche gezeichnet; fehlt
 *    der Prognoseteil, bleibt die Ist-Linie ohne angedeutete Zukunft.
 */

import type { DayPoint, DecisionWindow, ForecastPoint } from "../../api/types";
import { mapHistoryPoints, type MappedHistoryPoint } from "../../components/charts";
import { clockLabel } from "../../utils/format";

export type Horizon = "today" | "3d" | "7d";

/** Wie weit die Prognose in jedem Modus höchstens reicht. */
export const FORECAST_HORIZON_HOURS: Record<Horizon, number> = {
  today: 24,
  "3d": 48,
  "7d": 48,
};

/** Wie weit der Ist-Verlauf in jedem Modus zurückreicht (Stunden). */
export const HISTORY_HORIZON_HOURS: Record<Horizon, number> = {
  today: 24,
  "3d": 72,
  "7d": 168,
};

export const HORIZON_EMPTY_HINT: Record<Horizon, string> = {
  today: "Noch kein Tagesverlauf vorhanden.",
  "3d": "Für die letzten 3 Tage liegen noch keine Messwerte vor.",
  "7d": "Für die letzten 7 Tage liegen noch keine Messwerte vor.",
};

export interface HorizonForecast {
  median: Array<{ x: number; y: number }>;
  band: Array<{ x: number; y: [number, number] }>;
}

function finite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/**
 * Prognose auf den Horizont begrenzen, beginnend bei `now`.
 *
 * Punkte vor `now` (Bestandsteil einer älteren Kurve) werden verworfen — die
 * Ist-Linie zeigt diesen Zeitraum. Punkte hinter `hours` fallen weg, damit
 * keine mehrtägige Lücke zwischen Ist-Linie und Prognose entsteht.
 */
export function sliceForecastPoints(
  points: ForecastPoint[] | undefined | null,
  now: number,
  hours: number,
): ForecastPoint[] {
  if (!points?.length) return [];
  const cutoff = now + hours * 3600_000;
  return points.filter((point) => {
    const stamp = Date.parse(point.timestamp);
    return Number.isFinite(stamp) && stamp >= now - 60_000 && stamp <= cutoff;
  });
}

/** Prognose-Median und 95-%-Band aus einer Punktekurve (mit Downsampling). */
export function forecastSeries(
  points: ForecastPoint[] | undefined | null,
  maxPoints = 120,
): HorizonForecast {
  const source = [...(points ?? [])].sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));
  const step = source.length > maxPoints ? Math.ceil(source.length / maxPoints) : 1;
  const median: Array<{ x: number; y: number }> = [];
  const band: Array<{ x: number; y: [number, number] }> = [];
  // Quantile vor dem Downsampling fortschreiben: auch ein nicht ausgewählter
  // Zwischenpunkt kann den zuletzt bekannten gültigen Wert aktualisieren.
  let lastBand: [number, number] | null = null;
  source.forEach((point, index) => {
    const x = Date.parse(point.timestamp);
    if (!Number.isFinite(x)) return;
    const q025 = finite(point.q025);
    const q975 = finite(point.q975);
    if (q025 != null && q975 != null && q025 <= q975) lastBand = [q025, q975];
    if (index % step !== 0 && index !== source.length - 1) return;
    const q50 = finite(point.q50);
    if (q50 != null) median.push({ x, y: q50 });
    if (lastBand) band.push({ x, y: lastBand });
  });
  return { median, band };
}

/** Ersatz-Prognose aus den Entscheidungsfenstern, wenn keine Kurve vorliegt. */
export function windowForecast(
  windows: DecisionWindow[] | undefined,
  now: number,
  hours = FORECAST_HORIZON_HOURS.today,
): Array<{ x: number; y: number }> {
  if (!windows?.length) return [];
  const cutoff = now + hours * 3600_000;
  const points: Array<{ x: number; y: number }> = [];
  for (const window of windows) {
    const x = Date.parse(window.start);
    const y = finite(window.expected_price);
    if (!Number.isFinite(x) || y == null) continue;
    if (x > cutoff) continue;
    points.push({ x, y });
  }
  points.sort((a, b) => a.x - b.x);
  return points;
}

/**
 * Ist-Punkte des gewählten Horizonts.
 *
 * `today` kommt aus `/overview` (`day`, 24 h). Für `3d`/`7d` liefert
 * `/series` die echten Stundenwerte; fehlt die Antwort (Fehler, Ladephase),
 * wird **nichts** aus dem 24-h-Bestand gestreckt — die Oberfläche sagt
 * stattdessen, dass der historische Teil fehlt.
 */
export function actualPointsFor(
  horizon: Horizon,
  day: DayPoint[] | undefined | null,
  series: DayPoint[] | undefined | null,
): MappedHistoryPoint[] {
  if (horizon === "today") return mapHistoryPoints(day);
  return mapHistoryPoints(series, {
    hours: HISTORY_HORIZON_HOURS[horizon],
    gapLimitHours: 16,
    stepLineConnect: true,
  });
}

/**
 * X-Bereich, der gezeichnet wird: Ist-Bestand und Prognose zusammen, ohne
 * eingebaute Leerjahre. Gibt `null` zurück, wenn beide Teile leer sind.
 */
/**
 * Phasen des Ist-Verlaufs: Preisplateaus vs. echte Datenlücken.
 *
 * Tankstellenpreise ändern sich diskret; ein lange unveränderter Preis ist
 * eine Aussage (Plateau), lange ohne Meldung eine Datenlücke. Beides war
 * vorher pauschal als „Nachtruhe / keine Änderung“ beschriftet. Regeln:
 *
 * 1. Mehr als `reportGapHours` ohne Messpunkt zwischen zwei Punkten ist eine
 *    **Datenlücke** (`gap`) — unabhängig vom Preis davor und danach.
 * 2. Lücken aus ausgebliebenen Preisen (Punkte mit `y = null`, z. B.
 *    geschlossene Station) zählen ebenfalls als `gap`.
 * 3. Zusammenhängende Punkte mit unverändertem Preis sind ein
 *    **Preisplateau** (`plateau`).
 *
 * Nur Phasen ab `minRunHours` erscheinen; kürzere Stille ist Rauschen.
 */
export interface PhaseRun {
  kind: "plateau" | "gap";
  start: number;
  end: number;
  hours: number;
}

export interface PhaseRunOptions {
  /** Mindestdauer (Stunden), ab der eine Phase benannt wird. */
  minRunHours?: number;
  /** Ab dieser Zeit ohne Messpunkt gilt es als Datenlücke (Stunden). */
  reportGapHours?: number;
}

function samePhase(a: MappedHistoryPoint, b: MappedHistoryPoint): boolean {
  return (
    (a.y == null && b.y == null) ||
    (a.y != null && b.y != null && Math.abs(a.y - b.y) < 0.0001)
  );
}

export function phaseRuns(
  points: MappedHistoryPoint[],
  options: PhaseRunOptions = {},
): PhaseRun[] {
  const minRunHours = options.minRunHours ?? 3;
  const reportGapHours = options.reportGapHours ?? 3;
  const runs: PhaseRun[] = [];
  const push = (kind: PhaseRun["kind"], start: number, end: number) => {
    const hours = (end - start) / 3600_000;
    if (Number.isFinite(hours) && hours >= minRunHours) {
      runs.push({ kind, start, end, hours: Math.round(hours * 10) / 10 });
    }
  };
  if (points.length < 2) return runs;

  let runStart = points[0];
  for (let index = 1; index < points.length; index += 1) {
    const prev = points[index - 1];
    const curr = points[index];
    const distanceH = (curr.x - prev.x) / 3600_000;
    if (distanceH > reportGapHours) {
      // Lauf bis zur letzten Meldung beenden, dann die stille Strecke melden.
      push(prev.y == null ? "gap" : "plateau", runStart.x, prev.x);
      push("gap", prev.x, curr.x);
      runStart = curr;
      continue;
    }
    if (!samePhase(prev, curr)) {
      push(prev.y == null ? "gap" : "plateau", runStart.x, prev.x);
      runStart = curr;
    }
  }
  const last = points[points.length - 1];
  push(last.y == null ? "gap" : "plateau", runStart.x, last.x);
  return runs;
}

export function chartWindow(
  actual: MappedHistoryPoint[],
  forecast: HorizonForecast,
): { min: number; max: number } | null {
  const stamps: number[] = [];
  for (const point of actual) stamps.push(point.x);
  for (const point of forecast.median) stamps.push(point.x);
  for (const point of forecast.band) stamps.push(point.x);
  if (!stamps.length) return null;
  return { min: Math.min(...stamps), max: Math.max(...stamps) };
}

export interface GapReport {
  /** Größte Lücke zwischen zwei Punkten desselben Abschnitts (Stunden). */
  largestGapHours: number;
  /** Abschnitt der größten Lücke (`ist` / `prognose`) oder `null`. */
  between: "ist" | "prognose" | null;
  /** Lücke zwischen letzter Ist-Messung und Prognosestart (Stunden). */
  transitionHours: number;
}

function segmentGap(
  points: Array<{ x: number }>,
  segment: "ist" | "prognose",
): { hours: number; segment: "ist" | "prognose" } | null {
  let largest = 0;
  for (let index = 1; index < points.length; index += 1) {
    const hours = Math.abs(points[index].x - points[index - 1].x) / 3600_000;
    if (Number.isFinite(hours) && hours > largest) largest = hours;
  }
  return largest > 0 ? { hours: largest, segment } : null;
}

/**
 * Ehrlichkeits-Check: Wo klafft im gezeichneten Fenster eine Lücke?
 *
 * - `largestGapHours` misst Lücken **innerhalb** einer Linie (Bestandslücke:
 *   Station geschlossen, Collector-Pause) — sie gehört benannt, nicht geglättet.
 * - `transitionHours` misst die Strecke zwischen letzter Ist-Messung und
 *   Prognosestart. Genau dieser Wert war der Befund: mehrere Tage Leerraum
 *   zwischen 24-h-Ist-Linie und 7-Tage-Prognose.
 */
export function largestGap(
  actual: MappedHistoryPoint[],
  forecast: HorizonForecast,
): GapReport {
  const candidates = [
    segmentGap(actual, "ist"),
    segmentGap(forecast.median, "prognose"),
  ].filter((item): item is { hours: number; segment: "ist" | "prognose" } => item !== null);
  candidates.sort((a, b) => b.hours - a.hours);
  const lastActual = actual.length ? actual[actual.length - 1].x : null;
  const firstForecast = forecast.median.length ? forecast.median[0].x : null;
  const transitionHours =
    lastActual != null && firstForecast != null
      ? Math.max(0, Math.round(((firstForecast - lastActual) / 3600_000) * 10) / 10)
      : 0;
  return {
    largestGapHours: candidates.length
      ? Math.round(candidates[0].hours * 10) / 10
      : 0,
    between: candidates.length ? candidates[0].segment : null,
    transitionHours,
  };
}

/**
 * Mittagsmarken (12:00 Europe/Berlin) aller Tage im sichtbaren Fenster.
 *
 * Der 12-Uhr-Boden der Preisregel ist der Orientierungspunkt des Verlaufs.
 * Vorher zeichnete der Chart nur „heute 12:00“ — im 7-Tage-Fenster lag die
 * Marke damit am rechten Rand oder ganz außerhalb. Hier entstehen die
 * Zeitstempel aus dem Berliner Kalender (DST-sicher), nicht aus der
 * Browser-Zeitzone.
 */
export function berlinNoonsBetween(minMs: number, maxMs: number): number[] {
  if (!Number.isFinite(minMs) || !Number.isFinite(maxMs) || maxMs < minMs) return [];
  const dayFormat = new Intl.DateTimeFormat("de-DE", {
    timeZone: "Europe/Berlin",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
  // Nur die Stunde, numerisch: `format()` liefert „13 Uhr“, `formatToParts`
  // liefert „13“ — sonst bliebe die Zeitumstellung unkorrigiert.
  const hourFormat = new Intl.DateTimeFormat("de-DE", {
    timeZone: "Europe/Berlin",
    hour: "numeric",
    hour12: false,
  });
  const berlinHour = (stamp: number): number => {
    const part = hourFormat
      .formatToParts(new Date(stamp))
      .find((item) => item.type === "hour");
    return Number(part?.value);
  };
  const noonOf = (year: number, month: number, day: number): number => {
    // Zwei Durchläufe: Der erste schätzt 12:00 UTC, der zweite korrigiert die
    // Abweichung des Berliner Stundenwerts (Sommer-/Winterzeit).
    let stamp = Date.UTC(year, month - 1, day, 12, 0, 0, 0);
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const hour = berlinHour(stamp);
      const delta = (Number.isFinite(hour) ? hour : 12) - 12;
      stamp -= delta * 3600_000;
    }
    return stamp;
  };
  const noons: number[] = [];
  // Tagesraster im Berliner Kalender: `Date.UTC`-Tage sind hier nur Schlüssel
  // (Mitternacht UTC), die Anzeige filtert über den echten Mittag.
  const cursor = new Date(minMs - 24 * 3600_000);
  const last = maxMs + 24 * 3600_000;
  const seen = new Set<string>();
  while (cursor.getTime() <= last) {
    const parts = dayFormat.formatToParts(cursor);
    const pick = (type: string) => parts.find((part) => part.type === type)?.value ?? "";
    const year = Number(pick("year"));
    const month = Number(pick("month"));
    const day = Number(pick("day"));
    const key = `${year}-${month}-${day}`;
    if (Number.isFinite(year) && Number.isFinite(month) && Number.isFinite(day) && !seen.has(key)) {
      seen.add(key);
      const noon = noonOf(year, month, day);
      if (noon >= minMs && noon <= maxMs) noons.push(noon);
    }
    cursor.setTime(cursor.getTime() + 24 * 3600_000);
  }
  return noons;
}

/** Unter 10 Minuten (oder identisch) werden Modellstand und Jetzt eine Fahne. */
export const CLOCK_MERGE_MS = 10 * 60_000;
/** Zwischen 10 und 90 Minuten versetzen sich die Labels vertikal. */
export const CLOCK_STAGGER_MS = 90 * 60_000;
export const CLOCK_STAGGER_OFFSET_Y = 24;
/** Näher als 20 Minuten am linken Fensterrand: Label in den Plot schieben. */
export const CLOCK_LEFT_EDGE_MS = 20 * 60_000;

export type ClockFlagRole = "combined" | "origin" | "now";

export interface ClockFlag {
  x: number;
  text: string;
  role: ClockFlagRole;
  offsetY: number;
  offsetX: number;
  textAnchor: "start" | "middle" | "end";
}

function clockVisible(x: number, window: { min: number; max: number } | null): boolean {
  return Number.isFinite(x) && (window == null || (x >= window.min && x <= window.max));
}

function leftAware(
  x: number,
  window: { min: number; max: number } | null,
): Pick<ClockFlag, "offsetX" | "textAnchor"> {
  const nearLeft =
    window != null && Number.isFinite(window.min) && x - window.min < CLOCK_LEFT_EDGE_MS;
  // Am linken Rand start-verankern, sonst läuft der Text in die Y-Ticks.
  return nearLeft ? { offsetX: 8, textAnchor: "start" } : { offsetX: 0, textAnchor: "middle" };
}

/**
 * Vertikale Zeitmarken: Modellstand und Jetzt nicht übereinander stapeln.
 *
 * - Abstand < 10 min (oder identisch) → eine Fahne `Modellstand & Jetzt · HH:mm`
 * - 10–90 min → Modellstand oben, Jetzt tiefer
 * - näher am linken Chart-Rand → Label in den Plot (nicht über die Y-Ticks)
 */
export function clockFlags(args: {
  originMs: number;
  nowMs: number;
  window: { min: number; max: number } | null;
}): ClockFlag[] {
  const { originMs, nowMs, window } = args;
  const originOk = Number.isFinite(originMs);
  const nowOk = Number.isFinite(nowMs);
  if (!originOk && !nowOk) return [];

  const stamp = (ms: number) => clockLabel(new Date(ms).toISOString());
  const flags: ClockFlag[] = [];
  const push = (x: number, text: string, role: ClockFlagRole, offsetY: number) => {
    if (!clockVisible(x, window)) return;
    flags.push({ x, text, role, offsetY, ...leftAware(x, window) });
  };

  if (originOk && nowOk && Math.abs(nowMs - originMs) < CLOCK_MERGE_MS) {
    push(nowMs, `Modellstand & Jetzt · ${stamp(nowMs)}`, "combined", 0);
    return flags;
  }

  const originVisible = originOk && clockVisible(originMs, window);
  const nowVisible = nowOk && clockVisible(nowMs, window);
  const stagger =
    originVisible &&
    nowVisible &&
    Math.abs(nowMs - originMs) <= CLOCK_STAGGER_MS;
  if (originOk) {
    push(originMs, `Modellstand · ${stamp(originMs)}`, "origin", 0);
  }
  if (nowOk) {
    push(nowMs, `Jetzt · ${stamp(nowMs)}`, "now", stagger ? CLOCK_STAGGER_OFFSET_Y : 0);
  }
  return flags;
}

export interface PhaseBandLabel {
  text: string;
  textAnchor: "start" | "middle" | "end";
  offsetX: number;
  offsetY: number;
}

/**
 * Datenlücken bekommen keinen schwebenden Text (Fläche + Hinweis unter dem
 * Chart reichen). Preisplateaus heißen „Preis unverändert“, rechtsbündig an
 * der linken Kante der Phase — am Chart-Rand in den Plot geschoben, damit
 * die Y-Achsen-Ticks frei bleiben.
 */
export function phaseBandLabel(
  run: PhaseRun,
  window: { min: number; max: number } | null,
): PhaseBandLabel | null {
  if (run.kind === "gap") return null;
  const atLeft =
    window != null && Number.isFinite(window.min) && run.start - window.min < CLOCK_LEFT_EDGE_MS;
  if (atLeft) {
    return { text: "Preis unverändert", textAnchor: "start", offsetX: 10, offsetY: 28 };
  }
  return { text: "Preis unverändert", textAnchor: "end", offsetX: -8, offsetY: 28 };
}
