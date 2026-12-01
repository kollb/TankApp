import { useEffect, useState, type FormEvent } from "react";
import { api } from "../../api/client";
import type {
  Fuel,
  ProfilesResponse,
  VehicleProfile,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, SegmentedButton } from "../../components/ui/index";
import { litersLabel } from "../../utils/format";
import "../feature-pages.css";

type SettingsTab = "tank" | "profile";

const SETTINGS_TABS: Array<{ value: SettingsTab; label: string }> = [
  { value: "tank", label: "Fahrzeug & Tank" },
  { value: "profile", label: "Profile" },
];

const PROFILE_FIELDS: Array<{
  key: "tank_capacity_l" | "consumption" | "liters" | "time_value_eur_h" | "speed_kmh";
  label: string;
  min: number;
  max: number;
  step: number;
}> = [
  { key: "tank_capacity_l", label: "Tankvolumen (L)", min: 20, max: 120, step: 0.1 },
  { key: "consumption", label: "Verbrauch (L/100 km)", min: 4, max: 15, step: 0.1 },
  { key: "liters", label: "Tankmenge (L)", min: 10, max: 100, step: 0.5 },
  { key: "time_value_eur_h", label: "Zeitwert (€/h; 0 = Automatik)", min: 0, max: 30, step: 0.5 },
  { key: "speed_kmh", label: "Durchschnittstempo (km/h)", min: 25, max: 80, step: 1 },
];

const DETOUR_MODE_LABELS: Record<string, string> = {
  onroute: "Station liegt auf dem Weg",
  dedicated: "Eigene Fahrt zur Station",
};

/**
 * Tankstand nur als echter Wert: `null` heißt ausdrücklich „Unbekannt“.
 * Ohne gespeicherten Messwert wird kein 50-%-Slider als Schein-Messwert
 * vorgelegt — die Eingabe bleibt optional.
 */
function readInitialTankPercent(contextPercent: number | null): number | null {
  if (contextPercent != null && Number.isFinite(contextPercent)) {
    return Math.max(0, Math.min(100, contextPercent));
  }
  try {
    const raw = localStorage.getItem("tankapp.tank.percent");
    if (raw === null) return null;
    const value = Number(raw);
    return Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : null;
  } catch {
    return null;
  }
}

