"""账户域 Risk / Execution-stats API 测试。"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.api
class TestRisk:
    """GET /api/accounts/{name}/risk 风险报告端点测试。"""

    async def test_returns_200(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """基础请求返回 200。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/risk")
        assert resp.status_code == 200

    async def test_response_structure(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """响应包含 snapshot 或 error。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/risk")
        data = resp.json()
        assert "snapshot" in data or "error" in data

    async def test_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.get("/api/accounts/nonexistent_account_xyz/risk")
        data = resp.json()
        assert "error" in data


@pytest.mark.api
class TestExecutionStats:
    """GET /api/accounts/{name}/execution-stats 成交质量统计端点测试。"""

    async def test_returns_200(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """基础请求返回 200。"""
        resp = await api_client.get(
            f"/api/accounts/{test_accounts[0]}/execution-stats"
        )
        assert resp.status_code == 200

    async def test_response_structure(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """响应包含 status 或 error。"""
        resp = await api_client.get(
            f"/api/accounts/{test_accounts[0]}/execution-stats"
        )
        data = resp.json()
        assert "status" in data or "error" in data

    async def test_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.get(
            "/api/accounts/nonexistent_account_xyz/execution-stats"
        )
        data = resp.json()
        assert "error" in data
