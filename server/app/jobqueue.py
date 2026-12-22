"""Hub-side print queue control and job history (docs/CONTRACT-v8.md "Queue management").

No imports of hub/routes here: hub.py depends on this module (pause check, ordering).
"""
import csv
import io
import json
import threading
import time
from datetime import datetime, timedelta

from . import db, policy

# Queue order of jobs: explicit admin position (queue_pos > 0, 1..n) first, everything else by creation time.
ORDER = "CASE WHEN queue_pos>0 THEN queue_pos ELSE created_at END, created_at, id"
ACTIVE = ("sent", "downloading", "printing", "canceling")
STATUSES = ("pending_approval", "queued", "sent", "downloading", "printing", "canceling", "completed", "failed", "canceled")
_lock = threading.RLock()


class QueueError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


# ---------------------------------------------------------------- pause
def is_paused(agent_id: str, printer_id: str) -> bool:
    return db.q1("SELECT 1 FROM printer_pause WHERE agent_id=? AND printer_id=?", (agent_id, printer_id)) is not None


def paused_set() -> set[tuple[str, str]]:
    return {(r["agent_id"], r["printer_id"]) for r in db.q("SELECT agent_id, printer_id FROM printer_pause")}


def set_paused(agent_id: str, printer_id: str, paused: bool) -> bool:
    """True when the state changed."""
    if paused:
        return db.x("INSERT OR IGNORE INTO printer_pause(agent_id,printer_id,paused_at) VALUES(?,?,?)",
                    (agent_id, printer_id, time.time())) > 0
    return db.x("DELETE FROM printer_pause WHERE agent_id=? AND printer_id=?", (agent_id, printer_id)) > 0


def forget_agent(agent_id: str) -> None:
    db.x("DELETE FROM printer_pause WHERE agent_id=?", (agent_id,))


# ---------------------------------------------------------------- order
def queued_ids(agent_id: str, printer_id: str) -> list[str]:
    return [r["id"] for r in db.q(f"SELECT id FROM jobs WHERE agent_id=? AND printer_id=? AND status='queued' ORDER BY {ORDER}",
                                  (agent_id, printer_id))]


def reorder(job_id: str, to: int | None = None, direction: str | None = None) -> list[str]:
    """Move a queued job inside its printer's queue. `to` is a 1-based position (clamped); direction up|down|top|bottom."""
    with _lock:
        r = db.q1("SELECT agent_id, printer_id, status FROM jobs WHERE id=?", (job_id,))
        if not r:
            raise QueueError(404, "Không tìm thấy tác vụ")
        ids = queued_ids(r["agent_id"], r["printer_id"])
        if r["status"] != "queued" or job_id not in ids:
            raise QueueError(409, "Chỉ sắp xếp được tác vụ đang chờ (chưa gửi tới máy in)")
        i = ids.index(job_id)
        if direction is not None:
            j = {"up": i - 1, "down": i + 1, "top": 0, "bottom": len(ids) - 1}.get(direction)
            if j is None:
                raise QueueError(400, "Hướng di chuyển không hợp lệ")
        elif to is not None:
            j = to - 1
        else:
            raise QueueError(400, "Thiếu vị trí mới")
        j = max(0, min(j, len(ids) - 1))
        ids.insert(j, ids.pop(i))
        for k, jid in enumerate(ids, 1):
            db.x("UPDATE jobs SET queue_pos=? WHERE id=? AND status='queued'", (float(k), jid))
        return ids


def position(r) -> int | None:
    """1-based place of a queued job on its printer: jobs already at the agent come first, then the queue order."""
    if r["status"] != "queued":
        return None
    active = db.q1("SELECT COUNT(*) AS n FROM jobs WHERE agent_id=? AND printer_id=? AND status IN ('sent','downloading','printing')",
                   (r["agent_id"], r["printer_id"]))["n"]
    ids = queued_ids(r["agent_id"], r["printer_id"])
    return active + ids.index(r["id"]) + 1 if r["id"] in ids else None


def annotate(r, p: dict) -> dict:
    """Extra fields for a job the principal may see: position only on the principal's own jobs (admin: all)."""
    if r["status"] != "queued" or (p.get("role") != "admin" and r["owner"] != p.get("owner")):
        return {}
    return {"queue_position": position(r), "printer_paused": is_paused(r["agent_id"], r["printer_id"])}


# ---------------------------------------------------------------- history
def _day(v: str, end: bool = False) -> float:
    try:
        d = datetime.strptime(v, "%Y-%m-%d")
    except (ValueError, TypeError):
        raise QueueError(400, "Ngày không hợp lệ (dạng YYYY-MM-DD)")
    tz = policy.tzinfo(policy.DEFAULT_TZ) or policy._VN
    return (d + timedelta(days=1 if end else 0)).replace(tzinfo=tz).timestamp()


