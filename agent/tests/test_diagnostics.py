import json
import os
import subprocess

import pytest

from pfh_agent import client as cl
from pfh_agent import diagnostics as diag
from pfh_agent.diagnostics import common as dc
from pfh_agent.diagnostics import darwin, linux, windows

# ---------------------------------------------------------------- helpers

def make_runner(table):
    """table: {"cmd args joined": stdout | (rc, stdout, stderr)}; unknown commands -> not installed."""
    calls = []

    def runner(args, **kw):
        calls.append(list(args))
        key = " ".join(args)
        if key not in table:
            raise FileNotFoundError(args[0])
        v = table[key]
        rc, out, err = v if isinstance(v, tuple) else (0, v, "")
        return subprocess.CompletedProcess(args, rc, out, err)
    runner.calls = calls
    return runner


def mk_sysfs(root, devices):
    """devices: [(name, serial, driver or None)] -> Brother HL-L2321D at /sys/bus/usb/devices-like tree."""
    root.mkdir(parents=True, exist_ok=True)
    drv = root / "_drivers" / "usblp"
    drv.mkdir(parents=True, exist_ok=True)
    for name, serial, driver in devices:
        d = root / name
        d.mkdir()
        for k, v in {"idVendor": "04f9", "idProduct": "2f6c", "manufacturer": "Brother", "product": "HL-L2321D series",
                     "serial": serial, "speed": "480", "busnum": name.split("-")[0], "devpath": name.split("-")[1]}.items():
            (d / k).write_text(v + "\n")
        i = root / (name + ":1.0")
        i.mkdir()
        (i / "bInterfaceClass").write_text("07\n")
        if driver:
            os.symlink(str(root / "_drivers" / driver) if driver == "usblp" else str(drv), str(i / "driver"))
    # unrelated device + root hub must be ignored
    (root / "usb1").mkdir()
    (root / "usb1" / "idVendor").write_text("1d6b\n")
    o = root / "1-9"
    o.mkdir()
    (o / "idVendor").write_text("046d\n")


LPSTAT_L_P = """\
printer Brother_HL_L2321D is idle.  enabled since Mon 20 Dec 2026 10:00:00 AM
\tForm mounted:
\tContent types: any
\tPrinter types: unknown
\tDescription: Brother HL-L2321D series
\tAlerts: media-empty-warning toner-low-report
\tLocation:
\tConnection: direct
\tInterface: /etc/cups/ppd/Brother_HL_L2321D.ppd
\tOn fault: no alert
"""
LPOPTS_P = ("copies=1 device-uri=usb://Brother/HL-L2321D%20series?serial=E7N123456 printer-info='Brother HL-L2321D series' "
            "printer-is-accepting-jobs=true printer-location printer-make-and-model='Brother HL-L2320D series, using brlaser v6' "
            "printer-state=3 printer-state-reasons=media-empty-warning,toner-low-report printer-type=8425492")
LPOPTS_L = "PageSize/Media Size: *A4 Letter\nDuplex/Double-Sided: *None DuplexNoTumble DuplexTumble\n"


def cups_table(queue="Brother_HL_L2321D", uri="usb://Brother/HL-L2321D%20series?serial=E7N123456",
               make="Brother HL-L2320D series, using brlaser v6", usb_uris=None, ipp_usb="inactive\n"):
    opts_p = LPOPTS_P.replace("Brother_HL_L2321D", queue).replace(
        "usb://Brother/HL-L2321D%20series?serial=E7N123456", uri).replace(
        "Brother HL-L2320D series, using brlaser v6", make)
    usb_uris = ["usb://Brother/HL-L2321D%20series?serial=E7N123456"] if usb_uris is None else usb_uris
    return {
        "systemctl is-active ipp-usb": (3, ipp_usb, ""),
        "lpstat -r": "scheduler is running\n",
        "lpstat -v": "device for %s: %s\n" % (queue, uri),
        "lpstat -l -p": LPSTAT_L_P.replace("Brother_HL_L2321D", queue),
        "lpstat -a": "%s accepting requests since Mon 20 Dec 2026\n" % queue,
        "lpoptions -p %s" % queue: opts_p,
        "lpoptions -p %s -l" % queue: LPOPTS_L,
        "lpinfo --include-schemes usb -v": "".join("direct %s\n" % u for u in usb_uris),
    }


