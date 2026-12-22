"""Office printing (CONTRACT-v8): safety checks, spreadsheet preparation (sheet choice, scaling), cached derived PDFs."""
import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from fastapi import HTTPException

from . import config, convert

log = logging.getLogger("pfh.office")

CALC_EXT = {".xls", ".xlsx", ".ods", ".csv"}
PRES_EXT = {".ppt", ".pptx", ".odp"}
ZIP_EXT = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
SCALINGS = ("original", "fit_width", "one_page", "actual")
MAX_UNZIPPED = int(os.environ.get("OFFICE_MAX_UNZIPPED_MB", "100")) * 1024 * 1024
MAX_ENTRIES = 20000
MAX_RATIO = 1000  # per entry, applied only to entries over 1 MB
MAX_CSV_CELLS = 2_000_000
MAX_SHEETS = 64
MAX_DERIVED = 6  # cached derived PDFs per upload
WIDE_CHARS = 95  # sheet wider than this (default-width columns ~ 8.43 chars each) prints landscape
TOO_BIG = "File quá lớn để chuyển đổi"
KIND_NAME = {".xls": "Excel", ".xlsx": "Excel", ".ods": "Excel", ".csv": "Excel", ".doc": "Word", ".docx": "Word",
             ".odt": "Word", ".ppt": "PowerPoint", ".pptx": "PowerPoint", ".odp": "PowerPoint"}


def kind_of(ext: str) -> str:
    return "spreadsheet" if ext in CALC_EXT else "presentation" if ext in PRES_EXT else "document"


def _locked(ext: str) -> HTTPException:
    return HTTPException(400, f"File {KIND_NAME.get(ext, 'Office')} có mật khẩu — không in được")


def precheck(path: Path, ext: str) -> None:
    """Reject password-protected files and zip bombs before anything parses the file."""
    with path.open("rb") as f:
        head = f.read(8)
    if ext in ZIP_EXT:
        if head.startswith(OLE_MAGIC):  # OOXML wrapped in an OLE container = encrypted
            raise _locked(ext)
        if not zipfile.is_zipfile(path):
            raise HTTPException(400, "File không hợp lệ hoặc bị hỏng")
        try:
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                if len(infos) > MAX_ENTRIES:
                    raise HTTPException(400, TOO_BIG)
                total = 0
                for i in infos:
                    total += i.file_size
                    if i.file_size > (1 << 20) and i.file_size > MAX_RATIO * max(1, i.compress_size):
                        raise HTTPException(400, TOO_BIG)
                if total > MAX_UNZIPPED:
                    raise HTTPException(400, TOO_BIG)
                if ext in (".odt", ".ods", ".odp"):
                    try:
                        if b"encryption-data" in z.read("META-INF/manifest.xml"):
                            raise _locked(ext)
                    except KeyError:
                        pass
        except zipfile.BadZipFile:
            raise HTTPException(400, "File không hợp lệ hoặc bị hỏng")


# ---------------------------------------------------------------- spreadsheets

