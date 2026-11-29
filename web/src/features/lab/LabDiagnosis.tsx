import { useEffect, useMemo, useState } from "react";
import { Activity, Clock3, Gauge, ShieldAlert, Timer } from "lucide-react";
import { api } from "../../api/client";
import type { JobsResponse, StatsSummaryResponse } from "../../api/types";
import { M3Card, M3Chip } from "../../components/ui/index";
import { clockLabel, countLabel, dateLabel, percentLabel } from "../../utils/format";
import {
  COHORT_LABEL,
  GATE_EARLY_N,
  GATE_TARGET_N,
  gateCountdown,
  jobRunLine,
  picpExplanation,
  voidReasonViews,
} from "./logic";

type Obj = Record<string, unknown>;
const obj = (value: unknown): Obj =>
  value && typeof value === "object" && !Array.isArray(value) ? (value as Obj) : {};
const num = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;
const text = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

/**
 * AP4 — „Gate-Status & Pipeline“.
 *
 * Drei Fragen, die das Labor bisher offenließ:
 *  1. Laufen Abrechnung und Kalibrierung überhaupt? (`/api/v1/jobs`)
 *  2. Wann ist n = 100 erreicht — und ab wann lohnt der Wechsel? (Ledger-Zähler)
 *  3. Warum ist PICP = 77,8 % im `raw`-Modus normal? (Vertrag, nicht Fehler)
 *
 * Dazu die Void-Gründe: Sie erklären, warum n langsamer steigt als „ein Tag,
 * eine Empfehlung“ — ohne sie wirkt der Zähler wie ein verlorener Tag.
 */
