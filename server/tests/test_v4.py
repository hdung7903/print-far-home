"""CONTRACT-v4: link import (SSRF-safe), personal tokens, /api/share, handoff, setup API."""
import asyncio
import contextlib
import io
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from .test_flow import make_pdf
from .test_v3 import ADMIN_PW, SHARE_PW, admin_app, lan, public_app, tail  # noqa: F401


def png_bytes() -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(b, "PNG")
    return b.getvalue()


@pytest.fixture(autouse=True)
def clean4(monkeypatch):
    from app import auth, db, devicetokens
    monkeypatch.setattr(__import__("app.config", fromlist=["x"]), "COOKIE_SECURE", False)
    devicetokens.reset_rate()
    devicetokens._handoffs.clear()
    yield
    if db._conn is not None:
        db.x("DELETE FROM device_tokens")
        db.x("DELETE FROM settings WHERE key IN ('share_password','shortcut_url','shortcut_link_url','setup_done')")
        db.x("DELETE FROM jobs WHERE kind='test'")
        db.x("DELETE FROM sessions")
    devicetokens.reset_rate()
    devicetokens._handoffs.clear()
    auth.reset_limiter()


@contextlib.contextmanager
def admin():
    with tail(app=admin_app) as c:
        assert c.post("/api/login", json={"password": ADMIN_PW}).status_code == 200
        yield c


# ---------------------------------------------------------------- resolve (pure)

@pytest.mark.parametrize("url,expected,hint", [
    ("https://drive.google.com/file/d/AbC_-123/view?usp=sharing",
     "https://drive.usercontent.google.com/download?id=AbC_-123&export=download&confirm=t", "gdrive"),
    ("https://drive.google.com/open?id=AbC_-123",
     "https://drive.usercontent.google.com/download?id=AbC_-123&export=download&confirm=t", "gdrive"),
    ("https://drive.google.com/uc?id=AbC_-123&export=download",
     "https://drive.usercontent.google.com/download?id=AbC_-123&export=download&confirm=t", "gdrive"),
    ("https://docs.google.com/document/d/DOC1/edit", "https://docs.google.com/document/d/DOC1/export?format=pdf", "gdocs"),
    ("https://docs.google.com/spreadsheets/d/S_1/edit#gid=0", "https://docs.google.com/spreadsheets/d/S_1/export?format=xlsx", "gdocs"),
    ("https://docs.google.com/presentation/d/P-1/edit", "https://docs.google.com/presentation/d/P-1/export/pdf", "gdocs"),
    ("https://www.dropbox.com/s/abc/file.pdf?dl=0", "https://www.dropbox.com/s/abc/file.pdf?dl=1", "dropbox"),
    ("https://www.dropbox.com/scl/fi/xyz/f.docx?rlkey=k&dl=0", "https://www.dropbox.com/scl/fi/xyz/f.docx?rlkey=k&dl=1", "dropbox"),
    ("https://www.dropbox.com/s/abc/file.pdf", "https://www.dropbox.com/s/abc/file.pdf?dl=1", "dropbox"),
    ("https://files.zdn.vn/abc/x.pdf", "https://files.zdn.vn/abc/x.pdf", "zalo"),
    ("https://scontent.xx.fbcdn.net/v/x.jpg", "https://scontent.xx.fbcdn.net/v/x.jpg", "messenger"),
    ("https://example.com/a.pdf", "https://example.com/a.pdf", "direct"),
    # lookalikes and malicious ids are never rewritten
    ("https://drive.google.com.evil.com/file/d/ABC/view", "https://drive.google.com.evil.com/file/d/ABC/view", "direct"),
    ("https://evil.com/drive.google.com/file/d/ABC/view", "https://evil.com/drive.google.com/file/d/ABC/view", "direct"),
    ("https://docs.google.com.evil.com/document/d/ABC/edit", "https://docs.google.com.evil.com/document/d/ABC/edit", "direct"),
    ("https://notdropbox.com/s/abc/f.pdf", "https://notdropbox.com/s/abc/f.pdf", "direct"),
    ("https://evilzdn.vn/x", "https://evilzdn.vn/x", "direct"),
    ("https://evil-fbcdn.net/x", "https://evil-fbcdn.net/x", "direct"),
])
def test_resolve_table(url, expected, hint):
    from app.linkimport import resolve
    assert resolve(url) == (expected, hint)


def test_resolve_malicious_ids_and_userinfo():
    from app.linkimport import resolve
    for bad in ("https://drive.google.com/file/d/A%2FB/view", "https://drive.google.com/open?id=a%0A",
                "https://drive.google.com/open?id=a%0d%0ab", "https://drive.google.com/uc?id="):
        dl, hint = resolve(bad)
        assert "usercontent" not in dl and dl == bad
    assert resolve("https://user:pw@drive.google.com/file/d/ABC/view")[1] == "direct"
    dl, hint = resolve("https://1drv.ms/b/s!Abc")
    assert hint == "onedrive" and dl.startswith("https://api.onedrive.com/v1.0/shares/u!") and dl.endswith("/root/content")
    import base64
    enc = dl.split("u!")[1].split("/")[0]
    assert "=" not in enc and base64.urlsafe_b64decode(enc + "=" * (-len(enc) % 4)) == b"https://1drv.ms/b/s!Abc"
    assert resolve("https://1drv.ms.evil.com/x")[1] == "direct"
    assert resolve("https://onedrive.live.com/redir?x=1")[1] == "onedrive"


