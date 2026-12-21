import type { DecisionResponse, LiveAdviceStats } from "../../api/types";
import { M3Chip } from "../../components/ui/index";
import { countLabel, deNumber } from "../../utils/format";
import { buildReleaseChecks } from "./releaseGate";

function evidenceText(
  id: string,
  live: LiveAdviceStats | null | undefined,
  gateN: number | null,
  target: number | null,
): string | null {
  if (id === "sample") {
    return gateN === null || target === null ? null : `${countLabel(gateN)} / ${countLabel(target)}`;
  }
  if (id === "skill" && typeof live?.gate_skill_diff === "number") {
    const interval = live.gate_skill_diff_ci;
    return Array.isArray(interval) && typeof interval[0] === "number" && typeof interval[1] === "number"
      ? `Δ ${deNumber(live.gate_skill_diff, 3)} · Intervall ${deNumber(interval[0], 3)} … ${deNumber(interval[1], 3)}`
      : `Δ ${deNumber(live.gate_skill_diff, 3)}`;
  }
  if (id === "reliability" && typeof live?.gate_reliability_slope === "number") {
    return `Steigung ${deNumber(live.gate_reliability_slope, 3)}`;
  }
  if (id === "bias" && typeof live?.gate_bias === "number") {
    const interval = live.gate_bias_ci;
    return Array.isArray(interval) && typeof interval[0] === "number" && typeof interval[1] === "number"
      ? `Bias ${deNumber(live.gate_bias, 3)} · Intervall ${deNumber(interval[0], 3)} … ${deNumber(interval[1], 3)}`
      : `Bias ${deNumber(live.gate_bias, 3)}`;
  }
  return null;
}

export function ReleaseChecklist({
  live,
  decision,
  gateN,
  target,
}: {
  live: LiveAdviceStats | null | undefined;
  decision: DecisionResponse | null | undefined;
  gateN: number | null;
  target: number | null;
}) {
  const checks = buildReleaseChecks(live, decision, gateN, target);
  return (
    <section className="release-checklist" aria-labelledby="release-checklist-title">
      <h3 id="release-checklist-title">Freigabe-Checkliste</h3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Prüfung</th>
              <th>Quelle</th>
              <th>Erfüllt</th>
            </tr>
          </thead>
          <tbody>
            {checks.map((check) => {
              const evidence = evidenceText(check.id, live, gateN, target);
              return (
                <tr key={check.id}>
                  <th scope="row" title={check.detail}>{check.label}</th>
                  <td>
                    {check.source}
                    {evidence && <small className="muted-line">{evidence}</small>}
                  </td>
                  <td>
                    <M3Chip
                      tone={check.passed === true ? "go" : check.passed === false ? "risk" : "neutral"}
                      title={check.detail}
                    >
                      {check.passed === true ? "Ja" : check.passed === false ? "Nein" : "—"}
                    </M3Chip>
                    <small className="muted-line">{check.detail}</small>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="muted-line">Unbekannte Nachweise bleiben offen; eine erreichte Stichprobe allein gibt nichts frei.</p>
    </section>
  );
}
