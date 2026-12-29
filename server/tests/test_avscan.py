"""ClamAV (clamd INSTREAM) scanning, executable blocking and PDF sanitising. A fake clamd runs on 127.0.0.1:<ephemeral>."""
import io
import socket
import struct
import threading
import time
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException

from .test_flow import make_pdf  # noqa: E402  (sets the test env before app.config is imported)
from .test_archives import needs_bsdtar  # noqa: E402
from .test_v4 import admin  # noqa: E402,F401
from .test_v5 import clean  # noqa: E402,F401  (autouse fixture: cookies, notify, db)
from .test_v6 import feed, link, msg, tg  # noqa: E402,F401  (tg is a fixture)
from app import archivework, audit, avscan, db, devicetokens, routes  # noqa: E402

# EICAR test string, assembled at runtime so the repository never contains it verbatim.
EICAR = (b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" + b"!$H+H*")
SIG = "Win.Test.EICAR_HDB-1"


class FakeClamd:
    """Speaks just enough clamd: zINSTREAM (+ size limit), zVERSION. behaviour: normal | error | drop | slow."""

    def __init__(self, limit: int = 1 << 30, behaviour: str = "normal"):
        self.limit, self.behaviour = limit, behaviour
        self.reply = None
        self.scans = 0
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def close(self):
        try:
            self.srv.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.srv.close()
        except OSError:
            pass

    def _loop(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    @staticmethod
    def _rd(c, n):
        b = b""
        while len(b) < n:
            d = c.recv(n - len(b))
            if not d:
                raise EOFError
            b += d
        return b

    def _serve(self, c):
        try:
            cmd = b""
            while not cmd.endswith(b"\0"):
                cmd += self._rd(c, 1)
            if cmd == b"zVERSION\0":
                c.sendall(b"ClamAV 1.4.1/27500/Mon Dec 29 07:25:18 2026\0")
            elif cmd == b"zINSTREAM\0":
                self.scans += 1
                if self.behaviour == "drop":
                    return
                data = b""
                while True:
                    n = struct.unpack("!I", self._rd(c, 4))[0]
                    if n == 0:
                        break
                    data += self._rd(c, n)
                    if len(data) > self.limit:
                        c.sendall(b"INSTREAM size limit exceeded. ERROR\0")
                        return
                if self.behaviour == "hang":
                    time.sleep(30)
                    return
                if self.behaviour == "slow":
                    time.sleep(1)
                if self.reply:
                    c.sendall(self.reply)
                elif self.behaviour == "error":
                    c.sendall(b"stream: lstat() failed. ERROR\0")
                elif EICAR in data:
                    c.sendall(f"stream: {SIG} FOUND\0".encode())
                else:
                    c.sendall(b"stream: OK\0")
        except (EOFError, OSError):
            pass
        finally:
            c.close()


@pytest.fixture
def clamd(monkeypatch):
    from app import notify
    f = FakeClamd()
    monkeypatch.setenv("CLAMD_HOST", "127.0.0.1")
    monkeypatch.setenv("CLAMD_PORT", str(f.port))
    monkeypatch.setenv("AV_MODE", "required")
    monkeypatch.setenv("AV_TIMEOUT", "5")
    f.alerts = []
    monkeypatch.setattr(notify, "emit", lambda *a, **k: f.alerts.append(a) or True)
    devicetokens.reset_rate()
    if db._conn is None:
        db.init()
    db.x("DELETE FROM audit")
    db.x("DELETE FROM uploads")
    yield f
    f.close()


def actions():
    return [r["action"] for r in db.q("SELECT action FROM audit ORDER BY id") if r["action"] != "login"]


def post(c, data, name="a.pdf"):
    return c.post("/api/uploads", files={"file": (name, data, "application/octet-stream")})


def tmp_leftovers():
    from app import config
    return [p.name for p in config.TMP_DIR.glob("*")]


# ---------------------------------------------------------------- parsing + modes

def test_parse_reply():
    assert avscan.parse_reply("stream: OK\0").status == "clean"
    r = avscan.parse_reply(f"stream: {SIG} FOUND\0")
    assert (r.status, r.signature) == ("found", SIG)
    for bad in ("INSTREAM size limit exceeded. ERROR\0", "", "garbage", "stream: lstat() failed. ERROR"):
        assert avscan.parse_reply(bad).status == "error"


def test_mode_defaults(monkeypatch):
    monkeypatch.delenv("AV_MODE", raising=False)
    monkeypatch.delenv("CLAMD_HOST", raising=False)
    assert avscan.mode() == "off"
    monkeypatch.setenv("CLAMD_HOST", "clamav")
    assert avscan.mode() == "required"
    monkeypatch.setenv("AV_MODE", "warn")
    assert avscan.mode() == "warn"
    monkeypatch.setenv("AV_MODE", "nonsense")
    assert avscan.mode() == "required"


def test_off_does_not_touch_network(monkeypatch):
    monkeypatch.setenv("AV_MODE", "off")
    monkeypatch.setenv("CLAMD_HOST", "127.0.0.1")
    monkeypatch.setenv("CLAMD_PORT", "1")  # nothing listens
    with admin() as a:
        assert post(a, make_pdf()).status_code == 200


# ---------------------------------------------------------------- upload paths

def test_clean_upload_passes(clamd):
    with admin() as a:
        r = post(a, make_pdf())
        assert r.status_code == 200 and clamd.scans == 1
    assert actions() == []


def test_eicar_blocked_deleted_audited_alerted(clamd):
    before = set(tmp_leftovers())
    with admin() as a:
        r = post(a, EICAR, "doc.pdf")
        assert r.status_code == 422
        assert r.json()["detail"] == f"File bị chặn vì có mã độc ({SIG}). Không in file này."
        assert db.q("SELECT * FROM uploads") == []
    assert set(tmp_leftovers()) == before
    assert actions() == ["av_block"]
    assert len(clamd.alerts) == 1 and SIG in clamd.alerts[0][2]


def test_eicar_inside_pdf_wrapper_blocked(clamd):
    with admin() as a:
        assert post(a, make_pdf() + b"\n%" + EICAR, "ok.pdf").status_code == 422


def test_scan_error_required_rejects(clamd):
    clamd.behaviour = "error"
    before = set(tmp_leftovers())
    with admin() as a:
        r = post(a, make_pdf())
        assert r.status_code == 503 and r.json()["detail"] == "Chưa quét virus được, thử lại sau ít phút."
        assert db.q("SELECT * FROM uploads") == []
    assert set(tmp_leftovers()) == before and actions() == ["av_error"]


def test_size_limit_exceeded_is_failure_not_clean(clamd):
    clamd.limit = 100
    with admin() as a:
        assert post(a, make_pdf()).status_code == 503
        assert db.q("SELECT * FROM uploads") == []
    clamd.limit = 1 << 30
    with admin() as a:
        assert post(a, make_pdf()).status_code == 200


@pytest.mark.parametrize("mode,code", [("required", 503), ("warn", 200), ("off", 200)])
def test_unreachable_per_mode(monkeypatch, mode, code):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nobody listens here now
    monkeypatch.setenv("CLAMD_HOST", "127.0.0.1")
    monkeypatch.setenv("CLAMD_PORT", str(port))
    monkeypatch.setenv("AV_MODE", mode)
    monkeypatch.setenv("AV_TIMEOUT", "2")
    if db._conn is None:
        db.init()
    db.x("DELETE FROM audit")
    db.x("DELETE FROM uploads")
    sent = []
    monkeypatch.setattr(avscan.notify, "emit", lambda *a, **k: sent.append(a[0]))
    with admin() as a:
        assert post(a, make_pdf()).status_code == code
        assert len(db.q("SELECT * FROM uploads")) == (0 if code == 503 else 1)
    assert actions() == {"required": ["av_error"], "warn": ["av_warn"], "off": []}[mode]
    assert sent == ([] if mode == "off" else ["av_down"])  # warn mode too: files pass unscanned
    db.x("DELETE FROM uploads")


def test_dropped_connection_is_failure(clamd):
    clamd.behaviour = "drop"
    with admin() as a:
        assert post(a, make_pdf()).status_code == 503


def test_warn_mode_still_blocks_infected(clamd, monkeypatch):
    monkeypatch.setenv("AV_MODE", "warn")
    with admin() as a:
        assert post(a, EICAR, "x.pdf").status_code == 422


def test_status_and_hubcheck(clamd, monkeypatch):
    st = avscan.status()
    assert st["ok"] and st["version"] == "ClamAV 1.4.1" and st["db_version"] == 27500 and "2026" in st["db_date"]
    from app import hubchecks
    c = hubchecks._antivirus()
    assert c["status"] == "ok" and "Quét virus: bật" in c["detail"] and "ClamAV 1.4.1" in c["detail"]
    with admin() as a:
        j = a.get("/api/settings/antivirus").json()
        assert j["mode"] == "required" and j["ok"] is True
    monkeypatch.setenv("AV_MODE", "off")
    assert avscan.status()["enabled"] is False and "tắt" in hubchecks._antivirus()["detail"]
    monkeypatch.setenv("AV_MODE", "required")
    clamd.close()
    st = avscan.status()
    assert st["ok"] is False and st["error"] and hubchecks._antivirus()["status"] == "fail"


# ---------------------------------------------------------------- other ingest sources

def test_link_import_scanned(clamd, monkeypatch):
    from app import linkimport
    monkeypatch.setattr(linkimport, "check_url", lambda u: None)

    async def fake_fetch(url, dest):
        dest.write_bytes(EICAR)
        return linkimport.Fetched("bao-cao.pdf", len(EICAR), "")
    monkeypatch.setattr(linkimport, "fetch", fake_fetch)
    with admin() as a:
        r = a.post("/api/uploads/url", json={"url": "https://example.com/bao-cao.pdf"})
        assert r.status_code == 422 and "mã độc" in r.json()["detail"]
        assert db.q("SELECT * FROM uploads") == []
    assert "av_block" in actions()


def test_share_handoff_scanned(clamd):
    from app.main import admin_app
    from .test_v3 import tail
    with admin() as a:
        tok = a.post("/api/me/tokens", json={"label": "av"}).json()["token"]
        with tail(app=admin_app) as bare:
            r = bare.post("/api/share", headers={"Authorization": f"Bearer {tok}"},
                          files={"file": ("x.pdf", EICAR, "application/pdf")})
            assert r.status_code == 422 and "mã độc" in r.json()["detail"]
            ok = bare.post("/api/share", headers={"Authorization": f"Bearer {tok}"},
                           files={"file": ("x.pdf", make_pdf(), "application/pdf")})
            assert ok.status_code == 200


def test_telegram_file_scanned(clamd, tg):
    from .test_v5 import admin as admin5
    with admin5() as a:
        link(a, tg)
        tg.files["docs/f.pdf"] = EICAR
        feed(msg(document={"file_id": "F", "file_name": "bai.pdf"}))
        assert "mã độc" in tg.last_text() and db.q("SELECT * FROM uploads") == []
        tg.files["docs/f.pdf"] = make_pdf()
        feed(msg(document={"file_id": "F", "file_name": "bai.pdf"}))
        assert len(db.q("SELECT * FROM uploads")) == 1
    assert actions().count("av_block") == 1


# ---------------------------------------------------------------- archives

def zipbytes(members: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members.items():
            z.writestr(n, d)
    return b.getvalue()


@needs_bsdtar
def test_archive_with_infected_member_blocks_all(clamd):
    z = zipbytes({"a-ok.pdf": make_pdf(), "b-bad.pdf": EICAR + b"\0" * 10})
    with admin() as a:
        r = post(a, z, "gui.zip")
        assert r.status_code == 422 and "mã độc" in r.json()["detail"]
        assert db.q("SELECT * FROM uploads") == []
    assert clamd.scans == 3  # the archive itself, then both members (first one was clean, then removed)


@needs_bsdtar
def test_archive_clean_members_each_scanned(clamd):
    z = zipbytes({"a.pdf": make_pdf(), "b.pdf": make_pdf()})
    with admin() as a:
        r = post(a, z, "ok.zip")
        assert r.status_code == 200 and r.json()["upload"]["archive"]["added"] == 2
    assert clamd.scans == 3


@needs_bsdtar
def test_archive_scan_unavailable_blocks(clamd):
    clamd.behaviour = "error"
    with admin() as a:
        assert post(a, zipbytes({"a.pdf": make_pdf()}), "ok.zip").status_code == 503


# ---------------------------------------------------------------- executables

@pytest.mark.parametrize("head", [b"MZ\x90\x00" + b"\0" * 60, b"\x7fELF\x02\x01\x01" + b"\0" * 60,
                                  b"\xcf\xfa\xed\xfe" + b"\0" * 60, b"\xca\xfe\xba\xbe" + b"\0" * 60,
                                  b"#!/bin/sh\nrm -rf /\n", b"L\x00\x00\x00\x01\x14\x02\x00" + b"\0" * 60])
def test_exec_content_blocked_whatever_the_name(head):
    with admin() as a:
        for name in ("hoa-don.pdf", "anh.png", "x.jpg"):
            r = post(a, head, name)
            assert r.status_code == 422 and r.json()["detail"] == "File chạy được (exe, script…) không được phép in."
        assert db.q("SELECT * FROM uploads") == []


@pytest.mark.parametrize("name", ["hoa-don.pdf.exe", "setup.EXE", "a.bat", "run.cmd", "x.ps1", "a.vbs", "b.js", "b.jse",
                                  "c.hta", "d.jar", "e.apk", "f.msi", "g.lnk", "h.iso", "i.com", "j.dll", "k.scr"])
def test_exec_names_blocked(name):
    with admin() as a:
        r = post(a, b"hello", name)
        assert r.status_code == 422 and "chạy được" in r.json()["detail"]


def test_exec_helpers():
    assert archivework.is_exec_name("hoa-don.pdf.exe") and not archivework.is_exec_name("hoa-don.pdf")
    assert archivework.is_exec_head(b"MZ..") and not archivework.is_exec_head(b"%PDF-1.4")


@needs_bsdtar
@pytest.mark.parametrize("member", ["hoa-don.pdf.exe", "run.bat", "sub/x.js", "a.lnk"])
def test_archive_with_exec_name_blocked(member):
    with admin() as a:
        r = post(a, zipbytes({"ok.pdf": make_pdf(), member: b"text"}), "g.zip")
        assert r.status_code == 422 and "chạy được" in r.json()["detail"]
        assert db.q("SELECT * FROM uploads") == []


@needs_bsdtar
def test_archive_member_with_exec_magic_blocked():
    with admin() as a:
        r = post(a, zipbytes({"ok.pdf": make_pdf(), "fake.pdf": b"MZ" + b"\0" * 100}), "g.zip")
        assert r.status_code == 422 and db.q("SELECT * FROM uploads") == []


# ---------------------------------------------------------------- PDF sanitiser

def evil_pdf() -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import (ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject, TextStringObject)
    w = PdfWriter()
    for i in range(3):
        w.add_blank_page(200, 300)
    from pypdf.generic import DecodedStreamObject
    st = DecodedStreamObject()
    st.set_data(b"BT /F1 12 Tf 20 150 Td (Xin chao PFHTEXT) Tj ET")
    w.pages[0][NameObject("/Contents")] = w._add_object(st)
    f = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                          NameObject("/BaseFont"): NameObject("/Helvetica")})
    w.pages[0][NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): w._add_object(f)})})

    def js(code):
        return DictionaryObject({NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject(code)})
    w._root_object[NameObject("/OpenAction")] = w._add_object(js("app.alert(1)"))
    w._root_object[NameObject("/AA")] = DictionaryObject({NameObject("/WC"): js("x")})
    w.pages[0][NameObject("/AA")] = DictionaryObject({NameObject("/O"): js("y")})
    ef = DecodedStreamObject()
    ef.set_data(b"MZ evil")
    fs = DictionaryObject({NameObject("/Type"): NameObject("/Filespec"), NameObject("/F"): TextStringObject("evil.exe"),
                           NameObject("/EF"): DictionaryObject({NameObject("/F"): w._add_object(ef)})})
    w._root_object[NameObject("/Names")] = DictionaryObject({
        NameObject("/EmbeddedFiles"): DictionaryObject({NameObject("/Names"): ArrayObject([TextStringObject("evil.exe"), w._add_object(fs)])}),
        NameObject("/JavaScript"): DictionaryObject({NameObject("/Names"): ArrayObject([TextStringObject("j"), w._add_object(js("z"))])})})
    launch = DictionaryObject({NameObject("/S"): NameObject("/Launch"), NameObject("/F"): TextStringObject("cmd.exe")})
    link = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                             NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(50), NumberObject(50)]),
                             NameObject("/A"): launch, NameObject("/AA"): DictionaryObject({NameObject("/E"): js("q")})})
    uri = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                            NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(60), NumberObject(50), NumberObject(90)]),
                            NameObject("/A"): DictionaryObject({NameObject("/S"): NameObject("/URI"), NameObject("/URI"): TextStringObject("https://example.com/")})})
    att = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/FileAttachment"),
                            NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(5), NumberObject(5)]),
                            NameObject("/FS"): fs})
    rich = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/RichMedia"),
                             NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(5), NumberObject(5)])})
    w.pages[0][NameObject("/Annots")] = ArrayObject([w._add_object(x) for x in (link, uri, att, rich)])
    sub = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                            NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(5), NumberObject(5)]),
                            NameObject("/A"): DictionaryObject({NameObject("/S"): NameObject("/SubmitForm"), NameObject("/F"): TextStringObject("http://evil/")})})
    imp = DictionaryObject({NameObject("/S"): NameObject("/ImportData"), NameObject("/F"): TextStringObject("x.fdf")})
    gtr = DictionaryObject({NameObject("/S"): NameObject("/GoToR"), NameObject("/F"): TextStringObject("other.pdf")})
    gte = DictionaryObject({NameObject("/S"): NameObject("/GoToE"), NameObject("/T"): DictionaryObject()})
    annots = [sub]
    for act in (imp, gtr, gte):
        annots.append(DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                                        NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(5), NumberObject(5)]),
                                        NameObject("/A"): act}))
    w.pages[1][NameObject("/Annots")] = ArrayObject([w._add_object(x) for x in annots])
    w._root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/XFA"): ArrayObject([TextStringObject("t"), w._add_object(ef)]),
                                                                NameObject("/Fields"): ArrayObject()})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


