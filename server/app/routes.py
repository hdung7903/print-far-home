import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import agent_ws, archives, archivework, audit, avscan, agentupdate, auth, channel, config, convert, db, devicetokens, hub, hubchecks, jobqueue, linkimport, monitor, notify, officeprep, pairing, pdfprep, pdfwork, passkeys, people, policy, printerstatus, uploads, webpush

log = logging.getLogger("pfh.routes")
router = APIRouter()
protected = APIRouter(dependencies=[Depends(auth.require_user)])
admin_only = APIRouter(dependencies=[Depends(auth.require_admin)])

DUPLEX = ("one-sided", "two-sided-long-edge", "two-sided-short-edge")
COLOR = ("auto", "monochrome", "color")
MEDIA = ("A4", "A5", "A6", "B5", "Letter", "Legal", "Executive")
PAGE_SET = ("all", "odd", "even")
SCALING = ("fit", "actual", "fill", "custom")
QUALITY = ("draft", "normal", "high")
ORIENT = ("auto", "portrait", "landscape")
PPS = (1, 2, 4, 6, 9, 16)
RANGE_RE = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")
SHORTCUT_KEY = "shortcut_url"
SHORTCUT_LINK_KEY = "shortcut_link_url"  # second iCloud shortcut: "In link"
SHORTCUT_RE = re.compile(r"^https://www\.icloud\.com/shortcuts/[A-Za-z0-9]{8,64}$")
AGENT_FILES = {"install.sh", "install.ps1", "pfh_agent.tar.gz"}


class LoginBody(BaseModel):
    password: str


def _set_cookie(request: Request, response: Response, name: str, value: str, max_age: int) -> None:
    # Secure when the request is https (after trusted proxy headers) or when forced on the print channel.
    secure = request.url.scheme == "https" or (config.COOKIE_SECURE and channel.channel_of(request.scope) == "print")
    response.set_cookie(name, value, max_age=max_age, httponly=True, samesite="strict", secure=secure)


@router.get("/api/whoami")
def whoami(request: Request):
    ch = channel.channel_of(request.scope)
    p = auth.current(request)
    out = {"channel": ch, "authenticated": p is not None, "role": p["role"] if p else None,
           "share_enabled": auth.share_enabled()}
    if ch == "print":  # passkeys exist on the public print site only
        out.update(passkeys=passkeys.available(), passkey_rp_id=passkeys.rp_id())
    return out


@router.post("/api/login")
async def login(body: LoginBody, request: Request, response: Response):
    ch = channel.channel_of(request.scope)
    role = auth.role_for(ch)
    if role == "user" and not auth.share_enabled():
        raise HTTPException(403, "Chủ máy chưa bật chia sẻ in")
    ip = request.client.host if request.client else ""
    if auth.login_locked(ip, role):  # public IPs only; the password is not even checked while locked
        raise HTTPException(429, auth.LOCK_MESSAGE.format(m=auth.lock_minutes(ip, role)))
    try:
        ok = await asyncio.wait_for(auth.attempt_login(ip, body.password, role), 20)
    except auth.LoginBusy:
        raise HTTPException(429, auth.BUSY_MESSAGE)
    except asyncio.TimeoutError:
        raise HTTPException(429, "Máy chủ đang bận, thử lại sau")
    if not ok:
        if role == "admin":
            audit.log(f"ip:{ip}", "login_fail", "", "sai mật khẩu")
        raise HTTPException(401, "Sai mật khẩu")
    if role == "admin":
        audit.log("admin", "login", f"ip:{ip}")
        owner = auth.ADMIN_OWNER
    else:
        cid = auth.new_client_id()  # rotated on every login: a shared browser never inherits the previous user's data
        owner = db.sha(cid)
        _set_cookie(request, response, auth.CLIENT_COOKIE, cid, 365 * 24 * 3600)
    _set_cookie(request, response, auth.cookie_name(ch), auth.make_token(role, owner), config.SESSION_HOURS * 3600)
    return {"ok": True, "role": role}


@router.post("/api/logout")
def logout(request: Request, response: Response, body: dict | None = None):
    name = auth.cookie_name(channel.channel_of(request.scope))
    token = request.cookies.get(name)
    current = auth.current(request)
    if body and isinstance(body.get("endpoint"), str) and current:
        webpush.unsubscribe(current["owner"], body["endpoint"])
    auth.revoke(token)
    response.delete_cookie(name)
    if channel.channel_of(request.scope) == "print":
        response.delete_cookie(auth.CLIENT_COOKIE)
    return {"ok": True}


def _other_session(request: Request, owner: str, creator: str = "") -> bool:
    """True when the request already carries a valid session of a DIFFERENT owner. The session that created the
    token (e.g. a guest's own browser session, whose owner differs from the token's tok:<id>) is not "other"."""
    cur = auth.current(request)
    return cur is not None and cur["owner"] not in {owner, creator} - {""}


_PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


@router.get("/i/{token}", include_in_schema=False)
async def open_invite(token: str, request: Request):
    """Public invite link. Side-effect free (chat apps prefetch links): validates, then hands over to the web page,
    which consumes the invite only when the person taps the button (POST /api/invites/redeem)."""
    if channel.channel_of(request.scope) == "admin":
        raise HTTPException(404, auth.NOT_FOUND)
    ip = request.client.host if request.client else ""
    if auth.login_locked(ip, "user") or await asyncio.to_thread(people.peek, token) is None:
        if not auth.login_locked(ip, "user"):
            auth.record_failure(ip, "user")
        return RedirectResponse("/#/login?invite=invalid", status_code=303, headers=_PRIVATE_HEADERS)
    return RedirectResponse(f"/#/invite?t={token}", status_code=303, headers=_PRIVATE_HEADERS)


class InviteTokenBody(BaseModel):
    token: str = Field(max_length=200)


async def _invite_gate(request: Request) -> str:
    if channel.channel_of(request.scope) == "admin":
        raise HTTPException(404, auth.NOT_FOUND)
    ip = request.client.host if request.client else ""
    if auth.login_locked(ip, "user"):
        raise HTTPException(429, auth.LOCK_MESSAGE.format(m=auth.lock_minutes(ip, "user")), headers=_PRIVATE_HEADERS)
    return ip


async def _invalid_invite(ip: str):
    auth.record_failure(ip, "user")
    await auth.fail_delay(auth.extra_delay(ip, "user"))
    raise HTTPException(404, "Link mời không hợp lệ hoặc đã hết hạn", headers=_PRIVATE_HEADERS)


@router.post("/api/invites/peek")
async def peek_invite(body: InviteTokenBody, request: Request):
    ip = await _invite_gate(request)
    info = await asyncio.to_thread(people.peek, body.token)
    if info is None:
        await _invalid_invite(ip)
    return JSONResponse({"name": info["name"]}, headers=_PRIVATE_HEADERS)


@router.post("/api/invites/redeem")
async def redeem_invite(body: InviteTokenBody, request: Request):
    ip = await _invite_gate(request)
    info = await asyncio.to_thread(people.peek, body.token)
    if info is None:
        await _invalid_invite(ip)
    cur = auth.current(request)
    if cur is not None and (info["person_id"] is None or cur["owner"] != people.owner_of(info["person_id"])):
        # never replace someone else's session (login CSRF); checked BEFORE consuming a use
        raise HTTPException(409, "Trình duyệt này đang đăng nhập bằng tài khoản khác. Hãy đăng xuất hoặc mở link "
                                 "trong tab riêng tư rồi thử lại.", headers=_PRIVATE_HEADERS)
    pid = await asyncio.to_thread(people.redeem, body.token)
    if pid is None:
        await _invalid_invite(ip)
    owner = people.owner_of(pid)
    resp = JSONResponse({"ok": True, "name": info["name"]}, headers=_PRIVATE_HEADERS)
    _set_cookie(request, resp, auth.cookie_name("print"), auth.make_token("user", owner), config.SESSION_HOURS * 3600)
    return resp


