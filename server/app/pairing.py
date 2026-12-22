"""In-memory pairing requests: a new print PC shows a code, the admin types it to approve (docs/CONTRACT-v3.md s.8)."""
import asyncio
import hashlib
import hmac
import re
import secrets
import threading
import time
import uuid

from . import channel

TTL = 600.0
APPROVED_GRACE = 120.0  # an approved request stays long enough for the agent to fetch its token
PER_IP = 3
GLOBAL = 30
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
LONG_POLL = 25.0

WINDOW = 600.0  # how long an admin action keeps pairing open

_lock = threading.Lock()
_reqs: dict[str, dict] = {}
_open_until = 0.0


class LimitError(Exception):
    pass


def normalize(code: str) -> str:
    return re.sub(r"[\s\-_]", "", code or "").upper()


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _sweep(now: float) -> None:
    for pid in [k for k, r in _reqs.items() if r["expires_at"] <= now]:
        del _reqs[pid]


def sweep(now: float | None = None) -> None:
    with _lock:
        _sweep(now or time.time())


def reset() -> None:
    global _open_until
    with _lock:
        _reqs.clear()
        _open_until = 0.0


def open_window(now: float | None = None) -> float:
    global _open_until
    now = now or time.time()
    with _lock:
        _open_until = now + WINDOW
        return _open_until


def close_window() -> None:
    global _open_until
    with _lock:
        _open_until = 0.0


def window_until(now: float | None = None) -> float | None:
    with _lock:
        return _open_until if _open_until > (now or time.time()) else None


def create(hostname: str, os_name: str, version: str, ip: str, now: float | None = None,
           admin: bool = False) -> dict:
    """admin=True (request came over the admin channel): skips the global cap, keeps the per-IP one."""
    now = now or time.time()
    key = channel.ip_key(ip)
    with _lock:
        _sweep(now)
        live = [r for r in _reqs.values() if r["status"] == "pending"]
        if (len(live) >= GLOBAL and not admin) or sum(1 for r in live if r["key"] == key) >= PER_IP:
            raise LimitError()
        used = {r["code"] for r in live}
        while True:
            code = "".join(secrets.choice(ALPHABET) for _ in range(8))
            if code not in used:
                break
        secret = secrets.token_urlsafe(32)
        pid = uuid.uuid4().hex
        _reqs[pid] = {"pair_id": pid, "hostname": hostname, "os": os_name, "version": version, "ip": ip, "key": key,
                      "code": code, "secret_sha": _digest(secret), "status": "pending", "token": None,
                      "agent_id": None, "via_admin": admin, "created_at": now, "expires_at": now + TTL, "waiters": []}
    return {"pair_id": pid, "poll_secret": secret, "code": f"{code[:4]}-{code[4:]}", "expires_in": int(TTL)}


def list_pending(now: float | None = None) -> list[dict]:
    with _lock:
        _sweep(now or time.time())
        return [{k: r[k] for k in ("pair_id", "hostname", "os", "version", "ip", "created_at", "expires_at")}
                for r in sorted(_reqs.values(), key=lambda r: r["created_at"]) if r["status"] == "pending"]


def _wake(r: dict) -> None:
    waiters, r["waiters"] = r["waiters"], []
    for loop, ev in waiters:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:  # loop already closed
            pass


def find_by_code(code: str, now: float | None = None) -> dict | None:
    """Pending request matching the typed code (constant-time over all candidates)."""
    c = normalize(code)
    with _lock:
        _sweep(now or time.time())
        hit = None
        for r in _reqs.values():
            if r["status"] == "pending" and hmac.compare_digest(r["code"].encode(), c.encode()):
                hit = dict(r)
        return hit


def approve(pair_id: str, agent_id: str, token: str, now: float | None = None) -> bool:
    now = now or time.time()
    with _lock:
        r = _reqs.get(pair_id)
        if not r or r["status"] != "pending" or r["expires_at"] <= now:
            return False
        r.update(status="approved", token=token, agent_id=agent_id, expires_at=now + APPROVED_GRACE)
        _wake(r)
        return True


def reject(pair_id: str) -> bool:
    with _lock:
        r = _reqs.pop(pair_id, None)
        if r:
            _wake(r)
        return r is not None


def _check(pair_id: str, secret: str, now: float):
    """('gone'|'pending'|'approved', entry) with the secret verified in constant time."""
    with _lock:
        _sweep(now)
        r = _reqs.get(pair_id)
        ok = hmac.compare_digest(_digest(secret or ""), r["secret_sha"] if r else "0" * 64)
        if not r or not ok:
            return "gone", None
        if r["status"] == "approved":
            del _reqs[pair_id]  # one-shot delivery
            return "approved", r
        return "pending", r


async def poll(pair_id: str, secret: str, timeout: float = LONG_POLL) -> dict | None:
    """None -> 410 (rejected / expired / bad secret)."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        state, r = _check(pair_id, secret, time.time())
        if state == "gone":
            return None
        if state == "approved":
            return {"status": "approved", "agent_id": r["agent_id"], "token": r["token"]}
        left = deadline - time.monotonic()
        if left <= 0:
            return {"status": "pending"}
        ev = asyncio.Event()
        with _lock:
            cur = _reqs.get(pair_id)
            if cur is None:
                continue  # removed meanwhile: next _check reports gone
            cur["waiters"].append((asyncio.get_running_loop(), ev))
        try:
            await asyncio.wait_for(ev.wait(), min(left, max(0.05, r["expires_at"] - time.time())))
        except asyncio.TimeoutError:
            pass
