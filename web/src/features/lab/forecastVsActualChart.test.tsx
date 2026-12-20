// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import type { ApexOptions } from "apexcharts";
import type { ForecastResponse, ModelHistoryPointsResponse } from "../../api/types";
import { M3_CHART_COLORS } from "../../components/charts";
import { compressNight } from "../../components/charts/nightCompression";
import { ForecastVsActualChart } from "./ForecastVsActualChart";

const capture = vi.hoisted(() => ({ props: null as null | { series: ApexOptions["series"]; options: ApexOptions } }));
vi.mock("../../components/charts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../components/charts")>();
  return { ...actual, ApexChart: (props: typeof capture.props) => { capture.props = props; return null; } };
});

const origin = "2026-11-29T09:00:00Z";
const iso = (hours: number) => new Date(Date.parse(origin) + hours * 3600_000).toISOString();
const chartPointCount = (timestamps: string[]) => {
  const day = (timestamp: string) => new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Berlin", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(timestamp));
  // Night hours are no longer dropped, but a null break is inserted at day boundaries.
  return timestamps.length + timestamps.slice(1).filter((timestamp, index) => day(timestamp) !== day(timestamps[index])).length;
};

async function renderForecast(forecast: ForecastResponse) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  try {
    await act(async () => {
      root.render(<ForecastVsActualChart forecast={forecast} />);
    });
    return { ...capture.props! };
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
}

describe("Prognose vs. Ist: blaue Median-Linie bleibt sichtbar", () => {
  it("legt die Prognose über Band und Ist-Linie, dicker und gestrichelt, mit Marker am Prognosestart", async () => {
    const props = await renderForecast({
      origin,
      station_name: "Demo",
      points: [
        { timestamp: origin, q50: 1.70, q025: 1.60, q975: 1.80, actual: 1.70 },
        { timestamp: iso(1), q50: 1.69, q025: 1.59, q975: 1.79, actual: 1.69 },
        { timestamp: iso(2), q50: 1.68, q025: 1.58, q975: 1.78, actual: 1.68 },
      ],
    });
    const series = props.series as Array<{ name: string; type?: string }>;
    const forecastIndex = series.findIndex((item) => item.name === "Prognose (Median)");
    const actualIndex = series.findIndex((item) => item.name === "Ist-Preis");
    const bandIndex = series.findIndex((item) => item.name === "95-%-Band");
    expect(forecastIndex).toBe(series.length - 1);
    expect(forecastIndex).toBeGreaterThan(actualIndex);
    expect(bandIndex).toBeGreaterThanOrEqual(0);
    expect(bandIndex).toBeLessThan(forecastIndex);
    expect(series[bandIndex].type).toBe("rangeArea");

    const widths = props.options.stroke?.width as number[];
    const dashes = props.options.stroke?.dashArray as number[];
    const colors = props.options.colors as string[];
    expect(widths[forecastIndex]).toBeGreaterThan(widths[actualIndex]);
    expect(dashes[forecastIndex]).toBeGreaterThan(0);
    expect(dashes[actualIndex] ?? 0).toBe(0);
    expect(colors[forecastIndex]).toBe(M3_CHART_COLORS.wait);

    const startLabel = props.options.annotations?.xaxis?.map((item) => item.label?.text ?? "") ?? [];
    expect(startLabel).toContain("Prognosestart");
    const originMarker = props.options.annotations?.points?.find((item) => item.x === compressNight(Date.parse(origin)));
    expect(originMarker).toBeTruthy();
    const discrete = props.options.markers?.discrete ?? [];
    expect(discrete.some((item) => item.seriesIndex === forecastIndex && item.size >= 4)).toBe(true);
  });
});

