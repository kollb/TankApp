// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { AppProvider } from "../../state/AppContext";
import { AppShell } from "./AppShell";

const now = Date.now();
const at = (minutesFromNow: number) => new Date(now + minutesFromNow * 60_000).toISOString();

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function settle(): Promise<void> {
  for (let round = 0; round < 4; round += 1) {
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

function mockBackend(decideOverrides: Record<string, unknown> = {}, offline = false) {
  vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
    if (path.startsWith("profiles")) return { profiles: [], active: "" } as T;
    if (offline) throw new Error("Offline");
    if (path.startsWith("health")) {
      return {
        version: "0.91.2",
        generated_at: at(0),
        prices: { fetched_at: at(-1) },
        collector: { available: true, last_poll_at: at(-1) },
      } as T;
    }
    if (path.startsWith("stations")) return { stations: [], cities: ["Frankfurt"] } as T;
    if (path.startsWith("overview")) {
      return {
        generated_at: at(0),
        decide: {
          decision_ready: false,
          blocking_reasons: ["m7_pending"],
          valid_until: at(60),
          primary: {
            action: "no_advice",
            station: { id: "s-1", name: "Nord", city: "Frankfurt", price_now: 1.799 },
            recommended_window: null,
            expected_saving_eur: null,
            p_correct: null,
            confidence_badge: "low",
            reason_short: "",
          },
          alternatives_nearby: [],
          ...decideOverrides,
        },
        stats_summary: {},
        episodes: { count: 0, episodes: [] },
        day: null,
      } as T;
    }
    return {} as T;
  });
}

async function mountShell() {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root?.render(
      <AppProvider>
        <AppShell />
      </AppProvider>,
    );
  });
  await settle();
}

beforeEach(() => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  window.history.replaceState(null, "", "/?tab=glossar");
});

afterEach(() => {
  if (root) act(() => root?.unmount());
  root = null;
  host?.remove();
  host = null;
  vi.restoreAllMocks();
  delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
});

describe("AppShell: dauerhafter ruhiger Freigabe-Status in der Sidebar", () => {
  it("zeigt außerhalb der Übersicht 'Freigabe offen' mit grauem Punkt", async () => {
    mockBackend();
    await mountShell();

    const row = host!.querySelector(".sidebar-release-row")!;
    expect(row.textContent).toBe("Freigabe offen");
    expect(row.classList.contains("is-active")).toBe(false);
    expect(row.querySelector(".status-dot")?.classList.contains("online")).toBe(false);
  });

  it("zeigt 'Freigabe aktiv' mit grünem Punkt nur bei gültiger, nicht abgelaufener Freigabe", async () => {
    mockBackend({
      decision_ready: true,
      blocking_reasons: [],
      valid_until: at(60),
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Nord", city: "Frankfurt", price_now: 1.799 },
        recommended_window: { start: at(60), end: at(120), expected_price: 1.749 },
        expected_saving_eur: 2,
        p_correct: 0.75,
        confidence_badge: "high",
        reason_short: "Günstiger später.",
      },
    });
    await mountShell();

    const row = host!.querySelector(".sidebar-release-row")!;
    expect(row.textContent).toBe("Freigabe aktiv");
    expect(row.classList.contains("is-active")).toBe(true);
    expect(row.querySelector(".status-dot")?.classList.contains("online")).toBe(true);
  });

  it("bleibt bei abgelaufener Freigabe oder offline grau auf 'Freigabe offen'", async () => {
    mockBackend({
      decision_ready: true,
      blocking_reasons: [],
      valid_until: at(-5),
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Nord", city: "Frankfurt", price_now: 1.799 },
        recommended_window: { start: at(60), end: at(120), expected_price: 1.749 },
        expected_saving_eur: 2,
        p_correct: 0.75,
        confidence_badge: "high",
        reason_short: "Günstiger später.",
      },
    });
    await mountShell();

    const row = host!.querySelector(".sidebar-release-row")!;
    expect(row.textContent).toBe("Freigabe offen");
    expect(row.classList.contains("is-active")).toBe(false);
    expect(row.querySelector(".status-dot")?.classList.contains("online")).toBe(false);
  });

  it("bleibt offline grau auf 'Freigabe offen'", async () => {
    mockBackend({}, true);
    await mountShell();

    const row = host!.querySelector(".sidebar-release-row")!;
    expect(row.textContent).toBe("Freigabe offen");
    expect(row.classList.contains("is-active")).toBe(false);
    expect(row.querySelector(".status-dot")?.classList.contains("online")).toBe(false);
  });
});
