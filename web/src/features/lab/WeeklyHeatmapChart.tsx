import { useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import type { HeatmapResponse } from "../../api/types";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { euroPerLiter, percentLabel } from "../../utils/format";

export interface WeeklyHeatmapChartProps {
  heat: HeatmapResponse | null;
  kind?: "level" | "probability";
  onKindChange?: (kind: "level" | "probability") => void;
  loadErrorCode?: string | null;
  /** Anker für den Deep-Link aus der Übersicht (`#lab-heatmap`). */
  id?: string;
}

const KIND_OPTIONS: Array<{ value: "level" | "probability"; label: string }> = [
  { value: "level", label: "Preisniveau" },
  { value: "probability", label: "Günstig-Chance" },
];

export function WeeklyHeatmapChart({
  heat,
  kind = "level",
  onKindChange,
  loadErrorCode,
  id,
}: WeeklyHeatmapChartProps) {
  const effectiveKind = heat?.kind ?? kind;
  const [showNight, setShowNight] = useState(false);
  const hasNightHours = useMemo(
    () => Boolean(heat?.hours?.some((hour) => hour < 6)),
    [heat?.hours],
  );
  const hasDayHours = useMemo(
    () => Boolean(heat?.hours?.some((hour) => hour >= 6)),
    [heat?.hours],
  );

  const { series, minVal, maxVal, countsByLabel } = useMemo(() => {
    if (!heat?.matrix?.length) {
      return {
        series: [],
        minVal: effectiveKind === "probability" ? 0 : 1.5,
        maxVal: effectiveKind === "probability" ? 100 : 2.0,
        countsByLabel: new Map<string, number>(),
      };
    }
    const rawHours = heat.hours ?? [];
    const filterToDay = !showNight && hasDayHours;
    const hourIndices = rawHours
      .map((hour, idx) => ({ hour, idx }))
      .filter(({ hour }) => (!filterToDay ? true : hour >= 6))
      .map(({ idx }) => idx);
    const activeIndices =
      hourIndices.length > 0
        ? hourIndices
        : (heat.matrix[0] ?? []).map((_, idx) => idx);

    const allVals: number[] = [];
    const countMap = new Map<string, number>();
    const rows = heat.matrix.map((row, dayIdx) => {
      const dayName = heat.days[dayIdx] ?? `Tag ${dayIdx + 1}`;
      const data = activeIndices.map((hourIdx) => {
        const val = row[hourIdx];
        const hourLabel = String(rawHours[hourIdx] ?? hourIdx).padStart(2, "0");
        const xLabel = `${hourLabel}:00`;
        const cnt = heat.counts?.[dayIdx]?.[hourIdx];
        if (typeof cnt === "number" && Number.isFinite(cnt)) {
          countMap.set(`${dayName}__${xLabel}`, cnt);
        }
        if (val != null && Number.isFinite(val)) {
          allVals.push(val);
          return { x: xLabel, y: val };
        }
        return { x: xLabel, y: null as unknown as number };
      });
      return {
        name: dayName,
        data,
      };
    });
    let min = effectiveKind === "probability" ? 0 : 1.5;
    let max = effectiveKind === "probability" ? 100 : 2.0;
    if (allVals.length > 0) {
      const sorted = [...allVals].sort((a, b) => a - b);
      const loIdx = Math.floor(sorted.length * 0.03);
      const hiIdx = Math.min(sorted.length - 1, Math.ceil(sorted.length * 0.97) - 1);
      min = sorted[loIdx];
      max = sorted[hiIdx];
      if (min === max) {
        min = sorted[0];
        max = sorted[sorted.length - 1];
      }
      if (min === max) {
        min = effectiveKind === "probability" ? Math.max(0, min - 10) : min - 0.05;
        max = effectiveKind === "probability" ? Math.min(100, max + 10) : max + 0.05;
      }
    }
    return { series: rows.reverse(), minVal: min, maxVal: max, countsByLabel: countMap };
  }, [heat, effectiveKind, showNight, hasDayHours]);

  const options = useMemo<ApexOptions>(() => {
    const span = maxVal - minVal || (effectiveKind === "probability" ? 40 : 0.2);
    const s1 = minVal + span * 0.2;
    const s2 = minVal + span * 0.4;
    const s3 = minVal + span * 0.6;
    const s4 = minVal + span * 0.8;
    const ranges =
      effectiveKind === "probability"
        ? [
            { from: -100, to: s1, name: "Selten", color: "#B91C1C" },
            { from: s1, to: s2, name: "Unter Ø", color: "#D97706" },
            { from: s2, to: s3, name: "Mittel", color: "#475569" },
            { from: s3, to: s4, name: "Häufig", color: "#2563EB" },
            { from: s4, to: 1000, name: "Oft günstig", color: "#16A34A" },
          ]
        : [
            { from: -10, to: s1, name: "Sehr günstig", color: "#15803D" },
            { from: s1, to: s2, name: "Günstig", color: "#22C55E" },
            { from: s2, to: s3, name: "Mittel", color: "#2563EB" },
            { from: s3, to: s4, name: "Erhöht", color: "#D97706" },
            { from: s4, to: 100, name: "Teuer", color: "#DC2626" },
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
        colors: [M3_CHART_COLORS.bg],
      },
      plotOptions: {
        heatmap: {
          shadeIntensity: 0.12,
          radius: 3,
          useFillColorAsStroke: false,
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
      yaxis: {
        labels: {
          formatter: (val: number) => (val == null ? "" : String(val)),
        },
      },
      legend: {
        show: true,
        position: "bottom",
        fontSize: "11px",
      },
      tooltip: {
        shared: false,
        intersect: true,
        x: {
          formatter: (val: number) => (val == null ? "" : String(val)),
        },
        y: {
          formatter: (
            val: number,
            ctx?: { seriesIndex?: number; dataPointIndex?: number; w?: { globals?: { seriesNames?: string[]; labels?: string[] } } },
          ) => {
            if (val == null || !Number.isFinite(val)) return "—";
            const formatted =
              effectiveKind === "probability" ? percentLabel(val, 1) : euroPerLiter(val);
            const sIdx = ctx?.seriesIndex ?? -1;
            const dIdx = ctx?.dataPointIndex ?? -1;
            const dayName = sIdx >= 0 ? ctx?.w?.globals?.seriesNames?.[sIdx] : undefined;
            const xLabel = dIdx >= 0 ? series[0]?.data?.[dIdx]?.x : undefined;
            const cnt = dayName && xLabel ? countsByLabel.get(`${dayName}__${xLabel}`) : undefined;
            return cnt != null ? `${formatted} (n = ${cnt})` : formatted;
          },
        },
      },
    };
  }, [minVal, maxVal, effectiveKind, countsByLabel, series]);

  return (
    <M3Card
      id={id}
      className={id ? "lab-anchor" : undefined}
      eyebrow="Wochenmuster"
      title={`Wochen-Heatmap · ${effectiveKind === "probability" ? "Günstig-Chance" : "Preisniveau"}`}
      actions={
        (onKindChange || (hasNightHours && hasDayHours)) && (
          <div className="heatmap-actions">
            {hasNightHours && hasDayHours && (
              <button
                type="button"
                className="secondary-action heatmap-night-btn"
                aria-pressed={showNight}
                onClick={() => setShowNight((prev) => !prev)}
              >
                {showNight ? "Tag (06–23 Uhr)" : "Nacht (00–05 Uhr)"}
              </button>
            )}
            {onKindChange && (
              <SegmentedButton
                options={KIND_OPTIONS}
                value={kind}
                onChange={onKindChange}
                ariaLabel="Heatmap-Modus wählen"
                size="sm"
              />
            )}
          </div>
        )
      }
    >
      {(!heat && !loadErrorCode) || (heat?.refreshing && series.length === 0) ? (
        <p className="muted-line" role="status">Heatmap wird im Hintergrund aktualisiert…</p>
      ) : heat?.refreshing ? (
        <p className="muted-line" role="status">Letzter Stand; neue Preise werden eingerechnet.</p>
      ) : null}
      {heat?.stale && !heat.refreshing && <p className="muted-line" role="status">Aktualisierung fehlgeschlagen. Der letzte Stand wird angezeigt.</p>}
      <div className="lab-chart-slot lab-chart-slot-260">
        {series.length > 0 ? (
          <ApexChart
            type="heatmap"
            series={series}
            options={options}
            height={260}
            ariaLabel="Wochen-Heatmap nach Wochentag und Stunde"
          />
        ) : ((!heat && !loadErrorCode) || heat?.refreshing) ? null : (
          <p className="muted-line lab-chart-empty">Keine Messwerte verfügbar.{" "}Code: {heat?.error_code ?? loadErrorCode ?? "—"}{heat?.detail ? ` (${heat.detail})` : heat?.reason ? ` (${heat.reason})` : ""} · Punkte: {heat?.points ?? 0} · vor Regel: {heat?.points_before_law ?? 0} · Zeitraum: {heat?.range_from ?? "—"} – {heat?.range_to ?? "—"}</p>
        )}
      </div>
    </M3Card>
  );
}
