"""Personal device tokens (iOS Shortcut), single-use share handoffs, and the shared import/share rate limit.
See docs/CONTRACT-v4.md s.2."""
import secrets
import threading
import time
import uuid
from collections import deque

from . import db

PREFIX = "pfh_"
MAX_PER_GROUP = 10
HANDOFF_TTL = 300.0
MAX_HANDOFFS = 2000
RATE_MAX = 10
RATE_WINDOW = 60.0


def create(role: str, created_by: str, label: str) -> tuple[str, str]:
    """(id, plaintext token). Owner is fixed: p:<id> for a named person's tokens, tok:<id> for guests, 'admin' for admins."""
    tid = uuid.uuid4().hex[:12]
    token = PREFIX + secrets.token_urlsafe(32)
    owner = "admin" if role == "admin" else (created_by if created_by.startswith("p:") else f"tok:{tid}")
    fp = None
    if role == "admin":  # bound to the current admin password, like admin sessions
        from . import auth
        fp = auth._pw_fp()
    db.x("INSERT INTO device_tokens(id,token_sha256,owner,role,label,created_at,created_by_owner,pw_fp) VALUES(?,?,?,?,?,?,?,?)",
         (tid, db.sha(token), owner, role, label, time.time(), created_by, fp))
    return tid, token


def count_group(role: str, created_by: str) -> int:
    return db.q1("SELECT COUNT(*) AS n FROM device_tokens WHERE role=? AND created_by_owner=?", (role, created_by))["n"]


def lookup(token: str | None, role: str, touch: bool = False) -> dict | None:
    """{"id","owner","role"} if token is a live token of `role`."""
    if not token or len(token) > 100 or not token.startswith(PREFIX):
        return None
    r = db.q1("SELECT id, owner, role, pw_fp, created_by_owner FROM device_tokens WHERE token_sha256=?", (db.sha(token),))
    if not r or r["role"] != role:
        return None
    if role == "admin":
        import hmac
        from . import auth
        if not r["pw_fp"] or not hmac.compare_digest(r["pw_fp"], auth._pw_fp()):
            return None  # created before a password change (or before the fingerprint existed)
    if touch:
        db.x("UPDATE device_tokens SET last_used_at=? WHERE id=?", (time.time(), r["id"]))
    if r["owner"].startswith("p:"):
        who = db.q1("SELECT disabled FROM people WHERE id=?", (r["owner"][2:],))
        if not who or who["disabled"]:
            return None
    return {"id": r["id"], "owner": r["owner"], "role": r["role"], "created_by": r["created_by_owner"] or ""}


def list_group(role: str, created_by: str) -> list[dict]:
    rows = db.q("SELECT id,label,created_at,last_used_at FROM device_tokens WHERE role=? AND created_by_owner=? "
                "ORDER BY created_at", (role, created_by))
    return [dict(r) for r in rows]


def list_all() -> list[dict]:
    return [dict(r) for r in db.q("SELECT id,label,role,created_at,last_used_at FROM device_tokens ORDER BY created_at")]


def delete(tid: str, role: str | None = None, created_by: str | None = None) -> bool:
    sql, args = "SELECT owner FROM device_tokens WHERE id=?", [tid]
    if role is not None:
        sql += " AND role=? AND created_by_owner=?"
        args += [role, created_by]
    r = db.q1(sql, tuple(args))
    if not r:
        return False
    db.x("DELETE FROM device_tokens WHERE id=?", (tid,))
    if r["owner"].startswith("tok:"):
        db.x("DELETE FROM sessions WHERE owner=?", (r["owner"],))  # sessions opened through this token's handoffs
    return True


def revoke_users(include_people: bool = False) -> int:
    if include_people:
        return db.x("DELETE FROM device_tokens WHERE role='user'")
    return db.x("DELETE FROM device_tokens WHERE role='user' AND owner NOT LIKE 'p:%'")


# ---- handoffs (in memory, single use)
_handoffs: dict[str, dict] = {}
_hlock = threading.Lock()


def new_handoff(owner: str, role: str, upload_id: str, creator: str = "") -> str:
    now = time.time()
    h = secrets.token_urlsafe(24)
    with _hlock:
        for k in [k for k, v in _handoffs.items() if v["exp"] <= now]:
            del _handoffs[k]
        if len(_handoffs) >= MAX_HANDOFFS:
            for k in sorted(_handoffs, key=lambda k: _handoffs[k]["exp"])[:MAX_HANDOFFS // 10]:
                del _handoffs[k]
        _handoffs[h] = {"owner": owner, "role": role, "upload_id": upload_id, "exp": now + HANDOFF_TTL, "creator": creator,
                        "pw_fp": _admin_fp() if role == "admin" else None}
    return h


def take_handoff(h: str, role: str) -> dict | None:
    """Single use; a handoff for the other role is consumed too (treated as expired)."""
    with _hlock:
        v = _handoffs.pop(h, None)
    if not v or v["exp"] <= time.time() or v["role"] != role:
        return None
    if role == "admin" and v.get("pw_fp") != _admin_fp():  # admin password changed since the handoff was minted
        return None
    return v


def put_back(h: str, v: dict) -> None:
    """Re-arm a handoff that was taken but not used (switch blocked), so it can be opened after signing out."""
    with _hlock:
        _handoffs[h] = v


def _admin_fp():
    from . import auth
    return auth._pw_fp()


# ---- rate limit: RATE_MAX link imports / shares per minute per owner
_hits: dict[str, deque] = {}


def rate_ok(owner: str, maximum: int | None = None) -> bool:
    now = time.monotonic()
    with _hlock:
        if len(_hits) > 5000:
            for k in [k for k, d in _hits.items() if not d or now - d[-1] > RATE_WINDOW]:
                del _hits[k]
        d = _hits.setdefault(owner, deque())
        while d and now - d[0] > RATE_WINDOW:
            d.popleft()
        if len(d) >= (maximum or RATE_MAX):
            return False
        d.append(now)
        return True


def reset_rate() -> None:
    with _hlock:
        _hits.clear()
