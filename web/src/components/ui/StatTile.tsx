import type { ReactNode } from "react";
import { Badge } from "./Badge";
import type { M3Tone } from "./M3Card";

export interface StatTileProgress {
  value: number;
  max?: number;
  tone?: M3Tone;
  label?: string;
}

export interface StatTileProps {
  label: string;
  value: ReactNode;
  delta?: string;
  deltaTone?: M3Tone;
  detail?: ReactNode;
  icon?: ReactNode;
  progress?: StatTileProgress;
  className?: string;
}

export function StatTile({
  label,
  value,
  delta,
  deltaTone = "neutral",
  detail,
  icon,
  progress,
  className = "",
}: StatTileProps) {
  const max = progress?.max && progress.max > 0 ? progress.max : 100;
  const pct = progress
    ? Math.max(0, Math.min(100, (progress.value / max) * 100))
    : 0;
  const progressTone = progress?.tone ?? "wait";

  return (
    <article className={`panel m3-stat-tile ${className}`.trim()}>
      <div className="m3-stat-head">
        <span className="m3-stat-label">{label}</span>
        {icon && <span className="m3-stat-icon" aria-hidden="true">{icon}</span>}
      </div>
      <div className="m3-stat-value-row">
        <strong className="m3-stat-value numeric">{value}</strong>
        {delta && (
          <Badge tone={deltaTone} className="numeric">
            {delta}
          </Badge>
        )}
      </div>
      {detail && <p className="m3-stat-detail">{detail}</p>}
      {progress && (
        <div className="m3-progress-wrap">
          <div
            className="m3-progress-track"
            role="progressbar"
            aria-label={progress.label ?? label}
            aria-valuenow={Math.round(progress.value)}
            aria-valuemin={0}
            aria-valuemax={Math.round(max)}
          >
            <span
              className={`m3-progress-bar m3-progress-${progressTone}`}
              style={{ width: `${Math.round(pct * 10) / 10}%` }}
            />
          </div>
          {progress.label && <span className="m3-progress-caption numeric">{progress.label}</span>}
        </div>
      )}
    </article>
  );
}
