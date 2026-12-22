import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { FileText, Printer, XCircle, Loader2, Inbox } from "lucide-react";
import { api } from "../api";
import { JobBadge, NO_CANCEL } from "../components/Badges";
import { formatSize, relTime } from "../util";
import { optionChips } from "../printopts";
import type { Role } from "../types";

export default function JobsPage({ role }: { role: Role }) {
  const qc = useQueryClient();
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => api.jobs(50), refetchInterval: 3000 });
  const cancel = useMutation({
    mutationFn: api.cancelJob,
    onSuccess: () => { toast.success("Đã hủy lệnh in"); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-semibold">{role === "admin" ? "Lịch sử in" : "Lịch sử của tôi"}</h1>
      {jobs.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
      {jobs.isError && <p role="alert" className="text-sm text-red-600">{(jobs.error as Error).message}</p>}
      {jobs.data?.length === 0 && (
        <div className="card p-8 text-center text-slate-500 dark:text-slate-400">
          <Inbox className="mx-auto h-10 w-10" aria-hidden />
          <p className="mt-2">Chưa có lệnh in nào</p>
        </div>
      )}
      <ul className="space-y-3">
        {jobs.data?.map((j) => (
          <li key={j.id} className="card flex items-start gap-3 p-4">
            {j.kind === "test" ? <Printer className="mt-0.5 h-5 w-5 shrink-0 text-slate-400" aria-hidden /> : <FileText className="mt-0.5 h-5 w-5 shrink-0 text-slate-400" aria-hidden />}
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="truncate font-medium">{j.kind === "test" ? "Trang in thử" : j.filename}</span>
                <JobBadge status={j.status} />
                {role === "admin" && j.mine && <span className="badge bg-indigo-50 text-indigo-700 dark:bg-indigo-950 dark:text-indigo-300">của tôi</span>}
              </div>
              <div className="text-xs text-slate-500 dark:text-slate-400">
                {j.agent_name} · {j.printer_id} · {j.kind === "file" && `${formatSize(j.size)} · ${j.pages ? `${j.pages} trang × ` : ""}${j.options.copies ?? 1} bản · `}
                <time dateTime={new Date(j.created_at * 1000).toISOString()} title={new Date(j.created_at * 1000).toLocaleString("vi-VN")}>
                  {relTime(j.created_at)}
                </time>
              </div>
              {j.kind === "file" && optionChips(j.options).length > 0 && (
                <div className="flex flex-wrap gap-1">
                  {optionChips(j.options).map((c) => (
                    <span key={c} className="badge bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300">{c}</span>
                  ))}
                </div>
              )}
              {j.message && (
                <p className={j.status === "failed" ? "text-sm text-red-600 dark:text-red-400" : "text-sm text-slate-600 dark:text-slate-300"}>
                  {j.message}
                </p>
              )}
            </div>
            {!NO_CANCEL.includes(j.status) && (
              <button className="btn-danger !min-h-[36px] !px-3" onClick={() => cancel.mutate(j.id)} disabled={cancel.isPending && cancel.variables === j.id}>
                <XCircle className="h-4 w-4" aria-hidden /> Hủy
              </button>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
