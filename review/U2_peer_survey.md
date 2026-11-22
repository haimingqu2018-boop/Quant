# U2 同类量化方案对标调研

调研日期：2026-11-22。只读调研，没有安装任何包，没有改 `src/`、`tests/`、`config/`、`docs/`。

## 0. 读法与证据口径

- **已核对**：本次打开了官方仓库 README 或官方文档里对应的那一页，URL 写在该对象末尾。
- **凭印象，未核对**：只凭记忆，本次没有打开原文。出现这个标注的句子不要直接引用到给用户的报告里。
- 核对方式：GitHub 仓库的 README 与文档文件通过 `gh api repos/<仓库>/readme`、`gh api repos/<仓库>/contents/<路径>` 取原文
 （本机直连 raw.githubusercontent.com 不通），官网文档用网页抓取。给出的 URL 是同一文件的网页地址。
- 星标数与最近推送日期取自 2026-11-22 当天的 GitHub API，只用来说明「是否还在维护」，不代表质量。
- 「它提供什么」写的是**框架自带**的能力。很多框架「可以自己写」的东西不算它提供。

## 1. 本项目现状（对标的基线）

依据：`docs/开发状态.md`、`docs/撮合规则.md`、`docs/操作手册.md`、`docs/严谨性核查.md`，`config/risk.toml`、`config/research.toml`，
以及 `src/quant/` 的目录和函数名（没有逐行读源码）。

| 环节 | 现在有什么 | 依据 |
| --- | --- | --- |
| 数据 | 四个免费来源（通达信日线包、新浪、腾讯、BaoStock，见 `docs/方案.md` 4.1）逐日按多数裁决：至少 2 个来源支持且严格多于其他取值才确认，否则待查、不进回测；除权除息以通达信记录为准，用 BaoStock 前收盘价和新浪分红核对；来源改写历史时旧记录存入 `data\raw\revisions` | 开发状态「已定的设计」、操作手册第 3 节、严谨性核查 R03/R04/R10 |
| 研究 | 研究规程写在 `config/research.toml`：设计期/验证期/封存期三段，参数网格与选参规则（相邻参数平滑后的夏普）、通过标准事先写定；修订要写「改之前看过什么」；每次回测记入 `research\trials.jsonl`；封存期默认拒绝访问，已用过一次且结论是「未通过」 | 操作手册第 4 节、research.toml、严谨性核查第一、二节 |
| 回测 | 一个 `Simulator.step(day)`，回测、模拟盘、实盘记账共用；涨跌停、T+1（按品种和日期）、停牌顺延、除权日停牌推迟生效、分红应收 7 日到账、份额折算、成交量 5% 上限、整手、最低佣金、买入 2% 限价、十进制取整 | 撮合规则第 1–7 节 |
| 交易执行 | 不连任何交易接口。系统出调仓清单（含建议限价），人工在券商 App 下单，收盘后导入成交文件记账；`fills-none` 确认无成交；计划外成交照记并标注；`execution-stats` 统计成交率、滑点、费率 | 操作手册第 1、5、6 节 |
| 组合与风控 | 等权持有前 K 只、留 1% 现金、5 个百分点调仓阈值；`risk.toml`：总开关、单笔金额上限、单张清单笔数上限、净值回撤 25% 暂停出清单（回测里没有）、对账现金容差。指标只有年化、波动、夏普、最大回撤、分年收益、相对基准、交易统计 | risk.toml、撮合规则第 6 节、`metrics.py` 的函数名 |
| 运维 | Windows 计划任务每个工作日 18:30 跑 `run-daily`；漏跑按序补；幂等；账户日志只追加，每次运行先把全部历史重算并与日志逐日比对，不一致就停，查明后 `account-rebase`；进程锁；HTML 日报；退出码 1 表示要人处理；`reconcile` 手工对账 | 操作手册第 1、3 节 |

已知短板（文档自己写的）：待查数据没有人工裁决入口；成交文件格式没有用真实券商导出核对；模拟盘只跑了 1 天；
告警只有「退出码 + 日报顶部」，文档里没有提到任何推送渠道；除了回撤暂停线之外没有组合层面的风险度量。

## 2. 逐个对象

### 2.1 vn.py（VeighNa）4.x —— 46k 星，2026-11 仍在推送，MIT

1. **数据**：本身不带免费数据，靠数据服务适配器：迅投研 xt、米筐 RQData、TuShare、Wind 等（README「数据服务」一节），实时行情也走交易接口。没有清洗、复权裁决、时点一致性这一层；`data_manager` 只做数据库里 K 线的查看与 CSV 导入导出，`data_recorder` 录制 Tick/K 线。
2. **研究**：4.0 新增 `vnpy.alpha`：Alpha158 因子集（源自 Qlib）、Lasso/LightGBM/MLP 模型、`lab` 投研流程；`cta_backtester` 图形界面回测与参数优化（README）；组合策略回测引擎里有穷举与遗传算法两种优化（`run_bf_optimization`/`run_ga_optimization`，已核对 `vnpy_portfoliostrategy/backtesting.py`）。没有样本外/封存期/试验登记这类过拟合防护。
3. **回测**：`vnpy.alpha` 的撮合（`alpha/strategy/backtesting.py` `cross_order`）：限价单按 bar 的 high/low 判断是否可成交，涨跌停只按「前收 × 1.1 / 0.9」固定比例、且只排除「全天一字板」；成交价可选开盘价或 bar 的 VWAP；按 long_rate/short_rate 收费。撮合函数里委托一旦可成交就按全部数量成交，没有成交量上限；T+1、停牌推迟生效、分红折算在这个文件里没有看到。策略类回测与实盘共用、撮合逻辑只在回测引擎里（这一句是按其架构的推断，未逐项核对）。
4. **交易执行**：这是它最强的一环。A 股可用中泰 XTP、华鑫奇点 TORA 等接口（需券商开通）；`algo_trading` 带 TWAP、Sniper、Iceberg、BestLimit 算法单；订单状态 `Status` 有 SUBMITTING/NOTTRADED/PARTTRADED/ALLTRADED/CANCELLED/REJECTED（已核对 `vnpy/trader/constant.py`）；`paper_account` 本地仿真撮合。
5. **组合与风控**：`risk_manager` 是**事前**规则引擎：活动委托数上限、全天委托/撤单笔数、重复报单、单笔手数上限、委托合法性（合约存在、价格是最小跳的整数倍）；`portfolio_manager` 做子账户盈亏跟踪。没有波动率目标、回撤控制、VaR/ES、归因。
6. **运维**：`web_trader` 提供 Web 服务（README）；图形界面的运行时监控是凭印象，未核对。README 的模块清单里没有调度、与券商持仓自动对账、逐日重放核对这类模块。
- 核对：https://github.com/vnpy/vnpy/blob/master/README.md ；https://github.com/vnpy/vnpy_riskmanager/blob/main/README.md ；https://github.com/vnpy/vnpy/blob/master/vnpy/alpha/strategy/backtesting.py

### 2.2 backtrader —— 23.8k 星，最后推送 2024-08，GPL-3.0

