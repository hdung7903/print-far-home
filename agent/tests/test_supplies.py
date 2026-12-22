"""Windows supplies: job bits, WMI codes, PJL parsing/mapping/policy, combination logic, backend integration."""
from types import SimpleNamespace

import pytest

from pfh_agent import pjlusb, printerstatus as ps
from pfh_agent.backends import windows as w
from pfh_agent.config import load_config

REAL = '@PJL INFO STATUS\r\nCODE=41100\r\nDISPLAY="No Paper"\r\nONLINE=FALSE\r\n\x0c'


def test_job_status_bits():
    assert ps.reasons_from_job_status([0x40]) == ["media-empty"]
    assert ps.reasons_from_job_status([0x400, 0x20]) == ["attention", "offline"]
    assert ps.reasons_from_job_status([0x200]) == ["attention"]
    assert ps.reasons_from_job_status([0x8, 0x10, 0]) == []          # spooling / printing are not problems
    assert ps.reasons_from_job_status([0x40 | 0x4, 0x40 | 0x80]) == []   # deleting / printed job: ignore
    assert ps.reasons_from_job_status(["x", None]) == []


def test_wmi_codes():
    r = ps.reasons_from_wmi
    assert r(detected=3) == ["media-low"] and r(detected=4) == ["media-empty"]
    assert r(detected=5) == ["toner-low"] and r(detected=6) == ["toner-empty"]
    assert r(detected=7) == ["door-open"] and r(detected=8) == ["media-jam"]
    assert r(detected=9) == ["offline"] and r(detected=10) == ["attention"] and r(detected=11) == ["output-full"]
    assert r(detected=2) == [] and r(detected=0) == [] and r(detected=1) == [] and r(detected=None) == []
    assert r(ext_status=7) == ["offline"] and r(ext_status=8) == ["paused"] and r(ext_status=3) == []
    assert r(detected=4, extended=[4]) == ["media-empty"]   # no duplicates


def test_wmi_extended_error_enum_differs_from_detected():
    """ExtendedDetectedErrorState: 9 Service Requested (NOT offline), 10 Output Bin Full, 11 Paper Problem, 13 User Intervention."""
    r = ps.reasons_from_wmi
    assert r(extended=[9]) == ["attention"] and "offline" not in r(extended=[9])
    assert r(extended=[10]) == ["output-full"] and r(extended=[11]) == ["attention"]
    assert r(extended=[12]) == ["attention"] and r(extended=[13]) == ["attention"] and r(extended=[14]) == ["attention"]
    assert r(extended=[15]) == [] and r(extended=[2]) == [] and r(extended=[0, 1]) == []
    assert r(extended=[4, 6]) == ["media-empty", "toner-empty"] and r(extended=[8]) == ["media-jam"]
    assert r(extended=5) == ["toner-low"]          # a scalar is tolerated
    assert r(detected=10, extended=[10]) == ["attention", "output-full"]


def test_job_reasons_only_head_or_printing():
    stuck_behind = [{"JobId": 1, "Position": 1, "Status": 0}, {"JobId": 2, "Position": 2, "Status": 0x40}]
    assert ps.reasons_from_jobs(stuck_behind) == []
    assert ps.reasons_from_jobs([{"JobId": 1, "Position": 1, "Status": 0x40}, {"JobId": 2, "Position": 2, "Status": 0}]) == ["media-empty"]
    assert ps.reasons_from_jobs([{"JobId": 1, "Position": 1, "Status": 0}, {"JobId": 2, "Position": 2, "Status": 0x10 | 0x400}]) == ["attention"]
    assert ps.reasons_from_jobs([{"JobId": 1, "Position": 1, "Status": 0x40 | 0x4}, {"JobId": 2, "Position": 2, "Status": 0x400}]) == ["attention"]
    assert ps.reasons_from_jobs([]) == [] and ps.reasons_from_jobs(None) == []


def test_parse_real_reply_and_variants():
    p = pjlusb.parse_reply(REAL)
    assert p == {"code": 41100, "display": "No Paper", "online": False}
    assert pjlusb.reasons_from_reply(p) == ["media-empty"]
    q = pjlusb.parse_reply('CODE=10001\nDISPLAY="READY"\nONLINE=TRUE\n')
    assert q["code"] == 10001 and q["online"] is True and pjlusb.reasons_from_reply(q) == []
    assert pjlusb.parse_reply("garbage")["code"] is None and pjlusb.reasons_from_reply(pjlusb.parse_reply("")) == []


