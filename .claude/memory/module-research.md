---
name: module-research
description: 研究流程 - 样本划分、封存期保护、试验日志、统计推断
metadata:
  type: project
  domain: 策略与研究
---

# 研究模块 (research)

## 元数据
- 路径：`src/quant/research/`
- 类型：业务逻辑层
- 依赖模块：`quant.backtest`、`quant.strategy`、`quant.config`、`quant.market`
- 被依赖方：ops（CLI 命令）

## 概述
研究模块实现防过拟合的研究流程：样本划分（设计期/验证期/封存期）、试验日志、参数网格、统计推断（PBO、Bootstrap、Walk-Forward）。核心机制是**封存期保护**——结束日期落在封存期内的回测默认被拒绝，解除封存要显式声明并留下记录。

## 核心职责
- **样本划分**：设计期、验证期、封存期（holdout）
- **封存期保护**：防止数据窥探，解封需显式声明
- **试验日志**：每次回测记录到 trials.jsonl
- **参数网格**：多参数组合回测
- **统计推断**：PBO（组合优化回测）、Bootstrap、Walk-Forward
- **前向跟踪**：策略定稿后实时监控

## 目录结构
```
research/
├── __init__.py              # 模块入口
├── protocol.py              # 研究规程（样本划分、封存期、试验日志）
├── grid_store.py            # 参数网格收益存储
├── inference.py             # 统计推断（PBO、Bootstrap）
├── inference_report.py      # 推断报告生成
├── forward.py               # 前向跟踪
└── study.py                 # 研究分析
```

## 关键类与接口

### protocol.py - 研究规程
```python
class HoldoutSealed(PermissionError):
    """封存期保护异常。"""

@dataclass(frozen=True)
class InferenceSettings:
    """统计推断的事前设定。"""
    benchmark: str
    pbo_S: tuple[int, ...]      # PBO 切分数（必须是 >= 4 的偶数）
    walk_W: int                  # Walk-Forward 窗口宽度
    walk_H: int                  # Walk-Forward 步进
    bootstrap_B: int             # Bootstrap 重采样次数（>= 200）
    seed: int

@dataclass(frozen=True)
class ForwardTracking:
    """前向跟踪的事前登记。"""
    registered_at: str
    account: str
    mu: float                    # 日均对数收益
    sigma: float                 # 日波动
    z: float                     # z 分数阈值
    k: int                       # 连续 k 天
    n_min: int                   # 最少 n 天
    H: int                       # 每年交易日数
    replay_divergence_log: float # 累计对数收益容差
    action: str                  # 触发动作

    def check(self) -> None:
        """校验量纲：mu 是日均（不是年化），sigma 是日波动（不是年化）。"""

@dataclass(frozen=True)
class Protocol:
    periods: dict[str, tuple[pd.Timestamp, pd.Timestamp]]  # design/validation/holdout
    grid: dict[str, list]
    min_sharpe_ratio_vs_design: float
    initial_cash: float
    revisions: tuple = ()
    inference: InferenceSettings | None = None
    forward: ForwardTracking | None = None

    @property
    def holdout_start(self) -> pd.Timestamp:
        """封存期起点。"""

    def check_sealed(self, end: pd.Timestamp, unseal: bool, note: str = "") -> None:
        """封存期的门：结束日期落在封存期内时，unseal=False 则报错，unseal=True 则需写明原因。"""

def load_protocol(path: Path | None = None) -> Protocol:
    """从 config/research.toml 加载研究规程。"""
```

### 试验日志
```python
def trials_path() -> Path:
    """试验日志路径：research/trials.jsonl"""

def log_trial(entry: dict) -> None:
    """记录一次回测试验。"""

def read_trials() -> list[dict]:
    """读取全部试验记录。"""

KEY_METRICS = (
    "annual_return", "annual_volatility", "sharpe", "max_drawdown",
    "calmar", "annual_turnover", "fees_per_year_pct", "trades"
)
```

### 回测与基准
```python
def run_trial(
    market: MarketData,
    universe: Universe,
    costs: CostModel,
    protocol: Protocol,
    params: dict,
    start: pd.Timestamp,
    end: pd.Timestamp,
    *,
    label: str,
    cash: float | None = None,
    unseal: bool = False,
    config: SimConfig | None = None,
    overlay: Overlay | None = None,
    note: str = "",
) -> tuple[BacktestResult, dict]:
    """运行一次回测试验，自动记录到日志。"""

def equal_weight_index(market, symbols, start, end) -> pd.Series:
    """等权持有全部已上市标的、每日再平衡、无费用的净值（基准）。"""

def benchmarks(market, universe, start, end) -> dict[str, pd.Series]:
    """返回基准净值序列：等权持有 + 买入持有沪深300ETF。"""
```

### 参数选择与验收
```python
def grid(protocol: Protocol) -> list[dict]:
    """生成参数网格。"""

def smoothed_choice(table: pd.DataFrame, metric: str = "sharpe") -> dict:
    """平滑选择：每个 top_k 内，把每个 lookback 与左右相邻两个的指标取平均，取最高的。"""

def acceptance(protocol, design, validation, refs, label="验证期") -> list[dict]:
    """逐条检查通过标准：
    - 年化收益高于等权持有全部标的
    - 最大回撤小于买入并持有沪深300ETF
    - 验证期夏普不低于设计期的 min_sharpe_ratio_vs_design
    """

def fragility(table: pd.DataFrame, chosen: dict, metric: str = "sharpe") -> list[str]:
    """检查选定参数是否可疑：落在网格边缘，或比相邻参数好得太多。"""
```

