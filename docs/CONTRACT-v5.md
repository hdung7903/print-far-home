# CONTRACT v5 — Print Far Home v2.1 (server)

Bổ sung cho v3/v4. Mục tiêu: thay "một mật khẩu chung" bằng **người dùng có tên qua link mời**, **chính sách in**,
**duyệt job lớn**, **bảng điều khiển**, **thông báo Telegram**. Giữ tương thích: mật khẩu chia sẻ v3 vẫn hoạt động
(như một "người dùng chung" tên "Khách") cho đến khi admin tắt.

## 1. Người dùng & link mời
Bảng `people(id TEXT PK, name TEXT, created_at REAL, disabled INTEGER DEFAULT 0, daily_page_limit INTEGER NULL,
last_seen REAL NULL)`; owner của mọi upload/job/token/session của người này = `p:<id>` (cố định, KHÔNG xoay vòng như pfh_client).
Bảng `invites(id TEXT PK, token_sha256 TEXT UNIQUE, person_id TEXT NULL, name TEXT, max_uses INTEGER, uses INTEGER,
expires_at REAL NULL, created_at REAL, revoked INTEGER DEFAULT 0)`.

Admin (đều nằm dưới `/api/people*`, `/api/invites*` → thêm vào `auth.ADMIN_ONLY`):
- `GET /api/people` → `[{id,name,disabled,daily_page_limit,last_seen,pages_today,pages_30d,jobs_30d}]`
- `POST /api/people {"name"}` → person; `PATCH /api/people/{id} {"name"?, "disabled"?, "daily_page_limit"?: int|null}`;
  `DELETE /api/people/{id}` (thu hồi session + token của người đó; giữ lịch sử job với nhãn tên).
- `POST /api/invites {"name", "person_id"?: str, "max_uses": 1..50 (mặc định 1), "expires_hours": 1..720 (mặc định 72)}`
  → `{"invite": {...}, "url": "<PUBLIC_URL>/i/<token>"}` (token `inv_` + token_urlsafe(24), chỉ lưu sha256, hiện 1 lần).
  Không có `person_id` → khi dùng sẽ tạo person mới tên = `name`.
- `GET /api/invites` (chưa thu hồi, kèm uses/expires), `DELETE /api/invites/{id}`.
- `POST /api/people/{id}/sessions/revoke` → thu hồi mọi session + device token của người đó.

Thay đổi sau review: `GET /i/{token}` chỉ kiểm tra link còn hợp lệ và chuyển tới trang mời; link chưa bị tiêu thụ ở bước GET. Trang web gọi `POST /api/invites/redeem` để nhận lời mời, tránh link preview trong chat làm mất lượt.

Công khai:
- `GET /i/{token}` (kênh print): hợp lệ (chưa thu hồi, chưa hết hạn, uses < max_uses, person không disabled) →
  tăng uses, tạo session role=user owner=`p:<id>` (cookie như v3, `pfh_session`; KHÔNG dùng pfh_client cho người có tên),
  303 tới `/#/print?welcome=1`. Không hợp lệ → 303 `/#/login?invite=invalid`. Rate limit theo IP như login.
- Session/role: thêm cột `sessions.person_id`; `principal()` trả thêm `person: {id,name}|null`.
  Device token v4 tạo bởi người có tên → owner = `p:<id>` (thay vì `tok:<id>`), thu hồi theo người.
- `GET /api/me` thêm `"person": {"id","name"}|null`, `"limits": {"daily_page_limit": int|null, "pages_today": int}`,
  `"policy": {...}` (mục 2, phần áp dụng cho user).
- Người dùng chung (mật khẩu chia sẻ v3) hiển thị tên "Khách"; jobs của họ `person_name="Khách"`.

