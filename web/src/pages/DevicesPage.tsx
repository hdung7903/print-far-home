import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Stethoscope, ScrollText, Plus, Trash2, Monitor, Server, Apple, Terminal, AlertTriangle, Loader2, Download, Copy, Check, Info, Printer as PrinterIcon } from "lucide-react";
import { api } from "../api";
import type { Agent, CreateAgentResult, Job, PairLookup, PairNetwork, PairingRequest, Report, Via } from "../types";
import { Sheet } from "../components/ui";
import DiagnosticsView from "../components/DiagnosticsView";
import AntivirusStatus from "../components/AntivirusStatus";
import AgentLogsSheet from "../components/AgentLogsSheet";
import { CapsSummary } from "../components/CapsSummary";
import { SupplyStatus } from "../components/SupplyStatus";
import { ConnIcon, OnlineDot, PrinterBadge } from "../components/Badges";
import { cn, copyText, relTime } from "../util";

function OsIcon({ os }: { os: string }) {
  const c = "h-5 w-5";
  if (os === "windows") return <Monitor className={c} aria-label="Windows" />;
  if (os === "darwin") return <Apple className={c} aria-label="macOS" />;
  if (os === "linux") return <Terminal className={c} aria-label="Linux" />;
  return <Server className={c} aria-label="Máy chủ" />;
}

/** Outcome of the last "In thử" on a printer: red with the agent's message when it failed. */
function TestResult({ job, pending, onLogs }: { job?: Job; pending: boolean; onLogs?: () => void }) {
  if (!job) return pending ? <p role="status" className="mt-2 text-sm text-pencil">In thử: đang chờ kết quả…</p> : null;
  if (job.status === "completed") return <p role="status" className="mt-2 text-sm text-ok-text">In thử: máy in đã nhận và in xong.</p>;
  if (job.status === "failed") return (
      <p role="alert" className="mt-2 text-sm text-err">
        In thử lỗi: {job.message || "không rõ lý do"}
        {onLogs && <> · <button type="button" className="underline underline-offset-2" onClick={onLogs}>Xem nhật ký</button></>}
      </p>
    );
  if (job.status === "canceled") return <p className="mt-2 text-sm text-pencil">In thử đã bị hủy.</p>;
  return (
    <p role="status" className={cn("mt-2 text-sm", job.message ? "text-warn-text" : "text-pencil")}>
      In thử: đang xử lý{job.message ? ` — ${job.message}` : "…"}
    </p>
  );
}

