import pytest

from pfh_agent import capabilities as cap
from pfh_agent.backends import cups as c
from pfh_agent.backends.base import normalize_options, preprocessed_set
from pfh_agent.backends.windows import build_sumatra_settings

LPOPTIONS_L = """\
PageSize/Media Size: Letter Legal Executive *A4 A5 A6 B5 ISOB5 A4.Borderless Custom.WIDTHxHEIGHT
Duplex/Double-Sided Printing: *None DuplexNoTumble DuplexTumble
ColorModel/Color Model: *Gray RGB
InputSlot/Paper Source: *Auto Tray1 MultiPurpose Manual
BRResolution/Resolution: 300dpi *600dpi HQ1200
Option1/Duplex Unit: True *False
"""


def test_parse_lpoptions_l():
    o = cap.parse_lpoptions_l(LPOPTIONS_L)
    assert o["PageSize"]["default"] == "A4" and "Letter" in o["PageSize"]["choices"]
    assert o["Duplex"]["text"] == "Double-Sided Printing" and o["Duplex"]["choices"][0] == "None"
    assert o["InputSlot"]["default"] == "Auto"


def test_capabilities_from_ppd():
    caps = cap.capabilities_from_ppd(cap.parse_lpoptions_l(LPOPTIONS_L))
    assert caps["duplex"] is True and caps["color"] is True
    assert caps["media"] == ["A4", "A5", "A6", "B5", "Letter", "Legal", "Executive"]
    assert [t["id"] for t in caps["trays"]] == ["Tray1", "MultiPurpose", "Manual"]
    assert caps["trays"][0]["name"] == "Tray 1" and caps["trays"][1]["name"] == "Multi Purpose"
    assert caps["quality"] == ["draft", "normal", "high"]


def test_capabilities_defaults_and_mono():
    assert cap.capabilities_from_ppd({}) == {"duplex": None, "color": None, "media": [], "trays": [], "quality": []}
    mono = cap.capabilities_from_ppd(cap.parse_lpoptions_l("PageSize/Media: *A4 Letter\nColorModel/C: *Gray\n"))
    assert mono["color"] is False and mono["duplex"] is False  # full PPD without any duplex option
    ipp = cap.capabilities_from_ppd(cap.parse_lpoptions_l(
        "print-color-mode/Color: auto *color monochrome\nsides/2-Sided: *one-sided two-sided-long-edge\n"))
    assert ipp["color"] is True and ipp["duplex"] is True


@pytest.mark.parametrize("name,exp", [
    ("A4", "A4"), ("A4.Borderless", "A4"), ("iso_a4_210x297mm", "A4"), ("na_letter_8.5x11in", "Letter"),
    ("B5 (JIS)", "B5"), ("ISOB5", "B5"), ("Letter (8.5 x 11 in)", "Letter"), ("Executive", "Executive"),
    ("Letter Small", None), ("Custom.WIDTHxHEIGHT", None), ("", None)])
def test_map_media_name(name, exp):
    assert cap.map_media_name(name) == exp


def test_capabilities_from_win():
    caps = cap.capabilities_from_win(1, 1, ["A4", "Letter", "B5 (JIS)", "Foo"], ["Auto", "Tray 1", "Manual"],
                                     [7, 1, 4], [(600, 600), (1200, 1200)])
    assert caps["duplex"] is True and caps["color"] is True and caps["media"] == ["A4", "B5", "Letter"]
    assert caps["trays"] == [{"id": "1", "name": "Tray 1"}, {"id": "4", "name": "Manual"}]
    assert caps["quality"] == ["draft", "normal", "high"]
    assert cap.capabilities_from_win(-1, None)["duplex"] is None


# ---------------------------------------------------------------- options v2

def test_normalize_v1_compat():
    assert normalize_options({"fit_to_page": False})["scaling"] == "actual"
    assert normalize_options({"fit_to_page": True})["scaling"] == "fit"
    assert normalize_options({})["scaling"] == "fit"
    assert normalize_options({"scaling": "fill", "fit_to_page": False})["scaling"] == "fill"
    n = normalize_options({"copies": 500, "scale_percent": 9999, "media": "Foo", "quality": "x"})
    assert n["copies"] == 99 and n["scale_percent"] == 400 and n["media"] == "A4" and n["quality"] == "normal"


