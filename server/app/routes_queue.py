"""Admin print queue control and job history (docs/CONTRACT-v8.md "Queue management")."""
import json
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from . import audit, auth, config, db, hub, jobqueue, routes

router = APIRouter()
admin_only = APIRouter(dependencies=[Depends(auth.require_admin)])

FILE_GONE = "File đã bị xoá sau 24 giờ, không in lại được. Hãy tải file lên và in lại."


def _fail(e: jobqueue.QueueError):
    raise HTTPException(e.code, e.msg)


def _printers(agent) -> list[dict]:
    return routes._printers(agent)


def _printer_or_404(agent_id: str, printer_id: str):
    agent = db.agent_by_id(agent_id)
    if not agent:
        raise HTTPException(404, "Không tìm thấy máy")
    p = next((x for x in _printers(agent) if x["id"] == printer_id), None)
    if not p:
        raise HTTPException(404, "Không tìm thấy máy in")
    return agent, p


def _job_view(r) -> dict:
    return {"id": r["id"], "filename": r["filename"], "person_name": r["person_name"], "pages_estimate": r["pages_estimate"],
            "status": r["status"], "message": r["message"], "created_at": r["created_at"], "kind": r["kind"]}


class PrinterBody(BaseModel):
    agent_id: str = Field(max_length=100)
    printer_id: str = Field(max_length=300)


@admin_only.get("/api/queue")
def queue_overview():
    paused = jobqueue.paused_set()
    out, seen = [], set()
    for a in db.q("SELECT * FROM agents ORDER BY created_at"):
        for p in _printers(a):
            key = (a["id"], p["id"])
            seen.add(key)
            out.append(_printer_queue(a["id"], a["name"], p["id"], p["name"], p["online"], key in paused))
    # printers that vanished from the agent report but still have queued jobs
    for r in db.q("SELECT DISTINCT agent_id, agent_name, printer_id FROM jobs WHERE status IN ('queued','sent','downloading','printing','canceling')"):
        if (r["agent_id"], r["printer_id"]) not in seen:
            out.append(_printer_queue(r["agent_id"], r["agent_name"], r["printer_id"], r["printer_id"], hub.is_online(r["agent_id"]),
                                      (r["agent_id"], r["printer_id"]) in paused))
    return {"printers": out}


def _printer_queue(agent_id, agent_name, printer_id, name, online, paused) -> dict:
    act = db.q("SELECT * FROM jobs WHERE agent_id=? AND printer_id=? AND status IN ('sent','downloading','printing','canceling') "
               "ORDER BY created_at", (agent_id, printer_id))
    que = db.q(f"SELECT * FROM jobs WHERE agent_id=? AND printer_id=? AND status='queued' ORDER BY {jobqueue.ORDER}", (agent_id, printer_id))
    return {"agent_id": agent_id, "agent_name": agent_name, "printer_id": printer_id, "name": name, "online": online,
            "paused": paused, "active": [_job_view(r) for r in act],
            "queued": [{**_job_view(r), "position": len(act) + i + 1} for i, r in enumerate(que)]}


@admin_only.post("/api/queue/pause")
def pause_printer(body: PrinterBody):
    agent, p = _printer_or_404(body.agent_id, body.printer_id)
    if jobqueue.set_paused(body.agent_id, body.printer_id, True):
        audit.log("admin", "queue_pause", f"{body.agent_id}:{body.printer_id}", p["name"])
    return {"ok": True, "paused": True}


@admin_only.post("/api/queue/resume")
async def resume_printer(body: PrinterBody):
    if not db.agent_by_id(body.agent_id):
        raise HTTPException(404, "Không tìm thấy máy")
    if jobqueue.set_paused(body.agent_id, body.printer_id, False):
        audit.log("admin", "queue_resume", f"{body.agent_id}:{body.printer_id}")
    await hub.deliver_printer(body.agent_id, body.printer_id)
    return {"ok": True, "paused": False}


@admin_only.post("/api/queue/cancel-all")
async def cancel_all(body: PrinterBody):
    _printer_or_404(body.agent_id, body.printer_id)
    n = 0
    for r in db.q("SELECT id FROM jobs WHERE agent_id=? AND printer_id=? AND status='queued'", (body.agent_id, body.printer_id)):
        if hub.set_status(r["id"], "canceled", "Quản trị đã hủy cả hàng chờ"):
            n += 1
    audit.log("admin", "queue_cancel_all", f"{body.agent_id}:{body.printer_id}", f"{n} tác vụ")
    return {"ok": True, "canceled": n}


class ReorderBody(BaseModel):
    direction: str | None = Field(None, pattern="^(up|down|top|bottom)$")
    to: int | None = Field(None, ge=1, le=100000)


