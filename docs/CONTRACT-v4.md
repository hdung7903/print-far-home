# CONTRACT v4 — Print Far Home v2.0

Bổ sung cho CONTRACT.md, CONTRACT-v2.md, CONTRACT-v3.md (giữ nguyên mô hình 2 kênh admin/print).
Người dùng chủ yếu **iPhone**, ngoài ra Android. Hub chạy trên Coolify (`https://print.hdung7903.id.vn`), máy in ở nhà chạy agent.

Mục tiêu v2.0:
1. Đưa file vào nhanh: **Phím tắt iOS** (Share Sheet từ Zalo/Messenger/Ảnh/Tệp), **PWA Share Target** trên Android,
   **dán link** (Google Drive/Docs/Sheets/Slides, Dropbox, OneDrive, link trực tiếp), dán Ctrl+V / kéo thả.
2. Giao diện mới, không "AI-slop" (mục 6).
3. Thiết lập lần đầu (setup wizard) trên kênh quản trị.

---

## 1. Nhập file từ link (server)

`POST /api/uploads/url` (user | admin; body JSON `{"url": str ≤ 2048}`) → cùng shape với `POST /api/uploads`
(`{"upload": {...}}`), owner = principal hiện tại. Lỗi trả 400/413/422 với `detail` tiếng Việt rõ ràng.

### Chuyển link chia sẻ → link tải (`server/app/linkimport.py`, hàm thuần `resolve(url) -> (download_url, hint)`)
| Nguồn | Mẫu | Link tải |
|---|---|---|
| Drive file | `drive.google.com/file/d/<ID>/...`, `drive.google.com/open?id=<ID>`, `drive.google.com/uc?id=<ID>` | `https://drive.usercontent.google.com/download?id=<ID>&export=download&confirm=t` |
| Google Docs | `docs.google.com/document/d/<ID>/...` | `https://docs.google.com/document/d/<ID>/export?format=pdf` |
| Google Sheets | `docs.google.com/spreadsheets/d/<ID>/...` | `https://docs.google.com/spreadsheets/d/<ID>/export?format=xlsx` |
| Google Slides | `docs.google.com/presentation/d/<ID>/...` | `https://docs.google.com/presentation/d/<ID>/export/pdf` |
| Dropbox | `www.dropbox.com/s/...`, `/scl/fi/...` | cùng URL, đặt `dl=1` (thay `dl=0`) |
| OneDrive | `1drv.ms/...`, `onedrive.live.com/...` | `https://api.onedrive.com/v1.0/shares/u!<base64url(url) bỏ '='>/root/content` |
| Khác (Zalo `*.zdn.vn`, Messenger `*.fbcdn.net`, link trực tiếp) | — | giữ nguyên |
`<ID>` chỉ gồm `[A-Za-z0-9_-]`. `hint` ∈ `gdrive|gdocs|dropbox|onedrive|zalo|messenger|direct` (dùng cho thông báo lỗi).

### Tải an toàn (chống SSRF) — bắt buộc
- Chỉ `http`/`https`, cổng 80/443 (mặc định theo scheme). Không userinfo trong URL.
- Kiểm tra IP **tại thời điểm kết nối**: custom `httpcore.AsyncNetworkBackend` bọc backend mặc định; `connect_tcp` tự
  `getaddrinfo`, loại mọi địa chỉ không `is_global` (private, loopback, link-local, CGNAT 100.64/10, multicast, reserved,
  IPv4-mapped của chúng), rồi kết nối tới IP hợp lệ đầu tiên (SNI/Host vẫn là hostname). Không còn IP hợp lệ → lỗi
  "Link trỏ tới địa chỉ nội bộ, không được phép".
- Tự theo redirect tối đa 5 lần, mỗi bước kiểm tra lại scheme/cổng (IP được kiểm tra lại khi kết nối).
- Không gửi cookie; User-Agent `PrintFarHome/2.0`; timeout tổng 45 s; stream ra file tạm, vượt `MAX_UPLOAD_MB` → 413.
- Tôn trọng quota lưu trữ hiện có. Giới hạn 10 lần nhập link/phút mỗi owner (429).
- Thêm `httpx>=0.27` vào `server/requirements.txt`.
### Tên file & loại file
- Tên: `Content-Disposition` (`filename*` RFC 5987 ưu tiên, rồi `filename`), sau đó phần cuối path, sau đó `tai-ve`.
  Làm sạch như upload thường. Thiếu/khác phần mở rộng → suy từ Content-Type, rồi từ magic bytes
  (`%PDF`, PNG, JPEG, ZIP-based office: dùng `[Content_Types].xml` để phân biệt docx/xlsx/pptx).
