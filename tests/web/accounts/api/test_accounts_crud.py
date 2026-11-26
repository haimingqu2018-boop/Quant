"""账户域 API CRUD 测试。

覆盖 GET /api/accounts（列表）、GET /api/accounts/{name}（详情）、
POST /api/accounts（创建）三个端点的基本行为。
"""

from __future__ import annotations

import time

import httpx
import pytest


@pytest.mark.api
class TestListAccounts:
    """GET /api/accounts 列表端点测试。"""

    async def test_returns_200(self, api_client: httpx.AsyncClient):
        """返回 200 状态码。"""
        resp = await api_client.get("/api/accounts")
        assert resp.status_code == 200

    async def test_response_structure(self, api_client: httpx.AsyncClient):
        """响应体包含 accounts 列表。"""
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        assert "accounts" in data
        assert isinstance(data["accounts"], list)

    async def test_account_fields(self, api_client: httpx.AsyncClient, test_accounts: list[str]):
        """每个账户包含 name, mode, strategy, initial_cash, state 字段。"""
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        assert len(data["accounts"]) > 0
        required_fields = {"name", "mode", "strategy", "initial_cash", "state"}
        for account in data["accounts"]:
            assert required_fields.issubset(account.keys()), f"缺少字段: {required_fields - account.keys()}"

    async def test_contains_test_accounts(self, api_client: httpx.AsyncClient, test_accounts: list[str]):
        """列表包含已知的测试账户。"""
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        account_names = {a["name"] for a in data["accounts"]}
        for expected in test_accounts:
            assert expected in account_names, f"缺少测试账户: {expected}"


@pytest.mark.api
class TestGetAccountDetail:
    """GET /api/accounts/{name} 详情端点测试。"""

    async def test_returns_200(self, api_client: httpx.AsyncClient, test_accounts: list[str]):
        """返回 200 状态码。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}")
        assert resp.status_code == 200

    async def test_response_structure(self, api_client: httpx.AsyncClient, test_accounts: list[str]):
        """响应体包含 name, config, state, nav, equity, positions。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}")
        data = resp.json()
        required_fields = {"name", "config", "state", "nav", "equity", "positions"}
        assert required_fields.issubset(data.keys()), f"缺少字段: {required_fields - data.keys()}"

    async def test_config_fields(self, api_client: httpx.AsyncClient, test_accounts: list[str]):
        """config 包含 strategy, universe, costs, name, mode, initial_cash。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}")
        data = resp.json()
        config = data.get("config", {})
        required_config_fields = {"strategy", "universe", "costs", "name", "mode", "initial_cash"}
        assert required_config_fields.issubset(config.keys()), f"config 缺少字段: {required_config_fields - config.keys()}"

    async def test_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.get("/api/accounts/nonexistent_account_xyz")
        data = resp.json()
        assert "error" in data
        assert "不存在" in data["error"]


@pytest.mark.api
class TestCreateAccount:
    """POST /api/accounts 创建端点测试。"""

    async def test_missing_name_returns_error(self, api_client: httpx.AsyncClient):
        """缺少 name 返回 error。"""
        resp = await api_client.post("/api/accounts", json={"mode": "paper"})
        data = resp.json()
        assert "error" in data
        assert "name" in data["error"].lower() or "缺少" in data["error"]

    async def test_empty_body_returns_error(self, api_client: httpx.AsyncClient):
        """空请求体返回 error。"""
        resp = await api_client.post("/api/accounts", json={})
        data = resp.json()
        assert "error" in data

    async def test_response_time(self, api_client: httpx.AsyncClient):
        """响应时间 < 5s。"""
        start = time.monotonic()
        resp = await api_client.post("/api/accounts", json={"mode": "paper"})
        elapsed = time.monotonic() - start
        assert elapsed < 5.0, f"响应时间过长: {elapsed:.2f}s"
