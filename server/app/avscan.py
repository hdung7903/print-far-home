"""Malware scanning of every ingested file through ClamAV's clamd (INSTREAM over TCP).

clamd runs as a separate container (see docs/huong-dan.md). Env: CLAMD_HOST, CLAMD_PORT (3310),
AV_MODE = off | warn | required (default: required when CLAMD_HOST is set, else off), AV_TIMEOUT (seconds, 120),
AV_CONCURRENCY (4). Never reads the environment at import time, so tests can change it freely."""
import asyncio
import logging
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from . import audit, notify

log = logging.getLogger("pfh.avscan")

CHUNK = 64 * 1024
MSG_UNAVAILABLE = "Chưa quét virus được, thử lại sau ít phút."
_SIG_BAD = re.compile(r"[^\w.\-/:+]")


def mode() -> str:
    m = os.environ.get("AV_MODE", "").strip().lower()
    if m in ("off", "warn", "required"):
        return m
    return "required" if os.environ.get("CLAMD_HOST", "").strip() else "off"


def _addr() -> tuple[str, int]:
    try:
        port = int(os.environ.get("CLAMD_PORT", "") or 3310)
    except ValueError:
        port = 3310
    return os.environ.get("CLAMD_HOST", "").strip(), port


def _timeout() -> float:
    try:
        return float(os.environ.get("AV_TIMEOUT", "") or 120)
    except ValueError:
        return 120.0


_sem: threading.Semaphore | None = None
_sem_n = 0
_sem_lock = threading.Lock()


def _semaphore() -> threading.Semaphore:
    global _sem, _sem_n
    try:
        n = max(1, int(os.environ.get("AV_CONCURRENCY", "") or 4))
    except ValueError:
        n = 4
    with _sem_lock:
        if _sem is None or n != _sem_n:
            _sem, _sem_n = threading.Semaphore(n), n
        return _sem


class ScanResult:
    def __init__(self, status: str, signature: str = "", detail: str = ""):
        self.status, self.signature, self.detail = status, signature, detail  # status: clean | found | error

    def __repr__(self) -> str:
        return f"ScanResult({self.status!r}, {self.signature!r}, {self.detail!r})"


def parse_reply(reply: str) -> ScanResult:
    """'stream: OK' / 'stream: <Sig> FOUND' / anything else (e.g. 'INSTREAM size limit exceeded. ERROR') is an error."""
    text = reply.replace("\0", "").strip()
    if text.endswith(" FOUND"):
        sig = text[:-len(" FOUND")]
        if sig.startswith("stream:"):
            sig = sig[len("stream:"):]
        return ScanResult("found", _SIG_BAD.sub("", sig.strip())[:80] or "unknown")
    if text.endswith("OK") and text.startswith("stream:"):
        return ScanResult("clean")
    return ScanResult("error", detail=text[:200] or "empty reply")


def _read_reply(s: socket.socket) -> str:
    buf = b""
    while b"\0" not in buf and len(buf) < 4096:
        d = s.recv(4096)
        if not d:
            break
        buf += d
    return buf.decode("utf-8", "replace")


def scan_path_blocking(path: Path) -> ScanResult:
    """INSTREAM the file to clamd. Raises OSError (incl. timeouts / connection refused) when clamd is unreachable."""
    host, port = _addr()
    tmo = _timeout()
    deadline = time.monotonic() + tmo
    with _semaphore():
        with socket.create_connection((host, port), timeout=min(tmo, 10.0)) as s:
            s.settimeout(tmo)
            s.sendall(b"zINSTREAM\0")
            try:
                with open(path, "rb") as f:
                    while True:
                        chunk = f.read(CHUNK)
                        if not chunk:
                            break
                        if time.monotonic() > deadline:
                            raise TimeoutError("scan timeout")
                        s.sendall(struct.pack("!I", len(chunk)) + chunk)
                s.sendall(struct.pack("!I", 0))
            except (BrokenPipeError, ConnectionResetError):
                pass  # clamd gave up early (size limit): its reply is still readable
            return parse_reply(_read_reply(s))


def _command(cmd: bytes) -> str:
    host, port = _addr()
    with socket.create_connection((host, port), timeout=5.0) as s:
        s.settimeout(5.0)
        s.sendall(b"z" + cmd + b"\0")
        return _read_reply(s).replace("\0", "").strip()


def status() -> dict:
    """For the admin: {mode, enabled, host, ok, version, signatures, db_date, error}."""
    m = mode()
    host, port = _addr()
    out = {"mode": m, "enabled": m != "off", "host": f"{host}:{port}" if host else "", "ok": None, "version": "",
           "signatures": None, "db_date": "", "error": ""}
    if m == "off":
        return out
    if not host:
        out.update(ok=False, error="Chưa đặt CLAMD_HOST")
        return out
    try:
        line = _command(b"VERSION")  # "ClamAV 1.4.1/27500/Mon Dec 29 07:25:18 2026"
        parts = line.split("/", 2)
        out["version"] = parts[0]
        if len(parts) == 3:
            try:
                out["signatures"] = int(parts[1])
            except ValueError:
                pass
            out["db_date"] = parts[2]
        out["ok"] = bool(line)
    except OSError as e:
        out.update(ok=False, error=f"Không kết nối được clamd ({type(e).__name__})")
    return out


def _fail(path: Path, name: str, source: str, owner: str, detail: str) -> None:
    path.unlink(missing_ok=True)
    audit.log(owner, "av_error", name, f"{source}: {detail}")
    log.warning("clamd scan failed (%s): %s", source, detail)
    raise HTTPException(503, MSG_UNAVAILABLE)


async def scan(path: Path, name: str = "", source: str = "upload", owner: str = "") -> None:
    """Scan `path` before anything else touches it. Returns when the file may continue; otherwise the file is deleted
    and HTTPException(422 infected / 503 cannot scan) is raised. AV_MODE=warn lets unscannable files through."""
    m = mode()
    if m == "off":
        return
    try:
        res = await asyncio.to_thread(scan_path_blocking, path)
    except (OSError, ValueError) as e:
        res = ScanResult("error", detail=f"{type(e).__name__}: {e}"[:200])
    if res.status == "clean":
        return
    if res.status == "found":
        path.unlink(missing_ok=True)
        audit.log(owner, "av_block", name, f"{res.signature} ({source})")
        notify.emit("malware", f"{res.signature}:{name}:{owner}",
                    f"Print Far Home: đã chặn file có mã độc {notify.safe_name(name)} ({res.signature}), nguồn {source}.",
                    "/#/settings")
        raise HTTPException(422, f"File bị chặn vì có mã độc ({res.signature}). Không in file này.")
    if m == "required":
        _fail(path, name, source, owner, res.detail)
    audit.log(owner, "av_warn", name, f"không quét được ({source}): {res.detail}")
    log.warning("clamd scan failed, allowed (AV_MODE=warn): %s", res.detail)