1. **数据**：CSV/pandas/Yahoo 等 Feed，重采样、回放、期货换月；没有任何数据清洗、复权、时点一致性。A 股数据要自己喂。
2. **研究**：参数优化（文档目录有 Optimization、Multicore Optimization 两篇；`optstrategy` 这个接口名是凭印象）；Analyzers（README 举例 TimeReturn、Sharpe Ratio、SQN）；PyFolio 集成。没有样本外划分或试验登记。
3. **回测**：`BackBroker` 支持 Market/Close/Limit/Stop/StopLimit/StopTrail/OCO/Bracket；滑点可按比例或固定值，并可控制「是否作用于开盘价」「超出 high/low 时是否撮合」；`filler` 可自定义按成交量限制；佣金方案可自定义（含保证金、利息）；`cheat-on-open/close` 是显式开关。券商模拟这一页里没有涨跌停、T+1、停牌、分红拆分的内容，要自己处理。实盘只有 IB、Oanda、Visual Chart，与回测共用策略代码。
4. **交易执行**：订单状态机（Created/Submitted/Accepted/Partial/Completed/Canceled/Expired/Margin/Rejected，已核对 `backtrader/order.py`），支持部分成交与撤单；没有国内券商通道，没有算法单。
5. **组合与风控**：Sizers 决定下单数量；没有事前风控规则，没有组合风险度量。
6. **运维**：无调度、告警、对账；`Writer` 可输出 CSV 日志。
- 核对：https://www.backtrader.com/docu/broker/ ；https://github.com/mementum/backtrader/blob/master/README.rst

### 2.3 zipline-reloaded —— 2.0k 星，2026-11 仍在推送，Apache-2.0

1. **数据**：Bundle 机制把日线/分钟数据写入本地库；源码里拆分、分红等调整单独成模块（`data/adjustments.py`、`data/data_portal.py`，已核对文件存在）。「调整按回测当日时点应用、不把未来的复权带进历史」是它的设计特点（凭印象，未核对代码逻辑）；交易日历用 `exchange_calendars`（README）；没有多来源校验；A 股要自己写 ingest。
2. **研究**：Pipeline 做横截面因子计算（已核对源码有 `pipeline` 目录）；README 提到用 pyfolio-reloaded 分析结果；alphalens-reloaded 做 IC、分层收益是凭印象，未核对。没有内置样本外/walk-forward 流程。
3. **回测**：`VolumeShareSlippage`（成交量占比上限默认 2.5%、价格冲击 ∝ 占比²）、`FixedSlippage`、`VolatilityVolumeShare`（期货），超出成交量上限自动拆到后续 bar（`LiquidityExceeded`）；佣金 PerShare/PerTrade/PerDollar（已核对 `finance/commission.py`）。README 与读过的源码里没有涨跌停、T+1；README 说它曾是 Quantopian 的回测与实盘引擎，现在的仓库不带券商通道（凭印象，未核对）。
4. **交易执行**：有订单对象、可部分成交和取消（凭印象，未核对）；无券商通道。
5. **组合与风控**：`finance/controls.py` 有**事前交易守卫**：`MaxOrderCount`、`MaxOrderSize`、`MaxPositionSize`、`LongOnly`、`RestrictedListOrder`、`AssetDateBounds`、`MaxLeverage`、`MinLeverage`（已核对类名）；无波动率目标、VaR。
6. **运维**：无。
- 核对：https://github.com/stefan-jansen/zipline-reloaded/blob/main/README.md ；https://github.com/stefan-jansen/zipline-reloaded/blob/main/src/zipline/finance/slippage.py

### 2.4 RQAlpha —— 6.9k 星，2026-10 仍在推送，**仅限非商业使用**

1. **数据**：自带免费日线 bundle（凭印象，未核对），完整数据靠 RQData（README 写「免费试用」和付费私有化部署）（含交易日、拆分分红、停牌、ST 判断）。无多来源校验，无 PIT。
2. **研究**：无因子研究工具，参数优化靠自己循环；无过拟合防护。
3. **回测**：`sys_simulation` 日回测撮合可选当前 bar 收盘价或 VWAP，**涨跌停限制 `price_limit`、成交量占比上限 `volume_limit`（默认 25%）、无成交量标的不撮合 `inactive_limit`**、按比例或按跳的滑点、每日计提管理费；`sys_transaction_cost`：股票最低手续费 5 元、佣金倍率、ETF 可按债券/货币等子类单独设费率与最低佣金（已核对配置项）；`sys_accounts` 有 `stock_t1`（股票 T+1 开关）、`dividend_reinvestment`（分红再投资）、退市按退市价返还现金、平仓前仓位校验（已核对配置项；分红到账时点和拆分的处理细节未核对）。策略代码回测与实盘模拟同一套，但 README 明确「实盘」是在 Ricequant 平台上。
4. **交易执行**：开源部分没有券商通道（实盘走米筐平台）；无算法单。
5. **组合与风控**：`sys_risk` 事前校验：限价合法、标的可交易、资金足够、自成交。`sys_analyser`「记录每天的下单、成交、投资组合、持仓等信息，并计算风险度指标，以 csv、plot 输出」（具体指标未核对）。无波动率目标、VaR。
6. **运维**：`sys_scheduler`「提供定时器，按特定周期执行指定逻辑」，是策略内的定时，不是系统调度；Mod 列表里没有对账、重放核对。
- 核对：https://github.com/ricequant/rqalpha/blob/master/README.rst ；https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_simulation/README.rst ；https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_risk/README.rst

### 2.5 Qlib —— 50k 星，2026-11 仍在推送，MIT

1. **数据**：自带 Yahoo 采集器（README 自己说「数据可能不完美」），`check_data_health.py` 检查缺失、价格/成交量跳变；**有 Point-in-Time 数据库**（财报多版本按公告日取值，`docs/advanced/PIT.rst`）；行情带 `$factor` 字段（`exchange.py` 注释说它用于按交易单位取整；用它做复权是凭印象）。无多来源裁决。
2. **研究**：这是它最强的一环：Alpha158/Alpha360 因子集，数十个模型基线，`qrun` 一条命令跑完数据集→训练→回测→评估；实验管理 `QlibRecorder`（ExperimentManager/Experiment/Recorder 三层，已核对 `docs/component/recorder.rst`；底层用 MLflow 是凭印象，未核对）；Rolling retraining、DDG-DA 概念漂移、RD-Agent 自动挖因子。划分 train/valid/test 是标准做法，但没有「封存期只看一次」这种制度。
3. **回测**：`Exchange`：`limit_threshold` 涨跌停（可用列表达式精确到每只）、`$close` 缺失视为停牌不可交易、`volume_threshold` 成交量占比、`trade_unit=100` 整手、`open_cost/close_cost/min_cost=5` 费用、`impact_cost` 冲击成本；嵌套决策框架可把日频组合拆到分钟级执行。`exchange.py` 里没有搜到 T+1 相关逻辑（只核对了这一个文件），无实盘通道，回测与「在线服务」用同一模型但撮合只在回测里。
4. **交易执行**：无券商通道；RL 订单执行（TWAP/PPO/OPDS）是研究示例。
5. **组合与风控**：README 列出「Planning-based portfolio optimization」并称覆盖风险建模与组合优化；`TopkDropoutStrategy`、`EnhancedIndexingStrategy` 这两个类名是凭印象，未核对；分析报告含 IC、分组收益、换手是凭印象，未核对；README 里没有 VaR、回撤控制。
6. **运维**：`Online serving` 与自动滚动训练；无账户对账。
- 核对：https://github.com/microsoft/qlib/blob/main/README.md ；https://github.com/microsoft/qlib/blob/main/docs/advanced/PIT.rst ；https://github.com/microsoft/qlib/blob/main/qlib/backtest/exchange.py

