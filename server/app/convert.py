import asyncio
import logging
import os
import re
import shutil
import subprocess
import threading
import tempfile
from pathlib import Path

from fastapi import HTTPException, UploadFile
from PIL import Image, ImageOps

from . import config

log = logging.getLogger("pfh.convert")

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}
OFFICE_EXT = {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods", ".odp", ".rtf", ".txt", ".csv"}
MAX_FRAMES = 20  # each frame -> A4@200dpi RGB page (~11.6 MB in memory)
_CONVERT_SLOTS = threading.Semaphore(2)  # bound concurrent Pillow/soffice conversions (memory)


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


def _office_to_pdf(src: Path, out: Path) -> None:
    if not config.SOFFICE:
        raise HTTPException(400, "Server chưa cài LibreOffice nên không in được file Office. Hãy xuất PDF trước.")
    work = Path(tempfile.mkdtemp(prefix="pfh-so-", dir=config.TMP_DIR))
    try:
        env = {**os.environ, "HOME": str(work)}
        try:
            proc = subprocess.run(
                [config.SOFFICE, "--headless", "--norestore", "--convert-to", "pdf", "--outdir", str(work), str(src)],
                capture_output=True, text=True, timeout=180, env=env)
        except subprocess.TimeoutExpired:
            raise HTTPException(400, "Chuyển đổi sang PDF quá lâu")
        res = work / (src.stem + ".pdf")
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


def _limited(fn, src: Path, out: Path) -> None:
    with _CONVERT_SLOTS:
        fn(src, out)


async def to_pdf(src: Path, ext: str, out: Path) -> None:
    if ext == ".pdf":
        _check_pdf(src)
        shutil.move(str(src), out)
    elif ext in IMAGE_EXT:
        await asyncio.to_thread(_limited, _image_to_pdf, src, out)
    elif ext in OFFICE_EXT:
        await asyncio.to_thread(_limited, _office_to_pdf, src, out)
    else:
        raise HTTPException(400, f"Không hỗ trợ định dạng {ext or '(không có đuôi)'}")
