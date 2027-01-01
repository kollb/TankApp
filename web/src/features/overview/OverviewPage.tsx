import { useMemo } from "react";
import {
  Activity,
  ArrowUpRight,
  CalendarClock,
  CheckCircle2,
  ChevronDown,
  Clock3,
  FlaskConical,
  Info,
  Loader2,
  MapPin,
  ShieldCheck,
  WifiOff,
} from "lucide-react";
import type {
  DecisionResponse,
  JobStatus,
  JobsResponse,
  Station,
  StatsSummaryResponse,
} from "../../api/types";
import { withQuery } from "../../api/client";
import { M3Card, M3Chip, StatTile } from "../../components/ui/index";
import { useAppContext } from "../../state/AppContext";
import { useLabResource } from "../lab/useLabResource";
import {
  ageLabel,
  centsPerLiter,
  clockLabel,
  countLabel,
  deNumber,
  euroPerLiter,
  kilometers,
  litersLabel,
  percentLabel,
  timeLabel,
} from "../../utils/format";
import type { OverviewState } from "../../state/useOverview";
import {
  BIAS_TOLERANCE_CT,
  blockedAnswers,
  blockingReasonItems,
  calibrationSample,
  calibrationTarget,
  biasLine,
  formatBlockingReason,
  getDecisionView,
  khpvBanner,
  learningLine,
  priceBias,
  recommendationWindowMode,
  validityLabel,
} from "./decision";

const FUEL_NAMES: Record<string, string> = { e10: "E10", e5: "E5", diesel: "Diesel" };

type DataRecord = Record<string, unknown>;
type ScaleState = "approved" | "blocked" | "offline" | "neutral" | "loading";

function asRecord(value: unknown): DataRecord {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as DataRecord)
    : {};
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function nonnegativeNumber(value: unknown): number | null {
  const number = finiteNumber(value);
  return number !== null && number >= 0 ? number : null;
}

function positiveNumber(value: unknown): number | null {
  const number = finiteNumber(value);
  return number !== null && number > 0 ? number : null;
}

function firstNumberInRange(values: unknown[], min: number, max: number): number | null {
  for (const value of values) {
    const number = finiteNumber(value);
    if (number !== null && number >= min && number <= max) return number;
  }
  return null;
}

function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value : null;
}

function validStamp(value: unknown): string | null {
  return typeof value === "string" && Number.isFinite(Date.parse(value)) ? value : null;
}

function observationStampLabel(stamp: string | null): string {
  return stamp
    ? `${ageLabel(stamp)} · ${clockLabel(stamp)} Uhr`
    : "Alter — · Zeitpunkt unbekannt";
}

function stationPrice(station: Station | undefined): number | null {
  return finiteNumber(station?.price) ?? finiteNumber(station?.last_price);
}

function freshestStation(stations: Station[]): Station | undefined {
  return stations.reduce<Station | undefined>((latest, station) => {
    if (stationPrice(station) === null) return latest;
    const stamp = validStamp(station.observed_at);
    if (!stamp) return latest;
    const previous = validStamp(latest?.observed_at);
    return !previous || Date.parse(stamp) > Date.parse(previous) ? station : latest;
  }, undefined);
}

function isOpenStatus(station: Station | undefined): string {
  const status = station?.status?.toLowerCase();
  const open = status === "open" ? "Offen" : status === "closed" ? "Geschlossen" : "Status —";
  const freshness = station?.fresh === true
    ? "frisch"
    : station?.fresh === false
      ? "nicht frisch"
      : "Frische —";
  return `${open} · ${freshness}`;
}

function supportedWindow(decide: DecisionResponse | undefined | null): boolean {
  const action = decide?.primary?.action;
  const window = decide?.primary?.recommended_window;
  return (
    decide?.decision_ready === true &&
    recommendationWindowMode(decide) === "advice" &&
    (action === "wait" || action === "refuel_now") &&
    finiteNumber(window?.expected_price) !== null
  );
}

function hasValidUntil(decide: DecisionResponse | undefined | null): boolean {
  return validStamp(decide?.valid_until) !== null;
}

function expiredDecision(decide: DecisionResponse | undefined | null, now = Date.now()): boolean {
  const raw = decide?.valid_until;
  if (raw == null || raw === "") return false;
  const stamp = Date.parse(raw);
  return !Number.isFinite(stamp) || stamp <= now;
}

function resolveScaleState(
  data: OverviewState,
  now: number,
  hasUsableObservedPrice: boolean,
): ScaleState {
  if (data.offline) return "offline";
  if (data.loading) return "loading";
  const decide = data.overview?.decide;
  if (decide?.decision_ready === false || decide?.primary?.action === "no_advice") return "blocked";
  if (decide?.decision_ready === true && expiredDecision(decide, now)) return "blocked";
  if (supportedWindow(decide) && hasValidUntil(decide) && hasUsableObservedPrice) return "approved";
  return "neutral";
}

