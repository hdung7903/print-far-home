import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { Download, Printer as PrinterIcon, ScanLine, Share2, Trash2 } from "lucide-react";
import { api, scanFileUrl, scanPreviewUrl } from "../api";
import type { Scan, ScanFormat, ScanMode, ScanOptions, ScanSource, Scanner } from "../types";
import { Empty, Field, PageTitle, Seg, Spinner } from "../components/ui";
import { go } from "../route";
import { cn, formatSize } from "../util";

const LS = "pfh.scan.v1";
const MODE_LABEL: Record<ScanMode, string> = { Color: "Màu", Gray: "Xám", Lineart: "Đen trắng" };
const SOURCE_LABEL: Record<ScanSource, string> = { Flatbed: "Mặt kính", ADF: "Khay tự động" };
const RES_HINT: Record<number, string> = { 150: "nhanh", 300: "chuẩn", 600: "nét" };
const ACTIVE = ["pending", "scanning"];

type Saved = Partial<ScanOptions> & { key?: string };
function load(): Saved {
  try { return JSON.parse(localStorage.getItem(LS) ?? "{}"); } catch { return {}; }
}
const skey = (s: Scanner) => `${s.agent_id}|${s.id}`;
const pick = <T,>(want: T | undefined, have: T[], fallback: T): T => (want !== undefined && have.includes(want) ? want : fallback);

function useElapsed(since: number | null) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (since === null) return;
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, [since]);
  return since === null ? 0 : Math.max(0, Math.floor(Date.now() / 1000 - since));
}