@pytest.mark.parametrize("code,disp,want", [
    (10001, "READY", []), (10002, "", []), (10003, "WARMING UP", []), (10023, "PRINTING", []),
    (35078, "SLEEP", []), (40000, "SLEEP", []),
    (10006, "Toner Low", ["toner-low"]), (30016, "", ["toner-low"]), (30016, "Replace Toner", ["toner-empty"]),
    (40310, "Toner Ended", ["toner-empty"]), (40310, "No Toner", ["toner-empty"]),
    (41002, "", ["media-empty"]), (41100, "Load Paper", ["media-empty"]), (40100, "No Paper", ["media-empty"]),
    (42001, "", ["media-jam"]),
    (40021, "Cover Open", ["door-open"]), (40021, "", ["door-open"]),
    # unverified: non-blocking, non-notifying "warning" only
    (40022, "Jam Rear", ["warning"]), (40310, "", ["warning"]), (40310, "Replace Drum", ["warning"]),
    (40038, "", ["warning"]), (45999, "Strange", ["warning"]), (40500, "Drum End Soon", ["warning"]),
    (40501, "Replace Soon", ["warning"]), (30999, "Whatever", []),
])
def test_pjl_code_mapping(code, disp, want):
    assert pjlusb.reasons_from_reply({"code": code, "display": disp, "online": True}) == want


def test_pick_interface():
    c = [{"path": r"\\?\usb#vid_04f9&pid_2b0a#a", "port": "USB001", "ids": "USBPRINT\\BROTHERHL-L2360D_SERIES"},
         {"path": r"\\?\usb#vid_04f9&pid_0001#b", "port": "USB002", "ids": "USBPRINT\\BROTHERMFC-J1010DW"}]
    assert pjlusb.pick_interface(c, "USB002")["port"] == "USB002"
    assert pjlusb.pick_interface(c, "", pjlusb.model_token("Brother HL-L2360D series"))["port"] == "USB001"
    assert pjlusb.pick_interface(c, "USB009") is None            # ambiguous: refuse to guess between two devices
    assert pjlusb.pick_interface(c[:1], "")["port"] == "USB001"  # a single Brother interface is the one
    assert pjlusb.model_token("Brother HL-L2360D series") == "HLL2360D"


def test_combine_logic():
    base = ps.status_from_win(0)
    assert base["state"] == "idle"
    c = ps.combine_status(base, ["media-empty"], [])
    assert c["state"] == "stopped" and c["reasons"] == ["media-empty"] and c["accepting"] is True
    c = ps.combine_status(ps.status_from_win(ps.ST_TONER_LOW), ["toner-empty", "media-low"], ["media-empty"])
    assert c["reasons"] == ["media-empty", "toner-empty"] and c["state"] == "stopped"      # empty supersedes low
    c = ps.combine_status(base, ["toner-low", "media-low"])
    assert c["state"] == "idle" and c["reasons"] == ["media-low", "toner-low"]               # warnings do not stop
    c = ps.combine_status(base, ["offline"])
    assert c["accepting"] is False and c["state"] == "stopped"
    c = ps.combine_status(ps.status_from_win(ps.ST_PRINTING), ["output-full", "attention", "warning"])
    assert c["state"] == "printing"            # new reasons never produce "stopped" alone (old hubs would see no reason)
    assert ps.combine_status(base, ["warning"])["state"] == "idle"
    for r in ("offline", "media-empty", "media-jam", "door-open", "toner-empty", "error", "paused"):
        assert ps.combine_status(base, [r])["state"] == "stopped"
    assert ps.combine_status(base)["reasons"] == [] and base["reasons"] == []                 # input not mutated


# ---- probe policy

class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def test_probe_skipped_while_job_prints():
    calls = []
    p = pjlusb.PjlProbe(True, opener=lambda *a: calls.append(a) or REAL, busy=lambda printer: True)
    assert p.preflight("HL", "USB001") is None and p.reasons("HL", "USB001") == [] and calls == []


def test_probe_failure_falls_back_silently_with_backoff(caplog):
    clk, n = Clock(), []

    def boom(*a):
        n.append(1)
        raise OSError("access denied")
    p = pjlusb.PjlProbe(True, opener=boom, clock=clk)
    with caplog.at_level("DEBUG", logger="pfh_agent.pjl"):
        assert p.reasons("HL", "USB001") == [] and len(n) == 1
        assert p.reasons("HL", "USB001") == [] and len(n) == 1      # backing off: no second attempt
        clk.t += 31
        assert p.reasons("HL", "USB001") == [] and len(n) == 2
        clk.t += 40
        assert p.reasons("HL", "USB001") == [] and len(n) == 2      # backoff doubled to 60 s
    infos = [r for r in caplog.records if r.levelname == "INFO"]
    assert len(infos) == 1                                         # only the first failure is INFO
    assert "error" in p.last["HL"]


