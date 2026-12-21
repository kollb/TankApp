import type { DecisionResponse, LiveAdviceStats } from "../../api/types";

export type ReleaseCheck = {
  id: string;
  label: string;
  source: string;
  passed: boolean | null;
  detail: string;
};

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

function boolCheck(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

function skillDetail(live: LiveAdviceStats): string {
  if (live.gate_skill_ok === true) return "Das Intervall liegt vollständig unter 0.";
  if (live.gate_skill_ok !== false) return "Noch nicht gemessen.";
  const interval = live.gate_skill_diff_ci;
  if (Array.isArray(interval) && finite(interval[1]) && interval[1] >= 0) {
    return "Brier-Skill-Intervall enthält 0 — die Güte ist noch nicht besser als die Referenz.";
  }
  return "Brier-Skill-Prüfung ist noch nicht erfüllt.";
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
  const provenanceComplete = boolCheck(live?.provenance_complete ?? live?.gate_provenance_complete);
  const sampleStatus =
    finite(gateN) && gateN >= 0 && finite(target) && target > 0
      ? gateN >= target
      : null;

  return [
    {
      id: "sample",
      label: "Stichprobe",
      source: "Gate-Zähler",
      passed: sampleStatus,
      detail: sampleStatus === null
        ? "Zähler oder Ziel nicht verfügbar."
        : sampleStatus
          ? "Stichprobenziel erreicht."
          : "Stichprobenziel noch nicht erreicht.",
    },
    {
      id: "skill",
      label: "Brier-Skill",
      source: "Skill-Intervall",
      passed: boolCheck(live?.gate_skill_ok),
      detail: live ? skillDetail(live) : "Noch nicht gemessen.",
    },
    {
      id: "reliability",
      label: "Reliability",
      source: "Steigung",
      passed: boolCheck(live?.gate_reliability_ok),
      detail: live?.gate_reliability_ok === true
        ? "Prüfung erfüllt."
        : live?.gate_reliability_ok === false
          ? "Reliability-Steigung erfüllt die Prüfung noch nicht."
          : "Noch nicht gemessen.",
    },
    {
      id: "bias",
      label: "Bias um 0",
      source: "Bias-Intervall",
      passed: boolCheck(live?.gate_bias_ok),
      detail: live?.gate_bias_ok === true
        ? "Prüfung erfüllt."
        : live?.gate_bias_ok === false
          ? "Bias um 0 ist noch nicht bestätigt."
          : "Noch nicht gemessen.",
    },
    {
      id: "provenance",
      label: "Herkunft",
      source: "Vertragskontext",
      passed: provenanceComplete,
      detail: provenanceComplete === true
        ? "Herkunft vollständig."
        : provenanceComplete === false
          ? "Datenherkunft ist nicht vollständig bestätigt."
          : "Noch nicht gemessen.",
    },
    {
      id: "regime",
      label: "Regime",
      source: "Aktuelle Entscheidung",
      passed: regimeStatus,
      detail: regimeStatus === null
        ? "Status nicht verfügbar."
        : regimePending
          ? "Gehäufte Anstiege außerhalb der 12-Uhr-Regel — Prüfung durch den Betreiber."
          : "Keine Regime-Sperre gemeldet.",
    },
    {
      id: "release",
      label: "Freigabe",
      source: "Gate-Status",
      passed: boolCheck(live?.release_ready),
      detail: live?.release_ready === true
        ? "Freigegeben."
        : live?.release_ready === false
          ? "Freigabe liegt noch nicht vor."
          : "Status nicht verfügbar.",
    },
  ];
}

export function firstUnmetReleaseCheck(checks: ReleaseCheck[]): ReleaseCheck | null {
  return checks.find((check) => check.passed === false) ?? null;
}
