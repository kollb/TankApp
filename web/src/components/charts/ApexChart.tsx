import { Suspense, lazy, useMemo, type ComponentType } from "react";
import type { Props as ReactApexChartProps } from "react-apexcharts";
import type { ApexOptions } from "apexcharts";
import { createM3ApexOptions } from "./apexTheme";

/**
 * Die Diagramm-Komponente für den Lazy-Load.
 *
 * ApexCharts ist mit Abstand der größte Brocken im Hauptbundle; es wird erst
 * geholt, wenn wirklich ein Diagramm gerendert wird — Übersicht und Labor
 * bleiben dadurch ohne Chart-Code bedienbar (Mobile, NAS-Bandbreite).
 *
 *
 * Eigene Funktion statt Inline-Closure: Vitest friert dynamische Importe nach
 * dem ersten Laden ein. Ein Test, der mit `vi.mock` eine Attrappe einsetzt,
 * landet dann je nach Reihenfolge der Testdateien in **einem** Worker mal bei
 * der Attrappe und mal beim echten ApexCharts — genau so war ein Test lokal
 * grün und in CI rot. Exportiert, damit der Vertrag „wir rendern die
 * aufgelöste Komponente, nicht das Modulobjekt“ direkt prüfbar ist.
 */
export async function loadApexChart() {
  const mod = await import("react-apexcharts");
  return (
    mod as unknown as { default?: ComponentType<ReactApexChartProps> }
  ).default ?? (mod as unknown as ComponentType<ReactApexChartProps>);
}

const ResolvedChart = lazy(async () => ({ default: await loadApexChart() }));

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
      {/*
        Der Platzhalter ist bewusst **kein** `role="img"` mit derselben
        Beschriftung: Sonst fänden Screenreader und `getByRole('img', {name})`
        zwei Bilder desselben Diagramms (gemessen: strict-mode violation im
        Browser-Test). Ein sichtbarer Ladezustand braucht kein zweites Bild —
        der Rahmen trägt die Beschriftung.
      */}
      <Suspense
        fallback={
          <div
            className="m3-chart-frame m3-chart-fallback"
            style={frameStyle}
            aria-hidden="true"
            data-testid="chart-loading"
          />
        }
      >
        <ResolvedChart
          type={type}
          series={series}
          options={merged}
          height={height}
          width={width}
        />
      </Suspense>
    </div>
  );
}
