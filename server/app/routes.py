import hashlib
import json
import re
import secrets
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import auth, config, convert, db, hub

router = APIRouter()
protected = APIRouter(dependencies=[Depends(auth.require_auth)])

DUPLEX = ("one-sided", "two-sided-long-edge", "two-sided-short-edge")
COLOR = ("auto", "monochrome", "color")
MEDIA = ("A4", "A5", "B5", "Letter", "Legal")
ORIENT = ("auto", "portrait", "landscape")
PPS = (1, 2, 4, 6, 9)
RANGE_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
AGENT_FILES = {"install.sh", "install.ps1", "pfh_agent.tar.gz"}


class LoginBody(BaseModel):
    password: str


@router.post("/api/login")
async def login(body: LoginBody, request: Request, response: Response):
    ip = request.client.host if request.client else ""
    if auth.login_locked(ip):
        raise HTTPException(429, "Đăng nhập sai quá nhiều lần, hãy thử lại sau ít phút")
    if not auth.check_password(body.password):
        auth.record_failure(ip)
        await auth.fail_delay()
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
                    "connection": p.get("connection", "other"), "is_default": bool(p.get("is_default", False))})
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


@protected.get("/api/printers")
def list_printers():
    out = []
    for r in db.q("SELECT * FROM agents ORDER BY created_at"):
        out.extend(_printers(r))
    return out


# ---------------------------------------------------------------- jobs

DEFAULT_OPTS = {"copies": 1, "duplex": "one-sided", "color": "auto", "page_ranges": "", "media": "A4",
                "orientation": "auto", "fit_to_page": True, "pages_per_sheet": 1}


def _create_job(kind: str, filename: str, size: int, agent, printer_id: str, opts: dict,
                job_id: str | None = None, file_path: str | None = None) -> dict:
    job_id = job_id or uuid.uuid4().hex[:16]
    now = time.time()
    db.x("INSERT INTO jobs(id,kind,filename,size,agent_id,agent_name,printer_id,options_json,status,message,"
         "created_at,updated_at,file_path) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (job_id, kind, filename, size, agent["id"], agent["name"], printer_id, json.dumps(opts),
          "queued", "", now, now, file_path))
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


def _enum(v: str, allowed, label: str):
    if v not in allowed:
        raise HTTPException(400, f"Giá trị {label} không hợp lệ")
    return v


@protected.post("/api/jobs")
async def create_job(
    file: UploadFile = File(...), agent_id: str = Form(...), printer_id: str = Form(...),
    copies: int = Form(1), duplex: str = Form("one-sided"), color: str = Form("auto"),
    page_ranges: str = Form(""), media: str = Form("A4"), orientation: str = Form("auto"),
    fit_to_page: str = Form("true"), pages_per_sheet: int = Form(1),
):
    agent = db.agent_by_id(agent_id)
    if not agent:
        raise HTTPException(404, "Không tìm thấy máy")
    if not printer_id.strip():
        raise HTTPException(400, "Chưa chọn máy in")
    if not 1 <= copies <= 99:
        raise HTTPException(400, "Số bản in phải từ 1 đến 99")
    page_ranges = page_ranges.strip()
    if page_ranges and not RANGE_RE.match(page_ranges):
        raise HTTPException(400, "Khoảng trang không hợp lệ (ví dụ: 1-3,5)")
    if pages_per_sheet not in PPS:
        raise HTTPException(400, "Số trang trên mỗi tờ không hợp lệ")
    opts = {"copies": copies, "duplex": _enum(duplex, DUPLEX, "duplex"), "color": _enum(color, COLOR, "màu"),
            "page_ranges": page_ranges, "media": _enum(media, MEDIA, "khổ giấy"),
            "orientation": _enum(orientation, ORIENT, "hướng giấy"),
            "fit_to_page": fit_to_page.strip().lower() in ("true", "1", "yes", "on"),
            "pages_per_sheet": pages_per_sheet}

    filename = convert.safe_name(file.filename)
    ext = Path(filename).suffix.lower()
    if ext not in convert.allowed_extensions():
        if ext in convert.OFFICE_EXT:
            raise HTTPException(400, "Server chưa cài LibreOffice nên không in được file này. Hãy xuất PDF trước.")
        raise HTTPException(400, f"Không hỗ trợ định dạng {ext or '(không có đuôi)'}")

    job_id = uuid.uuid4().hex[:16]
    tmp = config.TMP_DIR / f"{job_id}{ext}"
    out = config.JOBS_DIR / f"{job_id}.pdf"
    try:
        await convert.save_upload(file, tmp)
        await convert.to_pdf(tmp, ext, out)
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    finally:
        tmp.unlink(missing_ok=True)
    _create_job("file", filename, out.stat().st_size, agent, printer_id, opts, job_id, str(out))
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
