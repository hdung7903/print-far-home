# Print Far Home — Agent

Chương trình nhỏ chạy trên máy cắm máy in Brother (USB hoặc mạng). Agent tự dò máy in, tự cấu hình,
kết nối ra hub qua WebSocket và in các file PDF hub gửi xuống.

## Cài đặt (lệnh thật được hiển thị trong giao diện web khi thêm agent)
- Linux (root): `PFH_SERVER=https://hub PFH_TOKEN=... sh install.sh`  (bỏ PFH_TOKEN để ghép nối bằng mã; cài cups, brlaser, ptouch + dịch vụ systemd)
- macOS: cùng lệnh trên, chạy bằng user thường (launchd). Thêm máy in trong System Settings trước.
- Windows (PowerShell): `$env:PFH_SERVER=...; $env:PFH_TOKEN=...; .\install.ps1` (cài Python, SumatraPDF, Scheduled Task)
- Docker: `docker build -t pfh-agent agent/ && docker run -d --restart=always --device /dev/bus/usb -e PFH_SERVER=... -e PFH_TOKEN=... pfh-agent`

## Ghép nối bằng mã (không cần token)
Chạy installer chỉ với `PFH_SERVER` (bỏ `PFH_TOKEN`) — lệnh này không chứa bí mật, gửi cho ai cũng được:

    curl -fsSL https://hub/agent/install.sh | sudo PFH_SERVER=https://hub PFH_SHA256=<hash> sh

Installer cài xong sẽ chạy `pfh-agent pair`: máy hiện khung **Mã ghép nối: XXXX-XXXX**. Trên trang quản trị vào
**Thiết bị → Máy đang chờ ghép nối**, chọn máy và nhập mã (có hiệu lực 10 phút). Agent nhận token, ghi vào
cấu hình rồi installer mới bật dịch vụ. Nếu ghép nối lỗi, dịch vụ không được bật; chạy lại lệnh dưới.

Ghép nối thủ công / ghép lại: Linux `sudo pfh-agent pair [--server URL] [--name TÊN]` (`/usr/local/bin/pfh-agent` là script do root sở hữu: nó chạy phần ghép nối bằng user dịch vụ, không chạy mã trong `/opt/pfh-agent` bằng root khi cây đó thuộc user dịch vụ); macOS (không sudo)
`~/.pfh-agent/venv/bin/pfh-agent pair`; Windows: chạy
`%LOCALAPPDATA%\pfh-agent\Scripts\pfh-agent.exe pair` trong PowerShell). Server lấy từ `--server`, `PFH_SERVER`
hoặc cấu hình hiện có. Token được ghi (quyền 600) vào:
- Linux: `/etc/pfh-agent.env` (khoá `PFH_TOKEN`, đổi bằng `--env-file`/`PFH_ENV_FILE`)
- macOS: `~/Library/LaunchAgents/vn.printfarhome.agent.plist` (`EnvironmentVariables.PFH_TOKEN`)
- Windows: `%APPDATA%\pfh-agent.json` (khoá `token`, ACL chỉ user hiện tại/SYSTEM/Administrators)
- hoặc file JSON chỉ định bằng `--config`/`PFH_CONFIG` trên mọi hệ điều hành.

Các khoá khác trong file được giữ nguyên. Mã thoát: 0 thành công, 2 bị từ chối/hết hạn, 1 lỗi khác (mạng lỗi
được tự thử lại). Khi chạy tay, `pair` tự khởi động lại dịch vụ đã cài (`--no-service` để tắt).

