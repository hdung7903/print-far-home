"""Import a file from a share link (docs/CONTRACT-v4.md s.1): link rewriting, SSRF-safe download, name/type detection."""
import asyncio
import base64
import json
from html.parser import HTMLParser
import ipaddress
import re
import socket
import zipfile
from dataclasses import dataclass
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urljoin, urlparse, urlunparse

import httpcore
import httpx
from fastapi import HTTPException

from . import config

USER_AGENT = "PrintFarHome/2.0"
TOTAL_TIMEOUT = 45.0
MAX_REDIRECTS = 5
ALLOWED_PORTS = (80, 443)
MAX_URL_LEN = 2048

_ID = re.compile(r"^[A-Za-z0-9_-]+$")

MSG_GOOGLE = "File Google chưa chia sẻ công khai. Mở file → Chia sẻ → 'Bất kỳ ai có đường liên kết' rồi thử lại."
MSG_ZALO_EXPIRED = ("Link Zalo này đã hết hạn. Hãy mở lại tin nhắn trong Zalo rồi chia sẻ lại, "
                    "hoặc dùng Chia sẻ → 'In với Print Far Home'.")
MSG_MESSENGER_EXPIRED = ("Link Messenger này đã hết hạn. Hãy mở lại tin nhắn trong Messenger rồi chia sẻ lại, "
                         "hoặc dùng Chia sẻ → 'In với Print Far Home'.")
MSG_CHAT = MSG_ZALO_EXPIRED  # kept for older callers
MSG_ZALO_PAGE = ("Link Zalo này là link mở trong ứng dụng, không phải file. Hãy mở file trong Zalo rồi chọn "
                 "'Lưu về máy', hoặc dùng Chia sẻ → 'In file' (iPhone) / Print Far Home (Android), "
                 "hoặc tải file về máy rồi bấm Chọn file.")
MSG_MESSENGER_PAGE = ("Link Messenger/Facebook này là link mở trong ứng dụng, không phải file. Hãy mở file trong "
                      "Messenger rồi lưu về máy hoặc dùng Chia sẻ → 'In với Print Far Home', rồi bấm Chọn file.")
MSG_FB_PAGE = ("Link bài/ảnh Facebook cần đăng nhập Facebook nên máy in không tải được. Hãy mở ảnh trong Facebook, "
               "nhấn giữ → 'Lưu ảnh' (hoặc ⋯ → Tải xuống) rồi bấm Chọn file, hoặc dùng Chia sẻ → 'In với Print Far Home'.")
MSG_LOCAL_URL = ("Link này (blob:, data:, file:, content:...) chỉ tồn tại trong trình duyệt hoặc ứng dụng trên máy bạn, "
                 "máy in không mở được. Hãy nhấn giữ ảnh/file → 'Lưu ảnh' hoặc 'Tải xuống', rồi bấm Chọn file; "
                 "với Facebook/Messenger cũng có thể dùng Chia sẻ → 'In với Print Far Home'.")
MSG_TG_NO_MEDIA = ("Link Telegram này không tải được từ web (chỉ ảnh trong kênh công khai). Hãy tải file về máy "
                   "rồi bấm Chọn file, hoặc chuyển tiếp file cho bot Telegram của Print Far Home.")
MSG_TG_LOGIN = ("Link Telegram này cần đăng nhập Telegram (nhóm/chat riêng, link mời hoặc không trỏ tới một tin nhắn "
                "công khai) nên không tải được từ web. Hãy tải file về máy rồi bấm Chọn file, "
                "hoặc chuyển tiếp file cho bot Telegram của Print Far Home.")
TG_EMBED_CAP = 512 * 1024  # real embed pages are ~20-60 KB
TG_EMBED_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MSG_HTML = "Link này là trang web, không phải file. Hãy dùng link tải trực tiếp."
MSG_OPENLIST = ("Link trang OpenList này cần đăng nhập nên máy in không tải được. Trong OpenList, nhấn giữ / chuột phải "
                "vào file → 'Sao chép liên kết' (link có dạng /d/...?sign=...) rồi dán link đó. "
                "Link 'Chia sẻ' (dạng /@s/...) của file cũng dùng được.")
