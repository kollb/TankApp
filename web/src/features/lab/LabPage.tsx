import { useEffect, useRef, useState } from "react";
import { api, ApiError, withQuery } from "../../api/client";
import type {
  AdviceDiaryResponse,
  ForecastResponse,
  HeatmapResponse,
  SelectionResponse,
  SeriesResponse,
  Station,
  StatsSummaryResponse,
  StationsResponse,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, StatTile } from "../../components/ui/index";
import { centsPerLiter, countLabel, dateLabel, deNumber, percentLabel } from "../../utils/format";
import { ForecastVsActualChart } from "./ForecastVsActualChart";
import { WeeklyHeatmapChart } from "./WeeklyHeatmapChart";
import { CalibrationChart } from "./CalibrationChart";
import { DecisionLogTable } from "./DecisionLogTable";
import { LabDiagnosis } from "./LabDiagnosis";
import "../feature-pages.css";

type Obj = Record<string, unknown>;
const obj = (v: unknown): Obj =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const label = (v: unknown) => (v == null || v === "" ? "—" : String(v));
const metric = (v: unknown, digits = 2) => deNumber(num(v), digits);

export function LabPage() {
  const { city, fuel, refreshKey } = useAppContext();
  const [stats, setStats] = useState<StatsSummaryResponse | null>(null);
  const [diary, setDiary] = useState<AdviceDiaryResponse | null>(null);
  const [selection, setSelection] = useState<SelectionResponse | null>(null);
  const [heat, setHeat] = useState<HeatmapResponse | null>(null);
  const [heatLoadError, setHeatLoadError] = useState<string | null>(null);
  const [heatKind, setHeatKind] = useState<"level" | "probability">("level");
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);
  const [series, setSeries] = useState<SeriesResponse | null>(null);
  const [stationsList, setStationsList] = useState<Station[]>([]);
  const [selectedStationId, setSelectedStationId] = useState("");
  const [effectiveCity, setEffectiveCity] = useState("");
  const [outcome, setOutcome] = useState("");
  const [jobRefreshTick, setJobRefreshTick] = useState(0);
  const [error, setError] = useState("");
  const [staleResources, setStaleResources] = useState<Set<string>>(() => new Set());
  const markStale = (key: string, stale: boolean) => {
    setStaleResources((current) => {
      if (current.has(key) === stale) return current;
      const next = new Set(current);
      if (stale) next.add(key);
      else next.delete(key);
      return next;
    });
  };

  const filterScope = `${city}|${fuel}`;
  const summaryScopeRef = useRef(filterScope);
  const diaryScopeRef = useRef(`${filterScope}|${outcome}`);
  const stationsScopeRef = useRef(filterScope);
  const stationDetailScopeRef = useRef("");
  const heatScopeRef = useRef("");
  const statsRef = useRef(stats);
  statsRef.current = stats;
  const diaryRef = useRef(diary);
  diaryRef.current = diary;
  const selectionRef = useRef(selection);
  selectionRef.current = selection;
  const stationsListRef = useRef(stationsList);
  stationsListRef.current = stationsList;
  const forecastRef = useRef(forecast);
  forecastRef.current = forecast;
  const seriesRef = useRef(series);
  seriesRef.current = series;
  const heatRef = useRef(heat);
  heatRef.current = heat;

  useEffect(() => {
    const controller = new AbortController();
    const isSummaryScopeChange = summaryScopeRef.current !== filterScope;
    const diaryKey = `${filterScope}|${outcome}`;
    const isDiaryScopeChange = diaryScopeRef.current !== diaryKey;
    summaryScopeRef.current = filterScope;
    diaryScopeRef.current = diaryKey;

    const load = async <T,>(
      key: string,
      path: string,
      setter: (v: T | null) => void,
      hasCached: boolean,
    ) => {
      try {
        const next = await api.get<T>(path, controller.signal);
        if (!controller.signal.aborted) {
          setter(next);
          markStale(key, false);
        }
      } catch (e) {
        if (!controller.signal.aborted) {
          if (hasCached) {
            markStale(key, true);
          } else {
            markStale(key, false);
            setter(null);
            setError(e instanceof Error ? e.message : "Daten nicht verfügbar");
          }
        }
      }
    };

    setError("");
    void load<StatsSummaryResponse>(
      "stats",
      withQuery("stats/summary", { fuel, city }),
      setStats,
      !isSummaryScopeChange && statsRef.current !== null,
    );
    void load<AdviceDiaryResponse>(
      "diary",
      withQuery("advice/diary", { limit: 50, outcome }),
      setDiary,
      !isDiaryScopeChange && diaryRef.current !== null,
    );
    void load<SelectionResponse>(
      "selection",
      withQuery("selection", { fuel, city }),
      setSelection,
      !isSummaryScopeChange && selectionRef.current !== null,
    );
    return () => controller.abort();
  }, [city, fuel, filterScope, refreshKey, outcome, jobRefreshTick]);

  useEffect(() => {
    const controller = new AbortController();
    const isScopeChange = stationsScopeRef.current !== filterScope;
    stationsScopeRef.current = filterScope;
    api
      .get<StationsResponse>(withQuery("stations", { fuel, city }), controller.signal)
      .then((v) => {
        if (controller.signal.aborted) return;
        markStale("stations", false);
        const list = Array.isArray(v.stations) ? v.stations : [];
        setStationsList(list);
        const preferred =
          list.find((s) => s.station_id === selectedStationId) ??
          list.find((s) => s.fresh) ??
          list[0];
        const nextCity = city || preferred?.city || v.cities?.[0] || "";
        const nextStationId = preferred?.station_id ?? "";
        setEffectiveCity(nextCity);
        setSelectedStationId(nextStationId);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          if (!isScopeChange && stationsListRef.current.length > 0) {
            markStale("stations", true);
          } else {
            markStale("stations", false);
            setStationsList([]);
            setForecast(null);
            setSeries(null);
          }
        }
      });
    return () => controller.abort();
  }, [city, fuel, filterScope, refreshKey]);

  useEffect(() => {
    const chosen = stationsList.find((s) => s.station_id === selectedStationId);
    const stationCity = chosen?.city || effectiveCity || city;
    if (!selectedStationId || !stationCity) {
      markStale("forecast", false);
      markStale("series", false);
      setForecast(null);
      setSeries(null);
      return;
    }
    const detailScope = `${stationCity}|${selectedStationId}|${fuel}`;
    const isScopeChange = stationDetailScopeRef.current !== detailScope;
    stationDetailScopeRef.current = detailScope;
    const controller = new AbortController();
    void api
      .get<ForecastResponse>(
        withQuery("forecast", {
          city: stationCity,
          station_id: selectedStationId,
          fuel,
        }),
        controller.signal,
      )
      .then((res) => {
        if (!controller.signal.aborted) {
          markStale("forecast", false);
          setForecast(res);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          if (!isScopeChange && forecastRef.current !== null) {
            markStale("forecast", true);
          } else {
            markStale("forecast", false);
            setForecast(null);
          }
        }
      });
    void api
      .get<SeriesResponse>(
        withQuery("series", {
          city: stationCity,
          station_id: selectedStationId,
          fuel,
          hours: 168,
        }),
        controller.signal,
      )
      .then((res) => {
        if (!controller.signal.aborted && Array.isArray(res?.points)) {
          markStale("series", false);
          setSeries(res);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          if (!isScopeChange && seriesRef.current !== null) {
            markStale("series", true);
          } else {
            markStale("series", false);
            setSeries(null);
          }
        }
      });
    return () => controller.abort();
  }, [stationsList, selectedStationId, effectiveCity, city, fuel, refreshKey]);

  useEffect(() => {
    if (!effectiveCity) {
      markStale("heat", false);
      setHeat(null);
      setHeatLoadError("unknown_city");
      return;
    }
    const heatScope = `${effectiveCity}|${fuel}|${heatKind}`;
    const isScopeChange = heatScopeRef.current !== heatScope;
    heatScopeRef.current = heatScope;
    const controller = new AbortController();
    setHeatLoadError(null);
    api
      .get<HeatmapResponse>(
        withQuery("heatmap", {
          city: effectiveCity,
          fuel,
          kind: heatKind,
          weeks: 6,
          basis: heatKind === "probability" ? "hour" : undefined,
        }),
        controller.signal,
      )
      .then((res) => {
        if (!controller.signal.aborted) {
          markStale("heat", false);
          setHeat(res);
        }
      })
      .catch((e) => {
        if (!controller.signal.aborted) {
          if (!isScopeChange && heatRef.current !== null) {
            markStale("heat", true);
          } else {
            markStale("heat", false);
            setHeat(null);
            setHeatLoadError(e instanceof ApiError ? (e.code ?? `http_${e.status || "error"}`) : "backend_unavailable");
            setError(e instanceof Error ? e.message : "Daten nicht verfügbar");
          }
        }
      });
    return () => controller.abort();
  }, [effectiveCity, fuel, heatKind, refreshKey]);

  const backtest = obj(stats?.backtest);
  const backtestTotals = obj(backtest.totals);
  const qualityMetrics = obj(stats?.quality_metrics);
  const live = obj(stats?.live_advice ?? stats?.live ?? stats?.advice);
  const bins = Array.isArray(live.reliability)
    ? (live.reliability as Obj[])
    : Array.isArray(live.gate_reliability_bins)
      ? (live.gate_reliability_bins as Obj[])
      : [];
  const gateContext = obj(live.gate_context ?? stats?.gate_context);
  const cohortSummary = [
    gateContext.fuel,
    gateContext.calibration_mode,
    gateContext.decision_contract,
  ]
    .filter((value): value is string => typeof value === "string" && value.length > 0)
    .join(" · ");
  const gateStatus = typeof live.gate_status === "string" ? live.gate_status : "";
  const gateStatusSummary = gateStatus.split(" (")[0];

  const wins = num(live.wins ?? backtest.wins);
  const totalDays = num(live.n ?? backtestTotals.n ?? backtest.daysEval);
  const hitRatePct =
    wins != null && totalDays != null && totalDays > 0
      ? percentLabel((wins / totalDays) * 100, 1)
      : undefined;

  const brierValue = num(
    live.brier_score ??
      live.brier ??
      live.brier_30d ??
      live.gate_brier ??
      live.brier_all ??
      qualityMetrics.brier_score ??
      backtest.brier,
  );
  const maeCtValue = num(
    backtestTotals.mae_ct ??
      backtest.mae_ct ??
      qualityMetrics.mae_ct ??
      live.mae_ct ??
      forecast?.metrics?.mae_ct,
  );
  const isProvisional = Boolean(
    live.provisional ?? backtestTotals.provisional ?? qualityMetrics.provisional,
  );
  const sampleN = num(live.gate_n ?? live.n_brier ?? backtestTotals.n ?? backtest.n) ?? 0;
  const cohortWins = num(live.gate_wins);
  const cohortHitRate = num(live.gate_hit_rate ?? (sampleN > 0 && cohortWins != null ? cohortWins / sampleN : null));
  const cohortMae = num(live.gate_mae_ct);
  const cohortMaeN = num(live.gate_mae_n) ?? 0;
  const gateTarget = num(live.min_recommendations ?? live.gate_min_n ?? live.gate_target_n) ?? 100;
  const estimatedDaysRemaining = num(
    live.estimated_days_remaining ??
      gateContext.estimated_days_remaining ??
      stats?.estimated_days_remaining,
  );

  const diaryEntries = diary?.entries ?? [];
  const hasLiveSummaryCounts = live.n != null || live.n_void != null || live.wins != null;
  const breakdown = {
    win: hasLiveSummaryCounts ? (num(live.wins) ?? 0) : diaryEntries.filter((e) => e.outcome === "win").length,
    loss: hasLiveSummaryCounts ? (num(live.losses) ?? 0) : diaryEntries.filter((e) => e.outcome === "loss").length,
    tie: hasLiveSummaryCounts ? (num(live.ties) ?? 0) : diaryEntries.filter((e) => e.outcome === "tie").length,
    void: hasLiveSummaryCounts
      ? (num(live.n_void ?? live.voids) ?? 0)
      : diaryEntries.filter((e) => e.outcome === "void" || !e.outcome).length,
  };

  const selectedStationStats =
    selection?.stations?.find((s) => s.station_id === selectedStationId) ?? selection?.stations?.[0];
  const deltaSummary =
    selectedStationStats?.delta_ct != null
      ? `${centsPerLiter(selectedStationStats.delta_ct)}${
          selectedStationStats.ci_lo != null && selectedStationStats.ci_hi != null
            ? ` [${centsPerLiter(selectedStationStats.ci_lo)} … ${centsPerLiter(selectedStationStats.ci_hi)}]`
            : ""
        }`
      : backtest.delta_hat != null
        ? centsPerLiter(num(backtest.delta_hat))
        : null;
  const rawLawFloor =
    (typeof backtest.law_floor === "string" && backtest.law_floor) ||
    forecast?.law_floor ||
    selection?.law_floor ||
    heat?.law_floor ||
    null;
  const picp95 = num(stats?.quality_metrics?.picp_95 ?? forecast?.metrics?.picp95_pct);
  const remainingDays =
    estimatedDaysRemaining != null && estimatedDaysRemaining > 0
      ? estimatedDaysRemaining
      : Math.max(0, gateTarget - sampleN);
  const calibrationMode =
    typeof gateContext.calibration_mode === "string" && gateContext.calibration_mode
      ? gateContext.calibration_mode
      : null;
  const picpDisplay =
    picp95 != null
      ? `${percentLabel(picp95, 1)} (Ziel: ≥ 90 %${
          calibrationMode === "raw" || sampleN < gateTarget
            ? " · unkalibrierter Roh-Modus"
            : ""
        })`
      : null;

  return (
    <div className="feature-stack">
      {error && (
        <p role="status" className="feature-error">
          {error}
        </p>
      )}

      <h2 className="sr-only">Empirische Güte</h2>
      <div className="lab-kpi-row">
        <StatTile
          label="Trefferquote"
          value={
            totalDays != null && totalDays > 0
              ? `${metric(wins, 0)} / ${metric(totalDays, 0)}`
              : "Noch offen"
          }
          delta={hitRatePct}
          deltaTone={wins != null && totalDays != null && wins / Math.max(1, totalDays) >= 0.5 ? "go" : "neutral"}
          detail={
            totalDays != null && totalDays > 0
              ? `Gesamt-Tagebuch: ${countLabel(totalDays)} Tage (${countLabel(wins ?? 0)} Treffer)${
                  num(live.n_pending) != null && (num(live.n_pending) ?? 0) > 0
                    ? ` · ${countLabel(num(live.n_pending))} noch offen`
                    : ""
                }`
              : "Noch keine abgeschlossenen Empfehlungen"
          }
        />
        <StatTile
          label="Brier-Score"
          value={metric(brierValue, 3)}
          delta={brierValue != null && isProvisional ? "vorläufig" : undefined}
          deltaTone="neutral"
          detail={
            sampleN < gateTarget
              ? "Vorhersage-Genauigkeit wird aufgebaut · kleiner ist besser"
              : "Genauigkeit der Wahrscheinlichkeiten · kleiner ist besser"
          }
        />
        <StatTile
          label="Mittlerer Fehler (MAE)"
          value={centsPerLiter(maeCtValue)}
          delta={maeCtValue != null && isProvisional ? "vorläufig" : undefined}
          deltaTone="neutral"
          detail={
            maeCtValue != null
              ? sampleN < gateTarget
                ? "Durchschnittliche Abweichung in Cent · Lernphase"
                : "Durchschnittliche Abweichung zwischen Prognose und Preis"
              : "Messung wird aufgebaut"
          }
        />
        <StatTile
          label="Lernfortschritt"
          value={`${countLabel(sampleN)} / ${countLabel(gateTarget)}`}
          delta={sampleN >= gateTarget ? "Bereit" : "Sammelt Daten"}
          deltaTone={sampleN >= gateTarget ? "go" : "neutral"}
          detail={
            sampleN >= gateTarget
              ? "Mindeststichprobe für verlässliche Empfehlungen erreicht"
              : `Aktuelle Serie: ${countLabel(sampleN)} von ${countLabel(gateTarget)} Tagen · Freigabe in ~${countLabel(remainingDays)} Tagen`
          }
          progress={{
            value: sampleN,
            max: gateTarget,
            label: `Gate ${countLabel(sampleN)} / ${countLabel(gateTarget)}`,
          }}
        />
      </div>

      <div className="feature-grid">
        <ForecastVsActualChart
          forecast={forecast}
          series={series}
          stations={stationsList}
          selectedStationId={selectedStationId}
          onSelectStation={setSelectedStationId}
        />
        <WeeklyHeatmapChart
          id="lab-heatmap"
          heat={heat}
          loadErrorCode={heatLoadError}
          kind={heatKind}
          onKindChange={setHeatKind}
        />
        <CalibrationChart id="lab-calibration" bins={bins} />
        <M3Card eyebrow="Bilanz" title="Ergebnis-Aufschlüsselung">
          <dl className="kv-list">
            <div>
              <dt title="Empfehlung traf zu">Richtig</dt>
              <dd className="numeric">{countLabel(breakdown.win)}</dd>
            </div>
            <div>
              <dt title="Empfehlung lag daneben">Daneben</dt>
              <dd className="numeric">{countLabel(breakdown.loss)}</dd>
            </div>
            <div>
              <dt title="Differenz lag auf der ±1,0 ct/L-Grenze">Unentschieden</dt>
              <dd className="numeric">{countLabel(breakdown.tie)}</dd>
            </div>
            <div>
              <dt title="Ohne bewertbare Vergleichsdaten">Nicht bewertbar</dt>
              <dd className="numeric">{countLabel(breakdown.void)}</dd>
            </div>
          </dl>
        </M3Card>
      </div>

      {/* AP4: unter dem Chart-Grid statt darüber. Die Karte lädt ihre Inhalte
          asynchron nach; stünde sie oberhalb der Diagramme, würde jede
          nachgeladene Zeile die Charts nach unten schieben (gemessen:
          CLS 0,12–0,17 auf ?tab=labor, Budget 0,1). */}
      <LabDiagnosis
        stats={stats}
        stale={staleResources.size > 0}
        onJobComplete={() => setJobRefreshTick((tick) => tick + 1)}
      />

      <DecisionLogTable
        diary={diary}
        outcome={outcome}
        onOutcomeChange={setOutcome}
      />

      <M3Card>
        <details>
          <summary>Modell-Pipeline &amp; Vertrag</summary>
          <dl className="kv-list">
            {Object.entries({
              TANKAPP_DECISION_HOUR: backtest.decisionHour != null ? `${label(backtest.decisionHour)}:00 Uhr` : null,
              "12-Uhr-Bodenkante": rawLawFloor ? dateLabel(rawLawFloor) : null,
              "Preis-Abstand (δ̂)": deltaSummary,
              Modell: forecast?.model_kind ?? backtest.model ?? gateContext.model_contract,
              "95-%-Band-Treffer (PICP)": picpDisplay,
              Regime: stats?.regime ?? gateContext.regime_ref,
              Kalibrierung: gateStatusSummary,
              Kohorte: cohortSummary,
              "Aktive Kohorte": sampleN > 0
                ? `${metric(cohortWins, 0)} / ${countLabel(sampleN)}${cohortHitRate != null ? ` (${percentLabel(cohortHitRate * 100, 1)})` : ""}${num(live.gate_brier) != null ? ` · Brier ${metric(live.gate_brier, 3)}` : ""}${cohortMae != null ? ` · MAE ${centsPerLiter(cohortMae)} (n=${countLabel(cohortMaeN)})` : ""}`
                : null,
              "Basisreferenz (Brier)": live.gate_ref_base != null ? metric(live.gate_ref_base, 3) : null,
              "Gate-Status": live.gate_status
                ? `${String(live.gate_status)} — Zähler startet nach Modell-/Vertragswechsel kohortenrein bei 0`
                : null,
              Modellvertrag: live.gate_context_key,
              "Zählerstand-Hinweis": "Startet nach Modell- oder Vertragswechsel neu; ältere Archivdaten bleiben getrennt.",
            }).map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd className="numeric">{label(v)}</dd>
              </div>
            ))}
          </dl>
        </details>
      </M3Card>
    </div>
  );
}
