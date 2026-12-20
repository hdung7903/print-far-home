import pytest

from pfh_agent.backends import cups as c
from pfh_agent.backends.base import BackendError, make_test_pdf

LPINFO_M = """\
drv:///brlaser.drv/br7030.ppd Brother HL-L2300D series, using brlaser v6
drv:///brlaser.drv/brl2320d.ppd Brother HL-L2320D series, using brlaser v6
drv:///brlaser.drv/brl2321d.ppd Brother HL-L2321D series, using brlaser v6
lsb/usr/cups/Brother/brl2321d.ppd.gz Brother HL-L2321D series, 1.0
drv:///ptouch-driver.drv/ptouch-ql-700.ppd Brother QL-700 Foomatic/ptouch
drv:///ptouch-driver.drv/ptouch-ql-800.ppd Brother QL-800, using ptouch
everywhere IPP Everywhere
raw Raw Queue
"""

DRIVERS_NO_MATCH = [d for d in c.parse_lpinfo_m(LPINFO_M) if "2321" not in d[0] and "2321" not in d[1]]


def test_normalize_model():
    assert c.normalize_model("Brother HL-L2321D series") == "HL-L2321D"
    assert c.normalize_model("HL-L2321D%20series") == "HL-L2321D"
    assert c.normalize_model("DCP-L2540DW series") == "DCP-L2540DW"


def test_sanitize_queue_name_unique():
    assert c.sanitize_queue_name("Brother HL-L2321D series", set()) == "Brother_HL_L2321D"
    assert c.sanitize_queue_name("Brother HL-L2321D series", {"Brother_HL_L2321D"}) == "Brother_HL_L2321D_2"


def test_choose_driver_prefers_brlaser_exact():
    d, note = c.choose_driver("Brother HL-L2321D series", c.parse_lpinfo_m(LPINFO_M))
    assert d == "drv:///brlaser.drv/brl2321d.ppd" and note == ""


def test_choose_driver_ptouch():
    d, _ = c.choose_driver("Brother QL-700", c.parse_lpinfo_m(LPINFO_M))
    assert d == "drv:///ptouch-driver.drv/ptouch-ql-700.ppd"
    assert c.choose_driver("QL-70", c.parse_lpinfo_m(LPINFO_M))[0] != "drv:///ptouch-driver.drv/ptouch-ql-700.ppd"


def test_choose_driver_fallbacks():
    d, note = c.choose_driver("Brother HL-L2321D series", DRIVERS_NO_MATCH, everywhere_ok=True)
    assert d == "everywhere"
    d, note = c.choose_driver("Brother HL-L2321D series", DRIVERS_NO_MATCH, everywhere_ok=False)
    assert d == "drv:///brlaser.drv/br7030.ppd" and "brlaser" in note
    d, note = c.choose_driver("Brother HL-L2321D series", [("everywhere", "x")], False)
    assert d is None


LPSTAT_P = """\
printer Brother_HL_L2321D is idle.  enabled since Mon 01 Jan 2024 10:00:00 AM
printer Office now printing Office-12.  enabled since Mon 01 Jan 2024 10:00:00 AM
printer Broken disabled since Mon 01 Jan 2024 10:00:00 AM -
\tPaused
"""
LPSTAT_V = """\
device for Brother_HL_L2321D: usb://Brother/HL-L2321D%20series?serial=ABC
device for Office: ipp://10.0.0.5/ipp/print
"""


def test_lpstat_parsing():
    p = c.parse_lpstat_p(LPSTAT_P)
    assert [(x["name"], x["state"]) for x in p] == [
        ("Brother_HL_L2321D", "idle"), ("Office", "printing"), ("Broken", "stopped")]
    assert p[2]["message"] == "Paused"
    v = c.parse_lpstat_v(LPSTAT_V)
    assert v["Office"].startswith("ipp://") and c.connection_of(v["Office"]) == "network"
    assert c.connection_of(v["Brother_HL_L2321D"]) == "usb"
    assert c.parse_lpstat_d("system default destination: Office\n") == "Office"
    assert c.parse_lpstat_d("no system default destination\n") is None


def test_lpinfo_v_and_lsusb_and_options():
    out = ("Device: uri = usb://Brother/HL-L2321D%20series?serial=ABC\n\tclass = direct\n"
           "\tinfo = Brother HL-L2321D series\n\tmake-and-model = Brother HL-L2321D series\n")
    d = c.parse_lpinfo_v(out)
    assert len(d) == 1 and c.is_brother_device(d[0]) and c.model_from_device(d[0]).startswith("Brother HL")
    u = c.parse_lsusb("Bus 001 Device 004: ID 04f9:0054 Brother Industries, Ltd HL-L2300D\n"
                      "Bus 001 Device 002: ID 8087:0024 Intel Corp.\n")
    assert len(u) == 1 and u[0]["pid"] == "0054"
    assert c.parse_printer_make_model("copies=1 printer-make-and-model='Brother HL-L2321D series' x=1") \
        == "Brother HL-L2321D series"


