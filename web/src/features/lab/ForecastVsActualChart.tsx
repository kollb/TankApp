import { useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import type { ForecastResponse } from "../../api/types";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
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
}

export function ForecastVsActualChart({ forecast }: ForecastVsActualChartProps) {
  const [horizon, setHorizon] = useState<Horizon>("24h");

  const points = useMemo(() => {
    const raw =
      horizon === "3d"
        ? forecast?.points_3d
        : horizon === "7d"
          ? forecast?.points_7d
          : forecast?.points;
    return (raw ?? [])
      .map((pt) => {
        const x = Date.parse(pt.timestamp);
        if (!Number.isFinite(x)) return null;
        return {
          x,
          q50: typeof pt.q50 === "number" && Number.isFinite(pt.q50) ? pt.q50 : null,
          q25: typeof pt.q025 === "number" && Number.isFinite(pt.q025) ? pt.q025 : null,
          q75: typeof pt.q975 === "number" && Number.isFinite(pt.q975) ? pt.q975 : null,
          actual:
            typeof (pt as unknown as { actual?: unknown }).actual === "number" &&
            Number.isFinite((pt as unknown as { actual: number }).actual)
              ? (pt as unknown as { actual: number }).actual
              : null,
        };
      })
      .filter((pt): pt is NonNullable<typeof pt> => pt !== null);
  }, [forecast, horizon]);

  const series = useMemo(() => {
    const list: Array<{ name: string; type?: string; data: Array<{ x: number; y: number }> }> = [];
    const medianData = points
      .filter((p): p is typeof p & { q50: number } => p.q50 != null)
      .map((p) => ({ x: p.x, y: p.q50 }));
    if (medianData.length > 0) {
      list.push({ name: "Prognose (Median)", type: "line", data: medianData });
    }
    const upperData = points
      .filter((p): p is typeof p & { q75: number } => p.q75 != null)
      .map((p) => ({ x: p.x, y: p.q75 }));
    if (upperData.length > 0) {
      list.push({ name: "Q75", type: "line", data: upperData });
    }
    const lowerData = points
      .filter((p): p is typeof p & { q25: number } => p.q25 != null)
      .map((p) => ({ x: p.x, y: p.q25 }));
    if (lowerData.length > 0) {
      list.push({ name: "Q25", type: "line", data: lowerData });
    }
    const actualData = points
      .filter((p): p is typeof p & { actual: number } => p.actual != null)
      .map((p) => ({ x: p.x, y: p.actual }));
    if (actualData.length > 0) {
      list.push({ name: "Ist-Preis", type: "line", data: actualData });
    }
    return list;
  }, [points]);

  const options = useMemo<ApexOptions>(
    () => ({
      chart: {
        id: "lab-forecast-vs-actual",
        type: "line",
        toolbar: { show: false },
      },
      colors: [M3_CHART_COLORS.wait, M3_CHART_COLORS.neutral, M3_CHART_COLORS.neutral, M3_CHART_COLORS.go],
      stroke: {
        curve: "smooth",
        width: [2.5, 1, 1, 2.5],
        dashArray: [0, 4, 4, 0],
      },
      xaxis: {
        type: "datetime",
        labels: {
          datetimeUTC: false,
          format: horizon === "24h" ? "HH:mm" : "dd.MM HH:mm",
        },
      },
      yaxis: {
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
    [horizon],
  );

  return (
    <M3Card
      eyebrow="Horizont"
      title="Prognose vs. Ist-Preise"
      actions={
        <SegmentedButton
          options={HORIZON_OPTIONS}
          value={horizon}
          onChange={setHorizon}
          ariaLabel="Blickweite wählen"
          size="sm"
        />
      }
    >
      {series.length > 0 ? (
        <ApexChart
          type="line"
          series={series}
          options={options}
          height={250}
          ariaLabel="Prognose vs. Ist-Preise"
        />
      ) : (
        <p className="muted-line">Für diesen Horizont keine Prognose verfügbar.</p>
      )}
      <p className="muted-line">Ist-Werte werden nur bei vorhandenen Messungen gezeigt.</p>
    </M3Card>
  );
}
