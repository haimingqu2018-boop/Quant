---
name: module-execution
description: 实盘执行 - 调仓清单、成交导入、对账
metadata:
  type: project
  domain: 交易执行
---

# 执行模块 (execution)

## 元数据
- 路径：`src/quant/execution/`
- 类型：业务逻辑层
- 依赖模块：`quant.backtest`、`quant.config`、`quant.market`、`quant.data`
- 被依赖方：ops（CLI 命令）

## 概述
执行模块负责实盘执行的两件事：**调仓清单**（给人看的下单指南）和**成交导入**（从券商客户端导入真实成交并对账）。系统不连接任何交易接口，所有下单都是人工在券商 App 或客户端完成。

## 核心职责
- **调仓清单**：根据账户委托生成 CSV 格式的下单指南
- **下单前检查**：单笔限额、总笔数限额、回撤暂停、现金检查
- **成交导入**：解析券商导出的成交明细（CSV/Excel）
- **成交合并**：同一只证券同一方向的多笔成交合并
- **对账**：账面与券商实际的现金、持仓逐项比较
- **执行质量**：成交率、滑点、费用分析

## 目录结构
```
execution/
├── __init__.py           # 模块入口
├── ticket.py             # 调仓清单与下单前检查
└── fills.py              # 成交导入与对账
```

## 关键类与接口

### ticket.py - 调仓清单
```python
@dataclass(frozen=True)
class RiskLimits:
    trading_enabled: bool          # 出清单的开关
    max_order_amount: float        # 单笔委托金额上限
    max_orders: int                # 单笔数上限
    max_drawdown_pause: float      # 回撤超过这个比例就暂停
    cash_tolerance: float          # 现金容差
    max_order_pct: float = 1.0     # 单笔占总资产上限
    max_turnover_pct: float = 2.0  # 整张清单占总资产上限

@dataclass
class TicketLine:
    symbol: str
    name: str
    side: str                 # buy | sell
    quantity: int
    reference_price: float    # 信号日收盘价
    limit_price: float        # 建议的限价
    amount: float             # 按限价估算的金额
    note: str = ""

@dataclass
class Ticket:
    account: str
    signal_date: str
    trade_date: str
    lines: list[TicketLine]
    blocked: list[str]        # 不出清单的原因
    warnings: list[str]

    @property
    def actionable(self) -> bool:
        """是否可以执行（有委托且没有被阻止）。"""

def load_risk(path: Path | None = None) -> RiskLimits:
    """从 config/risk.toml 加载风控限额。"""

def build_ticket(
    account_name: str,
    account: Account,
    orders: list[Order],
    market: MarketData,
    universe: Universe,
    limits: RiskLimits,
    signal_day: pd.Timestamp,
    trade_day: pd.Timestamp,
    nav_history: pd.Series,
    names: dict[str, str] | None = None,
    price_band: float = 0.02,
    sell_band: float | None = None,
    equity: float | None = None,
) -> Ticket:
    """生成调仓清单。"""

def write_ticket(ticket: Ticket, folder: Path) -> Path:
    """写成 CSV，方便对照着下单。"""
```

### fills.py - 成交导入
```python
# 列名别名（支持各券商客户端的不同列名）
ALIASES = {
    "date": ("成交日期", "日期", "交易日期", ...),
    "symbol": ("证券代码", "代码", ...),
    "side": ("操作", "买卖标志", "买卖方向", ...),
    "quantity": ("成交数量", "数量", ...),
    "price": ("成交均价", "成交价格", ...),
    "amount": ("成交金额", "金额", ...),
    "commission": ("手续费", "佣金", ...),
    "stamp_duty": ("印花税", ...),
    "transfer_fee": ("过户费", ...),
}

class FillImportError(ValueError):
    """成交导入错误。"""

def parse_fills(path: Path, day: pd.Timestamp, universe: Universe) -> list[dict]:
    """读入一个成交文件，只取 day 当天、标的池内的成交。"""

def consolidate(
    rows: list[dict],
    day: pd.Timestamp,
    pending: list[Order],
    market: MarketData,
    universe: Universe,
    costs: CostModel,
) -> list[Fill]:
    """同一只证券同一方向的多笔成交合并成一笔。"""

def dry_run(simulator, account, fills, day, inputs=None) -> str:
    """在账户的副本上试记一遍当天的成交，返回出错原因。"""

def execution_quality(fills, orders, costs) -> pd.DataFrame:
    """把一天的成交与当天要执行的委托逐笔对照：成交率、滑点、费用。"""

def compare_positions(
    account: Account,
    broker_cash: float,
    broker_positions: dict[str, int],
    tolerance: float,
) -> list[dict]:
    """账面与券商实际的现金、持仓逐项比较。"""
```

