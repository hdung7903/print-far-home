// Tiny mock hub implementing docs/CONTRACT.md + CONTRACT-v3.md + CONTRACT-v4.md for UI development. No deps.
// v4 demo hooks:
//   - setup wizard shows for admin until POST /api/setup/done (set SETUP_DONE=1 to start finished)
//   - POST /api/uploads/url behaviours by URL text: "private" -> Google not shared (422), "zalo"/"zdn" -> expired (410),
//     "page"/"html" -> web page not file (422), "local" -> internal address (400), "slow" -> 5 s, anything else -> ok (PDF)
//   - POST /api/share (Bearer pfh_...) + GET /s/<handoff> -> 303 /#/print?upload=<id>; /s/expired -> ?share_error=expired
// v5 (v2.1) demo hooks: people/invites/policy/telegram/dashboard + pending_approval jobs (approve/reject).
//   - PRINT channel: GET /i/demo (303 /#/invite?t=demo; the page POSTs /api/invites/redeem {token:"demo"} which logs in as "Lan"), /i/bad -> /#/login?invite=invalid
//   - policy.approval_over_pages (default 30) makes bigger user jobs pending_approval; admin approves on Tổng quan
// Usage: node mock/server.mjs
// Two listeners share one state (like the real hub's two channels):
//   ADMIN channel  http://127.0.0.1:8000  (PORT)        admin password "demo"
//   PRINT channel  http://127.0.0.1:8001  (PRINT_PORT)  share password in-memory, starts as "share1234" (SHARE_PASSWORD=- disables)
// Vite dev proxy targets :8000 by default; for the print channel run `PFH_HUB=http://127.0.0.1:8001 npm run dev`.
import http from "node:http";
import zlib from "node:zlib";
import { randomBytes } from "node:crypto";

const PORT = +(process.env.MOCK_ADMIN_PORT ?? process.env.PORT ?? 8000);
const PRINT_PORT = +(process.env.MOCK_PORT ?? process.env.PRINT_PORT ?? 8001);
let sharePw = process.env.SHARE_PASSWORD === "-" ? "" : (process.env.SHARE_PASSWORD ?? "share1234");
let setupDone = process.env.SETUP_DONE === "1";
let shortcutUrl = null;
let shortcutLinkUrl = null;
// Passkeys (print channel): off by default (the e2e hostname 127.0.0.1 is not a valid RP ID anyway). MOCK_PASSKEYS=1 turns them on for
// RP ID `localhost`. No signature verification: the mock only round-trips the credential id (enough for the browser's virtual authenticator).
const PASSKEYS = process.env.MOCK_PASSKEYS === "1";
const RP_ID = process.env.MOCK_RP_ID ?? "localhost";
const passkeyStore = []; // {id,label,created_at,last_used_at,identity}
const challenges = new Set();
const newChallenge = () => { const c = randomBytes(32).toString("base64url"); challenges.add(c); return c; };
const tokens = []; // {id,label,token,role,created_at,last_used_at}
const handoffs = new Map(); // handoff -> {role, upload_id, exp}
let userGen = 1; // bump to revoke every user session
const cookieOf = (req, n) => (req.headers.cookie ?? "").split(/;\s*/).map((c) => c.split("=")).find((c) => c[0] === n)?.[1];
const now = () => Math.floor(Date.now() / 1000);
const printer = (agent, over) => ({
  agent_id: agent.id, agent_name: agent.name, online: agent.online, id: "Brother_HL", name: "Brother HL-L2321D",
  model: "Brother HL-L2321D series", uri: "usb://Brother/HL-L2321D", state: "idle", message: "", is_brother: true,
  connection: "usb", is_default: true,
  capabilities: { duplex: true, color: false, media: ["A4", "A5", "B5", "Letter", "Legal"], trays: [{ id: "Tray1", name: "Khay 1" }, { id: "Manual", name: "Khay tay" }], quality: ["draft", "normal", "high"] }, ...over,
});
// Pairing demo: one pending request appears ~10 s after start (code ABCD-EFGH).
const pairing = [];
let pairOpenUntil = 0;
const openPair = () => (pairOpenUntil = now() + 600);
setTimeout(() => pairing.push({ pair_id: "pr1", hostname: "DESKTOP-KETOAN", os: "windows", version: "1.2.0", ip: "203.0.113.7", code: "ABCDEFGH", created_at: now(), expires_at: now() + 600 }), 10_000);
const agents = [
  { id: "local", name: "Máy chủ (USB)", hostname: "vps-1", os: "linux", version: "1.0.0", online: true, last_seen: now(), created_at: now() - 9999, printers: [] },
  { id: "pc1", name: "PC nhà", hostname: "DESKTOP-9X", os: "windows", version: "1.0.0", online: false, last_seen: now() - 7200, created_at: now() - 5000, printers: [] },
];
agents[0].printers = [printer(agents[0], {})];
agents[1].printers = [printer(agents[1], { id: "Brother DCP", name: "Brother DCP-L2540DW", model: "DCP-L2540DW", connection: "network", is_default: false, driver_generic: true, driver_hint: "Đang dùng driver chung 'Brother Laser Type1 Class Driver' (Class Driver chung): in được cơ bản nhưng có thể thiếu tính năng hoặc in sai. Cài driver chính hãng DCP-L2540DW từ support.brother.com, agent tự nhận lại.", capabilities: { duplex: null, color: null, media: [], trays: [], quality: [] } }),
  printer(agents[1], { id: "nd", name: "Brother MFC-7860", model: "MFC-7860DW", state: "no_driver", message: "Cài driver Brother", is_default: false, capabilities: { duplex: false, color: false, media: [], trays: [], quality: [] } })];

// --- v2.3: printer supply status (admin gets details, users only state/warning/blocking). Set door-open/media-empty to see the print warning.
agents[0].printers[0].status = { state: "idle", warning: "Sắp hết mực", blocking: false, checked_at: now(), reasons: ["toner-low"], accepting: true,
  markers: [{ name: "Black Toner Cartridge", level: 18, kind: "toner", color: "#000000" }, { name: "Drum Unit", level: 72, kind: "drum", color: "" }] };
agents[1].printers[0].status = null;
const userView = ({ driver_generic, driver_hint, ...p }) => ({ ...p, status: p.status ? { state: p.status.state, warning: p.status.warning, blocking: p.status.blocking, checked_at: p.status.checked_at } : null });

