"""Quy tắc http: chỉ cho http thường khi đường truyền đã được xác thực/mã hoá bởi lớp dưới."""
from __future__ import annotations

import ipaddress
from typing import Dict, Optional
from urllib.parse import urlsplit

_TS_V4 = ipaddress.ip_network("100.64.0.0/10")
_TS_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
_TRUE = {"1", "true", "yes", "on"}


def allow_http_env(environ: Dict[str, str], file_value=None) -> bool:
    v = environ.get("PFH_ALLOW_HTTP")
    if v in (None, ""):
        v = file_value
    return str(v).strip().lower() in _TRUE if v is not None else False


def trusted_http_host(host: str) -> bool:
    host = (host or "").strip().strip("[]").rstrip(".").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".ts.net"):
        return True
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return True
    return ip in (_TS_V4 if ip.version == 4 else _TS_V6)


def http_allowed(url: str, environ: Optional[Dict[str, str]] = None, file_value=None) -> bool:
    """True for https, or http to loopback / Tailscale; else only with PFH_ALLOW_HTTP=1."""
    try:
        parts = urlsplit((url or "").strip())
        scheme, host = parts.scheme.lower(), parts.hostname or ""
    except ValueError:
        return False
    if scheme == "https":
        return bool(host)
    if scheme != "http":
        return False
    if trusted_http_host(host):
        return True
    if environ is None:
        import os
        environ = os.environ
    return allow_http_env(environ, file_value)


HTTP_REFUSED_MSG = ("Địa chỉ hub dùng http:// qua mạng không được xác thực. Hãy dùng https://, địa chỉ Tailscale "
                    "(100.x / *.ts.net) hoặc localhost; nếu chỉ dùng trong LAN tin cậy, đặt PFH_ALLOW_HTTP=1.")
