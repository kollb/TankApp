import type { DecisionResponse, OverviewResponse, Station } from "../../api/types";
import { ageLabel, centsPerLiter, clockLabel, countLabel, deNumber, euroPerLiter } from "../../utils/format";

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
  quality_missing: "Prognosegüte wird noch aufgebaut.",
  m7_pending: "Statistische Freigabe fehlt.",
  regime_check_pending: "Marktregel: Prüfung offen.",
  price_step: "Steueränderung: Neues Preisniveau noch nicht stabil.",
  price_cap_unknown:
    "Höchstpreis ist aktiv, aber der amtliche Wert fehlt — keine Handlungsempfehlung.",
  price_cap_stale:
    "Höchstpreis ist aktiv, aber der amtliche Wert ist veraltet — keine Handlungsempfehlung.",
  price_cap_exceeded:
    "Stationspreis liegt über dem geltenden Höchstpreis — keine Handlungsempfehlung.",
  paths_invalid: "Prognosepfade unvollständig.",
  paths_missing: "Keine vollständigen Prognosepfade verfügbar.",
  forecast_missing: "Für diese Station liegt noch keine Prognose vor.",
  price_stale: "Aktueller Preis ist veraltet.",
  price_missing: "Für diese Station fehlt ein aktueller Preis.",
  station_unusable: "Station ist geschlossen oder nicht nutzbar.",
  data_stale: "Eingangsdaten der Prognose sind veraltet.",
  forecast_expired: "Prognosezeitraum ist abgelaufen.",
  station_closed: "Station ist derzeit geschlossen.",
  stale_data_at_origin: "Modelldaten sind veraltet.",
  model_not_released: "Modellpfad ist nicht für Entscheidungen freigegeben.",
  quality_gate: "Prognosegüte liegt derzeit unter dem Freigabeschwellenwert.",
  origin_unknown: "Datenherkunft der Prognose unbekannt.",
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

export function isDecisionReleased(
  decide: DecisionResponse | undefined | null,
  now = Date.now(),
): boolean {
  const expectedPrice = decide?.primary?.recommended_window?.expected_price;
  const rawValidity = decide?.valid_until;
  const validUntil = typeof rawValidity === "string" ? Date.parse(rawValidity) : NaN;
  return (
    decide?.decision_ready === true &&
    recommendationWindowMode(decide) === "advice" &&
    typeof expectedPrice === "number" &&
    Number.isFinite(expectedPrice) &&
    Number.isFinite(validUntil) &&
    validUntil > now
  );
}

export function formatBlockingReason(
  reason: string | null | undefined,
  fallback = "Modell derzeit ohne belastbare Empfehlung.",
): string {
  if (!reason) return fallback;
  if (reason in BLOCKING_REASON_LABELS) return BLOCKING_REASON_LABELS[reason];
  // Zwei unbekannte Codes dürfen nicht als zwei gleiche Zeilen erscheinen.
  if (/^[a-z0-9_]+$/.test(reason)) return `Weiterer Sperrgrund (${reason}).`;
  return reason;
}

export function blockingReasonItems(reasons: string[] | null | undefined): Array<{
  code: string;
  text: string;
  detail: string | null;
}> {
  return (reasons ?? [])
    .filter((reason) => typeof reason === "string" && reason.trim().length > 0)
    .slice(0, 2)
    .map((code) => ({
      code,
      text: code === "regime_check_pending"
        ? "Marktregel"
        : code === "m7_pending"
          ? "Statistik"
          : formatBlockingReason(code)
            .replace(/ — (?:reiner Preisvergleich aktiv|Freigabe gesperrt)\.$/, "")
            .replace(/\.$/, ""),
      detail: code === "regime_check_pending"
        ? "Prüfung offen."
        : code === "m7_pending"
          ? "Brier-Skill noch nicht sicher besser als Vergleich."
          : null,
    }));
}

