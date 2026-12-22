"""CUPS backend (Linux + macOS): detection, auto-setup of USB Brother queues, printing."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from .. import printerstatus
from ..capabilities import (capabilities_from_ppd, empty_capabilities, gray_choice, parse_lpoptions_l,
                            ppd_option, resolution_for_quality)
from .base import Backend, BackendError, make_test_pdf, normalize_options, preprocessed_set

log = logging.getLogger("pfh_agent.cups")

ENV = {**os.environ, "LC_ALL": "C", "LANG": "C"}
BROTHER_VID = "04f9"
SCAN_INTERVAL = 10.0
# Names accepted for printing (existing CUPS queues may contain '.' and '@').
PRINTER_NAME_RE = re.compile(r"^[A-Za-z0-9_.@][A-Za-z0-9_.@-]{0,126}$")
# Strict names for queues we create ourselves.
QUEUE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_.@][A-Za-z0-9_.@-]*-\d+$")
NODRIVER_PREFIX = "nodriver:"
DRIVER_CACHE_TTL = 30 * 60.0
CAPS_TTL = 5 * 60.0
CAPS_FAIL_TTL = 30.0
FAIL_BACKOFF = 10 * 60.0
NO_PRINTER_DRIVER_MSG = "Máy in chưa có driver"
PAGE_RANGES_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
GENERIC_NOTE = "Driver chung brlaser — nếu in lỗi hãy cài driver chính hãng Brother"


# ------------------------------------------------------------------ process helper

def run(args: List[str], timeout: int = 30, check: bool = True) -> Tuple[int, str, str]:
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=ENV)
    except FileNotFoundError:
        raise BackendError("Không tìm thấy lệnh %s (CUPS chưa được cài?)" % args[0])
    except subprocess.TimeoutExpired:
        raise BackendError("Lệnh %s quá thời gian chờ" % args[0])
    if check and p.returncode != 0:
        msg = (p.stderr or p.stdout).strip()
        if "No destinations added" in msg:
            return 0, "", ""
        raise BackendError(msg or "%s lỗi (mã %d)" % (args[0], p.returncode))
    return p.returncode, p.stdout, p.stderr


# ------------------------------------------------------------------ pure parsers

def parse_job_block(text: str, handle: str) -> Optional[Tuple[str, str]]:
    """Parse `lpstat -l -o QUEUE` output -> (status message, alerts) of job `handle`,
    or None if the job does not appear in the output."""
    status = alerts = ""
    inside = found = False
    for line in text.splitlines():
        if line and not line[0].isspace():
            inside = line.split()[0] == handle
            found = found or inside
            continue
        if not inside:
            continue
        t = line.strip()
        if t.startswith("Status:"):
            status = t[len("Status:"):].strip()
        elif t.startswith("Alerts:"):
            alerts = t[len("Alerts:"):].strip()
    return (status, alerts) if found else None


LPQ_HEAD_RE = re.compile(r"^\S+:\s+\S+\s+\[job (\d+) [^\]]*\]")


def parse_lpq_jobs(text: str) -> Dict[int, str]:
    """Parse `LC_ALL=C lpq -l -P QUEUE` -> {job number: text of the job's detail lines (file names)}.
    Header lines look like 'root: active   [job 5 localhost]'; the indented lines that follow carry the
    document name ('doc.pdf [pfh:abc]   1024 bytes')."""
    jobs: Dict[int, str] = {}
    cur: Optional[int] = None
    for line in (text or "").splitlines():
        m = LPQ_HEAD_RE.match(line)
        if m:
            cur = int(m.group(1))
            jobs[cur] = ""
        elif cur is not None and line[:1] in (" ", "\t") and line.strip():
            jobs[cur] = (jobs[cur] + " " + line.strip()).strip()
        elif line.strip():
            cur = None
    return jobs


def verify_job_tag(handle: str, job_id: str) -> bool:
    """True only if CUPS job `handle` (QUEUE-N) demonstrably carries our '[pfh:<job_id>]' tag: found in
    lpq with the tag, or (not listed any more) present in the completed list. Mismatch -> False."""
    if not job_id or not JOB_ID_RE.match(handle or ""):
        return False
    queue, num = handle.rsplit("-", 1)
    try:
        _, out, _ = run(["lpq", "-l", "-P", queue], check=False)
        jobs = parse_lpq_jobs(out)
        if int(num) in jobs:
            return ("[pfh:%s]" % job_id) in jobs[int(num)]
        _, out, _ = run(["lpstat", "-W", "completed", "-l", "-o", queue], check=False)
        return parse_job_block(out, handle) is not None  # finished: final state only, never acted upon
    except BackendError as e:
        log.warning("Không xác minh được job %s: %s", handle, e)
        return False


def parse_job_details(text: str, handle: str) -> Tuple[str, str]:
    return parse_job_block(text, handle) or ("", "")


CANCELED_MSG = "Lệnh in bị hủy/hủy bỏ trên máy in"


def classify_job(status: str, alerts: str, active: bool) -> Tuple[str, str]:
    """Map a job's lpstat Status/Alerts to (state, message). active = still in not-completed."""
    a = (alerts or "").lower()
    if any(k in a for k in ("cancel", "abort", "completed-with-errors")):
        return "failed", status or CANCELED_MSG
    if active and "hold" in a:
        return "failed", status or "Lệnh in đang bị giữ (held) trên máy in"
    if active:
        return "printing", ""
    return "completed", ""


def job_details(handle: str) -> Tuple[str, str]:
    """lpstat -o only accepts destination names, so query the job's queue and filter."""
    if not JOB_ID_RE.match(handle or ""):
        return "", ""
    queue = handle.rsplit("-", 1)[0]
    _, out, _ = run(["lpstat", "-l", "-o", queue], check=False)
    return parse_job_details(out, handle)


def completed_job_details(handle: str) -> Optional[Tuple[str, str]]:
    if not JOB_ID_RE.match(handle or ""):
        return None
    queue = handle.rsplit("-", 1)[0]
    _, out, _ = run(["lpstat", "-W", "completed", "-l", "-o", queue], check=False)
    return parse_job_block(out, handle)


def parse_lpstat_p(text: str) -> List[Dict[str, str]]:
    printers: List[Dict[str, str]] = []
    cur = None
    for line in text.splitlines():
        m = re.match(r"printer (\S+) (.*)$", line)
        if m:
            name, rest = m.group(1), m.group(2)
            if rest.startswith("is idle"):
                state = "idle"
            elif rest.startswith("now printing"):
                state = "printing"
            elif "disabled" in rest:
                state = "stopped"
            else:
                state = "unknown"
            cur = {"name": name, "state": state, "message": ""}
            printers.append(cur)
        elif cur is not None and line[:1] in ("\t", " "):
            t = line.strip()
            if t:
                cur["message"] = (cur["message"] + " " + t).strip()
    return printers


def parse_lpstat_v(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r"device for (\S+): (.+)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def parse_lpstat_d(text: str) -> Optional[str]:
    m = re.search(r"system default destination: (\S+)", text)
    return m.group(1) if m else None


def parse_lpinfo_v(text: str) -> List[Dict[str, str]]:
    devs: List[Dict[str, str]] = []
    cur = None
    for line in text.splitlines():
        line = line.strip()
        m = re.match(r"Device: uri = (.+)$", line)
        if m:
            cur = {"uri": m.group(1), "class": "", "info": "", "make_and_model": ""}
            devs.append(cur)
            continue
        m = re.match(r"(class|info|make-and-model) = (.*)$", line)
        if m and cur is not None:
            cur[m.group(1).replace("-", "_")] = m.group(2)
    return [d for d in devs if "://" in d["uri"]]


def parse_lpinfo_m(text: str) -> List[Tuple[str, str]]:
    out = []
    for line in text.splitlines():
        parts = line.strip().split(" ", 1)
        if len(parts) == 2 and parts[0]:
            out.append((parts[0], parts[1].strip()))
    return out


def parse_lsusb(text: str) -> List[Dict[str, str]]:
    out = []
    for line in text.splitlines():
        m = re.match(r"Bus (\d+) Device (\d+): ID ([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\s*(.*)$", line.strip())
        if m and m.group(3).lower() == BROTHER_VID:
            out.append({"bus": m.group(1), "device": m.group(2),
                        "vid": m.group(3).lower(), "pid": m.group(4).lower(),
                        "desc": m.group(5).strip()})
    return out


def parse_printer_make_model(text: str) -> str:
    m = re.search(r"printer-make-and-model=(?:'([^']*)'|(\S+))", text)
    return (m.group(1) or m.group(2)) if m else ""


# ------------------------------------------------------------------ model / driver logic

def normalize_model(s: str) -> str:
    """'Brother HL-L2321D series' / 'HL-L2321D%20series' -> 'HL-L2321D'."""
    s = unquote(s or "").replace("_", " ")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\b(brother|series|printer|laser|usb)\b", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -,")
    return s


def _compact(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", s.upper())


def is_ptouch_model(model: str) -> bool:
    return bool(re.match(r"^(QL|PT|TD|RJ)\s*-?\s*\d", normalize_model(model).upper()))


def is_laser_model(model: str) -> bool:
    """Brother mono/colour laser (HL-L2321D, DCP-L2520D, MFC-L2700DW, HL-2240, DCP-7030, MFC-7360).
    Not inkjets (DCP-T/J, MFC-J/T, classic DCP-145C) nor label/mobile (QL/PT/TD/RJ)."""
    m = normalize_model(model).upper()
    if not re.match(r"^(HL|DCP|MFC)\s*-?\s*(L\d|\d)", m):
        return False
    if re.match(r"^(DCP|MFC)\s*-?\s*\d{3}CW?\b", m):  # classic inkjets: DCP-145C, MFC-290C
        return False
    return True


def no_driver_message(model: str) -> str:
    return ("Chưa có driver cho %s. Hãy cài driver chính hãng Brother (Linux: support.brother.com) "
            "rồi agent sẽ tự nhận queue." % (normalize_model(model) or model or "máy in này"))


def choose_driver(model: str, drivers: List[Tuple[str, str]],
                  everywhere_ok: bool = False) -> Tuple[Optional[str], str]:
    """Pick a PPD/driver id. Returns (driver_id_or_None, note)."""
    key = _compact(normalize_model(model))
    cands = []
    for did, desc in drivers:
        if did in ("everywhere", "raw"):
            continue
        if len(key) >= 3 and re.search(r"(?<![A-Z0-9])" + re.escape(key) + r"(?![A-Z0-9])",
                                       desc.upper().replace("-", "")):
            cands.append((did, desc))
    if cands:
        def rank(c):
            did = c[0].lower()
            blob = (c[0] + " " + c[1]).lower()
            if is_ptouch_model(model):
                return (0 if "ptouch" in blob else 1, 0 if did.startswith("drv:") else 1)
            return (0 if "brlaser" in blob else 1, 0 if did.startswith("drv:") else 1)
        cands.sort(key=rank)
        return cands[0][0], ""
    ids = [d for d, _ in drivers]
    if everywhere_ok and "everywhere" in ids:
        return "everywhere", "Driverless (IPP Everywhere)"
    if not is_laser_model(model):
        return None, no_driver_message(model)
    br = [d for d in ids if "brlaser" in d.lower()]
    if br:
        pref = "drv:///brlaser.drv/br7030.ppd"
        return (pref if pref in br else br[0]), GENERIC_NOTE
    return None, no_driver_message(model)


def sanitize_queue_name(model: str, existing: set) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", normalize_model(model)).strip("_")
    name = ("Brother_" + base) if base else "Brother_Printer"
    name = name[:56]
    cand, i = name, 2
    while cand in existing:
        cand = "%s_%d" % (name, i)
        i += 1
    return cand


def uri_key(uri: str) -> str:
    return unquote(uri or "").strip().lower()


def usb_identity(uri: str) -> Optional[Tuple[str, str]]:
    """usb://Brother/HL-L2321D%20series?serial=ABC -> ('brother/hl-l2321d series', 'abc')."""
    u = unquote(uri or "").strip().lower()
    if not u.startswith("usb://"):
        return None
    rest = u[len("usb://"):]
    path, _, query = rest.partition("?")
    path = re.sub(r"\s+", " ", path.strip("/"))
    serial = ""
    for part in query.split("&"):
        k, _, v = part.partition("=")
        if k == "serial":
            serial = v.strip()
    return path, serial


def same_usb_device(a: str, b: str, same_model_count: int = 1) -> bool:
    """Same physical device? A serial-less side only matches when exactly one device of that
    model is present (`same_model_count`); with several identical models it is ambiguous -> False."""
    ia, ib = usb_identity(a), usb_identity(b)
    if ia is None or ib is None or ia[0] != ib[0]:
        return False
    if ia[1] and ib[1]:
        return ia[1] == ib[1]
    return same_model_count <= 1


def find_existing_queue(uri: str, queues: Dict[str, str], same_model_count: int = 1) -> Optional[str]:
    """Name of an existing CUPS queue that already serves device `uri`."""
    key = uri_key(uri)
    for name, quri in queues.items():
        if uri_key(quri) == key:
            return name
    for name, quri in queues.items():
        if same_usb_device(uri, quri, same_model_count):
            return name
    return None


def check_printer_id(printer: str) -> None:
    if (printer or "").startswith(NODRIVER_PREFIX):
        raise BackendError(NO_PRINTER_DRIVER_MSG)
    if not PRINTER_NAME_RE.match(printer or ""):
        raise BackendError("Tên máy in không hợp lệ")


def model_from_device(dev: Dict[str, str]) -> str:
    mm = dev.get("make_and_model") or ""
    if mm and mm.lower() not in ("unknown", ""):
        return mm
    if dev.get("info"):
        return dev["info"]
    return urlparse(dev["uri"]).path.lstrip("/") or "Printer"


def is_brother_device(dev: Dict[str, str]) -> bool:
    return (dev["uri"].lower().startswith("usb://brother")
            or "brother" in (dev.get("make_and_model") or "").lower())


def connection_of(uri: str) -> str:
    u = (uri or "").lower()
    if u.startswith("usb:"):
        return "usb"
    if u.startswith(("ipp:", "ipps:", "socket:", "lpd:", "dnssd:", "http:", "https:", "smb:")):
        return "network"
    return "other"


def tagged_title(title: str, job_id: str = "") -> str:
    """Human title carrying the hub job id: 'file.pdf [pfh:<id>]' (total <= 200 chars)."""
    title = (title or "upload").replace("\n", " ")
    if not job_id:
        return title[:200]
    tag = " [pfh:%s]" % job_id
    return title[:max(0, 200 - len(tag))] + tag


QUALITY_LEVEL = {"draft": "3", "normal": "4", "high": "5"}


def build_lp_args(printer: str, path: str, title: str, options: Dict[str, Any],
                  preprocessed: Optional[List[str]] = None,
                  ppd: Optional[Dict[str, Dict[str, Any]]] = None) -> List[str]:
    """`lp` argv per CONTRACT-v2 section 3. Options listed in `preprocessed` were applied by the hub.
    `ppd` = parse_lpoptions_l() of the queue (None = unknown: PPD-dependent options are skipped)."""
    o = normalize_options(options)
    skip = preprocessed_set(preprocessed)
    check_printer_id(printer)
    args = ["lp", "-d", printer, "-t", (title or "upload")[:200], "-n", str(o["copies"])]
    if o["copies"] > 1:
        args += ["-o", "collate=" + ("true" if o["collate"] else "false")]
    args += ["-o", "sides=" + o["duplex"]]
    if o["color"] in ("monochrome", "color"):
        args += ["-o", "print-color-mode=" + o["color"]]
        gray = gray_choice(ppd)
        if o["color"] == "monochrome" and gray:
            args += ["-o", "ColorModel=" + gray]
    if o["page_ranges"] and "page_ranges" not in skip:
        if not PAGE_RANGES_RE.match(o["page_ranges"]):
            raise BackendError("Khoảng trang không hợp lệ: %s" % o["page_ranges"])
        args += ["-o", "page-ranges=" + o["page_ranges"]]
    if o["page_set"] in ("odd", "even") and "page_set" not in skip:
        args += ["-o", "page-set=" + o["page_set"]]
    if o["reverse"] and "reverse" not in skip:
        args += ["-o", "outputorder=reverse"]
    args += ["-o", "media=" + o["media"]]
    if o["orientation"] in ("portrait", "landscape") and "orientation" not in skip:
        args += ["-o", "orientation-requested=%d" % (3 if o["orientation"] == "portrait" else 4)]
    if o["pages_per_sheet"] > 1 and "pages_per_sheet" not in skip:
        args += ["-o", "number-up=%d" % o["pages_per_sheet"]]
    if "scaling" not in skip:
        if o["scaling"] == "fit":
            args += ["-o", "fit-to-page", "-o", "print-scaling=fit"]
        elif o["scaling"] == "actual":
            args += ["-o", "print-scaling=none"]
        elif o["scaling"] == "fill":
            args += ["-o", "print-scaling=fill"]
        elif o["scaling"] == "custom":
            args += ["-o", "natural-scaling=%d" % o["scale_percent"]]
    args += ["-o", "print-quality=" + QUALITY_LEVEL[o["quality"]]]
    res = resolution_for_quality(ppd, o["quality"])
    if res:
        args += ["-o", "%s=%s" % res]
    if o["tray"]:
        slot = ppd_option(ppd, "InputSlot")
        if slot and o["tray"] in slot["choices"]:
            args += ["-o", "InputSlot=" + o["tray"]]
        else:
            log.warning("Khay %r không có trong PPD — bỏ qua", o["tray"])
    return args + ["--", path]


# ------------------------------------------------------------------ backend

class NoDriverError(BackendError):
    """No suitable driver: surfaced to the user as a no_driver pseudo printer."""


class CupsBackend(Backend):
    def __init__(self, only_brother: bool = True, auto_setup: bool = True):
        self.only_brother = only_brother
        self.auto_setup = auto_setup
        self._lock = threading.Lock()              # guards the shared state below (held briefly only)
        self._last_scan = 0.0
        self._scan_running = False
        self._notes: Dict[str, str] = {}          # queue -> note (generic driver etc.)
        self._problems: Dict[str, Dict[str, str]] = {}  # id -> pseudo printer (no_driver)
        self._model_cache: Dict[str, str] = {}
        self._warned_perm = False
        self._lsusb_missing: List[Dict[str, str]] = []
        self._meta: Dict[str, Dict[str, Any]] = {}  # job handle -> {job_id, queue, submitted_at}
        self._msgs: Dict[str, str] = {}           # job handle -> last failure message
        self._ppd_cache: Dict[str, Tuple[float, Optional[Dict[str, Dict[str, Any]]], Dict[str, Any]]] = {}
        # auto-setup cost control
        self._drivers: List[Tuple[str, str]] = []
        self._drivers_at = 0.0
        self._driver_uris: set = set()            # URIs the driver cache has been refreshed for
        self._fail: Dict[str, Tuple[float, Dict[str, str]]] = {}  # uri_key -> (retry_at, problem)

    # ---- detection / setup
    def _detect_usb(self) -> Optional[List[Dict[str, str]]]:
        rc, out, err = run(["lpinfo", "--include-schemes", "usb", "-l", "-v"], timeout=60, check=False)
        if rc != 0:
            if not self._warned_perm:
                log.warning("lpinfo lỗi (%s) — cần root để dò USB; chỉ dùng hàng đợi CUPS có sẵn.",
                            (err or out).strip()[:200])
                self._warned_perm = True
            return None
        return [d for d in parse_lpinfo_v(out) if d["uri"].lower().startswith("usb://")]

    def _everywhere_ok(self, uri: str) -> bool:
        return uri.lower().startswith(("ipp:", "ipps:")) or shutil.which("driverless") is not None and \
            uri.lower().startswith(("ipp", "dnssd"))

    def _get_drivers(self, uri: str) -> List[Tuple[str, str]]:
        """Cached `lpinfo -m`: refreshed every 30 min or when a new device URI shows up."""
        key = uri_key(uri)
        with self._lock:
            fresh = (self._drivers and time.time() - self._drivers_at < DRIVER_CACHE_TTL
                     and key in self._driver_uris)
            if fresh:
                return list(self._drivers)
        try:
            _, out, _ = run(["lpinfo", "-m"], timeout=90)  # slow: no lock held
        except BackendError as e:
            raise BackendError("Không liệt kê được driver: %s" % e)
        drivers = parse_lpinfo_m(out)
        with self._lock:
            self._drivers, self._drivers_at = drivers, time.time()
            self._driver_uris.add(key)
        return drivers

    def _create_queue(self, dev: Dict[str, str], existing_names: set) -> None:
        uri = dev["uri"]
        model = model_from_device(dev)
        driver, note = choose_driver(model, self._get_drivers(uri), self._everywhere_ok(uri))
        if not driver:
            raise NoDriverError(note)
        name = sanitize_queue_name(model, existing_names)
        log.info("Tạo hàng đợi CUPS %s: uri=%s driver=%s", name, uri, driver)
        run(["lpadmin", "-p", name, "-E", "-v", uri, "-m", driver,
             "-o", "printer-is-shared=false", "-o", "media-default=A4"], timeout=90)
        run(["cupsenable", name], check=False)
        run(["cupsaccept", name], check=False)
        _, dout, _ = run(["lpstat", "-d"], check=False)
        if parse_lpstat_d(dout) is None:
            log.info("Đặt %s làm máy in mặc định", name)
            run(["lpadmin", "-d", name], check=False)
        if note:
            log.warning("%s: %s", name, note)
            with self._lock:
                self._notes[name] = note

    def _scan(self) -> None:
        problems: Dict[str, Dict[str, str]] = {}
        devices = self._detect_usb()
        _, vout, _ = run(["lpstat", "-v"], check=False)
        queues = parse_lpstat_v(vout)
        brother_devs = [d for d in (devices or []) if is_brother_device(d)]
        model_counts: Dict[str, int] = {}
        for d in brother_devs:
            ident = usb_identity(d["uri"])
            if ident:
                model_counts[ident[0]] = model_counts.get(ident[0], 0) + 1
        now = time.time()
        if devices is not None:
            current = {uri_key(d["uri"]) for d in devices}
            with self._lock:  # forget state of devices that went away (so a replug retries at once)
                for k in [k for k in self._fail if k not in current]:
                    self._fail.pop(k, None)
                self._driver_uris &= current
        for dev in brother_devs:
            key = uri_key(dev["uri"])
            ident = usb_identity(dev["uri"])
            if find_existing_queue(dev["uri"], queues, model_counts.get(ident[0], 1) if ident else 1):
                continue
            pid = NODRIVER_PREFIX + dev["uri"]
            model = normalize_model(model_from_device(dev))
            if not self.auto_setup:
                problems[pid] = {"model": model, "uri": dev["uri"], "message":
                                 "Phát hiện máy in USB nhưng chưa có hàng đợi CUPS (auto-setup đang tắt)"}
                continue
            with self._lock:
                failed = self._fail.get(key)
            if failed and now < failed[0]:
                problems[pid] = failed[1]
                continue
            try:
                self._create_queue(dev, set(queues))
                with self._lock:
                    self._fail.pop(key, None)
                queues = parse_lpstat_v(run(["lpstat", "-v"], check=False)[1])
            except BackendError as e:
                log.error("Không tạo được hàng đợi cho %s: %s", dev["uri"], e)
                msg = str(e) if isinstance(e, NoDriverError) else "Không tự cài được máy in: %s" % e
                prob = {"model": model, "uri": dev["uri"], "message": msg}
                problems[pid] = prob
                with self._lock:
                    self._fail[key] = (time.time() + FAIL_BACKOFF, prob)
        # lsusb: Brother plugged in but CUPS knows nothing about it
        missing: List[Dict[str, str]] = []
        if shutil.which("lsusb"):
            rc, lout, _ = run(["lsusb", "-d", BROTHER_VID + ":"], check=False)
            usb = parse_lsusb(lout) if rc == 0 else []
            known = len([u for u in queues.values() if u.lower().startswith("usb://")
                         and "brother" in u.lower()])
            known = max(known, len(brother_devs))
            missing = usb[known:]
        with self._lock:
            self._problems, self._lsusb_missing = problems, missing

    def _scan_thread(self) -> None:
        try:
            self._scan()
        except Exception as e:  # never let detection kill the agent loop
            log.error("Dò máy in lỗi: %s", e)
        finally:
            with self._lock:
                self._scan_running = False
                self._last_scan = time.time()

    def _maybe_scan(self) -> None:
        """Run the (potentially slow) scan in a background thread so list_printers stays responsive."""
        with self._lock:
            if self._scan_running or time.time() - self._last_scan < SCAN_INTERVAL:
                return
            first = self._last_scan == 0
            self._scan_running = True
            self._model_cache.clear()
        t = threading.Thread(target=self._scan_thread, name="pfh-cups-scan", daemon=True)
        t.start()
        if first:
            t.join(15)

    # ---- listing
    def _model_of(self, name: str) -> str:
        with self._lock:
            cached = self._model_cache.get(name)
        if cached is None:
            rc, out, _ = run(["lpoptions", "-p", name], check=False)
            cached = parse_printer_make_model(out) if rc == 0 else ""
            with self._lock:
                self._model_cache[name] = cached
        return cached

    def queue_options(self, name: str) -> Tuple[Optional[Dict[str, Dict[str, Any]]], Dict[str, Any]]:
        """(parsed `lpoptions -p Q -l` or None, Capabilities) cached per queue for 5 minutes."""
        now = time.time()
        with self._lock:
            hit = self._ppd_cache.get(name)
        if hit and hit[0] > now:
            return hit[1], hit[2]
        ppd: Optional[Dict[str, Dict[str, Any]]] = None
        ttl = CAPS_FAIL_TTL
        try:
            if PRINTER_NAME_RE.match(name or ""):
                rc, out, _ = run(["lpoptions", "-p", name, "-l"], timeout=15, check=False)
                parsed = parse_lpoptions_l(out) if rc == 0 else {}
                if parsed:
                    ppd, ttl = parsed, CAPS_TTL
        except BackendError as e:
            log.debug("lpoptions -l %s: %s", name, e)
        caps = capabilities_from_ppd(ppd)
        with self._lock:
            self._ppd_cache[name] = (now + ttl, ppd, caps)
            if len(self._ppd_cache) > 64:
                for k in [k for k, v in self._ppd_cache.items() if v[0] <= now]:
                    self._ppd_cache.pop(k, None)
        return ppd, caps

    def list_printers(self) -> List[Dict[str, Any]]:
        self._maybe_scan()
        with self._lock:
            problems = dict(self._problems)
            lsusb_missing = list(self._lsusb_missing)
            notes = dict(self._notes)
        result: List[Dict[str, Any]] = []
        try:
            _, pout, _ = run(["lpstat", "-p"])
            _, vout, _ = run(["lpstat", "-v"], check=False)
            _, dout, _ = run(["lpstat", "-d"], check=False)
        except BackendError as e:
            log.error("lpstat lỗi: %s", e)
            pout = vout = dout = ""
        uris = parse_lpstat_v(vout)
        default = parse_lpstat_d(dout)
        for p in parse_lpstat_p(pout):
            name = p["name"]
            uri = uris.get(name, "")
            model = self._model_of(name)
            brother = ("brother" in uri.lower() or "brother" in model.lower()
                       or "brother" in name.lower())
            if self.only_brother and not brother:
                continue
            msg = p["message"]
            if not msg and notes.get(name) and p["state"] != "stopped":
                msg = notes[name]
            result.append({
                "id": name, "name": name, "model": normalize_model(model) or model or name,
                "uri": uri, "state": p["state"], "message": msg, "is_brother": brother,
                "connection": connection_of(uri), "is_default": name == default,
                "capabilities": self.queue_options(name)[1],
                **({"driver_generic": True, "driver_hint": notes[name]}
                   if notes.get(name) == GENERIC_NOTE else {})})
        for key, pr in problems.items():
            result.append({"id": key, "name": pr["model"] or "Brother", "model": pr["model"],
                           "uri": pr["uri"], "state": "no_driver", "message": pr["message"],
                           "is_brother": True, "connection": "usb", "is_default": False,
                           "capabilities": empty_capabilities()})
        for u in lsusb_missing:
            result.append({
                "id": "%susb:%s:%s" % (NODRIVER_PREFIX, u["bus"], u["device"]), "name": u["desc"] or "Brother USB",
                "model": u["desc"], "uri": "usb:%s:%s" % (u["vid"], u["pid"]),
                "state": "no_driver",
                "message": ("Phát hiện máy in Brother (%s:%s) nhưng CUPS chưa thấy — agent cần chạy "
                            "bằng root, cài cups + printer-driver-brlaser, hoặc cắm lại cáp USB."
                            % (u["vid"], u["pid"])),
                "is_brother": True, "connection": "usb", "is_default": False,
                "capabilities": empty_capabilities()})
        return result

    def printer_status(self, printer_id: str) -> Optional[Dict[str, Any]]:
        if printer_id.startswith(NODRIVER_PREFIX) or not PRINTER_NAME_RE.match(printer_id):
            return None
        return printerstatus.query_cups(printer_id)

    # ---- printing
    def _submit(self, args: List[str]) -> str:
        _, out, _ = run(args, timeout=120)
        m = re.search(r"request id is (\S+)", out)
        if not m:
            raise BackendError("Không đọc được job id: %s" % out.strip())
        return m.group(1)

    def print_pdf(self, printer_id: str, path: str, options: Dict[str, Any], title: str,
                  job_id: str = "", preprocessed: Optional[List[str]] = None) -> str:
        check_printer_id(printer_id)
        ppd = self.queue_options(printer_id)[0]
        handle = self._submit(build_lp_args(printer_id, path, tagged_title(title, job_id), options,
                                            preprocessed, ppd))
        with self._lock:
            self._meta[handle] = {"job_id": job_id, "queue": printer_id, "submitted_at": time.time()}
        return handle

    def export_handle(self, handle: Any) -> Any:
        with self._lock:
            meta = dict(self._meta.get(handle) or {})
        return {"handle": handle, "job_id": meta.get("job_id", ""),
                "queue": meta.get("queue") or str(handle).rsplit("-", 1)[0],
                "submitted_at": meta.get("submitted_at") or time.time()}

    def import_handle(self, record: Any) -> Any:
        """Only returns a handle whose CUPS job still carries our [pfh:<job_id>] tag."""
        if not isinstance(record, dict):
            return None  # legacy bare-id record: cannot be verified
        handle, job_id = record.get("handle"), record.get("job_id")
        if not isinstance(handle, str) or not isinstance(job_id, str) or not JOB_ID_RE.match(handle):
            return None
        if not verify_job_tag(handle, job_id):
            log.warning("Job CUPS %s không mang tag của job %s - bỏ qua", handle, job_id)
            return None
        with self._lock:
            self._meta[handle] = {"job_id": job_id, "queue": record.get("queue") or "",
                                  "submitted_at": record.get("submitted_at") or time.time()}
        return handle

    def print_test_page(self, printer_id: str) -> str:
        check_printer_id(printer_id)
        for c in ("/usr/share/cups/data/testprint", "/usr/share/cups/data/default-testpage.pdf"):
            if os.path.exists(c):
                return self._submit(["lp", "-d", printer_id, "-t", "Trang in thử", "--", c])
        fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="pfh-test-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(make_test_pdf())
            return self._submit(["lp", "-d", printer_id, "-t", "Trang in thử", "--", tmp])
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    @staticmethod
    def _job_ids(which: str, queue: str = "") -> set:
        args = ["lpstat", "-W", which, "-o"] + ([queue] if queue else [])
        _, out, _ = run(args)
        return {ln.split()[0] for ln in out.splitlines() if ln.strip()}

    def _set_msg(self, handle: str, msg: str) -> None:
        with self._lock:
            if msg:
                self._msgs[handle] = msg
            else:
                self._msgs.pop(handle, None)

    def job_state(self, handle: str) -> str:
        self._set_msg(handle, "")
        if not JOB_ID_RE.match(handle or ""):
            self._set_msg(handle, "Job id không hợp lệ")
            return "failed"
        queue = handle.rsplit("-", 1)[0]
        try:
            active = handle in self._job_ids("not-completed", queue)
        except BackendError as e:  # cupsd hiccup: do not guess, keep waiting
            log.warning("lpstat lỗi khi theo dõi %s: %s", handle, e)
            return "printing"
        if active:
            _, pout, _ = run(["lpstat", "-p", queue], check=False)
            for p in parse_lpstat_p(pout):
                if p["name"] == queue and p["state"] == "stopped":
                    self._set_msg(handle, p["message"] or "Máy in đang bị dừng / lỗi")
                    return "failed"
            # A job can stay pending after a filter error while the queue keeps running
            # (e.g. "brlaser: No pages were found" + job-completed-with-errors).
            status, alerts = job_details(handle)
            state, msg = classify_job(status, alerts, True)
        else:
            # Gone from not-completed: finished, canceled/aborted at the device, or purged.
            details = completed_job_details(handle)
            if details is None:
                return "completed"  # purged from history
            state, msg = classify_job(details[0], details[1], False)
        self._set_msg(handle, msg)
        return state

    def job_message(self, handle: str) -> str:
        with self._lock:
            return self._msgs.get(handle, "")

    def cancel(self, handle: str) -> None:
        if not JOB_ID_RE.match(handle or ""):
            raise BackendError("Job id không hợp lệ")
        run(["cancel", handle], check=False)
        with self._lock:
            self._msgs.pop(handle, None)
