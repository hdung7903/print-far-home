export type PrinterState = "idle" | "printing" | "stopped" | "no_driver" | "offline" | "unknown";

export type Capabilities = {
  duplex: boolean | null;
  color: boolean | null;
  media: string[];
  trays: { id: string; name: string }[];
  quality: ("draft" | "normal" | "high")[];
};

export type SupplyKind = "toner" | "drum" | "ink" | "other";
export type PrinterSupply = { name: string; level: number | null; kind: SupplyKind; color: string };
/** Supply/state report from the agent (docs/CONTRACT-v7.md). Users only get state/warning/blocking. */
export type PrinterReport = {
  state: "idle" | "printing" | "stopped" | "unknown";
  warning: string;
  blocking: boolean;
  /** Most severe reason code (media-empty, toner-empty, ...), "" when fine. Absent on an old hub. */
  problem?: string;
  checked_at: number;
  reasons?: string[];
  markers?: PrinterSupply[];
  accepting?: boolean;
};

export type Printer = {
  agent_id: string;
  agent_name: string;
  online: boolean;
  id: string;
  name: string;
  model: string;
  uri: string;
  state: PrinterState;
  message: string;
  is_brother: boolean;
  connection: "usb" | "network" | "other";
  is_default: boolean;
  capabilities: Capabilities;
  /** Admin only (docs/CONTRACT-v9.md): the agent found a generic/class driver. Old agents omit both. */
  driver_generic?: boolean;
  driver_hint?: string;
  status?: PrinterReport | null;
  /** Admin paused dispatch for this printer (docs/CONTRACT-v8.md): jobs wait in the hub queue. */
  paused?: boolean;
};

export type Agent = {
  id: string;
  name: string;
  hostname: string;
  os: string;
  version: string;
  online: boolean;
  last_seen: number | null;
  created_at: number;
  printers: Printer[];
  bundled_version?: string;
  update_available?: boolean;
  last_update_at?: number | null;
  last_update_error?: string;
};

export type Duplex = "one-sided" | "two-sided-long-edge" | "two-sided-short-edge";
export type ColorMode = "auto" | "monochrome" | "color";
export type Orientation = "auto" | "portrait" | "landscape";
export type PageSet = "all" | "odd" | "even";
export type Scaling = "fit" | "actual" | "fill" | "custom";
export type Quality = "draft" | "normal" | "high";

export type PrintOptions = {
  copies: number;
  collate: boolean;
  duplex: Duplex;
  color: ColorMode;
  media: string;
  orientation: Orientation;
  page_ranges: string;
  page_set: PageSet;
  reverse: boolean;
  pages_per_sheet: 1 | 2 | 4 | 6 | 9 | 16;
  scaling: Scaling;
  scale_percent: number;
  quality: Quality;
  tray: string;
};

export type Upload = {
  id: string;
  filename: string;
  size: number;
  source_type: "pdf" | "image" | "office" | "text";
  pages: number;
  first_page_orientation: "portrait" | "landscape";
  created_at: number;
  expires_at: number;
  office?: OfficeInfo | null;
  /** Only on the response to uploading a ZIP/RAR/7z: this upload is its first printable file. */
  archive?: ArchiveInfo;
};

export type ArchiveInfo = {
  name: string;
  added: number;
  skipped: { name: string; reason: string }[];
  skipped_total: number;
  uploads: Upload[];
};

export type OfficeScaling = "original" | "fit_width" | "one_page" | "actual";
export type OfficeSheet = { name: string; rows: number; cols: number; hidden: boolean; empty: boolean };
export type OfficeInfo =
  | { kind: "spreadsheet"; sheets: OfficeSheet[]; selected: string[]; scaling: OfficeScaling | ""; has_drawings?: boolean; note?: string }
  | { kind: "presentation" | "document" };

