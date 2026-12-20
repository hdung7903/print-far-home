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