### 2.6 QUANTAXIS —— 11.4k 星，2026-09 仍在推送，MIT

1. **数据**：`QASU/QAFetch` 多市场数据，存 MongoDB/ClickHouse，自带「自动运维和数据更新」；依赖里列了 tushare、pytdx；有复权函数（`to_qfq/to_hfq`，凭印象，未核对）。没有多来源校验、PIT。
2. **研究**：因子化数据结构、`QAData` 内存数据库；没有样本外制度或试验登记。
3. **回测**：QIFI 统一账户协议（Python/Rust/C++ 一致），QARS2 Rust 回测引擎主打速度（「10 年日线回测 30 秒→3 秒」）；撮合真实度（涨跌停、停牌、成交量约束）README 没有说明，可信度以源码为准，本次未读。回测与实盘共用 QIFI 账户对象是它的卖点。
4. **交易执行**：历史上对接过 CTP、QMT 等（凭印象，未核对）；README 当前主推 QAEXCHANGE-RS 自建交易所。
5. **组合与风控**：多账户管理 `qifimanager`、`qaposition`；无组合风险度量。
6. **运维**：MongoDB 持久化、Docker 部署；无对账、逐日重放核对。
- 总体印象：模块多、文档碎、更迭快，个人用户要花很多时间跟版本。
- 核对：https://github.com/yutiansut/QUANTAXIS/blob/master/README.md

### 2.7 NautilusTrader —— 31.7k 星，2026-11 每日推送，LGPL-3.0

1. **数据**：Databento、Tardis、交易所原生数据适配器（已核对 README 集成表）；Parquet 数据目录（凭印象，未核对）；面向 tick/订单簿，无 A 股来源，无复权和多来源校验。
2. **研究**：没有因子研究工具；参数优化需自己外层循环。
3. **回测**：撮合引擎是**事件驱动、纳秒级、确定性**的，支持 L1/L2/L3 订单簿、bar 执行时的 OHLC 顺序建模；`FillModel` 可配置「限价触碰是否成交的概率」`prob_fill_on_limit`、「一跳不利滑点的概率」`prob_slippage`，并提供分层流动性、部分成交、按成交量敏感的多种填充模型；`MakerTakerFeeModel`；延迟模型是凭印象，未核对。README 明文：「同一份策略和执行算法代码可以在回测与实盘之间运行」，并单独写了一节「Backtest and live differences」（通道能力、传输失败导致指令结果未知、时序交错、持久化、外部订单、对账）。
4. **交易执行**：这是业界开源里最完整的：订单状态机含 in-flight 处理，支持 IOC/FOK/GTC/GTD/AT_THE_OPEN/AT_THE_CLOSE、冰山、post-only、条件单、OCO/OTO；断线按心跳超时重连并回放订阅；**启动时和运行中与交易所做执行对账**（订单、持仓与 venue 报告对齐，识别外部创建的订单）。通道以加密货币交易所、IB、Databento 为主，无 A 股券商。
5. **组合与风控**：`RiskEngine` 在回测、沙盒、实盘里都存在，位于下单和改单路径上：价格与数量精度、单笔名义金额上限 `max_notional_per_order`、现金账户余额影响、下单与改单限速、交易状态 `ACTIVE/HALTED/REDUCING`；不通过时产生带标准原因码的 `OrderDenied` 事件。无波动率目标、VaR。
6. **运维**：可选 Redis 持久化状态与消息总线；**事件溯源**：事件库是「影响状态的历史」的持久权威，缓存只是它的投影，可以用同一份日志重放、校验、重建状态（文档自注：API 仍在演进，把该页当作设计契约）。无调度、告警。
- 核对：https://github.com/nautechsystems/nautilus_trader/blob/develop/README.md ；https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/live.md ；https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/backtesting/fill-models.md

### 2.8 QuantConnect LEAN —— 22.6k 星，2026-11 仍在推送，Apache-2.0，C# 为主、支持 Python 算法

1. **数据**：美股用 **factor file** 处理拆分分红、map file 处理改名/退市（已核对 `Common/Data/Auxiliary` 下有 `FactorFile`、`LocalDiskMapFileProvider` 等）；数据要按 LEAN 格式自备或从其云端付费下载（凭印象，未核对）；无 A 股来源。
2. **研究**：`lean research` 本地 Jupyter，`lean optimize` 参数优化（README）；`Algorithm.Framework` 下分 Selection/Alphas/Portfolio/Execution/Risk 五个目录（已核对）；无样本外制度。
3. **回测**：对交易现实的分项建模是它的特点：按证券类型的 `FillModel`（`EquityFillModel` 等）、`SlippageModel`（Constant/VolumeShare/MarketImpact）、`BuyingPowerModel`、`DelayedSettlementModel`（延迟结算）、`ShortMarginInterestRateModel`（以上已核对文件名）；按券商的 `FeeModel` 是凭印象；回测与实盘**同一份算法与同一套模型**（`lean backtest` / `lean live`）。无 A 股涨跌停、T+1。
4. **交易执行**：`Brokerages` 目录含 WebSocket 基类、订单簿、Paper 券商；订单类型含 Market/Limit/StopMarket/StopLimit/LimitIfTouched/MarketOnOpen/MarketOnClose/TrailingStop/Combo（已核对 `Common/Orders` 文件名）；实盘通道 IB、Alpaca、Tradier、Binance 等在各自独立仓库（凭印象，未核对）。
5. **组合与风控**：Portfolio Construction 模型：等权、Insight 加权、均值方差、最小方差、最大夏普、Black-Litterman、Risk Parity；Risk Management 模型：组合最大回撤、单证券最大回撤、跟踪止损、行业暴露上限、单证券最大浮盈止盈。回测统计 `PortfolioStatistics` 含 Sharpe、**Probabilistic Sharpe Ratio**、Sortino、Alpha/Beta、信息比率、跟踪误差、换手、**VaR 99/95**。**这是本次调研的开源框架里组合构造与风控规则最齐的一套。**
6. **运维**：README 的用法是 Docker 加 `lean` 命令行；云端实盘的监控与通知是凭印象，未核对；本地没有看到对账工具。
- 核对：https://github.com/QuantConnect/Lean/blob/master/README.md ；目录清单 https://github.com/QuantConnect/Lean/tree/master/Algorithm.Framework/Risk ；https://github.com/QuantConnect/Lean/tree/master/Algorithm.Framework/Portfolio ；https://github.com/QuantConnect/Lean/tree/master/Common/Orders/Slippage

### 2.9 vectorbt（开源版）—— 9.9k 星，2026-11 仍在推送，Fair Code 许可（商业用途受限）；PRO 版付费

