# CONTRACT v6 — Print Far Home v2.2

Bổ sung cho v3–v5. Ba phần độc lập:

## A. Bot Telegram nhận file để in (server + web)
Dùng lại bot đã cấu hình ở v2.1 (`settings.telegram.bot_token`). Hub chạy **long polling** `getUpdates` (timeout 25 s,
backoff khi lỗi, chỉ khi đã cấu hình token; dừng khi token bị xoá) — không cần webhook công khai.
- Liên kết tài khoản: người dùng có tên (people) bấm **"Kết nối Telegram"** trên trang In/Thêm vào iPhone → `POST /api/me/telegram-link`
  → `{"url": "https://t.me/<bot_username>?start=<code>", "expires_in": 600}` (code 1 lần, 10 phút; bot_username lấy qua `getMe`, cache).
  Bot nhận `/start <code>` → lưu `telegram_links(chat_id INTEGER PK, person_id TEXT, created_at REAL)` → trả lời "Đã kết nối với <tên>".
  Khách (mật khẩu chung) không kết nối được (cần link mời). Admin: `GET /api/people` thêm `telegram: bool`;
  `DELETE /api/people/{id}/telegram` gỡ liên kết. `DELETE /api/me/telegram` người dùng tự gỡ.
- Nhận file: tin nhắn có `document` hoặc `photo` (lấy ảnh lớn nhất) từ chat đã liên kết → `getFile` → tải từ
  `https://api.telegram.org/file/bot<token>/<file_path>` (giới hạn Bot API 20 MB; vượt → trả lời lỗi rõ) → đi qua pipeline upload
  chung với owner `p:<id>` → bot trả lời: tên file, số trang, và 2 nút inline: **"In ngay"** (callback, dùng tuỳ chọn mặc định + chính
  sách, máy in mặc định/duy nhất đang online; nếu nhiều máy và không có mặc định → chỉ có nút xem trước) và **"Xem trước & tuỳ chọn"**
  (URL handoff `/s/<handoff>` như v4, hết hạn 5 phút → khi hết hạn bot gửi link mới nếu người dùng bấm lại "Lấy link mới").
  Tin nhắn chứa URL → dùng link import (SSRF-safe) như `POST /api/uploads/url`.
- Callback "In ngay" tạo job như `POST /api/jobs` (áp dụng policy/quota/pending_approval), trả lời trạng thái; khi job xong/lỗi
  bot nhắn lại cho người đó ("Đã in xong t.pdf (3 tờ)" / lỗi). Chat chưa liên kết → trả lời hướng dẫn xin link mời từ chủ máy.
- Rate limit dùng chung 10/phút/owner. Không log nội dung file/token.
- Web: nút "Kết nối Telegram" (chỉ khi `/api/me` có `telegram_bot: true` và người dùng có `person`), trạng thái đã kết nối + gỡ;
  cột/biểu tượng Telegram ở trang Người dùng.

## B. Nhật ký thao tác & sao lưu (server + web)
- Bảng `audit(id INTEGER PK AUTOINCREMENT, ts REAL, actor TEXT, action TEXT, target TEXT, detail TEXT)`; ghi khi: đăng nhập admin
  (thành công/thất bại), đổi/tắt mật khẩu chia sẻ, tạo/thu hồi link mời, sửa/xoá người, đổi chính sách, đổi Telegram, ghép nối/duyệt/
  từ chối/xoá máy, duyệt/từ chối job, tạo/thu hồi token, khôi phục sao lưu. Không ghi secret. Giữ 180 ngày.
  `GET /api/audit?limit=&before=` (admin) → danh sách mới nhất trước.
- Sao lưu: `GET /api/backup` (admin) → file JSON tải về `pfh-backup-<date>.json` gồm settings (trừ bot_token nếu `?secrets=0`,
  mặc định có kèm nhưng UI cảnh báo), people, invites (chỉ còn hiệu lực), agents (id, name, token_sha256), policy, telegram_links.
  Không gồm session, file, job. `POST /api/backup/restore` (admin, JSON ≤ 2 MB, `{"confirm": true, "data": {...}}`) — kiểm tra version,
  ghi đè trong 1 transaction, thu hồi mọi session user, ghi audit.
