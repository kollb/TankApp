import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ApiError, withQuery } from "../../api/client";
import type {
  ForecastResponse,
  ModelHistoryCompareResponse,
  ModelHistoryEntry,
  ModelHistoryPointsResponse,
  ModelHistoryResponse,
  Station,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, StatTile } from "../../components/ui/index";
import { centsPerLiter, countLabel, dateLabel, timeLabel } from "../../utils/format";
import { useLabResource } from "./useLabResource";

/**
 * Modellstand-Historie im Labor (Paket C, 0.90.0): Alt gegen Neu gegen Ist
 * auf demselben Zeitraum — reine Analyse, keine Empfehlung, keine
 * Gütefreigabe (N1). Die Ressource lädt spät (loadPlan), die Karte
 * reserviert ihren Platz (N4), alle Zahlen laufen über `utils/format` (N2),
 * Leerzustände sind benannt und keine erfundene „0 Verbesserung" (N5).
 */
export interface ModelHistoryCardProps {
  id: string;
  forecast: ForecastResponse | null;
  stations: Station[];
  selectedStationId: string;
  fuel: string;
  city: string;
  /** true, wenn die loadPlan-Stufe (Anker/Scroll) `modelhistory` freigibt. */
  load: boolean;
  /** Horizont des Prognose-Charts — das compare-Fenster folgt ihm. */
  horizonHours: 24 | 72 | 168;
  onComparisonChange: (comparison: ModelHistoryPointsResponse | null) => void;
}

const hasIndex = (value: ModelHistoryResponse) =>
  Array.isArray(value.models) && Array.isArray(value.generations);
const hasPoints = (value: ModelHistoryPointsResponse) => Array.isArray(value.points);
const hasCompare = (value: ModelHistoryCompareResponse) =>
  value != null && typeof value === "object" && "delta" in value;

function errorCode(error: unknown): string {
  if (error instanceof ApiError) return error.code ?? `http_${error.status || "error"}`;
  return "backend_unavailable";
}

function optionLabel(entry: ModelHistoryEntry): string {
  // `model_version` ist das Dateiformat der Prognose und trägt aus
  // historischen Gründen fest den Namen `harmonic_ar2-schema3`. Welcher
  // Modellkern gerechnet hat, sagt allein `model_kind`.
  return `${dateLabel(entry.trained_at)} · ${timeLabel(entry.origin)} · ${
    entry.model_kind ?? entry.model_version ?? "—"
  }`;
}

/** Ton der Δ-Kachel: negativ = Fehler kleiner = Verbesserung (go). */
function deltaToneOf(value: number | null): "go" | "risk" | "neutral" {
  if (value == null || !Number.isFinite(value) || value === 0) return "neutral";
  return value < 0 ? "go" : "risk";
}

function deltaBadgeOf(value: number | null): string | undefined {
  if (value == null || !Number.isFinite(value)) return undefined;
  if (value === 0) return "gleich";
  return value < 0 ? "niedriger" : "höher";
}

function isOlder(candidate: ModelHistoryEntry, than: ModelHistoryEntry): boolean {
  const left = Date.parse(candidate.origin);
  const right = Date.parse(than.origin);
  return Number.isFinite(left) && Number.isFinite(right) && left < right;
}