it("zeigt historische und spätere Messungen sowie alle Medianpunkte in jedem Horizont", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const points = Array.from({ length: 150 }, (_, i) => ({
    timestamp: iso(i), q50: 1.7 - i / 10000, q025: 1.6, q975: 1.8,
    ...(i === 1 ? { actual: 1.72 } : {}),
  }));
  const history = {
    points: [
      { timestamp: iso(-2), price: 1.75, status: "open" },
      { timestamp: iso(2), price: 1.73, status: "open" },
    ],
    n_points: 2, range_from: null, range_to: null, error_code: null,
  };
  try {
    await act(async () => root.render(<ForecastVsActualChart forecast={{ origin, points, points_3d: points.slice(0, 73), points_7d: points }} series={history} />));
    for (const [label, count] of [["24h", 25], ["3 Tage", 73], ["7 Tage", 150]] as const) {
      const button = Array.from(host.querySelectorAll("button")).find((el) => el.textContent?.trim() === label)!;
      await act(async () => button.click());
      const list = capture.props!.series as Array<{ name: string; data: Array<{ x: number; y: unknown }> }>;
      const actual = list.find((s) => s.name === "Ist-Preis")!;
      const median = list.find((s) => s.name === "Prognose (Median)")!;
      // All points remain (night compressed, not dropped); day-boundary null breaks apply.
      expect(actual.data.map((p) => p.x)).toHaveLength(3);
      expect(actual.data.map((p) => p.y)).toEqual([1.75, 1.72, 1.73]);
      expect(median.data).toHaveLength(chartPointCount(Array.from({ length: count }, (_, i) => iso(i))));
      const bandIndex = list.findIndex((s) => s.name === "95-%-Band");
      const actualIndex = list.indexOf(actual);
      const medianIndex = list.indexOf(median);
      expect(bandIndex).toBeLessThan(actualIndex);
      expect(actualIndex).toBeLessThan(medianIndex);
      const opacity = capture.props!.options.fill!.opacity as number[];
      expect(opacity[bandIndex]).toBeLessThan(1);
      expect(opacity[actualIndex]).toBe(1);
      expect(opacity[medianIndex]).toBe(1);
    }
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
});

it("komprimiert lokal 00:00–05:59 auf der X-Achse, behält alle Punkte und lässt die Eingabedaten unangetastet", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const timestamps = ["2026-12-01T03:00:00Z", "2026-12-01T04:59:00Z", "2026-12-01T05:00:00Z"];
  const source = timestamps.map((timestamp) => ({ timestamp, q50: 1.7, actual: 1.6 }));
  try {
    await act(async () => root.render(<ForecastVsActualChart forecast={{ origin: timestamps[0], points: source }} />));
    const list = capture.props!.series as Array<{ name: string; data: Array<{ x: number }> }>;
    const xs = list.find((item) => item.name === "Prognose (Median)")!.data.map((point) => point.x);
    const actualXs = list.find((item) => item.name === "Ist-Preis")!.data.map((point) => point.x);
    // No points dropped.
    expect(xs).toHaveLength(3);
    expect(actualXs).toHaveLength(3);
    // Night window is compressed: the 2-hour span (04:00-06:00 Berlin) is much
    // smaller than the real 2-hour gap in ms.
    const realSpan = Date.parse(timestamps[2]) - Date.parse(timestamps[0]);
    const displaySpan = xs[2] - xs[0];
    expect(displaySpan).toBeGreaterThan(0);
    expect(displaySpan).toBeLessThan(realSpan / 2);
    // Source data untouched.
    expect(source).toHaveLength(3);
    expect(source[0].timestamp).toBe(timestamps[0]);
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
});

it("unterbricht Prognose-, Ist- und Bandserien an der lokalen Nacht statt sie zu überbrücken", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const first = "2026-12-01T22:00:00Z"; // 23:00 Europe/Berlin
  const second = "2026-12-02T05:00:00Z"; // 06:00 Europe/Berlin
  try {
    await act(async () => root.render(
      <ForecastVsActualChart
        forecast={{ origin: first, points: [
          { timestamp: first, q50: 1.7, q025: 1.6, q975: 1.8 },
          { timestamp: second, q50: 1.8, q025: 1.7, q975: 1.9 },
        ] }}
        series={{ points: [
          { timestamp: first, price: 1.7 },
          { timestamp: second, price: 1.8 },
        ] } as never}
      />,
    ));
    const list = capture.props!.series as Array<{ name: string; data: Array<{ x: number; y: unknown }> }>;
    for (const name of ["95-%-Band", "Ist-Preis", "Prognose (Median)"]) {
      const data = list.find((item) => item.name === name)!.data;
      expect(data).toHaveLength(3);
      expect(data[1].y).toBeNull();
    }
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
});

it("trennt Tageslinien auch über den Wechsel auf Sommerzeit", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  // 23:00 CET on Saturday and 06:00 CEST on Sunday: the DST jump is not
  // a same-day bridge and must not introduce a fabricated overnight segment.
  const before = "2026-03-28T22:00:00Z";
  const after = "2026-03-29T04:00:00Z";
  try {
    await act(async () => root.render(
      <ForecastVsActualChart forecast={{ origin: before, points: [
        { timestamp: before, q50: 1.7 }, { timestamp: after, q50: 1.8 },
      ] }} />,
    ));
    const median = (capture.props!.series as Array<{ name: string; data: Array<{ y: unknown }> }>)
      .find((item) => item.name === "Prognose (Median)")!.data;
    expect(median.map((point) => point.y)).toEqual([1.7, null, 1.8]);
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
});

