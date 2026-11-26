# Web 全量自动化测试体系设计

> 日期：2026-11-26
> 状态：已批准，待实施

## 1. 概述

### 1.1 目标

为量化 Web 系统建立完整的自动化测试体系，达成三个目标：

- **功能验证**：确保所有现有功能正常工作，没有 bug
- **回归防护**：建立长期测试套件，防止未来修改引入 bug
- **质量基线**：为当前版本建立质量基线，记录已知问题

### 1.2 范围

- **18 个页面**（仪表盘、账户、数据、研究、运维）
- **61 个 API 端点**
- **全量平等覆盖**，不区分优先级

### 1.3 测试深度

- **全面覆盖**：正向 + 异常 + 边界值 + 权限 + 并发 + 数据一致性
- **探索性测试**：主动发现未预见问题
- **全量性能**：页面加载 + API 响应 + 并发 + 数据库 + 内存

## 2. 技术架构

### 2.1 技术栈

| 工具 | 用途 |
|------|------|
| Playwright (异步) | UI 自动化测试 |
| pytest + pytest-asyncio | 测试运行器 |
| pytest-cov | 代码覆盖率 |
| locust | 性能/负载测试 |
| allure-pytest | 交互式测试报告 |
| pytest-html | HTML 报告 |
| httpx | 异步 HTTP 客户端 |

### 2.2 目录结构

```
tests/web/
├── conftest.py                    # 全局 fixtures
├── pytest.ini                     # pytest 配置
│
├── dashboard/                     # 仪表盘域
│   ├── ui/
│   │   └── test_dashboard_ui.py
│   ├── api/
│   │   └── test_dashboard_api.py
│   └── integration/
│       └── test_dashboard_e2e.py
│
├── accounts/                      # 账户域
│   ├── ui/
│   │   ├── test_accounts_list.py
│   │   ├── test_account_detail.py
│   │   ├── test_account_ticket.py
│   │   └── test_account_actions.py
│   ├── api/
│   │   ├── test_accounts_api.py
│   │   ├── test_account_step.py
│   │   ├── test_account_reconfigure.py
│   │   └── ... (17 个端点)
│   └── integration/
│       ├── test_account_lifecycle.py
│       └── test_account_workflow.py
│
├── data/                          # 数据域
│   ├── ui/
│   ├── api/
│   └── integration/
│
├── research/                      # 研究域
│   ├── ui/
│   ├── api/
│   └── integration/
│
├── ops/                           # 运维域
│   ├── ui/
│   ├── api/
│   └── integration/
│
├── performance/                   # 性能测试
│   ├── test_page_load.py
│   ├── test_api_response.py
│   ├── test_concurrent.py
│   └── locustfile.py
│
├── exploratory/                   # 探索性测试
│   ├── test_edge_cases.py
│   ├── test_error_handling.py
│   └── test_boundary_values.py
│
└── reports/                       # 报告生成
    ├── generate_quality_report.py
    └── templates/
```

### 2.3 测试运行命令

```bash
# 运行所有测试
pytest tests/web/ -v --cov=src/quant/web --cov-report=html

# 只运行某个域的测试
pytest tests/web/accounts/ -v

# 只运行 UI 测试
pytest tests/web/ -k "ui" -v

# 只运行 API 测试
pytest tests/web/ -k "api" -v

# 运行性能测试
locust -f tests/web/performance/locustfile.py

# 生成质量报告
python tests/web/reports/generate_quality_report.py
```

## 3. 测试覆盖矩阵

### 3.1 页面测试维度（18 个页面）

每个页面测试以下维度：

| 测试维度 | 测试内容 | 验证方式 |
|---------|---------|---------|
| 页面加载 | 页面能正常访问，无 JS 错误 | Playwright 监听 console.error |
| 布局完整性 | 所有预期元素存在且可见 | 选择器验证 |
| 数据展示 | API 数据正确渲染到页面 | 对比 API 返回值和页面文本 |
| 交互功能 | 按钮、链接、表单可点击/可输入 | 模拟用户操作 |
| Tab 切换 | 所有 Tab 可切换，内容正确 | 遍历所有 Tab |
| 表单提交 | 表单验证、提交、反馈 | 正向 + 异常输入 |
| 导航 | 页面内链接、侧边栏、面包屑 | 点击后验证目标页面 |
| 响应式 | 不同视口宽度下布局正常 | 多视口测试 |

### 3.2 API 测试维度（61 个端点）

每个 API 端点测试以下维度：

