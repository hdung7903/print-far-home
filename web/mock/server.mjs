// Tiny mock hub implementing docs/CONTRACT.md + CONTRACT-v3.md + CONTRACT-v4.md for UI development. No deps.
// v4 demo hooks:
//   - setup wizard shows for admin until POST /api/setup/done (set SETUP_DONE=1 to start finished)
//   - POST /api/uploads/url behaviours by URL text: "private" -> Google not shared (422), "zalo"/"zdn" -> expired (410),
//     "page"/"html" -> web page not file (422), "local" -> internal address (400), "slow" -> 5 s, anything else -> ok (PDF)
//   - POST /api/share (Bearer pfh_...) + GET /s/<handoff> -> 303 /#/print?upload=<id>; /s/expired -> ?share_error=expired
// Usage: node mock/server.mjs
// Two listeners share one state (like the real hub's two channels):
//   ADMIN channel  http://127.0.0.1:8000  (PORT)        admin password "demo"
//   PRINT channel  http://127.0.0.1:8001  (PRINT_PORT)  share password in-memory, starts as "share1234" (SHARE_PASSWORD=- disables)
// Vite dev proxy targets :8000 by default; for the print channel run `PFH_HUB=http://127.0.0.1:8001 npm run dev`.
import http from "node:http";
import zlib from "node:zlib";

const PORT = +(process.env.PORT ?? 8000);
const PRINT_PORT = +(process.env.PRINT_PORT ?? 8001);
let sharePw = process.env.SHARE_PASSWORD === "-" ? "" : (process.env.SHARE_PASSWORD ?? "share1234");
let setupDone = process.env.SETUP_DONE === "1";
let shortcutUrl = null;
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
agents[1].printers = [printer(agents[1], { id: "Brother DCP", name: "Brother DCP-L2540DW", model: "DCP-L2540DW", connection: "network", is_default: false, capabilities: { duplex: null, color: null, media: [], trays: [], quality: [] } }),
  printer(agents[1], { id: "nd", name: "Brother MFC-7860", model: "MFC-7860DW", state: "no_driver", message: "Cài driver Brother", is_default: false, capabilities: { duplex: false, color: false, media: [], trays: [], quality: [] } })];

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
let userSessions = 2;
let seq = 1;
for (const [o, f, st] of [["user", "bai-tap.pdf", "completed"], ["admin", "hoa-don.docx", "completed"], ["other", "cua-nguoi-khac.pdf", "failed"]])
  jobs.push({ id: "s" + seq++, kind: "file", filename: f, size: 120000, agent_id: "local", agent_name: "Máy chủ (USB)", printer_id: "Brother_HL", options: { copies: 1 }, pages: 3, status: st, message: st === "failed" ? "Hết giấy" : "", created_at: now() - 600, updated_at: now() - 500, owner: o });
const send = (res, code, body) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(body)); };
const body = (req) => new Promise((r) => { const c = []; req.on("data", (d) => c.push(d)); req.on("end", () => r(Buffer.concat(c))); });
const roleOf = (req, channel) => channel === "admin"
  ? (cookieOf(req, "pfh_admin") === "ok" ? "admin" : null)
  : (sharePw && cookieOf(req, "pfh_session") === "u" + userGen ? "user" : null);
const flat = () => agents.flatMap((a) => a.printers.map((p) => ({ ...p, online: a.online })));

setInterval(() => {
  for (const j of jobs) {
    const next = { queued: "sent", sent: "downloading", downloading: "printing", printing: "completed" }[j.status];
    const a = agents.find((x) => x.id === j.agent_id);
    if (next && a?.online) { j.status = next; j.updated_at = now(); }
  }
}, 3000);

