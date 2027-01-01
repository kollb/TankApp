import { describe, expect, it } from "vitest";
import {
  CALIBRATION_PROVISIONAL_BELOW,
  CALIBRATION_QUARTILE_BELOW,
  calibrationBarLabel,
  calibrationBins,
  REPLAY_OPTIONS,
  gateCountdown,
  decisionModeLabel,
  gateStageLabel,
  gateStageShortLabel,
  grayZoneShadowText,
  jobRunLine,
  picpExplanation,
  reliabilityBinView,
  voidReasonViews,
  noAdviceCauseLine,
  noAdviceCauseViews,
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
    // Bin 0,2–0,3 (Index 2) hat den Mittelpunkt 0,25 und gehört damit ins
    // **zweite** Quartil (25–50 %). Die alte, indexbasierte Zuordnung legte
    // ihn ins erste und verschob die Grenze um eine Bin-Breite.
    const result = calibrationBins(tenBins([0, 0, 3, 0, 0, 0, 0, 0, 0, 0]));
    expect(result.views[0].count).toBe(0);
    const secondQuarter = result.views[1];
    expect(secondQuarter.count).toBe(3);
    expect(secondQuarter.observed).toBe(1);
    expect(secondQuarter.predicted).toBeCloseTo(0.25, 5);
    // Leere Quartile bleiben sichtbar, aber ohne erfundene 0 %.
    expect(result.views[0].observed).toBeNull();
    expect(result.views[0].predicted).toBeNull();
  });

  it("fasst die echten, lückenhaften Server-Bins zusammen (n = 13 → 4–6 Bins)", () => {
    // `feedback._reliability_bins` überspringt leere Bins: Bei n = 13 kommen
    // keine zehn Bins an. Genau dieser Fall blieb vorher im Kamm stecken,
    // weil die Zusammenfassung zehn Bins verlangte.
    const sparse = [
      { lo: 0.0, hi: 0.1, p: 0.05, rate: 1.0, n: 1 },
      { lo: 0.3, hi: 0.4, p: 0.35, rate: 0.5, n: 6 },
      { lo: 0.6, hi: 0.7, p: 0.65, rate: 0.0, n: 2 },
      { lo: 0.9, hi: 1.0, p: 0.95, rate: 1.0, n: 4 },
    ];
    const result = calibrationBins(sparse);
    expect(result.totalN).toBe(13);
    expect(result.quartile).toBe(true);
    expect(result.views.map((view) => view.range)).toEqual([
      "0–25 %",
      "25–50 %",
      "50–75 %",
      "75–100 %",
    ]);
    // Wahrscheinlichkeitsposition, nicht Array-Index: 0,9–1,0 landet im
    // letzten Quartil, auch wenn es das dritte Element im Array ist.
    expect(result.views.map((view) => view.count)).toEqual([1, 6, 2, 4]);
    expect(result.views.reduce((sum, view) => sum + view.count, 0)).toBe(13);
    expect(result.views[3].observed).toBeCloseTo(1, 5);
  });

  it("liest die Position auch aus dem Bin-Text, wenn lo/hi fehlen", () => {
    const result = calibrationBins([
      { range: "0,7–0,8", pred_mean: 0.74, win_rate: 0.5, n: 4 },
      { range: "0,3–0,4", pred_mean: 0.34, win_rate: 1, n: 6 },
    ]);
    expect(result.quartile).toBe(true);
    expect(result.views.map((view) => view.count)).toEqual([0, 6, 0, 4]);
  });

  it("normiert Prozent-Bins wie 0–10% und 80–90% in [0, 1] statt alles ins letzte Quartil zu klemmen", () => {
    const result = calibrationBins([
      { bin: "0–10%", p_mean: 0.05, win_rate: 0.0, n: 3 },
      { bin: "30–40%", avg_p: 0.35, win_rate: 0.5, n: 4 },
      { bin: "80–90%", p: 0.85, rate: 0.75, n: 4 },
    ]);
    expect(result.quartile).toBe(true);
    expect(result.views.map((view) => view.count)).toEqual([3, 4, 0, 4]);
    expect(result.views[0].predicted).toBeCloseTo(0.05, 5);
    expect(result.views[1].predicted).toBeCloseTo(0.35, 5);
    expect(result.views[3].predicted).toBeCloseTo(0.85, 5);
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
    expect(early.text).toContain("Prüfung ab n = 100");
  });

  it("behauptet ohne Tagesrate keinen Termin", () => {
    const unknown = gateCountdown({ n: 3 });
    expect(unknown.daysRemaining).toBeNull();
    expect(unknown.text).toContain("Keine belastbare Tagesprognose");
  });

  it("rechnet nur mit belastbarer, positiver Fallrate hoch", () => {
    // Ohne positive Rate aus abgeschlossenen Tagen keine Tageszahl.
    expect(gateCountdown({ n: 3, estimatedDaysRemaining: 0 }).daysRemaining).toBeNull();
    expect(gateCountdown({ n: 3, estimatedDaysRemaining: -4 }).daysRemaining).toBeNull();
    expect(gateCountdown({ n: 3, estimatedDaysRemaining: 97 }).daysRemaining).toBe(97);
  });

  it("meldet bei erreichter Stichprobe keine Tagesprognose, solange die Statistik offen ist", () => {
    const open = gateCountdown({ n: 100, estimatedDaysRemaining: 0, releaseReady: false });
    expect(open).toEqual({
      n: 100,
      target: 100,
      daysRemaining: null,
      text: "Statistik offen — keine Tagesprognose (100 / 100 erreicht)",
      complete: true,
    });
    expect(gateCountdown({ n: 115, releaseReady: true }).text).toContain("Statistik freigegeben");
    expect(gateCountdown({ n: null, releaseReady: true }).text).toBe(
      "Statistik freigegeben — Stichprobenstand nicht verfügbar.",
    );
    expect(gateCountdown({ n: 100 }).text).toContain("Freigabestatus nicht verfügbar");
  });

  it("behandelt einen fehlenden oder ungültigen Zähler als unbekannt", () => {
    expect(gateCountdown({ n: null }).text).toBe(
      "Stichprobenstand nicht verfügbar — keine Tagesprognose.",
    );
    expect(gateCountdown({ n: -1 }).n).toBeNull();
    expect(gateCountdown({ n: 0, estimatedDaysRemaining: 0.1 }).daysRemaining).toBe(1);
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

  it("schlüsselt no_advice nach Ursache auf, ohne rohe Codes oder Nullen", () => {
    const rows = noAdviceCauseViews({ no_forecast: 2, quality_gate: 5, gray_zone: 0, unknown: 1 });
    expect(rows.map((row) => row.code)).toEqual(["quality_gate", "no_forecast", "unknown"]);
    expect(rows[0].label).toBe("Güte-Gate rot");
    expect(noAdviceCauseLine({ quality_gate: 5, no_forecast: 2 })).toBe(
      "Ursachen: Güte-Gate rot 5 · keine Prognose 2",
    );
    // Ohne Aufschlüsselung (Altbestand vor Schema 8) bleibt die Zeile wie bisher.
    expect(noAdviceCauseLine(undefined)).toBeNull();
    expect(noAdviceCauseLine({})).toBeNull();
    // Unbekannte Codes werden nicht erfunden, sondern roh gezeigt.
    expect(noAdviceCauseLine({ later_code: 3 })).toBe("Ursachen: later_code 3");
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

describe("A21-B5.4 — Stufen des Gates", () => {
  it("nennt die vorläufige Stufe mit Nenner und Vorläufigkeit im selben Satz", () => {
    expect(gateStageLabel("calibrated", 140)).toBe("Aktiv (voll kalibriert)");
    expect(gateStageLabel("calibrated_early", 42)).toBe(
      "Aktiv (vorläufig kalibriert · n=42/100)",
    );
    expect(gateStageLabel("raw", 12)).toBe("Sammeln läuft (n=12/30)");
    // Unbekannte Stufe fällt nie auf „Aktiv“ zurück — Sammeln ist die ehrliche Seite.
    expect(gateStageLabel(undefined, null)).toBe("Sammeln läuft (n=0/30)");
    // Zähler reicht, Urteil fehlt: kein „Sammeln (36/30)“.
    expect(gateStageLabel("raw", 36)).toBe("Kalibrierung ausstehend (n=36)");
  });

  it("trennt Freigabe-Stufe und Ereignis-P im Vokabular", () => {
    // Kurzlabel der Stufe für den Banner — ohne Zähler (der steht in der Kachel).
    expect(gateStageShortLabel("calibrated")).toBe("Aktiv");
    expect(gateStageShortLabel("calibrated_early")).toBe("Vorläufig");
    expect(gateStageShortLabel("raw")).toBe("Sammeln");
    expect(gateStageShortLabel(undefined)).toBe("Sammeln");
    // Ereignis-P: Woher die Zahl kommt — nicht, wie weit die Kalibrierung ist.
    expect(decisionModeLabel("raw")).toBe("Ereignis-P: roh (Altbestand)");
    expect(decisionModeLabel("decoupled")).toBe("Ereignis-P: entkoppelt");
    expect(decisionModeLabel("platt_logistic")).toBe("Ereignis-P: kalibriert (Platt)");
    expect(decisionModeLabel(undefined)).toBe("Ereignis-P: roh (Altbestand)");
  });

  it("bietet genau den einen Replay-Startpunkt als benannte Option", () => {
    expect(REPLAY_OPTIONS.map((option) => option.fromDate)).toEqual(["2026-07-01"]);
    expect(REPLAY_OPTIONS[0].label).toContain("01.07.2026");
    // Der weitere Rückgriff (01.04.2026) ist bewusst kein Knopf mehr.
    expect(REPLAY_OPTIONS.map((option) => option.fromDate)).not.toContain("2026-04-01");
  });
});

describe("Labor: Grauzone im Schatten", () => {
  it("vergleicht vorhergesagte und eingetroffene Quote", () => {
    expect(grayZoneShadowText({ n: 40, unscored: 2, mean_p: 0.52, wait_paid_rate: 0.475 })).toBe(
      "40 Fälle geprüft · vorhergesagt 52 %, eingetroffen 48 % · 2 ohne Preis im Fenster",
    );
  });

  it("kennzeichnet wenige Fälle und erfindet ohne Zähler nichts", () => {
    expect(grayZoneShadowText({ n: 1, unscored: 0, mean_p: 0.5, wait_paid_rate: 1 })).toContain("noch zu wenige Fälle");
    expect(grayZoneShadowText({ n: 0, unscored: 0 })).toBe("Noch kein Fall");
    expect(grayZoneShadowText({ n: 0, unscored: 3 })).toBe("Noch kein Fall geprüft · 3 ohne Preis im Fenster");
    expect(grayZoneShadowText({})).toBeNull();
    expect(grayZoneShadowText(undefined)).toBeNull();
  });

  it("erklärt den Void-Grund gray_zone, falls er roh angezeigt wird", () => {
    expect(voidReasonViews({ gray_zone: 4 })[0].text).toContain("Keine Live-Empfehlung");
  });
});
