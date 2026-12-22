"""`pfh-agent pair`: ghép nối máy với hub bằng mã, không cần chép token bí mật.

Luồng: POST /api/agent/pair -> hiện mã -> long-poll GET /api/agent/pair/{id} tới khi admin duyệt,
rồi ghi token vào đúng nơi agent đọc cấu hình khi khởi động:
  Linux   /etc/pfh-agent.env (PFH_TOKEN=...)           [PFH_ENV_FILE / --env-file để đổi]
  macOS   ~/Library/LaunchAgents/vn.printfarhome.agent.plist (EnvironmentVariables.PFH_TOKEN)
  Windows %APPDATA%\\pfh-agent.json (khoá "token")      [--config / PFH_CONFIG để đổi]
Mã thoát: 0 thành công, 2 bị từ chối / hết hạn, 1 lỗi khác.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import time
from typing import Dict, List, Optional, Sequence, Tuple

import httpx

from . import __version__
from .config import default_config_paths
from .netutil import HTTP_REFUSED_MSG, http_allowed

log = logging.getLogger("pfh_agent.pair")

TOTAL_TIMEOUT = 600.0        # 10 phút
POLL_HTTP_TIMEOUT = 35.0     # hub giữ long-poll tối đa 25 s
POST_ATTEMPTS = 6
PAIR_WAIT_RETRY = 5.0
BACKOFF_MIN, BACKOFF_MAX = 1.0, 30.0
ENV_FILE = "/etc/pfh-agent.env"
PLIST_NAME = "vn.printfarhome.agent.plist"
UNIT_FILE = "/etc/systemd/system/pfh-agent.service"
TASK_NAME = "PrintFarHome Agent"

EXIT_OK, EXIT_ERR, EXIT_REJECTED = 0, 1, 2


class PairError(Exception):
    pass


class PairWindowTimeout(PairError):
    pass


# --------------------------------------------------------------------------- config target
def plist_path() -> str:
    return os.path.join(os.path.expanduser("~"), "Library", "LaunchAgents", PLIST_NAME)


def resolve_target(config: Optional[str], env_file: Optional[str],
                   environ: Dict[str, str], platform: str = sys.platform) -> Tuple[str, str]:
    """Return (kind, path), kind in env|plist|json."""
    config = config or environ.get("PFH_CONFIG")
    if config:
        return "json", config
    env_file = env_file or environ.get("PFH_ENV_FILE")
    if env_file:
        return "env", env_file
    if platform == "win32":
        return "json", default_config_paths(environ)[0]
    if platform == "darwin":
        return "plist", plist_path()
    return "env", ENV_FILE


def parse_env_text(text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def _read(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return f.read()
    except OSError:
        return None


def read_target(kind: str, path: str) -> Dict[str, str]:
    """Existing settings as {server, token, ...} (env-style keys lowercased for json)."""
    try:
        if kind == "env":
            t = _read(path)
            d = parse_env_text(t) if t is not None else {}
            return {"server": d.get("PFH_SERVER", ""), "token": d.get("PFH_TOKEN", "")}
        if kind == "plist":
            if not os.path.isfile(path):
                return {"server": "", "token": ""}
            with open(path, "rb") as f:
                ev = plistlib.load(f).get("EnvironmentVariables", {}) or {}
            return {"server": str(ev.get("PFH_SERVER", "")), "token": str(ev.get("PFH_TOKEN", ""))}
        t = _read(path)
        d = json.loads(t) if t else {}
        if not isinstance(d, dict):
            d = {}
        return {"server": str(d.get("server") or ""), "token": str(d.get("token") or "")}
    except (OSError, ValueError, plistlib.InvalidFileException) as e:
        raise PairError("Không đọc được cấu hình %s: %s" % (path, e))


def resolve_server(arg: Optional[str], environ: Dict[str, str], kind: str, path: str) -> str:
    server = (arg or environ.get("PFH_SERVER") or "").strip()
    if not server:
        server = read_target(kind, path)["server"].strip()
    if not server:
        for p in default_config_paths(environ):
            if os.path.isfile(p):
                t = _read(p)
                try:
                    d = json.loads(t or "{}")
                    server = str(d.get("server") or "").strip() if isinstance(d, dict) else ""
                except ValueError:
                    server = ""
                if server:
                    break
    server = server.rstrip("/")
    if not server:
        raise PairError("Thiếu --server / PFH_SERVER (và chưa có cấu hình cũ để lấy địa chỉ hub)")
    if not server.startswith(("http://", "https://")):
        raise PairError("server phải bắt đầu bằng http:// hoặc https://")
    return server


# --------------------------------------------------------------------------- writing
def _restrict_windows(path: str) -> None:
    user = "%s\\%s" % (os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", ""))
    try:
        subprocess.run(["icacls", path, "/inheritance:r", "/grant:r", user + ":(F)",
                        "SYSTEM:(F)", "Administrators:(F)"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except Exception:
        pass


def atomic_write(path: str, data: bytes) -> None:
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    try:
        st = os.stat(path)
    except OSError:
        st = None
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".pfh-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if os.name == "posix":
            os.chmod(tmp, 0o600)
            if st is not None and hasattr(os, "chown"):
                try:
                    os.chown(tmp, st.st_uid, st.st_gid)
                except OSError:
                    pass
        else:
            _restrict_windows(tmp)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_token(kind: str, path: str, token: str, server: str) -> None:
    if not token or any(c in token for c in "\r\n\x00"):
        raise PairError("Hub trả token không hợp lệ")
    if kind == "env":
        text = _read(path) or ""
        lines = text.splitlines()
        out: List[str] = []
        seen = {"PFH_TOKEN": False, "PFH_SERVER": False}
        for ln in lines:
            key = ln.split("=", 1)[0].strip() if "=" in ln and not ln.lstrip().startswith("#") else None
            if key == "PFH_TOKEN":
                if not seen["PFH_TOKEN"]:
                    out.append("PFH_TOKEN=" + token)
                seen["PFH_TOKEN"] = True
            elif key == "PFH_SERVER":
                seen["PFH_SERVER"] = True
                out.append(ln)
            else:
                out.append(ln)
        if not seen["PFH_SERVER"]:
            out.insert(0, "PFH_SERVER=" + server)
        if not seen["PFH_TOKEN"]:
            out.append("PFH_TOKEN=" + token)
        atomic_write(path, ("\n".join(out) + "\n").encode("utf-8"))
    elif kind == "plist":
        data: Dict[str, object] = {}
        if os.path.isfile(path):
            with open(path, "rb") as f:
                data = plistlib.load(f)
        ev = data.get("EnvironmentVariables")
        if not isinstance(ev, dict):
            ev = {}
        ev.setdefault("PFH_SERVER", server)
        ev["PFH_TOKEN"] = token
        data["EnvironmentVariables"] = ev
        data.setdefault("Label", "vn.printfarhome.agent")
        atomic_write(path, plistlib.dumps(data))
    else:
        data = {}
        t = _read(path)
        if t and t.strip():
            try:
                data = json.loads(t)
            except ValueError as e:
                raise PairError("%s không phải JSON hợp lệ: %s" % (path, e))
            if not isinstance(data, dict):
                raise PairError("%s phải là JSON object" % path)
        if not data.get("server"):
            data["server"] = server
        data["token"] = token
        atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))


# --------------------------------------------------------------------------- service handling
def _run(cmd: Sequence[str]) -> int:
    try:
        return subprocess.run(list(cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=60).returncode
    except Exception:
        return 1


def restart_service(kind: str, platform: str = sys.platform) -> Optional[str]:
    """Best effort: (re)start an already-installed service. Returns a message or None."""
    if platform == "win32":
        if _run(["schtasks", "/Query", "/TN", TASK_NAME]) != 0:
            return None
        _run(["schtasks", "/Change", "/TN", TASK_NAME, "/ENABLE"])
        _run(["schtasks", "/End", "/TN", TASK_NAME])
        _run(["schtasks", "/Run", "/TN", TASK_NAME])
        return "Đã khởi động lại tác vụ '%s'." % TASK_NAME
    if platform == "darwin":
        p = plist_path()
        if not os.path.isfile(p):
            return None
        _run(["launchctl", "unload", p])
        _run(["launchctl", "load", p])
        return "Đã nạp lại dịch vụ launchd."
    if os.path.isfile(UNIT_FILE) and hasattr(os, "geteuid") and os.geteuid() == 0:
        _run(["systemctl", "enable", "pfh-agent"])
        if _run(["systemctl", "restart", "pfh-agent"]) == 0:
            return "Đã khởi động lại dịch vụ pfh-agent."
    return None


# --------------------------------------------------------------------------- output
def _os_name() -> str:
    from .client import os_name
    return os_name()


def print_box(code: str, name: str = "", out=None) -> None:
    out = out or sys.stdout
    lines = [
        "",
        "MÃ GHÉP NỐI:  %s" % code,
        "",
        "1. Mở trang quản trị Print Far Home trên máy khác.",
        "2. Vào  Thiết bị  ->  Máy đang chờ ghép nối.",
        "3. Chọn máy này (%s) và nhập mã ở trên." % socket.gethostname(),
    ]
    if name:
        lines.append("   Tên gợi ý khi duyệt: %s" % name)
    lines += ["", "Mã có hiệu lực 10 phút. Đang chờ bạn duyệt (Ctrl+C để huỷ)...", ""]
    width = max(len(s) for s in lines) + 4
    print("+" + "-" * width + "+", file=out)
    for s in lines:
        print("|  " + s.ljust(width - 2) + "|", file=out)
    print("+" + "-" * width + "+", file=out, flush=True)


def _err(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- main flow
def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
        return d if isinstance(d, str) else ""
    except (ValueError, AttributeError):
        return ""


def request_pair(client: httpx.Client, server: str, sleep=time.sleep, now=time.monotonic) -> dict:
    body = {"hostname": socket.gethostname()[:100], "os": _os_name(), "version": __version__}
    delay = BACKOFF_MIN
    last = ""
    deadline = now() + TOTAL_TIMEOUT
    attempt = 0
    told = set()
    while attempt < POST_ATTEMPTS:
        try:
            r = client.post(server + "/api/agent/pair", json=body)
        except httpx.HTTPError as e:
            attempt += 1
            last = "%s: %s" % (type(e).__name__, e)
            _err("Chưa kết nối được hub (%s) — thử lại sau %.0fs" % (last, delay))
            sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)
            continue
        if r.status_code == 200:
            try:
                d = r.json()
                if d["pair_id"] and d["poll_secret"] and d["code"]:
                    return d
            except (ValueError, KeyError, TypeError):
                pass
            raise PairError("Hub trả dữ liệu ghép nối không hợp lệ")
        if r.status_code in (403, 429):
            # 403: admin chưa mở cửa sổ ghép nối -> chờ 5 s; 429: backoff. Cả hai trong hạn 10 phút.
            if now() >= deadline:
                raise PairWindowTimeout("Hết thời gian chờ chủ máy mở ghép nối")
            if r.status_code == 403:
                if 403 not in told:
                    told.add(403)
                    _err(_detail(r) or "Hub chưa cho phép ghép nối.")
                    _err("Đang chờ chủ máy mở ghép nối… (tự thử lại)")
                sleep(PAIR_WAIT_RETRY)
            else:
                if 429 not in told:
                    told.add(429)
                    _err(_detail(r) or "Quá nhiều yêu cầu ghép nối, đang thử lại sau.")
                sleep(delay)
                delay = min(delay * 2, BACKOFF_MAX)
            continue
        if r.status_code >= 500:
            attempt += 1
            last = "HTTP %d" % r.status_code
            sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)
            continue
        if r.status_code == 404:
            raise PairError("Hub không hỗ trợ ghép nối bằng mã (cần cập nhật hub)")
        raise PairError("Hub từ chối yêu cầu ghép nối (HTTP %d)" % r.status_code)
    raise PairError("Không kết nối được hub sau %d lần thử (%s)" % (POST_ATTEMPTS, last))


def wait_approval(client: httpx.Client, server: str, info: dict,
                  sleep=time.sleep, now=time.monotonic) -> Optional[dict]:
    """Return approved dict, or None if rejected/expired (410) / timed out."""
    deadline = now() + min(float(info.get("expires_in") or TOTAL_TIMEOUT), TOTAL_TIMEOUT)
    url = "%s/api/agent/pair/%s" % (server, info["pair_id"])
    headers = {"Authorization": "Bearer " + info["poll_secret"]}
    delay = BACKOFF_MIN
    while now() < deadline:
        try:
            r = client.get(url, headers=headers, timeout=POLL_HTTP_TIMEOUT)
        except httpx.HTTPError as e:
            _err("Lỗi mạng khi chờ duyệt (%s: %s) — thử lại sau %.0fs" % (type(e).__name__, e, delay))
            sleep(delay)
            delay = min(delay * 2, BACKOFF_MAX)
            continue
        if r.status_code == 410:
            return None
        if r.status_code == 200:
            delay = BACKOFF_MIN
            try:
                d = r.json()
            except ValueError:
                d = {}
            if d.get("status") == "approved" and d.get("token"):
                return d
            continue  # pending: hub already held the request, poll again
        _err("Hub trả HTTP %d — thử lại sau %.0fs" % (r.status_code, delay))
        sleep(delay)
        delay = min(delay * 2, BACKOFF_MAX)
    return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pfh-agent pair",
                                description="Ghép nối máy này với hub bằng mã (không cần token)")
    p.add_argument("--server", help="Hub URL (hoặc PFH_SERVER / file cấu hình hiện có)")
    p.add_argument("--name", help="Tên gợi ý hiển thị khi admin duyệt")
    p.add_argument("--config", help="Ghi token vào file JSON này (PFH_CONFIG)")
    p.add_argument("--env-file", help="Ghi token vào file env này (PFH_ENV_FILE, mặc định %s trên Linux)" % ENV_FILE)
    p.add_argument("--no-service", action="store_true",
                   help="Không tự khởi động lại dịch vụ sau khi ghép nối (installer dùng)")
    return p


def run_pair(argv: Sequence[str], environ: Optional[Dict[str, str]] = None,
             sleep=time.sleep, now=time.monotonic) -> int:
    environ = dict(os.environ) if environ is None else environ
    args = build_parser().parse_args(list(argv))
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    try:
        kind, path = resolve_target(args.config, args.env_file, environ)
        if kind == "plist" and not args.no_service and hasattr(os, "geteuid") and os.geteuid() == 0:
            # The macOS agent is a per-user LaunchAgent; as root we would write root's plist and
            # could start a second, root-owned agent with the same token.
            raise PairError("Trên macOS hãy chạy KHÔNG dùng sudo: ~/.pfh-agent/venv/bin/pfh-agent pair")
        server = resolve_server(args.server, environ, kind, path)
        if not http_allowed(server, environ):
            raise PairError(HTTP_REFUSED_MSG)
        if not os.access(os.path.dirname(os.path.abspath(path)) or ".", os.W_OK) and not os.path.exists(path):
            raise PairError("Không ghi được vào %s (cần chạy bằng sudo / quyền quản trị?)" % path)
        if os.path.exists(path) and not os.access(path, os.W_OK):
            raise PairError("Không ghi được vào %s (cần chạy bằng sudo / quyền quản trị?)" % path)
        with httpx.Client(timeout=20.0, follow_redirects=False) as client:
            info = request_pair(client, server, sleep, now)
            print_box(str(info["code"]), args.name or "")
            res = wait_approval(client, server, info, sleep, now)
        if res is None:
            _err("Yêu cầu ghép nối bị từ chối hoặc đã hết hạn. Chạy lại: pfh-agent pair")
            return EXIT_REJECTED
        write_token(kind, path, str(res["token"]), server)
    except PairWindowTimeout as e:
        _err("%s. Chạy lại: pfh-agent pair" % e)
        return EXIT_REJECTED
    except PairError as e:
        _err("Lỗi ghép nối: %s" % e)
        return EXIT_ERR
    except KeyboardInterrupt:
        _err("Đã huỷ ghép nối.")
        return EXIT_ERR
    except OSError as e:
        _err("Lỗi ghi cấu hình: %s" % e)
        return EXIT_ERR
    print("Ghép nối thành công! Đã lưu token vào %s" % path, flush=True)
    if not args.no_service:
        msg = restart_service(kind)
        if msg:
            print(msg, flush=True)
    return EXIT_OK
