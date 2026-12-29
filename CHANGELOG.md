# Changelog

## Chưa phát hành
- **Quét virus bằng ClamAV (clamd qua TCP)**: mọi file được nhận (tải lên, dán link, Telegram, Chia sẻ) được quét bằng giao thức INSTREAM trước khi chuyển đổi hoặc giải nén; file trong file nén được quét từng file, một file nhiễm thì chặn cả file nén. Nhiễm: xoá file, báo 422 "File bị chặn vì có mã độc (<tên mẫu>). Không in file này.", ghi nhật ký `av_block` và gửi cảnh báo cho quản trị. Biến `CLAMD_HOST`, `CLAMD_PORT` (3310), `AV_MODE` = `off` | `warn` | `required` (mặc định `required` khi có `CLAMD_HOST`, ngược lại `off`), `AV_TIMEOUT`, `AV_CONCURRENCY`. clamd lỗi hoặc vượt `StreamMaxLength`: `required` từ chối (503, "Chưa quét virus được, thử lại sau ít phút."), `warn` cho qua và ghi `av_warn`. Trạng thái (bật/tắt, phiên bản, ngày cơ sở dữ liệu) hiện ở trang Thiết bị và trong chẩn đoán hub. Image hub không cài ClamAV; xem "Quét virus bằng ClamAV" trong `docs/huong-dan.md` để chạy `clamav/clamav:stable` riêng.
- **Chặn file chạy được theo nội dung**: MZ/PE, ELF, Mach-O (kể cả fat), `#!`, header `.lnk` và tên đuôi `.exe .scr .bat .cmd .ps1 .vbs .js .jse .hta .jar .apk .msi .lnk .iso .com .dll` (cả `hoa-don.pdf.exe`), cho file tải lên lẫn file trong file nén (một file chạy được thì chặn cả file nén). Thông báo 422 "File chạy được (exe, script…) không được phép in."
- **Làm sạch PDF**: PDF lưu trên hub và PDF gửi cho agent (kể cả khi không đặt tùy chọn, và PDF do LibreOffice tạo) bị gỡ /JavaScript, /JS, /OpenAction, /AA (tài liệu, trang, chú thích), /Launch, /SubmitForm, /ImportData, /GoToR, /GoToE, file đính kèm (/EmbeddedFiles, chú thích FileAttachment), /RichMedia và XFA bằng pypdf; nội dung trang giữ nguyên.
- Quét virus: hàng đợi `AV_CONCURRENCY` bằng asyncio (không chiếm luồng), hạn `AV_TIMEOUT` tính từ khi có chỗ quét và giới hạn mọi lần chờ socket; `Heuristics.Limits.Exceeded` coi là không quét được (422 "File quá lớn…", không báo `av_down`); cảnh báo `av_down` (tối đa 30 phút một lần) khi clamd không phản hồi; chẩn đoán cảnh báo CSDL cũ hơn 3 ngày; gỡ /AA của field cha của widget mồ côi.
- Upload định dạng `.exe` v.v. giờ trả 422 (trước đây 400 "Không hỗ trợ định dạng").

## v2.11.1
- **Bảo mật công cụ build agent**: nâng setuptools 84.2.1, wheel 0.48.0 (vá 3 cảnh báo Dependabot: wheel unpack path traversal, setuptools sdist/namespace_packages), ghim thêm packaging 26.4 (wheel mới cần). Agent lên 1.2.6 (mã agent không đổi, chỉ byte wheel đổi) nên các máy tự cập nhật.

## v2.11.0
- **Giao diện mới "tờ giấy là nhân vật chính"**: nền bàn xám lạnh, tờ giấy trắng bo 2 px có bóng, mực tím làm màu nhấn duy nhất (nút In, mục đang chọn, vòng focus), font Be Vietnam Pro (400/500/600) tự host (chỉ latin + vietnamese, woff2) và thang chữ 14/16/18/22/28/36. Trang In: chưa có file thì cả một tờ A4 giấy ô ly là nút chọn/thả file, dưới có ô dán link (nút Dán đọc bộ nhớ tạm khi trình duyệt cho phép) và dòng hạn mức còn lại; có file thì tờ xem trước lớn là chính, file là các tab cuộn ngang, thanh In cố định nằm liền trên thanh điều hướng, không còn đè nhau. Desktop: thanh trên thay cho cột icon, bên trái là bàn với tờ xem trước (có dải tờ nhỏ để chuyển nhanh), bên phải bảng 380 px có danh sách file, tùy chọn in hiện sẵn (không cần mở khung), tóm tắt và nút In dính đáy. Sau khi bấm In, tờ giấy trượt xuống rồi hiện màn theo dõi lệnh (bỏ trượt nếu máy bật giảm chuyển động). Màn đăng nhập là một tờ giấy giữa bàn; các trang quản trị chỉ đổi màu, font, bo góc và thanh điều hướng. Tóm tắt in viết dạng "4 tờ, in 2 mặt, đen trắng". Chữ trạng thái xanh/vàng đậm hơn để đạt độ tương phản AA. Chế độ tối tạm thời bị bỏ (chỉ còn giao diện sáng); viền ô nhập đậm hơn để đạt 3:1; nút Dán đọc bộ nhớ tạm và lấy luôn link (kể cả khi link nằm trong đoạn chữ), hiện gợi ý thay vì ẩn nút khi bị từ chối.

