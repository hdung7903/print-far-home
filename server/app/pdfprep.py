"""PDF inspection and hub-side pre-processing (CONTRACT-v2 section 4)."""
import re
from pathlib import Path

from fastapi import HTTPException
from pypdf import PageObject, PdfReader, PdfWriter, Transformation

MEDIA_PT = {"A4": (595.276, 841.89), "A5": (419.528, 595.276), "A6": (297.638, 419.528), "B5": (498.898, 708.661),
            "Letter": (612.0, 792.0), "Legal": (612.0, 1008.0), "Executive": (522.0, 756.0)}
GRIDS = {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3), 16: (4, 4)}  # (cols, rows) for a LANDSCAPE sheet; transposed for portrait
MARGIN = 14.0
RANGE_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")


def _bad() -> HTTPException:
    return HTTPException(400, "File PDF không hợp lệ")


def open_pdf(path: Path) -> PdfReader:
    try:
        r = PdfReader(str(path))
        if r.is_encrypted and not r.decrypt(""):
            raise HTTPException(400, "File PDF có mật khẩu, không in được")
        if len(r.pages) < 1:
            raise _bad()
        return r
    except HTTPException:
        raise
    except Exception:
        raise _bad()


def _dims(page) -> tuple[float, float]:
    w, h = float(page.mediabox.width), float(page.mediabox.height)
    if (page.get("/Rotate") or 0) % 180 == 90:
        w, h = h, w
    return w, h


def inspect(path: Path) -> tuple[int, str]:
    r = open_pdf(path)
    try:
        w, h = _dims(r.pages[0])
    except Exception:
        raise _bad()
    return len(r.pages), "landscape" if w > h else "portrait"


def select_pages(total: int, page_ranges: str, page_set: str, reverse: bool) -> list[int]:
    """0-based indices of source pages to print, in print order."""
    if page_ranges:
        if not RANGE_RE.match(page_ranges):
            raise HTTPException(400, "Khoảng trang không hợp lệ (ví dụ: 1-3,5)")
        idx: list[int] = []
        for part in page_ranges.split(","):
            a, _, b = part.partition("-")
            lo, hi = int(a), int(b or a)
            if lo < 1 or hi < lo:
                raise HTTPException(400, "Khoảng trang không hợp lệ (ví dụ: 1-3,5)")
            if hi > total:
                raise HTTPException(400, f"Khoảng trang vượt quá số trang ({total})")
            idx.extend(range(lo - 1, hi))
    else:
        idx = list(range(total))
    if page_set == "odd":
        idx = [i for i in idx if (i + 1) % 2 == 1]
    elif page_set == "even":
        idx = [i for i in idx if (i + 1) % 2 == 0]
    if not idx:
        raise HTTPException(400, "Không có trang nào để in với lựa chọn này")
    if reverse:
        idx.reverse()
    return idx


def preprocessed_for(opts: dict) -> list[str]:
    """Option names the hub already applied (agents must skip them)."""
    out = ["page_ranges", "page_set", "reverse", "pages_per_sheet"]
    if opts.get("scaling") == "custom":
        out.append("scaling")
    # build() rotates/lays out content for a forced orientation (n-up sheet, or custom-scaled page): agent must not rotate again
    if opts.get("orientation", "auto") != "auto" and (opts.get("pages_per_sheet", 1) > 1 or opts.get("scaling") == "custom"):
        out.append("orientation")
    return out


def _fit(src, dx: float, dy: float, dw: float, dh: float, scale: float | None = None, rotate: bool = False):
    """Transformation placing src (centered) in box (dx,dy,dw,dh); scale=None -> fit inside the box."""
    llx, lly = float(src.mediabox.left), float(src.mediabox.bottom)
    sw, sh = float(src.mediabox.width), float(src.mediabox.height)
    t = Transformation().translate(-llx, -lly)
    if rotate:
        t = t.rotate(90).translate(sh, 0)
        sw, sh = sh, sw
    s = scale if scale is not None else min(dw / sw, dh / sh)
    return t.scale(s, s).translate(dx + (dw - sw * s) / 2, dy + (dh - sh * s) / 2)


def _grid(n: int, sheet_landscape: bool) -> tuple[int, int]:
    c, r = GRIDS[n]
    return (c, r) if sheet_landscape else (r, c)


def _sheet_dims(media: str, landscape: bool) -> tuple[float, float]:
    w, h = MEDIA_PT[media]
    return (h, w) if landscape else (w, h)


def _choose_landscape(n: int, media: str, orientation: str, pw: float, ph: float) -> bool:
    if orientation != "auto":
        return orientation == "landscape"
    best, best_land = -1.0, ph < pw
    for land in ((pw > ph), (pw <= ph)):  # page's own orientation first, wins ties
        sw, sh = _sheet_dims(media, land)
        c, r = _grid(n, land)
        s = min(((sw - 2 * MARGIN) / c) / pw, ((sh - 2 * MARGIN) / r) / ph)
        if s > best + 1e-9:
            best, best_land = s, land
    return best_land


def build(src_path: Path, out_path: Path, opts: dict) -> int:
    """Apply page selection / n-up / custom scaling. Returns resulting page count (per copy)."""
    reader = open_pdf(src_path)
    idx = select_pages(len(reader.pages), opts["page_ranges"], opts["page_set"], opts["reverse"])
    pps, media = opts["pages_per_sheet"], opts["media"]
    custom = opts["scaling"] == "custom"
    w = PdfWriter()
    try:
        holder = PdfWriter(clone_from=reader)  # pypdf >= 7 only edits pages attached to a writer
        pages = []
        for i in idx:
            p = holder.pages[i]
            if p.get("/Rotate"):
                p.transfer_rotation_to_content()
            pages.append(p)
        if pps > 1:
            pw, ph = _dims(pages[0])
            landscape = _choose_landscape(pps, media, opts["orientation"], pw, ph)
            sw, sh = _sheet_dims(media, landscape)
            cols, rows = _grid(pps, landscape)
            cw, ch = (sw - 2 * MARGIN) / cols, (sh - 2 * MARGIN) / rows
            pct = opts["scale_percent"] / 100 if custom else None
            for k in range(0, len(pages), pps):
                sheet = w.add_blank_page(sw, sh)
                for j, src in enumerate(pages[k:k + pps]):
                    col, row = j % cols, j // cols
                    x, y = MARGIN + col * cw, sh - MARGIN - (row + 1) * ch
                    s = min(cw / float(src.mediabox.width), ch / float(src.mediabox.height))
                    sheet.merge_transformed_page(src, _fit(src, x, y, cw, ch, s * pct if pct else None))
        elif custom:
            pct = opts["scale_percent"] / 100
            for src in pages:
                pw, ph = _dims(src)
                page_land = pw > ph
                land = page_land if opts["orientation"] == "auto" else opts["orientation"] == "landscape"
                sw, sh = _sheet_dims(media, land)
                sheet = w.add_blank_page(sw, sh)
                sheet.merge_transformed_page(src, _fit(src, 0, 0, sw, sh, pct, rotate=(page_land != land)))
        else:
            for src in pages:
                w.add_page(src)
        with out_path.open("wb") as f:
            w.write(f)
        return len(w.pages)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(400, "Không xử lý được file PDF (có thể file bị hỏng)")
