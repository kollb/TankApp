// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, afterAll, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { HealthResponse, OverviewResponse, Station } from "../../api/types";
import { AppProvider } from "../../state/AppContext";
import { OverviewPage } from "./OverviewPage";

const now = Date.now();
const at = (minutesFromNow: number) => new Date(now + minutesFromNow * 60_000).toISOString();

const station: Station = {
  station_id: "s-1",
  city: "Frankfurt am Main",
  name: "Prüfstand Nord",
  brand: "TankApp",
  price: 1.739,
  last_price: 1.739,
  observed_at: at(-11),
  status: "open",
  fresh: true,
  dist_km: 1.2,
};

function overview(
  decisionReady: boolean,
  action: "wait" | "refuel_now" | "no_advice" = "wait",
  extra: Record<string, unknown> = {},
): OverviewResponse {
  return {
    generated_at: at(0),
    decide: {
      decision_ready: decisionReady,
      blocking_reasons: decisionReady ? [] : ["quality_missing"],
      valid_until: at(45),
      calibrated: false,
      gate_n: 34,
      min_recommendations: 100,
      primary: {
        action,
        station: {
          id: "s-1",
          name: station.name,
          city: station.city,
          price_now: station.price,
          observed_at: station.observed_at,
          fresh: station.fresh,
        },
        recommended_window: {
          start: at(60),
          end: at(120),
          expected_price: 1.709,
          expected_saving_eur: 1.5,
        },
        expected_saving_eur: 1.5,
        p_correct: 0.7,
        confidence_badge: "medium",
        reason_short: "Das modellierte Fenster könnte günstiger sein.",
      },
      alternatives_nearby: [],
      stats_summary: {},
      episodes: { count: 0, episodes: [] },
      day: null,
      ...extra,
    } as unknown as OverviewResponse["decide"],
    stats_summary: {},
    episodes: { count: 0, episodes: [] },
    day: null,
  };
}

const stats = {
  live_advice: {
    wins: 8,
    n: 12,
    gate_n: 34,
    gate_wins: 22,
    gate_brier: 0.143,
    gate_mae_ct: 1.6,
    hit_rate: 0.667,
    release_block_counts: { quality_missing: 2, price_stale: 1 },
    release_blocked_n: 3,
    release_block_unknown_n: 1,
    min_recommendations: 100,
    release_ready: true,
    calibrated: false,
    gate_context: { calibration_mode: "raw" },
    reliability: [{ bin: 7, range: "70–80%", count: 10, mean_p: 0.72, empirical_hit_rate: 0.7 }],
    last_settled_at: at(-30),
  },
  quality_metrics: { picp_95: 91.2 },
};

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function settle(): Promise<void> {
  for (let round = 0; round < 3; round += 1) {
    await act(async () => {
      await new Promise((resolve) => window.setTimeout(resolve, 0));
    });
  }
}

async function renderPage(
  payload: {
    overview: OverviewResponse | null;
    health?: HealthResponse | null;
    offline?: boolean;
    loading?: boolean;
    stations?: Station[];
  },
  options: {
    emptyLab?: boolean;
    labStats?: Record<string, unknown>;
    navigate?: (tab: "stationen" | "labor", anchor?: string) => void;
  } = {},
) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  vi.spyOn(api, "post").mockResolvedValue({} as never);
  vi.spyOn(api, "get").mockImplementation(async <T,>(path: string) => {
    if (path.startsWith("profiles")) return { profiles: [], active: "" } as T;
    if (path.startsWith("stats/summary")) {
      if (payload.offline) throw new Error("Offline");
      return (options.labStats ?? (options.emptyLab ? {} : stats)) as T;
    }
    if (path.startsWith("jobs")) {
      if (payload.offline) throw new Error("Offline");
      return options.emptyLab
        ? ({ jobs: {} } as T)
        : ({
            jobs_enabled: true,
            jobs: {
              settlement: { state: "success", last_success_at: at(-30) },
              replay: {
                state: "success",
                runs: [{ status: "success", started_at: at(-90), finished_at: at(-80) }],
              },
            },
          } as T);
    }
    return {} as T;
  });
  await act(async () => {
    root?.render(
      <AppProvider>
        <OverviewPage
          data={{
            overview: payload.overview,
            health: payload.health ?? null,
            loading: payload.loading ?? false,
            offline: payload.offline ?? false,
            error: payload.offline ? "Backend nicht erreichbar" : null,
            updatedAt: now,
            refresh: vi.fn(),
          }}
          stations={payload.stations ?? [station]}
          navigate={options.navigate ?? vi.fn()}
        />
      </AppProvider>,
    );
  });
  await settle();
}

