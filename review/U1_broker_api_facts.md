# U1 组：券商通道接口事实核查（xtquant / QMT 内置 / PTrade / easytrader）

调研日期 2026-11-22。只做网页调研，没有安装任何包，没有连接任何券商，没有 QMT 终端实测。

证据等级：**一手** = 官方文档页或官方包源码，本次实际打开读到；**二手** = 博客、问答、第三方教程；**未核实** = 没找到可靠来源。

主要来源（下文用缩写）：

- [DOC] 迅投知识库 xttrader 页（一手）https://dict.thinktrader.net/nativeApi/xttrader.html
- [FAQ] 迅投知识库 xtquant 常见问题（一手）https://dict.thinktrader.net/nativeApi/question_function.html
- [START] 迅投知识库 快速开始（一手）https://dict.thinktrader.net/nativeApi/start_now.html
- [PYPI] PyPI 包页（一手）https://pypi.org/project/xtquant/
- [EX] 迅投知识库 xtquant 完整实例（一手）https://dict.thinktrader.net/nativeApi/code_examples.html
- [MIRROR] / [MIRROR24] GitHub 上的 xtquant 包源码镜像（非官方账号，见 1.4）；[IN-*] 迅投知识库内置 Python 各页（一手，见 6.1）；[PT] ptradeapi.com（二手，见 6.2）

凡标"源码"的事实都来自镜像而不是直接读 PyPI wheel，可信度低于官网页一档。

**域名更正**：任务里写的 `dict.thinktrading.net` 无法解析（DNS 失败）。PyPI 包页指向的官方文档域名是 `dict.thinktrader.net`，本次全部从这个域名读取。

## 0 结论摘要

1. **可以放心照着写的**（官方文档页逐字读到）：连接七步及返回值、`order_stock` / `order_stock_async` / 四个撤单函数的签名与返回值、五个查询函数、XtAsset/XtOrder/XtTrade/XtPosition 等对象的字段名、order_status 48–57+255、回调方法名、常量名（§1–§4）。常量数值来自镜像源码，其中 23/24、5/11、42–48 与官方内置 API 页的 opType / prType 数值相符。
2. **照着写但要留开关的**：`commission` 等 2024-08 之后新增的字段（老版本包没有，用 `getattr` 取）；市价类型（沪深不同，ETF 是否适用未写）；`order_remark` 按 ≤24 字节 ASCII 生成，用它做幂等键。
3. **硬约束**（前五条官方文档原话，最后一条来自镜像源码）：断线不自动重连；同一 session 两次 connect 间隔 >3 秒；回调里做同步查询会卡住；查询只有当日；查询返回 None 时"空"和"失败"分不开；`run_forever()` 的实现是 `while True: sleep(2)`，与文档"stop 后结束阻塞"的说法不符。
4. **必须在真终端验证的**：集合竞价与非交易时间报单行为、时间字段格式、佣金口径、回调时序、ETF 市价单——共 18 项，见 §8。
5. **比接口更大的问题**：2026-08-28 新规后个人通道在收口。有券商自 2026-07-06 停止 miniQMT 新申请；财联社称存量清理 2026 年底前完成、"自然人均不得接入"；easytrader 作者 2026-10-16 以 "Removed according to regulations" 下架项目。平安证券对个人的口径**查不到**。
6. 因此建议：xtquant 适配器做成默认关闭的可选后端；大 QMT 内置（`passorder` + `get_trade_detail_data`）有一手文档，可出桥接脚本；PTrade 只读到第三方镜像，只出模板；easytrader 不纳入。实盘启用前先拿到券商的书面答复。
7. 域名更正：官方文档站是 `dict.thinktrader.net`，任务里写的 `dict.thinktrading.net` 不存在。
8. 源码类事实来自 GitHub 上的非官方镜像（对应约 250516 版），不是直接读 PyPI 最新 wheel；装包后先 diff 再联调。

## 1 xtquant 连接与下单

### 1.1 连接步骤（全部一手，[DOC]「系统设置接口」「操作接口」两节）

| 步骤 | 调用 | 返回 | 文档原话 / 备注 |
|---|---|---|---|
| 1 | `XtQuantTrader(path, session_id)` | 实例 | `path` - str，"MiniQMT客户端userdata_mini的完整路径"；`session_id` - int，"与MiniQMT通信的会话ID，不同的会话要保证不重"。"通常情况下只需要创建一个XtQuant API实例" |
| 2 | `register_callback(callback)` | 无 | 参数是 `XtQuantTraderCallback` 子类的实例 |
| 3 | `start()` | 无 | "启动交易线程，准备交易所需的环境" |
| 4 | `connect()` | int | "连接成功返回0，失败返回非0"。"**该连接为一次性连接，断开连接后不会重连，需要再次主动调用**" |
| 5 | `subscribe(account)` | int | "订阅成功返回0，订阅失败返回-1"。订阅内容："资金账号、委托信息、成交信息、持仓信息" |
| 6 | `run_forever()` | 无 | "阻塞当前线程，进入等待状态，直到stop函数被调用结束阻塞"；2021-07-20 起支持 Ctrl+C 跳出 |
| 7 | `stop()` | 无 | "停止API接口" |

- 账号对象：`from xtquant.xttype import StockAccount`；`StockAccount('1000000365')` 或 `StockAccount('1000000365','STOCK')`。文档注释："StockAccount可以用第二个参数指定账号类型，如沪港通传'HUGANGTONG'，深港通传'SHENGANGTONG'"。第二个参数是**字符串**，不是 `xtconstant.SECURITY_ACCOUNT` 这类整数。（一手，[DOC] 快速入门）
- `path` 的两种取值（一手，[FAQ]）："miniqmt：路径指定到安装目录下\userdata_mini文件夹；投研端：路径指定到安装目录下\userdata文件夹"。
- `unsubscribe(account)`：成功 0，失败 -1。
- `set_relaxed_response_order_enabled(enabled)`：默认 False。不开启时，在 `on_stock_order` 等推送回调里调用**同步**查询会卡死；开启后不卡，但"查询和推送的数据在时序上会变得不确定"。官方建议："推荐在on_stock_order等推送回调中使用查询接口的异步版本，如query_stock_orders_async"。（一手，[DOC]）
  → 对适配器的含义：回调里只做入队，不做同步查询。

### 1.2 下单（一手，[DOC]「股票同步报单」「股票异步报单」）

签名：`order_stock(account, stock_code, order_type, order_volume, price_type, price, strategy_name, order_remark)`

