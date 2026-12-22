"""Named people + invite links (docs/CONTRACT-v5.md s.1)."""
import secrets
import time
import uuid

from . import auth, db, devicetokens, policy

TOUCH_EVERY = 60.0


def owner_of(pid: str) -> str:
    return f"p:{pid}"


def get(pid: str):
    return db.q1("SELECT * FROM people WHERE id=?", (pid,))


def create(name: str) -> dict:
    pid = uuid.uuid4().hex[:12]
    db.x("INSERT INTO people(id,name,created_at) VALUES(?,?,?)", (pid, name, time.time()))
    return person_dict(get(pid))


def person_dict(r) -> dict:
    return {"id": r["id"], "name": r["name"], "disabled": bool(r["disabled"]),
            "daily_page_limit": r["daily_page_limit"], "last_seen": r["last_seen"]}


def label_for(owner: str) -> str:
    """Job label of an owner at creation time."""
    if owner == auth.ADMIN_OWNER:
        return policy.ADMIN_LABEL
    if owner.startswith("p:"):
        r = get(owner[2:])
        return r["name"] if r else policy.GUEST
    return policy.GUEST


def listing() -> list[dict]:
    now = time.time()
    day, d30 = policy.day_start(now), now - 30 * 86400
    out = []
    for r in db.q("SELECT * FROM people ORDER BY created_at"):
        o = owner_of(r["id"])
        s = db.q1(f"SELECT COALESCE(SUM(CASE WHEN created_at>=? THEN pages_estimate ELSE 0 END),0) AS today, "
                  f"COALESCE(SUM(pages_estimate),0) AS p30, COUNT(*) AS j30 FROM jobs "
                  f"WHERE owner=? AND created_at>=? AND {policy.COUNTED}", (day, o, d30))
        out.append({**person_dict(r), "telegram": db.q1("SELECT 1 FROM telegram_links WHERE person_id=?", (r["id"],)) is not None,
                    "pages_today": int(s["today"]), "pages_30d": int(s["p30"]), "jobs_30d": s["j30"]})
    return out


def revoke_access(pid: str) -> None:
    o = owner_of(pid)
    db.x("DELETE FROM sessions WHERE owner=? OR person_id=?", (o, pid))
    db.x("DELETE FROM device_tokens WHERE owner=?", (o,))
    db.x("DELETE FROM push_subs WHERE owner=?", (o,))
    db.x("DELETE FROM passkeys WHERE identity=?", (o,))
    db.x("DELETE FROM telegram_links WHERE person_id=?", (pid,))


def delete(pid: str) -> bool:
    if not get(pid):
        return False
    revoke_access(pid)
    db.x("UPDATE invites SET revoked=1 WHERE person_id=?", (pid,))
    db.x("DELETE FROM telegram_links WHERE person_id=?", (pid,))
    db.x("DELETE FROM people WHERE id=?", (pid,))  # jobs keep their stored person_name
    return True


def touch(pid: str, last_seen) -> None:
    now = time.time()
    if last_seen is None or now - last_seen > TOUCH_EVERY:
        db.x("UPDATE people SET last_seen=? WHERE id=?", (now, pid))


# ---- invites
def new_token() -> str:
    return "inv_" + secrets.token_urlsafe(24)


def create_invite(name: str, person_id: str | None, max_uses: int, expires_hours: int) -> tuple[dict, str]:
    token, iid, now = new_token(), uuid.uuid4().hex[:12], time.time()
    db.x("INSERT INTO invites(id,token_sha256,person_id,name,max_uses,uses,expires_at,created_at) VALUES(?,?,?,?,?,0,?,?)",
         (iid, db.sha(token), person_id, name, max_uses, now + expires_hours * 3600, now))
    return invite_dict(db.q1("SELECT * FROM invites WHERE id=?", (iid,))), token


def invite_dict(r) -> dict:
    return {"id": r["id"], "person_id": r["person_id"], "name": r["name"], "max_uses": r["max_uses"], "uses": r["uses"],
            "expires_at": r["expires_at"], "created_at": r["created_at"], "revoked": bool(r["revoked"])}


def redeem(token: str) -> str | None:
    """Consume one use; returns the person id, or None when the invite is invalid/exhausted/expired/revoked."""
    if not token or len(token) > 100 or not token.startswith("inv_"):
        return None
    with db._lock:
        n = db.x("UPDATE invites SET uses=uses+1 WHERE token_sha256=? AND revoked=0 AND uses<max_uses "
                 "AND (expires_at IS NULL OR expires_at>?)", (db.sha(token), time.time()))
        if not n:
            return None
        inv = db.q1("SELECT * FROM invites WHERE token_sha256=?", (db.sha(token),))
        pid = inv["person_id"]
        person = get(pid) if pid else None
        if pid and (not person or person["disabled"]):
            db.x("UPDATE invites SET uses=uses-1 WHERE id=?", (inv["id"],))
            return None
        if not pid:
            pid = create(inv["name"])["id"]
            db.x("UPDATE invites SET person_id=? WHERE id=?", (pid, inv["id"]))  # later uses of this link = same person
        return pid


def peek(token: str) -> dict | None:
    """Validate WITHOUT consuming (safe for link-preview bots). {"name", "person_id"} or None."""
    if not token or len(token) > 100 or not token.startswith("inv_"):
        return None
    inv = db.q1("SELECT * FROM invites WHERE token_sha256=? AND revoked=0 AND uses<max_uses "
                "AND (expires_at IS NULL OR expires_at>?)", (db.sha(token), time.time()))
    if not inv:
        return None
    pid = inv["person_id"]
    if pid:
        person = get(pid)
        if not person or person["disabled"]:
            return None
        return {"name": person["name"], "person_id": pid}
    return {"name": inv["name"], "person_id": None}
