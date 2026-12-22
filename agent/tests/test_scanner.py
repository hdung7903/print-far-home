"""docs/CONTRACT-v8.md "Scanning": scanimage parsing, option mapping, conversion, kill-on-timeout, client protocol."""
import asyncio
import io
import json
import os
import stat
import sys
import threading
import time

import pytest

from pfh_agent import scanner as sc

LIST_BROTHER = """device `brother4:bus1;dev1' is a Brother DCP-L2550DW USB scanner
device `v4l:/dev/video0' is a Noname Integrated Camera virtual device
"""
LIST_AIRSCAN = "device 'airscan:e0:Brother MFC-L2710DW' is a eSCL Brother MFC-L2710DW ip=192.168.1.20\n"
LIST_NONE = "\nNo scanners were identified. If you were expecting something different,\ncheck that the scanner is plugged in.\n"

OPTS_BROTHER = """
All options specific to device `brother4:bus1;dev1':
  Scan Mode:
    --mode Black & White|Gray[Error Diffusion]|True Gray|24bit Color|24bit Color[Fast] [24bit Color]
        Select the scan mode
    --resolution 100|150|200|300|400|600|1200|2400|4800|9600dpi [200]
        Sets the resolution of the scanned image.
    --source FlatBed|Automatic Document Feeder(left aligned)|Automatic Document Feeder(left aligned,Duplex) [Automatic Document Feeder(left aligned)]
        Selects the scan source (such as a document-feeder).
    --brightness -50..50% (in steps of 1) [inactive]
"""
OPTS_AIRSCAN = """
All options specific to device `airscan:e0:Brother MFC-L2710DW':
    --resolution 75..1200dpi (in steps of 1) [75]
    --mode Color|Gray|Lineart [Color]
    --source Flatbed|ADF [Flatbed]
"""
OPTS_BARE = "    --resolution 150|300 [300]\n"


def test_parse_devices():
    d = sc.parse_devices(LIST_BROTHER)
    assert d[0] == ("brother4:bus1;dev1", "Brother DCP-L2550DW") and d[1][0] == "v4l:/dev/video0"
    assert sc.parse_devices(LIST_AIRSCAN) == [("airscan:e0:Brother MFC-L2710DW", "Brother MFC-L2710DW")]
    assert sc.parse_devices(LIST_NONE) == [] and sc.parse_devices("") == [] and sc.parse_devices(None) == []


def test_parse_options_brother_and_airscan():
    o = sc.parse_options(OPTS_BROTHER)
    assert o["mode"]["values"] == ["Black & White", "Gray[Error Diffusion]", "True Gray", "24bit Color", "24bit Color[Fast]"]
    assert o["mode"]["default"] == "24bit Color"
    assert o["resolution"]["values"][:3] == ["100", "150", "200"] and o["resolution"]["values"][-1] == "9600"
    assert "brightness" not in o  # inactive
    assert len(o["source"]["values"]) == 3
    a = sc.parse_options(OPTS_AIRSCAN)
    assert a["resolution"]["range"] == (75.0, 1200.0) and a["resolution"]["values"] == []
    assert a["source"]["values"] == ["Flatbed", "ADF"]


def test_info_mapping():
    b = sc.info_from_output("brother4:bus1;dev1", "Brother DCP-L2550DW", OPTS_BROTHER)
    assert b.modes == {"Lineart": "Black & White", "Gray": "True Gray", "Color": "24bit Color"}
    assert b.sources == {"Flatbed": "FlatBed", "ADF": "Automatic Document Feeder(left aligned)"}
    assert b.wire() == {"id": "brother4:bus1;dev1", "name": "Brother DCP-L2550DW", "sources": ["Flatbed", "ADF"],
                        "resolutions": [100, 150, 200, 300, 400, 600, 1200], "modes": ["Color", "Gray", "Lineart"]}
    a = sc.info_from_output("airscan:x", "X", OPTS_AIRSCAN)
    assert a.wire()["resolutions"] == [75, 100, 150, 200, 300, 400, 600, 1200] and a.sources["ADF"] == "ADF"
    bare = sc.info_from_output("d", "D", OPTS_BARE)
    assert bare.wire()["sources"] == ["Flatbed"] and bare.wire()["modes"] == ["Color"] and bare.wire()["resolutions"] == [150, 300]
    assert not bare.has_mode and not bare.has_source


