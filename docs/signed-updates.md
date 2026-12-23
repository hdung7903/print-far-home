# Cập nhật agent có chữ ký (ed25519)

Mục tiêu: agent chỉ cài bản cập nhật do chủ dự án ký, nên hub bị chiếm hoặc đường truyền bị can thiệp cũng không đẩy được mã vào máy.

## Cách hoạt động
- Lúc build, `scripts/sign-wheel.py DIR` tạo cạnh mỗi `pfh_agent-<ver>-py3-none-any.whl`:
  - `<wheel>.manifest.json`: JSON chuẩn hoá (khóa sắp xếp, không khoảng trắng) `{"name","sha256","version"}`.
  - `<wheel>.sig`: base64 chữ ký ed25519 trên đúng các byte của manifest. Manifest gắn phiên bản nên không phát lại được bản cũ.
- Khóa bí mật là seed 32 byte (base64) trong `PFH_UPDATE_SIGNING_KEY`. Không có khóa: build vẫn qua, không có `.sig`, hub gửi `signed: false`.
- Hub phát `{type: "update", ..., signed, manifest, signature}` và phục vụ `/agent/<wheel>.sig`, `/agent/<wheel>.manifest.json`. Hub không kiểm chữ ký (không giữ khóa tin cậy).
- Agent (`selfupdate.verify_signature`) sau khi tải wheel và khớp sha256: kiểm chữ ký bằng một trong `update_keys.TRUSTED_KEYS`, rồi so manifest với gói đã tải (tên, phiên bản, sha256). Sai thì từ chối, ghi WARNING và báo lỗi về hub.
- **Chuyển tiếp**: `TRUSTED_KEYS` rỗng thì chỉ kiểm sha256 như trước, để máy đã cài vẫn cập nhật được cho tới bản đầu tiên mang khóa. Từ bản đó trở đi mọi cập nhật bắt buộc có chữ ký.
- Chẩn đoán có mục `update_signing`: `info` (chưa có khóa), `ok` (đang bắt buộc chữ ký), `fail` (có khóa nhưng không dùng được).

## Triển khai lần đầu
1. Trên máy của bạn: `pip install cryptography && python scripts/gen-update-key.py`. Lưu seed vào trình quản lý mật khẩu; không commit.
2. Thêm seed làm build secret tên `PFH_UPDATE_SIGNING_KEY`:
   - Coolify: Environment Variables của app, bật "Build Variable" và dùng như Docker build secret (Dockerfile đọc bằng `RUN --mount=type=secret,id=PFH_UPDATE_SIGNING_KEY`, không dùng ARG để khóa không nằm trong lịch sử image). Nếu Coolify chưa bật build secret, tự build: `docker build --secret id=PFH_UPDATE_SIGNING_KEY,env=PFH_UPDATE_SIGNING_KEY .`
   - GitHub: Settings > Secrets > Actions > `PFH_UPDATE_SIGNING_KEY` (nếu CI build bản phát hành).
   - Build local: `PFH_UPDATE_SIGNING_KEY=... scripts/build-dist.sh`.
3. Dán khóa công khai vào `agent/pfh_agent/update_keys.py` (`TRUSTED_KEYS = ["<base64>"]`).
4. Phát hành (tăng version agent). Bản này được ký, và mang khóa công khai. Máy cũ (chưa có khóa) cài bằng sha256; từ đó chúng chỉ nhận bản ký.
5. Kiểm: `curl <hub>/agent/pfh_agent-<ver>-py3-none-any.whl.sig` trả 200, và tab Chẩn đoán hiện "Chữ ký cập nhật agent: ok".

## Xoay khóa
Tạo khóa mới, phát hành một bản ký bằng khóa cũ có `TRUSTED_KEYS = [cũ, mới]`, rồi đổi `PFH_UPDATE_SIGNING_KEY` sang khóa mới; các bản sau có thể bỏ khóa cũ.

## Lưu ý
- Mất khóa bí mật: máy đã nhúng khóa sẽ không nhận được bản mới; phải cài lại bằng install script. Hãy sao lưu seed.
- Lộ khóa bí mật: coi như mất tín nhiệm; xoay khóa ngay (kẻ tấn công có khóa vẫn đẩy được bản ký cho máy chưa xoay).
- Máy cài bằng install script lấy mã từ hub cài mới: install vẫn tin hub (chưa kiểm chữ ký); chữ ký chỉ bảo vệ đường tự cập nhật.
