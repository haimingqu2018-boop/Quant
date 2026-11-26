"""仪表盘 API 测试（依赖的 ops 域 API）。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.api


class TestDashboardAPI:
    """仪表盘依赖的 API 测试。"""

    async def test_alerts_api(self, api_client):
        """GET /api/ops/alerts 返回 200。"""
        resp = await api_client.get("/api/ops/alerts")
        assert resp.status_code == 200

    async def test_stages_api(self, api_client):
        """GET /api/ops/stages 返回 200。"""
        resp = await api_client.get("/api/ops/stages")
        assert resp.status_code == 200

    async def test_system_info_api(self, api_client):
        """GET /api/ops/system-info 返回 200。"""
        resp = await api_client.get("/api/ops/system-info")
        assert resp.status_code == 200

    async def test_accounts_summary_api(self, api_client):
        """GET /api/accounts 返回账户列表。"""
        resp = await api_client.get("/api/accounts")
        assert resp.status_code == 200
        data = resp.json()
        assert "accounts" in data

    async def test_data_health_api(self, api_client):
        """GET /api/data/health 返回 200。"""
        resp = await api_client.get("/api/data/health")
        assert resp.status_code == 200
