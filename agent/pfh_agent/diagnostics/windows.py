"""Windows diagnostics: PowerShell (CIM / PnP / Get-Printer*) + win32print, binding printer -> port -> USB device."""
from __future__ import annotations

import json
import logging
import os
import platform
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from .common import (BROTHER_VID, Deadline, chk, compare_model, dev_label, device_checks, link_devices, model_tokens,
                     queue_checks, run_cmd)

log = logging.getLogger("pfh_agent.diagnostics.windows")

PS = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]
PS_PREFIX = "$ErrorActionPreference='SilentlyContinue'; [Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "

PS_USB = PS_PREFIX + r"""
function Prop($id,$key){ (Get-PnpDeviceProperty -InstanceId $id -KeyName $key -ErrorAction SilentlyContinue).Data }
$e = @(Get-CimInstance Win32_PnPEntity | Where-Object {
    $_.PNPDeviceID -like 'USB\VID_04F9*' -or ($_.PNPDeviceID -like 'USBPRINT\*' -and ($_.PNPDeviceID -match 'BROTHER' -or $_.Name -match 'Brother')) } |
  ForEach-Object {
    [pscustomobject]@{
      InstanceId=$_.PNPDeviceID; Name=$_.Name; Manufacturer=$_.Manufacturer; Status=$_.Status;
      ConfigManagerErrorCode=[int]$_.ConfigManagerErrorCode; PNPClass=$_.PNPClass; Service=$_.Service;
      Location=[string](Prop $_.PNPDeviceID 'DEVPKEY_Device_LocationInfo');
      Parent=[string](Prop $_.PNPDeviceID 'DEVPKEY_Device_Parent');
      BusDesc=[string](Prop $_.PNPDeviceID 'DEVPKEY_Device_BusReportedDeviceDesc') } })
ConvertTo-Json -InputObject $e -Depth 4 -Compress
"""

PS_PRINTERS = PS_PREFIX + r"""
$p = @(Get-Printer | ForEach-Object { [pscustomobject]@{ Name=$_.Name; DriverName=$_.DriverName; PortName=$_.PortName;
    PrinterStatus=[string]$_.PrinterStatus; Type=[string]$_.Type } })
$w = @(Get-CimInstance Win32_Printer | ForEach-Object { [pscustomobject]@{ Name=$_.Name; WorkOffline=$_.WorkOffline;
    DetectedErrorState=$_.DetectedErrorState; PrinterStatus=$_.PrinterStatus; Default=$_.Default } })
$ports = @(Get-PrinterPort | ForEach-Object { [pscustomobject]@{ Name=$_.Name; Description=$_.Description;
    PortMonitor=$_.PortMonitor; PrinterHostAddress=$_.PrinterHostAddress } })
$d = @(Get-PrinterDriver | ForEach-Object { [pscustomobject]@{ Name=$_.Name; Manufacturer=$_.Manufacturer } })
$s = Get-Service Spooler
ConvertTo-Json -InputObject @{ printers=$p; wmi=$w; ports=$ports; drivers=$d; spooler=[string]$s.Status } -Depth 4 -Compress
"""

CM_CODES = {
    1: "thiết bị cấu hình sai", 3: "driver bị hỏng hoặc thiếu bộ nhớ", 10: "thiết bị không khởi động được",
    12: "xung đột tài nguyên", 14: "cần khởi động lại máy", 18: "cần cài lại driver", 19: "registry bị lỗi",
    21: "Windows đang gỡ thiết bị", 22: "thiết bị đang bị vô hiệu hóa", 24: "thiết bị không có mặt / chưa hoạt động",
    28: "chưa cài driver cho thiết bị", 29: "thiết bị bị tắt trong BIOS/firmware", 31: "Windows không tải được driver",
    32: "dịch vụ driver bị tắt", 33: "không xác định được tài nguyên", 34: "cần cấu hình thủ công",
    35: "BIOS thiếu bảng tài nguyên", 36: "xung đột IRQ", 37: "driver khởi tạo thất bại",
    38: "không tải được driver (bản trước còn trong bộ nhớ)", 39: "driver bị hỏng / thiếu", 40: "registry của dịch vụ driver bị lỗi",
    41: "Windows tải driver nhưng không thấy thiết bị", 42: "trùng thiết bị", 43: "Windows đã dừng thiết bị vì thiết bị báo lỗi (thường do cáp/cổng USB hoặc máy in treo)",
    44: "ứng dụng/dịch vụ đã dừng thiết bị", 45: "thiết bị không còn kết nối", 46: "Windows đang tắt máy",
    47: "thiết bị đã được chuẩn bị để tháo", 48: "driver bị chặn", 49: "registry quá lớn", 52: "driver chưa được ký số",
}
CM_FIX = {28: "Cài driver Brother (support.brother.com) hoặc để Windows Update tìm driver.",
          43: "Rút cáp USB, tắt/bật máy in, thử cổng USB trực tiếp trên máy (không qua hub) và cáp khác.",
          10: "Rút cáp USB, tắt/bật máy in, cắm lại; nếu vẫn lỗi cài lại driver Brother.",
          22: "Device Manager > chuột phải thiết bị > Enable device."}