1. **数据**：`vbt.YFData` 拉数据，README 称可预处理并生成合成序列；无复权裁决、无 PIT。
2. **研究**：这是它最强的一环：NumPy/Numba 向量化，「比较成千上万个想法」；信号生成/排序/分布分析；**滚动/扩展窗口切分在开源版有**（`generic/splitters.py` 的 `RangeSplitter`、`RollingSplitter`、`ExpandingSplitter`），随机搜索、条件参数、交叉验证教程在 PRO。收益率访问器里有 **`deflated_sharpe_ratio`**、`value_at_risk`、`cond_value_at_risk`、滚动夏普与滚动最大回撤（已核对 `returns/accessors.py` 的方法名）。无试验登记。
3. **回测**：`Portfolio.from_signals/from_orders/from_holding`，费用（README 示例 `fees=0.001`）；滑点、`size_type`、现金共享是凭印象；**限价单、杠杆、合约乘数只在 PRO**；README 没有提涨跌停、T+1、停牌、成交量约束，也没有实盘。
4. **交易执行**：无。
5. **组合与风控**：开源版有组合级绩效（drawdown、trades 统计）和上面的 VaR/CVaR 度量，组合优化在 PRO。没有事前风控。
6. **运维**：无。
- 核对：https://github.com/polakowo/vectorbt/blob/master/README.md ；https://github.com/polakowo/vectorbt/blob/master/vectorbt/returns/accessors.py ；https://github.com/polakowo/vectorbt/blob/master/vectorbt/generic/splitters.py

### 2.10 bt / ffn —— 3.0k / 2.7k 星，2026-11 仍在推送，MIT

1. **数据**：`ffn.get(..., provider='yahoo')` 取价（README）；无清洗复权。
2. **研究**：bt 的「算法树」（`SelectAll/SelectMomentum/WeighEqually/WeighInvVol/WeighERC/WeighMeanVar/Rebalance`）用于快速组合调仓策略对比；ffn 出 CAGR、夏普、Sortino、Calmar、最大回撤等（已核对 `ffn/core.py`）；没有样本外制度。
3. **回测**：README 写「配置佣金与交易成本模型」；按收盘价调仓、可选整数份额是凭印象，未核对；无内置滑点模型、涨跌停、T+1、停牌；无实盘。
4. **交易执行**：无。
5. **组合与风控**：`bt/algos.py` 里有 `WeighEqually`、`WeighInvVol`（逆波动率）、`WeighERC`（风险平价）、`WeighMeanVar`、`TargetVol`（目标波动率）、`LimitWeights`/`LimitDeltas`（权重与换手上限）、`PTE_Rebalance`（按预期跟踪误差触发再平衡）、`CapitalFlow`、`CorporateActions`（已核对类名）。对 ETF 轮动这种「权重怎么定」的问题是最现成的工具箱。ffn 的指标含 Sortino、Calmar、信息比率，没有 VaR/ES。
6. **运维**：无。
- 核对：https://github.com/pmorissette/bt/blob/master/README.md ；https://github.com/pmorissette/ffn/blob/master/README.md

### 2.11 easytrader —— 10.3k 星，无许可证

- **现状（已核对，重要）**：2026-11-22 取到的仓库 README 全文只有一句「Removed according to regulations.」，仓库根目录只剩这一个文件，最近推送 2026-10-16。也就是说它的代码已经从官方仓库撤下。
- 它原来做的事（凭印象，未核对）：用模拟键鼠/界面自动化操作同花顺、通用券商客户端，以及雪球组合、miniQMT，提供买卖、撤单、查持仓，是「没有量化权限的小资金账户自动下单」最常见的土办法。数据、研究、回测、风控、运维五个环节它都不提供；没有订单状态机，界面一变就失效。
- 对本项目的含义：小资金自动下单这条路的合规风险是实打实的，本项目「出清单、人工下单」的定位在这一点上不是落后，是选择。
- 核对：https://github.com/shidenggui/easytrader （`gh api repos/shidenggui/easytrader/readme` 与 `/contents`）

### 2.12 国内平台（概括）

**聚宽 JoinQuant**（已核对官方 API 文档）
- 数据：平台内置全市场数据，文档称「当日的回测数据会在收盘后通过多数据源进行校验，并在 T+1 的 00:01 更新」；指数成分股可取「历史任意时刻」以避免未来函数；提供「真实价格（动态复权）回测模式」：拆分、合并、分红时按历史情况处理账户（现金和持仓数量变化），取历史数据时按当时时点做前复权。
- 回测：按天或分钟（文档的撮合表），另有 tick；市价单「最新价 + 滑点」撮合；`order_volume_ratio` 限制成交量不超过当日成交量的某个比例（默认 1.0，文档举例 0.25）；涨跌停时无对手盘则买单/卖单被撤或挂单。文档写「模拟盘规则同回测」，但成交量限制只在回测里生效、模拟交易「全部成交」。
- 研究：Notebook 研究环境、因子库与因子分析（凭印象，未核对）；无封存期制度。
- 执行/风控/运维：实盘通道早年对个人开放、现已基本收紧（凭印象，未核对）；模拟交易推送信号（凭印象，未核对）。
- 核对：https://www.joinquant.com/help/api/help （正文由 `https://www.joinquant.com/help/api/getContent?name=api` 返回）

**米筐 Ricequant**：开源部分即 2.4 节 RQAlpha（已核对）；平台版 RQAlpha Plus + RQData 是付费的，数据含停牌、ST、拆分分红；另有 RQFactor 因子检验、RQOptimizer 组合优化、RQPAttr 归因（这三个产品的能力：凭印象，未核对）。

**掘金量化 MyQuant**（已核对官方 SDK 文档）
- 「策略只有两种模式，回测模式与实时模式」，`run(mode=MODE_BACKTEST|MODE_LIVE)` 同一份策略文件切换；回测参数只有复权方式（不复权/前复权/后复权）、初始资金、佣金比例、滑点比例；查询历史行情支持「定点复权」（`adjust_end_time` 指定复权基准时点，可避免用到未来的复权因子）。
- 文档提到终端里的仿真交易和实盘交易；实盘是否必须券商托管版未核对；L2 数据「仅券商托管版本支持」。涨跌停、成交量限制的撮合细则本页没有写，未核对。
- 核对：https://www.myquant.cn/docs2/sdk/python/快速开始.html

**QMT / miniQMT（迅投）**（已核对官方知识库首页）
- XtQuant「是基于迅投 MiniQMT 衍生出来的一套完善的 Python 策略运行框架」，「运行前需要先启动 MiniQMT 客户端」；`xtdata` 提供历史和实时 K 线、分笔、财务、合约信息、板块；`xttrader` 提供报单、撤单、查资产/委托/成交/持仓，并接收资金、委托、成交、持仓的主推。
- 这是个人能拿到的**最正规的 A 股程序化交易通道**（券商开通，门槛各家不同，本项目文档 R09 记录「50 万」的说法出处弱）。QMT 完整版内置回测、风控在券商柜台侧，这两点是凭印象，未核对。
- 核对：https://dict.thinktrader.net/nativeApi/start_now.html

