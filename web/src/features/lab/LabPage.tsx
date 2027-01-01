import { useEffect, useState } from "react";
import { ApiError, withQuery } from "../../api/client";
import type {
  AdviceDiaryResponse,
  DecisionResponse,
  ForecastResponse,
  HeatmapResponse,
  ModelHistoryPointsResponse,
  SelectionResponse,
  SeriesResponse,
  StatsSummaryResponse,
  StationsResponse,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, M3Chip, StatTile } from "../../components/ui/index";
import { centsPerLiter, countLabel, dateLabel, deNumber, percentLabel } from "../../utils/format";
import { ForecastVsActualChart, type Horizon } from "./ForecastVsActualChart";
import { WeeklyHeatmapChart } from "./WeeklyHeatmapChart";
import { CalibrationChart } from "./CalibrationChart";
import { DecisionLogTable } from "./DecisionLogTable";
import { LabDiagnosis } from "./LabDiagnosis";
import { ReleaseChecklist } from "./ReleaseChecklist";
import { allGreen, buildReleaseChecks, firstUnmetReleaseCheck, validGateTarget } from "./releaseGate";
import { decisionModeLabel, decisionProbabilityModeOf } from "./logic";
import { ModelHistoryCard } from "./ModelHistoryCard";
import { useLabResource } from "./useLabResource";
import {
  labStageKeys,
  shouldLoadLabResource,
  type LabResourceKey,
} from "./loadPlan";
import "../feature-pages.css";

type Obj = Record<string, unknown>;
const obj = (v: unknown): Obj =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const label = (v: unknown) => (v == null || v === "" ? "—" : String(v));
const metric = (v: unknown, digits = 2) => deNumber(num(v), digits);

function brierIntervalReason(live: Obj): string {
  const interval = live.gate_skill_diff_ci;
  if (!Array.isArray(interval)) return "Intervall nicht verfügbar";
  const low = num(interval[0]);
  const high = num(interval[1]);
  if (low === null || high === null) return "Intervall nicht verfügbar";
  return low <= 0 && high >= 0 ? "Intervall enthält 0" : "Nachweis noch offen";
}

const hasStations = (value: StationsResponse) => Array.isArray(value.stations);
const hasSelection = (value: SelectionResponse) => Array.isArray(value.stations);
const hasDiary = (value: AdviceDiaryResponse) => Array.isArray(value.entries);
const hasPoints = (value: SeriesResponse | ForecastResponse) => Array.isArray(value.points);
const hasHeat = (value: HeatmapResponse) => Array.isArray(value.matrix);

/**
 * Anker des Labor-Links (`#lab-heatmap` usw.) und einmaliges „weiter als der
 * erste Bildschirm gescrollt“. Zusammen steuern sie, welche Ressourcen
 * geladen werden; ohne beides bleibt es beim Kern-Paket.
 */