def by_id(report_checks, cid, printer_id=None):
    return [c for c in report_checks if c["id"] == cid and (printer_id is None or c.get("printer_id") == printer_id)]


# ---------------------------------------------------------------- pure helpers

def test_model_matching():
    assert dc.compare_model("HL-L2321D series", "Brother HL-L2320D series, using brlaser v6") == "family"
    assert dc.compare_model("HL-L2321D", "Brother HL-L2321D series") == "exact"
    assert dc.compare_model("HL-L2321D", "Brother DCP-L2540DW series") == "mismatch"
    assert dc.compare_model("HL-L2321D", "Microsoft IPP Class Driver") == "unknown"
    assert dc.compare_model("DCP-7030", "Brother DCP-7032") == "family"


def test_evaluate_driver():
    e = dc.evaluate_driver("HL-L2321D series", "Brother HL-L2320D series, using brlaser v6")
    assert e["match"] is True and not e["generic"] and e["third_party"]
    e = dc.evaluate_driver("HL-L2321D series", "Microsoft IPP Class Driver")
    assert e["generic"] and e["match"] is None
    e = dc.evaluate_driver("HL-L2321D", "Generic / Text Only")
    assert e["generic"]
    e = dc.evaluate_driver("HL-L2321D", "IPP Everywhere")
    assert e["generic"]
    e = dc.evaluate_driver("MFC-L2700DW", "Brother DCP-7030, using brlaser v6")
    assert e["match"] is False and e["generic"]
    assert dc.evaluate_driver("HL-L2321D", None)["level"] == "none"
    assert dc.expects_duplex("HL-L2321D series") and dc.expects_duplex("DCP-L2540DW") and not dc.expects_duplex("HL-1110")


def test_explain_reasons():
    items = dc.explain_reasons(["media-empty-error", "toner-low-warning", "cover-open", "media-jam-report", "none"])
    st = {t: s for s, t, _ in items}
    assert st["Hết giấy"] == "fail" and st["Sắp hết mực (toner)"] == "warn" and st["Nắp máy in đang mở"] == "fail"
    assert st["Kẹt giấy"] == "info"
    assert dc.explain_reasons(["none"]) == []
    assert dc.explain_reasons(["media-empty-warning"])[0][0] == "warn"
    weird = dc.explain_reasons(["frobnicate-error"])
    assert weird[0][0] == "fail" and "frobnicate" in weird[0][1]
    ck = dc.state_check(items, "idle", "Q", "'Q'")
    assert ck["status"] == "fail" and "Hết giấy" in ck["detail"]


def test_parse_lpstat_and_lpoptions():
    st = dc.parse_lpstat_l_p(LPSTAT_L_P)
    assert st["Brother_HL_L2321D"]["alerts"] == ["media-empty-warning", "toner-low-report"]
    assert st["Brother_HL_L2321D"]["enabled"] is True
    dis = dc.parse_lpstat_l_p("printer Q disabled since Mon 20 Dec 2026 10:00:00 AM -\n\tPaused\n\tAlerts: none\n")
    assert dis["Q"]["enabled"] is False and dis["Q"]["reason"] == "Paused" and dis["Q"]["alerts"] == []
    assert dc.parse_lpstat_a("Q accepting requests since x\nR not accepting requests since y\n") == {"Q": True, "R": False}
    kv = dc.parse_lpoptions_p(LPOPTS_P)
    assert kv["printer-make-and-model"] == "Brother HL-L2320D series, using brlaser v6"
    assert kv["printer-state-reasons"] == "media-empty-warning,toner-low-report"
    assert dc.parse_lpinfo_v_short("network ipp\ndirect usb://Brother/HL%20x?serial=A\n") == ["usb://Brother/HL%20x?serial=A"]
    assert dc.parse_cups_files_conf("SystemGroup lpadmin root # c\n#SystemGroup no\n") == ["lpadmin", "root"]


def test_permissions_check():
    ok = dc.Cmd(0, "x")
    bad = dc.Cmd(1, "", "Forbidden")
    assert dc.permissions_check("linux", 0, [], [], ok)["status"] == "ok"
    assert dc.permissions_check("linux", 1000, ["lpadmin"], ["lpadmin"], bad)["status"] == "warn"
    w = dc.permissions_check("linux", 1000, ["users"], ["lpadmin"], bad)
    assert w["status"] == "warn" and "lpadmin" in w["fix"]
    assert dc.permissions_check("darwin", 501, [], ["admin"], bad)["status"] == "warn"


