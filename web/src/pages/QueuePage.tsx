import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { ArrowDown, ArrowUp, ArrowRightLeft, Pause, Play, X } from "lucide-react";
import { api } from "../api";
import type { Printer, PrinterQueue, QueueJob } from "../types";
import { Empty, PageTitle, Sheet, Spinner } from "../components/ui";
import { OnlineDot } from "../components/Badges";
import { cn, nf, timeOfDay } from "../util";

const ACTIVE_LABEL: Record<string, string> = { sent: "Đã gửi", downloading: "Đang tải", printing: "Đang in", canceling: "Đang hủy" };

function PrinterQueueCard({ q, printers, onMove }: { q: PrinterQueue; printers: Printer[]; onMove: (j: QueueJob, from: PrinterQueue) => void }) {
  const qc = useQueryClient();
  const refresh = () => { qc.invalidateQueries({ queryKey: ["queue"] }); qc.invalidateQueries({ queryKey: ["printers"] }); };
  const fail = (e: Error) => toast.error(e.message);
  const pause = useMutation({
    mutationFn: () => (q.paused ? api.queueResume : api.queuePause)(q.agent_id, q.printer_id),
    onSuccess: () => { toast.success(q.paused ? "Đã tiếp tục in" : "Đã tạm dừng máy in"); refresh(); },
    onError: fail,
  });
  const cancelAll = useMutation({
    mutationFn: () => api.queueCancelAll(q.agent_id, q.printer_id),
    onSuccess: (r) => { toast.success(`Đã hủy ${r.canceled} lệnh đang chờ`); refresh(); },
    onError: fail,
  });
  const reorder = useMutation({
    mutationFn: (v: { id: string; dir: "up" | "down" }) => api.queueReorder(v.id, v.dir),
    onSuccess: refresh, onError: (e: Error) => { fail(e); refresh(); },
  });
  const cancel = useMutation({
    mutationFn: api.cancelJob,
    onSuccess: () => { toast.success("Đã hủy lệnh in"); refresh(); }, onError: fail,
  });
  const n = q.queued.length;
  const canSort = n > 1;

  return (
    <section className="card" aria-label={`Hàng chờ ${q.name}`}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-rule px-4 py-3">
        <div className="min-w-0 flex-1">
          <h2 className="flex items-center gap-2 text-lg">
            <span className="truncate">{q.name}</span>
            {q.paused && <span className="badge tone-warn">Tạm dừng</span>}
          </h2>
          <div className="flex items-center gap-2 text-xs text-pencil"><span className="truncate">{q.agent_name}</span><OnlineDot online={q.online} /></div>
        </div>
        <div className="flex gap-2">
          <button className={q.paused ? "btn-primary" : "btn-ghost"} onClick={() => pause.mutate()} disabled={pause.isPending}
            aria-pressed={q.paused}>
            {q.paused ? <Play className="h-4 w-4" aria-hidden strokeWidth={1.75} /> : <Pause className="h-4 w-4" aria-hidden strokeWidth={1.75} />}
            {q.paused ? "Tiếp tục" : "Tạm dừng"}
          </button>
          <button className="btn-ghost" disabled={n === 0 || cancelAll.isPending}
            onClick={() => { if (confirm(`Hủy cả ${n} lệnh đang chờ của ${q.name}? Không hoàn tác được.`)) cancelAll.mutate(); }}>
            Hủy cả hàng chờ
          </button>
        </div>
      </div>
      {q.paused && <p className="border-b border-rule bg-warn-soft px-4 py-2 text-sm text-warn-text">Đang tạm dừng: lệnh mới vẫn vào hàng chờ nhưng chưa gửi tới máy tính. Bấm Tiếp tục để in theo thứ tự.</p>}

      {q.active.length > 0 && (
        <ul className="divide-y divide-rule border-b border-rule">
          {q.active.map((j) => (
            <li key={j.id} className="flex items-center gap-3 px-4 py-3">
              <span className="w-7 shrink-0 text-center text-sm text-pencil" aria-hidden>•</span>
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium">{j.kind === "test" ? "Trang in thử" : j.filename}</div>
                <div className="text-xs text-pencil">{j.person_name} · {nf(j.pages_estimate)} trang</div>
              </div>
              <span className={cn("shrink-0 text-xs font-medium", j.status === "printing" ? "text-ink" : "text-pencil")}>{ACTIVE_LABEL[j.status] ?? j.status}</span>
            </li>
          ))}
        </ul>
      )}

      {n === 0 ? (
        <p className="px-4 py-4 text-sm text-pencil">Không có lệnh nào đang chờ.</p>
      ) : (
        <>
          {!q.paused && canSort && <p className="px-4 pt-3 text-xs text-pencil">Tạm dừng máy in trước khi sắp xếp: lệnh đang chờ sẽ được gửi đi ngay khi máy tính trực tuyến.</p>}
          <ol className="divide-y divide-rule">
            {q.queued.map((j, i) => (
              <li key={j.id} className="flex items-center gap-2 px-4 py-2">
                <span className="w-7 shrink-0 text-center text-sm font-semibold tabular-nums" aria-label={`Thứ ${j.position}`}>{j.position}</span>
                <div className="min-w-0 flex-1">
                  <div className="truncate font-medium">{j.kind === "test" ? "Trang in thử" : j.filename}</div>
                  <div className="text-xs text-pencil">{j.person_name} · {nf(j.pages_estimate)} trang · {timeOfDay(j.created_at)}</div>
                </div>
                <div className="flex shrink-0 items-center">
                  <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" aria-label={`Đưa ${j.filename} lên trước`} disabled={i === 0 || reorder.isPending}
                    onClick={() => reorder.mutate({ id: j.id, dir: "up" })}><ArrowUp className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
                  <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" aria-label={`Đưa ${j.filename} xuống sau`} disabled={i === n - 1 || reorder.isPending}
                    onClick={() => reorder.mutate({ id: j.id, dir: "down" })}><ArrowDown className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
                  {printers.length > 1 && (
                    <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" aria-label={`Chuyển ${j.filename} sang máy in khác`} onClick={() => onMove(j, q)}>
                      <ArrowRightLeft className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
                  )}
                  <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-err" aria-label={`Hủy ${j.filename}`} disabled={cancel.isPending}
                    onClick={() => cancel.mutate(j.id)}><X className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
                </div>
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}

function MoveSheet({ job, from, printers, onClose }: { job: QueueJob | null; from: PrinterQueue | null; printers: Printer[]; onClose: () => void }) {
  const qc = useQueryClient();
  const move = useMutation({
    mutationFn: (t: Printer) => api.queueMove(job!.id, t.agent_id, t.id),
    onSuccess: () => { toast.success("Đã chuyển lệnh in"); qc.invalidateQueries({ queryKey: ["queue"] }); onClose(); },
    onError: (e: Error) => toast.error(e.message),
  });
  const targets = printers.filter((p) => !(from && p.agent_id === from.agent_id && p.id === from.printer_id));
  return (
    <Sheet open={!!job} onClose={onClose} title="Chuyển sang máy in khác">
      <p className="mb-3 truncate text-sm text-pencil">{job?.filename}</p>
      <ul className="-my-1 divide-y divide-rule">
        {targets.map((p) => {
          const other = from && p.agent_id !== from.agent_id;
          const blocked = !!other && !p.online;
          return (
            <li key={`${p.agent_id}/${p.id}`}>
              <button className="flex min-h-[52px] w-full items-center justify-between gap-3 text-left disabled:opacity-50" disabled={blocked || move.isPending}
                onClick={() => move.mutate(p)}>
                <span className="min-w-0"><span className="block truncate font-medium">{p.name}</span>
                  <span className="block truncate text-xs text-pencil">{p.agent_name}{p.paused ? " · đang tạm dừng" : ""}{blocked ? " · ngoại tuyến" : ""}</span></span>
                {move.isPending && move.variables === p && <Spinner className="h-4 w-4 text-pencil" />}
              </button>
            </li>
          );
        })}
      </ul>
      <p className="mt-3 text-xs text-pencil">Máy in mới phải hỗ trợ màu, hai mặt và khổ giấy của lệnh này. Máy tính khác chỉ nhận được khi đang trực tuyến.</p>
    </Sheet>
  );
}

export default function QueuePage() {
  const queue = useQuery({ queryKey: ["queue"], queryFn: api.queue, refetchInterval: 4000 });
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers });
  const [moving, setMoving] = useState<{ job: QueueJob; from: PrinterQueue } | null>(null);
  const list = queue.data ?? [];
  const busy = list.filter((q) => q.queued.length || q.active.length || q.paused);
  const idle = list.filter((q) => !busy.includes(q));

  return (
    <div className="mx-auto max-w-3xl">
      <PageTitle aside={queue.isFetching && queue.data ? <Spinner className="h-4 w-4 text-pencil" /> : undefined}>Hàng chờ</PageTitle>
      {queue.isLoading && <Spinner className="h-5 w-5 text-pencil" />}
      {queue.isError && <p role="alert" className="text-sm text-err">{(queue.error as Error).message}</p>}
      {queue.data && list.length === 0 && <Empty title="Chưa có máy in nào">Ghép nối máy tính ở trang Thiết bị.</Empty>}
      <div className="space-y-4">
        {busy.map((q) => (
          <PrinterQueueCard key={`${q.agent_id}/${q.printer_id}`} q={q} printers={printers.data ?? []} onMove={(job, from) => setMoving({ job, from })} />
        ))}
        {idle.length > 0 && (
          <section className="card" aria-label="Máy in không có lệnh chờ">
            <ul className="divide-y divide-rule">
              {idle.map((q) => (
                <PausableRow key={`${q.agent_id}/${q.printer_id}`} q={q} />
              ))}
            </ul>
          </section>
        )}
      </div>
      <MoveSheet job={moving?.job ?? null} from={moving?.from ?? null} printers={printers.data ?? []} onClose={() => setMoving(null)} />
    </div>
  );
}

function PausableRow({ q }: { q: PrinterQueue }) {
  const qc = useQueryClient();
  const pause = useMutation({
    mutationFn: () => api.queuePause(q.agent_id, q.printer_id),
    onSuccess: () => { toast.success("Đã tạm dừng máy in"); qc.invalidateQueries({ queryKey: ["queue"] }); qc.invalidateQueries({ queryKey: ["printers"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  return (
    <li className="flex items-center gap-3 px-4 py-3">
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium">{q.name}</div>
        <div className="text-xs text-pencil">{q.agent_name} · Không có lệnh chờ</div>
      </div>
      <button className="btn-ghost btn-sm" onClick={() => pause.mutate()} disabled={pause.isPending} aria-label={`Tạm dừng ${q.name}`}>
        <Pause className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Tạm dừng
      </button>
    </li>
  );
}
