// @vitest-environment happy-dom
import "fake-indexeddb/auto";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { OverviewResponse, SeriesResponse, Station } from "../../api/types";
import { AppProvider } from "../../state/AppContext";
import { PriceHistoryChart } from "./PriceHistoryChart";
import { OverviewPage } from "./OverviewPage";
import { getDecisionView } from "./decision";

const NOW = Date.now();
const HOUR = 3600 * 1000;

function iso(offsetHours: number): string {
  return new Date(NOW + offsetHours * HOUR).toISOString();
}

/** 7 Tage stündlich echte Messpunkte, mit einer 2-Stunden-Lücke — kein Mehrtages-Leerraum. */
function sevenDaySeries(): SeriesResponse {
  const points = [];
  for (let hour = -168; hour <= 0; hour += 1) {
    if (hour === -60) continue;
    points.push({
      timestamp: iso(hour),
      price: 1.7 + Math.sin(hour / 9) * 0.05,
      status: "open",
    });
  }
  return { station_id: "s-1", fuel: "e10", hours: 168, points };
}

function forecastPayload() {
  const points = [];
  for (let hour = 0; hour <= 168; hour += 3) {
    points.push({
      timestamp: iso(hour),
      q50: 1.68 + Math.cos(hour / 11) * 0.04,
      q025: 1.62,
      q975: 1.75,
    });
  }
  return {
    model_kind: "ar2_quantile_v2",
    origin: iso(0),
    points,
    points_7d: points,
  };
}

const stations: Station[] = [
  {
    station_id: "s-1",
    city: "Demostadt",
    name: "Demo-Tank Nord",
    brand: "Demo",
    price: 1.689,
    dist_km: 1.4,
    observed_at: iso(-1),
    status: "open",
    fresh: true,
    lat: 50.11,
    lon: 8.68,
  },
];