PRINTER_STATUS = ["Normal", "Paused", "Error", "PendingDeletion", "PaperJam", "PaperOut", "ManualFeed", "PaperProblem",
                  "Offline", "IOActive", "Busy", "Printing", "OutputBinFull", "NotAvailable", "Waiting", "Processing",
                  "Initializing", "WarmingUp", "TonerLow", "NoToner", "PagePunt", "UserIntervention", "OutOfMemory",
                  "DoorOpen", "ServerUnknown", "PowerSave"]
STATUS_EXPLAIN = {
    "paused": ("warn", "Máy in đang tạm dừng (Paused)", "Settings > Printers > mở hàng đợi > Resume."),
    "error": ("fail", "Máy in báo lỗi", "Xem đèn/màn hình máy in."),
    "paperjam": ("fail", "Kẹt giấy", "Mở nắp máy in, gỡ giấy kẹt."),
    "paperout": ("fail", "Hết giấy", "Nạp giấy vào khay."),
    "paperproblem": ("fail", "Vấn đề về giấy (hết/kẹt/sai khổ)", "Kiểm tra khay giấy."),
    "offline": ("fail", "Máy in đang offline (tắt nguồn, rút cáp hoặc Windows không liên lạc được)",
                "Bật nguồn, kiểm tra cáp USB; bỏ chọn 'Use Printer Offline' nếu có."),
    "outputbinfull": ("fail", "Khay ra giấy đã đầy", "Lấy giấy ra khỏi khay ra."),
    "notavailable": ("fail", "Máy in không khả dụng", "Bật nguồn máy in và cắm lại cáp USB."),
    "tonerlow": ("warn", "Sắp hết mực (toner)", "Chuẩn bị thay hộp mực."),
    "notoner": ("fail", "Hết mực (toner)", "Thay hộp mực."),
    "userintervention": ("fail", "Máy in cần người dùng can thiệp (xem màn hình/đèn báo)", ""),
    "outofmemory": ("fail", "Máy in hết bộ nhớ", "Tắt/bật máy in, in ít trang hơn."),
    "dooropen": ("fail", "Nắp máy in đang mở", "Đóng chặt nắp máy in."),
    "powersave": ("info", "Máy in đang ở chế độ tiết kiệm điện", ""),
    "warmingup": ("info", "Máy in đang khởi động", ""),
    "initializing": ("info", "Máy in đang khởi tạo", ""),
}
DETECTED_ERROR = {3: ("warn", "Sắp hết giấy", ""), 4: ("fail", "Hết giấy", "Nạp giấy vào khay."),
                  5: ("warn", "Sắp hết mực (toner)", "Chuẩn bị thay hộp mực."), 6: ("fail", "Hết mực (toner)", "Thay hộp mực."),
                  7: ("fail", "Nắp máy in đang mở", "Đóng chặt nắp máy in."),
                  8: ("fail", "Kẹt giấy", "Mở nắp máy in, gỡ giấy kẹt."),
                  9: ("fail", "Máy in đang offline", "Bật nguồn, kiểm tra cáp USB."),
                  10: ("warn", "Máy in yêu cầu bảo dưỡng", ""), 11: ("fail", "Khay ra giấy đã đầy", "Lấy giấy ra.")}


def pjl_checks(queues: List[Tuple[str, str, str]], pjl_fn: Optional[Callable[[str, str, str], Tuple[str, str]]] = None) -> List[Dict[str, Any]]:
    """One check line per Brother USB queue with the raw `@PJL INFO STATUS` reply (or why it could not be read)."""
    out: List[Dict[str, Any]] = []
    if pjl_fn is None:
        if platform.system().lower() != "windows":
            return out
        from .. import pjlusb
        pjl_fn = lambda n, port, drv: pjlusb.diagnostic_line(None, n, port, drv)  # noqa: E731
    for name, port, driver in queues[:4]:
        if not port.upper().startswith("USB"):
            continue
        try:
            status, text = pjl_fn(name, port, driver)
        except Exception as e:
            status, text = "info", "@PJL INFO STATUS không đọc được: %s" % str(e)[:160]
        out.append(chk("pjl_status", status, "%s (%s): %s" % (name, port, text), printer_id=name,
                       title="Trạng thái PJL (giấy/mực) qua USB"))
    return out


