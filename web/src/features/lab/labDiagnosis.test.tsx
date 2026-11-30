// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { StatsSummaryResponse } from "../../api/types";
import { LabDiagnosis } from "./LabDiagnosis";

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function settle(): Promise<void> {
  for (let round = 0; round < 3; round += 1) {
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

describe("AP4 — Gate-Status & Pipeline im Labor", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
  });

  function stats(overrides: Record<string, unknown> = {}): StatsSummaryResponse {
    return {
      generated_at: "2026-11-28T10:00:00Z",
      quality_metrics: { picp_95: 77.8 },
      estimated_days_remaining: 84,
      live_advice: {
        gate_n: 13,
        min_recommendations: 100,
        estimated_days_remaining: 84,
        last_settled_at: "2026-11-28T06:10:00Z",
        void_reason_counts: { no_advice: 7, beyond_series_range: 2 },
        void_reason_counts_all: { no_advice: 11, legacy_no_window: 3 },
        gate_context: {
          fuel: "e10",
          calibration_mode: "raw",
          decision_contract: "decision-v1-sliding-60m",
        },
        ...overrides,
      },
    };
  }

  it("erklärt 77,8 % PICP im raw-Modus als erwartet und nennt die Resttage", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      jobs_enabled: true,
      jobs: {
        settlement: {
          state: "success",
          last_success_at: new Date(Date.now() - 8 * 60000).toISOString(),
        },
        models: { state: "failed", error_detail: "influx_read_failed" },
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("Gate-Status & Pipeline");
    expect(text).toContain("e10 · raw · decision-v1-sliding-60m");
    expect(text).toContain("Letzter erfolgreicher Lauf: vor 8 min");
    expect(text).toContain("13 / 100 Empfehlungen gezählt");
    expect(text).toContain("~84 Tage");
    expect(text).toContain("77,8 %");
    expect(text).toContain("Conformal-Gate");
    expect(text).toContain("kein Prognosefehler");
    expect(text).toContain("no_advice");
    expect(text).toContain("beyond_series_range");
    expect(text).toContain("letzter Fehler: influx_read_failed");
  });

  it("beziffert ohne Tagesrate keinen Termin statt einen zu raten", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(<LabDiagnosis stats={stats({ estimated_days_remaining: null, gate_n: 4 })} />),
    );
    await settle();

    expect(host.textContent).toContain("erst ab zwei Tagesblöcken");
    expect(host.textContent).not.toContain("~0 Tage");
  });

  it("zeigt ohne Jobs-Zugriff einen lesbaren Hinweis statt zu schweigen", async () => {
    vi.spyOn(api, "get").mockRejectedValue(new Error("jobs_unavailable"));
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    expect(host.textContent).toContain("Jobs nicht lesbar");
  });

  it("zeigt aktiven Fortschrittsbalken während eines laufenden Jobs und lädt Stats nach Abschluss neu", async () => {
    vi.useFakeTimers();
    try {
      let pollCount = 0;
      vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
        if (path.startsWith("jobs")) {
          pollCount += 1;
          if (pollCount === 1) {
            return {
              jobs_enabled: true,
              jobs: {
                settlement: {
                  state: "running",
                  started_at: "2026-11-29T10:00:00Z",
                  progress_pct: 40,
                  current_step: "Empfehlungen abgleichen (2/5)",
                },
              },
            } as T;
          }
          return {
            jobs_enabled: true,
            jobs: {
              settlement: {
                state: "success",
                last_success_at: "2026-11-29T10:01:00Z",
                progress_pct: 100,
              },
            },
          } as T;
        }
        return {} as T;
      });
      const onJobComplete = vi.fn();
      host = document.createElement("div");
      document.body.append(host);
      root = createRoot(host);
      await act(async () => {
        root?.render(<LabDiagnosis stats={stats()} onJobComplete={onJobComplete} />);
        await Promise.resolve();
      });
      await act(async () => {
        await Promise.resolve();
      });

      const bar = host.querySelector('[role="progressbar"]');
      expect(bar).not.toBeNull();
      expect(host.textContent).toContain("Empfehlungen abgleichen (2/5)");
      expect(onJobComplete).not.toHaveBeenCalled();

      await act(async () => {
        vi.advanceTimersByTime(2600);
        await Promise.resolve();
      });
      await act(async () => {
        await Promise.resolve();
      });

      expect(pollCount).toBeGreaterThanOrEqual(2);
      expect(onJobComplete).toHaveBeenCalledTimes(1);
      expect(host.querySelector('[role="progressbar"]')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("A21-B5.4 — Historie nachrechnen im Labor", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
  });

  const stageStats = (overrides: Record<string, unknown> = {}): StatsSummaryResponse => ({
    generated_at: "2026-11-29T10:00:00Z",
    quality_metrics: { picp_95: 91.5 },
    live_advice: {
      gate_n: 42,
      gate_n_live: 12,
      gate_n_replay: 30,
      replay_n: 30,
      gate_stage: "calibrated_early",
      gate_stage_label: "Aktiv (vorläufig kalibriert · n=42/100)",
      min_recommendations: 100,
      estimated_days_remaining: 58,
      gate_context: {
        fuel: "e10",
        calibration_mode: "raw",
        decision_contract: "decision-v1-sliding-60m",
      },
      ...overrides,
    },
  });

  it("zeigt die vorläufige Stufe und die Herkunft der Zählung", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("Aktiv (vorläufig kalibriert · n=42/100)");
    expect(text).toContain("davon 30 aus dem Replay");
    expect(text).toContain("12 live");
    expect(text).toContain("Historie nachrechnen (seit 01.07.2026)");
    expect(text).toContain("ab 01.04.2026");
  });

  it("startet den Replay über POST /api/lab/replay mit dem gewählten Startdatum", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: "started" });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find((node) =>
      (node.textContent ?? "").includes("01.04.2026"),
    );
    expect(button).not.toBeUndefined();
    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(post).toHaveBeenCalledWith("lab/replay", { from_date: "2026-04-01" });
    expect(host.textContent).toContain("Replay seit 2026-04-01 gestartet");
  });

  it("zeigt ohne Job-Betrieb keinen Startknopf, sondern den Grund", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: false, jobs: {} });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    // Der Knopf bleibt im DOM (kein Layout-Sprung), ist aber nicht bedienbar:
    // Ein aktiver Knopf, der nur 404 zurückgibt, wäre eine leere Zusage.
    const buttons = Array.from(host.querySelectorAll("button")).filter((node) =>
      (node.textContent ?? "").includes("Historie nachrechnen"),
    );
    expect(buttons).toHaveLength(1);
    expect(buttons[0].disabled).toBe(true);
    expect(host.textContent).toContain("Hintergrundjobs sind in diesem Dienst aus");
  });

  it("erklärt ein bereits laufendes Replay statt einen zweiten Start zu behaupten", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    vi.spyOn(api, "post").mockRejectedValue(new Error("job_already_running"));
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find((node) =>
      (node.textContent ?? "").includes("01.07.2026"),
    );
    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(host.textContent).toContain("Es läuft bereits ein Replay");
  });

  it("zeigt den strukturierten Replay-Lauf samt Bilanz und Logdetails", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      jobs_enabled: true,
      jobs: {
        replay: {
          state: "partial",
          runs: [
            {
              run_id: "run-123",
              status: "partial",
              started_at: "2026-11-29T10:00:00Z",
              finished_at: "2026-11-29T10:01:42Z",
              duration_s: 102,
              from_date: "2026-07-01",
              to_date: "2026-07-05",
              fuel: "e10",
              days_total: 5,
              days_ok: 4,
              days_error: 1,
              evidence_written: 3,
              evidence_skipped: 1,
              decline_reasons: { quality_gate: 2 },
              skip_reasons: { no_advice: 1 },
              errors: [{ day: "2026-07-04", error: "ValueError: invalid fold" }],
              logs: ["replay: Tag 4/5 · Fehler"],
            },
          ],
        },
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("Replay-Protokoll");
    expect(text).toContain("Teilweise / mit Fehlern");
    expect(text).toContain("Simuliert: 4 / 5 Tage");
    expect(text).toContain("Neue Evidenz: +3");
    expect(text).toContain("Übersprungen: 1");
    expect(text).toContain("Ohne Empfehlung: 2");
    expect(text).toContain("Fold-Fehler: 1");
    expect(text).toContain("quality_gate: 2");
    expect(text).toContain("no_advice: 1");
    expect(text).toContain("ValueError: invalid fold");
    expect(text).toContain("replay: Tag 4/5 · Fehler");
  });
});