@router.get("/healthz")
def healthz():
    return {"ok": True}


@protected.get("/api/me")
def me(p: dict = Depends(auth.require_user)):
    limit, used = policy.quota_for(p)
    return {"ok": True, "role": p["role"], "person": p.get("person"),
            "limits": {"daily_page_limit": limit, "pages_today": used}, "policy": policy.get(),
            "max_upload_mb": config.MAX_UPLOAD_MB,
            "office_supported": bool(config.SOFFICE), "extensions": convert.allowed_extensions(),
            "shortcut_url": db.get_setting(SHORTCUT_KEY) or None,
            "shortcut_link_url": db.get_setting(SHORTCUT_LINK_KEY) or None, "public_url": config.PUBLIC_URL,
            "telegram_bot": bool(db.get_setting(notify.TOKEN_KEY)),
            "telegram_linked": bool(p.get("person")) and db.q1("SELECT 1 FROM telegram_links WHERE person_id=?",
                                                              (p["person"]["id"],)) is not None}


# ---------------------------------------------------------------- agents / printers

def _printers(row, role: str = "admin") -> list[dict]:
    online = hub.is_online(row["id"])
    try:
        plist = json.loads(row["printers_json"])
    except ValueError:
        plist = []
    out = []
    paused = jobqueue.paused_set()
    for p in plist if isinstance(plist, list) else []:
        if not isinstance(p, dict):
            continue
        # CONTRACT-v9: generic-driver warning is for the admin who can fix it, never shown to users
        drv = ({"driver_generic": True, "driver_hint": str(p.get("driver_hint", ""))[:300]}
               if role == "admin" and p.get("driver_generic") is True else {})
        out.append({**drv, "agent_id": row["id"], "agent_name": row["name"], "online": online,
                    "id": str(p.get("id", "")), "name": p.get("name", ""), "model": p.get("model", ""),
                    "uri": p.get("uri", "") if role == "admin" else "", "state": p.get("state", "unknown"),
                    "message": p.get("message", ""), "is_brother": bool(p.get("is_brother", False)),
                    "connection": p.get("connection", "other"), "is_default": bool(p.get("is_default", False)),
                    "capabilities": agent_ws.clean_caps(p.get("capabilities")),
                    "status": printerstatus.view(row, str(p.get("id", "")), role, online),
                    "paused": (row["id"], str(p.get("id", ""))) in paused})
    return out


def agent_dict(row) -> dict:
    return {"id": row["id"], "name": row["name"], "hostname": row["hostname"], "os": row["os"],
            "version": row["version"], "online": hub.is_online(row["id"]), "last_seen": row["last_seen"],
            "created_at": row["created_at"], "printers": _printers(row), **agentupdate.info(row)}


def _public_target() -> dict:
    u = config.PUBLIC_URL
    if not u:
        return {"available": False, "url": "", "reason": "Chưa đặt PUBLIC_URL (vd: https://print.example.com) trong .env"}
    if not u.startswith("https://") and not config.ALLOW_HTTP_INSTALL:
        return {"available": False, "url": u,
                "reason": "Lệnh cài agent chạy với quyền root nên chỉ được phát qua HTTPS. Hãy dùng PUBLIC_URL=https://..., "
                          "hoặc đặt ALLOW_HTTP_INSTALL=true nếu chỉ dùng trong mạng LAN tin cậy"}
    return {"available": True, "url": u, "reason": ""}


_TS_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net$")
_URL_SAFE = re.compile(r"^[A-Za-z0-9._:/\[\]-]+$")


def _tailnet_url_problem(u: str) -> str:
    """'' if u may be baked into a (plain http) install command: only Tailscale IPs, *.ts.net or loopback."""
    try:
        p = urlparse(u)
        host = (p.hostname or "").lower()
        p.port  # noqa: B018 - raises ValueError when invalid
    except ValueError:
        return "TAILNET_URL không hợp lệ"
    if p.scheme not in ("http", "https") or not host or not _URL_SAFE.match(u) or p.query or p.fragment or p.username or p.password:
        return "TAILNET_URL phải có dạng http(s)://<máy>[:cổng]"
    a = channel._addr(host)
    ok = (a is not None and (a.is_loopback or channel.network_label(host) == "tailnet")) or \
         (a is None and (_TS_HOST.match(host) or host == "localhost"))
    if not ok:
        return "TAILNET_URL chỉ được trỏ tới IP Tailscale, tên *.ts.net hoặc localhost (http thuần chỉ an toàn trong tailnet)"
    return ""


def _tailnet_target() -> dict:
    """Hub URL inside the tailnet. Plain http is acceptable there: WireGuard encrypts and authenticates
    every peer, and the tarball is still pinned by PFH_SHA256. Never derived from request headers."""
    if config.TAILNET_URL:
        problem = _tailnet_url_problem(config.TAILNET_URL)
        if problem:
            return {"available": False, "url": "", "reason": problem}
        return {"available": True, "url": config.TAILNET_URL, "reason": ""}
    if not channel.includes_tailscale():
        return {"available": False, "url": "", "reason": "ADMIN_NETWORKS không gồm dải Tailscale"}
    ips = [ip for ip in channel.tailscale_ips() if ":" not in ip]
    if not ips:
        return {"available": False, "url": "", "reason": "Không phát hiện Tailscale trên máy chủ (cài Tailscale và chạy `tailscale up`)"}
    host = os.environ.get("HOST", "127.0.0.1")
    if host not in ("0.0.0.0", "::") and _tailnet_bind_off():
        return {"available": False, "url": "",
                "reason": "Hub không nghe trên địa chỉ Tailscale (TAILNET_BIND=off). Đặt TAILNET_URL=http://<ip-tailscale>:<cổng> nếu đã map cổng"}
    return {"available": True, "url": f"http://{ips[0]}:{config.PORT}", "reason": ""}


def _tailnet_bind_off() -> bool:
    return config.TAILNET_BIND.strip().lower() in ("off", "0", "false", "no", "none")


def install_targets() -> dict:
    return {"public": _public_target(), "tailscale": _tailnet_target()}


def install_base_url(via: str | None) -> tuple[str, bool]:
    """(url, is_tailnet) baked into agent install commands."""
    t = install_targets()
    if via is None:  # auto: public HTTPS first, then the tailnet
        via = "public" if t["public"]["available"] or not t["tailscale"]["available"] else "tailscale"
    if via not in t:
        raise HTTPException(400, "Kiểu kết nối không hợp lệ")
    if not t[via]["available"]:
        raise HTTPException(400, t[via]["reason"])
    return t[via]["url"], via == "tailscale"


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
    via: str | None = None  # "public" | "tailscale" | None (auto)


@admin_only.get("/api/agents/install-targets")
async def get_install_targets():
    return await asyncio.to_thread(install_targets)


@admin_only.get("/api/agents")
def list_agents():
    return [agent_dict(r) for r in db.q("SELECT * FROM agents ORDER BY created_at")]


