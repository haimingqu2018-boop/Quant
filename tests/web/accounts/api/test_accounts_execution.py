"""账户域 Fills / Fills-None / Cash-flow API 测试。"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.api
class TestImportFills:
    """POST /api/accounts/{name}/fills 成交导入端点测试。"""

    async def test_no_file_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """没有上传文件返回 error 或 422。"""
        resp = await api_client.post(f"/api/accounts/{test_accounts[0]}/fills")
        # 可能返回 200 + error JSON，也可能返回 422 校验错误
        assert resp.status_code in (200, 422)
        if resp.status_code == 200:
            data = resp.json()
            assert data.get("status") == "error" or "error" in data

    async def test_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_account_xyz/fills",
            files={"file": ("test.csv", b"dummy", "text/csv")},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("status") == "error" or "error" in data


@pytest.mark.api
class TestFillsNone:
    """POST /api/accounts/{name}/fills-none 无成交确认端点测试。"""

    async def test_basic_request_returns_200(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """基础请求返回 200。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/fills-none", json={}
        )
        assert resp.status_code == 200

    async def test_response_structure(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """响应包含 status 或 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/fills-none", json={}
        )
        data = resp.json()
        assert "status" in data or "error" in data

    async def test_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_account_xyz/fills-none", json={}
        )
        data = resp.json()
        assert "error" in data


@pytest.mark.api
class TestCashFlow:
    """POST /api/accounts/{name}/cash-flow 资金进出端点测试。"""

    async def test_empty_params_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """deposit=0 且 adjust=0 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/cash-flow",
            json={"deposit": 0, "adjust": 0},
        )
        data = resp.json()
        assert "error" in data

    async def test_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_account_xyz/cash-flow",
            json={"deposit": 10000},
        )
        data = resp.json()
        assert "error" in data
