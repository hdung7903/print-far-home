"""Chat link import: Telegram public photos, Zalo/Messenger CDNs and app links. All HTTP is mocked (no network)."""
import asyncio
import socket
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

from app import linkimport as li

FIX = Path(__file__).parent / "fixtures"
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


def fx(name: str) -> bytes:
    return (FIX / name).read_bytes()


@pytest.fixture
def net(monkeypatch):
    """Route every request through a MockTransport; `net.log` records requested URLs."""
    routes: dict = {}
    log: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        log.append(str(req.url))
        for prefix, resp in routes.items():
            if str(req.url).startswith(prefix):
                return httpx.Response(resp.status_code, stream=httpx.ByteStream(resp.content), headers=resp.headers)
        return httpx.Response(404, content=b"nope")

    monkeypatch.setattr(li, "_transport", lambda: httpx.MockTransport(handler))
    n = type("Net", (), {})()
    n.routes, n.log = routes, log
    return n


def run(url, tmp_path):
    return asyncio.run(li.fetch(url, tmp_path / "x.dl"))


def err(url, tmp_path):
    with pytest.raises(HTTPException) as e:
        run(url, tmp_path)
    assert e.value.status_code == 400
    return e.value.detail


@pytest.mark.parametrize("url", [
    "https://t.me/durov/400", "https://telegram.me/durov/400?single", "https://t.me/durov/400?comment=12",
    "https://t.me/s/durov/400", "https://t.me/durov/5/400",
])
def test_telegram_photo(net, tmp_path, url):
    net.routes["https://t.me/durov/400?embed=1&mode=tme"] = httpx.Response(200, content=fx("tg_photo.html"))
    net.routes["https://cdn4.telesco.pe/file/lfVqGTnZk3_vw2GP4nAXbu6m2qGg.jpg"] = httpx.Response(
        200, content=JPEG, headers={"content-type": "image/jpeg"})
    f = run(url, tmp_path)
    assert f.hint == "telegram" and f.filename.endswith(".jpg") and f.size == len(JPEG)
    assert net.log == ["https://t.me/durov/400?embed=1&mode=tme",
                       "https://cdn4.telesco.pe/file/lfVqGTnZk3_vw2GP4nAXbu6m2qGg.jpg"]  # avatar never fetched


def test_telegram_album_takes_requested_msg(net, tmp_path):
    net.routes["https://t.me/durov/296?embed"] = httpx.Response(200, content=fx("tg_album.html"))
    net.routes["https://cdn4.telesco.pe/file/SECOND_296.jpg"] = httpx.Response(200, content=JPEG)
    run("https://t.me/durov/296", tmp_path)
    assert net.log[-1] == "https://cdn4.telesco.pe/file/SECOND_296.jpg"
    assert li.telegram_media_url(fx("tg_album.html").decode(), 295) == "https://cdn4.telesco.pe/file/FIRST_295.jpg"
    assert li.telegram_media_url(fx("tg_album.html").decode(), 999) is None


def test_telegram_document_or_video_only(net, tmp_path):
    net.routes["https://t.me/telegram/300?embed"] = httpx.Response(200, content=fx("tg_video.html"))
    assert err("https://t.me/telegram/300", tmp_path) == li.MSG_TG_NO_MEDIA
    net.routes["https://t.me/telegram/5?embed"] = httpx.Response(
        200, content=b'<div class="message_media_not_supported_wrap">Please open Telegram to view this post</div>')
    assert err("https://t.me/telegram/5", tmp_path) == li.MSG_TG_NO_MEDIA
    assert "chỉ ảnh trong kênh công khai" in li.MSG_TG_NO_MEDIA and "bot Telegram" in li.MSG_TG_NO_MEDIA
    assert len(net.log) == 2  # nothing but the embed pages


def test_telegram_unfetchable_links_do_no_network(net, tmp_path):
    for url in ("https://t.me/c/123456/7", "https://t.me/+AbCdEf123", "https://t.me/joinchat/AAAA",
                "https://t.me/durov", "https://t.me/durov/", "https://t.me/addstickers/abc"):
        assert err(url, tmp_path) == li.MSG_TG_LOGIN
    assert net.log == [] and "đăng nhập" in li.MSG_TG_LOGIN


