// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { HealthResponse, OverviewResponse, Station } from "../api/types";
import { AppProvider } from "../state/AppContext";
import { OverviewPage } from "./overview/OverviewPage";
import { MarketContextCard } from "./overview/MarketContextCard";
import { LabPage } from "./lab/LabPage";
import { SystemPage } from "./system/SystemPage";
import { GlossaryPage } from "./glossary/GlossaryPage";

const stations: Station[] = [
  {
    station_id: "s-1",
    city: "Demostadt",
    name: "Demo-Tank Nord",
    brand: "Demo",
    price: 1.689,
    dist_km: 1.4,
    observed_at: "2026-11-28T10:00:00Z",
    status: "open",
    fresh: true,
    lat: 50.11,
    lon: 8.68,
  },
  {
    station_id: "s-2",
    city: "Demostadt",
    name: "Demo-Tank Süd",
    brand: "Demo",
    price: 1.729,
    dist_km: 2.8,
    observed_at: "2026-11-28T10:00:00Z",
    status: "open",
    fresh: true,
    lat: 50.1,
    lon: 8.67,
  },
];

let root: Root | null = null;
let host: HTMLDivElement | null = null;

/**
 * Labor lädt Tagebuch/Heatmap/Parameterkarte erst nach dem ersten Bildschirm
 * (RAM-/Request-Schutz). In happy-dom wird die Scrollposition gesetzt und das
 * Event ausgelöst, statt die Ladestrategie im Test zu umgehen.
 */
async function openLateLabStage(): Promise<void> {
  Object.defineProperty(window, "scrollY", { configurable: true, value: 900 });
  await act(async () => {
    window.dispatchEvent(new Event("scroll"));
  });
}

async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => window.setTimeout(resolve, 0));
  });
}

