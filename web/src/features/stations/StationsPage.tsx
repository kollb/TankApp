import { useCallback, useEffect, useMemo, useState } from "react";
import "leaflet/dist/leaflet.css";
import { Pin, RefreshCw, Route } from "lucide-react";
import { api, buildQuery } from "../../api/client";
import type { DecisionResponse, Fuel, Station, StationsResponse } from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, M3Chip, SegmentedButton } from "../../components/ui/index";
import {
  ageLabel,
  centsPerLiter,
  countLabel,
  euroPerLiter,
  euros,
  kilometers,
  litersLabel,
} from "../../utils/format";
import { StationLeafletMap } from "./StationLeafletMap";
import { referenceStationId } from "./logic";
import { readSelectedStationId, SELECTED_STATION_KEY, writeSelectedStationId } from "./selection";

type NearbyAlternative = NonNullable<DecisionResponse["alternatives_nearby"]>[number];
type SortMode = "price" | "dist" | "net";

const SORT_OPTIONS: Array<{ value: SortMode; label: string }> = [
  { value: "price", label: "Preis" },
  { value: "dist", label: "Distanz" },
  { value: "net", label: "Vorteil" },
];

/** Frische, geöffnete Stationen stehen klar vor veralteten oder geschlossenen. */
function freshnessTier(station: Station): number {
  return station.fresh && station.status !== "closed" ? 0 : 1;
}

const selectedKey = SELECTED_STATION_KEY;
const pinnedKey = "tankapp.v2.stations.pinned";
const stored = (key: string) => {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
};

function queryString(city: string, fuel: Fuel, stationId?: string, liters = 40): string {
  return buildQuery({ fuel, liters, city, station_id: stationId });
}

