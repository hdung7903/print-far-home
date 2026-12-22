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
