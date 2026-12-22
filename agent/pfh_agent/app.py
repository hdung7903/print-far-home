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


def log_file_path() -> str:
    return os.path.join(os.path.dirname(default_state_path()), "agent.log")


def setup_logging() -> _Redact:
    """stderr everywhere (journald on Linux). Windows additionally gets a rotating file
    %LOCALAPPDATA%\\pfh-agent\\agent.log (1 MB x 3): pythonw has no console to read."""
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    redact = _Redact()
    fmt = _RedactFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s", redact)
    handlers: list = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    if sys.platform == "win32":
        try:
            from logging.handlers import RotatingFileHandler
            path = log_file_path()
            os.makedirs(os.path.dirname(path), exist_ok=True)
            handlers.append(RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=3, encoding="utf-8"))
        except OSError as e:
            if sys.stderr is not None:
                sys.stderr.write("pfh-agent: cannot open log file: %s\n" % e)
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(redact)
        root.addHandler(h)
    for noisy in ("httpx", "httpcore", "websockets"):  # request URLs / headers
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return redact


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "pair":
        from .pair import run_pair
        return run_pair(args[1:])
    redact = setup_logging()
    log = logging.getLogger("pfh_agent")
    try:
        cfg = load_config(argv)
    except ConfigError as e:
        log.error("Cấu hình lỗi / config error: %s", e)
        return 2
    if getattr(cfg, "token", None):
        redact.secrets.append(cfg.token)
    log.info("Print Far Home agent %s, server=%s", __version__, cfg.server)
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
