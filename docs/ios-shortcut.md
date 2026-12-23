# Phím tắt iOS "In với Print Far Home"

Bấm **Chia sẻ** trong Zalo, Messenger, Ảnh, Tệp, Safari... rồi chọn phím tắt: file được gửi lên hub và trang
Print Far Home mở sẵn file đó để bạn chọn máy in và bấm In. Ảnh HEIC của iPhone được hub đọc trực tiếp, không cần
bước chuyển đổi.

Apple không cho tạo sẵn file `.shortcut` có chữ ký, nên **chủ máy (admin) làm một lần** hai phím tắt nhỏ (mỗi cái 4 hành động),
rồi chia sẻ link iCloud. Mỗi người chỉ cần dán mã cá nhân của mình khi cài. Mất khoảng 5 phút.

Mỗi hành động ghi tên tiếng Việt kèm tên tiếng Anh trong ngoặc. Nếu máy hiển thị khác, gõ vài chữ vào ô tìm kiếm hành động.

Hub: `https://print.hdung7903.id.vn` (thay bằng địa chỉ của bạn).

## Phần A. Admin tạo hai phím tắt (làm một lần)

### Phím tắt 1: "In file"
Mở **Phím tắt (Shortcuts)** → **+** → đặt tên **In file**. Bấm **(i)** (Chi tiết / Details):
- Bật **Hiển thị trong Bảng chia sẻ (Show in Share Sheet)**.
- **Nhận (Receive)**: chỉ chọn **Tệp (Files)**, **Hình ảnh (Images)**, **PDF**.

Thêm đúng 4 hành động:
1. **Văn bản (Text)**: gõ `MA_CA_NHAN`.
   Rồi vào **(i) → Thiết lập (Setup) → Câu hỏi khi nhập (Import Questions)**, thêm câu hỏi cho hành động này:
   `Dán mã cá nhân từ trang Print Far Home`. Nhờ vậy mỗi người dán mã riêng của họ, mã của bạn không bị lộ.
2. **Lấy nội dung của URL (Get Contents of URL)**:
   - URL: `https://print.hdung7903.id.vn/api/share`
   - Bấm **Hiện thêm (Show More)**:
     - Phương thức (Method): **POST**
     - Tiêu đề (Headers): khoá `Authorization`, giá trị `Bearer ` (có dấu cách) rồi chèn biến **Văn bản (Text)** của bước 1
     - Nội dung yêu cầu (Request Body): **Biểu mẫu (Form)** → **Thêm trường mới (Add new field)** → loại **Tệp (File)**,
       khoá `file`, giá trị **Đầu vào phím tắt (Shortcut Input)**
3. **Lấy giá trị từ điển (Get Dictionary Value)**: lấy **Giá trị (Value)** cho khoá `open_url` từ **Nội dung của URL (Contents of URL)**.
4. **Mở URL (Open URLs)**: đầu vào là kết quả bước 3.

### Phím tắt 2: "In link"
Làm giống hệt (có thể **Nhân đôi / Duplicate** phím tắt 1 rồi sửa), chỉ khác:
- **Nhận (Receive)**: chỉ chọn **URL** và **Văn bản (Text)**.
- Ở bước 2, trường biểu mẫu có loại **Văn bản (Text)** (không phải Tệp), khoá `text`, giá trị **Đầu vào phím tắt (Shortcut Input)**.

Hub tự lấy link đầu tiên trong `text`, và khi đầu vào là URL thì nó cũng tự thành văn bản nên dùng chung khoá `text` được
(hub ưu tiên: file, rồi khoá `url`, rồi link trong `text`).

Thử: bấm ▶ hoặc chia sẻ một file/link thật. Safari mở Print Far Home với file đã sẵn sàng.

### Chia sẻ
1. Trước khi chia sẻ, **ở CẢ HAI phím tắt** ("In file" và "In link", vì "In link" nhân bản từ "In file" nên mang theo mã của bạn): **xoá mã thật** khỏi hành động Văn bản (để `MA_CA_NHAN`) và kiểm tra **Câu hỏi khi nhập** vẫn còn. Nếu quên, mã cá nhân của bạn sẽ lộ cho mọi người nhận link.
2. Trong danh sách phím tắt bấm **...** → **Chia sẻ (Share)** → **Sao chép liên kết iCloud (Copy iCloud Link)**.
   Link có dạng `https://www.icloud.com/shortcuts/xxxxxxxx`.
