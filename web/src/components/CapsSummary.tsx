import type { Capabilities } from "../types";
import { cn } from "../util";

function Tri({ label, v }: { label: string; v: boolean | null }) {
  return (
    <span className={cn("inline-flex items-center gap-1", v === false && "text-slate-400")}>
      {label} <span aria-label={v === null ? "không rõ" : v ? "có" : "không"} className={v === true ? "text-emerald-600" : v === false ? "text-red-500" : "text-slate-400"}>
        {v === null ? "?" : v ? "✓" : "✗"}
      </span>
    </span>
  );
}

export function CapsSummary({ caps }: { caps?: Capabilities }) {
  if (!caps) return null;
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-slate-500 dark:text-slate-400">
      <Tri label="2 mặt" v={caps.duplex} />
      <Tri label="Màu" v={caps.color} />
      <span>Khổ giấy: {caps.media.length ? caps.media.join(", ") : "?"}</span>
      <span>Khay: {caps.trays.length ? caps.trays.map((t) => t.name).join(", ") : "Tự động"}</span>
    </div>
  );
}
