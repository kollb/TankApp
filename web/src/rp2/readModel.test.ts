import { describe, expect, it } from "vitest";
import orderFixture from "../../../tests/fixtures/rp2_station_order.json";
import {
  FRESH_MAX_MIN,
  freshnessOf,
  hourLabel,
  PRICE_CHART_HOUR_MS,
  priceChartModel,
  priceChartPointerIndex,
  priceChartScaleTickIndex,
  priceChartTickLabels,
  priceChartTooltipLabel,
  priceChartTooltipLabels,
  priceChartYBounds,
  rankGroupOf,
  splitStations,
  sparklineStep,
  validityReasonLabel,
  validityReasonsOf,
  type ReadStation,
} from "./readModel";

const st = (
  station_id: string,
  price: number | null,
  age: number | null,
  status = "open",
): ReadStation => ({ station_id, name: station_id, price, age_minutes: age, status });

describe("freshnessOf", () => {
  it("respektiert die API-Ausgabe, wenn vorhanden", () => {
    expect(freshnessOf({ ...st("a", 1.7, 5), freshness: "amber" })).toBe("amber");
  });
  it("leitet frisch/amber/older aus dem Alter ab", () => {
    expect(freshnessOf(st("a", 1.7, 30))).toBe("fresh");
    expect(freshnessOf(st("a", 1.7, 45))).toBe("amber");
    expect(freshnessOf(st("a", 1.7, 61))).toBe("older");
  });
  it("geschlossen oder ohne Alter heißt older", () => {
    expect(freshnessOf(st("a", 1.7, 5, "closed"))).toBe("older");
    expect(freshnessOf(st("a", 1.7, null))).toBe("older");
    expect(freshnessOf(st("a", null, 5))).toBe("older");
  });
});

describe("rankGroupOf", () => {
  it("respektiert die API-Ausgabe, wenn vorhanden", () => {
    expect(rankGroupOf({ ...st("a", 1.7, 5), rank_group: "older_closed" })).toBe(
      "older_closed",
    );
  });
  it("fresh nur für offene Preise bis 30 min", () => {
    expect(rankGroupOf(st("a", 1.7, FRESH_MAX_MIN))).toBe("fresh");
    expect(rankGroupOf(st("a", 1.7, FRESH_MAX_MIN + 1))).toBe("older_closed");
    expect(rankGroupOf(st("a", null, 5))).toBe("older_closed");
    expect(rankGroupOf(st("a", 1.7, 5, "closed"))).toBe("older_closed");
  });
});

describe("splitStations", () => {
  it("sortiert Frische zuerst nach Preis, ältere danach (offen vor geschlossen)", () => {
    const input = [
      st("zu", 1.5, 10, "closed"),
      st("alt", 1.6, 45),
      st("frisch-teuer", 1.8, 5),
      st("frisch-billig", 1.6, 5),
    ];
    const { fresh, olderClosed } = splitStations(input);
    expect(fresh.map((s) => s.station_id)).toEqual(["frisch-billig", "frisch-teuer"]);
    expect(olderClosed.map((s) => s.station_id)).toEqual(["alt", "zu"]);
  });
  it("mutiert die Eingabe nicht", () => {
    const input = [st("b", 1.8, 5), st("a", 1.6, 5)];
    splitStations(input);
    expect(input.map((s) => s.station_id)).toEqual(["b", "a"]);
  });
});

describe("validityReasonLabel", () => {
  it("kennt alle vier Gründe wortgenau", () => {
    for (const code of ["stale_forecast", "no_calibration", "low_coverage", "missing_points"]) {
      expect(validityReasonLabel(code)).not.toContain("nicht erfasst");
    }
  });
  it("gibt bei unbekanntem Code eine ehrliche Zeile statt Fantasie", () => {
    expect(validityReasonLabel("was_auch_immer")).toContain("nicht erfasst");
  });
});

describe("validityReasonsOf", () => {
  it("sammelt Gründe einmalig und in der bekannten Reihenfolge", () => {
    const rows = [
      { validity_reasons: ["no_calibration", "stale_forecast"] },
      { validity_reasons: ["stale_forecast", "no_calibration"] },
      { validity_reasons: ["low_coverage"] },
    ];
    expect(validityReasonsOf(rows)).toEqual([
      "stale_forecast",
      "no_calibration",
      "low_coverage",
    ]);
  });
  it("leere Eingabe und fehlende Listen bleiben leer, Unbekanntes kommt hinten", () => {
    expect(validityReasonsOf([])).toEqual([]);
    expect(validityReasonsOf([{}, { validity_reasons: [] }])).toEqual([]);
    expect(
      validityReasonsOf([
        { validity_reasons: ["was_auch_immer", "missing_points"] },
      ]),
    ).toEqual(["missing_points", "was_auch_immer"]);
  });
});

