"""Printer supply/state reports from agents (docs/CONTRACT-v7.md "Printer status").

Agents are semi-trusted: everything is clamped/whitelisted in clean(). Latest status per (agent, printer) is kept
in agents.printer_status_json and mirrored in memory; transitions into a problem notify via notify.emit (deduped)."""
import json
import logging
import math
import re
import threading
import time

from . import db, notify

log = logging.getLogger("pfh.printerstatus")

STATES = ("idle", "printing", "stopped", "unknown")
REASONS = ("media-empty", "media-jam", "media-low", "toner-low", "toner-empty", "marker-supply-low",
           "marker-supply-empty", "door-open", "cover-open", "offline", "paused", "error", "output-full", "attention", "warning")
KINDS = ("toner", "drum", "ink", "other")
MAX_MARKERS, MAX_REASONS, STALE_AFTER = 16, 20, 15 * 60.0
COLOR_RE = re.compile(r"^(#[0-9a-fA-F]{3,8}|[A-Za-z]{3,20})$")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]+")

# user-facing text, most severe first: (reason, Vietnamese warning, blocks printing)
WARNINGS = (("offline", "Máy in ngoại tuyến", True), ("media-jam", "Kẹt giấy", True), ("media-empty", "Hết giấy", True),
            ("door-open", "Nắp đang mở", True), ("cover-open", "Nắp đang mở", True),
            ("attention", "Máy in cần được kiểm tra", False), ("output-full", "Khay ra giấy đã đầy", False),   # non-blocking, like the agent: neither sets state "stopped"
            ("toner-empty", "Hết mực", False), ("marker-supply-empty", "Hết mực", False),
            ("toner-low", "Sắp hết mực", False), ("marker-supply-low", "Sắp hết mực", False),
            ("media-low", "Sắp hết giấy", False),
            ("warning", "Máy in có cảnh báo", False))
# transitions that notify: reason -> (notification subject shared with monitor.py where it overlaps, text)
NOTIFY = {"media-empty": ("hết giấy", "Hết giấy"), "media-jam": ("kẹt giấy", "Kẹt giấy"),
          "door-open": ("đang mở nắp", "Nắp đang mở"), "cover-open": ("đang mở nắp", "Nắp đang mở"),
          "offline": ("ngoại tuyến", "Máy in ngoại tuyến"), "toner-low": ("sắp hết mực", "Sắp hết mực"),
          "toner-empty": ("hết mực", "Hết mực"), "output-full": ("đầy khay ra", "Khay ra giấy đã đầy"),
          "attention": ("cần kiểm tra", "Máy in cần được kiểm tra")}

LONG_DEDUPE = {"toner-low", "media-low", "warning"}   # may flap around a threshold: alert at most every 12 h

_lock = threading.Lock()   # serialises read-modify-write of one agent's status map
_last_status: dict[tuple[str, str], float] = {}
MIN_INTERVAL = 5.0  # seconds between accepted statuses per printer (agents send every 60 s or on change)


def _text(v, n: int) -> str:
    return " ".join(_CTRL.sub(" ", str(v)).split())[:n]


def clean(s) -> dict | None:
    """Validate an agent-supplied status. None if it is not an object with a known state."""
    if not isinstance(s, dict) or s.get("state") not in STATES:
        return None
    reasons = []
    if isinstance(s.get("reasons"), list):
        for r in s["reasons"][:MAX_REASONS]:
            if r in REASONS and r not in reasons:
                reasons.append(r)
    markers = []
    if isinstance(s.get("markers"), list):
        for m in s["markers"][:MAX_MARKERS]:
            if not isinstance(m, dict):
                continue
            lv = m.get("level")
            level = None
            if isinstance(lv, (int, float)) and not isinstance(lv, bool) and math.isfinite(lv) and 0 <= lv <= 100:
                level = int(round(lv))
            color = m.get("color")
            markers.append({"name": _text(m.get("name", ""), 60), "level": level,
                            "kind": m.get("kind") if m.get("kind") in KINDS else "other",
                            "color": color if isinstance(color, str) and COLOR_RE.match(color) else ""})
    return {"state": s["state"], "reasons": reasons, "markers": markers,
            "accepting": s.get("accepting") if isinstance(s.get("accepting"), bool) else True}


def summary(st: dict) -> tuple[str, bool]:
    """(human Vietnamese warning, blocks printing) for the most severe problem; ("", False) when fine."""
    reasons = set(st.get("reasons") or [])
    for code, text, blocks in WARNINGS:
        if code in reasons:
            return text, blocks
    if not st.get("accepting", True):
        return "Máy in không nhận lệnh in", True
    if st.get("state") == "stopped":
        return "Máy in đã dừng", True
    return "", False


def problem(st: dict) -> str:
    """Reason code of the most severe warning ("" when none): lets the print page word the message per cause."""
    reasons = set(st.get("reasons") or [])
    return next((code for code, _t, _b in WARNINGS if code in reasons), "")


def _load(row) -> dict:
    """Latest statuses {printer id: status} from an agents row (SQLite is in-process, so this is the cache)."""
    try:
        v = json.loads(row["printer_status_json"]) if row else {}
    except (ValueError, KeyError, TypeError):
        v = {}
    return v if isinstance(v, dict) else {}


def on_status(aid: str, agent_name: str, msg: dict, now: float | None = None) -> bool:
    """Handle a `printer_status` message. Returns True when stored."""
    pid = msg.get("printer")
    st = clean(msg.get("status"))
    if not isinstance(pid, str) or not pid or len(pid) > 200 or st is None:
        return False
    row = db.agent_by_id(aid)
    try:
        known = {str(p.get("id", "")): p for p in json.loads(row["printers_json"])} if row else {}
    except (ValueError, TypeError, AttributeError):
        known = {}
    if pid not in known:
        return False   # only printers the agent has announced; keeps the table bounded
    st["checked_at"] = now or time.time()
    with _lock:
        stamp = now or time.time()
        key = (aid, pid)
        if stamp - _last_status.get(key, 0) < MIN_INTERVAL:
            return False
        _last_status[key] = stamp
        cur = _load(db.agent_by_id(aid))
        prev = cur.get(pid)
        cur = {k: v for k, v in cur.items() if k in known}   # drop printers that vanished
        cur[pid] = st
        db.x("UPDATE agents SET printer_status_json=? WHERE id=?",
             (json.dumps(cur, ensure_ascii=False), aid))
    before = set(prev["reasons"]) if prev else set()
    name = _text(known[pid].get("name") or pid, 60)
    sent = set()
    for code in st["reasons"]:
        if code in before or code not in NOTIFY:
            continue
        subject, text = NOTIFY[code]
        if text in sent:
            continue
        sent.add(text)
        notify.emit("printer", f"{aid}:{pid}:{subject}", f"Print Far Home: máy in {name} ({_text(agent_name, 60)}): {text}.",
                    dedupe=notify.LONG_DEDUPE if code in LONG_DEDUPE else notify.DEDUPE)
    return True


def view(row, pid: str, role: str, online: bool, now: float | None = None) -> dict | None:
    """Status for the printer list. Users get only state + warning; admins get supply details too (no uri etc.)."""
    if not online:
        return None
    st = _load(row).get(pid)
    if not st:
        return None
    now = now or time.time()
    if now - st.get("checked_at", 0) > STALE_AFTER:
        return None
    warning, blocking = summary(st)
    out = {"state": st["state"], "warning": warning, "blocking": blocking, "problem": problem(st),
           "checked_at": st["checked_at"]}
    if role == "admin":
        out.update(reasons=st["reasons"], markers=st["markers"], accepting=st["accepting"])
    return out
