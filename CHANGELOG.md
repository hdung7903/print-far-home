# Changelog

## v1.0.0 — bản đầu tiên

### Tính năng
- Tải file lên trình duyệt và in ra máy Brother cắm USB: PDF, Word, Excel, PowerPoint, ảnh, txt (tự chuyển sang PDF).
- Tuỳ chọn in: số bản, in 2 mặt (lật cạnh dài/ngắn), ngang/dọc, khổ giấy, chọn trang, chẵn/lẻ, nhiều trang/tờ,
  co giãn, chất lượng, khay giấy, in ngược; xem trước từng trang trước khi in.
- Hub chạy trên máy cắm máy in (Ubuntu/Debian, macOS, Windows hoặc Docker trên Linux); agent cho các máy khác.
- Tự dò máy Brother qua USB, tự tạo hàng in với driver phù hợp (brlaser / ptouch / IPP Everywhere), trang **Chẩn đoán**
  kiểm tra cắm USB, cổng, driver, hàng in, quyền.
- Hai kênh truy cập:
  - **Quản trị** (Tailscale hoặc `localhost:8081` / SSH tunnel): thiết bị, chẩn đoán, cài đặt, ghép nối, xem mọi job.
  - **In** (tên miền công khai): đăng nhập bằng mật khẩu chia sẻ, chỉ tải file, in và xem lịch sử của chính mình.
- Thêm máy in ở máy khác bằng **ghép nối mã** (không cần chép token), qua Tailscale hoặc tên miền HTTPS.

### Giới hạn đã biết
- Chưa chạy thử trên máy Brother thật và chưa chạy bộ cài Windows/macOS trên máy thật — rất mong báo cáo "Chẩn đoán".
- Docker chỉ hỗ trợ Linux (cần truy cập USB). Cổng quản trị Docker phải map vào `127.0.0.1` (xem README).
- Agent tin http tới dải `100.64.0.0/10` và tên `*.ts.net`; mạng CGNAT/Cloudflare WARP nên dùng HTTPS.
- Khi cửa sổ ghép nối đang mở (10 phút), yêu cầu ghép nối từ Internet vẫn có thể bị spam làm đầy hàng chờ
  (máy trong tailnet không bị ảnh hưởng).
- Để dành cho bản sau: cổng quản trị qua Unix socket, vé ghép nối dùng một lần.