def _like(s: str) -> str:
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def history_where(person: str = "", printer: str = "", agent_id: str = "", status: str = "", date_from: str = "",
                  date_to: str = "", q: str = "") -> tuple[str, list]:
    where, args = [], []
    if person:
        where.append("person_name=?")
        args.append(person)
    if printer:
        where.append("printer_id=?")
        args.append(printer)
    if agent_id:
        where.append("agent_id=?")
        args.append(agent_id)
    if status:
        sts = [s for s in status.split(",") if s]
        if any(s not in STATUSES for s in sts):
            raise QueueError(400, "Trạng thái không hợp lệ")
        where.append(f"status IN ({','.join('?' * len(sts))})")
        args += sts
    if date_from:
        where.append("created_at>=?")
        args.append(_day(date_from))
    if date_to:
        where.append("created_at<?")
        args.append(_day(date_to, end=True))
    if q.strip():
        where.append("filename LIKE ? ESCAPE '\\'")
        args.append(_like(q.strip()[:100]))
    return ("WHERE " + " AND ".join(where)) if where else "", args


def history(page: int = 1, page_size: int = 50, **flt) -> dict:
    page, page_size = max(1, page), max(1, min(page_size, 200))
    w, args = history_where(**flt)
    total = db.q1(f"SELECT COUNT(*) AS n FROM jobs {w}", tuple(args))["n"]
    rows = db.q(f"SELECT * FROM jobs {w} ORDER BY created_at DESC, id LIMIT ? OFFSET ?", (*args, page_size, (page - 1) * page_size))
    return {"items": [db.job_dict(r) for r in rows], "total": total, "page": page, "page_size": page_size,
            "pages": max(1, -(-total // page_size))}


CSV_MAX_ROWS = 50000
CSV_HEAD = ["Thời gian", "Người in", "Tên file", "Máy tính", "Máy in", "Trạng thái", "Số trang", "Bản sao", "Màu", "Hai mặt",
            "Khổ giấy", "Ghi chú"]
STATUS_VI = {"pending_approval": "Chờ duyệt", "queued": "Đang chờ", "sent": "Đã gửi", "downloading": "Đang tải",
             "printing": "Đang in", "canceling": "Đang hủy", "completed": "Xong", "failed": "Lỗi", "canceled": "Đã hủy"}
COLOR_VI = {"color": "Màu", "monochrome": "Đen trắng", "auto": "Tự động"}


def cell(v):
    """Formula-injection safe cell: text beginning with = + - @ (or tab/CR) gets a leading apostrophe."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def history_csv(**flt) -> bytes:
    w, args = history_where(**flt)
    names = {}
    for a in db.q("SELECT id, printers_json FROM agents"):
        try:
            for p in json.loads(a["printers_json"]):
                names[(a["id"], str(p.get("id", "")))] = p.get("name") or ""
        except (ValueError, TypeError, AttributeError):
            pass
    out = io.StringIO()
    out.write("\ufeff")  # BOM: Excel reads UTF-8 (Vietnamese diacritics)
    wr = csv.writer(out, lineterminator="\r\n")
    wr.writerow(CSV_HEAD)
    tz = policy.tzinfo(policy.DEFAULT_TZ) or policy._VN
    for r in db.q(f"SELECT * FROM jobs {w} ORDER BY created_at DESC, id LIMIT {CSV_MAX_ROWS}", tuple(args)):
        try:
            o = json.loads(r["options_json"])
        except ValueError:
            o = {}
        wr.writerow([cell(x) for x in (
            datetime.fromtimestamp(r["created_at"], tz).strftime("%Y-%m-%d %H:%M:%S"), r["person_name"], r["filename"],
            r["agent_name"], names.get((r["agent_id"], r["printer_id"])) or r["printer_id"],
            STATUS_VI.get(r["status"], r["status"]), r["pages_estimate"], o.get("copies", 1),
            COLOR_VI.get(o.get("color"), ""), "Có" if o.get("duplex", "one-sided") != "one-sided" else "Không",
            o.get("media", ""), r["message"])])
    return out.getvalue().encode("utf-8")


def month_range(month: str | None, now: float | None = None) -> tuple[str, float, float]:
    tz = policy.tzinfo(policy.DEFAULT_TZ) or policy._VN
    if month:
        try:
            d = datetime.strptime(month, "%Y-%m")
        except ValueError:
            raise QueueError(400, "Tháng không hợp lệ (dạng YYYY-MM)")
    else:
        d = datetime.fromtimestamp(now or time.time(), tz)
    a = datetime(d.year, d.month, 1, tzinfo=tz)
    b = datetime(d.year + (d.month == 12), d.month % 12 + 1, 1, tzinfo=tz)
    return f"{a.year:04d}-{a.month:02d}", a.timestamp(), b.timestamp()


def monthly_people(month: str | None = None, now: float | None = None) -> dict:
    """Per-person stats for a calendar month (VN time): jobs, pages, colour vs mono pages (cancelled/failed/pending excluded)."""
    label, a, b = month_range(month, now)
    agg: dict[str, dict] = {}
    for r in db.q("SELECT person_name, pages_estimate, options_json FROM jobs WHERE kind='file' AND created_at>=? AND created_at<? "
                  "AND status NOT IN ('canceled','failed','pending_approval')", (a, b)):
        try:
            color = json.loads(r["options_json"]).get("color") == "color"
        except ValueError:
            color = False
        s = agg.setdefault(r["person_name"], {"name": r["person_name"], "jobs": 0, "pages": 0, "color_pages": 0, "mono_pages": 0})
        s["jobs"] += 1
        s["pages"] += r["pages_estimate"]
        s["color_pages" if color else "mono_pages"] += r["pages_estimate"]
    return {"month": label, "people": sorted(agg.values(), key=lambda s: (-s["pages"], s["name"]))}
