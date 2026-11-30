// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ApexOptions } from "apexcharts";
import type { OverviewResponse } from "../../api/types";
import { api } from "../../api/client";
import { AppProvider } from "../../state/AppContext";
import { PriceHistoryChart } from "./PriceHistoryChart";

const capture = vi.hoisted(() => ({ props: null as null | { series: ApexOptions["series"]; options: ApexOptions } }));
vi.mock("../../components/charts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../components/charts")>();
  return { ...actual, ApexChart: (props: typeof capture.props) => { capture.props = props; return null; } };
});

const now = Date.parse("2026-11-29T09:38:00Z");
const iso = (minutes: number) => new Date(now + minutes * 60_000).toISOString();

describe("Zeitmarken und Quantilfläche", () => {
  afterEach(() => { vi.restoreAllMocks(); capture.props = null; });
  it("zeichnet das Band auf Prognosepunkten und unterscheidet Modellstand und echte Uhrzeit", async () => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.spyOn(Date, "now").mockReturnValue(now);
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("forecast")) return {
        origin: iso(-63), points: [
          { timestamp: iso(-63), q50: 1.70, q025: 1.60, q975: 1.80 },
          { timestamp: iso(60), q50: 1.69, q025: null, q975: null },
          { timestamp: iso(120), q50: 1.68, q025: 1.59, q975: 1.78 },
        ],
      } as T;
      return {} as T;
    });
    const overview = {
      day: { points: [{ timestamp: iso(-120), price: 1.709, status: "open" }] },
      decide: { primary: { station: { id: "s1", price_now: 1.709 }, recommended_window: { start: iso(60), end: iso(180), expected_price: 1.670 } } },
    } as unknown as OverviewResponse;
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      await act(async () => { root.render(<AppProvider><PriceHistoryChart overview={overview} /></AppProvider>); });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      const props = capture.props!;
      const series = props.series as Array<{ name: string; type: string; data: Array<{ x: number; y: number | number[] }> }>;
      const band = series.find((s) => s.type === "rangeArea")!;
      const forecast = series.find((s) => s.name === "Prognose")!;
      expect(band.data.map((point) => point.x)).toEqual(forecast.data.map((point) => point.x));
      expect(band.data[1].y).toEqual([1.6, 1.8]);
      const labels = props.options.annotations?.xaxis?.map((a) => a.label?.text) ?? [];
      expect(labels).toContain("Modellstand · 09:35");
      expect(labels).toContain("Jetzt · 10:38");
      expect(labels).toContain("Empf. 11:38–13:38 · −3,9 ct/L");
    } finally {
      await act(async () => root.unmount());
      host.remove();
      delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    }
  });
});
