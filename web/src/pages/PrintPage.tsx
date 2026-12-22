import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  UploadCloud, FileText, FileSpreadsheet, Presentation, Image as ImageIcon, FileType2, X, Printer as PrinterIcon,
  Loader2, AlertTriangle, AlertCircle,
} from "lucide-react";
import { api, pageImageUrl, uploadFile } from "../api";
import type { Me, PrintOptions, Printer, Upload } from "../types";
import { PrinterBadge, ConnIcon } from "../components/Badges";
import OptionsPanel from "../components/OptionsPanel";
import FilePreview from "../components/FilePreview";
import { CapsSummary } from "../components/CapsSummary";
import { DEFAULT_OPTS, RANGE_RE, clampToCaps, effectivePages, sheetsPerCopy } from "../printopts";
import { cn, extOf, formatSize } from "../util";

const LS_PRINTER = "pfh.printer";
const LS_OPTS = "pfh.options.v2";

const pkey = (p: Printer) => `${p.agent_id}::${p.id}`;
const EXCEL_EXT = [".xls", ".xlsx", ".xlsm", ".ods", ".csv"];

type Item = {
  uid: number; file: File; single: boolean; ranges: string;
  state: "uploading" | "ready" | "error"; progress: number; upload?: Upload; error?: string;
};

function loadOpts(): PrintOptions {
  try {
    const raw = localStorage.getItem(LS_OPTS);
    if (raw) return { ...DEFAULT_OPTS, ...JSON.parse(raw), page_ranges: "" };
  } catch { /* ignore */ }
  return DEFAULT_OPTS;
}