it("bewahrt Inline-Istwert und unterbricht den Median bei nicht unterstützten Punkten", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  try {
    await act(async () => root.render(<ForecastVsActualChart
      forecast={{ origin, points: [
        { timestamp: origin, q50: 1.80, actual: 1.70 },
        { timestamp: iso(1), q50: null },
        { timestamp: iso(2), q50: 1.75 },
      ] }}
      series={{ points: [{ timestamp: origin, price: null, status: "stale" }], n_points: 1, range_from: null, range_to: null, error_code: null }}
    />));
    const series = capture.props!.series as Array<{ name: string; data: Array<{ x: number; y: number | null }> }>;
    expect(series.find((s) => s.name === "Ist-Preis")!.data[0].y).toBe(1.70);
    expect(series.find((s) => s.name === "Prognose (Median)")!.data.map((p) => p.y)).toEqual([1.80, null, 1.75]);
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
});

// --- Paket C (0.90.0): Alt-Kurve aus der Modellstand-Historie ---------------

const comparisonFixture = (originStamp: string): ModelHistoryPointsResponse => ({
  model_id: "mid_alt",
  generation: "gen-1",
  points: Array.from({ length: 150 }, (_, i) => ({
    timestamp: iso(i),
    q50: 1.75 - i / 10000,
    q025: 1.65,
    q975: 1.85,
  })),
  points_3d: Array.from({ length: 73 }, (_, i) => ({
    timestamp: iso(i),
    q50: 1.75 - i / 10000,
    q025: 1.65,
    q975: 1.85,
  })),
  points_7d: Array.from({ length: 150 }, (_, i) => ({
    timestamp: iso(i),
    q50: 1.75 - i / 10000,
    q025: 1.65,
    q975: 1.85,
  })),
  provenance: { origin: originStamp },
  error_code: null,
});

async function renderChart(
  props: Partial<Parameters<typeof ForecastVsActualChart>[0]> & { forecast: ForecastResponse },
) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT =
    true;
  try {
    await act(async () => {
      root.render(<ForecastVsActualChart {...props} />);
    });
    return { captured: { ...capture.props! }, host };
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean })
      .IS_REACT_ACT_ENVIRONMENT;
    capture.props = null;
  }
}

const forecast150: ForecastResponse = {
  origin,
  points: Array.from({ length: 150 }, (_, i) => ({
    timestamp: iso(i),
    q50: 1.7 - i / 10000,
    q025: 1.6,
    q975: 1.8,
    ...(i === 1 ? { actual: 1.72 } : {}),
  })),
  points_3d: Array.from({ length: 73 }, (_, i) => ({ timestamp: iso(i), q50: 1.7, q025: 1.6, q975: 1.8 })),
  points_7d: Array.from({ length: 150 }, (_, i) => ({ timestamp: iso(i), q50: 1.7, q025: 1.6, q975: 1.8 })),
};