export type CheckStatus = "ok" | "warn" | "fail" | "info";
export type AvStatus = { mode: "off" | "warn" | "required"; enabled: boolean; host: string; ok: boolean | null; version: string; signatures: number | null; db_date: string; error: string };
export type Check = { id: string; title: string; status: CheckStatus; detail: string; fix?: string; printer_id?: string };
export type UsbDevice = {
  vendor_id: string; product_id: string; manufacturer: string; product: string; serial: string;
  port: string; speed: string; is_printer_class: boolean;
  queue: string | null; driver: string | null; driver_matches_model: boolean | null;
};
/** Reply of GET /api/agents/{id}/logs: tail of the agent's own log (never stored by the hub). */
export type AgentLogs = { ok: boolean; path: string; text: string; error: string };
export type Report = {
  generated_at: number;
  agent_version: string;
  os: { system: "linux" | "darwin" | "windows"; release: string; version: string; arch: string; distro?: string };
  devices: UsbDevice[];
  checks: Check[];
  hub_checks?: Check[];
};

export type JobStatus = "pending_approval" | "queued" | "sent" | "downloading" | "printing" | "canceling" | "completed" | "failed" | "canceled";

export type Job = {
  id: string;
  kind: "file" | "test";
  filename: string;
  size: number;
  agent_id: string;
  agent_name: string;
  printer_id: string;
  options: Partial<PrintOptions> & Record<string, unknown>;
  pages?: number;
  status: JobStatus;
  message: string;
  created_at: number;
  updated_at: number;
  mine: boolean;
  person_name?: string | null;
  pages_estimate?: number | null;
  reject_reason?: string | null;
  /** Own queued jobs only (admin: all): 1-based place on the printer. */
  queue_position?: number;
  printer_paused?: boolean;
};

export type Role = "admin" | "user";
export type Channel = "admin" | "print";

export type WhoAmI = {
  channel: Channel;
  authenticated: boolean;
  role: Role | null;
  share_enabled: boolean;
  passkeys?: boolean;        // print channel only: the hub can do WebAuthn (PUBLIC_URL is https)
  passkey_rp_id?: string | null;
};

export type PasskeyInfo = { id: string; label: string; created_at: number; last_used_at: number | null; identity: string };
/** WebAuthn options as JSON from the server (binary fields are base64url strings). */
export type WebAuthnOptions = {
  challenge: string; user?: { id: string; name: string; displayName: string };
  excludeCredentials?: { id: string; type: "public-key"; transports?: string[] }[];
  allowCredentials?: { id: string; type: "public-key"; transports?: string[] }[];
  [k: string]: unknown;
};

export type Settings = {
  share_enabled: boolean;
  public_url: string;
  admin_port: number;
  admin_networks: string[];
  tailscale: { detected: boolean; ips: string[]; dns_name: string | null };
  admin_urls: string[];
  user_sessions: number;
};

export type Me = {
  ok: boolean;
  role: Role;
  max_upload_mb: number;
  office_supported: boolean;
  extensions: string[];
  shortcut_url?: string | null;
  shortcut_link_url?: string | null;
  public_url?: string;
  person?: { id: string; name: string } | null;
  limits?: { daily_page_limit: number | null; pages_today: number };
  policy?: Partial<Policy>;
  telegram_bot?: boolean;
  telegram_linked?: boolean;
};

export type PersonalToken = { id: string; label: string; created_at: number; last_used_at: number | null };
export type AdminToken = PersonalToken & { role: Role };
export type CreatedToken = { id: string; label: string; token: string };

export type SetupStatus = {
  done: boolean;
  agents_online: number;
  printers: number;
  brother_printers: number;
  share_enabled: boolean;
  public_url: string;
  public_url_https: boolean;
  test_print_ok: boolean;
  shortcut_url_set: boolean;
};

export type InstallCommands = { linux: string; docker: string; windows: string };
export type Via = "public" | "tailscale";
export type CreateAgentResult = { agent: Agent; token: string; install: InstallCommands; via: Via; server_url: string };
export type InstallTarget = { available: boolean; url: string; reason: string };
export type InstallTargets = Record<Via, InstallTarget>;

