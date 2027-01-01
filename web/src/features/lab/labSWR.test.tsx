// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { AppProvider, useAppContext } from "../../state/AppContext";
import { LabDiagnosis } from "./LabDiagnosis";
import { LabPage } from "./LabPage";
import { useLabResource } from "./useLabResource";

/**
 * Das Labor lädt Tagebuch, Heatmap und Diagnose erst, wenn der Nutzer über den
 * ersten Bildschirm hinaus gescrollt hat. In jsdom gibt es kein echtes
 * Scrollen, deshalb wird die Position gesetzt und das Event ausgelöst — genau
 * der Weg, den `useLabStage` beobachtet.
 */
function openLateLabStage() {
  Object.defineProperty(window, "scrollY", { configurable: true, value: 900 });
  window.dispatchEvent(new Event("scroll"));
}

function resetLateLabStage() {
  Object.defineProperty(window, "scrollY", { configurable: true, value: 0 });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

let root: Root;
let host: HTMLDivElement;
async function flush() { await act(async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); }); }
async function tick(ms: number) { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); }

beforeEach(() => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  vi.useFakeTimers();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});
afterEach(() => {
  resetLateLabStage();
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
  delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
});

describe("Lab scoped revalidation", () => {
  it("polls refreshing responses after five seconds and returns to the normal interval", async () => {
    const get = vi.spyOn(api, "get").mockResolvedValueOnce({ matrix: [], refreshing: true }).mockResolvedValue({ matrix: [[1]], refreshing: false });
    function View() { const r = useLabResource<{ matrix: number[][]; refreshing: boolean }>("heatmap", "0", 60_000); return <div>{JSON.stringify(r.data)}</div>; }
    await act(async () => root.render(<View />));
    await flush();
    expect(host.textContent).toContain('"refreshing":true');
    await tick(4_999);
    expect(get).toHaveBeenCalledTimes(1);
    await tick(1);
    expect(get).toHaveBeenCalledTimes(2);
    expect(host.textContent).toContain('"refreshing":false');
    await tick(5_000);
    expect(get).toHaveBeenCalledTimes(2);
  });
  it("hides old scope immediately, ignores aborted responses, retries failure and retains an empty successful value", async () => {
    const firstB = deferred<unknown>();
    let bCalls = 0;
    vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      if (path === "a") return Promise.resolve({ values: [45] } as T);
      bCalls++;
      if (bCalls === 1) return firstB.promise as Promise<T>;
      if (bCalls === 2 || bCalls === 4) return Promise.reject(new Error("503"));
      return Promise.resolve({ values: [] } as T);
    });
    function View({ path, refresh }: { path: string; refresh: string }) {
      const r = useLabResource<{ values: number[] }>(path, refresh, 5000);
      return <div>{JSON.stringify({ data: r.data, error: !!r.error, stale: r.stale })}</div>;
    }
    await act(async () => root.render(<View path="a" refresh="0" />));
    await flush();
    expect(host.textContent).toContain("45");
    await act(async () => root.render(<View path="b" refresh="0" />));
    expect(host.textContent).not.toContain("45");
    await act(async () => root.render(<View path="b" refresh="1" />));
    await flush();
    expect(host.textContent).toContain('"data":null,"error":true,"stale":false');
    await act(async () => firstB.resolve({ values: [99] }));
    expect(host.textContent).not.toContain("99");
    await tick(5000);
    expect(host.textContent).toContain('"values":[]');
    expect(host.textContent).toContain('"error":false');
    await tick(5000);
    expect(host.textContent).toContain('"values":[]');
    expect(host.textContent).toContain('"stale":true');
    await tick(5000);
    expect(host.textContent).toContain('"stale":false');
  });

  it("times out a hung request and retries without overlapping periodic requests", async () => {
    const hung = deferred<unknown>();
    const get = vi.spyOn(api, "get").mockImplementationOnce(() => hung.promise as Promise<never>).mockResolvedValue({ value: 7 });
    function View() { const r = useLabResource<{ value: number }>("a", "0", 5000); return <div>{r.data?.value ?? (r.error ? "error" : "loading")}</div>; }
    await act(async () => root.render(<View />));
    await tick(15000);
    expect(get).toHaveBeenCalledTimes(1);
    await tick(5000);
    expect(host.textContent).toBe("error");
    await tick(5000);
    expect(host.textContent).toBe("7");
    await act(async () => hung.resolve({ value: 999 }));
    expect(host.textContent).toBe("7");
  });

  it("keeps forecast and series success scopes independent and rejects malformed series", async () => {
    let round = 0;
    vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      if (path === "forecast/a") return Promise.resolve({ points: [11] } as T);
      if (path === "series/a") return Promise.resolve({ points: [22] } as T);
      if (path === "forecast/b") return Promise.resolve({ points: [33] } as T);
      round++;
      if (round === 1) return Promise.reject(new Error("503"));
      if (round === 2) return Promise.resolve({ points: [44] } as T);
      return Promise.resolve({ points: null } as T);
    });
    const valid = (value: { points: unknown }) => Array.isArray(value.points);
    function View({ scope }: { scope: string }) {
      const f = useLabResource<{ points: unknown }>(`forecast/${scope}`, "0", 5000, valid);
      const h = useLabResource<{ points: unknown }>(`series/${scope}`, "0", 5000, valid);
      return <div>{JSON.stringify([f, h])}</div>;
    }
    await act(async () => root.render(<View scope="a" />));
    await flush();
    expect(host.textContent).toContain("22");
    await act(async () => root.render(<View scope="b" />));
    await flush();
    expect(host.textContent).toContain("33");
    expect(host.textContent).not.toContain("22");
    expect(host.textContent).toContain('"data":null');
    await tick(5000);
    expect(host.textContent).toContain("44");
    await tick(5000);
    expect(host.textContent).toContain("44");
    expect(host.textContent).toContain('"stale":true');
  });

  it("does not show E10 stats or request old station details under a new fuel after aborted refresh", async () => {
    const pending = deferred<unknown>();
    let dieselStats = 0;
    const get = vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      if (path.startsWith("profiles")) return Promise.resolve({ profiles: [], active: null } as T);
      if (path.startsWith("jobs")) return Promise.resolve({ jobs_enabled: true, jobs: {} } as T);
      if (path.startsWith("stats/summary")) {
        if (!path.includes("diesel")) return Promise.resolve({ live_advice: { gate_n: 45 } } as T);
        dieselStats++;
        return dieselStats === 1 ? pending.promise as Promise<T> : Promise.reject(new Error("503"));
      }
      if (path.startsWith("stations")) return Promise.resolve({ stations: path.includes("diesel") ? [] : [{ station_id: "old", city: "Oldcity", fresh: true }], cities: [] } as T);
      if (path.startsWith("selection")) return Promise.resolve({ stations: [] } as T);
      if (path.startsWith("advice/diary")) return Promise.resolve({ entries: [] } as T);
      if (path.startsWith("heatmap")) return Promise.resolve({ matrix: [] } as T);
      return Promise.resolve({ points: [] } as T);
    });
    function Controls() { const { setFuel, refresh } = useAppContext(); return <><button onClick={() => setFuel("diesel")}>Diesel</button><button onClick={refresh}>Refresh</button></>; }
    await act(async () => root.render(<AppProvider><Controls /><LabPage /></AppProvider>));
    await flush();
    expect(host.textContent).toContain("45 von 100");
    await act(async () => host.querySelector("button")?.click());
    expect(host.textContent).not.toContain("45 von 100");
    await act(async () => host.querySelectorAll("button")[1].click());
    await flush();
    await act(async () => pending.resolve({ live_advice: { gate_n: 99 } }));
    expect(host.textContent).not.toContain("45 von 100");
    expect(host.textContent).not.toContain("99 / 100");
    expect(get.mock.calls.some(([path]) => /^(forecast|series|heatmap)/.test(path) && path.includes("diesel") && (path.includes("old") || path.includes("Oldcity")))).toBe(false);
  });
  it("hides prior diary, station forecast and heat mode while new scopes load and fail", async () => {
    const wait = deferred<never>();
    vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      if (path.startsWith("profiles")) return Promise.resolve({ profiles: [], active: null } as T);
      if (path.startsWith("jobs")) return Promise.resolve({ jobs: {} } as T);
      if (path.startsWith("stats")) return Promise.resolve({} as T);
      if (path.startsWith("selection")) return Promise.resolve({ stations: [] } as T);
      if (path.startsWith("stations")) return Promise.resolve({ cities: ["Town"], stations: [{ station_id: "one", city: "Town", name: "One", fresh: true }, { station_id: "two", city: "Town", name: "Two" }] } as T);
      if (path.startsWith("advice/diary")) return path.includes("outcome=win") ? wait.promise : Promise.resolve({ entries: [{ action: "DIARY_OLD", outcome: "win" }] } as T);
      if (path.startsWith("forecast")) return path.includes("station_id=two") ? wait.promise : Promise.resolve({ points: [], station_name: "FORECAST_OLD" } as T);
      if (path.startsWith("series")) return Promise.resolve({ points: [] } as T);
      if (path.startsWith("heatmap")) return path.includes("probability") ? wait.promise : Promise.resolve({ matrix: [], detail: "HEAT_OLD" } as T);
      return Promise.resolve({} as T);
    });
    await act(async () => root.render(<AppProvider><LabPage /></AppProvider>));
    await act(async () => openLateLabStage());
    await flush();
    expect(host.textContent).toContain("DIARY_OLD");
    expect(host.textContent).toContain("FORECAST_OLD");
    expect(host.textContent).toContain("HEAT_OLD");
    const filter = host.querySelector('[aria-label="Ergebnis filtern"]')!;
    const win = Array.from(filter.querySelectorAll("button")).find((b) => b.textContent === "Richtig")!;
    await act(async () => win.click());
    expect(host.textContent).not.toContain("DIARY_OLD");
    const select = host.querySelector('select[aria-label="Station für Prognose wählen"]') as HTMLSelectElement;
    await act(async () => { select.value = "two"; select.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(host.textContent).not.toContain("FORECAST_OLD");
    const heat = host.querySelector('[aria-label="Heatmap-Modus wählen"]')!;
    const probability = Array.from(heat.querySelectorAll("button")).find((b) => b.textContent?.includes("Günstig-Chance"))!;
    await act(async () => probability.click());
    expect(host.textContent).not.toContain("HEAT_OLD");
    await act(async () => wait.reject(new Error("503")));
    await flush();
    expect(host.textContent).not.toContain("DIARY_OLD");
    expect(host.textContent).not.toContain("FORECAST_OLD");
    expect(host.textContent).not.toContain("HEAT_OLD");
    expect(host.querySelector('[role="alert"]')).toBeNull();
  });

});

