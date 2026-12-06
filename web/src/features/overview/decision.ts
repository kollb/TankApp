import type { DecisionResponse, OverviewResponse, Station } from "../../api/types";
import { ageLabel, deNumber } from "../../utils/format";

export type DecisionState =
  | "refuel"
  | "wait"
  | "elsewhere"
  | "close"
  | "compare"
  | "offline"
  | "forecast";

export interface DecisionView {
  state: DecisionState;
  title: string;
  detail: string;
  price: number | null;
  stationName: string | null;
  validUntil: string | null;
  mapsUrl: string | null;
  saving: number | null;
  /**
   * Verständliche Einordnung statt „kaum einschätzbar“: „Lernphase ·
   * Roh-Prognose“, solange das Kalibrierungs-Gate sammelt.
   */
  confidenceLabel: string;
  /** Ein Satz zum Preisvorteil/-nachteil gegenüber jetzt (ct/L), `null` ohne Basis. */
  biasLine: string | null;
  /** Ein Satz zum Lernstatus („Kalibrierung sammelt Daten (12 / 100 Tage)“). */
  learningLine: string | null;
}

const BLOCKING_REASON_LABELS: Record<string, string> = {
  quality_missing: "Prognosegüte wird noch aufgebaut — reiner Preisvergleich aktiv.",
  m7_pending: "Kalibrierungsfreigabe steht aus — reiner Preisvergleich aktiv.",
  regime_check_pending: "Markt-Regimeprüfung läuft — reiner Preisvergleich aktiv.",
  paths_invalid: "Prognosepfade unvollständig — reiner Preisvergleich aktiv.",
  paths_missing: "Keine vollständigen Prognosepfade verfügbar.",
  forecast_missing: "Für diese Station liegt noch keine Prognose vor.",
  price_stale: "Aktueller Preis ist veraltet — Freigabe gesperrt.",
  station_closed: "Station ist derzeit geschlossen.",
  stale_data_at_origin: "Modelldaten sind veraltet — Freigabe gesperrt.",
  model_not_released: "Modellpfad ist nicht für Entscheidungen freigegeben.",
  quality_gate: "Prognosegüte liegt derzeit unter dem Freigabeschwellenwert.",
  origin_unknown: "Datenherkunft der Prognose unbekannt — Freigabe gesperrt.",
  what_if_only: "Hypothetische Mengenangabe — keine Aktionsfreigabe.",
  tank_full: "Tank ist bereits voll — keine Tankempfehlung.",
};

/**
 * Sichtbarkeitsmodus des Empfehlungsfensters im Preisverlauf.
 *
 * Das grüne „Empf. Fenster“ behauptet eine Empfehlung — grün darf es nur
 * erscheinen, wenn die Freigabe sie trägt: `decision_ready === true` und eine
 * aktive Handlung (`wait` oder `refuel_now`) mit gültigem Zielfenster. Ist die
 * Entscheidung gesperrt (`decision_ready === false`) oder die Handlung
 * `no_advice`, bleibt der Bereich höchstens dezent neutral sichtbar
 * („Modelliertes Preisfenster — keine Empfehlung“); ohne gültiges Fenster
 * entfällt die Marke ganz.
 */
export type RecommendationWindowMode = "advice" | "modeled" | "hidden";

export function recommendationWindowMode(
  decide: DecisionResponse | undefined | null,
): RecommendationWindowMode {
  const primary = decide?.primary;
  const window = primary?.recommended_window;
  const start = window?.start ? Date.parse(window.start) : NaN;
  const end = window?.end ? Date.parse(window.end) : NaN;
  const validWindow =
    window != null && Number.isFinite(start) && Number.isFinite(end) && end > start;
  if (!validWindow) return "hidden";
  if (
    decide?.decision_ready === true &&
    (primary?.action === "wait" || primary?.action === "refuel_now")
  ) {
    return "advice";
  }
  return "modeled";
}

export function formatBlockingReason(
  reason: string | null | undefined,
  fallback = "Modell derzeit ohne belastbare Empfehlung.",
): string {
  if (!reason) return fallback;
  if (reason in BLOCKING_REASON_LABELS) return BLOCKING_REASON_LABELS[reason];
  if (/^[a-z0-9_]+$/.test(reason)) return fallback;
  return reason;
}

