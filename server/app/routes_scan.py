"""CONTRACT-v8 "Scanning" routes. Kept out of routes.py on purpose."""
import asyncio
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import audit, auth, config, convert, db, pdfwork, scans

router = APIRouter()
protected = APIRouter(dependencies=[Depends(auth.require_user)])
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ScanBody(BaseModel):
    agent_id: str
    scanner: str
    options: dict | None = None


@protected.get("/api/scanners")
def list_scanners(p: dict = Depends(auth.require_user)):
    ok = scans.allowed(p)
    return {"allowed": ok, "scanners": scans.listing() if ok else []}


@protected.post("/api/scans")
async def create_scan(body: ScanBody, p: dict = Depends(auth.require_user)):
    return {"scan": await scans.create(p, body.agent_id, body.scanner, body.options)}


@protected.get("/api/scans")
def list_scans(p: dict = Depends(auth.require_user)):
    return scans.list_for(p)


@protected.get("/api/scans/{scan_id}")
def get_scan(scan_id: str, p: dict = Depends(auth.require_user)):
    return {"scan": scans.scan_dict(scans.get_for(scan_id, p))}


def _ready(scan_id: str, p: dict):
    r = scans.get_for(scan_id, p)
    if r["state"] != "done" or not r["file_path"] or not Path(r["file_path"]).is_file():
        raise HTTPException(404, "Bản quét chưa sẵn sàng")
    return r


@protected.get("/api/scans/{scan_id}/file")
def scan_file(scan_id: str, p: dict = Depends(auth.require_user)):
    r = _ready(scan_id, p)
    ext = Path(r["file_path"]).suffix
    name = time.strftime("Quet-%Y%m%d-%H%M%S", time.localtime(r["created_at"])) + ext
    return FileResponse(r["file_path"], media_type=r["mime"], filename=name, content_disposition_type="attachment", headers=NO_STORE)


@protected.get("/api/scans/{scan_id}/preview")
async def scan_preview(scan_id: str, p: dict = Depends(auth.require_user)):
    r = _ready(scan_id, p)
    if r["mime"] == "image/jpeg":
        return FileResponse(r["file_path"], media_type="image/jpeg", content_disposition_type="inline", headers=NO_STORE)
    dest = config.SCANS_DIR / f"{scan_id}-preview.png"
    if not dest.is_file():
        await convert.run_pdf(pdfwork.w_render, r["file_path"], 1, 640, str(dest))
    return FileResponse(dest, media_type="image/png", content_disposition_type="inline", headers=NO_STORE)


@protected.post("/api/scans/{scan_id}/print")
async def scan_to_print(scan_id: str, p: dict = Depends(auth.require_user)):
    """Copy the scan into the normal upload pipeline so the user can print it."""
    from . import routes  # lazy: routes imports a lot
    r = _ready(scan_id, p)
    src = Path(r["file_path"])
    name = time.strftime("Quet-%H%M%S", time.localtime(r["created_at"])) + src.suffix

    async def save(dest: Path) -> int:
        await asyncio.to_thread(shutil.copyfile, src, dest)
        return dest.stat().st_size
    return {"upload": await routes.ingest_upload(name, p["owner"], save)}


@protected.delete("/api/scans/{scan_id}")
async def delete_scan(scan_id: str, p: dict = Depends(auth.require_user)):
    await scans.delete(scan_id, p)
    audit.log(audit.actor_of(p), "scan_delete", scan_id)
    return {"ok": True}


@router.post("/api/agent/scans/{scan_id}")
async def agent_scan_upload(scan_id: str, request: Request):
    return await scans.receive(auth.agent_from_request(request), scan_id, request)


router.include_router(protected)
