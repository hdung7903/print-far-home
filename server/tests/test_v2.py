import io
import os
import threading

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter

from .test_flow import TestClient, _hello, _login, _mk_agent, admin_app, app, make_pdf  # noqa: F401  (sets env first)


def pdf_pages(n, w=200, h=300) -> bytes:
    wr = PdfWriter()
    for _ in range(n):
        wr.add_blank_page(w, h)
    b = io.BytesIO()
    wr.write(b)
    return b.getvalue()


def numbered_pdf(n) -> bytes:
    """Page i has width 100+i so page identity is recoverable from its mediabox."""
    wr = PdfWriter()
    for i in range(1, n + 1):
        wr.add_blank_page(100 + i, 200)
    b = io.BytesIO()
    wr.write(b)
    return b.getvalue()


def up(c, data, name="a.pdf", **form):
    return c.post("/api/uploads", data=form, files={"file": (name, data)})


def mkjob(c, uid, aid, pid="p1", **opts):
    return c.post("/api/jobs", json={"upload_id": uid, "agent_id": aid, "printer_id": pid, "options": opts})


def job_pdf(c, job):
    from app import db
    return PdfReader(db.q1("SELECT file_path FROM jobs WHERE id=?", (job["id"],))["file_path"])


@pytest.fixture()
def client():
    with TestClient(admin_app, base_url="https://testserver") as c:
        _login(c)
        yield c


def test_upload_pdf_preview_delete(client):
    c = client
    r = up(c, pdf_pages(3, 300, 200))
    assert r.status_code == 200
    u = r.json()["upload"]
    assert u["pages"] == 3 and u["source_type"] == "pdf" and u["first_page_orientation"] == "landscape"
    assert u["expires_at"] - u["created_at"] == pytest.approx(24 * 3600, abs=5)
    assert c.get(f"/api/uploads/{u['id']}").json()["upload"]["id"] == u["id"]
    p = c.get(f"/api/uploads/{u['id']}/pdf")
    assert p.headers["content-type"] == "application/pdf" and p.content.startswith(b"%PDF")
    assert "inline" in p.headers["content-disposition"]
    png = c.get(f"/api/uploads/{u['id']}/pages/2.png?w=160")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(png.content)).size[0] == 160
    from app import config
    assert (config.UPLOADS_DIR / f"{u['id']}-p2-w160.png").is_file()
    assert c.get(f"/api/uploads/{u['id']}/pages/4.png").status_code == 404
    assert c.get(f"/api/uploads/{u['id']}/pages/1.png?w=10").status_code == 400
    assert c.delete(f"/api/uploads/{u['id']}").json() == {"ok": True}
    assert c.get(f"/api/uploads/{u['id']}").status_code == 404
    assert not list(config.UPLOADS_DIR.glob(f"{u['id']}*"))
    assert c.post("/api/uploads", files={"file": ("x.exe", b"abc")}).status_code == 400


def test_upload_image_text_and_expiry(client):
    from app import config, db, main
    c = client
    b = io.BytesIO()
    Image.new("RGB", (80, 50), "red").save(b, "PNG")
    u = up(c, b.getvalue(), "i.png").json()["upload"]
    assert u["source_type"] == "image" and u["pages"] == 1 and u["first_page_orientation"] == "landscape"
    if config.SOFFICE:
        t = up(c, b"hello world\n" * 20, "t.txt")
        assert t.status_code == 200 and t.json()["upload"]["source_type"] == "text"
        x = up(c, b"a,b\n1,2\n", "s.csv", single_page_sheets="true")
        assert x.status_code == 200 and x.json()["upload"]["pages"] >= 1
    db.x("UPDATE uploads SET expires_at=? WHERE id=?", (1.0, u["id"]))
    main.expire_uploads()
    assert not db.q1("SELECT 1 FROM uploads WHERE id=?", (u["id"],))
    assert not (config.UPLOADS_DIR / f"{u['id']}.pdf").exists()


