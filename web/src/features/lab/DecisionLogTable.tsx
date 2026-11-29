import type { AdviceDiaryResponse } from "../../api/types";
import { M3Card, M3Chip, SegmentedButton } from "../../components/ui/index";
import { centsPerLiter, euroPerLiter } from "../../utils/format";

const FILTER_OPTIONS = [
  { value: "", label: "Alle" },
  { value: "win", label: "Richtig" },
  { value: "loss", label: "Daneben" },
  { value: "void", label: "Offen" },
];

const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

const label = (v: unknown) => (v == null || v === "" ? "—" : String(v));

export interface DecisionLogTableProps {
  diary: AdviceDiaryResponse | null;
  outcome: string;
  onOutcomeChange: (outcome: string) => void;
}

export function DecisionLogTable({
  diary,
  outcome,
  onOutcomeChange,
}: DecisionLogTableProps) {
  const entries = diary?.entries ?? [];

  return (
    <M3Card
      eyebrow="Protokoll"
      title="Prognose-Tagebuch"
      actions={
        <SegmentedButton
          options={FILTER_OPTIONS}
          value={outcome}
          onChange={onOutcomeChange}
          ariaLabel="Ergebnis filtern"
          size="sm"
        />
      }
    >
      {entries.length > 0 ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Datum</th>
                <th>Empfehlung</th>
                <th>Prognose</th>
                <th>Ist</th>
                <th>Abweichung</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((entry, i) => {
                const forecastPrice = num(entry.price_then);
                const actualPrice = num(entry.price_window);
                const diffCt =
                  forecastPrice != null && actualPrice != null
                    ? (actualPrice - forecastPrice) * 100
                    : null;
                const tone =
                  entry.outcome === "win"
                    ? "go"
                    : entry.outcome === "loss"
                      ? "risk"
                      : "neutral";

                return (
                  <tr key={String(entry.snapshot_id ?? i)}>
                    <td className="numeric">{label(entry.settled_at).slice(0, 10)}</td>
                    <td>{label(entry.action)}</td>
                    <td className="numeric">{euroPerLiter(forecastPrice)}</td>
                    <td className="numeric">{euroPerLiter(actualPrice)}</td>
                    <td className="numeric">{centsPerLiter(diffCt)}</td>
                    <td>
                      <M3Chip tone={tone}>{label(entry.outcome)}</M3Chip>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted-line">Keine abgerechneten Empfehlungen.</p>
      )}
    </M3Card>
  );
}
