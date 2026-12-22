import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Stethoscope, Plus, Trash2, Monitor, Server, Apple, Terminal, AlertTriangle, Loader2, Copy, Check, X, Info, Printer as PrinterIcon } from "lucide-react";
import { api } from "../api";
import type { Agent, CreateAgentResult, Report, Via } from "../types";
import DiagnosticsView from "../components/DiagnosticsView";
import { CapsSummary } from "../components/CapsSummary";
import { ConnIcon, OnlineDot, PrinterBadge } from "../components/Badges";
import { cn, copyText, relTime } from "../util";

function OsIcon({ os }: { os: string }) {
  const c = "h-5 w-5";
  if (os === "windows") return <Monitor className={c} aria-label="Windows" />;
  if (os === "darwin") return <Apple className={c} aria-label="macOS" />;
  if (os === "linux") return <Terminal className={c} aria-label="Linux" />;
  return <Server className={c} aria-label="Máy chủ" />;
}

export default function DevicesPage() {
  const qc = useQueryClient();
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 5000 });
  const [adding, setAdding] = useState(false);
  const [deleting, setDeleting] = useState<Agent | null>(null);

  const del = useMutation({
    mutationFn: (id: string) => api.deleteAgent(id),
    onSuccess: () => { toast.success("Đã xóa máy tính"); setDeleting(null); qc.invalidateQueries({ queryKey: ["agents"] }); qc.invalidateQueries({ queryKey: ["printers"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const [reports, setReports] = useState<Record<string, Report>>({});
  const diag = useMutation({
    mutationFn: (id: string) => api.diagnose(id),
    onSuccess: (r, id) => setReports((p) => ({ ...p, [id]: r })),
    onError: (e: Error) => toast.error(e.message),
  });
  const test = useMutation({
    mutationFn: (v: { a: string; p: string }) => api.testPrint(v.a, v.p),
    onSuccess: () => { toast.success("Đã gửi trang in thử"); qc.invalidateQueries({ queryKey: ["jobs"] }); },
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold">Máy in &amp; thiết bị</h1>
        <button className="btn-primary" onClick={() => setAdding(true)}><Plus className="h-4 w-4" aria-hidden /> Thêm máy tính</button>
      </div>

      <p className="flex items-start gap-2 rounded-xl bg-sky-50 p-3 text-sm text-sky-900 dark:bg-sky-950 dark:text-sky-200">
        <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
        <span>
          <strong>Máy chủ (USB)</strong> là agent tích hợp sẵn: nếu bạn cắm máy Brother trực tiếp vào VPS/máy chủ chạy ứng dụng này, máy in sẽ tự xuất hiện ở đây.
          Với máy tính khác, bấm “Thêm máy tính” để cài agent.
        </span>
      </p>

      {agents.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
      {agents.isError && <p role="alert" className="text-sm text-red-600">{(agents.error as Error).message}</p>}

      <ul className="space-y-4">
        {agents.data?.map((a) => (
          <li key={a.id} className="card p-4">
            <div className="flex items-start gap-3">
              <div className="mt-0.5 text-slate-500"><OsIcon os={a.os} /></div>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <h2 className="font-semibold">{a.name}</h2>
                  <OnlineDot online={a.online} />
                </div>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  {a.hostname || "chưa kết nối"}{a.version && ` · v${a.version}`} · {a.online ? "đang kết nối" : `thấy lần cuối ${relTime(a.last_seen)}`}
                </p>
              </div>
              <button className="btn-ghost !min-h-[36px] !px-3" disabled={!a.online || (diag.isPending && diag.variables === a.id)} onClick={() => diag.mutate(a.id)}
                title={a.online ? undefined : "Máy tính đang offline"}>
                {diag.isPending && diag.variables === a.id ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Stethoscope className="h-4 w-4" aria-hidden />} Chẩn đoán
              </button>
              {a.id !== "local" && (
                <button className="btn-danger !min-h-[36px] !px-3" onClick={() => setDeleting(a)} aria-label={`Xóa ${a.name}`}>
                  <Trash2 className="h-4 w-4" aria-hidden />
                </button>
              )}
            </div>

            <ul className="mt-3 space-y-2">
              {a.printers.length === 0 && (
                <li className="rounded-xl bg-slate-50 p-3 text-sm text-slate-500 dark:bg-slate-950 dark:text-slate-400">
                  Chưa phát hiện máy in. Hãy cắm máy Brother vào máy tính này qua USB và bật nguồn.
                </li>
              )}
              {a.printers.map((p) => (
                <li key={p.id} className="rounded-xl border border-slate-200 p-3 dark:border-slate-800">
                  <div className="flex flex-wrap items-center gap-2">
                    <ConnIcon c={p.connection} className="h-4 w-4 text-slate-500" />
                    <span className="font-medium">{p.name}</span>
                    <PrinterBadge printer={p} />
                    <span className="flex-1" />
                    <button
                      className="btn-ghost !min-h-[34px] !px-3"
                      disabled={test.isPending || p.state === "no_driver"}
                      onClick={() => test.mutate({ a: a.id, p: p.id })}
                    >
                      <PrinterIcon className="h-4 w-4" aria-hidden /> In thử
                    </button>
                  </div>
                  <div className="mt-1 text-xs text-slate-500 dark:text-slate-400">{p.model}</div>
                  <div className="mt-1"><CapsSummary caps={p.capabilities} /></div>
                  {p.state === "no_driver" && (
                    <p className="mt-2 flex items-start gap-2 text-sm text-amber-700 dark:text-amber-300">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                      <span>Đã phát hiện máy Brother nhưng chưa có driver{p.message && <> — {p.message}</>}</span>
                    </p>
                  )}
                  {p.state !== "no_driver" && p.message && <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{p.message}</p>}
                </li>
              ))}
            </ul>
            {diag.isPending && diag.variables === a.id && (
              <p role="status" className="mt-3 text-sm text-slate-500">Đang chẩn đoán, có thể mất tới 60 giây…</p>
            )}
            {reports[a.id] && (
              <div className="mt-3">
                <DiagnosticsView report={reports[a.id]} />
              </div>
            )}
          </li>
        ))}
      </ul>

      {adding && <AddDialog onClose={() => { setAdding(false); qc.invalidateQueries({ queryKey: ["agents"] }); }} />}

      {deleting && (
        <Modal title="Xóa máy tính" onClose={() => setDeleting(null)}>
          <p className="text-sm">Xóa “{deleting.name}”? Các máy in của máy này sẽ biến mất và agent sẽ không kết nối được nữa.</p>
          <div className="mt-4 flex justify-end gap-2">
            <button className="btn-ghost" onClick={() => setDeleting(null)}>Hủy</button>
            <button className="btn bg-red-600 text-white hover:bg-red-700" disabled={del.isPending} onClick={() => del.mutate(deleting.id)}>
              {del.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Xóa
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/50 p-0 sm:items-center sm:p-4" onClick={onClose}>
      <div
        role="dialog" aria-modal="true" aria-label={title}
        className="card max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-b-none p-5 sm:rounded-b-2xl"
        onClick={(e) => e.stopPropagation()}
        onKeyDown={(e) => e.key === "Escape" && onClose()}
      >
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-lg font-semibold">{title}</h2>
          <button onClick={onClose} className="rounded-lg p-2 hover:bg-slate-100 dark:hover:bg-slate-800" aria-label="Đóng"><X className="h-4 w-4" /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

type Tab = "linux" | "windows" | "docker";
const TABS: { id: Tab; label: string }[] = [
  { id: "linux", label: "Linux / macOS" },
  { id: "windows", label: "Windows (PowerShell)" },
  { id: "docker", label: "Docker" },
];

function AddDialog({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState("");
  const [res, setRes] = useState<CreateAgentResult | null>(null);
  const [tab, setTab] = useState<Tab>("linux");
  const [via, setVia] = useState<Via | null>(null);
  const targets = useQuery({ queryKey: ["install-targets"], queryFn: api.installTargets, staleTime: 30_000 });
  const t = targets.data;
  const chosen: Via | null = via ?? (t ? (t.public.available ? "public" : t.tailscale.available ? "tailscale" : null) : null);
  const create = useMutation({
    mutationFn: () => api.createAgent(name.trim(), chosen ?? undefined),
    onSuccess: setRes,
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <Modal title="Thêm máy tính" onClose={onClose}>
      {!res ? (
        <form onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }} className="space-y-4">
          <p className="text-sm text-slate-600 dark:text-slate-300">
            Cắm máy Brother vào máy tính này qua USB, chạy lệnh bên dưới, agent sẽ tự nhận máy in và kết nối về đây — không cần mở port.
          </p>
          <div>
            <label className="label" htmlFor="agent-name">Tên máy tính</label>
            <input id="agent-name" className="input" autoFocus placeholder="Ví dụ: PC phòng khách" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <fieldset>
            <legend className="label">Máy này kết nối về máy chủ qua</legend>
            {targets.isLoading && <p className="text-sm text-slate-500"><Loader2 className="inline h-4 w-4 animate-spin" aria-hidden /> Đang kiểm tra…</p>}
            {t && (
              <div className="space-y-2">
                {([
                  ["tailscale", "Tailscale", "Máy cắm máy in nằm cùng tailnet với máy chủ. Không cần tên miền hay HTTPS."],
                  ["public", "Tên miền công khai", "Máy cắm máy in ở bất kỳ đâu có Internet, qua PUBLIC_URL (HTTPS)."],
                ] as const).map(([id, label, desc]) => {
                  const o = t[id];
                  return (
                    <label key={id} className={cn("flex gap-3 rounded-xl border p-3 text-sm dark:border-slate-700",
                      o.available ? "cursor-pointer" : "opacity-60", chosen === id && "border-indigo-500 ring-1 ring-indigo-500")}>
                      <input type="radio" name="via" className="mt-1" disabled={!o.available} checked={chosen === id} onChange={() => setVia(id)} />
                      <span>
                        <span className="font-medium">{label}</span>
                        {o.url && <span className="ml-2 font-mono text-xs text-slate-500">{o.url}</span>}
                        <span className="block text-slate-500 dark:text-slate-400">{o.available ? desc : o.reason}</span>
                      </span>
                    </label>
                  );
                })}
              </div>
            )}
            {targets.isError && <p className="text-sm text-red-600">{(targets.error as Error).message}</p>}
          </fieldset>
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-ghost" onClick={onClose}>Hủy</button>
            <button className="btn-primary" disabled={!name.trim() || !chosen || create.isPending}>
              {create.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Tạo
            </button>
          </div>
        </form>
      ) : (
        <div className="space-y-4">
          <p className="text-sm text-slate-600 dark:text-slate-300">
            Cắm máy Brother vào máy tính này qua USB, chạy lệnh bên dưới, agent sẽ tự nhận máy in và kết nối về đây — không cần mở port.
          </p>
          <div>
            <div className="label">Token (chỉ hiển thị một lần, hãy lưu lại)</div>
            <CopyBlock text={res.token} />
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Kết nối qua {res.via === "tailscale" ? "Tailscale" : "tên miền công khai"}: <span className="font-mono">{res.server_url}</span>
            {res.via === "tailscale" && " — máy cắm máy in phải đang bật Tailscale và cùng tailnet."}
          </p>
          <div>
            <div role="tablist" className="mb-2 flex gap-1 rounded-xl bg-slate-100 p-1 dark:bg-slate-800">
              {TABS.map((t) => (
                <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
                  className={cn("flex-1 rounded-lg px-2 py-1.5 text-sm font-medium", tab === t.id ? "bg-white shadow dark:bg-slate-900" : "text-slate-500")}>
                  {t.label}
                </button>
              ))}
            </div>
            <div role="tabpanel"><CopyBlock text={res.install[tab]} /></div>
            {tab === "windows" && (
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
                Mở PowerShell (Run as administrator không bắt buộc) rồi dán lệnh
              </p>
            )}
            <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">
              Token nằm ngay trong lệnh cài đặt, vì vậy đừng chia sẻ lệnh này cho người khác.
            </p>
          </div>
          <div className="flex justify-end"><button className="btn-primary" onClick={onClose}>Xong</button></div>
        </div>
      )}
    </Modal>
  );
}

function CopyBlock({ text }: { text: string }) {
  const [ok, setOk] = useState(false);
  const copy = async () => {
    if (await copyText(text)) { setOk(true); toast.success("Đã sao chép"); setTimeout(() => setOk(false), 1500); }
    else toast.error("Không sao chép được, hãy chọn và copy thủ công");
  };
  return (
    <div className="relative">
      <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-xl bg-slate-900 p-3 pr-12 font-mono text-xs text-slate-100">{text}</pre>
      <button onClick={copy} aria-label="Sao chép" className="absolute right-2 top-2 rounded-lg bg-slate-700 p-2 text-white hover:bg-slate-600">
        {ok ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
      </button>
    </div>
  );
}
