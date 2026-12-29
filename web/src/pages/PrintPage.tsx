import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AlertTriangle, ChevronDown, ChevronUp, Printer as PrinterIcon, SlidersHorizontal, X } from "lucide-react";
import { api, pageImageUrl, uploadFile, uploadVersion } from "../api";
import type { Me, PrintOptions, Printer, Upload } from "../types";
import OptionsSheet from "../components/OptionsSheet";
import PaperPreview from "../components/PaperPreview";
import IntakeZone from "../components/IntakeZone";
import JobStatusView from "../components/JobStatusView";
import PrinterSheet, { pkey } from "../components/PrinterSheet";
import { printerProblemText } from "../components/SupplyStatus";
import { TONE_DOT, printerStatus } from "../components/Badges";
import { Spinner } from "../components/ui";
import { DEFAULT_OPTS, RANGE_RE, applyPolicy, clampToCaps, effectivePages, inAllowedHours, pageEstimate, smartDefaults, summaryLine } from "../printopts";
import { clearHashParams, go, parseHash } from "../route";
import { rememberJob } from "../reprint";
import { takeShared } from "../shareInbox";
import { cn, extOf, firstUrl, formatSize, looksLikeUrl } from "../util";

const LS_PRINTER = "pfh.printer";
const LS_OPTS = "pfh.options.v2";

type Item = {
  uid: number; name: string; size: number; file?: File; url?: string; single: boolean; ranges: string;
  state: "uploading" | "ready" | "error"; progress: number; upload?: Upload; error?: string;
};

function loadOpts(): PrintOptions | null {
  try {
    const raw = localStorage.getItem(LS_OPTS);
    if (raw) return { ...DEFAULT_OPTS, ...JSON.parse(raw), page_ranges: "" };
  } catch { /* ignore */ }
  return null;
}

function isEditable(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null;
  return !!el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable);
}