export function LabDiagnosis({ stats }: { stats: StatsSummaryResponse | null }) {
  const [jobs, setJobs] = useState<JobsResponse | null>(null);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [jobsLoaded, setJobsLoaded] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    api
      .get<JobsResponse>("jobs?lines=20", controller.signal)
      .then((payload) => {
        if (controller.signal.aborted) return;
        setJobs(payload);
        setJobsError(null);
        setJobsLoaded(true);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setJobs(null);
        setJobsError(error instanceof Error ? error.message : "jobs_unavailable");
        setJobsLoaded(true);
      });
    return () => controller.abort();
  }, []);

  const live = useMemo(() => {
    const s = stats ?? {};
    return obj(s.live_advice ?? s.live ?? s.advice);
  }, [stats]);
  const gateContext = useMemo(() => obj(live.gate_context ?? stats?.gate_context), [live, stats]);

  const n = num(live.gate_n ?? live.n);
  const target = num(live.min_recommendations ?? live.gate_target_n) ?? GATE_TARGET_N;
  const noAdviceCount = num(
    obj(live.void_reason_counts).no_advice ?? obj(live.void_reason_counts_all).no_advice,
  );
  const countdown = gateCountdown({
    n,
    target,
    estimatedDaysRemaining: num(live.estimated_days_remaining),
    noAdviceCount,
  });
  const calibrationMode = text(gateContext.calibration_mode);
  const decisionContract = text(gateContext.decision_contract);
  const fuel = text(gateContext.fuel);
  const cohort =
    [fuel, calibrationMode, decisionContract].filter(Boolean).join(" · ") || COHORT_LABEL;

  const picp = num(stats?.quality_metrics?.picp_95);
  const picpText = picpExplanation(picp, calibrationMode !== "pit_24h");

  const voidWindow = voidReasonViews(obj(live.void_reason_counts) as Record<string, unknown>);
  const voidAll = voidReasonViews(obj(live.void_reason_counts_all) as Record<string, unknown>);
  const allVoidRows = voidWindow.length > 0 ? voidWindow : voidAll;
  // Nur die drei häufigsten Gründe: Der Rest wird gezählt, aber nicht als
  // Zeile gezeichnet — sonst wächst die Karte mit jedem Altcode und schiebt
  // das Chart-Grid (CLS-Budget 0,1, gemessen auf ?tab=labor).
  const voidRows = allVoidRows.slice(0, 3);
  const voidRest = allVoidRows.length - voidRows.length;
  const voidRestCount = allVoidRows
    .slice(3)
    .reduce((sum, row) => sum + row.count, 0);
  const lastSettled = text(live.last_settled_at);

  const settlement = jobs?.jobs?.settlement;
  const models = jobs?.jobs?.models;
  const selection = jobs?.jobs?.selection;
  const calibrationJob = models?.last_success_at
    ? models
    : selection?.last_success_at
      ? selection
      : models ?? selection;
  const jobsEnabled = jobs?.jobs_enabled;

  return (
    <M3Card
      id="lab-status"
      className="lab-anchor"
      eyebrow="Pipeline"
      title="Gate-Status & Pipeline"
      subtitle={`Aktive Kohorte: ${cohort} · kohortenrein ab Modell-/Vertragswechsel`}
    >
      <dl className="kv-list">
        <div>
          <dt title="Job „settlement“ rechnet Empfehlungen des Vortags gegen beobachtete Preise ab.">
            <Activity size={13} aria-hidden="true" /> Letzte Abrechnung
          </dt>
          <dd>
            {lastSettled
              ? `${dateLabel(lastSettled)} · ${clockLabel(lastSettled)}`
              : "Noch keine Abrechnung im Ledger"}
            {settlement
              ? ` — ${jobRunLine(settlement as never)}`
              : jobsLoaded
                ? ""
                : " — Job-Status wird geladen …"}
          </dd>
        </div>
        <div>
          <dt title="Modell-/Kalibrierungslauf: fittet das Gate und schreibt die Quartals-/Bin-Kurve.">
            <Gauge size={13} aria-hidden="true" /> Letzter Kalibrierungslauf
          </dt>
          <dd>
            {calibrationJob
              ? jobRunLine(calibrationJob as never)
              : jobsLoaded
                ? "Kein Job-Lauf protokolliert"
                : "Job-Status wird geladen …"}
          </dd>
        </div>
        <div>
          <dt title="Zähler der aktiven Kohorte: gezählt werden nur bewertbare Settlements (win/loss/tie).">
            <Timer size={13} aria-hidden="true" /> Tage bis n = 100
          </dt>
          <dd>
            {countdown.text}
            {countdown.explanation && (
              <p className="muted-line" style={{ marginTop: 4, fontSize: "11px" }}>
                {countdown.explanation}
              </p>
            )}
            {jobsEnabled === false && (
              <span className="muted-line"> · Hintergrundjobs sind in diesem Dienst aus (--jobs)</span>
            )}
          </dd>
        </div>
        <div>
          <dt title="Nominal 95 %, Ziel ≥ 90 % Abdeckung der Tagesminima — im Roh-Modus erst nach dem Conformal-Gate.">
            <ShieldAlert size={13} aria-hidden="true" /> 95-%-Band (PICP)
          </dt>
          <dd>
            {picpText ?? (stats ? "Keine PICP-Messung verfügbar" : "PICP wird geladen …")}
            {calibrationMode && (
              <M3Chip tone={calibrationMode === "raw" ? "wait" : "go"}>
                {calibrationMode === "raw" ? "raw — unkalibriert" : calibrationMode}
              </M3Chip>
            )}
          </dd>
        </div>
        <div>
          <dt title="Void = nicht bewertbar; zählt nicht zu n, erklärt aber die Lücke zwischen Tagen und Zähler.">
            <Clock3 size={13} aria-hidden="true" /> Void-Gründe
          </dt>
          <dd>
            {voidRows.length > 0 ? (
              <ul className="lab-void-list" data-rows={voidRows.length}>
                {voidRows.map((row) => (
                  <li key={row.reason}>
                    <code>{row.reason}</code>{" "}
                    <b className="numeric">{countLabel(row.count)}</b> — {row.text}
                  </li>
                ))}
                {voidRest > 0 && (
                  <li className="muted-line">
                    + {voidRest} weitere {voidRest === 1 ? "Grund" : "Gründe"} ({" "}
                    <b className="numeric">{countLabel(voidRestCount)}</b> Fälle) im Ledger
                  </li>
                )}
              </ul>
            ) : stats ? (
              // Mindesthöhe hält den Platz: Die Zeile füllt später dieselbe
              // Höhe, statt das Grid nach unten zu schieben.
              <p className="lab-void-empty">Keine Void-Settlements protokolliert</p>
            ) : (
              <p className="lab-void-empty">Void-Gründe werden geladen …</p>
            )}
          </dd>
        </div>
      </dl>

      <p className="muted-line" role="note">
        Freigabe: {GATE_EARLY_N} = frühe Einschätzung, {GATE_TARGET_N} = voll kalibriert.
        Void-Zeilen stammen aus dem Advice-Ledger; die Zählung läuft je 30-Tage-Fenster,
        die Allzeit-Zahl steht daneben, sobald sie abweicht.
        {calibrationMode === "raw" &&
          ` Im Modus raw werden Intervalle noch nicht geweitet — PICP ${percentLabel(picp, 1)} ist daher der erwartete Zwischenstand.`}
        {jobsError && ` Jobs nicht lesbar (${jobsError}).`}
      </p>
    </M3Card>
  );
}