describe("Paket 1–5 M3 UI & Payload-Verträge", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });

  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("hält ein unvollständiges Jetzt-Fenster neutral und formatiert Tankmenge und Reichweite", async () => {
    vi.spyOn(api, "get").mockResolvedValue({
      profiles: [{ id: "p1", name: "Pendler", fuel: "e10", liters: 40, tank_capacity_l: 50 }],
      active: "p1",
    });

    const overview: OverviewResponse = {
      generated_at: "2026-11-28T10:00:00Z",
      decide: {
        decision_ready: true,
        blocking_reasons: ["quality_missing"],
        primary: {
          action: "refuel_now",
          station: { id: "s-1", name: "Demo-Tank Nord", price_now: 1.689, dist_km: 1.4 },
          recommended_window: null,
          expected_saving_eur: 0,
          p_correct: null,
          confidence_badge: "high",
          reason_short: "Tank fast leer — jetzt direkt tanken.",
        },
        alternatives_nearby: [],
        valid_until: new Date(Date.now() + 60 * 60_000).toISOString(),
        quantity: { used_liters: 38.5 },
        tank: { tank_percent: 23, tank_capacity_l: 50, range_km: 145, blocks_wait: true },
      },
      stats_summary: {},
      episodes: { count: 0, episodes: [] },
      day: { points: [{ timestamp: "2026-11-28T09:00:00Z", price: 1.719 }] },
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(
        <AppProvider>
          <OverviewPage
            data={{
              overview,
              health: null,
              loading: false,
              offline: false,
              error: null,
            }}
            stations={stations}
            navigate={vi.fn()}
          />
          <MarketContextCard overview={overview} stations={stations} />
        </AppProvider>,
      ),
    );
    await settle();

    expect(host.querySelector('.scale-status-banner[data-scale-state="neutral"]')).not.toBeNull();
    expect(host.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host.textContent).toContain("38,5 L");
    expect(host.textContent).toContain("145,0 km");
    expect(host.textContent).toContain("23 %");
    expect(host.textContent).not.toContain("quality_missing");
  });

  it("zeigt bei quality_missing StatusBanner einen verständlichen Hinweis statt Rohcode", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ profiles: [], active: "" });
    const overview: OverviewResponse = {
      generated_at: "2026-11-28T10:00:00Z",
      decide: {
        decision_ready: false,
        blocking_reasons: ["quality_missing"],
        primary: {
          action: "no_advice",
          station: { id: "s-1", name: "Demo-Tank Nord", price_now: 1.689 },
          recommended_window: null,
          expected_saving_eur: null,
          p_correct: null,
          confidence_badge: null,
          reason_short: "",
        },
        alternatives_nearby: [],
        valid_until: null,
      },
      stats_summary: {},
      episodes: { count: 0, episodes: [] },
      day: null,
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(
        <AppProvider>
          <OverviewPage
            data={{ overview, health: null, loading: false, offline: false, error: null }}
            stations={stations}
            navigate={vi.fn()}
          />
        </AppProvider>,
      ),
    );
    await settle();

    const banner = host.querySelector(".scale-status-banner");
    expect(banner?.querySelector('[role="status"]')?.textContent).toBe(
      "Keine Empfehlung · nur Preisvergleich",
    );
    expect(banner?.textContent).toContain("Prognosegüte wird noch aufgebaut");
    expect(banner?.textContent).not.toContain("quality_missing");
  });

  it("bindet in LabPage min_recommendations, backtest.totals.mae_ct, gate_n, delta_ct und deutsches Tagebuch ein", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "profiles") return { profiles: [], active: "" } as T;
      if (path.startsWith("stats/summary")) {
        return {
          backtest: {
            totals: { mae_ct: 2.34, n: 18 },
            law_floor: "2026-11-01T12:00:00Z",
          },
          quality_metrics: { picp_95: 94.2 },
          live_advice: {
            wins: 12,
            losses: 3,
            ties: 1,
            n: 16,
            n_void: 4,
            min_recommendations: 100,
            gate_n: 16,
            brier: 0.145,
            gate_status: "Gate offen (16 / 100)",
            gate_context: {
              fuel: "e10",
              calibration_mode: "empirical",
              decision_contract: "f1_calibrated",
              regime_ref: "stable",
            },
            reliability: [{ bin: "0.7-0.8", pred_mean: 0.74, win_rate: 0.75, n: 8 }],
            void_reason_counts: { no_advice: 7, no_realized_price: 2 },
            void_reason_counts_all: { no_advice: 9 },
            last_settled_at: "2026-11-28T06:10:00Z",
            estimated_days_remaining: 84,
          },
        } as T;
      }
      if (path.startsWith("advice/diary")) {
        return {
          entries: [
            {
              snapshot_id: "snap-1",
              action: "wait",
              outcome: "win",
              price_then: 1.749,
              price_window: 1.699,
              emitted_at: "2026-11-28T08:15:00Z",
              station_name: "Demo-Tank Nord",
            },
          ],
        } as T;
      }
      if (path.startsWith("selection")) {
        return {
          stations: [{ station_id: "s-1", delta_ct: -3.2, delta_ew_ct: -2.7, ci_lo: -4.1, ci_hi: -2.4 }],
        } as T;
      }
      if (path.startsWith("stations")) {
        return { cities: ["Demostadt"], stations } as T;
      }
      if (path.startsWith("forecast")) {
        return {
          model_kind: "ar2_quantile_v2",
          points: [{ timestamp: "2026-11-28T11:00:00Z", q50: 1.71, q025: 1.68, q975: 1.75 }],
        } as T;
      }
      if (path.startsWith("heatmap")) {
        return {
          kind: "level",
          days: ["Mo"],
          hours: [8, 9],
          matrix: [[1.72, 1.7]],
        } as T;
      }
      if (path.startsWith("jobs")) {
        return {
          jobs_enabled: true,
          jobs: {
            settlement: {
              state: "success",
              last_success_at: new Date(Date.now() - 12 * 60000).toISOString(),
            },
            models: {
              state: "success",
              last_success_at: new Date(Date.now() - 300 * 60000).toISOString(),
            },
          },
        } as T;
      }
      return {} as T;
    });

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><LabPage /></AppProvider>));
    await openLateLabStage();
    await settle();

    expect(host.textContent).toContain("16 von 100");
    expect(host.textContent).toContain("2,3 ct/L");
    expect(host.textContent).toContain("0,145");
    expect(host.textContent).toContain("Warten");
    expect(host.textContent).toContain("richtig");
    expect(host.textContent).toContain("ar2_quantile_v2");
    expect(host.textContent).toContain("-3,2 ct/L");
    expect(host.textContent).toContain("-2,7 ct/L");
    expect(host.textContent).toContain("Punktschätzer, kein EW-KI");
    // Diagnose-Karte: Laufzeit, Resttage, PICP-Einordnung, Voids.
    expect(host.textContent).toContain("Freigabe-Stufe, Stichprobe & Aktionen");
    expect(host.textContent).toContain("Letzter erfolgreicher Lauf: vor 12 min");
    expect(host.textContent).toContain("16 / 100 Empfehlungen gezählt");
    expect(host.textContent).toContain("~84 Tage");
    expect(host.textContent).toContain("PICP 94,2 %");
    expect(host.textContent).toContain("no_advice");
    expect(host.textContent).toContain("no_realized_price");
    // Anker für die Deep-Links aus der Übersicht.
    expect(host.querySelector("#lab-status")).not.toBeNull();
    expect(host.querySelector("#lab-calibration")).not.toBeNull();
    expect(host.querySelector("#lab-heatmap")).not.toBeNull();
  });

  it("macht Trefferbilanz und offenen Brier-Skill in Stichprobe und Nachweisen sichtbar", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("profiles")) return { profiles: [], active: "" } as T;
      if (path.startsWith("stats/summary")) {
        return {
          live_advice: {
            gate_n: 115,
            gate_wins: 71,
            min_recommendations: 100,
            release_ready: false,
            gate_skill_ok: false,
            gate_skill_diff: -0.01,
            gate_skill_diff_ci: [-0.05, 0.17],
            gate_reliability_ok: true,
            gate_bias_ok: true,
            provenance_complete: true,
            gate_status: "Gate offen (115 / 100)",
          },
        } as T;
      }
      return {} as T;
    });

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><LabPage /></AppProvider>));
    await settle();

    const sampleTile = Array.from(host.querySelectorAll(".m3-stat-tile"))
      .find((tile) => tile.querySelector(".m3-stat-label")?.textContent === "Stichprobe");
    const balanceSummary = host.querySelector(".lab-balance-summary")?.textContent ?? "";
    expect(sampleTile?.textContent).toContain("115 von 100");
    expect(sampleTile?.textContent).toContain("Prüfung offen");
    expect(sampleTile?.textContent).toContain(
      "Stichprobe erreicht. Brier-Skill noch nicht nachgewiesen (Intervall enthält 0).",
    );
    expect(balanceSummary).toContain("71 von 115");
    expect(balanceSummary).toContain("61,7 %");
    // Der offene Punkt steht **einmal** (Banner); den Grund tragen Kachel und Zeile.
    expect(host.textContent).toContain("Offen: Brier-Skill");
    expect(host.textContent).not.toContain("Offen: Brier-Skill (Intervall enthält 0).");
    expect(host.textContent).not.toContain("Mindeststichprobe für verlässliche Empfehlungen erreicht");
  });

  it("rendert SystemPage im M3-Design mit echten Health-Feldern", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ profiles: [], active: "" });
    const health: HealthResponse = {
      version: "0.80.0",
      commit: "abc1234",
      station_count: 18,
      collector: { available: true, last_poll_at: "2026-11-28T10:00:00Z" },
      models: { count: 12, published_at: "2026-11-28T09:00:00Z" },
      backup: { configured: true, count: 4, verified: true, newest_at: "2026-11-28T03:00:00Z" },
      jobs: { collector_poll: { state: "ok" } },
      alarms: [{ code: "regime_watch", severity: "warn", message: "Preisregime im Blick" }],
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(<AppProvider><SystemPage health={health} stations={stations} /></AppProvider>),
    );
    await settle();

    expect(host.textContent).toContain("0.80.0");
    expect(host.textContent).toContain("Verifiziert");
    expect(host.textContent).toContain("18");
    expect(host.textContent).toContain("12");
    expect(host.textContent).toContain("Preisregime im Blick");
    expect(host.querySelector('[role="tablist"][aria-label="System"]')).not.toBeNull();
  });

  it("rendert GlossaryPage mit M3Card, Tabelle, Suche und aufklappbaren Details", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<GlossaryPage />));
    await settle();

    expect(host.querySelector(".table-scroll")).not.toBeNull();
    expect(host.querySelector("details.glossary-details .glossary-long")).not.toBeNull();
    expect(host.textContent).toContain("12-Uhr-Regel");
    expect(host.textContent).toContain("Güte-Gate");
  });

  it("zeigt vorläufige Metriken, Resttage bis Gate und Stationsauswahl im Labor (Paket 3)", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "profiles") return { profiles: [], active: "" } as T;
      if (path.startsWith("stats/summary")) {
        return {
          backtest: { totals: { mae_ct: 1.85, n: 8, provisional: true } },
          quality_metrics: { picp_95: 92.0, brier_score: 0.162, mae_ct: 1.85, provisional: true },
          live_advice: {
            wins: 6,
            losses: 2,
            ties: 0,
            n: 8,
            n_void: 1,
            min_recommendations: 100,
            gate_n: 8,
            gate_wins: 6,
            brier_score: 0.162,
            provisional: true,
            estimated_days_remaining: 14,
            gate_status: "provisional",
            reliability: [],
          },
          estimated_days_remaining: 14,
        } as T;
      }
      if (path.startsWith("advice/diary")) return { entries: [] } as T;
      if (path.startsWith("selection")) return { stations: [] } as T;
      if (path.startsWith("stations")) return { cities: ["Demostadt"], stations } as T;
      if (path.startsWith("forecast")) return { model_kind: "profile_ar2", points: [] } as T;
      if (path.startsWith("heatmap")) return { kind: "level", days: [], hours: [], matrix: [] } as T;
      return {} as T;
    });

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><LabPage /></AppProvider>));
    await settle();

    expect(host.textContent).toContain("vorläufig");
    expect(host.textContent).toContain("0,162");
    expect(host.textContent).toContain("1,9 ct/L");
    expect(host.textContent).toContain("8 / 100");
    expect(host.textContent).toContain("6 von 8");
    expect(host.textContent).toContain("Hochrechnung: ~14 Tage");
    expect(host.querySelector('select[aria-label="Station für Prognose wählen"]')).not.toBeNull();
  });

  it("hochrechnung ohne belastbare Tagesrate bleibt neutral ohne irreführende Tageszahl (Phase 1)", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "profiles") return { profiles: [], active: "" } as T;
      if (path.startsWith("stats/summary")) {
        return {
          backtest: { totals: { mae_ct: 1.85, n: 8, provisional: true } },
          quality_metrics: { picp_95: 92.0, brier_score: 0.162, mae_ct: 1.85, provisional: true },
          live_advice: {
            wins: 6,
            losses: 2,
            ties: 0,
            n: 8,
            n_void: 1,
            min_recommendations: 100,
            gate_n: 8,
            brier_score: 0.162,
            provisional: true,
            gate_status: "provisional",
            reliability: [],
          },
        } as T;
      }
      if (path.startsWith("advice/diary")) return { entries: [] } as T;
      if (path.startsWith("selection")) return { stations: [] } as T;
      if (path.startsWith("stations")) return { cities: ["Demostadt"], stations } as T;
      if (path.startsWith("forecast")) return { model_kind: "profile_ar2", points: [] } as T;
      if (path.startsWith("heatmap")) return { kind: "level", days: [], hours: [], matrix: [] } as T;
      return {} as T;
    });

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><LabPage /></AppProvider>));
    await settle();

    expect(host.textContent).toContain("8 / 100");
    expect(host.textContent).not.toContain("Freigabe in");
    expect(host.textContent).toContain("Keine belastbare Tagesprognose");
  });

  it("lädt /api/v1/jobs im System-Tab, zeigt Fortschritt/Logs und startet Jobs via POST (Paket 4)", async () => {
    const getSpy = vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "profiles") return { profiles: [], active: "" } as T;
      if (path.startsWith("jobs")) {
        return {
          jobs_enabled: true,
          gui_job_start: true,
          jobs: {
            models: {
              state: "running",
              last_status: "running",
              progress_pct: 55,
              current_step: "Modelle fitten (5/9)",
              logs: ["2026-11-29T10:00:00Z models: [55 %] Modelle fitten 5/9"],
            },
            selection: {
              state: "success",
              last_status: "success",
              progress_pct: 100,
              logs: [],
            },
          },
        } as T;
      }
      return {} as T;
    });
    const postSpy = vi.spyOn(api, "post").mockResolvedValue({ status: "queued", job: "selection" });

    const health: HealthResponse = {
      version: "0.80.0",
      station_count: 2,
      collector: { available: true },
      models: { count: 2 },
      jobs: {},
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(<AppProvider><SystemPage health={health} stations={stations} /></AppProvider>),
    );
    await settle();

    expect(getSpy).toHaveBeenCalledWith("jobs?lines=100", expect.anything());
    expect(host.textContent).toContain("Modelle fitten (5/9)");
    expect(host.textContent).toContain("Logs (1)");

    const startButtons = Array.from(host.querySelectorAll("button")).filter(
      (btn) => btn.textContent?.trim() === "Starten",
    );
    expect(startButtons.length).toBeGreaterThanOrEqual(1);
    await act(async () => {
      startButtons[0].dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await settle();
    expect(postSpy).toHaveBeenCalledWith("jobs/run", { job: "selection" });
  });

  it("zeigt einen pausierten Lauf im System-Tab als „wartet“, nicht als Leerlauf", async () => {
    // ``paused``/``pausing`` sind weder Erfolg noch Fehler noch Leerlauf: Der
    // Lauf wartet auf den Menschen. Vorher fielen beide Stufen auf „neutral“
    // durch und sahen aus wie ein Job, der nie lief.
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "profiles") return { profiles: [], active: "" } as T;
      if (path.startsWith("jobs")) {
        return {
          jobs_enabled: true,
          gui_job_start: true,
          jobs: {
            replay: {
              state: "paused",
              last_status: "paused",
              progress_pct: 30,
              cursor: "2026-08-14",
              logs: [],
            },
          },
        } as T;
      }
      return {} as T;
    });

    const health: HealthResponse = {
      version: "0.93.1",
      station_count: 2,
      collector: { available: true },
      models: { count: 2 },
      jobs: {},
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () =>
      root?.render(<AppProvider><SystemPage health={health} stations={stations} /></AppProvider>),
    );
    await settle();

    const chips = Array.from(host.querySelectorAll(".m3-chip"));
    const pausedChip = chips.find((chip) => chip.textContent?.trim() === "paused");
    expect(pausedChip).toBeTruthy();
    expect(pausedChip?.className).toContain("m3-chip-wait");
    // Kein Start-Knopf für den Replay-Job — der läuft im Labor-Tab weiter.
    expect(host.textContent).not.toContain("Läuft …");
  });
});