// --- v2: uploads / png / diagnose ---
const uploads = new Map();
const crcT = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
const crc = (b) => { let c = 0xffffffff; for (const x of b) c = crcT[(c ^ x) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
const chunk = (t, d) => { const l = Buffer.alloc(4); l.writeUInt32BE(d.length); const td = Buffer.concat([Buffer.from(t), d]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td)); return Buffer.concat([l, td, c]); };
function png(w, h, shade) {
  const raw = Buffer.alloc((w * 3 + 1) * h);
  for (let y = 0; y < h; y++) {
    const o = y * (w * 3 + 1);
    for (let x = 0; x < w; x++) {
      const line = y > 12 && y < h - 12 && x > 10 && x < w - 10 && y % 9 < 3 && !(y > h - 30 && x > w / 2);
      const v = line ? 90 : 252 - shade * 3;
      raw[o + 1 + x * 3] = v; raw[o + 2 + x * 3] = v; raw[o + 3 + x * 3] = line ? v : 252;
    }
  }
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), chunk("IDAT", zlib.deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}
const sample = () => ({
  generated_at: now(), agent_version: "1.1.0",
  os: { system: "linux", release: "6.8.0-45-generic", version: "#45-Ubuntu SMP", arch: "x86_64", distro: "Ubuntu 24.04" },
  devices: [{ vendor_id: "04f9", product_id: "0054", manufacturer: "Brother Industries, Ltd", product: "HL-L2321D", serial: "E71234A5N123456", port: "Bus 001 cổng 1-2", speed: "480 Mbps", is_printer_class: true, queue: "Brother_HL", driver: "Brother HL-L2320D Foomatic/brlaser", driver_matches_model: false }],
  checks: [
    { id: "usb_scan", title: "Quét thiết bị USB", status: "ok", detail: "Đọc được 6 thiết bị USB." },
    { id: "brother_usb_present", title: "Thấy máy Brother qua USB", status: "ok", detail: "HL-L2321D (04f9:0054)" },
    { id: "usb_printer_interface", title: "Giao diện máy in USB", status: "ok", detail: "Interface class 07 có mặt." },
    { id: "usb_conflict", title: "Xung đột USB", status: "warn", detail: "Dịch vụ ipp-usb đang giữ thiết bị.", fix: "sudo systemctl disable --now ipp-usb\nSau đó rút và cắm lại cáp USB." },
    { id: "spooler_running", title: "CUPS đang chạy", status: "ok", detail: "cupsd active" },
    { id: "backend_sees_device", title: "CUPS thấy thiết bị USB", status: "ok", detail: "usb://Brother/HL-L2321D" },
    { id: "queue_exists", title: "Có hàng đợi in", status: "ok", detail: "Brother_HL" },
    { id: "queue_enabled", title: "Hàng đợi đang bật", status: "fail", detail: "Hàng đợi Brother_HL đang bị tắt.", fix: "sudo cupsenable Brother_HL", printer_id: "Brother_HL" },
    { id: "driver_installed", title: "Đã cài driver", status: "ok", detail: "brlaser" },
    { id: "driver_matches_model", title: "Driver khớp model", status: "fail", detail: "Driver cho HL-L2320D, máy là HL-L2321D.", fix: "Cài driver chính thức từ support.brother.com hoặc chọn lại PPD.", printer_id: "Brother_HL" },
    { id: "driver_is_generic", title: "Driver tổng quát", status: "info", detail: "Không dùng driver tổng quát." },
    { id: "printer_state", title: "Trạng thái máy in", status: "warn", detail: "toner-low-warning", fix: "Chuẩn bị hộp mực mới." },
    { id: "permissions", title: "Quyền quản trị máy in", status: "ok", detail: "Người dùng thuộc nhóm lpadmin." },
  ],
  hub_checks: [
    { id: "libreoffice", title: "LibreOffice", status: "ok", detail: "LibreOffice 24.2.3" },
    { id: "pdf_libs", title: "pypdfium2 / pypdf", status: "ok", detail: "Đã cài" },
    { id: "data_dir", title: "Thư mục dữ liệu ghi được", status: "ok", detail: "/var/lib/pfh" },
    { id: "disk", title: "Dung lượng trống", status: "warn", detail: "Còn 0.8 GB", fix: "Dọn dẹp ổ đĩa." },
  ],
});
const upOf = (id) => uploads.get(id);
function mkUpload(fn, size, forceType) {
  const ext = fn.lastIndexOf(".") >= 0 ? fn.slice(fn.lastIndexOf(".")).toLowerCase() : "";
  const st = forceType ?? (ext === ".pdf" ? "pdf" : [".png", ".jpg", ".jpeg"].includes(ext) ? "image" : ext === ".txt" ? "text" : "office");
  const pages = st === "image" ? 1 : st === "text" ? 2 : 3 + (size % 9);
  const up = { id: "u" + seq++, filename: fn, size, source_type: st, pages, first_page_orientation: st === "image" ? "landscape" : "portrait", created_at: now(), expires_at: now() + 86400 };
  uploads.set(up.id, up);
  return up;
}
const jobs = [];
const scans = [];
let userSessions = 2;
let seq = 1;
for (const [o, f, st] of [["user", "bai-tap.pdf", "completed"], ["admin", "hoa-don.docx", "completed"], ["other", "cua-nguoi-khac.pdf", "failed"]])
  jobs.push({ id: "s" + seq++, kind: "file", filename: f, size: 120000, agent_id: "local", agent_name: "Máy chủ (USB)", printer_id: "Brother_HL", options: { copies: 1 }, pages: 3, status: st, message: st === "failed" ? "Hết giấy" : "", created_at: now() - 600, updated_at: now() - 500, owner: o });
jobs.unshift(
  { id: "s" + seq++, kind: "file", filename: "giao-trinh-chuong-3.pdf", size: 4200000, agent_id: "local", agent_name: "Máy chủ (USB)", printer_id: "Brother_HL", options: { copies: 1, duplex: "two-sided-long-edge", color: "monochrome" }, pages: 48, pages_estimate: 48, status: "pending_approval", message: "", created_at: now() - 420, updated_at: now() - 420, owner: "user", person_name: "Minh" },
  { id: "s" + seq++, kind: "file", filename: "anh-ky-yeu-80-trang.pdf", size: 18000000, agent_id: "local", agent_name: "Máy chủ (USB)", printer_id: "Brother_HL", options: { copies: 2 }, pages: 80, pages_estimate: 160, status: "pending_approval", message: "", created_at: now() - 200, updated_at: now() - 200, owner: "user", person_name: "Ông ngoại" },
  { id: "s" + seq++, kind: "file", filename: "so-do-nha.pdf", size: 900000, agent_id: "local", agent_name: "Máy chủ (USB)", printer_id: "Brother_HL", options: { copies: 1 }, pages: 40, pages_estimate: 40, status: "canceled", message: "Đã bị từ chối", reject_reason: "In bản màu ở tiệm cho đẹp", created_at: now() - 3000, updated_at: now() - 2900, owner: "user", person_name: "Lan" },
);
// v8 demo: two queued jobs behind a printing one, so Hàng chờ has something to reorder.
for (const [f, who, pg, st] of [["bai-giang-tuan-4.pdf", "Minh", 12, "printing"], ["don-xin-viec.pdf", "Lan", 2, "queued"], ["ve-may-bay.pdf", "Ông ngoại", 1, "queued"], ["bang-diem.pdf", "Minh", 6, "queued"]])
  jobs.unshift({ id: "s" + seq++, kind: "file", filename: f, size: 300000, agent_id: "local", agent_name: "Máy chủ (USB)", printer_id: "Brother_HL", options: { copies: 1, color: pg === 6 ? "color" : "monochrome" }, pages: pg, pages_estimate: pg, status: st, message: "", created_at: now() - 120 + jobs.length, updated_at: now() - 100, owner: who === "Minh" ? "user" : "other", person_name: who });
const paused = new Set();
const pkey = (a, p) => a + "/" + p;
const posOf = (j) => {
  if (j.status !== "queued") return undefined;
  const same = jobs.filter((x) => x.agent_id === j.agent_id && x.printer_id === j.printer_id);
  const act = same.filter((x) => ["sent", "downloading", "printing"].includes(x.status)).length;
  const q = same.filter((x) => x.status === "queued").sort((a, b) => (a.queue_pos ?? a.created_at) - (b.queue_pos ?? b.created_at));
  return act + q.indexOf(j) + 1;
};
for (const j of jobs) j.person_name ??= j.owner === "user" ? "Lan" : null;
const send = (res, code, body) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(body)); };
const body = (req) => new Promise((r) => { const c = []; req.on("data", (d) => c.push(d)); req.on("end", () => r(Buffer.concat(c))); });
const roleOf = (req, channel) => channel === "admin"
  ? (cookieOf(req, "pfh_admin") === "ok" ? "admin" : null)
  : (sharePw && cookieOf(req, "pfh_session") === "u" + userGen ? "user" : null);
const flat = () => agents.flatMap((a) => a.printers.map((p) => ({ ...p, online: a.online, paused: paused.has(pkey(a.id, p.id)) })));

setInterval(() => {
  for (const j of jobs) {
    const next = { queued: "sent", sent: "downloading", downloading: "printing", printing: "completed" }[j.status];
    const a = agents.find((x) => x.id === j.agent_id);
    if (next && a?.online) { j.status = next; j.updated_at = now(); }
  }
}, 3000);