export function SettingsPage() {
  const {
    fuel,
    setFuel,
    activeProfile,
    setActiveProfile,
    tankPercent,
    setTankPercent,
    refresh,
    refreshKey,
  } = useAppContext();
  const [tab, setTab] = useState<SettingsTab>("tank");
  const [profiles, setProfiles] = useState<VehicleProfile[]>([]);
  const [newProfile, setNewProfile] = useState(false);
  const [draft, setDraft] = useState<Partial<VehicleProfile>>({});
  const [tank, setTank] = useState(() => readInitialTankPercent(tankPercent));
  const [tankInput, setTankInput] = useState("");
  const [message, setMessage] = useState("");
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    if (tankPercent != null && Number.isFinite(tankPercent)) {
      setTank(Math.max(0, Math.min(100, tankPercent)));
    }
  }, [tankPercent]);

  useEffect(() => {
    const controller = new AbortController();
    const load = async () => {
      const results = await Promise.allSettled([
        api.get<ProfilesResponse>("profiles", controller.signal),
      ]);
      if (controller.signal.aborted) return;
      const [profileResult] = results;
      if (profileResult.status === "fulfilled") {
        setProfiles(profileResult.value.profiles ?? []);
        setLoadError(null);
      } else {
        setLoadError("Profile konnten nicht geladen werden.");
      }
    };
    void load();
    return () => controller.abort();
  }, [fuel, refreshKey]);

  const selected = profiles.find((profile) => profile.id === activeProfile);
  const estimatedTankLiters =
    tank != null && selected?.tank_capacity_l != null && Number.isFinite(selected.tank_capacity_l)
      ? (selected.tank_capacity_l * tank) / 100
      : null;

  const notify = async (operation: () => Promise<unknown>, success = "Gespeichert.") => {
    try {
      const result = await operation();
      setMessage(typeof result === "string" ? result : success);
      refresh();
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Speichern fehlgeschlagen");
    }
  };

  const saveProfile = (event: FormEvent) => {
    event.preventDefault();
    const creating = newProfile || !selected;
    void notify(async () => {
      if (creating) {
        await api.post("profiles", { name: draft.name, fuel: draft.fuel ?? fuel, ...draft });
        setNewProfile(false);
        setDraft({});
      } else {
        await api.put(`profiles/${encodeURIComponent(selected.id)}`, draft);
        if (selected.id === activeProfile && draft.fuel) setFuel(draft.fuel as Fuel);
      }
      return "Profil gespeichert.";
    });
  };

  const saveTankLevel = (event: FormEvent) => {
    event.preventDefault();
    const value = Number(tankInput.replace(",", "."));
    if (!Number.isFinite(value) || tankInput.trim() === "") return;
    const clamped = Math.max(0, Math.min(100, value));
    setTank(clamped);
    setTankPercent(clamped);
    setTankInput("");
    setMessage("Tankstand gespeichert.");
  };

  return (
    <div className="feature-stack">
      <SegmentedButton
        mode="tabs"
        options={SETTINGS_TABS}
        value={tab}
        onChange={setTab}
        ariaLabel="Einstellungen"
      />
      {loadError && <p role="alert" className="feature-error">{loadError}</p>}
      {message && <p role="status" className="status-banner">{message}</p>}

      {tab === "tank" && (
        <M3Card
          eyebrow="Geräteeinstellung"
          title="Fahrzeug & Tank"
          subtitle="Tankstand wird nur auf diesem Gerät gespeichert."
        >
          {tank != null ? (
            <div className="tank-slider-block">
              <label>
                <span>
                  Tankstand · <span className="numeric">{tank}%</span>
                  {estimatedTankLiters != null ? ` (${litersLabel(estimatedTankLiters)})` : ""}
                </span>
                <input
                  type="range"
                  min="0"
                  max="100"
                  value={tank}
                  onChange={(event) => {
                    const value = Number(event.target.value);
                    setTank(value);
                    setTankPercent(value);
                  }}
                />
              </label>
              <div className="m3-progress-track" aria-hidden="true">
                <span
                  className={`m3-progress-bar ${tank <= 20 ? "m3-progress-risk" : "m3-progress-go"}`}
                  style={{ width: `${tank}%` }}
                />
              </div>
            </div>
          ) : (
            <div className="tank-slider-block">
              <p className="tank-unknown">
                Tankstand · <strong>Unbekannt</strong>
              </p>
              <p className="muted-line">
                Kein Tankstand auf diesem Gerät gespeichert — die Eingabe ist optional.
              </p>
              <form className="form-grid" onSubmit={saveTankLevel}>
                <label>
                  Tankstand (%)
                  <input
                    type="number"
                    min="0"
                    max="100"
                    step="1"
                    value={tankInput}
                    onChange={(event) => setTankInput(event.target.value)}
                    placeholder="z. B. 64"
                  />
                </label>
                <div className="form-actions">
                  <button type="submit" className="secondary-action">
                    Tankstand speichern
                  </button>
                </div>
              </form>
            </div>
          )}

          <dl className="kv-list">
            <div><dt>Tankvolumen</dt><dd className="numeric">{selected?.tank_capacity_l ?? "—"} L</dd></div>
            <div><dt>Verbrauch</dt><dd className="numeric">{selected?.consumption ?? "—"} L/100 km</dd></div>
            <div><dt>Durchschnittstempo</dt><dd className="numeric">{selected?.speed_kmh ?? "—"} km/h</dd></div>
            <div>
              <dt>Umweg-Modus</dt>
              <dd>{selected?.detour_mode ? (DETOUR_MODE_LABELS[selected.detour_mode] ?? selected.detour_mode) : "—"}</dd>
            </div>
          </dl>

          <div className="action-row">
            <button type="button" className="secondary-action" onClick={() => setTab("profile")}>
              Profil bearbeiten
            </button>
          </div>
        </M3Card>
      )}

      {tab === "profile" && (
        <M3Card
          eyebrow="Konfiguration"
          title="Profile"
          actions={
            <button
              type="button"
              className="secondary-action"
              onClick={() => {
                setNewProfile(true);
                setDraft({ fuel });
              }}
            >
              Neues Profil
            </button>
          }
        >
          <label>
            Aktives Profil
            <select
              value={activeProfile}
              onChange={(event) => {
                void notify(() => setActiveProfile(event.target.value));
              }}
            >
              <option value="">Keins</option>
              {profiles.map((profile) => (
                <option key={profile.id} value={profile.id}>
                  {profile.name}
                </option>
              ))}
            </select>
          </label>

          <form className="form-grid" onSubmit={saveProfile}>
            <label>
              Name
              <input
                required
                maxLength={40}
                value={draft.name ?? (newProfile ? "" : selected?.name) ?? ""}
                onChange={(event) => setDraft({ ...draft, name: event.target.value })}
              />
            </label>
            <label>
              Kraftstoff
              <select
                value={draft.fuel ?? (newProfile ? fuel : selected?.fuel ?? fuel)}
                onChange={(event) => setDraft({ ...draft, fuel: event.target.value as Fuel })}
              >
                <option value="e10">E10</option>
                <option value="e5">E5</option>
                <option value="diesel">Diesel</option>
              </select>
            </label>
            {PROFILE_FIELDS.map((field) => {
              const value = draft[field.key] ?? (newProfile ? undefined : selected?.[field.key]);
              return (
                <label key={field.key}>
                  {field.label}
                  <input
                    type="number"
                    min={field.min}
                    max={field.max}
                    step={field.step}
                    value={value ?? ""}
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        [field.key]: event.target.value ? Number(event.target.value) : undefined,
                      })
                    }
                  />
                </label>
              );
            })}
            <label>
              Umweg-Modus
              <select
                value={draft.detour_mode ?? (newProfile ? "onroute" : selected?.detour_mode ?? "onroute")}
                onChange={(event) => setDraft({ ...draft, detour_mode: event.target.value })}
              >
                <option value="onroute">Station liegt auf dem Weg</option>
                <option value="dedicated">Eigene Fahrt zur Station</option>
              </select>
            </label>
            <div className="form-actions">
              <button type="submit" className="primary-action">
                {selected && !newProfile ? "Änderungen speichern" : "Profil anlegen"}
              </button>
              {newProfile && (
                <button
                  type="button"
                  className="secondary-action"
                  onClick={() => {
                    setNewProfile(false);
                    setDraft({});
                  }}
                >
                  Abbrechen
                </button>
              )}
              {selected && !newProfile && (
                <button
                  className="danger-button"
                  type="button"
                  onClick={() => {
                    if (window.confirm("Profil wirklich löschen?")) {
                      void notify(
                        () => api.delete(`profiles/${encodeURIComponent(selected.id)}`),
                        "Profil gelöscht.",
                      );
                    }
                  }}
                >
                  Profil löschen
                </button>
              )}
            </div>
          </form>
        </M3Card>
      )}
    </div>
  );
}
