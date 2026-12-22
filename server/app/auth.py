import asyncio
import hashlib
import hmac
import ipaddress
import math
import re
import secrets
import time
from collections import deque

from fastapi import HTTPException, Request

from . import channel, config, db, devicetokens

ADMIN_COOKIE = "pfh_admin"    # admin channel
USER_COOKIE = "pfh_session"   # print channel
CLIENT_COOKIE = "pfh_client"  # long-lived per-browser owner id (print channel)
SHARE_KEY = "share_password"
ADMIN_OWNER = "admin"
NOT_FOUND = "Không tìm thấy"
# Endpoints only an admin may use; on the print channel they do not exist (404).
ADMIN_ONLY = re.compile(r"^/api/(agents(/|$)|printers/test$|setup(/|$)|settings(/|$)|people(/|$)|invites(/(?!(redeem|peek)$)|$)|dashboard$|audit$|backup(/|$)"
                        r"|jobs/[^/]+/(approve|reject)$|jobs/history(\.csv)?$|queue(/|$))")


def cookie_name(channel: str) -> str:
    return ADMIN_COOKIE if channel == "admin" else USER_COOKIE


def role_for(channel: str) -> str:
    return "admin" if channel == "admin" else "user"


def is_admin_path(path: str) -> bool:
    return bool(ADMIN_ONLY.match(path))


def _pw_fp() -> str:
    """Fingerprint of the current password: changing APP_PASSWORD invalidates every admin session."""
    return hmac.new(config.SECRET_KEY.encode(), b"pw:" + config.APP_PASSWORD.encode(), hashlib.sha256).hexdigest()


def _share_fp() -> str | None:
    """Bound to the stored share-password hash; None while sharing is disabled."""
    stored = db.get_setting(SHARE_KEY)
    return hmac.new(config.SECRET_KEY.encode(), b"share:" + stored.encode(), hashlib.sha256).hexdigest() if stored else None


def _fp(role: str) -> str | None:
    return _pw_fp() if role == "admin" else _share_fp()


def make_token(role: str = "admin", owner: str = ADMIN_OWNER) -> str:
    """Opaque random session id; only its sha256 is stored server-side (revocable on logout).
    Owners of the form p:<id> are named people: their sessions do not depend on the share password."""
    token = secrets.token_urlsafe(32)
    pid = owner[2:] if role == "user" and owner.startswith("p:") else None
    db.x("INSERT INTO sessions(token_sha256, pw_fp, expires, role, owner, person_id) VALUES(?,?,?,?,?,?)",
         (db.sha(token), "person" if pid else (_fp(role) or ""), time.time() + config.SESSION_HOURS * 3600, role, owner, pid))
    return token


def principal(token: str | None, channel: str) -> dict | None:
    """{"role", "owner", "person"} if the token is a live session of the role this channel accepts."""
    if not token or len(token) > 200:
        return None
    row = db.q1("SELECT pw_fp, expires, role, owner, person_id FROM sessions WHERE token_sha256=?", (db.sha(token),))
    if not row or row["role"] != role_for(channel) or row["expires"] <= time.time():
        return None
    if row["person_id"]:
        who = db.q1("SELECT id, name, disabled, last_seen FROM people WHERE id=?", (row["person_id"],))
        if not who or who["disabled"] or row["owner"] != f"p:{who['id']}":
            return None
        if who["last_seen"] is None or time.time() - who["last_seen"] > 60:
            db.x("UPDATE people SET last_seen=? WHERE id=?", (time.time(), who["id"]))
        return {"role": "user", "owner": row["owner"], "person": {"id": who["id"], "name": who["name"]}}
    fp = _fp(row["role"])
    if fp is None or not hmac.compare_digest(row["pw_fp"], fp):
        return None
    return {"role": row["role"], "owner": row["owner"], "person": None}


def token_valid(token: str | None, channel: str = "admin") -> bool:
    return principal(token, channel) is not None


