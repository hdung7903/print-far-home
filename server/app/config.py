import logging
import os
import secrets
import shutil
from pathlib import Path

log = logging.getLogger("pfh")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def _bool(name: str) -> bool:
    return os.environ.get(name, "false").lower() in ("1", "true", "yes")


EXAMPLE_PASSWORDS = {"doi-mat-khau-nay", "changeme", "password", "admin"}
MIN_PASSWORD_LEN = 12

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
if len(APP_PASSWORD) < MIN_PASSWORD_LEN or APP_PASSWORD.lower() in EXAMPLE_PASSWORDS:
    raise SystemExit(
        f"APP_PASSWORD chưa đặt, còn để giá trị mẫu, hoặc ngắn hơn {MIN_PASSWORD_LEN} ký tự. "
        "Hãy đặt mật khẩu mạnh trong .env (vd: openssl rand -base64 18).")

SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "168"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
WEB_DIST = Path(os.environ.get("WEB_DIST", "/srv/web/dist"))
AGENT_DIST = Path(os.environ.get("AGENT_DIST", "/srv/agent"))
LOCAL_AGENT_TOKEN = os.environ.get("LOCAL_AGENT_TOKEN", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
# Secure cookies by default whenever the public URL is HTTPS; explicit COOKIE_SECURE wins.
COOKIE_SECURE = _bool("COOKIE_SECURE") if "COOKIE_SECURE" in os.environ else PUBLIC_URL.startswith("https://")
# Agent install commands run as root on the target machine, so only hand them out over HTTPS
# unless the operator explicitly accepts the risk (e.g. LAN-only setup).
ALLOW_HTTP_INSTALL = _bool("ALLOW_HTTP_INSTALL")
LOGIN_MAX_FAILURES = int(os.environ.get("LOGIN_MAX_FAILURES", "10"))  # per client IP per LOGIN_WINDOW
LOGIN_GLOBAL_MAX_FAILURES = int(os.environ.get("LOGIN_GLOBAL_MAX_FAILURES", "300"))  # all clients, backstop
LOGIN_WINDOW = 600
SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")
RETENTION_SECONDS = 7 * 24 * 3600
JOBS_DIR = DATA_DIR / "jobs"
TMP_DIR = DATA_DIR / "tmp"