## 使用方式

### 生成调仓清单
```python
from quant.execution.ticket import build_ticket, write_ticket, load_risk
from quant.paper.ledger import load_account
from quant.market import MarketData

# 加载账户
account, ledger = load_account("etf_rotation_default")

# 获取最新的委托
orders = account.pending

# 生成清单
limits = load_risk()
ticket = build_ticket(
    account_name="etf_rotation_default",
    account=account,
    orders=orders,
    market=MarketData.load(),
    universe=ledger.config.build_universe(),
    limits=limits,
    signal_day=pd.Timestamp("2024-12-30"),
    trade_day=pd.Timestamp("2024-12-31"),
    nav_history=ledger.nav_history(),
)

# 写出 CSV
path = write_ticket(ticket, folder=Path("tickets"))
print(f"清单已写出：{path}")

# 检查是否有阻止项
if ticket.blocked:
    print("清单被阻止：")
    for b in ticket.blocked:
        print(f"  - {b}")
```

### 导入成交
```python
from quant.execution.fills import parse_fills, consolidate

# 解析成交文件
rows = parse_fills(
    path=Path("fills/2024-12-31.csv"),
    day=pd.Timestamp("2024-12-31"),
    universe=universe,
)

# 合并成交
fills = consolidate(
    rows=rows,
    day=pd.Timestamp("2024-12-31"),
    pending=account.pending,
    market=market,
    universe=universe,
    costs=costs,
)

# 试记（dry run）
error = dry_run(simulator, account, fills, day)
if error:
    print(f"试记失败：{error}")
```

### 对账
```python
from quant.execution.fills import compare_positions

# 券商实际的现金和持仓
broker_cash = 18500.0
broker_positions = {"510300.SH": 2000, "510500.SH": 1000}

# 比较
diffs = compare_positions(
    account=account,
    broker_cash=broker_cash,
    broker_positions=broker_positions,
    tolerance=10.0,
)

for d in diffs:
    status = "✓" if d["ok"] else "✗"
    print(f"{status} {d['item']}: 账面 {d['book']}, 券商 {d['broker']}, 差异 {d['diff']}")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                      账户                                    │
│              account.pending (委托列表)                       │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   build_ticket()                             │
│  - 计算限价（按除权除息调整）                                  │
│  - 检查风控限额（单笔、总笔数、回撤）                           │
│  - 生成 TicketLine 列表                                      │
└──────────────────────────┬──────────────────────────────────┘
                           │ Ticket
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   write_ticket()                             │
│              (写成 CSV，供人工下单)                             │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│                   券商客户端导出                               │
│              (成交明细 CSV/Excel)                              │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   parse_fills()                              │
│  - 解析各券商的列名格式                                       │
│  - 只取当天、标的池内的成交                                    │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   consolidate()                              │
│              (同一只证券同一方向合并)                            │
└──────────────────────────┬──────────────────────────────────┘
                           │ list[Fill]
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   账户记账                                    │
│              (broker_fills 传入 simulator.step)               │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- `config/risk.toml`：风控限额
  ```toml
  trading_enabled = true
  max_order_amount = 10000.0
  max_orders = 10
  max_drawdown_pause = 0.15
  cash_tolerance = 100.0
  max_order_pct = 1.0
  max_turnover_pct = 2.0
  ```

## 注意事项

### 常见陷阱
1. **不连接交易接口**：系统只出清单和记账，所有下单都是人工完成
2. **列名别名**：各券商客户端导出的列名不一样，按 ALIASES 匹配
3. **成交合并**：同一只证券同一方向的多笔成交合并成一笔（数量相加、价格按金额加权）
4. **费用估算**：成交文件里没有费用列时按成本模型估算，source 标记为 broker_fee_estimated
5. **对账时间差**：账面把分红记在除息后第 7 个交易日到账，实际会早几天，差额可能是已到账的分红
6. **限价调整**：执行日有除权除息时，限价按除权后的参考价计算
7. **T+1 品种**：当天买入的 ETF 当天不可卖出

### 性能考量
- 成交解析 O(成交行数)
- 对账 O(持仓数)

### 线程安全
- 无状态函数，线程安全

## 关联模块
- [[module-backtest]] - 复用撮合代码
- [[module-paper]] - 账户管理
- [[module-ops]] - CLI 命令消费执行模块