def test_probe_success_cached_and_resets():
    clk, n = Clock(), []
    p = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or REAL, clock=clk)
    assert p.reasons("HL", "USB001") == ["media-empty"]
    assert p.reasons("HL", "USB001") == ["media-empty"] and len(n) == 1
    clk.t += 121                                                       # problem reply: refine every 2 min
    p.reasons("HL", "USB001")
    assert len(n) == 2 and "raw" in p.last["HL"]


def test_probe_disabled_and_unparsable():
    assert pjlusb.PjlProbe(False, opener=lambda *a: REAL).reasons("HL", "USB001") == []
    p = pjlusb.PjlProbe(True, opener=lambda *a: "nothing useful")
    assert p.reasons("HL", "USB001") == [] and "error" in p.last["HL"]


def test_query_usb_off_windows():
    if pjlusb.sys.platform != "win32":
        with pytest.raises(OSError):
            pjlusb.query_usb("HL", "USB001")


# ---- backend integration (fake win32print)

class FakeWin32:
    PRINTER_ENUM_LOCAL = 2
    PRINTER_ENUM_CONNECTIONS = 4

    def __init__(self, status=0, jobs=(), port="USB001", driver="Brother HL-L2360D series"):
        self.status, self.jobs, self.port, self.driver = status, list(jobs), port, driver

    def OpenPrinter(self, n): return 1
    def ClosePrinter(self, h): pass
    def GetPrinter(self, h, lvl): return {"Status": self.status, "Attributes": 0, "pPortName": self.port, "pDriverName": self.driver}
    def EnumJobs(self, h, a, b, lvl): return list(self.jobs)


def backend(monkeypatch, fake, wmi=None, pjl=None, **kw):
    monkeypatch.setattr(w, "win32print", fake)
    b = w.WindowsBackend(**kw)
    b.wmi_fn = wmi or (lambda name: {})
    if pjl is not None:
        b._pjl = pjlusb.PjlProbe(True, opener=pjl, busy=b._printing_on)
    return b


def test_backend_idle_status_zero_but_pjl_says_no_paper(monkeypatch):
    b = backend(monkeypatch, FakeWin32(0), pjl=lambda *a: REAL)
    st = b.printer_status("HL")
    assert st["reasons"] == ["media-empty"] and st["state"] == "stopped"


def test_backend_job_bits_and_wmi(monkeypatch):
    b = backend(monkeypatch, FakeWin32(0, jobs=[{"JobId": 1, "Status": 0x40}]),
                wmi=lambda n: {"detected": 5, "extended": [], "ext_status": 3})
    st = b.printer_status("HL")
    assert st["reasons"] == ["media-empty", "toner-low"] and st["state"] == "stopped"


def test_backend_pjl_not_queried_with_queued_jobs_or_our_job(monkeypatch):
    calls = []
    op = lambda *a: calls.append(a) or REAL
    b = backend(monkeypatch, FakeWin32(0, jobs=[{"JobId": 1, "Status": 0x10}]), pjl=op)
    assert b.printer_status("HL")["reasons"] == [] and calls == []
    b = backend(monkeypatch, FakeWin32(0), pjl=op)
    b._live.append(SimpleNamespace(printer="HL", state="printing", submitted_at=__import__("time").time()))
    assert b.printer_status("HL")["reasons"] == [] and calls == []
    b._live[0].state = "completed"
    assert b.printer_status("HL")["reasons"] == ["media-empty"] and len(calls) == 1


def test_backend_pjl_policy(monkeypatch):
    calls = []
    op = lambda *a: calls.append(a) or REAL
    b = backend(monkeypatch, FakeWin32(0, port="IP_1.2.3.4"), pjl=op)
    assert b.printer_status("HL")["reasons"] == [] and calls == []         # not USB
    b = backend(monkeypatch, FakeWin32(0, driver="Generic"), pjl=op)
    assert b.printer_status("Printer1")["reasons"] == [] and calls == []   # not Brother
    b = backend(monkeypatch, FakeWin32(0, driver="Generic"), pjl=op, pjl_status=True)
    assert b.printer_status("Printer1")["reasons"] == ["media-empty"]       # forced on
    b = backend(monkeypatch, FakeWin32(0), pjl=op, pjl_status=False)
    n = len(calls)
    assert b.printer_status("HL")["reasons"] == [] and len(calls) == n      # forced off


def test_backend_failures_never_break_status(monkeypatch):
    def boom(*a): raise OSError("x")
    b = backend(monkeypatch, FakeWin32(ps.ST_TONER_LOW), wmi=lambda n: 1 / 0, pjl=boom)
    st = b.printer_status("HL")
    assert st["reasons"] == ["toner-low"] and st["state"] == "idle"
    assert b._wmi_off.get("HL", 0) > 0          # WMI failure: backed off per printer, not retried every poll