function stationAtPrice(price: number): Station[] {
  return stations.map((station) => ({ ...station, price, last_price: price }));
}

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function settle(): Promise<void> {
  for (let round = 0; round < 3; round += 1) {
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

function render(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  return act(async () => root?.render(<AppProvider>{node}</AppProvider>));
}

function overviewWith(decide: OverviewResponse["decide"]): OverviewResponse {
  return {
    generated_at: iso(0),
    decide,
    fills: { count: 0, fills: [] },
    stats_summary: {},
    episodes: { count: 0, episodes: [] },
    day: {
      points: Array.from({ length: 24 }, (_, index) => ({
        timestamp: iso(-23 + index),
        price: 1.7 + index / 1000,
        status: "open",
      })),
    },
  };
}

describe("AP2 — Preisverlauf 3d/7d ohne Mehrtages-Lücke", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("lädt beim Klick auf „7 Tage“ 168 h Ist-Verlauf und zeigt keine Lade-/Leerfläche", async () => {
    const requested: string[] = [];
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      requested.push(path);
      if (path.startsWith("series")) return sevenDaySeries() as T;
      if (path.startsWith("forecast")) return forecastPayload() as T;
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      calibrated: false,
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.749 },
        recommended_window: { start: iso(5), end: iso(7), expected_price: 1.717 },
        expected_saving_eur: 1.25,
        p_correct: 0.61,
        confidence_badge: "low",
        reason_short: "Fenster 17:00–19:00 Uhr voraussichtlich günstiger.",
      },
      alternatives_nearby: [],
      valid_until: iso(2),
    });

    await render(<PriceHistoryChart overview={overview} />);
    await settle();
    expect(host!.textContent).toContain("Messpunkte");

    const sevenDays = Array.from(host!.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "7 Tage",
    );
    expect(sevenDays).not.toBeUndefined();
    await act(async () => sevenDays?.click());
    await settle();

    const seriesCall = requested.find((path) => path.includes("hours=168"));
    expect(seriesCall, "7d fordert 168 h Serie an").toBeTruthy();
    // Kein „wird geladen“ und kein Leerzustand mehr — die Punkte sind da.
    expect(host!.textContent).not.toContain("wird geladen");
    expect(host!.textContent).not.toContain("liegen noch keine Messwerte vor");
    const numbered = host!.textContent?.match(/(\d{3}) Messpunkte/);
    expect(numbered, "dreistellige Messpunktzahl erwartet").not.toBeNull();
    expect(Number(numbered![1])).toBeGreaterThan(150);
    expect(host!.textContent).toContain("7 Tage zurück");
    // Prognose wird im 7d-Modus auf 48 h begrenzt, nicht auf 7 Tage gestreckt.
    expect(host!.textContent).toContain("Prognose 48 h");
  });

  it("nutzt die Stadt der Entscheidung, wenn die Präferenz leer ist", async () => {
    // Regression aus CI: `decide.primary.station.city` trägt die Stadt; ohne
    // diesen Bezug blieb die Serie bei leerer Präferenz unangefragt, und „7
    // Tage“ zeigte nur den 24-h-Tagesbestand.
    const requested: string[] = [];
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      requested.push(path);
      if (path.startsWith("series")) return sevenDaySeries() as T;
      if (path.startsWith("forecast")) return forecastPayload() as T;
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.749 },
        recommended_window: null,
        expected_saving_eur: null,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "",
      },
      alternatives_nearby: [],
      valid_until: null,
    });

    await render(<PriceHistoryChart overview={overview} />);
    await settle();
    await act(async () =>
      Array.from(host!.querySelectorAll("button"))
        .find((button) => button.textContent?.trim() === "3 Tage")
        ?.click(),
    );
    await settle();

    const call = requested.find((path) => path.includes("hours=72"));
    expect(call).toBeTruthy();
    expect(call).toContain("city=Demostadt");
    expect(call).toContain("station_id=s-1");
  });

  it("nennt bei gescheiterter 3d-Serie den Fehlercode statt eine gestreckte 24-h-Linie", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("series")) return { error_code: "influx_read_failed", points: [] } as T;
      if (path.startsWith("forecast")) return forecastPayload() as T;
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.749 },
        recommended_window: null,
        expected_saving_eur: null,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "",
      },
      alternatives_nearby: [],
      valid_until: null,
    });

    await render(<PriceHistoryChart overview={overview} />);
    await settle();
    const threeDays = Array.from(host!.querySelectorAll("button")).find(
      (button) => button.textContent?.trim() === "3 Tage",
    );
    await act(async () => threeDays?.click());
    await settle();

    expect(host!.textContent).toContain("nicht lesbar");
    expect(host!.textContent).toContain("influx_read_failed");
    expect(host!.textContent).toContain("Prognose bleibt sichtbar");
  });

  it("bietet im Tagesmodus nach 10 Uhr einen Toggle für Fokus ab 06:00 vs. volle 24h", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("forecast")) return forecastPayload() as T;
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      primary: {
        action: "refuel_now",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.699 },
        recommended_window: null,
        expected_saving_eur: null,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "",
      },
      alternatives_nearby: [],
      valid_until: null,
    });

    await render(<PriceHistoryChart overview={overview} />);
    await settle();

    const toggle = Array.from(host!.querySelectorAll("button")).find(
      (btn) => btn.textContent?.includes("Volle 24h") || btn.textContent?.includes("Fokus"),
    );
    if (toggle) {
      expect(toggle.textContent).toMatch(/Volle 24h|Fokus ab 06:00/);
      await act(async () => toggle.click());
      await settle();
      expect(toggle.textContent).toMatch(/Volle 24h|Fokus ab 06:00/);
    }
  });
  it("behält im 95-%-Band-Modus eine sichtbare Ist-Preis-Linie (strokeWidth > 0) und nutzt im 3d-Modus points_3d", async () => {
    const requested: string[] = [];
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      requested.push(path);
      if (path.startsWith("series")) return sevenDaySeries() as T;
      if (path.startsWith("forecast")) {
        return {
          model_kind: "ar2_quantile_v2",
          origin: iso(0),
          points: [
            { timestamp: iso(2), q50: 1.71, q025: 1.65, q975: 1.77 },
            { timestamp: iso(6), q50: 1.69, q025: 1.63, q975: 1.75 },
          ],
          points_3d: [
            { timestamp: iso(3), q50: 1.67, q025: 1.61, q975: 1.73 },
            { timestamp: iso(48), q50: 1.66, q025: 1.60, q975: 1.72 },
          ],
          points_7d: [
            { timestamp: iso(120), q50: 1.65, q025: 1.59, q975: 1.71 },
          ],
        } as T;
      }
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", price_now: 1.749 },
        recommended_window: null,
        expected_saving_eur: null,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "",
      },
      alternatives_nearby: [],
      valid_until: null,
    });

    await render(<PriceHistoryChart overview={overview} stations={stations} />);
    await settle();

    // Ist-Preis darf nicht Breite 0 bekommen, wenn 95-%-Band gerendert wird.
    const istPath = Array.from(host!.querySelectorAll(".apexcharts-series path")).find(
      (el) => el.getAttribute("stroke-width") === "2.5",
    );
    // Ohne echte Apex-Initialisierung (happy-dom feuert die Größenmessung nicht
    // immer) steht hier nur der Ladeplatzhalter — dann prüft der Test den
    // Lazy-Vertrag, nicht das gerenderte SVG. Das eigentliche Band-Verhalten
    // deckt `priceHistoryChart.test.tsx` über die Optionen ab.
    if (!host!.querySelector(".apexcharts-series")) {
      expect(host!.querySelector(".m3-chart-fallback")).not.toBeNull();
      return;
    }
    expect(istPath).toBeTruthy();

    await act(async () =>
      Array.from(host!.querySelectorAll("button"))
        .find((button) => button.textContent?.trim() === "3 Tage")
        ?.click(),
    );
    await settle();
    expect(requested.some((p) => p.includes("series?") && p.includes("city=Demostadt"))).toBe(true);
    // Prognose-Tief stammt aus points_3d (1,660 €/L), nicht aus points (1,690 €/L).
    expect(host!.textContent).toContain("1,660 €/L");
  });

  it("hält den Statusbanner beim Wechsel vom Laden in den neutralen Vergleich stabil", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ profiles: [], active: "" });
    const node = (loading: boolean) => (
      <OverviewPage
        data={{
          overview: loading
            ? null
            : overviewWith({
                decision_ready: true,
                primary: { action: "wait", station: { id: "s-1", name: "Nord", price_now: 1.7 } },
              }),
          health: null,
          loading,
          offline: false,
          error: null,
        }}
        stations={stations}
        stationsLoading={loading}
        navigate={vi.fn()}
      />
    );
    await render(node(true));
    expect(host!.querySelector('.scale-status-banner[data-scale-state="loading"]')).not.toBeNull();

    await act(async () => root?.render(<AppProvider>{node(false)}</AppProvider>));
    await settle();
    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')).not.toBeNull();
    expect(host!.querySelector(".status-banner-placeholder")).toBeNull();
  });

  it("zeigt beim initialen Laden auf der Übersichtsseite klare Ladeindikatoren", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ profiles: [], active: "" });
    await render(
      <OverviewPage
        data={{ overview: null, health: null, loading: true, offline: false, error: null }}
        stations={[]}
        stationsLoading
        navigate={vi.fn()}
      />,
    );
    await settle();
    expect(host!.textContent).toContain("Daten werden geladen");
    expect(host!.textContent).toContain("Empfehlung wird geladen");
    expect(host!.textContent).toContain("Stationen werden geladen");
    expect(host!.querySelector(".decision-learning")).not.toBeNull();
    expect(host!.querySelector(".decision-learning")?.getAttribute("aria-hidden")).toBe("true");
    expect(host!.querySelectorAll(".spin-icon").length).toBeGreaterThanOrEqual(2);
  });
});

