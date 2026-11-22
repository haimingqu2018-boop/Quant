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
| 数据 | 四个免费来源（通达信日线包、BaoStock、新浪、腾讯等网页来源）逐日逐字段按多数裁决：至少 2 个来源支持且严格多于其他取值才确认，否则待查、不进回测；除权除息以通达信记录为准，用 BaoStock 前收盘价和新浪分红核对；来源改写历史时旧记录存入 `data\raw\revisions` | 开发状态「已定的设计」、操作手册第 3 节、严谨性核查 R03/R04/R10 |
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
2. **研究**：4.0 新增 `vnpy.alpha`：Alpha158 因子集（源自 Qlib）、Lasso/LightGBM/MLP 模型、`lab` 投研流程；`cta_backtester` 图形界面参数优化（穷举与遗传算法 `run_bf_optimization`/`run_ga_optimization`）。没有样本外/封存期/试验登记这类过拟合防护。
3. **回测**：`vnpy.alpha` 的撮合（`alpha/strategy/backtesting.py` `cross_order`）：限价单按 bar 的 high/low 判断是否可成交，涨跌停只按「前收 × 1.1 / 0.9」固定比例、且只排除「全天一字板」；成交价可选开盘价或 bar 的 VWAP；按 long_rate/short_rate 收费。没有 T+1、停牌推迟生效、分红折算处理、成交量上限（源码里未见）。回测与实盘的策略类同一套，但撮合逻辑是回测引擎独有的。
4. **交易执行**：这是它最强的一环。A 股可用中泰 XTP、华鑫奇点 TORA 等接口（需券商开通）；`algo_trading` 带 TWAP、Sniper、Iceberg、BestLimit 算法单；`OrderData` 有 SUBMITTING/NOTTRADED/PARTTRADED/ALLTRADED/CANCELLED/REJECTED 状态；`paper_account` 本地仿真撮合。
5. **组合与风控**：`risk_manager` 是**事前**规则引擎：活动委托数上限、全天委托/撤单笔数、重复报单、单笔手数上限、委托合法性（合约存在、价格是最小跳的整数倍）；`portfolio_manager` 做子账户盈亏跟踪。没有波动率目标、回撤控制、VaR/ES、归因。
6. **运维**：图形界面 `trader` 运行时监控（日志、委托、成交），`vnpy_webtrader` 可远程；没有内置调度、对账（与券商持仓的自动核对）、逐日重放核对。
- 核对：https://github.com/vnpy/vnpy/blob/master/README.md ；https://github.com/vnpy/vnpy_riskmanager/blob/main/README.md ；https://github.com/vnpy/vnpy/blob/master/vnpy/alpha/strategy/backtesting.py

### 2.2 backtrader —— 23.8k 星，最后推送 2024-08，GPL-3.0，作者已停更

1. **数据**：CSV/pandas/Yahoo 等 Feed，重采样、回放、期货换月；没有任何数据清洗、复权、时点一致性。A 股数据要自己喂。
2. **研究**：`cerebro.optstrategy` 多进程网格穷举；Analyzers（SharpeRatio、SQN、TimeReturn、DrawDown）；PyFolio 集成。没有样本外划分或试验登记。
3. **回测**：`BackBroker` 支持 Market/Close/Limit/Stop/StopLimit/StopTrail/OCO/Bracket；滑点可按比例或固定值，并可控制「是否作用于开盘价」「超出 high/low 时是否撮合」；`filler` 可自定义按成交量限制；佣金方案可自定义（含保证金、利息）；`cheat-on-open/close` 是显式开关。没有涨跌停、T+1、停牌、分红拆分（需要自己预处理数据）。实盘只有 IB、Oanda、Visual Chart，与回测共用策略代码。
4. **交易执行**：订单状态机（Submitted/Accepted/Partial/Completed/Canceled/Expired/Margin/Rejected），支持部分成交与撤单；没有国内券商通道，没有算法单。
5. **组合与风控**：Sizers 决定下单数量；没有事前风控规则，没有组合风险度量。
6. **运维**：无调度、告警、对账；`Writer` 可输出 CSV 日志。
- 核对：https://www.backtrader.com/docu/broker/ ；https://github.com/mementum/backtrader/blob/master/README.rst

### 2.3 zipline-reloaded —— 2.0k 星，2026-11 仍在推送，Apache-2.0