def test_wmi_timeout(monkeypatch):
    import time
    ok, v = w.run_with_timeout(lambda: time.sleep(2), 0.05)
    assert not ok and isinstance(v, TimeoutError)
    assert w.run_with_timeout(lambda: 5, 1) == (True, 5)


# ---- polling interval and config

def test_status_poll_defaults(tmp_path):
    from pfh_agent import client as cl
    from pfh_agent.state import JobStore
    cfg = SimpleNamespace(server="http://x", token="t")
    a = cl.Agent(cfg, w.WindowsBackend(), JobStore(str(tmp_path / "s.json")))
    assert a.status_poll() == 15.0
    a.cfg = SimpleNamespace(server="http://x", token="t", status_poll=30)
    assert a.status_poll() == 30.0
    from test_state_client import FakeBackend
    assert cl.Agent(cfg, FakeBackend(), JobStore(str(tmp_path / "t.json"))).status_poll() == 60.0


def test_config_flags():
    env = {"PFH_SERVER": "https://h.example", "PFH_TOKEN": "t"}
    c = load_config([], env, config_paths=[])
    assert c.status_poll == 0 and c.pjl_status is None
    c = load_config([], {**env, "PFH_STATUS_POLL": "1", "PFH_PJL_STATUS": "off"}, config_paths=[])
    assert c.status_poll == 5.0 and c.pjl_status is False
    c = load_config([], {**env, "PFH_STATUS_POLL": "20", "PFH_PJL_STATUS": "1"}, config_paths=[])
    assert c.status_poll == 20.0 and c.pjl_status is True


def test_diagnostics_pjl_line():
    from pfh_agent.diagnostics.windows import pjl_checks
    ok = pjl_checks([("HL", "USB001", "Brother"), ("Net", "IP_1", "x")], lambda n, p, d: pjlusb.diagnostic_line(
        pjlusb.PjlProbe(True, opener=lambda *a: REAL), n, p, d))
    assert len(ok) == 1 and ok[0]["id"] == "pjl_status" and "41100" in ok[0]["detail"] and "No Paper" in ok[0]["detail"]

    def boom(*a): raise OSError("không mở được")
    bad = pjl_checks([("HL", "USB001", "B")], lambda n, p, d: pjlusb.diagnostic_line(pjlusb.PjlProbe(True, opener=boom), n, p, d))
    assert bad[0]["status"] == "info" and "không mở được" in bad[0]["detail"]


# ---- rare / event-driven probing, stickiness, hysteresis, preflight

def reply(code, disp=""):
    return 'CODE=%d\r\nDISPLAY="%s"\r\nONLINE=TRUE\r\n\x0c' % (code, disp)


def test_idle_ok_every_30_min_and_sleep_never():
    clk, n = Clock(), []
    p = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or reply(10001, "READY"), clock=clk)
    p.reasons("HL", "USB001")
    clk.t += 1700
    p.reasons("HL", "USB001")
    assert len(n) == 1
    clk.t += 200
    p.reasons("HL", "USB001")
    assert len(n) == 2
    clk.t += 1900
    p.reasons("HL", "USB001", problem=True)      # a known problem: at most every 2 min
    assert len(n) == 3
    clk.t += 60
    p.reasons("HL", "USB001", problem=True)
    assert len(n) == 3
    clk.t += 70
    p.reasons("HL", "USB001", problem=True)
    assert len(n) == 4
    n.clear()
    s = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or reply(35078, "SLEEP"), clock=clk)
    s.reasons("HL", "USB001")
    clk.t += 99999
    s.reasons("HL", "USB001")
    assert len(n) == 1                            # asleep: not touched until a job
    s.schedule("HL")                              # job finished: look ~60 s later
    clk.t += 30
    s.reasons("HL", "USB001")
    assert len(n) == 1
    clk.t += 40
    s.reasons("HL", "USB001")
    assert len(n) == 2


def test_busy_returns_sticky_reasons_for_10_min():
    clk, busy = Clock(), [False]
    p = pjlusb.PjlProbe(True, opener=lambda *a: reply(10006, "Toner Low"), busy=lambda _p: busy[0], clock=clk)
    assert p.reasons("HL", "USB001") == ["toner-low"]
    busy[0] = True
    clk.t += 300
    assert p.reasons("HL", "USB001") == ["toner-low"]
    clk.t += 400
    assert p.reasons("HL", "USB001") == []


def test_unverified_code_logged_once_at_info(caplog):
    p = pjlusb.PjlProbe(True, opener=lambda *a: reply(40310, "Weird"), clock=Clock())
    with caplog.at_level("INFO", logger="pfh_agent.pjl"):
        p._do("HL", "USB001", "", 3)
        p._do("HL", "USB001", "", 3)
    assert len([r for r in caplog.records if "CODE=40310" in r.getMessage()]) == 1


