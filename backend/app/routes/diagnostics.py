"""诊断接口：环境快照与脱敏诊断包导出（本机 token 保护）。"""
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse

from app.core.diagnostics import environment_snapshot, export_diagnostics
from app.routes.account import require_local_token

router = APIRouter(
    prefix="/api/v3/diagnostics",
    tags=["diagnostics"],
    dependencies=[Depends(require_local_token)],
)


@router.get("/environment", summary="启动环境快照（脱敏）")
def diagnostics_environment() -> dict:
    return environment_snapshot()


@router.get("/export", summary="导出诊断包（日志 + 配置摘要，自动脱敏）")
def diagnostics_export() -> FileResponse:
    path = export_diagnostics()
    return FileResponse(
        str(path),
        filename=path.name,
        media_type="application/zip",
        # 供界面显示完整保存位置（同源请求可直接读取该响应头）
        headers={"X-Diagnostics-Path": quote(str(path))},
    )
