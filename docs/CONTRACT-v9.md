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
- Route (chỉ kênh admin, kênh in công khai trả 404): `GET /api/agents/{id}/logs?lines=300` -> `{ok, path, text, error}`. `lines` bị kẹp 50..1000 (mặc định 300). 404 máy không tồn tại, 409 "Máy tính đang offline", 504 khi agent không trả lời trong ~20 giây. Agent báo version < 1.2.2 thì hub trả 409 "Agent cũ chưa hỗ trợ xem nhật ký, đợi tự cập nhật" mà không gửi gì. Hub không lưu nhật ký vào DB.
- WS hub -> agent: `{"type":"logs","request_id","lines":300}`. Agent -> hub: `{"type":"logs","request_id","ok":bool,"path":str,"text":str,"error":str}`.
- Agent đọc phần đuôi `agent.log` trong một thread (mặc định 300 dòng, tối đa 1000; dùng `agent.log.1..3` nếu file hiện tại ngắn), kèm 50 dòng cuối `agent-console.log` (có nhãn) nếu có nội dung. `text` tối đa ~200 KB, decode utf-8 `errors="replace"`, mỗi dòng được lọc lại qua redaction (token agent, `Bearer ...`, `token/secret/password=...`, mã ghép nối `XXXX-XXXX`). Không có file: `ok:false` + `error` tiếng Việt.
