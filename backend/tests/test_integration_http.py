"""CI 集成测试：需要本地 uvicorn 已启动（OKE_CI_BASE_URL）。

本地离线跑 `pytest backend/tests` 时自动跳过，不影响离线用例。
覆盖：/health、监控快照、分析、多周期、绩效风险、凭证只读状态。
"""
import os

import pytest
import requests

BASE = os.getenv("OKE_CI_BASE_URL", "").rstrip("/")
TOKEN = os.getenv("OKE_CI_TOKEN", "")

pytestmark = pytest.mark.skipif(
    not BASE, reason="需要 OKE_CI_BASE_URL 指向已启动的本机服务"
)


def _get(path: str, timeout: int = 60):
    headers = {"x-oke-token": TOKEN} if TOKEN else {}
    return requests.get(f"{BASE}{path}", headers=headers, timeout=timeout)


def test_health_contract():
    response = _get("/health", timeout=10)
    assert response.status_code == 200
    data = response.json()
    assert data.get("status") == "ok"
    assert data.get("version")
    assert data.get("db", {}).get("ok") is True


def test_monitor_snapshot_contract():
    response = _get("/api/monitor/snapshot", timeout=15)
    assert response.status_code == 200
    data = response.json()
    for key in ("watch_items", "prices", "signals", "updated_at"):
        assert key in data
    assert isinstance(data["watch_items"], list)


def test_analysis_contract():
    """行情不可用时允许 503，但结构必须可解释。"""
    response = _get("/api/analysis/BTC-USDT")
    assert response.status_code in (200, 503)
    data = response.json()
    if response.status_code == 200:
        assert any(key in data for key in ("direction", "score", "price"))
    else:
        assert data.get("detail")


def test_mtf_contract():
    response = _get("/api/v3/mtf", timeout=30)
    assert response.status_code == 200
    assert isinstance(response.json(), (dict, list))


def test_performance_risk_contract():
    response = _get("/api/v3/performance/risk", timeout=30)
    assert response.status_code == 200
    data = response.json()
    assert "sample" in data and "r" in data and "cost" in data


def test_credentials_readonly_status():
    response = _get("/api/v3/credentials", timeout=15)
    assert response.status_code == 200
    data = response.json()
    assert {"has_active", "profiles", "storage", "disclaimer"} <= set(data)
    assert data["has_active"] is False
    assert data["profiles"] == []


def test_private_endpoints_require_token():
    response = requests.get(f"{BASE}/api/v3/account/status", timeout=10)
    assert response.status_code == 403