def test_check_url_rules():
    from fastapi import HTTPException
    from app.linkimport import check_url
    for bad in ("ftp://example.com/a", "file:///etc/passwd", "http://user:pw@example.com/a", "http://example.com:8080/a",
                "https://example.com:22/a", "javascript:alert(1)", "http:///x", "http://example.com@evil.com:81/"):
        with pytest.raises(HTTPException) as e:
            check_url(bad)
        assert e.value.status_code == 400
    check_url("https://example.com/a")
    check_url("http://example.com:80/a")
    check_url("https://example.com:443/a")


# ---------------------------------------------------------------- SSRF filter

@pytest.mark.parametrize("ip,ok", [
    ("8.8.8.8", True), ("2606:4700:4700::1111", True),
    ("127.0.0.1", False), ("10.0.0.5", False), ("172.16.0.1", False), ("192.168.1.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("100.127.255.254", False), ("0.0.0.0", False),
    ("224.0.0.1", False), ("240.0.0.1", False), ("::1", False), ("fd00::1", False), ("fe80::1", False),
    ("::ffff:127.0.0.1", False), ("::ffff:10.0.0.1", False), ("::ffff:100.64.0.1", False), ("::ffff:8.8.8.8", True),
    ("64:ff9b::7f00:1", False), ("::7f00:1", False), ("::ffff:0:808:808", False), ("fec0::1", False), ("64:ff9b:1::808:808", False), ("::808:808", False), ("::a00:1", False), ("2002:7f00:1::1", False), ("ff02::1", False),
])
def test_ip_allowed(ip, ok):
    import ipaddress
    from app.linkimport import ip_allowed
    assert ip_allowed(ipaddress.ip_address(ip)) is ok


def test_connect_time_rejection_through_backend():
    from app import linkimport
    backend = linkimport.SafeBackend()
    for host in ("127.0.0.1", "10.1.2.3", "100.64.0.9", "::ffff:127.0.0.1", "fd12::1", "::1", "169.254.169.254"):
        with pytest.raises(linkimport.BlockedAddress):
            asyncio.run(backend.connect_tcp(host, 80))
    assert asyncio.run(linkimport.resolve_public("8.8.8.8", 443)) == ["8.8.8.8"]


def test_url_route_rejects_internal_addresses():
    with admin() as a:
        for u in ("http://127.0.0.1/x.pdf", "http://10.0.0.1/x.pdf", "http://100.64.0.1/x.pdf",
                  "http://[::ffff:127.0.0.1]/x.pdf", "http://[fd00::1]/x.pdf", "http://[::1]/x.pdf",
                  "http://169.254.169.254/latest/meta-data"):
            r = a.post("/api/uploads/url", json={"url": u})
            assert r.status_code == 400 and "địa chỉ nội bộ" in r.json()["detail"], (u, r.text)
        assert a.post("/api/uploads/url", json={"url": "ftp://x/y"}).status_code == 400
        assert a.post("/api/uploads/url", json={"url": "x" * 2049}).status_code == 422
        assert a.post("/api/uploads/url", json={"url": "http://x.example:8080/a"}).status_code == 400


# ---------------------------------------------------------------- local HTTP server (positive path)

class _H(BaseHTTPRequestHandler):
    log: list = []

    def log_message(self, *a):
        pass

    def _send(self, body, ctype="application/octet-stream", extra=(), status=200, length=True):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if length:
            self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        _H.log.append((self.path, dict(self.headers)))
        p = self.path
        if p == "/doc.pdf":
            self._send(make_pdf(), "application/pdf", [("Content-Disposition",
                       "attachment; filename=\"plain.pdf\"; filename*=UTF-8''B%C3%A1o%20c%C3%A1o.pdf")])
        elif p == "/noext":
            self._send(png_bytes())
        elif p == "/ctype-only":
            self._send(make_pdf(), "application/pdf")
        elif p == "/html":
            self._send(b"<!DOCTYPE html><html><body>Sign in</body></html>", "text/html; charset=utf-8")
        elif p == "/html-lie":
            self._send(b"  <html><head></head></html>", "application/octet-stream")
        elif p == "/gone":
            self._send(b"no", "text/plain", status=403)
        elif p == "/big":
            self._send(b"\0" * (2 * 1024 * 1024))
        elif p == "/big-stream":
            self._send(b"\0" * (2 * 1024 * 1024), length=False)
        elif p == "/empty":
            self._send(b"")
        elif p == "/redir-ok":
            self._send(b"", status=302, extra=[("Location", "/doc.pdf")])
        elif p == "/redir-internal":
            self._send(b"", status=302, extra=[("Location", "http://10.0.0.1/secret.pdf")])
        elif p == "/redir-mapped":
            self._send(b"", status=302, extra=[("Location", "http://[::ffff:127.0.0.2]/x.pdf")])
        elif p == "/redir-scheme":
            self._send(b"", status=302, extra=[("Location", "file:///etc/passwd")])
        elif p == "/redir-port":
            self._send(b"", status=302, extra=[("Location", "http://127.0.0.1:22/x")])
        elif p == "/redir-loop":
            self._send(b"", status=302, extra=[("Location", "/redir-loop")])
        elif p == "/cookie":
            self._send(b"", status=302, extra=[("Location", "/doc.pdf"), ("Set-Cookie", "sid=abc; Path=/")])
        else:
            self._send(b"nope", "text/plain", status=404)


@pytest.fixture
def local(monkeypatch):
    from app import config, linkimport
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    orig = linkimport.ip_allowed
    # test-only: let the filter accept loopback; production code is untouched
    monkeypatch.setattr(linkimport, "ip_allowed", lambda ip: str(ip) == "127.0.0.1" or orig(ip))
    monkeypatch.setattr(linkimport, "ALLOWED_PORTS", (port, 80, 443))
    _H.log.clear()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()


def test_import_url_happy_path_and_names(local):
    from app import linkimport
    with admin() as a:
        r = a.post("/api/uploads/url", json={"url": local + "/doc.pdf"})
        assert r.status_code == 200, r.text
        up = r.json()["upload"]
        assert up["filename"] == "Báo cáo.pdf"  # filename* (RFC 5987) wins over filename
        assert up["pages"] == 1 and up["source_type"] == "pdf"
        assert a.get(f"/api/uploads/{up['id']}/pdf").status_code == 200
        assert _H.log[0][1]["User-Agent"] == linkimport.USER_AGENT == "PrintFarHome/2.0"
        # no extension, octet-stream: magic bytes -> .png
        r = a.post("/api/uploads/url", json={"url": local + "/noext"})
        assert r.status_code == 200 and r.json()["upload"]["filename"] == "noext.png"
        assert r.json()["upload"]["source_type"] == "image"
        # extension from Content-Type
        r = a.post("/api/uploads/url", json={"url": local + "/ctype-only"})
        assert r.json()["upload"]["filename"] == "ctype-only.pdf"
        # manual redirect followed
        assert a.post("/api/uploads/url", json={"url": local + "/redir-ok"}).status_code == 200


def test_import_url_no_cookies(local):
    with admin() as a:
        assert a.post("/api/uploads/url", json={"url": local + "/cookie"}).status_code == 200
    assert [p for p, _ in _H.log] == ["/cookie", "/doc.pdf"]
    assert not any("Cookie" in h or "cookie" in h for _, h in _H.log)


def test_import_url_redirect_guards(local):
    with admin() as a:
        for path in ("/redir-internal", "/redir-mapped"):
            r = a.post("/api/uploads/url", json={"url": local + path})
            assert r.status_code == 400 and "địa chỉ nội bộ" in r.json()["detail"], (path, r.text)
        for path in ("/redir-scheme", "/redir-port"):
            assert a.post("/api/uploads/url", json={"url": local + path}).status_code == 400, path
        r = a.post("/api/uploads/url", json={"url": local + "/redir-loop"})
        assert r.status_code == 400 and "chuyển hướng" in r.json()["detail"]
        assert len([1 for p, _ in _H.log if p == "/redir-loop"]) == 6  # first request + 5 redirects


def test_import_url_size_cap(local, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    with admin() as a:
        assert a.post("/api/uploads/url", json={"url": local + "/big"}).status_code == 413
        r = a.post("/api/uploads/url", json={"url": local + "/big-stream"})  # no Content-Length: counted while streaming
        assert r.status_code == 413 and "1 MB" in r.json()["detail"]
    left = [p for p in config.TMP_DIR.glob("*") if p.suffix in (".dl", ".part")]
    assert left == []


def test_import_url_errors_per_source(local, monkeypatch):
    from app import linkimport
    with admin() as a:
        r = a.post("/api/uploads/url", json={"url": local + "/html"})
        assert r.status_code == 400 and r.json()["detail"] == linkimport.MSG_HTML
        assert a.post("/api/uploads/url", json={"url": local + "/html-lie"}).json()["detail"] == linkimport.MSG_HTML
        assert a.post("/api/uploads/url", json={"url": local + "/empty"}).status_code == 400
        monkeypatch.setattr(linkimport, "resolve", lambda u: (u, "gdrive"))
        r = a.post("/api/uploads/url", json={"url": local + "/html"})  # Drive login / virus-scan page
        assert r.json()["detail"] == linkimport.MSG_GOOGLE and "Bất kỳ ai có đường liên kết" in r.json()["detail"]
        assert a.post("/api/uploads/url", json={"url": local + "/gone"}).json()["detail"] == linkimport.MSG_GOOGLE
        monkeypatch.setattr(linkimport, "resolve", lambda u: (u, "zalo"))
        assert a.post("/api/uploads/url", json={"url": local + "/gone"}).json()["detail"] == linkimport.MSG_ZALO_EXPIRED
        monkeypatch.setattr(linkimport, "resolve", lambda u: (u, "messenger"))
        assert a.post("/api/uploads/url", json={"url": local + "/nope"}).json()["detail"] == linkimport.MSG_MESSENGER_EXPIRED
        monkeypatch.setattr(linkimport, "resolve", lambda u: (u, "direct"))
        r = a.post("/api/uploads/url", json={"url": local + "/gone"})
        assert r.status_code == 400 and "403" in r.json()["detail"]


def test_import_url_timeout(local, monkeypatch):
    from app import linkimport
    monkeypatch.setattr(linkimport, "TOTAL_TIMEOUT", 0.0001)
    with admin() as a:
        r = a.post("/api/uploads/url", json={"url": local + "/doc.pdf"})
        assert r.status_code == 400 and "quá lâu" in r.json()["detail"]


def test_url_import_rate_limit_shared_with_share(local):
    with admin() as a:
        tok = a.post("/api/me/tokens", json={"label": "r"}).json()["token"]
        for _ in range(10):
            assert a.post("/api/uploads/url", json={"url": "ftp://x/y"}).status_code == 400
        assert a.post("/api/uploads/url", json={"url": local + "/doc.pdf"}).status_code == 429
        r = a.post("/api/share", headers={"Authorization": f"Bearer {tok}"}, data={"url": local + "/doc.pdf"})
        assert r.status_code == 429  # same owner, same bucket


# ---------------------------------------------------------------- name/type detection (unit)

def test_content_disposition_parsing():
    from app.linkimport import parse_content_disposition as p
    assert p("attachment; filename=\"a b.pdf\"") == "a b.pdf"
    assert p("attachment; filename=a.pdf") == "a.pdf"
    assert p("attachment; filename=\"x.pdf\"; filename*=UTF-8''%E2%82%AC%20rates.pdf") == "€ rates.pdf"
    assert p("attachment; filename*=utf-8''Th%E1%BB%B1c%20%C4%91%C6%A1n.docx") == "Thực đơn.docx"
    assert p("attachment; filename*=ISO-8859-1''caf%E9.pdf") == "café.pdf"
    assert p("inline") is None and p(None) is None


def _zip(tmp_path, name, files):
    f = tmp_path / name
    with zipfile.ZipFile(f, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return f


def test_type_detection(tmp_path):
    from app.linkimport import choose_filename, path_name, sniff_ext
    docx = _zip(tmp_path, "d", {"[Content_Types].xml": "<Types>application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml</Types>"})
    xlsx = _zip(tmp_path, "x", {"[Content_Types].xml": "...spreadsheetml.sheet.main+xml"})
    pptx = _zip(tmp_path, "p", {"[Content_Types].xml": "...presentationml.presentation.main+xml"})
    odt = _zip(tmp_path, "o", {"mimetype": "application/vnd.oasis.opendocument.text"})
    plain_zip = _zip(tmp_path, "z", {"a.txt": "hi"})
    assert [sniff_ext(f) for f in (docx, xlsx, pptx, odt, plain_zip)] == [".docx", ".xlsx", ".pptx", ".odt", ".zip"]
    pdf = tmp_path / "pdf"
    pdf.write_bytes(make_pdf())
    png = tmp_path / "png"
    png.write_bytes(png_bytes())
    jpg = tmp_path / "jpg"
    jpg.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 20)
    junk = tmp_path / "junk"
    junk.write_bytes(b"hello")
    assert sniff_ext(pdf) == ".pdf" and sniff_ext(png) == ".png" and sniff_ext(jpg) == ".jpg" and sniff_ext(junk) is None
    assert choose_filename(None, None, "", pdf) == "tai-ve.pdf"
    assert choose_filename(None, "download", "", docx) == "download.docx"
    assert choose_filename("Bao cao.pdf", "x", "", png) == "Bao cao.png"          # magic beats a lying extension
    assert choose_filename("photo.jpeg", None, "image/jpeg", jpg) == "photo.jpeg"
    assert choose_filename(None, "report.v2", "text/plain", junk) == "report.v2.txt"  # dotted name, type from Content-Type
    assert choose_filename("../../etc/passwd", None, "", junk) == "passwd"
    assert choose_filename(None, "a.exe", "application/octet-stream", junk) == "a.exe"  # left to the upload pipeline to reject
    assert choose_filename("notes.txt", None, "text/plain", junk) == "notes.txt"
    assert path_name("https://h/a/b%20c.pdf?x=1") == "b c.pdf" and path_name("https://h/") is None


# ---------------------------------------------------------------- tokens

def test_tokens_crud_admin_and_settings_listing():
    with admin() as a:
        assert a.get("/api/me/tokens").json() == []
        assert a.post("/api/me/tokens", json={"label": ""}).status_code == 400
        assert a.post("/api/me/tokens", json={"label": "x" * 41}).status_code == 400
        r = a.post("/api/me/tokens", json={"label": "iPhone"}).json()
        assert r["token"].startswith("pfh_") and len(r["token"]) > 40 and r["label"] == "iPhone"
        lst = a.get("/api/me/tokens").json()
        assert [t["id"] for t in lst] == [r["id"]] and set(lst[0]) == {"id", "label", "created_at", "last_used_at"}
        assert r["token"] not in a.get("/api/me/tokens").text
        allt = a.get("/api/settings/tokens").json()
        assert allt[0]["role"] == "admin" and allt[0]["id"] == r["id"]
        from app import db
        row = db.q1("SELECT * FROM device_tokens WHERE id=?", (r["id"],))
        assert row["token_sha256"] == db.sha(r["token"]) and r["token"] not in tuple(row) and row["owner"] == "admin"
        for _ in range(9):
            assert a.post("/api/me/tokens", json={"label": "t"}).status_code == 200
        assert a.post("/api/me/tokens", json={"label": "t"}).status_code == 400  # max 10
        assert a.delete(f"/api/me/tokens/{r['id']}").json() == {"ok": True}
        assert a.delete(f"/api/me/tokens/{r['id']}").status_code == 404
        other = a.get("/api/me/tokens").json()[0]["id"]
        assert a.delete(f"/api/settings/tokens/{other}").json() == {"ok": True}
        assert a.delete("/api/settings/tokens/nope").status_code == 404


def test_user_tokens_scoped_to_creating_session_and_revoked_with_share_password():
    with admin() as a, lan() as u1, lan(peer="192.168.1.51") as u2:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        for u in (u1, u2):
            assert u.post("/api/login", json={"password": SHARE_PW}).status_code == 200
        t1 = u1.post("/api/me/tokens", json={"label": "iPhone"}).json()
        assert [t["id"] for t in u1.get("/api/me/tokens").json()] == [t1["id"]]
        assert u2.get("/api/me/tokens").json() == []
        assert u2.delete(f"/api/me/tokens/{t1['id']}").status_code == 404
        assert [t["role"] for t in a.get("/api/settings/tokens").json()] == ["user"]
        # a user token is not admin's: admin's own list stays empty
        assert a.get("/api/me/tokens").json() == []
        atok = a.post("/api/me/tokens", json={"label": "adm"}).json()["token"]
        hdr = {"Authorization": f"Bearer {t1['token']}"}
        with lan() as anon:
            assert anon.post("/api/share", headers=hdr, data={"text": "no link"}).status_code == 400  # token valid
            # change share password -> user tokens revoked, admin tokens kept
            assert a.put("/api/settings/share-password", json={"password": "another-pass-1"}).status_code == 200
            assert anon.post("/api/share", headers=hdr, data={"text": "no link"}).status_code == 401
        assert [t["role"] for t in a.get("/api/settings/tokens").json()] == ["admin"]
        assert atok  # admin token untouched


def test_user_tokens_revoked_on_disable_and_revoke_users():
    from app import db
    with admin() as a, lan() as u:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        u.post("/api/login", json={"password": SHARE_PW})
        u.post("/api/me/tokens", json={"label": "a"})
        assert db.q1("SELECT COUNT(*) n FROM device_tokens WHERE role='user'")["n"] == 1
        assert a.post("/api/settings/revoke-users").json()["ok"] is True
        assert db.q1("SELECT COUNT(*) n FROM device_tokens WHERE role='user'")["n"] == 0
        u.post("/api/login", json={"password": SHARE_PW})
        u.post("/api/me/tokens", json={"label": "a"})
        a.delete("/api/settings/share-password")
        assert db.q1("SELECT COUNT(*) n FROM device_tokens WHERE role='user'")["n"] == 0


# ---------------------------------------------------------------- /api/share + handoff

def _token_for(client, label="t"):
    return client.post("/api/me/tokens", json={"label": label}).json()["token"]


def test_share_file_admin_and_handoff_session():
    with admin() as a:
        tok = _token_for(a)
        hdr = {"Authorization": f"Bearer {tok}"}
        with tail(app=admin_app) as bare:  # no cookie at all
            r = bare.post("/api/share", headers=hdr, files={"file": ("x.pdf", make_pdf(), "application/pdf")})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["upload"]["pages"] == 1 and body["open_url"].startswith("http://100.100.1.1/s/")
            handoff = body["open_url"].rsplit("/s/", 1)[1]
            assert len(handoff) >= 30
            lastused = a.get("/api/me/tokens").json()[0]["last_used_at"]
            assert lastused is not None
            # handoff on the admin channel opens an admin session
            fresh = tail(app=admin_app)
            g = fresh.get(f"/s/{handoff}", follow_redirects=False)
            assert g.status_code == 303 and g.headers["location"] == f"/#/print?upload={body['upload']['id']}"
            assert fresh.get("/api/me").json()["role"] == "admin"
            assert fresh.get(f"/api/uploads/{body['upload']['id']}").status_code == 200
            g2 = tail(app=admin_app).get(f"/s/{handoff}", follow_redirects=False)  # single use
            assert g2.status_code == 303 and g2.headers["location"] == "/#/print?share_error=expired"
            assert "set-cookie" not in g2.headers
            fresh.close()


def test_share_user_token_flow_and_session_cookies():
    from app import auth
    with admin() as a, lan() as u:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        u.post("/api/login", json={"password": SHARE_PW})
        tok = _token_for(u, "iPhone")
        hdr = {"Authorization": f"Bearer {tok}"}
        with lan(peer="192.168.1.77") as bare:
            r = bare.post("/api/share", headers=hdr, files={"file": ("x", png_bytes(), "image/png")})  # no extension
            assert r.status_code == 200, r.text
            up, open_url = r.json()["upload"], r.json()["open_url"]
            assert up["filename"] == "x.png" and open_url.startswith("https://print.example.com/s/")
            h = open_url.rsplit("/s/", 1)[1]
            # text containing a URL goes through the importer (internal address -> rejected)
            r = bare.post("/api/share", headers=hdr, data={"text": "xem http://127.0.0.1/a.pdf nhé"})
            assert r.status_code == 400 and "nội bộ" in r.json()["detail"]
            assert bare.post("/api/share", headers=hdr).status_code == 400
        with lan(peer="192.168.1.88") as phone:
            g = phone.get(f"/s/{h}", follow_redirects=False)
            assert g.status_code == 303 and g.headers["location"] == f"/#/print?upload={up['id']}"
            assert phone.cookies.get(auth.USER_COOKIE) and phone.cookies.get(auth.CLIENT_COOKIE)
            assert phone.cookies.get(auth.ADMIN_COOKIE) is None
            me = phone.get("/api/me").json()
            assert me["role"] == "user" and me["public_url"] == "https://print.example.com"
            assert phone.get(f"/api/uploads/{up['id']}").status_code == 200  # owner = tok:<id>
            assert u.get(f"/api/uploads/{up['id']}").status_code == 404      # other browser session: not theirs
            assert phone.get("/api/settings").status_code == 404
            # revoking the token also drops the sessions it opened
            tid = u.get("/api/me/tokens").json()[0]["id"]
            u.delete(f"/api/me/tokens/{tid}")
            assert phone.get("/api/me").status_code == 401


def test_share_wrong_channel_and_missing_token():
    with admin() as a, lan() as u:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        u.post("/api/login", json={"password": SHARE_PW})
        user_tok, admin_tok = _token_for(u), _token_for(a)
        f = {"file": ("x.pdf", make_pdf(), "application/pdf")}
        with lan() as p, tail(app=admin_app) as ad:
            assert p.post("/api/share", headers={"Authorization": f"Bearer {admin_tok}"}, files=f).status_code == 401
            assert ad.post("/api/share", headers={"Authorization": f"Bearer {user_tok}"}, files=f).status_code == 401
            assert p.post("/api/share", files=f).status_code == 401
            assert p.post("/api/share", headers={"Authorization": "Bearer pfh_bogus"}, files=f).status_code == 401
            assert p.post("/api/share", headers={"Authorization": "Basic abc"}, files=f).status_code == 401
            # a session cookie is not enough
            assert u.post("/api/share", files=f).status_code == 401
            assert p.post("/api/share", headers={"Authorization": f"Bearer {user_tok}"}, files=f).status_code == 200


def test_share_bearer_checked_before_body_is_read():
    from app.main import public_app as pub
    called = []

    async def go(headers):
        async def receive():
            called.append(1)
            return {"type": "http.request", "body": b"x" * 10, "more_body": False}
        sent = []

        async def send(m):
            sent.append(m)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
                 "path": "/api/share", "raw_path": b"/api/share", "query_string": b"", "client": ("192.168.1.50", 1),
                 "server": ("192.168.1.2", 80),
                 "headers": [(b"content-type", b"multipart/form-data; boundary=x"), (b"content-length", b"10"), *headers]}
        await pub(scope, receive, send)
        return sent[0]["status"]
    assert asyncio.run(go([])) == 401
    assert asyncio.run(go([(b"authorization", b"Bearer pfh_nope")])) == 401
    assert called == []


def test_share_body_limit_is_upload_sized(monkeypatch):
    from app import config
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 1)
    with admin() as a:
        hdr = {"Authorization": f"Bearer {_token_for(a)}"}
        with tail(app=admin_app) as bare:
            assert bare.post("/api/share", headers=hdr, content=b"x" * (3 * 1024 * 1024),
                             ).status_code == 413
            # larger than the 64 KB small-request limit but under the upload limit is accepted by the guard
            r = bare.post("/api/share", headers=hdr, data={"text": "a" * 200_000})
            assert r.status_code == 400  # no link in text (not 413)