def test_abandoned_call_disables_pjl_with_warning(caplog):
    calls = []

    def runner(fn, t):
        calls.append(t)
        return False, pjlusb.Abandoned("hang")
    p = pjlusb.PjlProbe(True, opener=lambda *a: REAL, runner=runner, clock=Clock())
    with caplog.at_level("WARNING", logger="pfh_agent.pjl"):
        assert p.reasons("HL", "USB001") == []
    assert p.disabled and any(r.levelname == "WARNING" for r in caplog.records)
    assert p.reasons("HL", "USB001") == [] and p.preflight("HL", "USB001") is None and len(calls) == 1


def test_hold_hysteresis():
    t = [0.0]
    h = ps.ReasonHold(clock=lambda: t[0])
    assert h.apply("p", {"toner-low"}) == {"toner-low"}
    t[0] = 30
    assert h.apply("p", set()) == {"toner-low"}       # absent once, 30 s
    t[0] = 50
    assert h.apply("p", set()) == {"toner-low"}       # absent twice but < 60 s
    t[0] = 70
    assert h.apply("p", set()) == set()               # >= 2 polls and >= 60 s
    assert h.apply("p", {"toner-low"}) == {"toner-low"}
    t[0] = 71
    assert h.apply("p", set()) == {"toner-low"}
    assert h.apply("p", {"toner-low"}) == {"toner-low"}   # came back: counter reset


def test_toner_low_does_not_realert_across_a_job(monkeypatch):
    """toner-low from PJL, then a job (probe busy, GetPrinter says nothing), then idle again: the reason never drops."""
    fake = FakeWin32(0)
    clk = Clock()
    b = backend(monkeypatch, fake)
    b._pjl = pjlusb.PjlProbe(True, opener=lambda *a: reply(10006, "Toner Low"), busy=b._printing_on, clock=clk)
    b._hold = ps.ReasonHold(clock=clk)
    seen = [b.printer_status("HL")["reasons"]]
    fake.jobs = [{"JobId": 1, "Status": 0x10}]       # job printing: spooler queue busy
    for _ in range(4):
        clk.t += 15
        seen.append(b.printer_status("HL")["reasons"])
    fake.jobs = []
    for _ in range(4):
        clk.t += 15
        seen.append(b.printer_status("HL")["reasons"])
    assert all(r == ["toner-low"] for r in seen)


# ---- preflight: sequential, capped, then SumatraPDF

def test_preflight_message_and_skips(monkeypatch):
    b = backend(monkeypatch, FakeWin32(0), pjl=lambda *a: reply(41100, "No Paper"))
    assert b.preflight("HL") == "Máy in đang hết giấy — job sẽ in khi có giấy"
    # spool job exists -> skipped, no query
    calls = []
    b = backend(monkeypatch, FakeWin32(0, jobs=[{"JobId": 1, "Status": 0x10}]), pjl=lambda *a: calls.append(1) or REAL)
    assert b.preflight("HL") == "" and calls == []
    # backoff -> skipped
    b = backend(monkeypatch, FakeWin32(0), pjl=lambda *a: (_ for _ in ()).throw(OSError("x")))
    assert b.preflight("HL") == ""
    n = []
    b._pjl.opener = lambda *a: n.append(1) or REAL
    assert b.preflight("HL") == "" and n == []
    # not Brother/USB -> skipped
    b = backend(monkeypatch, FakeWin32(0, port="IP_1"), pjl=lambda *a: n.append(1) or REAL)
    assert b.preflight("HL") == "" and n == []


def test_preflight_cap_and_abandon_do_not_delay(monkeypatch):
    import time
    b = backend(monkeypatch, FakeWin32(0))
    b._pjl = pjlusb.PjlProbe(True, opener=lambda *a: time.sleep(5) or REAL, busy=b._printing_on)
    t0 = time.monotonic()
    assert b.preflight("HL") == ""
    assert time.monotonic() - t0 < 2.5 and b._pjl.disabled


def test_sumatra_launched_only_after_probe_returned(monkeypatch, tmp_path):
    order = []
    b = backend(monkeypatch, FakeWin32(0), pjl=lambda *a: order.append("probe-start") or order.append("probe-end") or REAL)
    monkeypatch.setattr(w.WindowsBackend, "find_sumatra", lambda self: "S.exe")
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **k: order.append("sumatra") or SimpleNamespace(poll=lambda: None))
    from pfh_agent import client as cl
    from pfh_agent.state import JobStore
    import asyncio, os
    a = cl.Agent(SimpleNamespace(server="http://x", token="t"), b, JobStore(str(tmp_path / "s.json")))
    a.tmpdir = str(tmp_path)

    async def send(m): pass
    a._send = send

    async def dl(url, path): open(path, "wb").write(b"%PDF")
    a._download = dl

    async def mon(run): pass
    a._monitor = mon
    run = cl.JobRun("j1")
    asyncio.run(a._run_job(run, {"printer_id": "HL", "download_url": "http://x/f", "filename": "a.pdf"}))
    assert order == ["probe-start", "probe-end", "sumatra"]
    assert run.message.startswith("Máy in đang hết giấy")


