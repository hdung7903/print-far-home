"""Detect a reverse proxy that is not listed in FORWARDED_ALLOW_IPS.

uvicorn's ProxyHeadersMiddleware rewrites scope["client"] from X-Forwarded-For only for trusted
peers and leaves the header untouched otherwise. If a request still carries X-Forwarded-For but
the client address is not one of the forwarded addresses, the peer is an untrusted proxy: every
visitor then shares that proxy's address for the per-client login limiter.
"""
import logging
import time

log = logging.getLogger("pfh")

untrusted_proxy: dict | None = None  # {"peer": ip, "forwarded_for": str, "at": ts}


def observe(scope) -> None:
    global untrusted_proxy
    xff = None
    for k, v in scope.get("headers", []):
        if k == b"x-forwarded-for":
            xff = v.decode("latin-1")
            break
    client = scope.get("client")
    if not xff or not client:
        return
    peer = client[0]
    if peer in {a.strip() for a in xff.split(",")}:
        return  # trusted proxy: uvicorn already took the client address from the header
    first = untrusted_proxy is None or untrusted_proxy["peer"] != peer
    untrusted_proxy = {"peer": peer, "forwarded_for": xff[:200], "at": time.time()}
    if first:
        log.warning("Request with X-Forwarded-For from untrusted peer %s: set FORWARDED_ALLOW_IPS=%s "
                    "if this is your reverse proxy (otherwise all visitors share one login-limiter bucket)",
                    peer, peer)
