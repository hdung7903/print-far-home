"""Upload storage helpers: file cleanup and page preview rendering."""
import contextlib
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from . import config, convert, db, pdfwork

_PNG_ESTIMATE = 512 * 1024
MAX_PREVIEWS = 200  # cached preview PNGs per upload


def pdf_path(upload_id: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}.pdf"


def remove_upload_files(upload_id: str) -> None:
    pdf_path(upload_id).unlink(missing_ok=True)
    for p in [*config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"), *config.UPLOADS_DIR.glob(f"{upload_id}-d*.pdf"),
              *config.UPLOADS_DIR.glob(f"{upload_id}.src.*")]:
        p.unlink(missing_ok=True)


def _upload_bytes(upload_id: str) -> int:
    total = 0
    for p in [pdf_path(upload_id), *config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"),
              *config.UPLOADS_DIR.glob(f"{upload_id}-d*.pdf"), *config.UPLOADS_DIR.glob(f"{upload_id}.src.*")]:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


_in_use: dict[str, int] = {}
_use_lock = threading.Lock()
FRESH_SECONDS = 600
FULL_MSG = "Bộ nhớ tạm đầy, hãy xóa bớt tệp đã tải lên hoặc thử lại sau"


@contextlib.contextmanager
def in_use(upload_id: str):
    """Mark an upload as busy (being built/rendered/inspected) so quota eviction skips it."""
    with _use_lock:
        _in_use[upload_id] = _in_use.get(upload_id, 0) + 1
    try:
        yield
    finally:
        with _use_lock:
            n = _in_use.get(upload_id, 0) - 1
            if n > 0:
                _in_use[upload_id] = n
            else:
                _in_use.pop(upload_id, None)


def is_in_use(upload_id: str) -> bool:
    with _use_lock:
        return _in_use.get(upload_id, 0) > 0


def make_room(new_size: int, protect: str | None = None, strict: bool = True) -> bool:
    """Evict oldest evictable uploads (files + previews) until new_size fits under MAX_UPLOAD_STORAGE_MB.
    Uploads in use, `protect`, and uploads younger than FRESH_SECONDS are never evicted.
    413 if it can never fit; 507 (strict) when nothing more is evictable. Returns whether it fits."""
    cap = config.MAX_UPLOAD_STORAGE_MB * 1024 * 1024
    if new_size > cap:
        if strict:
            raise HTTPException(413, f"File vượt quá dung lượng lưu trữ cho phép ({config.MAX_UPLOAD_STORAGE_MB} MB)")
        return False
    rows = db.q("SELECT id, created_at FROM uploads ORDER BY created_at ASC")
    sizes = {r["id"]: _upload_bytes(r["id"]) for r in rows}
    total = sum(sizes.values()) + new_size
    fresh = time.time() - FRESH_SECONDS
    for r in rows:
        if total <= cap:
            break
        if r["id"] == protect or is_in_use(r["id"]) or r["created_at"] > fresh:
            continue
        remove_upload_files(r["id"])
        db.x("DELETE FROM uploads WHERE id=?", (r["id"],))
        total -= sizes[r["id"]]
    if total > cap:
        if strict:
            raise HTTPException(507, FULL_MSG)
        return False
    return True


def _trim_previews(upload_id: str, keep: Path) -> None:
    files = sorted(config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"), key=lambda p: p.stat().st_mtime)
    for p in files[:max(0, len(files) - MAX_PREVIEWS)]:
        if p != keep:
            p.unlink(missing_ok=True)


async def render_page(upload_id: str, n: int, w: int) -> Path:
    w = pdfwork.snap_width(w)
    dest = config.UPLOADS_DIR / f"{upload_id}-p{n}-w{w}.png"
    if not dest.is_file():
        with in_use(upload_id):
            make_room(_PNG_ESTIMATE, protect=upload_id, strict=False)  # best effort
            await convert.run_pdf(pdfwork.w_render, str(pdf_path(upload_id)), n, w, str(dest))
        _trim_previews(upload_id, dest)
    return dest
