"""Office printing (CONTRACT-v8): safety checks, spreadsheet preparation (sheet choice, scaling), cached derived PDFs."""
import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from fastapi import HTTPException

from . import config, convert
from .safe_env import safe_env

log = logging.getLogger("pfh.office")

CALC_EXT = {".xls", ".xlsx", ".ods", ".csv"}
PRES_EXT = {".ppt", ".pptx", ".odp"}
ZIP_EXT = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
SCALINGS = ("original", "fit_width", "one_page", "actual")
MAX_UNZIPPED = int(os.environ.get("OFFICE_MAX_UNZIPPED_MB", "100")) * 1024 * 1024
MAX_ENTRIES = 20000
MAX_RATIO = 1000  # per entry, applied only to entries over 1 MB
MAX_CELLS = 500_000  # rows x cols of selected sheets above which the openpyxl path is refused
WORKER_MEM_MB = int(os.environ.get("OFFICE_WORKER_MEM_MB", "1536"))
MAX_SHEET_XML = 20 * 1024 * 1024  # one xl/worksheets/*.xml above this (uncompressed) never goes through openpyxl
MAX_EMBEDDED = 20 * 1024 * 1024  # one embedded package / OLE object above this is refused
EMBED_PREFIXES = ("xl/embeddings/", "word/embeddings/", "ppt/embeddings/")
MAX_DERIVED = 6  # cached derived PDFs per upload
TOO_BIG = convert.TOO_BIG
BAD_XLSX = "Không đọc được file Excel (file hỏng hoặc không hợp lệ)"
KIND_NAME = {".xls": "Excel", ".xlsx": "Excel", ".ods": "Excel", ".csv": "Excel", ".doc": "Word", ".docx": "Word",
             ".odt": "Word", ".ppt": "PowerPoint", ".pptx": "PowerPoint", ".odp": "PowerPoint"}


def kind_of(ext: str) -> str:
    return "spreadsheet" if ext in CALC_EXT else "presentation" if ext in PRES_EXT else "document"


def _locked(ext: str) -> HTTPException:
    return HTTPException(400, f"File {KIND_NAME.get(ext, 'Office')} có mật khẩu — không in được")


ZIP_MAGIC = b"PK\x03\x04"
BIN_EXT = {".doc", ".xls", ".ppt"}  # OLE binary formats
TEXTY_RE = re.compile(rb"^(?:\xef\xbb\xbf)?\s*(?:<\?xml|<html|<!doctype|<!--|<[a-z])", re.I)
BAD_FILE = "File không hợp lệ hoặc bị hỏng"