FORBIDDEN = (b"/JavaScript", b"/JS", b"/OpenAction", b"/AA", b"/Launch", b"/SubmitForm", b"/ImportData", b"/GoToR",
             b"/GoToE", b"/EmbeddedFile", b"/EF", b"/RichMedia", b"/XFA", b"/FileAttachment")


def test_evil_fixture_really_has_active_content():
    raw = evil_pdf()
    for k in FORBIDDEN:
        assert k in raw, k


def pdf_text(path):
    from pypdf import PdfReader
    return [p.extract_text() for p in PdfReader(str(path)).pages]


def test_sanitize_file_strips_everything(tmp_path):
    from app import pdfprep
    p = tmp_path / "e.pdf"
    p.write_bytes(evil_pdf())
    before = pdf_text(p)
    pages, orient = pdfprep.sanitize_file(p)
    raw = p.read_bytes()
    for k in FORBIDDEN:
        assert k not in raw, k
    assert pages == 3 and orient == "portrait"
    assert pdf_text(p) == before and "PFHTEXT" in before[0]
    from pypdf import PdfReader
    annots = PdfReader(str(p)).pages[0]["/Annots"]
    assert [a.get_object().get("/Subtype") for a in annots] == ["/Link", "/Link"]  # the URI link survives
    assert annots[1].get_object()["/A"]["/URI"] == "https://example.com/"


