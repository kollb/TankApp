/**
 * Persistierte Stations-Auswahl der Oberfläche — eine Quelle für alle Panels.
 *
 * `StationsPage` schreibt die im Atlas gewählte Station, `OverviewPage` die
 * aus der Top-Liste angetippte, und der Preisverlauf muss **dieselbe**
 * Station zeigen. Vorher las das Chart die Auswahl gar nicht und fiel still
 * auf `stations[0]` zurück — der Ist-Preis gehörte dann zu einer anderen
 * Säule als der angezeigte Stationsname.
 */
export const SELECTED_STATION_KEY = "tankapp.v2.stations.selected";

/** Gespeicherte Stations-ID, oder `""` (kein Storage / nichts gewählt). */
export function readSelectedStationId(storage?: Storage | null): string {
  try {
    const target = storage ?? (typeof localStorage === "undefined" ? null : localStorage);
    return target?.getItem(SELECTED_STATION_KEY)?.trim() ?? "";
  } catch {
    return "";
  }
}

/** Auswahl merken; ohne Storage bleibt sie sitzungsgebunden (kein Fehler). */
export function writeSelectedStationId(stationId: string, storage?: Storage | null): void {
  try {
    const target = storage ?? (typeof localStorage === "undefined" ? null : localStorage);
    target?.setItem(SELECTED_STATION_KEY, stationId);
  } catch {
    /* privater Modus: die Auswahl gilt nur für diese Ansicht */
  }
}
