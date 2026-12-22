import logging
import os
import secrets
import shutil
import sys
from pathlib import Path

log = logging.getLogger("pfh")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
for _n in ("httpx", "httpcore"):  # their INFO request lines contain the full URL, i.e. the Telegram bot token
    logging.getLogger(_n).setLevel(logging.WARNING)


def _bool(name: str) -> bool:
    return os.environ.get(name, "false").lower() in ("1", "true", "yes")


EXAMPLE_PASSWORDS = {"doi-mat-khau-nay", "changeme", "password", "admin"}
MIN_PASSWORD_LEN = 12

APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
if len(APP_PASSWORD) < MIN_PASSWORD_LEN or APP_PASSWORD.lower() in EXAMPLE_PASSWORDS:
    raise SystemExit(
        f"APP_PASSWORD chưa đặt, còn để giá trị mẫu, hoặc ngắn hơn {MIN_PASSWORD_LEN} ký tự. "
        "Hãy đặt mật khẩu mạnh trong .env (vd: openssl rand -base64 18).")

SECRET_KEY = os.environ.get("SECRET_KEY", "")  # if unset, persisted in DATA_DIR/secret_key (see below)
SHARE_PASSWORD = os.environ.get("SHARE_PASSWORD", "")  # optional seed for the share password (see db settings)
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
MAX_UPLOAD_STORAGE_MB = int(os.environ.get("MAX_UPLOAD_STORAGE_MB", "2048"))  # total stored uploads + previews
SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "168"))
# Secrets live only in this module's variables; child processes must never inherit them.
for _k in ("APP_PASSWORD", "SECRET_KEY", "SHARE_PASSWORD"):
    os.environ.pop(_k, None)
REPO_ROOT = Path(__file__).resolve().parents[2]


def _writable_dir(p: Path) -> bool:
    """True if p exists and is writable, or can be created under a writable existing ancestor."""
    try:
        q = p
        while not q.exists():
            if q.parent == q:
                return False
            q = q.parent
        return q.is_dir() and os.access(q, os.W_OK | os.X_OK)
    except OSError:
        return False


def default_data_dir() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return (Path(base) if base else home / "AppData" / "Local") / "pfh" / "data"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "pfh"
    system = Path("/var/lib/pfh")
    return system if _writable_dir(system) else home / ".local" / "share" / "pfh"


def find_soffice() -> str | None:
    env = os.environ.get("SOFFICE_PATH")
    if env and Path(env).is_file():
        return env
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    cands: list[Path] = []
    if sys.platform == "win32":
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if base:
                cands.append(Path(base) / "LibreOffice" / "program" / "soffice.exe")
    elif sys.platform == "darwin":
        cands.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))
    for c in cands:
        if c.is_file():
            return str(c)
    return None


DATA_DIR = Path(os.environ["DATA_DIR"]) if os.environ.get("DATA_DIR") else default_data_dir()


def _persisted_secret() -> str:
    """Random SECRET_KEY kept in DATA_DIR so sessions and admin iPhone tokens survive restarts when it is unset."""
    f = DATA_DIR / "secret_key"
    try:
        k = f.read_text().strip()
        if len(k) >= 32:
            return k
    except OSError:
        pass
    k = secrets.token_hex(32)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(k)
    except OSError:
        pass  # read-only data dir: fall back to a per-process key
    return k


if not SECRET_KEY:
    SECRET_KEY = _persisted_secret()
WEB_DIST = Path(os.environ["WEB_DIST"]) if os.environ.get("WEB_DIST") else (
    REPO_ROOT / "web" / "dist" if (REPO_ROOT / "web" / "dist").is_dir() else Path("/srv/web/dist"))
AGENT_DIST = Path(os.environ["AGENT_DIST"]) if os.environ.get("AGENT_DIST") else (
    REPO_ROOT / "dist" / "agent" if (REPO_ROOT / "dist" / "agent").is_dir() else Path("/srv/agent"))
PORT = int(os.environ.get("PORT", "8080") or 8080)
# Admin channel (CONTRACT-v3): dedicated listener + networks (default: Tailscale) that may administer.
CLOUDFLARED_IPS = os.environ.get("CLOUDFLARED_IPS", "").strip()  # optional: peers allowed to set CF-Connecting-IP in tunnel mode
ADMIN_PORT = int(os.environ.get("ADMIN_PORT", "").strip() or 8081)  # 0 = off
ADMIN_HOST = os.environ.get("ADMIN_HOST", "").strip() or "127.0.0.1"
ADMIN_NETWORKS = os.environ.get("ADMIN_NETWORKS", "").strip() or "tailscale"
TAILNET_BIND = os.environ.get("TAILNET_BIND", "").strip() or "auto"
# Explicit hub URL for agents inside the tailnet (e.g. Docker port-mapped on the Tailscale IP).
TAILNET_URL = os.environ.get("TAILNET_URL", "").strip().rstrip("/")
ENABLE_LOCAL_AGENT = os.environ.get("ENABLE_LOCAL_AGENT", "true").lower() in ("1", "true", "yes")
LOCAL_AGENT_MODE = os.environ.get("LOCAL_AGENT_MODE", "spawn").lower()
LOCAL_AGENT_TOKEN = os.environ.pop("LOCAL_AGENT_TOKEN", "")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")
VAPID_SUBJECT = os.environ.get("VAPID_SUBJECT", "").strip()
if VAPID_SUBJECT and not VAPID_SUBJECT.startswith(("mailto:", "https://")):
    raise ValueError("VAPID_SUBJECT must use mailto: or https:")
# Secure cookies by default whenever the public URL is HTTPS; explicit COOKIE_SECURE wins.
COOKIE_SECURE = _bool("COOKIE_SECURE") if "COOKIE_SECURE" in os.environ else PUBLIC_URL.startswith("https://")
# Agent install commands run as root on the target machine, so only hand them out over HTTPS
# unless the operator explicitly accepts the risk (e.g. LAN-only setup).
ALLOW_HTTP_INSTALL = _bool("ALLOW_HTTP_INSTALL")
LOGIN_MAX_FAILURES = int(os.environ.get("LOGIN_MAX_FAILURES", "10"))  # per client IP per LOGIN_WINDOW
LOGIN_GLOBAL_MAX_FAILURES = int(os.environ.get("LOGIN_GLOBAL_MAX_FAILURES", "300"))  # all clients, backstop
LOGIN_WINDOW = 600
SOFFICE = find_soffice()
RETENTION_SECONDS = 7 * 24 * 3600  # job files / temp files
JOB_HISTORY_SECONDS = 90 * 24 * 3600  # job rows (history, per-person stats)
JOBS_DIR = DATA_DIR / "jobs"
TMP_DIR = DATA_DIR / "tmp"
UPLOADS_DIR = DATA_DIR / "uploads"
SCANS_DIR = DATA_DIR / "scans"  # CONTRACT-v8 "Scanning"
SCAN_TTL = 24 * 3600
UPLOAD_TTL = 24 * 3600
