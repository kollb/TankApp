// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { AdviceDiaryResponse } from "../../api/types";
import { DecisionLogTable } from "./DecisionLogTable";

const stamp = "2026-12-20T12:00:00Z";

let root: Root | null = null;
let host: HTMLDivElement | null = null;

beforeEach(() => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
});

afterEach(() => {
  if (root) act(() => root?.unmount());
  root = null;
  host?.remove();
  host = null;
  delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
});

describe("Prognose-Tagebuch-Zeitpunkte", () => {
  it("kennzeichnet mehrere Stations-/Vertragssnapshots desselben Zeitpunkts", async () => {
    const diary: AdviceDiaryResponse = {
      generated_at: stamp,
      count: 3,
      entries: [
        { snapshot_id: "a", emitted_at: stamp, action: "wait", outcome: "win", station_name: "Nord" },
        { snapshot_id: "b", emitted_at: stamp, action: "wait", outcome: "loss", station_name: "Süd" },
        { snapshot_id: "c", emitted_at: "2026-12-20T13:00:00Z", action: "wait", outcome: "win" },
      ],
    };
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root?.render(
      <DecisionLogTable diary={diary} outcome="" onOutcomeChange={() => undefined} />,
    ));

    const rows = host.querySelectorAll("tbody tr");
    expect(rows).toHaveLength(3);
    expect(rows[0].querySelector("td")?.textContent).toContain(
      "2 Stations-/Vertragssnapshots am selben Zeitpunkt",
    );
    expect(rows[1].querySelector("td")?.textContent).toContain(
      "2 Stations-/Vertragssnapshots am selben Zeitpunkt",
    );
    expect(rows[2].querySelector("td")?.textContent).not.toContain("Stations-/Vertragssnapshots");
  });
});
