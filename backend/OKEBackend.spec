# -*- mode: python ; coding: utf-8 -*-
"""Electron 正式版 sidecar 打包清单。

只打包 FastAPI 后端 + frontend 静态文件，不包含 pywebview / pystray / 托盘图标逻辑；
旧 pywebview 壳仍由 backend/OKEworkplace.spec 负责，保留到新版安装验证通过后再清理。
"""
from pathlib import Path as _Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

SPEC_DIR = _Path(SPECPATH)
BACKEND_DIR = SPEC_DIR
REPO_ROOT = SPEC_DIR.parent
APP_VERSION = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()

datas = [
    (str(REPO_ROOT / "frontend"), "frontend"),
    (str(REPO_ROOT / "VERSION"), "."),
    (str(REPO_ROOT / "程序图标.ico"), "."),
]
for _pkg in ("requests", "fastapi", "uvicorn", "apscheduler", "certifi"):
    try:
        datas.extend(collect_data_files(_pkg))
    except Exception:
        pass

hiddenimports = collect_submodules("app") + [
    "requests",
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "fastapi",
    "fastapi.routing",
    "pydantic",
    "pydantic.fields",
    "apscheduler",
    "apscheduler.schedulers.background",
    "anyio",
    "anyio.from_thread",
    "starlette",
    "starlette.routing",
    "tzlocal",
    "tzdata",
    "httpx",
    "dotenv",
    "certifi",
]

a = Analysis(
    [str(BACKEND_DIR / "sidecar_main.py")],
    pathex=[str(BACKEND_DIR)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "matplotlib", "scipy", "sympy", "sphinx", "docutils",
        "IPython", "jupyter", "nbformat", "nbconvert", "notebook",
        "sqlalchemy", "alembic", "babel",
        "openpyxl", "xlrd", "xlwt",
        "PIL", "pystray", "webview", "clr_loader", "pythonnet", "clr",
        "PyQt5", "PySide2", "PySide6",
        "tkinter", "turtle",
        "zmq", "pyzmq", "tornado",
        "cv2", "opencv", "sklearn", "skimage",
        "nltk", "spacy", "tensorflow", "torch", "keras",
        "beautifulsoup4", "lxml",
        "gevent", "greenlet",
        "paramiko", "bcrypt",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OKEBackend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(REPO_ROOT / "程序图标.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="OKEBackend",
)
