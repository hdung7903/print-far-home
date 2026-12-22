import { AlertTriangle } from "lucide-react";
import type { PrinterReport, PrinterSupply } from "../types";
import { cn } from "../util";

const REASON_VI: Record<string, string> = {
  "media-empty": "Hết giấy",
  "media-jam": "Kẹt giấy",
  "media-low": "Sắp hết giấy",
  "toner-low": "Sắp hết mực",
  "toner-empty": "Hết mực",
  "marker-supply-low": "Sắp hết mực",
  "marker-supply-empty": "Hết mực",
  "door-open": "Nắp đang mở",
  "cover-open": "Nắp đang mở",
  offline: "Máy in ngoại tuyến",
  paused: "Máy in đang tạm dừng",
  error: "Máy in báo lỗi",
};
const KIND_VI: Record<PrinterSupply["kind"], string> = { toner: "Mực", drum: "Trống", ink: "Mực nước", other: "Vật tư" };

export function reasonText(code: string): string {
  return REASON_VI[code] ?? code;
}

function SupplyBar({ m }: { m: PrinterSupply }) {
  const known = m.level !== null;
  const tone = !known ? "bg-line-strong" : m.level! <= 10 ? "bg-err" : m.level! <= 20 ? "bg-warn" : "bg-ink";
  const label = m.name || KIND_VI[m.kind];
  return (
    <li className="flex items-center gap-3 text-xs">
      <span className="w-32 shrink-0 truncate" title={label}>{label}</span>
      <div
        className="h-2 min-w-0 flex-1 overflow-hidden rounded bg-sunken"
        role="meter"
        aria-label={`${KIND_VI[m.kind]} ${label}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={known ? m.level! : undefined}
        aria-valuetext={known ? `${m.level}%` : "Không rõ"}
      >
        {known && <div className={cn("h-full", tone)} style={{ width: `${m.level}%` }} />}
      </div>
      <span className="w-12 shrink-0 text-right tabular-nums text-muted">{known ? `${m.level}%` : "Không rõ"}</span>
    </li>
  );
}

/** Admin view of a printer's reported state, problems and supply levels (renders nothing without a report). */
export function SupplyStatus({ report }: { report?: PrinterReport | null }) {
  if (!report) return null;
  const reasons = (report.reasons ?? []).filter((r, i, a) => a.indexOf(r) === i);
  const markers = report.markers ?? [];
  const texts = Array.from(new Set(reasons.map(reasonText)));
  if (!texts.length && !markers.length) return null;
  return (
    <div className="mt-2 space-y-2">
      {texts.length > 0 && (
        <p className={cn("flex flex-wrap items-center gap-1.5 text-sm", report.blocking ? "text-err" : "text-warn")}>
          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden strokeWidth={1.75} />
          {texts.map((t) => <span key={t} className={cn("badge", report.blocking ? "tone-err" : "tone-warn")}>{t}</span>)}
        </p>
      )}
      {markers.length > 0 && <ul className="space-y-1.5" aria-label="Vật tư">{markers.map((m, i) => <SupplyBar key={i} m={m} />)}</ul>}
    </div>
  );
}
