"""Scanning from a multifunction printer (docs/CONTRACT-v8.md "Scanning").

Linux/macOS: SANE through the ``scanimage`` CLI (Brother brscan drivers or sane-airscan). The parsers and the
option mapping are pure functions; running commands goes through an injectable runner so everything is testable
without hardware. Windows is not supported yet and says so cleanly.
"""
from __future__ import annotations

import io
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("pfh_agent.scanner")

SCAN_TIMEOUT = 150.0          # kill scanimage after this long (the hub gives up after 180 s)
LIST_TIMEOUT = 25.0
OPTS_TIMEOUT = 20.0
REFRESH_EVERY = 60.0
MAX_BYTES = 50 * 1024 * 1024  # size of the result sent to the hub
RAW_CAP = 400 * 1024 * 1024   # raw scanner output on disk
MAX_PAGES = 50
RESOLUTIONS = (75, 100, 150, 200, 300, 400, 600, 1200)
MODES = ("Color", "Gray", "Lineart")
SOURCES = ("Flatbed", "ADF")
FORMATS = {"pdf": "application/pdf", "jpeg": "image/jpeg"}
UNSUPPORTED_WINDOWS = "Chưa hỗ trợ quét trên Windows"
NO_SCANIMAGE = "Chưa cài scanimage (gói sane-utils) trên máy tính này"


class ScanError(RuntimeError):
    """Message is Vietnamese and safe to show to the end user."""


def unsupported_reason(platform: Optional[str] = None) -> str:
    """Why scanning cannot work on this platform ('' when it can)."""
    return UNSUPPORTED_WINDOWS if (platform or sys.platform).startswith("win") else ""


# ---------------------------------------------------------------- parsers (pure)
_DEV = re.compile(r"^device\s+[`'\"](?P<id>.+?)['\"]\s+is\s+an?\s+(?P<desc>.+?)\s*$")


def parse_devices(output: str) -> List[Tuple[str, str]]:
    """`scanimage -L` -> [(device id, display name)]."""
    out = []
    for line in (output or "").splitlines():
        m = _DEV.match(line.strip())
        if not m:
            continue
        desc = re.sub(r"\s+ip=\S+.*$", "", m.group("desc"))
        desc = re.sub(r"^(eSCL|WSD|IPP)\s+", "", desc)
        desc = re.sub(r"\s+(USB\s+)?(scanner|multi-function peripheral|flatbed scanner)$", "", desc, flags=re.I).strip()
        out.append((m.group("id"), desc or m.group("id")))
    return out


_OPT = re.compile(r"^\s+--(?P<name>[A-Za-z0-9-]+)(?:\s+(?P<vals>.*?))?\s+\[(?P<default>(?:[^\[\]]|\[[^\[\]]*\])*)\]\s*$")


def parse_options(output: str) -> Dict[str, Dict[str, Any]]:
    """`scanimage -d DEV -A` -> {option: {"values": [str], "range": (lo, hi) | None, "default": str}}.

    Only options that carry a `[default]` are returned (that is all we need: resolution, mode, source)."""
    opts: Dict[str, Dict[str, Any]] = {}
    for line in (output or "").splitlines():
        m = _OPT.match(line.rstrip())
        if not m or m.group("default").strip().lower() == "inactive":
            continue
        vals = (m.group("vals") or "").strip()
        rng = re.match(r"^(-?\d+(?:\.\d+)?)\.\.(-?\d+(?:\.\d+)?)", vals)
        vals = re.sub(r"\s*\(in steps of \d+\)\s*$", "", vals)
        vals = re.sub(r"(?<=\d)dpi$", "", vals)
        listed = [v.strip() for v in vals.split("|") if v.strip()] if "|" in vals or not rng else []
        opts[m.group("name")] = {"values": listed, "default": m.group("default").strip(),
                                 "range": (float(rng.group(1)), float(rng.group(2))) if rng else None}
    return opts


