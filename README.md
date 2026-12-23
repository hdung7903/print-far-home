# 🖨️ Print Far Home

Web tự host để **upload file và in thẳng ra máy in Brother**, dù máy in đang cắm vào **VPS** hay vào **PC ở nhà** (Linux, macOS, Windows). Cắm máy Brother vào là hệ thống tự nhận, tự cài driver và hiện lên web.

```
 Điện thoại / laptop ──HTTPS──▶  Hub (Docker trên VPS)  ◀──WebSocket (agent tự gọi ra)──  Agent trên PC ở nhà ── USB ── Brother
                                   │
                                   └─ agent nội bộ ── USB ── Brother cắm thẳng vào VPS
```

- **Hub** (`server/`, FastAPI + SQLite): đăng nhập, upload, hàng đợi lệnh in, tự chuyển **mọi** file sang PDF (Word/Excel/PowerPoint/ODF/TXT qua LibreOffice, ảnh qua Pillow).
- **Agent** (`agent/`, Python): dò máy Brother (USB vendor `04f9`), tự tạo queue CUPS và chọn driver (brlaser / ptouch / driverless), nhận lệnh in và báo trạng thái về hub. Agent tự kết nối ra ngoài, nên PC ở nhà **không cần mở port hay IP tĩnh**. Lệnh in gửi lúc PC đang tắt sẽ nằm chờ đến khi máy bật lại.
- **Web** (`web/`, React + Vite + TypeScript + Tailwind): dùng tốt trên điện thoại, có dark mode, kéo thả hoặc dán file.
- Đặc tả API và giao thức agent nằm trong [`docs/CONTRACT.md`](docs/CONTRACT.md).

## 0. Cài trực tiếp trên máy đang cắm máy in (khuyên dùng)

Máy cắm máy Brother (VPS/máy chủ/PC) có thể chạy **Ubuntu/Debian, macOS hoặc Windows**. Docker không chuyển USB vào container trên macOS/Windows, nên cách chính là cài trực tiếp. Hub tự chạy agent nội bộ, mỗi máy chỉ cần một service.

| Hệ điều hành | Lệnh (chạy từ thư mục repo đã clone) |
|---|---|
| Ubuntu / Debian | `sudo sh packaging/linux/install.sh` |
| macOS | `sudo sh packaging/macos/install.sh` |
| Windows 10/11 | PowerShell (Admin): `powershell -ExecutionPolicy Bypass -File packaging\windows\install.ps1`; agent installer supports missing winget via SumatraPDF portable download |

Script cài sẽ:
- cài CUPS, driver Brother (brlaser/ptouch/gutenprint), LibreOffice; trên Windows thêm SumatraPDF;
- sinh mật khẩu đăng nhập và in ra ở cuối;
- chạy hub dưới dạng service tự khởi động cùng máy.

Chi tiết tham số (`--listen`, `--port`, `--public-url`, gỡ cài đặt…) xem [`packaging/README.md`](packaging/README.md).

Sau khi cài, mở tab **Máy in & thiết bị** và bấm **Chẩn đoán**. Báo cáo kiểm tra từng bước, mỗi mục có ok / cảnh báo / lỗi kèm cách khắc phục:
- **USB:** máy Brother có cắm không, ở cổng nào, model và serial, có xung đột thiết bị không;
- **Hệ thống in:** CUPS hoặc Windows Spooler có đang chạy không;
- **Hàng đợi:** có đúng cổng và đúng serial của máy đang cắm không;
- **Driver:** có khớp model không, là driver chính hãng hay driver chung;
- **Trạng thái máy in:** hết giấy, kẹt giấy, mở nắp, sắp hết mực;
- **Khả năng của máy:** in 2 mặt, màu, khổ giấy, khay giấy.