describe("hourLabel (rollender 24-h-Streifen)", () => {
  it("nennt ohne Datum nur die Stunde, wenn die Zelle zum Fensterende gehört", () => {
    expect(hourLabel("07", "2026-12-17", "2026-12-17")).toBe("07 Uhr");
    expect(hourLabel("7", "2026-12-17", "2026-12-17")).toBe("07 Uhr");
    expect(hourLabel("07")).toBe("07 Uhr");
  });
  it("unterscheidet Vortags-Zellen — auch in der Nacht 00–06 Uhr", () => {
    expect(hourLabel("03", "2026-12-16", "2026-12-17")).toBe("03 Uhr · 16.12.");
    expect(hourLabel("23", "2026-12-16", "2026-12-17")).toBe("23 Uhr · 16.12.");
  });
  it("einmaliges Datum ohne Vergleichstag und kaputte Eingaben bleiben harmlos", () => {
    expect(hourLabel("03", "2026-12-16")).toBe("03 Uhr");
    expect(hourLabel("03", "Morgen", "2026-12-17")).toBe("03 Uhr");
  });
});

describe("priceChartModel (Fenster und echte Datenpunkte)", () => {
  const start = Date.parse("2026-12-16T22:00:00+01:00");
  const hours = [
    { hour: "22", date: "2026-12-16", value: 1.7 },
    { hour: "23", date: "2026-12-16", value: null },
    { hour: "00", date: "2026-12-17", value: 1.8 },
  ];

  it("verwendet datetime-Punkte, erhält Lücken und wiederholt nur den letzten Stufenwert", () => {
    const model = priceChartModel(hours, {
      from: "2026-12-16T22:00:00+01:00",
      to: new Date(start + 2.5 * PRICE_CHART_HOUR_MS).toISOString(),
    });
    expect(model.start).toBe(start);
    expect(model.reportCount).toBe(2);
    expect(model.hasReports).toBe(true);
    expect(model.hasDrawableData).toBe(true);
    expect(model.points.map((point) => point.y)).toEqual([1.7, null, 1.8, 1.8]);
    expect(model.points.map((point) => point.x)).toEqual([
      start,
      start + PRICE_CHART_HOUR_MS,
      start + 2 * PRICE_CHART_HOUR_MS,
      start + 2.5 * PRICE_CHART_HOUR_MS,
    ]);
  });

  it("erhält eine einzelne Meldung auch am exakten Fensterende als darstellbaren Punkt", () => {
    const model = priceChartModel([hours[0]], {
      from: "2026-12-16T22:00:00+01:00",
      to: "2026-12-16T22:00:00+01:00",
    });
    expect(model.reportCount).toBe(1);
    expect(model.hasDrawableData).toBe(true);
    expect(model.points).toHaveLength(1);
  });

  it("verwirft ein Fensterende außerhalb der letzten echten Stundenzelle", () => {
    const model = priceChartModel(hours, {
      from: "2026-12-16T22:00:00+01:00",
      to: new Date(start + 99 * PRICE_CHART_HOUR_MS).toISOString(),
    });
    expect(model.hasError).toBe(true);
    expect(model.end).toBeUndefined();
    expect(model.points).toEqual([]);
  });

  it("nutzt bei fehlendem Fensteranfang den absoluten Start der ersten Zelle", () => {
    const model = priceChartModel(
      [{ ...hours[0], start: "2026-12-16T22:00:00+01:00" }],
      { to: "2026-12-16T22:30:00+01:00" },
    );
    expect(model.hasError).toBe(false);
    expect(model.start).toBe(start);
    expect(model.end).toBe(start + 30 * 60_000);
  });

  it("macht aus leeren Daten keinen 1970er-Chart und aus null-Serien keine Kurve", () => {
    const empty = priceChartModel([], {
      from: "2026-12-16T22:00:00+01:00",
      to: "2026-12-17T22:00:00+01:00",
    });
    expect(empty).toMatchObject({
      start: undefined,
      end: undefined,
      points: [],
      hasReports: false,
      hasDrawableData: false,
      hasError: false,
    });
    const nulls = priceChartModel(
      hours.map((hour) => ({ ...hour, value: null })),
      { from: "2026-12-16T22:00:00+01:00", to: "2026-12-17T00:30:00+01:00" },
    );
    expect(nulls.reportCount).toBe(0);
    expect(nulls.hasReports).toBe(false);
    expect(nulls.hasDrawableData).toBe(false);
    expect(nulls.hasError).toBe(false);
    expect(nulls.points.every((point) => point.y === null)).toBe(true);
  });

  it("verwirft unlesbare Zeitangaben, ohne einen Bericht als fehlend auszugeben", () => {
    const model = priceChartModel([{ hour: "kaputt", date: "kein-datum", value: 1.7 }]);
    expect(model.start).toBeUndefined();
    expect(model.points).toEqual([]);
    expect(model.reportCount).toBe(1);
    expect(model.hasReports).toBe(true);
    expect(model.hasDrawableData).toBe(false);
    expect(model.hasError).toBe(true);
    const invalidCalendarDay = priceChartModel([
      { hour: "03", date: "2026-02-31", value: 1.7 },
    ]);
    expect(invalidCalendarDay.start).toBeUndefined();
    expect(invalidCalendarDay.hasDrawableData).toBe(false);
    const invalidWindow = priceChartModel(
      [{ hour: "03", date: "2026-02-31", value: 1.7 }],
      { from: "2026-02-31T03:00:00+01:00", to: "2026-03-01T03:00:00+01:00" },
    );
    expect(invalidWindow.start).toBeUndefined();
    expect(invalidWindow.points).toEqual([]);
    const invalidNulls = priceChartModel([
      { hour: "03", date: "2026-02-31", value: null },
    ]);
    expect(invalidNulls.hasReports).toBe(false);
    expect(invalidNulls.hasError).toBe(true);
    const invalidLabelWithValidWindow = priceChartModel(
      [{
        hour: "03",
        date: "2026-02-31",
        start: "2026-12-17T03:00:00+01:00",
        value: null,
      }],
      {
        from: "2026-12-17T03:00:00+01:00",
        to: "2026-12-17T03:30:00+01:00",
      },
      "2026-12-17",
    );
    expect(invalidLabelWithValidWindow.hasError).toBe(true);
    expect(invalidLabelWithValidWindow.points).toEqual([]);
  });

  it("verwirft Zellstarts, die dem absoluten Stundenraster widersprechen", () => {
    const model = priceChartModel(
      [{ ...hours[0], start: "2026-12-16T22:00:00+02:00" }],
      {
        from: "2026-12-16T22:00:00+01:00",
        to: "2026-12-16T22:30:00+01:00",
      },
    );
    expect(model.start).toBeUndefined();
    expect(model.points).toEqual([]);
    expect(model.reportCount).toBe(1);
    expect(model.hasDrawableData).toBe(false);
    const normalizedMidnight = priceChartModel(
      [{ ...hours[0], start: "2026-12-16T24:00:00+01:00" }],
      {
        from: "2026-12-16T22:00:00+01:00",
        to: "2026-12-16T22:30:00+01:00",
      },
    );
    expect(normalizedMidnight.start).toBeUndefined();
    expect(normalizedMidnight.points).toEqual([]);
  });
});