# ---- IEEE-1284 gate, read loop, bad replies, WMI cache, diagnostics

def test_ieee1284_pjl_detection():
    f = pjlusb.ieee1284_pjl
    hl2360 = "MFG:Brother;CMD:PJL,PCL,PCLXL,URF;MDL:HL-L2360D series;CLS:PRINTER;"
    assert f(hl2360) is True
    assert f("MFG:Brother;COMMAND SET:PJL,HBP;MDL:HL-1110 series;") is True
    assert f("MFG:Brother;CMD:HBP;MDL:HL-1110 series;CLS:PRINTER;") is False      # GDI printer
    assert f("MFG:Brother;CMD:PCL;MDL:DCP-T310;") is False
    assert f("MFG:Brother;MDL:X;") is None and f("") is None
    raw = b"\x00\x20" + b"MFG:B;CMD:PJL;MDL:HL-L2360D;\x00"[:30]
    assert pjlusb.ieee1284_text(raw).startswith("MFG:B")
    assert pjlusb.ieee1284_text(b"MFG:B;CMD:PJL;") == "MFG:B;CMD:PJL;"


def test_no_pjl_printer_never_queried_again(caplog):
    n = []

    def op(*a):
        n.append(1)
        raise pjlusb.NoPjl("IEEE-1284 id không liệt kê PJL")
    p = pjlusb.PjlProbe(True, opener=op, clock=Clock())
    with caplog.at_level("INFO", logger="pfh_agent.pjl"):
        assert p.reasons("HL", "USB001") == [] and p.preflight("HL", "USB001") is None
        assert p.reasons("HL", "USB001") == []
    assert len(n) == 1 and not p.disabled
    assert p.diagnose("HL", "USB001")[0] == "info" and "không áp dụng" in p.diagnose("HL", "USB001")[1]


def test_three_unparseable_replies_disable_printer():
    clk, n = Clock(), []
    p = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or "garbage", clock=clk)
    for _ in range(6):
        clk.t += 700
        p.reasons("HL", "USB001")
    assert len(n) == 3 and p._state["HL"]["off"] is True and not p.disabled


def test_force_flag_reaches_query_usb(monkeypatch):
    seen = []
    monkeypatch.setattr(pjlusb, "query_usb", lambda pr, po, m, t, force=False: seen.append(force) or REAL)
    pjlusb.PjlProbe(True, force=True).reasons("HL", "USB001")
    pjlusb.PjlProbe(True).reasons("HL2", "USB001")
    assert seen == [True, False]


def test_read_loop_zero_byte_partial_and_stale():
    t = [0.0]
    sleeps = []
    chunks = [b"", b"", b"@PJL INFO STATUS\r\nCODE=10", b"001\r\nDISPLAY=\"READY\"\r\n\x0c", b"never"]

    def read(rem):
        return chunks.pop(0)

    def sleep(s):
        sleeps.append(s)
        t[0] += s
    out = pjlusb.read_loop(read, 10.0, clock=lambda: t[0], sleep=sleep)
    assert out.endswith(b"\x0c") and b"CODE=10001" in out and sleeps == [0.1, 0.1] and chunks == [b"never"]
    # deadline: nothing ever arrives -> returns empty at the deadline instead of spinning
    t[0] = 0.0
    assert pjlusb.read_loop(lambda r: b"", 0.35, clock=lambda: t[0], sleep=sleep) == b""
    # stale input is drained before the write
    stale = [b"old1", b"old2", b"", b"fresh"]
    assert pjlusb.drain(lambda r: stale.pop(0)) == b"old1old2" and stale == [b"fresh"]


def test_fatal_and_abandoned_disable_with_warning(caplog):
    def fatal(*a): raise pjlusb.Fatal("hết giờ khi ghi vào máy in")
    p = pjlusb.PjlProbe(True, opener=fatal, clock=Clock())
    with caplog.at_level("WARNING", logger="pfh_agent.pjl"):
        p.reasons("HL", "USB001")
    assert p.disabled and any(r.levelname == "WARNING" for r in caplog.records)


