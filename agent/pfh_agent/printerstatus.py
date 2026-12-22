"""Printer supply/state reporting (docs/CONTRACT-v7.md "Printer status").

Pure helpers: a minimal IPP Get-Printer-Attributes client for the local CUPS (stdlib only), the IPP response
parser, the Windows PRINTER_STATUS_* flag mapping, and normalisation to the status object sent to the hub.
Everything degrades to ``unknown_status()`` instead of raising.
"""
from __future__ import annotations

import os
import struct
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional
from urllib.parse import quote

IPP_TIMEOUT = 5.0
GET_PRINTER_ATTRIBUTES = 0x000B
REQUESTED = ("printer-state", "printer-state-reasons", "printer-is-accepting-jobs", "marker-names",
             "marker-levels", "marker-colors", "marker-types")

# Normalised reason codes (the hub accepts exactly this set; an old hub drops reasons it does not know,
# so "output-full" / "attention" are simply ignored there; docs/CONTRACT-v9.md), see server/app/printerstatus.py).
REASONS = ("media-empty", "media-jam", "media-low", "toner-low", "toner-empty", "marker-supply-low",
           "marker-supply-empty", "door-open", "cover-open", "offline", "paused", "error", "output-full", "attention")
_REASON_ALIASES = {
    "media-needed": "media-empty", "media-empty": "media-empty", "media-jam": "media-jam",
    "media-low": "media-low", "toner-low": "toner-low", "toner-empty": "toner-empty",
    "marker-supply-low": "marker-supply-low", "marker-supply-empty": "marker-supply-empty",
    "door-open": "door-open", "cover-open": "cover-open", "offline": "offline", "shutdown": "offline",
    "connecting-to-device": "offline", "paused": "paused", "moving-to-paused": "paused",
    "output-area-full": "output-full", "output-full": "output-full", "interlock": "door-open",
}
_SUFFIXES = ("-error", "-warning", "-report")


def unknown_status(now: Optional[float] = None) -> Dict[str, Any]:
    return {"state": "unknown", "reasons": [], "markers": [], "accepting": True,
            "checked_at": now if now is not None else time.time()}


# ------------------------------------------------------------------ IPP wire format

def build_get_printer_attributes(printer_uri: str, request_id: int = 1) -> bytes:
    def attr(tag: int, name: str, value: str) -> bytes:
        n, v = name.encode(), value.encode("utf-8")
        return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v

    out = struct.pack(">BBHI", 1, 1, GET_PRINTER_ATTRIBUTES, request_id) + b"\x01"
    out += attr(0x47, "attributes-charset", "utf-8") + attr(0x48, "attributes-natural-language", "en")
    out += attr(0x45, "printer-uri", printer_uri)
    out += attr(0x44, "requested-attributes", REQUESTED[0])
    for name in REQUESTED[1:]:
        out += attr(0x44, "", name)
    return out + b"\x03"


def parse_ipp_response(data: bytes) -> Dict[str, Any]:
    """-> {"status": int, "attrs": {name: [values]}} for the printer attributes group. Raises ValueError if malformed."""
    if len(data) < 9:
        raise ValueError("IPP response too short")
    status = struct.unpack(">H", data[2:4])[0]
    pos, group, depth = 8, 0, 0
    attrs: Dict[str, List[Any]] = {}
    last: Optional[str] = None
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 0x03:
            break
        if tag <= 0x05:  # delimiter: begin attribute group
            group, last = tag, None
            continue
        if pos + 2 > len(data):
            raise ValueError("truncated attribute")
        nlen = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        name = data[pos:pos + nlen].decode("utf-8", "replace")
        pos += nlen
        if pos + 2 > len(data):
            raise ValueError("truncated attribute")
        vlen = struct.unpack(">H", data[pos:pos + 2])[0]
        pos += 2
        raw = data[pos:pos + vlen]
        if len(raw) != vlen:
            raise ValueError("truncated value")
        pos += vlen
        if tag == 0x34:  # begin collection: ignore everything nested
            depth += 1
            continue
        if tag == 0x37:
            depth = max(0, depth - 1)
            continue
        if depth or group != 0x04:
            continue
        if tag in (0x21, 0x23) and vlen == 4:
            val: Any = struct.unpack(">i", raw)[0]
        elif tag == 0x22 and vlen == 1:
            val = raw != b"\x00"
        elif tag >= 0x40:
            val = raw.decode("utf-8", "replace")
        elif tag in (0x10, 0x12, 0x13):  # unsupported / unknown / no-value
            val = None
        else:
            continue
        if name:
            last = name
            attrs.setdefault(name, []).append(val)
        elif last is not None:
            attrs[last].append(val)
    return {"status": status, "attrs": attrs}


