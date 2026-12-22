# CONTRACT v3 — Kênh quản trị (Tailscale / localhost) và kênh in (public)

Bổ sung cho CONTRACT.md và CONTRACT-v2.md. Mục tiêu: máy trong tailnet (hoặc ngồi trên chính máy chủ)
thấy giao diện quản trị + thiết lập; mọi người khác chỉ thấy trang tải file / in / lịch sử của chính họ.

## 1. Kênh (channel) — quyết định bởi socket, KHÔNG bởi header

Mỗi request HTTP/WebSocket được gắn `scope["pfh_channel"] = "admin" | "print"` bởi một ASGI wrapper
nằm NGOÀI CÙNG (trước khi xử lý proxy headers), dựa trên địa chỉ socket thô:

1. Kết nối tới **listener quản trị** (`ADMIN_HOST:ADMIN_PORT`, mặc định `127.0.0.1:8081`) → `admin` CHỈ khi peer là loopback,
   hoặc (chạy trong container, `PFH_IN_CONTAINER=1`) peer là default gateway của container (đọc `/proc/net/route`, gateway
   little-endian hex của dòng đích `00000000`; đây là nguồn của port-forward `127.0.0.1:8081→8001` của Docker). Peer khác → `print`
   (đường admin trả 404). Chạy native, `ADMIN_HOST` bắt buộc là `127.0.0.1`/`::1`/`localhost`, nếu không hub thoát với thông báo
   tiếng Việt (trừ khi `PFH_IN_CONTAINER=1`). Cổng 8001 không `EXPOSE` và không bao giờ publish/proxy.
2. Trên các listener khác: nếu **IP peer thô** VÀ **IP local của socket** (`scope["server"][0]`, là địa chỉ
   thật mà client đã kết nối tới, kể cả khi bind 0.0.0.0) đều thuộc `ADMIN_NETWORKS` → `admin`.
      Với `tailscale` (từ khoá), IP local còn phải là **một trong các địa chỉ Tailscale thật của máy này** (CIDR chỉ là bước lọc
   trước): hub giữ tập IP đó trong bộ nhớ, làm mới nền mỗi 60 s (task trong lifespan + watcher của `__main__`, gọi
   `tailscale ip` qua `asyncio.to_thread`, KHÔNG BAO GIỜ chạy CLI trong `classify`); tập rỗng/chưa biết → traffic tailnet là `print`;
   nếu làm mới trả rỗng thì giữ tập cũ. CIDR tường minh trong `ADMIN_NETWORKS` (không từ từ khoá) giữ luật cũ: peer và local cùng nằm trong CIDR.
   Mọi thiết bị có thể tới máy này qua Tailscale (kể cả shared-in) đều là kênh admin: dùng Tailscale ACL để giới hạn.
   Phải kiểm tra cả hai: kiểm tra IP local chặn trường hợp reverse proxy cùng máy (proxy nối từ
   127.0.0.1 tới 127.0.0.1 → `print`), kiểm tra IP peer chặn máy LAN gửi gói tới địa chỉ 100.x qua eth0.
   Chuẩn hoá IPv4-mapped IPv6 (`::ffff:100.x.y.z`) trước khi so.
3. Còn lại → `print`. Nếu scope không có `pfh_channel` (vd app gọi trực tiếp không qua wrapper) → coi là `print`.

Header `X-Forwarded-For` / `Forwarded` / `Host` KHÔNG BAO GIỜ ảnh hưởng tới channel.
Uvicorn chạy với `proxy_headers=False`; wrapper của chúng ta tự áp
`uvicorn.middleware.proxy_headers.ProxyHeadersMiddleware(trusted_hosts=FORWARDED_ALLOW_IPS)` BÊN TRONG,
sau khi đã tính channel. (proxycheck/limiter tiếp tục dùng `scope["client"]` đã xử lý như hiện tại.)

`tailscale serve` / `tailscale funnel` proxy từ 127.0.0.1 → luôn là `print` (đúng ý: funnel là Internet).
Quản trị qua tailnet dùng truy cập trực tiếp `http://<tailscale-ip hoặc MagicDNS>:PORT`.

