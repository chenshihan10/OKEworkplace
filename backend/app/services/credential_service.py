"""API 授权凭证：DPAPI 加密存储、多 profile、权限识别与错误分类。

存储位置：%LOCALAPPDATA%\\OKEworkplace\\
- profiles.json   仅元数据（名称、权限标签、Key 后四位、时间），不含密钥
- credentials\\<id>.bin  DPAPI(CurrentUser) 加密的 JSON 密文
- prefs.json      免责声明接受状态、是否已跳过授权

边界：本模块只做本地存储与连通性验证，不下单、不读取提现能力以外的写操作。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import uuid
from ctypes import wintypes
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Dict, List, Optional

from app.core.config import settings
from app.services.okx_private_client import OKXPrivateClient, OKXPrivateError

logger = logging.getLogger(__name__)

DISCLAIMER_VERSION = "1.0"
CRYPTPROTECT_UI_FORBIDDEN = 0x1
# 安装级首次引导标记：放在程序目录，卸载时由安装包删除；重装后才会再次出现
FIRST_RUN_MARKER = ".first_run_done"

SIGNATURE_CODES = frozenset({"50111", "50113"})
IP_CODES = frozenset({"50110"})
CLOCK_CODES = frozenset({"50102", "50112"})
ENVIRONMENT_CODES = frozenset({"50101"})
PASSPHRASE_CODES = frozenset({"50104", "50105", "50114"})
PERMISSION_CODES = frozenset({"50120"})

ERROR_GUIDES = {
    "signature": {
        "message": "签名/Key 校验失败：Key 与 Secret 不匹配，或 Key 已失效、抄写有误。",
        "next_step": "重新复制同一批生成的 Key 与 Secret，确认没有多余空格或换行后重试。",
    },
    "environment": {
        "message": "环境不匹配：该 Key 是模拟盘 Key，或与当前实盘环境不一致。",
        "next_step": "本程序当前只支持实盘 API Key；请在 OKX 实盘账户下重新创建 Key。模拟盘 Key 需要 x-simulated-trading，暂未支持。",
    },
    "passphrase": {
        "message": "Passphrase 不正确：与创建该 API Key 时设置的 Passphrase 不一致。",
        "next_step": "重新填写创建 Key 时设置的 Passphrase（不是登录密码、资金密码或交易密码），注意不要带空格或换行。",
    },
    "ip": {
        "message": "IP 白名单不匹配：OKX 拒绝了本机出口 IP。",
        "next_step": "在 OKX 后台把本机出口 IP 加入该 Key 的白名单后重试。",
    },
    "clock": {
        "message": "时间戳偏移：本机时间与 OKX 服务器相差过大。",
        "next_step": "打开 Windows「自动设置时间」同步一次后重试。",
    },
    "permission": {
        "message": "权限不足：该 Key 缺少读取账户配置的权限（/api/v5/account/config 需要「读取」权限）。",
        "next_step": "在 OKX 后台为该 Key 勾选「读取」（建议同时保留「交易」，但不要开提现），保存后重试。",
    },
    "auth_unknown": {
        "message": "OKX 拒绝了鉴权，但没有返回可识别的错误码（可能是代理/WAF 返回的 401/403）。",
        "next_step": "请依次核对：① Key 是否勾选「读取」权限；② 是否使用模拟盘 Key（本程序只支持实盘）；③ Passphrase 是否为创建 Key 时的值；④ IP 白名单是否包含当前代理出口 IP；⑤ Key/Secret 是否同一套。",
    },
    "network": {
        "message": "网络不可用：无法连接 OKX。",
        "next_step": "检查代理是否已放行 OKX，或稍后重试。",
    },
    "not_configured": {
        "message": "凭证不完整：Key / Secret / Passphrase 都必须填写。",
        "next_step": "补齐三项后点击「验证并启用」。",
    },
    "other": {
        "message": "验证失败：OKX 返回了未识别的错误。",
        "next_step": "展开详情查看错误码，或稍后重试。",
    },
}


class CredentialError(RuntimeError):
    def __init__(self, message: str, category: str = "other", code: str = "") -> None:
        super().__init__(message)
        self.category = category
        self.code = code


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _DataBlob:
    buffer = ctypes.create_string_buffer(data)
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))


def dpapi_protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise CredentialError("DPAPI 仅在 Windows 可用", category="other")
    blob_in = _blob(data)
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), "OKE credential", None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    )
    if not ok:
        raise CredentialError("DPAPI 加密失败", category="other")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def dpapi_unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise CredentialError("DPAPI 仅在 Windows 可用", category="other")
    blob_in = _blob(data)
    blob_out = _DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out),
    )
    if not ok:
        raise CredentialError("DPAPI 解密失败：密文不属于当前用户或已损坏", category="other")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def mask_secret(value: str) -> str:
    """日志/界面脱敏：保留前 4 位与后 4 位。"""
    text = value or ""
    if len(text) < 12:
        return "*" * max(len(text), 4)
    return f"{text[:4]}****{text[-4:]}"


def _clock_offset_seconds(exc: Exception) -> Optional[int]:
    """用 OKX 响应头 Date 估算本机与服务器的秒级偏差；拿不到时返回 None。"""
    raw = getattr(exc, "server_date", None)
    if not raw:
        return None
    try:
        server = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if server.tzinfo is None:
        server = server.replace(tzinfo=timezone.utc)
    return int(round((datetime.now(timezone.utc) - server).total_seconds()))


def _detect_exit_ip() -> str:
    """仅在 IP 白名单错误时探测本机出口 IP；失败就留空，不阻塞验证流程。"""
    try:
        import requests

        from app.services.oke_client import CA_BUNDLE, build_proxy_attempts
    except Exception:  # noqa: BLE001
        return ""
    endpoints = ("https://api.ipify.org", "https://ifconfig.me/ip")
    for proxies in build_proxy_attempts()[:3]:
        for url in endpoints:
            try:
                resp = requests.get(url, timeout=3, proxies=proxies or None,
                                    verify=CA_BUNDLE)
                text = (resp.text or "").strip()
                if resp.ok and 7 <= len(text) <= 64 and " " not in text:
                    return text
            except Exception:  # noqa: BLE001
                continue
    return ""


def classify_error(exc: Exception, exit_ip: str = "",
                   offset_seconds: Optional[int] = None) -> Dict[str, object]:
    code = str(getattr(exc, "code", "") or "")
    category = getattr(exc, "category", "")
    http_status = getattr(exc, "http_status", None)
    text = str(exc).upper()
    if code in IP_CODES or "WHITELIST" in text:
        key = "ip"
    elif code in CLOCK_CODES or category == "clock":
        key = "clock"
    elif code in ENVIRONMENT_CODES or "ENVIRONMENT" in text:
        key = "environment"
    elif code in PASSPHRASE_CODES or "PASSPHRASE" in text:
        key = "passphrase"
    elif code in PERMISSION_CODES or "PERMISSION" in text:
        key = "permission"
    elif code in SIGNATURE_CODES or "SIGN" in text:
        key = "signature"
    elif http_status in (401, 403):
        # 401/403 但响应体没有可识别业务码：不再武断归为“签名错误”
        key = "auth_unknown"
    elif category == "auth":
        key = "signature"
    elif category == "not_configured":
        key = "not_configured"
    elif category in ("network", "rate_limit", "unavailable"):
        key = "network"
    elif category == "business":
        key = "permission"
    else:
        key = "other"
    guide = ERROR_GUIDES[key]
    message = guide["message"]
    next_step = guide["next_step"]
    if key == "ip" and exit_ip:
        message = f"{message} 检测到的本机出口 IP：{exit_ip}。"
        next_step = f"在 OKX 后台把 {exit_ip} 加入该 Key 的白名单后重试。"
    elif key == "clock" and offset_seconds is not None:
        message = f"{message} 本机与服务器相差约 {abs(offset_seconds)} 秒。"
    return {"category": key, "message": message, "next_step": next_step,
            "code": code, "exit_ip": exit_ip if key == "ip" else "",
            "offset_seconds": offset_seconds if key == "clock" else None,
            "http_status": http_status}


class CredentialService:
    def __init__(self, root: Optional[str] = None,
                 install_root: Optional[str] = None) -> None:
        from app.core.paths import app_dir, resolve_credentials_root

        self.root = Path(root) if root else resolve_credentials_root()
        # 首次引导标记跟随「本次安装」而不是运行数据：重装后数据可能保留，
        # 但程序目录会被卸载/覆盖，因此以程序目录作为安装边界。
        # Electron sidecar 位于 resources/backend，会被升级整体替换，因此由桌面壳
        # 通过 OKE_INSTALL_ROOT 指定真正的安装根目录，标记落到安装根目录下。
        install_base = install_root or os.getenv("OKE_INSTALL_ROOT") or None
        self.install_root = Path(install_base) if install_base else app_dir()
        self.cred_dir = self.root / "credentials"
        self.meta_path = self.root / "profiles.json"
        self.prefs_path = self.root / "prefs.json"

    # ─── 基础读写 ────────────────────────────────────
    def _read_json(self, path: Path, default: Dict) -> Dict:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def _write_json(self, path: Path, data: Dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _meta(self) -> Dict:
        return self._read_json(self.meta_path, {"version": 1, "active": None, "profiles": []})

    def _prefs(self) -> Dict:
        return self._read_json(self.prefs_path, {"disclaimer_version": None,
                                                 "accepted_at": None,
                                                 "skipped_credentials": False})

    def _secret_path(self, profile_id: str) -> Path:
        return self.cred_dir / f"{profile_id}.bin"

    # ─── 首次引导（安装级，每台机器每次安装只弹一次） ───
    def _first_run_marker(self) -> Path:
        return self.install_root / FIRST_RUN_MARKER

    def first_run_pending(self) -> bool:
        """本机本次安装是否尚未处理过「连接交易所」引导。"""
        return not self._first_run_marker().exists()

    def mark_first_run_handled(self) -> None:
        """记录引导已处理；之后重启不再弹出，直到卸载重装。"""
        try:
            marker = self._first_run_marker()
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("done", encoding="utf-8")
        except OSError as exc:
            logger.warning("首次引导标记写入失败: %s", exc)

    # ─── 查询 ────────────────────────────────────────
    def has_active_profile(self) -> bool:
        meta = self._meta()
        return bool(meta.get("active")) and self._secret_path(meta["active"]).exists()

    def list_profiles(self) -> List[Dict]:
        meta = self._meta()
        active = meta.get("active")
        return [{**p, "active": p.get("id") == active} for p in meta.get("profiles", [])]

    def active_meta(self) -> Optional[Dict]:
        meta = self._meta()
        active = meta.get("active")
        for profile in meta.get("profiles", []):
            if profile.get("id") == active:
                return {**profile, "active": True}
        return None

    def status(self) -> Dict:
        prefs = self._prefs()
        meta = self._meta()
        return {
            "has_active": self.has_active_profile(),
            "active": self.active_meta(),
            "profiles": self.list_profiles(),
            "storage": "dpapi",
            "storage_dir": str(self.root),
            "disclaimer": {
                "version": DISCLAIMER_VERSION,
                "accepted": prefs.get("disclaimer_version") == DISCLAIMER_VERSION,
                "accepted_at": prefs.get("accepted_at"),
            },
            "skipped_credentials": bool(prefs.get("skipped_credentials")),
            "first_run_pending": self.first_run_pending(),
            "source": "profile" if meta.get("active") else "none",
        }

    def active_credentials(self) -> Optional[Dict]:
        meta = self._meta()
        profile_id = meta.get("active")
        if not profile_id:
            return None
        path = self._secret_path(profile_id)
        if not path.exists():
            return None
        try:
            payload = json.loads(dpapi_unprotect(path.read_bytes()).decode("utf-8"))
        except (OSError, ValueError, CredentialError) as exc:
            logger.warning("credential decrypt failed: %s", type(exc).__name__)
            return None
        from app.core.redact import redact_filter
        for key in ("api_key", "secret_key", "passphrase"):
            redact_filter.register(payload.get(key, ""))
        return {
            "profile_id": profile_id,
            "api_key": payload.get("api_key", ""),
            "secret_key": payload.get("secret_key", ""),
            "passphrase": payload.get("passphrase", ""),
        }

    # ─── 连接验证 ────────────────────────────────────
    def test_connection(self, api_key: str, secret_key: str, passphrase: str) -> Dict:
        if not (api_key and secret_key and passphrase):
            guide = ERROR_GUIDES["not_configured"]
            return {"ok": False, "error": {"category": "not_configured", **guide, "code": ""}}
        # 先登记本次输入的三项，确保 OKX 返回的 msg 即使回显 Key 也会被日志脱敏
        from app.core.redact import redact_filter
        for value in (api_key, secret_key, passphrase):
            redact_filter.register(value)
        client = OKXPrivateClient(
            settings.private_read_base_url or settings.oke_base_url,
            api_key, secret_key, passphrase, timeout_seconds=12,
        )
        try:
            payload = client.get("/api/v5/account/config")
        except OKXPrivateError as exc:
            logger.warning("credential test failed: code=%s category=%s", exc.code, exc.category)
            info = classify_error(exc)
            if info.get("category") == "ip":
                info = classify_error(exc, exit_ip=_detect_exit_ip())
            elif info.get("category") == "clock":
                info = classify_error(exc, offset_seconds=_clock_offset_seconds(exc))
            return {"ok": False, "error": info}
        except Exception as exc:  # noqa: BLE001
            logger.warning("credential test error: %s", type(exc).__name__)
            return {"ok": False, "error": {"category": "network",
                                           **ERROR_GUIDES["network"], "code": ""}}

        rows = payload.get("data") or []
        config = rows[0] if rows else {}
        perm = str(config.get("perm") or "").lower()
        read_only = ("read_only" in perm) or not ("trade" in perm or "withdraw" in perm)
        trade = "trade" in perm
        withdraw = "withdraw" in perm
        labels = []
        if read_only:
            labels.append("只读")
        if trade:
            labels.append("可交易")
        if not withdraw:
            labels.append("无提现")
        return {
            "ok": True,
            "permissions": {"read_only": read_only, "trade": trade, "withdraw": withdraw},
            "labels": labels,
            "key_suffix": api_key[-4:] if len(api_key) >= 4 else "",
            "account_level": config.get("acctLv"),
            "uid": str(config.get("uid") or ""),
        }

    # ─── 增删改 ──────────────────────────────────────
    def create_profile(self, name: str, api_key: str, secret_key: str,
                       passphrase: str, verify: bool = True) -> Dict:
        if verify:
            result = self.test_connection(api_key, secret_key, passphrase)
            if not result.get("ok"):
                raise CredentialError("验证未通过", category="verify_failed")
        else:
            result = {}
        profile_id = uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        blob = dpapi_protect(json.dumps({
            "api_key": api_key, "secret_key": secret_key, "passphrase": passphrase,
        }).encode("utf-8"))
        self.cred_dir.mkdir(parents=True, exist_ok=True)
        self._secret_path(profile_id).write_bytes(blob)

        meta = self._meta()
        meta["profiles"].append({
            "id": profile_id,
            "name": (name or "").strip() or f"授权 {profile_id[:4]}",
            "key_suffix": api_key[-4:] if len(api_key) >= 4 else "",
            "permissions": result.get("permissions") or {},
            "labels": result.get("labels") or [],
            "account_level": result.get("account_level"),
            "created_at": now,
            "last_used_at": now,
        })
        meta["active"] = profile_id
        self._write_json(self.meta_path, meta)
        # 已成功接入凭证，本次安装不必再展示首次引导
        self.mark_first_run_handled()
        return {"id": profile_id, "labels": result.get("labels") or []}

    def activate(self, profile_id: str) -> None:
        meta = self._meta()
        if not any(p.get("id") == profile_id for p in meta["profiles"]):
            raise CredentialError("授权不存在", category="not_found")
        if not self._secret_path(profile_id).exists():
            raise CredentialError("密文缺失，请重新接入", category="not_found")
        meta["active"] = profile_id
        for profile in meta["profiles"]:
            if profile.get("id") == profile_id:
                profile["last_used_at"] = datetime.now(timezone.utc).isoformat()
        self._write_json(self.meta_path, meta)

    def rename(self, profile_id: str, name: str) -> None:
        meta = self._meta()
        for profile in meta["profiles"]:
            if profile.get("id") == profile_id:
                profile["name"] = (name or "").strip() or profile.get("name")
                self._write_json(self.meta_path, meta)
                return
        raise CredentialError("授权不存在", category="not_found")

    def remove(self, profile_id: str) -> None:
        meta = self._meta()
        meta["profiles"] = [p for p in meta["profiles"] if p.get("id") != profile_id]
        if meta.get("active") == profile_id:
            meta["active"] = None
        path = self._secret_path(profile_id)
        if path.exists():
            try:
                path.write_bytes(b"\x00" * path.stat().st_size)
            except OSError:
                pass
            path.unlink(missing_ok=True)
        self._write_json(self.meta_path, meta)

    def skip_credentials(self) -> None:
        prefs = self._prefs()
        prefs["skipped_credentials"] = True
        self._write_json(self.prefs_path, prefs)
        # 选择跳过同样视为已处理首次引导，重启后不再弹出
        self.mark_first_run_handled()

    def accept_disclaimer(self) -> None:
        prefs = self._prefs()
        prefs["disclaimer_version"] = DISCLAIMER_VERSION
        prefs["accepted_at"] = datetime.now(timezone.utc).isoformat()
        self._write_json(self.prefs_path, prefs)


credential_service = CredentialService()
