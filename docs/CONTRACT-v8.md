
## Office printing (v2.4)

Goal: Excel / Word / PowerPoint print the way the preview shows. The hub converts once, caches, and re-renders only when options change.

### Upload response

`upload.office` (null for pdf/image/text):

- `{"kind":"document"}` (doc, docx, odt, rtf) and `{"kind":"presentation"}` (ppt, pptx, odp).
- `{"kind":"spreadsheet","sheets":[{"name","rows","cols","hidden","empty"}],"selected":[names],"scaling":"original|fit_width|one_page|actual","has_drawings":bool,"note":""}`
  for xls/xlsx/ods/csv. Default `selected` = visible, non-empty sheets; default `scaling` = `fit_width`, or `original` when `has_drawings`.
  `has_drawings` = the zip has entries under `xl/charts/`, `xl/drawings/` or `xl/media/` (openpyxl would drop them).
  `original` converts the untouched normalised source with LibreOffice (openpyxl is bypassed): all sheets, the file's own page setup; `sheets` is ignored (hash ignores selection).
  If the workbook cannot be analysed the whole file is converted plainly: `sheets` is `[]`, `scaling` is `""` and `note` explains.

### Re-render

`POST /api/uploads/{id}/office` body `{"sheets":[names]|null,"scaling":"original|fit_width|one_page|actual"}` returns `{"upload":{...}}`
(same id; `pages`, `first_page_orientation`, `size`, `office` updated, cached page PNGs dropped, so clients must bust their image cache:
the web appends `&v=` derived from selection + scaling). 400 when no valid sheet is chosen, bad scaling, or the upload has no sheet options.
Derived PDFs are cached as `{id}-d{hash}.pdf`, `hash = sha256([sorted(selected), scaling])[:16]`, at most 6 per upload; the active PDF is a copy at `{id}.pdf`.
All files of an upload (`{id}.pdf`, `{id}.src.xlsx`, `{id}-d*.pdf`, page PNGs) count towards `uploads.make_room` and are removed together.

### Pipeline

1. `officeprep.precheck`: password protected (OOXML wrapped in OLE, ODF `encryption-data`) -> 400 "File Excel/Word/PowerPoint có mật khẩu — không in được";
   zip bomb (uncompressed total over `OFFICE_MAX_UNZIPPED_MB`=100, more than 20000 entries, or an entry over 1 MB compressing beyond 1000:1) -> 400 "File quá lớn để chuyển đổi".
2. Spreadsheet source is normalised to `{id}.src.xlsx` (xlsx copied; csv -> xlsx by openpyxl with delimiter/encoding sniffing, text kept as text, widths 6-60; xls/ods -> xlsx via LibreOffice; if that fails, plain conversion with `note`).
3. `prepare_xlsx` (openpyxl, never executes macros): unselected sheets get `sheet_state=hidden`; per selected sheet `fit_width` = fitToWidth 1 / fitToHeight 0, `one_page` = 1x1, `actual` = scale 100 without fit-to-page;
   orientation per sheet is landscape when the summed column widths exceed ~95 characters. Print areas are untouched. Caveat: openpyxl drops native charts, which can disappear from the printout.
4. LibreOffice headless converts the prepared copy. Each run: own `-env:UserInstallation` profile whose `registrymodifications.xcu` sets macro security level 3, disables macro execution and never updates links;
   at most 2 soffice at once (`SOFFICE_CONCURRENCY`), killed as a process group after `SOFFICE_TIMEOUT` s (default 120) -> 400 "File quá lớn hoặc quá phức tạp để chuyển đổi (quá thời gian chờ)".
5. Word and PowerPoint are converted once at upload; the preview and the printed pages come from that same PDF. "Slide mỗi trang" is the existing `pages_per_sheet` (1/2/4/6) option applied by `pdfprep.build`.

The legacy upload form field `single_page_sheets=true` still selects LibreOffice's SinglePageSheets export (no sheet options); the web no longer sends it.
