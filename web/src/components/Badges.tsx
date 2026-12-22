import { Usb, Network, Plug } from "lucide-react";
import type { JobStatus, Printer } from "../types";
import { cn } from "../util";

const JOB: Record<JobStatus, { label: string; cls: string }> = {
  pending_approval: { label: "Chờ chủ máy duyệt", cls: "tone-warn" },
  queued: { label: "Đang chờ máy", cls: "tone-warn" },
  sent: { label: "Đã gửi", cls: "tone-mute" },
  downloading: { label: "Đang tải", cls: "tone-mute" },
  printing: { label: "Đang in", cls: "tone-accent" },
  canceling: { label: "Đang hủy", cls: "tone-mute" },
  completed: { label: "Hoàn tất", cls: "tone-ok" },
  failed: { label: "Lỗi", cls: "tone-err" },
  canceled: { label: "Đã hủy", cls: "tone-mute" },
};
export const TERMINAL: JobStatus[] = ["completed", "failed", "canceled"];
/** Statuses with no cancel button (finished, or cancel already requested). */
export const NO_CANCEL: JobStatus[] = [...TERMINAL, "canceling"];

export function JobBadge({ status }: { status: JobStatus }) {
  const s = JOB[status] ?? JOB.queued;
  return <span className={cn("badge", s.cls)}>{s.label}</span>;
}

export type Tone = "ok" | "warn" | "err" | "mute" | "accent";
export const TONE_DOT: Record<Tone, string> = { ok: "bg-ok", warn: "bg-warn", err: "bg-err", mute: "bg-line-strong", accent: "bg-accent" };
export const TONE_TEXT: Record<Tone, string> = { ok: "text-ok", warn: "text-warn", err: "text-err", mute: "text-muted", accent: "text-accent" };

/** Plain-language printer status for pickers and badges. */
export function printerStatus(p: Printer): { label: string; tone: Tone; usable: boolean } {
  if (p.paused) return { label: "Tạm dừng", tone: "warn", usable: true };
  if (!p.online) return { label: "Ngoại tuyến", tone: "mute", usable: true };
  switch (p.state) {
    case "idle": return { label: "Sẵn sàng", tone: "ok", usable: true };
    case "printing": return { label: "Đang in", tone: "accent", usable: true };
    case "stopped": return { label: p.message ? p.message : "Đã dừng", tone: "err", usable: true };
    case "no_driver": return { label: "Chưa có driver", tone: "warn", usable: false };
    case "offline": return { label: "Ngoại tuyến", tone: "mute", usable: true };
    default: return { label: "Không rõ", tone: "mute", usable: true };
  }
}

export function PrinterBadge({ printer }: { printer: Printer }) {
  const s = printerStatus(printer);
  return <span className={cn("badge", `tone-${s.tone}`)}>{s.label}</span>;
}

export function ConnIcon({ c, className = "h-4 w-4" }: { c: Printer["connection"]; className?: string }) {
  if (c === "usb") return <Usb className={className} aria-label="USB" strokeWidth={1.75} />;
  if (c === "network") return <Network className={className} aria-label="Mạng" strokeWidth={1.75} />;
  return <Plug className={className} aria-label="Khác" strokeWidth={1.75} />;
}

export function OnlineDot({ online }: { online: boolean }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs">
      <span className={cn("h-2 w-2 rounded-full", online ? "bg-ok" : "bg-line-strong")} aria-hidden />
      {online ? "Trực tuyến" : "Ngoại tuyến"}
    </span>
  );
}
