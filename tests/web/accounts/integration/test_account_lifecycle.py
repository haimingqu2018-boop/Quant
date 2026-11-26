"""账户域集成测试 — 完整生命周期 + 跨端点数据一致性。

验证账户从列表到详情、推进、历史、核对、风险、统计的完整流程，
以及列表端点与详情端点之间的数据一致性。
"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.integration
class TestAccountLifecycle:
    """账户完整生命周期集成测试。

    按顺序调用 7 个端点，验证每一步的响应结构和基本语义。
    """

    async def test_full_lifecycle_flow(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """列表 → 详情 → 推进 → 历史 → 核对 → 风险 → 统计 完整流程。"""
        name = test_accounts[0]

        # 1. GET /api/accounts — 列表中包含测试账户
        resp = await api_client.get("/api/accounts")
        assert resp.status_code == 200
        data = resp.json()
        assert "accounts" in data
        account_names = {a["name"] for a in data["accounts"]}
        assert name in account_names, f"测试账户 {name} 不在列表中"

        # 2. GET /api/accounts/{name} — 详情包含 config 和 state
        resp = await api_client.get(f"/api/accounts/{name}")
        assert resp.status_code == 200
        detail = resp.json()
        assert "config" in detail, "详情缺少 config"
        assert "state" in detail, "详情缺少 state"

        # 3. POST /api/accounts/{name}/step — 推进返回 status 和 date
        resp = await api_client.post(f"/api/accounts/{name}/step")
        assert resp.status_code == 200
        step_data = resp.json()
        assert "status" in step_data, "step 缺少 status"
        assert "date" in step_data, "step 缺少 date"
        assert step_data["status"] in ("ok", "error"), (
            f"step status 应为 ok/error，实际: {step_data['status']}"
        )

        # 4. GET /api/accounts/{name}/nav-history — 净值历史列表存在
        resp = await api_client.get(f"/api/accounts/{name}/nav-history")
        assert resp.status_code == 200
        nav_data = resp.json()
        assert "nav" in nav_data, "nav-history 缺少 nav"
        assert isinstance(nav_data["nav"], list), "nav 应为列表"

        # 5. POST /api/accounts/{name}/verify — 核对返回 ok 或 error
        resp = await api_client.post(f"/api/accounts/{name}/verify")
        assert resp.status_code == 200
        verify_data = resp.json()
        assert "ok" in verify_data or "error" in verify_data, (
            "verify 应包含 ok 或 error"
        )

        # 6. GET /api/accounts/{name}/risk — 风险报告返回 200
        resp = await api_client.get(f"/api/accounts/{name}/risk")
        assert resp.status_code == 200

        # 7. GET /api/accounts/{name}/execution-stats — 执行统计返回 200
        resp = await api_client.get(f"/api/accounts/{name}/execution-stats")
        assert resp.status_code == 200


@pytest.mark.integration
class TestCrossEndpointConsistency:
    """跨端点数据一致性测试。

    比较列表端点和详情端点对同一账户的状态数据是否一致。
    """

    async def test_last_day_consistency(
        self, api_client: httpx.AsyncClient, test_accounts: list[str]
    ):
        """列表和详情的 last_day 应一致（如果两者都有）。"""
        name = test_accounts[0]

        # 1. 从列表获取状态
        resp = await api_client.get("/api/accounts")
        list_data = resp.json()
        list_account = next(
            (a for a in list_data["accounts"] if a["name"] == name), None
        )
        assert list_account is not None, f"列表中找不到 {name}"
        list_state = list_account.get("state", {})
        list_last_day = list_state.get("last_day")

        # 2. 从详情获取状态
        resp = await api_client.get(f"/api/accounts/{name}")
        detail_data = resp.json()
        detail_state = detail_data.get("state", {})
        detail_last_day = detail_state.get("last_day")

        # 3. 比较（只在两者都有值时断言）
        if list_last_day is not None and detail_last_day is not None:
            assert list_last_day == detail_last_day, (
                f"last_day 不一致: 列表={list_last_day}, 详情={detail_last_day}"
            )