| 参数 | 类型 | 文档说明 |
|---|---|---|
| account | StockAccount | 资金账号 |
| stock_code | str | "证券代码，如'600000.SH'"（代码.市场后缀，大写） |
| order_type | int | 委托类型，`xtconstant.STOCK_BUY` / `STOCK_SELL` |
| order_volume | int | "委托数量，股票以'股'为单位，债券以'张'为单位" |
| price_type | int | 报价类型，`xtconstant.FIX_PRICE` 等 |
| price | float | 委托价格 |
| strategy_name | str | 策略名称 |
| order_remark | str | 委托备注 |

- 返回："系统生成的订单编号，成功委托后的订单编号为大于0的正整数，如果为-1表示委托失败"。
- `order_stock_async(...)` 参数相同。返回："下单请求序号seq，成功委托后的下单请求序号为大于0的正整数，如果为-1表示委托失败"；"如果失败，则通过下单失败主推接口返回下单失败信息"。
- seq 与 order_id 的对应：`on_order_stock_async_response(response)` 收到 `XtOrderResponse`，字段 `account_type, account_id, order_id, strategy_name, order_remark, seq`。用 `response.seq` 对上 `order_stock_async` 的返回值，取 `response.order_id`。
- ETF 的数量单位：文档只写了股票"股"、债券"张"，**没有写基金/ETF**。ETF 按"份"申报，数值上与"股"同口径（100 份整数倍），这是按交易规则的推断，不是文档原话。
- ETF 代码格式：xttrader 页面没有 ETF 示例。一手旁证来自同一文档站的内置 API 页 [IN-T]，passorder 示例写的是 `'510050. SH'`（华夏上证50ETF，原文带一个空格，应为排版问题），opType 23/24 的说明是"股票/ETF/可转债买入/卖出"。所以 `510300.SH` / `159915.SZ` 配 `STOCK_BUY`/`STOCK_SELL` 是有文档依据的推断，仍需真终端确认。

### 1.3 撤单（一手，[DOC]）

| 调用 | 返回 |
|---|---|
| `cancel_order_stock(account, order_id)` | "返回是否成功发出撤单指令，0: 成功, -1: 表示撤单失败" |
| `cancel_order_stock_sysid(account, market, order_sysid)` | 同上。`market` 用 `xtconstant.SH_MARKET` / `SZ_MARKET`，`order_sysid` 是 str（柜台合同编号） |
| `cancel_order_stock_async(account, order_id)` | 撤单请求序号，>0 成功，-1 失败；"如果失败，则通过撤单失败主推接口返回撤单失败信息" |
| `cancel_order_stock_sysid_async(account, market, order_sysid)` | 同上 |

- 注意措辞：同步撤单返回 0 只表示"**成功发出撤单指令**"，不表示已撤。是否撤成要看委托状态变成 54（已撤）或 53（部撤），或者收到 `on_cancel_error`。
- `order_id` 参数说明里有一句："对于期货来说，是order结构中的order_sysid字段"。股票用下单返回的 order_id。

### 1.4 官方包源码里的补充（**一手但经镜像**：`xtquant/xttrader.py`、`xttype.py`、`xtconstant.py`、`xtquant/doc/xttrader.md`）

- 读取途径：[MIRROR] https://github.com/quant1x/xtquant ；[MIRROR24] https://github.com/Xuntou/XtQuant/tree/main/version_241014 。**两者都不是可验证的迅投官方账号**（Xuntou 组织 2025-05 才创建、未认证）。PyPI 的 wheel 浏览器 inspector.pypi.io 被 JS 校验挡住，所以没能直接读 250807.1.2 的 wheel。
- 可信度依据：两个镜像的 `xttype.py`、`xtconstant.py` 互相 diff（`xttrader.py` 没有 diff，只抽查了 connect / run_forever 两处相同），xttype 的差异是 `fetch_balance`、`secu_account`、`instrument_name`、`last_price`、`profit_rate` 等字段和银证转账类，与包内 doc 的版本记录（2024-11-28 条目）吻合；xtconstant 只差注释；常量数值、函数签名与官网页逐项一致。镜像内 doc 的版本记录止于 2025-04-09，推断对应官方 250516 版，**不是** PyPI 最新的 250807.1.2（后者新增了智能算法接口，见 [PYPI] 更新说明）。
- 包内 `doc/xttrader.md` 的版本记录比官网页长：官网止于 2024-06-27，包内到 2025-04-09。差异见 2.2 的"新增"字段。
- `XtQuantTrader.__init__(self, path, session, callback=None)`：path 以 gb18030 编码传给 C++ 客户端，所以中文路径可用。
- `connect()` 的实现只是 `self.async_client.connect()` 并记录 `self.connected = (result == 0)`，没有任何重连逻辑。
- `run_forever()` 的实现就是 `while True: time.sleep(2)`，**不会**因 `stop()` 而退出（和官网"直到stop函数被调用结束阻塞"的说法不一致）。适配器不要依赖它，自己写循环。
- `start()` 创建两个 `ThreadPoolExecutor(max_workers=1)`：所有推送回调（on_stock_order/on_stock_trade/...）在**同一个单线程**里顺序执行；同步查询的返回默认也在这个线程排队——这就是回调里调同步查询会死锁的原因。
- `order_stock` 同步版在源码里是：发异步请求后 `Future.result()` 阻塞等 `XtOrderResponse`，返回 `resp.order_id`。没有超时参数；有 `set_timeout(timeout=0)` 方法（源码存在，官网未列），含义未核实。
- `order_stock_async` 的 `seq` 来自 `async_client.nextSeq()`；`cancel_order_stock_async` 的回调是 `on_cancel_order_stock_async_response`（官网回调列表漏掉了这个方法，包内文档和源码里都有）。
- 源码里有一套 `queuing_order_errors_byseq/byid` 逻辑：如果 `on_order_error` 比 `on_order_stock_async_response` 先到，会被缓存，等异步回报回调执行完**再**触发 `on_order_error`。所以异步下单的顺序保证是：先 `on_order_stock_async_response`（拿到 order_id），后 `on_order_error`（如果失败）。
- `StockAccount.__init__(account_id, account_type='STOCK')`：account_id 非 str 时 `__new__` 返回一个**中文字符串而不是抛异常**（源码如此）；account_type 大小写不敏感，映射表 `ACCOUNT_TYPE_DICT = {1:'FUTURE', 2:'STOCK', 3:'CREDIT', ...}`。
- `cancel_order_stock_sysid(account, market, sysid)`：market 可传 int（0 上海 / 1 深圳）或 str（'SH'/'SZ'，源码通过 `MARKET_STR_TO_ENUM_MAPPING` 转换）。

