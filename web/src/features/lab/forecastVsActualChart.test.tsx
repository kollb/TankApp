// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import type { ApexOptions } from "apexcharts";
import type { ForecastResponse } from "../../api/types";
import { M3_CHART_COLORS } from "../../components/charts";
import { ForecastVsActualChart } from "./ForecastVsActualChart";

const capture = vi.hoisted(() => ({ props: null as null | { series: ApexOptions["series"]; options: ApexOptions } }));
vi.mock("../../components/charts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../components/charts")>();
  return { ...actual, ApexChart: (props: typeof capture.props) => { capture.props = props; return null; } };
});

const origin = "2026-11-29T09:00:00Z";
const iso = (hours: number) => new Date(Date.parse(origin) + hours * 3600_000).toISOString();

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
    const originMarker = props.options.annotations?.points?.find((item) => item.x === Date.parse(origin));
    expect(originMarker).toBeTruthy();
    const discrete = props.options.markers?.discrete ?? [];
    expect(discrete.some((item) => item.seriesIndex === forecastIndex && item.size >= 4)).toBe(true);
  });
});