**PTrade（恒生）**（核对的是第三方镜像站，内容自称是「在原 API 文档基础上加入个人理解」，**不是恒生官方站点**）
- 策略托管在券商机房运行，内网环境不能联网、不能自行装第三方库；回测支持日线、分钟，交易另支持 tick（3 秒）。
- 回测设置：`set_commission`、`set_slippage`/`set_fixed_slippage`、`set_volume_ratio`（默认 0.25，本周期最大成交量为市场可成交总量的四分之一，超出部分不继续挂单）、`set_limit_mode`（可关闭成交量限制）；交易侧有委托/成交主推回调、`cancel_order`、`check_limit` 涨跌停判断、`send_email`/`send_qywx` 通知、`get_deliver` 交割单、`get_fundjour` 资金流水、`get_trades_file` 对账数据文件。
- 框架自带持久化（pickle 保存全局变量、账户与订单信息，重启后恢复）。
- 核对：https://ptradeapi.com/ （第三方镜像）

**平台类共同点**：数据和通道是它们相对任何自建方案的根本优势（全市场、L2、官方通道、柜台风控）；共同弱点是研究纪律完全靠用户自觉、撮合规则是黑盒且不能逐笔对账、策略和历史记录锁在平台里。

## 3. 对标表

读表说明：
- 「本项目现状」只按读到的文档和配置填；标「不确定」的是文档没有写清、我也没有逐行读源码确认的。
- **本项目的实盘从未用真实成交跑过，模拟盘只跑了 1 个交易日**（`docs/严谨性核查.md` R19、R20）。下表里「有」指功能已实现并有测试，不等于经过实战检验；同类框架大多有多年的大量用户。
- 「做得最好的对象」只在本次调研的范围内比较，做法取自第 2 节已核对的内容；带 * 的是凭印象。

| # | 能力项 | 本项目现状 | 做得最好的 1–2 个对象及做法 |
| --- | --- | --- | --- |
| **数据** | | | |
| D1 | 多数据源交叉裁决 | **有**。4 个来源逐日比对，至少 2 个支持且严格多数才确认，否则待查、不进回测；10 只 ETF 里 32211 行四源一致、242 行三源（R10） | 聚宽：文档称当日数据「收盘后通过多数据源进行校验」，但过程对用户不可见。开源框架里没有看到自带裁决的；Qlib 的 `check_data_health` 是单一来源的健康检查 |
| D2 | 来源改写历史的发现与留痕 | **有**。旧记录存 `data\raw\revisions`，并触发「回放核对不一致」 | 没有看到自带这一项的对象。Qlib PIT 解决的是财报多版本，不是行情被改写 |
| D3 | 除权除息独立核对 | **有**。通达信记录为准，BaoStock 前收盘价和新浪分红核对，至少两个来源相符 | LEAN（factor file）、zipline（adjustments 模块）都把调整单独存储，但来源单一、不做交叉核对 |
| D4 | 策略只能看到截至当日的数据 | **有**。策略输入是「截至某日的数据视图」；解除封存那次运行里旧区间指标逐位不变（核查第一节） | 聚宽「真实价格（动态复权）」模式按当时时点复权并处理账户；掘金 `adjust_end_time` 定点复权 |
| D5 | 财报、指数成分的时点数据库 | **没有**（ETF 轮动用不到；方案 4.1 列为股票策略的前置） | Qlib：PIT 数据库按公告日存财报多版本。聚宽：指数成分可取历史任意时刻 |
| D6 | 数据健康检查（缺失、跳变、日期） | **有**，每日校验不过则当日停止。具体检查项以代码为准，方案 4.1 列的六项是否全部实现：不确定 | Qlib：`check_data_health.py` 查缺失、价格与成交量大幅跳变 |
| D7 | 覆盖面（全市场、分钟、L2、财务） | **没有**。只有 10 只 ETF 和指数的日线 | QMT `xtdata`：历史与实时 K 线、分笔、财务、板块。PTrade：十档与逐笔 |
| **研究** | | | |
| R1 | 设计期/验证期/封存期，封存期由程序拒绝访问 | **有**。已启用过一次，结论是未通过，实盘因此不开始 | 没有看到自带的。vectorbt 提供滚动/扩展切分器，Qlib 用 train/valid/test 分段，但都不限制你看几次 |
| R2 | 试验登记与规程修订留痕 | **有**。每次回测记入 `trials.jsonl`（含失败的、含代码版本）；规程修订必须写「改之前看过什么」 | Qlib `QlibRecorder`：实验/运行两级管理，保存参数、指标、产物，功能比本项目完整；但不记录「看过什么」 |
| R3 | 滚动样本外（walk-forward） | **没有**。只有一次性三段切分 | vectorbt：`RollingSplitter`、`ExpandingSplitter`。Qlib：Rolling Retraining 基线 |
| R4 | 多重检验校正（Deflated / Probabilistic Sharpe） | **没有**。只在 `holdout_reading` 里手写了一句「夏普的一个标准误约 0.6」 | vectorbt：`deflated_sharpe_ratio`。LEAN：回测统计含 `ProbabilisticSharpeRatio` |
| R5 | 参数稳健性（不取孤峰） | **有**。按相邻参数平滑后的夏普选参，网格端点不参选，另有 `fragility` 检查 | vn.py：穷举与遗传算法直接取最优，没有邻域要求。vectorbt：能很快画出整张参数面，判断留给人 |
| R6 | 因子研究工具（IC、分层、因子库） | **没有** | Qlib：Alpha158/Alpha360、数十个模型基线、`qrun` 全流程。vn.py 4.0 `vnpy.alpha` |
| **回测** | | | |
| B1 | 回测、模拟盘、实盘记账共用同一段代码 | **有**。同一个 `Simulator.step`，实盘只把模拟撮合换成导入的真实成交；调仓清单与撮合也是同一套算法 | NautilusTrader：同一份策略与执行算法代码跑回测和实盘，风控引擎两边都在，并明文列出仍会不同的六类情形。LEAN：同一算法与同一套 reality model |
| B2 | 涨跌停 | **有**。按参考价和品种、日期的涨跌幅（10%/20% 按日期切换）算到最小报价单位；开盘涨停不买、跌停不卖。上市首日未建模 | Qlib：`limit_threshold` 可用表达式精确到每只每天。RQAlpha：`price_limit`。vn.py `vnpy.alpha` 只用固定的前收 ×1.1/0.9 |
| B3 | T+1 按品种、按日期 | **有**。股票类 ETF T+1，跨境/黄金/债券类当天可卖，跨境 ETF 2015-01-19 之前按 T+1 | RQAlpha：`stock_t1` 一个全局开关。其余开源框架未见 |
| B4 | 停牌与「除权日停牌」 | **有**。无行情则顺延；除权日停牌时事件推迟到复牌日生效，份额与价格始终配套 | Qlib：`$close` 缺失视为停牌。RQAlpha：`inactive_limit`。推迟生效这一条没有在同类文档里看到 |
| B5 | 分红到账延迟、份额折算、挂单随折算调整 | **有**。分红记应收、第 7 个交易日到账；折算向下取整、挂单同比例折算 | 聚宽：动态复权模式下分红拆分直接处理账户的现金和持仓数量。RQAlpha：`dividend_reinvestment` |
| B6 | 成交量约束 | **有**。单只当日成交不超过成交量 5% | zipline：`VolumeShareSlippage` 默认 2.5%，超出部分拆到后续 bar。RQAlpha、PTrade：默认 25%。聚宽：`order_volume_ratio` 可设，默认 1.0 |
| B7 | 滑点与冲击成本模型 | **部分**。固定比例滑点后向不利方向取到最小报价单位；比例本身仍是假设值，没有用真实成交校准 | zipline：冲击 ∝ 成交量占比的平方。NautilusTrader：按概率的一跳滑点、分层流动性、订单簿撮合 |
| B8 | 独立实现逐笔对数 | **有**。评审按规则文档独立重写一遍，14 组参数的真实数据加 600 个随机场景逐笔一致（R13） | 这是流程不是框架功能，没有对象把它做成内置能力 |
| **交易执行** | | | |
| E1 | 券商通道自动下单 | **没有，有意不做**。出清单、人工下单、导入成交 | QMT `xttrader`：报单、撤单、查询加主推。vn.py：XTP、TORA 等接口。PTrade：券商机房托管 |
| E2 | 订单状态机（部分成交、撤改单、拒单、断线后结果未知） | **部分**。按日粒度：成交、顺延、放弃三种去向，部分成交靠「未成交数量」顺延；没有盘中状态、撤改单、重连 | NautilusTrader：完整状态机，处理指令结果未知、心跳超时重连并回放订阅。vn.py：6 种状态加各接口实现 |
| E3 | 算法单（TWAP、冰山等） | **没有** | vn.py `algo_trading`：TWAP、Sniper、Iceberg、BestLimit。NautilusTrader：执行算法与冰山、条件单 |
| E4 | 成交回报入账与计划外成交 | **有**，但靠手工导出文件再导入；计划外成交照记并标注；格式没有用真实券商文件核对过 | NautilusTrader：识别外部创建的订单并纳入对账。PTrade：委托/成交主推，非本策略的主推 `order_id` 为空 |
| **组合与风控** | | | |
| K1 | 事前风控规则 | **部分**。总开关、单笔金额上限、单张清单笔数上限、卖出不超过账面；方案 4.4 写的「委托价偏离上限」是否实现：不确定 | vn.py `risk_manager`：活动委托数、全天委托/撤单笔数、重复报单、单笔手数、合法性。NautilusTrader `RiskEngine`：名义上限、限速、交易状态、标准拒单原因码 |
| K2 | 回撤控制 | **部分**。净值回撤超 25% 停止出清单、交给人决定；**回测里没有这条**（`risk.toml` 自己写明） | LEAN：`MaximumDrawdownPercentPortfolio`、`TrailingStopRiskManagementModel` 是算法的一部分，回测和实盘都生效 |
| K3 | 波动率目标、逆波动率、风险平价赋权 | **没有**。前 K 只等权，留 1% 现金 | bt：`TargetVol`、`WeighInvVol`、`WeighERC`、`LimitWeights`。LEAN：Risk Parity、最小方差、均值方差、Black-Litterman |
| K4 | 风险度量（VaR/ES、滚动波动） | **没有**。只有年化波动、最大回撤及水下天数、卡玛、跟踪误差 | vectorbt：`value_at_risk`、`cond_value_at_risk`、滚动夏普与滚动回撤。LEAN：VaR 99/95 |
| K5 | 归因 | **部分**。相对基准的超额、跟踪误差、信息比率、相关性、分年收益、费用与滑点占比；没有按持仓或按「选择/择时」拆分 | 米筐 RQPAttr*、pyfolio*。本次核对到的只有 LEAN 的 Alpha/Beta/信息比率，与本项目相当 |
| **运维** | | | |
| O1 | 调度、漏跑补跑、重复执行安全 | **有**。Windows 计划任务；漏掉的交易日按序补；同一天重复执行不重算；进程锁 | PTrade：策略托管在券商机房每天自动运行，并自带状态持久化与重启恢复 |
| O2 | 告警推送 | **没有**。只有退出码、日志和日报顶部的提示；方案 4.7 提到的邮件/企业微信没有实现（源码里搜不到相关字样） | PTrade：`send_email`、`send_qywx`。聚宽：模拟交易推送信号* |
| O3 | 账本可重放并逐日核对 | **有**。日志只追加，每次运行先全量重算并与日志逐日比对，不一致就停；`account-rebase` 留原因 | NautilusTrader：事件溯源，事件库是状态历史的权威，可重放与校验（文档自注 API 仍在演进）。范围比本项目大；是否每次启动都强制校验，读过的文档里没有写 |
| O4 | 与券商对账 | **部分**。`reconcile` 需要手工输入券商的现金和持仓；能识别「差额正好是应收分红」 | NautilusTrader：启动时和运行中自动与交易所报告对齐订单与持仓。PTrade：`get_deliver` 交割单、`get_fundjour` 资金流水 |
| O5 | 结果可复现 | **有**。账户建账时冻结参数、标的池、费率、撮合设定；每日记录带数据指纹；试验记录带代码版本 | Qlib `QlibRecorder`：每次运行的参数、指标、产物入库 |
| O6 | 账户数据的自动备份 | **没有**。手册只写「请定期备份」`data\accounts` | NautilusTrader：可选 Redis 持久化。PTrade：券商服务器侧持久化 |

