import { RectangleHorizontal, RectangleVertical, Wand2 } from "lucide-react";
import type { PrintOptions, Printer } from "../types";
import { PRESETS, RANGE_RE } from "../printopts";
import { cn } from "../util";

type Props = { opts: PrintOptions; set: <K extends keyof PrintOptions>(k: K, v: PrintOptions[K]) => void; patch: (p: Partial<PrintOptions>) => void; printer?: Printer };

function Seg<T extends string | number>({ value, onChange, options, label, disabled }: {
  value: T; onChange: (v: T) => void; label: string; disabled?: boolean;
  options: { v: T; label: React.ReactNode; disabled?: boolean; title?: string }[];
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex flex-wrap gap-1 rounded-xl bg-slate-100 p-1 dark:bg-slate-800">
      {options.map((o) => (
        <button
          key={String(o.v)} type="button" role="radio" aria-checked={value === o.v}
          disabled={disabled || o.disabled} title={o.title}
          onClick={() => onChange(o.v)}
          className={cn(
            "flex min-h-[34px] flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-lg px-2.5 py-1 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-40",
            value === o.v ? "bg-white shadow dark:bg-slate-900" : "text-slate-500 hover:text-slate-800 dark:hover:text-slate-200",
          )}
        >{o.label}</button>
      ))}
    </div>
  );
}

function Field({ label, children, className, hint }: { label: string; children: React.ReactNode; className?: string; hint?: string }) {
  return (
    <div className={className}>
      <div className="label">{label}</div>
      {children}
      {hint && <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{hint}</p>}
    </div>
  );
}

