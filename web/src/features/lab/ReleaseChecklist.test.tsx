// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { DecisionResponse, LiveAdviceStats } from "../../api/types";
import { ReleaseChecklist } from "./ReleaseChecklist";

let root: Root | null = null;
let host: HTMLDivElement | null = null;

beforeEach(() => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
});

afterEach(() => {
  if (root) act(() => root?.unmount());
  root = null;
  host?.remove();
  host = null;
  delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
});

describe("Freigabe-Checkliste UI", () => {
  it("zeigt Messwerte und konkrete Gründe unter Aktuell; Status bleibt ein Chip", async () => {
    const live: LiveAdviceStats = {
      gate_skill_ok: false,
      gate_skill_diff: -0.01,
      gate_skill_diff_ci: [-0.049, 0.168],
      gate_reliability_ok: false,
      gate_bias_ok: false,
      gate_bias: 0.03,
      gate_bias_ci: [-0.02, 0.08],
      provenance_complete: false,
      release_ready: false,
    };
    const decision = { blocking_reasons: ["regime_check_pending"] } as DecisionResponse;
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <ReleaseChecklist live={live} decision={decision} gateN={115} target={100} />,
    ));

    expect(Array.from(host.querySelectorAll("thead th")).map((cell) => cell.textContent)).toEqual([
      "Prüfung", "Aktuell", "Status",
    ]);
    expect(host.textContent).toContain("115 / 100");
    expect(host.textContent).toContain("Δ -0,01 · Intervall -0,049 … 0,168");
    expect(host.textContent).toContain("Prognose nicht sicher besser als Vergleich. Δ -0,01, Unsicherheit reicht bis +0,17; erst komplett unter 0 ist frei.");
    expect(host.textContent).toContain("Trefferquote passt noch nicht stabil zur vorhergesagten Wahrscheinlichkeit.");
    expect(host.textContent).toContain("Systematische Abweichung noch nicht sicher um 0.");
    expect(host.textContent).toContain("nicht vollständig");
    expect(host.textContent).toContain("Datenherkunft nicht vollständig bestätigt.");
    expect(host.textContent).toContain("anhaltende Preissprünge außerhalb 12:00");
    expect(host.textContent).toContain("Als Betreiber: Daten prüfen oder echte Regeländerung per A14 bestätigen.");
    expect(host.textContent).toContain("Erst frei, wenn alle anderen Nachweise grün sind.");
    expect(host.textContent).not.toContain("Gate-Zähler");
    expect(host.textContent).not.toContain("Skill-Intervall");
    expect(host.querySelectorAll("tbody tr")[1].querySelector("strong")?.getAttribute("title"))
      .toBe("Brier-Skill-Differenz und Konfidenzintervall");
    expect(host.querySelectorAll("tbody tr")[0].querySelector("td:last-child")?.textContent).toBe("Ja");
    expect(host.querySelectorAll("tbody tr")[1].querySelector("td:last-child")?.textContent).toBe("Nein");
  });

  it("verbirgt nicht-endliche Messwerte statt NaN oder Infinity anzuzeigen", async () => {
    const live: LiveAdviceStats = {
      gate_skill_ok: false,
      gate_skill_diff: Number.NaN,
      gate_skill_diff_ci: [Number.NaN, Number.POSITIVE_INFINITY],
      gate_reliability_ok: false,
      gate_reliability_slope: Number.NaN,
      gate_bias_ok: false,
      gate_bias: Number.NaN,
    };
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <ReleaseChecklist live={live} decision={null} gateN={Number.NaN} target={100} />,
    ));

    expect(host.textContent).not.toContain("NaN");
    expect(host.textContent).not.toContain("Infinity");
    expect(host.querySelectorAll("tbody tr")[0].querySelector("td:first-of-type")?.textContent)
      .toContain("—");
  });

  it("behält fehlende Messwerte als unbekannt statt daraus einen Status abzuleiten", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <ReleaseChecklist live={null} decision={null} gateN={null} target={100} />,
    ));

    expect(host.querySelectorAll("tbody tr")).toHaveLength(8);
    expect(host.querySelectorAll("tbody tr")[0].querySelector("td:last-child")?.textContent).toBe("—");
    expect(host.querySelectorAll("tbody tr")[5].querySelector("td:last-child")?.textContent).toBe("—");
  });

  it("unterscheidet statistische Freigabe von einer aktiven Steuerkante-Pause", async () => {
    const live: LiveAdviceStats = {
      gate_skill_ok: true,
      gate_reliability_ok: true,
      gate_bias_ok: true,
      provenance_complete: true,
      release_ready: true,
      calibrated: true,
    };
    const decision = { blocking_reasons: ["price_step"] } as DecisionResponse;
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <ReleaseChecklist live={live} decision={decision} gateN={100} target={100} />,
    ));

    const rows = host.querySelectorAll("tbody tr");
    expect(rows[6].querySelector("td:last-child")?.textContent).toBe("Nein");
    expect(rows[7].querySelector("strong")?.textContent).toBe("statistisch freigegeben");
    expect(rows[7].querySelector("td:last-child")?.textContent).toBe("Pausiert");
    expect(host.textContent).toContain("Empfehlungen pausieren wegen der Steueränderung");
  });
});
