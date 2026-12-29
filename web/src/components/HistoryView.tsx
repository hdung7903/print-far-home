import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Download, RotateCcw } from "lucide-react";
import { api, historyCsvUrl } from "../api";
import type { HistoryFilter, JobStatus } from "../types";
import { Empty, Spinner } from "./ui";
import { cn, nf } from "../util";

const STATUS: Record<JobStatus, { label: string; cls: string }> = {
  pending_approval: { label: "Chờ duyệt", cls: "text-warn-text" }, queued: { label: "Đang chờ", cls: "text-warn-text" },
  sent: { label: "Đã gửi", cls: "text-pencil" }, downloading: { label: "Đang tải", cls: "text-pencil" },
  printing: { label: "Đang in", cls: "text-ink" }, canceling: { label: "Đang hủy", cls: "text-pencil" },
  completed: { label: "Đã in", cls: "text-ok-text" }, failed: { label: "Lỗi", cls: "text-err" }, canceled: { label: "Đã hủy", cls: "text-pencil" },
};
const FMT = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short" });

/** Admin job history: filters, pages and CSV export (docs/CONTRACT-v8.md). */
export default function HistoryView() {
  const qc = useQueryClient();
  const [f, setF] = useState<HistoryFilter>({});
  const [text, setText] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => {
    const t = window.setTimeout(() => { setF((o) => ({ ...o, q: text.trim() })); setPage(1); }, 300);
    return () => window.clearTimeout(t);
  }, [text]);
  const set = (k: keyof HistoryFilter, v: string) => { setF((o) => ({ ...o, [k]: v })); setPage(1); };

  const people = useQuery({ queryKey: ["people"], queryFn: api.people });
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers });
  const h = useQuery({ queryKey: ["history", f, page], queryFn: () => api.history(f, page), placeholderData: (p) => p });
  const retry = useMutation({
    mutationFn: api.queueRetry,
    onSuccess: () => { toast.success("Đã đưa lệnh in vào hàng chờ lại"); qc.invalidateQueries({ queryKey: ["history"] }); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const names = ["Quản trị", "Khách", ...(people.data?.map((p) => p.name) ?? [])];
  const d = h.data;
  const filtered = Object.values(f).some(Boolean);

  return (
    <div className="space-y-4">
      <form className="card grid grid-cols-2 gap-3 p-4 md:grid-cols-3 [&>*]:min-w-0" onSubmit={(e) => e.preventDefault()} role="search" aria-label="Lọc lịch sử">
        <div className="col-span-2 md:col-span-3">
          <label className="label" htmlFor="h-q">Tên file</label>
          <input id="h-q" className="input" type="search" value={text} onChange={(e) => setText(e.target.value)} placeholder="Tìm theo tên file" />
        </div>
        <div>
          <label className="label" htmlFor="h-person">Người in</label>
          <select id="h-person" className="input" value={f.person ?? ""} onChange={(e) => set("person", e.target.value)}>
            <option value="">Tất cả</option>
            {[...new Set(names)].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="h-printer">Máy in</label>
          <select id="h-printer" className="input" value={f.printer ?? ""} onChange={(e) => set("printer", e.target.value)}>
            <option value="">Tất cả</option>
            {printers.data?.map((p) => <option key={`${p.agent_id}/${p.id}`} value={p.id}>{p.name} ({p.agent_name})</option>)}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="h-status">Trạng thái</label>
          <select id="h-status" className="input" value={f.status ?? ""} onChange={(e) => set("status", e.target.value)}>
            <option value="">Tất cả</option>
            <option value="completed">Đã in</option>
            <option value="failed">Lỗi</option>
            <option value="canceled">Đã hủy</option>
            <option value="queued,sent,downloading,printing,canceling">Đang xử lý</option>
            <option value="pending_approval">Chờ duyệt</option>
          </select>
        </div>
        <div>
          <label className="label" htmlFor="h-from">Từ ngày</label>
          <input id="h-from" className="input" type="date" value={f.date_from ?? ""} max={f.date_to || undefined} onChange={(e) => set("date_from", e.target.value)} />
        </div>
        <div>
          <label className="label" htmlFor="h-to">Đến ngày</label>
          <input id="h-to" className="input" type="date" value={f.date_to ?? ""} min={f.date_from || undefined} onChange={(e) => set("date_to", e.target.value)} />
        </div>
        <div className="col-span-2 flex items-end gap-2 md:col-span-1">
          <a className="btn-ghost flex-1" href={historyCsvUrl(f)} download><Download className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Xuất CSV</a>
          {filtered && <button type="button" className="btn-quiet" onClick={() => { setF({}); setText(""); setPage(1); }}>Xóa lọc</button>}
        </div>
      </form>

      {h.isError && <p role="alert" className="text-sm text-err">{(h.error as Error).message}</p>}
      {h.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
      {d && d.items.length === 0 && <Empty title="Không có lệnh in nào">{filtered ? "Thử bỏ bớt bộ lọc." : "Các lần in sẽ hiện ở đây."}</Empty>}
      {d && d.items.length > 0 && (
        <>
          <p className="text-xs text-pencil" role="status" aria-live="polite">{nf(d.total)} lệnh · trang {d.page}/{d.pages}</p>
          <ul className="card divide-y divide-rule">
            {d.items.map((j) => {
              const st = STATUS[j.status] ?? STATUS.queued;
              return (
                <li key={j.id} className="flex items-start gap-2 px-3 py-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-baseline gap-2">
                      <span className="truncate font-medium">{j.kind === "test" ? "Trang in thử" : j.filename}</span>
                      <span className={cn("shrink-0 text-xs font-medium", st.cls)}>{st.label}</span>
                    </div>
                    <div className="text-xs text-pencil">
                      {FMT.format(new Date(j.created_at * 1000))} · {j.person_name || "—"} · {j.printer_id}
                      {j.kind === "file" && <> · {nf(j.pages_estimate ?? j.pages ?? 0)} trang{j.options.color === "color" ? " · màu" : ""}</>}
                    </div>
                    {j.message && <p className={cn("mt-0.5 text-xs", j.status === "failed" ? "text-err" : "text-pencil")}>{j.message}</p>}
                  </div>
                  {j.status === "failed" && (
                    <button className="btn-ghost btn-sm shrink-0" onClick={() => retry.mutate(j.id)} disabled={retry.isPending && retry.variables === j.id}
                      aria-label={`Thử in lại ${j.filename}`}>
                      <RotateCcw className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Thử lại
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
          <nav className="flex items-center justify-between" aria-label="Phân trang">
            <button className="btn-ghost" disabled={page <= 1} onClick={() => setPage(page - 1)}>Trang trước</button>
            <span className="text-sm text-pencil">{d.page}/{d.pages}</span>
            <button className="btn-ghost" disabled={page >= d.pages} onClick={() => setPage(page + 1)}>Trang sau</button>
          </nav>
        </>
      )}
    </div>
  );
}
