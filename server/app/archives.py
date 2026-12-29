"""Parent side of archive extraction: runs app.archivework in a separate killable process (same recipe as
convert._image_to_pdf: network isolation, RLIMIT_AS / RLIMIT_FSIZE, hard timeout with the whole process group killed)."""
import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from fastapi import HTTPException

from . import archivework, config, convert
from .convert import _APP_ROOT, _kill_tree, _parse_worker_result, limit_prefix, net_isolation
from .safe_env import safe_env

log = logging.getLogger("pfh.archives")

MAX_ENTRIES = 1000
MAX_FILES = 30
MAX_OFFICE = 20  # members that need a LibreOffice conversion, per archive
DISK_MARGIN_MB = 64
MAX_WAITING = 2
TIMEOUT = float(os.environ.get("ARCHIVE_TIMEOUT", "30"))
MAX_TOTAL_MB = int(os.environ.get("ARCHIVE_MAX_TOTAL_MB", "0") or 0) or 2 * config.MAX_UPLOAD_MB
_GRACE = 15.0  # the worker enforces TIMEOUT itself; this is the parent hard kill
MAX_STREAM_MB = int(os.environ.get("ARCHIVE_MAX_STREAM_MB", "0") or 0) or 4 * MAX_TOTAL_MB  # every decompressed byte, kept or not
WORKER_MEM_MB = int(os.environ.get("ARCHIVE_MAX_MEM_MB", "2048"))


def _cmd(src: Path, outdir: Path, allowed: list[str]) -> list[str]:
    """Worker command (a separate function so tests can substitute a slow one)."""
    args = [str(src), str(outdir), allowed, MAX_ENTRIES, MAX_FILES, config.MAX_UPLOAD_MB << 20, MAX_TOTAL_MB << 20, TIMEOUT,
            sorted(convert.OFFICE_EXT), MAX_OFFICE, MAX_STREAM_MB << 20, os.getpid()]
    return (net_isolation() + limit_prefix(WORKER_MEM_MB, config.MAX_UPLOAD_MB + 16)
            + [sys.executable, "-m", "app.archivework", json.dumps(args)])


def extract(src: Path, outdir: Path, allowed: list[str]) -> dict:
    """{"files": [{"path","name","size"}], "skipped": [{"name","reason"}]}; HTTPException(400, Vietnamese) on failure.
    Blocking: call through a thread."""
    bad = archivework.archive_problem(str(src))
    if bad:
        raise HTTPException(400, bad)
    if shutil.disk_usage(outdir).free < (MAX_TOTAL_MB + DISK_MARGIN_MB) << 20:
        raise HTTPException(507, "Máy chủ hết chỗ trống để giải nén file này, hãy thử lại sau hoặc liên hệ quản trị")
    env = safe_env({"PYTHONPATH": str(_APP_ROOT), "ARCHIVE_WORKER_MEM_MB": str(WORKER_MEM_MB),
                    "ARCHIVE_WORKER_FSIZE_MB": str(config.MAX_UPLOAD_MB + 16)})
    if os.environ.get("LD_LIBRARY_PATH"):
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    proc = subprocess.Popen(_cmd(src, outdir, allowed), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            env=env, cwd=str(_APP_ROOT), start_new_session=(os.name == "posix"))
    try:
        try:
            stdout, stderr = proc.communicate(timeout=TIMEOUT + _GRACE)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.communicate()
            log.warning("archive worker timed out after %ss", TIMEOUT)
            raise HTTPException(400, archivework.MSG_TIMEOUT)
        except BaseException:
            _kill_tree(proc)
            proc.communicate()
            raise
    finally:
        proc.stdout.close()
        proc.stderr.close()
    res = _parse_worker_result(stdout)
    if res and res.get("ok"):
        return res
    if res and isinstance(res.get("err"), list) and len(res["err"]) == 2 and isinstance(res["err"][1], str):
        raise HTTPException(422 if res["err"][0] == 422 else 400, res["err"][1])
    log.warning("archive worker bad result (rc=%s): stdout=%s stderr=%s", proc.returncode, (stdout or "")[-300:],
                (stderr or "")[-300:])
    raise HTTPException(400, archivework.MSG_BAD)


# One extraction at a time on the whole hub, and one in flight per person.
_sems: "dict[object, asyncio.Semaphore]" = {}
_busy: set[str] = set()


async def extract_async(src: Path, outdir: Path, allowed: list[str], owner: str) -> dict:
    loop = asyncio.get_running_loop()
    for k in [k for k in _sems if k.is_closed()]:
        del _sems[k]
    if owner in _busy:
        raise HTTPException(429, "Đang giải nén một file khác, thử lại sau")
    if len(_busy) >= 1 + MAX_WAITING:  # one running + a short queue
        raise HTTPException(429, "Máy chủ đang giải nén nhiều file, thử lại sau ít phút")
    sem = _sems.setdefault(loop, asyncio.Semaphore(1))
    _busy.add(owner)
    try:
        await sem.acquire()
    except BaseException:
        _busy.discard(owner)
        raise
    fut = asyncio.ensure_future(asyncio.to_thread(extract, src, outdir, allowed))

    def release(f: "asyncio.Future") -> None:  # only when the thread really finished, even if the request was cancelled
        if not f.cancelled():
            f.exception()  # mark retrieved
        sem.release()
        _busy.discard(owner)
    fut.add_done_callback(release)
    return await asyncio.shield(fut)
