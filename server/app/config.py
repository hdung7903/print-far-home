import logging
import os
import secrets
import shutil
from pathlib import Path

log = logging.getLogger("pfh")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def _bool(name: str) -> bool:
    return os.environ.get(name, "false").lower() in ("1", "true", "yes")


APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
if not APP_PASSWORD:
    APP_PASSWORD = secrets.token_urlsafe(12)
    log.warning("APP_PASSWORD chưa được đặt. Mật khẩu tạm thời: %s", APP_PASSWORD)

SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
COOKIE_SECURE = _bool("COOKIE_SECURE")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "720"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
WEB_DIST = Path(os.environ.get("WEB_DIST", "/srv/web/dist"))
AGENT_DIST = Path(os.environ.get("AGENT_DIST", "/srv/agent"))
LOCAL_AGENT_TOKEN = os.environ.get("LOCAL_AGENT_TOKEN", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")
RETENTION_SECONDS = 7 * 24 * 3600
JOBS_DIR = DATA_DIR / "jobs"
TMP_DIR = DATA_DIR / "tmp"
