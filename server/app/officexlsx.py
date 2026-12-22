"""Spreadsheet parsing/rewriting with openpyxl. Runs in a separate, memory-limited, killable process
(`python -m app.officexlsx <op> <json args>`), launched by officeprep.run_worker. Deliberately imports nothing
from the rest of the app (no config, no secrets) so it works with a minimal environment.

Safety: cells from CSV are always plain text (never formulas); xlsx is re-saved with data_only=True so the copy
carries cached values, not formulas. A formula cell that has no cached value therefore becomes EMPTY in the
rewritten copy (acceptable: nothing in it can ever be evaluated by LibreOffice, so no WEBSERVICE/DDE/link fetch)."""
import csv
import io
import json
import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("pfh.office")

MAX_CSV_CELLS = 1_000_000
MAX_SHEETS = 64
WIDE_CHARS = 95  # sheet wider than this (default-width columns ~ 8.43 chars each) prints landscape
SCALINGS = ("original", "fit_width", "one_page", "actual")
BAD_XLSX = "Không đọc được file Excel (file hỏng hoặc không hợp lệ)"


class OfficeError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


class CsvTooBig(OfficeError):
    def __init__(self):
        super().__init__(413, "CSV_TOO_BIG")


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
            raise CsvTooBig()
        for c, v in enumerate(row, start=1):
            if v == "":
                continue
            cell = ws.cell(row=r, column=c)
            cell.value = v
            cell.data_type = "s"  # openpyxl guesses "f" for "=..."; force plain text so nothing is ever evaluated
            if r <= 500:
                widths[c] = max(widths.get(c, 0), len(v))
    for c, w in widths.items():
        ws.column_dimensions[openpyxl.utils.get_column_letter(c)].width = max(6, min(w + 2, 60))
    wb.save(out)


def inspect_workbook(path: Path) -> list[dict]:
    """[{name, rows, cols, hidden, empty, cells}] (read-only, lazy). `cells` = declared rows x cols (memory estimate)."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except MemoryError:
        raise
    except Exception as e:
        log.warning("openpyxl load failed: %s", e)
        raise OfficeError(400, BAD_XLSX)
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
            try:
                declared = int(ws.max_row or 0) * int(ws.max_column or 0)
            except Exception:
                declared = 0
            out.append({"name": ws.title, "rows": rows, "cols": cols, "hidden": ws.sheet_state != "visible",
                        "empty": empty, "cells": max(declared, rows * cols)})
        return out
    finally:
        wb.close()


def prepare_xlsx(src: Path, dst: Path, selected: list[str], scaling: str) -> None:
    """Write a copy of the workbook with only `selected` sheets visible and page setup per `scaling` (values only)."""
    import openpyxl
    from openpyxl.worksheet.properties import PageSetupProperties
    if scaling not in SCALINGS:
        raise OfficeError(400, "Kiểu co giãn không hợp lệ")
    try:
        wb = openpyxl.load_workbook(src, keep_vba=False, data_only=True)
    except MemoryError:
        raise
    except Exception as e:
        log.warning("openpyxl load failed: %s", e)
        raise OfficeError(400, BAD_XLSX)
    names = [ws.title for ws in wb.worksheets]
    unknown = [n for n in selected if n not in names]
    if scaling != "original" and (unknown or not selected):
        raise OfficeError(400, "Chọn ít nhất một sheet hợp lệ để in")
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
    if first is None:
        raise OfficeError(400, "Chọn ít nhất một sheet hợp lệ để in")
    wb.active = first
    for ws in wb.worksheets:
        ws.sheet_view.tabSelected = (ws is wb.worksheets[first])
    wb.save(dst)


def _limit_memory() -> None:
    try:
        import resource
        mb = int(os.environ.get("OFFICE_WORKER_MEM_MB", "1536"))
        resource.setrlimit(resource.RLIMIT_AS, (mb << 20, mb << 20))
        fs = int(os.environ.get("OFFICE_WORKER_FSIZE_MB", "512")) << 20
        resource.setrlimit(resource.RLIMIT_FSIZE, (fs, fs))
    except Exception:  # not posix
        pass


def main(argv: list[str]) -> int:
    _limit_memory()
    op, args = argv[1], json.loads(argv[2])
    try:
        if op == "csv":
            csv_to_xlsx(Path(args[0]), Path(args[1]))
            res = None
        elif op == "inspect":
            res = inspect_workbook(Path(args[0]))
        elif op == "prepare":
            prepare_xlsx(Path(args[0]), Path(args[1]), args[2], args[3])
            res = None
        else:
            return 2
        sys.stdout.write(json.dumps({"ok": res}))
    except OfficeError as e:
        sys.stdout.write(json.dumps({"err": [e.status, e.detail]}))
    except MemoryError:
        sys.stdout.write(json.dumps({"err": [413, "MEMORY"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
