"""Passkey endpoints (docs/passkeys.md). Print channel only: on the admin channel they do not exist."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import audit, auth, channel, config, db, notify, passkeys, people
from .routes import _set_cookie

router = APIRouter()
admin_only = APIRouter(dependencies=[Depends(auth.require_admin)])
NO_STORE = {"Cache-Control": "no-store"}


def _print_user(request: Request) -> dict:
    if channel.channel_of(request.scope) != "print":
        raise HTTPException(404, auth.NOT_FOUND)
    p = auth.require_user(request)
    if p["role"] != "user":
        raise HTTPException(404, auth.NOT_FOUND)
    return p


def _gate(request: Request) -> str:
    if channel.channel_of(request.scope) != "print" or not passkeys.available():
        raise HTTPException(404, auth.NOT_FOUND)
    ip = request.client.host if request.client else ""
    if auth.login_locked(ip, "user"):
        raise HTTPException(429, auth.LOCK_MESSAGE.format(m=auth.lock_minutes(ip, "user")), headers=NO_STORE)
    return ip


class CredBody(BaseModel):
    credential: dict


class LabelBody(BaseModel):
    label: str = Field(max_length=200)


@router.post("/api/passkeys/register/options")
async def register_options(request: Request):
    p = _print_user(request)
    if not passkeys.register_allowed(p):
        raise HTTPException(429, "Thử lại sau một phút", headers=NO_STORE)
    try:
        out = await asyncio.to_thread(passkeys.registration_options, p, request.cookies.get(auth.cookie_name("print")) or "")
    except passkeys.Busy as e:
        raise HTTPException(429, str(e))
    except passkeys.PasskeyError as e:
        raise HTTPException(409, str(e))
    return JSONResponse(out, headers=NO_STORE)


@router.post("/api/passkeys/register/verify")
async def register_verify(body: CredBody, request: Request):
    p = _print_user(request)
    try:
        out = await asyncio.to_thread(passkeys.register, p, request.cookies.get(auth.cookie_name("print")) or "",
                                      body.credential, request.headers.get("user-agent", ""))
    except passkeys.PasskeyError as e:
        raise HTTPException(400, str(e))
    audit.log(audit.actor_of(p), "passkey_register", out["id"], out["label"])
    who = p["person"]["name"] if p.get("person") else "Khách dùng mật khẩu chung"
    ip = request.client.host if request.client else ""
    notify.emit("passkey_register", passkeys.alert_subject(p), f"Print Far Home: passkey mới được lưu cho {notify.safe_name(who)} "
                f"({notify.safe_name(out['label'])}, IP {notify.safe_name(ip, 45)}). Không phải bạn? Xóa ở trang Người dùng.",
                "/#/people")
    return JSONResponse({"ok": True, "passkey": out}, headers=NO_STORE)


@router.post("/api/passkeys/login/options")
async def login_options(request: Request):
    ip = _gate(request)
    if not passkeys.options_allowed(ip):
        raise HTTPException(429, "Thử quá nhanh, hãy đợi một chút", headers=NO_STORE)
    try:
        return JSONResponse(await asyncio.to_thread(passkeys.login_options), headers=NO_STORE)
    except passkeys.Busy as e:
        raise HTTPException(429, str(e), headers=NO_STORE)


@router.post("/api/passkeys/login/verify")
async def login_verify(body: CredBody, request: Request, response: Response):
    ip = _gate(request)
    try:
        row = await asyncio.to_thread(passkeys.login_verify, body.credential)
    except passkeys.PasskeyError as e:
        if not isinstance(e, passkeys.UnknownCredential):
            auth.record_failure(ip, "user")
        audit.log(f"ip:{ip}", "passkey_login_fail")
        await auth.fail_delay(auth.extra_delay(ip, "user"))
        if isinstance(e, passkeys.UnknownCredential):  # lets the page forget a passkey the server no longer has
            return JSONResponse({"detail": str(e), "stale": True}, status_code=401, headers=NO_STORE)
        raise HTTPException(401, str(e), headers=NO_STORE)
    owner = row["owner"]  # guests keep the owner bucket the passkey was registered in
    cur = auth.current(request)
    if cur is not None and cur["owner"] != owner:
        # never replace someone else's session (same rule as invite redeem)
        raise HTTPException(409, "Trình duyệt này đang đăng nhập bằng tài khoản khác. Hãy đăng xuất hoặc mở trang "
                                 "trong tab riêng tư rồi thử lại.", headers=NO_STORE)
    auth.revoke(request.cookies.get(auth.cookie_name("print")))
    audit.log(owner if owner.startswith("p:") else "guest", "passkey_login", row["id"], f"ip:{ip}")
    resp = JSONResponse({"ok": True, "role": "user"}, headers=NO_STORE)
    _set_cookie(request, resp, auth.cookie_name("print"), auth.make_token("user", owner), config.SESSION_HOURS * 3600)
    return resp


@router.get("/api/passkeys")
def list_mine(request: Request):
    return JSONResponse(passkeys.mine(_print_user(request)), headers=NO_STORE)


@router.patch("/api/passkeys/{pid}")
def rename_mine(pid: str, body: LabelBody, request: Request):
    p = _print_user(request)
    label = passkeys.clean_label(body.label)
    if not label:
        raise HTTPException(400, "Tên passkey không được để trống")
    if not passkeys.get_mine(p, pid):
        raise HTTPException(404, "Không tìm thấy passkey")
    db.x("UPDATE passkeys SET label=? WHERE id=?", (label, pid))
    audit.log(audit.actor_of(p), "passkey_rename", pid, label)
    return {"ok": True}


@router.delete("/api/passkeys/{pid}")
def delete_mine(pid: str, request: Request):
    p = _print_user(request)
    if not passkeys.get_mine(p, pid):
        raise HTTPException(404, "Không tìm thấy passkey")
    db.x("DELETE FROM passkeys WHERE id=?", (pid,))
    audit.log(audit.actor_of(p), "passkey_delete", pid)
    return {"ok": True}


# ---- admin (admin channel): list / delete per person and for share-password guests
def _person_exists(pid: str) -> None:
    if not db.q1("SELECT 1 FROM people WHERE id=?", (pid,)):
        raise HTTPException(404, "Không tìm thấy người dùng")


@admin_only.get("/api/people/{pid}/passkeys")
def admin_person_passkeys(pid: str):
    _person_exists(pid)
    return passkeys.for_identity(f"p:{pid}")


@admin_only.delete("/api/people/{pid}/passkeys/{kid}")
def admin_delete_person_passkey(pid: str, kid: str):
    if not db.x("DELETE FROM passkeys WHERE id=? AND identity=?", (kid, f"p:{pid}")):
        raise HTTPException(404, "Không tìm thấy passkey")
    audit.log("admin", "passkey_delete", kid, f"p:{pid}")
    return {"ok": True}


@admin_only.get("/api/settings/passkeys")
def admin_guest_passkeys():
    return {"available": passkeys.available(), "rp_id": passkeys.rp_id(), "guests": passkeys.for_identity(passkeys.SHARE)}


@admin_only.delete("/api/settings/passkeys/{kid}")
def admin_delete_guest_passkey(kid: str):
    if not db.x("DELETE FROM passkeys WHERE id=? AND identity=?", (kid, passkeys.SHARE)):
        raise HTTPException(404, "Không tìm thấy passkey")
    audit.log("admin", "passkey_delete", kid, "share")
    return {"ok": True}


router.include_router(admin_only)