def test_share_url_via_local_server(local):
    with admin() as a:
        hdr = {"Authorization": f"Bearer {_token_for(a)}"}
        r = a.post("/api/share", headers=hdr, data={"url": local + "/doc.pdf"})
        assert r.status_code == 200 and r.json()["upload"]["pages"] == 1
        r = a.post("/api/share", headers=hdr, data={"text": f"Tài liệu: {local}/doc.pdf."})  # trailing dot trimmed
        assert r.status_code == 200
        # file wins over url
        r = a.post("/api/share", headers=hdr, data={"url": local + "/gone"},
                   files={"file": ("f.pdf", make_pdf(), "application/pdf")})
        assert r.status_code == 200 and r.json()["upload"]["filename"] == "f.pdf"


def test_handoff_expiry():
    from app import devicetokens
    h = devicetokens.new_handoff("admin", "admin", "up1")
    devicetokens._handoffs[h]["exp"] = time.time() - 1
    assert devicetokens.take_handoff(h, "admin") is None
    h = devicetokens.new_handoff("tok:x", "user", "up1")
    assert devicetokens.take_handoff(h, "admin") is None  # wrong channel role consumes it
    assert devicetokens.take_handoff(h, "user") is None
    h = devicetokens.new_handoff("tok:x", "user", "up1")
    assert devicetokens.take_handoff(h, "user")["upload_id"] == "up1" and devicetokens.take_handoff(h, "user") is None
    with tail(app=admin_app) as c:
        h = devicetokens.new_handoff("admin", "admin", "u")
        devicetokens._handoffs[h]["exp"] = time.time() - 1
        r = c.get(f"/s/{h}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/#/print?share_error=expired"
        assert c.get("/s/garbage", follow_redirects=False).headers["location"] == "/#/print?share_error=expired"
        # role mismatch: user handoff opened on the admin channel
        h = devicetokens.new_handoff("tok:x", "user", "u")
        assert c.get(f"/s/{h}", follow_redirects=False).headers["location"] == "/#/print?share_error=expired"
        assert c.get("/api/me").status_code == 401


# ---------------------------------------------------------------- me / shortcut / setup

def test_shortcut_url_validation_and_me():
    with admin() as a, lan() as u:
        assert a.get("/api/me").json()["shortcut_url"] is None
        good = "https://www.icloud.com/shortcuts/0123abcdef0123456789abcdef012345"
        assert a.put("/api/settings/shortcut-url", json={"url": good}).json()["shortcut_url"] == good
        for bad in ("http://www.icloud.com/shortcuts/0123abcdef", "https://www.icloud.com.evil.com/shortcuts/0123abcdef",
                    "https://evil.com/https://www.icloud.com/shortcuts/0123abcdef", "https://www.icloud.com/shortcuts/abc",
                    "https://www.icloud.com/shortcuts/0123abcdef?x=1", "https://www.icloud.com/shortcuts/0123abcdef/../x",
                    "javascript:alert(1)", "https://icloud.com/shortcuts/0123abcdef"):
            assert a.put("/api/settings/shortcut-url", json={"url": bad}).status_code == 400, bad
        me = a.get("/api/me").json()
        assert me["shortcut_url"] == good and me["public_url"] == "https://print.example.com"
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        u.post("/api/login", json={"password": SHARE_PW})
        assert u.get("/api/me").json()["shortcut_url"] == good
        assert a.put("/api/settings/shortcut-url", json={"url": ""}).json()["shortcut_url"] is None
        assert a.get("/api/me").json()["shortcut_url"] is None


def test_shortcut_link_url_validation_me_and_backup():
    with admin() as a, lan() as u:
        assert a.get("/api/me").json()["shortcut_link_url"] is None
        good = "https://www.icloud.com/shortcuts/fedcba9876543210"
        file_url = "https://www.icloud.com/shortcuts/0123abcdef0123456789"
        assert a.put("/api/settings/shortcut-link-url", json={"url": good}).json()["shortcut_link_url"] == good
        for bad in ("http://www.icloud.com/shortcuts/0123abcdef", "https://www.icloud.com.evil.com/shortcuts/0123abcdef",
                    "https://www.icloud.com/shortcuts/abc", "https://www.icloud.com/shortcuts/0123abcdef?x=1", "javascript:alert(1)"):
            assert a.put("/api/settings/shortcut-link-url", json={"url": bad}).status_code == 400, bad
        # independent from the "In file" link
        a.put("/api/settings/shortcut-url", json={"url": file_url})
        me = a.get("/api/me").json()
        assert me["shortcut_url"] == file_url and me["shortcut_link_url"] == good
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        u.post("/api/login", json={"password": SHARE_PW})
        assert u.get("/api/me").json()["shortcut_link_url"] == good
        assert u.put("/api/settings/shortcut-link-url", json={"url": ""}).status_code == 404  # admin channel only
        # backup round trip
        assert a.get("/api/backup?secrets=0").json()["settings"]["shortcut_link_url"] == good
        assert a.put("/api/settings/shortcut-link-url", json={"url": ""}).json()["shortcut_link_url"] is None
        assert a.get("/api/me").json()["shortcut_link_url"] is None
        assert a.get("/api/me").json()["shortcut_url"] == file_url


def test_setup_status_and_done():
    from app import db
    with admin() as a:
        s = a.get("/api/setup/status").json()
        assert set(s) == {"done", "agents_online", "printers", "brother_printers", "share_enabled", "public_url",
                          "public_url_https", "test_print_ok", "shortcut_url_set"}
        assert s["done"] is False and s["test_print_ok"] is False and s["public_url_https"] is True
        assert s["share_enabled"] is False and s["shortcut_url_set"] is False
        now = time.time()
        db.x("INSERT INTO jobs(id,kind,filename,agent_id,printer_id,options_json,status,created_at,updated_at) "
             "VALUES('tp1','test','t','local','p','{}','completed',?,?)", (now, now))
        a.put("/api/settings/shortcut-url", json={"url": "https://www.icloud.com/shortcuts/0123abcdef"})
        s = a.get("/api/setup/status").json()
        assert s["test_print_ok"] is True and s["shortcut_url_set"] is True
        assert a.post("/api/setup/done").json() == {"ok": True}
        assert a.get("/api/setup/status").json()["done"] is True


def test_new_admin_routes_404_on_print_channel():
    with admin() as a, lan() as u:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
        u.post("/api/login", json={"password": SHARE_PW})
        tid = a.post("/api/me/tokens", json={"label": "x"}).json()["id"]
        for method, path in (("get", "/api/setup/status"), ("post", "/api/setup/done"),
                             ("get", "/api/settings/tokens"), ("delete", f"/api/settings/tokens/{tid}"),
                             ("put", "/api/settings/shortcut-url"), ("put", "/api/settings/shortcut-link-url")):
            r = u.request(method.upper(), path, json={"url": ""})
            assert r.status_code == 404 and r.json() == {"detail": "Không tìm thấy"}, (method, path)
        with lan() as anon:  # not even logged in: still 404 (the route does not exist here)
            assert anon.get("/api/setup/status").status_code == 404
        with tail(app=admin_app) as anon_admin:
            assert anon_admin.get("/api/setup/status").status_code == 401


def test_is_admin_path_covers_new_routes():
    from app import auth
    for p in ("/api/setup/status", "/api/setup/done", "/api/setup", "/api/settings/tokens", "/api/settings/tokens/x",
              "/api/settings/shortcut-url", "/api/settings/shortcut-link-url"):
        assert auth.is_admin_path(p), p
    for p in ("/api/me/tokens", "/api/share", "/api/uploads/url"):
        assert not auth.is_admin_path(p), p


# ---------------------------------------------------------------- static assets

def test_sw_and_manifest_headers_and_spa_fallback(tmp_path, monkeypatch):
    from app import config
    (tmp_path / "index.html").write_text("<html>app</html>")
    (tmp_path / "sw.js").write_text("self.addEventListener('fetch',()=>{})")
    (tmp_path / "manifest.webmanifest").write_text("{}")
    (tmp_path / "icon.png").write_bytes(png_bytes())
    monkeypatch.setattr(config, "WEB_DIST", tmp_path)
    with lan() as c:
        r = c.get("/sw.js")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and "javascript" in r.headers["content-type"]
        for path in ("/", "/sw.js", "/manifest.webmanifest"):
            get, head = c.get(path), c.head(path)
            assert head.status_code == get.status_code == 200
            for header in ("content-type", "cache-control", "content-security-policy", "x-content-type-options"):
                if header in get.headers:
                    assert head.headers[header] == get.headers[header]
        r = c.get("/manifest.webmanifest")
        assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
        assert c.get("/icon.png").headers["content-type"] == "image/png"
        for path in ("/share-target", "/print", "/some/deep/route"):
            r = c.get(path)
            assert r.status_code == 200 and r.text == "<html>app</html>", path
        r = c.post("/share-target", follow_redirects=False)  # service worker not active yet
        assert r.status_code == 303 and r.headers["location"] == "/#/print"
        assert c.get("/api/nothing").status_code in (401, 404)


def test_unresolvable_host_is_a_friendly_400(monkeypatch):
    import asyncio
    import socket
    async def boom(self, *a, **k):
        raise socket.gaierror(-2, "Name or service not known")
    monkeypatch.setattr(asyncio.BaseEventLoop, "getaddrinfo", boom)
    with admin() as a:
        r = a.post("/api/uploads/url", json={"url": "https://nope.invalid/x.pdf"})
        assert r.status_code == 400 and r.json()["detail"] == "Không kết nối được tới link này"


def test_guest_rate_bucket_token_mint_refused_and_global_cap(local, monkeypatch):
    from app import devicetokens
    from app import routes
    with admin() as a:
        a.put("/api/settings/share-password", json={"password": SHARE_PW})
    g1, g2 = lan(), lan(peer="192.168.1.51")
    for g in (g1, g2):
        assert g.post("/api/login", json={"password": SHARE_PW}).status_code == 200
    devicetokens.reset_rate()
    assert routes._rate_key("abc123") == "guest" and routes._rate_key("tok:1") == "guest"
    assert routes._rate_key("p:1") == "p:1" and routes._rate_key("admin") == "admin"
    for _ in range(5):
        assert g1.post("/api/uploads/url", json={"url": "ftp://x/y"}).status_code == 400
    for _ in range(5):
        assert g2.post("/api/uploads/url", json={"url": "ftp://x/y"}).status_code == 400
    assert g1.post("/api/uploads/url", json={"url": "ftp://x/y"}).status_code == 429  # shared guest bucket
    # guest tokens cannot mint more tokens
    tid, tok = devicetokens.create("user", "someone", "t")
    p = {"owner": f"tok:{tid}", "role": "user"}
    with pytest.raises(Exception) as e:
        routes.create_my_token(routes.TokenBody(label="x"), p)
    assert getattr(e.value, "status_code", None) == 403
    # global per-minute cap
    devicetokens.reset_rate()
    monkeypatch.setattr(routes, "IMPORT_GLOBAL_PER_MIN", 2)
    with admin() as a:
        codes = [a.post("/api/uploads/url", json={"url": local + "/doc.pdf"}).status_code for _ in range(4)]
    assert 429 in codes and codes[0] != 429
