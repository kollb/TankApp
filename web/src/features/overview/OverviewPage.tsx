import { useState } from "react";
import { ArrowUpRight, CalendarClock, Clock3, HelpCircle, Info, MapPin, ShieldCheck, WifiOff } from "lucide-react";
import type { OverviewResponse, Station } from "../../api/types";
import { clockLabel, euroPerLiter, euros, kilometers } from "../../utils/format";
import { M3Card, M3Chip } from "../../components/ui/index";
import type { OverviewState } from "../../state/useOverview";
import { formatBlockingReason, getDecisionView, validityLabel } from "./decision";
import { PriceHistoryChart } from "./PriceHistoryChart";
import { TopStationsCard } from "./TopStationsCard";
import { MarketContextCard } from "./MarketContextCard";

function StatusBanner({
  overview,
  loading,
  offline,
  error,
}: {
  overview: OverviewResponse | null;
  loading: boolean;
  offline: boolean;
  error: string | null;
}) {
  if (loading && !overview && !offline) {
    return (
      <div className="status-banner" role="status">
        <Info size={15} className="status-banner-icon" aria-hidden="true" />
        <span>Status wird geprüft …</span>
      </div>
    );
  }
  const decision = overview?.decide;
  const blocked = decision?.decision_ready === false || decision?.primary?.action === "no_advice";
  const regime = decision?.regime_notice?.active ? decision.regime_notice.message : null;
  const text = offline
    ? `Backend offline — ${error ?? "angezeigte Daten können veraltet sein."}`
    : blocked
      ? formatBlockingReason(decision?.blocking_reasons?.[0])
      : regime
        ? regime
        : !decision?.primary
          ? "Keine Prognose verfügbar."
          : null;
  if (!text) return null;
  const bannerClass = offline
    ? "status-banner status-banner-risk"
    : regime || blocked
      ? "status-banner status-banner-info"
      : "status-banner";
  const Icon = offline ? WifiOff : Info;
  return (
    <div className={bannerClass} role="status" title={text}>
      <Icon size={15} className="status-banner-icon" aria-hidden="true" />
      <span>{text}</span>
    </div>
  );
}

const CONFIDENCE_LABELS: Record<"high" | "medium" | "low", string> = {
  high: "sehr sicher",
  medium: "ziemlich sicher",
  low: "kaum einschätzbar",
};

const STATE_CHIP_LABELS: Record<ReturnType<typeof getDecisionView>["state"], string> = {
  refuel: "Jetzt tanken",
  wait: "Warten",
  elsewhere: "Woanders tanken",
  close: "Kaum Unterschied",
  compare: "Preisvergleich",
  forecast: "Keine Prognose",
  offline: "Offline",
};