## v2.10.0
- **In file trong file nén**: nhận `.zip`, `.rar`, `.7z` (cả khi tải lên, dán link lẫn Chia sẻ/Telegram; link tên chung chung nhận ra nhờ nội dung file). Mỗi file in được bên trong (PDF, ảnh, Word, Excel...) thành một mục riêng như vừa tải lên; web báo "Đã giải nén N file từ ..., bỏ qua M (không in được)", Chia sẻ mở đủ các file và bot Telegram gửi tóm tắt rồi từng file (khoảng 1 tin/giây). Chỉ nhận đúng định dạng ZIP/RAR/7z (kiểm tra byte đầu file và cấu trúc ZIP; tar/cpio/zstd/ISO đổi tên thành .zip bị từ chối). Giải nén chạy trong tiến trình riêng bị giới hạn (không mạng, giới hạn bộ nhớ, dung lượng, tự dừng khi quá `ARCHIVE_TIMEOUT` mặc định 30 giây, tự thoát nếu hub tắt), chỉ giải nén một lần duy nhất cho cả file nén (không lặp lại cho từng file; nếu lần đọc này lỗi với 7z/RAR đặc thì thử đúng một lần nữa cho các file còn thiếu, trong 5 giây), có thêm hạn mức tổng số byte đã giải nén kể cả phần bị bỏ qua (`ARCHIVE_MAX_STREAM_MB`, mặc định gấp 4 lần tổng được giữ) để chặn file nén bom (vượt hạn mức thì giữ các file đã lấy được, phần còn lại ghi là bị bỏ qua), file nén tự giải nén .exe bị từ chối kèm hướng dẫn, hàng đợi giải nén tối đa 2 yêu cầu chờ, mỗi lúc chỉ một file nén trên cả hệ thống và một file nén mỗi người. Tối đa 1000 mục liệt kê, 30 file (trong đó tối đa 20 file Word/Excel...), tổng `ARCHIVE_MAX_TOTAL_MB` mặc định gấp đôi giới hạn một file, kiểm tra còn đủ chỗ trống trước khi giải nén, mỗi file giải nén tính vào giới hạn tốc độ tải lên. Chỉ lấy file thường, bỏ qua thư mục, symlink, hardlink, file nén lồng nhau, rác macOS/Windows (`__MACOSX`, `._*`, `.DS_Store`, `Thumbs.db`, `~$*`), không tin đường dẫn trong file nén; tên tiếng Việt NFD chuẩn hóa về NFC, hai file trùng tên thì thêm tên thư mục cha; thứ tự theo tên (0., 1., 2.1., 10.). File nén có mật khẩu báo rõ. Docker image cài thêm `libarchive-tools` (bsdtar).
- **Link OpenList**: link chia sẻ `/@s/...` và link trang file `/Files/...` (khi máy chủ OpenList cho khách xem) tải được qua API công khai; link trang cần đăng nhập báo cách lấy link "Sao chép liên kết" (`/d/...?sign=...`) hoặc dùng "Chia sẻ"; link chia sẻ thư mục hoặc có mật khẩu báo rõ.

## v2.9.1
- **Link `blob:` (Facebook, Messenger...)**: dán link `blob:`/`data:`/`file:`/`content:`/`filesystem:` (chỉ tồn tại trong trình duyệt/app trên máy người dùng) giờ báo ngay trên web, không gửi lên máy chủ, kèm cách làm: nhấn giữ → Lưu ảnh/Tải xuống rồi Chọn file, hoặc Chia sẻ → In với Print Far Home. Máy chủ cũng từ chối các link này với cùng thông báo.
- **Link bài/ảnh Facebook** (mọi tên con `facebook.com`/`fb.com` trừ `l.`/`lm.facebook.com`, `fb.watch`, `fb.me`; cả khi link khác chuyển hướng tới Facebook): báo cần đăng nhập Facebook kèm cách lưu ảnh, không gọi mạng. Ảnh `fbcdn.net` vẫn tải thẳng như cũ.

