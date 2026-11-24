---
name: module-config
description: 配置模块 - 标的池、费率、研究规程
metadata:
  type: project
  domain: 运营与基建
---

# 配置模块 (config)

## 元数据
- 路径：`src/quant/config.py`
- 类型：基础设施层
- 依赖模块：`quant.paths`、`quant.data`
- 被依赖方：所有业务模块

## 概述
配置模块负责读取并校验 config 目录下的配置。配置错误在这里就报出来，不带到计算里去。核心配置包括：标的池（Universe）、费率模型（CostModel）、研究规程（Protocol）。

## 核心职责
- **标的池**：定义可交易的证券及其属性（品种、T+0、涨跌幅限制）
- **费率模型**：佣金、印花税、过户费、滑点
- **配置校验**：启动时严格校验，不合法立即报错
- **配置序列化**：支持字典格式读写，便于账户冻结配置

## 目录结构
```
src/quant/
├── config.py              # 配置模块
└── paths.py               # 路径模块

config/                    # 配置文件目录
├── universe_etf.toml      # ETF 标的池
├── costs.toml             # 费率模型
├── research.toml          # 研究规程
├── risk.toml              # 风控限额
└── data_health.toml       # 数据健康度阈值
```

## 关键类与接口

### config.py - 标的池
```python
class ConfigError(ValueError):
    pass

@dataclass(frozen=True)
class Instrument:
    symbol: str
    kind: str                    # stock | fund | cbond | index
    asset_class: str             # 资产类别（用于风控分组）
    t0: bool                     # 是否当天可卖
    limits: tuple[tuple[date, float], ...]  # (生效日期, 涨跌幅限制)
    t0_from: date | None = None  # 当天可卖的起始日期

    def limit_pct(self, day: date) -> float:
        """返回该证券在指定日期的涨跌幅限制。"""

    def same_day_sellable(self, day: date) -> bool:
        """返回该证券在指定日期是否当天可卖。"""

@dataclass(frozen=True)
class Universe:
    instruments: dict[str, Instrument]
    benchmark: str               # 业绩基准
    benchmark_kind: str

    @property
    def symbols(self) -> list[str]: ...

    def kind_of(self, symbol: str) -> str: ...

def load_universe(path: Path | None = None) -> Universe:
    """从 config/universe_etf.toml 加载标的池。"""
```

### config.py - 费率模型
```python
@dataclass(frozen=True)
class FeeSchedule:
    commission_rate: float       # 佣金率
    commission_min: float        # 单笔最低佣金
    stamp_duty_rate: float       # 印花税率（仅卖出）
    transfer_fee_rate: float     # 过户费率（买卖都收）

@dataclass(frozen=True)
class CostModel:
    fees: dict[str, FeeSchedule] # 按品种（stock/fund/cbond）的费率
    slippage_rate: float         # 滑点率
    max_participation: float     # 最大参与率

    def with_changes(self, **changes) -> CostModel:
        """敏感性分析用：返回改了个别参数的副本。"""

def load_costs(path: Path | None = None) -> CostModel:
    """从 config/costs.toml 加载费率模型。"""
```

### paths.py - 路径管理
```python
def project_root() -> Path:
    """项目根目录。可通过 QUANT_HOME 环境变量覆盖。"""

def config_dir() -> Path:
    """配置目录：{project_root}/config/"""

def data_dir() -> Path:
    """数据目录：{project_root}/data/"""

def raw_dir() -> Path:
    """原始数据目录：{data_dir}/raw/"""

def curated_dir() -> Path:
    """清洗数据目录：{data_dir}/curated/"""

def accounts_dir() -> Path:
    """账户目录：{data_dir}/accounts/"""

def runs_dir() -> Path:
    """运行记录目录：{project_root}/runs/"""

def logs_dir() -> Path:
    """日志目录：{project_root}/logs/"""

def alerts_dir() -> Path:
    """告警目录：{project_root}/alerts/"""
```

## 使用方式

### 加载标的池
```python
from quant.config import load_universe

universe = load_universe()

print(f"标的数量：{len(universe.symbols)}")
print(f"基准：{universe.benchmark}")

for symbol in universe.symbols[:3]:
    inst = universe.instruments[symbol]
    print(f"{symbol}: 品种={inst.kind}, T+0={inst.t0}, 涨跌幅={inst.limit_pct(date.today()):.0%}")
```

### 加载费率模型
```python
from quant.config import load_costs

costs = load_costs()

print(f"ETF 佣金率：{costs.fees['fund'].commission_rate:.4%}")
print(f"ETF 最低佣金：{costs.fees['fund'].commission_min:.2f} 元")
print(f"滑点率：{costs.slippage_rate:.4%}")

# 敏感性分析
costs_sharper = costs.with_changes(slippage_rate=0.001)
```

### 路径管理
```python
from quant import paths

print(f"项目根目录：{paths.project_root()}")
print(f"配置目录：{paths.config_dir()}")
print(f"数据目录：{paths.data_dir()}")
print(f"账户目录：{paths.accounts_dir()}")
```

## 配置文件示例

### universe_etf.toml
```toml
benchmark = { symbol = "000300.SH", kind = "index" }

[[etf]]
symbol = "510300.SH"
kind = "fund"
asset_class = "equity"
t0 = true

[[etf.limit]]
from = "2020-08-24"
pct = 0.10

[[etf]]
symbol = "510500.SH"
kind = "fund"
asset_class = "equity"
t0 = true

[[etf.limit]]
from = "2020-08-24"
pct = 0.10

[[etf]]
symbol = "511010.SH"
kind = "fund"
asset_class = "bond"
t0 = false

[[etf.limit]]
from = "2020-08-24"
pct = 0.20
```

### costs.toml
```toml
[fund]
commission_rate = 0.0003
commission_min = 5.0
stamp_duty_rate = 0.0
transfer_fee_rate = 0.00002

[stock]
commission_rate = 0.0003
commission_min = 5.0
stamp_duty_rate = 0.001
transfer_fee_rate = 0.00002

slippage_rate = 0.002
max_participation = 0.1
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────┐
│              config/*.toml                                   │
│         (标的池、费率、研究规程、风控)                          │
└──────────────────────────┬──────────────────────────────────┘
                           │ load_*
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   配置对象                                     │
│  - Universe: 标的池                                           │
│  - CostModel: 费率模型                                        │
│  - Protocol: 研究规程                                         │
└──────────────────────────┬──────────────────────────────────┘
                           │
                           ▼
┌─────────────────────────────────────────────────────────────┐
│                   业务模块                                     │
│  - backtest / paper / live / research                        │
└─────────────────────────────────────────────────────────────┘
```

## 注意事项

### 常见陷阱
1. **配置冻结**：账户创建时的配置写进 account.json，之后全局文件变动不影响已有账户
2. **涨跌幅限制**：按生效日期排列，返回不晚于指定日期的最新限制
3. **T+0 品种**：可转债、部分 ETF 当天可卖；股票、大部分 ETF 是 T+1
4. **t0_from**：某些品种从某个日期起才支持 T+0（如可转债扩围）
5. **费率敏感性**：`with_changes` 用于敏感性分析，不改原对象
6. **QUANT_HOME**：可通过环境变量覆盖项目根目录（用于测试或数据分离）

### 性能考量
- 配置加载 O(标的数量)
- 配置对象不可变，可缓存

### 线程安全
- 配置对象不可变，线程安全

## 关联模块
- [[module-data]] - 数据层消费配置
- [[module-backtest]] - 回测消费配置
- [[module-paths]] - 路径管理