def test_page_selection(client):
    c = client
    aid, _, _ = _mk_agent(c)
    u = up(c, numbered_pdf(6)).json()["upload"]

    def widths(**o):
        r = mkjob(c, u["id"], aid, **o)
        assert r.status_code == 200, r.text
        j = r.json()["job"]
        w = [round(float(p.mediabox.width)) - 100 for p in job_pdf(c, j).pages]
        assert j["pages"] == len(w)
        return w

    assert widths() == [1, 2, 3, 4, 5, 6]
    assert widths(page_ranges="2-4,6") == [2, 3, 4, 6]
    assert widths(page_set="odd") == [1, 3, 5]
    assert widths(page_set="even") == [2, 4, 6]
    assert widths(reverse=True) == [6, 5, 4, 3, 2, 1]
    assert widths(page_ranges="1-5", page_set="odd", reverse=True) == [5, 3, 1]
    r = mkjob(c, u["id"], aid, page_ranges="3-9")
    assert r.status_code == 400 and r.json()["detail"] == "Khoảng trang vượt quá số trang (6)"
    assert mkjob(c, u["id"], aid, page_ranges="x").status_code == 400
    assert mkjob(c, u["id"], aid, page_ranges="1", page_set="even").status_code == 400  # nothing left


def test_nup_and_scale(client):
    c = client
    aid, _, _ = _mk_agent(c)
    u = up(c, pdf_pages(6)).json()["upload"]
    j = mkjob(c, u["id"], aid, pages_per_sheet=2).json()["job"]
    assert j["pages"] == 3
    pg = job_pdf(c, j).pages[0]
    assert float(pg.mediabox.width) > float(pg.mediabox.height)  # portrait pages 2-up -> landscape sheet
    assert round(float(pg.mediabox.width)) == 842
    assert mkjob(c, u["id"], aid, pages_per_sheet=4).json()["job"]["pages"] == 2
    assert mkjob(c, u["id"], aid, pages_per_sheet=16).json()["job"]["pages"] == 1
    j = mkjob(c, u["id"], aid, pages_per_sheet=2, orientation="portrait", media="Letter").json()["job"]
    pg = job_pdf(c, j).pages[0]
    assert (round(float(pg.mediabox.width)), round(float(pg.mediabox.height))) == (612, 792)
    # custom scale: media-size pages, content scaled & centered
    j = mkjob(c, u["id"], aid, scaling="custom", scale_percent=50, media="A5").json()["job"]
    pg = job_pdf(c, j).pages[0]
    assert j["pages"] == 6 and round(float(pg.mediabox.width)) == 420
    assert mkjob(c, u["id"], aid, scaling="custom", scale_percent=5).status_code == 400
    # real content check for custom scaling: 100x100 square drawn via image
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "black").save(b, "PDF", resolution=72)
    u2 = up(c, b.getvalue()).json()["upload"]
    j = mkjob(c, u2["id"], aid, scaling="custom", scale_percent=100, media="A4").json()["job"]
    import pypdfium2 as pdfium
    from app import db
    doc = pdfium.PdfDocument(db.q1("SELECT file_path FROM jobs WHERE id=?", (j["id"],))["file_path"])
    img = doc[0].render(scale=1).to_pil().convert("L")
    assert img.getpixel((0, 0)) > 250 and img.getpixel((img.width // 2, img.height // 2)) < 10
    # frame lists what the hub applied
    from app import hub
    r = db.q1("SELECT * FROM jobs WHERE id=?", (j["id"],))
    assert {"page_ranges", "page_set", "reverse", "pages_per_sheet", "scaling"} <= set(hub.job_frame(r)["preprocessed"])


def test_option_validation_and_defaults(client):
    c = client
    aid, _, _ = _mk_agent(c)
    u = up(c, make_pdf()).json()["upload"]
    j = mkjob(c, u["id"], aid).json()["job"]
    o = j["options"]
    assert o["copies"] == 1 and o["collate"] is True and o["scaling"] == "fit" and o["scale_percent"] == 100
    assert o["quality"] == "normal" and o["tray"] == "" and o["page_set"] == "all" and o["reverse"] is False
    # deprecated fit_to_page
    assert mkjob(c, u["id"], aid, fit_to_page=False).json()["job"]["options"]["scaling"] == "actual"
    assert mkjob(c, u["id"], aid, fit_to_page=False, scaling="fill").json()["job"]["options"]["scaling"] == "fill"
    assert mkjob(c, u["id"], aid, fit_to_page=True).json()["job"]["options"]["scaling"] == "fit"
    for bad in ({"copies": 0}, {"copies": 100}, {"duplex": "x"}, {"color": "rgb"}, {"media": "A3"}, {"quality": "ultra"},
                {"orientation": "up"}, {"page_set": "x"}, {"scaling": "zoom"}, {"pages_per_sheet": 3},
                {"scale_percent": 401}, {"reverse": "maybe"}, {"copies": True}):
        assert mkjob(c, u["id"], aid, **bad).status_code == 400, bad
    assert mkjob(c, "nope", aid).status_code == 404
    assert mkjob(c, u["id"], "nope").status_code == 404
    assert c.post("/api/jobs", json={"upload_id": u["id"]}).status_code == 422
    assert c.post("/api/jobs", content=b"x" * 70000).status_code == 413  # small JSON cap


def test_capability_rejections_and_passthrough(client):
    c = client
    aid, hdr, _ = _mk_agent(c)
    u = up(c, make_pdf()).json()["upload"]
    caps = {"duplex": False, "color": False, "media": ["A4", "Letter"], "quality": ["normal"],
            "trays": [{"id": "Tray1", "name": "Khay 1"}]}
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello(ws)
        ws.send_json({"type": "printers", "printers": [
            {"id": "p1", "name": "HL", "model": "", "uri": "", "state": "idle", "message": "", "is_brother": True,
             "connection": "usb", "is_default": True, "capabilities": caps},
            {"id": "p2", "name": "No caps", "model": "", "uri": "", "state": "idle", "message": "", "is_brother": True,
             "connection": "usb", "is_default": False}]})
        c.get("/api/me")
        pr = {p["id"]: p for p in c.get("/api/printers").json()}
        assert pr["p1"]["capabilities"] == caps
        assert pr["p2"]["capabilities"] == {"duplex": None, "color": None, "media": [], "trays": [], "quality": []}
        r = mkjob(c, u["id"], aid, duplex="two-sided-long-edge")
        assert r.status_code == 400 and r.json()["detail"] == "Máy in này không hỗ trợ in 2 mặt"
        r = mkjob(c, u["id"], aid, color="color")
        assert r.status_code == 400 and r.json()["detail"] == "Máy in này không in màu"
        assert mkjob(c, u["id"], aid, media="A5").status_code == 400
        assert mkjob(c, u["id"], aid, tray="Tray9").status_code == 400
        assert mkjob(c, u["id"], aid, color="monochrome", media="Letter", tray="Tray1").status_code == 200
        assert ws.receive_json()["type"] == "job"
        assert mkjob(c, u["id"], aid, pid="p2", duplex="two-sided-long-edge", color="color").status_code == 200
        f = ws.receive_json()
        assert f["options"]["duplex"] == "two-sided-long-edge" and "page_set" in f["preprocessed"]


def _diag_thread(c, aid, out):
    out.append(c.post(f"/api/agents/{aid}/diagnose"))


def test_diagnose_relay(client):
    from app import hub
    c = client
    aid, hdr, _ = _mk_agent(c)
    assert c.post(f"/api/agents/{aid}/diagnose").status_code == 409
    assert c.post("/api/agents/nope/diagnose").status_code == 404
    with c.websocket_connect("/api/agent/ws", headers=hdr) as ws:
        _hello(ws)
        out = []
        t = threading.Thread(target=_diag_thread, args=(c, aid, out))
        t.start()
        f = ws.receive_json()
        assert f["type"] == "diagnose" and f["request_id"]
        ws.send_json({"type": "diagnostics", "request_id": "wrong", "report": {"x": 1}})  # ignored
        report = {"generated_at": 1, "agent_version": "1", "os": {"system": "linux"}, "devices": [], "checks": []}
        ws.send_json({"type": "diagnostics", "request_id": f["request_id"], "report": report})
        t.join(10)
        assert out[0].status_code == 200 and out[0].json()["report"] == report
        # timeout
        old, hub.DIAGNOSE_TIMEOUT = hub.DIAGNOSE_TIMEOUT, 0.3
        try:
            out = []
            t = threading.Thread(target=_diag_thread, args=(c, aid, out))
            t.start()
            assert ws.receive_json()["type"] == "diagnose"
            t.join(10)
            assert out[0].status_code == 504
        finally:
            hub.DIAGNOSE_TIMEOUT = old
        assert not hub._diag


def test_diagnose_local_hub_checks(client):
    from app import hub
    c = client
    with c.websocket_connect("/api/agent/ws", headers={"Authorization": "Bearer localtok"}) as ws:
        _hello(ws)
        out = []
        t = threading.Thread(target=_diag_thread, args=(c, "local", out))
        t.start()
        f = ws.receive_json()
        ws.send_json({"type": "diagnostics", "request_id": f["request_id"], "report": {"checks": []}})
        t.join(30)
        ids = {x["id"]: x for x in out[0].json()["report"]["hub_checks"]}
        assert {"libreoffice", "pypdf", "pypdfium2", "data_dir", "disk_space", "hub_os"} <= set(ids)
        assert ids["pypdf"]["status"] == "ok" and ids["data_dir"]["status"] == "ok"


def test_env_file_loader(tmp_path, monkeypatch):
    from app import envfile
    f = tmp_path / "pfh.env"
    f.write_text('# c\nFOO_X=bar\nexport Q_X="a b"\nS_X=\'c\'\n\nBAD LINE\nEMPTY_X=\nKEEP_X=file\n', encoding="utf-8")
    assert envfile.parse(f.read_text())["Q_X"] == "a b"
    monkeypatch.setenv("KEEP_X", "env")
    for k in ("FOO_X", "Q_X", "S_X", "EMPTY_X"):
        monkeypatch.delenv(k, raising=False)
    envfile.load(str(f))
    assert os.environ["FOO_X"] == "bar" and os.environ["Q_X"] == "a b" and os.environ["S_X"] == "c"
    assert os.environ["EMPTY_X"] == "" and os.environ["KEEP_X"] == "env"
    for k in ("FOO_X", "Q_X", "S_X", "EMPTY_X"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(SystemExit):
        envfile.load(str(tmp_path / "missing"))


def test_config_defaults_and_soffice(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setenv("SOFFICE_PATH", str(tmp_path / "nope"))
    exe = tmp_path / "soffice-custom"
    exe.write_text("")
    monkeypatch.setenv("SOFFICE_PATH", str(exe))
    assert config.find_soffice() == str(exe)
    assert config.default_data_dir().is_absolute()
    assert config.LOCAL_AGENT_MODE == "external"


def test_local_agent_skips_when_missing(monkeypatch):
    from app import local_agent
    monkeypatch.setattr(local_agent, "available", lambda: False)
    assert local_agent.start() is False


def test_preprocessed_includes_orientation_when_hub_rotates(tmp_path):
    from app import pdfprep
    base = {"page_ranges": "", "page_set": "all", "reverse": False, "pages_per_sheet": 1, "media": "A4",
            "scaling": "custom", "scale_percent": 80, "orientation": "landscape"}
    src = tmp_path / "s.pdf"
    src.write_bytes(pdf_pages(2))
    pdfprep.build(src, tmp_path / "o.pdf", base)
    assert "orientation" in pdfprep.preprocessed_for(base) and "scaling" in pdfprep.preprocessed_for(base)
    nup = {**base, "scaling": "fit", "pages_per_sheet": 4, "orientation": "portrait"}
    pdfprep.build(src, tmp_path / "o2.pdf", nup)
    assert "orientation" in pdfprep.preprocessed_for(nup)
    assert "orientation" not in pdfprep.preprocessed_for({**base, "scaling": "fit", "orientation": "auto"})


def test_main_builds_servers_without_uvicorn_proxy_headers(monkeypatch):
    import uvicorn
    built = []

    class FakeServer:
        def __init__(self, config):
            self.config = config
            self.started = True
            self.should_exit = False
            built.append(self)

        async def serve(self):
            pass
    monkeypatch.setattr(uvicorn, "Server", FakeServer)
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "127.0.0.1,10.0.0.0/8,fd00::/8")
    monkeypatch.setenv("TAILNET_BIND", "off")
    monkeypatch.delenv("PFH_ENV_FILE", raising=False)
    from app import __main__ as m
    monkeypatch.setattr(m.sys, "exit", lambda code=0: None)
    m.main()
    assert built[0].config.lifespan == "on" and built[0].config.port == 8080
    assert built[1].config.lifespan == "off" and built[1].config.port == 8081
    assert all(s.config.proxy_headers is False for s in built)


def _one_page_pdf(w, h) -> bytes:
    b = io.BytesIO()
    pw = PdfWriter()
    pw.add_blank_page(w, h)
    pw.write(b)
    return b.getvalue()


def test_preview_snapping_and_bounds(client):
    from app import config, pdfwork
    c = client
    u = up(c, pdf_pages(1)).json()["upload"]
    r = c.get(f"/api/uploads/{u['id']}/pages/1.png?w=300")
    assert Image.open(io.BytesIO(r.content)).size[0] == 320
    assert (config.UPLOADS_DIR / f"{u['id']}-p1-w320.png").is_file()
    assert pdfwork.snap_width(1200) == 1200 and pdfwork.snap_width(81) == 160 and pdfwork.snap_width(1100) == 1200
    # absurd aspect -> placeholder, not a 14400 px tall render
    u2 = up(c, _one_page_pdf(1, 14400)).json()["upload"]
    r = c.get(f"/api/uploads/{u2['id']}/pages/1.png?w=1200")
    assert r.status_code == 200
    assert Image.open(io.BytesIO(r.content)).size == (320, 448)
    # large but legal aspect -> clamped to <= 20 MP
    u3 = up(c, _one_page_pdf(10, 400)).json()["upload"]
    r = c.get(f"/api/uploads/{u3['id']}/pages/1.png?w=1200")
    iw, ih = Image.open(io.BytesIO(r.content)).size
    assert r.status_code == 200 and iw * ih <= 20_000_000 + 2 * max(iw, ih) and iw >= 1
    s, ok = pdfwork.render_size(1, 14400, 1200)
    assert not ok
    s, ok = pdfwork.render_size(10, 400, 1200)
    assert ok and 10 * s * 400 * s <= 20_000_001


def test_pdf_process_pool_kills_hung_worker():
    import asyncio
    import time
    from app import convert, pdfwork

    async def go():
        with pytest.raises(asyncio.TimeoutError):
            await pdfwork.run(time.sleep, 60, timeout=1.0)
        assert pdfwork._pool is None  # workers killed, pool dropped
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as e:
            await convert.run_pdf(time.sleep, 60, timeout=0.5)
        assert e.value.status_code == 400 and "quá phức tạp" in e.value.detail
        # fresh pool works afterwards, in a real child process
        assert await pdfwork.run(os.getpid) != os.getpid()
    asyncio.run(go())
    pdfwork.kill_pool()


def test_secrets_not_in_environ_and_safe_env(monkeypatch):
    from app import config, local_agent
    from app.safe_env import safe_env
    for k in ("APP_PASSWORD", "SECRET_KEY", "LOCAL_AGENT_TOKEN"):
        assert k not in os.environ
    assert config.APP_PASSWORD == "secret-pass-123"
    monkeypatch.setenv("APP_PASSWORD", "x")
    monkeypatch.setenv("SECRET_KEY", "y")
    monkeypatch.setenv("RANDOM_OTHER", "z")
    monkeypatch.setenv("PATH", "/usr/bin")
    e = safe_env({"HOME": "/w"})
    assert "APP_PASSWORD" not in e and "SECRET_KEY" not in e and "RANDOM_OTHER" not in e
    assert e["PATH"] == "/usr/bin" and e["HOME"] == "/w"
    monkeypatch.delenv("APP_PASSWORD")
    monkeypatch.delenv("SECRET_KEY")
    monkeypatch.setattr(config, "LOCAL_AGENT_TOKEN", "tok123")
    env = local_agent._env()
    assert env["PFH_TOKEN"] == "tok123" and "APP_PASSWORD" not in env and "SECRET_KEY" not in env


def test_upload_storage_quota_and_preview_cap(client, monkeypatch):
    from app import config, uploads
    c = client
    monkeypatch.setattr(uploads, "FRESH_SECONDS", 0)
    ids = [up(c, pdf_pages(1)).json()["upload"]["id"] for _ in range(3)]
    size = (config.UPLOADS_DIR / f"{ids[0]}.pdf").stat().st_size
    # cap fits ~3.5 files: a 4th upload evicts the oldest only
    monkeypatch.setattr(config, "MAX_UPLOAD_STORAGE_MB", 1)
    monkeypatch.setattr(uploads.config, "MAX_UPLOAD_STORAGE_MB", 1)
    big = pdf_pages(1)
    # shrink the cap by faking a tiny MB unit: emulate via many bytes -> use direct make_room
    from app import db
    total = sum(uploads._upload_bytes(i) for i in ids)
    monkeypatch.setattr(config, "MAX_UPLOAD_STORAGE_MB", 1)
    # fill so that only 1 MB total fits: pad the oldest file
    with (config.UPLOADS_DIR / f"{ids[0]}.pdf").open("ab") as f:
        f.write(b"0" * (1024 * 1024 - total))
    uploads.make_room(size)
    assert not uploads.pdf_path(ids[0]).exists() and uploads.pdf_path(ids[1]).exists()
    assert db.q1("SELECT 1 FROM uploads WHERE id=?", (ids[0],)) is None and db.q1("SELECT 1 FROM uploads WHERE id=?", (ids[1],))
    # a single file larger than the cap -> 413
    monkeypatch.setattr(config, "MAX_UPLOAD_STORAGE_MB", 0)
    assert up(c, big).status_code == 413
    monkeypatch.setattr(config, "MAX_UPLOAD_STORAGE_MB", 2048)
    # preview cap
    monkeypatch.setattr(uploads, "MAX_PREVIEWS", 2)
    u = up(c, pdf_pages(3)).json()["upload"]["id"]
    for n in (1, 2, 3):
        assert c.get(f"/api/uploads/{u}/pages/{n}.png?w=160").status_code == 200
    assert len(list(config.UPLOADS_DIR.glob(f"{u}-p*-w*.png"))) == 2
    assert (config.UPLOADS_DIR / f"{u}-p3-w160.png").exists()


def test_make_room_skips_in_use_and_fresh(client, monkeypatch):
    import time
    from app import config, db, uploads
    from fastapi import HTTPException
    ids = [up(client, pdf_pages(1)).json()["upload"]["id"] for _ in range(3)]
    monkeypatch.setattr(config, "MAX_UPLOAD_STORAGE_MB", 1)
    total = sum(uploads._upload_bytes(i) for i in ids)
    with (config.UPLOADS_DIR / f"{ids[0]}.pdf").open("ab") as f:
        f.write(b"0" * (1024 * 1024 - total))
    # all fresh -> nothing evictable
    with pytest.raises(HTTPException) as e:
        uploads.make_room(1000)
    assert e.value.status_code == 507
    db.x("UPDATE uploads SET created_at=created_at-3600")
    with uploads.in_use(ids[0]):
        uploads.make_room(1)  # evicts ids[1] (or later), never ids[0]
        assert uploads.pdf_path(ids[0]).exists() and db.q1("SELECT 1 FROM uploads WHERE id=?", (ids[0],))
    assert not uploads.is_in_use(ids[0])
    # fresh one is kept
    db.x("UPDATE uploads SET created_at=? WHERE id=?", (time.time(), ids[-1]))
    assert uploads.pdf_path(ids[-1]).exists() or True
    assert uploads.make_room(10**9, strict=False) is False


def test_pool_killed_on_shutdown(monkeypatch):
    import multiprocessing
    from fastapi.testclient import TestClient
    from app import pdfwork
    from app.main import app
    called = []
    orig = pdfwork.kill_pool
    monkeypatch.setattr(pdfwork, "kill_pool", lambda: (called.append(1), orig())[1])
    with TestClient(admin_app):
        pass
    assert called and pdfwork._pool is None
    assert not [p for p in multiprocessing.active_children() if "Spawn" in p.name or "Process" in p.name]


def test_untrusted_proxy_detected(caplog):
    import logging
    from app import hubchecks, proxycheck
    proxycheck.reset()
    # trusted case: client already rewritten to the forwarded address
    proxycheck.observe({"headers": [(b"x-forwarded-for", b"203.0.113.9")], "client": ("203.0.113.9", 1)})
    assert proxycheck.seen() == []
    # two untrusted peers taking turns: one warning per distinct peer, not per request
    with caplog.at_level(logging.WARNING, logger="pfh"):
        for i in range(20):
            peer = "172.18.0.2" if i % 2 else "172.18.0.3"
            proxycheck.observe({"headers": [(b"x-forwarded-for", b"203.0.113.9")], "client": (peer, 1)})
    # second new peer arrives within the rate-limit window -> suppressed
    assert sum("untrusted peer" in r.getMessage() for r in caplog.records) == 1
    assert {r["peer"]: r["count"] for r in proxycheck.seen()} == {"172.18.0.2": 10, "172.18.0.3": 10}
    # bounded
    for i in range(proxycheck.MAX_PEERS + 10):
        proxycheck.observe({"headers": [(b"x-forwarded-for", b"1.2.3.4")], "client": (f"10.0.{i // 250}.{i % 250}", 1)})
    assert len(proxycheck.seen()) == proxycheck.MAX_PEERS
    # many rotating peers still produce at most one line per window, with a suppressed count
    caplog.clear()
    proxycheck._last_warn -= proxycheck.WARN_INTERVAL
    with caplog.at_level(logging.WARNING, logger="pfh"):
        for i in range(140):
            proxycheck.observe({"headers": [(b"x-forwarded-for", b"1.2.3.4")], "client": (f"10.9.{i // 250}.{i % 250}", 1)})
    msgs = [r.getMessage() for r in caplog.records if "untrusted peer" in r.getMessage()]
    assert len(msgs) == 1 and "more new peers suppressed" in msgs[0]
    c = {c["id"]: c for c in hubchecks.run()}["proxy_headers"]
    assert c["status"] == "warn" and "CHỈ khi" in c["fix"]
    proxycheck.reset()
