"""In-memory agent connection registry + job lifecycle helpers."""
import asyncio
import json
import logging
import os
import time
import uuid

from fastapi import WebSocket

from . import db, jobqueue, logredact, notify, pdfprep, webpush

log = logging.getLogger("pfh.hub")

conns: dict[str, WebSocket] = {}

ACTIVE_TIMEOUT = 2 * 3600
QUEUED_TIMEOUT = 24 * 3600
PENDING_TIMEOUT = 24 * 3600


DIAGNOSE_TIMEOUT = 60.0
_diag: dict[str, tuple[str, asyncio.Future]] = {}


def resolve_diagnostics(agent_id: str, msg: dict) -> None:
    ent = _diag.get(str(msg.get("request_id", "")))
    if ent and ent[0] == agent_id and not ent[1].done() and isinstance(msg.get("report"), dict):
        ent[1].set_result(msg["report"])


async def diagnose(agent_id: str) -> dict:
    """Ask a connected agent for a diagnostics report. KeyError: offline, TimeoutError: no answer."""
    ws = conns.get(agent_id)
    if ws is None:
        raise KeyError(agent_id)
    rid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _diag[rid] = (agent_id, fut)
    try:
        try:
            await ws.send_json({"type": "diagnose", "request_id": rid})
        except Exception:
            raise KeyError(agent_id)
        return await asyncio.wait_for(fut, DIAGNOSE_TIMEOUT)
    except asyncio.TimeoutError:
        raise TimeoutError(agent_id)
    finally:
        _diag.pop(rid, None)


LOGS_TIMEOUT = 20.0
_logs: dict[str, tuple[str, asyncio.Future]] = {}   # request_id -> (agent_id, future)
_logs_inflight: dict[str, asyncio.Future] = {}      # agent_id -> the one running request (shared by concurrent callers)


def resolve_logs(agent_id: str, msg: dict) -> None:
    ent = _logs.get(str(msg.get("request_id", "")))
    if ent and ent[0] == agent_id and not ent[1].done():
        ent[1].set_result({"ok": bool(msg.get("ok")), "path": str(msg.get("path", ""))[:300],
                           "text": str(msg.get("text", ""))[:300_000],  # redacted off the loop in fetch_logs
                           "error": str(msg.get("error", ""))[:300]})


async def fetch_logs(agent_id: str, lines: int) -> dict:
    """Ask a connected agent for the tail of its log (never stored). KeyError: offline, TimeoutError: no answer.
    One request in flight per agent: concurrent callers share its answer."""
    shared = _logs_inflight.get(agent_id)
    if shared is not None and not shared[0].done() and lines <= shared[1]:
        try:
            raw = await asyncio.wait_for(asyncio.shield(shared[0]), LOGS_TIMEOUT)
        except asyncio.TimeoutError:
            raise TimeoutError(agent_id)
        return await _redacted(raw, lines)
    ws = conns.get(agent_id)
    if ws is None:
        raise KeyError(agent_id)
    rid = uuid.uuid4().hex
    fut = asyncio.get_running_loop().create_future()
    _logs[rid] = (agent_id, fut)
    _logs_inflight[agent_id] = (fut, lines)
    try:
        try:
            await ws.send_json({"type": "logs", "request_id": rid, "lines": lines})
        except Exception:
            raise KeyError(agent_id)
        raw = await asyncio.wait_for(asyncio.shield(fut), LOGS_TIMEOUT)
    except asyncio.TimeoutError:
        raise TimeoutError(agent_id)
    finally:
        _logs.pop(rid, None)
        if (_logs_inflight.get(agent_id) or (None,))[0] is fut:
            del _logs_inflight[agent_id]
        if not fut.done():  # owner gone (timeout / offline / cancelled): wake any sharer
            fut.set_exception(TimeoutError(agent_id))
            fut.exception()
    return await _redacted(raw, lines)


async def _redacted(raw: dict, lines: int) -> dict:
    """Re-redact (defence in depth) in a thread so a hostile reply can't stall the event loop; a sharer that
    asked for fewer lines than the owner gets only its own tail."""
    out = dict(raw)
    text = "\n".join(out["text"].split("\n")[-(lines + 60):])  # + room for the console section
    out["text"] = await asyncio.to_thread(logredact.redact_text, text) if text else ""
    return out


