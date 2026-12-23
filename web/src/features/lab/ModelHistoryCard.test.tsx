// @vitest-environment happy-dom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type {
  ForecastResponse,
  ModelHistoryCompareResponse,
  ModelHistoryPointsResponse,
  ModelHistoryResponse,
  Station,
} from "../../api/types";
import { AppProvider } from "../../state/AppContext";
import { ModelHistoryCard, type ModelHistoryCardProps } from "./ModelHistoryCard";

const originNeu = "2026-12-11T00:00:00Z";
const originAlt = "2026-12-06T00:00:00Z";

const stations: Station[] = [
  {
    station_id: "station-nord",
    city: "Frankfurt",
    name: "Test-Tankstelle Nord",
    price: 1.699,
    observed_at: null,
  },
];

const indexFixture: ModelHistoryResponse = {
  generated_at: "2026-12-12T08:00:00Z",
  models: [
    {
      model_id: "mid_neu",
      model_version: "harmonic_ar2-schema3",
      trained_at: "2026-12-10T08:00:00Z",
      origin: originNeu,
      legacy: false,
    },
    {
      model_id: "mid_alt",
      model_version: "harmonic_ar2-schema3",
      trained_at: "2026-12-05T08:00:00Z",
      origin: originAlt,
      legacy: false,
    },
  ],
  generations: [],
  error_code: null,
};

const forecastFixture: ForecastResponse = {
  origin: originNeu,
  model_id: "mid_neu",
  model_version: "harmonic_ar2-schema3",
  points: [{ timestamp: originNeu, q50: 1.7, q025: 1.6, q975: 1.8 }],
};

const compareFixture: ModelHistoryCompareResponse = {
  window: { from: originNeu, to: "2026-12-11T23:00:00Z", n: 24 },
  models: [
    { model_id: "mid_alt", mae_ct: 1.44, rmse_ct: 1.79, n: 24 },
    { model_id: "mid_neu", mae_ct: 1.23, rmse_ct: 1.67, n: 24 },
  ],
  delta: { mae_ct: -0.21, rmse_ct: -0.12 },
  actual_source: "series",
  error_code: null,
};

const pointsFixture: ModelHistoryPointsResponse = {
  model_id: "mid_alt",
  generation: "gen-1",
  points: [{ timestamp: originNeu, q50: 1.72, q025: 1.62, q975: 1.82 }],
  points_3d: [],
  points_7d: [],
  provenance: { origin: originAlt },
  error_code: null,
};

interface RouterOverrides {
  index?: ModelHistoryResponse;
  compare?: ModelHistoryCompareResponse;
  failIndex?: boolean;
}

let overrides: RouterOverrides = {};
let requests: string[] = [];
let root: Root;
let host: HTMLDivElement;

function route(path: string): Promise<unknown> {
  requests.push(path);
  if (path.startsWith("profiles")) return Promise.resolve({ profiles: [], active: "" });
  if (path.startsWith("model_history/compare")) {
    return Promise.resolve(overrides.compare ?? compareFixture);
  }
  if (path.startsWith("model_history/points")) return Promise.resolve(pointsFixture);
  if (path.startsWith("model_history")) {
    if (overrides.failIndex) return Promise.reject(new Error("netz weg"));
    return Promise.resolve(overrides.index ?? indexFixture);
  }
  return Promise.reject(new Error(`unerwarteter Pfad: ${path}`));
}

async function flush(rounds = 3) {
  await act(async () => {
    for (let round = 0; round < rounds; round += 1) {
      for (let i = 0; i < 8; i += 1) await Promise.resolve();
    }
  });
}

async function renderCard(
  props: Partial<ModelHistoryCardProps> = {},
  onComparisonChange = vi.fn(),
) {
  const base: ModelHistoryCardProps = {
    id: "lab-modelhistory",
    forecast: forecastFixture,
    stations,
    selectedStationId: "station-nord",
    fuel: "e10",
    city: "Frankfurt",
    load: true,
    horizonHours: 72,
    onComparisonChange,
    ...props,
  };
  await act(async () => {
    root.render(
      <AppProvider>
        <ModelHistoryCard {...base} />
      </AppProvider>,
    );
  });
  await flush();
  await flush();
  return onComparisonChange;
}

beforeEach(() => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT =
    true;
  localStorage.clear();
  overrides = {};
  requests = [];
  vi.spyOn(api, "get").mockImplementation((path: string) => route(path) as never);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.restoreAllMocks();
  delete (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean })
    .IS_REACT_ACT_ENVIRONMENT;
});

const text = () => host.textContent ?? "";

