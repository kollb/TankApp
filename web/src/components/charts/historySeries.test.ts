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
});
