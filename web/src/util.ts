export function formatSize(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

const rtf = new Intl.RelativeTimeFormat("vi", { numeric: "auto" });
export function relTime(ts: number | null | undefined): string {
  if (!ts) return "chưa bao giờ";
  const diff = Math.round(ts - Date.now() / 1000);
  const a = Math.abs(diff);
  if (a < 10) return "vừa xong";
  if (a < 60) return rtf.format(Math.round(diff), "second");
  if (a < 3600) return rtf.format(Math.round(diff / 60), "minute");
  if (a < 86400) return rtf.format(Math.round(diff / 3600), "hour");
  return rtf.format(Math.round(diff / 86400), "day");
}

export function extOf(name: string): string {
  const i = name.lastIndexOf(".");
  return i < 0 ? "" : name.slice(i).toLowerCase();
}

export function cn(...c: (string | false | null | undefined)[]): string {
  return c.filter(Boolean).join(" ");
}

export async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch {
      ok = false;
    }
    ta.remove();
    return ok;
  }
}

/** Readable random password (no look-alike characters), e.g. "kemo-t7vz-rupa-3nxd". */
export function randomPassword(groups = 4, size = 4): string {
  const alphabet = "abcdefghijkmnpqrstuvwxyz23456789";
  const buf = new Uint32Array(groups * size);
  crypto.getRandomValues(buf);
  const chars = Array.from(buf, (n) => alphabet[n % alphabet.length]);
  const out: string[] = [];
  for (let g = 0; g < groups; g++) out.push(chars.slice(g * size, (g + 1) * size).join(""));
  return out.join("-");
}

export type Platform = "ios" | "android" | "other";
export function detectPlatform(): Platform {
  const ua = navigator.userAgent;
  // iPadOS 13+ reports as Macintosh with touch points.
  if (/iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "ios";
  if (/Android/.test(ua)) return "android";
  return "other";
}

export function isStandalone(): boolean {
  return window.matchMedia("(display-mode: standalone)").matches || (navigator as unknown as { standalone?: boolean }).standalone === true;
}

/** First http(s) URL inside arbitrary text, or "". */
export function firstUrl(text: string): string {
  const m = text.match(/https?:\/\/[^\s<>"']+/i);
  if (!m) return "";
  let u = m[0].replace(/[.,;:!?]+$/, "");
  // drop a closing bracket only when it has no opening partner inside the URL: "(xem https://a/b.pdf)"
  for (const [o, c] of [["(", ")"], ["[", "]"], ["{", "}"]]) {
    while (u.endsWith(c) && u.split(o).length < u.split(c).length) u = u.slice(0, -1).replace(/[.,;:!?]+$/, "");
  }
  return u;
}

export function looksLikeUrl(text: string): boolean {
  return /^https?:\/\/\S+$/i.test(text.trim());
}

/** blob:/data:/file:/content: links only exist inside the browser or app that made them. */
export function isLocalUrl(text: string): boolean {
  return /^[\s\u200b\ufeff]*(blob|data|file|content|filesystem):/i.test(text);
}

export const SHORTCUT_RE = /^https:\/\/www\.icloud\.com\/shortcuts\/[A-Za-z0-9]+$/;

export function dayKey(ts: number): string {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
}

export function dayLabel(ts: number): string {
  const d = new Date(ts * 1000);
  const today = new Date();
  const yest = new Date();
  yest.setDate(today.getDate() - 1);
  const same = (a: Date, b: Date) => a.toDateString() === b.toDateString();
  if (same(d, today)) return "Hôm nay";
  if (same(d, yest)) return "Hôm qua";
  return d.toLocaleDateString("vi-VN", { weekday: "long", day: "numeric", month: "numeric", year: d.getFullYear() === today.getFullYear() ? undefined : "numeric" });
}

export function timeOfDay(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString("vi-VN", { hour: "2-digit", minute: "2-digit" });
}

/** "12 trang" style number formatting with a thousands separator. */
export const nf = (n: number) => new Intl.NumberFormat("vi-VN").format(n);
