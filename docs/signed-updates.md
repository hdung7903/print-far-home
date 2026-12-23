# Cập nhật agent có chữ ký (ed25519)

Mục tiêu: agent chỉ cài bản cập nhật do chủ dự án ký, nên hub hoặc đường truyền bị chiếm cũng không đẩy được mã vào máy.

## Mô hình tin cậy
- **Seed ký chỉ nằm trong GitHub Actions** (environment secret `PFH_UPDATE_SIGNING_KEY` của environment `release`). Hub, VPS và Coolify **không bao giờ giữ seed**; root trên VPS cũng không ký được.
- Bản phát hành được **CI ký** khi đẩy tag `v*`; hub chỉ phục vụ các file đã ký.
- Agent nhúng khóa công khai trong `agent/pfh_agent/update_keys.py` (`TRUSTED_KEYS`, danh sách để xoay khóa) và kiểm chữ ký bằng ed25519 thuần Python (không thêm phụ thuộc) trước khi cài.
- Hub không kiểm chữ ký (không giữ trust anchor); nó chỉ chuyển tiếp. Hub bị chiếm không giả được chữ ký.

## Định dạng
- `<wheel>.manifest.json`: JSON chuẩn hoá (khóa sắp xếp, không khoảng trắng) `{"name","sha256","version"}` (sha256 chữ thường).
- `<wheel>.sig`: base64 ed25519 trên `b"pfh-agent-update-v1\n" + manifest`. Tiền tố phân tách miền để khóa dùng lại ở nơi khác không giả được chữ ký cập nhật. Manifest gắn tên và phiên bản nên không phát lại được bản cũ.
- Thông báo cập nhật từ hub: `{..., signed, manifest, signature}`; hub cũng phục vụ `/agent/<wheel>.sig` và `/agent/<wheel>.manifest.json` (`no-store`).
- Agent, sau khi tải wheel và khớp sha256: kiểm chữ ký bằng một trong `TRUSTED_KEYS` (từ chối khóa bậc nhỏ), rồi so manifest với gói đã tải (tên, phiên bản, sha256 chính xác). Sai thì từ chối, ghi WARNING và báo lỗi về hub.
- **Chuyển tiếp**: khi `TRUSTED_KEYS` rỗng (mặc định) và agent chưa từng bật chữ ký thì chỉ kiểm sha256 như trước.
- **Chốt một chiều (latch)**: lần chạy đầu tiên của một bản có `TRUSTED_KEYS` không rỗng ghi dấu `signing_required` vào thư mục state của agent. Từ đó agent từ chối bản không ký, kể cả khi bản sau gửi danh sách khóa rỗng.
- Chẩn đoán có mục `update_signing`: `info` (chuyển tiếp), `ok` (đang bắt buộc chữ ký), `fail` (khóa không dùng được hoặc đã chốt mà không có khóa).

## Quy trình phát hành
`.github/workflows/release-agent.yml` (chỉ chạy khi đẩy tag `v*` hoặc `workflow_dispatch` có input `tag`; không bao giờ dùng `pull_request`):
1. Job `build` (không có secret): checkout đúng tag, build wheel tái lập được (`SOURCE_DATE_EPOCH` = thời điểm commit được tag), upload artifact.
2. Job `sign` (`environment: release`, `permissions: contents: write`): tải artifact, cài `cryptography` có ghim hash (`scripts/sign-requirements.txt`, `pip --require-hashes --only-binary=:all:`) ở một bước **trước** bước cầm seed; sau đó mới chạy `scripts/sign-wheel.py` (seed chỉ là env của đúng bước này). Rồi tạo release (nếu chưa có) và `gh release upload --clobber` cho wheel, `.manifest.json`, `.sig`.
3. `sign-wheel.py` ký bằng `cryptography`, tự kiểm lại bằng cả `cryptography` lẫn bộ kiểm thuần Python của agent, và **fail closed**: có `TRUSTED_KEYS` mà thiếu seed, hoặc khóa công khai của seed không nằm trong `TRUSTED_KEYS`, thì thoát mã 1 (job hỏng, không phát hành bản không agent nào nhận).
4. Mọi action đều ghim theo SHA. Đổi `cryptography`: tạo lại `scripts/sign-requirements.txt` bằng `pip download --only-binary=:all: --platform manylinux_2_28_x86_64 --python-version 3.12 -d d cryptography==X` rồi `pip hash d/*`.

