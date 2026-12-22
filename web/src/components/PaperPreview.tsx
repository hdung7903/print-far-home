import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, ExternalLink } from "lucide-react";
import type { PrintOptions, Upload } from "../types";
import { pageImageUrl, pdfUrl, uploadVersion } from "../api";
import { PAPER_MARGIN_MM, PAPER_MM, effectivePages, nupGrid, paperOrientation } from "../printopts";
import { cn } from "../util";
import { Seg } from "./ui";

type Sheet = { front: number[]; back?: number[] };

const sheet0 = (s: Sheet | undefined) => s?.front[0] ?? s?.back?.[0];

/** Paper-accurate preview: real aspect ratio of the media, margins, orientation, n-up and a back side for duplex. */
export default function PaperPreview({ upload, opts }: { upload: Upload; opts: PrintOptions }) {
  const eff = useMemo(() => effectivePages(opts, upload.pages), [opts, upload.pages]);
  const pps = opts.pages_per_sheet;
  const duplex = opts.duplex !== "one-sided";
  const sheets = useMemo<Sheet[]>(() => {
    const sides: number[][] = [];
    for (let i = 0; i < eff.length; i += pps) sides.push(eff.slice(i, i + pps));
    const out: Sheet[] = [];
    for (let i = 0; i < sides.length; i += duplex ? 2 : 1) out.push({ front: sides[i], back: duplex ? sides[i + 1] : undefined });
    return out;
  }, [eff, pps, duplex]);

  const [idx, setIdx] = useState(0);
  const [side, setSide] = useState<"front" | "back">("front");
  useEffect(() => { setIdx((i) => Math.min(i, Math.max(0, sheets.length - 1))); }, [sheets.length]);
  useEffect(() => { setIdx(0); setSide("front"); }, [upload.id]);
  useEffect(() => { if (!duplex) setSide("front"); }, [duplex]);

  const go = (d: number) => setIdx((i) => Math.min(sheets.length - 1, Math.max(0, i + d)));

  // Horizontal swipe changes the sheet.
  const start = useRef<{ x: number; y: number } | null>(null);
  const onDown = (e: React.PointerEvent) => { start.current = { x: e.clientX, y: e.clientY }; };
  const onUp = (e: React.PointerEvent) => {
    const s = start.current; start.current = null;
    if (!s) return;
    const dx = e.clientX - s.x, dy = e.clientY - s.y;
    if (Math.abs(dx) > 40 && Math.abs(dx) > Math.abs(dy) * 1.5) go(dx < 0 ? 1 : -1);
  };

  // Real aspect of each rendered page (learned from the image) so mixed-orientation PDFs preview correctly.
  const [land, setLand] = useState<Record<number, boolean>>({});
  useEffect(() => { setLand({}); }, [upload.id]);
  const pageLand = (n: number | undefined) => (n === undefined ? upload.first_page_orientation === "landscape" : land[n] ?? upload.first_page_orientation === "landscape");
  const lead = sheet0(sheets[idx]);
  const orient = paperOrientation(opts, pageLand(lead) ? "landscape" : "portrait");
  const [pw, ph] = PAPER_MM[opts.media] ?? PAPER_MM.A4;
  const [w, h] = orient === "portrait" ? [pw, ph] : [ph, pw];
  const ratio = w / h;
  const margin = (PAPER_MARGIN_MM / w) * 100;
  const { cols, rows } = nupGrid(pps, orient);
  const sheet = sheets[idx];
  const pages = side === "back" ? sheet?.back ?? [] : sheet?.front ?? [];
  const lo = sheet?.front[0];
  const hiList = (duplex ? [...(sheet?.front ?? []), ...(sheet?.back ?? [])] : sheet?.front ?? []);
  const pageText = hiList.length ? (hiList.length > 1 ? `trang ${Math.min(...hiList)}–${Math.max(...hiList)}` : `trang ${lo}`) : "";
  const imgW = pps === 1 ? 720 : pps <= 4 ? 420 : 280;

  return (
    <div className="space-y-2" onKeyDown={(e) => { if (e.key === "ArrowLeft") go(-1); if (e.key === "ArrowRight") go(1); }}>
      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 text-sm" aria-live="polite">
          {sheets.length > 0 ? <>Tờ {idx + 1}/{sheets.length}<span className="text-muted"> · {pageText}</span></> : <span className="text-muted">Không có trang nào để in</span>}
        </p>
        <div className="flex items-center">
          <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" onClick={() => go(-1)} disabled={idx === 0} aria-label="Tờ trước"><ChevronLeft className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
          <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" onClick={() => go(1)} disabled={idx >= sheets.length - 1} aria-label="Tờ sau"><ChevronRight className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
        </div>
      </div>

      {duplex && (
        <div className="mx-auto max-w-[240px]">
          <Seg label="Mặt giấy" value={side} onChange={setSide} options={[{ v: "front", label: "Mặt trước" }, { v: "back", label: "Mặt sau" }]} />
        </div>
      )}

      <div
        className="flex min-h-[200px] touch-pan-y select-none justify-center"
        onPointerDown={onDown} onPointerUp={onUp} onPointerCancel={() => { start.current = null; }}
        role="group" aria-roledescription="carousel" aria-label={`Tờ ${idx + 1} trên ${sheets.length}`}
      >
        {sheet && (
          <div
            key={`${idx}-${side}`}
            className={cn("relative border border-line-strong [--ph:40dvh] md:[--ph:52dvh]", side === "back" ? "bg-sunken" : "bg-white")}
            style={{ width: `min(100%, calc(var(--ph) * ${ratio}))`, aspectRatio: String(ratio), padding: `${margin}%` }}
          >
            <div className="grid h-full w-full" style={{ gridTemplateColumns: `repeat(${cols}, 1fr)`, gridTemplateRows: `repeat(${rows}, 1fr)`, gap: pps > 1 ? "2%" : 0 }}>
              {Array.from({ length: cols * rows }, (_, i) => {
                const n = pages[i];
                const rotate = n !== undefined && pageLand(n) !== (orient === "landscape");
                return (
                  <div key={i} className="relative min-h-0 min-w-0 overflow-hidden" style={{ containerType: "size" }}>
                    {n && (
                      <img
                        src={pageImageUrl(upload.id, n, imgW, uploadVersion(upload))} alt={`Trang ${n}`} decoding="async" draggable={false}
                        onLoad={(e) => { const im = e.currentTarget; const l = im.naturalWidth > im.naturalHeight; setLand((m) => (m[n] === l ? m : { ...m, [n]: l })); }}
                        className={cn("absolute left-1/2 top-1/2 object-contain", pps > 1 && "outline outline-1 outline-line")}
                        style={rotate
                          ? { width: "100cqh", height: "100cqw", transform: "translate(-50%,-50%) rotate(90deg)" }
                          : { width: "100%", height: "100%", transform: "translate(-50%,-50%)" }}
                      />
                    )}
                  </div>
                );
              })}
            </div>
            {side === "back" && pages.length === 0 && (
              <div className="absolute inset-0 flex items-center justify-center text-sm text-muted">Mặt sau để trống</div>
            )}
            {duplex && (
              <span className="absolute right-1.5 top-1.5 rounded bg-ink px-1.5 py-0.5 text-xs font-medium text-on-ink">{side === "back" ? "Sau" : "Trước"}</span>
            )}
          </div>
        )}
      </div>

      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 text-xs text-muted">
          {opts.media} · {orient === "portrait" ? "Dọc" : "Ngang"}{pps > 1 && ` · ${pps} trang/mặt`} · Vuốt để đổi tờ
        </p>
        <a className="inline-flex min-h-[36px] items-center gap-1 text-xs text-muted underline-offset-2 hover:underline" href={pdfUrl(upload.id)} target="_blank" rel="noreferrer">
          Mở PDF <ExternalLink className="h-3.5 w-3.5" aria-hidden strokeWidth={1.75} />
        </a>
      </div>
    </div>
  );
}
