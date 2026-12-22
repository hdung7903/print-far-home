"""Pure ASGI request guard for /api/*: authenticate and cap body size BEFORE the body is parsed/spooled."""
import json

from starlette.requests import cookie_parser

from . import auth, channel, config, proxycheck

MARGIN = 1024 * 1024
SMALL_LIMIT = 64 * 1024


class _TooLarge(BaseException):  # BaseException: Starlette's multipart parser swallows Exception
    pass


async def _reply(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


def _cookie(headers: list, name: str) -> str | None:
    """Same lenient parsing as Starlette's Request.cookies (all Cookie headers, bad cookies skipped)."""
    raw = "; ".join(v.decode("latin-1") for k, v in headers if k == b"cookie")
    return cookie_parser(raw).get(name) if raw else None


def _needs_auth(method: str, path: str) -> bool:
    if method == "POST" and path in ("/api/login", "/api/logout"):
        return False
    if method == "GET" and path == "/api/whoami":
        return False
    return not path.startswith("/api/agent/")


class UploadGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not (path == "/api" or path.startswith("/api/")):
            return await self.app(scope, receive, send)
        proxycheck.observe(scope)
        method = scope["method"]
        headers = scope["headers"]
        ch = channel.channel_of(scope)
        if ch != "admin" and auth.is_admin_path(path):
            return await _reply(send, 404, auth.NOT_FOUND)  # admin-only endpoints do not exist on this channel
        if _needs_auth(method, path) and not auth.token_valid(_cookie(headers, auth.cookie_name(ch)), ch):
            return await _reply(send, 401, "Chưa đăng nhập")
        if method == "POST" and path == "/api/uploads":
            limit = config.MAX_UPLOAD_MB * 1024 * 1024 + MARGIN
            too_big = "File quá lớn (tối đa %d MB)" % config.MAX_UPLOAD_MB
        else:
            limit = SMALL_LIMIT
            too_big = "Dữ liệu gửi lên quá lớn"
        cl = None
        for k, v in headers:
            if k == b"content-length":
                try:
                    cl = int(v)
                except ValueError:
                    cl = None
        if cl is not None and cl > limit:
            return await _reply(send, 413, too_big)

        seen = 0
        started = False

        async def counting_receive():
            nonlocal seen
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body", b""))
                if seen > limit:
                    raise _TooLarge()
            return msg

        async def tracking_send(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
            await send(msg)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _TooLarge:
            if not started:
                await _reply(send, 413, too_big)