def test_build_lp_args():
    a = c.build_lp_args("Q", "/tmp/a.pdf", "t", {
        "copies": 3, "duplex": "two-sided-long-edge", "color": "monochrome", "page_ranges": "1-3, 5",
        "media": "A5", "orientation": "landscape", "fit_to_page": True, "pages_per_sheet": 4})
    s = " ".join(a)
    for frag in ("-n 3", "sides=two-sided-long-edge", "print-color-mode=monochrome", "page-ranges=1-3,5",
                 "media=A5", "orientation-requested=4", "fit-to-page", "number-up=4"):
        assert frag in s
    assert a[-2:] == ["--", "/tmp/a.pdf"]
    d = c.build_lp_args("Q", "p", "t", {})
    assert "print-color-mode" not in " ".join(d) and "number-up" not in " ".join(d)
    with pytest.raises(BackendError):
        c.build_lp_args("Q", "p", "t", {"page_ranges": "abc"})
    with pytest.raises(BackendError):
        c.build_lp_args("bad name", "p", "t", {})


def test_test_pdf_valid():
    pdf = make_test_pdf()
    assert pdf.startswith(b"%PDF-1.4") and pdf.rstrip().endswith(b"%%EOF")
    pos = int(pdf.split(b"startxref\n")[1].split(b"\n")[0])
    assert pdf[pos:pos + 4] == b"xref"


def test_parse_job_details_completed_with_errors():
    from pfh_agent.backends.cups import parse_job_details
    out = ("Brother_HL_L2321D-1     root              1024   Sun Dec 20 01:02:43 2026\n"
           "\tStatus: brlaser: No pages were found.\n"
           "\tAlerts: job-completed-with-errors\n"
           "\tqueued for Brother_HL_L2321D\n"
           "Brother_HL_L2321D-2     root              2048   Sun Dec 20 01:02:44 2026\n"
           "\tAlerts: job-printing\n")
    status, alerts = parse_job_details(out, "Brother_HL_L2321D-1")
    assert parse_job_details(out, "Brother_HL_L2321D-2") == ("", "job-printing")
    assert status == "brlaser: No pages were found."
    assert "job-completed-with-errors" in alerts


# ---------------------------------------------------------------- job final state

def _block(handle, status="", alerts=""):
    out = "%s     root   1024   Sun Dec 20 01:02:43 2026\n" % handle
    if status:
        out += "\tStatus: %s\n" % status
    if alerts:
        out += "\tAlerts: %s\n" % alerts
    return out + "\tqueued for Q\n"


@pytest.mark.parametrize("status,alerts,active,expect", [
    ("", "job-completed-successfully", False, "completed"),
    ("", "", False, "completed"),
    ("Job aborted by filter", "job-aborted-by-system", False, "failed"),
    ("", "job-canceled-by-user", False, "failed"),
    ("", "job-canceled-at-device", True, "failed"),
    ("brlaser: No pages were found.", "job-completed-with-errors", False, "failed"),
    ("", "job-hold-until-specified", True, "failed"),
    ("", "job-printing", True, "printing"),
])
def test_classify_job(status, alerts, active, expect):
    blk = c.parse_job_block(_block("Q-7", status, alerts), "Q-7")
    assert blk == (status, alerts)
    state, msg = c.classify_job(*blk, active)
    assert state == expect
    if expect == "failed":
        assert msg


def test_classify_messages_and_missing():
    assert c.classify_job("", "job-canceled-by-user", False)[1] == c.CANCELED_MSG
    assert c.classify_job("boom", "job-aborted", False)[1] == "boom"
    assert c.parse_job_block(_block("Q-1"), "Q-2") is None  # purged -> caller says completed


# ---------------------------------------------------------------- driver fallback

@pytest.mark.parametrize("model,laser", [
    ("HL-L2321D", True), ("DCP-L2520D", True), ("MFC-L2700DW", True), ("HL-2240", True),
    ("DCP-7030", True), ("MFC-7360", True), ("DCP-T720DW", False), ("MFC-J430W", False),
    ("DCP-J105", False), ("MFC-T910DW", False), ("QL-800", False), ("PT-P750W", False),
    ("DCP-145C", False),
])
def test_is_laser_model(model, laser):
    assert c.is_laser_model(model) is laser


