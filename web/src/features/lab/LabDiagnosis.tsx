import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Activity, CircleHelp, Clock3, Gauge, Loader2, Percent, ShieldAlert, Timer } from "lucide-react";
import { api, ApiError } from "../../api/client";
import { requestLab, timedLabRequest } from "./useLabResource";
import type { CausalDiagnoseResponse, CohortDiagnoseResponse, JobsResponse, JobStatus, ReplayRunRecord, StatsSummaryResponse, WorkersResponse } from "../../api/types";
import {
  onlineWorkers,
  parseWorkers,
  resolveTargetWorkerId,
  withDownloadTicket,
  workerDownloadPath,
  workerStatusLine,
  workerTargetOptions,
  type WorkerDownloadKind,
} from "./remoteWorker";
import { M3Card, M3Chip } from "../../components/ui/index";
import { clockLabel, countLabel, dateLabel, percentLabel } from "../../utils/format";
import {
  COHORT_LABEL,
  GATE_EARLY_N,
  GATE_TARGET_N,
  REPLAY_OPTIONS,
  decisionModeLabel,
  decisionProbabilityModeOf,
  gateCountdown,
  grayZoneShadowText,
  gateStageLabel,
  gateStageShortLabel,
  jobRunLine,
  picpExplanation,
  voidReasonViews,
  noAdviceCauseLine,
} from "./logic";

type Obj = Record<string, unknown>;
const obj = (value: unknown): Obj =>
  value && typeof value === "object" && !Array.isArray(value) ? (value as Obj) : {};
const num = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;
const text = (value: unknown): string | null =>
  typeof value === "string" && value.length > 0 ? value : null;

/**
 * HTTPS exposes the modern Clipboard API, but TankApp is deliberately also a
 * LAN HTTP app.  Keep a user-gesture fallback for those NAS installations;
 * otherwise the diagnosis button would promise a copy operation it cannot do.
 */
function shortDuration(seconds: number | null | undefined): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  const rounded = Math.round(seconds);
  if (rounded < 60) return "unter 1 Min.";
  const minutes = Math.round(rounded / 60);
  return `${minutes} Min.`;
}

function causalProgressLine(progress: CausalDiagnoseResponse["progress"]): string | null {
  if (!progress) return "Zwischenstand wird geladen …";
  const counts = progress.completed != null && progress.total != null
    ? ` · ${countLabel(progress.completed)} von ${countLabel(progress.total)} Fit-Gruppen`
    : "";
  const percent = progress.percent != null ? ` (${progress.percent.toFixed(0)} %)` : "";
  const elapsed = shortDuration(progress.elapsed_seconds);
  const eta = shortDuration(progress.estimated_remaining_seconds);
  const timing = elapsed
    ? ` · bisher ${elapsed}${eta ? ` · ungefähr noch ${eta}` : ""}`
    : "";
  return `${progress.message}${counts}${percent}${timing}`;
}

function causalResultLine(result: CausalDiagnoseResponse["result"]): string | null {
  if (!result) return null;
  const coverage = obj(result.coverage).all;
  const coverageAll = obj(coverage);
  const selected = num(coverageAll.selected_n) ?? result.selected_n;
  const unpaired = num(coverageAll.unpaired_n) ?? 0;
  if (selected == null || selected <= 0) return "Keine auswertbaren gespeicherten Replay-Fälle in dieser Kohorte.";
  if (unpaired > 0 || result.paired_n !== selected) {
    const reasons = (result.coverage_reasons ?? [])
      .filter((reason) => reason.count > 0)
      .slice(0, 2)
      .map((reason) => `${reason.label} (${countLabel(reason.count)})`)
      .join(", ");
    const detail = reasons ? ` Nicht rekonstruiert: ${reasons}.` : "";
    return `${countLabel(result.paired_n ?? 0)} von ${countLabel(selected)} Fällen sind gepaart – keine Ursachenbehauptung bei unvollständiger Abdeckung.${detail}`;
  }
  const variants = obj(result.ablations);
  const baseline = obj(obj(variants.baseline).groups).all;
  const baselineBrier = num(obj(obj(baseline).after).brier);
  const candidates = Object.entries(variants)
    .filter(([name]) => name !== "baseline")
    .map(([name, payload]) => {
      const brier = num(obj(obj(obj(obj(payload).groups).all).after).brier);
      return { name, brier };
    })
    .filter((row): row is { name: string; brier: number } => row.brier != null)
    .sort((left, right) => left.brier - right.brier);
  const componentCoverage = Object.entries(obj(result.ablation_coverage))
    .map(([name, payload]) => {
      const coverage = obj(payload);
      const eligible = num(coverage.eligible_n) ?? selected;
      const scored = num(coverage.scored_n) ?? 0;
      const firstReason = Array.isArray(coverage.reasons) ? obj(coverage.reasons[0]) : {};
      return {
        name,
        eligible,
        scored,
        brierAvailable: coverage.brier_available === true,
        reason: text(firstReason.label),
      };
    });
  const incomplete = componentCoverage.filter(
    (row) => row.scored !== row.eligible || !row.brierAvailable,
  );
  const hasCompleteComponentCoverage = componentCoverage.length > 0 && incomplete.length === 0;
  const hasEveryBrier = hasCompleteComponentCoverage
    && candidates.length === componentCoverage.length
    && baselineBrier != null;
  const execution = obj(result.execution);
  const workers = num(execution.workers);
  const executionLine = execution.mode === "parallel" && workers != null
    ? ` Mehrkern: ${countLabel(workers)} Prozesse.`
    : execution.mode === "serial_fallback"
      ? " Mehrkern-Fallback: verbleibende Gruppen seriell gerechnet."
      : "";
  if (!hasEveryBrier) {
    const details = incomplete.slice(0, 2).map((row) => {
      const reason = row.reason ? `, ${row.reason}` : "";
      return `${row.name} ${countLabel(row.scored)}/${countLabel(row.eligible)}${reason}`;
    }).join(" · ");
    const suffix = details
      ? ` Fehlende Komponentenwerte: ${details}.`
      : componentCoverage.length === 0
        ? " Die Komponentenabdeckung wurde nicht übertragen; App- und Diagnoseversion stimmen nicht überein."
        : " Der Komponenten-Brier ist trotz vollständiger Komponenten-Scores nicht aggregiert.";
    return `${countLabel(selected)} gepaarte Fälle – Komponentenmessung vorhanden, aber ohne vollständigen Brier-Vergleich.${suffix}${executionLine} Keine Ursachenbehauptung und kein Modellfix.`;
  }
  const best = candidates[0];
  const delta = best.brier - baselineBrier;
  const direction = delta < -0.00005 ? "senkt" : delta > 0.00005 ? "erhöht" : "verändert nicht";
  return `${countLabel(selected)} gepaarte Fälle · Basis-Brier ${baselineBrier.toFixed(4)} · „${best.name}“ ${direction} ihn auf ${best.brier.toFixed(4)}.${executionLine} Das ist ein Ablationshinweis, kein Modellfix.`;
}

async function copyText(textToCopy: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(textToCopy);
      return;
    } catch {
      // HTTP contexts can expose the API but reject its secure-context call.
      // The synchronous legacy route remains valid inside this click handler.
    }
  }
  const textarea = document.createElement("textarea");
  textarea.value = textToCopy;
  textarea.setAttribute("readonly", "");
  textarea.setAttribute("aria-hidden", "true");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.append(textarea);
  let copied = false;
  try {
    textarea.focus();
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    copied = typeof document.execCommand === "function" && document.execCommand("copy");
  } catch {
    // Report one clear, browser-neutral error below.
  } finally {
    textarea.remove();
  }
  if (!copied) throw new Error("Zwischenablage nicht verfügbar");
}

