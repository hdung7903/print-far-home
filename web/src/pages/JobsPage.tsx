import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { RotateCcw } from "lucide-react";
import { api } from "../api";
import { NO_CANCEL, TERMINAL } from "../components/Badges";
import { ApprovalActions } from "../components/Approval";
import { Empty, PageTitle, Seg, Spinner } from "../components/ui";
import HistoryView from "../components/HistoryView";
import { cn, dayKey, dayLabel, formatSize, timeOfDay } from "../util";
import { optionChips } from "../printopts";
import { reprintFor, rememberJob } from "../reprint";
import type { Job, JobStatus, Role } from "../types";

const STATUS: Record<JobStatus, { label: string; cls: string }> = {
  pending_approval: { label: "Chờ chủ máy duyệt", cls: "text-warn-text" },
  queued: { label: "Đang chờ máy", cls: "text-warn-text" },
  sent: { label: "Đã gửi", cls: "text-pencil" },
  downloading: { label: "Đang tải", cls: "text-pencil" },
  printing: { label: "Đang in", cls: "text-ink" },
  canceling: { label: "Đang hủy", cls: "text-pencil" },
  completed: { label: "Đã in", cls: "text-ok-text" },
  failed: { label: "Lỗi", cls: "text-err" },
  canceled: { label: "Đã hủy", cls: "text-pencil" },
};

export default function JobsPage({ role }: { role: Role }) {
  const qc = useQueryClient();
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => api.jobs(50), refetchInterval: 3000 });
  const cancel = useMutation({
    mutationFn: api.cancelJob,
    onSuccess: () => { toast.success("Đã hủy lệnh in"); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const again = useMutation({
    mutationFn: async (j: Job) => {
      const rec = reprintFor(j.id)!;
      await api.getUpload(rec.upload_id); // throws if the file was already removed
      const nj = await api.createJob({ upload_id: rec.upload_id, agent_id: rec.agent_id, printer_id: rec.printer_id, options: rec.options });
      rememberJob(nj.id, rec);
      return nj;
    },
    onSuccess: () => { toast.success("Đã gửi lại lệnh in"); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: () => toast.error("File gốc đã hết hạn nên không in lại được. Hãy chọn file lại ở trang In"),
  });

  const retry = useMutation({
    mutationFn: api.queueRetry,
    onSuccess: () => { toast.success("Đã đưa lệnh in vào hàng chờ lại"); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const [tab, setTab] = useState<"recent" | "search">("recent");

  const groups = useMemo(() => {
    const out: { key: string; label: string; jobs: Job[] }[] = [];
    for (const j of jobs.data ?? []) {
      const k = dayKey(j.created_at);
      const g = out[out.length - 1];
      if (g && g.key === k) g.jobs.push(j); else out.push({ key: k, label: dayLabel(j.created_at), jobs: [j] });
    }
    return out;
  }, [jobs.data]);

  return (
    <div className="mx-auto max-w-3xl">
      <PageTitle>{role === "admin" ? "Lịch sử in" : "Lịch sử của tôi"}</PageTitle>
      {role === "admin" && (
        <div className="mb-4 max-w-xs"><Seg value={tab} onChange={setTab} label="Kiểu xem" options={[{ v: "recent", label: "Gần đây" }, { v: "search", label: "Tìm và xuất" }]} /></div>
      )}
      {role === "admin" && tab === "search" ? <HistoryView /> : <>
      {jobs.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
      {jobs.isError && <p role="alert" className="text-sm text-err">{(jobs.error as Error).message}</p>}
      {jobs.data?.length === 0 && <Empty title="Chưa có lệnh in nào">Các lần in sẽ hiện ở đây.</Empty>}
      <div className="space-y-5">
        {groups.map((g) => (
          <section key={g.key} aria-label={g.label}>
            <h2 className="mb-1 text-sm font-semibold text-pencil-deep">{g.label}</h2>
            <ul className="card divide-y divide-rule">
              {g.jobs.map((j) => {
                const st = STATUS[j.status] ?? STATUS.queued;
                const chips = j.kind === "file" ? optionChips(j.options) : [];
                const canAgain = j.kind === "file" && TERMINAL.includes(j.status) && !!reprintFor(j.id);
                return (
                  <li key={j.id} className="flex items-start gap-2 px-3 py-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-baseline gap-2">
                        <span className="truncate font-medium">{j.kind === "test" ? "Trang in thử" : j.filename}</span>
                        <span className={cn("shrink-0 text-xs font-medium", st.cls)}>{st.label}{j.status === "queued" && j.queue_position ? `: thứ ${j.queue_position}` : ""}</span>
                      </div>
                      <div className="text-xs text-pencil">
                        <time dateTime={new Date(j.created_at * 1000).toISOString()}>{timeOfDay(j.created_at)}</time>
                        {" · "}{j.printer_id}
                        {j.kind === "file" && <> · {j.pages ? `${j.pages} trang` : formatSize(j.size)}{(j.options.copies ?? 1) > 1 && ` × ${j.options.copies} bản`}</>}
                        {role === "admin" && j.person_name && ` · ${j.person_name}`}
                        {role === "admin" && !j.person_name && j.mine && " · của tôi"}
                      </div>
                      {chips.length > 0 && <div className="mt-0.5 text-xs text-pencil">{chips.join(" · ")}</div>}
                      {j.status === "pending_approval" && role !== "admin" && <p className="mt-0.5 text-xs text-pencil">Lệnh sẽ được in sau khi chủ máy duyệt. Bạn có thể hủy nếu không cần nữa.</p>}
                      {j.status === "canceled" && j.reject_reason && <p className="mt-0.5 text-xs text-err">Chủ máy từ chối: {j.reject_reason}</p>}
                      {j.message && !(j.status === "canceled" && j.reject_reason) && <p className={cn("mt-0.5 text-xs", j.status === "failed" ? "text-err" : "text-pencil")}>{j.message}</p>}
                      {j.status === "queued" && j.printer_paused && <p className="mt-0.5 text-xs text-warn-text">Máy in đang tạm dừng, lệnh sẽ in khi chủ máy bật lại.</p>}
                      {j.status === "pending_approval" && role === "admin" && <ApprovalActions job={j} />}
                    </div>
                    {role === "admin" && j.status === "failed" && !canAgain && (
                      <button className="btn-ghost btn-sm shrink-0" onClick={() => retry.mutate(j.id)} disabled={retry.isPending && retry.variables === j.id} aria-label={`Thử in lại ${j.filename}`}>
                        <RotateCcw className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Thử lại
                      </button>
                    )}
                    {canAgain && (
                      <button className="btn-ghost btn-sm shrink-0" onClick={() => again.mutate(j)} disabled={again.isPending} aria-label={`In lại ${j.filename}`}>
                        <RotateCcw className="h-4 w-4" aria-hidden strokeWidth={1.75} /> In lại
                      </button>
                    )}
                    {!NO_CANCEL.includes(j.status) && (
                      <button className="btn-quiet btn-sm shrink-0" onClick={() => cancel.mutate(j.id)} disabled={cancel.isPending && cancel.variables === j.id}>Hủy</button>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
        ))}
      </div>
      </>}
    </div>
  );
}