// UI-Cleanup: Banner, drei Kacheln, zusammengelegte Abschnitte. Geprüft wird
// die Struktur (eine Zeile Status, Klartext, Technik nur eingeklappt) — nicht
// die Zahlen, die die vorigen Tests bereits je Fall abdecken.
describe("Lab-UI-Cleanup — Banner, Kacheln und Abschnitte", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterEach(() => {
    root?.unmount();
    root = null;
    host?.remove();
    host = null;
    window.location.hash = "";
    vi.restoreAllMocks();
  });

  function mockRichLabStats() {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path === "profiles") return { profiles: [], active: "" } as T;
      if (path.startsWith("stats/summary")) {
        return {
          quality_metrics: { picp_95: 93.2 },
          live_advice: {
            n: 45,
            wins: 34,
            losses: 9,
            ties: 2,
            n_void: 1,
            gate_n: 45,
            gate_wins: 34,
            gate_n_live: 12,
            gate_n_replay: 33,
            min_recommendations: 100,
            brier_score: 0.142,
            gate_skill_diff: 0.03,
            gate_skill_diff_ci: [0.01, 0.06],
            gate_ref_base: 0.155,
            release_ready: true,
            calibrated_early: true,
            gate_stage: "calibrated_early",
            gate_context: {
              fuel: "e10",
              calibration_mode: "pit_24h",
              model_contract: "ar2_quantile_v2+decision_probability=platt_logistic",
              decision_contract: "decision-v2-sliding-60m",
            },
          },
        } as T;
      }
      if (path.startsWith("advice/diary")) return { entries: [] } as T;
      if (path.startsWith("selection")) return { stations: [] } as T;
      if (path.startsWith("stations")) return { cities: ["Demostadt"], stations: [] } as T;
      if (path.startsWith("jobs")) return { jobs_enabled: true, jobs: {} } as T;
      return { points: [] } as T;
    });
  }

  async function renderLab(): Promise<void> {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><LabPage /></AppProvider>));
    await settle();
  }

  it("zeigt Stufe und Wahrscheinlichkeit getrennt im Banner, Klartext statt Dev-Kürzel", async () => {
    mockRichLabStats();
    await renderLab();

    const banner = host?.querySelector(".lab-status-banner")?.textContent ?? "";
    // Freigabe-Stufe ohne Zähler — der Stand steht im Stichproben-Tile.
    expect(banner).toContain("Freigabe-Stufe: Vorläufig");
    expect(banner).not.toContain("n=45");
    // Ereignis-P getrennt von der Stufe, ohne Code-Suffix: zwei verschiedene
    // `raw` stehen nicht mehr unbeschriftet nebeneinander.
    expect(banner).toContain("Ereignis-P: kalibriert (Platt)");
    expect(banner).not.toContain("platt_logistic");
    expect(banner).toContain("Offen:");
    // Die Alt-Schreibweise ist komplett verschwunden — auch im Technik-Bereich.
    expect(host?.textContent).not.toContain("raw — unkalibriert");
    expect(host?.textContent).not.toContain("Void = nicht bewertbar");
    // Dev-Kürzel dürfen nur im eingeklappten Technik-Bereich stehen.
    const technical = host?.querySelector("details.lab-technical-details");
    expect(technical?.open).toBe(false);
    // Entwickler-Jargon ist durch Klartext ersetzt — der Bezeichner selbst
    // steht nirgends mehr im DOM.
    expect(technical?.textContent).toContain("Entscheidungsstunde");
    expect(host?.textContent).not.toContain("TANKAPP_DECISION_HOUR");
    expect(host?.textContent).not.toContain("delta_hat");
    // Betriebsdetails (Laufzeiten, Rechner-Einrichtung) liegen im Technik-Bereich.
    expect(technical?.textContent).toContain("Letzte Abrechnung");
    expect(technical?.textContent).toContain("Rechner einrichten");
  });

  it("fasst die Kacheln auf drei zusammen und entdoppelt den Zählerstand", async () => {
    mockRichLabStats();
    await renderLab();

    const tiles = Array.from(host?.querySelectorAll(".lab-kpi-row .m3-stat-tile") ?? []);
    expect(tiles).toHaveLength(3);
    const sampleTile = tiles.find((tile) => tile.querySelector(".m3-stat-label")?.textContent === "Stichprobe");
    expect(sampleTile?.textContent).toContain("45 von 100");
    expect(sampleTile?.textContent).toContain("12 live · 33 nachgerechnet");
    // Kein zweites „n / 100“ als Fortschritts-Untertext (früher „Gate 45 / 100“).
    expect(host?.textContent).not.toContain("Gate 45 / 100");
    const brierTile = tiles.find((tile) => tile.querySelector(".m3-stat-label")?.textContent === "Brier-Score");
    expect(brierTile?.textContent).toContain("Δ 0,03 vs. Basis");
    expect(brierTile?.textContent).toContain("Basis (Vergleichsmodell): 0,155");
    const picpTile = tiles.find((tile) => tile.querySelector(".m3-stat-label")?.textContent === "95-%-Band (PICP)");
    expect(picpTile?.textContent).toContain("93,2 %");
    // MAE ist aus den Kacheln gewandert, bleibt aber im Labor sichtbar (Technik).
    expect(host?.querySelector("details.lab-technical-details")?.textContent).toContain("Mittlerer Preisfehler (MAE)");
  });

  it("zeigt den Verlauf als eigenen Abschnitt und klappt nur die Technik zu", async () => {
    mockRichLabStats();
    window.location.hash = "#lab-modelhistory";
    await renderLab();

    // Verlauf & Modellvergleich: eigener Abschnitt, nicht der Technik-Bereich.
    const history = host?.querySelector("#lab-secondary");
    expect(history?.textContent).toContain("Prognose-Tagebuch");
    expect(history?.textContent).toContain("Alt gegen Neu gegen Ist");
    expect(host?.querySelector("details.lab-secondary-details")).toBeNull();
    // Genau ein eingeklappter Block: die technischen Details.
    expect(host?.querySelectorAll("details.lab-technical-details")).toHaveLength(1);
    expect(host?.querySelector("details.lab-technical-details")?.open).toBe(false);

    // Deep-Link auf ein Chart lässt die Technik geschlossen.
    window.location.hash = "";
    host?.remove();
    root?.unmount();
    window.location.hash = "#lab-calibration";
    await renderLab();
    expect(host?.querySelector("#lab-calibration")).not.toBeNull();
    expect(host?.querySelector("details.lab-technical-details")?.open).toBe(false);
    window.location.hash = "";
  });

  it("zieht die Freigabe-Checkliste über die Charts", async () => {
    mockRichLabStats();
    await renderLab();

    const checklist = host?.querySelector("#lab-release-checklist");
    const charts = host?.querySelector(".feature-grid");
    expect(checklist).not.toBeNull();
    expect(charts).not.toBeNull();
    // Reihenfolge: Banner → Kacheln → Nachweise → Charts.
    expect(
      checklist!.compareDocumentPosition(charts!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // Genau ein „Offen:" auf der Seite — im Banner, nicht zusätzlich in der Karte.
    const openLines = (host?.textContent ?? "").split("Offen:").length - 1;
    expect(openLines).toBe(1);
    expect(host?.querySelector(".lab-status-banner")?.textContent).toContain("Offen:");
  });
});
