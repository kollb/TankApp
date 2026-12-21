import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { api, withQuery } from "../../api/client";
import type { Station, StationsResponse } from "../../api/types";
import { useAppContext } from "../../state/AppContext";
// System remains eager because it is a key diagnostics surface.
import { OverviewPage } from "../../features/overview/OverviewPage";
import { SystemPage } from "../../features/system/SystemPage";

const LabPage = lazy(() => import("../../features/lab/LabPage").then((m) => ({ default: m.LabPage })));
const SettingsPage = lazy(() => import("../../features/settings/SettingsPage").then((m) => ({ default: m.SettingsPage })));
const GlossaryPage = lazy(() => import("../../features/glossary/GlossaryPage").then((m) => ({ default: m.GlossaryPage })));
const StationsPage = lazy(() => import("../../features/stations/StationsPage").then((m) => ({ default: m.StationsPage })));
import "../../features/overview/overview.css";
import { BookOpen, FlaskConical, Home, MapPin, Menu, Server, Settings } from "lucide-react";
import { Sheet } from "../ui/Sheet";
import { TopBar } from "./TopBar";
import { useOverview } from "../../state/useOverview";
import { UpdateBanner } from "../UpdateBanner";
import { routeFromSearch, urlForTab, type TabId } from "../../routing";
import { isDecisionReleased } from "../../features/overview/decision";
import { ageLabel, clockLabel } from "../../utils/format";

const tabs: Array<{ id: TabId; label: string; Icon: typeof Home }> = [
  { id: "overview", label: "Übersicht", Icon: Home },
  { id: "stationen", label: "Stationen", Icon: MapPin },
  { id: "labor", label: "Labor", Icon: FlaskConical },
  { id: "einstellungen", label: "Einstellungen", Icon: Settings },
  { id: "system", label: "System", Icon: Server },
  { id: "glossar", label: "Glossar", Icon: BookOpen },
];

function normalizeUrl(tab: TabId, replace = false, anchor?: string) {
  const current = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  const base = urlForTab(current, tab);
  // Deep-Link aus der Entscheidungskarte: `?tab=labor#lab-calibration`.
  // Ohne Anker bleibt ein vorhandener Hash unverändert (Share-Links).
  const next = anchor ? `${base.split("#")[0]}#${anchor}` : base;
  if (replace) window.history.replaceState(null, "", next);
  else if (next !== current) window.history.pushState(null, "", next);
}

function NavButton({ label, Icon, active, onClick }: { id?: TabId; label: string; Icon: typeof Home; active: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      className={`nav-link ${active ? "active" : ""}`}
      aria-current={active ? "page" : undefined}
      onClick={onClick}
    >
      <span className="nav-icon"><Icon size={18} /></span>
      <span>{label}</span>
    </button>
  );
}

