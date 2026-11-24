---
name: module-data
description: 数据层 - 采集、清洗、校验、存储日线数据，多源交叉核对
metadata:
  type: project
  domain: 数据层
---

# 数据层 (data)

## 元数据
- 路径：`src/quant/data/`
- 类型：服务层（数据处理核心）
- 依赖模块：`quant.paths`、`quant.config`
- 被依赖方：backtest、strategy、research、paper、live

## 概述
数据层是系统的基石，负责从多个免费来源（通达信、BaoStock、新浪、腾讯）采集 A 股/ETF/可转债日线数据，通过**多源交叉核对**与**多数裁决**机制清洗出可靠数据，以 Parquet + DuckDB 存储。核心设计理念：免费数据源没有质量承诺，必须逐日、逐字段投票，任何单点问题都不应污染最终结果。

## 核心职责
- **数据采集**：从 4 个独立来源并行获取日线（`sources/`）
- **数据标准化**：统一口径（`schema.py`），列名、类型、排序一致
- **多源清洗**：逐日投票，至少 2 源一致才确认（`curate.py`）
- **存储**：Parquet 文件 + DuckDB 查询（`store.py`）
- **校验**：结构性问题报错，存疑行标记（`schema.py`、`validate.py`）
- **健康度监控**：完整率、时效性、一致性（`health.py`）
- **交易日历**：双源核对，覆盖节假日（`calendar.py`）
- **除权除息**：构建事件表，多源比对（`actions.py`）

## 目录结构
```
data/
├── __init__.py          # 模块入口
├── schema.py            # 数据口径定义（DAILY_COLUMNS、finalize_daily）
├── store.py             # 存储层（Parquet + DuckDB）
├── curate.py            # 多源清洗（投票、多数裁决）
├── compare.py           # 来源两两比对
├── validate.py          # 数据校验（error/warning 分级）
├── health.py            # 健康度监控（完整率、时效性）
├── calendar.py          # 交易日历（双源核对）
├── update.py            # 每日更新流程
├── actions.py           # 除权除息事件表
├── adjudicate.py        # 人工裁决记录
├── overrides.py         # 人工覆盖（临时修正）
├── symbols.py           # 证券代码解析
├── etf_nav.py           # ETF 净值
├── versions.py          # 数据版本追踪
└── sources/
    ├── bao.py           # BaoStock 适配器
    ├── web.py           # 新浪/腾讯 API
    ├── tdx_package.py   # 通达信日线包
    └── tdx_xdxr.py      # 通达信除权除息
```

## 关键类与接口

### schema.py - 数据口径
```python
# 统一列定义
DAILY_COLUMNS = ["symbol", "date", "open", "high", "low", "close", "volume", "amount", "source"]
PRICE_COLUMNS = ["open", "high", "low", "close"]
KINDS = ("stock", "fund", "cbond", "index")

def finalize_daily(frame, symbol, source, start=None, end=None) -> pd.DataFrame:
    """补齐列、统一类型、按日期排序并截取区间；有结构性问题时报错。"""

def structural_problems(frame) -> list[str]:
    """返回使整份数据不可用的问题；空列表表示可以落盘。"""

def suspect_rows(frame) -> pd.Series:
    """逐行标出存疑的记录（True 表示存疑）。"""
```

### store.py - 存储层
```python
def daily_path(source, symbol) -> Path:
    """数据落盘路径：data/raw/daily/source={source}/{symbol}.parquet"""

def write_daily(frame, source, symbol) -> Path:
    """整表写入。先写临时文件再替换，中途失败不会留下半截文件。"""

def write_daily_tracked(frame, source, symbol) -> int:
    """写入前与磁盘上的旧版本比较。来源修订历史数据时另存一份，返回修订行数。"""

def read_daily(symbol, source=None) -> pd.DataFrame:
    """用 DuckDB 读取已落盘的日线；不指定来源时返回所有来源。"""

def write_reference(name, symbol, frame) -> Path:
    """配套数据（前收盘价、除权除息记录、分红）的原始层。"""
```

### curate.py - 多源清洗
```python
# 状态标记
OK = "ok"
SINGLE_SOURCE = "pending_single_source"
DISAGREE = "pending_disagree"
SUSPECT = "pending_suspect"
NOT_TRADING_DAY = "pending_not_trading_day"

# 清洗后列定义
CURATED_COLUMNS = [
    "symbol", "date", "open", "high", "low", "close", "volume", "amount",
    "n_sources", "n_agree", "volume_ok", "status",
]

def curate_frames(symbol, raw, trading_days, kind="fund") -> pd.DataFrame:
    """raw 是各来源日线拼在一起的长表（含 source 列）。
    逐日、逐字段投票：至少 2 个来源支持且支持数严格多于任何其他取值，才算确认。
    kind 为 index 时按指数规则比较（认截断，允许末位差异）。
    """

def read_curated(symbol, only_ok=True) -> pd.DataFrame:
    """读取清洗后的数据。only_ok=True 时只返回 status=OK 的行。"""
```

### validate.py - 数据校验
```python
@dataclass(frozen=True)
class Problem:
    level: str      # error | warning
    subject: str    # 证券代码或主题
    message: str    # 问题描述

def validate(universe, asof, failures=None, recent_days=250) -> list[Problem]:
    """校验当天数据能不能用来算信号。
    error：当天流程必须停下，不产生信号；
    warning：只进日报。
    """
```

