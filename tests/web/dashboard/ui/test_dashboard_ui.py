"""仪表盘 UI 测试。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class TestDashboardUI:
    """仪表盘页面 UI 测试。"""

    async def test_page_loads(self, browser_page, base_url):
        """页面加载无错误。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'总览'。"""
        page = browser_page
        await page.goto(f"{base_url}/")
        title = await page.title()
        assert "总览" in title, f"Title was: {title}"

    async def test_topbar_present(self, browser_page, base_url):
        """顶部导航栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        topbar = page.locator(".topbar")
        assert await topbar.is_visible()

    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        sidebar = page.locator("aside.sidebar")
        assert await sidebar.is_visible()

    async def test_main_content_not_empty(self, browser_page, base_url):
        """主内容区域不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0

    async def test_status_cards_present(self, browser_page, base_url):
        """状态卡片区域存在。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        cards = page.locator("#status-cards")
        assert await cards.is_visible()

    async def test_h1_contains_overview(self, browser_page, base_url):
        """h1 标题包含'总览'。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        h1 = page.locator("h1")
        text = await h1.first.inner_text()
        assert "总览" in text, f"h1 was: {text}"
