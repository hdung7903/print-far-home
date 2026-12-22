"""CONTRACT-v6 routes: Telegram linking, audit log, backup/restore. Kept out of routes.py on purpose."""
import asyncio
import json
import time
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from . import audit, auth, backup, db, hub, notify, people, telegram_bot

router = APIRouter()
protected = APIRouter(dependencies=[Depends(auth.require_user)])
admin_only = APIRouter(dependencies=[Depends(auth.require_admin)])


# ---------------------------------------------------------------- Telegram link (named people only)
def _person_only(p: dict) -> str:
    if not p.get("person"):
        raise HTTPException(403, "Chỉ người dùng có tên (vào bằng link mời) mới kết nối được Telegram")
    return p["person"]["id"]


@protected.post("/api/me/telegram-link")
async def telegram_link(p: dict = Depends(auth.require_user)):
    pid = _person_only(p)
    tok = telegram_bot.token()
    if not tok:
        raise HTTPException(409, "Chủ máy chưa cấu hình bot Telegram")
    try:
        username = await telegram_bot.bot_username(tok)
    except telegram_bot.TgError:
        raise HTTPException(502, "Không kết nối được tới Telegram, thử lại sau")
    code = telegram_bot.new_code(pid)
    return {"url": f"https://t.me/{username}?start={code}", "expires_in": telegram_bot.CODE_TTL}


@protected.delete("/api/me/telegram")
def telegram_unlink(p: dict = Depends(auth.require_user)):
    pid = _person_only(p)
    if telegram_bot.unlink_person(pid):
        audit.log(p["owner"], "telegram_unlink", pid, "web")
    return {"ok": True}


@admin_only.delete("/api/people/{pid}/telegram")
def admin_telegram_unlink(pid: str):
    if not people.get(pid):
        raise HTTPException(404, "Không tìm thấy người dùng")
    if telegram_bot.unlink_person(pid):
        audit.log("admin", "telegram_unlink", pid, "admin")
    return {"ok": True}


# ---------------------------------------------------------------- audit
@admin_only.get("/api/audit")
def get_audit(limit: int = 50, before: int | None = None, action: str | None = None):
    return audit.listing(limit, before, action)


# ---------------------------------------------------------------- backup / restore
@admin_only.get("/api/backup")
def download_backup(secrets: int = 0):
    data = backup.build(bool(secrets))
    audit.log("admin", "backup_download", "", "có bí mật" if secrets else "không có bí mật")
    name = f"pfh-backup-{datetime.now().strftime('%Y-%m-%d')}.json"
    return Response(json.dumps(data, ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


def _reject_constant(name: str):
    raise ValueError(name)  # Infinity / -Infinity / NaN are not JSON


@admin_only.post("/api/backup/restore")
async def restore_backup(request: Request):
    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > backup.MAX_BYTES:
        raise HTTPException(413, "File sao lưu quá lớn (tối đa 2 MB)")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > backup.MAX_BYTES:
            raise HTTPException(413, "File sao lưu quá lớn (tối đa 2 MB)")
    try:
        body = json.loads(raw or b"null", parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise HTTPException(400, "Nội dung không phải JSON hợp lệ")
    if not isinstance(body, dict) or body.get("confirm") is not True:
        raise HTTPException(400, "Cần xác nhận khôi phục (confirm: true)")
    try:
        res = await asyncio.to_thread(backup.restore, body.get("data"), body.get("accept_foreign") is True,
                                      body.get("dry_run") is True)
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    if res.get("dry_run"):
        return {"ok": True, **res}
    for aid in res.pop("kick_agents", []):
        await hub.kick(aid)
    audit.log("admin", "backup_restore", "", f"{res['people']} người, {res['agents']} máy, {res['invites']} link mời"
              + (", file ngoài" if res["foreign"] else ""))
    return {"ok": True, **res}


router.include_router(protected)
router.include_router(admin_only)
