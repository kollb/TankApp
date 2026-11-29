import type { ButtonHTMLAttributes, HTMLAttributes, ReactNode } from "react";
import type { M3Tone } from "./M3Card";

export interface M3ChipProps {
  children: ReactNode;
  tone?: M3Tone;
  selected?: boolean;
  icon?: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
  className?: string;
  title?: string;
  "aria-label"?: string;
}

export function M3Chip({
  children,
  tone = "neutral",
  selected = false,
  icon,
  onClick,
  disabled = false,
  className = "",
  title,
  "aria-label": ariaLabel,
}: M3ChipProps) {
  const classes = `m3-chip m3-chip-${tone} ${selected ? "is-selected" : ""} ${className}`.trim();
  if (onClick) {
    const buttonProps: ButtonHTMLAttributes<HTMLButtonElement> = {
      type: "button",
      className: classes,
      onClick,
      disabled,
      title,
      "aria-pressed": selected,
      "aria-label": ariaLabel,
    };
    return (
      <button {...buttonProps}>
        {icon && <span className="m3-chip-icon" aria-hidden="true">{icon}</span>}
        <span>{children}</span>
      </button>
    );
  }
  const spanProps: HTMLAttributes<HTMLSpanElement> = {
    className: classes,
    title,
    "aria-label": ariaLabel,
  };
  return (
    <span {...spanProps}>
      {icon && <span className="m3-chip-icon" aria-hidden="true">{icon}</span>}
      <span>{children}</span>
    </span>
  );
}