- **Vòng 3 (review PR #3)**: file sao lưu có trường `sig` (HMAC-SHA256 bằng `SECRET_KEY` trên JSON chuẩn hoá). Không có/sai chữ ký (file từ hub khác,
  đã sửa tay, đổi `SECRET_KEY`) → restore trả 400 trừ khi `"accept_foreign": true`; UI hiện "File này không phải do hub này tạo" và bắt tick xác nhận.
  Chỉ các khóa settings `telegram_bot_token, telegram_chat_id, shortcut_url, setup_done, share_password, policy, agent_auto_update` được nhận
  (khóa khác bị bỏ và liệt kê trong `ignored_settings`; `telegram_offset` luôn được giữ nguyên), mỗi giá trị được kiểm định dạng; policy phải qua
  `policy.Policy`. Số phải hữu hạn và trong khoảng (0 ≤ uses ≤ max_uses ≤ 10000, chat_id trong int64, JSON `NaN/Infinity` bị từ chối), lỗi trả 400.
  `"dry_run": true` trả tóm tắt (`notable`: đổi mật khẩu chia sẻ, đổi bot token, agent/liên kết Telegram mới, ...) mà không ghi gì; UI hiện
  tóm tắt này trước bước xác nhận cuối. Tải sao lưu được ghi audit `backup_download`.
- Audit: bỏ ghi tạo/thu hồi token của user/khách (chỉ admin), `POST/DELETE /api/me/tokens` giới hạn 10 lần/phút, `audit.purge()` giữ tối đa 50 000 dòng mới nhất.
- Thêm vào `auth.ADMIN_ONLY`: `/api/audit`, `/api/backup*`.
- Web (admin): Cài đặt → mục "Nhật ký" (danh sách, lọc theo loại, tải thêm) và "Sao lưu & khôi phục" (tải xuống, chọn file khôi phục
  với xác nhận gõ "KHÔI PHỤC").

## C. Agent tự cập nhật (agent + hub)
- Hub biết phiên bản agent đóng gói: đọc `version` trong `AGENT_DIST/pfh_agent.tar.gz` (PKG-INFO) hoặc file `AGENT_DIST/VERSION`
  (build script ghi), cùng sha256 (đã có `agent_tarball_sha256`).
- Agent gửi `version` khi hello (đã có). Nếu agent < bản đóng gói và setting `agent_auto_update` (mặc định true) → hub gửi
  WS `{"type": "update", "version", "url": "<PUBLIC_URL>/agent/pfh_agent.tar.gz", "sha256"}` (url theo đúng server agent đang dùng:
  dùng scheme/host mà agent kết nối tới nếu không có PUBLIC_URL). Admin có nút "Cập nhật ngay" (`POST /api/agents/{id}/update`) và
  bật/tắt tự cập nhật (`PUT /api/settings/agent-auto-update`).
- Agent nhận `update`: chỉ khi không có job đang in; tải về file tạm, kiểm tra sha256 khớp tuyệt đối, `pip install --upgrade <file>` vào
  chính venv đang chạy (`sys.executable -m pip`), gửi `{"type": "update_result", "ok", "version", "error"}`, rồi thoát với mã 75 để
  service manager khởi động lại (systemd `Restart=always`, launchd `KeepAlive`, Windows scheduled task: thêm cơ chế khởi động lại —
  installer cấu hình restart-on-failure hoặc agent tự spawn lại chính nó). Lỗi → giữ bản cũ, báo lỗi, không thử lại trong 6 giờ.
