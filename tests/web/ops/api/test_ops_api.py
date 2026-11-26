"""运维域 API 测试。

覆盖运维域的所有 API 端点：
- GET /api/ops/alerts — 告警列表
- POST /api/ops/alerts/{index}/ack — 确认告警
- GET /api/ops/stages — 阶段
- GET /api/ops/settings/universe — 标的池设置
- GET /api/ops/settings/costs — 费率设置
- GET /api/ops/settings/risk — 风控设置
- GET /api/ops/system-info — 系统信息
- GET /api/ops/daily-log — 日志
- POST /api/ops/pre-market — 盘前
- GET /api/ops/control — 控制状态
"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.api


@pytest.mark.api
class TestAlertsAPI:
    """告警相关 API 测试。"""

    async def test_alerts_list_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/alerts 返回 200。"""
        resp = await api_client.get("/api/ops/alerts")
        assert resp.status_code == 200

    async def test_alerts_list_structure(self, api_client: httpx.AsyncClient):
        """告警列表响应结构正确。"""
        resp = await api_client.get("/api/ops/alerts")
        data = resp.json()
        assert "alerts" in data
        # 可能返回 error（如导入失败），但 alerts 总是存在
        assert isinstance(data["alerts"], list)

    async def test_alerts_ack_returns_200(self, api_client: httpx.AsyncClient):
        """POST /api/ops/alerts/{index}/ack 返回 200。"""
        resp = await api_client.post("/api/ops/alerts/0/ack")
        assert resp.status_code == 200

    async def test_alerts_ack_structure(self, api_client: httpx.AsyncClient):
        """确认告警响应结构正确。"""
        resp = await api_client.post("/api/ops/alerts/0/ack")
        data = resp.json()
        assert "status" in data
        assert "index" in data


@pytest.mark.api
class TestStagesAPI:
    """运行阶段 API 测试。"""

    async def test_stages_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/stages 返回 200。"""
        resp = await api_client.get("/api/ops/stages")
        assert resp.status_code == 200

    async def test_stages_structure(self, api_client: httpx.AsyncClient):
        """阶段列表响应结构正确。"""
        resp = await api_client.get("/api/ops/stages")
        data = resp.json()
        assert "stages" in data
        # 可能返回 error（如编码问题），但 stages 总是存在
        assert isinstance(data["stages"], list)


@pytest.mark.api
class TestSettingsAPI:
    """系统设置 API 测试。"""

    async def test_universe_settings_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/settings/universe 返回 200。"""
        resp = await api_client.get("/api/ops/settings/universe")
        assert resp.status_code == 200

    async def test_universe_settings_structure(self, api_client: httpx.AsyncClient):
        """标的池设置响应结构正确。"""
        resp = await api_client.get("/api/ops/settings/universe")
        data = resp.json()
        # 可能返回标的池内容或错误
        assert "symbols" in data or "error" in data
        if "symbols" in data:
            assert "benchmark" in data
            assert isinstance(data["symbols"], list)

    async def test_costs_settings_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/settings/costs 返回 200。"""
        resp = await api_client.get("/api/ops/settings/costs")
        assert resp.status_code == 200

    async def test_costs_settings_structure(self, api_client: httpx.AsyncClient):
        """费率设置响应结构正确。"""
        resp = await api_client.get("/api/ops/settings/costs")
        data = resp.json()
        assert "fees" in data or "error" in data
        if "fees" in data:
            assert "slippage_rate" in data

    async def test_risk_settings_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/settings/risk 返回 200。"""
        resp = await api_client.get("/api/ops/settings/risk")
        assert resp.status_code == 200

    async def test_risk_settings_structure(self, api_client: httpx.AsyncClient):
        """风控设置响应结构正确。"""
        resp = await api_client.get("/api/ops/settings/risk")
        data = resp.json()
        assert "trading_enabled" in data or "error" in data
        if "trading_enabled" in data:
            assert "max_order_amount" in data


@pytest.mark.api
class TestSystemInfoAPI:
    """系统信息 API 测试。"""

    async def test_system_info_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/system-info 返回 200。"""
        resp = await api_client.get("/api/ops/system-info")
        assert resp.status_code == 200

    async def test_system_info_structure(self, api_client: httpx.AsyncClient):
        """系统信息响应结构正确。"""
        resp = await api_client.get("/api/ops/system-info")
        data = resp.json()
        assert "version" in data
        assert "python" in data
        assert "project_root" in data


@pytest.mark.api
class TestDailyLogAPI:
    """每日日志 API 测试。"""

    async def test_daily_log_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/daily-log 返回 200。"""
        resp = await api_client.get("/api/ops/daily-log")
        assert resp.status_code == 200

    async def test_daily_log_structure(self, api_client: httpx.AsyncClient):
        """日志响应结构正确。"""
        resp = await api_client.get("/api/ops/daily-log")
        data = resp.json()
        assert "runs" in data or "error" in data
        if "runs" in data:
            assert "count" in data
            assert isinstance(data["runs"], list)


@pytest.mark.api
class TestPreMarketAPI:
    """盘前检查 API 测试。"""

    async def test_pre_market_returns_200(self, api_client: httpx.AsyncClient):
        """POST /api/ops/pre-market 返回 200。"""
        resp = await api_client.post("/api/ops/pre-market")
        assert resp.status_code == 200

    async def test_pre_market_structure(self, api_client: httpx.AsyncClient):
        """盘前检查响应结构正确。"""
        resp = await api_client.post("/api/ops/pre-market")
        data = resp.json()
        assert "checks" in data or "error" in data
        if "checks" in data:
            assert "needs_action" in data
            assert isinstance(data["checks"], list)


@pytest.mark.api
class TestControlAPI:
    """控制状态 API 测试。"""

    async def test_control_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/ops/control 返回 200。"""
        resp = await api_client.get("/api/ops/control")
        assert resp.status_code == 200

    async def test_control_structure(self, api_client: httpx.AsyncClient):
        """控制状态响应结构正确。"""
        resp = await api_client.get("/api/ops/control")
        data = resp.json()
        assert "master_enabled" in data or "error" in data
        if "master_enabled" in data:
            assert "stages" in data
            assert "accounts" in data
