"""Channel classification (CONTRACT-v3): "admin" vs "print", decided by the raw socket only.

Never from X-Forwarded-For / Host. The wrapper runs OUTSIDE uvicorn's ProxyHeadersMiddleware, so
scope["client"] / scope["server"] are still the real TCP addresses when classify() looks at them.
"""
import ipaddress
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from functools import lru_cache

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import config
from .safe_env import safe_env

log = logging.getLogger("pfh")

TAILSCALE_NETS = "100.64.0.0/10,fd7a:115c:a1e0::/48"
TAILSCALE_TIMEOUT = 5
CACHE_SECONDS = 60


@lru_cache(maxsize=8)
def parse_networks(spec: str) -> tuple:
    """Comma separated CIDRs; `tailscale` expands to the tailnet ranges; `none` (or empty) = no network."""
    out = []
    for part in (spec or "").replace(";", ",").split(","):
        part = part.strip()
        if not part or part.lower() == "none":
            continue
        if part.lower() == "tailscale":
            out.extend(ipaddress.ip_network(n) for n in TAILSCALE_NETS.split(","))
            continue
        try:
            out.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("ADMIN_NETWORKS: bỏ qua giá trị không hợp lệ %r", part)
    return tuple(out)


def networks() -> tuple:
    return parse_networks(config.ADMIN_NETWORKS)


def includes_tailscale() -> bool:
    ts = parse_networks("tailscale")
    return any(n.version == t.version and n.overlaps(t) for n in networks() for t in ts)


def _addr(value):
    try:
        a = ipaddress.ip_address(str(value).split("%")[0])
    except ValueError:
        return None
    return a.ipv4_mapped if getattr(a, "ipv4_mapped", None) else a


def _in(value, nets) -> bool:
    a = _addr(value)
    return a is not None and any(a.version == n.version and a in n for n in nets)


def classify(scope) -> str:
    """Raw socket classification: admin only if BOTH peer and local address are in ADMIN_NETWORKS."""
    nets = networks()
    client, server = scope.get("client"), scope.get("server")
    if not nets or not client or not server:
        return "print"
    return "admin" if _in(client[0], nets) and _in(server[0], nets) else "print"


def wrap(app, forced: str | None):
    """ASGI wrapper: set scope["pfh_channel"], THEN apply proxy headers (so XFF cannot influence it)."""
    inner = ProxyHeadersMiddleware(app, trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))

    async def asgi(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope["pfh_channel"] = forced or classify(scope)
        await inner(scope, receive, send)
    return asgi


def channel_of(scope) -> str:
    return "admin" if scope.get("pfh_channel") == "admin" else "print"


# ---------------------------------------------------------------- Tailscale detection

def tailscale_bin() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    cands = []
    if sys.platform == "darwin":
        cands.append("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    elif sys.platform == "win32":
        for var in ("ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(var):
                cands.append(os.path.join(os.environ[var], "Tailscale", "tailscale.exe"))
    return next((c for c in cands if os.path.isfile(c)), None)


def _run(binary: str, *args: str) -> str:
    try:
        p = subprocess.run([binary, *args], capture_output=True, text=True, timeout=TAILSCALE_TIMEOUT,
                           env=safe_env(), stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout if p.returncode == 0 else ""


def _detect() -> dict:
    binary = tailscale_bin()
    ips: list[str] = []
    dns = None
    if binary:
        for flag in ("-4", "-6"):
            for line in _run(binary, "ip", flag).splitlines():
                a = _addr(line.strip())
                if a is not None and str(a) not in ips:
                    ips.append(str(a))
        try:
            name = (json.loads(_run(binary, "status", "--json") or "{}").get("Self") or {}).get("DNSName")
            dns = (name.rstrip(".") or None) if isinstance(name, str) else None
        except (ValueError, AttributeError):
            dns = None
    return {"ips": ips, "dns_name": dns}


_cache: tuple[float, dict] | None = None
_cache_lock = threading.Lock()


def tailscale_info(refresh: bool = False) -> dict:
    """{"ips": [...], "dns_name": str|None}; blocking (runs the CLI), cached ~60 s. Call via to_thread."""
    global _cache
    with _cache_lock:
        if refresh or _cache is None or time.monotonic() - _cache[0] > CACHE_SECONDS:
            _cache = (time.monotonic(), _detect())
        return dict(_cache[1])


def tailscale_ips(refresh: bool = False) -> list[str]:
    return tailscale_info(refresh)["ips"]


def admin_urls(info: dict) -> list[str]:
    """Where an admin can open the UI; derived from config, never from request headers."""
    urls = []
    if config.ADMIN_PORT:
        h = config.ADMIN_HOST
        h = "127.0.0.1" if h in ("0.0.0.0", "::", "") else h
        urls.append(f"http://{'[%s]' % h if ':' in h else h}:{config.ADMIN_PORT}")
    if networks() and includes_tailscale():
        for ip in info["ips"]:
            urls.append(f"http://{'[%s]' % ip if ':' in ip else ip}:{config.PORT}")
        if info["dns_name"]:
            urls.append(f"http://{info['dns_name']}:{config.PORT}")
    return urls
