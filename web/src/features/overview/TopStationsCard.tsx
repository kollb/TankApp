import { useMemo } from "react";
import { ArrowUpRight, Fuel, Loader2 } from "lucide-react";
import type { DecisionResponse, Station } from "../../api/types";
import { M3Card } from "../../components/ui/index";
import { centsPerLiter, euroPerLiter, euros, kilometers } from "../../utils/format";

export interface TopStationsCardProps {
  stations: Station[];
  decision: DecisionResponse | undefined;
  loading?: boolean;
  navigate: (tab: "stationen") => void;
  onSelectStation?: (stationId: string) => void;
}

export function TopStationsCard({
  stations,
  decision,
  loading = false,
  navigate,
  onSelectStation,
}: TopStationsCardProps) {
  const rows = useMemo(
    () =>
      stations
        .filter(
          (station) =>
            station.fresh && station.price != null && Number.isFinite(station.price),
        )
        .sort((a, b) => a.price! - b.price!)
        .slice(0, 5),
    [stations],
  );

  const baseline = rows[0]?.price ?? null;

  return (
    <M3Card
      eyebrow="Live-Preise"
      title="Top-5-Stationen"
      icon={<Fuel size={18} />}
      className="top-stations-card"
    >
      <div className="top-stations-body">
        {rows.length > 0 ? (
          <div className="table-scroll top-stations-table-wrap">
            <table className="compact-table">
              <thead>
                <tr>
                  <th>Station</th>
                  <th>Distanz</th>
                  <th>Preis</th>
                  {/* Sekundärspalten: auf schmalen Viewports ausgeblendet,
                      damit Station + Preis + Distanz ohne Scrollen passen. */}
                  <th className="col-secondary">Δ Best</th>
                  <th className="col-secondary" title="Vorteil nach Fahrtkosten">Vorteil</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((station) => {
                  const delta = baseline == null ? null : (station.price! - baseline) * 100;
                  const offer = decision?.alternatives_nearby?.find(
                    (item) => item.station_id === station.station_id,
                  );
                  const net =
                    offer?.ref_price_fresh === true &&
                    offer?.price_fresh === true &&
                    typeof offer.net_eur === "number"
                      ? euros(offer.net_eur)
                      : "—";

                  return (
                    <tr
                      key={station.station_id}
                      className="clickable-row"
                      onClick={() => {
                        onSelectStation?.(station.station_id);
                        navigate("stationen");
                      }}
                    >
                      <td>
                        <button
                          type="button"
                          className="table-row-button"
                          onClick={(event) => {
                            event.stopPropagation();
                            onSelectStation?.(station.station_id);
                            navigate("stationen");
                          }}
                        >
                          <strong>{station.name}</strong>
                          <small>{station.brand ?? station.city ?? "—"}</small>
                        </button>
                      </td>
                      <td className="numeric">{kilometers(station.dist_km)}</td>
                      <td className="numeric">{euroPerLiter(station.price)}</td>
                      <td className="numeric col-secondary">{centsPerLiter(delta)}</td>
                      <td className="numeric col-secondary">{net}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : loading ? (
          <div className="empty-state top-stations-empty top-stations-loading" aria-busy="true">
            <div className="top-stations-loading-head">
              <Loader2 size={15} className="spin-icon" aria-hidden="true" />
              <span>Stationen werden geladen …</span>
            </div>
            <div className="top-stations-skeleton" aria-hidden="true">
              {Array.from({ length: 5 }, (_, idx) => (
                <div className="top-stations-skeleton-row" key={idx}>
                  <span className="skeleton-bar skeleton-cell" />
                  <span className="skeleton-bar skeleton-cell" />
                  <span className="skeleton-bar skeleton-cell" />
                  <span className="skeleton-bar skeleton-cell" />
                </div>
              ))}
            </div>
          </div>
        ) : (
          <div className="empty-state top-stations-empty">Keine frischen Preise verfügbar.</div>
        )}
        <button
          className="text-action"
          type="button"
          onClick={() => navigate("stationen")}
        >
          Alle Stationen &amp; Karte <ArrowUpRight size={14} />
        </button>
      </div>
    </M3Card>
  );
}
