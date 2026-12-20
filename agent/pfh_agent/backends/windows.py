"""Windows backend: win32print for listing/tracking, SumatraPDF for printing."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional

from .base import Backend, BackendError, make_test_pdf, normalize_options

try:  # guarded so the module imports on Linux/macOS (tests)
    import win32print  # type: ignore
except Exception:  # pragma: no cover
    win32print = None

log = logging.getLogger("pfh_agent.windows")

SUMATRA_MISSING = ("Chưa cài SumatraPDF — chạy lại install.ps1 hoặc cài: "
                   "winget install SumatraPDF.SumatraPDF")
TRACK_TIMEOUT = 120.0

# PRINTER_STATUS_* bits
ST_PAUSED, ST_ERROR, ST_OFFLINE, ST_PRINTING = 0x1, 0x2, 0x80, 0x400
ST_PAPER_OUT, ST_PAPER_JAM, ST_NOT_AVAILABLE, ST_DOOR_OPEN = 0x10, 0x8, 0x1000, 0x400000


def build_sumatra_settings(options: Dict[str, Any]) -> str:
    o = normalize_options(options)
    parts: List[str] = []
    if o["copies"] > 1:
        parts.append("%dx" % o["copies"])
    parts.append({"two-sided-long-edge": "duplexlong",
                  "two-sided-short-edge": "duplexshort"}.get(o["duplex"], "simplex"))
    if o["color"] in ("monochrome", "color"):
        parts.append(o["color"])
    if o["page_ranges"]:
        parts.append(o["page_ranges"])
    if o["media"] == "B5":
        log.warning("SumatraPDF không hỗ trợ khổ B5 — bỏ qua, dùng khổ mặc định của máy in")
    elif o["media"] in ("A4", "A5", "Letter", "Legal"):
        parts.append("paper=" + o["media"])
    if o["pages_per_sheet"] > 1:
        log.warning("Windows chưa hỗ trợ in %d trang/tờ — bỏ qua tùy chọn này", o["pages_per_sheet"])
    if o["orientation"] in ("portrait", "landscape"):
        parts.append(o["orientation"])
    parts.append("fit" if o["fit_to_page"] else "noscale")
    return ",".join(parts)


def connection_of_port(port: str) -> str:
    p = (port or "").upper()
    if p.startswith("USB"):
        return "usb"
    if p.startswith(("IP_", "WSD", "HTTP", "\\\\")) or p[:1].isdigit():
        return "network"
    return "other"


def state_of(status: int):
    if status & (ST_OFFLINE | ST_NOT_AVAILABLE):
        return "stopped", "Máy in offline / chưa sẵn sàng"
    if status & ST_PAPER_OUT:
        return "stopped", "Hết giấy"
    if status & ST_PAPER_JAM:
        return "stopped", "Kẹt giấy"
    if status & ST_DOOR_OPEN:
        return "stopped", "Nắp máy in đang mở"
    if status & ST_ERROR:
        return "stopped", "Máy in báo lỗi"
    if status & ST_PAUSED:
        return "stopped", "Máy in đang tạm dừng"
    if status & ST_PRINTING:
        return "printing", ""
    return "idle", ""


class WinJob:
    def __init__(self, printer: str, title: str, proc, before_ids: set, cleanup: Optional[str] = None,
                 errfile=None):
        self.printer, self.title, self.proc = printer, title, proc
        self.errfile = errfile
        self.before_ids = before_ids
        self.cleanup = cleanup
        self.started = time.time()
        self.exited_at: Optional[float] = None
        self.spool_ids: set = set()
        self.state = "printing"
        self.warned = False
        self.message = ""
        self.resumed = False


class WindowsBackend(Backend):
    def __init__(self, only_brother: bool = True, sumatra: str = ""):
        self.only_brother = only_brother
        self.sumatra_cfg = sumatra

    # ---- listing
    def list_printers(self) -> List[Dict[str, Any]]:
        if win32print is None:
            raise BackendError("Thiếu pywin32 (pip install pywin32)")
        flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
        try:
            default = win32print.GetDefaultPrinter()
        except Exception:
            default = ""
        out = []
        for p in win32print.EnumPrinters(flags, None, 2):
            name = p.get("pPrinterName", "")
            driver = p.get("pDriverName", "") or ""
            port = p.get("pPortName", "") or ""
            brother = "brother" in name.lower() or "brother" in driver.lower()
            if self.only_brother and not brother:
                continue
            state, msg = state_of(int(p.get("Status", 0) or 0))
            out.append({"id": name, "name": name, "model": driver, "uri": port, "state": state,
                        "message": msg, "is_brother": brother,
                        "connection": connection_of_port(port), "is_default": name == default})
        return out

    # ---- sumatra
    def find_sumatra(self) -> Optional[str]:
        cands = []
        if self.sumatra_cfg:
            cands.append(self.sumatra_cfg)
        w = shutil.which("SumatraPDF")
        if w:
            cands.append(w)
        for env in ("ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(env):
                cands.append(os.path.join(os.environ[env], "SumatraPDF", "SumatraPDF.exe"))
        cands.append(os.path.join(os.path.dirname(sys.executable), "SumatraPDF.exe"))
        if os.environ.get("LOCALAPPDATA"):
            cands.append(os.path.join(os.environ["LOCALAPPDATA"], "SumatraPDF", "SumatraPDF.exe"))
        for c in cands:
            if c and os.path.isfile(c):
                return c
        return None

    def _spool_ids(self, printer: str) -> set:
        if win32print is None:
            return set()
        try:
            h = win32print.OpenPrinter(printer)
            try:
                return {j["JobId"] for j in win32print.EnumJobs(h, 0, 999, 1)}
            finally:
                win32print.ClosePrinter(h)
        except Exception:
            return set()

    # ---- printing
    def print_pdf(self, printer_id: str, path: str, options: Dict[str, Any], title: str, job_id: str = "") -> WinJob:
        exe = self.find_sumatra()
        if not exe:
            raise BackendError(SUMATRA_MISSING)
        args = [exe, "-print-to", printer_id, "-print-settings", build_sumatra_settings(options),
                "-silent", "-exit-when-done", path]
        log.info("Sumatra: %s", args)
        before = self._spool_ids(printer_id)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        errfile = tempfile.TemporaryFile()  # a file (not a pipe) can never fill up and block Sumatra
        try:
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=errfile, creationflags=flags)
        except OSError as e:
            errfile.close()
            raise BackendError("Không chạy được SumatraPDF: %s" % e)
        return WinJob(printer_id, title, proc, before, errfile=errfile)

    def export_handle(self, job: WinJob) -> Any:
        return {"printer": job.printer, "spool_ids": sorted(job.spool_ids), "title": job.title}

    def import_handle(self, record: Any) -> Optional[WinJob]:
        """Re-attach after an agent restart: no Sumatra process any more, only spool job ids."""
        if not isinstance(record, dict) or not record.get("printer"):
            return None
        job = WinJob(str(record["printer"]), str(record.get("title") or ""), None, set())
        job.resumed = True  # never adopt unknown spool jobs (could belong to someone else)
        job.spool_ids = {int(i) for i in record.get("spool_ids") or []}
        job.exited_at = time.time()
        return job

    def print_test_page(self, printer_id: str) -> WinJob:
        fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="pfh-test-")
        with os.fdopen(fd, "wb") as f:
            f.write(make_test_pdf())
        try:
            job = self.print_pdf(printer_id, tmp, {"fit_to_page": True}, "Trang in thử")
        except BackendError:
            os.unlink(tmp)
            raise
        job.cleanup = tmp
        return job

    def _finish(self, job: WinJob, state: str, msg: str = "") -> str:
        job.state, job.message = state, msg
        if job.errfile is not None:
            try:
                job.errfile.close()
            except OSError:
                pass
            job.errfile = None
        if job.cleanup:
            try:
                os.unlink(job.cleanup)
            except OSError:
                pass
            job.cleanup = None
        return state

    def job_state(self, job: WinJob) -> str:
        if job.state != "printing":
            return job.state
        rc = job.proc.poll() if job.proc is not None else 0
        if rc is None:
            if time.time() - job.started > 300:
                job.proc.kill()
                return self._finish(job, "failed", "SumatraPDF treo quá lâu")
            return "printing"
        if rc != 0:
            err = ""
            try:
                job.errfile.seek(0)
                err = job.errfile.read(2000).decode("utf-8", "replace").strip()
            except Exception:
                pass
            return self._finish(job, "failed", "SumatraPDF lỗi (mã %s) %s" % (rc, err))
        if job.exited_at is None:
            job.exited_at = time.time()
        current = self._spool_ids(job.printer)
        if not job.resumed:
            job.spool_ids |= (current - job.before_ids)
        ours_left = job.spool_ids & current
        if ours_left:
            # Still in the spooler: keep "printing" (no premature "completed"). The client's
            # job timeout cancels the job (SetJob delete) if it never drains.
            if time.time() - job.exited_at > TRACK_TIMEOUT and not job.warned:
                job.warned = True
                log.warning("Job %s vẫn còn trong hàng đợi in sau %.0fs — tiếp tục chờ", job.title, TRACK_TIMEOUT)
            return "printing"
        if not job.spool_ids and time.time() - job.exited_at < 5:
            return "printing"  # give the spooler a moment to register the job
        return self._finish(job, "completed")

    def job_message(self, job: WinJob) -> str:
        return job.message

    def cancel(self, job: WinJob) -> None:
        if job.proc is not None and job.proc.poll() is None:
            job.proc.kill()
        if not job.resumed:
            job.spool_ids |= (self._spool_ids(job.printer) - job.before_ids)
        if win32print is not None and job.spool_ids:
            try:
                h = win32print.OpenPrinter(job.printer)
                try:
                    for jid in job.spool_ids:
                        try:
                            win32print.SetJob(h, jid, 0, None, win32print.JOB_CONTROL_DELETE)
                        except Exception:
                            pass
                finally:
                    win32print.ClosePrinter(h)
            except Exception:
                pass
        self._finish(job, "failed", "canceled")
