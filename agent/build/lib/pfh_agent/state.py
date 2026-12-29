"""Tiny persistent job store: job_id -> backend handle record, so a restarted agent can still
cancel / re-attach to jobs it already spooled. Written atomically (tmp + fsync + rename)."""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
from typing import Any, Dict, Optional

log = logging.getLogger("pfh_agent.state")


def _writable_dir(path: str) -> bool:
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        return os.access(path, os.W_OK)
    except OSError:
        return False


def default_state_path(environ: Optional[Dict[str, str]] = None, system: Optional[str] = None) -> str:
    environ = os.environ if environ is None else environ
    if system is None:
        system = "windows" if os.name == "nt" else "posix"
    if system == "windows":
        base = environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        cands = [os.path.join(base, "pfh-agent")]
    else:
        cands = []
        sd = (environ.get("STATE_DIRECTORY") or "").split(":")[0]
        if sd:
            cands.append(sd)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            cands.append("/var/lib/pfh-agent")
        xdg = environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
        cands += [os.path.join(xdg, "pfh-agent"), "/var/lib/pfh-agent"]
    for d in cands:
        if _writable_dir(d):
            return os.path.join(d, "state.json")
    d = os.path.join(tempfile.gettempdir(), "pfh-agent-%s" % (os.getuid() if hasattr(os, "getuid") else "u"))
    _writable_dir(d)
    return os.path.join(d, "state.json")


# Agent job timeout (30 min, see client.JOB_TIMEOUT) + 1 h of slack: older entries are dropped on load.
MAX_AGE = 30 * 60 + 3600


class JobStore:
    def __init__(self, path: str, max_age: float = MAX_AGE):
        self.path = path
        self.max_age = max_age
        self._lock = threading.Lock()
        self._ts: Dict[str, float] = {}   # job_id -> first-persisted epoch (age-based pruning)
        self._jobs: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            mtime = os.path.getmtime(self.path)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            log.warning("State %s không đọc được/hỏng (%s) - bắt đầu với state rỗng", self.path, e)
            return {}
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, dict):
            log.warning("State %s sai định dạng - bắt đầu với state rỗng", self.path)
            return {}
        ts = data.get("ts") if isinstance(data.get("ts"), dict) else {}
        now = time.time()
        kept: Dict[str, Any] = {}
        for k, v in jobs.items():
            try:
                t = float(ts.get(k, mtime))
            except (TypeError, ValueError):
                t = mtime
            if now - t > self.max_age:
                log.info("Bỏ job %s quá cũ khỏi state", k)
                continue
            kept[k] = v
            self._ts[k] = t
        if len(kept) != len(jobs):
            self._jobs = kept
            self._write()
        return kept

    def _write(self) -> None:
        d = os.path.dirname(self.path) or "."
        try:
            os.makedirs(d, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=d)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"jobs": self._jobs, "ts": self._ts}, f)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as e:
            log.warning("Không ghi được state %s: %s", self.path, e)

    def get(self, job_id: str) -> Optional[Any]:
        with self._lock:
            return self._jobs.get(job_id)

    def put(self, job_id: str, record: Any) -> None:
        with self._lock:
            if self._jobs.get(job_id) == record:
                return
            self._jobs[job_id] = record
            self._ts.setdefault(job_id, time.time())
            self._write()

    def remove(self, job_id: str) -> None:
        with self._lock:
            self._ts.pop(job_id, None)
            if self._jobs.pop(job_id, None) is not None:
                self._write()
