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
- **Chốt một chiều (latch)**: khi một bản có `TRUSTED_KEYS` không rỗng chạy ổn (`bootstrap.confirm_healthy()`, không phải mỗi lần khởi động) nó ghi `signing_required` (JSON `{"keys": [...]}`) vào thư mục state của agent. Từ đó agent từ chối bản không ký, kể cả khi bản sau (hoặc bản quay về sau rollback) có danh sách khóa rỗng; khi danh sách nhúng rỗng, agent dùng các khóa đã chốt để kiểm chữ ký nên bản ký bằng khóa đó vẫn cài được. Chỉ tin file thuộc về chính người dùng và không ghi được bởi người khác. Ghi dấu lỗi thì mục chẩn đoán `update_signing` báo `fail`.
- Chẩn đoán có mục `update_signing`: `info` (chuyển tiếp), `ok` (đang bắt buộc chữ ký), `fail` (khóa không dùng được hoặc đã chốt mà không có khóa).

## Quy trình phát hành
`.github/workflows/release-agent.yml` (chỉ chạy khi đẩy tag `v*` hoặc `workflow_dispatch` không có input, chạy trên tag qua ô chọn ref; không bao giờ dùng `pull_request` hay input tự do). Bước đầu của cả hai job thất bại nếu `github.ref` không bắt đầu bằng `refs/tags/v`; cả hai job chỉ checkout `github.ref`:
1. Job `build` (không có secret): checkout đúng tag, cài `setuptools` + `wheel` từ `scripts/build-requirements.txt` (`--require-hashes`), build wheel tái lập được (`pip wheel --no-build-isolation --no-deps`, `SOURCE_DATE_EPOCH` = thời điểm commit được tag), upload artifact.
2. Job `sign` (`environment: release`, `if: startsWith(github.ref, 'refs/tags/v')`, chỉ đọc repo): tải artifact, cài công cụ build và `cryptography` có ghim hash (`scripts/build-requirements.txt`, `scripts/sign-requirements.txt`, `pip --require-hashes --only-binary=:all:`), **tự build lại wheel** theo cách trên và từ chối ký nếu sha256 khác artifact của job build; tất cả ở các bước **trước** bước cầm seed. Sau đó mới chạy `scripts/sign-wheel.py` (seed chỉ là env của đúng bước này). Job này upload `.sig` và `.manifest.json` thành artifact.
3. Job `upload` (không có secret, không checkout, **duy nhất có `contents: write`**): tải artifact, tạo release nếu chưa có và upload wheel, manifest, `.sig`. Không ghi đè mù: asset đã tồn tại với sha256 khác thì job thất bại (giống hệt thì bỏ qua).
4. `sign-wheel.py` ký bằng `cryptography`, tự kiểm lại bằng cả `cryptography` lẫn bộ kiểm thuần Python của agent, và **fail closed**: có `TRUSTED_KEYS` mà thiếu seed, hoặc khóa công khai của seed không nằm trong `TRUSTED_KEYS`, thì thoát mã 1 (job hỏng, không phát hành bản không agent nào nhận).
5. Mọi action đều ghim theo SHA. Đổi `cryptography`: tạo lại `scripts/sign-requirements.txt` bằng `docker run --rm --platform linux/amd64 -v "$PWD/d":/d python:3.12-slim sh -c "pip download --only-binary=:all: -d /d cryptography==X && pip hash /d/*"` (wheel cryptography mới là manylinux_2_34, runner ubuntu-latest chạy được; thêm hash của bản manylinux_2_28 và manylinux2014 x86_64 lấy từ PyPI để runner cũ hơn vẫn cài được). Chỉ nâng `setuptools`/`wheel` trong `scripts/build-requirements.txt` cùng lúc tăng phiên bản agent: đổi công cụ build làm đổi byte wheel, mà tên wheel cùng phiên bản bị cache `immutable` và agent đã ở phiên bản đó sẽ không tải lại.

