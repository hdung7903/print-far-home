"""Self-update: download the package the hub offers, verify sha256, pip-install into our own venv."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from typing import Optional

import httpx

RESTART_EXIT_CODE = 75  # EX_TEMPFAIL: service managers restart us (systemd Restart=always, launchd KeepAlive)
BACKOFF = 6 * 3600
PIP_TIMEOUT = 900
MAX_BYTES = 50 * 1024 * 1024


class UpdateError(Exception):
    pass


def default_backoff_path() -> str:
    from .state import default_state_path
    return os.path.join(os.path.dirname(default_state_path()), "update.json")


def backoff_active(path: str, now: Optional[float] = None) -> bool:
    try:
        with open(path, "r", encoding="utf-8") as f:
            failed = float(json.load(f).get("failed_at", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return ((now or time.time()) - failed) < BACKOFF


def record_failure(path: str, now: Optional[float] = None) -> None:
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"failed_at": now or time.time()}, f)
    except OSError:
        pass


def clear_failure(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def download(url: str, dest: str) -> str:
    """Stream url to dest; returns its sha256 hex. No credentials are sent."""
    h = hashlib.sha256()
    size = 0
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0), follow_redirects=True) as c:
        with c.stream("GET", url) as r:
            if r.status_code != 200:
                raise UpdateError("Tải gói lỗi: HTTP %d" % r.status_code)
            with open(dest, "wb") as f:
                for chunk in r.iter_bytes(65536):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise UpdateError("Gói quá lớn")
                    h.update(chunk)
                    f.write(chunk)
    return h.hexdigest()


def pip_install(path: str) -> None:
    p = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir", "--upgrade", path],
                       capture_output=True, text=True, timeout=PIP_TIMEOUT)
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-3:]
        raise UpdateError("pip lỗi (mã %d): %s" % (p.returncode, " | ".join(tail)[:300]))


def apply(url: str, sha256: str) -> None:
    """Download + verify + install. Raises UpdateError; the old install stays untouched on any failure before pip."""
    want = (sha256 or "").strip().lower()
    if len(want) != 64 or any(ch not in "0123456789abcdef" for ch in want):
        raise UpdateError("Thiếu sha256 hợp lệ")
    if not url.startswith(("http://", "https://")):
        raise UpdateError("URL gói không hợp lệ")
    d = tempfile.mkdtemp(prefix="pfh-update-")
    path = os.path.join(d, "pfh_agent.tar.gz")
    try:
        got = download(url, path)
        if got != want:
            raise UpdateError("SHA-256 không khớp — từ chối cài gói")
        pip_install(path)
    except UpdateError:
        raise
    except (httpx.HTTPError, OSError, subprocess.SubprocessError) as e:
        raise UpdateError("%s: %s" % (type(e).__name__, e))
    finally:
        try:
            os.unlink(path)
            os.rmdir(d)
        except OSError:
            pass