1. **数据**：Bundle 机制把日线/分钟数据写入本地库，**拆分、分红、合并作为 adjustments 单独存储，回测时按日期应用**（这是它相对多数框架的特点，`DataPortal` 按时点返回调整后价格）；`exchange_calendars` 交易日历；没有多来源校验。免费 bundle 以 Quandl/Yahoo 为主，A 股要自己写 ingest。
2. **研究**：Pipeline API 做横截面因子计算，alphalens-reloaded 做因子分析（IC、分层收益），pyfolio-reloaded 做绩效归因。没有内置样本外/walk-forward 流程。
3. **回测**：`VolumeShareSlippage`（成交量占比上限默认 2.5%、价格冲击 ∝ 占比²）、`FixedSlippage`、`VolatilityVolumeShare`（期货），超出成交量上限自动拆到后续 bar（`LiquidityExceeded`）；佣金 PerShare/PerTrade/PerDollar。没有涨跌停、T+1。Quantopian 关闭后无实盘。
4. **交易执行**：Blotter 有订单对象与部分成交，可取消；无券商通道。
5. **组合与风控**：`finance/controls.py` 有**事前交易守卫**：`MaxOrderCount`、`MaxOrderSize`、`MaxPositionSize`、`LongOnly`、`RestrictedListOrder`、`AssetDateBounds`、`MaxLeverage`、`MinLeverage`（已核对类名）；无波动率目标、VaR。
6. **运维**：无。
- 核对：https://github.com/stefan-jansen/zipline-reloaded/blob/main/README.md ；https://github.com/stefan-jansen/zipline-reloaded/blob/main/src/zipline/finance/slippage.py

### 2.4 RQAlpha —— 6.9k 星，2026-10 仍在推送，**仅限非商业使用**

1. **数据**：自带免费 bundle（`rqalpha download-bundle`，日线为主），完整数据靠付费 RQData（含交易日、拆分分红、停牌、ST 判断）。无多来源校验，无 PIT。
2. **研究**：无因子研究工具，参数优化靠自己循环；无过拟合防护。
3. **回测**：`sys_simulation` 日回测撮合可选当前 bar 收盘价或 VWAP，**涨跌停限制 `price_limit`、成交量占比上限 `volume_limit`（默认 25%）、无成交量标的不撮合 `inactive_limit`**、按比例或按跳的滑点、每日计提管理费；`sys_transaction_cost` 按品种收费；`sys_accounts` 有 `stock_t1`（股票 T+1 开关）、`dividend_reinvestment`（分红再投资）、退市按退市价返还现金、平仓前仓位校验（已核对配置项；分红到账时点和拆分的处理细节未核对）。策略代码回测与实盘模拟同一套，但 README 明确「实盘」是在 Ricequant 平台上。
4. **交易执行**：开源部分没有券商通道（实盘走米筐平台）；无算法单。
5. **组合与风控**：`sys_risk` 事前校验：限价合法、标的可交易、资金足够、自成交。`sys_analyser` 出收益、夏普、最大回撤、alpha/beta 等。无波动率目标、VaR。
6. **运维**：`sys_scheduler` 是策略内的定时函数（每日/每周/每月），不是系统调度；无对账、无重放核对。
- 核对：https://github.com/ricequant/rqalpha/blob/master/README.rst ；https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_simulation/README.rst ；https://github.com/ricequant/rqalpha/blob/master/rqalpha/mod/rqalpha_mod_sys_risk/README.rst

### 2.5 Qlib —— 50k 星，2026-11 仍在推送，MIT

