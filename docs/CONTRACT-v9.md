# CONTRACT v9 — agent 1.2.2

## Cảnh báo driver chung (tuỳ chọn, tương thích ngược)
Mỗi phần tử máy in agent gửi trong `{"type":"printers"}` (và `hello`) có thể kèm thêm:
- `driver_generic: true` — agent thấy driver chung / class driver (Windows: `pDriverName` như "Brother Laser Type1 Class Driver"; Linux: hàng đợi brlaser dùng PPD chung). Không gửi (hoặc `false`) khi driver đúng model.
- `driver_hint: string` (<= 300 ký tự) — một câu tiếng Việt giải thích và hướng dẫn cài driver chính hãng.

Agent cũ không gửi hai trường này: hub coi như không cảnh báo. Hub chỉ trả `driver_generic`/`driver_hint` cho **admin**
(`GET /api/agents`, `GET /api/printers` vai trò admin, `GET /api/dashboard` -> `printers[]`); người dùng thường không thấy.

## Trạng thái job khi agent đang xử lý
`job_status` với `status:"printing"` có thể được gửi lại nhiều lần để **cập nhật `message`** (vd. job trong spooler Windows bị lỗi / hết giấy / offline). Hub cho phép chuyển `printing -> printing` chỉ để làm mới message.
Agent Windows không còn báo `completed` khi SumatraPDF thoát mã 0 nhưng spooler chưa từng thấy job: sau tối đa ~20 giây nó báo `failed` với message "SumatraPDF không gửi được trang nào vào hàng đợi in của Windows — ...". Kết quả "In thử" (`POST /api/printers/test`) là một job `kind:"test"` nên hiện đúng `failed` + message này.

## Log agent Windows
`%LOCALAPPDATA%\pfh-agent\agent.log` (xoay vòng 1 MB x 3); token không bao giờ được ghi. Lỗi trước khi logging khởi động nằm ở `agent-console.log` cùng thư mục.

## Xem nhật ký agent từ web (agent 1.2.2)
- Route (chỉ kênh admin, kênh in công khai trả 404): `GET /api/agents/{id}/logs?lines=300` -> `{ok, path, text, error}`. `lines` bị kẹp 50..1000 (mặc định 300). 404 máy không tồn tại, 409 "Máy tính đang offline", 504 khi agent không trả lời trong ~20 giây. Agent báo version < 1.2.2 (hoặc rỗng / không đọc được) thì hub trả 409 "Agent cũ chưa hỗ trợ xem nhật ký, đợi tự cập nhật" mà không gửi gì. Hub không lưu nhật ký vào DB.
- WS hub -> agent: `{"type":"logs","request_id","lines":300}`. Agent -> hub: `{"type":"logs","request_id","ok":bool,"path":str,"text":str,"error":str}`.
- Agent ghi `agent.log` (xoay vòng 1 MB x 3) trên mọi hệ điều hành (từ 1.2.2; không ghi được thư mục trạng thái thì bỏ qua âm thầm; Linux vẫn ghi stderr cho journald). Agent đọc phần đuôi `agent.log` (+ `agent.<pid>.log` mới nhất nếu có, và `agent.log.1..3` khi file hiện tại ngắn), kèm 50 dòng cuối `agent-console.log(.1)` nếu có nội dung. Đọc trong một thread (mặc định 300 dòng, tối đa 1000; phần console có nhãn). `text` tối đa ~200 KB, decode utf-8 `errors="replace"`, mỗi dòng được lọc lại qua redaction (token agent, `Bearer`/`Basic`, userinfo và query của URL, `token/secret/password/key=...` kể cả có dấu nháy, token bot Telegram, mã ghép nối); hub lọc lại một lần nữa trước khi trả về (`server/app/logredact.py`, bản sao của `agent/pfh_agent/logtail.py`). Một request tại một thời điểm cho mỗi agent (các lời gọi đồng thời dùng chung kết quả); agent ngắt kết nối giữa chừng thì route trả 409 ngay. Không có file: `ok:false` + `error` tiếng Việt.

## Trạng thái vật tư Windows (agent 1.2.4)
Khuôn dạng `printer_status` không đổi; chỉ thêm 2 giá trị `reasons`: `output-full` (khay ra đầy) và `attention` (cần người xử lý). Hub cũ lọc bỏ giá trị lạ (xem `clean()`), nên tương thích ngược.
- Nguồn trên Windows, gộp theo hợp: `GetPrinter` Status; Status các job đang xếp (0x40 -> media-empty, 0x400 và 0x200 -> attention, 0x20 -> offline); WMI `DetectedErrorState`/`ExtendedDetectedErrorState` (3 media-low, 4 media-empty, 5 toner-low, 6 toner-empty, 7 door-open, 8 media-jam, 9 offline, 10 attention, 11 output-full), `ExtendedPrinterStatus`, `PrinterState`; PJL qua USB (`pjl_status`, mặc định bật cho Brother cổng USB). `toner-empty` thay `toner-low`, `media-empty` thay `media-low`; lý do chặn in đặt `state: "stopped"`.
- Cấu hình agent: `status_poll` (giây, mặc định 15 Windows / 60 nơi khác), `pjl_status` (true/false/tự động). Env `PFH_STATUS_POLL`, `PFH_PJL_STATUS`.
- Hub: `GET /api/printers` trả thêm `status.problem` (mã lý do nặng nhất, "" nếu ổn) cho mọi vai trò; web dùng để hiện "Máy in đang hết giấy - job sẽ in khi có giấy".