describe("priceChartScaleTickIndex", () => {
  it("hält 2-/3-h-Raster über die ganze Fensterbreite auch in der Reststunde", () => {
    const start = Date.parse("2026-12-16T22:00:00+01:00");
    for (const fraction of [0, 0.25, 0.5, 0.75, 0.99]) {
      for (const tickAmount of [8, 12]) {
        const step = 24 / tickAmount;
        const span = (24 + fraction) * PRICE_CHART_HOUR_MS;
        const indices = Array.from({ length: tickAmount + 1 }, (_, index) =>
          priceChartScaleTickIndex(start + span * index / tickAmount, start, 25),
        );
        expect(indices).toEqual(
          Array.from({ length: tickAmount + 1 }, (_, index) => index * step),
        );
      }
    }
  });

  it("weist unlesbare Achsenwerte aus und begrenzt nur die echten Endpunkte", () => {
    const start = Date.parse("2026-12-16T22:00:00+01:00");
    expect(priceChartScaleTickIndex(Number.NaN, start, 25)).toBe(-1);
    expect(priceChartScaleTickIndex(start, undefined, 25)).toBe(-1);
    expect(priceChartScaleTickIndex(start, start, 0)).toBe(-1);
    expect(priceChartScaleTickIndex(start, start, 1.5)).toBe(-1);
    expect(priceChartScaleTickIndex(start - PRICE_CHART_HOUR_MS, start, 25)).toBe(-1);
    expect(priceChartScaleTickIndex(start + 25 * PRICE_CHART_HOUR_MS, start, 25)).toBe(24);
    expect(priceChartScaleTickIndex(start + 99 * PRICE_CHART_HOUR_MS, start, 25)).toBe(-1);
  });
});