def _fail_pending(agent_id: str) -> None:
    """Agent disconnected: answer waiting diagnose/logs requests now (route -> 409) instead of timing out."""
    for table in (_diag, _logs):
        for ent in list(table.values()):
            if ent[0] == agent_id and not ent[1].done():
                ent[1].set_exception(KeyError(agent_id))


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
        _fail_pending(agent_id)


async def kick(agent_id: str) -> None:
    ws = conns.pop(agent_id, None)
    if ws:
        _fail_pending(agent_id)
        try:
            await ws.close(code=4401)
        except Exception:
            pass


RANK = {"queued": 0, "sent": 1, "downloading": 2, "printing": 3}


def _sources(status: str) -> tuple[str, ...]:
    """Statuses a job may legally move FROM to reach `status` (never out of a terminal state)."""
    if status == "queued":
        return (db.PENDING,)  # approval; also the only way out of pending_approval besides cancel
    if status == "canceled":
        return ("queued", "sent", "downloading", "printing", "canceling", db.PENDING)
    if status in db.TERMINAL:
        return ("queued", "sent", "downloading", "printing", "canceling")
    if status == "canceling":
        return ("sent", "downloading", "printing")
    if status in RANK:
        below = tuple(k for k, v in RANK.items() if v < RANK[status])
        # "printing" -> "printing" only refreshes the message (e.g. spooler job stuck on an error)
        return below + ("printing",) if status == "printing" else below
    return ()


STARTED_AT = time.time()
AGENT_GRACE = 2 * 3600  # an agent last seen longer ago than this is not shielded by the restart grace
STARTUP_GRACE = 15 * 60  # after a hub restart, give agents up to this long to reconnect before sweeping their jobs


def set_status(job_id: str, status: str, message: str = "", expected_updated_at: float | None = None) -> bool:
    """Conditional transition; returns False (and changes nothing) if it would regress or leave a terminal state."""
    src = _sources(status)
    if not src:
        return False
    ph = ",".join("?" * len(src))
    sql = f"UPDATE jobs SET status=?, message=?, updated_at=? WHERE id=? AND status IN ({ph})"
    args = [status, message, time.time(), job_id, *src]
    if expected_updated_at is not None:
        sql += " AND updated_at=?"
        args.append(expected_updated_at)
    n = db.x(sql, tuple(args))
    if n > 0 and status in db.TERMINAL and status != "failed":  # failed files stay (24 h, see main.purge_old) so admin can retry
        remove_file(job_id)
    if n > 0 and status == "failed":
        _notify_failed(job_id, message)
    if n > 0 and status in ("completed", "failed", "queued"):
        webpush.job_event(job_id, {"queued": "approved"}.get(status, status))  # "queued" is only reachable from pending_approval
    return n > 0


def _notify_failed(job_id: str, message: str) -> None:
    r = db.q1("SELECT filename, person_name, agent_name FROM jobs WHERE id=?", (job_id,))
    if r:
        notify.emit("job_failed", job_id, f"Print Far Home: in lỗi {notify.safe_name(r['filename'])} ({r['person_name'] or 'Khách'}, "
                                           f"{r['agent_name']}): {message or 'không rõ lý do'}"[:500], "/#/jobs")


def reject(job_id: str, reason: str = "") -> bool:
    """pending_approval -> canceled (admin rejected)."""
    n = db.x("UPDATE jobs SET status='canceled', message=?, reject_reason=?, updated_at=? WHERE id=? AND status=?",
             ("Bị từ chối" + (f": {reason}" if reason else ""), reason, time.time(), job_id, db.PENDING))
    if n:
        remove_file(job_id)
        webpush.job_event(job_id, "rejected", reason[:80])
    return n > 0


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
            "options": json.loads(r["options_json"]),
            "preprocessed": pdfprep.preprocessed_for(json.loads(r["options_json"])) if r["kind"] == "file" else []}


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
    if r["status"] == "queued" and jobqueue.is_paused(r["agent_id"], r["printer_id"]):
        return  # admin paused this printer: the job stays queued until resume
    frame = job_frame(r)
    if r["status"] in ("downloading", "printing"):
        frame["resume"] = True
    claimed = r["status"] == "queued"
    if claimed:
        # claim first (queued -> sent, only while still assigned to this agent): a concurrent move/other dispatch
        # then cannot hand the same job to a second agent while this frame is in flight
        if not db.x("UPDATE jobs SET status='sent', message='', updated_at=? WHERE id=? AND status='queued' AND agent_id=?",
                    (time.time(), job_id, r["agent_id"])):
            return
    try:
        await ws.send_json(frame)
    except Exception:
        log.info("send to agent %s failed", r["agent_id"])
        if claimed:
            db.x("UPDATE jobs SET status='queued', updated_at=? WHERE id=? AND status='sent' AND agent_id=?",
                 (time.time(), job_id, r["agent_id"]))
        return
    if claimed:
        cur = db.q1("SELECT status FROM jobs WHERE id=?", (job_id,))
        if cur and cur["status"] in ("canceled", "canceling"):
            await _send_cancel(r["agent_id"], job_id)  # canceled while sending: make sure the agent drops it


