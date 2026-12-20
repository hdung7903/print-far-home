import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import agent_ws, auth, config, convert, db, hub, hubchecks, pdfprep, pdfwork, uploads

log = logging.getLogger("pfh.routes")
router = APIRouter()
protected = APIRouter(dependencies=[Depends(auth.require_auth)])

DUPLEX = ("one-sided", "two-sided-long-edge", "two-sided-short-edge")
COLOR = ("auto", "monochrome", "color")
MEDIA = ("A4", "A5", "A6", "B5", "Letter", "Legal", "Executive")
PAGE_SET = ("all", "odd", "even")
SCALING = ("fit", "actual", "fill", "custom")
QUALITY = ("draft", "normal", "high")
ORIENT = ("auto", "portrait", "landscape")
PPS = (1, 2, 4, 6, 9, 16)
RANGE_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
AGENT_FILES = {"install.sh", "install.ps1", "pfh_agent.tar.gz"}


class LoginBody(BaseModel):
    password: str


@router.post("/api/login")
async def login(body: LoginBody, request: Request, response: Response):
    ip = request.client.host if request.client else ""
    if auth.login_locked(ip):  # public IPs only; the password is not even checked while locked
        raise HTTPException(429, auth.LOCK_MESSAGE.format(m=auth.lock_minutes(ip)))
    try:
        ok = await asyncio.wait_for(auth.attempt_login(ip, body.password), 20)
    except auth.LoginBusy:
        raise HTTPException(429, auth.BUSY_MESSAGE)
    except asyncio.TimeoutError:
        raise HTTPException(429, "Máy chủ đang bận, thử lại sau")
    if not ok:
        raise HTTPException(401, "Sai mật khẩu")
    response.set_cookie(auth.COOKIE, auth.make_token(), max_age=config.SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=config.COOKIE_SECURE)
    return {"ok": True}


@router.post("/api/logout")
def logout(request: Request, response: Response):
    auth.revoke(request.cookies.get(auth.COOKIE))
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


@router.get("/healthz")
def healthz():
    return {"ok": True}


@protected.get("/api/me")
def me():
    return {"ok": True, "max_upload_mb": config.MAX_UPLOAD_MB, "office_supported": bool(config.SOFFICE),
            "extensions": convert.allowed_extensions()}


# ---------------------------------------------------------------- agents / printers

def _printers(row) -> list[dict]:
    online = hub.is_online(row["id"])
    try:
        plist = json.loads(row["printers_json"])
    except ValueError:
        plist = []
    out = []
    for p in plist if isinstance(plist, list) else []:
        if not isinstance(p, dict):
            continue
        out.append({"agent_id": row["id"], "agent_name": row["name"], "online": online,
                    "id": str(p.get("id", "")), "name": p.get("name", ""), "model": p.get("model", ""),
                    "uri": p.get("uri", ""), "state": p.get("state", "unknown"),
                    "message": p.get("message", ""), "is_brother": bool(p.get("is_brother", False)),
                    "connection": p.get("connection", "other"), "is_default": bool(p.get("is_default", False)),
                    "capabilities": agent_ws.clean_caps(p.get("capabilities"))})
    return out


def agent_dict(row) -> dict:
    return {"id": row["id"], "name": row["name"], "hostname": row["hostname"], "os": row["os"],
            "version": row["version"], "online": hub.is_online(row["id"]), "last_seen": row["last_seen"],
            "created_at": row["created_at"], "printers": _printers(row)}


def install_base_url() -> str:
    """URL baked into agent install commands. Never derived from request headers (spoofable)."""
    u = config.PUBLIC_URL
    if not u:
        raise HTTPException(400, "Cần đặt PUBLIC_URL (vd: https://print.example.com) trong .env để tạo lệnh cài agent")
    if not u.startswith("https://") and not config.ALLOW_HTTP_INSTALL:
        raise HTTPException(400, "Lệnh cài agent chạy với quyền root nên chỉ được phát qua HTTPS. "
                                 "Hãy dùng PUBLIC_URL=https://..., hoặc đặt ALLOW_HTTP_INSTALL=true nếu chỉ dùng trong mạng LAN tin cậy")
    return u


