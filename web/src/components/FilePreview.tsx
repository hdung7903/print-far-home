import { useMemo } from "react";
import { ExternalLink, Layers } from "lucide-react";
import type { PrintOptions, Upload } from "../types";
import { pageImageUrl, pdfUrl } from "../api";
import { effectivePages, formatRanges, parseRanges, sheetsPerCopy } from "../printopts";
import { cn } from "../util";

export default function FilePreview({ upload, opts, onRanges }: { upload: Upload; opts: PrintOptions; onRanges: (text: string) => void }) {
  const total = upload.pages;
  const sel = useMemo(() => parseRanges(opts.page_ranges, total), [opts.page_ranges, total]);
  const eff = useMemo(() => effectivePages(opts, total), [opts, total]);
  const effSet = useMemo(() => new Set(eff), [eff]);
  const rotate = opts.orientation !== "auto" && opts.orientation !== upload.first_page_orientation;
  const pps = opts.pages_per_sheet;
  const duplex = opts.duplex !== "one-sided";
  const sheetCount = sheetsPerCopy(eff.length, opts);

  const toggle = (n: number) => {
    const s = new Set(sel ?? []);
    if (s.has(n)) s.delete(n); else s.add(n);
    onRanges(formatRanges(s, total));
  };

  // Group printed pages into physical sheets: n-up per side, then front/back pairs.
  const sheets = useMemo(() => {
    const sides: number[][] = [];
    for (let i = 0; i < eff.length; i += pps) sides.push(eff.slice(i, i + pps));
    const out: { front: number[]; back?: number[] }[] = [];
    for (let i = 0; i < sides.length; i += duplex ? 2 : 1) out.push({ front: sides[i], back: duplex ? sides[i + 1] : undefined });
    return out;
  }, [eff, pps, duplex]);

  return (
    <section aria-labelledby="h-prev" className="card space-y-4 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="h-prev" className="mr-auto min-w-0 truncate text-lg font-semibold">Xem trước: {upload.filename}</h2>
        <a className="btn-ghost !min-h-[34px] !px-3" href={pdfUrl(upload.id)} target="_blank" rel="noreferrer">
          <ExternalLink className="h-4 w-4" aria-hidden /> Mở PDF
        </a>
      </div>
      <p className="text-xs text-slate-500 dark:text-slate-400">
        {total} trang · bấm vào trang để bỏ chọn / chọn lại{rotate && " · Ảnh được xoay để minh họa hướng giấy"}
      </p>

      <ul className="grid grid-cols-3 gap-2 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6" aria-label="Các trang">
        {Array.from({ length: total }, (_, i) => i + 1).map((n) => {
          const chosen = sel?.has(n) ?? false;
          const printed = effSet.has(n);
          return (
            <li key={n}>
              <button
                type="button" aria-pressed={chosen} onClick={() => toggle(n)}
                className={cn("relative block w-full rounded-lg border-2 p-1 transition",
                  printed ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/40" : "border-slate-200 opacity-50 dark:border-slate-700")}
              >
                <div className="flex aspect-square items-center justify-center overflow-hidden rounded bg-slate-100 dark:bg-slate-800">
                  <img
                    src={pageImageUrl(upload.id, n, 240)} alt={`Trang ${n}`} loading="lazy" decoding="async"
                    className="h-full w-full object-contain transition-transform"
                    style={rotate ? { transform: "rotate(90deg) scale(0.75)" } : undefined}
                  />
                </div>
                <span className="mt-1 block text-center text-xs tabular-nums">{n}{chosen && !printed && " (bỏ qua)"}</span>
              </button>
            </li>
          );
        })}
      </ul>

      <div className="rounded-xl bg-slate-50 p-3 dark:bg-slate-950">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Layers className="h-4 w-4 text-indigo-600" aria-hidden />
          <strong>{eff.length}</strong> trang → <strong>{sheetCount}</strong> tờ{opts.copies > 1 && <> × {opts.copies} bản = <strong>{sheetCount * opts.copies}</strong> tờ giấy</>}
          {duplex && <span className="text-xs text-slate-500">(2 mặt)</span>}
        </div>
        {sheets.length > 0 && (
          <ol className="mt-2 flex flex-wrap gap-2" aria-label="Các tờ giấy">
            {sheets.slice(0, 24).map((s, i) => (
              <li key={i} className="flex gap-1 rounded-lg border border-slate-300 bg-white p-1 text-[11px] dark:border-slate-700 dark:bg-slate-900" title={`Tờ ${i + 1}`}>
                <SideBox pages={s.front} pps={pps} label="Trước" showLabel={duplex} />
                {duplex && <SideBox pages={s.back ?? []} pps={pps} label="Sau" showLabel />}
              </li>
            ))}
            {sheets.length > 24 && <li className="self-center text-xs text-slate-500">… +{sheets.length - 24} tờ</li>}
          </ol>
        )}
      </div>
    </section>
  );
}

function SideBox({ pages, pps, label, showLabel }: { pages: number[]; pps: number; label: string; showLabel: boolean }) {
  const cols = Math.ceil(Math.sqrt(pps));
  return (
    <div className="text-center">
      {showLabel && <div className="text-[10px] text-slate-500">{label}</div>}
      <div className="grid h-14 w-11 gap-px rounded-sm bg-slate-200 p-px dark:bg-slate-700" style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }}>
        {pages.map((p) => (
          <span key={p} className="flex items-center justify-center bg-white text-[9px] leading-none dark:bg-slate-900">{p}</span>
        ))}
      </div>
    </div>
  );
}