- Sau khi tải: đi qua đúng pipeline upload hiện có (convert, đếm trang, preview).
### Thông báo lỗi theo nguồn (detail)
- Drive/Docs trả HTML (trang đăng nhập/quét virus) hoặc 401/403 → "File Google chưa chia sẻ công khai. Mở file → Chia sẻ →
  'Bất kỳ ai có đường liên kết' rồi thử lại."
- Zalo/Messenger 403/404/410 → "Link Zalo/Messenger đã hết hạn. Hãy dùng nút Chia sẻ → 'In với Print Far Home'."
- HTML từ nguồn khác → "Link này là trang web, không phải file. Hãy dùng link tải trực tiếp."
- Loại file không hỗ trợ → như upload thường.

## 2. Token cá nhân (cho Phím tắt iOS) và Share API

Bảng `device_tokens(id TEXT PK, token_sha256 TEXT UNIQUE, owner TEXT, role TEXT, label TEXT, created_at REAL, last_used_at REAL)`.
Token = `pfh_` + `secrets.token_urlsafe(32)`; chỉ lưu sha256. Owner của token là **cố định**: user → `tok:<id>`
(không phụ thuộc `pfh_client` vốn đổi mỗi lần đăng nhập); admin → `admin`.

- `GET /api/me/tokens` → `[{id,label,created_at,last_used_at}]` (token của owner-nhóm hiện tại: user thấy token do chính
  phiên này tạo — lưu `created_by_owner` để lọc; admin thấy tất cả ở `/api/settings/tokens`).
- `POST /api/me/tokens {"label": str 1..40}` → `{"id","label","token"}` (token hiển thị 1 lần). Tối đa 10 token / owner-nhóm.
- `DELETE /api/me/tokens/{id}` → chỉ token mình tạo.
- Admin: `GET /api/settings/tokens` (tất cả, kèm role), `DELETE /api/settings/tokens/{id}`.
- Đổi/tắt mật khẩu chia sẻ và `POST /api/settings/revoke-users` **thu hồi mọi token role=user**.

`POST /api/share` (không cookie; `Authorization: Bearer <token>`; multipart). Trường: `file` (0..1), `url` (tuỳ chọn),
`text` (tuỳ chọn; lấy URL http(s) đầu tiên trong text). Ưu tiên file > url > url-trong-text. Không có gì → 400.
- Token user chỉ hợp lệ trên kênh print, token admin chỉ trên kênh admin (sai → 401).
- Tạo upload (owner = owner của token) rồi trả
  `{"upload": {...}, "open_url": "<PUBLIC_URL hoặc origin kênh admin>/s/<handoff>"}`.
- `handoff`: `secrets.token_urlsafe(24)`, dùng 1 lần, hết hạn 5 phút, lưu trong bộ nhớ `{owner, role, upload_id}`.
- UploadGuard: `/api/share` miễn cookie nhưng bắt buộc Bearer hợp lệ trước khi đọc body; giới hạn body như upload.
- Cập nhật `last_used_at`. Áp dụng cùng rate limit 10/phút/owner.

`GET /s/{handoff}` (không cần đăng nhập): hợp lệ → tạo session đúng role của kênh (user: cookie `pfh_session` với
owner = owner của token; đặt `pfh_client` tương ứng) rồi `303` tới `/#/print?upload=<id>`. Không hợp lệ/hết hạn →
`303` tới `/#/print?share_error=expired`. Role không khớp kênh → như hết hạn.

`GET /api/me` thêm `"shortcut_url": str|null` (link iCloud của phím tắt do admin đặt).
`PUT /api/settings/shortcut-url {"url": str}` (admin): chỉ nhận `https://www.icloud.com/shortcuts/<hex/alnum>`; chuỗi rỗng = xoá.

