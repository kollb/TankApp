import { useEffect, useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import { api, withQuery } from "../../api/client";
import type {
  DecisionWindow,
  ForecastPoint,
  ForecastResponse,
  OverviewResponse,
  SeriesResponse,
} from "../../api/types";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { useAppContext } from "../../state/AppContext";
import { clockLabel, euroPerLiter } from "../../utils/format";

type Horizon = "today" | "3d" | "7d";

const HORIZON_OPTIONS: Array<{ value: Horizon; label: string }> = [
  { value: "today", label: "Heute" },
  { value: "3d", label: "3 Tage" },
  { value: "7d", label: "7 Tage" },
];

export interface PriceHistoryChartProps {
  overview: OverviewResponse | null;
  loading?: boolean;
}

function buildForecastWindowPoints(
  windows: DecisionWindow[] | undefined,
  horizon: Horizon,
): Array<{ x: number; y: number }> {
  if (!windows?.length) return [];
  const limitMs =
    horizon === "today"
      ? 24 * 3600_000
      : horizon === "3d"
        ? 3 * 24 * 3600_000
        : 7 * 24 * 3600_000;
  const now = Date.now();
  return windows
    .map((w) => {
      const t = Date.parse(w.start);
      if (!Number.isFinite(t) || w.expected_price == null || !Number.isFinite(w.expected_price)) {
        return null;
      }
      if (t - now > limitMs) return null;
      return { x: t, y: w.expected_price };
    })
    .filter((pt): pt is { x: number; y: number } => pt !== null)
    .sort((a, b) => a.x - b.x);
}

function sliceHorizonPoints(
  points: ForecastPoint[] | undefined,
  hours: number,
): ForecastPoint[] {
  if (!points?.length) return [];
  const firstTs = Date.parse(points[0].timestamp);
  if (!Number.isFinite(firstTs)) return points;
  const cutoff = firstTs + hours * 3600_000;
  return points.filter((pt) => {
    const t = Date.parse(pt.timestamp);
    return Number.isFinite(t) && t <= cutoff;
  });
}

function downsample<T>(items: T[], maxPoints = 120): T[] {
  if (items.length <= maxPoints) return items;
  const step = Math.ceil(items.length / maxPoints);
  return items.filter((_, idx) => idx % step === 0 || idx === items.length - 1);
}

export function PriceHistoryChart({ overview, loading = false }: PriceHistoryChartProps) {
  const { city, fuel } = useAppContext();
  const [horizon, setHorizon] = useState<Horizon>("today");
  const [extendedSeries, setExtendedSeries] = useState<SeriesResponse | null>(null);
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);

  const stationId = overview?.decide?.primary?.station?.id;
  const stationCity = overview?.decide?.primary?.station?.city ?? city;

  useEffect(() => {
    if (!stationId || !stationCity) {
      setForecast(null);
      return;
    }
    const controller = new AbortController();
    api
      .get<ForecastResponse>(
        withQuery("forecast", { city: stationCity, station_id: stationId, fuel }),
        controller.signal,
      )
      .then((res) => {
        if (!controller.signal.aborted && Array.isArray(res?.points)) {
          setForecast(res);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setForecast(null);
      });
    return () => controller.abort();
  }, [stationId, stationCity, fuel]);

  useEffect(() => {
    if (horizon === "today" || !stationId || !stationCity) {
      setExtendedSeries(null);
      return;
    }
    const controller = new AbortController();
    const hours = horizon === "3d" ? 72 : 168;
    api
      .get<SeriesResponse>(
        withQuery("series", { city: stationCity, station_id: stationId, fuel, hours }),
        controller.signal,
      )
      .then((res) => {
        if (!controller.signal.aborted && Array.isArray(res?.points)) {
          setExtendedSeries(res);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setExtendedSeries(null);
      });
    return () => controller.abort();
  }, [horizon, stationId, stationCity, fuel]);

  const activeActualPoints = useMemo(() => {
    const raw =
      horizon !== "today" && extendedSeries?.points?.length
        ? extendedSeries.points
        : overview?.day?.points ?? [];
    return raw
      .map((pt) => ({
        x: Date.parse(pt.timestamp),
        y: pt.price,
        timestamp: pt.timestamp,
      }))
      .filter(
        (pt): pt is { x: number; y: number; timestamp: string } =>
          Number.isFinite(pt.x) && pt.y != null && Number.isFinite(pt.y),
      )
      .sort((a, b) => a.x - b.x);
  }, [horizon, extendedSeries, overview?.day?.points]);

  const { forecastMedian, forecastBand } = useMemo(() => {
    const rawForecast =
      horizon === "today"
        ? forecast?.points
        : horizon === "3d"
          ? forecast?.points_3d?.length
            ? forecast.points_3d
            : sliceHorizonPoints(forecast?.points_7d, 72)
          : forecast?.points_7d;

    const sampled = downsample(rawForecast ?? []);
    const median = sampled
      .map((pt) => {
        const x = Date.parse(pt.timestamp);
        return Number.isFinite(x) && pt.q50 != null && Number.isFinite(pt.q50)
          ? { x, y: pt.q50 }
          : null;
      })
      .filter((pt): pt is { x: number; y: number } => pt !== null);

    const band = sampled
      .map((pt) => {
        const x = Date.parse(pt.timestamp);
        if (
          !Number.isFinite(x) ||
          pt.q025 == null ||
          pt.q975 == null ||
          !Number.isFinite(pt.q025) ||
          !Number.isFinite(pt.q975)
        ) {
          return null;
        }
        return { x, y: [pt.q025, pt.q975] as [number, number] };
      })
      .filter((pt): pt is { x: number; y: [number, number] } => pt !== null);

    if (median.length > 0) {
      return { forecastMedian: median, forecastBand: band };
    }

    const src =
      horizon === "today"
        ? overview?.decide?.windows_today ?? overview?.decide?.windows_week
        : overview?.decide?.windows_week ?? overview?.decide?.windows_today;
    return {
      forecastMedian: buildForecastWindowPoints(src, horizon),
      forecastBand: [] as Array<{ x: number; y: [number, number] }>,
    };
  }, [forecast, horizon, overview?.decide?.windows_today, overview?.decide?.windows_week]);

  const stats = useMemo(() => {
    if (!activeActualPoints.length) {
      return {
        min: null as number | null,
        minPt: null as { x: number; y: number } | null,
        median: null as number | null,
        current: null as number | null,
      };
    }
    let minPt = activeActualPoints[0];
    for (const pt of activeActualPoints) {
      if (pt.y < minPt.y) minPt = pt;
    }
    const sorted = activeActualPoints.map((p) => p.y).sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    const median =
      sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
    const current = activeActualPoints[activeActualPoints.length - 1]?.y ?? null;
    return { min: minPt.y, minPt, median, current };
  }, [activeActualPoints]);

  const series = useMemo(() => {
    const list: Array<{
      name: string;
      type?: string;
      data: Array<{ x: number; y: number | [number, number] }>;
    }> = [];
    if (forecastBand.length > 0) {
      list.push({
        name: "95-%-Band",
        type: "rangeArea",
        data: forecastBand,
      });
    }
    list.push({
      name: "Ist-Preis",
      type: "area",
      data: activeActualPoints.map((p) => ({ x: p.x, y: p.y })),
    });
    if (forecastMedian.length > 0) {
      list.push({
        name: "Prognose",
        type: "line",
        data: forecastMedian,
      });
    }
    return list;
  }, [activeActualPoints, forecastMedian, forecastBand]);

  const yBounds = useMemo(() => {
    const values: number[] = [];
    for (const pt of activeActualPoints) values.push(pt.y);
    for (const pt of forecastMedian) values.push(pt.y);
    for (const pt of forecastBand) {
      values.push(pt.y[0], pt.y[1]);
    }
    if (stats.median != null && Number.isFinite(stats.median)) {
      values.push(stats.median);
    }
    if (!values.length) return { min: undefined, max: undefined };
    const rawMin = Math.min(...values);
    const rawMax = Math.max(...values);
    const span = Math.max(rawMax - rawMin, 0.02);
    const pad = Math.max(span * 0.16, 0.012);
    return {
      min: Math.floor((rawMin - pad) * 100) / 100,
      max: Math.ceil((rawMax + pad) * 100) / 100,
    };
  }, [activeActualPoints, forecastMedian, forecastBand, stats.median]);

  const options = useMemo<ApexOptions>(() => {
    const recWindow = overview?.decide?.primary?.recommended_window;
    const recStart = recWindow?.start ? Date.parse(recWindow.start) : NaN;
    const recEnd = recWindow?.end ? Date.parse(recWindow.end) : NaN;

    const noonToday = new Date();
    noonToday.setHours(12, 0, 0, 0);
    const noonMs = noonToday.getTime();

    const xaxisAnnotations: NonNullable<ApexOptions["annotations"]>["xaxis"] = [];
    if (Number.isFinite(noonMs) && activeActualPoints.length > 0) {
      const firstX = activeActualPoints[0].x;
      const lastX = Math.max(
        activeActualPoints[activeActualPoints.length - 1].x,
        forecastMedian[forecastMedian.length - 1]?.x ?? 0,
      );
      if (noonMs >= firstX && noonMs <= lastX) {
        xaxisAnnotations.push({
          x: noonMs,
          borderColor: M3_CHART_COLORS.border,
          strokeDashArray: 4,
          label: {
            text: "12:00 Regel",
            orientation: "horizontal",
            position: "bottom",
            offsetY: -6,
            borderColor: M3_CHART_COLORS.border,
            style: {
              color: M3_CHART_COLORS.textSecondary,
              background: M3_CHART_COLORS.surfaceHigh,
              fontSize: "10px",
            },
          },
        });
      }
    }
    if (Number.isFinite(recStart) && Number.isFinite(recEnd) && recEnd > recStart) {
      xaxisAnnotations.push({
        x: recStart,
        x2: recEnd,
        fillColor: M3_CHART_COLORS.go,
        opacity: 0.14,
        borderColor: M3_CHART_COLORS.go,
        label: {
          text: "Empf. Fenster",
          orientation: "horizontal",
          position: "top",
          offsetY: 4,
          borderColor: M3_CHART_COLORS.go,
          style: {
            color: M3_CHART_COLORS.go,
            background: M3_CHART_COLORS.goContainer,
            fontSize: "10px",
          },
        },
      });
    }

    const yaxisAnnotations: NonNullable<ApexOptions["annotations"]>["yaxis"] = [];
    if (stats.median != null) {
      yaxisAnnotations.push({
        y: stats.median,
        borderColor: M3_CHART_COLORS.neutral,
        strokeDashArray: 4,
        label: {
          text: `Median ${euroPerLiter(stats.median)}`,
          position: "left",
          textAnchor: "start",
          offsetX: 6,
          offsetY: -4,
          borderColor: M3_CHART_COLORS.border,
          style: {
            color: M3_CHART_COLORS.textSecondary,
            background: M3_CHART_COLORS.surfaceHigh,
            fontSize: "10px",
          },
        },
      });
    }

    const pointAnnotations: NonNullable<ApexOptions["annotations"]>["points"] = [];
    if (stats.minPt) {
      pointAnnotations.push({
        x: stats.minPt.x,
        y: stats.minPt.y,
        marker: {
          size: 5,
          fillColor: M3_CHART_COLORS.go,
          strokeColor: M3_CHART_COLORS.surface,
          strokeWidth: 2,
        },
        label: {
          text: `Tief ${euroPerLiter(stats.minPt.y)}`,
          offsetY: -12,
          borderColor: M3_CHART_COLORS.go,
          style: {
            color: M3_CHART_COLORS.go,
            background: M3_CHART_COLORS.goContainer,
            fontSize: "10px",
          },
        },
      });
    }

    const hasBand = forecastBand.length > 0;
    const colors = hasBand
      ? [M3_CHART_COLORS.go, M3_CHART_COLORS.wait, M3_CHART_COLORS.go]
      : [M3_CHART_COLORS.wait, M3_CHART_COLORS.go];
    const strokeWidths = hasBand ? [0, 2.5, 2] : [2.5, 2];
    const dashArray = hasBand ? [0, 0, 5] : [0, 5];
    const fillOpacity = hasBand ? [0.14, 0.22, 1] : [0.22, 1];
    const fillTypes = hasBand
      ? (["solid", "gradient", "solid"] as const)
      : (["gradient", "solid"] as const);

    return {
      chart: {
        id: "overview-price-history",
        type: hasBand ? "rangeArea" : "area",
        toolbar: { show: false },
        parentHeightOffset: 0,
      },
      grid: {
        padding: {
          top: 14,
          right: 12,
          bottom: 6,
          left: 8,
        },
      },
      colors,
      stroke: {
        curve: "smooth",
        width: strokeWidths,
        dashArray,
      },
      fill: {
        type: [...fillTypes],
        opacity: fillOpacity,
        gradient: {
          shadeIntensity: 1,
          opacityFrom: 0.28,
          opacityTo: 0.02,
          stops: [0, 95, 100],
        },
      },
      xaxis: {
        type: "datetime",
        labels: {
          datetimeUTC: false,
          format: horizon === "today" ? "HH:mm" : "dd.MM HH:mm",
        },
      },
      yaxis: {
        min: yBounds.min,
        max: yBounds.max,
        tickAmount: 5,
        forceNiceScale: false,
        labels: {
          formatter: (val: number) => euroPerLiter(val),
        },
      },
      tooltip: {
        x: {
          format: "dd.MM. HH:mm",
        },
        y: {
          formatter: (val: number) => euroPerLiter(val),
        },
      },
      annotations: {
        xaxis: xaxisAnnotations,
        yaxis: yaxisAnnotations,
        points: pointAnnotations,
      },
      legend: {
        show: false,
      },
    };
  }, [
    overview?.decide?.primary?.recommended_window,
    activeActualPoints,
    forecastMedian,
    forecastBand.length,
    stats,
    horizon,
    yBounds.min,
    yBounds.max,
  ]);

  const count = activeActualPoints.length;

  return (
    <M3Card
      eyebrow="Preisverlauf"
      title="Tages- & Horizontverlauf"
      subtitle={`${count} Messpunkte`}
      actions={
        <SegmentedButton
          options={HORIZON_OPTIONS}
          value={horizon}
          onChange={setHorizon}
          ariaLabel="Zeitraum wählen"
          size="sm"
        />
      }
      className="day-curve-card"
    >
      <div className="price-chart-body">
        {count > 0 || forecastMedian.length > 0 ? (
          <>
            <ApexChart
              type={forecastBand.length > 0 ? "rangeArea" : "area"}
              series={series}
              options={options}
              height={260}
              className="price-curve"
              ariaLabel={`Preisverlauf mit ${count} Messpunkten`}
            />
            <div className="chart-legend">
              <span className="legend-series">
                <i className="legend-swatch legend-swatch-actual" aria-hidden="true" />
                Ist-Preis <b className="numeric">{euroPerLiter(stats.current)}</b>
              </span>
              <span>
                Tief <b className="numeric">{euroPerLiter(stats.min)}</b>
              </span>
              <span>
                Median <b className="numeric">{euroPerLiter(stats.median)}</b>
              </span>
              {forecastMedian.length > 0 && (
                <span className="legend-series">
                  <i className="legend-swatch legend-swatch-forecast" aria-hidden="true" />
                  Prognose <b className="numeric">{euroPerLiter(forecastMedian.at(-1)?.y)}</b>
                </span>
              )}
              {forecastBand.length > 0 && (
                <span className="legend-series">
                  <i className="legend-swatch legend-swatch-band" aria-hidden="true" />
                  95-%-Band
                </span>
              )}
              <span>
                Stand <b className="numeric">{clockLabel(activeActualPoints.at(-1)?.timestamp)}</b>
              </span>
            </div>
          </>
        ) : loading && !overview ? (
          <div className="empty-state price-curve-empty" aria-busy="true">
            Preisverlauf wird geladen …
          </div>
        ) : (
          <div className="empty-state price-curve-empty">Noch kein Tagesverlauf vorhanden.</div>
        )}
      </div>
    </M3Card>
  );
}
