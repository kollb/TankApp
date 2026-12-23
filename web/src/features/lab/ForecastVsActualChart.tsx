import { useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import type {
  ForecastPoint,
  ForecastResponse,
  ModelHistoryPointsResponse,
  SeriesResponse,
  Station,
} from "../../api/types";
import {
  ApexChart,
  computeDynamicYBounds,
  computeHistoryStats,
  M3_CHART_COLORS,
  mapHistoryPoints,
} from "../../components/charts";
import { compressNight, expandNight } from "../../components/charts/nightCompression";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { euroPerLiter } from "../../utils/format";

export type Horizon = "24h" | "3d" | "7d";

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
  /** Alt-Kurve aus der Modellstand-Historie (Paket C, 0.90.0). */
  comparison?: ModelHistoryPointsResponse | null;
  /**
   * Horizont steuerbar machen: Das Labor hält ihn, damit die
   * Alt/Neu-Vergleichskennzahl (`model_history/compare?hours=`) auf
   * demselben Fenster rechnet wie das Chart. Ohne Props bleibt die
   * Karte bei ihrem internen Zustand (unverändertes Verhalten).
   */
  horizon?: Horizon;
  onHorizonChange?: (horizon: Horizon) => void;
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

/** Horizontauswahl je Kurvenquelle — identisch für Prognose und Vergleich. */
function horizonRaw(
  horizon: Horizon,
  source: { points?: ForecastPoint[]; points_3d?: ForecastPoint[]; points_7d?: ForecastPoint[] } | null | undefined,
  origin?: string | null,
): ForecastPoint[] | undefined {
  if (horizon === "3d") {
    return source?.points_3d?.length ? source.points_3d : sliceHorizon(source?.points_7d, 72, origin);
  }
  if (horizon === "7d") return source?.points_7d;
  return sliceHorizon(source?.points, 24, origin);
}

/** Local calendar day key in Europe/Berlin (used to keep day boundaries visible). */
const BERLIN_DAY_FORMAT = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Berlin",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

function berlinDay(timestamp: string): string {
  return BERLIN_DAY_FORMAT.format(new Date(timestamp));
}

type QuantilePoint = {
  x: number;
  q50: number | null;
  q025: number | null;
  q975: number | null;
  actual: number | null;
};

function isQuantilePoint(point: QuantilePoint | { x: number; y: null; timestamp: string }): point is QuantilePoint {
  return !("y" in point);
}

/**
 * Insert null breaks at local-day boundaries; never visually bridge overnight.
 * `dayKey` reads the real (uncompressed) timestamp when provided.
 */
function breakOvernight<T extends { x: number; realX?: number }>(
  points: T[],
): Array<T | { x: number; y: null; timestamp: string }> {
  const result: Array<T | { x: number; y: null; timestamp: string }> = [];
  for (const point of points) {
    const previous = result[result.length - 1] as (T & { realX?: number }) | undefined;
    const prevReal = (previous as { realX?: number } | undefined)?.realX ?? previous?.x;
    const currReal = (point as { realX?: number }).realX ?? point.x;
    if (
      previous &&
      typeof prevReal === "number" &&
      typeof currReal === "number" &&
      berlinDay(new Date(prevReal).toISOString()) !== berlinDay(new Date(currReal).toISOString())
    ) {
      result.push({ x: previous.x + 1, y: null, timestamp: new Date(previous.x + 1).toISOString() });
    }
    result.push(point);
  }
  return result;
}

/**
 * Map forecast points to chart coordinates. The 00:00–06:00 Berlin window is
 * compressed on the x-axis (display only) instead of hidden, so no data is
 * dropped and the axis keeps a small night marker.
 */
function mapQuantilePoints(raw: ForecastPoint[] | undefined): Array<QuantilePoint | { x: number; y: null; timestamp: string }> {
  const points = (raw ?? [])
    .map((pt) => {
      const realX = Date.parse(pt.timestamp);
      if (!Number.isFinite(realX)) return null;
      return {
        x: compressNight(realX),
        realX,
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
  return breakOvernight(points);
}


export function ForecastVsActualChart({
  forecast,
  series: observedSeries,
  stations = [],
  selectedStationId = "",
  onSelectStation,
  comparison = null,
  horizon: controlledHorizon,
  onHorizonChange,
}: ForecastVsActualChartProps) {
  const [internalHorizon, setInternalHorizon] = useState<Horizon>("24h");
  const horizon = controlledHorizon ?? internalHorizon;
  const setHorizon = (next: Horizon) => {
    if (onHorizonChange) onHorizonChange(next);
    else setInternalHorizon(next);
  };

  const points = useMemo(() => mapQuantilePoints(horizonRaw(horizon, forecast, forecast?.origin)), [forecast, horizon]);

  // Herkunft der Alt-Kurve: Das points-Response-Objekt nennt keinen
  // Top-Level-`origin`; der steht in `provenance` (A3-Schreibregel). Fehlt
  // er, beginnt das Fenster am ersten Punkt (Fallback wie `sliceHorizon`).
  const comparisonOrigin = useMemo(() => {
    const provenance = comparison?.provenance;
    const origin = provenance?.origin;
    return typeof origin === "string" && origin ? origin : null;
  }, [comparison]);

  const comparisonPoints = useMemo(
    () => mapQuantilePoints(horizonRaw(horizon, comparison, comparisonOrigin)),
    [comparison, comparisonOrigin, horizon],
  );
  // Einheitliche Bedingung für Serien-Zug und ariaLabel: Beides genau dann
  // „Alt“, wenn tatsächlich eine Vergleichs-Median-Linie gezeichnet wird.
  const hasComparisonSeries = useMemo(
    () => comparisonPoints.some((point) => !("y" in point) && point.q50 != null),
    [comparisonPoints],
  );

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
    // Night hours (00:00–05:59 Berlin) are compressed on the x-axis (display only).
    // Source actuals remain unchanged; do not connect across the closed-night gap.
    const mapped = mapHistoryPoints(observedSeries?.points, hours).map((point) => ({
      ...point,
      x: compressNight(point.x),
    }));
    return breakOvernight(mapped);
  }, [observedSeries, horizon, selectedStationId]);

  const observedStats = useMemo(() => computeHistoryStats(observedPoints), [observedPoints]);

  const forecastMin = useMemo(() => {
    const medians = points
      .filter(isQuantilePoint)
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

    const bandData = points.map((p) => ({
      x: p.x,
      y: "y" in p ? null : p.q025 != null && p.q975 != null
        ? [p.q025, p.q975] as [number, number]
        : null,
    }));
    if (bandData.length > 0) {
      list.push({ name: "95-%-Band", type: "rangeArea", data: bandData });
      colors.push(M3_CHART_COLORS.neutral);
      widths.push(0);
      dashes.push(0);
      fillOpacity.push(0.18);
    }

    const inlineActual = points
      .filter(isQuantilePoint)
      .filter((p): p is typeof p & { actual: number } => p.actual != null)
      .map((p) => ({ x: p.x, y: p.actual as number | null }));
    // Keep historical observations even when forecasts contain inline actuals.
    // A measured history value wins over an inline value at the same instant.
    const actualByTime = new Map(inlineActual.map((p) => [p.x, p.y]));
    for (const p of observedPoints) {
      if (p.y != null) actualByTime.set(p.x, p.y);
    }
    const actualData = breakOvernight(
      Array.from(actualByTime, ([x, y]) => ({ x, y }))
        .sort((a, b) => a.x - b.x),
    );
    if (actualData.length > 0) {
      list.push({ name: "Ist-Preis", type: "line", data: actualData });
      colors.push(M3_CHART_COLORS.go);
      widths.push(2);
      dashes.push(0);
      fillOpacity.push(1);
    }

    const medianData = points.map((p) => ({ x: p.x, y: isQuantilePoint(p) ? p.q50 : null }));
    if (medianData.some((p) => p.y != null)) {
      // Zuletzt = oben: die blaue Median-Linie bleibt über Band und Ist-Linie
      // sichtbar, auch wenn die Kurven deckungsgleich laufen (gestrichelt + dicker).
      list.push({ name: "Prognose (Median)", type: "line", data: medianData });
      colors.push(M3_CHART_COLORS.wait);
      widths.push(3);
      dashes.push(5);
      fillOpacity.push(1);
    }

    // Alt-Kurve (Modellstand-Historie): eigene Median-Linie ohne Band —
    // dünner und weniger stark gestrichelt als der neue Median, damit
    // Legende und Tooltip die Kurven unterscheiden.
    const comparisonData = comparisonPoints.map((p) => ({ x: p.x, y: isQuantilePoint(p) ? p.q50 : null }));
    if (hasComparisonSeries) {
      list.push({ name: "Vergleich (Median)", type: "line", data: comparisonData });
      colors.push(M3_CHART_COLORS.amber);
      widths.push(2);
      dashes.push(3);
      fillOpacity.push(1);
    }

    return { list, colors, widths, dashes, fillOpacity, medianData };
  }, [points, observedPoints, comparisonPoints, hasComparisonSeries]);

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
  const originDisplayMs = Number.isFinite(originMs) ? compressNight(originMs) : Number.NaN;

  const options = useMemo<ApexOptions>(() => {
    const forecastIndex = chartSeries.findIndex((s) => s.name === "Prognose (Median)");
    const originPointIndex = Number.isFinite(originDisplayMs) ? chartModel.medianData.reduce((best, pt, idx) => {
      if (pt.y == null) return best;
      if (best < 0 || Math.abs(pt.x - originDisplayMs) < Math.abs(chartModel.medianData[best].x - originDisplayMs)) return idx;
      return best;
    }, -1) : -1;
    const originY =
      forecastIndex >= 0 && chartModel.medianData[originPointIndex]
        ? chartModel.medianData[originPointIndex].y
        : null;

    return {
      chart: {
        id: "lab-forecast-vs-actual",
        type: "line",
        // X-Zoom nur in dieser Karte: Die Theme-Basis hält zoom/toolbar
        // global aus (Calibration, Heatmap und Verlauf brauchen das nicht).
        // Die Achse läuft auf der komprimierten Nachtskala; Reset greift auf
        // dieselben x-Werte zurück, die wir liefern (Apex verwaltet sie).
        zoom: { enabled: true, type: "x" },
        toolbar: {
          show: true,
          // Klein und ohne Download/Teilen: Der Kartenkopf trägt schon
          // Station-Select und Horizont-Wähler; die Icons liegen links
          // oben (`.lab-chart-slot-forecast` in feature-pages.css), damit
          // sie nicht auf der rechtsbündigen Legende kleben.
          tools: {
            download: false,
            selection: true,
            zoom: true,
            zoomin: true,
            zoomout: true,
            pan: true,
            reset: true,
          },
        },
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
        xaxis: Number.isFinite(originDisplayMs)
          ? [
              {
                x: originDisplayMs,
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
          Number.isFinite(originDisplayMs) && typeof originY === "number"
            ? [
                {
                  x: originDisplayMs,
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
          formatter: (value: string, timestamp?: number) => {
            const ts = typeof timestamp === "number" && Number.isFinite(timestamp) ? timestamp : Number(value);
            if (!Number.isFinite(ts)) return String(value ?? "");
            const real = expandNight(ts);
            return new Intl.DateTimeFormat("de-DE", {
              timeZone: "Europe/Berlin",
              ...(horizon === "24h"
                ? { hour: "2-digit", minute: "2-digit", hourCycle: "h23" as const }
                : { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" as const }),
            }).format(new Date(real));
          },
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
        // Hover-Info als Bubble am Zeiger, nicht fix links oben: Ohne
        // Ankerpunkt (Lücke, kürzere Ist-Reihe) bliebe Apex' Box sonst auf
        // ihrem CSS-Default left:0/top:0 stehen. `followCursor` hängt sie am
        // Cursor; `fixed` ist explizit aus. shared/intersect bleiben wie
        // gehabt — alle sichtbaren Reihen zum selben Zeitstempel. Crosshair
        // und Hover-Marker zeigen weiterhin die Datenposition (bei
        // folgendem Cursor ohne Pfeil).
        shared: true,
        intersect: false,
        followCursor: true,
        fixed: { enabled: false },
        x: {
          formatter: (value: number) => {
            const real = expandNight(typeof value === "number" ? value : Number(value));
            return new Intl.DateTimeFormat("de-DE", {
              timeZone: "Europe/Berlin",
              day: "2-digit",
              month: "2-digit",
              hour: "2-digit",
              minute: "2-digit",
              hourCycle: "h23",
            }).format(new Date(real));
          },
        },
        y: { formatter: (val: number) => euroPerLiter(val) },
      },
      legend: {
        show: true,
        position: "top",
        horizontalAlign: "right",
      },
    };
  }, [horizon, yBounds.min, yBounds.max, originDisplayMs, chartSeries, chartModel]);

  return (
    <M3Card
      eyebrow="Horizont"
      title="Prognose vs. Ist-Preise"
      subtitle={forecast?.station_name || "\u00A0"}
      actions={
        <div className="lab-chart-actions">
          {/* Leer heißt: Die Liste lädt noch. Der Platz bleibt reserviert,
              sonst rutscht das Diagramm beim Eintreffen eine Zeile tiefer. */}
          {stations.length !== 1 && onSelectStation && (
            <select
              aria-label="Station für Prognose wählen"
              className="lab-station-select"
              value={selectedStationId}
              disabled={stations.length === 0}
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
      <div className="lab-chart-slot lab-chart-slot-250 lab-chart-slot-forecast">
        {chartSeries.length > 0 ? (
          <ApexChart
            type="line"
            series={chartSeries}
            options={options}
            height={250}
            ariaLabel={
              hasComparisonSeries
                ? "Alt gegen Neu gegen Ist-Preise"
                : "Prognose vs. Ist-Preise"
            }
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
