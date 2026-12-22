"""Experimental, read-only PJL status query straight over the USB printer interface (Windows, ctypes only).

Why: with USB the spooler's PRINTER_STATUS is usually 0 while idle, so "no paper" / "no toner" never show. Brother
printers (and most laser printers) answer `@PJL INFO STATUS` on the bidirectional USBPRINT interface.

Safety rules: only reads (INFO STATUS); never while a job of ours (or anyone's spooled job) is printing; the device
is opened with FILE_SHARE_READ|WRITE and every I/O is overlapped with a hard timeout (~3 s) and cancelled; when the
spooler / language monitor holds the device the open simply fails, which is normal, and we back off.

PJL status codes: Brother follows the standard HP PJL ranges (PJL Technical Reference, "Device status codes"):
10xxx informational (10001 ready, 10002 ready offline, 10003 warming up, 10006 toner low, 10023 printing),
30xxx / 35xxx background / auto-continuable conditions (35078 power save), 40xxx operator intervention
(40000 sleep), 41xxx paper out / load paper, 42xxx paper jam. The exact Brother codes are NOT verified on real
hardware: the DISPLAY text is therefore matched first (language independent keywords), the code ranges second, and
unknown codes keep Brother's own DISPLAY text for the log / diagnostics."""
from __future__ import annotations

import logging
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("pfh_agent.pjl")

PJL_QUERY = b"\x1b%-12345X@PJL\r\n@PJL INFO STATUS\r\n\x1b%-12345X"
IO_TIMEOUT = 3.0          # hard limit for one whole probe (open + write + read)
MIN_INTERVAL = 30.0       # a fresh reply is reused for this long
BACKOFF_MIN, BACKOFF_MAX = 30.0, 600.0
GUID_USBPRINT = "{28d78fad-5a12-11d1-ae5b-0000f803a8c2}"

_CODE = re.compile(r"^\s*CODE\s*=\s*(\d+)", re.I | re.M)
_DISPLAY = re.compile(r'^\s*DISPLAY\s*=\s*"?(.*?)"?\s*$', re.I | re.M)
_ONLINE = re.compile(r"^\s*ONLINE\s*=\s*(\w+)", re.I | re.M)

OK_CODES = {10001, 10002, 10003, 10023, 35078, 40000}   # ready / warming / printing / sleep: nothing to report
SLEEP_CODES = {35078, 40000}
QUIET_CODES = {10001, 10002, 10003, 35078, 40000}               # "unchanged OK or sleep" replies: query rarely
# Only these block printing: 41xxx paper, 42xxx jam, the explicit door code, and explicit paper / toner-empty
# DISPLAY texts. Everything else Brother-specific is unverified and only yields the non-blocking, non-notifying
# "warning" (the DISPLAY text stays in the log / diagnostics).
EXACT = {10006: "toner-low", 30016: "toner-low", 40021: "door-open"}
# (regex on lower-cased DISPLAY, reason), most specific first
KEYWORDS = (
    (re.compile(r"toner\s+low|low\s+toner"), "toner-low"),
    (re.compile(r"soon|near(ly)?\s+(end|empty)|drum"), "warning"),
    (re.compile(r"replace\s+toner|toner\s+ended|no\s+toner|toner\s+(empty|out)|out\s+of\s+toner"), "toner-empty"),
    (re.compile(r"no\s+paper|load\s+paper|paper\s+(out|empty)|out\s+of\s+paper"), "media-empty"),
    (re.compile(r"jam|cover|door|replace|service|error|toner|paper|tray"), "warning"),
)


def parse_reply(text: str) -> Dict[str, Any]:
    """-> {"code": int|None, "display": str, "online": bool|None}. Tolerates the echoed command, \\r\\n, form feed."""
    t = (text or "").replace("\x0c", "\n")
    m = _CODE.search(t)
    d = _DISPLAY.search(t)
    o = _ONLINE.search(t)
    return {"code": int(m.group(1)) if m else None, "display": (d.group(1).strip() if d else "")[:80],
            "online": (o.group(1).upper() == "TRUE") if o else None}