### Phím tắt iOS (không thể sinh file .shortcut đã ký → dùng link iCloud có "Câu hỏi khi nhập")
Viết `docs/ios-shortcut.md` (tiếng Việt, từng bước, có thể làm trên iPhone trong 3 phút) để admin tạo **một lần**:
1. Phím tắt mới, tên "In với Print Far Home", bật "Hiển thị trong Bảng chia sẻ", nhận: Tệp, Ảnh, PDF, URL, Văn bản.
2. Hành động "Văn bản" chứa token (đặt làm **Câu hỏi khi nhập**: "Dán mã cá nhân từ trang Print Far Home").
3. "Lấy nội dung của URL": `https://print.hdung7903.id.vn/api/share`, Phương thức POST, Tiêu đề
   `Authorization: Bearer <Văn bản>`, Nội dung yêu cầu "Biểu mẫu": `file` = Đầu vào phím tắt
   (nếu đầu vào là URL/văn bản thì gửi trường `url`/`text` — dùng "Nếu" theo loại đầu vào).
4. "Lấy giá trị từ điển" khoá `open_url` → "Mở URL".
5. Chia sẻ → Sao chép liên kết iCloud → dán vào **Cài đặt → Phím tắt iPhone** trong trang quản trị.
Người dùng: mở trang Print Far Home → **Thêm vào iPhone** → bấm "Tạo mã cá nhân" (copy) → cài phím tắt từ link → dán mã.

## 3. Android: PWA + Share Target (web)

- `web/public/manifest.webmanifest`: name "Print Far Home", short_name "In", `display: standalone`, `start_url: "/#/print"`,
  icons 192/512 (+ maskable) sinh từ favicon (PNG commit vào repo), `theme_color`/`background_color` theo design token,
  `share_target`: `{ action: "/share-target", method: "POST", enctype: "multipart/form-data",
  params: { title: "title", text: "text", url: "url", files: [{ name: "file", accept: ["application/pdf","image/*",
  ".doc",".docx",".xls",".xlsx",".ppt",".pptx",".odt",".ods",".odp",".txt","text/plain"] }] } }`.
- Service worker `web/public/sw.js` (đăng ký ở main.tsx, chỉ production): CHỈ xử lý `POST /share-target`: lưu file/text/url
  vào IndexedDB rồi `Response.redirect("/#/print?shared=1", 303)`. Không cache API. Server phục vụ `/sw.js` với
  `Cache-Control: no-cache` và `/manifest.webmanifest` đúng MIME (`application/manifest+json`).
- Trang In đọc `?shared=1` → lấy dữ liệu từ IndexedDB → upload bình thường (file) hoặc điền ô link (url/text) rồi xoá IDB.
- iOS: thêm `apple-touch-icon`, `apple-mobile-web-app-capable`, `viewport-fit=cover`, safe-area insets.
- Server: route SPA phải trả `index.html` cho `/share-target` GET (fallback) và không chặn `/sw.js`, `/manifest.webmanifest`.

## 4. Thiết lập lần đầu (kênh admin)

`GET /api/setup/status` (admin) → `{"done": bool, "agents_online": int, "printers": int, "brother_printers": int,
"share_enabled": bool, "public_url": str, "public_url_https": bool, "test_print_ok": bool, "shortcut_url_set": bool}`.
`POST /api/setup/done` (admin) → lưu setting `setup_done=1`. `test_print_ok` = có job `kind=test` đã `completed`.
Web: admin đăng nhập mà `done=false` → wizard 5 bước: (1) Máy in (agent online? nút ghép nối máy ở nhà),
(2) Chẩn đoán + In thử, (3) Chia sẻ (đặt mật khẩu chia sẻ), (4) iPhone (link phím tắt), (5) Xong. Bỏ qua được từng bước.

## 5. Khác (server)
- `GET /api/me` thêm `"public_url"`.
- Không thay đổi hành vi bảo mật v3 (kênh, cookie theo role, 404 admin-only trên kênh print).
- Regex `ADMIN_ONLY` phải bao `/api/setup` và `/api/settings/*` mới.

## 6. Giao diện (web) — hệ thống thiết kế "giấy & mực", tránh AI-slop