def test_build_sanitizes_every_option_path(tmp_path):
    from app import pdfprep
    from app.routes import DEFAULT_OPTS, normalize_options
    src = tmp_path / "e.pdf"
    src.write_bytes(evil_pdf())
    for extra in ({}, {"pages_per_sheet": 2}, {"scaling": "custom", "scale_percent": 80}, {"page_ranges": "1-2", "reverse": True}):
        opts = normalize_options({**DEFAULT_OPTS, **extra})
        out = tmp_path / "o.pdf"
        n = pdfprep.build(src, out, opts)
        raw = out.read_bytes()
        for k in FORBIDDEN:
            assert k not in raw, (extra, k)
        assert n >= 1
    out = tmp_path / "plain.pdf"
    pdfprep.build(src, out, normalize_options(None))
    assert pdf_text(out)[0] == pdf_text(src)[0] and len(pdf_text(out)) == 3


def test_upload_stores_sanitized_pdf():
    from app import config
    with admin() as a:
        r = post(a, evil_pdf(), "evil.pdf")
        assert r.status_code == 200 and r.json()["upload"]["pages"] == 3
        up = db.q1("SELECT file_path FROM uploads ORDER BY created_at DESC")
        raw = Path(up["file_path"]).read_bytes()
        assert not any(k in raw for k in FORBIDDEN)
    assert config.UPLOADS_DIR.exists()


