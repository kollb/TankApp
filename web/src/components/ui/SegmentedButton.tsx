import type { ReactNode } from "react";

export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  shortLabel?: string;
  icon?: ReactNode;
  disabled?: boolean;
}

export interface SegmentedButtonProps<T extends string> {
  options: Array<SegmentedOption<T>>;
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  size?: "sm" | "md";
  className?: string;
}

export function SegmentedButton<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  size = "md",
  className = "",
}: SegmentedButtonProps<T>) {
  return (
    <div
      className={`m3-segmented m3-segmented-${size} ${className}`.trim()}
      role="group"
      aria-label={ariaLabel}
    >
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            className={`m3-segmented-item ${active ? "is-active" : ""}`}
            aria-label={option.shortLabel ? option.label : undefined}
            aria-pressed={active}
            disabled={option.disabled}
            onClick={() => onChange(option.value)}
          >
            {option.icon && <span className="m3-segmented-icon" aria-hidden="true">{option.icon}</span>}
            {option.shortLabel ? (
              <>
                <span className="m3-segmented-label-full" aria-hidden="true">{option.label}</span>
                <span className="m3-segmented-label-short" aria-hidden="true">{option.shortLabel}</span>
              </>
            ) : (
              <span>{option.label}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