def map_modes(values: List[str]) -> Dict[str, str]:
    """canonical mode -> the device's own value."""
    out: Dict[str, str] = {}
    for v in values:
        low = v.lower()
        if "color" in low or "colour" in low:
            canon = "Color"
        elif "gray" in low or "grey" in low:
            canon = "Gray"
        elif "lineart" in low or "black" in low or low in ("binary", "halftone", "b&w", "bw"):
            canon = "Lineart"
        else:
            continue
        cur = out.get(canon)
        # prefer plain values ("24bit Color", "True Gray") over variants ("Color[Fast]", "Gray[Error Diffusion]")
        if cur is None or ("[" in cur and "[" not in v) or (canon == "Gray" and "true" in low):
            out[canon] = v
    return out


def map_sources(values: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for v in values:
        low = v.lower()
        if "flat" in low:
            canon = "Flatbed"
        elif "feeder" in low or "adf" in low:
            canon = "ADF"
        else:
            continue
        cur = out.get(canon)
        if cur is None or ("duplex" in cur.lower() and "duplex" not in low):  # prefer single-sided over duplex
            out[canon] = v
    return out


def map_resolutions(opt: Optional[Dict[str, Any]]) -> List[int]:
    if not opt:
        return []
    got = set()
    for v in opt.get("values") or []:
        m = re.match(r"^(\d+)(?:\.\d+)?$", v)
        if m and int(m.group(1)) in RESOLUTIONS:
            got.add(int(m.group(1)))
    if opt.get("range"):
        lo, hi = opt["range"]
        got |= {r for r in RESOLUTIONS if lo <= r <= hi}
    return sorted(got)


class ScannerInfo:
    """One scanner as discovered: wire form for the hub plus the device-specific option values."""

    def __init__(self, dev: str, name: str, modes: Dict[str, str], sources: Dict[str, str], resolutions: List[int],
                 has_mode: bool = True, has_source: bool = True):
        self.dev, self.name = dev, name
        self.modes, self.sources, self.resolutions = modes, sources, resolutions
        self.has_mode, self.has_source = has_mode, has_source

    def wire(self) -> Dict[str, Any]:
        return {"id": self.dev, "name": self.name, "sources": [s for s in SOURCES if s in self.sources] or ["Flatbed"],
                "resolutions": list(self.resolutions), "modes": [m for m in MODES if m in self.modes] or ["Color"]}


def info_from_output(dev: str, name: str, options_output: str) -> Optional[ScannerInfo]:
    opts = parse_options(options_output)
    res = map_resolutions(opts.get("resolution")) or [r for r in (150, 300, 600)]
    modes = map_modes(opts.get("mode", {}).get("values", []))
    sources = map_sources(opts.get("source", {}).get("values", []))
    if not sources:
        sources = {"Flatbed": ""}
    return ScannerInfo(dev, name, modes or {"Color": ""}, sources, res, has_mode=bool(modes), has_source=bool(opts.get("source") and sources != {"Flatbed": ""}))


# ---------------------------------------------------------------- command running
Runner = Callable[..., Tuple[int, str]]


def _size(path: str) -> int:
    try:
        if os.path.isdir(path):
            return sum(os.path.getsize(os.path.join(path, f)) for f in os.listdir(path))
        return os.path.getsize(path)
    except OSError:
        return 0


def run_command(argv: List[str], timeout: float, stdout_path: Optional[str] = None, cancel: Optional[threading.Event] = None,
                max_out: int = RAW_CAP, watch: Optional[str] = None) -> Tuple[int, str]:
    """Run argv (no shell) in its own process group. Returns (returncode, text) where text is stdout, or stderr when
    stdout goes to a file. Kills the whole group on timeout, cancel or when the output file exceeds max_out."""
    out_f = open(stdout_path, "wb") if stdout_path else tempfile.TemporaryFile()
    err_f = tempfile.TemporaryFile()
    try:
        kw: Dict[str, Any] = {"start_new_session": True} if os.name == "posix" else {}
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out_f, stderr=err_f, **kw)
        deadline, why = time.monotonic() + timeout, ""
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                why = "cancel"
            elif time.monotonic() > deadline:
                why = "timeout"
            elif (watch or stdout_path) and _size(watch or stdout_path) > max_out:
                why = "size"
            if why:
                _kill(proc)
                break
            time.sleep(0.2)
        proc.wait()
        if why == "timeout":
            raise ScanError("Máy quét không phản hồi (quá thời gian), hãy kiểm tra máy và thử lại")
        if why == "cancel":
            raise ScanError("Đã hủy quét")
        if why == "size":
            raise ScanError("Bản quét quá lớn, hãy giảm độ phân giải")
        err_f.seek(0)
        err = err_f.read().decode("utf-8", "replace")
        if stdout_path:
            return proc.returncode, err
        out_f.seek(0)
        return proc.returncode, out_f.read().decode("utf-8", "replace") + (("\n" + err) if proc.returncode else "")
    finally:
        out_f.close()
        err_f.close()