## 2 查询与数据对象字段表

### 2.1 查询接口（一手，[DOC] + 源码）

| 调用 | 返回 | 备注 |
|---|---|---|
| `query_stock_asset(account)` | `XtAsset` 或 `None` | "返回None表示查询失败"。源码：取响应列表第 0 项 |
| `query_stock_orders(account, cancelable_only=False)` | `list[XtOrder]` 或 `None` | "当日所有委托"。"None表示查询失败或者当日委托列表为空"——**空列表和失败分不开** |
| `query_stock_order(account, order_id)` | `XtOrder` 或 `None` | 源码里是带 `m_nOrderID` 的 QueryStockOrdersReq，取第 0 项 |
| `query_stock_trades(account)` | `list[XtTrade]` 或 `None` | 当日成交 |
| `query_stock_positions(account)` | `list[XtPosition]` 或 `None` | 最新持仓 |
| `query_stock_position(account, stock_code)` | `XtPosition` 或 `None` | 单只 |
| `query_account_infos()` / `query_account_status()` | `list[XtAccountInfo]` / `list[XtAccountStatus]` | 不需要 account 参数 |
| 以上均有 `_async(account, callback)` 版本 | 回调收 list | 官方推荐在推送回调里用这些 |

- 查询范围只有"当日"。隔夜重启后 `query_stock_orders` 查不到前一日委托（文档措辞"当日所有委托"，推断）。
- 字段 `order_time`、`traded_time` 类型 int，文档没写是什么时间格式（时间戳还是 HHMMSS）。**必须在真终端验证。**

### 2.2 数据对象字段（一手；"新增"列指包内 doc 比官网多出的字段，来自 2024-08-27 / 2024-11-28 / 2025 的版本记录）

**XtAsset**：`account_type`(int) `account_id`(str) `cash`(float 可用金额) `frozen_cash`(float 冻结金额) `market_value`(float 持仓市值) `total_asset`(float 总资产)；新增 `fetch_balance`(float 可取资金, 2024-11-28)。

**XtOrder**：`account_type` `account_id` `stock_code`(str "600000.SH") `order_id`(int 订单编号) `order_sysid`(str 柜台合同编号) `order_time`(int 报单时间) `order_type`(int) `order_volume`(int 委托数量) `price_type`(int) `price`(float 委托价格) `traded_volume`(int 成交数量) `traded_price`(float 成交均价) `order_status`(int) `status_msg`(str "委托状态描述，如废单原因") `strategy_name`(str) `order_remark`(str) `direction`(int 股票不适用) `offset_flag`(int)；新增 `instrument_name`(str 证券名称) `secu_account`(str 股东代码)。
- 官网版对 `price_type` 有一句重要说明："该字段在返回时为柜台返回类型，不等价于下单传入的price_type，枚举值不一样功能一样"。即回报里的 price_type 可能是 `PRTP_FIX=11`/`PRTP_LATEST=5`/`PRTP_MARKET=12` 这套（xtconstant 里 `PRTP_*` 系列），不要拿它和 `FIX_PRICE` 做相等判断。
- 官网版对 `order_remark` 写了"委托备注，最大 24 个英文字符"；镜像里的包内文档这一行只有"委托备注"四个字，没有长度说明；[FAQ] 有（见 5.1）。两份文档谁更新说不清，按有限制处理。

**XtTrade**：`account_type` `account_id` `stock_code` `order_type` `traded_id`(str 成交编号) `traded_time`(int) `traded_price`(float 成交均价) `traded_volume`(int) `traded_amount`(float 成交金额) `order_id`(int) `order_sysid`(str) `strategy_name` `order_remark` `direction` `offset_flag`；新增 `commission`(float 手续费, 2024-08-27) `instrument_name` `secu_account`。
- **有佣金字段** `commission`，但文档只写"手续费"，是否含经手费/证管费、是否按笔分摊、是否可能为 0（券商不回传）——未核实，必须真终端验证。
- `traded_amount` 是否含费用：文档没说。按常规柜台口径是 价格×数量 的净额，推断。

**XtPosition**：`account_type` `account_id` `stock_code` `volume`(int 持仓数量) `can_use_volume`(int 可用数量) `open_price`(float 开仓价，官网注"返回与成本价一致") `market_value`(float) `frozen_volume`(int) `on_road_volume`(int 在途股份) `yesterday_volume`(int 昨夜拥股) `avg_price`(float 成本价) `direction`；新增 `instrument_name` `last_price`(float 当前价) `profit_rate`(float 盈亏比例) `secu_account` `float_profit`(float 浮动盈亏, 2025-02-13) `open_date`(str 股票不需要) `position_profit`(float 股票不需要)。
- 单位：源码 docstring 写 "持仓数量,股票以'股'为单位, 债券以'张'为单位"。
- T+1 可卖量用 `can_use_volume`；`volume - can_use_volume` 通常就是当日买入+冻结，推断。

**XtOrderResponse**（异步下单回报）：`account_type` `account_id` `order_id` `strategy_name` `order_remark` `seq`；源码里还有 `error_msg`（官网表未列）。
**XtCancelOrderResponse**：`account_type` `account_id` `order_id` `order_sysid` `cancel_result`(int "0 成功，-1 失败") `seq`；源码还有 `error_msg`。
**XtOrderError**：`account_type` `account_id` `order_id` `error_id`(int) `error_msg`(str) `strategy_name` `order_remark`。源码里推送对象还带 `seq` 属性（用于与异步请求配对）。
**XtCancelError**：`account_type` `account_id` `order_id` `market`(int 0 上海 1 深圳) `order_sysid` `error_id` `error_msg`。
**XtAccountStatus**：`account_type` `account_id` `status`(int，见 4.3)。

## 3 状态码与回调

### 3.1 委托状态 order_status（一手，[DOC] 与 xtconstant.py 数值一致）

