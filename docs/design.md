# Hệ thống thiết kế "giấy & mực"

Nguồn token: `web/src/styles/tokens.css` (biến CSS, sáng/tối theo hệ thống), nối vào Tailwind ở `web/tailwind.config.js`.
Màu là kênh RGB (`rgb(var(--ink) / <alpha>)`) nên dùng được `bg-ink/40`.

## Token
| Tên | Sáng | Tối | Dùng cho |
|---|---|---|---|
| paper | #F7F6F2 | #141311 | nền trang |
| surface | #FFFFFF | #1C1B18 | thẻ, sheet, thanh tác vụ |
| sunken | #EFEDE6 | #24231F | ô lõm, tab chọn, hàng đang chọn |
| line / line-strong | #E4E1D8 / #CFCBBF | #2E2C27 / #413F38 | viền 1px (thay bóng đổ), viền ô nhập |
| ink / on-ink | #1B1A17 / #FFF | #EDEBE5 / #141311 | chữ, nút chính (nền mực) |
| muted | #6B675E | #9B968A | chữ phụ |
| accent | #C2410C | #E87846 | cam đèn máy in: chỉ trạng thái đang in/đang chạy |
| ok / warn / err (+ `-soft`) | #2F6B3A / #A16207 / #B42318 | bản sáng hơn | trạng thái |

- Font: Be Vietnam Pro 400/500/600 (`@fontsource/be-vietnam-pro`), số `tabular-nums`.
- Cỡ chữ: 13 (`xs`) / 15 (`sm`, `base`) / 17 (`lg`) / 22 (`xl`) / 28 (`3xl`).
- Bo góc: 6px (nút, ô nhập, chip) và 10px (thẻ, sheet). `rounded-xl/2xl` cũ cũng ra 10px.
- Lưới 4/8; vùng chạm >= 44px (`.btn`, `.input`, nút icon `min-h/w 44`). Nút `btn-sm` (36px) chỉ dùng trong hàng danh sách trên desktop/thao tác phụ.
- Icon lucide 18px, `strokeWidth` 1.75. Safe-area: `--safe-bottom`, `pb-safe`, `env(safe-area-inset-*)`.

## Thành phần (`web/src/index.css`, `web/src/components/ui.tsx`)
- `.card` thẻ viền 1px; không lồng thẻ trong thẻ (dùng `divide-y`).
- `.btn-primary` nền mực, `.btn-ghost` viền, `.btn-quiet` không viền, `.btn-danger` viền đỏ.
- `.input`, `.label`, `.badge` + `tone-ok|warn|err|accent|mute`.
- `Sheet` (bottom sheet trên điện thoại, hộp giữa màn hình trên desktop), `Seg` (nhóm chọn 1), `Field`, `Spinner`, `PageTitle`.
- `PaperPreview`: xem trước đúng tỉ lệ khổ giấy, lề, xoay, n-up, mặt sau, vuốt đổi tờ.
- Thanh tác vụ dưới (trang In): tóm tắt, máy in + trạng thái chữ, Tùy chọn, In.
- Điều hướng: thanh dưới (mobile), thanh trái 76px (desktop).

## Không dùng
Gradient, glassmorphism/blur nền, emoji trang trí, bóng đổ lớn, thẻ lồng thẻ, icon trong vòng tròn màu,
câu marketing, indigo/violet, bo góc > 12px, skeleton nhấp nháy khắp nơi. Màu accent dùng tiết kiệm.
Câu chữ: tiếng Việt ngắn, động từ trước; lỗi nói nguyên nhân + cách sửa.
