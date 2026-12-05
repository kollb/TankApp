import { describe, expect, it } from "vitest";
import type { DayPoint, ForecastPoint } from "../../api/types";
import type { MappedHistoryPoint } from "../../components/charts";
import {
  actualPointsFor,
  berlinNoonsBetween,
  chartWindow,
  clockFlags,
  CLOCK_STAGGER_OFFSET_Y,
  forecastSeries,
  largestGap,
  phaseBandLabel,
  phaseRuns,
  sliceForecastPoints,
  windowForecast,
  FORECAST_HORIZON_HOURS,
} from "./priceHorizon";

const NOW = Date.parse("2026-11-29T09:00:00Z");
const hourMs = 3600_000;

function iso(offsetHours: number): string {
  return new Date(NOW + offsetHours * hourMs).toISOString();
}

function actualSeries(hours: number): DayPoint[] {
  return Array.from({ length: hours }, (_, index) => ({
    timestamp: iso(index - hours + 1),
    price: 1.7 + (index % 7) * 0.005,
    status: "open",
  }));
}

function forecastPoints(hours: number): ForecastPoint[] {
  return Array.from({ length: hours }, (_, index) => ({
    timestamp: iso(index),
    q50: 1.72 + (index % 5) * 0.002,
    q025: 1.68,
    q975: 1.76,
  }));
}

describe("Preisverlauf: 7-Tage-Fenster ohne Leerlücke", () => {
  it("zeigt im 7d-Modus sieben Tage Ist-Daten — nicht nur die letzten 24 Stunden", () => {
    const actual = actualPointsFor("7d", actualSeries(24), actualSeries(168));
    expect(actual).toHaveLength(168);
    const spanHours = (actual.at(-1)!.x - actual[0].x) / hourMs;
    expect(spanHours).toBeGreaterThanOrEqual(167);
  });

  it("begrenzt die Prognose auf 48 h statt sieben Tage Zukunft", () => {
    const sliced = sliceForecastPoints(forecastPoints(168), NOW, 48);
    expect(FORECAST_HORIZON_HOURS["7d"]).toBe(48);
    expect(sliced).toHaveLength(49);
    expect(Date.parse(sliced.at(-1)!.timestamp) - NOW).toBeLessThanOrEqual(48 * hourMs);
    // Kein Punkt der Prognose liegt vor „jetzt“ — der Zeitraum gehört dem Ist-Verlauf.
    expect(sliced.every((point) => Date.parse(point.timestamp) >= NOW - 60_000)).toBe(true);
  });

  it("lässt zwischen der letzten Ist-Messung und dem Prognosestart keine mehrtägige Lücke", () => {
    const actual = actualPointsFor("7d", null, actualSeries(168));
    const forecast = forecastSeries(sliceForecastPoints(forecastPoints(168), NOW, 48));
    const gap = largestGap(actual, forecast);
    // Beide Linien enden/starten bei „jetzt“: keine Übergangslücke.
    expect(gap.transitionHours).toBeLessThanOrEqual(1);
    expect(gap.largestGapHours).toBeLessThanOrEqual(1);
    const window = chartWindow(actual, forecast);
    expect(window).not.toBeNull();
    const spanDays = (window!.max - window!.min) / (24 * hourMs);
    // Sieben Tage zurück plus zwei Tage Prognose — nicht 14 Tage Achse.
    expect(spanDays).toBeGreaterThanOrEqual(7);
    expect(spanDays).toBeLessThanOrEqual(9.5);
  });

  it("benennt eine echte Bestandslücke, statt sie zu glätten", () => {
    // 72 h Bestand (vor 168 h bis vor 96 h) und die letzten 24 h — dazwischen
    // 72 h ohne Messung (Collector-Pause). `actualPointsFor` filtert auf das
    // 168-h-Fenster und lässt das Loch sichtbar.
    const older = Array.from({ length: 72 }, (_, index) => ({
      timestamp: iso(index - 168),
      price: 1.71 + (index % 5) * 0.004,
      status: "open",
    }));
    const recent = Array.from({ length: 24 }, (_, index) => ({
      timestamp: iso(index - 23),
      price: 1.72 + (index % 3) * 0.004,
      status: "open",
    }));
    const actual = actualPointsFor("7d", null, [...older, ...recent]);
    const forecast = forecastSeries(sliceForecastPoints(forecastPoints(168), NOW, 48));
    const gap = largestGap(actual, forecast);
    expect(gap.largestGapHours).toBeGreaterThan(60);
    expect(gap.between).toBe("ist");
    expect(gap.transitionHours).toBeLessThanOrEqual(1);
  });

  it("streckt im 3d-Modus nicht die 24-h-Tageskurve und meldet fehlende Serie ehrlich", () => {
    expect(actualPointsFor("3d", actualSeries(24), null)).toHaveLength(0);
    expect(actualPointsFor("3d", actualSeries(24), actualSeries(72))).toHaveLength(72);
    expect(actualPointsFor("today", actualSeries(24), actualSeries(72))).toHaveLength(24);
  });

  it("fällt ohne Prognosekurve auf die Entscheidungsfenster zurück — ohne Zukunfts-Leerlauf", () => {
    const windows = [12, 36, 60].map((offset) => ({
      start: iso(offset),
      end: iso(offset + 2),
      expected_price: 1.7 - offset / 1000,
      expected_saving_eur: null,
    }));
    const points = windowForecast(windows, NOW, 48);
    expect(points.map((point) => point.x).sort((a, b) => a - b)).toEqual(points.map((point) => point.x));
    expect(points).toHaveLength(2);
    expect(points.every((point) => point.x <= NOW + 48 * hourMs)).toBe(true);
  });
});

