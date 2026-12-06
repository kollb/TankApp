import { useState } from "react";
import { ArrowUpRight, CalendarClock, Clock3, FlaskConical, HelpCircle, Info, Loader2, MapPin, ShieldCheck, WifiOff } from "lucide-react";
import type { OverviewResponse, Station } from "../../api/types";
import { clockLabel, centsPerLiter, euroPerLiter, euros, kilometers } from "../../utils/format";
import { M3Card, M3Chip } from "../../components/ui/index";
import type { OverviewState } from "../../state/useOverview";
import {
  formatBlockingReason,
  getDecisionView,
  priceAgeLabel,
  priceBias,
  validityLabel,
} from "./decision";
import { PriceHistoryChart } from "./PriceHistoryChart";
import { TopStationsCard } from "./TopStationsCard";
import { MarketContextCard } from "./MarketContextCard";
import { writeSelectedStationId } from "../stations/selection";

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
        <Loader2 size={15} className="status-banner-icon spin-icon" aria-hidden="true" />
        <span>Daten werden geladen …</span>
      </div>
    );
  }
  const decision = overview?.decide;
  const blocked = decision?.decision_ready === false || decision?.primary?.action === "no_advice";
  const regime = decision?.regime_notice?.active ? decision.regime_notice.message : null;
  // Eine Aussage pro Lage: Offline, gesperrte Freigabe und Regimehinweis
  // stehen hier. Gibt es gar keine Entscheidung, sagt das die Karte selbst
  // („Keine Prognose“) — das Banner bleibt dann stiller Platzhalter, statt
  // denselben Satz ein zweites Mal zu zeigen.
  const text = offline
    ? `Backend offline — ${error ?? "angezeigte Daten können veraltet sein."}`
    : blocked
      ? formatBlockingReason(decision?.blocking_reasons?.[0])
      : regime
        ? regime
        : null;
  if (!text) {
    // Keep the status slot stable after the initial loading banner disappears;
    // collapsing it shifts the overview grid and contributes to Lighthouse CLS.
    return <div className="status-banner status-banner-placeholder" aria-hidden="true" />;
  }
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
  onOpenLab,
}: {
  overview: OverviewState;
  state: ReturnType<typeof getDecisionView>;
  offline: boolean;
  stations: Station[];
  stationsLoading: boolean;
  onOpenLab: (anchor: "lab-status" | "lab-calibration" | "lab-heatmap") => void;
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
  const decide = overview.overview?.decide;
  // „Lernphase · Roh-Prognose“ nur, solange das Gate nachweislich sammelt —
  // ohne `calibrated`-Feld wird keine Einordnung behauptet.
  const confidence =
    !initialLoading && decide && (typeof decide.calibrated === "boolean" || primary?.confidence_badge)
      ? state.confidenceLabel
      : null;
  const showLearning = !initialLoading && Boolean(state.learningLine || state.biasLine);
  const matchedStation = primary?.station?.id
    ? stations.find((item) => item.station_id === primary.station.id)
    : undefined;
  const distKm = !initialLoading ? (primary?.station?.dist_km ?? matchedStation?.dist_km) : undefined;
  // Erreichbarer Vorteil in zwei Einheiten: Ersparnis in Euro (Kachel) und
  // der Preisvorteil je Liter in ct/L gegenüber jetzt (Unterzeile).
  const advantageCt = !initialLoading
    ? priceBias(
        primary?.action,
        primary?.station?.price_now ?? null,
        primary?.recommended_window?.expected_price ?? null,
      )
    : null;

  return (
    <M3Card tone={tone} className="decision-card">
      <div className="card-kicker">
        <M3Chip tone={tone}>
          {initialLoading ? (
            <>
              <Loader2 size={12} className="spin-icon" aria-hidden="true" />
              <span>Wird geladen</span>
            </>
          ) : (
            STATE_CHIP_LABELS[state.state]
          )}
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
          {initialLoading ? (
            <span className="skeleton-bar skeleton-kpi" aria-hidden="true" />
          ) : state.saving != null && state.saving > 0 ? (
            <>
              <span className="hero-kpi-main decision-metric numeric">ca. {euros(state.saving)} sparen</span>
              <span className="hero-kpi-sub numeric">
                {advantageCt != null && Number.isFinite(advantageCt)
                  ? `${centsPerLiter(Math.abs(advantageCt))} · `
                  : ""}
                Bestpreis {euroPerLiter(state.price)}
              </span>
            </>
          ) : (
            <span className="hero-kpi-main decision-metric numeric">
              {euroPerLiter(state.price)}
            </span>
          )}
        </div>
      </div>

      <div className="decision-meta">
        {initialLoading ? (
          <span className="skeleton-bar skeleton-meta" aria-hidden="true" />
        ) : (
          <span>
            <MapPin size={14} />
            {state.stationName ?? "Station —"}
            {distKm != null && Number.isFinite(distKm) ? ` · ${kilometers(distKm)}` : ""}
            {!initialLoading && state.stationName
              ? ` · Preis ${priceAgeLabel(primary, matchedStation)}`
              : ""}
          </span>
        )}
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

      <div className="decision-learning" aria-hidden={!showLearning}>
        {showLearning && state.biasLine && (
          <p className="decision-bias" data-testid="decision-bias">
            <Info size={14} aria-hidden="true" />
            <span>{state.biasLine}</span>
          </p>
        )}
        {showLearning && state.learningLine && (
          <p className="muted-line learning-status" data-testid="decision-learning">
            {state.learningLine}
          </p>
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
        <button
          className="ghost-action"
          type="button"
          onClick={() => onOpenLab("lab-calibration")}
        >
          <FlaskConical size={15} />
          Details &amp; Modell-Status im Labor
        </button>
      </div>

      {whyOpen && (
        <div className="decision-why">
          <p>{primary?.reason_short || state.detail}</p>
        </div>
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
  navigate: (tab: "stationen" | "labor", anchor?: string) => void;
}) {
  const decision = getDecisionView(data.overview, data.offline, stations);
  const selectStation = (stationId: string) => {
    // selection still switches tab; the chart reads the same key.
    writeSelectedStationId(stationId);
  };

  return (
    <div className="overview-page">
      <StatusBanner
        overview={data.overview}
        loading={data.loading}
        offline={data.offline}
        error={data.error}
      />
      {/*
        Eine flache Grid-Ebene statt zweier Spalten-Wrapper: Auf 390×844
        entscheidet die Flussreihenfolge, was im ersten Bildschirm steht.
        Empfehlung → Top-Stationen → Verlauf → Marktkontext, damit Preis,
        Vorteil, Preisalter und die günstigsten Stationen ohne Scrollen
        sichtbar sind; auf großen Bildschirmen setzen die Grid-Areas die
        bisherige Zwei-Spalten-Anordnung wiederher.
      */}
      <div className="overview-grid">
        <HeroDecisionCard
          overview={data}
          state={decision}
          offline={data.offline}
          stations={stations}
          stationsLoading={stationsLoading}
          onOpenLab={(anchor) => navigate("labor", anchor)}
        />
        <TopStationsCard
          stations={stations}
          decision={data.overview?.decide}
          loading={stationsLoading}
          navigate={navigate}
          onSelectStation={selectStation}
        />
        <PriceHistoryChart overview={data.overview} stations={stations} loading={data.loading} />
        <MarketContextCard overview={data.overview} stations={stations} />
      </div>
    </div>
  );
}