| 常量 | 值 | 含义 | 终态？ |
|---|---|---|---|
| ORDER_UNREPORTED | 48 | 未报 | 否 |
| ORDER_WAIT_REPORTING | 49 | 待报 | 否 |
| ORDER_REPORTED | 50 | 已报 | 否 |
| ORDER_REPORTED_CANCEL | 51 | 已报待撤 | 否 |
| ORDER_PARTSUCC_CANCEL | 52 | 部成待撤 | 否 |
| ORDER_PART_CANCEL | 53 | 部撤（"已经有一部分成交，剩下的已经撤单"） | **是** |
| ORDER_CANCELED | 54 | 已撤 | **是** |
| ORDER_PART_SUCC | 55 | 部成（"已经有一部分成交，剩下的待成交"） | 否 |
| ORDER_SUCCEEDED | 56 | 已成 | **是** |
| ORDER_JUNK | 57 | 废单 | **是** |
| ORDER_UNKNOWN | 255 | 未知 | 不能当终态 |

- "终态"这一列是我按含义划分的，文档没有明说哪些是终态。48–57 正好是字符 '0'–'9' 的 ASCII 码，与 PTrade 的 status 字符一一对应（见 6.2），两个后端可以共用一张状态映射表。
- 废单原因看 `XtOrder.status_msg`。
- 文档没有说明 `query_stock_orders(cancelable_only=True)` 具体包含哪些状态，推断为 49/50/55（也可能含 48）。

### 3.2 回调方法全集（官网页一手；官网未列的几项来自镜像源码 `XtQuantTraderCallback` 基类 + 镜像内 doc）

| 方法 | 参数 | 触发 | 官网页是否列出 |
|---|---|---|---|
| `on_connected()` | 无 | 源码基类有此方法，但 `__init__` 里**没有绑定**任何推送到它；包内 doc 也没写。视为不可用 | 否 |
| `on_disconnected()` | 无 | "失去连接时推送信息" | 是 |
| `on_account_status(status)` | XtAccountStatus | 账号状态变动 | 是 |
| `on_stock_asset(asset)` | XtAsset | 资产变动推送 | 否（包内 doc 有） |
| `on_stock_order(order)` | XtOrder | "委托信息变动推送,例如已成交数量，委托状态变化等" | 是 |
| `on_stock_trade(trade)` | XtTrade | 成交推送 | 是 |
| `on_stock_position(position)` | XtPosition | 持仓变动推送 | 否（包内 doc 有） |
| `on_order_error(order_error)` | XtOrderError | 下单失败 | 是 |
| `on_cancel_error(cancel_error)` | XtCancelError | 撤单失败 | 是 |
| `on_order_stock_async_response(response)` | XtOrderResponse | 异步下单回报 | 是 |
| `on_cancel_order_stock_async_response(response)` | XtCancelOrderResponse | 异步撤单回报 | 否（源码+包内 doc 有） |
| `on_smt_appointment_async_response` / `on_bank_transfer_async_response` / `on_ctp_internal_transfer_async_response` | — | 约券/银证转账/CTP，与本项目无关 | 部分 |

- 所有推送在一个 max_workers=1 的线程池里串行执行（源码）。源码用 `executor.submit(callback, data)` 且不取结果，按 Python 线程池的行为，回调里抛的异常会留在 Future 里不打印（推断，未实测）——适配器的回调必须自己 try/except 记日志。
- **断线不自动重连**（一手，[DOC] connect 备注 + 源码）。收到 `on_disconnected` 后要自己重新 `connect()` + `subscribe()`；[FAQ] 又说"同一个session的两次python进程 connect之间必须超过3秒钟"，所以重连要退避 ≥3 秒。
- 一笔委托的典型推送序列（推断，文档没有给时序图）：`on_order_stock_async_response`(order_id) → `on_stock_order`(50 已报) → `on_stock_trade`(每笔成交) + `on_stock_order`(55/56) → `on_stock_asset`/`on_stock_position`。真终端验证。

## 4 常量表（常量名：官网页一手；数值：镜像里的 xtconstant.py，两个镜像版本数值相同；其中 order_status / account_status / direction / offset_flag 的数值官网页也有，一致）

```
# 账号类型（StockAccount 第二参数用字符串，内部映射到这些 int）
FUTURE_ACCOUNT = 1   SECURITY_ACCOUNT = 2 ('STOCK')   CREDIT_ACCOUNT = 3
# 委托类型 order_type
STOCK_BUY = 23   STOCK_SELL = 24   ETF_PURCHASE = 134   ETF_REDEMPTION = 135
# 报价类型 price_type（下单用）
LATEST_PRICE = 5          # 最新价
FIX_PRICE = 11            # 指定价/限价
MARKET_SH_CONVERT_5_CANCEL = 42   # 最优五档即时成交剩余撤销 [上交所][北交所][股票]
MARKET_SH_CONVERT_5_LIMIT  = 43   # 最优五档即时成交剩转限价 [上交所][北交所][股票]
MARKET_PEER_PRICE_FIRST    = 44   # 对手方最优价格 [上交所[股票]][深交所[股票][期权]][北交所]
MARKET_MINE_PRICE_FIRST    = 45   # 本方最优价格   [同上]
MARKET_SZ_INSTBUSI_RESTCANCEL = 46  # 即时成交剩余撤销 [深交所][股票][期权]
MARKET_SZ_CONVERT_5_CANCEL    = 47  # 最优五档即时成交剩余撤销 [深交所][股票][期权]
MARKET_SZ_FULL_OR_CANCEL      = 48  # 全额成交或撤销 [深交所][股票][期权]
# （18–24 是期货市价，略）
# 市场 market（撤单 sysid 版用）
SH_MARKET = 0   SZ_MARKET = 1   MARKET_ENUM_BEIJING = 70
MARKET_SHANGHAI = 'SH'   MARKET_SHENZHEN = 'SZ'   MARKET_BEIJING = 'BJ'
# 委托状态 order_status：见 3.1（48..57, 255）
# 账号状态 account_status
ACCOUNT_STATUS_INVALID=-1 OK=0 WAITING_LOGIN=1 ACCOUNT_STATUSING=2(登陆中) FAIL=3 INITING=4
CORRECTING=5 CLOSED=6(收盘后) ASSIS_FAIL=7 DISABLEBYSYS=8 DISABLEBYUSER=9
# 回报里的 price_type（柜台返回口径，PRTP_*；与下单口径数值不同）
PRTP_LATEST = 5   PRTP_FIX = 11   PRTP_MARKET = 12   PRTP_HANG = 13   PRTP_COMPETE = 14
PRTP_SALE5..SALE1 = 0..4   PRTP_BUY1..BUY5 = 6..10   PRTP_INVALID = -1
# offset_flag（XtOrder/XtTrade）
OFFSET_FLAG_OPEN = 48 (买入/开仓)   OFFSET_FLAG_CLOSE = 49 (卖出/平仓)
```