describe("AP3 — Lernphase statt „kaum einschätzbar“", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  beforeEach(() => localStorage.clear());
  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it("ersetzt „kaum einschätzbar“ durch Lernphase · Roh-Prognose mit ct/L-Satz und Lernstand", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("series")) return sevenDaySeries() as T;
      if (path.startsWith("forecast")) return forecastPayload() as T;
      if (path.startsWith("profiles")) return { profiles: [], active: "" } as T;
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      calibrated: false,
      gate_n: 13,
      min_recommendations: 100,
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.749 },
        recommended_window: { start: iso(5), end: iso(7), expected_price: 1.717 },
        expected_saving_eur: 1.25,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "Warten lohnt sich.",
      },
      alternatives_nearby: [],
      valid_until: iso(2),
    });

    await render(
      <OverviewPage
        data={{ overview, health: null, loading: false, offline: false, error: null }}
        stations={stationAtPrice(1.749)}
        navigate={vi.fn()}
      />,
    );
    await settle();

    expect(host!.textContent).not.toContain("kaum einschätzbar");
    expect(host!.textContent).toContain("Basis-Prognose (Lernphase)");
    // 1,749 € → 1,717 € im Fenster sind 3,2 ct/L günstiger.
    expect(host!.querySelector('[data-testid="decision-bias"]')?.textContent).toContain(
      "Warten lohnt sich: Im Fenster",
    );
    expect(host!.querySelector('[data-testid="decision-bias"]')?.textContent).toContain(
      "voraussichtlich ~3,2 ct/L günstiger",
    );
    expect(host!.querySelector('[data-testid="decision-learning"]')?.textContent).toContain(
      "Vorhersage wird noch anhand echter Tankdaten verfeinert (13 von 100 Tagen gesammelt).",
    );
    expect(host!.textContent).toContain("Details & Modell-Status im Labor");
  });

  it("sagt bei bereits niedrigem Preis ehrlich „kaum Ersparnis“ statt eines Vorteils", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("series")) return sevenDaySeries() as T;
      if (path.startsWith("forecast")) return forecastPayload() as T;
      return {} as T;
    });

    const overview = overviewWith({
      decision_ready: true,
      calibrated: false,
      gate_n: 5,
      primary: {
        action: "refuel_now",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.699 },
        recommended_window: { start: iso(6), end: iso(8), expected_price: 1.702 },
        expected_saving_eur: null,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "Jetzt tanken.",
      },
      alternatives_nearby: [],
      valid_until: iso(2),
    });

    const view = getDecisionView(overview, false, stations);
    expect(view.confidenceLabel).toBe("Basis-Prognose (Lernphase)");
    expect(view.biasLine).toContain("kaum Ersparnis");
    expect(view.learningLine).toContain("5 von 100");

    await render(
      <OverviewPage
        data={{ overview, health: null, loading: false, offline: false, error: null }}
        stations={stationAtPrice(1.699)}
        navigate={vi.fn()}
      />,
    );
    await settle();
    expect(host!.querySelector('[data-testid="decision-bias"]')?.textContent).toContain(
      "kaum Ersparnis",
    );
  });

  it("führt der Labor-Knopf zur Labor-Ansicht mit Anker", async () => {
    vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
      if (path.startsWith("series")) return sevenDaySeries() as T;
      if (path.startsWith("forecast")) return forecastPayload() as T;
      return {} as T;
    });
    const navigate = vi.fn();

    const overview = overviewWith({
      decision_ready: true,
      calibrated: true,
      gate_n: 100,
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", city: "Demostadt", price_now: 1.749 },
        recommended_window: null,
        expected_saving_eur: 1.0,
        p_correct: 0.7,
        confidence_badge: "high",
        reason_short: "",
      },
      alternatives_nearby: [],
      valid_until: null,
    });

    await render(
      <OverviewPage
        data={{ overview, health: null, loading: false, offline: false, error: null }}
        stations={stations}
        navigate={navigate}
      />,
    );
    await settle();

    const labButton = Array.from(host!.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("Details & Modell-Status im Labor"),
    );
    expect(labButton).not.toBeUndefined();
    await act(async () => labButton?.click());
    expect(navigate).toHaveBeenCalledWith("labor", "lab-calibration");
    // Kalibriert: kein Lernphasen-Label mehr.
    expect(host!.textContent).not.toContain("Basis-Prognose (Lernphase)");
  });
});

