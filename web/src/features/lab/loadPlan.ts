/**
 * Bedarfsgerechte Ladereihenfolge der Labor-Ressourcen (NAS-Entlastung).
 *
 * Das Labor lud bisher beim Mount **sieben** Ressourcen gleichzeitig
 * (`stats/summary`, `advice/diary`, `selection`, `stations`, `forecast`,
 * `series`, `heatmap`) und pollte sie alle weiter, auch wenn der Nutzer nur
 * die obere Hälfte ansah. Auf dem NAS sind das sieben Influx-/Ledger-Pfade je
 * Poll-Takt für Daten, die niemand liest.
 *
 * Zwei Stufen, deterministisch und ohne Timer:
 *
 * 1. `kern` — was im ersten Bildschirm steht: Gütekacheln (`stats`),
 *    Prognose-vs-Ist (`stations`/`forecast`/`series`), Kalibrierung (`stats`).
 * 2. `spaet` — was erst weiter unten oder nach einer Interaktion gebraucht
 *    wird: Heatmap (eigener Tab im Chart), Tagebuch, Selektion (Parameter-
 *    karte) und die Diagnose-Ressourcen.
 *
 * Ein Anker (`#lab-heatmap`, `#lab-calibration`, `#lab-status`) hebt seine
 * Ressource sofort in die erste Stufe — Deep-Links aus der Entscheidungskarte
 * bleiben damit vollständig. Ist der Bereich verlassen (Tab-Wechsel), bricht
 * das Polling ab (`useLabResource` räumt beim Pfad `null` auf).
 */
export type LabStage = "kern" | "spaet";

export type LabResourceKey =
  | "stats"
  | "diary"
  | "selection"
  | "stations"
  | "forecast"
  | "series"
  | "heatmap"
  | "modelhistory";

const ANCHOR_RESOURCES: Record<string, LabResourceKey[]> = {
  "lab-calibration": ["stats"],
  // Freigabe-Checkliste (hochgezogen): Die Nachweise hängen an denselben
  // Gütezahlen wie das Banner — der Deep-Link aus der Übersicht
  // (``?tab=labor#lab-release-checklist``) lädt sie sofort.
  "lab-release-checklist": ["stats"],
  "lab-heatmap": ["heatmap"],
  "lab-status": ["stats", "diary"],
  "lab-diary": ["diary"],
  // Modellstand-Historie (0.90.0): späte Ladung bleibt — ohne Anker und
  // ohne Scroll gehört sie nicht zur Kern-Menge.
  "lab-modelhistory": ["modelhistory"],
  // Sekundärer Bereich (UI-Cleanup): Protokoll und Historie teilen sich
  // einen aufgeklappten Abschnitt; ein Deep-Link auf einen von beiden
  // hebt beide Datenquellen in die erste Stufe.
  "lab-decisionlog": ["diary"],
  "lab-secondary": ["diary", "modelhistory"],
  // Technischer Bereich (eingeklappt): Laufzeiten und Protokoll kommen aus
  // ``stats``/den Jobs, nicht aus einer eigenen Ressource.
  "lab-technical": ["stats"],
};

/** Ressourcen der ersten Stufe für einen Anker (ohne Anker: die Kern-Menge). */
export function labStageKeys(anchor: string | null | undefined): Set<LabResourceKey> {
  const base: LabResourceKey[] = [
    "stats",
    "stations",
    "forecast",
    "series",
  ];
  const extra = anchor ? ANCHOR_RESOURCES[anchor] ?? [] : [];
  return new Set<LabResourceKey>([...base, ...extra]);
}

/**
 * Soll eine Ressource jetzt geladen werden?
 *
 * `unlocked` wird wahr, sobald der Nutzer die Seite weiter als den ersten
 * Bildschirm gescrollt hat (oder ein Tab der späten Gruppe aktiv ist). Ohne
 * Scroll bleibt die zweite Stufe ungeladen — genau die Einsparung.
 */
export function shouldLoadLabResource(
  key: LabResourceKey,
  stageKeys: Set<LabResourceKey>,
  unlocked: boolean,
): boolean {
  return unlocked || stageKeys.has(key);
}
