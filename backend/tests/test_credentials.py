"""API 授权凭证的离线自证：DPAPI 往返、密文不含明文、profile 生命周期、脱敏与错误分类。

全部使用临时目录，不触碰真实的 %LOCALAPPDATA%；DPAPI 仅在 Windows 可用，
非 Windows 环境跳过加解密相关用例（CI 为 windows-latest）。
"""
import json
import logging
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core.redact import SecretRedactFilter  # noqa: E402
from app.services.credential_service import (  # noqa: E402
    FIRST_RUN_MARKER,
    CredentialError,
    CredentialService,
    _clock_offset_seconds,
    classify_error,
    dpapi_protect,
    dpapi_unprotect,
    mask_secret,
)
from app.services.okx_private_client import OKXPrivateError  # noqa: E402

API_KEY = "readonly-api-key-1234"
SECRET_KEY = "22582BD0CFF14C41EDBF1AB98506286D"
PASSPHRASE = "Test-Passphrase-9f3a"

dpapi_only = pytest.mark.skipif(os.name != "nt", reason="DPAPI 仅在 Windows 可用")


@pytest.fixture()
def service(tmp_path):
    return CredentialService(root=str(tmp_path), install_root=str(tmp_path / "install"))


# ─── DPAPI 与脱敏 ────────────────────────────────────
@dpapi_only
def test_dpapi_roundtrip():
    plain = b'{"api_key": "abc"}'
    blob = dpapi_protect(plain)
    assert blob != plain
    assert dpapi_unprotect(blob) == plain


def test_mask_secret_keeps_edges():
    assert mask_secret("1234567890abcdef") == "1234****cdef"
    assert mask_secret("short") == "*****"
    assert mask_secret("") == "****"


def test_redact_filter_masks_registered_and_json_secrets():
    filt = SecretRedactFilter()
    secret = "ABCDEFGHIJKLMNOP"
    filt.register(secret)
    record = logging.LogRecord("t", logging.INFO, "", 0, "key=%s", (secret,), None)
    filt.filter(record)
    text = record.getMessage()
    assert secret not in text
    assert text.startswith("key=ABCD****MNOP")

    record = logging.LogRecord(
        "t", logging.INFO, "", 0,
        '{"secret_key": "ZZZZYYYYXXXXWWWW"}', (), None,
    )
    filt.filter(record)
    masked = record.getMessage()
    assert "ZZZZYYYYXXXXWWWW" not in masked
    assert "ZZZZ****" in masked


def test_classify_error_categories():
    assert classify_error(OKXPrivateError("x", code="50102", category="clock"))["category"] == "clock"
    assert classify_error(OKXPrivateError("x", code="50113", category="auth"))["category"] == "signature"
    assert classify_error(OKXPrivateError("x", category="network"))["category"] == "network"
    assert classify_error(OKXPrivateError("x", category="not_configured"))["category"] == "not_configured"
    assert classify_error(OKXPrivateError("x", category="business"))["category"] == "permission"
    assert classify_error(OKXPrivateError("x", code="50110", category="auth"))["category"] == "ip"
    assert classify_error(OKXPrivateError("x", code="50101", category="auth"))["category"] == "environment"
    assert classify_error(OKXPrivateError("x", code="50105", category="auth"))["category"] == "passphrase"
    assert classify_error(OKXPrivateError("x", code="50114", category="auth"))["category"] == "passphrase"
    assert classify_error(OKXPrivateError("x", code="50120", category="business"))["category"] == "permission"
    assert classify_error(OKXPrivateError("OKX 50110: IP not in whitelist", category="auth"))["category"] == "ip"
    assert classify_error(ValueError("boom"))["category"] == "other"
    guide = classify_error(OKXPrivateError("x", code="50102", category="clock"))
    assert guide["next_step"] and guide["message"]


def test_classify_error_separates_auth_causes():
    permission = classify_error(OKXPrivateError("x", code="50120", category="business"))
    assert permission["category"] == "permission"
    assert "/api/v5/account/config" in permission["message"]
    assert "读取" in permission["message"]

    env = classify_error(OKXPrivateError("x", code="50101", category="auth"))
    assert "模拟盘" in env["message"] and "实盘" in env["next_step"]

    unknown = classify_error(
        OKXPrivateError("鉴权失败（HTTP 401）", category="auth", http_status=401)
    )
    assert unknown["category"] == "auth_unknown"
    assert unknown["http_status"] == 401
    assert "读取" in unknown["next_step"] and "模拟盘" in unknown["next_step"]


def test_classify_error_includes_exit_ip_and_clock_offset():
    ip_info = classify_error(
        OKXPrivateError("x", code="50110", category="auth"), exit_ip="203.0.113.9"
    )
    assert ip_info["exit_ip"] == "203.0.113.9"
    assert "203.0.113.9" in ip_info["message"]

    clock = classify_error(
        OKXPrivateError("x", code="50102", category="clock"), offset_seconds=-42
    )
    assert clock["offset_seconds"] == -42
    assert "42 秒" in clock["message"]