小结：36 项里本项目「有」19 项、「部分」6 项、「没有」11 项。没有的 11 项里，D5、D7、R6、E1、E3 这 5 项是定位决定的；R3、R4、K3、K4、O2、O6 这 6 项是可以补、也值得讨论的，逐项见第 4 节。
「有」的 19 项集中在数据裁决、撮合规则、账本核对这三块，也就是「算得对不对」；「没有」和「部分」集中在组合风控、统计检验、通道与告警，也就是「赚不赚、稳不稳、省不省事」。

## 4. 本项目明显落后的前 10 项

排序标准：对一个 2 万元、每周调仓、持有 1 至 2 只 ETF、人工下单的个人账户，补上之后实际有多大用。不是按「同类里谁做得多漂亮」排。

先说一句不在表里但比表里任何一项都重要的话：**目前唯一的策略没有通过样本外检验**（封存期最大回撤 -24.40%，比买入持有沪深300ETF 的 -21.08% 更深，夏普 0.64 低于等权基准的 0.70）。下面任何一项补上，都不会把一个没通过检验的策略变成通过的。系统是否「平庸」和策略是否有效是两件事，用户感受到的平庸很可能来自后者。

| 排名 | 落后项（对标表编号） | 现状与差距 | 对这个账户有多大用 | 值不值得补 |
| --- | --- | --- | --- | --- |
| 1 | 回撤控制不在回测里（K2） | 25% 暂停线只在出清单时生效，回测和研究报告里没有它。实盘一旦触发，账面就和回测走上两条路，这正是本项目在撮合规则上花大力气消除的那种分叉。LEAN 的做法是把回撤规则当作算法的一部分，回测、实盘都执行 | 大。封存期没过的恰好是最大回撤这一条；而且方案 4.4 自己写了「降仓规则事先写定，并和策略一起回测」，现在没有做到 | 值得。要么把它做成策略的一部分并回测，要么明确它只是人工急停、并在报告里写明回测不含它 |
| 2 | 没有告警推送（O2） | 计划任务无人值守，出问题只体现在退出码、日志和日报顶部。用户不主动去看就不知道数据校验没过、回放不一致或实盘在等成交。PTrade 自带邮件和企业微信通知 | 大。周频策略最容易出的事故不是算错，是「该下单那天没人知道要下单」 | 值得，成本很低。公司网络是否放行要先确认（方案 4.7 已提到） |
| 3 | 赋权只有等权（K3） | 持有 2 只时各一半，不看各自波动。10 只标的里有国债、黄金、跨境、创业板，波动差几倍。bt 的 `WeighInvVol`、`TargetVol`、LEAN 的 Risk Parity 都是现成做法 | 中到大。直接作用在回撤上。但有两个限制：一是这属于新的策略想法，封存期已经用掉，只能靠以后的新数据检验；二是 2 万元下国债 ETF 一手约 1.4 万元，权重做不细 | 值得研究，不保证有效。按现有规程走，不能拿 2024 年以来的数据挑 |
| 4 | 没有多重检验校正（R4） | 试验都登记了，但没有用登记的试验次数去折算夏普（Deflated Sharpe），也没有给出夏普的置信区间。vectorbt 有 `deflated_sharpe_ratio`，LEAN 报告里有 Probabilistic Sharpe | 中。它不会让策略变好，但能在更早的阶段、不动用封存期的情况下告诉你「这个夏普在试过 14 组参数之后还剩多少」 | 值得。公式是公开的，输入（试验次数、收益序列）本项目都已经有 |
| 5 | 没有滚动样本外（R3） | 只有一次性的三段切分，而封存期已经看过。以后研究新策略，样本外只能等新数据。vectorbt 的滚动/扩展切分器、Qlib 的滚动重训练能在研究期内部反复模拟「定参数→往后走」 | 中。对周频、10 只标的来说样本本来就少，滚动检验的结论也不会很强，但比只看一段好 | 值得，但要防止它变成又一个可以反复调的旋钮：滚动方案本身要事先写进规程 |
| 6 | 账户数据没有自动备份（O6） | `data\accounts` 是手册里写明的「唯一不能重建的东西」，目前只是提醒用户定期备份 | 中。丢一次就丢掉全部实盘记录，而实盘记录是以后唯一的样本外证据 | 值得，成本很低 |
| 7 | 日报里没有前瞻性的风险度量（K4） | 只有事后的年化波动和最大回撤。没有当前持仓的滚动波动、历史模拟 VaR/ES、两只持仓的相关性。vectorbt、LEAN 都有 | 小到中。持有 1 至 2 只 ETF 时 VaR 说不出多少年化波动没说的东西；有用的是「当前组合比历史平均更险还是更稳」这一行 | 可以补最简单的几项，不值得做成体系 |
| 8 | 归因只到基准层面（K5） | 能说跑赢或跑输基准多少，说不出是哪只标的、哪几周造成的。2024 年落后等权约 22 个百分点（-2.91% 对 +18.86%），现有报告解释不了原因 | 小到中。对改进策略有帮助，对日常运行没有 | 可以补按持仓的贡献拆分；Brinson 之类用不上 |
| 9 | 成交回报与对账靠手工（E4、O4） | 导出文件再导入，对账时手工敲现金和持仓。QMT、PTrade 是主推和接口查询；NautilusTrader 自动对账 | 小。封存期 186 笔成交、约 2.9 年，平均每周一两笔，手工几分钟。真正的短板是**成交文件格式从未用真实券商导出核对过**（R19），这个不解决，第一次实盘导入就可能卡住 | 自动化不值得补（定位不同，见下）。用真实导出文件验证一次是必须的 |
| 10 | 自动下单、盘中订单状态机、撤改单、断线重连、算法单（E1、E2、E3） | 都没有。vn.py、NautilusTrader、QMT、PTrade 在这里领先本项目不止一代 | 很小。单笔约 1 万元、在集合竞价挂一次单，算法单无用武之地（5% 成交量上限在回测里是否触发过，我没有核对回测记录） | **不值得补**（定位不同） |