def test_run_cmd_never_raises():
    assert dc.run_cmd(["definitely-not-a-command-xyz"]).error == "notfound"
    dl = dc.Deadline(0.0)
    assert dc.run_cmd(["echo", "x"], 5, dl).error == "budget"

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 1)
    assert dc.run_cmd(["x"], 1, runner=boom).error == "timeout"


# ---------------------------------------------------------------- linux

def test_scan_sysfs(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "E7N123456", "usblp")])
    raw = linux.scan_sysfs(str(root))
    assert len(raw) == 1
    r = raw[0]
    assert r["product"] == "HL-L2321D series" and r["serial"] == "E7N123456"
    assert r["interfaces"][0]["cls"] == "07" and r["interfaces"][0]["driver"] == "usblp"
    d = linux.to_usb_devices(raw)[0]
    assert d["port"] == "Bus 001 cổng 1-2" and d["is_printer_class"] and "USB 2.0" in d["speed"]
    assert linux.scan_sysfs(str(tmp_path / "nope")) is None


def test_parse_lsusb_v():
    txt = ("Bus 001 Device 004: ID 04f9:2f6c Brother Industries, Ltd HL-L2321D series\n"
           "  iManufacturer           1 Brother\n  iProduct                2 HL-L2321D series\n  iSerial                 3 E7N123456\n"
           "    bInterfaceClass         7 Printer\n"
           "Bus 001 Device 002: ID 8087:0024 Intel Corp.\n")
    d = linux.parse_lsusb_v(txt)
    assert len(d) == 1 and d[0]["serial"] == "E7N123456" and d[0]["interfaces"][0]["cls"] == "07"


def test_linux_full_happy_path_with_warnings(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "E7N123456", "usblp")])
    r = make_runner(cups_table())
    os_info, devices, checks = linux.diagnose(dc.Deadline(30), r, str(root))
    rep = dc.build_report(os_info, devices, checks)
    assert rep["os"]["system"] == "linux" and rep["devices"][0]["queue"] == "Brother_HL_L2321D"
    d = rep["devices"][0]
    assert d["driver"].startswith("Brother HL-L2320D") and d["driver_matches_model"] is True
    assert d["port"] == "Bus 001 cổng 1-2" and d["serial"] == "E7N123456" and not any(k.startswith("_") for k in d)
    cs = rep["checks"]
    assert by_id(cs, "brother_usb_present")[0]["status"] == "ok"
    assert by_id(cs, "usb_printer_interface")[0]["status"] == "ok"
    assert by_id(cs, "usb_conflict")[0]["status"] == "info" and "usblp" in by_id(cs, "usb_conflict")[0]["detail"]
    assert by_id(cs, "backend_sees_device")[0]["status"] == "ok"
    assert by_id(cs, "queue_exists")[0]["status"] == "ok"
    assert by_id(cs, "queue_uri_matches")[0]["status"] == "ok" and "serial" in by_id(cs, "queue_uri_matches")[0]["detail"]
    assert by_id(cs, "driver_matches_model")[0]["status"] == "ok"
    assert by_id(cs, "driver_is_generic")[0]["status"] == "ok"
    assert by_id(cs, "queue_enabled")[0]["status"] == "ok" and by_id(cs, "queue_accepting")[0]["status"] == "ok"
    ps = by_id(cs, "printer_state")[0]
    assert ps["status"] == "warn" and "Hết giấy" in ps["detail"] and "toner" in ps["detail"]
    assert by_id(cs, "duplex_unit")[0]["status"] == "ok"
    assert by_id(cs, "spooler_running")[0]["status"] == "ok"
    assert by_id(cs, "permissions")
    assert all(c["title"] and c["detail"] for c in cs)
    for forbidden in ("lpadmin", "cupsenable", "cupsaccept", "lp"):
        assert not any(call[0] == forbidden for call in r.calls)
    json.dumps(rep)