def test_clock_offset_from_server_date():
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    server = datetime.now(timezone.utc) - timedelta(seconds=30)
    exc = OKXPrivateError("x", code="50102", category="clock",
                          server_date=format_datetime(server, usegmt=True))
    assert 28 <= _clock_offset_seconds(exc) <= 32
    assert _clock_offset_seconds(OKXPrivateError("x")) is None


# ─── profile 生命周期 ────────────────────────────────
def test_status_default(service):
    status = service.status()
    assert status["has_active"] is False
    assert status["profiles"] == []
    assert status["source"] == "none"
    assert status["storage"] == "dpapi"
    assert status["disclaimer"]["accepted"] is False
    assert status["skipped_credentials"] is False
    assert status["first_run_pending"] is True


@dpapi_only
def test_create_activate_rename_remove(service):
    first = service.create_profile("主账户", API_KEY, SECRET_KEY, PASSPHRASE, verify=False)
    second = service.create_profile("备用", API_KEY + "b", SECRET_KEY, PASSPHRASE, verify=False)
    assert first["id"] != second["id"]
    # 新建即启用
    assert service.status()["active"]["id"] == second["id"]
    assert len(service.list_profiles()) == 2

    service.activate(first["id"])
    assert service.status()["active"]["id"] == first["id"]

    service.rename(first["id"], "改名后")
    names = {p["id"]: p["name"] for p in service.list_profiles()}
    assert names[first["id"]] == "改名后"

    service.remove(first["id"])
    status = service.status()
    assert [p["id"] for p in status["profiles"]] == [second["id"]]
    # 移除活动 profile 后没有活动授权
    assert status["has_active"] is False


@dpapi_only
def test_ciphertext_contains_no_plaintext(service):
    created = service.create_profile("账户", API_KEY, SECRET_KEY, PASSPHRASE, verify=False)
    blob = (service.cred_dir / f"{created['id']}.bin").read_bytes()
    for plain in (API_KEY, SECRET_KEY, PASSPHRASE):
        assert plain.encode() not in blob
    # 元数据文件同样不得含明文密钥
    meta_text = service.meta_path.read_text(encoding="utf-8")
    assert SECRET_KEY not in meta_text and PASSPHRASE not in meta_text
    assert API_KEY not in meta_text
    assert json.loads(meta_text)["active"] == created["id"]


@dpapi_only
def test_active_credentials_and_remove_wipes(service):
    created = service.create_profile("账户", API_KEY, SECRET_KEY, PASSPHRASE, verify=False)
    creds = service.active_credentials()
    assert creds["api_key"] == API_KEY
    assert creds["secret_key"] == SECRET_KEY
    assert creds["passphrase"] == PASSPHRASE
    assert service.has_active_profile() is True

    secret_path = service.cred_dir / f"{created['id']}.bin"
    service.remove(created["id"])
    assert not secret_path.exists()
    assert service.active_credentials() is None
    assert service.has_active_profile() is False


def test_activate_missing_profile_raises(service):
    with pytest.raises(CredentialError):
        service.activate("nope")


# ─── 免责声明与跳过 ──────────────────────────────────
def test_disclaimer_and_skip(service):
    service.accept_disclaimer()
    status = service.status()
    assert status["disclaimer"]["accepted"] is True
    assert status["disclaimer"]["accepted_at"]

    service.skip_credentials()
    status = service.status()
    assert status["skipped_credentials"] is True
    # 跳过后本次安装不再弹首次引导
    assert status["first_run_pending"] is False


def test_first_run_route_dismiss(tmp_path, monkeypatch):
    """关闭按钮走 /dismiss：状态立即变为已处理，路由与前端约定一致。"""
    from app.routes import credentials as credential_routes

    service = CredentialService(
        root=str(tmp_path / "data"), install_root=str(tmp_path / "install")
    )
    monkeypatch.setattr(credential_routes, "credential_service", service)
    assert credential_routes.credential_status()["first_run_pending"] is True

    result = credential_routes.dismiss_first_run()
    assert result["ok"] is True
    assert result["status"]["first_run_pending"] is False


def test_first_run_pending_is_per_install(tmp_path):
    root = tmp_path / "data"
    install = tmp_path / "install"
    service = CredentialService(root=str(root), install_root=str(install))
    assert service.status()["first_run_pending"] is True

    service.mark_first_run_handled()
    assert service.status()["first_run_pending"] is False

    # 重启只是新进程，安装目录标记仍在 → 不再弹出
    restarted = CredentialService(root=str(root), install_root=str(install))
    assert restarted.status()["first_run_pending"] is False

    # 卸载重装（安装目录被清空）→ 再次出现一次
    (install / FIRST_RUN_MARKER).unlink()
    reinstalled = CredentialService(root=str(root), install_root=str(install))
    assert reinstalled.status()["first_run_pending"] is True
