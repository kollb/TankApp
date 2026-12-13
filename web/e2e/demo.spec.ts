import { expect, test, type Response } from "@playwright/test";

// Current-shell integration tests against the real demo stack. There is no
// page.route here: browser requests go to ops/quality/demo_server.py and its
// generated data, so these specs cover the server-to-GUI contract.

test("overview renders the observed/modelled scale and integrated lab without a timeline", async ({ page }) => {
  const overviewResponse = page.waitForResponse((response) =>
    response.url().includes("/api/v1/overview") && response.status() === 200,
  );
  await page.goto("/");
  const response = await overviewResponse;
  const payload = await response.json();
  await expect(page.getByRole("heading", { level: 1, name: "TankApp · Prüfstand-Waage" })).toBeVisible();
  await expect(page.locator(".balance-scale-card")).toBeVisible();
  await expect(page.locator(".scale-status-banner")).toBeVisible();
  await expect(page.locator("#lab-pruefstand")).toBeVisible();
  expect(response.status()).toBe(200);
  expect(payload.error_code).toBeNull();
  expect(payload.decide?.blocking_reasons ?? []).not.toContain("paths_invalid");
  await expect(page.locator(".price-curve, .day-curve-card, .chart-legend")).toHaveCount(0);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("lab endpoints respond with HTTP 200 against the demo server", async ({ page }) => {
  const badStatuses: Array<{ url: string; status: number }> = [];
  page.on("response", (response) => {
    if (response.url().includes("/api/v1/") && response.status() >= 400) {
      badStatuses.push({ url: response.url(), status: response.status() });
    }
  });
  await page.goto("/?tab=labor");
  await expect(page.locator("h1.page-heading")).toHaveText("Labor");
  await expect(page.getByRole("heading", { name: "Empirische Güte" })).toBeVisible();
  await expect.poll(() => badStatuses).toEqual([]);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("stations shows names from the real demo API", async ({ page }) => {
  const stationsResponse = page.waitForResponse((response) =>
    response.url().includes("/api/v1/stations") && response.status() === 200,
  );
  await page.goto("/?tab=stationen");
  await expect(page.locator("h1.page-heading")).toHaveText("Stationen");
  const response = await stationsResponse;
  const payload = await response.json();
  const name = payload.stations?.find((station: { name?: unknown }) => typeof station.name === "string")?.name;
  expect(name, "Demo-API liefert keine Stationen.").toBeTruthy();
  await expect(page.locator(".station-row").first()).toBeVisible();
  await expect(page.getByText(name, { exact: false }).first()).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("refresh revalidates the real overview ETag with a 304", async ({ page }) => {
  // Die Abnahme hat eine harte Frist: Nach dem ersten gerenderten Stand muss
  // der bedingte 304 innerhalb von 20 Sekunden kommen. Ohne Frist hing die
  // Suite an einem Server, der die Revalidierung nur zufällig beantwortete.
  test.setTimeout(20_000);
  const responses: Response[] = [];
  page.on("response", (response) => {
    if (response.url().includes("/api/v1/overview")) responses.push(response);
  });
  await page.goto("/");
  await expect(page.locator(".overview-page")).toBeVisible();
  await expect.poll(() => responses.some((response) => response.status() === 200)).toBe(true);
  await expect(page.locator("#lab-pruefstand")).toBeVisible();

  // The live version changes on minute boundaries, profile changes and store
  // writes. A 200 after refresh can therefore be correct; retry with the new
  // cached response, but still require a genuine conditional 304 — inside the
  // 20-second acceptance window declared above.
  const deadline = Date.now() + 20_000;
  let revalidated: Response | undefined;
  for (let attempt = 0; attempt < 4 && !revalidated; attempt++) {
    expect(Date.now(), "304-Frist von 20 s überschritten").toBeLessThan(deadline);
    const start = responses.length;
    const responsePromise = page.waitForResponse((response) =>
      response.url().includes("/api/v1/overview") && [200, 304].includes(response.status()),
    );
    await page.getByRole("button", { name: "Daten aktualisieren" }).click();
    const response = await responsePromise;
    await response.finished();
    if (response.status() === 304) {
      revalidated = response;
      break;
    }
    // Wait for the successful response to reach the UI and its client cache.
    await expect(page.locator("#lab-pruefstand")).toBeVisible();
    expect(responses.length).toBeGreaterThan(start);
  }
  expect(revalidated, "Kein bedingter 304 nach Stabilisierung des Datenstands.").toBeTruthy();
  const sent = revalidated!.request().headers()["if-none-match"];
  expect(sent).toBeTruthy();
  const earlier = responses.slice(0, responses.indexOf(revalidated!));
  expect(earlier.some((response) =>
    response.status() === 200 && response.url() === revalidated!.url() && response.headers()["etag"] === sent,
  ), "304 muss das ETag einer vorherigen 200-Antwort derselben URL bestätigen.").toBe(true);
  await expect(page.locator("#lab-pruefstand")).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});
