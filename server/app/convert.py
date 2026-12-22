import asyncio
import logging
import os
import re
import shutil
import signal
import threading
import subprocess
import sys
import weakref
import tempfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageOps
import pillow_heif
from pillow_heif import register_heif_opener

from . import config, pdfwork
from .safe_env import safe_env

log = logging.getLogger("pfh.convert")

# iPhone photos (.heic/.heif) open through the same Pillow pipeline, same pixel limits. Thumbnails, depth and
# auxiliary images are never used: do not parse them.
pillow_heif.options.THUMBNAILS = False
pillow_heif.options.DEPTH_IMAGES = False
pillow_heif.options.AUX_IMAGES = False
register_heif_opener()
Image.init()  # register every plugin id now: Image.open(formats=...) raises KeyError for ids not loaded yet
# (MPO has no id of its own: iPhone multi-picture JPEGs open through "JPEG")
# Only these decoders ever run on uploads (never EPS -> Ghostscript, or any other plugin, whatever the extension).
IMAGE_FORMATS = ["PNG", "JPEG", "GIF", "BMP", "TIFF", "WEBP", "HEIF"]
# Per-frame and per-file pixel cap (a 48 MP iPhone photo is ~48M px; RGB at 60 MP is ~180 MB).
PIXEL_CAP = 60_000_000

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif"}
OFFICE_EXT = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".txt", ".csv"}
MAX_FRAMES = 20  # each frame -> A4@200dpi RGB page (~11.6 MB in memory)
_SLOTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _slots() -> asyncio.Semaphore:
    """Per-event-loop asyncio.Semaphore(2): waiters queue on the loop, not in executor threads."""
    loop = asyncio.get_running_loop()
    sem = _SLOTS.get(loop)
    if sem is None:
        sem = _SLOTS[loop] = asyncio.Semaphore(2)  # bound concurrent Pillow/soffice/pdf jobs (memory)
    return sem


def allowed_extensions() -> list[str]:
    s = {".pdf"} | IMAGE_EXT
    if config.SOFFICE:
        s |= OFFICE_EXT
    return sorted(s)


def safe_name(name: str | None) -> str:
    name = (name or "file").replace("\\", "/")
    name = os.path.basename(name)
    name = re.sub(r"[^\w.\- ]", "_", name, flags=re.UNICODE).strip(" .") or "file"
    return name[:120]


async def save_upload(file: UploadFile, dest: Path) -> int:
    limit = config.MAX_UPLOAD_MB * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"File vượt quá {config.MAX_UPLOAD_MB} MB")
                f.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "File rỗng")
    return size


