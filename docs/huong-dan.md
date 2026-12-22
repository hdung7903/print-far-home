# Hướng dẫn sử dụng Print Far Home

## Dành cho chủ hệ thống

### Cài hub trên Coolify

Tạo ứng dụng từ repo, chọn build pack Dockerfile, đặt cổng 8000 và gắn domain HTTPS. Khai báo `APP_PASSWORD`, `SECRET_KEY`, `PUBLIC_URL` đúng domain và `ENABLE_LOCAL_AGENT=false` nếu máy in ở nhà. Tạo volume bền vững gắn vào `/data`. Đặt `FORWARDED_ALLOW_IPS` theo địa chỉ proxy Coolify; cấu hình Cloudflare theo hướng dẫn trong README. Không đưa cổng quản trị 8001 ra Internet.

### Ghép máy ở nhà

Trên máy tính cắm máy in, mở **Thiết bị → Thêm máy → Ghép nối bằng mã**. Chạy lệnh cài agent hiển thị trên trang. Agent in mã ghép nối; nhập mã trên web và duyệt yêu cầu. Mã hết hạn sau 10 phút. Sau đó mở **Chẩn đoán** để kiểm tra USB, dịch vụ in, hàng đợi và driver.

### Người dùng và link mời

Mở trang quản trị **Mọi người** để xem, sửa, tạm khóa hoặc xóa người dùng. Tạo link mời cho người mới, đặt số lượt và thời hạn rồi gửi link riêng cho họ. Có thể thu hồi link và thu hồi phiên đăng nhập của từng người.

### Chính sách in và duyệt

Trong **Cài đặt**, mục chính sách in cho phép đặt in đen trắng, in hai mặt mặc định, giới hạn số bản, số trang mỗi job, giờ in và hạn mức trang ngày. Bật ngưỡng duyệt để job vượt số trang phải chờ chủ duyệt. Duyệt hoặc từ chối job trong trang quản trị.

### Telegram

Để bật bot, mở Telegram và nhắn `@BotFather`, dùng `/newbot`, làm theo hướng dẫn và sao chép token. Dán token trong **Cài đặt → Telegram** và lưu. Có thể cấu hình chat nhận cảnh báo rồi dùng nút thử thông báo. Người dùng liên kết tài khoản bằng cách chọn **Kết nối Telegram** trên web, mở bot và gửi lệnh `/start` kèm mã mà web cung cấp. Bot hỗ trợ nhận file để gửi in; job chờ duyệt sẽ báo kết quả qua Telegram.

### Sao lưu, khôi phục và cập nhật agent

Sao lưu volume `/data` định kỳ và giữ bản sao ở nơi an toàn. Khi khôi phục, dừng hub, phục hồi dữ liệu vào volume đó rồi khởi động lại hub.

Agent tự cập nhật khi hub cung cấp phiên bản mới. Để tắt, đặt `PFH_NO_AUTO_UPDATE=1` trong `/etc/pfh-agent.env` trên Linux, hoặc dùng cờ `--no-auto-update` hay đặt `auto_update` thành `false` trong cấu hình agent.

## Dành cho người dùng

### iPhone

Cách đơn giản là mở link Print Far Home trong Safari, đăng nhập và chọn file để in. Có thể tạo Shortcut mở trang in và thêm Shortcut vào màn hình chính. Trong Zalo, Messenger hoặc Drive, dùng **Chia sẻ** rồi chọn Print Far Home nếu ứng dụng có trong danh sách. Nếu không thấy, sao chép link của file, mở trang in và dán link vào ô nhập link.

### Android

Mở Print Far Home bằng Chrome, đăng nhập rồi chọn **Cài đặt ứng dụng** hoặc **Thêm vào màn hình chính** để cài PWA. Trong ứng dụng hỗ trợ, bấm **Chia sẻ** và chọn Print Far Home. Nếu không có, sao chép link file, mở ứng dụng Print Far Home và dán link vào trang in.

### In qua Telegram

Mở bot đã được chủ hệ thống cấu hình, gửi `/start` cùng mã liên kết lấy từ trang Print Far Home. Sau khi liên kết, gửi tài liệu cho bot. Bot cho xem trước và chọn tùy chọn trước khi gửi; nếu chính sách yêu cầu duyệt, bot sẽ báo khi job được xử lý.

### Quyền riêng tư của file in

File của job đã in xong hoặc bị huỷ được xoá ngay. File của job **lỗi** được giữ **24 giờ** để quản trị có thể bấm in lại, sau đó bị xoá tự động (không in lại được nữa, khi đó hãy tải file lên lại).