/** Gate-Ziel aus der API, sonst der dokumentierte Mindestumfang (M7: n = 100). */
export function calibrationTarget(decide: DecisionResponse | undefined): number {
  const raw =
    (decide as Record<string, unknown> | undefined)?.min_recommendations ??
    (decide as Record<string, unknown> | undefined)?.gate_target_n;
  return typeof raw === "number" && Number.isFinite(raw) && raw > 0 ? raw : 100;
}

/** Kalibrierungsstand aus der Entscheidung — `null`, wenn nichts gemessen ist. */
export function calibrationSample(decide: DecisionResponse | undefined): number | null {
  const raw = (decide as Record<string, unknown> | undefined)?.gate_n;
  return typeof raw === "number" && Number.isFinite(raw) && raw >= 0 ? raw : null;
}

/**
 * Lernstatus in einem Satz. `calibrated === false` heißt: Das Gate sammelt
 * noch; `n / 100` ist der Stand der **aktiven Kohorte** (Vertrag, Kraftstoff,
 * Regime) — nicht die Allzeitbilanz. Ohne Zähler wird nichts behauptet.
 */
export function learningLine(decide: DecisionResponse | undefined): string | null {
  if (!decide) return null;
  const target = calibrationTarget(decide);
  if (decide.calibrated === true) {
    return `Kalibriert (${calibrationSample(decide) ?? target} / ${target} Tage) — Prognose gilt als belastbar.`;
  }
  const sample = calibrationSample(decide);
  if (sample == null) return null;
  return `Vorhersage wird noch anhand echter Tankdaten verfeinert (${sample} von ${target} Tagen gesammelt).`;
}

/**
 * Kurzes Label statt eines isolierten „kaum einschätzbar“.
 *
 * Solange das Gate nachweislich sammelt (`calibrated === false`), gilt für
 * **jede** Konfidenzstufe „Basis-Prognose (Lernphase)“: Ein „ziemlich sicher“
 * über einer unkalibrierten Kurve wäre eine Sicherheit, die niemand gemessen
 * hat. Erst mit `calibrated === true` trägt das Badge wieder das Wort.
 */
export function confidenceLabel(
  badge: DecisionResponse["primary"]["confidence_badge"] | undefined,
  decide: DecisionResponse | undefined,
): string {
  if (decide?.calibrated === true) {
    return badge === "high" ? "sehr sicher" : badge === "medium" ? "belastbar" : "kalibriert";
  }
  if (decide?.calibrated === false) return "Basis-Prognose (Lernphase)";
  if (badge === "low" || badge == null) return "Basis-Prognose (Lernphase)";
  return badge === "high" ? "sehr sicher" : "ziemlich sicher";
}

const BIAS_TOLERANCE_CT = 0.5;

/**
 * Preisvorteil gegenüber *jetzt* in ct/L — eine Aussage mit Richtung.
 *
 * Vorzeichenlogik je Aktion: `wait` verspricht einen späteren Preis unter dem
 * aktuellen (Vorteil = jetzt − Fensterpreis), `refuel_now` warnt vor einem
 * höheren späteren Preis (Vorteil = Fensterpreis − jetzt), `refuel_elsewhere`
 * vergleicht denselben Zeitpunkt an einer anderen Station.
 */
export function priceBias(
  action: string | undefined,
  priceNow: number | null | undefined,
  windowPrice: number | null | undefined,
): number | null {
  if (
    priceNow == null ||
    windowPrice == null ||
    !Number.isFinite(priceNow) ||
    !Number.isFinite(windowPrice)
  ) {
    return null;
  }
  if (action === "refuel_now") return (windowPrice - priceNow) * 100;
  if (action === "wait" || action === "refuel_elsewhere") {
    return (priceNow - windowPrice) * 100;
  }
  return null;
}

/**
 * Ein Satz, warum die aktuelle Empfehlung so lautet — mit Zahl und Uhrzeit.
 * Unter 0,5 ct/L wird kein Vorteil behauptet („kaum Ersparnis“), ohne
 * belastbare Prognose bleibt es bei der Datengrundlage.
 */
