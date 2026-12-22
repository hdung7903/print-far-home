# CONTRACT v7 — Print Far Home v2.3

## Web Push
Thông báo đẩy (iOS 16.4+ PWA đã thêm vào Màn hình chính, Android Chrome, trình duyệt desktop).
- **Thư viện**: tự cài VAPID (RFC 8292) + mã hoá aes128gcm (RFC 8291) bằng `cryptography` + `httpx` (`server/app/webpush.py`), không dùng `pywebpush`
  (kéo thêm requests/py-vapid/http-ece và mặc định theo redirect; phần cần thiết chỉ ~100 dòng, test giải mã vòng đầy đủ).
- **Khoá VAPID**: tạo một lần, lưu `DATA_DIR/vapid_private.pem` (0600); hoặc đặt `VAPID_PRIVATE_KEY` (PEM P-256 hoặc 32 byte base64url). `VAPID_SUBJECT` tùy chọn nhận `mailto:` hoặc `https:` và được ưu tiên; nếu bỏ trống thì `sub` = `PUBLIC_URL` (nếu https) hoặc `mailto:admin@localhost`. iOS push cần `PUBLIC_URL` https hoặc `VAPID_SUBJECT` https. Đổi khoá thì mọi đăng ký cũ hết tác dụng (404/410 → bị xoá).
- **API** (cả hai kênh, cần đăng nhập, theo owner của phiên; không thuộc `ADMIN_ONLY`; POST/DELETE qua `UploadGuard` nên có kiểm tra CSRF):
  `GET /api/push/key` → `{public_key}`; `POST /api/push/subscribe {subscription}` (PushSubscription JSON; tối đa 5 thiết bị/owner, quá → 409;
  đăng ký lại cùng endpoint thì cập nhật); `DELETE /api/push/subscribe {endpoint}` (chỉ xoá của chính owner, không có → 404). Toàn hệ thống tối đa 500 đăng ký. Endpoint chỉ được chuyển owner nếu `p256dh` và `auth` giữ nguyên.
- **Chống SSRF**: endpoint phải là `https://` cổng 443, không userinfo, host khớp `*.push.apple.com`, `fcm.googleapis.com`, `*.notify.windows.com`,
  `updates.push.services.mozilla.com`; kiểm tra lại lúc gửi. Gửi không theo redirect, timeout 10 s, `trust_env=False`.
  Khoá `p256dh` phải là điểm P-256 hợp lệ (65 byte), `auth` 16 byte.
- **Lưu trữ**: bảng `push_subs(endpoint PK, p256dh, auth, owner, role, pw_fp, created_at)`. 404/410 từ dịch vụ push → xoá đăng ký.
- **Sự kiện** (payload tối thiểu `{title, body, url, tag}`, tên file qua `notify.safe_name`; gửi nền bằng pool 3 luồng, không chặn request):
  chủ job nhận khi `completed`, `failed`, được duyệt, bị từ chối (hook ở `hub.set_status` / `hub.reject`, kể cả job hết hạn);
  mọi thiết bị quản trị nhận các sự kiện của `notify.emit` (chờ duyệt, máy in lỗi/hoạt động lại, agent ngoại tuyến, job lỗi, xin ghép nối) —
  dùng chung bộ lọc trùng 15 phút với Telegram và không cần cấu hình Telegram. Job lỗi của chính admin chỉ báo qua đường admin (không gửi hai lần).
- **Thu hồi**: tắt/xoá người, "thu hồi phiên" của người (`people.revoke_access`), đổi/tắt mật khẩu chia sẻ hoặc `revoke-users` (đăng ký của khách),
  đổi `APP_PASSWORD` (đăng ký admin, qua `pw_fp` trong `purge_sessions`) đều xoá đăng ký; người bị tắt cũng bị bỏ qua khi gửi.
- **Web**: `sw.js` xử lý `push` (icon, chỉ mở URL cùng origin) và `notificationclick` (focus tab đang mở hoặc mở cửa sổ mới), giữ nguyên share-target.
  Công tắc "Thông báo" (`PushToggle`) ở trang Thêm vào iPhone và Cài đặt → "Thông báo trên thiết bị": chỉ xin quyền khi người dùng bấm; iOS chưa ở
  chế độ standalone thì hiện hướng dẫn "Thêm vào Màn hình chính" thay cho nút; quyền bị từ chối hiện hướng dẫn mở lại trong Cài đặt thiết bị.
- **Kiểm thử**: `server/tests/test_v7_push.py` (khoá 0600, giải mã payload + chữ ký VAPID, allowlist/https/giới hạn, owner scoping, kênh print, CSRF,
  job xong/lỗi/duyệt/từ chối, dọn 404/410, thu hồi khi tắt người/đổi mật khẩu chia sẻ, cảnh báo admin không cần Telegram).

## Printer status
Agent báo vật tư và trạng thái từng máy in; hub lưu, hiển thị và cảnh báo.

### WS agent -> hub
`{"type": "printer_status", "printer": "<id máy in như trong message printers>", "status": {...}}`
```
status = {"state": "idle|printing|stopped|unknown",
          "reasons": ["media-empty","media-jam","media-low","toner-low","toner-empty","marker-supply-low",
                      "marker-supply-empty","door-open","cover-open","offline","paused","error",
                      "output-full","attention"],   // 2 reason cuối từ agent 1.2.4; hub cũ bỏ qua
          "markers": [{"name": str, "level": 0..100 | null, "kind": "toner|drum|ink|other", "color": "#rrggbb" | ""}],
          "accepting": bool, "checked_at": <epoch agent>}
```
- Agent: đọc mỗi ~60 s khi đang kết nối và ngay sau mỗi job xong; chỉ gửi khi nội dung đổi (không tính `checked_at`) hoặc mỗi 10 phút.
  Gửi lại toàn bộ sau khi kết nối lại.
- Linux/macOS: IPP `Get-Printer-Attributes` tới CUPS (`CUPS_SERVER` dạng host[:port], mặc định `localhost:631`, đường `/printers/<queue>`), thư viện chuẩn,
  không thêm phụ thuộc: `printer-state`, `printer-state-reasons` (bỏ hậu tố `-error/-warning/-report`), `printer-is-accepting-jobs`,
  `marker-names/levels/colors/types`. Mức âm (không rõ) -> `null`. Không đọc được (CUPS qua socket, lỗi, hết hạn 5 s) -> `state: "unknown"`.
- Windows (agent >= 1.2.4, mỗi 15 s): `GetPrinter` level 2 + bit Status của `EnumJobs` + WMI `Win32_Printer` + (thử nghiệm, cờ `pjl_status`) PJL `@PJL INFO STATUS` qua USB, gộp lại; xem docs/CONTRACT-v9.md. Bản cũ: `GetPrinter` level 2 `Status`/`Attributes` -> reasons (offline, media-empty, media-jam, door-open, toner-low, toner-empty, error, paused); không có `markers`.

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
