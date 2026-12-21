// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { M3ApexChartProps } from "../components/charts";
import { compressNight } from "../components/charts/nightCompression";
import {
  PriceChartBoundary,
  PriceSparkline,
  ReadEdition,
  type Series,
} from "../../rp2/ReadEdition";

const captured = vi.hoisted(() => ({
  current: null as M3ApexChartProps | null,
}));

vi.mock("../components/charts", () => ({
  ApexChart: (props: M3ApexChartProps) => {
    captured.current = props;
    return <div data-testid="apex-chart" />;
  },
}));

const FROM = "2026-12-16T22:00:00+01:00";
const TO = "2026-12-17T22:30:00+01:00";

function hours(count = 25, value: (index: number) => number | null = (index) =>
  index === 5 ? null : 1.7 + (index % 4) * 0.01,
): Series["hours"] {
  return Array.from({ length: count }, (_, index) => ({
    hour: String((22 + index) % 24).padStart(2, "0"),
    date: index < 2 ? "2026-12-16" : "2026-12-17",
    start: new Date(Date.parse(FROM) + index * 3_600_000).toISOString(),
    value: value(index),
  }));
}

function series(cells: Series["hours"], to = TO): Series {
  return { day: "2026-12-17", window: { from: FROM, to }, hours: cells };
}

function renderChart(value: Series): M3ApexChartProps {
  captured.current = null;
  renderToStaticMarkup(<PriceSparkline series={value} />);
  expect(captured.current).not.toBeNull();
  return captured.current!;
}

function tooltip(props: M3ApexChartProps, dataPointIndex: number): string {
  const custom = props.options?.tooltip?.custom as unknown as (
    context: { dataPointIndex: number },
  ) => HTMLElement;
  return custom({ dataPointIndex }).textContent ?? "";
}

beforeEach(() => {
  captured.current = null;
});

