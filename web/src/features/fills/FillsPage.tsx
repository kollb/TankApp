import { useEffect, useState, type FormEvent } from "react";
import { api, ApiError } from "../../api/client";
import { enqueueFill, listOutbox } from "../../api/outbox";
import type {
  FillsResponse,
  FillsSummaryResponse,
  StationsResponse,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, StatTile } from "../../components/ui/index";
import { countLabel, dateLabel, euroPerLiter, euros, litersLabel } from "../../utils/format";
import "../feature-pages.css";

export const belegeLabel = (count: number | null | undefined): string =>
  `${countLabel(count)} ${count === 1 ? "Beleg" : "Belege"}`;

/**
 * Belege & Bilanz — eigenständige Alltagsfunktion, nicht länger ein
 * versteckter Unterbereich der Einstellungen. Erfasst Belege (auch
 * offline in die Outbox) und zeigt die Bilanz der Tankvorgänge.
 */
export function FillsPage() {
  const { fuel, refresh, refreshKey } = useAppContext();
  const [fills, setFills] = useState<FillsResponse | null>(null);
  const [summary, setSummary] = useState<FillsSummaryResponse | null>(null);
  const [stations, setStations] = useState<StationsResponse["stations"]>([]);
  const [station, setStation] = useState("");
  const [liters, setLiters] = useState(40);
  const [price, setPrice] = useState("");
  const [message, setMessage] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      const results = await Promise.allSettled([
        api.get<FillsResponse>("fills", controller.signal),
        api.get<FillsSummaryResponse>("fills/summary", controller.signal),
        api.get<StationsResponse>(`stations?fuel=${fuel}`, controller.signal),
      ]);
      if (controller.signal.aborted) return;
      const problems: string[] = [];
      const [fillsResult, summaryResult, stationsResult] = results;
      if (fillsResult.status === "fulfilled") {
        setFills(fillsResult.value);
      } else problems.push("Belege");
      if (summaryResult.status === "fulfilled") {
        setSummary(summaryResult.value);
      } else problems.push("Bilanz");
      if (stationsResult.status === "fulfilled") {
        setStations(stationsResult.value.stations ?? []);
      } else problems.push("Stationen");
      setLoadError(problems.length ? `${problems.join(", ")} konnten nicht geladen werden.` : null);
    };
    void load();
    return () => controller.abort();
  }, [fuel, refreshKey]);

  const notify = async (operation: () => Promise<unknown>, success = "Gespeichert.") => {
    try {
      const result = await operation();
      setMessage(typeof result === "string" ? result : success);
      refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Speichern fehlgeschlagen");
    }
  };

  const saveFill = (event: FormEvent) => {
    event.preventDefault();
    const payload = {
      station_id: station,
      station_name: stations.find((item) => item.station_id === station)?.name,
      liters,
      price_paid: price ? Number(price) : undefined,
      fuel,
      source: "manual",
      tanked_at: new Date().toISOString(),
    };
    void notify(async () => {
      try {
        await api.post("fills", payload);
        return "Beleg gespeichert.";
      } catch (error) {
        const retryableStatus = error instanceof ApiError && [0, 429, 502, 503, 504].includes(error.status);
        if (!navigator.onLine || retryableStatus) {
          await enqueueFill(payload);
          return "Beleg offline vorgemerkt — wird bei Verbindung nachgereicht.";
        }
        throw error;
      }
    }, "Beleg gespeichert.");
  };

  return (
    <div className="feature-stack">
      {loadError && <p role="alert" className="feature-error">{loadError}</p>}
      {message && <p role="status" className="status-banner">{message}</p>}
      <div className="feature-grid">
        <M3Card eyebrow="Rückblick" title="Bilanz">
          <div className="stat-row-inline">
            <StatTile
              label="Verifizierte Ersparnis"
              value={euros(summary?.overall?.saved_verified_eur ?? null)}
              detail={belegeLabel(summary?.n_fills_total)}
            />
            <StatTile
              label="Getankte Menge"
              value={litersLabel(summary?.overall?.liters ?? null)}
              detail={
                summary?.overall?.total_eur != null
                  ? `Ausgaben ${euros(summary.overall.total_eur)}`
                  : undefined
              }
            />
          </div>

          {fills?.fills?.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Datum</th>
                    <th>Station</th>
                    <th>Liter</th>
                    <th>Preis</th>
                  </tr>
                </thead>
                <tbody>
                  {fills.fills.map((fill) => (
                    <tr key={fill.id}>
                      <td>{fill.tanked_at ? dateLabel(fill.tanked_at) : "—"}</td>
                      <td>{fill.station_name ?? fill.station_id}</td>
                      <td className="numeric">{litersLabel(fill.liters)}</td>
                      <td className="numeric">{euroPerLiter(fill.price_paid)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted-line">Noch keine Belege erfasst.</p>
          )}
        </M3Card>

        <M3Card eyebrow="Erfassung" title="Beleg erfassen">
          <form className="form-grid" onSubmit={saveFill}>
            <label>
              Station
              <select
                required
                value={station}
                onChange={(event) => setStation(event.target.value)}
              >
                <option value="">Station wählen</option>
                {stations.map((item) => (
                  <option key={item.station_id} value={item.station_id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Liter
              <input
                required
                type="number"
                min="5"
                max="100"
                step="0.1"
                value={liters}
                onChange={(event) => setLiters(Number(event.target.value))}
              />
            </label>
            <label>
              Gezahlter Preis (€/L)
              <input
                type="number"
                min="0.4"
                max="5"
                step="0.001"
                value={price}
                onChange={(event) => setPrice(event.target.value)}
                placeholder="Live-Preis verwenden"
              />
            </label>
            <div className="form-actions">
              <button type="submit" className="primary-action">
                Beleg speichern
              </button>
              <button
                type="button"
                className="secondary-action"
                onClick={() =>
                  void listOutbox()
                    .then((entries) => setMessage(`${belegeLabel(entries.length)} in der Outbox`))
                    .catch(() => setMessage("Outbox konnte nicht gelesen werden"))
                }
              >
                Offline-Belege prüfen
              </button>
            </div>
          </form>
        </M3Card>
      </div>
    </div>
  );
}
