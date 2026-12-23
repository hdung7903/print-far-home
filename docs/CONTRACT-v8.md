# CONTRACT v8 — Print Far Home v2.4

## Queue management
Quản trị điều khiển hàng chờ in từng máy in và xem lịch sử. Mọi endpoint dưới đây **chỉ admin** (`ADMIN_ONLY`: `queue(/|$)`, `jobs/history(.csv)?$`
-> 404 trên kênh in) và ghi `audit`. Logic ở `server/app/jobqueue.py` (không import hub), route ở `server/app/routes_queue.py`.

### Mô hình
- Hàng chờ của hub = job `status='queued'` theo `(agent_id, printer_id)`. Job đã `sent/downloading/printing` thuộc về agent (không sắp xếp được).
- **Thứ tự**: cột `jobs.queue_pos` (REAL, mặc định 0). Khoá thứ tự `ORDER = CASE WHEN queue_pos>0 THEN queue_pos ELSE created_at END, created_at, id`.
  Sắp xếp lại đánh số 1..n cho cả hàng chờ của máy in đó; job mới (queue_pos=0 -> khoá = created_at, rất lớn) luôn vào cuối. Chuyển máy đặt `queue_pos=now` (cuối hàng đích).
- **Tạm dừng**: bảng `printer_pause(agent_id, printer_id, paused_at)`. `hub.dispatch` bỏ qua job `queued` của máy đang tạm dừng (job vẫn `queued`; job đã gửi/đang in
  không bị ảnh hưởng, kể cả resume khi agent kết nối lại). `deliver_pending` và `deliver_printer` gửi theo `ORDER`. Xoá agent xoá cờ tạm dừng.
  Chỉ tạm dừng ở hub: **không** gửi `queue_control`/`cupsdisable` cho agent (an toàn hơn, không cần đổi agent, và máy in vẫn dùng được từ máy tính đó).
  Vì job chỉ nằm ở hub khi agent ngoại tuyến hoặc máy in đang tạm dừng, nên muốn sắp xếp thực sự thì tạm dừng trước (UI nhắc).
- Job `failed` **giữ file** tới khi dọn **24 giờ** (`purge_old`) để quản trị thử lại; các trạng thái kết thúc khác vẫn xoá file ngay.