def test_linux_two_identical_printers_bind_by_serial(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "AAA", None), ("1-3", "BBB", None)])
    t = cups_table(uri="usb://Brother/HL-L2321D%20series?serial=BBB",
                   usb_uris=["usb://Brother/HL-L2321D%20series?serial=AAA", "usb://Brother/HL-L2321D%20series?serial=BBB"])
    _, devices, checks = linux.diagnose(dc.Deadline(30), make_runner(t), str(root))
    by = {d["serial"]: d for d in devices}
    assert by["BBB"]["queue"] == "Brother_HL_L2321D" and by["AAA"]["queue"] is None
    qe = by_id(checks, "queue_exists")
    assert sorted(c["status"] for c in qe) == ["fail", "ok"]
    assert by_id(checks, "queue_uri_matches")[0]["status"] == "ok"


def test_linux_serialless_queue_ambiguous(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "AAA", None), ("1-3", "BBB", None)])
    t = cups_table(uri="usb://Brother/HL-L2321D%20series")
    _, devices, checks = linux.diagnose(dc.Deadline(30), make_runner(t), str(root))
    assert all(d["queue"] is None for d in devices)
    assert by_id(checks, "queue_uri_matches")[0]["status"] == "warn"
    assert all(c["status"] == "warn" and "không xác định" in c["detail"] for c in by_id(checks, "queue_exists"))


def test_linux_queue_points_to_unplugged_device(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "AAA", None)])
    t = cups_table(uri="usb://Brother/HL-L2321D%20series?serial=ZZZ", usb_uris=["usb://Brother/HL-L2321D%20series?serial=AAA"])
    _, devices, checks = linux.diagnose(dc.Deadline(30), make_runner(t), str(root))
    q = by_id(checks, "queue_uri_matches")[0]
    assert q["status"] == "fail" and "ZZZ" in q["detail"] and "AAA" in q["detail"]
    assert by_id(checks, "queue_exists")[0]["status"] == "fail"


def test_linux_no_device_no_cups(tmp_path):
    root = tmp_path / "devices"
    root.mkdir()
    _, devices, checks = linux.diagnose(dc.Deadline(30), make_runner({"systemctl is-active ipp-usb": (3, "inactive\n", "")}), str(root))
    assert devices == []
    assert by_id(checks, "brother_usb_present")[0]["status"] == "fail"
    sp = by_id(checks, "spooler_running")[0]
    assert sp["status"] == "fail" and "CUPS" in sp["detail"] and sp["fix"]


def test_linux_cups_stopped_and_raw_queue(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "E7N123456", None)])
    _, _, checks = linux.diagnose(dc.Deadline(30), make_runner({"lpstat -r": (0, "scheduler is not running\n", "")}), str(root))
    assert by_id(checks, "spooler_running")[0]["status"] == "fail"
    t = cups_table(make="Local Raw Printer")
    _, _, checks = linux.diagnose(dc.Deadline(30), make_runner(t), str(root))
    assert by_id(checks, "driver_installed")[0]["status"] == "fail"


def test_linux_generic_driver_disabled_queue_and_ipp_usb(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "E7N123456", None)])
    t = cups_table(make="Generic IPP Everywhere Printer", usb_uris=[], ipp_usb="active\n")
    t["lpstat -l -p"] = "printer Brother_HL_L2321D disabled since Mon 20 Dec 2026 -\n\tPaused\n\tAlerts: none\n"
    t["lpstat -a"] = "Brother_HL_L2321D not accepting requests since Mon 20 Dec 2026\n"
    _, devices, checks = linux.diagnose(dc.Deadline(30), make_runner(t), str(root))
    assert by_id(checks, "driver_is_generic")[0]["status"] == "warn"
    assert by_id(checks, "queue_enabled")[0]["status"] == "fail"
    assert by_id(checks, "queue_accepting")[0]["status"] == "fail"
    uc = by_id(checks, "usb_conflict")[0]
    assert uc["status"] == "info" and "localhost:60000" in uc["detail"]
    assert by_id(checks, "backend_sees_device")[0]["status"] == "info"


def test_linux_lpinfo_forbidden(tmp_path):
    root = tmp_path / "devices"
    mk_sysfs(root, [("1-2", "E7N123456", None)])
    t = cups_table()
    t["lpinfo --include-schemes usb -v"] = (1, "", "lpinfo: Forbidden")
    _, _, checks = linux.diagnose(dc.Deadline(30), make_runner(t), str(root))
    assert by_id(checks, "backend_sees_device")[0]["status"] == "warn"
    assert by_id(checks, "permissions")[0]["status"] in ("ok", "warn")


