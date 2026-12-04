import { describe, expect, it } from "vitest";
import {
  FRESH_MAX_MIN,
  freshnessOf,
  rankGroupOf,
  splitStations,
  validityReasonLabel,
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
