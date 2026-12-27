import type { WorkerInfo } from "../../api/types";
import { countLabel } from "../../utils/format";

/**
 * Auswahl-Logik für den externen Replay-Worker (reine Funktionen, testbar
 * ohne DOM): welche Worker gelten als verbunden, was steht in der
 * Statuszeile und welche Optionen der Rechner-Auswahl sind anbietbar.
 *
 * Der Server ist die Wahrheit für „online“ (Heartbeat ≤ 30 s,
 * `app/worker_registry.py`); hier wird nur defensiv nachgefiltert, damit ein
 * Alt-Payload oder ein fehlendes Feld nie einen toten Worker als Ziel
 * anbietet.
 */
export interface WorkerTargetOption {
  /** Leer = lokal auf dem NAS rechnen. */
  value: string;
  label: string;
}

const asWorker = (value: unknown): WorkerInfo | null => {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const worker = value as WorkerInfo;
  return typeof worker.worker_id === "string" && worker.worker_id.length > 0 ? worker : null;
};

export function parseWorkers(payload: unknown): WorkerInfo[] {
  if (!payload || typeof payload !== "object") return [];
  const list = (payload as { workers?: unknown }).workers;
  if (!Array.isArray(list)) return [];
  return list.flatMap((item) => {
    const worker = asWorker(item);
    return worker ? [worker] : [];
  });
}

/** Verbundene Worker: Server sagt ``online``, Status darf kein Offline sein. */
export function onlineWorkers(workers: WorkerInfo[] | null | undefined): WorkerInfo[] {
  return (workers ?? []).filter(
    (worker) =>
      asWorker(worker) !== null &&
      worker.online !== false &&
      String(worker.status ?? "").toLowerCase() !== "offline",
  );
}

export function workerCoreCount(worker: WorkerInfo): number {
  const recommended = worker.recommended_workers;
  if (typeof recommended === "number" && Number.isFinite(recommended) && recommended > 0) {
    return Math.floor(recommended);
  }
  const cpu = worker.cpu_count;
  if (typeof cpu === "number" && Number.isFinite(cpu) && cpu > 0) {
    return Math.max(1, Math.floor(cpu) - 2);
  }
  return 1;
}

/** Statuszeile wie besprochen: „Worker verbunden: <Hostname> · <N> Kerne“. */
export function workerStatusLine(worker: WorkerInfo): string {
  const host = worker.hostname && String(worker.hostname).length > 0 ? String(worker.hostname) : "Unbekannt";
  return `Worker verbunden: ${host} · ${countLabel(workerCoreCount(worker))} Kerne`;
}

/** Option-Liste der Rechner-Auswahl: zuerst lokal, dann jeder verbundene Worker. */
export function workerTargetOptions(
  workers: WorkerInfo[] | null | undefined,
): WorkerTargetOption[] {
  const options: WorkerTargetOption[] = [{ value: "", label: "Lokal auf NAS" }];
  for (const worker of onlineWorkers(workers)) {
    const host = worker.hostname ? String(worker.hostname) : "Worker";
    options.push({
      value: worker.worker_id,
      label: `Auf ${host} rechnen (${countLabel(workerCoreCount(worker))} Kerne)`,
    });
  }
  return options;
}

/**
 * Ausgewähltes Ziel gegen die aktuelle Liste prüfen: Geht ein Worker
 * offline, fällt die Auswahl ehrlich auf „Lokal auf NAS“ zurück, statt an
 * einen toten Rechner zu senden (der Server würde ohnehin 409 sagen).
 */
export function resolveTargetWorkerId(
  selected: string | null | undefined,
  workers: WorkerInfo[] | null | undefined,
): string {
  if (!selected) return "";
  return onlineWorkers(workers).some((worker) => worker.worker_id === selected)
    ? selected
    : "";
}

/**
 * Download-Ziele der Worker-Auslieferung. Die Einrichtungsdatei trägt das
 * Fleet-Token; mit gesetztem Read-Token des NAS verlangt der Server dafür
 * (und für lokal abgelegte Binaries) ein kurzes Ticket oder das Bearer —
 * Browser-Klicks können kein Bearer senden, darum mintet die GUI vorher
 * ein Ticket (`POST /api/lab/worker/download-ticket`) und hängt es an die
 * URL. Ohne Read-Token ist das Ticket wirkungslos, aber harmlos.
 */
export type WorkerDownloadKind = "config" | "windows" | "linux";

export function workerDownloadPath(
  kind: WorkerDownloadKind,
  downloads?: { windows_local?: string; linux_local?: string } | null,
): string {
  if (kind === "config") return "/api/lab/worker/config";
  if (kind === "windows") {
    return downloads?.windows_local ?? "/api/lab/worker/download/windows";
  }
  return downloads?.linux_local ?? "/api/lab/worker/download/linux";
}

/** Ticket an eine Download-URL hängen (kein Ticket → URL unverändert). */
export function withDownloadTicket(path: string, ticket?: string | null): string {
  if (!ticket) return path;
  const separator = path.includes("?") ? "&" : "?";
  return `${path}${separator}ticket=${encodeURIComponent(ticket)}`;
}
