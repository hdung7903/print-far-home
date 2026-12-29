import { useState, type ReactNode } from "react";
import { ClipboardPaste, FileUp, Smartphone } from "lucide-react";
import { cn, detectPlatform, firstUrl, isLocalUrl, looksLikeUrl } from "../util";
import { useMedia } from "../hooks";
import { Spinner } from "./ui";

const MAX_LINK = 2048;

/** True on touch-first devices (no hover, coarse pointer): drag-and-drop / Ctrl+V wording does not apply. */
export const useCoarse = () => useMedia("(pointer: coarse) and (hover: none)");

/** The hero of the empty state: one A4 sheet of "giấy ô ly". The whole sheet is the tap target and the drop target. */
export function DropSheet({ onPick, onFiles, maxMb, exts, officeSupported }: {
  onPick: () => void; onFiles: (files: File[]) => void; maxMb: number; exts: string[]; officeSupported: boolean;
}) {
  const [drag, setDrag] = useState(false);
  const coarse = useCoarse();
  const accepted = `PDF, Word, Excel, ảnh${exts.includes(".zip") ? ", file nén" : ""}. Tối đa ${maxMb} MB`;
  const glow = " [text-shadow:0_0_8px_#fff,0_0_8px_#fff,0_0_3px_#fff]";
  return (
    <div
      onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
      onDragLeave={() => setDrag(false)}
      onDrop={(e) => { e.preventDefault(); setDrag(false); onFiles(Array.from(e.dataTransfer.files)); }}
      className="sheet-paper sheet-container group relative mx-auto w-[78%] max-w-[420px] overflow-hidden lg:w-full lg:max-w-[min(480px,calc((100dvh-var(--bar-h)-120px)/1.414))]"
      style={{ aspectRatio: "1 / 1.414" }}
    >
      <div className={cn("grid-paper absolute inset-0 transition-colors", drag ? "bg-ink-tint" : "lg:group-hover:bg-ink-tint/50")} aria-hidden />
      {drag && <div className="pointer-events-none absolute inset-0 border-2 border-dashed border-ink" aria-hidden />}
      <div className="relative flex h-full flex-col items-center justify-center px-[10cqw] text-center">
        <FileUp className="hidden h-12 w-12 text-graphite lg:block" strokeWidth={1.25} aria-hidden />
        <h1 className={"text-lg leading-snug lg:mt-4 lg:text-xl" + glow}>{drag ? "Thả file vào đây" : "Chọn file để in"}</h1>
        <p className={"mt-[2cqw] text-sm text-pencil-deep" + glow}>{accepted}</p>
        {!coarse && <p className={"mt-[1cqw] text-sm text-pencil-deep" + glow}>Hoặc kéo file vào đây, hoặc nhấn Ctrl+V</p>}
        {!officeSupported && <p className={"mt-2 text-sm text-warn-text" + glow}>Máy chủ chưa chuyển đổi được file Office.</p>}
        <span className="btn-primary mt-[6cqw] min-h-[52px] px-8 text-base lg:hidden" aria-hidden>Chọn file</span>
      </div>
      <button type="button" onClick={onPick} aria-label="Chọn file để in" className="absolute inset-0 rounded-paper focus-visible:outline-offset-[-3px]" />
    </div>
  );
}

