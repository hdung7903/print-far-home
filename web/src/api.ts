import type { AvStatus, AgentLogs, AuditEntry, RestoreResult, CreatedInvite, Dashboard, HistoryFilter, HistoryPage, Invite, PrinterQueue, Person, Policy, Scan, ScanOptions, Scanner, TelegramCfg, AdminToken, Agent, CreatedToken, PersonalToken, SetupStatus, CreateAgentResult, InstallTargets, Job, Me, PairCommand, PairLookup, PairingState, Printer, PrintOptions, Report, Role, Settings, Upload, Via, WhoAmI, PasskeyInfo, WebAuthnOptions } from "./types";

type UnauthHandler = () => void;
let onUnauth: UnauthHandler = () => {};
export function setUnauthHandler(fn: UnauthHandler) {
  onUnauth = fn;
}

async function parseError(res: Response): Promise<string> {
  try {
    const data = await res.json();
    if (data && typeof data.detail === "string") return data.detail;
    if (data && Array.isArray(data.detail)) {
      // Validation errors come back as a list of English messages; show a short Vietnamese one.
      const types = data.detail.map((d: { type?: string }) => d.type ?? "");
      if (types.some((t: string) => t.includes("too_long"))) return "Nội dung quá dài";
      if (types.some((t: string) => t.includes("missing"))) return "Thiếu thông tin cần thiết";
      return "Thông tin gửi lên chưa hợp lệ";
    }
  } catch {
    /* ignore */
  }
  return `Lỗi ${res.status}`;
}

