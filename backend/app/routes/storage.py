"""存储位置设置：查看、选择文件夹、迁移数据 / 凭证 / 诊断包目录（本机 token 保护）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.routes.account import require_local_token
from app.services.storage_location_service import (
    StorageLocationError,
    get_locations,
    migrate_location,
    open_directory,
    pick_directory,
)

router = APIRouter(
    prefix="/api/v3/settings",
    tags=["settings"],
    dependencies=[Depends(require_local_token)],
)


class PickPayload(BaseModel):
    title: str = "选择文件夹"


class MigratePayload(BaseModel):
    kind: str = Field(pattern="^(data|credentials|diagnostics)$")
    target: str = Field(min_length=1)


class OpenPayload(BaseModel):
    path: str = Field(min_length=1)


def _fail(exc: StorageLocationError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/locations", summary="当前与默认存储位置")
def locations() -> dict:
    return get_locations()


@router.post("/pick-directory", summary="打开系统文件夹选择框")
def pick(payload: PickPayload) -> dict:
    try:
        return {"path": pick_directory(payload.title or "选择文件夹")}
    except StorageLocationError as exc:
        raise _fail(exc) from exc


@router.post("/migrate", summary="迁移数据 / 凭证 / 诊断包目录")
def migrate(payload: MigratePayload) -> dict:
    try:
        return migrate_location(payload.kind, payload.target)
    except StorageLocationError as exc:
        raise _fail(exc) from exc


@router.post("/open-directory", summary="在资源管理器中打开目录")
def open_dir(payload: OpenPayload) -> dict:
    try:
        open_directory(payload.path)
        return {"ok": True}
    except StorageLocationError as exc:
        raise _fail(exc) from exc
