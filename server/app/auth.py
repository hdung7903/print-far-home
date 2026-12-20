import asyncio
import hashlib
import hmac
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


# Failed-login limiter. Per client IP (request.client.host; trustworthy because uvicorn's
# forwarded-allow-ips is restricted) plus a high global backstop. Existing sessions never hit /api/login.
class _Rec:
    __slots__ = ("fails", "locked_until", "strikes", "last")

    def __init__(self):
        self.fails: deque[float] = deque()
        self.locked_until = 0.0
        self.strikes = 0
        self.last = 0.0


_ips: dict[str, _Rec] = {}
_global: deque[float] = deque()
MAX_TRACKED_IPS = 10_000
LOCK_BASE = 600.0
LOCK_CAP = 3600.0


def _prune(now: float) -> None:
    stale = [k for k, r in _ips.items() if r.locked_until < now and now - r.last > LOCK_CAP]
    for k in stale:
        del _ips[k]
    if len(_ips) >= MAX_TRACKED_IPS:
        for k, _ in sorted(((k, r.last) for k, r in _ips.items() if r.locked_until < now), key=lambda t: t[1])[:MAX_TRACKED_IPS // 10]:
            del _ips[k]


def login_locked(ip: str = "") -> bool:
    now = time.monotonic()
    while _global and now - _global[0] > config.LOGIN_WINDOW:
        _global.popleft()
    if len(_global) >= config.LOGIN_GLOBAL_MAX_FAILURES:
        return True
    r = _ips.get(ip)
    return bool(r) and r.locked_until > now


def record_failure(ip: str = "") -> None:
    now = time.monotonic()
    _global.append(now)
    r = _ips.get(ip)
    if r is None:
        _prune(now)
        r = _ips[ip] = _Rec()
    if now - r.last > LOCK_CAP and r.locked_until < now:
        r.strikes = 0  # well-behaved for a while: forget earlier lockouts
    r.last = now
    while r.fails and now - r.fails[0] > config.LOGIN_WINDOW:
        r.fails.popleft()
    r.fails.append(now)
    if len(r.fails) >= config.LOGIN_MAX_FAILURES:
        r.locked_until = now + min(LOCK_BASE * (2 ** r.strikes), LOCK_CAP)
        r.strikes += 1
        r.fails.clear()


def reset_limiter() -> None:
    _ips.clear()
    _global.clear()


async def fail_delay() -> None:
    await asyncio.sleep(1.5)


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
