import { useCallback, useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { api, withQuery } from "../../api/client";
import { listOutbox, removeOutboxEntry, syncOutbox, type OutboxEntry } from "../../api/outbox";
import type {
  HealthResponse,
  JobRunResponse,
  JobsResponse,
  JobStatus,
  Station,
  StationsResponse,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, M3Chip, SegmentedButton, StatTile } from "../../components/ui/index";
import { ageLabel, clockLabel, countLabel, dateLabel, percentLabel } from "../../utils/format";
import "../feature-pages.css";

type SystemTab = "status" | "export" | "api";

const SYSTEM_TABS: Array<{ value: SystemTab; label: string }> = [
  { value: "status", label: "Status & Jobs" },
  { value: "export", label: "Rohdaten & Exporte" },
  { value: "api", label: "API-Explorer" },
];

const endpoints = [
  "health",
  "jobs",
  "overview",
  "decide",
  "stations",
  "stats/summary",
  "selection",
  "collector/status",
  "profiles",
  "fills",
  "fills/summary",
  "advice/diary",
  "heatmap",
];

const JOB_LABELS: Record<string, string> = {
  models: "Modelle & Prognosen",
  archive: "Archiv-Abgleich",
  selection: "Stations-Selektion",
  settlement: "Empfehlungs-Abrechnung",
  collector_poll: "Collector-Abruf",
};

function jobTone(state: string | undefined): "go" | "wait" | "risk" | "neutral" {
  if (!state) return "neutral";
  const s = state.toLowerCase();
  if (["ok", "idle", "success", "succeeded", "ready"].includes(s)) return "go";
  if (["running", "queued", "pending", "interrupted"].includes(s)) return "wait";
  if (["error", "failed", "aborted", "stale", "partial"].includes(s)) return "risk";
  return "neutral";
}

function formatBackupStatus(health: HealthResponse | null): string | null {
  if (health?.backup_status) return health.backup_status;
  const b = health?.backup;
  if (!b) return null;
  if (b.configured === false) return "Nicht konfiguriert";
  if (b.stale) return "Veraltet";
  if (b.verified) return "Verifiziert";
  if (b.count != null && b.count > 0) return `${countLabel(b.count)} Backups`;
  return b.reason ?? "Bereit";
}

export function SystemPage({
  health,
  stations = [],
}: {
  health: HealthResponse | null;
  stations?: Station[];
}) {
  const { city, fuel } = useAppContext();
  const [tab, setTab] = useState<SystemTab>("status");
  const [outbox, setOutbox] = useState<OutboxEntry[]>([]);
  const [jobsState, setJobsState] = useState<JobsResponse | null>(null);
  const [triggeringJob, setTriggeringJob] = useState<string | null>(null);
  const [openLogJob, setOpenLogJob] = useState<string | null>(null);
  const [endpoint, setEndpoint] = useState("health");
  const [result, setResult] = useState("");
  const [message, setMessage] = useState("");
  const khpv = health?.khpv ?? null;

  const reload = () =>
    void listOutbox().then(setOutbox).catch((error) => setMessage(String(error)));
  useEffect(reload, []);

  const loadJobs = useCallback(async (signal?: AbortSignal) => {
    try {
      const res = await api.get<JobsResponse>("jobs?lines=100", signal);
      if (!signal?.aborted && res && typeof res.jobs === "object" && res.jobs !== null) {
        setJobsState(res);
      }
    } catch {
      // Fallback auf health.jobs, falls älterer Server oder Mock ohne /api/v1/jobs
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadJobs(controller.signal);
    return () => controller.abort();
  }, [loadJobs]);

  const effectiveJobs: Record<string, JobStatus | null> =
    jobsState?.jobs && Object.keys(jobsState.jobs).length > 0
      ? jobsState.jobs
      : (health?.jobs ?? {});

  const anyJobRunning = Object.values(effectiveJobs).some((j) =>
    ["running", "queued", "pending"].includes(String(j?.state ?? "").toLowerCase()),
  );

  useEffect(() => {
    if (!anyJobRunning || tab !== "status") return;
    const timer = window.setInterval(() => {
      void loadJobs();
    }, 2500);
    return () => window.clearInterval(timer);
  }, [anyJobRunning, tab, loadJobs]);

  const triggerJob = async (jobName: string) => {
    setTriggeringJob(jobName);
    try {
      const res = await api.post<JobRunResponse>("jobs/run", { job: jobName });
      setMessage(
        res?.status === "queued"
          ? `Job „${JOB_LABELS[jobName] ?? jobName}“ wurde eingereiht.`
          : `Job-Status: ${res?.status ?? "ok"}`,
      );
      setOpenLogJob(jobName);
      await loadJobs();
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      setMessage(msg.includes("409") || msg.includes("running")
        ? `Job „${JOB_LABELS[jobName] ?? jobName}“ läuft bereits.`
        : `Job-Start fehlgeschlagen: ${msg}`);
    } finally {
      setTriggeringJob(null);
    }
  };

  const run = async () => {
    try {
      let effectiveCity =
        city || stations[0]?.city || health?.city_options?.[0]?.value || "";
      if (endpoint === "heatmap" && !effectiveCity) {
        const res = await api.get<StationsResponse>(withQuery("stations", { fuel }));
        effectiveCity = res.cities?.[0] ?? res.stations?.[0]?.city ?? "";
      }
      const path =
        endpoint === "heatmap"
          ? withQuery("heatmap", { city: effectiveCity, fuel, kind: "level", weeks: 6 })
          : ["overview", "decide", "stations", "stats/summary", "selection"].includes(endpoint)
            ? withQuery(endpoint, { fuel, city })
            : endpoint;
      const data = await api.get<unknown>(path);
      setResult(JSON.stringify(data, null, 2));
    } catch (error) {
      setResult(error instanceof Error ? error.message : String(error));
    }
  };

  const downloadFills = async () => {
    try {
      const csv = await api.get<string>("fills.csv");
      const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "fills.csv";
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1_000);
      setMessage("Belegliste als CSV heruntergeladen.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "CSV-Export fehlgeschlagen");
    }
  };

  const collectorAvailable = Boolean(health?.collector?.available);
  const lastPollAt = health?.collector?.last_poll_at ?? health?.prices?.fetched_at ?? null;
  const stationCount =
    health?.station_count ?? (stations.length > 0 ? stations.length : null);
  const modelCount =
    typeof health?.models?.count === "number" ? health.models.count : null;
  const backupStatus = formatBackupStatus(health);
  const dataStamp =
    health?.prices?.fetched_at ?? health?.collector?.last_poll_at ?? health?.generated_at ?? null;
  const alarms = health?.alarms ?? [];

  return (
    <div className="feature-stack">
      <SegmentedButton
        mode="tabs"
        options={SYSTEM_TABS}
        value={tab}
        onChange={setTab}
        ariaLabel="System"
      />
      {message && <p role="status" className="status-banner">{message}</p>}

      {tab === "status" && (
        <>
          <div className="lab-kpi-row">
            <StatTile
              label="Collector"
              value={collectorAvailable ? "Erreichbar" : "Nicht aktiv"}
              delta={lastPollAt ? ageLabel(lastPollAt) : undefined}
              deltaTone={collectorAvailable ? "go" : "risk"}
            />
            <StatTile
              label="Stationen"
              value={countLabel(stationCount)}
              detail={health?.version ? `Version ${health.version}` : undefined}
            />
            <StatTile
              label="Modelle"
              value={modelCount != null ? countLabel(modelCount) : "—"}
              detail={health?.models?.published_at ? ageLabel(health.models.published_at) : undefined}
            />
            <StatTile
              label="Backup"
              value={backupStatus ?? "—"}
              detail={health?.backup?.newest_at ? ageLabel(health.backup.newest_at) : undefined}
            />
          </div>

          <div className="feature-grid">
            <M3Card eyebrow="Laufzeit" title="Backend & Collector">
              <dl className="kv-list">
                {Object.entries({
                  Version: health?.version,
                  Commit: health?.commit,
                  Datenstand: dataStamp ? `${dateLabel(dataStamp)} · ${clockLabel(dataStamp)}` : null,
                  Collector: collectorAvailable ? "Erreichbar" : "—",
                  "Letzter Poll": lastPollAt ? `${ageLabel(lastPollAt)} (${clockLabel(lastPollAt)})` : null,
                  Stationen: stationCount != null ? countLabel(stationCount) : null,
                  Backup: backupStatus,
                }).map(([key, value]) => (
                  <div key={key}>
                    <dt>{key}</dt>
                    <dd className="numeric">{value == null ? "—" : String(value)}</dd>
                  </div>
                ))}
              </dl>

              <h3>Jobs</h3>
              {Object.entries(effectiveJobs).length > 0 ? (
                <div className="job-list">
                  {Object.entries(effectiveJobs).map(([name, job]) => {
                    const stateStr = String(job?.last_status ?? job?.state ?? "—");
                    const isRunning = ["running", "queued", "pending"].includes(
                      stateStr.toLowerCase(),
                    );
                    const pct =
                      typeof job?.progress_pct === "number"
                        ? job.progress_pct
                        : typeof job?.progress?.pct === "number"
                          ? job.progress.pct
                          : null;
                    const stepText =
                      job?.current_step ??
                      (job?.progress?.phase_label
                        ? `${job.progress.phase_label}${
                            job.progress.total ? ` (${job.progress.step ?? 0}/${job.progress.total})` : ""
                          }`
                        : null);
                    const errText = job?.last_error ?? job?.error_detail ?? job?.error_code;
                    const canStart =
                      Boolean(jobsState?.jobs_enabled ?? true) &&
                      Boolean(jobsState?.gui_job_start ?? true) &&
                      ["models", "archive", "selection", "settlement"].includes(name);
                    const logs = Array.isArray(job?.logs) ? job.logs : [];
                    const logsOpen = openLogJob === name;

                    return (
                      <div className="job-row" key={name}>
                        <div className="job-row-head">
                          <div>
                            <strong>{JOB_LABELS[name] ?? name}</strong>
                            <small className="muted-line">
                              {name}
                              {job?.last_success_at
                                ? ` · letzter Erfolg ${ageLabel(job.last_success_at)}`
                                : ""}
                            </small>
                          </div>
                          <div className="job-row-actions">
                            <M3Chip tone={jobTone(stateStr)}>{stateStr}</M3Chip>
                            {canStart && (
                              <button
                                type="button"
                                className="secondary-action job-run-btn"
                                disabled={isRunning || triggeringJob === name}
                                onClick={() => void triggerJob(name)}
                              >
                                {isRunning ? "Läuft …" : "Starten"}
                              </button>
                            )}
                            {logs.length > 0 && (
                              <button
                                type="button"
                                className="secondary-action job-log-btn"
                                onClick={() => setOpenLogJob(logsOpen ? null : name)}
                              >
                                {logsOpen ? "Logs ausblenden" : `Logs (${logs.length})`}
                              </button>
                            )}
                          </div>
                        </div>

                        {(isRunning || (pct != null && pct > 0 && pct < 100)) && (
                          <div className="job-progress-wrap">
                            <div className="lab-job-progress-head">
                              <span className="loading-inline">
                                {isRunning && <Loader2 size={12} className="spin-icon" aria-hidden="true" />}
                                <span>{stepText || "Wird ausgeführt …"}</span>
                              </span>
                              {pct != null && (
                                <span className="numeric muted-line">{percentLabel(pct, 0)}</span>
                              )}
                            </div>
                            <div
                              className="m3-progress-track"
                              role="progressbar"
                              aria-label={`${name} Fortschritt`}
                              aria-valuenow={Math.round(pct ?? 0)}
                              aria-valuemin={0}
                              aria-valuemax={100}
                            >
                              <span
                                className="m3-progress-bar m3-progress-wait"
                                style={{ width: `${Math.round(pct ?? 0)}%` }}
                              />
                            </div>
                          </div>
                        )}

                        {errText && (
                          <p className="feature-error job-error-line">{errText}</p>
                        )}

                        {logsOpen && logs.length > 0 && (
                          <pre className="job-log-view">{logs.join("\n")}</pre>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : (
                <p className="muted-line">Keine Job-Daten.</p>
              )}

              {alarms.length > 0 && (
                <>
                  <h3>Hinweise</h3>
                  <ul className="alarm-list">
                    {alarms.map((alarm, idx) => (
                      <li key={`${alarm.code}-${idx}`}>
                        <M3Chip tone={alarm.severity === "error" ? "risk" : "wait"}>
                          {alarm.code}
                        </M3Chip>
                        <span>{alarm.message}</span>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </M3Card>

            <M3Card eyebrow="KHPV" title="Höchstpreis (Kraftstoffpreis)">
              {!khpv ? (
                <p className="muted-line">Keine KHPV-Statusdaten.</p>
              ) : (
                <>
                  <dl className="kv-list">
                    {[
                      ["Modus", String(khpv.mode ?? "—")],
                      ["Aktiv", khpv.active ? "ja" : "nein"],
                      ["Rechtsstatus", String(khpv.legal_status ?? "—")],
                      ["Fenster", `${String(khpv.valid_from ?? "—")} bis ${String(khpv.effective_until ?? khpv.valid_until ?? "—")}`],
                      ["effective_until", String(khpv.effective_until ?? "—")],
                      ["Cap bekannt", khpv.cap_known ? "ja" : "nein"],
                      ["Cap überschritten", khpv.cap_exceeded == null ? "— (entscheidungsabhängig)" : khpv.cap_exceeded ? "ja" : "nein"],
                      ["Status", String(khpv.status ?? "—")],
                      ["Nächster Wechsel", String(khpv.next_change_at ?? "—")],
                    ].map(([key, value]) => (
                      <div key={key}>
                        <dt>{key}</dt>
                        <dd className="numeric">{value}</dd>
                      </div>
                    ))}
                  </dl>
                  {khpv.caps && typeof khpv.caps === "object" && (
                    <>
                      <h3>Caps je Sorte</h3>
                      <ul className="alarm-list">
                        {Object.entries(khpv.caps as Record<string, Record<string, unknown>>).map(([fuel, cap]) => {
                          const c = cap ?? {};
                          const value = typeof c.cap_eur_l === "number"
                            ? `${(c.cap_eur_l as number).toLocaleString("de-DE", { minimumFractionDigits: 3, maximumFractionDigits: 3 })} €/L`
                            : "kein gültiger Cap";
                          const age = typeof c.cap_age_days === "number" ? `Alter ${String(c.cap_age_days)} Tage` : "Alter —";
                          const stale = c.cap_stale ? " · veraltet" : "";
                          const src = c.cap_source ? String(c.cap_source) : "Quelle —";
                          const from = c.cap_valid_from ? `ab ${String(c.cap_valid_from)}` : "";
                          return (
                            <li key={fuel}>
                              <M3Chip tone={c.cap_known ? (c.cap_stale ? "wait" : "go") : "risk"}>
                                {fuel.toUpperCase()}
                              </M3Chip>
                              <span>{value} {from} · {age}{stale} · {src}</span>
                            </li>
                          );
                        })}
                      </ul>
                    </>
                  )}
                </>
              )}
              <p className="muted-line">
                Schreibgeschützt. Änderungen nur über <code>python tankapp.py khpv …</code>.
              </p>
            </M3Card>

            <M3Card
              eyebrow="Offline-Warteschlange"
              title={`Outbox · ${outbox.length}`}
              actions={
                <button
                  type="button"
                  className="primary-action"
                  onClick={() =>
                    void syncOutbox()
                      .then((summary) => {
                        setMessage(`${summary.sent} synchronisiert, ${summary.remaining} offen`);
                        reload();
                      })
                      .catch((error) => setMessage(String(error)))
                  }
                >
                  Synchronisieren
                </button>
              }
            >
              {outbox.length > 0 ? (
                outbox.map((entry) => (
                  <div className="outbox-row" key={entry.id}>
                    <span>
                      {dateLabel(entry.createdAt)} · {clockLabel(entry.createdAt)} · {entry.kind} ·{" "}
                      {entry.lastError ?? "wartend"}
                    </span>
                    <button
                      type="button"
                      className="secondary-action"
                      onClick={() =>
                        void removeOutboxEntry(entry.id)
                          .then(reload)
                          .catch((error) => setMessage(String(error)))
                      }
                    >
                      Löschen
                    </button>
                  </div>
                ))
              ) : (
                <p className="muted-line">Keine offenen Offline-Einträge.</p>
              )}
            </M3Card>
          </div>
        </>
      )}

      {tab === "export" && (
        <M3Card
          eyebrow="Datenabruf"
          title="Rohdaten & Exporte"
          subtitle="Downloads verwenden die aktuellen Serverdaten."
        >
          <div className="action-row">
            <button
              className="primary-action export-link"
              type="button"
              onClick={() => void downloadFills()}
            >
              Belegliste als CSV herunterladen ↓
            </button>
            <button
              type="button"
              className="secondary-action"
              onClick={() => {
                setEndpoint("stations");
                setTab("api");
              }}
            >
              Stationsdaten ansehen
            </button>
          </div>
        </M3Card>
      )}

      {tab === "api" && (
        <M3Card eyebrow="Diagnose" title="API-Explorer">
          <div className="api-explorer-bar">
            <label>
              GET /api/v1/
              <select
                value={endpoint}
                onChange={(event) => setEndpoint(event.target.value)}
              >
                {endpoints.map((path) => (
                  <option key={path}>{path}</option>
                ))}
              </select>
            </label>
            <button type="button" className="primary-action" onClick={() => void run()}>
              Anfrage senden
            </button>
          </div>
          <pre className="json-view">{result || "Noch keine Anfrage."}</pre>
        </M3Card>
      )}
    </div>
  );
}
