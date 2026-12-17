import { describe, expect, it } from "vitest";
import orderFixture from "../../../tests/fixtures/rp2_station_order.json";
import {
  FRESH_MAX_MIN,
  freshnessOf,
  hourLabel,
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