export function ModelHistoryCard({
  id,
  forecast,
  stations,
  selectedStationId,
  fuel,
  city,
  load,
  horizonHours,
  onComparisonChange,
}: ModelHistoryCardProps) {
  const { refreshKey, pollingInterval } = useAppContext();
  const [neuId, setNeuId] = useState<string | null>(null);
  const [altId, setAltId] = useState<string | null>(null);

  const indexPath = useMemo(
    () =>
      load && city && selectedStationId
        ? withQuery("model_history", { fuel, city, station_id: selectedStationId, limit: 12 })
        : null,
    [load, fuel, city, selectedStationId],
  );
  const indexResource = useLabResource<ModelHistoryResponse>(
    indexPath,
    String(refreshKey),
    pollingInterval,
    hasIndex,
  );

  const entries = useMemo(() => indexResource.data?.models ?? [], [indexResource.data]);
  const selectable = useMemo(
    () =>
      entries.filter((entry): entry is ModelHistoryEntry & { model_id: string } =>
        Boolean(entry.model_id),
      ),
    [entries],
  );

  // „Neu": der Fit der laufenden Prognose; fehlt er im Index, die erste
  // Zeile mit demselben Veröffentlichungs-Ursprung (Plan C1).
  const neuEntry = useMemo(() => {
    if (!forecast) return null;
    const forecastId = forecast.model_id;
    const byId =
      typeof forecastId === "string" && forecastId
        ? selectable.find((entry) => entry.model_id === forecastId)
        : undefined;
    if (byId) return byId;
    const origin = typeof forecast.origin === "string" ? forecast.origin : null;
    if (origin) return selectable.find((entry) => entry.origin === origin) ?? null;
    return null;
  }, [selectable, forecast]);

  const entryById = useMemo(() => {
    const map = new Map<string, ModelHistoryEntry>();
    for (const entry of selectable) map.set(entry.model_id, entry);
    return map;
  }, [selectable]);

  // Voreinstellungen: „Neu" = Prognosen-Fit, „Alt" = jüngster älterer
  // Modellstand. Eine Nutzer-Wahl bleibt erhalten, solange sie gültig ist.
  useEffect(() => {
    if (!neuEntry) {
      setNeuId(null);
      return;
    }
    setNeuId((previous) =>
      previous && entryById.has(previous) ? previous : neuEntry.model_id,
    );
  }, [neuEntry, entryById]);

  useEffect(() => {
    if (!neuId) {
      setAltId(null);
      return;
    }
    const neu = entryById.get(neuId) ?? null;
    setAltId((previous) => {
      if (previous && previous !== neuId && entryById.has(previous)) return previous;
      if (!neu) return null;
      const older = selectable
        .filter((entry) => entry.model_id !== neuId && isOlder(entry, neu))
        .sort((a, b) => Date.parse(b.origin) - Date.parse(a.origin));
      return older[0]?.model_id ?? null;
    });
  }, [neuId, selectable, entryById]);

  const comparePath =
    load && altId && neuId && altId !== neuId && city && selectedStationId
      ? withQuery("model_history/compare", {
          model_id_a: altId,
          model_id_b: neuId,
          city,
          station_id: selectedStationId,
          fuel,
          hours: horizonHours,
        })
      : null;
  const compareResource = useLabResource<ModelHistoryCompareResponse>(
    comparePath,
    String(refreshKey),
    pollingInterval,
    hasCompare,
  );

  const pointsPath =
    load && altId && city && selectedStationId
      ? withQuery("model_history/points", {
          model_id: altId,
          city,
          station_id: selectedStationId,
          fuel,
        })
      : null;
  const pointsResource = useLabResource<ModelHistoryPointsResponse>(
    pointsPath,
    String(refreshKey),
    pollingInterval,
    hasPoints,
  );

  // Die Chart-Kurve der Alt-Auswahl genau dann übergeben, wenn sich die
  // Auswahl ändert oder eine neue Antwort eintrifft — nie bei jedem Render.
  const onComparisonChangeRef = useRef(onComparisonChange);
  useEffect(() => {
    onComparisonChangeRef.current = onComparisonChange;
  });
  useEffect(() => {
    onComparisonChangeRef.current(altId ? pointsResource.data : null);
  }, [altId, pointsResource.data]);

  const stationName =
    stations.find((station) => station.station_id === selectedStationId)?.name ?? "";
  const indexError = indexResource.error;
  const index = indexResource.data;
  const compare = compareResource.data;
  const compareError = compareResource.error;
  const indexMissing = index == null && indexError == null && Boolean(indexPath);
  const legacyStand = Boolean(forecast) && !forecast?.model_id;
  // Ein Index ohne eine einzige Fit-ID ist reiner Altbestand — auch wenn die
  // laufende Prognose selbst eine Fit-ID hat (N5: benennen, nicht verkaufen).
  const legacyHistory = entries.length > 0 && selectable.length === 0;

  const altOptions = selectable.filter(
    (entry) => entry.model_id !== (neuId ?? "") || entry.model_id === altId,
  );
  const neuOptions = selectable.filter(
    (entry) => entry.model_id !== (altId ?? "") || entry.model_id === neuId,
  );

  const sharedWindow = compare?.window ?? null;
  const delta = compare?.delta ?? null;
  const compareCode = compare?.error_code ?? null;
  const showMetrics = Boolean(sharedWindow && delta && !compareCode);

  let resultBody: ReactNode;
  if (!altId) {
    resultBody = (
      <p className="muted-line lab-history-empty">
        {neuId
          ? "Noch kein älterer Modellstand — der Vergleich braucht zwei Stände."
          : "Alt/Neu-Vergleich braucht zwei Modellstände."}
      </p>
    );
  } else if (compareError && !compare) {
    resultBody = (
      <p className="feature-error">
        Vergleich gerade nicht lesbar — <code>{errorCode(compareError)}</code>.
      </p>
    );
  } else if (!compare) {
    resultBody = <p className="muted-line lab-history-empty">Vergleich wird gerechnet …</p>;
  } else if (compareCode === "insufficient_overlap") {
    resultBody = (
      <p className="muted-line lab-history-empty">
        Kein gemeinsamer Zeitraum mit Ist-Preisen — ein Vergleich wäre geschätzt.
      </p>
    );
  } else if (compareCode === "history_not_available") {
    resultBody = (
      <p className="muted-line lab-history-empty">Noch keine Modellstände aufgezeichnet.</p>
    );
  } else if (compareCode || !showMetrics) {
    resultBody = (
      <p className="muted-line lab-history-empty">
        Vergleich derzeit nicht möglich
        {compareCode ? (
          <>
            {" "}
            — <code>{compareCode}</code>
          </>
        ) : null}
        .
      </p>
    );
  } else {
    resultBody = (
      <>
        <div className="stat-row-inline">
          <StatTile
            label="ΔMAE (Neu − Alt)"
            value={centsPerLiter(delta?.mae_ct, 2)}
            delta={deltaBadgeOf(delta?.mae_ct ?? null)}
            deltaTone={deltaToneOf(delta?.mae_ct ?? null)}
            detail="Kleiner ist besser · nur gemeinsame Ist-Zeitstempel"
          />
          <StatTile
            label="ΔRMSE (Neu − Alt)"
            value={centsPerLiter(delta?.rmse_ct, 2)}
            delta={deltaBadgeOf(delta?.rmse_ct ?? null)}
            deltaTone={deltaToneOf(delta?.rmse_ct ?? null)}
            detail="Kleiner ist besser · gleicher Zeitraum"
          />
        </div>
        <p className="muted-line">
          Gemeinsamer Zeitraum: {timeLabel(sharedWindow?.from)} –{" "}
          {timeLabel(sharedWindow?.to)} · {countLabel(sharedWindow?.n)} Punkte
        </p>
      </>
    );
  }

  let body: ReactNode;
  if (indexError && !index) {
    body = (
      <p className="feature-error">
        Modellstände gerade nicht lesbar — <code>{errorCode(indexError)}</code>.
      </p>
    );
  } else if (!index) {
    body = (
      <p className="muted-line lab-history-empty">
        {indexMissing ? "Modellstände werden geladen …" : "Modellstände werden nachgeladen."}
      </p>
    );
  } else if (entries.length === 0) {
    body = (
      <p className="muted-line lab-history-empty">
        {index.error_code && index.error_code !== "history_not_available" ? (
          <>
            Modellstände nicht lesbar — <code>{index.error_code}</code>.
          </>
        ) : (
          "Noch keine Modellstände aufgezeichnet."
        )}
      </p>
    );
  } else if (!forecast) {
    body = <p className="muted-line lab-history-empty">Aktuelle Prognose wird geladen …</p>;
  } else if (!neuEntry || selectable.length === 0) {
    body = (
      <p className="muted-line lab-history-empty">
        {legacyStand || legacyHistory
          ? "Altbestand ohne Fit-ID (vor 0.90.0) — kein Alt/Neu-Vergleich möglich."
          : "Aktueller Modellstand ist noch nicht in der Historie — kein Vergleich möglich."}
      </p>
    );
  } else {
    body = (
      <>
        <div className="lab-history-selects">
          <label htmlFor={`${id}-alt`}>
            Vergleichsmodell (alt)
            <select
              id={`${id}-alt`}
              value={altId ?? ""}
              disabled={altOptions.length === 0}
              onChange={(event) => setAltId(event.target.value || null)}
            >
              {!altId && <option value="">—</option>}
              {altOptions.map((entry) => (
                <option key={entry.model_id} value={entry.model_id}>
                  {optionLabel(entry)}
                </option>
              ))}
            </select>
          </label>
          <label htmlFor={`${id}-neu`}>
            Aktuelles Modell (neu)
            <select
              id={`${id}-neu`}
              value={neuId ?? ""}
              disabled={neuOptions.length === 0}
              onChange={(event) => setNeuId(event.target.value || null)}
            >
              {!neuId && <option value="">—</option>}
              {neuOptions.map((entry) => (
                <option key={entry.model_id} value={entry.model_id}>
                  {optionLabel(entry)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <div aria-live="polite" aria-atomic="true" className="lab-history-result">
          {resultBody}
        </div>
      </>
    );
  }

  return (
    <M3Card
      id={id}
      eyebrow="Modellstand"
      title="Alt gegen Neu gegen Ist"
      subtitle={stationName || "\u00A0"}
      className="lab-modelhistory-card"
    >
      {body}
    </M3Card>
  );
}