let m0;
// --- v5 state ---
const people = [
  { id: "p1", name: "Lan", disabled: false, daily_page_limit: 20, last_seen: now() - 300, jobs_30d: 14 },
  { id: "p2", name: "Minh", disabled: false, daily_page_limit: null, last_seen: now() - 86400 * 2, jobs_30d: 9 },
  { id: "p3", name: "Ông ngoại", disabled: false, daily_page_limit: 10, last_seen: now() - 86400 * 9, jobs_30d: 3 },
  { id: "p4", name: "Hùng (đồng nghiệp)", disabled: true, daily_page_limit: 5, last_seen: now() - 86400 * 20, jobs_30d: 1 },
];
const stat = { p1: [12, 164], p2: [0, 251], p3: [0, 18], p4: [0, 4], guest: [3, 42] };
const invites = [
  { id: "i1", name: "Cô Hạnh", person_id: null, max_uses: 1, uses: 0, expires_at: now() + 86400 * 2, created_at: now() - 3600, revoked: false },
  { id: "i2", name: "Minh", person_id: "p2", max_uses: 3, uses: 1, expires_at: now() + 3600 * 40, created_at: now() - 86400, revoked: false },
];
let policy = { force_monochrome: false, default_duplex: null, max_copies: 5, max_pages_per_job: 100, approval_over_pages: 30, allowed_hours: null, guest_daily_page_limit: +(process.env.MOCK_GUEST_LIMIT ?? 10), allow_scan: false, guest_allow_scan: false };
let telegram = { token: "", chat_id: "" };
// v6 (v2.2) demo hooks: Telegram link (people with tg:true; linking completes after ~4 s), audit log, backup/restore.
//   - "Kết nối Telegram" shows only when a Telegram bot token is set in Cài đặt -> Thông báo Telegram
const tgLinked = new Set(); // person ids
const audit = Array.from({ length: 70 }, (_, i) => ({ id: 70 - i, ts: now() - i * 1800, actor: i % 5 === 0 ? "ip:203.0.113.9" : "admin",
  action: ["login", "invite_create", "policy_update", "job_approve", "person_update", "telegram_update", "login_fail"][i % 7], target: "t" + i, detail: i % 3 ? "" : "chi tiết " + i }));
