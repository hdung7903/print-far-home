import type { Capabilities, Policy, PrintOptions } from "./types";

export const DEFAULT_OPTS: PrintOptions = {
  copies: 1, collate: true, duplex: "one-sided", color: "auto", media: "A4", orientation: "auto",
  page_ranges: "", page_set: "all", reverse: false, pages_per_sheet: 1,
  scaling: "fit", scale_percent: 100, quality: "normal", tray: "",
};

export const PRESETS: { id: string; label: string; patch: Partial<PrintOptions> }[] = [
  { id: "default", label: "Mặc định", patch: { ...DEFAULT_OPTS, copies: 1 } },
  { id: "eco", label: "Tiết kiệm giấy", patch: { duplex: "two-sided-long-edge", pages_per_sheet: 2, color: "monochrome" } },
  { id: "photo", label: "Ảnh chất lượng cao", patch: { scaling: "fit", quality: "high", color: "color", pages_per_sheet: 1 } },
  { id: "draft", label: "Bản nháp", patch: { quality: "draft", color: "monochrome" } },
];

export const RANGE_RE = /^\s*\d+(\s*-\s*\d+)?(\s*,\s*\d+(\s*-\s*\d+)?)*\s*$/;

/** Parse "1-3,5" into a set of pages clamped to [1, total]. Invalid text -> null. */
export function parseRanges(text: string, total: number): Set<number> | null {
  if (!text.trim()) return new Set(Array.from({ length: total }, (_, i) => i + 1));
  if (!RANGE_RE.test(text)) return null;
  const s = new Set<number>();
  for (const part of text.split(",")) {
    const [a, b] = part.split("-").map((x) => parseInt(x.trim(), 10));
    const lo = Math.min(a, b ?? a), hi = Math.max(a, b ?? a);
    for (let i = Math.max(1, lo); i <= Math.min(total, hi); i++) s.add(i);
  }
  return s;
}

/** Compact set to "1-3,5". Full selection -> "". */
export function formatRanges(set: Set<number>, total: number): string {
  const v = [...set].filter((n) => n >= 1 && n <= total).sort((a, b) => a - b);
  if (v.length === total) return "";
  const out: string[] = [];
  for (let i = 0; i < v.length; ) {
    let j = i;
    while (j + 1 < v.length && v[j + 1] === v[j] + 1) j++;
    out.push(j > i ? `${v[i]}-${v[j]}` : `${v[i]}`);
    i = j + 1;
  }
  return out.join(",");
}

/** Final list of pages printed (after range, odd/even, reverse), in print order. */
export function effectivePages(o: PrintOptions, total: number): number[] {
  const set = parseRanges(o.page_ranges, total) ?? new Set<number>();
  let v = [...set].sort((a, b) => a - b);
  if (o.page_set === "odd") v = v.filter((n) => n % 2 === 1);
  if (o.page_set === "even") v = v.filter((n) => n % 2 === 0);
  if (o.reverse) v.reverse();
  return v;
}

/** Physical sheets of paper per copy. */
export function sheetsPerCopy(pages: number, o: PrintOptions): number {
  return Math.ceil(pages / o.pages_per_sheet / (o.duplex === "one-sided" ? 1 : 2));
}

/** Remove option values the printer can't do. */
export function clampToCaps(o: PrintOptions, c: Capabilities | undefined): PrintOptions {
  if (!c) return o;
  const n = { ...o };
  if (c.duplex === false) n.duplex = "one-sided";
  if (c.color === false && n.color === "color") n.color = "auto";
  if (c.media.length && !c.media.includes(n.media)) n.media = c.media.includes("A4") ? "A4" : c.media[0];
  if (c.trays.length === 0) n.tray = "";
  else if (n.tray && !c.trays.some((t) => t.id === n.tray)) n.tray = "";
  if (c.quality.length && !c.quality.includes(n.quality)) n.quality = c.quality.includes("normal") ? "normal" : c.quality[0];
  return n;
}

export function optionChips(o: Partial<PrintOptions> & Record<string, unknown>): string[] {
  const c: string[] = [];
  if (o.duplex && o.duplex !== "one-sided") c.push(o.duplex === "two-sided-short-edge" ? "2 mặt (cạnh ngắn)" : "2 mặt");
  if (o.orientation === "landscape") c.push("Ngang");
  if (o.orientation === "portrait") c.push("Dọc");
  if (o.pages_per_sheet && o.pages_per_sheet > 1) c.push(`${o.pages_per_sheet}/tờ`);
  if (o.media) c.push(String(o.media));
  if (o.color === "monochrome") c.push("Đen trắng");
  if (o.color === "color") c.push("Màu");
  if (o.page_ranges) c.push(`Trang ${o.page_ranges}`);
  if (o.page_set === "odd") c.push("Trang lẻ");
  if (o.page_set === "even") c.push("Trang chẵn");
  if (o.reverse) c.push("Ngược");
  if (o.collate === false && (o.copies ?? 1) > 1) c.push("Không sắp xếp");
  if (o.scaling === "actual") c.push("Kích thước thật");
  if (o.scaling === "fill") c.push("Phủ kín");
  if (o.scaling === "custom") c.push(`${o.scale_percent ?? 100}%`);
  if (o.quality === "draft") c.push("Nháp");
  if (o.quality === "high") c.push("Chất lượng cao");
  if (o.tray) c.push(`Khay ${o.tray}`);
  return c;
}

