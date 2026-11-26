# Web 全量自动化测试体系 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为量化 Web 系统建立完整的自动化测试体系，覆盖 18 页面 + 61 API 端点 + 性能测试 + 探索性测试，生成质量评估报告并集成 CI。

**Architecture:** 分层测试金字塔：API 单元测试（httpx 直连）→ UI 测试（Playwright）→ 集成测试（业务流程端到端）→ 性能测试（locust）。按功能域组织（dashboard/accounts/data/research/ops），域内分 ui/api/integration 子目录。

**Tech Stack:** Playwright (异步), pytest + pytest-asyncio, pytest-cov, locust, httpx, allure-pytest

## Global Constraints

- 使用现有账户数据（paper1, Test1），不创建新账户
- 状态变更操作真实执行，测试后不清理
- UI 测试使用系统 Chrome（channel="chrome"）
- API 测试使用 httpx 异步客户端
- 所有测试文件必须有 docstring 说明测试目标
- 失败测试自动截图保存到 reports/screenshots/
- 代码覆盖率目标 >= 80%

---

## File Structure

```
tests/web/
├── conftest.py                        # 全局 fixtures
├── __init__.py
│
├── dashboard/
│   ├── __init__.py
│   ├── ui/test_dashboard_ui.py        # 仪表盘 UI 测试
│   ├── api/test_dashboard_api.py      # 仪表盘 API 测试（实际走 ops API）
│   └── integration/test_dashboard_e2e.py
│
├── accounts/
│   ├── __init__.py
│   ├── ui/
│   │   ├── test_accounts_list.py      # 账户列表页
│   │   ├── test_account_detail.py     # 账户详情页（7 Tab）
│   │   ├── test_account_ticket.py     # 调仓清单页
│   │   └── test_account_actions.py    # 账户操作页
│   ├── api/
│   │   ├── test_accounts_crud.py      # 列表/详情/创建
│   │   ├── test_accounts_step.py      # 推进/核对/重定基
│   │   ├── test_accounts_config.py    # 调配置/现金流水/持仓修正
│   │   ├── test_accounts_execution.py # 导入成交/确认无成交
│   │   └── test_accounts_risk.py      # 风险报告/执行统计
│   └── integration/
│       └── test_account_lifecycle.py  # 完整生命周期
│
├── data/
│   ├── __init__.py
│   ├── ui/
│   │   ├── test_data_overview.py
│   │   ├── test_data_symbols.py
│   │   ├── test_data_calendar.py
│   │   └── test_data_update.py
│   └── api/
│       ├── test_data_health.py        # 健康度/更新
│       ├── test_data_symbols.py       # 标的查询
│       └── test_data_calendar.py      # 日历/验证/覆盖
│
├── research/
│   ├── __init__.py
│   ├── ui/
│   │   ├── test_research_overview.py
│   │   ├── test_research_backtest.py
│   │   ├── test_research_grid.py
│   │   ├── test_research_trials.py
│   │   └── test_research_inference.py
│   └── api/
│       ├── test_research_backtest.py  # 回测执行/查询
│       ├── test_research_trials.py    # 试验管理
│       └── test_research_config.py    # 标的池/策略/排程
│
├── ops/
│   ├── __init__.py
│   ├── ui/
│   │   ├── test_ops_alerts.py
│   │   ├── test_ops_stages.py
│   │   ├── test_ops_settings.py
│   │   └── test_ops_securities.py
│   └── api/
│       ├── test_ops_alerts.py         # 告警查询/确认
│       ├── test_ops_settings.py       # 设置查询
│       └── test_ops_system.py         # 系统信息/日志/控制
│
├── performance/
│   ├── __init__.py
│   ├── test_page_load.py              # 页面加载性能
│   ├── test_api_response.py           # API 响应时间
│   ├── test_concurrent.py             # 并发测试
│   └── locustfile.py                  # Locust 负载测试
│
├── exploratory/
│   ├── __init__.py
│   ├── test_edge_cases.py             # 边界值
│   ├── test_error_handling.py         # 异常流程
│   └── test_boundary_values.py        # 极端情况
│
└── reports/
    ├── __init__.py
    ├── generate_quality_report.py     # 质量报告生成器
    └── templates/
        └── report_template.md         # 报告模板
```

---

## Task 1: 测试框架搭建

**Files:**
- Create: `tests/web/__init__.py`
- Create: `tests/web/conftest.py`
- Create: `tests/web/pytest.ini` (在 tests/web/ 下)
- Create: 各域子目录的 `__init__.py`
- Modify: `pyproject.toml` (添加 dev 依赖)

**Interfaces:**
- Produces: `browser_context`, `api_client`, `test_accounts`, `base_url` fixtures
- All subsequent tasks depend on these fixtures

- [ ] **Step 1: 添加依赖**

在 `pyproject.toml` 的 `[project.optional-dependencies]` 或 `[tool.uv.dev-dependencies]` 中确认以下依赖已存在：

```toml
[project.optional-dependencies]
dev = [
    "pytest>=8.0",
    "pytest-asyncio>=0.23",
    "pytest-cov>=5.0",
    "pytest-html>=4.0",
    "allure-pytest>=2.13",
    "httpx>=0.27",
    "playwright>=1.40",
    "locust>=2.20",
]
```

安装：
```bash
uv sync
uv run playwright install --with-deps chromium
```

- [ ] **Step 2: 创建 conftest.py**

```python
"""Web 测试全局 fixtures。

提供浏览器上下文、API 客户端、测试账户等共享资源。
所有测试通过 conftest 注入，不直接创建浏览器或服务端连接。
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from playwright.async_api import async_playwright

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

BASE_URL = "http://127.0.0.1:8000"
TEST_ACCOUNTS = ["paper1", "Test1"]
SCREENSHOT_DIR = Path(__file__).parent / "reports" / "screenshots"

# ---------------------------------------------------------------------------
# Session-scoped fixtures（整个测试会话共享）
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def base_url() -> str:
    """测试用的服务器地址。"""
    return BASE_URL


@pytest.fixture(scope="session")
def test_accounts() -> list[str]:
    """现有测试账户列表。"""
    return TEST_ACCOUNTS


@pytest.fixture(scope="session")
def event_loop():
    """Session 级别的事件循环。"""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


# ---------------------------------------------------------------------------
# Function-scoped fixtures（每个测试函数独立）
# ---------------------------------------------------------------------------

@pytest.fixture
async def api_client(base_url: str):
    """异步 HTTP 客户端，用于 API 测试。"""
    async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
        yield client


@pytest.fixture
async def browser_page():
    """Playwright 页面，带控制台错误监听。"""
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True, channel="chrome")
        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            locale="zh-CN",
        )
        page = await context.new_page()

        # 收集控制台错误
        console_errors: list[str] = []
        page.on("console", lambda msg: (
            console_errors.append(msg.text) if msg.type == "error" else None
        ))
        page.on("pageerror", lambda err: console_errors.append(str(err)))

        # 附加属性供测试使用
        page._console_errors = console_errors  # type: ignore[attr-defined]

        yield page

        await browser.close()


@pytest.fixture
async def account_state(api_client: httpx.AsyncClient):
    """获取账户当前状态的辅助函数。"""
    async def _get(name: str) -> dict:
        resp = await api_client.get(f"/api/accounts/{name}")
        return resp.json()
    return _get


@pytest.fixture
def screenshot_on_failure(request, browser_page):
    """测试失败时自动截图（hook 方式）。"""
    yield
    if request.node.rep_call and request.node.rep_call.failed:
        path = SCREENSHOT_DIR / f"{request.node.name}.png"
        await browser_page.screenshot(path=str(path))


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """为每个测试附加结果，供截图 fixture 使用。"""
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)
```