@admin_only.post("/api/agents")
async def create_agent(body: AgentBody):
    name = body.name.strip()[:60]
    if not name:
        raise HTTPException(400, "Tên máy không được để trống")
    u, tailnet = await asyncio.to_thread(install_base_url, body.via)
    allow = " PFH_ALLOW_HTTP=1" if not tailnet and u.startswith("http://") else ""  # tailnet http is auto-allowed by the agent
    win_allow = "$env:PFH_ALLOW_HTTP='1'; " if allow else ""
    h = agent_tarball_sha256()
    token = secrets.token_urlsafe(32)
    agent_id = uuid.uuid4().hex[:12]
    db.x("INSERT INTO agents(id,name,token_sha256,created_at) VALUES(?,?,?,?)",
         (agent_id, name, db.sha(token), time.time()))
    audit.log("admin", "agent_create", agent_id, name)
    install = {
        "linux": f"curl -fsSL {u}/agent/install.sh | sudo{allow} PFH_SERVER={u} PFH_TOKEN={token} PFH_SHA256={h} sh",
        "docker": (f"docker run -d --name pfh-agent --restart unless-stopped -v /dev/bus/usb:/dev/bus/usb "
                   f"--device-cgroup-rule='c 189:* rmw' -e PFH_SERVER={u} -e PFH_TOKEN={token} pfh-agent"),
        "windows": (f"{win_allow}$env:PFH_SERVER='{u}'; $env:PFH_TOKEN='{token}'; $env:PFH_SHA256='{h}'; "
                    f"irm {u}/agent/install.ps1 | iex"),
    }
    return {"agent": agent_dict(db.agent_by_id(agent_id)), "token": token, "install": install,
            "via": "tailscale" if tailnet else "public", "server_url": u}


# ---------------------------------------------------------------- pairing (docs/CONTRACT-v3.md s.8)

class PairBody(BaseModel):
    hostname: str = ""
    os: str = ""
    version: str = ""


class LookupBody(BaseModel):
    code: str


class ApproveBody(BaseModel):
    pair_id: str
    code: str
    name: str | None = None
    replace_agent_id: str | None = None


@router.post("/api/agent/pair")
async def agent_pair(body: PairBody, request: Request):
    admin = channel.channel_of(request.scope) == "admin"
    if not admin and pairing.window_until() is None:
        raise HTTPException(403, "Chủ máy chưa mở ghép nối. Vào trang quản trị → Thiết bị → Thêm máy rồi chạy lại.")
    ip = request.client.host if request.client else ""
    try:
        res = pairing.create(body.hostname.strip()[:100], body.os.strip()[:20], body.version.strip()[:40], ip, admin=admin)
    except pairing.LimitError:
        raise HTTPException(429, "Quá nhiều yêu cầu ghép nối, thử lại sau")
    host = re.sub(r"[^A-Za-z0-9._-]", "", body.hostname)[:40] or "không rõ"
    host_os = re.sub(r"[^A-Za-z0-9._-]", "", body.os)[:20] or "?"
    notify.emit("pairing", res["pair_id"], f"Print Far Home: máy \"{host}\" ({host_os}) xin ghép nối, "
                                          "vào trang quản trị để duyệt.", "/#/devices")
    return res


@router.get("/api/agent/pair/{pair_id}")
async def agent_pair_poll(pair_id: str, request: Request, wait: float = pairing.LONG_POLL):
    h = request.headers.get("authorization", "")
    secret = h[7:].strip() if h.lower().startswith("bearer ") else ""
    res = await pairing.poll(pair_id, secret, min(max(wait, 0.0), pairing.LONG_POLL))
    if res is None:
        raise HTTPException(410, "Yêu cầu ghép nối đã bị từ chối hoặc hết hạn")
    return res


@admin_only.get("/api/agents/pairing")
def list_pairing():
    return {"open_until": pairing.window_until(), "requests": pairing.list_pending()}


@admin_only.post("/api/agents/pairing/open")
def open_pairing():
    return {"open_until": pairing.open_window()}


@admin_only.post("/api/agents/pairing/close")
def close_pairing():
    pairing.close_window()
    return {"open_until": None}


_BAD_CODE = "Mã không đúng hoặc đã hết hạn"


@admin_only.post("/api/agents/pair/lookup")
def lookup_pairing(body: LookupBody):
    r = pairing.find_by_code(body.code)
    if not r:
        raise HTTPException(404, _BAD_CODE)
    out = {k: r[k] for k in ("pair_id", "hostname", "os", "version", "ip", "created_at", "expires_at")}
    out["network"] = channel.network_label(r["ip"])
    if out["network"] == "tailnet" and not r.get("via_admin"):
        out["network"] = "cgnat"  # 100.64/10 but not received on this host's real Tailscale address
    ex = db.q1("SELECT id, name FROM agents WHERE lower(hostname)=lower(?) AND hostname!='' ORDER BY last_seen DESC LIMIT 1",
               (r["hostname"],))
    out["existing_agent"] = {"id": ex["id"], "name": ex["name"]} if ex else None
    return out


@admin_only.post("/api/agents/pair/approve")
async def approve_pairing(body: ApproveBody):
    r = pairing.find_by_code(body.code)
    if not r or r["pair_id"] != body.pair_id:
        raise HTTPException(404, _BAD_CODE)
    token = secrets.token_urlsafe(32)
    if body.replace_agent_id == "local":
        raise HTTPException(400, "Không thể thay thế máy chủ cục bộ")
    if body.replace_agent_id:
        old = db.agent_by_id(body.replace_agent_id)
        if not old:
            raise HTTPException(404, "Không tìm thấy máy cần thay thế")
        agent_id = old["id"]
        # agent row first, THEN wake the poller (so the token it receives already works)
        db.x("UPDATE agents SET token_sha256=?, hostname=?, os=?, version=? WHERE id=?",
             (db.sha(token), r["hostname"], r["os"], r["version"], agent_id))
        if not pairing.approve(r["pair_id"], agent_id, token):
            db.x("UPDATE agents SET token_sha256=?, hostname=?, os=?, version=? WHERE id=?",
                 (old["token_sha256"], old["hostname"], old["os"], old["version"], agent_id))
            raise HTTPException(404, _BAD_CODE)
        await hub.kick(agent_id)  # drop the connection that used the old token
        audit.log("admin", "agent_pair_approve", agent_id, f"thay thế {old['name']}")
        return {"agent": agent_dict(db.agent_by_id(agent_id))}
    name = (body.name or "").strip()[:60] or r["hostname"].strip()[:60] or "Máy in mới"
    agent_id = uuid.uuid4().hex[:12]
    db.x("INSERT INTO agents(id,name,token_sha256,hostname,os,version,created_at) VALUES(?,?,?,?,?,?,?)",
         (agent_id, name, db.sha(token), r["hostname"], r["os"], r["version"], time.time()))
    if not pairing.approve(r["pair_id"], agent_id, token):
        db.x("DELETE FROM agents WHERE id=?", (agent_id,))
        raise HTTPException(404, _BAD_CODE)
    audit.log("admin", "agent_pair_approve", agent_id, name)
    return {"agent": agent_dict(db.agent_by_id(agent_id))}


@admin_only.delete("/api/agents/pairing/{pair_id}")
def reject_pairing(pair_id: str):
    pairing.reject(pair_id)
    audit.log("admin", "agent_pair_reject", pair_id)
    return {"ok": True}


