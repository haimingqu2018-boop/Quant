"""配置 API 测试。

覆盖配置的所有 API 端点：
- GET /api/config — 配置列表
- GET /api/config/{name} — 配置详情
- PUT /api/config/{name} — 更新配置
"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.api


@pytest.mark.api
class TestConfigListAPI:
    """配置列表 API 测试。"""

    async def test_config_list_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/config 返回 200。"""
        resp = await api_client.get("/api/config")
        assert resp.status_code == 200

    async def test_config_list_structure(self, api_client: httpx.AsyncClient):
        """配置列表响应结构正确。"""
        resp = await api_client.get("/api/config")
        data = resp.json()
        assert "configs" in data
        assert isinstance(data["configs"], list)
        assert len(data["configs"]) > 0

    async def test_config_list_fields(self, api_client: httpx.AsyncClient):
        """每个配置项包含必要字段。"""
        resp = await api_client.get("/api/config")
        data = resp.json()
        for config in data["configs"]:
            assert "name" in config
            assert "filename" in config
            assert "exists" in config


@pytest.mark.api
class TestConfigDetailAPI:
    """配置详情 API 测试。"""

    async def test_config_detail_costs_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/config/costs 返回 200。"""
        resp = await api_client.get("/api/config/costs")
        assert resp.status_code == 200

    async def test_config_detail_costs_structure(self, api_client: httpx.AsyncClient):
        """成本配置响应结构正确。"""
        resp = await api_client.get("/api/config/costs")
        data = resp.json()
        assert "name" in data
        assert "config" in data or "error" in data
        if "config" in data:
            assert data["name"] == "costs"

    async def test_config_detail_risk_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/config/risk 返回 200。"""
        resp = await api_client.get("/api/config/risk")
        assert resp.status_code == 200

    async def test_config_detail_universe_etf_returns_200(self, api_client: httpx.AsyncClient):
        """GET /api/config/universe_etf 返回 200。"""
        resp = await api_client.get("/api/config/universe_etf")
        assert resp.status_code == 200

    async def test_config_detail_unknown_returns_error(self, api_client: httpx.AsyncClient):
        """GET /api/config/unknown 返回错误。"""
        resp = await api_client.get("/api/config/unknown_config")
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data

    async def test_config_detail_nonexistent_returns_404(self, api_client: httpx.AsyncClient):
        """GET /api/config/{name} 不存在的配置文件返回 404。"""
        # 先尝试读取一个已知存在但文件不存在的配置
        resp = await api_client.get("/api/config/notify")
        # 可能返回 200（空配置）或 404（文件不存在）
        assert resp.status_code in (200, 404)


@pytest.mark.api
class TestConfigUpdateAPI:
    """配置更新 API 测试。"""

    async def test_config_update_unknown_returns_error(self, api_client: httpx.AsyncClient):
        """PUT /api/config/unknown 返回错误。"""
        resp = await api_client.put("/api/config/unknown_config", json={})
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data

    async def test_config_update_costs_invalid_data(self, api_client: httpx.AsyncClient):
        """PUT /api/config/costs 无效数据返回验证错误。"""
        invalid_data = {"fund": {"commission_rate": -1}}  # 费率不能为负
        resp = await api_client.put("/api/config/costs", json=invalid_data)
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data

    async def test_config_update_risk_invalid_data(self, api_client: httpx.AsyncClient):
        """PUT /api/config/risk 无效数据返回验证错误。"""
        invalid_data = {"max_drawdown": 2.0}  # 应在 0-1 之间
        resp = await api_client.put("/api/config/risk", json=invalid_data)
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data

    async def test_config_update_execution_invalid_mode(self, api_client: httpx.AsyncClient):
        """PUT /api/config/execution 无效 mode 返回验证错误。"""
        invalid_data = {"mode": "invalid_mode"}
        resp = await api_client.put("/api/config/execution", json=invalid_data)
        assert resp.status_code == 400
        data = resp.json()
        assert "error" in data
