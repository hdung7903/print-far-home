import { useRef, useState } from "react";
import { ArrowRight, FilePlus2, Link2, Smartphone } from "lucide-react";
import { cn, detectPlatform, looksLikeUrl } from "../util";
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
};

export default function IntakeZone({ onFiles, onLink, maxMb, exts, officeSupported, compact, linkBusy, linkError, clearLinkError, linkValue, setLinkValue }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [drag, setDrag] = useState(false);
  const [showLink, setShowLink] = useState(false);
  const platform = detectPlatform();
  const invalid = linkValue.trim() !== "" && !looksLikeUrl(linkValue);

  const submitLink = (e: React.FormEvent) => {
    e.preventDefault();
    const v = linkValue.trim();
    if (!v || linkBusy) return;
    if (!looksLikeUrl(v)) return;
    void onLink(v);
  };

  const linkForm = (
    <form onSubmit={submitLink} className="space-y-1.5" aria-busy={linkBusy}>
      <label htmlFor="link-in" className="label">Dán link (Google Drive, Dropbox, OneDrive, Zalo hoặc link tải trực tiếp)</label>
      <div className="flex gap-2">
        <div className="relative min-w-0 flex-1">
          <Link2 className="pointer-events-none absolute left-3 top-1/2 h-[18px] w-[18px] -translate-y-1/2 text-muted" aria-hidden strokeWidth={1.75} />
          <input
            id="link-in" type="url" inputMode="url" autoComplete="off" autoCapitalize="off" spellCheck={false}
            className={cn("input !pl-10", (linkError || invalid) && "!border-err")}
            placeholder="https://drive.google.com/file/d/..." value={linkValue} disabled={linkBusy}
            aria-invalid={!!linkError || invalid} aria-describedby={linkError ? "link-err" : undefined}
            onChange={(e) => { setLinkValue(e.target.value); if (linkError) clearLinkError(); }}
          />
        </div>
        <button className="btn-ghost shrink-0" disabled={linkBusy || !linkValue.trim() || invalid}>
          {linkBusy ? <><Spinner /> Đang tải</> : <>Lấy file <ArrowRight className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /></>}
        </button>
      </div>
      {linkBusy && <p className="text-xs text-muted" role="status">Đang tải file từ link, có thể mất vài giây...</p>}
      {invalid && !linkBusy && <p className="text-xs text-err">Link phải bắt đầu bằng http:// hoặc https://</p>}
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

  return (
    <section aria-label="Thêm file để in" className="space-y-5">
      <div
        onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); onFiles(Array.from(e.dataTransfer.files)); }}
        className={cn("rounded-lg border border-dashed px-4 py-8 text-center transition-colors md:py-12", drag ? "border-ink bg-sunken" : "border-line-strong bg-surface")}
      >
        <h1 className="text-xl">Thả file, dán (Ctrl+V) hoặc chọn file</h1>
        <p className="mx-auto mt-1 max-w-sm text-sm text-muted">
          PDF, ảnh, Word, Excel, PowerPoint. Tối đa {maxMb} MB mỗi file, chọn được nhiều file.
          {!officeSupported && " Máy chủ chưa chuyển đổi được file Office."}
        </p>
        <button className="btn-primary mt-5 min-w-[200px]" onClick={() => inputRef.current?.click()}>
          <FilePlus2 className="h-[18px] w-[18px]" aria-hidden strokeWidth={1.75} /> Chọn file
        </button>
        {hidden}
      </div>

      <div className="rounded-lg border border-line bg-surface p-4">{linkForm}</div>

      {platform !== "other" && (
        <a href="#/iphone" className="flex min-h-[44px] items-center justify-between gap-3 rounded-lg border border-line bg-surface px-4 py-3 text-sm">
          <span className="flex items-center gap-3">
            <Smartphone className="h-[18px] w-[18px] shrink-0 text-muted" aria-hidden strokeWidth={1.75} />
            <span>
              <span className="block font-medium">{platform === "ios" ? "Thêm vào iPhone" : "Thêm vào màn hình chính"}</span>
              <span className="block text-xs text-muted">{platform === "ios" ? "In thẳng từ nút Chia sẻ của Zalo, Ảnh, Tệp" : "Để có mục In trong nút Chia sẻ của Android"}</span>
            </span>
          </span>
          <ArrowRight className="h-[18px] w-[18px] shrink-0 text-muted" aria-hidden strokeWidth={1.75} />
        </a>
      )}
    </section>
  );
}
