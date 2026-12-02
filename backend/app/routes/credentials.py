"""API 授权凭证接口：仅本地 token 可访问，永不回显密钥。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.routes.account import require_local_token
from app.services.credential_service import CredentialError, credential_service

router = APIRouter(
    prefix="/api/v3/credentials",
    tags=["credentials"],
    dependencies=[Depends(require_local_token)],
)


class CredentialPayload(BaseModel):
    name: str = ""
    api_key: str = Field(min_length=1)
    secret_key: str = Field(min_length=1)
    passphrase: str = Field(min_length=1)


class RenamePayload(BaseModel):
    name: str = Field(min_length=1)


def _fail(exc: CredentialError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _sync_jobs() -> None:
    """接入/切换/移除授权后，按最新状态注册或注销实盘只读任务。"""
    try:
        from app.core.scheduler import sync_account_jobs
        sync_account_jobs()
    except Exception:  # noqa: BLE001 —— 调度器未启动（测试/离线）时忽略
        pass


@router.get("", summary="授权状态与 profile 列表（不含密钥）")
def credential_status() -> dict:
    return credential_service.status()


@router.post("/test", summary="验证凭证连通性并返回权限标签")
def test_credential(payload: CredentialPayload) -> dict:
    return credential_service.test_connection(
        payload.api_key, payload.secret_key, payload.passphrase
    )


@router.post("", summary="验证并启用新的授权")
def create_credential(payload: CredentialPayload) -> dict:
    result = credential_service.test_connection(
        payload.api_key, payload.secret_key, payload.passphrase
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail={"message": "验证未通过", "error": result.get("error")})
    created = credential_service.create_profile(
        payload.name, payload.api_key, payload.secret_key, payload.passphrase, verify=False
    )
    _sync_jobs()
    return {"ok": True, **created, "status": credential_service.status()}


@router.post("/{profile_id}/activate", summary="切换授权（调用方需二次确认并清缓存）")
def activate_credential(profile_id: str) -> dict:
    try:
        credential_service.activate(profile_id)
    except CredentialError as exc:
        raise _fail(exc)
    _sync_jobs()
    return {"ok": True, "status": credential_service.status()}


@router.patch("/{profile_id}", summary="重命名授权")
def rename_credential(profile_id: str, payload: RenamePayload) -> dict:
    try:
        credential_service.rename(profile_id, payload.name)
    except CredentialError as exc:
        raise _fail(exc)
    return {"ok": True, "status": credential_service.status()}


@router.delete("/{profile_id}", summary="移除授权（删除密文）")
def remove_credential(profile_id: str) -> dict:
    credential_service.remove(profile_id)
    _sync_jobs()
    return {"ok": True, "status": credential_service.status()}


@router.post("/skip", summary="本次跳过授权，进入只读模式")
def skip_credential() -> dict:
    credential_service.skip_credentials()
    return {"ok": True, "status": credential_service.status()}


@router.post("/dismiss", summary="关闭首次授权引导（本次安装不再弹出）")
def dismiss_first_run() -> dict:
    credential_service.mark_first_run_handled()
    return {"ok": True, "status": credential_service.status()}


@router.post("/disclaimer", summary="确认免责声明")
def accept_disclaimer() -> dict:
    credential_service.accept_disclaimer()
    return {"ok": True, "status": credential_service.status()}