def csv_to_xlsx(src: Path, out: Path) -> None:
    import openpyxl
    raw = src.read_bytes()
    for enc in ("utf-8-sig", "cp1258", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("latin-1")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    wb = openpyxl.Workbook(write_only=False)
    ws = wb.active
    ws.title = Path(src.name).stem[:31] or "Sheet1"
    widths: dict[int, int] = {}
    cells = 0
    for r, row in enumerate(csv.reader(io.StringIO(text, newline=""), dialect), start=1):
        cells += len(row)
        if cells > MAX_CSV_CELLS:
            raise HTTPException(400, TOO_BIG)
        for c, v in enumerate(row, start=1):
            if v == "":
                continue
            ws.cell(row=r, column=c, value=v)
            if r <= 500:
                widths[c] = max(widths.get(c, 0), len(v))
    for c, w in widths.items():
        ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width = max(6, min(w + 2, 60))
    wb.save(out)


def to_xlsx_source(src: Path, ext: str, dst: Path) -> bool:
    """Make dst (xlsx) from any spreadsheet. False -> could not (caller falls back to plain conversion)."""
    try:
        if ext == ".xlsx":
            shutil.copyfile(src, dst)
        elif ext == ".csv":
            csv_to_xlsx(src, dst)
        else:
            convert.soffice_convert(src, "xlsx", dst)
        return True
    except HTTPException as e:
        if e.detail in (TOO_BIG,) or "mật khẩu" in str(e.detail):
            raise
        log.warning("to xlsx failed (%s): %s", ext, e.detail)
        return False


def inspect_workbook(path: Path) -> list[dict]:
    """[{name, rows, cols, hidden, empty}] (read-only, lazy)."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    except Exception as e:
        log.warning("openpyxl load failed: %s", e)
        raise HTTPException(400, "Không đọc được file Excel (file hỏng hoặc không hợp lệ)")
    try:
        out = []
        for ws in wb.worksheets[:MAX_SHEETS]:
            rows = cols = 0
            empty = True
            try:
                for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
                    if any(v not in (None, "") for v in row):
                        empty = False
                        rows = i
                        cols = max(cols, max((j for j, v in enumerate(row, start=1) if v not in (None, "")), default=0))
                    if i >= 20000:
                        break
            except Exception:
                empty = False
            out.append({"name": ws.title, "rows": rows, "cols": cols, "hidden": ws.sheet_state != "visible", "empty": empty})
        # chartsheets are not in worksheets: nothing to list
        return out
    finally:
        wb.close()


def default_selection(sheets: list[dict]) -> list[str]:
    sel = [s["name"] for s in sheets if not s["hidden"] and not s["empty"]]
    return sel or [s["name"] for s in sheets if not s["hidden"]][:1] or [sheets[0]["name"]]


def has_drawings(path: Path) -> bool:
    with zipfile.ZipFile(path) as z:
        return any(n.startswith(("xl/charts/", "xl/drawings/", "xl/media/")) for n in z.namelist())


def prepare_xlsx(src: Path, dst: Path, selected: list[str], scaling: str) -> None:
    """Write a copy of the workbook with only `selected` sheets visible and page setup per `scaling`."""
    import openpyxl
    from openpyxl.worksheet.properties import PageSetupProperties
    if scaling not in SCALINGS:
        raise HTTPException(400, "Kiểu co giãn không hợp lệ")
    try:
        wb = openpyxl.load_workbook(src, keep_vba=False)
    except Exception as e:
        log.warning("openpyxl load failed: %s", e)
        raise HTTPException(400, "Không đọc được file Excel (file hỏng hoặc không hợp lệ)")
    names = [ws.title for ws in wb.worksheets]
    unknown = [n for n in selected if n not in names]
    if scaling != "original" and (unknown or not selected):
        raise HTTPException(400, "Chọn ít nhất một sheet hợp lệ để in")
    first = None
    for idx, ws in enumerate(wb.worksheets):
        if ws.title not in selected:
            ws.sheet_state = "hidden"
            continue
        ws.sheet_state = "visible"
        if first is None:
            first = idx
        ps = ws.page_setup
        if scaling == "actual":
            ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=False)
            ps.scale = 100
        else:
            ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
            ps.fitToWidth = 1
            ps.fitToHeight = 1 if scaling == "one_page" else 0
        width = sum((ws.column_dimensions[k].width if k in ws.column_dimensions and ws.column_dimensions[k].width else 8.43)
                    for k in (openpyxl.utils.get_column_letter(i) for i in range(1, min(ws.max_column, 200) + 1)))
        ps.orientation = "landscape" if width > WIDE_CHARS else "portrait"
    wb.active = first
    for ws in wb.worksheets:
        ws.sheet_view.tabSelected = (ws is wb.worksheets[first])
    wb.save(dst)


def options_hash(selected: list[str], scaling: str) -> str:
    return hashlib.sha256(json.dumps([[] if scaling == "original" else sorted(selected), scaling], ensure_ascii=False).encode()).hexdigest()[:16]


def src_path(upload_id: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}.src.xlsx"


def derived_path(upload_id: str, h: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}-d{h}.pdf"


def _render_derived(upload_id: str, selected: list[str], scaling: str, dest: Path) -> None:
    if scaling == "original":
        convert.soffice_convert(src_path(upload_id), "pdf", dest)
        return
    work = Path(tempfile.mkdtemp(prefix="pfh-prep-", dir=config.TMP_DIR))
    try:
        prepared = work / "doc.xlsx"
        prepare_xlsx(src_path(upload_id), prepared, selected, scaling)
        convert.soffice_convert(prepared, "pdf", dest)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _trim_derived(upload_id: str, keep: Path) -> None:
    files = sorted(config.UPLOADS_DIR.glob(f"{upload_id}-d*.pdf"), key=lambda p: p.stat().st_mtime)
    for p in files[:max(0, len(files) - MAX_DERIVED)]:
        if p != keep:
            p.unlink(missing_ok=True)


def _ingest_calc(src: Path, ext: str, out: Path, upload_id: str) -> dict | None:
    dst = src_path(upload_id)
    if not to_xlsx_source(src, ext, dst):
        dst.unlink(missing_ok=True)
        return None
    try:
        sheets = inspect_workbook(dst)
        if not sheets:
            raise HTTPException(400, "File Excel không có sheet nào")
        selected = default_selection(sheets)
        drawings = has_drawings(dst)
        scaling = "original" if drawings else "fit_width"
        d = derived_path(upload_id, options_hash(selected, scaling))
        _render_derived(upload_id, selected, scaling, d)
        shutil.copyfile(d, out)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    return {"kind": "spreadsheet", "sheets": sheets, "selected": selected, "scaling": scaling, "has_drawings": drawings,
            "note": ""}


def _ingest_sync(src: Path, ext: str, out: Path, upload_id: str, spp: bool) -> dict | None:
    precheck(src, ext)
    if ext in CALC_EXT and not spp:
        meta = _ingest_calc(src, ext, out, upload_id)
        if meta:
            return meta
        convert._office_to_pdf(src, out, False)
        return {"kind": "spreadsheet", "sheets": [], "selected": [], "scaling": "",
                "note": "Không đọc được danh sách sheet, in toàn bộ file"}
    convert._office_to_pdf(src, out, spp)
    return {"kind": kind_of(ext)}


async def ingest(src: Path, ext: str, out: Path, upload_id: str, spp: bool = False) -> dict | None:
    """Convert an Office upload to its first PDF; returns the `office` metadata stored with the upload."""
    return await convert.run_limited(_ingest_sync, src, ext, out, upload_id, spp)


def _rerender_sync(upload_id: str, selected: list[str], scaling: str) -> Path:
    h = options_hash(selected, scaling)
    dest = derived_path(upload_id, h)
    if not dest.is_file():
        tmp = dest.with_suffix(".tmp.pdf")
        try:
            _render_derived(upload_id, selected, scaling, tmp)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        _trim_derived(upload_id, dest)
    else:
        os.utime(dest)
    return dest


async def rerender(upload_id: str, selected: list[str], scaling: str) -> Path:
    return await convert.run_limited(_rerender_sync, upload_id, selected, scaling)