def sniff(path: Path) -> str:
    """Real container of the file, whatever its extension (LibreOffice sniffs content too): zip, ole, rtf, xml or other."""
    with path.open("rb") as f:
        head = f.read(512)
    if head.startswith(ZIP_MAGIC):
        return "zip"
    if head.startswith(OLE_MAGIC):
        return "ole"
    if head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{\\rtf"):
        return "rtf"
    if TEXTY_RE.match(head) or head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return "xml"
    return "other"


def zip_flavour(path: Path) -> str:
    """'odf' or 'ooxml' for a zip, from the mimetype entry / [Content_Types].xml."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            if "mimetype" in names and z.read("mimetype")[:64].startswith(b"application/vnd.oasis.opendocument"):
                return "odf"
            if "[Content_Types].xml" in names:
                return "ooxml"
            if "META-INF/manifest.xml" in names:
                return "odf"
    except (zipfile.BadZipFile, OSError, KeyError):
        pass
    return "ooxml"


def precheck(path: Path, ext: str) -> None:
    """Reject password-protected files, zip bombs and files whose real format differs from the extension in a way that
    would bypass our checks, before anything parses the file."""
    kind = sniff(path)
    if ext in ZIP_EXT:
        if kind == "ole":  # OOXML wrapped in an OLE container = encrypted
            raise _locked(ext)
        if kind != "zip":
            raise HTTPException(400, BAD_FILE)
    elif ext in BIN_EXT or ext == ".rtf":
        if kind == "xml":  # LibreOffice would import it as flat XML/HTML and follow its links
            raise HTTPException(400, "File có đuôi " + ext + " nhưng nội dung là XML/HTML. Hãy mở rồi lưu lại thành "
                                + {".doc": ".docx", ".xls": ".xlsx", ".ppt": ".pptx", ".rtf": ".docx"}[ext] + " hoặc xuất PDF")
    if kind != "zip":
        return
    if not zipfile.is_zipfile(path):
        raise HTTPException(400, BAD_FILE)
    flavour = zip_flavour(path)
    try:
        with zipfile.ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > MAX_ENTRIES:
                raise HTTPException(400, TOO_BIG)
            total = 0
            for i in infos:
                total += i.file_size
                low = i.filename.lower()
                if i.file_size > MAX_EMBEDDED and (low.startswith(EMBED_PREFIXES) or low.endswith(".bin")):
                    raise HTTPException(400, TOO_BIG)
                if i.file_size > (1 << 20) and i.file_size > MAX_RATIO * max(1, i.compress_size):
                    raise HTTPException(400, TOO_BIG)
            if total > MAX_UNZIPPED:
                raise HTTPException(400, TOO_BIG)
            if flavour == "odf":
                try:
                    if b"encryption-data" in z.read("META-INF/manifest.xml"):
                        raise _locked(ext)
                except KeyError:
                    pass
    except zipfile.BadZipFile:
        raise HTTPException(400, BAD_FILE)


REL_RE = re.compile(rb"<(?:\w+:)?Relationship\b[^>]*?/?>", re.S)
ODF_EXT = (".odt", ".ods", ".odp")
ODF_PARTS = ("content.xml", "styles.xml", "meta.xml", "settings.xml")
# ODF elements that load another resource through xlink:href (hyperlinks <text:a>/<draw:a> are left alone: never followed)
ODF_LOADERS = ("draw:image", "text:section-source", "draw:object", "draw:object-ole", "draw:plugin", "draw:applet",
               "table:table-source", "table:cell-range-source", "text:bibliography-source", "chart:plot-area",
               "draw:floating-frame", "text:alphabetical-index-auto-mark-file", "form:button", "form:image")
ODF_TAG_RE = re.compile(rb"<(" + b"|".join(re.escape(t.encode()) for t in ODF_LOADERS) + rb")\b[^>]*>", re.S)
ODF_HREF_RE = re.compile(rb'(\s(?:xlink:href|xlink:role)\s*=\s*)(["\'])(.*?)\2', re.S)
ODF_INTERNAL_RE = re.compile(rb"^(?:\./)?(?:Pictures/|Object [^/]*|ObjectReplacements/|Thumbnails/|#)")
RTF_FIELD_RE = re.compile(rb"(\\fldinst\b[^}]*?)\b(INCLUDEPICTURE|INCLUDETEXT|IMPORT|LINK|DDEAUTO|DDE|AUTOTEXT|INCLUDE)\b", re.I | re.S)
RTF_OBJLINK_RE = re.compile(rb"\\(objautlink|objlink|objupdate|linkself)\b[ ]?")


def _odf_clean(data: bytes) -> bytes:
    def tag(m):
        def href(h):
            return h.group(0) if ODF_INTERNAL_RE.match(h.group(3)) else h.group(1) + h.group(2) + b"" + h.group(2)
        return ODF_HREF_RE.sub(href, m.group(0))
    return ODF_TAG_RE.sub(tag, data)


def _rtf_clean(data: bytes) -> bytes:
    prev = None
    while prev != data:  # a field can hold several keywords
        prev = data
        data = RTF_FIELD_RE.sub(lambda m: m.group(1) + b"BLOCKED", data)
    return RTF_OBJLINK_RE.sub(b"", data)


TARGET_RE = re.compile(rb'(\sTarget\s*=\s*)(["\']).*?\2', re.S)
TMODE_RE = re.compile(rb'\sTargetMode\s*=\s*(["\'])External\1', re.S)
SVG_HREF_RE = re.compile(rb'(\s(?:xlink:)?href\s*=\s*)(["\'])(.*?)\2', re.S | re.I)
SVG_URL_RE = re.compile(rb"url\(\s*(?![\"']?\s*(?:#|data:))[^)]*\)", re.I)
SVG_IMPORT_RE = re.compile(rb"@import[^;{}]*;?", re.I)
EMPTY_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'
MEDIA_DIRS = ("word/media/", "ppt/media/", "xl/media/", "pictures/", "media/")


def _svg_clean(data: bytes) -> bytes:
    """Neutralise an SVG so it can not make LibreOffice read local files or the network: every href/xlink:href that is not
    data: or a #fragment is emptied, CSS url()/@import to anything else is dropped; DOCTYPE/entities or odd encodings
    replace the whole image by an empty one."""
    head = data[:4096].lower()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"<!entity" in head or b"<!doctype" in head or b"\x00" in data[:64]:
        return EMPTY_SVG
    def href(m):
        v = m.group(3).strip()
        return m.group(0) if v.startswith((b"#", b"data:")) and b"&" not in v[:6] else m.group(1) + m.group(2) + m.group(2)
    data = SVG_HREF_RE.sub(href, data)
    data = SVG_URL_RE.sub(b"none", data)
    return SVG_IMPORT_RE.sub(b"", data)


SVG_HEAD_RE = re.compile(rb"<svg[\s>/]")


def _is_svg_entry(low: str, head: bytes) -> bool:
    """By content, not by name/folder (LibreOffice sniffs graphics): `head` is the first bytes of the entry, already
    gunzipped when the entry is gzip. An .svg/.svgz name is enough on its own."""
    if low.endswith((".svg", ".svgz")):
        return True
    return SVG_HEAD_RE.search(head.lower()) is not None


def _entry_head(zin, info, n: int = 4096) -> tuple[bytes, bool]:
    """First bytes of an entry and whether it is gzip (then the head is of the decompressed stream)."""
    with zin.open(info) as fi:
        head = fi.read(n)
    if head[:2] != b"\x1f\x8b":
        return head, False
    import gzip
    import io
    try:
        with zin.open(info) as fi, gzip.GzipFile(fileobj=fi) as gz:
            return gz.read(n), True
    except (OSError, EOFError):
        return b"", True


def _clean_svg_entry(data: bytes, gz: bool) -> bytes:
    if gz:
        import gzip
        try:
            raw = gzip.decompress(data)
        except Exception:
            return gzip.compress(EMPTY_SVG)
        return gzip.compress(_svg_clean(raw))
    return _svg_clean(data)


def strip_external_links(path: Path, ext: str) -> None:
    """Drop everything LibreOffice would fetch while importing, by the real content type (not the extension): OOXML
    TargetMode="External" relationships except hyperlinks (linked images, OLE links, external workbooks, templates) are
    pointed at an inert internal target (never deleted: parts such as externalLinkN.xml still reference their r:id);
    ODF xlink:href of images/sections/objects/table sources outside the package are blanked; SVG images inside packages
    lose every external href; RTF INCLUDEPICTURE/INCLUDETEXT/LINK fields are neutralised. Rewrites in place."""
    kind = sniff(path)
    if kind == "rtf":
        try:
            data = path.read_bytes()
            new = _rtf_clean(data)
            if new != data:
                path.write_bytes(new)
        except OSError as e:
            log.warning("strip rtf failed: %s", e)
        return
    if kind != "zip":
        return
    odf = zip_flavour(path) == "odf"
    def fix(m):
        t = m.group(0)
        if b"External" in t and b"/hyperlink" not in t and TMODE_RE.search(t):
            t = TMODE_RE.sub(b"", t)
            return TARGET_RE.sub(lambda g: g.group(1) + g.group(2) + b"#" + g.group(2), t, count=1)
        return t
    tmp = path.with_suffix(path.suffix + ".strip")
    changed = False
    try:
        with zipfile.ZipFile(path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                clean = None
                low = info.filename.lower()
                if info.filename.endswith(".rels") and not odf:
                    clean = lambda d: REL_RE.sub(fix, d)
                elif odf and info.filename in ODF_PARTS and info.file_size <= MAX_UNZIPPED:
                    clean = _odf_clean
                elif info.file_size <= MAX_UNZIPPED and not info.is_dir():
                    head, gz = _entry_head(zin, info)
                    if _is_svg_entry(low, head) or (gz and not head):
                        clean = lambda d, gz=gz or low.endswith(".svgz"): _clean_svg_entry(d, gz)
                if clean:
                    data = zin.read(info)
                    new = clean(data)
                    changed |= new != data
                    zi = zipfile.ZipInfo(info.filename, info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                    zout.writestr(zi, new)
                else:
                    zi = zipfile.ZipInfo(info.filename, info.date_time)
                    zi.compress_type = info.compress_type
                    zi.external_attr = info.external_attr
                    with zin.open(info) as fi, zout.open(zi, "w") as fo:
                        shutil.copyfileobj(fi, fo, 1 << 20)
        if changed:
            tmp.replace(path)
    except (zipfile.BadZipFile, OSError) as e:
        log.warning("strip_external_links failed: %s", e)
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- spreadsheets

def run_worker(op: str, *args, timeout: float = 120.0):
    """Run an openpyxl job (officexlsx) in a separate process with RLIMIT_AS and a hard timeout. Returns its result."""
    cmd = [sys.executable, "-m", "app.officexlsx", op, json.dumps([str(a) if isinstance(a, Path) else a for a in args])]
    env = safe_env({"PYTHONPATH": str(Path(__file__).resolve().parent.parent), "OFFICE_WORKER_MEM_MB": str(WORKER_MEM_MB)})
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, cwd=str(Path(__file__).resolve().parent.parent),
                           start_new_session=(os.name == "posix"))
    except subprocess.TimeoutExpired:
        raise HTTPException(400, "File quá lớn hoặc quá phức tạp để chuyển đổi (quá thời gian chờ)")
    try:
        res = json.loads(p.stdout)
    except ValueError:
        log.warning("office worker %s died (rc=%s): %s", op, p.returncode, p.stderr[-500:])
        raise HTTPException(400, TOO_BIG)  # killed by RLIMIT_AS / crashed
    if "err" in res:
        status, detail = res["err"]
        if detail == "MEMORY":
            raise HTTPException(400, TOO_BIG)
        if detail == "CSV_TOO_BIG":
            raise CsvTooBig()
        raise HTTPException(status, detail)
    return res["ok"]


class CsvTooBig(Exception):
    pass


def csv_to_xlsx(src: Path, out: Path) -> None:
    """CSV -> xlsx with every cell stored as plain text (never a formula), in the worker process."""
    run_worker("csv", src, out)


def to_xlsx_source(src: Path, ext: str, dst: Path) -> bool:
    """Make dst (xlsx) from any spreadsheet. False -> could not (caller falls back to plain conversion)."""
    try:
        if ext == ".xlsx":
            shutil.copyfile(src, dst)
        elif ext == ".csv":
            csv_to_xlsx(src, dst)
        else:
            convert.soffice_convert(src, "xlsx", dst)
            strip_external_links(dst, ".xlsx")  # LibreOffice may have written external workbook links
        return True
    except CsvTooBig:
        log.warning("csv too large for the xlsx path, converting as is")
        return False
    except HTTPException as e:
        if e.detail in (TOO_BIG,) or "mật khẩu" in str(e.detail):
            raise
        log.warning("to xlsx failed (%s): %s", ext, e.detail)
        return False


def inspect_raw(path: Path) -> list[dict]:
    return run_worker("inspect", path)


def inspect_workbook(path: Path) -> list[dict]:
    """[{name, rows, cols, hidden, empty}] (worker process, read-only, lazy)."""
    return [{k: v for k, v in s.items() if k != "cells"} for s in inspect_raw(path)]


def default_selection(sheets: list[dict]) -> list[str]:
    sel = [s["name"] for s in sheets if not s["hidden"] and not s["empty"]]
    return sel or [s["name"] for s in sheets if not s["hidden"]][:1] or [sheets[0]["name"]]


def sheet_xml_too_big(path: Path) -> bool:
    """True when any xl/worksheets/*.xml is over MAX_SHEET_XML uncompressed (checked from the zip directory only)."""
    try:
        with zipfile.ZipFile(path) as z:
            return any(i.file_size > MAX_SHEET_XML for i in z.infolist() if i.filename.startswith("xl/worksheets/"))
    except (zipfile.BadZipFile, OSError):
        return False


def has_drawings(path: Path) -> bool:
    with zipfile.ZipFile(path) as z:
        return any(n.startswith(("xl/charts/", "xl/drawings/", "xl/media/")) for n in z.namelist())


def prepare_xlsx(src: Path, dst: Path, selected: list[str], scaling: str) -> None:
    """Copy of the workbook with only `selected` sheets visible, page setup per `scaling`, values only (no formulas;
    a formula without a cached value becomes empty). Runs in the memory-limited worker process."""
    if scaling not in SCALINGS:
        raise HTTPException(400, "Kiểu co giãn không hợp lệ")
    run_worker("prepare", src, dst, selected, scaling)


def options_hash(selected: list[str], scaling: str) -> str:
    return hashlib.sha256(json.dumps([[] if scaling == "original" else sorted(selected), scaling], ensure_ascii=False).encode()).hexdigest()[:16]


def src_path(upload_id: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}.src.xlsx"


def derived_path(upload_id: str, h: str) -> Path:
    return config.UPLOADS_DIR / f"{upload_id}-d{h}.pdf"


BIG_MSG = "Sheet quá lớn để chỉnh co giãn, hãy chọn \"Giữ nguyên\""


def _too_big(sheets: list[dict], selected: list[str]) -> bool:
    return sum(s["cells"] for s in sheets if s["name"] in selected) > MAX_CELLS


def _render_derived(upload_id: str, selected: list[str], scaling: str, dest: Path, checked: bool = False) -> None:
    if scaling != "original" and not checked and sheet_xml_too_big(src_path(upload_id)):
        raise HTTPException(400, BIG_MSG)
    if scaling != "original" and not checked and _too_big(inspect_raw(src_path(upload_id)), selected):
        raise HTTPException(400, BIG_MSG)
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
    if sheet_xml_too_big(dst):
        dst.unlink(missing_ok=True)
        log.warning("sheet xml over %d bytes, skipping openpyxl", MAX_SHEET_XML)
        return {"kind": "spreadsheet", "sheets": [], "selected": [], "scaling": "",
                "note": "Bảng rất lớn nên in nguyên bản, không chỉnh co giãn được"}
    try:
        raw = inspect_raw(dst)
        sheets = [{k: v for k, v in x.items() if k != "cells"} for x in raw]
        if not sheets:
            raise HTTPException(400, "File Excel không có sheet nào")
        selected = default_selection(sheets)
        drawings = has_drawings(dst)
        big = _too_big(raw, selected)
        scaling = "original" if (drawings or big) else "fit_width"
        d = derived_path(upload_id, options_hash(selected, scaling))
        _render_derived(upload_id, selected, scaling, d, checked=True)
        shutil.copyfile(d, out)
    except HTTPException as e:
        dst.unlink(missing_ok=True)
        if e.detail == BAD_XLSX:  # openpyxl can not read it: plain LibreOffice conversion of the stripped file
            log.warning("openpyxl failed on stripped workbook, plain conversion")
            return None
        raise
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    return {"kind": "spreadsheet", "sheets": sheets, "selected": selected, "scaling": scaling, "has_drawings": drawings,
            "note": "Bảng rất lớn nên in nguyên bản, không chỉnh co giãn được" if big else ""}


def _ingest_sync(src: Path, ext: str, out: Path, upload_id: str, spp: bool) -> dict | None:
    precheck(src, ext)
    strip_external_links(src, ext)
    if ext in CALC_EXT and not spp:
        meta = _ingest_calc(src, ext, out, upload_id)
        if meta and meta.get("sheets") == [] and meta.get("note", "").startswith("Bảng rất lớn"):
            convert._office_to_pdf(src, out, False)
            return meta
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