export function StationsPage() {
  const { city, fuel, refreshKey, activeProfile, profiles, refresh } = useAppContext();
  const active = profiles.find((profile) => profile.id === activeProfile);
  const liters = active?.liters ?? 40;
  const [payload, setPayload] = useState<StationsResponse | null>(null);
  const [decision, setDecision] = useState<DecisionResponse | null>(null);
  const [selected, setSelected] = useState(() => readSelectedStationId() || stored(selectedKey));
  const [pinned, setPinned] = useState(() => stored(pinnedKey));
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [onlyFresh, setOnlyFresh] = useState(false);
  const [sortBy, setSortBy] = useState<SortMode>("price");
  const [compareA, setCompareA] = useState("");
  const [compareB, setCompareB] = useState("");

  // Nur die Stationsliste laden. Den Vorteil nach Fahrtkosten holt der
  // Effekt unten **stationsbezogen** (Referenzstation); ein allgemeiner
  // `/decide` hier wäre ein doppelter, sofort veralteter Request je
  // Filter-/Ortswechsel — auf dem NAS zwei Influx-Reads statt einem.
  useEffect(() => {
    const controller = new AbortController();
    setBusy(true);
    setError(null);
    setPayload(null);
    api
      .get<StationsResponse>(`stations?${queryString(city, fuel)}`, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setPayload(value);
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setError(
          reason instanceof Error ? reason.message : "Stationen konnten nicht geladen werden",
        );
      })
      .finally(() => {
        if (!controller.signal.aborted) setBusy(false);
      });
    return () => controller.abort();
  }, [city, fuel, refreshKey]);

  const stations = payload?.stations ?? [];
  const referenceId = referenceStationId(stations, selected, pinned);
  const reference = stations.find((station) => station.station_id === referenceId) ?? null;
  const alternatives = (decision?.alternatives_nearby ?? []) as NearbyAlternative[];
  const refMatches = decision?.primary?.station?.id === referenceId;
  const selectedAlternative = alternatives.find((alternative) => alternative.station_id === referenceId);

  const nearby = useMemo(() => {
    const filtered = stations.filter(
      (station) =>
        (!onlyFresh || (station.fresh && station.price != null)) &&
        `${station.name} ${station.brand ?? ""} ${station.city ?? ""}`
          .toLowerCase()
          .includes(search.toLowerCase()),
    );
    const altMap = new Map(alternatives.map((a) => [a.station_id, a]));
    return [...filtered].sort((a, b) => {
      // Gruppierung zuerst: frisch und geöffnet vor veraltet/geschlossen.
      const tier = freshnessTier(a) - freshnessTier(b);
      if (tier !== 0) return tier;
      if (sortBy === "dist") {
        const da = a.dist_km ?? Number.POSITIVE_INFINITY;
        const db = b.dist_km ?? Number.POSITIVE_INFINITY;
        return da - db;
      }
      if (sortBy === "net") {
        const altA = altMap.get(a.station_id);
        const altB = altMap.get(b.station_id);
        const netA =
          refMatches && altA?.ref_price_fresh === true && altA.price_fresh === true && typeof altA.net_eur === "number"
            ? altA.net_eur
            : Number.NEGATIVE_INFINITY;
        const netB =
          refMatches && altB?.ref_price_fresh === true && altB.price_fresh === true && typeof altB.net_eur === "number"
            ? altB.net_eur
            : Number.NEGATIVE_INFINITY;
        if (netA !== netB) return netB - netA;
      }
      const pa = a.price ?? a.last_price ?? Number.POSITIVE_INFINITY;
      const pb = b.price ?? b.last_price ?? Number.POSITIVE_INFINITY;
      return pa - pb;
    });
  }, [stations, onlyFresh, search, sortBy, alternatives, refMatches]);

  const onSelect = useCallback((id: string) => {
    setSelected(id);
    writeSelectedStationId(id);
  }, []);

  const togglePin = () => {
    const next = pinned === referenceId ? "" : referenceId;
    setPinned(next);
    try {
      localStorage.setItem(pinnedKey, next);
    } catch {
      /* memory only */
    }
  };

  // Stationsbezogener Vorteil: erst mit bekannter Referenzstation — und dann
  // auch nur diese eine Anfrage. Der frühere, allgemeine `/decide` beim Mount
  // entfällt: Er lief zusätzlich zu diesem und verwarf seine Antwort, sobald
  // die Referenzstation stand (zwei Influx-Reads je Seitenaufruf).
  useEffect(() => {
    if (!referenceId) {
      setDecision(null);
      setDecisionError(null);
      return;
    }
    const controller = new AbortController();
    setDecisionError(null);
    void api
      .get<DecisionResponse>(`decide?${queryString(city, fuel, referenceId, liters)}`, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setDecision(result);
        setDecisionError(null);
      })
      .catch(() => {
        if (!controller.signal.aborted) setDecisionError("Vorteil nach Fahrtkosten gerade nicht verfügbar.");
      });
    return () => controller.abort();
  }, [referenceId, city, fuel, liters, refreshKey]);

  const first = stations.find((station) => station.station_id === compareA) ?? null;
  const second = stations.find((station) => station.station_id === compareB) ?? null;
  const firstPrice = first?.price ?? null;
  const secondPrice = second?.price ?? null;
  const priceDelta =
    firstPrice != null && secondPrice != null ? (secondPrice - firstPrice) * 100 : null;
  const advantage =
    firstPrice != null && secondPrice != null ? (firstPrice - secondPrice) * liters : null;

  return (
    <div className="stations-page">
      {error && <div className="status-banner" role="alert">{error}</div>}
      {decisionError && <p className="muted-line" role="status">{decisionError}</p>}

      <div className="stations-toolbar">
        <label className="sr-only" htmlFor="station-search">Station suchen</label>
        <input
          id="station-search"
          className="text-input"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Station suchen"
        />
        <M3Chip
          tone={onlyFresh ? "go" : "neutral"}
          selected={onlyFresh}
          onClick={() => setOnlyFresh((value) => !value)}
        >
          Nur frische Preise
        </M3Chip>
        <SegmentedButton
          options={SORT_OPTIONS}
          value={sortBy}
          onChange={setSortBy}
          ariaLabel="Sortierung wählen"
          size="sm"
        />
        <button
          type="button"
          className="icon-button"
          onClick={refresh}
          aria-label="Stationen aktualisieren"
          title="Aktualisieren"
        >
          <RefreshCw size={16} />
        </button>
        <span className="muted-line numeric">
          {busy ? "Lädt …" : `${countLabel(nearby.length)} Stationen`}
        </span>
      </div>

      <div className="stations-layout">
        <M3Card
          eyebrow="Preis-Atlas"
          title="Stationen"
          className="station-list-card"
          actions={
            <M3Chip tone={reference?.fresh ? "go" : "neutral"}>
              Referenz {reference?.name ?? "—"}
            </M3Chip>
          }
        >
          {nearby.length ? (
            <div className="station-list" role="list">
              {nearby.map((station) => {
                const alternative = alternatives.find(
                  (item) => item.station_id === station.station_id,
                );
                const freshNetAllowed = Boolean(
                  refMatches &&
                    alternative?.ref_price_fresh === true &&
                    alternative.price_fresh === true &&
                    typeof alternative.net_eur === "number" &&
                    Number.isFinite(alternative.net_eur),
                );
                const staleServerNet = Boolean(
                  refMatches &&
                    alternative?.ref_price_fresh === true &&
                    alternative.price_fresh === false &&
                    typeof alternative.net_eur === "number" &&
                    Number.isFinite(alternative.net_eur),
                );
                const statusDotClass = station.fresh && station.status === "open"
                  ? "online"
                  : station.status === "closed"
                    ? "offline"
                    : "";

                return (
                  <button
                    type="button"
                    key={station.station_id}
                    role="listitem"
                    className={`station-row ${station.station_id === selected ? "chosen" : ""}`}
                    onClick={() => onSelect(station.station_id)}
                  >
                    <span className="station-row-main">
                      <span className="station-name-line">
                        <span className={`status-dot ${statusDotClass}`} aria-hidden="true" />
                        <strong>{station.name}</strong>
                      </span>
                      <small>
                        {station.brand ?? station.city} · {kilometers(station.dist_km)}
                      </small>
                    </span>
                    <span className="station-row-price">
                      <strong className="numeric">
                        {euroPerLiter(station.price ?? station.last_price)}
                      </strong>
                      <small>
                        {station.fresh ? ageLabel(station.observed_at) : "Preis nicht frisch"}
                      </small>
                    </span>
                    <span className="station-net">
                      {freshNetAllowed ? (
                        <>
                          <strong className="numeric">{euros(alternative?.net_eur)}</strong>
                          <small>Vorteil nach Fahrtkosten</small>
                        </>
                      ) : staleServerNet ? (
                        <>
                          <strong className="numeric">{euros(alternative?.net_eur)}</strong>
                          <small>Serverpreis nicht frisch</small>
                        </>
                      ) : (
                        <>
                          <strong className="numeric">
                            {station.price == null ? euroPerLiter(station.last_price) : "—"}
                          </strong>
                          <small>
                            {station.price == null ? "Letzter Preis · Vergleich" : "ohne Umweg"}
                          </small>
                        </>
                      )}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : (
            <div className="empty-state">
              {busy ? "Stationen werden geladen …" : "Keine Stationen gefunden."}
            </div>
          )}
        </M3Card>

        <div className="stations-side">
          <M3Card
            eyebrow="Standorte"
            title="Karte"
            className="station-map-card"
            actions={<M3Chip tone="neutral">{city || "Alle Städte"}</M3Chip>}
          >
            <StationLeafletMap
              stations={stations}
              anchors={payload?.anchors}
              city={city || reference?.city || ""}
              selectedId={selected}
              referenceId={referenceId}
              onSelect={onSelect}
            />
            <div className="map-caption">
              OpenStreetMap · Pins öffnen Stationsdetails; Auswahl wird als Referenz gesetzt.
            </div>
          </M3Card>

          <M3Card
            surface="default"
            eyebrow="Detail"
            title={reference?.name ?? "Station wählen"}
            className="station-detail-card"
            actions={
              <M3Chip
                tone={pinned === referenceId && Boolean(referenceId) ? "go" : "neutral"}
                selected={pinned === referenceId && Boolean(referenceId)}
                icon={<Pin size={14} />}
                onClick={togglePin}
                disabled={!referenceId}
              >
                {pinned === referenceId && referenceId ? "Angeheftet" : "Anheften"}
              </M3Chip>
            }
          >
            {reference ? (
              <>
                <div className="detail-kpis">
                  <div>
                    <small>Preis</small>
                    <strong className="numeric">
                      {euroPerLiter(reference.price ?? reference.last_price)}
                    </strong>
                  </div>
                  <div>
                    <small>Entfernung</small>
                    <strong className="numeric">{kilometers(reference.dist_km)}</strong>
                  </div>
                  <div>
                    <small>Stand</small>
                    <strong>{ageLabel(reference.observed_at)}</strong>
                  </div>
                </div>
                <div className="detail-actions">
                  {reference.maps_url && (
                    <a
                      className="primary-action"
                      href={reference.maps_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      <Route size={14} /> Route
                    </a>
                  )}
                  {refMatches &&
                  selectedAlternative?.ref_price_fresh === true &&
                  selectedAlternative.price_fresh === true &&
                  typeof selectedAlternative.net_eur === "number" &&
                  Number.isFinite(selectedAlternative.net_eur) ? (
                    <M3Chip tone="go">
                      {euros(selectedAlternative.net_eur)} Vorteil nach Fahrtkosten inkl. Umweg
                    </M3Chip>
                  ) : (
                    <M3Chip tone="neutral">Reiner Preisvergleich</M3Chip>
                  )}
                </div>
              </>
            ) : (
              <div className="empty-state">Kein Referenzpreis verfügbar.</div>
            )}
          </M3Card>

          <M3Card
            eyebrow="Direktvergleich"
            title="A gegen B"
            className="compare-card"
          >
            <details className="compare-details">
              <summary>Zwei Stationen direkt vergleichen</summary>
              <div className="compare-selects">
              <label>
                Station A
                <select
                  aria-label="Station A"
                  value={compareA}
                  onChange={(event) => setCompareA(event.target.value)}
                >
                  <option value="">Station wählen</option>
                  {stations.map((station) => (
                    <option key={station.station_id} value={station.station_id}>
                      {station.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Station B
                <select
                  aria-label="Station B"
                  value={compareB}
                  onChange={(event) => setCompareB(event.target.value)}
                >
                  <option value="">Station wählen</option>
                  {stations.map((station) => (
                    <option key={station.station_id} value={station.station_id}>
                      {station.name}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="compare-results">
              <span>Preisdifferenz B−A</span>
              <strong className="numeric">{centsPerLiter(priceDelta)}</strong>
              <span>Vorteil bei {litersLabel(liters, 0)} (vor Umweg)</span>
              <strong className="numeric">{euros(advantage)}</strong>
              <span>Umweg B</span>
              <strong className="numeric">
                {typeof second?.detour_km === "number" ? kilometers(second.detour_km) : "—"}
              </strong>
            </div>
            </details>
          </M3Card>
        </div>
      </div>
    </div>
  );
}