def reasons_from_reply(r: Dict[str, Any]) -> List[str]:
    """Reasons for a parsed reply ([] = nothing wrong or not understood)."""
    code, disp = r.get("code"), (r.get("display") or "").lower()
    if code is None or code in OK_CODES:
        return []
    if 41000 <= code < 42000:
        return ["media-empty"]
    if 42000 <= code < 43000:
        return ["media-jam"]
    if code == 40021:
        return ["door-open"]
    for rx, reason in KEYWORDS:
        if rx.search(disp):
            return [reason]
    if code in EXACT:
        return [EXACT[code]]
    if 40000 < code < 50000:
        return ["warning"]
    return []


# ------------------------------------------------------------------ interface selection (pure)

def norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def model_token(*names: str) -> str:
    """'HL-L2360D' out of 'Brother HL-L2360D series' / driver names; '' when none looks like a model."""
    for n in names:
        m = re.search(r"\b([A-Z]{2,4}-?[A-Z]?\d{3,5}[A-Z]{0,3})\b", (n or "").upper())
        if m:
            return norm(m.group(1))
    return ""


def pick_interface(cands: List[Dict[str, Any]], port: str, model: str = "") -> Optional[Dict[str, Any]]:
    """cands: {"path", "port" (e.g. 'USB001' or ''), "ids" (hardware/compatible ids and device id text)}.
    Port match wins, then a unique model match, then the only Brother (VID_04F9) candidate."""
    p = (port or "").upper()
    if p:
        hit = [c for c in cands if (c.get("port") or "").upper() == p]
        if len(hit) == 1:
            return hit[0]
    tok = norm(model)
    if tok:
        hit = [c for c in cands if tok in norm(str(c.get("ids") or "") + str(c.get("path") or ""))]
        if len(hit) == 1:
            return hit[0]
    brother = [c for c in cands if "VID_04F9" in str(c.get("path") or "").upper()]
    return brother[0] if len(brother) == 1 and len(cands) == 1 else None


# ------------------------------------------------------------------ the probe with policy (testable)

class Abandoned(TimeoutError):
    """A worker thread did not come back within the wall limit; `.thread` lets the caller wait for it to finish."""
    thread = None


def cancel_grace(timeout: float) -> float:
    """How long talk() waits for a cancelled I/O to complete. Short queries (the pre-flight) get a short grace so that
    timeout + grace stays inside the runner's wall limit: the caller never moves on while our USB handle is open."""
    return 0.25 if timeout < 2.0 else 2.0


def run_with_timeout(fn, timeout: float):
    """Run fn() in a daemon thread; return (ok, value). A hung call is abandoned after `timeout` (value = Abandoned)."""
    import threading
    box: List[Any] = []

    def work() -> None:
        try:
            box.append((True, fn()))
        except Exception as e:
            box.append((False, e))
    t = threading.Thread(target=work, daemon=True, name="pfh-io")
    t.start()
    t.join(timeout)
    if box:
        return box[0]
    ab = Abandoned("quá %.1f s" % timeout)
    ab.thread = t
    return False, ab


HARD = {"media-empty", "media-jam", "door-open", "toner-empty"}   # the only reasons that block / shorten the interval


class IdUnreadable(OSError):
    """The IEEE-1284 id could not be read (retried on later probes; 3 strikes and the printer is left alone)."""


class NoPjl(OSError):
    """The printer's IEEE-1284 device id does not list PJL (or could not be read in auto mode): never query it."""


class Fatal(OSError):
    """A USB write timed out or a cancel never completed: PJL is switched off until the agent restarts."""


_CMD = re.compile(r"(?:^|;)\s*(?:CMD|COMMAND\s*SET)\s*:([^;]*)", re.I)


def ieee1284_text(raw: bytes) -> str:
    """IOCTL_USBPRINT_GET_1284_ID output -> id string (drops the 2-byte big-endian length prefix and NULs)."""
    if len(raw) >= 2 and int.from_bytes(raw[:2], "big") in (len(raw), len(raw) - 2):
        raw = raw[2:]
    return raw.decode("latin-1", "replace").replace("\x00", "").strip()


