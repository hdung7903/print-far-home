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

from .base import Backend, BackendError, make_test_pdf, normalize_options

log = logging.getLogger("pfh_agent.cups")

ENV = {**os.environ, "LC_ALL": "C", "LANG": "C"}
BROTHER_VID = "04f9"
SCAN_INTERVAL = 10.0
PRINTER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]+-\d+$")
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

def parse_job_details(text: str, handle: str) -> Tuple[str, str]:
    """Parse `lpstat -l -o QUEUE` output -> (status message, alerts) of job `handle`."""
    status = alerts = ""
    inside = False
    for line in text.splitlines():
        if line and not line[0].isspace():
            inside = line.split()[0] == handle
            continue
        if not inside:
            continue
        t = line.strip()
        if t.startswith("Status:"):
            status = t[len("Status:"):].strip()
        elif t.startswith("Alerts:"):
            alerts = t[len("Alerts:"):].strip()
    return status, alerts


def job_details(handle: str) -> Tuple[str, str]:
    """lpstat -o only accepts destination names, so query the job's queue and filter."""
    if not JOB_ID_RE.match(handle or ""):
        return "", ""
    queue = handle.rsplit("-", 1)[0]
    _, out, _ = run(["lpstat", "-l", "-o", queue], check=False)
    return parse_job_details(out, handle)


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
    br = [d for d in ids if "brlaser" in d.lower()]
    if br:
        pref = "drv:///brlaser.drv/br7030.ppd"
        return (pref if pref in br else br[0]), GENERIC_NOTE
    return None, "Chưa có driver cho máy in này — cài printer-driver-brlaser hoặc driver Brother"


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


def build_lp_args(printer: str, path: str, title: str, options: Dict[str, Any]) -> List[str]:
    o = normalize_options(options)
    if not PRINTER_NAME_RE.match(printer or ""):
        raise BackendError("Tên máy in không hợp lệ")
    args = ["lp", "-d", printer, "-t", (title or "upload")[:200], "-n", str(o["copies"])]
    if o["duplex"] in ("one-sided", "two-sided-long-edge", "two-sided-short-edge"):
        args += ["-o", "sides=" + o["duplex"]]
    if o["color"] in ("monochrome", "color"):
        args += ["-o", "print-color-mode=" + o["color"]]
    if o["page_ranges"]:
        if not PAGE_RANGES_RE.match(o["page_ranges"]):
            raise BackendError("Khoảng trang không hợp lệ: %s" % o["page_ranges"])
        args += ["-o", "page-ranges=" + o["page_ranges"]]
    if o["media"] in ("A4", "A5", "B5", "Letter", "Legal"):
        args += ["-o", "media=" + o["media"]]
    if o["orientation"] == "portrait":
        args += ["-o", "orientation-requested=3"]
    elif o["orientation"] == "landscape":
        args += ["-o", "orientation-requested=4"]
    if o["fit_to_page"]:
        args += ["-o", "fit-to-page"]
    if o["pages_per_sheet"] in (2, 4, 6, 9, 16):
        args += ["-o", "number-up=%d" % o["pages_per_sheet"]]
    return args + ["--", path]


# ------------------------------------------------------------------ backend

