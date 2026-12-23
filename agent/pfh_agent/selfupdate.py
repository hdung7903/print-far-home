"""Self-update: download the wheel the hub offers, verify sha256, pip-install into our own venv.

The download URL is built from the agent's own configured server; the URL in the hub message is ignored.
The sha256 comes from the same hub, so it only guards against corruption. Authenticity comes from an ed25519
signature over a manifest {name, version, sha256} made at build time (docs/signed-updates.md): when
update_keys.TRUSTED_KEYS is non-empty an update without a valid signature is refused. With no keys embedded
(transition) behaviour is sha256 only. Updates only run over https / tailnet / loopback."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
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

from . import bootstrap, ed25519, update_keys

log = logging.getLogger("pfh_agent.selfupdate")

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


SIGN_DOMAIN = b"pfh-agent-update-v1\n"  # prefixed to the manifest before signing: a key reused elsewhere cannot cross over
LATCH_NAME = "signing_required"


def _latch_path() -> str:
    return os.path.join(bootstrap.state_dir(), LATCH_NAME)


_latch_error = ""  # why the last latch write failed, shown in diagnostics


def _read_latch_keys() -> list:
    """Public keys recorded in the latch (base64 strings). Only a file that is ours and closed to others is believed:
    a planted latch must not be able to add trusted keys."""
    path = _latch_path()
    if not bootstrap._trusted(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            keys = json.load(f).get("keys", [])
        return [k for k in keys if isinstance(k, str)]
    except (OSError, ValueError, AttributeError):
        return []


def write_latch() -> None:
    """Record "signing required" plus the trusted keys. Called from bootstrap.confirm_healthy() (the running version
    proved itself), not at every start. From then on unsigned updates are refused even if a later version ships an
    empty key list (or is a rollback target without keys), and the recorded keys stay trusted when the compiled
    list is empty. No-op while TRUSTED_KEYS is empty. A failed write is kept in _latch_error for diagnostics."""
    global _latch_error
    if not update_keys.TRUSTED_KEYS:
        return
    path = _latch_path()
    want = json.dumps({"keys": [k.strip() for k in update_keys.TRUSTED_KEYS]}, sort_keys=True)
    try:
        if os.path.lexists(path):
            with open(path, "r", encoding="utf-8") as f:
                if f.read().strip() == want:
                    _latch_error = ""
                    return
        bootstrap.ensure_private_dir(os.path.dirname(path))
        _write_private(path, want + "\n")
        _latch_error = ""
    except OSError as e:
        _latch_error = "%s: %s" % (type(e).__name__, e)
        log.warning("Không ghi được dấu bắt buộc chữ ký %s: %s", path, e)


def signing_latch() -> bool:
    """True when signatures are required: trusted keys are compiled in, or a latch was written by an earlier keyed
    version (one-way: a later release cannot switch the requirement off)."""
    return bool(update_keys.TRUSTED_KEYS) or os.path.lexists(_latch_path())


def trusted_keys() -> list:
    """Trusted public keys as raw bytes: the compiled list, or the latched keys when that is empty. Malformed or
    small-order entries are ignored (and logged)."""
    out = []
    for k in (update_keys.TRUSTED_KEYS or _read_latch_keys()):
        try:
            raw = base64.b64decode(k.strip(), validate=True)
        except (binascii.Error, ValueError, AttributeError):
            raw = b""
        if len(raw) == 32 and not ed25519.is_small_order(raw):
            out.append(raw)
        else:
            log.warning("Bỏ qua khóa cập nhật không hợp lệ trong update_keys.py")
    return out


def signing_status() -> Tuple[str, str]:
    """(status, detail) for diagnostics: ok = signed updates enforced, info = transition (sha256 only)."""
    if _latch_error:
        return "fail", "Không ghi được dấu bắt buộc chữ ký (%s): sau khi quay về bản không có khóa, agent có thể không còn bắt buộc chữ ký." % _latch_error[:120]
    required = signing_latch()
    if not update_keys.TRUSTED_KEYS:
        if required and trusted_keys():
            return "ok", "Bản này không có khóa nhúng, đang dùng %d khóa đã chốt từ bản trước; chỉ nhận cập nhật có chữ ký." % len(trusted_keys())
        if required:
            return "fail", "Agent từng bắt buộc chữ ký nhưng không có khóa nào dùng được: mọi cập nhật sẽ bị từ chối."
        return "info", "Agent chưa có khóa công khai: cập nhật chỉ kiểm SHA-256, chưa kiểm chữ ký (chế độ chuyển tiếp)."
    if not trusted_keys():
        return "fail", "update_keys.py có khóa nhưng không khóa nào hợp lệ: mọi cập nhật sẽ bị từ chối."
    return "ok", "Chỉ nhận cập nhật có chữ ký ed25519 hợp lệ (%d khóa tin cậy)." % len(trusted_keys())


def verify_signature(version: str, sha: str, manifest: str, signature: str) -> None:
    """Raise UpdateError unless the update is acceptable under the embedded keys. `sha` is the sha256 of the
    wheel we actually downloaded. Transition mode (no keys now, never latched) = nothing to check."""
    if not signing_latch():
        return
    keys = trusted_keys()
    if not keys:
        raise UpdateError("Từ chối cập nhật: không có khóa tin cậy hợp lệ trong agent")
    if not manifest or not signature:
        log.warning("Từ chối cập nhật %s: gói không có chữ ký", version)
        raise UpdateError("Từ chối cập nhật: gói không có chữ ký")
    try:
        sig = base64.b64decode(signature.strip(), validate=True)
        msg = SIGN_DOMAIN + manifest.encode("utf-8")
    except (binascii.Error, ValueError, UnicodeEncodeError):  # UnicodeEncodeError: lone surrogates in the manifest
        log.warning("Từ chối cập nhật %s: chữ ký/manifest sai định dạng", version)
        raise UpdateError("Từ chối cập nhật: chữ ký không hợp lệ")
    if not any(ed25519.verify(k, msg, sig) for k in keys):
        log.warning("Từ chối cập nhật %s: chữ ký không hợp lệ", version)
        raise UpdateError("Từ chối cập nhật: chữ ký không hợp lệ")
    try:
        m = json.loads(manifest)
    except ValueError:
        m = None
    if (not isinstance(m, dict) or m.get("name") != wheel_name(version) or m.get("version") != version
            or m.get("sha256") != sha):  # exact: sha is our own lowercase hex digest
        log.warning("Từ chối cập nhật %s: manifest không khớp gói (tên/phiên bản/sha256)", version)
        raise UpdateError("Từ chối cập nhật: manifest không khớp gói")


def apply(server: str, version: str, sha256: str, current: str, auto_update: bool = True,
          manifest: str = "", signature: str = "") -> None:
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
        verify_signature(version, got, manifest, signature)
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