export default function PrintPage({ me }: { me: Me }) {
  const qc = useQueryClient();
  const isAdmin = me.role === "admin";
  const policy = isAdmin ? undefined : me.policy;
  const limit = me.limits?.daily_page_limit ?? null;
  const printers = useQuery({ queryKey: ["printers"], queryFn: api.printers, refetchInterval: 5000 });
  const stored = useRef(loadOpts());
  const touched = useRef(!!stored.current);
  const [items, setItems] = useState<Item[]>([]);
  const [selUid, setSelUid] = useState<number | null>(null);
  const [sel, setSel] = useState<string>(() => localStorage.getItem(LS_PRINTER) ?? "");
  const [opts, setOpts] = useState<PrintOptions>(stored.current ?? DEFAULT_OPTS);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<{ id: string; name: string }[] | null>(null);
  const [optsOpen, setOptsOpen] = useState(false);
  const [printerOpen, setPrinterOpen] = useState(false);
  const [linkValue, setLinkValue] = useState("");
  const [linkBusy, setLinkBusy] = useState(false);
  const [welcome, setWelcome] = useState(false);
  const [pendingLink, setPendingLink] = useState<string | null>(null);
  const [linkError, setLinkError] = useState("");
  const [pendingFiles, setPendingFiles] = useState<File[] | null>(null);
  const [showWho, setShowWho] = useState(false);
  const uid = useRef(0);
  const addUploadRef = useRef<(up: Upload) => void>(() => {});

  const list = useMemo(() => printers.data ?? [], [printers.data]);

  useEffect(() => {
    if (!list.length) return;
    const usable = list.filter((p) => p.state !== "no_driver");
    if (usable.some((p) => pkey(p) === sel)) return;
    const pick = usable.find((p) => p.is_default && p.online) ?? usable.find((p) => p.online && p.is_brother) ?? usable.find((p) => p.online) ?? usable[0];
    setSel(pick ? pkey(pick) : "");
  }, [list, sel]);

  const selected = list.find((p) => pkey(p) === sel && p.state !== "no_driver");

  // Smart defaults for a fresh user, then keep options valid for the chosen printer.
  useEffect(() => {
    if (!selected) return;
    setOpts((o) => {
      const base = smartDefaults(selected.capabilities);
      if (policy?.default_duplex && selected.capabilities.duplex !== false) base.duplex = policy.default_duplex;
      const n = touched.current ? clampToCaps(o, selected.capabilities) : base;
      return JSON.stringify(n) === JSON.stringify(o) ? o : n;
    });
  }, [selected, policy?.default_duplex]);

  const exts = useMemo(() => me.extensions.map((e) => e.toLowerCase()), [me.extensions]);
  const maxBytes = me.max_upload_mb * 1024 * 1024;

  const patchItem = (id: number, p: Partial<Item>) => setItems((prev) => prev.map((x) => (x.uid === id ? { ...x, ...p } : x)));

  /** ZIP/RAR/7z: the other unpacked files become their own items and a toast says what was added / skipped. */
  const noteArchive = useCallback((up: Upload) => {
    const ar = up.archive;
    if (!ar) return;
    for (const u of ar.uploads) addUploadRef.current(u);
    const skipped = ar.skipped_total ?? ar.skipped.length;
    toast.success(`Đã giải nén ${ar.added} file từ ${ar.name}${skipped ? `, bỏ qua ${skipped} (không in được)` : ""}`);
  }, []);

  const startUpload = useCallback(async (it: Item, oldUploadId?: string) => {
    patchItem(it.uid, { state: "uploading", progress: 0, error: undefined, upload: undefined });
    if (oldUploadId) api.deleteUpload(oldUploadId).catch(() => {});
    try {
      const up = it.file
        ? await uploadFile(it.file, { singlePageSheets: it.single, onProgress: (pct) => patchItem(it.uid, { progress: pct }) })
        : await api.uploadUrl(it.url!);
      patchItem(it.uid, { state: "ready", progress: 100, upload: up, ranges: "", ...(up.archive ? { name: up.filename, size: up.size } : {}) });
      noteArchive(up);
    } catch (e) {
      patchItem(it.uid, { state: "error", error: (e as Error).message });
    }
  }, [noteArchive]);

  const addFiles = useCallback((files: File[]) => {
    const created: Item[] = [];
    for (const f of files) {
      if (!exts.includes(extOf(f.name))) toast.error(`"${f.name}": định dạng không được hỗ trợ`);
      else if (f.size > maxBytes) toast.error(`"${f.name}": vượt quá ${me.max_upload_mb} MB`);
      else if (f.size === 0) toast.error(`"${f.name}": file rỗng`);
      else created.push({ uid: ++uid.current, name: f.name, size: f.size, file: f, single: false, ranges: "", state: "uploading", progress: 0 });
    }
    if (!created.length) return;
    setItems((prev) => [...prev, ...created]);
    setSelUid((s) => s ?? created[0].uid);
    created.forEach((it) => void startUpload(it));
  }, [exts, maxBytes, me.max_upload_mb, startUpload]);

  const addUpload = useCallback((up: Upload) => {
    const it: Item = { uid: ++uid.current, name: up.filename, size: up.size, single: false, ranges: "", state: "ready", progress: 100, upload: up };
    setItems((prev) => [...prev, it]);
    setSelUid((s) => s ?? it.uid);
  }, []);

  addUploadRef.current = addUpload;

  const importLink = useCallback(async (url: string) => {
    setLinkBusy(true);
    setLinkError("");
    try {
      const up = await api.uploadUrl(url);
      addUpload(up);
      noteArchive(up);
      setLinkValue("");
    } catch (e) {
      setLinkError((e as Error).message);
    } finally {
      setLinkBusy(false);
    }
  }, [addUpload, noteArchive]);

  // Paste anywhere: files / images, or a link when not typing in a field.
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const fs = Array.from(e.clipboardData?.files ?? []);
      if (fs.length) { e.preventDefault(); addFiles(fs); return; }
      if (isEditable(e.target)) return;
      const text = e.clipboardData?.getData("text") ?? "";
      const u = looksLikeUrl(text.trim()) ? text.trim() : firstUrl(text);
      if (u) { e.preventDefault(); setLinkValue(u); void importLink(u); }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [addFiles, importLink]);

  // Hand-offs: ?shared=1 (Android share target), ?upload=<id> (iOS shortcut), ?share_error=expired.
  useEffect(() => {
    const consume = () => {
      const { view, params } = parseHash();
      if (view !== "print" || ![...params.keys()].length) return;
      if (params.get("welcome")) { setWelcome(true); setShowWho(true); }
      const shared = params.get("shared"), upId = params.get("upload"), err = params.get("share_error");
      clearHashParams("print");
      if (params.get("switch") === "blocked") toast.error("Bạn đang đăng nhập bằng tài khoản khác — mở link này trong trình duyệt riêng tư hoặc đăng xuất trước.");
      if (err) toast.error(err === "expired" ? "Liên kết chia sẻ đã hết hạn. Hãy chia sẻ lại file từ ứng dụng." : "Không nhận được file chia sẻ");
      if (upId) {
        setShowWho(true);
        Promise.all(upId.split(",").filter(Boolean).map((id) => api.getUpload(id))).then((ups) => ups.forEach(addUpload)).catch((e: Error) => toast.error(`Không mở được file vừa chia sẻ: ${e.message}`));
      }
      if (shared) {
        void takeShared().then((p) => {
          if (!p) { toast.error("Không nhận được file chia sẻ. Hãy thử chia sẻ lại."); return; }
          if (p.files.length) setPendingFiles(p.files);  // shared files are only uploaded after the person confirms
          const u = p.url || firstUrl(p.text) || firstUrl(p.title);
          if (u) setPendingLink(u);  // a shared link is only imported after the person confirms
          else if (!p.files.length) toast.error("Nội dung chia sẻ không có file hoặc link");
        });
      }
    };
    consume();
    window.addEventListener("hashchange", consume);
    return () => window.removeEventListener("hashchange", consume);
  }, [addFiles, addUpload, importLink]);

  const notYou = async () => {
    try {
      const sub = await Promise.race([
        navigator.serviceWorker.ready.then((reg) => reg.pushManager.getSubscription()),
        new Promise<null>((resolve) => window.setTimeout(() => resolve(null), 2000)),
      ]);
      if (sub) {
        try { await api.pushUnsubscribe(sub.endpoint); } catch { /* best effort */ }
        await sub.unsubscribe();
      }
    } catch { /* push cleanup must not block logout */ }
    try { await api.logout(); } catch { /* go back to login anyway */ }
    qc.clear();
    qc.invalidateQueries({ queryKey: ["whoami"] });
  };

  const remove = (it: Item) => {
    setItems((p) => p.filter((x) => x.uid !== it.uid));
    if (it.upload) api.deleteUpload(it.upload.id).catch(() => {});
    setSelUid((s) => (s === it.uid ? null : s));
  };

  const current = items.find((i) => i.uid === selUid && i.state === "ready") ?? items.find((i) => i.state === "ready");
  const view: PrintOptions = applyPolicy({ ...opts, page_ranges: current?.ranges ?? "" }, policy);

  const setOpt = <K extends keyof PrintOptions>(k: K, v: PrintOptions[K]) => {
    touched.current = true;
    if (k === "page_ranges" && current) patchItem(current.uid, { ranges: v as string });
    else setOpts((o) => ({ ...o, [k]: v }));
  };
  const patchOpts = (p: Partial<PrintOptions>) => {
    touched.current = true;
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
  const eff = applyPolicy(opts, policy);
  const pagesPerDoc = ready.map((i) => effectivePages({ ...eff, page_ranges: i.ranges }, i.upload!.pages).length);
  const summary = ready.length ? summaryLine(pagesPerDoc, eff, selected?.capabilities) : "";
  const estimate = ready.length ? pageEstimate(pagesPerDoc, eff) : 0;
  const remaining = limit === null ? null : Math.max(0, limit - (me.limits?.pages_today ?? 0));
  const overQuota = remaining !== null && estimate > remaining;
  const overJob = !!policy?.max_pages_per_job && pagesPerDoc.some((n) => Math.ceil(n / eff.pages_per_sheet) * eff.copies > policy.max_pages_per_job!);
  const needsApproval = !!policy?.approval_over_pages && !overJob && pagesPerDoc.some((n) => Math.ceil(n / eff.pages_per_sheet) * eff.copies > policy.approval_over_pages!);
  const outsideHours = !inAllowedHours(policy?.allowed_hours);
  const blocked = overQuota || overJob || outsideHours;
  const hoursText = policy?.allowed_hours ? `${policy.allowed_hours.start}–${policy.allowed_hours.end}` : "";

  const submit = async () => {
    if (!selected || !ready.length || blocked) return;
    const bad = ready.find((i) => i.ranges && !RANGE_RE.test(i.ranges));
    if (bad) { toast.error(`"${bad.name}": trang in không hợp lệ. Ví dụ: 1-3,5`); return; }
    const empty = ready.find((i) => effectivePages({ ...eff, page_ranges: i.ranges }, i.upload!.pages).length === 0);
    if (empty) { toast.error(`"${empty.name}": không có trang nào để in. Kiểm tra mục Trang cần in`); return; }
    localStorage.setItem(LS_OPTS, JSON.stringify({ ...opts, page_ranges: "" }));
    localStorage.setItem(LS_PRINTER, sel);
    setBusy(true);
    const created: { id: string; name: string }[] = [];
    for (const it of ready) {
      try {
        const o = { ...eff, page_ranges: it.ranges.trim() };
        const job = await api.createJob({ upload_id: it.upload!.id, agent_id: selected.agent_id, printer_id: selected.id, options: o });
        rememberJob(job.id, { upload_id: it.upload!.id, agent_id: selected.agent_id, printer_id: selected.id, options: o, expires_at: it.upload!.expires_at });
        created.push({ id: job.id, name: it.name });
        setItems((p) => p.filter((x) => x.uid !== it.uid));
      } catch (e) {
        toast.error(`"${it.name}": ${(e as Error).message}`);
      }
    }
    setBusy(false);
    qc.invalidateQueries({ queryKey: ["jobs"] });
    qc.invalidateQueries({ queryKey: ["me"] });
    if (created.length) setSent(created);
  };

  if (sent) {
    return <JobStatusView jobs={sent} onBack={() => setSent(null)} onHistory={() => go("jobs")} />;
  }

  const st = selected ? printerStatus(selected) : null;
  const hasItems = items.length > 0;

  return (
    <div className={cn("mx-auto w-full min-w-0 max-w-5xl", hasItems && "pb-[200px] md:pb-32")}>
      {showWho && (
        <p className="mb-3 text-xs text-muted">
          Đang dùng tên: <span className="font-medium text-ink">{me.person?.name ?? (isAdmin ? "Chủ máy" : "Khách")}</span>
          {" · "}
          <button type="button" className="underline" onClick={() => void notYou()}>Không phải bạn? Đăng xuất</button>
        </p>
      )}
      {pendingFiles && (
        <div role="alertdialog" aria-label="Thêm file này?" className="mb-4 space-y-3 rounded-lg border border-line bg-surface p-4">
          <p className="font-medium">Thêm {pendingFiles.length > 1 ? `${pendingFiles.length} file` : "file"} này để in?</p>
          <ul className="space-y-0.5 text-sm text-muted">
            {pendingFiles.slice(0, 5).map((f, i) => <li key={i} className="truncate">{f.name} · {formatSize(f.size)}</li>)}
            {pendingFiles.length > 5 && <li>và {pendingFiles.length - 5} file khác</li>}
          </ul>
          <div className="flex gap-2">
            <button className="btn-primary" onClick={() => { const f = pendingFiles; setPendingFiles(null); addFiles(f); }}>Thêm vào</button>
            <button className="btn-quiet" autoFocus onClick={() => setPendingFiles(null)}>Bỏ qua</button>
          </div>
        </div>
      )}
      {pendingLink && (
        <div role="alertdialog" aria-label="Nhập link này?" className="mb-4 space-y-3 rounded-lg border border-line bg-surface p-4">
          <p className="font-medium">Nhập link này?</p>
          <p className="break-all text-sm text-muted">{pendingLink}</p>
          <div className="flex gap-2">
            <button className="btn-primary" onClick={() => { const u = pendingLink; setPendingLink(null); setLinkValue(u); void importLink(u); }}>Nhập link</button>
            <button className="btn-quiet" autoFocus onClick={() => setPendingLink(null)}>Bỏ qua</button>
          </div>
        </div>
      )}
      {welcome && (
        <div role="status" className="mb-4 flex items-start justify-between gap-3 rounded-lg border border-line bg-surface p-4">
          <div>
            <p className="font-medium">Chào {me.person?.name ?? "bạn"}, bạn đã vào được rồi.</p>
            <p className="mt-0.5 text-sm text-muted">Chọn file hoặc dán link bên dưới để in. Lần sau chỉ cần mở lại link này trên máy của bạn.</p>
          </div>
          <button className="btn-quiet !min-h-[44px] !min-w-[44px] shrink-0 !px-0 text-muted" onClick={() => setWelcome(false)} aria-label="Đóng lời chào">
            <X className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
          </button>
        </div>
      )}
      {!hasItems && limit !== null && (
        <p className="mb-3 text-sm text-muted">Hôm nay bạn còn <strong className="font-semibold text-ink">{remaining}</strong> trên {limit} trang.</p>
      )}
      {!hasItems && outsideHours && (
        <p role="status" className="mb-3 rounded bg-warn-soft p-3 text-sm text-warn">Ngoài giờ cho phép in ({hoursText}). Hãy quay lại trong khung giờ này.</p>
      )}

      {!hasItems && (
        <IntakeZone
        onFiles={addFiles} onLink={importLink} maxMb={me.max_upload_mb} exts={exts} officeSupported={me.office_supported}
        compact={false} linkBusy={linkBusy} linkError={linkError} clearLinkError={() => setLinkError("")}
        linkValue={linkValue} setLinkValue={setLinkValue}
        aside={(
          <button type="button" onClick={() => setPrinterOpen(true)} aria-haspopup="dialog"
            className="flex min-h-[56px] w-full items-center justify-between gap-3 rounded-lg border border-line bg-surface px-4 py-3 text-left text-sm transition-colors hover:bg-sunken">
            <span className="flex min-w-0 items-center gap-3">
              <PrinterIcon className="h-[18px] w-[18px] shrink-0 text-muted" aria-hidden strokeWidth={1.75} />
              <span className="min-w-0">
                <span className="block truncate font-medium">{selected?.name ?? "Chưa có máy in"}</span>
                {st && <span className="flex items-center gap-1.5 text-xs text-muted"><span className={cn("h-2 w-2 shrink-0 rounded-full", TONE_DOT[st.tone])} aria-hidden /><span className="truncate">{st.label}</span></span>}
              </span>
            </span>
            <ChevronDown className="h-4 w-4 shrink-0 text-muted" aria-hidden strokeWidth={1.75} />
          </button>
        )}
      />
      )}

      {hasItems && (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] lg:items-start lg:gap-6 [&>*]:min-w-0">
         <div className="min-w-0 space-y-4">
          <div className="card">
          <ul className="divide-y divide-line" aria-label="Danh sách file">
            {items.map((it) => {
              const active = current?.uid === it.uid;
              return (
                <li key={it.uid} className={cn("flex items-center gap-3 px-3 py-2", active && items.length > 1 && "bg-sunken")}>
                  <button type="button" className="flex h-[44px] w-[44px] shrink-0 items-center justify-center" disabled={it.state !== "ready"} onClick={() => setSelUid(it.uid)} aria-label={`Xem trước ${it.name}`}>
                    {it.upload && <img src={pageImageUrl(it.upload.id, 1, 120, uploadVersion(it.upload))} alt="" className="max-h-full max-w-full rounded-sm border border-line bg-white object-contain" loading="lazy" />}
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm font-medium" title={it.name}>{it.name}</div>
                    <div className="text-xs text-muted">
                      {it.state === "uploading" && (it.file ? (it.progress < 100 ? `Đang tải lên ${it.progress}%` : "Đang chuyển sang PDF...") : "Đang tải từ link...")}
                      {it.state === "ready" && <>{it.upload!.pages} trang · {formatSize(it.size)}</>}
                      {it.state === "error" && <span className="text-err">{it.error} <button className="font-medium underline" onClick={() => void startUpload(it)}>Thử lại</button></span>}
                    </div>
                    {it.state === "uploading" && it.file && (
                      <div className="mt-1 h-1 overflow-hidden rounded-full bg-sunken" role="progressbar" aria-valuenow={it.progress} aria-valuemin={0} aria-valuemax={100} aria-label="Tiến độ tải lên">
                        <div className="h-full bg-ink transition-[width]" style={{ width: `${it.progress}%` }} />
                      </div>
                    )}
                  </div>
                  {it.state === "uploading" && <Spinner className="h-4 w-4 text-muted" />}
                  <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-muted" onClick={() => remove(it)} aria-label={`Xóa ${it.name}`} disabled={busy}>
                    <X className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="border-t border-line px-3 py-2">
            <IntakeZone
              onFiles={addFiles} onLink={importLink} maxMb={me.max_upload_mb} exts={exts} officeSupported={me.office_supported}
              compact linkBusy={linkBusy} linkError={linkError} clearLinkError={() => setLinkError("")}
              linkValue={linkValue} setLinkValue={setLinkValue}
            />
          </div>
          </div>

          {selected && !selected.online && (
            <p role="status" className="flex items-start gap-2 rounded bg-warn-soft p-3 text-sm text-warn">
              <AlertTriangle className="mt-0.5 h-[18px] w-[18px] shrink-0" aria-hidden strokeWidth={1.75} />
              Máy tính ở nhà đang ngoại tuyến. Lệnh in sẽ chờ đến khi máy bật lại{!isAdmin && ". Liên hệ chủ máy nếu cần gấp"}.
            </p>
          )}
         </div>
         {current?.upload && <div className="card min-w-0 p-4 lg:sticky lg:top-6"><PaperPreview upload={current.upload} opts={view} /></div>}
        </div>
      )}

      {hasItems && (
        <div className="fixed inset-x-0 bottom-[calc(var(--nav-h)+var(--safe-bottom))] z-30 border-t border-line bg-surface md:bottom-0 md:left-rail">
          <div className="mx-auto max-w-5xl px-4 pb-3 pt-2 md:px-8 md:pb-4">
            {(blocked || needsApproval || remaining !== null) && (
              <p role="status" className={cn("mb-1 text-xs", blocked ? "text-err" : needsApproval ? "text-warn" : "text-muted")}>
                {overQuota ? `Vượt hạn mức hôm nay: cần ${estimate} trang, còn ${remaining}.`
                  : overJob ? `Quá số trang tối đa cho một lệnh (${policy!.max_pages_per_job} trang).`
                  : outsideHours ? `Ngoài giờ cho phép in (${hoursText}).`
                  : needsApproval ? "Lệnh này lớn nên cần chủ máy duyệt trước khi in."
                  : `Hôm nay bạn còn ${remaining} trên ${limit} trang (lệnh này dùng ${estimate}).`}
              </p>
            )}
            {selected?.paused && (
              <p role="status" className="mb-2 flex items-start gap-2 rounded bg-warn-soft p-3 text-sm text-warn">
                <span>Tạm dừng: chủ máy đang tạm dừng {selected.name}. Lệnh in sẽ xếp hàng và in khi máy được bật lại.</span>
              </p>
            )}
            {selected?.online && selected.status?.blocking && (
              <p role="status" className="mb-1 flex items-start gap-1.5 text-xs text-warn">
                <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" aria-hidden strokeWidth={1.75} />
                <span>{printerProblemText(selected.name, selected.status.problem, selected.status.warning)} Bạn vẫn có thể gửi lệnh in.</span>
              </p>
            )}
            <p className="mb-2 min-h-[20px] truncate text-sm" aria-live="polite">
              {uploading ? <span className="text-muted">Đang chuẩn bị file...</span> : summary ? <span className="font-medium">{summary}</span> : <span className="text-muted">Chưa có file nào sẵn sàng</span>}
            </p>
            <div className="flex items-stretch gap-2">
              <button className="btn-ghost min-w-0 flex-1 !justify-between !px-3 text-left" onClick={() => setPrinterOpen(true)} aria-haspopup="dialog" aria-label={`Máy in: ${selected?.name ?? "chưa chọn"}. Bấm để đổi`}>
                <span className="min-w-0">
                  <span className="block truncate text-sm font-medium leading-tight">{selected?.name ?? "Chưa có máy in"}</span>
                  {st && <span className="flex items-center gap-1.5 text-xs leading-tight text-muted"><span className={cn("h-2 w-2 shrink-0 rounded-full", TONE_DOT[st.tone])} aria-hidden /><span className="truncate">{st.label}</span></span>}
                </span>
                {printerOpen ? <ChevronUp className="h-4 w-4 shrink-0 text-muted" aria-hidden strokeWidth={1.75} /> : <ChevronDown className="h-4 w-4 shrink-0 text-muted" aria-hidden strokeWidth={1.75} />}
              </button>
              <button className="btn-ghost shrink-0 !px-3" onClick={() => setOptsOpen(true)} aria-haspopup="dialog" aria-label="Tùy chọn in">
                <SlidersHorizontal className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
                <span className="max-[400px]:hidden">Tùy chọn</span>
              </button>
              <button className="btn-primary min-w-[88px] !px-6 text-lg" disabled={busy || uploading || !selected || !ready.length || blocked} onClick={submit}>
                {busy ? <Spinner /> : null}{busy ? "Đang gửi" : "In"}
              </button>
            </div>
          </div>
        </div>
      )}

      <PrinterSheet open={printerOpen} onClose={() => setPrinterOpen(false)} printers={list} selected={sel} onPick={choose} isAdmin={isAdmin} />
      <OptionsSheet open={optsOpen} onClose={() => setOptsOpen(false)} opts={view} set={setOpt} patch={patchOpts} printer={selected} current={current?.upload} summary={summary} policy={policy}
        onOffice={current?.upload ? async (sheets, scaling) => { const u = await api.setOffice(current.upload!.id, sheets, scaling); patchItem(current.uid, { upload: u, ranges: "" }); } : undefined} />
    </div>
  );
}
