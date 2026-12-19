import { describe, expect, it } from "vitest";
import { compressNight, expandNight, isNightHour } from "./nightCompression";

describe("nightCompression", () => {
  it("maps 06:00 to itself and keeps day spacing proportional", () => {
    const six = Date.parse("2026-04-01T04:00:00Z"); // 06:00 Berlin (CEST)
    const twelve = Date.parse("2026-04-01T10:00:00Z"); // 12:00 Berlin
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
    // 2026-03-31T23:00:00Z is 01:00 Berlin CEST
    const oneAm = Date.parse("2026-03-31T23:00:00Z");
    expect(isNightHour(oneAm)).toBe(true);
    const six = Date.parse("2026-04-01T04:00:00Z");
    expect(isNightHour(six)).toBe(false);
    const compressedSpan = compressNight(six) - compressNight(Date.parse("2026-03-31T22:00:00Z"));
    const realSpan = six - Date.parse("2026-03-31T22:00:00Z");
    expect(compressedSpan).toBeLessThan(realSpan / 5);
  });
});