def test_wmi_cached_60s_and_dead_after_abandon(monkeypatch):
    calls = []
    b = backend(monkeypatch, FakeWin32(0), wmi=lambda n: calls.append(1) or {"detected": 5})
    t = [1000.0]
    monkeypatch.setattr(w.time, "monotonic", lambda: t[0])
    assert b.printer_status("HL")["reasons"] == ["toner-low"]
    t[0] += 30
    b.printer_status("HL")
    assert len(calls) == 1
    t[0] += 40
    b.printer_status("HL")
    assert len(calls) == 2
    b2 = backend(monkeypatch, FakeWin32(0))
    monkeypatch.setattr(w, "run_with_timeout", lambda fn, t: (False, pjlusb.Abandoned("x")))
    assert b2.printer_status("HL")["reasons"] == [] and b2._wmi_dead
    monkeypatch.setattr(w, "run_with_timeout", lambda fn, t: (_ for _ in ()).throw(AssertionError("WMI used again")))
    b2.printer_status("HL")


def test_diagnostics_honour_flag_busy_and_probe(monkeypatch):
    b = backend(monkeypatch, FakeWin32(0), pjl=lambda *a: REAL, pjl_status=False)
    assert b.pjl_diagnostic("HL", "USB001", "Brother HL")[1].startswith("@PJL INFO STATUS: tắt")
    b = backend(monkeypatch, FakeWin32(0, jobs=[{"JobId": 1, "Status": 0x10}]), pjl=lambda *a: REAL)
    assert "bỏ qua" in b.pjl_diagnostic("HL", "USB001", "Brother HL")[1]
    b = backend(monkeypatch, FakeWin32(0), pjl=lambda *a: REAL)
    st, txt = b.pjl_diagnostic("HL", "USB001", "Brother HL")
    assert st == "ok" and "41100" in txt and "No Paper" in txt
    assert b.pjl_diagnostic("N", "IP_1", "Generic")[0] == "info"


def test_run_diagnostics_passes_pjl_fn(monkeypatch):
    from pfh_agent import diagnostics as d
    from pfh_agent.diagnostics import windows as dw
    seen = {}
    monkeypatch.setattr(dw, "diagnose", lambda dl, pjl_fn=None: seen.setdefault("fn", pjl_fn) and ({}, [], []))
    fn = lambda *a: ("ok", "x")
    d.run_diagnostics(system="windows", pjl_fn=fn)
    assert seen["fn"] is fn


def test_preflight_talk_timeout_plus_cancel_grace_fits_wall():
    from pfh_agent import pjlusb
    t = pjlusb.PREFLIGHT_CAP - pjlusb.cancel_grace(1.0) - 0.15
    assert t + pjlusb.cancel_grace(t) < pjlusb.PREFLIGHT_CAP
    assert pjlusb.IO_TIMEOUT + pjlusb.cancel_grace(pjlusb.IO_TIMEOUT) < pjlusb.IO_TIMEOUT + pjlusb.cancel_grace(pjlusb.IO_TIMEOUT) + 0.5


# ---- round 3

def test_query_usb_deadline_covers_enumeration(monkeypatch):
    import time
    seen = {}
    monkeypatch.setattr(pjlusb.sys, "platform", "win32")
    monkeypatch.setattr(pjlusb, "enumerate_usbprint", lambda: time.sleep(0.3) or [
        {"path": r"\\?\usb#vid_04f9&pid_1#a", "port": "USB001", "ids": ""}])
    monkeypatch.setattr(pjlusb, "talk", lambda path, payload, timeout, force=False, deadline=None: seen.update(dl=deadline) or REAL)
    t0 = time.monotonic()
    pjlusb.query_usb("HL", "USB001", "", 1.2)
    assert seen["dl"] <= t0 + 1.2 + 0.05           # started before enumeration, not after it
    monkeypatch.setattr(pjlusb, "enumerate_usbprint", lambda: time.sleep(0.3) or [
        {"path": r"\\?\usb#vid_04f9&pid_1#a", "port": "USB001", "ids": ""}])
    with pytest.raises(OSError):
        pjlusb.query_usb("HL", "USB001", "", 0.2)   # enumeration alone used the budget


def test_abandoned_preflight_holds_lock_until_worker_ends():
    import threading, time
    lock, info = threading.Lock(), {}

    def runner(fn, t):
        def work():
            time.sleep(0.4)
            info["locked_at_end"] = lock.locked()
        th = threading.Thread(target=work, daemon=True)
        th.start()
        ab = pjlusb.Abandoned("x")
        ab.thread = th
        return False, ab
    p = pjlusb.PjlProbe(True, opener=lambda *a: REAL, runner=runner, lock=lock)
    t0 = time.monotonic()
    assert p.preflight("HL", "USB001") is None
    assert info["locked_at_end"] is True                 # still holding _io_lock while the worker was finishing
    assert time.monotonic() - t0 >= 0.35
    assert not p.disabled                                # the worker did finish: slow, not stuck