function StatusBanner({
  state,
  data,
  navigate,
  hasObservedPrice,
  observationFresh,
  observationFreshnessKnown,
  observationTimestampKnown,
  stationsLoading,
}: {
  state: ScaleState;
  data: OverviewState;
  navigate: (tab: "stationen" | "labor", anchor?: string) => void;
  hasObservedPrice: boolean;
  observationFresh: boolean;
  observationFreshnessKnown: boolean;
  observationTimestampKnown: boolean;
  stationsLoading: boolean;
}) {
  const decide = data.overview?.decide;
  let text: string;
  let Icon: typeof Info | typeof WifiOff | typeof Loader2 | typeof CheckCircle2;
  const blockerItems = blockingReasonItems(decide?.blocking_reasons);
  const expired = decide?.decision_ready === true && expiredDecision(decide);
  const showBlockers = state === "blocked" && !expired && blockerItems.length > 0;
  const showDetails = state === "blocked" && !expired;

  if (state === "loading") {
    text = "Daten werden geladen …";
    Icon = Loader2;
  } else if (state === "offline") {
    text = "Backend offline — letzter gemeldeter Stand, nur orientieren. Es entsteht keine neue Freigabe.";
    Icon = WifiOff;
  } else if (state === "approved") {
    const validUntil = validStamp(decide?.valid_until);
    text = validUntil
      ? `Freigabe aktiv · Empfehlung bis ${clockLabel(validUntil)} Uhr.`
      : "Freigabe aktiv.";
    Icon = CheckCircle2;
  } else if (state === "blocked") {
    const rawValidity = decide?.valid_until;
    if (expired) {
      const reason = rawValidity != null && rawValidity !== "" && !validStamp(rawValidity)
        ? "Der Gültigkeitszeitpunkt ist ungültig."
        : "Diese Entscheidung ist abgelaufen.";
      text = `${reason} Keine Empfehlung · nur Preisvergleich.`;
    } else {
      text = "Keine Empfehlung · nur Preisvergleich";
    }
    Icon = Info;
  } else {
    const hasAdviceWindow = decide?.decision_ready === true && supportedWindow(decide);
    if (hasAdviceWindow && !hasValidUntil(decide)) {
      text = "Gültigkeitszeitpunkt nicht gemeldet — Freigabe zeitlich nicht bestätigt; nur neutraler Vergleich, kein Vorteil.";
    } else if (hasAdviceWindow && !hasObservedPrice) {
      text = stationsLoading
        ? "Stationspreis wird geladen — Waage neutral, kein Vorteil."
        : "Kein beobachteter Stationspreis verfügbar — Waage neutral, kein Vorteil.";
    } else if (hasAdviceWindow && observationFreshnessKnown && !observationFresh) {
      text = "Stationspreis als nicht frisch gemeldet — Waage neutral, kein Vorteil.";
    } else if (hasAdviceWindow && !observationFreshnessKnown) {
      text = "Frische des Stationspreises nicht gemeldet — Waage neutral, kein Vorteil.";
    } else if (hasAdviceWindow && !observationTimestampKnown) {
      text = "Beobachtungszeitpunkt des Stationspreises fehlt — Waage neutral, kein Vorteil.";
    } else if (decide?.decision_ready === true) {
      text = "Kein gültiges Jetzt-/Später-Fenster für die Waage — neutraler Preisvergleich, kein Vorteil.";
    } else {
      text = "Freigabe nicht bestätigt — neutraler Preisvergleich, keine Empfehlung.";
    }
    Icon = Info;
  }

  const tone = state === "approved" ? "approved" : state === "offline" ? "risk" : "neutral";
  return (
    <div className={`status-banner scale-status-banner scale-status-${tone}`} data-scale-state={state}>
      <div className="scale-status-main" role="status">
        <Icon size={state === "offline" ? 16 : 15} className={state === "loading" ? "spin-icon" : ""} aria-hidden="true" />
        <span className="scale-status-text">{text}</span>
      </div>
      {showDetails && (
        <details className="scale-status-details">
          <summary className="scale-status-summary">
            <span>Warum?</span>
            <ChevronDown size={14} className="scale-status-chevron" aria-hidden="true" />
          </summary>
          <div className="scale-status-panel">
            {showBlockers ? (
              <ul className="scale-status-blockers">
                {blockerItems.map((item, index) => (
                  <li key={`${item.code}-${index}`}>
                    {item.detail ? (
                      <>
                        <strong>{item.text}:</strong> {item.detail}
                      </>
                    ) : (
                      item.text
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="scale-status-empty">Keine einzelnen Sperrgründe gemeldet.</p>
            )}
            <button
              className="scale-status-lab-link"
              type="button"
              onClick={() => navigate("labor", "lab-release-checklist")}
            >
              Details im Labor <span aria-hidden="true">→</span>
            </button>
          </div>
        </details>
      )}
    </div>
  );
}

function scaleVerdict(state: ScaleState, decide: DecisionResponse | undefined): string {
  if (state === "offline") return "Nur orientieren";
  if (state === "approved" && decide?.primary.action === "wait") {
    return `Warten bis ${clockLabel(decide.primary.recommended_window?.start)} Uhr`;
  }
  if (state === "approved" && decide?.primary.action === "refuel_now") return "Jetzt tanken";
  if (state === "loading") return "Empfehlung wird geladen …";
  return "Nur Preisvergleich";
}

function validityText(decide: DecisionResponse | undefined): string {
  const raw = decide?.valid_until;
  if (raw == null || raw === "") return "Nicht angegeben";
  const stamp = validStamp(raw);
  if (!stamp) return "Zeitstempel ungültig";
  const status = validityLabel(stamp);
  if (status === "abgelaufen") return `Abgelaufen · war bis ${clockLabel(stamp)} Uhr`;
  const remaining = status.startsWith("bis ") ? "" : ` · ${status}`;
  return `Gültig bis ${clockLabel(stamp)} Uhr${remaining}`;
}

function routeCostText(decide: DecisionResponse | undefined): string {
  const comparable = (decide?.alternatives_nearby ?? []).find(
    (alternative) =>
      alternative.ref_price_fresh === true &&
      alternative.price_fresh === true &&
      finiteNumber(alternative.net_eur) !== null,
  );
  if (!comparable) return "Keine belastbare Route-Kostenrechnung vorhanden.";
  const mode = stringValue(comparable.trip_mode) ?? stringValue(decide?.context?.trip_mode);
  const detourSource = stringValue(comparable.detour_km_source);
  if (!detourSource || detourSource === "unavailable") {
    return "Nettovergleich vorhanden; Umwegdistanz ist nicht belastbar ausgewiesen.";
  }
  if (finiteNumber(comparable.detour_km) === 0) return "Nettovergleich ohne ausgewiesenen Umweg.";
  if (mode === "dedicated") return "Nettovergleich berücksichtigt die Kosten der Extrafahrt.";
  if (mode === "onroute") {
    if (detourSource === "road") return "Nettovergleich berücksichtigt den Umweg auf Straßenstrecke.";
    if (detourSource === "declared") return "Nettovergleich berücksichtigt den angegebenen Umweg.";
    if (detourSource.startsWith("estimated_")) return "Nettovergleich berücksichtigt den Umweg auf Basis einer Distanzschätzung.";
    return "Nettovergleich vorhanden; Distanzquelle nicht eindeutig ausgewiesen.";
  }
  return "Nettovergleich mit Fahrtkosten vorhanden; Fahrtmodus nicht angegeben.";
}

function ContextCard({
  state,
  decide,
  observation,
  observationPrice,
  alternate,
  observedAt,
  data,
}: {
  state: ScaleState;
  decide: DecisionResponse | undefined;
  observation: Station | undefined;
  observationPrice: number | null;
  alternate: Station | undefined;
  observedAt: string | null;
  data: OverviewState;
}) {
  const sourceText = state === "offline"
    ? "Letzter gemeldeter Preis · Modell nicht erreichbar"
    : state === "approved"
      ? "Stationsbeobachtung + Modellfenster"
      : "Stationsbeobachtung · kein freigegebenes Modellfenster";
  const tank = decide?.tank;
  const freeLiters =
    nonnegativeNumber(decide?.quantity?.used_liters) ??
    nonnegativeNumber(decide?.context?.liters) ??
    nonnegativeNumber(tank?.used_liters);
  const rangeKm = nonnegativeNumber(tank?.range_km);

  return (
    <aside className="scale-context-card" aria-labelledby="scale-context-heading">
      <header className="scale-context-header">
        <span className="scale-context-icon" aria-hidden="true"><MapPin size={18} /></span>
        <div>
          <span className="eyebrow">Einordnung</span>
          <h2 id="scale-context-heading">Kontext</h2>
        </div>
      </header>
      <dl className="scale-context-list">
        <div>
          <dt>Gültig bis</dt>
          <dd className="numeric">{validityText(decide)}</dd>
        </div>
        <div>
          <dt>{state === "offline" ? "Günstigste bekannte Alternative" : "Günstigste frische Alternative"}</dt>
          <dd>
            {alternate
              ? <><strong>{alternate.name}</strong><span className="numeric">{euroPerLiter(stationPrice(alternate))}</span><small>{observationStampLabel(validStamp(alternate.observed_at))}</small></>
              : "Keine frische Alternative verfügbar."}
          </dd>
        </div>
        <div>
          <dt>Route-Kosten</dt>
          <dd>{routeCostText(decide)}</dd>
        </div>
        <div>
          <dt>Datenquelle</dt>
          <dd>{sourceText}</dd>
        </div>
        {rangeKm !== null && (
          <div>
            <dt>Reichweite · Tankmenge</dt>
            <dd className="numeric">
              {kilometers(rangeKm)}
              {freeLiters !== null ? ` · ${litersLabel(freeLiters)}` : ""}
            </dd>
          </div>
        )}
        {observation && (
          <div className="scale-context-observed">
            <dt>Beobachteter Preisstand</dt>
            <dd>
              <strong className="numeric">{euroPerLiter(observationPrice)}</strong>
              <small>{observation.name} · {observationStampLabel(observedAt)}</small>
            </dd>
          </div>
        )}
      </dl>
      <p className="scale-evidence-note">
        Die Waage darf nur kippen, wenn das Labor genug Evidenz gesammelt hat und das Gate die Freigabe tatsächlich erteilt.
      </p>
      {data.offline && (
        <p className="scale-offline-footnote" role="note">
          Letzter Stand bleibt sichtbar; offline entsteht keine neue Entscheidung.
        </p>
      )}
    </aside>
  );
}

interface ReliabilityView {
  label: string;
  predicted: number | null;
  observed: number | null;
  n: number | null;
}

function probabilityPercent(value: number | null): number | null {
  if (value === null || value < 0 || value > 100) return null;
  return value <= 1 ? value * 100 : value;
}

function reliabilityViews(live: DataRecord, backtest: DataRecord): ReliabilityView[] {
  const bins = Array.isArray(live.gate_reliability_bins) && live.gate_reliability_bins.length > 0
    ? live.gate_reliability_bins
    : Array.isArray(live.reliability)
      ? live.reliability
      : Array.isArray(backtest.calibration)
        ? backtest.calibration
        : [];
  return bins.flatMap((entry, index) => {
    const bin = asRecord(entry);
    const lo = finiteNumber(bin.lo);
    const hi = finiteNumber(bin.hi);
    const n = finiteNumber(bin.n ?? bin.count);
    const binIndex = finiteNumber(bin.bin);
    // API reliability rows with n=0 use the bin midpoint as a placeholder;
    // do not present that as an observed model calibration sample.
    if (n !== null && n <= 0) return [];
    const predicted = finiteNumber(bin.p ?? bin.predicted ?? bin.pred_mean ?? bin.mean_p);
    const observed = finiteNumber(bin.rate ?? bin.observed ?? bin.win_rate ?? bin.empirical_hit_rate);
    if (predicted === null && observed === null) return [];
    const label = lo !== null && hi !== null
      ? `${percentLabel(probabilityPercent(lo), 0)}–${percentLabel(probabilityPercent(hi), 0)}`
      : binIndex !== null && Number.isInteger(binIndex) && binIndex >= 0 && binIndex < 10
        ? `${percentLabel(binIndex * 10, 0)}–${percentLabel((binIndex + 1) * 10, 0)}`
        : `Bin ${countLabel(index + 1)}`;
    return [{
      label,
      predicted: probabilityPercent(predicted),
      observed: probabilityPercent(observed),
      n,
    }];
  }).slice(0, 10);
}

function statusLabel(value: unknown): string {
  const status = typeof value === "string" ? value.toLowerCase() : "";
  if (["success", "succeeded", "ok", "ready"].includes(status)) return "Erfolgreich";
  if (["running", "queued", "pending"].includes(status)) return "Läuft";
  if (status === "interrupted") return "Unterbrochen";
  if (status === "stale") return "Veraltet";
  if (["failed", "error", "aborted", "partial"].includes(status)) return "Fehler / teilweise";
  if (status === "disabled") return "Deaktiviert";
  if (status === "idle") return "Bereit";
  return "Status nicht verfügbar";
}

function latestReplayRun(job: JobStatus | null | undefined): DataRecord | null {
  const runs = Array.isArray(job?.runs) ? job.runs.map(asRecord) : [];
  if (!runs.length) return null;
  return runs.reduce<DataRecord>((latest, run) => {
    const stamp = validStamp(run.finished_at) ?? validStamp(run.started_at);
    const previous = validStamp(latest.finished_at) ?? validStamp(latest.started_at);
    return stamp && (!previous || Date.parse(stamp) > Date.parse(previous)) ? run : latest;
  }, runs[0]);
}

function EvidenceBench({
  data,
  navigate,
}: {
  data: OverviewState;
  navigate: (tab: "stationen" | "labor", anchor?: string) => void;
}) {
  const app = useAppContext();
  const refreshKey = String(app.refreshKey);
  const statsPath = withQuery("stats/summary", { fuel: app.fuel, city: app.city });
  const statsResource = useLabResource<StatsSummaryResponse>(statsPath, refreshKey, app.pollingInterval);
  const jobsResource = useLabResource<JobsResponse>("jobs?lines=100", refreshKey, app.pollingInterval, undefined, "jobs");
  const stats = statsResource.data ?? data.overview?.stats_summary ?? null;
  const jobs = jobsResource.data?.jobs && Object.keys(jobsResource.data.jobs).length > 0
    ? jobsResource.data.jobs
    : data.health?.jobs ?? {};
  const live = asRecord(stats?.live_advice ?? stats?.live ?? stats?.advice);
  const backtest = asRecord(stats?.backtest);
  const totals = asRecord(backtest.totals);
  const quality = asRecord(stats?.quality_metrics);
  const gateContext = asRecord(live.gate_context ?? stats?.gate_context);
  const decision = data.overview?.decide;
  const decisionRecord = asRecord(decision);

  const cohortWins = nonnegativeNumber(live.gate_wins);
  const brier = firstNumberInRange([
    live.brier_score,
    live.brier,
    live.brier_30d,
    live.gate_brier,
    live.brier_all,
    quality.brier_score,
    backtest.brier,
  ], 0, 1);
  const picp = firstNumberInRange([
    quality.picp_95,
    totals.picp_95,
    backtest.picp_95,
  ], 0, 100);
  const mae = firstNumberInRange([
    totals.mae_ct,
    backtest.mae_ct,
    quality.mae_ct,
    live.gate_mae_ct,
    live.mae_ct,
  ], 0, Number.MAX_VALUE);
  const sample = nonnegativeNumber(live.gate_n) ?? calibrationSample(decision);
  const target = positiveNumber(live.min_recommendations)
    ?? positiveNumber(live.gate_min_n)
    ?? positiveNumber(live.gate_target_n)
    ?? positiveNumber(decisionRecord.min_recommendations)
    ?? positiveNumber(decisionRecord.gate_min_n)
    ?? calibrationTarget(decision);
  const hasReleaseFlag = typeof live.release_ready === "boolean"
    || typeof decision?.decision_ready === "boolean";
  const released = typeof live.release_ready === "boolean"
    ? live.release_ready
    : decision?.decision_ready === true;
  const gateSnapshotOld = data.offline || data.loading;
  const gateStateLabel = released
    ? "freigegeben"
    : sample !== null && sample < target
      ? "sammelt"
      : "nicht freigegeben";
  const gateLabel = !hasReleaseFlag
    ? "nicht bestätigt"
    : gateSnapshotOld
      ? `letzter Stand: ${gateStateLabel}`
      : gateStateLabel;
  const gateStatusTitle = !hasReleaseFlag
    ? "Nicht bestätigt"
    : gateSnapshotOld
      ? `Letzter Stand: ${released ? "freigegeben" : sample !== null && sample < target ? "sammelt Evidenz" : "nicht freigegeben"}`
      : released ? "Freigegeben" : sample !== null && sample < target ? "Sammelt Evidenz" : "Nicht freigegeben";
  const reliability = reliabilityViews(live, backtest);
  const mode = stringValue(gateContext.calibration_mode);
  const calibratedEarly = live.calibrated_early === true;
  const calibrated = typeof live.calibrated === "boolean"
    ? live.calibrated
    : typeof stats?.calibrated === "boolean"
      ? stats.calibrated
      : decision?.calibrated;
  const rawMode = mode?.toLowerCase() === "raw" || (calibrated === false && !calibratedEarly);
  const modeLabel = rawMode
    ? "raw · unkalibriert"
    : calibratedEarly
      ? "vorläufig kalibriert"
      : calibrated === true
        ? "kalibriert"
        : mode ?? "nicht angegeben";
  const gateBlockers = Array.isArray(decision?.blocking_reasons)
    ? decision.blocking_reasons.filter((reason) => typeof reason === "string" && reason.trim().length > 0)
    : [];
  const gateBlocker = gateBlockers[0];
  const gateStatusDetail = !hasReleaseFlag
    ? "Freigabestatus nicht verfügbar."
    : gateSnapshotOld
      ? data.offline
        ? "Letzter bekannter Gate-Stand; offline erfolgt keine neue Prüfung."
        : "Gate wird aktualisiert; dieser Zwischenstand erteilt keine neue Freigabe."
      : released
        ? "Gate-Freigabe aus der API"
        : gateBlocker
          ? formatBlockingReason(gateBlocker)
          : sample !== null && sample < target
            ? "Gate sammelt noch auswertbare Evidenz."
            : "Fallzahl allein erteilt keine Freigabe.";
  const releaseBlockCounts = Object.entries(asRecord(live.release_block_counts))
    .flatMap(([code, value]) => {
      const count = finiteNumber(value);
      return count !== null && count > 0 ? [{ code, count }] : [];
    })
    .sort((left, right) => right.count - left.count);
  const releaseBlocksAvailable = live.release_block_counts != null
    || finiteNumber(live.release_blocked_n) !== null
    || finiteNumber(live.release_block_unknown_n) !== null;
  const releaseBlockedCount = finiteNumber(live.release_blocked_n);
  const releaseBlockUnknownCount = finiteNumber(live.release_block_unknown_n);
  const gatePct = sample !== null && target > 0
    ? Math.max(0, Math.min(100, (sample / target) * 100))
    : 0;
  const ariaGateTarget = Math.max(1, Math.round(target));
  const ariaGateSample = sample === null
    ? undefined
    : Math.min(ariaGateTarget, Math.round(sample));
  const hasStatsPayload = statsResource.data !== null || data.overview?.stats_summary != null;
  const hasStatsMetrics = Object.keys(live).length > 0
    || Object.keys(backtest).length > 0
    || Object.keys(quality).length > 0;
  const jobsHaveStatus = Object.values(jobs).some((job) => job !== null && job !== undefined && Object.keys(job).length > 0);
  const statsUnavailable = Boolean(statsResource.error && !hasStatsMetrics);
  const emptyStatsPayload = hasStatsPayload && !hasStatsMetrics && !statsUnavailable;
  const statsLoading = !hasStatsPayload && !statsResource.error;
  const hasPreviousLabMetrics = hasStatsMetrics || jobsHaveStatus;
  const hasPreviousGateStatus = hasReleaseFlag || sample !== null;
  const labDataStale = (statsResource.stale || Boolean(statsResource.error && hasStatsMetrics))
    || (jobsResource.stale || Boolean(jobsResource.error && jobsHaveStatus));
  const labNotice = data.offline
    ? hasPreviousLabMetrics
      ? "Backend offline · letzter verfügbarer Laborstand."
      : hasPreviousGateStatus
        ? "Backend offline · letzter Gate-Stand; Laborwerte nicht verfügbar."
        : "Backend offline · Laborstand nicht verfügbar."
    : labDataStale
      ? "Zeige den letzten verfügbaren Laborstand."
      : null;
  const lastSettled = validStamp(live.last_settled_at);
  const settlement = jobs.settlement;
  const settlementStamp = lastSettled
    ?? validStamp(settlement?.last_success_at)
    ?? validStamp(settlement?.finished_at);
  const replayJob = jobs.replay;
  const replayRun = latestReplayRun(replayJob);
  const replayStamp = validStamp(replayRun?.finished_at)
    ?? validStamp(replayRun?.started_at)
    ?? validStamp(replayJob?.last_success_at)
    ?? validStamp(replayJob?.finished_at)
    ?? validStamp(replayJob?.started_at);
  const settlementState = stringValue(settlement?.state) ?? stringValue(settlement?.last_status);
  const replayState = stringValue(replayRun?.status)
    ?? stringValue(replayJob?.state)
    ?? stringValue(replayJob?.last_status);
  const settlementStatus = statusLabel(settlementState);
  const replayStatus = statusLabel(replayState);
  const settlementLabel = settlementStamp
    ? `${timeLabel(settlementStamp)}${settlementState ? ` · ${settlementStatus}` : ""}`
    : settlementState
      ? `${settlementStatus} · Zeit nicht gemeldet`
      : statsUnavailable
        ? "Abrechnungsdaten nicht verfügbar"
        : statsLoading
          ? "Abrechnungsdaten werden geladen …"
          : emptyStatsPayload
            ? "Abrechnungszeitpunkt nicht gemeldet"
            : "Noch keine Abrechnung protokolliert";
  const replayLabel = replayStamp
    ? `${timeLabel(replayStamp)} · ${replayStatus}`
    : replayState
      ? `${replayStatus} · Zeit nicht gemeldet`
      : jobsResource.error && !jobsResource.data && !data.health?.jobs
        ? "Replay-Status nicht verfügbar"
        : jobsResource.data || data.health?.jobs
          ? "Noch kein Replay protokolliert"
          : "Replay-Status wird geladen …";
  const gateSampleLabel = sample === null ? "—" : countLabel(sample);
  const gateTargetLabel = countLabel(target);
  const cohortSample = positiveNumber(live.gate_n);
  const hitRate = cohortSample !== null && cohortWins !== null && cohortWins <= cohortSample
    ? (cohortWins / cohortSample) * 100
    : null;
  const hitValue = hitRate === null || cohortSample === null || cohortWins === null
    ? "—"
    : `${countLabel(cohortWins)} / ${countLabel(cohortSample)} · ${percentLabel(hitRate, 1)}`;
  const missingMetricDetail = statsUnavailable
    ? "Messwert nicht verfügbar"
    : statsLoading
      ? "Statistik wird geladen …"
      : emptyStatsPayload
        ? "Im Statistikstand nicht enthalten"
        : "Noch nicht gemessen";
  const hitDetail = hitRate !== null
    ? "Trefferquote der aktiven Kohorte (Gate-Fälle)."
    : statsUnavailable
      ? "Statistik nicht verfügbar"
      : statsLoading
        ? "Statistik wird geladen …"
        : emptyStatsPayload
          ? "Im Statistikstand nicht enthalten"
          : "Aktive Kohorte noch nicht ausgewiesen.";
  const picpMode = rawMode ? "raw · unkalibriert" : calibratedEarly ? "vorläufig kalibriert" : calibrated === true ? "kalibriert" : "Modus nicht bestätigt";
  const picpDetail = picp === null
    ? `${missingMetricDetail} · Ziel ≥ ${percentLabel(90)} · ${picpMode}`
    : `Ziel ≥ ${percentLabel(90)} · ${picpMode}`;
  const reliabilityEmptyText = statsUnavailable
    ? "Reliability-Daten nicht verfügbar."
    : statsLoading
      ? "Reliability-Daten werden geladen …"
      : emptyStatsPayload
        ? "Reliability-Daten im Statistikstand nicht enthalten."
        : "Keine auswertbaren Reliability-Bins gemeldet.";

  return (
    <M3Card
      id="lab-pruefstand"
      eyebrow="Evidenz · getrennt von der Live-Entscheidung"
      title="Labor-Prüfstand"
      subtitle="Evidenz für Modellgüte – getrennt von der Live-Entscheidung."
      className="evidence-bench"
      icon={<FlaskConical size={18} />}
      actions={(
        <button
          type="button"
          className="bench-open-lab"
          onClick={() => navigate("labor", "lab-calibration")}
        >
          Details &amp; Modell-Status im Labor <ArrowUpRight size={14} />
        </button>
      )}
    >
      <div className="bench-gate-line">
        <M3Chip tone={!hasReleaseFlag || gateSnapshotOld ? "neutral" : released ? "go" : sample !== null && sample < target ? "wait" : "risk"}>
          Gate: {gateLabel} · {gateSampleLabel} / {gateTargetLabel}
        </M3Chip>
        {labNotice && <span className="bench-stale-note" role="status">{labNotice}</span>}
      </div>

      <div className="bench-kpis">
        <StatTile
          className="bench-kpi"
          label="Trefferquote (aktive Kohorte)"
          value={hitValue}
          detail={hitDetail}
        />
        <StatTile
          className="bench-kpi"
          label="Brier"
          value={deNumber(brier, 3)}
          detail={brier === null ? missingMetricDetail : "Wahrscheinlichkeitsgüte · kleiner ist besser"}
        />
        <StatTile
          className="bench-kpi"
          label={`PICP ${percentLabel(95)}`}
          value={picp === null ? "—" : percentLabel(picp, 1)}
          detail={picpDetail}
        />
        <StatTile
          className="bench-kpi"
          label="MAE"
          value={centsPerLiter(mae)}
          detail={mae === null ? missingMetricDetail : "Mittlerer absoluter Preisfehler"}
        />
      </div>

      <div className="bench-detail-grid">
        <section className="bench-detail-card" aria-labelledby="bench-gate-heading">
          <div className="bench-detail-heading">
            <h3 id="bench-gate-heading">Kalibrierung &amp; Gate</h3>
            <span className={`bench-mode ${rawMode ? "is-raw" : ""}`}>{modeLabel}</span>
          </div>
          <p className="bench-gate-status">
            <strong>{gateStatusTitle}</strong>
            <span>{gateStatusDetail}</span>
          </p>
          <div className="bench-blocking-details">
            <strong>{gateSnapshotOld ? "Blockierungsdetails des letzten bekannten Stands" : "Blockierungsdetails der aktuellen Entscheidung"}</strong>
            {gateBlockers.length > 0 ? (
              <ul>
                {gateBlockers.map((reason, index) => (
                  <li key={`${reason}-${index}`}>{formatBlockingReason(reason)}</li>
                ))}
              </ul>
            ) : !decision ? (
              <p>Blockierungsdetails nicht verfügbar.</p>
            ) : decision.decision_ready === false || decision.primary.action === "no_advice" ? (
              <p>Freigabe offen; die API meldet keine einzelnen Gründe.</p>
            ) : (
              <p>Keine einzelnen Blockierungsgründe gemeldet.</p>
            )}
          </div>
          {releaseBlocksAvailable && (
            <div className="bench-blocking-details bench-blocking-history">
              <strong>
                Abgerechnete Freigabesperren (30 Tage)
                {releaseBlockedCount !== null ? ` · ${countLabel(releaseBlockedCount)} Fälle` : ""}
              </strong>
              {releaseBlockCounts.length > 0 ? (
                <ul>
                  {releaseBlockCounts.map(({ code, count }) => (
                    <li key={code}>{formatBlockingReason(code)} · {countLabel(count)}</li>
                  ))}
                </ul>
              ) : (
                <p>Keine gezählten Sperrgründe im verfügbaren Fenster.</p>
              )}
              {releaseBlockUnknownCount !== null && releaseBlockUnknownCount > 0 && (
                <p>{countLabel(releaseBlockUnknownCount)} Fälle ohne überlieferte Blockierungsdetails.</p>
              )}
            </div>
          )}
          <div className="bench-progress-copy">
            <span>Gate-Fortschritt</span>
            <strong className="numeric">{gateSampleLabel} / {gateTargetLabel}</strong>
          </div>
          <div
            className={`bench-progress-track ${sample === null ? "is-unknown" : ""}`}
            role="progressbar"
            aria-label="Gate-Fortschritt"
            aria-valuemin={0}
            aria-valuemax={ariaGateTarget}
            aria-valuenow={ariaGateSample}
          >
            <span className="bench-progress-bar" style={{ width: `${gatePct}%` }} />
          </div>
          <p className="bench-rule">
            Vorläufige Kalibrierung erst ab {countLabel(30)} Fällen; volle Gate-Prüfung ab {countLabel(100)}. Die Stückzahl allein gibt nichts frei.
          </p>
        </section>

        <section className="bench-detail-card" aria-labelledby="bench-reliability-heading">
          <div className="bench-detail-heading">
            <h3 id="bench-reliability-heading">Reliability &amp; Replay</h3>
            <span className="bench-readonly-label"><ShieldCheck size={13} aria-hidden="true" /> Prüfung, keine Live-Aktion</span>
          </div>
          {reliability.length > 0 ? (
            <div className="reliability-list" role="region" aria-label="Reliability-Bins">
              <div className="reliability-legend"><span>Bin</span><span>Prognose</span><span>Beobachtet</span><span>n</span></div>
              {reliability.map((bin, index) => (
                <div className="reliability-row" key={`${bin.label}-${index}`}>
                  <span className="reliability-bin-label">{bin.label}</span>
                  <span className="reliability-value">
                    {bin.predicted === null ? "—" : percentLabel(bin.predicted, 1)}
                    <span className="reliability-track" aria-hidden="true">
                      <span className="reliability-bar reliability-bar-model" style={{ width: `${Math.max(0, Math.min(100, bin.predicted ?? 0))}%` }} />
                    </span>
                  </span>
                  <span className="reliability-value">
                    {bin.observed === null ? "—" : percentLabel(bin.observed, 1)}
                    <span className="reliability-track" aria-hidden="true">
                      <span className="reliability-bar reliability-bar-observed" style={{ width: `${Math.max(0, Math.min(100, bin.observed ?? 0))}%` }} />
                    </span>
                  </span>
                  <span className="numeric">{bin.n === null ? "—" : countLabel(bin.n)}</span>
                </div>
              ))}
            </div>
          ) : (
            <p className="bench-empty-state">
              {reliabilityEmptyText}
            </p>
          )}
          <div className="bench-run-list">
            <div>
              <span><Activity size={13} aria-hidden="true" /> Letzte Abrechnung</span>
              <strong>{settlementLabel}</strong>
            </div>
            <div>
              <span><Clock3 size={13} aria-hidden="true" /> Letzter Replay</span>
              <strong>{replayLabel}</strong>
            </div>
          </div>
        </section>
      </div>
    </M3Card>
  );
}

export function OverviewPage({
  data,
  stations,
  stationsLoading = false,
  navigate,
}: {
  data: OverviewState;
  stations: Station[];
  stationsLoading?: boolean;
  navigate: (tab: "stationen" | "labor", anchor?: string) => void;
}) {
  const app = useAppContext();
  const decide = data.overview?.decide;
  const decision = getDecisionView(data.overview, data.offline, stations);
  const primaryStationId = decide?.primary?.station?.id;
  const primaryStation = primaryStationId
    ? stations.find((station) => station.station_id === primaryStationId)
    : undefined;
  const primaryObservation: Station | undefined = decide?.primary?.station
    ? {
        station_id: decide.primary.station.id,
        city: decide.primary.station.city ?? "",
        name: decide.primary.station.name,
        brand: decide.primary.station.brand,
        fuel: app.fuel,
        maps_url: decide.primary.station.maps_url,
        price: finiteNumber(decide.primary.station.price_now),
        last_price: finiteNumber(decide.primary.station.last_price),
        observed_at: validStamp(decide.primary.station.observed_at),
        status: stringValue(decide.primary.station.status) ?? undefined,
        fresh: typeof decide.primary.station.fresh === "boolean" ? decide.primary.station.fresh : undefined,
        dist_km: finiteNumber(decide.primary.station.dist_km),
      }
    : undefined;
  const latestStation = useMemo(() => freshestStation(stations), [stations]);
  const freshStations = useMemo(
    () => stations
      .filter((station) => station.fresh === true && finiteNumber(station.price) !== null && validStamp(station.observed_at) !== null)
      .sort((left, right) => (stationPrice(left) ?? Infinity) - (stationPrice(right) ?? Infinity)),
    [stations],
  );
  const preliminaryAdvice = supportedWindow(decide) && !expiredDecision(decide);
  const observation = data.offline
    ? latestStation ?? primaryStation ?? primaryObservation
    : preliminaryAdvice
      ? primaryStation ?? primaryObservation
      : freshStations[0] ?? primaryStation ?? primaryObservation ?? latestStation;
  const observationPrice = finiteNumber(observation?.price)
    ?? (observation?.station_id === primaryStationId ? finiteNumber(decide?.primary.station.price_now) : null);
  const priceFetchedAt = validStamp(data.health?.prices?.fetched_at);
  const collectorPolledAt = validStamp(data.health?.collector?.last_poll_at);
  const observationAt = validStamp(observation?.observed_at);
  const latestReportAt = priceFetchedAt
    ?? collectorPolledAt
    ?? validStamp(latestStation?.observed_at);
  const latestReportSource = priceFetchedAt
    ? "Zeitpunkt des letzten Preisabrufs"
    : collectorPolledAt
      ? "Zeitpunkt des letzten Collector-Laufs"
      : latestStation?.name ?? "Zeitpunkt unbekannt";
  const scaleState = resolveScaleState(
    data,
    Date.now(),
    observationPrice !== null && observation?.fresh === true && observationAt !== null,
  );
  const isApproved = scaleState === "approved";
  const expectedPrice = isApproved ? finiteNumber(decide?.primary?.recommended_window?.expected_price) : null;
  const advantageCt = isApproved && expectedPrice !== null && observationPrice !== null
    ? priceBias(decide?.primary?.action, observationPrice, expectedPrice)
    : null;
  const positiveAdvantage = advantageCt !== null && advantageCt >= BIAS_TOLERANCE_CT;
  const rawPriceDelta = isApproved && expectedPrice !== null && observationPrice !== null
    ? observationPrice - expectedPrice
    : null;
  const needlePosition = rawPriceDelta === null || rawPriceDelta === 0
    ? 50
    : Math.max(24, Math.min(76, 50 + Math.sign(rawPriceDelta) * Math.min(26, Math.abs(rawPriceDelta) * 400)));
  const alternate = freshStations.find((station) => station.station_id !== observation?.station_id);
  const profile = app.profiles.find((item) => item.id === app.activeProfile);
  const liters =
    nonnegativeNumber(decide?.quantity?.used_liters) ??
    nonnegativeNumber(decide?.context?.liters) ??
    nonnegativeNumber(decide?.tank?.used_liters) ??
    nonnegativeNumber(profile?.liters);
  const contextCity = app.city || decide?.primary?.station?.city || observation?.city || latestStation?.city || "Ort nicht gewählt";
  const contextFuel = FUEL_NAMES[app.fuel] ?? "Kraftstoff";
  const routeMode = stringValue(decide?.context?.trip_mode) ?? stringValue(profile?.detour_mode);
  const routeLabel = routeMode === "onroute"
    ? "Route · unterwegs"
    : routeMode === "dedicated"
      ? "Route · Extrafahrt"
      : null;
  const verdict = scaleVerdict(scaleState, decide);
  const observedPriceText = observationPrice === null
    ? "Kein Preiswert verfügbar"
    : `${euroPerLiter(observationPrice)} · ${observationStampLabel(observationAt)}`;
  const window = decide?.primary?.recommended_window;
  const windowLabel = isApproved && window?.start && window.end
    ? `${clockLabel(window.start)}–${clockLabel(window.end)} Uhr`
    : null;
  const validUntilLabel = validStamp(decide?.valid_until)
    ? `gültig bis ${clockLabel(decide?.valid_until)} Uhr`
    : "Gültigkeit nicht angegeben";
  const meterDirection = !isApproved || rawPriceDelta === null || rawPriceDelta === 0
    ? "neutral"
    : rawPriceDelta > 0
      ? "later"
      : "now";
  const learning = isApproved ? learningLine(decide) : null;
  const confidence = isApproved && decide && (typeof decide.calibrated === "boolean" || decide.primary?.confidence_badge)
    ? decision.confidenceLabel
    : null;
  const blockReason = decide?.blocking_reasons?.[0];
  // Gesperrte Freigabe: drei getrennte Antworten statt einer erfundenen
  // Empfehlung — Marktvergleich (a), Umweg-Vergleich nur mit zwei frischen
  // Preisen (b), Warte-These pausiert mit genau einem Grund (c).
  const blocked = scaleState === "blocked" || (scaleState === "neutral" && decide?.decision_ready === false)
    ? blockedAnswers(decide, freshStations, {
        // Exakt der Preis, den die Waage darüber zeigt (in der gesperrten
        // Ansicht der günstigste frische) — nie eine zweite Zahl.
        stationId: observation?.station_id ?? null,
        name: observation?.name ?? null,
        price: observationPrice,
        fresh: observation?.fresh === true,
      })
    : null;
  const khpv = khpvBanner(decide?.khpv, (app.fuel as string | undefined) ?? (decide?.context?.fuel as string | undefined) ?? null);
  const noTimestampText = observationAt ? observationStampLabel(observationAt) : "Alter — · Zeitpunkt unbekannt";
  const decisionForObservedPrice = decide && observationPrice !== null
    ? {
        ...decide,
        primary: {
          ...decide.primary,
          station: { ...decide.primary.station, price_now: observationPrice },
        },
      }
    : decide;
  const decisionReasonLine = isApproved && decisionForObservedPrice
    ? biasLine(decisionForObservedPrice, "", (stamp) => clockLabel(stamp))
    : null;
  let invalidApprovedReason: string | null = null;
  if (scaleState === "neutral" && decide?.decision_ready === true) {
    if (!supportedWindow(decide)) {
      invalidApprovedReason = "Kein nutzbares freigegebenes Fenster.";
    } else if (!hasValidUntil(decide)) {
      invalidApprovedReason = "Gültigkeitszeitpunkt nicht gemeldet; Freigabe zeitlich nicht bestätigt.";
    } else if (observationPrice === null) {
      invalidApprovedReason = stationsLoading
        ? "Stationsbeobachtung wird noch geladen."
        : "Kein beobachteter Stationspreis verfügbar.";
    } else if (observation?.fresh === false) {
      invalidApprovedReason = "Stationspreis ist als nicht frisch gemeldet.";
    } else if (typeof observation?.fresh !== "boolean") {
      invalidApprovedReason = "Frische des Stationspreises nicht gemeldet.";
    } else if (observationAt === null) {
      invalidApprovedReason = "Beobachtungszeitpunkt des Stationspreises fehlt.";
    } else {
      invalidApprovedReason = "Kein nutzbares freigegebenes Fenster.";
    }
  }

  return (
    <div className="overview-page" data-testid="pruefstand-waage">
      <header className="scale-contextbar">
        <div className="scale-contextbar-title">
          <h1 className="scale-brandline">TankApp · Prüfstand-Waage</h1>
          <p className="scale-contextline">
            <span>{contextFuel}</span>
            <span aria-hidden="true">·</span>
            <span>{contextCity}</span>
            {routeLabel && <><span aria-hidden="true">·</span><span>{routeLabel}</span></>}
            {liters !== null && <><span aria-hidden="true">·</span><span>{litersLabel(liters)}</span></>}
          </p>
        </div>
        <div className={`scale-last-report ${data.offline ? "is-offline" : ""}`}>
          <span>Letzte Preismeldung</span>
          <strong className="numeric">{observationStampLabel(latestReportAt)}</strong>
          <small>{latestReportSource}</small>
        </div>
      </header>

      <StatusBanner
        state={scaleState}
        data={data}
        navigate={navigate}
        hasObservedPrice={observationPrice !== null}
        observationFresh={observation?.fresh === true}
        observationFreshnessKnown={typeof observation?.fresh === "boolean"}
        observationTimestampKnown={observationAt !== null}
        stationsLoading={stationsLoading}
      />

      <div className="balance-layout">
        <section
          className="balance-scale-card"
          aria-labelledby="balance-scale-heading"
          data-scale-state={scaleState}
        >
          <header className="balance-scale-header">
            <span className="eyebrow">Live-Entscheidung</span>
            <h2 id="balance-scale-heading"><CalendarClock size={18} aria-hidden="true" />Entscheidungs-Waage</h2>
            <p>Beobachteter Ist-Preis jetzt gegen das modellierte Später-Fenster.</p>
          </header>
          <div className="balance-pans">
            <section className="balance-pan balance-pan-observed" aria-labelledby="balance-now-heading">
              <div className="balance-pan-heading">
                <div>
                  <span className="balance-pan-kicker">Jetzt · Beobachtet</span>
                  <h3 id="balance-now-heading">{observation?.name ?? decision.stationName ?? "Stationspreis"}</h3>
                </div>
                <M3Chip tone={observation?.fresh === false ? "risk" : "neutral"}>
                  {isOpenStatus(observation)}
                </M3Chip>
              </div>
              <strong className="balance-price numeric">{euroPerLiter(observationPrice)}</strong>
              <div className="balance-observation-meta">
                <span><MapPin size={14} aria-hidden="true" />{observation?.city || decide?.primary?.station?.city || contextCity}</span>
                {nonnegativeNumber(observation?.dist_km) !== null && (
                  <span>{kilometers(nonnegativeNumber(observation?.dist_km))}</span>
                )}
              </div>
              <p className="balance-price-age">
                Preisstand {noTimestampText}
              </p>
              {stationsLoading && !observation && (
                <p className="balance-loading-inline" role="status">
                  <Loader2 size={13} className="spin-icon" aria-hidden="true" />
                  Stationen werden geladen …
                </p>
              )}
            </section>

            <section className="balance-pan balance-pan-modelled" aria-labelledby="balance-later-heading">
              <div className="balance-pan-heading">
                <div>
                  <span className="balance-pan-kicker">Später · Modelliert</span>
                  <h3 id="balance-later-heading">Prognosefenster</h3>
                </div>
                <M3Chip tone={isApproved ? "wait" : "neutral"}>
                  {isApproved ? "Freigegeben" : "Nicht freigegeben"}
                </M3Chip>
              </div>
              <strong className="balance-price balance-model-price numeric">
                {isApproved ? euroPerLiter(expectedPrice) : "—"}
              </strong>
              <p className="balance-window-label">
                {isApproved && windowLabel ? windowLabel : "Kein freigegebenes Fenster"}
              </p>
              {isApproved && positiveAdvantage ? (
                <p className="balance-advantage" data-testid="balance-advantage">
                  Möglich: ca. {centsPerLiter(advantageCt)} gegenüber dem beobachteten Preis.
                </p>
              ) : isApproved ? (
                <p className="balance-advantage balance-advantage-muted">
                  {advantageCt !== null && advantageCt > 0
                    ? `Unter ${centsPerLiter(BIAS_TOLERANCE_CT)}; kein relevanter Vorteil ausgewiesen.`
                    : "Kein positiver Vorteil aus diesem Preisvergleich ableitbar."}
                </p>
              ) : (
                <p className="balance-advantage balance-advantage-muted">
                  Nur neutraler Preisvergleich bis zur fachlichen Freigabe.
                </p>
              )}
              <p className="balance-model-caveat">
                {isApproved ? "Modellprognose · keine Garantie." : "Modellpreis bleibt ausgeblendet."}
              </p>
            </section>
          </div>

          <div className={`balance-meter balance-meter-${meterDirection}`}>
            <div className="balance-meter-labels"><span>Jetzt</span><span>Waage</span><span>Später</span></div>
            <div className="balance-meter-track" role="img" aria-label={isApproved ? `Modellierte Waage, Richtung ${meterDirection === "now" ? "Jetzt" : meterDirection === "later" ? "Später" : "neutral"}` : "Waage neutral: keine freigegebene Modellrichtung"}>
              <span className="balance-meter-midpoint" aria-hidden="true" />
              <span
                className="balance-meter-needle"
                data-testid="balance-needle"
                data-position={isApproved ? meterDirection : "neutral"}
                style={{ left: `${needlePosition}%` }}
                aria-hidden="true"
              />
            </div>
            <p>Waage zeigt nur die Richtung des modellierten Vorteils. Sie ersetzt keine Messung.</p>
          </div>

          <div className={`verdict-band verdict-${scaleState}`} data-testid="verdict-band">
            <div className="verdict-mainline">
              <span className="verdict-label">Urteil</span>
              <strong>{verdict}</strong>
            </div>
            <p>
              {scaleState === "approved"
                ? `Beobachtet: ${observedPriceText}. Fenster ${windowLabel ?? "—"}; ${validUntilLabel}. Erwartung, keine Garantie.`
                : scaleState === "offline"
                  ? `Letzter Stand: ${observedPriceText}. Backend offline — keine neue Freigabe.`
                  : scaleState === "loading"
                    ? "Beobachtete Preise und Freigabestatus werden abgerufen."
                    : scaleState === "blocked"
                      ? `Beobachtet: ${observedPriceText}.`
                      : `Beobachtet: ${observedPriceText}.${invalidApprovedReason ? ` ${invalidApprovedReason}` : blockReason ? ` ${formatBlockingReason(blockReason)}` : ""}`}
            </p>
            {isApproved && decisionReasonLine && (
              <p className="verdict-model-detail" data-testid="decision-bias">{decisionReasonLine}</p>
            )}
            {khpv && (
              <p className={`khpv-banner khpv-${khpv.tone}`} data-testid="khpv-banner" role="status">
                {khpv.text}
              </p>
            )}
          </div>

          <div className="decision-learning" aria-hidden={!learning && !confidence}>
            {confidence && <p className="decision-confidence"><ShieldCheck size={14} aria-hidden="true" />{confidence}</p>}
            {learning && <p className="muted-line learning-status" data-testid="decision-learning">{learning}</p>}
          </div>
        </section>

        <ContextCard
          state={scaleState}
          decide={decide}
          observation={observation}
          observationPrice={observationPrice}
          alternate={alternate}
          observedAt={observationAt}
          data={data}
        />
      </div>

      <EvidenceBench data={data} navigate={navigate} />

      {/* Die drei Antworten stehen bewusst **nach** der Waage: Sie erscheinen
          erst mit der Entscheidung. Oberhalb würde ihr Eintreffen Waage,
          Belege und Fußzeile verschieben — gemessen 0,13 CLS bei einem
          Budget von 0,10. Am Seitenende bewegt sich nur die Fußzeile. */}
      {blocked && (
        <section
          className="blocked-answers"
          aria-labelledby="blocked-answers-heading"
          data-testid="blocked-answers"
        >
          <header className="blocked-answers-header">
            <span className="eyebrow">Orientierung ohne Empfehlung</span>
            <h2 id="blocked-answers-heading">Was jetzt gilt — getrennt nach Beweisart</h2>
            <p>
              Solange die Freigabe fehlt, gibt es keine Warte- oder Tank-Empfehlung.
              Beobachtete Preise bleiben sichtbar, sind aber Marktvergleich — keine
              Prognose.
            </p>
          </header>
          <div className="blocked-answers-grid">
            {[blocked.price, blocked.detour, blocked.wait].map((item) => (
              <article
                className={`blocked-answer${item.paused ? " is-paused" : ""}`}
                key={item.title}
              >
                <span className="blocked-answer-kicker">{item.kicker}</span>
                <h3>{item.title}</h3>
                <strong className="numeric blocked-answer-value">{item.value}</strong>
                <p>{item.detail}</p>
              </article>
            ))}
          </div>
        </section>
      )}

      <footer className="scale-footer-note" role="note">
        <Info size={14} aria-hidden="true" />
        <span>Nur lesend/orientierend. Keine aktive Steuerung.</span>
      </footer>
    </div>
  );
}