describe("PriceChart-Beschriftung und Achsen", () => {
  const hours = [
    { hour: "22", date: "2026-12-16", value: 1.7 },
    { hour: "23", date: "2026-12-16", value: null },
    { hour: "00", date: "2026-12-17", value: 1.71 },
    { hour: "01", date: "2026-12-17", value: 1.72 },
    { hour: "02", date: "2026-12-17", value: null },
    { hour: "03", date: "2026-12-17", value: 1.69 },
    { hour: "04", date: "2026-12-17", value: 1.68 },
  ];

  it("formatiert Tooltip-Stunden als HH:00 mit eindeutigem Datum", () => {
    expect(priceChartTooltipLabel("03", "2026-12-16", "2026-12-17")).toBe(
      "03:00 Uhr · 16.12.2026",
    );
    expect(priceChartTooltipLabel("03", "2026-12-17", "2026-12-17")).toBe(
      "03:00 Uhr · 17.12.2026",
    );
    expect(priceChartTooltipLabel("03", "2026-02-31", "2026-12-17")).toBe(
      "03:00 Uhr",
    );
  });

  it("unterscheidet beide realen Fold-Stunden mit Datum und UTC-Offset", () => {
    const fold = [
      { hour: "02", date: "2026-10-25", start: "2026-10-25T02:00:00+02:00", value: 1.11 },
      { hour: "02", date: "2026-10-25", start: "2026-10-25T02:00:00+01:00", value: 1.22 },
    ];
    expect(priceChartTooltipLabels(fold, "2026-10-25")).toEqual([
      "02:00 Uhr · 25.10.2026 · UTC+02:00",
      "02:00 Uhr · 25.10.2026 · UTC+01:00",
    ]);
    const model = priceChartModel(fold, {
      from: fold[0].start,
      to: "2026-10-25T02:30:00+01:00",
    });
    expect(model.hasDrawableData).toBe(true);
    expect(model.points.map((point) => point.x)).toEqual([
      Date.parse(fold[0].start),
      Date.parse(fold[1].start),
      Date.parse("2026-10-25T02:30:00+01:00"),
    ]);
  });

  it("hält Datumsangaben sparsam und erneuert sie beim Tageswechsel", () => {
    expect(priceChartTickLabels(hours, "2026-12-17")).toEqual([
      "22:00 · 16.12.",
      "23:00",
      "00:00",
      "01:00 · 17.12.",
      "02:00",
      "03:00",
      "04:00",
    ]);
  });

  it("behandelt ein ungültiges Tick-Intervall defensiv", () => {
    expect(priceChartTickLabels(hours, "2026-12-17", Number.NaN)[0]).toBe("22:00 · 16.12.");
    expect(priceChartTickLabels(hours, "2026-12-17", 0)[1]).toBe("23:00");
  });

  it("lässt auf schmalen Displays das Datum zugunsten kurzer Stunden-Ticks weg", () => {
    expect(priceChartTickLabels(hours, "2026-12-17", 3, false)).toEqual([
      "22:00",
      "23:00",
      "00:00",
      "01:00",
      "02:00",
      "03:00",
      "04:00",
    ]);
  });

  it("verkürzt nur die Achsenbeschriftung auf HHh, nicht den Tooltip", () => {
    expect(priceChartTickLabels(hours, "2026-12-17", 3, false, true)).toEqual([
      "22h",
      "23h",
      "00h",
      "01h",
      "02h",
      "03h",
      "04h",
    ]);
    expect(priceChartTooltipLabel("03", "2026-12-17", "2026-12-17")).toBe(
      "03:00 Uhr · 17.12.2026",
    );
  });

  it("leitet Y-Grenzen nur aus endlichen Meldungen mit Puffer ab", () => {
    const bounds = priceChartYBounds([1.7, null, 1.8, Number.NaN, undefined]);
    expect(bounds.min!).toBeLessThan(1.7);
    expect(bounds.max!).toBeGreaterThan(1.8);
    expect(bounds.decimals).toBe(2);
    expect(priceChartYBounds([null, Number.NaN])).toEqual({
      min: undefined,
      max: undefined,
      decimals: 3,
    });
  });

  it("hält konstante und sehr kleine Preis-Spannen mit nötiger Präzision lesbar", () => {
    const constant = priceChartYBounds([1.7, 1.7]);
    expect(constant.min!).toBeLessThan(1.7);
    expect(constant.max!).toBeGreaterThan(1.7);
    expect(constant.decimals).toBe(3);
    expect(priceChartYBounds([1.7, 1.71]).decimals).toBe(3);
    const negative = priceChartYBounds([-1.7, -1.6]);
    expect(negative.min!).toBeLessThan(-1.7);
    expect(negative.max!).toBeGreaterThan(-1.6);
    expect(negative.min!).toBeLessThan(negative.max!);
  });

  it("ordnet Zeigerpositionen einschließlich Lücken der richtigen Zelle zu", () => {
    const timestamps = Array.from({ length: 25 }, (_, index) => index * 3_600_000);
    expect(priceChartPointerIndex(150, 100, 100, timestamps)).toBe(12);
    expect(priceChartPointerIndex(100, 100, 100, timestamps)).toBe(0);
    expect(priceChartPointerIndex(200, 100, 100, timestamps)).toBe(24);
    expect(priceChartPointerIndex(99, 100, 100, timestamps)).toBe(-1);
    expect(priceChartPointerIndex(150, 100, 0, timestamps)).toBe(-1);
    expect(priceChartPointerIndex(150, 100, 100, [0, 2 * PRICE_CHART_HOUR_MS, PRICE_CHART_HOUR_MS])).toBe(-1);
    expect(priceChartPointerIndex(150, 100, 100, [0, 0, PRICE_CHART_HOUR_MS])).toBe(-1);
  });

  it("hält den linken Stufenwert bis zur Zellgrenze auch in der laufenden Stunde", () => {
    const timestamps = [0, 3_600_000, 5_400_000];
    expect(priceChartPointerIndex(50, 0, 150, timestamps)).toBe(0);
    expect(priceChartPointerIndex(100, 0, 150, timestamps)).toBe(1);
    expect(priceChartPointerIndex(149, 0, 150, timestamps)).toBe(1);
    expect(priceChartPointerIndex(150, 0, 150, timestamps)).toBe(2);
  });
});