export function khpvBanner(
  khpv: DecisionResponse["khpv"] | null | undefined,
  fuel: string | null | undefined,
): { tone: "neutral" | "warn" | "risk"; text: string } | null {
  if (!khpv || khpv.mode === "off") return null;
  const fuelLabel = fuel === "e5" ? "E5" : fuel === "diesel" ? "Diesel" : "E10";
  if (khpv.mode === "observe") {
    return {
      tone: "neutral",
      text: "Höchstpreis wird beobachtet (noch nicht freigegeben).",
    };
  }
  if (khpv.active && khpv.cap_known && typeof khpv.cap_eur_l === "number") {
    const cap = khpv.cap_eur_l.toLocaleString("de-DE", {
      minimumFractionDigits: 3,
      maximumFractionDigits: 3,
    });
    const from =
      typeof khpv.cap_valid_from === "string" && khpv.cap_valid_from
        ? `, ab ${khpv.cap_valid_from.replace("T", " ")}`
        : "";
    return {
      tone: "warn",
      text: `Höchstpreis gilt: ${cap} €/L (${fuelLabel})${from}.`,
    };
  }
  if (khpv.active && !khpv.cap_known) {
    return {
      tone: "risk",
      text: "Höchstpreis ist aktiv, amtlicher Wert fehlt — keine Handlungsempfehlung.",
    };
  }
  return null;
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
    return `Kalibriert (${countLabel(calibrationSample(decide) ?? target)} / ${countLabel(target)} Tage) — Prognose gilt als belastbar.`;
  }
  const sample = calibrationSample(decide);
  if (sample == null) return null;
  return `Vorhersage wird noch anhand echter Tankdaten verfeinert (${countLabel(sample)} von ${countLabel(target)} Tagen gesammelt).`;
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

export const BIAS_TOLERANCE_CT = 0.5;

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
  formatClock: (iso: string | null | undefined) => string = clockLabel,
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

/**
 * Die drei Fragen bei **gesperrter** Freigabe — ehrlich getrennt.
 *
 * `decision_ready === false` heißt nicht „keine Information“. Es heißt: Die
 * App darf keine Handlung empfehlen. Antworten kann sie trotzdem, und zwar
 * getrennt nach Beweisart:
 *
 * a) **Preis-Einordnung jetzt** — reiner Marktvergleich der beobachteten
 *    Preise („was kostet es gerade, und wie steht das im Feld?“). Keine
 *    Modellprognose, kein Vorteil.
 * b) **Hier oder woanders?** — nur wenn **beide** Preise frisch sind; ein
 *    abgelaufener Preis darf keine Fahrt auslösen. Ohne Fahrtkosten, ohne
 *    Empfehlung.
 * c) **Heute oder später?** — die Warte-Empfehlung bleibt **pausiert** und
 *    nennt **genau einen** Grund. Das Gate wird nie umgangen: Es entsteht
 *    keine Warte-Aussage aus einer gesperrten Entscheidung.
 */
export interface BlockedAnswersView {
  price: { kicker: string; title: string; value: string; detail: string; paused: boolean };
  detour: { kicker: string; title: string; value: string; detail: string; paused: boolean };
  wait: { kicker: string; title: string; value: string; detail: string; paused: boolean };
}

const finiteNumber = (value: unknown): number | null =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

/** Der Preis, den die Seite **tatsächlich** zeigt — Basis aller drei Antworten. */
export interface BlockedAnswersSubject {
  stationId?: string | null;
  name?: string | null;
  price?: number | null;
  fresh?: boolean;
}

const DETOUR_TITLE = "Hier oder woanders?";
const WAIT_TITLE = "Heute oder später?";

