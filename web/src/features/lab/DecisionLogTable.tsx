import type { AdviceDiaryResponse } from "../../api/types";
import { M3Card, M3Chip, SegmentedButton } from "../../components/ui/index";
import { centsPerLiter, clockLabel, countLabel, dateLabel, euroPerLiter } from "../../utils/format";

const FILTER_OPTIONS = [
  { value: "", label: "Alle" },
  { value: "win", label: "Richtig" },
  { value: "loss", label: "Daneben" },
  { value: "tie", label: "Unentsch." },
  { value: "void", label: "Offen" },
];

const ACTION_LABELS: Record<string, string> = {
  wait: "Warten",
  refuel_now: "Jetzt tanken",
  refuel_elsewhere: "Woanders tanken",
  no_advice: "Keine Empfehlung",
};

const OUTCOME_LABELS: Record<string, string> = {
  win: "richtig",
  loss: "daneben",
  tie: "unentschieden",
  void: "nicht bewertbar",
};

const num = (v: unknown): number | null =>
  typeof v === "number" && Number.isFinite(v) ? v : null;

export interface DecisionLogTableProps {
  diary: AdviceDiaryResponse | null;
  outcome: string;
  onOutcomeChange: (outcome: string) => void;
  /** Anker-ID für Deep-Links (z. B. `#lab-decisionlog`). */
  id?: string;
}

export function DecisionLogTable({
  diary,
  outcome,
  onOutcomeChange,
  id,
}: DecisionLogTableProps) {
  const entries = diary?.entries ?? [];
  const timestampCounts = new Map<string, number>();
  for (const entry of entries) {
    const stamp = entry.settled_at ?? entry.emitted_at;
    if (stamp) timestampCounts.set(stamp, (timestampCounts.get(stamp) ?? 0) + 1);
  }

  return (
    <M3Card
      id={id}
      className={id ? "lab-anchor" : ""}
      eyebrow="Protokoll"
      title="Prognose-Tagebuch"
      subtitle={entries.length > 0 ? `${countLabel(entries.length)} Einträge` : "\u00A0"}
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
                const stamp = entry.settled_at ?? entry.emitted_at;
                const actionLabel = ACTION_LABELS[String(entry.action)] ?? String(entry.action || "—");
                // Grauzone ist kein Mangel an Daten, sondern eine bewusste Nicht-Empfehlung.
                const outcomeLabel =
                  entry.void_reason === "gray_zone"
                    ? "Grauzone"
                    : OUTCOME_LABELS[String(entry.outcome)] ?? String(entry.outcome || "—");

                return (
                  <tr key={String(entry.snapshot_id ?? i)}>
                    <td className="numeric" title={entry.station_name ?? undefined}>
                      <span>{stamp ? `${dateLabel(stamp)} · ${clockLabel(stamp)}` : "—"}</span>
                      {stamp && (timestampCounts.get(stamp) ?? 0) > 1 && (
                        <small className="muted-line">
                          {countLabel(timestampCounts.get(stamp))} Stations-/Vertragssnapshots am selben Zeitpunkt
                        </small>
                      )}
                    </td>
                    <td title={entry.decline_reason ?? undefined}>{actionLabel}</td>
                    <td className="numeric">{euroPerLiter(forecastPrice)}</td>
                    <td className="numeric">{euroPerLiter(actualPrice)}</td>
                    <td className="numeric">{centsPerLiter(diffCt)}</td>
                    <td>
                      <M3Chip tone={tone} title={entry.void_reason ?? undefined}>
                        {outcomeLabel}
                      </M3Chip>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted-line">
          {diary?.reason === "no_settlements"
            ? "Empfehlungen vorhanden — erste Abrechnung nach Fensterende."
            : "Keine abgerechneten Empfehlungen."}
        </p>
      )}
    </M3Card>
  );
}
