"""数据域 UI 测试。"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class TestDataOverviewPage:
    """数据概览页面 UI 测试。"""

    async def test_page_loads_without_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/data", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_has_title(self, browser_page, base_url):
        """页面标题包含'数据概览'。"""
        page = browser_page
        await page.goto(f"{base_url}/data", wait_until="networkidle")
        title = await page.title()
        assert "数据" in title or "概览" in title, f"Title was: {title}"

    async def test_h1_contains_overview(self, browser_page, base_url):
        """h1 标题包含'数据概览'。"""
        page = browser_page
        await page.goto(f"{base_url}/data", wait_until="networkidle")
        h1 = page.locator("h1")
        text = await h1.first.inner_text()
        assert "数据概览" in text, f"h1 was: {text}"

    async def test_page_has_content(self, browser_page, base_url):
        """页面内容不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/data", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0

    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/data", wait_until="networkidle")
        sidebar = page.locator("aside.sidebar")
        assert await sidebar.is_visible()

    async def test_sidebar_nav_links(self, browser_page, base_url):
        """侧边栏导航链接存在。"""
        page = browser_page
        await page.goto(f"{base_url}/data", wait_until="networkidle")
        nav_links = page.locator("aside.sidebar a")
        count = await nav_links.count()
        assert count >= 4, f"Expected >= 4 nav links, got {count}"


class TestDataUpdatePage:
    """数据更新页面 UI 测试。"""

    async def test_page_loads_without_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/data/update", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_has_title(self, browser_page, base_url):
        """页面标题包含'数据更新'。"""
        page = browser_page
        await page.goto(f"{base_url}/data/update", wait_until="networkidle")
        title = await page.title()
        assert "数据" in title or "更新" in title, f"Title was: {title}"

    async def test_h1_contains_update(self, browser_page, base_url):
        """h1 标题包含'数据更新'。"""
        page = browser_page
        await page.goto(f"{base_url}/data/update", wait_until="networkidle")
        h1 = page.locator("h1")
        text = await h1.first.inner_text()
        assert "数据更新" in text, f"h1 was: {text}"

    async def test_page_has_content(self, browser_page, base_url):
        """页面内容不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/data/update", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0

    async def test_has_update_button(self, browser_page, base_url):
        """页面包含更新按钮。"""
        page = browser_page
        await page.goto(f"{base_url}/data/update", wait_until="networkidle")
        # 查找按钮（可能是 button 或带有按钮样式的元素）
        buttons = page.locator("button")
        count = await buttons.count()
        assert count > 0, "Expected at least one button"


class TestDataSymbolsPage:
    """标的管理页面 UI 测试。"""

    async def test_page_loads_without_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/data/symbols", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_has_title(self, browser_page, base_url):
        """页面标题包含'证券'或'标的'。"""
        page = browser_page
        await page.goto(f"{base_url}/data/symbols", wait_until="networkidle")
        title = await page.title()
        assert "数据" in title or "证券" in title or "标的" in title, f"Title was: {title}"

    async def test_h1_contains_symbols(self, browser_page, base_url):
        """h1 标题包含'证券'或'标的'。"""
        page = browser_page
        await page.goto(f"{base_url}/data/symbols", wait_until="networkidle")
        h1 = page.locator("h1")
        text = await h1.first.inner_text()
        assert "证券" in text or "标的" in text or "浏览" in text, f"h1 was: {text}"

    async def test_page_has_content(self, browser_page, base_url):
        """页面内容不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/data/symbols", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0

    async def test_has_table_or_list(self, browser_page, base_url):
        """页面包含表格或列表。"""
        page = browser_page
        await page.goto(f"{base_url}/data/symbols", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        # 查找 table 或带有列表样式的元素
        table = page.locator("table")
        table_count = await table.count()
        # 如果没 table，查找 grid 或 list
        if table_count == 0:
            grid = page.locator("[class*='grid'], [class*='list'], .card")
            grid_count = await grid.count()
            assert grid_count > 0, "Expected table or grid/list elements"
        else:
            assert table_count > 0


class TestDataCalendarPage:
    """交易日历页面 UI 测试。"""

    async def test_page_loads_without_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/data/calendar", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_has_title(self, browser_page, base_url):
        """页面标题包含'日历'。"""
        page = browser_page
        await page.goto(f"{base_url}/data/calendar", wait_until="networkidle")
        title = await page.title()
        assert "数据" in title or "日历" in title, f"Title was: {title}"

    async def test_h1_contains_calendar(self, browser_page, base_url):
        """h1 标题包含'交易日历'。"""
        page = browser_page
        await page.goto(f"{base_url}/data/calendar", wait_until="networkidle")
        h1 = page.locator("h1")
        text = await h1.first.inner_text()
        assert "交易日历" in text, f"h1 was: {text}"

    async def test_page_has_content(self, browser_page, base_url):
        """页面内容不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/data/calendar", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0

    async def test_has_calendar_ui(self, browser_page, base_url):
        """页面包含日历 UI 元素。"""
        page = browser_page
        await page.goto(f"{base_url}/data/calendar", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        # 查找日历相关的 UI 元素（table、grid、或带日期相关的元素）
        calendar_elements = page.locator("table, [class*='calendar'], [class*='grid']")
        count = await calendar_elements.count()
        assert count > 0, "Expected calendar UI elements"