describe("Vergleichskurve aus der Modellstand-Historie (Paket C)", () => {
  it("bleibt ohne comparison exakt bei den bisherigen Serien", async () => {
    const { captured } = await renderChart({ forecast: forecast150 });
    const names = (captured.series as Array<{ name: string }>).map((s) => s.name);
    expect(names).toEqual(["95-%-Band", "Ist-Preis", "Prognose (Median)"]);
    expect((captured as unknown as { ariaLabel?: string }).ariaLabel).toBe(
      "Prognose vs. Ist-Preise",
    );
  });

  it("zeichnet die Alt-Median-Linie amber, dünner, ohne zusätzliches Band", async () => {
    const { captured } = await renderChart({
      forecast: forecast150,
      comparison: comparisonFixture(origin),
    });
    const series = captured.series as Array<{ name: string; data: Array<{ x: number; y: unknown }> }>;
    const names = series.map((s) => s.name);
    expect(names).toEqual([
      "95-%-Band",
      "Ist-Preis",
      "Prognose (Median)",
      "Vergleich (Median)",
    ]);
    const comparisonIndex = series.length - 1;
    const colors = captured.options.colors as string[];
    const widths = captured.options.stroke?.width as number[];
    const dashes = captured.options.stroke?.dashArray as number[];
    expect(colors[comparisonIndex]).toBe(M3_CHART_COLORS.amber);
    expect(widths[comparisonIndex]).toBe(2);
    expect(dashes[comparisonIndex]).toBeGreaterThan(0);
    expect(dashes[comparisonIndex]).toBeLessThan(dashes[comparisonIndex - 1]);
    // Kein zweites Band — nur der Median der Alt-Kurve.
    expect(names.filter((name) => name === "95-%-Band")).toHaveLength(1);
    expect((captured as unknown as { ariaLabel?: string }).ariaLabel).toBe(
      "Alt gegen Neu gegen Ist-Preise",
    );
    const comparisonData = series[comparisonIndex].data;
    // Standard-Horizont 24 h: Nachtstunden sind aus beiden Kurven ausgeblendet.
    const medianData = series[comparisonIndex - 1].data;
    expect(comparisonData).toHaveLength(chartPointCount(Array.from({ length: 25 }, (_, i) => iso(i))));
    expect(comparisonData).toHaveLength(medianData.length);
    expect(comparisonData[0].y).toBeCloseTo(1.75, 5);
  });

  it("setzt Zoom/Toolbar lokal und hängt den Tooltip am Zeiger", async () => {
    const { captured } = await renderChart({ forecast: forecast150 });
    const options = captured.options;
    // Lokal in der Karte (nicht im globalen apexTheme): Zoom nur auf der
    // X-Achse, Werkzeugleiste mit Pan/Zoom/Reset, Download bewusst aus —
    // kein Datei-Export aus der Karte.
    expect(options.chart?.zoom).toMatchObject({ enabled: true, type: "x" });
    expect(options.chart?.toolbar).toMatchObject({
      show: true,
      tools: {
        download: false,
        selection: true,
        zoom: true,
        zoomin: true,
        zoomout: true,
        pan: true,
        reset: true,
      },
    });
    // Bubble am Zeiger statt fix links oben; shared/intersect bleiben.
    expect(options.tooltip).toMatchObject({
      shared: true,
      intersect: false,
      followCursor: true,
      fixed: { enabled: false },
    });
  });

  it("übersetzt Tooltip-X über expandNight zurück in Ortszeit und zeigt Euro-Preise", async () => {
    const { captured } = await renderChart({ forecast: forecast150 });
    const xFormatter = captured.options.tooltip?.x?.formatter as unknown as (value: number) => string;
    const yFormatter = captured.options.tooltip?.y?.formatter as unknown as (value: number) => string;
    // Ohne expandNight würde der komprimierte Anzeigewert als falsche
    // Ortszeit gerendert (14:00 Berlin ↔ 10:56 auf der Nachtskala).
    const noon = Date.parse("2026-07-02T12:00:00Z"); // 14:00 Europe/Berlin
    expect(xFormatter(compressNight(noon))).toContain("14:00");
    expect(yFormatter(1.865)).toBe("1,865 €/L");
    // Die Achse trägt komprimierte Epoch-Werte in den Serienpunkten; ohne
    // expandNight würde der komprimierte Tageswert (04:43Z statt 09:00Z)
    // als 05:43 gerendert — der erste Punkt ist der Origin (10:00 Berlin).
    const median = (captured.series as Array<{ name: string; data: Array<{ x: number }> }>).find(
      (item) => item.name === "Prognose (Median)",
    );
    expect(median?.data?.[0]?.x).toBeTypeOf("number");
    expect(xFormatter(median!.data[0]!.x)).toContain("10:00");
  });

  it("schneidet beide Kurven beim Horizontwechsel", async () => {
    // Eigener Render-Zyklus: die Horizontwechsel-Klicks brauchen den
    // komponenteneigenen Zustand (renderChart unmountet nach dem ersten Bild).
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT =
      true;
    try {
      await act(async () => {
        root.render(
          <ForecastVsActualChart forecast={forecast150} comparison={comparisonFixture(origin)} />,
        );
      });
      for (const [label, count] of [["24h", 25], ["3 Tage", 73], ["7 Tage", 150]] as const) {
        const button = Array.from(host.querySelectorAll("button")).find(
          (el) => el.textContent?.trim() === label,
        )!;
        await act(async () => button.click());
        const list = capture.props!.series as Array<{ name: string; data: unknown[] }>;
        const median = list.find((s) => s.name === "Prognose (Median)")!;
        const comparison = list.find((s) => s.name === "Vergleich (Median)")!;
        const shownCount = chartPointCount(Array.from({ length: count }, (_, i) => iso(i)));
        expect(median.data).toHaveLength(shownCount);
        expect(comparison.data).toHaveLength(shownCount);
      }
    } finally {
      await act(async () => root.unmount());
      host.remove();
      delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean })
        .IS_REACT_ACT_ENVIRONMENT;
      capture.props = null;
    }
  });
});
