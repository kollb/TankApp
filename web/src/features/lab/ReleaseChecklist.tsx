import type { DecisionResponse, LiveAdviceStats } from "../../api/types";
import { M3Chip } from "../../components/ui/index";
import { countLabel, deNumber } from "../../utils/format";
import { buildReleaseChecks, type ReleaseCheck } from "./releaseGate";

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

function evidenceText(
  check: ReleaseCheck,
  live: LiveAdviceStats | null | undefined,
  gateN: number | null,
  target: number | null,
): string {
  const { id, passed, partial } = check;
  if (id === "sample") {
    return !finite(gateN) || !finite(target) ? "—" : `${countLabel(gateN)} / ${countLabel(target)}`;
  }
  if (id === "skill" && finite(live?.gate_skill_diff)) {
    const interval = live.gate_skill_diff_ci;
    return Array.isArray(interval) && finite(interval[0]) && finite(interval[1])
      ? `Δ ${deNumber(live.gate_skill_diff, 3)} · Intervall ${deNumber(interval[0], 3)} … ${deNumber(interval[1], 3)}`
      : `Δ ${deNumber(live.gate_skill_diff, 3)}`;
  }
  if (id === "reliability" && finite(live?.gate_reliability_slope)) {
    return `Steigung ${deNumber(live.gate_reliability_slope, 3)}`;
  }
  if (id === "bias" && finite(live?.gate_bias)) {
    const interval = live.gate_bias_ci;
    return Array.isArray(interval) && finite(interval[0]) && finite(interval[1])
      ? `Bias ${deNumber(live.gate_bias, 3)} · Intervall ${deNumber(interval[0], 3)} … ${deNumber(interval[1], 3)}`
      : `Bias ${deNumber(live.gate_bias, 3)}`;
  }
  if (id === "provenance") return passed === true ? "vollständig" : passed === false ? "nicht vollständig" : "—";
  if (id === "regime") return passed === true ? "keine Sperre" : passed === false ? "anhaltende Preissprünge außerhalb 12:00" : "—";
  if (id === "price_step") return passed === true ? "keine Sperre" : passed === false ? "Preisniveau noch nicht stabil" : "—";
  if (id === "release" && passed === true && partial) {
    return check.detail.startsWith("Statistisch freigegeben")
      ? "statistisch freigegeben"
      : "vorläufig freigegeben";
  }
  if (id === "release") return passed === true ? "freigegeben" : passed === false ? "gesperrt" : "—";
  return "—";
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
    <section className="release-checklist" id="lab-release-checklist" aria-labelledby="release-checklist-title">
      <h3 id="release-checklist-title">Freigabe-Checkliste</h3>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>Prüfung</th>
              <th>Aktuell</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {checks.map((check) => {
              const evidence = evidenceText(check, live, gateN, target);
              return (
                <tr key={check.id}>
                  <th scope="row">{check.label}</th>
                  <td>
                    <strong title={check.source}>{evidence}</strong>
                    <small className="muted-line">{check.detail}</small>
                  </td>
                  <td>
                    <M3Chip
                      tone={check.partial ? "wait" : check.passed === true ? "go" : check.passed === false ? "risk" : "neutral"}
                    >
                      {check.partial
                        ? check.id === "release"
                          ? check.detail.includes("pausieren")
                            ? "Pausiert"
                            : "Vorläufig"
                          : "Teilweise"
                        : check.passed === true
                          ? "Ja"
                          : check.passed === false
                            ? "Nein"
                            : "—"}
                    </M3Chip>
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
