// @vitest-environment happy-dom
import { renderToStaticMarkup } from "react-dom/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { M3ApexChartProps } from "../components/charts";
import { compressNight } from "../components/charts/nightCompression";
import {
  PriceChartBoundary,
  PriceSparkline,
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