export function biasLine(
  decide: DecisionResponse | undefined,
  fallbackDetail: string,
  formatClock: (iso: string | null | undefined) => string = (iso) =>
    iso && Number.isFinite(Date.parse(iso))
      ? new Intl.DateTimeFormat("de-DE", {
          timeZone: "Europe/Berlin",
          hour: "2-digit",
          minute: "2-digit",
        }).format(new Date(iso))
      : "—",
): string | null {
  const primary = decide?.primary;
  if (!primary) return null;
  const priceNow = primary.station?.price_now ?? null;
  const window = primary.recommended_window;
  const bias = priceBias(primary.action, priceNow, window?.expected_price);
  if (bias == null) {
    if (primary.action === "refuel_now") return "Jetzt ist der günstigste absehbare Zeitpunkt.";
    return fallbackDetail || null;
  }
  const cents = deNumber(Math.abs(bias), 1);
  const hasWindow = Boolean(window?.start && window?.end);
  const range = hasWindow
    ? `${formatClock(window?.start)}–${formatClock(window?.end)} Uhr`
    : "im nächsten Fenster";
  if (primary.action === "refuel_now") {
    if (Math.abs(bias) < BIAS_TOLERANCE_CT) {
      return "Aktuell bereits nahe am Tagestief; ein späteres Fenster bringt kaum Ersparnis.";
    }
    if (bias > 0) {
      return hasWindow
        ? `Jetzt tanken lohnt sich: Im Fenster ${range} wird es voraussichtlich ~${cents} ct/L teurer.`
        : `Jetzt tanken lohnt sich: Später wird es voraussichtlich ~${cents} ct/L teurer.`;
    }
    return `Später könnte es zwar ~${cents} ct/L günstiger werden, jetzt tanken ist aber empfohlen.`;
  }
  if (Math.abs(bias) < BIAS_TOLERANCE_CT) {
    return `Aktuell bereits nahe am Tagestief; bis ${range} kaum Ersparnis erwartet.`;
  }
  if (primary.action === "refuel_elsewhere") {
    return bias > 0
      ? `Woanders lohnt sich: Dort ist es im Fenster ${range} voraussichtlich ~${cents} ct/L günstiger.`
      : `Dort wird es im Fenster ${range} voraussichtlich ~${cents} ct/L teurer.`;
  }
  return bias > 0
    ? `Warten lohnt sich: Im Fenster ${range} wird es voraussichtlich ~${cents} ct/L günstiger.`
    : `Jetzt tanken lohnt sich: Im Fenster ${range} wird es voraussichtlich ~${cents} ct/L teurer.`;
}

function comparisonView(
  decide: DecisionResponse | undefined,
  stations: Station[],
): DecisionView {
  const cheapest = stations
    .filter((item) => item.fresh && item.price != null && Number.isFinite(item.price))
    .sort((a, b) => a.price! - b.price!)[0];
  if (!cheapest) {
    return {
      state: "forecast",
      title: "Keine Prognose",
      detail: "Noch keine ausreichenden frischen Preise.",
      price: null,
      stationName: null,
      validUntil: null,
      mapsUrl: null,
      saving: null,
      confidenceLabel: confidenceLabel(undefined, decide),
      biasLine: null,
      learningLine: learningLine(decide),
    };
  }

  const currentPrices = stations
    .filter((item) => item.fresh && item.price != null && Number.isFinite(item.price))
    .map((item) => item.price as number);
  const spread = currentPrices.length
    ? Math.max(...currentPrices) - Math.min(...currentPrices)
    : null;
  const close = spread != null && spread <= 0.015;
  return {
    state: close ? "close" : "compare",
    title: close ? "Kaum Unterschied" : "Preisvergleich",
    // Eine Tatsache, keine Sperrwiederholung: Der Grund der gesperrten
    // Freigabe steht bereits im Statusbanner über der Karte.
    detail: close
      ? "Die frischen Preise liegen eng beieinander."
      : "Günstigster frischer Preis im Vergleich.",
    price: cheapest.price,
    stationName: cheapest.name,
    validUntil: null,
    mapsUrl: cheapest.maps_url ?? null,
    saving: null,
    confidenceLabel: confidenceLabel(undefined, decide),
    biasLine: null,
    learningLine: learningLine(decide),
  };
}

