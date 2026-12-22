# Phím tắt iOS "In với Print Far Home"

Phím tắt này cho phép bấm **Chia sẻ** trong Zalo, Messenger, Ảnh, Tệp, Safari... rồi chọn "In với Print Far Home".
File được gửi lên hub, sau đó trang Print Far Home mở sẵn file đó để bạn chọn máy in và bấm In.

Apple không cho tạo sẵn file `.shortcut` có chữ ký, nên **chủ máy (admin) làm một lần** trên iPhone, rồi chia sẻ
link iCloud cho mọi người. Mỗi người chỉ cần dán mã cá nhân của mình khi cài. Làm theo sẵn mất khoảng 3 phút.

Tên hành động bên dưới theo iOS tiếng Việt. Nếu máy bạn hiển thị khác một chút, hãy tìm theo ô tìm kiếm của
ứng dụng Phím tắt (gõ vài chữ đầu).

## Phần A. Admin tạo phím tắt (làm một lần)

Cần: iPhone có ứng dụng **Phím tắt**, và địa chỉ hub, ví dụ `https://print.hdung7903.id.vn`.

### 1. Tạo phím tắt mới
1. Mở **Phím tắt** → bấm **+** (góc trên) → đặt tên **In với Print Far Home**.
2. Bấm biểu tượng **(i)** (Chi tiết) → bật **Hiển thị trong Bảng chia sẻ**.
3. Ở mục **Nhận**, chỉ chọn: **Tệp**, **Hình ảnh**, **PDF**, **URL**, **Văn bản**. Bỏ các loại khác.
4. Mục "Nếu không có đầu vào": chọn **Tiếp tục** (hoặc "Yêu cầu" nếu muốn), rồi bấm xong.

### 2. Hành động "Văn bản" chứa mã cá nhân
1. Thêm hành động **Văn bản**. Gõ tạm `MA_CA_NHAN` làm nội dung.
2. Đây sẽ là **Câu hỏi khi nhập** (Import Question): vào **(i) → Thiết lập → Câu hỏi khi nhập**, thêm câu hỏi cho hành động
   Văn bản này với nội dung: `Dán mã cá nhân từ trang Print Far Home`.
   Nhờ vậy khi người khác cài phím tắt, iOS sẽ hỏi họ dán mã của riêng họ, mã của bạn không bị lộ.
3. Thêm hành động **Đặt biến** (Set variable) đặt tên `Ma`, giá trị là "Văn bản" ở trên.
   (Admin có thể dán mã của chính mình vào lúc thử, nhưng **đừng chia sẻ link khi trong ô còn mã thật**: hãy thay lại
   thành `MA_CA_NHAN` hoặc để trống trước khi bấm Chia sẻ.)

### 3. Gửi tới hub bằng "Lấy nội dung của URL"
Phân biệt theo loại đầu vào bằng hành động **Nếu** (If), để xử lý file và link/văn bản khác nhau.

