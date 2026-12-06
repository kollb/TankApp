import { describe, expect, it } from "vitest";
import {
  computeDynamicYBounds,
  computeHistoryStats,
  mapHistoryPoints,
} from "./historySeries";

describe("historySeries mapping", () => {
  it("preserves distinct historical hourly prices without flattening", () => {
    const raw = [
      { timestamp: "2026-07-10T08:00:00Z", price: 1.729 },
      { timestamp: "2026-07-10T09:00:00Z", price: 1.789 },
      { timestamp: "2026-07-10T10:00:00Z", price: 1.709 },
    ];
    const mapped = mapHistoryPoints(raw);
    expect(mapped).toHaveLength(3);
    expect(mapped.map((p) => p.y)).toEqual([1.729, 1.789, 1.709]);
    expect(mapped[0].x).toBeLessThan(mapped[1].x);
    expect(mapped[1].x).toBeLessThan(mapped[2].x);

    const stats = computeHistoryStats(mapped);
    expect(stats.min).toBe(1.709);
    expect(stats.current).toBe(1.709);
    expect(stats.median).toBe(1.729);
    expect(stats.validCount).toBe(3);
  });

  it("keeps null values for missing hours as chart gaps instead of copying a constant fallback", () => {
    const raw = [
      { timestamp: "2026-07-10T08:00:00Z", price: 1.729 },
      { timestamp: "2026-07-10T09:00:00Z", price: null, status: "closed" },
      { timestamp: "2026-07-10T10:00:00Z", price: 1.709 },
    ];
    const mapped = mapHistoryPoints(raw);
    expect(mapped.map((p) => p.y)).toEqual([1.729, null, 1.709]);

    const stats = computeHistoryStats(mapped);
    expect(stats.min).toBe(1.709);
    expect(stats.current).toBe(1.709);
    expect(stats.validCount).toBe(2);
  });

  it("supports min/median fields when price is absent and filters by horizon hours", () => {
    const raw = [
      { timestamp: "2026-07-08T08:00:00Z", min: 1.699 },
      { timestamp: "2026-07-10T09:00:00Z", median: 1.759 },
      { timestamp: "2026-07-10T10:00:00Z", min: 1.719 },
    ];
    const mapped24h = mapHistoryPoints(raw, 24);
    expect(mapped24h.map((p) => p.y)).toEqual([1.759, 1.719]);
  });

  it("accepts timestamp aliases and value prices without reusing a fallback", () => {
    const mapped = mapHistoryPoints([
      { ts: "2026-07-10T08:00:00Z", value: 1.729 },
      { time: "2026-07-10T09:00:00Z", price: 1.869 },
      { stamp: "2026-07-10T10:00:00Z", min: 1.799 },
      { timestamp: "2026-07-10T11:00:00Z", value: null },
    ]);
    expect(mapped.map(({ y }) => y)).toEqual([1.729, 1.869, 1.799, null]);
    expect(mapped.map(({ timestamp }) => timestamp)).toEqual([
      "2026-07-10T08:00:00Z",
      "2026-07-10T09:00:00Z",
      "2026-07-10T10:00:00Z",
      "2026-07-10T11:00:00Z",
    ]);
  });

  it("scales Y-axis bounds dynamically with +/- 0.015 €/L padding", () => {
    const bounds = computeDynamicYBounds([1.729, 1.789, 1.709, null]);
    expect(bounds.min).toBeCloseTo(1.694, 3);
    expect(bounds.max).toBeCloseTo(1.804, 3);
  });

  it("connects points across night closures in stepLineConnect mode up to gapLimitHours", () => {
    const raw = [
      { timestamp: "2026-07-10T21:00:00Z", price: 1.729 },
      { timestamp: "2026-07-10T22:00:00Z", price: null, status: "closed" },
      { timestamp: "2026-07-11T02:00:00Z", price: null, status: "closed" },
      { timestamp: "2026-07-11T06:00:00Z", price: 1.759 },
      // Große Lücke > 16 h (z. B. 24 h ohne Meldung)
      { timestamp: "2026-07-12T10:00:00Z", price: 1.709 },
    ];
    const mapped = mapHistoryPoints(raw, { stepLineConnect: true, gapLimitHours: 16 });
    // Nachtfenster 21:00 bis 06:00 (9 h) bleibt verbunden (kein null-Bruch)
    expect(mapped[0].y).toBe(1.729);
    expect(mapped[1].y).toBe(1.759);
    // Lücke von 06:00 bis 10:00 am Folgetag (28 h > 16 h) erhält einen null-Bruch
    expect(mapped[2].y).toBeNull();
    expect(mapped[3].y).toBe(1.709);
  });
});

describe("Zeitstempel-Vertrag (P0: s vs. ms, UTC ohne Angabe)", () => {
  const sameInstant = {
    iso: "2026-07-10T09:00:00Z",
    seconds: Math.floor(Date.parse("2026-07-10T09:00:00Z") / 1000),
    millis: Date.parse("2026-07-10T09:00:00Z"),
  };

  it("liest numerische Stempel in Sekunden und Millisekunden als denselben Moment", () => {
    const mapped = mapHistoryPoints([
      { timestamp: sameInstant.seconds as unknown as string, price: 1.729 },
      { timestamp: sameInstant.millis as unknown as string, price: 1.739 },
      { timestamp: sameInstant.iso, price: 1.749 },
    ]);
    // Alle drei bezeichnen 09:00 UTC — kein Punkt darf auf 1970 oder ins
    // Jahr 56000 rutschen, kein Punkt darf verschwinden.
    expect(mapped).toHaveLength(3);
    expect(new Set(mapped.map((p) => p.x))).toEqual(new Set([sameInstant.millis]));
    expect(mapped.map((p) => p.y)).toEqual([1.729, 1.739, 1.749]);
  });

  it("hält einen Stempel ohne Zeitzone unverändert, statt ihn still umzurechnen", () => {
    const mapped = mapHistoryPoints([{ timestamp: "2026-07-10T09:00:00", price: 1.729 }]);
    expect(mapped).toHaveLength(1);
    expect(mapped[0].timestamp).toBe("2026-07-10T09:00:00");
  });

  it("verwirft unlesbare Stempel, ohne die übrigen Punkte zu verlieren", () => {
    const mapped = mapHistoryPoints([
      { timestamp: "kein-datum", price: 1.0 },
      { timestamp: sameInstant.iso, price: 1.729 },
    ]);
    expect(mapped.map((p) => p.y)).toEqual([1.729]);
  });
});