describe("Modellstand-Karte: Alt/Neu-Auswahl und Kennzahlen", () => {
  it("beschriftet beide Auswahlen sichtbar und nimmt als Alt-Default den jüngsten älteren Stand", async () => {
    await renderCard();
    const altLabel = host.querySelector('label[for="lab-modelhistory-alt"]');
    const neuLabel = host.querySelector('label[for="lab-modelhistory-neu"]');
    expect(altLabel?.textContent).toContain("Vergleichsmodell (alt)");
    expect(neuLabel?.textContent).toContain("Aktuelles Modell (neu)");

    const altSelect = host.querySelector<HTMLSelectElement>("#lab-modelhistory-alt");
    const neuSelect = host.querySelector<HTMLSelectElement>("#lab-modelhistory-neu");
    expect(altSelect?.value).toBe("mid_alt");
    expect(neuSelect?.value).toBe("mid_neu");
    // Optionstext: Datum · Uhrzeit · Format (Plan C1).
    const altOption = altSelect?.querySelector('option[value="mid_alt"]');
    expect(altOption?.textContent).toContain("harmonic_ar2-schema3");
    expect(altOption?.textContent).toContain("·");
    // N1: Die Karte behauptet keine Empfehlung.
    expect(text()).not.toMatch(/Empfehlung:|Jetzt tanken/);
    const live = host.querySelector('[aria-live="polite"]');
    expect(live?.getAttribute("aria-atomic")).toBe("true");
  });

  it("nennt den gerechneten Modellkern statt des festen Formatnamens", async () => {
    overrides.index = {
      ...indexFixture,
      models: (indexFixture.models ?? []).map((entry) => ({ ...entry, model_kind: "profile_ar2" })),
    };
    await renderCard();
    const option = host.querySelector('#lab-modelhistory-alt option[value="mid_alt"]');
    expect(option?.textContent).toContain("profile_ar2");
    expect(option?.textContent).not.toContain("harmonic_ar2");
  });

  it("formatiert ΔMAE/ΔRMSE über centsPerLiter und tarnt den Ton nach dem Vorzeichen", async () => {
    await renderCard();
    const result = host.querySelector(".lab-history-result");
    expect(result?.textContent).toContain("-0,21 ct/L");
    expect(result?.textContent).toContain("-0,12 ct/L");
    expect(result?.textContent).toContain("Gemeinsamer Zeitraum:");
    expect(result?.textContent).toContain("24 Punkte");
    // Negativ = Fehler kleiner = Verbesserung -> Ton "go", als Text lesbar.
    expect(result?.querySelectorAll(".badge-go").length).toBe(2);
    expect(result?.textContent).toContain("niedriger");
  });

  it("tarnt positive Deltas als risk und behält das Vorzeichen im Text", async () => {
    overrides = { compare: { ...compareFixture, delta: { mae_ct: 0.34, rmse_ct: 0.05 } } };
    await renderCard();
    const result = host.querySelector(".lab-history-result");
    expect(result?.textContent).toContain("0,34 ct/L");
    expect(result?.querySelectorAll(".badge-risk").length).toBe(2);
    expect(result?.textContent).toContain("höher");
  });

  it("holt den Vergleich im Chart-Horizont und reicht die Alt-Punkte weiter", async () => {
    const onComparisonChange = await renderCard();
    expect(
      requests.some(
        (path) =>
          path.includes("model_history/compare") &&
          path.includes("hours=72") &&
          path.includes("model_id_a=mid_alt") &&
          path.includes("model_id_b=mid_neu"),
      ),
    ).toBe(true);
    expect(requests.some((path) => path.startsWith("model_history/points"))).toBe(true);
    expect(onComparisonChange).toHaveBeenLastCalledWith(pointsFixture);
    // Zuerst ohne Alt-Auswahl: der Chart bekommt keine Kurve untergeschoben.
    expect(onComparisonChange).toHaveBeenCalledWith(null);
  });
});

describe("Modellstand-Karte: ehrliche Leerzustände (N5)", () => {
  it("nennt fehlende Historie ohne erfundene Verbesserung", async () => {
    overrides = {
      index: {
        generated_at: null,
        models: [],
        generations: [],
        error_code: "history_not_available",
      },
    };
    await renderCard();
    expect(text()).toContain("Noch keine Modellstände aufgezeichnet.");
    expect(text()).not.toMatch(/-?0[,.,]0+\s*ct\/L/);
  });

  it("nennt fehlenden Overlap statt einer geschätzten Zahl", async () => {
    overrides = {
      compare: {
        window: null,
        models: [],
        delta: { mae_ct: null, rmse_ct: null },
        error_code: "insufficient_overlap",
      },
    };
    await renderCard();
    expect(text()).toContain(
      "Kein gemeinsamer Zeitraum mit Ist-Preisen — ein Vergleich wäre geschätzt.",
    );
    expect(text()).not.toMatch(/-?0[,.,]0+\s*ct\/L/);
  });

  it("benennt einen Netzausfall als Lesefehler statt als leere Historie", async () => {
    overrides = { failIndex: true };
    await renderCard();
    expect(text()).toContain("Modellstände gerade nicht lesbar");
    expect(text()).toContain("backend_unavailable");
  });

  it("benennt Altbestand ohne Fit-ID (legacy) als fehlenden Vergleich", async () => {
    overrides = {
      index: {
        generated_at: null,
        models: [
          {
            model_id: null,
            model_version: null,
            trained_at: null,
            origin: originAlt,
            legacy: true,
          },
        ],
        generations: [],
        error_code: null,
      },
    };
    await renderCard({ forecast: { points: [] } });
    expect(text()).toContain("Altbestand ohne Fit-ID (vor 0.90.0)");
    expect(text()).not.toMatch(/Empfehlung:|Jetzt tanken/);
  });
});
