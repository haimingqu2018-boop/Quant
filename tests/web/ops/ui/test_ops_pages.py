"""运维域 UI 测试。

覆盖运维域的 4 个页面：
- /ops/alerts — 告警
- /ops/stages — 阶段
- /ops/settings — 设置
- /ops/securities — 证券
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


@pytest.mark.ui
class TestOpsAlertsPage:
    """告警页面 UI 测试。"""

    async def test_page_loads_no_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/alerts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'告警'或'运维'。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/alerts")
        title = await page.title()
        assert "告警" in title or "运维" in title, f"Title was: {title}"

    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/alerts", wait_until="networkidle")
        sidebar = page.locator("aside.sidebar")
        assert await sidebar.is_visible()

    async def test_main_content_not_empty(self, browser_page, base_url):
        """主内容区域不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/alerts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0


@pytest.mark.ui
class TestOpsStagesPage:
    """阶段页面 UI 测试。"""

    async def test_page_loads_no_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/stages", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'日志'或'运维'或'阶段'。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/stages")
        title = await page.title()
        assert "日志" in title or "运维" in title or "阶段" in title, f"Title was: {title}"

    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/stages", wait_until="networkidle")
        sidebar = page.locator("aside.sidebar")
        assert await sidebar.is_visible()

    async def test_main_content_not_empty(self, browser_page, base_url):
        """主内容区域不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/stages", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0


@pytest.mark.ui
class TestOpsSettingsPage:
    """设置页面 UI 测试。"""

    async def test_page_loads_no_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/settings", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'设置'或'运维'。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/settings")
        title = await page.title()
        assert "设置" in title or "运维" in title, f"Title was: {title}"

    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/settings", wait_until="networkidle")
        sidebar = page.locator("aside.sidebar")
        assert await sidebar.is_visible()

    async def test_main_content_not_empty(self, browser_page, base_url):
        """主内容区域不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/settings", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0


@pytest.mark.ui
class TestOpsSecuritiesPage:
    """证券页面 UI 测试。"""

    async def test_page_loads_no_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/securities", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'证券'或'运维'。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/securities")
        title = await page.title()
        assert "证券" in title or "运维" in title, f"Title was: {title}"

    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/securities", wait_until="networkidle")
        sidebar = page.locator("aside.sidebar")
        assert await sidebar.is_visible()

    async def test_main_content_not_empty(self, browser_page, base_url):
        """主内容区域不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/ops/securities", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0