describe("PriceSparkline Wrapper-Vertrag", () => {
  it("übergeben 25 echte Stunden, null-Lücken und stepline an den vorhandenen Wrapper", () => {
    const props = renderChart(series(hours()));
    const data = props.series[0].data as { x: number; y: number | null }[];
    expect(props.height).toBe(205);
    expect(props.className).toBe("rp2-price-chart");
    expect(props.options?.chart?.type).toBe("area");
    expect(props.options?.chart?.animations?.enabled).toBe(false);
    expect(props.options?.stroke?.curve).toBe("stepline");
    expect(props.options?.responsive).toEqual([]);
    expect(props.options?.markers?.showNullDataPoints).toBe(false);
    expect(data).toHaveLength(26);
    expect(data[5].y).toBeNull();
    expect(data.at(-1)?.y).toBe(data[24].y);
    expect(props.options?.xaxis?.min).toBe(compressNight(Date.parse(FROM)));
    expect(props.options?.xaxis?.max).toBe(compressNight(Date.parse(TO)));
    // 00:00 bis 06:00 Berlin werden wie in der NAS-GUI auf 30 min verkürzt.
    expect(data[8].x - data[2].x).toBe(30 * 60_000);
    const formatTick = props.options?.xaxis?.labels?.formatter as unknown as (
      value: string | number,
    ) => string | string[];
    const start = compressNight(Date.parse(FROM));
    const end = compressNight(Date.parse(TO));
    expect(props.options?.xaxis?.tickAmount).toBe(8);
    const scaleLabels = Array.from({ length: 9 }, (_, index) =>
      formatTick(start + (end - start) * index / 8),
    );
    // Die Scale-Ticks liegen auf der komprimierten Skala und münden
    // ungleichmäßig in reale Stundenzellen (Nachtrand sitzt in der Nacht:
    // der zweite Tick zeigt 05:00 statt 01:00).
    expect(scaleLabels).toEqual([
      "22:00 · 16.12.",
      "05:00",
      "08:00",
      "10:00",
      "13:00",
      "15:00",
      "17:00",
      "20:00",
      "22:00",
    ]);
    expect(scaleLabels.filter(Boolean)).toHaveLength(9);
    expect(tooltip(props, 5)).toBe("03:00 Uhr · 17.12.2026Keine Meldung");
    expect(tooltip(props, 4)).toBe("02:00 Uhr · 17.12.20261,700 €/L");
  });

  it("beschriftet beide Fold-Zellen mit ihrem eigenen Offset und Preis", () => {
    const props = renderChart({
      day: "2026-10-25",
      window: {
        from: "2026-10-25T02:00:00+02:00",
        to: "2026-10-25T02:30:00+01:00",
      },
      hours: [
        { hour: "02", date: "2026-10-25", start: "2026-10-25T02:00:00+02:00", value: 1.111 },
        { hour: "02", date: "2026-10-25", start: "2026-10-25T02:00:00+01:00", value: 1.222 },
      ],
    });
    expect(tooltip(props, 0)).toBe("02:00 Uhr · 25.10.2026 · UTC+02:001,111 €/L");
    expect(tooltip(props, 1)).toBe("02:00 Uhr · 25.10.2026 · UTC+01:001,222 €/L");
  });

  it("macht aus einer null-Serie eine ehrliche noData-Anzeige ohne Scheinachsen", () => {
    const props = renderChart(series(hours(25, () => null)));
    expect(props.series[0].data).toEqual([]);
    expect(props.options?.noData?.text).toBe("Keine Meldungen in den letzten 24 Stunden.");
    expect(props.options?.xaxis?.labels?.show).toBe(false);
    expect(props.options?.yaxis?.labels?.show).toBe(false);
  });

  it("behandelt eine leere Serie ohne 1970er-Fenster", () => {
    const props = renderChart(series([]));
    expect(props.series[0].data).toEqual([]);
    expect(props.options?.xaxis?.min).toBeUndefined();
    expect(props.options?.xaxis?.max).toBeUndefined();
    expect(props.options?.noData?.text).toBe("Keine Meldungen in den letzten 24 Stunden.");
  });

  it("kennzeichnet einen einzelnen Bericht mit einem sichtbaren Marker", () => {
    const props = renderChart(series(hours(1, () => 1.7), FROM));
    expect(props.series[0].data).toHaveLength(1);
    expect(props.options?.markers?.size).toBe(0);
    expect(props.options?.stroke?.width).toBe(0);
    expect(props.options?.markers?.hover?.size).toBeUndefined();
    expect(props.options?.markers?.hover?.sizeOffset).toBe(3);
    expect(props.options?.markers?.discrete).toEqual([
      { seriesIndex: 0, dataPointIndex: 0, size: 3, fillColor: "#4ADE80", strokeColor: "#4ADE80" },
    ]);
  });

  it("markiert den technischen Endpunkt einer Einzelmeldung nicht als zweiten Bericht", () => {
    const props = renderChart(series(
      hours(1, () => 1.7),
      new Date(Date.parse(FROM) + 30 * 60_000).toISOString(),
    ));
    expect(props.series[0].data).toHaveLength(2);
    expect(props.options?.markers?.size).toBe(0);
    expect(props.options?.markers?.discrete).toEqual([
      { seriesIndex: 0, dataPointIndex: 0, size: 3, fillColor: "#4ADE80", strokeColor: "#4ADE80" },
    ]);
    expect(props.options?.stroke?.width).toBe(2);
    expect(props.options?.markers?.hover?.size).toBeUndefined();
    expect(props.options?.markers?.hover?.sizeOffset).toBe(3);
  });

  it("markiert bei mehreren Berichten nur den wirklich isolierten Datenpunkt", () => {
    const values = [1.6, 1.7, null, 1.8, null];
    const props = renderChart(series(
      hours(values.length, (index) => values[index] ?? null),
      new Date(Date.parse(FROM) + 4.5 * 3_600_000).toISOString(),
    ));
    expect(props.options?.markers?.discrete).toEqual([
      { seriesIndex: 0, dataPointIndex: 3, size: 3, fillColor: "#4ADE80", strokeColor: "#4ADE80" },
    ]);
  });

  it("meldet unlesbare Zeitangaben als Darstellungsfehler statt als fehlende Preise", () => {
    const props = renderChart({
      day: "2026-12-17",
      hours: [{ hour: "kaputt", date: "kein-datum", value: 1.7 }],
    });
    expect(props.series[0].data).toEqual([]);
    expect(props.options?.noData?.text).toBe("Preisverlauf gerade nicht darstellbar.");
  });

  it("unterscheidet ungültige Zeitangaben auch bei lauter null-Preisen vom Leerzustand", () => {
    const props = renderChart({
      day: "2026-12-17",
      hours: [{ hour: "03", date: "2026-02-31", value: null }],
    });
    expect(props.series[0].data).toEqual([]);
    expect(props.options?.noData?.text).toBe("Preisverlauf gerade nicht darstellbar.");
  });

  it("zeigt an der Fehlergrenze einen sichtbaren ehrlichen Fehlertext", () => {
    const boundary = new PriceChartBoundary({ children: <span /> });
    boundary.state = { failed: true };
    const html = renderToStaticMarkup(boundary.render());
    expect(html).toContain("Preisverlauf gerade nicht darstellbar.");
    expect(html).toContain('role="img"');
  });
});

