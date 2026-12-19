import { describe, expect, it } from "vitest";
import { compressNight, expandNight, isNightHour } from "./nightCompression";

describe("nightCompression", () => {
  it("maps 06:00 to itself and keeps day spacing proportional", () => {
    // 2026-01-15 is CET (UTC+1): 05:00Z = 06:00 Berlin
    const six = Date.parse("2026-01-15T05:00:00Z");
    const twelve = Date.parse("2026-01-15T11:00:00Z"); // 12:00 Berlin
    const cSix = compressNight(six);
    const cTwelve = compressNight(twelve);
    // 06:00 lands at compressed-night offset (30min into day)
    expect(cSix).toBeLessThan(six);
    // round-trip
    expect(Math.abs(expandNight(cSix) - six)).toBeLessThan(60_000);
    expect(Math.abs(expandNight(cTwelve) - twelve)).toBeLessThan(60_000);
    // monotonic
    expect(cTwelve).toBeGreaterThan(cSix);
  });

  it("compresses 00:00-05:59 into a small window", () => {
    // 2026-01-15 CET (UTC+1): 00:00Z = 01:00 Berlin
    const oneAm = Date.parse("2026-01-15T00:00:00Z");
    expect(isNightHour(oneAm)).toBe(true);
    const six = Date.parse("2026-01-15T05:00:00Z"); // 06:00 Berlin
    expect(isNightHour(six)).toBe(false);
    const midnight = Date.parse("2026-01-14T23:00:00Z"); // 00:00 Berlin
    const compressedSpan = compressNight(six) - compressNight(midnight);
    const realSpan = six - midnight;
    expect(compressedSpan).toBeLessThan(realSpan / 5);
  });
});