### Biến môi trường mới

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `ADMIN_PORT` | `8081` | Listener quản trị. `0` = tắt. |
| `ADMIN_HOST` | `127.0.0.1` | Native: chỉ loopback. Docker đặt `0.0.0.0` + `PFH_IN_CONTAINER=1` (giới hạn bằng port mapping `127.0.0.1:8081:8001` ở host và kiểm tra peer). |
| `PFH_IN_CONTAINER` | (trống) | `1` trong image Docker: cho phép `ADMIN_HOST` không-loopback và coi gateway container là peer admin. |
| `ADMIN_NETWORKS` | `tailscale` | Danh sách CIDR, phân tách dấu phẩy. Từ khoá `tailscale` = `100.64.0.0/10,fd7a:115c:a1e0::/48`. `none` = chỉ listener quản trị. |
| `TAILNET_BIND` | `auto` | `auto`: nếu HOST không phải wildcard, tự phát hiện IP Tailscale và bind thêm `IP:PORT`. Danh sách IP tường minh cũng được. `off` = không bind thêm. |
| `SHARE_PASSWORD` | (trống) | Tuỳ chọn: giá trị khởi tạo mật khẩu chia sẻ nếu DB chưa có. Bị pop khỏi os.environ như các secret khác. |

### Listener (`python -m app`)

Chạy nhiều `uvicorn.Server` trong CÙNG một event loop, CÙNG một FastAPI app:
- Server chính `HOST:PORT` — `lifespan="on"`, app = `channel.wrap(app, forced=None)`.
- Server quản trị `ADMIN_HOST:ADMIN_PORT` — `lifespan="off"`, app = `channel.wrap(app, forced="admin")`.
- Tailnet: với `TAILNET_BIND=auto`, phát hiện IP bằng CLI `tailscale ip -4` và `tailscale ip -6`
  (tìm binary qua PATH; macOS `/Applications/Tailscale.app/Contents/MacOS/Tailscale`;
  Windows `%ProgramFiles%\Tailscale\tailscale.exe`; timeout 5 s, env sạch qua safe_env).
  Bind mỗi IP mới trên PORT bằng một `uvicorn.Server` phụ (`lifespan="off"`, `forced=None`).
  Kiểm tra lại mỗi 60 s (Tailscale có thể lên sau hub lúc khởi động, IP có thể đổi); lỗi bind chỉ log, không làm chết hub.
  Bỏ qua khi HOST là `0.0.0.0`/`::` (đã nhận sẵn) hoặc khi `ADMIN_NETWORKS` không chứa dải tailscale.
- Server chính chết → thoát cả tiến trình.

## 2. Vai trò & đăng nhập

- `admin`: đăng nhập bằng `APP_PASSWORD` (như cũ), CHỈ trên kênh admin. Cookie `pfh_admin`.
- `user`: đăng nhập bằng **mật khẩu chia sẻ**, CHỈ trên kênh print. Cookie `pfh_session`.
- Mỗi kênh chỉ đọc cookie của mình. Bảng `sessions` thêm cột `role TEXT NOT NULL DEFAULT 'admin'`
  và `owner TEXT NOT NULL DEFAULT ''` (migration ALTER TABLE). Session hợp lệ chỉ khi role khớp kênh.
  Fingerprint: admin gắn với APP_PASSWORD (như cũ), user gắn với hash mật khẩu chia sẻ hiện tại → đổi/tắt
  mật khẩu chia sẻ thu hồi mọi session user.
- Mật khẩu chia sẻ: lưu trong bảng mới `settings(key TEXT PRIMARY KEY, value TEXT NOT NULL)`, key
  `share_password` = `scrypt$<salt hex>$<hash hex>` (hashlib.scrypt n=2**14 r=8 p=1, so sánh hằng thời gian).
  Tối thiểu 8 ký tự, tối đa 200. Chưa đặt → chia sẻ tắt.
- Limiter đăng nhập TÁCH theo vai trò (semaphore tuần tự hoá + trạng thái thất bại riêng cho admin và user): đăng nhập admin không bao giờ xếp hàng sau đăng nhập chia sẻ sai ở kênh print.
- `owner` (cách ly dữ liệu giữa người dùng): cookie dài hạn `pfh_client` (random 128-bit, httponly,
  samesite=strict, 1 năm) đặt khi đăng nhập kênh print nếu chưa có/không hợp lệ; `sessions.owner` = sha256 của nó.
  Mỗi lần đăng nhập chia sẻ cấp `pfh_client` MỚI (owner mới, trình duyệt dùng chung không thừa hưởng dữ liệu người trước); `POST /api/logout` ở kênh print cũng xoá `pfh_client`.
  Admin: owner = `"admin"`. `GET /api/printers` cho `user` trả `uri` rỗng; admin thấy đầy đủ.