@admin_only.get("/api/agents/pair-command")
async def pair_command(via: str | None = None):
    u, tailnet = await asyncio.to_thread(install_base_url, via or None)
    allow = " PFH_ALLOW_HTTP=1" if not tailnet and u.startswith("http://") else ""  # tailnet http is auto-allowed by the agent
    win_allow = "$env:PFH_ALLOW_HTTP='1'; " if allow else ""
    h = agent_tarball_sha256()
    open_until = pairing.open_window()
    return {"via": "tailscale" if tailnet else "public", "server_url": u, "open_until": open_until,
            "install": {"linux": f"curl -fsSL {u}/agent/install.sh | sudo{allow} PFH_SERVER={u} PFH_SHA256={h} sh",
                        "windows": f"{win_allow}$env:PFH_SERVER='{u}'; $env:PFH_SHA256='{h}'; irm {u}/agent/install.ps1 | iex"},
            "repair": {"linux": "sudo pfh-agent pair",
                       "macos": "~/.pfh-agent/venv/bin/pfh-agent pair",
                       "windows": r'& "$env:LOCALAPPDATA\pfh-agent\Scripts\pfh-agent.exe" pair'}}


@admin_only.delete("/api/agents/{agent_id}")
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
    jobqueue.forget_agent(agent_id)
    audit.log("admin", "agent_delete", agent_id)
    return {"ok": True}


@admin_only.post("/api/agents/{agent_id}/diagnose")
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


LOGS_MIN_AGENT = (1, 2, 2)


@admin_only.get("/api/agents/{agent_id}/logs")
async def agent_logs(agent_id: str, lines: int = 300):
    a = db.agent_by_id(agent_id)
    if not a:
        raise HTTPException(404, "Không tìm thấy máy")
    ver = agentupdate.parse_version(a["version"] or "")
    if not ver or ver < LOGS_MIN_AGENT:  # unknown / unparseable version = too old
        raise HTTPException(409, "Agent cũ chưa hỗ trợ xem nhật ký, đợi tự cập nhật")
    try:
        return await hub.fetch_logs(agent_id, max(50, min(1000, lines)))
    except KeyError:
        raise HTTPException(409, "Máy tính đang offline")
    except TimeoutError:
        raise HTTPException(504, "Máy tính không phản hồi, thử lại sau")


@protected.get("/api/printers")
def list_printers(p: dict = Depends(auth.require_user)):
    out = []
    for r in db.q("SELECT * FROM agents ORDER BY created_at"):
        out.extend(_printers(r, p["role"]))
    return out


# ---------------------------------------------------------------- uploads

SOURCE_TYPES = {".pdf": "pdf", ".txt": "text"}


def _source_type(ext: str) -> str:
    if ext in convert.IMAGE_EXT:
        return "image"
    return SOURCE_TYPES.get(ext, "office")


def _upload_row(upload_id: str, p: dict):
    r = db.q1("SELECT * FROM uploads WHERE id=?", (upload_id,))
    if r and p["role"] != "admin" and r["owner"] != p["owner"]:
        r = None  # other users' uploads do not exist for you
    if not r or r["expires_at"] < time.time() or not Path(r["file_path"]).is_file():
        raise HTTPException(404, "Không tìm thấy file đã tải lên (có thể đã hết hạn), hãy tải lại")
    return r


def _check_ext(ext: str) -> None:
    if ext in archivework.EXEC_EXTS:
        raise HTTPException(422, archivework.MSG_EXEC)
    if ext not in convert.allowed_extensions():
        if ext in convert.OFFICE_EXT:
            raise HTTPException(400, "Server chưa cài LibreOffice nên không in được file này. Hãy xuất PDF trước.")
        raise HTTPException(400, f"Không hỗ trợ định dạng {ext or '(không có đuôi)'}")


async def ingest_upload(filename: str | None, owner: str, save, spp: bool = False, sniff: bool = False,
                        allow_archive: bool = True, source: str = "upload") -> dict:
    """Shared upload pipeline: `save(dest) -> size` stores the raw bytes, then quota, convert, inspect, DB row.
    sniff=True: when the extension is unusable, infer it from the file's magic bytes."""
    filename = convert.safe_name(filename)
    ext = Path(filename).suffix.lower()
    if not sniff:
        _check_ext(ext)
    elif ext in archivework.EXEC_EXTS:  # sniffing must never launder a runnable name
        raise HTTPException(422, archivework.MSG_EXEC)
    upload_id = uuid.uuid4().hex[:16]
    part = config.TMP_DIR / f"{upload_id}.part"
    tmp = part
    out = uploads.pdf_path(upload_id)
    try:
        in_size = await save(part)
        with part.open("rb") as f:
            if archivework.is_exec_head(f.read(16)):  # MZ/ELF/Mach-O/#!/.lnk, whatever the name says
                audit.log(owner, "exec_block", filename)
                raise HTTPException(422, archivework.MSG_EXEC)
        await avscan.scan(part, filename, source, owner)  # BEFORE sniffing, conversion or extraction
        if ext not in convert.allowed_extensions():
            guess = await asyncio.to_thread(linkimport.sniff_ext, part) if sniff else None
            if guess:
                filename, ext = convert.safe_name((Path(filename).stem or "file") + guess), guess
            _check_ext(ext)
        tmp = config.TMP_DIR / f"{upload_id}{ext}"
        part.rename(tmp)
        if ext in convert.ARCHIVE_EXT:
            if not allow_archive:
                raise HTTPException(400, "File nén lồng nhau không được giải nén")
            return await _ingest_archive(tmp, filename, owner, spp)
        uploads.make_room(in_size)  # enforce the cap before spending CPU on conversion
        office = None
        if ext in convert.OFFICE_EXT:
            office = await officeprep.ingest(tmp, ext, out, upload_id, spp)
        else:
            await convert.to_pdf(tmp, ext, out, spp)
        pages, orient = await convert.run_pdf(pdfwork.w_sanitize, str(out))  # strips active content, then inspects
        uploads.make_room(out.stat().st_size)  # real size of the converted PDF
    except BaseException:
        uploads.remove_upload_files(upload_id)
        raise
    finally:
        tmp.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
    now = time.time()
    db.x("INSERT INTO uploads(id,filename,size,source_type,pages,orientation,created_at,expires_at,file_path,owner,office) "
         "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
         (upload_id, filename, out.stat().st_size, _source_type(ext), pages, orient, now,
          now + config.UPLOAD_TTL, str(out), owner, json.dumps(office, ensure_ascii=False) if office else ""))
    return db.upload_dict(db.q1("SELECT * FROM uploads WHERE id=?", (upload_id,)))


ARCHIVE_MEMBERS_PER_MIN = 60


