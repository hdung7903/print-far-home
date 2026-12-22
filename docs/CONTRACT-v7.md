# CONTRACT v7 — Print Far Home v2.3

## Printer status
Agent báo vật tư và trạng thái từng máy in; hub lưu, hiển thị và cảnh báo.

### WS agent -> hub
`{"type": "printer_status", "printer": "<id máy in như trong message printers>", "status": {...}}`
```
status = {"state": "idle|printing|stopped|unknown",
          "reasons": ["media-empty","media-jam","media-low","toner-low","toner-empty","marker-supply-low",
                      "marker-supply-empty","door-open","cover-open","offline","paused","error"],
          "markers": [{"name": str, "level": 0..100 | null, "kind": "toner|drum|ink|other", "color": "#rrggbb" | ""}],
          "accepting": bool, "checked_at": <epoch agent>}
```
- Agent: đọc mỗi ~60 s khi đang kết nối và ngay sau mỗi job xong; chỉ gửi khi nội dung đổi (không tính `checked_at`) hoặc mỗi 10 phút.
  Gửi lại toàn bộ sau khi kết nối lại.
- Linux/macOS: IPP `Get-Printer-Attributes` tới CUPS (`CUPS_SERVER` dạng host[:port], mặc định `localhost:631`, đường `/printers/<queue>`), thư viện chuẩn,
  không thêm phụ thuộc: `printer-state`, `printer-state-reasons` (bỏ hậu tố `-error/-warning/-report`), `printer-is-accepting-jobs`,
  `marker-names/levels/colors/types`. Mức âm (không rõ) -> `null`. Không đọc được (CUPS qua socket, lỗi, hết hạn 5 s) -> `state: "unknown"`.
- Windows: `GetPrinter` level 2 `Status`/`Attributes` -> reasons (offline, media-empty, media-jam, door-open, toner-low, toner-empty, error, paused); không có `markers`.

### Hub
- Kiểm tra chặt (`server/app/printerstatus.py`): chỉ nhận máy in agent đã khai trong `printers`, state/reasons/kind theo danh sách trên (mục lạ bị bỏ),
  tối đa 20 reasons và 16 markers, `level` hữu hạn trong 0..100 (ngoài khoảng -> null), tên làm sạch ký tự điều khiển và cắt 60 ký tự, `color` chỉ `#hex` hoặc tên chữ.
  `checked_at` do hub đặt. Lưu ở cột `agents.printer_status_json` ({printer_id: status}).
- Thông báo Telegram (`notify.emit`, kind `printer`, dedupe 15 phút) khi **mới xuất hiện** `media-empty` ("Hết giấy"), `media-jam` ("Kẹt giấy"),
  `door-open`/`cover-open` ("Nắp đang mở"), `offline` ("Máy in ngoại tuyến"), `toner-low` ("Sắp hết mực"), `toner-empty` ("Hết mực"):
  "Print Far Home: máy in X (máy tính): Hết giấy." Subject dùng chung với `monitor.py` nên cùng một sự cố không báo hai lần.
- `GET /api/agents` (admin) và `GET /api/printers`: mỗi máy in có thêm `status` (null khi agent ngoại tuyến hoặc báo cũ hơn 15 phút):
  - admin: `{state, warning, blocking, checked_at, reasons, markers, accepting}`
  - người dùng/khách: chỉ `{state, warning, blocking, checked_at}` (không có chi tiết vật tư; `uri` vẫn chỉ admin).
  - `warning`: câu tiếng Việt cho vấn đề nặng nhất ("Máy in ngoại tuyến" > "Kẹt giấy" > "Hết giấy" > "Nắp đang mở" > "Hết mực" > "Sắp hết mực" > "Sắp hết giấy"), rỗng nếu ổn.
  - `blocking`: true khi offline, kẹt giấy, hết giấy, nắp mở, `state: stopped` hoặc không nhận lệnh.

### Web
- Trang Thiết bị: thanh vật tư (`role="meter"`, mực/trống, <=20% vàng, <=10% đỏ) và các nhãn vấn đề tiếng Việt dưới mỗi máy in.
- Trang In: nếu máy in đang chọn có `status.blocking`, hiện cảnh báo ngay trên nút In (vẫn cho in).
- `web/mock/server.mjs` có sẵn trạng thái mẫu (Sắp hết mực).
