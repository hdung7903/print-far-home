import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AlertTriangle, Plus, SlidersHorizontal, X, Link2 } from "lucide-react";
import { api, pageImageUrl, uploadFile, uploadVersion } from "../api";
import type { Me, PrintOptions, Upload } from "../types";
import OptionsSheet, { OptionsForm } from "../components/OptionsSheet";
import PaperPreview from "../components/PaperPreview";
import { DropSheet, LinkRow, PhoneHint } from "../components/IntakeZone";
import JobStatusView from "../components/JobStatusView";
import { printerProblemText } from "../components/SupplyStatus";
import { Spinner } from "../components/ui";
import { DEFAULT_OPTS, RANGE_RE, applyPolicy, clampToCaps, effectivePages, inAllowedHours, pageEstimate, smartDefaults, summaryLine } from "../printopts";
import { clearHashParams, go, parseHash } from "../route";
import { rememberJob } from "../reprint";
import { takeShared } from "../shareInbox";
import { cn, extOf, firstUrl, formatSize, looksLikeUrl } from "../util";
import { useDesktop } from "../hooks";
import type { PrinterSelection } from "../printerSelect";
import { pkey } from "../components/PrinterSheet";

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

export default function PrintPage({ me, ps }: { me: Me; ps: PrinterSelection }) {
  const qc = useQueryClient();
  const isAdmin = me.role === "admin";
  const policy = isAdmin ? undefined : me.policy;
  const limit = me.limits?.daily_page_limit ?? null;
  const { selected } = ps;
  const desktop = useDesktop();
  const inputRef = useRef<HTMLInputElement>(null);
  const barRef = useRef<HTMLDivElement>(null);
  const [barH, setBarH] = useState(0);
  const [leaving, setLeaving] = useState(false);
  const [showLink, setShowLink] = useState(false);
  const [asideDrag, setAsideDrag] = useState(false);
  const stored = useRef(loadOpts());
  const touched = useRef(!!stored.current);
  const [items, setItems] = useState<Item[]>([]);
  const [selUid, setSelUid] = useState<number | null>(null);
  const [opts, setOpts] = useState<PrintOptions>(stored.current ?? DEFAULT_OPTS);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<{ id: string; name: string }[] | null>(null);
  const [optsOpen, setOptsOpen] = useState(false);
  const [linkValue, setLinkValue] = useState("");
  const [linkBusy, setLinkBusy] = useState(false);
  const [welcome, setWelcome] = useState(false);
  const [pendingLink, setPendingLink] = useState<string | null>(null);
  const [linkError, setLinkError] = useState("");
  const [pendingFiles, setPendingFiles] = useState<File[] | null>(null);
  const [showWho, setShowWho] = useState(false);
  const uid = useRef(0);
  const addUploadRef = useRef<(up: Upload) => void>(() => {});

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
    localStorage.setItem("pfh.printer", pkey(selected));
    setBusy(true);
    const created: { id: string; name: string }[] = [];
    const doneUids: number[] = [];
    for (const it of ready) {
      try {
        const o = { ...eff, page_ranges: it.ranges.trim() };
        const job = await api.createJob({ upload_id: it.upload!.id, agent_id: selected.agent_id, printer_id: selected.id, options: o });
        rememberJob(job.id, { upload_id: it.upload!.id, agent_id: selected.agent_id, printer_id: selected.id, options: o, expires_at: it.upload!.expires_at });
        created.push({ id: job.id, name: it.name });
        doneUids.push(it.uid);
      } catch (e) {
        toast.error(`"${it.name}": ${(e as Error).message}`);
      }
    }
    qc.invalidateQueries({ queryKey: ["jobs"] });
    qc.invalidateQueries({ queryKey: ["me"] });
    if (created.length) {
      // The one orchestrated motion: the sheet slides down and out, then the job status view takes over.
      if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        setLeaving(true);
        await new Promise((r) => window.setTimeout(r, 360));
      }
      setItems((p) => p.filter((x) => !doneUids.includes(x.uid)));
      setLeaving(false);
      setSent(created);
    }
    setBusy(false);
  };

  const hasItems = items.length > 0;
  const showBar = hasItems && !desktop;
  const hasBar = showBar && !sent;
  // Keep the page clear of the fixed action bar on phones.
  useEffect(() => {
    const el = barRef.current;
    if (!hasBar || !el) { setBarH(0); return; }
    const ro = new ResizeObserver(() => setBarH(el.offsetHeight));
    ro.observe(el);
    setBarH(el.offsetHeight);
    return () => ro.disconnect();
  }, [hasBar]);

  if (sent) {
    return <div className="px-4 pb-6 pt-4 lg:p-8"><JobStatusView jobs={sent} onBack={() => setSent(null)} onHistory={() => go("jobs")} /></div>;
  }

  const pick = () => inputRef.current?.click();
  const linkProps = { onLink: importLink, linkBusy, linkError, clearLinkError: () => setLinkError(""), linkValue, setLinkValue };
  const quota = limit !== null && remaining !== null ? (
    <div className="space-y-1.5">
      <p className="text-sm text-pencil-deep lg:text-pencil">Còn <strong className="font-semibold text-graphite">{remaining}</strong> trang hôm nay</p>
      <div className="h-1 overflow-hidden rounded-full bg-rule/70" role="meter" aria-label="Số trang còn lại hôm nay" aria-valuemin={0} aria-valuemax={limit} aria-valuenow={remaining}>
        <div className={cn("h-full rounded-full", remaining === 0 ? "bg-err" : "bg-pencil-deep")} style={{ width: `${limit ? (remaining / limit) * 100 : 0}%` }} />
      </div>
    </div>
  ) : null;

  // Everything the person must know before pressing In.
  const notes = (
    <>
      {(blocked || needsApproval) && (
        <p role="status" className={cn("text-sm", blocked ? "text-err" : "text-warn-text")}>
          {overQuota ? `Vượt hạn mức hôm nay: cần ${estimate} trang, còn ${remaining}.`
            : overJob ? `Quá số trang tối đa cho một lệnh (${policy!.max_pages_per_job} trang).`
            : outsideHours ? `Ngoài giờ cho phép in (${hoursText}).`
            : "Lệnh này lớn nên cần chủ máy duyệt trước khi in."}
        </p>
      )}
      {selected?.paused && (
        <p role="status" className="rounded bg-warn-soft p-2.5 text-sm text-warn-text">Chủ máy đang tạm dừng {selected.name}. Lệnh in sẽ xếp hàng và in khi máy được bật lại.</p>
      )}
      {selected && !selected.online && (
        <p role="status" className="flex items-start gap-2 rounded bg-warn-soft p-2.5 text-sm text-warn-text">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden strokeWidth={1.75} />
          Máy tính ở nhà đang ngoại tuyến. Lệnh in sẽ chờ đến khi máy bật lại{!isAdmin && ". Liên hệ chủ máy nếu cần gấp"}.
        </p>
      )}
      {selected?.online && selected.status?.blocking && (
        <p role="status" className="flex items-start gap-2 text-sm text-warn-text">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden strokeWidth={1.75} />
          <span>{printerProblemText(selected.name, selected.status.problem, selected.status.warning)} Bạn vẫn có thể gửi lệnh in.</span>
        </p>
      )}
    </>
  );

  const printDisabled = busy || uploading || !selected || !ready.length || blocked;
  const summaryText = uploading ? "Đang chuẩn bị file..." : summary || "Chưa có file nào sẵn sàng";
  const quotaInline = !blocked && !needsApproval && remaining !== null && ready.length > 0
    ? `Dùng ${estimate} trên ${remaining} trang còn lại` : "";

  const printButton = (
    <button className="btn-primary min-h-12 min-w-[112px] !px-8 text-lg" disabled={printDisabled} onClick={submit}>
      {busy ? <Spinner /> : null}{busy ? "Đang gửi" : "In"}
    </button>
  );

  const bannerNodes = (
    <>
      {showWho && (
        <p className="text-sm text-pencil-deep">
          Đang dùng tên: <span className="font-medium text-graphite">{me.person?.name ?? (isAdmin ? "Chủ máy" : "Khách")}</span>
          {". "}
          <button type="button" className="underline" onClick={() => void notYou()}>Không phải bạn? Đăng xuất</button>
        </p>
      )}
      {pendingFiles && (
        <div role="alertdialog" aria-label="Thêm file này?" className="space-y-3 rounded-lg border border-rule bg-paper p-4">
          <p className="font-medium">Thêm {pendingFiles.length > 1 ? `${pendingFiles.length} file` : "file"} này để in?</p>
          <ul className="space-y-0.5 text-sm text-pencil">
            {pendingFiles.slice(0, 5).map((f, i) => <li key={i} className="truncate">{f.name}, {formatSize(f.size)}</li>)}
            {pendingFiles.length > 5 && <li>và {pendingFiles.length - 5} file khác</li>}
          </ul>
          <div className="flex gap-2">
            <button className="btn-primary" onClick={() => { const f = pendingFiles; setPendingFiles(null); addFiles(f); }}>Thêm vào</button>
            <button className="btn-quiet" autoFocus onClick={() => setPendingFiles(null)}>Bỏ qua</button>
          </div>
        </div>
      )}
      {pendingLink && (
        <div role="alertdialog" aria-label="Nhập link này?" className="space-y-3 rounded-lg border border-rule bg-paper p-4">
          <p className="font-medium">Nhập link này?</p>
          <p className="break-all text-sm text-pencil">{pendingLink}</p>
          <div className="flex gap-2">
            <button className="btn-primary" onClick={() => { const u = pendingLink; setPendingLink(null); setLinkValue(u); void importLink(u); }}>Nhập link</button>
            <button className="btn-quiet" autoFocus onClick={() => setPendingLink(null)}>Bỏ qua</button>
          </div>
        </div>
      )}
      {welcome && (
        <div role="status" className="flex items-start justify-between gap-3 rounded-lg border border-rule bg-paper p-4">
          <div>
            <p className="font-medium">Chào {me.person?.name ?? "bạn"}, bạn đã vào được rồi.</p>
            <p className="mt-0.5 text-sm text-pencil">Chọn file hoặc dán link để in. Lần sau chỉ cần mở lại link này trên máy của bạn.</p>
          </div>
          <button className="btn-quiet !min-h-[44px] !min-w-[44px] shrink-0 !px-0 text-pencil" onClick={() => setWelcome(false)} aria-label="Đóng lời chào">
            <X className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
          </button>
        </div>
      )}
      {outsideHours && !hasItems && (
        <p role="status" className="rounded bg-warn-soft p-3 text-sm text-warn-text">Ngoài giờ cho phép in ({hoursText}). Hãy quay lại trong khung giờ này.</p>
      )}
    </>
  );

  const itemStatus = (it: Item) => (
    <>
      {it.state === "uploading" && (it.file ? (it.progress < 100 ? `Đang tải lên ${it.progress}%` : "Đang chuyển sang PDF...") : "Đang tải từ link...")}
      {it.state === "ready" && <>{it.upload!.pages} trang{desktop ? `, ${formatSize(it.size)}` : ""}</>}
      {it.state === "error" && <span className="text-err">{it.error} <button className="font-medium underline" onClick={() => void startUpload(it)}>Thử lại</button></span>}
    </>
  );

  // Phones: files are tabs above the paper.
  const tabs = (
    <>
    <ul className="flex gap-2 overflow-x-auto px-4 pt-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" aria-label="Danh sách file">
      {items.map((it) => {
        const active = current?.uid === it.uid;
        return (
          <li key={it.uid} className="shrink-0">
            <div className={cn("relative flex h-12 max-w-[min(250px,72vw)] items-center overflow-hidden rounded border bg-paper", active ? "border-ink ring-1 ring-ink" : "border-rule")}>
              <button type="button" className="flex h-full min-w-0 flex-1 flex-col items-start justify-center pl-3 text-left" disabled={it.state !== "ready"} onClick={() => setSelUid(it.uid)} aria-label={`Xem trước ${it.name}`} aria-current={active ? "true" : undefined}>
                <span className="w-full truncate text-sm font-medium leading-tight" title={it.name}>{it.name}</span>
                <span className="text-sm leading-tight text-pencil">{itemStatus(it)}</span>
              </button>
              <button className="flex h-full w-[44px] shrink-0 items-center justify-center text-pencil" onClick={() => remove(it)} aria-label={`Xóa ${it.name}`} disabled={busy}>
                <X className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
              </button>
              {it.state === "uploading" && it.file && (
                <div className="absolute inset-x-0 bottom-0 h-1 bg-rule" role="progressbar" aria-valuenow={it.progress} aria-valuemin={0} aria-valuemax={100} aria-label="Tiến độ tải lên">
                  <div className="h-full bg-graphite transition-[width]" style={{ width: `${it.progress}%` }} />
                </div>
              )}
            </div>
          </li>
        );
      })}
    </ul>
    <div className="flex gap-2 px-4 pb-1 pt-2">
      <button className="btn-ghost btn-sm !min-h-[44px]" onClick={pick}><Plus className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />Thêm file</button>
      <button className="btn-ghost btn-sm !min-h-[44px]" aria-expanded={showLink || !!linkError || linkBusy} onClick={() => setShowLink((v) => !v)}><Link2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />Dán link</button>
    </div>
    </>
  );

  // Desktop: files are a list in the side panel.
  const fileList = (
    <ul className="-mx-2" aria-label="Danh sách file">
      {items.map((it) => {
        const active = current?.uid === it.uid;
        return (
          <li key={it.uid} className={cn("flex items-center gap-3 rounded px-2 py-1.5", active && items.length > 1 && "bg-ink-tint")}>
            <button type="button" className="flex h-12 w-[40px] shrink-0 items-center justify-center" disabled={it.state !== "ready"} onClick={() => setSelUid(it.uid)} aria-label={`Xem trước ${it.name}`}>
              {it.upload && <img src={pageImageUrl(it.upload.id, 1, 120, uploadVersion(it.upload))} alt="" className="max-h-full max-w-full rounded-paper bg-white object-contain shadow-sheet" loading="lazy" />}
            </button>
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium" title={it.name}>{it.name}</div>
              <div className="text-sm text-pencil">{itemStatus(it)}</div>
              {it.state === "uploading" && it.file && (
                <div className="mt-1 h-1 overflow-hidden rounded-full bg-rule" role="progressbar" aria-valuenow={it.progress} aria-valuemin={0} aria-valuemax={100} aria-label="Tiến độ tải lên">
                  <div className="h-full bg-graphite transition-[width]" style={{ width: `${it.progress}%` }} />
                </div>
              )}
            </div>
            {it.state === "uploading" && <Spinner className="h-4 w-4 text-pencil" />}
            <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0 text-pencil" onClick={() => remove(it)} aria-label={`Xóa ${it.name}`} disabled={busy}>
              <X className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
            </button>
          </li>
        );
      })}
    </ul>
  );

  const stageSheet = !hasItems ? (
    <DropSheet onPick={pick} onFiles={addFiles} maxMb={me.max_upload_mb} exts={exts} officeSupported={me.office_supported} />
  ) : current?.upload ? (
    <PaperPreview upload={current.upload} opts={view} leaving={leaving} />
  ) : (
    <div className="sheet-paper mx-auto flex w-[78%] max-w-[420px] flex-col items-center justify-center gap-3 px-6 text-center lg:max-w-[min(480px,calc((100dvh-var(--bar-h)-120px)/1.414))]" style={{ aspectRatio: "1 / 1.414" }}>
      {uploading ? <><Spinner className="h-6 w-6 text-pencil" /><p className="text-sm text-pencil-deep">Đang chuẩn bị file...</p></> : <p className="text-sm text-pencil-deep">Chưa có file nào in được. Thử lại hoặc thêm file khác.</p>}
    </div>
  );

  const hiddenInput = (
    <input ref={inputRef} type="file" multiple hidden accept={exts.join(",")} aria-label="Chọn file"
      onChange={(e) => { addFiles(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
  );

  const optionsForm = (inline: boolean) => (
    <OptionsForm opts={view} set={setOpt} patch={patchOpts} printer={selected} current={current?.upload} policy={policy} inline={inline}
      onOffice={current?.upload ? async (sheets, scaling) => { const u = await api.setOffice(current.upload!.id, sheets, scaling); patchItem(current.uid, { upload: u, ranges: "" }); } : undefined} />
  );

  if (desktop) {
    return (
      <div className="grid grid-cols-[minmax(0,1fr)_380px]" style={{ height: "calc(100dvh - var(--bar-h))" }}>
        {hiddenInput}
        <section
          aria-label="Bản xem trước"
          className={cn("min-h-0 min-w-0 overflow-y-auto overflow-x-hidden p-6", leaving && "overflow-hidden")}
          onDragOver={hasItems ? (e) => e.preventDefault() : undefined}
          onDrop={hasItems ? (e) => { e.preventDefault(); addFiles(Array.from(e.dataTransfer.files)); } : undefined}
        >
          <div className="mx-auto flex min-h-full max-w-[860px] flex-col justify-center gap-4">
            {bannerNodes}
            {stageSheet}
          </div>
        </section>
        <aside
          aria-label="File và tùy chọn in"
          className={cn("flex min-h-0 flex-col border-l border-rule bg-paper", asideDrag && "ring-2 ring-inset ring-ink")}
          onDragOver={(e) => { e.preventDefault(); setAsideDrag(true); }}
          onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setAsideDrag(false); }}
          onDrop={(e) => { e.preventDefault(); setAsideDrag(false); addFiles(Array.from(e.dataTransfer.files)); }}
        >
          <div className="min-h-0 flex-1 space-y-6 overflow-y-auto p-5">
            <section className="space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-lg">File để in</h2>
                {hasItems && <button className="btn-ghost btn-sm" onClick={pick}><Plus className="h-4 w-4" aria-hidden strokeWidth={1.75} />Thêm file</button>}
              </div>
              {hasItems ? fileList : <p className="text-sm text-pencil">Chưa có file nào.</p>}
              <LinkRow {...linkProps} />
              {quota}
              <PhoneHint />
            </section>
            <section className="space-y-3">
              <h2 className="text-lg">Tùy chọn in</h2>
              {optionsForm(true)}
            </section>
          </div>
          <div className="space-y-2 border-t border-rule bg-paper p-5">
            {notes}
            <p className="min-h-[40px] text-base font-medium" aria-live="polite">{summaryText}</p>
            {quotaInline && <p className="text-sm text-pencil">{quotaInline}</p>}
            <div className="[&>button]:w-full">{printButton}</div>
          </div>
        </aside>
      </div>
    );
  }

  return (
    <div className="mx-auto w-full min-w-0 max-w-2xl" style={{ paddingBottom: barH }}>
      {hiddenInput}
      <div className="space-y-3 px-4 pt-3 empty:hidden">{bannerNodes}</div>
      {hasItems && tabs}
      {hasItems && (showLink || !!linkError || linkBusy) && <div className="px-4 pb-2"><LinkRow {...linkProps} /></div>}
      <section aria-label="Bản xem trước" className={cn("min-w-0 px-4", hasItems ? "pt-2" : "pt-6", leaving && "overflow-hidden")}>
        {stageSheet}
      </section>
      {!hasItems && (
        <div className="mx-auto mt-6 w-full max-w-[420px] space-y-4 px-4">
          <LinkRow {...linkProps} />
          {quota}
          <PhoneHint className="-ml-1" />
        </div>
      )}

      {showBar && (
        <div ref={barRef} className="fixed inset-x-0 z-30 border-t border-rule bg-paper px-4 pb-2 pt-2.5 shadow-[0_-4px_16px_rgba(35,39,46,.06)]" style={{ bottom: "calc(var(--nav-h) + var(--safe-bottom))" }}>
          <div className="mx-auto max-w-2xl space-y-1.5">
            {notes}
            <div className="flex items-center gap-2">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium leading-snug" aria-live="polite">{summaryText}</p>
                {quotaInline && <p className="text-sm text-pencil max-[359px]:hidden">{quotaInline}</p>}
              </div>
              <button className="btn-ghost shrink-0 !px-3" onClick={() => setOptsOpen(true)} aria-haspopup="dialog" aria-label="Tùy chọn in">
                <SlidersHorizontal className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} />
                <span className="max-[400px]:hidden">Tùy chọn</span>
              </button>
              {printButton}
            </div>
          </div>
        </div>
      )}

      <OptionsSheet open={optsOpen} onClose={() => setOptsOpen(false)} opts={view} set={setOpt} patch={patchOpts} printer={selected} current={current?.upload} summary={summary} policy={policy}
        onOffice={current?.upload ? async (sheets, scaling) => { const u = await api.setOffice(current.upload!.id, sheets, scaling); patchItem(current.uid, { upload: u, ranges: "" }); } : undefined} />
    </div>
  );
}