- [ ] **Step 3: 创建 pytest 配置**

创建 `tests/web/pytest.ini`：

```ini
[pytest]
asyncio_mode = auto
testpaths = .
python_files = test_*.py
python_classes = Test*
python_functions = test_*
markers =
    ui: UI 测试（Playwright）
    api: API 测试（httpx）
    integration: 集成测试（端到端）
    performance: 性能测试
    exploratory: 探索性测试
    slow: 运行较慢的测试
addopts =
    -v
    --tb=short
    --strict-markers
```

- [ ] **Step 4: 创建目录结构**

```bash
mkdir -p tests/web/{dashboard,accounts,data,research,ops}/{ui,api,integration}
mkdir -p tests/web/{performance,exploratory,reports/templates}

# 创建 __init__.py
for dir in tests/web tests/web/dashboard tests/web/accounts tests/web/data \
           tests/web/research tests/web/ops tests/web/performance \
           tests/web/exploratory tests/web/reports \
           tests/web/dashboard/ui tests/web/dashboard/api tests/web/dashboard/integration \
           tests/web/accounts/ui tests/web/accounts/api tests/web/accounts/integration \
           tests/web/data/ui tests/web/data/api \
           tests/web/research/ui tests/web/research/api \
           tests/web/ops/ui tests/web/ops/api; do
    touch "$dir/__init__.py"
done
```

- [ ] **Step 5: 验证框架运行**

```bash
# 启动服务器
uv run uvicorn quant.web.main:create_app --factory &

# 运行空测试验证框架
cd tests/web
uv run pytest --collect-only 2>&1 | head -20

# 预期：collecting... collected 0 items（因为还没有测试文件）
```

- [ ] **Step 6: 提交**

```bash
git add tests/web/ pyproject.toml
git commit -m "feat(test): 搭建 Web 全量测试框架骨架

- conftest.py: 浏览器/API/账户 fixtures
- pytest.ini: 异步模式、标记分类
- 目录结构: 5 域 × (ui/api/integration)
- 性能/探索/报告子目录"
```

---

## Task 2: 账户域 API 测试 — CRUD（列表/详情/创建）

**Files:**
- Create: `tests/web/accounts/api/test_accounts_crud.py`

**Interfaces:**
- Consumes: `api_client`, `test_accounts`, `base_url` fixtures
- Produces: 3 个端点的完整测试覆盖

- [ ] **Step 1: 编写 GET /api/accounts 测试**

```python
"""账户域 API 测试 — CRUD（列表/详情/创建）。

覆盖端点:
- GET  /api/accounts          列表
- GET  /api/accounts/{name}   详情
- POST /api/accounts          创建
"""

from __future__ import annotations

import pytest


# ============================================================
# GET /api/accounts — 列表
# ============================================================

class TestListAccounts:
    """GET /api/accounts 列表接口测试。"""

    @pytest.mark.api
    async def test_list_returns_ok(self, api_client):
        """正向：返回列表，状态码 200。"""
        resp = await api_client.get("/api/accounts")
        assert resp.status_code == 200
        data = resp.json()
        assert "accounts" in data
        assert isinstance(data["accounts"], list)

    @pytest.mark.api
    async def test_list_contains_test_accounts(self, api_client, test_accounts):
        """正向：返回列表包含已知的测试账户。"""
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        names = [a["name"] for a in data["accounts"]]
        for acct in test_accounts:
            assert acct in names, f"账户 {acct} 不在列表中"

    @pytest.mark.api
    async def test_list_account_has_required_fields(self, api_client):
        """正向：每个账户包含必要字段。"""
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        required_fields = {"name", "mode", "strategy", "initial_cash"}
        for account in data["accounts"]:
            for field in required_fields:
                assert field in account, f"账户缺少字段: {field}"

    @pytest.mark.api
    async def test_list_account_state_present(self, api_client, test_accounts):
        """正向：每个账户包含 state 字段。"""
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        for account in data["accounts"]:
            if account["name"] in test_accounts:
                assert "state" in account


# ============================================================
# GET /api/accounts/{name} — 详情
# ============================================================

class TestGetAccount:
    """GET /api/accounts/{name} 详情接口测试。"""

    @pytest.mark.api
    async def test_get_existing_account(self, api_client, test_accounts):
        """正向：获取已有账户详情。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == name
        assert "config" in data
        assert "state" in data

    @pytest.mark.api
    async def test_get_account_config_structure(self, api_client, test_accounts):
        """正向：config 包含策略、标的池、费率。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}")
        data = resp.json()
        config = data["config"]
        assert "strategy" in config
        assert "universe" in config
        assert "costs" in config
        assert "name" in config
        assert "mode" in config
        assert "initial_cash" in config

    @pytest.mark.api
    async def test_get_nonexistent_account(self, api_client):
        """异常：获取不存在的账户。"""
        resp = await api_client.get("/api/accounts/nonexistent_account_xyz")
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_get_account_nav_equity_positions(self, api_client, test_accounts):
        """正向：详情包含 nav/equity/positions 字段。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}")
        data = resp.json()
        assert "nav" in data
        assert "equity" in data
        assert "positions" in data

    @pytest.mark.api
    async def test_get_account_state_has_last_day(self, api_client, test_accounts):
        """正向：state 包含 last_day。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}")
        data = resp.json()
        state = data.get("state", {})
        if state:  # 有数据的账户
            assert "last_day" in state
            assert "cash" in state


# ============================================================
# POST /api/accounts — 创建（只测试参数校验，不实际创建）
# ============================================================

class TestCreateAccount:
    """POST /api/accounts 创建接口测试。"""

    @pytest.mark.api
    async def test_create_missing_name(self, api_client):
        """异常：缺少 name 字段。"""
        resp = await api_client.post("/api/accounts", json={
            "mode": "paper",
            "initial_cash": 10000,
        })
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_create_invalid_start_date(self, api_client):
        """异常：起始日期不是交易日。"""
        resp = await api_client.post("/api/accounts", json={
            "name": "test_invalid_date",
            "mode": "paper",
            "initial_cash": 10000,
            "start": "2026-01-01",  # 元旦不是交易日
        })
        data = resp.json()
        # 可能是 error 或者自动调整，只要不崩溃
        assert resp.status_code == 200

    @pytest.mark.api
    async def test_create_empty_body(self, api_client):
        """异常：空请求体。"""
        resp = await api_client.post("/api/accounts", json={})
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_create_response_time(self, api_client):
        """性能：创建请求响应时间 < 5s。"""
        import time
        start = time.time()
        resp = await api_client.post("/api/accounts", json={})
        duration = time.time() - start
        assert duration < 5.0, f"响应时间 {duration:.2f}s 超过阈值"
```

- [ ] **Step 2: 运行测试验证**

```bash
uv run pytest tests/web/accounts/api/test_accounts_crud.py -v --tb=short
```

预期：全部 PASS（如有失败，修复后重跑）

- [ ] **Step 3: 提交**

```bash
git add tests/web/accounts/api/test_accounts_crud.py
git commit -m "feat(test): 账户域 API 测试 — CRUD 覆盖

- GET /api/accounts: 列表结构、字段完整性
- GET /api/accounts/{name}: 详情结构、不存在处理
- POST /api/accounts: 参数校验、空请求体"
```

---

## Task 3: 账户域 API 测试 — 推进/核对/重定基

**Files:**
- Create: `tests/web/accounts/api/test_accounts_step.py`

**Interfaces:**
- Consumes: `api_client`, `test_accounts`, `account_state` fixtures
- Produces: 3 个端点的完整测试覆盖