MSG_OPENLIST_FOLDER = "Link OpenList này là thư mục. Hãy chia sẻ hoặc sao chép liên kết của từng file rồi dán lại."
MSG_OPENLIST_PASSWORD = "Link chia sẻ OpenList này có mật khẩu. Hãy tạo link chia sẻ không đặt mật khẩu rồi dán lại."
MSG_INTERNAL = "Link trỏ tới địa chỉ nội bộ, không được phép"


class BlockedAddress(Exception):
    """Every resolved address of the host is non-global."""


# ---------------------------------------------------------------- link rewriting (pure)

def _drive_id(u) -> str | None:
    m = re.match(r"^/file/(?:u/\d+/)?d/([^/]+)", u.path)
    if m:
        return m.group(1)
    if u.path in ("/open", "/uc"):
        ids = parse_qs(u.query).get("id")
        return ids[0] if ids else None
    return None


def resolve(url: str) -> tuple[str, str]:
    """(download_url, hint). hint: gdrive|gdocs|dropbox|onedrive|zalo|messenger|direct. Never raises."""
    url = (url or "").strip()
    try:
        u = urlparse(url)
        host = (u.hostname or "").lower().rstrip(".")
    except ValueError:
        return url, "direct"
    if u.scheme not in ("http", "https") or u.username or u.password:
        return url, "direct"
    if host == "drive.google.com":
        fid = _drive_id(u)
        if fid and _ID.fullmatch(fid):
            return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t", "gdrive"
        return url, "gdrive"
    if host == "docs.google.com":
        m = re.match(r"^/(document|spreadsheets|presentation)/d/([^/]+)", u.path)
        if m and _ID.fullmatch(m.group(2)):
            kind, fid = m.groups()
            tail = {"document": "export?format=pdf", "spreadsheets": "export?format=xlsx",
                    "presentation": "export/pdf"}[kind]
            return f"https://docs.google.com/{kind}/d/{fid}/{tail}", "gdocs"
        return url, "gdocs"
    if host in ("www.dropbox.com", "dropbox.com") and (u.path.startswith("/s/") or u.path.startswith("/scl/fi/")):
        q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != "dl"] + [("dl", "1")]
        return urlunparse(("https", u.netloc, u.path, u.params, urlencode(q), "")), "dropbox"
    if host in ("1drv.ms", "onedrive.live.com"):
        enc = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return f"https://api.onedrive.com/v1.0/shares/u!{enc}/root/content", "onedrive"
    if _under(host, "t.me", "telegram.me"):
        return url, "telegram"
    if _under(host, "zdn.vn", "zadn.vn"):
        return url, "zalo"
    if host in ("zalo.me", "www.zalo.me", "chat.zalo.me"):
        return url, "zalo-page"
    if _under(host, "fbcdn.net", "fbsbx.com"):
        return url, "messenger"
    if ((_under(host, "facebook.com", "fb.com") and host not in ("l.facebook.com", "lm.facebook.com"))
            or _under(host, "fb.watch", "fb.me")):
        return url, "facebook-page"
    if host in ("m.me", "www.m.me", "messenger.com", "www.messenger.com"):
        return url, "messenger-page"
    return url, "direct"


def _under(host: str, *domains: str) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


_TG_USER = r"[A-Za-z][A-Za-z0-9_]{3,31}"
_TG_MSG = re.compile(rf"^/(?:s/)?({_TG_USER})/(?:[0-9]+/)?([0-9]+)/?$")
_TG_HOST = re.compile(r"^cdn[0-9]*\.(?:telesco\.pe|cdn-telegram\.org)$")
_TG_BG = re.compile(r"background-image\s*:\s*url\(\s*['\"]?([^'\")\s]+)")
_TG_MID = re.compile(r"/([0-9]+)/?$")


