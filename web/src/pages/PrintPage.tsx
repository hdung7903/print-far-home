import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { UploadCloud, FileText, X, Printer as PrinterIcon, Loader2, AlertTriangle, CheckCircle2 } from "lucide-react";
import { api, uploadJob } from "../api";
import type { Me, PrintOptions, Printer } from "../types";
import { PrinterBadge, ConnIcon } from "../components/Badges";
import { cn, extOf, formatSize } from "../util";

const LS_PRINTER = "pfh.printer";
const LS_OPTS = "pfh.options";
const DEFAULT_OPTS: PrintOptions = {
  copies: 1, duplex: "one-sided", color: "auto", page_ranges: "", media: "A4",
  orientation: "auto", fit_to_page: true, pages_per_sheet: 1,
};

const pkey = (p: Printer) => `${p.agent_id}::${p.id}`;

type Item = { uid: number; file: File; progress: number; state: "pending" | "uploading" | "done" | "error"; error?: string };

function loadOpts(): PrintOptions {
  try {
    const raw = localStorage.getItem(LS_OPTS);
    if (raw) return { ...DEFAULT_OPTS, ...JSON.parse(raw), page_ranges: "" };
  } catch { /* ignore */ }
  return DEFAULT_OPTS;
}

export default function PrintPage({ me, goDevices, goJobs }: { me: Me; goDevices: () => void; goJobs: () => void }) {
  const qc = useQueryClient();
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers, refetchInterval: 5000 });
  const [items, setItems] = useState<Item[]>([]);
  const [sel, setSel] = useState<string>(() => localStorage.getItem(LS_PRINTER) ?? "");
  const [opts, setOpts] = useState<PrintOptions>(loadOpts);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const uid = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const list = useMemo(() => printers.data ?? [], [printers.data]);

  // Default selection
  useEffect(() => {
    if (!list.length) return;
    const usable = list.filter((p) => p.state !== "no_driver");
    if (usable.some((p) => pkey(p) === sel)) return;
    const pick =
      usable.find((p) => p.is_default && p.online) ??
      usable.find((p) => p.online && p.is_brother) ??
      usable.find((p) => p.online) ??
      usable[0];
    setSel(pick ? pkey(pick) : "");
  }, [list, sel]);

  const selected = list.find((p) => pkey(p) === sel && p.state !== "no_driver");
  const exts = useMemo(() => me.extensions.map((e) => e.toLowerCase()), [me.extensions]);
  const maxBytes = me.max_upload_mb * 1024 * 1024;

  const addFiles = useCallback(
    (files: File[]) => {
      const ok: Item[] = [];
      for (const f of files) {
        if (!exts.includes(extOf(f.name))) {
          toast.error(`"${f.name}": định dạng không được hỗ trợ`);
        } else if (f.size > maxBytes) {
          toast.error(`"${f.name}": vượt quá ${me.max_upload_mb} MB`);
        } else if (f.size === 0) {
          toast.error(`"${f.name}": tệp rỗng`);
        } else ok.push({ uid: ++uid.current, file: f, progress: 0, state: "pending" });
      }
      if (ok.length) setItems((prev) => [...prev, ...ok]);
    },
    [exts, maxBytes, me.max_upload_mb],
  );

  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const fs = Array.from(e.clipboardData?.files ?? []);
      if (fs.length) {
        e.preventDefault();
        addFiles(fs);
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [addFiles]);

  const setOpt = <K extends keyof PrintOptions>(k: K, v: PrintOptions[K]) => setOpts((o) => ({ ...o, [k]: v }));

  const choose = (p: Printer) => {
    const k = pkey(p);
    setSel(k);
    localStorage.setItem(LS_PRINTER, k);
  };

  const pending = items.filter((i) => i.state === "pending" || i.state === "error");

  const submit = async () => {
    if (!selected || !pending.length) return;
    if (opts.page_ranges && !/^\s*\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*\s*$/.test(opts.page_ranges)) {
      toast.error("Trang in không hợp lệ. Ví dụ: 1-3,5");
      return;
    }
    localStorage.setItem(LS_OPTS, JSON.stringify(opts));
    setBusy(true);
    let okCount = 0;
    for (const it of pending) {
      setItems((p) => p.map((x) => (x.uid === it.uid ? { ...x, state: "uploading", progress: 0, error: undefined } : x)));
      try {
        await uploadJob(it.file, selected.agent_id, selected.id, opts, (pct) =>
          setItems((p) => p.map((x) => (x.uid === it.uid ? { ...x, progress: pct } : x))),
        );
        okCount++;
        setItems((p) => p.map((x) => (x.uid === it.uid ? { ...x, state: "done", progress: 100 } : x)));
        toast.success(`Đã gửi "${it.file.name}"`);
      } catch (e) {
        const msg = (e as Error).message;
        setItems((p) => p.map((x) => (x.uid === it.uid ? { ...x, state: "error", error: msg } : x)));
        toast.error(`"${it.file.name}": ${msg}`);
      }
    }
    setBusy(false);
    qc.invalidateQueries({ queryKey: ["jobs"] });
    if (okCount) setTimeout(() => setItems((p) => p.filter((x) => x.state !== "done")), 1500);
  };

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">In tài liệu</h1>

      {/* Dropzone */}
      <div
        onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); addFiles(Array.from(e.dataTransfer.files)); }}
        className={cn(
          "card border-2 border-dashed p-6 text-center transition",
          drag && "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/40",
        )}
      >
        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          className="mx-auto flex w-full flex-col items-center gap-2 rounded-xl py-4"
        >
          <UploadCloud className="h-10 w-10 text-indigo-600" aria-hidden />
          <span className="font-medium">Kéo thả, bấm để chọn hoặc dán (Ctrl+V) tệp</span>
          <span className="text-xs text-slate-500 dark:text-slate-400">
            Tối đa {me.max_upload_mb} MB mỗi tệp · {exts.join(" ")}
            {!me.office_supported && " · Chưa hỗ trợ chuyển đổi Office"}
          </span>
        </button>
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          accept={exts.join(",")}
          onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = ""; }}
        />
      </div>

      {items.length > 0 && (
        <ul className="card divide-y divide-slate-200 dark:divide-slate-800" aria-label="Danh sách tệp">
          {items.map((it) => (
            <li key={it.uid} className="flex items-center gap-3 p-3">
              <FileText className="h-5 w-5 shrink-0 text-slate-400" aria-hidden />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium">{it.file.name}</div>
                <div className="text-xs text-slate-500 dark:text-slate-400">
                  {formatSize(it.file.size)}
                  {it.state === "error" && <span className="ml-2 text-red-600 dark:text-red-400">{it.error}</span>}
                </div>
                {it.state === "uploading" && (
                  <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800" role="progressbar" aria-valuenow={it.progress} aria-valuemin={0} aria-valuemax={100}>
                    <div className="h-full bg-indigo-600 transition-all" style={{ width: `${it.progress}%` }} />
                  </div>
                )}
              </div>
              {it.state === "uploading" && <span className="text-xs tabular-nums">{it.progress}%</span>}
              {it.state === "done" && <CheckCircle2 className="h-5 w-5 text-emerald-500" aria-label="Xong" />}
              {it.state !== "uploading" && it.state !== "done" && (
                <button
                  className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 dark:hover:bg-slate-800"
                  onClick={() => setItems((p) => p.filter((x) => x.uid !== it.uid))}
                  aria-label={`Xóa ${it.file.name}`}
                  disabled={busy}
                >
                  <X className="h-4 w-4" />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      {/* Printers */}
      <section aria-labelledby="h-printers" className="space-y-3">
        <h2 id="h-printers" className="text-lg font-semibold">Chọn máy in</h2>
        {printers.isLoading && <Loader2 className="h-5 w-5 animate-spin" aria-label="Đang tải" />}
        {printers.isError && <p role="alert" className="text-sm text-red-600">{(printers.error as Error).message}</p>}
        {printers.data && list.length === 0 && (
          <div className="card p-6 text-center">
            <PrinterIcon className="mx-auto h-10 w-10 text-slate-400" aria-hidden />
            <p className="mt-2 font-medium">Chưa có máy in nào</p>
            <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
              Thêm một máy tính có cắm máy Brother (USB) để bắt đầu in.
            </p>
            <button className="btn-primary mt-4" onClick={goDevices}>Đi tới Máy in &amp; thiết bị</button>
          </div>
        )}
        <div className="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-labelledby="h-printers">
          {list.map((p) => {
            const noDriver = p.state === "no_driver";
            const active = !noDriver && pkey(p) === sel;
            return (
              <button
                key={pkey(p)}
                role="radio"
                aria-checked={active}
                aria-disabled={noDriver}
                disabled={noDriver}
                onClick={() => choose(p)}
                className={cn(
                  "card flex flex-col gap-2 p-4 text-left transition",
                  active ? "border-indigo-500 ring-2 ring-indigo-500" : "hover:border-slate-400",
                  (!p.online || noDriver) && "opacity-60",
                  noDriver && "cursor-not-allowed",
                )}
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
                {noDriver && (
                  <div className="text-xs text-amber-700 dark:text-amber-300">
                    Chưa có driver nên không thể in{p.message ? `: ${p.message}` : ""}
                  </div>
                )}
              </button>
            );
          })}
        </div>
        {selected && !selected.online && (
          <p role="status" className="flex items-start gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-300">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            Máy tính đang offline, lệnh in sẽ chờ đến khi máy bật lại
          </p>
        )}
      </section>

      {/* Options */}
      {(
        <section aria-labelledby="h-opts" className="card space-y-4 p-4">
          <h2 id="h-opts" className="text-lg font-semibold">Tùy chọn in</h2>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <label className="label" htmlFor="o-copies">Số bản</label>
              <input id="o-copies" type="number" inputMode="numeric" min={1} max={99} className="input" value={opts.copies}
                onChange={(e) => setOpt("copies", Math.min(99, Math.max(1, Number(e.target.value) || 1)))} />
            </div>
            <Select id="o-duplex" label="In hai mặt" value={opts.duplex} onChange={(v) => setOpt("duplex", v)}
              options={[["one-sided", "Một mặt"], ["two-sided-long-edge", "Hai mặt (lật cạnh dài)"], ["two-sided-short-edge", "Hai mặt (lật cạnh ngắn)"]]} />
            <Select id="o-color" label="Màu" value={opts.color} onChange={(v) => setOpt("color", v)}
              options={[["auto", "Tự động"], ["monochrome", "Đen trắng"], ["color", "Màu"]]} />
            <Select id="o-media" label="Khổ giấy" value={opts.media} onChange={(v) => setOpt("media", v)}
              options={["A4", "A5", "B5", "Letter", "Legal"].map((x) => [x, x] as [string, string])} />
            <Select id="o-orient" label="Hướng giấy" value={opts.orientation} onChange={(v) => setOpt("orientation", v)}
              options={[["auto", "Tự động"], ["portrait", "Dọc"], ["landscape", "Ngang"]]} />
            <Select id="o-pps" label="Số trang trên một tờ" value={String(opts.pages_per_sheet)} onChange={(v) => setOpt("pages_per_sheet", Number(v))}
              options={[1, 2, 4, 6, 9].map((x) => [String(x), String(x)] as [string, string])} />
            <div className="sm:col-span-2 lg:col-span-2">
              <label className="label" htmlFor="o-range">Trang cần in (để trống = tất cả)</label>
              <input id="o-range" className="input" placeholder="Ví dụ: 1-3,5" value={opts.page_ranges}
                onChange={(e) => setOpt("page_ranges", e.target.value)} />
            </div>
            <label className="flex min-h-[40px] items-center gap-2 self-end text-sm">
              <input type="checkbox" className="h-4 w-4 accent-indigo-600" checked={opts.fit_to_page}
                onChange={(e) => setOpt("fit_to_page", e.target.checked)} />
              Vừa khít trang giấy
            </label>
          </div>
        </section>
      )}

      <div className="sticky bottom-20 z-10 flex gap-2 md:bottom-4">
        <button className="btn-primary flex-1 !min-h-[48px] text-base shadow-lg" disabled={busy || !selected || !pending.length} onClick={submit}>
          {busy ? <Loader2 className="h-5 w-5 animate-spin" aria-hidden /> : <PrinterIcon className="h-5 w-5" aria-hidden />}
          {busy ? "Đang gửi..." : pending.length ? `In ${pending.length} tệp` : "In"}
        </button>
        <button className="btn-ghost !min-h-[48px] shadow-lg" onClick={goJobs}>Hàng đợi</button>
      </div>
    </div>
  );
}

function Select({ id, label, value, onChange, options }: {
  id: string; label: string; value: string; onChange: (v: string) => void; options: [string, string][];
}) {
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      <select id={id} className="input" value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </div>
  );
}
