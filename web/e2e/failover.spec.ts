import { test, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";
import { clickArea, openReceipts } from "./nav";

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

async function entries(page: Page) {
  return page.evaluate(() => new Promise<any[]>((resolve, reject) => {
    const request = indexedDB.open("tankapp-outbox-v2", 1);
    request.onerror = () => reject(request.error);
    request.onsuccess = () => {
      const db = request.result;
      const transaction = db.transaction("entries", "readonly");
      const read = transaction.objectStore("entries").getAll();
      read.onsuccess = () => resolve(read.result);
      transaction.oncomplete = () => db.close();
    };
  }));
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
  // Der Beleg „wir sind wieder in der Vollversion“ ist die
  // Bereichs-Überschrift „Übersicht“ — `#jetzt-headline` gibt es nur, wenn eine Antwort
  // steht; der Rückwechsel kann noch im Laden sein (Stand 0.73.0).
  await expect(
    page.getByRole("heading", { name: "Übersicht", exact: true }),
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

test("the offline fill queue flushes once after NAS recovery", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "Refresh-Knopf ist im Desktop-Header; Pi-Rückwechsel läuft in allen Breiten.");
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  // Freeze background polling so the explicit system-page sync is the only
  // request that can flush this queued fill.
  await page.clock.install();
  await page.clock.pauseAt(new Date());
  await page.goto(pi);
  await expect(page.locator(".decision-card")).toBeVisible();
  const timeOrigin = await page.evaluate(() => performance.timeOrigin);
  await clickArea(page, "Einstellungen");
  await openReceipts(page);
  const form = page.locator(".feature-grid").filter({
    has: page.getByRole("heading", { name: "Beleg erfassen", exact: true }),
  });
  const fields = form.getByRole("spinbutton");
  await link("offline");
  await page.getByRole("button", { name: "Daten aktualisieren" }).click();
  await expect(page.getByRole("status")).toContainText(/API-Anfrage fehlgeschlagen \(503\)/);
  await form.getByRole("combobox", { name: "Station" }).selectOption({ label: "Demo-Tank Nord" });
  await fields.nth(0).fill("37.5");
  await fields.nth(1).fill("1.777");
  await form.getByRole("button", { name: "Beleg speichern", exact: true }).click();
  await expect(page.getByText("Beleg offline vorgemerkt — wird bei Verbindung nachgereicht.", { exact: true })).toBeVisible();
  await expect.poll(() => entries(page)).toHaveLength(1);
  const queued = (await entries(page))[0];
  const fill = queued.payload;
  const fillId = fill.id ?? queued.id;
  expect(fill).toMatchObject({ station_id: expect.any(String), liters: 37.5, price_paid: 1.777 });
  // A second tab must not change the NAS tab's contract (no shared mode cookie).
  const other = await page.context().newPage();
  await other.goto(pi + "/?fallback=1");
  await expect(other.locator("#answer-title")).toContainText("Preisvergleich");
  expect((await entries(page))[0].id).toBe(queued.id);

  await recover(page);
  await clickArea(page, "System");
  const sent = page.waitForResponse((response) => response.url().endsWith("/api/v1/fills") && response.request().method() === "POST" && response.ok());
  await page.getByRole("button", { name: "Synchronisieren", exact: true }).click();
  await sent;
  await expect.poll(() => entries(page)).toHaveLength(0);
  await expect(page.getByText("1 synchronisiert, 0 offen", { exact: true })).toBeVisible();
  expect(await page.evaluate(() => performance.timeOrigin)).toBe(timeOrigin);
  const fills = await (await page.request.get(pi + "/api/v1/fills")).json();
  expect(fills.fills.filter((row: any) => row.id === fillId)).toHaveLength(1);
  expect(errors).toEqual([]);
  await other.close();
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
  // 06–24 Uhr: 19 Zellen; Tief/Hoch/Letzte Meldung als eigene Faktenkarten.
  await expect(detail.locator(".grid .rounded-lg.bg-slate-800")).toHaveCount(19);
  await expect(detail.getByText("Tages-Tief")).toBeVisible();
  await expect(detail.getByText("Tages-Hoch")).toBeVisible();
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
