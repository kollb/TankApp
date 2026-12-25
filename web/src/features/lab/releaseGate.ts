import type { DecisionResponse, LiveAdviceStats } from "../../api/types";
import { countLabel, deNumber } from "../../utils/format";

export type ReleaseCheck = {
  id: string;
  label: string;
  source: string;
  passed: boolean | null;
  detail: string;
  /** Nachweis trägt nur zum Teil — weder grün noch rot. */
  partial?: boolean;
};

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

function signedNumber(value: number): string {
  const formatted = deNumber(value, 2);
  return value >= 0 ? `+${formatted}` : formatted;
}

function boolCheck(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

export function validGateTarget(value: unknown, fallback = 100): number | null {
  if (value == null) return fallback;
  return finite(value) && value > 0 ? value : null;
}

function skillDetail(live: LiveAdviceStats): string {
  if (live.gate_skill_ok === true) return "Das gesamte Intervall liegt unter 0.";
  if (live.gate_skill_ok !== false) return "Noch nicht gemessen.";
  const difference = finite(live.gate_skill_diff) ? `Δ ${deNumber(live.gate_skill_diff, 3)}, ` : "";
  const interval = live.gate_skill_diff_ci;
  const upper = Array.isArray(interval) && finite(interval[1])
    ? `Unsicherheit reicht bis ${signedNumber(interval[1])}`
    : "Intervall aktuell nicht verfügbar";
  return `Prognose nicht sicher besser als Vergleich. ${difference}${upper}; erst komplett unter 0 ist frei.`;
}

export function buildReleaseChecks(
  live: LiveAdviceStats | null | undefined,
  decision: DecisionResponse | null | undefined,
  gateN: number | null,
  target: number | null,
): ReleaseCheck[] {
  const reasons = decision?.blocking_reasons;
  const hasReasons = Array.isArray(reasons);
  const regimePending = hasReasons && reasons.includes("regime_check_pending");
  const regimeStatus = hasReasons ? !regimePending : null;
  const warnings = decision?.warnings;
  const hasWarning = (code: string) => Array.isArray(warnings) && warnings.includes(code);
  const regimeHint = hasWarning("regime_scenario_pending");
  // Steuerkante: eigener Sperrgrund, unabhängig von der Statistik.
  const priceStepPending = hasReasons && reasons.includes("price_step");
  const priceStepHint = hasWarning("price_step_unsettled");
  // Steigung und Niveau sind zwei Nachweise: Eine passende Steigung bei
  // verschobenem Mittel ist keine verlässliche Wahrscheinlichkeit.
  const slopeOkLevelOff = live?.gate_reliability_ok === true && live.gate_bias_ok === false;
  const early = live?.release_ready === true && live.calibrated_early === true && live.calibrated !== true;
  const effective = live?.gate_n_effective;
  const effectiveText = finite(effective) && finite(gateN) && effective < gateN
    ? ` Mehrere Fälle je Tag zählen zusammen: wirksam rund ${countLabel(Math.round(effective))} Tage.`
    : "";
  const provenanceComplete = boolCheck(live?.provenance_complete ?? live?.gate_provenance_complete);
  const sampleStatus =
    finite(gateN) && gateN >= 0 && finite(target) && target > 0
      ? gateN >= target
      : null;

  return [
    {
      id: "sample",
      label: "Stichprobe",
      source: "Zähler der aktiven Kohorte",
      passed: sampleStatus,
      detail: sampleStatus === null
        ? "Zähler oder Ziel nicht verfügbar."
        : sampleStatus
          ? `${countLabel(gateN)} / ${countLabel(target)} erreicht.${effectiveText}`
          : `${countLabel(gateN)} / ${countLabel(target)} gesammelt; Ziel noch offen.${effectiveText}`,
    },
    {
      id: "skill",
      label: "Brier-Skill",
      source: "Brier-Skill-Differenz und Konfidenzintervall",
      passed: boolCheck(live?.gate_skill_ok),
      detail: live ? skillDetail(live) : "Noch nicht gemessen.",
    },
    {
      id: "reliability",
      label: "Reliability",
      source: "Reliability-Steigung",
      passed: slopeOkLevelOff ? null : boolCheck(live?.gate_reliability_ok),
      ...(slopeOkLevelOff ? { partial: true } : {}),
      detail: slopeOkLevelOff
        ? "Steigung passt, Niveau verschoben (siehe Bias)."
        : live?.gate_reliability_ok === true
        ? "Prüfung erfüllt."
        : live?.gate_reliability_ok === false
          ? "Trefferquote passt noch nicht stabil zur vorhergesagten Wahrscheinlichkeit."
          : "Noch nicht gemessen.",
    },
    {
      id: "bias",
      label: "Bias um 0",
      source: "Bias und Konfidenzintervall",
      passed: boolCheck(live?.gate_bias_ok),
      detail: live?.gate_bias_ok === true
        ? "Prüfung erfüllt."
        : live?.gate_bias_ok === false
          ? "Systematische Abweichung noch nicht sicher um 0."
          : "Noch nicht gemessen.",
    },
    {
      id: "provenance",
      label: "Herkunft",
      source: "Vollständigkeit der Datenherkunft",
      passed: provenanceComplete,
      detail: provenanceComplete === true
        ? "Datenherkunft vollständig."
        : provenanceComplete === false
          ? "Datenherkunft nicht vollständig bestätigt."
          : "Noch nicht gemessen.",
    },
    {
      id: "regime",
      label: "Regime",
      source: "Regime-Sperrgründe der aktuellen Entscheidung",
      passed: regimeStatus,
      detail: regimeStatus === null
        ? "Status nicht verfügbar."
        : regimePending
          ? "Preissprünge außerhalb 12:00 an mindestens der Hälfte der letzten 14 Tage. Als Betreiber: Daten prüfen oder echte Regeländerung per A14 bestätigen."
          : regimeHint
            ? "Hinweis: einzelne Preissprünge außerhalb 12:00, unbestätigt. Sperrt nicht."
            : "Keine Regime-Sperre.",
    },
    {
      id: "price_step",
      label: "Steuerkante",
      source: "Sperrgrund price_step der aktuellen Entscheidung",
      passed: hasReasons ? !priceStepPending : null,
      ...(priceStepHint && !priceStepPending ? { partial: true } : {}),
      detail: !hasReasons
        ? "Status nicht verfügbar."
        : priceStepPending
          ? "Steueränderung: Keine Empfehlung, bis das neue Preisniveau drei Tage stabil ist, längstens 15 Tage nach dem Stichtag."
          : priceStepHint
            ? "Hinweis: Die Steueränderung kam nur teilweise oder nicht stabil im Preis an. Das Modell rechnet mit dem gemessenen Niveau. Sperrt nicht."
            : "Keine Steuerkante.",
    },
    {
      id: "release",
      label: "Freigabe",
      source: "release_ready-Status",
      passed: boolCheck(live?.release_ready),
      ...(early || (live?.release_ready === true && priceStepPending) ? { partial: true } : {}),
      detail: live?.release_ready === true && priceStepPending
        ? "Statistisch freigegeben. Empfehlungen pausieren wegen der Steueränderung."
        : early
        ? "Vorläufig freigegeben. Die volle Freigabe braucht ein Brier-Intervall komplett unter 0."
        : live?.release_ready === true
        ? "Freigegeben."
        : live?.release_ready === false
          ? "Erst frei, wenn alle anderen Nachweise grün sind."
          : "Status nicht verfügbar.",
    },
  ];
}

export function firstUnmetReleaseCheck(checks: ReleaseCheck[]): ReleaseCheck | null {
  return checks.find((check) => check.passed === false) ?? null;
}

/**
 * Nur wenn **jede** Prüfung grün ist. Eine aktive Sperre (z. B. `price_step`)
 * oder eine nur vorläufige Freigabe (`calibrated_early`) lässt die Checkliste
 * damit nie vollständig grün werden, auch wenn `release_ready` steht.
 * Nicht blockierende Hinweise bei anderen Prüfungen bleiben davon unberührt.
 */
export function allGreen(checks: ReleaseCheck[]): boolean {
  return checks.length > 0 && checks.every(
    (check) => check.passed === true && !(check.id === "release" && check.partial),
  );
}
