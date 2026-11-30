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