- Cookie `Secure` = scheme của request (sau proxy headers) là https, HOẶC `COOKIE_SECURE=true` tường minh và
  kênh là print. (Kênh admin qua tailnet thường là http; WireGuard đã mã hoá.)

## 3. Quyền theo endpoint

Không cần đăng nhập (mọi kênh): `POST /api/login`, `POST /api/logout`, `GET /healthz`, `GET /api/whoami`,
`GET /agent/{filename}`, WS `/api/agent/ws`, `GET /api/agent/jobs/{id}/file` (token agent, như cũ).

`user` hoặc `admin`:
- `GET /api/me` (thêm `"role"`), `GET /api/printers`
- `/api/uploads*`: user chỉ truy cập upload của owner mình (khác owner → 404). Bảng `uploads` thêm cột `owner`.
- `POST /api/jobs`; `GET /api/jobs` (user: chỉ job của owner; admin: tất cả); `DELETE /api/jobs/{id}` (user: chỉ của mình, khác → 404).
  Bảng `jobs` thêm cột `owner`. Mỗi job trả thêm `"mine": bool`.

Chỉ `admin` — trên kênh print trả **404 "Không tìm thấy"** (không lộ sự tồn tại), trên kênh admin chưa đăng nhập 401:
- `GET/POST /api/agents`, `DELETE /api/agents/{id}`, `POST /api/agents/{id}/diagnose`, `POST /api/printers/test`
- `GET /api/settings`, `PUT /api/settings/share-password`, `DELETE /api/settings/share-password`,
  `POST /api/settings/revoke-users`

Body guard / 401 sớm trong UploadGuard phải biết cookie theo kênh.

## 4. API mới / thay đổi

```
GET /api/whoami            (không cần đăng nhập)
→ {"channel": "admin"|"print", "authenticated": bool, "role": "admin"|"user"|null, "share_enabled": bool}

POST /api/login {"password": str}
  kênh admin: so APP_PASSWORD → set pfh_admin, {"ok": true, "role": "admin"}
  kênh print: chia sẻ tắt → 403 "Chủ máy chưa bật chia sẻ in"; so mật khẩu chia sẻ → set pfh_session (+pfh_client),
              {"ok": true, "role": "user"}
  sai → 401 "Sai mật khẩu"
POST /api/logout           xoá cookie session của kênh hiện tại (giữ pfh_client)

GET /api/me → thêm "role": "admin"|"user"

GET /api/settings (admin)
→ {"share_enabled": bool,
   "public_url": str,                       // PUBLIC_URL hoặc ""
   "admin_port": int,                       // 0 nếu tắt
   "admin_networks": [str],                 // CIDR đã mở rộng
   "tailscale": {"detected": bool, "ips": [str], "dns_name": str|null},   // dns_name từ `tailscale status --json` Self.DNSName (bỏ dấu chấm cuối), null nếu không có
   "admin_urls": [str],                     // vd http://127.0.0.1:8081, http://100.x.y.z:8080, http://name.tailnet.ts.net:8080
   "user_sessions": int}                    // số session user còn hạn

PUT /api/settings/share-password {"password": str}   (8..200 ký tự, sai → 400)
  → lưu hash, thu hồi mọi session user, {"ok": true}
DELETE /api/settings/share-password  → tắt chia sẻ, thu hồi session user, {"ok": true}
POST /api/settings/revoke-users      → thu hồi session user, {"ok": true, "revoked": int}
```

Hub check mới `admin_access` (trong hubchecks): `ok` nếu tailnet phát hiện được hoặc admin port bật, ghi rõ
URL quản trị; `warn` nếu `ADMIN_NETWORKS=none` và `ADMIN_PORT=0` (không còn cách quản trị).

## 5. Web

