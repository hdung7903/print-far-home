"""Channel classification (CONTRACT-v3): "admin" vs "print", decided by the raw socket only.

Never from X-Forwarded-For / Host. The wrapper runs OUTSIDE uvicorn's ProxyHeadersMiddleware, so
scope["client"] / scope["server"] are still the real TCP addresses when classify() looks at them.
"""
import ipaddress
import json
import logging
import os
import shutil
import socket
import struct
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
def parse_spec(spec: str) -> tuple:
    """(custom CIDRs, tailscale keyword present). Comma separated; `none`/empty = nothing."""
    custom = []
    ts = False
    for part in (spec or "").replace(";", ",").split(","):
        part = part.strip()
        if not part or part.lower() == "none":
            continue
        if part.lower() == "tailscale":
            ts = True
            continue
        try:
            custom.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            log.warning("ADMIN_NETWORKS: bỏ qua giá trị không hợp lệ %r", part)
    return tuple(custom), ts


def tailscale_nets() -> tuple:
    return tuple(ipaddress.ip_network(n) for n in TAILSCALE_NETS.split(","))


def parse_networks(spec: str) -> tuple:
    """All CIDRs of a spec; `tailscale` expands to the tailnet ranges."""
    custom, ts = parse_spec(spec)
    return custom + (tailscale_nets() if ts else ())


def networks() -> tuple:
    return parse_networks(config.ADMIN_NETWORKS)


def includes_tailscale() -> bool:
    ts = tailscale_nets()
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


# Addresses Tailscale really reports for THIS host (refreshed in the background, never in classify()).
_known_tailnet: frozenset = frozenset()


def set_known_tailnet_ips(ips) -> None:
    global _known_tailnet
    _known_tailnet = frozenset(a for a in (_addr(i) for i in ips) if a is not None)


def known_tailnet_ips() -> frozenset:
    return _known_tailnet


def refresh_known_tailnet() -> list[str]:
    """Blocking (runs the CLI): call via asyncio.to_thread. Keeps the old set if detection came back empty."""
    ips = tailscale_info(True)["ips"]
    if ips:
        set_known_tailnet_ips(ips)
    return ips


def classify(scope) -> str:
    """Raw socket classification. Explicit CIDRs: both peer and local address inside. `tailscale` keyword:
    both inside the tailnet ranges AND the local address is one Tailscale reports for this host."""
    custom, ts = parse_spec(config.ADMIN_NETWORKS)
    client, server = scope.get("client"), scope.get("server")
    if not (custom or ts) or not client or not server:
        return "print"
    if custom and _in(client[0], custom) and _in(server[0], custom):
        return "admin"
    if ts and _in(client[0], tailscale_nets()) and _in(server[0], tailscale_nets()):
        local = _addr(server[0])
        if local is not None and local in _known_tailnet:
            return "admin"
    return "print"


# ---------------------------------------------------------------- forced "admin" listener (Docker)

ROUTE_FILE = "/proc/net/route"


def in_container() -> bool:
    return os.environ.get("PFH_IN_CONTAINER", "").strip() == "1"


def container_gateway(path: str | None = None) -> str | None:
    """Default gateway from /proc/net/route (little-endian hex of the 00000000 destination)."""
    try:
        with open(path or ROUTE_FILE) as f:
            for line in f.read().splitlines()[1:]:
                p = line.split()
                if len(p) > 2 and p[1] == "00000000":
                    return socket.inet_ntoa(struct.pack("<L", int(p[2], 16)))
    except (OSError, ValueError, struct.error):
        pass
    return None


def forced_admin_ok(scope) -> bool:
    """The dedicated admin listener only trusts loopback peers, plus (in a container) Docker's gateway,
    which is where a host-side 127.0.0.1:8081 -> 8001 port forward appears from."""
    client = scope.get("client")
    if not client:
        return False
    a = _addr(client[0])
    if a is None:
        return False
    if a.is_loopback:
        return True
    if in_container() and os.environ.get("ADMIN_TRUST_TAILNET", "").strip().lower() in ("1", "true", "yes") \
            and any(a.version == n.version and a in n for n in tailscale_nets()):
        # Operator published the admin port on the host's Tailscale IP (e.g. "100.x.y.z:8091:8001");
        # Docker DNAT keeps the tailnet peer's own 100.x / fd7a: source address.
        return True
    if in_container() and not host_network():
        # Docker bridge gateways: the first host of each private subnet this container is attached to
        # (a host-side port forward arrives from there). Never in host network mode (LAN router).
        return a in bridge_gateways()
    return False