### grid_store.py - 参数网格存储
```python
class GridError(ValueError):
    """矩阵本身不成立：列之间日期不一致。"""

def grid_path(label: str) -> Path:
    """网格收益矩阵路径：research/grid_returns_<标签>.parquet"""

def meta_path(label: str) -> Path:
    """元数据路径：research/grid_returns_<标签>.meta.json"""

def list_grids() -> list[str]:
    """已有的网格标签，按时间倒序。"""

def key_of(params: dict) -> str:
    """把参数写成列名（规范化）。"""

def params_of(key: str) -> dict:
    """列名还原成参数。"""
```

## 使用方式

### 加载研究规程
```python
from quant.research.protocol import load_protocol

protocol = load_protocol()  # 从 config/research.toml 加载
print(f"封存期起点：{protocol.holdout_start}")
```

### 运行回测试验
```python
from quant.market import MarketData
from quant.config import load_universe, load_costs
from quant.research.protocol import run_trial

market = MarketData.load()
universe = load_universe()
costs = load_costs()

result, summary = run_trial(
    market=market,
    universe=universe,
    costs=costs,
    protocol=protocol,
    params={"lookback": 60, "top_k": 2},
    start=pd.Timestamp("2015-01-01"),
    end=pd.Timestamp("2020-12-31"),
    label="设计期",
)

# 自动记录到 research/trials.jsonl
```

### 封存期保护
```python
# 正常情况：结束日期在封存期前，通过
protocol.check_sealed(end=pd.Timestamp("2020-12-31"), unseal=False)

# 结束日期落在封存期：报错
protocol.check_sealed(end=pd.Timestamp("2025-12-31"), unseal=False)
# HoldoutSealed: 结束日期 2025-12-31 落在封存期（2023-01-01 起）...

# 显式解封：需要写明原因
protocol.check_sealed(end=pd.Timestamp("2025-12-31"), unseal=True, note="最终验收")
```

### 参数选择
```python
from quant.research.protocol import smoothed_choice, fragility

# 平滑选择最佳参数
choice = smoothed_choice(grid_table, metric="sharpe")
print(f"最佳参数：{choice['params']}，平滑夏普：{choice['smoothed']:.2f}")

# 检查脆弱性
warnings = fragility(grid_table, choice["params"], metric="sharpe")
for w in warnings:
    print(f"⚠️ {w}")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│              config/research.toml                            │
│         (样本划分、参数网格、验收标准)                          │
└──────────────────────────┬──────────────────────────────────┘
                           │ load_protocol
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   Protocol                                   │
│  - periods: design/validation/holdout                       │
│  - grid: lookback × top_k                                   │
│  - min_sharpe_ratio_vs_design                               │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   run_trial()                                │
│  - check_sealed(): 封存期检查                                │
│  - 回测 → BacktestResult                                    │
│  - log_trial(): 记录到 trials.jsonl                         │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│              research/trials.jsonl                           │
│              (试验日志，随代码入库)                              │
└─────────────────────────────────────────────────────────────┘
```

## 配置项
- `config/research.toml`：研究规程配置
  ```toml
  [periods.design]
  start = "2015-01-01"
  end = "2020-12-31"

  [periods.validation]
  start = "2021-01-01"
  end = "2022-12-31"

  [periods.holdout]
  start = "2023-01-01"

  [grid]
  lookback = [20, 40, 60, 80, 100]
  top_k = [1, 2, 3]

  [acceptance]
  min_sharpe_ratio_vs_design = 0.7

  [defaults]
  initial_cash = 20000.0

  [inference]
  benchmark = "equal_weight_frictionless"
  pbo_S = [6, 8]
  walk_W = 60
  walk_H = 20
  bootstrap_B = 1000
  seed = 42

  [forward_tracking]
  registered_at = "2024-01-01"
  account = "etf_rotation_default"
  mu = 0.0005        # 日均对数收益（年化 12% 对应 ln(1.12)/244）
  sigma = 0.012      # 日波动（年化 19% 对应 0.19/sqrt(244)）
  z = 2.0
  k = 3
  n_min = 60
  H = 244
  replay_divergence_log = 0.05
  action = "alert"
  ```

## 注意事项

### 常见陷阱
1. **封存期起点不可改**：状态文件会记录，配置被篡改时会检测到
2. **解封必须写原因**：`--unseal` 必须配合 `--note`，原因和结果一起进日志
3. **量纲检查**：ForwardTracking 的 mu 是日均（不是年化），sigma 是日波动（不是年化）
4. **PBO 切分数**：必须是 >= 4 的偶数，太大会内存爆炸（C(S, S/2) 种切法）
5. **Bootstrap 次数**：>= 200，否则分位数本身全是噪声
6. **网格对齐**：grid_store 要求列与列的日期完全一致，缺一行就报错，不自动 reindex

### 性能考量
- PBO 切法数量按 2^S 增长，S=8 时约 70 种切法，S=10 时约 250 种
- 网格回测可并行，但日志写入是串行的

### 线程安全
- 试验日志 append-only，多线程需加锁

## 关联模块
- [[module-backtest]] - 回测引擎
- [[module-strategy]] - 策略定义
- [[module-ops]] - CLI 命令消费研究流程
