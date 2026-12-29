"""Heavy PDF work (inspect / build / render) in separate spawn-ed processes so a crafted PDF that
hangs can be killed on timeout. Worker functions are top-level and picklable (Windows spawn safe).
PFH_INPROCESS_PDF=1 runs them in threads instead (tests only)."""
import asyncio
import io
import os
import threading
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from fastapi import HTTPException

from . import pdfprep

TIMEOUT = 60.0
MAX_PIXELS = 20_000_000
MAX_ASPECT = 50.0
SIZES = (160, 240, 320, 480, 800, 1200)
COMPLEX_MSG = "Tệp PDF quá phức tạp hoặc bị lỗi"

_pool: ProcessPoolExecutor | None = None
_lock = threading.Lock()
_pdfium_lock = threading.Lock()  # pdfium is not thread-safe (matters only for PFH_INPROCESS_PDF)


def snap_width(w: int) -> int:
    return next((s for s in SIZES if s >= w), SIZES[-1])


# ---- worker side (runs in child process) ----
def _guard(fn, *args):
    """Return ('ok', value) or ('http', status, detail) so HTTP errors cross the process boundary cleanly."""
    try:
        return ("ok", fn(*args))
    except HTTPException as e:
        return ("http", e.status_code, e.detail)


def w_inspect(path: str):
    return _guard(pdfprep.inspect, Path(path))


def w_sanitize(path: str):
    """Remove active content from the stored PDF in place, then inspect it -> (pages, orientation)."""
    return _guard(pdfprep.sanitize_file, Path(path))


def w_build(src: str, out: str, opts: dict):
    return _guard(pdfprep.build, Path(src), Path(out), opts)


def placeholder_png(w: int = 320) -> bytes:
    from PIL import Image, ImageDraw
    h = int(w * 1.4)
    im = Image.new("RGB", (w, h), "#f3f4f6")
    ImageDraw.Draw(im).text((10, h // 2), "Không xem trước được trang này", fill="#6b7280")
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def render_size(pw: float, ph: float, w: int) -> tuple[float, bool]:
    """(scale, ok). ok False -> absurd aspect, use placeholder. Bitmap never exceeds MAX_PIXELS."""
    if pw <= 0 or ph <= 0 or max(pw / ph, ph / pw) > MAX_ASPECT:
        return 0.0, False
    scale = w / pw
    if (pw * scale) * (ph * scale) > MAX_PIXELS:
        scale = (MAX_PIXELS / (pw * ph)) ** 0.5
    scale = max(scale, 1.0 / min(pw, ph))  # at least 1 px on the short side
    return scale, True


def w_render(src: str, n: int, w: int, dest: str):
    return _guard(_render, src, n, w, dest)


def _render(src: str, n: int, w: int, dest: str) -> None:
    import pypdfium2 as pdfium
    img = None
    with _pdfium_lock:
        doc = pdfium.PdfDocument(src)
        try:
            page = doc[n - 1]
            pw, ph = float(page.get_width()), float(page.get_height())  # includes /Rotate
            scale, ok = render_size(pw, ph, w)
            if ok:
                img = page.render(scale=scale).to_pil().convert("RGB")
        finally:
            doc.close()
    d = Path(dest)
    tmp = d.with_suffix(".tmp")
    if img is None:
        tmp.write_bytes(placeholder_png())
    else:
        img.save(tmp, "PNG")
    tmp.replace(d)


# ---- parent side ----
def _get_pool() -> ProcessPoolExecutor:
    global _pool
    with _lock:
        if _pool is None:
            import multiprocessing
            _pool = ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn"))
        return _pool


def kill_pool() -> None:
    """Terminate workers (a hung PDF) and drop the pool; the next call creates a fresh one."""
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is None:
        return
    for p in list((getattr(pool, "_processes", None) or {}).values()):
        try:
            p.kill()
        except Exception:
            pass
    pool.shutdown(wait=False, cancel_futures=True)


async def run(fn, *args, timeout: float = TIMEOUT):
    """Run top-level fn in the process pool. TimeoutError after `timeout` (workers killed)."""
    if os.environ.get("PFH_INPROCESS_PDF") == "1":
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), timeout)
    loop = asyncio.get_running_loop()
    for attempt in (0, 1):
        fut = loop.run_in_executor(_get_pool(), fn, *args)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            kill_pool()
            raise
        except BrokenProcessPool:
            kill_pool()  # another job's timeout killed our worker: retry once on a fresh pool
            if attempt:
                raise


def unwrap(res):
    if res[0] == "http":
        raise HTTPException(res[1], res[2])
    return res[1]