**因为定位不同而不值得补的落后**

- 自动下单与一切盘中执行能力（第 10 项）。本项目文档记录的判断是：按 2026 年的规范，个人用外部程序经 miniQMT、文件或界面自动化下单属于不得使用的方式（`docs/方案.md` 4.6，这是项目自己的结论，我没有核对监管原文）；easytrader 官方仓库现在只剩一句「Removed according to regulations.」，是这条路风险的一个旁证。周频、每次一两笔，人工下单的代价是每周几分钟。
- 分钟/tick 级撮合、订单簿、延迟模型（NautilusTrader、聚宽盘口撮合）。日线信号、开盘集合竞价成交，用不上。R12 已经量过开盘价假设的影响。
- 因子库、机器学习流程、自动挖因子（Qlib、vn.py alpha）。10 只 ETF、每周一个截面，样本量撑不起这类方法，用上只会更容易过拟合。
- 全市场数据、财报 PIT、L2（D5、D7）。做股票多因子时才是前提，届时免费数据是否够用本身就是问题（方案 4.1 列了三项没有免费来源的数据）。
- 冲击成本模型（B7 的后半）。1 万元的单子没有可测的冲击。B7 里值得做的只有一件事：实盘跑起来后用 `execution-stats` 的真实滑点回填假设值。
- 多资产、期货、期权、多市场、多账户并发。不在范围内。

**不算落后于同类、但属于自身短板的**（同类没有对应功能，所以进不了上表）：待查数据没有人工裁决入口，出现时账户会停住；模拟盘只有 1 天；实盘流程没有用真实成交走过。

## 5. 本项目已经领先或少见的做法

每条写明依据和「别人通常怎么做」。共同的限定：这些领先都在「正确性和纪律」上，成立的范围是 10 只 ETF 的日线；它们不产生收益，也没有经过长时间实盘检验。

1. **行情按多个免费来源逐日裁决，确认不了的不进回测。**
   依据：开发状态「已定的设计」、R10 的行数统计、R03 对沪深300 指数 20 个真正对不上的交易日的逐日处理。
   别人：开源框架默认信任喂进来的那一份数据。Qlib 的 README 直接写着自带数据来自 Yahoo、「可能不完美」，建议用户自备高质量数据；vn.py、backtrader、zipline 只提供接入口。聚宽文档称做了多数据源校验，但用户看不到哪一天哪个值被裁决过。本项目的少见之处是裁决过程和结果可以逐行审计。

2. **账本只追加，每次运行先把全部历史重算一遍并逐日核对，对不上就停。**
   依据：操作手册第 1、3 节，`account-verify`、`account-rebase`。
   别人：在读过的文档里，回测结果是一次性产物，实盘状态存在内存或数据库里，没有看到哪个对象在每次启动时用当前代码和数据把历史重推一遍。NautilusTrader 的事件溯源在设计上更通用，但文档自己说 API 仍在演进。PTrade 用 pickle 保存状态，重启时以保存的状态覆盖初始化的值。本项目把「数据被来源悄悄改了」「代码改了撮合规则」这两类问题变成了必然被发现的事。

3. **研究规程由程序执行，而且真的按结论办了。**
   依据：`config/research.toml` 的三段切分、事先写定的选参规则与通过标准、每条修订的 `seen_before`、封存期默认拒绝访问；封存期结果是「未通过」，随后「实盘不开始」。
   别人：没有一个调研对象内置封存期或「修订要写明看过什么」。Qlib 的实验记录、vectorbt 的切分器是工具，不限制使用次数。个人量化里常见的做法是在全样本上调到好看为止。
   限定：这是纪律而不是技术，任何人用任何框架都可以手工做到；本项目只在一个策略上走过一遍，而且文档自己承认验证期已被两次修订污染。