describe("Preisverlauf: Mittagsmarken", () => {
  it("findet 12:00 Europe/Berlin für jeden sichtbaren Tag — auch über die Zeitumstellung", () => {
    // Fenster 29.11.2026 08:00 bis 05.12.2026 12:00 UTC (Winterzeit, UTC+1).
    const from = Date.parse("2026-11-29T08:00:00Z");
    const to = Date.parse("2026-12-05T12:00:00Z");
    const noons = berlinNoonsBetween(from, to);
    expect(noons).toHaveLength(7);
    // Nur Marken im Fenster: 05.12. 11:00 UTC liegt hinter einem Ende um 10:00 UTC.
    expect(
      berlinNoonsBetween(from, Date.parse("2026-12-05T10:00:00Z")),
    ).toHaveLength(6);
    for (const noon of noons) {
      expect(new Date(noon).toISOString().slice(11, 16)).toBe("11:00");
    }
    // Sommerzeit-Fenster: 12:00 Berlin = 10:00 UTC.
    const summer = berlinNoonsBetween(
      Date.parse("2026-07-01T00:00:00Z"),
      Date.parse("2026-07-02T23:59:00Z"),
    );
    expect(summer.map((noon) => new Date(noon).toISOString().slice(11, 16))).toEqual([
      "10:00",
      "10:00",
    ]);
    // Eine leere/ungültige Spanne liefert keine Marke (keine erfundene Zeit).
    expect(berlinNoonsBetween(Number.NaN, to)).toEqual([]);
    expect(berlinNoonsBetween(to, from)).toEqual([]);
  });
});

describe("95-%-Band", () => {
  it("führt gültige Quantile vor dem Downsampling fort, ohne fehlende Anfangswerte zu erfinden", () => {
    const points = [
      { timestamp: iso(0), q50: 1.7, q025: 1.6, q975: 1.8 },
      { timestamp: iso(1), q50: 1.7, q025: 1.61, q975: 1.79 },
      { timestamp: iso(2), q50: 1.7, q025: null, q975: null },
      { timestamp: iso(3), q50: 1.7, q025: null, q975: null },
    ];
    const series = forecastSeries(points, 2);
    expect(series.band.map((p) => p.x)).toEqual(series.median.map((p) => p.x));
    expect(series.band.map((p) => p.y)).toEqual([[1.6, 1.8], [1.61, 1.79], [1.61, 1.79]]);
    expect(forecastSeries([{ timestamp: iso(0), q50: 1.7 }]).band).toEqual([]);
  });
});

