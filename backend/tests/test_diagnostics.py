"""崩溃日志与诊断包导出的离线自证。"""
import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.core import diagnostics  # noqa: E402
from app.core.redact import redact_filter  # noqa: E402


def test_environment_snapshot_has_versions_without_secrets():
    env = diagnostics.environment_snapshot()
    assert env["app_version"]
    assert env["python"]
    assert env["platform"]
    assert env["packages"]["fastapi"]
    text = json.dumps(env, ensure_ascii=False).lower()
    assert "api_key" not in text and "secret" not in text and "passphrase" not in text


def test_export_diagnostics_masks_secrets(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "DATA_DIR", tmp_path)
    monkeypatch.setattr(diagnostics, "CRASH_FILE", tmp_path / "crash.log")
    (tmp_path / "logs").mkdir()
    secret = "ABCDEF1234567890"
    redact_filter.register(secret)
    (tmp_path / "logs" / "app.log").write_text(f"key={secret}\n", encoding="utf-8")

    path = diagnostics.export_diagnostics()
    assert path.exists()
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {"environment.json", "config_summary.json", "app.log"} <= names
        log_text = z.read("app.log").decode("utf-8")
        assert secret not in log_text
        assert "ABCD****7890" in log_text
        config = json.loads(z.read("config_summary.json"))
        assert "private_read_api_key" not in config


def test_write_crash_appends_context(tmp_path, monkeypatch):
    monkeypatch.setattr(diagnostics, "DATA_DIR", tmp_path)
    monkeypatch.setattr(diagnostics, "CRASH_FILE", tmp_path / "crash.log")
    try:
        raise ValueError("boom-12345678")
    except ValueError:
        exc_type, exc, tb = sys.exc_info()
        diagnostics.write_crash(exc_type, exc, tb, context="unit-test")
    text = (tmp_path / "crash.log").read_text(encoding="utf-8")
    assert "未捕获异常" in text
    assert "ValueError: boom-12345678" in text
    assert "unit-test" in text
    assert diagnostics.environment_snapshot()["app_version"] in text
