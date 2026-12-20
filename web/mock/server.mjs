// Tiny mock hub implementing docs/CONTRACT.md for UI development. No deps.
// Usage: node mock/server.mjs  (default port 8000, set PORT=…, password "demo")
import http from "node:http";

const PORT = +(process.env.PORT ?? 8000);
const now = () => Math.floor(Date.now() / 1000);
const printer = (agent, over) => ({
  agent_id: agent.id, agent_name: agent.name, online: agent.online, id: "Brother_HL", name: "Brother HL-L2321D",
  model: "Brother HL-L2321D series", uri: "usb://Brother/HL-L2321D", state: "idle", message: "", is_brother: true,
  connection: "usb", is_default: true, ...over,
});
const agents = [
  { id: "local", name: "Máy chủ (USB)", hostname: "vps-1", os: "linux", version: "1.0.0", online: true, last_seen: now(), created_at: now() - 9999, printers: [] },
  { id: "pc1", name: "PC nhà", hostname: "DESKTOP-9X", os: "windows", version: "1.0.0", online: false, last_seen: now() - 7200, created_at: now() - 5000, printers: [] },
];
agents[0].printers = [printer(agents[0], {})];
agents[1].printers = [printer(agents[1], { id: "Brother DCP", name: "Brother DCP-L2540DW", model: "DCP-L2540DW", connection: "network", is_default: false }),
  printer(agents[1], { id: "nd", name: "Brother MFC-7860", model: "MFC-7860DW", state: "no_driver", message: "Cài driver Brother", is_default: false })];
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
  if (p === "/api/jobs" && req.method === "POST") {
    const buf = await body(req);
    const txt = buf.toString("latin1");
    const f = (k) => (txt.match(new RegExp(`name="${k}"\\r\\n\\r\\n([^\\r]*)`)) ?? [])[1] ?? "";
    const fn = (txt.match(/filename="([^"]*)"/) ?? [])[1] ?? "file";
    const j = mkjob("file", fn, buf.length, f("agent_id"), f("printer_id"), { copies: +f("copies"), duplex: f("duplex"), color: f("color"), page_ranges: f("page_ranges"), media: f("media"), orientation: f("orientation"), fit_to_page: f("fit_to_page") === "true", pages_per_sheet: +f("pages_per_sheet") });
    return send(res, 200, { job: j });
  }
  if (p === "/api/jobs" && req.method === "GET") return send(res, 200, jobs.slice(0, +(url.searchParams.get("limit") ?? 50)));
  m = p.match(/^\/api\/jobs\/(.+)$/);
  if (m && req.method === "DELETE") { const j = jobs.find((x) => x.id === m[1]); if (j) { j.status = "canceled"; j.updated_at = now(); } return send(res, 200, { ok: true }); }
  send(res, 404, { detail: "Không tìm thấy" });
}).listen(PORT, "127.0.0.1", () => console.log(`mock hub on http://127.0.0.1:${PORT} (password: demo)`));