**Không dùng:** gradient, glassmorphism/blur nền, emoji trang trí, bóng đổ lớn, thẻ lồng thẻ, icon trong vòng tròn màu,
chữ "✨/🚀", câu marketing, màu indigo/violet mặc định, bo góc quá tròn (>12px), skeleton nhấp nháy khắp nơi.

**Token** (CSS variables + Tailwind theme, viết ở `web/src/styles/tokens.css`, tài liệu `docs/design.md`):
- Font: **Be Vietnam Pro** (bundle qua `@fontsource/be-vietnam-pro` 400/500/600), số dùng `font-variant-numeric: tabular-nums`.
- Màu sáng: nền giấy `#F7F6F2`, bề mặt `#FFFFFF`, viền `#E4E1D8`, chữ mực `#1B1A17`, chữ phụ `#6B675E`,
  nút chính **nền mực** `#1B1A17` chữ trắng, nhấn/trạng thái hoạt động `#C2410C` (cam đèn máy in, dùng tiết kiệm),
  ok `#2F6B3A`, cảnh báo `#A16207`, lỗi `#B42318`. Tối: nền `#141311`, bề mặt `#1C1B18`, viền `#2E2C27`, chữ `#EDEBE5`,
  nút chính nền `#EDEBE5` chữ `#141311`.
- Bo góc 6/10px, viền 1px thay cho bóng; lưới 4/8; cỡ chữ 13/15/17/22/28; vùng chạm ≥ 44px.

**Luồng In (màn chính, mobile-first):**
1. Một vùng nhận file duy nhất: "Thả file, dán (Ctrl+V) hoặc chọn file" + ô **Dán link** (Drive/Dropbox/OneDrive/Zalo…)
   + trên iPhone nút "Thêm vào iPhone" (mở trang hướng dẫn phím tắt). Nhiều file → danh sách gọn, xử lý từng file.
2. Xem trước **đúng tỉ lệ khổ giấy** (A4/A5/Letter…), có lề, thể hiện xoay ngang/dọc, n-up, mặt sau khi 2 mặt;
   lật trang bằng vuốt. Dòng tóm tắt: "**3 tờ · 6 trang · 2 mặt · Đen trắng**".
3. Thanh tác vụ dưới cố định (safe-area): chọn máy in (kèm trạng thái chữ: "Sẵn sàng", "Hết giấy", "Ngoại tuyến"),
   nút **In** lớn. Tuỳ chọn mở bằng sheet từ dưới: phổ biến trước (số bản, 2 mặt, màu, khổ, hướng), "Nâng cao" sau.
   Mặc định thông minh: A4, đen trắng nếu máy không màu, 2 mặt dài nếu máy hỗ trợ.
4. Sau khi bấm In: màn trạng thái job trực tiếp ("Đang gửi → Đang in tờ 2/3 → Xong") rồi về luồng chính.
- Lịch sử: danh sách gọn, nhóm theo ngày, in lại 1 chạm.
- Điều hướng: mobile thanh dưới (In · Lịch sử · [Thiết bị · Cài đặt nếu admin]); desktop thanh trái mảnh.
- Câu chữ: tiếng Việt ngắn, động từ trước ("In", "Dán link", "Thử lại"), lỗi nói nguyên nhân + cách sửa.
- Giữ dark mode theo hệ thống. Không thêm thư viện UI lớn; tiếp tục Tailwind + lucide (icon 18px, stroke 1.75).

**Trang "Thêm vào iPhone"** (`#/iphone`): 3 bước có số, nút "Tạo mã cá nhân" (gọi `POST /api/me/tokens`, label mặc định
"iPhone"), nút sao chép mã, nút "Cài phím tắt" mở `shortcut_url` (ẩn + ghi "Chủ máy chưa thiết lập" nếu null),
danh sách mã đã tạo + thu hồi. Phát hiện Android → hướng dẫn "Thêm vào màn hình chính" để có mục chia sẻ.

**Cài đặt (admin):** thêm mục "Phím tắt iPhone" (ô link iCloud + kiểm tra định dạng, link tới `docs/ios-shortcut.md`
hướng dẫn tạo) và "Mã cá nhân" (danh sách tất cả token, thu hồi).

Mock (`web/mock/server.mjs`) phải hỗ trợ các endpoint mới để demo.
