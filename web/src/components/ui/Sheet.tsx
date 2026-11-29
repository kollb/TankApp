import { useEffect, useRef, type ReactNode } from "react";
import { X } from "lucide-react";

export interface SheetProps {
  open: boolean;
  title: string;
  onClose: () => void;
  variant?: "bottom" | "side";
  children: ReactNode;
}

export function Sheet({ open, title, onClose, variant = "bottom", children }: SheetProps) {
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const root = panel.current;
    const focusable = () => root?.querySelectorAll<HTMLElement>('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])') ?? [];
    const first = focusable()[0];
    (first ?? root)?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") { event.preventDefault(); onClose(); }
      if (event.key === "Tab") {
        const items = [...focusable()];
        if (!items.length) { event.preventDefault(); root?.focus(); return; }
        if (event.shiftKey && document.activeElement === items[0]) { event.preventDefault(); items.at(-1)?.focus(); }
        else if (!event.shiftKey && document.activeElement === items.at(-1)) { event.preventDefault(); items[0]?.focus(); }
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => { document.removeEventListener("keydown", onKeyDown); previous?.focus(); };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div
      className={`sheet-backdrop sheet-backdrop-${variant}`}
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}
    >
      <section
        ref={panel}
        className={`sheet sheet-${variant}`}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
      >
        <header className="sheet-header">
          <h2 className="sheet-title">{title}</h2>
          <button className="sheet-close" type="button" onClick={onClose} aria-label="Schließen">
            <X size={16} aria-hidden="true" />
            <span>Schließen</span>
          </button>
        </header>
        <div className="sheet-body">{children}</div>
      </section>
    </div>
  );
}
