import { ChevronDown } from "lucide-react";
import type { Printer } from "../types";
import { cn } from "../util";
import { TONE_DOT, printerStatus } from "./Badges";

/** Compact printer status for the top bar: LED + name. Tap opens the printer picker. */
export default function PrinterChip({ printer, onClick, className }: { printer?: Printer; onClick: () => void; className?: string }) {
  const st = printer ? printerStatus(printer) : null;
  const name = printer?.name ?? "Chưa có máy in";
  return (
    <button
      type="button" onClick={onClick} aria-haspopup="dialog"
      aria-label={`Máy in: ${name}${st ? `, ${st.label}` : ""}. Bấm để đổi`}
      className={cn("flex min-h-[44px] min-w-0 items-center gap-2 rounded px-2 text-left text-sm hover:bg-sunken", className)}
    >
      <span className={cn("h-2.5 w-2.5 shrink-0 rounded-full", st ? TONE_DOT[st.tone] : "bg-rule")} aria-hidden />
      <span className="min-w-0 truncate font-medium">{name}</span>
      <ChevronDown className="h-4 w-4 shrink-0 text-pencil" aria-hidden strokeWidth={1.75} />
    </button>
  );
}