**Quy tắc http://:** `http://` chỉ được chấp nhận khi đường truyền đã được xác thực: localhost/loopback
(`127.0.0.0/8`, `::1`), Tailscale (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`, tên `*.ts.net`). Địa chỉ `http://`
khác (kể cả LAN) bị từ chối bởi `pfh-agent`, `pfh-agent pair`, `install.sh` và `install.ps1`, trừ khi bạn chủ động
đặt `PFH_ALLOW_HTTP=1` (chỉ dùng trong LAN tin cậy; installer sẽ lưu cờ này vào cấu hình, JSON: `"allow_http": true`).

**Cửa sổ ghép nối:** với máy ngoài Tailscale/localhost, hub chỉ nhận yêu cầu ghép nối khi chủ máy đã mở ghép nối
trong trang quản trị; nếu chưa, hub trả 403 và `pfh-agent pair` in "Đang chờ chủ máy mở ghép nối… (tự thử lại)"
rồi thử lại mỗi 5 giây (429 thì giãn dần) cho tới hết 10 phút (thoát mã 2). Máy trong tailnet/loopback không cần
cửa sổ này.

## Chạy thủ công
    pip install ./agent
    pfh-agent --server https://hub --token XXXX

Cấu hình: cờ CLI > biến môi trường (`PFH_SERVER`, `PFH_TOKEN`, `PFH_ONLY_BROTHER`, `PFH_AUTO_SETUP`, `PFH_SUMATRA`)
> file JSON (`~/.config/pfh-agent.json` hoặc `%APPDATA%\pfh-agent.json`) > mặc định.

## Ghi chú
- Linux: cần root để `lpinfo` dò USB và `lpadmin` tạo hàng đợi. Không có root thì chỉ dùng hàng đợi CUPS có sẵn.
- Máy in laser (HL-/DCP-/MFC- dòng laser) không có driver riêng sẽ dùng driver chung brlaser; nếu in lỗi hãy cài driver chính hãng Brother.
- Windows: task chạy bằng user hiện tại (S4U, RunLevel Limited) lúc khởi động và lúc đăng nhập, không cần đăng nhập
  để agent chạy. **Giới hạn S4U: không có thông tin xác thực mạng; phiên S4U** không thấy máy in theo từng-user (máy in mạng/kết nối riêng của user);
  máy in USB/local dùng bình thường. Nếu không đăng ký được S4U/AtStartup (không có quyền Administrator) installer
  quay về chạy khi đăng nhập. Khổ B5 và "nhiều trang/tờ" chưa hỗ trợ trên Windows (bị bỏ qua, có ghi log).
- Máy in không có driver phù hợp (vd. dòng phun mực DCP-T/J, MFC-J/T, máy in nhãn không có driver ptouch) hiện trạng
  thái `no_driver` và agent không tạo hàng đợi; cài driver chính hãng Brother rồi agent sẽ tự nhận queue.
- Trạng thái job: agent lưu job_id -> job in cục bộ trong `state.json` (Linux: `$STATE_DIRECTORY`/`~/.local/state/pfh-agent`/`/var/lib/pfh-agent`;
  Windows: `%LOCALAPPDATA%\pfh-agent`) để sau khi khởi động lại vẫn hủy được / theo dõi tiếp job đã vào hàng đợi. Tên job CUPS có dạng `file.pdf [pfh:<job_id>]`.
- An toàn khi khôi phục job: trước khi hủy/theo dõi tiếp job đã lưu, agent xác minh job vẫn là của mình. CUPS: `lpq -l -P <queue>` phải thấy job mang tag `[pfh:<job_id>]` (job đã xong thì chỉ nhận trạng thái cuối từ `lpstat -W completed`); Windows: Sumatra in từ bản sao `pfh-<job_id>.pdf` nên chỉ giữ các spool id có `pDocument` chứa `pfh-<job_id>` (id spool bị tái dùng sau khi khởi động lại). Không xác minh được (hoặc chưa kịp ghi spool id) -> báo `failed` kèm "hãy kiểm tra máy in", không bao giờ in lại / hủy bừa. Entry trong `state.json` được dọn theo tuổi (JOB_TIMEOUT + 1 giờ, tính từ lúc lưu lần đầu) khi nạp; file hỏng thì cảnh báo và bắt đầu rỗng.
- Docker: `state.json` nằm trong container (mất khi tạo lại container, giống hàng đợi CUPS) nên job đang in không khôi phục được qua việc tạo lại container.
- USB trùng model: hàng đợi cũ không có serial chỉ khớp thiết bị cùng model khi chỉ có đúng MỘT thiết bị model đó; có ≥2 máy giống nhau thì mỗi máy được tạo hàng đợi riêng (URI có serial).
- Auto-setup: danh sách driver (`lpinfo -m`) được cache 30 phút; thiết bị lỗi được thử lại sau 10 phút.
- Windows cần SumatraPDF để in PDF im lặng.
- Khả năng máy in (`capabilities` trong mỗi máy in gửi lên hub): CUPS đọc từ `lpoptions -p Q -l` (Duplex, ColorModel, PageSize, InputSlot, BRResolution/Resolution), Windows từ `win32print.DeviceCapabilities`; cache 5 phút mỗi máy in.
- Tùy chọn in v2: agent chỉ áp dụng copies, collate, duplex, color, media, orientation, scaling (fit/actual/fill), quality, tray và bỏ qua mọi tùy chọn nằm trong `preprocessed` (hub đã xử lý trang/ n-up/ tỷ lệ tùy chỉnh trong PDF). Thiếu `scaling` thì dùng `fit_to_page` kiểu cũ. CUPS: `ColorModel=Gray` chỉ khi PPD có, `InputSlot` chỉ khi PPD liệt kê khay, chất lượng -> `print-quality=3|4|5` (+ `BRResolution`/`Resolution` gần nhất). Windows: `bin=<id>` chỉ khi id nằm trong capabilities; reverse/n-up/tỷ lệ tùy chỉnh/chất lượng/collate không hỗ trợ (hub xử lý trước).
- Chẩn đoán (`pfh_agent/diagnostics/`): khi hub gửi `{"type":"diagnose","request_id"}`, agent chạy các lệnh CHỈ-ĐỌC (sysfs/lsusb/lpstat/lpoptions/lpinfo/systemctl; macOS `system_profiler`; Windows PowerShell CIM/PnP/Get-Printer) trong thread, tối đa 50 s, rồi gửi `{"type":"diagnostics","request_id","report"}`. Gồm: có cắm USB thật không + cổng vật lý, giao diện máy in, xung đột usblp/ipp-usb/mã lỗi PnP, queue gắn đúng thiết bị (theo serial/cổng USB00x; mơ hồ thì nói rõ), driver đúng model/driver chung, queue bật/nhận lệnh, trạng thái (hết giấy, kẹt giấy, mở nắp, sắp hết mực, offline...), bộ in 2 mặt, quyền. Không bao giờ chạy lpadmin/cupsenable.
- Test: `python -m venv /tmp/v && /tmp/v/bin/pip install -e './agent[test]' && /tmp/v/bin/pytest agent/tests`