Khởi động: `GET /api/whoami`.
- Kênh `admin`: chưa đăng nhập → màn hình "Đăng nhập quản trị" (mật khẩu APP_PASSWORD). Sau đăng nhập, nav:
  **In**, **Lịch sử in** (tất cả, cột/nhãn "của tôi"), **Thiết bị** (agent + chẩn đoán như hiện tại),
  **Cài đặt** (bật/đổi/tắt mật khẩu chia sẻ có nút tạo ngẫu nhiên + sao chép, nút thu hồi mọi phiên người dùng,
  danh sách URL quản trị, link công khai PUBLIC_URL để gửi người dùng, trạng thái Tailscale).
  Badge "Quản trị" trên header.
- Kênh `print`: `share_enabled=false` → màn "Chủ máy chưa bật chia sẻ in" (không có ô mật khẩu, không gợi ý URL quản trị).
  Ngược lại → "Đăng nhập" bằng mật khẩu chia sẻ. Sau đăng nhập, nav: **In**, **Lịch sử của tôi**. Không có
  Thiết bị/Cài đặt, không có nút "In thử" / "Chẩn đoán". Chọn máy in vẫn hiện trạng thái (online/lỗi) nhưng thông
  báo lỗi kèm "Liên hệ chủ máy".
- Bất kỳ 401 nào → quay lại màn đăng nhập của kênh; 404 từ endpoint admin trên kênh print không bao giờ xảy ra vì UI không gọi.

## 6. Triển khai

- Native installers (linux/macos/windows): ghi `ADMIN_PORT=8081`, `TAILNET_BIND=auto` vào file env; in ra URL quản trị
  (localhost:8081 + gợi ý Tailscale) và hướng dẫn đặt mật khẩu chia sẻ trong trang Cài đặt.
- Docker: entrypoint chạy hub với `ADMIN_HOST=0.0.0.0 ADMIN_PORT=8001 TAILNET_BIND=off` (+ `PFH_IN_CONTAINER=1` đặt trong Dockerfile; không `EXPOSE 8001`); compose map
  `127.0.0.1:8081:8001`, không bao giờ publish 8001/8081 ra mạng hay đặt sau proxy; chú thích: muốn quản trị qua Tailscale thì thêm mapping `<tailscale-ip>:8081:8001`.
- `.env.example`, README: mục "Quản trị & chia sẻ" giải thích mô hình 2 kênh, SSH tunnel
  `ssh -L 8081:127.0.0.1:8081 user@vps`, và cảnh báo không đưa cổng 8081 ra Internet/proxy.

## 7. Ghi chú triển khai (server)

- `app/channel.py`: `classify(scope)`, `wrap(app, forced)`, `channel_of(scope)`, `tailscale_info()` (cache 60 s, blocking, gọi qua thread).
  `main.py` xuất `public_app` (forced=None) và `admin_app` (forced="admin"); `app` thô (không wrapper) luôn là kênh `print`.
  `FORWARDED_ALLOW_IPS` được đọc lúc `wrap()` (import `app.main`), sau khi envfile đã nạp.
- Cookie đọc theo kênh: admin `pfh_admin`, print `pfh_session`; token chỉ hợp lệ khi `sessions.role` khớp kênh (cookie admin
  chép sang kênh print vô hiệu). `auth.COOKIE` cũ đã bỏ, thay bằng `ADMIN_COOKIE` / `USER_COOKIE` / `CLIENT_COOKIE`.
- `UploadGuard` trả 404 sớm cho đường dẫn chỉ-admin trên kênh print (không đọc body) và 401 sớm theo cookie của kênh;
  `GET /api/whoami` được miễn xác thực. Routes vẫn kiểm tra lại (`require_admin`).
- Mật khẩu chia sẻ không được trùng `APP_PASSWORD` (400). `SHARE_PASSWORD` ngoài 8..200 ký tự bị bỏ qua kèm cảnh báo.
  Kiểm tra scrypt chạy trong thread; đăng nhập kênh print khi chia sẻ tắt trả 403 trước limiter.
- Admin: `admin` xem/huỷ mọi job, mở mọi upload; job tạo bởi "In thử" có owner `admin`; job/upload cũ trước nâng cấp có owner rỗng
  (chỉ admin thấy). `mine` = `job.owner == owner của người gọi`.