def revoke(token: str | None) -> None:
    if token:
        db.x("DELETE FROM sessions WHERE token_sha256=?", (db.sha(token),))


def revoke_users(include_people: bool = False) -> int:
    """Delete guest (share-password) user sessions and personal tokens; named people only when include_people."""
    devicetokens.revoke_users(include_people)
    # a passkey would sign the revoked person straight back in
    db.x("DELETE FROM passkeys WHERE identity='share'" + (" OR identity LIKE 'p:%'" if include_people else ""))
    db.x("DELETE FROM push_subs WHERE role='user'" + ("" if include_people else " AND owner NOT LIKE 'p:%'"))
    if include_people:
        return db.x("DELETE FROM sessions WHERE role='user'")
    return db.x("DELETE FROM sessions WHERE role='user' AND person_id IS NULL")


def user_session_count() -> int:
    return db.q1("SELECT COUNT(*) AS n FROM sessions WHERE role='user' AND expires>?", (time.time(),))["n"]


def purge_sessions() -> None:
    now = time.time()
    db.x("DELETE FROM sessions WHERE expires < ?", (now,))
    db.x("DELETE FROM sessions WHERE role='admin' AND pw_fp != ?", (_pw_fp(),))
    db.x("DELETE FROM push_subs WHERE role='admin' AND pw_fp != ?", (_pw_fp(),))
    db.x("DELETE FROM push_subs WHERE owner LIKE 'p:%' AND substr(owner,3) NOT IN (SELECT id FROM people WHERE disabled=0)")
    sfp = _share_fp()
    if sfp is None:
        revoke_users()
    else:
        db.x("DELETE FROM sessions WHERE role='user' AND person_id IS NULL AND pw_fp != ?", (sfp,))
    db.x("DELETE FROM sessions WHERE person_id IS NOT NULL AND person_id NOT IN (SELECT id FROM people WHERE disabled=0)")
    db.x("DELETE FROM passkeys WHERE identity LIKE 'p:%' AND substr(identity,3) NOT IN (SELECT id FROM people WHERE disabled=0)")
    db.x("DELETE FROM passkeys WHERE identity='share' AND share_epoch != ?", (share_epoch(),))
    db.x("DELETE FROM passkey_challenges WHERE expires < ?", (now,))
    db.x("DELETE FROM push_subs WHERE owner NOT LIKE 'p:%' AND role!='admin' AND owner NOT IN "
         "(SELECT owner FROM sessions WHERE role='user' AND expires>?)", (now,))


def current(request: Request) -> dict | None:
    ch = channel.channel_of(request.scope)
    return principal(request.cookies.get(cookie_name(ch)), ch)


def require_user(request: Request) -> dict:
    p = current(request)
    if not p:
        raise HTTPException(401, "Chưa đăng nhập")
    return p


def require_admin(request: Request) -> dict:
    if channel.channel_of(request.scope) != "admin":
        raise HTTPException(404, NOT_FOUND)
    return require_user(request)


def check_password(pw: str) -> bool:
    return hmac.compare_digest(pw.encode(), config.APP_PASSWORD.encode())


# ---- share password (scrypt)
SHARE_MIN, SHARE_MAX = 8, 200