1. **数据**：自带 Yahoo 采集器（README 自己说「数据可能不完美」），`check_data_health.py` 检查缺失、价格/成交量跳变；**有 Point-in-Time 数据库**（财报多版本按公告日取值，`docs/advanced/PIT.rst`）；行情用 `$factor` 做复权。无多来源裁决。
2. **研究**：这是它最强的一环：Alpha158/Alpha360 因子集，数十个模型基线，`qrun` 一条命令跑完数据集→训练→回测→评估；实验记录用 MLflow Recorder（可复现）；Rolling retraining、DDG-DA 概念漂移、RD-Agent 自动挖因子。划分 train/valid/test 是标准做法，但没有「封存期只看一次」这种制度。
3. **回测**：`Exchange`：`limit_threshold` 涨跌停（可用列表达式精确到每只）、`$close` 缺失视为停牌不可交易、`volume_threshold` 成交量占比、`trade_unit=100` 整手、`open_cost/close_cost/min_cost=5` 费用、`impact_cost` 冲击成本；嵌套决策框架可把日频组合拆到分钟级执行。`exchange.py` 里没有搜到 T+1 相关逻辑（只核对了这一个文件），无实盘通道，回测与「在线服务」用同一模型但撮合只在回测里。
4. **交易执行**：无券商通道；RL 订单执行（TWAP/PPO/OPDS）是研究示例。
5. **组合与风控**：`TopkDropoutStrategy` 等组合策略、`EnhancedIndexingStrategy` 带风险模型的组合优化（planning-based portfolio optimization）；分析报告含 IC、分组收益、换手；无 VaR/回撤控制。
6. **运维**：`Online serving` 与自动滚动训练；无账户对账。
- 核对：https://github.com/microsoft/qlib/blob/main/README.md ；https://github.com/microsoft/qlib/blob/main/docs/advanced/PIT.rst ；https://github.com/microsoft/qlib/blob/main/qlib/backtest/exchange.py

### 2.6 QUANTAXIS —— 11.4k 星，2026-09 仍在推送，MIT

1. **数据**：`QASU/QAFetch` 从通达信、tushare 等抓取，存 MongoDB/ClickHouse，自带「自动运维和数据更新」；有复权函数（`to_qfq/to_hfq`，凭印象，未核对）。没有多来源校验、PIT。
2. **研究**：因子化数据结构、`QAData` 内存数据库；没有样本外制度或试验登记。
3. **回测**：QIFI 统一账户协议（Python/Rust/C++ 一致），QARS2 Rust 回测引擎主打速度（「10 年日线回测 30 秒→3 秒」）；撮合真实度（涨跌停、停牌、成交量约束）README 没有说明，可信度以源码为准，本次未读。回测与实盘共用 QIFI 账户对象是它的卖点。
4. **交易执行**：历史上对接过 CTP、QMT 等（凭印象，未核对）；README 当前主推 QAEXCHANGE-RS 自建交易所。
5. **组合与风控**：多账户管理 `qifimanager`、`qaposition`；无组合风险度量。
6. **运维**：MongoDB 持久化、Docker 部署；无对账、逐日重放核对。
- 总体印象：模块多、文档碎、更迭快，个人用户要花很多时间跟版本。
- 核对：https://github.com/yutiansut/QUANTAXIS/blob/master/README.md

### 2.7 NautilusTrader —— 31.7k 星，2026-11 每日推送，LGPL-3.0

1. **数据**：Databento、Tardis、交易所原生数据适配器；Parquet 数据目录（`ParquetDataCatalog`）；面向 tick/订单簿，无 A 股来源，无复权和多来源校验。
2. **研究**：没有因子研究工具；参数优化需自己外层循环。
3. **回测**：撮合引擎是**事件驱动、纳秒级、确定性**的，支持 L1/L2/L3 订单簿、bar 执行时的 OHLC 顺序建模；`FillModel` 可配置「限价触碰是否成交的概率」`prob_fill_on_limit`、「一跳不利滑点的概率」`prob_slippage`，并提供分层流动性、部分成交、按成交量敏感的多种填充模型；`MakerTakerFeeModel`；可加延迟模块。README 明文：「同一份策略和执行算法代码可以在回测与实盘之间运行」，并单独写了一节「Backtest and live differences」（通道能力、传输失败导致指令结果未知、时序交错、持久化、外部订单、对账）。
4. **交易执行**：这是业界开源里最完整的：订单状态机含 in-flight 处理，支持 IOC/FOK/GTC/GTD/AT_THE_OPEN/AT_THE_CLOSE、冰山、post-only、条件单、OCO/OTO；断线按心跳超时重连并回放订阅；**启动时和运行中与交易所做执行对账**（订单、持仓与 venue 报告对齐，识别外部创建的订单）。通道以加密货币交易所、IB、Databento 为主，无 A 股券商。
5. **组合与风控**：`RiskEngine` 在回测、沙盒、实盘里都存在，位于下单和改单路径上：价格与数量精度、单笔名义金额上限 `max_notional_per_order`、现金账户余额影响、下单与改单限速、交易状态 `ACTIVE/HALTED/REDUCING`；不通过时产生带标准原因码的 `OrderDenied` 事件。无波动率目标、VaR。
6. **运维**：可选 Redis 持久化状态与消息总线；**事件溯源**：事件库是「影响状态的历史」的持久权威，缓存只是它的投影，可以用同一份日志重放、校验、重建状态（文档自注：API 仍在演进，把该页当作设计契约）。无调度、告警。
- 核对：https://github.com/nautechsystems/nautilus_trader/blob/develop/README.md ；https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/live.md ；https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/backtesting/fill-models.md

