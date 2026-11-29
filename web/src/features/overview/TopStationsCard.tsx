import { useMemo } from "react";
import { ArrowUpRight, Fuel } from "lucide-react";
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
                  <th>Δ Best</th>
                  <th>Netto</th>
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
                      <td className="numeric">{centsPerLiter(delta)}</td>
                      <td className="numeric">{net}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : loading ? (
          <div className="empty-state top-stations-empty" aria-busy="true">Stationen werden geladen …</div>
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