4. **撮合规则先写成文字，再由独立评审按文字重写一遍，与引擎逐笔核对。**
   依据：R13（14 组参数的真实数据、600 个随机场景逐笔一致），`review/` 下两轮评审共 40 多条意见与逐条处理。
   别人：框架的撮合逻辑由维护者测试，用户通常不会去独立复现。本项目方案里引用的常识是「同一个策略放到另一个平台复现，净值对得上才算合格」，实际做了的个人项目很少（这一句是我的判断，没有统计依据）。

5. **A 股 ETF 微观规则的细致程度。**
   依据：撮合规则第 2 至 7 节：T+1 按品种并按日期（跨境 ETF 2015-01-19 前后不同）、涨跌幅按日期切换、除权日停牌推迟到复牌日生效、分红记应收第 7 个交易日到账、折算零头与挂单同步折算、清仓单带零头、最低佣金、十进制取整。
   别人：vn.py `vnpy.alpha` 的涨跌停是固定的前收 ×1.1/0.9 且只排除一字板；RQAlpha 的 T+1 是一个全局开关；Qlib 的涨跌停可配得很精确，但 `exchange.py` 里没有看到 T+1 和分红到账的处理。本次核对范围内，没有一个开源框架在日线层面把这些全部做了。
   限定：只在 10 只 ETF 上验证过；上市首日涨跌幅没有建模；聚宽等平台内部做到什么程度是黑盒，无法比较。

6. **回测、模拟盘、实盘记账是同一个函数，调仓清单的限价与回测的限价是同一个数。**
   依据：撮合规则开头与第 8 节；第二版修订表里「限价只在清单上有、回测按任何开盘价成交」被当作缺陷改掉。
   别人：NautilusTrader 和 LEAN 也做到了策略代码同源，而且范围大得多，这一条本项目是**并列**而不是领先。少见的是做法本身：把「实盘」定义为「把模拟撮合换成导入的真实成交」，因此人工下单也能享受同源。
   限定：实盘这一支从未用真实成交跑过。

7. **把撮合假设对结果的影响量出来，并把自己说错、做错的事逐条记下。**
   依据：`scripts/measure_assumptions.py` 的五组对照（R11、R12、R15），`docs/严谨性核查.md` 的 20 条。
   别人：框架文档一般只说明有哪些可配参数，不会告诉你「分红按次日还是第 7 日到账差 16 元」「卖出设不设限价差 1 个百分点、证据只有 8 笔」。

8. **账户建账时冻结参数、标的池、费率和撮合设定。**
   依据：操作手册第 2 节。别人：本次读到的文档里没有看到对应做法（不代表没有）。

## 6. 对「超越同类所有量化方案」的判断

这个目标按字面是做不到的，也不该按字面去做。调研对象是通用框架和商业平台，本项目是一个单一用途的应用，两边擅长的东西不在同一条轴上。

**可以做到同类最好的维度**（限定在：个人、免费数据、A 股 ETF、日线或周线、人工下单）

- 数据可信度的可审计性。已经是本次调研范围里最好的，前提是标的少。
- 回测与账本的一致性、可重放、可追溯。已经处在第一梯队。
- 研究纪律。没有对象内置同等的约束；补上多重检验校正和事先写定的滚动检验之后会更完整。
- A 股 ETF 日线规则的正确性。已经比核对到的开源框架细。
- 对自身局限的诚实程度。这不是技术指标，但对一个要拿真钱下注的人来说是最有用的。

**补一补可以追平、但谈不上超越的维度**

- 组合赋权、风险度量、统计检验、归因。都是公开方法，bt、vectorbt、LEAN 早就有。能做到的是「够用且经过同样严格的核对」，做不到比它们更全。
- 告警、备份这类运维杂项。

**不可能也不应该比的维度**

- 交易执行与通道。NautilusTrader、vn.py 是多年、多人、面向机构场景的工程；QMT、PTrade 有券商柜台和机房。个人账户既受监管约束，又没有需要它们的交易频率和资金量。在这里投入是负收益。
- 数据广度与深度。全市场、分钟、L2、财报、另类数据是付费平台的核心资产。免费来源能支撑 10 只 ETF 的日线，支撑不了股票多因子需要的历史涨跌停价、ST 状态、指数权重（方案 4.1 自己列的缺口）。
- 机器学习投研流程。Qlib 在这条线上有完整的基线和社区。10 只标的、每周一个截面的问题不需要它，硬上只会放大过拟合。
- 研究速度与规模。vectorbt 能一次比较成千上万组参数。对本项目这是坏事不是好事：试得越多，多重检验的折扣越大。
- 实战检验与生态。同类对象的星标从两千到五万不等，多数已有多年的用户反馈（用户数没有可靠数字）；本项目的模拟盘只有 1 天，实盘是 0 天。这个差距只能靠时间补，不能靠开发补。

**更根本的一点**：顶级机构的优势主要在信号、数据和执行，不在框架。本项目在「算得对、记得清、不自欺」上已经超过了大多数个人方案，也超过了核对到的开源框架的默认状态；但它唯一的策略没有通过样本外检验。如果用户说的「平庸」指的是收益，那么继续打磨系统各环节不对症；对症的是用现有的规程去研究第二个、第三个策略，并接受其中大多数同样通不过。如果指的是系统能力，那么第 4 节的前 6 项补完，这个系统在它的定位里就没有明显的短板了。

## 7. 本次调研的局限

- 各对象只核对了 README 和少数文档页或源码文件，写的是「文档说它提供什么」，没有安装运行，没有验证它们实际表现如何。
- 第 2 节里标「凭印象」的有 27 处，没有一条被用作对标表「做得最好的对象」一栏的唯一依据（表里带 * 的 3 处除外）。它们集中在：vn.py 的界面监控与回测/实盘分工、backtrader 的优化接口名、zipline 调整的应用时点、订单对象与 alphalens、RQAlpha 的免费 bundle、Qlib 的 MLflow、`$factor` 复权、两个策略类名与分析报告内容、QUANTAXIS 的复权与通道、NautilusTrader 的 Parquet 目录与延迟模型、LEAN 的数据获取、按券商费率、实盘券商清单与云端通知、vectorbt 的滑点等参数、bt 的成交细节、easytrader 原有功能、聚宽的研究环境、实盘通道与推送、米筐三个付费产品、QMT 的内置回测与柜台风控。
- PTrade 核对的是第三方镜像站，不是恒生官方文档。QMT 只核对了 XtQuant 的入口页。掘金只核对了一页快速开始。聚宽核对的是官方 API 文档正文。
- 「没有看到某功能」不等于「没有」，尤其是 LEAN、NautilusTrader 这种体量的项目。对标表里凡是说同类「没有」的地方，准确的读法是「在读过的文档里没有看到」。
- 本项目现状一栏没有逐行读源码；标了「不确定」的两处（D6 的检查项、K1 的委托价偏离上限）需要对着代码确认后再写进最终报告。
- 监管口径（个人能否外接程序下单）引用的是项目自己的方案文档，没有核对交易所或券商原文。
