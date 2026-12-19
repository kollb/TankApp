import { useEffect, useMemo, useState } from "react";
import type { ApexOptions } from "apexcharts";
import { Loader2 } from "lucide-react";
import { api, withQuery } from "../../api/client";
import type {
  DaySeriesResponse,
  ForecastResponse,
  OverviewResponse,
  SeriesResponse,
  Station,
} from "../../api/types";
import {
  ApexChart,
  computeDynamicYBounds,
  computeHistoryStats,
  M3_CHART_COLORS,
} from "../../components/charts";
import { compressNight, expandNight } from "../../components/charts/nightCompression";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { useAppContext } from "../../state/AppContext";
import { ageLabel, centsPerLiter, clockLabel, euroPerLiter, percentLabel } from "../../utils/format";
import {
  actualPointsFor,
  berlinNoonsBetween,
  chartWindow,
  clockFlags,
  FORECAST_HORIZON_HOURS,
  forecastSeries,
  HISTORY_HORIZON_HOURS,
  HORIZON_EMPTY_HINT,
  largestGap,
  phaseBandLabel,
  phaseRuns,
  sliceForecastPoints,
  windowForecast,
  type Horizon,
} from "./priceHorizon";
import { recommendationWindowMode } from "./decision";
import { readSelectedStationId } from "../stations/selection";

const HORIZON_OPTIONS: Array<{ value: Horizon; label: string }> = [
  { value: "today", label: "Heute" },
  { value: "3d", label: "3 Tage" },
  { value: "7d", label: "7 Tage" },
];

export interface PriceHistoryChartProps {
  overview: OverviewResponse | null;
  stations?: Station[];
  loading?: boolean;
}

type LoadState = "idle" | "loading" | "ready" | "error";

