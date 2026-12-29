# Hệ thống thiết kế "tờ giấy là nhân vật chính"

Nguồn token: `web/src/styles/tokens.css` (biến CSS), nối vào Tailwind ở `web/tailwind.config.js`. Màu là kênh RGB
(`rgb(var(--ink) / <alpha>)`) nên dùng được `bg-graphite/40`. Chưa có chế độ tối.

## Token
| Tên | Giá trị | Dùng cho |
|---|---|---|
| desk | #E4E7EB | nền ứng dụng (mặt bàn xám lạnh) |
| paper | #FFFFFF | tờ giấy, bảng, thanh trên/dưới |
| graphite | #23272E | chữ chính |
| pencil / pencil-deep | #6B7280 / #4B5563 | chữ phụ trên giấy / trực tiếp trên bàn (tự đổi trong `main`, đủ AA) |
| rule | #CDD3DA | nét kẻ, viền ô nhập |
| ink / ink-hover / ink-tint | #4A2EA0 / #3B2384 / #EEEAF8 | mực tím, màu nhấn duy nhất: nút In, trạng thái đang chọn, vòng focus |
| ok / warn / err | #1E8E3E / #B26A00 / #C5221F | đèn LED trạng thái; chữ dùng `ok-text` #176F31, `warn-text` #8C5200 để đạt AA |

Độ tương phản: mực trên trắng và trắng trên mực 9.6:1; pencil trên trắng 4.8:1; pencil-deep trên desk 6.1:1.

- Font: Be Vietnam Pro 400/500/600/700, tự host (`web/src/styles/fonts.css`, chỉ subset latin + vietnamese, chỉ woff2). Số `tabular-nums`.
- Cỡ chữ: 14 (`xs`, `sm`) / 16 (`base`, chữ thân) / 18 (`lg`) / 22 (`xl`) / 28 (`3xl`) / 36 (`4xl`).
- Bo góc: nút và ô nhập 10px; tờ giấy 2px (`rounded-paper`) với bóng giấy `shadow-sheet`.
- Vùng chạm >= 44px; ô nhập 16px trên cảm ứng; vòng focus mực tím 2px.
- Viết hoa chữ đầu câu, không in hoa toàn bộ, không nhãn nhỏ phía trên, không chuỗi "A · B · C", không "→" trên nút.

## Trang In
- Điện thoại: thanh trên (tên + đèn máy in, chạm để đổi máy), trạng thái rỗng là một tờ A4 giấy ô ly (`.grid-paper`)
  chiếm 78% bề ngang, cả tờ là vùng chạm/thả file; có file thì tờ xem trước là chính, file là các tab cuộn ngang,
  thanh tác vụ dưới (tóm tắt, Tùy chọn, In) nằm ngay trên thanh điều hướng (cùng một cột cố định).
- Desktop (>= 1024px): thanh trên có tab điều hướng; trái là bàn với tờ xem trước, phải là bảng 380px gồm danh sách file,
  ô dán link, tùy chọn in hiện sẵn (`OptionsForm`), tóm tắt và nút In dính đáy bảng.
- Một chuyển động duy nhất: sau khi lệnh được nhận, tờ trượt xuống và ra ngoài 360ms (`.sheet-leaving`, chỉ transform),
  rồi hiện màn trạng thái. `prefers-reduced-motion` thì bỏ trượt.

## Không dùng
Gradient, blur nền, emoji trang trí, thẻ viền giống hệt nhau cho mọi khối (nhóm bằng khoảng trắng và nét kẻ), hiệu ứng hover
trên mọi thẻ, hiện dần khi cuộn. Màu mực chỉ cho nút In, trạng thái đang chọn và focus.