# ---------------------------------------------------------------- macOS

SP_JSON = json.dumps({"SPUSBDataType": [{"_name": "USB31Bus", "host_controller": "AppleT8103USBXHCI", "_items": [
    {"_name": "USB3.0 Hub", "vendor_id": "0x2109", "_items": [
        {"_name": "HL-L2321D series", "vendor_id": "0x04f9  (Brother Industries, Ltd)", "product_id": "0x2f6c",
         "serial_num": "E7N123456", "location_id": "0x14200000 / 3", "manufacturer": "Brother",
         "device_speed": "high_speed"}]},
    {"_name": "Magic Keyboard", "vendor_id": "apple_vendor_id"}]}]})


def test_parse_system_profiler():
    d = darwin.parse_system_profiler(SP_JSON)
    assert len(d) == 1
    assert d[0]["serial"] == "E7N123456" and d[0]["port"] == "Location 0x14200000"
    assert d[0]["product_id"] == "2f6c" and "USB 2.0" in d[0]["speed"] and d[0]["product"] == "HL-L2321D series"
    assert darwin.parse_system_profiler("not json") is None
    assert darwin.parse_system_profiler('{"SPUSBDataType": []}') == []


def test_darwin_diagnose():
    t = cups_table()
    t.pop("systemctl is-active ipp-usb")
    t["system_profiler SPUSBDataType -json"] = SP_JSON
    t["lpinfo --include-schemes usb -v"] = (1, "", "lpinfo: Forbidden")
    os_info, devices, checks = darwin.diagnose(dc.Deadline(30), make_runner(t))
    assert os_info["system"] == "darwin" and devices[0]["queue"] == "Brother_HL_L2321D"
    assert by_id(checks, "permissions")[0]["status"] == "warn"
    assert by_id(checks, "queue_uri_matches")[0]["status"] == "ok"
    assert by_id(checks, "usb_scan")[0]["status"] == "ok"


# ---------------------------------------------------------------- Windows

NODE = "USB\\VID_04F9&PID_2F6C\\E7N123456"
PRINT = "USBPRINT\\BROTHERHL-L2320D_SERIES7B72\\7&2AB1C3&0&USB001"
ENT = [
    {"InstanceId": NODE, "Name": "USB Printing Support", "Manufacturer": "Microsoft", "Status": "OK",
     "ConfigManagerErrorCode": 0, "Service": "usbprint", "Location": "Port_#0002.Hub_#0001", "Parent": "USB\\ROOT_HUB30\\4&1", "BusDesc": "HL-L2321D series"},
    {"InstanceId": PRINT, "Name": "Brother HL-L2320D series", "Manufacturer": "Brother", "Status": "OK",
     "ConfigManagerErrorCode": 0, "Service": "", "Location": "", "Parent": NODE, "BusDesc": ""},
]
PRN = {"Name": "Brother HL-L2320D series", "DriverName": "Brother HL-L2320D series", "PortName": "USB001",
       "PrinterStatus": "Normal", "Type": "Local"}
WMI = {"Name": "Brother HL-L2320D series", "WorkOffline": False, "DetectedErrorState": 2, "PrinterStatus": 3}


def win_runner(entities, printers, wmi, spooler="Running", ports=None):
    usb = json.dumps(entities)
    pr = json.dumps({"printers": printers, "wmi": wmi, "ports": ports or [], "drivers": [], "spooler": spooler})

    def runner(args, **kw):
        txt = args[-1]
        out = usb if "Win32_PnPEntity" in txt else pr
        return subprocess.CompletedProcess(args, 0, out, "")
    return runner


def run_win(entities=ENT, printers=(PRN,), wmi=(WMI,), spooler="Running", duplex=True):
    return windows.diagnose(dc.Deadline(30), win_runner(list(entities), list(printers), list(wmi), spooler),
                            duplex_fn=lambda n, p: duplex)