_tar_hash: tuple[float, str] | None = None


def agent_tarball_sha256() -> str:
    global _tar_hash
    p = config.AGENT_DIST / "pfh_agent.tar.gz"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return ""
    if not _tar_hash or _tar_hash[0] != mtime:
        _tar_hash = (mtime, hashlib.sha256(p.read_bytes()).hexdigest())
    return _tar_hash[1]


class AgentBody(BaseModel):
    name: str


@protected.get("/api/agents")
def list_agents():
    return [agent_dict(r) for r in db.q("SELECT * FROM agents ORDER BY created_at")]


@protected.post("/api/agents")
def create_agent(body: AgentBody):
    name = body.name.strip()[:60]
    if not name:
        raise HTTPException(400, "Tên máy không được để trống")
    u = install_base_url()
    h = agent_tarball_sha256()
    token = secrets.token_urlsafe(32)
    agent_id = uuid.uuid4().hex[:12]
    db.x("INSERT INTO agents(id,name,token_sha256,created_at) VALUES(?,?,?,?)",
         (agent_id, name, db.sha(token), time.time()))
    install = {
        "linux": f"curl -fsSL {u}/agent/install.sh | sudo PFH_SERVER={u} PFH_TOKEN={token} PFH_SHA256={h} sh",
        "docker": (f"docker run -d --name pfh-agent --restart unless-stopped -v /dev/bus/usb:/dev/bus/usb "
                   f"--device-cgroup-rule='c 189:* rmw' -e PFH_SERVER={u} -e PFH_TOKEN={token} pfh-agent"),
        "windows": (f"$env:PFH_SERVER='{u}'; $env:PFH_TOKEN='{token}'; $env:PFH_SHA256='{h}'; "
                    f"irm {u}/agent/install.ps1 | iex"),
    }
    return {"agent": agent_dict(db.agent_by_id(agent_id)), "token": token, "install": install}


@protected.delete("/api/agents/{agent_id}")
async def delete_agent(agent_id: str):
    if agent_id == "local":
        raise HTTPException(400, "Không thể xóa máy chủ cục bộ")
    if not db.agent_by_id(agent_id):
        raise HTTPException(404, "Không tìm thấy máy")
    await hub.kick(agent_id)
    for r in db.q("SELECT id FROM jobs WHERE agent_id=?", (agent_id,)):
        hub.remove_file(r["id"])
    db.x("DELETE FROM jobs WHERE agent_id=?", (agent_id,))
    db.x("DELETE FROM agents WHERE id=?", (agent_id,))
    return {"ok": True}


@protected.post("/api/agents/{agent_id}/diagnose")
async def diagnose_agent(agent_id: str):
    if not db.agent_by_id(agent_id):
        raise HTTPException(404, "Không tìm thấy máy")
    try:
        report = await hub.diagnose(agent_id)
    except KeyError:
        raise HTTPException(409, "Máy tính đang offline")
    except TimeoutError:
        raise HTTPException(504, "Máy tính không phản hồi, thử lại sau")
    if agent_id == "local":
        report["hub_checks"] = await asyncio.to_thread(hubchecks.run)
    return {"report": report}


@protected.get("/api/printers")
def list_printers():
    out = []
    for r in db.q("SELECT * FROM agents ORDER BY created_at"):
        out.extend(_printers(r))
    return out


# ---------------------------------------------------------------- uploads

SOURCE_TYPES = {".pdf": "pdf", ".txt": "text"}


def _source_type(ext: str) -> str:
    if ext in convert.IMAGE_EXT:
        return "image"
    return SOURCE_TYPES.get(ext, "office")