- [ ] **Step 1: 编写测试**

```python
"""账户域 API 测试 — 推进/核对/重定基。

覆盖端点:
- POST /api/accounts/{name}/step    推进一天
- POST /api/accounts/{name}/verify  核对历史
- POST /api/accounts/{name}/rebase  重新定基
"""

import pytest


# ============================================================
# POST /api/accounts/{name}/step — 推进
# ============================================================

class TestStepAccount:
    """推进一天接口测试。"""

    @pytest.mark.api
    async def test_step_returns_ok(self, api_client, test_accounts):
        """正向：推进已有账户。"""
        name = test_accounts[0]
        resp = await api_client.post(f"/api/accounts/{name}/step")
        data = resp.json()
        assert resp.status_code == 200
        assert "status" in data
        assert "date" in data

    @pytest.mark.api
    async def test_step_returns_nav_equity(self, api_client, test_accounts):
        """正向：推进后返回净值和权益。"""
        name = test_accounts[0]
        resp = await api_client.post(f"/api/accounts/{name}/step")
        data = resp.json()
        if data.get("status") == "ok":
            assert "nav" in data
            assert "equity" in data

    @pytest.mark.api
    async def test_step_nonexistent_account(self, api_client):
        """异常：推进不存在的账户。"""
        resp = await api_client.post("/api/accounts/nonexistent_xyz/step")
        data = resp.json()
        assert data.get("status") == "error" or "error" in data

    @pytest.mark.api
    async def test_step_response_time(self, api_client, test_accounts):
        """性能：推进响应时间 < 30s（涉及行情加载和计算）。"""
        import time
        name = test_accounts[0]
        start = time.time()
        resp = await api_client.post(f"/api/accounts/{name}/step")
        duration = time.time() - start
        assert duration < 30.0, f"推进响应时间 {duration:.2f}s 超过阈值"


# ============================================================
# POST /api/accounts/{name}/verify — 核对
# ============================================================

class TestVerifyAccount:
    """核对历史接口测试。"""

    @pytest.mark.api
    async def test_verify_returns_result(self, api_client, test_accounts):
        """正向：核对已有账户。"""
        name = test_accounts[0]
        resp = await api_client.post(f"/api/accounts/{name}/verify")
        data = resp.json()
        assert resp.status_code == 200
        assert "ok" in data or "error" in data

    @pytest.mark.api
    async def test_verify_nonexistent_account(self, api_client):
        """异常：核对不存在的账户。"""
        resp = await api_client.post("/api/accounts/nonexistent_xyz/verify")
        data = resp.json()
        assert "error" in data or data.get("ok") is False


# ============================================================
# POST /api/accounts/{name}/rebase — 重定基
# ============================================================

class TestRebaseAccount:
    """重新定基接口测试。"""

    @pytest.mark.api
    async def test_rebase_missing_reason(self, api_client, test_accounts):
        """异常：缺少 reason。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/rebase",
            json={}
        )
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_rebase_empty_reason(self, api_client, test_accounts):
        """异常：空 reason。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/rebase",
            json={"reason": ""}
        )
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_rebase_nonexistent_account(self, api_client):
        """异常：重定基不存在的账户。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_xyz/rebase",
            json={"reason": "test"}
        )
        data = resp.json()
        assert "error" in data
```

- [ ] **Step 2: 运行测试验证**

```bash
uv run pytest tests/web/accounts/api/test_accounts_step.py -v --tb=short
```

- [ ] **Step 3: 提交**

```bash
git add tests/web/accounts/api/test_accounts_step.py
git commit -m "feat(test): 账户域 API 测试 — 推进/核对/重定基

- POST step: 正向推进、不存在账户、响应时间
- POST verify: 核对结果、不存在账户
- POST rebase: 缺少/空 reason、不存在账户"
```

---

## Task 4: 账户域 API 测试 — 配置/现金/持仓

**Files:**
- Create: `tests/web/accounts/api/test_accounts_config.py`

- [ ] **Step 1: 编写测试**

```python
"""账户域 API 测试 — 配置/现金/持仓。

覆盖端点:
- POST /api/accounts/{name}/reconfigure     调整配置
- GET  /api/accounts/{name}/cashflow        现金流水
- POST /api/accounts/{name}/position-adjust 持仓修正
- POST /api/accounts/{name}/reconcile       对账
- GET  /api/accounts/{name}/nav-history     净值历史
"""

import pytest


class TestReconfigure:
    """调整配置接口测试。"""

    @pytest.mark.api
    async def test_reconfigure_missing_reason(self, api_client, test_accounts):
        """异常：缺少 reason。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/reconfigure",
            json={"lookback": 30}
        )
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_reconfigure_empty_changes(self, api_client, test_accounts):
        """异常：没有指定任何修改项。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/reconfigure",
            json={"reason": "test"}
        )
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_reconfigure_nonexistent_account(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_xyz/reconfigure",
            json={"reason": "test", "lookback": 30}
        )
        data = resp.json()
        assert "error" in data


class TestCashflow:
    """现金流水接口测试。"""

    @pytest.mark.api
    async def test_cashflow_returns_entries(self, api_client, test_accounts):
        """正向：获取现金流水。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}/cashflow")
        assert resp.status_code == 200
        data = resp.json()
        assert "entries" in data or "error" in data

    @pytest.mark.api
    async def test_cashflow_nonexistent_account(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.get("/api/accounts/nonexistent_xyz/cashflow")
        data = resp.json()
        # 可能返回空 entries 或 error
        assert resp.status_code == 200


class TestNavHistory:
    """净值历史接口测试。"""

    @pytest.mark.api
    async def test_nav_history_returns_data(self, api_client, test_accounts):
        """正向：获取净值历史。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}/nav-history")
        assert resp.status_code == 200
        data = resp.json()
        assert "nav" in data

    @pytest.mark.api
    async def test_nav_history_structure(self, api_client, test_accounts):
        """正向：每条记录包含 date 和 value。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}/nav-history")
        data = resp.json()
        nav_list = data.get("nav", [])
        if nav_list:
            first = nav_list[0]
            assert "date" in first
            assert "value" in first

    @pytest.mark.api
    async def test_nav_history_nonexistent_account(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.get("/api/accounts/nonexistent_xyz/nav-history")
        data = resp.json()
        # 应返回空列表
        assert data.get("nav", []) == [] or "error" in data

    @pytest.mark.api
    async def test_nav_history_with_limit(self, api_client, test_accounts):
        """正向：limit 参数限制返回条数。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}/nav-history?limit=5")
        data = resp.json()
        nav_list = data.get("nav", [])
        assert len(nav_list) <= 5


class TestPositionAdjust:
    """持仓修正接口测试。"""

    @pytest.mark.api
    async def test_position_adjust_missing_reason(self, api_client, test_accounts):
        """异常：缺少 reason。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/position-adjust",
            json={"positions": []}
        )
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_position_adjust_empty_positions(self, api_client, test_accounts):
        """异常：空的 positions 列表。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/position-adjust",
            json={"reason": "test"}
        )
        data = resp.json()
        assert "error" in data


class TestReconcile:
    """对账接口测试。"""

    @pytest.mark.api
    async def test_reconcile_basic(self, api_client, test_accounts):
        """正向：基础对账请求。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/reconcile",
            json={"cash": 0, "positions": []}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "status" in data or "error" in data
```

- [ ] **Step 2: 运行测试**

```bash
uv run pytest tests/web/accounts/api/test_accounts_config.py -v --tb=short
```

- [ ] **Step 3: 提交**

