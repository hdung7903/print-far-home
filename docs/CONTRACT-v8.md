# CONTRACT v8 — Print Far Home v2.4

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
- Chính sách (`/api/settings/policy`): `allow_scan` (người có tên, mặc định `true`), `guest_allow_scan` (khách, mặc định `false`); admin luôn được quét. Không được phép -> 403 và `allowed:false`.
- Lưu trữ: `DATA_DIR/scans/<id>.pdf|.jpg` (+ `<id>-preview.png`), bảng `scans`; giữ 24 giờ (`config.SCAN_TTL`), `purge_old` xoá hàng + file + file mồ côi. Audit: `scan_start`, `scan_done`, `scan_delete`.

### Web
Trang "Quét" (`#/scan`, mục nav "Quét" chỉ hiện khi được phép và có máy quét): chọn máy quét, nguồn giấy, màu, độ phân giải, PDF/JPEG; nút Quét lớn; trạng thái đang quét (đếm giây, Hủy); thẻ kết quả với xem trước, Tải về, Chia sẻ (Web Share API kèm file),
In bản này, Xóa; danh sách bản quét gần đây. Cài đặt -> Chính sách có hai công tắc quét. `web/mock/server.mjs` có máy quét giả (ADF luôn báo khay trống để thử trạng thái lỗi).

### Kiểm thử
`server/tests/test_v8_scan.py` (validate máy quét, option, luồng đầy đủ qua WS + upload, chỉ agent được gán mới tải lên, cỡ file, owner scoping, chính sách khách, rate limit, timeout, purge),
`agent/tests/test_scanner.py` (parse `scanimage -L/-A` fixture Brother/airscan, ánh xạ option, Pillow, kill nhóm tiến trình khi quá giờ bằng `scanimage` giả, giao thức client).