def _scrypt(pw: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def share_enabled() -> bool:
    return db.get_setting(SHARE_KEY) is not None


def verify_share(pw: str) -> bool:
    stored = db.get_setting(SHARE_KEY)
    if not stored:
        return False
    try:
        _, salt, digest = stored.split("$")
        return hmac.compare_digest(_scrypt(pw, bytes.fromhex(salt)), bytes.fromhex(digest))
    except ValueError:
        return False


EPOCH_KEY = "share_epoch"


def share_epoch() -> int:
    """Bumped whenever the share password changes or is cleared; share-identity passkeys carry the epoch they were made in."""
    try:
        return int(db.get_setting(EPOCH_KEY) or 0)
    except ValueError:
        return 0


def _bump_epoch() -> None:
    db.set_setting(EPOCH_KEY, str(share_epoch() + 1))


def set_share(pw: str) -> None:
    """Store a new share password and revoke every user session (and every guest passkey)."""
    _bump_epoch()
    salt = secrets.token_bytes(16)
    db.set_setting(SHARE_KEY, f"scrypt${salt.hex()}${_scrypt(pw, salt).hex()}")
    revoke_users()


def clear_share() -> None:
    _bump_epoch()
    db.del_setting(SHARE_KEY)
    revoke_users()


def seed_share() -> None:
    if db.get_setting(EPOCH_KEY) is None:  # installs from before passkeys: make the epoch explicit
        db.set_setting(EPOCH_KEY, "1")
    if config.SHARE_PASSWORD and not share_enabled():
        if SHARE_MIN <= len(config.SHARE_PASSWORD) <= SHARE_MAX:
            set_share(config.SHARE_PASSWORD)
        else:
            config.log.warning("SHARE_PASSWORD phải dài %d-%d ký tự, bỏ qua", SHARE_MIN, SHARE_MAX)


def new_client_id() -> str:
    return secrets.token_urlsafe(16)


def valid_client_id(v: str | None) -> bool:
    return bool(v) and 16 <= len(v) <= 64 and re.fullmatch(r"[A-Za-z0-9_-]+", v) is not None


# Failed-login limiter. Per client IP (request.client.host; trustworthy only when uvicorn's
# forwarded-allow-ips covers the proxy) plus a global backstop that never hard-blocks.
# - public IP: LOGIN_MAX_FAILURES per LOGIN_WINDOW -> flat LOCK_SECONDS lock (no escalation).
# - private/loopback/link-local key (usually a shared proxy/gateway): never locked, only slowed
#   by SHARED_DELAY per failure beyond LOGIN_MAX_FAILURES, so one attacker cannot lock out everyone.
# - global over cap: failed attempts get GLOBAL_DELAY extra; a correct password always succeeds.
class _Rec:
    __slots__ = ("fails", "locked_until", "last")

    def __init__(self):
        self.fails: deque[float] = deque()
        self.locked_until = 0.0
        self.last = 0.0


_ips: dict[str, _Rec] = {}      # admin role (APP_PASSWORD)
_global: deque[float] = deque()
_uips: dict[str, _Rec] = {}     # user role (share password): separate so print-channel floods never slow the admin
_uglobal: deque[float] = deque()


def _st(role: str):
    return (_ips, _global) if role == "admin" else (_uips, _uglobal)


MAX_TRACKED_IPS = 10_000
LOCK_SECONDS = 300.0
SHARED_DELAY = 2.0
SHARED_DELAY_CAP = 30.0
GLOBAL_DELAY = 3.0
LOCK_MESSAGE = ("Đăng nhập sai quá nhiều lần từ địa chỉ này, thử lại sau {m} phút. "
                "(Nếu chạy sau reverse proxy, hãy đặt FORWARDED_ALLOW_IPS)")


def is_shared_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return a.is_private or a.is_loopback or a.is_link_local


def _prune(now: float, role: str = "admin") -> None:
    _ips = _st(role)[0]
    stale = [k for k, r in _ips.items() if r.locked_until < now and now - r.last > config.LOGIN_WINDOW]
    for k in stale:
        del _ips[k]
    if len(_ips) >= MAX_TRACKED_IPS:
        for k, _ in sorted(((k, r.last) for k, r in _ips.items() if r.locked_until < now), key=lambda t: t[1])[:MAX_TRACKED_IPS // 10]:
            del _ips[k]


def _trim_global(now: float, role: str = "admin") -> None:
    _global = _st(role)[1]
    while _global and now - _global[0] > config.LOGIN_WINDOW:
        _global.popleft()


def lock_remaining(ip: str = "", role: str = "admin") -> float:
    """Seconds left of a hard lock (public IPs only; shared keys are never hard-locked)."""
    if is_shared_ip(ip):
        return 0.0
    r = _st(role)[0].get(ip)
    return max(0.0, r.locked_until - time.monotonic()) if r else 0.0


def lock_minutes(ip: str = "", role: str = "admin") -> int:
    return max(1, math.ceil(lock_remaining(ip, role) / 60))


def global_over_cap(role: str = "admin") -> bool:
    _trim_global(time.monotonic(), role)
    return len(_st(role)[1]) >= config.LOGIN_GLOBAL_MAX_FAILURES


def login_locked(ip: str = "", role: str = "admin") -> bool:
    return lock_remaining(ip, role) > 0


def extra_delay(ip: str = "", role: str = "admin") -> float:
    """Additional seconds to stall a failed attempt (call after record_failure)."""
    d = GLOBAL_DELAY if global_over_cap(role) else 0.0
    if is_shared_ip(ip):
        r = _st(role)[0].get(ip)
        over = len(r.fails) - config.LOGIN_MAX_FAILURES if r else 0
        if over > 0:
            d += min(SHARED_DELAY * over, SHARED_DELAY_CAP)
    return d


def record_failure(ip: str = "", role: str = "admin") -> None:
    now = time.monotonic()
    _trim_global(now, role)
    _ips, _global = _st(role)
    _global.append(now)
    r = _ips.get(ip)
    if r is None:
        _prune(now, role)
        r = _ips[ip] = _Rec()
    r.last = now
    while r.fails and now - r.fails[0] > config.LOGIN_WINDOW:
        r.fails.popleft()
    r.fails.append(now)
    if len(r.fails) >= config.LOGIN_MAX_FAILURES and not is_shared_ip(ip):
        r.locked_until = now + LOCK_SECONDS
        r.fails.clear()


def reset_limiter() -> None:
    for d, g in (_st("admin"), _st("user")):
        d.clear()
        g.clear()


async def fail_delay(extra: float = 0.0) -> None:
    await asyncio.sleep(min(1.5 + extra, MAX_HOLD))  # total hold <= MAX_HOLD


_login_sem: "dict[tuple, asyncio.Semaphore]" = {}


def _sem(role: str = "admin") -> asyncio.Semaphore:
    """One semaphore per (loop, role): admin attempts never queue behind failed share logins."""
    loop = asyncio.get_running_loop()
    for k in [k for k in _login_sem if k[0].is_closed()]:
        del _login_sem[k]
    s = _login_sem.get((loop, role))
    if s is None:
        s = _login_sem[(loop, role)] = asyncio.Semaphore(1)
    return s


MAX_HOLD = 1.5  # serialization already rate-limits; keep owner wait short
_inflight: set[str] = set()
BUSY_MESSAGE = "Đang xử lý lần đăng nhập trước, thử lại sau giây lát"


class LoginBusy(Exception):
    pass


async def attempt_login(ip: str, pw: str, role: str = "admin") -> bool:
    """One in-flight evaluation per client key (extra concurrent attempts raise LoginBusy without
    checking the password). Failed attempts are serialized globally; the semaphore is held through a
    failure delay capped at MAX_HOLD. A correct password waits its turn, then releases immediately."""
    key = f"{role}:{ip}"
    if key in _inflight:
        raise LoginBusy()
    _inflight.add(key)
    try:
        async with _sem(role):
            if check_password(pw) if role == "admin" else await asyncio.to_thread(verify_share, pw):
                return True
            record_failure(ip, role)
            await fail_delay(extra_delay(ip, role))
            return False
    finally:
        _inflight.discard(key)


def bearer(headers) -> str | None:
    h = headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        return h[7:].strip() or None
    return None


def agent_from_request(request: Request):
    tok = bearer(request.headers)
    row = db.agent_by_token(tok) if tok else None
    if not row:
        raise HTTPException(401, "Token agent không hợp lệ")
    return row