export default function ScanPage({ scanners }: { scanners: Scanner[] }) {
  const qc = useQueryClient();
  const saved = useMemo(load, []);
  const [key, setKey] = useState(saved.key ?? "");
  const sc = scanners.find((s) => skey(s) === key) ?? scanners.find((s) => s.online) ?? scanners[0];
  const [mode, setMode] = useState<ScanMode | undefined>(saved.mode);
  const [source, setSource] = useState<ScanSource | undefined>(saved.source);
  const [res, setRes] = useState<number | undefined>(saved.resolution);
  const [format, setFormat] = useState<ScanFormat>(saved.format ?? "pdf");
  const [currentId, setCurrentId] = useState<string | null>(null);

  const o: ScanOptions | null = sc ? {
    mode: pick(mode, sc.modes, sc.modes[0]),
    source: pick(source, sc.sources, sc.sources[0]),
    resolution: pick(res, sc.resolutions, sc.resolutions.includes(300) ? 300 : sc.resolutions[0]),
    format,
  } : null;

  useEffect(() => {
    if (sc && o) localStorage.setItem(LS, JSON.stringify({ key: skey(sc), ...o }));
  }, [sc, o?.mode, o?.source, o?.resolution, o?.format]); // eslint-disable-line react-hooks/exhaustive-deps

  const list = useQuery({ queryKey: ["scans"], queryFn: api.scans, refetchInterval: (q) => (q.state.data?.some((s) => ACTIVE.includes(s.state)) ? 1500 : 30000) });
  const scans = list.data ?? [];
  const running = scans.find((s) => ACTIVE.includes(s.state));
  const current = scans.find((s) => s.id === (currentId ?? running?.id)) ?? null;

  const start = useMutation({
    mutationFn: () => api.startScan(sc!.agent_id, sc!.id, o!),
    onSuccess: (s) => { setCurrentId(s.id); qc.invalidateQueries({ queryKey: ["scans"] }); },
    onError: (e: Error) => { toast.error(e.message); qc.invalidateQueries({ queryKey: ["scans"] }); },
  });
  const del = useMutation({
    mutationFn: (id: string) => api.deleteScan(id),
    onSuccess: (_r, id) => { if (currentId === id) setCurrentId(null); qc.invalidateQueries({ queryKey: ["scans"] }); },
    onError: (e: Error) => toast.error(e.message),
  });
  const printCopy = useMutation({
    mutationFn: (id: string) => api.scanToPrint(id),
    onSuccess: (u) => go("print", { upload: u.id }),
    onError: (e: Error) => toast.error(e.message),
  });

  if (!sc || !o) {
    return (
      <div className="mx-auto max-w-xl">
        <PageTitle>Quét tài liệu</PageTitle>
        <Empty title="Chưa có máy quét nào">Cần máy in đa năng Brother cắm USB vào máy tính ở nhà và máy tính đó đang bật.</Empty>
      </div>
    );
  }

  const offline = !sc.online;
  const busy = !!running || start.isPending;
  const canJpeg = o.source !== "ADF";

  return (
    <div className="mx-auto max-w-xl space-y-4">
      <PageTitle>Quét tài liệu</PageTitle>

      <section className="card space-y-4 p-4" aria-label="Cài đặt quét">
        {scanners.length > 1 ? (
          <Field label="Máy quét">
            <select className="input" value={skey(sc)} onChange={(e) => setKey(e.target.value)} disabled={busy}>
              {scanners.map((s) => <option key={skey(s)} value={skey(s)}>{s.name} ({s.agent_name}){s.online ? "" : " - ngoại tuyến"}</option>)}
            </select>
          </Field>
        ) : (
          <p className="text-sm"><span className="font-medium">{sc.name}</span> <span className="text-pencil">· {sc.agent_name}{offline ? " (ngoại tuyến)" : ""}</span></p>
        )}
        {sc.sources.length > 1 && (
          <Field label="Đặt giấy ở">
            <Seg label="Nguồn giấy" value={o.source} onChange={(v) => { setSource(v); if (v === "ADF") setFormat("pdf"); }} disabled={busy}
              options={sc.sources.map((v) => ({ v, label: SOURCE_LABEL[v] }))} />
          </Field>
        )}
        <Field label="Màu sắc">
          <Seg label="Chế độ màu" value={o.mode} onChange={setMode} disabled={busy} options={sc.modes.map((v) => ({ v, label: MODE_LABEL[v] }))} />
        </Field>
        <Field label="Độ phân giải (dpi)">
          <Seg label="Độ phân giải" value={o.resolution} onChange={setRes} disabled={busy}
            options={sc.resolutions.filter((r) => r <= 600).map((v) => ({ v, label: RES_HINT[v] ? `${v} · ${RES_HINT[v]}` : String(v) }))} />
        </Field>
        <Field label="Lưu thành" hint={canJpeg ? undefined : "Quét nhiều trang bằng khay tự động chỉ lưu được PDF."}>
          <Seg label="Định dạng" value={o.format} onChange={setFormat} disabled={busy}
            options={[{ v: "pdf" as ScanFormat, label: "PDF" }, { v: "jpeg" as ScanFormat, label: "Ảnh JPEG", disabled: !canJpeg }]} />
        </Field>
        <button className="btn-primary w-full !min-h-[52px] text-base" disabled={busy || offline} onClick={() => start.mutate()}>
          {busy ? <Spinner /> : <ScanLine className="h-5 w-5" aria-hidden strokeWidth={1.75} />}
          {busy ? "Đang quét…" : "Quét"}
        </button>
        {offline && <p role="alert" className="text-sm text-err">Máy tính nối với máy quét đang ngoại tuyến. Hãy bật máy tính ở nhà rồi thử lại.</p>}
        {!busy && !offline && <p className="text-xs text-pencil">Đặt tài liệu úp xuống mặt kính (hoặc xếp vào khay tự động) rồi bấm Quét.</p>}
      </section>

      {current && <ResultCard scan={current} onDelete={() => del.mutate(current.id)} onPrint={() => printCopy.mutate(current.id)} printing={printCopy.isPending}
        onAgain={() => setCurrentId(null)} />}

      {scans.length > 0 && (
        <section aria-label="Bản quét gần đây" className="card divide-y divide-rule">
          <h2 className="px-4 pb-2 pt-4 text-base">Bản quét gần đây <span className="text-xs font-normal text-pencil">(giữ 24 giờ)</span></h2>
          {scans.map((s) => (
            <button key={s.id} onClick={() => setCurrentId(s.id)} aria-current={current?.id === s.id ? "true" : undefined}
              className={cn("flex min-h-[52px] w-full items-center justify-between gap-3 px-4 py-2 text-left", current?.id === s.id && "bg-sunken")}>
              <span className="min-w-0">
                <span className="block truncate text-sm font-medium">{new Date(s.created_at * 1000).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" })} · {s.scanner_name}</span>
                <span className="block text-xs text-pencil">{s.format === "pdf" ? "PDF" : "JPEG"} · {s.options.resolution} dpi{s.size ? ` · ${formatSize(s.size)}` : ""}</span>
              </span>
              <StateBadge scan={s} />
            </button>
          ))}
        </section>
      )}
    </div>
  );
}

function StateBadge({ scan }: { scan: Scan }) {
  if (scan.state === "done") return <span className="badge tone-ok">Xong</span>;
  if (scan.state === "failed") return <span className="badge tone-err">Lỗi</span>;
  return <span className="badge tone-accent">{scan.state === "pending" ? "Đang gửi lệnh" : "Đang quét"}</span>;
}

function ResultCard({ scan, onDelete, onPrint, onAgain, printing }: { scan: Scan; onDelete: () => void; onPrint: () => void; onAgain: () => void; printing: boolean }) {
  const elapsed = useElapsed(ACTIVE.includes(scan.state) ? scan.created_at : null);
  const [sharing, setSharing] = useState(false);
  const ext = scan.format === "pdf" ? "pdf" : "jpg";
  const filename = `Quet-${new Date(scan.created_at * 1000).toISOString().slice(0, 16).replace(/-|:|T/g, "")}.${ext}`;

  async function share() {
    setSharing(true);
    try {
      const blob = await (await fetch(scanFileUrl(scan.id), { credentials: "same-origin" })).blob();
      const file = new File([blob], filename, { type: scan.mime });
      if (navigator.canShare?.({ files: [file] })) await navigator.share({ files: [file], title: "Bản quét" });
      else toast.message("Thiết bị này không chia sẻ trực tiếp được, hãy dùng Tải về.");
    } catch (e) {
      if ((e as Error).name !== "AbortError") toast.error("Không chia sẻ được, hãy dùng Tải về");
    } finally { setSharing(false); }
  }

  if (ACTIVE.includes(scan.state)) {
    return (
      <section className="card space-y-3 p-5" aria-live="polite">
        <div className="flex items-center gap-3"><Spinner className="h-5 w-5 text-ink" />
          <div>
            <p className="font-medium">{scan.state === "pending" ? "Đang gửi lệnh tới máy quét…" : "Đang quét…"}</p>
            <p className="text-xs text-pencil">{elapsed} giây · tối đa 3 phút. Đừng mở nắp máy quét cho tới khi xong.</p>
          </div>
        </div>
        <button className="btn-ghost btn-sm" onClick={onDelete}>Hủy</button>
      </section>
    );
  }
  if (scan.state === "failed") {
    return (
      <section className="card space-y-3 p-5" role="alert">
        <p className="font-medium text-err">Quét không thành công</p>
        <p className="text-sm">{scan.error || "Không rõ lý do."}</p>
        <div className="flex gap-2">
          <button className="btn-ghost btn-sm" onClick={onAgain}>Đóng</button>
          <button className="btn-quiet btn-sm text-pencil" onClick={onDelete}>Xóa</button>
        </div>
      </section>
    );
  }
  return (
    <section className="card space-y-4 p-4" aria-label="Kết quả quét">
      <div className="flex justify-center rounded bg-sunken p-3">
        <img src={scanPreviewUrl(scan.id)} alt="Xem trước bản quét" className="max-h-[420px] w-auto border border-rule bg-white shadow-none" />
      </div>
      <p className="text-center text-xs text-pencil">{scan.format === "pdf" ? "PDF" : "JPEG"} · {scan.options.resolution} dpi · {formatSize(scan.size)}</p>
      <div className="grid grid-cols-2 gap-2">
        <a className="btn-primary" href={scanFileUrl(scan.id)} download={filename}><Download className="h-4 w-4" aria-hidden strokeWidth={1.75} />Tải về</a>
        <button className="btn-ghost" onClick={share} disabled={sharing}><Share2 className="h-4 w-4" aria-hidden strokeWidth={1.75} />Chia sẻ</button>
        <button className="btn-ghost" onClick={onPrint} disabled={printing}>{printing ? <Spinner /> : <PrinterIcon className="h-4 w-4" aria-hidden strokeWidth={1.75} />}In bản này</button>
        <button className="btn-quiet text-err" onClick={onDelete}><Trash2 className="h-4 w-4" aria-hidden strokeWidth={1.75} />Xóa</button>
      </div>
    </section>
  );
}
