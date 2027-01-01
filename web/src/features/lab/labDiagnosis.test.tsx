// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../../api/client";
import type { StatsSummaryResponse } from "../../api/types";
import { AppProvider, useAppContext } from "../../state/AppContext";
import { LabDiagnosis } from "./LabDiagnosis";
import { LabPage } from "./LabPage";

let root: Root | null = null;
let host: HTMLDivElement | null = null;

/**
 * Das Labor lädt Heatmap/Tagebuch erst nach dem ersten Bildschirm; hier wird
 * die späte Stufe bewusst geöffnet, damit der 503-Pfad auch die Heatmap trifft.
 */
async function openLateLabStage(): Promise<void> {
  Object.defineProperty(window, "scrollY", { configurable: true, value: 900 });
  await act(async () => {
    window.dispatchEvent(new Event("scroll"));
  });
}

async function settle(): Promise<void> {
  for (let round = 0; round < 3; round += 1) {
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

describe("AP4 — Freigabe-Stufe, Stichprobe & Aktionen im Labor", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  afterEach(() => {
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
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
        no_advice_reason_counts: { quality_gate: 5, no_forecast: 2 },
        no_advice_reason_counts_all: { quality_gate: 8, no_forecast: 2, unknown: 1 },
        gate_context: {
          fuel: "e10",
          calibration_mode: "raw",
          decision_contract: "decision-v2-sliding-60m",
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
    expect(text).toContain("Freigabe-Stufe, Stichprobe & Aktionen");
    expect(text).toContain("e10 · raw · decision-v2-sliding-60m");
    expect(text).toContain("Letzter erfolgreicher Lauf: vor 8 min");
    expect(text).toContain("13 / 100 Empfehlungen gezählt");
    expect(text).toContain("~84 Tage");
    expect(text).toContain("77,8 %");
    expect(text).toContain("Conformal-Gate");
    expect(text).toContain("kein Prognosefehler");
    expect(text).toContain("no_advice");
    expect(text).toContain("beyond_series_range");
    // Phase 0: die 30-Tage-Aufschlüsselung hängt an der no_advice-Zeile,
    // nicht die Allzeit-Zahlen (8/1) — dieselbe Fensterwahl wie die Liste.
    expect(text).toContain("Ursachen: Güte-Gate rot 5 · keine Prognose 2");
    expect(text).not.toContain("Altbestand ohne Ursache");
    expect(text).toContain("letzter Fehler: influx_read_failed");
  });

  it("lässt die no_advice-Zeile ohne Aufschlüsselung unverändert (Altbestand)", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(
        <LabDiagnosis
          stats={stats({ no_advice_reason_counts: {}, no_advice_reason_counts_all: undefined })}
        />,
      ),
    );
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("no_advice");
    expect(text).not.toContain("Ursachen:");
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

    expect(host.textContent).toContain("Keine belastbare Tagesprognose");
    expect(host.textContent).not.toContain("~0 Tage");
  });

  it("beendet die Hochrechnung bei erreichter Stichprobe und trennt offen von freigegeben", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <LabDiagnosis stats={stats({ gate_n: 115, release_ready: false })} />,
    ));
    await settle();

    expect(host.textContent).toContain("Statistik offen — keine Tagesprognose");
    expect(host.textContent).not.toContain("~0 Tage");
    expect(host.textContent).not.toContain("noch ~");

    await act(async () => root?.render(
      <LabDiagnosis stats={stats({ gate_n: 115, release_ready: true })} />,
    ));
    await settle();
    expect(host.textContent).toContain("Statistik freigegeben · Stichprobe erreicht (115 / 100)");
  });

  it("lädt und kopiert die Kohorten-Diagnose auf Nachfrage", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "lab/diagnose/cohort") {
        return {
          generated_at: "2026-12-27T12:00:00Z",
          status: "ok",
          errors: [],
          read_only: true,
          markdown: "# Kohorten-Diagnose\n\nZeitliches Out-of-Fold-Experiment",
          cohort: { context_key: "ctx", label: "e10 · raw", context: {} },
          summary: { n: 36, brier: 0.12 },
          cluster: {},
          out_of_fold: { status: "ok", verdict: "scenario_b_signal_problem", methods: [] },
        } as T;
      }
      return { jobs_enabled: true, jobs: {} } as T;
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Diagnose kopieren",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(writeText).toHaveBeenCalledWith("# Kohorten-Diagnose\n\nZeitliches Out-of-Fold-Experiment");
    expect(host.textContent).toContain("Kopiert");
  });

  it("startet den read-only Ursachenlauf ohne den Replay-Knopf zu verwenden", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    vi.spyOn(api, "post").mockResolvedValue({
      status: "complete",
      read_only: true,
      writes_runtime: false,
      inputs: { available: true, missing_inputs: [] },
      result: {
        run_kind: "same_source_paired_component_ablation",
        read_only: true,
        scope: "Gespeicherte Replay-Fälle",
        selected_n: 12,
        paired_n: 12,
        coverage: { all: { selected_n: 12, unpaired_n: 0 } },
        parity: {},
        pair: { code_identical: true },
        groups: {},
        ablations: {
          baseline: { groups: { all: { after: { brier: 0.18 } } } },
          no_level_offsets: { groups: { all: { after: { brier: 0.16 } } } },
        },
        ablation_coverage: {
          no_level_offsets: {
            eligible_n: 12,
            scored_n: 12,
            unscored_n: 0,
            brier_available: true,
            reasons: [],
          },
        },
        execution: { mode: "parallel", workers: 2, groups_total: 12 },
        interpretation: {},
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Ursache prüfen",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(api.post).toHaveBeenCalledWith("lab/diagnose/causes", {});
    expect(host.textContent).toContain("Liest nur gespeicherte Replay-Evidenz und Historie");
    expect(host.textContent).toContain("Basis-Brier 0.1800");
    expect(host.textContent).toContain("Ablationshinweis, kein Modellfix");
  });

  it("nennt die fehlende Komponenten-Brier-Abdeckung bei vollständig gepaarten Fällen", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    vi.spyOn(api, "post").mockResolvedValue({
      status: "complete",
      read_only: true,
      writes_runtime: false,
      inputs: { available: true, missing_inputs: [] },
      result: {
        run_kind: "same_source_paired_component_ablation",
        read_only: true,
        scope: "Gespeicherte Replay-Fälle",
        selected_n: 279,
        paired_n: 279,
        coverage: { all: { selected_n: 279, unpaired_n: 0 } },
        coverage_reasons: [],
        parity: {},
        pair: { code_identical: true },
        groups: {},
        ablations: { baseline: { groups: { all: { after: { brier: 0.1734 } } } } },
        ablation_coverage: {
          no_level_offsets: {
            eligible_n: 279,
            scored_n: 0,
            unscored_n: 279,
            brier_available: false,
            reasons: [
              {
                code: "source_not_instrumented",
                label: "Ablation am installierten Modellpfad nicht verfügbar",
                count: 279,
              },
            ],
          },
        },
        execution: { mode: "parallel", workers: 4, groups_total: 279 },
        interpretation: {},
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Ursache prüfen",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(host.textContent).toContain("279 gepaarte Fälle");
    expect(host.textContent).toContain("ohne vollständigen Brier-Vergleich");
    expect(host.textContent).toContain("no_level_offsets 0/279");
    expect(host.textContent).toContain("Ablation am installierten Modellpfad nicht verfügbar");
    expect(host.textContent).toContain("kein Modellfix");
  });

  it("erkennt eine fehlende Komponentenabdeckung als Versionsabweichung statt als Modellbefund", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    vi.spyOn(api, "post").mockResolvedValue({
      status: "complete",
      read_only: true,
      writes_runtime: false,
      inputs: { available: true, missing_inputs: [] },
      result: {
        run_kind: "same_source_paired_component_ablation",
        read_only: true,
        scope: "Gespeicherte Replay-Fälle",
        selected_n: 279,
        paired_n: 279,
        coverage: { all: { selected_n: 279, unpaired_n: 0 } },
        coverage_reasons: [],
        parity: {},
        pair: { code_identical: true },
        groups: {},
        ablations: { baseline: { groups: { all: { after: { brier: 0.1734 } } } } },
        ablation_coverage: {},
        execution: { mode: "unknown", workers: null, groups_total: null },
        interpretation: {},
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Ursache prüfen",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(host.textContent).toContain("Komponentenabdeckung wurde nicht übertragen");
    expect(host.textContent).toContain("App- und Diagnoseversion stimmen nicht überein");
    expect(host.textContent).toContain("kein Modellfix");
  });

  it("nennt aggregierte Rekonstruktionslücken, ohne daraus eine Modellursache abzuleiten", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    vi.spyOn(api, "post").mockResolvedValue({
      status: "complete",
      read_only: true,
      writes_runtime: false,
      inputs: { available: true, missing_inputs: [] },
      result: {
        run_kind: "same_source_paired_component_ablation",
        read_only: true,
        scope: "Gespeicherte Replay-Fälle",
        selected_n: 279,
        paired_n: 265,
        coverage: { all: { selected_n: 279, unpaired_n: 14 } },
        coverage_reasons: [
          { code: "missing_before_cutoff", label: "kein Preis vor dem gespeicherten Fit-Cutoff", count: 9 },
          { code: "insufficient_training", label: "historische Trainingsabdeckung fehlt", count: 5 },
        ],
        parity: {},
        pair: { code_identical: true },
        groups: {},
        ablations: {},
        interpretation: {},
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Ursache prüfen",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(host.textContent).toContain("265 von 279 Fällen sind gepaart");
    expect(host.textContent).toContain("keine Ursachenbehauptung");
    expect(host.textContent).toContain("kein Preis vor dem gespeicherten Fit-Cutoff (9)");
    expect(host.textContent).toContain("historische Trainingsabdeckung fehlt (5)");
  });

  it("zeigt Gruppenfortschritt und vorsichtige Restzeit im laufenden Ursachenlauf", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    vi.spyOn(api, "post").mockResolvedValue({
      status: "running",
      read_only: true,
      writes_runtime: false,
      inputs: { available: true, missing_inputs: [] },
      progress: {
        phase: "score",
        message: "Modellpfade und Komponenten werden berechnet",
        completed: 3,
        total: 12,
        percent: 25,
        elapsed_seconds: 120,
        estimated_remaining_seconds: 360,
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Ursache prüfen",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(host.textContent).toContain("3 von 12 Fit-Gruppen");
    expect(host.textContent).toContain("25 %");
    expect(host.textContent).toContain("bisher 2 Min.");
    expect(host.textContent).toContain("ungefähr noch 6 Min.");
  });

  it("fällt im LAN-HTTP-Modus auf die Auswahl-Zwischenablage zurück", async () => {
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    const execCopy = vi.fn(() => true);
    Object.defineProperty(document, "execCommand", { configurable: true, value: execCopy });
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "lab/diagnose/cohort") {
        return {
          markdown: "# Kohorten-Diagnose",
        } as T;
      }
      return { jobs_enabled: true, jobs: {} } as T;
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Diagnose kopieren",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(execCopy).toHaveBeenCalledWith("copy");
    expect(host.textContent).toContain("Kopiert");
  });

  it("zeigt beim Diagnose-Kopieren einen knappen Fehler", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn() },
    });
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "lab/diagnose/cohort") throw new Error("Backend nicht erreichbar");
      return { jobs_enabled: true, jobs: {} } as T;
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find(
      (node) => node.textContent === "Diagnose kopieren",
    ) as HTMLButtonElement;
    await act(async () => button.click());
    await settle();

    expect(host.textContent).toContain("Diagnose nicht kopiert: Backend nicht erreichbar");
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
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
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
        decision_contract: "decision-v2-sliding-60m",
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
    // Nur ein Startknopf: der weitere Rückgriff ab 01.04.2026 ist entfernt
    // (frühere Zeiträume bleiben der API/CLI vorbehalten).
    expect(text).not.toContain("01.04.2026");
  });

  it("startet den Replay über POST /api/lab/replay mit dem Startdatum der Option", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: "started" });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    const button = Array.from(host.querySelectorAll("button")).find((node) =>
      (node.textContent ?? "").includes("01.07.2026"),
    );
    expect(button).not.toBeUndefined();
    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(post).toHaveBeenCalledWith("lab/replay", { from_date: "2026-07-01" }, expect.any(AbortSignal));
    expect(host.textContent).toContain("Replay seit 2026-07-01 gestartet");
  });

  it("bietet verbundene Worker als Rechenziel an und startet mit target_worker_id", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.includes("workers")) {
        return {
          workers: [
            {
              worker_id: "w1",
              hostname: "Ryzen-PC",
              os: "windows",
              cpu_count: 16,
              recommended_workers: 14,
              status: "idle",
              online: true,
            },
          ],
        } as T;
      }
      return { jobs_enabled: true, jobs: {} } as T;
    });
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: "started" });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();

    expect(host.textContent).toContain("Worker verbunden: Ryzen-PC · 14 Kerne");
    expect(host.textContent).toContain("Worker für Windows (.exe)");
    const select = host.querySelector(
      'select[aria-label="Rechner für Historie nachrechnen"]',
    ) as HTMLSelectElement | null;
    expect(select).not.toBeNull();
    expect(select?.textContent).toContain("Lokal auf NAS");
    expect(select?.textContent).toContain("Auf Ryzen-PC rechnen (14 Kerne)");
    await act(async () => {
      select!.value = "w1";
      select!.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const button = Array.from(host.querySelectorAll("button")).find((node) =>
      (node.textContent ?? "").includes("01.07.2026"),
    );
    await act(async () => {
      button?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(post).toHaveBeenCalledWith(
      "lab/replay",
      { from_date: "2026-07-01", target_worker_id: "w1" },
      expect.any(AbortSignal),
    );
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
    vi.spyOn(api, "post").mockRejectedValue(new ApiError("API-Anfrage fehlgeschlagen (409)", 409, "job_already_running"));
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
    expect(text).toContain("Keine Empfehlung: 1");
    expect(text).toContain("ValueError: invalid fold");
    expect(text).toContain("replay: Tag 4/5 · Fehler");
  });

  it("trennt die Grauzone im Schatten von nicht bewertbaren Fällen", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <LabDiagnosis
        stats={stageStats({
          void_reason_counts: { gray_zone: 41, no_realized_price: 2 },
          gray_zone_shadow: { n: 40, unscored: 1, mean_p: 0.5, wait_paid_rate: 0.55 },
        })}
      />,
    ));
    await settle();
    const text = host.textContent ?? "";
    expect(text).toContain("Grauzone im Schatten");
    expect(text).toContain("40 Fälle geprüft · vorhergesagt 50 %, eingetroffen 55 %");
    const voidList = host.querySelector(".lab-void-list")?.textContent ?? "";
    expect(voidList).toContain("no_realized_price");
    expect(voidList).not.toContain("gray_zone");
  });

  it("zeigt je Uhrzeit, wie oft der Replay Warten und Jetzt empfahl", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      jobs_enabled: true,
      jobs: {
        replay: {
          state: "ok",
          runs: [{
            run_id: "run-789",
            status: "ok",
            days_total: 30,
            days_ok: 30,
            decisions_by_hour: { "08:00": { refuel_now: 22, wait: 8 }, "13:00": { wait: 26, refuel_now: 4 } },
            calibration_by_hour: { raw: { "08:00": { n: 30, mean_p: 0.5, hit_rate: 0.42, bias: -0.08 } } },
            gray_zone_shadow: { n: 0, unscored: 0 },
            skip_reasons: { gray_zone: 3 },
          }],
        },
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={stageStats()} />));
    await settle();
    const text = host.textContent ?? "";
    expect(text).toContain("08:00: Jetzt 22, Warten 8 · 13:00: Warten 26, Jetzt 4");
    expect(text).toContain("raw 08:00: 50 % → 42 % (30)");
    expect(text).toContain("Grauzone (nur Schatten): 3");
  });

  it("nennt übersprungene Tage mit Grund und Fehler mit Phase und Codestelle", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      jobs_enabled: true,
      jobs: {
        replay: {
          state: "partial",
          runs: [
            {
              run_id: "run-456",
              status: "partial",
              days_total: 6,
              days_ok: 3,
              days_error: 1,
              days_skipped: 2,
              days_archive: 3,
              evidence_written: 5,
              evidence_by_mode: { raw: 3, pit_24h: 2 },
              skip_reasons: { insufficient_data: 2 },
              degraded: ["Archiv nicht lesbar (OSError)"],
              calibrated_errors: [{ day: "2026-07-05", phase: "decide", error: "KeyError: y" }],
              decision_errors: [{ day: "2026-07-06", phase: "decide", error: "ValueError: z" }],
              skipped_days: [{ day: "2026-07-01", reason: "insufficient_data", detail: "3 von 28 Tagen" }],
              errors: [
                {
                  day: "2026-07-04",
                  error: "ValueError: x",
                  phase: "refresh",
                  traceback_tail: ["replay.py:840 run_fold", "models.py:12 fit"],
                },
              ],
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
    expect(text).toContain("Archiv nicht lesbar (OSError)");
    expect(text).toContain("2026-07-05: Entscheidung — KeyError: y");
    expect(text).toContain("2026-07-06: Entscheidung — ValueError: z");
    expect(text).toContain("Übersprungen: 2");
    expect(text).toContain("Zu wenig Historie: 2");
    expect(text).toContain("2026-07-01: 3 von 28 Tagen");
    expect(text).toContain("raw: 3 · pit_24h: 2");
    expect(text).toContain("3 Tage");
    expect(text).toContain("2026-07-04: Modelllauf — ValueError: x (models.py:12 fit)");
  });
});

describe("Stale-While-Revalidate Polling im Labor", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  afterEach(() => {
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
  });

  it("behält bestehende Job-Daten bei einem 503-Folgepoll sichtbar, zeigt den Verzögerungs-Hinweis und aktualisiert beim nächsten 200-Poll", async () => {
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
                replay: {
                  state: "running",
                  started_at: "2026-11-30T10:00:00Z",
                  progress_pct: 35,
                  current_step: "Tag 5/14",
                },
              },
            } as T;
          }
          if (pollCount === 2) {
            throw new ApiError("Service Unavailable", 503, "backend_busy");
          }
          return {
            jobs_enabled: true,
            jobs: {
              replay: {
                state: "running",
                started_at: "2026-11-30T10:00:00Z",
                progress_pct: 64,
                current_step: "Tag 9/14",
              },
            },
          } as T;
        }
        return {} as T;
      });

      const baseStats: StatsSummaryResponse = {
        generated_at: "2026-11-30T10:00:00Z",
        quality_metrics: { picp_95: 89.2 },
        live_advice: {
          gate_n: 28,
          min_recommendations: 100,
          gate_context: { fuel: "e10", calibration_mode: "raw" },
        },
      };

      host = document.createElement("div");
      document.body.append(host);
      root = createRoot(host);
      await act(async () => {
        root?.render(<LabDiagnosis stats={baseStats} />);
        await Promise.resolve();
      });
      await act(async () => {
        await Promise.resolve();
      });

      expect(pollCount).toBe(1);
      expect(host.textContent).toContain("Tag 5/14");
      expect(host.textContent).not.toContain("Status-Aktualisierung verzögert – zeige letzten Stand");

      // Zweiter Poll schlägt mit 503 fehl: bestehende Daten bleiben sichtbar + Hinweis erscheint
      await act(async () => {
        vi.advanceTimersByTime(2600);
        await Promise.resolve();
      });
      await act(async () => {
        await Promise.resolve();
      });

      expect(pollCount).toBe(2);
      expect(host.textContent).toContain("Tag 5/14");
      expect(host.querySelector('[role="progressbar"]')).not.toBeNull();
      expect(host.textContent).toContain("Status-Aktualisierung verzögert – zeige letzten Stand");
      expect(host.textContent).not.toContain("Jobs nicht lesbar");

      // Dritter Poll liefert wieder 200: neue Daten werden übernommen, Hinweis verschwindet
      await act(async () => {
        vi.advanceTimersByTime(2600);
        await Promise.resolve();
      });
      await act(async () => {
        await Promise.resolve();
      });

      expect(pollCount).toBeGreaterThanOrEqual(3);
      expect(host.textContent).toContain("Tag 9/14");
      expect(host.textContent).not.toContain("Status-Aktualisierung verzögert – zeige letzten Stand");
    } finally {
      vi.useRealTimers();
    }
  });

  it("überschreibt LabPage-Kennzahlen bei fehlgeschlagenem Refresh-Poll (503) nicht mit null", async () => {
    let failMode = false;
    let failHeat = false;
    let updatedN = 45;
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("profiles")) {
        return { profiles: [], active: "" } as T;
      }
      if (failMode || (failHeat && path.startsWith("heatmap"))) {
        throw new ApiError("Service Unavailable", 503, "busy");
      }
      if (path.startsWith("stats/summary")) {
        return {
          generated_at: "2026-11-30T10:00:00Z",
          quality_metrics: { picp_95: 92.4 },
          live_advice: {
            n: updatedN,
            wins: 34,
            gate_n: updatedN,
            gate_wins: 34,
            min_recommendations: 100,
            brier: 0.142,
            mae: 0.018,
            breakdown: { win: 34, loss: 9, tie: 2, void: 1 },
            gate_context: { fuel: "e10", calibration_mode: "raw" },
          },
        } as T;
      }
      if (path.startsWith("advice/diary")) {
        return { entries: [] } as T;
      }
      if (path.startsWith("selection")) {
        return { stations: [] } as T;
      }
      if (path.startsWith("stations")) {
        return {
          cities: ["Demostadt"],
          stations: [
            {
              station_id: "s-1",
              city: "Demostadt",
              name: "Demo-Tank",
              brand: "Demo",
              price: 1.679,
              fresh: true,
            },
          ],
        } as T;
      }
      if (path.startsWith("forecast")) {
        return { station_id: "s-1", points: [] } as T;
      }
      if (path.startsWith("series")) {
        return { station_id: "s-1", points: [] } as T;
      }
      if (path.startsWith("heatmap")) {
        return { city: "Demostadt", fuel: "e10", matrix: [] } as T;
      }
      if (path.startsWith("jobs")) {
        return { jobs_enabled: true, jobs: {} } as T;
      }
      return {} as T;
    });

    function RefreshTrigger() {
      const { refresh } = useAppContext();
      return (
        <button type="button" data-testid="trigger-refresh" onClick={refresh}>
          Refresh
        </button>
      );
    }

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root?.render(
        <AppProvider>
          <RefreshTrigger />
          <LabPage />
        </AppProvider>,
      );
    });
    await openLateLabStage();
    await settle();

    expect(host.textContent).toContain("34 von 45");
    expect(host.textContent).toContain("45 von 100");
    expect(host.textContent).not.toContain("Status-Aktualisierung verzögert – zeige letzten Stand");

    // Folge-Poll schlägt mit 503 fehl: Kennzahlen bleiben erhalten statt auf 0 / Noch offen zu springen
    failMode = true;
    const btn = host.querySelector('[data-testid="trigger-refresh"]');
    await act(async () => {
      btn?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await settle();

    expect(host.textContent).toContain("34 von 45");
    expect(host.textContent).toContain("45 von 100");
    expect(host.textContent).toContain("Status-Aktualisierung verzögert – zeige letzten Stand");

    // Nächster Poll ist wieder 200 mit aktualisiertem Stand (48 Tage)
    failMode = false;
    updatedN = 48;
    await act(async () => {
      btn?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await settle();

    expect(host.textContent).toContain("34 von 48");
    expect(host.textContent).toContain("48 von 100");
    expect(host.textContent).not.toContain("Status-Aktualisierung verzögert – zeige letzten Stand");

    // Ein erfolgreicher Summary-Poll darf den Fehler einer anderen Ressource
    // nicht löschen; erst deren eigene Wiederherstellung beendet den Hinweis.
    failHeat = true;
    await act(async () => {
      btn?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await settle();
    expect(host.textContent).toContain("Status-Aktualisierung verzögert – zeige letzten Stand");
    failHeat = false;
    await act(async () => {
      btn?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await settle();
    expect(host.textContent).not.toContain("Status-Aktualisierung verzögert – zeige letzten Stand");
  });
});

describe("A21-B5.5 — Replay pausieren und fortsetzen", () => {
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

  const pauseStats = (): StatsSummaryResponse => ({
    generated_at: "2026-12-26T10:00:00Z",
    quality_metrics: { picp_95: 91.5 },
    live_advice: {
      gate_n: 42,
      min_recommendations: 100,
      gate_context: { fuel: "e10", calibration_mode: "raw" },
    },
  });

  function jobs(payload: Record<string, unknown>) {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: payload });
  }

  const buttonWith = (label: string) =>
    Array.from(host?.querySelectorAll("button") ?? []).find((node) =>
      (node.textContent ?? "").includes(label),
    );

  it("zeigt bei laufendem Replay einen aktiven Pause-Knopf statt eines toten Starts", async () => {
    jobs({
      replay: {
        state: "running",
        from_date: "2026-07-01",
        cursor: "2026-08-13",
        done: 44,
        total: 150,
        progress: { phase: "replay_simulate", phase_label: "Tage simulieren", step: 44, total: 150, pct: 30 },
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const pause = buttonWith("Pause");
    expect(pause).not.toBeUndefined();
    expect(pause?.disabled).toBe(false);
    // Kein Startknopf neben dem laufenden Lauf: sonst zwei Wege im gleichen Feld.
    expect(buttonWith("Historie nachrechnen")).toBeUndefined();
  });

  it("fordert die Pause an und sperrt den Knopf bis zum nächsten Schritt", async () => {
    jobs({
      replay: { state: "running", from_date: "2026-07-01", cursor: "2026-08-13", done: 44, total: 150 },
    });
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: "pausing" });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const pause = buttonWith("Pause");
    await act(async () => {
      pause?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(post).toHaveBeenCalledWith("lab/replay/pause", {}, expect.any(AbortSignal));
    expect(host.textContent).toContain("Pause angefordert");
    // Optimistisch: Der Knopf ist zu, der Text nennt den Grund.
    const pending = buttonWith("Pausiert nach aktuellem Schritt");
    expect(pending).not.toBeUndefined();
    expect(pending?.disabled).toBe(true);
  });

  it("schickt bei Doppelklick nur einen Auftrag", async () => {
    jobs({
      replay: { state: "running", from_date: "2026-07-01", cursor: "2026-08-13", done: 44, total: 150 },
    });
    // Antwort kommt nicht zurück: Der Knopf muss trotzdem gesperrt bleiben.
    const post = vi.spyOn(api, "post").mockReturnValue(new Promise(() => {}) as never);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const pause = buttonWith("Pause");
    await act(async () => {
      pause?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      pause?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(post).toHaveBeenCalledTimes(1);
  });

  it("zeigt bei pausiertem Lauf „Fortsetzen“ und den erreichten Stand", async () => {
    jobs({
      replay: {
        state: "paused",
        from_date: "2026-07-01",
        cursor: "2026-08-14",
        done: 45,
        total: 150,
        paused_at: "2026-12-26T09:30:00Z",
        progress: { state: "paused", phase: "replay_simulate", pct: 30 },
      },
    });
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: "resumed" });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("Fortsetzen");
    expect(text).toContain("Pausiert bei 14.08.2026 · Tag 45/150");
    expect(text).toContain("der Stand bleibt nach dem Neuladen erhalten");
    // Ein pausierter Lauf wird fortgesetzt, nicht neu angefangen.
    expect(buttonWith("Historie nachrechnen")).toBeUndefined();

    const resume = buttonWith("Fortsetzen");
    expect(resume?.disabled).toBe(false);
    await act(async () => {
      resume?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(post).toHaveBeenCalledWith("lab/replay/resume", {}, expect.any(AbortSignal));
    expect(host.textContent).toContain("Replay wird ab dem gespeicherten Stand fortgesetzt");
  });

  it("erklärt unterbrochenen Lauf mit Rechnername und gesichertem Stand (QA U2)", async () => {
    jobs({
      replay: {
        state: "interrupted",
        from_date: "2026-07-01",
        cursor: "2026-08-14",
        done: 45,
        total: 150,
        target_worker_id: "w-gone",
        worker_hostname: "DESKTOP-1",
      },
    });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("Der Rechner DESKTOP-1 ist nicht mehr erreichbar");
    expect(text).toContain("gesicherter Stand bei 14.08.2026");
    expect(text).toContain("mit „Fortsetzen“ geht es weiter");
    expect(buttonWith("Fortsetzen")).toBeDefined();
    // Kein stiller Neustart-Knopf neben dem Fortsetzen.
    expect(buttonWith("Historie nachrechnen")).toBeUndefined();
  });

  it("benennt den Leerzustand, wenn kein Worker verbunden ist (QA U1)", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    expect(host.textContent).toContain("Kein Rechen-PC verbunden");
    expect(host.textContent).toContain("läuft lokal");
  });

  it("erklärt, wenn ohne gespeicherten Stand nichts fortzusetzen ist", async () => {
    jobs({
      replay: { state: "paused", cursor: "2026-08-14", done: 45, total: 150 },
    });
    vi.spyOn(api, "post").mockRejectedValue(
      new ApiError("API-Anfrage fehlgeschlagen (409)", 409, "nothing_to_resume"),
    );
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const resume = buttonWith("Fortsetzen");
    await act(async () => {
      resume?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();

    expect(host.textContent).toContain("Kein gespeicherter Stand vorhanden");
  });

  it("benennt einen Halt vor dem ersten Tag ehrlich beim Namen", async () => {
    // Wer sofort nach dem Start pausiert, hat noch keinen Tag gerechnet:
    // ``cursor`` ist dann leer. „Pausiert bei —“ wäre eine Auskunft, die
    // nichts sagt; „vor dem ersten Tag“ sagt, wo der Lauf steht.
    jobs({
      replay: { state: "paused", cursor: null, done: 0, total: 150 },
    });
    const post = vi.spyOn(api, "post").mockResolvedValue({ status: "resumed" });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const text = host.textContent ?? "";
    expect(text).toContain("Pausiert vor dem ersten Tag · Tag 0/150");
    expect(text).not.toContain("Pausiert bei —");
    expect(buttonWith("Historie nachrechnen")).toBeUndefined();

    const resume = buttonWith("Fortsetzen");
    expect(resume?.disabled).toBe(false);
    await act(async () => {
      resume?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await settle();
    expect(post).toHaveBeenCalledWith("lab/replay/resume", {}, expect.any(AbortSignal));
  });

  it("lässt nach einem abgeschlossenen Lauf wieder den Start zu", async () => {
    jobs({ replay: { state: "success", from_date: "2026-07-01", cursor: "2026-11-28" } });
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<LabDiagnosis stats={pauseStats()} />));
    await settle();

    const start = buttonWith("Historie nachrechnen");
    expect(start).not.toBeUndefined();
    expect(start?.disabled).toBe(false);
    // Kein toter Pause-Knopf nach dem Ende.
    expect(buttonWith("Fortsetzen")).toBeUndefined();
    expect(buttonWith("Pause")).toBeUndefined();
  });
});