# ------------------------------------------------------------------ parsers

def as_list(text: str) -> List[Dict[str, Any]]:
    """ConvertTo-Json output -> list of dicts (single object, array, {'value': [...], 'Count': n}, empty)."""
    t = (text or "").strip().lstrip("\ufeff")
    if not t:
        return []
    try:
        data = json.loads(t)
    except ValueError:
        return []
    if isinstance(data, dict) and "value" in data and isinstance(data["value"], list):
        data = data["value"]
    if isinstance(data, dict):
        return [data]
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def parse_json_obj(text: str) -> Dict[str, Any]:
    try:
        d = json.loads((text or "").strip().lstrip("\ufeff"))
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _lst(v: Any) -> List[Dict[str, Any]]:
    if isinstance(v, dict):
        if isinstance(v.get("value"), list):
            return [x for x in v["value"] if isinstance(x, dict)]
        return [v]
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


_NODE_RE = re.compile(r"^USB\\VID_04F9&PID_([0-9A-F]{4})(&MI_[0-9A-F]{2})?\\(.+)$", re.I)
_PORT_RE = re.compile(r"&(USB\d+)$", re.I)


def build_usb_devices(entities: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """PnP entities -> (UsbDevice dicts, {'USB001': device index}) using the USBPRINT instance id suffix
    (...&USB001) and the Parent chain (USBPRINT -> [USB\\..&MI_xx ->] USB\\VID_04F9&PID_xxxx\\serial)."""
    by_id = {str(e.get("InstanceId", "")).lower(): e for e in entities}
    nodes: List[Dict[str, Any]] = []
    for e in entities:
        m = _NODE_RE.match(str(e.get("InstanceId", "")))
        if m and not m.group(2):
            serial = m.group(3)
            nodes.append({"e": e, "pid": m.group(1).lower(), "serial": "" if "&" in serial else serial,
                          "usbprint": [], "children": []})
    node_by_id = {str(n["e"]["InstanceId"]).lower(): n for n in nodes}

    def node_of(entity: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        cur, hops = entity, 0
        while cur is not None and hops < 4:
            hops += 1
            par = str(cur.get("Parent", "")).lower()
            if par in node_by_id:
                return node_by_id[par]
            cur = by_id.get(par)
        return None

    port_map: Dict[str, Any] = {}
    for e in entities:
        iid = str(e.get("InstanceId", ""))
        if iid.upper().startswith("USBPRINT\\"):
            n = node_of(e)
            if n is None:
                pm = re.search(r"PID_([0-9A-F]{4})", str(e.get("Parent", "")), re.I)
                cands = [x for x in nodes if pm and x["pid"] == pm.group(1).lower()] or (nodes if len(nodes) == 1 else [])
                n = cands[0] if len(cands) == 1 else None
            if n is not None:
                n["usbprint"].append(e)
                pm2 = _PORT_RE.search(iid)
                if pm2:
                    port_map[pm2.group(1).upper()] = n
        elif _NODE_RE.match(iid) and _NODE_RE.match(iid).group(2):
            n = node_of(e)
            if n is not None:
                n["children"].append(e)
    devices: List[Dict[str, Any]] = []
    for n in nodes:
        e = n["e"]
        up = n["usbprint"][0] if n["usbprint"] else {}
        product = (str(e.get("BusDesc") or "").strip() or re.sub(r"^Brother\s+", "", str(up.get("Name") or ""), flags=re.I).strip()
                   or str(e.get("Name") or ""))
        printer_class = bool(n["usbprint"]) or any(str(c.get("Service", "")).lower() == "usbprint" for c in n["children"]) \
            or str(e.get("Service", "")).lower() == "usbprint"
        errors = [(str(x.get("Name") or x.get("InstanceId")), int(x.get("ConfigManagerErrorCode") or 0))
                  for x in [e] + n["usbprint"] + n["children"] if int(x.get("ConfigManagerErrorCode") or 0) != 0]
        loc = str(e.get("Location") or "").strip()
        devices.append({"vendor_id": BROTHER_VID, "product_id": n["pid"],
                        "manufacturer": str(e.get("Manufacturer") or "Brother").strip() or "Brother",
                        "product": product, "serial": n["serial"], "port": loc, "speed": "",
                        "is_printer_class": printer_class, "_errors": errors, "_ports": [],
                        "_status": str(e.get("Status") or "")})
    idx = {id(n): i for i, n in enumerate(nodes)}
    ports = {p: idx[id(n)] for p, n in port_map.items()}
    for p, i in ports.items():
        devices[i]["_ports"].append(p)
    return devices, ports


def cm_meaning(code: int) -> str:
    return CM_CODES.get(code, "lỗi cấu hình thiết bị (mã %d)" % code)


def explain_win_state(p: Dict[str, Any], w: Dict[str, Any]) -> List[Tuple[str, str, str]]:
    items: List[Tuple[str, str, str]] = []
    st = p.get("PrinterStatus")
    if isinstance(st, int) or (isinstance(st, str) and st.isdigit()):
        i = int(st)
        st = PRINTER_STATUS[i] if 0 <= i < len(PRINTER_STATUS) else ""
    key = str(st or "").replace(" ", "").lower()
    if key in STATUS_EXPLAIN:
        items.append(STATUS_EXPLAIN[key])
    if w.get("WorkOffline") is True and not any("offline" in i[1].lower() for i in items):
        items.append(STATUS_EXPLAIN["offline"][:2] + ("Bỏ chọn 'Use Printer Offline' trong hàng đợi máy in.",))
    try:
        det = int(w.get("DetectedErrorState") or 0)
    except (TypeError, ValueError):
        det = 0
    if det in DETECTED_ERROR and not any(DETECTED_ERROR[det][1] == i[1] for i in items):
        items.append(DETECTED_ERROR[det])
    wst = w.get("PrinterStatus")
    if wst == 7 and not items:
        items.append(STATUS_EXPLAIN["offline"])
    elif wst == 6 and not items:
        items.append(("fail", "Máy in đã dừng in", ""))
    return items


def bind_windows(devices: List[Dict[str, Any]], port_map: Dict[str, int],
                 printers: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Printers (already filtered to Brother) -> queue dicts bound to devices via USB port, then by model."""
    queues: List[Dict[str, Any]] = []
    for d in devices:
        d["_queues"] = []
    claimed = set(port_map.values())
    usb_printers = [p for p in printers if re.match(r"^USB\d+$", str(p.get("PortName", "")), re.I)]
    for p in printers:
        port = str(p.get("PortName", ""))
        q = {"name": p["Name"], "uri": port, "driver": p.get("DriverName") or None, "model_hint": p.get("DriverName") or "",
             "device": None, "bind": "network", "candidates": [], "usb_port": ""}
        if re.match(r"^USB\d+$", port, re.I):
            q["usb_port"] = port.upper()
            if q["usb_port"] in port_map:
                q["device"], q["bind"] = port_map[q["usb_port"]], "port"
            else:
                tokens = model_tokens(p["Name"] + " " + (p.get("DriverName") or ""))
                free = [i for i in range(len(devices)) if i not in claimed]
                cands = [i for i in free if tokens and compare_model(devices[i]["product"], " ".join(tokens)) in ("exact", "family")]
                if not cands and not tokens and len(devices) == 1 and len(usb_printers) == 1:
                    cands = [0]
                q["candidates"] = cands or free
                if len(cands) == 1:
                    q["device"], q["bind"] = cands[0], "model"
                elif len(cands) > 1:
                    q["bind"] = "ambiguous"
                else:
                    q["bind"] = "none"
        queues.append(q)
    for qi, q in enumerate(queues):
        if q["device"] is not None:
            devices[q["device"]]["_queues"].append(qi)
    return queues


def is_brother_printer(p: Dict[str, Any]) -> bool:
    return "brother" in (str(p.get("Name", "")) + " " + str(p.get("DriverName", ""))).lower()


def merge_printers(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    wmi = {str(x.get("Name")): x for x in _lst(data.get("wmi"))}
    out = []
    for p in _lst(data.get("printers")):
        q = dict(p)
        q["_w"] = wmi.get(str(p.get("Name")), {})
        out.append(q)
    if not out:  # Get-Printer unavailable: fall back to WMI rows
        for name, w in wmi.items():
            out.append({"Name": name, "DriverName": w.get("DriverName"), "PortName": w.get("PortName"),
                        "PrinterStatus": "", "_w": w})
    return out


def _duplex_of(name: str, port: str) -> Optional[bool]:
    try:
        import win32print  # type: ignore
        v = win32print.DeviceCapabilities(name, port, 7)
        return bool(v) if isinstance(v, int) and v >= 0 else None
    except Exception:
        return None


def diagnose(dl: Deadline, runner: Optional[Callable[..., Any]] = None, duplex_fn: Optional[Callable[[str, str], Optional[bool]]] = None,
             pjl_fn: Optional[Callable[[str, str, str], Tuple[str, str]]] = None) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    release, version = platform.release(), platform.version()
    try:
        if int(version.split(".")[2]) >= 22000:
            release = "11"
    except (IndexError, ValueError):
        pass
    os_info = {"system": "windows", "release": release, "version": version, "arch": platform.machine()}
    checks = [chk("os", "ok", "Windows %s (build %s), %s." % (release, version, platform.machine()))]

    c = run_cmd(PS + [PS_USB], 30, dl, runner)
    scan_ok = c.ok
    entities = as_list(c.out) if c.ok else []
    if not c.ok:
        checks.append(chk("usb_scan", "warn", "Không chạy được PowerShell để liệt kê USB: %s" %
                          (c.text[:160] or c.error), "Đảm bảo PowerShell chạy được (không bị chặn bởi chính sách)."))
    else:
        checks.append(chk("usb_scan", "ok", "Win32_PnPEntity: %d mục liên quan Brother." % len(entities)))
    devices, port_map = build_usb_devices(entities)
    checks += device_checks(devices, [], scan_ok=scan_ok,
                            not_present_fix="Cắm cáp USB, bật máy in; nếu đã cắm mà không thấy, thử cổng/cáp khác (Device Manager > Universal Serial Bus).")
    for d in devices:
        if d["_errors"]:
            checks.append(chk("usb_conflict", "fail", "%s: Windows báo lỗi thiết bị: %s." % (
                dev_label(d), "; ".join("%s -> mã %d (%s)" % (n, code, cm_meaning(code)) for n, code in d["_errors"])),
                " ".join(dict.fromkeys(CM_FIX[c2] for _, c2 in d["_errors"] if c2 in CM_FIX))
                or "Mở Device Manager, xem thiết bị có dấu chấm than, cài lại driver Brother."))
        else:
            checks.append(chk("usb_conflict", "ok", "%s: Windows PnP không báo lỗi (Status %s)." % (dev_label(d), d["_status"] or "OK")))

    queues_for_pjl: List[Tuple[str, str, str]] = []
    p = run_cmd(PS + [PS_PRINTERS], 30, dl, runner)
    data = parse_json_obj(p.out) if p.ok else {}
    if not p.ok:
        checks.append(chk("spooler_running", "warn", "Không đọc được trạng thái máy in/Spooler: %s" % (p.text[:160] or p.error),
                          "Chạy: Get-Service Spooler trong PowerShell."))
        queues: List[Dict[str, Any]] = []
        printers = []
    else:
        sp = str(data.get("spooler") or "")
        if sp.lower() == "running":
            checks.append(chk("spooler_running", "ok", "Print Spooler đang chạy."))
        else:
            checks.append(chk("spooler_running", "fail", "Print Spooler không chạy (%s)." % (sp or "không rõ"),
                              "Chạy PowerShell (Admin): Start-Service Spooler; Set-Service Spooler -StartupType Automatic"))
        printers = [x for x in merge_printers(data) if is_brother_printer(x)]
        queues = bind_windows(devices, port_map, printers)
        dfn = duplex_fn or _duplex_of
        for q, pr in zip(queues, printers):
            w = pr.get("_w") or {}
            q["state_items"] = explain_win_state(pr, w)
            q["state"] = str(pr.get("PrinterStatus") or "").lower()
            q["enabled"] = str(pr.get("PrinterStatus") or "").lower() != "paused"
            q["reason"] = "Paused" if q["enabled"] is False else ""
            q["enable_fix"] = "Mở hàng đợi máy in và chọn Resume (hoặc Resume-Printer trong PowerShell)."
            dup = dfn(pr["Name"], str(pr.get("PortName", "")))
            if dup is not None:
                q["duplex"], q["duplex_known"] = dup, True
        queues_for_pjl = [(str(pr.get("Name", "")), str(pr.get("PortName", "")), str(pr.get("DriverName", ""))) for pr in printers]
        link_devices(devices, queues)
        if not queues and devices:
            pass  # queue_exists check below reports it
        checks += queue_checks(devices, queues, is_win=True)
    checks += pjl_checks(queues_for_pjl, pjl_fn)
    try:
        from ..state import default_state_path
        checks.append(chk("agent_log", "ok", "File log của agent: %s (xoay vòng 1 MB x 3)." %
                          os.path.join(os.path.dirname(default_state_path()), "agent.log")))
    except Exception:
        pass
    checks.append(chk("permissions", "ok", "Windows không yêu cầu quyền Administrator để in; agent chạy bằng user hiện tại."))
    return os_info, devices, checks
