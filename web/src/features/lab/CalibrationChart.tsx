import { useMemo } from "react";
import type { ApexOptions } from "apexcharts";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card } from "../../components/ui/index";
import { countLabel, percentLabel } from "../../utils/format";
import { calibrationBarLabel, calibrationBins } from "./logic";

export interface CalibrationChartProps {
  bins: Array<Record<string, unknown>>;
  /** Anker für den Deep-Link aus der Übersicht (`#lab-calibration`). */
  id?: string;
}

export function CalibrationChart({ bins, id }: CalibrationChartProps) {
  const aggregate = useMemo(() => calibrationBins(bins), [bins]);
  const { views, totalN, quartile, note } = aggregate;

  const hasData = useMemo(
    () => views.some((view) => view.count > 0 || view.observed != null),
    [views],
  );

  const series = useMemo(() => {
    if (!views.length || !hasData) return [];
    return [
      {
        name: "Gemessene Trefferquote",
        type: "column",
        data: views.map((view) =>
          view.observed != null ? Math.round(view.observed * 1000) / 10 : (null as unknown as number),
        ),
      },
      {
        name: "Prognostizierte Wahrscheinlichkeit",
        type: "line",
        data: views.map((view) =>
          view.predicted != null ? Math.round(view.predicted * 1000) / 10 : (null as unknown as number),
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
        // Kein Einflug: Die Karte steht schon im Grid, wenn die Daten
        // eintreffen — eine 260-ms-Höhenanimation würde als Layout-Shift
        // gezählt (CLS-Budget 0,1 in web/lighthouserc.json).
        animations: { enabled: false },
        parentHeightOffset: 0,
      },
      colors: [M3_CHART_COLORS.go, M3_CHART_COLORS.wait],
      stroke: {
        width: [0, 2.5],
        curve: "smooth",
      },
      plotOptions: {
        bar: {
          borderRadius: 6,
          columnWidth: quartile ? "46%" : "52%",
        },
      },
      dataLabels: {
        // Jede Säule trägt ihre Stichprobe — „67 % (n=3)“ statt eines Werts
        // ohne Grundlage. Leere Bins bleiben ohne Label.
        enabled: true,
        textAnchor: "middle",
        offsetY: -4,
        formatter: (_value: string | number, ctx?: { dataPointIndex?: number }) => {
          const index = ctx?.dataPointIndex ?? -1;
          const view = index >= 0 ? views[index] : undefined;
          return view ? calibrationBarLabel(view) : "";
        },
        style: {
          fontSize: "9px",
          colors: [M3_CHART_COLORS.textSecondary],
        },
        background: { enabled: false },
      },
      xaxis: {
        categories: views.map((view) => view.range),
        title: {
          text: quartile ? "Prognostizierte P (Quartile)" : "Prognostizierte P (10-%-Bins)",
          style: { fontSize: "10px", color: M3_CHART_COLORS.textMuted },
        },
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
            const index = ctx?.dataPointIndex ?? -1;
            const view = index >= 0 ? views[index] : undefined;
            const pct = val != null && Number.isFinite(val) ? percentLabel(val, 1) : "—";
            return view && view.count > 0 ? `${pct} (n = ${countLabel(view.count)})` : pct;
          },
        },
      },
      legend: {
        show: true,
        position: "top",
        horizontalAlign: "right",
      },
    }),
    [views, quartile],
  );

  // Der Vorläufig-Hinweis gehört in den Subtitle (Brief AP3): Dort steht die
  // Einordnung der Kurve, nicht nur die Fallzahl.
  const subtitleParts = [
    totalN > 0 ? `Aktive Kohorte · n = ${countLabel(totalN)} bewertet` : "Aktive Kohorte · noch keine Bewertungen",
    quartile ? "4 Quartil-Bins (weniger als 40 Fälle)" : null,
    note,
  ].filter(Boolean);
  const subtitle = subtitleParts.join(" · ");

  return (
    <M3Card
      id={id}
      className={id ? "lab-anchor" : undefined}
      eyebrow="Zuverlässigkeit"
      title="Kalibrierung (Reliability)"
      subtitle={subtitle}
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
      {/* Immer gerendert: Die Zeile trägt ab dem ersten Paint einen Text
          gleicher Höhe. Ein erst nach dem Laden eingefügter Absatz würde das
          Chart-Grid darunter verschieben (CLS-Budget 0,1 in
          web/lighthouserc.json, gemessen auf ?tab=labor). */}
      <p className="muted-line lab-note-slot" role="note">
        {!hasData
          ? "Die Bins erscheinen nach der ersten abgerechneten Empfehlung."
          : quartile
            ? "Vier Quartil-Bins statt zehn 10-%-Bins — jede Säule nennt ihre Stichprobe."
            : "Zehn 10-%-Bins (ab 40 Fällen) — jede Säule nennt ihre Stichprobe."}
      </p>
    </M3Card>
  );
}