## Tính năng in
- File: PDF, Word (doc/docx/odt/rtf), Excel (xls/xlsx/ods/csv, có tuỳ chọn mỗi sheet vừa 1 trang), PowerPoint (ppt/pptx/odp), ảnh (png/jpg/gif/bmp/tiff/webp, HEIC/HEIF của iPhone), txt.
- **Xem trước** từng trang sau khi chuyển đổi; bấm vào ảnh trang để chọn trang cần in; hiện số tờ giấy sẽ dùng.
- **Tuỳ chọn in:**
  - Số bản, gom bộ
  - In 2 mặt (lật cạnh dài / ngắn), tự ẩn nếu máy không hỗ trợ
  - Màu / đen trắng
  - Khổ giấy (A4, A5, A6, B5, Letter, Legal, Executive)
  - Hướng **dọc / ngang**
  - Khoảng trang, chỉ trang lẻ / chẵn, in ngược
  - 1–16 trang trên một tờ
  - Tỉ lệ: vừa trang, kích thước thật, phủ kín, % tuỳ chỉnh
  - Chất lượng nháp / thường / cao
  - Khay giấy
- Có sẵn các preset: Tiết kiệm giấy, Ảnh chất lượng cao, Bản nháp.

## 1. Chạy hub bằng Docker (chỉ Linux)

```bash
cp .env.example .env
# Bắt buộc: APP_PASSWORD (>= 12 ký tự), nên đặt SECRET_KEY và PUBLIC_URL=https://print.example.com
# iOS Web Push cần PUBLIC_URL=https://... hoặc VAPID_SUBJECT=https://... (mailto:... cũng hợp lệ cho VAPID).
#   APP_PASSWORD=$(openssl rand -base64 18)   SECRET_KEY=$(openssl rand -hex 32)
docker compose up -d --build
```

Mặc định hub chỉ lắng nghe ở `127.0.0.1:8080`, để chạy sau một reverse proxy HTTPS:
- **Coolify:** xoá block `ports` trong compose rồi gắn domain cho service trong Coolify.
- **Caddy:** `print.example.com { reverse_proxy 127.0.0.1:8080 }`
- **Cloudflare Tunnel:** trỏ tunnel về `http://127.0.0.1:8080`.
- Chỉ thử trong mạng LAN: đổi port thành `"8080:8000"` và để trống `PUBLIC_URL`.

Nếu proxy chạy trong Docker (Traefik/Coolify/Caddy) hoặc trên máy khác, đặt `FORWARDED_ALLOW_IPS` thành đúng IP của proxy (vd `172.18.0.2`). Đừng đặt cả dải IP nội bộ nếu port được mở ra Internet, vì như vậy ai cũng giả mạo được địa chỉ IP của mình.

> ⚠️ Cổng quản trị trong Docker: chỉ map dạng `127.0.0.1:8081:8001` (hoặc `<IP-Tailscale>:8081:8001`). **Không** viết
> `"8081:8001"` (mở mọi interface): với userland-proxy mặc định của Docker, mọi kết nối từ mạng/Internet sẽ hiện ra như
> đến từ gateway của container và được coi là kênh quản trị (vẫn cần `APP_PASSWORD`, nhưng không nên lộ).

> Image nhỏ hơn nhiều nếu bỏ hỗ trợ file Office: `docker compose build --build-arg INSTALL_LIBREOFFICE=false`

### Chạy hub trên Coolify (máy in ở nhà chạy agent)

1. Tạo ứng dụng từ repo này, build pack **Dockerfile**, cổng `8000`, domain `https://print.example.com`.
2. Biến môi trường: `APP_PASSWORD`, `SECRET_KEY`, `PUBLIC_URL=https://print.example.com`, `ENABLE_LOCAL_AGENT=false`
   (VPS không có USB), `FORWARDED_ALLOW_IPS` = IP của container proxy/cloudflared của Coolify (xem bằng `docker inspect`) hoặc đúng CIDR của network Docker mà proxy dùng (vd `172.18.0.0/16`), không dùng cả dải `172.16.0.0/12`, và để lấy IP thật từ `CF-Connecting-IP`:
   `TRUST_CLOUDFLARE=true` nếu domain dùng proxy cam của Cloudflare, `TRUST_CLOUDFLARE=tunnel` nếu đi qua Cloudflare Tunnel (cloudflared). Ở chế độ tunnel, header `CF-Connecting-IP` được tin từ mọi máy không công khai, nên cổng in chỉ được để cloudflared truy cập được (không mở ra LAN); hoặc đặt `CLOUDFLARED_IPS` (IP/CIDR của container cloudflared, phân tách bằng dấu phẩy) để chỉ tin các địa chỉ đó.
