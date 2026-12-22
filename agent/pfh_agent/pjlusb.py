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
EXACT = {10006: "toner-low", 30016: "toner-low", 40021: "door-open", 40022: "media-jam", 40038: "attention",
         40310: "attention"}
# (regex on lower-cased DISPLAY, reason), most specific first
KEYWORDS = (
    (re.compile(r"replace\s+toner|toner\s+(empty|end|out)|no\s+toner|out\s+of\s+toner|toner\s+error"), "toner-empty"),
    (re.compile(r"toner\s+low|low\s+toner|near.*toner|toner.*(low|near)"), "toner-low"),
    (re.compile(r"jam"), "media-jam"),
    (re.compile(r"no\s+paper|paper\s+(out|empty)|out\s+of\s+paper|load\s+paper|add\s+paper|tray\s+empty|paper\s+needed"), "media-empty"),
    (re.compile(r"cover|door"), "door-open"),
    (re.compile(r"drum|replace|service|error"), "attention"),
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
    for rx, reason in KEYWORDS:
        if rx.search(disp):
            return [reason]
    if code in EXACT:
        return [EXACT[code]]
    if 41000 <= code < 42000:
        return ["media-empty"]
    if 42000 <= code < 43000:
        return ["media-jam"]
    if 40000 < code < 50000:
        return ["attention"]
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

class PjlProbe:
    """Rate-limited, never-raising PJL status source. `opener(printer, port, model) -> reply text` raises OSError on failure;
    `busy(printer) -> bool` says a job is printing / queued on that printer (then no query is made)."""

    def __init__(self, enabled: bool = True, opener: Optional[Callable[[str, str, str], str]] = None,
                 busy: Optional[Callable[[str], bool]] = None, clock: Callable[[], float] = time.monotonic):
        self.enabled = enabled
        self.opener = opener or query_usb
        self.busy = busy or (lambda _p: False)
        self.clock = clock
        self._state: Dict[str, Dict[str, Any]] = {}
        self.last: Dict[str, Dict[str, Any]] = {}   # printer -> {"at", "raw"|"error"} for diagnostics

    def reasons(self, printer: str, port: str, model: str = "") -> List[str]:
        r = self.query(printer, port, model)
        return reasons_from_reply(r) if r else []

    def query(self, printer: str, port: str, model: str = "") -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None
        try:
            if self.busy(printer):
                return None   # never interleave with the spooler
            now = self.clock()
            st = self._state.setdefault(printer, {"fails": 0, "next": 0.0, "reply": None, "at": 0.0, "logged": False})
            if st["reply"] is not None and now - st["at"] < MIN_INTERVAL:
                return st["reply"]
            if now < st["next"]:
                return None
            try:
                raw = self.opener(printer, port, model)
                reply = parse_reply(raw)
                if reply["code"] is None:
                    raise OSError("không có CODE= trong trả lời PJL: %r" % (raw or "")[:80])
            except Exception as e:   # includes OSError / ctypes errors: fall back silently to the other sources
                st["fails"] += 1
                st["next"] = now + min(BACKOFF_MIN * 2 ** (st["fails"] - 1), BACKOFF_MAX)
                st["reply"] = None
                self.last[printer] = {"at": time.time(), "error": str(e)[:160]}
                if not st["logged"]:
                    st["logged"] = True
                    log.info("PJL %s: không đọc được qua USB (%s) — dùng trạng thái của spooler/WMI; lần sau sẽ chỉ ghi DEBUG", printer, e)
                else:
                    log.debug("PJL %s: %s", printer, e)
                return None
            st.update(fails=0, next=0.0, reply=reply, at=now, logged=False)
            self.last[printer] = {"at": time.time(), "raw": (raw or "")[:300]}
            log.debug("PJL %s: %s", printer, reply)
            return reply
        except Exception as e:  # pragma: no cover - belt and braces
            log.debug("PJL %s: %s", printer, e)
            return None


# ------------------------------------------------------------------ Windows ctypes layer (untested off Windows)

def query_usb(printer: str, port: str, model: str = "") -> str:
    """Send the PJL query to the printer's USBPRINT interface and return the reply text. Raises OSError."""
    if sys.platform != "win32":
        raise OSError("chỉ hỗ trợ Windows")
    cands = enumerate_usbprint()
    pick = pick_interface(cands, port, model_token(model, printer))
    if pick is None:
        raise OSError("không tìm thấy giao diện USB của máy in (%d giao diện USBPRINT)" % len(cands))
    return talk(pick["path"], PJL_QUERY, IO_TIMEOUT)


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


def talk(path: str, payload: bytes, timeout: float) -> str:  # pragma: no cover - needs Windows
    """Overlapped write + read on the interface with a hard overall deadline. Raises OSError."""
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
    k32.WaitForSingleObject.argtypes = [ptr, w.DWORD]
    k32.GetOverlappedResult.argtypes = [ptr, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(w.DWORD), w.BOOL]
    k32.CancelIoEx.argtypes = [ptr, ctypes.POINTER(OVERLAPPED)]
    k32.CloseHandle.argtypes = [ptr]
    k32.ResetEvent.argtypes = [ptr]
    GENERIC_RW, SHARE_RW, OPEN_EXISTING, FLAG_OVERLAPPED = 0xC0000000, 0x3, 3, 0x40000000
    ERROR_IO_PENDING, WAIT_OBJECT_0 = 997, 0
    INVALID = ptr(-1).value
    deadline = time.monotonic() + timeout
    h = k32.CreateFileW(path, GENERIC_RW, SHARE_RW, None, OPEN_EXISTING, FLAG_OVERLAPPED, None)
    if h in (None, INVALID):
        raise OSError("không mở được thiết bị USB (lỗi %d; bình thường khi spooler đang giữ cổng)" % ctypes.get_last_error())
    ev = k32.CreateEventW(None, True, False, None)
    try:
        def io(read: bool, buf) -> int:
            ov = OVERLAPPED()
            ov.hEvent = ev
            k32.ResetEvent(ev)
            n = w.DWORD(0)
            fn = k32.ReadFile if read else k32.WriteFile
            ok = fn(h, buf, len(buf), None, ctypes.byref(ov))
            if not ok and ctypes.get_last_error() != ERROR_IO_PENDING:
                raise OSError("I/O USB lỗi %d" % ctypes.get_last_error())
            left = max(0, int((deadline - time.monotonic()) * 1000))
            if k32.WaitForSingleObject(ev, left) != WAIT_OBJECT_0:
                k32.CancelIoEx(h, ctypes.byref(ov))
                k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(n), True)
                if read:
                    return 0
                raise OSError("hết giờ khi ghi vào máy in")
            if not k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(n), False):
                raise OSError("I/O USB lỗi %d" % ctypes.get_last_error())
            return n.value
        io(False, ctypes.create_string_buffer(payload, len(payload)))
        data = b""
        while time.monotonic() < deadline and b"\x0c" not in data and len(data) < 8192:
            rb = ctypes.create_string_buffer(1024)
            n = io(True, rb)
            if n == 0:
                break
            data += rb.raw[:n]
        if not data:
            raise OSError("máy in không trả lời PJL")
        return data.decode("latin-1", "replace")
    finally:
        k32.CloseHandle(ev)
        k32.CloseHandle(h)


def diagnostic_line(probe: Optional["PjlProbe"], printer: str, port: str, model: str = "") -> Tuple[str, str]:
    """(status, text) for the diagnostics check: the raw reply or the error, with one fresh attempt (ignores backoff)."""
    try:
        raw = (probe.opener if probe else query_usb)(printer, port, model)
        r = parse_reply(raw)
        return "ok", "@PJL INFO STATUS -> CODE=%s DISPLAY=%r ONLINE=%s | thô: %r" % (
            r["code"], r["display"], r["online"], (raw or "")[:200])
    except Exception as e:
        return "info", "@PJL INFO STATUS không đọc được: %s" % str(e)[:200]