### API (admin)
| | |
|---|---|
| `GET /api/queue` | `{printers:[{agent_id,agent_name,printer_id,name,online,paused,active:[job],queued:[job+position]}]}`; `job={id,filename,person_name,pages_estimate,status,message,created_at,kind}`; `position` 1-based, tính cả job đang ở agent |
| `POST /api/queue/pause` / `resume` `{agent_id,printer_id}` | máy in phải có trong báo cáo của agent (pause: 404 nếu không); resume gửi ngay các job đang chờ theo thứ tự. Audit `queue_pause`/`queue_resume` |
| `POST /api/queue/cancel-all` `{agent_id,printer_id}` | huỷ mọi job `queued` của máy in (không đụng job đang in/chờ duyệt) -> `{canceled:n}`. Audit `queue_cancel_all` |
| `POST /api/queue/jobs/{id}/reorder` `{direction: up|down|top|bottom}` hoặc `{to: n}` | n 1-based, kẹp vào [1, độ dài]; job không `queued` -> 409; thiếu cả hai -> 400. Audit `queue_reorder` |
| `POST /api/queue/jobs/{id}/move` `{agent_id,printer_id}` | chỉ job `queued`; máy in đích phải tồn tại, khác máy hiện tại, agent khác phải đang online (409), file còn (409), `check_capabilities` với options của job (400 "Không chuyển được: ..."). Audit `queue_move` |
| `POST /api/queue/jobs/{id}/retry` | chỉ job `failed`; tạo **bản sao** (id mới, copy file, cùng owner/person/options/pages) ở `queued` rồi dispatch; file đã bị xoá -> 410 "File đã bị xoá sau 24 giờ"; job `test` không cần file. Audit `job_retry` (target = id cũ) |
| `GET /api/jobs/history` | lọc `person` (tên hiển thị, khớp đúng), `printer` (printer_id), `agent_id`, `status` (nhiều giá trị cách nhau dấu phẩy), `date_from`/`date_to` (YYYY-MM-DD giờ Việt Nam, `date_to` gồm cả ngày đó), `q` (tên file chứa, `% _ \` là ký tự thường, không phân biệt hoa/thường với ASCII); `page`, `page_size` (1..200, mặc định 50) -> `{items,total,page,page_size,pages}`; sai tham số -> 400 |
| `GET /api/jobs/history.csv` | cùng bộ lọc, tối đa 50 000 dòng, mới nhất trước; UTF-8 **có BOM**, xuống dòng CRLF; tiêu đề tiếng Việt `Thời gian, Người in, Tên file, Máy tính, Máy in, Trạng thái, Số trang, Bản sao, Màu, Hai mặt, Khổ giấy, Ghi chú`; ô chuỗi bắt đầu bằng `= + - @` (hoặc tab/CR) được thêm `'` phía trước. Audit `history_export` |
| `GET /api/dashboard?month=YYYY-MM` | thêm `monthly:{month, people:[{name,jobs,pages,color_pages,mono_pages}]}` (tháng theo giờ VN, mặc định tháng hiện tại; bỏ job huỷ/lỗi/chờ duyệt; "màu" = `options.color=="color"`, còn lại tính đen trắng) |

### Người dùng
- `GET /api/jobs` (và `POST /api/jobs`): job `queued` của **chính chủ** (admin: mọi job) có thêm `queue_position` (1-based: job đang ở agent trước, rồi thứ tự hàng chờ) và `printer_paused`.
  Người khác không thấy vị trí của job không phải của mình; người dùng không gọi được `/api/queue` (404).
- `GET /api/printers` và `GET /api/agents`: mỗi máy in có `paused: bool` (mọi vai trò).
- Hủy: dùng `DELETE /api/jobs/{id}` có sẵn.

### Web
- Admin: mục "Hàng chờ" (`#/queue`, `QueuePage`): mỗi máy in một thẻ, nút Tạm dừng/Tiếp tục, "Hủy cả hàng chờ" (xác nhận), hàng chờ đánh số với nút Lên/Xuống (không kéo-thả,
  `aria-label` đầy đủ), Chuyển máy (sheet chọn máy in), Hủy. "Lịch sử" có tab "Tìm và xuất" (`HistoryView`: lọc, phân trang, Xuất CSV, Thử lại cho job lỗi). Tổng quan có bảng "Theo người, tháng này".
- Người dùng: trang In hiện "Tạm dừng" cạnh máy in và cảnh báo trên nút In; Lịch sử/Trạng thái job hiện "Đang chờ: thứ N".
- `web/mock/server.mjs` có đủ endpoint và dữ liệu mẫu.

### Kiểm thử
`server/tests/test_v8_queue.py`: dispatch tôn trọng tạm dừng và thứ tự, các trường hợp biên của reorder, cancel-all, retry có/không file, move (agent offline, thiếu quyền năng, file mất),
lọc/phân trang lịch sử, escape/BOM/CSRF-formula của CSV, thống kê tháng, vị trí chỉ của chủ job, 404 trên kênh in, audit.
## Scanning
Quét từ máy in đa năng Brother (USB) trên máy tính nhà, nhận PDF/JPEG trên điện thoại. Agent: `agent/pfh_agent/scanner.py`; hub: `server/app/scans.py`, `routes_scan.py`.

### Agent
- **Linux/macOS**: SANE qua CLI `scanimage` (driver Brother brscan4 hoặc sane-airscan; gói `sane-utils`). `scanimage -L` liệt kê (`device \`id' is a <mô tả>`), `scanimage -d <id> -A` đọc `--resolution`, `--mode`, `--source`
  (liệt kê hoặc dải `75..1200dpi`) và ánh xạ về giá trị chuẩn: mode `Color|Gray|Lineart` (vd "24bit Color", "True Gray", "Black & White"), source `Flatbed|ADF` (ưu tiên khay một mặt),
  độ phân giải thuộc {75,100,150,200,300,400,600,1200}. eSCL/AirScan tự cài đặt qua mạng: ngoài phạm vi.
- **Windows**: chưa hỗ trợ (`scanner.unsupported_reason()` -> "Chưa hỗ trợ quét trên Windows"); không báo máy quét nào.
- Chạy `scanimage` không qua shell, tham số dạng mảng, id máy quét chỉ lấy từ danh sách agent tự dò (không dùng chuỗi hub gửi trực tiếp). Mỗi lệnh có nhóm tiến trình riêng và bị `SIGKILL` cả nhóm khi quá 150 s, khi hủy, hoặc khi dữ liệu thô > 400 MB.
  Flatbed: PNG ra stdout. ADF: `--batch=…/page%03d.png --batch-count=50` (kết thúc "out of documents" là bình thường nếu đã có trang). Ảnh -> Pillow -> PDF (nhiều trang) hoặc JPEG (một trang; nhiều trang chọn JPEG -> lỗi "cần chọn PDF").
  Kết quả tối đa 50 MB. Lỗi SANE thường gặp được dịch sang tiếng Việt. Phụ thuộc mới: `pillow>=10,<13`.
- Dò máy quét khi kết nối và mỗi 60 s (không dò khi đang quét); báo khi đổi hoặc mỗi 5 phút. Một lần quét cho mỗi máy quét; yêu cầu thứ hai -> `failed "Máy quét đang bận"`.

### WS
- agent -> hub: `{"type":"scanners","scanners":[{id,name,sources[],resolutions[],modes[]}]}` (cũng được nhận kèm trong `hello` và `printers` qua khoá `scanners`).
  Hub kiểm tra chặt (`scans.clean_scanners`): tối đa 8 máy, id <= 200 ký tự, tên <= 100 ký tự không ký tự điều khiển, các giá trị ngoài danh sách bị bỏ, máy không có độ phân giải/chế độ hợp lệ bị loại. Lưu ở `agents.scanners_json`.
- hub -> agent: `{"type":"scan","scan_id","scanner","options":{resolution,mode,source,format}}` và `{"type":"scan_cancel","scan_id"}`.
- agent -> hub: `{"type":"scan_status","scan_id","state":"scanning|done|failed","error"}`. Hub chỉ nhận cho scan gán cho đúng agent đó; `error` cắt 200 ký tự.
  `done` mà chưa có file -> `failed "Không nhận được ảnh quét từ máy tính"`.

### HTTP
- Agent: `POST /api/agent/scans/{scan_id}` (Bearer token agent, thân thô, `Content-Type` phải đúng định dạng đã yêu cầu `application/pdf` hoặc `image/jpeg`). 404 nếu scan không tồn tại / không gán cho agent / không còn chờ;
  415 sai Content-Type; 413 quá 50 MB (chặn cả ở `UploadGuard` theo Content-Length và khi stream); 400 rỗng hoặc sai magic bytes (`%PDF-`, `FFD8FF`). Thành công -> scan chuyển `done` ngay (xác nhận `scan_status done` đến sau là idempotent) và báo Web Push cho chủ.
- Người dùng (kênh print và admin; không thuộc `ADMIN_ONLY`; POST/DELETE qua `UploadGuard` nên có CSRF):
  `GET /api/scanners` -> `{allowed, scanners:[{agent_id,agent_name,online,id,name,sources,resolutions,modes}]}`;
  `POST /api/scans {agent_id, scanner, options?}` -> `{scan}` (mặc định 300 dpi, Color, nguồn đầu tiên, pdf; option sai -> 400; agent ngoại tuyến -> 409; máy bận -> 409 "Máy quét đang bận"; vượt 6 lần/phút mỗi owner (khách chung một nhóm) -> 429; tối đa 30 bản lưu mỗi owner);
  `GET /api/scans` (24 giờ gần nhất), `GET /api/scans/{id}`, `GET /api/scans/{id}/file` (`Content-Disposition: attachment`, `Cache-Control: no-store`), `GET /api/scans/{id}/preview` (JPEG, hoặc PNG trang 1 của PDF),
  `POST /api/scans/{id}/print` (sao chép vào pipeline upload thường -> `{upload}`, rồi `#/print?upload=<id>`), `DELETE /api/scans/{id}` (nếu đang quét thì gửi `scan_cancel`).
  Mọi endpoint theo **owner**, kể cả admin chỉ thấy bản quét của chính mình; owner khác -> 404.
- `scan` object: `{id, agent_id, scanner, scanner_name, state: pending|scanning|done|failed, error, options, format, mime, size, created_at, updated_at, ready}`.
- Hết hạn: yêu cầu `pending/scanning` quá 3 phút -> `failed "Quá thời gian quét (3 phút), hãy thử lại"` (kiểm tra khi gọi API và trong `purge_old`).
- Chính sách (`/api/settings/policy`): `allow_scan` (người có tên, mặc định `false`: admin phải cho phép rõ ràng), `guest_allow_scan` (khách, mặc định `false`); admin luôn được quét. Không được phép -> 403 và `allowed:false`.
- Lưu trữ: `DATA_DIR/scans/<id>.pdf|.jpg` (+ `<id>-preview.png`), bảng `scans`; giữ 24 giờ (`config.SCAN_TTL`), `purge_old` xoá hàng + file + file mồ côi. Audit: `scan_start`, `scan_done`, `scan_delete`.

### Web
Trang "Quét" (`#/scan`, mục nav "Quét" chỉ hiện khi được phép và có máy quét): chọn máy quét, nguồn giấy, màu, độ phân giải, PDF/JPEG; nút Quét lớn; trạng thái đang quét (đếm giây, Hủy); thẻ kết quả với xem trước, Tải về, Chia sẻ (Web Share API kèm file),
In bản này, Xóa; danh sách bản quét gần đây. Cài đặt -> Chính sách có hai công tắc quét. `web/mock/server.mjs` có máy quét giả (ADF luôn báo khay trống để thử trạng thái lỗi).

### Kiểm thử
`server/tests/test_v8_scan.py` (validate máy quét, option, luồng đầy đủ qua WS + upload, chỉ agent được gán mới tải lên, cỡ file, owner scoping, chính sách khách, rate limit, timeout, purge),
`agent/tests/test_scanner.py` (parse `scanimage -L/-A` fixture Brother/airscan, ánh xạ option, Pillow, kill nhóm tiến trình khi quá giờ bằng `scanimage` giả, giao thức client).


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
4. LibreOffice headless converts the prepared copy. Each run: own `-env:UserInstallation` profile whose `registrymodifications.xcu` sets macro security level 3, disables macro execution and never updates links (Writer `Content/Update/Link`=0 = never, Calc `Content/Update/Link`=1 = never; `BlockUntrustedRefererLinks`=true; dead HTTP(S) proxy);
   at most 2 soffice at once (`SOFFICE_CONCURRENCY`), killed as a process group after `SOFFICE_TIMEOUT` s (default 120) -> 400 "File quá lớn hoặc quá phức tạp để chuyển đổi (quá thời gian chờ)".
5. Word and PowerPoint are converted once at upload; the preview and the printed pages come from that same PDF. "Slide mỗi trang" is the existing `pages_per_sheet` (1/2/4/6) option applied by `pdfprep.build`.

The legacy upload form field `single_page_sheets=true` still selects LibreOffice's SinglePageSheets export (no sheet options); the web no longer sends it.

## Office hardening (v2.4.x)
- CSV -> xlsx: mọi ô là văn bản (không bao giờ là công thức). xlsx được ghi lại với `data_only=True`: công thức không có giá trị lưu sẵn trở thành ô trống.
- Quan hệ ngoài (`TargetMode="External"`, trừ hyperlink) bị xóa khỏi docx/xlsx/pptx trước khi chuyển đổi.
- soffice: không mạng nếu `unshare -rn` hoặc `bwrap --unshare-net` chạy được (phát hiện một lần lúc khởi động, nếu không thì cảnh báo log), proxy chết trong profile, `RLIMIT_AS` = `SOFFICE_MAX_MEM_MB` (mặc định 2048).
- Ảnh -> PDF (`app/imagework.py`, `python -m app.imagework`): tiến trình riêng, cùng `net_isolation()` / `limit_prefix()` như soffice; `RLIMIT_AS` = `IMAGE_MAX_MEM_MB` (mặc định 3072), `RLIMIT_FSIZE` = `IMAGE_MAX_FSIZE_MB` (mặc định 256), timeout `IMAGE_TIMEOUT` (mặc định 60 giây, giết cả nhóm tiến trình). Kết quả là một dòng JSON cuối stdout; chỉ coi là thành công khi `ok` và file PDF tồn tại, không rỗng. macOS/Windows: không có giới hạn bộ nhớ, chỉ có timeout.
- openpyxl (CSV, kiểm tra sheet, chuẩn bị xlsx) chạy trong tiến trình riêng, `RLIMIT_AS` 1536 MB (`OFFICE_WORKER_MEM_MB`), timeout 120 giây. Sheet chọn > 1.000.000 ô (hoặc CSV > 1.000.000 ô): bỏ qua openpyxl, in nguyên bản.
