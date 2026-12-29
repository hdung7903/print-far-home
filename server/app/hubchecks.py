"""Hub-side diagnostics appended to the local agent's report."""
import datetime
import importlib
import os
import platform
import shutil
import subprocess
import sys

from . import avscan, channel, config, proxycheck
from .safe_env import safe_env


def _chk(id_, title, status, detail, fix=None) -> dict:
    d = {"id": id_, "title": title, "status": status, "detail": detail}
    if fix:
        d["fix"] = fix
    return d


def _admin_access() -> dict:
    ts = channel.tailscale_info() if channel.includes_tailscale() else {"ips": [], "dns_name": None}
    urls = channel.admin_urls(ts)
    if urls:
        return _chk("admin_access", "Truy cập quản trị", "ok", "Mở trang quản trị tại: " + ", ".join(urls))
    return _chk("admin_access", "Truy cập quản trị", "warn",
                "Không còn cách nào vào trang quản trị (ADMIN_PORT=0 và không phát hiện Tailscale)",
                "Đặt ADMIN_PORT=8081, hoặc cài Tailscale và để ADMIN_NETWORKS=tailscale")


def _db_age_days(db_date: str) -> float | None:
    """Age of the clamd signature database ("Mon Dec 28 06:25:39 2026", UTC), None when unparsable."""
    try:
        t = datetime.datetime.strptime(db_date.split()[0] + " " + " ".join(db_date.split()[1:]), "%a %b %d %H:%M:%S %Y")
    except (ValueError, IndexError):
        return None
    return (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - t).total_seconds() / 86400


def _antivirus() -> dict:
    st = avscan.status()
    if st["mode"] == "off":
        return _chk("antivirus", "Quét virus", "warn", "Quét virus: tắt (file tải lên không được quét mã độc)",
                    "Chạy ClamAV (clamav/clamav:stable) rồi đặt CLAMD_HOST, xem docs/huong-dan.md")
    label = "bắt buộc" if st["mode"] == "required" else "chỉ cảnh báo"
    if st["ok"]:
        extra = f", CSDL {st['db_date']}" if st["db_date"] else ""
        sigs = f", phiên bản CSDL {st['db_version']}" if st["db_version"] else ""
        age = _db_age_days(st["db_date"])
        detail = f"Quét virus: bật ({label}) · {st['version']}{sigs}{extra}"
        if age is not None and age > 3:
            return _chk("antivirus", "Quét virus", "warn", detail + f" — CSDL cũ {age:.0f} ngày",
                        "Kiểm tra container clamav có chạy freshclam và ra được Internet")
        return _chk("antivirus", "Quét virus", "ok", detail)
    return _chk("antivirus", "Quét virus", "fail" if st["mode"] == "required" else "warn",
                f"Quét virus: bật ({label}) nhưng lỗi: {st['error']}",
                "Kiểm tra container clamd đang chạy và CLAMD_HOST / CLAMD_PORT đúng")


def run() -> list[dict]:
    out = [_antivirus()]
    if config.SOFFICE:
        try:
            p = subprocess.run([config.SOFFICE, "--version"], capture_output=True, text=True, timeout=20,
                               env=safe_env())
            ver = (p.stdout or p.stderr).strip().splitlines()
            out.append(_chk("libreoffice", "LibreOffice", "ok" if p.returncode == 0 else "warn",
                            f"{config.SOFFICE}: {ver[0] if ver else ''}"))
        except subprocess.TimeoutExpired:
            out.append(_chk("libreoffice", "LibreOffice", "warn", f"{config.SOFFICE}: `--version` quá 20 giây",
                            "Thử mở LibreOffice thủ công một lần rồi chạy lại"))
        except OSError as e:
            out.append(_chk("libreoffice", "LibreOffice", "warn", f"Không chạy được {config.SOFFICE}: {e}"))
    else:
        out.append(_chk("libreoffice", "LibreOffice", "warn", "Không tìm thấy LibreOffice (chỉ in được PDF và ảnh)",
                        "Cài LibreOffice hoặc đặt SOFFICE_PATH"))
    for mod in ("pypdf", "pypdfium2"):
        try:
            m = importlib.import_module(mod)
            out.append(_chk(mod, mod, "ok", f"{mod} {getattr(m, '__version__', '')}".strip()))
        except Exception as e:
            out.append(_chk(mod, mod, "fail", f"Không import được {mod}: {e}", f"pip install {mod}"))
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        t = config.DATA_DIR / ".pfh-write-test"
        t.write_text("x")
        t.unlink()
        out.append(_chk("data_dir", "Thư mục dữ liệu", "ok", f"{config.DATA_DIR} ghi được"))
    except OSError as e:
        out.append(_chk("data_dir", "Thư mục dữ liệu", "fail", f"{config.DATA_DIR} không ghi được: {e}",
                        "Đặt DATA_DIR sang thư mục có quyền ghi"))
    try:
        free = shutil.disk_usage(config.DATA_DIR).free
        out.append(_chk("disk_space", "Dung lượng trống", "warn" if free < 1 << 30 else "ok",
                        f"{free / (1 << 30):.1f} GB trống", "Giải phóng ổ đĩa" if free < 1 << 30 else None))
    except OSError as e:
        out.append(_chk("disk_space", "Dung lượng trống", "warn", str(e)))
    peers = proxycheck.seen()
    if peers:
        listed = ", ".join(f"{r['peer']} ({r['count']} lần)" for r in peers[:5])
        more = f" và {len(peers) - 5} địa chỉ khác" if len(peers) > 5 else ""
        out.append(_chk("proxy_headers", "Reverse proxy", "warn",
                        f"Nhận header X-Forwarded-For từ địa chỉ không có trong FORWARDED_ALLOW_IPS "
                        f"({os.environ.get('FORWARDED_ALLOW_IPS', '127.0.0.1')}): {listed}{more}. "
                        "Nếu bạn chạy sau reverse proxy, mọi người dùng đang bị tính chung địa chỉ của proxy.",
                        "CHỈ khi một trong các địa chỉ trên đúng là reverse proxy của bạn (vd container Traefik/Caddy, "
                        "cloudflared), đặt FORWARDED_ALLOW_IPS=<địa chỉ đó> rồi khởi động lại. Nếu không dùng proxy, "
                        "bỏ qua cảnh báo này — đừng thêm địa chỉ lạ vào FORWARDED_ALLOW_IPS."))
    out.append(_admin_access())
    out.append(_chk("hub_os", "Hệ điều hành của hub", "info",
                    f"{platform.system()} {platform.release()} ({platform.machine()}), Python {sys.version.split()[0]}"))
    return out
