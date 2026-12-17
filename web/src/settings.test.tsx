// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./api/client";
import type { Fuel, VehicleProfile } from "./api/types";
import { SettingsPage } from "./features/settings/SettingsPage";
import { AppProvider } from "./state/AppContext";

const profiles: VehicleProfile[] = [
  {
    id: "commuter",
    name: "Pendler",
    fuel: "e5",
    liters: 40,
    consumption: 7,
    time_value_eur_h: 0,
    speed_kmh: 45,
    detour_mode: "onroute",
    tank_capacity_l: 50,
  },
  {
    id: "diesel-car",
    name: "Diesel-Fahrzeug",
    fuel: "diesel",
    liters: 45,
    consumption: 6,
    time_value_eur_h: 12,
    speed_kmh: 50,
    detour_mode: "dedicated",
    tank_capacity_l: 62,
  },
];

let activeProfileId = "commuter";
let root: Root | null = null;
let host: HTMLDivElement | null = null;

function responseFor<T>(path: string): T {
  if (path === "profiles") return { profiles, active: activeProfileId } as T;
  if (path.startsWith("stations?")) {
    const fuel = new URLSearchParams(path.split("?")[1]).get("fuel") as Fuel;
    return {
      generated_at: "2026-11-28T10:00:00Z",
      fuel,
      cities: ["Frankfurt"],
      stations: [{
        station_id: "station-1",
        city: "Frankfurt",
        name: "Test-Tankstelle",
        fuel,
        price: 1.72,
        observed_at: "2026-11-28T10:00:00Z",
        status: "open",
        fresh: true,
      }],
    } as T;
  }
  return {} as T;
}

async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => window.setTimeout(resolve, 0));
  });
}

function clickTab(name: string): void {
  const tab = [...(host?.querySelectorAll<HTMLElement>('[role="tab"]') ?? [])]
    .find((item) => item.textContent?.trim() === name);
  if (!tab) throw new Error(`Tab „${name}“ nicht gefunden`);
  tab.click();
}

function setInputValue(input: HTMLInputElement, value: string): void {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  if (!setter) throw new Error("Native input value setter is unavailable");
  setter.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("Einstellungen der aktuellen Feature-Shell", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });

  beforeEach(() => {
    localStorage.clear();
    activeProfileId = "commuter";
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => responseFor<T>(path));
    vi.spyOn(api, "post").mockImplementation(async (path: string) => {
      const match = path.match(/^profiles\/([^/]+)\/activate$/);
      if (match) activeProfileId = decodeURIComponent(match[1]);
      return undefined as never;
    });
    vi.spyOn(api, "put").mockImplementation(async () => undefined as never);
  });

  afterEach(async () => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("bietet Fahrzeug & Tank und Profile als Einstellungen-Bereiche und stellt den Tankstand ehrlich als Unbekannt dar", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><SettingsPage /></AppProvider>));
    await settle();

    expect(host.textContent).toContain("Fahrzeug & Tank");
    expect(host.textContent).toContain("Tankstand wird nur auf diesem Gerät gespeichert.");
    expect(host.querySelector('[role="tablist"][aria-label="Einstellungen"]')).not.toBeNull();
    expect([...host.querySelectorAll('[role="tab"]')].map((item) => item.textContent?.trim()))
      .toEqual(["Fahrzeug & Tank", "Profile"]);
    expect(host.textContent).toContain("Unbekannt");
    // Kein 50-%-Slider als scheinbarer Messwert ohne gespeicherten Wert.
    expect(host.querySelector('input[type="range"]')).toBeNull();
    expect(host.textContent).toContain("50 L");
    expect(api.get.mock.calls.some(([path]) => path === "profiles")).toBe(true);
  });

  it("speichert einen eingegebenen Tankstand lokal auf diesem Gerät", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><SettingsPage /></AppProvider>));
    await settle();

    const input = host.querySelector<HTMLInputElement>('input[type="number"]');
    expect(input).not.toBeNull();
    await act(async () => setInputValue(input!, "64"));
    const form = input!.closest("form");
    expect(form).not.toBeNull();
    await act(async () => {
      form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
    await settle();

    expect(localStorage.getItem("tankapp.tank.percent")).toBe("64");
    const slider = host.querySelector<HTMLInputElement>('input[type="range"]');
    expect(slider).not.toBeNull();
    expect(slider!.value).toBe("64");
    expect(host.textContent).toContain("64%");
    expect(host.textContent).not.toContain("Unbekannt");
  });

  it("zeigt einen gespeicherten Tankstand als Slider statt als Unbekannt", async () => {
    localStorage.setItem("tankapp.tank.percent", "42");
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><SettingsPage /></AppProvider>));
    await settle();

    expect(host.textContent).toContain("42%");
    expect(host.querySelector('input[type="range"]')).not.toBeNull();
  });

  it("schreibt Profiländerungen über die sichtbare Bearbeitungsmaske", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><SettingsPage /></AppProvider>));
    await settle();
    await act(async () => clickTab("Profile"));

    const form = host.querySelector<HTMLFormElement>("form.form-grid");
    const name = form?.querySelector<HTMLInputElement>("input");
    expect(form).not.toBeNull();
    expect(name?.value).toBe("Pendler");
    await act(async () => setInputValue(name!, "Pendler Plus"));
    await act(async () => {
      form!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
    await settle();

    expect(api.put).toHaveBeenCalledWith("profiles/commuter", { name: "Pendler Plus" });
    expect(host.querySelector('[role="status"]')?.textContent).toContain("Profil gespeichert.");
  });

  it("aktiviert ein Profil und aktualisiert den lokalen Fahrzeugkontext", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(<AppProvider><SettingsPage /></AppProvider>));
    await settle();

    await act(async () => clickTab("Profile"));
    const select = host.querySelector<HTMLSelectElement>("select");
    expect(select).not.toBeNull();
    await act(async () => {
      select!.value = "diesel-car";
      select!.dispatchEvent(new Event("change", { bubbles: true }));
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
    await settle();

    expect(api.post).toHaveBeenCalledWith("profiles/diesel-car/activate", undefined);
    expect(activeProfileId).toBe("diesel-car");
    await act(async () => clickTab("Fahrzeug & Tank"));
    expect(host.textContent).toContain("62 L");
  });


});