class CupsBackend(Backend):
    def __init__(self, only_brother: bool = True, auto_setup: bool = True):
        self.only_brother = only_brother
        self.auto_setup = auto_setup
        self._lock = threading.Lock()
        self._last_scan = 0.0
        self._notes: Dict[str, str] = {}          # queue -> note (generic driver etc.)
        self._problems: Dict[str, Dict[str, str]] = {}  # key -> pseudo printer (no_driver)
        self._model_cache: Dict[str, str] = {}
        self._warned_perm = False
        self._lsusb_missing: List[Dict[str, str]] = []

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

    def _create_queue(self, dev: Dict[str, str], existing_names: set) -> None:
        uri = dev["uri"]
        model = model_from_device(dev)
        try:
            _, out, _ = run(["lpinfo", "-m"], timeout=90)
        except BackendError as e:
            raise BackendError("Không liệt kê được driver: %s" % e)
        driver, note = choose_driver(model, parse_lpinfo_m(out), self._everywhere_ok(uri))
        if not driver:
            raise BackendError(note)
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
            self._notes[name] = note

    def _scan(self) -> None:
        self._problems = {}
        devices = self._detect_usb()
        _, vout, _ = run(["lpstat", "-v"], check=False)
        queues = parse_lpstat_v(vout)
        queue_uris = {uri_key(u) for u in queues.values()}
        brother_devs = [d for d in (devices or []) if is_brother_device(d)]
        if devices is not None and self.auto_setup:
            for dev in brother_devs:
                if uri_key(dev["uri"]) in queue_uris:
                    continue
                try:
                    self._create_queue(dev, set(queues))
                    queues = parse_lpstat_v(run(["lpstat", "-v"], check=False)[1])
                    queue_uris = {uri_key(u) for u in queues.values()}
                except BackendError as e:
                    log.error("Không tạo được hàng đợi cho %s: %s", dev["uri"], e)
                    self._problems["dev:" + dev["uri"]] = {
                        "model": normalize_model(model_from_device(dev)), "uri": dev["uri"],
                        "message": "Không tự cài được máy in: %s" % e}
        elif devices is not None:
            for dev in brother_devs:
                if uri_key(dev["uri"]) not in queue_uris:
                    self._problems["dev:" + dev["uri"]] = {
                        "model": normalize_model(model_from_device(dev)), "uri": dev["uri"],
                        "message": "Phát hiện máy in USB nhưng chưa có hàng đợi CUPS (auto-setup đang tắt)"}
        # lsusb: Brother plugged in but CUPS knows nothing about it
        self._lsusb_missing = []
        if shutil.which("lsusb"):
            rc, lout, _ = run(["lsusb", "-d", BROTHER_VID + ":"], check=False)
            usb = parse_lsusb(lout) if rc == 0 else []
            known = len([u for u in queues.values() if u.lower().startswith("usb://")
                         and "brother" in u.lower()])
            known = max(known, len(brother_devs))
            for u in usb[known:]:
                self._lsusb_missing.append(u)

    def _maybe_scan(self) -> None:
        now = time.time()
        if now - self._last_scan < SCAN_INTERVAL:
            return
        self._last_scan = now
        try:
            self._scan()
        except Exception as e:  # never let detection kill the agent loop
            log.error("Dò máy in lỗi: %s", e)

    # ---- listing
    def _model_of(self, name: str) -> str:
        if name not in self._model_cache:
            rc, out, _ = run(["lpoptions", "-p", name], check=False)
            self._model_cache[name] = parse_printer_make_model(out) if rc == 0 else ""
        return self._model_cache[name]

    def list_printers(self) -> List[Dict[str, Any]]:
        with self._lock:
            if self._last_scan == 0 or time.time() - self._last_scan >= SCAN_INTERVAL:
                self._model_cache.clear()
            self._maybe_scan()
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
                if not msg and self._notes.get(name) and p["state"] != "stopped":
                    msg = self._notes[name]
                result.append({
                    "id": name, "name": name, "model": normalize_model(model) or model or name,
                    "uri": uri, "state": p["state"], "message": msg, "is_brother": brother,
                    "connection": connection_of(uri), "is_default": name == default})
            for key, pr in self._problems.items():
                result.append({"id": key, "name": pr["model"] or "Brother", "model": pr["model"],
                               "uri": pr["uri"], "state": "no_driver", "message": pr["message"],
                               "is_brother": True, "connection": "usb", "is_default": False})
            for u in self._lsusb_missing:
                result.append({
                    "id": "usb:%s:%s" % (u["bus"], u["device"]), "name": u["desc"] or "Brother USB",
                    "model": u["desc"], "uri": "usb:%s:%s" % (u["vid"], u["pid"]),
                    "state": "no_driver",
                    "message": ("Phát hiện máy in Brother (%s:%s) nhưng CUPS chưa thấy — agent cần chạy "
                                "bằng root, cài cups + printer-driver-brlaser, hoặc cắm lại cáp USB."
                                % (u["vid"], u["pid"])),
                    "is_brother": True, "connection": "usb", "is_default": False})
            return result

    # ---- printing
    def _submit(self, args: List[str]) -> str:
        _, out, _ = run(args, timeout=120)
        m = re.search(r"request id is (\S+)", out)
        if not m:
            raise BackendError("Không đọc được job id: %s" % out.strip())
        return m.group(1)

    def print_pdf(self, printer_id: str, path: str, options: Dict[str, Any], title: str) -> str:
        return self._submit(build_lp_args(printer_id, path, title, options))

    def print_test_page(self, printer_id: str) -> str:
        if not PRINTER_NAME_RE.match(printer_id or ""):
            raise BackendError("Tên máy in không hợp lệ")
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
    def _job_ids(which: str) -> set:
        _, out, _ = run(["lpstat", "-W", which, "-o"])
        return {ln.split()[0] for ln in out.splitlines() if ln.strip()}

    def job_state(self, handle: str) -> str:
        self._last_msg = ""
        if handle in self._job_ids("not-completed"):
            queue = handle.rsplit("-", 1)[0]
            _, pout, _ = run(["lpstat", "-p", queue], check=False)
            for p in parse_lpstat_p(pout):
                if p["name"] == queue and p["state"] == "stopped":
                    self._last_msg = p["message"] or "Máy in đang bị dừng / lỗi"
                    return "failed"
            # A job can stay pending after a filter error while the queue keeps running
            # (e.g. "brlaser: No pages were found" + job-completed-with-errors).
            status, alerts = job_details(handle)
            if any(a in alerts for a in ("job-completed-with-errors", "job-canceled", "aborted", "job-hold-until-specified")):
                self._last_msg = status or "Máy in báo lỗi khi xử lý lệnh in"
                return "failed"
            return "printing"
        # finished (or purged from history)
        return "completed"

    def job_message(self, handle: str) -> str:
        return getattr(self, "_last_msg", "")

    def cancel(self, handle: str) -> None:
        if not JOB_ID_RE.match(handle or ""):
            raise BackendError("Job id không hợp lệ")
        run(["cancel", handle], check=False)
