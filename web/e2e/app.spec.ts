import { expect, test, type Page } from "@playwright/test";
import { mockApi } from "./mockApi";

async function navigateTo(page: Page, label: string): Promise<void> {
  const width = page.viewportSize()?.width ?? 1440;
  if (width < 1200) {
    const mobile = page.getByRole("navigation", { name: "Mobile Navigation" });
    if (label === "Übersicht" || label === "Stationen") {
      await mobile.getByRole("button", { name: label, exact: true }).click();
      return;
    }
    await mobile.getByRole("button", { name: "Menü", exact: true }).click();
    await page.getByRole("dialog", { name: "Bereiche" })
      .getByRole("button", { name: label, exact: true }).click();
    return;
  }
  await page.getByRole("complementary", { name: "Hauptnavigation" })
    .getByRole("button", { name: label, exact: true }).click();
}

test("current routes retain aliases, browser history, and active navigation", async ({ page }) => {
  await mockApi(page);
  await page.goto("/?tab=ich");
  await expect(page.getByRole("heading", { name: "Einstellungen", exact: true })).toBeVisible();
  await expect.poll(() => new URL(page.url()).searchParams.get("tab")).toBe("einstellungen");

  await navigateTo(page, "Stationen");
  await expect(page.getByRole("heading", { level: 1, name: "Stationen", exact: true })).toBeVisible();
  await expect.poll(() => new URL(page.url()).searchParams.get("tab")).toBe("stationen");
  const stationNav = (page.viewportSize()?.width ?? 1440) < 1200
    ? page.getByRole("navigation", { name: "Mobile Navigation" }).getByRole("button", { name: "Stationen", exact: true })
    : page.getByRole("complementary", { name: "Hauptnavigation" }).getByRole("button", { name: "Stationen", exact: true });
  await expect(stationNav).toHaveAttribute("aria-current", "page");

  await page.goBack();
  await expect(page.getByRole("heading", { level: 1, name: "Einstellungen", exact: true })).toBeVisible();
  await expect.poll(() => new URL(page.url()).searchParams.get("tab")).toBe("einstellungen");
  const settingsNav = (page.viewportSize()?.width ?? 1440) < 1200
    ? page.getByRole("navigation", { name: "Mobile Navigation" }).getByRole("button", { name: "Menü", exact: true })
    : page.getByRole("complementary", { name: "Hauptnavigation" }).getByRole("button", { name: "Einstellungen", exact: true });
  await expect(settingsNav).toHaveAttribute("aria-current", "page");
});

test("explicit share-link filters override saved preferences and the active profile", async ({ page }) => {
  const api = await mockApi(page);
  await page.addInitScript(() => {
    localStorage.setItem("tankapp.v2.city", JSON.stringify("Stuttgart"));
    localStorage.setItem("tankapp.v2.fuel", JSON.stringify("diesel"));
  });
  await page.goto("/?city=Frankfurt&fuel=e10&tab=labor");

  await expect(page.getByRole("combobox", { name: "Stadt" })).toHaveValue("Frankfurt");
  await expect(
    page.getByRole("group", { name: "Kraftstoff" }).getByRole("button", { name: "E10", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => api.requests.some((request) =>
    request.includes("stats/summary?fuel=e10&city=Frankfurt"),
  )).toBe(true);
});

test("the overview keeps blocked prices neutral and hides modeled advice", async ({ page }) => {
  await mockApi(page, { blocked: true });
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "TankApp · Prüfstand-Waage" })).toBeVisible();
  const banner = page.locator('.scale-status-banner[data-scale-state="blocked"]');
  await expect(banner).toHaveClass(/scale-status-neutral/);
  await expect(banner).toContainText("Keine Empfehlung · nur Preisvergleich");
  await expect(banner).not.toContainText("Freigabe gesperrt");
  await expect(banner).not.toContainText("Betreiber");
  await expect(banner).toHaveCount(1);
  const details = banner.locator("details.scale-status-details");
  await expect(details).toHaveJSProperty("open", false);
  await banner.locator("summary.scale-status-summary").click();
  await expect(details).toHaveJSProperty("open", true);
  await expect(banner.locator(".scale-status-blockers li")).toHaveCount(1);
  await expect(banner.locator(".scale-status-blockers li").first()).toBeVisible();
  await expect(banner).toContainText("Statistik: Brier-Skill noch nicht sicher besser als Vergleich.");
  await expect(banner.getByRole("button", { name: /Details im Labor/ })).toBeVisible();
  await expect(page.locator(".balance-pan-observed .balance-price")).toHaveText("1,699 €/L");
  await expect(page.locator(".balance-model-price")).toHaveText("—");
  await expect(page.locator('[data-testid="balance-advantage"]')).toHaveCount(0);
  await expect(page.getByText("Nur Preisvergleich", { exact: true })).toBeVisible();
  await expect(page.locator(".verdict-band")).not.toContainText("keine Empfehlung");
  await expect(page.locator(".balance-meter-track")).toHaveAttribute("aria-label", "Waage neutral: keine freigegebene Modellrichtung");
  const lab = page.locator("#lab-pruefstand");
  await expect(lab).toBeVisible();
  await expect(lab).toContainText("Gate: sammelt · 13 / 100");
  await expect(lab).toContainText("Vorläufige Kalibrierung erst ab 30 Fällen; volle Gate-Prüfung ab 100.");
  await expect(lab).toContainText("Letzte Abrechnung");
  await expect(lab).toContainText("Letzter Replay");
  await expect(lab).toContainText("Erfolgreich");
  await expect(page.locator(".price-curve")).toHaveCount(0);
});