def marker_kind(mtype: str, name: str) -> str:
    t, n = (mtype or "").lower(), (name or "").lower()
    if "waste" in t or "waste" in n:
        return "other"
    if "toner" in t or t in ("toner-cartridge",):
        return "toner"
    if t in ("opc", "drum") or "drum" in t or "drum" in n or "photo" in t:
        return "drum"
    if "ink" in t:
        return "ink"
    if "toner" in n:
        return "toner"
    if "ink" in n:
        return "ink"
    return "other"


def status_from_ipp(attrs: Dict[str, List[Any]], now: Optional[float] = None) -> Dict[str, Any]:
    """Normalise printer attributes (from parse_ipp_response) to the hub status object."""
    now = now if now is not None else time.time()
    if not attrs or "printer-state" not in attrs:
        return unknown_status(now)
    st = attrs["printer-state"][0] if attrs["printer-state"] else None
    state = {3: "idle", 4: "printing", 5: "stopped"}.get(st, "unknown")
    reasons: List[str] = []
    for r in attrs.get("printer-state-reasons", []):
        r = str(r or "").strip().lower()
        for suf in _SUFFIXES:
            if r.endswith(suf):
                r = r[:-len(suf)]
                break
        code = _REASON_ALIASES.get(r)
        if code and code not in reasons:
            reasons.append(code)
    def _txt(v):  # IPP no-value/unknown come through as None: never show the literal "None"
        return "" if v is None else str(v)
    names = [_txt(x) for x in attrs.get("marker-names", [])]
    levels = attrs.get("marker-levels", [])
    colors = [_txt(x) for x in attrs.get("marker-colors", [])]
    types = [_txt(x) for x in attrs.get("marker-types", [])]
    markers = []
    for i, name in enumerate(names[:16]):
        lv = levels[i] if i < len(levels) else None
        level = int(lv) if isinstance(lv, int) and not isinstance(lv, bool) and 0 <= lv <= 100 else None
        color = colors[i] if i < len(colors) else ""
        markers.append({"name": name[:60], "level": level, "kind": marker_kind(types[i] if i < len(types) else "", name),
                        "color": color[:20] if color.startswith("#") or color.isalpha() else ""})
    acc = attrs.get("printer-is-accepting-jobs")
    return {"state": state, "reasons": reasons, "markers": markers,
            "accepting": bool(acc[0]) if acc and isinstance(acc[0], bool) else True, "checked_at": now}


def cups_endpoint(queue: str) -> Optional[str]:
    """http://host:port/printers/<queue> of the CUPS server (CUPS_SERVER env if it is host[:port]); None for a socket."""
    srv = os.environ.get("CUPS_SERVER", "").strip()
    if srv.startswith("/"):
        return None  # unix domain socket: not supported by urllib, degrade to unknown
    host = srv.split(",")[0] or "localhost:631"
    if "@" in host or "/" in host:
        return None
    if ":" not in host.rsplit("]", 1)[-1]:
        host += ":631"
    return "http://%s/printers/%s" % (host, quote(queue, safe=""))


def query_cups(queue: str, timeout: float = IPP_TIMEOUT) -> Dict[str, Any]:
    """Ask the local CUPS for the queue's status. Never raises."""
    url = cups_endpoint(queue)
    if not url:
        return unknown_status()
    uri = "ipp://" + url[len("http://"):]
    try:
        req = urllib.request.Request(url, data=build_get_printer_attributes(uri), method="POST",
                                     headers={"Content-Type": "application/ipp"})
        # no proxies, no redirects followed beyond urllib defaults to the same trusted local server
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as r:
            data = r.read(256 * 1024)
        parsed = parse_ipp_response(data)
        if parsed["status"] >= 0x0400:
            return unknown_status()
        return status_from_ipp(parsed["attrs"])
    except (OSError, ValueError, urllib.error.URLError):
        return unknown_status()
    except Exception:
        return unknown_status()


# ------------------------------------------------------------------ Windows

ST_PAUSED, ST_ERROR, ST_PAPER_JAM, ST_PAPER_OUT = 0x1, 0x2, 0x8, 0x10
ST_OFFLINE, ST_PRINTING, ST_TONER_LOW, ST_NO_TONER = 0x80, 0x400, 0x20000, 0x40000
ST_NOT_AVAILABLE, ST_DOOR_OPEN = 0x1000, 0x400000
ATTR_WORK_OFFLINE = 0x400


