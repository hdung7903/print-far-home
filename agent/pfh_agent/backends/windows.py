"""Windows backend: win32print for listing/tracking, SumatraPDF for printing."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from .. import pjlusb, printerstatus
from ..diagnostics.common import generic_driver_flag
from ..capabilities import capabilities_from_win, empty_capabilities
from .base import Backend, BackendError, make_test_pdf, normalize_options, preprocessed_set

try:  # guarded so the module imports on Linux/macOS (tests)
    import win32print  # type: ignore
except Exception:  # pragma: no cover
    win32print = None
try:
    import win32api  # type: ignore
except Exception:  # pragma: no cover
    win32api = None

log = logging.getLogger("pfh_agent.windows")

SUMATRA_MISSING = ("Chưa cài SumatraPDF — chạy lại install.ps1 hoặc cài: "
                   "winget install SumatraPDF.SumatraPDF")
SUMATRA_BAD = ("SumatraPDF.exe không dùng được: %s (%s) — hãy cài lại bản portable chính thức từ "
               "sumatrapdfreader.org (SumatraPDF-3.6.1-64.zip) hoặc chạy lại install.ps1")
SUMATRA_MIN_SIZE = 1024 * 1024      # the real portable exe is ~20 MB (64-bit) / ~15 MB (32-bit); a stub / truncated download is far smaller
WAIT_MSG = "Đang chờ %d lệnh in khác trong hàng đợi Windows"
TRACK_TIMEOUT = 120.0
# After SumatraPDF exits 0 with no spool job of ours ever seen: sample fast for FAST_WINDOW seconds (a
# tiny job can enter and leave the spooler between the client's 1 s polls), then keep polling until
# NO_JOB_GRACE seconds after exit before declaring failure.
FAST_WINDOW = 3.0
FAST_STEP = 0.2
RUN_SAMPLE_WINDOW = 2.5   # per job_state call while Sumatra runs: sample every FAST_STEP, bounded
JOB_PRINTED = 0x80
# Only these are fatal when the job then leaves the queue. Offline / paper out / blocked / user intervention
# are transient: the user fixes the printer and the page prints between two polls, so a job that disappears
# after one of them is treated as printed (a false "failed" would make the user reprint a duplicate).
JOB_FAILED_BITS = 0x2 | 0x4 | 0x100   # error / deleting / deleted
NO_JOB_GRACE = 20.0
NO_SPOOL_MSG = ("SumatraPDF không gửi được trang nào vào hàng đợi in của Windows — kiểm tra driver máy in "
                "(Chẩn đoán) hoặc in thử từ Windows; SumatraPDF.exe có thể là bản hỏng, hãy cài lại từ "
                "sumatrapdfreader.org hoặc chạy lại install.ps1")
# JOB_STATUS_* bits (winspool.h) that mean the spooled job is stuck on a problem
JOB_ERRORS = ((0x1, "đang tạm dừng"), (0x2, "lỗi"), (0x4, "đang bị xóa"), (0x100, "đã bị xóa"), (0x20, "máy in offline"), (0x40, "hết giấy"),
              (0x200, "bị chặn ở máy in"), (0x400, "cần người dùng xử lý"))
CAPS_TTL = 5 * 60.0
# DeviceCapabilities ids
DC_BINS, DC_DUPLEX, DC_BINNAMES, DC_ENUMRESOLUTIONS, DC_PAPERNAMES, DC_COLORDEVICE = 6, 7, 12, 13, 16, 32

# PRINTER_STATUS_* bits
ST_PAUSED, ST_ERROR, ST_OFFLINE, ST_PRINTING = 0x1, 0x2, 0x80, 0x400
ST_PAPER_OUT, ST_PAPER_JAM, ST_NOT_AVAILABLE, ST_DOOR_OPEN = 0x10, 0x8, 0x1000, 0x400000


SUMATRA_PAPER = ("A4", "A5", "A6", "Letter", "Legal")


def build_sumatra_settings(options: Dict[str, Any], preprocessed: Optional[List[str]] = None,
                           tray_ids: Optional[List[str]] = None) -> str:
    """SumatraPDF -print-settings per CONTRACT-v2 section 3. Options in `preprocessed` were applied by
    the hub; `bin=<id>` is only emitted when the id is in the printer's capabilities (`tray_ids`)."""
    o = normalize_options(options)
    skip = preprocessed_set(preprocessed)
    parts: List[str] = []
    if o["copies"] > 1:
        parts.append("%dx" % o["copies"])
    parts.append({"two-sided-long-edge": "duplexlong",
                  "two-sided-short-edge": "duplexshort"}.get(o["duplex"], "simplex"))
    if o["color"] in ("monochrome", "color"):
        parts.append(o["color"])
    if o["page_ranges"] and "page_ranges" not in skip:
        parts.append(o["page_ranges"])
    if o["page_set"] in ("odd", "even") and "page_set" not in skip:
        parts.append(o["page_set"])
    if o["media"] in SUMATRA_PAPER:
        parts.append("paper=" + o["media"])
    else:
        log.warning("SumatraPDF không hỗ trợ khổ %s — bỏ qua, dùng khổ mặc định của máy in", o["media"])
    if o["tray"]:
        if o["tray"] in (tray_ids or []):
            parts.append("bin=" + o["tray"])
        else:
            log.warning("Khay %r không có trong khả năng của máy in — bỏ qua", o["tray"])
    if o["pages_per_sheet"] > 1 and "pages_per_sheet" not in skip:
        log.warning("Windows chưa hỗ trợ in %d trang/tờ — bỏ qua tùy chọn này", o["pages_per_sheet"])
    if o["reverse"] and "reverse" not in skip:
        log.warning("Windows chưa hỗ trợ in ngược thứ tự — bỏ qua tùy chọn này")
    if o["orientation"] in ("portrait", "landscape") and "orientation" not in skip:
        parts.append(o["orientation"])
    if o["scaling"] == "custom" and "scaling" not in skip:
        log.warning("Windows chưa hỗ trợ tỷ lệ tùy chỉnh — dùng kích thước thật")
    parts.append("noscale" if o["scaling"] in ("actual", "custom") else "fit")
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
                 errfile=None, tag: str = ""):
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
        self.tag = tag                      # substring of the spool pDocument that identifies our job
        self.submitted_at = time.time()
        self.copy: Optional[str] = None     # temp pfh-<job_id>.pdf handed to Sumatra
        self.other_logged: set = set()          # new spool ids of other people's jobs already noted (id only)
        self.tagged_ids: set = set()            # spool ids whose document name carries our tag
        self.last_status: Dict[int, int] = {}   # spool id -> last Status seen while it was queued
        self.seen_spool = False             # a spool job of ours was observed at least once
        self.ahead = 0                      # jobs of other people queued ahead of ours (count only, never names)
        # phase timestamps for the per-job timing log line
        self.t_exit: Optional[float] = None       # Sumatra process seen exited
        self.t_seen: Optional[float] = None       # first sighting of our spool job
        self.t_left: Optional[float] = None       # our spool job gone from the queue
        self.t_wait_since: Optional[float] = None  # start of the current "others ahead" stretch
        self.wait_total = 0.0                     # seconds spent with others ahead of us
        self.max_ahead = 0
        self.timing_logged = False


