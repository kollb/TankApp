import { describe, expect, it } from "vitest";
import type { DecisionResponse, LiveAdviceStats } from "../../api/types";
import { buildReleaseChecks, firstUnmetReleaseCheck, validGateTarget } from "./releaseGate";

const live: LiveAdviceStats = {
  gate_skill_ok: false,
  gate_skill_diff: -0.01,
  gate_skill_diff_ci: [-0.05, 0.17],
  gate_reliability_ok: true,
  gate_bias_ok: true,
  provenance_complete: true,
  release_ready: false,
};
const decision = { blocking_reasons: ["m7_pending", "regime_check_pending"] } as DecisionResponse;

describe("Freigabe-Checkliste", () => {
  it("trennt erfüllte Stichprobe von offenen statistischen und Regime-Nachweisen", () => {
    const checks = buildReleaseChecks(live, decision, 115, 100);
    expect(checks).toHaveLength(7);
    expect(checks.map(({ id, passed }) => [id, passed])).toEqual([
      ["sample", true],
      ["skill", false],
      ["reliability", true],
      ["bias", true],
      ["provenance", true],
      ["regime", false],
      ["release", false],
    ]);
    expect(checks[0].detail).toBe("115 / 100 erreicht.");
    expect(checks[1].detail).toBe(
      "Prognose nicht sicher besser als Vergleich. Δ -0,01, Unsicherheit reicht bis +0,17; erst komplett unter 0 ist frei.",
    );
    expect(checks[5].detail).toBe(
      "≥ 10 Preissprünge außerhalb 12:00. Als Betreiber: Daten prüfen oder echte Regeländerung per A14 bestätigen.",
    );
    expect(checks[6].detail).toBe("Erst frei, wenn alle anderen Nachweise grün sind.");
    expect(firstUnmetReleaseCheck(checks)?.id).toBe("skill");
  });

  it("hält fehlende Werte unbekannt und meldet keine Scheinerfüllung", () => {
    const checks = buildReleaseChecks({}, null, null, 100);
    expect(checks).toHaveLength(7);
    expect(checks.every(({ passed }) => passed === null)).toBe(true);
    expect(firstUnmetReleaseCheck(checks)).toBeNull();
  });

  it("behandelt negative Zähler als unbekannt und akzeptiert die Zielgrenze exakt", () => {
    expect(buildReleaseChecks({}, null, -1, 100)[0].passed).toBeNull();
    expect(buildReleaseChecks({}, null, 100, 100)[0].passed).toBe(true);
  });

  it("liest die Herkunftsprüfung aus dem StatsSummary-Feld der API", () => {
    const checks = buildReleaseChecks(
      { gate_provenance_complete: false },
      decision,
      100,
      100,
    );
    expect(checks.find(({ id }) => id === "provenance")).toMatchObject({
      passed: false,
      detail: "Datenherkunft nicht vollständig bestätigt.",
    });
  });

  it("setzt nur fehlende Gate-Ziele auf den Standard und behandelt ungültige Ziele als unbekannt", () => {
    expect(validGateTarget(null)).toBe(100);
    expect(validGateTarget(100)).toBe(100);
    expect(validGateTarget(0)).toBeNull();
    expect(validGateTarget(-1)).toBeNull();
    expect(validGateTarget(Number.NaN)).toBeNull();
  });

  it("erkennt eine explizit leere Sperrliste als bestandene Regimeprüfung", () => {
    const checks = buildReleaseChecks(live, { blocking_reasons: [] } as DecisionResponse, 100, 100);
    expect(checks.find(({ id }) => id === "regime")?.passed).toBe(true);
  });
});