function kindOf(ext: string, st?: Upload["source_type"]): { label: string; Icon: typeof FileText } {
  if (st === "pdf" || ext === ".pdf") return { label: "PDF", Icon: FileText };
  if (st === "image" || [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"].includes(ext)) return { label: "Ảnh", Icon: ImageIcon };
  if (EXCEL_EXT.includes(ext)) return { label: "Excel", Icon: FileSpreadsheet };
  if ([".ppt", ".pptx", ".odp"].includes(ext)) return { label: "PowerPoint", Icon: Presentation };
  if ([".doc", ".docx", ".odt", ".rtf"].includes(ext)) return { label: "Word", Icon: FileType2 };
  if (st === "text" || ext === ".txt") return { label: "Text", Icon: FileText };
  return { label: "Tệp", Icon: FileText };
}

export default function PrintPage({ me, goDevices, goJobs }: { me: Me; goDevices: () => void; goJobs: () => void }) {
  const qc = useQueryClient();
  const isAdmin = me.role === "admin";
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers, refetchInterval: 5000 });
  const [items, setItems] = useState<Item[]>([]);
  const [selUid, setSelUid] = useState<number | null>(null);
  const [sel, setSel] = useState<string>(() => localStorage.getItem(LS_PRINTER) ?? "");
  const [opts, setOpts] = useState<PrintOptions>(loadOpts);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const uid = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const list = useMemo(() => printers.data ?? [], [printers.data]);

  useEffect(() => {
    if (!list.length) return;
    const usable = list.filter((p) => p.state !== "no_driver");
    if (usable.some((p) => pkey(p) === sel)) return;
    const pick =
      usable.find((p) => p.is_default && p.online) ?? usable.find((p) => p.online && p.is_brother) ?? usable.find((p) => p.online) ?? usable[0];
    setSel(pick ? pkey(pick) : "");
  }, [list, sel]);

  const selected = list.find((p) => pkey(p) === sel && p.state !== "no_driver");

  // Keep options valid for the chosen printer.
  useEffect(() => {
    setOpts((o) => {
      const n = clampToCaps(o, selected?.capabilities);
      return JSON.stringify(n) === JSON.stringify(o) ? o : n;
    });
  }, [selected]);

  const exts = useMemo(() => me.extensions.map((e) => e.toLowerCase()), [me.extensions]);
  const maxBytes = me.max_upload_mb * 1024 * 1024;

  const patchItem = (id: number, p: Partial<Item>) => setItems((prev) => prev.map((x) => (x.uid === id ? { ...x, ...p } : x)));

  const startUpload = useCallback(async (it: Item, oldUploadId?: string) => {
    patchItem(it.uid, { state: "uploading", progress: 0, error: undefined, upload: undefined });
    if (oldUploadId) api.deleteUpload(oldUploadId).catch(() => {});
    try {
      const up = await uploadFile(it.file, { singlePageSheets: it.single, onProgress: (pct) => patchItem(it.uid, { progress: pct }) });
      patchItem(it.uid, { state: "ready", progress: 100, upload: up, ranges: "" });
    } catch (e) {
      patchItem(it.uid, { state: "error", error: (e as Error).message });
    }
  }, []);

  const addFiles = useCallback(
    (files: File[]) => {
      const created: Item[] = [];
      for (const f of files) {
        if (!exts.includes(extOf(f.name))) toast.error(`"${f.name}": định dạng không được hỗ trợ`);
        else if (f.size > maxBytes) toast.error(`"${f.name}": vượt quá ${me.max_upload_mb} MB`);
        else if (f.size === 0) toast.error(`"${f.name}": tệp rỗng`);
        else created.push({ uid: ++uid.current, file: f, single: false, ranges: "", state: "uploading", progress: 0 });
      }
      if (!created.length) return;
      setItems((prev) => [...prev, ...created]);
      setSelUid((s) => s ?? created[0].uid);
      created.forEach((it) => void startUpload(it));
    },
    [exts, maxBytes, me.max_upload_mb, startUpload],
  );

  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const fs = Array.from(e.clipboardData?.files ?? []);
      if (fs.length) { e.preventDefault(); addFiles(fs); }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [addFiles]);

  const remove = (it: Item) => {
    setItems((p) => p.filter((x) => x.uid !== it.uid));
    if (it.upload) api.deleteUpload(it.upload.id).catch(() => {});
    setSelUid((s) => (s === it.uid ? null : s));
  };

  const current = items.find((i) => i.uid === selUid && i.state === "ready") ?? items.find((i) => i.state === "ready");
  const view: PrintOptions = { ...opts, page_ranges: current?.ranges ?? "" };

  const setOpt = <K extends keyof PrintOptions>(k: K, v: PrintOptions[K]) => {
    if (k === "page_ranges" && current) patchItem(current.uid, { ranges: v as string });
    else setOpts((o) => ({ ...o, [k]: v }));
  };
  const patchOpts = (p: Partial<PrintOptions>) => {
    const { page_ranges, ...rest } = p;
    setOpts((o) => clampToCaps({ ...o, ...rest }, selected?.capabilities));
    if (page_ranges !== undefined && current) patchItem(current.uid, { ranges: page_ranges });
  };

  const choose = (p: Printer) => {
    const k = pkey(p);
    setSel(k);
    localStorage.setItem(LS_PRINTER, k);
  };

  const ready = items.filter((i) => i.state === "ready" && i.upload);
  const uploading = items.some((i) => i.state === "uploading");
  const totalSheets = ready.reduce((s, i) => {
    const o = { ...opts, page_ranges: i.ranges };
    return s + sheetsPerCopy(effectivePages(o, i.upload!.pages).length, o) * opts.copies;
  }, 0);

  const submit = async () => {
    if (!selected || !ready.length) return;
    const bad = ready.find((i) => i.ranges && !RANGE_RE.test(i.ranges));
    if (bad) { toast.error(`"${bad.file.name}": trang in không hợp lệ. Ví dụ: 1-3,5`); return; }
    const empty = ready.find((i) => effectivePages({ ...opts, page_ranges: i.ranges }, i.upload!.pages).length === 0);
    if (empty) { toast.error(`"${empty.file.name}": không có trang nào để in`); return; }
    localStorage.setItem(LS_OPTS, JSON.stringify({ ...opts, page_ranges: "" }));
    setBusy(true);
    let ok = 0;
    for (const it of ready) {
      try {
        await api.createJob({ upload_id: it.upload!.id, agent_id: selected.agent_id, printer_id: selected.id, options: { ...opts, page_ranges: it.ranges.trim() } });
        ok++;
        toast.success(`Đã gửi "${it.file.name}"`);
        setItems((p) => p.filter((x) => x.uid !== it.uid));
      } catch (e) {
        toast.error(`"${it.file.name}": ${(e as Error).message}`);
      }
    }
    setBusy(false);
    qc.invalidateQueries({ queryKey: ["jobs"] });
    if (ok) goJobs();
  };

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">In tài liệu</h1>

      {/* Step 1 */}
      <section aria-labelledby="h-files" className="space-y-3">
        <h2 id="h-files" className="text-lg font-semibold"><span className="text-indigo-600">1.</span> Chọn tệp</h2>
        <div
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); addFiles(Array.from(e.dataTransfer.files)); }}
          className={cn("card border-2 border-dashed p-4 text-center transition", drag && "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/40")}
        >
          <button type="button" onClick={() => inputRef.current?.click()} className="mx-auto flex w-full flex-col items-center gap-2 rounded-xl py-3">
            <UploadCloud className="h-9 w-9 text-indigo-600" aria-hidden />
            <span className="font-medium">Kéo thả, bấm để chọn hoặc dán (Ctrl+V) tệp</span>
            <span className="text-xs text-slate-500 dark:text-slate-400">
              Tối đa {me.max_upload_mb} MB mỗi tệp · {exts.join(" ")}
              {!me.office_supported && " · Chưa hỗ trợ chuyển đổi Office"}
            </span>
          </button>
          <input ref={inputRef} type="file" multiple hidden accept={exts.join(",")}
            onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
        </div>

        {items.length > 0 && (
          <ul className="grid gap-3 sm:grid-cols-2" aria-label="Danh sách tệp">
            {items.map((it) => {
              const ext = extOf(it.file.name);
              const k = kindOf(ext, it.upload?.source_type);
              const active = current?.uid === it.uid;
              return (
                <li key={it.uid} className={cn("card flex gap-3 p-3", active && "ring-2 ring-indigo-500")}>
                  <button
                    type="button" className="h-20 w-16 shrink-0 overflow-hidden rounded-lg bg-slate-100 dark:bg-slate-800"
                    disabled={it.state !== "ready"} onClick={() => setSelUid(it.uid)} aria-label={`Xem trước ${it.file.name}`}
                  >
                    {it.upload ? (
                      <img src={pageImageUrl(it.upload.id, 1, 160)} alt="" className="h-full w-full object-cover object-top" loading="lazy" />
                    ) : it.state === "uploading" ? (
                      <Loader2 className="mx-auto h-5 w-5 animate-spin text-slate-400" aria-hidden />
                    ) : (
                      <AlertCircle className="mx-auto h-5 w-5 text-red-500" aria-hidden />
                    )}
                  </button>
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="truncate text-sm font-medium" title={it.file.name}>{it.file.name}</div>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-slate-500 dark:text-slate-400">
                      <span className="inline-flex items-center gap-1"><k.Icon className="h-3.5 w-3.5" aria-hidden /> {k.label}</span>
                      <span>{formatSize(it.file.size)}</span>
                      {it.upload && <span>{it.upload.pages} trang</span>}
                    </div>
                    {it.state === "uploading" && (
                      <div className="space-y-0.5">
                        <div className="h-1.5 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800" role="progressbar" aria-valuenow={it.progress} aria-valuemin={0} aria-valuemax={100}>
                          <div className="h-full bg-indigo-600 transition-all" style={{ width: `${it.progress}%` }} />
                        </div>
                        <div className="text-xs text-slate-500">{it.progress < 100 ? `Đang tải lên ${it.progress}%` : "Đang chuyển đổi sang PDF…"}</div>
                      </div>
                    )}
                    {it.state === "error" && (
                      <div className="text-xs text-red-600 dark:text-red-400">
                        {it.error} <button className="underline" onClick={() => void startUpload(it)}>Thử lại</button>
                      </div>
                    )}
                    {EXCEL_EXT.includes(ext) && (
                      <label className="flex items-center gap-2 text-xs">
                        <input type="checkbox" className="h-4 w-4 accent-indigo-600" checked={it.single} disabled={it.state === "uploading"}
                          onChange={(e) => { const n = { ...it, single: e.target.checked }; patchItem(it.uid, { single: n.single }); void startUpload(n, it.upload?.id); }} />
                        Mỗi sheet vừa 1 trang
                      </label>
                    )}
                  </div>
                  <button className="h-fit rounded-lg p-2 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800" onClick={() => remove(it)} aria-label={`Xóa ${it.file.name}`} disabled={busy}>
                    <X className="h-4 w-4" />
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {/* Step 2 */}
      {current?.upload && (
        <div className="space-y-2">
          <h2 className="text-lg font-semibold"><span className="text-indigo-600">2.</span> Xem trước &amp; chọn trang</h2>
          <FilePreview upload={current.upload} opts={view} onRanges={(t) => patchItem(current.uid, { ranges: t })} />
        </div>
      )}

      {/* Step 3 */}
      <section aria-labelledby="h-printers" className="space-y-3">
        <h2 id="h-printers" className="text-lg font-semibold"><span className="text-indigo-600">3.</span> Chọn máy in</h2>
        {printers.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
        {printers.isError && <p role="alert" className="text-sm text-red-600">{(printers.error as Error).message}</p>}
        {printers.data && list.length === 0 && (
          <div className="card p-6 text-center">
            <PrinterIcon className="mx-auto h-10 w-10 text-slate-400" aria-hidden />
            <p className="mt-2 font-medium">Chưa có máy in nào</p>
            {isAdmin ? (
              <>
                <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Thêm một máy tính có cắm máy Brother (USB) để bắt đầu in.</p>
                <button className="btn-primary mt-4" onClick={goDevices}>Đi tới Thiết bị</button>
              </>
            ) : (
              <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Liên hệ chủ máy để được hỗ trợ.</p>
            )}
          </div>
        )}
        <div className="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-labelledby="h-printers">
          {list.map((p) => {
            const noDriver = p.state === "no_driver";
            const active = !noDriver && pkey(p) === sel;
            return (
              <button
                key={pkey(p)} role="radio" aria-checked={active} aria-disabled={noDriver} disabled={noDriver} onClick={() => choose(p)}
                className={cn("card flex flex-col gap-2 p-4 text-left transition",
                  active ? "border-indigo-500 ring-2 ring-indigo-500" : "hover:border-slate-400",
                  (!p.online || noDriver) && "opacity-60", noDriver && "cursor-not-allowed")}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <ConnIcon c={p.connection} className="h-4 w-4 shrink-0 text-slate-500" />
                    <span className="truncate font-medium">{p.name}</span>
                  </div>
                  <PrinterBadge printer={p} />
                </div>
                <div className="truncate text-sm text-slate-500 dark:text-slate-400">{p.model || "—"}</div>
                <div className="flex items-center gap-1.5 text-xs text-slate-500 dark:text-slate-400">
                  <span className={cn("h-2 w-2 rounded-full", p.online ? "bg-emerald-500" : "bg-slate-400")} aria-hidden />
                  {p.agent_name}
                </div>
                <CapsSummary caps={p.capabilities} />
                {noDriver && <div className="text-xs text-amber-700 dark:text-amber-300">Chưa có driver nên không thể in{p.message ? `: ${p.message}` : ""}{!isAdmin && ". Liên hệ chủ máy"}</div>}
                {p.online && p.state === "stopped" && (
                  <div className="text-xs text-red-700 dark:text-red-400">Máy in đang dừng{p.message ? `: ${p.message}` : ""}{!isAdmin && ". Liên hệ chủ máy"}</div>
                )}
              </button>
            );
          })}
        </div>
        {selected && !selected.online && (
          <p role="status" className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-300">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            Máy tính đang offline, lệnh in sẽ chờ đến khi máy bật lại{!isAdmin && ". Liên hệ chủ máy nếu cần gấp"}
          </p>
        )}
      </section>

      <OptionsPanel opts={view} set={setOpt} patch={patchOpts} printer={selected} />

      <div className="sticky bottom-20 z-10 flex gap-2 md:bottom-4">
        <button className="btn-primary flex-1 !min-h-[48px] text-base shadow-lg" disabled={busy || uploading || !selected || !ready.length} onClick={submit}>
          {busy ? <Loader2 className="h-5 w-5 animate-spin" aria-hidden /> : <PrinterIcon className="h-5 w-5" aria-hidden />}
          {busy ? "Đang gửi..." : ready.length ? `In ${ready.length} tệp · ${totalSheets} tờ` : "In"}
        </button>
        <button className="btn-ghost !min-h-[48px] shadow-lg" onClick={goJobs}>{isAdmin ? "Lịch sử in" : "Lịch sử của tôi"}</button>
      </div>
    </div>
  );
}