export default function DevicesPage() {
  const qc = useQueryClient();
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 5000 });
  const upd = useMutation({
    mutationFn: (id: string) => api.updateAgent(id),
    onSuccess: (r) => { toast.success(`Đã gửi lệnh cập nhật lên ${r.version}. Agent sẽ cập nhật khi không in và tự khởi động lại.`); qc.invalidateQueries({ queryKey: ["agents"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const [adding, setAdding] = useState(false);
  const [approving, setApproving] = useState<PairingRequest | null>(null);
  const [deleting, setDeleting] = useState<Agent | null>(null);
  const [logsFor, setLogsFor] = useState<Agent | null>(null);

  const del = useMutation({
    mutationFn: (id: string) => api.deleteAgent(id),
    onSuccess: () => { toast.success("Đã xóa máy tính"); setDeleting(null); qc.invalidateQueries({ queryKey: ["agents"] }); qc.invalidateQueries({ queryKey: ["printers"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const pairingQ = useQuery({ queryKey: ["pairing"], queryFn: api.pairing, refetchInterval: 3000 });
  const pending = { data: pairingQ.data?.requests };
  const openUntil = pairingQ.data?.open_until ?? null;
  const openWin = useMutation({
    mutationFn: api.openPairing,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["pairing"] }),
    onError: (e: Error) => toast.error(e.message),
  });
  const reject = useMutation({
    mutationFn: (id: string) => api.rejectPairing(id),
    onSuccess: () => { toast.success("Đã từ chối yêu cầu"); qc.invalidateQueries({ queryKey: ["pairing"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const [reports, setReports] = useState<Record<string, Report>>({});
  const diag = useMutation({
    mutationFn: (id: string) => api.diagnose(id),
    onSuccess: (r, id) => setReports((p) => ({ ...p, [id]: r })),
    onError: (e: Error) => toast.error(e.message),
  });
  // Last test print per printer: the job is polled so the real outcome (not just "sent") is shown.
  const [testJobs, setTestJobs] = useState<Record<string, string>>({});
  const test = useMutation({
    mutationFn: (v: { a: string; p: string }) => api.testPrint(v.a, v.p),
    onSuccess: (r, v) => {
      toast.success("Đã gửi trang in thử, đang chờ kết quả từ máy in");
      setTestJobs((m) => ({ ...m, [`${v.a}/${v.p}`]: r.job.id }));
      qc.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (e: Error) => toast.error(e.message),
  });
  const watching = Object.keys(testJobs).length > 0;
  const jobs = useQuery({ queryKey: ["jobs"], queryFn: () => api.jobs(50), enabled: watching, refetchInterval: watching ? 3000 : false });

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h1 className="text-xl">Máy in &amp; thiết bị</h1>
        <button className="btn-primary" onClick={() => setAdding(true)}><Plus className="h-4 w-4" aria-hidden /> Thêm máy tính</button>
      </div>

      <AntivirusStatus />

      <p className="flex items-start gap-2 rounded-xl bg-sunken p-3 text-sm text-graphite">
        <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
        <span>
          <strong>Máy chủ (USB)</strong> là agent tích hợp sẵn: nếu bạn cắm máy Brother trực tiếp vào VPS/máy chủ chạy ứng dụng này, máy in sẽ tự xuất hiện ở đây.
          Với máy tính khác, bấm “Thêm máy tính” để cài agent.
        </span>
      </p>

      {(!!pending.data?.length || openUntil) && !adding && (
        <section className="card border-ink p-4" aria-label="Máy đang chờ ghép nối">
          <h2 className="mb-2 flex items-center gap-2 font-semibold"><Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Máy đang chờ ghép nối</h2>
          <div className="mb-2 flex flex-wrap items-center gap-2 text-sm text-pencil">
            <span>{openUntil ? `Đang mở ghép nối đến ${hhmm(openUntil)}` : "Ghép nối đang đóng: máy lạ không gửi được yêu cầu."}</span>
            <button className="btn-ghost btn-sm" disabled={openWin.isPending} onClick={() => openWin.mutate()}>Mở ghép nối 10 phút</button>
          </div>
          <PendingList items={pending.data ?? []} onApprove={setApproving} onReject={(r) => reject.mutate(r.pair_id)} busy={reject.isPending} />
        </section>
      )}

      {agents.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
      {agents.isError && <p role="alert" className="text-sm text-err">{(agents.error as Error).message}</p>}

      <ul className="space-y-4">
        {agents.data?.map((a) => (
          <li key={a.id} className="card p-4">
            <div className="flex items-start gap-3">
              <div className="mt-0.5 text-pencil"><OsIcon os={a.os} /></div>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <h2 className="font-semibold">{a.name}</h2>
                  <OnlineDot online={a.online} />
                </div>
                <p className="text-xs text-pencil">
                  {a.hostname || "chưa kết nối"}{a.version && ` · v${a.version}`} · {a.online ? "đang kết nối" : `thấy lần cuối ${relTime(a.last_seen)}`}
                </p>
                {a.update_available && (
                  <p className="mt-1 text-xs text-warn-text">Có bản mới {a.bundled_version}{a.online ? "" : " (sẽ cập nhật khi máy kết nối lại)"}</p>
                )}
                {a.last_update_at && (
                  <p className={cn("mt-1 text-xs", a.last_update_error ? "text-err" : "text-pencil")}>
                    Cập nhật gần nhất {relTime(a.last_update_at)}: {a.last_update_error || "thành công"}
                  </p>
                )}
              </div>
              {a.update_available && (
                <button className="btn-ghost btn-sm" disabled={!a.online || (upd.isPending && upd.variables === a.id)} onClick={() => upd.mutate(a.id)}
                  title={a.online ? undefined : "Máy tính đang offline"}>
                  {upd.isPending && upd.variables === a.id ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Download className="h-4 w-4" aria-hidden />} Cập nhật ngay
                </button>
              )}
              <button className="btn-ghost btn-sm" disabled={!a.online || (diag.isPending && diag.variables === a.id)} onClick={() => diag.mutate(a.id)}
                title={a.online ? undefined : "Máy tính đang offline"}>
                {diag.isPending && diag.variables === a.id ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Stethoscope className="h-4 w-4" aria-hidden />} Chẩn đoán
              </button>
              <button className="btn-ghost btn-sm" disabled={!a.online} onClick={() => setLogsFor(a)}
                title={a.online ? undefined : "Máy tính đang offline"}>
                <ScrollText className="h-4 w-4" aria-hidden /> Nhật ký
              </button>
              {a.id !== "local" && (
                <button className="btn-danger btn-sm" onClick={() => setDeleting(a)} aria-label={`Xóa ${a.name}`}>
                  <Trash2 className="h-4 w-4" aria-hidden />
                </button>
              )}
            </div>

            <ul className="mt-3 divide-y divide-rule border-t border-rule">
              {a.printers.length === 0 && (
                <li className="rounded-xl bg-sunken p-3 text-sm text-pencil">
                  Chưa phát hiện máy in. Hãy cắm máy Brother vào máy tính này qua USB và bật nguồn.
                </li>
              )}
              {a.printers.map((p) => (
                <li key={p.id} className="py-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <ConnIcon c={p.connection} className="h-4 w-4 text-pencil" />
                    <span className="font-medium">{p.name}</span>
                    <PrinterBadge printer={p} />
                    {p.driver_generic && <span className="badge tone-warn">Driver chung</span>}
                    <span className="flex-1" />
                    <button
                      className="btn-ghost btn-sm"
                      disabled={test.isPending || p.state === "no_driver"}
                      onClick={() => test.mutate({ a: a.id, p: p.id })}
                    >
                      <PrinterIcon className="h-4 w-4" aria-hidden /> In thử
                    </button>
                  </div>
                  <div className="mt-1 text-xs text-pencil">{p.model}</div>
                  <div className="mt-1"><CapsSummary caps={p.capabilities} /></div>
                  <SupplyStatus report={p.status} />
                  {p.state === "no_driver" && (
                    <p className="mt-2 flex items-start gap-2 text-sm text-warn-text">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                      <span>Đã phát hiện máy Brother nhưng chưa có driver{p.message && <> — {p.message}</>}</span>
                    </p>
                  )}
                  {p.driver_generic && (
                    <p className="mt-2 flex items-start gap-2 text-sm text-warn-text">
                      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
                      <span>{p.driver_hint || "Đang dùng driver chung: in được cơ bản nhưng có thể thiếu tính năng hoặc in sai. Cài driver chính hãng từ support.brother.com, agent tự nhận lại."}</span>
                    </p>
                  )}
                  <TestResult job={jobs.data?.find((j) => j.id === testJobs[`${a.id}/${p.id}`])} pending={!!testJobs[`${a.id}/${p.id}`] && !jobs.data}
                    onLogs={a.online ? () => setLogsFor(a) : undefined} />
                  {p.state !== "no_driver" && p.message && <p className="mt-1 text-xs text-pencil">{p.message}</p>}
                </li>
              ))}
            </ul>
            {diag.isPending && diag.variables === a.id && (
              <p role="status" className="mt-3 text-sm text-pencil">Đang chẩn đoán, có thể mất tới 60 giây…</p>
            )}
            {reports[a.id] && (
              <div className="mt-3">
                <DiagnosticsView report={reports[a.id]} />
              </div>
            )}
          </li>
        ))}
      </ul>

      {logsFor && <AgentLogsSheet agent={logsFor} onClose={() => setLogsFor(null)} />}

      {adding && <AddDialog pending={pending.data ?? []} onReject={(r) => reject.mutate(r.pair_id)}
        onClose={() => { setAdding(false); qc.invalidateQueries({ queryKey: ["agents"] }); qc.invalidateQueries({ queryKey: ["pairing"] }); }} />}

      {approving && !adding && (
        <Modal title="Nhập mã ghép nối" onClose={() => setApproving(null)}>
          <p className="mb-3 text-sm text-pencil">
            Nhập mã đang hiển thị trên máy <strong>{approving.hostname || approving.ip}</strong>.
          </p>
          <ApproveForm defaultName={approving.hostname} onDone={() => { setApproving(null); qc.invalidateQueries({ queryKey: ["pairing"] }); qc.invalidateQueries({ queryKey: ["agents"] }); }} onCancel={() => setApproving(null)} />
        </Modal>
      )}

      {deleting && (
        <Modal title="Xóa máy tính" onClose={() => setDeleting(null)}>
          <p className="text-sm">Xóa “{deleting.name}”? Các máy in của máy này sẽ biến mất và agent sẽ không kết nối được nữa.</p>
          <div className="mt-4 flex justify-end gap-2">
            <button className="btn-ghost" onClick={() => setDeleting(null)}>Hủy</button>
            <button className="btn bg-err text-on-ink hover:opacity-90" disabled={del.isPending} onClick={() => del.mutate(deleting.id)}>
              {del.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Xóa
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return <Sheet open onClose={onClose} title={title} wide>{children}</Sheet>;
}

type Tab = "linux" | "windows" | "docker";
const TABS: { id: Tab; label: string }[] = [
  { id: "linux", label: "Linux / macOS" },
  { id: "windows", label: "Windows (PowerShell)" },
  { id: "docker", label: "Docker" },
];

function PendingList({ items, onApprove, onReject, busy }: {
  items: PairingRequest[]; onApprove: (r: PairingRequest) => void; onReject: (r: PairingRequest) => void; busy: boolean;
}) {
  return (
    <ul className="space-y-2">
      {items.map((r) => (
        <li key={r.pair_id} className="flex flex-wrap items-center gap-3 rounded-xl border border-rule p-3">
          <div className="min-w-0 flex-1">
            <div className="font-medium">{r.hostname || "Máy không tên"}</div>
            <div className="text-xs text-pencil">{r.os || "?"} · {r.ip} · {relTime(r.created_at)}</div>
          </div>
          <button className="btn-primary btn-sm" onClick={() => onApprove(r)}>Nhập mã</button>
          <button className="btn-ghost btn-sm" disabled={busy} onClick={() => onReject(r)}>Từ chối</button>
        </li>
      ))}
    </ul>
  );
}

const hhmm = (ts: number) => new Date(ts * 1000).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });

const NETWORK_LABEL: Record<PairNetwork, string> = {
  tailnet: "Tailscale (tailnet của bạn)", loopback: "Chính máy chủ này (localhost)", lan: "Mạng nội bộ (LAN)", cgnat: "Dải 100.64/10 (chưa xác minh là Tailscale)", public: "Internet công khai",
};

function fmtCode(v: string) {
  const c = v.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 8);
  return c.length > 4 ? `${c.slice(0, 4)}-${c.slice(4)}` : c;
}

function ApproveForm({ defaultName = "", onDone, onCancel }: { defaultName?: string; onDone: () => void; onCancel?: () => void }) {
  const [code, setCode] = useState("");
  const [name, setName] = useState(defaultName);
  const [found, setFound] = useState<PairLookup | null>(null);
  const [replace, setReplace] = useState(true);
  const lookup = useMutation({
    mutationFn: () => api.lookupPairing(code),
    onSuccess: (r) => { setFound(r); setReplace(!!r.existing_agent && (r.network === "tailnet" || r.network === "loopback" || r.network === "lan")); },
    onError: (e: Error) => toast.error(e.message),
  });
  const approve = useMutation({
    mutationFn: (r: PairLookup) =>
      api.approvePairing(r.pair_id, code, replace && r.existing_agent ? undefined : name.trim(), replace ? r.existing_agent?.id : undefined),
    onSuccess: (r) => { toast.success(`Đã ghép nối “${r.agent.name}”`); onDone(); },
    onError: (e: Error) => { toast.error(e.message); setFound(null); },
  });
  if (found) {
    return (
      <div className="space-y-3" aria-label="Xác nhận ghép nối">
        <div className="rounded-xl border border-rule p-3 text-sm">
          <div className="text-base font-semibold">{found.hostname || "Máy không tên"}</div>
          <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-pencil">
            <dt>Hệ điều hành</dt><dd>{found.os || "?"} {found.version && `(agent ${found.version})`}</dd>
            <dt>Địa chỉ IP</dt><dd className="font-mono">{found.ip}</dd>
            <dt>Kết nối từ</dt><dd>{NETWORK_LABEL[found.network]}</dd>
          </dl>
        </div>
        {(found.network === "public" || found.network === "cgnat") && (
          <p role="alert" className="rounded-xl border-2 border-err bg-err-soft p-3 text-sm font-semibold text-err">
            Máy này kết nối từ Internet công khai — chỉ duyệt nếu bạn chắc chắn đây là máy của bạn.
          </p>
        )}
        {found.existing_agent ? (
          <label className="flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
            <span>Thay thế máy cũ <strong>{found.existing_agent.name}</strong> (giữ tên và lịch sử, token cũ bị thu hồi)</span>
          </label>
        ) : null}
        {!(replace && found.existing_agent) && (
          <div>
            <label className="label" htmlFor="pair-name">Tên máy tính (tuỳ chọn)</label>
            <input id="pair-name" className="input" placeholder="Mặc định: tên máy" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-ghost" onClick={() => setFound(null)}>Quay lại</button>
          <button type="button" className={(found.network === "public" || found.network === "cgnat") ? "btn-primary !bg-err" : "btn-primary"} disabled={approve.isPending}
            onClick={() => approve.mutate(found)}>
            {approve.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Xác nhận ghép nối
          </button>
        </div>
      </div>
    );
  }
  return (
    <form onSubmit={(e) => { e.preventDefault(); if (code.length === 9) lookup.mutate(); }} className="space-y-3">
      <div>
        <label className="label" htmlFor="pair-code">Mã ghép nối</label>
        <input id="pair-code" className="input font-mono text-lg tracking-widest" autoFocus autoComplete="off" autoCapitalize="characters"
          placeholder="XXXX-XXXX" value={code} onChange={(e) => setCode(fmtCode(e.target.value))} />
      </div>
      <div className="flex justify-end gap-2">
        {onCancel && <button type="button" className="btn-ghost" onClick={onCancel}>Hủy</button>}
        <button className="btn-primary" disabled={code.length !== 9 || lookup.isPending}>
          {lookup.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Kiểm tra mã
        </button>
      </div>
    </form>
  );
}

function ViaChooser({ chosen, onChange }: { chosen: Via | null; onChange: (v: Via) => void }) {
  const targets = useQuery({ queryKey: ["install-targets"], queryFn: api.installTargets, staleTime: 30_000 });
  const t = targets.data;
  return (
    <fieldset>
      <legend className="label">Máy này kết nối về máy chủ qua</legend>
      {targets.isLoading && <p className="text-sm text-pencil"><Loader2 className="inline h-4 w-4 animate-spin" aria-hidden /> Đang kiểm tra…</p>}
      {t && (
        <div className="space-y-2">
          {([
            ["tailscale", "Tailscale", "Máy cắm máy in nằm cùng tailnet với máy chủ. Không cần tên miền hay HTTPS."],
            ["public", "Tên miền công khai", "Máy cắm máy in ở bất kỳ đâu có Internet, qua PUBLIC_URL (HTTPS)."],
          ] as const).map(([id, label, desc]) => {
            const o = t[id];
            return (
              <label key={id} className={cn("flex gap-3 rounded-xl border p-3 text-sm",
                o.available ? "cursor-pointer" : "opacity-60", chosen === id && "border-ink ring-1 ring-ink")}>
                <input type="radio" name="via" className="mt-1" disabled={!o.available} checked={chosen === id} onChange={() => onChange(id)} />
                <span>
                  <span className="font-medium">{label}</span>
                  {o.url && <span className="ml-2 font-mono text-xs text-pencil">{o.url}</span>}
                  <span className="block text-pencil">{o.available ? desc : o.reason}</span>
                </span>
              </label>
            );
          })}
        </div>
      )}
      {targets.isError && <p className="text-sm text-err">{(targets.error as Error).message}</p>}
    </fieldset>
  );
}

function useChosenVia() {
  const targets = useQuery({ queryKey: ["install-targets"], queryFn: api.installTargets, staleTime: 30_000 });
  const [via, setVia] = useState<Via | null>(null);
  const t = targets.data;
  const chosen: Via | null = via ?? (t ? (t.public.available ? "public" : t.tailscale.available ? "tailscale" : null) : null);
  return { chosen, setVia };
}

function PairPanel({ pending, onReject, onClose }: { pending: PairingRequest[]; onReject: (r: PairingRequest) => void; onClose: () => void }) {
  const { chosen, setVia } = useChosenVia();
  const [tab, setTab] = useState<"linux" | "macos" | "windows">("linux");
  // pair-command opens the 10-minute pairing window once; never re-fetch it in the background
  // (an idle tab must not keep public pairing open). Re-open explicitly with the button.
  const cmd = useQuery({ queryKey: ["pair-command", chosen], queryFn: () => api.pairCommand(chosen ?? undefined), enabled: !!chosen,
    staleTime: Infinity, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false });
  const [pick, setPick] = useState<PairingRequest | null>(null);
  return (
    <div className="space-y-4">
      <p className="text-sm text-pencil">
        Chạy lệnh dưới đây trên máy tính cắm máy in. Máy đó sẽ hiện một mã ghép nối; nhập mã vào ô bên dưới để duyệt. Không phải sao chép token.
      </p>
      <ViaChooser chosen={chosen} onChange={setVia} />
      {cmd.isLoading && <Loader2 className="h-4 w-4 animate-spin" aria-label="Đang tải" />}
      {cmd.isError && <p role="alert" className="text-sm text-err">{(cmd.error as Error).message}</p>}
      {cmd.data && (
        <div>
          <div role="tablist" className="mb-2 flex gap-1 rounded-xl bg-sunken p-1">
            {([["linux", "Linux"], ["macos", "macOS"], ["windows", "Windows (PowerShell)"]] as const).map(([id, label]) => (
              <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}
                className={cn("flex-1 rounded-lg px-2 py-1.5 text-sm font-medium", tab === id ? "bg-paper border border-rule" : "text-pencil")}>
                {label}
              </button>
            ))}
          </div>
          <div role="tabpanel"><CopyBlock text={cmd.data.install[tab === "macos" ? "linux" : tab]} /></div>
          {cmd.data.open_until && <p className="mt-2 text-sm font-medium text-ok-text">Đang mở ghép nối đến {hhmm(cmd.data.open_until)}</p>}
          <p className="mt-2 text-xs text-pencil">
            Lệnh này không chứa bí mật. Đã cài rồi? Chạy <span className="font-mono">{cmd.data.repair[tab]}</span> để ghép nối lại.
            {cmd.data.via === "tailscale" && " Máy cắm máy in phải đang bật Tailscale và cùng tailnet."}
          </p>
        </div>
      )}
      {pending.length > 0 && !pick && (
        <div>
          <div className="label">Máy đang chờ ghép nối</div>
          <PendingList items={pending} onApprove={setPick} onReject={onReject} busy={false} />
        </div>
      )}
      <div className="border-t border-rule pt-4">
        <ApproveForm key={pick?.pair_id ?? "new"} defaultName={pick?.hostname ?? ""} onDone={onClose} />
      </div>
    </div>
  );
}

function AddDialog({ onClose, pending, onReject }: { onClose: () => void; pending: PairingRequest[]; onReject: (r: PairingRequest) => void }) {
  const [mode, setMode] = useState<"pair" | "token">("pair");
  return (
    <Modal title="Thêm máy tính" onClose={onClose}>
      <div role="tablist" className="mb-4 flex gap-1 rounded-xl bg-sunken p-1">
        {([["pair", "Ghép nối bằng mã (khuyên dùng)"], ["token", "Dùng token"]] as const).map(([id, label]) => (
          <button key={id} type="button" role="tab" aria-selected={mode === id} onClick={() => setMode(id)}
            className={cn("flex-1 rounded-lg px-2 py-1.5 text-sm font-medium", mode === id ? "bg-paper border border-rule" : "text-pencil")}>
            {label}
          </button>
        ))}
      </div>
      {mode === "pair" ? <PairPanel pending={pending} onReject={onReject} onClose={onClose} /> : <TokenAdd onClose={onClose} />}
    </Modal>
  );
}

function TokenAdd({ onClose }: { onClose: () => void }) {
  const [name, setName] = useState("");
  const [res, setRes] = useState<CreateAgentResult | null>(null);
  const [tab, setTab] = useState<Tab>("linux");
  const { chosen, setVia } = useChosenVia();
  const create = useMutation({
    mutationFn: () => api.createAgent(name.trim(), chosen ?? undefined),
    onSuccess: setRes,
    onError: (e: Error) => toast.error(e.message),
  });

  return (
    <>
      {!res ? (
        <form onSubmit={(e) => { e.preventDefault(); if (name.trim()) create.mutate(); }} className="space-y-4">
          <p className="text-sm text-pencil">
            Cắm máy Brother vào máy tính này qua USB, chạy lệnh bên dưới, agent sẽ tự nhận máy in và kết nối về đây — không cần mở port.
          </p>
          <div>
            <label className="label" htmlFor="agent-name">Tên máy tính</label>
            <input id="agent-name" className="input" autoFocus placeholder="Ví dụ: PC phòng khách" value={name} onChange={(e) => setName(e.target.value)} />
          </div>
          <ViaChooser chosen={chosen} onChange={setVia} />
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-ghost" onClick={onClose}>Hủy</button>
            <button className="btn-primary" disabled={!name.trim() || !chosen || create.isPending}>
              {create.isPending && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />} Tạo
            </button>
          </div>
        </form>
      ) : (
        <div className="space-y-4">
          <p className="text-sm text-pencil">
            Cắm máy Brother vào máy tính này qua USB, chạy lệnh bên dưới, agent sẽ tự nhận máy in và kết nối về đây — không cần mở port.
          </p>
          <div>
            <div className="label">Token (chỉ hiển thị một lần, hãy lưu lại)</div>
            <CopyBlock text={res.token} />
          </div>
          <p className="text-xs text-pencil">
            Kết nối qua {res.via === "tailscale" ? "Tailscale" : "tên miền công khai"}: <span className="font-mono">{res.server_url}</span>
            {res.via === "tailscale" && " — máy cắm máy in phải đang bật Tailscale và cùng tailnet."}
          </p>
          <div>
            <div role="tablist" className="mb-2 flex gap-1 rounded-xl bg-sunken p-1">
              {TABS.map((t) => (
                <button key={t.id} role="tab" aria-selected={tab === t.id} onClick={() => setTab(t.id)}
                  className={cn("flex-1 rounded-lg px-2 py-1.5 text-sm font-medium", tab === t.id ? "bg-paper border border-rule" : "text-pencil")}>
                  {t.label}
                </button>
              ))}
            </div>
            <div role="tabpanel"><CopyBlock text={res.install[tab]} /></div>
            {tab === "windows" && (
              <p className="mt-2 text-xs text-pencil">
                Mở PowerShell (Run as administrator không bắt buộc) rồi dán lệnh
              </p>
            )}
            <p className="mt-2 text-xs text-warn-text">
              Token nằm ngay trong lệnh cài đặt, vì vậy đừng chia sẻ lệnh này cho người khác.
            </p>
          </div>
          <div className="flex justify-end"><button className="btn-primary" onClick={onClose}>Xong</button></div>
        </div>
      )}
    </>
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
      <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-xl bg-sunken p-3 pr-12 font-mono text-xs text-graphite">{text}</pre>
      <button onClick={copy} aria-label="Sao chép" className="absolute right-2 top-2 rounded-lg bg-sunken p-2 text-white hover:bg-rule">
        {ok ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
      </button>
    </div>
  );
}