| 测试维度 | 测试内容 | 验证方式 |
|---------|---------|---------|
| 正向请求 | 合法参数，预期返回 | 状态码 200 + 数据结构 |
| 参数校验 | 缺少必填参数、无效参数类型 | 4xx 状态码 + 错误消息 |
| 资源不存在 | 访问不存在的账户/数据 | 404 或错误提示 |
| 权限检查 | （如有）未授权访问 | 401/403 |
| 幂等性 | 重复请求结果一致 | 多次调用对比 |
| 状态变更 | POST/PUT 后数据确实改变 | 请求前后对比 |
| 并发安全 | 同时请求不冲突 | 并发测试 |
| 响应时间 | 响应在可接受范围内 | < 阈值（如 2s） |

### 3.3 探索性测试

| 测试类别 | 测试场景 |
|---------|---------|
| 边界值 | 极大/极小数值、空字符串、超长字符串、特殊字符 |
| 异常流程 | 网络中断恢复、服务器错误处理、超时处理 |
| 操作序列 | 快速连续点击、未完成操作切换页面、浏览器后退 |
| 数据一致性 | 页面显示与 API 数据一致、多标签页数据同步 |
| 极端情况 | 0 条数据、1000+ 条数据、并发操作同一账户 |

### 3.4 性能测试

| 测试类型 | 指标 | 阈值 |
|---------|------|------|
| 页面加载 | First Contentful Paint | < 2s |
| 页面加载 | Time to Interactive | < 5s |
| API 响应 | P50 / P95 / P99 | < 500ms / < 2s / < 5s |
| 并发 | 10 用户同时访问 | 无错误，响应 < 3s |
| 内存 | 长时间运行内存泄漏 | 增长 < 50MB/小时 |
| 数据库 | 慢查询识别 | > 1s 的查询标记 |

### 3.5 各域详细测试清单

**仪表盘（1 页面 + ~5 API）**
- UI: 页面加载、卡片数据、图表渲染、快捷操作链接
- API: 汇总数据、告警计数、健康检查
- 集成: 完整仪表盘加载流程

**账户域（4 页面 + 17 API）**
- UI: 列表页、详情页（7 Tab）、调仓清单、账户操作
- API: 列表、详情、创建、推进、核对、重定基、调配置、净值历史、调仓清单、导入成交、现金流水、持仓修正、对账、风险报告、执行统计、现金登记、确认无成交
- 集成: 建账 → 推进 → 查看 → 调仓 → 核对 完整流程

**数据域（4 页面 + 14 API）**
- UI: 概览、标的管理、交易日历、数据更新
- API: 数据状态、标的列表、日历查询、数据更新触发、数据源健康度、数据版本、覆盖管理
- 集成: 数据更新 → 验证 → 标的一致性检查

**研究域（5 页面 + 11 API）**
- UI: 概览、回测、网格搜索、推断、试验
- API: 回测执行、结果查询、网格参数、推断执行、试验管理、前向跟踪
- 集成: 配置回测 → 执行 → 查看结果 → 网格优化

**运维域（4 页面 + 10 API）**
- UI: 告警、证券、设置、阶段
- API: 告警列表、告警确认、证券查询、设置读写、阶段状态、日志查询
- 集成: 告警触发 → 查看 → 确认 → 关闭

## 4. 测试基础设施

### 4.1 测试数据管理

原则：使用现有数据（paper1, Test1），不创建新账户，测试后不清理。

```python
# conftest.py 核心 fixtures

@pytest.fixture(scope="session")
def base_url():
    """测试用的服务器地址"""
    return "http://127.0.0.1:8000"

@pytest.fixture(scope="session")
def test_accounts():
    """现有测试账户列表"""
    return ["paper1", "Test1"]

@pytest.fixture
def browser_context(page):
    """带错误监听的浏览器上下文"""
    errors = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    return {"page": page, "errors": errors}

@pytest.fixture
def api_client(base_url):
    """API 测试客户端（httpx）"""
    return httpx.AsyncClient(base_url=base_url)

@pytest.fixture
def account_state(api_client, test_accounts):
    """获取账户当前状态（用于前后对比）"""
    async def _get_state(name):
        resp = await api_client.get(f"/api/accounts/{name}")
        return resp.json()
    return _get_state
```

### 4.2 性能测试基础设施

```python
# locustfile.py

from locust import HttpUser, task, between

class QuantWebUser(HttpUser):
    wait_time = between(1, 3)

    @task(3)
    def view_dashboard(self):
        self.client.get("/")

    @task(5)
    def view_account_detail(self):
        self.client.get("/accounts/paper1")

    @task(2)
    def get_account_api(self):
        self.client.get("/api/accounts/paper1")

    # ... 其他任务按权重分配
```

### 4.3 失败截图

