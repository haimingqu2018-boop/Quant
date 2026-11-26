"""Web 测试全局 fixtures。

提供浏览器上下文、API 客户端、测试账户等共享资源。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from playwright.async_api import async_playwright

BASE_URL = "http://127.0.0.1:8000"
TEST_ACCOUNTS = ["paper1", "Test1"]
SCREENSHOT_DIR = Path(__file__).parent / "reports" / "screenshots"


@pytest.fixture(scope="session")
def base_url() -> str:
    return BASE_URL


@pytest.fixture(scope="session")
def test_accounts() -> list[str]:
    return TEST_ACCOUNTS


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
async def api_client(base_url: str):
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        yield client


@pytest.fixture
async def browser_page():
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, channel="chrome")
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
        )
        page = await context.new_page()
        console_errors: list[str] = []
        page.on("console", lambda msg: (
            console_errors.append(msg.text) if msg.type == "error" else None
        ))
        page.on("pageerror", lambda err: console_errors.append(str(err)))
        page._console_errors = console_errors
        yield page
        await browser.close()


@pytest.fixture
async def account_state(api_client: httpx.AsyncClient):
    async def _get(name: str) -> dict:
        resp = await api_client.get(f"/api/accounts/{name}")
        return resp.json()
    return _get
