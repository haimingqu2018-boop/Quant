"""账户域 Config/Cash/Position API 测试。

覆盖 POST /api/accounts/{name}/reconfigure（配置调整）、
GET /api/accounts/{name}/cashflow（现金流水）、
GET /api/accounts/{name}/nav-history（净值历史）、
POST /api/accounts/{name}/position-adjust（持仓修正）、
POST /api/accounts/{name}/reconcile（对账）五个端点的基本行为。
"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.api
class TestReconfigureAccount:
    """POST /api/accounts/{name}/reconfigure 配置调整端点测试。"""

    async def test_missing_reason_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """缺少 reason 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/reconfigure",
            json={"lookback": 20},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200

    async def test_empty_reason_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """空 reason 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/reconfigure",
            json={"reason": "", "lookback": 20},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200

    async def test_no_changes_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """有 reason 但没有指定任何修改项返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/reconfigure",
            json={"reason": "测试调整"},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200

    async def test_nonexistent_account_returns_error(
        self, api_client: httpx.AsyncClient
    ):
        """不存在的账户返回 error。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_account_xyz/reconfigure",
            json={"reason": "测试调整", "lookback": 20},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200


@pytest.mark.api
class TestCashflow:
    """GET /api/accounts/{name}/cashflow 现金流水端点测试。"""

    async def test_returns_200(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """返回 200 状态码。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/cashflow")
        assert resp.status_code == 200

    async def test_response_structure(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """响应体包含 entries 和 count 字段，或包含 error。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/cashflow")
        data = resp.json()
        # 可能有 entries/count，也可能有 error
        assert "entries" in data or "error" in data
        if "entries" in data:
            assert "count" in data
            assert isinstance(data["entries"], list)
            assert isinstance(data["count"], int)

    async def test_nonexistent_account(
        self, api_client: httpx.AsyncClient
    ):
        """不存在的账户返回 200 且包含空 entries 或 error。"""
        resp = await api_client.get("/api/accounts/nonexistent_account_xyz/cashflow")
        assert resp.status_code == 200
        data = resp.json()
        # 不存在的账户应该返回空 entries
        assert "entries" in data or "error" in data
        if "entries" in data:
            assert data["entries"] == [] or data["count"] == 0


@pytest.mark.api
class TestNavHistory:
    """GET /api/accounts/{name}/nav-history 净值历史端点测试。"""

    async def test_returns_200(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """返回 200 状态码。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/nav-history")
        assert resp.status_code == 200

    async def test_response_structure(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """响应体包含 nav 列表和 count 字段。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/nav-history")
        data = resp.json()
        assert "nav" in data
        assert "count" in data
        assert isinstance(data["nav"], list)
        assert isinstance(data["count"], int)

    async def test_entry_fields(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """每个条目包含 date 和 value 字段。"""
        resp = await api_client.get(f"/api/accounts/{test_accounts[0]}/nav-history")
        data = resp.json()
        if data["nav"]:  # 如果有数据
            for entry in data["nav"][:5]:  # 只检查前5条
                assert "date" in entry
                assert "value" in entry

    async def test_limit_parameter(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """limit 参数限制返回条目数量。"""
        resp = await api_client.get(
            f"/api/accounts/{test_accounts[0]}/nav-history",
            params={"limit": 5},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["nav"]) <= 5
        assert data["count"] <= 5

    async def test_nonexistent_account(
        self, api_client: httpx.AsyncClient
    ):
        """不存在的账户返回空列表。"""
        resp = await api_client.get("/api/accounts/nonexistent_account_xyz/nav-history")
        assert resp.status_code == 200
        data = resp.json()
        assert "nav" in data
        assert data["nav"] == []
        assert data["count"] == 0


@pytest.mark.api
class TestPositionAdjust:
    """POST /api/accounts/{name}/position-adjust 持仓修正端点测试。"""

    async def test_missing_reason_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """缺少 reason 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/position-adjust",
            json={"positions": [{"symbol": "510300.SH", "quantity": 1000}]},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200

    async def test_empty_reason_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """空 reason 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/position-adjust",
            json={
                "reason": "",
                "positions": [{"symbol": "510300.SH", "quantity": 1000}],
            },
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200

    async def test_empty_positions_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """空 positions 返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/position-adjust",
            json={"reason": "测试持仓修正"},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200

    async def test_empty_positions_list_returns_error(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """空 positions 列表返回 error。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/position-adjust",
            json={"reason": "测试持仓修正", "positions": []},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200


@pytest.mark.api
class TestReconcile:
    """POST /api/accounts/{name}/reconcile 对账端点测试。"""

    async def test_basic_reconcile_returns_200(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """基础对账请求返回 200 状态码。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/reconcile",
            json={"cash": 10000.0, "positions": []},
        )
        assert resp.status_code == 200

    async def test_reconcile_response_structure(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """对账响应包含 status 或 error 字段。"""
        resp = await api_client.post(
            f"/api/accounts/{test_accounts[0]}/reconcile",
            json={"cash": 10000.0, "positions": []},
        )
        data = resp.json()
        assert "status" in data or "error" in data

    async def test_reconcile_nonexistent_account(
        self, api_client: httpx.AsyncClient
    ):
        """不存在的账户返回 error。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_account_xyz/reconcile",
            json={"cash": 10000.0, "positions": []},
        )
        data = resp.json()
        assert "error" in data
        assert resp.status_code == 200