class _PhotoWraps(HTMLParser):
    """(href, style) of every element whose class list contains tgme_widget_message_photo_wrap."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if "tgme_widget_message_photo_wrap" in a.get("class", "").split():
            self.found.append((a.get("href", ""), a.get("style", "")))


def telegram_message(url: str) -> tuple[str, int] | None:
    """(username, msg_id) for a public message link t.me/<user>/<id>; None for private/invite/profile links."""
    u = urlparse(url)
    m = _TG_MSG.match(u.path)
    if not m or m.group(1).lower() in ("joinchat", "addstickers", "share", "iv", "login", "proxy", "socks"):
        return None
    return m.group(1), int(m.group(2))


def telegram_media_url(page: str, msg_id: int) -> str | None:
    """The photo of message `msg_id` from the embed HTML; only https cdnN.telesco.pe / cdnN.cdn-telegram.org,
    and only from a photo-wrap element whose href names that exact message."""
    p = _PhotoWraps()
    try:
        p.feed(page)
        p.close()
    except Exception:  # noqa: BLE001 - garbage HTML means no photo
        return None
    for href, style in p.found:
        try:
            hm = _TG_MID.search(urlparse(href).path)
        except ValueError:
            continue
        if not hm or int(hm.group(1)) != msg_id:
            continue
        bg = _TG_BG.search(style)
        if not bg:
            continue
        link = bg.group(1)
        try:
            pu = urlparse(link)
            ok = (pu.scheme == "https" and _TG_HOST.fullmatch((pu.hostname or "").lower()) is not None
                  and pu.port in (None, 443) and not pu.username and not pu.password)
        except ValueError:
            ok = False
        if ok:
            return link
    return None


def unfetchable(url: str, hint: str) -> str | None:
    """Vietnamese reason when the link can never be downloaded, decided without any network access."""
    if hint == "zalo-page":
        return MSG_ZALO_PAGE
    if hint == "facebook-page":
        return MSG_FB_PAGE
    if hint == "messenger-page":
        return MSG_MESSENGER_PAGE
    if hint == "telegram" and telegram_message(url) is None:
        return MSG_TG_LOGIN
    return None


# ---------------------------------------------------------------- SSRF-safe transport

def ip_allowed(ip) -> bool:
    """Only globally routable addresses. IPv4-mapped / NAT64 / 6to4 are judged by the IPv4 they embed."""
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return ip_allowed(ip.ipv4_mapped)
        n = int(ip)
        if n >> 32 == 0xFFFF0000:  # ::ffff:0:0:0/96 SIIT translated addresses
            return False
        if n >> 118 == 0x3FB:  # fec0::/10 site-local
            return False
        if n >> 80 == 0x0064FF9B0001:  # 64:ff9b:1::/48 local-use NAT64
            return False
        if n >> 32 == 0:  # ::/96 IPv4-compatible (also ::, ::1)
            return False
        if n >> 32 == 0x64FF9B0000000000000000:  # 64:ff9b::/96
            return ip_allowed(ipaddress.IPv4Address(n & 0xFFFFFFFF))
        if n >> 112 == 0x2002:  # 6to4 2002::/16
            return ip_allowed(ipaddress.IPv4Address((n >> 80) & 0xFFFFFFFF))
    return ip.is_global and not ip.is_multicast


async def resolve_public(host: str, port: int) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as e:
        raise httpcore.ConnectError(f"cannot resolve {host}") from e
    out: list[str] = []
    for fam, _, _, _, sa in infos:
        addr = sa[0].split("%")[0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if ip_allowed(ip) and addr not in out:
            out.append(addr)
    if not out:
        raise BlockedAddress(MSG_INTERNAL)
    return out


class SafeBackend(httpcore.AsyncNetworkBackend):
    """Resolves and filters at connect time, then connects to the validated IP (TLS SNI/Host stay the hostname)."""

    def __init__(self):
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        last: Exception | None = None
        for ip in await resolve_public(host, port):
            try:
                return await self._inner.connect_tcp(ip, port, timeout=timeout, local_address=local_address,
                                                     socket_options=socket_options)
            except httpcore.ConnectError as e:
                last = e
        raise last or BlockedAddress(MSG_INTERNAL)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise BlockedAddress(MSG_INTERNAL)

    async def sleep(self, seconds):
        await self._inner.sleep(seconds)


def _transport() -> httpx.AsyncHTTPTransport:
    t = httpx.AsyncHTTPTransport(trust_env=False, http2=False)
    # httpx has no public hook for the network backend: swap in a pool that uses ours.
    t._pool = httpcore.AsyncConnectionPool(ssl_context=httpx.create_ssl_context(), max_connections=4,
                                           max_keepalive_connections=0, network_backend=SafeBackend())
    return t


def check_url(url: str) -> httpx.URL:
    if len(url) > MAX_URL_LEN:
        raise HTTPException(400, "Link quá dài")
    if re.match(r"^[\s\u200b\ufeff]*(?:blob|file|content|filesystem|data):", url, re.I):
        raise HTTPException(400, MSG_LOCAL_URL)
    try:
        u = urlparse(url)
        port = u.port
    except ValueError:
        raise HTTPException(400, "Link không hợp lệ")
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(400, "Chỉ nhận link http hoặc https")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise HTTPException(400, "Link không được chứa tên đăng nhập")
    if port is not None and port not in ALLOWED_PORTS:
        raise HTTPException(400, "Link dùng cổng không được phép")
    try:
        return httpx.URL(url)
    except Exception:
        raise HTTPException(400, "Link không hợp lệ")


# ---------------------------------------------------------------- OpenList / AList

_OL_SHARE = re.compile(r"^/@s/([A-Za-z0-9_-]{1,64})/?$")
_OL_MARK = re.compile(rb"OPENLIST_CONFIG|window\.ALIST\s*=|name=[\"']generator[\"']\s+content=[\"'](?:OpenList|AList)", re.I)
OL_API_CAP = 64 * 1024


def is_openlist_html(path: Path) -> bool:
    with path.open("rb") as f:
        return _OL_MARK.search(f.read(256 * 1024)) is not None


async def _openlist_raw_url(page_url: str, api_path: str) -> str | None:
    """POST <origin>/api/fs/get (public, no login) through the SSRF-safe client, no redirects, small body.
    Returns the file's raw_url; None when the API says no (login needed, not OpenList, error); raises for folders
    and password-protected shares."""
    u = urlparse(page_url)
    api = f"{u.scheme}://{u.netloc}/api/fs/get"
    check_url(api)
    try:
        async with _client(httpx.Timeout(10.0, connect=5.0)) as client:
            async with client.stream("POST", api, json={"path": api_path, "password": ""}) as r:
                if r.status_code != 200:
                    return None
                buf = bytearray()
                async for chunk in r.aiter_raw():
                    buf += chunk
                    if len(buf) > OL_API_CAP:
                        return None
        body = json.loads(bytes(buf))
    except (httpx.HTTPError, ValueError, RecursionError):
        return None
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    if body.get("code") == 200 and isinstance(data, dict):
        if data.get("is_dir"):
            raise HTTPException(400, MSG_OPENLIST_FOLDER)
        raw = data.get("raw_url")
        if isinstance(raw, str) and raw.strip():
            return urljoin(page_url, raw.strip())
        return None
    if re.search(r"password", str(body.get("message", "")), re.I):
        raise HTTPException(400, MSG_OPENLIST_PASSWORD)
    return None


# ---------------------------------------------------------------- name & type detection

CT_EXT = {
    "application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/gif": ".gif",
    "image/webp": ".webp", "image/bmp": ".bmp", "image/tiff": ".tif", "image/heic": ".heic", "image/heif": ".heic",
    "application/msword": ".doc", "application/vnd.ms-excel": ".xls", "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.oasis.opendocument.text": ".odt", "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp", "application/rtf": ".rtf", "text/rtf": ".rtf",
    "text/plain": ".txt", "text/csv": ".csv",
    "application/zip": ".zip", "application/x-zip-compressed": ".zip", "application/vnd.rar": ".rar",
    "application/x-rar-compressed": ".rar", "application/x-7z-compressed": ".7z",
}
ODF_MIME = {"application/vnd.oasis.opendocument.text": ".odt", "application/vnd.oasis.opendocument.spreadsheet": ".ods",
            "application/vnd.oasis.opendocument.presentation": ".odp"}
KNOWN_EXT = set(CT_EXT.values()) | {".jpeg", ".tiff", ".heif", ".zip", ".rar", ".7z"}
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"hevm", b"hevs", b"mif1", b"msf1"}


def parse_content_disposition(value: str | None) -> str | None:
    """filename* (RFC 5987) wins over filename."""
    if not value:
        return None
    star = re.search(r"filename\*\s*=\s*([^;]+)", value, re.I)
    if star:
        m = re.match(r"^\s*\"?([A-Za-z0-9._-]*)'[^']*'(.*?)\"?\s*$", star.group(1))
        if m:
            try:
                name = unquote(m.group(2), encoding=m.group(1) or "utf-8", errors="strict")
                if name.strip():
                    return name
            except (LookupError, UnicodeDecodeError):
                pass
    m = re.search(r'filename\s*=\s*"((?:[^"\\]|\\.)*)"', value, re.I) or re.search(r"filename\s*=\s*([^;]+)", value, re.I)
    if m:
        name = m.group(1).strip().replace("\\\"", '"')
        return name or None
    return None


def path_name(url: str) -> str | None:
    seg = unquote(urlparse(url).path).rstrip("/").rsplit("/", 1)[-1]
    return seg or None


def sniff_ext(path: Path) -> str | None:
    """Extension implied by the file's magic bytes (OOXML/ODF distinguished through the zip contents)."""
    with path.open("rb") as f:
        head = f.read(16)
    if head.startswith(b"%PDF-"):
        return ".pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return ".tif"
    if head[4:8] == b"ftyp" and head[8:12] in HEIF_BRANDS:
        return ".heic"
    if head.startswith(b"{\\rtf"):
        return ".rtf"
    if head.startswith(b"Rar!\x1a\x07"):
        return ".rar"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return ".7z"
    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                if "[Content_Types].xml" in names:
                    ct = z.open("[Content_Types].xml").read(1024 * 1024).decode("utf-8", "ignore")
                    for marker, ext in (("wordprocessingml", ".docx"), ("spreadsheetml", ".xlsx"),
                                        ("presentationml", ".pptx")):
                        if marker in ct:
                            return ext
                if "mimetype" in names:
                    odf = ODF_MIME.get(z.open("mimetype").read(200).decode("ascii", "ignore").strip())
                    if odf:
                        return odf
                return ".zip"
        except (zipfile.BadZipFile, OSError, KeyError, RuntimeError, ValueError):
            return None
    return None