3. Volume bền vững cho `/data`.
4. Cổng quản trị: Ports Mappings `127.0.0.1:8081:8001` (rồi `ssh -L 8081:127.0.0.1:8081 user@server`), hoặc
   `<IP-Tailscale-của-server>:8081:8001` kèm biến `ADMIN_TRUST_TAILNET=true` (Docker giữ IP 100.x của máy trong tailnet). `ADMIN_TRUST_TAILNET` chỉ an toàn khi cổng quản trị được publish DUY NHẤT trên IP Tailscale của máy chủ (không phải `0.0.0.0`). Cổng quản trị bắt buộc không hỗ trợ network kiểu macvlan/ipvlan.
   **Không** gắn domain cho cổng 8001.
5. Trên máy ở nhà cắm máy Brother: vào trang quản trị → Thiết bị → Thêm máy → Ghép nối bằng mã.

### Máy Brother cắm thẳng vào VPS
Không phải làm gì thêm. `docker-compose.yml` đã map `/dev/bus/usb` vào container và có sẵn **agent nội bộ** ("Máy chủ (USB)"). Cắm máy, bật nguồn, khoảng 10 giây sau máy in hiện ở tab **Máy in & thiết bị**.

Nếu không thấy máy:
- `lsusb | grep -i brother` trên VPS phải ra thiết bị. VPS cloud thường **không có cổng USB vật lý**, nên trường hợp này phải dùng máy chủ thật, mini PC hoặc Raspberry Pi.
- Nếu VPS đang chạy `cups` riêng, nó có thể đã chiếm thiết bị: `sudo systemctl disable --now cups cups-browsed`.

## 2. Máy Brother cắm vào PC khác

Vào web, mở **Máy in & thiết bị**, bấm **Thêm máy tính** rồi copy lệnh cài (token chỉ hiện một lần):

| Hệ điều hành | Cách cài |
|---|---|
| Linux (Debian/Ubuntu/Fedora/Arch) | `curl -fsSL <hub>/agent/install.sh \| sudo PFH_SERVER=… PFH_TOKEN=… sh`: cài CUPS, driver brlaser/ptouch và service systemd |
| Windows | Lệnh PowerShell: tự cài Python + SumatraPDF, tạo Scheduled Task chạy khi đăng nhập. Windows tự cài driver Brother khi cắm USB. Log agent: `%LOCALAPPDATA%\pfh-agent\agent.log` (xoay vòng, không chứa token); nếu trang Thiết bị báo "Driver chung", cài driver chính hãng từ support.brother.com |
| macOS | Dùng chung `install.sh` (chạy bằng launchd). Thêm máy Brother trong System Settings, agent sẽ tự thấy |
| Docker (Linux / Raspberry Pi) | `docker build -t pfh-agent agent/` rồi chạy lệnh Docker hiện trên web |

### Ghép nối bằng mã (không cần chép token)

Trong **Thêm máy tính**, chọn **Ghép nối bằng mã (khuyên dùng)**: web đưa lệnh cài **không chứa bí mật** (gửi cho ai cũng được).
Chạy lệnh trên máy mới, agent in ra một **mã ghép nối** dạng `XXXX-XXXX` rồi chờ. Bạn nhập mã đó trên web (hoặc bấm **Nhập mã** ở thẻ
**Máy đang chờ ghép nối**) để duyệt; agent tự nhận token và khởi động. Yêu cầu hết hạn sau 10 phút, mỗi IP tối đa 3 yêu cầu chờ.
Đã cài rồi muốn ghép lại: `sudo pfh-agent pair` (Linux), `~/.pfh-agent/venv/bin/pfh-agent pair` không sudo (macOS) hoặc `pfh-agent pair` trong PowerShell (Windows). Cách dùng token cũ vẫn hoạt động.

