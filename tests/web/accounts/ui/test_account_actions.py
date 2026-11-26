"""账户操作页 UI 测试。

覆盖页面加载、标题、页面内容。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class TestAccountActionsPage:
    """账户操作页基础 UI 验证。"""

    async def test_page_loads_without_js_errors(
        self, browser_page, base_url, test_accounts
    ):
        """页面加载无 JS 错误。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{account}/actions", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, (
            f"Console errors: {page._console_errors}"
        )

    async def test_page_title_contains_account_name_or_keyword(
        self, browser_page, base_url, test_accounts
    ):
        """页面标题包含账户名或 '操作' 关键字。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{account}/actions", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        title = await page.title()
        assert account in title or "操作" in title, (
            f"Title was: {title}"
        )

    async def test_page_has_substantial_content(
        self, browser_page, base_url, test_accounts
    ):
        """页面包含实质性内容（body 文本长度 > 100）。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{account}/actions", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        body_text = await page.locator("body").inner_text()
        assert len(body_text) > 100, (
            f"Body text too short: {len(body_text)} chars"
        )