JOB_TIMEOUT_LIVE = 1800.0
WMI_TIMEOUT = 6.0
WMI_BACKOFF = 300.0
WMI_CACHE = 60.0
run_with_timeout = pjlusb.run_with_timeout
PREFLIGHT_MSG = (("media-empty", "Máy in đang hết giấy — job sẽ in khi có giấy"),
                 ("toner-empty", "Máy in đang hết mực — job sẽ in khi thay mực"),
                 ("media-jam", "Máy in đang kẹt giấy — job sẽ in khi gỡ giấy kẹt"),
                 ("door-open", "Máy in đang mở nắp — job sẽ in khi đóng nắp"))


def wmi_printer_row(printer: str) -> Dict[str, Any]:
    """Win32_Printer fields for one queue through pywin32's COM (read-only). Raises when WMI is unavailable."""
    import pythoncom  # type: ignore
    import win32com.client  # type: ignore
    pythoncom.CoInitialize()
    try:
        name = printer.replace("\\", "\\\\").replace("'", "\\'")
        svc = win32com.client.GetObject("winmgmts:")
        for r in svc.ExecQuery("SELECT DetectedErrorState, ExtendedDetectedErrorState, ExtendedPrinterStatus "
                                 "FROM Win32_Printer WHERE Name='%s'" % name):
            return {"detected": r.DetectedErrorState, "extended": r.ExtendedDetectedErrorState,
                    "ext_status": r.ExtendedPrinterStatus}
        return {}
    finally:
        pythoncom.CoUninitialize()


