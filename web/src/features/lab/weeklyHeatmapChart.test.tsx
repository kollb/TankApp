// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import type { ApexOptions } from "apexcharts";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { HeatmapResponse } from "../../api/types";

const capturedProps: Array<{
  id?: string;
  series: unknown;
  options?: ApexOptions;
}> = [];

vi.mock("../../components/charts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../components/charts")>();
  return {
    ...actual,
    ApexChart: (props: {
      series: unknown;
      options?: ApexOptions;
      ariaLabel?: string;
    }) => {
      capturedProps.push({
        id: props.options?.chart?.id,
        series: props.series,
        options: props.options,
      });
      return <div data-testid={`chart-${props.options?.chart?.id ?? "unknown"}`} aria-label={props.ariaLabel} />;
    },
  };
});

import { CalibrationChart } from "./CalibrationChart";
import { WeeklyHeatmapChart } from "./WeeklyHeatmapChart";

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function render(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root?.render(node));
}

describe("AP2/AP3 — WeeklyHeatmapChart & CalibrationChart ApexOptions", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    capturedProps.length = 0;
  });

  it("zeigt den Aktualisierungsstatus statt leerer Daten beim Kaltstart", async () => {
    await render(<WeeklyHeatmapChart heat={null} />);
    expect(host?.querySelector('[role="status"]')?.textContent).toContain("Heatmap wird im Hintergrund aktualisiert");
    expect(host?.textContent).not.toContain("Keine Messwerte verfügbar");
  });

  it("nennt vorhandene Daten beim Nachladen den letzten Stand", async () => {
    await render(<WeeklyHeatmapChart heat={{ kind: "level", days: ["Mo"], hours: [6, 12], matrix: [[1.7, 1.6]], refreshing: true, stale: true } as HeatmapResponse} />);
    expect(host?.querySelector('[role="status"]')?.textContent).toContain("Letzter Stand");
  });

  it("unterscheidet Kohorte und Allzeitbilanz im Untertitel", async () => {
    const bins = [{ lo: 0.6, hi: 0.8, p: 0.7, rate: 0.7, n: 123 }];
    await render(<CalibrationChart bins={bins} />);
    expect(host?.textContent).toContain("Aktive Kohorte · n = 123");
    await render(<CalibrationChart bins={[{ ...bins[0], n: 213 }]} scope="all" />);
    expect(host?.textContent).toContain("Allzeitbilanz · n = 213");
    expect(host?.textContent).not.toContain("Aktive Kohorte");
  });

  it("filtert Nachtstunden standardmäßig aus, blendet sie per Toggle ein und überschreibt Preis-Formatter", async () => {
    const heat: HeatmapResponse = {
      kind: "level",
      days: ["Mo", "Di"],
      hours: [0, 3, 6, 12, 18],
      matrix: [
        [1.70, 1.71, 1.72, 1.69, 1.68],
        [1.72, 1.73, 1.74, 1.70, 1.67],
      ],
      counts: [
        [4, 4, 5, 6, 6],
        [4, 4, 5, 6, 6],
      ],
    };

    await render(<WeeklyHeatmapChart heat={heat} id="lab-heatmap" />);

    const initialCall = capturedProps.find((p) => p.id === "lab-weekly-heatmap");
    expect(initialCall).toBeTruthy();
    const initialSeries = initialCall!.series as Array<{ name: string; data: Array<{ x: string; y: number }> }>;
    expect(initialSeries[0].data.map((d) => d.x)).toEqual(["06:00", "12:00", "18:00"]);

    const opts = initialCall!.options!;
    const yFormatter = opts.yaxis && !Array.isArray(opts.yaxis) ? opts.yaxis.labels?.formatter : undefined;
    expect(yFormatter?.("Mo" as unknown as number)).toBe("Mo");
    expect(opts.tooltip?.shared).toBe(false);
    expect(opts.tooltip?.intersect).toBe(true);
    const xTip = opts.tooltip?.x?.formatter;
    expect(xTip?.("12:00" as unknown as number)).toBe("12:00");

    const toggle = Array.from(host!.querySelectorAll("button")).find((btn) =>
      btn.textContent?.includes("Nacht"),
    );
    expect(toggle).toBeTruthy();
    await act(async () => toggle!.click());

    const afterToggle = capturedProps.filter((p) => p.id === "lab-weekly-heatmap").at(-1);
    const afterSeries = afterToggle!.series as Array<{ name: string; data: Array<{ x: string; y: number }> }>;
    expect(afterSeries[0].data.map((d) => d.x)).toEqual(["00:00", "03:00", "06:00", "12:00", "18:00"]);
  });

  it("konfiguriert CalibrationChart mit sichtbaren Markern, halbdurchsichtigen Balken und Label nur auf Serie 0", async () => {
    await render(
      <CalibrationChart
        id="lab-calibration"
        bins={[
          { lo: 0.0, hi: 0.1, p: 0.05, rate: 0.0, n: 2 },
          { lo: 0.7, hi: 0.8, p: 0.75, rate: 0.8, n: 5 },
        ]}
      />,
    );

    const call = capturedProps.find((p) => p.id === "lab-calibration");
    expect(call).toBeTruthy();
    const opts = call!.options!;
    expect(opts.fill?.opacity).toEqual([0.35, 1, 1]);
    expect(opts.markers?.size).toEqual([0, 6, 0]);
    expect((opts.xaxis as { type?: string })?.type).toBe("category");

    const labelFn = opts.dataLabels?.formatter as
      | ((val: string | number, ctx?: { seriesIndex?: number; dataPointIndex?: number }) => string)
      | undefined;
    expect(labelFn?.(80, { seriesIndex: 0, dataPointIndex: 3 })).toBe("80 % (n=5)");
    expect(labelFn?.(75, { seriesIndex: 1, dataPointIndex: 3 })).toBe("");
    expect(labelFn?.(87.5, { seriesIndex: 2, dataPointIndex: 3 })).toBe("");

    const xTip = opts.tooltip?.x?.formatter as
      | ((val: number, ctx?: { dataPointIndex?: number }) => string)
      | undefined;
    expect(xTip?.(3, { dataPointIndex: 3 })).toBe("75–100 %");
  });
});
