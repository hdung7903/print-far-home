import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Check } from "lucide-react";
import { api } from "../api";
import type { Job } from "../types";
import { TERMINAL, NO_CANCEL } from "./Badges";
import { cn } from "../util";
import { Spinner } from "./ui";
import { printerProblemText } from "./SupplyStatus";
import type { Printer } from "../types";

const STEPS = ["Đang gửi", "Đang in", "Xong"];

function stepOf(j: Job): number {
  if (j.status === "completed") return 3;
  if (j.status === "printing" || j.status === "canceling") return 1;
  return 0;
}

function JobCard({ j, name, printers }: { j: Job | undefined; name: string; printers?: Printer[] }) {
  const qc = useQueryClient();
  const cancel = useMutation({
    mutationFn: api.cancelJob,
    onSuccess: () => { toast.success("Đã hủy lệnh in"); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const step = j ? stepOf(j) : 0;
  const bad = j && (j.status === "failed" || j.status === "canceled");
  const pending = j?.status === "pending_approval";
  const target = j && !TERMINAL.includes(j.status) && !pending ? printers?.find((p) => p.agent_id === j.agent_id && p.id === j.printer_id) : undefined;
  const blocked = target?.online && target.status?.blocking ? target : undefined;
  return (
    <li className="card p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="truncate font-medium">{name}</div>
          {j && <div className="truncate text-xs text-pencil">{j.agent_name}{j.pages ? `, ${j.pages} trang` : ""}</div>}
        </div>
        {j && !NO_CANCEL.includes(j.status) && (
          <button className="btn-quiet btn-sm shrink-0" disabled={cancel.isPending} onClick={() => cancel.mutate(j.id)}>Hủy lệnh</button>
        )}
      </div>
      {!pending && <ol className="mt-3 flex items-center gap-1.5 sm:gap-2" aria-label="Tiến trình">
        {STEPS.map((s, i) => {
          const done = step > i;
          const cur = step === i && !bad;
          return (
            <li key={s} className={cn("flex items-center gap-1.5 sm:gap-2", i < STEPS.length - 1 ? "min-w-0 flex-1" : "shrink-0")} aria-current={cur ? "step" : undefined}>
              <span className={cn("flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs",
                done ? "border-ink bg-ink text-on-ink" : cur ? "border-ink text-ink" : "border-rule text-pencil")}>
                {done ? <Check className="h-3.5 w-3.5" aria-hidden strokeWidth={2.25} /> : cur && j?.status !== "completed" ? <Spinner className="h-3 w-3" /> : i + 1}
              </span>
              <span className={cn("shrink-0 whitespace-nowrap text-xs sm:text-sm", cur ? "font-medium" : done ? "text-graphite" : "text-pencil")}>{s}</span>
              {i < STEPS.length - 1 && <span className="h-px min-w-1 flex-1 bg-rule" aria-hidden />}
            </li>
          );
        })}
      </ol>}
      {pending && <p className="mt-3 text-sm text-warn-text" role="status">Chờ chủ máy duyệt. File này khá lớn nên cần được đồng ý trước khi in. Bạn có thể hủy nếu không cần nữa.</p>}
      {j?.status === "queued" && <p className="mt-3 text-sm text-pencil">{j.printer_paused ? "Máy in đang tạm dừng, lệnh sẽ in khi chủ máy bật lại" : "Đang chờ máy tính ở nhà nhận lệnh"}{j.queue_position ? ` (đang chờ: thứ ${j.queue_position})` : ""}{j.message ? `: ${j.message}` : ""}</p>}
      {j && j.status !== "queued" && !pending && j.message && !bad && <p className="mt-3 text-sm text-pencil">{j.message}</p>}
      {blocked && <p className="mt-2 text-sm text-warn-text" role="status">{printerProblemText(blocked.name, blocked.status?.problem, blocked.status?.warning ?? "")}</p>}
      {j?.status === "completed" && <p className="mt-3 text-sm text-ok-text">Đã in xong. Lấy giấy ở máy in nhé.</p>}
      {bad && <p className="mt-3 text-sm text-err" role="alert">{j!.status === "canceled" ? (j!.reject_reason ? `Chủ máy từ chối: ${j!.reject_reason}` : j!.message || "Đã hủy lệnh in.") : j!.message || "Máy in báo lỗi. Kiểm tra giấy và nắp máy rồi thử lại."}</p>}
    </li>
  );
}

export default function JobStatusView({ jobs: sent, onBack, onHistory }: { jobs: { id: string; name: string }[]; onBack: () => void; onHistory: () => void }) {
  const q = useQuery({ queryKey: ["jobs", "live"], queryFn: () => api.jobs(50), refetchInterval: 1500 });
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers, refetchInterval: 10000 });
  const byId = new Map((q.data ?? []).map((j) => [j.id, j]));
  const all = sent.map((s) => byId.get(s.id));
  const finished = all.length > 0 && all.every((j) => j && TERMINAL.includes(j.status));
  const waiting = all.some((j) => j?.status === "pending_approval");
  const qc = useQueryClient();
  useEffect(() => { if (finished) qc.invalidateQueries({ queryKey: ["jobs"] }); }, [finished, qc]);

  return (
    <div className="mx-auto max-w-xl space-y-4 pb-6">
      <div>
        <h1 className="text-xl">{finished ? "Đã xử lý xong" : waiting ? "Chờ chủ máy duyệt" : "Đang in"}</h1>
        <p className="text-sm text-pencil" role="status">{finished ? "Lệnh in đã kết thúc." : waiting ? "Bạn không cần giữ trang này. Lệnh sẽ tự chạy khi được duyệt." : "Giữ trang này mở để theo dõi, hoặc quay lại in tiếp."}</p>
      </div>
      <ul className="space-y-3">
        {sent.map((s, i) => <JobCard key={s.id} j={all[i]} name={s.name} printers={printers.data} />)}
      </ul>
      <div className="flex gap-2">
        <button className="btn-primary flex-1" onClick={onBack}>{finished ? "In tiếp" : "Quay lại"}</button>
        <button className="btn-ghost" onClick={onHistory}>Xem lịch sử</button>
      </div>
    </div>
  );
}