def test_preprocessed_set_aliases():
    assert {"page_ranges", "reverse"} <= preprocessed_set(["page_selection"])
    assert "scaling" in preprocessed_set(["scale_percent"])


def _lp(opts, pre=None, ppd=None):
    return " ".join(c.build_lp_args("Q", "/f.pdf", "t", opts, pre, ppd))


def test_lp_v2_basics():
    ppd = cap.parse_lpoptions_l(LPOPTIONS_L)
    s = _lp({"copies": 2, "collate": False, "color": "monochrome", "duplex": "two-sided-short-edge",
             "media": "A6", "quality": "high", "tray": "Tray1", "scaling": "fill", "orientation": "portrait"}, ppd=ppd)
    for frag in ("-n 2", "collate=false", "sides=two-sided-short-edge", "print-color-mode=monochrome",
                 "ColorModel=Gray", "media=A6", "print-quality=5", "BRResolution=HQ1200", "InputSlot=Tray1",
                 "print-scaling=fill", "orientation-requested=3"):
        assert frag in s, frag
    d = _lp({"quality": "draft", "scaling": "actual"}, ppd=ppd)
    assert "print-quality=3" in d and "BRResolution=300dpi" in d and "print-scaling=none" in d
    assert "fit-to-page" in _lp({}) and "print-scaling=fit" in _lp({})


def test_lp_ppd_dependent_options_skipped_without_ppd():
    s = _lp({"color": "monochrome", "tray": "Tray1", "quality": "high"}, ppd=None)
    assert "ColorModel" not in s and "InputSlot" not in s and "BRResolution" not in s
    assert "print-quality=5" in s
    ppd = cap.parse_lpoptions_l("InputSlot/S: *Auto Tray1\n")
    assert "InputSlot" not in _lp({"tray": "Bogus"}, ppd=ppd)


def test_lp_skips_preprocessed():
    o = {"page_ranges": "1-3", "page_set": "odd", "reverse": True, "pages_per_sheet": 4, "scaling": "custom",
         "scale_percent": 80, "orientation": "landscape"}
    s = _lp(o)
    for frag in ("page-ranges=1-3", "page-set=odd", "outputorder=reverse", "number-up=4", "natural-scaling=80",
                 "orientation-requested=4"):
        assert frag in s, frag
    s = _lp(o, ["page_ranges", "page_set", "reverse", "pages_per_sheet", "scaling", "orientation"])
    for frag in ("page-ranges", "page-set", "outputorder", "number-up", "natural-scaling", "orientation-requested",
                 "print-scaling", "fit-to-page"):
        assert frag not in s, frag


def test_sumatra_v2():
    s = build_sumatra_settings({"copies": 2, "duplex": "two-sided-long-edge", "color": "color", "media": "Letter",
                                "tray": "4", "orientation": "landscape", "scaling": "actual"},
                               tray_ids=["1", "4"])
    assert s == "2x,duplexlong,color,paper=Letter,bin=4,landscape,noscale"
    assert "bin=" not in build_sumatra_settings({"tray": "9"}, tray_ids=["1"])
    assert "bin=" not in build_sumatra_settings({"tray": "1"})
    p = build_sumatra_settings({"page_ranges": "2-3", "page_set": "even", "orientation": "portrait"},
                               preprocessed=["page_ranges", "page_set", "orientation"])
    assert p == "simplex,paper=A4,fit"
    assert "even" in build_sumatra_settings({"page_set": "even"})
    assert "paper=" not in build_sumatra_settings({"media": "Executive"})
    assert build_sumatra_settings({"scaling": "fill"}).endswith(",fit")


def test_cups_backend_caps_cache(monkeypatch):
    calls = []

    def fake_run(args, timeout=30, check=True):
        calls.append(args)
        return 0, LPOPTIONS_L, ""
    monkeypatch.setattr(c, "run", fake_run)
    b = c.CupsBackend()
    ppd, caps = b.queue_options("Q")
    assert caps["duplex"] is True and "Duplex" in ppd
    b.queue_options("Q")
    assert len(calls) == 1  # cached 5 min
    t = list(b._ppd_cache["Q"])
    t[0] = 0
    b._ppd_cache["Q"] = tuple(t)
    b.queue_options("Q")
    assert len(calls) == 2