def ieee1284_pjl(idstr: str) -> Optional[bool]:
    """True/False when the CMD:/COMMAND SET: field lists / does not list PJL; None when the id has no such field."""
    m = _CMD.search(idstr or "")
    if not m:
        return None
    return re.search(r"\bPJL\b", m.group(1).upper()) is not None


def drain(read: Callable[[float], bytes], rounds: int = 4) -> bytes:
    """Discard stale input (a previous reply) with short reads before writing."""
    out = b""
    for _ in range(rounds):
        chunk = read(0.1)
        if not chunk:
            break
        out += chunk
    return out


def read_loop(read: Callable[[float], bytes], deadline: float, clock: Callable[[], float] = time.monotonic,
              sleep: Callable[[float], None] = time.sleep, maxlen: int = 8192) -> bytes:
    """Collect the reply until the form feed that ends PJL output, `maxlen`, or the deadline. `read(remaining_s)` returns
    bytes ("" on a 0-byte read / timeout): a 0-byte read sleeps 100 ms and retries."""
    data = b""
    while clock() < deadline and b"\x0c" not in data and len(data) < maxlen:
        chunk = read(max(0.0, deadline - clock()))
        if chunk:
            data += chunk
        else:
            sleep(0.1)
    return data


IDLE_INTERVAL = 1800.0    # unchanged OK / sleep reply: ask again at most every 30 min
PROBLEM_INTERVAL = 120.0  # something already looks wrong (or the last reply was not OK): refine at most every 2 min
STICKY = 600.0            # while busy / failing keep reporting the last PJL reasons for up to 10 min
PREFLIGHT_CAP = 1.5       # seconds, strictly before the job is handed to SumatraPDF
AFTER_JOB = 60.0
BAD_LIMIT = 3             # unparseable replies in a row before PJL is switched off for that printer