def status_from_win(status: int, attributes: int = 0, now: Optional[float] = None) -> Dict[str, Any]:
    """Map GetPrinter level 2 Status/Attributes to the normalised status (no marker levels on Windows)."""
    status, attributes = int(status or 0), int(attributes or 0)
    reasons: List[str] = []
    if status & (ST_OFFLINE | ST_NOT_AVAILABLE) or attributes & ATTR_WORK_OFFLINE:
        reasons.append("offline")
    if status & ST_PAPER_OUT:
        reasons.append("media-empty")
    if status & ST_PAPER_JAM:
        reasons.append("media-jam")
    if status & ST_DOOR_OPEN:
        reasons.append("door-open")
    if status & ST_NO_TONER:
        reasons.append("toner-empty")
    elif status & ST_TONER_LOW:
        reasons.append("toner-low")
    if status & ST_ERROR:
        reasons.append("error")
    if status & ST_PAUSED:
        reasons.append("paused")
    blocking = {"offline", "media-empty", "media-jam", "door-open", "toner-empty", "error", "paused"}
    if blocking & set(reasons):
        state = "stopped"
    elif status & ST_PRINTING:
        state = "printing"
    else:
        state = "idle"
    return {"state": state, "reasons": reasons, "markers": [], "accepting": "offline" not in reasons and "paused" not in reasons,
            "checked_at": now if now is not None else time.time()}


# ------------------------------------------------------------------ extra Windows sources (all read-only)

# Reasons that stop the printer (state "stopped"); the others are warnings.
BLOCKING = {"offline", "media-empty", "media-jam", "door-open", "toner-empty", "error", "paused", "output-full", "attention"}
_ORDER = ("offline", "media-empty", "media-jam", "door-open", "toner-empty", "output-full", "attention", "error", "paused",
          "media-low", "toner-low")

# EnumJobs JOB_STATUS_* (winspool.h). Note OFFLINE is 0x20 and 0x8 is SPOOLING, not offline.
JOB_PAPEROUT, JOB_OFFLINE, JOB_BLOCKED_DEVQ, JOB_USER_INTERVENTION = 0x40, 0x20, 0x200, 0x400
JOB_GONE = 0x4 | 0x100 | 0x80   # deleting / deleted / printed: no longer tells anything about the printer


def reasons_from_job_status(statuses) -> List[str]:
    """Reasons implied by the Status bits of the printer's queued jobs: a job stuck on paper-out / user intervention /
    offline / blocked tells the problem even when GetPrinter's Status is 0 (common with USB while idle)."""
    out: List[str] = []
    for st in statuses or []:
        try:
            st = int(st or 0)
        except (TypeError, ValueError):
            continue
        if st & JOB_GONE:
            continue
        for bit, reason in ((JOB_PAPEROUT, "media-empty"), (JOB_USER_INTERVENTION, "attention"),
                            (JOB_OFFLINE, "offline"), (JOB_BLOCKED_DEVQ, "attention")):
            if st & bit and reason not in out:
                out.append(reason)
    return out


# Win32_Printer DetectedErrorState / ExtendedDetectedErrorState (Microsoft docs; 0 unknown, 1 other, 2 no error)
WMI_ERROR = {3: "media-low", 4: "media-empty", 5: "toner-low", 6: "toner-empty", 7: "door-open", 8: "media-jam",
             9: "offline", 10: "attention", 11: "output-full"}
# ExtendedPrinterStatus: 6 stopped printing, 7 offline, 8 paused, 9 error
WMI_EXT_STATUS = {6: "attention", 7: "offline", 8: "paused", 9: "error"}
# PrinterState (deprecated but still filled by many drivers)
WMI_PRINTER_STATE = {1: "paused", 2: "error", 4: "media-jam", 5: "media-empty", 7: "attention", 8: "offline",
                     12: "output-full", 13: "offline", 18: "toner-low", 19: "toner-empty", 21: "attention", 23: "door-open"}


def reasons_from_wmi(detected=None, extended=None, ext_status=None, printer_state=None) -> List[str]:
    out: List[str] = []

    def add(r: Optional[str]) -> None:
        if r and r not in out:
            out.append(r)
    for v in (detected, *(extended if isinstance(extended, (list, tuple)) else [extended])):
        try:
            add(WMI_ERROR.get(int(v)))
        except (TypeError, ValueError):
            pass
    for table, v in ((WMI_EXT_STATUS, ext_status), (WMI_PRINTER_STATE, printer_state)):
        try:
            add(table.get(int(v)))
        except (TypeError, ValueError):
            pass
    return out


def combine_status(base: Dict[str, Any], *extra: List[str]) -> Dict[str, Any]:
    """Merge extra reason lists (job bits, WMI, PJL) into a status from status_from_win. A stronger reason replaces its
    warning twin (toner-empty > toner-low, media-empty > media-low); blocking reasons force state "stopped"."""
    reasons = set(base.get("reasons") or [])
    for r in extra:
        reasons.update(r or [])
    if "toner-empty" in reasons:
        reasons.discard("toner-low")
    if "media-empty" in reasons:
        reasons.discard("media-low")
    out = dict(base)
    out["reasons"] = [r for r in _ORDER if r in reasons] + sorted(reasons - set(_ORDER))
    if BLOCKING & reasons:
        out["state"] = "stopped"
    out["accepting"] = "offline" not in reasons and "paused" not in reasons
    return out


def comparable(status: Dict[str, Any]) -> Dict[str, Any]:
    """Status without the timestamp, for change detection."""
    return {k: v for k, v in status.items() if k != "checked_at"}