describe("Phasen des Ist-Verlaufs: Plateau vs. Datenlücke (AP2)", () => {
  const pt = (offsetHours: number, y: number | null): MappedHistoryPoint => ({
    x: NOW + offsetHours * hourMs,
    y,
    timestamp: new Date(NOW + offsetHours * hourMs).toISOString(),
  });

  it("benennt lange unveränderte Preise als Plateau, nicht als Nachtruhe", () => {
    const points = Array.from({ length: 5 }, (_, index) => pt(index, 1.702));
    const runs = phaseRuns(points);
    expect(runs).toEqual([{ kind: "plateau", start: points[0].x, end: points[4].x, hours: 4 }]);
  });

  it("benennt fehlende Preise über der Schwelle als Datenlücke", () => {
    const points = Array.from({ length: 9 }, (_, index) => pt(index / 2, null));
    const runs = phaseRuns(points);
    expect(runs).toHaveLength(1);
    expect(runs[0].kind).toBe("gap");
    expect(runs[0].hours).toBe(4);
  });

  it("sieht auch stille Strecken ohne Messpunkte als Datenlücke — trotz gleicher Preise", () => {
    const points = [pt(0, 1.7), pt(1, 1.7), pt(9, 1.7), pt(10, 1.7)];
    const runs = phaseRuns(points);
    expect(runs).toEqual([
      { kind: "gap", start: pt(1, 1.7).x, end: pt(9, 1.7).x, hours: 8 },
    ]);
  });

  it("trennt Lücke und Plateau im selben Verlauf und lässt kurze Stille weg", () => {
    const points = [
      pt(0, null),
      pt(1, null),
      pt(2, null),
      pt(3, null),
      pt(4, 1.69),
      pt(5, 1.69),
      pt(6, 1.69),
      pt(7, 1.69),
      pt(7.5, 1.71),
    ];
    const runs = phaseRuns(points);
    expect(runs.map((run) => run.kind)).toEqual(["gap", "plateau"]);
    // Die kurze Schlussphase (0,5 h) bleibt unbeschriftet.
    expect(runs[1]).toMatchObject({ start: pt(4, 1.69).x, end: pt(7, 1.69).x });
  });
});

describe("Zeitmarken: Modellstand und Jetzt", () => {
  const window = { min: NOW - 6 * hourMs, max: NOW + 6 * hourMs };

  it("fasst identische und <10-Minuten-Abstände zu einer Fahne zusammen", () => {
    const same = clockFlags({ originMs: NOW, nowMs: NOW, window });
    expect(same).toHaveLength(1);
    expect(same[0].role).toBe("combined");
    expect(same[0].text.startsWith("Modellstand & Jetzt ·")).toBe(true);

    const near = clockFlags({ originMs: NOW - 9 * 60_000, nowMs: NOW, window });
    expect(near).toHaveLength(1);
    expect(near[0].role).toBe("combined");
  });

  it("versetzt die Labels vertikal zwischen 10 und 90 Minuten", () => {
    const flags = clockFlags({ originMs: NOW - 30 * 60_000, nowMs: NOW, window });
    expect(flags.map((flag) => flag.role)).toEqual(["origin", "now"]);
    expect(flags[0].offsetY).toBe(0);
    expect(flags[1].offsetY).toBe(CLOCK_STAGGER_OFFSET_Y);
  });

  it("lässt weit auseinanderliegende Marken unversetzt und schiebt Randmarken in den Plot", () => {
    const flags = clockFlags({ originMs: NOW - 2 * hourMs, nowMs: NOW, window });
    expect(flags.every((flag) => flag.offsetY === 0)).toBe(true);

    const leftWindow = { min: NOW, max: NOW + 6 * hourMs };
    const atLeft = clockFlags({ originMs: NOW, nowMs: NOW + 2 * hourMs, window: leftWindow });
    const origin = atLeft.find((flag) => flag.role === "origin");
    expect(origin?.textAnchor).toBe("start");
    expect(origin?.offsetX ?? 0).toBeGreaterThan(0);
  });

  it("schreibt Datenlücken ohne Text und platziert Preis unverändert außerhalb der Y-Ticks", () => {
    const runWindow = { min: NOW, max: NOW + 10 * hourMs };
    expect(phaseBandLabel({ kind: "gap", start: NOW, end: NOW + 4 * hourMs, hours: 4 }, runWindow)).toBeNull();
    const atLeft = phaseBandLabel(
      { kind: "plateau", start: NOW, end: NOW + 4 * hourMs, hours: 4 },
      runWindow,
    );
    expect(atLeft).toMatchObject({ text: "Preis unverändert", textAnchor: "start" });
    const inside = phaseBandLabel(
      { kind: "plateau", start: NOW + hourMs, end: NOW + 5 * hourMs, hours: 4 },
      runWindow,
    );
    expect(inside).toMatchObject({ text: "Preis unverändert", textAnchor: "end", offsetX: -8 });
  });
});