export type PairingRequest = { pair_id: string; hostname: string; os: string; version: string; ip: string; created_at: number; expires_at: number };
export type PairingState = { open_until: number | null; requests: PairingRequest[] };
export type PairNetwork = "tailnet" | "cgnat" | "loopback" | "lan" | "public";
export type PairLookup = PairingRequest & { network: PairNetwork; existing_agent: { id: string; name: string } | null };
export type PairCommand = { via: Via; server_url: string; open_until?: number; install: { linux: string; windows: string }; repair: { linux: string; macos: string; windows: string } };

export type Person = {
  id: string; name: string; disabled: boolean; daily_page_limit: number | null; last_seen: number | null;
  pages_today: number; pages_30d: number; jobs_30d: number; telegram?: boolean;
};
export type Invite = {
  id: string; name: string; person_id: string | null; max_uses: number; uses: number;
  expires_at: number | null; created_at: number; revoked?: boolean;
};
export type CreatedInvite = { invite: Invite; url: string };

export type Policy = {
  force_monochrome: boolean;
  default_duplex: Duplex | null;
  max_copies: number;
  max_pages_per_job: number | null;
  approval_over_pages: number | null;
  allowed_hours: { start: string; end: string; tz: string } | null;
  guest_daily_page_limit: number | null;
  allow_scan: boolean;
  guest_allow_scan: boolean;
};
export type AuditEntry = { id: number; ts: number; actor: string; action: string; target: string; detail: string };
export type RestoreResult = {
  ok: boolean; dry_run?: boolean; foreign: boolean; notable: string[];
  people: number; invites: number; agents: number; telegram_links: number;
};
export type TelegramCfg = { configured: boolean; chat_id: string; bot_token_hint: string };

export type DashboardPrinter = { agent_id: string; agent_name: string; printer_id: string; name: string; state: PrinterState; message: string; online: boolean;
  driver_generic?: boolean; driver_hint?: string };
export type Dashboard = {
  printers: DashboardPrinter[];
  today: { jobs: number; pages: number; failed: number };
  pending_approval: number;
  pending_pairing: number;
  alerts: { level: "error" | "warn"; text: string; since: number }[];
  top_people_30d: { name: string; pages: number }[];
  monthly?: MonthlyStats;
};

export type PersonMonth = { name: string; jobs: number; pages: number; color_pages: number; mono_pages: number };
export type MonthlyStats = { month: string; people: PersonMonth[] };

export type QueueJob = { id: string; filename: string; person_name: string; pages_estimate: number; status: JobStatus; message: string;
  created_at: number; kind: "file" | "test"; position?: number };
export type PrinterQueue = {
  agent_id: string; agent_name: string; printer_id: string; name: string; online: boolean; paused: boolean;
  active: QueueJob[]; queued: QueueJob[];
};
export type HistoryFilter = { person?: string; printer?: string; agent_id?: string; status?: string; date_from?: string; date_to?: string; q?: string };
export type HistoryPage = { items: Job[]; total: number; page: number; page_size: number; pages: number };
export type ScanMode = "Color" | "Gray" | "Lineart";
export type ScanSource = "Flatbed" | "ADF";
export type ScanFormat = "pdf" | "jpeg";
export type Scanner = {
  agent_id: string; agent_name: string; online: boolean; id: string; name: string;
  sources: ScanSource[]; resolutions: number[]; modes: ScanMode[];
};
export type ScanOptions = { resolution: number; mode: ScanMode; source: ScanSource; format: ScanFormat };
export type Scan = {
  id: string; agent_id: string; scanner: string; scanner_name: string; state: "pending" | "scanning" | "done" | "failed";
  error: string; options: ScanOptions; format: ScanFormat; mime: string; size: number; created_at: number; updated_at: number; ready: boolean;
};