export function PriceHistoryChart({ overview, stations = [], loading = false }: PriceHistoryChartProps) {
  const { city, fuel, refreshKey } = useAppContext();
  // Auswahl aus dem Atlas/der Top-Liste: Der Ist-Verlauf zeigt die Station,
  // die der Nutzer gewählt hat — nicht stillschweigend die erste des Sets.
  const [selectedStationId] = useState(() => readSelectedStationId());
  const [horizon, setHorizon] = useState<Horizon>("today");

  const [showDetails, setShowDetails] = useState(false);
  const [extendedSeries, setExtendedSeries] = useState<SeriesResponse | null>(null);
  const [seriesState, setSeriesState] = useState<LoadState>("idle");
  const [seriesError, setSeriesError] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    const timer = globalThis.setInterval(() => setNowMs(Date.now()), 60_000);
    return () => globalThis.clearInterval(timer);
  }, []);
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);

  // P0 (IST-Preise in Charts): Ist-Verlauf und Prognose gehören zur
  // **selben** Station. Vorher fiel der Identitäts-Lookup still auf
  // `stations[0]` zurück; lag `decide.primary` noch nicht vor (erster
  // Request, Offline, gesperrte Freigabe), zeichnete das Chart die Kurve der
  // erstbesten Station — oder gar keine — unter dem Prognosekopf einer
  // anderen. Jetzt gilt: die Station des sichtbaren Entscheids, sonst die
  // in den Einstellungen gewählte, sonst die erste des Sets — und die
  // Antwort der Serie muss zu dieser Identität passen.
  const decisionStationId = overview?.decide?.primary?.station?.id || undefined;
  const preferredStationId = decisionStationId || selectedStationId || stations[0]?.station_id;
  const stationCity =
    overview?.decide?.primary?.station?.city ||
    stations.find((item) => item.station_id === preferredStationId)?.city ||
    city ||
    stations[0]?.city ||
    "";

  useEffect(() => {
    if (!preferredStationId && !stationCity && !overview) {
      setForecast(null);
      return;
    }
    const controller = new AbortController();
    api
      .get<ForecastResponse>(
        withQuery("forecast", { city: stationCity || undefined, station_id: preferredStationId || undefined, fuel }),
        controller.signal,
      )
      .then((res) => {
        if (!controller.signal.aborted && Array.isArray(res?.points)) {
          setForecast(res);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setForecast(null);
      });
    return () => controller.abort();
  }, [preferredStationId, stationCity, fuel, refreshKey, Boolean(overview)]);

  useEffect(() => {
    if (horizon === "today") {
      setExtendedSeries(null);
      setSeriesState("idle");
      setSeriesError(null);
      return;
    }
    if (!preferredStationId && !stationCity && !overview) {
      setExtendedSeries(null);
      setSeriesState("idle");
      setSeriesError("unknown_station");
      return;
    }
    const controller = new AbortController();
    // Beim Umschalten sofort den historischen Teil laden (72 h bzw. 168 h) —
    // nicht erst 24 h Tagesbestand zeigen und die Serie nachschieben.
    setSeriesState("loading");
    setSeriesError(null);
    setExtendedSeries(null);
    const hours = HISTORY_HORIZON_HOURS[horizon];
    api
      .get<SeriesResponse>(
        withQuery("series", {
          city: stationCity || undefined,
          station_id: preferredStationId || undefined,
          fuel,
          hours,
        }),
        controller.signal,
      )
      .then((res) => {
        if (controller.signal.aborted) return;
        if (!Array.isArray(res?.points) || res.error_code) {
          setExtendedSeries(null);
          setSeriesError(res?.error_code ?? "influx_read_failed");
          setSeriesState("error");
          return;
        }
        // Identitätsvergleich: Der Server löst eine fehlende Station selbst
        // auf. Weicht die Antwort von der gewünschten Station ab, wird sie
        // nicht als Ist-Kurve dieser Station gezeichnet (sonst stimmte der
        // Preis nicht mit dem realen Stationspreis überein).
        const answered = typeof res.station_id === "string" ? res.station_id : "";
        if (preferredStationId && answered && answered !== preferredStationId) {
          setExtendedSeries(null);
          setSeriesError("station_mismatch");
          setSeriesState("error");
          return;
        }
        setExtendedSeries(res);
        setSeriesState("ready");
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setExtendedSeries(null);
        setSeriesError(error instanceof Error ? error.message : "series_read_failed");
        setSeriesState("error");
      });
    return () => controller.abort();
  }, [horizon, preferredStationId, stationCity, fuel, refreshKey]);

  const daySeries: DaySeriesResponse | null = overview?.day ?? null;
  // P0: Auch der 24-h-Bestand aus `/overview` nennt seit dem Fix seine Station.
  // Weicht sie von der gewählten ab (Top-Liste, Atlas oder `decide.primary`),
  // gehört diese Kurve nicht unter diesen Namen — sie bleibt ausgeblendet,
  // statt einen fremden Preis als „aktuellen Ist-Preis“ zu zeigen.
  const dayStation = typeof daySeries?.station_id === "string" ? daySeries.station_id : "";
  const dayMismatch = Boolean(preferredStationId && dayStation && dayStation !== preferredStationId);

  const activeActualPointsReal = useMemo(
    () =>
      actualPointsFor(
        horizon,
        dayMismatch ? null : daySeries?.points,
        horizon === "today" || dayMismatch ? null : extendedSeries?.points,
      ),
    [horizon, dayMismatch, daySeries?.points, extendedSeries?.points],
  );
  // Display x-axis compresses 00:00–06:00 Berlin so the night window takes little space.
  // Real timestamps stay intact for gap/phase/stat calculations.
  const activeActualPoints = useMemo(
    () => activeActualPointsReal.map((p) => ({ ...p, x: compressNight(p.x) })),
    [activeActualPointsReal],
  );

  const forecastHorizon = FORECAST_HORIZON_HOURS[horizon];

  const forecastData = useMemo(() => {
    const candidates =
      horizon === "today"
        ? [forecast?.points, forecast?.points_3d, forecast?.points_7d]
        : horizon === "3d"
          ? [forecast?.points_3d, forecast?.points_7d, forecast?.points]
          : [forecast?.points_7d, forecast?.points_3d, forecast?.points];
    const modelMs = Date.parse(forecast?.origin || forecast?.published_at || forecast?.generated_at || "");
    const startMs = Number.isFinite(modelMs) && modelMs <= nowMs ? modelMs : nowMs;
    let sliced: NonNullable<ForecastResponse["points"]> = [];
    for (const raw of candidates) {
      if (!raw?.length) continue;
      const next = sliceForecastPoints(raw, startMs, forecastHorizon + (nowMs - startMs) / 3600_000);
      if (next.length > 0) {
        sliced = next;
        break;
      }
    }
    const fromCurve = forecastSeries(sliced);
    if (fromCurve.median.length > 0) {
      return {
        median: fromCurve.median.map((p) => ({ ...p, x: compressNight(p.x) })),
        band: fromCurve.band.map((p) => ({ ...p, x: compressNight(p.x) })),
      };
    }
    // Ohne Kurve: nur die echten Entscheidungsfenster, nie eine erfundene Linie.
    const windows =
      horizon === "today"
        ? overview?.decide?.windows_today ?? overview?.decide?.windows_week
        : overview?.decide?.windows_week ?? overview?.decide?.windows_today;
    return {
      median: windowForecast(windows, nowMs, forecastHorizon).map((p) => ({ ...p, x: compressNight(p.x) })),
      band: [] as Array<{ x: number; y: [number, number] }>,
    };
  }, [
    forecast?.origin,
    forecast?.published_at,
    forecast?.generated_at,
    nowMs,
    forecast?.points,
    forecast?.points_3d,
    forecast?.points_7d,
    forecastHorizon,
    horizon,
    overview?.decide?.windows_today,
    overview?.decide?.windows_week,
  ]);

  const stats = useMemo(() => computeHistoryStats(activeActualPoints), [activeActualPoints]);
  const window = useMemo(
    () => chartWindow(activeActualPoints, forecastData),
    [activeActualPoints, forecastData],
  );
  // Gap/phase semantics are about real elapsed time, not display distance.
  const realForecastForGaps = useMemo(() => {
    // Rebuild a real-time forecast series for gap reporting only.
    const candidates =
      horizon === "today"
        ? [forecast?.points, forecast?.points_3d, forecast?.points_7d]
        : horizon === "3d"
          ? [forecast?.points_3d, forecast?.points_7d, forecast?.points]
          : [forecast?.points_7d, forecast?.points_3d, forecast?.points];
    const modelMs = Date.parse(forecast?.origin || forecast?.published_at || forecast?.generated_at || "");
    const startMs = Number.isFinite(modelMs) && modelMs <= nowMs ? modelMs : nowMs;
    for (const raw of candidates) {
      if (!raw?.length) continue;
      const next = sliceForecastPoints(raw, startMs, FORECAST_HORIZON_HOURS[horizon] + (nowMs - startMs) / 3600_000);
      if (next.length > 0) return forecastSeries(next);
    }
    return { median: [] as Array<{ x: number; y: number }>, band: [] as Array<{ x: number; y: [number, number] }> };
  }, [forecast?.origin, forecast?.published_at, forecast?.generated_at, nowMs, forecast?.points, forecast?.points_3d, forecast?.points_7d, horizon]);
  // Real-time window for phase/gap semantics and annotation placement logic.
  const realWindow = useMemo(() => chartWindow(activeActualPointsReal, realForecastForGaps), [activeActualPointsReal, realForecastForGaps]);
  const gaps = useMemo(
    () => largestGap(activeActualPointsReal, realForecastForGaps),
    [activeActualPointsReal, realForecastForGaps],
  );

  const forecastMin = useMemo(() => {
    if (!forecastData.median.length) return null;
    let minVal = forecastData.median[0].y;
    for (const pt of forecastData.median) {
      if (pt.y < minVal) minVal = pt.y;
    }
    return minVal;
  }, [forecastData.median]);

  const series = useMemo(() => {
    const list: Array<{
      name: string;
      type?: string;
      data: Array<{ x: number; y: number | null | [number, number] }>;
    }> = [];
    if (forecastData.band.length > 0) {
      list.push({ name: "95-%-Band", type: "rangeArea", data: forecastData.band });
    }
    list.push({
      name: "Ist-Preis",
      type: "area",
      data: activeActualPoints.map((p) => ({ x: p.x, y: p.y })),
    });
    if (forecastData.median.length > 0) {
      list.push({
        name: "Prognose",
        type: "line",
        data: forecastData.median,
      });
    }
    return list;
  }, [activeActualPoints, forecastData]);

  const yBounds = useMemo(() => {
    const values: Array<number | null> = [];
    for (const pt of activeActualPoints) values.push(pt.y);
    for (const pt of forecastData.median) values.push(pt.y);
    for (const pt of forecastData.band) {
      values.push(pt.y[0], pt.y[1]);
    }
    if (stats.median != null && Number.isFinite(stats.median)) {
      values.push(stats.median);
    }
    return computeDynamicYBounds(values, 0.015);
  }, [activeActualPoints, forecastData, stats.median]);

  const options = useMemo<ApexOptions>(() => {
    const recWindow = overview?.decide?.primary?.recommended_window;
    const recStart = recWindow?.start ? compressNight(Date.parse(recWindow.start)) : NaN;
    const recEnd = recWindow?.end ? compressNight(Date.parse(recWindow.end)) : NaN;
    // Grün ist eine Empfehlung und darf nur die Freigabe tragen
    // (decision_ready + aktive Handlung); sonst bleibt das Fenster eine
    // neutrale Modellannahme ohne Empfehlungs-Charakter.
    const recMode = recommendationWindowMode(overview?.decide);

    const xaxisAnnotations: NonNullable<ApexOptions["annotations"]>["xaxis"] = [];
    if (showDetails && realWindow) {
      // Detailzustand: 12-Uhr-Marke je sichtbarem Tag aus dem Berliner
      // Kalender — im 7d-Modus also eine Marke pro Tag statt nur „heute“.
      const noons = berlinNoonsBetween(realWindow.min, realWindow.max);
      const labelled = noons.length <= 2 ? noons : noons.slice(1, -1);
      for (const noonMs of noons) {
        const showLabel = noons.length <= 2 || labelled.includes(noonMs);
        xaxisAnnotations.push({
          x: compressNight(noonMs),
          borderColor: M3_CHART_COLORS.border,
          strokeDashArray: 4,
          label: {
            text: showLabel ? "12:00 Regel" : "",
            orientation: "horizontal",
            position: "bottom",
            offsetY: -6,
            borderColor: M3_CHART_COLORS.border,
            style: {
              color: M3_CHART_COLORS.textSecondary,
              background: M3_CHART_COLORS.surfaceHigh,
              fontSize: "10px",
            },
          },
        });
      }
    }
    if (
      recMode !== "hidden" &&
      Number.isFinite(recStart) &&
      Number.isFinite(recEnd) &&
      recEnd > recStart &&
      (!window || (recStart <= window.max && recEnd >= window.min))
    ) {
      const advice = recMode === "advice";
      xaxisAnnotations.push({
        x: recStart,
        x2: recEnd,
        fillColor: advice ? M3_CHART_COLORS.go : M3_CHART_COLORS.neutral,
        opacity: advice ? 0.14 : 0.07,
        borderColor: advice ? M3_CHART_COLORS.go : M3_CHART_COLORS.neutral,
        label: {
          text: (() => {
            if (!advice) return "Modelliertes Preisfenster — keine Empfehlung";
            const price = recWindow?.expected_price;
            const anchor = overview?.decide?.primary?.station?.price_now;
            const delta = typeof price === "number" && Number.isFinite(price) && typeof anchor === "number" && Number.isFinite(anchor)
              ? (price - anchor) * 100 : null;
            const diff = delta == null ? "" : ` · ${delta < 0 ? "−" : delta > 0 ? "+" : ""}${centsPerLiter(Math.abs(delta))}`;
            return `Empf. ${clockLabel(recWindow?.start)}–${clockLabel(recWindow?.end)}${diff}`;
          })(),
          orientation: "horizontal",
          position: "top",
          offsetY: 4,
          borderColor: advice ? M3_CHART_COLORS.go : "transparent",
          style: advice
            ? {
                color: M3_CHART_COLORS.go,
                background: M3_CHART_COLORS.goContainer,
                fontSize: "10px",
              }
            : {
                color: M3_CHART_COLORS.textMuted,
                background: "transparent",
                fontSize: "9px",
              },
        },
      });
    }

    const origin = Date.parse(forecast?.origin || forecast?.published_at || forecast?.generated_at || "");
    for (const flag of clockFlags({ originMs: origin, nowMs, window: realWindow ?? null })) {
      const color = flag.role === "now" ? M3_CHART_COLORS.neutral : M3_CHART_COLORS.wait;
      xaxisAnnotations.push({
        x: compressNight(flag.x),
        borderColor: color,
        strokeDashArray: 4,
        label: {
          text: flag.text,
          textAnchor: flag.textAnchor,
          offsetX: flag.offsetX,
          offsetY: flag.offsetY,
          style: { color, background: M3_CHART_COLORS.surfaceHigh, fontSize: "10px" },
        },
      });
    }

    const yaxisAnnotations: NonNullable<ApexOptions["annotations"]>["yaxis"] = [];
    if (showDetails && stats.median != null) {
      yaxisAnnotations.push({
        y: stats.median,
        borderColor: M3_CHART_COLORS.neutral,
        strokeDashArray: 4,
        label: {
          text: `Median ${euroPerLiter(stats.median)}`,
          position: "left",
          textAnchor: "start",
          offsetX: 6,
          offsetY: -4,
          borderColor: M3_CHART_COLORS.border,
          style: {
            color: M3_CHART_COLORS.textSecondary,
            background: M3_CHART_COLORS.surfaceHigh,
            fontSize: "10px",
          },
        },
      });
    }

    const pointAnnotations: NonNullable<ApexOptions["annotations"]>["points"] = [];
    if (showDetails && stats.minPt) {
      pointAnnotations.push({
        x: stats.minPt.x,
        y: stats.minPt.y,
        marker: {
          size: 5,
          fillColor: M3_CHART_COLORS.go,
          strokeColor: M3_CHART_COLORS.surface,
          strokeWidth: 2,
        },
        label: {
          text: `Tief ${euroPerLiter(stats.minPt.y)}`,
          offsetY: -12,
          borderColor: M3_CHART_COLORS.go,
          style: {
            color: M3_CHART_COLORS.go,
            background: M3_CHART_COLORS.goContainer,
            fontSize: "10px",
          },
        },
      });
    }

    // Preisplateaus und echte Datenlücken getrennt kennzeichnen: ein lange
    // unveränderter Preis ist eine Aussage, lange ohne Meldung eine Lücke —
    // vorher pauschal „Nachtruhe / keine Änderung“. Datenlücken nur als
    // Fläche; der Text sitzt unter dem Chart („Bestandslücke im Verlauf“).
    // Phasen werden in Echtzeit erkannt (Dauer/Lücke), dann für die Anzeige
    // auf die komprimierte Nacht-Achse abgebildet.
    for (const run of phaseRuns(activeActualPointsReal)) {
      const isGap = run.kind === "gap";
      const layout = phaseBandLabel(run, realWindow ?? null);
      xaxisAnnotations.push({
        x: compressNight(run.start),
        x2: compressNight(run.end),
        fillColor: isGap ? M3_CHART_COLORS.amber : M3_CHART_COLORS.neutral,
        opacity: isGap ? 0.1 : 0.08,
        borderColor: isGap ? M3_CHART_COLORS.amber : M3_CHART_COLORS.neutral,
        strokeDashArray: 4,
        ...(layout
          ? {
              label: {
                text: layout.text,
                orientation: "horizontal" as const,
                position: "top" as const,
                offsetY: layout.offsetY,
                offsetX: layout.offsetX,
                textAnchor: layout.textAnchor,
                borderColor: "transparent",
                style: {
                  color: M3_CHART_COLORS.textMuted,
                  background: "transparent",
                  fontSize: "9px",
                },
              },
            }
          : {}),
      });
    }

    const hasBand = forecastData.band.length > 0;
    const colors = hasBand
      ? [M3_CHART_COLORS.neutral, M3_CHART_COLORS.wait, M3_CHART_COLORS.go]
      : [M3_CHART_COLORS.wait, M3_CHART_COLORS.go];
    const strokeWidths = hasBand ? [0, 2.5, 2.5] : [2.5, 2.5];
    const dashArray = hasBand ? [0, 0, 5] : [0, 5];
    const fillOpacity = hasBand ? [0.18, 0.22, 1] : [0.22, 1];
    const fillTypes = hasBand
      ? (["solid", "gradient", "solid"] as const)
      : (["gradient", "solid"] as const);

    // Tankstellenpreise ändern sich diskret zu Meldezeitpunkten — der
    // Ist-Verlauf ist deshalb in allen Horizonten eine Stufenlinie.
    const istCurve = "stepline";
    const strokeCurves = hasBand
      ? (["straight", istCurve, "smooth"] as const)
      : ([istCurve, "smooth"] as const);

    return {
      chart: {
        id: "overview-price-history",
        type: "line",
        toolbar: { show: false },
        parentHeightOffset: 0,
      },
      grid: {
        padding: {
          top: 14,
          right: 12,
          bottom: 6,
          left: 8,
        },
      },
      colors,
      stroke: {
        curve: [...strokeCurves],
        width: strokeWidths,
        dashArray,
      },
      fill: {
        type: [...fillTypes],
        opacity: fillOpacity,
        gradient: {
          shadeIntensity: 1,
          opacityFrom: 0.28,
          opacityTo: 0.02,
          stops: [0, 95, 100],
        },
      },
      xaxis: {
        type: "datetime",
        min: window?.min,
        max: window?.max,
        labels: {
          datetimeUTC: false,
          format: horizon === "today" ? "HH:mm" : "dd.MM HH:mm",
          formatter: (value: string, timestamp?: number) => {
            const ts = typeof timestamp === "number" && Number.isFinite(timestamp) ? timestamp : Number(value);
            if (!Number.isFinite(ts)) return String(value ?? "");
            const real = expandNight(ts);
            return new Intl.DateTimeFormat("de-DE", {
              timeZone: "Europe/Berlin",
              ...(horizon === "today"
                ? { hour: "2-digit", minute: "2-digit", hourCycle: "h23" as const }
                : { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" as const }),
            }).format(new Date(real));
          },
        },
      },
      yaxis: {
        min: yBounds.min,
        max: yBounds.max,
        tickAmount: 5,
        forceNiceScale: false,
        labels: {
          formatter: (val: number) => euroPerLiter(val),
        },
      },
      tooltip: {
        x: {
          formatter: (value: number) => {
            const real = expandNight(typeof value === "number" ? value : Number(value));
            return new Intl.DateTimeFormat("de-DE", {
              timeZone: "Europe/Berlin",
              day: "2-digit",
              month: "2-digit",
              hour: "2-digit",
              minute: "2-digit",
              hourCycle: "h23",
            }).format(new Date(real));
          },
        },
        y: {
          formatter: (val: number) => euroPerLiter(val),
        },
      },
      annotations: {
        xaxis: xaxisAnnotations,
        yaxis: yaxisAnnotations,
        points: pointAnnotations,
      },
      legend: {
        show: false,
      },
    };
  }, [
    overview?.decide,
    forecast?.origin,
    forecast?.published_at,
    forecast?.generated_at,
    nowMs,
    overview?.decide?.primary?.station?.price_now,
    activeActualPoints,
    activeActualPointsReal,
    forecastData,
    window,
    realWindow,
    stats,
    horizon,
    yBounds.min,
    yBounds.max,
    showDetails,
  ]);

  const count = activeActualPoints.length;
  const forecastCount = forecastData.median.length;
  const historyMissing = horizon !== "today" && seriesState === "error";
  const historyLoading = horizon !== "today" && seriesState === "loading";
  const subtitle = [
    `${count} Messpunkte`,
    horizon === "today"
      ? null
      : `${Math.round(HISTORY_HORIZON_HOURS[horizon] / 24)} Tage zurück`,
    forecastCount > 0 ? `Prognose ${Math.round(forecastHorizon)} h` : null,
  ]
    .filter(Boolean)
    .join(" · ");

  const subtitleNode = historyLoading ? (
    <span className="price-chart-loading">
      <Loader2 size={12} className="spin-icon" aria-hidden="true" />
      <span>{subtitle}</span>
    </span>
  ) : (
    subtitle
  );

  /**
   * P0-Lückenvertrag im Text: Liegt die letzte echte Messung lange zurück,
   * sagt das Chart das ausdrücklich — der gezeichnete Stand ist dann eine
   * alte Beobachtung, keine flache Fortschreibung bis „jetzt“.
   */
  const lastObservation = (() => {
    const last = activeActualPoints.at(-1);
    if (!last) return null;
    const realLastMs = Date.parse(last.timestamp);
    if (!Number.isFinite(realLastMs)) return null;
    const ageMinutes = Math.max(0, Math.round((nowMs - realLastMs) / 60_000));
    if (ageMinutes < 120) return null;
    return `letzte Messung ${ageLabel(last.timestamp, nowMs)}`;
  })();

  const gapHint =
    gaps.largestGapHours >= 6 && gaps.between
      ? `Bestandslücke im Verlauf: ${Math.round(gaps.largestGapHours)} h ohne Messung${
          gaps.between === "ist" ? " (Ist-Linie)" : " (Prognose)"
        }.`
      : null;

  /**
   * Verworfene Einzelzeilen der Serie (fremde Station, Zeitfenster, unlesbar).
   *
   * Sie erscheinen **nicht** als `y: null`, sondern als Abwesenheit. Genau
   * deshalb muss dieser Hinweis unabhängig von `gapHint` stehen: Liegen die
   * verworfenen Zeilen am Rand des Fensters, entsteht keine Lücke *zwischen*
   * zwei Punkten — die Kurve beginnt einfach später. Ohne diesen Satz wäre die
   * fehlende Messung unsichtbar, und der Chart sähe vollständig aus.
   */
  const skippedSeries = horizon === "today" ? null : extendedSeries?.skipped_points;
  const skippedTotal = skippedSeries
    ? (skippedSeries.foreign_station ?? 0) +
      (skippedSeries.out_of_window ?? 0) +
      (skippedSeries.unreadable ?? 0)
    : 0;
  const skippedHint =
    skippedTotal > 0 && skippedSeries
      ? `Unlesbare Messzeilen ausgeblendet: ${skippedTotal} (${
          [
            skippedSeries.foreign_station ? `${skippedSeries.foreign_station} fremde Station` : null,
            skippedSeries.out_of_window ? `${skippedSeries.out_of_window} außerhalb des Zeitfensters` : null,
            skippedSeries.unreadable ? `${skippedSeries.unreadable} ohne gültigen Zeitstempel` : null,
          ]
            .filter(Boolean)
            .join(" · ")
        }).`
      : null;

  return (
    <M3Card
      eyebrow="Preisverlauf"
      title="Tages- & Horizontverlauf"
      subtitle={subtitleNode}
      actions={
        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
          <button
            type="button"
            className="inline-link"
            aria-pressed={showDetails}
            onClick={() => setShowDetails((prev) => !prev)}
            title="Regelgrenzen, Median und Tiefpunkt einblenden"
            style={{ fontSize: "11px" }}
          >
            {showDetails ? "Details verbergen" : "Details"}
          </button>
          <SegmentedButton
            options={HORIZON_OPTIONS}
            value={horizon}
            onChange={setHorizon}
            ariaLabel="Zeitraum wählen"
            size="sm"
          />
        </div>
      }
      className="day-curve-card"
    >
      <div className="price-chart-body" aria-busy={historyLoading}>
        {historyMissing ? (
          <div className="empty-state price-curve-empty" role="status">
            <span>
              Verlauf der letzten {Math.round(HISTORY_HORIZON_HOURS[horizon] / 24)} Tage nicht lesbar
              — Code: {seriesError ?? "influx_read_failed"}.
            </span>
            <span className="muted-line">
              {forecastCount > 0
                ? "Die Prognose bleibt sichtbar; der Ist-Verlauf fehlt."
                : "Es wird keine 24-Stunden-Linie als Ersatz gestreckt."}
            </span>
          </div>
        ) : count > 0 || forecastCount > 0 ? (
          <>
            <ApexChart
              type={"line"}
              series={series}
              options={options}
              height={260}
              className="price-curve"
              ariaLabel={`Preisverlauf mit ${count} Messpunkten`}
            />
            <div className="chart-legend">
              <span className="legend-series">
                <i className="legend-swatch legend-swatch-actual" aria-hidden="true" />
                Aktueller Ist-Preis <b className="numeric">{euroPerLiter(stats.current)}</b>
              </span>
              <span>
                Zeitraum-Tief <b className="numeric">{euroPerLiter(stats.min)}</b>
              </span>
              <span>
                Median <b className="numeric">{euroPerLiter(stats.median)}</b>
              </span>
              {forecastMin != null && (
                <span className="legend-series">
                  <i className="legend-swatch legend-swatch-forecast" aria-hidden="true" />
                  Prognose-Tief <b className="numeric">{euroPerLiter(forecastMin)}</b>
                </span>
              )}
              {forecastData.band.length > 0 && (
                <span className="legend-series">
                  <i className="legend-swatch legend-swatch-band" aria-hidden="true" />
                  95-%-Band
                </span>
              )}
              <span>
                Stand <b className="numeric">{clockLabel(activeActualPoints.at(-1)?.timestamp)}</b>
                {lastObservation ? ` · ${lastObservation}` : ""}
              </span>
              {activeActualPoints.length > 0 && stats.validCount < activeActualPoints.length && (
                <span title="Geschlossene Meldungen tragen keinen Preis und erscheinen als Lücke">
                  dicht <b className="numeric">{percentLabel((stats.validCount / activeActualPoints.length) * 100, 0)}</b>
                </span>
              )}
            </div>
            {gapHint && (
              <p className="muted-line" data-testid="price-history-gap-hint">
                {gapHint}
              </p>
            )}
            {skippedHint && (
              <p className="muted-line" data-testid="price-history-skipped-hint">
                {skippedHint}
              </p>
            )}
          </>
        ) : historyLoading || (loading && !overview) ? (
          <div className="empty-state price-curve-empty" aria-busy="true">
            <span className="price-chart-loading">
              <Loader2 size={16} className="spin-icon" aria-hidden="true" />
              <span>
                {historyLoading
                  ? `Verlauf der letzten ${Math.round(HISTORY_HORIZON_HOURS[horizon] / 24)} Tage wird geladen …`
                  : "Preisverlauf wird geladen …"}
              </span>
            </span>
          </div>
        ) : (
          <div className="empty-state price-curve-empty" role="status">
            {dayMismatch
              ? `Der Tagesverlauf gehört zu einer anderen Station — für diese Auswahl wird keine Ist-Kurve gezeichnet.`
              : HORIZON_EMPTY_HINT[horizon]}
          </div>
        )}
      </div>
    </M3Card>
  );
}