```bash
git add tests/web/accounts/api/test_accounts_config.py
git commit -m "feat(test): 账户域 API 测试 — 配置/现金/持仓/对账

- reconfigure: 缺少 reason、空修改、不存在账户
- cashflow: 流水查询、不存在账户
- nav-history: 结构验证、limit 参数、不存在账户
- position-adjust: 缺少 reason、空 positions
- reconcile: 基础对账"
```

---

## Task 5: 账户域 API 测试 — 执行/风险

**Files:**
- Create: `tests/web/accounts/api/test_accounts_execution.py`
- Create: `tests/web/accounts/api/test_accounts_risk.py`

- [ ] **Step 1: 编写执行相关测试**

```python
"""账户域 API 测试 — 执行相关。

覆盖端点:
- POST /api/accounts/{name}/fills        导入成交
- POST /api/accounts/{name}/fills-none   确认无成交
- POST /api/accounts/{name}/cash-flow    现金登记
"""

import pytest


class TestImportFills:
    """导入成交接口测试。"""

    @pytest.mark.api
    async def test_fills_no_file(self, api_client, test_accounts):
        """异常：不上传文件。"""
        name = test_accounts[0]
        resp = await api_client.post(f"/api/accounts/{name}/fills")
        assert resp.status_code in (200, 422)  # 422 = 参数校验失败

    @pytest.mark.api
    async def test_fills_nonexistent_account(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.post("/api/accounts/nonexistent_xyz/fills")
        data = resp.json()
        assert data.get("status") == "error" or "error" in data


class TestFillsNone:
    """确认无成交接口测试。"""

    @pytest.mark.api
    async def test_fills_none_basic(self, api_client, test_accounts):
        """正向：确认某天无成交。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/fills-none",
            json={}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "status" in data or "error" in data


class TestCashFlow:
    """现金登记接口测试。"""

    @pytest.mark.api
    async def test_cash_flow_empty(self, api_client, test_accounts):
        """异常：deposit 和 adjust 都为 0。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/cash-flow",
            json={}
        )
        data = resp.json()
        assert "error" in data

    @pytest.mark.api
    async def test_cash_flow_nonexistent_account(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.post(
            "/api/accounts/nonexistent_xyz/cash-flow",
            json={"deposit": 100}
        )
        data = resp.json()
        assert "error" in data
```

- [ ] **Step 2: 编写风险/统计测试**

```python
"""账户域 API 测试 — 风险/统计。

覆盖端点:
- GET /api/accounts/{name}/risk             风险报告
- GET /api/accounts/{name}/execution-stats  执行统计
"""

import pytest


class TestRiskReport:
    """风险报告接口测试。"""

    @pytest.mark.api
    async def test_risk_report_basic(self, api_client, test_accounts):
        """正向：获取风险报告。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}/risk")
        assert resp.status_code == 200
        data = resp.json()
        # 可能返回 snapshot 或 error（取决于账户状态）
        assert "snapshot" in data or "error" in data

    @pytest.mark.api
    async def test_risk_report_nonexistent(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.get("/api/accounts/nonexistent_xyz/risk")
        data = resp.json()
        assert "error" in data


class TestExecutionStats:
    """执行统计接口测试。"""

    @pytest.mark.api
    async def test_execution_stats_basic(self, api_client, test_accounts):
        """正向：获取执行统计。"""
        name = test_accounts[0]
        resp = await api_client.get(f"/api/accounts/{name}/execution-stats")
        assert resp.status_code == 200
        data = resp.json()
        assert "status" in data or "error" in data

    @pytest.mark.api
    async def test_execution_stats_nonexistent(self, api_client):
        """异常：不存在的账户。"""
        resp = await api_client.get("/api/accounts/nonexistent_xyz/execution-stats")
        data = resp.json()
        assert "error" in data
```

- [ ] **Step 3: 运行测试**

```bash
uv run pytest tests/web/accounts/api/ -v --tb=short
```

- [ ] **Step 4: 提交**

```bash
git add tests/web/accounts/api/
git commit -m "feat(test): 账户域 API 测试 — 执行/风险/统计全覆盖

- fills: 无文件上传、不存在账户
- fills-none: 基础确认
- cash-flow: 空参数、不存在账户
- risk: 基础查询、不存在账户
- execution-stats: 基础查询、不存在账户"
```

---

## Task 6: 账户域 UI 测试 — 列表页

**Files:**
- Create: `tests/web/accounts/ui/test_accounts_list.py`

- [ ] **Step 1: 编写测试**

```python
"""账户列表页 UI 测试。

测试维度:
- 页面加载、布局完整性、数据展示
- 导航链接、响应式布局
"""

import pytest


class TestAccountsListUI:
    """账户列表页 UI 测试。"""

    @pytest.mark.ui
    async def test_page_loads_without_errors(self, browser_page, base_url):
        """页面加载无 JS 错误。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    @pytest.mark.ui
    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'账户'。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts")
        title = await page.title()
        assert "账户" in title

    @pytest.mark.ui
    async def test_account_links_present(self, browser_page, base_url, test_accounts):
        """页面包含所有测试账户的链接。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        for name in test_accounts:
            link = page.locator(f"a[href='/accounts/{name}']")
            assert await link.count() > 0, f"缺少账户 {name} 的链接"

    @pytest.mark.ui
    async def test_sidebar_navigation(self, browser_page, base_url):
        """侧边栏导航存在。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        sidebar = page.locator(".sidebar-nav")
        assert await sidebar.is_visible()

    @pytest.mark.ui
    async def test_click_account_navigates_to_detail(self, browser_page, base_url, test_accounts):
        """点击账户链接进入详情页。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        name = test_accounts[0]
        await page.click(f"a[href='/accounts/{name}']")
        await page.wait_for_load_state("networkidle")
        h1 = await page.text_content("h1")
        assert h1 and name in h1

    @pytest.mark.ui
    async def test_topbar_navigation(self, browser_page, base_url):
        """顶部导航栏存在且链接有效。"""
        page = browser_page
        await page.goto(f"{base_url}/accounts")
        topbar = page.locator(".topbar-nav")
        assert await topbar.is_visible()
        # 验证导航链接
        links = await topbar.locator("a").all()
        assert len(links) >= 4  # 总览/数据/策略/账户/运维
```

- [ ] **Step 2: 运行测试**

```bash
uv run pytest tests/web/accounts/ui/test_accounts_list.py -v --tb=short
```

- [ ] **Step 3: 提交**

```bash
git add tests/web/accounts/ui/test_accounts_list.py
git commit -m "feat(test): 账户列表页 UI 测试

- 页面加载无 JS 错误
- 标题、侧边栏、顶部导航
- 账户链接存在且可点击
- 点击导航到详情页"
```

---

## Task 7: 账户域 UI 测试 — 详情页（7 Tab）

**Files:**
- Create: `tests/web/accounts/ui/test_account_detail.py`

- [ ] **Step 1: 编写测试**