## v2.9.0
- **Nâng cấp web lên React 19, Vite 8, @vitejs/plugin-react 6**: Vite 8 dùng Rolldown/Lightning CSS nên build nghiêm ngặt hơn; không đổi giao diện hay hành vi.
  - Sửa cảnh báo CSS `Expected identifier but found "-"`: Tailwind quét nhầm regex `/[-:T]/` trong `ScanPage.tsx` thành class tuỳ ý `[-:T]`; viết lại thành `/-|:|T/g`.
  - Vite 8 khoá nhiều dev server cùng một dự án nên e2e thêm `--bypass-lock` cho các server vite song song.
  - CI (`ci.yml`, `e2e-real.yml`) dùng Node 24, cùng bản với stage `node:24-slim` trong Dockerfile (Vite 8 cần Node ≥ 20.19 hoặc ≥ 22.12); SHA action giữ nguyên. README web ghi thêm `--bypass-lock` khi chạy dev server thứ hai.
- **Dán link từ Zalo và Telegram**: link ảnh trong kênh Telegram công khai (`t.me/<kênh>/<số>`, `telegram.me`, kể cả `?single`, `?comment=`) được tải qua trang nhúng chính thức (HTML tối đa 512 KB, không theo chuyển hướng, chỉ nhận ảnh từ `cdn*.telesco.pe` / `cdn*.cdn-telegram.org` qua https, album chỉ lấy ảnh đúng tin nhắn, file tải về phải là JPEG/PNG/WebP), rồi đi qua đường ảnh sang PDF như thường. Tin chỉ có file/video/văn bản, link nhóm/chat riêng (`t.me/c/...`), link mời (`t.me/+...`, `joinchat`) hoặc link kênh trơn không gọi mạng và báo tiếng Việt cách xử lý (tải file về máy rồi Chọn file, hoặc chuyển tiếp cho bot Telegram).
- **Zalo/Messenger**: nhận thêm `zadn.vn` (và các tên con) và `cdn.fbsbx.com`; link mở trong ứng dụng (`zalo.me`, `chat.zalo.me`, `m.me`, `messenger.com`) báo rõ không phải file kèm cách lưu/chia sẻ; link hết hạn (403/404/410) báo riêng cho Zalo, Messenger, Telegram. Loại file vẫn nhận ra từ byte đầu khi máy chủ trả tên hoặc content-type chung chung.
- Ký cập nhật agent: `cryptography` trong `scripts/sign-requirements.txt` lên 51.0.1 (ghim hash), không đổi byte wheel.
- Ô "Dán link" ghi thêm Telegram (kênh công khai). Bổ sung kiểm thử cho các dạng link Google Drive (`open?id=`, `uc?id=`, `/file/d/<id>/view?usp=drive_link`).

## v2.8.0
- **Agent 1.2.5, cập nhật agent phải có chữ ký ed25519**: hub hoặc đường truyền bị chiếm cũng không đẩy được mã vào máy in.
  - Seed ký chỉ nằm trong GitHub Actions (environment `release`, chỉ cho tag `v*`); hub và VPS không giữ khóa. Workflow `release-agent.yml` build wheel tái lập được (job không có secret), rồi job ký (cài `cryptography` có ghim hash trước bước cầm seed) tạo `<wheel>.manifest.json` + `<wheel>.sig` và đưa lên GitHub release. `scripts/sign-wheel.py` fail closed: có khóa tin cậy mà thiếu seed hoặc seed không khớp thì thoát mã 1.
  - Chữ ký là ed25519 trên `pfh-agent-update-v1\n` + manifest `{name, version, sha256}` (tiền tố phân tách miền; manifest gắn phiên bản nên không phát lại bản cũ). Hub phát kèm `signed`, `manifest`, `signature` và phục vụ hai file trên cạnh wheel.
  - Agent nhúng khóa công khai trong `pfh_agent/update_keys.py` (danh sách, để xoay khóa; từ chối khóa bậc nhỏ) và kiểm bằng ed25519 thuần Python (không thêm phụ thuộc) trước khi cài; thiếu hoặc sai chữ ký, manifest không khớp tên/phiên bản/sha256 thì từ chối và ghi WARNING. Có chốt một chiều: lần chạy đầu với khóa không rỗng ghi dấu `signing_required`, sau đó bản không ký bị từ chối dù bản sau gửi danh sách khóa rỗng. Chẩn đoán có mục "Chữ ký cập nhật agent".
  - Docker build: khi có khóa tin cậy, `scripts/fetch-signed-wheel.py` tải wheel đã ký từ release, kiểm chữ ký và thay wheel build tại chỗ (lỗi thì build thất bại); khóa rỗng thì giữ hành vi cũ. Khóa công khai production đã nhúng trong agent; danh sách khóa rỗng vẫn chỉ kiểm SHA-256. Workflow chỉ chạy trên tag `v*`, job ký tự build lại wheel (công cụ build ghim hash) và từ chối ký nếu khác artifact; `PFH_ALLOW_UNSIGNED_BUILD=1` chỉ cho build kiểm thử của CI. Các bước thiết lập trong `docs/signed-updates.md`.

