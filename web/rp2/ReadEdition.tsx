import {
  Component,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import { Fuel, RefreshCw } from "lucide-react";
import type { ApexMarkers, ApexOptions } from "apexcharts";
import {
  ageLabel,
  applyAppTheme,
  clockLabel,
  countLabel,
  euroPerLiter,
} from "../src/utils/format";
import {
  freshnessOf,
  hourLabel,
  priceChartModel,
  priceChartPointerIndex,
  priceChartScaleTickIndex,
  priceChartTickLabels,
  priceChartTooltipLabels,
  priceChartYBounds,
  splitStations,
  validityReasonLabel,
  validityReasonsOf,
  type Freshness,
} from "../src/rp2/readModel";
import { BottomSheet } from "../src/components/BottomSheet";
import { ApexChart } from "../src/components/charts";
import { compressNight, expandNight } from "../src/components/charts/nightCompression";

// Deliberately a separate contract: no NAS decision hooks, writes or service
// worker. A Pi tab stays pi-v1 even after the NAS becomes ready again.
type Station = {
  station_id: string;
  name: string;
  price: number | null;
  status: string;
  fresh: boolean;
  observed_at: string | null;
  maps_url: string | null;
  age_minutes?: number | null;
  last_seen_ts?: string | null;
  freshness?: Freshness;
  rank_group?: "fresh" | "older_closed";
};
type Health = {
  nas: {
    online: boolean;
    configured?: boolean;
    base_url?: string;
    state: string;
  };
  city_options: { value: string; label: string }[];
  prices: { fetched_at: string | null };
};
type Forecast = {
  station_id: string;
  name: string;
  valid_for_display: boolean;
  validity?: string;
  validity_reasons?: string[];
  points: { timestamp: string; q025?: number; q50?: number; q975?: number }[];
};
type SeriesPoint = { value: number | null; at: string | null; timestamp?: string };
type SeriesHour = {
  hour: string;
  date?: string;
  /** Absoluter Zellenbeginn; bei der doppelten DST-Stunde mit Offset eindeutig. */
  start?: string | null;
  value: number | null;
  at?: string | null;
};
export type Series = {
  /** Ortsdatum des Fensterendes — ältere Zellen tragen ein eigenes `date`. */
  day?: string;
  window?: { from: string; to: string };
  /** Rollende letzte 24 Stunden: 25 Ortszeit-Stunden, Lücken bleiben null. */
  hours: SeriesHour[];
  day_min?: SeriesPoint | null;
  day_max?: SeriesPoint | null;
  last_reported_price?: (SeriesPoint & { age_minutes?: number | null }) | null;
};
type FuelType = "e10" | "e5" | "diesel";
const card = "rounded-2xl border border-slate-800 bg-slate-900 p-5";
const button =
  "rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm";
const FRESHNESS_DOT: Record<Freshness, string> = {
  fresh: "bg-emerald-400",
  amber: "bg-amber-400",
  older: "bg-slate-500",
};
const FRESHNESS_WORD: Record<Freshness, string> = {
  fresh: "frisch",
  amber: "alternd",
  older: "veraltet",
};
function saved<T>(key: string, fallback: T): T {
  try {
    return (
      JSON.parse(localStorage.getItem(`tankapp.${key}`) ?? "null") ?? fallback
    );
  } catch {
    return fallback;
  }
}
export async function piGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(`/api/v1/${path}`, {
    headers: { "X-TankApp-UI": "pi-v1" },
    cache: "no-store",
    signal,
  });
  if (!response.ok)
    throw new Error("Lokale Daten sind gerade nicht erreichbar.");
  return response.json();
}
export function ReadEdition() {
  const [fuel, setFuel] = useState<FuelType>(() => {
    const value = saved<string>("fuel", "e10");
    return value === "e5" || value === "diesel" ? value : "e10";
  });
  const [city, setCity] = useState(() => saved("city", ""));
  const [tab, setTab] = useState("Übersicht");
  const [health, setHealth] = useState<Health | null>(null);
  const [stations, setStations] = useState<Station[]>([]);
  const [forecasts, setForecasts] = useState<Forecast[]>([]);
  const [forecastAt, setForecastAt] = useState<string | null>(null);
  const [selected, setSelected] = useState<Station | null>(null);
  const [series, setSeries] = useState<Series | null>(null);
  const [detailError, setDetailError] = useState(false);
  // Streifen für die Übersicht — gleiche Datenquelle wie das Detail-Sheet
  // (`/api/v1/series`), nur eben für die günstigste Station (die Auswahl
  // in der Stationen-Ansicht beeinflusst diesen Streifen nicht).
  const [overview, setOverview] = useState<{
    key: string;
    data: Series | null;
    error: boolean;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cacheError, setCacheError] = useState(false);
  const [forecastNote, setForecastNote] = useState<string | null>(null);
  const [pending, setPending] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [now, setNow] = useState(Date.now);
  const [switching, setSwitching] = useState(false);
  const [light, setLight] = useState(false);
  useEffect(() => {
    applyAppTheme(light ? "light" : "dark");
  }, [light]);
  useEffect(() => {
    const controller = new AbortController();
    setPending(true);
    setStations([]);
    setForecasts([]);
    setSelected(null);
    async function load() {
      const query = new URLSearchParams({ fuel, city });
      try {
        const [h, s, f] = await Promise.all([
          piGet<Health>("health", controller.signal),
          piGet<{ stations: Station[] }>(
            `stations?${query}`,
            controller.signal,
          ),
          piGet<{ forecasts: Forecast[]; generated_at: string | null; available?: boolean; error?: string }>(
            `forecasts?${query}`,
            controller.signal,
          ).catch(() => null),
        ]);
        if (controller.signal.aborted) return;
        setHealth(h);
        setStations(s.stations);
        setForecasts(f?.forecasts ?? []);
        setForecastAt(f?.generated_at ?? null);
        const unavailable = f === null || f.available === false;
        setCacheError(unavailable);
        setForecastNote(unavailable ? (f?.error ?? null) : null);
        setError(null);
      } catch {
        if (!controller.signal.aborted)
          setError(
            "Lokale Daten sind gerade nicht erreichbar — Neu laden versucht es erneut.",
          );
      } finally {
        if (!controller.signal.aborted) {
          setPending(false);
          setNow(Date.now());
        }
      }
    }
    void load();
    const timer = globalThis.setInterval(() => void load(), 30000);
    return () => {
      controller.abort();
      globalThis.clearInterval(timer);
    };
  }, [fuel, city, refresh]);
  useEffect(() => {
    setSeries(null);
    setDetailError(false);
    if (!selected) return;
    const controller = new AbortController();
    void piGet<Series>(
      `series?${new URLSearchParams({ station: selected.station_id, fuel })}`,
      controller.signal,
    )
      .then(setSeries)
      .catch(() => {
        if (!controller.signal.aborted) setDetailError(true);
      });
    return () => controller.abort();
  }, [selected, fuel]);
  async function switchToNas() {
    setSwitching(true);
    try {
      const result = await piGet<{ online: boolean; hint?: string }>(
        "nas-check",
      );
      if (!result.online) {
        setError(
          result.hint ?? "NAS nicht bereit — der Lesemodus bleibt aktiv.",
        );
        return;
      }
      // Die Vollversion liest denselben Stand aus ihrem eigenen Namespace
      // (`tankapp.v2.*`, AppContext) — nicht aus den Pi-Schlüsseln
      // (`tankapp.fuel`/`tankapp.city` mit Set-Key-Semantik). Also dort
      // sichern, wo die Vollversion tatsächlich liest — mit deren Wert-
      // Semantik: Fuel ist deckungsgleich (e10/e5/diesel), bei `city`
      // speichert die Vollversion den sichtbaren Stadtnamen (so filtert die
      // NAS-Stationsliste), nicht den RP2-Set-Key.
      // Die Tankmenge hat in der Vollversion bewusst keinen Consumer
      // (Mengen kommen aus dem Profil) — es wird dafür kein Schein-Key
      // geschrieben.
      localStorage.setItem("tankapp.v2.fuel", JSON.stringify(fuel));
      localStorage.setItem(
        "tankapp.v2.city",
        JSON.stringify(
          health?.city_options.find((c) => c.value === city)?.label ?? city,
        ),
      );
      window.location.assign("/");
    } catch {
      setError(
        "Ansichtswechsel nicht möglich — NAS-Prüfung oder lokale Sicherung fehlgeschlagen.",
      );
    } finally {
      setSwitching(false);
    }
  }
  const { fresh: freshStations, olderClosed } = splitStations(stations);
  const open = stations.filter((s) => s.status === "open" && s.price !== null);
  const cheapest =
    freshStations[0] ??
    [...open].sort((a, b) => a.price! - b.price!)[0];
  const cheapestIsFresh = Boolean(
    cheapest && freshStations.some((s) => s.station_id === cheapest.station_id),
  );
  const freshPrices = freshStations.length;
  const ready = health?.nas.online;
  const configured = health?.nas.configured ?? Boolean(health?.nas.base_url);
  // A2: Kleiner 24-h-Preisgraph auf der Übersicht — immer die günstigste
  // frische Station, unabhängig davon, welche Station in der Stationen-Ansicht
  // gewählt ist; gleiche Endpunkt-Datenbasis wie das Detail-Sheet. Neu
  // geholt, sobald neue Puffermeldungen da sind (`prices.fetched_at`), nicht
  // nur bei Klick.
  const graphStation = tab === "Übersicht" ? cheapest : null;
  const graphStationId = graphStation?.station_id ?? null;
  const graphKey = graphStationId ? `${graphStationId}|${fuel}` : null;
  const pricesFetchedAt = health?.prices.fetched_at ?? null;
  useEffect(() => {
    if (!graphStationId) {
      setOverview(null);
      return;
    }
    const key = `${graphStationId}|${fuel}`;
    const controller = new AbortController();
    let stale = false;
    void piGet<Series>(
      `series?${new URLSearchParams({ station: graphStationId, fuel })}`,
      controller.signal,
    )
      .then((data) => {
        if (!stale) setOverview({ key, data, error: false });
      })
      .catch(() => {
        if (stale) return;
        setOverview((prev) =>
          prev && prev.key === key && prev.data
            ? { ...prev, error: true }
            : { key, data: null, error: true },
        );
      });
    return () => {
      stale = true;
      controller.abort();
    };
  }, [graphStationId, fuel, pricesFetchedAt, refresh]);
  const graphView = graphKey && overview?.key === graphKey ? overview : null;
  const graphLoading = Boolean(graphKey) && overview?.key !== graphKey;
  // A4: Ein Sammelhinweis für alles, was nicht anzeigbar ist — nur gültige
  // Modellstände werden einzeln (und dort eingeklappt) aufgeführt.
  const invalidForecasts = forecasts.filter((f) => !f.valid_for_display);
  const validForecasts = forecasts.filter((f) => f.valid_for_display);
  const forecastReasons = validityReasonsOf(invalidForecasts);
  return (
    <div className="mx-auto min-h-screen max-w-5xl px-4 pb-24">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 py-4">
        <a
          href="/?fallback=1"
          className="tap-44 flex items-center gap-2 text-xl font-black"
        >
          <Fuel className="text-emerald-400" />
          TankApp
        </a>
        <span className="rounded-full bg-slate-800 px-3 py-2 text-xs">
          Lesemodus · RP2
        </span>
        <button
          id="nas-pill"
          className={button}
          onClick={() => void switchToNas()}
          disabled={switching}
        >
          <span id="nas-text">
            {ready ? "NAS bereit — Vollversion öffnen" : "NAS prüfen"}
          </span>
        </button>
      </header>
      {/*
        Ein einziger Kopfhinweis statt dreier Stellen: NAS-Verbindung,
        Preisstand und Alter der letzten Meldung stehen gebündelt hier. Der
        strenge Satz „Nur Preisvergleich — keine Empfehlung“ bleibt die
        Überschrift der Preisbereich-Karte darunter.
      */}
      <p
        role="status"
        className="my-3 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs"
      >
        <strong className="font-semibold">
          {!health
            ? "NAS-Status wird geladen"
            : ready
              ? "Vollversion verfügbar"
              : configured
                ? "NAS nicht erreichbar"
                : "NAS nicht konfiguriert"}
        </strong>
        <span className="text-amber-200/80">
          {ready
            ? "Lesemodus bleibt bis zum Ansichtswechsel."
            : "Anzeige aus lokalem Puffer — keine Bewertung."}
        </span>
        <span className="text-amber-200/80">
          {health?.prices.fetched_at
            ? `Preisstand ${ageLabel(health.prices.fetched_at, now)}`
            : health
              ? "Kein Preisstand gemeldet"
              : "Preisstand —"}
        </span>
      </p>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <label className="min-w-0 text-sm">
          Stadt{" "}
          <select
            id="city"
            value={city}
            onChange={(e) => setCity(e.target.value)}
            className="max-w-full rounded-lg bg-slate-800 p-2"
          >
            <option value="">Alle Städte</option>
            {health?.city_options.map((c) => (
              <option key={c.value} value={c.value}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
        <div
          id="fuel-tabs"
          role="group"
          aria-label="Kraftstoff"
          className="flex gap-1"
        >
          {(["e10", "e5", "diesel"] as const).map((f) => (
            <button
              key={f}
              data-fuel={f}
              aria-pressed={f === fuel}
              className={`${button} ${f === fuel ? "text-emerald-400" : ""}`}
              onClick={() => setFuel(f)}
            >
              {f === "diesel" ? "Diesel" : f.toUpperCase()}
            </button>
          ))}
        </div>
        <button
          id="refresh-btn"
          aria-label="Neu laden"
          className={button}
          onClick={() => setRefresh((n) => n + 1)}
          disabled={pending}
        >
          <RefreshCw size={18} />
        </button>
      </div>
      {error && (
        <p
          role="alert"
          className="mb-4 rounded-lg border border-amber-500/40 p-3"
        >
          {error}
        </p>
      )}
      <nav aria-label="Lesemodus" className="mb-4 flex gap-2">
        {["Übersicht", "Stationen", "Mehr"].map((t) => (
          <button
            key={t}
            className={button}
            aria-current={tab === t ? "page" : undefined}
            onClick={() => setTab(t)}
          >
            {t}
          </button>
        ))}
      </nav>
      {tab === "Übersicht" && (
        <>
          {/* R3 (0.90.0): Preisstand wird angesagt — Preisbereich als
              Live-Region, atomar. `role="status"` am Kopf bleibt bestehen. */}
          <section
            className={`${card} shadow-lg`}
            aria-busy={pending}
            aria-live="polite"
            aria-atomic="true"
          >
            {/* Der strenge Satz bleibt die Überschrift dieses Bereichs; der
                Kopf darüber bündelt nur Verbindung, Preisstand und Alter. */}
            <h1 id="answer-title" className="text-xl font-black">
              Nur Preisvergleich — keine Empfehlung
            </h1>
            <p className="mt-3 text-3xl font-bold">
              {cheapest
                ? euroPerLiter(cheapest.price!)
                : pending
                  ? "Preise werden geladen …"
                  : "Kein offener Preis"}
            </p>
            <p className="mt-2">
              {cheapest?.name ??
                "Mit der nächsten offenen Preismeldung füllt sich der Vergleich."}
            </p>
            {/* Ein Hinweis, drei Fakten: Alter der Meldung, ob sie als frisch
                gilt und dass daraus keine Freigabe folgt. Vorher standen hier
                zwei Absätze mit derselben Aussage. */}
            <p className="mt-3 text-sm text-amber-400">
              {cheapest
                ? `${
                    cheapestIsFresh ? "Frische Preismeldung" : "Kein frischer Preis — letzte Meldung"
                  } ${ageLabel(cheapest.last_seen_ts ?? cheapest.observed_at, now)} · keine Freigabe`
                : "Ohne Preismeldung keine Freigabe."}
            </p>
            <p className="mt-1 text-xs text-slate-400">
              Tank- und Warteentscheidungen nur in der Vollversion (geprüfte
              NAS-Entscheidung + Profil).
            </p>
          </section>
          <dl className={`${card} mt-4 grid gap-4 sm:grid-cols-3`}>
            <div>
              <dt className="text-slate-400">Jetzt hier</dt>
              <dd>{cheapest ? euroPerLiter(cheapest.price!) : "—"}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Frische Preise</dt>
              <dd>{countLabel(freshPrices)}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Tank reicht?</dt>
              <dd>Profilprüfung nur in der Vollversion</dd>
            </div>
          </dl>
          {/* A2: Kompakter 24-h-Ist-Graph aus dem lokalen Puffer — gemeldete
              Preise, keine Bewertung; Lücken bleiben Lücken. Der Graph ist
              reine Anzeige und blockiert weder Klick noch Detail-Weg. */}
          <section className={`${card} mt-4`} aria-busy={graphLoading || pending}>
            <h2 className="text-sm font-semibold text-slate-400">
              Letzte 24 Stunden (lokaler Puffer)
            </h2>
            {graphLoading || pending ? (
              <p className="mt-2 text-sm text-slate-400">
                Verlauf wird geladen …
              </p>
            ) : graphView?.error && !graphView.data ? (
              <p role="alert" className="mt-2 text-sm">
                Verlauf gerade nicht erreichbar.
              </p>
            ) : graphView?.data ? (
              <>
                <p className="mt-1 text-xs text-slate-400">
                  Gemeldete Preise, keine Bewertung · {graphStation?.name}
                </p>
                <PriceSparkline series={graphView.data} />
              </>
            ) : error ? (
              <p className="mt-2 text-sm text-slate-400">
                Verlauf gerade nicht erreichbar.
              </p>
            ) : (
              <p className="mt-2 text-sm text-slate-400">
                Keine offene Meldung — kein Verlauf.
              </p>
            )}
          </section>
          {cheapest && (
            <button
              className={`${button} mt-4`}
              onClick={() => setSelected(cheapest)}
            >
              Heute im Blick — Details
            </button>
          )}
        </>
      )}
      {tab === "Stationen" && (
        <section className={card}>
          <h1 className="text-xl font-bold">Stationen</h1>
          <p className="my-3 text-sm text-slate-400">
            {countLabel(freshPrices)} frisch · {countLabel(stations.length)}{" "}
            insgesamt · gemeldete Preise, kein Umwegurteil
          </p>
          {!stations.length && <p>Noch keine Preise in dieser Auswahl.</p>}
          {freshStations.length > 0 && (
            <>
              <h2 className="mb-2 text-sm font-semibold text-emerald-400">
                Frische Meldungen ({countLabel(freshStations.length)})
              </h2>
              {/* R3: Die Preisliste sagt Aktualisierungen an (atomar). */}
              <ul className="divide-y divide-slate-800" aria-live="polite" aria-atomic="true">
                {freshStations.map((s) => (
                  <StationRow
                    key={s.station_id}
                    station={s}
                    now={now}
                    onSelect={setSelected}
                  />
                ))}
              </ul>
            </>
          )}
          {freshStations.length === 0 && stations.length > 0 && (
            <p className="mb-3 text-sm text-amber-400">
              Kein frischer Preis — nichts davon ist jünger als 30 Minuten.
            </p>
          )}
          {olderClosed.length > 0 && (
            <details className="mt-2 rounded-xl border border-slate-800 p-3">
              <summary className="cursor-pointer select-none text-sm font-semibold text-slate-400">
                Ältere / geschlossene Meldungen (
                {countLabel(olderClosed.length)})
              </summary>
              <p className="mt-2 text-xs text-slate-500">
                Keine davon ist ein aktuelles Angebot — die Meldungen sind
                älter als 30 Minuten, geschlossen oder ohne Kraftstoffpreis.
              </p>
              <ul className="mt-2 divide-y divide-slate-800">
                {olderClosed.map((s) => (
                  <StationRow
                    key={s.station_id}
                    station={s}
                    now={now}
                    onSelect={setSelected}
                  />
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
      {tab === "Mehr" && (
        <section className={`${card} space-y-4`}>
          <h1 className="text-xl font-bold">
            Mehr — Modellstand und Darstellung
          </h1>
          <button
            className={button}
            aria-pressed={light}
            onClick={() => setLight((v) => !v)}
          >
            Helle Darstellung
          </button>
          <h2 className="font-bold">
            Letzter Modellstand — seither keine neue Berechnung.
          </h2>
          <p className="text-sm text-slate-400">
            {forecastAt
              ? ageLabel(forecastAt, now)
              : "Kein Modellstand verfügbar"}
            . Beschreibende Quantile, keine Tankempfehlung und keine erwartete
            Nettoersparnis.
          </p>
          {cacheError && (
            <p>
              {forecastNote ??
                "Kein Prognose-Cache verfügbar — nach einem Neustart füllt sich der RAM-Puffer mit dem nächsten Abruf (alle 5 Minuten)."}
            </p>
          )}
          {forecasts.length === 0 && !cacheError && (
            <p className="text-sm text-slate-400">
              Keine Stationsprognosen in dieser Auswahl.
            </p>
          )}
          {/* A4: Statt pro Station denselben Warnblock — einmaliger
              Sammelhinweis mit den Gründen, nur gültige Modellstände
              einzeln und dort eingeklappt. */}
          {invalidForecasts.length > 0 && (
            <div className="rounded-xl border border-slate-700 p-3">
              <p className="text-sm font-semibold text-amber-400">
                Kein anzeigbarer Modellstand (
                {countLabel(invalidForecasts.length)}{" "}
                {invalidForecasts.length === 1 ? "Station" : "Stationen"})
              </p>
              <p className="mt-1 text-sm text-slate-400">
                Modellstand nicht für die Anzeige freigegeben — keine Kurve
                angezeigt.
              </p>
              {forecastReasons.length > 0 && (
                <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-400">
                  {forecastReasons.map((reason) => (
                    <li key={reason}>{validityReasonLabel(reason)}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {validForecasts.map((f) => (
            <details
              key={f.station_id}
              className="rounded-xl border border-slate-700 p-3"
            >
              <summary className="cursor-pointer select-none font-bold">
                {f.name}
              </summary>
              <div
                className="mt-1 overflow-x-auto"
                role="region"
                aria-label={`Modellstand ${f.name}`}
                tabIndex={0}
              >
                <table className="w-full text-left text-sm">
                  <caption className="text-left">
                    Preisband des gespeicherten Modells
                  </caption>
                  <thead>
                    <tr>
                      <th>Zeit</th>
                      <th>Unteres Quantil</th>
                      <th>Median</th>
                      <th>Oberes Quantil</th>
                    </tr>
                  </thead>
                  <tbody>
                    {f.points.map((p, i) => (
                      <tr key={i}>
                        <td>{clockLabel(p.timestamp)}</td>
                        <td>{p.q025 == null ? "—" : euroPerLiter(p.q025)}</td>
                        <td>{p.q50 == null ? "—" : euroPerLiter(p.q50)}</td>
                        <td>{p.q975 == null ? "—" : euroPerLiter(p.q975)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          ))}
        </section>
      )}
      <footer className="mt-6 text-xs leading-relaxed text-slate-400">
        Quelle: Tankerkönig · Lokaler Collector-Puffer. Es wird weitergesammelt
        — der Collector schreibt auch jetzt in den Puffer.
      </footer>
      <BottomSheet
        open={selected !== null}
        title={selected?.name ?? "Stationsdetails"}
        onClose={() => setSelected(null)}
      >
        <p className="mb-3 text-sm text-slate-400">
          Letzte 24 Stunden aus dem lokalen Puffer — fehlende Meldungen
          bleiben leer.
        </p>
        {detailError ? (
          <p role="alert">Verlauf gerade nicht erreichbar.</p>
        ) : !series ? (
          <p>Verlauf wird geladen …</p>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
              {series.hours.map((h, index) => (
                <div
                  key={`${h.start ?? `${h.date ?? ""} ${h.hour}`} ${index}`}
                  className="rounded-lg bg-slate-800 p-2"
                >
                  <span className="text-xs text-slate-400">
                    {hourLabel(h.hour, h.date, series.day)}
                  </span>
                  <p className="text-sm">
                    {h.value == null ? "—" : euroPerLiter(h.value)}
                  </p>
                </div>
              ))}
            </div>
            <dl className="mt-3 grid grid-cols-1 gap-2 text-sm sm:grid-cols-3">
              <div className="rounded-lg border border-slate-800 p-2">
                <dt className="text-slate-400">Tief (24 h)</dt>
                <dd>
                  {series.day_min
                    ? `${euroPerLiter(series.day_min.value ?? 0)}${
                        series.day_min.at ? ` · ${series.day_min.at} Uhr` : ""
                      }`
                    : "—"}
                </dd>
              </div>
              <div className="rounded-lg border border-slate-800 p-2">
                <dt className="text-slate-400">Hoch (24 h)</dt>
                <dd>
                  {series.day_max
                    ? `${euroPerLiter(series.day_max.value ?? 0)}${
                        series.day_max.at ? ` · ${series.day_max.at} Uhr` : ""
                      }`
                    : "—"}
                </dd>
              </div>
              <div className="rounded-lg border border-slate-800 p-2">
                <dt className="text-slate-400">Letzte Meldung</dt>
                <dd>
                  {series.last_reported_price
                    ? `${euroPerLiter(series.last_reported_price.value ?? 0)} · ${ageLabel(
                        series.last_reported_price.timestamp,
                        now,
                      )}`
                    : "—"}
                </dd>
              </div>
            </dl>
          </>
        )}
        {selected?.maps_url && /^https:\/\//.test(selected.maps_url) && (
          <a
            className={`${button} mt-4 inline-block`}
            href={selected.maps_url}
            target="_blank"
            rel="noopener noreferrer"
          >
            Route
          </a>
        )}
      </BottomSheet>
    </div>
  );
}
function StationRow({
  station,
  now,
  onSelect,
}: {
  station: Station;
  now: number;
  onSelect: (station: Station) => void;
}) {
  const freshness = freshnessOf(station);
  const open = station.status === "open" && station.price !== null;
  return (
    <li className="py-3">
      <button
        className="flex w-full items-center justify-between gap-3 text-left"
        onClick={() => onSelect(station)}
      >
        <span className="flex min-w-0 items-center gap-2">
          <span
            aria-hidden="true"
            className={`h-2 w-2 shrink-0 rounded-full ${FRESHNESS_DOT[freshness]}`}
          />
          <span className="min-w-0 break-words">{station.name}</span>
        </span>
        <strong className="shrink-0">
          {open ? euroPerLiter(station.price!) : "Kein offener Preis"}
        </strong>
      </button>
      <p className="mt-1 text-xs text-slate-400">
        {open ? "Als geöffnet gemeldet" : "Nicht als geöffnet gemeldet"} ·{" "}
        {FRESHNESS_WORD[freshness]} · {ageLabel(station.last_seen_ts ?? station.observed_at, now)}
      </p>
    </li>
  );
}
/**
 * Kompakte Step-Line der letzten 24 Stunden (lokaler Puffer): eine waagerechte
 * Linie je Stundenzelle, Sprünge an den Zellengrenzen. Zellen ohne Meldung
 * bleiben null, sodass ApexCharts sie als Lücke rendert. Reine Anzeige;
 * Index und Detail bleiben davon unabhängig.
 */
const GRAPH_ARIA_LABEL =
  "Gemeldete Preise der letzten 24 Stunden; Stunden ohne Meldung bleiben Lücke";

export class PriceChartBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) {
      return (
        <div
          className="mt-2 flex h-[205px] items-center justify-center text-sm text-slate-400"
          role="img"
          aria-label={GRAPH_ARIA_LABEL}
        >
          Preisverlauf gerade nicht darstellbar.
        </div>
      );
    }
    return this.props.children;
  }
}

export function PriceSparkline({ series }: { series: Series }) {
  const hours = series.hours;
  const chartFrame = useRef<HTMLDivElement>(null);
  const hoverIndex = useRef(-1);
  const [pointerTooltip, setPointerTooltip] = useState<{
    index: number;
    alignLeft: boolean;
  } | null>(null);
  const [tickInterval, setTickInterval] = useState(3);
  const [compactTicks, setCompactTicks] = useState(false);
  const [shortTicks, setShortTicks] = useState(false);
  const [tickFontSize, setTickFontSize] = useState(12);
  const tooltipLabels = useMemo(
    () => priceChartTooltipLabels(hours, series.day),
    [hours, series.day],
  );
  const tickLabels = useMemo(
    () => priceChartTickLabels(hours, series.day, tickInterval, !compactTicks, shortTicks),
    [hours, series.day, tickInterval, compactTicks, shortTicks],
  );
  const chartModel = useMemo(
    () => priceChartModel(hours, series.window, series.day),
    [hours, series.window, series.day],
  );
  const { start, end, points: realChartPoints, hasDrawableData, hasError } = chartModel;
  // Wie in der NAS-GUI: 00–06 Uhr Berliner Ortszeit beanspruchen auf der
  // Anzeigeachse nur 30 Minuten. Punkte, Achsengrenzen und Zeigerindizes
  // laufen auf dieser komprimierten Skala; Datenwerte, Detailraster und
  // Tooltip-Zeiten bleiben reale Ortszeiten (reine Anzeige).
  const chartPoints = useMemo(
    () => realChartPoints.map((point) => ({ ...point, x: compressNight(point.x) })),
    [realChartPoints],
  );
  const displayStart = start === undefined ? undefined : compressNight(start);
  const displayEnd = end === undefined ? undefined : compressNight(end);
  const hasSinglePoint = hasDrawableData && chartPoints.length === 1;
  const pointTimes = useMemo(
    () => hasDrawableData ? chartPoints.map((point) => point.x) : [],
    [chartPoints, hasDrawableData],
  );
  const yBounds = useMemo(
    () => priceChartYBounds(hours.map((h) => h.value)),
    [hours],
  );
  const chartSeries = useMemo(
    () => [{ name: "Gemeldeter Preis", data: hasDrawableData ? chartPoints : [] }],
    [chartPoints, hasDrawableData],
  );
  const isolatedMarkers = useMemo<NonNullable<ApexMarkers["discrete"]>>(() => {
    const reported = (value: number | null | undefined) =>
      typeof value === "number" && Number.isFinite(value);
    return hours.flatMap((hour, index) => {
      const isolated = reported(hour.value) &&
        (index === 0 || !reported(hours[index - 1].value)) &&
        (index === hours.length - 1 || !reported(hours[index + 1].value));
      return isolated
        ? [{ seriesIndex: 0, dataPointIndex: index, size: 3, fillColor: "#4ADE80", strokeColor: "#4ADE80" }]
        : [];
    });
  }, [hours]);

  useEffect(() => {
    hoverIndex.current = -1;
    setPointerTooltip(null);
  }, [hours]);

  useEffect(() => {
    const frame = chartFrame.current;
    if (!frame) return;
    const updateTickDensity = () => {
      // Die Intervalle bleiben bei 2–3 Stunden. Erst die Labelform wird
      // responsiv: lange Datumswerte erst ab genug Platz, HHh auf schmalen
      // Displays; der Tooltip behält stets volles Datum und Uhrzeit.
      if (frame.clientWidth > 0) {
        const width = frame.clientWidth;
        setCompactTicks(width < 900);
        setShortTicks(width < 480);
        setTickFontSize(width < 240 ? 8 : width < 480 ? 10 : 12);
        setTickInterval(width >= 340 && width < 480 ? 2 : 3);
      }
    };
    updateTickDensity();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(updateTickDensity);
    observer.observe(frame);
    return () => observer.disconnect();
  }, []);

  // ApexCharts sucht bei einer Zeitachse sonst den nächsten *gültigen*
  // Punkt und kann bei führenden Nullzellen sogar ganz ohne Tooltip bleiben.
  // Die Capture-Phase kennt die tatsächliche Zelle; die eigene Pointer-Anzeige
  // darunter nennt auch „Keine Meldung“. Tastatur-Navigation nutzt weiterhin
  // den Apex-Index im custom-Tooltip.
  const locateHour = (event: ReactPointerEvent<HTMLDivElement>) => {
    const frame = chartFrame.current;
    const plot = frame?.querySelector<SVGGraphicsElement>(".apexcharts-grid");
    if (!frame || !plot) {
      hoverIndex.current = -1;
      setPointerTooltip(null);
      return;
    }
    const rect = plot.getBoundingClientRect();
    const index = priceChartPointerIndex(
      event.clientX,
      rect.left,
      rect.width,
      pointTimes,
    );
    const hourIndex = index < 0 ? -1 : Math.min(index, hours.length - 1);
    hoverIndex.current = hourIndex;
    if (hourIndex < 0) {
      setPointerTooltip(null);
      return;
    }
    const frameRect = frame.getBoundingClientRect();
    const alignLeft = event.clientX - frameRect.left < frameRect.width / 2;
    setPointerTooltip((current) =>
      current?.index === hourIndex && current.alignLeft === alignLeft
        ? current
        : { index: hourIndex, alignLeft },
    );
  };

  const resetPointer = () => {
    hoverIndex.current = -1;
    setPointerTooltip(null);
  };

  const options = useMemo<ApexOptions>(() => ({
    // Bewusst kein unbekannter connectNulls-Schalter: Die gelockte Apex-
    // Version kennt ihn nicht. Die null-Werte bleiben unangetastet; das
    // semantische Lückenverhalten ist nicht als wörtliche Option auszugeben.
    chart: {
      type: "area",
      toolbar: { show: false },
      zoom: { enabled: false },
      animations: { enabled: false, dynamicAnimation: { enabled: false } },
    },
    // Das 600-px-Profil des gemeinsamen Wrappers würde unsere feinere
    // Tick-Schrift überschreiben. Grid/Y-Achse werden hier explizit geführt.
    responsive: [],
    colors: ["#4ADE80"],
    // Apex erzwingt bei genau einem Datenpunkt einen Zusatzmarker aus der
    // Liniendicke. Ohne Linie ist diese Dicke null; unser diskreter Marker
    // bleibt der einzige sichtbare Punkt auch am exakten Fensterende.
    stroke: { curve: "stepline", width: hasSinglePoint ? 0 : 2 },
    fill: { type: "solid", opacity: 0.12 },
    markers: {
      size: 0,
      showNullDataPoints: false,
      discrete: hasDrawableData ? isolatedMarkers : [],
      // Bei size=0 und sizeOffset=3 bleibt ein 3-px-Diskretmarker beim Hover
      // sichtbar; Radius-0-Punkte (Nullzellen/Endpunkt) bleiben Radius 0.
      hover: { sizeOffset: 3 },
    },
    dataLabels: { enabled: false },
    legend: { show: false },
    grid: { padding: { left: compactTicks ? 2 : 8, right: compactTicks ? 4 : 8, top: 4, bottom: 0 } },
    xaxis: {
      // Numerische Epoch-Werte vermeiden bei dieser Apex-Version das
      // Datetime-spezifische Verwerfen des letzten Labels. Die Achse läuft
      // auf der komprimierten Nachtskala; Tick-Formatter und Zeigerindizes
      // übersetzen zurück in absolute Ortszeiten.
      type: "numeric",
      min: displayStart,
      max: displayEnd,
      tickAmount: Math.max(1, Math.ceil((hours.length - 1) / tickInterval)),
      labels: {
        show: hasDrawableData,
        datetimeUTC: false,
        style: { fontSize: `${tickFontSize}px` },
        formatter: (value: string | number) => {
          const displayTickTime = typeof value === "number" ? value : Date.parse(value);
          // Der Scale-Tick liegt auf der komprimierten Skala; zurück auf die
          // echte Ortszeit, damit Zellenzuordnung und Label stimmen.
          const tickTime = expandNight(displayTickTime);
          if (start === undefined || !Number.isFinite(tickTime) || !hours.length) return "";
          // Apex übergibt tickAmount+1 Scale-Ticks einschließlich beider
          // Fenstergrenzen; opts.i zählt diese Ticks, nicht die Stundenzellen.
          // Floor bildet jeden Tick auf seine linke Zelle ab. Bei 25 Zellen
          // ergeben 8 beziehungsweise 12 Intervalle so exakt 3-/2-h-Schritte,
          // auch im angebrochenen Fenster; Round erzeugt dagegen 4-/2-Sprünge.
          // Der reine Endpunkt gehört zur letzten Zelle.
          const index = priceChartScaleTickIndex(tickTime, start, hours.length);
          return index < 0 ? "" : tickLabels[index] ?? "";
        },
      },
      tooltip: { enabled: false },
      title: { text: hasDrawableData && tickFontSize > 8 ? "Ortszeit · 24-h-Fenster" : "", style: { color: "#929EAD", fontSize: "10px", fontWeight: 400 } },
    },
    yaxis: {
      min: yBounds.min,
      max: yBounds.max,
      tickAmount: 3,
      decimalsInFloat: yBounds.decimals,
      labels: {
        show: hasDrawableData,
        style: { fontSize: compactTicks ? "10px" : "11px" },
        formatter: (value: number) => euroPerLiter(value, yBounds.decimals),
      },
      title: { text: hasDrawableData ? "Preis in €/L" : "", style: { color: "#929EAD", fontSize: "10px", fontWeight: 400 } },
    },
    tooltip: {
      shared: false,
      intersect: false,
      custom: ({ dataPointIndex }) => {
        const pointerIndex = hoverIndex.current;
        const requestedIndex = pointerIndex >= 0 && pointerIndex < hours.length
          ? pointerIndex
          : Number(dataPointIndex);
        if (!Number.isInteger(requestedIndex) || requestedIndex < 0 || !hours.length) return "";
        // Der reine Fensterendpunkt gehört zur letzten Stundenzelle.
        const index = Math.min(requestedIndex, hours.length - 1);
        const value = hours[index].value;
        const content = document.createElement("div");
        content.style.padding = "2px 4px";
        const label = document.createElement("div");
        label.style.fontWeight = "600";
        label.style.marginBottom = "2px";
        label.textContent = tooltipLabels[index];
        const price = document.createElement("div");
        price.textContent = typeof value === "number" && Number.isFinite(value)
          ? euroPerLiter(value)
          : "Keine Meldung";
        content.append(label, price);
        return content;
      },
    },
    noData: {
      text: hasError
        ? "Preisverlauf gerade nicht darstellbar."
        : "Keine Meldungen in den letzten 24 Stunden.",
    },
  }), [end, hours, start, hasSinglePoint, hasDrawableData, hasError, isolatedMarkers, tickInterval, compactTicks, tickFontSize, tickLabels, tooltipLabels, yBounds]);
  const visiblePointerTooltip = pointerTooltip && hasDrawableData &&
    Number.isInteger(pointerTooltip.index) &&
    pointerTooltip.index >= 0 &&
    pointerTooltip.index < hours.length
    ? pointerTooltip
    : null;
  const pointerValue = visiblePointerTooltip
    ? hours[visiblePointerTooltip.index]?.value
    : null;
  return (
    <PriceChartBoundary>
      <div
        ref={chartFrame}
        className={`relative mt-2${visiblePointerTooltip ? " rp2-pointer-active" : ""}`}
        onPointerMoveCapture={locateHour}
        onPointerDownCapture={locateHour}
        onPointerLeave={resetPointer}
        onMouseLeave={resetPointer}
      >
        <ApexChart
          type="area"
          height={205}
          className="rp2-price-chart"
          ariaLabel={GRAPH_ARIA_LABEL}
          series={chartSeries}
          options={options}
        />
        {visiblePointerTooltip ? (
          <div className="pointer-events-none absolute inset-x-2 top-2 z-20 flex">
            <div
              role="tooltip"
              className={`max-w-full rounded-lg border border-slate-700 bg-slate-950/95 px-3 py-2 text-xs text-slate-100 shadow-lg ${
                visiblePointerTooltip.alignLeft ? "mr-auto" : "ml-auto"
              }`}
            >
              <div className="mb-0.5 font-semibold">
                {tooltipLabels[visiblePointerTooltip.index]}
              </div>
              <div>
                {typeof pointerValue === "number" && Number.isFinite(pointerValue)
                  ? euroPerLiter(pointerValue)
                  : "Keine Meldung"}
              </div>
            </div>
          </div>
        ) : null}
      </div>
    </PriceChartBoundary>
  );
}