### 2.8 QuantConnect LEAN —— 22.6k 星，2026-11 仍在推送，Apache-2.0，C# 为主、支持 Python 算法

1. **数据**：LEAN 数据格式 + 云端数据库（付费）；本地用 `lean data download`；美股有**按日的 factor file**处理拆分分红、按日的 map file 处理改名/退市、**券商可交易日历和 security database**；无 A 股来源。
2. **研究**：Research 环境（Jupyter），`lean optimize` 参数优化（网格/欧几里得），`lean report` 回测报告；Alpha Framework 把策略拆成 Universe/Alpha/Portfolio/Execution/Risk 五个模型；无样本外制度。
3. **回测**：「Reality Modeling」是它的核心卖点：按证券类型的 `FillModel`（`EquityFillModel` 等）、`SlippageModel`（Constant/VolumeShare/MarketImpact）、`FeeModel` 按券商、`BuyingPowerModel`、`SettlementModel`（T+2 结算）、`VolatilityModel`、`MarginInterestRateModel`；回测与实盘**同一份算法与同一套模型**（`lean backtest` / `lean live`）。无 A 股涨跌停、T+1。
4. **交易执行**：`Brokerages` 目录含 WebSocket 基类、订单簿、Paper 券商；订单类型含 Market/Limit/Stop/StopLimit/MarketOnOpen/MarketOnClose/TrailingStop/ComboOrders；实盘通道 IB、Alpaca、Tradier、Binance、Coinbase 等（各自独立仓库）。
5. **组合与风控**：Portfolio Construction 模型：等权、Insight 加权、均值方差、最小方差、最大夏普、Black-Litterman、Risk Parity；Risk Management 模型：组合最大回撤、单证券最大回撤、跟踪止损、行业暴露上限、单证券最大浮盈止盈。回测统计 `PortfolioStatistics` 含 Sharpe、**Probabilistic Sharpe Ratio**、Sortino、Alpha/Beta、信息比率、跟踪误差、换手、**VaR 99/95**。**这是本次调研的开源框架里组合构造与风控规则最齐的一套。**
6. **运维**：Docker 化运行；云端 Live 有监控与通知（付费）；本地无对账工具。
- 核对：https://github.com/QuantConnect/Lean/blob/master/README.md ；目录清单 https://github.com/QuantConnect/Lean/tree/master/Algorithm.Framework/Risk ；https://github.com/QuantConnect/Lean/tree/master/Algorithm.Framework/Portfolio ；https://github.com/QuantConnect/Lean/tree/master/Common/Orders/Slippage

### 2.9 vectorbt（开源版）—— 9.9k 星，2026-11 仍在推送，Fair Code 许可（商业用途受限）；PRO 版付费

1. **数据**：`vbt.YFData` 等拉数据、预处理、合成序列；无复权裁决、无 PIT。
2. **研究**：这是它最强的一环：NumPy/Numba 向量化，「比较成千上万个想法」；信号生成/排序/分布分析；**walk-forward optimization 与 ML 标签生成在开源版有**，随机搜索、条件参数、交叉验证教程在 PRO。无试验登记。
3. **回测**：`Portfolio.from_signals/from_orders/from_holding`，费用、固定滑点、`size_type`、现金共享；**限价单、杠杆、合约乘数只在 PRO**；无涨跌停、T+1、停牌、成交量约束（开源版）；无实盘。
4. **交易执行**：无。
5. **组合与风控**：开源版有组合级绩效（drawdown、trades 统计），组合优化在 PRO。
6. **运维**：无。
- 核对：https://github.com/polakowo/vectorbt/blob/master/README.md

### 2.10 bt / ffn —— 3.0k / 2.7k 星，2026-11 仍在推送，MIT