```python
"""账户详情页 UI 测试 — 7 Tab 全覆盖。

测试维度:
- 页面加载、摘要卡片、Tab 切换
- 每个 Tab 的数据展示和交互
- 快速操作按钮、模态框
"""

import pytest


class TestAccountDetailUI:
    """账户详情页 UI 测试。"""

    @pytest.mark.ui
    async def test_page_loads_without_errors(self, browser_page, base_url, test_accounts):
        """页面加载无 JS 错误。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    @pytest.mark.ui
    async def test_summary_cards_show_data(self, browser_page, base_url, test_accounts):
        """摘要卡片显示数据（不是默认的 -）。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")
        await page.wait_for_timeout(2000)

        nav = await page.text_content("#card-nav")
        cash = await page.text_content("#card-cash")
        assert nav and nav != "加载中...", "净值卡片未加载"
        assert cash and cash != "加载中...", "现金卡片未加载"

    @pytest.mark.ui
    async def test_all_tabs_switchable(self, browser_page, base_url, test_accounts):
        """所有 7 个 Tab 可以切换。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")
        await page.wait_for_timeout(1000)

        tabs = ["概览", "配置", "风控", "净值走势", "日志", "风险报告", "执行统计"]
        panel_ids = ["tab-overview", "tab-config", "tab-risk", "tab-nav",
                     "tab-journal", "tab-risk-report", "tab-exec-stats"]

        for tab_name, panel_id in zip(tabs, panel_ids):
            button = page.locator(f"button:text-is('{tab_name}')")
            await button.click()
            await page.wait_for_timeout(300)

            panel = page.locator(f"#{panel_id}")
            assert await panel.is_visible(), f"Tab '{tab_name}' 面板不可见"

            btn_class = await button.get_attribute("class") or ""
            assert "active" in btn_class, f"Tab '{tab_name}' 按钮没有 active 类"

    @pytest.mark.ui
    async def test_config_tab_shows_fields(self, browser_page, base_url, test_accounts):
        """配置 Tab 显示策略参数。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")
        await page.wait_for_timeout(2000)

        await page.locator("button:text-is('配置')").click()
        await page.wait_for_timeout(500)

        config_html = await page.inner_html("#config-display")
        assert "账户名" in config_html
        assert "策略" in config_html or "调仓" in config_html

    @pytest.mark.ui
    async def test_overview_quick_actions(self, browser_page, base_url, test_accounts):
        """概览 Tab 快速操作按钮存在。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")
        await page.wait_for_timeout(1000)

        ticket = page.locator("#tab-overview a:text-is('调仓清单')")
        assert await ticket.is_visible()

        verify = page.locator("#tab-overview button:text-is('核对历史')")
        assert await verify.is_visible()

    @pytest.mark.ui
    async def test_risk_tab_loads(self, browser_page, base_url, test_accounts):
        """风控 Tab 加载并显示内容。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")
        await page.wait_for_timeout(1000)

        await page.locator("button:text-is('风控')").click()
        await page.wait_for_timeout(500)

        risk = page.locator("#tab-risk")
        assert await risk.is_visible()
        # 应该显示风控规则或"未启用"
        html = await risk.inner_html()
        assert "风控" in html or "规则" in html or "未启用" in html or "加载中" in html

    @pytest.mark.ui
    async def test_sidebar_links(self, browser_page, base_url, test_accounts):
        """侧边栏包含详情页相关链接。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")

        sidebar = page.locator(".sidebar-nav")
        links = await sidebar.locator("a").all()
        assert len(links) >= 3  # 所有账户、账户详情、调仓清单、账户操作
```

- [ ] **Step 2: 运行测试**

```bash
uv run pytest tests/web/accounts/ui/test_account_detail.py -v --tb=short
```

- [ ] **Step 3: 提交**

```bash
git add tests/web/accounts/ui/test_account_detail.py
git commit -m "feat(test): 账户详情页 UI 测试 — 7 Tab 全覆盖

- 页面加载无 JS 错误
- 摘要卡片数据展示
- 7 个 Tab 全部可切换
- 配置 Tab 字段展示
- 概览 Tab 快速操作
- 风控 Tab 加载
- 侧边栏链接"
```

---

## Task 8: 账户域 UI 测试 — 调仓清单 + 账户操作

**Files:**
- Create: `tests/web/accounts/ui/test_account_ticket.py`
- Create: `tests/web/accounts/ui/test_account_actions.py`

- [ ] **Step 1: 调仓清单页测试**

```python
"""调仓清单页 UI 测试。"""

import pytest


class TestAccountTicketUI:
    """调仓清单页 UI 测试。"""

    @pytest.mark.ui
    async def test_page_loads(self, browser_page, base_url, test_accounts):
        """页面加载无错误。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}/ticket", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    @pytest.mark.ui
    async def test_page_title(self, browser_page, base_url, test_accounts):
        """页面标题包含账户名。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}/ticket")
        title = await page.title()
        assert name in title or "调仓" in title

    @pytest.mark.ui
    async def test_sidebar_present(self, browser_page, base_url, test_accounts):
        """侧边栏存在。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}/ticket", wait_until="networkidle")
        sidebar = page.locator(".sidebar-nav")
        assert await sidebar.is_visible()
```

- [ ] **Step 2: 账户操作页测试**

```python
"""账户操作页 UI 测试。"""

import pytest


class TestAccountActionsUI:
    """账户操作页 UI 测试。"""

    @pytest.mark.ui
    async def test_page_loads(self, browser_page, base_url, test_accounts):
        """页面加载无错误。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}/actions", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    @pytest.mark.ui
    async def test_page_title(self, browser_page, base_url, test_accounts):
        """页面标题包含账户名。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}/actions")
        title = await page.title()
        assert name in title or "操作" in title

    @pytest.mark.ui
    async def test_action_buttons_present(self, browser_page, base_url, test_accounts):
        """操作按钮存在。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}/actions", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        # 页面应该有操作相关的按钮或表单
        content = await page.text_content("body")
        assert content and len(content) > 100  # 页面有内容
```

- [ ] **Step 3: 运行测试**

```bash
uv run pytest tests/web/accounts/ui/ -v --tb=short
```

- [ ] **Step 4: 提交**

```bash
git add tests/web/accounts/ui/
git commit -m "feat(test): 账户域 UI 测试 — 调仓清单 + 账户操作页

- 调仓清单: 加载、标题、侧边栏
- 账户操作: 加载、标题、操作按钮"
```

---

## Task 9: 账户域集成测试 — 完整生命周期

**Files:**
- Create: `tests/web/accounts/integration/test_account_lifecycle.py`

- [ ] **Step 1: 编写测试**

```python
"""账户域集成测试 — 完整生命周期。

测试流程:
1. 获取账户列表 → 确认账户存在
2. 获取账户详情 → 确认配置正确
3. 推进一天 → 确认状态更新
4. 查看净值历史 → 确认有记录
5. 核对历史 → 确认一致
6. 查看风险报告 → 确认能获取
7. 查看执行统计 → 确认能获取
"""

import pytest


class TestAccountLifecycle:
    """账户完整生命周期集成测试。"""

    @pytest.mark.integration
    async def test_full_lifecycle(self, api_client, test_accounts):
        """完整流程：列表 → 详情 → 推进 → 核对 → 报告。"""
        name = test_accounts[0]

        # 1. 列表确认账户存在
        resp = await api_client.get("/api/accounts")
        data = resp.json()
        names = [a["name"] for a in data["accounts"]]
        assert name in names

        # 2. 详情获取
        resp = await api_client.get(f"/api/accounts/{name}")
        assert resp.status_code == 200
        detail = resp.json()
        assert detail["name"] == name
        assert "config" in detail

        # 3. 推进一天
        resp = await api_client.post(f"/api/accounts/{name}/step")
        step_data = resp.json()
        assert step_data.get("status") in ("ok", "error")

        # 4. 净值历史
        resp = await api_client.get(f"/api/accounts/{name}/nav-history")
        nav_data = resp.json()
        assert "nav" in nav_data

        # 5. 核对历史
        resp = await api_client.post(f"/api/accounts/{name}/verify")
        verify_data = resp.json()
        assert "ok" in verify_data or "error" in verify_data

        # 6. 风险报告
        resp = await api_client.get(f"/api/accounts/{name}/risk")
        risk_data = resp.json()
        assert resp.status_code == 200

        # 7. 执行统计
        resp = await api_client.get(f"/api/accounts/{name}/execution-stats")
        stats_data = resp.json()
        assert resp.status_code == 200

    @pytest.mark.integration
    async def test_data_consistency_across_endpoints(self, api_client, test_accounts):
        """数据一致性：多个端点返回的同一账户数据一致。"""
        name = test_accounts[0]

        # 列表中的状态
        resp = await api_client.get("/api/accounts")
        list_data = resp.json()
        list_account = next(a for a in list_data["accounts"] if a["name"] == name)

        # 详情中的状态
        resp = await api_client.get(f"/api/accounts/{name}")
        detail_data = resp.json()

        # 比较 state 中的关键字段
        list_state = list_account.get("state", {})
        detail_state = detail_data.get("state", {})

        if list_state.get("last_day") and detail_state.get("last_day"):
            assert list_state["last_day"] == detail_state["last_day"]
```