def test_as_list_variants():
    assert windows.as_list("") == []
    assert windows.as_list('{"a": 1}') == [{"a": 1}]
    assert windows.as_list('[{"a": 1}, {"b": 2}]') == [{"a": 1}, {"b": 2}]
    assert windows.as_list('{"value": [{"a": 1}], "Count": 1}') == [{"a": 1}]
    assert windows.as_list("garbage") == []


def test_windows_binding_by_port():
    devices, ports = windows.build_usb_devices(ENT)
    assert ports == {"USB001": 0}
    d = devices[0]
    assert d["serial"] == "E7N123456" and d["port"] == "Port_#0002.Hub_#0001" and d["product"] == "HL-L2321D series"
    assert d["is_printer_class"] is True
    # composite device: USBPRINT -> MI_01 -> node
    mi = "USB\\VID_04F9&PID_2F6C&MI_01\\7&99&0&0001"
    ent = [dict(ENT[0], Service=""), {"InstanceId": mi, "Name": "USB Printing Support", "Status": "OK", "ConfigManagerErrorCode": 0,
                                      "Service": "usbprint", "Parent": NODE},
           dict(ENT[1], Parent=mi)]
    _, ports2 = windows.build_usb_devices(ent)
    assert ports2 == {"USB001": 0}


def test_windows_serial_generated_ids_have_no_serial():
    ent = [dict(ENT[0], InstanceId="USB\\VID_04F9&PID_2F6C\\6&2A3B&0&2"), dict(ENT[1], Parent="USB\\VID_04F9&PID_2F6C\\6&2A3B&0&2")]
    d, _ = windows.build_usb_devices(ent)
    assert d[0]["serial"] == ""


def test_windows_happy_path():
    os_info, devices, checks = run_win()
    assert os_info["system"] == "windows"
    assert devices[0]["queue"] == "Brother HL-L2320D series" and devices[0]["driver_matches_model"] is True
    assert by_id(checks, "brother_usb_present")[0]["status"] == "ok"
    assert by_id(checks, "usb_conflict")[0]["status"] == "ok"
    assert by_id(checks, "queue_uri_matches")[0]["status"] == "ok" and "USB001" in by_id(checks, "queue_uri_matches")[0]["detail"]
    assert by_id(checks, "spooler_running")[0]["status"] == "ok"
    assert by_id(checks, "printer_state")[0]["status"] == "ok"
    assert by_id(checks, "duplex_unit")[0]["status"] == "ok"
    assert by_id(checks, "driver_is_generic")[0]["status"] == "ok"
    json.dumps(dc.build_report(os_info, devices, checks))


def test_windows_pnp_error_code_28_and_unplugged():
    bad = [dict(ENT[0], ConfigManagerErrorCode=28, Status="Error")] + ENT[1:]
    _, _, checks = run_win(entities=bad)
    uc = by_id(checks, "usb_conflict")[0]
    assert uc["status"] == "fail" and "28" in uc["detail"] and "chưa cài driver" in uc["detail"]
    _, devices, checks = run_win(entities=[])
    assert devices == [] and by_id(checks, "brother_usb_present")[0]["status"] == "fail"
    q = by_id(checks, "queue_uri_matches")[0]
    assert q["status"] == "fail" and "USB001" in q["detail"]


def test_windows_generic_driver_and_states():
    gen = dict(PRN, DriverName="Microsoft IPP Class Driver", PrinterStatus="Offline")
    _, _, checks = run_win(printers=[gen], wmi=[dict(WMI, WorkOffline=True, DetectedErrorState=4)])
    assert by_id(checks, "driver_is_generic")[0]["status"] == "warn"
    ps = by_id(checks, "printer_state")[0]
    assert ps["status"] == "fail" and "offline" in ps["detail"].lower() and "Hết giấy" in ps["detail"]
    _, _, checks = run_win(printers=[dict(PRN, PrinterStatus="Paused")], wmi=[WMI])
    assert by_id(checks, "queue_enabled")[0]["status"] == "fail"
    _, _, checks = run_win(spooler="Stopped")
    assert by_id(checks, "spooler_running")[0]["status"] == "fail"
    _, _, checks = run_win(duplex=False)
    assert by_id(checks, "duplex_unit")[0]["status"] == "warn"  # HL-L2321D has a D suffix


