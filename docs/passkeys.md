# Passkey (WebAuthn) cho trang in công khai

Dành cho người hay ở xa nhà (đặc biệt iPhone Safari): đăng nhập bằng Face ID / Touch ID / vân tay thay vì gõ mật khẩu chia sẻ.

## Điều kiện
- `PUBLIC_URL` phải là `https://<tên miền>` (ví dụ `https://print.hdung7903.id.vn`). RP ID là tên miền đó, origin là `PUBLIC_URL`. Địa chỉ IP hoặc http (trừ `localhost`) thì `/api/whoami` trả `passkeys: false` và web ẩn nút passkey.
- Passkey chỉ gắn với tên miền này: mở trang bằng địa chỉ khác (IP LAN, tailnet) thì không dùng được, web tự ẩn nút.
- Trang quản trị (kênh admin, IP tailnet) không có passkey; các endpoint `/api/passkeys*` trả 404 ở đó.

## Cách dùng
1. Đăng nhập như thường (mật khẩu chia sẻ hoặc link mời).
2. Bấm "Lưu passkey" ở thanh gợi ý (hiện một lần, tắt được) hoặc biểu tượng chìa khóa "Passkey của tôi", rồi "Thêm passkey cho thiết bị này".
3. Lần sau ở màn đăng nhập bấm "Đăng nhập bằng passkey (Face ID / vân tay)", hoặc chọn passkey ở gợi ý tự điền trên ô mật khẩu.

Passkey đăng nhập đúng danh tính đã tạo ra nó. Với khách dùng mật khẩu chung, passkey giữ nguyên "ngăn" lịch sử in của phiên lúc đăng ký.

## API
| Endpoint | Ai gọi | Ghi chú |
|---|---|---|
| `POST /api/passkeys/register/options` / `register/verify` | người đã đăng nhập (kênh in) | challenge gắn với phiên |
| `POST /api/passkeys/login/options` / `login/verify` | chưa đăng nhập | giới hạn thử sai như `/api/login` |
| `GET /api/passkeys`, `PATCH`/`DELETE /api/passkeys/{id}` | chính chủ | khách chỉ thấy passkey của phiên mình |
| `GET /api/people/{id}/passkeys`, `DELETE /api/people/{id}/passkeys/{kid}` | admin | |
| `GET /api/settings/passkeys`, `DELETE /api/settings/passkeys/{kid}` | admin | passkey của khách dùng mật khẩu chung |

## Bảo mật
- `residentKey` và `userVerification` đều `required`; attestation `none`; challenge 32 byte ngẫu nhiên, dùng một lần (hủy cả khi xác minh lỗi), hết hạn sau 5 phút.
- `sign_count` phải tăng (khi thiết bị có đếm); cập nhật có điều kiện để chặn dùng song song cùng giá trị.
- Khách: passkey lưu `share_epoch`; đổi/tắt mật khẩu chia sẻ tăng epoch và xóa mọi passkey khách. "Thu hồi mọi phiên" xóa cả passkey khách lẫn người có tên.
- Người có tên: khóa, xóa hoặc "thu hồi phiên" đều xóa passkey của họ; đăng nhập còn kiểm tra người đó chưa bị khóa.
- Mọi lỗi đăng nhập trả cùng một thông báo. Riêng passkey không còn trên hub (đã xóa, hoặc danh tính hết hiệu lực) trả thêm `stale: true` để trình duyệt bỏ gợi ý cũ; mã passkey là ngẫu nhiên nên chỉ người đang giữ passkey đó biết được điều này. Kiểm tra Origin/CSRF áp dụng như các API khác.
- Tối đa 20 passkey cho mỗi tài khoản. Nhật ký quản trị: `passkey_register`, `passkey_login`, `passkey_login_fail`, `passkey_delete`, `passkey_rename`.
