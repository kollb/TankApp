import { useState } from "react";
import { Loader2, RefreshCw } from "lucide-react";
import { ageLabel } from "../../utils/format";
import type { Fuel, HealthResponse, Station } from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Chip } from "../ui/M3Chip";
import { SegmentedButton } from "../ui/SegmentedButton";

const FUEL_OPTIONS: Array<{ value: Fuel; label: string; shortLabel?: string }> = [
  { value: "e10", label: "E10" },
  { value: "e5", label: "E5" },
  { value: "diesel", label: "Diesel", shortLabel: "DSL" },
];

/**
 * Stadtauswahl im Kopfbereich — Quellen in dieser Reihenfolge:
 *
 * 1. `health.city_options` (NAS `/api/v1/health`, RP2-Fallback): die Städte
 *    des Polling-Sets, unabhängig vom aktiven Stadtfilter.
 * 2. `cities` der Stations-Antwort (dokumentierter Vertrag,
 *    `docs/referenz/API.md`): ebenfalls ungefiltert.
 * 3. `stations[].city`: letzter Rückfall — die Zeilen sind bereits gefiltert,
 *    decken also nur die gerade gewählte Stadt ab.
 * 4. Die gespeicherte/verlinkte Stadt, damit das Select nie auf einem Wert
 *    ohne Option steht.
 *
 * Werte werden getrimmt und über `value` dedupliziert.
 */
export function cityOptions(
  health: HealthResponse | null,
  stationCities: string[] | undefined,
  stations: Station[] | undefined,
  selectedCity: string,
): Array<{ value: string; label: string }> {
  const options: Array<{ value: string; label: string }> = [];
  const seen = new Set<string>();
  const add = (rawValue: unknown, rawLabel?: unknown) => {
    const value = typeof rawValue === "string" ? rawValue.trim() : "";
    if (!value || seen.has(value)) return;
    seen.add(value);
    const label = typeof rawLabel === "string" ? rawLabel.trim() : "";
    options.push({ value, label: label || value });
  };

  const items = health?.city_options;
  if (Array.isArray(items)) {
    for (const item of items) {
      if (!item || typeof item !== "object") continue;
      add((item as { value?: unknown }).value, (item as { label?: unknown }).label);
    }
  }
  if (options.length === 0 && Array.isArray(stationCities)) {
    for (const city of stationCities) add(city);
  }
  if (options.length === 0 && Array.isArray(stations)) {
    for (const station of stations) add(station.city);
  }
  add(selectedCity);
  return options;
}

export function TopBar({
  health,
  stations,
  stationCities,
  generatedAt,
  loading = false,
  offline,
  refresh,
}: {
  health: HealthResponse | null;
  stations?: Station[];
  stationCities?: string[];
  generatedAt?: string | null;
  loading?: boolean;
  offline: boolean;
  refresh: () => void;
}) {
  const app = useAppContext();
  const [profileError, setProfileError] = useState(false);
  const cities = cityOptions(health, stationCities, stations, app.city);

  return (
    <header className="topbar">
      <a className="mobile-brand" href="/?tab=overview" aria-label="TankApp Übersicht">
        <span className="brand-mark">T</span>
        <span className="mobile-brand-name">TankApp</span>
      </a>
      <div className="topbar-controls">
        <label className="sr-only" htmlFor="city-select">Stadt</label>
        <select
          id="city-select"
          className="select-control"
          aria-label="Stadt"
          value={app.city}
          onChange={(event) => app.setCity(event.target.value)}
        >
          <option value="">Alle Städte</option>
          {cities.map((city) => (
            <option key={city.value} value={city.value}>{city.label}</option>
          ))}
        </select>
        <SegmentedButton
          ariaLabel="Kraftstoff"
          size="sm"
          className="topbar-fuel-segmented"
          options={FUEL_OPTIONS}
          value={app.fuel}
          onChange={(nextFuel) => app.setFuel(nextFuel)}
        />
      </div>
      <div className="topbar-meta">
        <label className="sr-only" htmlFor="profile-select">Profil</label>
        <select
          id="profile-select"
          className="select-control profile-select"
          aria-label="Profil"
          value={app.activeProfile}
          onChange={(event) => {
            setProfileError(false);
            void app.setActiveProfile(event.target.value).catch(() => setProfileError(true));
          }}
        >
          <option value="">Profil</option>
          {app.profiles.map((profile) => (
            <option key={profile.id} value={profile.id}>{profile.name}</option>
          ))}
        </select>
        {profileError && (
          <M3Chip tone="risk" className="age-chip" aria-label="Profil nicht gespeichert">
            <span role="alert">Profil nicht gespeichert</span>
          </M3Chip>
        )}
        <M3Chip
          tone={offline ? "risk" : "neutral"}
          className="age-chip numeric"
          title={
            offline
              ? "Backend offline"
              : loading && !generatedAt
                ? "Daten werden geladen"
                : generatedAt
                  ? `Datenstand ${generatedAt}`
                  : "Kein Datenstand"
          }
        >
          {offline ? (
            "Offline"
          ) : loading && !generatedAt ? (
            <>
              <Loader2 size={12} className="spin-icon" aria-hidden="true" />
              <span>Lädt …</span>
            </>
          ) : generatedAt ? (
            ageLabel(generatedAt)
          ) : (
            "—"
          )}
        </M3Chip>
        <button
          className="icon-button"
          type="button"
          onClick={refresh}
          aria-label="Daten aktualisieren"
          title="Aktualisieren"
        >
          <RefreshCw size={16} />
        </button>
      </div>
    </header>
  );
}
