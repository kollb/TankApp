import type { ApexOptions } from "apexcharts";
import { centsPerLiter, clockLabel, euroPerLiter, euros } from "../../utils/format";

export const M3_CHART_COLORS = {
  bg: "#0D1014",
  surfaceLow: "#14191F",
  surface: "#1A2028",
  surfaceHigh: "#222933",
  surfaceHighest: "#2B3440",
  border: "#2E3742",
  grid: "#262F3A",
  textPrimary: "#ECEFF1",
  textSecondary: "#B0BAC5",
  textMuted: "#929EAD",
  go: "#4ADE80",
  goContainer: "#0F2E1E",
  wait: "#60A5FA",
  waitContainer: "#11263E",
  risk: "#F87171",
  riskContainer: "#3B1517",
  neutral: "#94A3B8",
  neutralContainer: "#1E252E",
  amber: "#FBBF24",
} as const;

export const M3_SERIES_PALETTE = [
  M3_CHART_COLORS.wait,
  M3_CHART_COLORS.go,
  M3_CHART_COLORS.risk,
  M3_CHART_COLORS.amber,
  M3_CHART_COLORS.neutral,
] as const;

const percentFmt = new Intl.NumberFormat("de-DE", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});

const dateTimeFmt = new Intl.DateTimeFormat("de-DE", {
  timeZone: "Europe/Berlin",
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

export function formatChartPrice(value: number | null | undefined): string {
  return euroPerLiter(value, 3);
}

export function formatChartDeltaCt(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const prefix = value > 0 ? "+" : "";
  return `${prefix}${centsPerLiter(value, 1)}`;
}

export function formatChartEuros(value: number | null | undefined): string {
  return euros(value, 2);
}

export function formatChartPercent(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "—" : `${percentFmt.format(value)} %`;
}

export function formatChartTime(value: string | number | Date | null | undefined): string {
  if (value == null) return "—";
  const iso = value instanceof Date ? value.toISOString() : typeof value === "number" ? new Date(value).toISOString() : value;
  return clockLabel(iso);
}

export function formatChartDateTime(value: string | number | Date | null | undefined): string {
  if (value == null) return "—";
  const date = value instanceof Date ? value : new Date(value);
  return Number.isFinite(date.getTime()) ? dateTimeFmt.format(date) : "—";
}

function isPlainObject(item: unknown): item is Record<string, unknown> {
  return Boolean(item) && typeof item === "object" && !Array.isArray(item);
}

function mergeOptions<T extends Record<string, unknown>>(base: T, overrides?: Partial<T>): T {
  if (!overrides) return base;
  const output: Record<string, unknown> = { ...base };
  for (const [key, val] of Object.entries(overrides)) {
    if (val === undefined) continue;
    const prev = output[key];
    output[key] = isPlainObject(prev) && isPlainObject(val) ? mergeOptions(prev, val) : val;
  }
  return output as T;
}

export function baseM3ApexOptions(): ApexOptions {
  return {
    chart: {
      background: "transparent",
      foreColor: M3_CHART_COLORS.textSecondary,
      fontFamily: "var(--font-ui)",
      toolbar: { show: false },
      zoom: { enabled: false },
      animations: {
        enabled: true,
        speed: 260,
        dynamicAnimation: { enabled: true, speed: 220 },
      },
    },
    theme: { mode: "dark" },
    colors: [...M3_SERIES_PALETTE],
    dataLabels: { enabled: false },
    stroke: {
      curve: "smooth",
      width: 2.5,
    },
    grid: {
      borderColor: M3_CHART_COLORS.grid,
      strokeDashArray: 3,
      xaxis: { lines: { show: false } },
      yaxis: { lines: { show: true } },
      padding: { top: 6, right: 12, bottom: 2, left: 8 },
    },
    xaxis: {
      axisBorder: { show: true, color: M3_CHART_COLORS.border },
      axisTicks: { show: false },
      crosshairs: {
        show: true,
        width: 1,
        stroke: { color: M3_CHART_COLORS.wait, width: 1, dashArray: 4 },
      },
      labels: {
        style: {
          colors: M3_CHART_COLORS.textMuted,
          fontFamily: "var(--font-data)",
          fontSize: "11px",
        },
      },
      tooltip: { enabled: false },
    },
    yaxis: {
      labels: {
        style: {
          colors: M3_CHART_COLORS.textMuted,
          fontFamily: "var(--font-data)",
          fontSize: "11px",
        },
        formatter: (val: number) => formatChartPrice(val),
      },
    },
    tooltip: {
      theme: "dark",
      shared: true,
      intersect: false,
      style: {
        fontFamily: "var(--font-data)",
        fontSize: "12px",
      },
      x: {
        formatter: (val: number) => formatChartDateTime(val),
      },
      y: {
        formatter: (val: number) => formatChartPrice(val),
      },
    },
    legend: {
      position: "top",
      horizontalAlign: "left",
      fontFamily: "var(--font-ui)",
      fontSize: "12px",
      labels: { colors: M3_CHART_COLORS.textSecondary },
      markers: { size: 6 },
    },
    responsive: [
      {
        breakpoint: 600,
        options: {
          grid: { padding: { top: 4, right: 4, bottom: 0, left: 2 } },
          yaxis: { labels: { style: { fontSize: "10px" } } },
          xaxis: { labels: { style: { fontSize: "10px" } } },
        },
      },
    ],
  };
}

export function createM3ApexOptions(overrides?: ApexOptions): ApexOptions {
  return mergeOptions(baseM3ApexOptions() as Record<string, unknown>, overrides as Record<string, unknown>) as ApexOptions;
}
