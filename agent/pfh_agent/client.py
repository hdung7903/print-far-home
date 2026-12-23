"""Asyncio WebSocket client: talks to the hub, runs print jobs."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
import socket
import tempfile
import threading
import time
from typing import Any, Dict, Optional

import httpx
import websockets

from . import __version__, bootstrap, printerstatus, scanner, selfupdate
from .backends.base import Backend, BackendError
from .state import JobStore, default_state_path

log = logging.getLogger("pfh_agent.client")

PRINTER_POLL = 5.0
PRINTER_RESEND = 60.0
JOB_POLL = 1.0   # spooler enumeration is cheap; a finished job is reported within about a second
WAIT_PREFIX = "Đang chờ "  # Windows backend: other people's jobs ahead of ours in the spool queue
MSG_REFRESH_MIN = 10.0
URGENT_MIN = 2.0       # minimum gap between immediate (waiting enter/leave, clear) sends
WAIT_CONFIRM_POLLS = 2  # consecutive polls with others ahead before the waiting message is shown
STATUS_POLL = 60.0
STATUS_RESEND = 600.0
JOB_TIMEOUT = 30 * 60
DIAG_TIMEOUT = 50.0
BACKOFF_MIN, BACKOFF_MAX = 1.0, 30.0
BAD_TOKEN_DELAY = 60.0
TERMINAL = ("completed", "failed", "canceled")
RESTART_CANCEL_MSG = "Agent đã khởi động lại, không xác nhận được việc hủy — hãy kiểm tra máy in"
RESTART_LOST_MSG = "Agent đã khởi động lại trong lúc in — hãy kiểm tra máy in xem đã in chưa"
WS_MAJOR = int(websockets.__version__.split(".")[0])


def os_name() -> str:
    s = platform.system().lower()
    return {"windows": "windows", "darwin": "darwin"}.get(s, "linux")


def ws_url(server: str) -> str:
    base = server.rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    return base + "/api/agent/ws"


def close_code(exc: BaseException) -> Optional[int]:
    rcvd = getattr(exc, "rcvd", None)
    if rcvd is not None and getattr(rcvd, "code", None) is not None:
        return rcvd.code
    return getattr(exc, "code", None)


class JobRun:
    def __init__(self, job_id: str):
        self.job_id = job_id
        self.status = "queued"
        self.message = ""
        self.handle: Any = None
        self.canceled = False
        self.task: Optional[asyncio.Task] = None
        self.persisted: Any = None


class Agent:
    def __init__(self, cfg, backend: Backend, store: Optional[JobStore] = None):
        self.cfg = cfg
        self.backend = backend
        self.store = store if store is not None else JobStore(default_state_path())
        self.ws = None
        self.jobs: Dict[str, JobRun] = {}
        self.tmpdir = tempfile.mkdtemp(prefix="pfh-agent-")
        self._last_printers_json = ""
        self._last_printers_sent = 0.0
        self._bg: set = set()
        self._printer_ids: list = []
        self._status_sent: Dict[str, tuple] = {}
        self._status_kick: Optional[asyncio.Event] = None
        self.restart_requested = False
        self._pending_update: Optional[Dict[str, Any]] = None
        self._updating = False
        self.backoff_path = selfupdate.default_backoff_path()
        self.scanners = scanner.ScannerService()
        self._scan_runs: Dict[str, Any] = {}  # scan_id -> (scanner id, cancel Event, task)

    # ------------------------------------------------------------ connection loop
    async def run(self) -> None:
        backoff = BACKOFF_MIN
        while True:
            delay = backoff
            try:
                started = time.time()
                await self._session()
                if self.restart_requested:
                    return
                if time.time() - started > 20:
                    backoff = BACKOFF_MIN
                delay = backoff
            except asyncio.CancelledError:
                raise
            except Exception as e:
                code = close_code(e)
                status = getattr(getattr(e, "response", None), "status_code", None) or getattr(e, "status_code", None)
                if code == 4401 or status in (401, 403):
                    log.error("Token sai (Invalid token) — kiểm tra lại token; thử lại sau %ds", int(BAD_TOKEN_DELAY))
                    delay = BAD_TOKEN_DELAY
                else:
                    log.warning("Mất kết nối tới hub: %s: %s — thử lại sau %.0fs", type(e).__name__, e, delay)
                    backoff = min(backoff * 2, BACKOFF_MAX)
            finally:
                self.ws = None
            if self.restart_requested:
                return
            await asyncio.sleep(delay)

    async def _session(self) -> None:
        headers = {"Authorization": "Bearer " + self.cfg.token}
        kw = {"additional_headers": headers} if WS_MAJOR >= 14 else {"extra_headers": headers}
        url = ws_url(self.cfg.server)
        log.info("Kết nối %s ...", url)
        async with websockets.connect(url, max_size=None, **kw) as ws:
            self.ws = ws
            log.info("Đã kết nối hub")
            await self._send({"type": "hello", "hostname": socket.gethostname(),
                              "os": os_name(), "version": __version__})
            await self._after_hello()
            self._last_printers_json = ""
            poller = asyncio.ensure_future(self._printer_loop())
            self._status_sent = {}
            self._status_kick = asyncio.Event()
            status_task = asyncio.ensure_future(self._status_loop())
            scanner_task = asyncio.ensure_future(self._scanner_loop())
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except ValueError:
                        continue
                    await self._handle(msg)
            finally:
                poller.cancel()
                status_task.cancel()
                scanner_task.cancel()
        # normal close without exception: surface close code if any
        code = getattr(ws, "close_code", None)
        if code == 4401:
            raise ConnectionError("closed 4401")

    async def _send(self, msg: Dict[str, Any]) -> None:
        ws = self.ws
        if ws is None:
            return
        try:
            await ws.send(json.dumps(msg, ensure_ascii=False))
        except Exception as e:
            log.debug("send failed: %s", e)

    # ------------------------------------------------------------ printers
    async def _printer_loop(self) -> None:
        while True:
            try:
                printers = await asyncio.to_thread(self.backend.list_printers)
                js = json.dumps(printers, sort_keys=True, ensure_ascii=False)
                now = time.time()
                self._printer_ids = [str(p.get("id", "")) for p in printers if p.get("id")]
                if js != self._last_printers_json or now - self._last_printers_sent >= PRINTER_RESEND:
                    await self._send({"type": "printers", "printers": printers})
                    self._last_printers_json, self._last_printers_sent = js, now
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.error("Lỗi liệt kê máy in: %s", e)
            await asyncio.sleep(PRINTER_POLL)

    def status_poll(self) -> float:
        """Seconds between status reads: config `status_poll`, else the backend's own (Windows 15 s), else 60 s."""
        v = getattr(self.cfg, "status_poll", 0)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
            return float(v)
        b = getattr(self.backend, "STATUS_POLL", None)
        return float(b) if isinstance(b, (int, float)) and b > 0 else STATUS_POLL

    async def _status_loop(self) -> None:
        """Supply/state reporting: every status_poll() s and right after each job; send on change or every STATUS_RESEND s."""
        await asyncio.sleep(2.0)
        while True:
            try:
                for pid in list(self._printer_ids)[:100]:
                    st = await asyncio.to_thread(self.backend.printer_status, pid)
                    if st is None:
                        continue
                    key, now = printerstatus.comparable(st), time.time()
                    prev = self._status_sent.get(pid)
                    if prev is None or prev[0] != key or now - prev[1] >= STATUS_RESEND:
                        await self._send({"type": "printer_status", "printer": pid, "status": st})
                        self._status_sent[pid] = (key, now)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug("Lỗi đọc trạng thái máy in: %s", e)
            kick = self._status_kick
            try:
                if kick is not None:
                    await asyncio.wait_for(kick.wait(), self.status_poll())
                    kick.clear()
                    await asyncio.sleep(3.0)  # let CUPS update its marker levels after the job
                else:
                    await asyncio.sleep(self.status_poll())
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------ scanners (docs/CONTRACT-v8.md "Scanning")
    async def _scanner_loop(self) -> None:
        """Detect scanners (slow `scanimage -L`, so off the printer loop) and report on change or every 5 minutes."""
        last, sent = "", 0.0
        while True:
            try:
                wire = await asyncio.to_thread(self.scanners.refresh)
                js, now = json.dumps(wire, sort_keys=True, ensure_ascii=False), time.time()
                if js != last or now - sent >= 300:
                    await self._send({"type": "scanners", "scanners": wire})
                    last, sent = js, now
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.debug("Lỗi dò máy quét: %s", e)
            await asyncio.sleep(scanner.REFRESH_EVERY)

    async def _scan_status(self, scan_id: str, state: str, error: str = "") -> None:
        await self._send({"type": "scan_status", "scan_id": scan_id, "state": state, "error": error})

    async def _on_scan(self, msg: Dict[str, Any]) -> None:
        scan_id, sid = str(msg.get("scan_id", "")), str(msg.get("scanner", ""))
        if not scan_id or len(scan_id) > 64 or not scan_id.replace("-", "").replace("_", "").isalnum():
            return
        if scan_id in self._scan_runs:
            return
        if self.scanners.active_for(sid) or any(r[0] == sid for r in self._scan_runs.values()):
            await self._scan_status(scan_id, "failed", "Máy quét đang bận")
            return
        ev = threading.Event()
        task = asyncio.ensure_future(self._run_scan(scan_id, sid, msg.get("options"), ev))
        self._scan_runs[scan_id] = (sid, ev, task)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _run_scan(self, scan_id: str, sid: str, options: Any, ev: threading.Event) -> None:
        work = tempfile.mkdtemp(prefix="pfh-scan-")
        try:
            await self._scan_status(scan_id, "scanning")
            if sid not in self.scanners.found and not scanner.unsupported_reason():
                await asyncio.to_thread(self.scanners.refresh, True)
            path, mime = await asyncio.to_thread(self.scanners.scan, sid, options, work, ev)
            await self._upload_scan(scan_id, path, mime)
            await self._scan_status(scan_id, "done")
        except asyncio.CancelledError:
            ev.set()
            raise
        except scanner.ScanError as e:
            await self._scan_status(scan_id, "failed", str(e))
        except Exception as e:
            log.error("Quét %s lỗi: %s: %s", scan_id, type(e).__name__, e)
            await self._scan_status(scan_id, "failed", "Quét không thành công (%s)" % type(e).__name__)
        finally:
            self._scan_runs.pop(scan_id, None)
            shutil.rmtree(work, ignore_errors=True)

    async def _upload_scan(self, scan_id: str, path: str, mime: str) -> None:
        size = os.path.getsize(path)
        if size > scanner.MAX_BYTES:
            raise scanner.ScanError("Bản quét quá lớn (trên 50 MB)")
        url = self.cfg.server.rstrip("/") + "/api/agent/scans/" + scan_id

        async def body():
            with open(path, "rb") as f:
                while True:
                    chunk = await asyncio.to_thread(f.read, 65536)
                    if not chunk:
                        return
                    yield chunk
        headers = {"Authorization": "Bearer " + self.cfg.token, "Content-Type": mime, "Content-Length": str(size)}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0), follow_redirects=False) as c:
                r = await c.post(url, headers=headers, content=body())
        except httpx.HTTPError as e:
            raise scanner.ScanError("Không gửi được bản quét lên hub (%s)" % type(e).__name__)
        if r.status_code != 200:
            raise scanner.ScanError("Hub từ chối bản quét (HTTP %d)" % r.status_code)

    # ------------------------------------------------------------ messages
    async def _handle(self, msg: Dict[str, Any]) -> None:
        t = msg.get("type")
        if t == "job":
            await self._on_job(msg)
        elif t == "cancel":
            await self._on_cancel(str(msg.get("job_id", "")))
        elif t == "update":
            await self._on_update(msg)
        elif t == "scan":
            await self._on_scan(msg)
        elif t == "scan_cancel":
            run = self._scan_runs.get(str(msg.get("scan_id", "")))
            if run:
                run[1].set()
        elif t == "diagnose":
            task = asyncio.ensure_future(self._on_diagnose(str(msg.get("request_id", ""))))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)
        elif t == "logs":
            task = asyncio.ensure_future(self._on_logs(str(msg.get("request_id", "")), msg.get("lines")))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)
        else:
            log.debug("ignored message %s", t)

    async def _on_logs(self, request_id: str, lines: Any) -> None:
        """Send the redacted tail of agent.log (+ agent-console.log) read in a thread. Read-only."""
        from . import logtail
        from .app import log_file_path
        path = log_file_path()
        try:
            res = await asyncio.wait_for(
                asyncio.to_thread(logtail.read_logs, path, lines, [getattr(self.cfg, "token", "")]), 15)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            res = {"ok": False, "path": path, "text": "", "error": "Không đọc được nhật ký: %s" % type(e).__name__}
        await self._send({"type": "logs", "request_id": request_id, **res})

    async def _on_diagnose(self, request_id: str) -> None:
        """Run the read-only diagnostics in a thread (hard cap DIAG_TIMEOUT) and send the report."""
        from . import diagnostics
        try:
            report = await asyncio.wait_for(asyncio.to_thread(diagnostics.run_diagnostics, pjl_fn=getattr(self.backend, "pjl_diagnostic", None)), DIAG_TIMEOUT + 8)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("Chẩn đoán lỗi: %s: %s", type(e).__name__, e)
            report = diagnostics.error_report("Chẩn đoán gặp lỗi: %s: %s" % (type(e).__name__, e))
        await self._send({"type": "diagnostics", "request_id": request_id, "report": report})

    async def _status(self, run: JobRun, status: str, message: str = "") -> None:
        run.status, run.message = status, message
        if status in TERMINAL:
            self.store.remove(run.job_id)
        await self._send({"type": "job_status", "job_id": run.job_id, "status": status, "message": message})
        if status in TERMINAL and self._status_kick is not None:
            self._status_kick.set()
        if status in TERMINAL and self._pending_update is not None:
            self._maybe_update()

    # ------------------------------------------------------------ self-update
    async def _after_hello(self) -> None:
        """Hub reached: the pending update (if any) is healthy; report a rollback that happened while we were down."""
        bootstrap.confirm_healthy()
        note = bootstrap.take_report()
        if note:
            await self._send({"type": "update_result", "ok": False, "version": __version__, "error": note[:300]})

    def _busy(self) -> bool:
        return any(r.status not in TERMINAL for r in self.jobs.values())

    async def _on_update(self, msg: Dict[str, Any]) -> None:
        version = str(msg.get("version", ""))
        if self._updating or self.restart_requested:
            return
        if version == __version__:
            return
        try:
            selfupdate.check(self.cfg.server, version, __version__, getattr(self.cfg, "auto_update", True))
        except selfupdate.UpdateError as e:
            log.warning("Từ chối cập nhật agent %s: %s", version, e)
            await self._send({"type": "update_result", "ok": False, "version": __version__, "error": str(e)[:300]})
            return
        why = bootstrap.blocked(version)
        if why and not msg.get("force"):
            await self._send({"type": "update_result", "ok": False, "version": __version__, "error": why[:300]})
            return
        if not msg.get("force") and selfupdate.backoff_active(self.backoff_path):
            log.info("Bỏ qua cập nhật %s: vừa lỗi, thử lại sau 6 giờ", version)
            return
        self._pending_update = msg
        self._maybe_update()

    def _maybe_update(self) -> None:
        if self._busy():
            log.info("Đang in: hoãn cập nhật agent cho tới khi rảnh")
            return
        msg, self._pending_update = self._pending_update, None
        if msg is None or self._updating:
            return
        self._updating = True
        task = asyncio.ensure_future(self._do_update(msg))
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def _do_update(self, msg: Dict[str, Any]) -> None:
        version = str(msg.get("version", ""))
        try:
            log.info("Cập nhật agent %s -> %s", __version__, version)
            # msg["url"] is deliberately ignored: the URL is derived from our own configured server
            await asyncio.to_thread(selfupdate.apply, self.cfg.server, version,
                                    str(msg.get("wheel_sha256", "")), __version__,
                                    getattr(self.cfg, "auto_update", True),
                                    str(msg.get("manifest", "") or ""), str(msg.get("signature", "") or ""))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("Cập nhật agent lỗi: %s", e)
            selfupdate.record_failure(self.backoff_path)
            self._updating = False
            await self._send({"type": "update_result", "ok": False, "version": __version__, "error": str(e)[:300]})
            return
        selfupdate.clear_failure(self.backoff_path)
        if self._busy():  # a job slipped in while installing: restart anyway only once it is idle
            while self._busy():
                await asyncio.sleep(1)
        await self._send({"type": "update_result", "ok": True, "version": version, "error": ""})
        log.info("Đã cài agent %s, khởi động lại (mã %d)", version, selfupdate.RESTART_EXIT_CODE)
        self.restart_requested = True
        ws = self.ws
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def _on_job(self, msg: Dict[str, Any]) -> None:
        job_id = str(msg.get("job_id", ""))
        if not job_id:
            return
        existing = self.jobs.get(job_id)
        if existing:  # duplicate delivery: just re-report where we are
            if existing.status != "queued":
                await self._status(existing, existing.status, existing.message)
            return
        if msg.get("resume"):
            # Hub thinks we were printing this, but we have no in-memory record (agent restarted).
            # Re-attach to the persisted spool handle if we have one; otherwise never reprint.
            handle = self._stored_handle(job_id)
            if handle is None:
                await self._send({"type": "job_status", "job_id": job_id, "status": "failed",
                                  "message": RESTART_LOST_MSG})
                return
            run = JobRun(job_id)
            run.handle = handle
            self.jobs[job_id] = run
            await self._status(run, "printing", "Đang in (agent đã kết nối lại)")
            run.task = asyncio.ensure_future(self._monitor(run))
            return
        run = JobRun(job_id)
        self.jobs[job_id] = run
        if len(self.jobs) > 500:  # trim old finished entries
            for k in [k for k, v in self.jobs.items() if v.status in ("completed", "failed", "canceled")][:250]:
                self.jobs.pop(k, None)
        run.task = asyncio.ensure_future(self._run_job(run, msg))

    async def _on_cancel(self, job_id: str) -> None:
        run = self.jobs.get(job_id)
        if run is None:
            await self._cancel_unknown(job_id)
            return
        if run.status in ("completed", "failed", "canceled"):
            await self._status(run, run.status, run.message)
            return
        run.canceled = True
        if run.handle is not None:
            try:
                await asyncio.to_thread(self.backend.cancel, run.handle)
            except Exception as e:
                log.warning("cancel failed: %s", e)

    def _stored_handle(self, job_id: str) -> Any:
        rec = self.store.get(job_id)
        if rec is None:
            return None
        try:
            return self.backend.import_handle(rec)
        except Exception as e:
            log.warning("state của job %s không dùng được: %s", job_id, e)
            return None

    async def _cancel_unknown(self, job_id: str) -> None:
        """Cancel for a job we have no in-memory record of (agent restarted)."""
        async def reply(status: str, message: str) -> None:
            self.store.remove(job_id)
            await self._send({"type": "job_status", "job_id": job_id, "status": status, "message": message})

        handle = self._stored_handle(job_id)
        if handle is None:
            await reply("failed", RESTART_CANCEL_MSG)
            return
        try:
            state = await asyncio.to_thread(self.backend.job_state, handle)
            if state == "printing":
                await asyncio.to_thread(self.backend.cancel, handle)
                await reply("canceled", "Đã hủy")
            elif state == "completed":
                await reply("completed", "Đã in xong")
            else:
                m = await asyncio.to_thread(self.backend.job_message, handle)
                await reply("failed", m or "In thất bại")
        except Exception as e:
            log.warning("cancel job %s sau khi khởi động lại lỗi: %s", job_id, e)
            await reply("failed", RESTART_CANCEL_MSG)

    # ------------------------------------------------------------ job execution
    async def _download(self, url: str, dest: str) -> None:
        full = url if url.startswith("http") else self.cfg.server.rstrip("/") + url
        headers = {"Authorization": "Bearer " + self.cfg.token}
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0), follow_redirects=True) as c:
            async with c.stream("GET", full, headers=headers) as r:
                if r.status_code != 200:
                    raise BackendError("Tải file lỗi: HTTP %d" % r.status_code)
                with open(dest, "wb") as f:
                    async for chunk in r.aiter_bytes(65536):
                        f.write(chunk)

    async def _run_job(self, run: JobRun, msg: Dict[str, Any]) -> None:
        path = None
        try:
            printer_id = str(msg.get("printer_id", ""))
            kind = msg.get("kind", "file")
            title = msg.get("filename") or "upload.pdf"
            log.info("Job %s (%s) -> %s", run.job_id, kind, printer_id)
            pre = ""
            try:   # sequential and capped (~2 s): returns before anything is submitted to the printer
                pre = await asyncio.to_thread(self.backend.preflight, printer_id) or ""
            except Exception as e:
                log.debug("Preflight %s: %s", printer_id, e)
            if kind == "test":
                await self._status(run, "printing", pre or "Đang in trang in thử")
                run.handle = await asyncio.to_thread(self.backend.print_test_page, printer_id)
                self._persist(run)
            else:
                await self._status(run, "downloading", "Đang tải file")
                url = msg.get("download_url")
                if not url:
                    raise BackendError("Thiếu download_url")
                path = os.path.join(self.tmpdir, "%s.pdf" % "".join(c for c in run.job_id if c.isalnum() or c in "-_"))
                await self._download(url, path)
                if run.canceled:
                    await self._status(run, "canceled", "Đã hủy")
                    return
                await self._status(run, "printing", pre or "Đang gửi tới máy in")
                run.handle = await asyncio.to_thread(
                    self.backend.print_pdf, printer_id, path, msg.get("options") or {}, title, run.job_id,
                    preprocessed=[str(x) for x in (msg.get("preprocessed") or []) if isinstance(x, str)])
                self._persist(run)
            await self._monitor(run)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("Job %s lỗi: %s", run.job_id, e)
            await self._status(run, "canceled" if run.canceled else "failed", str(e))
        finally:
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    def _persist(self, run: JobRun) -> None:
        try:
            rec = self.backend.export_handle(run.handle)
            if run.persisted == rec:  # polled every second: write only on a real change
                return
            self.store.put(run.job_id, rec)
            run.persisted = rec
        except Exception as e:
            log.warning("Không lưu được state job %s: %s", run.job_id, e)

    async def _monitor(self, run: JobRun) -> None:
        try:
            if run.canceled:  # cancel arrived before handle existed
                await asyncio.to_thread(self.backend.cancel, run.handle)
            deadline = time.time() + JOB_TIMEOUT
            last_m, last_sent, wait_streak = "", 0.0, 0
            while True:
                state = await asyncio.to_thread(self.backend.job_state, run.handle)
                if state == "printing":
                    self._persist(run)
                    m = await asyncio.to_thread(self.backend.job_message, run.handle) or ""
                    # Immediate (at most one per URGENT_MIN): clearing a message and leaving the "waiting behind
                    # other jobs" state; entering it needs WAIT_CONFIRM_POLLS consecutive polls (a count flapping
                    # 0<->1 must not flicker the user's screen). Any other change, or N going down, is throttled
                    # to one refresh per MSG_REFRESH_MIN.
                    is_wait, was_wait = m.startswith(WAIT_PREFIX), last_m.startswith(WAIT_PREFIX)
                    entering = is_wait and not was_wait
                    wait_streak = wait_streak + 1 if entering else 0
                    now = time.time()
                    urgent = not m or is_wait != was_wait
                    due = (now - last_sent >= URGENT_MIN) if urgent else (now - last_sent >= MSG_REFRESH_MIN)
                    if entering and wait_streak < WAIT_CONFIRM_POLLS:
                        due = False
                    if m != last_m and not run.canceled and due:
                        await self._status(run, "printing", m or "Đang in")
                        last_m, last_sent = m, now
                if run.canceled:
                    await self._status(run, "canceled", "Đã hủy")
                    return
                if state == "completed":
                    await self._status(run, "completed", "Đã in xong")
                    return
                if state == "failed":
                    m = await asyncio.to_thread(self.backend.job_message, run.handle)
                    try:
                        await asyncio.to_thread(self.backend.cancel, run.handle)
                    except Exception:
                        pass
                    await self._status(run, "failed", m or "In thất bại")
                    return
                if time.time() > deadline:
                    try:  # stop it for real, otherwise it could print later and be duplicated
                        await asyncio.to_thread(self.backend.cancel, run.handle)
                    except Exception as e:
                        log.warning("cancel sau timeout lỗi: %s", e)
                    await self._status(run, "failed", "Quá thời gian chờ in")
                    return
                await asyncio.sleep(JOB_POLL)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("Job %s lỗi: %s", run.job_id, e)
            await self._status(run, "canceled" if run.canceled else "failed", str(e))