def bridge_gateways(path: str | None = None) -> set:
    """Real next-hop addresses from the Gateway column of /proc/net/route (default route + any non-zero gateway)."""
    out = set()
    try:
        with open(path or ROUTE_FILE) as f:
            for line in f.read().splitlines()[1:]:
                p = line.split()
                if len(p) < 3:
                    continue
                gw = int(p[2], 16)
                if gw == 0:
                    continue
                a = ipaddress.IPv4Address(socket.inet_ntoa(struct.pack("<L", gw)))
                if a.is_private and not a.is_loopback:
                    out.add(a)
    except (OSError, ValueError, struct.error):
        pass
    return out


def host_network(sys_net: str = "/sys/class/net") -> bool:
    """True when the container shares the host's network namespace (network_mode: host):
    the host's own docker0 bridge is then visible."""
    return os.path.exists(os.path.join(sys_net, "docker0"))


def network_label(ip: str) -> str:
    """tailnet | loopback | lan | public (for the pairing confirmation card)."""
    a = _addr(ip)
    if a is None:
        return "public"
    if any(a.version == n.version and a in n for n in tailscale_nets()):
        return "tailnet"
    if a.is_loopback:
        return "loopback"
    if a.is_private or a.is_link_local:
        return "lan"
    return "public"


def ip_key(ip: str) -> str:
    """Rate-limit key: IPv4-mapped normalised to IPv4, IPv6 grouped by /64."""
    a = _addr(ip)
    if a is None:
        return str(ip)
    if a.version == 6:
        return str(ipaddress.ip_network((int(a) >> 64 << 64, 64)))
    return str(a)


# Published Cloudflare edge ranges (https://www.cloudflare.com/ips/).
CLOUDFLARE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
    "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22", "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32",
    "2405:b500::/32", "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32"))


def cloudflare_mode() -> str:
    """off | edge (header trusted only from Cloudflare ranges) | tunnel (all public traffic arrives through
    cloudflared, so the header is also trusted when the resolved client is a private/internal hop)."""
    v = os.environ.get("TRUST_CLOUDFLARE", "false").strip().lower()
    if v == "tunnel":
        return "tunnel"
    return "edge" if v in ("1", "true", "yes", "edge") else "off"


def trust_cloudflare() -> bool:
    return cloudflare_mode() != "off"


def cloudflare_real_ip(app):
    """Runs AFTER proxy headers. When the resolved client is a Cloudflare edge, use CF-Connecting-IP.
    The header is trusted only from Cloudflare ranges, so a direct client cannot spoof it."""
    async def asgi(scope, receive, send):
        mode = cloudflare_mode() if scope["type"] in ("http", "websocket") else "off"
        if mode != "off":
            client = scope.get("client")
            a = _addr(client[0]) if client else None
            from_edge = a is not None and any(a.version == n.version and a in n for n in CLOUDFLARE_NETS)
            via_tunnel = mode == "tunnel" and a is not None and not a.is_global
            if via_tunnel and config.CLOUDFLARED_IPS:  # restrict to the configured cloudflared peers
                via_tunnel = _in(a, parse_networks(config.CLOUDFLARED_IPS))
            if from_edge or via_tunnel:
                raw = next((v for k, v in scope.get("headers", []) if k == b"cf-connecting-ip"), None)
                real = _addr(raw.decode("latin-1").strip()) if raw else None
                if real is not None:
                    scope["client"] = (str(real), client[1])
        await app(scope, receive, send)
    return asgi


def wrap(app, forced: str | None):
    """ASGI wrapper: set scope["pfh_channel"], THEN apply proxy headers (so XFF cannot influence it)."""
    inner = ProxyHeadersMiddleware(cloudflare_real_ip(app), trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))

    async def asgi(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            if forced == "admin":
                scope["pfh_channel"] = "admin" if forced_admin_ok(scope) else "print"
            else:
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


_hn = host_network  # original, for tests
