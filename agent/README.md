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
- Máy in laser (HL-/DCP-/MFC- dòng laser) không có driver riêng sẽ dùng driver chung brlaser; nếu in lỗi hãy cài driver chính hãng Brother.
- Windows: task chạy bằng user hiện tại (S4U, RunLevel Limited) lúc khởi động và lúc đăng nhập, không cần đăng nhập
  để agent chạy. **Giới hạn S4U: không có thông tin xác thực mạng; phiên S4U** không thấy máy in theo từng-user (máy in mạng/kết nối riêng của user);
  máy in USB/local dùng bình thường. Nếu không đăng ký được S4U/AtStartup (không có quyền Administrator) installer
  quay về chạy khi đăng nhập. Khổ B5 và "nhiều trang/tờ" chưa hỗ trợ trên Windows (bị bỏ qua, có ghi log).
- Máy in không có driver phù hợp (vd. dòng phun mực DCP-T/J, MFC-J/T, máy in nhãn không có driver ptouch) hiện trạng
  thái `no_driver` và agent không tạo hàng đợi; cài driver chính hãng Brother rồi agent sẽ tự nhận queue.
- Trạng thái job: agent lưu job_id -> job in cục bộ trong `state.json` (Linux: `$STATE_DIRECTORY`/`~/.local/state/pfh-agent`/`/var/lib/pfh-agent`;
  Windows: `%LOCALAPPDATA%\pfh-agent`) để sau khi khởi động lại vẫn hủy được / theo dõi tiếp job đã vào hàng đợi. Tên job CUPS có dạng `file.pdf [pfh:<job_id>]`.
- USB trùng model: hàng đợi cũ không có serial chỉ khớp thiết bị cùng model khi chỉ có đúng MỘT thiết bị model đó; có ≥2 máy giống nhau thì mỗi máy được tạo hàng đợi riêng (URI có serial).
- Auto-setup: danh sách driver (`lpinfo -m`) được cache 30 phút; thiết bị lỗi được thử lại sau 10 phút.
- Windows cần SumatraPDF để in PDF im lặng.
- Test: `python -m venv /tmp/v && /tmp/v/bin/pip install -e './agent[test]' && /tmp/v/bin/pytest agent/tests`