function useLabStage(): { anchor: string; stageKeys: Set<LabResourceKey>; unlocked: boolean } {
  const [anchor, setAnchor] = useState(() =>
    typeof window === "undefined" ? "" : window.location.hash.replace(/^#/, ""),
  );
  const [unlocked, setUnlocked] = useState(false);
  useEffect(() => {
    const onHash = () => setAnchor(window.location.hash.replace(/^#/, ""));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    if (unlocked || typeof window === "undefined") return;
    const onScroll = () => {
      if (window.scrollY > 480) {
        setUnlocked(true);
        window.removeEventListener("scroll", onScroll);
      }
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [unlocked]);
  return { anchor, stageKeys: labStageKeys(anchor), unlocked };
}

/** Anker, die den sekundären Verlauf-Abschnitt (Protokoll + Historie) öffnen. */
const SECONDARY_ANCHORS = new Set(["lab-secondary", "lab-decisionlog", "lab-modelhistory"]);

export function LabPage({
  decision,
  decisionStale = false,
}: {
  decision?: DecisionResponse | null;
  decisionStale?: boolean;
}) {
  const { city, fuel, refreshKey, pollingInterval } = useAppContext();
  const [heatKind, setHeatKind] = useState<"level" | "probability">("level");
  const [heatModeChosen, setHeatModeChosen] = useState(false);
  const [chosenStation, setChosenStation] = useState<{ scope: string; id: string } | null>(null);
  const [outcome, setOutcome] = useState("");
  const [jobRefreshTick, setJobRefreshTick] = useState(0);
  // Paket C (0.90.0): Der Horizont liegt hier, damit die Alt/Neu-Vergleichs-
  // kennzahl (`model_history/compare?hours=`) auf demselben Fenster rechnet
  // wie das Chart; die Alt-Kurve fließt als `comparison` ins Chart ein.
  const [chartHorizon, setChartHorizon] = useState<Horizon>("24h");
  const [comparison, setComparison] = useState<ModelHistoryPointsResponse | null>(null);
  const horizonHours: 24 | 72 | 168 =
    chartHorizon === "24h" ? 24 : chartHorizon === "3d" ? 72 : 168;
  const filterScope = JSON.stringify([city, fuel]);
  const refresh = String(refreshKey);
  const summaryRefresh = JSON.stringify([refreshKey, jobRefreshTick]);
  // Bedarfsgerecht: Kern (Güte, Prognose vs. Ist) sofort; Heatmap, Tagebuch,
  // Selektion und Diagnose erst, wenn der Bereich sichtbar wird oder ein
  // Anker sie verlangt. `null`-Pfad = kein Request, kein Polling.
  const { anchor, stageKeys, unlocked } = useLabStage();
  const load = (key: LabResourceKey) => shouldLoadLabResource(key, stageKeys, unlocked);
  // Sekundärer Abschnitt: geschlossen als Standard; ein Deep-Link auf einen
  // seiner Anker (#lab-secondary/#lab-decisionlog/#lab-modelhistory) öffnet ihn.
  const [secondaryOpen, setSecondaryOpen] = useState(
    () => typeof window !== "undefined" && SECONDARY_ANCHORS.has(window.location.hash.replace(/^#/, "")),
  );
  useEffect(() => {
    if (SECONDARY_ANCHORS.has(anchor)) setSecondaryOpen(true);
  }, [anchor]);
  const statsResource = useLabResource<StatsSummaryResponse>(
    load("stats") ? withQuery("stats/summary", { fuel, city }) : null,
    summaryRefresh,
    pollingInterval,
  );
  const diaryResource = useLabResource<AdviceDiaryResponse>(
    // Ein gewählter Auswertungsfilter ist eine Nutzeraktion: ab dann gehört
    // das Tagebuch zu den gebrauchten Daten, unabhängig vom Scrollstand.
    load("diary") || Boolean(outcome)
      ? withQuery("advice/diary", { limit: 50, outcome })
      : null,
    summaryRefresh,
    pollingInterval,
    hasDiary,
    JSON.stringify([city, fuel, outcome]),
  );
  const selectionResource = useLabResource<SelectionResponse>(
    load("selection") ? withQuery("selection", { fuel, city }) : null,
    summaryRefresh,
    pollingInterval,
    hasSelection,
  );
  const stationsResource = useLabResource<StationsResponse>(
    load("stations") ? withQuery("stations", { fuel, city }) : null,
    refresh,
    pollingInterval,
    hasStations,
  );
  const stationsList = stationsResource.data?.stations ?? [];
  const preferred = stationsList.find((station) => chosenStation?.scope === filterScope && station.station_id === chosenStation.id)
    ?? stationsList.find((station) => station.fresh) ?? stationsList[0];
  const selectedStationId = preferred?.station_id ?? "";
  const effectiveCity = city || preferred?.city || stationsResource.data?.cities?.[0] || "";
  const stationCity = preferred?.city || effectiveCity;
  const detail = selectedStationId && stationCity ? { city: stationCity, station_id: selectedStationId, fuel } : null;
  const forecastResource = useLabResource<ForecastResponse>(detail ? withQuery("forecast", detail) : null, refresh, pollingInterval, hasPoints);
  const seriesResource = useLabResource<SeriesResponse>(detail ? withQuery("series", { ...detail, hours: 168 }) : null, refresh, pollingInterval, hasPoints);
  const heatResource = useLabResource<HeatmapResponse>(
    // Ein Moduswechsel im Chart ist eine Aktion: ab dann wird die Heatmap
    // wirklich gebraucht (vorher wird nur das Nötigste geladen).
    effectiveCity && (load("heatmap") || heatModeChosen)
      ? withQuery("heatmap", {
          city: effectiveCity,
          fuel,
          kind: heatKind,
          weeks: 6,
          basis: heatKind === "probability" ? "hour" : undefined,
        })
      : null,
    refresh,
    pollingInterval,
    hasHeat,
  );
  const { data: stats } = statsResource;
  const { data: diary } = diaryResource;
  const gateDecision = decisionStale ? null : decision ?? null;
  const { data: selection } = selectionResource;
  const { data: forecast } = forecastResource;
  const { data: series } = seriesResource;
  const { data: heat } = heatResource;
  const heatError = heatResource.error;
  const heatLoadError = heatError && !heat ? (heatError instanceof ApiError ? (heatError.code ?? `http_${heatError.status || "error"}`) : "backend_unavailable") : !effectiveCity && stationsResource.error ? "unknown_city" : null;
  const resources = [statsResource, diaryResource, selectionResource, stationsResource, forecastResource, seriesResource, heatResource];
  const stale = resources.some((resource) => resource.stale);
  const unavailable = resources.some((resource) => resource.error && !resource.data);

  const backtest = obj(stats?.backtest);
  const backtestTotals = obj(backtest.totals);
  const qualityMetrics = obj(stats?.quality_metrics);
  const liveStats = stats?.live_advice ?? stats?.live ?? stats?.advice;
  const live = obj(liveStats);
  // Die Kohorte zuerst: `reliability` zählt alle Kohorten seit Beginn und
  // darf nicht als „Aktive Kohorte“ erscheinen.
  const cohortBins = Array.isArray(live.gate_reliability_bins) && live.gate_reliability_bins.length > 0;
  const bins = cohortBins
    ? (live.gate_reliability_bins as Obj[])
    : Array.isArray(live.reliability)
      ? (live.reliability as Obj[])
      : [];
  const gateContext = obj(live.gate_context ?? stats?.gate_context);
  const cohortSummary = [
    gateContext.fuel,
    gateContext.calibration_mode,
    gateContext.decision_contract,
  ]
    .filter((value): value is string => typeof value === "string" && value.length > 0)
    .join(" · ");

  const brierValue = num(
    live.brier_score ??
      live.brier ??
      live.brier_30d ??
      live.gate_brier ??
      live.brier_all ??
      qualityMetrics.brier_score ??
      backtest.brier,
  );
  const maeCtValue = num(
    backtestTotals.mae_ct ??
      backtest.mae_ct ??
      qualityMetrics.mae_ct ??
      live.mae_ct ??
      forecast?.metrics?.mae_ct,
  );
  const isProvisional = Boolean(
    live.provisional ?? backtestTotals.provisional ?? qualityMetrics.provisional,
  );
  const gateNValue = num(live.gate_n);
  const gateN = gateNValue !== null && gateNValue >= 0 ? gateNValue : null;
  const sampleN = gateN;
  const cohortWinsValue = num(live.gate_wins);
  const cohortWins =
    cohortWinsValue !== null && cohortWinsValue >= 0 && gateN !== null && cohortWinsValue <= gateN
      ? cohortWinsValue
      : null;
  const cohortHitRate =
    gateN != null && gateN > 0 && cohortWins != null && cohortWins <= gateN
      ? cohortWins / gateN
      : null;
  const rawGateTarget = num(live.min_recommendations ?? live.gate_min_n ?? live.gate_target_n);
  const gateTarget = validGateTarget(rawGateTarget);
  const releaseReady = typeof live.release_ready === "boolean" ? live.release_ready : null;
  const releaseEarly =
    releaseReady === true && live.calibrated_early === true && live.calibrated !== true;
  const releaseChecks = buildReleaseChecks(liveStats, gateDecision, gateN, gateTarget);
  const priceStepCheck = releaseChecks.find((check) => check.id === "price_step");
  const priceStepBlocked = priceStepCheck?.passed === false;
  const firstOpenCheck = firstUnmetReleaseCheck(releaseChecks);
  const releaseFullyGreen = allGreen(releaseChecks);
  const releaseBlocked = releaseReady === true && firstOpenCheck !== null;
  const releaseStatisticalOnly =
    releaseReady === true && !releaseFullyGreen && !releaseBlocked;
  const releaseNonGreenLabel = releaseEarly
    ? "Vorläufig freigegeben"
    : "Statistisch freigegeben";
  const skillPendingReason = brierIntervalReason(live);
  const skillPendingDetail = `Stichprobe erreicht. Brier-Skill noch nicht nachgewiesen (${skillPendingReason}).`;
  const gateStatusSummary = gateN === null
    ? "Stichprobenstand nicht verfügbar."
    : gateTarget === null
      ? "Stichprobenziel nicht verfügbar."
      : gateN < gateTarget
        ? "Stichprobe wird gesammelt."
      : firstOpenCheck?.id === "skill"
        ? skillPendingDetail
        : firstOpenCheck?.detail
          ?? (releaseFullyGreen
            ? "Freigegeben."
            : releaseStatisticalOnly
              ? `${releaseNonGreenLabel}; operative Nachweise sind noch nicht vollständig grün.`
              : releaseReady === false
                ? "Prüfung offen."
                : "Freigabestatus nicht verfügbar.");
  const estimatedDaysRemaining = num(
    live.estimated_days_remaining ??
      gateContext.estimated_days_remaining ??
      stats?.estimated_days_remaining,
  );

  const diaryEntries = diary?.entries ?? [];
  const hasLiveSummaryCounts = live.n != null || live.n_void != null || live.wins != null;
  const breakdown = {
    win: hasLiveSummaryCounts ? (num(live.wins) ?? 0) : diaryEntries.filter((e) => e.outcome === "win").length,
    loss: hasLiveSummaryCounts ? (num(live.losses) ?? 0) : diaryEntries.filter((e) => e.outcome === "loss").length,
    tie: hasLiveSummaryCounts ? (num(live.ties) ?? 0) : diaryEntries.filter((e) => e.outcome === "tie").length,
    void: hasLiveSummaryCounts
      ? (num(live.n_void ?? live.voids) ?? 0)
      : diaryEntries.filter((e) => (e.outcome === "void" && e.void_reason !== "gray_zone") || !e.outcome).length,
  };

  const selectedStationStats =
    selection?.stations?.find((s) => s.station_id === selectedStationId) ?? selection?.stations?.[0];
  const deltaSummary =
    selectedStationStats?.delta_ct != null
      ? `${centsPerLiter(selectedStationStats.delta_ct)}${
          selectedStationStats.ci_lo != null && selectedStationStats.ci_hi != null
            ? ` [${centsPerLiter(selectedStationStats.ci_lo)} … ${centsPerLiter(selectedStationStats.ci_hi)}]`
            : ""
        }`
      : backtest.delta_hat != null
        ? centsPerLiter(num(backtest.delta_hat))
        : null;
  // Der EW-Median steuert Regime/Ranking, ist aber kein zweiter Intervall-
  // Schätzer. Deshalb separat und ausdrücklich ohne das delta_ct-KI anzeigen.
  const deltaEwSummary =
    selectedStationStats?.delta_ew_ct != null
      ? `${centsPerLiter(selectedStationStats.delta_ew_ct)} · Punktschätzer, kein EW-KI`
      : null;
  const rawLawFloor =
    (typeof backtest.law_floor === "string" && backtest.law_floor) ||
    forecast?.law_floor ||
    selection?.law_floor ||
    heat?.law_floor ||
    null;
  const picp95 = num(stats?.quality_metrics?.picp_95 ?? forecast?.metrics?.picp95_pct);
  // Hochrechnung nur mit belastbarer, positiver Fallrate aus abgeschlossenen
  // Tagen (Schätzung des Servers). Ohne Rate bleibt der Status neutral —
  // „100 − n“ als Tageszahl zu lesen wäre eine erfundene Laufzeit.
  const remainingDays =
    estimatedDaysRemaining != null &&
    Number.isFinite(estimatedDaysRemaining) &&
    estimatedDaysRemaining > 0
      ? Math.max(1, Math.round(estimatedDaysRemaining))
      : null;
  const calibrationMode =
    typeof gateContext.calibration_mode === "string" && gateContext.calibration_mode
      ? gateContext.calibration_mode
      : null;
  const picpDisplay =
    picp95 != null
      ? `${percentLabel(picp95, 1)} (Ziel: ≥ 90 %${
          calibrationMode === "raw" || sampleN === null || gateTarget === null || sampleN < gateTarget
            ? " · unkalibrierter Roh-Modus"
            : ""
        })`
      : null;
  const releaseTileDelta = priceStepBlocked
    ? "Empfehlung pausiert"
    : releaseBlocked
      ? "Prüfung offen"
      : releaseStatisticalOnly
      ? releaseNonGreenLabel
      : releaseFullyGreen
        ? "Freigegeben"
        : sampleN === null || gateTarget === null
          ? "Status unbekannt"
          : sampleN >= gateTarget
            ? releaseReady === false
              ? "Prüfung offen"
              : "Status unbekannt"
            : "Sammelt Daten";
  const releaseTileDetail = priceStepBlocked
    ? priceStepCheck?.detail ?? "Empfehlung pausiert."
    : releaseBlocked
      ? firstOpenCheck?.detail ?? "Prüfung offen."
      : releaseStatisticalOnly
      ? `${releaseNonGreenLabel}; operative Nachweise sind noch nicht vollständig grün.`
      : releaseFullyGreen
        ? "Freigegeben."
        : sampleN === null || gateTarget === null
          ? "Stichprobenstand oder Ziel nicht verfügbar."
          : sampleN >= gateTarget
            ? releaseReady === false
              ? firstOpenCheck?.id === "skill"
                ? skillPendingDetail
                : firstOpenCheck?.detail ?? "Prüfung offen."
              : "Freigabestatus nicht verfügbar."
            : remainingDays != null
              ? `Hochrechnung: ~${countLabel(remainingDays)} Tage`
              : "Keine belastbare Tagesprognose";
  const releaseTileTone = releaseFullyGreen
    ? "go"
    : releaseBlocked || releaseStatisticalOnly || priceStepBlocked
      ? "wait"
      : "neutral";

  // UI-Cleanup: Banner-Klartext. Die Freigabestufe steht hier ohne Zähler —
  // der Stichprobenstand steht im Tile, nicht doppelt. Der Entscheidungs-
  // Modus (was das Modell vorhersagt) ist bewusst getrennt von der Stufe
  // (wie weit die Kalibrierung ist) ausgewiesen.
  const gateStageValue = typeof live.gate_stage === "string" ? live.gate_stage : null;
  // Ohne explizite Stufe aus der Freigabe ableiten, statt „Sammeln“ zu zeigen.
  const bannerReadyUnknownStage = gateStageValue === null && releaseReady === true;
  const bannerStageTone: "go" | "wait" | "neutral" =
    gateStageValue === "calibrated" || (bannerReadyUnknownStage && !releaseEarly)
      ? "go"
      : gateStageValue === "calibrated_early" || (bannerReadyUnknownStage && releaseEarly)
        ? "wait"
        : "neutral";
  const bannerStageLabel =
    gateStageValue === "calibrated"
      ? "Aktiv — voll kalibriert"
      : gateStageValue === "calibrated_early"
        ? "Aktiv — vorläufig kalibriert"
        : bannerReadyUnknownStage
          ? releaseEarly
            ? "Aktiv — vorläufig kalibriert"
            : "Aktiv — Freigabe wirksam"
          : "Sammeln — Kalibrierung ausstehend";
  const decisionMode = decisionProbabilityModeOf(
    typeof gateContext.model_contract === "string" ? gateContext.model_contract : null,
  );
  // Aufteilung des Stichproben-Zählers: Live-Läufe vs. nachgerechnete Historie.
  const replaySplitN = num(live.gate_n_replay ?? live.replay_n);
  const liveSplitN = num(live.gate_n_live);
  const sampleSplitText =
    replaySplitN != null || liveSplitN != null
      ? `${countLabel(liveSplitN ?? 0)} live · ${countLabel(replaySplitN ?? 0)} nachgerechnet`
      : null;
  // Brier im Vergleich zur Basisreferenz (gleiche Evidenz wie im Prüfstand).
  const skillDiff = num(live.gate_skill_diff);
  const skillCiLow = num(Array.isArray(live.gate_skill_diff_ci) ? live.gate_skill_diff_ci[0] : null);
  const skillCiHigh = num(Array.isArray(live.gate_skill_diff_ci) ? live.gate_skill_diff_ci[1] : null);
  const skillRefBase = num(live.gate_ref_base);
  const brierTileDelta = skillDiff != null ? `Δ ${deNumber(skillDiff, 2)} vs. Basis` : undefined;
  const brierTileDetail = [
    skillRefBase != null ? `Basis (Vergleichsmodell): ${metric(skillRefBase, 3)}` : null,
    skillCiLow != null && skillCiHigh != null
      ? `Intervall ${deNumber(skillCiLow, 2)} … ${deNumber(skillCiHigh, 2)}`
      : null,
    brierValue != null ? "kleiner ist besser" : "Messung wird aufgebaut",
  ]
    .filter(Boolean)
    .join(" · ");
  const picpTileDetail = picp95 != null
    ? `Anteil der 95-%-Intervalle, die den Ist-Preis trafen (Ziel ≥ 90 %)${calibrationMode === "raw" ? " · Rohmodell: Intervalle noch nicht geweitet" : ""}`
    : "Messung wird aufgebaut";
  const sampleTileDetail = [
    sampleSplitText,
    sampleN === null || gateTarget === null ? null : releaseTileDetail,
  ]
    .filter(Boolean)
    .join(" · ") || "Stichprobe wird geladen …";

  return (
    <div className="feature-stack">
      <h2 className="sr-only">Empirische Güte</h2>

      {/* (1) Freigabe-Banner: eine Zeile — Stufe, was das Modell vorhersagt,
          und der erste offene Nachweis. Immer gerendert (Platzhalter ohne
          Daten), damit der spätere Inhalt keinen Layout-Sprung erzeugt. */}
      <div
        className="lab-status-banner"
        data-gate-state={releaseTileTone === "go" ? "green" : releaseTileTone === "wait" ? "wait" : "collect"}
      >
        {stats ? (
          <>
            <M3Chip tone={bannerStageTone}>{bannerStageLabel}</M3Chip>
            <span className="lab-status-banner-mode">
              Wahrscheinlichkeit: {decisionModeLabel(decisionMode)}
            </span>
            {firstOpenCheck && (
              <span className="lab-status-banner-open">Offen: {firstOpenCheck.label}</span>
            )}
            {!firstOpenCheck && releaseFullyGreen && (
              <span className="lab-status-banner-open">Alle Nachweise grün</span>
            )}
          </>
        ) : (
          <span className="lab-status-banner-mode">Freigabestatus wird geladen …</span>
        )}
      </div>

      {/* (1b) Drei Kacheln: Güte gegen Basis, Intervall-Treffer, Stichprobe
          inkl. Live-/Replay-Aufteilung. Platz ist reserviert (Kachelhöhe +
          zweizeiliger Detailtext), damit der Daten-Nachschub nichts verschiebt. */}
      <div className="lab-kpi-row">
        <StatTile
          label="Brier-Score"
          value={metric(brierValue, 3)}
          delta={brierTileDelta ?? (brierValue != null && isProvisional ? "vorläufig" : undefined)}
          deltaTone={skillDiff != null && skillDiff > 0 ? "go" : "neutral"}
          detail={brierTileDetail || "Genauigkeit der Wahrscheinlichkeiten · kleiner ist besser"}
        />
        <StatTile
          label="95-%-Band (PICP)"
          value={picp95 != null ? percentLabel(picp95, 1) : "—"}
          detail={picpTileDetail}
        />
        <StatTile
          label="Stichprobe"
          value={
            sampleN != null
              ? `${countLabel(sampleN)} von ${countLabel(gateTarget)}`
              : "—"
          }
          delta={releaseTileDelta}
          deltaTone={releaseTileTone}
          detail={sampleTileDetail}
          progress={{
            value: sampleN ?? 0,
            max: gateTarget ?? 100,
            label: "Fortschritt der Stichprobe",
          }}
        />
      </div>

      {/* (3) Diagnostik-Charts. Alle asynchronen Textblöcke (Prüfstand,
          Protokoll, Historie) stehen bewusst darunter — stünde etwas
          Textlastiges oberhalb, würde jeder Nachschub die Charts nach unten
          schieben (gemessen: CLS 0,12–0,17 auf ?tab=labor, Budget 0,1). */}
      <div className="feature-grid">
        <ForecastVsActualChart
          forecast={forecast}
          series={series}
          stations={stationsList}
          selectedStationId={selectedStationId}
          onSelectStation={(id) => setChosenStation({ scope: filterScope, id })}
          comparison={comparison}
          horizon={chartHorizon}
          onHorizonChange={setChartHorizon}
        />
        <WeeklyHeatmapChart
          id="lab-heatmap"
          heat={heat}
          loadErrorCode={heatLoadError}
          kind={heatKind}
          onKindChange={(next) => {
            setHeatModeChosen(true);
            setHeatKind(next);
          }}
        />
        <CalibrationChart id="lab-calibration" bins={bins} scope={cohortBins ? "cohort" : "all"} />
      </div>

      {/* (2) Freigabe-Prüfstand: kompakte Statuszeilen, ein offener Grund je
          Zeile — dieselben Nachweise, die die Freigabe tatsächlich prüft. */}
      <M3Card eyebrow="Freigabe" title="Nachweise im Überblick">
        <ReleaseChecklist
          live={liveStats}
          decision={gateDecision}
          gateN={gateN}
          target={gateTarget}
        />
        {firstOpenCheck && (
          <p className="muted-line release-open-summary">
            Offen: {firstOpenCheck.id === "skill"
              ? `Brier-Skill (${skillPendingReason}).`
              : `${firstOpenCheck.label} (${firstOpenCheck.detail})`}
          </p>
        )}
      </M3Card>

      {/* (4) Allzeitbilanz direkt neben der Diagnose: die Bewertungszahlen
          (richtig/daneben/unentschieden/nicht bewertbar) und die Diagnose-
          Aktionen (Diagnose kopieren, Ursache prüfen) stehen beieinander. */}
      <div className="lab-diagnosis-row">
        <M3Card eyebrow="Bilanz" title="Allzeitbilanz · Ergebnis-Aufschlüsselung">
          <dl className="kv-list">
            <div>
              <dt title="Empfehlung traf zu">Richtig</dt>
              <dd className="numeric">{countLabel(breakdown.win)}</dd>
            </div>
            <div>
              <dt title="Empfehlung lag daneben">Daneben</dt>
              <dd className="numeric">{countLabel(breakdown.loss)}</dd>
            </div>
            <div>
              <dt title="Differenz lag auf der ±1,0 ct/L-Grenze">Unentschieden</dt>
              <dd className="numeric">{countLabel(breakdown.tie)}</dd>
            </div>
            <div>
              <dt title="Ohne bewertbare Vergleichsdaten">Nicht bewertbar</dt>
              <dd className="numeric">{countLabel(breakdown.void)}</dd>
            </div>
          </dl>
          {cohortWins != null && gateN != null && (
            <p className="muted-line lab-balance-summary">
              Treffer: {countLabel(cohortWins)} von {countLabel(gateN)} bewerteten
              Empfehlungen waren richtig
              {cohortHitRate != null ? ` (${percentLabel(cohortHitRate * 100, 1)})` : ""}.
            </p>
          )}
        </M3Card>
        <div className="lab-diagnosis-stack">
          {/* AP4: „Gate-Status & Pipeline“; die Technik-Details (Replay-
              Protokoll, Laufzeiten, Modellvertrag) öffnen sich im Bedarf. */}
          <LabDiagnosis
            stats={stats}
            stale={stale}
            unavailable={unavailable}
            pollingInterval={pollingInterval}
            refreshKey={refreshKey}
            onJobComplete={() => setJobRefreshTick((tick) => tick + 1)}
          >
            {/* (6) Modell-Pipeline & Vertrag: Klartext-Labels, die Code-Namen
                bleiben als Kürzel hier — der Abschnitt ist eingeklappt. */}
            <div className="lab-pipeline-kv">
              <h3>Modell-Pipeline &amp; Vertrag</h3>
              <dl className="kv-list">
                <div>
                  <dt>
                    Entscheidungsstichtag <code className="lab-tech-code">TANKAPP_DECISION_HOUR</code>
                  </dt>
                  <dd className="numeric">
                    {label(backtest.decisionHour != null ? `${label(backtest.decisionHour)}:00 Uhr` : null)}
                  </dd>
                </div>
                <div>
                  <dt>
                    Start der Preisreihe (12-Uhr-Werte) <code className="lab-tech-code">law_floor</code>
                  </dt>
                  <dd className="numeric">{label(rawLawFloor ? dateLabel(rawLawFloor) : null)}</dd>
                </div>
                <div>
                  <dt>
                    Prognose-Abstand zur Station (Inferenz) <code className="lab-tech-code">delta_hat</code>
                  </dt>
                  <dd className="numeric">{label(deltaSummary)}</dd>
                </div>
                <div>
                  <dt>
                    Geglätteter Preis-Abstand (Ranking) <code className="lab-tech-code">delta_ew</code>
                  </dt>
                  <dd className="numeric">{label(deltaEwSummary)}</dd>
                </div>
                <div>
                  <dt>Modell</dt>
                  <dd className="numeric">{label(forecast?.model_kind ?? backtest.model ?? gateContext.model_contract)}</dd>
                </div>
                <div>
                  <dt>Mittlerer Preisfehler (MAE)</dt>
                  <dd className="numeric">{centsPerLiter(maeCtValue)}</dd>
                </div>
                <div>
                  <dt>95-%-Band-Treffer (PICP)</dt>
                  <dd className="numeric">{label(picpDisplay)}</dd>
                </div>
                <div>
                  <dt>Marktregime</dt>
                  <dd className="numeric">{label(stats?.regime ?? gateContext.regime_ref)}</dd>
                </div>
                <div>
                  <dt>Kalibrierungsstand</dt>
                  <dd className="numeric">{label(gateStatusSummary)}</dd>
                </div>
                <div>
                  <dt>Kohorte</dt>
                  <dd className="numeric">{label(cohortSummary)}</dd>
                </div>
                <div>
                  <dt>Basisreferenz (Brier)</dt>
                  <dd className="numeric">{label(live.gate_ref_base != null ? metric(live.gate_ref_base, 3) : null)}</dd>
                </div>
                <div>
                  <dt>
                    Gate-Zähler <code className="lab-tech-code">gate_status</code>
                  </dt>
                  <dd className="numeric">
                    {label(
                      live.gate_status
                        ? `${String(live.gate_status)} — Zähler startet nach Modell-/Vertragswechsel kohortenrein bei 0`
                        : null,
                    )}
                  </dd>
                </div>
                <div>
                  <dt>Modellvertrag</dt>
                  <dd className="numeric">{label(live.gate_context_key)}</dd>
                </div>
                <div>
                  <dt>Zählerstand-Hinweis</dt>
                  <dd className="numeric">
                    Startet nach Modell- oder Vertragswechsel neu; ältere Archivdaten bleiben getrennt.
                  </dd>
                </div>
              </dl>
            </div>
          </LabDiagnosis>
        </div>
      </div>

      {/* (5) Sekundärer Verlauf: Prognose-Tagebuch und Alt/Neu/Ist-Vergleich —
          eingeklappt als Standard. Deep-Links (#lab-decisionlog,
          #lab-modelhistory) öffnen den Abschnitt und laden ihre Daten
          sofort (loadPlan-Anker). Die Historie lädt spät und reserviert
          ihren Platz (N4) — Analyse, keine Empfehlung (N1). */}
      <details
        id="lab-secondary"
        className="lab-anchor lab-secondary-details"
        open={secondaryOpen}
        onToggle={(event) => setSecondaryOpen((event.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>Verlauf &amp; Vergleich: Prognose-Tagebuch und Modellhistorie</summary>
        <DecisionLogTable
          id="lab-decisionlog"
          diary={diary}
          outcome={outcome}
          onOutcomeChange={setOutcome}
        />
        <ModelHistoryCard
          id="lab-modelhistory"
          forecast={forecast ?? null}
          stations={stationsList}
          selectedStationId={selectedStationId}
          fuel={fuel}
          city={effectiveCity}
          load={load("modelhistory")}
          horizonHours={horizonHours}
          onComparisonChange={setComparison}
        />
      </details>
    </div>
  );
}