async def _ingest_archive(src: Path, filename: str, owner: str, spp: bool) -> dict:
    """Unpack a ZIP/RAR/7z in the sandboxed worker and push every printable member through the normal upload pipeline.
    Returns the first upload; `archive` on it says how many were added and what was skipped (+ the other uploads)."""
    work = config.TMP_DIR / f"{uuid.uuid4().hex[:16]}.ar"
    work.mkdir(parents=True)
    try:
        allowed = [e for e in convert.allowed_extensions() if e not in convert.ARCHIVE_EXT]
        res = await archives.extract_async(src, work, allowed, owner)
        skipped = list(res["skipped"])
        ups: list[dict] = []
        for f in res["files"]:
            fp = Path(f["path"])
            if not devicetokens.rate_ok("upload:" + _rate_key(owner), ARCHIVE_MEMBERS_PER_MIN):  # each member counts as an upload
                skipped.append({"name": f["name"], "reason": "gửi quá nhanh, thử lại sau ít phút"})
                continue

            async def save(dest: Path, fp=fp, size=f["size"]) -> int:
                fp.replace(dest)
                return size
            try:
                ups.append(await ingest_upload(f["name"], owner, save, spp, allow_archive=False, source="archive"))
            except HTTPException as e:
                if e.status_code in (422, 503):  # infected / runnable / cannot scan: block the whole archive
                    for u in ups:
                        uploads.remove_upload_files(u["id"])
                        db.x("DELETE FROM uploads WHERE id=?", (u["id"],))
                    raise
                skipped.append({"name": f["name"], "reason": str(e.detail)})
            except Exception as e:  # noqa: BLE001 - one broken member must not lose the others
                log.warning("archive member %r failed: %s: %s", f["name"], type(e).__name__, e)
                skipped.append({"name": f["name"], "reason": "không xử lý được"})
        if not ups:
            names = ", ".join(dict.fromkeys(x["name"] for x in skipped[:4])) or "không có file nào"
            raise HTTPException(400, f"Trong file nén không có file nào in được ({names}). In được: PDF, ảnh, Word, Excel, PowerPoint.")
        first = ups[0]
        first["archive"] = {"name": filename, "added": len(ups), "skipped": skipped[:50], "skipped_total": len(skipped), "uploads": ups[1:]}
        return first
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _file_saver(file: UploadFile):
    async def save(dest: Path) -> int:
        return await convert.save_upload(file, dest)
    return save


def _rate_key(owner: str) -> str:
    """Named people and the admin have their own bucket; every guest (cookie session or guest token) shares one."""
    return owner if owner == auth.ADMIN_OWNER or owner.startswith("p:") else "guest"


def _rate_limit(owner: str) -> None:
    if not devicetokens.rate_ok(_rate_key(owner)):
        raise HTTPException(429, "Bạn nhập link/chia sẻ quá nhanh (tối đa 10 lần mỗi phút), thử lại sau ít phút")


_import_sem: "dict[object, asyncio.Semaphore]" = {}
IMPORT_CONCURRENCY = 3
IMPORT_GLOBAL_PER_MIN = 30


def _import_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    for k in [k for k in _import_sem if k.is_closed()]:
        del _import_sem[k]
    return _import_sem.setdefault(loop, asyncio.Semaphore(IMPORT_CONCURRENCY))


async def import_from_url(url: str, owner: str, source: str = "link") -> dict:
    """Download a share link (SSRF-safe) and push it through the normal upload pipeline."""
    url = url.strip()
    linkimport.check_url(url)
    if not devicetokens.rate_ok("global-import", IMPORT_GLOBAL_PER_MIN):
        raise HTTPException(429, "Máy chủ đang nhận quá nhiều link, thử lại sau ít phút")
    raw = config.TMP_DIR / f"{uuid.uuid4().hex[:16]}.dl"
    try:
        async with _import_semaphore():
            info = await linkimport.fetch(url, raw)

        async def save(dest: Path) -> int:
            raw.replace(dest)
            return info.size
        return await ingest_upload(info.filename, owner, save, source=source)
    finally:
        raw.unlink(missing_ok=True)


@protected.post("/api/uploads")
async def create_upload(file: UploadFile = File(...), single_page_sheets: str = Form("false"),
                        paper_hint: str = Form(""), p: dict = Depends(auth.require_user)):
    spp = single_page_sheets.strip().lower() in ("true", "1", "yes", "on")
    return {"upload": await ingest_upload(file.filename, p["owner"], _file_saver(file), spp)}


class UrlBody(BaseModel):
    url: str = Field(max_length=linkimport.MAX_URL_LEN)


@protected.post("/api/uploads/url")
async def create_upload_from_url(body: UrlBody, p: dict = Depends(auth.require_user)):
    _rate_limit(p["owner"])
    return {"upload": await import_from_url(body.url, p["owner"])}


# ---------------------------------------------------------------- personal tokens, share API, handoff (CONTRACT-v4 s.2)

class TokenBody(BaseModel):
    label: str


@protected.get("/api/me/tokens")
def my_tokens(p: dict = Depends(auth.require_user)):
    return devicetokens.list_group(p["role"], p["owner"])


@protected.post("/api/me/tokens")
def create_my_token(body: TokenBody, p: dict = Depends(auth.require_user)):
    if p["owner"].startswith("tok:"):
        raise HTTPException(403, "Mã cá nhân của khách không được tạo thêm mã khác")
    label = body.label.strip()
    if not 1 <= len(label) <= 40:
        raise HTTPException(400, "Tên mã phải dài từ 1 đến 40 ký tự")
    if devicetokens.count_group(p["role"], p["owner"]) >= devicetokens.MAX_PER_GROUP:
        raise HTTPException(400, f"Tối đa {devicetokens.MAX_PER_GROUP} mã cá nhân, hãy thu hồi bớt mã cũ")
    if not devicetokens.rate_ok("tokens:" + p["owner"]):
        raise HTTPException(429, "Thao tác quá nhanh, thử lại sau ít phút")
    tid, token = devicetokens.create(p["role"], p["owner"], label)
    if p["role"] == "admin":  # user/guest token churn is not audited (keeps the log small)
        audit.log("admin", "token_create", tid, label)
    return {"id": tid, "label": label, "token": token}


@protected.delete("/api/me/tokens/{token_id}")
def delete_my_token(token_id: str, p: dict = Depends(auth.require_user)):
    if not devicetokens.rate_ok("tokens-del:" + p["owner"]):
        raise HTTPException(429, "Thao tác quá nhanh, thử lại sau ít phút")
    if not devicetokens.delete(token_id, p["role"], p["owner"]):
        raise HTTPException(404, "Không tìm thấy mã")
    if p["role"] == "admin":
        audit.log("admin", "token_revoke", token_id)
    return {"ok": True}


@admin_only.get("/api/settings/tokens")
def all_tokens():
    return devicetokens.list_all()


@admin_only.delete("/api/settings/tokens/{token_id}")
def delete_any_token(token_id: str):
    if not devicetokens.delete(token_id):
        raise HTTPException(404, "Không tìm thấy mã")
    audit.log("admin", "token_revoke", token_id, "admin")
    return {"ok": True}


def share_principal(request: Request) -> dict:
    ch = channel.channel_of(request.scope)
    t = devicetokens.lookup(auth.bearer(request.headers), auth.role_for(ch), touch=True)
    if not t:
        raise HTTPException(401, "Mã cá nhân không hợp lệ hoặc đã bị thu hồi")
    return t


_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+", re.I)


@router.post("/api/share")
async def share(request: Request, file: UploadFile | None = File(None), url: str = Form(""), text: str = Form(""),
                t: dict = Depends(share_principal)):
    owner = t["owner"]
    link = url.strip()
    if not (file is not None and file.filename) and not link:
        m = _URL_IN_TEXT.search(text)
        link = m.group(0).rstrip(".,;:!?)]}") if m else ""
        if not link:
            raise HTTPException(400, "Không có file hoặc link nào để in")
    _rate_limit(owner)
    if file is not None and file.filename:
        upload = await ingest_upload(file.filename, owner, _file_saver(file), sniff=True, source="share")
    else:
        upload = await import_from_url(link, owner, source="share")
    ids = [upload["id"]] + [u["id"] for u in (upload.get("archive") or {}).get("uploads", [])]
    h = devicetokens.new_handoff(owner, t["role"], ",".join(ids), creator=t.get("created_by", ""))  # all unpacked files
    base = str(request.base_url).rstrip("/") if t["role"] == "admin" else (config.PUBLIC_URL or str(request.base_url).rstrip("/"))
    return {"upload": upload, "open_url": f"{base}/s/{h}"}


