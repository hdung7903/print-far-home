import asyncio
import contextlib
import logging
import secrets
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse

from . import agent_ws, audit, auth, channel, config, convert, db, hub, local_agent, monitor, pairing, pdfwork, routes, routes_passkeys, routes_push, routes_queue, routes_scan, routes_v6, scans, telegram_bot, uploads as uploads_mod
from .upload_guard import UploadGuard

log = logging.getLogger("pfh")


def expire_uploads(now: float | None = None) -> None:
    now = now or time.time()
    for r in db.q("SELECT id FROM uploads WHERE expires_at < ?", (now,)):
        uploads_mod.remove_upload_files(r["id"])
    db.x("DELETE FROM uploads WHERE expires_at < ?", (now,))


FAILED_FILE_SECONDS = 24 * 3600


def purge_old() -> None:
    auth.purge_sessions()
    pairing.sweep()
    audit.purge()
    expire_uploads()
    scans.purge()
    cutoff = time.time() - config.RETENTION_SECONDS
    for r in db.q("SELECT id, file_path FROM jobs WHERE created_at < ? AND file_path != ''", (cutoff,)):
        Path(r["file_path"]).unlink(missing_ok=True)
    db.x("UPDATE jobs SET file_path='' WHERE created_at < ? AND file_path != ''", (cutoff,))
    fcut = time.time() - FAILED_FILE_SECONDS  # failed jobs keep their file only 24 h (admin retry window)
    for r in db.q("SELECT id, file_path FROM jobs WHERE status='failed' AND updated_at < ? AND file_path != ''", (fcut,)):
        Path(r["file_path"]).unlink(missing_ok=True)
    db.x("UPDATE jobs SET file_path='' WHERE status='failed' AND updated_at < ? AND file_path != ''", (fcut,))
    db.x("DELETE FROM jobs WHERE created_at < ?", (time.time() - config.JOB_HISTORY_SECONDS,))
    # orphan files / stale temp
    for d in (config.JOBS_DIR, config.TMP_DIR, config.UPLOADS_DIR):
        for p in d.glob("*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass


async def _purge_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(hub.sweep_timeouts)
            await asyncio.to_thread(purge_old)
        except Exception:
            log.exception("purge failed")
        await asyncio.sleep(300)


TAILNET_REFRESH = 60


async def _tailnet_loop() -> None:
    """Keep the set of this host's real Tailscale IPs fresh (classify() never runs the CLI)."""
    while True:
        try:
            if channel.parse_spec(config.ADMIN_NETWORKS)[1]:
                await asyncio.to_thread(channel.refresh_known_tailnet)
        except Exception:
            log.exception("tailnet refresh failed")
        await asyncio.sleep(TAILNET_REFRESH)


async def _monitor_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(monitor.tick)
        except Exception:
            log.exception("monitor failed")
        await asyncio.sleep(60)


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    auth.seed_share()
    if config.SOFFICE:
        await asyncio.to_thread(convert.net_isolation)  # detect once, log the result
    spawn = config.ENABLE_LOCAL_AGENT and config.LOCAL_AGENT_MODE == "spawn"
    if spawn and not config.LOCAL_AGENT_TOKEN:
        config.LOCAL_AGENT_TOKEN = secrets.token_urlsafe(32)
    if config.ENABLE_LOCAL_AGENT and config.LOCAL_AGENT_TOKEN:
        db.upsert_agent("local", "Máy chủ (USB)", config.LOCAL_AGENT_TOKEN)
    if spawn:
        local_agent.start()
    task = asyncio.create_task(_purge_loop())
    ts_task = asyncio.create_task(_tailnet_loop())
    mon_task = asyncio.create_task(_monitor_loop())
    telegram_bot.start()
    try:
        yield
    finally:
        task.cancel()
        ts_task.cancel()
        mon_task.cancel()
        await telegram_bot.stop()
        await asyncio.to_thread(pdfwork.kill_pool)
        if spawn:
            await asyncio.to_thread(local_agent.stop)


app = FastAPI(title="Print Far Home", docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(UploadGuard)
app.include_router(agent_ws.router)
app.include_router(routes.router)
app.include_router(routes_v6.router)
app.include_router(routes_queue.router)
app.include_router(routes_push.router)
app.include_router(routes_passkeys.router)
app.include_router(routes_scan.router)


public_app = channel.wrap(app, None)    # channel from the socket (print unless tailnet peer+local)
admin_app = channel.wrap(app, "admin")  # dedicated admin listener


@app.post("/share-target", include_in_schema=False)
def share_target_fallback():
    """Android PWA share target when the service worker is not active: land on the print page."""
    return RedirectResponse("/#/print", status_code=303)


NO_CACHE = {"Cache-Control": "no-cache"}
# The built web uses same-origin scripts/styles only, but frame-ancestors alone is enough against clickjacking.
HTML_HEADERS = {**NO_CACHE, "Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff"}


@app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
def spa(path: str):
    if path == "api" or path.startswith("api/") or path == "agent" or path.startswith("agent/"):
        raise HTTPException(404, "Không tìm thấy")
    root = config.WEB_DIST
    if not root.is_dir():
        return PlainTextResponse("Print Far Home: giao diện web chưa được build (thiếu WEB_DIST).")
    if path:
        cand = (root / path).resolve()
        if cand.is_file() and root.resolve() in cand.parents:
            if cand.name == "manifest.webmanifest":
                return FileResponse(cand, media_type="application/manifest+json", headers=NO_CACHE)
            if cand.name == "sw.js":
                return FileResponse(cand, media_type="text/javascript", headers=NO_CACHE)
            return FileResponse(cand)
    index = root / "index.html"
    if index.is_file():
        return FileResponse(index, headers=HTML_HEADERS)
    return PlainTextResponse("Print Far Home: thiếu index.html trong WEB_DIST.")
