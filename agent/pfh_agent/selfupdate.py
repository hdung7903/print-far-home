"""Self-update: download the wheel the hub offers, verify sha256, pip-install into our own venv.

The download URL is built from the agent's own configured server; the URL in the hub message is ignored.
The sha256 comes from the same hub, so it only guards against corruption: the real fix is an ed25519-signed
package (future, see docs/CONTRACT-v6.md). Until then updates only run over https / tailnet / loopback."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import zipfile
import subprocess
import sys
import tempfile
import time
from typing import Optional, Tuple
from urllib.parse import urlsplit

import httpx

from . import bootstrap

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


INSECURE_MSG = "Từ chối cập nhật qua kết nối không mã hoá"
OPT_OUT_MSG = "Tự cập nhật đã bị tắt trên máy này (auto_update=false / PFH_NO_AUTO_UPDATE=1)"
_VER_RE = re.compile(r"^[0-9]+(\.[0-9]+){0,3}$")


def parse_version(v: str) -> Tuple[int, ...]:
    v = (v or "").strip()
    if not _VER_RE.match(v):
        return ()
    return tuple(int(x) for x in v.split("."))


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    if not a or not b:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def secure_server(server: str) -> bool:
    """https, or http to loopback / tailnet only (PFH_ALLOW_HTTP is NOT enough for code updates)."""
    from .netutil import trusted_http_host
    try:
        u = urlsplit((server or "").strip())
    except ValueError:
        return False
    host = u.hostname or ""
    if u.scheme.lower() == "https":
        return bool(host)
    # Names (*.ts.net, localhost aliases) are not enough over plain http: if MagicDNS is down a LAN DNS spoof could
    # point them elsewhere. Only literal loopback / tailnet IPs qualify; use https for ts.net names.
    if host.rstrip(".").lower().endswith(".ts.net"):
        return False
    return u.scheme.lower() == "http" and trusted_http_host(host)


def wheel_name(version: str) -> str:
    return "pfh_agent-%s-py3-none-any.whl" % version


def check(server: str, version: str, current: str, auto_update: bool = True) -> None:
    """Policy gate, raises UpdateError. Applies to forced updates too."""
    if not auto_update:
        raise UpdateError(OPT_OUT_MSG)
    if not secure_server(server):
        raise UpdateError(INSECURE_MSG)
    if not parse_version(version):
        raise UpdateError("Phiên bản cập nhật không hợp lệ")
    if not is_newer(version, current):
        raise UpdateError("Từ chối cập nhật: chỉ nhận bản mới hơn (%s -> %s)" % (current, version))


def download(url: str, dest: str) -> str:
    """Stream url to dest; returns its sha256 hex. No credentials sent, redirects are refused."""
    h = hashlib.sha256()
    size = 0
    with httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0), follow_redirects=False) as c:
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


def pip_args(path: str) -> list:
    return bootstrap.pip_args(path)  # one definition: the rollback in bootstrap must use the very same safe flags


def _req_name(req: str) -> Optional[str]:
    base, _, marker = req.partition(";")
    if "extra" in marker:
        return None
    if "win32" in marker and "!=" not in marker and sys.platform != "win32":
        return None
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", base)
    return m.group(1) if m else None


def check_deps(path: str) -> None:
    """Fail clearly if the wheel needs a dependency that is not installed (we never go to PyPI)."""
    from importlib import metadata
    try:
        with zipfile.ZipFile(path) as z:
            name = next((n for n in z.namelist() if n.endswith(".dist-info/METADATA")), "")
            text = z.read(name).decode("utf-8", "replace") if name else ""
    except (zipfile.BadZipFile, OSError):
        raise UpdateError("Gói wheel không hợp lệ")
    missing = []
    for line in text.splitlines():
        if line.startswith("Requires-Dist:"):
            n = _req_name(line.split(":", 1)[1])
            if n:
                try:
                    metadata.version(n)
                except metadata.PackageNotFoundError:
                    missing.append(n)
    if missing:
        raise UpdateError("Bản mới cần thư viện chưa cài (%s); hãy cài lại agent bằng install script" % ", ".join(missing))


def pip_install(path: str) -> None:
    check_deps(path)
    p = subprocess.run(pip_args(path), capture_output=True, text=True, timeout=PIP_TIMEOUT)
    if p.returncode != 0:
        tail = (p.stderr or p.stdout or "").strip().splitlines()[-3:]
        raise UpdateError("pip lỗi (mã %d): %s" % (p.returncode, " | ".join(tail)[:300]))


def apply(server: str, version: str, sha256: str, current: str, auto_update: bool = True) -> None:
    """Check policy, download + verify + install. Raises UpdateError; old install untouched on failure before pip."""
    check(server, version, current, auto_update)
    want = (sha256 or "").strip().lower()
    if len(want) != 64 or any(ch not in "0123456789abcdef" for ch in want):
        raise UpdateError("Thiếu sha256 hợp lệ")
    name = wheel_name(version)
    url = server.rstrip("/") + "/agent/" + name
    d = tempfile.mkdtemp(prefix="pfh-update-")
    path = os.path.join(d, name)
    try:
        got = download(url, path)
        if got != want:
            raise UpdateError("SHA-256 không khớp — từ chối cài gói")
        pip_install(path)
        _remember(path, version, current, got)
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


def _write_private(path: str, text: str) -> None:
    if os.path.lexists(path):
        os.unlink(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def _cached_sha(wheel: str) -> str:
    """sha256 recorded (from the verified download) when `wheel` was cached; "" if missing/untrusted/mismatching."""
    side = wheel + ".sha256"
    if not bootstrap._trusted(side):
        return ""
    try:
        want = open(side).read().strip()
    except OSError:
        return ""
    return want if re.fullmatch(r"[0-9a-f]{64}", want) and bootstrap.sha256_file(wheel) == want else ""


def _remember(path: str, version: str, current: str, sha: str) -> None:
    """After a successful install: cache the new wheel (max 2 kept) and write the pending-update marker that lets
    bootstrap roll back to `current` if `version` keeps failing to start. Never fails the update itself.
    prev_wheel is only set when we installed `current` by self-update earlier (its wheel is cached)."""
    try:
        prev = bootstrap.wheel_path(current)
        prev_sha = _cached_sha(prev) if os.path.isfile(prev) else ""  # hub-verified sha recorded when it was cached
        dest = bootstrap.wheel_path(version)
        bootstrap.ensure_private_dir(os.path.dirname(dest))
        shutil.copyfile(path, dest + ".tmp")
        os.chmod(dest + ".tmp", 0o600)  # bootstrap only trusts cached wheels that are ours and not group/world-writable
        os.replace(dest + ".tmp", dest)
        _write_private(dest + ".sha256", sha)  # the sha we verified against the hub, not one recomputed later
        bootstrap.prune_wheels(keep=(os.path.basename(dest), os.path.basename(prev)))
        bootstrap.write_marker(current, version, prev if prev_sha else "", prev_sha)
    except OSError:
        pass
