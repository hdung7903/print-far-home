"""Printer capabilities (CONTRACT-v2 section 2): pure parsers for CUPS `lpoptions -l` and
Windows DeviceCapabilities results."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

MEDIA_ENUM = ["A4", "A5", "A6", "B5", "Letter", "Legal", "Executive"]
_MEDIA_BY_KEY = {m.lower(): m for m in MEDIA_ENUM}
_MEDIA_BY_KEY.update({"isob5": "B5", "jisb5": "B5", "iso_b5": "B5", "jis_b5": "B5", "usletter": "Letter",
                      "na_letter": "Letter", "na_legal": "Legal", "na_executive": "Executive",
                      "iso_a4": "A4", "iso_a5": "A5", "iso_a6": "A6"})


def empty_capabilities() -> Dict[str, Any]:
    return {"duplex": None, "color": None, "media": [], "trays": [], "quality": []}


def map_media_name(name: str) -> Optional[str]:
    """PPD / IPP / Windows paper name -> one of MEDIA_ENUM, or None (A4.Borderless -> A4,
    'iso_a4_210x297mm' -> A4, 'B5 (JIS)' -> B5, 'Letter Small' -> None)."""
    s = (name or "").strip().lower()
    if not s:
        return None
    m = re.match(r"^(?:iso|jis|na|om)_([a-z0-9-]+?)_", s)
    if m:
        s = m.group(1)
    s = re.sub(r"\.(borderless|fb|fullbleed|full)\w*$", "", s)
    s = re.sub(r"\(.*?\)", "", s)
    s = re.sub(r"[\s_-]+", "", s)
    return _MEDIA_BY_KEY.get(s)


def _ordered_media(names: Iterable[str]) -> List[str]:
    found = {m for m in (map_media_name(n) for n in names) if m}
    return [m for m in MEDIA_ENUM if m in found]


_LINE_RE = re.compile(r"^([^/:\s]+)(?:/([^:]*))?:\s*(.*)$")


def parse_lpoptions_l(text: str) -> Dict[str, Dict[str, Any]]:
    """`lpoptions -p Q -l` -> {name: {"text", "default", "choices"}}."""
    out: Dict[str, Dict[str, Any]] = {}
    for line in (text or "").splitlines():
        m = _LINE_RE.match(line.strip())
        if not m:
            continue
        choices, default = [], None
        for tok in m.group(3).split():
            if tok.startswith("*"):
                tok = tok[1:]
                default = tok
            if tok:
                choices.append(tok)
        out[m.group(1)] = {"text": (m.group(2) or "").strip(), "default": default, "choices": choices}
    return out


def ppd_option(opts: Optional[Dict[str, Dict[str, Any]]], *names: str) -> Optional[Dict[str, Any]]:
    if not opts:
        return None
    low = {k.lower(): v for k, v in opts.items()}
    for n in names:
        if n.lower() in low:
            return low[n.lower()]
    return None


NONE_LIKE = {"none", "off", "false", "onesided", "one-sided", "simplex", "no"}
AUTO_LIKE = {"auto", "autoselect", "auto-select", "automatic", "default", "formsource", "printerdefault"}
GRAY_WORDS = ("gray", "grey", "mono", "blackwhite", "bw")
COLOR_WORDS = {"rgb", "cmyk", "color", "colour", "cmy", "srgb", "colorful"}
DUPLEX_OPTS = ("Duplex", "KD03Duplex", "BRDuplex", "Sides")
COLOR_OPTS = ("ColorModel", "print-color-mode", "BRColorMode", "ColorMode", "BRMonoColor")
RES_OPTS = ("BRResolution", "Resolution", "print-quality", "OutputMode", "BRPrintQuality")
GRAY_SKIP = ("auto",)


def is_gray_choice(c: str) -> bool:
    return any(w in c.lower() for w in GRAY_WORDS)


def gray_choice(opts: Optional[Dict[str, Dict[str, Any]]]) -> Optional[str]:
    o = ppd_option(opts, "ColorModel")
    if not o:
        return None
    for c in o["choices"]:
        if is_gray_choice(c):
            return c
    return None


def tray_name(tray_id: str) -> str:
    return re.sub(r"([a-z])([A-Z0-9])", r"\1 \2", tray_id).replace("_", " ")


def capabilities_from_ppd(opts: Optional[Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
    caps = empty_capabilities()
    if not opts:
        return caps
    d = ppd_option(opts, *DUPLEX_OPTS)
    if d:
        caps["duplex"] = any(c.lower() not in NONE_LIKE for c in d["choices"])
    elif ppd_option(opts, "PageSize", "PageRegion"):
        caps["duplex"] = False  # a full PPD without any duplex option: no duplex unit
    c = ppd_option(opts, *COLOR_OPTS)
    if c:
        ch = [x.lower() for x in c["choices"]]
        if any(x in COLOR_WORDS or x.startswith(("color", "colour")) for x in ch):
            caps["color"] = True
        elif ch and all(is_gray_choice(x) for x in ch if x not in GRAY_SKIP):
            caps["color"] = False
    media: List[str] = []
    for key in ("PageSize", "PageRegion", "media"):
        o = ppd_option(opts, key)
        if o:
            media += o["choices"]
    caps["media"] = _ordered_media(media)
    slot = ppd_option(opts, "InputSlot", "media-source")
    if slot:
        caps["trays"] = [{"id": t, "name": tray_name(t)} for t in slot["choices"]
                         if t.lower() not in AUTO_LIKE and not t.lower().startswith("custom")]
    r = ppd_option(opts, *RES_OPTS)
    if r:
        caps["quality"] = ["draft", "normal", "high"] if len(r["choices"]) >= 2 else ["normal"]
    return caps


def resolution_key(choice: str) -> Optional[int]:
    m = re.search(r"\d+", choice or "")
    return int(m.group(0)) if m else None


def resolution_for_quality(opts: Optional[Dict[str, Dict[str, Any]]], quality: str):
    """(option name, choice) of the closest resolution choice for draft/high; None for normal/unknown."""
    if quality not in ("draft", "high"):
        return None
    for name in ("BRResolution", "Resolution"):
        o = ppd_option(opts, name)
        if not o:
            continue
        keyed = [(resolution_key(c), c) for c in o["choices"]]
        if len(keyed) < 2 or any(k is None for k, _ in keyed):
            continue
        keyed.sort(key=lambda kc: kc[0])
        real = next(k for k in opts if k.lower() == name.lower())
        return real, (keyed[0][1] if quality == "draft" else keyed[-1][1])
    return None


def capabilities_from_win(duplex: Any = None, color: Any = None, paper_names: Optional[List[str]] = None,
                          bin_names: Optional[List[str]] = None, bin_ids: Optional[List[int]] = None,
                          resolutions: Optional[List[Any]] = None) -> Dict[str, Any]:
    """Inputs are the raw DeviceCapabilities values (DC_DUPLEX=7, DC_COLORDEVICE=32, DC_PAPERNAMES=16,
    DC_BINNAMES=12, DC_BINS=6, DC_ENUMRESOLUTIONS=13); None/-1 = unknown."""
    caps = empty_capabilities()
    if isinstance(duplex, int) and duplex >= 0:
        caps["duplex"] = bool(duplex)
    if isinstance(color, int) and color >= 0:
        caps["color"] = bool(color)
    caps["media"] = _ordered_media(paper_names or [])
    names, ids = list(bin_names or []), list(bin_ids or [])
    for i, bid in enumerate(ids):
        if bid in (7, 15):  # DMBIN_AUTO, DMBIN_FORMSOURCE
            continue
        nm = names[i].strip().strip("\x00") if i < len(names) else ""
        caps["trays"].append({"id": str(bid), "name": nm or "Khay %d" % bid})
    if resolutions:
        caps["quality"] = ["draft", "normal", "high"] if len(resolutions) >= 2 else ["normal"]
    return caps