export function getDecisionView(
  overview: OverviewResponse | null,
  offline: boolean,
  stations: Station[] = [],
): DecisionView {
  const decide: DecisionResponse | undefined = overview?.decide;
  const primary = decide?.primary;
  const station = primary?.station;

  if (offline) {
    return {
      state: "offline",
      title: "Offline",
      detail: "Backend nicht erreichbar; angezeigte Daten können veraltet sein.",
      price: station?.price_now ?? null,
      stationName: station?.name ?? null,
      validUntil: null,
      mapsUrl: null,
      saving: null,
      confidenceLabel: "Offline",
      biasLine: "Backend nicht erreichbar — keine Bewertung möglich.",
      learningLine: null,
    };
  }
  if (!primary || !station || !overview) {
    return {
      state: "forecast",
      title: "Keine Prognose",
      detail: "Für diesen Ort und Kraftstoff liegt keine Entscheidung vor.",
      price: null,
      stationName: null,
      validUntil: null,
      mapsUrl: null,
      saving: null,
      confidenceLabel: confidenceLabel(undefined, decide),
      biasLine: null,
      learningLine: learningLine(decide),
    };
  }

  // The server's explicit release gate is authoritative. Never present a
  // wait/refuel action or expected saving from a blocked decision payload.
  if (decide.decision_ready === false || primary.action === "no_advice") {
    return comparisonView(decide, stations);
  }

  const validUntil = decide.valid_until ?? null;
  const saving = primary.expected_saving_eur ?? null;
  if (primary.action === "refuel_now") {
    return {
      state: "refuel",
      title: "Jetzt tanken",
      detail: primary.reason_short || "Der aktuelle Zeitpunkt ist günstig.",
      price: station.price_now,
      stationName: station.name,
      validUntil,
      mapsUrl: station.maps_url ?? null,
      saving,
      confidenceLabel: confidenceLabel(primary.confidence_badge, decide),
      biasLine: biasLine(decide, ""),
      learningLine: learningLine(decide),
    };
  }
  if (primary.action === "wait") {
    return {
      state: "wait",
      title: "Warten",
      detail: primary.reason_short || "Ein späterer Zeitpunkt ist voraussichtlich günstiger.",
      price: station.price_now,
      stationName: station.name,
      validUntil,
      mapsUrl: station.maps_url ?? null,
      saving,
      confidenceLabel: confidenceLabel(primary.confidence_badge, decide),
      biasLine: biasLine(decide, ""),
      learningLine: learningLine(decide),
    };
  }
  if (primary.action === "refuel_elsewhere") {
    return {
      state: "elsewhere",
      title: "Woanders tanken",
      detail:
        primary.reason_short || "Eine andere Station in der Nähe ist nach Fahrtkosten günstiger.",
      price: station.price_now,
      stationName: station.name,
      validUntil,
      mapsUrl: station.maps_url ?? null,
      saving,
      confidenceLabel: confidenceLabel(primary.confidence_badge, decide),
      biasLine: biasLine(decide, ""),
      learningLine: learningLine(decide),
    };
  }
  return comparisonView(decide, stations);
}

export function validityLabel(validUntil: string | null | undefined, now = Date.now()): string {
  if (!validUntil || !Number.isFinite(Date.parse(validUntil))) return "—";
  const left = Date.parse(validUntil) - now;
  if (left <= 0) return "abgelaufen";
  const minutes = Math.ceil(left / 60_000);
  return minutes <= 30
    ? `${minutes} Min. verbleibend`
    : `bis ${new Intl.DateTimeFormat("de-DE", { timeZone: "Europe/Berlin", hour: "2-digit", minute: "2-digit" }).format(new Date(validUntil))}`;
}

/**
 * Alter des Preises, auf dem die Empfehlung beruht.
 *
 * Bevorzugt der Beobachtungszeitpunkt der gelisteten Station (also der echte
 * Messwert); fehlt er, bleibt `—` statt einer erfundenen Frische. Ein
 * `fresh: false` wird zusätzlich ausgewiesen, weil „vor 3 Minuten“ und
 * „vor 3 Minuten, aber als veraltet markiert“ nicht dasselbe sind.
 */
export function priceAgeLabel(
  primary: { station?: { fresh?: boolean } } | null | undefined,
  station: { observed_at?: string | null } | null | undefined,
  now = Date.now(),
): string {
  const age = ageLabel(station?.observed_at ?? null, now);
  if (age === "—") return "—";
  return primary?.station?.fresh === false ? `${age} (nicht frisch)` : age;
}
