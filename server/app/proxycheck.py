"""Detect a reverse proxy that is not listed in FORWARDED_ALLOW_IPS.

uvicorn's ProxyHeadersMiddleware rewrites scope["client"] from X-Forwarded-For only for trusted
peers and leaves the header untouched otherwise. If a request still carries X-Forwarded-For but
the client address is not one of the forwarded addresses, the peer is an untrusted proxy (or a
client sending the header itself): every visitor behind a real proxy then shares that proxy's
address for the per-client login limiter.
"""
import logging
import threading
import time
from collections import OrderedDict

log = logging.getLogger("pfh")

MAX_PEERS = 64
_lock = threading.Lock()
_peers: "OrderedDict[str, dict]" = OrderedDict()  # peer -> {"count", "first", "last"}


def observe(scope) -> None:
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
    now = time.time()
    with _lock:
        rec = _peers.get(peer)
        if rec:
            rec["count"] += 1
            rec["last"] = now
            _peers.move_to_end(peer)
            return
        _peers[peer] = {"count": 1, "first": now, "last": now}
        while len(_peers) > MAX_PEERS:
            _peers.popitem(last=False)
    # logged once per distinct peer (bounded), never per request
    log.warning("Request with X-Forwarded-For from untrusted peer %s. Only if this is your reverse proxy, "
                "set FORWARDED_ALLOW_IPS=%s (otherwise all visitors share one login-limiter bucket).",
                peer, peer)


def seen() -> list[dict]:
    """Distinct untrusted peers, most requests first."""
    with _lock:
        items = [{"peer": p, **r} for p, r in _peers.items()]
    return sorted(items, key=lambda r: r["count"], reverse=True)


def reset() -> None:
    with _lock:
        _peers.clear()