### health.py - 健康度监控
```python
@dataclass
class SourceHealth:
    source: str
    completeness: float       # 完整率 0-1
    last_updated: pd.Timestamp | None
    staleness_days: int       # 数据陈旧天数
    deviation: float | None   # 与其他源的平均偏差
    problem_symbols: list[str]

    @property
    def healthy(self) -> bool:
        """是否健康（全部指标在阈值内）。"""

def health_config() -> dict:
    """健康度阈值配置。默认值：
    - min_completeness: 0.95
    - max_staleness_days: 3
    - max_deviation: 0.05
    - lookback_days: 60
    """

def check_all_sources(symbols, end_date, sources=None) -> dict[str, SourceHealth]:
    """检查所有数据源的健康度。"""
```

### calendar.py - 交易日历
```python
class CalendarError(RuntimeError):
    pass

def refresh() -> dict:
    """更新交易日历（双源核对：新浪 + BaoStock）。"""

def load() -> pd.DatetimeIndex:
    """加载交易日历。"""

def trading_days(start=None, end=None) -> pd.DatetimeIndex:
    """获取指定范围的交易日。"""

def is_trading_day(day) -> bool:
    """判断是否为交易日。"""

def require_covered(day) -> None:
    """日历没延伸到那一天就抛 CalendarError。"""

def latest_trading_day(day) -> pd.Timestamp:
    """不晚于 day 的最近一个交易日。"""
```

### update.py - 每日更新
```python
@dataclass
class UpdateReport:
    calendar: dict | str = ""
    fetched: dict[str, dict[str, int | str]] = field(default_factory=dict)
    references: dict[str, dict[str, int | str]] = field(default_factory=dict)
    curated: dict[str, curate.CurateReport] = field(default_factory=dict)
    actions: dict[str, dict[str, int]] = field(default_factory=dict)
    revisions: dict[str, int] = field(default_factory=dict)

    @property
    def failures(self) -> list[str]:
        """返回所有失败项。"""

def update_all(universe, fetch=True, use_package=True) -> UpdateReport:
    """每日数据更新主流程：原始层 → 清洗层 → 除权除息表。"""
```

## 使用方式

### 每日更新数据
```python
from quant.config import load_universe
from quant.data.update import update_all

universe = load_universe()
report = update_all(universe, fetch=True, use_package=True)

# 检查结果
if report.failures:
    print("失败项：", report.failures)
```

### 读取清洗后的数据
```python
from quant.data.curate import read_curated

# 只获取已确认的数据
bars = read_curated("510300.SH", only_ok=True)

# 包含所有状态
bars_all = read_curated("510300.SH", only_ok=False)
```

### 校验数据
```python
from quant.data.validate import validate, has_errors
from datetime import date

problems = validate(universe, asof=date.today())
if has_errors(problems):
    for p in problems:
        if p.level == "error":
            print(f"错误：{p}")
```

## 数据流向
```
┌─────────────────────────────────────────────────────────────────┐
│                        数据源层                                  │
│  tdx_package  tdx_xdxr  bao  web(sina/tencent)                 │
└────────────────────────┬────────────────────────────────────────┘
                         │ fetch
                         ▼
┌─────────────────────────────────────────────────────────────────┐
│                        原始层 (raw)                              │
│  data/raw/daily/source={source}/{symbol}.parquet               │
│  data/raw/reference/{name}/{symbol}.parquet                    │
└────────────────────────┬────────────────────────────────────────┘
                         │ curate (投票、多数裁决)
                         ▼
┌─────────────────────────────────────────────────────────────────┐
│                       清洗层 (curated)                           │
│  data/curated/daily/{symbol}.parquet                           │
│  - status=ok: 至少2源确认                                       │
│  - status=pending_*: 待查                                       │
└────────────────────────┬────────────────────────────────────────┘
                         │ read_curated
                         ▼
┌─────────────────────────────────────────────────────────────────┐
│                      下游消费                                    │
│  backtest / strategy / research / paper / live                 │
└─────────────────────────────────────────────────────────────────┘
```

## 配置项
- `config/data_health.toml`：健康度阈值
  ```toml
  [health]
  min_completeness = 0.95
  max_staleness_days = 3
  max_deviation = 0.05
  lookback_days = 60
  ```

## 注意事项

### 常见陷阱
1. **免费数据源都有错**：每个来源都有少量日期与其他来源对不上，不能盲信任何单一来源
2. **小数位差异**：各来源保留的小数位不同（指数有的 2 位有的 3 位），比较时需要容差
3. **成交量单位**：腾讯以"手"为单位，需乘以 100 转换为股/份/张
4. **停牌日处理**：BaoStock 保留停牌日行（价格沿用前收），其他来源没有，需对齐
5. **历史数据修订**：免费来源会悄悄修订历史数据，`write_daily_tracked` 会保留修订前的版本

### 性能考量
- 全市场日线可整表载入内存（i5-13500H + 32GB 足够）
- DuckDB 查询比直接读 Parquet 快，适合多来源聚合
- BaoStock 响应时间不稳定（0.3 秒到 30 秒），每次查询带 3 次重试

### 线程安全
- `calendar.load()` 使用 `lru_cache`，多线程环境需注意缓存一致性
- Parquet 写入使用临时文件+替换，保证原子性

## 关联模块
- [[module-paths]] - 路径管理（所有目录通过 `quant.paths` 获取）
- [[module-config]] - 配置加载（Universe 定义证券池）
- [[module-backtest]] - 回测消费清洗层数据
- [[module-strategy]] - 策略消费清洗层数据
- [[module-validate]] - 数据校验
