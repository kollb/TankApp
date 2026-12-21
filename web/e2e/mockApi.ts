import type { Page, Route } from "@playwright/test";

type MockOptions = { blocked?: boolean; gateReached?: boolean };

export interface MockApiState {
  requests: string[];
  activeProfileId: string;
}

const profiles = [
  {
    id: "commuter",
    name: "Pendler",
    fuel: "e5",
    liters: 40,
    consumption: 7,
    time_value_eur_h: 0,
    speed_kmh: 45,
    detour_mode: "onroute",
    tank_capacity_l: 50,
  },
  {
    id: "diesel-car",
    name: "Diesel-Fahrzeug",
    fuel: "diesel",
    liters: 45,
    consumption: 6,
    time_value_eur_h: 12,
    speed_kmh: 50,
    detour_mode: "dedicated",
    tank_capacity_l: 62,
  },
];

function stations(fuel: string, generatedAt: string) {
  const fetchedAt = Date.parse(generatedAt);
  return [
    {
      station_id: "station-nord",
      city: "Frankfurt",
      name: "Test-Tankstelle Nord",
      brand: "Test",
      fuel,
      price: 1.699,
      last_price: 1.709,
      status: "open",
      fresh: true,
      age_minutes: 2,
      observed_at: new Date(fetchedAt - 2 * 60_000).toISOString(),
      dist_km: 2.3,
      lat: null,
      lon: null,
      maps_url: null,
    },
    {
      station_id: "station-west",
      city: "Frankfurt",
      name: "Test-Tankstelle West",
      brand: "Test",
      fuel,
      price: 1.749,
      last_price: 1.749,
      status: "open",
      fresh: true,
      age_minutes: 4,
      observed_at: new Date(fetchedAt - 4 * 60_000).toISOString(),
      dist_km: 3.1,
      lat: null,
      lon: null,
      maps_url: null,
    },
  ];
}

function decision(blocked: boolean, generatedAt: string, gateReached: boolean) {
  const action = blocked ? "wait" : "refuel_now";
  const base = Date.parse(generatedAt);
  return {
    primary: {
      action,
      // `city` gehört zum Vertrag: Ohne sie fällt die Verlaufs-Serie auf die
      // (leere) Präferenz zurück, und ein stationgebundener Abruf unterbleibt.
      station: {
        id: "station-nord",
        name: "Test-Tankstelle Nord",
        city: "Frankfurt",
        price_now: 1.699,
        observed_at: new Date(base - 2 * 60_000).toISOString(),
        fresh: true,
        maps_url: null,
      },
      recommended_window: blocked ? null : {
        start: new Date(base + 60 * 60_000).toISOString(),
        end: new Date(base + 120 * 60_000).toISOString(),
        expected_price: 1.717,
      },
      expected_saving_eur: 4.25,
      p_correct: 0.8,
      confidence_badge: "medium",
      reason_short: "Frischer Beispielpreis.",
    },
    alternatives_nearby: [
      { station_id: "station-nord", name: "Test-Tankstelle Nord", brand: "Test", price: 1.699, delta_ct: 0, detour_km: 0, net_eur: 1.2, ref_price_fresh: true, price_fresh: true },
      { station_id: "station-west", name: "Test-Tankstelle West", brand: "Test", price: 1.749, delta_ct: 5, detour_km: 0, net_eur: 2.1, ref_price_fresh: true, price_fresh: true },
    ],
    valid_until: new Date(base + 180 * 60_000).toISOString(),
    decision_ready: !blocked,
    calibrated: false,
    gate_n: gateReached ? 115 : 13,
    min_recommendations: 100,
    release_ready: !blocked,
    blocking_reasons: blocked
      ? ["m7_pending", ...(gateReached ? ["regime_check_pending"] : [])]
      : [],
    tank: { range_km: 520, reserve_range_km: 70, state: "normal" },
  };
}

async function fulfillJson(route: Route, payload: unknown): Promise<void> {
  await route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(payload),
  });
}

