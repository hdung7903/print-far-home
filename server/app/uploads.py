"""Upload storage helpers: file cleanup and page preview rendering."""
import threading
from pathlib import Path

from . import config, convert

_pdfium_lock = threading.Lock()  # pdfium is not thread-safe


def pdf_path(upload_id: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}.pdf"


def remove_upload_files(upload_id: str) -> None:
    pdf_path(upload_id).unlink(missing_ok=True)
    for p in config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"):
        p.unlink(missing_ok=True)


def _render(src: Path, n: int, w: int, dest: Path) -> None:
    import pypdfium2 as pdfium
    with _pdfium_lock:
        doc = pdfium.PdfDocument(str(src))
        try:
            page = doc[n - 1]
            img = page.render(scale=w / max(page.get_width(), 1.0)).to_pil().convert("RGB")
        finally:
            doc.close()
    tmp = dest.with_suffix(".tmp")
    img.save(tmp, "PNG")
    tmp.replace(dest)


async def render_page(upload_id: str, n: int, w: int) -> Path:
    dest = config.UPLOADS_DIR / f"{upload_id}-p{n}-w{w}.png"
    if not dest.is_file():
        await convert.run_limited(_render, pdf_path(upload_id), n, w, dest)
    return dest
