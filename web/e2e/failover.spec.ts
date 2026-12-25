import { test, expect, type Locator, type Page } from "@playwright/test";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { createInterface } from "node:readline";
import { compressNight } from "../src/components/charts/nightCompression";

// Real NAS and Pi handlers. The Python controller only cuts/restores their
// transport. No page.route, API response stubs, browser online event or remount.
let controller: ChildProcessWithoutNullStreams;
let pi: string;
let output: string[];

test.beforeEach(async ({}, testInfo) => {
  output = [];
  controller = spawn("python3", [
    "../tests/fixtures/failover_stack.py",
    process.env.TANKAPP_DEMO_URL || "http://127.0.0.1:1357",
    ...(testInfo.title.includes("Einzelmeldung") ? ["single"] : []),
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

type HistoryWindow = {
  from: number;
  to: number;
  hours: { value: number | null }[];
};

async function readHistory(page: Page): Promise<HistoryWindow> {
  const stationsResponse = await page.request.get(pi + "/api/v1/stations?fuel=e10");
  expect(stationsResponse.ok()).toBe(true);
  const stations = await stationsResponse.json() as { stations: { station_id: string }[] };
  const response = await page.request.get(
    pi + `/api/v1/series?station=${encodeURIComponent(stations.stations[0]!.station_id)}&fuel=e10`,
  );
  expect(response.ok()).toBe(true);
  const history = await response.json() as {
    window: { from: string; to: string };
    hours: { value: number | null }[];
  };
  return {
    from: Date.parse(history.window.from),
    to: Date.parse(history.window.to),
    hours: history.hours,
  };
}

function hourCenterX(
  plot: { x: number; width: number },
  history: HistoryWindow,
  index: number,
): number {
  const hour = 3_600_000;
  const cellStart = history.from + index * hour;
  const cellEnd = Math.min(cellStart + hour, history.to);
  const center = (cellStart + cellEnd) / 2;
  // Die RP2-Achse komprimiert 00–06 Uhr Berlin wie die NAS-GUI auf 30 min;
  // die Pixelposition der Zelle liegt auf dieser Anzeigeskala (xaxis.min/max
  // sind die komprimierten Fenstergrenzen).
  const from = compressNight(history.from);
  const to = compressNight(history.to);
  return plot.x + plot.width * ((compressNight(center) - from) / (to - from));
}

async function settleChartWidth(page: Page, chart: Locator) {
  const frameWidth = await chart.evaluate((node) => node.clientWidth);
  await expect.poll(() => chart.locator(".apexcharts-svg").evaluate(
    (node) => node.getBoundingClientRect().width,
  )).toBe(frameWidth);
  // Apex kann nach dem Resize noch ein Options-Update mit eigenem Redraw
  // ausführen. Zwei Frames lassen diesen Redraw vor der Messung abschließen.
  await page.evaluate(() => new Promise<void>((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  }));
}

/**
 * Plot-Box in denselben Koordinaten wie die App: `ReadEdition.locateHour`
 * rechnet mit der in-Seite `getBoundingClientRect()` von `.apexcharts-grid`
 * (strich-inklusiv). Playwrights `boundingBox()` liefert dagegen das
 * CSS-Box-Modell (ohne den 0,5-px-Strich je Kante) — 1 px Unterschied. Für
 * einen Tageszellen-Mittelpunkt unkritisch, aber die komprimierte Nacht
 * packt sechs Zellen auf ~0,5 px: dort verschiebt ein Messunterschied den
 * Zeiger in die Nachbarzelle und der Lücken-Test schlägt fehl.
 */
async function gridRect(chart: Locator): Promise<{
  x: number; y: number; width: number; height: number;
} | null> {
  return chart.locator(".apexcharts-grid").evaluate((node) => {
    const rect = node.getBoundingClientRect();
    return { x: rect.left, y: rect.top, width: rect.width, height: rect.height };
  }).catch(() => null);
}

async function readXLabels(chart: Locator) {
  return chart.locator(".apexcharts-xaxis-texts-g text").evaluateAll((nodes) =>
    nodes.map((node) => {
      const rect = node.getBoundingClientRect();
      const parent = node.parentElement as SVGGraphicsElement | null;
      const matrix = parent?.getScreenCTM();
      const anchorX = matrix
        ? new DOMPoint(Number(node.getAttribute("x") ?? 0), 0).matrixTransform(matrix).x
        : rect.left + rect.width / 2;
      return {
        text: node.textContent?.trim() ?? "",
        left: rect.left,
        right: rect.right,
        bottom: rect.bottom,
        width: rect.width,
        anchorX,
      };
    }).filter((label) => label.text && label.width > 0),
  );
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

test("React-Leseausgabe zeigt bei einer Einzelmeldung genau einen Marker ohne Null- oder Endpunktmarker", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await link("offline");
  await page.goto(pi + "/?fallback=1");
  const chart = page.getByRole("img", {
    name: "Gemeldete Preise der letzten 24 Stunden; Stunden ohne Meldung bleiben Lücke",
    exact: true,
  });
  await expect(chart.locator(".apexcharts-svg")).toBeVisible();
  const visibleSizes = () => chart.locator(".apexcharts-marker").evaluateAll((nodes) =>
    nodes.flatMap((node) => {
      const rect = node.getBoundingClientRect();
      const style = getComputedStyle(node);
      const size = Number(node.getAttribute("default-marker-size"));
      return rect.width > 0 && rect.height > 0 && size > 0 &&
        style.display !== "none" && style.visibility !== "hidden"
        ? [size]
        : [];
    }),
  );
  await expect.poll(visibleSizes).toEqual([3]);
  const history = await readHistory(page);
  expect(history.hours).toHaveLength(25);
  expect(history.hours.filter((hour) => hour.value !== null)).toHaveLength(1);
  await chart.scrollIntoViewIfNeeded();
  // Erst den Apex-Redraw abwarten, dann messen: Der Resize-Observer setzt
  // Tick-Dichte/Schrift nach, und ein Options-Update zeichnet den Plot neu.
  // Eine davor gemessene Box würde den Zeiger außerhalb des Plots platzieren
  // (position > 1 → kein Zelltreffer → das Pointer-Overlay bliebe weg und
  // die Apex-Box stünde ungedeckt da).
  await settleChartWidth(page, chart);
  const plot = await gridRect(chart);
  expect(plot).not.toBeNull();
  const pointerY = plot!.y + plot!.height / 2;
  const tooltip = page.getByRole("tooltip");

  await page.mouse.move(hourCenterX(plot!, history, 24), pointerY);
  await expect(tooltip).toBeVisible();
  await expect(page.locator(".apexcharts-tooltip")).toBeHidden();
  await expect.poll(visibleSizes).toEqual([3]);
  await page.mouse.move(plot!.x + plot!.width - 1, pointerY);
  await expect.poll(visibleSizes).toEqual([3]);
  await page.mouse.move(hourCenterX(plot!, history, 0), pointerY);
  await expect(tooltip).toContainText("Keine Meldung");
  await expect.poll(visibleSizes).toEqual([3]);
  await page.mouse.move(0, 0);
  await expect(page.getByRole("tooltip")).toHaveCount(0);
  const apexTooltip = page.locator(".apexcharts-tooltip");
  await expect(apexTooltip).not.toHaveClass(/apexcharts-active/);
  await expect(apexTooltip).toHaveCSS("opacity", "0");
  expect(errors).toEqual([]);
});

test("Chart-Geometrie bleibt von 300 bis 1000 px ohne Kollision nutzbar", async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== "desktop", "Die Breitenmatrix läuft genau einmal.");
  await link("offline");
  await page.goto(pi + "/?fallback=1");
  const chart = page.getByRole("img", {
    name: "Gemeldete Preise der letzten 24 Stunden; Stunden ohne Meldung bleiben Lücke",
    exact: true,
  });
  await expect(chart.locator(".apexcharts-svg")).toBeVisible();

  for (const width of [300, 320, 340, 360, 375, 390, 430, 480, 550, 560, 650, 700, 750, 800, 1000]) {
    await page.setViewportSize({ width, height: 900 });
    await settleChartWidth(page, chart);
    const frameWidth = await chart.evaluate((node) => node.clientWidth);
    const expectedFont = frameWidth < 240 ? 8 : frameWidth < 480 ? 10 : 12;
    await expect.poll(() => chart.locator(".apexcharts-xaxis-texts-g text").first().evaluate(
      (node) => getComputedStyle(node).fontSize,
    )).toBe(`${expectedFont}px`);
    await expect.poll(() => chart.locator(".apexcharts-xaxis-title").textContent()).toBe(
      frameWidth < 240 ? "" : "Ortszeit · 24-h-Fenster",
    );

    const box = await chart.boundingBox();
    expect(box).not.toBeNull();
    expect(box!.height).toBe(205);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    const labels = await readXLabels(chart);
    const expectedLabelCount = frameWidth >= 340 && frameWidth < 480 ? 13 : 9;
    expect(labels).toHaveLength(expectedLabelCount);
    for (let index = 1; index < labels.length; index += 1) {
      expect(labels[index]!.left).toBeGreaterThanOrEqual(labels[index - 1]!.right - 1);
    }
    // Mit komprimierter Nacht sind die Zellensprünge nicht mehr gleich
    // 2–3 h: Ein Tick kann in der Nacht landen, wo 6 reale Stunden auf 30
    // Anzeige-Minuten sitzen (Sprung bis 8 h). Umgekehrt muss jeder Sprung
    // mindestens eine Zelle betragen — gleiche Zelle dreifach wäre Stille.
    const tickHours = labels.map((label) => Number(label.text.slice(0, 2)));
    for (let index = 1; index < tickHours.length; index += 1) {
      const elapsed = (tickHours[index]! - tickHours[index - 1]! + 24) % 24 || 24;
      expect(elapsed).toBeGreaterThanOrEqual(1);
      expect(elapsed).toBeLessThanOrEqual(8);
    }
    const plot = await gridRect(chart);
    expect(plot).not.toBeNull();
    const firstLabel = labels[0]!;
    const lastLabel = labels[labels.length - 1]!;
    expect(Math.abs(firstLabel.anchorX - plot!.x)).toBeLessThanOrEqual(2);
    expect(Math.abs(lastLabel.anchorX - (plot!.x + plot!.width))).toBeLessThanOrEqual(2);
    const title = await chart.locator(".apexcharts-xaxis-title").boundingBox();
    if (frameWidth < 240) {
      expect(title?.width ?? 0).toBe(0);
    } else if (title) {
      expect(title.y).toBeGreaterThanOrEqual(Math.max(...labels.map((label) => label.bottom)) - 1);
    }
  }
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
    page.getByText(/^Gemeldete Preise, keine Bewertung · /),
  ).toBeVisible();
  const chart = page.getByRole("img", {
    name: "Gemeldete Preise der letzten 24 Stunden; Stunden ohne Meldung bleiben Lücke",
    exact: true,
  });
  await expect(chart).toBeVisible();
  // Der alte Test war auch mit dem leeren Fehler-Fallback grün. Erst ein
  // tatsächlich gerendertes ApexCharts-SVG beweist, dass der Lazy-Chunk vom
  // Pi-Server ausgeliefert wird, statt dass seine Auslieferung mit 404 scheitert.
  await expect(chart.locator(".apexcharts-canvas")).toBeVisible();
  await expect(chart.locator(".apexcharts-svg")).toBeVisible();
  const areaPaths = chart.locator("path.apexcharts-area");
  // Playwright bewertet SVG-Pfade ohne Füllfläche teils als "hidden",
  // obwohl ihre Strichgeometrie sichtbar ist. Die Eltern-SVG ist oben schon
  // sichtbar assertiert; hier zählen Existenz und echte Pfadkommandos.
  await expect(areaPaths.first()).toBeAttached();
  const pathData = await areaPaths.evaluateAll((nodes) =>
    nodes.map((node) => node.getAttribute("d") ?? ""),
  );
  expect(pathData.length).toBeGreaterThanOrEqual(2);
  // Sowohl Linie als auch Füllfläche müssen an der echten fehlenden Stunde
  // in Segmente zerfallen und Stepline-Kommandos enthalten.
  for (const data of pathData) {
    expect(data).toBeTruthy();
    expect((data.match(/M /g) ?? []).length).toBeGreaterThanOrEqual(2);
    expect(data).toContain("H ");
    expect(data).toContain("V ");
  }
  const chartBox = await chart.boundingBox();
  expect(chartBox).not.toBeNull();
  expect(chartBox!.height).toBe(205);
  await expect(chart.locator(".apexcharts-yaxis-title")).toHaveText("Preis in €/L");
  if (chartBox!.width >= 240) {
    await expect(chart.locator(".apexcharts-xaxis-title")).toHaveText("Ortszeit · 24-h-Fenster");
  }
  const xLabels = (await chart.locator(".apexcharts-xaxis-texts-g text").allTextContents())
    .map((label) => label.trim())
    .filter(Boolean);
  expect(xLabels.length).toBeGreaterThanOrEqual(3);
  expect(xLabels.length).toBeLessThanOrEqual(13);
  for (const label of xLabels) {
    expect(label).toMatch(/^(?:\d{2}:00|\d{2}h)(?: · \d{2}\.\d{2}\.)?$/);
  }
  // Auf schmalen Displays tragen die Tooltips das Datum; dort sind kurze
  // HH:00-Ticks wichtiger als ein langes Datumslabel auf der Achse.
  if (chartBox!.width >= 900) {
    expect(xLabels.some((label) => label.includes(" · "))).toBe(true);
  }
  // Wie in der Breitenmatrix: die Zellensprünge sind durch die
  // Nachtkompression ungleichmäßig (1 bis 8 Stunden), aber strikt
  // fortschreitend — nie 0 (gleiche Zelle) und nie mehr als 8.
  const tickHours = xLabels.map((label) => Number(label.slice(0, 2)));
  for (let index = 1; index < tickHours.length; index += 1) {
    const elapsed = (tickHours[index]! - tickHours[index - 1]! + 24) % 24 || 24;
    expect(elapsed).toBeGreaterThanOrEqual(1);
    expect(elapsed).toBeLessThanOrEqual(8);
  }
  const labelBoxes = await readXLabels(chart);
  expect(labelBoxes).toHaveLength(chartBox!.width >= 340 && chartBox!.width < 480 ? 13 : 9);
  for (let index = 1; index < labelBoxes.length; index += 1) {
    expect(labelBoxes[index]!.left).toBeGreaterThanOrEqual(labelBoxes[index - 1]!.right - 1);
  }
  const xTitle = await chart.locator(".apexcharts-xaxis-title").boundingBox();
  if (chartBox!.width < 240) {
    expect(xTitle?.width ?? 0).toBe(0);
  } else if (xTitle && labelBoxes.length) {
    const tickBottom = Math.max(...labelBoxes.map((label) => label.bottom));
    expect(xTitle.y).toBeGreaterThanOrEqual(tickBottom - 1);
  }
  const yLabels = (await chart.locator(".apexcharts-yaxis-texts-g text").allTextContents())
    .map((label) => label.trim())
    .filter(Boolean);
  expect(yLabels.length).toBeGreaterThanOrEqual(2);
  expect(yLabels.length).toBeLessThanOrEqual(5);
  for (const label of yLabels) {
    expect(label).toMatch(/^\d+,\d{2,3} €\/L$/);
  }

  // Die Fixture hat bei Index 22 (vor zwei Stunden) keine Meldung. ApexCharts
  // würde ohne den zeigergenauen Tooltip hier den Nachbarpreis anzeigen.
  // Die Position kommt aus den echten API-Grenzen einschließlich der
  // angebrochenen aktuellen Stunde, nicht aus einer 24-h-Näherung.
  const history = await readHistory(page);
  expect(history.hours).toHaveLength(25);
  expect(history.hours[21]!.value).not.toBeNull();
  expect(history.hours[22]!.value).toBeNull();
  expect(history.hours[23]!.value).not.toBeNull();
  // Auf schmalen Viewports liegt der Chart sonst unterhalb des Viewports;
  // page.mouse.move allein würde dort nicht scrollen.
  await chart.scrollIntoViewIfNeeded();
  // Wie im Marker-Test: erst den Apex-Redraw abwarten, dann die Plot-Box
  // messen — sonst wandert der Zeiger relativ zur gemessenen Box.
  await settleChartWidth(page, chart);
  const plot = await gridRect(chart);
  expect(plot).not.toBeNull();
  expect(labelBoxes.length).toBe(xLabels.length);
  const firstLabel = labelBoxes[0]!;
  const lastLabel = labelBoxes[labelBoxes.length - 1]!;
  expect(Math.abs(firstLabel.anchorX - plot!.x)).toBeLessThanOrEqual(2);
  expect(Math.abs(lastLabel.anchorX - (plot!.x + plot!.width))).toBeLessThanOrEqual(2);
  // Nach einem asynchronen Chart-Redraw kann der erste Move den alten
  // Plot treffen. Je Versuch frisch messen und den Pointer neu betreten
  // lassen. Apex' Tastatur-Fallback trägt ebenfalls role=tooltip, ist
  // aber nicht der Pointer-Tooltip, den wir hier prüfen.
  const tooltip = page.getByRole("tooltip").and(page.locator(":not(.apexcharts-tooltip)"));
  const hoverHour = async (index: number, text: RegExp) => {
    await expect(async () => {
      const currentPlot = await gridRect(chart);
      expect(currentPlot).not.toBeNull();
      await page.mouse.move(0, 0);
      await page.mouse.move(
        hourCenterX(currentPlot!, history, index),
        currentPlot!.y + currentPlot!.height / 2,
      );
      await expect(tooltip).toBeVisible({ timeout: 500 });
      await expect(tooltip).toHaveText(text, { timeout: 500 });
      await expect(page.locator(".apexcharts-tooltip")).toBeHidden({ timeout: 500 });
    }).toPass({ timeout: 20_000 });
  };
  await hoverHour(22, /^\d{2}:00 Uhr · \d{2}\.\d{2}\.\d{4}(?: · UTC[+-]\d{2}:\d{2})?Keine Meldung$/);
  await hoverHour(21, /^\d{2}:00 Uhr · \d{2}\.\d{2}\.\d{4}(?: · UTC[+-]\d{2}:\d{2})?\d+,\d{3} €\/L$/);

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
