---
name: module-strategy
description: 策略模块 - ETF 动量轮动、固定权重、调仓频率
metadata:
  type: project
  domain: 策略与研究
---

# 策略模块 (strategy)

## 元数据
- 路径：`src/quant/strategy/`
- 类型：业务逻辑层
- 依赖模块：`quant.market`（DataView）、`quant.data.calendar`
- 被依赖方：backtest、paper、live

## 概述
策略模块实现无状态的信号生成：输入「截至某日的数据视图」和「当前持有的证券」，输出目标权重。核心策略是 ETF 动量轮动（`EtfRotation`），支持波动率倒数加权、趋势过滤、降低换手等机制。每个策略只做一件事：看截至某天收盘的数据，给出目标权重，下一个交易日开盘执行。

## 核心职责
- **信号生成**：根据市场数据计算目标权重
- **调仓频率**：解析周/月/季/自定义频率
- **参数验证**：构造时严格校验参数
- **降换手机制**：hold_rank 保持已持有的 ETF

## 目录结构
```
strategy/
├── __init__.py           # 模块入口，策略注册
├── etf_rotation.py       # ETF 动量轮动、固定权重、买入持有
└── schedule.py           # 调仓频率解析
```

## 关键类与接口

### EtfRotation - ETF 动量轮动
```python
class EtfRotation:
    name = "etf_rotation"
    kind = "rotation"
    title = "动量轮动"
    PARAMS = {
        "lookback": (60, "动量回看的交易日数；可以给多个，得分取各回看期涨幅的平均"),
        "top_k": (1, "持有只数"),
        "min_momentum": (0.0, "得分不高于这个数的不要"),
        "frequency": ("weekly", "调仓频率"),
        "hold_rank": (None, "已持有的只要还在前几名内就不换"),
        "weighting": ("equal", "equal：每只 1/top_k；inverse_vol：按波动率倒数分配"),
        "vol_lookback": (20, "inverse_vol 用多少个交易日的日收益率算波动率"),
        "trend_ma": (None, "趋势过滤：复权价要高于自己最近 N 根行情均价"),
        "fallback": (None, "名额没用完时，剩下的权重给这只证券"),
    }

    def __init__(
        self,
        symbols: list[str],
        lookback: int | list[int] = 60,
        top_k: int = 1,
        min_momentum: float = 0.0,
        frequency: str = "weekly",
        hold_rank: int | None = None,
        weighting: str = "equal",
        vol_lookback: int = 20,
        trend_ma: int | None = None,
        fallback: str | None = None,
    ) -> None: ...

    def scores(self, view: DataView) -> pd.Series:
        """各 ETF 的动量得分，从高到低；不满足条件的不出现。"""

    def select(self, scores: pd.Series, held: list[str], slots=None) -> list[str]:
        """选出要持有的证券。"""

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        """输出目标权重。持有的证券停牌时继续占名额。"""
```

### FixedWeights - 固定权重
```python
class FixedWeights:
    """按固定权重持有，按频率再平衡。"""
    name = "fixed_weights"
    kind = "fixed"
    title = "固定权重"

    def __init__(self, symbols: list[str], weights: dict, frequency: str = "monthly") -> None: ...

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        """当天没有行情的证券不给权重。"""
```

### BuyAndHold - 买入持有
```python
class BuyAndHold:
    """把全部资金放在一只证券上，作为对照。"""
    name = "buy_and_hold"

    def __init__(self, symbol: str) -> None: ...

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        return {self.symbol: 1.0} if pd.notna(view.close([self.symbol])[self.symbol]) else {}
```

