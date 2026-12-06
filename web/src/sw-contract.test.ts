// Der Service Worker selbst ist kein Modul (klassisches Worker-Skript) — die
// Zusicherungen prüfen deshalb seinen Quelltext. Das ist genau die Stelle, an
// der ein Cache-Regress still wieder eingebaut würde.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const source = readFileSync(
  fileURLToPath(new URL("../public/sw.js", import.meta.url)),
  "utf8",
);

describe("Service Worker: Shell ja, API nein", () => {
  it("trägt den Versions-Platzhalter für den Build (B10)", () => {
    expect(source).toContain('const VERSION = "__APP_VERSION__";');
    expect(source).toContain("tankapp-shell-${VERSION}");
  });

  it("legt keine API-Antworten ab und bedient sie nur aus dem Netz", () => {
    expect(source).toContain('url.pathname.startsWith("/api/")');
    expect(source).toContain("event.respondWith(fetch(request))");
    // Kein stale-while-revalidate und keine Altersgrenze mehr am API-Pfad.
    expect(source).not.toContain("API_MAX_AGE_MS");
    expect(source).not.toContain("x-tankapp-cached-at");
  });

  it("räumt den alten tankapp-api-v1-Cache beim Aktivieren ab", () => {
    expect(source).toContain('LEGACY_API_CACHES = ["tankapp-api-v1"]');
    expect(source).toMatch(/LEGACY_API_CACHES\.map\(\(name\) => caches\.delete\(name\)\)/);
  });

  it("hält fremde Caches aus der Shell-Aktivierung heraus", () => {
    expect(source).toMatch(
      /keys\s*\.filter\(\(k\) => k !== SHELL && !LEGACY_API_CACHES\.includes\(k\)\)/,
    );
  });
});
