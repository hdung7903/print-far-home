"""`python -m app` — run the hub natively on Linux / macOS / Windows.

One asyncio loop, several uvicorn servers sharing the same FastAPI app (CONTRACT-v3 section 1):
the main listener, the dedicated admin listener, and extra listeners on Tailscale IPs.
"""
import asyncio
import contextlib
import logging
import os
import signal
import sys
import time

from . import envfile

log = logging.getLogger("pfh")
WILDCARDS = ("0.0.0.0", "::", "")
TAILNET_INTERVAL = 60
BACKOFF_MIN = 60.0
BACKOFF_MAX = 600.0


def _tailnet_mode(value: str):
    v = value.strip().lower()
    if v in ("off", "false", "no", "none", "0"):
        return None
    if v in ("", "auto"):
        return "auto"
    return [a.strip() for a in value.split(",") if a.strip()]


LOOPBACK_HOSTS = ("127.0.0.1", "::1", "localhost")


def check_admin_host(config) -> None:
    """The admin listener has no auth of its own beyond the password: never expose it natively."""
    if not config.ADMIN_PORT or config.ADMIN_HOST.strip().lower() in LOOPBACK_HOSTS:
        return
    if os.environ.get("PFH_IN_CONTAINER", "").strip() == "1":
        return
    raise SystemExit(f"ADMIN_HOST={config.ADMIN_HOST!r} không an toàn: cổng quản trị chỉ được nghe trên "
                     "127.0.0.1 / ::1 / localhost (muốn quản trị từ xa hãy dùng Tailscale hoặc SSH tunnel). "
                     "Trong Docker hãy đặt PFH_IN_CONTAINER=1.")


def _make_server(uvicorn, app, host, port, lifespan):
    class Server(uvicorn.Server):  # signals are handled once, for all servers, in _run()
        def install_signal_handlers(self):
            pass

        @contextlib.contextmanager
        def capture_signals(self):
            yield

    return Server(uvicorn.Config(app, host=host, port=port, lifespan=lifespan, proxy_headers=False))


async def _serve(server, name: str, essential: bool, quiet: bool = False) -> int:
    """Run one server; a failed bind (uvicorn calls sys.exit) never takes down the others."""
    try:
        await server.serve()
    except SystemExit as e:
        if not quiet:
            log.error("Không khởi động được listener %s (đã dùng cổng hoặc không có địa chỉ này?)", name)
        return e.code if isinstance(e.code, int) and e.code else 1
    except Exception:
        log.exception("Listener %s dừng do lỗi", name)
        return 1
    return 0 if server.started or not essential else 1


async def _run(uvicorn, public_app, admin_app, config) -> int:
    host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8080") or 8080)
    servers: list = []
    tasks: list = []
    stop = asyncio.Event()

    def request_stop(*_):
        if stop.is_set():  # second Ctrl+C: stop waiting for graceful shutdown
            for s in servers:
                s.force_exit = True
        stop.set()
        for s in servers:
            s.should_exit = True

    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, request_stop)
        except (NotImplementedError, RuntimeError, ValueError):  # Windows loops
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(request_stop))

    def start(app, h, p, lifespan, label, essential=False, replace=None, quiet=False):
        srv = _make_server(uvicorn, app, h, p, lifespan)
        if replace is not None and replace[0] in servers:  # a finished listener is replaced, not accumulated
            servers.remove(replace[0])
        if replace is not None and replace[1] in tasks:
            tasks.remove(replace[1])
        servers.append(srv)
        task = asyncio.create_task(_serve(srv, label, essential, quiet))
        tasks.append(task)
        return task, srv

    main_task, _ = start(public_app, host, port, "on", f"{host}:{port}", True)
    if config.ADMIN_PORT == port:
        log.warning("ADMIN_PORT trùng PORT (%s): bỏ qua listener quản trị riêng", port)
    elif config.ADMIN_PORT:
        start(admin_app, config.ADMIN_HOST, config.ADMIN_PORT, "off",
              f"quản trị {config.ADMIN_HOST}:{config.ADMIN_PORT}")

    async def tailnet_watcher():
        from . import channel
        mode = _tailnet_mode(config.TAILNET_BIND)
        if mode is None or host in WILDCARDS or (mode == "auto" and not channel.includes_tailscale()):
            return
        bound: dict = {}  # ip -> {"task","srv","fails","next","counted"}
        while not stop.is_set():
            ips = await asyncio.to_thread(channel.refresh_known_tailnet) if mode == "auto" else mode
            now = time.monotonic()
            for ip in [k for k in bound if k not in ips and bound[k]["task"].done()]:
                del bound[ip]  # address went away: a later reappearance logs again
            for ip in ips:
                st = bound.get(ip)
                if ip == host or (st and not st["task"].done()):
                    continue
                if st and not st["counted"]:
                    st["counted"] = True
                    failed = st["task"].cancelled() or st["task"].result() != 0
                    st["fails"] = st["fails"] + 1 if failed else 0
                    st["next"] = now + min(BACKOFF_MIN * 2 ** (st["fails"] - 1), BACKOFF_MAX) if failed else 0.0
                if st and now < st["next"]:
                    continue  # backing off after a failed bind (60 s -> 10 min)
                quiet = bool(st and st["fails"] > 0)  # the failure was already logged once
                if not quiet:
                    log.info("Bind thêm listener trên %s:%s", ip, port)
                task, srv = start(public_app, ip, port, "off", f"tailnet {ip}:{port}", quiet=quiet,
                                  replace=(st["srv"], st["task"]) if st else None)
                bound[ip] = {"task": task, "srv": srv, "fails": st["fails"] if st else 0, "next": 0.0, "counted": False}
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), TAILNET_INTERVAL)

    watcher = asyncio.create_task(tailnet_watcher())
    code = await main_task  # main server exit ends the process
    request_stop()
    watcher.cancel()
    await asyncio.gather(watcher, *tasks, return_exceptions=True)
    return code


def main() -> None:
    envfile.load(os.environ.get("PFH_ENV_FILE"))  # before config is imported
    import uvicorn

    from . import config
    from .main import admin_app, public_app
    check_admin_host(config)
    sys.exit(asyncio.run(_run(uvicorn, public_app, admin_app, config)))


if __name__ == "__main__":
    main()