## Driver Brother

| Loại máy | Driver tự chọn |
|---|---|
| Laser đen trắng HL-/DCP-/MFC- | `brlaser` (mã nguồn mở, hỗ trợ đa số đời máy) |
| Máy in nhãn QL-/PT- | `ptouch` |
| Máy có AirPrint / IPP-over-USB | `everywhere` (driverless) |
| Inkjet / đời cũ | PPD của gutenprint / OpenPrinting nếu khớp model |

Nếu không có driver khớp model, agent dùng driver brlaser chung và hiện cảnh báo trên web. Khi đó có thể cài driver chính hãng của Brother lên máy chạy agent; agent sẽ dùng queue CUPS đó (không bao giờ xoá queue có sẵn).

## Phát triển

```bash
# hub
cd server && pip install -r requirements.txt && DATA_DIR=/tmp/pfh APP_PASSWORD=x uvicorn app.main:app --port 8000
# web (proxy /api về :8000)
cd web && npm install && npm run dev
# agent
cd agent && pip install -e . && python -m pfh_agent --server http://127.0.0.1:8000 --token <token>
# tests
cd server && pytest -q tests ; cd agent && pytest -q tests
```

## Quản trị & chia sẻ

Hub có **hai kênh** truy cập, phân biệt bằng địa chỉ kết nối thật (không bao giờ bằng header):

- **Kênh quản trị**: trang Thiết bị (agent, chẩn đoán) và Cài đặt. Đăng nhập bằng `APP_PASSWORD`. Chỉ mở được từ
  (a) cổng quản trị riêng `ADMIN_PORT` (mặc định `127.0.0.1:8081`), hoặc (b) máy trong **tailnet Tailscale** truy cập thẳng
  `http://<ip-tailscale>:8080` (hoặc tên MagicDNS). Hub tự phát hiện IP Tailscale và nghe thêm trên đó (`TAILNET_BIND=auto`).
- **Kênh in**: mọi đường vào còn lại (domain công khai, reverse proxy, LAN). Người dùng chỉ thấy trang tải file / in /
  lịch sử **của chính họ**, đăng nhập bằng **mật khẩu chia sẻ**. Chưa đặt mật khẩu chia sẻ thì kênh này đóng.

Cách làm:
1. Vào trang quản trị (xem dưới), đăng nhập bằng `APP_PASSWORD`, mở **Cài đặt**, đặt mật khẩu chia sẻ rồi gửi link công khai
   (`PUBLIC_URL`) cùng mật khẩu đó cho người cần in. Đổi hoặc tắt mật khẩu chia sẻ sẽ đăng xuất mọi người dùng.
2. Từ VPS/máy khác: dùng SSH tunnel, rồi mở `http://127.0.0.1:8081`:
   ```
   ssh -L 8081:127.0.0.1:8081 user@vps
   ```
3. Hoặc cài Tailscale trên hub và trên máy của bạn, rồi mở `http://<ip-tailscale>:8080` (ADMIN_NETWORKS mặc định là `tailscale`).

Lưu ý:
- **Không bao giờ** đưa cổng 8081/8001 ra Internet, không publish ra mạng, không đặt sau reverse proxy/tunnel; trong
  `docker-compose.yml` nó chỉ map vào `127.0.0.1`. Cổng quản trị chạy native chỉ được nghe trên loopback (hub từ chối khởi động nếu `ADMIN_HOST`
  khác 127.0.0.1/::1/localhost); trong Docker (`PFH_IN_CONTAINER=1`) chỉ kết nối từ loopback hoặc gateway của container mới được coi là quản trị.
