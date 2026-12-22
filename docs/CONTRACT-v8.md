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
- Job `failed` **giữ file** tới khi dọn 7 ngày (`purge_old`) để quản trị thử lại; các trạng thái kết thúc khác vẫn xoá file ngay.

### API (admin)
| | |
|---|---|
| `GET /api/queue` | `{printers:[{agent_id,agent_name,printer_id,name,online,paused,active:[job],queued:[job+position]}]}`; `job={id,filename,person_name,pages_estimate,status,message,created_at,kind}`; `position` 1-based, tính cả job đang ở agent |
| `POST /api/queue/pause` / `resume` `{agent_id,printer_id}` | máy in phải có trong báo cáo của agent (pause: 404 nếu không); resume gửi ngay các job đang chờ theo thứ tự. Audit `queue_pause`/`queue_resume` |
| `POST /api/queue/cancel-all` `{agent_id,printer_id}` | huỷ mọi job `queued` của máy in (không đụng job đang in/chờ duyệt) -> `{canceled:n}`. Audit `queue_cancel_all` |
| `POST /api/queue/jobs/{id}/reorder` `{direction: up|down|top|bottom}` hoặc `{to: n}` | n 1-based, kẹp vào [1, độ dài]; job không `queued` -> 409; thiếu cả hai -> 400. Audit `queue_reorder` |
| `POST /api/queue/jobs/{id}/move` `{agent_id,printer_id}` | chỉ job `queued`; máy in đích phải tồn tại, khác máy hiện tại, agent khác phải đang online (409), file còn (409), `check_capabilities` với options của job (400 "Không chuyển được: ..."). Audit `queue_move` |
| `POST /api/queue/jobs/{id}/retry` | chỉ job `failed`; tạo **bản sao** (id mới, copy file, cùng owner/person/options/pages) ở `queued` rồi dispatch; file đã bị xoá -> 410 "File đã bị xoá sau 7 ngày"; job `test` không cần file. Audit `job_retry` (target = id cũ) |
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
