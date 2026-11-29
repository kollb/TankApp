import type { HTMLAttributes, ReactNode } from "react";

export type M3Tone = "go" | "wait" | "risk" | "neutral";
export type M3Surface = "low" | "default" | "high";

export interface M3CardProps extends Omit<HTMLAttributes<HTMLElement>, "title"> {
  children: ReactNode;
  tone?: M3Tone;
  surface?: M3Surface;
  eyebrow?: string;
  title?: ReactNode;
  subtitle?: ReactNode;
  icon?: ReactNode;
  actions?: ReactNode;
}

export function M3Card({
  children,
  className = "",
  tone,
  surface = "low",
  eyebrow,
  title,
  subtitle,
  icon,
  actions,
  ...props
}: M3CardProps) {
  const hasHeader = Boolean(eyebrow || title || subtitle || icon || actions);
  const surfaceClass = surface === "low" ? "" : `m3-surface-${surface}`;
  return (
    <section
      className={`panel m3-card ${surfaceClass} ${tone ? `panel-${tone}` : ""} ${className}`.trim()}
      {...props}
    >
      {hasHeader && (
        <header className="m3-card-header">
          <div className="m3-card-heading">
            {icon && <span className="m3-card-icon" aria-hidden="true">{icon}</span>}
            <div className="m3-card-titles">
              {eyebrow && <span className="eyebrow">{eyebrow}</span>}
              {title && <h2 className="m3-card-title">{title}</h2>}
              {subtitle && <p className="m3-card-subtitle">{subtitle}</p>}
            </div>
          </div>
          {actions && <div className="m3-card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}