/** One input with Dán (clipboard) and Lấy file. Keeps the existing validation and submit flow. */
export function LinkRow({ onLink, linkBusy, linkError, clearLinkError, linkValue, setLinkValue, className }: {
  onLink: (url: string) => Promise<void>; linkBusy: boolean; linkError: string; clearLinkError: () => void;
  linkValue: string; setLinkValue: (v: string) => void; className?: string;
}) {
  const local = isLocalUrl(linkValue);
  const invalid = linkValue.trim() !== "" && !looksLikeUrl(linkValue);
  // Only hide Dán when the browser cannot read the clipboard at all; a refusal just shows a hint.
  const canPaste = typeof navigator !== "undefined" && typeof navigator.clipboard?.readText === "function";
  const [note, setNote] = useState("");

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const v = linkValue.trim();
    if (!v || linkBusy || !looksLikeUrl(v)) return;
    void onLink(v);
  };
  const paste = async () => {
    setNote("");
    let t = "";
    try {
      t = (await navigator.clipboard.readText()).trim();
    } catch {
      setNote("Không đọc được bộ nhớ tạm, hãy nhấn giữ ô và chọn Dán");
      return;
    }
    const u = looksLikeUrl(t) ? t : firstUrl(t);
    if (!u) { setNote("Bộ nhớ tạm không có link"); return; }
    if (u.length > MAX_LINK) { setNote("Link quá dài"); return; }
    setLinkValue(u);
    if (linkError) clearLinkError();
    // One tap from Zalo to file: a link on the clipboard is fetched straight away.
    if (!linkBusy) void onLink(u);
  };
  const pasteMode = canPaste && !linkValue.trim() && !linkBusy;

  return (
    <form onSubmit={submit} className={cn("space-y-2", className)} aria-busy={linkBusy}>
      <label htmlFor="link-in" className="sr-only">Dán link</label>
      <div className={cn("flex items-center rounded border bg-paper focus-within:ring-2 focus-within:ring-ink", (linkError || invalid) ? "border-err" : "border-rule-strong")}>
        <input
          id="link-in" type="url" inputMode="url" autoComplete="off" autoCapitalize="off" spellCheck={false}
          className="input !min-h-[48px] min-w-0 flex-1 !border-0 bg-transparent focus-visible:!outline-none"
          placeholder="Dán link file" maxLength={MAX_LINK} value={linkValue} disabled={linkBusy}
          aria-invalid={!!linkError || invalid} aria-describedby={linkError ? "link-hint link-err" : "link-hint"}
          onChange={(e) => { setLinkValue(e.target.value); setNote(""); if (linkError) clearLinkError(); }}
        />
        {pasteMode ? (
          <button type="button" onClick={() => void paste()} aria-label="Dán từ bộ nhớ tạm"
            className="m-0.5 flex min-h-[44px] shrink-0 items-center gap-1.5 rounded bg-sunken px-3 text-sm font-semibold text-graphite hover:bg-rule/60">
            <ClipboardPaste className="h-4 w-4" aria-hidden strokeWidth={1.75} />Dán
          </button>
        ) : (
          <button className="m-0.5 flex min-h-[44px] shrink-0 items-center gap-1.5 rounded bg-sunken px-3 text-sm font-semibold text-graphite hover:bg-rule/60 disabled:cursor-not-allowed disabled:opacity-45" disabled={linkBusy || !linkValue.trim() || invalid}>
            {linkBusy ? <><Spinner /> Đang tải</> : "Lấy file"}
          </button>
        )}
      </div>
      <p id="link-hint" className="text-sm text-pencil-deep lg:sr-only">Drive, Dropbox, OneDrive, Zalo, Telegram hoặc link tải trực tiếp.</p>
      {linkBusy && <p className="text-sm text-pencil" role="status">Đang tải file từ link, có thể mất vài giây...</p>}
      {invalid && !linkBusy && (local
        ? <p role="alert" className="text-sm text-err">Link dạng blob:, data:, file: chỉ tồn tại trong trình duyệt hoặc app đang mở (Facebook, Messenger...), máy in không mở được. Nhấn giữ ảnh/file, chọn Lưu ảnh hoặc Tải xuống, rồi bấm Chọn file. Với Facebook/Messenger có thể dùng Chia sẻ, chọn In với Print Far Home.</p>
        : <p role="alert" className="text-sm text-err">Link phải bắt đầu bằng http:// hoặc https://</p>)}
      {note && <p role="status" className="text-sm text-pencil-deep">{note}</p>}
      {linkError && <p id="link-err" role="alert" className="text-sm text-err">{linkError}</p>}
    </form>
  );
}

/** Quiet link to the add-to-home-screen guide on phones. */
export function PhoneHint({ className }: { className?: string }): ReactNode {
  const platform = detectPlatform();
  if (platform === "other") return null;
  return (
    <a href="#/iphone" className={cn("inline-flex min-h-[44px] items-center gap-2 text-sm text-pencil-deep underline-offset-2 hover:underline", className)}>
      <Smartphone className="h-4 w-4 shrink-0" aria-hidden strokeWidth={1.75} />
      {platform === "ios" ? "In thẳng từ nút Chia sẻ trên iPhone" : "In thẳng từ nút Chia sẻ trên Android"}
    </a>
  );
}