- 沪深市价单类型**不同**：上交所用 42/43（五档即成剩撤/剩转限价）或 44/45；深交所用 44/45/46/47/48。注释里只写"[股票]"，**没有写 ETF/基金**。ETF 是否接受这些市价类型取决于交易所规则（沪深基金都支持市价申报）和券商柜台，文档未说，**必须真终端验证**。
- `LATEST_PRICE=5`：官方示例里 price 传 `-1` 或 `0`（见 [EX] 交易示例，`order_stock_async(acc, stock, STOCK_BUY, 100, LATEST_PRICE, -1, ...)`）；源码 docstring 写"如果price_type为指定价, 那price为指定的价格, 否则填0"。它到底是"客户端取最新价后报限价单"还是别的语义，文档没有解释——我倾向前者，但**未核实**（见 §8 第 7 项）。
- 官网数据字典的提示："市价类型只在实盘环境中生效，模拟环境不支持市价方式报单"（一手，[DOC]）。
- `ORDER_TYPE_SET`、`ACCOUNT_TYPE_DICT`、`MARKET_STR_TO_ENUM_MAPPING` 这些查表结构在 xtconstant.py 里存在，可以直接用来做合法性校验。
- [EX] = 官方示例页 https://dict.thinktrader.net/nativeApi/code_examples.html （一手）

## 5 坑与限制

### 5.1 接口层面（一手，除非另注）

| 项 | 事实 | 来源 |
|---|---|---|
| 客户端登录模式 | 连接返回 -1 时第一检查项："客户端是否以极简模式登录（登录qmt系统时需要勾选极简模式）" | [FAQ] |
| path | miniQMT → `安装目录\userdata_mini`；投研端 → `安装目录\userdata`。路径里有中文可以（源码 gb18030 编码） | [FAQ]、源码 |
| 安装在 C 盘 | "每次都需要用管理员权限运行策略，才能正常连接"，官方"不建议安装在C盘"；可用往 userdata_mini 写文件来测权限 | [FAQ] |
| session_id | 不同 Python 进程/策略要不同；"同一个session的两次python进程 connect之间必须超过3秒钟"；每个 session 会在 userdata_mini 生成 `down_queue*` 文件，"不要写类似while True这种无限循环的尝试……占满硬盘"；官方示例用 `int(time.time())` 或在 [100,200) 内随机取、"100以内的id保留" | [FAQ]、[EX] |
| 下单权限 | "如果miniqmt开启后, userdata_mini文件夹内没有up_queue_xtquant文件，说明……没有对应函数下单的权限，需要联系券商开启" | [FAQ] |
| order_remark 长度 | 官网 XtOrder 表与 [FAQ]："极简客户端的order_remark字段有长度限制，最大 24 个英文字符(一个中文占3个)，超出的部分会丢弃。大qmt 没有长度限制"。镜像里的包内 doc 没有这句——**两处不一致，按 24 字节设计** | [DOC]、[FAQ] vs [MIRROR] doc |
| strategy_name 长度 | 任何来源都没写限制。未核实 | — |
| Python 版本 | 三处说法不一致：[START] 3.6–3.12；[FAQ] 3.6–3.11（"NO module named 'xtquant.IPythonAPiClient'" 即版本不支持）；[PYPI] 250807.1.2 写 3.6–3.13。**以 PyPI 最新为准，3.11/3.12 最稳妥** | [START] [FAQ] [PYPI] |
| 平台 | PyPI 说明写"Windows x64"，classifier 只有 Windows；wheel 标签是 `py3-none-any`、34.4 MB。推断：内含各 Python 版本的 Windows 二进制，所以别的系统 pip 装得上但跑不了（未打开 wheel 验证） | [PYPI] |
| pip 安装 | `pip install xtquant` 可用，最新 250807.1.2（2026-07-21），MIT；250807.1.1 被 yank | [PYPI] |
| 依赖 | PyPI 页没列 requires_dist；xtdata 用 pandas/numpy。本项目只用 xttrader 时依赖未核实 | — |
| 回调线程 | 单线程串行（见 1.4）；回调里不要同步查询 | 源码、[DOC] |
| 市价单 | "市价类型只在实盘环境中生效，模拟环境不支持"；沪深常量不同（见 4） | [DOC] |
| 隔夜 | 查询只有"当日"；重启后靠 `query_stock_orders` 对账只能对当天 | [DOC] |

### 5.2 集合竞价与非交易时间（**全部未核实**，文档没有任何说明）

- 9:15–9:25 能否通过 `order_stock` 报单：文档无记载。按交易所规则，开盘集合竞价接受限价申报，9:20–9:25 不接受撤单（见 C_rules_facts.md H 节）；xtquant 只是透传到柜台，是否被柜台拦截取决于券商。**真终端验证。**
- 非交易时间报单：文档无记载。推测要么 `order_stock` 返回 -1 并触发 `on_order_error`，要么进入 48 未报/49 待报等待次日——两种行为都有可能，二手资料没有一致说法。**真终端验证。** 适配器应在本地先做交易时段判断，不把这个交给柜台。
- 官方示例 [EX] 的主循环用 `'093000' <= now_time < '150000'` 判断交易时间，说明官方也假定在盘中才下单。

### 5.3 幂等与重启识别（推断，基于一手字段表）

- `order_remark` 会原样出现在 `XtOrder`、`XtTrade`、`XtOrderResponse`、`XtOrderError` 四个对象里（一手），所以可以用它存本地的 client_order_id（≤24 字节 ASCII，例如 `q{yyyymmdd}{seq:04d}` 共 13 字节）。
- `strategy_name` 同样出现在 XtOrder/XtTrade/XtOrderResponse/XtOrderError，可用来过滤"本系统发出的委托"。
- 重启对账流程（推断）：`query_stock_orders(acc)` → 按 `strategy_name == 本系统` 过滤 → 用 `order_remark` 匹配本地未终态订单 → 用 `order_status` 更新；再 `query_stock_trades(acc)` 按 `order_id` 归集成交。只覆盖当日。
- 官方示例 [EX] 里就是把 stock code 塞进 `order_remark`，说明这个字段官方也当"用户自定义标签"用。
- 风险：[FAQ] 说超长会被截断而不是报错，所以截断后的值可能撞车；本地先校验长度。

### 5.4 2026 年市场/监管现实（**对本项目是否要做 xtquant 适配器有直接影响**）