test("the reached sample stays open until skill and regime checks pass", async ({ page }) => {
  await mockApi(page, { blocked: true, gateReached: true });
  await page.goto("/");
  const banner = page.locator('.scale-status-banner[data-scale-state="blocked"]');
  await expect(banner).toHaveClass(/scale-status-neutral/);
  await expect(banner).toContainText("Keine Empfehlung · nur Preisvergleich");
  await expect(banner).not.toContainText("Freigabe gesperrt");
  await expect(banner).not.toContainText("Betreiber");
  await expect(banner).not.toContainText("A14");
  await banner.locator("summary.scale-status-summary").click();
  await expect(banner).toContainText("Statistik: Brier-Skill noch nicht sicher besser als Vergleich.");
  await expect(banner).toContainText("Marktregel: Prüfung offen.");
  await expect(banner.locator(".scale-status-blockers li")).toHaveCount(2);
  await expect(banner).not.toContainText("Fehlt: Freigabe-Checkliste im Labor.");
  await expect(banner.getByRole("button", { name: /Details im Labor/ })).toBeVisible();

  await page.goto("/?tab=labor");
  const progress = page.locator(".m3-stat-tile").filter({ hasText: "Stichprobe" });
  await expect(progress).toContainText("115 von 100");
  await expect(progress).toContainText("Prüfung offen");
  await expect(progress).toContainText("Stichprobe erreicht. Brier-Skill noch nicht nachgewiesen (Intervall enthält 0).");
  await expect(progress).not.toContainText("Bereit");
  const checklist = page.locator(".release-checklist");
  await expect(checklist.locator("tbody tr")).toHaveCount(8);
  await expect(checklist.getByRole("row", { name: /Steuerkante.*Ja/ })).toBeVisible();
  const skillRow = checklist.getByRole("row", { name: /Brier-Skill.*Nein/ });
  await expect(skillRow).toContainText("Δ 0,01 · Intervall -0,02 … 0,04");
  await expect(skillRow).toContainText("Unsicherheit reicht bis +0,04; erst komplett unter 0 ist frei.");
  // Der offene Punkt steht genau einmal — im Banner, ohne zweite Zeile in der Karte.
  await expect(page.locator(".lab-status-banner")).toContainText("Offen: Brier-Skill");
  await expect(page.locator(".release-open-summary")).toHaveCount(0);
  const regimeRow = checklist.getByRole("row", { name: /Regime.*Nein/ });
  await expect(regimeRow).toBeVisible();
  await expect(regimeRow).toContainText("Als Betreiber: Daten prüfen oder echte Regeländerung per A14 bestätigen.");
});

test("a released demo case shows release and an active action", async ({ page }) => {
  await mockApi(page, { gateReached: true });
  await page.goto("/?tab=labor");
  const progress = page.locator(".m3-stat-tile").filter({ hasText: "Stichprobe" });
  await expect(progress).toContainText("Freigegeben");
  const checklist = page.locator(".release-checklist");
  await expect(checklist.getByRole("row", { name: /Freigabe.*Ja/ })).toBeVisible();

  await page.goto("/");
  await expect(page.locator('.scale-status-banner[data-scale-state="approved"]'))
    .toContainText("Freigabe aktiv");
  await expect(page.locator(".verdict-band")).toContainText("Jetzt tanken");
});