- **Dùng Tailscale ACL**: mọi thiết bị có thể kết nối tới máy này qua Tailscale (kể cả thiết bị được chia sẻ vào - *shared-in*) đều thuộc
  kênh quản trị (chỉ còn bước đăng nhập `APP_PASSWORD`). Hãy giới hạn bằng ACL của tailnet. Hub chỉ coi là quản trị khi địa chỉ đích
  đúng là IP Tailscale thật của máy này (không phải cả dải 100.64.0.0/10).
- Ghép nối máy in mới chỉ nhận yêu cầu từ Internet/LAN khi chủ máy đã mở cửa sổ ghép nối (10 phút) và phải xác nhận máy (tên, HĐH, IP) trước khi duyệt.
- Agent coi http tới địa chỉ `100.64.0.0/10` là tin cậy (dải Tailscale). Nếu máy cắm máy in nằm sau CGNAT của nhà mạng hoặc dùng
  Cloudflare WARP (cũng dùng dải 100.64/10), hãy dùng tên `*.ts.net` hoặc HTTPS thay vì IP 100.x. Thẻ duyệt ghép nối sẽ ghi
  "chưa xác minh là Tailscale" khi yêu cầu không đến qua địa chỉ Tailscale thật của máy chủ.
- `tailscale serve` / `tailscale funnel` proxy từ 127.0.0.1 nên luôn là **kênh in** (funnel là Internet), không dùng để quản trị.
- Biến môi trường: `ADMIN_PORT` (0 = tắt), `ADMIN_HOST`, `ADMIN_NETWORKS` (`tailscale`, danh sách CIDR, hoặc `none`),
  `TAILNET_BIND` (`auto`/`off`/danh sách IP), `SHARE_PASSWORD` (giá trị khởi tạo, tuỳ chọn). Chi tiết: `docs/CONTRACT-v3.md`.