@router.get("/s/{handoff}", include_in_schema=False)
def handoff_landing(handoff: str, request: Request):
    ch = channel.channel_of(request.scope)
    role = auth.role_for(ch)
    h = devicetokens.take_handoff(handoff, role)
    named = bool(h) and h["owner"].startswith("p:")  # named people do not depend on the share password
    if not h or (role == "user" and not named and not auth.share_enabled()):
        resp = RedirectResponse("/#/print?share_error=expired", status_code=303)
    elif _other_session(request, h["owner"], h.get("creator", "")):  # identity not switched, upload not attached
        devicetokens.put_back(handoff, h)  # still usable after signing out / in a private tab, until it expires
        resp = RedirectResponse("/#/print?switch=blocked", status_code=303)
    else:
        resp = RedirectResponse(f"/#/print?upload={h['upload_id']}", status_code=303)
        if role == "user" and not named:
            _set_cookie(request, resp, auth.CLIENT_COOKIE, auth.new_client_id(), 365 * 24 * 3600)
        _set_cookie(request, resp, auth.cookie_name(ch), auth.make_token(role, h["owner"]), config.SESSION_HOURS * 3600)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@protected.get("/api/uploads/{upload_id}")
def get_upload(upload_id: str, p: dict = Depends(auth.require_user)):
    return {"upload": db.upload_dict(_upload_row(upload_id, p))}


@protected.get("/api/uploads/{upload_id}/pdf")
def get_upload_pdf(upload_id: str, p: dict = Depends(auth.require_user)):
    r = _upload_row(upload_id, p)
    return FileResponse(r["file_path"], media_type="application/pdf", content_disposition_type="inline",
                        filename=Path(r["filename"]).stem + ".pdf")


@protected.get("/api/uploads/{upload_id}/pages/{n}.png")
async def get_upload_page(upload_id: str, n: int, w: int = 320, p: dict = Depends(auth.require_user)):
    r = _upload_row(upload_id, p)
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


class OfficeBody(BaseModel):
    sheets: list[str] | None = Field(default=None, max_length=64)
    scaling: str = Field(default="fit_width", max_length=16)


@protected.post("/api/uploads/{upload_id}/office")
async def set_upload_office(upload_id: str, body: OfficeBody, p: dict = Depends(auth.require_user)):
    """Re-render a spreadsheet upload with another sheet selection / scaling (derived PDFs cached per option set)."""
    r = _upload_row(upload_id, p)
    meta = db.upload_dict(r)["office"]
    if not meta or meta.get("kind") != "spreadsheet" or not meta.get("sheets") or not officeprep.src_path(upload_id).is_file():
        raise HTTPException(400, "File này không có tuỳ chọn sheet")
    names = [s["name"] for s in meta["sheets"]]
    selected = [n for n in names if n in (body.sheets if body.sheets is not None else meta["selected"])]
    if not selected or (body.sheets is not None and len(set(body.sheets)) != len(selected)):
        raise HTTPException(400, "Chọn ít nhất một sheet hợp lệ để in")
    if body.scaling not in officeprep.SCALINGS:
        raise HTTPException(400, "Kiểu co giãn không hợp lệ")
    if not officeprep.derived_path(upload_id, officeprep.options_hash(selected, body.scaling)).is_file() \
            and not devicetokens.rate_ok("office:" + str(p["owner"]), 6):
        raise HTTPException(429, "Bạn đổi tuỳ chọn quá nhanh, hãy thử lại sau một phút")
    with uploads.in_use(upload_id):
        uploads.make_room(r["size"] + 1024 * 1024, protect=upload_id)
        dest = await officeprep.rerender(upload_id, selected, body.scaling)
        try:
            pages, orient = await convert.run_pdf(pdfwork.w_sanitize, str(dest))
        except HTTPException:
            dest.unlink(missing_ok=True)
            raise
        main_pdf = uploads.pdf_path(upload_id)
        shutil.copyfile(dest, main_pdf)
        for f in config.UPLOADS_DIR.glob(f"{upload_id}-p*-w*.png"):
            f.unlink(missing_ok=True)
        meta.update(selected=selected, scaling=body.scaling)
        db.x("UPDATE uploads SET pages=?, orientation=?, size=?, office=? WHERE id=?",
             (pages, orient, main_pdf.stat().st_size, json.dumps(meta, ensure_ascii=False), upload_id))
    return {"upload": db.upload_dict(db.q1("SELECT * FROM uploads WHERE id=?", (upload_id,)))}


@protected.delete("/api/uploads/{upload_id}")
def delete_upload(upload_id: str, p: dict = Depends(auth.require_user)):
    r = db.q1("SELECT owner FROM uploads WHERE id=?", (upload_id,))
    if not r or (p["role"] != "admin" and r["owner"] != p["owner"]):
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
                job_id: str | None = None, file_path: str | None = None, pages: int = 1,
                owner: str = auth.ADMIN_OWNER, status: str = "queued", pages_estimate: int | None = None) -> str:
    job_id = job_id or uuid.uuid4().hex[:16]
    now = time.time()
    db.x("INSERT INTO jobs(id,kind,filename,size,agent_id,agent_name,printer_id,options_json,status,message,"
         "created_at,updated_at,file_path,pages,owner,person_name,pages_estimate) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (job_id, kind, filename, size, agent["id"], agent["name"], printer_id, json.dumps(opts),
          status, "", now, now, file_path, pages, owner, people.label_for(owner),
          pages if pages_estimate is None else pages_estimate))
    return job_id


def _job(r, p: dict) -> dict:
    return {**db.job_dict(r), "mine": r["owner"] == p["owner"], **jobqueue.annotate(r, p)}


class TestBody(BaseModel):
    agent_id: str
    printer_id: str


@admin_only.post("/api/printers/test")
async def test_print(body: TestBody):
    agent = db.agent_by_id(body.agent_id)
    if not agent:
        raise HTTPException(404, "Không tìm thấy máy")
    jid = _create_job("test", "Trang in thử", 0, agent, body.printer_id, dict(DEFAULT_OPTS))
    await hub.dispatch(jid)
    return {"job": _job(db.q1("SELECT * FROM jobs WHERE id=?", (jid,)), {"owner": auth.ADMIN_OWNER})}


class JobBody(BaseModel):
    upload_id: str
    agent_id: str
    printer_id: str
    options: dict | None = None