def test_abandoned_and_still_alive_disables():
    import threading
    stop = threading.Event()
    th = threading.Thread(target=stop.wait, daemon=True)
    th.start()

    def runner(fn, t):
        ab = pjlusb.Abandoned("x")
        ab.thread = th
        return False, ab
    monkey = pjlusb.cancel_grace
    p = pjlusb.PjlProbe(True, opener=lambda *a: REAL, runner=runner)
    p._settle = lambda val, timeout: val.thread.join(0.05) or val.thread.is_alive()
    p.preflight("HL", "USB001")
    stop.set()
    assert p.disabled


def test_sumatra_waits_for_abandoned_preflight(monkeypatch):
    import threading, time
    b = backend(monkeypatch, FakeWin32(0))
    order = []

    def runner(fn, t):
        def work():
            time.sleep(0.3)
            order.append("worker-end")
        th = threading.Thread(target=work, daemon=True)
        th.start()
        ab = pjlusb.Abandoned("x")
        ab.thread = th
        return False, ab
    b._pjl = pjlusb.PjlProbe(True, opener=lambda *a: REAL, busy=b._printing_on, runner=runner, lock=b._io_lock)
    monkeypatch.setattr(w.WindowsBackend, "find_sumatra", lambda self: "S.exe")
    monkeypatch.setattr(w.subprocess, "Popen", lambda *a, **k: order.append("sumatra") or SimpleNamespace(poll=lambda: None))
    b.preflight("HL")
    open(__import__("os").devnull).close()
    b.print_pdf("HL", __file__, {}, "t")
    assert order == ["worker-end", "sumatra"]


def test_slow_supplies_keep_30_min_and_10003_quiet():
    clk, n = Clock(), []
    p = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or reply(10006, "Toner Low"), clock=clk)
    p.reasons("HL", "USB001")
    clk.t += 125                                     # toner-low is a warning: not a 2 min refine
    p.reasons("HL", "USB001", problem=False)
    assert len(n) == 1
    clk.t += 1700
    p.reasons("HL", "USB001")
    assert len(n) == 2
    n.clear()
    q = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or reply(10003, "WARMING UP"), clock=clk)
    q.reasons("HL", "USB001")
    clk.t += 600
    q.reasons("HL", "USB001")
    assert len(n) == 1
    n.clear()
    r = pjlusb.PjlProbe(True, opener=lambda *a: n.append(1) or reply(41100, "No Paper"), clock=clk)
    r.reasons("HL", "USB001")
    clk.t += 125
    r.reasons("HL", "USB001")
    assert len(n) == 2                               # blocking reason: refine every 2 min


def test_stale_sticky_media_empty_cleared_while_printing(monkeypatch):
    fake = FakeWin32(0)
    clk = Clock()
    b = backend(monkeypatch, fake)
    b._pjl = pjlusb.PjlProbe(True, opener=lambda *a: REAL, busy=b._printing_on, clock=clk)
    b._hold = ps.ReasonHold(clock=clk)
    assert b.printer_status("HL")["reasons"] == ["media-empty"]
    fake.jobs = [{"JobId": 1, "Position": 1, "Status": 0x10}]    # paper was loaded, the job is now printing
    clk.t += 15
    st = b.printer_status("HL")
    assert st["reasons"] == [] and st["state"] == "idle"
    # busy but no printing evidence yet: blocking reasons are not sticky either
    p = pjlusb.PjlProbe(True, opener=lambda *a: REAL, busy=lambda _p: False, clock=clk)
    p.reasons("HL", "USB001")
    p.busy = lambda _p: True
    assert p.reasons("HL", "USB001") == []


def test_hold_never_delays_getprinter_reasons():
    t = [0.0]
    h = ps.ReasonHold(clock=lambda: t[0])
    paused = ps.status_from_win(ps.ST_PAUSED)
    first = ps.combine_status(paused, ["toner-low"], hold=lambda r: h.apply("p", r))
    assert first["reasons"] == ["paused", "toner-low"]
    t[0] = 1
    second = ps.combine_status(ps.status_from_win(0), [], hold=lambda r: h.apply("p", r))
    assert "paused" not in second["reasons"] and second["state"] != "stopped"   # cleared at once
    assert second["reasons"] == ["toner-low"]                                     # extra source still held


def test_id_unreadable_three_strikes():
    clk, n = Clock(), []

    def op(*a):
        n.append(1)
        raise pjlusb.IdUnreadable("x")
    p = pjlusb.PjlProbe(True, opener=op, clock=clk)
    for _ in range(6):
        clk.t += 700
        p.reasons("HL", "USB001")
    assert len(n) == 3 and p._state["HL"]["off"] and not p.disabled
