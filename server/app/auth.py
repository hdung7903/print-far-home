import asyncio
import hashlib
import hmac
import time

from fastapi import HTTPException, Request

from . import config, db

COOKIE = "pfh_session"


def _sign(value: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def make_token() -> str:
    exp = str(int(time.time()) + config.SESSION_HOURS * 3600)
    return f"{exp}.{_sign(exp)}"


def token_valid(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp, sig = token.split(".", 1)
    if not hmac.compare_digest(sig, _sign(exp)):
        return False
    return exp.isdigit() and int(exp) > time.time()


def require_auth(request: Request) -> None:
    if not token_valid(request.cookies.get(COOKIE)):
        raise HTTPException(401, "Chưa đăng nhập")


def check_password(pw: str) -> bool:
    return hmac.compare_digest(pw.encode(), config.APP_PASSWORD.encode())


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