class WindowsBackend(Backend):
    STATUS_POLL = 15.0   # client.py polls printer_status this often on Windows (USB status changes are only seen live)

    def __init__(self, only_brother: bool = True, sumatra: str = "", pjl_status: Optional[bool] = None):
        self.only_brother = only_brother
        self.pjl_cfg = pjl_status            # None = auto: on for Brother printers on a USB port
        import threading
        self._io_lock = threading.Lock()      # job submission and the PJL probe never overlap
        self._pjl = pjlusb.PjlProbe(True, busy=self._printing_on, force=(pjl_status is True), lock=self._io_lock)
        self._hold = printerstatus.ReasonHold()
        self._wmi_cache: Dict[str, Tuple[float, List[str]]] = {}
        self._wmi_dead = False
        self._live: List[WinJob] = []        # our submitted jobs (the PJL probe must never run while one prints)
        self._wmi_off: Dict[str, float] = {}   # printer -> no WMI before this time
        self.wmi_fn = wmi_printer_row
        self.sumatra_cfg = sumatra
        self._caps_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self.sumatra_rejected: List[Tuple[str, str]] = []
        self._sumatra_checked: Dict[str, Tuple[float, int, str]] = {}   # path -> (mtime, size, problem or "")

    # ---- capabilities
    def capabilities(self, printer: str, port: str = "") -> Dict[str, Any]:
        """win32print.DeviceCapabilities, cached 5 min per printer."""
        hit = self._caps_cache.get(printer)
        if hit and hit[0] > time.time():
            return hit[1]
        caps = empty_capabilities()
        if win32print is not None:
            def dc(cap: int):
                try:
                    return win32print.DeviceCapabilities(printer, port, cap)
                except Exception:
                    return None
            try:
                caps = capabilities_from_win(
                    duplex=dc(DC_DUPLEX), color=dc(DC_COLORDEVICE),
                    paper_names=[str(x) for x in (dc(DC_PAPERNAMES) or [])],
                    bin_names=[str(x) for x in (dc(DC_BINNAMES) or [])],
                    bin_ids=[int(x) for x in (dc(DC_BINS) or [])],
                    resolutions=list(dc(DC_ENUMRESOLUTIONS) or []))
            except Exception as e:
                log.debug("DeviceCapabilities %s: %s", printer, e)
        self._caps_cache[printer] = (time.time() + CAPS_TTL, caps)
        return caps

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
                        "connection": connection_of_port(port), "is_default": name == default,
                        "capabilities": self.capabilities(name, port),
                        **generic_driver_flag(name, driver)})
        return out

    def _printer_info(self, printer_id: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """(GetPrinter level 2, EnumJobs level 1); raises when the printer cannot be opened."""
        h = win32print.OpenPrinter(printer_id)
        try:
            info = win32print.GetPrinter(h, 2)
            try:
                jobs = list(win32print.EnumJobs(h, 0, 999, 1))
            except Exception as e:
                log.debug("EnumJobs %s: %s", printer_id, e)
                jobs = []
        finally:
            win32print.ClosePrinter(h)
        return info, jobs

    def printer_status(self, printer_id: str) -> Optional[Dict[str, Any]]:
        """GetPrinter Status + EnumJobs Status bits + WMI + (experimental, rare) PJL over USB, merged and debounced.
        Every extra source is optional: any failure only drops that source."""
        if win32print is None:
            return None
        try:
            info, jobs = self._printer_info(printer_id)
        except Exception as e:
            log.debug("GetPrinter %s: %s", printer_id, e)
            return printerstatus.unknown_status()
        port, driver = str(info.get("pPortName") or ""), str(info.get("pDriverName") or "")
        base = printerstatus.status_from_win(info.get("Status", 0), info.get("Attributes", 0))
        extra = [printerstatus.reasons_from_jobs(jobs), self._wmi_reasons(printer_id)]
        printing = bool(int(info.get("Status", 0) or 0) & printerstatus.ST_PRINTING) or any(
            int(j.get("Status") or 0) & printerstatus.JOB_PRINTING and not int(j.get("Status") or 0) & printerstatus.JOB_PAPEROUT
            for j in jobs)
        if printing and "media-empty" not in base["reasons"] + extra[0] + extra[1]:
            # the printer is printing: remembered paper / toner / jam / door reasons are stale
            self._pjl.clear_blocking(printer_id)
            self._hold.forget(printer_id, pjlusb.HARD)
        if self._pjl_wanted(printer_id, driver, port):
            problem = bool(pjlusb.HARD & set(base["reasons"] + extra[0] + extra[1]))
            extra.append(self._pjl.reasons(printer_id, port, driver, problem=problem))
        return printerstatus.combine_status(base, *extra, hold=lambda rs: self._hold.apply(printer_id, rs))

    def preflight(self, printer_id: str) -> str:
        """Strictly before a job is submitted: one PJL query capped at 1.5 s (skipped in backoff, when disabled, or when
        any spool job exists). The job is submitted regardless; a stopped printer only changes the job message."""
        if win32print is None:
            return ""
        try:
            info, _jobs = self._printer_info(printer_id)
            port, driver = str(info.get("pPortName") or ""), str(info.get("pDriverName") or "")
            if not self._pjl_wanted(printer_id, driver, port):
                return ""
            rs = self._pjl.preflight(printer_id, port, driver)
        except Exception as e:
            log.debug("preflight %s: %s", printer_id, e)
            return ""
        return next((m for r, m in PREFLIGHT_MSG if rs and r in rs), "")

    def pjl_diagnostic(self, printer_id: str, port: str, driver: str):
        """Diagnostics line for @PJL INFO STATUS through the probe path (honours pjl_status, busy, EnumJobs)."""
        if self.pjl_cfg is False:
            return "info", "@PJL INFO STATUS: tắt (pjl_status=false)"
        if not self._pjl_wanted(printer_id, driver, port):
            return "info", "@PJL INFO STATUS: không áp dụng (không phải máy Brother cổng USB)"
        return self._pjl.diagnose(printer_id, port, driver)

    def _pjl_wanted(self, printer_id: str, driver: str, port: str) -> bool:
        if self.pjl_cfg is False or not connection_of_port(port) == "usb":
            return False
        if self.pjl_cfg is True:
            return True
        return "brother" in (printer_id + " " + driver).lower()

    def _wmi_reasons(self, printer_id: str) -> List[str]:
        if self._wmi_dead:
            return []
        now = time.monotonic()
        hit = self._wmi_cache.get(printer_id)
        if hit and now - hit[0] < WMI_CACHE:
            return list(hit[1])
        if now < self._wmi_off.get(printer_id, 0.0):
            return []
        ok, val = run_with_timeout(lambda: self.wmi_fn(printer_id), WMI_TIMEOUT)
        if not ok:
            if isinstance(val, pjlusb.Abandoned):
                self._wmi_dead = True
                log.warning("WMI %s: lệnh đọc không kết thúc — tắt WMI cho tới khi khởi động lại agent", printer_id)
            else:
                self._wmi_off[printer_id] = now + WMI_BACKOFF   # missing pywin32 COM etc.: stop asking for a while
                log.debug("WMI %s: %s", printer_id, val)
            return []
        rs = printerstatus.reasons_from_wmi(val.get("detected"), val.get("extended"), val.get("ext_status"))
        self._wmi_cache[printer_id] = (now, rs)
        return rs

    # ---- sumatra
    def _sumatra_candidates(self) -> List[str]:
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
        return [c for c in cands if c and os.path.isfile(c)]

    @staticmethod
    def _inspect_sumatra(path: str) -> str:
        """'' if `path` looks like the real portable SumatraPDF.exe, else a short Vietnamese reason."""
        try:
            size = os.path.getsize(path)
        except OSError as e:
            return "không đọc được file (%s)" % e
        if "install" in os.path.basename(path).lower():
            return "tên file chứa \"install\" nên SumatraPDF chạy ở chế độ cài đặt"
        if size < SUMATRA_MIN_SIZE:
            return "file quá nhỏ (%d KB)" % (size // 1024)
        if win32api is None:
            return ""  # no way to read the version resource here (not Windows / no pywin32): size check only
        try:
            lang, cp = win32api.GetFileVersionInfo(path, "\\VarFileInfo\\Translation")[0]
        except Exception as e:
            return "không đọc được thông tin phiên bản (%s)" % (str(e)[:80] or type(e).__name__)
        def field(name: str) -> str:
            try:
                return str(win32api.GetFileVersionInfo(path, "\\StringFileInfo\\%04x%04x\\%s" % (lang, cp, name)) or "")
            except Exception:
                return ""
        product, desc = field("ProductName"), field("FileDescription")
        if "sumatrapdf" not in (product + " " + desc).lower():
            return "không phải SumatraPDF (%s)" % ((product or desc or "không có tên sản phẩm")[:60])
        if "install" in desc.lower():
            return "đây là bộ cài đặt, không phải bản chạy (%s)" % desc[:60]
        return ""

    def check_sumatra(self, path: str) -> str:
        """Validation result for `path`, cached per path + mtime + size ('' = fine)."""
        try:
            st = os.stat(path)
            key = (st.st_mtime, st.st_size)
        except OSError:
            key = (0.0, -1)
        hit = self._sumatra_checked.get(path)
        if hit and (hit[0], hit[1]) == key:
            return hit[2]
        problem = self._inspect_sumatra(path)
        self._sumatra_checked[path] = (key[0], key[1], problem)
        if problem:
            log.error("SumatraPDF %s không hợp lệ: %s", path, problem)
        return problem

    def find_sumatra(self) -> Optional[str]:
        """First candidate that exists and passes the sanity check; remembers the rejected ones."""
        self.sumatra_rejected = []
        for c in self._sumatra_candidates():
            why = self.check_sumatra(c)
            if not why:
                return c
            self.sumatra_rejected.append((c, why))
        return None

    def _enum_jobs(self, printer: str) -> List[Dict[str, Any]]:
        if win32print is None:
            return []
        try:
            h = win32print.OpenPrinter(printer)
            try:
                return list(win32print.EnumJobs(h, 0, 999, 1))
            finally:
                win32print.ClosePrinter(h)
        except Exception:
            return []

    def _spool_ids(self, printer: str) -> set:
        return {j["JobId"] for j in self._enum_jobs(printer)}

    # ---- printing
    def print_pdf(self, printer_id: str, path: str, options: Dict[str, Any], title: str, job_id: str = "",
                  preprocessed: Optional[List[str]] = None) -> WinJob:
        exe = self.find_sumatra()
        if not exe:
            if self.sumatra_rejected:
                path, why = self.sumatra_rejected[0]
                raise BackendError(SUMATRA_BAD % (why, path))
            raise BackendError(SUMATRA_MISSING)
        tray_ids = [t["id"] for t in (self._caps_cache.get(printer_id, (0, {}))[1].get("trays") or [])]
        # Deterministic spool document name: Sumatra names the spool job after the file, so the
        # copy 'pfh-<job_id>.pdf' lets us recognise our spool jobs after a restart/reboot.
        copy = None
        if job_id:
            safe = "".join(c for c in job_id if c.isalnum() or c in "-_") or "job"
            tag = "pfh-%s" % safe
            copy = os.path.join(tempfile.mkdtemp(prefix="pfh-"), tag + ".pdf")
            try:
                shutil.copyfile(path, copy)
            except OSError as e:
                raise BackendError("Không chép file để in: %s" % e)
            path = copy
        else:
            tag = os.path.splitext(os.path.basename(path))[0]
        args = [exe, "-print-to", printer_id, "-print-settings",
                build_sumatra_settings(options, preprocessed, tray_ids),
                "-silent", "-exit-when-done", path]
        log.info("Sumatra: %s", args)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        errfile = tempfile.TemporaryFile()  # a file (not a pipe) can never fill up and block Sumatra
        try:
            with self._io_lock:   # a PJL probe in flight finishes first; none starts while we submit
                before = self._spool_ids(printer_id)
                proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=errfile, creationflags=flags)
        except OSError as e:
            errfile.close()
            self._rm_copy(copy)
            raise BackendError("Không chạy được SumatraPDF: %s" % e)
        job = WinJob(printer_id, title, proc, before, errfile=errfile, tag=tag)
        job.copy = copy
        self._live.append(job)
        return job

    @staticmethod
    def _rm_copy(copy: Optional[str]) -> None:
        if not copy:
            return
        try:
            os.unlink(copy)
        except OSError:
            pass
        try:
            os.rmdir(os.path.dirname(copy))
        except OSError:
            pass

    def export_handle(self, job: WinJob) -> Any:
        return {"printer": job.printer, "spool_ids": sorted(job.spool_ids), "title": job.title,
                "tag": job.tag, "submitted_at": job.submitted_at}

    def import_handle(self, record: Any) -> Optional[WinJob]:
        """Re-attach after an agent restart: no Sumatra process any more, only spool job ids."""
        if not isinstance(record, dict) or not record.get("printer"):
            return None
        tag = str(record.get("tag") or "")
        try:
            recorded = {int(i) for i in record.get("spool_ids") or []}
        except (TypeError, ValueError):
            return None
        if not tag or not recorded:
            return None  # agent died before recording spool ids: outcome unknown, never guess
        job = WinJob(str(record["printer"]), str(record.get("title") or ""), None, set(), tag=tag)
        job.resumed = True
        job.seen_spool = True  # recorded ids prove the job reached the spooler. Never adopt unknown spool jobs (could belong to someone else)
        # Spool ids are reused after a reboot: keep only those whose document is ours. Ids no longer
        # in the spooler are finished (nothing left to act on).
        job.spool_ids = {int(j["JobId"]) for j in self._enum_jobs(job.printer)
                         if int(j["JobId"]) in recorded and tag in str(j.get("pDocument") or "")}
        job.submitted_at = float(record.get("submitted_at") or time.time())
        job.exited_at = time.time()
        self._live.append(job)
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

    def _printing_on(self, printer: str) -> bool:
        """True when a job of ours is unfinished (<= 30 min old) or the spooler queue has any job (the port is in use)."""
        now = time.time()
        self._live = [j for j in self._live if j.state == "printing" and now - j.submitted_at < JOB_TIMEOUT_LIVE]
        return any(j.printer == printer for j in self._live) or bool(self._enum_jobs(printer))

    def _finish(self, job: WinJob, state: str, msg: str = "") -> str:
        job.state, job.message = state, msg
        self._pjl.schedule(job.printer)   # look at the printer again ~60 s after a job
        self._log_timing(job, state)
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
        self._rm_copy(job.copy)
        job.copy = None
        return state

    @staticmethod
    def _log_timing(job: WinJob, state: str) -> None:
        """One INFO line per job so the slow phase (Sumatra / spooler wait / printing) can be read in the web log viewer."""
        if job.timing_logged:
            return
        job.timing_logged = True
        now = time.time()
        if job.t_wait_since is not None:
            job.wait_total += now - job.t_wait_since
            job.t_wait_since = None

        base = job.submitted_at if job.resumed and job.submitted_at else job.started

        def rel(t: Optional[float]) -> str:
            return "+%.1fs" % (t - base) if t is not None else "n/a"
        exit_s = "%.1fs" % (job.t_exit - base) if job.t_exit is not None else "n/a"
        extra = (", behind_others %.1fs (max %d)" % (job.wait_total, job.max_ahead)) if job.max_ahead else ""
        log.info("Job %s timing: sumatra_start→exit %s, spool_seen %s, left_queue %s, total %.1fs%s, result=%s%s",
                 job.title, exit_s, rel(job.t_seen), rel(job.t_left), now - base, extra, state,
                 " (resumed)" if job.resumed else "")

    @staticmethod
    def job_problem(status: int) -> str:
        """Vietnamese description of a spooler job status with error bits, '' if none."""
        bad = [txt for bit, txt in JOB_ERRORS if status & bit]
        return ("Hàng đợi in Windows: job " + ", ".join(bad) + " — kiểm tra máy in") if bad else ""

    def _observe(self, job: WinJob, adopt_untagged: bool = True) -> List[Dict[str, Any]]:
        """Enumerate the spooler once and record which jobs are ours. Returns our jobs still queued.
        Ours = carries our document tag (always), or is a new untagged job while Sumatra is still
        running. After Sumatra exits untagged new jobs are strangers and never adopted (they could
        otherwise turn a swallowed job into a fake success, or get deleted by cancel()). Resumed jobs
        (after an agent restart) only trust the ids recorded before."""
        jobs = self._enum_jobs(job.printer)
        now = time.time()
        if job.proc is not None and job.t_exit is None and job.proc.poll() is not None:
            job.t_exit = now
        if not job.resumed:
            running = job.proc is not None and job.proc.poll() is None
            for j in jobs:
                jid = j["JobId"]
                tagged = bool(job.tag) and job.tag in str(j.get("pDocument") or "")
                if tagged:
                    job.tagged_ids.add(jid)
                if tagged or (adopt_untagged and running and jid not in job.before_ids):
                    if jid not in job.spool_ids:
                        # Logged so real-hardware runs show whether Sumatra's spool name carries our tag. An adopted
                        # untagged job might be someone else's: its name only if it is our temp file (pfh-...).
                        doc = str(j.get("pDocument") or "")
                        shown = doc if (tagged or "pfh-" in doc) else "<khác, %d ký tự>" % len(doc)
                        log.info("Spool job %s for %s: document=%r tag=%r", jid, job.title, shown, job.tag)
                    job.spool_ids.add(jid)
                elif jid not in job.before_ids and jid not in job.other_logged:
                    # Not ours: never write another user's document name to our log, only its id and name length.
                    job.other_logged.add(jid)
                    log.info("Spool job %s: document=<khác, %d ký tự>", jid, len(str(j.get("pDocument") or "")))
        cur = {j["JobId"]: j for j in jobs}
        for jid in job.spool_ids & set(cur):
            job.seen_spool = True
            job.last_status[jid] = int(cur[jid].get("Status") or 0)
        ours = [j for j in jobs if j["JobId"] in job.spool_ids]
        if ours:
            if job.t_seen is None:
                job.t_seen = now
            job.ahead = self.count_ahead(jobs, job.spool_ids)
            job.max_ahead = max(job.max_ahead, job.ahead)
        else:
            job.ahead = 0
            if job.seen_spool and job.t_left is None:
                job.t_left = now
        if job.ahead > 0 and job.t_wait_since is None:
            job.t_wait_since = now
        elif job.ahead == 0 and job.t_wait_since is not None:
            job.wait_total += now - job.t_wait_since
            job.t_wait_since = None
        return ours

    @staticmethod
    def count_ahead(jobs: List[Dict[str, Any]], ours: set) -> int:
        """How many jobs that are not ours are queued before the first of ours (EnumJobs Position, else
        Submitted time). Only a count: other users' document names are never read here. Jobs that are already
        printed / deleting / deleted / complete / paused / retained do not hold the queue."""
        mine = [j for j in jobs if j["JobId"] in ours]
        if not mine:
            return 0
        done = 0x80 | 0x4 | 0x100 | 0x1000 | 0x1 | 0x2000   # + paused, retained

        def pos(j) -> int:
            try:
                return int(j.get("Position") or 0)
            except (TypeError, ValueError):
                return 0
        if any(int(j.get("Status") or 0) & 0x10 for j in mine):
            return 0   # JOB_STATUS_PRINTING: ours is already on the printer, nobody is ahead
        my_pos = min((pos(j) for j in mine if pos(j) > 0), default=0)
        subs = [j.get("Submitted") for j in mine if j.get("Submitted") is not None]
        n = 0
        for j in jobs:
            if j["JobId"] in ours or int(j.get("Status") or 0) & done:
                continue
            if my_pos > 0 and pos(j) > 0:
                n += pos(j) < my_pos
                continue
            try:  # no usable Position: fall back to the submit time
                n += bool(subs) and j.get("Submitted") is not None and j["Submitted"] < min(subs)
            except TypeError:
                pass
        return n

    @staticmethod
    def queue_message(job: "WinJob") -> str:
        return WAIT_MSG % job.ahead if job.ahead > 0 else ""

    def job_state(self, job: WinJob) -> str:
        """printing | completed | failed.

        Honesty rule: "completed" needs proof that a spool job of ours existed. SumatraPDF exits 0 even
        when the driver swallowed the job, so exit code alone is not success. Trade-off: a job that is
        spooled and printed within one sample (< FAST_STEP, plus the client's 1 s polls while Sumatra
        runs) can be missed and is then reported failed after NO_JOB_GRACE; we judge a false "failed"
        (user reprints) safer than a false "completed" (page never came out). Spooler counters are not
        available cheaply (GetPrinter level 2 has only cJobs, the current count)."""
        if job.state != "printing":
            return job.state
        rc = job.proc.poll() if job.proc is not None else 0
        if rc is None:
            if time.time() - job.started > 300:
                job.proc.kill()
                return self._finish(job, "failed", "SumatraPDF treo quá lâu")
            # Catch short-lived spool jobs while Sumatra runs: sample fast, bounded so the call stays short.
            end = time.time() + RUN_SAMPLE_WINDOW
            while True:
                self._observe(job)
                if time.time() >= end or job.proc.poll() is not None:
                    break
                time.sleep(FAST_STEP)
            job.message = self.queue_message(job)
            return "printing"
        if rc != 0:
            err = ""
            try:
                job.errfile.seek(0)
                err = job.errfile.read(2000).decode("utf-8", "replace").strip()
            except Exception:
                pass
            return self._finish(job, "failed", "SumatraPDF lỗi (mã %s) %s" % (rc, err))
        first = job.exited_at is None
        if first:
            job.exited_at = time.time()
        ours = self._observe(job)
        if first and not job.seen_spool and not job.resumed:
            end = time.time() + FAST_WINDOW  # fast sampling right after exit
            while not job.seen_spool and time.time() < end:
                time.sleep(FAST_STEP)
                ours = self._observe(job)
        if ours:
            # Still in the spooler: keep "printing" (no premature "completed"). The client's
            # job timeout cancels the job (SetJob delete) if it never drains.
            job.message = self.queue_message(job)
            for j in ours:
                job.message = self.job_problem(int(j.get("Status") or 0)) or job.message
            if time.time() - job.exited_at > TRACK_TIMEOUT and not job.warned:
                job.warned = True
                log.warning("Job %s vẫn còn trong hàng đợi in sau %.0fs — tiếp tục chờ", job.title, TRACK_TIMEOUT)
            return "printing"
        if not job.seen_spool:
            if time.time() - job.exited_at < NO_JOB_GRACE:
                return "printing"  # give the spooler a moment to register the job
            log.warning("Job %s: SumatraPDF thoát mã 0 nhưng không thấy job nào trong spooler của %s",
                        job.title, job.printer)
            return self._finish(job, "failed", NO_SPOOL_MSG)
        # Gone from the spooler. Success only if its last sighting does not say it was deleted / errored.
        for jid in sorted(job.spool_ids):
            st = job.last_status.get(jid, 0)
            if st & JOB_FAILED_BITS and not st & JOB_PRINTED:
                why = self.job_problem(st) or "job bị lỗi"
                return self._finish(job, "failed", "Job biến mất khỏi hàng đợi in khi %s" % why.replace(
                    "Hàng đợi in Windows: job ", "").replace(" — kiểm tra máy in", ""))
        return self._finish(job, "completed")

    def job_message(self, job: WinJob) -> str:
        return job.message

    def cancel(self, job: WinJob) -> None:
        if not job.resumed:
            self._observe(job, adopt_untagged=False)  # never adopt a stranger's job just to delete it
        if job.proc is not None and job.proc.poll() is None:
            job.proc.kill()
        # Delete only spool jobs whose document name carries our tag: an untagged id adopted while Sumatra
        # ran may be someone else's print. (If Sumatra's spool name never carries the tag, killing Sumatra
        # above is all we can safely do; the spool-name log line tells which case a machine is in.)
        victims = list(job.tagged_ids & job.spool_ids)
        if win32print is not None and victims:
            try:
                h = win32print.OpenPrinter(job.printer)
                try:
                    for jid in victims:
                        try:
                            win32print.SetJob(h, jid, 0, None, win32print.JOB_CONTROL_DELETE)
                        except Exception:
                            pass
                finally:
                    win32print.ClosePrinter(h)
            except Exception:
                pass
        self._finish(job, "failed", "canceled")
