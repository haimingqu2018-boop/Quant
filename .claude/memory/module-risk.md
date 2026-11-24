---
name: module-risk
description: 风控模块 - 风险覆盖层、风险度量
metadata:
  type: project
  domain: 回测与风控
---

# 风控模块 (risk)

## 元数据
- 路径：`src/quant/risk/`
- 类型：业务逻辑层
- 依赖模块：`quant.market`、`quant.config`
- 被依赖方：backtest、paper、live

## 概述
风控模块实现组合级风险控制：风险覆盖层（Overlay）在策略给出目标权重之后、换算成委托之前，按规则改写权重；风险度量（metrics）计算组合的波动率、VaR 等指标。核心机制是**只减不加**——每条规则都只会减仓，减下来的部分留作现金。

## 核心职责
- **单只上限**：单只证券权重不超过 max_weight
- **资产类别上限**：同一资产类别合计不超过 class_cap
- **波动率目标**：组合年化波动不超过 vol_target
- **回撤降仓**：回撤达到阈值时按档位降仓
- **风险度量**：计算组合波动率、VaR、ES 等

## 目录结构
```
risk/
├── __init__.py          # 模块入口
├── overlay.py           # 风险覆盖层（单只上限、资产类别上限、波动率目标、回撤降仓）
└── metrics.py           # 风险度量（波动率、VaR、ES）
```

## 关键类与接口

### overlay.py - 风险覆盖层
```python
TRADING_DAYS_PER_YEAR = 244
CHECKS = ("signal", "daily")  # drawdown_check 的可选值

@dataclass(frozen=True)
class Overlay:
    max_weight: float = 1.0           # 单只上限；1.0 即不限制
    class_cap: float = 1.0            # 同一资产类别合计上限；1.0 即不限制
    vol_target: float = 0.0           # 年化波动目标；0 即不启用
    vol_lookback: int = 60            # 波动率回看窗口
    drawdown_tiers: tuple[tuple[float, float], ...] = ()  # (回撤阈值, 仓位系数)
    drawdown_reset: int = 120         # 最高点超过这么多个交易日没被刷新，就重新起算
    drawdown_check: str = "signal"    # signal：只在信号日生效；daily：每天检查

    @property
    def uses_drawdown(self) -> bool:
        """是否启用了回撤降仓。"""

    @property
    def active(self) -> bool:
        """是否有任何规则启用。"""

    def describe(self) -> list[str]:
        """启用了哪些规则，写成给人看的句子。"""

    def to_dict(self) -> dict:
        """序列化（用于账户配置）。"""

def from_dict(data: dict | None) -> Overlay:
    """从账户配置里的 risk 段构造。"""
```

### 回撤状态
```python
@dataclass
class DrawdownState:
    peak: float          # 起算点以来的最高净值
    age: int = 0         # 最高点之后过了几个交易日
    scale: float = 1.0   # 上一次定仓位时用的系数

    def to_dict(self) -> dict: ...

def read_state(state: dict | None, where: str = "risk_state") -> DrawdownState:
    """把存过的回撤状态读回来。空表示「还没有起算点」。"""
```

### 覆盖层应用
```python
def apply_overlay(
    weights: dict[str, float],
    overlay: Overlay,
    view: DataView,
    universe: Universe,
    state: DrawdownState,
    today: pd.Timestamp,
    is_signal_day: bool,
) -> tuple[dict[str, float], DrawdownState, list[str]]:
    """应用风险覆盖层。返回 (新权重, 新状态, 说明列表)。

    规则顺序：单只上限 → 资产类别上限 → 波动率目标 → 回撤降仓。
    """

def apply_max_weight(
    weights: dict[str, float], max_weight: float
) -> tuple[dict[str, float], list[str]]:
    """单只上限。超过的部分按比例缩减，减下来的留作现金。"""

def apply_class_cap(
    weights: dict[str, float],
    class_cap: float,
    instruments: dict[str, Instrument],
) -> tuple[dict[str, float], list[str]]:
    """资产类别上限。同一类别超过的部分按比例缩减。"""

def apply_vol_target(
    weights: dict[str, float],
    vol_target: float,
    view: DataView,
    vol_lookback: int,
) -> tuple[dict[str, float], list[str]]:
    """波动率目标。组合波动超过目标时按比例降仓。"""

def apply_drawdown_tiers(
    weights: dict[str, float],
    state: DrawdownState,
    current_nav: float,
    overlay: Overlay,
    is_signal_day: bool,
    today: pd.Timestamp,
) -> tuple[dict[str, float], DrawdownState, list[str]]:
    """回撤降仓。回撤达到阈值时按档位降仓。"""
```

