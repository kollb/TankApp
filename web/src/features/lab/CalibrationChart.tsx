import { useMemo } from "react";
import type { ApexOptions } from "apexcharts";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card } from "../../components/ui/index";
import { reliabilityBinView } from "./logic";

export interface CalibrationChartProps {
  bins: Array<Record<string, unknown>>;
}

export function CalibrationChart({ bins }: CalibrationChartProps) {
  const views = useMemo(
    () => bins.map((bin, idx) => reliabilityBinView(bin, idx)),
    [bins],
  );

  const series = useMemo(() => {
    if (!views.length) return [];
    return [
      {
        name: "Gemessene Trefferquote",
        type: "column",
        data: views.map((v) =>
          v.observed != null ? Math.round(v.observed * 1000) / 10 : 0,
        ),
      },
      {
        name: "Prognostizierte Wahrscheinlichkeit",
        type: "line",
        data: views.map((v) =>
          v.predicted != null ? Math.round(v.predicted * 1000) / 10 : 0,
        ),
      },
    ];
  }, [views]);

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
        labels: {
          formatter: (val: number) => `${Math.round(val)} %`,
        },
      },
      tooltip: {
        y: {
          formatter: (val: number) => `${val.toFixed(1).replace(".", ",")} %`,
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
    >
      {views.length > 0 ? (
        <ApexChart
          type="line"
          series={series}
          options={options}
          height={250}
          ariaLabel="Kalibrierungs-Diagramm: prognostizierte vs. gemessene Trefferquote"
        />
      ) : (
        <p className="muted-line">Keine Kalibrierungs-Bins verfügbar.</p>
      )}
    </M3Card>
  );
}