## v2.7.0
- **Hai link iCloud cho phím tắt iPhone**: ngoài "In file", chủ máy dán thêm link phím tắt "In link" ở Cài đặt → iPhone (`PUT /api/settings/shortcut-link-url`, cùng kiểm tra `https://www.icloud.com/shortcuts/<mã>`, có trong sao lưu/khôi phục). Trang Thêm vào iPhone hiện thêm nút "Cài phím tắt In link" cạnh "Cài phím tắt In file". `/api/me` trả thêm `shortcut_link_url`.
- **Hướng dẫn tự tạo phím tắt**: thêm nút "Mở app Phím tắt" (`shortcuts://create-shortcut`), chỉ hiện trên iPhone/iPad.
- **Đăng nhập passkey**: khi gợi ý tự điền của bàn phím lỗi (passkey cũ không còn trên máy chủ hoặc lỗi máy chủ), trang đăng nhập tự mở lại yêu cầu tự điền một lần sau khoảng 1,5 giây để bàn phím lại gợi ý passkey; không lặp vô hạn và không mở lại khi người dùng huỷ.
- **Kiểm thử**: thêm e2e passkey (Chromium, trình xác thực ảo CDP) chạy trên mock hub; mock hỗ trợ `/api/passkeys/*` khi đặt `MOCK_PASSKEYS=1`.
- **Cảnh báo không lặp lại sau mỗi lần triển khai lại**: thời điểm gửi cảnh báo (khóa `kind` + `subject`, cửa sổ 15 phút, hoặc 12 giờ cho mực/giấy sắp hết) được lưu trong SQLite (bảng `alert_dedupe`) nên khởi động lại hub không còn xóa trí nhớ chống trùng. Đường nóng vẫn dùng bộ nhớ; SQLite chỉ được đọc khi bộ nhớ chưa có khóa và chỉ ghi khi thật sự gửi cảnh báo; dòng hết hạn tự được dọn.
- **Chuyển ảnh sang PDF chạy trong tiến trình riêng, có thể bị dừng**: `_image_to_pdf` (PNG/JPEG/HEIC...) chạy bằng `python -m app.imagework` với giới hạn bộ nhớ (`RLIMIT_AS`, mặc định 3072 MB, biến `IMAGE_MAX_MEM_MB`) và thời gian chờ cứng (mặc định 60 giây, biến `IMAGE_TIMEOUT`); quá hạn thì cả nhóm tiến trình bị giết và dọn, không để lại tiến trình mồ côi. Giới hạn điểm ảnh và danh sách định dạng cho phép vẫn được áp dụng bên trong tiến trình con. Thông báo tiếng Việt khi quá thời gian ("Chuyển ảnh sang PDF quá lâu...") hoặc hết bộ nhớ ("File quá lớn để chuyển đổi").
- Bổ sung kiểm thử Pester 5 cho bộ cài Windows và kiểm tra SHA-256 SumatraPDF.
- Pin GitHub Actions theo commit SHA đầy đủ và bật Dependabot cập nhật Actions hằng tuần.

## v2.6.1
- **Thêm vào iPhone khi chủ máy chưa có link iCloud**: thay thông báo "Nhờ chủ máy..." bằng hướng dẫn tự tạo phím tắt ngay trên iPhone (5 bước), có nút chép sẵn địa chỉ `/api/share` và giá trị `Authorization: Bearer <mã>` của mã vừa tạo.
- **Web, iPhone**: lưới trang in dùng cột `minmax(0,1fr)` và phần tử con `min-width: 0`, nên không phần tử nào đẩy khung rộng hơn màn hình (khung bị cắt mép phải, thanh điều hướng dưới bị đẩy xuống). Thêm `?debug=layout`: lớp phủ đo bố cục ngay trên máy (kích thước viewport, vùng an toàn, phần tử rộng hơn màn hình), chỉ hiển thị, không gửi đi đâu.

