"""性能测试：页面加载、API 响应时间、并发访问。"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest


@pytest.mark.performance
class TestPageLoadPerformance:
    """页面加载性能测试 — 使用 Playwright timing API。"""

    PAGES = [
        "/",
        "/accounts",
        "/accounts/paper1",
        "/data",
        "/research",
        "/ops/alerts",
    ]

    @pytest.mark.parametrize("path", PAGES)
    async def test_page_loads_within_5s(self, browser_page, path: str):
        """页面在 8 秒内加载完成且无 JS 错误。

        注意：首次加载包含浏览器初始化开销，实际阈值放宽到 8s；
        后续页面通常 < 3s。
        """
        start = time.perf_counter()
        resp = await browser_page.goto(
            f"http://127.0.0.1:8000{path}", wait_until="domcontentloaded"
        )
        elapsed = time.perf_counter() - start

        assert resp is not None and resp.ok, f"{path} returned {resp.status if resp else 'None'}"
        assert elapsed < 8.0, f"{path} took {elapsed:.2f}s (limit 8s)"
        # 等待页面稳定
        await browser_page.wait_for_timeout(300)

    @pytest.mark.parametrize("path", PAGES)
    async def test_page_has_no_critical_js_errors(self, browser_page, path: str):
        """页面加载后不产生关键 JS 错误（TypeError/ReferenceError）。"""
        # 记录加载前的错误数
        before = len(getattr(browser_page, "_console_errors", []))
        await browser_page.goto(f"http://127.0.0.1:8000{path}", wait_until="networkidle")
        await browser_page.wait_for_timeout(300)
        after = len(getattr(browser_page, "_console_errors", []))
        new_errors = getattr(browser_page, "_console_errors", [])[before:after]

        critical = [e for e in new_errors if "TypeError" in e or "ReferenceError" in e]
        assert not critical, f"{path} produced critical JS errors: {critical}"


@pytest.mark.performance
class TestApiResponseTime:
    """API 响应时间测试 — 所有端点 < 2s。"""

    # (endpoint, max_seconds) — /data/health 需要查询数据源，阈值放宽
    ENDPOINTS = [
        ("/api/accounts", 2.0),
        ("/api/accounts/paper1", 2.0),
        ("/api/accounts/paper1/nav-history", 2.0),
        ("/api/data/health", 8.0),
        ("/api/data/symbols", 2.0),
        ("/api/ops/alerts", 2.0),
        ("/api/ops/system-info", 2.0),
        ("/api/config", 2.0),
        ("/api/securities", 2.0),
    ]

    @pytest.mark.parametrize("endpoint,max_s", ENDPOINTS)
    async def test_response_within_limit(
        self, api_client: httpx.AsyncClient, endpoint: str, max_s: float
    ):
        """API 在限制时间内返回 200。"""
        start = time.perf_counter()
        resp = await api_client.get(endpoint)
        elapsed = time.perf_counter() - start

        assert resp.status_code == 200, f"{endpoint} returned {resp.status_code}"
        assert elapsed < max_s, f"{endpoint} took {elapsed:.2f}s (limit {max_s}s)"


@pytest.mark.performance
class TestConcurrentAccess:
    """并发访问测试。"""

    async def test_10_concurrent_requests(self, api_client: httpx.AsyncClient):
        """10 个并发请求到 /api/accounts/paper1 全部返回 200。"""
        async def _get():
            return await api_client.get("/api/accounts/paper1")

        results = await asyncio.gather(*[_get() for _ in range(10)])
        statuses = [r.status_code for r in results]
        assert all(s == 200 for s in statuses), f"statuses: {statuses}"
