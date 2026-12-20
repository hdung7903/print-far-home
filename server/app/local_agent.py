"""Supervises the built-in local agent (`python -m pfh_agent`) as a child process."""
import importlib.util
import logging
import os
import subprocess
import sys
import threading
import time

from . import config

log = logging.getLogger("pfh.agent")

_stop = threading.Event()
_proc: subprocess.Popen | None = None
_thread: threading.Thread | None = None


def _agent_pythonpath() -> str | None:
    """Repo checkout fallback: <repo>/agent contains the pfh_agent package when running from source."""
    d = config.REPO_ROOT / "agent"
    return str(d) if (d / "pfh_agent").is_dir() else None


def available() -> bool:
    return importlib.util.find_spec("pfh_agent") is not None or _agent_pythonpath() is not None


def _env() -> dict:
    env = {**os.environ, "PFH_SERVER": f"http://127.0.0.1:{config.PORT}", "PFH_TOKEN": config.LOCAL_AGENT_TOKEN,
           "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    extra = _agent_pythonpath()
    if extra and importlib.util.find_spec("pfh_agent") is None:
        env["PYTHONPATH"] = extra + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _run() -> None:
    global _proc
    backoff = 1.0
    while not _stop.is_set():
        started = time.time()
        try:
            _proc = subprocess.Popen([sys.executable, "-m", "pfh_agent"], env=_env(), stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            log.info("[agent] started pid %s", _proc.pid)
            for line in _proc.stdout:
                log.info("[agent] %s", line.rstrip())
            code = _proc.wait()
            log.warning("[agent] exited with code %s", code)
        except Exception:
            log.exception("[agent] cannot run local agent")
        if _stop.is_set():
            break
        if time.time() - started > 60:
            backoff = 1.0
        _stop.wait(backoff)
        backoff = min(backoff * 2, 30.0)


def start() -> bool:
    global _thread
    if _thread and _thread.is_alive():
        return True
    if not available():
        log.warning("pfh_agent không có sẵn: bỏ qua agent cục bộ (cài gói pfh_agent hoặc dùng LOCAL_AGENT_MODE=external)")
        return False
    _stop.clear()
    _thread = threading.Thread(target=_run, name="pfh-local-agent", daemon=True)
    _thread.start()
    return True


def stop() -> None:
    global _thread
    _stop.set()
    p = _proc
    if p is not None and p.poll() is None:
        try:
            p.terminate()
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()
        except OSError:
            pass
    if _thread:
        _thread.join(2)
        _thread = None