## v2.6.0
- **Đăng nhập bằng passkey (Face ID / vân tay) trên trang in công khai**: đỡ phải nhớ mật khẩu chia sẻ khi đi xa nhà.
  - Cần `PUBLIC_URL=https://tên-miền` (không phải địa chỉ IP); trang quản trị trên tailnet không dùng passkey. `/api/whoami` trả `passkeys: true/false` cho trang in.
  - Người đã đăng nhập (bằng mật khẩu chung hoặc link mời) bấm "Lưu passkey" hoặc mở "Passkey của tôi" để thêm; lần sau bấm "Đăng nhập bằng passkey" (hoặc chọn passkey ở gợi ý tự điền của bàn phím). Passkey đăng nhập đúng danh tính đã tạo ra nó: người có tên (link mời) hay khách dùng mật khẩu chung.
  - Bắt buộc xác minh người dùng (Face ID / vân tay) và khóa lưu trên thiết bị (đăng nhập không cần gõ tên); challenge ngẫu nhiên 32 byte, dùng một lần, hết hạn sau 5 phút, đăng ký gắn với phiên đang đăng nhập; kiểm tra `sign_count` không lùi; mọi lỗi đăng nhập trả cùng một thông báo và tính vào giới hạn thử sai như `/api/login`; tối đa 20 passkey cho mỗi tài khoản.
  - Passkey của khách **mất hiệu lực** khi đổi hoặc tắt mật khẩu chia sẻ ("Thu hồi mọi phiên" cũng xóa passkey); passkey của người có tên mất khi người đó bị khóa, bị xóa hoặc bị thu hồi phiên.
  - Quản trị: trang Người dùng liệt kê và xóa passkey của từng người, và của khách dùng mật khẩu chung. Nhật ký quản trị ghi `passkey_register`, `passkey_login`, `passkey_login_fail`, `passkey_delete`, `passkey_rename`. Xem `docs/passkeys.md`.
  - Thêm phụ thuộc `webauthn` (py_webauthn) vào `server/requirements.txt`.
- **Web, trang in gọn và đẹp hơn**: sửa trang bị lệch ngang trên iPhone Safari (ô nhập dưới 16px làm Safari tự phóng to, ô ngày/chọn trong lưới không co lại được); ô nhập trên thiết bị cảm ứng luôn 16px, mọi trang có lưới an toàn chống tràn ngang. Màn hình chọn file trên điện thoại đổi thành "Chọn file để in" với nút lớn (ẩn gợi ý kéo thả / Ctrl+V), ô dán link xếp dọc vừa khít 320-430px. Trên máy tính chia hai cột (vùng thả file bên trái, máy in + dán link bên phải; sau khi chọn file thì danh sách bên trái, xem trước tờ giấy bên phải). Thanh trạng thái lệnh in vừa màn hình 320px.

## v2.5.5
- **Agent 1.2.4, Windows phát hiện hết giấy / hết mực** (chỉ đọc, không ảnh hưởng việc in):
  - Đọc trạng thái máy in mỗi **15 giây** trên Windows (cấu hình `status_poll` / `PFH_STATUS_POLL`, 5-600 giây; Linux/macOS vẫn 60 giây).
  - Ghép nhiều nguồn: `GetPrinter` Status, bit Status của các job đang xếp hàng (`EnumJobs`: hết giấy 0x40, cần người xử lý 0x400, offline 0x20, bị chặn 0x200), WMI `Win32_Printer` (`DetectedErrorState`, `ExtendedDetectedErrorState`, `ExtendedPrinterStatus`, `PrinterState`; lỗi hoặc treo quá 6 giây thì bỏ qua và thử lại sau 5 phút).
  - Thử nghiệm: hỏi thẳng máy in Brother qua USB bằng PJL `@PJL INFO STATUS` (chỉ ctypes, I/O overlapped giới hạn 3 giây, chỉ khi không có job nào đang in hay nằm trong hàng đợi; mở thiết bị thất bại là bình thường nên lùi dần 30 giây đến 10 phút, chỉ ghi INFO một lần). Chỉ bật tự động khi mã thiết bị IEEE-1284 (`CMD:`) của máy có PJL (HL-L2360D có; máy GDI như HL-1110 hay DCP-T không bao giờ); không đọc được mã thì tắt trừ khi `pjl_status=true`. Rất thưa: tối đa 30 phút/lần khi máy ổn, không hỏi khi máy đang ngủ, 2 phút/lần khi đã có sự cố, hỏi thêm ngay trước khi gửi job (tối đa 1,5 giây, tuần tự rồi mới chạy SumatraPDF), 60 giây sau job và khi chẩn đoán. Gặp I/O treo hoặc ghi quá giờ thì tự tắt PJL tới khi khởi động lại. Tắt hẳn bằng `pjl_status=false` / `PFH_PJL_STATUS=0`.
  - Chẩn đoán Windows có thêm dòng "Trạng thái PJL (giấy/mực) qua USB" hiện nguyên văn trả lời hoặc lý do không đọc được.
  - Thêm lý do `output-full` (khay ra giấy đầy) và `attention` (máy in cần được kiểm tra). Thêm `warning` (cảnh báo chưa xác minh, không chặn in, không báo Telegram). Hub cũ bỏ qua các lý do này và `stopped` chỉ đặt cho các lý do cũ. Reason bị xóa chỉ khi vắng 2 lần đọc liên tiếp và >= 60 giây (không báo lặp qua mỗi job); hub báo `toner-low` tối đa 12 giờ/lần. WMI: bảng `ExtendedDetectedErrorState` riêng (9 = cần bảo trì, không phải offline), bỏ `PrinterState`, cache 60 giây; chỉ xét job đầu hàng đợi hoặc job đang in.