def _kill(proc: "subprocess.Popen") -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


_ERRORS = (("out of documents", "Khay giấy tự động (ADF) đang trống"), ("no docs", "Khay giấy tự động (ADF) đang trống"),
           ("document feeder jammed", "Giấy bị kẹt trong khay ADF"), ("jammed", "Giấy bị kẹt trong máy quét"),
           ("cover open", "Nắp máy quét đang mở"), ("device busy", "Máy quét đang bận"),
           ("invalid argument", "Máy quét không nhận cài đặt này, hãy thử độ phân giải hoặc nguồn khác"),
           ("access denied", "Không có quyền truy cập máy quét (kiểm tra nhóm scanner/lp của người dùng agent)"),
           ("no scanners were identified", "Không tìm thấy máy quét"),
           ("error during device i/o", "Lỗi giao tiếp với máy quét, hãy kiểm tra cáp USB"))


def friendly_error(text: str) -> str:
    low = (text or "").lower()
    for key, msg in _ERRORS:
        if key in low:
            return msg
    last = next((ln.strip() for ln in reversed((text or "").splitlines()) if ln.strip()), "")
    return ("Quét không thành công: " + last[:120]) if last else "Quét không thành công"


# ---------------------------------------------------------------- conversion (Pillow)
MAX_TOTAL_PIXELS = 2_500_000_000   # decoded pixels per job (600 dpi colour A4 x 20 pages is about 0.7e9)
MAX_PAGE_PIXELS = 300_000_000
TOO_MUCH = ("Bản quét quá lớn để xử lý (%s). Hãy giảm độ phân giải, quét ít trang hơn hoặc chọn Xám/Đen trắng")


def _page_image(Image, path: str):
    """Decode one page to RGB or L (never kept after the caller is done with it)."""
    im = Image.open(path)
    im.load()
    if im.mode in ("RGB", "L"):
        return im
    conv = im.convert("RGB" if im.mode in ("RGBA", "P", "CMYK") else "L")
    im.close()
    return conv


def _write_pdf(pages: List[str], resolution: int, dest: str, Image) -> None:
    """Stream pages into a PDF one at a time (JPEG-encoded, so memory stays about one decoded page)."""
    n = len(pages)
    offsets: List[int] = []
    with open(dest, "wb") as out:
        def obj(num: int, body: bytes) -> None:
            while len(offsets) < num:
                offsets.append(0)
            offsets[num - 1] = out.tell()
            out.write(b"%d 0 obj\n" % num + body + b"\nendobj\n")
        out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        obj(1, b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = b" ".join(b"%d 0 R" % (3 + 3 * i) for i in range(n))
        obj(2, b"<< /Type /Pages /Count %d /Kids [%s] >>" % (n, kids))
        for i, path in enumerate(pages):
            im = _page_image(Image, path)
            try:
                w, h = im.size
                gray = im.mode == "L"
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=85, dpi=(resolution, resolution))
            finally:
                im.close()
            jpg = buf.getvalue()
            buf.close()
            pw, ph = w * 72.0 / resolution, h * 72.0 / resolution
            pid = 3 + 3 * i
            obj(pid, (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.2f %.2f] /Resources << /XObject << /Im0 %d 0 R >> >> "
                      b"/Contents %d 0 R >>" % (pw, ph, pid + 2, pid + 1)))
            content = b"q %.2f 0 0 %.2f 0 0 cm /Im0 Do Q" % (pw, ph)
            obj(pid + 1, b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
            head = (b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /%s /BitsPerComponent 8 "
                    b"/Filter /DCTDecode /Length %d >>\nstream\n" % (w, h, b"DeviceGray" if gray else b"DeviceRGB", len(jpg)))
            obj(pid + 2, head + jpg + b"\nendstream")
            del jpg
            if out.tell() > MAX_BYTES:
                raise ScanError("Bản quét quá lớn (trên 50 MB), hãy giảm độ phân giải hoặc chọn Xám/Đen trắng")
        xref = out.tell()
        out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1))
        for o in offsets:
            out.write(b"%010d 00000 n \n" % o)
        out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(offsets) + 1, xref))


