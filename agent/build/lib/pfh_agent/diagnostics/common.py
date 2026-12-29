"""Diagnostics shared by all platforms (CONTRACT-v2 section 6): command helper, parsers, model/driver
matching, printer-state explanations, device<->queue binding and the generic check builders.

Everything here is read-only and pure where possible (parsers take text, not processes)."""
from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote

log = logging.getLogger("pfh_agent.diagnostics")

BROTHER_VID = "04f9"
DIAG_TIMEOUT = 50.0
SEVERITY = {"ok": 0, "info": 1, "warn": 2, "fail": 3}

TITLES = {
    "os": "Hệ điều hành",
    "usb_scan": "Quét thiết bị USB",
    "brother_usb_present": "Máy in Brother đã cắm USB",
    "usb_printer_interface": "Giao diện máy in của thiết bị USB",
    "usb_conflict": "Xung đột USB / driver",
    "spooler_running": "Dịch vụ in",
    "backend_sees_device": "Hệ thống in nhìn thấy thiết bị USB",
    "queue_exists": "Hàng đợi / máy in cho thiết bị",
    "queue_uri_matches": "Hàng đợi trỏ đúng thiết bị đang cắm",
    "driver_installed": "Driver máy in",
    "driver_matches_model": "Driver đúng dòng máy",
    "driver_is_generic": "Driver chính hãng hay driver chung",
    "queue_enabled": "Hàng đợi đang bật",
    "queue_accepting": "Hàng đợi nhận lệnh in",
    "printer_state": "Trạng thái máy in",
    "duplex_unit": "Bộ in 2 mặt",
    "permissions": "Quyền quản trị máy in",
    "test_render": "Thử lọc PDF qua driver",
}


# ------------------------------------------------------------------ checks / commands

def chk(cid: str, status: str, detail: str, fix: str = "", printer_id: Optional[str] = None,
        title: Optional[str] = None) -> Dict[str, Any]:
    c: Dict[str, Any] = {"id": cid, "title": title or TITLES.get(cid, cid), "status": status, "detail": detail}
    if fix:
        c["fix"] = fix
    if printer_id:
        c["printer_id"] = printer_id
    return c


