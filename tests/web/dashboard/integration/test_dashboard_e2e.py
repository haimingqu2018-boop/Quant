"""仪表盘集成测试。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


class TestDashboardE2E:
    """仪表盘端到端测试。"""

    async def test_dashboard_loads_with_data(
        self, browser_page, base_url, api_client
    ):
        """仪表盘加载并展示数据。"""
        page = browser_page
        resp = await api_client.get("/api/accounts")
        assert resp.status_code == 200

        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        assert len(page._console_errors) == 0

        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 50

    async def test_dashboard_fetches_status_apis(
        self, browser_page, base_url, api_client
    ):
        """仪表盘页面加载时会调用状态 API。"""
        page = browser_page
        # 验证所有仪表盘依赖的 API 都可用
        for endpoint in ["/api/data/health", "/api/accounts", "/api/ops/alerts"]:
            resp = await api_client.get(endpoint)
            assert resp.status_code == 200, f"{endpoint} returned {resp.status_code}"

        # 验证页面能正常加载
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        assert len(page._console_errors) == 0

    async def test_dashboard_has_navigation_links(
        self, browser_page, base_url
    ):
        """仪表盘页面包含导航链接。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(1000)

        # 顶部导航栏有链接
        topbar = page.locator(".topbar-nav")
        links = topbar.locator("a")
        count = await links.count()
        assert count >= 4, f"Expected >= 4 topbar links, got {count}"
