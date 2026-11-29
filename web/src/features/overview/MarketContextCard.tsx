import { useMemo } from "react";
import { Gauge } from "lucide-react";
import type { OverviewResponse, Station } from "../../api/types";
import { M3Card } from "../../components/ui/index";
import { ageLabel, euroPerLiter, kilometers } from "../../utils/format";

export interface MarketContextCardProps {
  overview: OverviewResponse | null;
  stations: Station[];
}

export function MarketContextCard({ overview, stations }: MarketContextCardProps) {
  const tank = overview?.decide?.tank;
  const generatedAt = overview?.generated_at;

  const tankPercent =
    tank?.tank_percent != null && Number.isFinite(tank.tank_percent)
      ? Math.max(0, Math.min(100, tank.tank_percent))
      : null;

  const marketSpread = useMemo(() => {
    const prices = stations
      .filter((s) => s.fresh && s.price != null && Number.isFinite(s.price))
      .map((s) => s.price!)
      .sort((a, b) => a - b);
    if (!prices.length) {
      return { min: null, median: null, max: null, count: 0 };
    }
    const mid = Math.floor(prices.length / 2);
    const median =
      prices.length % 2 === 0 ? (prices[mid - 1] + prices[mid]) / 2 : prices[mid];
    return {
      min: prices[0],
      median,
      max: prices[prices.length - 1],
      count: prices.length,
    };
  }, [stations]);

  return (
    <M3Card
      eyebrow="Kontext"
      title="Tank- & Markt-Status"
      icon={<Gauge size={18} />}
      className="tank-status-card"
    >
      {tankPercent != null && (
        <div className="tank-meter-block">
          <div className="tank-meter-header">
            <span>Tankstand</span>
            <strong className="numeric">{Math.round(tankPercent)} %</strong>
          </div>
          <div className="m3-progress-track" role="progressbar" aria-valuenow={Math.round(tankPercent)} aria-valuemin={0} aria-valuemax={100}>
            <div
              className={`m3-progress-fill ${tankPercent <= 20 ? "is-danger" : ""}`}
              style={{ width: `${tankPercent}%` }}
            />
          </div>
        </div>
      )}

      <div className="stat-pairs">
        <span>Tankreichweite</span>
        <strong className="numeric">
          {tank?.range_km != null && Number.isFinite(tank.range_km)
            ? kilometers(tank.range_km)
            : "—"}
        </strong>

        <span>Benötigte Menge</span>
        <strong className="numeric">
          {tank?.used_liters != null && Number.isFinite(tank.used_liters)
            ? `${tank.used_liters.toFixed(1).replace(".", ",")} L`
            : "—"}
        </strong>

        <span>Marktspanne (Min / Med / Max)</span>
        <strong className="numeric">
          {marketSpread.count > 0
            ? `${euroPerLiter(marketSpread.min)} · ${euroPerLiter(marketSpread.median)} · ${euroPerLiter(marketSpread.max)}`
            : "—"}
        </strong>

        <span>Datenaktualität</span>
        <strong>{generatedAt ? ageLabel(generatedAt) : "—"}</strong>

        <span>Frische Preise</span>
        <strong className="numeric">{marketSpread.count || "—"}</strong>
      </div>
    </M3Card>
  );
}