async function request<T>(path: string, init: RequestInit = {}, opts: { noUnauth?: boolean } = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && typeof init.body === "string") headers.set("Content-Type", "application/json");
  let res: Response;
  try {
    res = await fetch(path, { ...init, headers, credentials: "same-origin" });
  } catch {
    throw new Error("Không kết nối được tới máy chủ");
  }
  if (res.status === 401 && !opts.noUnauth) onUnauth();
  if (!res.ok) {
    const stale = await res.clone().json().then((d) => d?.stale === true, () => false);
    throw Object.assign(new Error(await parseError(res)), { stale });
  }
  return (await res.json()) as T;
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const api = {
  login: (password: string) => request<{ ok: boolean; role: Role }>("/api/login", json({ password }), { noUnauth: true }),
  logout: () => request<{ ok: boolean }>("/api/logout", { method: "POST" }, { noUnauth: true }),
  peekInvite: (token: string) => request<{ name: string }>("/api/invites/peek", json({ token }), { noUnauth: true }),
  redeemInvite: (token: string) => request<{ ok: boolean; name: string }>("/api/invites/redeem", json({ token }), { noUnauth: true }),
  passkeyLoginOptions: () => request<WebAuthnOptions>("/api/passkeys/login/options", { method: "POST" }, { noUnauth: true }),
  passkeyLoginVerify: (credential: unknown) => request<{ ok: boolean }>("/api/passkeys/login/verify", json({ credential }), { noUnauth: true }),
  passkeyRegisterOptions: () => request<WebAuthnOptions>("/api/passkeys/register/options", { method: "POST" }),
  passkeyRegisterVerify: (credential: unknown) => request<{ ok: boolean; passkey: PasskeyInfo }>("/api/passkeys/register/verify", json({ credential })),
  myPasskeys: () => request<PasskeyInfo[]>("/api/passkeys"),
  renamePasskey: (id: string, label: string) =>
    request<{ ok: boolean }>(`/api/passkeys/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ label }) }),
  deleteMyPasskey: (id: string) => request<{ ok: boolean }>(`/api/passkeys/${encodeURIComponent(id)}`, { method: "DELETE" }),
  personPasskeys: (pid: string) => request<PasskeyInfo[]>(`/api/people/${encodeURIComponent(pid)}/passkeys`),
  deletePersonPasskey: (pid: string, id: string) =>
    request<{ ok: boolean }>(`/api/people/${encodeURIComponent(pid)}/passkeys/${encodeURIComponent(id)}`, { method: "DELETE" }),
  guestPasskeys: () => request<{ available: boolean; rp_id: string | null; guests: PasskeyInfo[] }>("/api/settings/passkeys"),
  deleteGuestPasskey: (id: string) => request<{ ok: boolean }>(`/api/settings/passkeys/${encodeURIComponent(id)}`, { method: "DELETE" }),
  whoami: () => request<WhoAmI>("/api/whoami", {}, { noUnauth: true }),
  settings: () => request<Settings>("/api/settings"),
  setSharePassword: (password: string) =>
    request<{ ok: boolean }>("/api/settings/share-password", { method: "PUT", body: JSON.stringify({ password }) }),
  disableShare: () => request<{ ok: boolean }>("/api/settings/share-password", { method: "DELETE" }),
  revokeUsers: () => request<{ ok: boolean; revoked: number }>("/api/settings/revoke-users", { method: "POST" }),
  me: () => request<Me>("/api/me"),
  uploadUrl: (url: string) => request<{ upload: Upload }>("/api/uploads/url", json({ url })).then((r) => r.upload),
  meTokens: () => request<PersonalToken[]>("/api/me/tokens"),
  createMeToken: (label: string) => request<CreatedToken>("/api/me/tokens", json({ label })),
  deleteMeToken: (id: string) => request<{ ok: boolean }>(`/api/me/tokens/${encodeURIComponent(id)}`, { method: "DELETE" }),
  adminTokens: () => request<AdminToken[]>("/api/settings/tokens"),
  deleteAdminToken: (id: string) => request<{ ok: boolean }>(`/api/settings/tokens/${encodeURIComponent(id)}`, { method: "DELETE" }),
  setShortcutUrl: (url: string) =>
    request<{ ok: boolean }>("/api/settings/shortcut-url", { method: "PUT", body: JSON.stringify({ url }) }),
  setShortcutLinkUrl: (url: string) =>
    request<{ ok: boolean }>("/api/settings/shortcut-link-url", { method: "PUT", body: JSON.stringify({ url }) }),
  setupStatus: () => request<SetupStatus>("/api/setup/status"),
  setupDone: () => request<{ ok: boolean }>("/api/setup/done", { method: "POST" }),
  agents: () => request<Agent[]>("/api/agents"),
  updateAgent: (id: string) => request<{ ok: boolean; version: string }>(`/api/agents/${encodeURIComponent(id)}/update`, { method: "POST" }),
  agentUpdateSetting: () => request<{ auto_update: boolean; bundled_version: string }>("/api/settings/agent-update"),
  setAgentAutoUpdate: (enabled: boolean) =>
    request<{ auto_update: boolean }>("/api/settings/agent-auto-update", { method: "PUT", body: JSON.stringify({ enabled }) }),
  createAgent: (name: string, via?: Via) => request<CreateAgentResult>("/api/agents", json({ name, via })),
  installTargets: () => request<InstallTargets>("/api/agents/install-targets"),
  pairing: () => request<PairingState>("/api/agents/pairing"),
  openPairing: () => request<{ open_until: number }>("/api/agents/pairing/open", { method: "POST" }),
  closePairing: () => request<{ open_until: null }>("/api/agents/pairing/close", { method: "POST" }),
  lookupPairing: (code: string) => request<PairLookup>("/api/agents/pair/lookup", json({ code })),
  pairCommand: (via?: Via) => request<PairCommand>(`/api/agents/pair-command${via ? `?via=${via}` : ""}`),
  approvePairing: (pair_id: string, code: string, name?: string, replace_agent_id?: string) =>
    request<{ agent: Agent }>("/api/agents/pair/approve", json({ pair_id, code, name: name || undefined, replace_agent_id: replace_agent_id || undefined })),
  rejectPairing: (id: string) => request<{ ok: boolean }>(`/api/agents/pairing/${encodeURIComponent(id)}`, { method: "DELETE" }),
  deleteAgent: (id: string) => request<{ ok: boolean }>(`/api/agents/${encodeURIComponent(id)}`, { method: "DELETE" }),
  printers: () => request<Printer[]>("/api/printers"),
  scanners: () => request<{ allowed: boolean; scanners: Scanner[] }>("/api/scanners"),
  scans: () => request<Scan[]>("/api/scans"),
  getScan: (id: string) => request<{ scan: Scan }>(`/api/scans/${encodeURIComponent(id)}`).then((r) => r.scan),
  startScan: (agent_id: string, scanner: string, options: ScanOptions) =>
    request<{ scan: Scan }>("/api/scans", json({ agent_id, scanner, options })).then((r) => r.scan),
  deleteScan: (id: string) => request<{ ok: boolean }>(`/api/scans/${encodeURIComponent(id)}`, { method: "DELETE" }),
  scanToPrint: (id: string) => request<{ upload: Upload }>(`/api/scans/${encodeURIComponent(id)}/print`, { method: "POST" }).then((r) => r.upload),
  testPrint: (agent_id: string, printer_id: string) =>
    request<{ job: Job }>("/api/printers/test", json({ agent_id, printer_id })),
  jobs: (limit = 50) => request<Job[]>(`/api/jobs?limit=${limit}`),
  getUpload: (id: string) => request<{ upload: Upload }>(`/api/uploads/${encodeURIComponent(id)}`).then((r) => r.upload),
  setOffice: (id: string, sheets: string[], scaling: string) =>
    request<{ upload: Upload }>(`/api/uploads/${encodeURIComponent(id)}/office`, json({ sheets, scaling })).then((r) => r.upload),
  deleteUpload: (id: string) => request<{ ok: boolean }>(`/api/uploads/${encodeURIComponent(id)}`, { method: "DELETE" }),
  createJob: (v: { upload_id: string; agent_id: string; printer_id: string; options: PrintOptions }) =>
    request<{ job: Job }>("/api/jobs", json(v)).then((r) => r.job),
  diagnose: (agentId: string) =>
    request<{ report: Report }>(`/api/agents/${encodeURIComponent(agentId)}/diagnose`, { method: "POST" }).then((r) => r.report),
  agentLogs: (agentId: string, lines: number) =>
    request<AgentLogs>(`/api/agents/${encodeURIComponent(agentId)}/logs?lines=${lines}`),
  pendingJobs: () => request<Job[]>("/api/jobs?status=pending_approval&limit=50"),
  approveJob: (id: string) => request<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(id)}/approve`, { method: "POST" }),
  rejectJob: (id: string, reason?: string) => request<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(id)}/reject`, json({ reason: reason || undefined })),
  dashboard: () => request<Dashboard>("/api/dashboard"),
  queue: () => request<{ printers: PrinterQueue[] }>("/api/queue").then((r) => r.printers),
  queuePause: (agent_id: string, printer_id: string) => request<{ ok: boolean }>("/api/queue/pause", json({ agent_id, printer_id })),
  queueResume: (agent_id: string, printer_id: string) => request<{ ok: boolean }>("/api/queue/resume", json({ agent_id, printer_id })),
  queueCancelAll: (agent_id: string, printer_id: string) => request<{ ok: boolean; canceled: number }>("/api/queue/cancel-all", json({ agent_id, printer_id })),
  queueReorder: (id: string, direction: "up" | "down" | "top" | "bottom") =>
    request<{ ok: boolean }>(`/api/queue/jobs/${encodeURIComponent(id)}/reorder`, json({ direction })),
  queueMove: (id: string, agent_id: string, printer_id: string) =>
    request<{ ok: boolean }>(`/api/queue/jobs/${encodeURIComponent(id)}/move`, json({ agent_id, printer_id })),
  queueRetry: (id: string) => request<{ ok: boolean }>(`/api/queue/jobs/${encodeURIComponent(id)}/retry`, { method: "POST" }),
  history: (f: HistoryFilter, page: number, pageSize = 30) =>
    request<HistoryPage>(`/api/jobs/history?${historyQuery(f, { page: String(page), page_size: String(pageSize) })}`),
  people: () => request<Person[]>("/api/people"),
  createPerson: (name: string) => request<Person>("/api/people", json({ name })),
  patchPerson: (id: string, p: { name?: string; disabled?: boolean; daily_page_limit?: number | null }) =>
    request<Person>(`/api/people/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(p) }),
  deletePerson: (id: string) => request<{ ok: boolean }>(`/api/people/${encodeURIComponent(id)}`, { method: "DELETE" }),
  revokePersonSessions: (id: string) => request<{ ok: boolean; revoked?: number }>(`/api/people/${encodeURIComponent(id)}/sessions/revoke`, { method: "POST" }),
  invites: () => request<Invite[]>("/api/invites"),
  createInvite: (v: { name: string; person_id?: string; max_uses: number; expires_hours: number }) => request<CreatedInvite>("/api/invites", json(v)),
  revokeInvite: (id: string) => request<{ ok: boolean }>(`/api/invites/${encodeURIComponent(id)}`, { method: "DELETE" }),
  policy: () => request<Policy>("/api/settings/policy"),
  setPolicy: (p: Policy) => request<Policy>("/api/settings/policy", { method: "PUT", body: JSON.stringify(p) }),
  antivirus: () => request<AvStatus>("/api/settings/antivirus"),
  telegram: () => request<TelegramCfg>("/api/settings/telegram"),
  setTelegram: (v: { bot_token?: string; chat_id: string }) => request<TelegramCfg>("/api/settings/telegram", { method: "PUT", body: JSON.stringify(v) }),
  pushKey: () => request<{ public_key: string }>("/api/push/key"),
  pushSubscribe: (subscription: unknown) => request<{ ok: boolean }>("/api/push/subscribe", json({ subscription })),
  pushUnsubscribe: (endpoint: string) => request<{ ok: boolean }>("/api/push/subscribe", { method: "DELETE", body: JSON.stringify({ endpoint }) }),
  testTelegram: () => request<{ ok: boolean }>("/api/settings/telegram/test", { method: "POST" }),
  telegramLink: () => request<{ url: string; expires_in: number }>("/api/me/telegram-link", { method: "POST" }),
  telegramUnlink: () => request<{ ok: boolean }>("/api/me/telegram", { method: "DELETE" }),
  adminTelegramUnlink: (personId: string) => request<{ ok: boolean }>(`/api/people/${encodeURIComponent(personId)}/telegram`, { method: "DELETE" }),
  audit: (o: { limit?: number; before?: number; action?: string } = {}) => {
    const q = new URLSearchParams({ limit: String(o.limit ?? 50) });
    if (o.before != null) q.set("before", String(o.before));
    if (o.action) q.set("action", o.action);
    return request<AuditEntry[]>(`/api/audit?${q}`);
  },
  restoreBackup: (data: unknown, opts: { dryRun?: boolean; acceptForeign?: boolean } = {}) =>
    request<RestoreResult>("/api/backup/restore", json({ confirm: true, data, dry_run: !!opts.dryRun, accept_foreign: !!opts.acceptForeign })),
  cancelJob: (id: string) => request<{ ok: boolean }>(`/api/jobs/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

export function historyQuery(f: HistoryFilter, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams(extra);
  for (const [k, v] of Object.entries(f)) if (v) q.set(k, v);
  return q.toString();
}
export const historyCsvUrl = (f: HistoryFilter) => `/api/jobs/history.csv?${historyQuery(f)}`;

/** `v` busts the browser cache when a spreadsheet is re-rendered with other sheets / scaling (same upload id). */
export const pageImageUrl = (uploadId: string, n: number, w = 240, v = "") =>
  `/api/uploads/${encodeURIComponent(uploadId)}/pages/${n}.png?w=${w}${v ? `&v=${encodeURIComponent(v)}` : ""}`;
export const uploadVersion = (u: { pages: number; office?: { kind: string; selected?: string[]; scaling?: string } | null }) =>
  u.office?.kind === "spreadsheet" ? `${u.pages}-${u.office.scaling}-${(u.office.selected ?? []).join("|")}`.slice(0, 120) : "";
export const pdfUrl = (uploadId: string) => `/api/uploads/${encodeURIComponent(uploadId)}/pdf`;

/** Upload one file (multipart, XHR for progress). Server converts to PDF before responding. */
export function uploadFile(
  file: File,
  opts: { singlePageSheets?: boolean; onProgress?: (pct: number) => void; signal?: AbortSignal } = {},
): Promise<Upload> {
  return new Promise((resolve, reject) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("single_page_sheets", opts.singlePageSheets ? "true" : "false");
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/uploads");
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) opts.onProgress?.(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onerror = () => reject(new Error("Không kết nối được tới máy chủ"));
    xhr.onabort = () => reject(new Error("Đã hủy"));
    opts.signal?.addEventListener("abort", () => xhr.abort());
    xhr.onload = () => {
      let data: { upload?: Upload; detail?: unknown } = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status === 401) onUnauth();
      if (xhr.status >= 200 && xhr.status < 300 && data.upload) resolve(data.upload);
      else reject(new Error(typeof data.detail === "string" ? data.detail : `Lỗi ${xhr.status}`));
    };
    xhr.send(fd);
  });
}

export const scanFileUrl = (id: string) => `/api/scans/${encodeURIComponent(id)}/file`;
export const scanPreviewUrl = (id: string) => `/api/scans/${encodeURIComponent(id)}/preview`;