def indirect_evil_pdf() -> bytes:
    """Action type and annotation subtype given as indirect objects; page /AF and /AA on the /Pages node."""
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject, TextStringObject
    w = PdfWriter()
    w.add_blank_page(200, 300)
    rect = ArrayObject([NumberObject(0), NumberObject(0), NumberObject(5), NumberObject(5)])
    launch = DictionaryObject({NameObject("/S"): w._add_object(NameObject("/Launch")), NameObject("/F"): TextStringObject("calc.exe")})
    link = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
                             NameObject("/Rect"): rect, NameObject("/A"): launch})
    ef = DecodedStreamObject()
    ef.set_data(b"PFHEMBEDDEDBYTES")
    fs = DictionaryObject({NameObject("/Type"): NameObject("/Filespec"), NameObject("/F"): TextStringObject("a.exe"),
                           NameObject("/EF"): DictionaryObject({NameObject("/F"): w._add_object(ef)})})
    att = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): w._add_object(NameObject("/FileAttachment")),
                            NameObject("/Rect"): rect, NameObject("/FS"): w._add_object(fs)})
    page = w.pages[0]
    page[NameObject("/Annots")] = ArrayObject([w._add_object(link), w._add_object(att)])
    page[NameObject("/AF")] = ArrayObject([w._add_object(fs)])
    page["/Parent"].get_object()[NameObject("/AA")] = DictionaryObject({NameObject("/O"): DictionaryObject({
        NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert(2)")})})
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def test_sanitize_resolves_indirect_names_and_page_level_files(tmp_path):
    from app import pdfprep
    raw0 = indirect_evil_pdf()
    for k in (b"/Launch", b"PFHEMBEDDEDBYTES", b"/JS", b"/AF"):
        assert k in raw0, k
    p = tmp_path / "i.pdf"
    p.write_bytes(raw0)
    assert pdfprep.sanitize_file(p)[0] == 1
    raw = p.read_bytes()
    for k in (b"/Launch", b"calc.exe", b"PFHEMBEDDEDBYTES", b"/FileAttachment", b"/JS", b"/JavaScript", b"/AF", b"/AA"):
        assert k not in raw, k


def test_orphan_widget_parent_aa_stripped_without_acroform(tmp_path):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject
    from app import pdfprep
    w = PdfWriter()
    w.add_blank_page(200, 300)
    js = DictionaryObject({NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert(1)")})
    parent = w._add_object(DictionaryObject({NameObject("/FT"): NameObject("/Tx"), NameObject("/T"): TextStringObject("f"),
                                             NameObject("/AA"): DictionaryObject({NameObject("/U"): js})}))
    widget = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"),
                               NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(9), NumberObject(9)]),
                               NameObject("/Parent"): parent})
    w.pages[0][NameObject("/Annots")] = ArrayObject([w._add_object(widget)])
    p = tmp_path / "w.pdf"
    with p.open("wb") as f:
        w.write(f)
    assert b"/JavaScript" in p.read_bytes() and b"/AcroForm" not in p.read_bytes()
    pdfprep.sanitize_file(p)
    raw = p.read_bytes()
    assert b"/JavaScript" not in raw and b"/AA" not in raw and b"/JS" not in raw
    assert len(PdfReader(str(p)).pages) == 1


# ---------------------------------------------------------------- round 2: limits, concurrency, alerts

def test_parse_reply_strict_ok_and_limits():
    assert avscan.parse_reply("stream: OK\0").status == "clean"
    assert avscan.parse_reply("stream: OK\n\0").status == "clean"
    assert avscan.parse_reply("xstream: OK").status == "error"
    assert avscan.parse_reply("stream: NotOK").status == "error"
    r = avscan.parse_reply("stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\0")
    assert r.status == "error" and "Exceeded" in r.detail


def test_limits_exceeded_required_422_warn_allows(clamd, monkeypatch):
    clamd.reply = b"stream: Heuristics.Limits.Exceeded.MaxScanSize FOUND\0"
    with admin() as a:
        sent = []
        monkeypatch.setattr(avscan.notify, "emit", lambda *a, **k: sent.append(a[0]))
        r = post(a, make_pdf())
        assert r.status_code == 422 and "quá lớn" in r.json()["detail"] and db.q("SELECT * FROM uploads") == []
        assert "av_limit" in actions() and "av_block" not in actions()
        assert "av_down" not in sent  # clamd is up: no outage alert
        monkeypatch.setenv("AV_MODE", "warn")
        assert post(a, make_pdf()).status_code == 200
        assert "av_warn" in actions()


def test_empty_host_required_short_circuits(monkeypatch):
    monkeypatch.setenv("AV_MODE", "required")
    monkeypatch.delenv("CLAMD_HOST", raising=False)
    monkeypatch.setattr(avscan.socket, "create_connection", lambda *a, **k: pytest.fail("must not connect"))
    r = avscan.scan_path_blocking(Path(__file__))
    assert r.status == "error"


def test_hung_clamd_times_out_near_av_timeout(clamd, monkeypatch):
    import time
    clamd.behaviour = "hang"
    monkeypatch.setenv("AV_TIMEOUT", "2")
    t = time.monotonic()
    with admin() as a:
        assert post(a, make_pdf()).status_code == 503
    assert time.monotonic() - t < 5


def test_concurrency_one_deadline_starts_after_slot(clamd, monkeypatch):
    import asyncio
    clamd.behaviour = "slow"  # replies OK after 1 s
    monkeypatch.setenv("AV_CONCURRENCY", "1")
    monkeypatch.setenv("AV_TIMEOUT", "3")
    d = Path(__file__).parent / "fixtures"
    f = next(p for p in d.iterdir() if p.is_file())

    async def go():
        await asyncio.gather(*(avscan.scan(f, "x", "t", "o") for _ in range(3)))
    asyncio.run(go())  # raises if any scan timed out while queueing
    assert clamd.scans == 3


def test_av_down_alert_rate_limited(clamd):
    clamd.behaviour = "error"
    with admin() as a:
        for _ in range(3):
            assert post(a, make_pdf()).status_code == 503
    downs = [x for x in clamd.alerts if x[0] == "av_down"]
    assert len(downs) == 3 and all("Máy quét virus không phản hồi" in x[2] for x in downs)
    assert all(x[3] == "/#/devices" for x in downs)


def test_av_down_dedupe_is_30_minutes():
    assert avscan.AV_DOWN_DEDUPE == 1800


def test_notify_av_down_dedupes_for_real():
    from app import notify
    notify.reset()
    notify.emit("av_down", "av", "x", dedupe=avscan.AV_DOWN_DEDUPE)
    assert ("av_down", "av") in notify._seen and notify._window[("av_down", "av")] == 1800
    from app import webpush
    assert "av_down" in webpush.ADMIN_KINDS and "malware" in webpush.ADMIN_KINDS


def test_hubcheck_old_database_warns(clamd, monkeypatch):
    import datetime
    from app import hubchecks
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=5)).strftime("%a %b %d %H:%M:%S %Y")
    monkeypatch.setattr(avscan, "status", lambda: {"mode": "required", "enabled": True, "ok": True, "version": "ClamAV 1.4.1",
                                                   "db_version": 28224, "db_date": old, "error": ""})
    c = hubchecks._antivirus()
    assert c["status"] == "warn" and "CSDL cũ" in c["detail"] and "phiên bản CSDL 28224" in c["detail"]
    fresh = datetime.datetime.now(datetime.timezone.utc).strftime("%a %b %d %H:%M:%S %Y")
    monkeypatch.setattr(avscan, "status", lambda: {"mode": "required", "enabled": True, "ok": True, "version": "v",
                                                   "db_version": 1, "db_date": fresh, "error": ""})
    assert hubchecks._antivirus()["status"] == "ok"


