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

type Captured = { series: ApexOptions["series"]; options: ApexOptions };

async function renderChart(overview: OverviewResponse, originMinutes = -63): Promise<Captured> {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.spyOn(Date, "now").mockReturnValue(now);
  vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
    if (path.startsWith("forecast")) return {
      origin: iso(originMinutes), points: [
        { timestamp: iso(originMinutes), q50: 1.70, q025: 1.60, q975: 1.80 },
        { timestamp: iso(60), q50: 1.69, q025: null, q975: null },
        { timestamp: iso(120), q50: 1.68, q025: 1.59, q975: 1.78 },
      ],
    } as T;
    return {} as T;
  });
  try {
    await act(async () => { root.render(<AppProvider><PriceHistoryChart overview={overview} /></AppProvider>); });
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    return { ...capture.props! };
  } finally {
    await act(async () => root.unmount());
    host.remove();
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
    vi.restoreAllMocks();
    capture.props = null;
  }
}

function annotationLabels(props: Captured): string[] {
  return props.options.annotations?.xaxis?.map((a) => a.label?.text ?? "") ?? [];
}

function readyOverview(overrides: Record<string, unknown> = {}): OverviewResponse {
  return {
    day: { points: [{ timestamp: iso(-120), price: 1.709, status: "open" }] },
    decide: {
      decision_ready: true,
      primary: {
        action: "wait",
        station: { id: "s1", price_now: 1.709 },
        recommended_window: { start: iso(60), end: iso(180), expected_price: 1.670 },
      },
    },
    ...overrides,
  } as unknown as OverviewResponse;
}

describe("Zeitmarken und Quantilfläche", () => {
  it("zeichnet das Band auf Prognosepunkten und unterscheidet Modellstand und echte Uhrzeit", async () => {
    const props = await renderChart(readyOverview());
    const series = props.series as Array<{ name: string; type: string; data: Array<{ x: number; y: number | number[] }> }>;
    const band = series.find((s) => s.type === "rangeArea")!;
    const forecast = series.find((s) => s.name === "Prognose")!;
    expect(band.data.map((point) => point.x)).toEqual(forecast.data.map((point) => point.x));
    expect(band.data[1].y).toEqual([1.6, 1.8]);
    const labels = annotationLabels(props);
    expect(labels).toContain("Modellstand · 09:35");
    expect(labels).toContain("Jetzt · 10:38");
    expect(labels).toContain("Empf. 11:38–13:38 · −3,9 ct/L");
  });
});

describe("Chart-Gate für das Empfehlungsfenster", () => {
  it("rendert das Fenster nur mit Freigabe und aktiver Handlung grün als Empfehlung", async () => {
    const props = await renderChart(readyOverview());
    const labels = annotationLabels(props);
    const advice = labels.find((text) => text.startsWith("Empf. "))!;
    expect(advice).toBeTruthy();
    const annotation = props.options.annotations?.xaxis?.find(
      (item) => (item.label?.text ?? "").startsWith("Empf. "),
    );
    // Grün = Empfehlung; die Fläche trägt bewusst die Empfehlungsfarbe.
    expect(annotation?.fillColor).toBe("#4ADE80");
  });

  it("zeigt bei gesperrter Freigabe nur ein neutrales Modellfenster, nie „Empf.“", async () => {
    const blocked = readyOverview();
    (blocked.decide as { decision_ready?: boolean }).decision_ready = false;
    const props = await renderChart(blocked);
    const labels = annotationLabels(props);
    expect(labels).toContain("Modelliertes Preisfenster — keine Empfehlung");
    expect(labels.some((text) => text.startsWith("Empf. "))).toBe(false);
    const annotation = props.options.annotations?.xaxis?.find(
      (item) => item.label?.text === "Modelliertes Preisfenster — keine Empfehlung",
    );
    expect(annotation?.fillColor).toBe("#94A3B8");
  });

  it("behandelt no_advice wie gesperrt und lässt ein ungültiges Fenster ganz weg", async () => {
    const noAdvice = readyOverview();
    ((noAdvice.decide as { primary?: { action?: string } }).primary!).action = "no_advice";
    const noAdviceProps = await renderChart(noAdvice);
    expect(annotationLabels(noAdviceProps).some((text) => text.startsWith("Empf. "))).toBe(false);

    const invalid = readyOverview();
    ((invalid.decide as { primary?: { recommended_window?: unknown } }).primary!).recommended_window = {
      start: iso(60),
      end: iso(30),
      expected_price: 1.67,
    };
    const invalidProps = await renderChart(invalid);
    const labels = annotationLabels(invalidProps);
    expect(labels.some((text) => text.startsWith("Empf. "))).toBe(false);
    expect(labels).not.toContain("Modelliertes Preisfenster — keine Empfehlung");
  });
});