- **Hub/web**: Trang Thiết bị hiện nhãn đỏ cho Hết giấy / Hết mực / Kẹt giấy / Mở nắp, nhãn vàng cho Sắp hết giấy / Sắp hết mực. Trang in và trang theo dõi lệnh in hiện rõ lý do máy in đang dừng ("Máy in đang hết giấy - job sẽ in khi có giấy"). Trạng thái cho người dùng thêm trường `problem`. Cảnh báo Telegram cho `output-full` và `attention` khi mới xuất hiện (dedupe như cũ).

## v2.5.4
- **Agent 1.2.3, in Windows nhanh và dễ chẩn đoán hơn**:
  - Job đang xếp sau lệnh in của người khác trong hàng đợi Windows hiện "Đang chờ N lệnh in khác trong hàng đợi Windows" (chỉ đếm số lệnh, không ghi tên tài liệu của người khác); khi tới lượt thì về "Đang in". Việc vào/ra trạng thái chờ gửi lên hub ngay, số N thay đổi mới bị giãn 10 giây.
  - Mỗi job ghi một dòng nhật ký `Job <tên> timing: sumatra_start→exit …, spool_seen …, left_queue …, total …` để xem trong "Nhật ký" trên web đoạn nào chậm. Chu kỳ kiểm tra job giảm 3 giây xuống 1 giây, kiểm tra ngay lần đầu và báo "Đã in xong" ngay khi job rời hàng đợi.
  - Không còn chồng tiến trình giám sát: chỉ một supervisor chạy tại một thời điểm (khóa `supervisor.lock`), sau mỗi lần tự cập nhật supervisor đó chạy lại đúng một worker. Nhật ký ghi thêm dòng `Process: pid=… ppid=…`. Lưu ý: trên Windows `pythonw.exe` trong venv là bộ chạy trung gian sinh thêm một tiến trình con, nên 4 tiến trình lồng nhau (task, launcher, supervisor, launcher, worker) có thể là bình thường.
  - Kiểm tra `SumatraPDF.exe` trước khi in (tên sản phẩm phải chứa SumatraPDF, không phải bộ cài đặt, dung lượng hợp lý; kết quả nhớ theo đường dẫn và thời gian sửa file). File hỏng báo lỗi rõ cách cài lại bản portable từ sumatrapdfreader.org hoặc chạy lại `install.ps1`; `install.ps1` bỏ qua file hỏng và tải bản portable 3.6.1 có SHA-256 cố định.

## v2.5.3
- **Xem nhật ký agent từ web** (agent 1.2.2): nút "Nhật ký" ở mỗi máy tính trong trang Thiết bị, và liên kết "Xem nhật ký" khi in thử lỗi. Hiện 300/1000 dòng cuối của `agent.log` (kèm `agent-console.log` nếu có), tô màu WARNING/ERROR, có Làm mới và Sao chép. Token và mã ghép nối được che; hub không lưu nhật ký. Xem `docs/CONTRACT-v9.md`.

## v2.5.2
- **In ảnh HEIC/HEIF của iPhone**: hub đọc trực tiếp ảnh `.heic`/`.heif` (nhận dạng theo nội dung file, kể cả khi thiếu đuôi hoặc sai đuôi), tự xoay theo EXIF, dùng chung giới hạn kích thước/pixel như ảnh khác. Không cần bước "Chuyển đổi hình ảnh" trong phím tắt nữa.
- **Phím tắt iPhone đơn giản hơn**: thay một phím tắt có nhiều nhánh "Nếu" bằng hai phím tắt nhỏ, mỗi cái 4 hành động ("In file" và "In link"). Viết lại `docs/ios-shortcut.md` và hướng dẫn ở trang Thêm vào iPhone cho khớp.

