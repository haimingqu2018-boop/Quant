---
name: module-backtest
description: 回测内核 - 账户、撮合、指标、逐日推进
metadata:
  type: project
  domain: 回测与风控
---

# 回测模块 (backtest)

## 元数据
- 路径：`src/quant/backtest/`
- 类型：业务逻辑层（核心引擎）
- 依赖模块：`quant.market`、`quant.strategy`、`quant.config`、`quant.risk`
- 被依赖方：research、paper、live

## 概述
回测内核是系统的核心引擎，实现逐日推进账户。回测、模拟盘、实盘共用同一套账户与撮合代码。每个交易日的顺序：解除 T+1 → 资金进出 → 分红到账 → 除权除息 → 持仓修正 → 执行委托 → 清理未成交 → 估值 → 生成信号。

## 核心职责
- **逐日推进**：Simulator.step() 是核心，回测/模拟盘/实盘共用
- **账户管理**：现金、持仓、委托、分红、T+1 限制
- **撮合规则**：开盘价+滑点成交，涨跌停价约束，买入限价保护
- **业绩指标**：年化收益、夏普比率、最大回撤、换手率
- **费用计算**：佣金、印花税、过户费、滑点

## 目录结构
```
backtest/
├── __init__.py           # 模块入口
├── runner.py             # 回测运行器（BacktestResult）
├── simulator.py          # 逐日推进（Simulator、SimConfig、DayRecord）
├── account.py            # 账户（Account、Position、Order、Fill）
├── metrics.py            # 业绩指标（summarize、drawdown、relative）
└── rules.py              # 撮合规则（整手、限价、涨跌停）
```

## 关键类与接口

### runner.py - 回测运行器
```python
@dataclass
class BacktestResult:
    records: list[DayRecord]
    initial_cash: float
    start: pd.Timestamp

    @property
    def nav(self) -> pd.Series:
        """净值序列，起点为 1。"""

    @property
    def equity(self) -> pd.Series:
        """每日权益（市值+现金）。"""

    @property
    def fills(self) -> pd.DataFrame:
        """全部成交记录。"""

    @property
    def rejected(self) -> pd.DataFrame:
        """被拒绝的委托及原因。"""

    @property
    def events(self) -> pd.DataFrame:
        """分红、拆分、资金进出事件。"""

    def summary(self, benchmark: pd.Series | None = None) -> dict:
        """回测摘要：年化收益、夏普、最大回撤、换手率等。"""

def run_backtest(
    market: MarketData,
    universe: Universe,
    costs: CostModel,
    strategy: Strategy,
    start: date | pd.Timestamp,
    end: date | pd.Timestamp,
    initial_cash: float = 20000.0,
    config: SimConfig | None = None,
    overlay: Overlay | None = None,
) -> BacktestResult:
    """运行一次回测。"""
```

### simulator.py - 逐日推进
```python
class Strategy(Protocol):
    """策略协议：策略只需实现这两个方法。"""
    name: str
    def is_signal_day(self, day: pd.Timestamp) -> bool: ...
    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]: ...

@dataclass(frozen=True)
class SimConfig:
    cash_buffer: float = 0.01           # 留作现金的比例
    rebalance_band: float = 0.05        # 权重偏离不到这个比例就不调整
    price_band: float = 0.02            # 买入限价：开盘价高出参考价这么多就不追
    sell_band: float | None = None      # 卖出限价
    dividend_lag: int = 7               # 现金分红在除息生效后几个交易日到账
    min_carry_fraction: float = 0.05    # 没买够的买单，剩余金额不到这个比例就放弃
    etf_buy_protection: bool = True     # ETF 溢价保护

@dataclass
class DayRecord:
    date: str
    cash: float
    equity: float
    units: float
    nav: float
    positions: dict[str, int]
    receivable: float = 0.0
    fills: list[Fill] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    orders: list[Order] = field(default_factory=list)
    signal: dict | None = None
    risk: dict | None = None
    stale: list[str] = field(default_factory=list)

class Simulator:
    def __init__(
        self,
        market: MarketData,
        universe: Universe,
        costs: CostModel,
        strategy: Strategy,
        config: SimConfig | None = None,
        overlay: Overlay | None = None,
    ) -> None: ...

    def step(
        self,
        account: Account,
        day: pd.Timestamp,
        broker_fills: list[Fill] | None = None,  # 实盘导入真实成交
        deposit: float = 0.0,                      # 资金转入
        adjustment: float = 0.0,                   # 现金修正
        allow_signal: bool = True,                 # 是否出信号
        allow_execution: bool = True,              # 是否撮合
        position_adjustments: dict[str, int] | None = None,
        freeze: bool = False,                      # 量化关闭
        signal_day: bool | None = None,            # 覆盖信号日判断
    ) -> DayRecord:
        """推进一个交易日。"""
```