- **miniQMT 对个人的通道正在收口。** miniqmt.com 首页声明（二手，第三方站，但措辞具体）："接券商A通知，2026年7月6日起，miniqmt已经全面停止申请，已经申请的用户存量暂且可用，后期也会逐步停止服务，miniqmt用户请将策略代码调整到QMT或者其他平台使用。" https://www.miniqmt.com/
- 财联社 2026-09-02 调研（二手，主流财经媒体）："第一阶段为存量合规清理阶段，2026年年底前完成。券商需全面清退不符合要求的存量接入账户，明确**一般法人与自然人均不得接入**"；"业内人士预计，全部整改工作有望于2028年前完成"。 https://m.cls.cn/detail/2472292
- 知乎问题 2026-09-12（二手）："近日多家券商收紧个人客户程序化交易接入，旨在进一步落实今年8月28日两协会发布的《证券公司交易信息系统接入管理规范（试行）》"。 https://www.zhihu.com/question/2082404798880378901
- 雪球 2026-07-01、知乎 2026-09-02、搜狐 2026-07-16 多篇（二手，质量低）都在讲"miniQMT 停用，把策略塞回大 QMT 内置 Python"。
- CSDN 2026-11-10 的"MiniQMT暂停后如何迁移"一文没有给出任何具体券商或公告，是泛泛之谈（二手，低质量）。
- **结论**：xtquant 适配器可以写（接口事实清楚、稳定、有 pip 包），但按 2026 年底的存量清理节奏，个人账户通过 miniQMT 外接的通道大概率在 2026-12-31 前被关闭；适配器的实际可用性取决于平安是否还给个人开 miniQMT（见 §7.2）。设计上把 xtquant 当"其中一种后端"，不要当唯一后端；并把"终端内执行"（§6）列为同等优先级。

## 6 QMT 内置 Python（大 QMT「模型交易」）与 PTrade

### 6.1 大 QMT 内置 Python（一手：迅投知识库 innerApi）

- [IN-T] https://dict.thinktrader.net/innerApi/trading_function.html ；[IN-E] https://dict.thinktrader.net/innerApi/enum_constants.html ；[IN-C] https://dict.thinktrader.net/innerApi/callback_function.html ；[IN-U] https://dict.thinktrader.net/innerApi/user_attention.html

**下单** `passorder(opType, orderType, accountid, orderCode, prType, price, volume, strategyName, quickTrade, userOrderId, ContextInfo)`，返回：**无**。

| 参数 | 取值（只列本项目用得到的） |
|---|---|
| opType | 23 = "股票/ETF/可转债买入"；24 = "股票/ETF/可转债卖出"（60/61 是 ETF 申购/赎回，不要用） |
| orderType | 1101 = "单股、单账号、普通、股/手方式下单"；1102 = 按金额（元）（只支持股票） |
| accountid | str 资金账号 |
| orderCode | `'510300.SH'` 这种"代码.市场" |
| prType | 5 最新价；11 指定价；14 对手价；6–10 买1–买5；0–4 卖5–卖1；12 涨跌停价；42–48 沪深市价（含义与 xtconstant 同号，文档注"不支持模拟交易中使用"） |
| price | prType=11 时有效；其它时也必须填一个数（"可为 -1，0，2，100 等任意数字"） |
| volume | orderType 末位为 1 时单位："股票: 股，……基金：份" |
| strategyName | str。"只对同账号本地客户端有效" |
| quickTrade | 0 = 下一根 K 线首个 tick 才触发；1 = 在最新 bar（`is_last_bar()` 为 True）上调用即触发；2 = 不判断 bar 状态立即触发，"历史 bar 上也能触发下单，请谨慎使用" |
| userOrderId | str 投资备注，"对应 order 委托对象和 deal 成交对象中的 m_strRemark 属性"；传它时 strategyName 和 quickTrade 也必须填 |

- 示例（文档原样）：`passorder(23, 1101, account, "000001.SZ", 11, 7, 100, "示例", 1, "投资备注", ContextInfo)`。
- "编译器界面里执行的下单函数不会产生实际委托"——必须在「策略交易」界面以实盘模式运行。
- `order_target_percent` / `order_shares` 等便捷函数在文档里归在"其他交易函数（**仅回测可用**）"，实盘桥接脚本不能用。

**撤单** `cancel(orderId, accountId, accountType, ContextInfo)` → bool（"是否发出了取消委托信号"）。orderId 是 str 委托号 = `m_strOrderSysID`；accountType 用 `'STOCK'`。

**查询** `get_trade_detail_data(accountID, strAccountType, strDatatype[, strategyName])` → list。strDatatype：`'ACCOUNT'` / `'POSITION'` / `'ORDER'` / `'DEAL'` / `'TASK'` / `'POSITION_STATISTICS'`。传 strategyName 时只返回该策略的委托/成交子集。
- 委托对象常用字段（文档示例+主推样例）：`m_strInstrumentID`(不带后缀的代码) `m_strExchangeID`('SH'/'SZ') `m_nVolumeTotalOriginal`(委托量) `m_nVolumeTraded`(已成量) `m_dTradedPrice`(成交均价) `m_dTradeAmount` `m_dLimitPrice` `m_nOrderStatus`(同 48–57 那套，[IN-E] 的 enum_EEntrustStatus 从 49 起列) `m_strOrderSysID` `m_strRemark` `m_nOffsetFlag`(48 买/49 卖) `m_strInsertDate` `m_strInsertTime`('091259' 字符串) `m_strErrorMsg` `m_strCancelInfo`。
- 成交对象：`m_strInstrumentID` `m_strExchangeID` `m_dPrice` `m_nVolume` `m_dTradeAmount` **`m_dComssion`**（手续费，文档拼写就是少一个 m）`m_strTradeID` `m_strOrderSysID` `m_strTradeDate` `m_strTradeTime` `m_strRemark` `m_nOffsetFlag`。
- 持仓对象：`m_strInstrumentID` `m_strExchangeID` `m_nVolume` `m_nCanUseVolume` `m_dOpenPrice` `m_dInstrumentValue`/`m_dMarketValue` `m_dPositionCost` `m_nYesterdayVolume` `m_nOnRoadVolume` `m_nFrozenVolume`。
- 账号对象：`m_dBalance`(总资产) `m_dAvailable`(可用) `m_dInstrumentValue`(总市值) `m_dFrozenCash` `m_dFetchBalance` `m_dCommission`。
- 辅助：`get_last_order_id(accountID, 'stock', 'order'[, strategyName])` → str，找不到返回 `'-1'`；文档警告"下单后需要一段不确定的时间才能查询到此次委托的委托号，而且如果委托废单，则只能查询到上次成功下单的委托号"。`get_value_by_order_id(orderId, accountID, 'stock', 'order'|'deal')` → 对象。`get_history_trade_detail_data(accountID, type, datatype, 'YYYYMMDD', 'YYYYMMDD')` 可查历史（xtquant 没有）。