## v2.5.1
- **Bộ cài agent Windows không cần winget**: thiếu winget thì tự tải SumatraPDF 3.6.1 portable chính thức (kiểm tra SHA-256); chỉ đường dẫn có sẵn bằng `$env:PFH_SUMATRA` / `$env:PFH_PYTHON`; thông báo lỗi rõ cách khắc phục.
- **Agent 1.2.1, Windows không còn báo "thành công" giả**: SumatraPDF thoát mã 0 nhưng spooler không bao giờ thấy job thì in thử/in thường báo **lỗi** ("SumatraPDF không gửi được trang nào vào hàng đợi in của Windows - kiểm tra driver máy in"), thay vì "hoàn tất" sau 5 giây. Agent lấy mẫu spooler dày hơn ngay sau khi Sumatra thoát (job rất ngắn vẫn được thấy); job kẹt trong spooler vì lỗi / offline / hết giấy / cần xử lý hiện lý do ở trạng thái job.
- **Log agent Windows**: `%LOCALAPPDATA%\pfh-agent\agent.log` (xoay vòng 1 MB x 3, không ghi token), hiện đường dẫn trong Chẩn đoán.
- **Cảnh báo "Driver chung" (admin)**: máy in dùng class/generic driver (vd. "Brother Laser Type1 Class Driver") hiện nhãn vàng ở trang Thiết bị và Tổng quan kèm hướng dẫn cài driver chính hãng. Người dùng thường không thấy. Trường mới tuỳ chọn `driver_generic`/`driver_hint` (xem `docs/CONTRACT-v9.md`).
- **Kết quả "In thử"** hiện ngay ở trang Thiết bị (đang xử lý / xong / lỗi màu đỏ kèm thông báo) thay vì chỉ "đã gửi".

## v2.5.0
- **Test đầu-cuối với hub thật** (`scripts/e2e-real.sh`, workflow `E2E real hub` chạy tay hoặc khi gắn nhãn `e2e-real`): image hub production, agent cài bằng `install.sh` thật và ghép nối bằng mã thật, máy in Brother giả (CUPS + brlaser, ghi ra file) và `scanimage` giả kiểu brother4; Playwright 18 kịch bản trên iPhone (WebKit), Android (Chromium) và admin.
- **Sửa quét Brother (agent 1.2.0)**: chế độ quét có mặc định lồng ngoặc như `[24bit Color[Fast]]` (driver brother4) từng bị bỏ qua nên chỉ còn chế độ màu; nay đọc đúng xám / đen trắng.

## v2.4.0
- **In Excel/Word/PowerPoint tốt hơn**: chọn sheet và co giãn (vừa chiều ngang, một trang mỗi sheet, 100%, hoặc giữ nguyên file gốc — mặc định khi file có biểu đồ/hình), CSV sang bảng, nhiều slide mỗi trang; báo lỗi file có mật khẩu, chặn zip bomb, LibreOffice tắt macro, có thời gian chờ và giới hạn song song.
- **Quản lý hàng chờ (admin)**: tạm dừng/tiếp tục từng máy in ở hub (job vẫn xếp hàng, người dùng thấy "Tạm dừng"), sắp xếp lên/xuống, hủy cả hàng chờ, chuyển job sang máy in khác tương thích, thử lại job lỗi (giữ file tối đa 7 ngày). Người dùng thấy "Đang chờ: thứ N" cho job của mình.
- **Lịch sử có lọc và xuất CSV** (UTF-8 BOM, chống formula injection) và thống kê theo người trong tháng ở Tổng quan. Chi tiết: `docs/CONTRACT-v8.md`.
- **Quét tài liệu**: quét từ máy in đa năng Brother (USB) ngay trên iPhone, nhận PDF/JPEG. Agent Linux/macOS dùng SANE (`scanimage`, gói `sane-utils`), Windows chưa hỗ trợ. Trang "Quét" (nguồn giấy, màu, độ phân giải, định dạng), tải về / chia sẻ / in bản này; giữ 24 giờ; chính sách `allow_scan` (người có tên, mặc định tắt: admin phải cho phép; người được phép quét được mọi thứ trên mặt kính/khay máy quét) và `guest_allow_scan` (khách, mặc định tắt). Xem `docs/CONTRACT-v8.md`.
- **Bảo mật in Office**: CSV luôn thành văn bản (không công thức); xlsx ghi lại chỉ giữ giá trị (công thức không có giá trị lưu sẵn thành ô trống); bỏ liên kết ngoài trong docx/xlsx/pptx, LibreOffice không có mạng (proxy chết, và `unshare -rn`/`bwrap` nếu môi trường cho phép), giới hạn bộ nhớ (`SOFFICE_MAX_MEM_MB`, mặc định 2048) và xử lý openpyxl trong tiến trình riêng; bảng quá 1.000.000 ô in nguyên bản.