**Nhánh 1: nếu Đầu vào phím tắt là Tệp / Hình ảnh / PDF**
1. Thêm hành động **Nếu** → chọn **Đầu vào phím tắt** → điều kiện **là** → chọn **Tệp** (hoặc **Hình ảnh**/**PDF**).
   Nếu đầu vào có thể là nhiều loại, thêm hành động **Lấy loại** (Get Type of) trước và so sánh với `Tệp`/`Hình ảnh`.
2. Trong nhánh đó, thêm **Chuyển đổi hình ảnh** (Convert Image) sang **JPEG** nếu đầu vào là ảnh (ảnh HEIC của iPhone
   hub chưa đọc được; JPEG thì in tốt). Với PDF/Tệp bỏ qua bước này.
3. Thêm **Lấy nội dung của URL**:
   - URL: `https://print.hdung7903.id.vn/api/share`
   - Bấm **Hiện thêm**:
     - **Phương thức**: `POST`
     - **Tiêu đề**: thêm khoá `Authorization`, giá trị `Bearer ` + biến **Ma** (nhớ có dấu cách sau chữ Bearer)
     - **Nội dung yêu cầu**: `Biểu mẫu` (Form) → **Thêm trường mới** → loại **Tệp** → khoá `file` → giá trị **Đầu vào phím tắt**
       (hoặc ảnh đã chuyển đổi).

**Nhánh 2: Ngược lại (Otherwise): đầu vào là URL hoặc Văn bản**
1. Thêm **Lấy nội dung của URL** giống trên (cùng URL, POST, cùng tiêu đề Authorization).
2. **Nội dung yêu cầu**: `Biểu mẫu` → trường loại **Văn bản**:
   - Khoá `url` = **Đầu vào phím tắt** nếu đầu vào là URL, hoặc
   - Khoá `text` = **Đầu vào phím tắt** nếu là Văn bản (hub tự lấy link đầu tiên trong văn bản).
   Cách gọn: thêm cả hai khoá, `url` và `text`, cùng giá trị Đầu vào phím tắt; hub ưu tiên file, rồi `url`, rồi link trong `text`.
3. Hết nhánh: **Kết thúc Nếu**.

Gợi ý: nếu thấy rối, tạo hai phím tắt đơn giản (một cho File/Ảnh, một cho Link) cũng được, nhưng một phím tắt có "Nếu" là gọn nhất.

### 4. Mở trang xem trước
1. Sau "Lấy nội dung của URL" thêm **Lấy giá trị từ điển** (Get Dictionary Value): lấy **Giá trị** cho khoá `open_url`
   từ **Nội dung của URL**.
2. Thêm **Mở URL** với đầu vào là giá trị vừa lấy.
3. Bấm ▶ thử với một file. Safari mở trang Print Far Home với file đã sẵn sàng, bạn chọn máy in và bấm **In**.

Nếu hub trả lỗi (mã sai, link hết hạn...), phản hồi có trường `detail` (tiếng Việt). Có thể thêm **Nếu** kiểm tra
`detail` có giá trị thì **Hiển thị thông báo** với nội dung đó.

### 5. Chia sẻ phím tắt
1. Xoá mã thật khỏi hành động Văn bản (để `MA_CA_NHAN` hoặc để trống). Kiểm tra lại **Câu hỏi khi nhập** vẫn còn.
2. Trong danh sách Phím tắt, bấm **...** trên phím tắt → **Chia sẻ** → **Sao chép liên kết iCloud**.
   Link có dạng `https://www.icloud.com/shortcuts/xxxxxxxx...`.
3. Mở trang quản trị Print Far Home → **Cài đặt → Phím tắt iPhone** → dán link → Lưu.
   (Chỉ nhận đúng định dạng `https://www.icloud.com/shortcuts/...`.)

Từ đó nút **Cài phím tắt** trên trang **Thêm vào iPhone** của mọi người sẽ mở link này.

## Phần B. Người dùng (mỗi người, trên iPhone của mình)

1. Mở trang Print Far Home trên Safari, đăng nhập bằng mật khẩu chia sẻ chủ máy đưa.
2. Vào **Thêm vào iPhone** → bấm **Tạo mã cá nhân** → bấm **Sao chép mã**. (Mã chỉ hiện một lần.)
3. Bấm **Cài phím tắt** → **Thêm phím tắt**. iOS hỏi **"Dán mã cá nhân từ trang Print Far Home"** → dán mã đã sao chép → **Thêm**.
4. Dùng: ở Zalo/Messenger/Ảnh/Tệp bấm **Chia sẻ** → kéo xuống chọn **In với Print Far Home** → trang In mở ra với file đã sẵn sàng.
   Lần đầu iOS có thể hỏi cho phép phím tắt kết nối tới tên miền của hub: chọn **Cho phép**.

Mất iPhone hoặc đổi máy: vào **Thêm vào iPhone** → thu hồi mã cũ → tạo mã mới. Nếu chủ máy đổi hoặc tắt mật khẩu chia sẻ
thì mọi mã cá nhân của người dùng bị thu hồi và phải tạo lại.

## Xử lý sự cố
- **"Mã cá nhân không hợp lệ hoặc đã bị thu hồi"**: mã sai, thiếu chữ `Bearer ` (có dấu cách), hoặc đã bị thu hồi. Tạo mã mới và dán lại
  (Phím tắt → ... → Câu hỏi khi nhập, hoặc sửa hành động Văn bản).
- **Mã của admin không dùng được trên kênh người dùng** (và ngược lại): mã admin chỉ dùng được ở địa chỉ quản trị;
  người dùng thường nên tạo mã từ trang họ đăng nhập.
- **"Không hỗ trợ định dạng .heic"**: thêm bước **Chuyển đổi hình ảnh** sang JPEG như ở phần A.3.
- **File lớn bị từ chối**: giới hạn mặc định 50 MB.
- Mỗi người được tối đa 10 mã và 10 lần chia sẻ/nhập link mỗi phút.