test("activating a profile also updates the selected fuel for station requests", async ({ page }) => {
  const api = await mockApi(page);
  await page.goto("/?tab=einstellungen");
  await page.getByRole("tab", { name: "Profile", exact: true }).click();
  await page.getByRole("combobox", { name: "Aktives Profil" }).selectOption("diesel-car");

  await expect(
    page.getByRole("group", { name: "Kraftstoff" }).getByRole("button", { name: "Diesel", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect.poll(() => api.activeProfileId).toBe("diesel-car");
  await expect.poll(() => api.requests.some((request) => request.includes("stations?fuel=diesel"))).toBe(true);
  await expect(page.getByRole("status")).toContainText("Gespeichert.");

  await page.getByRole("combobox", { name: "Stadt" }).selectOption("Frankfurt");
  await expect.poll(() => page.evaluate(() => localStorage.getItem("tankapp.v2.city"))).toBe('"Frankfurt"');
  await expect.poll(() => page.evaluate(() => localStorage.getItem("tankapp.v2.fuel"))).toBe('"diesel"');
  await page.reload();
  await expect(page.getByRole("combobox", { name: "Stadt" })).toHaveValue("Frankfurt");
  await expect(
    page.getByRole("group", { name: "Kraftstoff" }).getByRole("button", { name: "Diesel", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("tab", { name: "Profile", exact: true }).click();
  await expect(page.getByRole("combobox", { name: "Aktives Profil" })).toHaveValue("diesel-car");
});

test("the lab renders the server reliability-bin contract", async ({ page }) => {
  await mockApi(page);
  await page.goto("/?tab=labor");
  await expect(page.getByRole("heading", { name: "Empirische Güte" })).toBeVisible();
  await expect(page.getByRole("img", { name: /Kalibrierungs-Diagramm/ })).toBeVisible();
  await expect(page.getByText("Keine Kalibrierungs-Bins verfügbar.")).toHaveCount(0);
});

// Paket C (0.90.0): Alt/Neu/IST im Labor — Analyse, keine Empfehlung (N1).
test("the lab model-history card compares Alt/Neu/IST without recommending", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(String(error)));
  await mockApi(page);
  await page.goto("/?tab=labor#lab-modelhistory");
  const card = page.locator("#lab-modelhistory");
  await expect(card).toBeVisible();
  await expect(card.getByLabel("Vergleichsmodell (alt)")).toBeVisible();
  await expect(card.getByLabel("Aktuelles Modell (neu)")).toBeVisible();
  await expect(card).toContainText("ΔMAE (Neu − Alt)");
  await expect(card).toContainText("-0,21 ct/L");
  await expect(card).toContainText("Gemeinsamer Zeitraum:");
  await expect(card).not.toContainText(/Empfehlung:|Jetzt tanken/);
  await expect(card.locator('[aria-live="polite"]')).toHaveAttribute("aria-atomic", "true");
  expect(errors).toEqual([]);
});

test("AP3/AP4 — the overview teaches the learning phase and deep-links into the lab", async ({ page }) => {
  await mockApi(page);
  await page.goto("/");
  // Unter 40 Beobachtungen: verständliche Lernphase statt isoliertem „kaum einschätzbar“.
  await expect(page.getByText("Basis-Prognose (Lernphase)")).toBeVisible();
  await expect(page.getByText("kaum einschätzbar", { exact: true })).toHaveCount(0);
  await expect(page.locator('[data-testid="decision-bias"]')).toContainText("ct/L");
  await expect(page.locator('[data-testid="decision-learning"]')).toContainText("13 von 100");

  await page.getByRole("button", { name: /Details & Modell-Status im Labor/ }).click();
  await expect(page).toHaveURL(/tab=labor#lab-calibration/);
  const calibration = page.locator("#lab-calibration");
  await expect(calibration.getByRole("heading", { name: "Kalibrierung (Reliability)" })).toBeVisible();
  // n=2: vier Quartil-Bins, jeder Balken mit Stichprobe, plus Vorläufig-Hinweis.
  await expect(calibration).toContainText("n = 2");
  await expect(calibration).toContainText("Vorläufige Kurve (n=2)");

  const status = page.locator("#lab-status");
  await expect(
    status.getByRole("heading", { name: "Freigabe-Stufe, Stichprobe & Aktionen" }),
  ).toBeVisible();
  await expect(status).toContainText("13 / 100 Empfehlungen gezählt");
  await expect(status).toContainText("77,8 %");
  await expect(status).toContainText("no_advice");
  await expect(page.locator("#lab-heatmap")).toBeVisible();
});

test("overview shows observed and modeled prices without a timeline axis", async ({ page }) => {
  await mockApi(page);
  await page.goto("/");

  await expect(page.locator('.scale-status-banner[data-scale-state="approved"]'))
    .toContainText("Freigabe aktiv");
  await expect(page.locator(".balance-pan-observed .balance-pan-kicker"))
    .toHaveText("Jetzt · Beobachtet");
  await expect(page.locator(".balance-pan-modelled .balance-pan-kicker"))
    .toHaveText("Später · Modelliert");
  await expect(page.locator(".balance-meter-track"))
    .toHaveAttribute("aria-label", /Modellierte Waage/);
  await expect(page.locator("#lab-pruefstand")).toBeVisible();
  await expect(page.locator(".price-curve, .day-curve-card, .chart-legend")).toHaveCount(0);
});

test("mobile navigation is labelled, keyboard-dismissible, and has no page overflow", async ({ page }) => {
  test.skip((page.viewportSize()?.width ?? 1440) >= 1200, "Responsive navigation is only shown below 1200 px.");
  await mockApi(page);
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Mobile Navigation" });
  await expect(nav).toBeVisible();
  await expect(nav.getByRole("button")).toHaveText(["Übersicht", "Stationen", "Menü"]);

  const menu = nav.getByRole("button", { name: "Menü", exact: true });
  await menu.click();
  const sheet = page.getByRole("dialog", { name: "Bereiche" });
  await expect(sheet).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(sheet).toHaveCount(0);
  await expect(menu).toBeFocused();
  const overflow = await page.evaluate(() => ({
    viewport: window.innerWidth,
    document: document.documentElement.scrollWidth,
    offenders: Array.from(document.body.querySelectorAll("*"))
      .map((element) => ({
        tag: element.tagName.toLowerCase(),
        className: typeof element.className === "string" ? element.className : "",
        text: (element.textContent ?? "").trim().replace(/\\s+/g, " ").slice(0, 60),
        left: Math.round(element.getBoundingClientRect().left),
        right: Math.round(element.getBoundingClientRect().right),
        overflowX: getComputedStyle(element).overflowX,
      }))
      .filter((element) => element.right > window.innerWidth + 1 && element.left >= 0)
      .slice(0, 12),
  }));
  expect(overflow.document, JSON.stringify(overflow)).toBeLessThanOrEqual(overflow.viewport);
});

test("every current page fits the narrow mobile viewport", async ({ page }) => {
  test.skip((page.viewportSize()?.width ?? 1440) >= 1200, "Responsive layouts are only shown below 1200 px.");
  await mockApi(page);
  const views = [
    { tab: "overview", title: "TankApp · Prüfstand-Waage", ready: ".balance-scale-card" },
    { tab: "stationen", title: "Stationen", ready: ".station-list-card" },
    { tab: "labor", title: "Labor", ready: ".feature-stack" },
    { tab: "system", title: "System", ready: ".feature-stack" },
    { tab: "einstellungen", title: "Einstellungen", ready: ".segmented" },
    { tab: "glossar", title: "Glossar", ready: ".table-scroll" },
  ];

  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: width === 320 ? 720 : 844 });
    for (const view of views) {
      await page.goto(`/?tab=${view.tab}`);
      await expect(page.getByRole("heading", { level: 1 })).toHaveText(view.title);
      await expect(page.locator(view.ready).first()).toBeVisible();
      const overflow = await page.evaluate(() => ({
        viewport: window.innerWidth,
        document: document.documentElement.scrollWidth,
        layout: [".page-content", ".feature-stack", ".feature-grid", ".feature-grid > .panel", ".metric-grid"]
          .map((selector) => {
            const element = document.querySelector(selector);
            if (!element) return { selector, missing: true };
            const style = getComputedStyle(element);
            const box = element.getBoundingClientRect();
            return { selector, left: Math.round(box.left), right: Math.round(box.right), width: Math.round(box.width), minWidth: style.minWidth, gridColumns: style.gridTemplateColumns };
          }),
        offenders: Array.from(document.body.querySelectorAll("*"))
          .map((element) => ({
            tag: element.tagName.toLowerCase(),
            className: typeof element.className === "string" ? element.className : "",
            text: (element.textContent ?? "").trim().replace(/\\s+/g, " ").slice(0, 60),
            left: Math.round(element.getBoundingClientRect().left),
            right: Math.round(element.getBoundingClientRect().right),
            overflowX: getComputedStyle(element).overflowX,
          }))
          .filter((element) => element.right > window.innerWidth + 1 && element.left >= 0)
          .slice(0, 8),
      }));
      expect(overflow.document, `${view.tab} overflows at ${width}px: ${JSON.stringify(overflow)}`)
        .toBeLessThanOrEqual(overflow.viewport);
    }
  }
});

test("refresh revalidates the cached overview with its ETag", async ({ page }) => {
  await mockApi(page);
  const responses: number[] = [];
  page.on("response", (response) => {
    if (response.url().includes("/api/v1/overview")) responses.push(response.status());
  });
  await page.goto("/");
  await expect(page.locator('.scale-status-banner[data-scale-state="approved"]'))
    .toContainText("Freigabe aktiv");
  await expect.poll(() => responses).toContain(200);
  await page.getByRole("button", { name: "Daten aktualisieren" }).click();
  await expect.poll(() => responses).toContain(304);
  await expect(page.locator('.scale-status-banner[data-scale-state="approved"]'))
    .toContainText("Freigabe aktiv");
});