- **Bảo mật cập nhật (review PR #3)**: agent bỏ qua `url` trong message; URL tải = `<server đã cấu hình>/agent/pfh_agent-<version>-py3-none-any.whl`
  (hub gửi thêm `wheel`, `wheel_sha256`; `url`/`sha256` tarball chỉ còn cho agent cũ). Không theo redirect. Chỉ cập nhật khi server là https,
  hoặc http tới loopback / tailnet (100.64.0.0/10, fd7a:115c:a1e0::/48, *.ts.net); ngược lại báo `update_result` lỗi
  "Từ chối cập nhật qua kết nối không mã hoá". Chỉ nhận bản mới hơn hẳn (cả khi `force`). Opt-out phía agent: `PFH_NO_AUTO_UPDATE=1`,
  `--no-auto-update` hoặc `auto_update=false` trong file cấu hình (từ chối cả bản ép buộc). Cài bằng
  `pip install --upgrade --no-deps --no-index <wheel>` (không cần setuptools, không tải gì từ PyPI); nếu wheel mới khai báo thư viện chưa
  cài thì báo lỗi rõ ràng. `scripts/build-dist.*` và Dockerfile build wheel vào `AGENT_DIST`. sha256 do chính hub gửi nên chỉ chống hỏng
  file; **cách sửa thật là tarball/wheel ký ed25519** (khoá công khai nhúng trong agent) — làm sau.
- **Vòng 3 (review PR #3)**: phiên bản đóng gói lấy từ metadata trong tarball; nếu `AGENT_DIST/VERSION` khác thì hub từ chối đẩy cập nhật.
  Agent báo `update_result ok` nhưng hello lại với đúng phiên bản cũ trong 1 giờ → hub ghi lỗi và dừng đẩy (backoff 6 giờ) để không lặp vô hạn.
  Hub ghi audit `agent_update_push` (tay/tự động) và `agent_auto_update`. Windows `supervise()` ghi output của agent vào `agent.log` trong thư mục
  state (xoay vòng khi > 5 MB).
  **Tự rollback khi bản mới không khởi động được (v2.3)**: `selfupdate.apply` cài xong thì lưu wheel vừa cài vào `<state>/wheels/` (giữ tối đa 2)
  và ghi marker `<state>/pending.json` `{from_version, to_version, prev_wheel, prev_sha256, attempts:0}` trước khi thoát mã 75. Mọi lần khởi động đi
  qua `pfh_agent/bootstrap.py` (console script `pfh-agent`, `python -m pfh_agent`; chỉ dùng stdlib, import app thật trong try/except): nếu marker còn và
  phiên bản đang chạy == `to_version` thì `attempts += 1`; quá 3 lần mà chưa "khoẻ" (hello gửi được lên hub, hoặc sống 60 giây) thì cài lại
  `prev_wheel` (kiểm sha256, cùng cờ `--no-deps --no-index`), ghi `rollback.json` (chặn đúng phiên bản đó 24 giờ: agent từ chối push, trừ `force`), xoá marker, thoát 75.
  Lỗi import của bản mới cũng được tính (bootstrap thoát mã 1, service manager chạy lại). Sau rollback, hello đầu tiên gửi
  `update_result ok=false error="Bản X lỗi khi khởi động, đã quay về Y"` -> hub ghi `last_update_error` + backoff sẵn có (không đổi server).
  Giới hạn: chỉ rollback được khi wheel bản trước còn trong cache, tức là bản vừa cài cũng do self-update (lần cập nhật đầu sau khi cài bằng install script
  không có wheel cũ: chỉ ghi log + chặn 24 giờ, không quay lại được; installer vẫn cài từ tarball nên chưa seed cache); nếu chính `bootstrap.py`/`__init__.py`
  của bản mới hỏng thì không có gì chạy được để rollback. Khởi động lại: systemd `Restart=always`, `RestartSec=5`, `StartLimitIntervalSec=0`
  (không bị giới hạn tốc độ); launchd `KeepAlive` + `ThrottleInterval 5`; Windows: `bootstrap._supervise` chạy lại tiến trình con khi thoát mã 75 và cả khi lỗi
  khác (chờ 5 giây, bỏ cuộc sau 12 lần chết trong 30 giây để Task Scheduler restart-on-failure tiếp quản). Mã chương trình thật chuyển sang `pfh_agent/app.py`.
- **Cài đặt Linux (review PR #3)**: root không bao giờ chạy mã mà user dịch vụ ghi được. `install.sh` luôn dựng lại `/opt/pfh-agent` bằng root
  (xoá cây cũ, tạo venv, pip) rồi mới `chown -R pfh-agent` (chỉ khi dịch vụ chạy bằng user `pfh-agent` và chưa tắt tự cập nhật bằng
  `PFH_NO_AUTO_UPDATE=1` lúc cài; nếu dịch vụ chạy bằng root thì không chown). `/usr/local/bin/pfh-agent` là script do root sở hữu: khi chạy bằng root
  mà cây không thuộc root hoàn toàn thì hạ xuống user dịch vụ (`runuser`); riêng `pair` chạy bằng user dịch vụ vào file tạm, root đọc token
  rồi ghi `/etc/pfh-agent.env` và khởi động lại dịch vụ. macOS (venv `~/.pfh-agent`, LaunchAgent) và Windows (`%LOCALAPPDATA%\pfh-agent`, task
  chạy `RunLevel Limited` bằng chính user cài) có cùng một chủ thể ghi và chạy mã, nên không có ranh giới đặc quyền cần sửa.
- Kiểm tra installers (`agent/install.sh`, `agent/install.ps1`) có cấu hình restart phù hợp; sửa nếu cần.
- Trang Thiết bị hiển thị phiên bản agent, "Có bản mới x.y.z" và trạng thái cập nhật cuối.

## Kiểm thử
Server: `server/tests/test_v6.py` (telegram polling với httpx mock: link code, /start, document/photo/url ingest, In ngay theo policy,
callback xem trước, chat chưa liên kết, gỡ liên kết; audit ghi đúng hành động và không chứa secret; backup/restore round-trip +
xác nhận + giới hạn kích thước; update message gửi khi version cũ, nút cập nhật, tắt tự cập nhật; admin-only 404 trên kênh print;
route parity). Agent: tests cho update (sha mismatch từ chối, đang in thì hoãn, pip lỗi giữ bản cũ, thành công → exit 75).
