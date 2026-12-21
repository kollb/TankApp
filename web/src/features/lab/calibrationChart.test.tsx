// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { ApexOptions } from "apexcharts";
import { CalibrationChart } from "./CalibrationChart";

// RAW-Options vor createM3ApexOptions abgreifen — Vertragstest wie in
// forecastVsActualChart.test.tsx.
const capture = vi.hoisted(() => ({
  props: null as null | { series?: ApexOptions["series"]; options?: ApexOptions },
}));
vi.mock("../../components/charts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../components/charts")>();
  return {
    ...actual,
    ApexChart: (props: typeof capture.props) => {
      capture.props = props;
      return null;
    },
  };
});

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function renderCard(bins: Array<Record<string, unknown>>) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root?.render(<CalibrationChart bins={bins} id="lab-calibration" />));
}

describe("AP3 — Kalibrierungs-Chart: Vorläufig-Hinweis im Subtitle", () => {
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
  });

  it("nennt unter 30 Beobachtungen n und Stabilisierung im Subtitle, nicht nur in der Fußzeile", async () => {
    await renderCard([
      { lo: 0, hi: 0.1, p: 0.05, rate: 1, n: 1 },
      { lo: 0.3, hi: 0.4, p: 0.35, rate: 0.5, n: 6 },
      { lo: 0.9, hi: 1, p: 0.95, rate: 1, n: 4 },
    ]);
    const subtitle = host!.querySelector(".m3-card-subtitle");
    expect(subtitle?.textContent).toContain("n = 11 bewertet");
    expect(subtitle?.textContent).toContain("Vorläufige Kurve (n=11)");
    expect(subtitle?.textContent).toContain("30–50 Tagen");
    expect(subtitle?.textContent).toContain("Quartil");
    // Die Fallzahl steht auch in der Fußzeile, nicht nur im Subtitle.
    expect(host!.textContent).toContain("Vier Quartil-Bins");
    // Die Fußzeile ist ab dem ersten Paint da (kein Layout-Sprung).
    expect(host!.querySelector(".lab-note-slot")).not.toBeNull();
    expect(host!.querySelector("#lab-calibration")).not.toBeNull();
  });

  it("lässt den Vorläufig-Hinweis ab 30 Beobachtungen weg", async () => {
    await renderCard([
      { lo: 0.1, hi: 0.2, p: 0.15, rate: 0.2, n: 12 },
      { lo: 0.4, hi: 0.5, p: 0.45, rate: 0.4, n: 10 },
      { lo: 0.7, hi: 0.8, p: 0.75, rate: 0.7, n: 10 },
    ]);
    const subtitle = host!.querySelector(".m3-card-subtitle");
    expect(subtitle?.textContent).toContain("n = 32 bewertet");
    expect(subtitle?.textContent).not.toContain("Vorläufige Kurve");
  });

  it("reserviert Subtitle- und Fußzeilenhöhe schon ohne Daten (CLS-Budget)", async () => {
    await renderCard([]);
    const subtitle = host!.querySelector(".m3-card-subtitle");
    expect(subtitle?.textContent).toContain("noch keine Bewertungen");
    // Kein leerer Slot: Text mit gleicher Höhe wie im geladenen Zustand.
    expect(host!.querySelector(".lab-note-slot")?.textContent).toContain(
      "nach der ersten abgerechneten Empfehlung",
    );
    // Die optionale Kurzbilanz belegt bereits vor dem Laden Datenhöhe.
    expect(host!.querySelector(".calibration-summary-slot")).not.toBeNull();
    expect(host!.querySelector(".calibration-summary-tile")).toBeNull();
  });

  it("zeigt ab 40 Beobachtungen wieder das 10-%-Raster", async () => {
    await renderCard([
      { lo: 0.1, hi: 0.2, p: 0.15, rate: 0.2, n: 20 },
      { lo: 0.4, hi: 0.5, p: 0.45, rate: 0.4, n: 20 },
    ]);
    expect(host!.textContent).toContain("n = 40 bewertet");
    expect(host!.textContent).not.toContain("Quartil-Bins");
  });

  it("zeigt bei totalN < 20 eine Zusammenfassungs-Kachel für aktive und leere Bins", async () => {
    await renderCard([
      { lo: 0.75, hi: 1.0, p: 0.88, rate: 0.923, n: 13 },
    ]);
    const summary = host!.querySelector(".calibration-summary-tile");
    expect(summary).not.toBeNull();
    expect(summary?.textContent).toContain("Aktive Bins:");
    expect(summary?.textContent).toContain("1 von 4 belegt");
    expect(summary?.textContent).toContain("92,3 % Treffer");
    expect(summary?.textContent).toContain("88 % Prognose-Sicherheit");
    expect(summary?.textContent).toContain("noch keine Prognosen in diesem Konfidenzbereich");
  });

  it("erfindet bei fehlendem predicted keine „0 % Prognose-Sicherheit“ in der Summary-Kachel", async () => {
    await renderCard([
      { lo: 0.75, hi: 1.0, rate: 0.8, n: 5 },
    ]);
    const summary = host!.querySelector(".calibration-summary-tile");
    expect(summary).not.toBeNull();
    expect(summary?.textContent).toContain("80 % Treffer");
    expect(summary?.textContent).not.toContain("0 % Prognose-Sicherheit");
  });

  it("zeigt den Tooltip punktuell statt als Panel über den ganzen Graphen", async () => {
    await renderCard([
      { lo: 0.1, hi: 0.2, p: 0.15, rate: 0.667, n: 25 },
      { lo: 0.4, hi: 0.5, p: 0.45, rate: 0.8, n: 20 },
      { lo: 0.7, hi: 0.8, p: 0.75, rate: null, n: 0 },
    ]);
    const options = capture.props!.options!;
    // Gemeinsames Panel würde alle drei Reihen pro Bin über die volle
    // Chart-Höhe ziehen; die Box folgt dem gehovernten Punkt (fixed aus).
    expect(options.tooltip).toMatchObject({
      shared: false,
      intersect: true,
      fixed: { enabled: false },
    });
    const xFormatter = options.tooltip!.x!.formatter as unknown as (
      val: number,
      ctx?: { dataPointIndex?: number },
    ) => string;
    expect(xFormatter(0, { dataPointIndex: 0 })).toBe("0,1–0,2");
    expect(xFormatter(0, { dataPointIndex: 99 })).toBe("");
    const yFormatter = options.tooltip!.y!.formatter as unknown as (
      val: number,
      ctx?: { seriesIndex?: number; dataPointIndex?: number },
    ) => string;
    // Leeres Bin: sichtbar „—“ statt erfundener Null.
    expect(yFormatter(null as unknown as number, { seriesIndex: 0, dataPointIndex: 2 })).toBe("—");
    // Volles Bin: Stichprobe bei der Säule, Reihen-Benennung bei den Linien.
    expect(yFormatter(66.7, { seriesIndex: 0, dataPointIndex: 0 })).toBe("66,7 % (n = 25)");
    expect(yFormatter(75, { seriesIndex: 1, dataPointIndex: 2 })).toBe("75 %");
    expect(yFormatter(15, { seriesIndex: 1, dataPointIndex: 0 })).toBe("15 % prognostiziert (n = 25)");
    expect(yFormatter(37.5, { seriesIndex: 2, dataPointIndex: 0 })).toBe("37,5 % (Ziel-Ideal)");
  });
});
