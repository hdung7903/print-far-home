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
  "output-full": "Khay ra giấy đã đầy",
  attention: "Máy in cần được kiểm tra",
  warning: "Máy in có cảnh báo",
};
/** Reasons that only warn (amber); everything else stops the printer (red). */
const WARN_ONLY = new Set(["media-low", "toner-low", "marker-supply-low", "warning"]);
const KIND_VI: Record<PrinterSupply["kind"], string> = { toner: "Mực", drum: "Trống", ink: "Mực nước", other: "Vật tư" };

/** Sentence for the print page: what is wrong with the target printer and what happens to the job. */
export function printerProblemText(name: string, problem: string | undefined, warning: string): string {
  switch (problem) {
    case "media-empty": return `${name} đang hết giấy — job sẽ in khi có giấy.`;
    case "toner-empty": case "marker-supply-empty": return `${name} đang hết mực — job sẽ in khi thay mực.`;
    case "media-jam": return `${name} đang kẹt giấy — job sẽ in khi gỡ giấy kẹt.`;
    case "door-open": case "cover-open": return `${name} đang mở nắp — job sẽ in khi đóng nắp.`;
    case "output-full": return `${name} có khay ra giấy đã đầy — job sẽ in khi lấy giấy ra.`;
    default: return `${name}: ${warning}. Job sẽ in khi máy hết lỗi.`;
  }
}

export function reasonText(code: string): string {
  return REASON_VI[code] ?? code;
}

function SupplyBar({ m }: { m: PrinterSupply }) {
  const known = m.level !== null;
  const tone = !known ? "bg-rule" : m.level! <= 10 ? "bg-err" : m.level! <= 20 ? "bg-warn" : "bg-pencil-deep";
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
      <span className="w-12 shrink-0 text-right tabular-nums text-pencil">{known ? `${m.level}%` : "Không rõ"}</span>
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
  const tone = (r: string) => (WARN_ONLY.has(r) ? "tone-warn" : "tone-err");
  return (
    <div className="mt-2 space-y-2">
      {texts.length > 0 && (
        <p className={cn("flex flex-wrap items-center gap-1.5 text-sm", reasons.some((r) => !WARN_ONLY.has(r)) ? "text-err" : "text-warn-text")}>
          <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden strokeWidth={1.75} />
          {Array.from(new Map(reasons.map((r) => [reasonText(r), tone(r)] as const))).map(([t, c]) => <span key={t} className={cn("badge", c)}>{t}</span>)}
        </p>
      )}
      {markers.length > 0 && <ul className="space-y-1.5" aria-label="Vật tư">{markers.map((m, i) => <SupplyBar key={i} m={m} />)}</ul>}
    </div>
  );
}