class Deadline:
    """Overall time budget; every subprocess gets min(own timeout, what is left)."""

    def __init__(self, total: float = DIAG_TIMEOUT):
        self.end = time.monotonic() + total

    def remaining(self) -> float:
        return max(0.0, self.end - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0.5


class Cmd:
    def __init__(self, rc: Optional[int] = None, out: str = "", err: str = "", error: str = ""):
        self.rc, self.out, self.err, self.error = rc, out, err, error  # error: notfound|timeout|budget|os

    @property
    def ok(self) -> bool:
        return self.rc == 0

    @property
    def text(self) -> str:
        return (self.err or self.out).strip()


def run_cmd(args: List[str], timeout: float = 15.0, deadline: Optional[Deadline] = None,
            runner: Optional[Callable[..., Any]] = None) -> Cmd:
    """Never raises. `runner` is injectable for tests (same signature as subprocess.run)."""
    if deadline is not None:
        left = deadline.remaining()
        if left <= 0.5:
            return Cmd(error="budget")
        timeout = min(timeout, left)
    env = {**os.environ, "LC_ALL": "C", "LANG": "C"}
    try:
        p = (runner or subprocess.run)(args, capture_output=True, text=True, timeout=timeout, env=env,
                                       errors="replace", stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return Cmd(error="notfound")
    except subprocess.TimeoutExpired:
        return Cmd(error="timeout")
    except OSError as e:
        return Cmd(err=str(e), error="os")
    return Cmd(p.returncode, p.stdout or "", p.stderr or "")


def worst(statuses: List[str]) -> str:
    return max(statuses or ["ok"], key=lambda s: SEVERITY.get(s, 0))


def os_release_info(text: str) -> str:
    """PRETTY_NAME from /etc/os-release content."""
    for line in (text or "").splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"\'')
    return ""


# ------------------------------------------------------------------ model / driver matching

_MODEL_RE = re.compile(r"(?<![A-Za-z0-9])(HL|DCP|MFC|QL|PT|TD|RJ|PJ|MW)[\s-]?([A-Z]?\d{2,5}[A-Z]{0,4})(?![A-Za-z0-9])", re.I)


def model_tokens(text: str) -> List[str]:
    """Canonical Brother model names in a free-form string: 'Brother HL-L2320D series, using brlaser'
    -> ['HL-L2320D']."""
    s = unquote(text or "").replace("_", " ")
    return [("%s-%s" % (m.group(1), m.group(2))).upper() for m in _MODEL_RE.finditer(s)]


def model_family(token: str) -> str:
    """HL-L2321D / HL-L2320D -> 'HL-L232' (same series); short numbers must match exactly."""
    m = re.match(r"^([A-Z]+)-([A-Z]?)(\d+)", token or "")
    if not m:
        return token or ""
    digits = m.group(3)
    return "%s-%s%s" % (m.group(1), m.group(2), digits[:-1] if len(digits) >= 3 else digits)


def compare_model(model: str, driver_desc: str) -> str:
    """'exact' | 'family' | 'mismatch' | 'unknown' (model vs the model named by the driver)."""
    mt, dt = model_tokens(model), model_tokens(driver_desc)
    if not mt or not dt:
        return "unknown"
    if set(mt) & set(dt):
        return "exact"
    if {model_family(x) for x in mt} & {model_family(x) for x in dt}:
        return "family"
    return "mismatch"


GENERIC_PATTERNS = (
    ("ipp everywhere", "IPP Everywhere (driverless)"),
    ("driverless", "driverless"),
    ("microsoft ipp class", "Microsoft IPP Class Driver"),
    ("ipp class driver", "IPP Class Driver"),
    ("class driver", "Class Driver chung"),
    ("generic", "Generic"),
    ("text only", "Generic / Text Only"),
    ("raw queue", "Raw queue"),
)


def generic_reason(driver: str) -> str:
    d = (driver or "").lower()
    for pat, label in GENERIC_PATTERNS:
        if pat in d:
            return label
    return ""


def evaluate_driver(model: str, driver: Optional[str]) -> Dict[str, Any]:
    """-> {"match": True/False/None, "level": exact|family|mismatch|unknown|none,
           "generic": bool, "generic_reason": str, "third_party": bool}"""
    if not driver:
        return {"match": None, "level": "none", "generic": False, "generic_reason": "", "third_party": False}
    gen = generic_reason(driver)
    level = compare_model(model, driver)
    third = "brlaser" in driver.lower() or "foomatic" in driver.lower() or "ptouch" in driver.lower()
    if not gen and "brlaser" in driver.lower() and level == "mismatch":
        gen = "brlaser dùng PPD của dòng máy khác"
    if gen and level not in ("exact",):
        match: Optional[bool] = None if level == "unknown" else (level in ("exact", "family"))
    else:
        match = None if level == "unknown" else level in ("exact", "family")
    if gen and level == "exact":
        gen = ""  # a generic-looking name that still names the exact model
    return {"match": match, "level": level, "generic": bool(gen), "generic_reason": gen, "third_party": third}


def generic_driver_flag(name: str, driver: str) -> Dict[str, Any]:
    """Optional printer-list fields (CONTRACT-v9): {} for a proper driver, else
    {"driver_generic": True, "driver_hint": <one Vietnamese sentence>}."""
    ev = evaluate_driver(name, driver)
    if not ev["generic"]:
        return {}
    toks = model_tokens(name) or model_tokens(driver)
    model = toks[0] if toks else "Brother"
    return {"driver_generic": True,
            "driver_hint": ("Đang dùng driver chung '%s' (%s): in được cơ bản nhưng có thể thiếu tính năng hoặc in sai. "
                            "Cài driver chính hãng %s từ support.brother.com, agent tự nhận lại."
                            % (driver, ev["generic_reason"], model))[:300]}


def expects_duplex(model: str) -> bool:
    """Brother model suffix with a D (HL-L2321D, DCP-L2540DW, MFC-L2700DN) = automatic duplex."""
    for t in model_tokens(model):
        m = re.match(r"^[A-Z]+-[A-Z]?\d+([A-Z]*)$", t)
        if m and "D" in m.group(1):
            return True
    return False


# ------------------------------------------------------------------ printer state explanations

# base reason -> (severity, Vietnamese text, fix)
REASONS: Dict[str, Tuple[str, str, str]] = {
    "media-empty": ("fail", "Hết giấy", "Nạp giấy vào khay rồi thử lại."),
    "media-needed": ("fail", "Máy in cần nạp giấy", "Nạp giấy vào khay."),
    "media-low": ("warn", "Sắp hết giấy", "Bổ sung giấy vào khay."),
    "media-jam": ("fail", "Kẹt giấy", "Mở nắp máy in, gỡ giấy kẹt rồi đóng nắp lại."),
    "jam": ("fail", "Kẹt giấy", "Mở nắp máy in, gỡ giấy kẹt rồi đóng nắp lại."),
    "cover-open": ("fail", "Nắp máy in đang mở", "Đóng chặt nắp máy in."),
    "door-open": ("fail", "Nắp máy in đang mở", "Đóng chặt nắp máy in."),
    "interlock-open": ("fail", "Nắp / khóa an toàn của máy in đang mở", "Đóng chặt nắp máy in."),
    "toner-low": ("warn", "Sắp hết mực (toner)", "Chuẩn bị thay hộp mực / toner."),
    "toner-empty": ("fail", "Hết mực (toner)", "Thay hộp mực / toner."),
    "marker-supply-low": ("warn", "Sắp hết mực", "Chuẩn bị thay hộp mực."),
    "marker-supply-empty": ("fail", "Hết mực", "Thay hộp mực."),
    "marker-waste-almost-full": ("warn", "Hộp mực thải sắp đầy", ""),
    "marker-waste-full": ("fail", "Hộp mực thải đã đầy", "Thay hộp mực thải."),
    "developer-low": ("warn", "Sắp hết chất hiện hình", ""),
    "developer-empty": ("fail", "Hết chất hiện hình", ""),
    "opc-near-eol": ("warn", "Trống (drum) sắp hết tuổi thọ", "Chuẩn bị thay trống."),
    "opc-life-over": ("fail", "Trống (drum) đã hết tuổi thọ", "Thay trống (drum)."),
    "fuser-over-temp": ("fail", "Bộ sấy quá nhiệt", "Tắt máy in vài phút rồi bật lại."),
    "fuser-under-temp": ("warn", "Bộ sấy chưa đủ nhiệt", "Đợi máy in khởi động xong."),
    "input-tray-missing": ("fail", "Chưa lắp khay giấy", "Lắp khay giấy vào máy in."),
    "output-area-full": ("fail", "Khay ra giấy đã đầy", "Lấy giấy ra khỏi khay ra."),
    "output-area-almost-full": ("warn", "Khay ra giấy sắp đầy", ""),
    "offline": ("fail", "Máy in đang offline (tắt nguồn, rút cáp hoặc không phản hồi)",
                "Bật nguồn máy in, kiểm tra cáp USB rồi thử lại."),
    "shutdown": ("fail", "Máy in đã tắt", "Bật nguồn máy in."),
    "paused": ("warn", "Máy in đang tạm dừng", "Bật lại hàng đợi (cupsenable / Resume Printing)."),
    "moving-to-paused": ("warn", "Máy in đang chuyển sang tạm dừng", ""),
    "connecting-to-device": ("warn", "Đang kết nối tới máy in", "Nếu kéo dài: kiểm tra cáp USB và nguồn máy in."),
    "timed-out": ("fail", "Máy in không phản hồi (quá thời gian chờ)", "Tắt/bật máy in và cắm lại cáp USB."),
    "spool-area-full": ("fail", "Vùng spool đầy", "Hủy bớt lệnh in hoặc giải phóng ổ đĩa."),
    "stopping": ("warn", "Máy in đang dừng", ""),
    "cups-missing-filter": ("fail", "Thiếu bộ lọc (filter) của driver", "Cài lại driver máy in."),
    "cups-insecure-filter": ("fail", "Bộ lọc của driver không an toàn (quyền file sai)", "Cài lại driver máy in."),
    "other": ("info", "Máy in báo trạng thái khác", ""),
}
SUFFIXES = ("-error", "-warning", "-report")


def parse_reason(reason: str) -> Tuple[str, str]:
    r = (reason or "").strip().lower()
    for suf in SUFFIXES:
        if r.endswith(suf):
            return r[: -len(suf)], suf[1:]
    return r, ""


def explain_reasons(reasons: List[str]) -> List[Tuple[str, str, str]]:
    """printer-state-reasons -> [(status, Vietnamese text, fix)] ('none' -> [])."""
    out: List[Tuple[str, str, str]] = []
    seen = set()
    for raw in reasons:
        base, suf = parse_reason(raw)
        if not base or base == "none" or (base, suf) in seen:
            continue
        seen.add((base, suf))
        sev, text, fix = REASONS.get(base, ("", "", ""))
        if not sev:
            sev = {"error": "fail", "warning": "warn"}.get(suf, "info")
            text, fix = "Máy in báo: %s" % raw, ""
        elif suf == "report":
            sev = "info"
        elif suf == "warning" and sev == "fail":
            sev = "warn"
        elif suf == "error":
            sev = "fail"
        out.append((sev, text, fix))
    return out


def state_check(items: List[Tuple[str, str, str]], queue_state: str, pid: str, queue_label: str) -> Dict[str, Any]:
    if not items:
        if queue_state == "printing":
            return chk("printer_state", "ok", "%s: đang in." % queue_label, printer_id=pid)
        return chk("printer_state", "ok", "%s: sẵn sàng (không có cảnh báo)." % queue_label, printer_id=pid)
    status = worst([i[0] for i in items])
    detail = "%s: %s." % (queue_label, "; ".join(dict.fromkeys(i[1] for i in items)))
    fix = " ".join(dict.fromkeys(i[2] for i in items if i[2] and i[0] in ("fail", "warn")))
    return chk("printer_state", status, detail, fix, pid)


# ------------------------------------------------------------------ CUPS text parsers

def parse_lpinfo_v_short(text: str) -> List[str]:
    """`lpinfo -v` ("direct usb://Brother/HL-L2320D%20series?serial=X") -> list of usb:// URIs."""
    uris = []
    for line in (text or "").splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].lower().startswith("usb://"):
            uris.append(parts[1].strip())
        elif len(parts) == 1 and parts[0].lower().startswith("usb://"):
            uris.append(parts[0])
    return uris


def parse_lpstat_l_p(text: str) -> Dict[str, Dict[str, Any]]:
    """`lpstat -l -p` -> {queue: {state, enabled, alerts[], reason}}."""
    out: Dict[str, Dict[str, Any]] = {}
    cur: Optional[Dict[str, Any]] = None
    for line in (text or "").splitlines():
        m = re.match(r"printer (\S+) (.*)$", line)
        if m:
            rest = m.group(2)
            state = "printing" if rest.startswith("now printing") else "idle" if rest.startswith("is idle") else \
                "stopped" if "disabled" in rest else "unknown"
            cur = {"state": state, "enabled": False if "disabled" in rest else
                   (True if "enabled" in rest else None), "alerts": [], "reason": ""}
            out[m.group(1)] = cur
            continue
        if cur is None:
            continue
        t = line.strip()
        if t.startswith("Alerts:"):
            cur["alerts"] = [a for a in t[len("Alerts:"):].split() if a.lower() != "none"]
        elif line[:1] in ("\t", " ") and cur["state"] == "stopped" and not cur["reason"] and ":" not in t and t:
            cur["reason"] = t
    return out


def parse_lpstat_a(text: str) -> Dict[str, bool]:
    out: Dict[str, bool] = {}
    for line in (text or "").splitlines():
        m = re.match(r"(\S+) (not accepting|accepting) requests", line)
        if m:
            out[m.group(1)] = m.group(2) == "accepting"
    return out


_KV_RE = re.compile(r"(\S+?)=('(?:[^'\\]|\\.)*'|\S*)")


def parse_lpoptions_p(text: str) -> Dict[str, str]:
    """`lpoptions -p Q` key='value' pairs (printer-make-and-model='Brother HL-L2320D series, using brlaser v6')."""
    out: Dict[str, str] = {}
    for k, v in _KV_RE.findall(text or ""):
        if v.startswith("'") and v.endswith("'") and len(v) >= 2:
            v = v[1:-1].replace("\\'", "'")
        out[k] = v
    return out


def parse_cups_files_conf(text: str) -> List[str]:
    """SystemGroup entries of cups-files.conf (default 'lpadmin' on Debian/Ubuntu, 'admin' on macOS)."""
    groups: List[str] = []
    for line in (text or "").splitlines():
        line = line.split("#", 1)[0].strip()
        m = re.match(r"SystemGroup\s+(.+)$", line, re.I)
        if m:
            groups += re.split(r"[\s,]+", m.group(1).strip())
    return [g for g in groups if g]


def usb_uri_identity(uri: str) -> Optional[Tuple[str, str]]:
    """usb://Brother/HL-L2321D%20series?serial=ABC -> ('HL-L2321D series', 'abc') (model without maker)."""
    u = unquote(uri or "").strip()
    if not u.lower().startswith("usb://"):
        return None
    rest = u[6:]
    path, _, query = rest.partition("?")
    path = re.sub(r"\s+", " ", path.strip("/"))
    model = path.split("/", 1)[1] if "/" in path else path
    serial = ""
    for part in query.split("&"):
        k, _, v = part.partition("=")
        if k.lower() == "serial":
            serial = v.strip().lower()
    return model, serial


def same_model(a: str, b: str) -> bool:
    ta, tb = model_tokens(a), model_tokens(b)
    if ta and tb:
        return bool(set(ta) & set(tb))
    ca = re.sub(r"[^a-z0-9]", "", re.sub(r"\b(brother|series)\b", "", (a or "").lower()))
    cb = re.sub(r"[^a-z0-9]", "", re.sub(r"\b(brother|series)\b", "", (b or "").lower()))
    return bool(ca) and ca == cb


# ------------------------------------------------------------------ device <-> queue binding

def bind_cups_queues(devices: List[Dict[str, Any]], queues: List[Dict[str, Any]]) -> None:
    """Sets queue["bind"] ('serial'|'model'|'ambiguous'|'none'|'network'), queue["device"] (index|None),
    queue["candidates"] and device["queue"/"_queues"] -- matched by URI serial first, model only if unique."""
    for d in devices:
        d["_queues"] = []
    for q in queues:
        q["device"], q["bind"], q["candidates"] = None, "network", []
        ident = usb_uri_identity(q.get("uri", ""))
        if ident is None:
            if re.match(r"^ipp://(localhost|127\.0\.0\.1)(:\d+)?/", q.get("uri", "")) and len(devices) == 1:
                q["device"], q["bind"] = 0, "model"  # ipp-usb queue, single device
            continue
        model, serial = ident
        same = [i for i, d in enumerate(devices) if same_model(d.get("product", ""), model)]
        q["candidates"] = same
        if serial:
            hit = [i for i in same if (devices[i].get("serial") or "").lower() == serial]
            if len(hit) == 1:
                q["device"], q["bind"] = hit[0], "serial"
            else:
                q["bind"] = "none"
        elif len(same) == 1:
            q["device"], q["bind"] = same[0], "model"
        elif len(same) > 1:
            q["bind"] = "ambiguous"
        else:
            q["bind"] = "none"
    for qi, q in enumerate(queues):
        if q["device"] is not None:
            devices[q["device"]]["_queues"].append(qi)


def link_devices(devices: List[Dict[str, Any]], queues: List[Dict[str, Any]]) -> None:
    """Fills the public UsbDevice.queue/driver/driver_matches_model fields from the binding."""
    for d in devices:
        qs = [queues[i] for i in d.get("_queues", [])]
        qs.sort(key=lambda q: (q.get("enabled") is False, q.get("accepting") is False))
        if not qs:
            d["queue"], d["driver"], d["driver_matches_model"] = None, None, None
            continue
        q = qs[0]
        ev = evaluate_driver(d.get("product") or q.get("name", ""), q.get("driver"))
        d["queue"], d["driver"], d["driver_matches_model"] = q["name"], q.get("driver"), ev["match"]


def dev_label(d: Dict[str, Any]) -> str:
    s = d.get("product") or ("Brother %s:%s" % (d.get("vendor_id"), d.get("product_id")))
    extra = []
    if d.get("serial"):
        extra.append("serial %s" % d["serial"])
    if d.get("port"):
        extra.append(d["port"])
    return "%s (%s)" % (s, ", ".join(extra)) if extra else s


# ------------------------------------------------------------------ generic checks

def device_checks(devices: List[Dict[str, Any]], queues: List[Dict[str, Any]], scan_ok: bool = True,
                  not_present_fix: str = "") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not scan_ok:
        return out
    if not devices:
        out.append(chk("brother_usb_present", "fail",
                       "Không thấy máy in Brother (VID 04f9) nào cắm USB trên máy này.",
                       not_present_fix or "Cắm cáp USB (thử cổng khác / cáp khác, không qua hub), bật nguồn máy in rồi chạy lại chẩn đoán."))
        return out
    out.append(chk("brother_usb_present", "ok", "Thấy %d thiết bị Brother: %s." %
                   (len(devices), "; ".join(dev_label(d) for d in devices))))
    for d in devices:
        if d.get("_class_unknown"):
            out.append(chk("usb_printer_interface", "warn",
                           "%s: không đọc được thông tin giao diện USB." % dev_label(d),
                           "Chạy chẩn đoán bằng quyền cao hơn hoặc cài usbutils (lsusb)."))
        elif d.get("is_printer_class"):
            out.append(chk("usb_printer_interface", "ok",
                           "%s có giao diện máy in USB (class 07)." % dev_label(d)))
        else:
            out.append(chk("usb_printer_interface", "fail",
                           "%s không có giao diện máy in USB (class 07): máy có thể đang ở chế độ khác "
                           "(vd. lưu trữ/ khởi tạo) hoặc cáp/cổng lỗi." % dev_label(d),
                           "Tắt/bật máy in, đổi cáp hoặc cổng USB."))
    return out


def queue_checks(devices: List[Dict[str, Any]], queues: List[Dict[str, Any]], is_win: bool = False) -> List[Dict[str, Any]]:
    """queue_exists / queue_uri_matches / driver_* / enabled / accepting / printer_state checks."""
    out: List[Dict[str, Any]] = []
    # per device: is there a queue bound?
    for i, d in enumerate(devices):
        label = dev_label(d)
        bound = [queues[k] for k in d.get("_queues", [])]
        if bound:
            out.append(chk("queue_exists", "ok", "%s -> %s '%s'." % (label, "máy in" if is_win else "hàng đợi",
                                                                     bound[0]["name"])
                           + (" (còn %d hàng đợi khác)" % (len(bound) - 1) if len(bound) > 1 else "")))
            continue
        amb = [q for q in queues if q.get("bind") == "ambiguous" and i in q.get("candidates", [])]
        if amb:
            out.append(chk("queue_exists", "warn",
                           "%s: có %d hàng đợi (%s) dùng URI không có serial, mà đang cắm nhiều máy cùng model "
                           "nên không xác định được hàng đợi nào thuộc máy nào."
                           % (label, len(amb), ", ".join(q["name"] for q in amb)),
                           "Xóa hàng đợi cũ và để agent tạo lại hàng đợi riêng (URI có serial) cho từng máy."))
        elif is_win:
            out.append(chk("queue_exists", "fail", "%s: chưa có máy in nào trong Windows dùng thiết bị này." % label,
                           "Cài driver Brother (Settings > Printers & scanners > Add device) khi máy in đang cắm."))
        else:
            out.append(chk("queue_exists", "fail", "%s: chưa có hàng đợi CUPS cho thiết bị này." % label,
                           "Để agent chạy bằng root (auto-setup), hoặc tạo bằng: sudo lpadmin -p <tên> -E -v "
                           "'<usb://...>' -m <driver>."))
    # per queue
    for q in queues:
        pid, name = q["name"], q["name"]
        di = q.get("device")
        d = devices[di] if di is not None else None
        usbq = q.get("bind") != "network" or q.get("usb_port")
        if usbq:
            b = q.get("bind")
            if b == "serial":
                out.append(chk("queue_uri_matches", "ok", "'%s' trỏ đúng thiết bị %s (khớp serial)." % (name, dev_label(d)), printer_id=pid))
            elif b in ("model", "port"):
                how = "khớp cổng %s" % q.get("usb_port") if b == "port" else "khớp theo model (URI không có serial, chỉ có 1 máy)"
                out.append(chk("queue_uri_matches", "ok", "'%s' -> %s (%s)." % (name, dev_label(d), how), printer_id=pid))
            elif b == "ambiguous":
                out.append(chk("queue_uri_matches", "warn",
                               "'%s' (%s) không có serial và đang cắm %d máy cùng model: không xác định được máy nào."
                               % (name, q.get("uri", ""), len(q.get("candidates", []))),
                               "Tạo lại hàng đợi với URI có serial (agent tự làm khi auto-setup bật).", pid))
            else:
                plugged = "; ".join(dev_label(x) for x in devices) or "không có thiết bị nào"
                out.append(chk("queue_uri_matches", "fail",
                               "'%s' trỏ tới %s nhưng không có thiết bị tương ứng đang cắm (đang thấy: %s)."
                               % (name, q.get("uri") or q.get("usb_port") or "?", plugged),
                               "Cắm đúng máy in, hoặc xóa hàng đợi cũ để agent tạo lại cho máy đang cắm.", pid))
        # driver
        driver = q.get("driver")
        model = (d.get("product") if d else "") or q.get("model_hint") or name
        if not driver or driver.lower().startswith(("local raw", "raw", "unknown")):
            out.append(chk("driver_installed", "fail",
                           "'%s' chưa có driver (hàng đợi raw / không có PPD)." % name,
                           "Cài driver Brother (hoặc printer-driver-brlaser) rồi tạo lại hàng đợi.", pid))
        else:
            out += driver_checks(name, pid, model, driver)
        if q.get("enabled") is not None:
            if q["enabled"]:
                out.append(chk("queue_enabled", "ok", "'%s' đang bật." % name, printer_id=pid))
            else:
                out.append(chk("queue_enabled", "fail", "'%s' đang bị tắt/tạm dừng%s." %
                               (name, (": " + q["reason"]) if q.get("reason") else ""),
                               q.get("enable_fix") or "Bật lại: sudo cupsenable %s" % name, pid))
        if q.get("accepting") is not None:
            if q["accepting"]:
                out.append(chk("queue_accepting", "ok", "'%s' đang nhận lệnh in." % name, printer_id=pid))
            else:
                out.append(chk("queue_accepting", "fail", "'%s' không nhận lệnh in mới." % name,
                               "Chạy: sudo cupsaccept %s" % name, pid))
        if q.get("state_items") is not None:
            out.append(state_check(q["state_items"], q.get("state", ""), pid, "'%s'" % name))
        if q.get("duplex") is not None or q.get("duplex_known"):
            out.append(duplex_check(model, q.get("duplex"), pid, q.get("duplex_unit_off", False)))
    return out


def driver_checks(name: str, pid: str, model: str, driver: str) -> List[Dict[str, Any]]:
    out = [chk("driver_installed", "ok", "'%s' dùng driver: %s." % (name, driver), printer_id=pid)]
    ev = evaluate_driver(model, driver)
    if ev["match"] is True:
        note = "cùng dòng máy" if ev["level"] == "family" else "đúng model"
        out.append(chk("driver_matches_model", "ok", "Driver '%s' %s với '%s'." % (driver, note, model), printer_id=pid))
    elif ev["match"] is False:
        out.append(chk("driver_matches_model", "warn" if ev["generic"] else "fail",
                       "Driver '%s' dành cho dòng máy khác, máy đang cắm là '%s'." % (driver, model),
                       "Cài driver đúng model từ support.brother.com rồi tạo lại hàng đợi.", pid))
    else:
        out.append(chk("driver_matches_model", "info",
                       "Không so khớp được driver '%s' với model '%s' (tên driver không nêu model)." % (driver, model),
                       printer_id=pid))
    if ev["generic"]:
        out.append(chk("driver_is_generic", "warn",
                       "Driver '%s' là driver chung (%s): in được cơ bản nhưng có thể thiếu tính năng "
                       "(2 mặt, khay, chất lượng) hoặc in sai." % (driver, ev["generic_reason"]),
                       "Cài driver chính hãng Brother cho đúng model nếu in lỗi.", pid))
    else:
        kind = "driver cộng đồng (brlaser/ptouch)" if ev["third_party"] else "driver theo model"
        out.append(chk("driver_is_generic", "ok", "Driver '%s' là %s." % (driver, kind), printer_id=pid))
    return out


def duplex_check(model: str, has_duplex: Optional[bool], pid: str, unit_off: bool = False) -> Dict[str, Any]:
    exp = expects_duplex(model)
    if has_duplex is None:
        return chk("duplex_unit", "info", "Chưa xác định được máy in có in 2 mặt hay không.", printer_id=pid)
    if has_duplex and unit_off:
        return chk("duplex_unit", "warn", "Driver có tùy chọn 2 mặt nhưng bộ in 2 mặt (Duplexer) đang để 'chưa lắp'.",
                   "Trong cấu hình driver / lpoptions, bật 'Duplex Unit installed'.", pid)
    if has_duplex:
        return chk("duplex_unit", "ok", "Driver có hỗ trợ in 2 mặt.", printer_id=pid)
    if exp:
        return chk("duplex_unit", "warn",
                   "Model %s có in 2 mặt tự động nhưng driver hiện tại không có tùy chọn 2 mặt." % (model or "?"),
                   "Dùng driver đúng model (driver chung thường thiếu in 2 mặt).", pid)
    return chk("duplex_unit", "info", "Máy in không có bộ in 2 mặt tự động (theo model).", printer_id=pid)


# ------------------------------------------------------------------ report

def public_devices(devices: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    keys = ("vendor_id", "product_id", "manufacturer", "product", "serial", "port", "speed",
            "is_printer_class", "queue", "driver", "driver_matches_model")
    return [{k: d.get(k, "" if k in ("manufacturer", "product", "serial", "port", "speed") else None) for k in keys}
            for d in devices]


def build_report(os_info: Dict[str, Any], devices: List[Dict[str, Any]], checks: List[Dict[str, Any]]) -> Dict[str, Any]:
    from .. import __version__
    return {"generated_at": int(time.time()), "agent_version": __version__, "os": os_info,
            "devices": public_devices(devices), "checks": checks}


def speed_label(mbps: str) -> str:
    m = {"1.5": "1.5 Mb/s (USB 1.0 low-speed)", "12": "12 Mb/s (USB 1.1 full-speed)",
         "480": "480 Mb/s (USB 2.0 high-speed)", "5000": "5 Gb/s (USB 3.0)",
         "10000": "10 Gb/s (USB 3.1)", "20000": "20 Gb/s (USB 3.2)"}
    return m.get((mbps or "").strip(), (mbps or "").strip())


# ------------------------------------------------------------------ CUPS gathering (Linux + macOS)

def _brotherish(name: str, uri: str, model: str) -> bool:
    blob = (name + " " + uri + " " + model).lower()
    return "brother" in blob or uri.lower().startswith("usb://") or bool(model_tokens(blob))


def duplex_unit_off(opts: Optional[Dict[str, Dict[str, Any]]]) -> bool:
    """PPD has a Duplex option but the installable duplex unit is set to 'not installed'."""
    for name, o in (opts or {}).items():
        if name.lower().startswith(("duplexunit", "duplexer", "optionduplex", "option")) and \
                "duplex" in (name + " " + o.get("text", "")).lower() and \
                (o.get("default") or "").lower() in ("false", "notinstalled", "no", "none"):
            return True
    return False


def gather_cups(dl: Deadline, runner: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """Run the read-only CUPS commands. Result keys: missing, running, queues[], lpinfo (Cmd), usb_uris[]."""
    from ..backends.cups import parse_lpstat_v
    from ..capabilities import capabilities_from_ppd, parse_lpoptions_l

    def r(args: List[str], t: float = 15.0) -> Cmd:
        return run_cmd(args, t, dl, runner)

    g: Dict[str, Any] = {"missing": False, "running": None, "queues": [], "lpinfo": Cmd(error="budget"),
                         "usb_uris": [], "other_queues": 0}
    sched = r(["lpstat", "-r"])
    if sched.error == "notfound":
        g["missing"] = True
        return g
    g["running"] = sched.ok and "not running" not in sched.out.lower() and "running" in sched.out.lower()
    if not g["running"]:
        g["sched_text"] = sched.text
        return g
    uris = parse_lpstat_v(r(["lpstat", "-v"]).out)
    states = parse_lpstat_l_p(r(["lpstat", "-l", "-p"]).out)
    accepting = parse_lpstat_a(r(["lpstat", "-a"]).out)
    for name in dict.fromkeys(list(uris) + list(states)):
        if dl.expired():
            break
        kv = parse_lpoptions_p(r(["lpoptions", "-p", name]).out)
        model = kv.get("printer-make-and-model", "")
        uri = uris.get(name) or kv.get("device-uri", "")
        if not _brotherish(name, uri, model):
            g["other_queues"] += 1
            continue
        st = states.get(name, {})
        reasons = [x for x in re.split(r"[,\s]+", kv.get("printer-state-reasons", "")) if x]
        reasons += [a for a in st.get("alerts", []) if a not in reasons]
        opts = parse_lpoptions_l(r(["lpoptions", "-p", name, "-l"]).out)
        caps = capabilities_from_ppd(opts)
        acc = accepting.get(name)
        if acc is None and "printer-is-accepting-jobs" in kv:
            acc = kv["printer-is-accepting-jobs"].lower() == "true"
        g["queues"].append({
            "name": name, "uri": uri, "driver": model or None, "model_hint": model,
            "enabled": st.get("enabled"), "accepting": acc, "state": st.get("state", ""),
            "reason": st.get("reason", ""), "state_items": explain_reasons(reasons),
            "duplex": caps["duplex"], "duplex_known": bool(opts), "duplex_unit_off": duplex_unit_off(opts)})
    lp = r(["lpinfo", "--include-schemes", "usb", "-v"], 20)
    if not lp.ok and lp.error == "" and re.search(r"unknown|unrecogni|option", lp.text, re.I) and "orbidden" not in lp.text:
        lp = r(["lpinfo", "-v"], 25)
    g["lpinfo"] = lp
    g["usb_uris"] = parse_lpinfo_v_short(lp.out) if lp.ok else []
    return g


def permissions_check(system: str, euid: Optional[int], user_groups: List[str], system_groups: List[str],
                      lpinfo: Cmd) -> Dict[str, Any]:
    privileged = (euid == 0) or bool(set(user_groups) & set(system_groups))
    who = "root" if euid == 0 else ("thuộc nhóm %s" % "/".join(sorted(set(user_groups) & set(system_groups)))
                                      if privileged else "")
    if lpinfo.ok:
        return chk("permissions", "ok", "Chạy được lpinfo%s: agent có thể dò USB và tạo hàng đợi (lpadmin)."
                   % (" (%s)" % who if who else ""))
    why = lpinfo.text[:160] or ("không tìm thấy lệnh" if lpinfo.error == "notfound" else lpinfo.error or "lỗi không rõ")
    if system == "darwin":
        return chk("permissions", "warn",
                   "lpinfo cần quyền quản trị trên macOS (%s). Agent vẫn dùng được các máy in đã thêm sẵn." % why,
                   "Thêm máy in trong System Settings > Printers & Scanners, hoặc chạy agent bằng tài khoản quản trị.")
    if not privileged:
        return chk("permissions", "warn",
                   "Agent không chạy bằng root và user không thuộc nhóm quản trị CUPS (%s): không dò USB / "
                   "tạo hàng đợi được, chỉ dùng được hàng đợi có sẵn. (lpinfo: %s)"
                   % (", ".join(system_groups) or "lpadmin", why),
                   "Chạy agent bằng dịch vụ systemd (root) hoặc: sudo usermod -aG lpadmin $USER rồi đăng nhập lại.")
    return chk("permissions", "warn", "Có quyền (%s) nhưng lpinfo vẫn lỗi: %s" % (who, why),
               "Kiểm tra dịch vụ cups đang chạy: systemctl status cups")


def render_check(q: Dict[str, Any], dl: Deadline, runner: Optional[Callable[..., Any]] = None) -> Optional[Dict[str, Any]]:
    """Optional: push a tiny PDF through the queue's PPD filters (cupsfilter), never to the printer."""
    import shutil
    import tempfile
    from ..backends.base import make_test_pdf
    ppd = "/etc/cups/ppd/%s.ppd" % q["name"]
    if runner is None and (not shutil.which("cupsfilter") or not os.access(ppd, os.R_OK)):
        return None
    if dl.remaining() < 12:
        return None
    fd, tmp = tempfile.mkstemp(suffix=".pdf", prefix="pfh-diag-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(make_test_pdf(["pfh diag"]))
        c = run_cmd(["cupsfilter", "-p", ppd, "-m", "printer/foo", tmp], 20, dl, runner)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return render_result(c, q["name"])


def render_result(c: Cmd, name: str) -> Optional[Dict[str, Any]]:
    if c.error == "notfound":
        return None
    if c.ok and c.out:
        return chk("test_render", "ok", "Lọc thử một trang PDF qua driver của '%s' thành công." % name, printer_id=name)
    msg = (c.err or c.error or "không có dữ liệu đầu ra").strip().splitlines()
    return chk("test_render", "fail", "Lọc thử PDF qua driver của '%s' thất bại: %s" % (name, msg[-1][:200] if msg else "?"),
               "Cài lại driver / kiểm tra thiếu bộ lọc (cups-filters, ghostscript).", name)


def cups_diagnose(devices: List[Dict[str, Any]], dl: Deadline, system: str,
                  runner: Optional[Callable[..., Any]] = None, ipp_usb_active: bool = False) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Shared Linux/macOS CUPS checks. Mutates `devices` (queue/driver fields). Returns (checks, gathered)."""
    checks: List[Dict[str, Any]] = []
    g = gather_cups(dl, runner)
    install = ("sudo apt install cups printer-driver-brlaser" if system == "linux"
               else "CUPS có sẵn trên macOS; thử: sudo launchctl kickstart -k system/org.cups.cupsd")
    if g["missing"]:
        checks.append(chk("spooler_running", "fail", "Không tìm thấy lệnh CUPS (lpstat): CUPS chưa được cài.", install))
        for d in devices:
            d["queue"], d["driver"], d["driver_matches_model"] = None, None, None
        return checks, g
    if not g["running"]:
        checks.append(chk("spooler_running", "fail", "Dịch vụ CUPS (cupsd) không chạy: %s" % g.get("sched_text", ""),
                          "sudo systemctl enable --now cups" if system == "linux" else install))
        for d in devices:
            d["queue"], d["driver"], d["driver_matches_model"] = None, None, None
        return checks, g
    checks.append(chk("spooler_running", "ok", "CUPS đang chạy (%d hàng đợi liên quan Brother/USB%s)." %
                      (len(g["queues"]), ", bỏ qua %d hàng đợi khác" % g["other_queues"] if g["other_queues"] else "")))
    # backend_sees_device
    lp = g["lpinfo"]
    for d in devices:
        label = dev_label(d)
        if not lp.ok:
            checks.append(chk("backend_sees_device", "warn",
                              "%s: không kiểm tra được CUPS có thấy thiết bị không (lpinfo lỗi: %s)." % (label, lp.text[:120] or lp.error),
                              "Chạy agent với quyền root / nhóm lpadmin."))
            continue
        same = [u for u in g["usb_uris"] if same_model(usb_uri_identity(u)[0], d.get("product", ""))]
        seen = [u for u in same if d.get("serial") and (usb_uri_identity(u)[1] == d["serial"].lower())] \
            or (same if len([x for x in devices if same_model(x.get("product", ""), d.get("product", ""))]) == 1 else [])
        if seen:
            checks.append(chk("backend_sees_device", "ok", "%s: CUPS thấy qua %s." % (label, seen[0])))
        elif ipp_usb_active:
            checks.append(chk("backend_sees_device", "info",
                              "%s: backend usb của CUPS không liệt kê thiết bị vì ipp-usb đang giữ nó; truy cập qua ipp://localhost:60000." % label))
        else:
            checks.append(chk("backend_sees_device", "fail",
                              "%s: thiết bị cắm vào nhưng backend usb của CUPS không thấy (lpinfo -v không liệt kê)." % label,
                              "Cắm lại cáp USB, khởi động lại CUPS (sudo systemctl restart cups); kiểm tra xung đột usblp/ipp-usb."))
    queues = g["queues"]
    bind_cups_queues(devices, queues)
    link_devices(devices, queues)
    checks += queue_checks(devices, queues)
    for q in queues[:2]:
        tr = render_check(q, dl, runner)
        if tr:
            checks.append(tr)
    return checks, g
