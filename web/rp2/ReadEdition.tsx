import { useEffect, useState } from "react";
import { Fuel, RefreshCw } from "lucide-react";
import {
  ageLabel,
  applyAppTheme,
  clockLabel,
  countLabel,
  euroPerLiter,
} from "../src/utils/format";
import {
  freshnessOf,
  splitStations,
  validityReasonLabel,
  type Freshness,
} from "../src/rp2/readModel";
import { BottomSheet } from "../src/components/BottomSheet";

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
type Series = {
  hours: { hour: string; value: number | null }[];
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
          {forecasts
            .map((f) => {
              const reasons = f.validity_reasons ?? [];
              return (
                <div
                  key={f.station_id}
                  className="rounded-xl border border-slate-700 p-3"
                >
                  <h3 className="font-bold">{f.name}</h3>
                  {!f.valid_for_display ? (
                    <div className="mt-1">
                      <p className="text-sm text-amber-400">
                        Modellstand nicht für die Anzeige freigegeben — keine
                        Kurve angezeigt.
                      </p>
                      {reasons.length > 0 && (
                        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm text-slate-400">
                          {reasons.map((reason) => (
                            <li key={reason}>{validityReasonLabel(reason)}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  ) : (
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
                              <td>
                                {p.q025 == null ? "—" : euroPerLiter(p.q025)}
                              </td>
                              <td>
                                {p.q50 == null ? "—" : euroPerLiter(p.q50)}
                              </td>
                              <td>
                                {p.q975 == null ? "—" : euroPerLiter(p.q975)}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              );
            })}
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
          Tagesverlauf aus dem lokalen Puffer — fehlende Meldungen bleiben
          leer.
        </p>
        {detailError ? (
          <p role="alert">Tagesverlauf gerade nicht erreichbar.</p>
        ) : !series ? (
          <p>Verlauf wird geladen …</p>
        ) : (
          <>
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
              {series.hours.map((h) => (
                <div key={h.hour} className="rounded-lg bg-slate-800 p-2">
                  <span>{countLabel(Number(h.hour))} Uhr</span>
                  <p className="text-sm">
                    {h.value == null ? "—" : euroPerLiter(h.value)}
                  </p>
                </div>
              ))}
            </div>
            <dl className="mt-3 grid grid-cols-1 gap-2 text-sm sm:grid-cols-3">
              <div className="rounded-lg border border-slate-800 p-2">
                <dt className="text-slate-400">Tages-Tief</dt>
                <dd>
                  {series.day_min
                    ? `${euroPerLiter(series.day_min.value ?? 0)}${
                        series.day_min.at ? ` · ${series.day_min.at} Uhr` : ""
                      }`
                    : "—"}
                </dd>
              </div>
              <div className="rounded-lg border border-slate-800 p-2">
                <dt className="text-slate-400">Tages-Hoch</dt>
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
