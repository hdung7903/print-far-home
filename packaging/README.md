# Cài Print Far Home trực tiếp (không Docker)

Trình cài đặt "tất cả trong một" chạy **hub + agent tích hợp** ngay trên máy đang cắm máy in Brother. Chạy script từ một bản checkout của repo (`git clone ...`).

| Hệ điều hành | Script | Chạy bằng |
|---|---|---|
| Ubuntu / Debian (Fedora: best-effort) | `packaging/linux/install.sh` | `sudo sh packaging/linux/install.sh` |
| macOS | `packaging/macos/install.sh` | `sudo sh packaging/macos/install.sh` (từ tài khoản admin) |
| Windows 10/11 | `packaging\windows\install.ps1` | PowerShell **Run as administrator**: `powershell -ExecutionPolicy Bypass -File packaging\windows\install.ps1` |

Cần Python >= 3.10. Nếu thiếu `web/dist` thì script sẽ cài Node.js (>= 18) và build web; có thể build trước bằng `scripts/build-dist.sh` (hoặc `scripts\build-dist.ps1`), script này cũng tạo `dist/agent/` (gói agent cho máy từ xa).

## Tham số

| Việc | Linux / macOS | Windows |
|---|---|---|
| Địa chỉ nghe (mặc định `127.0.0.1`) | `--listen 127.0.0.1\|0.0.0.0` | `-Listen 127.0.0.1\|0.0.0.0` |
| Cổng (mặc định `8080`) | `--port 8080` | `-Port 8080` |
| URL công khai (https) | `--public-url https://print.example.com` | `-PublicUrl https://...` |
| Bỏ LibreOffice | `--no-office` (Linux) | `-NoOffice` |
| Cài LibreOffice qua Homebrew | `--with-office` (macOS) | (mặc định cài qua winget) |
| Mở firewall (chỉ khi `-Listen 0.0.0.0`) | - | `-OpenFirewall` (profile Private/Domain) |
| Chạy bằng admin hiện tại thay vì tài khoản dịch vụ (kém an toàn) | - | `-RunAsCurrentUser` |
| Gỡ cài đặt | `--uninstall` | `-Uninstall` |
| Gỡ + xoá cấu hình & dữ liệu | `--uninstall --purge` | `-Uninstall -Purge` |

Cuối quá trình cài, script đợi `/healthz`, liệt kê thiết bị USB Brother (`04f9`), hàng đợi máy in, và in **URL + mật khẩu** (mật khẩu chỉ hiện đúng một lần khi tạo; sau này xem `APP_PASSWORD` trong file cấu hình).

## Truy cập từ xa an toàn

Mặc định hub chỉ nghe `127.0.0.1` (không ai ngoài máy truy cập được). Khuyến nghị:

1. **Cloudflare Tunnel**: trỏ tunnel về `http://127.0.0.1:8080`, rồi chạy lại installer với `--public-url https://print.example.com`.
2. **Tailscale**: cài Tailscale trên máy này và thiết bị của bạn, truy cập qua IP/tên Tailscale (dùng `tailscale serve` để có HTTPS).
3. Chỉ trong **LAN tin cậy**: `--listen 0.0.0.0` (Windows thêm `-OpenFirewall`). Đây là HTTP thuần: không dùng trên mạng công cộng và không port-forward ra Internet.

## Vị trí file, log, cấu hình

| | Linux | macOS | Windows |
|---|---|---|---|
| Ứng dụng | `/opt/pfh` | `/usr/local/pfh` | `C:\ProgramData\pfh\app` |
| Cấu hình | `/etc/pfh/pfh.env` (0640 root:pfh) | `/usr/local/etc/pfh/pfh.env` (0640 root:_pfh) | `C:\ProgramData\pfh\pfh.env` (chỉ Administrators + tài khoản chạy; cả `C:\ProgramData\pfh` bị khoá ACL: chỉ Administrators/SYSTEM ghi, tài khoản chạy chỉ đọc + Modify trên `data`, `logs`) |
| Dữ liệu | `/var/lib/pfh` | `/usr/local/var/pfh` | `C:\ProgramData\pfh\data` |
| Dịch vụ | systemd `pfh` | LaunchDaemon `vn.printfarhome.hub` | Scheduled Task `PrintFarHome` (khi khởi động) |
| Log | `journalctl -u pfh -f` | `/usr/local/var/log/pfh.log` | `C:\ProgramData\pfh\logs\pfh.log` |
| Chạy bằng user | `pfh` (nhóm CUPS `lpadmin`/`lp`/`sys`, không phải root/wheel) | `_pfh` (tài khoản ẩn, không phải admin, HOME = thư mục dữ liệu 0700) | `pfh-svc` (tài khoản local thường; `-RunAsCurrentUser` = user đang cài) |