def _upload_row(upload_id: str):
    r = db.q1("SELECT * FROM uploads WHERE id=?", (upload_id,))
    if not r or r["expires_at"] < time.time() or not Path(r["file_path"]).is_file():
        raise HTTPException(404, "Không tìm thấy file đã tải lên (có thể đã hết hạn), hãy tải lại")
    return r


@protected.post("/api/uploads")
async def create_upload(file: UploadFile = File(...), single_page_sheets: str = Form("false"),
                        paper_hint: str = Form("")):
    filename = convert.safe_name(file.filename)
    ext = Path(filename).suffix.lower()
    if ext not in convert.allowed_extensions():
        if ext in convert.OFFICE_EXT:
            raise HTTPException(400, "Server chưa cài LibreOffice nên không in được file này. Hãy xuất PDF trước.")
        raise HTTPException(400, f"Không hỗ trợ định dạng {ext or '(không có đuôi)'}")
    spp = single_page_sheets.strip().lower() in ("true", "1", "yes", "on")
    upload_id = uuid.uuid4().hex[:16]
    tmp = config.TMP_DIR / f"{upload_id}{ext}"
    out = uploads.pdf_path(upload_id)
    try:
        in_size = await convert.save_upload(file, tmp)
        uploads.make_room(in_size)  # enforce the cap before spending CPU on conversion
        await convert.to_pdf(tmp, ext, out, spp)
        pages, orient = await convert.run_pdf(pdfwork.w_inspect, str(out))
        uploads.make_room(out.stat().st_size)  # real size of the converted PDF
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    finally:
        tmp.unlink(missing_ok=True)
    now = time.time()
    db.x("INSERT INTO uploads(id,filename,size,source_type,pages,orientation,created_at,expires_at,file_path) "
         "VALUES(?,?,?,?,?,?,?,?,?)",
         (upload_id, filename, out.stat().st_size, _source_type(ext), pages, orient, now,
          now + config.UPLOAD_TTL, str(out)))
    return {"upload": db.upload_dict(db.q1("SELECT * FROM uploads WHERE id=?", (upload_id,)))}


@protected.get("/api/uploads/{upload_id}")
def get_upload(upload_id: str):
    return {"upload": db.upload_dict(_upload_row(upload_id))}


@protected.get("/api/uploads/{upload_id}/pdf")
def get_upload_pdf(upload_id: str):
    r = _upload_row(upload_id)
    return FileResponse(r["file_path"], media_type="application/pdf", content_disposition_type="inline",
                        filename=Path(r["filename"]).stem + ".pdf")


