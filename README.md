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

## 1. Chạy hub trên VPS

```bash
cp .env.example .env      # đổi APP_PASSWORD, đặt SECRET_KEY=$(openssl rand -hex 32)
docker compose up -d --build
```

Mở `http://<vps>:8080`. Nên đặt sau HTTPS (Coolify, Caddy, Nginx hoặc Cloudflare Tunnel), rồi đặt `COOKIE_SECURE=true` và `PUBLIC_URL=https://print.example.com`.

> Image nhỏ hơn nhiều nếu bỏ hỗ trợ file Office: `docker compose build --build-arg INSTALL_LIBREOFFICE=false`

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
| Windows | Lệnh PowerShell: tự cài Python + SumatraPDF, tạo Scheduled Task chạy khi đăng nhập. Windows tự cài driver Brother khi cắm USB |
| macOS | Dùng chung `install.sh` (chạy bằng launchd). Thêm máy Brother trong System Settings, agent sẽ tự thấy |
| Docker (Linux / Raspberry Pi) | `docker build -t pfh-agent agent/` rồi chạy lệnh Docker hiện trên web |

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

## Bảo mật
- Toàn bộ web cần mật khẩu (cookie ký HMAC, httponly, samesite=strict). Đăng nhập sai bị trễ 1,5 giây để chống dò mật khẩu.
- Token agent chỉ lưu dạng hash SHA-256, xoá agent là token mất hiệu lực ngay.
- File in được xoá ngay khi job kết thúc. Lịch sử và file sót lại bị dọn sau 7 ngày.
