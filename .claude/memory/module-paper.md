---
name: module-paper
description: 模拟盘 - 账户日志、逐日推进、回放核对
metadata:
  type: project
  domain: 交易执行
---

# 模拟盘模块 (paper)

## 元数据
- 路径：`src/quant/paper/`
- 类型：业务逻辑层
- 依赖模块：`quant.backtest`、`quant.config`、`quant.market`、`quant.strategy`、`quant.risk`
- 被依赖方：ops（CLI 命令）

## 概述
模拟盘模块实现账户日志系统：每个账户一个目录，account.json 保存建账时的全部配置（策略参数、标的池、费率），journal.jsonl 每处理完一个交易日追加一行。账户的当前状态永远从日志最后一行恢复，任何一天的结果都可以用日志里记下的输入重新算一遍来核对。

## 核心职责
- **账户创建**：冻结建账时的配置（策略、标的池、费率）
- **日志管理**：只追加的 journal.jsonl，每行包含当日记录和账户状态
- **逐日推进**：复用 backtest.Simulator.step()
- **回放核对**：用日志里的输入重新算一遍，检查数据是否被改写
- **重新定基**：查明原因后声明从某天起以日志为准

## 目录结构
```
paper/
├── __init__.py           # 模块入口
├── ledger.py             # 账户日志（核心）
└── daily.py              # 每日流程
```

## 关键类与接口

### ledger.py - 账户日志
```python
PAPER, LIVE = "paper", "live"

class LedgerError(RuntimeError):
    pass

@dataclass
class AccountConfig:
    name: str
    mode: str                    # paper | live
    initial_cash: float
    start: str                   # 第一个要处理的交易日
    strategy: dict               # 策略的「类型 + 参数」
    sim: dict                    # 撮合设定
    universe: dict               # 建账时的标的池
    costs: dict                  # 建账时的费率
    risk: dict                   # 风险覆盖层规则
    created: str = ""

    def build_universe(self) -> Universe: ...
    def build_costs(self) -> CostModel: ...
    def build_strategy(self): ...
    def build_overlay(self) -> risk_overlay.Overlay: ...

@dataclass
class DayInputs:
    """某个交易日来自外部的输入。"""
    fills: list[dict] | None = None  # None 表示「没有提供」，空列表表示「确认没有成交」
    deposit: float = 0.0
    adjustment: float = 0.0
    note: str = ""
    positions: dict[str, int] = field(default_factory=dict)

def account_dir(name: str) -> Path:
    """账户目录：data/accounts/{name}/"""

def create_account(
    config: AccountConfig,
    universe: Universe | None = None,
    costs: CostModel | None = None,
    risk: dict | None = None,
) -> Path:
    """新建账户。"""

def load_account(name: str) -> tuple[Account, Ledger]:
    """加载账户：从日志最后一行恢复状态。"""

class Ledger:
    """账户日志。"""

    def __init__(self, name: str) -> None: ...

    @property
    def config(self) -> AccountConfig: ...

    @property
    def last_day(self) -> str | None: ...

    @property
    def account(self) -> Account: ...

    def nav_history(self) -> pd.Series: ...

    def step(
        self,
        day: pd.Timestamp,
        fills: list[dict] | None = None,
        deposit: float = 0.0,
        adjustment: float = 0.0,
        note: str = "",
        positions: dict[str, int] | None = None,
        allow_signal: bool = True,
        allow_execution: bool = True,
        freeze: bool = False,
    ) -> dict:
        """推进一个交易日，追加到日志。"""

    def rebase(self, day: str, note: str) -> None:
        """重新定基：从这天起以日志为准，之前的差异不再追究。"""
```

### daily.py - 每日流程
```python
def daily_step(
    ledger: Ledger,
    market: MarketData,
    asof: date,
    inputs: DayInputs | None = None,
) -> dict:
    """每日推进：加载市场数据 → 推进账户 → 记录日志。"""

def replay(ledger: Ledger, market: MarketData, end: date) -> list[dict]:
    """回放：从账户起点重新算到 end，用于核对。"""

def verify(ledger: Ledger, market: MarketData) -> list[str]:
    """核对：用日志里的输入重新算一遍，返回不一致的地方。"""
```

