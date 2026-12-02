import os
import signal
import sys
import threading
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

# 必须在其它业务模块导入前执行：完成上次登记的数据 / 凭证迁移后再确定 DATA_DIR。
from app.services.storage_location_service import apply_pending_location_migrations

apply_pending_location_migrations()

from app.core.config import APP_VERSION
from app.core.scheduler import start_scheduler, stop_scheduler
from app.routes import (
    coins, monitor, network, analysis, orders, predictions, risk, mtf, orderflow, account,
    credentials, diagnostics, storage,
)
from app.shutdown import shutdown_event

# 兼容 PyInstaller 打包模式：打包后 frontend 在 _internal/frontend
_this_file = Path(__file__).resolve()
if getattr(sys, 'frozen', False):
    # 打包后 _internal/app/main.py → parents[1] = _internal
    FRONTEND_DIR = _this_file.parents[1] / "frontend"
else:
    # 开发模式 backend/app/main.py → parents[2] = project_root
    FRONTEND_DIR = _this_file.parents[2] / "frontend"

# 正式部署（Web）时通过环境变量关闭进程自杀接口，避免服务被任意访问者关停
IS_DESKTOP = os.getenv("OKE_DESKTOP", "0") == "1"
ENABLE_SHUTDOWN = os.getenv(
    "OKE_ENABLE_SHUTDOWN", "true" if IS_DESKTOP else "false"
).lower() == "true"
LOCAL_TOKEN = os.getenv("OKE_LOCAL_TOKEN", "")
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1"}

app = FastAPI(title="OKEworkplace API", version=APP_VERSION)

# 只允许本机来源：防止任意网站跨域读取/操纵本地接口
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^https?://(127\.0\.0\.1|localhost)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def local_api_guard(request: Request, call_next):
    """本地接口最小加固：Host/Origin 白名单 + 写操作 token。"""
    host = request.headers.get("host", "")
    hostname = host.rsplit(":", 1)[0].strip("[]") if host else ""
    if hostname and hostname not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "forbidden host"}, status_code=403)

    origin = request.headers.get("origin")
    if origin:
        parsed = urlparse(origin)
        if parsed.hostname not in ALLOWED_HOSTS:
            return JSONResponse({"detail": "forbidden origin"}, status_code=403)

    # token 由桌面壳生成并通过页面 URL 注入；未配置时（例如直接 uvicorn 调试）跳过
    if LOCAL_TOKEN and request.method not in ("GET", "HEAD", "OPTIONS"):
        token = request.headers.get("x-oke-token") or request.query_params.get("token")
        if token != LOCAL_TOKEN:
            return JSONResponse({"detail": "invalid local token"}, status_code=403)

    response = await call_next(request)
    # 开发态前端模块改动频繁：禁止浏览器启发式缓存，避免旧模块被复用导致页面初始化失败
    if not getattr(sys, "frozen", False):
        path = request.url.path
        if path.startswith("/src/") or path in ("/", "/index.html"):
            response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(coins.router, prefix="/api/coins", tags=["coins"])
app.include_router(monitor.router, prefix="/api/monitor", tags=["monitor"])
app.include_router(network.router, prefix="/network", tags=["network"])
app.include_router(analysis.router, prefix="/api", tags=["analysis"])
app.include_router(orders.router, prefix="", tags=["orders"])
app.include_router(risk.router, prefix="", tags=["risk"])
app.include_router(mtf.router, prefix="", tags=["mtf"])
app.include_router(orderflow.router, prefix="", tags=["orderflow"])
app.include_router(account.router, prefix="", tags=["account"])
app.include_router(credentials.router, prefix="", tags=["credentials"])
app.include_router(diagnostics.router, prefix="", tags=["diagnostics"])
app.include_router(storage.router, prefix="", tags=["settings"])
app.include_router(predictions.router, prefix="/api", tags=["predictions"])


@app.on_event("startup")
def on_startup() -> None:
    # 测试/离线环境不注册调度器：避免测试启动应用时发起真实行情与私有只读请求
    if os.getenv("OKE_DISABLE_SCHEDULER", "0") == "1":
        return
    start_scheduler()


@app.get("/health")
def health() -> dict:
    """健康检查：保留 status/version 兼容字段，并附带数据新鲜度与数据库自检。

    `status` 始终为 ok（兼容桌面壳的就绪探测）；业务是否正常看 `degraded` / `data_age_seconds`。
    """
    payload = {"status": "ok", "version": APP_VERSION, "degraded": False}
    try:
        from app.services.network_service import network_status
        net = network_status()
        payload.update({
            "degraded": net.get("data_source") != "REAL",
            "started_at": net.get("started_at"),
            "uptime_seconds": net.get("uptime_seconds"),
            "data_source": net.get("data_source"),
            "last_success_at": net.get("last_success_at"),
            "data_age_seconds": net.get("data_age_seconds"),
        })
    except Exception as exc:  # noqa: BLE001  健康检查不能因此 500
        payload["data_error"] = str(exc)
    try:
        from app.services.db_integrity import check_data_dir
        payload["db"] = check_data_dir()
    except Exception as exc:  # noqa: BLE001
        payload["db"] = {"ok": None, "error": str(exc)}
    return payload


@app.get("/")
def root():
    return RedirectResponse("/index.html")


# 开发模式专用：前端热刷新版本号（打包后不注册该路由，正式版零开销）
if not getattr(sys, "frozen", False):
    @app.get("/dev/frontend-version")
    def dev_frontend_version() -> dict:
        """返回 frontend/ 下所有文件的最新修改时间，前端定时比对后自动 reload。"""
        latest = 0.0
        for item in FRONTEND_DIR.rglob("*"):
            try:
                if item.is_file():
                    latest = max(latest, item.stat().st_mtime)
            except OSError:
                continue
        return {"dev": True, "version": latest}


@app.post("/api/shutdown")
def shutdown():
    """前端关闭窗口时调用，通知后端停止"""
    if not ENABLE_SHUTDOWN:
        raise HTTPException(status_code=403, detail="shutdown endpoint disabled")
    shutdown_event.set()
    stop_scheduler()
    # 延迟 0.5 秒后通过 SIGINT 触发 uvicorn 优雅关闭
    # 确保当前 HTTP 响应先成功返回给客户端
    threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGINT)).start()
    return {"status": "shutting_down"}


if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn
    # 桌面壳（entry_exe.py）本就绑定 127.0.0.1；开发直跑也不对外暴露
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False, log_config=None, access_log=False)