Sửa file cấu hình rồi khởi động lại: `sudo systemctl restart pfh` / `sudo launchctl kickstart -k system/vn.printfarhome.hub` / `Stop-ScheduledTask PrintFarHome; Start-ScheduledTask PrintFarHome`.

## Cập nhật

```
git pull
# chạy lại đúng lệnh cài ban đầu
```

Chạy lại là an toàn (idempotent): mật khẩu, `SECRET_KEY`, host/port và dữ liệu được giữ nguyên; chỉ code và thư viện được cập nhật. Chỉ truyền lại `--listen/--port/--public-url` khi muốn đổi.

## Gỡ cài đặt

Dùng cờ gỡ ở bảng trên. Không có `--purge`/`-Purge` thì cấu hình và dữ liệu (lịch sử in, uploads) được giữ lại. Các gói hệ thống (CUPS, LibreOffice, Python, ...) không bị gỡ.

## Ghi chú theo hệ điều hành

- **Linux**: với `--no-service` (WSL/container) hub chạy nền bằng user `pfh` nhưng KHÔNG có các hạn chế của systemd (`NoNewPrivileges`, `ProtectSystem`, `PrivateTmp`...). Nếu cần npm để build web, installer chạy `npm ci --ignore-scripts` (bằng `SUDO_USER` nếu có) - không chạy script cài đặt của npm bằng root. Dịch vụ chạy bằng user không đặc quyền với `NoNewPrivileges`, `ProtectSystem=full`, `ProtectHome`, `PrivateTmp`. Nếu bật SELinux (Fedora) và dịch vụ không khởi động, xem `journalctl -u pfh` và `ausearch -m avc`.
- **macOS**: macOS thường tự thêm máy Brother cắm USB (AirPrint/IPP-USB) và agent sẽ thấy nó. Nếu model không hỗ trợ driverless, hãy cài driver macOS của Brother (support.brother.com) rồi thêm máy in trong System Settings > Printers & Scanners. Daemon chạy bằng tài khoản ẩn `_pfh` (UID 400-499, shell `/usr/bin/false`, home `/var/empty`, không thuộc nhóm `admin` nên không có quyền sudo/quản trị CUPS). Vì vậy installer đặt `PFH_AUTO_SETUP=false`: agent KHÔNG tự tạo/sửa hàng đợi CUPS mà chỉ dùng hàng đợi đã có (macOS tự thêm máy USB), và báo cáo chẩn đoán sẽ hiện cảnh báo về quyền quản trị máy in - bình thường. Muốn thêm/sửa máy in hãy dùng System Settings. Gỡ cài đặt với `--purge` sẽ xoá cả tài khoản `_pfh`. Installer từ chối chạy nếu `/usr/local/etc/pfh`, `/usr/local/var/pfh` hoặc file log là symlink. brew/npm được chạy bằng user admin gọi `sudo`, không bằng root.
- **Windows**: dùng driver Brother chính thức của Windows (Windows Update thường tự cài khi cắm USB). Hub chạy bằng tài khoản local `pfh-svc` (chỉ thuộc nhóm Users, mật khẩu ngẫu nhiên 32 ký tự do Task Scheduler giữ, installer không lưu; chạy lại installer sẽ đặt lại mật khẩu). Máy in USB cài trên Windows là máy in toàn máy nên `pfh-svc` in được; máy in mạng/per-user của tài khoản admin thì KHÔNG nhìn thấy - hãy thêm chúng là máy in toàn máy (shared/TCP-IP port cho mọi user). **Python phải là bản cài toàn máy** (Program Files, python.org "Install for all users", hoặc `winget install --scope machine`): venv trỏ về interpreter gốc nên `pfh-svc` không đọc được Python nằm trong profile của admin (mặc định của winget: `%LOCALAPPDATA%\Programs\Python`). Installer chỉ nhận Python ngoài profile user, tự cài bản machine-wide bằng winget nếu thiếu, và báo lỗi nếu venv cũ trỏ vào profile (xóa `C:\ProgramData\pfh\app\venv` rồi chạy lại); với `-RunAsCurrentUser` không có ràng buộc này. Cuối cùng installer chờ tối đa 60 giây `/healthz`; nếu hub không lên sẽ in 30 dòng log cuối và `LastTaskResult` của task rồi thoát mã khác 0 (nguyên nhân thường gặp: thiếu quyền "Log on as a batch job" cho `pfh-svc` do chính sách máy, hoặc Python không đọc được). SumatraPDF cài theo user sẽ được sao chép vào `C:\ProgramData\pfh\tools`; LibreOffice nên là bản cài toàn máy (Program Files). Có thể dùng `-RunAsCurrentUser` để chạy bằng admin hiện tại (S4U, cũ, kém an toàn hơn: dịch vụ có toàn quyền của user đó). Build web dùng `npm ci --ignore-scripts`.