## Thiết lập (chủ dự án làm một lần)
1. Tạo cặp khóa trên máy của bạn: `pip install cryptography && python scripts/gen-update-key.py`. Seed lưu vào trình quản lý mật khẩu; không commit, không đưa lên VPS/Coolify.
2. GitHub > Settings > Environments > tạo `release`: **Deployment branches and tags** chọn "Selected branches and tags", chỉ thêm tag rule `v*`. Thêm required reviewers nếu muốn duyệt tay. Đặt seed làm **environment secret** `PFH_UPDATE_SIGNING_KEY` (không phải repository secret): `gh secret set PFH_UPDATE_SIGNING_KEY --env release` (dán seed qua stdin).
3. Tag ruleset: Settings > Rules > Rulesets > New tag ruleset, target `v*`, chỉ cho phép chủ dự án (bypass list) tạo tag; bật Restrict updates và Restrict deletions. Ai tạo được tag `v*` là chạy được job ký, nên ruleset này là hàng rào chính.
4. Khóa công khai production đã nằm trong `agent/pfh_agent/update_keys.py` (`TRUSTED_KEYS`). Tăng version agent, merge, rồi đẩy tag `v<hub version>`; trước khi tag tồn tại và job ký chạy xong, Docker build của hub sẽ thất bại (xem dưới).
5. Kiểm: release có 3 file; `curl <hub>/agent/pfh_agent-<ver>-py3-none-any.whl.sig` trả 200; tab Chẩn đoán hiện "Chữ ký cập nhật agent: ok".

## Docker build của hub
- `TRUSTED_KEYS` rỗng: build như trước, wheel build tại chỗ, không có `.sig`, hub báo `signed: false`.
- `TRUSTED_KEYS` có khóa: `scripts/fetch-signed-wheel.py` (chỉ thư viện chuẩn) tải wheel, manifest và `.sig` của đúng phiên bản agent trong source từ asset release công khai `https://github.com/hdung7903/print-far-home/releases/download/<tag>/`, kiểm chữ ký bằng `TRUSTED_KEYS` và đối chiếu manifest, rồi **thay** wheel build tại chỗ. Lỗi bất kỳ bước nào thì build thất bại (fail closed).
- Tìm tag: đặt build arg `PFH_RELEASE_TAG` (ví dụ `v2.6.2`) cho tất cả nơi build; để trống thì script tìm trong GitHub releases API release có asset đúng tên wheel (giới hạn 60 yêu cầu/giờ không xác thực). Tag là build arg thường (không bí mật). Hãy build đúng commit được tag để wheel khớp mã nguồn.
- Build arg `PFH_RELEASE_BASE_URL` chỉ để kiểm thử.
- Build arg `PFH_ALLOW_UNSIGNED_BUILD=1`: bỏ qua việc tải và giữ wheel build tại chỗ (không ký). **Chỉ dành cho build kiểm thử của CI** (`docker-compose.e2e.yml`, vì asset release của phiên bản chưa phát hành chưa tồn tại). Không bao giờ đặt trong Coolify hay build production.
- Docker cache lớp build: kết quả tải về (đã kiểm chữ ký) được cache cùng lớp; muốn tải lại sau khi thay asset release thì build không dùng cache.
- Hub không bao giờ cần seed.
- URL tải phải là https (chỉ `http://127.0.0.1` / `localhost` được phép để kiểm thử), kể cả khi chuyển hướng.
- **Không tăng `__version__` của agent trên `main` nếu chưa có release đã ký tương ứng**: Docker build (Coolify) sẽ thất bại vì chưa có asset. Quy trình: tăng version, merge, đẩy tag, đợi workflow xong, rồi mới deploy.
- Nên đặt `PFH_RELEASE_TAG` trong Coolify (build arg thường) thay vì để script tìm qua GitHub API: tránh giới hạn 60 yêu cầu/giờ và việc chọn nhầm release.

## Xoay khóa
Tạo khóa mới, phát hành một bản ký bằng khóa cũ có `TRUSTED_KEYS = [cũ, mới]`, rồi đổi environment secret sang khóa mới; các bản sau có thể bỏ khóa cũ.

## Giới hạn (đọc kỹ)
- **Trust-on-first-use**: bản có khóa đầu tiên được máy cũ (chưa có khóa) cài chỉ bằng sha256 do hub cung cấp. Nếu hub bị chiếm đúng lúc đó, kẻ tấn công có thể đẩy một bản mang khóa của họ. Từ bản đó trở đi mới có bảo đảm chữ ký.
- `install.sh`, `install.ps1` và `pfh_agent.tar.gz` vẫn được tin từ hub (lệnh cài ghim SHA-256 của tarball nhưng giá trị đó cũng đến từ hub); chữ ký chỉ bảo vệ đường tự cập nhật.
- Mất seed: máy đã nhúng khóa không nhận được bản mới; phải cài lại bằng install script. Hãy sao lưu seed. Lộ seed: coi như mất tín nhiệm, xoay khóa ngay.
- Ai chiếm được tài khoản GitHub của chủ dự án (hoặc qua được tag ruleset và environment) ký được bản bất kỳ.
