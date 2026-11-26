# Web 测试运行指南

本文档介绍如何运行量化 Web 系统的自动化测试。

## 前置条件

### 1. 安装 uv

```bash
# Windows (PowerShell)
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"

# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 2. 安装依赖

```bash
cd /d/workspace/claude/quant
uv sync
```

### 3. 安装 Playwright 浏览器

```bash
uv run playwright install chromium --with-deps
```

### 4. 启动 Web 服务

测试需要一个运行中的 Web 服务。在单独的终端中运行：

```bash
uv run uvicorn quant.web.main:create_app --factory --host 127.0.0.1 --port 8000
```

验证服务已启动：

```bash
curl http://127.0.0.1:8000/
```

## 运行测试

### 运行全部测试

```bash
uv run pytest tests/web/ -v
```

### 按域运行测试

```bash
# Dashboard 域
uv run pytest tests/web/dashboard/ -v

# Accounts 域
uv run pytest tests/web/accounts/ -v

# Data 域
uv run pytest tests/web/data/ -v

# Research 域
uv run pytest tests/web/research/ -v

# Ops 域
uv run pytest tests/web/ops/ -v
```

### 按类型运行测试

```bash
# UI 测试（Playwright）
uv run pytest tests/web/ -v -m ui

# API 测试（httpx）
uv run pytest tests/web/ -v -m api

# 集成测试（端到端）
uv run pytest tests/web/ -v -m integration

# 性能测试
uv run pytest tests/web/ -v -m performance

# 探索性测试
uv run pytest tests/web/ -v -m exploratory
```

### 排除性能测试（CI 推荐）

性能测试耗时较长，CI 中通常排除：

```bash
uv run pytest tests/web/ -v -m "not performance"
```

### 带覆盖率运行

```bash
# 生成 HTML 覆盖率报告
uv run pytest tests/web/ -v \
  --cov=src/quant/web \
  --cov-report=html:reports/htmlcov \
  --cov-report=term-missing

# 打开覆盖率报告
# Windows: start reports/htmlcov/index.html
# macOS: open reports/htmlcov/index.html
# Linux: xdg-open reports/htmlcov/index.html
```

### 生成 JSON/XML 覆盖率报告

```bash
# JSON 格式
uv run pytest tests/web/ --cov=src/quant/web --cov-report=json:reports/coverage.json

# XML 格式（CodeCov 兼容）
uv run pytest tests/web/ --cov=src/quant/web --cov-report=xml:reports/coverage.xml
```

## 查看报告

### 质量报告

运行质量报告生成器：

```bash
uv run python tests/web/reports/generate_quality_report.py
```

报告生成在 `reports/quality_report_YYYY-MM-DD.md`。

### HTML 覆盖率报告

```bash
# 生成
uv run pytest tests/web/ --cov=src/quant/web --cov-report=html:reports/htmlcov

# 查看
open reports/htmlcov/index.html  # macOS
start reports/htmlcov/index.html  # Windows
```

## 常见问题

### Q: 测试失败，提示 "Connection refused"

A: Web 服务未启动。请先启动服务：

```bash
uv run uvicorn quant.web.main:create_app --factory
```

### Q: Playwright 测试失败，提示 "Browser not found"

A: 未安装 Playwright 浏览器：

```bash
uv run playwright install chromium
```

### Q: 测试很慢（> 5 分钟）

A: 排除性能测试和探索性测试：

```bash
uv run pytest tests/web/ -v -m "not performance and not exploratory"
```

### Q: 如何只运行某个测试文件？

```bash
uv run pytest tests/web/accounts/ui/test_account_detail.py -v
```

### Q: 如何调试失败的测试？

```bash
# 显示详细输出
uv run pytest tests/web/accounts/ui/test_account_detail.py -v -s

# 非 headless 模式（显示浏览器）
# 修改 tests/web/conftest.py 中的 headless=True 为 headless=False
```

## 测试统计

当前测试覆盖：

| 域 | UI 测试 | API 测试 | 集成测试 | 合计 |
|------|---------|----------|----------|------|
| dashboard | ✓ | ✓ | ✓ | ~30 |
| accounts | ✓ | ✓ | ✓ | ~120 |
| data | ✓ | ✓ | - | ~40 |
| research | ✓ | ✓ | - | ~30 |
| ops | ✓ | ✓ | - | ~40 |
| performance | - | ✓ | - | ~30 |
| exploratory | ✓ | - | - | ~10 |
| **总计** | | | | **~312** |

## 更多信息

- [测试维护指南](./WEB_TEST_MAINTENANCE.md)
- [pytest 文档](https://docs.pytest.org/)
- [Playwright 文档](https://playwright.dev/python/)
