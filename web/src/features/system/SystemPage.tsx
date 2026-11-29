import { useEffect, useState } from "react";
import { api, withQuery } from "../../api/client";
import { listOutbox, removeOutboxEntry, syncOutbox, type OutboxEntry } from "../../api/outbox";
import type { HealthResponse, Station, StationsResponse } from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, M3Chip, SegmentedButton, StatTile } from "../../components/ui/index";
import { ageLabel, clockLabel, countLabel, dateLabel } from "../../utils/format";
import "../feature-pages.css";

type SystemTab = "status" | "export" | "api";

const SYSTEM_TABS: Array<{ value: SystemTab; label: string }> = [
  { value: "status", label: "Status & Jobs" },
  { value: "export", label: "Rohdaten & Exporte" },
  { value: "api", label: "API-Explorer" },
];

const endpoints = [
  "health",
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

function jobTone(state: string | undefined): "go" | "wait" | "risk" | "neutral" {
  if (!state) return "neutral";
  const s = state.toLowerCase();
  if (["ok", "idle", "succeeded", "ready"].includes(s)) return "go";
  if (["running", "queued", "pending"].includes(s)) return "wait";
  if (["error", "failed", "stale"].includes(s)) return "risk";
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
  const [endpoint, setEndpoint] = useState("health");
  const [result, setResult] = useState("");
  const [message, setMessage] = useState("");

  const reload = () =>
    void listOutbox().then(setOutbox).catch((error) => setMessage(String(error)));
  useEffect(reload, []);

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
              {Object.entries(health?.jobs ?? {}).length > 0 ? (
                <dl className="kv-list">
                  {Object.entries(health?.jobs ?? {}).map(([name, job]) => (
                    <div key={name}>
                      <dt>{name}</dt>
                      <dd>
                        <M3Chip tone={jobTone(job?.state)}>{job?.state ?? "—"}</M3Chip>
                      </dd>
                    </div>
                  ))}
                </dl>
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
