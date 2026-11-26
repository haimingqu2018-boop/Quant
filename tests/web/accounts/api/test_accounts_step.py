"""账户域 Step/Verify/Rebase API 测试。

覆盖 POST /api/accounts/{name}/step（推进）、
POST /api/accounts/{name}/verify（核对）、
POST /api/accounts/{name}/rebase（重定基）三个端点的基本行为。
"""

from __future__ import annotations

import time

import httpx
import pytest


@pytest.mark.api
class TestStepAccount:
    """POST /api/accounts/{name}/step 推进端点测试。"""

    async def test_step_returns_status_and_date(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """推进返回 status 和 date 字段。"""
        resp = await api_client.post(f"/api/accounts/{test_accounts[0]}/step")
        assert resp.status_code == 200
        data = resp.json()
        assert "status" in data
        assert "date" in data
        assert data["status"] in ("ok", "error")

    async def test_step_ok_includes_nav_and_equity(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """推进成功时返回 nav 和 equity。"""
        resp = await api_client.post(f"/api/accounts/{test_accounts[0]}/step")
        data = resp.json()
        if data["status"] == "ok":
            assert "nav" in data
            assert "equity" in data

    async def test_step_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.post("/api/accounts/nonexistent_account_xyz/step")
        data = resp.json()
        assert data.get("status") == "error" or "error" in data

    async def test_step_response_time(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """响应时间 < 30s（涉及行情数据加载）。"""
        start = time.monotonic()
        resp = await api_client.post(f"/api/accounts/{test_accounts[0]}/step")
        elapsed = time.monotonic() - start
        assert elapsed < 30.0, f"响应时间过长: {elapsed:.2f}s"
        assert resp.status_code == 200


@pytest.mark.api
class TestVerifyAccount:
    """POST /api/accounts/{name}/verify 核对端点测试。"""

    async def test_verify_returns_ok_or_mismatches(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """核对返回 ok 字段，成功时含 mismatches 列表。"""
        resp = await api_client.post(f"/api/accounts/{test_accounts[0]}/verify")
        assert resp.status_code == 200
        data = resp.json()
        assert "ok" in data
        if data.get("ok") is False and "error" not in data:
            assert "mismatches" in data
            assert isinstance(data["mismatches"], list)

    async def test_verify_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.post("/api/accounts/nonexistent_account_xyz/verify")
        data = resp.json()
        assert "error" in data or data.get("ok") is False


@pytest.mark.api
class TestRebaseAccount:
    """POST /api/accounts/{name}/rebase 重定基端点测试。"""

    async def test_missing_reason_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """缺少 reason 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/rebase", json={}
        )
        data = resp.json()
        assert "error" in data

    async def test_empty_reason_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """空 reason 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/rebase", json={"reason": ""}
        )
        data = resp.json()
        assert "error" in data

    async def test_rebase_nonexistent_account(self, api_client: httpx.AsyncClient):
        """不存在的账户返回 error。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_account_xyz/rebase",
            json={"reason": "测试重定基"},
        )
        data = resp.json()
        assert "error" in data
