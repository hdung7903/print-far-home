"""Parent side of archive extraction: runs app.archivework in a separate killable process (same recipe as
convert._image_to_pdf: network isolation, RLIMIT_AS / RLIMIT_FSIZE, hard timeout with the whole process group killed)."""
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from fastapi import HTTPException

from . import archivework, config
from .convert import _APP_ROOT, _kill_tree, _parse_worker_result, limit_prefix, net_isolation
from .safe_env import safe_env

log = logging.getLogger("pfh.archives")

MAX_ENTRIES = 1000
MAX_FILES = 30
TIMEOUT = float(os.environ.get("ARCHIVE_TIMEOUT", "120"))
MAX_TOTAL_MB = int(os.environ.get("ARCHIVE_MAX_TOTAL_MB", "500"))
_GRACE = 15.0  # the worker enforces TIMEOUT itself; this is the parent hard kill
WORKER_MEM_MB = int(os.environ.get("ARCHIVE_MAX_MEM_MB", "2048"))


def _cmd(src: Path, outdir: Path, allowed: list[str]) -> list[str]:
    """Worker command (a separate function so tests can substitute a slow one)."""
    args = [str(src), str(outdir), allowed, MAX_ENTRIES, MAX_FILES, config.MAX_UPLOAD_MB << 20, MAX_TOTAL_MB << 20, TIMEOUT]
    return (net_isolation() + limit_prefix(WORKER_MEM_MB, config.MAX_UPLOAD_MB + 16)
            + [sys.executable, "-m", "app.archivework", json.dumps(args)])


def extract(src: Path, outdir: Path, allowed: list[str]) -> dict:
    """{"files": [{"path","name","size"}], "skipped": [{"name","reason"}]}; HTTPException(400, Vietnamese) on failure.
    Blocking: call through a thread."""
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
        raise HTTPException(400, res["err"][1])
    log.warning("archive worker bad result (rc=%s): stdout=%s stderr=%s", proc.returncode, (stdout or "")[-300:],
                (stderr or "")[-300:])
    raise HTTPException(400, archivework.MSG_BAD)
