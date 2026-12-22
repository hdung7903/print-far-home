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

from . import envfile

log = logging.getLogger("pfh")
WILDCARDS = ("0.0.0.0", "::", "")
TAILNET_INTERVAL = 60


def _tailnet_mode(value: str):
    v = value.strip().lower()
    if v in ("off", "false", "no", "none", "0"):
        return None
    if v in ("", "auto"):
        return "auto"
    return [a.strip() for a in value.split(",") if a.strip()]


def _make_server(uvicorn, app, host, port, lifespan):
    class Server(uvicorn.Server):  # signals are handled once, for all servers, in _run()
        def install_signal_handlers(self):
            pass

        @contextlib.contextmanager
        def capture_signals(self):
            yield

    return Server(uvicorn.Config(app, host=host, port=port, lifespan=lifespan, proxy_headers=False))


async def _serve(server, name: str, essential: bool) -> int:
    """Run one server; a failed bind (uvicorn calls sys.exit) never takes down the others."""
    try:
        await server.serve()
    except SystemExit as e:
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

    def start(app, h, p, lifespan, label, essential=False):
        srv = _make_server(uvicorn, app, h, p, lifespan)
        servers.append(srv)
        task = asyncio.create_task(_serve(srv, label, essential))
        tasks.append(task)
        return task

    main_task = start(public_app, host, port, "on", f"{host}:{port}", True)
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
        bound: dict = {}
        while not stop.is_set():
            ips = await asyncio.to_thread(channel.tailscale_ips, True) if mode == "auto" else mode
            for ip in ips:
                t = bound.get(ip)
                if ip == host or (t and not t.done()):
                    continue
                log.info("Bind thêm listener trên %s:%s", ip, port)
                bound[ip] = start(public_app, ip, port, "off", f"tailnet {ip}:{port}")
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
    sys.exit(asyncio.run(_run(uvicorn, public_app, admin_app, config)))


if __name__ == "__main__":
    main()