3. Trang quản trị Print Far Home → **Cài đặt → iPhone → Phím tắt iPhone** → dán link của phím tắt **In file** vào ô "In file" và
   link của phím tắt **In link** vào ô "In link" → Lưu từng ô. (Chỉ nhận đúng dạng `https://www.icloud.com/shortcuts/<mã>`;
   hub lưu hai link riêng: `shortcut_url` và `shortcut_link_url`, cả hai nằm trong sao lưu/khôi phục.)
   **Lưu ý bảo mật**: chỉ dán link phím tắt có hỏi mã cá nhân khi cài (mã nhập lúc cài, không nằm sẵn trong phím tắt). Không chia sẻ phím tắt tự tạo theo hướng dẫn tự làm trên trang Thêm vào iPhone vì nó chứa mã của bạn.
4. Trang **Thêm vào iPhone** của người dùng hiện hai nút "Cài phím tắt In file" và "Cài phím tắt In link"; ô nào để trống thì nút đó ẩn.

## Phần B. Người dùng (trên iPhone của mình)

1. Mở trang Print Far Home bằng Safari, đăng nhập bằng mật khẩu chia sẻ chủ máy đưa. (Chủ máy phải đặt mật khẩu chia sẻ
   trước ở trang quản trị **Cài đặt**.)
2. Vào **Thêm vào iPhone** → **Tạo mã cá nhân** → **Sao chép mã** (mã chỉ hiện một lần).
3. Bấm **Cài phím tắt** → **Thêm phím tắt**. Khi iOS hỏi **"Dán mã cá nhân từ trang Print Far Home"**, dán mã → **Thêm**.
   Làm tương tự cho phím tắt **In link** (dán cùng mã).
4. Dùng: bấm **Chia sẻ** trong ứng dụng → chọn **In file** (ảnh, PDF, tệp) hoặc **In link** (link, văn bản có link).
   Lần đầu iOS hỏi cho phép kết nối tới tên miền của hub: chọn **Cho phép (Allow)**.

Mất iPhone hoặc đổi máy: vào **Thêm vào iPhone** → thu hồi mã cũ → tạo mã mới. Nếu chủ máy đổi hoặc tắt mật khẩu chia sẻ
thì mọi mã cá nhân bị thu hồi và phải tạo lại.

## Xử lý sự cố
- **"Mã cá nhân không hợp lệ hoặc đã bị thu hồi"**: mã sai, thiếu chữ `Bearer ` (phải có dấu cách sau Bearer), hoặc đã bị thu hồi.
  Tạo mã mới rồi sửa hành động Văn bản (hoặc cài lại phím tắt).
- **Mã admin** chỉ dùng được ở địa chỉ quản trị; người dùng thường tạo mã từ trang họ đăng nhập.
- **File lớn bị từ chối**: giới hạn mặc định 50 MB.
- **Không thấy gì xảy ra / lỗi khó hiểu**: hub trả lỗi dạng `{"detail": "..."}` bằng tiếng Việt. Muốn thấy lỗi, thêm sau bước 2
  hành động **Lấy giá trị từ điển** cho khoá `detail` rồi **Hiển thị thông báo (Show Notification)** với giá trị đó
  (có thể bọc trong **Nếu (If)** "có giá trị").
- Mỗi người tối đa 10 mã và 10 lần chia sẻ/nhập link mỗi phút.
- **Đừng chia sẻ lại phím tắt đã cài** trên máy mình: mã cá nhân bạn dán lúc cài nằm trong đó. Muốn gửi cho người khác, đưa link gốc của chủ máy.
- **Chọn nhiều ảnh một lúc** thì chỉ ảnh đầu tiên được gửi. Mỗi lần chia sẻ một ảnh (hoặc gộp thành PDF trước).