describe("Treppenlinie, Datenlücken und Detailzustand", () => {
  it("zeichnet den Ist-Preis als Stufenlinie und trennt Datenlücke von Preisplateau", async () => {
    const points: Array<{ timestamp: string; price: number | null; status: string }> = [];
    for (let minute = -480; minute <= -270; minute += 30) {
      points.push({ timestamp: iso(minute), price: null, status: "closed" });
    }
    for (let minute = -240; minute <= -60; minute += 30) {
      points.push({ timestamp: iso(minute), price: 1.702, status: "open" });
    }
    points.push({ timestamp: iso(-30), price: 1.712, status: "open" });
    const props = await renderChart({ day: { points }, decide: { primary: { action: "no_advice", station: { id: "s1", price_now: 1.712 } } } } as unknown as OverviewResponse);

    const series = props.series as Array<{ name: string }>;
    const curve = props.options.stroke?.curve as unknown as string[];
    const istIndex = series.findIndex((s) => s.name === "Ist-Preis");
    expect(istIndex).toBeGreaterThanOrEqual(0);
    expect(curve[istIndex]).toBe("stepline");

    const labels = annotationLabels(props);
    expect(labels).not.toContain("Datenlücke — keine Meldungen");
    expect(labels).toContain("Preis unverändert");
    expect(labels.some((text) => text.includes("Nachtruhe"))).toBe(false);
    const gapBand = props.options.annotations?.xaxis?.find(
      (item) => item.fillColor === "#FBBF24" && item.x2 != null,
    );
    expect(gapBand).toBeTruthy();
    expect(gapBand?.label?.text ?? "").toBe("");
    const plateau = props.options.annotations?.xaxis?.find(
      (item) => item.label?.text === "Preis unverändert",
    );
    expect(plateau?.label?.textAnchor === "end" || plateau?.label?.textAnchor === "start").toBe(true);
  });

  it("fasst Modellstand und Jetzt unter 10 Minuten zu einer Fahne zusammen", async () => {
    const props = await renderChart(readyOverview(), 0);
    const labels = annotationLabels(props);
    expect(labels.some((text) => text.startsWith("Modellstand & Jetzt ·"))).toBe(true);
    expect(labels.some((text) => text.startsWith("Modellstand ·"))).toBe(false);
    expect(labels.some((text) => text.startsWith("Jetzt ·"))).toBe(false);
  });

  it("versetzt Modellstand und Jetzt vertikal, wenn sie 10–90 Minuten auseinanderliegen", async () => {
    const props = await renderChart(readyOverview(), -30);
    const flags = (props.options.annotations?.xaxis ?? []).filter((item) => {
      const text = item.label?.text ?? "";
      return text.startsWith("Modellstand ·") || text.startsWith("Jetzt ·");
    });
    expect(flags).toHaveLength(2);
    const origin = flags.find((item) => (item.label?.text ?? "").startsWith("Modellstand ·"));
    const nowFlag = flags.find((item) => (item.label?.text ?? "").startsWith("Jetzt ·"));
    expect(origin?.label?.offsetY ?? 0).toBe(0);
    expect(nowFlag?.label?.offsetY ?? 0).toBeGreaterThan(0);
  });

  it("hält Standardansicht ruhig und zeigt Regelgrenze, Median und Tiefpunkt erst im Detailzustand", async () => {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.spyOn(Date, "now").mockReturnValue(now);
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("forecast")) return {
        origin: iso(-63), points: [
          { timestamp: iso(60), q50: 1.69, q025: 1.59, q975: 1.79 },
          { timestamp: iso(120), q50: 1.68, q025: 1.58, q975: 1.78 },
        ],
      } as T;
      return {} as T;
    });
    try {
      await act(async () => {
        root.render(<AppProvider><PriceHistoryChart overview={readyOverview()} /></AppProvider>);
      });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

      const quietLabels = annotationLabels({ ...capture.props! });
      const quietY = capture.props!.options.annotations?.yaxis?.map((a) => a.label?.text ?? "") ?? [];
      const quietPoints = capture.props!.options.annotations?.points?.map((p) => p.label?.text ?? "") ?? [];
      expect(quietLabels.some((text) => text.includes("12:00 Regel"))).toBe(false);
      expect(quietY.some((text) => text.startsWith("Median"))).toBe(false);
      expect(quietPoints.some((text) => text.startsWith("Tief"))).toBe(false);
      // Jetzt-Marke bleibt in der Standardansicht.
      expect(quietLabels).toContain("Jetzt · 10:38");

      const detailsButton = Array.from(host.querySelectorAll("button")).find(
        (button) => button.textContent?.trim() === "Details",
      );
      expect(detailsButton).toBeTruthy();
      await act(async () => detailsButton?.click());
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

      const detailLabels = annotationLabels({ ...capture.props! });
      const detailY = capture.props!.options.annotations?.yaxis?.map((a) => a.label?.text ?? "") ?? [];
      const detailPoints = capture.props!.options.annotations?.points?.map((p) => p.label?.text ?? "") ?? [];
      expect(detailLabels.some((text) => text.includes("12:00 Regel"))).toBe(true);
      expect(detailY.some((text) => text.startsWith("Median"))).toBe(true);
      expect(detailPoints.some((text) => text.startsWith("Tief"))).toBe(true);
    } finally {
      await act(async () => root.unmount());
      host.remove();
      delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
      vi.restoreAllMocks();
      capture.props = null;
    }
  });
});

