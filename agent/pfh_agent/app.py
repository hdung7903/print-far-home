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


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "pair":
        from .pair import run_pair
        return run_pair(args[1:])
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("pfh_agent")
    try:
        cfg = load_config(argv)
    except ConfigError as e:
        log.error("Cấu hình lỗi / config error: %s", e)
        return 2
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
