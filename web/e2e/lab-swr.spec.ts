import { expect, test } from "@playwright/test";

// Demo backend for normal responses; inject actual HTTP 503 responses at the
// browser network boundary to exercise fetch, ApiError, polling and recovery.
test("lab preserves data through HTTP 503 and recovers automatically within the CLS budget", async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem("tankapp.v2.pollingInterval", JSON.stringify(5000));
    (window as unknown as { labCls: number }).labCls = 0;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        const shift = entry as PerformanceEntry & { value: number; hadRecentInput: boolean };
        if (!shift.hadRecentInput) (window as unknown as { labCls: number }).labCls += shift.value;
      }
    }).observe({ type: "layout-shift", buffered: true });
  });
  let fail = false;
  let failures = 0;
  let successes = 0;
  await page.route("**/api/v1/stats/summary**", async (route) => {
    if (fail) {
      failures++;
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "Service Unavailable", error_code: "busy" }) });
    } else {
      const response = await route.fetch();
      successes++;
      await route.fulfill({ response });
    }
  });
  await page.goto("/?tab=labor");
  await expect.poll(() => successes).toBeGreaterThan(0);
  await expect(page.locator(".lab-kpi-row")).toBeVisible();
  await expect(page.locator("#lab-status")).toBeVisible();
  await page.waitForTimeout(1000);
  const text = await page.locator(".lab-kpi-row").innerText();
  const before = await page.evaluate(() => (window as unknown as { labCls: number }).labCls);
  fail = true;
  await expect.poll(() => failures, { timeout: 15000 }).toBeGreaterThan(0);
  await expect(page.getByRole("status").filter({ hasText: "Status-Aktualisierung verzögert" })).toBeVisible();
  expect(await page.locator(".lab-kpi-row").innerText()).toBe(text);
  await expect(page.getByRole("alert")).toHaveCount(0);
  fail = false;
  await expect.poll(() => successes, { timeout: 15000 }).toBeGreaterThan(1);
  await expect(page.getByRole("status").filter({ hasText: "Status-Aktualisierung verzögert" })).toHaveCount(0);
  await page.waitForTimeout(500);
  const after = await page.evaluate(() => (window as unknown as { labCls: number }).labCls);
  expect(after - before).toBeLessThanOrEqual(0.1);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

// Paket C (0.90.0): Modellstand-Historie im Labor. Der Demo-Stack hat
// keine History-DB (`history_not_available`), deshalb kommen Prognose und
// die drei `model_history`-Routen als Fixture — geprüft wird die Karte
// selbst: sichtbar, ΔMAE-Text, keine Konsolenfehler.
test("lab model-history card shows the Alt/Neu delta without console errors", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(String(error)));

  const json = (payload: unknown) => async (route: import("@playwright/test").Route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  };

  const origin = "2026-11-28T00:00:00Z";
  const curve = (startIso: string, base: number) => {
    const start = Date.parse(startIso);
    return Array.from({ length: 25 }, (_, index) => ({
      timestamp: new Date(start + index * 3_600_000).toISOString(),
      q50: Math.round((base + Math.cos(index / 8) * 0.04) * 1000) / 1000,
      q025: Math.round((base - 0.06) * 1000) / 1000,
      q975: Math.round((base + 0.06) * 1000) / 1000,
    }));
  };

  // Reihenfolge: Playwright prüft die zuletzt registrierte Route zuerst —
  // die generische `model_history`-Route darf die spezifischen nicht schatten.
  await page.route(
    "**/api/v1/model_history**",
    json({
      generated_at: origin,
      models: [
        {
          model_id: "mid_neu",
          model_version: "harmonic_ar2-schema3",
          trained_at: "2026-11-27T08:00:00Z",
          origin,
          legacy: false,
        },
        {
          model_id: "mid_alt",
          model_version: "harmonic_ar2-schema3",
          trained_at: "2026-11-20T08:00:00Z",
          origin: "2026-11-21T00:00:00Z",
          legacy: false,
        },
      ],
      generations: [],
      error_code: null,
    }),
  );
  await page.route(
    "**/api/v1/model_history/points**",
    json({
      model_id: "mid_alt",
      generation: "gen-1",
      points: curve("2026-11-21T00:00:00Z", 1.73),
      points_3d: curve("2026-11-21T00:00:00Z", 1.73),
      points_7d: curve("2026-11-21T00:00:00Z", 1.73),
      provenance: { origin: "2026-11-21T00:00:00Z" },
      error_code: null,
    }),
  );
  await page.route(
    "**/api/v1/model_history/compare**",
    json({
      window: { from: origin, to: "2026-11-28T23:00:00Z", n: 24 },
      models: [
        { model_id: "mid_alt", mae_ct: 1.44, rmse_ct: 1.79, n: 24 },
        { model_id: "mid_neu", mae_ct: 1.23, rmse_ct: 1.67, n: 24 },
      ],
      delta: { mae_ct: -0.21, rmse_ct: -0.12 },
      actual_source: "series",
      error_code: null,
    }),
  );
  await page.route(
    "**/api/v1/forecast**",
    json({
      generated_at: origin,
      origin,
      station_name: "Demo-Tank Nord",
      model_id: "mid_neu",
      model_version: "harmonic_ar2-schema3",
      points: curve(origin, 1.71),
      points_3d: curve(origin, 1.71),
      points_7d: curve(origin, 1.71),
    }),
  );

  await page.goto("/?tab=labor#lab-modelhistory");
  const card = page.locator("#lab-modelhistory");
  await expect(card).toBeVisible();
  await expect(card.getByLabel("Vergleichsmodell (alt)")).toBeVisible();
  await expect(card.getByLabel("Aktuelles Modell (neu)")).toBeVisible();
  await expect(card).toContainText("ΔMAE (Neu − Alt)");
  await expect(card).toContainText("-0,21 ct/L");
  await expect(card).toContainText("Gemeinsamer Zeitraum:");
  await expect(card).not.toContainText(/Empfehlung:|Jetzt tanken/);
  expect(errors).toEqual([]);
});
