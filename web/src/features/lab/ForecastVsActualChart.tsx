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
    return (raw ?? [])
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
    // P0 (IST-Preise): Nach einem Stationswechsel liefert die Seite die
    // Serie der **neuen** Station erst im nächsten Request. Der alte Stand
    // wird nicht weitergezeichnet — sonst sähe man die Ist-Kurve der alten
    // Station unter dem Prognosekopf der neuen (Preis stimmt nicht, Verlauf
    // „steht“ scheinbar still). Eine Antwort ohne Identität gilt als
    // zugehörig (ältere Server, Lab-Direktaufrufe); mit Identität muss sie
    // zur gewählten Station passen.
    if (
      selectedStationId &&
      typeof observedSeries?.station_id === "string" &&
      observedSeries.station_id &&
      observedSeries.station_id !== selectedStationId
    ) {
      return [];
    }
    return mapHistoryPoints(observedSeries?.points, hours);
  }, [observedSeries, horizon, selectedStationId]);

  const observedStats = useMemo(() => computeHistoryStats(observedPoints), [observedPoints]);

  const forecastMin = useMemo(() => {
    const medians = points
      .map((p) => p.q50)
      .filter((v): v is number => v != null && Number.isFinite(v));
    return medians.length ? Math.min(...medians) : null;
  }, [points]);

  const chartModel = useMemo(() => {
    const list: Array<{
      name: string;
      type?: string;
      data: Array<{ x: number; y: number | null | [number, number] }>;
    }> = [];
    const colors: string[] = [];
    const widths: number[] = [];
    const dashes: number[] = [];
    const fillOpacity: number[] = [];

    const bandData = points
      .filter((p): p is typeof p & { q025: number; q975: number } => p.q025 != null && p.q975 != null)
      .map((p) => ({ x: p.x, y: [p.q025, p.q975] as [number, number] }));
    if (bandData.length > 0) {
      list.push({ name: "95-%-Band", type: "rangeArea", data: bandData });
      colors.push(M3_CHART_COLORS.neutral);
      widths.push(0);
      dashes.push(0);
      fillOpacity.push(0.18);
    }

    const inlineActual = points
      .filter((p): p is typeof p & { actual: number } => p.actual != null)
      .map((p) => ({ x: p.x, y: p.actual as number | null }));
    // Keep historical observations even when forecasts contain inline actuals.
    // A measured history value wins over an inline value at the same instant.
    const actualByTime = new Map(inlineActual.map((p) => [p.x, p.y]));
    for (const p of observedPoints) {
      if (p.y != null || !actualByTime.has(p.x)) actualByTime.set(p.x, p.y);
    }
    const actualData = Array.from(actualByTime, ([x, y]) => ({ x, y }))
      .sort((a, b) => a.x - b.x);
    if (actualData.length > 0) {
      list.push({ name: "Ist-Preis", type: "line", data: actualData });
      colors.push(M3_CHART_COLORS.go);
      widths.push(2);
      dashes.push(0);
      fillOpacity.push(1);
    }

    const medianData = points.map((p) => ({ x: p.x, y: p.q50 }));
    if (medianData.some((p) => p.y != null)) {
      // Zuletzt = oben: die blaue Median-Linie bleibt über Band und Ist-Linie
      // sichtbar, auch wenn die Kurven deckungsgleich laufen (gestrichelt + dicker).
      list.push({ name: "Prognose (Median)", type: "line", data: medianData });
      colors.push(M3_CHART_COLORS.wait);
      widths.push(3);
      dashes.push(5);
      fillOpacity.push(1);
    }

    return { list, colors, widths, dashes, fillOpacity, medianData };
  }, [points, observedPoints]);

  const chartSeries = chartModel.list;

  const yBounds = useMemo(() => {
    const vals: Array<number | null> = [];
    for (const s of chartSeries) {
      for (const pt of s.data) {
        if (Array.isArray(pt.y)) {
          vals.push(pt.y[0], pt.y[1]);
        } else {
          vals.push(pt.y);
        }
      }
    }
    return computeDynamicYBounds(vals, 0.015);
  }, [chartSeries]);

  const originMs = forecast?.origin ? Date.parse(forecast.origin) : Number.NaN;

  const options = useMemo<ApexOptions>(() => {
    const forecastIndex = chartSeries.findIndex((s) => s.name === "Prognose (Median)");
    const originPointIndex = chartModel.medianData.reduce((best, pt, idx) => {
      if (pt.y == null) return best;
      if (best < 0 || (Number.isFinite(originMs) &&
        Math.abs(pt.x - originMs) < Math.abs(chartModel.medianData[best].x - originMs))) return idx;
      return best;
    }, -1);
    const originY =
      forecastIndex >= 0 && chartModel.medianData[originPointIndex]
        ? chartModel.medianData[originPointIndex].y
        : null;

    return {
      chart: {
        id: "lab-forecast-vs-actual",
        type: "line",
        toolbar: { show: false },
        parentHeightOffset: 0,
        dropShadow: {
          enabled: forecastIndex >= 0,
          enabledOnSeries: forecastIndex >= 0 ? [forecastIndex] : [],
          color: M3_CHART_COLORS.bg,
          top: 0,
          left: 0,
          blur: 2,
          opacity: 0.85,
        },
      },
      grid: {
        padding: { top: 8, right: 10, bottom: 4, left: 6 },
      },
      colors: chartModel.colors,
      stroke: {
        curve: "smooth",
        width: chartModel.widths,
        dashArray: chartModel.dashes,
      },
      fill: {
        type: chartSeries.map((s) => (s.type === "rangeArea" ? "solid" : "solid")),
        opacity: chartModel.fillOpacity,
      },
      markers: {
        size: chartSeries.map(() => 0),
        hover: { size: 4 },
        discrete:
          forecastIndex >= 0 && originPointIndex >= 0
            ? [
                {
                  seriesIndex: forecastIndex,
                  dataPointIndex: originPointIndex,
                  size: 5,
                  fillColor: M3_CHART_COLORS.wait,
                  strokeColor: M3_CHART_COLORS.surfaceHigh,
                  strokeWidth: 2,
                },
              ]
            : [],
      },
      annotations: {
        xaxis: Number.isFinite(originMs)
          ? [
              {
                x: originMs,
                borderColor: M3_CHART_COLORS.wait,
                strokeDashArray: 4,
                label: {
                  text: "Prognosestart",
                  style: {
                    color: M3_CHART_COLORS.wait,
                    background: M3_CHART_COLORS.surfaceHigh,
                    fontSize: "10px",
                  },
                },
              },
            ]
          : [],
        points:
          Number.isFinite(originMs) && typeof originY === "number"
            ? [
                {
                  x: originMs,
                  y: originY,
                  marker: {
                    size: 5,
                    fillColor: M3_CHART_COLORS.wait,
                    strokeColor: M3_CHART_COLORS.surfaceHigh,
                    strokeWidth: 2,
                  },
                },
              ]
            : [],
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
    };
  }, [horizon, yBounds.min, yBounds.max, originMs, chartSeries, chartModel]);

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
      {observedPoints.length === 0 && (
        <p className="muted-line lab-chart-empty" data-testid="lab-observed-empty">
          {observedSeries?.error_code
            ? `Ist-Preis für diese Station nicht lesbar — Code: ${observedSeries.error_code}.`
            : selectedStationId && observedSeries?.station_id &&
                observedSeries.station_id !== selectedStationId
              ? "Ist-Preis der gewählten Station wird geladen; die Kurve der vorigen Station bleibt ausgeblendet."
              : "Für diese Station liegen im Fenster keine Ist-Messungen vor."}
        </p>
      )}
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
      <p className="muted-line">
        Ist-Preise sind echte Messungen je Station; Lücken über 16 h bleiben als
        Unterbrechung sichtbar und werden nicht überbrückt.
      </p>
    </M3Card>
  );
}