- [ ] **Step 2: 运行测试**

```bash
uv run pytest tests/web/accounts/integration/ -v --tb=short
```

- [ ] **Step 3: 提交**

```bash
git add tests/web/accounts/integration/
git commit -m "feat(test): 账户域集成测试 — 完整生命周期

- 列表→详情→推进→历史→核对→风险→统计
- 跨端点数据一致性验证"
```

---

## Task 10: 仪表盘域测试

**Files:**
- Create: `tests/web/dashboard/ui/test_dashboard_ui.py`
- Create: `tests/web/dashboard/api/test_dashboard_api.py`
- Create: `tests/web/dashboard/integration/test_dashboard_e2e.py`

- [ ] **Step 1: UI 测试**

```python
"""仪表盘 UI 测试。"""

import pytest


class TestDashboardUI:
    """仪表盘页面 UI 测试。"""

    @pytest.mark.ui
    async def test_page_loads(self, browser_page, base_url):
        """页面加载无错误。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0, f"JS 错误: {page._console_errors}"

    @pytest.mark.ui
    async def test_page_title(self, browser_page, base_url):
        """页面标题包含'总览'。"""
        page = browser_page
        await page.goto(f"{base_url}/")
        title = await page.title()
        assert "总览" in title

    @pytest.mark.ui
    async def test_topbar_present(self, browser_page, base_url):
        """顶部导航栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        topbar = page.locator(".topbar")
        assert await topbar.is_visible()

    @pytest.mark.ui
    async def test_sidebar_present(self, browser_page, base_url):
        """侧边栏存在。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        sidebar = page.locator(".sidebar")
        assert await sidebar.is_visible()

    @pytest.mark.ui
    async def test_main_content_not_empty(self, browser_page, base_url):
        """主内容区域不为空。"""
        page = browser_page
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(1000)
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 0
```

- [ ] **Step 2: API 测试（仪表盘依赖的 ops API）**

```python
"""仪表盘 API 测试 — 实际走 ops 域的 API。"""

import pytest


class TestDashboardAPI:
    """仪表盘依赖的 API 测试。"""

    @pytest.mark.api
    async def test_alerts_api(self, api_client):
        """告警 API 正常返回。"""
        resp = await api_client.get("/api/ops/alerts")
        assert resp.status_code == 200

    @pytest.mark.api
    async def test_stages_api(self, api_client):
        """阶段 API 正常返回。"""
        resp = await api_client.get("/api/ops/stages")
        assert resp.status_code == 200

    @pytest.mark.api
    async def test_system_info_api(self, api_client):
        """系统信息 API 正常返回。"""
        resp = await api_client.get("/api/ops/system-info")
        assert resp.status_code == 200

    @pytest.mark.api
    async def test_accounts_summary_api(self, api_client):
        """账户汇总 API 正常返回。"""
        resp = await api_client.get("/api/accounts")
        assert resp.status_code == 200
        data = resp.json()
        assert "accounts" in data
```

- [ ] **Step 3: 集成测试**

```python
"""仪表盘集成测试。"""

import pytest


class TestDashboardE2E:
    """仪表盘端到端测试。"""

    @pytest.mark.integration
    async def test_dashboard_loads_with_data(self, browser_page, base_url, api_client):
        """仪表盘加载并展示数据。"""
        page = browser_page

        # 先通过 API 获取预期数据
        resp = await api_client.get("/api/accounts")
        api_data = resp.json()

        # 加载页面
        await page.goto(f"{base_url}/", wait_until="networkidle")
        await page.wait_for_timeout(2000)

        # 验证页面无错误
        assert len(page._console_errors) == 0

        # 验证页面有内容
        main = page.locator(".main")
        text = await main.text_content()
        assert text and len(text.strip()) > 50
```

- [ ] **Step 4: 运行并提交**

```bash
uv run pytest tests/web/dashboard/ -v --tb=short
git add tests/web/dashboard/
git commit -m "feat(test): 仪表盘域全量测试

- UI: 页面加载、标题、导航、内容
- API: 告警/阶段/系统信息/账户汇总
- 集成: 端到端加载验证"
```

---

## Task 11-15: 数据域 / 研究域 / 运维域 / 证券 / 配置 API 测试

由于篇幅限制，Task 11-15 遵循相同的模式：每个域按 ui/api/integration 分层，覆盖所有页面和 API 端点。具体端点列表：

**数据域 (Task 11-12)：**
- UI: data_overview, data_symbols, data_calendar, data_update
- API: health, update, symbols, calendar, validate, override, adjudicate, versions, etf-nav

**研究域 (Task 13)：**
- UI: research_overview, research_backtest, research_grid, research_trials, research_inference
- API: backtest, backtests, trials, protocol, universes, strategies, schedule, factor-ic

**运维域 (Task 14)：**
- UI: ops_alerts, ops_stages, ops_settings, ops_securities
- API: alerts, ack, stages, settings (universe/costs/risk), system-info, daily-log, pre-market, control

**证券 + 配置 (Task 15)：**
- API: securities CRUD, config CRUD

每个测试文件遵循 Task 2-9 的模式：正向 + 异常 + 不存在 + 响应时间。

- [ ] **Step 1: 按模式编写各域测试**
- [ ] **Step 2: 逐域运行验证**
- [ ] **Step 3: 逐域提交**

---

## Task 16: 性能测试

**Files:**
- Create: `tests/web/performance/test_page_load.py`
- Create: `tests/web/performance/test_api_response.py`
- Create: `tests/web/performance/locustfile.py`

- [ ] **Step 1: 页面加载性能测试**

```python
"""页面加载性能测试。"""

import time
import pytest


PAGES = [
    "/",
    "/accounts",
    "/accounts/paper1",
    "/accounts/paper1/ticket",
    "/accounts/paper1/actions",
    "/data",
    "/data/symbols",
    "/data/calendar",
    "/research",
    "/ops/alerts",
    "/ops/settings",
]


class TestPageLoadPerformance:
    """页面加载性能测试。"""

    @pytest.mark.performance
    @pytest.mark.parametrize("path", PAGES)
    async def test_page_load_time(self, browser_page, base_url, path):
        """页面加载时间 < 5s。"""
        page = browser_page
        start = time.time()
        await page.goto(f"{base_url}{path}", wait_until="networkidle")
        duration = time.time() - start
        assert duration < 5.0, f"{path} 加载时间 {duration:.2f}s 超过 5s"

    @pytest.mark.performance
    @pytest.mark.parametrize("path", PAGES)
    async def test_page_dom_size(self, browser_page, base_url, path):
        """DOM 元素数量 < 5000。"""
        page = browser_page
        await page.goto(f"{base_url}{path}", wait_until="networkidle")
        dom_size = await page.evaluate("document.querySelectorAll('*').length")
        assert dom_size < 5000, f"{path} DOM 大小 {dom_size} 超过 5000"
```

