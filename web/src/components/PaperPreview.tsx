import { useEffect, useMemo, useRef, useState } from "react";
import { useDesktop } from "../hooks";
import { ChevronLeft, ChevronRight, ExternalLink } from "lucide-react";
import type { PrintOptions, Upload } from "../types";
import { pageImageUrl, pdfUrl, uploadVersion } from "../api";
import { PAPER_MARGIN_MM, PAPER_MM, effectivePages, nupGrid, paperOrientation } from "../printopts";
import { cn } from "../util";
import { Seg } from "./ui";

type Sheet = { front: number[]; back?: number[] };

const sheet0 = (s: Sheet | undefined) => s?.front[0] ?? s?.back?.[0];

/** Paper-accurate preview: real aspect ratio of the media, margins, orientation, n-up and a back side for duplex. */
export default function PaperPreview({ upload, opts, leaving }: { upload: Upload; opts: PrintOptions; leaving?: boolean }) {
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

  const desktop = useDesktop();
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
  const pageText = hiList.length ? (hiList.length > 1 ? `trang ${Math.min(...hiList)} đến ${Math.max(...hiList)}` : `trang ${lo}`) : "";
  const imgW = pps === 1 ? 720 : pps <= 4 ? 420 : 280;

  const caption = `${opts.media}, giấy ${orient === "portrait" ? "dọc" : "ngang"}${pps > 1 ? `, ${pps} trang trên 1 mặt` : ""}`;

  return (
    <div className="flex w-full min-w-0 justify-center gap-4 [--ph:max(240px,calc(100dvh-405px))] lg:[--ph:calc(100dvh-var(--bar-h)-185px)]" onKeyDown={(e) => { if (e.key === "ArrowLeft") go(-1); if (e.key === "ArrowRight") go(1); }}>
      {desktop && sheets.length > 1 && (
        <ul aria-label="Các tờ" className="flex shrink-0 max-h-[calc(100dvh-var(--bar-h)-185px)] w-[76px] flex-col gap-3 overflow-y-auto pb-2 pr-1 [scrollbar-width:thin]">
          {sheets.map((sh, i) => {
            const n = sheet0(sh);
            return (
              <li key={i}>
                <button type="button" onClick={() => { setIdx(i); setSide("front"); }} aria-label={`Chuyển tới tờ ${i + 1}`} aria-current={i === idx ? "true" : undefined}
                  className={cn("block w-full rounded-paper bg-paper p-1 shadow-sheet", i === idx && "ring-2 ring-ink")}>
                  {n && <img src={pageImageUrl(upload.id, n, 120, uploadVersion(upload))} alt="" loading="lazy" className="aspect-[1/1.414] w-full bg-white object-contain" />}
                  <span className="mt-0.5 block text-center text-sm text-pencil-deep">{i + 1}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <div className="flex w-full min-w-0 flex-col items-center gap-3 lg:w-auto" style={desktop ? { flex: `0 1 max(320px, calc(var(--ph) * ${ratio}))` } : undefined}>
      <div
        className="sheet-container flex w-full min-h-[200px] touch-pan-y select-none justify-center"
        onPointerDown={onDown} onPointerUp={onUp} onPointerCancel={() => { start.current = null; }}
        role="group" aria-roledescription="carousel" aria-label={`Tờ ${idx + 1} trên ${sheets.length}`}
      >
        {sheet && (
          <div
            key={`${idx}-${side}`}
            className={cn("sheet-paper relative shrink-0", side === "back" && "!bg-sunken", leaving && "sheet-leaving")}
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
                        className={cn("absolute left-1/2 top-1/2 object-contain", pps > 1 && "outline outline-1 outline-rule")}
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
              <div className="absolute inset-0 flex items-center justify-center text-sm text-pencil">Mặt sau để trống</div>
            )}
          </div>
        )}
        {!sheet && <div className="flex items-center text-sm text-pencil-deep">Không có trang nào để in</div>}
      </div>

      <div className="flex w-full max-w-[520px] items-center justify-between gap-2">
        <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" onClick={() => go(-1)} disabled={idx === 0} aria-label="Tờ trước"><ChevronLeft className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
        <div className="min-w-0 flex-1 text-center">
          {sheets.length > 0 && (
            <p className="text-sm font-medium" aria-live="polite">Tờ {idx + 1}/{sheets.length}<span className="font-normal text-pencil-deep">, {pageText}</span></p>
          )}
          {duplex && sheets.length > 0 && (
            <div className="mx-auto mt-1 max-w-[220px]">
              <Seg label="Mặt giấy" value={side} onChange={setSide} options={[{ v: "front", label: "Mặt trước" }, { v: "back", label: "Mặt sau" }]} />
            </div>
          )}
        </div>
        <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" onClick={() => go(1)} disabled={idx >= sheets.length - 1} aria-label="Tờ sau"><ChevronRight className="h-5 w-5" aria-hidden strokeWidth={1.75} /></button>
      </div>

      <p className="flex flex-wrap items-center justify-center gap-x-3 text-sm text-pencil-deep">
        <span>{caption}{sheets.length > 1 ? ". Vuốt để đổi tờ." : "."}</span>
        <a className="inline-flex min-h-[36px] items-center gap-1 underline-offset-2 hover:underline" href={pdfUrl(upload.id)} target="_blank" rel="noreferrer">
          Mở PDF <ExternalLink className="h-3.5 w-3.5" aria-hidden strokeWidth={1.75} />
        </a>
      </p>
      </div>
    </div>
  );
}
