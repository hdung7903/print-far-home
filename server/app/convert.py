import asyncio
import logging
import os
import re
import shutil
import subprocess
import weakref
import tempfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageOps

from . import config, pdfwork
from .safe_env import safe_env

log = logging.getLogger("pfh.convert")

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}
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
        with Image.open(src) as im:
            n = min(getattr(im, "n_frames", 1), MAX_FRAMES)
            for i in range(n):
                im.seek(i)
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


def _soffice(src: Path, work: Path, fmt: str) -> subprocess.CompletedProcess:
    env = safe_env({"HOME": str(work), "USERPROFILE": str(work)})
    profile = (work / "profile").as_uri()
    return subprocess.run(
        [config.SOFFICE, "--headless", "--norestore", f"-env:UserInstallation={profile}", "--convert-to", fmt,
         "--outdir", str(work), str(src)],
        capture_output=True, text=True, timeout=170, env=env)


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
        except subprocess.TimeoutExpired:
            raise HTTPException(400, "Chuyển đổi sang PDF quá lâu")
        if proc.returncode != 0 or not res.exists():
            log.error("soffice failed: %s %s", proc.stdout, proc.stderr)
            raise HTTPException(400, "Không chuyển được file sang PDF")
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
        if timeout is None:
            return await asyncio.to_thread(fn, *args)
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout)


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
