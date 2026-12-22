# CONTRACT v9 — agent 1.2.1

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