@protected.get("/api/uploads/{upload_id}/pages/{n}.png")
async def get_upload_page(upload_id: str, n: int, w: int = 320):
    r = _upload_row(upload_id)
    if not 1 <= n <= r["pages"]:
        raise HTTPException(404, "Không có trang này")
    if not 80 <= w <= 1200:
        raise HTTPException(400, "Độ rộng ảnh phải từ 80 đến 1200")
    try:
        p = await uploads.render_page(upload_id, n, w)
    except Exception:
        log.exception("render failed")
        raise HTTPException(500, "Không tạo được ảnh xem trước")
    return FileResponse(p, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


@protected.delete("/api/uploads/{upload_id}")
def delete_upload(upload_id: str):
    if not db.q1("SELECT 1 FROM uploads WHERE id=?", (upload_id,)):
        raise HTTPException(404, "Không tìm thấy file đã tải lên")
    uploads.remove_upload_files(upload_id)
    db.x("DELETE FROM uploads WHERE id=?", (upload_id,))
    return {"ok": True}


# ---------------------------------------------------------------- jobs

MAX_SCALE = (10, 400)
DEFAULT_OPTS = {"copies": 1, "collate": True, "duplex": "one-sided", "color": "auto", "media": "A4",
                "orientation": "auto", "page_ranges": "", "page_set": "all", "reverse": False,
                "pages_per_sheet": 1, "scaling": "fit", "scale_percent": 100, "quality": "normal", "tray": ""}


def _int(v, label: str) -> int:
    if isinstance(v, bool):
        raise HTTPException(400, f"Giá trị {label} không hợp lệ")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        v = int(v)
    if not isinstance(v, int):
        raise HTTPException(400, f"Giá trị {label} không hợp lệ")
    return v


def _bool(v, label: str) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    raise HTTPException(400, f"Giá trị {label} không hợp lệ")


def normalize_options(raw) -> dict:
    """Validate PrintOptions v2; missing fields get defaults; deprecated fit_to_page=false -> scaling actual."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise HTTPException(400, "Tùy chọn in không hợp lệ")
    o = dict(DEFAULT_OPTS)
    if "copies" in raw:
        o["copies"] = _int(raw["copies"], "số bản in")
    if not 1 <= o["copies"] <= 99:
        raise HTTPException(400, "Số bản in phải từ 1 đến 99")
    for key, allowed, label in (("duplex", DUPLEX, "duplex"), ("color", COLOR, "màu"), ("media", MEDIA, "khổ giấy"),
                                ("orientation", ORIENT, "hướng giấy"), ("page_set", PAGE_SET, "tập trang"),
                                ("scaling", SCALING, "tỷ lệ in"), ("quality", QUALITY, "chất lượng")):
        if key in raw:
            if raw[key] not in allowed:
                raise HTTPException(400, f"Giá trị {label} không hợp lệ")
            o[key] = raw[key]
    if "scaling" not in raw and "fit_to_page" in raw and _bool(raw["fit_to_page"], "fit_to_page") is False:
        o["scaling"] = "actual"
    for key, label in (("collate", "collate"), ("reverse", "đảo thứ tự")):
        if key in raw:
            o[key] = _bool(raw[key], label)
    if "page_ranges" in raw:
        pr = raw["page_ranges"]
        if not isinstance(pr, str):
            raise HTTPException(400, "Khoảng trang không hợp lệ (ví dụ: 1-3,5)")
        pr = re.sub(r"\s+", "", pr)
        if pr and not RANGE_RE.match(pr):
            raise HTTPException(400, "Khoảng trang không hợp lệ (ví dụ: 1-3,5)")
        o["page_ranges"] = pr
    if "pages_per_sheet" in raw:
        o["pages_per_sheet"] = _int(raw["pages_per_sheet"], "số trang trên mỗi tờ")
        if o["pages_per_sheet"] not in PPS:
            raise HTTPException(400, "Số trang trên mỗi tờ không hợp lệ")
    if "scale_percent" in raw:
        o["scale_percent"] = _int(raw["scale_percent"], "phần trăm tỷ lệ")
    if not MAX_SCALE[0] <= o["scale_percent"] <= MAX_SCALE[1]:
        raise HTTPException(400, "Tỷ lệ phải từ 10% đến 400%")
    if "tray" in raw:
        if not isinstance(raw["tray"], str) or len(raw["tray"]) > 100:
            raise HTTPException(400, "Khay giấy không hợp lệ")
        o["tray"] = raw["tray"]
    return o


def _printer_caps(agent, printer_id: str) -> dict | None:
    """Capabilities of printer_id from the agent's last report; None if the printer isn't known."""
    for p in _printers(agent):
        if p["id"] == printer_id:
            return p["capabilities"]
    return None


def check_capabilities(caps: dict | None, o: dict) -> None:
    if not caps:
        return
    if caps["duplex"] is False and o["duplex"] != "one-sided":
        raise HTTPException(400, "Máy in này không hỗ trợ in 2 mặt")
    if caps["color"] is False and o["color"] == "color":
        raise HTTPException(400, "Máy in này không in màu")
    if caps["media"] and o["media"] not in caps["media"]:
        raise HTTPException(400, f"Máy in này không hỗ trợ khổ giấy {o['media']}")
    if o["tray"] and caps["trays"] and o["tray"] not in [t["id"] for t in caps["trays"]]:
        raise HTTPException(400, "Máy in này không có khay giấy đã chọn")


def _create_job(kind: str, filename: str, size: int, agent, printer_id: str, opts: dict,
                job_id: str | None = None, file_path: str | None = None, pages: int = 1) -> dict:
    job_id = job_id or uuid.uuid4().hex[:16]
    now = time.time()
    db.x("INSERT INTO jobs(id,kind,filename,size,agent_id,agent_name,printer_id,options_json,status,message,"
         "created_at,updated_at,file_path,pages) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (job_id, kind, filename, size, agent["id"], agent["name"], printer_id, json.dumps(opts),
          "queued", "", now, now, file_path, pages))
    return job_id


class TestBody(BaseModel):
    agent_id: str
    printer_id: str


@protected.post("/api/printers/test")
async def test_print(body: TestBody):
    agent = db.agent_by_id(body.agent_id)
    if not agent:
        raise HTTPException(404, "Không tìm thấy máy")
    jid = _create_job("test", "Trang in thử", 0, agent, body.printer_id, dict(DEFAULT_OPTS))
    await hub.dispatch(jid)
    return {"job": db.job_dict(db.q1("SELECT * FROM jobs WHERE id=?", (jid,)))}


class JobBody(BaseModel):
    upload_id: str
    agent_id: str
    printer_id: str
    options: dict | None = None


@protected.post("/api/jobs")
async def create_job(body: JobBody):
    agent = db.agent_by_id(body.agent_id)
    if not agent:
        raise HTTPException(404, "Không tìm thấy máy")
    if not body.printer_id.strip():
        raise HTTPException(400, "Chưa chọn máy in")
    up = _upload_row(body.upload_id)
    opts = normalize_options(body.options)
    check_capabilities(_printer_caps(agent, body.printer_id), opts)

    job_id = uuid.uuid4().hex[:16]
    out = config.JOBS_DIR / f"{job_id}.pdf"
    try:
        with uploads.in_use(body.upload_id):
            pages = await convert.run_pdf(pdfwork.w_build, up["file_path"], str(out), opts)
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    _create_job("file", up["filename"], out.stat().st_size, agent, body.printer_id, opts, job_id, str(out), pages)
    await hub.dispatch(job_id)
    return {"job": db.job_dict(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)))}


@protected.get("/api/jobs")
def list_jobs(limit: int = 50):
    limit = max(1, min(limit, 500))
    return [db.job_dict(r) for r in db.q("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))]


@protected.delete("/api/jobs/{job_id}")
async def cancel_job(job_id: str):
    if not db.q1("SELECT 1 FROM jobs WHERE id=?", (job_id,)):
        raise HTTPException(404, "Không tìm thấy tác vụ")
    await hub.cancel_job(job_id)
    return {"ok": True}


# ---------------------------------------------------------------- agent HTTP

@router.get("/api/agent/jobs/{job_id}/file")
def agent_job_file(job_id: str, request: Request):
    agent = auth.agent_from_request(request)
    r = db.q1("SELECT * FROM jobs WHERE id=? AND agent_id=?", (job_id, agent["id"]))
    if not r or not r["file_path"] or not Path(r["file_path"]).is_file():
        raise HTTPException(404, "Không tìm thấy file")
    return FileResponse(r["file_path"], media_type="application/pdf", filename=r["filename"])


@router.get("/agent/{filename}")
def agent_dist(filename: str):
    if filename not in AGENT_FILES:
        raise HTTPException(404, "Không tìm thấy")
    p = config.AGENT_DIST / filename
    if not p.is_file():
        raise HTTPException(404, "Không tìm thấy")
    return FileResponse(p)


router.include_router(protected)