function HeroDecisionCard({
  overview,
  state,
  offline,
  stations,
  stationsLoading,
}: {
  overview: OverviewState;
  state: ReturnType<typeof getDecisionView>;
  offline: boolean;
  stations: Station[];
  stationsLoading: boolean;
}) {
  const [whyOpen, setWhyOpen] = useState(false);
  const initialLoading =
    !offline &&
    ((overview.loading && !overview.overview) || (stationsLoading && stations.length === 0));
  const blocksWait = Boolean(overview.overview?.decide?.tank?.blocks_wait);
  const tone = initialLoading
    ? "neutral"
    : state.state === "refuel"
      ? (blocksWait ? "risk" : "go")
      : state.state === "wait" || state.state === "elsewhere"
        ? "wait"
        : state.state === "offline"
          ? "risk"
          : "neutral";
  const expiry = initialLoading ? "—" : validityLabel(state.validUntil);
  const primary = overview.overview?.decide?.primary;
  const confidence = !initialLoading && primary?.confidence_badge ? CONFIDENCE_LABELS[primary.confidence_badge] : null;
  const matchedStation = primary?.station?.id
    ? stations.find((item) => item.station_id === primary.station.id)
    : undefined;
  const distKm = !initialLoading ? (primary?.station?.dist_km ?? matchedStation?.dist_km) : undefined;

  return (
    <M3Card tone={tone} className="decision-card">
      <div className="card-kicker">
        <M3Chip tone={tone}>
          {initialLoading ? "Wird geladen" : STATE_CHIP_LABELS[state.state]}
        </M3Chip>
        <span className="validity-badge numeric">
          <Clock3 size={13} />
          {expiry}
        </span>
      </div>

      <div className="hero-decision-head">
        <div>
          <h2>{initialLoading ? "Empfehlung wird geladen …" : state.title}</h2>
          <p className="decision-detail">
            {initialLoading ? "Aktuelle Stationspreise und Prognose werden abgerufen." : state.detail}
          </p>
        </div>
        <div className="hero-kpi-block">
          {!initialLoading && state.saving != null && state.saving > 0 ? (
            <>
              <span className="hero-kpi-main decision-metric numeric">ca. {euros(state.saving)} sparen</span>
              <span className="hero-kpi-sub numeric">Bestpreis {euroPerLiter(state.price)}</span>
            </>
          ) : (
            <span className="hero-kpi-main decision-metric numeric">
              {initialLoading ? "—" : euroPerLiter(state.price)}
            </span>
          )}
        </div>
      </div>

      <div className="decision-meta">
        <span>
          <MapPin size={14} />
          {initialLoading ? "Station —" : (state.stationName ?? "Station —")}
          {distKm != null && Number.isFinite(distKm) ? ` · ${kilometers(distKm)}` : ""}
        </span>
        {!initialLoading &&
          overview.overview?.decide?.decision_ready !== false &&
          primary?.recommended_window?.start &&
          primary?.recommended_window?.end && (
            <span>
              <CalendarClock size={14} />
              {`${clockLabel(primary.recommended_window.start)}–${clockLabel(primary.recommended_window.end)} Uhr`}
            </span>
          )}
        {confidence && (
          <span>
            <ShieldCheck size={14} />
            {confidence}
          </span>
        )}
      </div>

      <div className="decision-actions">
        {!initialLoading && state.mapsUrl && (
          <a className="primary-action" href={state.mapsUrl} target="_blank" rel="noreferrer">
            Route <ArrowUpRight size={15} />
          </a>
        )}
        <button
          className={!initialLoading && state.mapsUrl ? "secondary-action" : "primary-action"}
          type="button"
          aria-expanded={whyOpen}
          onClick={() => setWhyOpen((open) => !open)}
        >
          <HelpCircle size={15} />
          Warum?
        </button>
      </div>

      {whyOpen && (
        <p className="decision-why">{primary?.reason_short || state.detail}</p>
      )}
      {!overview.loading && !stationsLoading && stations.length === 0 && !offline && (
        <span className="muted-line">Stationsdaten noch nicht verfügbar</span>
      )}
    </M3Card>
  );
}

export function OverviewPage({
  data,
  stations,
  stationsLoading = false,
  navigate,
}: {
  data: OverviewState;
  stations: Station[];
  stationsLoading?: boolean;
  navigate: (tab: "stationen") => void;
}) {
  const decision = getDecisionView(data.overview, data.offline, stations);
  const selectStation = (stationId: string) => {
    try {
      localStorage.setItem("tankapp.v2.stations.selected", stationId);
    } catch {
      // selection still switches tab
    }
  };

  return (
    <div className="overview-page">
      <StatusBanner
        overview={data.overview}
        loading={data.loading}
        offline={data.offline}
        error={data.error}
      />
      <div className="overview-grid">
        <div className="overview-primary">
          <HeroDecisionCard
            overview={data}
            state={decision}
            offline={data.offline}
            stations={stations}
            stationsLoading={stationsLoading}
          />
          <PriceHistoryChart overview={data.overview} loading={data.loading} />
        </div>
        <div className="overview-secondary">
          <TopStationsCard
            stations={stations}
            decision={data.overview?.decide}
            loading={stationsLoading}
            navigate={navigate}
            onSelectStation={selectStation}
          />
          <MarketContextCard overview={data.overview} stations={stations} />
        </div>
      </div>
    </div>
  );
}
