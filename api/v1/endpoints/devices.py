"""HTTPS owner grants and credential-specific read-only device endpoints."""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src import auth
from src.services import inbox_devices as service

router = APIRouter()


class Pairing(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=48)
    include_symbol: bool = False


def owner(request: Request, response: Response):
    if auth.access_mode() != "server" or not getattr(request.state, "server_owner", False):
        raise HTTPException(403, "仅限 HTTPS 服务端管理员")
    response.headers["Cache-Control"] = "no-store"


@router.post("", dependencies=[Depends(owner)])
def issue(body: Pairing):
    return service.issue(body.name, body.include_symbol)


@router.get("", dependencies=[Depends(owner)])
def devices():
    return service.list_devices()


@router.delete("/{device_id}", dependencies=[Depends(owner)])
def revoke(device_id: UUID):
    service.revoke(str(device_id))
    return {"revoked": True}


@router.post("/redeem")
def redeem(request: Request, response: Response):
    token = getattr(request.state, "new_device_token", None)
    if not token:
        raise HTTPException(403, "需要有效配对码")
    response.set_cookie(service.COOKIE, token, max_age=int(service.LIFETIME.total_seconds()),
                        path=service.COOKIE_PATH, secure=True, httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"paired": True}


@router.delete("/inbox/session")
def leave_device(request: Request, response: Response):
    """Only the grant authenticated by this browser's inbox cookie can be revoked."""
    key = getattr(request.state, "inbox_device", None)
    if not key:
        raise HTTPException(403, "需要已授权的设备")
    service.revoke(key)
    response.delete_cookie(service.COOKIE, path=service.COOKIE_PATH, secure=True, httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"revoked": True}


@router.get("/inbox")
def device_inbox(request: Request, response: Response,
                 before: int | None = Query(None, ge=1, le=2**53 - 1),
                 after: int | None = Query(None, ge=0, le=2**53 - 1),
                 notice: bool = False):
    if notice and (before is not None or after is not None):
        raise HTTPException(422, "提醒状态不支持翻页")
    if before is not None and after is not None:
        raise HTTPException(422, "一次只能指定一个翻页方向")
    key = getattr(request.state, "inbox_device", None)
    if not key:
        raise HTTPException(403, "需要已授权的设备")
    result = service.summaries(key, before=before, after=after, notice=notice)
    if result is None:
        raise HTTPException(401, "设备配对已失效", headers={"Cache-Control": "no-store"})
    response.headers["Cache-Control"] = "no-store"
    return result
