import { useEffect, useState } from "react";
import { api, withQuery } from "../../api/client";
import type {
  AdviceDiaryResponse,
  ForecastResponse,
  HeatmapResponse,
  StatsSummaryResponse,
  StationsResponse,
} from "../../api/types";
import { useAppContext } from "../../state/AppContext";
import { M3Card, StatTile } from "../../components/ui/index";
import { centsPerLiter, countLabel } from "../../utils/format";
import { ForecastVsActualChart } from "./ForecastVsActualChart";
import { WeeklyHeatmapChart } from "./WeeklyHeatmapChart";
import { CalibrationChart } from "./CalibrationChart";
import { DecisionLogTable } from "./DecisionLogTable";
import "../feature-pages.css";

type Obj = Record<string, unknown>;
const obj = (v: unknown): Obj =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Obj) : {};
const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;
const label = (v: unknown) => (v == null || v === "" ? "—" : String(v));
const metric = (v: unknown, digits = 2) =>
  num(v) == null
    ? "—"
    : num(v)!.toLocaleString("de-DE", { maximumFractionDigits: digits });

export function LabPage() {
  const { city, fuel, refreshKey } = useAppContext();
  const [stats, setStats] = useState<StatsSummaryResponse | null>(null);
  const [diary, setDiary] = useState<AdviceDiaryResponse | null>(null);
  const [heat, setHeat] = useState<HeatmapResponse | null>(null);
  const [forecast, setForecast] = useState<ForecastResponse | null>(null);
  const [outcome, setOutcome] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const load = async <T,>(path: string, setter: (v: T | null) => void) => {
      try {
        setter(await api.get<T>(path, controller.signal));
      } catch (e) {
        if (!controller.signal.aborted) {
          setter(null);
          setError(e instanceof Error ? e.message : "Daten nicht verfügbar");
        }
      }
    };
    setError("");
    void load<StatsSummaryResponse>(withQuery("stats/summary", { fuel, city }), setStats);
    void load<AdviceDiaryResponse>(withQuery("advice/diary", { limit: 50, outcome }), setDiary);
    return () => controller.abort();
  }, [city, fuel, refreshKey, outcome]);

  useEffect(() => {
    const controller = new AbortController();
    api
      .get<StationsResponse>(withQuery("stations", { fuel, city }), controller.signal)
      .then((v) => {
        if (controller.signal.aborted) return;
        const station = v.stations?.find((s) => s.fresh) ?? v.stations?.[0];
        const effectiveCity = city || station?.city || v.cities?.[0] || "";
        if (effectiveCity) {
          void api
            .get<HeatmapResponse>(
              withQuery("heatmap", {
                city: effectiveCity,
                fuel,
                kind: "level",
                weeks: 6,
              }),
              controller.signal,
            )
            .then(setHeat)
            .catch((e) => {
              if (!controller.signal.aborted) {
                setHeat(null);
                setError(e instanceof Error ? e.message : "Daten nicht verfügbar");
              }
            });
        } else {
          setHeat(null);
        }
        if (!station?.station_id || !effectiveCity) {
          setForecast(null);
          return;
        }
        return api
          .get<ForecastResponse>(
            withQuery("forecast", {
              city: station.city || effectiveCity,
              station_id: station.station_id,
              fuel,
            }),
            controller.signal,
          )
          .then(setForecast);
      })
      .catch(() => {
        if (!controller.signal.aborted) setForecast(null);
      });
    return () => controller.abort();
  }, [city, fuel, refreshKey]);

  const backtest = obj(stats?.backtest);
  const live = obj(stats?.live_advice ?? stats?.live ?? stats?.advice);
  const bins = Array.isArray(live.reliability)
    ? (live.reliability as Obj[])
    : Array.isArray(live.gate_reliability_bins)
      ? (live.gate_reliability_bins as Obj[])
      : [];
  const gateContext = obj(live.gate_context);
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
  const totalDays = num(live.n ?? backtest.daysEval);
  const hitRatePct =
    wins != null && totalDays != null && totalDays > 0
      ? `${((wins / totalDays) * 100).toLocaleString("de-DE", { maximumFractionDigits: 1 })} %`
      : undefined;

  const sampleN = num(live.n_brier ?? backtest.n) ?? 0;
  const gateTarget = num(live.gate_min_n) ?? 100;

  const diaryEntries = diary?.entries ?? [];
  const breakdown = {
    win: diaryEntries.filter((e) => e.outcome === "win").length,
    loss: diaryEntries.filter((e) => e.outcome === "loss").length,
    tie: diaryEntries.filter((e) => e.outcome === "tie").length,
    void: diaryEntries.filter((e) => e.outcome === "void" || !e.outcome).length,
  };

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
          value={`${metric(wins, 0)} / ${metric(totalDays, 0)}`}
          delta={hitRatePct}
          deltaTone={wins != null && totalDays != null && wins / Math.max(1, totalDays) >= 0.5 ? "go" : "neutral"}
        />
        <StatTile
          label="Brier-Score"
          value={metric(live.brier ?? backtest.brier, 3)}
        />
        <StatTile
          label="Mittlerer Fehler (MAE)"
          value={centsPerLiter(num(backtest.mae_ct))}
        />
        <StatTile
          label="Stichprobe & Gate"
          value={countLabel(sampleN)}
          progress={{
            value: sampleN,
            max: gateTarget,
            label: `Gate ${sampleN} / ${gateTarget}`,
          }}
        />
      </div>

      <div className="feature-grid">
        <ForecastVsActualChart forecast={forecast} />
        <WeeklyHeatmapChart heat={heat} />
        <CalibrationChart bins={bins} />
        <M3Card eyebrow="Bilanz" title="Ergebnis-Aufschlüsselung">
          <dl className="kv-list">
            <div>
              <dt>Richtig (win)</dt>
              <dd className="numeric">{breakdown.win}</dd>
            </div>
            <div>
              <dt>Daneben (loss)</dt>
              <dd className="numeric">{breakdown.loss}</dd>
            </div>
            <div>
              <dt>Unentschieden (tie)</dt>
              <dd className="numeric">{breakdown.tie}</dd>
            </div>
            <div>
              <dt>Nicht bewertbar (void)</dt>
              <dd className="numeric">{breakdown.void}</dd>
            </div>
          </dl>
        </M3Card>
      </div>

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
              TANKAPP_DECISION_HOUR: backtest.decisionHour,
              law_floor: backtest.law_floor,
              "δ̂": backtest.delta_hat,
              Modell: backtest.model,
              Regime: stats?.regime,
              Kalibrierung: gateStatusSummary,
              Kohorte: cohortSummary,
              "Gate-Status": live.gate_status,
              Modellvertrag: live.gate_context_key,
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