**主推回调**（全局函数，按名调用；前提是 init 里 `ContextInfo.set_account(账号)`）：`account_callback(ContextInfo, accountInfo)`、`order_callback(ContextInfo, orderInfo)`、`deal_callback(ContextInfo, dealInfo)`、`position_callback(ContextInfo, positionInfo)`、`orderError_callback(ContextInfo, orderArgs, errMsg)`、`task_callback`。

**运行约束**（[IN-U]）：文件头 `#coding:gbk`；"QMT中，python无法使用多线程和多进程，而且所有策略都在同一线程中执行"；`ContextInfo` 里存的变量会回滚，用模块级全局对象存状态；驱动方式三选一：`handlebar`（逐 K 线/每个 tick）、`ContextInfo.run_time(funcName, period, startTime)`（定时）、`subscribe_quote` 回调。

**桥接脚本要点（推断）**：在 `init` 里 `set_account` 并用 `run_time` 定时器轮询本项目导出的清单文件（CSV/JSON，含 client_order_id）；每行调 `passorder(23|24, 1101, acc, code, 11, price, vol, 'quant', 2, client_order_id, ContextInfo)`；用 `deal_callback` 或收盘后 `get_trade_detail_data(acc,'stock','deal','quant')` 把成交写回文件，`m_strRemark` 对上 client_order_id。passorder 无返回值，所以幂等只能靠 `m_strRemark`。
- **合规提醒**：第三十二条把"文件交互"定义为"证券公司交易客户端自动读取客户在电子文件等载体中记录的交易指令、解析并转成委托指令的接入方式"，且只允许机构客户（见 C_rules_facts.md G 节）。终端内策略脚本读取外部清单文件再下单，很可能落入这个定义；是否落入由券商认定（迅投社区同样的提问没有得到官方答复，见 7.2）。终端内自己算信号再下单与"读外部文件下单"不是一回事，后者风险更高。未向券商书面确认前不要实盘使用。

### 6.2 PTrade（恒生）（**二手**：ptradeapi.com 是第三方站点，自称 Ptrade API 接口文档；本次没有找到可公开访问的恒生或券商官方文档页）

- [PT] http://ptradeapi.com/ 。该站提示："部分券商（国金）Ptrade内置python版本更新到3.11，而大部分券商停留在3.5……具体数据以你券商Ptrade为准"。
- 代码后缀与 QMT **不同**：上证 `.SS`、深证 `.SZ`（如 `'600570.SS'`）；而 `get_trades`、Order 对象里的 symbol 是四位尾缀 `.XSHG` / `.XSHE`。桥接时要做三套后缀转换。
- 策略骨架：`initialize(context)`、`before_trading_start(context, data)`、`handle_data(context, data)`、`after_trading_end(context, data)`；定时用 `run_daily(context, func, time='9:31')`（"只能在初始化阶段initialize函数中调用"；交易环境支持盘前时间如 `time='09:15'`）、`run_interval`。日线频率下 handle_data 的"交易运行时间为尾盘固定时间(允许券商可配)，默认为14:50分"——**要在开盘执行必须用 run_daily 或分钟频率**。

| 功能 | 函数 | 关键点 |
|---|---|---|
| 下单 | `order(security, amount, limit_price=None)` | amount 正买负卖；返回 Order 的 id（str）或 None；不传 limit_price 时"默认用行情快照数据最新价报单"；"交易场景接口不做amount校验，直接报柜台" |
| 市价 | `order_market(security, amount, market_type, limit_price=None)` | 仅交易模块；上证支持 0/1/2/4 且 limit_price（保护限价）必传；深证支持 0/2/3/4/5；返回 None；"不支持可转债" |
| 目标仓位 | `order_target(security, amount, limit_price=None)` / `order_value` / `order_target_value` | 回测、交易均可用（与 QMT 不同） |
| 撤单 | `cancel_order(order_param)`；`cancel_order_ex` | 参数为 Order 对象或 order_id；返回 None。非本策略委托用 cancel_order_ex |
| 查委托 | `get_order(order_id)` → list[Order]；`get_orders(security=None)`（策略内全部）；`get_open_orders(security=None)`（未完成）；`get_all_orders(security=None)`（账户当日全部，含手工单，返回 list[dict]，状态"大概需要6s以上的时间更新"） | |
| 查成交 | `get_trades()` | 策略内当日成交；dict{订单编号: [[成交编号, 委托编号, 标的代码, 买卖类型, 成交数量, 成交价格, 成交金额, 成交时间], ...]}；"同一分钟内多次调用返回当前分钟首次查询的缓存数据"；**没有佣金字段** |
| 查持仓 | `get_position(security)` → Position；`get_positions(list)` | Position：`sid` `amount` `enable_amount` `last_sale_price` `cost_basis` `today_amount`(仅回测) |
| 查资金 | `context.portfolio` | `cash`(可用，不含冻结) `portfolio_value` `positions_value` `positions`(dict) `capital_used` `pnl` `returns` |
| 委托主推 | `on_order_response(context, order_list)` | 仅交易模块；dict 含 `entrust_no` `error_info` `order_time` `stock_code` `amount` `price` `business_amount` `status` `order_id` `entrust_type` `entrust_prop` |

- Order 对象：`id` `dt` `limit` `symbol` `amount` `created` `filled` `entrust_no` `priceGear` `status`。
- status 是**字符串**：'0' 未报 '1' 待报 '2' 已报 '3' 已报待撤 '4' 部成待撤 '5' 部撤 '6' 已撤 '7' 部成 '8' 已成 '9' 废单 '+' 已受理 '-' 已确认 'C' 正报 'V' 已确认。与 QMT 的 48–57 一一对应（'0'=48 … '9'=57，即 QMT 的值就是这些字符的 ASCII 码），所以状态机可以共用一张映射表。终态：'5' '6' '8' '9'。
- PTrade 没有 order_remark 之类的自定义备注字段（该文档的 order 签名里没有）——幂等只能靠本地保存 `order()` 返回的 id，或靠（代码、方向、数量、价格、时间）匹配。未在一手来源核实。
- PTrade 策略运行在券商云端，本地文件读写受限；"把同一套清单在终端内执行"需要把清单内容贴进策略代码或用券商允许的研究目录文件。具体可用路径**未核实**。