class PjlProbe:
    """Rare, event-driven, never-raising PJL status source. `opener(printer, port, model, timeout) -> reply text` raises
    OSError on failure; `busy(printer) -> bool` says a job is printing / queued there (then no query is made and the last
    reasons are returned). Query moments: first poll, every 30 min while idle (never while the last reply was a sleep
    code), every 2 min while a problem is known, ~60 s after a job (schedule), before a job (preflight) and diagnostics."""

    def __init__(self, enabled: bool = True, opener: Optional[Callable[..., str]] = None,
                 busy: Optional[Callable[[str], bool]] = None, clock: Callable[[], float] = time.monotonic,
                 runner: Optional[Callable[..., Tuple[bool, Any]]] = None, force: bool = False, lock=None):
        import threading
        self.enabled = enabled
        self.force = force           # pjl_status=true: query even when the 1284 id cannot be read
        self.lock = lock if lock is not None else threading.Lock()   # shared with job submission
        self.opener = opener or (lambda printer, port, model, timeout: query_usb(printer, port, model, timeout, self.force))
        self.busy = busy or (lambda _p: False)
        self.clock = clock
        self.runner = runner or run_with_timeout
        self.disabled = False        # set when a call had to be abandoned: off until restart
        self._state: Dict[str, Dict[str, Any]] = {}
        self._codes_logged: set = set()
        self.last: Dict[str, Dict[str, Any]] = {}   # printer -> {"at", "raw"|"error"} for diagnostics

    def _st(self, printer: str) -> Dict[str, Any]:
        return self._state.setdefault(printer, {"fails": 0, "next": 0.0, "reply": None, "at": 0.0, "logged": False,
                                                "reasons": [], "rs_at": 0.0, "due": 0.0, "bad": 0, "off": False})

    def _sticky(self, st: Dict[str, Any], busy: bool = False) -> List[str]:
        """Last PJL reasons (<= 10 min old). While busy only non-blocking ones stay: a stale media-empty must not outlive
        the moment the printer starts printing."""
        if not st["reasons"] or self.clock() - st["rs_at"] >= STICKY:
            return []
        return [r for r in st["reasons"] if not (busy and r in HARD)]

    def clear_blocking(self, printer: str) -> None:
        """The printer is seen printing (GetPrinter / head job): forget remembered paper/toner/jam/door reasons."""
        st = self._st(printer)
        st["reasons"] = [r for r in st["reasons"] if r not in HARD]

    def schedule(self, printer: str, delay: float = AFTER_JOB) -> None:
        """A job finished: look again after `delay` s (even from sleep)."""
        self._st(printer)["due"] = self.clock() + delay

    def reasons(self, printer: str, port: str, model: str = "", problem: bool = False) -> List[str]:
        try:
            if not self.enabled or self.disabled:
                return []
            st = self._st(printer)
            if st["off"]:
                return []
            with self.lock:
                return self._reasons_locked(st, printer, port, model, problem)
        except Exception as e:  # pragma: no cover - belt and braces
            log.debug("PJL %s: %s", printer, e)
            return []

    def _reasons_locked(self, st: Dict[str, Any], printer: str, port: str, model: str, problem: bool) -> List[str]:
        if self.busy(printer):
            return self._sticky(st, True)
        now = self.clock()
        due = bool(st["due"]) and now >= st["due"]
        rep = st["reply"]
        if rep is not None and not due:
            code = rep.get("code")
            if code in SLEEP_CODES:
                return self._sticky(st)            # asleep: leave it alone until a job is pending
            quiet = not problem and not (set(st["reasons"]) & HARD)   # OK, sleep, warming and soft warnings are all "quiet"
            if now - st["at"] < (IDLE_INTERVAL if quiet else PROBLEM_INTERVAL):
                return self._sticky(st)
        if now < st["next"]:
            return self._sticky(st)
        self._do(printer, port, model, IO_TIMEOUT)
        return self._sticky(st)

    def diagnose(self, printer: str, port: str, model: str = "") -> Tuple[str, str]:
        """Diagnostics line: honours disabled/off/busy, otherwise one fresh query (run through the same timeout runner)."""
        if not self.enabled:
            return "info", "@PJL INFO STATUS: tắt (pjl_status=false)"
        if self.disabled:
            return "info", "@PJL INFO STATUS: đã tự tắt vì lỗi I/O USB (khởi động lại agent để thử lại)"
        st = self._st(printer)
        if st["off"]:
            return "info", "@PJL INFO STATUS: không áp dụng (IEEE-1284 không có PJL hoặc trả lời không hiểu)"
        with self.lock:
            if self.busy(printer):
                return "info", "@PJL INFO STATUS: bỏ qua vì đang có lệnh in / hàng đợi in"
            ok, val = self.runner(lambda: self.opener(printer, port, model, IO_TIMEOUT), IO_TIMEOUT + cancel_grace(IO_TIMEOUT) + 0.5)
            if not ok and isinstance(val, Abandoned) and not self._settle(val, IO_TIMEOUT):
                val = OSError("chậm quá nhưng đã kết thúc")
        if not ok:
            if isinstance(val, (Abandoned, Fatal)):
                self.disabled = True
            if isinstance(val, NoPjl):
                st["off"] = True
            return "info", "@PJL INFO STATUS không đọc được: %s" % str(val)[:200]
        r = parse_reply(val)
        return "ok", "@PJL INFO STATUS -> CODE=%s DISPLAY=%r ONLINE=%s | thô: %r" % (
            r["code"], r["display"], r["online"], (val or "")[:200])

    def preflight(self, printer: str, port: str, model: str = "") -> Optional[List[str]]:
        """Called by the backend right before submitting a job; blocks at most ~PREFLIGHT_CAP s. None = skipped."""
        try:
            if not self.enabled or self.disabled:
                return None
            st = self._st(printer)
            if st["off"]:
                return None
            with self.lock:   # busy is checked under the lock that also guards job submission
                if self.busy(printer) or self.clock() < st["next"]:
                    return None
                return list(st["reasons"]) if self._do(printer, port, model, PREFLIGHT_CAP - cancel_grace(1.0) - 0.15, PREFLIGHT_CAP) else None
        except Exception as e:  # pragma: no cover
            log.debug("PJL preflight %s: %s", printer, e)
            return None

    def _settle(self, val: Any, timeout: float) -> bool:
        """After an Abandoned wall: keep the caller (who holds the I/O lock) waiting for the worker for grace + 0.5 s so a
        submission never starts while our USB handle is open. True = the worker really is stuck (still alive)."""
        th = getattr(val, "thread", None)
        if th is None:
            return True
        th.join(cancel_grace(timeout) + 0.5)
        return th.is_alive()

    def _do(self, printer: str, port: str, model: str, timeout: float, wall: Optional[float] = None) -> bool:
        """One query with a hard wall-clock limit. Updates state; True on a parsed reply."""
        st = self._st(printer)
        now = self.clock()
        ok, val = self.runner(lambda: self.opener(printer, port, model, timeout), wall if wall is not None else timeout + cancel_grace(timeout) + 0.5)
        try:
            if not ok:
                if isinstance(val, Abandoned) and not self._settle(val, timeout):
                    val = OSError("chậm quá %.1f s nhưng đã kết thúc" % (wall if wall is not None else timeout))   # slow, not stuck
                if isinstance(val, (Abandoned, Fatal)):
                    self.disabled = True
                    log.warning("PJL %s: lệnh USB không kết thúc / ghi quá giờ (%s) — tắt PJL cho tới khi khởi động lại agent", printer, val)
                if isinstance(val, NoPjl):
                    st["off"] = True
                    log.info("PJL %s: %s — không hỏi PJL máy này", printer, val)
                    return False
                if isinstance(val, IdUnreadable):
                    st["idfail"] = st.get("idfail", 0) + 1
                    if st["idfail"] >= BAD_LIMIT:
                        st["off"] = True
                        log.info("PJL %s: không đọc được mã IEEE-1284 %d lần — không hỏi PJL máy này nữa", printer, st["idfail"])
                raise val if isinstance(val, BaseException) else OSError(str(val))
            reply = parse_reply(val)
            if reply["code"] is None:
                st["bad"] += 1
                if st["bad"] >= BAD_LIMIT:
                    st["off"] = True
                    log.info("PJL %s: %d trả lời không hiểu liên tiếp — không hỏi PJL máy này nữa", printer, st["bad"])
                raise OSError("không có CODE= trong trả lời PJL: %r" % (val or "")[:80])
        except Exception as e:   # falls back to the other sources, silently
            st["fails"] += 1
            st["next"] = now + min(BACKOFF_MIN * 2 ** (st["fails"] - 1), BACKOFF_MAX)
            self.last[printer] = {"at": time.time(), "error": str(e)[:160]}
            if not st["logged"]:
                st["logged"] = True
                log.info("PJL %s: không đọc được qua USB (%s) — dùng trạng thái của spooler/WMI; lần sau chỉ ghi DEBUG", printer, e)
            else:
                log.debug("PJL %s: %s", printer, e)
            return False
        rs = reasons_from_reply(reply)
        st.update(fails=0, next=0.0, reply=reply, at=now, logged=False, due=0.0, bad=0, idfail=0)
        if rs or st["reasons"]:
            st["rs_at"] = now
        st["reasons"] = rs
        self.last[printer] = {"at": time.time(), "raw": (val or "")[:300]}
        code = reply["code"]
        if code not in OK_CODES and (not rs or rs == ["warning"]) and code not in self._codes_logged:
            self._codes_logged.add(code)
            log.info("PJL %s: mã chưa xác minh CODE=%s DISPLAY=%r ONLINE=%s (không chặn in, không báo)", printer, code,
                     reply["display"], reply["online"])
        log.debug("PJL %s: %s", printer, reply)
        return True