def test_telegram_disallowed_media_host_rejected(net, tmp_path):
    page = fx("tg_evil.html")
    assert li.telegram_media_url(page.decode(), 400) is None
    net.routes["https://t.me/durov/400?embed"] = httpx.Response(200, content=page)
    assert err("https://t.me/durov/400", tmp_path) == li.MSG_TG_NO_MEDIA
    assert net.log == ["https://t.me/durov/400?embed=1&mode=tme"]


def test_telegram_embed_redirect_and_cap(net, tmp_path):
    net.routes["https://t.me/durov/400?embed"] = httpx.Response(302, headers={"location": "http://127.0.0.1/"})
    assert err("https://t.me/durov/400", tmp_path) == li.MSG_TG_NO_MEDIA
    assert net.log == ["https://t.me/durov/400?embed=1&mode=tme"]  # not followed
    big = b"x" * (li.TG_EMBED_CAP + 5000) + fx("tg_photo.html")  # photo beyond the cap is not seen
    net.routes["https://t.me/durov/400?embed"] = httpx.Response(200, content=big)
    assert err("https://t.me/durov/400", tmp_path) == li.MSG_TG_NO_MEDIA


def test_resolve_chat_hosts():
    assert li.resolve("https://t.me/durov/1")[1] == "telegram"
    assert li.resolve("https://telegram.me/durov/1")[1] == "telegram"
    assert li.resolve("https://evilt.me/durov/1")[1] == "direct"
    for h in ("https://res-download-pc-ex.zadn.vn/a/b.pdf", "https://photo-stal-1.zadn.vn/x.jpg",
              "https://f1-zpc.zdn.vn/x", "https://zadn.vn/x"):
        assert li.resolve(h) == (h, "zalo")
    assert li.resolve("https://evilzadn.vn/x")[1] == "direct"
    for h in ("https://zalo.me/0912345678", "https://chat.zalo.me/?x=1", "https://zalo.me/g/abcdef"):
        assert li.resolve(h) == (h, "zalo-page")
    assert li.resolve("https://cdn.fbsbx.com/v/x.pdf")[1] == "messenger"
    assert li.resolve("https://m.me/someone")[1] == "messenger-page"


def test_zalo_cdn_download_sniffs_magic_bytes(net, tmp_path):
    net.routes["https://res-download-pc-ex.zadn.vn/"] = httpx.Response(
        200, content=PNG, headers={"content-type": "application/octet-stream"})
    f = run("https://res-download-pc-ex.zadn.vn/a1b2c3d4", tmp_path)
    assert f.hint == "zalo" and f.filename == "a1b2c3d4.png"


def test_zalo_app_links_message(net, tmp_path):
    for url in ("https://zalo.me/g/abcdef", "https://chat.zalo.me/", "https://zalo.me/0912345678"):
        d = err(url, tmp_path)
        assert d == li.MSG_ZALO_PAGE and "Lưu về máy" in d and "In file" in d and "Chọn file" in d
    assert net.log == []


@pytest.mark.parametrize("status", [403, 404, 410])
def test_zalo_expired_message(net, tmp_path, status):
    net.routes["https://files.zdn.vn/"] = httpx.Response(status)
    d = err("https://files.zdn.vn/old.pdf", tmp_path)
    assert d == li.MSG_ZALO_EXPIRED and "hết hạn" in d and "Zalo" in d and "chia sẻ lại" in d


def test_messenger_expired_message(net, tmp_path):
    net.routes["https://scontent.xx.fbcdn.net/"] = httpx.Response(403)
    assert err("https://scontent.xx.fbcdn.net/v/x.jpg", tmp_path) == li.MSG_MESSENGER_EXPIRED