def convert_pages(pages: List[str], fmt: str, resolution: int, dest: str) -> str:
    """PNG/TIFF page files -> one PDF (all pages) or one JPEG (single page). Returns dest. ScanError on failure.
    Pages are decoded one at a time; the total pixel count is checked from the headers before decoding anything."""
    from PIL import Image, UnidentifiedImageError
    Image.MAX_IMAGE_PIXELS = MAX_PAGE_PIXELS
    if not pages:
        raise ScanError("Máy quét không trả về trang nào")
    if fmt == "jpeg" and len(pages) > 1:
        raise ScanError("Quét nhiều trang cần chọn định dạng PDF")
    try:
        total, colour = 0, False
        for p in pages:
            with Image.open(p) as im:  # header only
                total += im.size[0] * im.size[1]
                colour = colour or im.mode not in ("1", "L", "I;16", "I", "F")
        if total > MAX_TOTAL_PIXELS:
            raise ScanError(TOO_MUCH % ("%d trang, %d dpi" % (len(pages), resolution)))
        if len(pages) > 1 and colour and resolution >= 1200:
            raise ScanError(TOO_MUCH % "nhiều trang màu 1200 dpi")
        if fmt == "jpeg":
            im = _page_image(Image, pages[0])
            try:
                im.save(dest, "JPEG", quality=88, dpi=(resolution, resolution))
            finally:
                im.close()
        else:
            _write_pdf(pages, resolution, dest, Image)
    except ScanError:
        raise
    except MemoryError:
        raise ScanError(TOO_MUCH % "thiếu bộ nhớ")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as e:
        raise ScanError("Không đọc được ảnh từ máy quét (%s)" % type(e).__name__)
    if os.path.getsize(dest) > MAX_BYTES:
        raise ScanError("Bản quét quá lớn (trên 50 MB), hãy giảm độ phân giải hoặc chọn Xám/Đen trắng")
    return dest