def test_friendly_errors_and_platform():
    assert "ADF" in sc.friendly_error("scanimage: sane_start: Document feeder out of documents")
    assert "bận" in sc.friendly_error("sane_start: Device busy")
    assert sc.friendly_error("weird failure\nlast line here").endswith("last line here")
    assert sc.friendly_error("") == "Quét không thành công"
    assert sc.unsupported_reason("win32") == "Chưa hỗ trợ quét trên Windows"
    assert sc.unsupported_reason("linux") == "" and sc.unsupported_reason("darwin") == ""


def _png(path, mode="RGB", size=(120, 160)):
    from PIL import Image
    Image.new(mode, size, "white").save(path, "PNG")


def test_convert_pdf_and_jpeg(tmp_path):
    p1, p2 = str(tmp_path / "a.png"), str(tmp_path / "b.png")
    _png(p1)
    _png(p2, "L")
    pdf = sc.convert_pages([p1, p2], "pdf", 300, str(tmp_path / "o.pdf"))
    data = open(pdf, "rb").read()
    assert data.startswith(b"%PDF-") and data.count(b"/Type /Page") >= 2
    jpg = sc.convert_pages([p1], "jpeg", 300, str(tmp_path / "o.jpg"))
    assert open(jpg, "rb").read(3) == b"\xff\xd8\xff"
    _png(str(tmp_path / "bw.png"), "1")
    assert open(sc.convert_pages([str(tmp_path / "bw.png")], "jpeg", 150, str(tmp_path / "bw.jpg")), "rb").read(2) == b"\xff\xd8"
    with pytest.raises(sc.ScanError, match="nhiều trang"):
        sc.convert_pages([p1, p2], "jpeg", 300, str(tmp_path / "x.jpg"))
    with pytest.raises(sc.ScanError):
        sc.convert_pages([], "pdf", 300, str(tmp_path / "x.pdf"))
    (tmp_path / "bad.png").write_bytes(b"not an image")
    with pytest.raises(sc.ScanError, match="Không đọc được"):
        sc.convert_pages([str(tmp_path / "bad.png")], "pdf", 300, str(tmp_path / "x.pdf"))


def test_size_cap(tmp_path, monkeypatch):
    p = str(tmp_path / "a.png")
    _png(p)
    monkeypatch.setattr(sc, "MAX_BYTES", 100)
    with pytest.raises(sc.ScanError, match="quá lớn"):
        sc.convert_pages([p], "pdf", 300, str(tmp_path / "o.pdf"))


class FakeRunner:
    """Scripted scanimage: records argv, writes a real PNG as stdout/batch output."""

    def __init__(self, pages=1, rc=0, err="", list_out=LIST_BROTHER, opts_out=OPTS_BROTHER):
        self.calls, self.pages, self.rc, self.err, self.list_out, self.opts_out = [], pages, rc, err, list_out, opts_out

    def __call__(self, argv, timeout, stdout_path=None, cancel=None, watch=None):
        self.calls.append(argv)
        if argv[:2] == ["scanimage", "-L"]:
            return 0, self.list_out
        if "-A" in argv:
            return 0, self.opts_out
        if any(a.startswith("--batch=") for a in argv):
            pat = next(a for a in argv if a.startswith("--batch="))[8:]
            for i in range(1, self.pages + 1):
                _png(pat % i)
            return self.rc, self.err
        if self.pages:
            _png(stdout_path)
        return self.rc, self.err


def svc(runner, platform="linux"):
    s = sc.ScannerService(runner=runner, platform=platform, which=lambda n: "/usr/bin/" + n)
    return s


def test_service_discovery_caches_and_skips_unsupported(tmp_path):
    r = FakeRunner(list_out=LIST_BROTHER + LIST_AIRSCAN)
    s = svc(r)
    wire = s.refresh()
    assert [w["id"] for w in wire] == ["brother4:bus1;dev1", "v4l:/dev/video0", "airscan:e0:Brother MFC-L2710DW"]
    n = len(r.calls)
    s.refresh()                      # cached within REFRESH_EVERY
    assert len(r.calls) == n
    s.refresh(force=True)            # only -L again; -A results are kept
    assert len(r.calls) == n + 1
    assert svc(r, "win32").refresh() == []
    assert sc.ScannerService(runner=r, platform="linux", which=lambda n: None).refresh() == []
    assert svc(FakeRunner(list_out=LIST_NONE)).refresh() == []