## Bảo mật
- Hub **không khởi động** nếu `APP_PASSWORD` để trống, còn để giá trị mẫu, hoặc ngắn hơn 12 ký tự.
- Đăng nhập sai bị trễ 1,5 giây. Sai quá 10 lần trong 1 phút (tính chung mọi IP) thì khoá đăng nhập 1 phút.
- Session lưu ở server: đăng xuất là thu hồi ngay, đổi `APP_PASSWORD` thì mọi phiên cũ mất hiệu lực. Mặc định session dài 7 ngày.
- Cookie `HttpOnly`, `SameSite=Strict`, và tự bật `Secure` khi `PUBLIC_URL` là https.
- Trang in công khai hỗ trợ **passkey** (Face ID / vân tay) khi `PUBLIC_URL` là https tên miền; xem `docs/passkeys.md`.
- Upload chưa đăng nhập, hoặc vượt `MAX_UPLOAD_MB`, bị chặn trước khi đọc body.
- Lệnh cài agent chỉ được tạo khi có `PUBLIC_URL` https và kèm SHA-256 của gói agent; installer kiểm tra hash trước khi cài. Trên Linux, agent chạy bằng user `pfh-agent` thuộc nhóm `lpadmin`, không dùng root.
- Tự cập nhật agent: `install.sh` đặt `/opt/pfh-agent` thuộc user dịch vụ (`pfh-agent`) để agent tự `pip install` bản mới, nên nếu agent bị chiếm quyền thì kẻ tấn công ghi đè được mã agent. Hub chỉ được đẩy bản **mới hơn**, agent tự dựng URL từ server đã cấu hình (bỏ qua URL hub gửi), chỉ chạy qua https / Tailscale / localhost và chỉ cài wheel `--no-deps --no-index`. Chưa có chữ ký số (xem `docs/CONTRACT-v6.md`). **Tắt tự cập nhật** trên máy agent: `PFH_NO_AUTO_UPDATE=1` (vd. thêm vào `/etc/pfh-agent.env`), hoặc cờ `--no-auto-update`, hoặc `"auto_update": false` trong file cấu hình; khi tắt, agent từ chối cả cập nhật ép buộc. Để root không chạy mã mà user dịch vụ ghi được: `install.sh` dựng lại `/opt/pfh-agent` bằng root rồi mới chown, và `/usr/local/bin/pfh-agent` là script do root sở hữu, hạ xuống user `pfh-agent` (`runuser`) khi cây không thuộc root hoàn toàn (riêng `sudo pfh-agent pair` chạy bằng user dịch vụ, root chỉ ghi `/etc/pfh-agent.env` và khởi động lại dịch vụ). Chạy `PFH_NO_AUTO_UPDATE=1 ... sh install.sh` để tắt tự cập nhật ngay lúc cài: khi đó `/opt/pfh-agent` giữ quyền root. Nếu không có nhóm CUPS phù hợp, dịch vụ chạy bằng root và cũng không chown. macOS và Windows: mã agent và dịch vụ chạy cùng một user nên không có ranh giới đặc quyền cần tách.
- Token agent chỉ lưu dạng hash SHA-256, xoá agent là token mất hiệu lực ngay. Token nằm trong lệnh cài, đừng chia sẻ lệnh đó.
- Trong container chỉ `cupsd` chạy root; hub (xử lý upload, LibreOffice) và agent nội bộ chạy bằng user `pfh`.
- File in bị xoá ngay khi job kết thúc. Job không có phản hồi bị đánh lỗi sau 2 giờ (đang chờ máy bật lại thì sau 24 giờ). Dữ liệu cũ bị dọn sau 7 ngày. Riêng file của job **lỗi** chỉ giữ 24 giờ (để quản trị in lại), sau đó bị xoá.
- Cách ly mạng cho LibreOffice: file Office có thể trỏ tới ảnh/liên kết ngoài. Hub đã bỏ các liên kết ngoài khi nhập (OOXML, ODF, RTF) và đặt proxy chết cùng chế độ không cập nhật liên kết, nhưng **cách ly thật sự cần network namespace**: chạy container với seccomp profile cho phép user namespace (để `unshare -rn` hoặc `bwrap --unshare-net` chạy được; log ghi cảnh báo khi không có). Docker mặc định thường chặn nên LibreOffice vẫn có mạng.
- Giới hạn bộ nhớ khi chuyển đổi: LibreOffice chạy qua `prlimit` (hoặc wrapper Python) với `RLIMIT_AS` (`SOFFICE_MAX_MEM_MB`, mặc định 2048) và `RLIMIT_FSIZE`, đặt trong tiến trình con; vượt giới hạn thì báo "File quá lớn để chuyển đổi". **Cài trực tiếp trên macOS/Windows không áp giới hạn bộ nhớ** (macOS bỏ qua `RLIMIT_AS`, Windows không có rlimit), chỉ có giới hạn thời gian; muốn chặn bộ nhớ hãy dùng Docker hoặc Linux.
- Chuyển ảnh sang PDF (PNG/JPEG/HEIC...) chạy trong tiến trình riêng `python -m app.imagework` (cùng cách ly mạng và `prlimit` như trên): `IMAGE_MAX_MEM_MB` (`RLIMIT_AS`, mặc định 3072), `IMAGE_MAX_FSIZE_MB` (`RLIMIT_FSIZE`, mặc định 256) và `IMAGE_TIMEOUT` (giây, mặc định 60; quá hạn thì cả nhóm tiến trình bị giết và báo "Chuyển ảnh sang PDF quá lâu"). Cũng như trên, **macOS/Windows không có giới hạn bộ nhớ**, chỉ có giới hạn thời gian.

## Hướng dẫn sử dụng

Xem [hướng dẫn tiếng Việt](docs/huong-dan.md) để cài hub trên Coolify, ghép máy in, mời người dùng và in từ điện thoại.