let m0;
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
  if (p === "/api/whoami") {
    const role = roleOf(req, channel);
    return send(res, 200, { channel, authenticated: !!role, role, share_enabled: !!sharePw });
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
  if (!p.startsWith("/api/")) return send(res, 404, { detail: "Không tìm thấy" });
  const role = roleOf(req, channel);
  const owner = role === "admin" ? "admin" : "user";
  const adminOnly = /^\/api\/(agents|settings|setup)(\/|$)/.test(p) || p === "/api/printers/test";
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
  if (p === "/api/me") return send(res, 200, { ok: true, role, max_upload_mb: 50, office_supported: true, extensions: [".pdf", ".png", ".jpg", ".jpeg", ".txt", ".docx", ".xlsx", ".pptx"], shortcut_url: shortcutUrl, public_url: "https://print.example.com" });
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
  if (p === "/api/printers" && req.method === "GET") return send(res, 200, flat());
  const pub = ({ owner: o, ...j }) => ({ ...j, mine: o === owner });
  const mkjob = (kind, filename, size, agent_id, printer_id, options) => {
    const a = agents.find((x) => x.id === agent_id);
    const j = { id: "j" + seq++, kind, filename, size, agent_id, agent_name: a?.name ?? "", printer_id, options, status: "queued", message: "", created_at: now(), updated_at: now(), owner };
    jobs.unshift(j); return j;
  };
  if (p === "/api/printers/test") {
    const d = JSON.parse((await body(req)).toString());
    return send(res, 200, { job: pub(mkjob("test", "test", 0, d.agent_id, d.printer_id, {})) });
  }
  if (p === "/api/uploads" && req.method === "POST") {
    const buf = await body(req);
    const txt = buf.toString("latin1");
    const fn = Buffer.from((txt.match(/filename="([^"]*)"/) ?? [])[1] ?? "file", "latin1").toString("utf8");
    const single = /name="single_page_sheets"\r\n\r\ntrue/.test(txt);
    await new Promise((r) => setTimeout(r, 800));
    const up = mkUpload(fn, buf.length);
    if ([".xls", ".xlsx"].includes(fn.slice(fn.lastIndexOf(".")).toLowerCase())) { up.pages = single ? 3 : 8; if (single) up.first_page_orientation = "landscape"; }
    return send(res, 200, { upload: up });
  }
  m = p.match(/^\/api\/uploads\/([^/]+)(\/.*)?$/);
  if (m) {
    const up = upOf(m[1]);
    if (!up) return send(res, 404, { detail: "Không tìm thấy tệp" });
    if (!m[2] && req.method === "GET") return send(res, 200, { upload: up });
    if (!m[2] && req.method === "DELETE") { uploads.delete(up.id); return send(res, 200, { ok: true }); }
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
    const j = mkjob("file", up.filename, up.size, d.agent_id, d.printer_id, o);
    j.pages = up.pages;
    return send(res, 200, { job: pub(j) });
  }
  if (p === "/api/jobs" && req.method === "GET") return send(res, 200, jobs.filter((j) => role === "admin" || j.owner === "user").slice(0, +(url.searchParams.get("limit") ?? 50)).map(({ owner: o, ...j }) => ({ ...j, mine: o === owner })));
  m = p.match(/^\/api\/jobs\/(.+)$/);
  if (m && req.method === "DELETE") { const j = jobs.find((x) => x.id === m[1] && (role === "admin" || x.owner === "user")); if (!j) return send(res, 404, { detail: "Không tìm thấy" }); if (j) { j.status = "canceled"; j.updated_at = now(); } return send(res, 200, { ok: true }); }
  send(res, 404, { detail: "Không tìm thấy" });
};
http.createServer(handler("admin")).listen(PORT, "127.0.0.1", () => console.log(`mock ADMIN channel on http://127.0.0.1:${PORT} (password: demo)`));
http.createServer(handler("print")).listen(PRINT_PORT, "127.0.0.1", () => console.log(`mock PRINT channel on http://127.0.0.1:${PRINT_PORT} (share password: ${sharePw || "disabled"})`));