async def _send_cancel(agent_id: str, job_id: str) -> None:
    ws = conns.get(agent_id)
    if ws:
        try:
            await ws.send_json({"type": "cancel", "job_id": job_id})
        except Exception:
            pass


async def deliver_pending(agent_id: str) -> None:
    for r in db.q("SELECT id FROM jobs WHERE agent_id=? AND status='canceling' ORDER BY created_at", (agent_id,)):
        await _send_cancel(agent_id, r["id"])
    for r in db.q("SELECT id FROM jobs WHERE agent_id=? AND status IN ('queued','sent','downloading','printing') "
                  f"ORDER BY {jobqueue.ORDER}", (agent_id,)):
        await dispatch(r["id"])


async def deliver_printer(agent_id: str, printer_id: str) -> None:
    """After resume/move: send the queued jobs of one printer in queue order."""
    for r in db.q("SELECT id FROM jobs WHERE agent_id=? AND printer_id=? AND status='queued' "
                  f"ORDER BY {jobqueue.ORDER}", (agent_id, printer_id)):
        await dispatch(r["id"])


async def cancel_job(job_id: str) -> None:
    r = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not r or r["status"] in db.TERMINAL:
        return
    if r["status"] in ("queued", db.PENDING) and set_status(job_id, "canceled", "Đã hủy"):
        return
    # already handed to the agent (or raced into that state): ask the agent to stop, finish on its reply
    set_status(job_id, "canceling", "Đang hủy")
    await _send_cancel(r["agent_id"], job_id)


def sweep_timeouts(now: float | None = None) -> int:
    """Fail jobs stuck in a non-terminal state. Returns number of jobs changed."""
    now = now or time.time()
    seen = {r["id"]: r["last_seen"] or 0 for r in db.q("SELECT id, last_seen FROM agents")}
    n = 0
    for r in db.q("SELECT id, agent_id, status, updated_at FROM jobs "
                  "WHERE status IN ('queued','sent','downloading','printing','canceling','pending_approval')"):
        age = now - r["updated_at"]
        ls = seen.get(r["agent_id"], 0)
        # Grace for an agent that hasn't reconnected since this hub started (it may just have been down with us):
        # based on the agent's last_seen (offline longer than AGENT_GRACE is genuinely gone) and hard-capped at
        # STARTUP_GRACE after hub start, after which every agent is swept normally.
        if r["status"] not in ("queued", db.PENDING) and ls < STARTED_AT and now < min(STARTED_AT + STARTUP_GRACE, ls + AGENT_GRACE):
            continue
        if r["status"] == db.PENDING:
            if age <= PENDING_TIMEOUT:
                continue
            ok = set_status(r["id"], "canceled", "Không được duyệt kịp", r["updated_at"])
        elif r["status"] == "queued" and age > QUEUED_TIMEOUT:
            ok = set_status(r["id"], "failed", "Máy tính chưa bật lại trong 24 giờ", r["updated_at"])
        elif r["status"] == "canceling" and age > ACTIVE_TIMEOUT:
            ok = set_status(r["id"], "canceled", "Đã hủy (agent không phản hồi)", r["updated_at"])
        elif r["status"] in ("sent", "downloading", "printing") and age > ACTIVE_TIMEOUT:
            ok = set_status(r["id"], "failed", "Quá thời gian chờ agent phản hồi", r["updated_at"])
        else:
            continue
        n += int(ok)
    return n