## 7 easytrader 与其他

### 7.1 easytrader（一手：GitHub API 与 PyPI JSON，2026-11-22 读取）

- 仓库 https://github.com/shidenggui/easytrader 未归档，但**默认分支已改为 `rm`，该分支只有一个 README.md，全文是 "Removed according to regulations."**，提交信息 "Add removal notice"，时间 2026-10-16。也就是作者在《接入管理规范》生效后主动把项目下架了。
- 旧代码仍在 `master` 分支，最后一次提交 2026-02-28（文档类），最后一次功能性提交 2026-01-15（修 miniqmt follower 参数）。PyPI 最新版 0.23.7，上传于 2025-04-16，此后没有新版本。
- 结论：**不再维护，且作者以"按规定移除"为由下架**。不建议纳入方案。它的原理是用 pywinauto 操作同花顺/券商客户端窗口，属于绕开券商接入管理的界面自动化，财联社报道里"核心防范变相接入等各类规避监管的情形"正是指这一类（二手，我的归类）。
- 对平安证券是否可用：**未核实**。master 分支里的客户端适配列表本次没有逐个打开；没有找到任何 2025–2026 年在平安证券客户端上跑通的报告。

### 7.2 平安证券对个人开通 QMT / PTrade / miniQMT（2026）

- **查不到平安证券面向个人的任何公开说明。** 官网机构经纪页仍只介绍面向"私募基金管理人等专业投资者客户"的 PAQuant+ 平台（一手，与 C_rules_facts.md E 节一致，无变化）。 https://pacdn-download.stock.pingan.com/static/webinfo/agencybrokerage/agencybrokerage.html
- 限定 pingan.com 域名搜索"程序化交易 / 接入 / QMT / 2026"没有任何公告命中；平安期货有"无限易程序化版"下载页，但那是期货公司，与证券账户无关。
- 行业层面的新变化见 5.4：2026-07 起有券商停止 miniQMT 新申请；2026-08-28 新规后多家券商收紧个人程序化接入；财联社称存量清理 2026 年底前完成、自然人不得接入。**这些都没有点名平安证券**，平安的执行口径只能向客户经理书面确认。
- 迅投社区 2026-09-03 有用户就"QMT 读取本地 JSON 文件下单是否触发第三十二条"提问，唯一回复（2026-09-04，普通用户）是"具体看券商的政策通知吧"，迅投官方未表态（一手读到帖子，内容本身是二手意见）。 https://www.xuntou.net/forum.php?mod=viewthread&tid=6838
- 2026-08-21 / 09-02 的知乎开户指南仍在宣传"10 万起步、全程线上"，与同期监管收紧的报道矛盾，属于开户引流文，不可信（二手）。

## 8 未核实清单（写代码时必须留开关或在真终端验证）

| # | 事项 | 现状 | 代码上的处理建议 |
|---|---|---|---|
| 1 | 平安证券是否还给个人开 miniQMT / 大 QMT / PTrade | 查不到 | 适配器默认关闭；配置里显式开启 |
| 2 | 集合竞价 9:15–9:25 能否经 xtquant 报单；9:20 后撤单的返回 | 文档无 | 本地做时段闸门，不依赖柜台拒单 |
| 3 | 非交易时间 `order_stock` 的行为（-1？48 未报？隔夜保留？） | 文档无 | 非交易时段本地直接拒绝 |
| 4 | `order_time` / `traded_time` 的格式（时间戳秒？HHMMSS？） | 文档只写 int | 解析函数做成可替换，先按 epoch 秒与 HHMMSS 两种都识别并记日志 |
| 5 | `XtTrade.commission` 的口径（是否含规费、是否实时、是否可能为 0） | 文档只写"手续费" | 记录原值；费用以本地费率模型为准，对账时比较差异 |
| 6 | `traded_amount` 是否含费用 | 文档无 | 用 `traded_price * traded_volume` 交叉校验 |
| 7 | ETF 能否用 42–48 市价类型；`LATEST_PRICE` 的真实语义（客户端取最新价报限价，还是别的） | 常量注释只写"[股票]" | 默认只用 `FIX_PRICE`，市价类型放配置白名单 |
| 8 | `order_remark` 超过 24 字节时的行为（截断/拒单）；`strategy_name` 长度上限 | FAQ 说截断；strategy_name 无记载 | 本地限制 remark ≤24 ASCII、strategy_name ≤16 ASCII |
| 9 | 回调时序：`on_stock_order` 与 `on_stock_trade` 谁先到；同一状态是否重复推送 | 文档无时序图 | 状态机按"幂等 + 只前进"设计；成交按 `traded_id` 去重 |
| 10 | `query_stock_orders` 返回 None 时是"空"还是"失败" | 文档明说分不开 | 连续 N 次 None 且账号状态非 OK 才判失败；配合 `query_account_status` |
| 11 | `cancelable_only=True` 包含哪些状态 | 文档无 | 不用它；自己按状态过滤 |
| 12 | `set_timeout()` 的单位与含义；同步 `order_stock` 在终端无响应时会不会永久阻塞 | 源码有方法无文档 | 下单一律用 `order_stock_async` + 本地超时 |
| 13 | 断线后未完成委托的推送是否补发 | 文档无 | 重连后一律全量 `query_stock_orders` + `query_stock_trades` 对账 |
| 14 | PyPI 250807.1.2 wheel 内的源码是否与本次读到的镜像完全一致 | inspector.pypi.io 被 JS 校验挡住，未能直接读 wheel | 装到隔离环境后先 `diff` 关键文件再联调 |
| 15 | xtquant 只用 xttrader 时的第三方依赖 | PyPI 未列 | 放进可选依赖组（extras），不进主依赖 |
| 16 | PTrade 官方文档（恒生/券商版）与 ptradeapi.com 镜像是否一致；PTrade 有无自定义备注字段；云端能否读本地清单文件 | 只读到第三方镜像 | PTrade 只出"脚本模板 + 说明"，不写成适配器 |
| 17 | 大 QMT 里 `passorder` 的 `userOrderId`（m_strRemark）有无长度限制 | FAQ 称"大qmt 没有长度限制" | 仍按 24 字节生成，两端通用 |
| 18 | 深交所《程序化交易管理实施细则》原文；《接入管理规范》9 个附件 | 沿用 C 组结论，本次未读 | — |
