// @vitest-environment happy-dom
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { HealthResponse, Station } from "../../api/types";
import { AppProvider } from "../../state/AppContext";
import { TopBar, cityOptions } from "./TopBar";

function station(city: string, id: string): Station {
  return {
    station_id: id,
    city,
    name: `Station ${id}`,
    price: 1.7,
    observed_at: "2026-12-20T10:00:00Z",
    status: "open",
    fresh: true,
  };
}

function values(options: Array<{ value: string }>): string[] {
  return options.map((option) => option.value);
}

function renderSelect(props: {
  health: HealthResponse | null;
  stations?: Station[];
  stationCities?: string[];
  storedCity?: string;
}): HTMLDivElement {
  localStorage.clear();
  if (props.storedCity !== undefined) {
    localStorage.setItem("tankapp.v2.city", JSON.stringify(props.storedCity));
  }
  const host = document.createElement("div");
  host.innerHTML = renderToStaticMarkup(
    <AppProvider>
      <TopBar
        health={props.health}
        stations={props.stations}
        stationCities={props.stationCities}
        offline={false}
        refresh={() => undefined}
      />
    </AppProvider>,
  );
  return host;
}

describe("Stadtauswahl im Kopfbereich", () => {
  it("zeigt beide Städte, auch wenn die Stationsliste auf Frankfurt gefiltert ist", () => {
    // Regression: Mit gespeicherter Stadt holte die App nur
    // `stations?city=Frankfurt`. Das Dropdown leitete die Optionen aus den
    // gefilterten Zeilen ab — Gütersloh verschwand.
    const host = renderSelect({
      health: null,
      stationCities: ["Frankfurt", "Gütersloh"],
      stations: [station("Frankfurt", "s-1")],
      storedCity: "Frankfurt",
    });
    const options = Array.from(host.querySelectorAll("#city-select option")).map(
      (option) => option.textContent,
    );
    expect(options).toEqual(["Alle Städte", "Frankfurt", "Gütersloh"]);
  });

  it("lässt eine veraltete gespeicherte Stadt die Liste nicht auf eine Option schrumpfen", () => {
    const host = renderSelect({
      health: null,
      stationCities: ["Frankfurt", "Gütersloh"],
      stations: [station("Frankfurt", "s-1")],
      storedCity: "Stuttgart",
    });
    const options = Array.from(host.querySelectorAll("#city-select option")).map(
      (option) => option.getAttribute("value"),
    );
    // Die gespeicherte Stadt bleibt wählbar (sonst stünde das Select ohne
    // passende Option da), verdrängt aber keine echte Stadt.
    expect(options).toEqual(["", "Frankfurt", "Gütersloh", "Stuttgart"]);
  });

  it("bevorzugt city_options aus /health vor cities und gefilterten Zeilen", () => {
    expect(
      cityOptions(
        { city_options: [{ value: "Frankfurt", label: "Frankfurt" }] },
        ["Gütersloh"],
        [station("Gütersloh", "s-2")],
        "",
      ),
    ).toEqual([{ value: "Frankfurt", label: "Frankfurt" }]);
  });

  it("fällt auf die Zeilen zurück, wenn weder health noch cities Städte nennen", () => {
    expect(
      cityOptions(null, [], [station("Frankfurt", "s-1"), station("Frankfurt", "s-2")], ""),
    ).toEqual([{ value: "Frankfurt", label: "Frankfurt" }]);
  });

  it("trimmt Werte und dedupliziert nach value, auch bei leeren Einträgen", () => {
    expect(
      cityOptions(
        {
          city_options: [
            { value: " Frankfurt ", label: " Frankfurt " },
            { value: "Frankfurt", label: "Doppelt" },
            { value: "   ", label: "leer" },
          ],
        },
        undefined,
        undefined,
        "",
      ),
    ).toEqual([{ value: "Frankfurt", label: "Frankfurt" }]);
    expect(cityOptions(null, [" Frankfurt ", "", "Gütersloh"], undefined, "")).toEqual([
      { value: "Frankfurt", label: "Frankfurt" },
      { value: "Gütersloh", label: "Gütersloh" },
    ]);
  });

  it("verträgt fehlende oder fremde city_options ohne Absturz", () => {
    const broken = { city_options: [null, 7, "Frankfurt"] } as unknown as HealthResponse;
    expect(cityOptions(broken, ["Gütersloh"], undefined, "")).toEqual([
      { value: "Gütersloh", label: "Gütersloh" },
    ]);
  });
});
