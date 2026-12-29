import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, FilePlus2, Link2, Smartphone, UploadCloud } from "lucide-react";
import { cn, detectPlatform, isLocalUrl, looksLikeUrl } from "../util";
import { Spinner } from "./ui";

type Props = {
  onFiles: (files: File[]) => void;
  onLink: (url: string) => Promise<void>;
  maxMb: number;
  exts: string[];
  officeSupported: boolean;
  compact: boolean;
  linkBusy: boolean;
  linkError: string;
  clearLinkError: () => void;
  linkValue: string;
  setLinkValue: (v: string) => void;
  /** Printer card shown beside the drop zone on wide screens, below it on phones. */
  aside?: ReactNode;
};

/** True on touch-first devices (no hover, coarse pointer): drag-and-drop / Ctrl+V wording does not apply. */
function useCoarse() {
  const q = "(pointer: coarse) and (hover: none)";
  const [coarse, setCoarse] = useState(() => typeof matchMedia === "function" && matchMedia(q).matches);
  useEffect(() => {
    if (typeof matchMedia !== "function") return;
    const m = matchMedia(q);
    const on = () => setCoarse(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return coarse;
}

export default function IntakeZone({ onFiles, onLink, maxMb, exts, officeSupported, compact, linkBusy, linkError, clearLinkError, linkValue, setLinkValue, aside }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [showLink, setShowLink] = useState(false);
  const platform = detectPlatform();
  const coarse = useCoarse();
  const local = isLocalUrl(linkValue);
  const invalid = linkValue.trim() !== "" && !looksLikeUrl(linkValue);

  const submitLink = (e: React.FormEvent) => {
    e.preventDefault();
    const v = linkValue.trim();
    if (!v || linkBusy) return;
    if (!looksLikeUrl(v)) return;
    void onLink(v);
  };

  const linkForm = (
    <form onSubmit={submitLink} className="space-y-2" aria-busy={linkBusy}>
      <div>
        <label htmlFor="link-in" className="block text-sm font-medium">Dán link</label>
        <p id="link-hint" className="text-xs text-muted">Google Drive, Dropbox, OneDrive, Zalo, Telegram (kênh công khai) hoặc link tải trực tiếp</p>
      </div>
      <div className="flex flex-col gap-2 sm:flex-row lg:flex-col">
        <div className="relative min-w-0 flex-1">
          <Link2 className="pointer-events-none absolute left-3 top-1/2 h-[18px] w-[18px] -translate-y-1/2 text-muted" aria-hidden strokeWidth={1.75} />
          <input
            id="link-in" type="url" inputMode="url" autoComplete="off" autoCapitalize="off" spellCheck={false}
            className={cn("input !pl-10", (linkError || invalid) && "!border-err")}
            placeholder="https://drive.google.com/file/d/..." value={linkValue} disabled={linkBusy}
            aria-invalid={!!linkError || invalid} aria-describedby={linkError ? "link-hint link-err" : "link-hint"}
            onChange={(e) => { setLinkValue(e.target.value); if (linkError) clearLinkError(); }}
          />
        </div>
        <button className="btn-ghost w-full shrink-0 sm:w-auto lg:w-full" disabled={linkBusy || !linkValue.trim() || invalid}>
          {linkBusy ? <><Spinner /> Đang tải</> : <>Lấy file <ArrowRight className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /></>}
        </button>
      </div>
      {linkBusy && <p className="text-xs text-muted" role="status">Đang tải file từ link, có thể mất vài giây...</p>}
      {invalid && !linkBusy && (local
        ? <p role="alert" className="text-xs text-err">Link dạng blob:, data:, file: chỉ tồn tại trong trình duyệt hoặc app đang mở (Facebook, Messenger...), máy in không mở được. Nhấn giữ ảnh/file → Lưu ảnh hoặc Tải xuống, rồi bấm Chọn file. Với Facebook/Messenger có thể dùng Chia sẻ → In với Print Far Home.</p>
        : <p className="text-xs text-err">Link phải bắt đầu bằng http:// hoặc https://</p>)}
      {linkError && <p id="link-err" role="alert" className="text-xs text-err">{linkError}</p>}
    </form>
  );

  const hidden = (
    <input ref={inputRef} type="file" multiple hidden accept={exts.join(",")} aria-label="Chọn file"
      onChange={(e) => { onFiles(Array.from(e.target.files ?? [])); e.target.value = ""; }} />
  );

  if (compact) {
    return (
      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <button className="btn-quiet btn-sm -ml-2" onClick={() => inputRef.current?.click()}><FilePlus2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Thêm file</button>
          <button className="btn-quiet btn-sm" aria-expanded={showLink || !!linkError || linkBusy} onClick={() => setShowLink((s) => !s)}><Link2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Dán link</button>
        </div>
        {(showLink || linkError || linkBusy) && linkForm}
        {hidden}
      </div>
    );
  }

  const sub = `PDF, ảnh, Word, Excel, PowerPoint${exts.includes(".zip") ? ", file nén ZIP/RAR/7z" : ""}. Tối đa ${maxMb} MB mỗi file, chọn được nhiều file.`;
  const noOffice = !officeSupported && " Máy chủ chưa chuyển đổi được file Office.";

  return (
    <section aria-label="Thêm file để in" className="grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_340px] lg:items-start lg:gap-6 [&>*]:min-w-0">
      {coarse ? (
        <div
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); onFiles(Array.from(e.dataTransfer.files)); }}
          className={cn("rounded-lg border bg-surface p-4", drag ? "border-ink" : "border-line")}
        >
          <h1 className="text-xl">Chọn file để in</h1>
          <p className="mt-1 text-sm text-muted">Ảnh, PDF, Word, Excel, PowerPoint. Tối đa {maxMb} MB mỗi file.{noOffice}</p>
          <button className="btn-primary mt-4 min-h-[52px] w-full text-lg" onClick={() => inputRef.current?.click()}>
            <FilePlus2 className="h-5 w-5" aria-hidden strokeWidth={1.75} /> Chọn file
          </button>
          {hidden}
        </div>
      ) : (
        <div
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); onFiles(Array.from(e.dataTransfer.files)); }}
          className={cn("flex flex-col items-center justify-center rounded-lg border border-dashed px-6 py-12 text-center transition-colors lg:min-h-[400px]",
            drag ? "border-ink bg-sunken" : "border-line-strong bg-surface hover:border-muted")}
        >
          <span className="flex h-12 w-12 items-center justify-center rounded-lg bg-sunken text-ink" aria-hidden>
            <UploadCloud className="h-6 w-6" strokeWidth={1.75} />
          </span>
          <h1 className="mt-4 text-xl">Thả file, dán (Ctrl+V) hoặc chọn file</h1>
          <p className="mx-auto mt-1 max-w-sm text-sm text-muted">{sub}{noOffice}</p>
          <button className="btn-primary mt-6 min-w-[200px]" onClick={() => inputRef.current?.click()}>
            <FilePlus2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Chọn file
          </button>
          {hidden}
        </div>
      )}

      <div className="min-w-0 space-y-3">
        {aside}
        <div className="rounded-lg border border-line bg-surface p-4">{linkForm}</div>
        {platform !== "other" && (
          <a href="#/iphone" className="flex min-h-[56px] items-center justify-between gap-3 rounded-lg border border-line bg-surface px-4 py-3 text-sm transition-colors hover:bg-sunken">
            <span className="flex min-w-0 items-center gap-3">
              <Smartphone className="h-[18px] w-[18px] shrink-0 text-muted" aria-hidden strokeWidth={1.75} />
              <span className="min-w-0">
                <span className="block font-medium">{platform === "ios" ? "Thêm vào iPhone" : "Thêm vào màn hình chính"}</span>
                <span className="block text-xs text-muted">{platform === "ios" ? "In thẳng từ nút Chia sẻ của Zalo, Ảnh, Tệp" : "Để có mục In trong nút Chia sẻ của Android"}</span>
              </span>
            </span>
            <ArrowRight className="h-[18px] w-[18px] shrink-0 text-muted" aria-hidden strokeWidth={1.75} />
          </a>
        )}
      </div>
    </section>
  );
}
