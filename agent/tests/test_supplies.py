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
    assert r(detected=2) == [] and r(detected=0) == [] and r(detected=None) == []
    assert r(extended=[4, 6]) == ["media-empty", "toner-empty"]
    assert r(ext_status=7) == ["offline"] and r(ext_status=8) == ["paused"] and r(ext_status=3) == []
    assert r(printer_state=5) == ["media-empty"] and r(printer_state=19) == ["toner-empty"]
    assert r(detected=4, printer_state=5) == ["media-empty"]   # no duplicates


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
    (41002, "", ["media-empty"]), (41100, "Load Paper", ["media-empty"]),
    (42001, "", ["media-jam"]), (40022, "Jam Rear", ["media-jam"]),
    (40021, "Cover Open", ["door-open"]), (40021, "", ["door-open"]),
    (40310, "", ["attention"]), (40310, "Replace Drum", ["attention"]), (40038, "", ["attention"]),
    (45999, "Strange", ["attention"]), (30999, "Whatever", []),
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
    c = ps.combine_status(ps.status_from_win(ps.ST_PRINTING), ["output-full"])
    assert c["state"] == "stopped"
    assert ps.combine_status(base)["reasons"] == [] and base["reasons"] == []                 # input not mutated


# ---- probe policy

class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def test_probe_skipped_while_job_prints():
    calls = []
    p = pjlusb.PjlProbe(True, opener=lambda *a: calls.append(a) or REAL, busy=lambda printer: True)
    assert p.query("HL", "USB001") is None and p.reasons("HL", "USB001") == [] and calls == []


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
    assert p.reasons("HL", "USB001") == ["media-empty"] and len(n) == 1   # reused within MIN_INTERVAL
    clk.t += 31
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
                wmi=lambda n: {"detected": 5, "extended": [], "ext_status": 3, "printer_state": 0})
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
    assert b._wmi_off_until > 0          # WMI failure: backed off, not retried every poll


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
