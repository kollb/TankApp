import { describe, expect, it } from "vitest";
import {
  onlineWorkers,
  parseWorkers,
  resolveTargetWorkerId,
  withDownloadTicket,
  workerCoreCount,
  workerDownloadPath,
  workerStatusLine,
  workerTargetOptions,
} from "./remoteWorker";
import type { WorkerInfo } from "../../api/types";

const worker = (overrides: Partial<WorkerInfo> = {}): WorkerInfo => ({
  worker_id: "w1",
  hostname: "Ryzen-PC",
  os: "windows",
  cpu_count: 16,
  recommended_workers: 14,
  status: "idle",
  online: true,
  ...overrides,
});

describe("externe Replay-Worker (Anzeige- und Auswahl-Logik)", () => {
  it("nennt den verbundenen Worker mit Hostname und Kernen", () => {
    expect(workerStatusLine(worker())).toBe("Worker verbunden: Ryzen-PC · 14 Kerne");
  });

  it("rechnet die Kerne aus cpu_count - 2, wenn die Empfehlung fehlt", () => {
    expect(workerCoreCount(worker({ recommended_workers: null, cpu_count: 8 }))).toBe(6);
    expect(workerCoreCount(worker({ recommended_workers: null, cpu_count: 1 }))).toBe(1);
    expect(workerCoreCount(worker({ recommended_workers: null, cpu_count: null }))).toBe(1);
  });

  it("bietet nur verbundene Worker an — offline ist kein Ziel", () => {
    const workers = [
      worker(),
      worker({ worker_id: "w2", hostname: "Laptop", online: false, status: "offline" }),
      worker({ worker_id: "w3", hostname: "Server", online: true, status: "busy" }),
    ];
    expect(onlineWorkers(workers).map((w) => w.worker_id)).toEqual(["w1", "w3"]);
    expect(workerTargetOptions(workers).map((o) => o.label)).toEqual([
      "Lokal auf NAS",
      "Auf Ryzen-PC rechnen (14 Kerne)",
      "Auf Server rechnen (14 Kerne)",
    ]);
  });

  it("fällt bei abgeschaltetem Worker auf das NAS zurück", () => {
    const workers = [worker({ online: false, status: "offline" })];
    expect(resolveTargetWorkerId("w1", workers)).toBe("");
    expect(resolveTargetWorkerId("w1", [worker()])).toBe("w1");
    expect(resolveTargetWorkerId("", [worker()])).toBe("");
    expect(resolveTargetWorkerId(null, null)).toBe("");
  });

  it("parst fremde Payloads defensiv (kein Worker ohne ID)", () => {
    expect(parseWorkers(null)).toEqual([]);
    expect(parseWorkers({ jobs: {} })).toEqual([]);
    expect(parseWorkers({ workers: [{ hostname: "x" }, worker(), "kaputt"] })).toHaveLength(1);
  });

  it("baut Download-Pfade mit Ticket (Read-Token-Gate)", () => {
    expect(workerDownloadPath("config")).toBe("/api/lab/worker/config");
    expect(workerDownloadPath("windows")).toBe("/api/lab/worker/download/windows");
    expect(workerDownloadPath("linux", { linux_local: "/lokal/tankapp" })).toBe("/lokal/tankapp");
    expect(withDownloadTicket("/api/lab/worker/config", "123.abc")).toBe(
      "/api/lab/worker/config?ticket=123.abc",
    );
    expect(withDownloadTicket("/api/lab/worker/config", null)).toBe(
      "/api/lab/worker/config",
    );
    expect(withDownloadTicket("/x?a=1", "a b")).toBe("/x?a=1&ticket=a%20b");
  });
});
