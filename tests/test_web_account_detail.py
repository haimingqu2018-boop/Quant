"""账户详情页 Playwright 自动化测试。"""

import asyncio
import json
from playwright.async_api import async_playwright, expect

BASE_URL = "http://127.0.0.1:8000"


async def test_account_detail():
    """测试账户详情页的所有功能。"""
    print("=" * 60)
    print("账户详情页自动化测试")
    print("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, channel="chrome")
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
        )
        page = await context.new_page()

        # 收集控制台错误
        console_errors = []
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

        # 收集网络请求错误
        network_errors = []
        page.on("requestfailed", lambda req: network_errors.append(f"{req.method} {req.url}: {req.failure}"))

        results = {
            "page_load": False,
            "summary_cards": False,
            "tab_switching": False,
            "data_loading": False,
            "js_errors": [],
            "network_errors": [],
            "tests_passed": 0,
            "tests_failed": 0,
        }

        try:
            # ============================================================
            # 测试 1: 页面加载
            # ============================================================
            print("\n[测试 1] 页面加载...")
            await page.goto(f"{BASE_URL}/accounts/paper1", wait_until="networkidle")
            await page.wait_for_timeout(2000)  # 等待 JavaScript 执行

            # 检查页面标题
            title = await page.title()
            assert "paper1" in title, f"页面标题不包含账户名: {title}"
            print(f"  [OK] 页面标题: {title}")

            # 检查账户名显示
            h1 = await page.text_content("h1")
            assert h1 and "paper1" in h1, f"H1 不包含账户名: {h1}"
            print(f"  [OK] 账户名显示: {h1}")

            results["page_load"] = True
            results["tests_passed"] += 1
            print("  [OK] 页面加载成功")

            # ============================================================
            # 测试 2: 摘要卡片数据
            # ============================================================
            print("\n[测试 2] 摘要卡片数据...")

            # 等待数据加载完成
            await page.wait_for_selector("#card-nav", timeout=5000)
            await page.wait_for_timeout(1000)

            nav_text = await page.text_content("#card-nav")
            equity_text = await page.text_content("#card-equity")
            cash_text = await page.text_content("#card-cash")
            positions_text = await page.text_content("#card-positions")

            print(f"  净值: {nav_text}")
            print(f"  权益: {equity_text}")
            print(f"  现金: {cash_text}")
            print(f"  持仓: {positions_text}")

            # 验证数据不是默认的 "-"（paper1 已经有数据了）
            assert nav_text != "-", "净值卡片仍显示默认值 '-'"
            assert nav_text != "加载中...", "净值卡片仍在加载中"
            results["summary_cards"] = True
            results["tests_passed"] += 1
            print("  [OK] 摘要卡片数据加载成功")

            # ============================================================
            # 测试 3: Tab 切换
            # ============================================================
            print("\n[测试 3] Tab 切换...")

            tabs = [
                ("概览", "tab-overview"),
                ("配置", "tab-config"),
                ("风控", "tab-risk"),
                ("净值走势", "tab-nav"),
                ("日志", "tab-journal"),
                ("风险报告", "tab-risk-report"),
                ("执行统计", "tab-exec-stats"),
            ]

            for tab_name, panel_id in tabs:
                # 点击 tab 按钮
                button = page.locator(f"button:text-is('{tab_name}')")
                await button.click()
                await page.wait_for_timeout(500)

                # 验证 tab 面板可见
                panel = page.locator(f"#{panel_id}")
                is_visible = await panel.is_visible()
                assert is_visible, f"Tab '{tab_name}' 面板不可见"

                # 验证按钮有 active 类
                has_active = "active" in (await button.get_attribute("class") or "")
                assert has_active, f"Tab '{tab_name}' 按钮没有 active 类"

                print(f"  [OK] Tab '{tab_name}' 切换成功")

            results["tab_switching"] = True
            results["tests_passed"] += 1
            print("  [OK] 所有 Tab 切换正常")

            # ============================================================
            # 测试 4: 配置 Tab 数据
            # ============================================================
            print("\n[测试 4] 配置 Tab 数据...")

            # 切换到配置 Tab
            await page.locator("button:text-is('配置')").click()
            await page.wait_for_timeout(500)

            # 检查配置显示区域
            config_html = await page.inner_html("#config-display")
            assert "账户名" in config_html, "配置区域缺少'账户名'"
            assert "策略类型" in config_html, "配置区域缺少'策略类型'"
            assert "调仓频率" in config_html, "配置区域缺少'调仓频率'"

            print(f"  [OK] 配置数据已加载")
            results["data_loading"] = True
            results["tests_passed"] += 1

            # ============================================================
            # 测试 5: 概览 Tab 快速操作
            # ============================================================
            print("\n[测试 5] 概览 Tab 快速操作...")

            await page.locator("button:text-is('概览')").click()
            await page.wait_for_timeout(500)

            # 检查快速操作按钮（在概览 Tab 内查找）
            ticket_link = page.locator("#tab-overview a:text-is('调仓清单')")
            assert await ticket_link.is_visible(), "调仓清单链接不可见"

            actions_link = page.locator("#tab-overview a:text-is('推进 / 导入成交')")
            assert await actions_link.is_visible(), "账户操作链接不可见"

            verify_btn = page.locator("button:text-is('核对历史')")
            assert await verify_btn.is_visible(), "核对历史按钮不可见"

            print("  [OK] 快速操作按钮正常")
            results["tests_passed"] += 1

            # ============================================================
            # 测试 6: 推进功能
            # ============================================================
            print("\n[测试 6] 推进功能 (API 测试)...")

            # 通过 API 测试推进
            response = await page.evaluate("""
                async () => {
                    const resp = await fetch('/api/accounts/paper1/step', {method: 'POST'});
                    return await resp.json();
                }
            """)

            print(f"  推进结果: {json.dumps(response, ensure_ascii=False)}")
            assert response.get("status") == "ok", f"推进失败: {response.get('error')}"
            assert response.get("nav") is not None, "推进后净值为空"
            assert response.get("equity") is not None, "推进后权益为空"
            print(f"  [OK] 推进成功 - 净值: {response['nav']}, 权益: {response['equity']}")
            results["tests_passed"] += 1

            # ============================================================
            # 测试 7: 侧边栏导航
            # ============================================================
            print("\n[测试 7] 侧边栏导航...")

            sidebar_links = await page.query_selector_all(".sidebar-nav a")
            assert len(sidebar_links) >= 3, f"侧边栏链接数量不足: {len(sidebar_links)}"

            for link in sidebar_links:
                text = await link.text_content()
                href = await link.get_attribute("href")
                print(f"  [OK] {text} -> {href}")

            results["tests_passed"] += 1

            # ============================================================
            # 测试 8: 账户列表页
            # ============================================================
            print("\n[测试 8] 账户列表页...")

            await page.goto(f"{BASE_URL}/accounts", wait_until="networkidle")
            await page.wait_for_timeout(1000)

            # 检查账户列表
            account_links = await page.query_selector_all("a[href*='/accounts/']")
            assert len(account_links) > 0, "账户列表为空"
            print(f"  [OK] 账户数量: {len(account_links)}")

            # 点击 paper1 进入详情
            paper1_link = page.locator("a[href='/accounts/paper1']")
            if await paper1_link.count() > 0:
                await paper1_link.click()
                await page.wait_for_load_state("networkidle")
                h1 = await page.text_content("h1")
                assert "paper1" in (h1 or ""), "从列表点击进入详情失败"
                print("  [OK] 列表点击进入详情成功")

            results["tests_passed"] += 1

        except Exception as e:
            results["tests_failed"] += 1
            print(f"\n  [FAIL] 测试失败: {e}")

        finally:
            # 收集错误信息
            results["js_errors"] = console_errors
            results["network_errors"] = network_errors

            await browser.close()

        # ============================================================
        # 输出测试报告
        # ============================================================
        print("\n" + "=" * 60)
        print("测试报告")
        print("=" * 60)
        print(f"通过: {results['tests_passed']}")
        print(f"失败: {results['tests_failed']}")
        print(f"页面加载: {'[OK]' if results['page_load'] else '[FAIL]'}")
        print(f"摘要卡片: {'[OK]' if results['summary_cards'] else '[FAIL]'}")
        print(f"Tab切换:  {'[OK]' if results['tab_switching'] else '[FAIL]'}")
        print(f"数据加载: {'[OK]' if results['data_loading'] else '[FAIL]'}")

        if results["js_errors"]:
            print(f"\nJavaScript 错误 ({len(results['js_errors'])}):")
            for err in results["js_errors"][:5]:
                print(f"  - {err}")

        if results["network_errors"]:
            print(f"\n网络错误 ({len(results['network_errors'])}):")
            for err in results["network_errors"][:5]:
                print(f"  - {err}")

        print("=" * 60)

        if results["tests_failed"] == 0 and not results["js_errors"]:
            print("[OK] 全部测试通过！")
            return True
        else:
            print("[FAIL] 存在测试失败或 JavaScript 错误")
            return False


if __name__ == "__main__":
    success = asyncio.run(test_account_detail())
    exit(0 if success else 1)
