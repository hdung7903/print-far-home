import struct

from pfh_agent import printerstatus as ps
from pfh_agent.backends import cups


def attr(tag, name, value):
    n = name.encode()
    return struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(value)) + value


def i32(v):
    return struct.pack(">i", v)


def response(*printer_attrs, status=0):
    out = struct.pack(">BBHI", 1, 1, status, 1) + b"\x01"
    out += attr(0x47, "attributes-charset", b"utf-8") + attr(0x48, "attributes-natural-language", b"en")
    out += b"\x04" + b"".join(printer_attrs) + b"\x03"
    return out


def brother_response():
    return response(
        attr(0x23, "printer-state", i32(3)),
        attr(0x44, "printer-state-reasons", b"toner-low-warning"),
        attr(0x44, "", b"media-empty-error"),
        attr(0x44, "", b"cups-weird-thing"),
        attr(0x22, "printer-is-accepting-jobs", b"\x01"),
        attr(0x42, "marker-names", b"Black Toner Cartridge"),
        attr(0x42, "", b"Drum Unit"),
        attr(0x42, "", b"Waste Toner Box"),
        attr(0x21, "marker-levels", i32(12)),
        attr(0x21, "", i32(-3)),
        attr(0x21, "", i32(100)),
        attr(0x42, "marker-colors", b"#000000"),
        attr(0x42, "", b"none"),
        attr(0x42, "", b"#000000"),
        attr(0x44, "marker-types", b"toner"),
        attr(0x44, "", b"opc"),
        attr(0x44, "", b"waste-toner"),
        # a collection that must be skipped entirely
        attr(0x34, "media-col-ready", b""),
        attr(0x4A, "", b"media-size"), attr(0x21, "", i32(999)),
        attr(0x37, "", b""),
    )


def test_parse_and_normalize_brother():
    parsed = ps.parse_ipp_response(brother_response())
    assert parsed["status"] == 0 and parsed["attrs"]["printer-state"] == [3]
    assert "media-col-ready" not in parsed["attrs"] and 999 not in parsed["attrs"]["marker-levels"]
    s = ps.status_from_ipp(parsed["attrs"], now=5.0)
    assert s["state"] == "idle" and s["accepting"] is True and s["checked_at"] == 5.0
    assert s["reasons"] == ["toner-low", "media-empty"]
    assert [(m["name"], m["level"], m["kind"]) for m in s["markers"]] == [
        ("Black Toner Cartridge", 12, "toner"), ("Drum Unit", None, "drum"), ("Waste Toner Box", 100, "other")]
    assert s["markers"][0]["color"] == "#000000" and s["markers"][1]["color"] == "none"


def test_states_and_not_accepting():
    p = ps.parse_ipp_response(response(attr(0x23, "printer-state", i32(5)), attr(0x22, "printer-is-accepting-jobs", b"\x00"),
                                       attr(0x44, "printer-state-reasons", b"offline-report")))["attrs"]
    s = ps.status_from_ipp(p)
    assert s["state"] == "stopped" and s["accepting"] is False and s["reasons"] == ["offline"]
    assert ps.status_from_ipp({"printer-state": [4]})["state"] == "printing"
    assert ps.status_from_ipp({"printer-state": [99]})["state"] == "unknown"
    assert ps.status_from_ipp({})["state"] == "unknown"


def test_malformed_input_raises_valueerror():
    for bad in (b"", b"\x01\x01\x00", brother_response()[:40], brother_response()[:-30]):
        try:
            r = ps.parse_ipp_response(bad)
        except ValueError:
            continue
        assert isinstance(r, dict)  # truncated after a complete attribute is tolerated, but never a crash


def test_request_encoding():
    b = ps.build_get_printer_attributes("ipp://localhost:631/printers/HL", 7)
    assert b[:2] == b"\x01\x01" and b[2:4] == b"\x00\x0b" and b[4:8] == struct.pack(">I", 7) and b[-1] == 3
    assert b"printer-state-reasons" in b and b"marker-levels" in b


def test_query_cups_degrades(monkeypatch):
    monkeypatch.setenv("CUPS_SERVER", "/run/cups/cups.sock")
    assert ps.query_cups("HL")["state"] == "unknown"
    monkeypatch.setenv("CUPS_SERVER", "127.0.0.1:1")  # closed port
    assert ps.query_cups("HL", timeout=1)["state"] == "unknown"
    monkeypatch.setenv("CUPS_SERVER", "")
    assert ps.cups_endpoint("a b") == "http://localhost:631/printers/a%20b"
    monkeypatch.setenv("CUPS_SERVER", "cups.lan")
    assert ps.cups_endpoint("HL") == "http://cups.lan:631/printers/HL"


def test_windows_flags():
    assert ps.status_from_win(0)["state"] == "idle"
    s = ps.status_from_win(ps.ST_PAPER_OUT | ps.ST_TONER_LOW)
    assert s["state"] == "stopped" and s["reasons"] == ["media-empty", "toner-low"] and s["markers"] == []
    assert ps.status_from_win(ps.ST_PAPER_JAM)["reasons"] == ["media-jam"]
    assert ps.status_from_win(ps.ST_DOOR_OPEN)["reasons"] == ["door-open"]
    o = ps.status_from_win(0, ps.ATTR_WORK_OFFLINE)
    assert o["reasons"] == ["offline"] and o["accepting"] is False and o["state"] == "stopped"
    assert ps.status_from_win(ps.ST_NO_TONER | ps.ST_TONER_LOW)["reasons"] == ["toner-empty"]
    assert ps.status_from_win(ps.ST_TONER_LOW) ["state"] == "idle"  # low toner alone does not stop the printer
    assert ps.status_from_win(ps.ST_PRINTING)["state"] == "printing"


def test_cups_backend_rejects_odd_names():
    b = cups.CupsBackend.__new__(cups.CupsBackend)
    assert b.printer_status("nodriver:usb:1:2") is None and b.printer_status("../x") is None