## v2.3.0
- **Trạng thái máy in**: agent đọc mức mực/drum và trạng thái (hết giấy, kẹt giấy, nắp mở, ngoại tuyến) qua IPP của CUPS hoặc cờ win32print; trang Thiết bị hiện thanh mức, trang In cảnh báo khi máy có sự cố; thông báo Telegram khi chuyển sang trạng thái lỗi.
- **Thông báo đẩy (Web Push)**: in xong/lỗi/được duyệt/bị từ chối báo về iPhone (PWA trên Màn hình chính, iOS 16.4+) và Android; admin nhận lệnh chờ duyệt và cảnh báo máy in. VAPID tự sinh, chỉ gửi tới dịch vụ push đã biết (chống SSRF).
- **Agent tự quay về bản cũ**: bản mới lỗi khởi động quá 3 lần thì cài lại wheel trước đó, chặn bản lỗi 24 giờ và báo về hub (cần đã có một lần cập nhật trước đó để có wheel cũ).
- CI GitHub Actions (server, agent, web, shell); hướng dẫn sử dụng `docs/huong-dan.md`; HEAD cho `/`, `/sw.js`, manifest.

## Unreleased (v2) — sửa lỗi bảo mật
- Review PR #3 (v2.2): installer Linux không để root chạy mã user dịch vụ ghi được (dựng lại venv bằng root, launcher root-owned, `PFH_NO_AUTO_UPDATE=1` lúc cài thì không chown);
  bot token không còn lọt vào log httpx; sao lưu có chữ ký HMAC, allowlist settings, dry-run và xác nhận file ngoài; kiểm tra số trong file sao lưu;
  offset Telegram lưu bền và nút "In ngay" idempotent; giới hạn tốc độ token cá nhân / nút Telegram; audit giới hạn 50 000 dòng.
- Token admin gắn với mật khẩu hiện tại (`pw_fp`): đổi `APP_PASSWORD` thu hồi session và mã cá nhân admin.
  Mã cá nhân admin tạo trước bản này bị thu hồi một lần — tạo lại trong Cài đặt. Nếu không đặt `SECRET_KEY`,
  hub tự sinh và lưu ở `DATA_DIR/secret_key` để session và mã không mất sau khi khởi động lại.
- Link handoff bị chặn (trình duyệt đang đăng nhập người khác) không bị tiêu: mở lại sau khi đăng xuất/tab riêng tư.
  Phím tắt iPhone của khách mở trong chính trình duyệt đã tạo mã vẫn hoạt động.
- Kiểm tra Origin chấp nhận host của `PUBLIC_URL` (proxy đổi Host mà không gửi `X-Forwarded-Host`).
- Link chuyển giao (handoff) và link mời không còn thay phiên đăng nhập của người khác (409/`switch=blocked`).
- `CLOUDFLARED_IPS`: giới hạn các peer cloudflared được tin `CF-Connecting-IP` ở chế độ tunnel.
- Cổng quản trị bắt buộc dùng cột Gateway của `/proc/net/route` (`bridge_gateways`); không hỗ trợ macvlan/ipvlan.
- Chặn `::/96`, `::ffff:0:0:0/96` (SIIT), `fec0::/10`, `64:ff9b:1::/48` khi nhập link; host không phân giải được trả 400 thay vì 500.
- Làm sạch hostname trong cảnh báo ghép nối.
- Link mời `GET /i/<token>` không còn tiêu hao lượt dùng (chat app xem trước link); trang web gọi `POST /api/invites/redeem`.
- Khách dùng chung một nhóm giới hạn nhập link; khách không được tạo mã cá nhân; giới hạn toàn cục 30 link/phút và 3 lượt tải đồng thời.
- Hub không xoá file của job khi chuyển trạng thái không xảy ra; agent không tải được file job đang chờ duyệt.
- PWA share target bỏ qua yêu cầu từ trang khác; link được chia sẻ phải xác nhận ("Nhập link này?") trước khi nhập.
- Chống CSRF (Sec-Fetch-Site / Origin) cho yêu cầu ghi dùng cookie; `frame-ancestors 'none'` và `X-Frame-Options: DENY` cho trang HTML.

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
