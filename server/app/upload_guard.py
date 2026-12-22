"""Pure ASGI request guard for /api/*: authenticate and cap body size BEFORE the body is parsed/spooled."""
import json
from urllib.parse import urlsplit

from starlette.requests import cookie_parser

from . import auth, channel, config, devicetokens, proxycheck, scans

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
    if method == "POST" and path in ("/api/passkeys/login/options", "/api/passkeys/login/verify"):
        return False  # public: authenticated by the signed assertion itself
    if method == "POST" and path in ("/api/invites/redeem", "/api/invites/peek"):
        return False  # public: authenticated by the invite token itself
    if method == "POST" and path == "/api/share":
        return False  # cookie-less: authenticated by its Bearer token below
    return not path.startswith("/api/agent/")


UNSAFE = ("POST", "PUT", "PATCH", "DELETE")


def _header(headers: list, name: bytes) -> str:
    for k, v in headers:
        if k == name:
            return v.decode("latin-1")
    return ""


def csrf_blocked(method: str, path: str, headers: list) -> bool:
    """Cross-site request forgery guard for cookie-authenticated unsafe requests. Bearer (share API) and agent
    endpoints (token auth, no cookies) are exempt; clients that send neither header (curl, tests) pass."""
    if method not in UNSAFE or path.startswith("/api/agent/"):
        return False
    if _header(headers, b"authorization").lower().startswith("bearer "):
        return False
    site = _header(headers, b"sec-fetch-site").lower()
    if site and site not in ("same-origin", "none"):
        return True
    origin = _header(headers, b"origin")
    if origin:
        host = (urlsplit(origin).netloc if origin != "null" else "").lower()
        # X-Forwarded-Host is accepted from any peer: harmless for CSRF, since a cross-site page cannot set it.
        # PUBLIC_URL's host covers proxies that rewrite Host without X-Forwarded-Host (nginx default proxy_pass).
        allowed = {_header(headers, b"host").lower(), _header(headers, b"x-forwarded-host").lower(),
                   urlsplit(config.PUBLIC_URL).netloc.lower()} - {""}
        if not host or host not in allowed:
            return True
    return False


class _Headers:
    """Minimal case-insensitive .get() over raw ASGI headers (for auth.bearer)."""

    def __init__(self, raw):
        self._raw = raw

    def get(self, name: str, default: str = "") -> str:
        n = name.lower().encode()
        for k, v in self._raw:
            if k == n:
                return v.decode("latin-1")
        return default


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
        if csrf_blocked(method, path, headers):
            return await _reply(send, 403, "Yêu cầu bị từ chối (khác nguồn gốc)")
        if ch != "admin" and auth.is_admin_path(path):
            return await _reply(send, 404, auth.NOT_FOUND)  # admin-only endpoints do not exist on this channel
        if _needs_auth(method, path) and not auth.token_valid(_cookie(headers, auth.cookie_name(ch)), ch):
            return await _reply(send, 401, "Chưa đăng nhập")
        if method == "POST" and path == "/api/share":
            if not devicetokens.lookup(auth.bearer(_Headers(headers)), auth.role_for(ch)):
                return await _reply(send, 401, "Mã cá nhân không hợp lệ hoặc đã bị thu hồi")  # before any body is read
        if method == "POST" and path in ("/api/uploads", "/api/share"):
            limit = config.MAX_UPLOAD_MB * 1024 * 1024 + MARGIN
            too_big = "File quá lớn (tối đa %d MB)" % config.MAX_UPLOAD_MB
        elif method == "POST" and path.startswith("/api/agent/scans/"):
            limit = scans.MAX_BYTES + MARGIN
            too_big = "Ảnh quét quá lớn (tối đa %d MB)" % (scans.MAX_BYTES // (1024 * 1024))
        elif method == "POST" and path == "/api/backup/restore":
            limit = 2 * 1024 * 1024 + 4096
            too_big = "File sao lưu quá lớn (tối đa 2 MB)"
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