describe("Messlücken-Hinweis und Alter der letzten Beobachtung", () => {
  async function renderText(overview: OverviewResponse): Promise<string> {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.spyOn(Date, "now").mockReturnValue(now);
    vi.spyOn(api, "get").mockImplementation(async <T,>() => ({ points: [] }) as T);
    try {
      await act(async () => { root.render(<AppProvider><PriceHistoryChart overview={overview} /></AppProvider>); });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      return host.textContent ?? "";
    } finally {
      await act(async () => root.unmount());
      host.remove();
      delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
      vi.restoreAllMocks();
    }
  }

  it("nennt das Alter der letzten Messung, wenn der Verlauf nicht mehr bis jetzt reicht", async () => {
    // Letzte echte Messung 4 h vor „jetzt“ — der Chart darf sie nicht als
    // aktuellen Stand ausgeben.
    const points = [
      { timestamp: iso(-420), price: 1.709, status: "open" },
      { timestamp: iso(-390), price: 1.699, status: "open" },
      { timestamp: iso(-240), price: 1.689, status: "open" },
    ];
    const text = await renderText({ day: { points } } as unknown as OverviewResponse);
    expect(text).toContain("letzte Messung vor 4 Stunden");
  });

  it("zeigt den Lücken-Hinweis ausdrücklich im Text, nicht nur als Diagrammband", async () => {
    const points = [
      { timestamp: iso(-900), price: 1.709, status: "open" },
      { timestamp: iso(-300), price: 1.689, status: "open" },
    ];
    const text = await renderText({ day: { points } } as unknown as OverviewResponse);
    expect(text).toContain("Bestandslücke im Verlauf");
    expect(text).toContain("ohne Messung");
  });
});

