"""Linux diagnostics: sysfs USB scan + CUPS."""
from __future__ import annotations

import logging
import os
import platform
from typing import Any, Callable, Dict, List, Optional, Tuple

from .common import (BROTHER_VID, Cmd, Deadline, chk, cups_diagnose, dev_label, os_release_info, parse_cups_files_conf,
                     permissions_check, run_cmd, speed_label, device_checks)

log = logging.getLogger("pfh_agent.diagnostics.linux")
SYSFS_USB = "/sys/bus/usb/devices"


def _read(path: str) -> str:
    try:
        with open(path, "r", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


def scan_sysfs(root: str = SYSFS_USB, vid: str = BROTHER_VID) -> Optional[List[Dict[str, Any]]]:
    """Brother USB devices from a sysfs tree; None if the tree is unreadable.
    Interface dirs look like '1-2:1.0' next to the device dir '1-2'."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return None
    devs: List[Dict[str, Any]] = []
    for n in names:
        if ":" in n or n.startswith("usb"):
            continue
        base = os.path.join(root, n)
        if _read(os.path.join(base, "idVendor")).lower() != vid:
            continue
        ifaces = []
        for i in names:
            if i.startswith(n + ":"):
                ip = os.path.join(root, i)
                drv = os.path.join(ip, "driver")
                ifaces.append({"name": i, "cls": _read(os.path.join(ip, "bInterfaceClass")).lower(),
                               "subclass": _read(os.path.join(ip, "bInterfaceSubClass")),
                               "protocol": _read(os.path.join(ip, "bInterfaceProtocol")),
                               "driver": os.path.basename(os.path.realpath(drv)) if os.path.exists(drv) else ""})
        devs.append({"name": n, "vendor_id": vid, "product_id": _read(os.path.join(base, "idProduct")).lower(),
                     "manufacturer": _read(os.path.join(base, "manufacturer")),
                     "product": _read(os.path.join(base, "product")),
                     "serial": _read(os.path.join(base, "serial")),
                     "speed": _read(os.path.join(base, "speed")),
                     "busnum": _read(os.path.join(base, "busnum")),
                     "devpath": _read(os.path.join(base, "devpath")),
                     "interfaces": ifaces})
    return devs


def to_usb_devices(raw: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for r in raw:
        bus = (r.get("busnum") or r["name"].split("-")[0]).strip()
        try:
            bus = "%03d" % int(bus)
        except ValueError:
            pass
        out.append({
            "vendor_id": r["vendor_id"], "product_id": r["product_id"], "manufacturer": r["manufacturer"],
            "product": r["product"], "serial": r["serial"],
            "port": "Bus %s cổng %s" % (bus, r["name"]), "speed": speed_label(r["speed"]),
            "is_printer_class": any(i["cls"] == "07" for i in r["interfaces"]),
            "_raw": r})
    return out


def parse_lsusb_v(text: str) -> List[Dict[str, Any]]:
    """`lsusb -v -d 04f9:` fallback (blocks 'Bus 001 Device 004: ID 04f9:2f6c Brother ...')."""
    import re
    devs: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for line in (text or "").splitlines():
        m = re.match(r"Bus (\d+) Device (\d+): ID ([0-9a-fA-F]{4}):([0-9a-fA-F]{4})\s*(.*)$", line)
        if m:
            cur = {"name": "%s-dev%s" % (int(m.group(1)), int(m.group(2))), "vendor_id": m.group(3).lower(),
                   "product_id": m.group(4).lower(), "manufacturer": "", "product": m.group(5).replace("Brother Industries, Ltd", "").strip(),
                   "serial": "", "speed": "", "busnum": m.group(1), "devpath": m.group(2), "interfaces": [],
                   "lsusb": True}
            devs.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r"\s*(iManufacturer|iProduct|iSerial)\s+\d+\s*(.*)$", line)
        if m and m.group(2).strip():
            cur[{"iManufacturer": "manufacturer", "iProduct": "product", "iSerial": "serial"}[m.group(1)]] = m.group(2).strip()
        m = re.match(r"\s*bInterfaceClass\s+(\d+)", line)
        if m:
            cur["interfaces"].append({"name": "", "cls": "%02x" % int(m.group(1)), "subclass": "", "protocol": "", "driver": ""})
    return [d for d in devs if d["vendor_id"] == BROTHER_VID]


def usb_conflict_checks(devices: List[Dict[str, Any]], ipp_usb_active: bool,
                        queues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for d in devices:
        label = dev_label(d)
        drivers = sorted({i["driver"] for i in d["_raw"]["interfaces"] if i["cls"] == "07" and i["driver"]})
        notes, status, fix = [], "ok", ""
        if "usblp" in drivers:
            status = "info"
            notes.append("giao diện máy in đang được kernel gắn driver usblp; backend usb của CUPS dùng libusb "
                         "và tự tách usblp khi in nên thường không sao")
            fix = ("Nếu in báo 'busy'/không mở được thiết bị: sudo modprobe -r usblp và thêm 'blacklist usblp' "
                   "vào /etc/modprobe.d/blacklist-usblp.conf")
        other = [x for x in drivers if x != "usblp"]
        if other:
            status = "info"
            notes.append("giao diện máy in đang được driver %s giữ" % ", ".join(other))
        if ipp_usb_active:
            status = "info"
            notes.append("dịch vụ ipp-usb đang chạy: thiết bị được truy cập qua ipp://localhost:60000 và hàng đợi "
                         "nên dùng URI đó (ipp-usb và backend usb không dùng chung được một giao diện)")
            if not any(q.get("uri", "").startswith("ipp://localhost:60000") for q in queues) and queues:
                fix = ((fix + " | ") if fix else "") + (
                    "Đổi URI hàng đợi sang ipp://localhost:60000/ipp/print, hoặc tắt ipp-usb: sudo systemctl disable --now ipp-usb")
        if not notes:
            notes.append("giao diện máy in chưa bị driver kernel hay dịch vụ nào chiếm")
        out.append(chk("usb_conflict", status, "%s: %s." % (label, "; ".join(notes)), fix))
    return out


def groups_of_current_user() -> List[str]:
    try:
        import grp
        gids = os.getgroups()
        return [grp.getgrgid(g).gr_name for g in gids]
    except Exception:
        return []


def diagnose(dl: Deadline, runner: Optional[Callable[..., Any]] = None, sysfs_root: str = SYSFS_USB
             ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    checks: List[Dict[str, Any]] = []
    distro = os_release_info(_read("/etc/os-release"))
    os_info = {"system": "linux", "release": platform.release(), "version": platform.version(),
               "arch": platform.machine()}
    if distro:
        os_info["distro"] = distro
    checks.append(chk("os", "ok", "%s, kernel %s, %s." % (distro or "Linux", platform.release(), platform.machine())))

    raw = scan_sysfs(sysfs_root)
    via = "sysfs"
    if raw is None:
        via = "lsusb"
        c = run_cmd(["lsusb", "-v", "-d", BROTHER_VID + ":"], 20, dl, runner)
        raw = parse_lsusb_v(c.out) if c.ok or c.out else None
        if raw is None:
            checks.append(chk("usb_scan", "fail", "Không đọc được %s và cũng không chạy được lsusb (%s)." %
                              (sysfs_root, c.text[:100] or c.error),
                              "Cài usbutils (sudo apt install usbutils) hoặc chạy agent trên máy thật (không phải container thiếu /sys)."))
    devices = to_usb_devices(raw or [])
    if via == "lsusb":
        for d in devices:
            d["_class_unknown"] = not d["_raw"]["interfaces"]
    if raw is not None:
        checks.append(chk("usb_scan", "ok", "Quét USB bằng %s: %d thiết bị Brother." % (via, len(devices))))
    checks += device_checks(devices, [], scan_ok=raw is not None)

    ipp_usb = run_cmd(["systemctl", "is-active", "ipp-usb"], 5, dl, runner)
    ipp_usb_active = ipp_usb.out.strip() == "active"
    cups_checks, g = cups_diagnose(devices, dl, "linux", runner, ipp_usb_active)
    checks += usb_conflict_checks(devices, ipp_usb_active, g.get("queues", []))
    checks += cups_checks
    sg = parse_cups_files_conf(_read("/etc/cups/cups-files.conf")) or ["lpadmin", "sys", "root"]
    euid = os.geteuid() if hasattr(os, "geteuid") else None
    checks.append(permissions_check("linux", euid, groups_of_current_user(), sg, g["lpinfo"]))
    return os_info, devices, checks
