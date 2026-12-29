import { useEffect, useId, useRef, type ReactNode } from "react";
import { X } from "lucide-react";
import { cn } from "../util";

/** Bottom sheet on phones, centred panel on wider screens. Esc / backdrop closes. */
export function Sheet({ open, onClose, title, children, footer, wide }: {
  open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; wide?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const titleId = useId();
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement as HTMLElement | null;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.stopPropagation(); onClose(); return; }
      if (e.key !== "Tab" || !ref.current) return;
      const f = ref.current.querySelectorAll<HTMLElement>("button:not([disabled]),input:not([disabled]),select,textarea,a[href],[tabindex]:not([tabindex='-1'])");
      if (!f.length) return;
      const first = f[0], last = f[f.length - 1];
      if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    };
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    ref.current?.focus();
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
      prev?.focus?.();
    };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center md:items-center" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="absolute inset-0 bg-graphite/40" aria-hidden onClick={onClose} />
      <div
        ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}
        className={cn(
          "relative flex max-h-[88dvh] w-full flex-col rounded-t-lg border border-rule bg-paper outline-none md:max-h-[80vh] md:rounded-lg",
          wide ? "md:max-w-2xl" : "md:max-w-md",
        )}
      >
        <div className="flex items-center justify-between gap-2 border-b border-rule px-4 py-2">
          <h2 id={titleId} className="text-lg">{title}</h2>
          <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" onClick={onClose} aria-label="Đóng"><X className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
        </div>
        <div className="flex-1 overflow-y-auto overscroll-contain px-4 py-4">{children}</div>
        {footer && <div className="border-t border-rule px-4 py-3 safe-b">{footer}</div>}
      </div>
    </div>
  );
}

export function Seg<T extends string | number>({ value, onChange, options, label, disabled }: {
  value: T; onChange: (v: T) => void; label: string; disabled?: boolean;
  options: { v: T; label: ReactNode; disabled?: boolean; title?: string }[];
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex gap-0.5 rounded bg-rule/50 p-0.5">
      {options.map((o) => (
        <button
          key={String(o.v)} type="button" role="radio" aria-checked={value === o.v}
          disabled={disabled || o.disabled} title={o.title} onClick={() => onChange(o.v)}
          className={cn(
            "flex min-h-[44px] flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-[4px] px-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40",
            value === o.v ? "border-[1.5px] border-graphite bg-paper font-semibold text-graphite shadow-[0_1px_2px_rgba(35,39,46,.18)]" : "border-[1.5px] border-transparent text-pencil-deep hover:text-graphite",
          )}
        >{o.label}</button>
      ))}
    </div>
  );
}

export function Field({ label, children, hint, className }: { label: string; children: ReactNode; hint?: ReactNode; className?: string }) {
  return (
    <div className={className}>
      <div className="label">{label}</div>
      {children}
      {hint && <p className="mt-1 text-xs text-pencil">{hint}</p>}
    </div>
  );
}

export function Spinner({ className = "h-4 w-4" }: { className?: string }) {
  return <span className={cn("inline-block animate-spin rounded-full border-2 border-current border-t-transparent", className)} role="status" aria-label="Đang tải" />;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-lg border border-dashed border-rule px-4 py-8 text-center">
      <p className="font-medium">{title}</p>
      {children && <div className="mt-1 text-sm text-pencil">{children}</div>}
    </div>
  );
}

export function PageTitle({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-4 flex items-center justify-between gap-3">
      <h1 className="text-xl">{children}</h1>
      {aside}
    </div>
  );
}

export function Switch({ checked, onChange, label, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button
      type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled} onClick={() => onChange(!checked)}
      className="group flex h-[44px] w-[52px] shrink-0 items-center justify-center disabled:opacity-45"
    >
      <span className={cn("relative h-6 w-10 rounded-full border transition-colors", checked ? "border-ink bg-ink" : "border-rule-strong bg-sunken")}>
        <span className={cn("absolute top-[3px] h-4 w-4 rounded-full transition-all", checked ? "left-[19px] bg-on-ink" : "left-[3px] bg-pencil")} />
      </span>
    </button>
  );
}