```python
@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call" and report.failed:
        page = item.funcargs.get("page")
        if page:
            screenshot_path = f"reports/screenshots/{item.name}.png"
            await page.screenshot(path=screenshot_path)
            allure.attach.file(screenshot_path, name="failure_screenshot")
```

## 5. 质量报告

### 5.1 报告结构

```
reports/quality_report_YYYY-MM-DD.md

# 量化 Web 系统质量评估报告
# 生成时间：2026-11-26

## 1. 测试概览
- 测试执行时间：XX 分钟
- 测试总数：XX
- 通过：XX (XX%)
- 失败：XX
- 跳过：XX

## 2. 代码覆盖率
- 行覆盖率：XX%
- 分支覆盖率：XX%
- 函数覆盖率：XX%
- 未覆盖代码热点：[列表]

## 3. 各域测试结果
### 3.1 仪表盘
- UI 测试：X/X 通过
- API 测试：X/X 通过
- 集成测试：X/X 通过

### 3.2 账户域
...

## 4. 性能指标
### 4.1 页面加载性能
| 页面 | FCP | TTI | DOM 大小 | 状态 |
|------|-----|-----|---------|------|

### 4.2 API 响应性能
| 端点 | P50 | P95 | P99 | 状态 |
|------|-----|-----|-----|------|

### 4.3 并发测试
- 最大并发用户数：XX
- 错误率：XX%
- 平均响应时间：XX ms

## 5. 已知问题清单
| ID | 严重程度 | 描述 | 影响范围 | 复现步骤 |
|----|---------|------|---------|---------|

## 6. 风险评估
| 风险项 | 等级 | 说明 | 建议 |
|--------|------|------|------|

## 7. 改进建议
...
```

## 6. CI 集成

```yaml
# .github/workflows/web-tests.yml
name: Web Tests

on:
  push:
    paths:
      - 'src/quant/web/**'
      - 'tests/web/**'
  schedule:
    - cron: '0 2 * * *'  # 每天凌晨 2 点

jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4

      - name: Setup Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      - name: Install dependencies
        run: |
          uv sync
          uv run playwright install chromium

      - name: Start web server
        run: uv run uvicorn quant.web.main:create_app --factory &

      - name: Run functional tests
        run: pytest tests/web/ -v --cov --tb=short

      - name: Run performance tests
        run: locust -f tests/web/performance/locustfile.py --headless -u 10 -r 2 --run-time 60s

      - name: Generate report
        run: python tests/web/reports/generate_quality_report.py

      - name: Upload report
        uses: actions/upload-artifact@v4
        with:
          name: quality-report
          path: reports/
```

## 7. 实施阶段

| 阶段 | 内容 | 预计时间 |
|------|------|---------|
| 1 | 框架搭建 | 2-3 小时 |
| 2 | API 测试（61 端点） | 6-8 小时 |
| 3 | UI 测试（18 页面） | 8-10 小时 |
| 4 | 集成测试 | 4-5 小时 |
| 5 | 性能测试 | 3-4 小时 |
| 6 | 探索性测试 | 3-4 小时 |
| 7 | 报告与文档 | 2-3 小时 |
| **合计** | | **28-37 小时** |

## 8. 交付物

| 交付物 | 路径 | 说明 |
|--------|------|------|
| 测试代码 | `tests/web/` | 分层测试套件 |
| pytest 配置 | `tests/web/pytest.ini` | 测试运行配置 |
| 全局 fixtures | `tests/web/conftest.py` | 浏览器、API 客户端等 |
| 性能测试 | `tests/web/performance/locustfile.py` | Locust 负载测试 |
| 报告生成器 | `tests/web/reports/generate_quality_report.py` | 质量报告 |
| 质量报告 | `reports/quality_report_YYYY-MM-DD.md` | 首次执行报告 |
| CI 配置 | `.github/workflows/web-tests.yml` | GitHub Actions |
| 测试文档 | `docs/testing/WEB_TEST_GUIDE.md` | 如何运行测试 |
| 维护指南 | `docs/testing/WEB_TEST_MAINTENANCE.md` | 如何添加新测试 |
| 覆盖率报告 | `htmlcov/` | HTML 覆盖率报告 |
| Allure 报告 | `allure-results/` | 交互式测试报告 |

## 9. 质量门禁

| 指标 | 门禁 |
|------|------|
| UI 测试通过率 | >= 95% |
| API 测试通过率 | >= 98% |
| 集成测试通过率 | 100% |
| 行覆盖率 | >= 80% |
| API P95 响应时间 | < 2s |
| 页面 TTI | < 5s |
| 严重 bug 数 | 0 |
