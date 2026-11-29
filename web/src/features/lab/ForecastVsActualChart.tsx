import { useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import type { ForecastPoint, ForecastResponse, SeriesResponse, Station } from "../../api/types";
import {
  ApexChart,
  computeDynamicYBounds,
  computeHistoryStats,
  M3_CHART_COLORS,
  mapHistoryPoints,
} from "../../components/charts";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { euroPerLiter } from "../../utils/format";

type Horizon = "24h" | "3d" | "7d";

const HORIZON_OPTIONS: Array<{ value: Horizon; label: string }> = [
  { value: "24h", label: "24h" },
  { value: "3d", label: "3 Tage" },
  { value: "7d", label: "7 Tage" },
];

export interface ForecastVsActualChartProps {
  forecast: ForecastResponse | null;
  series?: SeriesResponse | null;
  stations?: Station[];
  selectedStationId?: string;
  onSelectStation?: (stationId: string) => void;
}

function sliceHorizon(points: ForecastPoint[] | undefined, hours: number, origin?: string | null): ForecastPoint[] {
  if (!points?.length) return [];
  const start = origin ? Date.parse(origin) : Date.parse(points[0].timestamp);
  if (!Number.isFinite(start)) return points;
  const limit = start + hours * 3600_000;
  return points.filter((pt) => {
    const t = Date.parse(pt.timestamp);
    return Number.isFinite(t) && t <= limit;
  });
}

function downsample<T>(items: T[], maxPoints = 96): T[] {
  if (items.length <= maxPoints) return items;
  const step = Math.ceil(items.length / maxPoints);
  return items.filter((_, idx) => idx % step === 0 || idx === items.length - 1);
}

export function ForecastVsActualChart({
  forecast,
  series: observedSeries,
  stations = [],
  selectedStationId = "",
  onSelectStation,
}: ForecastVsActualChartProps) {
  const [horizon, setHorizon] = useState<Horizon>("24h");

  const points = useMemo(() => {
    const raw =
      horizon === "3d"
        ? (forecast?.points_3d?.length ? forecast.points_3d : sliceHorizon(forecast?.points_7d, 72, forecast?.origin))
        : horizon === "7d"
          ? forecast?.points_7d
          : sliceHorizon(forecast?.points, 24, forecast?.origin);
    return downsample(raw ?? [])
      .map((pt) => {
        const x = Date.parse(pt.timestamp);
        if (!Number.isFinite(x)) return null;
        return {
          x,
          q50: typeof pt.q50 === "number" && Number.isFinite(pt.q50) ? pt.q50 : null,
          q025: typeof pt.q025 === "number" && Number.isFinite(pt.q025) ? pt.q025 : null,
          q975: typeof pt.q975 === "number" && Number.isFinite(pt.q975) ? pt.q975 : null,
          actual:
            typeof (pt as unknown as { actual?: unknown }).actual === "number" &&
            Number.isFinite((pt as unknown as { actual: number }).actual)
              ? (pt as unknown as { actual: number }).actual
              : null,
        };
      })
      .filter((pt): pt is NonNullable<typeof pt> => pt !== null);
  }, [forecast, horizon]);

  const observedPoints = useMemo(() => {
    const hours = horizon === "24h" ? 24 : horizon === "3d" ? 72 : 168;
    return mapHistoryPoints(observedSeries?.points, hours);
  }, [observedSeries, horizon]);

  const observedStats = useMemo(() => computeHistoryStats(observedPoints), [observedPoints]);

  const forecastMin = useMemo(() => {
    const medians = points
      .map((p) => p.q50)
      .filter((v): v is number => v != null && Number.isFinite(v));
    return medians.length ? Math.min(...medians) : null;
  }, [points]);

  const chartSeries = useMemo(() => {
    const list: Array<{ name: string; type?: string; data: Array<{ x: number; y: number | null }> }> = [];
    const medianData = points
      .filter((p): p is typeof p & { q50: number } => p.q50 != null)
      .map((p) => ({ x: p.x, y: p.q50 }));
    if (medianData.length > 0) {
      list.push({ name: "Prognose (Median)", type: "line", data: medianData });
    }
    const upperData = points
      .filter((p): p is typeof p & { q975: number } => p.q975 != null)
      .map((p) => ({ x: p.x, y: p.q975 }));
    if (upperData.length > 0) {
      list.push({ name: "Q97,5 (95-%-Band)", type: "line", data: upperData });
    }
    const lowerData = points
      .filter((p): p is typeof p & { q025: number } => p.q025 != null)
      .map((p) => ({ x: p.x, y: p.q025 }));
    if (lowerData.length > 0) {
      list.push({ name: "Q2,5 (95-%-Band)", type: "line", data: lowerData });
    }
    const inlineActual = points
      .filter((p): p is typeof p & { actual: number } => p.actual != null)
      .map((p) => ({ x: p.x, y: p.actual }));
    const actualData =
      inlineActual.length > 0
        ? inlineActual
        : observedPoints.map((p) => ({ x: p.x, y: p.y }));
    if (actualData.length > 0) {
      list.push({ name: "Ist-Preis", type: "line", data: actualData });
    }
    return list;
  }, [points, observedPoints]);

  const yBounds = useMemo(() => {
    const vals: Array<number | null> = [];
    for (const s of chartSeries) {
      for (const pt of s.data) {
        vals.push(pt.y);
      }
    }
    return computeDynamicYBounds(vals, 0.015);
  }, [chartSeries]);

  const options = useMemo<ApexOptions>(
    () => ({
      chart: {
        id: "lab-forecast-vs-actual",
        type: "line",
        toolbar: { show: false },
        parentHeightOffset: 0,
      },
      grid: {
        padding: { top: 8, right: 10, bottom: 4, left: 6 },
      },
      colors: [M3_CHART_COLORS.wait, M3_CHART_COLORS.neutral, M3_CHART_COLORS.neutral, M3_CHART_COLORS.go],
      stroke: {
        curve: "smooth",
        width: [2.5, 1, 1, 2.5],
        dashArray: [0, 4, 4, 0],
      },
      annotations: {
        xaxis: forecast?.origin && Number.isFinite(Date.parse(forecast.origin)) ? [{
          x: Date.parse(forecast.origin),
          borderColor: M3_CHART_COLORS.wait,
          strokeDashArray: 4,
          label: { text: "Prognosestart", style: { color: M3_CHART_COLORS.wait, background: M3_CHART_COLORS.surfaceHigh, fontSize: "10px" } },
        }] : [],
      },
      xaxis: {
        type: "datetime",
        labels: {
          datetimeUTC: false,
          format: horizon === "24h" ? "HH:mm" : "dd.MM HH:mm",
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
        x: { format: "dd.MM. HH:mm" },
        y: { formatter: (val: number) => euroPerLiter(val) },
      },
      legend: {
        show: true,
        position: "top",
        horizontalAlign: "right",
      },
    }),
    [horizon, yBounds.min, yBounds.max, forecast?.origin],
  );

  return (
    <M3Card
      eyebrow="Horizont"
      title="Prognose vs. Ist-Preise"
      subtitle={forecast?.station_name || "\u00A0"}
      actions={
        <div className="lab-chart-actions">
          {stations.length > 1 && onSelectStation && (
            <select
              aria-label="Station für Prognose wählen"
              className="lab-station-select"
              value={selectedStationId}
              onChange={(e) => onSelectStation(e.target.value)}
            >
              {stations.map((s) => (
                <option key={s.station_id} value={s.station_id}>
                  {s.name}
                </option>
              ))}
            </select>
          )}
          <SegmentedButton
            options={HORIZON_OPTIONS}
            value={horizon}
            onChange={setHorizon}
            ariaLabel="Blickweite wählen"
            size="sm"
          />
        </div>
      }
    >
      <div className="lab-chart-slot lab-chart-slot-250">
        {chartSeries.length > 0 ? (
          <ApexChart
            type="line"
            series={chartSeries}
            options={options}
            height={250}
            ariaLabel="Prognose vs. Ist-Preise"
          />
        ) : (
          <p className="muted-line lab-chart-empty">Für diesen Horizont keine Prognose verfügbar.</p>
        )}
      </div>
      <div className="chart-legend">
        <span>
          Aktueller Ist-Preis <b className="numeric">{euroPerLiter(observedStats.current)}</b>
        </span>
        <span>
          Zeitraum-Tief <b className="numeric">{euroPerLiter(observedStats.min)}</b>
        </span>
        {forecastMin != null && (
          <span>
            Prognose-Tief <b className="numeric">{euroPerLiter(forecastMin)}</b>
          </span>
        )}
      </div>
      <p className="muted-line">Ist-Werte werden nur bei vorhandenen Messungen gezeigt.</p>
    </M3Card>
  );
}
