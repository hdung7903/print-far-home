# Print Far Home — shared contract (source of truth for server / agent / web)

## Architecture
```
 Browser (web/, React)  --cookie-->  Hub (server/, FastAPI, port 8000, SQLite in $DATA_DIR)
                                        ^  WebSocket /api/agent/ws  (agent dials OUT, Bearer token)
                                        |
        Agent (agent/, Python) on any machine with a Brother printer plugged in:
          - Linux/macOS: CUPS (lpinfo/lpadmin/lp), auto-creates queues for USB Brother printers
          - Windows: win32print + SumatraPDF
        The hub Docker image also runs a *local agent* (CUPS inside container, USB passed through).
```
The hub converts EVERY upload to PDF (LibreOffice for office/txt, Pillow for images) so agents only ever print PDF.

## Directory ownership
- `server/` — hub. Python package `server/app/` (`server/app/main.py` exposes `app`). Run: `uvicorn app.main:app` from `server/`.
- `agent/` — agent. Python package `agent/pfh_agent/`, run `python -m pfh_agent`.
- `web/` — Vite + React + TS + Tailwind. `npm run build` -> `web/dist/`. Hub serves `$WEB_DIST` (default `/srv/web/dist`) at `/` with SPA fallback.
- Root `Dockerfile`, `docker-compose.yml`, `README.md` — integrator (not workers).

## Hub env vars
APP_PASSWORD, SECRET_KEY, COOKIE_SECURE, MAX_UPLOAD_MB (50), SESSION_HOURS (720), DATA_DIR (/data),
WEB_DIST (/srv/web/dist), LOCAL_AGENT_TOKEN (if set, hub ensures an agent row id="local", name="Máy chủ (USB)" with this token),
PUBLIC_URL (optional, used in install commands shown in UI; else derived from request).
Admin channel / share password env vars (ADMIN_PORT, ADMIN_HOST, ADMIN_NETWORKS, TAILNET_BIND, SHARE_PASSWORD) and the
two-channel auth model (admin cookie `pfh_admin`, print cookie `pfh_session`, per-endpoint permissions) are defined in CONTRACT-v3.md, which supersedes the single-cookie description below.

