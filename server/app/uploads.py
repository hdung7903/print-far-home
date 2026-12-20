"""Upload storage helpers: file cleanup and page preview rendering."""
from pathlib import Path

from fastapi import HTTPException

from . import config, convert, db, pdfwork

MAX_PREVIEWS = 200  # cached preview PNGs per upload


def pdf_path(upload_id: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}.pdf"


def remove_upload_files(upload_id: str) -> None:
    pdf_path(upload_id).unlink(missing_ok=True)
    for p in config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"):
        p.unlink(missing_ok=True)


def _upload_bytes(upload_id: str) -> int:
    total = 0
    for p in [pdf_path(upload_id), *config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png")]:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def make_room(new_size: int) -> None:
    """Evict oldest uploads (files + previews) until new_size fits under MAX_UPLOAD_STORAGE_MB; 413 if it never can."""
    cap = config.MAX_UPLOAD_STORAGE_MB * 1024 * 1024
    if new_size > cap:
        raise HTTPException(413, f"File vượt quá dung lượng lưu trữ cho phép ({config.MAX_UPLOAD_STORAGE_MB} MB)")
    rows = db.q("SELECT id FROM uploads ORDER BY created_at ASC")
    sizes = {r["id"]: _upload_bytes(r["id"]) for r in rows}
    total = sum(sizes.values()) + new_size
    for r in rows:
        if total <= cap:
            break
        remove_upload_files(r["id"])
        db.x("DELETE FROM uploads WHERE id=?", (r["id"],))
        total -= sizes[r["id"]]


def _trim_previews(upload_id: str, keep: Path) -> None:
    files = sorted(config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"), key=lambda p: p.stat().st_mtime)
    for p in files[:max(0, len(files) - MAX_PREVIEWS)]:
        if p != keep:
            p.unlink(missing_ok=True)


async def render_page(upload_id: str, n: int, w: int) -> Path:
    w = pdfwork.snap_width(w)
    dest = config.UPLOADS_DIR / f"{upload_id}-p{n}-w{w}.png"
    if not dest.is_file():
        await convert.run_pdf(pdfwork.w_render, str(pdf_path(upload_id)), n, w, str(dest))
        _trim_previews(upload_id, dest)
    return dest