const addAudit = (action, target = "", detail = "") => audit.unshift({ id: (audit[0]?.id ?? 0) + 1, ts: now(), actor: "admin", action, target, detail });
const hint = () => (telegram.token ? telegram.token.slice(0, 3) + "…" + telegram.token.slice(-3) : "");
const personOf = (req) => people.find((p) => p.id === cookieOf(req, "pfh_person"));
const pagesNow = (pid) => (stat[pid] ?? [0, 0])[0];
const handler = (channel) => async (req, res) => {
  const url = new URL(req.url, "http://x");
  const p = url.pathname;
  if (p === "/healthz") return send(res, 200, { ok: true });
  let hm = p.match(/^\/s\/([^/]+)$/);
  if (hm) {
    const h = handoffs.get(hm[1]);
    handoffs.delete(hm[1]);
    if (!h || h.exp < now() || h.role !== (channel === "admin" ? "admin" : "user")) { res.writeHead(303, { location: "/#/print?share_error=expired" }); return res.end(); }
    const cookie = channel === "admin" ? "pfh_admin=ok" : `pfh_session=u${userGen}`;
    res.writeHead(303, { location: `/#/print?upload=${h.upload_id}`, "set-cookie": `${cookie}; HttpOnly; SameSite=Strict; Path=/` });
    return res.end();
  }
  if (p === "/api/share" && req.method === "POST") {
    const tok = tokens.find((t) => `Bearer ${t.token}` === req.headers.authorization);
    if (!tok || tok.role !== (channel === "admin" ? "admin" : "user")) return send(res, 401, { detail: "Mã cá nhân không hợp lệ" });
    tok.last_used_at = now();
    const buf = await body(req);
    const txt = buf.toString("latin1");
    const fn = (txt.match(/filename="([^"]*)"/) ?? [])[1];
    const link = (txt.match(/name="url"\r\n\r\n([^\r]+)/) ?? [])[1];
    if (!fn && !link) return send(res, 400, { detail: "Không có file hoặc link để in" });
    const up = mkUpload(fn ? Buffer.from(fn, "latin1").toString("utf8") : "tai-ve.pdf", buf.length, "pdf");
    const h = Math.random().toString(36).slice(2, 12);
    handoffs.set(h, { role: tok.role, upload_id: up.id, exp: now() + 300 });
    return send(res, 200, { upload: up, open_url: `http://127.0.0.1:${channel === "admin" ? PORT : PRINT_PORT}/s/${h}` });
  }
  hm = p.match(/^\/i\/([^/]+)$/);
  if (hm && channel === "print") {
    // side-effect free: only validates and hands over to the web page
    const loc = hm[1] === "demo" ? "/#/invite?t=demo" : "/#/login?invite=invalid";
    res.writeHead(303, { location: loc, "cache-control": "no-store", "referrer-policy": "no-referrer" });
    return res.end();
  }
  if (channel === "print" && req.method === "POST" && (p === "/api/invites/peek" || p === "/api/invites/redeem")) {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (d.token !== "demo") return send(res, 404, { detail: "Link mời không hợp lệ hoặc đã hết hạn" });
    if (p === "/api/invites/peek") return send(res, 200, { name: "Lan" });
    res.setHeader("set-cookie", [`pfh_session=u${userGen}; HttpOnly; SameSite=Strict; Path=/`, "pfh_person=p1; HttpOnly; SameSite=Strict; Path=/"]);
    return send(res, 200, { ok: true, name: "Lan" });
  }
  if (p === "/api/whoami") {
    const role = roleOf(req, channel);
    return send(res, 200, { channel, authenticated: !!role, role, share_enabled: !!sharePw, ...(channel === "print" ? { passkeys: PASSKEYS, passkey_rp_id: PASSKEYS ? RP_ID : null } : {}) });
  }
  if (p === "/api/login" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    await new Promise((r) => setTimeout(r, 500));
    if (channel === "print" && !sharePw) return send(res, 403, { detail: "Chủ máy chưa bật chia sẻ in" });
    if (d.password !== (channel === "admin" ? "demo" : sharePw)) return send(res, 401, { detail: "Sai mật khẩu" });
    const cookie = channel === "admin" ? "pfh_admin=ok" : `pfh_session=u${userGen}`;
    res.setHeader("set-cookie", `${cookie}; HttpOnly; SameSite=Strict; Path=/`);
    return send(res, 200, { ok: true, role: channel === "admin" ? "admin" : "user" });
  }
  if (p === "/api/logout") {
    res.setHeader("set-cookie", `${channel === "admin" ? "pfh_admin" : "pfh_session"}=; Max-Age=0; Path=/`);
    return send(res, 200, { ok: true });
  }
  if (channel === "print" && PASSKEYS && p === "/api/passkeys/login/options" && req.method === "POST")
    return send(res, 200, { challenge: newChallenge(), rpId: RP_ID, timeout: 60000, userVerification: "required", allowCredentials: [] });
  if (channel === "print" && PASSKEYS && p === "/api/passkeys/login/verify" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const k = passkeyStore.find((x) => x.id === d.credential?.id && x.id === d.credential?.rawId);
    if (!k) return send(res, 401, { detail: "Passkey không hợp lệ", stale: true });
    k.last_used_at = now();
    res.setHeader("set-cookie", `pfh_session=u${userGen}; HttpOnly; SameSite=Strict; Path=/`);
    return send(res, 200, { ok: true });
  }
  if (!p.startsWith("/api/")) return send(res, 404, { detail: "Không tìm thấy" });
  const role = roleOf(req, channel);
  const owner = role === "admin" ? "admin" : "user";
  const adminOnly = /^\/api\/(agents|settings|setup|people|invites|dashboard|queue)(\/|$)/.test(p) || p === "/api/jobs/history" || p === "/api/jobs/history.csv" || /^\/api\/jobs\/[^/]+\/(approve|reject)$/.test(p) || p === "/api/printers/test";
  if (adminOnly && channel === "print") return send(res, 404, { detail: "Không tìm thấy" });
  if (!role) return send(res, 401, { detail: "Chưa đăng nhập" });
  if (p === "/api/settings" && req.method === "GET") return send(res, 200, {
    share_enabled: !!sharePw, public_url: "https://print.example.com", admin_port: 8081, admin_networks: ["100.64.0.0/10", "fd7a:115c:a1e0::/48"],
    tailscale: { detected: true, ips: ["100.101.102.103", "fd7a:115c:a1e0::1"], dns_name: "pfh-host.tail1234.ts.net" },
    admin_urls: ["http://127.0.0.1:8081", "http://100.101.102.103:8080", "http://pfh-host.tail1234.ts.net:8080"],
    user_sessions: sharePw ? userSessions : 0 });
  if (p === "/api/settings/share-password" && req.method === "PUT") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (typeof d.password !== "string" || d.password.length < 8 || d.password.length > 200) return send(res, 400, { detail: "Mật khẩu phải từ 8 đến 200 ký tự" });
    sharePw = d.password; userGen++; userSessions = 0;
    return send(res, 200, { ok: true });
  }
  if (p === "/api/settings/share-password" && req.method === "DELETE") { sharePw = ""; userGen++; userSessions = 0; return send(res, 200, { ok: true }); }
  if (p === "/api/settings/revoke-users" && req.method === "POST") { const n = userSessions; userGen++; userSessions = 0; return send(res, 200, { ok: true, revoked: n }); }
  if (p === "/api/me") return send(res, 200, { ok: true, role, max_upload_mb: 50, office_supported: true, extensions: [".pdf", ".png", ".jpg", ".jpeg", ".txt", ".docx", ".xlsx", ".pptx", ".zip", ".rar", ".7z"], shortcut_url: shortcutUrl, shortcut_link_url: shortcutLinkUrl, public_url: "https://print.example.com",
    telegram_bot: !!telegram.token, ...(role === "user" ? (() => { const pr = personOf(req); const pol = { force_monochrome: policy.force_monochrome, default_duplex: policy.default_duplex, max_copies: policy.max_copies, max_pages_per_job: policy.max_pages_per_job, approval_over_pages: policy.approval_over_pages, allowed_hours: policy.allowed_hours, guest_daily_page_limit: policy.guest_daily_page_limit };
      return { telegram_linked: !!pr && tgLinked.has(pr.id), person: pr ? { id: pr.id, name: pr.name } : null, limits: { daily_page_limit: pr ? pr.daily_page_limit : policy.guest_daily_page_limit, pages_today: pagesNow(pr ? pr.id : "guest") }, policy: pol }; })()
      : { person: null, limits: { daily_page_limit: null, pages_today: 0 }, policy: {} }) });
  if (channel === "print" && PASSKEYS && p.startsWith("/api/passkeys")) {
    if (p === "/api/passkeys/register/options" && req.method === "POST")
      return send(res, 200, { challenge: newChallenge(), rp: { id: RP_ID, name: "Print Far Home" }, user: { id: Buffer.from("guest").toString("base64url"), name: "Khách", displayName: "Khách" },
        pubKeyCredParams: [{ type: "public-key", alg: -7 }, { type: "public-key", alg: -257 }], timeout: 60000, attestation: "none",
        authenticatorSelection: { residentKey: "required", requireResidentKey: true, userVerification: "required" }, excludeCredentials: passkeyStore.map((k) => ({ id: k.id, type: "public-key" })) });
    if (p === "/api/passkeys/register/verify" && req.method === "POST") {
      const d = JSON.parse((await body(req)).toString() || "{}");
      const id = d.credential?.rawId;
      if (!id || id !== d.credential?.id) return send(res, 400, { detail: "Passkey không hợp lệ" });
      const k = { id, label: "Passkey", created_at: now(), last_used_at: null, identity: "Khách" };
      passkeyStore.push(k);
      return send(res, 200, { ok: true, passkey: k });
    }
    if (p === "/api/passkeys" && req.method === "GET") return send(res, 200, passkeyStore);
    const pm = p.match(/^\/api\/passkeys\/([^/]+)$/);
    if (pm) {
      const i = passkeyStore.findIndex((k) => k.id === decodeURIComponent(pm[1]));
      if (i < 0) return send(res, 404, { detail: "Không tìm thấy" });
      if (req.method === "DELETE") { passkeyStore.splice(i, 1); return send(res, 200, { ok: true }); }
      if (req.method === "PATCH") { passkeyStore[i].label = String(JSON.parse((await body(req)).toString() || "{}").label ?? ""); return send(res, 200, { ok: true }); }
    }
  }
  if (p === "/api/settings/shortcut-link-url" && req.method === "PUT") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const u = String(d.url ?? "").trim();
    if (u && !/^https:\/\/www\.icloud\.com\/shortcuts\/[A-Za-z0-9]{8,64}$/.test(u)) return send(res, 400, { detail: "Link phím tắt phải có dạng https://www.icloud.com/shortcuts/<mã>" });
    shortcutLinkUrl = u || null;
    return send(res, 200, { ok: true, shortcut_link_url: shortcutLinkUrl });
  }
  if (p === "/api/settings/shortcut-url" && req.method === "PUT") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const u = String(d.url ?? "").trim();
    if (u && !/^https:\/\/www\.icloud\.com\/shortcuts\/[A-Za-z0-9]+$/.test(u)) return send(res, 400, { detail: "Link phím tắt phải có dạng https://www.icloud.com/shortcuts/<mã>" });
    shortcutUrl = u || null;
    return send(res, 200, { ok: true });
  }
  if (p === "/api/setup/status") return send(res, 200, {
    done: setupDone, agents_online: agents.filter((a) => a.online).length, printers: flat().length, brother_printers: flat().filter((x) => x.is_brother).length,
    share_enabled: !!sharePw, public_url: "https://print.example.com", public_url_https: true,
    test_print_ok: jobs.some((j) => j.kind === "test" && j.status === "completed"), shortcut_url_set: !!shortcutUrl });
  if (p === "/api/setup/done" && req.method === "POST") { setupDone = true; return send(res, 200, { ok: true }); }
  if (p === "/api/settings/tokens" && req.method === "GET") return send(res, 200, tokens.map(({ token, ...t }) => t));
  m0 = p.match(/^\/api\/settings\/tokens\/([^/]+)$/);
  if (m0 && req.method === "DELETE") { const i = tokens.findIndex((t) => t.id === m0[1]); if (i < 0) return send(res, 404, { detail: "Không tìm thấy mã" }); tokens.splice(i, 1); return send(res, 200, { ok: true }); }
  if (p === "/api/me/tokens" && req.method === "GET") return send(res, 200, tokens.filter((t) => t.role === role).map(({ token, role: _r, ...t }) => t));
  if (p === "/api/me/tokens" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const label = String(d.label ?? "").trim();
    if (!label || label.length > 40) return send(res, 400, { detail: "Tên mã phải từ 1 đến 40 ký tự" });
    if (tokens.filter((t) => t.role === role).length >= 10) return send(res, 400, { detail: "Đã đủ 10 mã. Hãy thu hồi bớt mã cũ" });
    const t = { id: "t" + seq++, label, token: "pfh_" + Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2), role, created_at: now(), last_used_at: null };
    tokens.push(t);
    return send(res, 200, { id: t.id, label: t.label, token: t.token });
  }
  m0 = p.match(/^\/api\/me\/tokens\/([^/]+)$/);
  if (m0 && req.method === "DELETE") { const i = tokens.findIndex((t) => t.id === m0[1] && t.role === role); if (i < 0) return send(res, 404, { detail: "Không tìm thấy mã" }); tokens.splice(i, 1); return send(res, 200, { ok: true }); }
  if (p === "/api/settings/policy" && req.method === "GET") return send(res, 200, policy);
  if (p === "/api/settings/policy" && req.method === "PUT") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (!Number.isInteger(d.max_copies) || d.max_copies < 1 || d.max_copies > 99) return send(res, 400, { detail: "Số bản tối đa phải từ 1 đến 99" });
    policy = { ...policy, ...d };
    return send(res, 200, policy);
  }
  if (p === "/api/settings/telegram" && req.method === "GET") return send(res, 200, { configured: !!(telegram.token && telegram.chat_id), chat_id: telegram.chat_id, bot_token_hint: hint() });
  if (p === "/api/settings/telegram" && req.method === "PUT") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (typeof d.bot_token === "string") telegram.token = d.bot_token;
    if (typeof d.chat_id === "string") telegram.chat_id = d.chat_id;
    return send(res, 200, { configured: !!(telegram.token && telegram.chat_id), chat_id: telegram.chat_id, bot_token_hint: hint() });
  }
  if (p === "/api/settings/telegram/test" && req.method === "POST") {
    await new Promise((r) => setTimeout(r, 600));
    if (!telegram.token || !telegram.chat_id) return send(res, 400, { detail: "Chưa cấu hình Telegram" });
    if (/bad/.test(telegram.chat_id)) return send(res, 502, { detail: "Telegram từ chối: chat not found. Kiểm tra chat ID và nhớ bấm Start với bot" });
    return send(res, 200, { ok: true });
  }
  if (p === "/api/people" && req.method === "GET") return send(res, 200, people.map((x) => ({ ...x, telegram: tgLinked.has(x.id), pages_today: stat[x.id]?.[0] ?? 0, pages_30d: stat[x.id]?.[1] ?? 0 })));
  if (p === "/api/people" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const name = String(d.name ?? "").trim();
    if (!name) return send(res, 400, { detail: "Tên không được để trống" });
    const x = { id: "p" + seq++, name, disabled: false, daily_page_limit: null, last_seen: null, jobs_30d: 0 };
    people.push(x);
    return send(res, 200, { ...x, pages_today: 0, pages_30d: 0 });
  }
  m0 = p.match(/^\/api\/people\/([^/]+)\/telegram$/);
  if (m0 && req.method === "DELETE") { tgLinked.delete(m0[1]); addAudit("telegram_unlink", m0[1], "admin"); return send(res, 200, { ok: true }); }
  if (p === "/api/me/telegram-link" && req.method === "POST") {
    const pr = personOf(req);
    if (!pr) return send(res, 403, { detail: "Chỉ người dùng có tên (vào bằng link mời) mới kết nối được Telegram" });
    if (!telegram.token) return send(res, 409, { detail: "Chủ máy chưa cấu hình bot Telegram" });
    setTimeout(() => { tgLinked.add(pr.id); addAudit("telegram_link", pr.id); }, 4000);
    return send(res, 200, { url: "https://t.me/pfh_demo_bot?start=demo" + seq++, expires_in: 600 });
  }
  if (p === "/api/me/telegram" && req.method === "DELETE") { const pr = personOf(req); if (pr) tgLinked.delete(pr.id); return send(res, 200, { ok: true }); }
  if (p === "/api/audit" && req.method === "GET") {
    const lim = Math.max(1, Math.min(+(url.searchParams.get("limit") ?? 50), 500)), before = url.searchParams.get("before"), act = url.searchParams.get("action");
    return send(res, 200, audit.filter((e) => (!before || e.id < +before) && (!act || e.action === act)).slice(0, lim));
  }
  if (p === "/api/backup" && req.method === "GET") {
    const secrets = url.searchParams.get("secrets") !== "0";
    const data = { app: "print-far-home", version: 1, created_at: now(), includes_secrets: secrets, settings: secrets && telegram.token ? { telegram_bot_token: telegram.token } : {}, policy,
      people: people.map(({ id, name, disabled, daily_page_limit }) => ({ id, name, disabled, daily_page_limit })), invites: invites.filter((x) => !x.revoked), agents: agents.map((a) => ({ id: a.id, name: a.name, token_sha256: "x".repeat(64) })), telegram_links: [...tgLinked].map((id) => ({ chat_id: 1, person_id: id })) };
    res.writeHead(200, { "content-type": "application/json", "content-disposition": `attachment; filename="pfh-backup-${new Date().toISOString().slice(0, 10)}.json"` });
    return res.end(JSON.stringify(data, null, 1));
  }
  if (p === "/api/backup/restore" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (d.confirm !== true) return send(res, 400, { detail: "Cần xác nhận khôi phục (confirm: true)" });
    if (d.data?.version !== 1) return send(res, 400, { detail: "Phiên bản sao lưu không được hỗ trợ" });
    userGen++; userSessions = 0; addAudit("backup_restore", "", "demo");
    return send(res, 200, { ok: true, people: d.data.people?.length ?? 0, invites: d.data.invites?.length ?? 0, agents: d.data.agents?.length ?? 0, telegram_links: d.data.telegram_links?.length ?? 0 });
  }
  m0 = p.match(/^\/api\/people\/([^/]+)$/);
  if (m0) {
    const i = people.findIndex((x) => x.id === m0[1]);
    if (i < 0) return send(res, 404, { detail: "Không tìm thấy người dùng" });
    if (req.method === "DELETE") { people.splice(i, 1); return send(res, 200, { ok: true }); }
    if (req.method === "PATCH") {
      const d = JSON.parse((await body(req)).toString() || "{}");
      for (const k of ["name", "disabled", "daily_page_limit"]) if (k in d) people[i][k] = d[k];
      return send(res, 200, { ...people[i], pages_today: stat[people[i].id]?.[0] ?? 0, pages_30d: stat[people[i].id]?.[1] ?? 0 });
    }
  }
  m0 = p.match(/^\/api\/people\/([^/]+)\/sessions\/revoke$/);
  if (m0 && req.method === "POST") return send(res, 200, { ok: true, revoked: 2 });
  if (p === "/api/invites" && req.method === "GET") return send(res, 200, invites.filter((x) => !x.revoked));
  if (p === "/api/invites" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const name = String(d.name ?? "").trim();
    if (!name) return send(res, 400, { detail: "Tên không được để trống" });
    const inv = { id: "i" + seq++, name, person_id: d.person_id ?? null, max_uses: d.max_uses ?? 1, uses: 0, expires_at: now() + (d.expires_hours ?? 72) * 3600, created_at: now(), revoked: false };
    invites.push(inv);
    return send(res, 200, { invite: inv, url: `https://print.example.com/i/inv_${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}` });
  }
  m0 = p.match(/^\/api\/invites\/([^/]+)$/);
  if (m0 && req.method === "DELETE") { const x = invites.find((v) => v.id === m0[1]); if (!x) return send(res, 404, { detail: "Không tìm thấy link mời" }); x.revoked = true; return send(res, 200, { ok: true }); }
  if (p === "/api/dashboard") {
    const pend = jobs.filter((j) => j.status === "pending_approval").length;
    return send(res, 200, {
      printers: flat().map((x) => ({ agent_id: x.agent_id, agent_name: x.agent_name, printer_id: x.id, name: x.name, state: x.state, message: x.message, online: x.online, ...(x.driver_generic ? { driver_generic: true, driver_hint: x.driver_hint } : {}) })),
      today: { jobs: 11, pages: 87, failed: 1 }, pending_approval: pend, pending_pairing: pairing.length,
      alerts: [
        ...(agents.some((a) => !a.online) ? [{ level: "warn", text: "Máy tính \"PC nhà\" đã ngoại tuyến hơn 2 giờ", since: now() - 7200 }] : []),
        { level: "error", text: "Brother HL-L2321D báo sắp hết mực", since: now() - 1500 },
      ],
      monthly: { month: new Date().toISOString().slice(0, 7), people: [
        { name: "Minh", jobs: 21, pages: 251, color_pages: 40, mono_pages: 211 }, { name: "Lan", jobs: 14, pages: 164, color_pages: 0, mono_pages: 164 },
        { name: "Khách", jobs: 5, pages: 42, color_pages: 6, mono_pages: 36 }, { name: "Ông ngoại", jobs: 3, pages: 18, color_pages: 0, mono_pages: 18 }] },
      top_people_30d: [{ name: "Minh", pages: 251 }, { name: "Lan", pages: 164 }, { name: "Khách", pages: 42 }, { name: "Ông ngoại", pages: 18 }, { name: "Hùng (đồng nghiệp)", pages: 4 }],
    });
  }
  m0 = p.match(/^\/api\/jobs\/([^/]+)\/(approve|reject)$/);
  if (m0 && req.method === "POST") {
    const j = jobs.find((x) => x.id === m0[1]);
    if (!j || j.status !== "pending_approval") return send(res, 409, { detail: "Lệnh không còn chờ duyệt" });
    if (m0[2] === "approve") j.status = "queued";
    else { const d = JSON.parse((await body(req)).toString() || "{}"); j.status = "canceled"; j.message = "Đã bị từ chối"; if (d.reason) j.reject_reason = d.reason; }
    j.updated_at = now();
    return send(res, 200, { ok: true });
  }
  if (p === "/api/queue" && req.method === "GET") {
    const rows = flat().map((x) => {
      const mine = jobs.filter((j) => j.agent_id === x.agent_id && j.printer_id === x.id);
      const v = (j) => ({ id: j.id, filename: j.filename, person_name: j.person_name ?? "Quản trị", pages_estimate: j.pages_estimate ?? j.pages ?? 1, status: j.status, message: j.message, created_at: j.created_at, kind: j.kind, position: posOf(j) });
      return { agent_id: x.agent_id, agent_name: x.agent_name, printer_id: x.id, name: x.name, online: x.online, paused: x.paused,
        active: mine.filter((j) => ["sent", "downloading", "printing", "canceling"].includes(j.status)).map(v),
        queued: mine.filter((j) => j.status === "queued").sort((a, b) => posOf(a) - posOf(b)).map(v) };
    });
    return send(res, 200, { printers: rows });
  }
  if ((p === "/api/queue/pause" || p === "/api/queue/resume" || p === "/api/queue/cancel-all") && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (!flat().some((x) => x.agent_id === d.agent_id && x.id === d.printer_id)) return send(res, 404, { detail: "Không tìm thấy máy in" });
    if (p.endsWith("pause")) paused.add(pkey(d.agent_id, d.printer_id));
    else if (p.endsWith("resume")) paused.delete(pkey(d.agent_id, d.printer_id));
    else {
      let n = 0;
      for (const j of jobs) if (j.agent_id === d.agent_id && j.printer_id === d.printer_id && j.status === "queued") { j.status = "canceled"; j.message = "Quản trị đã hủy cả hàng chờ"; n++; }
      return send(res, 200, { ok: true, canceled: n });
    }
    return send(res, 200, { ok: true });
  }
  m0 = p.match(/^\/api\/queue\/jobs\/([^/]+)\/(reorder|move|retry)$/);
  if (m0 && req.method === "POST") {
    const j = jobs.find((x) => x.id === m0[1]);
    if (!j) return send(res, 404, { detail: "Không tìm thấy tác vụ" });
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (m0[2] === "retry") {
      if (j.status !== "failed") return send(res, 409, { detail: "Chỉ in lại được tác vụ bị lỗi" });
      if (/^s/.test(j.id)) return send(res, 410, { detail: "File đã bị xoá sau 7 ngày, không in lại được. Hãy tải file lên và in lại." });
      jobs.unshift({ ...j, id: "j" + seq++, status: "queued", message: "", created_at: now(), updated_at: now() });
      return send(res, 200, { ok: true });
    }
    if (j.status !== "queued") return send(res, 409, { detail: "Chỉ sắp xếp được tác vụ đang chờ (chưa gửi tới máy in)" });
    if (m0[2] === "move") {
      const t = flat().find((x) => x.agent_id === d.agent_id && x.id === d.printer_id);
      if (!t) return send(res, 404, { detail: "Không tìm thấy máy in" });
      if (t.agent_id !== j.agent_id && !t.online) return send(res, 409, { detail: "Máy tính đích đang ngoại tuyến" });
      if (j.options.color === "color" && t.capabilities.color === false) return send(res, 400, { detail: "Không chuyển được: Máy in này không in màu" });
      Object.assign(j, { agent_id: t.agent_id, agent_name: t.agent_name, printer_id: t.id, queue_pos: now() });
      return send(res, 200, { ok: true });
    }
    const same = jobs.filter((x) => x.agent_id === j.agent_id && x.printer_id === j.printer_id && x.status === "queued").sort((a, b) => posOf(a) - posOf(b));
    const i = same.indexOf(j);
    const k = Math.max(0, Math.min(same.length - 1, { up: i - 1, down: i + 1, top: 0, bottom: same.length - 1 }[d.direction] ?? i));
    same.splice(k, 0, same.splice(i, 1)[0]);
    same.forEach((x, n) => { x.queue_pos = n + 1; });
    return send(res, 200, { ok: true });
  }
  if (p === "/api/jobs/history" || p === "/api/jobs/history.csv") {
    const sp = url.searchParams, sts = (sp.get("status") ?? "").split(",").filter(Boolean), q = (sp.get("q") ?? "").toLowerCase();
    const from = sp.get("date_from") ? Date.parse(sp.get("date_from")) / 1000 : 0, to = sp.get("date_to") ? Date.parse(sp.get("date_to")) / 1000 + 86400 : Infinity;
    const rows = jobs.filter((j) => (!sp.get("person") || (j.person_name ?? "Quản trị") === sp.get("person")) && (!sp.get("printer") || j.printer_id === sp.get("printer"))
      && (!sts.length || sts.includes(j.status)) && (!q || j.filename.toLowerCase().includes(q)) && j.created_at >= from && j.created_at < to)
      .sort((a, b) => b.created_at - a.created_at);
    if (p.endsWith(".csv")) {
      res.writeHead(200, { "content-type": "text/csv; charset=utf-8", "content-disposition": 'attachment; filename="lich-su-in.csv"' });
      return res.end("\ufeffThời gian,Người in,Tên file,Trạng thái\r\n" + rows.map((j) => [new Date(j.created_at * 1000).toISOString(), j.person_name ?? "Quản trị", j.filename, j.status].join(",")).join("\r\n"));
    }
    const size = Math.max(1, Math.min(200, +(sp.get("page_size") ?? 50))), page = Math.max(1, +(sp.get("page") ?? 1));
    return send(res, 200, { items: rows.slice((page - 1) * size, page * size).map(({ owner: o, ...j }) => ({ ...j, mine: o === owner })), total: rows.length, page, page_size: size, pages: Math.max(1, Math.ceil(rows.length / size)) });
  }
  if (p === "/api/uploads/url" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const u = String(d.url ?? "");
    if (!/^https?:\/\//i.test(u)) return send(res, 400, { detail: "Link phải bắt đầu bằng http:// hoặc https://" });
    await new Promise((r) => setTimeout(r, /slow/.test(u) ? 5000 : 1500));
    if (/private/.test(u)) return send(res, 422, { detail: "File Google chưa chia sẻ công khai. Mở file → Chia sẻ → 'Bất kỳ ai có đường liên kết' rồi thử lại." });
    if (/zalo|zdn/.test(u)) return send(res, 410, { detail: "Link Zalo/Messenger đã hết hạn. Hãy dùng nút Chia sẻ → 'In với Print Far Home'." });
    if (/page|html/.test(u)) return send(res, 422, { detail: "Link này là trang web, không phải file. Hãy dùng link tải trực tiếp." });
    if (/local|127\.0|192\.168/.test(u)) return send(res, 400, { detail: "Link trỏ tới địa chỉ nội bộ, không được phép" });
    const tail = decodeURIComponent(new URL(u).pathname.split("/").filter(Boolean).pop() ?? "");
    const fn = /\.[a-z0-9]{2,4}$/i.test(tail) ? tail : "tai-ve.pdf";
    return send(res, 200, { upload: mkUpload(fn, 180000 + u.length * 37) });
  }
  if (p === "/api/agents" && req.method === "GET") return send(res, 200, agents);
  if (p === "/api/agents/install-targets") return send(res, 200, {
    tailscale: { available: true, url: "http://100.101.1.1:8080", reason: "" },
    public: { available: false, url: "", reason: "Chưa đặt PUBLIC_URL (vd: https://print.example.com) trong .env" } });
  if (p === "/api/agents" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString());
    const a = { id: "a" + seq++, name: d.name, hostname: "", os: "", version: "", online: false, last_seen: null, created_at: now(), printers: [] };
    agents.push(a);
    const via = d.via === "public" ? "public" : "tailscale";
    return send(res, 200, { agent: a, via, server_url: "http://100.101.1.1:8080", token: "tok_" + Math.random().toString(36).slice(2), install: {
      linux: "curl -fsSL http://localhost:8000/install.sh | sudo bash -s -- --token TOKEN", docker: "docker run -d --net host -e PFH_TOKEN=TOKEN pfh-agent", windows: "iwr http://localhost:8000/install.ps1 | iex" } });
  }
  if (p === "/api/agents/pairing" && req.method === "GET") {
    const t = now();
    for (let i = pairing.length - 1; i >= 0; i--) if (pairing[i].expires_at <= t) pairing.splice(i, 1);
    return send(res, 200, { open_until: pairOpenUntil > t ? pairOpenUntil : null, requests: pairing.map(({ code, ...r }) => r) });
  }
  if (p === "/api/agents/pairing/open" && req.method === "POST") return send(res, 200, { open_until: openPair() });
  if (p === "/api/agents/pairing/close" && req.method === "POST") { pairOpenUntil = 0; return send(res, 200, { open_until: null }); }
  if (p === "/api/agents/pair/lookup" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const c = String(d.code ?? "").replace(/[\s\-_]/g, "").toUpperCase();
    const r = pairing.find((x) => x.code === c);
    if (!r) return send(res, 404, { detail: "Mã không đúng hoặc đã hết hạn" });
    const { code, ...pub } = r;
    const ex = agents.find((a) => a.hostname && a.hostname.toLowerCase() === r.hostname.toLowerCase());
    const network = r.ip.startsWith("100.") ? "tailnet" : r.ip.startsWith("127.") ? "loopback" : /^(10|192\.168|172\.(1[6-9]|2\d|3[01]))\./.test(r.ip) ? "lan" : "public";
    return send(res, 200, { ...pub, network, existing_agent: ex ? { id: ex.id, name: ex.name } : null });
  }
  if (p === "/api/agents/pair/approve" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const c = String(d.code ?? "").replace(/[\s\-_]/g, "").toUpperCase();
    const i = pairing.findIndex((r) => r.code === c && r.pair_id === d.pair_id);
    if (i < 0) return send(res, 404, { detail: "Mã không đúng hoặc đã hết hạn" });
    const [r] = pairing.splice(i, 1);
    const old = d.replace_agent_id && agents.find((a) => a.id === d.replace_agent_id);
    if (old) { Object.assign(old, { hostname: r.hostname, os: r.os, version: r.version }); return send(res, 200, { agent: old }); }
    const a = { id: "a" + seq++, name: (d.name ?? "").trim() || r.hostname, hostname: r.hostname, os: r.os, version: r.version, online: false, last_seen: null, created_at: now(), printers: [] };
    agents.push(a);
    return send(res, 200, { agent: a });
  }
  let m = p.match(/^\/api\/agents\/pairing\/([^/]+)$/);
  if (m && req.method === "DELETE") {
    const i = pairing.findIndex((r) => r.pair_id === m[1]);
    if (i >= 0) pairing.splice(i, 1);
    return send(res, 200, { ok: true });
  }
  if (p === "/api/agents/pair-command") {
    const open_until = openPair();
    const via = new URL(req.url, "http://x").searchParams.get("via") === "public" ? "public" : "tailscale";
    const u = via === "public" ? "https://print.example.com" : "http://100.101.1.1:8080";
    const allow = "";
    return send(res, 200, { via, server_url: u, open_until, install: {
      linux: `curl -fsSL ${u}/agent/install.sh | sudo${allow} PFH_SERVER=${u} PFH_SHA256=0123abcd sh`,
      windows: `$env:PFH_SERVER='${u}'; $env:PFH_SHA256='0123abcd'; irm ${u}/agent/install.ps1 | iex` },
      repair: { linux: "sudo pfh-agent pair", macos: "~/.pfh-agent/venv/bin/pfh-agent pair", windows: "pfh-agent pair" } });
  }
  m = p.match(/^\/api\/agents\/(.+)$/);
  if (m && req.method === "DELETE") {
    if (m[1] === "local") return send(res, 400, { detail: "Không thể xóa máy chủ nội bộ" });
    const i = agents.findIndex((a) => a.id === m[1]);
    if (i >= 0) agents.splice(i, 1);
    return send(res, 200, { ok: true });
  }
  // --- v8 scanning: one fake scanner on the "local" agent; scans go pending (1 s) -> scanning (3 s) -> done
  if (p === "/api/scanners" && req.method === "GET") {
    const ok = role === "admin" || (personOf(req) ? policy.allow_scan : policy.guest_allow_scan);
    return send(res, 200, { allowed: ok, scanners: ok ? [{ agent_id: "local", agent_name: "Máy chủ (USB)", online: true, id: "brother4:bus1;dev1", name: "Brother DCP-L2550DW",
      sources: ["Flatbed", "ADF"], resolutions: [150, 300, 600], modes: ["Color", "Gray", "Lineart"] }] : [] });
  }
  const scanView = ({ owner: _o, born, ...x }) => {
    const age = now() - born;
    if (x.fail && age > 3) { x.state = "failed"; x.error = x.fail; } else if (age > 4) { x.state = "done"; x.ready = true; x.size = 183000; } else if (age > 1) x.state = "scanning"; else x.state = "pending";
    return x;
  };
  if (p === "/api/scans" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    if (scans.some((x) => x.owner === owner && scanView({ ...x }).state !== "done" && scanView({ ...x }).state !== "failed")) return send(res, 409, { detail: "Máy quét đang bận" });
    const o = { resolution: 300, mode: "Color", source: "Flatbed", format: "pdf", ...(d.options ?? {}) };
    const sc = { id: "sc" + seq++, agent_id: d.agent_id, scanner: d.scanner, scanner_name: "Brother DCP-L2550DW", state: "pending", error: "", options: o, format: o.format,
      mime: o.format === "pdf" ? "application/pdf" : "image/jpeg", size: 0, created_at: now(), updated_at: now(), ready: false, owner, born: now(),
      fail: o.source === "ADF" ? "Khay giấy tự động (ADF) đang trống" : "" };
    scans.unshift(sc);
    return send(res, 200, { scan: scanView({ ...sc }) });
  }
  if (p === "/api/scans" && req.method === "GET") return send(res, 200, scans.filter((x) => x.owner === owner).map((x) => scanView({ ...x })));
  m = p.match(/^\/api\/scans\/([^/]+)(\/(file|preview|print))?$/);
  if (m) {
    const sc = scans.find((x) => x.id === m[1] && x.owner === owner);
    if (!sc) return send(res, 404, { detail: "Không tìm thấy bản quét (có thể đã hết hạn)" });
    const v = scanView({ ...sc });
    if (!m[2] && req.method === "GET") return send(res, 200, { scan: v });
    if (!m[2] && req.method === "DELETE") { scans.splice(scans.indexOf(sc), 1); return send(res, 200, { ok: true }); }
    if (!v.ready) return send(res, 404, { detail: "Bản quét chưa sẵn sàng" });
    if (m[3] === "print" && req.method === "POST") return send(res, 200, { upload: mkUpload("Quet-" + sc.id + (sc.format === "pdf" ? ".pdf" : ".jpg"), 183000) });
    if (m[3] === "preview") { res.writeHead(200, { "content-type": "image/png", "cache-control": "no-store" }); return res.end(png(300, 424, 7)); }
    if (m[3] === "file") { res.writeHead(200, { "content-type": sc.mime, "content-disposition": `attachment; filename="Quet.${sc.format === "pdf" ? "pdf" : "jpg"}"`, "cache-control": "no-store" }); return res.end(png(300, 424, 7)); }
  }
  if (p === "/api/printers" && req.method === "GET") return send(res, 200, role === "admin" ? flat() : flat().map(userView));
  const pub = ({ owner: o, ...j }) => ({ ...j, mine: o === owner });
  const mkjob = (kind, filename, size, agent_id, printer_id, options) => {
    const a = agents.find((x) => x.id === agent_id);
    const j = { id: "j" + seq++, kind, filename, size, agent_id, agent_name: a?.name ?? "", printer_id, options, status: "queued", message: "", created_at: now(), updated_at: now(), owner };
    jobs.unshift(j); return j;
  };
  if (p === "/api/printers/test") {
    const d = JSON.parse((await body(req)).toString());
    const tj = mkjob("test", "test", 0, d.agent_id, d.printer_id, {});
    // Demo: a test print on the generic-driver printer fails the way the real Windows agent reports it.
    if (d.printer_id === "Brother DCP") setTimeout(() => { tj.status = "failed"; tj.updated_at = now(); tj.message = "SumatraPDF không gửi được trang nào vào hàng đợi in của Windows — kiểm tra driver máy in (Chẩn đoán) hoặc in thử từ Windows"; }, 800);
    return send(res, 200, { job: pub(tj) });
  }
  // Antivirus (clamd) demo: admin status, and uploads named *eicar*/*virus* are "infected", *.exe/.bat/... are runnable files.
  if (p === "/api/settings/antivirus" && req.method === "GET") return send(res, 200, process.env.MOCK_AV === "off"
    ? { mode: "off", enabled: false, host: "", ok: null, version: "", signatures: null, db_date: "", error: "" }
    : { mode: "required", enabled: true, host: "clamav:3310", ok: true, version: "ClamAV 1.4.1", signatures: 27500, db_date: "Mon Dec 29 07:25:18 2026", error: "" });
  if (p === "/api/uploads" && req.method === "POST") {
    const buf = await body(req);
    const txt = buf.toString("latin1");
    const fn = Buffer.from((txt.match(/filename="([^"]*)"/) ?? [])[1] ?? "file", "latin1").toString("utf8");
    if (/eicar|virus/i.test(fn)) return send(res, 422, { detail: "File bị chặn vì có mã độc (Win.Test.EICAR_HDB-1). Không in file này." });
    if (/\.(exe|scr|bat|cmd|ps1|vbs|jse?|hta|jar|apk|msi|lnk|iso|com|dll)$/i.test(fn)) return send(res, 422, { detail: "File chạy được (exe, script…) không được phép in." });
    if (/noscan/i.test(fn)) return send(res, 503, { detail: "Chưa quét virus được, thử lại sau ít phút." });
    const single = /name="single_page_sheets"\r\n\r\ntrue/.test(txt);
    await new Promise((r) => setTimeout(r, 800));
    const up = mkUpload(fn, buf.length);
    if (/\.(zip|rar|7z)$/i.test(fn)) {  // archive: first file + the rest, like the real hub
      const first = mkUpload("Bai-tap-1.pdf", 2048);
      first.archive = { name: fn, added: 3, skipped: [{ name: "a.exe", reason: "không in được" }, { name: "b.dll", reason: "không in được" }],
        skipped_total: 2, uploads: [mkUpload("Bai-tap-2.pdf", 2048), mkUpload("Bai-tap-3.pdf", 2048)] };
      return send(res, 200, { upload: first });
    }
    const fext = fn.slice(fn.lastIndexOf(".")).toLowerCase();
    if ([".xls", ".xlsx", ".ods", ".csv"].includes(fext)) {
      up.office = { kind: "spreadsheet", scaling: "original", has_drawings: true, note: "", selected: ["Doanh thu", "Chi phí"],
        sheets: [{ name: "Doanh thu", rows: 120, cols: 14, hidden: false, empty: false }, { name: "Chi phí", rows: 48, cols: 6, hidden: false, empty: false },
          { name: "Nháp", rows: 5, cols: 3, hidden: true, empty: false }, { name: "Sheet3", rows: 0, cols: 0, hidden: false, empty: true }] };
      up.pages = 4;
    } else if ([".ppt", ".pptx", ".odp"].includes(fext)) up.office = { kind: "presentation" };
    else if (up.source_type === "office") up.office = { kind: "document" };
    return send(res, 200, { upload: up });
  }
  m = p.match(/^\/api\/uploads\/([^/]+)(\/.*)?$/);
  if (m) {
    const up = upOf(m[1]);
    if (!up) return send(res, 404, { detail: "Không tìm thấy tệp" });
    if (!m[2] && req.method === "GET") return send(res, 200, { upload: up });
    if (!m[2] && req.method === "DELETE") { uploads.delete(up.id); return send(res, 200, { ok: true }); }
    if (m[2] === "/office" && req.method === "POST") {
      const d = JSON.parse((await body(req)).toString());
      if (!up.office || up.office.kind !== "spreadsheet") return send(res, 400, { detail: "File này không có tuỳ chọn sheet" });
      const sel = up.office.sheets.map((s) => s.name).filter((n) => (d.sheets ?? []).includes(n));
      if (!sel.length) return send(res, 400, { detail: "Chọn ít nhất một sheet hợp lệ để in" });
      await new Promise((r) => setTimeout(r, 700));
      up.office.selected = sel; up.office.scaling = d.scaling;
      up.pages = (d.scaling === "one_page" ? 1 : d.scaling === "actual" ? 3 : 2) * sel.length;
      return send(res, 200, { upload: up });
    }
    if (m[2] === "/pdf") { res.writeHead(200, { "content-type": "text/plain; charset=utf-8" }); return res.end("Mock PDF cho " + up.filename); }
    const pm = (m[2] ?? "").match(/^\/pages\/(\d+)\.png$/);
    if (pm) {
      const n = +pm[1];
      if (n < 1 || n > up.pages) return send(res, 404, { detail: "Không có trang này" });
      const w = Math.min(1200, Math.max(80, +(url.searchParams.get("w") ?? 320)));
      const land = up.first_page_orientation === "landscape";
      const W = Math.min(w, 200), H = Math.round(land ? W * 0.7 : W * 1.41);
      res.writeHead(200, { "content-type": "image/png", "cache-control": "max-age=3600" });
      return res.end(png(W, H, n));
    }
  }
  m = p.match(/^\/api\/agents\/([^/]+)\/diagnose$/);
  if (m && req.method === "POST") {
    const a = agents.find((x) => x.id === m[1]);
    if (!a?.online) return send(res, 409, { detail: "Máy tính đang offline" });
    await new Promise((r) => setTimeout(r, 2000));
    const r = sample();
    if (a.id !== "local") delete r.hub_checks;
    return send(res, 200, { report: r });
  }
  if (p === "/api/jobs" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    const up = upOf(d.upload_id);
    if (!up) return send(res, 404, { detail: "Tệp tải lên không còn tồn tại" });
    const o = d.options ?? {};
    if (o.duplex && o.duplex !== "one-sided" && flat().find((x) => x.agent_id === d.agent_id && x.id === d.printer_id)?.capabilities.duplex === false)
      return send(res, 400, { detail: "Máy in này không hỗ trợ in 2 mặt" });
    if (role === "user") {
      if (policy.force_monochrome) o.color = "monochrome";
      if ((o.copies ?? 1) > policy.max_copies) return send(res, 400, { detail: `Tối đa ${policy.max_copies} bản mỗi lệnh` });
    }
    const est = Math.ceil(up.pages / (o.pages_per_sheet ?? 1)) * (o.copies ?? 1);
    if (role === "user" && policy.max_pages_per_job && est > policy.max_pages_per_job) return send(res, 400, { detail: `Lệnh in vượt ${policy.max_pages_per_job} trang cho phép` });
    const j = mkjob("file", up.filename, up.size, d.agent_id, d.printer_id, o);
    j.pages = up.pages; j.pages_estimate = est;
    j.person_name = role === "user" ? (personOf(req)?.name ?? "Khách") : null;
    if (role === "user" && policy.approval_over_pages && est > policy.approval_over_pages) j.status = "pending_approval";
    if (role === "user") { const k = personOf(req)?.id ?? "guest"; stat[k] = [(stat[k]?.[0] ?? 0) + est, (stat[k]?.[1] ?? 0) + est]; }
    return send(res, 200, { job: pub(j) });
  }
  if (p === "/api/jobs" && req.method === "GET") return send(res, 200, jobs.filter((j) => (role === "admin" || j.owner === "user") && (!url.searchParams.get("status") || j.status === url.searchParams.get("status"))).slice(0, +(url.searchParams.get("limit") ?? 50)).map(({ owner: o, ...j }) => ({ ...j, mine: o === owner, ...(j.status === "queued" && (role === "admin" || o === "user") ? { queue_position: posOf(j), printer_paused: paused.has(pkey(j.agent_id, j.printer_id)) } : {}) })));
  m = p.match(/^\/api\/jobs\/(.+)$/);
  if (m && req.method === "DELETE") { const j = jobs.find((x) => x.id === m[1] && (role === "admin" || x.owner === "user")); if (!j) return send(res, 404, { detail: "Không tìm thấy" }); if (j) { j.status = "canceled"; j.updated_at = now(); } return send(res, 200, { ok: true }); }
  send(res, 404, { detail: "Không tìm thấy" });
};
http.createServer(handler("admin")).listen(PORT, "127.0.0.1", () => console.log(`mock ADMIN channel on http://127.0.0.1:${PORT} (password: demo)`));
http.createServer(handler("print")).listen(PRINT_PORT, "127.0.0.1", () => console.log(`mock PRINT channel on http://127.0.0.1:${PRINT_PORT} (share password: ${sharePw || "disabled"})`));