## Web API (cookie `pfh_session`, all JSON unless noted; errors -> `{"detail": "<Vietnamese message>"}`)
- `POST /api/login {password}` -> `{ok}` (sets httponly samesite=strict cookie). Wrong -> 401 after ~1.5s delay. 10 failures / 10 min from one public client IP -> that IP gets 429 for a flat 5 min (no escalation). Private/loopback/link-local peers (usually a shared proxy) are never locked, only delayed +2 s per failure beyond 10. A global cap of 300 failures / 10 min only adds +3 s to failed attempts; a correct password always succeeds. Existing sessions are unaffected.
- `POST /api/logout` -> `{ok}`
- `GET /api/me` -> `{ok, max_upload_mb, office_supported, extensions: [".pdf", ...]}` (401 if not logged in)
- `GET /api/agents` -> `Agent[]`
- `POST /api/agents {name}` -> `{agent: Agent, token: "<shown once>", install: {linux, docker, windows}}` (install = ready-to-copy shell commands strings)
- `DELETE /api/agents/{agent_id}` -> `{ok}` (cannot delete "local" -> 400)
- `GET /api/printers` -> `Printer[]` (flattened from all agents, offline agents included with online=false)
- `POST /api/printers/test {agent_id, printer_id}` -> `{job: Job}`
- `POST /api/jobs` multipart: `file`, `agent_id`, `printer_id`, `copies`(int 1-99), `duplex`(one-sided|two-sided-long-edge|two-sided-short-edge), `color`(auto|monochrome|color), `page_ranges`(""|"1-3,5"), `media`(A4|A5|B5|Letter|Legal), `orientation`(auto|portrait|landscape), `fit_to_page`("true"/"false"), `pages_per_sheet`(1|2|4|6|9) -> `{job: Job}`
- `GET /api/jobs?limit=50` -> `Job[]` newest first
- `DELETE /api/jobs/{job_id}` -> `{ok}` (cancel; `queued` -> `canceled` at once; if already sent to agent -> `canceling` + hub sends `cancel`, agent's `canceled`/`failed`/`completed` status makes it terminal; hub re-sends `cancel` for `canceling` jobs when the agent reconnects after `hello`)
- Every `/api/*` HTTP request except `POST /api/login`, `POST /api/logout` and `/api/agent/*` needs a valid session cookie, checked before the body is read (401). Body cap: 64 KB, except `POST /api/jobs` (MAX_UPLOAD_MB + 1 MB) -> 413 `{"detail":"Dữ liệu gửi lên quá lớn"}`.
- `GET /healthz` -> `{ok}` (no auth)

### Types
```ts
type Agent = { id: string; name: string; hostname: string; os: string; version: string;
               online: boolean; last_seen: number | null; created_at: number; printers: Printer[] };
type Printer = { agent_id: string; agent_name: string; online: boolean;   // online = agent online
                 id: string;            // agent-local id (CUPS queue name / Windows printer name)
                 name: string; model: string; uri: string;
                 state: "idle" | "printing" | "stopped" | "no_driver" | "offline" | "unknown";
                 message: string; is_brother: boolean; connection: "usb" | "network" | "other"; is_default: boolean };
type PrintOptions = { copies: number; duplex: string; color: string; page_ranges: string; media: string;
                      orientation: string; fit_to_page: boolean; pages_per_sheet: number };
type Job = { id: string; kind: "file" | "test"; filename: string; size: number;
             agent_id: string; agent_name: string; printer_id: string; options: PrintOptions;
             status: "queued" | "sent" | "downloading" | "printing" | "canceling" | "completed" | "failed" | "canceled";
             message: string; created_at: number; updated_at: number };   // timestamps = unix seconds
```

## Agent <-> Hub protocol
Connect: `GET /api/agent/ws` (WebSocket) with header `Authorization: Bearer <token>`. Hub looks up agent by sha256(token); invalid -> close code 4401.
A newer connection for the same agent replaces the old one. Agent reconnects with backoff (1s..30s). Both sides may rely on WS ping (websockets default).

All messages are JSON text frames with a `type`.

Agent -> Hub:
- `{"type":"hello","hostname":"...","os":"linux|darwin|windows","version":"1.0.0"}` — first message.
- `{"type":"printers","printers":[AgentPrinter...]}` — after hello and whenever the list/state changes (agent polls ~5s, USB scan ~10s).
  `AgentPrinter = {id,name,model,uri,state,message,is_brother,connection,is_default}` (same as Printer minus agent_* / online).
- `{"type":"job_status","job_id":"...","status":"downloading|printing|completed|failed|canceled","message":"..."}`

Hub -> Agent:
- `{"type":"job","job_id":"...","kind":"file|test","printer_id":"...","filename":"x.pdf","download_url":"/api/agent/jobs/<job_id>/file","options":PrintOptions}`
  For kind=test, download_url is null: agent prints its own test page (CUPS testprint / generated PDF).
  Agent downloads with `GET <hub base>/api/agent/jobs/<id>/file` + `Authorization: Bearer <token>` (hub checks job belongs to that agent). Body = PDF.
- `{"type":"cancel","job_id":"..."}`

Hub delivery rules: jobs for an offline agent stay `queued`; on (re)connect after `hello`, hub sends all `queued` and `sent` jobs for that agent (agent must ignore duplicates of job_ids it already handles). Jobs in `downloading`/`printing` are re-sent with `"resume": true`: an agent still tracking them re-reports status; an agent with no in-memory record (it restarted) re-attaches to the job if its persisted spool handle (agent state file) still exists, otherwise replies `failed` and must NOT reprint. A `cancel` for a job unknown in memory: persisted handle still active -> cancel it and reply `canceled`; already finished -> reply the real final state; no handle at all -> `failed` ("cancel not confirmed, check the printer"). Status `sent` set when hub writes the job frame. Files deleted from disk when job reaches completed/failed/canceled; jobs/files older than 7 days purged.
Status never regresses (queued<sent<downloading<printing<terminal; terminal is final). Hub sweeps every 5 min (sent/downloading/printing/canceling jobs of an agent that has not reconnected since the hub started are skipped until min(15 min after hub start, 2 h after the agent's last_seen); a job that advanced since it was read is not touched): sent/downloading/printing idle >2h -> failed, queued >24h -> failed, canceling >2h -> canceled.
Agent considers a job `completed` when CUPS reports it finished (poll `lpstat -W completed`), `failed` on error/abort.

## Agent config
CLI flags / env: `--server PFH_SERVER` (e.g. https://print.example.com or http://127.0.0.1:8000), `--token PFH_TOKEN`,
`--only-brother PFH_ONLY_BROTHER` (default true: report only Brother printers), `--auto-setup PFH_AUTO_SETUP` (default true: auto-create CUPS queues for detected USB Brother devices),
`--sumatra PFH_SUMATRA` (Windows path to SumatraPDF.exe). Also reads `~/.config/pfh-agent.json` / `%APPDATA%\pfh-agent.json`.
Brother USB vendor id: 0x04f9.
