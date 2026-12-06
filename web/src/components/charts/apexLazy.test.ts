/**
 * Der Lazy-Load von ApexCharts muss eine **Komponente** liefern, kein
 * Modulobjekt.
 *
 * Hintergrund: Mit `lazy(async () => ({ default: mod.default ?? mod }))` in
 * einer Inline-Closure fror Vitest den dynamischen Import nach dem ersten
 * Laden ein. In einem Worker mit `vi.mock("../components/charts", …)` (die
 * Chart-Tests tun das) sah ein später laufender UI-Test dann die Attrappe
 * statt des echten Charts: lokal grün, in CI rot. Der Import steht deshalb in
 * `loadApexChart()` und wird hier direkt geprüft.
 */
import { describe, expect, it } from "vitest";
import { loadApexChart } from "./ApexChart";

describe("loadApexChart", () => {
  it("liefert die aufgelöste Komponente statt des Modulobjekts", async () => {
    const loaded = await loadApexChart();
    expect(typeof loaded).toBe("function");
  });

  it("liefert bei jedem Aufruf dieselbe Komponente", async () => {
    const [first, second] = await Promise.all([loadApexChart(), loadApexChart()]);
    expect(first).toBe(second);
  });
});