export async function mockApi(page: Page, options: MockOptions = {}): Promise<MockApiState> {
  const state: MockApiState = { requests: [], activeProfileId: "commuter" };
  const now = new Date().toISOString();
  const blocked = options.blocked ?? false;
  const gateReached = options.gateReached ?? false;
  const decide = decision(blocked, now, gateReached);

  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api\/v1\//, "");
    const method = request.method();
    state.requests.push(`${method} ${path}${url.search}`);

    if (method === "GET" && path === "overview") {
      if (request.headers()["if-none-match"] === '"overview-v1"') {
        await route.fulfill({ status: 304, headers: { ETag: '"overview-v1"' } });
        return;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        headers: { ETag: '"overview-v1"' },
        body: JSON.stringify({
          generated_at: now,
          data_version: "mock-v1",
          decide,
          stats_summary: {},
          episodes: { count: 0, episodes: [] },
          day: {
            points: [
              { timestamp: "2026-11-28T09:00:00Z", price: 1.729, status: "observed" },
              { timestamp: "2026-11-28T10:00:00Z", price: 1.699, status: "observed" },
            ],
            error_code: null,
          },
        }),
      });
      return;
    }

    if (method === "GET" && path === "health") {
      await fulfillJson(route, {
        app: "TankApp",
        version: "0.80.0",
        commit: "test",
        station_count: 2,
        city_options: [{ value: "Frankfurt", label: "Frankfurt" }],
        prices: { fetched_at: now },
        collector: { available: true, last_poll_at: now },
        jobs: {},
      });
      return;
    }

    if (method === "GET" && path === "stations") {
      const fuel = url.searchParams.get("fuel") ?? "e10";
      await fulfillJson(route, {
        generated_at: now,
        cities: ["Frankfurt"],
        fuel,
        stations: stations(fuel, now),
        anchors: { Frankfurt: { lat: 50.1109, lon: 8.6821 } },
        connection_error: null,
        fresh_prices: 2,
      });
      return;
    }

    if (method === "GET" && path === "decide") {
      await fulfillJson(route, decide);
      return;
    }

    if (method === "GET" && path === "profiles") {
      await fulfillJson(route, { profiles, active: state.activeProfileId });
      return;
    }
    const activate = path.match(/^profiles\/([^/]+)\/activate$/);
    if (method === "POST" && activate) {
      state.activeProfileId = decodeURIComponent(activate[1]);
      await fulfillJson(route, { active: state.activeProfileId });
      return;
    }

    if (method === "GET" && path === "stats/summary") {
      await fulfillJson(route, {
        generated_at: now,
        city: "Frankfurt",
        fuel: url.searchParams.get("fuel") ?? "e10",
        backtest: { wins: 4, daysEval: 8, brier: 0.15, mae_ct: 3.2, decisionHour: 10, model: "demo" },
        quality_metrics: { picp_95: 77.8, provisional: true },
        estimated_days_remaining: 84,
        live_advice: {
          wins: 3,
          n: 6,
          brier: 0.14,
          n_brier: 6,
          gate_n: gateReached ? 115 : 13,
          gate_wins: gateReached ? 71 : 3,
          gate_hit_rate: gateReached ? 71 / 115 : 3 / 13,
          gate_skill_diff: blocked ? 0.01 : -0.03,
          gate_skill_diff_ci: blocked ? [-0.02, 0.04] : [-0.06, -0.01],
          gate_skill_ok: !blocked,
          gate_reliability_ok: !blocked,
          gate_bias_ok: !blocked,
          gate_provenance_complete: !blocked,
          statistical_verdict: !blocked,
          release_ready: !blocked,
          estimated_days_remaining: 84,
          gate_status: "Diagnosewerte verfügbar (vollständiger Demo-Status)",
          gate_context_key: "demo",
          gate_context: { fuel: "e10", calibration_mode: "raw", decision_contract: "decision-v1-sliding-60m" },
          gate_reliability_bins: [{ lo: 0, hi: 0.2, p: 0.1, rate: 0.5, n: 2 }],
          void_reason_counts: { no_advice: 7, no_realized_price: 2 },
          void_reason_counts_all: { no_advice: 9 },
          last_settled_at: new Date(Date.parse(now) - 12 * 60_000).toISOString(),
        },
      });
      return;
    }

    if (method === "GET" && path === "heatmap") {
      await fulfillJson(route, {
        generated_at: now,
        city: "Frankfurt",
        fuel: url.searchParams.get("fuel") ?? "e10",
        kind: "level",
        weeks: 6,
        days: ["Mo", "Di"],
        hours: [8, 9],
        matrix: [[1.719, 1.729], [1.739, null]],
      });
      return;
    }
    if (method === "GET" && path === "advice/diary") {
      await fulfillJson(route, { generated_at: now, count: 0, entries: [] });
      return;
    }
    if (method === "GET" && path === "series") {
      const hours = Number(url.searchParams.get("hours") ?? 24);
      const points = [] as Array<{ timestamp: string; price: number; status: string }>;
      const base = Date.parse(now);
      for (let hour = -hours; hour <= 0; hour += 1) {
        points.push({
          timestamp: new Date(base + hour * 3_600_000).toISOString(),
          price: Math.round((1.7 + Math.sin(hour / 9) * 0.05) * 1000) / 1000,
          status: "open",
        });
      }
      await fulfillJson(route, {
        generated_at: now,
        station_id: url.searchParams.get("station_id") ?? "station-nord",
        fuel: url.searchParams.get("fuel") ?? "e10",
        hours,
        points,
      });
      return;
    }

    if (method === "GET" && path === "jobs") {
      await fulfillJson(route, {
        generated_at: now,
        jobs_enabled: true,
        jobs: {
          settlement: { state: "success", last_success_at: new Date(Date.parse(now) - 12 * 60_000).toISOString() },
          replay: {
            state: "success",
            runs: [{
              status: "success",
              started_at: new Date(Date.parse(now) - 90 * 60_000).toISOString(),
              finished_at: new Date(Date.parse(now) - 80 * 60_000).toISOString(),
            }],
          },
          models: { state: "success", last_success_at: new Date(Date.parse(now) - 300 * 60_000).toISOString() },
        },
      });
      return;
    }

    if (method === "GET" && path === "forecast") {
      const base = Date.parse(now);
      const points = Array.from({ length: 25 }, (_, index) => ({
        timestamp: new Date(base + index * 3_600_000).toISOString(),
        q50: Math.round((1.71 + Math.cos(index / 8) * 0.04) * 1000) / 1000,
        q025: 1.65,
        q975: 1.77,
      }));
      await fulfillJson(route, {
        generated_at: now,
        origin: now,
        // Paket C (0.90.0): Fit-ID der laufenden Prognose — die
        // Modellstand-Karte wählt „Neu" darüber.
        model_id: "mid_neu",
        model_version: "harmonic_ar2-schema3",
        points,
        points_3d: points,
        points_7d: points,
      });
      return;
    }

    // --- Paket C (0.90.0): Modellstand-Historie --------------------------
    if (method === "GET" && path === "model_history") {
      await fulfillJson(route, {
        generated_at: now,
        models: [
          {
            model_id: "mid_neu",
            model_version: "harmonic_ar2-schema3",
            trained_at: "2026-11-27T08:00:00Z",
            origin: "2026-11-28T00:00:00Z",
            model_kind: "harmonic_ar2",
            contract_id: "decision-v1-sliding-60m",
            app_version: "0.90.0",
            legacy: false,
            metrics: null,
          },
          {
            model_id: "mid_alt",
            model_version: "harmonic_ar2-schema3",
            trained_at: "2026-11-20T08:00:00Z",
            origin: "2026-11-21T00:00:00Z",
            model_kind: "harmonic_ar2",
            contract_id: "decision-v1-sliding-60m",
            app_version: "0.89.0",
            legacy: false,
            metrics: null,
          },
        ],
        generations: [
          {
            generation: "gen-2",
            published_at: now,
            origin: "2026-11-28T00:00:00Z",
            forecast_version: 1,
            calibrated: false,
            decision_ready: false,
            row_count: 2,
          },
        ],
        error_code: null,
      });
      return;
    }
    if (method === "GET" && path === "model_history/compare") {
      await fulfillJson(route, {
        window: { from: "2026-11-28T00:00:00Z", to: "2026-11-28T23:00:00Z", n: 24 },
        models: [
          {
            model_id: url.searchParams.get("model_id_a") ?? "mid_alt",
            mae_ct: 1.44,
            rmse_ct: 1.79,
            n: 24,
          },
          {
            model_id: url.searchParams.get("model_id_b") ?? "mid_neu",
            mae_ct: 1.23,
            rmse_ct: 1.67,
            n: 24,
          },
        ],
        delta: { mae_ct: -0.21, rmse_ct: -0.12 },
        actual_source: "series",
        error_code: null,
      });
      return;
    }
    if (method === "GET" && path === "model_history/points") {
      const altOrigin = Date.parse("2026-11-21T00:00:00Z");
      const points = Array.from({ length: 25 }, (_, index) => ({
        timestamp: new Date(altOrigin + index * 3_600_000).toISOString(),
        q50: Math.round((1.73 + Math.cos(index / 8) * 0.04) * 1000) / 1000,
        q025: 1.67,
        q975: 1.79,
      }));
      await fulfillJson(route, {
        model_id: url.searchParams.get("model_id") ?? "mid_alt",
        generation: "gen-1",
        points,
        points_3d: points,
        points_7d: points,
        provenance: { origin: "2026-11-21T00:00:00Z", model_kind: "harmonic_ar2" },
        error_code: null,
      });
      return;
    }

    await fulfillJson(route, { ok: true });
  });

  return state;
}