1. **数据**：`ffn.get` 从 Yahoo 取价；无清洗复权。
2. **研究**：bt 的「算法树」（`SelectAll/SelectMomentum/WeighEqually/WeighInvVol/WeighERC/WeighMeanVar/Rebalance`）用于快速组合调仓策略对比；ffn 出 CAGR、夏普、Calmar、最大回撤、月度表；没有样本外制度。
3. **回测**：按收盘价调仓、可设佣金函数、整数份额；无滑点模型、涨跌停、T+1、停牌；无实盘。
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
- 回测：按日/分钟/tick；市价单「最新价 + 滑点」撮合；`order_volume_ratio` 限制成交量不超过当日成交量的某个比例（例 0.25）；涨跌停时无对手盘则买单/卖单被撤或挂单；税费可设。模拟盘规则同回测。
- 研究：Notebook 研究环境、因子库与因子分析（凭印象，未核对）；无封存期制度。
- 执行/风控/运维：实盘通道早年对个人开放、现已基本收紧（凭印象，未核对）；模拟交易可微信推送信号。
- 核对：https://www.joinquant.com/help/api/help （正文由 `https://www.joinquant.com/help/api/getContent?name=api` 返回）

**米筐 Ricequant**：开源部分即 2.4 节 RQAlpha（已核对）；平台版 RQAlpha Plus + RQData 是付费的，数据含停牌、ST、拆分分红；另有 RQFactor 因子检验、RQOptimizer 组合优化、RQPAttr 归因（这三个产品的能力：凭印象，未核对）。

**掘金量化 MyQuant**（已核对官方 SDK 文档）
- 「策略只有两种模式，回测模式与实时模式」，`run(mode=MODE_BACKTEST|MODE_LIVE)` 同一份策略文件切换；回测参数只有复权方式（不复权/前复权/后复权）、初始资金、佣金比例、滑点比例；查询历史行情支持「定点复权」（`adjust_end_time` 指定复权基准时点，可避免用到未来的复权因子）。
- 有终端内仿真交易；实盘需券商托管版；L2 数据「仅券商托管版本支持」。涨跌停、成交量限制的撮合细则本页没有写，未核对。
- 核对：https://www.myquant.cn/docs2/sdk/python/快速开始.html

**QMT / miniQMT（迅投）**（已核对官方知识库首页）
- XtQuant「是基于迅投 MiniQMT 衍生出来的一套完善的 Python 策略运行框架」，「运行前需要先启动 MiniQMT 客户端」；`xtdata` 提供历史和实时 K 线、分笔、财务、合约信息、板块；`xttrader` 提供报单、撤单、查资产/委托/成交/持仓，并接收资金、委托、成交、持仓的主推。
- 这是个人能拿到的**最正规的 A 股程序化交易通道**（券商开通，门槛各家不同，本项目文档 R09 记录「50 万」的说法出处弱）。回测在 QMT 完整版内置，撮合细则未核对。风控在券商柜台侧。
- 核对：https://dict.thinktrader.net/nativeApi/start_now.html

**PTrade（恒生）**（核对的是第三方镜像站，内容自称是「在原 API 文档基础上加入个人理解」，**不是恒生官方站点**）
- 策略托管在券商机房运行，内网环境不能联网、不能自行装第三方库；回测支持日线、分钟，交易另支持 tick（3 秒）。
- 回测设置：`set_commission`、`set_slippage`/`set_fixed_slippage`、`set_volume_ratio`（默认 0.25，本周期最大成交量为市场可成交总量的四分之一，超出部分不继续挂单）、`set_limit_mode`（可关闭成交量限制）；交易侧有委托/成交主推回调、`cancel_order`、`check_limit` 涨跌停判断、`send_email`/`send_qywx` 通知、`get_deliver` 交割单、`get_fundjour` 资金流水、`get_trades_file` 对账数据文件。
- 框架自带持久化（pickle 保存全局变量、账户与订单信息，重启后恢复）。
- 核对：https://ptradeapi.com/ （第三方镜像）

**平台类共同点**：数据和通道是它们相对任何自建方案的根本优势（全市场、L2、官方通道、柜台风控）；共同弱点是研究纪律完全靠用户自觉、撮合规则是黑盒且不能逐笔对账、策略和历史记录锁在平台里。

