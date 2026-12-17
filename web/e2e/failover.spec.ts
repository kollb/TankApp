import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";

// Real NAS and Pi handlers. The Python controller only cuts/restores their
// transport. No page.route, API response stubs, browser online event or remount.
let controller: ChildProcessWithoutNullStreams;
let pi: string;
let output: string[];

test.beforeEach(async () => {
  output = [];
  controller = spawn("python3", [
    "../tests/fixtures/failover_stack.py",
    process.env.TANKAPP_DEMO_URL || "http://127.0.0.1:1357",
  ]);
  createInterface({ input: controller.stdout }).on("line", (line) => output.push(line));
  controller.stderr.on("data", (chunk) => output.push(String(chunk)));
  await expect.poll(() => output.find((line) => line.startsWith("READY ")), {
    timeout: 30_000, message: "Pi-Testserver startet mit echten NAS-Daten",
  }).toBeTruthy();
  pi = output.find((line) => line.startsWith("READY "))!.slice(6);
});

test.afterEach(async () => {
  if (controller) {
    controller.stdin.end();
    controller.kill("SIGTERM");
  }
});

async function link(mode: "online" | "offline") {
  const before = output.length;
  controller.stdin.write(mode + "\n");
  await expect.poll(() => output.slice(before).includes("ACK " + mode)).toBe(true);
}

async function recover(page: Page) {
  await link("online");
  await expect.poll(async () => (await (await page.request.get(pi + "/api/v1/nas-check")).json()).online).toBe(true);
}

test("Pi-Tab bleibt beim Vertrag; Rückwechsel erhält Kraftstoff und Ort", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await link("offline");
  await page.goto(pi + "/?fallback=1");
  await expect(page.locator("#answer-title")).toContainText("Preisvergleich");
  await page.locator("#city").selectOption("Demostadt");
  await page.locator('#fuel-tabs button[data-fuel="e5"]').click();
  await recover(page);
  await page.locator("#refresh-btn").click();
  await expect(page.locator("#nas-text")).toContainText("NAS bereit");
  await expect(page.locator("#answer-title")).toContainText("Preisvergleich");
  expect(page.url()).toContain("fallback=1");
  const response = await page.request.get(pi + "/api/v1/decide", { headers: { "X-TankApp-UI": "pi-v1" } });
  expect((await response.json()).f1.recommendation).toBe("no_advice");
  await page.locator("#nas-pill").click();
  // Der Rückwechsel ist die Hauptüberschrift der neuen Waage.
  await expect(
    page.getByRole("heading", { level: 1, name: "TankApp · Prüfstand-Waage" }),
  ).toBeVisible();
  await expect(page.locator("#answer-title")).toHaveCount(0);
  // Die Vollversion liest ihren Stand aus `tankapp.v2.*` (AppContext) —
  // genau dort muss der Pi-Rückwechsel hinterlassen, was der Nutzer gewählt
  // hat. Liters gibt es bewusst nicht: Mengen kommen in der Vollversion aus
  // dem Profil.
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("tankapp.v2.city")!))).toBe("Demostadt");
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem("tankapp.v2.fuel")!))).toBe("e5");
  expect(errors).toEqual([]);
});

test("React-Leseausgabe lädt lokale Assets, bleibt lesend und zeigt echte Pufferwerte", async ({ page }) => {
  const writes: string[] = [];
  page.on("request", r => { if (!["GET", "HEAD"].includes(r.method())) writes.push(r.url()); });
  await link("offline");
  await page.goto(pi + "/?fallback=1");
  await expect(page.getByText("Lesemodus · RP2", { exact: true })).toBeVisible();
  // R3/R5 (0.90.0): Der strenge Satz bleibt Überschrift, der Preisbereich
  // wird angesagt (explizite Live-Region), und es steht keine Empfehlung.
  await expect(page.locator("#answer-title")).toHaveText(
    "Nur Preisvergleich — keine Empfehlung",
  );
  expect(await page.locator("body").innerText()).not.toMatch(
    /Jetzt tanken|Empfehlung:|Entscheidung:/,
  );
  await expect(page.locator('[aria-live="polite"]').first()).toBeVisible();
  // A2 (0.91.x): Die Übersicht trägt ihren 24-h-Ist-Graphen aus dem
  // lokalen Puffer — ehrlich beschriftet, ohne Bewertung.
  await expect(
    page.getByRole("heading", { name: "Letzte 24 Stunden (lokaler Puffer)" }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: /Gemeldete Preise der letzten 24 Stunden/ }),
  ).toBeVisible();
  const navigation = page.getByRole("navigation", { name: "Lesemodus" });
  await expect(navigation.getByRole("button")).toHaveText([
    "Übersicht",
    "Stationen",
    "Mehr",
  ]);
  await expect(
    navigation.getByRole("button", { name: "Übersicht", exact: true }),
  ).toHaveAttribute("aria-current", "page");
  expect(await page.locator('script[type="module"]').getAttribute("src")).toMatch(/^\/pi-assets\//);
  await navigation.getByRole("button", { name: "Stationen", exact: true }).click();
  await expect(page.getByText(/gemeldete Preise, kein Umwegurteil/)).toBeVisible();
  // The list is fed by the real Pi handler, not a client-side fixture.
  const rows = page.locator("li button");
  await expect(rows.first()).toBeVisible();
  await rows.first().click();
  const detail = page.getByRole("dialog");
  await expect(detail).toBeVisible();
  await expect(detail.getByText(/Verlauf wird geladen/)).toHaveCount(0);
  // Rollende letzte 24 Stunden: 25 Ortszeit-Stunden (inkl. 00–06 Uhr);
  // Tief/Hoch/Letzte Meldung als eigene Faktenkarten.
  await expect(detail.locator(".grid .rounded-lg.bg-slate-800")).toHaveCount(25);
  await expect(detail.getByText("Tief (24 h)")).toBeVisible();
  await expect(detail.getByText("Hoch (24 h)")).toBeVisible();
  await expect(detail.getByText("Letzte Meldung")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(detail).toBeHidden();
  await recover(page);
  // The NAS must never take over the Pi asset namespace after recovery.
  const asset = await page.locator('script[type="module"]').getAttribute("src");
  const response = await page.request.get(pi + asset);
  expect(response.ok()).toBe(true);
  expect(response.headers()["content-type"]).toContain("javascript");
  expect(writes).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});