def test_scan_flatbed_pdf_command_and_result(tmp_path):
    r = FakeRunner()
    s = svc(r)
    s.refresh()
    path, mime = s.scan("brother4:bus1;dev1", {"resolution": 600, "mode": "Gray", "source": "Flatbed", "format": "pdf"}, str(tmp_path))
    assert mime == "application/pdf" and open(path, "rb").read(5) == b"%PDF-"
    argv = r.calls[-1]
    assert argv[:3] == ["scanimage", "-d", "brother4:bus1;dev1"] and argv[argv.index("--resolution") + 1] == "600"
    assert argv[argv.index("--mode") + 1] == "True Gray" and argv[argv.index("--source") + 1] == "FlatBed"
    assert not any(a.startswith("--batch") for a in argv)
    assert not s.active_for("brother4:bus1;dev1")


def test_scan_adf_multi_page_and_empty(tmp_path):
    r = FakeRunner(pages=3, rc=7, err="scanimage: sane_start: Document feeder out of documents")
    s = svc(r)
    s.refresh()
    w = tmp_path / "w1"
    w.mkdir()
    path, mime = s.scan("brother4:bus1;dev1", {"resolution": 300, "mode": "Color", "source": "ADF", "format": "pdf"}, str(w))
    assert open(path, "rb").read(5) == b"%PDF-" and any(a.startswith("--batch=") for a in r.calls[-1])
    # jpeg of several pages is refused cleanly
    w2 = tmp_path / "w2"
    w2.mkdir()
    with pytest.raises(sc.ScanError, match="nhiều trang"):
        s.scan("brother4:bus1;dev1", {"resolution": 300, "mode": "Color", "source": "ADF", "format": "jpeg"}, str(w2))
    # empty feeder
    r.pages = 0
    w3 = tmp_path / "w3"
    w3.mkdir()
    with pytest.raises(sc.ScanError, match="ADF"):
        s.scan("brother4:bus1;dev1", {"resolution": 300, "mode": "Color", "source": "ADF", "format": "pdf"}, str(w3))


def test_validation_errors(tmp_path):
    s = svc(FakeRunner())
    s.refresh()
    dev = "brother4:bus1;dev1"
    for bad in ({"resolution": 75}, {"resolution": True}, {"mode": "Rainbow"}, {"source": "Tray"}, {"format": "tiff"}):
        with pytest.raises(sc.ScanError):
            s.validate(dev, {"resolution": 300, "mode": "Color", "source": "Flatbed", "format": "pdf", **bad})
    with pytest.raises(sc.ScanError, match="Không tìm thấy"):
        s.validate("--evil", {})
    with pytest.raises(sc.ScanError, match="Windows"):
        svc(FakeRunner(), "win32").validate(dev, {})
    # defaults
    assert s.validate(dev, None)[1] == {"resolution": 300, "mode": "Color", "source": "Flatbed", "format": "pdf"}


def test_one_scan_at_a_time(tmp_path):
    gate = threading.Event()

    class Slow(FakeRunner):
        def __call__(self, argv, timeout, stdout_path=None, cancel=None, watch=None):
            if stdout_path:
                gate.wait(5)
            return super().__call__(argv, timeout, stdout_path, cancel, watch)
    s = svc(Slow())
    s.refresh()
    dev = "brother4:bus1;dev1"
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("r", s.scan(dev, {}, str(tmp_path))))
    t.start()
    for _ in range(100):
        if s.active_for(dev):
            break
        time.sleep(0.02)
    with pytest.raises(sc.ScanError, match="bận"):
        s.scan(dev, {}, str(tmp_path / "other"))
    gate.set()
    t.join(5)
    assert "r" in res


# ---- the real subprocess runner against a fake scanimage executable
def fake_scanimage(tmp_path, body):
    exe = tmp_path / "bin" / "scanimage"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("#!%s\n%s\n" % (sys.executable, body))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


@pytest.mark.skipif(os.name != "posix", reason="posix process groups")
def test_run_command_timeout_kills_process_group(tmp_path):
    exe = fake_scanimage(tmp_path, "import subprocess,sys,time\n"
                                  "subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])\n"
                                  "time.sleep(30)")
    t0 = time.monotonic()
    with pytest.raises(sc.ScanError, match="quá thời gian"):
        sc.run_command([exe, "-d", "x"], 1.0)
    assert time.monotonic() - t0 < 10


