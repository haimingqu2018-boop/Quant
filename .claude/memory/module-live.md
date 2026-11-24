---
name: module-live
description: 实盘交易 - QMT 通道适配、通道抽象
metadata:
  type: project
  domain: 交易执行
---

# 实盘模块 (live)

## 元数据
- 路径：`src/quant/live/`
- 类型：业务逻辑层
- 依赖模块：`quant.backtest`、`quant.config`、`quant.market`、`quant.execution`
- 被依赖方：ops（CLI 命令）

## 概述
实盘模块负责与真实交易通道对接：通过通道抽象（Channel）支持多种交易接口。默认提供 SimChannel（模拟通道，用于测试），可扩展 QMT 等真实通道。由于监管限制（2026 年 8 月后的新规），个人投资者不能通过外部进程调用交易接口，实盘主要依赖人工在券商终端完成，通道层主要用于状态查询和成交导入。

## 核心职责
- **通道抽象**：Channel 协议定义统一接口
- **模拟通道**：SimChannel 用于测试，不连接真实交易
- **QMT 适配**：QmtChannel 对接大 QMT / miniQMT（默认关闭）
- **订单管理**：Order 状态跟踪
- **成交查询**：从通道获取真实成交
- **窗口管理**：交易时间窗口控制

## 目录结构
```
live/
├── __init__.py              # 模块入口
├── channel.py               # 通道协议定义
├── sim_channel.py           # 模拟通道
├── qmt.py                   # QMT 适配器
├── executor.py              # 执行器
├── order.py                 # 订单管理
└── window.py                # 交易窗口
```

## 关键类与接口

### channel.py - 通道协议
```python
class Channel(Protocol):
    """交易通道协议。"""

    name: str

    def connect(self) -> None:
        """连接通道。"""

    def disconnect(self) -> None:
        """断开连接。"""

    def query_positions(self) -> dict[str, int]:
        """查询持仓。"""

    def query_cash(self) -> float:
        """查询现金。"""

    def query_orders(self) -> list[dict]:
        """查询委托。"""

    def query_fills(self, day: pd.Timestamp) -> list[dict]:
        """查询成交。"""

    def place_order(self, symbol: str, side: str, quantity: int, price: float) -> str:
        """下单，返回委托编号。"""

    def cancel_order(self, order_id: str) -> bool:
        """撤单。"""
```

### sim_channel.py - 模拟通道
```python
class SimChannel:
    """模拟通道：用于测试，不连接真实交易。"""

    name = "sim"

    def __init__(self) -> None: ...

    def connect(self) -> None: ...
    def disconnect(self) -> None: ...
    def query_positions(self) -> dict[str, int]: ...
    def query_cash(self) -> float: ...
    def query_orders(self) -> list[dict]: ...
    def query_fills(self, day: pd.Timestamp) -> list[dict]: ...
    def place_order(self, symbol, side, quantity, price) -> str: ...
    def cancel_order(self, order_id: str) -> bool: ...
```

### qmt.py - QMT 适配
```python
class QmtChannel:
    """QMT 通道：对接大 QMT / miniQMT。

    由于 2026 年 8 月后的监管新规，个人投资者不能通过外部进程调用交易接口。
    本通道默认关闭，仅在合规环境下启用。
    """

    name = "qmt"

    def __init__(self, path: str, account: str) -> None: ...

    def connect(self) -> None: ...
    def disconnect(self) -> None: ...
    def query_positions(self) -> dict[str, int]: ...
    def query_cash(self) -> float: ...
    def query_orders(self) -> list[dict]: ...
    def query_fills(self, day: pd.Timestamp) -> list[dict]: ...
    def place_order(self, symbol, side, quantity, price) -> str: ...
    def cancel_order(self, order_id: str) -> bool: ...
```

### executor.py - 执行器
```python
class Executor:
    """实盘执行器：协调通道、账户、策略。"""

    def __init__(
        self,
        channel: Channel,
        ledger: Ledger,
        market: MarketData,
        universe: Universe,
        costs: CostModel,
    ) -> None: ...

    def run_daily(self, day: pd.Timestamp) -> dict:
        """每日执行流程。"""

    def import_fills(self, day: pd.Timestamp) -> list[Fill]:
        """从通道导入成交。"""

    def sync_positions(self) -> list[dict]:
        """与通道同步持仓。"""
```

