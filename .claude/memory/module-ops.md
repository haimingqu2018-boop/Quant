---
name: module-ops
description: 运营模块 - CLI 命令、驾驶舱、告警、阶段记录
metadata:
  type: project
  domain: 运营与基建
---

# 运营模块 (ops)

## 元数据
- 路径：`src/quant/ops/`
- 类型：应用层（CLI 入口）
- 依赖模块：所有其他模块
- 被依赖方：用户、定时调度

## 概述
运营模块是系统的 CLI 入口，提供所有命令的调度。包括数据管理、回测运行、模拟盘/实盘操作、驾驶舱展示、告警通知、阶段记录等。使用 Typer 构建命令行，Rich 展示格式化输出。

## 核心职责
- **数据管理**：更新数据、校验、健康度检查
- **回测运行**：运行回测、参数网格、研究流程
- **账户操作**：创建账户、每日推进、成交导入
- **驾驶舱**：展示系统状态、数据源健康度
- **告警**：数据问题、风控触发、系统异常
- **阶段记录**：记录每日运行结果

## 目录结构
```
ops/
├── __init__.py                   # 模块入口
├── cli.py                        # CLI 主入口（Typer）
├── commands_data.py              # 数据管理命令
├── commands_control.py           # 控制命令（开关、模式）
├── commands_live.py              # 实盘命令
├── commands_account.py           # 账户命令
├── commands_research.py          # 研究命令
├── commands_observability.py     # 可观测性命令（驾驶舱、告警）
├── dashboard.py                  # 驾驶舱
├── alerts.py                     # 告警
├── stages.py                     # 阶段记录
├── report.py                     # 报告生成
├── notify.py                     # 通知
├── html.py                       # HTML 输出
└── params.py                     # 参数解析
```

## 关键类与接口

### cli.py - CLI 主入口
```python
app = typer.Typer(no_args_is_help=True)
console = Console()

@app.callback()
def main() -> None:
    """A 股中低频量化：研究、回测、模拟盘。"""

# 数据管理命令
@app.command("probe-sources")
def probe_sources(group=None, timeout=90.0): ...

@app.command("fetch-tdx-package")
def fetch_tdx_package(): ...

@app.command("fetch-daily")
def fetch_daily(code, source=None, kind=None, start=None, end=None): ...

@app.command("update-data")
def update_data(): ...

# 回测命令
@app.command("backtest")
def backtest(...): ...

@app.command("grid-search")
def grid_search(...): ...

# 研究命令
@app.command("research-trial")
def research_trial(...): ...

# 账户命令
@app.command("account-create")
def account_create(...): ...

@app.command("account-step")
def account_step(...): ...

@app.command("account-show")
def account_show(...): ...

# 实盘命令
@app.command("live-run")
def live_run(...): ...

@app.command("live-import-fills")
def live_import_fills(...): ...

# 可观测性命令
@app.command("dashboard")
def dashboard(): ...

@app.command("alerts")
def alerts_show(...): ...

@app.command("health")
def health_check(): ...
```

### dashboard.py - 驾驶舱
```python
def render_dashboard() -> str:
    """渲染驾驶舱：数据源状态、账户状态、最近告警。"""

def data_source_status() -> dict:
    """数据源健康度。"""

def account_status(name: str) -> dict:
    """账户状态：净值、持仓、最近交易。"""
```

### alerts.py - 告警
```python
@dataclass
class Alert:
    level: str          # info | warning | error
    source: str         # 来源
    message: str
    timestamp: str

def record_alert(alert: Alert) -> None:
    """记录告警到 alerts.jsonl。"""

def read_alerts(since: str | None = None) -> list[Alert]:
    """读取告警。"""

def check_alerts() -> list[Alert]:
    """检查当前是否有告警。"""
```

### stages.py - 阶段记录
```python
@dataclass
class StageRecord:
    date: str
    phase: str          # fetch | validate | signal | execute
    status: str         # success | failure | skipped
    details: dict

def record_stage(record: StageRecord) -> None:
    """记录阶段。"""

def read_stages(date: str) -> list[StageRecord]:
    """读取某天的阶段记录。"""
```

### report.py - 报告生成
```python
def generate_daily_report(date: str) -> str:
    """生成每日报告。"""

def generate_backtest_report(result: BacktestResult) -> str:
    """生成回测报告。"""
```

## 使用方式

### 数据管理
```bash
# 探测数据源
quant probe-sources

# 下载通达信日线包
quant fetch-tdx-package

# 获取单只证券日线
quant fetch-daily 510300.SH --source tdx sina

# 更新全部数据
quant update-data
```

### 回测
```bash
# 运行单次回测
quant backtest --strategy rotation --lookback 60 --top-k 2 \
    --start 2020-01-01 --end 2024-12-31

# 参数网格搜索
quant grid-search --lookback 20,40,60 --top-k 1,2,3

# 研究试验
quant research-trial --label design --start 2015-01-01 --end 2020-12-31
```

### 账户操作
```bash
# 创建账户
quant account-create --name etf_rotation_default \
    --mode paper --initial-cash 20000 \
    --strategy rotation --lookback 60 --top-k 2

# 每日推进
quant account-step --name etf_rotation_default --date 2024-12-31

# 显示账户
quant account-show --name etf_rotation_default
```

### 实盘
```bash
# 实盘运行
quant live-run --name etf_rotation_default

# 导入成交
quant live-import-fills --name etf_rotation_default \
    --date 2024-12-31 --fills-path fills.csv
```

### 可观测性
```bash
# 驾驶舱
quant dashboard

# 查看告警
quant alerts --since 2024-12-01

# 健康度检查
quant health
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                      用户 / 定时调度                          │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      CLI (cli.py)                            │
│  - 解析参数                                                   │
│  - 路由到对应命令                                             │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   命令实现                                     │
│  - commands_data.py: 数据管理                                 │
│  - commands_account.py: 账户操作                              │
│  - commands_research.py: 研究流程                             │
│  - commands_live.py: 实盘操作                                 │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   核心模块                                     │
│  - data / backtest / strategy / paper / live                 │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- 无专门配置文件，各命令从对应模块读取配置

## 注意事项

### 常见陷阱
1. **命令路由**：所有命令都通过 cli.py 入口，便于手动执行和定时调度
2. **参数校验**：Typer 自动校验参数类型和范围
3. **输出格式**：使用 Rich 格式化输出，便于阅读
4. **阶段记录**：每日运行的每个阶段都记录到 stages.jsonl
5. **告警记录**：告警追加到 alerts.jsonl，append-only
6. **驾驶舱**：实时展示系统状态，包括数据源健康度、账户状态

### 性能考量
- CLI 启动时间 < 1 秒
- 驾驶舱渲染 < 100 毫秒

### 线程安全
- CLI 单线程执行

## 关联模块
- [[module-data]] - 数据管理命令
- [[module-backtest]] - 回测命令
- [[module-research]] - 研究命令
- [[module-paper]] - 账户命令
- [[module-live]] - 实盘命令
