import { describe, expect, it } from "vitest";
import {
  CALIBRATION_PROVISIONAL_BELOW,
  CALIBRATION_QUARTILE_BELOW,
  calibrationBarLabel,
  calibrationBins,
  gateCountdown,
  jobRunLine,
  picpExplanation,
  reliabilityBinView,
  voidReasonViews,
} from "./logic";

function tenBins(perBin: number[]): Array<Record<string, unknown>> {
  return perBin.map((n, index) => ({
    lo: index / 10,
    hi: (index + 1) / 10,
    p: index / 10 + 0.05,
    rate: n > 0 ? (index % 2 === 0 ? 1 : 0) : null,
    n,
  }));
}

describe("Labor: Zuverlässigkeits-Bins aus dem Serververtrag", () => {
  it("übersetzt lo/hi, p/rate und n statt erfundene Fallback-Werte zu zeigen", () => {
    expect(reliabilityBinView({ lo: 0.2, hi: 0.4, p: 0.31, rate: 0.5, n: 12 }, 0)).toEqual({
      range: "0,2–0,4",
      predicted: 0.31,
      observed: 0.5,
      count: 12,
    });
  });

  it("fällt auf explizite Ersatzfelder zurück und lässt ungültige Werte leer", () => {
    expect(reliabilityBinView({ range: "0,4–0,6", predicted: 0.51, observed: Number.NaN, count: 3 }, 2)).toEqual({
      range: "0,4–0,6",
      predicted: 0.51,
      observed: null,
      count: 3,
    });
  });
});

describe("Labor: adaptive Bin-Breite der Kalibrierung", () => {
  it("fasst unter 40 Beobachtungen zu vier Quartil-Bins zusammen", () => {
    const result = calibrationBins(tenBins([2, 0, 1, 0, 2, 1, 0, 0, 3, 4]));
    expect(result.totalN).toBe(13);
    expect(result.quartile).toBe(true);
    expect(result.views).toHaveLength(4);
    expect(result.views.map((view) => view.range)).toEqual([
      "0–25 %",
      "25–50 %",
      "50–75 %",
      "75–100 %",
    ]);
    expect(result.views.reduce((sum, view) => sum + view.count, 0)).toBe(13);
    // Kein Bin verliert seine Beobachtungen — nur die Grenzen werden gröber.
    expect(result.provisional).toBe(true);
    expect(result.note).toContain(`n=13`);
    expect(result.note).toContain("30–50 Tagen");
  });

  it("zeichnet ab 40 Beobachtungen wieder das 10-%-Raster", () => {
    const result = calibrationBins(tenBins([4, 4, 4, 4, 4, 4, 4, 4, 4, 4]));
    expect(result.totalN).toBe(40);
    expect(CALIBRATION_QUARTILE_BELOW).toBe(40);
    expect(result.quartile).toBe(false);
    expect(result.views).toHaveLength(10);
    expect(result.provisional).toBe(false);
    expect(result.note).toBeNull();
  });

  it("gewichtet Prognose und Trefferquote mit der Stichprobe je Bin", () => {
    const result = calibrationBins(tenBins([0, 0, 3, 0, 0, 0, 0, 0, 0, 0]));
    const firstQuarter = result.views[0];
    expect(firstQuarter.count).toBe(3);
    // Beobachtet: Bin 2 (Index 2) liefert rate 1,0 bei n = 3.
    expect(firstQuarter.observed).toBe(1);
    expect(firstQuarter.predicted).toBeCloseTo(0.25, 5);
    // Leere Quartile bleiben leer statt 0 % zu erfinden.
    expect(result.views[1].observed).toBeNull();
    expect(result.views[1].predicted).toBeNull();
  });

  it("beschriftet jeden Balken mit Wert und Stichprobe", () => {
    expect(calibrationBarLabel({ range: "0–25 %", predicted: 0.2, observed: 0.67, count: 3 })).toBe(
      "67 % (n=3)",
    );
    expect(calibrationBarLabel({ range: "0–25 %", predicted: 0.2, observed: 2 / 3, count: 3 })).toBe(
      "66,7 % (n=3)",
    );
    expect(calibrationBarLabel({ range: "0–25 %", predicted: 0.2, observed: null, count: 0 })).toBe("");
    expect(CALIBRATION_PROVISIONAL_BELOW).toBe(30);
  });
});

describe("Labor: Gate-Countdown und Void-Diagnose (AP4)", () => {
  it("zählt Resttage bis n = 100 und nennt die frühe Belastbarkeit ab 30", () => {
    const early = gateCountdown({ n: 13, estimatedDaysRemaining: 87 });
    expect(early.complete).toBe(false);
    expect(early.daysRemaining).toBe(87);
    expect(early.text).toContain("13 / 100");
    expect(early.text).toContain("~87 Tage");
    expect(early.text).toContain("n ≥ 30");
    expect(early.text).toContain("n = 100");
  });

  it("behauptet ohne Tagesrate keinen Termin", () => {
    const unknown = gateCountdown({ n: 3 });
    expect(unknown.daysRemaining).toBeNull();
    expect(unknown.text).toContain("erst ab zwei Tagesblöcken");
  });

  it("meldet erreichte Stichprobe mit 0 Resttagen", () => {
    expect(gateCountdown({ n: 100 })).toEqual({
      n: 100,
      target: 100,
      daysRemaining: 0,
      text: "Gate-Stichprobe erreicht (100 / 100)",
      complete: true,
    });
  });

  it("erklärt 77,8 % PICP als Normalzustand des raw-Modus, nicht als Fehler", () => {
    const raw = picpExplanation(77.8, true);
    expect(raw).toContain("77,8 %");
    expect(raw).toContain("Conformal-Gate");
    expect(raw).toContain("kein Prognosefehler");
    expect(picpExplanation(93, false)).toBe(
      "PICP 93 % gemessen — Ziel ≥ 90 % der Tagesminima im 95-%-Band.",
    );
    expect(picpExplanation(null, true)).toBeNull();
  });

  it("sortiert Void-Gründe nach Häufigkeit und erklärt sie", () => {
    const rows = voidReasonViews({ no_realized_price: 2, no_advice: 5, no_city: 0 });
    expect(rows.map((row) => row.reason)).toEqual(["no_advice", "no_realized_price"]);
    expect(rows[0].text).toContain("Keine Empfehlung");
    expect(rows[1].text).toContain("realisierter Preis");
    expect(voidReasonViews(undefined)).toEqual([]);
  });

  it("formatiert den letzten Job-Lauf aus ISO-Zeitstempeln", () => {
    const recent = new Date(Date.now() - 5 * 60000).toISOString();
    expect(jobRunLine({ last_success_at: recent })).toContain("vor 5 min");
    expect(jobRunLine(undefined)).toBe("Kein Job-Lauf protokolliert");
    expect(jobRunLine({ state: "failed" })).toContain("failed");
    expect(jobRunLine({ last_success_at: recent, error_detail: "influx_read_failed" })).toContain(
      "letzter Fehler: influx_read_failed",
    );
  });
});