const JOB_DISPLAY_NAMES: Record<string, string> = {
  models: "Modelle & Prognosen",
  settlement: "Empfehlungs-Abrechnung",
  selection: "Stations-Selektion",
  archive: "Archiv-Abgleich",
  replay: "Historie nachrechnen",
};

function isRunningJob(job: JobStatus | null | undefined): boolean {
  // `pausing` rechnet den aktuellen Tag noch zu Ende — der Balken läuft
  // weiter, nur das Anhalten ist schon angefordert (A21-B5.5).
  return ["running", "queued", "pending", "pausing"].includes(
    String(job?.state ?? "").toLowerCase(),
  );
}

function rawJobPct(job: JobStatus | null | undefined): number {
  if (typeof job?.progress_pct === "number" && Number.isFinite(job.progress_pct)) {
    return Math.min(99, Math.max(0, job.progress_pct));
  }
  if (typeof job?.progress?.pct === "number" && Number.isFinite(job.progress.pct)) {
    return Math.min(99, Math.max(0, job.progress.pct));
  }
  return 0;
}

function replayDuration(seconds: unknown): string {
  const value = num(seconds);
  if (value == null || value < 0) return "—";
  const total = Math.floor(value);
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  return minutes > 0 ? `${minutes} m ${rest} s` : `${rest} s`;
}

function replayStatus(run: ReplayRunRecord): { label: string; tone: "go" | "wait" | "risk" } {
  const status = String(run.status ?? "").toLowerCase();
  const failed = num(run.days_error) ?? num(run.folds_failed) ?? 0;
  const total = num(run.days_total) ?? num(run.days) ?? 0;
  if (status === "interrupted") return { label: "Unterbrochen", tone: "wait" };
  if (["failed", "waiting", "aborted"].includes(status)) return { label: "Fehlgeschlagen", tone: "risk" };
  if (["partial"].includes(status) || failed > 0 || (total > 0 && num(run.days_ok) !== total)) {
    return { label: "Teilweise / mit Fehlern", tone: "wait" };
  }
  return { label: "Erfolgreich", tone: "go" };
}

const REPLAY_SKIP_TEXT: Record<string, string> = {
  insufficient_data: "Zu wenig Historie",
  outcome_void: "Fenster nicht abrechenbar",
  fold_error: "Fold-Fehler",
  no_advice: "Keine Empfehlung",
  gray_zone: "Grauzone (nur Schatten)",
  decision_error: "Entscheidung gescheitert",
};

const ACTION_TEXT: Record<string, string> = {
  wait: "Warten",
  refuel_now: "Jetzt",
  refuel_elsewhere: "Woanders",
  no_advice: "Keine",
  gray_zone: "Grauzone",
};

/** „08:00: Jetzt 22, Warten 8“ je Uhrzeit — zeigt, ob der Replay beide Fälle sieht. */
function decisionsByHourText(value: unknown): string {
  return Object.entries(obj(value))
    .map(([hour, counts]) => {
      const parts = Object.entries(obj(counts))
        .filter((entry): entry is [string, number] => typeof entry[1] === "number")
        .map(([action, count]) => `${ACTION_TEXT[action] ?? action} ${count}`);
      return `${hour}: ${parts.join(", ")}`;
    })
    .join(" · ");
}

/** „raw 08:00: 50 % → 42 % (30)“ — vorhergesagt gegen eingetroffen je Uhrzeit. */
function calibrationByHourText(value: unknown): string {
  return Object.entries(obj(value))
    .flatMap(([mode, hours]) =>
      Object.entries(obj(hours)).map(([hour, raw]) => {
        const row = obj(raw);
        const p = num(row.mean_p);
        const rate = num(row.hit_rate);
        return p == null || rate == null
          ? null
          : `${mode} ${hour}: ${percentLabel(p * 100, 0)} → ${percentLabel(rate * 100, 0)} (${countLabel(num(row.n) ?? 0)})`;
      }),
    )
    .filter((line): line is string => line != null)
    .join(" · ");
}

const REPLAY_PHASE_TEXT: Record<string, string> = {
  prepare: "Vorbereitung",
  refresh: "Modelllauf",
  score: "Bewertung",
  decide: "Entscheidung",
  settle: "Abrechnung",
  worker: "Rechenprozess",
};

/** Ein Fold-Fehler mit Phase und letzter Codestelle, soweit der Lauf sie nennt. */
function replayErrorLine(error: Obj): string {
  const phase = typeof error.phase === "string" ? REPLAY_PHASE_TEXT[error.phase] ?? error.phase : null;
  const tail = Array.isArray(error.traceback_tail) ? error.traceback_tail : [];
  const place = tail.length > 0 ? ` (${String(tail[tail.length - 1])})` : "";
  return `${String(error.day ?? "Tag")}: ${phase ? `${phase} — ` : ""}${String(error.error ?? "Fehler")}${place}`;
}

function reasonSummary(reasons: unknown): string {
  const counts = obj(reasons);
  return Object.entries(counts)
    .filter((entry): entry is [string, number] => typeof entry[1] === "number")
    .map(([reason, count]) => `${reason}: ${count}`)
    .join(" · ");
}

function activeJobStep(job: JobStatus | null | undefined): string {
  if (!job) return "";
  if (job.current_step) return job.current_step;
  const phase = job.progress?.phase_label ?? job.progress?.phase ?? "";
  if (!phase) return "Läuft …";
  return job.progress?.total
    ? `${phase} (${job.progress.step ?? 0}/${job.progress.total})`
    : phase;
}

/**
 * „Freigabe-Stufe, Stichprobe & Aktionen“.
 *
 * Drei Fragen, die das Labor bisher offenließ:
 *  1. Laufen Abrechnung und Kalibrierung überhaupt? (`/api/v1/jobs`)
 *  2. Wann ist n = 100 erreicht — und ab wann lohnt der Wechsel? (Ledger-Zähler)
 *  3. Warum ist PICP = 77,8 % im `raw`-Modus normal? (Vertrag, nicht Fehler)
 *
 * Dazu die Void-Gründe: Sie erklären, warum n langsamer steigt als „ein Tag,
 * eine Empfehlung“ — ohne sie wirkt der Zähler wie ein verlorener Tag.
 */
