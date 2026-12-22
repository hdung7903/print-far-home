import type { PrintOptions } from "./types";

/** Remembers, per job created from this browser, which upload + options it used, so History can offer "In lại"
 *  while the upload still exists on the server. Purely local: no server endpoint involved. */
export type ReprintRec = { upload_id: string; agent_id: string; printer_id: string; options: PrintOptions; expires_at: number };
const KEY = "pfh.reprint.v1";

function load(): Record<string, ReprintRec> {
  try { return JSON.parse(localStorage.getItem(KEY) ?? "{}"); } catch { return {}; }
}

export function rememberJob(jobId: string, rec: ReprintRec) {
  const all = load();
  all[jobId] = rec;
  const now = Date.now() / 1000;
  const live = Object.entries(all).filter(([, r]) => r.expires_at > now).sort((a, b) => b[1].expires_at - a[1].expires_at).slice(0, 100);
  try { localStorage.setItem(KEY, JSON.stringify(Object.fromEntries(live))); } catch { /* quota */ }
}

export function reprintFor(jobId: string): ReprintRec | null {
  const r = load()[jobId];
  return r && r.expires_at > Date.now() / 1000 ? r : null;
}