### order.py - 订单管理
```python
@dataclass
class Order:
    order_id: str
    symbol: str
    side: str
    quantity: int
    price: float
    status: str            # pending | partial | filled | cancelled
    filled_quantity: int = 0
    filled_price: float = 0.0
    created_at: str = ""
    updated_at: str = ""
```

### window.py - 交易窗口
```python
class TradingWindow:
    """交易时间窗口控制。"""

    def __init__(self, pre_minutes: int = 30, post_minutes: int = 15) -> None: ...

    def is_open(self, now: datetime) -> bool:
        """当前是否在交易窗口内。"""

    def next_open(self, now: datetime) -> datetime:
        """下一个交易窗口开始时间。"""
```

### channel_trace.py - 通道追踪
```python
def trace_channel(channel: Channel) -> Channel:
    """包装通道，记录全部调用。"""
```

## 使用方式

### 创建模拟通道
```python
from quant.live.sim_channel import SimChannel

channel = SimChannel()
channel.connect()

# 查询持仓
positions = channel.query_positions()
print(f"持仓：{positions}")

# 查询现金
cash = channel.query_cash()
print(f"现金：{cash:.2f}")

channel.disconnect()
```

### 实盘执行
```python
from quant.live.executor import Executor
from quant.live.sim_channel import SimChannel
from quant.paper.ledger import load_account
from quant.market import MarketData
from quant.config import load_universe, load_costs

channel = SimChannel()
channel.connect()

ledger = load_account("etf_rotation_default")
account, _ = ledger
market = MarketData.load()
universe = load_universe()
costs = load_costs()

executor = Executor(
    channel=channel,
    ledger=ledger,
    market=market,
    universe=universe,
    costs=costs,
)

# 每日执行
result = executor.run_daily(day=pd.Timestamp.today())
print(f"执行结果：{result}")

channel.disconnect()
```

### 导入成交
```python
# 从通道导入真实成交
fills = executor.import_fills(day=pd.Timestamp.today())

# 记入账户
for fill in fills:
    print(f"成交：{fill.symbol} {fill.side} {fill.quantity} @ {fill.price}")
```

### 同步持仓
```python
# 与通道同步持仓
diffs = executor.sync_positions()

for d in diffs:
    if not d["ok"]:
        print(f"差异：{d['item']} 账面 {d['book']} 通道 {d['broker']}")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                      Channel                                 │
│              (SimChannel / QmtChannel)                       │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      Executor                                │
│  - run_daily(): 每日执行流程                                  │
│  - import_fills(): 导入成交                                  │
│  - sync_positions(): 同步持仓                                │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      Ledger                                  │
│              (账户日志)                                        │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- QMT 通道配置在环境变量或配置文件
  ```toml
  [live]
  channel = "sim"  # sim | qmt

  [live.qmt]
  path = "C:/国金QMT/user"
  account = "xxxxxx"
  ```

## 注意事项

### 常见陷阱
1. **监管限制**：2026 年 8 月后，个人投资者不能通过外部进程调用交易接口
2. **默认关闭 QMT**：QmtChannel 默认关闭，仅在合规环境下启用
3. **通道抽象**：所有通道实现相同的 Channel 协议，可互换
4. **模拟通道**：SimChannel 用于测试，不连接真实交易
5. **成交导入**：实盘时从通道导入成交，记入账户
6. **持仓同步**：定期与通道同步持仓，检查差异

### 性能考量
- 通道调用延迟取决于具体实现
- QMT 通道需要连接券商终端

### 线程安全
- Channel 实现应保证线程安全
- Executor 可变，多线程需加锁

## 关联模块
- [[module-backtest]] - 复用撮合代码
- [[module-paper]] - 账户管理
- [[module-execution]] - 成交导入
- [[module-ops]] - CLI 命令消费实盘
