import { useMemo, useState } from "react";
import { ChevronDown, Minus, Plus, RectangleHorizontal, RectangleVertical } from "lucide-react";
import type { OfficeScaling, Policy, PrintOptions, Printer, Upload } from "../types";
import { pageImageUrl, uploadVersion } from "../api";
import { PRESETS, RANGE_RE, effectivePages, formatRanges, parseRanges } from "../printopts";
import { cn } from "../util";
import { Field, Seg, Sheet } from "./ui";

type Props = {
  open: boolean; onClose: () => void;
  opts: PrintOptions;
  set: <K extends keyof PrintOptions>(k: K, v: PrintOptions[K]) => void;
  patch: (p: Partial<PrintOptions>) => void;
  printer?: Printer;
  current?: Upload;
  summary: string;
  policy?: Partial<Policy>;
  onOffice?: (sheets: string[], scaling: OfficeScaling) => Promise<void>;
};

/** The print options as a form. Used inside the sheet on phones and inline in the side panel on desktop. */
export function OptionsForm({ opts, set, patch, printer, current, policy, onOffice, inline }: Omit<Props, "open" | "onClose" | "summary"> & { inline?: boolean }) {
  const [adv, setAdv] = useState(false);
  const caps = printer?.capabilities;
  const noDuplex = caps?.duplex === false;
  const noColor = caps?.color === false;
  const media = caps && caps.media.length ? caps.media : ["A4", "A5", "A6", "B5", "Letter", "Legal", "Executive"];
  const trays = caps?.trays ?? [];
  const qualities = caps && caps.quality.length ? caps.quality : (["draft", "normal", "high"] as const);
  const forceMono = !!policy?.force_monochrome;
  const maxCopies = Math.min(99, policy?.max_copies ?? 99);
  const office = current?.office;
  const slides = office?.kind === "presentation";
  const rangeBad = !!opts.page_ranges && !RANGE_RE.test(opts.page_ranges);

  const rangeField = (
      <Field label="Trang cần in (để trống = tất cả)" hint={rangeBad || inline ? undefined : "Hoặc bấm vào trang bên dưới để bỏ chọn"}>
        <input aria-label="Trang cần in" className={cn("input", rangeBad && "!border-err")} placeholder="Ví dụ: 1-3,5" value={opts.page_ranges} aria-invalid={rangeBad}
          onChange={(e) => set("page_ranges", e.target.value)} />
        {rangeBad && <p role="alert" className="mt-1 text-xs text-err">Trang in không hợp lệ. Ví dụ: 1-3,5</p>}
      </Field>
  );

  return (
    <div className={inline ? "space-y-4" : "space-y-5"}>
      {inline ? (
        <Field label="Kiểu in">
          <select className="input" aria-label="Kiểu in" value="" onChange={(e) => { const p = PRESETS.find((x) => x.id === e.target.value); if (p) patch(p.patch); }}>
            <option value="">Chọn kiểu in nhanh</option>
            {PRESETS.map((p) => <option key={p.id} value={p.id}>{p.label}</option>)}
          </select>
        </Field>
      ) : (
        <div className="flex flex-wrap gap-2" aria-label="Mẫu nhanh">
          {PRESETS.map((p) => (
            <button key={p.id} type="button" className="btn-ghost btn-sm" onClick={() => patch(p.patch)}>{p.label}</button>
        ))}
      </div>
      )}

      {office?.kind === "spreadsheet" && office.sheets.length > 0 && current && onOffice && (
        <SheetPanel key={current.id} info={office} onApply={onOffice} />
      )}
      {office?.kind === "spreadsheet" && office.note && <p className="text-xs text-pencil">{office.note}</p>}

      <Field label="Số bản" hint={maxCopies < 99 ? `Chủ máy giới hạn tối đa ${maxCopies} bản mỗi lệnh` : undefined}>
        <div className="flex items-center gap-3">
          <div className="flex items-center rounded border border-rule-strong">
            <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" aria-label="Giảm số bản" disabled={opts.copies <= 1} onClick={() => set("copies", Math.max(1, opts.copies - 1))}><Minus className="h-4 w-4" aria-hidden strokeWidth={1.75} /></button>
            <input type="number" inputMode="numeric" min={1} max={maxCopies} aria-label="Số bản" value={opts.copies}
              className="h-[44px] w-14 bg-transparent text-center text-base outline-none [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none"
              onChange={(e) => set("copies", Math.min(maxCopies, Math.max(1, Number(e.target.value) || 1)))} />
            <button className="btn-quiet !min-h-[44px] !min-w-[44px] !px-0" aria-label="Tăng số bản" disabled={opts.copies >= maxCopies} onClick={() => set("copies", Math.min(maxCopies, opts.copies + 1))}><Plus className="h-4 w-4" aria-hidden strokeWidth={1.75} /></button>
          </div>
          <label className={cn("flex min-h-[44px] items-center gap-2 text-sm", opts.copies < 2 && "opacity-50")}>
            <input type="checkbox" className="h-5 w-5 accent-ink" checked={opts.collate} disabled={opts.copies < 2} onChange={(e) => set("collate", e.target.checked)} />
            Sắp xếp theo bộ
          </label>
        </div>
      </Field>

      <Field label="In hai mặt" hint={noDuplex ? "Máy in này không hỗ trợ in 2 mặt" : undefined}>
        <Seg label="In hai mặt" value={opts.duplex} onChange={(v) => set("duplex", v)} disabled={noDuplex}
          options={[{ v: "one-sided", label: "Một mặt" }, { v: "two-sided-long-edge", label: "2 mặt dài" }, { v: "two-sided-short-edge", label: "2 mặt ngắn" }]} />
      </Field>

      <Field label="Màu" hint={forceMono ? "Chủ máy chỉ cho in đen trắng" : noColor ? "Máy in này chỉ in đen trắng" : undefined}>
        <Seg label="Màu" value={opts.color} onChange={(v) => set("color", v)} disabled={forceMono}
          options={[{ v: "auto", label: "Tự động" }, { v: "monochrome", label: "Đen trắng" },
            { v: "color", label: "Màu", disabled: noColor, title: noColor ? "Máy in không hỗ trợ in màu" : undefined }]} />
      </Field>

      <div className="grid grid-cols-2 gap-3">
        <Field label="Khổ giấy">
          <select className="input" aria-label="Khổ giấy" value={opts.media} onChange={(e) => set("media", e.target.value)}>
            {media.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </Field>
        {!slides && <Field label="Số trang trên mặt">
          <select className="input" aria-label="Số trang trên một mặt" value={opts.pages_per_sheet} onChange={(e) => set("pages_per_sheet", Number(e.target.value) as PrintOptions["pages_per_sheet"])}>
            {[1, 2, 4, 6, 9, 16].map((n) => <option key={n} value={n}>{n}</option>)}
          </select>
        </Field>}
      </div>

      {slides && (
        <Field label="Slide mỗi trang" hint="Nhiều slide trên một mặt giấy giúp tiết kiệm giấy; 4 hoặc 6 slide vẫn đọc được chữ lớn.">
          <Seg label="Slide mỗi trang" value={opts.pages_per_sheet} onChange={(v) => set("pages_per_sheet", v as PrintOptions["pages_per_sheet"])}
            options={[1, 2, 4, 6].map((n) => ({ v: n, label: String(n) }))} />
        </Field>
      )}

      <Field label="Hướng giấy">
        <Seg label="Hướng giấy" value={opts.orientation} onChange={(v) => set("orientation", v)}
          options={[{ v: "auto", label: "Tự động" },
            { v: "portrait", label: <><RectangleVertical className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Dọc</> },
            { v: "landscape", label: <><RectangleHorizontal className="h-4 w-4" aria-hidden strokeWidth={1.75} /> Ngang</> }]} />
      </Field>

      {inline && rangeField}

      <div className="border-t border-rule pt-1">
        <button type="button" className="flex min-h-[44px] w-full items-center justify-between text-sm font-medium" aria-expanded={adv} aria-controls="opt-adv" onClick={() => setAdv((a) => !a)}>
          Nâng cao
          <ChevronDown className={cn("h-5 w-5 text-pencil transition-transform", adv && "rotate-180")} aria-hidden strokeWidth={1.75} />
        </button>
        {adv && (
          <div id="opt-adv" className="space-y-5 pt-3">
            {!inline && rangeField}
            {current && <PagePicker upload={current} opts={opts} onRanges={(t) => set("page_ranges", t)} />}
            <Field label="Lọc trang">
              <Seg label="Lọc trang" value={opts.page_set} onChange={(v) => set("page_set", v)}
                options={[{ v: "all", label: "Tất cả" }, { v: "odd", label: "Trang lẻ" }, { v: "even", label: "Trang chẵn" }]} />
              <label className="mt-1 flex min-h-[44px] items-center gap-2 text-sm">
                <input type="checkbox" className="h-5 w-5 accent-ink" checked={opts.reverse} onChange={(e) => set("reverse", e.target.checked)} />
                In ngược (trang cuối trước)
              </label>
            </Field>
            <Field label="Tỉ lệ">
              <Seg label="Tỉ lệ" value={opts.scaling} onChange={(v) => set("scaling", v)}
                options={[{ v: "fit", label: "Vừa" }, { v: "actual", label: "Thật" }, { v: "fill", label: "Phủ kín" }, { v: "custom", label: "% tùy ý" }]} />
              {opts.scaling === "custom" && (
                <div className="mt-2 flex items-center gap-2">
                  <input type="number" inputMode="numeric" min={10} max={400} className="input !w-28" aria-label="Phần trăm tỉ lệ" value={opts.scale_percent}
                    onChange={(e) => set("scale_percent", Math.min(400, Math.max(10, Number(e.target.value) || 100)))} />
                  <span className="text-sm text-pencil">% (10-400)</span>
                </div>
              )}
            </Field>
            <Field label="Chất lượng">
              <Seg label="Chất lượng" value={opts.quality} onChange={(v) => set("quality", v)}
                options={[{ v: "draft", label: "Nháp", disabled: !qualities.includes("draft") },
                  { v: "normal", label: "Thường", disabled: !qualities.includes("normal") },
                  { v: "high", label: "Cao", disabled: !qualities.includes("high") }]} />
            </Field>
            {trays.length > 0 && (
              <Field label="Khay giấy">
                <select className="input" aria-label="Khay giấy" value={opts.tray} onChange={(e) => set("tray", e.target.value)}>
                  <option value="">Tự động</option>
                  {trays.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                </select>
              </Field>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

export default function OptionsSheet({ open, onClose, summary, ...form }: Props) {
  return (
    <Sheet
      open={open} onClose={onClose} title="Tùy chọn in"
      footer={
        <div className="flex items-center gap-3">
          <p className="min-w-0 flex-1 text-sm text-pencil" aria-live="polite">{summary}</p>
          <button className="btn-primary" onClick={onClose}>Xong</button>
        </div>
      }
    >
      <OptionsForm {...form} />
    </Sheet>
  );
}

function PagePicker({ upload, opts, onRanges }: { upload: Upload; opts: PrintOptions; onRanges: (t: string) => void }) {
  const total = upload.pages;
  const sel = useMemo(() => parseRanges(opts.page_ranges, total), [opts.page_ranges, total]);
  const printed = useMemo(() => new Set(effectivePages(opts, total)), [opts, total]);
  const toggle = (n: number) => {
    const s = new Set(sel ?? []);
    if (s.has(n)) s.delete(n); else s.add(n);
    onRanges(formatRanges(s, total));
  };
  return (
    <ul className="grid grid-cols-4 gap-2 sm:grid-cols-5" aria-label="Chọn trang">
      {Array.from({ length: Math.min(total, 60) }, (_, i) => i + 1).map((n) => (
        <li key={n}>
          <button type="button" aria-pressed={printed.has(n)} onClick={() => toggle(n)}
            className={cn("block w-full rounded border p-1", printed.has(n) ? "border-ink" : "border-rule opacity-45")}>
            <img src={pageImageUrl(upload.id, n, 160, uploadVersion(upload))} alt={`Trang ${n}`} loading="lazy" className="aspect-[3/4] w-full bg-white object-contain" />
            <span className="mt-0.5 block text-center text-xs">{n}</span>
          </button>
        </li>
      ))}
      {total > 60 && <li className="col-span-full text-xs text-pencil">Chỉ hiện 60 trang đầu, dùng ô "Trang cần in" cho phần còn lại.</li>}
    </ul>
  );
}

const SCALINGS: { v: OfficeScaling; label: string }[] = [
  { v: "original", label: "Giữ nguyên file gốc" },
  { v: "fit_width", label: "Vừa chiều ngang" },
  { v: "one_page", label: "1 trang/sheet" },
  { v: "actual", label: "Giữ nguyên 100%" },
];

type SheetInfo = Extract<NonNullable<Upload["office"]>, { kind: "spreadsheet" }>;

function SheetPanel({ info: o, onApply }: { info: SheetInfo; onApply: (sheets: string[], scaling: OfficeScaling) => Promise<void> }) {
  const [sel, setSel] = useState<string[]>(o.selected);
  const [scaling, setScaling] = useState<OfficeScaling>((o.scaling || "fit_width") as OfficeScaling);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const dirty = scaling !== o.scaling || sel.length !== o.selected.length || sel.some((n) => !o.selected.includes(n));
  const toggle = (n: string) => setSel((s) => (s.includes(n) ? s.filter((x) => x !== n) : [...s, n]));
  const apply = async () => {
    setBusy(true); setErr("");
    try { await onApply(o.sheets.map((s) => s.name).filter((n) => sel.includes(n)), scaling); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(false); }
  };
  return (
    <div className="space-y-4 rounded border border-rule bg-sunken p-3">
      {o.has_drawings && <p className="text-xs text-pencil">File có biểu đồ/hình ảnh: chọn sheet hoặc co giãn có thể làm mất biểu đồ. Chọn “Giữ nguyên file gốc” để in đầy đủ.</p>}
      <fieldset disabled={scaling === "original"} className={scaling === "original" ? "opacity-60" : ""}>
        <legend className="label">Sheet cần in</legend>
        <ul className="mt-1">
          {o.sheets.map((s) => (
            <li key={s.name}>
              <label className="flex min-h-[44px] items-center gap-3 text-sm">
                <input type="checkbox" className="h-5 w-5 shrink-0 accent-ink" checked={sel.includes(s.name)} onChange={() => toggle(s.name)} />
                <span className="min-w-0 flex-1 truncate">{s.name}</span>
                <span className="shrink-0 text-xs text-pencil">
                  {s.empty ? "trống" : `${s.rows} dòng × ${s.cols} cột`}{s.hidden ? " · đang ẩn" : ""}
                </span>
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
      {scaling === "original" && <p className="text-xs text-pencil">Tất cả sheet sẽ được in với thiết lập trang của file.</p>}
      <Field label="Co giãn">
        <Seg label="Co giãn" value={scaling} onChange={setScaling} options={SCALINGS} />
      </Field>
      <div className="flex items-center gap-3">
        <button type="button" className="btn-primary btn-sm" disabled={!dirty || busy || sel.length === 0} onClick={() => void apply()}>
          {busy ? "Đang cập nhật..." : "Cập nhật bản xem trước"}
        </button>
        {sel.length === 0 && <p role="alert" className="text-xs text-err">Chọn ít nhất một sheet.</p>}
        {err && <p role="alert" className="text-xs text-err">{err}</p>}
      </div>
    </div>
  );
}
