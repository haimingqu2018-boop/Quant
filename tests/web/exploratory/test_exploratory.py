"""探索性测试：边界值、错误处理、快速交互。"""

from __future__ import annotations

import json

import httpx
import pytest


@pytest.mark.exploratory
class TestBoundaryValues:
    """边界值测试 — 特殊字符账户名、极端查询参数。"""

    SPECIAL_NAMES = [
        "",           # 空字符串
        " ",          # 空格
        "' OR 1=1 --",  # SQL 注入尝试
        "<script>alert(1)</script>",  # XSS 尝试
        "a" * 200,    # 超长字符串
    ]

    @pytest.mark.parametrize("name", SPECIAL_NAMES)
    async def test_special_account_name_returns_valid_response(
        self, api_client: httpx.AsyncClient, name: str
    ):
        """特殊字符账户名返回合法状态码（200/307/400/404/422），不崩溃。"""
        resp = await api_client.get(
            f"/api/accounts/{name}", follow_redirects=False
        )
        assert resp.status_code in (200, 307, 400, 404, 422), (
            f"name={name!r} returned unexpected {resp.status_code}"
        )
        # 响应体应该能解析（不崩溃）— 跳过重定向（body 通常为空）
        if resp.status_code not in (301, 302, 307, 308):
            try:
                resp.json()
            except json.JSONDecodeError:
                pytest.fail(f"name={name!r} returned non-JSON body: {resp.text[:200]}")

    @pytest.mark.parametrize(
        "endpoint,params",
        [
            ("/api/accounts", {"limit": -1}),
            ("/api/accounts", {"limit": 999999}),
            ("/api/data/symbols", {"limit": -1}),
            ("/api/data/symbols", {"limit": 999999}),
            ("/api/securities", {"limit": -1}),
            ("/api/securities", {"limit": 999999}),
        ],
    )
    async def test_extreme_query_params(
        self, api_client: httpx.AsyncClient, endpoint: str, params: dict
    ):
        """极端查询参数返回合法状态码，不崩溃。"""
        resp = await api_client.get(endpoint, params=params)
        assert resp.status_code in (200, 400, 422), (
            f"{endpoint} params={params} returned {resp.status_code}"
        )


@pytest.mark.exploratory
class TestErrorHandling:
    """错误处理测试 — 确保 API 错误以 JSON 返回。"""

    async def test_api_error_returns_json_not_html(
        self, api_client: httpx.AsyncClient
    ):
        """API 端点错误返回 JSON 而非 HTML。"""
        resp = await api_client.get("/api/accounts/nonexistent_account_xyz")
        # 可能是 404 或 200 with error field
        ct = resp.headers.get("content-type", "")
        if resp.status_code >= 400:
            assert "json" in ct.lower() or "json" in resp.text[:100].lower(), (
                f"Error response has content-type={ct!r}, body={resp.text[:200]}"
            )

    @pytest.mark.parametrize(
        "method,endpoint",
        [
            ("DELETE", "/api/accounts"),
            ("PATCH", "/api/data/health"),
            ("PUT", "/api/config"),
        ],
    )
    async def test_invalid_method_returns_error(
        self, api_client: httpx.AsyncClient, method: str, endpoint: str
    ):
        """无效 HTTP 方法返回 404 或 405。"""
        resp = await api_client.request(method, endpoint)
        assert resp.status_code in (404, 405, 400, 501), (
            f"{method} {endpoint} returned {resp.status_code}"
        )

    async def test_malformed_json_body(
        self, api_client: httpx.AsyncClient
    ):
        """畸形 JSON body 返回错误而非崩溃。"""
        resp = await api_client.post(
            "/api/accounts/paper1/reconfigure",
            content=b"not json at all {{{",
            headers={"content-type": "application/json"},
        )
        assert resp.status_code in (400, 422, 200), (
            f"Malformed JSON returned {resp.status_code}"
        )
        # 如果是 200，应该包含 error 字段
        if resp.status_code == 200:
            data = resp.json()
            assert "error" in data or "status" in data


@pytest.mark.exploratory
class TestRapidInteraction:
    """快速交互测试 — Tab 快速切换无 JS 错误。"""

    async def test_rapid_tab_switching(self, browser_page):
        """账户详情页快速切换 7 个 Tab 三次，无 JS 错误。"""
        await browser_page.goto(
            "http://127.0.0.1:8000/accounts/paper1",
            wait_until="domcontentloaded",
        )
        await browser_page.wait_for_timeout(800)

        # 记录初始错误数
        initial_errors = len(getattr(browser_page, "_console_errors", []))

        # 账户详情页 tab 按钮选择器
        tabs = await browser_page.query_selector_all(".tab-nav button")
        if not tabs:
            pytest.skip("No tab elements found on account detail page")

        assert len(tabs) >= 5, f"Expected at least 5 tabs, got {len(tabs)}"

        # 快速切换 3 轮
        for _ in range(3):
            for tab in tabs:
                try:
                    await tab.click()
                    await browser_page.wait_for_timeout(50)
                except Exception:
                    pass  # Tab 可能不可见或已禁用

        await browser_page.wait_for_timeout(500)

        # 检查新增的关键 JS 错误
        all_errors = getattr(browser_page, "_console_errors", [])
        new_errors = all_errors[initial_errors:]
        critical = [e for e in new_errors if "TypeError" in e or "ReferenceError" in e]
        assert not critical, f"Rapid tab switching caused critical errors: {critical}"