# ------------------------------------------------------------------ Windows ctypes layer (untested off Windows)

def query_usb(printer: str, port: str, model: str = "", timeout: float = IO_TIMEOUT, force: bool = False) -> str:
    """Send the PJL query to the printer's USBPRINT interface and return the reply text. Raises OSError / NoPjl."""
    if sys.platform != "win32":
        raise OSError("chỉ hỗ trợ Windows")
    deadline = time.monotonic() + timeout        # started before enumeration: the whole query fits the caller's wall
    cands = enumerate_usbprint()
    pick = pick_interface(cands, port, model_token(model, printer))
    if pick is None:
        raise OSError("không tìm thấy giao diện USB của máy in (%d giao diện USBPRINT)" % len(cands))
    if time.monotonic() >= deadline:
        raise OSError("liệt kê thiết bị USB quá lâu")
    return talk(pick["path"], PJL_QUERY, timeout, force, deadline)


def enumerate_usbprint() -> List[Dict[str, Any]]:  # pragma: no cover - needs Windows
    import ctypes
    from ctypes import wintypes as w
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)

    class GUID(ctypes.Structure):
        _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]

    class IFDATA(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("guid", GUID), ("Flags", w.DWORD), ("Reserved", ctypes.c_void_p)]

    class DEVINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("guid", GUID), ("DevInst", w.DWORD), ("Reserved", ctypes.c_void_p)]

    guid = GUID(0x28d78fad, 0x5a12, 0x11d1, (ctypes.c_ubyte * 8)(0xae, 0x5b, 0x00, 0x00, 0xf8, 0x03, 0xa8, 0xc2))
    ptr = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.restype = ptr
    setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.POINTER(GUID), w.LPCWSTR, w.HWND, w.DWORD]
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [ptr, ptr, ctypes.POINTER(GUID), w.DWORD, ctypes.POINTER(IFDATA)]
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [ptr, ctypes.POINTER(IFDATA), ptr, w.DWORD,
                                                          ctypes.POINTER(w.DWORD), ctypes.POINTER(DEVINFO)]
    setupapi.SetupDiOpenDeviceInterfaceRegKey.restype = ptr
    setupapi.SetupDiOpenDeviceInterfaceRegKey.argtypes = [ptr, ctypes.POINTER(IFDATA), w.DWORD, w.DWORD]
    setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [ptr, ctypes.POINTER(DEVINFO), w.DWORD, ctypes.POINTER(w.DWORD),
                                                           ptr, w.DWORD, ctypes.POINTER(w.DWORD)]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ptr]
    advapi.RegQueryValueExW.argtypes = [ptr, w.LPCWSTR, ptr, ctypes.POINTER(w.DWORD), ptr, ctypes.POINTER(w.DWORD)]
    advapi.RegCloseKey.argtypes = [ptr]

    DIGCF_PRESENT, DIGCF_DEVICEINTERFACE, KEY_READ, DIREG_DEV = 0x2, 0x10, 0x20019, 0x1
    SPDRP_HARDWAREID, SPDRP_COMPATIBLEIDS = 0x1, 0x2
    INVALID = ptr(-1).value
    hdev = setupapi.SetupDiGetClassDevsW(ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if hdev in (None, INVALID):
        raise OSError("SetupDiGetClassDevs thất bại (%d)" % ctypes.get_last_error())
    out: List[Dict[str, Any]] = []
    try:
        i = 0
        while i < 32:
            ifd = IFDATA()
            ifd.cbSize = ctypes.sizeof(IFDATA)
            if not setupapi.SetupDiEnumDeviceInterfaces(hdev, None, ctypes.byref(guid), i, ctypes.byref(ifd)):
                break
            i += 1
            need = w.DWORD(0)
            di = DEVINFO()
            di.cbSize = ctypes.sizeof(DEVINFO)
            setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifd), None, 0, ctypes.byref(need), None)
            buf = ctypes.create_string_buffer(max(need.value, 8))
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W: cbSize = 8 on 64-bit, 6 on 32-bit; DevicePath follows the DWORD
            ctypes.cast(buf, ctypes.POINTER(w.DWORD))[0] = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, ctypes.byref(ifd), buf, need.value, None, ctypes.byref(di)):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            port, ids = "", ""
            hk = setupapi.SetupDiOpenDeviceInterfaceRegKey(hdev, ctypes.byref(ifd), 0, KEY_READ)
            if hk not in (None, INVALID):
                try:
                    for name in ("Port Description", "Port Number"):
                        typ, sz = w.DWORD(0), w.DWORD(0)
                        vb = ctypes.create_string_buffer(256)
                        sz = w.DWORD(256)
                        if advapi.RegQueryValueExW(hk, name, None, ctypes.byref(typ), vb, ctypes.byref(sz)) == 0:
                            if typ.value == 4:      # REG_DWORD
                                port = port or "USB%03d" % int.from_bytes(vb.raw[:4], "little")
                            elif typ.value in (1, 2):
                                v = vb.raw[:sz.value].decode("utf-16-le", "ignore").strip("\x00 ")
                                port = port or (v if v.upper().startswith("USB") else "")
                finally:
                    advapi.RegCloseKey(hk)
            for prop in (SPDRP_HARDWAREID, SPDRP_COMPATIBLEIDS):
                pb = ctypes.create_string_buffer(1024)
                typ, sz = w.DWORD(0), w.DWORD(0)
                if setupapi.SetupDiGetDeviceRegistryPropertyW(hdev, ctypes.byref(di), prop, ctypes.byref(typ), pb, 1024, ctypes.byref(sz)):
                    ids += " " + pb.raw[:sz.value].decode("utf-16-le", "ignore").replace("\x00", " ")
            out.append({"path": path, "port": port, "ids": ids.strip()})
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return out


