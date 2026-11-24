---
name: module-market
description: 行情数据 - 只读访问层、数据视图
metadata:
  type: project
  domain: 运营与基建
---

# 行情模块 (market)

## 元数据
- 路径：`src/quant/market.py`
- 类型：基础设施层
- 依赖模块：`quant.config`、`quant.data`
- 被依赖方：backtest、strategy、paper、live

## 概述
行情模块是行情数据的只读访问层。回测、模拟盘、实盘都通过它取数。核心设计：撮合与估值用未复权价，策略算信号用复权价。只有清洗层里已确认的记录会被读进来；待查的记录对系统来说等同于没有。

## 核心职责
- **数据加载**：从清洗层加载日线数据和除权除息事件
- **数据视图**：DataView 提供截至某日的数据快照
- **复权计算**：计算复权价（含分红再投资）
- **快速查找**：按「证券 + 日期」快速取数

## 目录结构
```
src/quant/
└── market.py               # 行情模块
```

## 关键类与接口

### Bar - 日线数据
```python
@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    volume: float
```

### Action - 除权除息事件
```python
@dataclass(frozen=True)
class Action:
    ex_date: pd.Timestamp    # 除权日
    cash_per_share: float    # 每股分红
    split_ratio: float       # 份额折算比例（>1 表示拆分，<1 表示合并）
```

### MarketData - 行情数据
```python
class MarketData:
    def __init__(
        self,
        bars: dict[str, pd.DataFrame],
        actions: dict[str, pd.DataFrame],
        trading_days: pd.DatetimeIndex,
        until: pd.Timestamp | None = None,
    ) -> None:
        """bars[symbol]：以日期为索引、含开高低收量的表。
        actions[symbol]：已确认的除权除息事件。
        until：只保留这一天及以前的数据，用来证明结果不依赖未来数据。
        """

    @classmethod
    def load(
        cls,
        universe: Universe,
        until: date | pd.Timestamp | None = None,
        extra: tuple[str, ...] = (),
    ) -> MarketData:
        """加载行情数据。"""

    def view(self, end: date | pd.Timestamp | None = None) -> DataView:
        """返回截至 end 的数据视图。"""

    def bar(self, symbol: str, day: pd.Timestamp) -> Bar | None:
        """返回该证券在该日的行情。"""

    def last_close(self, symbol: str, day: pd.Timestamp) -> float | None:
        """返回该证券不晚于该日的最近收盘价。"""

    def last_bar_date(self, symbol: str, day: pd.Timestamp) -> pd.Timestamp | None:
        """返回该证券不晚于该日的最近有行情的日期。"""

    def bars_available(self, symbol: str) -> int:
        """返回该证券有多少根行情。"""

    def pending_actions(
        self, symbol: str, start: pd.Timestamp, end: pd.Timestamp
    ) -> list[Action]:
        """返回 (start, end] 之间的除权除息事件。"""

    def effective_date(self, symbol: str, ex_date: pd.Timestamp) -> pd.Timestamp | None:
        """返回除权事件的生效日（除权日的下一个交易日）。"""
```

### DataView - 数据视图
```python
class DataView:
    """截至某日的数据视图。策略只通过它取数，保证不依赖未来数据。"""

    def __init__(self, market: MarketData, end: pd.Timestamp) -> None: ...

    def close(self, symbols: list[str]) -> pd.Series:
        """返回各证券截至 end 的收盘价。没有行情的返回 NaN。"""

    def adjusted_close(self, symbols: list[str]) -> pd.DataFrame:
        """返回各证券截至 end 的复权收盘价序列（含分红再投资）。"""

    def bars(self, symbol: str) -> pd.DataFrame:
        """返回该证券截至 end 的全部行情。"""

    def bars_available(self, symbol: str) -> int:
        """返回该证券有多少根行情。"""

    def asof(self) -> pd.Timestamp:
        """视图的截止日期。"""
```

## 使用方式

### 加载行情数据
```python
from quant.market import MarketData
from quant.config import load_universe

universe = load_universe()

# 加载全部行情
market = MarketData.load(universe)

# 加载截至某日的行情（用于回测）
market = MarketData.load(universe, until="2024-12-31")
```

### 获取数据视图
```python
# 获取截至某日的数据视图
view = market.view(end=pd.Timestamp("2024-12-31"))

# 获取收盘价
close = view.close(["510300.SH", "510500.SH"])
print(f"收盘价：{close.to_dict()}")

# 获取复权收盘价序列
adjusted = view.adjusted_close(["510300.SH"])
print(f"复权价序列长度：{len(adjusted)}")

# 获取行情
bars = view.bars("510300.SH")
print(f"行情行数：{len(bars)}")
```

### 查询单只证券
```python
# 获取某日的行情
bar = market.bar("510300.SH", pd.Timestamp("2024-12-31"))
if bar:
    print(f"开盘：{bar.open}, 收盘：{bar.close}")

# 获取最近收盘价
close = market.last_close("510300.SH", pd.Timestamp("2024-12-31"))
print(f"最近收盘价：{close}")

# 获取行情数量
count = market.bars_available("510300.SH")
print(f"行情数量：{count}")
```

### 查询除权除息
```python
# 获取区间内的除权除息事件
actions = market.pending_actions(
    "510300.SH",
    start=pd.Timestamp("2024-01-01"),
    end=pd.Timestamp("2024-12-31"),
)

for action in actions:
    print(f"除权日：{action.ex_date}, 分红：{action.cash_per_share}, 折算：{action.split_ratio}")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│              data/curated/daily/{symbol}.parquet             │
│              data/curated/actions/{symbol}.parquet           │
└──────────────────────────┬──────────────────────────────────┘
                           │ MarketData.load
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      MarketData                              │
│  - bars: 日线数据                                             │
│  - actions: 除权除息事件                                      │
│  - _adjusted: 复权价                                          │
│  - _bar_lookup: 快速查找                                      │
└──────────────────────────┬──────────────────────────────────┘
                           │ view()
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      DataView                                │
│              (截至某日的数据快照)                               │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   策略 / 回测 / 模拟盘 / 实盘                  │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- 无专门配置文件，从 data/curated/ 读取

## 注意事项

### 常见陷阱
1. **未复权 vs 复权**：撮合与估值用未复权价（`bar`、`last_close`），策略算信号用复权价（`adjusted_close`）
2. **数据视图**：策略只通过 DataView 取数，保证不依赖未来数据
3. **待查数据**：清洗层里待查的记录对系统来说等同于没有
4. **人工裁决**：overrides 只在读的时候套用，不碰 raw/curated 的文件
5. **until 参数**：用来证明结果不依赖未来数据，回测时必须设置
6. **快速查找**：`_bar_lookup` 是字典，按「证券 + 日期」取数比查表快两个数量级

### 性能考量
- 数据加载 O(标的数量 × 行情长度)
- 数据视图创建 O(1)
- 按日期查找 O(1)

### 线程安全
- MarketData 不可变，线程安全
- DataView 不可变，线程安全

## 关联模块
- [[module-data]] - 数据层提供清洗后的数据
- [[module-config]] - Universe 定义标的池
- [[module-backtest]] - 回测消费行情数据
- [[module-strategy]] - 策略消费数据视图
