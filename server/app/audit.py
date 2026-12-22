"""Admin audit log (docs/CONTRACT-v6.md s.B). Never stores secrets; never raises into callers."""
import logging
import re
import time

from . import db

_log = logging.getLogger("pfh.audit")
RETENTION = 180 * 86400.0
MAX_ROWS = 50000
_SECRET = re.compile(r"(inv_[A-Za-z0-9_-]{6,}|pfh_[A-Za-z0-9_-]{10,}|[0-9]{3,20}:[A-Za-z0-9_-]{20,}|/i/[A-Za-z0-9_-]{10,}|/s/[A-Za-z0-9_-]{10,})")


def _clean(v, n: int) -> str:
    return _SECRET.sub("***", str(v or ""))[:n]


def log(actor: str, action: str, target: str = "", detail: str = "") -> None:
    try:
        db.x("INSERT INTO audit(ts,actor,action,target,detail) VALUES(?,?,?,?,?)",
             (time.time(), _clean(actor, 80), _clean(action, 60), _clean(target, 120), _clean(detail, 300)))
    except Exception as e:
        _log.warning("audit write failed: %s", type(e).__name__)


def actor_of(p: dict | None) -> str:
    """'admin', 'p:<id>' for named people, 'guest' otherwise."""
    if not p:
        return ""
    if p.get("role") == "admin":
        return "admin"
    o = p.get("owner", "")
    return o if o.startswith("p:") else "guest"


def listing(limit: int = 50, before: int | None = None, action: str | None = None) -> list[dict]:
    where, args = [], []
    if before is not None:
        where.append("id<?")
        args.append(before)
    if action:
        where.append("action=?")
        args.append(action)
    rows = db.q(f"SELECT * FROM audit {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY id DESC LIMIT ?",
                (*args, max(1, min(limit, 500))))
    return [dict(r) for r in rows]


def purge() -> None:
    db.x("DELETE FROM audit WHERE ts<?", (time.time() - RETENTION,))
    db.x("DELETE FROM audit WHERE id <= (SELECT MAX(id) FROM audit) - ?", (MAX_ROWS,))  # keep the newest MAX_ROWS