# ---------------------------------------------------------------- service
class ScannerService:
    """Discovers scanners (cached, refreshed in the background) and runs scans, one per scanner at a time."""

    def __init__(self, runner: Runner = run_command, platform: Optional[str] = None, which: Callable[[str], Optional[str]] = shutil.which):
        self.runner, self.platform, self.which = runner, platform or sys.platform, which
        self.found: Dict[str, ScannerInfo] = {}
        self._last = 0.0
        self._lock = threading.Lock()
        self._active: Dict[str, threading.Event] = {}   # scanner id -> cancel event while scanning

    # ---- discovery
    def refresh(self, force: bool = False) -> List[Dict[str, Any]]:
        """Re-detect scanners (at most every REFRESH_EVERY s; never while one is scanning). Returns the wire list."""
        with self._lock:
            busy = bool(self._active)
        if busy or (not force and time.monotonic() - self._last < REFRESH_EVERY and self._last):
            return self.wire()
        self._last = time.monotonic()
        if unsupported_reason(self.platform) or not self.which("scanimage"):
            self.found = {}
            return []
        try:
            _, text = self.runner(["scanimage", "-L"], LIST_TIMEOUT)
            devs = parse_devices(text)
        except (ScanError, OSError) as e:
            log.debug("scanimage -L failed: %s", e)
            return self.wire()
        found: Dict[str, ScannerInfo] = {}
        for dev, name in devs[:16]:
            if dev.startswith("-"):
                continue
            old = self.found.get(dev)
            if old is not None:
                found[dev] = old
                continue
            try:
                rc, opts = self.runner(["scanimage", "-d", dev, "-A"], OPTS_TIMEOUT)
            except (ScanError, OSError) as e:
                log.debug("scanimage -A %s failed: %s", dev, e)
                continue
            if rc == 0:
                found[dev] = info_from_output(dev, name, opts)
        self.found = found
        return self.wire()

    def wire(self) -> List[Dict[str, Any]]:
        return [s.wire() for s in list(self.found.values())[:8]]

    # ---- scanning
    def validate(self, scanner_id: str, options: Any) -> Tuple[ScannerInfo, Dict[str, Any]]:
        why = unsupported_reason(self.platform)
        if why:
            raise ScanError(why)
        info = self.found.get(scanner_id)
        if info is None:
            raise ScanError("Không tìm thấy máy quét này trên máy tính")
        o = options if isinstance(options, dict) else {}
        res = o.get("resolution", 300)
        mode, source, fmt = o.get("mode", "Color"), o.get("source", "Flatbed"), o.get("format", "pdf")
        if isinstance(res, bool) or res not in info.resolutions:
            raise ScanError("Độ phân giải không hợp lệ cho máy quét này")
        if mode not in info.modes or source not in info.sources or fmt not in FORMATS:
            raise ScanError("Cài đặt quét không hợp lệ cho máy quét này")
        return info, {"resolution": int(res), "mode": mode, "source": source, "format": fmt}

    def command(self, info: ScannerInfo, o: Dict[str, Any], batch_dir: Optional[str] = None) -> List[str]:
        argv = ["scanimage", "-d", info.dev, "--format=png", "--resolution", str(o["resolution"])]
        if info.has_mode and info.modes.get(o["mode"]):
            argv += ["--mode", info.modes[o["mode"]]]
        if info.has_source and info.sources.get(o["source"]):
            argv += ["--source", info.sources[o["source"]]]
        if batch_dir:
            argv += ["--batch=" + os.path.join(batch_dir, "page%03d.png"), "--batch-count=%d" % MAX_PAGES]
        return argv

    def scan(self, scanner_id: str, options: Any, workdir: str, cancel: Optional[threading.Event] = None) -> Tuple[str, str]:
        """Run one scan. Returns (result file path, mime). Raises ScanError with a Vietnamese message."""
        info, o = self.validate(scanner_id, options)
        ev = cancel or threading.Event()
        with self._lock:
            if info.dev in self._active:
                raise ScanError("Máy quét đang bận")
            self._active[info.dev] = ev
        try:
            pages = self._capture(info, o, workdir, ev)
            ext = ".pdf" if o["format"] == "pdf" else ".jpg"
            dest = os.path.join(workdir, "result" + ext)
            convert_pages(pages, o["format"], o["resolution"], dest)
            return dest, FORMATS[o["format"]]
        finally:
            with self._lock:
                self._active.pop(info.dev, None)

    def _capture(self, info: ScannerInfo, o: Dict[str, Any], workdir: str, ev: threading.Event) -> List[str]:
        adf = o["source"] == "ADF"
        if adf:
            batch = os.path.join(workdir, "pages")
            os.makedirs(batch, exist_ok=True)
            rc, err = self.runner(self.command(info, o, batch), SCAN_TIMEOUT, stdout_path=os.devnull, cancel=ev, watch=batch)
            pages = sorted(os.path.join(batch, f) for f in os.listdir(batch) if f.endswith(".png"))
            pages = [p for p in pages if os.path.getsize(p) > 0]
            # SANE ends an ADF batch with "out of documents" (exit 7): fine when we got pages
            if not pages:
                raise ScanError(friendly_error(err) if rc else "Khay giấy tự động (ADF) đang trống")
            if rc not in (0, 7) and "out of documents" not in err.lower():
                raise ScanError(friendly_error(err))
            return pages
        page = os.path.join(workdir, "page001.png")
        rc, err = self.runner(self.command(info, o), SCAN_TIMEOUT, stdout_path=page, cancel=ev)
        if rc != 0 or not os.path.isfile(page) or os.path.getsize(page) == 0:
            raise ScanError(friendly_error(err))
        return [page]

    def cancel(self, scanner_id: str) -> None:
        with self._lock:
            ev = self._active.get(scanner_id)
        if ev is not None:
            ev.set()

    def active_for(self, scanner_id: str) -> bool:
        with self._lock:
            return scanner_id in self._active