### account.py - 账户
```python
@dataclass
class Position:
    shares: int          # 持仓份额
    sellable: int        # 今天可卖数量（T+1 品种当天买入的不可卖）
    cost: float          # 持仓总成本（含买入费用）

@dataclass
class Order:
    symbol: str
    side: str            # buy | sell
    quantity: int
    created: str         # 生成这笔委托的信号日
    close_position: bool = False
    reference_price: float = 0.0

@dataclass
class Fill:
    date: str
    symbol: str
    side: str
    quantity: int
    price: float
    amount: float
    commission: float
    stamp_duty: float
    transfer_fee: float
    reference_price: float = 0.0
    open_price: float = 0.0
    source: str = "sim"  # sim | broker

    @property
    def fees(self) -> float: ...

@dataclass
class Account:
    cash: float
    units: float         # 份额数，净值 = 总资产 ÷ 份额
    positions: dict[str, Position]
    pending: list[Order]
    receivables: list[Receivable]
    last_day: str | None
    contributed: float
    risk_state: dict     # 风险覆盖层状态

    @classmethod
    def open(cls, cash: float) -> Account:
        """开户。"""

    def shares(self, symbol: str) -> int: ...
    def sellable(self, symbol: str) -> int: ...
    def release_t1(self) -> None:
        """新的一天开始：昨天买入的全部可卖。"""
    def apply_fill(self, fill: Fill, t0: bool) -> None: ...
    def declare_dividend(self, symbol, cash_per_share, ex_date, booked) -> float: ...
    def collect_receivables(self, booked_upto: str | None) -> float: ...
    def deposit(self, amount: float, nav: float) -> None: ...
    def to_dict(self) -> dict: ...
    @classmethod
    def from_dict(cls, data: dict) -> Account: ...
```

### metrics.py - 业绩指标
```python
TRADING_DAYS_PER_YEAR = 244

def drawdown(nav: pd.Series) -> pd.Series:
    """回撤序列。"""

def max_drawdown_info(nav: pd.Series) -> dict:
    """最大回撤的幅度、峰值日、谷底日、回到前高的日期、最长水下天数。"""

def summarize(nav: pd.Series) -> dict:
    """回测摘要：年化收益、年化波动、夏普、最大回撤、卡尔玛比率。"""

def yearly_returns(nav: pd.Series) -> pd.Series:
    """每个自然年的收益率。"""

def relative(nav: pd.Series, benchmark: pd.Series) -> dict:
    """相对基准：年化超额、跟踪误差、信息比率、相关系数。"""

def trading_stats(fills: pd.DataFrame, equity: pd.Series, years: float) -> dict:
    """换手与成本：年换手率、总费用、滑点成本。"""
```

## 使用方式