### metrics.py - 风险度量
```python
def portfolio_volatility(
    weights: dict[str, float],
    view: DataView,
    lookback: int = 60,
) -> float:
    """组合年化波动率（按日收益率协方差矩阵估计）。"""

def portfolio_var(
    weights: dict[str, float],
    view: DataView,
    lookback: int = 60,
    confidence: float = 0.95,
) -> float:
    """组合 VaR（历史模拟法）。"""

def portfolio_es(
    weights: dict[str, float],
    view: DataView,
    lookback: int = 60,
    confidence: float = 0.95,
) -> float:
    """组合 ES（Expected Shortfall，条件 VaR）。"""
```

## 使用方式

### 配置风险覆盖层
```python
from quant.risk.overlay import Overlay, from_dict

# 方式 1：直接构造
overlay = Overlay(
    max_weight=0.3,              # 单只不超过 30%
    class_cap=0.5,               # 同一资产类别不超过 50%
    vol_target=0.15,             # 年化波动目标 15%
    vol_lookback=60,
    drawdown_tiers=(
        (0.05, 0.8),             # 回撤 5% 时仓位降到 80%
        (0.10, 0.5),             # 回撤 10% 时仓位降到 50%
        (0.15, 0.0),             # 回撤 15% 时清仓
    ),
    drawdown_reset=120,
    drawdown_check="signal",     # 只在信号日检查
)

# 方式 2：从配置加载
config = {
    "max_weight": 0.3,
    "drawdown_tiers": [[0.05, 0.8], [0.10, 0.5]],
}
overlay = from_dict(config)

print(f"启用了：{overlay.describe()}")
```

### 应用风险覆盖层
```python
from quant.backtest.simulator import Simulator
from quant.backtest.account import Account
from quant.risk.overlay import DrawdownState

# 回测时传入 overlay
simulator = Simulator(
    market=market,
    universe=universe,
    costs=costs,
    strategy=strategy,
    overlay=overlay,  # 风险覆盖层
)

# 模拟盘/实盘时，状态保存在账户里
account = Account.open(cash=20000.0)
# account.risk_state 保存回撤状态

# 逐日推进
record = simulator.step(account, day)
# record.risk 记录覆盖层做了什么
```

### 风险度量
```python
from quant.risk.metrics import portfolio_volatility, portfolio_var, portfolio_es

view = market.view(end=date(2024, 12, 31))
weights = {"510300.SH": 0.5, "510500.SH": 0.5}

vol = portfolio_volatility(weights, view, lookback=60)
print(f"组合年化波动率：{vol:.2%}")

var = portfolio_var(weights, view, lookback=60, confidence=0.95)
print(f"95% VaR：{var:.2%}")

es = portfolio_es(weights, view, lookback=60, confidence=0.95)
print(f"95% ES：{es:.2%}")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│                      策略                                    │
│              target_weights() → 目标权重                      │
└──────────────────────────┬──────────────────────────────────┘
                           │ dict[str, float]
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   风险覆盖层 (Overlay)                        │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  1. apply_max_weight(): 单只上限                      │   │
│  │  2. apply_class_cap(): 资产类别上限                   │   │
│  │  3. apply_vol_target(): 波动率目标                    │   │
│  │  4. apply_drawdown_tiers(): 回撤降仓                  │   │
│  └─────────────────────────────────────────────────────┘   │
└──────────────────────────┬──────────────────────────────────┘
                           │ dict[str, float] (改写后)
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                      撮合                                    │
│              (按改写后的权重生成委托)                           │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- 风险参数在账户配置的 `risk` 段
  ```toml
  [risk]
  max_weight = 0.3
  class_cap = 0.5
  vol_target = 0.15
  vol_lookback = 60
  drawdown_check = "signal"
  drawdown_reset = 120

  [[risk.drawdown_tiers]]
  drawdown = 0.05
  scale = 0.8

  [[risk.drawdown_tiers]]
  drawdown = 0.10
  scale = 0.5
  ```

## 注意事项

### 常见陷阱
1. **规则顺序固定**：单只上限 → 资产类别上限 → 波动率目标 → 回撤降仓
2. **只减不加**：每条规则都只会减仓，减下来的部分留作现金
3. **回撤状态持久化**：状态保存在账户的 risk_state 里，不能丢失
4. **drawdown_check 选择**：
   - `signal`：只在信号日检查，非信号日即使回撤加深也不减仓
   - `daily`：每天检查，非信号日档位恶化时当天减仓
5. **drawdown_reset**：最高点超过这么多个交易日没被刷新，就从当前净值重新起算（防止长期高位回撤后档位失效）
6. **波动率目标**：组合波动超过目标时按比例降仓，不是精确控制
7. **资产类别**：按 Universe.instruments 里的 class 字段分组

### 性能考量
- 覆盖层应用 O(持仓数)
- 波动率计算 O(持仓数² × lookback)

### 线程安全
- Overlay 不可变，线程安全
- DrawdownState 可变，多线程需加锁

## 关联模块
- [[module-backtest]] - 回测消费覆盖层
- [[module-config]] - Universe 定义资产类别
- [[module-paper]] - 模拟盘消费覆盖层
- [[module-live]] - 实盘消费覆盖层