@pytest.mark.parametrize("url", [
    "https://drive.google.com/open?id=AbC_-123",
    "https://drive.google.com/uc?id=AbC_-123",
    "https://drive.google.com/uc?export=download&id=AbC_-123",
    "https://drive.google.com/file/d/AbC_-123/view?usp=drive_link",
    "https://drive.google.com/file/u/0/d/AbC_-123/view?usp=sharing",
])
def test_drive_forms_resolve(url):
    assert li.resolve(url) == ("https://drive.usercontent.google.com/download?id=AbC_-123&export=download&confirm=t",
                               "gdrive")


def test_telegram_photo_redirect_not_followed(net, tmp_path):
    net.routes["https://t.me/durov/400?embed"] = httpx.Response(200, content=fx("tg_photo.html"))
    net.routes["https://cdn4.telesco.pe/"] = httpx.Response(302, headers={"location": "https://example.com/x.jpg"})
    assert err("https://t.me/durov/400", tmp_path) == li.MSG_TG_NO_MEDIA
    assert not any("example.com" in u for u in net.log)


def test_telegram_quot_entity_and_unclosed_tags_linear():
    page = ('<a class="tgme_widget_message_photo_wrap" href="https://t.me/durov/400" '
            'style="background-image:url(&quot;https://cdn4.telesco.pe/file/a.jpg&quot;)"></a>')
    assert li.telegram_media_url(page, 400) == "https://cdn4.telesco.pe/file/a.jpg"
    import time
    t = time.monotonic()
    assert li.telegram_media_url("<a " * 80_000, 400) is None  # 240 KB of unclosed tags
    assert li.telegram_media_url("<" * li.TG_EMBED_CAP, 400) is None
    assert time.monotonic() - t < 5


def test_telegram_spoofed_text_link_and_no_id_rejected():
    spoof = ('<div class="tgme_widget_message_text"><a href="https://x/?tgme_widget_message_photo_wrap&amp;'
             's=background-image:url(https://cdn4.telesco.pe/file/OTHER.jpg)">x</a></div>')
    assert li.telegram_media_url(spoof, 400) is None
    noid = ('<a class="tgme_widget_message_photo_wrap" href="https://t.me/durov" '
            "style=\"background-image:url('https://cdn4.telesco.pe/file/a.jpg')\"></a>")
    assert li.telegram_media_url(noid, 400) is None
    for bad in ("data:image/png;base64,AA", "//cdn4.telesco.pe/a.jpg", "https://cdn4.telesco.pe:8443/a.jpg",
                "https://cdn٤.telesco.pe/a.jpg"):
        page = (f'<a class="tgme_widget_message_photo_wrap" href="https://t.me/durov/400" '
                f"style=\"background-image:url('{bad}')\"></a>")
        assert li.telegram_media_url(page, 400) is None, bad
    assert li.telegram_message("https://t.me/durov/٤٠٠") is None
    assert li.telegram_media_url("<a class='tgme_widget_message_photo_wrap' href=", 400) is None


def test_telegram_non_image_rejected(net, tmp_path):
    net.routes["https://t.me/durov/400?embed"] = httpx.Response(200, content=fx("tg_photo.html"))
    net.routes["https://cdn4.telesco.pe/"] = httpx.Response(200, content=b"%PDF-1.4 fake")
    assert err("https://t.me/durov/400", tmp_path) == li.MSG_TG_NO_MEDIA


def test_trailing_dot_and_narrow_page_hosts():
    assert li.resolve("https://t.me./durov/400")[1] == "telegram"
    assert li.resolve("https://zadn.vn./x")[1] == "zalo"
    assert li.resolve("https://zalo.me./0912")[1] == "zalo-page"
    assert li.resolve("https://files.zalo.me/x.pdf")[1] == "direct"
    assert li.resolve("https://l.messenger.com/l.php?u=x")[1] == "direct"