@protected.post("/api/jobs")
async def create_job(body: JobBody, p: dict = Depends(auth.require_user)):
    agent = db.agent_by_id(body.agent_id)
    if not agent:
        raise HTTPException(404, "Không tìm thấy máy")
    if not body.printer_id.strip():
        raise HTTPException(400, "Chưa chọn máy in")
    up = _upload_row(body.upload_id, p)
    opts = normalize_options(body.options)
    pol = policy.get() if p["role"] != "admin" else None  # admin is never limited
    if pol:
        policy.apply_early(pol, opts, body.options)
        est = policy.estimate_pages(up["pages"], opts)
        if pol["max_pages_per_job"] and est > pol["max_pages_per_job"]:
            raise HTTPException(400, f"Job này khoảng {est} trang, vượt giới hạn {pol['max_pages_per_job']} trang mỗi lần in")
    check_capabilities(_printer_caps(agent, body.printer_id), opts)

    job_id = uuid.uuid4().hex[:16]
    out = config.JOBS_DIR / f"{job_id}.pdf"
    try:
        with uploads.in_use(body.upload_id):
            pages = await convert.run_pdf(pdfwork.w_build, up["file_path"], str(out), opts)
        est = pages * opts["copies"]
        status = "queued"
        if pol:  # no await between this quota check and the INSERT below: concurrent jobs cannot both slip under the limit
            policy.check_quota(p, est)
            if pol["approval_over_pages"] and est > pol["approval_over_pages"]:
                status = db.PENDING
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    _create_job("file", up["filename"], out.stat().st_size, agent, body.printer_id, opts, job_id, str(out), pages, p["owner"],
                status, est)
    if status == db.PENDING:
        who = people.label_for(p["owner"])
        notify.emit("pending_approval", job_id, f"Print Far Home: {who} muốn in {notify.safe_name(up['filename'])} ({est} trang), "
                                                  "cần bạn duyệt.", "/#/jobs")
    else:
        await hub.dispatch(job_id)
    return {"job": _job(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)), p)}


@protected.get("/api/jobs")
def list_jobs(limit: int = 50, status: str | None = None, p: dict = Depends(auth.require_user)):
    limit = max(1, min(limit, 500))
    where, args = [], []
    if p["role"] != "admin":
        where.append("owner=?")  # users only ever see their own jobs, whatever the filter
        args.append(p["owner"])
    if status:
        where.append("status=?")
        args.append(status)
    rows = db.q(f"SELECT * FROM jobs {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY created_at DESC LIMIT ?",
                (*args, limit))
    return [_job(r, p) for r in rows]


@admin_only.post("/api/jobs/{job_id}/approve")
async def approve_job(job_id: str):
    if not db.q1("SELECT 1 FROM jobs WHERE id=?", (job_id,)):
        raise HTTPException(404, "Không tìm thấy tác vụ")
    if not hub.set_status(job_id, "queued", ""):
        raise HTTPException(409, "Tác vụ không còn chờ duyệt")
    audit.log("admin", "job_approve", job_id)
    await hub.dispatch(job_id)
    return {"job": _job(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)), {"owner": auth.ADMIN_OWNER})}


class RejectBody(BaseModel):
    reason: str = Field("", max_length=200)


@admin_only.post("/api/jobs/{job_id}/reject")
def reject_job(job_id: str, body: RejectBody | None = None):
    if not db.q1("SELECT 1 FROM jobs WHERE id=?", (job_id,)):
        raise HTTPException(404, "Không tìm thấy tác vụ")
    if not hub.reject(job_id, (body.reason if body else "").strip()):
        raise HTTPException(409, "Tác vụ không còn chờ duyệt")
    audit.log("admin", "job_reject", job_id, (body.reason if body else "").strip()[:100])
    return {"job": _job(db.q1("SELECT * FROM jobs WHERE id=?", (job_id,)), {"owner": auth.ADMIN_OWNER})}


@protected.delete("/api/jobs/{job_id}")
async def cancel_job(job_id: str, p: dict = Depends(auth.require_user)):
    r = db.q1("SELECT owner FROM jobs WHERE id=?", (job_id,))
    if not r or (p["role"] != "admin" and r["owner"] != p["owner"]):
        raise HTTPException(404, "Không tìm thấy tác vụ")
    await hub.cancel_job(job_id)
    return {"ok": True}


# ---------------------------------------------------------------- settings (admin only)

class ShareBody(BaseModel):
    password: str


@admin_only.get("/api/settings")
async def get_settings():
    info = await asyncio.to_thread(channel.tailscale_info) if channel.includes_tailscale() else \
        {"ips": [], "dns_name": None}
    return {"share_enabled": auth.share_enabled(), "public_url": config.PUBLIC_URL,
            "admin_port": config.ADMIN_PORT,
            "admin_networks": [str(n) for n in channel.networks()],
            "tailscale": {"detected": bool(info["ips"]), "ips": info["ips"], "dns_name": info["dns_name"]},
            "admin_urls": channel.admin_urls(info), "user_sessions": auth.user_session_count()}


@admin_only.put("/api/settings/share-password")
async def put_share_password(body: ShareBody):
    pw = body.password
    if not auth.SHARE_MIN <= len(pw) <= auth.SHARE_MAX:
        raise HTTPException(400, f"Mật khẩu chia sẻ phải dài từ {auth.SHARE_MIN} đến {auth.SHARE_MAX} ký tự")
    if auth.check_password(pw):
        raise HTTPException(400, "Mật khẩu chia sẻ phải khác mật khẩu quản trị")
    await asyncio.to_thread(auth.set_share, pw)
    audit.log("admin", "share_password_set")
    return {"ok": True}


@admin_only.delete("/api/settings/share-password")
def delete_share_password():
    auth.clear_share()
    audit.log("admin", "share_password_clear")
    return {"ok": True}


@admin_only.post("/api/settings/revoke-users")
def revoke_users():
    n = auth.revoke_users(include_people=True)
    audit.log("admin", "users_revoke", "", f"{n} phiên")
    return {"ok": True, "revoked": n}


class ShortcutBody(BaseModel):
    url: str = Field(max_length=500)


def _put_shortcut(key: str, url: str, audit_action: str) -> dict:
    u = url.strip()
    if not u:
        db.del_setting(key)
        audit.log("admin", f"{audit_action}_clear")
        return {"ok": True, key: None}
    if not SHORTCUT_RE.match(u):
        raise HTTPException(400, "Link phím tắt phải có dạng https://www.icloud.com/shortcuts/<mã>")
    db.set_setting(key, u)
    audit.log("admin", f"{audit_action}_set")
    return {"ok": True, key: u}


@admin_only.put("/api/settings/shortcut-url")
def put_shortcut_url(body: ShortcutBody):
    return _put_shortcut(SHORTCUT_KEY, body.url, "shortcut_url")


@admin_only.put("/api/settings/shortcut-link-url")
def put_shortcut_link_url(body: ShortcutBody):
    return _put_shortcut(SHORTCUT_LINK_KEY, body.url, "shortcut_link_url")


# ---------------------------------------------------------------- people, invites, policy, dashboard, telegram (CONTRACT-v5)

class PersonBody(BaseModel):
    name: str = Field(max_length=100)


class PersonPatch(BaseModel):
    name: str | None = Field(None, max_length=100)
    disabled: bool | None = None
    daily_page_limit: int | None = Field(None, ge=0, le=100000)


def _person_name(v: str) -> str:
    v = v.strip()
    if not 1 <= len(v) <= 40:
        raise HTTPException(400, "Tên phải dài từ 1 đến 40 ký tự")
    return v


def _person_or_404(pid: str):
    r = people.get(pid)
    if not r:
        raise HTTPException(404, "Không tìm thấy người dùng")
    return r


@admin_only.get("/api/people")
def list_people():
    return people.listing()


@admin_only.post("/api/people")
def create_person(body: PersonBody):
    out = people.create(_person_name(body.name))
    audit.log("admin", "person_create", out["id"], out["name"])
    return out