- `admin_urls`: `http://ADMIN_HOST:ADMIN_PORT` (host wildcard -> 127.0.0.1) cộng `http://<ip-tailscale>:PORT` / MagicDNS khi
  `ADMIN_NETWORKS` chứa dải tailscale và phát hiện được Tailscale. Trong Docker, URL đầu tiên dùng cổng trong container (8001),
  còn cổng thật ở host là 8081 theo mapping.
- `admin_access` (hubchecks): `ok` nếu có ít nhất một URL quản trị; `warn` nếu không còn URL nào (ADMIN_PORT=0 và không có tailnet).
- `ADMIN_PORT == PORT`: bỏ listener quản trị riêng (log cảnh báo). Bind lỗi ở listener phụ chỉ log; ở listener chính thì thoát.
  Tín hiệu SIGINT/SIGTERM (Windows: SIGINT/SIGBREAK) do `__main__` xử lý chung cho mọi server; Ctrl+C lần hai ép thoát.

## 8. Ghép nối máy in mới bằng mã (pairing)

Mục tiêu: thêm máy cắm máy in mà KHÔNG phải chép token bí mật. Lệnh cài không chứa bí mật (gửi cho ai cũng được);
máy mới hiện **mã ghép nối**; chủ máy nhập mã đó trong trang quản trị để duyệt. Cách cũ (lệnh có token) vẫn giữ.

### Luồng
1. Admin mở **Thiết bị → Thêm máy → Ghép nối bằng mã**, chọn kết nối (Tailscale / tên miền) và lấy lệnh cài không token
   (`GET /api/agents/pair-command?via=`).
2. Chạy lệnh trên máy mới. Installer cài agent, thấy `PFH_TOKEN` trống → chạy `pfh-agent pair` (foreground, không cần nhập gì):
   gửi `POST /api/agent/pair`, in mã thật to ra terminal, long-poll chờ duyệt.
   Đã cài rồi muốn ghép lại: `sudo pfh-agent pair` (Linux), `~/.pfh-agent/venv/bin/pfh-agent pair` KHÔNG sudo (macOS), `pfh-agent pair` trong PowerShell admin (Windows).
3. Admin thấy máy trong danh sách **Máy đang chờ ghép nối** (hostname, HĐH, IP, thời gian — KHÔNG hiện mã),
   nhập mã nhìn thấy trên máy mới → `POST /api/agents/pair/lookup` trả thẻ xác nhận (hostname, HĐH, IP, nhãn mạng
   tailnet/loopback/lan/public; `public` hiện cảnh báo đỏ) → bấm "Xác nhận ghép nối" mới gọi `POST /api/agents/pair/approve`
   với `pair_id` + `code` (cả hai phải khớp CÙNG một yêu cầu còn hạn). Bắt buộc gõ mã + xác nhận hai bước: kẻ lạ tạo yêu cầu trùng hostname không bị duyệt nhầm.
   Nếu đã có agent trùng hostname, lookup trả `existing_agent`; approve có thể kèm `replace_agent_id` để xoay token agent đó
   (giữ id/tên/job, kick kết nối cũ, không tạo dòng mới).
4. Agent nhận token (một lần duy nhất), ghi vào file cấu hình như installer vẫn làm với PFH_TOKEN, thoát 0; installer khởi động service.

