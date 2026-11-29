import { useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import type { DecisionWindow, OverviewResponse } from "../../api/types";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { clockLabel, euroPerLiter } from "../../utils/format";

type Horizon = "today" | "3d" | "7d";

const HORIZON_OPTIONS: Array<{ value: Horizon; label: string }> = [
  { value: "today", label: "Heute" },
  { value: "3d", label: "3 Tage" },
  { value: "7d", label: "7 Tage" },
];

export interface PriceHistoryChartProps {
  overview: OverviewResponse | null;
}

function buildForecastPoints(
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

export function PriceHistoryChart({ overview }: PriceHistoryChartProps) {
  const [horizon, setHorizon] = useState<Horizon>("today");

  const points = overview?.day?.points ?? [];
  const validActual = useMemo(
    () =>
      points
        .map((pt) => ({
          x: Date.parse(pt.timestamp),
          y: pt.price,
          timestamp: pt.timestamp,
        }))
        .filter(
          (pt): pt is { x: number; y: number; timestamp: string } =>
            Number.isFinite(pt.x) && pt.y != null && Number.isFinite(pt.y),
        )
        .sort((a, b) => a.x - b.x),
    [points],
  );

  const forecastPoints = useMemo(() => {
    const src =
      horizon === "today"
        ? overview?.decide?.windows_today ?? overview?.decide?.windows_week
        : overview?.decide?.windows_week ?? overview?.decide?.windows_today;
    return buildForecastPoints(src, horizon);
  }, [horizon, overview?.decide?.windows_today, overview?.decide?.windows_week]);

  const stats = useMemo(() => {
    if (!validActual.length) {
      return { min: null as number | null, minPt: null as { x: number; y: number } | null, median: null as number | null, current: null as number | null };
    }
    let minPt = validActual[0];
    for (const pt of validActual) {
      if (pt.y < minPt.y) minPt = pt;
    }
    const sorted = validActual.map((p) => p.y).sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    const median =
      sorted.length % 2 === 0 ? (sorted[mid - 1] + sorted[mid]) / 2 : sorted[mid];
    const current = validActual[validActual.length - 1]?.y ?? null;
    return { min: minPt.y, minPt, median, current };
  }, [validActual]);

  const series = useMemo(() => {
    const list: Array<{ name: string; type?: string; data: Array<{ x: number; y: number }> }> = [
      {
        name: "Ist-Preis",
        type: "area",
        data: validActual.map((p) => ({ x: p.x, y: p.y })),
      },
    ];
    if (forecastPoints.length > 0) {
      list.push({
        name: "Prognose",
        type: "line",
        data: forecastPoints,
      });
    }
    return list;
  }, [validActual, forecastPoints]);

  const options = useMemo<ApexOptions>(() => {
    const recWindow = overview?.decide?.primary?.recommended_window;
    const recStart = recWindow?.start ? Date.parse(recWindow.start) : NaN;
    const recEnd = recWindow?.end ? Date.parse(recWindow.end) : NaN;

    const noonToday = new Date();
    noonToday.setHours(12, 0, 0, 0);
    const noonMs = noonToday.getTime();

    const xaxisAnnotations: NonNullable<ApexOptions["annotations"]>["xaxis"] = [];
    if (Number.isFinite(noonMs) && validActual.length > 0) {
      const firstX = validActual[0].x;
      const lastX = Math.max(
        validActual[validActual.length - 1].x,
        forecastPoints[forecastPoints.length - 1]?.x ?? 0,
      );
      if (noonMs >= firstX && noonMs <= lastX) {
        xaxisAnnotations.push({
          x: noonMs,
          borderColor: M3_CHART_COLORS.border,
          strokeDashArray: 4,
          label: {
            text: "12:00 Regel",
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
          text: "Empfohlenes Fenster",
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
          borderColor: M3_CHART_COLORS.go,
          style: {
            color: M3_CHART_COLORS.go,
            background: M3_CHART_COLORS.goContainer,
            fontSize: "10px",
          },
        },
      });
    }

    return {
      chart: {
        id: "overview-price-history",
        type: "area",
        toolbar: { show: false },
      },
      colors: [M3_CHART_COLORS.wait, M3_CHART_COLORS.go],
      stroke: {
        curve: "smooth",
        width: [2.5, 2],
        dashArray: [0, 5],
      },
      fill: {
        type: ["gradient", "solid"],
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
        show: forecastPoints.length > 0,
        position: "top",
        horizontalAlign: "right",
      },
    };
  }, [overview?.decide?.primary?.recommended_window, validActual, forecastPoints, stats, horizon]);

  const count = validActual.length;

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
      {count > 0 ? (
        <>
          <ApexChart
            type="area"
            series={series}
            options={options}
            height={260}
            className="price-curve"
            ariaLabel={`Preisverlauf mit ${count} Messpunkten`}
          />
          <div className="chart-legend">
            <span>
              Letzter Messwert <b className="numeric">{euroPerLiter(stats.current)}</b>
            </span>
            <span>
              Tief <b className="numeric">{euroPerLiter(stats.min)}</b>
            </span>
            <span>
              Median <b className="numeric">{euroPerLiter(stats.median)}</b>
            </span>
            <span>
              Stand <b className="numeric">{clockLabel(validActual.at(-1)?.timestamp)}</b>
            </span>
          </div>
        </>
      ) : (
        <div className="empty-state">Noch kein Tagesverlauf vorhanden.</div>
      )}
    </M3Card>
  );
}