@admin_only.post("/api/queue/jobs/{job_id}/reorder")
def reorder_job(job_id: str, body: ReorderBody):
    try:
        ids = jobqueue.reorder(job_id, body.to, body.direction)
    except jobqueue.QueueError as e:
        _fail(e)
    audit.log("admin", "queue_reorder", job_id, f"vị trí {ids.index(job_id) + 1}/{len(ids)}")
    return {"ok": True, "position": ids.index(job_id) + 1, "order": ids}


@admin_only.post("/api/queue/jobs/{job_id}/move")
async def move_job(job_id: str, body: PrinterBody):
    r = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not r:
        raise HTTPException(404, "Không tìm thấy tác vụ")
    if r["status"] != "queued":
        raise HTTPException(409, "Chỉ chuyển được tác vụ đang chờ (chưa gửi tới máy in)")
    agent, p = _printer_or_404(body.agent_id, body.printer_id)
    if (body.agent_id, body.printer_id) == (r["agent_id"], r["printer_id"]):
        raise HTTPException(400, "Tác vụ đã ở máy in này")
    if body.agent_id != r["agent_id"] and not hub.is_online(body.agent_id):
        raise HTTPException(409, "Máy tính đích đang ngoại tuyến")
    if r["kind"] == "file" and not (r["file_path"] and Path(r["file_path"]).is_file()):
        raise HTTPException(409, FILE_GONE)
    try:
        routes.check_capabilities(p["capabilities"], {**routes.DEFAULT_OPTS, **json.loads(r["options_json"])})
    except HTTPException as e:
        raise HTTPException(400, f"Không chuyển được: {e.detail}")
    n = db.x("UPDATE jobs SET agent_id=?, agent_name=?, printer_id=?, queue_pos=?, updated_at=? WHERE id=? AND status='queued'",
             (agent["id"], agent["name"], body.printer_id, time.time(), time.time(), job_id))
    if not n:
        raise HTTPException(409, "Tác vụ vừa được gửi đi, không chuyển được nữa")
    audit.log("admin", "queue_move", job_id, f"{r['agent_id']}:{r['printer_id']} -> {body.agent_id}:{body.printer_id}")
    await hub.dispatch(job_id)
    return {"ok": True, "job": _job_view(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)))}


@admin_only.post("/api/queue/jobs/{job_id}/retry")
async def retry_job(job_id: str):
    r = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not r:
        raise HTTPException(404, "Không tìm thấy tác vụ")
    if r["status"] != "failed":
        raise HTTPException(409, "Chỉ in lại được tác vụ bị lỗi")
    agent = db.agent_by_id(r["agent_id"])
    if not agent:
        raise HTTPException(409, "Máy tính này đã bị gỡ")
    new_id, path = uuid.uuid4().hex[:16], None
    if r["kind"] == "file":
        src = Path(r["file_path"]) if r["file_path"] else None
        if not src or not src.is_file():
            raise HTTPException(410, FILE_GONE)
        path = config.JOBS_DIR / f"{new_id}.pdf"
        shutil.copyfile(src, path)
    now = time.time()
    db.x("INSERT INTO jobs(id,kind,filename,size,agent_id,agent_name,printer_id,options_json,status,message,created_at,updated_at,"
         "file_path,pages,owner,person_name,pages_estimate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (new_id, r["kind"], r["filename"], r["size"], agent["id"], agent["name"], r["printer_id"], r["options_json"], "queued", "",
          now, now, str(path) if path else None, r["pages"], r["owner"], r["person_name"], r["pages_estimate"]))
    audit.log("admin", "job_retry", job_id, f"-> {new_id}")
    await hub.dispatch(new_id)
    return {"ok": True, "job": _job_view(db.q1("SELECT * FROM jobs WHERE id=?", (new_id,)))}


# ---------------------------------------------------------------- history
@admin_only.get("/api/jobs/history")
def job_history(person: str = "", printer: str = "", agent_id: str = "", status: str = "", date_from: str = "", date_to: str = "",
                q: str = "", page: int = 1, page_size: int = 50):
    try:
        return jobqueue.history(page, page_size, person=person, printer=printer, agent_id=agent_id, status=status,
                                date_from=date_from, date_to=date_to, q=q)
    except jobqueue.QueueError as e:
        _fail(e)


@admin_only.get("/api/jobs/history.csv")
def job_history_csv(person: str = "", printer: str = "", agent_id: str = "", status: str = "", date_from: str = "",
                    date_to: str = "", q: str = ""):
    try:
        body = jobqueue.history_csv(person=person, printer=printer, agent_id=agent_id, status=status, date_from=date_from,
                                    date_to=date_to, q=q)
    except jobqueue.QueueError as e:
        _fail(e)
    rows = body.count(b"\n") - 1
    audit.log("admin", "history_export", "", f"{rows} dòng")
    name = f"lich-su-in-{datetime.now().strftime('%Y%m%d')}.csv"
    return Response(body, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})


router.include_router(admin_only)
