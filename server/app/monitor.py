"""Printer/agent health: dashboard alerts and notification hooks (docs/CONTRACT-v5.md s.3-4)."""
import json
import time

from . import db, hub, jobqueue, notify, pairing, policy

OFFLINE_AFTER = 5 * 60.0
_since: dict[tuple[str, str], tuple[str, float]] = {}   # (agent, printer) -> (issue text, first seen)
_agent_notified: set[str] = set()


def printer_issue(p: dict) -> tuple[str, str] | None:
    """(level, short Vietnamese text) when the printer needs attention."""
    msg = str(p.get("message", "")).lower()
    state = p.get("state", "unknown")
    if "media-empty" in msg or "media-needed" in msg:
        return "error", "hết giấy"
    if "jam" in msg:
        return "error", "kẹt giấy"
    if "door-open" in msg or "cover-open" in msg:
        return "error", "đang mở nắp"
    if state == "offline":
        return "warn", "ngoại tuyến"
    if state == "no_driver":
        return "error", "thiếu driver"
    if state == "stopped":
        return "error", "đã dừng/lỗi"
    return None


def _plist(raw) -> list[dict]:
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return [p for p in v if isinstance(p, dict)] if isinstance(v, list) else []


def on_printers(agent_id: str, agent_name: str, old_json: str, new: list[dict]) -> None:
    """Called when an agent reports printers: track issue start times and notify on state changes."""
    old = {str(p.get("id", "")): p for p in _plist(old_json)}
    now = time.time()
    for p in new:
        pid = str(p.get("id", ""))
        cur = printer_issue(p)
        prev = printer_issue(old[pid]) if pid in old else None
        key = (agent_id, pid)
        if cur is None:
            _since.pop(key, None)
        elif key not in _since or _since[key][0] != cur[1]:
            _since[key] = (cur[1], now)
        name = p.get("name") or pid
        if cur and (prev is None or prev[1] != cur[1]) and pid in old:
            notify.emit("printer", f"{agent_id}:{pid}:{cur[1]}", f"Print Far Home: máy in {name} ({agent_name}) {cur[1]}.")
        elif cur is None and prev is not None:
            notify.emit("printer_ok", f"{agent_id}:{pid}:{prev[1]}", f"Print Far Home: máy in {name} ({agent_name}) đã hoạt động lại.")


def tick(now: float | None = None) -> None:
    """Periodic: notify once per outage when an agent has been offline for more than 5 minutes."""
    now = now or time.time()
    for a in db.q("SELECT id, name, last_seen FROM agents"):
        if hub.is_online(a["id"]):
            _agent_notified.discard(a["id"])
        elif a["last_seen"] and now - a["last_seen"] > OFFLINE_AFTER and a["id"] not in _agent_notified:
            _agent_notified.add(a["id"])
            notify.emit("agent_offline", a["id"], f"Print Far Home: máy tính {a['name']} đã ngoại tuyến hơn 5 phút.")


def alerts(now: float | None = None) -> list[dict]:
    now = now or time.time()
    out = []
    for a in db.q("SELECT * FROM agents ORDER BY created_at"):
        if not hub.is_online(a["id"]):
            if a["last_seen"] and now - a["last_seen"] > OFFLINE_AFTER:
                out.append({"level": "error", "text": f"Máy tính {a['name']} đang ngoại tuyến", "since": a["last_seen"]})
            continue
        for p in _plist(a["printers_json"]):
            iss = printer_issue(p)
            if not iss:
                continue
            key = (a["id"], str(p.get("id", "")))
            if key not in _since or _since[key][0] != iss[1]:
                _since[key] = (iss[1], now)
            since = _since[key][1]
            if iss[1] == "ngoại tuyến" and now - since <= OFFLINE_AFTER:
                continue
            out.append({"level": iss[0], "text": f"Máy in {p.get('name') or p.get('id')} ({a['name']}) {iss[1]}", "since": since})
    return out


def dashboard(now: float | None = None, month: str | None = None) -> dict:
    now = now or time.time()
    printers = []
    for a in db.q("SELECT * FROM agents ORDER BY created_at"):
        online = hub.is_online(a["id"])
        for p in _plist(a["printers_json"]):
            drv = ({"driver_generic": True, "driver_hint": str(p.get("driver_hint", ""))[:300]}
                   if p.get("driver_generic") is True else {})  # dashboard is admin-only
            printers.append({"agent_id": a["id"], "agent_name": a["name"], "printer_id": str(p.get("id", "")),
                             "name": p.get("name", ""), "state": p.get("state", "unknown"),
                             "message": p.get("message", ""), "online": online, **drv})
    day, d30 = policy.day_start(now), now - 30 * 86400
    t = db.q1("SELECT COUNT(*) AS jobs, COALESCE(SUM(CASE WHEN status!='canceled' THEN pages_estimate ELSE 0 END),0) AS pages, "
              "COALESCE(SUM(status='failed'),0) AS failed FROM jobs WHERE created_at>=? AND kind='file'", (day,))
    top = db.q("SELECT person_name AS name, SUM(pages_estimate) AS pages FROM jobs WHERE created_at>=? AND kind='file' "
               f"AND owner!='admin' AND {policy.COUNTED} GROUP BY person_name ORDER BY pages DESC LIMIT 5", (d30,))
    return {"printers": printers,
            "today": {"jobs": t["jobs"], "pages": int(t["pages"]), "failed": int(t["failed"])},
            "pending_approval": db.q1("SELECT COUNT(*) AS n FROM jobs WHERE status=?", (db.PENDING,))["n"],
            "pending_pairing": len(pairing.list_pending()),
            "alerts": alerts(now),
            "monthly": jobqueue.monthly_people(month, now),
            "top_people_30d": [{"name": r["name"], "pages": int(r["pages"])} for r in top]}
