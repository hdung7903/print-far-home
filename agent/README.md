# Print Far Home — Agent

Chương trình nhỏ chạy trên máy cắm máy in Brother (USB hoặc mạng). Agent tự dò máy in, tự cấu hình,
kết nối ra hub qua WebSocket và in các file PDF hub gửi xuống.

## Cài đặt (lệnh thật được hiển thị trong giao diện web khi thêm agent)
- Linux (root): `PFH_SERVER=https://hub PFH_TOKEN=... sh install.sh`  (cài cups, brlaser, ptouch + dịch vụ systemd)
- macOS: cùng lệnh trên, chạy bằng user thường (launchd). Thêm máy in trong System Settings trước.
- Windows (PowerShell): `$env:PFH_SERVER=...; $env:PFH_TOKEN=...; .\install.ps1` (cài Python, SumatraPDF, Scheduled Task)
- Docker: `docker build -t pfh-agent agent/ && docker run -d --restart=always --device /dev/bus/usb -e PFH_SERVER=... -e PFH_TOKEN=... pfh-agent`

## Chạy thủ công
    pip install ./agent
    pfh-agent --server https://hub --token XXXX

Cấu hình: cờ CLI > biến môi trường (`PFH_SERVER`, `PFH_TOKEN`, `PFH_ONLY_BROTHER`, `PFH_AUTO_SETUP`, `PFH_SUMATRA`)
> file JSON (`~/.config/pfh-agent.json` hoặc `%APPDATA%\pfh-agent.json`) > mặc định.

## Ghi chú
- Linux: cần root để `lpinfo` dò USB và `lpadmin` tạo hàng đợi. Không có root thì chỉ dùng hàng đợi CUPS có sẵn.
- Máy in không có driver riêng sẽ dùng driver chung brlaser; nếu in lỗi hãy cài driver chính hãng Brother.
- Windows cần SumatraPDF để in PDF im lặng.
- Test: `python -m venv /tmp/v && /tmp/v/bin/pip install -e './agent[test]' && /tmp/v/bin/pytest agent/tests`