def test_sniff_rejects_exec_extension_before_sniffing(clamd):
    from app.main import admin_app
    from .test_v3 import tail
    with admin() as a:
        tok = a.post("/api/me/tokens", json={"label": "sn"}).json()["token"]
        with tail(app=admin_app) as bare:
            r = bare.post("/api/share", headers={"Authorization": f"Bearer {tok}"},
                          files={"file": ("a.bat", make_pdf(), "application/pdf")})
            assert r.status_code == 422 and "chạy được" in r.json()["detail"]
    assert clamd.scans == 0


def test_sanitize_deep_parent_chain(tmp_path):
    """A 200-level orphan field chain with /AA at the top is cleaned in one pass."""
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, TextStringObject
    from app import pdfprep
    w = PdfWriter()
    w.add_blank_page(200, 300)
    top = DictionaryObject({NameObject("/FT"): NameObject("/Btn"), NameObject("/AA"): DictionaryObject({NameObject("/U"): DictionaryObject({
        NameObject("/S"): NameObject("/JavaScript"), NameObject("/JS"): TextStringObject("app.alert(3)")})})})
    ref = w._add_object(top)
    for _ in range(200):
        ref = w._add_object(DictionaryObject({NameObject("/Parent"): ref}))
    widget = DictionaryObject({NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Widget"),
                               NameObject("/Rect"): ArrayObject([NumberObject(0), NumberObject(0), NumberObject(5), NumberObject(5)]),
                               NameObject("/Parent"): ref})
    w.pages[0][NameObject("/Annots")] = ArrayObject([w._add_object(widget)])
    p = tmp_path / "deep.pdf"
    with p.open("wb") as f:
        w.write(f)
    assert b"/JS" in p.read_bytes()
    pdfprep.sanitize_file(p)
    raw = p.read_bytes()
    assert b"/JS" not in raw and b"/JavaScript" not in raw
