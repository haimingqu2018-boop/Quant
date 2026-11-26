# Web 测试维护指南

本文档介绍如何为量化 Web 系统添加新测试。

## 目录结构

```
tests/web/
├── conftest.py              # 全局 fixtures
├── pytest.ini               # pytest 配置
├── test_api.py              # 旧版 API 测试（保留）
├── test_web_ui.py           # 旧版 UI 测试（保留）
├── dashboard/               # 仪表盘域
│   ├── ui/
│   ├── api/
│   └── integration/
├── accounts/                # 账户域
│   ├── ui/
│   ├── api/
│   └── integration/
├── data/                    # 数据域
│   ├── ui/
│   └── api/
├── research/                # 研究域
│   ├── ui/
│   └── api/
├── ops/                     # 运维域
│   ├── ui/
│   └── api/
├── performance/             # 性能测试
└── exploratory/             # 探索性测试
```

## 命名约定

### 文件命名

- UI 测试：`test_<page_name>.py`（如 `test_account_detail.py`）
- API 测试：`test_<api_name>.py`（如 `test_accounts_crud.py`）
- 集成测试：`test_<feature>_e2e.py` 或 `test_<feature>_lifecycle.py`
- 性能测试：`test_performance.py`
- 探索性测试：`test_exploratory.py`

### 测试类命名

```python
class TestDashboardWidgets:  # PascalCase，描述测试对象
    """仪表盘组件测试。"""

class TestAccountAPI:
    """账户 API 测试。"""
```

### 测试函数命名

```python
async def test_page_loads_successfully(self, browser_page):
    """描述测试行为，使用动词开头。"""

async def test_api_returns_200(self, api_client):
    """API 返回 200 状态码。"""

async def test_form_validation_error(self, browser_page):
    """表单验证失败时显示错误信息。"""
```

## 添加新的页面测试

### 步骤 1：确定测试位置

根据页面所属域，选择对应目录：

- 仪表盘页面 → `tests/web/dashboard/ui/`
- 账户页面 → `tests/web/accounts/ui/`
- 数据页面 → `tests/web/data/ui/`
- 研究页面 → `tests/web/research/ui/`
- 运维页面 → `tests/web/ops/ui/`

### 步骤 2：创建测试文件

```python
"""新页面 UI 测试。"""

from __future__ import annotations

import pytest


@pytest.mark.ui
class TestNewPageUI:
    """新页面 UI 测试。"""

    PAGE_URL = "http://127.0.0.1:8000/new-page"

    async def test_page_loads(self, browser_page):
        """页面正常加载。"""
        resp = await browser_page.goto(self.PAGE_URL)
        assert resp is not None and resp.ok

    async def test_page_has_title(self, browser_page):
        """页面包含标题。"""
        await browser_page.goto(self.PAGE_URL)
        title = await browser_page.title()
        assert "量化" in title or "Quant" in title

    async def test_page_has_no_js_errors(self, browser_page):
        """页面无 JS 错误。"""
        errors_before = len(getattr(browser_page, "_console_errors", []))
        await browser_page.goto(self.PAGE_URL, wait_until="networkidle")
        errors_after = len(getattr(browser_page, "_console_errors", []))
        new_errors = getattr(browser_page, "_console_errors", [])[errors_before:errors_after]
        critical = [e for e in new_errors if "TypeError" in e or "ReferenceError" in e]
        assert not critical

    async def test_page_renders_content(self, browser_page):
        """页面渲染主要内容。"""
        await browser_page.goto(self.PAGE_URL)
        await browser_page.wait_for_timeout(300)
        # 检查关键元素
        content = await browser_page.content()
        assert "some-key-text" in content
```

### 步骤 3：添加标记

确保测试函数或类上有正确的 pytest marker：

- `@pytest.mark.ui` - UI 测试
- `@pytest.mark.api` - API 测试
- `@pytest.mark.integration` - 集成测试
- `@pytest.mark.performance` - 性能测试
- `@pytest.mark.exploratory` - 探索性测试

## 添加新的 API 测试

### 步骤 1：确定测试位置

根据 API 所属域，选择对应目录：

- 仪表盘 API → `tests/web/dashboard/api/`
- 账户 API → `tests/web/accounts/api/`
- 数据 API → `tests/web/data/api/`
- 研究 API → `tests/web/research/api/`
- 运维 API → `tests/web/ops/api/`

### 步骤 2：创建测试文件