### 运行回测
```python
from quant.backtest.runner import run_backtest
from quant.market import MarketData
from quant.config import load_universe, load_costs
from quant.strategy.etf_rotation import EtfRotation

market = MarketData.load()
universe = load_universe()
costs = load_costs()

strategy = EtfRotation(
    symbols=universe.symbols,
    lookback=60,
    top_k=2,
    frequency="weekly",
)

result = run_backtest(
    market=market,
    universe=universe,
    costs=costs,
    strategy=strategy,
    start="2020-01-01",
    end="2024-12-31",
    initial_cash=20000.0,
)

# 查看结果
summary = result.summary()
print(f"年化收益：{summary['annual_return']:.2%}")
print(f"夏普比率：{summary['sharpe']:.2f}")
print(f"最大回撤：{summary['max_drawdown']:.2%}")

# 成交记录
fills = result.fills
print(f"成交笔数：{len(fills)}")
```

### 逐日推进（模拟盘/实盘）
```python
from quant.backtest.simulator import Simulator, SimConfig
from quant.backtest.account import Account

config = SimConfig(
    cash_buffer=0.01,
    rebalance_band=0.05,
    price_band=0.02,
    dividend_lag=7,
)

simulator = Simulator(market, universe, costs, strategy, config)
account = Account.open(cash=20000.0)

# 逐日推进
for day in trading_days:
    record = simulator.step(account, day)
    print(f"{record.date}: 净值 {record.nav:.4f}, 权益 {record.equity:.2f}")
```

### 导入真实成交（实盘对账）
```python
# 实盘时，broker_fills 用真实成交代替模拟撮合
record = simulator.step(
    account,
    day,
    broker_fills=[
        Fill(
            date="2024-12-31",
            symbol="510300.SH",
            side="buy",
            quantity=1000,
            price=4.12,
            amount=4120.0,
            commission=2.06,
            stamp_duty=0.0,
            transfer_fee=0.04,
            source="broker",
        )
    ],
)
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                      MarketData                              │
│                   (日线、除权除息)                              │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      Simulator                               │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  每个交易日的顺序：                                    │   │
│  │  1. release_t1() - 解除 T+1 限制                     │   │
│  │  2. deposit() - 资金进出                              │   │
│  │  3. collect_receivables() - 分红到账                   │   │
│  │  4. _apply_actions() - 除权除息                       │   │
│  │  5. adjust_position() - 持仓修正（实盘）                │   │
│  │  6. 执行挂起的委托（先卖后买）                          │   │
│  │  7. 清理没有成交完的买单                               │   │
│  │  8. 按收盘价估值                                       │   │
│  │  9. 信号日生成下一个交易日的委托                         │   │
│  └─────────────────────────────────────────────────────┘   │
└──────────────────────────┬──────────────────────────────────┘
                           │ DayRecord
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   BacktestResult                             │
│              (净值、成交、事件、摘要)                           │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- 撮合参数在 SimConfig 中设置
- 费用参数在 CostModel 中设置（见 config 模块）

## 注意事项

### 常见陷阱
1. **T+1 限制**：当天买入的 ETF 当天不可卖出
2. **信号延迟**：第 9 步用截至当天收盘的数据生成信号，第 6 步执行的是更早的信号日生成的委托，不存在用未来数据交易
3. **整手限制**：ETF 买入按 100 份整手，卖出可以卖零头
4. **涨跌停价**：买入价不能高于涨停价，卖出价不能低于跌停价
5. **ETF 溢价保护**：溢价率超过阈值时拒绝买入，标记为 PREMIUM_GUARD
6. **分红到账延迟**：默认除息生效后 7 个交易日到账（可配置）
7. **权重偏离带宽**：偏离不到 rebalance_band（默认 5%）时不调整，省掉不必要的佣金

### 性能考量
- 逐日推进，每天 O(持仓数 + 委托数)
- 全市场 20 年回测约需 10-30 秒

### 线程安全
- Account 可变，多线程需加锁
- Simulator 无状态，线程安全

## 关联模块
- [[module-strategy]] - 策略提供信号
- [[module-data]] - 数据层提供日线
- [[module-risk]] - 风险覆盖层改写权重
- [[module-research]] - 研究流程消费回测
- [[module-paper]] - 模拟盘复用撮合代码
- [[module-live]] - 实盘复用撮合代码
