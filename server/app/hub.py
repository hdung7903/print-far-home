"""In-memory agent connection registry + job lifecycle helpers."""
import json
import logging
import os
import time

from fastapi import WebSocket

from . import db

log = logging.getLogger("pfh.hub")

conns: dict[str, WebSocket] = {}


def is_online(agent_id: str) -> bool:
    return agent_id in conns


async def register(agent_id: str, ws: WebSocket) -> None:
    old = conns.get(agent_id)
    conns[agent_id] = ws
    if old is not None and old is not ws:
        try:
            await old.close(code=4000)
        except Exception:
            pass


def unregister(agent_id: str, ws: WebSocket) -> None:
    if conns.get(agent_id) is ws:
        del conns[agent_id]


async def kick(agent_id: str) -> None:
    ws = conns.pop(agent_id, None)
    if ws:
        try:
            await ws.close(code=4401)
        except Exception:
            pass


def set_status(job_id: str, status: str, message: str = "") -> None:
    now = time.time()
    db.x("UPDATE jobs SET status=?, message=?, updated_at=? WHERE id=?", (status, message, now, job_id))
    if status in db.TERMINAL:
        remove_file(job_id)


def remove_file(job_id: str) -> None:
    r = db.q1("SELECT file_path FROM jobs WHERE id=?", (job_id,))
    if r and r["file_path"]:
        try:
            os.unlink(r["file_path"])
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("cannot delete %s", r["file_path"])


def job_frame(r) -> dict:
    return {"type": "job", "job_id": r["id"], "kind": r["kind"], "printer_id": r["printer_id"],
            "filename": r["filename"],
            "download_url": f"/api/agent/jobs/{r['id']}/file" if r["kind"] == "file" else None,
            "options": json.loads(r["options_json"])}


async def dispatch(job_id: str) -> None:
    """Send a pending job to its agent if online.

    Jobs already downloading/printing are re-sent with resume=true: an agent that still tracks
    them re-reports status; an agent that restarted meanwhile marks them failed (never reprints).
    """
    r = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not r or r["status"] not in ("queued", "sent", "downloading", "printing"):
        return
    ws = conns.get(r["agent_id"])
    if ws is None:
        return
    frame = job_frame(r)
    if r["status"] in ("downloading", "printing"):
        frame["resume"] = True
    try:
        await ws.send_json(frame)
    except Exception:
        log.info("send to agent %s failed", r["agent_id"])
        return
    if r["status"] == "queued":
        set_status(job_id, "sent", "")


async def deliver_pending(agent_id: str) -> None:
    for r in db.q("SELECT id FROM jobs WHERE agent_id=? AND status IN ('queued','sent','downloading','printing') ORDER BY created_at",
                  (agent_id,)):
        await dispatch(r["id"])


async def cancel_job(job_id: str) -> None:
    r = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not r or r["status"] in db.TERMINAL:
        return
    if r["status"] != "queued":
        ws = conns.get(r["agent_id"])
        if ws:
            try:
                await ws.send_json({"type": "cancel", "job_id": job_id})
            except Exception:
                pass
    set_status(job_id, "canceled", "Đã hủy")