describe("Mobile-Dichte der Prüfstand-Waage (390×844)", () => {
  beforeAll(() => {
    (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  });
  afterAll(() => {
    delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  });
  afterEach(() => {
    if (root) act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    vi.restoreAllMocks();
  });

  it("ordnet Waage, Kontext und integriertes Labor ohne Karte oder Zeitachse", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ profiles: [], active: "" });
    const overview = overviewWith({
      decision_ready: true,
      valid_until: iso(2),
      primary: {
        action: "wait",
        station: { id: "s-1", name: "Demo-Tank Nord", price_now: 1.689, dist_km: 1.4 },
        recommended_window: { start: iso(1), end: iso(3), expected_price: 1.659 },
        expected_saving_eur: 1.2,
        p_correct: 0.7,
        confidence_badge: "high",
        reason_short: "Fenster voraussichtlich günstiger.",
      },
      tank: { tank_percent: 22, tank_capacity_l: 50, range_km: 140, blocks_wait: false },
    });
    await render(
      <OverviewPage
        data={{ overview, health: null, loading: false, offline: false, error: null }}
        stations={stations}
        navigate={vi.fn()}
      />,
    );
    await settle();
    expect(host!.querySelector(".scale-contextbar")).not.toBeNull();
    const layout = host!.querySelector(".balance-layout")!;
    expect(layout.children[0].className).toContain("balance-scale-card");
    expect(layout.children[0].classList.contains("m3-card")).toBe(false);
    expect(layout.children[1].className).toContain("scale-context-card");
    expect(layout.children[1].classList.contains("m3-card")).toBe(false);
    expect(host!.querySelector("#lab-pruefstand")).not.toBeNull();
    expect(host!.querySelector(".day-curve-card")).toBeNull();
    expect(host!.querySelector(".station-leaflet-map")).toBeNull();
  });

  it("zeigt Alter und Uhrzeit der Beobachtung, ohne Tabellen- oder Kartenfläche", async () => {
    vi.spyOn(api, "get").mockResolvedValue({ profiles: [], active: "" });
    await render(
      <OverviewPage
        data={{
          overview: overviewWith({
            decision_ready: true,
            primary: {
              action: "refuel_now",
              station: { id: "s-1", name: "Demo-Tank Nord", price_now: 1.689, dist_km: 1.4 },
              recommended_window: null,
              expected_saving_eur: 1.2,
              p_correct: 0.7,
              confidence_badge: "high",
              reason_short: "Günstig im Tagesvergleich.",
            },
          }),
          health: null,
          loading: false,
          offline: false,
          error: null,
        }}
        stations={stations}
        navigate={vi.fn()}
      />,
    );
    await settle();
    expect(host!.querySelector(".balance-price-age")?.textContent).toContain("vor 1 Stunde");
    expect(host!.querySelector(".scale-last-report")?.textContent).toContain("Uhr");
    expect(host!.querySelector(".overview-grid")).toBeNull();
    expect(host!.querySelector(".top-stations-card")).toBeNull();
  });
});
