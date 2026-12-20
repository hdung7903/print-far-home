import { Usb, Network, Plug } from "lucide-react";
import type { JobStatus, Printer } from "../types";
import { cn } from "../util";

const JOB: Record<JobStatus, { label: string; cls: string }> = {
  queued: { label: "Đang chờ máy", cls: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300" },
  sent: { label: "Đã gửi", cls: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-300" },
  downloading: { label: "Đang tải", cls: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-300" },
  printing: { label: "Đang in", cls: "bg-indigo-100 text-indigo-800 dark:bg-indigo-950 dark:text-indigo-300" },
  canceling: { label: "Đang hủy", cls: "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300" },
  completed: { label: "Hoàn tất", cls: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300" },
  failed: { label: "Lỗi", cls: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300" },
  canceled: { label: "Đã hủy", cls: "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300" },
};

export const TERMINAL: JobStatus[] = ["completed", "failed", "canceled"];
/** Statuses with no cancel button (finished, or cancel already requested). */
export const NO_CANCEL: JobStatus[] = [...TERMINAL, "canceling"];

export function JobBadge({ status }: { status: JobStatus }) {
  const s = JOB[status] ?? JOB.queued;
  return <span className={cn("badge", s.cls)}>{s.label}</span>;
}

const PSTATE: Record<Printer["state"], { label: string; cls: string }> = {
  idle: { label: "Sẵn sàng", cls: "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300" },
  printing: { label: "Đang in", cls: "bg-indigo-100 text-indigo-800 dark:bg-indigo-950 dark:text-indigo-300" },
  stopped: { label: "Đã dừng", cls: "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300" },
  no_driver: { label: "Chưa có driver", cls: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300" },
  offline: { label: "Ngoại tuyến", cls: "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300" },
  unknown: { label: "Không rõ", cls: "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300" },
};

export function PrinterBadge({ printer }: { printer: Printer }) {
  const key = printer.online ? printer.state : "offline";
  const s = PSTATE[key] ?? PSTATE.unknown;
  return <span className={cn("badge", s.cls)}>{s.label}</span>;
}

export function ConnIcon({ c, className = "h-4 w-4" }: { c: Printer["connection"]; className?: string }) {
  if (c === "usb") return <Usb className={className} aria-label="USB" />;
  if (c === "network") return <Network className={className} aria-label="Mạng" />;
  return <Plug className={className} aria-label="Khác" />;
}

export function OnlineDot({ online }: { online: boolean }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs">
      <span className={cn("h-2.5 w-2.5 rounded-full", online ? "bg-emerald-500" : "bg-slate-400")} aria-hidden />
      {online ? "Trực tuyến" : "Ngoại tuyến"}
    </span>
  );
}