def test_telegram_real_transport_blocks_internal(monkeypatch, tmp_path):
    real = socket.getaddrinfo
    def fake(host, *a, **k):
        if host in ("t.me", "cdn4.telesco.pe"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
        return real(host, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(HTTPException) as e:
        run("https://t.me/durov/400", tmp_path)
    assert e.value.detail == li.MSG_INTERNAL


def test_telegram_real_transport_blocks_internal_cdn(monkeypatch, tmp_path):
    async def media(url):
        return "https://cdn4.telesco.pe/file/a.jpg"
    monkeypatch.setattr(li, "_telegram_media", media)
    real = socket.getaddrinfo
    def fake(host, *a, **k):
        if host == "cdn4.telesco.pe":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]
        return real(host, *a, **k)
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(HTTPException) as e:
        run("https://t.me/durov/400", tmp_path)
    assert e.value.detail == li.MSG_INTERNAL


def test_local_and_facebook_links(net, tmp_path):
    for url in ("blob:https://www.facebook.com/4cef8a93-99c6-4c53-86c7-c5f6cd2a4f9c", "BLOB:https://x/y",
                "file:///private/var/mobile/a.jpg", "content://media/external/images/1", "content://media:abc/x",
                "file://h:70000/a", "\u200bblob:https://x/1", " data:image/png;base64,AA", "filesystem:https://a/x"):
        with pytest.raises(HTTPException) as e:
            li.check_url(url)
        assert e.value.detail == li.MSG_LOCAL_URL
    for url in ("https://www.facebook.com/photo/?fbid=1", "https://m.facebook.com/story.php?id=1",
                "https://fb.watch/abc/", "https://www.facebook.com./x", "https://vi-vn.facebook.com/x",
                "https://touch.facebook.com/x", "https://fb.me/abc"):
        assert li.resolve(url)[1] == "facebook-page"
        assert err(url, tmp_path) == li.MSG_FB_PAGE
    assert li.resolve("https://scontent.xx.fbcdn.net/v/a.jpg")[1] == "messenger"
    assert li.resolve("https://l.facebook.com/l.php?u=x")[1] == "direct"
    assert li.resolve("https://lm.facebook.com/l.php?u=x")[1] == "direct"
    assert li.resolve("https://xblob.example/x")[1] == "direct"
    assert net.log == []


def test_redirect_to_facebook_gets_fb_message(net, tmp_path):
    net.routes["https://example.com/r"] = httpx.Response(302, headers={"location": "https://www.facebook.com/login"})
    assert err("https://example.com/r", tmp_path) == li.MSG_FB_PAGE
    assert net.log == ["https://example.com/r"]


# ---------------------------------------------------------------- OpenList / AList

OL_HTML = b'<!doctype html><html><head><meta name="generator" content="OpenList" ><script>window.OPENLIST_CONFIG = {}</script></head><body></body></html>'
OL_PAGE = "https://ol.example.com/Files/a/H%E1%BB%93%20s%C6%A1/file.pdf"
PDF = b"%PDF-1.4 " + b"x" * 40


def _api(net, body, status=200):
    import json
    net.routes["https://ol.example.com/api/fs/get"] = httpx.Response(status, content=json.dumps(body).encode())


def test_openlist_guest_api_success_downloads_raw_url(net, tmp_path):
    net.routes[OL_PAGE] = httpx.Response(200, content=OL_HTML, headers={"content-type": "text/html"})
    _api(net, {"code": 200, "data": {"is_dir": False, "raw_url": "https://cdn.example.org/raw/file.pdf"}})
    net.routes["https://cdn.example.org/raw/file.pdf"] = httpx.Response(200, content=PDF, headers={"content-type": "application/pdf"})
    f = run(OL_PAGE, tmp_path)
    assert f.filename == "file.pdf" and f.size == len(PDF)
    assert "https://cdn.example.org/raw/file.pdf" in net.log


def test_openlist_guest_disabled_gives_login_message(net, tmp_path):
    net.routes[OL_PAGE] = httpx.Response(200, content=OL_HTML, headers={"content-type": "text/html"})
    _api(net, {"code": 401, "message": "Guest user is disabled, login please"})
    assert err(OL_PAGE, tmp_path) == li.MSG_OPENLIST
    assert "Sao chép liên kết" in li.MSG_OPENLIST and "/@s/" in li.MSG_OPENLIST


def test_openlist_request_body_unquoted_nfd_and_private_raw_url_refused(monkeypatch, tmp_path):
    import json, unicodedata, urllib.parse
    bodies = []

    def handler(req):
        if req.url.path == "/api/fs/get":
            bodies.append(json.loads(req.content))
            data = json.dumps({"code": 200, "data": {"is_dir": False, "raw_url": "http://127.0.0.1/d/x"}}).encode()
            return httpx.Response(200, stream=httpx.ByteStream(data))
        return httpx.Response(200, stream=httpx.ByteStream(OL_HTML), headers={"content-type": "text/html"})
    monkeypatch.setattr(li, "_transport", lambda: httpx.MockTransport(handler))
    q = urllib.parse.quote(unicodedata.normalize("NFD", "Hồ sơ"))
    with pytest.raises(HTTPException) as e:
        run(f"https://ol.example.com/Files/{q}/a.pdf", tmp_path)
    assert bodies == [{"path": unicodedata.normalize("NFD", "/Files/Hồ sơ/a.pdf"), "password": ""}]
    assert e.value.status_code == 400  # a raw_url on a private address is never fetched


def test_openlist_share_link_resolves_without_page(net, tmp_path):
    _api(net, {"code": 200, "data": {"name": "x.pdf", "is_dir": False, "raw_url": "https://ol.example.com/sd/9h7QLmei/"}})
    net.routes["https://ol.example.com/sd/9h7QLmei/"] = httpx.Response(
        200, content=PDF, headers={"content-type": "application/octet-stream",
                                   "content-disposition": "attachment; filename*=utf-8''H%E1%BB%93%20s%C6%A1.pdf"})
    f = run("https://ol.example.com/@s/9h7QLmei", tmp_path)
    assert f.filename == "Hồ sơ.pdf" and f.size == len(PDF)
    assert not any("/@s/" in u for u in net.log)  # the SPA page was never fetched


def test_openlist_share_folder_and_password(net, tmp_path):
    _api(net, {"code": 200, "data": {"is_dir": True}})
    assert err("https://ol.example.com/@s/abc", tmp_path) == li.MSG_OPENLIST_FOLDER
    _api(net, {"code": 403, "message": "wrong password"})
    assert err("https://ol.example.com/@s/abc", tmp_path) == li.MSG_OPENLIST_PASSWORD


def test_non_openlist_html_and_d_link_unchanged(net, tmp_path):
    net.routes["https://example.com/page"] = httpx.Response(200, content=b"<!doctype html><html><body>hi</body></html>",
                                                           headers={"content-type": "text/html"})
    assert err("https://example.com/page", tmp_path) == li.MSG_HTML
    assert not any("/api/fs/get" in u for u in net.log)
    net.routes["https://ol.example.com/d/a/b.pdf?sign=abc"] = httpx.Response(200, content=PDF, headers={"content-type": "application/pdf"})
    f = run("https://ol.example.com/d/a/b.pdf?sign=abc", tmp_path)
    assert f.filename == "b.pdf" and not any("/api/fs/get" in u for u in net.log)


@pytest.mark.parametrize("body,status,expected", [
    (b"[" * 100000, 200, "MSG_OPENLIST"),  # deeply nested JSON: RecursionError must not escape
    (b'{"code":200,"data":{"is_dir":false,"raw_url":"https://x.example/' + b"a" * 70000 + b'"}}', 200, "MSG_OPENLIST"),  # > 64 KB
    (b'{"code":200,"data":{"is_dir":false,"raw_url":"file:///etc/passwd"}}', 200, "MSG_LOCAL_URL"),
    (b'{"code":200,"data":{"is_dir":false,"raw_url":"https://cdn.example.org/f.pdf"}}', 500, "MSG_OPENLIST"),
    (b'{"code":200,"data":{"is_dir":false,"raw_url":"https://cdn.example.org/f.pdf"}}', 302, "MSG_OPENLIST"),
])
def test_openlist_api_hostile_or_failing_answers(net, tmp_path, body, status, expected):
    net.routes[OL_PAGE] = httpx.Response(200, content=OL_HTML, headers={"content-type": "text/html"})
    net.routes["https://ol.example.com/api/fs/get"] = httpx.Response(status, content=body)
    assert err(OL_PAGE, tmp_path) == getattr(li, expected)
