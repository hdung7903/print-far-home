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

### Quét virus bằng ClamAV

Hub quét mã độc **mọi file được nhận**, dù đến từ tải lên trực tiếp, dán link, bot Telegram hay Chia sẻ, **trước** khi chuyển đổi hoặc giải nén. Với file nén, hub quét cả file nén lẫn từng file bên trong; chỉ cần một file nhiễm thì cả file nén bị chặn. File nhiễm bị xoá ngay, người gửi thấy "File bị chặn vì có mã độc (<tên mẫu>). Không in file này.", hub ghi nhật ký (hành động `av_block`) và gửi cảnh báo Telegram/push cho quản trị.

Hub không cài ClamAV trong image. ClamAV chạy ở một container riêng (`clamav/clamav:stable`), hub nói chuyện với nó qua TCP (giao thức INSTREAM của `clamd`).

**Chạy clamd cạnh hub trên Coolify**

1. Trong cùng project/environment với hub, thêm một resource mới: **Docker Image** `clamav/clamav:stable`, đặt tên dễ nhớ, ví dụ `clamav`. Không mở cổng ra ngoài (không gắn domain, không publish cổng 3310); hub và clamd phải ở **cùng mạng Docker** (cùng destination/network trong Coolify, chọn "Connect to Predefined Network" cho cả hai nếu cần).
2. Thêm volume bền vững gắn vào `/var/lib/clamav` để khỏi tải lại cơ sở dữ liệu mẫu virus (khoảng 300 MB) mỗi lần khởi động lại.
3. Cấp tối thiểu khoảng **1,2 GB RAM** cho container (clamd nạp toàn bộ cơ sở dữ liệu vào bộ nhớ; còn dư thì cập nhật cơ sở dữ liệu mượt hơn). Lần chạy đầu mất vài phút để tải mẫu và nạp, healthcheck xanh khi clamd sẵn sàng.
4. Đặt biến môi trường cho container clamav: `CLAMD_CONF_StreamMaxLength=100M`, `CLAMD_CONF_MaxFileSize=100M`, `CLAMD_CONF_MaxScanSize=400M`, `CLAMD_CONF_AlertExceedsMax=yes` (clamd báo `Heuristics.Limits.Exceeded` thay vì trả "OK" khi file vượt giới hạn; hub coi đó là **không quét được**, không phải mã độc: 422 "File quá lớn…" ở chế độ `required` (không gửi cảnh báo máy quét hỏng vì clamd vẫn chạy), cho qua kèm cảnh báo `av_warn` ở `warn`), và nếu máy ít RAM thì `CLAMD_CONF_ConcurrentDatabaseReload=no` (khi cập nhật mẫu virus clamd không nạp bản thứ hai song song, đỡ gấp đôi RAM; đổi lại quét bị chờ vài giây lúc nạp). `StreamMaxLength` phải **lớn hơn hoặc bằng** `MAX_UPLOAD_MB` của hub (mặc định hub 50 MB, clamd mặc định 25 MB nên bắt buộc tăng); file vượt giới hạn này bị clamd từ chối và hub coi là **không quét được** (chặn, không bao giờ coi là sạch). Lưu ý: khi một file *bên trong* file nén vượt `MaxFileSize`/`MaxScanSize`, nếu không bật `AlertExceedsMax` thì clamd vẫn trả "OK" mà không quét hết (hub bù lại bằng cách quét riêng từng file đã giải nén); khi đã bật thì cả file nén bị chặn với thông báo "File quá lớn…".
5. Trong biến môi trường của **hub**, đặt `CLAMD_HOST` bằng tên container trong mạng Docker (xem tên nội bộ của resource trên Coolify, thường dạng `<uuid>` hoặc tên bạn đặt) và, nếu cần, `CLAMD_PORT=3310`, rồi triển khai lại hub.

Lưu ý vận hành:
- Lần khởi động đầu clamd cần vài phút để nạp mẫu virus; trong thời gian đó, ở chế độ `required`, mọi lần tải lên trả 503 "Chưa quét virus được, thử lại sau ít phút." cho tới khi clamd sẵn sàng.
- Mỗi lần cập nhật mẫu, clamd mặc định nạp CSDL mới song song với bản cũ nên RAM tạm thời gấp đôi; đặt `CLAMD_CONF_ConcurrentDatabaseReload=no` nếu máy ít RAM.
- Khi clamd không phản hồi, hub gửi cảnh báo "Máy quét virus không phản hồi: ..." cho quản trị (tối đa một lần mỗi 30 phút); chẩn đoán hub cảnh báo nếu CSDL mẫu cũ hơn 3 ngày.
- File văn bản (.txt, .csv) bắt đầu bằng `MZ` hoặc `#!` bị từ chối vì trông như file chạy được.

Tương đương bằng docker compose:

```yaml
services:
  clamav:
    image: clamav/clamav:stable
    restart: unless-stopped
    environment:
      CLAMD_CONF_StreamMaxLength: 100M
      CLAMD_CONF_MaxFileSize: 100M
      CLAMD_CONF_MaxScanSize: 400M
      CLAMD_CONF_AlertExceedsMax: "yes"
    volumes:
      - clamav-db:/var/lib/clamav
  hub:
    environment:
      CLAMD_HOST: clamav
volumes:
  clamav-db:
```

**Biến môi trường của hub**

| Biến | Mặc định | Ý nghĩa |
| --- | --- | --- |
| `CLAMD_HOST` | (trống) | Tên máy hoặc IP của clamd. Để trống thì không quét. |
| `CLAMD_PORT` | `3310` | Cổng TCP của clamd. |
| `AV_MODE` | `required` nếu có `CLAMD_HOST`, ngược lại `off` | `off`: không quét. `warn`: quét, nếu clamd lỗi thì vẫn cho qua nhưng ghi nhật ký cảnh báo (`av_warn`). `required`: quét, nếu clamd lỗi thì từ chối file với "Chưa quét virus được, thử lại sau ít phút." (HTTP 503) và xoá file. File nhiễm luôn bị chặn ở `warn` và `required`. |
| `AV_TIMEOUT` | `120` | Số giây tối đa cho mỗi lần quét. |
| `AV_CONCURRENCY` | `4` | Số lần quét chạy song song tối đa. |

Quản trị xem trạng thái ở **Thiết bị** ("Quét virus: bật/tắt", phiên bản clamd, ngày cơ sở dữ liệu mẫu hoặc lỗi kết nối) và trong **Chẩn đoán** của máy cục bộ. Nên đặt cảnh báo nếu cơ sở dữ liệu quá cũ: container clamav tự chạy `freshclam` mỗi ngày.

Ngoài ClamAV, hub luôn chặn file chạy được theo **nội dung** (không tin đuôi file): MZ/PE (.exe, .dll), ELF, Mach-O, script bắt đầu bằng `#!`, lối tắt Windows `.lnk`, cùng tên có đuôi `.exe .scr .bat .cmd .ps1 .vbs .js .jse .hta .jar .apk .msi .lnk .iso .com .dll` (kể cả dạng `hoa-don.pdf.exe`), trong cả file tải lên lẫn file trong file nén, với thông báo "File chạy được (exe, script…) không được phép in." Mọi PDF lưu trên hub và PDF gửi tới máy in đều được gỡ nội dung chủ động (JavaScript, tự chạy khi mở, Launch, SubmitForm, ImportData, GoToR/GoToE, file đính kèm, RichMedia, XFA); nội dung các trang giữ nguyên.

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
