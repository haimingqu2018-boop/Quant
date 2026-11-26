"""账户列表页 UI 测试。

覆盖页面加载、导航结构、账户链接展示与点击跳转。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class TestAccountsListPage:
    """账户列表页基础 UI 验证。"""

    async def test_page_loads_without_js_errors(
        self, browser_page, base_url
    ):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, (
            f"Console errors: {page._console_errors}"
        )

    async def test_page_title_contains_accounts(
        self, browser_page, base_url
    ):
        """页面标题包含 '账户'。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        title = await page.title()
        assert "账户" in title, f"Title was: {title}"

    async def test_account_links_present(
        self, browser_page, base_url, test_accounts
    ):
        """每个测试账户的链接都存在。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        for name in test_accounts:
            link = page.locator(f'a[href="/accounts/{name}"]')
            count = await link.count()
            assert count >= 1, (
                f"Link for account '{name}' not found on page"
            )

    async def test_sidebar_navigation_present(
        self, browser_page, base_url
    ):
        """侧边栏导航可见。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        sidebar = page.locator(".sidebar-nav")
        await sidebar.wait_for(state="visible")
        assert await sidebar.is_visible()

    async def test_click_account_navigates_to_detail(
        self, browser_page, base_url, test_accounts
    ):
        """点击账户链接导航到详情页。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)

        first_account = test_accounts[0]
        link = page.locator(f'a[href="/accounts/{first_account}"]')
        await link.click()
        await page.wait_for_timeout(1000)

        h1 = page.locator("h1")
        h1_text = await h1.first.inner_text()
        assert first_account in h1_text, (
            f"Expected '{first_account}' in h1, got: {h1_text}"
        )

    async def test_topbar_navigation_present(
        self, browser_page, base_url
    ):
        """顶部导航可见且包含至少 4 个链接。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        topbar = page.locator(".topbar-nav")
        await topbar.wait_for(state="visible")
        links = topbar.locator("a")
        count = await links.count()
        assert count >= 4, (
            f"Expected >= 4 topbar links, got {count}"
        )