describe("sparklineStep (24-h-Graph der Übersicht)", () => {
  const segmentCount = (path: string) => (path.match(/M /g) ?? []).length;

  it("bricht bei Lücken statt zu verbinden", () => {
    const path = sparklineStep([1.7, 1.6, null, 1.65, 1.62], 100, 40);
    expect(segmentCount(path)).toBe(2);
    expect(path.startsWith("M ")).toBe(true);
  });
  it("ohne einen einzigen gemeldeten Wert gibt es keinen Pfad", () => {
    expect(sparklineStep([], 100, 40)).toBe("");
    expect(sparklineStep([null, null, null], 100, 40)).toBe("");
  });
  it("eine einzelne Meldung bleibt sichtbarer Balken, kein Punkt ins Leere", () => {
    const path = sparklineStep([null, 1.7, null], 90, 30);
    expect(segmentCount(path)).toBe(1);
    expect(path).toContain("H ");
  });
  it("gleiche Preise zeichnen flach, wechselnde einen Sprung an der Zelle", () => {
    expect(sparklineStep([1.7, 1.7, 1.7], 90, 30)).not.toContain("V ");
    expect(sparklineStep([1.6, 1.7], 90, 30)).toContain("V ");
  });
  it("25-Zellen-Fenster mit Werten 00–06 Uhr: Nachtwerte werden gezeichnet", () => {
    // Index 0–5 sind die Zellen 00–06 Uhr des Vortags, dann Lücke bis 08 Uhr.
    const values = [1.66, 1.65, 1.64, 1.65, 1.66, 1.67, null, null, 1.7];
    const path = sparklineStep(values, 240, 56, 4);
    expect(segmentCount(path)).toBe(2);
    expect(path.startsWith("M 4.00 ")).toBe(true); // erster Bogen am linken Rand
    expect(sparklineStep(values.map(() => null), 240, 56)).toBe("");
  });
});

describe("Parität zum Lesemodus (eine geteilte Fixture)", () => {
  it("sortiert wie rp2/read_model.py::rank_stations", () => {
    const rows: ReadStation[] = orderFixture.stations.map((row) => ({
      station_id: row.station_id,
      name: row.name,
      status: row.status,
      price: row.price,
      age_minutes: row.age_minutes,
    }));
    const { fresh, olderClosed } = splitStations(rows);
    // Dieselbe Erwartung prüft tests/test_rp2_read_model.py auf der Python-Seite.
    expect(fresh.map((s) => s.station_id)).toEqual([
      "j-grenze-30",
      "f-frisch-guensig",
      "b-frisch-teuer",
      "h-frisch-teuer-2",
    ]);
    expect(olderClosed.map((s) => s.station_id)).toEqual([
      "g-ohne-alter",
      "a-alt-billig",
      "i-gleichstand-alt",
      "c-amber",
      "e-ohne-preis",
      "d-zu",
    ]);
  });
});
