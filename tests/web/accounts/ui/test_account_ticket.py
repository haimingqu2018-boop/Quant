"""账户调仓清单页 UI 测试。

覆盖页面加载、标题、侧边栏导航。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class TestAccountTicketPage:
    """账户调仓清单页基础 UI 验证。"""

    async def test_page_loads_without_js_errors(
        self, browser_page, base_url, test_accounts
    ):
        """页面加载无 JS 错误。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{account}/ticket", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, (
            f"Console errors: {page._console_errors}"
        )

    async def test_page_title_contains_account_name_or_keyword(
        self, browser_page, base_url, test_accounts
    ):
        """页面标题包含账户名或 '调仓' 关键字。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{account}/ticket", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        title = await page.title()
        assert account in title or "调仓" in title, (
            f"Title was: {title}"
        )

    async def test_sidebar_navigation_present(
        self, browser_page, base_url, test_accounts
    ):
        """侧边栏导航可见。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{account}/ticket", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        sidebar = page.locator(".sidebar-nav")
        await sidebar.wait_for(state="visible")
        assert await sidebar.is_visible()
