import { useMemo } from "react";
import type { ApexOptions } from "apexcharts";
import { ApexChart, M3_CHART_COLORS } from "../../components/charts";
import { M3Card } from "../../components/ui/index";
import { countLabel, percentLabel } from "../../utils/format";
import { calibrationBarLabel, calibrationBins } from "./logic";

export interface CalibrationChartProps {
  bins: Array<Record<string, unknown>>;
  /** Grundgesamtheit der Bins: aktive Kohorte oder alle Kohorten seit Beginn. */
  scope?: "cohort" | "all";
  /** Anker für den Deep-Link aus der Übersicht (`#lab-calibration`). */
  id?: string;
}

export function CalibrationChart({ bins, id, scope = "cohort" }: CalibrationChartProps) {
  const aggregate = useMemo(() => calibrationBins(bins), [bins]);
  const { views, totalN, quartile, note } = aggregate;

  const hasData = useMemo(
    () => views.some((view) => view.count > 0 || view.observed != null),
    [views],
  );

  const summaryTile = useMemo(() => {
    if (!hasData || totalN <= 0 || totalN >= 20) return null;
    const occupiedBins = views.filter((v) => v.count > 0).length;
    const totalBins = views.length;
    const validObserved = views.filter((v) => v.count > 0 && v.observed != null);
    const obsWeight = validObserved.reduce((sum, v) => sum + v.count, 0);
    const validPredicted = views.filter((v) => v.count > 0 && v.predicted != null);
    const predWeight = validPredicted.reduce((sum, v) => sum + v.count, 0);
    const weightedHit =
      obsWeight > 0
        ? validObserved.reduce((sum, v) => sum + (v.observed ?? 0) * v.count, 0) / obsWeight
        : null;
    const weightedPred =
      predWeight > 0
        ? validPredicted.reduce((sum, v) => sum + (v.predicted ?? 0) * v.count, 0) / predWeight
        : null;
    return {
      occupiedBins,
      totalBins,
      hitRateStr: weightedHit != null ? percentLabel(weightedHit * 100, 1) : "—",
      predSecStr: weightedPred != null ? percentLabel(weightedPred * 100, 0) : "—",
    };
  }, [hasData, totalN, views]);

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
      {
        name: "Ideal-Kalibrierung",
        type: "line",
        data: quartile
          ? [12.5, 37.5, 62.5, 87.5]
          : bins.map((bin, index) =>
              // Kohorten-Bins sind 20 % breit, Allzeit-Bins 10 %.
              typeof bin.lo === "number" && typeof bin.hi === "number"
                ? Math.round((bin.lo + bin.hi) * 500) / 10
                : index * 10 + 5,
            ),
      },
    ];
  }, [bins, views, hasData, quartile]);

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
      colors: [M3_CHART_COLORS.go, M3_CHART_COLORS.wait, M3_CHART_COLORS.neutral],
      fill: {
        opacity: [0.35, 1, 1],
      },
      stroke: {
        width: [0, 2.5, 2],
        curve: "smooth",
        dashArray: [0, 0, 4],
      },
      markers: {
        size: [0, 6, 0],
        strokeColors: "#ffffff",
        strokeWidth: 2,
        hover: { size: 8 },
      },
      plotOptions: {
        bar: {
          borderRadius: 6,
          columnWidth: quartile ? "46%" : "52%",
        },
      },
      dataLabels: {
        // Jede Säule trägt ihre Stichprobe — „67 % (n=3)“ statt eines Werts
        // ohne Grundlage. Leere Bins, Prognose-Linie und Ideal-Linie bleiben ohne Label.
        enabled: true,
        textAnchor: "middle",
        offsetY: -4,
        formatter: (_value: string | number, ctx?: { seriesIndex?: number; dataPointIndex?: number }) => {
          if (ctx?.seriesIndex !== 0) return "";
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
        type: "category",
        categories: views.map((view) => view.range),
        title: {
          text: quartile ? "Prognostizierte P (Quartile)" : "Prognostizierte P (Bins)",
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
        // Punktuell statt Multi-Serien-Panel: shared+intersect würden auf
        // 250 px Höhe alle drei Reihen pro Bin als Block über den ganzen
        // Graphen ziehen. Der Zeiger sitzt auf einer konkreten Säule bzw.
        // einem Punkt; die Legende erklärt die übrigen Reihen. `fixed`
        // explizit aus — die Box bleibt am gehovernten Punkt.
        shared: false,
        intersect: true,
        fixed: { enabled: false },
        x: {
          formatter: (_val: number, ctx?: { dataPointIndex?: number }) => {
            const index = ctx?.dataPointIndex ?? -1;
            return (index >= 0 ? views[index]?.range : undefined) ?? "";
          },
        },
        y: {
          formatter: (val: number, ctx?: { seriesIndex?: number; dataPointIndex?: number }) => {
            if (ctx?.seriesIndex === 2) {
              return val != null ? `${percentLabel(val, 1)} (Ziel-Ideal)` : "—";
            }
            const index = ctx?.dataPointIndex ?? -1;
            const view = index >= 0 ? views[index] : undefined;
            const pct = val != null && Number.isFinite(val) ? percentLabel(val, 1) : "—";
            if (ctx?.seriesIndex === 1) {
              return view && view.count > 0 ? `${pct} prognostiziert (n = ${countLabel(view.count)})` : pct;
            }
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
    totalN > 0
      ? `${scope === "cohort" ? "Aktive Kohorte" : "Allzeitbilanz"} · n = ${countLabel(totalN)} bewertet`
      : "Aktive Kohorte · noch keine Bewertungen",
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
      <div className="calibration-summary-slot" aria-hidden={!summaryTile}>
        {summaryTile && (
          <div className="calibration-summary-tile">
            <span>
              <strong>Aktive Bins:</strong> {summaryTile.occupiedBins} von {summaryTile.totalBins} belegt ·{" "}
              {summaryTile.hitRateStr} Treffer
              {summaryTile.predSecStr !== "—" ? ` bei Ø ${summaryTile.predSecStr} Prognose-Sicherheit` : ""}
            </span>
            <span className="muted-line" style={{ fontSize: "11px" }}>
              (0 Fälle = noch keine Prognosen in diesem Konfidenzbereich)
            </span>
          </div>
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