def _image_to_pdf(src: Path, out: Path) -> None:
    # A4 at 200 dpi
    W, H = 1654, 2339
    pages = []
    try:
        with Image.open(src, formats=IMAGE_FORMATS) as im:
            n = min(getattr(im, "n_frames", 1), MAX_FRAMES)
            # Pillow's decompression-bomb check runs once in Image.open (primary image only). Multi-image
            # HEIC / multi-page TIFF can hide a huge later frame behind a tiny first one: check every frame's
            # header size before decoding it, plus a total budget across frames.
            limit = min(PIXEL_CAP, (Image.MAX_IMAGE_PIXELS or PIXEL_CAP) * 2)  # Pillow's hard-error threshold or ours
            total = 0
            for i in range(n):
                im.seek(i)
                px = im.size[0] * im.size[1]
                total += px
                if limit and (px > limit or total > limit * 2):
                    raise HTTPException(400, "Ảnh quá lớn")
                fr = ImageOps.exif_transpose(im.copy())
                if fr.mode in ("RGBA", "LA", "P"):
                    fr = fr.convert("RGBA")
                    bg = Image.new("RGB", fr.size, "white")
                    bg.paste(fr, mask=fr.getchannel("A"))
                    fr = bg
                else:
                    fr = fr.convert("RGB")
                pw, ph = (W, H) if fr.height >= fr.width else (H, W)
                scale = min(pw / fr.width, ph / fr.height)
                nw, nh = max(1, int(fr.width * scale)), max(1, int(fr.height * scale))
                fr = fr.resize((nw, nh), Image.LANCZOS)
                page = Image.new("RGB", (pw, ph), "white")
                page.paste(fr, ((pw - nw) // 2, (ph - nh) // 2))
                pages.append(page)
    except HTTPException:
        raise
    except Exception as e:  # PIL errors, decompression bombs
        log.warning("image convert failed: %s", e)
        raise HTTPException(400, "Không đọc được file ảnh")
    pages[0].save(out, "PDF", resolution=200.0, save_all=True, append_images=pages[1:])


SINGLE_PAGE_FILTER = 'pdf:calc_pdf_Export:{"SinglePageSheets":{"type":"boolean","value":"true"}}'
CALC_EXT = {".xls", ".xlsx", ".ods", ".csv"}


# Link update modes: Writer Content/Update/Link 0 = never, Calc Content/Update/Link 1 = never (Calc: 0 always, 1 never,
# 2 on request). Value 2 would mean "ask"/"on request" and is NOT safe.
MACRO_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>1</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="HyperlinksWithCtrlClick" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse"><value>1</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="ODFRecalcMode" oor:op="fuse"><value>1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetProxyType" oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyName" oor:op="fuse"><value>127.0.0.1</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetHTTPSProxyPort" oor:op="fuse"><value>9</value></prop></item>
<item oor:path="/org.openoffice.Inet/Settings"><prop oor:name="ooInetNoProxy" oor:op="fuse"><value></value></prop></item>
</oor:items>
"""
SOFFICE_TIMEOUT = float(os.environ.get("SOFFICE_TIMEOUT", "120"))
_soffice_gate = threading.BoundedSemaphore(max(1, min(2, int(os.environ.get("SOFFICE_CONCURRENCY", "2")))))


SOFFICE_MAX_MEM_MB = int(os.environ.get("SOFFICE_MAX_MEM_MB", "2048"))


class SofficeTimeout(Exception):
    pass


_net_prefix: list[str] | None = None


def net_isolation() -> list[str]:
    """Command prefix that runs soffice without any network (user+net namespace), detected once.
    [] -> unavailable (typical in Docker's default seccomp profile): logged, XCU proxy/link settings and the OOXML
    external-link stripping in officeprep are then the defences."""
    global _net_prefix
    if _net_prefix is not None:
        return _net_prefix
    _net_prefix = []
    if os.name == "posix":
        for cand in (["unshare", "-rn", "--"], ["bwrap", "--unshare-net", "--dev-bind", "/", "/", "--"]):
            if not shutil.which(cand[0]):
                continue
            try:
                if subprocess.run(cand + ["true"], capture_output=True, timeout=10).returncode == 0:
                    _net_prefix = cand
                    break
            except Exception:
                pass
    if _net_prefix:
        log.info("soffice runs without network via %s", _net_prefix[0])
    else:
        log.warning("no network namespace available (unshare/bwrap): soffice keeps network access; relying on config "
                    "and external-link stripping. Run the container with a seccomp profile allowing user namespaces to harden.")
    return _net_prefix


TOO_BIG = "File quá lớn để chuyển đổi"
_LIMIT_PY = ("import os,sys\n"
             "try:\n"
             " import resource\n"
             " a,f=int(sys.argv[1]),int(sys.argv[2])\n"
             " if a>0: resource.setrlimit(resource.RLIMIT_AS,(a,a))\n"
             " if f>0: resource.setrlimit(resource.RLIMIT_FSIZE,(f,f))\n"
             "except Exception: pass\n"
             "os.execvp(sys.argv[3],sys.argv[3:])\n")


def limit_prefix() -> list[str]:
    """Command prefix that applies RLIMIT_AS / RLIMIT_FSIZE inside the child just before exec (no preexec_fn: that is
    unsafe in a threaded server). prlimit(1) when present, else a tiny python wrapper. [] off POSIX or when disabled
    (macOS ignores RLIMIT_AS in practice; Windows has no rlimits: only the timeout applies there)."""
    if os.name != "posix" or SOFFICE_MAX_MEM_MB <= 0:
        return []
    b = SOFFICE_MAX_MEM_MB << 20
    f = int(os.environ.get("SOFFICE_MAX_FSIZE_MB", "512")) << 20
    if shutil.which("prlimit"):
        return ["prlimit", f"--as={b}", f"--fsize={f}", "--"]
    return [sys.executable, "-c", _LIMIT_PY, str(b), str(f)]


def killed_by_limit(rc: int) -> bool:
    """soffice died from a signal (SIGKILL/SIGABRT/SIGSEGV from an exhausted address space), not a normal failure exit."""
    return rc < 0 or rc in (134, 137, 139)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except Exception:
        pass


def _soffice(src: Path, work: Path, fmt: str) -> subprocess.CompletedProcess:
    """One headless soffice run with its own profile (macros off, links never updated); whole process group killed on timeout."""
    env = safe_env({"HOME": str(work), "USERPROFILE": str(work)})
    prof = work / "profile"
    (prof / "user").mkdir(parents=True, exist_ok=True)
    (prof / "user" / "registrymodifications.xcu").write_text(MACRO_XCU, encoding="utf-8")
    cmd = net_isolation() + limit_prefix() + [config.SOFFICE, "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nologo",
           f"-env:UserInstallation={prof.as_uri()}", "--convert-to", fmt, "--outdir", str(work), str(src)]
    with _soffice_gate:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                                start_new_session=(os.name == "posix"))
        try:
            out, err = proc.communicate(timeout=SOFFICE_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            raise SofficeTimeout()
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def soffice_convert(src: Path, fmt: str, out: Path) -> None:
    """Convert src with soffice to `fmt` (extension of `out`), result moved to out. HTTPException(400) in Vietnamese on failure."""
    if not config.SOFFICE:
        raise HTTPException(400, "Server chưa cài LibreOffice nên không in được file Office. Hãy xuất PDF trước.")
    work = Path(tempfile.mkdtemp(prefix="pfh-so-", dir=config.TMP_DIR))
    try:
        res = work / (src.stem + out.suffix)
        try:
            proc = _soffice(src, work, fmt)
        except SofficeTimeout:
            raise HTTPException(400, "File quá lớn hoặc quá phức tạp để chuyển đổi (quá thời gian chờ)")
        if proc.returncode != 0 or not res.exists():
            log.error("soffice failed (rc=%s): %s %s", proc.returncode, proc.stdout, proc.stderr)
            if killed_by_limit(proc.returncode):
                raise HTTPException(400, TOO_BIG)
            raise HTTPException(400, "Không chuyển được file sang PDF. Nếu file có mật khẩu, hãy bỏ mật khẩu rồi tải lại")
        shutil.move(str(res), out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _office_to_pdf(src: Path, out: Path, single_page_sheets: bool = False) -> None:
    if not config.SOFFICE:
        raise HTTPException(400, "Server chưa cài LibreOffice nên không in được file Office. Hãy xuất PDF trước.")
    work = Path(tempfile.mkdtemp(prefix="pfh-so-", dir=config.TMP_DIR))
    try:
        res = work / (src.stem + ".pdf")
        try:
            proc = None
            if single_page_sheets and src.suffix.lower() in CALC_EXT:
                proc = _soffice(src, work, SINGLE_PAGE_FILTER)
                if proc.returncode != 0 or not res.exists():
                    log.warning("soffice SinglePageSheets failed, falling back: %s %s", proc.stdout, proc.stderr)
                    res.unlink(missing_ok=True)
                    proc = None
            if proc is None:
                proc = _soffice(src, work, "pdf")
        except SofficeTimeout:
            raise HTTPException(400, "File quá lớn hoặc quá phức tạp để chuyển đổi (quá thời gian chờ)")
        if proc.returncode != 0 or not res.exists():
            log.error("soffice failed (rc=%s): %s %s", proc.returncode, proc.stdout, proc.stderr)
            if killed_by_limit(proc.returncode):
                raise HTTPException(400, TOO_BIG)
            raise HTTPException(400, "Không chuyển được file sang PDF. Nếu file có mật khẩu, hãy bỏ mật khẩu rồi tải lại")
        shutil.move(str(res), out)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _check_pdf(p: Path) -> None:
    with p.open("rb") as f:
        head = f.read(1024)
    if b"%PDF-" not in head:
        raise HTTPException(400, "File PDF không hợp lệ")


BUSY_MSG = "Tệp PDF quá phức tạp hoặc bị lỗi"


async def run_limited(fn, *args, timeout: float | None = None):
    """Run a blocking CPU/memory heavy function in a thread, at most 2 at a time (optional timeout)."""
    async with _slots():
        try:
            if timeout is None:
                return await asyncio.to_thread(fn, *args)
            return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout)
        except MemoryError:
            raise HTTPException(400, TOO_BIG)


async def run_pdf(fn, *args, timeout: float = pdfwork.TIMEOUT):
    """Run a pdfwork worker function in the killable process pool under the same 2-slot limit."""
    async with _slots():
        try:
            return pdfwork.unwrap(await pdfwork.run(fn, *args, timeout=timeout))
        except asyncio.TimeoutError:
            raise HTTPException(400, BUSY_MSG)


async def to_pdf(src: Path, ext: str, out: Path, single_page_sheets: bool = False) -> None:
    if ext == ".pdf":
        _check_pdf(src)
        shutil.move(str(src), out)
    elif ext in IMAGE_EXT:
        await run_limited(_image_to_pdf, src, out)
    elif ext in OFFICE_EXT:
        try:
            await run_limited(_office_to_pdf, src, out, single_page_sheets, timeout=180)
        except asyncio.TimeoutError:
            raise HTTPException(400, "Chuyển đổi sang PDF quá lâu")
    else:
        raise HTTPException(400, f"Không hỗ trợ định dạng {ext or '(không có đuôi)'}")
