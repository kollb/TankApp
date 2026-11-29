import { useMemo } from "react";
import { Gauge } from "lucide-react";
import type { OverviewResponse, Station } from "../../api/types";
import { M3Card } from "../../components/ui/index";
import { useAppContext } from "../../state/AppContext";
import { ageLabel, countLabel, euroPerLiter, kilometers, litersLabel, percentLabel } from "../../utils/format";

export interface MarketContextCardProps {
  overview: OverviewResponse | null;
  stations: Station[];
}

export function MarketContextCard({ overview, stations }: MarketContextCardProps) {
  const { activeProfile, profiles, tankPercent: storedTankPercent } = useAppContext();
  const profile = profiles.find((item) => item.id === activeProfile);
  const decide = overview?.decide;
  const tank = decide?.tank;
  const generatedAt = overview?.generated_at;

  const rawPercent = tank?.tank_percent ?? storedTankPercent;
  const tankPercent =
    rawPercent != null && Number.isFinite(rawPercent)
      ? Math.max(0, Math.min(100, rawPercent))
      : null;

  const tankCapacity = tank?.tank_capacity_l ?? profile?.tank_capacity_l ?? null;
  const tankLiters =
    tankPercent != null && tankCapacity != null && Number.isFinite(tankCapacity)
      ? (tankCapacity * tankPercent) / 100
      : null;

  const usedLiters =
    decide?.quantity?.used_liters ??
    decide?.context?.liters ??
    tank?.used_liters ??
    profile?.liters ??
    null;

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
      <div className="stat-pairs">
        <span>Tankreichweite</span>
        <strong className="numeric">
          {tank?.range_km != null && Number.isFinite(tank.range_km)
            ? kilometers(tank.range_km)
            : "—"}
        </strong>

        <span>Benötigte Menge</span>
        <strong className="numeric">{litersLabel(usedLiters)}</strong>

        <span title="Minimum / Median / Maximum">Marktspanne</span>
        <strong className="numeric">
          {marketSpread.count > 0
            ? `${euroPerLiter(marketSpread.min)} · ${euroPerLiter(marketSpread.median)} · ${euroPerLiter(marketSpread.max)}`
            : "—"}
        </strong>

        <span>Datenaktualität</span>
        <strong>{generatedAt ? ageLabel(generatedAt) : "—"}</strong>

        <span>Frische Preise</span>
        <strong className="numeric">{marketSpread.count ? countLabel(marketSpread.count) : "—"}</strong>
      </div>

      {tankPercent != null && (
        <div className="tank-meter-block">
          <div className="tank-meter-header">
            <span>Tankstand</span>
            <strong className="numeric">
              {percentLabel(tankPercent)}
              {tankLiters != null ? ` · ${litersLabel(tankLiters)}` : ""}
            </strong>
          </div>
          <div
            className="m3-progress-track"
            role="progressbar"
            aria-label="Tankstand"
            aria-valuenow={Math.round(tankPercent)}
            aria-valuemin={0}
            aria-valuemax={100}
          >
            <span
              className={`m3-progress-bar ${tankPercent <= 20 ? "m3-progress-risk" : "m3-progress-go"}`}
              style={{ width: `${Math.round(tankPercent)}%` }}
            />
          </div>
        </div>
      )}
    </M3Card>
  );
}
