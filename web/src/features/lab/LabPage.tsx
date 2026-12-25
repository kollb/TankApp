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
import { M3Card, StatTile } from "../../components/ui/index";
import { centsPerLiter, countLabel, dateLabel, deNumber, percentLabel } from "../../utils/format";
import { ForecastVsActualChart, type Horizon } from "./ForecastVsActualChart";
import { WeeklyHeatmapChart } from "./WeeklyHeatmapChart";
import { CalibrationChart } from "./CalibrationChart";
import { DecisionLogTable } from "./DecisionLogTable";
import { LabDiagnosis } from "./LabDiagnosis";
import { ReleaseChecklist } from "./ReleaseChecklist";
import { allGreen, buildReleaseChecks, firstUnmetReleaseCheck, validGateTarget } from "./releaseGate";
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
function useLabStage(): { stageKeys: Set<LabResourceKey>; unlocked: boolean } {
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
  return { stageKeys: labStageKeys(anchor), unlocked };
}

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
  const { stageKeys, unlocked } = useLabStage();
  const load = (key: LabResourceKey) => shouldLoadLabResource(key, stageKeys, unlocked);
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

  return (
    <div className="feature-stack">
      <h2 className="sr-only">Empirische Güte</h2>
      <div className="lab-kpi-row">
        <StatTile
          label="Aktive Kohorte"
          value={
            gateN != null && cohortWins != null
              ? `${countLabel(cohortWins)} / ${countLabel(gateN)}`
              : "—"
          }
          delta={cohortHitRate != null ? percentLabel(cohortHitRate * 100, 1) : undefined}
          deltaTone="neutral"
          detail={
            cohortHitRate != null
              ? "Bewertete Fälle der aktiven Kohorte; Trefferquote."
              : "Aktive Kohorte nicht verfügbar."
          }
        />
        <StatTile
          label="Brier-Score"
          value={metric(brierValue, 3)}
          delta={brierValue != null && isProvisional ? "vorläufig" : undefined}
          deltaTone="neutral"
          detail={
            sampleN === null || gateTarget === null || sampleN < gateTarget
              ? "Vorhersage-Genauigkeit wird aufgebaut · kleiner ist besser"
              : "Genauigkeit der Wahrscheinlichkeiten · kleiner ist besser"
          }
        />
        <StatTile
          label="Mittlerer Fehler (MAE)"
          value={centsPerLiter(maeCtValue)}
          delta={maeCtValue != null && isProvisional ? "vorläufig" : undefined}
          deltaTone="neutral"
          detail={maeCtValue != null ? "Abweichung in Cent pro Liter" : "Messung wird aufgebaut"}
        />
        <StatTile
          label="Lernfortschritt"
          value={`${countLabel(sampleN)} / ${countLabel(gateTarget)}`}
          delta={releaseTileDelta}
          deltaTone={releaseTileTone}
          detail={releaseTileDetail}
          progress={{
            value: sampleN ?? 0,
            max: gateTarget ?? 100,
            label: `Gate ${countLabel(sampleN)} / ${countLabel(gateTarget)}`,
          }}
        />
      </div>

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
        </M3Card>
      </div>

      {/* AP4: unter dem Chart-Grid statt darüber. Die Karte lädt ihre Inhalte
          asynchron nach; stünde sie oberhalb der Diagramme, würde jede
          nachgeladene Zeile die Charts nach unten schieben (gemessen:
          CLS 0,12–0,17 auf ?tab=labor, Budget 0,1). */}
      <LabDiagnosis
        stats={stats}
        stale={stale}
        unavailable={unavailable}
        pollingInterval={pollingInterval}
        refreshKey={refreshKey}
        onJobComplete={() => setJobRefreshTick((tick) => tick + 1)}
      />

      <DecisionLogTable
        diary={diary}
        outcome={outcome}
        onOutcomeChange={setOutcome}
      />

      {/* Paket C: Alt/Neu/IST-Vergleich — Analyse, keine Empfehlung (N1).
          Die Karte lädt spät (loadPlan) und reserviert ihren Platz (N4). */}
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

      <M3Card>
        <details>
          <summary>Modell-Pipeline &amp; Vertrag</summary>
          <dl className="kv-list">
            {Object.entries({
              TANKAPP_DECISION_HOUR: backtest.decisionHour != null ? `${label(backtest.decisionHour)}:00 Uhr` : null,
              "12-Uhr-Bodenkante": rawLawFloor ? dateLabel(rawLawFloor) : null,
              "Preis-Abstand δ̂ (Inferenz)": deltaSummary,
              "EW-Preis-Abstand (Ranking)": deltaEwSummary,
              Modell: forecast?.model_kind ?? backtest.model ?? gateContext.model_contract,
              "95-%-Band-Treffer (PICP)": picpDisplay,
              Regime: stats?.regime ?? gateContext.regime_ref,
              Kalibrierung: gateStatusSummary,
              Kohorte: cohortSummary,
              "Basisreferenz (Brier)": live.gate_ref_base != null ? metric(live.gate_ref_base, 3) : null,
              "Gate-Status": live.gate_status
                ? `${String(live.gate_status)} — Zähler startet nach Modell-/Vertragswechsel kohortenrein bei 0`
                : null,
              Modellvertrag: live.gate_context_key,
              "Zählerstand-Hinweis": "Startet nach Modell- oder Vertragswechsel neu; ältere Archivdaten bleiben getrennt.",
            }).map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd className="numeric">{label(v)}</dd>
              </div>
            ))}
          </dl>
        </details>
      </M3Card>
    </div>
  );
}
