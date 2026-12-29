"""macOS diagnostics: system_profiler USB scan + CUPS."""
from __future__ import annotations

import json
import logging
import os
import platform
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from .common import (BROTHER_VID, Deadline, chk, cups_diagnose, device_checks, parse_cups_files_conf,
                     permissions_check, run_cmd, same_model, usb_uri_identity)

log = logging.getLogger("pfh_agent.diagnostics.darwin")

SPEEDS = {"low_speed": "1.5 Mb/s (USB 1.0 low-speed)", "full_speed": "12 Mb/s (USB 1.1 full-speed)",
          "high_speed": "480 Mb/s (USB 2.0 high-speed)", "super_speed": "5 Gb/s (USB 3.0)",
          "super_speed_plus": "10 Gb/s (USB 3.1)"}


def _walk(items: List[Dict[str, Any]], bus: str, out: List[Dict[str, Any]]) -> None:
    for it in items or []:
        if not isinstance(it, dict):
            continue
        out.append(dict(it, _bus=bus))
        _walk(it.get("_items") or [], bus, out)


def parse_system_profiler(text: str) -> Optional[List[Dict[str, Any]]]:
    """`system_profiler SPUSBDataType -json` (or SPUSBHostDataType) -> Brother devices as UsbDevice dicts.
    None if the JSON is unusable."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    flat: List[Dict[str, Any]] = []
    for key, buses in (data or {}).items():
        if isinstance(buses, list):
            for b in buses:
                if isinstance(b, dict):
                    _walk(b.get("_items") or [], str(b.get("_name", "")), flat)
    devs: List[Dict[str, Any]] = []
    for it in flat:
        vid = str(it.get("vendor_id", "")).lower()
        if "0x04f9" not in vid and "brother" not in str(it.get("manufacturer", "")).lower():
            continue
        pid = str(it.get("product_id", "")).lower().replace("0x", "").split()[0] if it.get("product_id") else ""
        loc = str(it.get("location_id", "")).split("/")[0].strip().split(" ")[0]
        name = str(it.get("_name", ""))
        speed = str(it.get("device_speed", ""))
        devs.append({
            "vendor_id": BROTHER_VID, "product_id": pid,
            "manufacturer": str(it.get("manufacturer", "")).strip() or "Brother",
            "product": name, "serial": str(it.get("serial_num", "")).strip(),
            "port": ("Location %s" % loc) if loc else "", "speed": SPEEDS.get(speed, speed.replace("_", " ")),
            "is_printer_class": "hub" not in name.lower(), "_bus": it.get("_bus", "")})
    return devs


def diagnose(dl: Deadline, runner: Optional[Callable[..., Any]] = None
             ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    ver = platform.mac_ver()[0]
    os_info = {"system": "darwin", "release": platform.release(), "version": platform.version(),
               "arch": platform.machine(), "distro": "macOS %s" % ver if ver else "macOS"}
    checks = [chk("os", "ok", "macOS %s, %s." % (ver or "?", platform.machine()))]
    devices: Optional[List[Dict[str, Any]]] = None
    err = ""
    for dt in ("SPUSBDataType", "SPUSBHostDataType"):
        c = run_cmd(["system_profiler", dt, "-json"], 25, dl, runner)
        if c.ok:
            devices = parse_system_profiler(c.out)
            if devices:
                break
        else:
            err = c.text[:120] or c.error
    if devices is None:
        checks.append(chk("usb_scan", "fail", "Không chạy được system_profiler để liệt kê USB (%s)." % err,
                          "Chạy agent trong phiên đăng nhập của người dùng; kiểm tra system_profiler."))
    else:
        checks.append(chk("usb_scan", "ok", "system_profiler: %d thiết bị Brother." % len(devices)))
    scan_ok = devices is not None
    devices = devices or []
    checks += device_checks(devices, [], scan_ok=scan_ok)
    cups_checks, g = cups_diagnose(devices, dl, "darwin", runner)
    # confirm the printer interface with CUPS' own view when available
    for d in devices:
        if any(same_model(usb_uri_identity(u)[0], d["product"]) for u in g.get("usb_uris", [])):
            d["is_printer_class"] = True
    checks += cups_checks
    sg = parse_cups_files_conf(_read("/etc/cups/cups-files.conf")) or ["admin"]
    checks.append(permissions_check("darwin", os.geteuid(), [], sg, g["lpinfo"]))
    return os_info, devices, checks


def _read(path: str) -> str:
    try:
        with open(path, errors="replace") as f:
            return f.read()
    except OSError:
        return ""