def looks_like_html(path: Path, content_type: str) -> bool:
    if content_type in ("text/html", "application/xhtml+xml"):
        return True
    with path.open("rb") as f:
        head = f.read(512).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return head.startswith((b"<!doctype html", b"<html", b"<head", b"<body"))


def choose_filename(cd_name: str | None, url_name: str | None, content_type: str, path: Path) -> str:
    """Name from Content-Disposition, then the URL path, then 'tai-ve'. Extension: magic bytes win when
    recognised, else a known extension is kept, else it is inferred from Content-Type."""
    name = (cd_name or url_name or "tai-ve").replace("\\", "/").rsplit("/", 1)[-1].strip() or "tai-ve"
    stem, dot, tail = name.rpartition(".")
    if not dot or not stem.strip(" ."):
        stem, ext = name.strip(" ."), ""
    else:
        ext = "." + tail.lower()
    stem = stem.strip(" .") or "tai-ve"
    magic = sniff_ext(path)
    if magic:
        if (ext, magic) not in ((".jpeg", ".jpg"), (".tiff", ".tif")):
            ext = magic
    elif ext not in KNOWN_EXT:
        by_type = CT_EXT.get(content_type)
        if by_type:
            stem, ext = stem + ext, by_type  # "v1.2" is part of the name
    return stem + ext


