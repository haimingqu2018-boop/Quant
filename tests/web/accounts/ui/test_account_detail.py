"""账户详情页 UI 测试 — 7 Tab 全覆盖。

覆盖页面加载、摘要卡片、7 个 Tab 切换、配置字段、快速操作、风控 Tab、侧边栏。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


class TestAccountDetailPage:
    """账户详情页 UI 验证。"""

    async def test_page_loads_without_js_errors(
        self, browser_page, base_url, test_accounts
    ):
        """页面加载无 JS 错误。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)
        assert len(page._console_errors) == 0, (
            f"Console errors: {page._console_errors}"
        )

    async def test_summary_cards_show_data(
        self, browser_page, base_url, test_accounts
    ):
        """摘要卡片显示数据（非加载中）。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)

        card_nav = page.locator("#card-nav")
        card_cash = page.locator("#card-cash")

        nav_text = await card_nav.inner_text()
        cash_text = await card_cash.inner_text()

        assert nav_text != "加载中...", "card-nav still showing loading"
        assert cash_text != "加载中...", "card-cash still showing loading"

    async def test_all_7_tabs_switchable(
        self, browser_page, base_url, test_accounts
    ):
        """所有 7 个 Tab 均可切换。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)

        tabs = [
            ("概览", "tab-overview"),
            ("配置", "tab-config"),
            ("风控", "tab-risk"),
            ("净值走势", "tab-nav"),
            ("日志", "tab-journal"),
            ("风险报告", "tab-risk-report"),
            ("执行统计", "tab-exec-stats"),
        ]

        for tab_text, panel_id in tabs:
            # Find the button by its text content
            button = page.locator(f".tab-nav button:text-is('{tab_text}')")
            await button.click()
            await page.wait_for_timeout(500)

            # Verify button has active class
            btn_class = await button.get_attribute("class") or ""
            assert "active" in btn_class, (
                f"Tab '{tab_text}' button missing 'active' class, got: {btn_class}"
            )

            # Verify panel is visible
            panel = page.locator(f"#{panel_id}")
            await panel.wait_for(state="visible")
            assert await panel.is_visible(), (
                f"Panel #{panel_id} not visible after clicking '{tab_text}'"
            )

    async def test_config_tab_shows_fields(
        self, browser_page, base_url, test_accounts
    ):
        """配置 Tab 显示账户名字段和策略相关内容。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)

        # Click config tab
        config_btn = page.locator(".tab-nav button:text-is('配置')")
        await config_btn.click()
        await page.wait_for_timeout(500)

        config_display = page.locator("#config-display")
        await config_display.wait_for(state="visible")
        config_text = await config_display.inner_text()

        assert "账户名" in config_text, (
            f"Config display missing '账户名', got: {config_text[:200]}"
        )
        # Check for strategy-related text (策略类型, 回看天数, etc.)
        has_strategy = any(
            keyword in config_text
            for keyword in ["策略", "回看", "调仓", "持有"]
        )
        assert has_strategy, (
            f"Config display missing strategy fields, got: {config_text[:200]}"
        )

    async def test_overview_quick_actions(
        self, browser_page, base_url, test_accounts
    ):
        """概览 Tab 包含快速操作链接和按钮。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)

        overview = page.locator("#tab-overview")
        await overview.wait_for(state="visible")

        # Check for 调仓清单 link
        ticket_link = overview.locator("a:text-is('调仓清单')")
        assert await ticket_link.count() >= 1, (
            "Overview missing '调仓清单' link"
        )

        # Check for 核对历史 button
        verify_btn = overview.locator("button:text-is('核对历史')")
        assert await verify_btn.count() >= 1, (
            "Overview missing '核对历史' button"
        )

    async def test_risk_tab_loads(
        self, browser_page, base_url, test_accounts
    ):
        """风控 Tab 可加载并可见。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)

        risk_btn = page.locator(".tab-nav button:text-is('风控')")
        await risk_btn.click()
        await page.wait_for_timeout(500)

        risk_panel = page.locator("#tab-risk")
        await risk_panel.wait_for(state="visible")
        assert await risk_panel.is_visible(), "Risk panel not visible"

    async def test_sidebar_links(
        self, browser_page, base_url, test_accounts
    ):
        """侧边栏至少有 3 个链接。"""
        page = browser_page
        account = test_accounts[0]
        await page.goto(
            f"{base_url}/accounts/{account}", wait_until="networkidle"
        )
        await page.wait_for_timeout(2000)

        sidebar = page.locator(".sidebar-nav")
        await sidebar.wait_for(state="visible")
        links = sidebar.locator("a")
        count = await links.count()
        assert count >= 3, (
            f"Expected >= 3 sidebar links, got {count}"
        )