export function blockedAnswers(
  decide: DecisionResponse | undefined | null,
  stations: Station[] = [],
  subject: BlockedAnswersSubject = {},
): BlockedAnswersView | null {
  const primary = decide?.primary;
  if (!primary) return null;
  if (decide?.decision_ready !== false && primary.action !== "no_advice") return null;

  // Dieselbe Preisbasis wie Waage und Kacheln: In der gesperrten Ansicht zeigt
  // die Übersicht den günstigsten frischen Preis, nicht zwingend den der
  // Primärstation. Zwei verschiedene Zahlen auf einem Bildschirm wären ein
  // Fehler, kein Detail.
  const stationId = subject.stationId ?? primary.station?.id ?? null;
  const name = subject.name ?? primary.station?.name ?? null;
  const ownPrice = finiteNumber(subject.price)
    ?? finiteNumber(primary.station?.price_now);
  const ownFresh = subject.fresh === true;

  const fresh = stations.filter(
    (item) => item.fresh === true && finiteNumber(item.price) !== null,
  );
  const cheaper = ownPrice === null
    ? []
    : fresh.filter((item) => (item.price as number) < ownPrice - 1e-9);
  const rank = ownPrice === null
    ? "Kein Preis verfügbar — Einordnung folgt mit der ersten Meldung."
    : ownFresh
      ? fresh.length === 0
        ? "Kein frischer Vergleichspreis im Feld."
        : cheaper.length === 0
          ? `Günstigster der ${countLabel(fresh.length)} frischen Preise im Vergleich.`
          : `${countLabel(cheaper.length)} von ${countLabel(fresh.length)} frischen Preisen sind günstiger.`
      : "Preis nicht frisch — kein Rang im Feld.";
  const priceDetail = name ? `${name} · ${rank}` : rank;

  // b) Nur mit zwei **frischen** Preisen; sonst pausiert mit einem Grund.
  const alternate = fresh.find((item) => item.station_id !== stationId);
  const bothFresh = ownFresh && alternate !== undefined && ownPrice !== null;
  const detourValue = bothFresh ? euroPerLiter(alternate!.price as number) : "—";
  const detourDetail = bothFresh
    ? `Bei ${alternate!.name} — Preisvergleich ohne Fahrtkosten und ohne Freigabe.`
    : !ownFresh
      ? "Eigener Preis nicht frisch — Vergleich pausiert."
      : "Keine zweite frische Station — Vergleich pausiert.";

  // c) Genau ein Grund; das Gate bleibt geschlossen.
  const reasonCode = decide?.blocking_reasons?.find(
    (code) => typeof code === "string" && code.trim().length > 0,
  );
  const reason = reasonCode
    ? formatBlockingReason(reasonCode)
    : "Freigabe steht aus — Grund nicht gemeldet.";

  return {
    price: {
      kicker: "Marktvergleich · keine Prognose",
      title: "Preis-Einordnung jetzt",
      value: ownPrice === null ? "—" : euroPerLiter(ownPrice),
      detail: priceDetail,
      paused: ownFresh !== true,
    },
    detour: {
      kicker: "Preisvergleich · ohne Fahrtkosten",
      title: DETOUR_TITLE,
      value: detourValue,
      detail: detourDetail,
      paused: !bothFresh,
    },
    wait: {
      kicker: "Warte-Empfehlung · pausiert",
      title: WAIT_TITLE,
      value: "Pausiert",
      detail: reason,
      paused: true,
    },
  };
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
    ? `${countLabel(minutes)} Min. verbleibend`
    : `bis ${clockLabel(validUntil)}`;
}

/**
 * Alter der Messung, auf der der angezeigte Preis beruht.
 *
 * Grundlage ist ausschließlich der Beobachtungszeitpunkt der gelisteten
 * Station — der echte Messwert aus `/stations`. Fehlt er, bleibt `—` statt
 * einer erfundenen Frische. Ein früherer Entwurf las zusätzlich
 * `decide.primary.station.fresh`; dieses Feld sendet der Server **nicht**,
 * der „nicht frisch“-Zweig wäre also in der App nie sichtbar gewesen (nur der
 * Unit-Test konnte ihn herstellen) und ist deshalb entfernt.
 */
export function priceAgeLabel(
  station: { observed_at?: string | null } | null | undefined,
  now = Date.now(),
): string {
  return ageLabel(station?.observed_at ?? null, now);
}
