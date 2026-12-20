"""Pure ASGI guard for POST /api/jobs: authenticate and cap size BEFORE the body is parsed/spooled."""
import json
from http.cookies import CookieError, SimpleCookie

from . import auth, config

MARGIN = 1024 * 1024


class _TooLarge(BaseException):  # BaseException: Starlette's multipart parser swallows Exception
    pass


async def _reply(send, status: int, detail: str) -> None:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


def _cookie(headers: list) -> str | None:
    for k, v in headers:
        if k == b"cookie":
            try:
                c = SimpleCookie()
                c.load(v.decode("latin-1"))
            except CookieError:
                return None
            m = c.get(auth.COOKIE)
            return m.value if m else None
    return None


class UploadGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != "/api/jobs":
            return await self.app(scope, receive, send)
        headers = scope["headers"]
        if not auth.token_valid(_cookie(headers)):
            return await _reply(send, 401, "Chưa đăng nhập")
        limit = config.MAX_UPLOAD_MB * 1024 * 1024 + MARGIN
        too_big = "File quá lớn (tối đa %d MB)" % config.MAX_UPLOAD_MB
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