def test_no_driver_for_non_laser():
    DRIVERS_NO_MATCH = [d for d in c.parse_lpinfo_m(LPINFO_M) if "2321" not in d[1] and "800" not in d[1]]
    for m in ("Brother DCP-T720DW", "Brother MFC-J430W", "Brother QL-800"):
        d, note = c.choose_driver(m, DRIVERS_NO_MATCH)
        assert d is None
        assert note.startswith("Chưa có driver cho %s. Hãy cài driver chính hãng Brother" % c.normalize_model(m))
    d, note = c.choose_driver("Brother HL-L2321D series", DRIVERS_NO_MATCH)
    assert d == "drv:///brlaser.drv/br7030.ppd" and note == c.GENERIC_NOTE


# ---------------------------------------------------------------- queue dedup

def test_usb_identity_and_dedup():
    a = "usb://Brother/HL-L2321D%20series?serial=ABC123"
    assert c.usb_identity(a) == ("brother/hl-l2321d series", "abc123")
    assert c.same_usb_device(a, "usb://brother/HL-L2321D series?serial=abc123")  # %20 vs space, case
    assert c.same_usb_device(a, "usb://Brother/HL-L2321D%20series")              # queue without serial
    assert c.same_usb_device("usb://Brother/HL-L2321D%20series", a)
    assert not c.same_usb_device(a, "usb://Brother/HL-L2321D%20series?serial=ZZZ")  # second printer
    assert not c.same_usb_device(a, "usb://Brother/HL-L2320D%20series?serial=ABC123")
    assert not c.same_usb_device(a, "ipp://10.0.0.5/ipp/print")
    queues = {"Office": "ipp://10.0.0.5/ipp/print", "B": "usb://brother/hl-l2321d series"}
    assert c.find_existing_queue(a, queues) == "B"
    assert c.find_existing_queue("usb://Brother/DCP-L2520D%20series", queues) is None


# ---------------------------------------------------------------- printer ids

def test_printer_ids():
    c.build_lp_args("Brother.HL@host", "p", "t", {})
    for bad in ("nodriver:usb://x", "nodriver:usb:1:2"):
        with pytest.raises(BackendError, match="chưa có driver"):
            c.build_lp_args(bad, "p", "t", {})
        with pytest.raises(BackendError, match="chưa có driver"):
            c.CupsBackend().print_test_page(bad)
    with pytest.raises(BackendError):
        c.build_lp_args("a/b", "p", "t", {})
    assert c.JOB_ID_RE.match("Brother.HL@x-12")


# ---------------------------------------------------------------- backend behaviour

def _fake_run(table):
    def fake(args, timeout=30, check=True):
        for key, out in table.items():
            if all(k in args for k in key):
                return 0, out, ""
        return 0, "", ""
    return fake


def test_job_state_uses_completed_listing(monkeypatch):
    b = c.CupsBackend()
    table = {("lpstat", "not-completed"): "",
             ("lpstat", "completed"): _block("Q-5", "", "job-canceled-by-user")}
    monkeypatch.setattr(c, "run", _fake_run(table))
    assert b.job_state("Q-5") == "failed" and b.job_message("Q-5") == c.CANCELED_MSG
    assert b.job_state("Q-6") == "completed" and b.job_message("Q-6") == ""  # purged
    table[("lpstat", "completed")] = _block("Q-5", "", "job-completed-successfully")
    assert b.job_state("Q-5") == "completed"


def test_auto_setup_caches_drivers_and_backs_off(monkeypatch):
    calls = []
    dev = "usb://Brother/DCP-T720DW?serial=1"
    table = {("lpinfo", "-v"): "Device: uri = %s\n\tclass = direct\n\tmake-and-model = Brother DCP-T720DW\n" % dev,
             ("lpinfo", "-m"): LPINFO_M}

    def fake(args, timeout=30, check=True):
        calls.append(args[:2])
        return _fake_run(table)(args, timeout, check)

    monkeypatch.setattr(c, "run", fake)
    monkeypatch.setattr(c.shutil, "which", lambda n: None)
    b = c.CupsBackend()
    b._scan()
    b._scan()
    assert calls.count(["lpinfo", "-m"]) == 1            # second scan is within the failure backoff
    assert list(b._problems)[0].startswith(c.NODRIVER_PREFIX)
    assert "Chưa có driver cho DCP-T720DW" in list(b._problems.values())[0]["message"]
    table[("lpinfo", "-v")] = ""                           # unplugged: backoff forgotten
    b._scan()
    assert not b._fail and not b._problems