describe("Übersichtsgraph folgt immer der günstigsten Station", () => {
  const cheapStation = {
    station_id: "s-cheap",
    name: "Günstige Tankstelle",
    price: 1.699,
    status: "open",
    fresh: true,
    observed_at: "2026-12-21T07:55:00+01:00",
    maps_url: null,
    age_minutes: 5,
    last_seen_ts: "2026-12-21T07:55:00+01:00",
    rank_group: "fresh",
  };
  const pricyStation = {
    station_id: "s-pricy",
    name: "Teure Tankstelle",
    price: 1.799,
    status: "open",
    fresh: true,
    observed_at: "2026-12-21T07:50:00+01:00",
    maps_url: null,
    age_minutes: 10,
    last_seen_ts: "2026-12-21T07:50:00+01:00",
    rank_group: "fresh",
  };

  let root: Root | null = null;
  let host: HTMLDivElement | null = null;
  let fetchCalls: Array<{ path: string; params: URLSearchParams }> = [];

  function jsonResponse(body: unknown, ok = true): Response {
    return { ok, json: async () => body } as Response;
  }

  function seriesStations(): Array<string | null> {
    return fetchCalls
      .filter((call) => call.path.endsWith("/series"))
      .map((call) => call.params.get("station"));
  }

  /**
   * Mehrere Runden: Jede Runde lässt die in der vorigen Runde gestarteten
   * `piGet`-Promises innerhalb des Act-Fensters auflösen und die daraus
   * folgenden State-Updates/effects zu Ende laufen.
   */
  async function settle(): Promise<void> {
    for (let round = 0; round < 3; round += 1) {
      await act(async () => {
        await new Promise((resolve) => window.setTimeout(resolve, 0));
      });
    }
  }

  async function clickNav(label: string): Promise<void> {
    const nav = host!.querySelector('nav[aria-label="Lesemodus"]');
    const button = Array.from(nav?.querySelectorAll("button") ?? []).find(
      (item) => item.textContent === label,
    );
    expect(button, `Navigationsknopf „${label}“ fehlt`).toBeTruthy();
    await act(async () => button!.click());
    await settle();
  }

  function graphCaption(): string | undefined {
    return Array.from(host!.querySelectorAll("p"))
      .find((p) => p.textContent?.includes("Gemeldete Preise, keine Bewertung"))
      ?.textContent;
  }

  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
      .IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean })
      .IS_REACT_ACT_ENVIRONMENT;
  });

  beforeEach(() => {
    localStorage.clear();
    fetchCalls = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: unknown) => {
        const url = new URL(String(input), "http://pi.test");
        fetchCalls.push({
          path: url.pathname,
          params: new URLSearchParams(url.searchParams),
        });
        if (url.pathname.endsWith("/health")) {
          return jsonResponse({
            nas: { online: false, configured: false, state: "offline" },
            city_options: [
              { value: "Frankfurt", label: "Frankfurt" },
              { value: "Gütersloh", label: "Gütersloh" },
            ],
            prices: { fetched_at: "2026-12-21T07:55:00+01:00" },
          });
        }
        if (url.pathname.endsWith("/stations")) {
          // Bewusst teuer zuerst: Die Reihenfolge der Antwort darf nicht über
          // die günstigste Station entscheiden.
          return jsonResponse({ stations: [pricyStation, cheapStation] });
        }
        if (url.pathname.endsWith("/forecasts")) {
          return jsonResponse({
            forecasts: [],
            generated_at: null,
            available: false,
          });
        }
        if (url.pathname.endsWith("/series")) {
          return jsonResponse(series(hours()));
        }
        return jsonResponse({}, false);
      }),
    );
  });

  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it("zeigt den Graphen der günstigsten Station, auch wenn eine andere gewählt ist", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<ReadEdition />));
    await settle();

    // Ohne Auswahl zeigt die Übersicht die günstigste frische Station —
    // unabhängig von der Reihenfolge der Stations-Antwort.
    expect(graphCaption()).toContain("Günstige Tankstelle");
    expect(seriesStations()).toContain("s-cheap");

    await clickNav("Stationen");
    const row = Array.from(host.querySelectorAll("li button")).find((button) =>
      button.textContent?.includes("Teure Tankstelle"),
    );
    expect(row, "Zeile der teuren Station fehlt").toBeTruthy();
    await act(async () => row!.click());
    await settle();
    // Der Detail-Sheet folgt der Auswahl — das bleibt unbestritten.
    expect(seriesStations()).toContain("s-pricy");

    await clickNav("Übersicht");

    // Der Übersichtsgraph bleibt bei der günstigsten Station; die in der
    // Stationen-Ansicht gewählte Station ändert ihn nicht (vorher
    // `selected ?? cheapest` → der Graph wechselte zur teuren Station).
    expect(graphCaption()).toContain("Günstige Tankstelle");
    expect(graphCaption()).not.toContain("Teure Tankstelle");
    // Genau eine series-Anfrage für die gewählte Station (vom Detail-Sheet);
    // der Graph fordelt sie nicht zusätzlich an. Vorher waren es zwei.
    expect(seriesStations().filter((id) => id === "s-pricy")).toHaveLength(1);
    expect(
      seriesStations().filter((id) => id === "s-cheap").length,
    ).toBeGreaterThanOrEqual(2);
  });
});
