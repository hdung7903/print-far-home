# CONTRACT v7 — Print Far Home v2.3

## Web Push
Thông báo đẩy (iOS 16.4+ PWA đã thêm vào Màn hình chính, Android Chrome, trình duyệt desktop).
- **Thư viện**: tự cài VAPID (RFC 8292) + mã hoá aes128gcm (RFC 8291) bằng `cryptography` + `httpx` (`server/app/webpush.py`), không dùng `pywebpush`
  (kéo thêm requests/py-vapid/http-ece và mặc định theo redirect; phần cần thiết chỉ ~100 dòng, test giải mã vòng đầy đủ).
- **Khoá VAPID**: tạo một lần, lưu `DATA_DIR/vapid_private.pem` (0600); hoặc đặt `VAPID_PRIVATE_KEY` (PEM P-256 hoặc 32 byte base64url). `sub` = `PUBLIC_URL`
  (nếu https) hoặc `mailto:admin@localhost` — không bao giờ chứa email cá nhân. Đổi khoá thì mọi đăng ký cũ hết tác dụng (404/410 → bị xoá).
- **API** (cả hai kênh, cần đăng nhập, theo owner của phiên; không thuộc `ADMIN_ONLY`; POST/DELETE qua `UploadGuard` nên có kiểm tra CSRF):
  `GET /api/push/key` → `{public_key}`; `POST /api/push/subscribe {subscription}` (PushSubscription JSON; tối đa 5 thiết bị/owner, quá → 409;
  đăng ký lại cùng endpoint thì cập nhật); `DELETE /api/push/subscribe {endpoint}` (chỉ xoá của chính owner, không có → 404).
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
- **Kiểm thử**: `server/tests/test_v7.py` (khoá 0600, giải mã payload + chữ ký VAPID, allowlist/https/giới hạn, owner scoping, kênh print, CSRF,
  job xong/lỗi/duyệt/từ chối, dọn 404/410, thu hồi khi tắt người/đổi mật khẩu chia sẻ, cảnh báo admin không cần Telegram).
