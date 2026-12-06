// Die Bundle-Aufteilung ist eine Zusicherung, kein Nebeneffekt: Sie ist im
// Browser CI-rot geworden, als `SystemPage` und `FillsPage` per `React.lazy`
// nachgeladen wurden. React plant das Nachladen einer lazy-Grenze über einen
// Timer; `e2e/failover.spec.ts` friert die Uhr per `page.clock.pauseAt()` ein
// und wartete dann 20 s auf eine Überschrift, die nie erschien. Der Test liest
// deshalb den Quelltext der Shell — er hängt an der Form, nicht an einem
// Renderer und bleibt damit auch in Vitest deterministisch.
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const source = readFileSync(
  fileURLToPath(new URL("./AppShell.tsx", import.meta.url)),
  "utf8",
);

const lazyNames = [...source.matchAll(/^const (\w+) = lazy\(/gm)].map((m) => m[1]);
const eagerImports = [...source.matchAll(/^import \{ (\w+) \} from "\.\.\/\.\.\/features\/.*";$/gm)]
  .map((m) => m[1]);

describe("AppShell: was im Hauptbundle bleibt und was abgespalten wird", () => {
  it("lädt die Störungspfade Belege und System sofort (kein lazy, kein Timer)", () => {
    // These Pfade braucht man genau dann, wenn etwas klemmt — sie dürfen nicht
    // von einem Lazy-Nachladen abhängen, das an einem Timer hängt.
    for (const name of ["FillsPage", "SystemPage", "OverviewPage"]) {
      expect(lazyNames, `${name} darf nicht lazy sein`).not.toContain(name);
      expect(eagerImports, `${name} muss eager importiert sein`).toContain(name);
    }
  });

  it("spaltet die schweren Bereiche weiterhin ab", () => {
    for (const name of ["LabPage", "SettingsPage", "GlossaryPage", "StationsPage"]) {
      expect(lazyNames, `${name} soll lazy bleiben`).toContain(name);
    }
  });

  it("sichert die Abspaltung mit einem Suspense-Rahmen ab", () => {
    expect(source).toContain("<Suspense fallback=");
  });
});