export function LabDiagnosis({
  stats,
  stale = false,
  unavailable = false,
  pollingInterval = 30_000,
  refreshKey = 0,
  onJobComplete,
  children,
}: {
  stats: StatsSummaryResponse | null;
  stale?: boolean;
  unavailable?: boolean;
  pollingInterval?: number;
  refreshKey?: number;
  onJobComplete?: () => void;
  /** Inhalt für die eingeklappten Technik-Details (Modell-Pipeline & Vertrag). */
  children?: ReactNode;
}) {
  const [jobs, setJobs] = useState<JobsResponse | null>(null);
  const [jobsError, setJobsError] = useState<string | null>(null);
  const [jobsStale, setJobsStale] = useState(false);
  const [jobsLoaded, setJobsLoaded] = useState(false);
  const [displayPct, setDisplayPct] = useState<number>(0);
  const [workersResponse, setWorkersResponse] = useState<WorkersResponse | null>(null);
  const [targetWorkerId, setTargetWorkerId] = useState("");
  const [tokenPending, setTokenPending] = useState(false);
  const [rotateConfirm, setRotateConfirm] = useState(false);
  const [tokenNote, setTokenNote] = useState<string | null>(null);
  const [replayPending, setReplayPending] = useState<string | null>(null);
  const [replayNote, setReplayNote] = useState<string | null>(null);
  // Pause/Fortsetzen (A21-B5.5): eigener Sperrzustand, damit ein Doppelklick
  // keinen zweiten Auftrag schickt, bevor der erste bestätigt ist.
  const [replayControlPending, setReplayControlPending] = useState<"pause" | "resume" | null>(null);
  const [pauseRequested, setPauseRequested] = useState(false);
  // Technik-Details (Nachrechnen-Protokoll, Laufzeiten, Modellvertrag):
  // eingeklappt als Standard — außer ein Deep-Link (#lab-technical/#lab-replay)
  // oder ein laufendes/pausiertes Nachrechnen verlangt den Bereich.
  const [technicalOpen, setTechnicalOpen] = useState(() =>
    typeof window !== "undefined" &&
    /^#(lab-technical|lab-replay)$/.test(window.location.hash),
  );
  const [diagnosePending, setDiagnosePending] = useState(false);
  const [diagnoseNote, setDiagnoseNote] = useState<string | null>(null);
  const [causalPending, setCausalPending] = useState(false);
  const [causalDiagnosis, setCausalDiagnosis] = useState<CausalDiagnoseResponse | null>(null);
  const jobsRef = useRef<JobsResponse | null>(null);
  const reloadJobsRef = useRef<() => void>(() => {});
  const cancelJobsRef = useRef<() => void>(() => {});
  const mountedRef = useRef(false);
  const replayControllerRef = useRef<AbortController | null>(null);
  const wasRunningRef = useRef(false);
  const activeRunKeyRef = useRef<string | null>(null);
  const onJobCompleteRef = useRef(onJobComplete);
  onJobCompleteRef.current = onJobComplete;

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; replayControllerRef.current?.abort(); };
  }, []);

  useEffect(() => {
    let stopped = false;
    let sequence = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;
    const cancel = () => {
      sequence += 1;
      controller?.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
    const load = async () => {
      cancel();
      const current = sequence;
      controller = new AbortController();
      try {
        const payload = await requestLab<JobsResponse>("jobs?lines=20", controller);
        if (stopped || current !== sequence) return;
        if (!payload || typeof payload !== "object" || !payload.jobs || typeof payload.jobs !== "object" || Array.isArray(payload.jobs)) throw new Error("Ungültiger Job-Status");
        const running = Object.values(payload.jobs).some(isRunningJob);
        if (wasRunningRef.current && !running) onJobCompleteRef.current?.();
        wasRunningRef.current = running;
        jobsRef.current = payload;
        setJobs(payload);
        setJobsError(null);
        setJobsStale(false);
        setJobsLoaded(true);
      } catch (error: unknown) {
        if (stopped || current !== sequence) return;
        const message = error instanceof Error ? error.message : "jobs_unavailable";
        if (jobsRef.current !== null) {
          setJobsStale(true);
          setJobsError(null);
        } else {
          setJobsError(message);
        }
        setJobsLoaded(true);
      } finally {
        if (!stopped && current === sequence) {
          const running = Object.values(jobsRef.current?.jobs ?? {}).some(isRunningJob);
          timer = setTimeout(load, running ? 2500 : Math.max(5000, pollingInterval));
        }
      }
    };
    cancelJobsRef.current = cancel;
    reloadJobsRef.current = () => void load();
    void load();
    return () => {
      stopped = true;
      cancel();
      reloadJobsRef.current = () => {};
      cancelJobsRef.current = () => {};
    };
  }, [pollingInterval, refreshKey]);

  // Externe Worker: eigener, ruhiger Poll (10 s; der NAS-Heartbeat-Takt des
  // Workers ist derselbe). Ein Fehler löscht den letzten Stand nicht — die
  // Statuszeile bleibt ehrlich, statt zu flackern.
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let controller: AbortController | null = null;
    const load = async () => {
      controller?.abort();
      controller = new AbortController();
      try {
        const payload = await api.get<WorkersResponse>("lab/workers", controller.signal);
        if (stopped) return;
        setWorkersResponse({
          ...(payload ?? {}),
          workers: parseWorkers(payload),
        } as WorkersResponse);
      } catch {
        // Letzter Stand bleibt; der nächste Takt versucht es erneut.
      } finally {
        if (!stopped) timer = setTimeout(load, 10_000);
      }
    };
    void load();
    return () => {
      stopped = true;
      controller?.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, []);

  const startReplay = useCallback(async (fromDate: string, remoteTarget?: string, remoteLabel?: string) => {
    if (replayControllerRef.current) return;
    const controller = new AbortController();
    replayControllerRef.current = controller;
    cancelJobsRef.current();
    setReplayPending(fromDate);
    setReplayNote(null);
    try {
      const body = remoteTarget
        ? { from_date: fromDate, target_worker_id: remoteTarget }
        : { from_date: fromDate };
      await timedLabRequest(() => api.post("lab/replay", body, controller.signal), controller);
      if (!mountedRef.current || controller.signal.aborted) return;
      wasRunningRef.current = true;
      // Option-Label ist „Auf <Host> rechnen (N Kerne)" — die Notiz braucht
      // nur den Host (QA U3, kein doppeltes „an Auf … rechnen").
      const shortLabel = (remoteLabel ?? "")
        .replace(/^Auf\s+/, "")
        .replace(/\s+rechnen\s*\(.*\)\s*$/, "");
      setReplayNote(remoteTarget
        ? `Replay an ${shortLabel || "den Worker"} übergeben — Fortschritt oben.`
        : `Replay seit ${fromDate} gestartet — Fortschritt oben.`);
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      const message = error instanceof Error ? error.message : "replay_failed";
      const alreadyRunning = message.includes("job_already_running") || (error instanceof ApiError && error.code === "job_already_running");
      const workerGone = error instanceof ApiError && (error.code === "worker_offline" || error.code === "worker_unknown");
      if (alreadyRunning) wasRunningRef.current = true;
      setReplayNote(alreadyRunning
        ? "Es läuft bereits ein Replay — Fortschritt oben."
        : workerGone
          ? "Der gewählte Worker ist nicht mehr verbunden — bitte die Auswahl prüfen oder lokal starten."
          : `Replay-Start nicht bestätigt (${message}). Job-Status prüfen.`);
    } finally {
      if (replayControllerRef.current === controller) replayControllerRef.current = null;
      if (mountedRef.current) {
        setReplayPending(null);
        reloadJobsRef.current();
      }
    }
  }, []);

  /**
   * Pause anfordern oder fortsetzen — ein Auftrag, ein Sperrzustand.
   *
   * Der Knopf bleibt bis zur Antwort gesperrt (`replayControlPending`) und
   * ein „Pause“-Wunsch wirkt sofort als `pausing` in der Anzeige
   * (`pauseRequested`): Der Nutzer sieht „Pausiert nach aktuellem Schritt…“,
   * statt in der Zwischenzeit erneut klicken zu können.
   */
  const controlReplay = useCallback(async (action: "pause" | "resume") => {
    if (replayControllerRef.current) return;
    const controller = new AbortController();
    replayControllerRef.current = controller;
    cancelJobsRef.current();
    setReplayControlPending(action);
    setReplayNote(null);
    if (action === "pause") setPauseRequested(true);
    try {
      await timedLabRequest(
        () => api.post(`lab/replay/${action}`, {}, controller.signal),
        controller,
      );
      if (!mountedRef.current || controller.signal.aborted) return;
      setReplayNote(
        action === "pause"
          ? "Pause angefordert — der aktuelle Tag wird noch zu Ende gerechnet."
          : "Replay wird ab dem gespeicherten Stand fortgesetzt.",
      );
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      if (action === "pause") setPauseRequested(false);
      const code = error instanceof ApiError ? error.code : null;
      if (code === "not_running") {
        setReplayNote("Es läuft gerade kein Replay — nichts zu pausieren.");
      } else if (code === "nothing_to_resume") {
        setReplayNote("Kein gespeicherter Stand vorhanden — bitte neu starten.");
      } else if (code === "job_already_running") {
        setReplayNote("Es läuft bereits ein Replay — Fortschritt oben.");
      } else {
        const message = error instanceof Error ? error.message : "replay_control_failed";
        setReplayNote(`Umschalten nicht bestätigt (${message}). Job-Status prüfen.`);
      }
    } finally {
      if (replayControllerRef.current === controller) replayControllerRef.current = null;
      if (mountedRef.current) {
        setReplayControlPending(null);
        reloadJobsRef.current();
      }
    }
  }, []);

  /**
   * Worker-Downloads mit Ticket öffnen: Die Einrichtungsdatei (und ein lokal
   * abgelegtes Binary) hängt hinter dem Read-Token des NAS; der Browser-
   * Klick mintet vorher ein 10-Minuten-Ticket. Schlägt das Minten fehl
   * (z. B. Hintergrundjobs aus), fällt der Klick ehrlich auf die bloße URL
   * zurück — der Server antwortet dann mit seinem Fehlerbild.
   */
  const openWorkerDownload = useCallback(
    async (kind: WorkerDownloadKind, downloads?: WorkersResponse["downloads"]) => {
      const path = workerDownloadPath(kind, downloads);
      let ticket: string | null = null;
      try {
        const minted = await api.post<{ ticket?: string }>(
          "lab/worker/download-ticket",
          { kind },
        );
        ticket = minted?.ticket ?? null;
      } catch {
        ticket = null;
      }
      // Download auslösen, ohne die GUI zu verlassen (QA U5): Ein
      // temporärer Anker-Klick lädt die Datei (der Server antwortet mit
      // Attachment bzw. leitet aufs Release-Asset um), die Seite bleibt.
      const anchor = document.createElement("a");
      anchor.href = withDownloadTicket(path, ticket);
      anchor.download = "";
      anchor.rel = "noopener";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
    },
    [],
  );

  /** Fleet-Token erneuern: bestehende Worker behalten ihr Credential. */
  const rotateWorkerToken = useCallback(async () => {
    if (tokenPending) return;
    setTokenPending(true);
    setTokenNote(null);
    try {
      const res = await api.post<{ token?: string; source?: string }>(
        "lab/worker/rotate-token",
        {},
      );
      setRotateConfirm(false);
      setTokenNote(
        res?.source === "configured"
          ? "Token steht in der NAS-Konfiguration (TANKAPP_WORKER_TOKEN) — hier wurde nichts geändert. Zum Wechseln dort neu setzen und Dienst neu starten."
          : "Neues Token gilt ab sofort. Bereits eingerichtete Worker rechnen mit ihrem eigenen Zugang weiter; für neue Rechner die Einrichtungsdatei frisch laden.",
      );
    } catch (error: unknown) {
      const message = error instanceof Error ? error.message : "rotate_failed";
      setTokenNote(`Token konnte nicht erneuert werden (${message}).`);
    } finally {
      setTokenPending(false);
    }
  }, [tokenPending]);

  const activeJobEntry = useMemo(() => {
    const map = jobs?.jobs;
    if (!map) return null;
    for (const key of ["replay", "models", "settlement", "selection", "archive"]) {
      const candidate = map[key];
      if (isRunningJob(candidate)) return { key, job: candidate! };
    }
    return null;
  }, [jobs]);

  const activeRealPct = activeJobEntry ? rawJobPct(activeJobEntry.job) : 0;
  const activeKey = activeJobEntry
    ? `${activeJobEntry.key}:${activeJobEntry.job.started_at ?? ""}`
    : null;

  useEffect(() => {
    if (!activeKey) {
      activeRunKeyRef.current = null;
      setDisplayPct(0);
      return;
    }
    if (activeRunKeyRef.current !== activeKey) {
      activeRunKeyRef.current = activeKey;
      setDisplayPct(Math.max(2, activeRealPct));
    } else {
      setDisplayPct((prev) => Math.max(prev, activeRealPct));
    }
  }, [activeKey, activeRealPct]);

  useEffect(() => {
    if (!activeKey) return;
    const cap = Math.min(98, Math.max(activeRealPct + 12, 12));
    const timer = window.setInterval(() => {
      setDisplayPct((prev) => (prev < cap ? Math.min(cap, prev + 1) : prev));
    }, 1200);
    return () => window.clearInterval(timer);
  }, [activeKey, activeRealPct]);

  const live = useMemo(() => {
    const s = stats ?? {};
    return obj(s.live_advice ?? s.live ?? s.advice);
  }, [stats]);
  const gateContext = useMemo(() => obj(live.gate_context ?? stats?.gate_context), [live, stats]);

  const n = num(live.gate_n);
  const target = num(live.min_recommendations ?? live.gate_min_n ?? live.gate_target_n) ?? GATE_TARGET_N;
  const releaseReady = typeof live.release_ready === "boolean" ? live.release_ready : null;
  const voidCount = (reason: string) =>
    num(obj(live.void_reason_counts)[reason] ?? obj(live.void_reason_counts_all)[reason]);
  const grayZoneCount = voidCount("gray_zone");
  const noAdviceCount =
    voidCount("no_advice") == null && grayZoneCount == null
      ? null
      : (voidCount("no_advice") ?? 0) + (grayZoneCount ?? 0);
  const countdown = gateCountdown({
    n,
    target,
    estimatedDaysRemaining: num(live.estimated_days_remaining),
    noAdviceCount,
    releaseReady,
  });
  const gateStage = text(live.gate_stage);
  const stageText =
    text(live.gate_stage_label) ?? gateStageLabel(gateStage, n, target);
  // 0.95.0 Entkopplung (siehe `decisionProbabilityModeOf`): bewusst getrennt
  // von der Freigabestufe — der Modus sagt, was vorhergesagt wird; die Stufe,
  // wie weit die Kalibrierung ist.
  const decisionProbabilityMode = useMemo(
    () => decisionProbabilityModeOf(text(gateContext.model_contract)),
    [gateContext],
  );
  const replayN = num(live.gate_n_replay ?? live.replay_n);
  const liveN = num(live.gate_n_live);
  const calibrationMode = text(gateContext.calibration_mode);
  const decisionContract = text(gateContext.decision_contract);
  const fuel = text(gateContext.fuel);
  const cohort =
    [fuel, calibrationMode, decisionContract].filter(Boolean).join(" · ") || COHORT_LABEL;

  const picp = num(stats?.quality_metrics?.picp_95);
  const picpText = picpExplanation(picp, calibrationMode !== "pit_24h");

  // Grauzone hat eine eigene Zeile: Sie ist bewertbar, nur keine Empfehlung.
  const voidOnly = (counts: unknown) =>
    voidReasonViews(obj(counts)).filter((row) => row.reason !== "gray_zone");
  const voidWindow = voidOnly(live.void_reason_counts);
  const voidAll = voidOnly(live.void_reason_counts_all);
  const shadowWindow = obj(live.gray_zone_shadow);
  const shadowRecent = (num(shadowWindow.n) ?? 0) > 0;
  const shadowText = grayZoneShadowText(shadowRecent ? shadowWindow : obj(live.gray_zone_shadow_all));
  const allVoidRows = voidWindow.length > 0 ? voidWindow : voidAll;
  // Phase 0: `no_advice` ist eine Summe aus fünf Ursachen (decline_code).
  // Dieselbe Fensterwahl wie die Void-Liste; ohne Aufschlüsselung (Altbestand)
  // bleibt die Zeile unverändert — kein zusätzlicher Block, kein Layout-Sprung.
  const noAdviceCauses = noAdviceCauseLine(
    (voidWindow.length > 0
      ? obj(live.no_advice_reason_counts)
      : obj(live.no_advice_reason_counts_all)) as Record<string, unknown>,
  );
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
  const replayJob = jobs?.jobs?.replay;
  const replayRuns = [...(replayJob?.runs ?? [])].reverse();
  const activeReplayLogs = replayJob?.logs ?? [];
  useEffect(() => {
    const onHash = () => {
      if (/^#(lab-technical|lab-replay)$/.test(window.location.hash)) setTechnicalOpen(true);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  // A21-B5.5: Pause- und Fortsetzen-Knopf hängen am Job-Zustand, nicht am
  // Browser-Gedächtnis. Nach einem Reload steht derselbe Stand wieder da.
  const replayState = String(replayJob?.state ?? "").toLowerCase();
  const replayRunning = replayState === "running" || replayState === "pausing";
  const replayPausing = replayState === "pausing" || (replayState === "running" && pauseRequested);
  const replayPaused = replayState === "paused";
  // Unterbrochen ist fortsetzbar wie pausiert (Checkpoint auf dem NAS).
  const replayInterrupted = replayState === "interrupted";
  // Läuft oder ruht ein Nachrechnen, öffnet sich der Technik-Bereich von
  // selbst — Fortschritt und Pause-Knopf sollen nicht gesucht werden.
  useEffect(() => {
    if (replayRunning || replayPaused || replayInterrupted) setTechnicalOpen(true);
  }, [replayRunning, replayPaused, replayInterrupted]);
  const replayCursor = text(replayJob?.cursor);
  const replayDone = num(replayJob?.done);
  const replayTotal = num(replayJob?.total);
  const replayCursorLabel = replayCursor ? dateLabel(`${replayCursor}T12:00:00Z`) : "—";
  // Externer Worker: Auswahl gegen die lebende Liste halten (offline → lokal).
  const workerList = workersResponse?.workers ?? [];
  const connectedWorkers = onlineWorkers(workerList);
  const resolvedTargetWorkerId = resolveTargetWorkerId(targetWorkerId, workerList);
  const targetOptions = workerTargetOptions(workerList);
  const resolvedTargetLabel =
    targetOptions.find((option) => option.value === resolvedTargetWorkerId)?.label ?? "Lokal auf NAS";
  const workerDownloads = workersResponse?.downloads;
  const windowsWorkerHref = workerDownloads?.windows_local ?? "/api/lab/worker/download/windows";
  const linuxWorkerHref = workerDownloads?.linux_local ?? "/api/lab/worker/download/linux";
  const replayPausedText = !replayCursor
    ? replayDone != null && replayTotal != null
      ? `Pausiert vor dem ersten Tag · Tag ${replayDone}/${replayTotal}`
      : "Pausiert vor dem ersten Tag"
    : replayDone != null && replayTotal != null
      ? `Pausiert bei ${replayCursorLabel} · Tag ${replayDone}/${replayTotal}`
      : `Pausiert bei ${replayCursorLabel}`;
  // Remote-Lauf: Wer rechnet (Hostname aus dem Job-Stand) und ist er noch
  // verbunden? (QA U2/U4 — sonst bleibt der Balken kommentarlos stehen.)
  const replayWorkerHost = text(replayJob?.worker_hostname);
  const replayTargetWorkerId = text(replayJob?.target_worker_id);
  const replayWorkerGone = Boolean(
    replayTargetWorkerId &&
      !connectedWorkers.some((worker) => worker.worker_id === replayTargetWorkerId),
  );
  const copyDiagnose = useCallback(async () => {
    if (diagnosePending) return;
    setDiagnosePending(true);
    setDiagnoseNote(null);
    const controller = new AbortController();
    try {
      const payload = await requestLab<CohortDiagnoseResponse>("lab/diagnose/cohort", controller);
      if (!payload?.markdown || typeof payload.markdown !== "string") {
        throw new Error("Ungültige Diagnoseantwort");
      }
      await copyText(payload.markdown);
      if (mountedRef.current) setDiagnoseNote("Kopiert");
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      const message = error instanceof Error ? error.message : "Diagnose nicht verfügbar";
      setDiagnoseNote(`Diagnose nicht kopiert: ${message}`);
    } finally {
      if (mountedRef.current) setDiagnosePending(false);
    }
  }, [diagnosePending]);
  const startCausalDiagnosis = useCallback(async () => {
    if (causalPending || causalDiagnosis?.status === "running") return;
    setCausalPending(true);
    try {
      const payload = await api.post<CausalDiagnoseResponse>("lab/diagnose/causes", {});
      if (!payload || typeof payload !== "object") throw new Error("Ungültige Ursachen-Antwort");
      if (mountedRef.current) setCausalDiagnosis(payload);
    } catch (error: unknown) {
      if (!mountedRef.current) return;
      const message = error instanceof Error ? error.message : "Ursachenlauf nicht verfügbar";
      setCausalDiagnosis({
        status: "failed",
        read_only: true,
        writes_runtime: false,
        error_code: "causal_diagnosis_failed",
        detail: message,
        inputs: { available: true, missing_inputs: [] },
      });
    } finally {
      if (mountedRef.current) setCausalPending(false);
    }
  }, [causalDiagnosis?.status, causalPending]);
  useEffect(() => {
    if (causalDiagnosis?.status !== "running") return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const payload = await requestLab<CausalDiagnoseResponse>("lab/diagnose/causes", new AbortController());
        if (stopped) return;
        setCausalDiagnosis(payload);
        if (payload.status === "running") timer = setTimeout(() => void poll(), 5_000);
      } catch (error: unknown) {
        if (stopped) return;
        const message = error instanceof Error ? error.message : "Ursachenlauf nicht erreichbar";
        setCausalDiagnosis((current) => current ? { ...current, detail: message } : current);
        timer = setTimeout(() => void poll(), 5_000);
      }
    };
    timer = setTimeout(() => void poll(), 2_000);
    return () => {
      stopped = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [causalDiagnosis?.started_at, causalDiagnosis?.status]);
  const replayInterruptedText = `${
    replayWorkerHost ? `Der Rechner ${replayWorkerHost}` : "Der Rechner"
  } ist nicht mehr erreichbar${
    replayCursor ? ` — gesicherter Stand bei ${replayCursorLabel}` : ""
  } — mit „Fortsetzen“ geht es weiter, sobald ein Worker bereitsteht.`;

  useEffect(() => {
    // Sobald der Server nicht mehr „running“ meldet, ist der lokale Wunsch
    // erledigt: Der Zustand (pausing/paused/…) kommt dann von dort.
    if (replayState !== "running") setPauseRequested(false);
  }, [replayState]);

  return (
    <>
    <M3Card
      id="lab-status"
      className="lab-anchor"
      eyebrow="Diagnose"
      title="Freigabe-Stufe, Stichprobe & Aktionen"
      subtitle={`Aktive Kohorte: ${cohort} · kohortenrein ab Modell-/Vertragswechsel`}
    >
      {activeJobEntry && (
        <div className="lab-job-progress" aria-live="polite">
          <div className="lab-job-progress-head">
            <span className="lab-job-progress-title">
              <Loader2 size={14} className="spin-icon" aria-hidden="true" />
              <span>
                {JOB_DISPLAY_NAMES[activeJobEntry.key] ?? activeJobEntry.key}:{" "}
                {activeJobStep(activeJobEntry.job)}
              </span>
            </span>
            <span className="numeric">{percentLabel(displayPct, 0)}</span>
          </div>
          <div
            className="m3-progress-track"
            role="progressbar"
            aria-label={`${JOB_DISPLAY_NAMES[activeJobEntry.key] ?? activeJobEntry.key} Fortschritt`}
            aria-valuenow={Math.round(displayPct)}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <span
              className="m3-progress-bar m3-progress-wait"
              style={{ width: `${Math.round(displayPct)}%` }}
            />
          </div>
        </div>
      )}
      <div style={{ minHeight: "56px" }}>
        {(jobsStale || stale || unavailable || jobsError) && (
          <p className="muted-line" role="status" style={{ margin: 0, fontSize: "12px" }}>
            {(jobsStale || stale) && "Status-Aktualisierung verzögert – zeige letzten Stand"}
            {(unavailable || jobsError) && " Einige Daten sind nicht verfügbar – erneuter Versuch folgt."}
          </p>
        )}
      </div>
      <dl className="kv-list">
        <div>
          <dt title="Woher die gemeldete Ereignis-Wahrscheinlichkeit kommt (roh, entkoppelt oder kalibriert). Unabhängig davon zeigt die Freigabe-Stufe bei der Stichprobe, wie weit die Kalibrierung ist.">
            <Percent size={13} aria-hidden="true" /> Ereignis-Wahrscheinlichkeit
          </dt>
          <dd>
            <M3Chip
              tone={
                decisionProbabilityMode === "platt_logistic"
                  ? "go"
                  : decisionProbabilityMode === "decoupled"
                    ? "neutral"
                    : "wait"
              }
            >
              {decisionModeLabel(decisionProbabilityMode)}
            </M3Chip>
            {decisionProbabilityMode !== "raw" ? (
              <p className="muted-line" style={{ marginTop: 4, fontSize: "11px" }}>
                Entscheidung entkoppelt
                {decisionProbabilityMode === "platt_logistic"
                  ? " und Platt-kalibriert"
                  : ""}
                : Die Preisbänder (q025–q975) laufen weiter mit voller
                Unsicherheit (level_offsets + block_residuals) — nur die
                Ereignis-Wahrscheinlichkeit wird ohne diese Streuung berechnet.
              </p>
            ) : (
              <p className="muted-line" style={{ marginTop: 4, fontSize: "11px" }}>
                Das Modell trifft die Empfehlung zunächst ohne gelernte
                Kalibrierung; sobald genügend Fälle gesammelt sind, kommt die
                Ereignis-Wahrscheinlichkeit dazu. Preisbänder bleiben unverändert.
              </p>
            )}
          </dd>
        </div>
        <div>
          <dt title="Zähler der aktiven Kohorte: gezählt werden nur bewertbare Empfehlungen.">
            <Timer size={13} aria-hidden="true" /> Stichprobe der Freigabe
          </dt>
          <dd>
            {countdown.text}
            <M3Chip
              tone={gateStage === "calibrated" ? "go" : gateStage === "calibrated_early" ? "wait" : "neutral"}
            >
              Freigabe-Stufe: {gateStageShortLabel(gateStage)}
            </M3Chip>
            <p className="muted-line" style={{ marginTop: 4, fontSize: "11px" }}>
              {stageText}
            </p>
            {(replayN ?? 0) > 0 && (
              <p className="muted-line" style={{ marginTop: 4, fontSize: "11px" }}>
                davon {countLabel(replayN ?? 0)} aus dem Replay
                {liveN != null ? `, ${countLabel(liveN)} live` : ""} — gezählt wird gemeinsam,
                getrennt ausgewiesen.
              </p>
            )}
            {countdown.explanation && (
              <p className="muted-line" style={{ marginTop: 4, fontSize: "11px" }}>
                {countdown.explanation}
              </p>
            )}
            <div className="lab-replay-actions" role="group" aria-label="Kohorten-Diagnose">
              <button
                type="button"
                className="secondary-action"
                disabled={diagnosePending}
                onClick={() => void copyDiagnose()}
              >
                {diagnosePending ? "Diagnose wird geladen …" : "Diagnose kopieren"}
              </button>
              {diagnoseNote && (
                <span className="muted-line" role="status" style={{ fontSize: "12px" }}>
                  {diagnoseNote}
                </span>
              )}
            </div>
            <div className="lab-replay-actions" role="group" aria-label="Read-only Ursachenlauf">
              <button
                type="button"
                className="secondary-action"
                disabled={causalPending || causalDiagnosis?.status === "running"}
                onClick={() => void startCausalDiagnosis()}
              >
                {causalPending || causalDiagnosis?.status === "running"
                  ? "Ursache wird geprüft …"
                  : "Ursache prüfen"}
              </button>
              <span className="muted-line" style={{ fontSize: "12px" }}>
                Liest nur gespeicherte Replay-Evidenz und Historie. Kein Replay, kein Gate- oder Store-Update.
              </span>
              {causalDiagnosis?.status === "running" && (
                <span className="muted-line" role="status" style={{ fontSize: "12px" }}>
                  {causalProgressLine(causalDiagnosis.progress)}
                </span>
              )}
              {causalDiagnosis?.status === "unavailable" && (
                <span className="muted-line" role="status" style={{ fontSize: "12px" }}>
                  Nicht startbar: {causalDiagnosis.inputs.missing_inputs.join(", ") || "Eingaben fehlen"}.
                </span>
              )}
              {causalDiagnosis?.status === "failed" && (
                <span className="muted-line" role="status" style={{ fontSize: "12px" }}>
                  Ursachenlauf ohne Ergebnis: {causalDiagnosis.detail ?? "erneut versuchen"}
                </span>
              )}
              {causalDiagnosis?.status === "complete" && (
                <span className="muted-line" role="status" style={{ fontSize: "12px" }}>
                  {causalResultLine(causalDiagnosis.result)}
                </span>
              )}
            </div>
            {/* Der Knopf bleibt im DOM, auch wenn er nicht wirken kann: Er
                erscheint mit der Karte (kein Layout-Sprung nach dem ersten
                Abruf — CLS-Budget 0,1 auf ?tab=labor) und ist ohne
                Job-Betrieb deaktiviert. Der Grund steht in der Statuszeile,
                ein aktiver Knopf, der nur 404 liefert, wäre eine leere
                Zusage. */}
            <div
              className="lab-replay-actions"
              role="group"
              aria-label="Historie nachrechnen"
            >
              {/* Start nur, wenn nichts läuft und nichts pausiert ist: Ein
                  pausierter Lauf wird fortgesetzt, nicht neu angefangen —
                  sonst begänne die Rechnung wieder bei Tag 1. */}
              {!replayRunning && !replayPaused && !replayInterrupted && (
                <>
                  {connectedWorkers.length > 0 && (
                    <label className="lab-worker-target">
                      Rechner{" "}
                      <select
                        aria-label="Rechner für Historie nachrechnen"
                        value={resolvedTargetWorkerId}
                        onChange={(event) => setTargetWorkerId(event.target.value)}
                      >
                        {targetOptions.map((option) => (
                          <option key={option.value || "local"} value={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  {REPLAY_OPTIONS.map((option) => (
                    <button
                      key={option.fromDate}
                      type="button"
                      className="secondary-action"
                      disabled={
                        jobsEnabled !== true ||
                        replayPending !== null ||
                        replayControlPending !== null
                      }
                      onClick={() =>
                        void startReplay(
                          option.fromDate,
                          resolvedTargetWorkerId || undefined,
                          resolvedTargetLabel,
                        )
                      }
                    >
                      {replayPending === option.fromDate ? "Startet …" : option.label}
                    </button>
                  ))}
                </>
              )}
              {replayRunning && (
                <button
                  type="button"
                  className="secondary-action"
                  disabled={
                    jobsEnabled !== true ||
                    replayControlPending !== null ||
                    replayPausing
                  }
                  onClick={() => void controlReplay("pause")}
                >
                  {replayPausing
                    ? "Pausiert nach aktuellem Schritt…"
                    : replayControlPending === "pause"
                      ? "Pause wird angefordert …"
                      : "Pause"}
                </button>
              )}
              {(replayPaused || replayInterrupted) && (
                <button
                  type="button"
                  className="secondary-action lab-replay-primary"
                  disabled={jobsEnabled !== true || replayControlPending !== null}
                  onClick={() => void controlReplay("resume")}
                >
                  {replayControlPending === "resume" ? "Setzt fort …" : "Fortsetzen"}
                </button>
              )}
            </div>
            <div className="lab-worker-line" role="status">
              {connectedWorkers.length === 0 && (
                <p className="muted-line" style={{ margin: "4px 0 0" }}>
                  Kein Rechen-PC verbunden — „Historie nachrechnen“ läuft lokal
                  auf dem NAS.
                </p>
              )}
              {connectedWorkers.map((worker) => (
                <p key={worker.worker_id} style={{ margin: "4px 0 0" }}>
                  <M3Chip tone="go">{workerStatusLine(worker)}</M3Chip>
                  {String(worker.status ?? "").toLowerCase() === "busy" && (
                    <span className="muted-line"> · rechnet gerade</span>
                  )}
                </p>
              ))}
            </div>
            {replayPaused && (
              <p
                className="muted-line"
                role="status"
                style={{ marginTop: 4, fontSize: "11px" }}
              >
                {replayPausedText}
                {" — der Stand bleibt nach dem Neuladen erhalten."}
              </p>
            )}
            {replayInterrupted && (
              <p
                className="muted-line"
                role="status"
                style={{ marginTop: 4, fontSize: "11px" }}
              >
                {replayInterruptedText}
              </p>
            )}
            {replayRunning && replayWorkerHost && (
              <p
                className="muted-line"
                role="status"
                style={{ marginTop: 4, fontSize: "11px" }}
              >
                Rechnet auf {replayWorkerHost}
                {replayWorkerGone
                  ? " — dieser Rechner ist gerade nicht verbunden; bleibt der Fortschritt aus, schließt der NAS den Lauf als unterbrochen (dann „Fortsetzen“)."
                  : "."}
              </p>
            )}
            {replayNote && (
              <p className="muted-line" role="status" style={{ marginTop: 4, fontSize: "11px" }}>
                {replayNote}
              </p>
            )}
            {jobsEnabled === false && (
              <span className="muted-line"> · Hintergrundjobs sind in diesem Dienst aus (--jobs)</span>
            )}
            {jobsLoaded && jobsError !== null && (
              <span className="muted-line"> · Job-Status nicht verfügbar — kein Replay-Start</span>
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
                {calibrationMode === "raw" ? "Rohmodell — Kalibrierung folgt" : calibrationMode}
              </M3Chip>
            )}
          </dd>
        </div>
        <div>
          <dt title="Zwischen 40 und 60 % gibt es keine Empfehlung. Ob die Prozentzahl stimmt, wird trotzdem geprüft. Zählt nicht zum Gate.">
            <CircleHelp size={13} aria-hidden="true" /> Grauzone im Schatten
          </dt>
          <dd>{shadowText ?? (stats ? "Noch nicht gemessen" : "Grauzone wird geladen …")}</dd>
        </div>
        <div>
          <dt title="Nicht bewertbar: zählt nicht zur Stichprobe, erklärt aber die Lücke zwischen Tagen und Zähler.">
            <Clock3 size={13} aria-hidden="true" /> Void-Gründe
          </dt>
          <dd>
            {voidRows.length > 0 ? (
              <ul className="lab-void-list" data-rows={voidRows.length}>
                {voidRows.map((row) => (
                  <li key={row.reason}>
                    <code>{row.reason}</code>{" "}
                    <b className="numeric">{countLabel(row.count)}</b> — {row.text}
                    {row.reason === "no_advice" && noAdviceCauses && (
                      <>
                        {" "}
                        <span className="lab-void-causes">({noAdviceCauses})</span>
                      </>
                    )}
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
          ` Ohne Kalibrierung werden die Intervalle noch nicht geweitet — PICP ${percentLabel(picp, 1)} ist daher der erwartete Zwischenstand.`}
        {jobsError && ` Jobs nicht lesbar (${jobsError}).`}
      </p>
    </M3Card>

    {/* Sekundärer Technik-Bereich: eingeklappt im Standard, öffnet sich bei
        Deep-Link (#lab-technical) oder aktivem/pausiertem Nachrechnen. Hier
        leben Laufprotokoll und Modellvertrag — Technik-Shortcuts gehören
        bewusst hierher und nicht in den sichtbaren Bereich. */}
    <details
      id="lab-technical"
      className="lab-anchor lab-technical-details"
      open={technicalOpen}
      onToggle={(event) => setTechnicalOpen((event.currentTarget as HTMLDetailsElement).open)}
    >
      <summary>Technische Details: Laufzeiten, Nachrechnen-Protokoll &amp; Modellvertrag</summary>
      {/* Job-Zeiten und Rechner-Einrichtung: Betriebsdetails, keine Diagnose
          für den Alltag — deshalb hinter dem einen Technik-Bereich. */}
      <M3Card eyebrow="Betrieb" title="Laufzeiten &amp; Rechner">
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
        </dl>
        <div className="lab-worker-line" role="status">
              <p className="muted-line" style={{ margin: "4px 0 0", fontSize: "11px" }}>
                Rechner einrichten:{" "}
                <a
                  href={windowsWorkerHref}
                  onClick={(event) => {
                    event.preventDefault();
                    void openWorkerDownload("windows", workerDownloads);
                  }}
                >
                  Worker für Windows (.exe)
                </a>
                {" · "}
                <a
                  href={linuxWorkerHref}
                  onClick={(event) => {
                    event.preventDefault();
                    void openWorkerDownload("linux", workerDownloads);
                  }}
                >
                  Worker für Linux
                </a>
                {" · "}
                <a
                  href="/api/lab/worker/config"
                  download
                  onClick={(event) => {
                    event.preventDefault();
                    void openWorkerDownload("config", workerDownloads);
                  }}
                >
                  Einrichtungsdatei (NAS-URL + Token)
                </a>{" "}
                — Programm starten, fertig; kein Repo und kein Python nötig.
                Linux: nach dem Laden einmalig im Terminal{" "}
                <code>chmod +x tankapp-worker</code> ausführen.
                {jobsEnabled === false && " Die Einrichtungsdatei gibt es erst mit Hintergrundjobs."}
              </p>
              <p className="muted-line" style={{ margin: "4px 0 0", fontSize: "11px" }}>
                {rotateConfirm ? (
                  <>
                    Fleet-Token wirklich erneuern? Bereits eingerichtete Worker
                    behalten ihren eigenen Zugang; neu einzurichtende Rechner
                    brauchen danach die frische Einrichtungsdatei.{" "}
                    <button
                      type="button"
                      className="secondary-action"
                      disabled={tokenPending}
                      onClick={() => void rotateWorkerToken()}
                    >
                      {tokenPending ? "Erneuere …" : "Ja, erneuern"}
                    </button>{" "}
                    <button
                      type="button"
                      className="secondary-action"
                      disabled={tokenPending}
                      onClick={() => setRotateConfirm(false)}
                    >
                      Abbrechen
                    </button>
                  </>
                ) : (
                  <button
                    type="button"
                    className="secondary-action"
                    disabled={jobsEnabled !== true || tokenPending}
                    onClick={() => setRotateConfirm(true)}
                  >
                    Worker-Token erneuern
                  </button>
                )}{" "}
                {tokenNote && <span role="status">{tokenNote}</span>}
              </p>
        </div>
      </M3Card>
    <M3Card eyebrow="Laufprotokoll" title="Replay-Protokoll">
      {replayPaused && activeJobEntry?.key !== "replay" && (
        <div className="job-row" aria-live="polite">
          <div className="job-row-head">
            <div>
              <strong>Replay pausiert</strong>
              <small className="muted-line">{replayPausedText}</small>
            </div>
            <M3Chip tone="wait">Pausiert</M3Chip>
          </div>
          <div className="job-progress-wrap">
            <div className="m3-progress-track" role="progressbar" aria-label="Replay-Protokoll Fortschritt" aria-valuenow={Math.round(rawJobPct(replayJob))} aria-valuemin={0} aria-valuemax={100}>
              <span className="m3-progress-bar m3-progress-wait" style={{ width: `${Math.round(rawJobPct(replayJob))}%` }} />
            </div>
          </div>
          {activeReplayLogs.length > 0 && <pre className="job-log-view">{activeReplayLogs.slice(-20).join("\n")}</pre>}
        </div>
      )}
      {activeJobEntry?.key === "replay" && (
        <div className="job-row" aria-live="polite">
          <div className="job-row-head">
            <div>
              <strong>Replay läuft</strong>
              <small className="muted-line">
                {replayJob?.from_date ? `ab ${dateLabel(`${replayJob.from_date}T12:00:00Z`)}` : activeJobStep(replayJob)}
              </small>
            </div>
            <M3Chip tone="wait">
              {replayPausing ? "Pausiert nach aktuellem Schritt…" : `Läuft · ${percentLabel(activeRealPct, 0)}`}
            </M3Chip>
          </div>
          <div className="job-progress-wrap">
            <div className="lab-job-progress-head"><span>{activeJobStep(replayJob)}</span><span className="numeric">{percentLabel(activeRealPct, 0)}</span></div>
            <div className="m3-progress-track" role="progressbar" aria-label="Replay-Protokoll Fortschritt" aria-valuenow={Math.round(activeRealPct)} aria-valuemin={0} aria-valuemax={100}>
              <span className="m3-progress-bar m3-progress-wait" style={{ width: `${Math.round(activeRealPct)}%` }} />
            </div>
          </div>
          {activeReplayLogs.length > 0 && <pre className="job-log-view">{activeReplayLogs.slice(-20).join("\\n")}</pre>}
        </div>
      )}
      {replayRuns.length > 0 ? (
        <div className="job-list">
          {replayRuns.map((run, index) => {
            const status = replayStatus(run);
            const total = num(run.days_total) ?? num(run.days) ?? 0;
            const ok = num(run.days_ok) ?? num(run.folds_ok) ?? 0;
            const errors = num(run.days_error) ?? num(run.folds_failed) ?? 0;
            const written = num(run.evidence_written) ?? num(obj(run.evidence).written) ?? num(run.written) ?? 0;
            const skipped = num(run.evidence_skipped) ?? num(obj(run.evidence).skipped) ?? num(run.skipped) ?? 0;
            const logs = Array.isArray(run.logs) ? run.logs : [];
            const declines = reasonSummary(run.decline_reasons);
            const skips = Object.entries(obj(run.skip_reasons))
              .filter((entry): entry is [string, number] => typeof entry[1] === "number")
              .map(([reason, count]) => `${REPLAY_SKIP_TEXT[reason] ?? reason}: ${count}`)
              .join(" · ");
            const byHour = decisionsByHourText(run.decisions_by_hour);
            const hourly = calibrationByHourText(run.calibration_by_hour);
            const shadow = grayZoneShadowText(obj(run.gray_zone_shadow));
            const daysSkipped = num(run.days_skipped);
            const skippedDays = Array.isArray(run.skipped_days) ? run.skipped_days.map(obj) : [];
            const modes = reasonSummary(run.evidence_by_mode);
            const errorRows = Array.isArray(run.errors) ? run.errors : [];
            const degraded = Array.isArray(run.degraded) ? run.degraded : [];
            const calibratedErrors = Array.isArray(run.calibrated_errors) ? run.calibrated_errors : [];
            const decisionErrors = Array.isArray(run.decision_errors) ? run.decision_errors : [];
            const started = text(run.started_at);
            const runKey = text(run.run_id) ?? `${started ?? "replay"}-${index}`;
            return (
              <article className="job-row" key={runKey}>
                <div className="job-row-head">
                  <div>
                    <strong>{run.from_date ? `ab ${dateLabel(`${run.from_date}T12:00:00Z`)}` : "Replay-Lauf"}{run.to_date ? ` bis ${dateLabel(`${run.to_date}T12:00:00Z`)}` : ""}</strong>
                    <small className="muted-line">
                      {started ? `${dateLabel(started)} · ${clockLabel(started)}` : "Zeitpunkt unbekannt"}
                      {` · ${replayDuration(run.duration_s)}`}
                      {run.fuel ? ` · ${String(run.fuel).toUpperCase()}` : ""}
                    </small>
                  </div>
                  <M3Chip tone={status.tone}>{status.label}</M3Chip>
                </div>
                <div className="replay-run-chips">
                  <M3Chip>Simuliert: {countLabel(ok)} / {countLabel(total)} Tage</M3Chip>
                  <M3Chip tone="go">Neue Evidenz: +{countLabel(written)}</M3Chip>
                  <M3Chip tone="wait">Übersprungen: {countLabel(daysSkipped ?? skipped)}</M3Chip>
                  <M3Chip tone="wait">Ohne Empfehlung: {countLabel(Object.values(obj(run.decline_reasons)).reduce<number>((sum, value) => sum + (typeof value === "number" ? value : 0), 0))}</M3Chip>
                  {errors > 0 && <M3Chip tone="risk">Fold-Fehler: {countLabel(errors)}</M3Chip>}
                </div>
                <details className="glossary-details">
                  <summary>Details und Laufmeldungen</summary>
                  <dl className="kv-list replay-run-detail">
                    {byHour && <div><dt>Entscheidungen je Uhrzeit</dt><dd>{byHour}</dd></div>}
                    {hourly && <div><dt>Vorhergesagt → eingetroffen</dt><dd>{hourly}</dd></div>}
                    {shadow && <div><dt>Grauzone im Schatten</dt><dd>{shadow}</dd></div>}
                    {declines && <div><dt>Ablehnungsgründe</dt><dd><code>{declines}</code></dd></div>}
                    {skips && <div><dt>Ohne abgerechnete Empfehlung</dt><dd><code>{skips}</code></dd></div>}
                    {skippedDays.length > 0 && <div><dt>Zuletzt übersprungen</dt><dd><code>{skippedDays.map((row) => `${String(row.day ?? "Tag")}: ${String(row.detail ?? row.reason ?? "ohne Angabe")}`).join(" · ")}</code></dd></div>}
                    {modes && <div><dt>Evidenz je Kohorte</dt><dd><code>{modes}</code></dd></div>}
                    {num(run.days_archive) ? <div><dt>Aus dem Preisarchiv</dt><dd>{countLabel(num(run.days_archive) ?? 0)} Tage</dd></div> : null}
                    {degraded.length > 0 && <div><dt>Unvollständig</dt><dd>{degraded.join(" · ")}</dd></div>}
                    {calibratedErrors.length > 0 && <div><dt>Fehler im kalibrierten Durchgang</dt><dd><code>{calibratedErrors.map((error) => replayErrorLine(obj(error))).join(" · ")}</code></dd></div>}
                    {decisionErrors.length > 0 && <div><dt>Gescheiterte Entscheidungen</dt><dd><code>{decisionErrors.map((error) => replayErrorLine(obj(error))).join(" · ")}</code></dd></div>}
                    {errorRows.length > 0 && <div><dt>Fold-Fehler</dt><dd><code>{errorRows.map((error) => replayErrorLine(obj(error))).join(" · ")}</code></dd></div>}
                  </dl>
                  {logs.length > 0 ? <pre className="job-log-view">{logs.join("\n")}</pre> : <p className="muted-line">Keine zusätzlichen Logzeilen vorhanden.</p>}
                </details>
              </article>
            );
          })}
        </div>
      ) : activeJobEntry?.key !== "replay" ? (
        <p className="muted-line">Noch keine Replay-Läufe protokolliert.</p>
      ) : null}
      </M3Card>
      {children}
    </details>
    </>
  );
}