```python
"""新 API 测试。"""

from __future__ import annotations

import httpx
import pytest


@pytest.mark.api
class TestNewAPI:
    """新 API 测试。"""

    ENDPOINT = "/api/new-endpoint"

    async def test_get_returns_200(self, api_client: httpx.AsyncClient):
        """GET 请求返回 200。"""
        resp = await api_client.get(self.ENDPOINT)
        assert resp.status_code == 200

    async def test_get_returns_json(self, api_client: httpx.AsyncClient):
        """GET 请求返回 JSON。"""
        resp = await api_client.get(self.ENDPOINT)
        data = resp.json()
        assert isinstance(data, (dict, list))

    async def test_get_returns_expected_fields(self, api_client: httpx.AsyncClient):
        """GET 请求返回预期字段。"""
        resp = await api_client.get(self.ENDPOINT)
        data = resp.json()
        assert "field1" in data
        assert "field2" in data

    async def test_post_creates_resource(self, api_client: httpx.AsyncClient):
        """POST 请求创建资源。"""
        payload = {"name": "test", "value": 42}
        resp = await api_client.post(self.ENDPOINT, json=payload)
        assert resp.status_code in (200, 201)
        data = resp.json()
        assert data["name"] == "test"

    async def test_invalid_request_returns_4xx(self, api_client: httpx.AsyncClient):
        """无效请求返回 4xx。"""
        resp = await api_client.post(self.ENDPOINT, json={})
        assert 400 <= resp.status_code < 500
```

## 测试数据约定

### 测试账户

项目使用以下测试账户（定义在 `conftest.py`）：

```python
TEST_ACCOUNTS = ["paper1", "Test1"]
```

- `paper1` - 主要的测试账户，包含完整的交易数据
- `Test1` - 辅助测试账户

### 测试数据原则

1. **不依赖生产数据**：测试应使用预定义的测试账户
2. **幂等性**：测试可以重复运行，不改变系统状态
3. **隔离性**：每个测试独立，不依赖其他测试的执行顺序
4. **可读性**：测试数据应具有明确的含义

### API 测试数据示例

```python
# 好的示例：清晰的测试数据
test_account_data = {
    "name": "paper1",
    "strategy": "momentum",
    "initial_capital": 1000000,
}

# 避免：含义不明的数据
bad_example = {
    "n": "p1",
    "s": "m",
    "c": 1000000,
}
```

## Fixtures 使用

### 全局 Fixtures（conftest.py）

```python
# 浏览器页面
async def test_example(self, browser_page):
    await browser_page.goto("http://127.0.0.1:8000/")

# API 客户端
async def test_api(self, api_client: httpx.AsyncClient):
    resp = await api_client.get("/api/accounts")

# 基础 URL
async def test_url(self, base_url: str):
    assert base_url == "http://127.0.0.1:8000"

# 测试账户列表
async def test_accounts(self, test_accounts: list[str]):
    assert "paper1" in test_accounts

# 账户状态查询
async def test_state(self, account_state):
    state = await account_state("paper1")
    assert state["name"] == "paper1"
```

### 创建自定义 Fixture

```python
# 在测试文件中或 conftest.py 中
@pytest.fixture
async def logged_in_page(browser_page):
    """已登录的浏览器页面。"""
    await browser_page.goto("http://127.0.0.1:8000/login")
    await browser_page.fill("#username", "test")
    await browser_page.fill("#password", "test")
    await browser_page.click("button[type=submit]")
    await browser_page.wait_for_url("**/dashboard")
    return browser_page
```

## 截图调试

测试失败时自动截图：

```python
async def test_with_screenshot(self, browser_page):
    await browser_page.goto("http://127.0.0.1:8000/accounts")
    # 截图保存到 tests/web/reports/screenshots/
    await browser_page.screenshot(path="tests/web/reports/screenshots/accounts.png")
```

## 运行新测试

```bash
# 运行单个文件
uv run pytest tests/web/accounts/ui/test_new_page.py -v

# 运行特定测试
uv run pytest tests/web/accounts/ui/test_new_page.py::TestNewPageUI::test_page_loads -v

# 运行特定标记
uv run pytest tests/web/ -v -m ui
```

## 代码质量检查

```bash
# 类型检查
uv run mypy tests/web/

# 格式化
uv run ruff format tests/web/

# Lint
uv run ruff check tests/web/
```

## 提交测试代码

```bash
git add tests/web/
git commit -m "feat(test): 添加新页面 UI 测试

- test_new_page.py: 测试页面加载、渲染、交互
- 覆盖主要用户场景

Co-Authored-By: Claude Code <noreply@anthropic.com>"
```

## 常见问题

### Q: 如何测试需要登录的页面？

A: 创建 `logged_in_page` fixture 或在测试中模拟登录流程。

### Q: 如何测试异步 API？

A: 使用 `api_client` fixture，它提供异步的 httpx.AsyncClient。

### Q: 如何处理测试中的等待？

A: 使用 Playwright 的 `wait_for_*` 方法：

```python
await browser_page.wait_for_selector(".data-loaded")
await browser_page.wait_for_timeout(500)  # 固定等待（不推荐）
await browser_page.wait_for_url("**/success")
```

### Q: 如何参数化测试？

A: 使用 `@pytest.mark.parametrize`：

```python
@pytest.mark.parametrize("path", ["/", "/accounts", "/data"])
async def test_page_loads(self, browser_page, path):
    resp = await browser_page.goto(f"http://127.0.0.1:8000{path}")
    assert resp.ok
```

## 更多信息

- [测试运行指南](./WEB_TEST_GUIDE.md)
- [pytest 文档](https://docs.pytest.org/)
- [Playwright Python 文档](https://playwright.dev/python/)
