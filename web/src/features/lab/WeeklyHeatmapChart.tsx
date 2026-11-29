import { useMemo } from "react";
import type { ApexOptions } from "apexcharts";
import type { HeatmapResponse } from "../../api/types";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { euroPerLiter, percentLabel } from "../../utils/format";

export interface WeeklyHeatmapChartProps {
  heat: HeatmapResponse | null;
  kind?: "level" | "probability";
  onKindChange?: (kind: "level" | "probability") => void;
}

const KIND_OPTIONS: Array<{ value: "level" | "probability"; label: string }> = [
  { value: "level", label: "Preisniveau" },
  { value: "probability", label: "Günstig-Chance" },
];

export function WeeklyHeatmapChart({
  heat,
  kind = "level",
  onKindChange,
}: WeeklyHeatmapChartProps) {
  const effectiveKind = heat?.kind ?? kind;

  const { series, minVal, maxVal } = useMemo(() => {
    if (!heat?.matrix?.length) {
      return {
        series: [],
        minVal: effectiveKind === "probability" ? 0 : 1.5,
        maxVal: effectiveKind === "probability" ? 100 : 2.0,
      };
    }
    let min = Infinity;
    let max = -Infinity;
    const rows = heat.matrix.map((row, dayIdx) => {
      const data = row.map((val, hourIdx) => {
        const hourLabel = String(heat.hours[hourIdx] ?? hourIdx).padStart(2, "0");
        if (val != null && Number.isFinite(val)) {
          if (val < min) min = val;
          if (val > max) max = val;
          return { x: `${hourLabel}:00`, y: val };
        }
        return { x: `${hourLabel}:00`, y: null as unknown as number };
      });
      return {
        name: heat.days[dayIdx] ?? `Tag ${dayIdx + 1}`,
        data,
      };
    });
    if (!Number.isFinite(min) || !Number.isFinite(max) || min === max) {
      min = effectiveKind === "probability" ? 0 : 1.5;
      max = effectiveKind === "probability" ? 100 : 2.0;
    }
    return { series: rows.reverse(), minVal: min, maxVal: max };
  }, [heat, effectiveKind]);

  const options = useMemo<ApexOptions>(() => {
    const span = maxVal - minVal || (effectiveKind === "probability" ? 40 : 0.2);
    const t1 = minVal + span * 0.33;
    const t2 = minVal + span * 0.66;
    const ranges =
      effectiveKind === "probability"
        ? [
            { from: minVal - 1, to: t1, name: "Selten günstig", color: M3_CHART_COLORS.risk },
            { from: t1, to: t2, name: "Mittel", color: M3_CHART_COLORS.wait },
            { from: t2, to: maxVal + 1, name: "Oft günstig", color: M3_CHART_COLORS.go },
          ]
        : [
            { from: minVal - 0.5, to: t1, name: "Günstig", color: M3_CHART_COLORS.go },
            { from: t1, to: t2, name: "Mittel", color: M3_CHART_COLORS.wait },
            { from: t2, to: maxVal + 0.5, name: "Teuer", color: M3_CHART_COLORS.risk },
          ];

    return {
      chart: {
        id: "lab-weekly-heatmap",
        type: "heatmap",
        toolbar: { show: false },
      },
      dataLabels: { enabled: false },
      stroke: {
        width: 1,
        colors: [M3_CHART_COLORS.surface],
      },
      plotOptions: {
        heatmap: {
          shadeIntensity: 0.4,
          radius: 3,
          colorScale: { ranges },
        },
      },
      xaxis: {
        type: "category",
        labels: {
          rotate: -45,
          style: { fontSize: "10px" },
        },
      },
      tooltip: {
        y: {
          formatter: (val: number) =>
            val != null && Number.isFinite(val)
              ? effectiveKind === "probability"
                ? percentLabel(val, 1)
                : euroPerLiter(val)
              : "—",
        },
      },
    };
  }, [minVal, maxVal, effectiveKind]);

  return (
    <M3Card
      eyebrow="Wochenmuster"
      title={`Wochen-Heatmap · ${effectiveKind === "probability" ? "Günstig-Chance" : "Preisniveau"}`}
      actions={
        onKindChange && (
          <SegmentedButton
            options={KIND_OPTIONS}
            value={kind}
            onChange={onKindChange}
            ariaLabel="Heatmap-Modus wählen"
            size="sm"
          />
        )
      }
    >
      <div className="lab-chart-slot lab-chart-slot-260">
        {series.length > 0 ? (
          <ApexChart
            type="heatmap"
            series={series}
            options={options}
            height={260}
            ariaLabel="Wochen-Heatmap nach Wochentag und Stunde"
          />
        ) : (
          <p className="muted-line lab-chart-empty">Keine Messwerte verfügbar.</p>
        )}
      </div>
    </M3Card>
  );
}
