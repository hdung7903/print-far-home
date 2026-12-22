"""Web Push subscription endpoints (docs/CONTRACT-v7.md "Web Push"). Available on both channels; scoped to the caller."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from . import auth, webpush

router = APIRouter()


class SubBody(BaseModel):
    subscription: dict


class UnsubBody(BaseModel):
    endpoint: str = ""


@router.get("/api/push/key")
def push_key(p: dict = Depends(auth.require_user)):
    return {"public_key": webpush.public_key()}


@router.post("/api/push/subscribe")
def push_subscribe(body: SubBody, p: dict = Depends(auth.require_user)):
    parsed = webpush.parse_subscription(body.subscription)
    if not parsed:
        raise HTTPException(400, "Đăng ký thông báo không hợp lệ")
    if not webpush.subscribe(p["owner"], p["role"], *parsed):
        raise HTTPException(409, f"Mỗi người chỉ bật thông báo được trên {webpush.MAX_PER_OWNER} thiết bị")
    return {"ok": True}


@router.delete("/api/push/subscribe")
def push_unsubscribe(body: UnsubBody, p: dict = Depends(auth.require_user)):
    if not webpush.unsubscribe(p["owner"], body.endpoint):
        raise HTTPException(404, "Không tìm thấy đăng ký")
    return {"ok": True}
