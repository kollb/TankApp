import { describe, expect, it } from "vitest";
import type { DecisionResponse, LiveAdviceStats } from "../../api/types";
import { allGreen, buildReleaseChecks, firstUnmetReleaseCheck, validGateTarget } from "./releaseGate";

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
    expect(checks).toHaveLength(8);
    expect(checks.map(({ id, passed }) => [id, passed])).toEqual([
      ["sample", true],
      ["skill", false],
      ["reliability", true],
      ["bias", true],
      ["provenance", true],
      ["regime", false],
      ["price_step", true],
      ["release", false],
    ]);
    expect(checks[0].detail).toBe("115 / 100 erreicht.");
    expect(checks[1].detail).toBe(
      "Prognose nicht sicher besser als Vergleich. Δ -0,01, Unsicherheit reicht bis +0,17; erst komplett unter 0 ist frei.",
    );
    expect(checks[5].detail).toBe(
      "Preissprünge außerhalb 12:00 an mindestens der Hälfte der letzten 14 Tage. Als Betreiber: Daten prüfen oder echte Regeländerung per A14 bestätigen.",
    );
    expect(checks[7].detail).toBe("Erst frei, wenn alle anderen Nachweise grün sind.");
    expect(firstUnmetReleaseCheck(checks)?.id).toBe("skill");
  });

  it("hält fehlende Werte unbekannt und meldet keine Scheinerfüllung", () => {
    const checks = buildReleaseChecks({}, null, null, 100);
    expect(checks).toHaveLength(8);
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

  it("zeigt Reliability nicht grün, wenn die Steigung passt, das Niveau aber verschoben ist", () => {
    const checks = buildReleaseChecks(
      { gate_reliability_ok: true, gate_bias_ok: false } as LiveAdviceStats, decision, 123, 100,
    );
    const reliability = checks.find(({ id }) => id === "reliability");
    expect(reliability).toMatchObject({ passed: null, partial: true });
    expect(reliability?.detail).toBe("Steigung passt, Niveau verschoben (siehe Bias).");
    expect(checks.find(({ id }) => id === "bias")?.passed).toBe(false);
  });

  it("trennt die vorläufige von der vollen Freigabe", () => {
    const release = (extra: Partial<LiveAdviceStats>) =>
      buildReleaseChecks({ release_ready: true, ...extra } as LiveAdviceStats, decision, 123, 100)
        .find(({ id }) => id === "release");
    expect(release({ calibrated_early: true, calibrated: false })).toMatchObject({ partial: true });
    expect(release({ calibrated_early: true, calibrated: false })?.detail).toContain("Vorläufig freigegeben");
    expect(release({ calibrated_early: false, calibrated: true })?.partial).toBeUndefined();
    expect(release({ calibrated_early: false, calibrated: true })?.detail).toBe("Freigegeben.");
  });

  it("nennt die wirksame Zahl der Tage neben dem Zähler", () => {
    const checks = buildReleaseChecks({ gate_n_effective: 17.6 } as LiveAdviceStats, decision, 123, 100);
    expect(checks[0].passed).toBe(true);
    expect(checks[0].detail).toContain("wirksam rund 18 Tage");
  });

  it("zeigt einen unbestätigten Regime-Hinweis ohne Sperre", () => {
    const checks = buildReleaseChecks(
      live, { blocking_reasons: [], warnings: ["regime_scenario_pending"] } as unknown as DecisionResponse, 100, 100,
    );
    const regime = checks.find(({ id }) => id === "regime");
    expect(regime?.passed).toBe(true);
    expect(regime?.detail).toContain("Sperrt nicht");
  });

  it("führt die Steuerkante als eigenen Sperrgrund, getrennt vom Regime", () => {
    const checks = buildReleaseChecks(
      { ...live, release_ready: true, calibrated: true },
      { blocking_reasons: ["price_step"], warnings: [] } as unknown as DecisionResponse, 100, 100,
    );
    const step = checks.find(({ id }) => id === "price_step");
    expect(step).toMatchObject({ label: "Steuerkante", passed: false });
    expect(step?.detail).toContain("bis das neue Preisniveau drei Tage stabil ist");
    expect(checks.find(({ id }) => id === "regime")?.passed).toBe(true);
    // Die Statistik kann frei sein, während die Kante sperrt: kein „Freigegeben.“ daneben.
    const release = checks.find(({ id }) => id === "release");
    expect(release).toMatchObject({ passed: true, partial: true });
    expect(release?.detail).toBe("Statistisch freigegeben. Empfehlungen pausieren wegen der Steueränderung.");
  });

  it("zeigt eine unvollständige Weitergabe nach der Schutzfrist als Hinweis ohne Sperre", () => {
    const checks = buildReleaseChecks(
      live, { blocking_reasons: [], warnings: ["price_step_unsettled"] } as unknown as DecisionResponse, 100, 100,
    );
    const step = checks.find(({ id }) => id === "price_step");
    expect(step).toMatchObject({ passed: true, partial: true });
    expect(step?.detail).toContain("Sperrt nicht");
    expect(firstUnmetReleaseCheck(checks)?.id).not.toBe("price_step");
  });

  it("ist nicht allgrün, solange eine Steuerkante sperrt — auch mit Freigabe", () => {
    const checks = buildReleaseChecks(
      { gate_skill_ok: true, gate_reliability_ok: true, gate_bias_ok: true, provenance_complete: true, release_ready: true, calibrated: true },
      { blocking_reasons: ["price_step"], warnings: [] } as unknown as DecisionResponse,
      100,
      100,
    );
    expect(checks.find(({ id }) => id === "price_step")).toMatchObject({ passed: false });
    expect(firstUnmetReleaseCheck(checks)?.id).toBe("price_step");
    expect(allGreen(checks)).toBe(false);
  });

  it("ist allgrün, wenn jede Prüfung erfüllt ist", () => {
    const checks = buildReleaseChecks(
      { gate_skill_ok: true, gate_reliability_ok: true, gate_bias_ok: true, provenance_complete: true, release_ready: true, calibrated: true },
      { blocking_reasons: [] } as DecisionResponse,
      100,
      100,
    );
    expect(allGreen(checks)).toBe(true);
    expect(buildReleaseChecks({}, null, null, null).every(({ passed }) => passed === null)).toBe(true);
    expect(allGreen(buildReleaseChecks({}, null, null, null))).toBe(false);
    expect(allGreen([])).toBe(false);
  });

  it("macht eine vorläufige Freigabe nicht zur vollen Freigabe", () => {
    const checks = buildReleaseChecks(
      {
        gate_skill_ok: true,
        gate_reliability_ok: true,
        gate_bias_ok: true,
        provenance_complete: true,
        release_ready: true,
        calibrated_early: true,
        calibrated: false,
      },
      { blocking_reasons: [] } as DecisionResponse,
      100,
      100,
    );
    expect(checks.find(({ id }) => id === "release")?.partial).toBe(true);
    expect(allGreen(checks)).toBe(false);
  });

  it("erkennt eine explizit leere Sperrliste als bestandene Regimeprüfung", () => {
    const checks = buildReleaseChecks(live, { blocking_reasons: [] } as DecisionResponse, 100, 100);
    expect(checks.find(({ id }) => id === "regime")?.passed).toBe(true);
  });
});
