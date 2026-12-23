"""Telegram notifications (docs/CONTRACT-v5.md s.4). Fixed host, background thread, never raises into callers."""
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from . import channel, db, webpush

log = logging.getLogger("pfh.notify")

TOKEN_KEY, CHAT_KEY = "telegram_bot_token", "telegram_chat_id"
TOKEN_RE = re.compile(r"^[0-9]{3,20}:[A-Za-z0-9_-]{10,100}$")
CHAT_RE = re.compile(r"^(-?[0-9]{1,20}|@[A-Za-z0-9_]{4,64})$")
API = "https://api.telegram.org"
TIMEOUT = 10.0
DEDUPE = 15 * 60.0
LONG_DEDUPE = 12 * 3600.0   # supply-level warnings (toner-low, media-low, warning) that can flap around a threshold

_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pfh-notify")
_seen: dict[tuple[str, str], float] = {}
_window: dict[tuple[str, str], float] = {}   # only keys with a non-default dedupe window
_lock = threading.Lock()


_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u00ad\u061c\u2028\u2029\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]+")


def safe_name(name: object, limit: int = 60) -> str:
    """A user-supplied filename made safe for a chat message: no control chars/newlines, one line, <=60 chars, quoted."""
    s = " ".join(_CTRL.sub(" ", str(name or "")).split())
    if len(s) > limit:
        s = s[:limit - 1].rstrip() + "…"
    return '"' + (s.replace('"', "'") or "file") + '"'


class SendError(Exception):
    """Message is safe to show to the admin (never contains the token)."""


def config() -> tuple[str, str] | None:
    t, c = db.get_setting(TOKEN_KEY), db.get_setting(CHAT_KEY)
    return (t, c) if t and c else None


def hint(token: str | None) -> str:
    return f"{token[:3]}…{token[-3:]}" if token and len(token) >= 12 else ("…" if token else "")


def public_config() -> dict:
    t = db.get_setting(TOKEN_KEY)
    return {"configured": config() is not None, "chat_id": db.get_setting(CHAT_KEY) or "", "bot_token_hint": hint(t)}


def _post(token: str, chat_id: str, text: str) -> None:
    """One sendMessage call. Raises SendError with a message free of the token."""
    try:
        r = httpx.post(f"{API}/bot{token}/sendMessage", json={"chat_id": chat_id, "text": text,
                                                              "disable_web_page_preview": True},
                       timeout=TIMEOUT, follow_redirects=False)
    except httpx.TimeoutException:
        raise SendError("Telegram không phản hồi (quá 10 giây)")
    except httpx.HTTPError as e:
        raise SendError(f"Không kết nối được tới Telegram ({type(e).__name__})")
    if r.status_code == 200:
        return
    try:
        desc = str(r.json().get("description", ""))
    except ValueError:
        desc = ""
    if r.status_code in (401, 404):
        raise SendError("Bot token không đúng")
    if r.status_code == 400 and "chat not found" in desc.lower():
        raise SendError("Không tìm thấy chat_id này (hãy nhắn /start cho bot trước)")
    raise SendError(f"Telegram báo lỗi {r.status_code}: {desc.replace(token, '***')[:200]}")


def send_now(text: str) -> None:
    cfg = config()
    if not cfg:
        raise SendError("Chưa cấu hình Telegram")
    _post(cfg[0], cfg[1], text)


def admin_link(path: str = "/#/jobs") -> str:
    try:
        info = channel.tailscale_info() if channel.includes_tailscale() else {"ips": [], "dns_name": None}
        urls = channel.admin_urls(info)
    except Exception:
        return ""
    best = next((u for u in urls if "127.0.0.1" not in u), urls[0] if urls else "")
    return best + path if best else ""


def _deliver(text: str, link_path: str | None) -> None:
    try:
        if link_path:
            link = admin_link(link_path)
            if link:
                text += "\n" + link
        send_now(text)
    except SendError as e:
        log.warning("telegram: %s", e)
    except Exception as e:
        log.warning("telegram: %s", type(e).__name__)  # never log the exception text (may embed the URL/token)


def _submit(fn, *args) -> None:
    _pool.submit(fn, *args)


def _db_lookup(kind: str, subject: str, wall: float) -> tuple[float, float] | None:
    """(age seconds, window) of a persisted, still-active dedupe row; expired rows are deleted. None when absent/unavailable."""
    try:
        r = db.q1("SELECT sent_at, window FROM alert_dedupe WHERE kind=? AND subject=?", (kind, subject))
        if r is None:
            return None
        age = wall - r["sent_at"]
        if 0 <= age <= r["window"]:
            return age, r["window"]
        db.x("DELETE FROM alert_dedupe WHERE kind=? AND subject=?", (kind, subject))
    except Exception as e:
        log.warning("dedupe lookup failed: %s", type(e).__name__)
    return None


def _db_store(kind: str, subject: str, wall: float, window: float) -> None:
    try:
        db.x("INSERT INTO alert_dedupe(kind,subject,sent_at,window) VALUES(?,?,?,?) "
             "ON CONFLICT(kind,subject) DO UPDATE SET sent_at=excluded.sent_at, window=excluded.window",
             (kind, subject, wall, window))
        db.x("DELETE FROM alert_dedupe WHERE sent_at + window < ?", (wall,))  # prune: only on the (rare) send path
    except Exception as e:
        log.warning("dedupe store failed: %s", type(e).__name__)


def _db_forget(keys: list[tuple[str, str]]) -> None:
    try:
        for kind, subject in keys:
            db.x("DELETE FROM alert_dedupe WHERE kind=? AND subject=?", (kind, subject))
    except Exception as e:
        log.warning("dedupe cleanup failed: %s", type(e).__name__)


def emit(kind: str, subject: str, text: str, link_path: str | None = None, dedupe: float = DEDUPE) -> bool:
    """Queue a notification unless unconfigured or the same (kind, subject) was sent within `dedupe` s (default 15 minutes).
    The memory map is the hot path; the SQLite row (alert_dedupe, wall-clock) is only read on a memory miss and written
    when an alert is actually sent, so the dedupe also survives a restart/redeploy."""
    try:
        now = time.monotonic()
        key = (kind, subject)
        with _lock:
            expired = [k for k, t in _seen.items() if now - t > _window.get(k, DEDUPE)]
            for k in expired:
                del _seen[k]
                _window.pop(k, None)
            if expired:
                _db_forget(expired)
            if key in _seen:
                return False
            wall = time.time()
            hit = _db_lookup(kind, subject, wall)
            if hit:  # sent before a restart: warm the memory map with the remaining age
                _seen[key] = now - hit[0]
                if hit[1] != DEDUPE:
                    _window[key] = hit[1]
                return False
            _seen[key] = now
            if dedupe != DEDUPE:
                _window[key] = dedupe
            _db_store(kind, subject, wall, dedupe)
        pushed = webpush.admin_alert(kind, text, link_path) > 0  # Web Push to admin devices, independent of Telegram
        if config() is None:
            return pushed
        _submit(_deliver, text, link_path)
        return True
    except Exception as e:
        log.warning("notify failed: %s", type(e).__name__)
        return False


def _reset_memory() -> None:
    """Forget the in-memory state only (what a process restart does); the SQLite rows stay."""
    with _lock:
        _seen.clear()
        _window.clear()


def reset() -> None:
    _reset_memory()
    try:
        db.x("DELETE FROM alert_dedupe")
    except Exception:
        pass