def test_windows_ambiguous_two_same_model_no_port_mapping():
    n2 = "USB\\VID_04F9&PID_2F6C\\BBB"
    ent = [dict(ENT[0], InstanceId=NODE), dict(ENT[0], InstanceId=n2)]  # no USBPRINT children -> no port mapping
    _, devices, checks = run_win(entities=ent)
    q = by_id(checks, "queue_uri_matches")[0]
    assert q["status"] == "warn" and "không xác định" in q["detail"]
    assert all(d["queue"] is None for d in devices)


def test_windows_explain_numeric_status():
    items = windows.explain_win_state({"PrinterStatus": 5}, {})
    assert items[0][1] == "Hết giấy"
    assert windows.explain_win_state({"PrinterStatus": "Normal"}, {"DetectedErrorState": 8})[0][1] == "Kẹt giấy"
    assert "43" and "chưa cài driver" in windows.cm_meaning(28) and "mã 99" in windows.cm_meaning(99)


def test_windows_powershell_failure_is_warn():
    def runner(args, **kw):
        return subprocess.CompletedProcess(args, 1, "", "blocked")
    _, devices, checks = windows.diagnose(dc.Deadline(30), runner)
    assert by_id(checks, "usb_scan")[0]["status"] == "warn" and devices == []
    assert by_id(checks, "spooler_running")[0]["status"] == "warn"


# ---------------------------------------------------------------- entry point + client

def test_run_diagnostics_never_raises(monkeypatch):
    def boom(dl):
        raise RuntimeError("x")
    monkeypatch.setattr(linux, "diagnose", boom)
    rep = diag.run_diagnostics(system="linux")
    assert rep["checks"][0]["status"] == "fail" and "RuntimeError" in rep["checks"][0]["detail"]
    assert {"generated_at", "agent_version", "os", "devices", "checks"} <= set(rep)


def test_client_diagnose_message(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from pfh_agent.backends.base import Backend
    from pfh_agent.state import JobStore

    class B(Backend):
        def list_printers(self): return []
        def print_pdf(self, *a, **k): return "Q-1"
        def print_test_page(self, p): return "Q-1"
        def job_state(self, h): return "printing"
        def cancel(self, h): pass

    monkeypatch.setattr(diag, "run_diagnostics", lambda *a, **k: {"generated_at": 1, "checks": [], "devices": []})
    a = cl.Agent(SimpleNamespace(server="http://x", token="t"), B(), JobStore(str(tmp_path / "s.json")))
    sent = []

    async def send(m): sent.append(m)
    a._send = send

    async def go():
        await a._handle({"type": "diagnose", "request_id": "r1"})
        await asyncio.gather(*list(a._bg))
    asyncio.run(go())
    assert sent == [{"type": "diagnostics", "request_id": "r1", "report": {"generated_at": 1, "checks": [], "devices": []}}]

    def fail(*a, **k):
        raise RuntimeError("kaput")
    monkeypatch.setattr(diag, "run_diagnostics", fail)
    sent.clear()
    asyncio.run(go())
    assert sent[0]["request_id"] == "r1" and sent[0]["report"]["checks"][0]["status"] == "fail"


def test_client_passes_preprocessed(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from pfh_agent.backends.base import Backend
    from pfh_agent.state import JobStore
    seen = {}

    class B(Backend):
        def list_printers(self): return []
        def print_pdf(self, printer_id, path, options, title, job_id="", preprocessed=None):
            seen.update(options=options, pre=preprocessed)
            return "Q-1"
        def print_test_page(self, p): return "Q-1"
        def job_state(self, h): return "completed"
        def cancel(self, h): pass

    a = cl.Agent(SimpleNamespace(server="http://x", token="t"), B(), JobStore(str(tmp_path / "s.json")))
    a._send = lambda m: asyncio.sleep(0)

    async def dl(url, dest):
        open(dest, "wb").write(b"%PDF")
    a._download = dl
    monkey_sleep = cl.JOB_POLL
    cl.JOB_POLL = 0
    try:
        run = cl.JobRun("j1")
        asyncio.run(a._run_job(run, {"job_id": "j1", "kind": "file", "printer_id": "Q", "download_url": "/x",
                                     "options": {"copies": 2}, "preprocessed": ["page_ranges", 5]}))
    finally:
        cl.JOB_POLL = monkey_sleep
    assert seen["pre"] == ["page_ranges"] and seen["options"] == {"copies": 2}