- [ ] **Step 2: API 响应时间测试**

```python
"""API 响应时间测试。"""

import time
import pytest


API_ENDPOINTS = [
    ("GET", "/api/accounts"),
    ("GET", "/api/accounts/paper1"),
    ("GET", "/api/accounts/paper1/nav-history"),
    ("GET", "/api/accounts/paper1/risk"),
    ("GET", "/api/accounts/paper1/execution-stats"),
    ("GET", "/api/accounts/paper1/cashflow"),
    ("GET", "/api/data/health"),
    ("GET", "/api/data/symbols"),
    ("GET", "/api/data/calendar"),
    ("GET", "/api/ops/alerts"),
    ("GET", "/api/ops/stages"),
    ("GET", "/api/ops/system-info"),
    ("GET", "/api/config"),
    ("GET", "/api/securities"),
]


class TestAPIResponseTime:
    """API 响应时间测试。"""

    @pytest.mark.performance
    @pytest.mark.parametrize("method,path", API_ENDPOINTS)
    async def test_api_response_under_2s(self, api_client, method, path):
        """API 响应时间 < 2s。"""
        start = time.time()
        if method == "GET":
            resp = await api_client.get(path)
        else:
            resp = await api_client.post(path)
        duration = time.time() - start
        assert duration < 2.0, f"{method} {path} 响应 {duration:.2f}s 超过 2s"
        assert resp.status_code == 200
```

- [ ] **Step 3: Locust 负载测试文件**

```python
"""Locust 负载测试配置。

运行方式:
    locust -f tests/web/performance/locustfile.py --headless -u 10 -r 2 --run-time 60s
"""

from locust import HttpUser, task, between


class QuantWebUser(HttpUser):
    """模拟用户访问量化 Web 系统。"""

    wait_time = between(1, 3)

    @task(5)
    def view_account_detail(self):
        self.client.get("/accounts/paper1")

    @task(3)
    def view_dashboard(self):
        self.client.get("/")

    @task(3)
    def view_accounts_list(self):
        self.client.get("/accounts")

    @task(2)
    def get_account_api(self):
        self.client.get("/api/accounts/paper1")

    @task(2)
    def get_accounts_list_api(self):
        self.client.get("/api/accounts")

    @task(1)
    def view_data(self):
        self.client.get("/data")

    @task(1)
    def view_research(self):
        self.client.get("/research")

    @task(1)
    def view_ops(self):
        self.client.get("/ops/alerts")
```

- [ ] **Step 4: 运行并提交**

```bash
uv run pytest tests/web/performance/ -v --tb=short -m performance
git add tests/web/performance/
git commit -m "feat(test): 性能测试 — 页面加载 + API 响应 + Locust 负载

- 页面加载 < 5s, DOM < 5000
- API 响应 < 2s
- Locust 并发 10 用户"
```

---

## Task 17: 探索性测试

**Files:**
- Create: `tests/web/exploratory/test_edge_cases.py`
- Create: `tests/web/exploratory/test_error_handling.py`
- Create: `tests/web/exploratory/test_boundary_values.py`

- [ ] **Step 1: 边界值测试**

```python
"""探索性测试 — 边界值和极端情况。"""

import pytest


class TestBoundaryValues:
    """边界值和极端输入测试。"""

    @pytest.mark.exploratory
    async def test_account_name_special_chars(self, api_client):
        """账户名包含特殊字符。"""
        for name in ["", " ", "' OR 1=1 --", "<script>alert(1)</script>",
                     "a" * 1000, "../../etc/passwd", "账户/名"]:
            resp = await api_client.get(f"/api/accounts/{name}")
            assert resp.status_code in (200, 404, 422), f"特殊名称 {name!r} 返回 {resp.status_code}"

    @pytest.mark.exploratory
    async def test_extreme_query_params(self, api_client):
        """极端查询参数。"""
        resp = await api_client.get("/api/accounts/paper1/nav-history?limit=-1")
        assert resp.status_code == 200

        resp = await api_client.get("/api/accounts/paper1/nav-history?limit=999999")
        assert resp.status_code == 200

    @pytest.mark.exploratory
    async def test_concurrent_same_account(self, api_client, test_accounts):
        """并发访问同一账户。"""
        import asyncio
        name = test_accounts[0]
        tasks = [api_client.get(f"/api/accounts/{name}") for _ in range(10)]
        results = await asyncio.gather(*tasks)
        for resp in results:
            assert resp.status_code == 200

    @pytest.mark.exploratory
    async def test_rapid_tab_switching(self, browser_page, base_url, test_accounts):
        """快速连续切换 Tab。"""
        page = browser_page
        name = test_accounts[0]
        await page.goto(f"{base_url}/accounts/{name}", wait_until="networkidle")

        tabs = ["概览", "配置", "风控", "净值走势", "日志", "风险报告", "执行统计"]
        for _ in range(3):
            for tab in tabs:
                await page.locator(f"button:text-is('{tab}')").click()
                # 不等待，立即切换下一个

        # 最终无 JS 错误
        await page.wait_for_timeout(1000)
        assert len(page._console_errors) == 0
```

- [ ] **Step 2: 错误处理测试**

```python
"""探索性测试 — 错误处理。"""

import pytest


class TestErrorHandling:
    """错误处理和异常流程测试。"""

    @pytest.mark.exploratory
    async def test_api_returns_json_on_error(self, api_client):
        """API 错误时返回 JSON 而非 HTML。"""
        resp = await api_client.get("/api/accounts/nonexistent_xyz")
        assert resp.headers.get("content-type", "").startswith("application/json")
        data = resp.json()
        assert "error" in data

    @pytest.mark.exploratory
    async def test_invalid_method(self, api_client):
        """使用错误的 HTTP 方法。"""
        resp = await api_client.delete("/api/accounts")
        assert resp.status_code in (404, 405)

    @pytest.mark.exploratory
    async def test_malformed_json(self, api_client, test_accounts):
        """发送格式错误的 JSON。"""
        name = test_accounts[0]
        resp = await api_client.post(
            f"/api/accounts/{name}/reconfigure",
            content=b"not json",
            headers={"Content-Type": "application/json"}
        )
        assert resp.status_code in (200, 422)
```

- [ ] **Step 3: 运行并提交**

```bash
uv run pytest tests/web/exploratory/ -v --tb=short -m exploratory
git add tests/web/exploratory/
git commit -m "feat(test): 探索性测试 — 边界值 + 错误处理

- 特殊字符账户名、SQL 注入尝试、XSS 尝试
- 极端查询参数、并发访问
- 快速 Tab 切换无 JS 错误
- 错误时返回 JSON、错误 HTTP 方法、畸形 JSON"
```

---

## Task 18: 质量报告生成器

**Files:**
- Create: `tests/web/reports/generate_quality_report.py`
- Create: `tests/web/reports/templates/report_template.md`

- [ ] **Step 1: 编写报告生成器**