### schedule.py - 调仓频率
```python
@dataclass(frozen=True)
class Schedule:
    kind: str      # daily/weekly/biweekly/monthly/quarterly/every
    n: int = 0     # 参数（如 weekly:3 的 3）
    text: str = ""

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        """day 是不是信号日。日历覆盖不到 day 时报 CalendarError。"""

def parse(text: str) -> Schedule:
    """把 weekly:3 这样的写法解析成 Schedule。"""

# 支持的频率写法
FORMS = {
    "daily": "每个交易日",
    "weekly": "每周最后一个交易日",
    "weekly:N": "每周里不晚于星期 N 的最后一个交易日",
    "biweekly": "隔一周的最后一个交易日",
    "monthly": "每月最后一个交易日",
    "monthly:N": "每月第 N 个交易日",
    "quarterly": "每季度最后一个交易日",
    "every:N": "每隔 N 个交易日一次",
}
```

### 辅助函数
```python
TYPES = {EtfRotation.kind: EtfRotation, FixedWeights.kind: FixedWeights}

def build(symbols: list[str], spec: dict):
    """按「类型 + 参数」构造策略。"""

def normalise(symbols: list[str], spec: dict) -> dict:
    """把写法不同、意思相同的参数整理成同一个样子。"""

def required(spec: dict) -> list[str]:
    """这份「类型 + 参数」里还缺哪些必须明确给出的参数。"""
```

## 使用方式

### 构造策略
```python
from quant.strategy.etf_rotation import build

# 动量轮动
strategy = build(
    symbols=["510300.SH", "510500.SH", "159915.SZ"],
    spec={
        "type": "rotation",
        "lookback": [60, 20],  # 多回看期取平均
        "top_k": 2,
        "min_momentum": 0.0,
        "frequency": "weekly",
        "weighting": "inverse_vol",
        "vol_lookback": 20,
        "trend_ma": 60,
        "fallback": "511010.SH",  # 国债 ETF
    }
)

# 固定权重
strategy = build(
    symbols=["510300.SH", "511010.SH"],
    spec={
        "type": "fixed",
        "weights": {"510300.SH": 0.6, "511010.SH": 0.4},
        "frequency": "monthly",
    }
)
```

### 生成信号
```python
from quant.market import MarketData

market = MarketData.load()
view = market.view(end=date(2024, 12, 31))

# 获取目标权重
weights = strategy.target_weights(view, held=["510300.SH"])
# 输出: {"510300.SH": 0.5, "510500.SH": 0.5}
```

### 判断信号日
```python
import pandas as pd

day = pd.Timestamp("2024-12-27")
if strategy.is_signal_day(day):
    print("今天是调仓日")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                   MarketData.view()                          │
│              (截至某日的数据视图)                              │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   策略计算                                    │
│  - scores(): 计算各 ETF 动量得分                             │
│  - select(): 选出要持有的 ETF                                │
│  - target_weights(): 计算目标权重                            │
└──────────────────────────┬──────────────────────────────────┘
                           │ dict[str, float]
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   回测/模拟盘/实盘                             │
│              (按目标权重调仓)                                  │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- 策略参数在构造时传入，无外部配置文件
- 账户配置中的 `rebalance_band`（默认 5 个百分点）决定权重偏离多少才调仓

## 注意事项

### 常见陷阱
1. **停牌处理**：持有的证券停牌占着名额时，那个名额不算"空出来的"
2. **信号日判断**：日历覆盖不到时报 CalendarError，不把"不知道"答成"不是"
3. **参数归一**：`[60, 20]` 与 `[20, 60]` 是同一个策略，统一成从短到长
4. **波动率倒数加权**：算不出波动率的（行情不够或价格几乎没动）保持 1/top_k
5. **fallback 证券**：不受 min_momentum 和 trend_ma 限制，只要求当天有行情

### 性能考量
- 策略是无状态的，不保存历史记录
- 每次调用 `target_weights` 都重新计算，适合回测重放

### 线程安全
- 无状态设计，线程安全

## 关联模块
- [[module-data]] - 数据层提供 DataView
- [[module-backtest]] - 回测消费策略信号
- [[module-paper]] - 模拟盘消费策略信号
- [[module-live]] - 实盘消费策略信号
