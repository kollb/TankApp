import { useMemo } from "react";
import type { ApexOptions } from "apexcharts";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card } from "../../components/ui/index";
import { countLabel, percentLabel } from "../../utils/format";
import { reliabilityBinView } from "./logic";

export interface CalibrationChartProps {
  bins: Array<Record<string, unknown>>;
}

export function CalibrationChart({ bins }: CalibrationChartProps) {
  const views = useMemo(
    () => bins.map((bin, idx) => reliabilityBinView(bin, idx)),
    [bins],
  );

  const hasData = useMemo(
    () => views.some((v) => v.count > 0 || v.observed != null),
    [views],
  );

  const totalCount = useMemo(
    () => views.reduce((acc, v) => acc + v.count, 0),
    [views],
  );

  const series = useMemo(() => {
    if (!views.length || !hasData) return [];
    return [
      {
        name: "Gemessene Trefferquote",
        type: "column",
        data: views.map((v) =>
          v.observed != null ? Math.round(v.observed * 1000) / 10 : (null as unknown as number),
        ),
      },
      {
        name: "Prognostizierte Wahrscheinlichkeit",
        type: "line",
        data: views.map((v) =>
          v.predicted != null ? Math.round(v.predicted * 1000) / 10 : (null as unknown as number),
        ),
      },
    ];
  }, [views, hasData]);

  const options = useMemo<ApexOptions>(
    () => ({
      chart: {
        id: "lab-calibration",
        type: "line",
        toolbar: { show: false },
      },
      colors: [M3_CHART_COLORS.go, M3_CHART_COLORS.wait],
      stroke: {
        width: [0, 2.5],
        curve: "smooth",
      },
      plotOptions: {
        bar: {
          borderRadius: 6,
          columnWidth: "52%",
        },
      },
      xaxis: {
        categories: views.map((v) => v.range),
      },
      yaxis: {
        min: 0,
        max: 100,
        tickAmount: 5,
        labels: {
          formatter: (val: number) => `${Math.round(val)} %`,
        },
      },
      tooltip: {
        y: {
          formatter: (val: number, ctx?: { dataPointIndex?: number }) => {
            const idx = ctx?.dataPointIndex ?? -1;
            const n = idx >= 0 ? views[idx]?.count : undefined;
            const pct = val != null && Number.isFinite(val) ? percentLabel(val, 1) : "—";
            return n != null ? `${pct} (n = ${countLabel(n)})` : pct;
          },
        },
      },
      legend: {
        show: true,
        position: "top",
        horizontalAlign: "right",
      },
    }),
    [views],
  );

  return (
    <M3Card
      eyebrow="Zuverlässigkeit"
      title="Kalibrierung (Reliability)"
      subtitle={totalCount > 0 ? `Aktive Kohorte · n = ${countLabel(totalCount)} bewertet` : "Aktive Kohorte · noch keine Bewertungen"}
    >
      <div className="lab-chart-slot lab-chart-slot-250">
        {series.length > 0 ? (
          <ApexChart
            type="line"
            series={series}
            options={options}
            height={250}
            ariaLabel="Kalibrierungs-Diagramm: prognostizierte vs. gemessene Trefferquote"
          />
        ) : (
          <p className="muted-line lab-chart-empty">
            Noch keine kalibrierten Empfehlungen (ab 1 abgerechneten Prognose).
          </p>
        )}
      </div>
    </M3Card>
  );
}