@pytest.mark.skipif(os.name != "posix", reason="posix")
def test_run_command_output_cap_cancel_and_text(tmp_path):
    exe = fake_scanimage(tmp_path, "import sys,time\nsys.stdout.buffer.write(b'x'*5000000)\nsys.stdout.flush()\ntime.sleep(30)")
    with pytest.raises(sc.ScanError, match="quá lớn"):
        sc.run_command([exe], 20.0, stdout_path=str(tmp_path / "o.bin"), max_out=1000)
    ev = threading.Event()
    threading.Timer(0.5, ev.set).start()
    exe2 = fake_scanimage(tmp_path / "b", "import time\ntime.sleep(30)")
    with pytest.raises(sc.ScanError, match="hủy"):
        sc.run_command([exe2], 20.0, cancel=ev)
    exe3 = fake_scanimage(tmp_path / "c", "import sys\nprint('hello')\nsys.stderr.write('boom')\nsys.exit(3)")
    rc, text = sc.run_command([exe3], 5.0)
    assert rc == 3 and "hello" in text and "boom" in text


# ---- client protocol
class FakeAgentCfg:
    server = "http://hub.test"
    token = "tok"
    auto_update = False


def make_agent(runner):
    from pfh_agent.client import Agent
    from pfh_agent.state import JobStore

    class B:
        pass
    ag = Agent(FakeAgentCfg(), B(), JobStore(os.path.join(os.environ["STATE_DIRECTORY"], "jobs.json")))
    ag.scanners = svc(runner)
    ag.scanners.refresh()
    sent = []

    async def send(msg):
        sent.append(msg)
    ag._send = send
    return ag, sent


def test_client_scan_flow_uploads_then_done(monkeypatch):
    ag, sent = make_agent(FakeRunner())
    posted = {}

    async def fake_upload(scan_id, path, mime):
        posted.update(id=scan_id, mime=mime, head=open(path, "rb").read(5))
    ag._upload_scan = fake_upload

    async def go():
        await ag._handle({"type": "scan", "scan_id": "abc123", "scanner": "brother4:bus1;dev1",
                          "options": {"resolution": 300, "mode": "Color", "source": "Flatbed", "format": "pdf"}})
        await asyncio.wait_for(asyncio.gather(*list(ag._bg)), 20)
    asyncio.run(go())
    assert [m["state"] for m in sent if m["type"] == "scan_status"] == ["scanning", "done"]
    assert posted == {"id": "abc123", "mime": "application/pdf", "head": b"%PDF-"}
    assert not ag._scan_runs


def test_client_scan_failures_and_bad_ids():
    ag, sent = make_agent(FakeRunner(rc=1, err="sane_start: Device busy"))

    async def go():
        await ag._handle({"type": "scan", "scan_id": "../evil", "scanner": "x"})        # ignored
        await ag._handle({"type": "scan", "scan_id": "s1", "scanner": "brother4:bus1;dev1", "options": {}})
        await asyncio.wait_for(asyncio.gather(*list(ag._bg)), 20)
        await ag._handle({"type": "scan", "scan_id": "s2", "scanner": "nope", "options": {}})
        await asyncio.wait_for(asyncio.gather(*list(ag._bg)), 20)
    asyncio.run(go())
    st = [(m["scan_id"], m["state"], m["error"]) for m in sent]
    assert ("s1", "failed", "Máy quét đang bận") in st
    assert any(x[0] == "s2" and x[1] == "failed" and "Không tìm thấy" in x[2] for x in st)
    assert not any(x[0] == "../evil" for x in st)


def test_client_rejects_second_scan_on_busy_scanner():
    gate = threading.Event()

    class Slow(FakeRunner):
        def __call__(self, argv, timeout, stdout_path=None, cancel=None, watch=None):
            if stdout_path:
                gate.wait(10)
            return super().__call__(argv, timeout, stdout_path, cancel, watch)
    ag, sent = make_agent(Slow())

    async def fake_upload(scan_id, path, mime):
        pass
    ag._upload_scan = fake_upload

    async def go():
        await ag._handle({"type": "scan", "scan_id": "a1", "scanner": "brother4:bus1;dev1", "options": {}})
        await asyncio.sleep(0.3)
        await ag._handle({"type": "scan", "scan_id": "a2", "scanner": "brother4:bus1;dev1", "options": {}})
        await ag._handle({"type": "scan_cancel", "scan_id": "a1"})
        gate.set()
        await asyncio.wait_for(asyncio.gather(*list(ag._bg)), 20)
    asyncio.run(go())
    assert any(m["scan_id"] == "a2" and m["state"] == "failed" and "bận" in m["error"] for m in sent)