## Thiết lập (chủ dự án làm một lần)
1. Tạo cặp khóa trên máy của bạn: `pip install cryptography && python scripts/gen-update-key.py`. Seed lưu vào trình quản lý mật khẩu; không commit, không đưa lên VPS/Coolify.
2. GitHub > Settings > Environments > tạo `release`: **Deployment branches and tags** chọn "Selected branches and tags", chỉ thêm tag rule `v*`. Thêm required reviewers nếu muốn duyệt tay. Đặt seed làm **environment secret** `PFH_UPDATE_SIGNING_KEY` (không phải repository secret): `gh secret set PFH_UPDATE_SIGNING_KEY --env release` (dán seed qua stdin).
3. Tag ruleset: Settings > Rules > Rulesets > New tag ruleset, target `v*`, chỉ cho phép chủ dự án (bypass list) tạo tag; bật Restrict updates và Restrict deletions. Ai tạo được tag `v*` là chạy được job ký, nên ruleset này là hàng rào chính.
4. Dán khóa công khai vào `agent/pfh_agent/update_keys.py` (`TRUSTED_KEYS = ["<base64>"]`), tăng version agent, merge, rồi đẩy tag `v<hub version>`.
5. Kiểm: release có 3 file; `curl <hub>/agent/pfh_agent-<ver>-py3-none-any.whl.sig` trả 200; tab Chẩn đoán hiện "Chữ ký cập nhật agent: ok".

## Docker build của hub
- `TRUSTED_KEYS` rỗng: build như trước, wheel build tại chỗ, không có `.sig`, hub báo `signed: false`.
- `TRUSTED_KEYS` có khóa: `scripts/fetch-signed-wheel.py` (chỉ thư viện chuẩn) tải wheel, manifest và `.sig` của đúng phiên bản agent trong source từ asset release công khai `https://github.com/hdung7903/print-far-home/releases/download/<tag>/`, kiểm chữ ký bằng `TRUSTED_KEYS` và đối chiếu manifest, rồi **thay** wheel build tại chỗ. Lỗi bất kỳ bước nào thì build thất bại (fail closed).
- Tìm tag: đặt build arg `PFH_RELEASE_TAG` (ví dụ `v2.6.2`) cho tất cả nơi build; để trống thì script tìm trong GitHub releases API release có asset đúng tên wheel (giới hạn 60 yêu cầu/giờ không xác thực). Tag là build arg thường (không bí mật). Hãy build đúng commit được tag để wheel khớp mã nguồn.
- Build arg `PFH_RELEASE_BASE_URL` chỉ để kiểm thử.
- Docker cache lớp build: kết quả tải về (đã kiểm chữ ký) được cache cùng lớp; muốn tải lại sau khi thay asset release thì build không dùng cache.
- Hub không bao giờ cần seed.

## Xoay khóa
Tạo khóa mới, phát hành một bản ký bằng khóa cũ có `TRUSTED_KEYS = [cũ, mới]`, rồi đổi environment secret sang khóa mới; các bản sau có thể bỏ khóa cũ.

## Giới hạn (đọc kỹ)
- **Trust-on-first-use**: bản có khóa đầu tiên được máy cũ (chưa có khóa) cài chỉ bằng sha256 do hub cung cấp. Nếu hub bị chiếm đúng lúc đó, kẻ tấn công có thể đẩy một bản mang khóa của họ. Từ bản đó trở đi mới có bảo đảm chữ ký.
- `install.sh`, `install.ps1` và `pfh_agent.tar.gz` vẫn được tin từ hub (lệnh cài ghim SHA-256 của tarball nhưng giá trị đó cũng đến từ hub); chữ ký chỉ bảo vệ đường tự cập nhật.
- Mất seed: máy đã nhúng khóa không nhận được bản mới; phải cài lại bằng install script. Hãy sao lưu seed. Lộ seed: coi như mất tín nhiệm, xoay khóa ngay.
- Ai chiếm được tài khoản GitHub của chủ dự án (hoặc qua được tag ruleset và environment) ký được bản bất kỳ.
