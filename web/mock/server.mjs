// Tiny mock hub implementing docs/CONTRACT.md for UI development. No deps.
// Usage: node mock/server.mjs  (default port 8000, set PORT=…, password "demo")
import http from "node:http";
import zlib from "node:zlib";

const PORT = +(process.env.PORT ?? 8000);
const now = () => Math.floor(Date.now() / 1000);
const printer = (agent, over) => ({
  agent_id: agent.id, agent_name: agent.name, online: agent.online, id: "Brother_HL", name: "Brother HL-L2321D",
  model: "Brother HL-L2321D series", uri: "usb://Brother/HL-L2321D", state: "idle", message: "", is_brother: true,
  connection: "usb", is_default: true,
  capabilities: { duplex: true, color: false, media: ["A4", "A5", "B5", "Letter", "Legal"], trays: [{ id: "Tray1", name: "Khay 1" }, { id: "Manual", name: "Khay tay" }], quality: ["draft", "normal", "high"] }, ...over,
});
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
const jobs = [];
let seq = 1;
const send = (res, code, body) => { res.writeHead(code, { "content-type": "application/json" }); res.end(JSON.stringify(body)); };
const body = (req) => new Promise((r) => { const c = []; req.on("data", (d) => c.push(d)); req.on("end", () => r(Buffer.concat(c))); });
const authed = (req) => /pfh_session=ok/.test(req.headers.cookie ?? "");
const flat = () => agents.flatMap((a) => a.printers.map((p) => ({ ...p, online: a.online })));

setInterval(() => {
  for (const j of jobs) {
    const next = { queued: "sent", sent: "downloading", downloading: "printing", printing: "completed" }[j.status];
    const a = agents.find((x) => x.id === j.agent_id);
    if (next && a?.online) { j.status = next; j.updated_at = now(); }
  }
}, 3000);

http.createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  const p = url.pathname;
  if (p === "/healthz") return send(res, 200, { ok: true });
  if (p === "/api/login" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString() || "{}");
    await new Promise((r) => setTimeout(r, 500));
    if (d.password !== "demo") return send(res, 401, { detail: "Sai mật khẩu" });
    res.setHeader("set-cookie", "pfh_session=ok; HttpOnly; SameSite=Strict; Path=/");
    return send(res, 200, { ok: true });
  }
  if (p === "/api/logout") { res.setHeader("set-cookie", "pfh_session=; Max-Age=0; Path=/"); return send(res, 200, { ok: true }); }
  if (!p.startsWith("/api/")) return send(res, 404, { detail: "Không tìm thấy" });
  if (!authed(req)) return send(res, 401, { detail: "Chưa đăng nhập" });
  if (p === "/api/me") return send(res, 200, { ok: true, max_upload_mb: 50, office_supported: true, extensions: [".pdf", ".png", ".jpg", ".jpeg", ".txt", ".docx"] });
  if (p === "/api/agents" && req.method === "GET") return send(res, 200, agents);
  if (p === "/api/agents" && req.method === "POST") {
    const d = JSON.parse((await body(req)).toString());
    const a = { id: "a" + seq++, name: d.name, hostname: "", os: "", version: "", online: false, last_seen: null, created_at: now(), printers: [] };
    agents.push(a);
    return send(res, 200, { agent: a, token: "tok_" + Math.random().toString(36).slice(2), install: {
      linux: "curl -fsSL http://localhost:8000/install.sh | sudo bash -s -- --token TOKEN", docker: "docker run -d --net host -e PFH_TOKEN=TOKEN pfh-agent", windows: "iwr http://localhost:8000/install.ps1 | iex" } });
  }
  let m = p.match(/^\/api\/agents\/(.+)$/);
  if (m && req.method === "DELETE") {
    if (m[1] === "local") return send(res, 400, { detail: "Không thể xóa máy chủ nội bộ" });
    const i = agents.findIndex((a) => a.id === m[1]);
    if (i >= 0) agents.splice(i, 1);
    return send(res, 200, { ok: true });
  }
  if (p === "/api/printers" && req.method === "GET") return send(res, 200, flat());
  const mkjob = (kind, filename, size, agent_id, printer_id, options) => {
    const a = agents.find((x) => x.id === agent_id);
    const j = { id: "j" + seq++, kind, filename, size, agent_id, agent_name: a?.name ?? "", printer_id, options, status: "queued", message: "", created_at: now(), updated_at: now() };
    jobs.unshift(j); return j;
  };
  if (p === "/api/printers/test") {
    const d = JSON.parse((await body(req)).toString());
    return send(res, 200, { job: mkjob("test", "test", 0, d.agent_id, d.printer_id, {}) });
  }
  if (p === "/api/uploads" && req.method === "POST") {
    const buf = await body(req);
    const txt = buf.toString("latin1");
    const fn = Buffer.from((txt.match(/filename="([^"]*)"/) ?? [])[1] ?? "file", "latin1").toString("utf8");
    const single = /name="single_page_sheets"\r\n\r\ntrue/.test(txt);
    await new Promise((r) => setTimeout(r, 800));
    const ext = fn.slice(fn.lastIndexOf(".")).toLowerCase();
    const st = ext === ".pdf" ? "pdf" : [".png", ".jpg", ".jpeg"].includes(ext) ? "image" : ext === ".txt" ? "text" : "office";
    const pages = st === "image" ? 1 : st === "text" ? 2 : [".xls", ".xlsx"].includes(ext) ? (single ? 3 : 8) : 3 + (buf.length % 9);
    const up = { id: "u" + seq++, filename: fn, size: buf.length, source_type: st, pages, first_page_orientation: single || st === "image" ? "landscape" : "portrait", created_at: now(), expires_at: now() + 86400 };
    uploads.set(up.id, up);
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
    return send(res, 200, { job: j });
  }
  if (p === "/api/jobs" && req.method === "GET") return send(res, 200, jobs.slice(0, +(url.searchParams.get("limit") ?? 50)));
  m = p.match(/^\/api\/jobs\/(.+)$/);
  if (m && req.method === "DELETE") { const j = jobs.find((x) => x.id === m[1]); if (j) { j.status = "canceled"; j.updated_at = now(); } return send(res, 200, { ok: true }); }
  send(res, 404, { detail: "Không tìm thấy" });
}).listen(PORT, "127.0.0.1", () => console.log(`mock hub on http://127.0.0.1:${PORT} (password: demo)`));