## 使用方式

### 创建账户
```python
from quant.paper.ledger import create_account, AccountConfig
from quant.config import load_universe, load_costs

universe = load_universe()
costs = load_costs()

config = AccountConfig(
    name="etf_rotation_default",
    mode="paper",
    initial_cash=20000.0,
    start="2024-01-01",
    strategy={
        "type": "rotation",
        "lookback": 60,
        "top_k": 2,
        "frequency": "weekly",
    },
    sim={
        "cash_buffer": 0.01,
        "rebalance_band": 0.05,
        "price_band": 0.02,
        "dividend_lag": 7,
    },
    risk={
        "max_weight": 0.3,
        "drawdown_tiers": [[0.05, 0.8], [0.10, 0.5]],
    },
)

path = create_account(config, universe=universe, costs=costs)
print(f"账户已创建：{path}")
```

### 加载账户
```python
from quant.paper.ledger import load_account

account, ledger = load_account("etf_rotation_default")

print(f"账户名：{ledger.config.name}")
print(f"模式：{ledger.config.mode}")
print(f"最后处理日：{ledger.last_day}")
print(f"现金：{account.cash:.2f}")
print(f"持仓：{list(account.positions.keys())}")
```

### 每日推进
```python
from quant.paper.daily import daily_step
from quant.paper.ledger import DayInputs
from quant.market import MarketData

market = MarketData.load()

# 实盘时导入成交
inputs = DayInputs(
    fills=[...],  # 从券商导入的成交
    deposit=0.0,
    adjustment=0.0,
)

# 模拟盘时不导入成交
inputs = None

result = daily_step(
    ledger=ledger,
    market=market,
    asof=date.today(),
    inputs=inputs,
)

print(f"日期：{result['date']}")
print(f"净值：{result['nav']:.4f}")
print(f"权益：{result['equity']:.2f}")
```

### 回放核对
```python
from quant.paper.daily import replay, verify

# 回放：从起点重新算
records = replay(ledger, market, end=date.today())

# 核对：检查不一致
diffs = verify(ledger, market)
if diffs:
    print("发现不一致：")
    for d in diffs:
        print(f"  - {d}")
else:
    print("核对一致")
```

### 重新定基
```python
# 查明原因后，声明从某天起以日志为准
ledger.rebase(
    day="2024-06-01",
    note="数据源改写了历史数据，已确认账面正确",
)
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                   data/accounts/{name}/                      │
│  - account.json: 建账配置（策略、标的池、费率）                  │
│  - journal.jsonl: 每交易日追加一行                             │
│  - inputs/: 等待处理的外部输入                                 │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      Ledger                                  │
│  - load_account(): 从日志最后一行恢复状态                       │
│  - step(): 推进一天，追加到日志                                │
│  - nav_history(): 净值序列                                    │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   Simulator.step()                           │
│              (复用回测内核)                                    │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- 账户配置在 `data/accounts/{name}/account.json`
- 建账时冻结的配置不再随全局文件变化

## 注意事项

### 常见陷阱
1. **配置冻结**：建账时的标的池和费率写进 account.json，之后全局文件变动不影响已有账户
2. **日志只追加**：journal.jsonl 每行包含当日记录和账户状态，不改写
3. **状态恢复**：账户状态永远从日志最后一行恢复
4. **回放核对**：用日志里的输入重新算一遍，检查数据是否被改写
5. **重新定基**：查明原因后可以「重新定基」，声明从某天起以日志为准
6. **DayInputs.fills**：None 表示「没有提供」，空列表表示「确认当天没有成交」
7. **模拟盘 vs 实盘**：模拟盘用模拟撮合，实盘导入真实成交

### 性能考量
- 日志追加 O(1)
- 状态恢复 O(日志行数)
- 回放 O(日志行数 × 持仓数)

### 线程安全
- Ledger 可变，多线程需加锁

## 关联模块
- [[module-backtest]] - 复用 Simulator
- [[module-execution]] - 成交导入
- [[module-live]] - 实盘账户
- [[module-ops]] - CLI 命令消费账户