describe("Prüfstand-Waage: Freigabe, Sperre und Offline bleiben getrennt", () => {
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

  it("zeigt bei gültiger Freigabe beobachteten Jetzt-Preis, modelliertes Fenster und nur möglichen Vorteil", async () => {
    await renderPage({ overview: overview(true) });

    const banner = host!.querySelector('.scale-status-banner[data-scale-state="approved"]')!;
    expect(banner.classList.contains("scale-status-approved")).toBe(true);
    expect(banner.textContent).toContain("Freigabe aktiv · Empfehlung bis");
    expect(banner.textContent).toContain("Uhr");
    expect(host!.textContent).toContain("Jetzt · Beobachtet");
    expect(host!.textContent).toContain("1,739 €/L");
    expect(host!.textContent).toContain("Später · Modelliert");
    expect(host!.textContent).toContain("1,709 €/L");
    expect(host!.querySelector('[data-testid="balance-advantage"]')?.textContent)
      .toContain("Möglich: ca. 3,0 ct/L gegenüber dem beobachteten Preis.");
    expect(host!.textContent).not.toContain("1,50 €");
    expect(host!.textContent).toContain("keine Garantie");
    expect(host!.textContent).toContain("Warten bis");
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("later");
  });

  it("vergleicht das Modell nur mit der entschiedenen Station, nicht mit einer fremden frischen Station", async () => {
    const otherStation: Station = {
      ...station,
      station_id: "s-2",
      name: "Andere Station",
      price: 1.599,
      last_price: 1.599,
    };
    await renderPage({ overview: overview(true), stations: [otherStation] });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="approved"]')).not.toBeNull();
    expect(host!.querySelector(".balance-pan-observed .balance-price")?.textContent).toBe("1,739 €/L");
    expect(host!.querySelector('[data-testid="balance-advantage"]')?.textContent)
      .toContain("ca. 3,0 ct/L");
    expect(host!.querySelector(".scale-context-observed")?.textContent).toContain("Prüfstand Nord");
  });

  it("unterdrückt eine zwischengespeicherte Handlung während einer Aktualisierung", async () => {
    await renderPage({ overview: overview(true), loading: true });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="loading"]')?.textContent)
      .toContain("Daten werden geladen");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("bleibt bei fehlender Gültigkeit trotz decision_ready neutral", async () => {
    const noValidity = overview(true);
    noValidity.decide.valid_until = null;
    await renderPage({ overview: noValidity });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')?.textContent)
      .toContain("Gültigkeitszeitpunkt nicht gemeldet");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("sperrt eine abgelaufene Entscheidung und blendet Fenster und Vorteil aus", async () => {
    const expired = overview(true);
    expired.decide.valid_until = at(-1);
    await renderPage({ overview: expired });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="blocked"]')?.textContent)
      .toContain("Diese Entscheidung ist abgelaufen");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("zeigt einen ruhigen Sperrstatus mit Gründen hinter Warum?, ohne roten Alarm oder doppelten Urteilstext", async () => {
    const blocked = overview(false, "no_advice", {
      blocking_reasons: ["regime_check_pending", "m7_pending", "quality_missing"],
    });
    const navigate = vi.fn();
    await renderPage({ overview: blocked }, { navigate });

    const banner = host!.querySelector('.scale-status-banner[data-scale-state="blocked"]')!;
    expect(banner.classList.contains("scale-status-neutral")).toBe(true);
    expect(banner.classList.contains("scale-status-risk")).toBe(false);
    expect(banner.textContent).toContain("Keine Empfehlung · nur Preisvergleich");
    expect(banner.textContent).not.toContain("Freigabe gesperrt");
    expect(banner.textContent).not.toContain("Betreiber");
    expect(banner.textContent).not.toContain("A14");
    expect(banner.querySelector("svg.lucide-wifi-off")).toBeNull();
    expect(banner.querySelector("svg.lucide-info")).not.toBeNull();

    const details = banner.querySelector("details.scale-status-details")!;
    expect(banner.getAttribute("role")).toBeNull();
    expect(banner.querySelector(".scale-status-main")?.getAttribute("role")).toBe("status");
    expect(details.hasAttribute("open")).toBe(false);
    expect(details.querySelector("summary")?.textContent).toContain("Warum?");
    expect(banner.querySelectorAll(".scale-status-blockers li")).toHaveLength(2);
    expect(banner.textContent).toContain("Marktregel: Prüfung offen.");
    expect(banner.textContent).toContain("Statistik: Brier-Skill noch nicht sicher besser als Vergleich.");
    expect(banner.textContent).not.toContain("Fehlt: Freigabe-Checkliste im Labor");

    const link = banner.querySelector<HTMLButtonElement>(".scale-status-lab-link")!;
    expect(link.textContent).toContain("Details im Labor");
    await act(async () => link.click());
    expect(navigate).toHaveBeenCalledWith("labor", "lab-release-checklist");

    const verdictBand = host!.querySelector('[data-testid="verdict-band"]')!;
    expect(verdictBand.textContent).toContain("Nur Preisvergleich");
    expect(verdictBand.textContent).toContain("Beobachtet: 1,739 €/L");
    expect(verdictBand.textContent).not.toContain("keine Empfehlung");
    expect(verdictBand.textContent).not.toContain("Kein Vorteil");
  });

  it("zeigt bei fehlenden Sperrgründen weiterhin Warum? und den Labor-Link", async () => {
    const blocked = overview(false, "no_advice", { blocking_reasons: [] });
    await renderPage({ overview: blocked });

    const banner = host!.querySelector('.scale-status-banner[data-scale-state="blocked"]')!;
    expect(banner.querySelector("details.scale-status-details")).not.toBeNull();
    expect(banner.textContent).toContain("Keine einzelnen Sperrgründe gemeldet.");
    expect(banner.querySelector(".scale-status-lab-link")?.textContent).toContain("Details im Labor");
  });

  it("behandelt no_advice als gesperrt, auch wenn decision_ready widersprüchlich true ist", async () => {
    await renderPage({ overview: overview(true, "no_advice") });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="blocked"]')).not.toBeNull();
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("bleibt bei einem explizit nicht frischen Preis neutral", async () => {
    await renderPage({ overview: overview(true), stations: [{ ...station, fresh: false }] });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')?.textContent)
      .toContain("als nicht frisch gemeldet");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("bleibt bei nicht gemeldeter Frische neutral statt sie zu unterstellen", async () => {
    const { fresh: _fresh, ...stationWithoutFreshness } = station;
    await renderPage({
      overview: overview(true),
      stations: [stationWithoutFreshness],
    });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')?.textContent)
      .toContain("Frische des Stationspreises nicht gemeldet");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
  });

  it("bleibt ohne Zeitstempel der Beobachtung neutral und zeigt das fehlende Alter", async () => {
    await renderPage({
      overview: overview(true),
      stations: [{ ...station, observed_at: null }],
    });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')?.textContent)
      .toContain("Beobachtungszeitpunkt des Stationspreises fehlt");
    expect(host!.querySelector(".balance-price-age")?.textContent)
      .toContain("Alter — · Zeitpunkt unbekannt");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
  });

  it("weist einen freigegebenen Unterschied unter der Decision-Schwelle nicht als Vorteil aus", async () => {
    const smallDifference = overview(true);
    smallDifference.decide.primary.recommended_window = {
      ...smallDifference.decide.primary.recommended_window!,
      expected_price: 1.735,
    };
    await renderPage({ overview: smallDifference });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="approved"]')).not.toBeNull();
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector(".balance-advantage")?.textContent).toContain("Unter 0,5 ct/L");
    expect(host!.querySelector('[data-testid="decision-bias"]')?.textContent).toContain("kaum Ersparnis");
  });

  it("sperrt bei quality_missing Fenster, Vorteil und Handlung, lässt nur den Preisvergleich", async () => {
    const blocked = overview(false, "wait", { blocking_reasons: ["quality_missing", "price_stale"] });
    await renderPage({ overview: blocked });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="blocked"]')?.textContent)
      .toContain("Prognosegüte wird noch aufgebaut");
    const currentBlockers = host!.querySelector(".bench-blocking-details ul")?.textContent ?? "";
    expect(currentBlockers).toContain("Prognosegüte wird noch aufgebaut");
    expect(currentBlockers).toContain("Aktueller Preis ist veraltet");
    expect(host!.textContent).toContain("Nur Preisvergleich");
    expect(host!.textContent).toContain("Jetzt · Beobachtet");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.textContent).not.toContain("Warten bis");
    expect(host!.textContent).not.toContain("1,709 €/L");
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("beantwortet die drei Fragen bei gesperrter Freigabe getrennt — ohne erfundene Empfehlung", async () => {
    const second: Station = {
      ...station,
      station_id: "s-2",
      name: "Prüfstand Süd",
      price: 1.699,
      last_price: 1.699,
      observed_at: at(-6),
    };
    await renderPage({
      overview: overview(false, "no_advice", { blocking_reasons: ["quality_missing", "price_stale"] }),
      stations: [station, second],
    });

    const section = host!.querySelector('[data-testid="blocked-answers"]');
    expect(section).not.toBeNull();
    const cards = Array.from(section!.querySelectorAll(".blocked-answer"));
    expect(cards).toHaveLength(3);

    // Genau der Preis, den die Waage zeigt (gesperrt: günstigster frischer).
    const panPrice = host!.querySelector(".balance-pan-observed .balance-price")?.textContent?.trim();
    expect(panPrice).toBe("1,699 €/L");

    // a) Marktvergleich: beobachteter Preis, ausdrücklich keine Prognose.
    expect(cards[0].textContent).toContain("Marktvergleich · keine Prognose");
    expect(cards[0].textContent).toContain("Preis-Einordnung jetzt");
    expect(cards[0].textContent).toContain(panPrice!);
    expect(cards[0].textContent).toContain("Günstigster der 2 frischen Preise");

    // b) Umweg nur mit zwei frischen Preisen, ohne Vorteilsbehauptung.
    expect(cards[1].textContent).toContain("Hier oder woanders?");
    expect(cards[1].textContent).toContain("1,739 €/L");
    expect(cards[1].textContent).toContain("ohne Fahrtkosten");
    expect(cards[1].textContent).not.toContain("günstiger als hier");

    // c) Warte-Empfehlung pausiert mit genau einem Grund.
    expect(cards[2].textContent).toContain("Heute oder später?");
    expect(cards[2].textContent).toContain("Pausiert");
    expect(cards[2].textContent).toContain("Prognosegüte wird noch aufgebaut");
    expect(cards[2].textContent).not.toContain("Aktueller Preis ist veraltet");

    // Das Gate bleibt zu: keine Warte- oder Tank-Handlung im sichtbaren Text.
    expect(host!.textContent).not.toContain("Warten bis");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
  });

  it("lässt die drei Antworten bei aktiver Freigabe weg", async () => {
    await renderPage({ overview: overview(true) });
    expect(host!.querySelector('[data-testid="blocked-answers"]')).toBeNull();
  });

  it("zeigt offline den letzten Stationsstand, aber keine neue Freigabe oder Modellzahlen", async () => {
    await renderPage({ overview: overview(true), offline: true });

    const banner = host!.querySelector('.scale-status-banner[data-scale-state="offline"]')!;
    expect(banner.classList.contains("scale-status-risk")).toBe(true);
    expect(banner.querySelector("svg.lucide-wifi-off")).not.toBeNull();
    expect(banner.textContent).toContain("nur orientieren");
    expect(host!.textContent).toContain("1,739 €/L");
    expect(host!.textContent).toContain("vor 11 Minuten");
    expect(host!.textContent).toContain("Nur orientieren");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.textContent).not.toContain("1,709 €/L");
    expect(host!.textContent).not.toContain("Warten bis");
    expect(host!.textContent).toContain("Backend offline · letzter Gate-Stand; Laborwerte nicht verfügbar.");
    expect(host!.querySelector(".bench-gate-line")?.textContent).toContain("letzter Stand: freigegeben");
    expect(host!.textContent).toContain("Nur lesend/orientierend. Keine aktive Steuerung.");
  });

  it("kennzeichnet Offline-Laborwerte aus dem letzten API-Stand ausdrücklich als stale", async () => {
    const previous = overview(true);
    previous.stats_summary = stats;
    await renderPage({ overview: previous, offline: true });

    expect(host!.textContent).toContain("Backend offline · letzter verfügbarer Laborstand.");
    expect(host!.querySelector("#lab-pruefstand")?.textContent).toContain("0,143");
    expect(host!.querySelector('.scale-status-banner[data-scale-state="offline"]')).not.toBeNull();
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
  });

  it("zeigt Preisabruf-Alter und Uhrzeit getrennt vom älteren Stationsbeobachtungszeitpunkt", async () => {
    await renderPage({
      overview: overview(true),
      health: {
        prices: { fetched_at: at(-2) },
        collector: { last_poll_at: at(-1), available: true },
      },
      stations: [{ ...station, observed_at: at(-10) }],
    });

    const report = host!.querySelector(".scale-last-report")!;
    expect(report.textContent).toContain("vor 2 Minuten");
    expect(report.textContent).toContain("Uhr");
    expect(report.textContent).toContain("Zeitpunkt des letzten Preisabrufs");
    expect(host!.querySelector(".balance-price-age")?.textContent).toContain("vor 10 Minuten");
  });

  it("integriert echte Labor-KPIs, Gate-Ziel, Reliability, Settlement und Replay read-only", async () => {
    await renderPage({ overview: overview(true) });

    const bench = host!.querySelector("#lab-pruefstand")!;
    expect(bench.textContent).toContain("Gate: freigegeben · 34 / 100");
    expect(bench.textContent).toContain("22 / 34 · 64,7 %");
    expect(bench.textContent).toContain("0,143");
    expect(bench.textContent).toContain("91,2 %");
    expect(bench.textContent).toContain("1,6 ct/L");
    expect(bench.textContent).toContain("raw · unkalibriert");
    expect(bench.textContent).toContain("Reliability & Replay");
    expect(bench.querySelector(".reliability-row")?.textContent).toContain("70 %–80 %");
    expect(bench.querySelector(".reliability-row")?.textContent).toContain("72 %");
    expect(bench.querySelector(".reliability-row")?.textContent).toContain("70 %");
    expect(bench.textContent).toContain("Abgerechnete Freigabesperren (30 Tage)");
    expect(bench.querySelector(".bench-blocking-history ul")?.textContent).toContain("2");
    expect(bench.textContent).toContain("Letzte Abrechnung");
    expect(bench.textContent).toContain("Letzter Replay");
    expect(bench.textContent).toContain("Prüfung, keine Live-Aktion");
    expect(host!.querySelector(".day-curve-card")).toBeNull();
    expect(host!.querySelector(".station-leaflet-map")).toBeNull();
    expect(api.post).not.toHaveBeenCalled();
  });

  it("verwendet den Live-Gate- oder Decision-Status statt des Stats-Summary-Sentinels", async () => {
    const staleStatsDecisionFlag = {
      ...stats,
      decision_ready: false,
      live_advice: {
        ...stats.live_advice,
        release_ready: undefined,
      },
    };
    await renderPage(
      { overview: overview(true) },
      { labStats: staleStatsDecisionFlag },
    );

    expect(host!.querySelector(".bench-gate-line")?.textContent)
      .toContain("Gate: freigegeben · 34 / 100");
  });

  it("hält ein freigegebenes Modell bei fehlendem beobachtetem Preis neutral", async () => {
    const withoutPrice = overview(true);
    withoutPrice.decide.primary.station.price_now = null;
    await renderPage({ overview: withoutPrice, stations: [] });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')?.textContent)
      .toContain("Kein beobachteter Stationspreis verfügbar");
    expect(host!.querySelector(".balance-price")?.textContent).toBe("—");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.querySelector('[data-testid="balance-needle"]')?.getAttribute("data-position"))
      .toBe("neutral");
  });

  it("kennzeichnet fehlende Gate-Daten als nicht bestätigt statt als abgelehnt", async () => {
    await renderPage({ overview: null, stations: [] }, { emptyLab: true });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="neutral"]')?.textContent)
      .toContain("Freigabe nicht bestätigt");
    expect(host!.querySelector(".bench-gate-line")?.textContent)
      .toContain("Gate: nicht bestätigt · — / 100");
    expect(host!.querySelector(".bench-gate-status")?.textContent)
      .toContain("Freigabestatus nicht verfügbar");
    expect(host!.querySelector(".m3-stat-value")?.textContent).toBe("—");
    expect(host!.textContent).toContain("Reliability-Daten im Statistikstand nicht enthalten.");
  });

  it("zeigt für fehlende Beobachtung, Gültigkeit und Labor-Messwerte keine erfundenen Zahlen", async () => {
    const missing = overview(true, "wait", {
      valid_until: "invalid-date",
      primary: {
        action: "wait",
        station: { id: "missing", name: "Keine Station", price_now: null },
        recommended_window: { start: at(60), end: at(120), expected_price: 1.2 },
        expected_saving_eur: 9,
        p_correct: null,
        confidence_badge: "low",
        reason_short: "",
      },
    });
    await renderPage({ overview: missing, stations: [] }, { emptyLab: true });

    expect(host!.querySelector('.scale-status-banner[data-scale-state="blocked"]')?.textContent)
      .toContain("Gültigkeitszeitpunkt ist ungültig");
    expect(host!.querySelector(".balance-price")?.textContent).toBe("—");
    expect(host!.querySelector(".balance-model-price")?.textContent).toBe("—");
    expect(host!.querySelector('[data-testid="balance-advantage"]')).toBeNull();
    expect(host!.textContent).toContain("Brier");
    expect(host!.textContent).toContain("Reliability-Daten im Statistikstand nicht enthalten.");
    expect(host!.textContent).toContain("Im Statistikstand nicht enthalten");
  });
});