_LEAKED: List[Any] = []   # kernel may still write into these (a cancel that never completed): never freed


def talk(path: str, payload: bytes, timeout: float, force: bool = False, deadline: Optional[float] = None) -> str:  # pragma: no cover - needs Windows
    """Open the interface, check its IEEE-1284 id lists PJL (unless `force`), drain stale input, write the query and read
    the reply, all overlapped under one hard deadline. Raises OSError / NoPjl / Fatal."""
    import ctypes
    from ctypes import wintypes as w
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.c_void_p

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [("Internal", ptr), ("InternalHigh", ptr), ("Offset", w.DWORD), ("OffsetHigh", w.DWORD), ("hEvent", w.HANDLE)]

    k32.CreateFileW.restype = ptr
    k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ptr, w.DWORD, w.DWORD, ptr]
    k32.CreateEventW.restype = ptr
    k32.CreateEventW.argtypes = [ptr, w.BOOL, w.BOOL, w.LPCWSTR]
    k32.WriteFile.argtypes = [ptr, ptr, w.DWORD, ptr, ctypes.POINTER(OVERLAPPED)]
    k32.ReadFile.argtypes = [ptr, ptr, w.DWORD, ptr, ctypes.POINTER(OVERLAPPED)]
    k32.DeviceIoControl.argtypes = [ptr, w.DWORD, ptr, w.DWORD, ptr, w.DWORD, ptr, ctypes.POINTER(OVERLAPPED)]
    k32.WaitForSingleObject.argtypes = [ptr, w.DWORD]
    k32.GetOverlappedResult.argtypes = [ptr, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(w.DWORD), w.BOOL]
    k32.CancelIoEx.argtypes = [ptr, ctypes.POINTER(OVERLAPPED)]
    k32.CloseHandle.argtypes = [ptr]
    k32.ResetEvent.argtypes = [ptr]
    gore = getattr(k32, "GetOverlappedResultEx", None)       # Windows 8+; Win7 falls back to WaitForSingleObject
    if gore is not None:
        gore.argtypes = [ptr, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(w.DWORD), w.DWORD, w.BOOL]
    GENERIC_RW, SHARE_RW, OPEN_EXISTING, FLAG_OVERLAPPED = 0xC0000000, 0x3, 3, 0x40000000
    ERROR_IO_PENDING, WAIT_OBJECT_0 = 997, 0
    IOCTL_1284 = 0x220034          # IOCTL_USBPRINT_GET_1284_ID
    INVALID = ptr(-1).value
    if deadline is None:
        deadline = time.monotonic() + timeout
    grace_ms = int(cancel_grace(timeout) * 1000)
    h = k32.CreateFileW(path, GENERIC_RW, SHARE_RW, None, OPEN_EXISTING, FLAG_OVERLAPPED, None)
    if h in (None, INVALID):
        raise OSError("không mở được thiết bị USB (lỗi %d; bình thường khi spooler đang giữ cổng)" % ctypes.get_last_error())
    ev = k32.CreateEventW(None, True, False, None)
    if not ev:
        err = ctypes.get_last_error()
        k32.CloseHandle(h)
        raise OSError("CreateEventW thất bại (%d)" % err)
    stuck = []

    def op(kind: str, buf, size: int, wait_s: float) -> Optional[int]:
        """One overlapped call. Returns bytes transferred, or None when it timed out and was cancelled cleanly."""
        ov = OVERLAPPED()
        ov.hEvent = ev
        k32.ResetEvent(ev)
        n = w.DWORD(0)
        if kind == "r":
            ok = k32.ReadFile(h, buf, size, None, ctypes.byref(ov))
        elif kind == "w":
            ok = k32.WriteFile(h, buf, size, None, ctypes.byref(ov))
        else:
            ok = k32.DeviceIoControl(h, IOCTL_1284, None, 0, buf, size, None, ctypes.byref(ov))
        if not ok and ctypes.get_last_error() != ERROR_IO_PENDING:
            raise OSError("I/O USB lỗi %d" % ctypes.get_last_error())
        if k32.WaitForSingleObject(ev, max(0, int(wait_s * 1000))) != WAIT_OBJECT_0:
            k32.CancelIoEx(h, ctypes.byref(ov))
            if gore is not None:
                got = bool(gore(h, ctypes.byref(ov), ctypes.byref(n), grace_ms, False))
                done = got or ctypes.get_last_error() != 258          # 258 = WAIT_TIMEOUT: still not completed
            else:
                done = k32.WaitForSingleObject(ev, grace_ms) == WAIT_OBJECT_0
                got = done and bool(k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(n), False))
            if not done:   # the kernel may still write into ov / buf / ev: leak them on purpose, but free the port
                _LEAKED.append((ov, buf, ev))
                stuck.append(1)
                k32.CloseHandle(h)
                raise Fatal("hủy I/O USB không hoàn tất — để rò bộ nhớ có chủ ý và tắt PJL")
            if got and n.value:
                return n.value            # it completed just as we cancelled: keep the bytes
            if kind == "w":
                raise OSError("hết giờ khi ghi vào máy in")
            return None
        if not k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(n), False):
            raise OSError("I/O USB lỗi %d" % ctypes.get_last_error())
        return n.value

    def read(remaining: float) -> bytes:
        rb = ctypes.create_string_buffer(1024)
        n = op("r", rb, 1024, remaining)
        return rb.raw[:n] if n else b""

    try:
        if not force:
            ib = ctypes.create_string_buffer(1024)
            n = op("i", ib, 1024, min(1.0, max(0.1, deadline - time.monotonic())))
            verdict = ieee1284_pjl(ieee1284_text(ib.raw[:n])) if n else None
            if verdict is False:
                raise NoPjl("IEEE-1284 id không liệt kê PJL")
            if verdict is None:
                raise IdUnreadable("không đọc được IEEE-1284 id")
        drain(lambda t: read(min(t, 0.1)))
        op("w", ctypes.create_string_buffer(payload, len(payload)), len(payload), max(0.1, deadline - time.monotonic()))
        data = read_loop(read, deadline)
        if not data:
            raise OSError("máy in không trả lời PJL")
        return data.decode("latin-1", "replace")
    finally:
        if not stuck:
            k32.CloseHandle(ev)
            k32.CloseHandle(h)


def diagnostic_line(probe: Optional["PjlProbe"], printer: str, port: str, model: str = "") -> Tuple[str, str]:
    """(status, text) for the diagnostics check through the probe's own path (fresh attempt, ignores the interval)."""
    try:
        if probe is None:
            raw = query_usb(printer, port, model)
        else:
            raw = probe.opener(printer, port, model, IO_TIMEOUT)
        r = parse_reply(raw)
        return "ok", "@PJL INFO STATUS -> CODE=%s DISPLAY=%r ONLINE=%s | thô: %r" % (
            r["code"], r["display"], r["online"], (raw or "")[:200])
    except Exception as e:
        return "info", "@PJL INFO STATUS không đọc được: %s" % str(e)[:200]