@admin_only.patch("/api/people/{pid}")
def patch_person(pid: str, body: PersonPatch):
    _person_or_404(pid)
    sent = body.model_fields_set
    if "name" in sent and body.name is not None:
        name = _person_name(body.name)
        db.x("UPDATE people SET name=? WHERE id=?", (name, pid))
        db.x("UPDATE jobs SET person_name=? WHERE owner=?", (name, people.owner_of(pid)))
    if "disabled" in sent and body.disabled is not None:
        db.x("UPDATE people SET disabled=? WHERE id=?", (int(body.disabled), pid))
        if body.disabled:
            db.x("DELETE FROM push_subs WHERE owner=?", (people.owner_of(pid),))
            db.x("DELETE FROM passkeys WHERE identity=?", (people.owner_of(pid),))
    if "daily_page_limit" in sent:
        db.x("UPDATE people SET daily_page_limit=? WHERE id=?", (body.daily_page_limit, pid))
    audit.log("admin", "person_update", pid, ", ".join(sorted(k for k in sent if k in ("name", "disabled", "daily_page_limit"))))
    return people.person_dict(people.get(pid))


@admin_only.delete("/api/people/{pid}")
def delete_person(pid: str):
    if not people.delete(pid):
        raise HTTPException(404, "Không tìm thấy người dùng")
    audit.log("admin", "person_delete", pid)
    return {"ok": True}


@admin_only.post("/api/people/{pid}/sessions/revoke")
def revoke_person_sessions(pid: str):
    _person_or_404(pid)
    people.revoke_access(pid)
    audit.log("admin", "person_sessions_revoke", pid)
    return {"ok": True}


class InviteBody(BaseModel):
    name: str = Field(max_length=100)
    person_id: str | None = None
    max_uses: int = Field(1, ge=1, le=50)
    expires_hours: int = Field(72, ge=1, le=720)


@admin_only.post("/api/invites")
def create_invite(body: InviteBody, request: Request):
    name = _person_name(body.name)
    if body.person_id:
        _person_or_404(body.person_id)
    inv, token = people.create_invite(name, body.person_id, body.max_uses, body.expires_hours)
    audit.log("admin", "invite_create", inv["id"], name)
    base = config.PUBLIC_URL or str(request.base_url).rstrip("/")
    return {"invite": inv, "url": f"{base}/i/{token}"}


@admin_only.get("/api/invites")
def list_invites():
    return [people.invite_dict(r) for r in db.q("SELECT * FROM invites WHERE revoked=0 ORDER BY created_at DESC")]


@admin_only.delete("/api/invites/{iid}")
def revoke_invite(iid: str):
    if not db.x("UPDATE invites SET revoked=1 WHERE id=?", (iid,)):
        raise HTTPException(404, "Không tìm thấy link mời")
    audit.log("admin", "invite_revoke", iid)
    return {"ok": True}


@admin_only.get("/api/settings/policy")
def get_policy():
    return policy.get()


@admin_only.put("/api/settings/policy")
def put_policy(body: policy.Policy):
    out = policy.put(body)
    audit.log("admin", "policy_update", "", json.dumps(out, ensure_ascii=False)[:280])
    return out


@admin_only.get("/api/dashboard")
async def dashboard(month: str | None = None):
    try:
        return await asyncio.to_thread(monitor.dashboard, None, month)
    except jobqueue.QueueError as e:
        raise HTTPException(e.code, e.msg)


@admin_only.get("/api/settings/antivirus")
async def antivirus_status():
    return await asyncio.to_thread(avscan.status)


class TelegramBody(BaseModel):
    bot_token: str | None = Field(None, max_length=200)
    chat_id: str | None = Field(None, max_length=100)


@admin_only.get("/api/settings/telegram")
def get_telegram():
    return notify.public_config()


@admin_only.put("/api/settings/telegram")
def put_telegram(body: TelegramBody):
    """Omitted field = keep; empty string = clear."""
    changed = [k for k, v in (("bot_token", body.bot_token), ("chat_id", body.chat_id)) if v is not None]
    for val, key, rx, msg in ((body.bot_token, notify.TOKEN_KEY, notify.TOKEN_RE, "Bot token không đúng định dạng (123456:ABC...)"),
                              (body.chat_id, notify.CHAT_KEY, notify.CHAT_RE, "chat_id phải là số (hoặc @tên_kênh)")):
        if val is None:
            continue
        val = val.strip()
        if val and not rx.match(val):
            raise HTTPException(400, msg)
        db.set_setting(key, val) if val else db.del_setting(key)
    audit.log("admin", "telegram_update", "", ", ".join(changed))  # field names only, never values
    return notify.public_config()


@admin_only.post("/api/settings/telegram/test")
async def test_telegram():
    if notify.config() is None:
        raise HTTPException(400, "Chưa cấu hình bot token và chat_id")
    try:
        await asyncio.to_thread(notify.send_now, "Print Far Home: thử thông báo ✓")
    except notify.SendError as e:
        raise HTTPException(502, str(e))
    return {"ok": True}


# ---------------------------------------------------------------- first-run setup (admin only)

@admin_only.get("/api/setup/status")
def setup_status():
    printers = [pr for r in db.q("SELECT * FROM agents") for pr in _printers(r)]
    return {"done": db.get_setting("setup_done") == "1",
            "agents_online": sum(1 for r in db.q("SELECT id FROM agents") if hub.is_online(r["id"])),
            "printers": len(printers), "brother_printers": sum(1 for pr in printers if pr["is_brother"]),
            "share_enabled": auth.share_enabled(), "public_url": config.PUBLIC_URL,
            "public_url_https": config.PUBLIC_URL.startswith("https://"),
            "test_print_ok": db.q1("SELECT 1 FROM jobs WHERE kind='test' AND status='completed' LIMIT 1") is not None,
            "shortcut_url_set": bool(db.get_setting(SHORTCUT_KEY))}


@admin_only.post("/api/setup/done")
def setup_done():
    db.set_setting("setup_done", "1")
    audit.log("admin", "setup_done")
    return {"ok": True}


# ---------------------------------------------------------------- agent HTTP

@router.get("/api/agent/jobs/{job_id}/file")
def agent_job_file(job_id: str, request: Request):
    agent = auth.agent_from_request(request)
    r = db.q1("SELECT * FROM jobs WHERE id=? AND agent_id=?", (job_id, agent["id"]))
    if not r or r["status"] == db.PENDING or not r["file_path"] or not Path(r["file_path"]).is_file():
        raise HTTPException(404, "Không tìm thấy file")
    return FileResponse(r["file_path"], media_type="application/pdf", filename=r["filename"])


@router.get("/agent/{filename}")
def agent_dist(filename: str):
    no_store = {"Cache-Control": "no-store"}  # also on 404: a miss before upload must not be cached
    if filename not in AGENT_FILES and not agentupdate.is_wheel_name(filename) and not agentupdate.is_signature_name(filename):
        raise HTTPException(404, "Không tìm thấy", headers=no_store)
    p = config.AGENT_DIST / filename
    if not p.is_file():
        raise HTTPException(404, "Không tìm thấy", headers=no_store)
    # install.sh / install.ps1 / pfh_agent.tar.gz change with every release and the install command pins the
    # tarball's SHA-256: a CDN (Cloudflare caches .gz/.ps1/.sh by extension) must never serve a stale copy.
    # Wheels are named by version, so they are immutable.
    cache = "public, max-age=31536000, immutable" if agentupdate.is_wheel_name(filename) else "no-store"
    return FileResponse(p, headers={"Cache-Control": cache})


router.include_router(protected)
router.include_router(admin_only)
router.include_router(agentupdate.router)
