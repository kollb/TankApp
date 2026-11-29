import { useMemo } from "react";
import ReactApexChart, { type Props as ReactApexChartProps } from "react-apexcharts";
import type { ApexOptions } from "apexcharts";
import { createM3ApexOptions } from "./apexTheme";

const ResolvedChart = (
  ReactApexChart as unknown as { default?: typeof ReactApexChart }
).default ?? ReactApexChart;

function canRenderSvgCharts(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof SVGGraphicsElement !== "undefined" &&
    typeof SVGGraphicsElement.prototype.getBBox === "function"
  );
}

export interface M3ApexChartProps {
  type: NonNullable<ReactApexChartProps["type"]>;
  series: NonNullable<ApexOptions["series"]>;
  options?: ApexOptions;
  height?: number | string;
  width?: number | string;
  className?: string;
  ariaLabel?: string;
}

export function ApexChart({
  type,
  series,
  options,
  height = 280,
  width = "100%",
  className = "",
  ariaLabel,
}: M3ApexChartProps) {
  const merged = useMemo(() => createM3ApexOptions(options), [options]);

  const frameStyle =
    height != null
      ? {
          height: typeof height === "number" ? `${height}px` : height,
          minHeight: typeof height === "number" ? `${height}px` : height,
        }
      : undefined;

  if (!canRenderSvgCharts()) {
    return (
      <div
        className={`m3-chart-frame m3-chart-fallback ${className}`.trim()}
        style={frameStyle}
        role="img"
        aria-label={ariaLabel ?? "Diagramm"}
      />
    );
  }

  return (
    <div
      className={`m3-chart-frame ${className}`.trim()}
      style={frameStyle}
      role={ariaLabel ? "img" : undefined}
      aria-label={ariaLabel}
    >
      <ResolvedChart
        type={type}
        series={series}
        options={merged}
        height={height}
        width={width}
      />
    </div>
  );
}