export default function OptionsPanel({ opts, set, patch, printer }: Props) {
  const caps = printer?.capabilities;
  const noDuplex = caps?.duplex === false;
  const noColor = caps?.color === false;
  const media = caps && caps.media.length ? caps.media : ["A4", "A5", "A6", "B5", "Letter", "Legal", "Executive"];
  const trays = caps?.trays ?? [];
  const qualities = caps && caps.quality.length ? caps.quality : (["draft", "normal", "high"] as const);
  const rangeBad = !!opts.page_ranges && !RANGE_RE.test(opts.page_ranges);

  return (
    <section aria-labelledby="h-opts" className="card space-y-4 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 id="h-opts" className="mr-2 text-lg font-semibold">Tùy chọn in</h2>
        <Wand2 className="h-4 w-4 text-slate-400" aria-hidden />
        {PRESETS.map((p) => (
          <button key={p.id} type="button" className="btn-ghost !min-h-[32px] !px-3 !py-1 text-xs" onClick={() => patch(p.patch)}>{p.label}</button>
        ))}
      </div>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Số bản">
          <div className="flex items-center gap-3">
            <input type="number" inputMode="numeric" min={1} max={99} className="input !w-24" aria-label="Số bản" value={opts.copies}
              onChange={(e) => set("copies", Math.min(99, Math.max(1, Number(e.target.value) || 1)))} />
            <label className={cn("flex items-center gap-2 text-sm", opts.copies < 2 && "opacity-50")}>
              <input type="checkbox" className="h-4 w-4 accent-indigo-600" checked={opts.collate} disabled={opts.copies < 2}
                onChange={(e) => set("collate", e.target.checked)} />
              Sắp xếp theo bộ
            </label>
          </div>
        </Field>

        <Field label="In hai mặt">
          <div title={noDuplex ? "Máy in không hỗ trợ in 2 mặt" : undefined}>
            <Seg label="In hai mặt" value={opts.duplex} onChange={(v) => set("duplex", v)} disabled={noDuplex}
              options={[{ v: "one-sided", label: "Một mặt" }, { v: "two-sided-long-edge", label: "2 mặt (dài)" }, { v: "two-sided-short-edge", label: "2 mặt (ngắn)" }]} />
          </div>
          {noDuplex && <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">Máy in không hỗ trợ in 2 mặt</p>}
        </Field>

        <Field label="Màu">
          <Seg label="Màu" value={opts.color} onChange={(v) => set("color", v)}
            options={[{ v: "auto", label: "Tự động" }, { v: "monochrome", label: "Đen trắng" },
              { v: "color", label: "Màu", disabled: noColor, title: noColor ? "Máy in không hỗ trợ in màu" : undefined }]} />
        </Field>

        <Field label="Hướng giấy">
          <Seg label="Hướng giấy" value={opts.orientation} onChange={(v) => set("orientation", v)}
            options={[{ v: "auto", label: "Tự động" },
              { v: "portrait", label: <><RectangleVertical className="h-4 w-4" aria-hidden /> Dọc</> },
              { v: "landscape", label: <><RectangleHorizontal className="h-4 w-4" aria-hidden /> Ngang</> }]} />
        </Field>

        <Field label="Khổ giấy">
          <select className="input" aria-label="Khổ giấy" value={opts.media} onChange={(e) => set("media", e.target.value)}>
            {media.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </Field>

        {trays.length > 0 && (
          <Field label="Khay giấy">
            <select className="input" aria-label="Khay giấy" value={opts.tray} onChange={(e) => set("tray", e.target.value)}>
              <option value="">Tự động</option>
              {trays.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
            </select>
          </Field>
        )}

        <Field label="Số trang trên một tờ">
          <Seg label="Số trang trên một tờ" value={opts.pages_per_sheet} onChange={(v) => set("pages_per_sheet", v)}
            options={([1, 2, 4, 6, 9, 16] as const).map((n) => ({ v: n, label: String(n) }))} />
        </Field>

        <Field label="Chất lượng">
          <Seg label="Chất lượng" value={opts.quality} onChange={(v) => set("quality", v)}
            options={[{ v: "draft", label: "Nháp", disabled: !qualities.includes("draft") },
              { v: "normal", label: "Thường", disabled: !qualities.includes("normal") },
              { v: "high", label: "Cao", disabled: !qualities.includes("high") }]} />
        </Field>

        <Field label="Tỉ lệ" className="sm:col-span-2">
          <Seg label="Tỉ lệ" value={opts.scaling} onChange={(v) => set("scaling", v)}
            options={[{ v: "fit", label: "Vừa trang" }, { v: "actual", label: "Kích thước thật" }, { v: "fill", label: "Phủ kín" }, { v: "custom", label: "Tuỳ chỉnh %" }]} />
          {opts.scaling === "custom" && (
            <div className="mt-2 flex items-center gap-2">
              <input type="number" inputMode="numeric" min={10} max={400} className="input !w-28" aria-label="Phần trăm tỉ lệ" value={opts.scale_percent}
                onChange={(e) => set("scale_percent", Math.min(400, Math.max(10, Number(e.target.value) || 100)))} />
              <span className="text-sm text-slate-500">% (10–400)</span>
            </div>
          )}
        </Field>

        <Field label="Trang cần in (để trống = tất cả)" hint={rangeBad ? undefined : "Có thể bấm vào ảnh trang ở bước xem trước để chọn"}>
          <input className={cn("input", rangeBad && "border-red-500")} placeholder="Ví dụ: 1-3,5" value={opts.page_ranges} aria-invalid={rangeBad}
            onChange={(e) => set("page_ranges", e.target.value)} />
          {rangeBad && <p role="alert" className="mt-1 text-xs text-red-600">Trang in không hợp lệ. Ví dụ: 1-3,5</p>}
        </Field>

        <Field label="Lọc trang & thứ tự">
          <Seg label="Lọc trang" value={opts.page_set} onChange={(v) => set("page_set", v)}
            options={[{ v: "all", label: "Tất cả" }, { v: "odd", label: "Lẻ" }, { v: "even", label: "Chẵn" }]} />
          <label className="mt-2 flex items-center gap-2 text-sm">
            <input type="checkbox" className="h-4 w-4 accent-indigo-600" checked={opts.reverse} onChange={(e) => set("reverse", e.target.checked)} />
            In ngược (trang cuối trước)
          </label>
        </Field>
      </div>
    </section>
  );
}