/** Paper sizes in millimetres (portrait). */
export const PAPER_MM: Record<string, [number, number]> = {
  A4: [210, 297], A5: [148, 210], A6: [105, 148], B5: [176, 250],
  Letter: [215.9, 279.4], Legal: [215.9, 355.6], Executive: [184.1, 266.7],
};
export const MEDIA_LABEL: Record<string, string> = {
  A4: "A4", A5: "A5", A6: "A6", B5: "B5", Letter: "Letter", Legal: "Legal", Executive: "Executive",
};
export const PAPER_MARGIN_MM = 8;

/** Orientation the paper will be fed in, given the document's first page. */
export function paperOrientation(o: PrintOptions, doc: "portrait" | "landscape"): "portrait" | "landscape" {
  return o.orientation === "auto" ? doc : o.orientation;
}

/** Grid (cols, rows) for n-up on a given paper orientation. */
export function nupGrid(pps: number, orient: "portrait" | "landscape"): { cols: number; rows: number } {
  const g: Record<number, [number, number]> = { 1: [1, 1], 2: [1, 2], 4: [2, 2], 6: [2, 3], 9: [3, 3], 16: [4, 4] };
  const [c, r] = g[pps] ?? [1, 1];
  return orient === "portrait" ? { cols: c, rows: r } : { cols: r, rows: c };
}

/** Defaults derived from what the printer can do: A4, mono if no colour, long-edge duplex if available. */
export function smartDefaults(c: Capabilities | undefined): PrintOptions {
  const o = { ...DEFAULT_OPTS };
  if (c?.duplex) o.duplex = "two-sided-long-edge";
  if (c?.color === false) o.color = "monochrome";
  return clampToCaps(o, c);
}

export function colorLabel(o: PrintOptions, c: Capabilities | undefined): string {
  if (o.color === "color") return "Màu";
  if (o.color === "monochrome" || c?.color === false) return "Đen trắng";
  return "Màu tự động";
}

/** "3 tờ · 6 trang · 2 mặt · Đen trắng" for one or several documents (page counts already filtered). */
export function summaryLine(pagesPerDoc: number[], o: PrintOptions, c: Capabilities | undefined): string {
  const pages = pagesPerDoc.reduce((a, b) => a + b, 0);
  const sheets = pagesPerDoc.reduce((a, p) => a + sheetsPerCopy(p, o), 0) * o.copies;
  const parts = [`${sheets} tờ`, `${pages} trang`];
  if (o.copies > 1) parts.push(`${o.copies} bản`);
  if (o.pages_per_sheet > 1) parts.push(`${o.pages_per_sheet} trang/mặt`);
  parts.push(o.duplex === "one-sided" ? "1 mặt" : "2 mặt");
  parts.push(colorLabel(o, c));
  return parts.join(" · ");
}

/** Apply the owner's print policy (the parts the server enforces for non-admin users) to the options. */
export function applyPolicy(o: PrintOptions, p: Partial<Policy> | undefined): PrintOptions {
  if (!p) return o;
  const n = { ...o };
  if (p.force_monochrome) n.color = "monochrome";
  if (p.max_copies && n.copies > p.max_copies) n.copies = p.max_copies;
  return n;
}

/** Printed sides the server will count against the daily quota: ceil(pages / n-up) x copies. */
export function pageEstimate(pagesPerDoc: number[], o: PrintOptions): number {
  return pagesPerDoc.reduce((a, p) => a + Math.ceil(p / o.pages_per_sheet), 0) * o.copies;
}

/** Whether "now" (Asia/Ho_Chi_Minh) falls inside the allowed printing window. */
export function inAllowedHours(h: Policy["allowed_hours"] | undefined, now = new Date()): boolean {
  if (!h) return true;
  const parts = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: h.tz || "Asia/Ho_Chi_Minh" }).format(now);
  const cur = parts.replace(/^24/, "00");
  return h.start <= h.end ? cur >= h.start && cur < h.end : cur >= h.start || cur < h.end;
}
