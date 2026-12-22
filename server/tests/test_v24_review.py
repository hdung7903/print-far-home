"""PR #5 review round: spreadsheet DoS limits, LibreOffice link isolation, queue/dispatch and scan-upload races,
failed-job retention, route/ADMIN_ONLY parity."""
import asyncio
import http.server
import io
import json
import os
import resource
import shutil
import threading
import time
import uuid
import zipfile

import pytest
from fastapi import HTTPException

from .test_v8_office import fake_soffice, make_xlsx, xlsx_bytes  # noqa: F401
from .test_v5 import clean  # noqa: F401
from .test_v8_queue import v8  # noqa: F401
from .test_v2 import client, pdf_pages, up  # noqa: F401  (sets env first)
from app import config, convert, db, hub, officeprep  # noqa: E402


# ------------------------------------------------------------------ spreadsheets
def _big_sheet_xlsx(path, sheet_mb=95):
    """~270 KB zip whose sheet XML is ~95 MB (repetitive, so it deflates to almost nothing)."""
    row = b'<row r="1"><c r="A1" t="inlineStr"><is><t>xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx</t></is></c></row>\n'
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets/></workbook>')
        with z.open("xl/worksheets/sheet1.xml", "w", force_zip64=True) as f:
            f.write(b'<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>')
            block = row * 1000
            for _ in range(sheet_mb * 1024 * 1024 // len(block)):
                f.write(block)
            f.write(b"</sheetData></worksheet>")
    return path


def test_cell_cap_is_500k():
    assert officeprep.MAX_CELLS == 500_000


def test_huge_sheet_xml_never_reaches_openpyxl(tmp_path, monkeypatch, fake_soffice):
    for d in (config.UPLOADS_DIR, config.TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
    src = _big_sheet_xlsx(tmp_path / "bomb.xlsx")
    assert src.stat().st_size < 1_000_000
    assert officeprep.sheet_xml_too_big(src)
    monkeypatch.setattr(officeprep, "run_worker", lambda *a, **k: pytest.fail("openpyxl worker must not run"))
    out = tmp_path / "o.pdf"
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    t0 = time.monotonic()
    meta = officeprep._ingest_sync(src, ".xlsx", out, uuid.uuid4().hex[:8], False)
    assert time.monotonic() - t0 < 30
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 300_000  # KB
    assert meta["sheets"] == [] and "nguyên bản" in meta["note"] and out.exists()
    assert not officeprep.src_path(out.stem).exists()


def test_rerender_refuses_big_sheet_xml_for_prepared_scaling(tmp_path, monkeypatch):
    config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:8]
    _big_sheet_xlsx(officeprep.src_path(uid))
    monkeypatch.setattr(officeprep, "run_worker", lambda *a, **k: pytest.fail("no worker"))
    try:
        with pytest.raises(HTTPException):
            officeprep._render_derived(uid, ["Sheet1"], "fit_width", tmp_path / "d.pdf")
    finally:
        officeprep.src_path(uid).unlink(missing_ok=True)


def _zip_with(path, name, size, stored=True):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr(name, os.urandom(1024) * (size // 1024))
    return path


@pytest.mark.parametrize("ext,name", [(".xlsx", "xl/embeddings/oleObject1.bin"), (".docx", "word/embeddings/o.bin"),
                                      (".pptx", "ppt/embeddings/x.xlsx"), (".docx", "word/foo/bar.BIN")])
def test_precheck_rejects_big_embedded(tmp_path, ext, name):
    p = _zip_with(tmp_path / ("e" + ext), name, 21 * 1024 * 1024)
    with pytest.raises(HTTPException) as e:
        officeprep.precheck(p, ext)
    assert e.value.status_code == 400
    ok = _zip_with(tmp_path / ("ok" + ext), name, 2 * 1024 * 1024)
    officeprep.precheck(ok, ext)


def test_office_endpoint_rate_limited_but_cached_combos_are_free(client, tmp_path, fake_soffice):
    from app import devicetokens
    devicetokens.reset_rate()
    u = up(client, xlsx_bytes(tmp_path), "s.xlsx").json()["upload"]
    url = f"/api/uploads/{u['id']}/office"
    codes = [client.post(url, json={"sheets": ["Chi phí"], "scaling": s}).status_code for s in ("one_page", "actual")]
    assert codes == [200, 200]
    # cached combo again: no render, does not use the budget
    for _ in range(10):
        assert client.post(url, json={"sheets": ["Chi phí"], "scaling": "one_page"}).status_code == 200
    # new combos eventually hit 429
    res = [client.post(url, json={"sheets": [n], "scaling": s}).status_code
           for n in ("Doanh thu", "Chi phí") for s in ("fit_width", "one_page", "actual", "original")]
    assert 429 in res
    devicetokens.reset_rate()


def test_rlimit_fsize_set_for_workers():
    src = open(convert.__file__).read()
    assert "RLIMIT_FSIZE" in src
    from app import officexlsx
    assert "RLIMIT_FSIZE" in open(officexlsx.__file__).read()


# ------------------------------------------------------------------ LibreOffice profile
def test_profile_link_settings():
    x = convert.MACRO_XCU
    assert '<prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value>' in x
    assert ('<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse">'
            '<value>0</value>') in x
    assert ('<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse">'
            '<value>1</value>') in x
    assert "ooInetProxyType" in x and "DisableMacrosExecution" in x


def test_profile_written_by_soffice_runner(tmp_path, monkeypatch):
    seen = {}

    class P:
        returncode = 0
        pid = 1

        def __init__(self, cmd, **k):
            seen["cmd"] = cmd
            seen["xcu"] = next(tmp_path.glob("profile/user/registrymodifications.xcu"), None)
            seen["text"] = seen["xcu"].read_text() if seen["xcu"] else ""

        def communicate(self, timeout=None):
            return "", ""
    monkeypatch.setattr(convert.subprocess, "Popen", P)
    monkeypatch.setattr(config, "SOFFICE", "/x/soffice")
    monkeypatch.setattr(convert, "_net_prefix", [])
    convert._soffice(tmp_path / "a.docx", tmp_path, "pdf")
    assert "BlockUntrustedRefererLinks" in seen["text"] and "<value>0</value>" in seen["text"]


def _hit_server():
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            from PIL import Image
            b = io.BytesIO()
            Image.new("RGB", (300, 300), (255, 0, 0)).save(b, "PNG")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(b.getvalue())
        do_HEAD = do_GET

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, hits


def _external_docs(d, port, local_png):
    import importlib.util
    out = {}
    docx_ct = ('<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
               '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
               '<Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" '
               'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>')
    doc = ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
           'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
           'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
           'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
           'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body><w:p><w:r><w:t>hello</w:t></w:r></w:p>'
           '<w:p><w:r><w:drawing><wp:inline><wp:extent cx="1800000" cy="1800000"/><wp:docPr id="1" name="p"/><a:graphic>'
           '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr>'
           '<pic:cNvPr id="1" name="p"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:link="rId5"/><a:stretch><a:fillRect/>'
           '</a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1800000" cy="1800000"/></a:xfrm>'
           '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline>'
           '</w:drawing></w:r></w:p></w:body></w:document>')
    for tag, url in (("http", f"http://127.0.0.1:{port}/x.png"), ("file", local_png.as_uri())):
        drels = ('<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                 f'Target="{url}" TargetMode="External"/></Relationships>')
        p = d / f"ext_{tag}.docx"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("[Content_Types].xml", docx_ct)
            z.writestr("_rels/.rels", rels)
            z.writestr("word/document.xml", doc)
            z.writestr("word/_rels/document.xml.rels", drels)
        out[f"docx_{tag}"] = p
        content = ('<?xml version="1.0"?><office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                   'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
                   'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
                   'office:version="1.2"><office:body><office:text><text:p>hello</text:p><text:p>'
                   f'<draw:frame svg:width="8cm" svg:height="8cm" text:anchor-type="paragraph"><draw:image xlink:href="{url}" '
                   'xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/></draw:frame></text:p>'
                   f'<text:section text:name="S"><text:section-source xlink:href="{url}.odt" text:filter-name="writer8"/></text:section>'
                   '</office:text></office:body></office:document-content>')
        man = ('<?xml version="1.0"?><manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" '
               'manifest:version="1.2"><manifest:file-entry manifest:full-path="/" '
               'manifest:media-type="application/vnd.oasis.opendocument.text"/>'
               '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/></manifest:manifest>')
        p = d / f"ext_{tag}.odt"
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=zipfile.ZIP_STORED)
            z.writestr("content.xml", content)
            z.writestr("META-INF/manifest.xml", man)
        out[f"odt_{tag}"] = p
        p = d / f"inc_{tag}.rtf"
        p.write_text(r'{\rtf1\ansi hello {\field{\*\fldinst INCLUDEPICTURE "' + url + r'" \\d}{\fldrslt }} '
                     r'{\field{\*\fldinst INCLUDETEXT "' + url + r'.txt"}{\fldrslt }} }')
        out[f"rtf_{tag}"] = p
    return out


@pytest.mark.skipif(not config.SOFFICE, reason="LibreOffice not installed")
@pytest.mark.parametrize("key", ["docx_http", "docx_file", "odt_http", "odt_file", "rtf_http", "rtf_file"])
def test_libreoffice_never_fetches_or_embeds_external_images(tmp_path, monkeypatch, key):
    from PIL import Image
    from pypdf import PdfReader
    monkeypatch.setattr(convert, "_net_prefix", [])  # no network namespace: rely on config + link stripping only
    srv, hits = _hit_server()
    try:
        local = tmp_path / "local.png"
        Image.new("RGB", (300, 300), (0, 0, 255)).save(local)
        src = _external_docs(tmp_path, srv.server_address[1], local)[key]
        work = tmp_path / ("w" + src.suffix)
        shutil.copy(src, work)
        out = tmp_path / "o.pdf"
        officeprep._ingest_sync(work, src.suffix, out, uuid.uuid4().hex[:8], False)
        assert hits == []
        assert sum(len(p.images) for p in PdfReader(str(out)).pages) == 0
    finally:
        srv.shutdown()


def test_strip_odf_and_rtf_unit(tmp_path):
    srv_url = "http://127.0.0.1:1/x.png"
    d = _external_docs(tmp_path, 1, tmp_path / "l.png")
    officeprep.strip_external_links(d["odt_http"], ".odt")
    with zipfile.ZipFile(d["odt_http"]) as z:
        c = z.read("content.xml").decode()
        assert srv_url not in c and "xlink:href=\"\"" in c
        assert z.infolist()[0].filename == "mimetype" and z.infolist()[0].compress_type == zipfile.ZIP_STORED
    officeprep.strip_external_links(d["rtf_file"], ".rtf")
    t = d["rtf_file"].read_text()
    assert "INCLUDEPICTURE" not in t and "INCLUDETEXT" not in t and "BLOCKED" in t
    # internal ODF pictures and hyperlinks survive
    p = tmp_path / "k.odt"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text", compress_type=zipfile.ZIP_STORED)
        z.writestr("content.xml", '<a xmlns:xlink="x"><draw:image xlink:href="Pictures/a.png"/><text:a xlink:href="http://e.com/">l</text:a></a>')
    officeprep.strip_external_links(p, ".odt")
    c = zipfile.ZipFile(p).read("content.xml").decode()
    assert 'href="Pictures/a.png"' in c and 'href="http://e.com/"' in c


# ------------------------------------------------------------------ queue move vs dispatch
class BlockingWS:
    def __init__(self, gate=None, fail=False):
        self.sent, self.gate, self.fail, self.entered = [], gate, fail, asyncio.Event()

    async def send_json(self, m):
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError("closed")
        self.sent.append(m)

    async def close(self, code=1000):
        pass


def test_dispatch_claims_before_send_and_move_conflicts(clean_queue):
    from .test_v8_queue import AG, AG2, mk
    from app import routes_queue

    async def scenario():
        gate = asyncio.Event()
        ws1, ws2 = BlockingWS(gate), BlockingWS()
        hub.conns[AG], hub.conns[AG2] = ws1, ws2
        mk("race1", kind="test")
        task = asyncio.create_task(hub.dispatch("race1"))
        await asyncio.wait_for(ws1.entered.wait(), 5)
        assert db.q1("SELECT status FROM jobs WHERE id='race1'")["status"] == "sent"  # claimed before the frame went out
        with pytest.raises(HTTPException) as e:
            await routes_queue.move_job("race1", routes_queue.PrinterBody(agent_id=AG2, printer_id="q1"))
        assert e.value.status_code == 409
        gate.set()
        await task
        assert [m["job_id"] for m in ws1.sent] == ["race1"] and ws2.sent == []
        r = db.q1("SELECT agent_id, status FROM jobs WHERE id='race1'")
        assert (r["agent_id"], r["status"]) == (AG, "sent")
    asyncio.run(scenario())


def test_dispatch_send_failure_reverts_to_queued(clean_queue):
    from .test_v8_queue import AG, mk

    async def scenario():
        hub.conns[AG] = BlockingWS(fail=True)
        mk("race2", kind="test")
        await hub.dispatch("race2")
        assert db.q1("SELECT status FROM jobs WHERE id='race2'")["status"] == "queued"
    asyncio.run(scenario())


@pytest.fixture
def clean_queue(v8):
    yield



# ------------------------------------------------------------------ scan upload race
class FakeReq:
    def __init__(self, chunks, ctype="application/pdf", gate=None):
        self.headers = {"content-type": ctype}
        self._chunks, self._gate = chunks, gate
        self.started = asyncio.Event()

    async def stream(self):
        self.started.set()
        for i, c in enumerate(self._chunks):
            if i == 1 and self._gate is not None:
                await self._gate.wait()
            yield c


def _mk_scan(sid, agent_id):
    now = time.time()
    db.x("INSERT INTO scans(id,owner,agent_id,scanner,scanner_name,options_json,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
         (sid, "admin", agent_id, "s1", "Scanner", json.dumps({"resolution": 300, "mode": "Color", "source": "Flatbed", "format": "pdf"}),
          "pending", now, now))


def test_duplicate_concurrent_scan_uploads_keep_stored_file(clean_queue):
    from .test_v8_queue import AG
    from app import scans
    sid = uuid.uuid4().hex[:24]
    _mk_scan(sid, AG)
    config.SCANS_DIR.mkdir(parents=True, exist_ok=True)
    agent = {"id": AG}

    async def scenario():
        gate = asyncio.Event()
        r1 = FakeReq([b"%PDF-1.4 first", b" rest"], gate=gate)
        t1 = asyncio.create_task(scans.receive(agent, sid, r1))
        await asyncio.wait_for(r1.started.wait(), 5)
        await asyncio.sleep(0.05)
        assert db.q1("SELECT state FROM scans WHERE id=?", (sid,))["state"] == "uploading"
        with pytest.raises(HTTPException) as e:
            await scans.receive(agent, sid, FakeReq([b"%PDF-1.4 second"]))
        assert e.value.status_code in (404, 409)
        gate.set()
        assert (await t1)["ok"]
        with pytest.raises(HTTPException):  # duplicate after completion
            await scans.receive(agent, sid, FakeReq([b"%PDF-1.4 third"]))
    asyncio.run(scenario())
    f = config.SCANS_DIR / f"{sid}.pdf"
    assert f.read_bytes() == b"%PDF-1.4 first rest"
    r = db.q1("SELECT state, file_path FROM scans WHERE id=?", (sid,))
    assert r["state"] == "done" and r["file_path"] == str(f)
    assert not list(config.SCANS_DIR.glob(f"{sid}.*.part"))
    scans.remove_files(sid)


def test_failed_scan_upload_restores_state_and_part_names_are_unique(clean_queue):
    from .test_v8_queue import AG
    from app import scans
    sid = uuid.uuid4().hex[:24]
    _mk_scan(sid, AG)

    async def scenario():
        with pytest.raises(HTTPException) as e:
            await scans.receive({"id": AG}, sid, FakeReq([b"not a pdf"]))
        assert e.value.status_code == 400
    asyncio.run(scenario())
    assert db.q1("SELECT state FROM scans WHERE id=?", (sid,))["state"] == "pending"
    assert not list(config.SCANS_DIR.glob(f"{sid}*"))
    db.x("DELETE FROM scans WHERE id=?", (sid,))


# ------------------------------------------------------------------ failed job retention
def test_failed_job_files_purged_after_24h(clean_queue, tmp_path):
    from .test_v8_queue import AG, mk
    from app import main
    old, fresh, other = tmp_path / "old.pdf", tmp_path / "fresh.pdf", tmp_path / "other.pdf"
    for p in (old, fresh, other):
        p.write_bytes(b"%PDF-1.4")
    mk("fo", status="failed", path=str(old))
    mk("ff", status="failed", path=str(fresh))
    mk("fq", status="queued", path=str(other))
    db.x("UPDATE jobs SET updated_at=? WHERE id='fo'", (time.time() - 25 * 3600,))
    db.x("UPDATE jobs SET updated_at=? WHERE id='ff'", (time.time() - 23 * 3600,))
    db.x("UPDATE jobs SET updated_at=? WHERE id='fq'", (time.time() - 30 * 3600,))
    main.purge_old()
    assert not old.exists() and fresh.exists() and other.exists()
    assert db.q1("SELECT file_path FROM jobs WHERE id='fo'")["file_path"] == ""
    assert db.q1("SELECT file_path FROM jobs WHERE id='ff'")["file_path"] == str(fresh)


def test_retry_after_purge_says_24h(clean_queue, tmp_path):
    from .test_v8_queue import AG, mk
    from app import routes_queue, main
    p = tmp_path / "x.pdf"
    p.write_bytes(b"%PDF-1.4")
    mk("fr", status="failed", path=str(p))
    db.x("UPDATE jobs SET updated_at=? WHERE id='fr'", (time.time() - 48 * 3600,))
    main.purge_old()

    async def go():
        with pytest.raises(HTTPException) as e:
            await routes_queue.retry_job("fr")
        assert e.value.status_code == 410 and "24 giờ" in e.value.detail
    asyncio.run(go())
    assert "24 giờ" in open(os.path.join(os.path.dirname(__file__), "..", "..", "docs", "huong-dan.md"), encoding="utf-8").read()


# ------------------------------------------------------------------ route parity
def _walk_deps(dep):
    yield dep.call
    for d in dep.dependencies:
        yield from _walk_deps(d)


def _all_routes(routes, inherited=()):
    """Every APIRoute with the dependency callables inherited from the routers it was included through (works for
    FastAPI's eager flattening and for the lazy `_IncludedRouter` wrappers)."""
    from fastapi.routing import APIRoute
    for r in routes:
        if isinstance(r, APIRoute):
            own = tuple(d.dependency for d in (r.dependencies or []))
            yield r, inherited + own
        elif hasattr(r, "original_router"):
            ctx = getattr(r, "include_context", None)
            deps = inherited + tuple(d.dependency for d in (getattr(ctx, "dependencies", None) or []))
            deps += tuple(d.dependency for d in (r.original_router.dependencies or []))
            yield from _all_routes(r.original_router.routes, deps)


def test_every_require_admin_route_matches_admin_only():
    from app import auth
    from app.main import app
    mismatch, n, admin_n = [], 0, 0
    for r, inherited in _all_routes(app.routes):
        n += 1
        dep_admin = auth.require_admin in inherited or any(c is auth.require_admin for c in _walk_deps(r.dependant))
        pat_admin = auth.is_admin_path(r.path)
        admin_n += dep_admin
        if dep_admin != pat_admin:
            mismatch.append((sorted(r.methods), r.path, "require_admin" if dep_admin else "ADMIN_ONLY only"))
    assert n > 60 and admin_n > 20, (n, admin_n)
    assert not mismatch, mismatch
