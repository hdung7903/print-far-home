import asyncio
import hashlib
import hmac
import ipaddress
import math
import secrets
import time
from collections import deque

from fastapi import HTTPException, Request

from . import config, db

COOKIE = "pfh_session"


def _pw_fp() -> str:
    """Fingerprint of the current password: changing APP_PASSWORD invalidates every session."""
    return hmac.new(config.SECRET_KEY.encode(), b"pw:" + config.APP_PASSWORD.encode(), hashlib.sha256).hexdigest()


def make_token() -> str:
    """Opaque random session id; only its sha256 is stored server-side (revocable on logout)."""
    token = secrets.token_urlsafe(32)
    db.x("INSERT INTO sessions(token_sha256, pw_fp, expires) VALUES(?,?,?)",
         (db.sha(token), _pw_fp(), time.time() + config.SESSION_HOURS * 3600))
    return token


def token_valid(token: str | None) -> bool:
    if not token or len(token) > 200:
        return False
    row = db.q1("SELECT pw_fp, expires FROM sessions WHERE token_sha256=?", (db.sha(token),))
    return bool(row) and row["expires"] > time.time() and hmac.compare_digest(row["pw_fp"], _pw_fp())


def revoke(token: str | None) -> None:
    if token:
        db.x("DELETE FROM sessions WHERE token_sha256=?", (db.sha(token),))


def purge_sessions() -> None:
    db.x("DELETE FROM sessions WHERE expires < ? OR pw_fp != ?", (time.time(), _pw_fp()))


def require_auth(request: Request) -> None:
    if not token_valid(request.cookies.get(COOKIE)):
        raise HTTPException(401, "Chưa đăng nhập")


def check_password(pw: str) -> bool:
    return hmac.compare_digest(pw.encode(), config.APP_PASSWORD.encode())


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


_ips: dict[str, _Rec] = {}
_global: deque[float] = deque()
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


def _prune(now: float) -> None:
    stale = [k for k, r in _ips.items() if r.locked_until < now and now - r.last > config.LOGIN_WINDOW]
    for k in stale:
        del _ips[k]
    if len(_ips) >= MAX_TRACKED_IPS:
        for k, _ in sorted(((k, r.last) for k, r in _ips.items() if r.locked_until < now), key=lambda t: t[1])[:MAX_TRACKED_IPS // 10]:
            del _ips[k]


def _trim_global(now: float) -> None:
    while _global and now - _global[0] > config.LOGIN_WINDOW:
        _global.popleft()


def lock_remaining(ip: str = "") -> float:
    """Seconds left of a hard lock (public IPs only; shared keys are never hard-locked)."""
    if is_shared_ip(ip):
        return 0.0
    r = _ips.get(ip)
    return max(0.0, r.locked_until - time.monotonic()) if r else 0.0


def lock_minutes(ip: str = "") -> int:
    return max(1, math.ceil(lock_remaining(ip) / 60))


def global_over_cap() -> bool:
    _trim_global(time.monotonic())
    return len(_global) >= config.LOGIN_GLOBAL_MAX_FAILURES


def login_locked(ip: str = "") -> bool:
    return lock_remaining(ip) > 0


def extra_delay(ip: str = "") -> float:
    """Additional seconds to stall a failed attempt (call after record_failure)."""
    d = GLOBAL_DELAY if global_over_cap() else 0.0
    if is_shared_ip(ip):
        r = _ips.get(ip)
        over = len(r.fails) - config.LOGIN_MAX_FAILURES if r else 0
        if over > 0:
            d += min(SHARED_DELAY * over, SHARED_DELAY_CAP)
    return d


def record_failure(ip: str = "") -> None:
    now = time.monotonic()
    _trim_global(now)
    _global.append(now)
    r = _ips.get(ip)
    if r is None:
        _prune(now)
        r = _ips[ip] = _Rec()
    r.last = now
    while r.fails and now - r.fails[0] > config.LOGIN_WINDOW:
        r.fails.popleft()
    r.fails.append(now)
    if len(r.fails) >= config.LOGIN_MAX_FAILURES and not is_shared_ip(ip):
        r.locked_until = now + LOCK_SECONDS
        r.fails.clear()


def reset_limiter() -> None:
    _ips.clear()
    _global.clear()


async def fail_delay(extra: float = 0.0) -> None:
    await asyncio.sleep(min(1.5 + extra, MAX_HOLD))  # total hold <= MAX_HOLD


_login_sem: "dict[asyncio.AbstractEventLoop, asyncio.Semaphore]" = {}


def _sem() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    for k in [k for k in _login_sem if k.is_closed()]:
        del _login_sem[k]
    s = _login_sem.get(loop)
    if s is None:
        s = _login_sem[loop] = asyncio.Semaphore(1)
    return s


MAX_HOLD = 1.5  # serialization already rate-limits; keep owner wait short
_inflight: set[str] = set()
BUSY_MESSAGE = "Đang xử lý lần đăng nhập trước, thử lại sau giây lát"


class LoginBusy(Exception):
    pass


async def attempt_login(ip: str, pw: str) -> bool:
    """One in-flight evaluation per client key (extra concurrent attempts raise LoginBusy without
    checking the password). Failed attempts are serialized globally; the semaphore is held through a
    failure delay capped at MAX_HOLD. A correct password waits its turn, then releases immediately."""
    if ip in _inflight:
        raise LoginBusy()
    _inflight.add(ip)
    try:
        async with _sem():
            if check_password(pw):
                return True
            record_failure(ip)
            await fail_delay(extra_delay(ip))
            return False
    finally:
        _inflight.discard(ip)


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