# ---------------------------------------------------------------- download

@dataclass
class Fetched:
    filename: str
    size: int
    hint: str


def _http_error(status: int, hint: str) -> HTTPException:
    if hint in ("gdrive", "gdocs") and status in (401, 403, 404):
        return HTTPException(400, MSG_GOOGLE)
    if hint == "zalo" and status in (403, 404, 410):
        return HTTPException(400, MSG_ZALO_EXPIRED)
    if hint == "messenger" and status in (403, 404, 410):
        return HTTPException(400, MSG_MESSENGER_EXPIRED)
    if hint == "telegram" and status in (403, 404, 410):
        return HTTPException(400, MSG_TG_NO_MEDIA)
    if status == 404:
        return HTTPException(400, "Không tìm thấy file tại link này (404)")
    return HTTPException(400, f"Không tải được file từ link này (mã lỗi {status})")


def _client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    c = httpx.AsyncClient(transport=_transport(), follow_redirects=False, trust_env=False, timeout=timeout,
                          headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
    c.cookies.jar.set_policy(DefaultCookiePolicy(allowed_domains=[]))  # never store or send cookies
    return c


async def _telegram_media(url: str) -> str:
    """Download the public embed page (SSRF-safe, size capped) and return the allowlisted photo URL."""
    ref = telegram_message(url)
    if ref is None:
        raise HTTPException(400, MSG_TG_LOGIN)
    user, mid = ref
    embed = f"https://t.me/{user}/{mid}?embed=1&mode=tme"
    check_url(embed)
    async with _client(TG_EMBED_TIMEOUT) as client:
        async with client.stream("GET", embed) as r:
            if r.status_code != 200:  # redirects included: never followed
                raise HTTPException(400, MSG_TG_NO_MEDIA)
            buf = bytearray()
            async for chunk in r.aiter_raw():
                buf += chunk
                if len(buf) >= TG_EMBED_CAP:
                    break
    media = await asyncio.to_thread(telegram_media_url, bytes(buf[:TG_EMBED_CAP]).decode("utf-8", "replace"), mid)
    if not media:
        raise HTTPException(400, MSG_TG_NO_MEDIA)
    return media


async def _download(url: str, dest: Path, _openlist: bool = False) -> Fetched:
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    too_big = HTTPException(413, f"File vượt quá {config.MAX_UPLOAD_MB} MB")
    cur, hint = resolve(url)
    check_url(cur)
    reason = unfetchable(cur, hint)
    if reason:
        raise HTTPException(400, reason)
    if hint == "telegram":
        cur = await _telegram_media(cur)
    share = _OL_SHARE.match(urlparse(cur).path) if hint == "direct" and not _openlist else None
    if share:  # OpenList share link: the public API answers without login
        raw = await _openlist_raw_url(cur, "/@s/" + share.group(1))
        if raw:
            return await _download(raw, dest, True)
    async with _client(httpx.Timeout(20.0, connect=10.0)) as client:
        for _ in range(MAX_REDIRECTS + 1):
            check_url(cur)
            async with client.stream("GET", cur) as r:
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    if hint == "telegram":  # the CDN allowlist only holds without redirects
                        raise HTTPException(400, MSG_TG_NO_MEDIA)
                    cur = urljoin(cur, r.headers["location"])
                    if resolve(cur)[1] == "facebook-page":  # e.g. l.facebook.com or a login wall
                        raise HTTPException(400, MSG_FB_PAGE)
                    continue
                if r.status_code >= 400:
                    raise _http_error(r.status_code, hint)
                try:
                    if int(r.headers.get("content-length", "0")) > limit:
                        raise too_big
                except ValueError:
                    pass
                size = 0
                with dest.open("wb") as f:
                    async for chunk in r.aiter_raw():
                        size += len(chunk)
                        if size > limit:
                            raise too_big
                        f.write(chunk)
                ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
                break
        else:
            raise HTTPException(400, "Link chuyển hướng quá nhiều lần")
    if size == 0:
        raise HTTPException(400, "File rỗng")
    if looks_like_html(dest, ctype):
        if hint == "direct" and not _openlist and is_openlist_html(dest):
            raw = None if share else await _openlist_raw_url(cur, unquote(urlparse(cur).path))
            if raw:
                return await _download(raw, dest, True)
            raise HTTPException(400, MSG_OPENLIST)
        raise HTTPException(400, MSG_GOOGLE if hint in ("gdrive", "gdocs") else MSG_HTML)
    if hint == "telegram" and sniff_ext(dest) not in (".jpg", ".png", ".webp"):
        raise HTTPException(400, MSG_TG_NO_MEDIA)
    cd = parse_content_disposition(r.headers.get("content-disposition"))
    return Fetched(choose_filename(cd, path_name(cur) if cur else None, ctype, dest), size, hint)


async def fetch(url: str, dest: Path) -> Fetched:
    """Download `url` (after rewriting share links) into `dest`. Raises HTTPException with a Vietnamese detail."""
    try:
        return await asyncio.wait_for(_download(url, dest), TOTAL_TIMEOUT)
    except asyncio.TimeoutError:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "Tải file quá lâu (hơn 45 giây), hãy thử lại hoặc dùng link khác")
    except BlockedAddress:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, MSG_INTERNAL)
    except httpx.HTTPError as e:
        dest.unlink(missing_ok=True)
        if isinstance(e.__cause__, BlockedAddress) or isinstance(getattr(e, "__context__", None), BlockedAddress):
            raise HTTPException(400, MSG_INTERNAL)
        raise HTTPException(400, "Không kết nối được tới link này")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
