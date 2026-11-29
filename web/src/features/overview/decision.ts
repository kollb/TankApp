import type { DecisionResponse, OverviewResponse, Station } from "../../api/types";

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

export function formatBlockingReason(
  reason: string | null | undefined,
  fallback = "Modell derzeit ohne belastbare Empfehlung.",
): string {
  if (!reason) return fallback;
  if (reason in BLOCKING_REASON_LABELS) return BLOCKING_REASON_LABELS[reason];
  if (/^[a-z0-9_]+$/.test(reason)) return fallback;
  return reason;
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
      detail: formatBlockingReason(
        decide?.blocking_reasons?.[0],
        "Noch keine ausreichenden frischen Preise.",
      ),
      price: null,
      stationName: null,
      validUntil: null,
      mapsUrl: null,
      saving: null,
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
    detail: close
      ? "Die frischen Preise liegen eng beieinander."
      : formatBlockingReason(
          decide?.blocking_reasons?.[0],
          "Keine belastbare Tankempfehlung; günstigster frischer Preis im Vergleich.",
        ),
    price: cheapest.price,
    stationName: cheapest.name,
    validUntil: null,
    mapsUrl: cheapest.maps_url ?? null,
    saving: null,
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
    };
  }
  if (primary.action === "refuel_elsewhere") {
    return {
      state: "elsewhere",
      title: "Woanders tanken",
      detail: primary.reason_short || "Eine andere Station in der Nähe ist netto günstiger.",
      price: station.price_now,
      stationName: station.name,
      validUntil,
      mapsUrl: station.maps_url ?? null,
      saving,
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
