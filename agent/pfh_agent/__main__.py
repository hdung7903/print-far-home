"""Entry point: python -m pfh_agent  /  pfh-agent"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time

from . import __version__
from .selfupdate import RESTART_EXIT_CODE
from .config import ConfigError, load_config


def make_backend(cfg):
    if sys.platform == "win32":
        from .backends.windows import WindowsBackend
        return WindowsBackend(only_brother=cfg.only_brother, sumatra=cfg.sumatra)
    from .backends.cups import CupsBackend
    return CupsBackend(only_brother=cfg.only_brother, auto_setup=cfg.auto_setup)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "pair":
        from .pair import run_pair
        return run_pair(args[1:])
    if sys.platform == "win32" and not os.environ.get("PFH_SUPERVISED"):
        return supervise(args)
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


def supervise(argv=None) -> int:
    """Windows: Task Scheduler does not reliably restart after a clean-ish exit, so re-launch ourselves on 75."""
    import subprocess
    env = dict(os.environ, PFH_SUPERVISED="1")
    args = [sys.executable, "-m", "pfh_agent"] + list(sys.argv[1:] if argv is None else argv)
    while True:
        rc = subprocess.call(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        if rc != RESTART_EXIT_CODE:
            return rc
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