## 2. Chính sách in (admin)
Setting `policy` (JSON) — `GET /api/settings/policy`, `PUT /api/settings/policy`:
```
{"force_monochrome": bool, "default_duplex": "one-sided"|"two-sided-long-edge"|"two-sided-short-edge"|null,
 "max_copies": 1..99, "max_pages_per_job": int|null, "approval_over_pages": int|null,
 "allowed_hours": {"start": "HH:MM", "end": "HH:MM", "tz": "Asia/Ho_Chi_Minh"}|null,
 "guest_daily_page_limit": int|null}
```
Mặc định: tất cả tắt/null, max_copies 99. Áp dụng khi `POST /api/jobs` cho role user (admin không bị giới hạn):
- force_monochrome → ghi đè color=monochrome; max_copies/max_pages_per_job vượt → 400 rõ ràng;
- ngoài allowed_hours → 403 "Ngoài giờ cho phép in (07:00–22:00)";
- vượt hạn mức trang/ngày (person.daily_page_limit hoặc guest_daily_page_limit cho "Khách") → 403 kèm số trang còn lại;
  "trang" = số mặt giấy in ra ước tính (pages sau chọn trang/n-up × copies; dùng hàm đã có nếu có, nếu không viết hàm thuần có test).
- `approval_over_pages` vượt → job tạo với status mới **`pending_approval`** (không gửi tới agent).
Trạng thái `pending_approval` nằm trước `queued`; chuyển `pending_approval → queued` (duyệt) hoặc `→ canceled` (từ chối/người dùng huỷ).
Mọi chuyển trạng thái là SQL có điều kiện như hiện tại; sweep: `pending_approval` quá 24 h → canceled ("Không được duyệt kịp").

Admin: `GET /api/jobs?status=pending_approval`, `POST /api/jobs/{id}/approve`, `POST /api/jobs/{id}/reject {"reason"?}`.
Job trả thêm `person_name`, `pages_estimate`, `reject_reason`.

## 3. Bảng điều khiển (admin)
`GET /api/dashboard` → `{"printers": [{agent_id, agent_name, printer_id, name, state, message, online}],
"today": {"jobs": int, "pages": int, "failed": int}, "pending_approval": int, "pending_pairing": int,
"alerts": [{"level": "error"|"warn", "text": str, "since": ts}],  // máy in lỗi/hết giấy/ngoại tuyến > 5 phút, agent offline
"top_people_30d": [{"name", "pages"}]}` (tối đa 5).

## 4. Thông báo Telegram
Settings: `PUT /api/settings/telegram {"bot_token": str|"" , "chat_id": str|""}` (bot_token lưu trong settings, không bao giờ
trả lại nguyên văn — GET trả `{"configured": bool, "chat_id": str, "bot_token_hint": "123…abc"}`),
`POST /api/settings/telegram/test` → gửi "Print Far Home: thử thông báo ✓" (ok/lỗi rõ ràng).
Gửi (nền, không chặn request; timeout 10 s; lỗi chỉ log; gộp trùng lặp: cùng loại + cùng đối tượng tối đa 1 lần / 15 phút) khi:
job `failed`; job vào `pending_approval` (kèm tên người, tên file, số trang; link tới trang quản trị nếu có admin URL);
máy in chuyển sang lỗi (hết giấy/kẹt/mở nắp/ngoại tuyến) và khi hồi phục; agent offline > 5 phút; yêu cầu ghép nối mới.
Gọi `https://api.telegram.org/bot<token>/sendMessage` bằng httpx (không qua bộ tải SSRF của link import — host cố định).
Nội dung tiếng Việt ngắn, không emoji thừa.

## 5. Kiểm thử
`server/tests/test_v5.py`: invite lifecycle (max_uses, expiry, revoke, disabled person), owner `p:<id>` cố định qua nhiều lần đăng nhập
và thiết bị, people CRUD + revoke, policy (mỗi quy tắc, admin miễn), page estimate, quota theo ngày (múi giờ Asia/Ho_Chi_Minh),
pending_approval approve/reject/sweep/user cancel, dashboard shape, telegram config masking + dedupe (mock httpx), mọi route mới
admin-only 404 trên kênh print, route parity test. Toàn bộ test cũ phải pass.