export function AppShell() {
  const [tab, setTab] = useState<TabId>(() => routeFromSearch(window.location.search));
  const [menuOpen, setMenuOpen] = useState(false);
  const { city, fuel, refreshKey } = useAppContext();
  const overview = useOverview();
  const [stations, setStations] = useState<Station[]>([]);
  // `cities` der Stations-Antwort ist ungefiltert (alle Städte des
  // Polling-Sets) und trägt damit die Ortswahl, wenn `health.city_options`
  // fehlt — z. B. bei einem älteren NAS-Build.
  const [stationCities, setStationCities] = useState<string[]>([]);
  const [stationsLoading, setStationsLoading] = useState(true);

  useEffect(() => {
    // Remove the retired receipt-only offline queue from this browser. It did
    // not contain forecast-learning or decision-outcome evidence.
    if (typeof indexedDB !== "undefined") indexedDB.deleteDatabase("tankapp-outbox-v2");
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setStationsLoading(true);
    api.get<StationsResponse>(withQuery("stations", { fuel, city }), controller.signal)
      .then((payload) => {
        setStations(Array.isArray(payload.stations) ? payload.stations : []);
        setStationCities(Array.isArray(payload.cities) ? payload.cities : []);
        setStationsLoading(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setStations([]);
          // `stationCities` bleibt auf dem letzten bekannten Stand: Eine
          // fehlgeschlagene Aktualisierung ist kein Grund, die Ortswahl zu
          // leeren (das Dropdown bliebe sonst ohne Auswahl).
          setStationsLoading(false);
        }
      });
    return () => controller.abort();
  }, [city, fuel, refreshKey]);

  useEffect(() => {
    const initial = routeFromSearch(window.location.search);
    setTab(initial);
    normalizeUrl(initial, true);
    const onPopState = () => setTab(routeFromSearch(window.location.search));
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const go = useCallback((next: TabId, anchor?: string) => {
    setTab(next);
    setMenuOpen(false);
    normalizeUrl(next, false, anchor);
    if (anchor) {
      // Erst nach dem Tab-Wechsel scrollen, sonst existiert der Anker noch nicht.
      window.setTimeout(() => {
        document.getElementById(anchor)?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 60);
    }
  }, []);
  const closeMenu = useCallback(() => setMenuOpen(false), []);
  const selected = tabs.find((item) => item.id === tab)!;
  const mainNav = tabs.slice(0, 2);
  const menuTabs = tabs.slice(2);
  const dataAge =
    overview.overview?.generated_at ??
    overview.health?.prices?.fetched_at ??
    overview.health?.collector?.last_poll_at ??
    overview.health?.generated_at ??
    null;
  const releaseActive =
    !overview.offline &&
    !overview.loading &&
    isDecisionReleased(overview.overview?.decide);

  return (
    <div className={`app-shell ${tab === "overview" ? "app-shell-overview" : ""}`}>
      <aside className="sidebar" aria-label="Hauptnavigation">
        <a className="brand" href="/?tab=overview">
          <span className="brand-mark">T</span>
          <span className="brand-copy">
            <strong>TankApp</strong>
            <small>M3 Dashboard</small>
          </span>
        </a>
        <nav className="nav-list">
          {tabs.map(({ id, label, Icon }) => (
            <NavButton key={id} id={id} label={label} Icon={Icon} active={tab === id} onClick={() => go(id)} />
          ))}
        </nav>
        <div className="sidebar-status">
          <div className="sidebar-status-row">
            <span
              className={`status-dot ${
                overview.offline
                  ? "offline"
                  : overview.health
                    ? "online"
                    : overview.loading
                      ? "loading"
                      : ""
              }`}
            />
            <span>
              {overview.offline
                ? "Backend offline"
                : overview.health
                  ? "Backend erreichbar"
                  : "Daten werden geladen …"}
            </span>
          </div>
          <div className={`sidebar-status-row sidebar-release-row ${releaseActive ? "is-active" : ""}`}>
            <span className={`status-dot ${releaseActive ? "online" : ""}`} aria-hidden="true" />
            <span>{releaseActive ? "Freigabe aktiv" : "Freigabe offen"}</span>
          </div>
          <span className="sidebar-status-meta numeric">
            {dataAge
              ? `${clockLabel(dataAge)} · ${ageLabel(dataAge)}`
              : overview.loading && !overview.offline
                ? "Erster Abruf läuft …"
                : "Datenstand —"}
          </span>
        </div>
      </aside>
      <div className="main-column">
        <TopBar
          health={overview.health}
          stations={stations}
          stationCities={stationCities}
          generatedAt={dataAge}
          loading={overview.loading && !overview.overview}
          offline={overview.offline}
          refresh={overview.refresh}
        />
        <main className={`page-content ${tab === "overview" ? "page-content-overview" : ""}`}>
          <UpdateBanner />
          {tab !== "overview" && <h1 className="page-heading">{selected.label}</h1>}
          {overview.error && tab !== "overview" && tab !== "stationen" && (
            <div className="panel" role="status" style={{ marginBottom: 14, color: "var(--accent-neutral)" }}>
              {overview.error}
            </div>
          )}
          <Suspense fallback={<div className="panel" role="status">Bereich wird geladen …</div>}>
            {tab === "overview" ? (
              <OverviewPage data={overview} stations={stations} stationsLoading={stationsLoading} navigate={(next, anchor) => go(next, anchor)} />
            ) : tab === "stationen" ? (
              <StationsPage />
            ) : tab === "labor" ? (
              <LabPage decision={overview.overview?.decide} decisionStale={overview.offline} />
            ) : tab === "system" ? (
              <SystemPage health={overview.health} stations={stations} />
            ) : tab === "einstellungen" ? (
              <SettingsPage />
            ) : (
              <GlossaryPage />
            )}
          </Suspense>
        </main>
        <nav className="mobile-nav" aria-label="Mobile Navigation">
          {mainNav.map(({ id, label, Icon }) => (
            <NavButton key={id} id={id} label={label} Icon={Icon} active={tab === id} onClick={() => go(id)} />
          ))}
          <NavButton
            label="Menü"
            Icon={Menu}
            active={menuOpen || menuTabs.some((item) => item.id === tab)}
            onClick={() => setMenuOpen(true)}
          />
        </nav>
      </div>
      <Sheet open={menuOpen} title="Bereiche" onClose={closeMenu}>
        <nav className="nav-list" aria-label="Weitere Bereiche">
          {menuTabs.map(({ id, label, Icon }) => (
            <NavButton key={id} id={id} label={label} Icon={Icon} active={tab === id} onClick={() => go(id)} />
          ))}
        </nav>
      </Sheet>
    </div>
  );
}