describe("Verworfene Einzelzeilen der Serie", () => {
  async function renderWithSeries(series: Record<string, unknown>): Promise<string> {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.spyOn(Date, "now").mockReturnValue(now);
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("series")) return series as T;
      return { points: [] } as T;
    });
    try {
      await act(async () => { root.render(<AppProvider><PriceHistoryChart overview={readyOverview()} /></AppProvider>); });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      const button = Array.from(host.querySelectorAll("button")).find((b) => b.textContent?.trim() === "3 Tage");
      await act(async () => { button?.click(); });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      return host.textContent ?? "";
    } finally {
      await act(async () => root.unmount());
      host.remove();
      delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
      vi.restoreAllMocks();
    }
  }

  it("nennt verworfene Zeilen, auch wenn daraus keine Lücke zwischen zwei Punkten wird", async () => {
    // Zwei verworfene Zeilen am Fensterrand: Die Kurve beginnt nur später,
    // `largestGap` findet keine Lücke — ohne eigenen Hinweis bliebe die
    // fehlende Messung unsichtbar.
    const text = await renderWithSeries({
      station_id: "s1",
      error_code: null,
      points: [
        { timestamp: iso(-600), price: 1.4, status: "open" },
        { timestamp: iso(-590), price: 1.709, status: "open" },
        { timestamp: iso(-30), price: 1.712, status: "open" },
      ],
      skipped_points: { foreign_station: 1, out_of_window: 1, unreadable: 0 },
    });
    expect(text).toContain("Unlesbare Messzeilen ausgeblendet: 2");
    expect(text).toContain("1 fremde Station");
    expect(text).toContain("1 außerhalb des Zeitfensters");
  });

  it("schweigt, wenn der Server nichts verworfen hat", async () => {
    const text = await renderWithSeries({
      station_id: "s1",
      error_code: null,
      points: [{ timestamp: iso(-60), price: 1.709, status: "open" }],
      skipped_points: { foreign_station: 0, out_of_window: 0, unreadable: 0 },
    });
    expect(text).not.toContain("Unlesbare Messzeilen");
  });
});

describe("Tagesverlauf und Stationsidentität (Heute-Modus)", () => {
  async function renderText(overview: OverviewResponse): Promise<string> {
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.spyOn(Date, "now").mockReturnValue(now);
    vi.spyOn(api, "get").mockImplementation(async <T,>() => ({ points: [] }) as T);
    try {
      await act(async () => { root.render(<AppProvider><PriceHistoryChart overview={overview} /></AppProvider>); });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
      return host.textContent ?? "";
    } finally {
      await act(async () => root.unmount());
      host.remove();
      delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
      vi.restoreAllMocks();
    }
  }

  it("zeichnet den Tagesverlauf nur, wenn er zur gewählten Station gehört", async () => {
    const overview = readyOverview({
      day: {
        station_id: "andere-station",
        points: [{ timestamp: iso(-120), price: 1.709, status: "open" }],
      },
    });
    // `readyOverview` wählt `s1` (decide.primary) — die Tageskurve gehört zu
    // einer anderen Station und darf nicht als Ist-Preis von `s1` erscheinen.
    const text = await renderText(overview);
    expect(text).toContain("gehört zu einer anderen Station");
  });

  it("zeichnet den Tagesverlauf bei passender Station", async () => {
    const overview = readyOverview({
      day: {
        station_id: "s1",
        points: [{ timestamp: iso(-120), price: 1.709, status: "open" }],
      },
    });
    const text = await renderText(overview);
    expect(text).not.toContain("gehört zu einer anderen Station");
  });
});
