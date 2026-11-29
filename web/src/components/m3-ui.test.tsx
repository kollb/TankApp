import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import {
  M3Card,
  M3Chip,
  SegmentedButton,
  Sheet,
  StatTile,
} from "./ui/index";
import {
  ApexChart,
  M3_CHART_COLORS,
  createM3ApexOptions,
  formatChartDeltaCt,
  formatChartPrice,
} from "./charts";

describe("M3 UI-Komponenten (Paket 2)", () => {
  it("renders M3Card with surface elevation, tone, header, and actions", () => {
    const html = renderToStaticMarkup(
      <M3Card
        tone="go"
        surface="high"
        eyebrow="Empfehlung"
        title="Jetzt tanken"
        subtitle="Günstiges Fenster erreicht"
        actions={<button type="button">Details</button>}
      >
        <p>Inhalt</p>
      </M3Card>,
    );
    expect(html).toContain("m3-surface-high");
    expect(html).toContain("panel-go");
    expect(html).toContain("Empfehlung");
    expect(html).toContain("Jetzt tanken");
    expect(html).toContain("Günstiges Fenster erreicht");
    expect(html).toContain("Details");
  });

  it("renders M3Chip as static badge or interactive button", () => {
    const chip = renderToStaticMarkup(<M3Chip tone="wait">Stand 12:00</M3Chip>);
    expect(chip).toContain("m3-chip-wait");
    expect(chip).toContain("<span");

    const clickable = renderToStaticMarkup(
      <M3Chip tone="go" selected onClick={() => undefined}>Aktiv</M3Chip>,
    );
    expect(clickable).toContain("<button");
    expect(clickable).toContain('aria-pressed="true"');
    expect(clickable).toContain("is-selected");
  });

  it("renders SegmentedButton with short labels and pressed state", () => {
    const html = renderToStaticMarkup(
      <SegmentedButton
        ariaLabel="Kraftstoff"
        value="diesel"
        onChange={vi.fn()}
        options={[
          { value: "e5", label: "E5" },
          { value: "e10", label: "E10" },
          { value: "diesel", label: "Diesel", shortLabel: "DSL" },
        ]}
      />,
    );
    expect(html).toContain('role="group"');
    expect(html).toContain('aria-label="Kraftstoff"');
    expect(html).toContain('aria-label="Diesel"');
    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain("DSL");

    const tabsHtml = renderToStaticMarkup(
      <SegmentedButton
        mode="tabs"
        ariaLabel="Einstellungen"
        value="a"
        onChange={vi.fn()}
        options={[
          { value: "a", label: "Fahrzeug & Tank" },
          { value: "b", label: "Profile" },
        ]}
      />,
    );
    expect(tabsHtml).toContain('role="tablist"');
    expect(tabsHtml).toContain('role="tab"');
    expect(tabsHtml).toContain('aria-selected="true"');
    expect(tabsHtml).toContain("segmented");
  });

  it("renders StatTile with delta badge and accessible progress bar", () => {
    const html = renderToStaticMarkup(
      <StatTile
        label="Einsparpotenzial"
        value="2,40 €"
        delta="-4,8 ct/L"
        deltaTone="go"
        detail="Gegenüber Tagesdurchschnitt"
        progress={{ value: 72, max: 100, tone: "go", label: "72 %" }}
      />,
    );
    expect(html).toContain("m3-stat-tile");
    expect(html).toContain("2,40 €");
    expect(html).toContain("-4,8 ct/L");
    expect(html).toContain('role="progressbar"');
    expect(html).toContain('aria-valuenow="72"');
  });

  it("renders Sheet only when open and applies side/bottom variant", () => {
    expect(
      renderToStaticMarkup(
        <Sheet open={false} title="Test" onClose={vi.fn()}>
          <p>Versteckt</p>
        </Sheet>,
      ),
    ).toBe("");

    const side = renderToStaticMarkup(
      <Sheet open title="Stationsdetails" variant="side" onClose={vi.fn()}>
        <p>Sichtbar</p>
      </Sheet>,
    );
    expect(side).toContain('role="dialog"');
    expect(side).toContain("sheet-side");
    expect(side).toContain("Stationsdetails");
  });

  it("configures ApexCharts M3 Dark theme and German numeric formatting", () => {
    const opts = createM3ApexOptions({ stroke: { width: 3 } });
    expect(opts.chart?.background).toBe("transparent");
    expect(opts.theme?.mode).toBe("dark");
    expect(opts.grid?.borderColor).toBe(M3_CHART_COLORS.grid);
    expect(opts.tooltip?.theme).toBe("dark");
    expect(opts.stroke?.width).toBe(3);

    expect(formatChartPrice(1.729)).toBe("1,729 €/L");
    expect(formatChartDeltaCt(-3.4)).toBe("-3,4 ct/L");
    expect(formatChartDeltaCt(2.1)).toBe("+2,1 ct/L");

    const fallback = renderToStaticMarkup(
      <ApexChart type="line" series={[{ name: "E10", data: [1.7] }]} ariaLabel="Preisverlauf" />,
    );
    expect(fallback).toContain('aria-label="Preisverlauf"');
    expect(fallback).toContain("m3-chart-fallback");
  });
});
