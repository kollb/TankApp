import { describe, expect, it } from "vitest";
import { labStageKeys, shouldLoadLabResource } from "./loadPlan";

/**
 * Modellstand-Historie (Paket C, 0.90.0): späte Ladung bleibt — die
 * Ressource gehört ohne Anker und ohne Scroll nicht zur Kern-Menge, der
 * Anker `#lab-modelhistory` hebt sie sofort.
 */
describe("loadPlan: modelhistory lädt spät, der Anker hebt sie an", () => {
  it("gehört ohne Anker nicht zur Kern-Menge", () => {
    const base = labStageKeys(null);
    expect(base.has("modelhistory")).toBe(false);
    expect(shouldLoadLabResource("modelhistory", base, false)).toBe(false);
    // Scrollen über den ersten Bildschirm hebt die zweite Stufe.
    expect(shouldLoadLabResource("modelhistory", base, true)).toBe(true);
    // Die Kern-Menge selbst bleibt unverändert.
    for (const key of ["stats", "stations", "forecast", "series"] as const) {
      expect(base.has(key)).toBe(true);
    }
  });

  it("lässt den Anker #lab-modelhistory die Ressource sofort laden", () => {
    const stage = labStageKeys("lab-modelhistory");
    expect(stage.has("modelhistory")).toBe(true);
    expect(shouldLoadLabResource("modelhistory", stage, false)).toBe(true);
    // Andere Anker heben sie nicht.
    expect(labStageKeys("lab-heatmap").has("modelhistory")).toBe(false);
  });
});