describe("Job polling ordering", () => {
  it("explains both stale and unavailable resources without an alert", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ jobs_enabled: true, jobs: {} });
    await act(async () => root.render(<LabDiagnosis stats={null} stale unavailable />));
    await flush();
    const status = host.querySelector('[role="status"]');
    expect(status?.textContent).toContain("zeige letzten Stand");
    expect(status?.textContent).toContain("nicht verfügbar");
    expect(host.querySelector('[role="alert"]')).toBeNull();
  });

  it("replay invalidates an older poll, ignores its late result and detects fast completion", async () => {
    const oldPoll = deferred<unknown>();
    let calls = 0;
    vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      // Der Worker-Poll (lab/workers) ist ein zweiter, ruhiger Kanal und
      // zählt für die Jobs-Reihenfolge dieses Tests nicht mit.
      if (path.includes("workers")) return Promise.resolve({ workers: [] } as T);
      calls++;
      if (calls === 1) return Promise.resolve({ jobs_enabled: true, jobs: {} } as T);
      if (calls === 2) return oldPoll.promise as Promise<T>;
      return Promise.resolve({ jobs_enabled: true, jobs: { replay: { state: "success", current_step: "NEU" } } } as T);
    });
    vi.spyOn(api, "post").mockResolvedValue({});
    const complete = vi.fn();
    await act(async () => root.render(<LabDiagnosis stats={null} pollingInterval={5000} onJobComplete={complete} />));
    await flush();
    await tick(5000);
    expect(calls).toBe(2);
    const button = Array.from(host.querySelectorAll("button")).find((el) => el.textContent?.includes("Historie nachrechnen"))!;
    await act(async () => button.click());
    await flush();
    expect(calls).toBe(3);
    expect(complete).toHaveBeenCalledTimes(1);
    await act(async () => oldPoll.resolve({ jobs_enabled: true, jobs: { replay: { state: "running", current_step: "ALT" } } }));
    expect(host.textContent).not.toContain("ALT");
    expect(complete).toHaveBeenCalledTimes(1);
  });

  it("retries an initial idle error and aborts in-flight work on unmount", async () => {
    const pending = deferred<unknown>();
    let jobCalls = 0;
    const get = vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      if (path.includes("workers")) return Promise.resolve({ workers: [] } as T);
      jobCalls++;
      if (jobCalls === 1) return Promise.reject(new Error("503"));
      if (jobCalls === 2) return Promise.resolve({ jobs_enabled: true, jobs: {} } as T);
      return pending.promise as Promise<T>;
    });
    const complete = vi.fn();
    await act(async () => root.render(<LabDiagnosis stats={null} pollingInterval={5000} onJobComplete={complete} />));
    await flush();
    expect(host.textContent).toContain("Jobs nicht lesbar");
    await tick(5000);
    expect(host.textContent).not.toContain("Jobs nicht lesbar");
    await tick(5000);
    const jobsSignalCalls = get.mock.calls.filter(([path]) => String(path).includes("jobs"));
    const signal = jobsSignalCalls[2][1] as AbortSignal;
    act(() => root.unmount());
    expect(signal.aborted).toBe(true);
    await act(async () => pending.resolve({ jobs: { replay: { state: "running" } } }));
    expect(complete).not.toHaveBeenCalled();
    root = createRoot(host);
  });
});

describe("Polling bei verstecktem Tab", () => {
  it("fordert im Hintergrund nichts an und lädt beim Zurückkehren sofort", async () => {
    const paths: string[] = [];
    vi.spyOn(api, "get").mockImplementation(<T,>(path: string) => {
      paths.push(path);
      return Promise.resolve({ stations: [], cities: [] } as T);
    });
    function Harness() {
      const { data } = useLabResource<{ stations: unknown[] }>(
        "stations?fuel=e10",
        "0",
        5000,
      );
      return <span data-testid="state">{data ? "geladen" : "leer"}</span>;
    }
    await act(async () => root.render(<Harness />));
    await flush();
    expect(paths).toHaveLength(1);

    // Tab wird versteckt: der nächste Takt darf keinen Request auslösen.
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
    await tick(5000);
    await tick(5000);
    expect(paths).toHaveLength(1);

    // Zurück im Vordergrund: sofort laden, nicht erst nach dem Intervall.
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await flush();
    expect(paths).toHaveLength(2);
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
  });
});