### Hub (yêu cầu chờ lưu trong bộ nhớ, khởi động lại hub là huỷ)
```
POST /api/agent/pair            (không đăng nhập; body ≤ 64 KB như mọi /api)
  Chỉ nhận khi CỬA SỔ GHÉP NỐI đang mở, TRỪ request trên kênh admin (tailnet/loopback): luôn nhận và bỏ qua trần toàn cục.
  Đóng → 403 {"detail": "Chủ máy chưa mở ghép nối. Vào trang quản trị → Thiết bị → Thêm máy rồi chạy lại."}
  body {"hostname": str≤100, "os": str≤20, "version": str≤40}
  → 200 {"pair_id": str, "poll_secret": str, "code": "XXXX-XXXX", "expires_in": 600}
  Mã: 8 ký tự từ bảng 23456789ABCDEFGHJKMNPQRSTUVWXYZ (không 0/O/1/I/L). Chỉ lưu sha256(poll_secret).
  Giới hạn: tối đa 3 yêu cầu chờ mỗi IP (scope client sau proxy headers; IPv6 gộp theo /64, IPv4-mapped chuẩn hoá về IPv4), 30 toàn cục → 429 "Quá nhiều yêu cầu ghép nối, thử lại sau".
  Hết hạn sau 10 phút.

GET /api/agent/pair/{pair_id}   Authorization: Bearer <poll_secret>   (long-poll tối đa 25 s)
  → 200 {"status": "pending"}
  → 200 {"status": "approved", "agent_id": str, "token": str}   (trả một lần, sau đó xoá yêu cầu)
  → 410 {"detail": "Yêu cầu ghép nối đã bị từ chối hoặc hết hạn"}   (cả khi sai secret / không tồn tại)

Cửa sổ ghép nối: mở 10 phút bởi hành động admin, lưu trong bộ nhớ.
POST /api/agents/pairing/open (admin)  → {"open_until": ts}
POST /api/agents/pairing/close (admin) → {"open_until": null}
GET /api/agents/pairing (admin) → {"open_until": ts|null, "requests": [{"pair_id","hostname","os","version","ip","created_at","expires_at"}]}
POST /api/agents/pair/lookup (admin) {"code": str}
  → {"pair_id","hostname","os","version","ip","network": "tailnet"|"loopback"|"lan"|"public","existing_agent": {"id","name"}|null,"created_at","expires_at"}
  network: tailnet = IP thuộc dải Tailscale; loopback; lan = private/link-local (không phải CGNAT); còn lại public.
  Sai/hết hạn → 404 "Mã không đúng hoặc đã hết hạn".
POST /api/agents/pair/approve (admin) {"pair_id": str, "code": str, "name": str?, "replace_agent_id": str?}
  So mã không phân biệt hoa thường, bỏ dấu cách/gạch. pair_id và code phải cùng một yêu cầu còn hạn, nếu không → 404 (cùng thông báo).
  Đúng → ghi/cập nhật dòng agent TRƯỚC, rồi mới đánh dấu approved (đánh thức poller) → 200 {"agent": Agent}.
  Không có replace_agent_id: tạo agent mới (name mặc định = hostname, cắt 60). Có: xoay token agent đó (hub.kick), giữ id/tên/job, không tạo dòng mới.
DELETE /api/agents/pairing/{pair_id} (admin) → từ chối, {"ok": true}
GET /api/agents/pair-command?via=public|tailscale (admin, via trống = auto như POST /api/agents) — đồng thời mở/gia hạn cửa sổ ghép nối
  → {"via", "server_url", "open_until", "install": {"linux": "...", "windows": "..."},
     "repair": {"linux": "sudo pfh-agent pair", "macos": "~/.pfh-agent/venv/bin/pfh-agent pair", "windows": "..."}}
  linux:   curl -fsSL {u}/agent/install.sh | sudo[ PFH_ALLOW_HTTP=1] PFH_SERVER={u} PFH_SHA256={h} sh
  (PFH_ALLOW_HTTP=1 CHỈ cho target public khi ALLOW_HTTP_INSTALL; URL tailnet không thêm — agent tự cho phép http với IP Tailscale / *.ts.net / loopback.)
  `TAILNET_URL` chỉ được là http(s) tới IP dải Tailscale, tên `*.ts.net` hoặc loopback; ngược lại target tailscale "không khả dụng" kèm lý do.
  windows: $env:PFH_SERVER='{u}'; $env:PFH_SHA256='{h}'; irm {u}/agent/install.ps1 | iex
```
Đường dẫn `/api/agents/...` là admin-only (404 ở kênh print). `/api/agent/pair*` không cần cookie.

### Agent
- Subcommand `pfh-agent pair [--server URL] [--name NAME]`: server lấy từ `--server`, `PFH_SERVER` hoặc file cấu hình.
  In khung mã ghép nối tiếng Việt kèm hướng dẫn; poll tới khi approved / 410 / hết 10 phút; lỗi mạng thì thử lại có backoff.
  Ghi token vào nơi agent đọc cấu hình (Linux `/etc/pfh-agent.env`, macOS/Windows theo installer hiện tại), quyền file như cũ.
  Mã thoát: 0 thành công, 2 bị từ chối/hết hạn, 1 lỗi khác.
- install.sh / install.ps1: `PFH_TOKEN` trống → chạy pair trước khi bật service; thất bại → in hướng dẫn chạy lại
  `pfh-agent pair` rồi khởi động service, không để service chạy không token.
