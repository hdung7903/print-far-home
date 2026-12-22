"""The real program. Entry is pfh_agent.bootstrap.main (python -m pfh_agent / pfh-agent), never import this first."""
from __future__ import annotations

import asyncio
import logging
import os
import sys

from . import __version__
from . import bootstrap
from .selfupdate import RESTART_EXIT_CODE
from .config import ConfigError, load_config
from .state import default_state_path


def make_backend(cfg):
    if sys.platform == "win32":
        from .backends.windows import WindowsBackend
        return WindowsBackend(only_brother=cfg.only_brother, sumatra=cfg.sumatra)
    from .backends.cups import CupsBackend
    return CupsBackend(only_brother=cfg.only_brother, auto_setup=cfg.auto_setup)


def _start_health_timer() -> None:
    """Alive for HEALTHY_AFTER seconds counts as a successful start (the hello path confirms earlier)."""
    import threading
    t = threading.Timer(bootstrap.HEALTHY_AFTER, bootstrap.confirm_healthy)
    t.daemon = True
    t.start()


class _Redact(logging.Filter):
    """Defence in depth: the token must never reach a log file even if some message includes it."""
    def __init__(self) -> None:
        super().__init__()
        self.secrets: list = []

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secrets:
            try:
                msg = record.getMessage()
            except Exception:
                return True
            if any(sec in msg for sec in self.secrets):
                for sec in self.secrets:
                    msg = msg.replace(sec, "***")
                record.msg, record.args = msg, None
        return True


class _RedactFormatter(logging.Formatter):
    """Also scrubs tracebacks (exc_info / exc_text / stack_info), which the filter cannot reach."""
    def __init__(self, fmt: str, redact: "_Redact") -> None:
        super().__init__(fmt)
        self.redact = redact

    def format(self, record: logging.LogRecord) -> str:
        out = super().format(record)
        for sec in self.redact.secrets:
            out = out.replace(sec, "***")
        return out


def _stderr_is(path: str) -> bool:
    try:
        a, b = os.fstat(sys.stderr.fileno()), os.stat(path)
        return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)
    except (OSError, AttributeError, ValueError):
        return False


def _unsafe_for_root(d: str) -> bool:
    """Running as root on POSIX with a log dir another user owns: that user could swap agent.log for a symlink."""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0:
        return False
    try:
        return os.stat(d).st_uid != 0
    except OSError:
        return True


def log_file_path() -> str:
    return os.path.join(os.path.dirname(default_state_path()), "agent.log")


try:
    from logging.handlers import RotatingFileHandler as _RFH
except Exception:  # pragma: no cover
    _RFH = logging.FileHandler


class _SafeRotatingFileHandler(_RFH):
    """Windows: rename fails (PermissionError) while another process, e.g. an old 1.2.0 supervisor, holds
    agent.log open as the child's stdout. Never spam tracebacks: fall back once to agent.<pid>.log, and
    if that rotation fails too stop rotating."""
    _fell_back = False

    def doRollover(self) -> None:
        try:
            super().doRollover()
            return
        except OSError:
            pass
        if not self._fell_back:
            self._fell_back = True
            self.baseFilename = os.path.join(os.path.dirname(self.baseFilename), "agent.%d.log" % os.getpid())
        else:
            self.maxBytes = 0  # no more rotation attempts
        try:
            if self.stream:
                self.stream.close()
            self.stream = self._open()
        except OSError:
            self.stream = None
            self.maxBytes = 0


def setup_logging() -> _Redact:
    """stderr everywhere (journald on Linux) plus a rotating file agent.log (1 MB x 3) in the state dir
    (%LOCALAPPDATA%\\pfh-agent on Windows: pythonw has no console to read)."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    redact = _Redact()
    fmt = _RedactFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", redact)
    handlers: list = []
    # Supervised on Windows: stderr is agent-console.log (rotates only at supervisor start), keep it for crashes only
    supervised = sys.platform == "win32" and bool(os.environ.get("PFH_SUPERVISED"))
    if sys.stderr is not None and not supervised:
        handlers.append(logging.StreamHandler(sys.stderr))
    # Rotating file on every platform (the admin web reads it through the hub): Windows has no console, and on
    # Linux/macOS stderr (journald / launchd) stays as well. Unwritable state dir: skip silently.
    try:
        path = log_file_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if _unsafe_for_root(os.path.dirname(path)):
            raise OSError("log dir not root-owned while running as root: skipped")
        handlers.append(_SafeRotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"))
        if sys.platform == "darwin" and _stderr_is(os.path.join(os.path.dirname(path), "agent-console.log")):
            # launchd sends stdout/stderr to agent-console.log (crashes, stray prints): don't duplicate every line.
            # Any other stderr (the hub-spawned local agent, a terminal) keeps its stream handler.
            handlers = [h for h in handlers if type(h) is not logging.StreamHandler]
    except OSError as e:
        if sys.platform == "win32" and sys.stderr is not None:
            sys.stderr.write("pfh-agent: cannot open log file: %s\n" % e)
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(redact)
        root.addHandler(h)
    for noisy in ("httpx", "httpcore", "websockets"):  # request URLs / headers
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return redact


_worker_lock = None  # held for the life of the process


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "pair":
        from .pair import run_pair
        return run_pair(args[1:])
    redact = setup_logging()
    log = logging.getLogger("pfh_agent")
    if sys.platform == "win32":
        # A surviving orphan worker (its supervisor was killed) must not run next to the new one
        global _worker_lock
        _worker_lock = bootstrap.acquire_lock("worker.lock", 0.0)
        if _worker_lock is None:
            log.warning("Đã có một worker agent khác đang chạy (worker.lock, pid %s) — thoát",
                        bootstrap._lock_holder(os.path.join(bootstrap.state_dir(), "worker.lock")))
            return 0
    try:
        cfg = load_config(argv)
    except ConfigError as e:
        log.error("Cấu hình lỗi / config error: %s", e)
        return 2
    if getattr(cfg, "token", None):
        redact.secrets.append(cfg.token)
    log.info("Print Far Home agent %s, server=%s", __version__, cfg.server)
    # Process layout, so a "nested pythonw" report can be read from the log: on Windows a venv's pythonw.exe is a
    # launcher that starts the base interpreter as its child, so scheduled task -> venv launcher -> supervisor ->
    # venv launcher -> worker is four processes for one supervisor and one worker.
    log.info("Process: pid=%s ppid=%s supervised=%s exe=%s base_exe=%s", os.getpid(), os.getppid(),
             bool(os.environ.get("PFH_SUPERVISED")), sys.executable, getattr(sys, "_base_executable", ""))
    _start_health_timer()
    from .client import Agent
    agent = Agent(cfg, make_backend(cfg))
    try:
        asyncio.run(agent.run())
    except KeyboardInterrupt:
        log.info("Dừng agent.")
        return 0
    if agent.restart_requested:
        return RESTART_EXIT_CODE
    return 0


if __name__ == "__main__":
    sys.exit(main())