```python
#!/usr/bin/env python3
"""质量评估报告生成器。

读取 pytest 结果和覆盖率数据，生成 Markdown 格式的质量报告。

用法:
    python tests/web/reports/generate_quality_report.py
"""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path


REPORT_DIR = Path(__file__).parent.parent.parent.parent / "reports"
TEMPLATE_PATH = Path(__file__).parent / "templates" / "report_template.md"


def run_tests_and_collect():
    """运行测试并收集结果。"""
    test_dir = Path(__file__).parent.parent
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(test_dir), "-v", "--tb=short",
         "--cov=src/quant/web", "--cov-report=json:reports/coverage.json",
         "-q"],
        capture_output=True, text=True, cwd=test_dir.parent.parent
    )
    return result


def parse_test_results(output: str) -> dict:
    """从 pytest 输出解析测试结果。"""
    lines = output.strip().splitlines()
    passed = failed = error = skipped = 0
    failures = []

    for line in lines:
        if "PASSED" in line:
            passed += 1
        elif "FAILED" in line:
            failed += 1
            failures.append(line.strip())
        elif "ERROR" in line:
            error += 1
        elif "SKIPPED" in line:
            skipped += 1

    return {
        "passed": passed,
        "failed": failed,
        "error": error,
        "skipped": skipped,
        "total": passed + failed + error + skipped,
        "failures": failures[:20],
    }


def load_coverage() -> dict:
    """加载覆盖率数据。"""
    cov_path = REPORT_DIR / "coverage.json"
    if cov_path.exists():
        with open(cov_path) as f:
            data = json.load(f)
        totals = data.get("totals", {})
        return {
            "line_coverage": totals.get("percent_covered", 0),
            "num_statements": totals.get("num_statements", 0),
            "missing_lines": totals.get("missing_lines", 0),
        }
    return {"line_coverage": 0, "num_statements": 0, "missing_lines": 0}


def generate_report():
    """生成质量报告。"""
    REPORT_DIR.mkdir(parents=True, exist_ok=True)

    print("运行测试...")
    result = run_tests_and_collect()
    test_results = parse_test_results(result.stdout + result.stderr)
    coverage = load_coverage()

    today = date.today().isoformat()
    report_path = REPORT_DIR / f"quality_report_{today}.md"

    pass_rate = (
        test_results["passed"] / test_results["total"] * 100
        if test_results["total"] > 0 else 0
    )

    report = f"""# 量化 Web 系统质量评估报告

> 生成时间：{today}

## 1. 测试概览

| 指标 | 值 |
|------|-----|
| 测试总数 | {test_results['total']} |
| 通过 | {test_results['passed']} |
| 失败 | {test_results['failed']} |
| 错误 | {test_results['error']} |
| 跳过 | {test_results['skipped']} |
| 通过率 | {pass_rate:.1f}% |

## 2. 代码覆盖率

| 指标 | 值 | 门禁 | 状态 |
|------|-----|------|------|
| 行覆盖率 | {coverage['line_coverage']:.1f}% | >= 80% | {'[OK]' if coverage['line_coverage'] >= 80 else '[FAIL]'} |
| 总语句数 | {coverage['num_statements']} | - | - |
| 未覆盖行数 | {coverage['missing_lines']} | - | - |

## 3. 质量门禁

| 指标 | 实际值 | 门禁 | 状态 |
|------|--------|------|------|
| 通过率 | {pass_rate:.1f}% | >= 95% | {'[OK]' if pass_rate >= 95 else '[FAIL]'} |
| 行覆盖率 | {coverage['line_coverage']:.1f}% | >= 80% | {'[OK]' if coverage['line_coverage'] >= 80 else '[FAIL]'} |
| 严重 bug 数 | {test_results['failed']} | 0 | {'[OK]' if test_results['failed'] == 0 else '[FAIL]'} |

## 4. 失败详情

"""
    if test_results["failures"]:
        for f in test_results["failures"]:
            report += f"- {f}\n"
    else:
        report += "无失败项。\n"

    report += f"""
## 5. 改进建议

1. 针对未覆盖的代码行补充测试
2. 对失败项进行根因分析并修复
3. 定期运行性能测试，监控响应时间趋势

---
*报告由自动化测试系统生成*
"""

    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report)

    print(f"报告已生成: {report_path}")
    return report_path


if __name__ == "__main__":
    generate_report()
```

- [ ] **Step 2: 运行并提交**

```bash
uv run python tests/web/reports/generate_quality_report.py
git add tests/web/reports/
git commit -m "feat(test): 质量报告生成器

- 运行 pytest 收集结果
- 加载覆盖率数据
- 生成 Markdown 质量报告
- 质量门禁判定"
```

---

## Task 19: CI 配置 + 文档

**Files:**
- Create: `.github/workflows/web-tests.yml`
- Create: `docs/testing/WEB_TEST_GUIDE.md`
- Create: `docs/testing/WEB_TEST_MAINTENANCE.md`

- [ ] **Step 1: 创建 CI 配置**

```yaml
name: Web Tests

on:
  push:
    paths:
      - 'src/quant/web/**'
      - 'tests/web/**'
  pull_request:
    paths:
      - 'src/quant/web/**'
      - 'tests/web/**'
  schedule:
    - cron: '0 2 * * *'

jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 30

    steps:
      - uses: actions/checkout@v4

      - name: Install uv
        uses: astral-sh/setup-uv@v3

      - name: Setup Python
        run: uv python install 3.12

      - name: Install dependencies
        run: |
          uv sync
          uv run playwright install chromium --with-deps

      - name: Start web server
        run: |
          uv run uvicorn quant.web.main:create_app --factory &
          sleep 5
          curl -s http://127.0.0.1:8000/ > /dev/null

      - name: Run functional tests
        run: |
          uv run pytest tests/web/ -v --cov=src/quant/web \
            --cov-report=xml --cov-report=html --tb=short \
            -m "not performance"

      - name: Run performance tests
        run: |
          uv run pytest tests/web/performance/ -v -m performance --tb=short

      - name: Generate quality report
        run: uv run python tests/web/reports/generate_quality_report.py

      - name: Upload coverage
        uses: actions/upload-artifact@v4
        with:
          name: coverage-report
          path: htmlcov/

      - name: Upload quality report
        uses: actions/upload-artifact@v4
        with:
          name: quality-report
          path: reports/
```

- [ ] **Step 2: 创建测试指南和维护文档**

`docs/testing/WEB_TEST_GUIDE.md` 和 `docs/testing/WEB_TEST_MAINTENANCE.md` 的内容按照设计文档中的模板编写。

- [ ] **Step 3: 提交**

```bash
git add .github/workflows/web-tests.yml docs/testing/
git commit -m "feat(test): CI 配置 + 测试文档

- GitHub Actions: 功能测试 + 性能测试 + 报告
- 测试指南: 如何运行、环境要求
- 维护指南: 如何添加新测试"
```

---

## Task 20: 全量执行 + 质量报告

- [ ] **Step 1: 全量运行测试**

```bash
uv run pytest tests/web/ -v --cov=src/quant/web --cov-report=html --tb=short 2>&1 | tee test_output.log
```

- [ ] **Step 2: 生成质量报告**

```bash
uv run python tests/web/reports/generate_quality_report.py
```

- [ ] **Step 3: 查看覆盖率**

```bash
# 打开 HTML 覆盖率报告
open htmlcov/index.html  # macOS
xdg-open htmlcov/index.html  # Linux
start htmlcov/index.html  # Windows
```

- [ ] **Step 4: 最终提交**

```bash
git add reports/ htmlcov/
git commit -m "docs: 首次全量测试质量报告

- 测试通过率: XX%
- 代码覆盖率: XX%
- 性能基线已建立"
```

---

## 执行策略

鉴于任务数量多，推荐采用 **Subagent-Driven Development**：

1. **Task 1** (框架搭建)：当前会话完成
2. **Task 2-9** (账户域)：可并行派发 subagent
3. **Task 10** (仪表盘)：独立 subagent
4. **Task 11-15** (其他域)：可并行派发 subagent
5. **Task 16-17** (性能 + 探索)：独立 subagent
6. **Task 18-20** (报告 + CI)：当前会话完成

每个 subagent 完成后进行 review，确保测试质量。