def test_convert_pdf_streams_and_is_valid(tmp_path):
    from PIL import Image
    pages = []
    for i, mode in enumerate(("RGB", "L", "1", "RGBA")):
        p = str(tmp_path / f"p{i}.png")
        Image.new(mode, (200, 300)).save(p)
        pages.append(p)
    out = sc.convert_pages(pages, "pdf", 150, str(tmp_path / "o.pdf"))
    data = open(out, "rb").read()
    assert data.startswith(b"%PDF-") and data.count(b"/Type /Page ") == 4 and b"/Count 4" in data
    try:
        import pypdf
    except ImportError:
        return
    r = pypdf.PdfReader(out)
    assert len(r.pages) == 4 and round(float(r.pages[0].mediabox.width)) == 96


def test_convert_decodes_one_page_at_a_time(tmp_path, monkeypatch):
    from PIL import Image
    pages = []
    for i in range(5):
        p = str(tmp_path / f"p{i}.png")
        Image.new("RGB", (100, 100)).save(p)
        pages.append(p)
    live, peak, orig = [0], [0], sc._page_image

    def spy(img_mod, path):
        im = orig(img_mod, path)
        live[0] += 1
        peak[0] = max(peak[0], live[0])
        real_close = im.close

        def close():
            live[0] -= 1
            real_close()
        im.close = close
        return im
    monkeypatch.setattr(sc, "_page_image", spy)
    sc.convert_pages(pages, "pdf", 100, str(tmp_path / "o.pdf"))
    assert peak[0] == 1


def test_pixel_budget_rejected_before_decoding(tmp_path, monkeypatch):
    from PIL import Image
    pages = []
    for i in range(3):
        p = str(tmp_path / f"p{i}.png")
        Image.new("RGB", (1000, 1000)).save(p)
        pages.append(p)
    monkeypatch.setattr(sc, "MAX_TOTAL_PIXELS", 2_000_000)
    called = []
    monkeypatch.setattr(sc, "_page_image", lambda *a: called.append(1))
    with pytest.raises(sc.ScanError, match="quá lớn để xử lý"):
        sc.convert_pages(pages, "pdf", 600, str(tmp_path / "o.pdf"))
    assert not called
    monkeypatch.setattr(sc, "MAX_TOTAL_PIXELS", 10 ** 10)
    with pytest.raises(sc.ScanError, match="1200 dpi"):
        sc.convert_pages(pages, "pdf", 1200, str(tmp_path / "o.pdf"))
    assert not called


def test_parse_options_default_with_nested_brackets():
    # brother4 prints the default of --mode as "[24bit Color[Fast]]"; the option used to be dropped (no Gray/B&W modes)
    text = ("All options specific to device `brother4:bus1;dev1':\n"
            "    --mode 24bit Color[Fast]|Black & White|True Gray|Gray[Error Diffusion] [24bit Color[Fast]]\n"
            "        Select the scan mode\n"
            "    --resolution 100|150|200|300|400|600|1200|2400|4800|9600|19200dpi [200]\n"
            "    --brightness -50..50% (in steps of 1) [inactive]\n")
    o = sc.parse_options(text)
    assert o["mode"]["default"] == "24bit Color[Fast]"
    assert sc.map_modes(o["mode"]["values"]) == {"Color": "24bit Color[Fast]", "Lineart": "Black & White", "Gray": "True Gray"}
    assert "brightness" not in o and o["resolution"]["default"] == "200"


def test_parse_options_default_is_last_bracket_group():
    # a value containing " [" must not swallow the following values into the default
    o = sc.parse_options("    --mode Gray [Error Diffusion]|Color [Color]\n")
    assert o["mode"]["default"] == "Color"
    assert o["mode"]["values"] == ["Gray [Error Diffusion]", "Color"]
