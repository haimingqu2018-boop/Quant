# 第 7 轮 · QMT 真机实测清单

对应 `docs/升级计划_第7轮规格.md` 完成标准第 5 条：覆盖 `review/U1_broker_api_facts.md` §8
列的 18 项未核实事项，每项给出「怎么测 / 看什么字段 / 如何反馈回来」。

**为什么需要这份清单**：开发这台机器上没有 QMT 终端、也没有装 xtquant，
`src/quant/live/qmt.py` 只对着 `tests/fake_xtquant.py` 跑过契约测试
（契约 63 条 + 第二次返工 46 条 + 时段闸门 52 条，共 161 条全绿）。
fake 是按 `U1_broker_api_facts.md` 的一手记录写的，不是柜台——
凡是"只有真柜台才知道答案"的点，代码里都写了 `# UNVERIFIED:` 注释，
本清单就是那些注释的兑现方式。**这份清单本身也从未在真机执行过**，
所以它的正确性要靠你跑完之后回填的 JSON 来确认——测出来跟清单预期不一致，是清单错，不是柜台错。

---

## 0 使用说明

### 0.1 在哪台机器上测、要装什么

1. 装有 **MiniQMT / 迅投 QMT 客户端**并能登录成功的 Windows x64 机器（xtquant 的 wheel
   只带 Windows 二进制，其他系统装得上也跑不通，见 U1 §5）。
2. 客户端里勾选「极简模式」，记下 `userdata_mini` 目录的完整路径。
3. Python 3.12（本项目要求 `>=3.12,<3.13`；U1 §5 说官方三处版本说法不一致，3.11/3.12 最稳）。
4. `pip install xtquant`（第 15 项就是测这件事的依赖情况）。
5. 把项目代码放到这台机器上（脚本只依赖标准库 + xtquant，不装 pandas 也能跑探测脚本）。

### 0.2 安全顺序：先只读，再最小真单

必须按这个顺序，任何一步不达标就不要往下走：

1. **只读探测**：`quant qmt-probe --account <资金账号>`（`src/quant/ops/commands_live.py`）。
   它只走 connect/subscribe + 三查，代码里 `read_only=True`，`submit`/`cancel` 会被
   `ReadOnlyMode` 拒掉。要初始化 trader 仍需环境变量 `QMT_CONFIRM` 与
   `config/execution.toml` 的 `confirm_phrase` 逐字相等（只读也不例外，这是代码层统一的门）。
2. **原始字段探测**（默认同样不下单）：

   ```bat
   python scripts/qmt_field_probe.py --account 资金账号 --path "D:/.../userdata_mini" ^
       --out probe_read.json --wait 20
   ```

3. **真单探测**（会真报单！）：先决条件三条同时满足才允许——
   ① 券商书面确认个人可以用 miniQMT（第 1 项）；② 本清单第 2、3 项的时段结论已经回填；
   ③ 盘中有人值守。然后：

   ```bat
   set QMT_PROBE_ALLOW_ORDER=I_ACCEPT_REAL_MONEY
   python scripts/qmt_field_probe.py --account ... --path ... --out probe_order.json ^
       --place-order 510300.SH 3.001 100 --cancel-after 5 --wait 30
   ```

   第一笔用**深价的买单**（价格挂远低于现价，例如上面 3.001 相对市价差一大截）+ 1 手，
   目的是让它挂在场上不成交，从而能测撤单；不要拿接近对手价的限价开头。
4. 探测结束：确认 `quant order-status` 和本地 ledger 里没有遗留未决单，把客户端退出。

### 0.3 判定用词（只允许这三种）

- **符合**：真机行为与 U1 记录/本清单预期一致 → 代码保持不动，把证据文件名写进回填表。
- **不符**：行为与文档不一致 → 按该项「不符时怎么办」改代码或改配置，并在
  `review/U1_broker_api_facts.md` 对应小节追加一条实测记录（带日期和 xtquant 版本）。
- **做不到**：条件不具备（例如拿不到非交易时段的柜台、券商不给开权限）→ 不许留空，
  写清为什么做不到、以及替代保护措施。

### 0.4 怎么反馈回来

1. 把 `probe_read.json` / `probe_order.json` **整个文件**发回来（不要只发截图、不要只发结论）：
   字段名和原值本身就是要核对的东西，脚本 `dump_object()` 把 `dir()` 全量属性都记下了。
2. 把第 3 节回填表里对应行的「结论 / 证据文件 / 下一步」填上。
3. 每项补一句话判定：**符合 / 不符（现象）/ 做不到（原因）**。
4. 顺带记录 `xtquant` 的实际版本（JSON 的 `meta.xtquant_version`）和 `meta.python`。

---

## 1 U1 §8 的 18 项逐项

### 1. 平安证券是否还给个人开 miniQMT / 大 QMT / PTrade

- **代码现状**：适配器默认关闭。`mode=live` 需要四重门控同时成立
  （`config/execution.toml` 顶部注释列了全部条件；`_triple_gate` + `QMT_CONFIRM` + `[qmt]` 齐全）。
- **怎么测**：这一项不是接口测试，是**权限测试**。向客户经理要书面答复（邮件或工单截图），
  问三句：① 个人能否开通 miniQMT/xtquant 权限；② 需要什么资产门槛；
  ③ 终端内策略读取本地清单文件再下单是否被认定为「接入」（U1 §6.1 合规提醒、第三十二条）。
  拿到权限后再跑一次只读探测（0.2 节第 1 步）。
- **看什么字段**：`probe_read.json` 的 `records[tag=connect].return_value`（期望 0）
  与 `records[tag=subscribe].return_value`（期望 0）；`summary` 里是否出现
  "connect 返回 …（期望 0）"。
- **不符时怎么办**：拿不到个人权限 → 整条 live 路线停在「人工执行清单」形态（现状即如此），
  把第 2～13 项标为「做不到」，不要尝试 easytrader 那类窗口自动化（U1 §7.1：作者已按规定下架）。

### 2. 集合竞价 9:15–9:25 能否经 xtquant 报单；9:20 之后撤单的返回

- **代码现状（重要）**：**本地时段闸门已经实现**（`src/quant/live/window.py`，第二次返工补上评审的
  P1-6）：`QmtChannel.submit` 只在北京时间 9:15–9:25:59 / 9:30–11:30 / 13:00–14:57 放行，
  `cancel` 只在 9:10–11:30 / 13:00–15:05 放行；午休两边都拒；非交易日与"日历查不到"也拒；
  机器时钟不是北京时间直接拒。命令行 `auto-run` 在报单之前还会先用同一个函数预检一次。
  **所以这一项实测要验的不再是"要不要加闸门"，而是"闸门画的那几条边界对不对"**——
  尤其 9:20–9:25 这段柜台到底收不收撤单（当前 `CANCEL_WINDOWS` 覆盖着它，可能过宽）。
- **怎么测**：交易日 9:18 前后各跑一次

  ```bat
  python scripts/qmt_field_probe.py ... --out probe_auction.json --place-order 510300.SH 3.001 100
  ```

  9:21 再跑一次带 `--cancel-after 2` 的，专门看 9:20 之后撤单（不可撤时段）的返回。
  这两次都要**临时绕开本地闸门**才能测到柜台本身的行为：用 `qmt_field_probe.py`
  （它直接调 trader，不经过 `QmtChannel.submit`），不要为了测试去改窗口表。
- **看什么字段**：`records[tag=order_stock].return_value`（是 order_id 还是 -1）、
  `records[tag=callback:on_stock_order].payload.order_status` 序列
  （未报 48 / 待报 49 / 已报 50 / 废单 57）、`payload.status_msg` 原文、
  `records[tag=cancel_order_stock].return_value`（rc）。
- **不符/结论怎么用**：
  - 若 9:15–9:25 柜台自己就返回 -1 / 废单：把 `SUBMIT_WINDOWS` 的竞价段删掉，交给柜台拒；
  - 若 9:20–9:25 撤单收得到但不生效（rc=0 却撤不掉）：把 `CANCEL_WINDOWS` 左边界推到 9:25:59 之后，
    并在 R9 演练里加一条"撤单回执 0 但状态不动"的用例；
  - 两种情况都不允许把闸门改成配置开关。

### 3. 非交易时间 `order_stock` 的行为（-1？48 未报？隔夜保留？）

- **代码现状**：本地闸门已实现（见第 2 项），午休、14:57 之后、盘后、非交易日在
  `QmtChannel.submit` 这一层就被拒，柜台根本收不到指令。因此这一项测的是
  **"如果绕开闸门硬发，柜台会怎么做"**——用来决定闸门边界要不要放宽、隔夜单要不要专门处理。
- **怎么测**：交易日 11:35（午休）和 15:30（盘后）各跑一次 0.2 节第 3 步的下单命令
  （走 `qmt_field_probe.py`，它不经过本地闸门）；次日 9:15 再跑一次
  `--out probe_nextday.json`（不带 `--place-order`）看昨天的单去哪了。
- **看什么字段**：`records[tag=order_stock].return_value` 与耗时
  `elapsed_sec`；`records[tag=query_stock_orders:after_submit]` 里是否出现该委托、
  其 `order_status` 与 `order_remark`；次日全量查询里同一 remark 是否还在、状态变没变。
- **不符时怎么办**：只要出现「非交易时间竟然受理并保留到次日」，闸门保持不动，
  另在 R8 的调度里加"次日 9:15 前主动撤掉隔夜未决单"，并把这条列入 R9 故障演练用例；
  若柜台直接 -1，则在 `window.py` 的注释里记下"柜台也会拒，闸门是双保险"。

### 4. `order_time` / `traded_time` 的格式（epoch 秒？HHMMSS？）

- **代码现状**：`query()` 不解析这两个字段，只把 `order_time` 原样塞进
  `OrderStatus` 之外的 `reason`；成交推送里 `TradeMessage.timestamp` 直接用
  `str(getattr(trade, "traded_time", ""))`（`qmt.py:_enqueue_trade`）。所以格式错了不会崩，
  但时间戳会不可读，日志与对账会失去可比性。
- **怎么测**：任意一笔有成交的真单（0.2 节第 3 步）即可，JSON 里都有。
- **看什么字段**：`records[tag=callback:on_stock_order].payload.order_time`、
  `records[tag=callback:on_stock_trade].payload.traded_time` 的**类型和量级**：
  epoch 秒约 1.7e9、epoch 毫秒约 1.7e12、HHMMSS 约 9.3e5、YYYYMMDDHHMMSS 约 2e13。
- **不符时怎么办**：按实测格式在 `qmt.py` 里加一个可替换的解析函数（U1 §8 原话就是
  "解析函数做成可替换，先按 epoch 秒与 HHMMSS 两种都识别并记日志"）。

### 5. `XtTrade.commission` 的口径（是否含规费、是否实时、是否可能为 0）

- **代码现状**：适配器**不读** commission；费用一律以本地费率模型（`config` 里的 FeeSchedule）为准。
- **怎么测**：真单成交后比较三处：成交推送里的 `commission`、
  `query_stock_trades` 同一 `trade_id` 的 `commission`、本地模型算出的费用
  （`quant` 的费用模型按成交金额 × 费率，ETF 佣金与规费口径见 `docs/撮合规则.md`）。
- **看什么字段**：`records[tag=callback:on_stock_trade].payload` 全量属性里的
  `commission`、`trade_amount`、`traded_volume`、`traded_price`；以及查询侧同名字段。
  特别记录「刚成交时是否为 0、收盘后是否补上」——要分两个时刻各查一次。
- **不符时怎么办**：若收盘后才补且非 0，对账逻辑（R8）应改成"以收盘后的查询值为准，
  盘中显示为待补"；若恒为 0，就永久保留本地费率模型，别指望通道给费用。

### 6. `traded_amount` 是否含费用

- **怎么测**：同一笔成交做交叉校验：`traded_amount` 与 `traded_price × traded_volume` 的差。
- **看什么字段**：上面两个原值 + `commission`。差值为 0 → 不含费用；差值恰等于 commission → 含费用。
- **不符时怎么办**：把结论写进 `docs/撮合规则.md` 的费用核对一节，并决定对账用哪个字段。

### 7. ETF 能否用 42–48 的市价类型；`LATEST_PRICE` 的真实语义

- **代码现状**：**只用 `FIX_PRICE`(11)**，市价类型完全没开（`qmt.py` 顶部常量注释 + submit 写死）。
  U1 §8 的处理建议（"市价类型放配置白名单"）只做到"不开"这一半。
- **怎么测**：分别用

  ```bat
  python scripts/qmt_field_probe.py ... --place-order 510300.SH 0 100 --market-price-type MARKET_BEST_FIVE
  python scripts/qmt_field_probe.py ... --place-order 510300.SH 0 100 --market-price-type LATEST_PRICE
  ```

  （常量名以 `probe_read.json` 的 `records[tag=xtconstant].__all_market_names__` 里实际有的为准。）
- **看什么字段**：`records[tag=order_stock].return_value`、回读委托的 `order_status`
  （废单 57 就说明不支持）、`status_msg` 原文；成交后 `traded_price` 与当时对手价的关系，
  用来判断 `LATEST_PRICE` 到底是"按最新价报限价"还是真的市价撮合。
- **不符时怎么办**：ETF 不支持市价 → 保持只用 FIX_PRICE，把这条从"待实测"改成"已确认可用"，
  并在 R8 的量价约束里按限价单设计；支持但语义诡异 → 继续禁用，写清为什么。

### 8. `order_remark` 超 24 字节的行为（截断还是拒单）；`strategy_name` 长度上限

- **代码现状**：本地强制 `remark = 前缀(≤1 ASCII) + sha1(cid)[:23]`，恒定 24 ASCII 字节
  （`make_remark` 里有断言，前缀超过 1 字符或含非 ASCII 直接抛 `QmtConfigError`）。
  `strategy_name` 默认 `"quant"`，本地没有长度上限校验。
- **怎么测**：故意绕过本地限制，直接给柜台长串和中文：

  ```bat
  python scripts/qmt_field_probe.py ... --place-order 510300.SH 3.001 100 ^
      --remark "Q123456789012345678901234567890" --strategy-name "quant_strategy_name_too_long"
  ```

- **看什么字段**：回读的 `order_remark` 是否被截断（截到 24？）、`strategy_name` 是否被截，
  以及 `order_status` 是否变 57、`status_msg` 怎么说。**这条决定幂等能不能靠 remark**：
  如果柜台把 24 字节之后的内容截掉，而我们的 remark 恰好 24 字节，就不受影响——
  但必须实测确认"24 以内不截"。
- **不符时怎么办**：若 24 字节仍被截或中文被吞，改成更短的 key（例如 `Q` + sha256[:11]）
  并同步改 `make_remark` 与反查逻辑，测试用例一起改。

### 9. 回调时序：`on_stock_order` 与 `on_stock_trade` 谁先到；同一状态是否重复推送

- **代码现状**：两个推送都只入队（`_enqueue_status` / `_enqueue_trade`），
  状态机按"只前进 + 幂等"设计（`order.py:transition`），成交按消息顺序处理。
  **没有按 `traded_id` 去重**——U1 §8 建议的这条还没实现，实测就是要决定要不要加。
- **怎么测**：真单跑完后看 JSON 的推送序列；再用 `--probe-callback-query`（显式加）
  另跑一次，验证"回调里做同步查询会不会卡死"。
- **看什么字段**：`records` 里 `callback:on_stock_order` 与 `callback:on_stock_trade`
  的先后与 `mono` 差值；同一 `order_status` 出现次数（`seq` 计数）；
  `callback-inside-sync-query` 的 `elapsed_sec` / `raised`（卡死时进程需要 Ctrl+C，
  这本身就是结论，记下来）。
- **不符时怎么办**：出现同一成交重复推送 → 在 `_enqueue_trade` 按 `traded_id` 去重；
  回调里同步查询确实卡死 → 硬约束保持"回调只入队"，并在代码里加显式断言防回归。

### 10. `query_stock_orders` 返回 None 是"空"还是"失败"

- **代码现状**：None 一律映射成 `OrderStatus(status="unknown")`，不猜（`query()`）。
- **怎么测**：三种情形各查一次——① 当日确实没委托（新开的空账户）；② 当日有委托；
  ③ 客户端退出/未登录该资金账号。每种都记录返回值与耗时。
- **看什么字段**：`records[tag=query_stock_orders]` 的 `return_value.__type__`
  （NoneType / list）、`__len__`、`elapsed_sec`。
- **不符时怎么办**：若「空」也返回 None，那 None 就没法区分失败，必须配合
  `query_account_info` / `query_account_status` 的存在性与返回值做二级判断（脚本已经查了这两个，
  看 `records` 里 `has:query_account_info`），并把连续 N 次 None 才判失败的规则写进 R9 演练。

### 11. `cancelable_only=True` 包含哪些状态

- **代码现状**：不使用它（U1 §8 的建议采纳了：自己按状态过滤）。
- **怎么测**：`probe_read.json` / `probe_order.json` 里自动多跑了一次
  `query_stock_orders(cancelable_only=True)`，并额外记录 `cancelable_only_statuses`。
- **看什么字段**：`records[tag=cancelable_only_statuses].statuses` 列表；与同一时刻全量查询的
  状态分布对比。
- **不符时怎么办**：若它把已终态也算进去，继续保持不用；若恰好等于我们想要的可撤集合，
  可以在 R8 的收盘撤单里用上，省一次本地过滤。

### 12. `set_timeout()` 的单位与含义；同步 `order_stock` 在终端无响应时会不会永久阻塞

- **代码现状**：用**同步** `order_stock`（规格 §接口就是这么定的），本地没有超时；
  U1 §8 的建议是改用 `order_stock_async` + 本地超时。**这一项是本轮最需要实测结论的点**：
  阻塞成立就要改接口。
- **怎么测**：
  1. 正常情况：`--call-timeout 5` 跑一次，看 `order_stock` 的 `elapsed_sec`；
  2. 异常情况：把 QMT 客户端进程杀掉/断网，再用 `--call-timeout 5` 跑一次。
  3. 对照组：`--also-async` 再走一遍 async 路径，看返回与推送到达时间。
- **看什么字段**：`records[tag=order_stock].blocked_over_timeout`（true 就是会阻塞）、
  `elapsed_sec`；`records[tag=order_stock_async]` 与
  `records[tag=callback:on_order_stock_async_response]`。
- **不符时怎么办**：确会永久阻塞 → 把 `submit()` 改成 `order_stock_async` + 本地超时，
  ack 状态改为"提交中"，成交靠推送与查询补齐；这条改动量不小，作为 R9 的前置项单独立项。

### 13. 断线后未完成委托的推送是否补发

- **代码现状**：不自动重连；重连后**没有**"全量对账"动作（`heartbeat` 只读旗标，
  `_sync_flag()` 只做与运算）。U1 §8 建议的"重连后一律全量 query + trades 对账"
  目前只在 `reconcile`（收盘）里间接做到，盘中重连后不做。
- **怎么测**：挂一笔单 → `--wait 0` 让脚本立刻 stop（或直接关客户端）→
  隔 10 秒重跑一次只读探测（同 session_id 会撞 3 秒间隔吗？也顺便验证第 12 项的另一半：
  本地 `check_connect_interval` 拦下时给出的提示是否够用）。
- **看什么字段**：新 JSON 的 `callback_counts`（有没有补发历史推送）、
  `records[tag=query_stock_orders]` 里那笔单的最新状态；`records[tag=connect].return_value`。
- **不符时怎么办**：不补发 → 在 R8 加"重连后立即全量对账"的流程；补发但顺序乱 →
  状态机的"只前进"守卫要加日志，并在 R9 演练里覆盖。

### 14. PyPI 250807.1.2 wheel 内的源码是否与本次读到的镜像一致

- **代码现状**：常量（48–57、23/24、11）写死在 `qmt.py`，值以官方文档 + 两个镜像为准。
  第 1 项实测时 `probe_read.json` 的 `records[tag=xtconstant]` 会顺带核对一遍。
- **怎么测**：

  ```bat
  python -m venv .venv_probe & .venv_probe\Scripts\pip download xtquant --no-deps -d wheels
  .venv_probe\Scripts\pip install xtquant
  ```

  装完 diff `site-packages/xtquant/xtconstant.py`、`xttrader.py`、`xttype.py`
  与 `review/U1_broker_api_facts.md` §8 第 14 项提到的两个镜像。
- **看什么字段**：`STOCK_BUY/STOCK_SELL/FIX_PRICE` 的数值、`ORDER_*` 状态码是否仍是 48–57、
  `XtQuantTrader` 与 `XtOrder`/`XtTrade` 的属性名是否与 fake 里列的一致、
  `xttype.py` 是否多出 `fetch_balance`/`secu_account` 一类字段。
- **不符时怎么办**：以真装的包为准改 `qmt.py` 常量与字段名，同时更新
  `review/U1_broker_api_facts.md`（注明"以 xtquant <版本> 实测为准"）。

### 15. xtquant 只用 xttrader 时的第三方依赖

- **代码现状**：`xtquant` 不在项目主依赖里（`pyproject.toml` 没有它），
  运行时 `QmtChannel._import_real_trader` 缺包就抛可读的 `QmtImportError`。
- **怎么测**：干净 venv 里只 `pip install xtquant`，然后
  `python -c "from xtquant.xttrader import XtQuantTrader; print('ok')"`。
- **看什么字段**：是否报 `ModuleNotFoundError`（缺哪个包）、`pip list` 的完整输出、
  有没有非 Windows 平台的报错。
- **不符时怎么办**：把实测到的依赖清单写进 `docs/操作手册.md` 的 live 环境一节，
  并考虑加进 `pyproject.toml` 的可选依赖组（extras），主依赖仍不加。

### 16. PTrade 官方文档、有无自定义备注字段、云端能否读本地清单文件

- **代码现状**：本轮**不做 PTrade 适配器**（规格与 U1 §8 一致：只出模板和说明）。
- **怎么测**：① 向券商索取恒生 PTrade 官方 API 文档 PDF，与 `ptradeapi.com` 镜像逐页比；
  ② 在 PTrade 交易模块里跑一段只打印 `Order` 对象全部属性的策略，看有没有 remark/备注类字段；
  ③ 在策略里尝试 `open()` 读研究目录文件，记录是否被允许。
- **看什么字段**：`Order` 属性列表（是否有备注）、`get_all_orders` 返回 dict 的键名、
  文件读写的报错信息。
- **不符时怎么办**：确认没有备注字段 → PTrade 路线的幂等只能靠本地保存 `order()` 返回 id +
  （代码、方向、数量、价格、时间）匹配，把这一条写进 U1 §6.2 的实测补充；
  云端读不到本地文件 → 大 QMT/PTrade 桥接方案（R8）改为「人工把清单贴进策略」并明确风险。

### 17. 大 QMT 里 `passorder` 的 `userOrderId`（`m_strRemark`）有无长度限制

- **代码现状**：仍按 24 字节生成 remark，两端通用（U1 §8 建议采纳）。
- **怎么测**：大 QMT 的策略交易界面里跑

  ```python
  passorder(23, 1101, account, "510300.SH", 11, 3.001, 100, "quant", 2,
            "Q123456789012345678901234567890_LONG", ContextInfo)
  ```

  再用 `get_trade_detail_data(account, 'stock', 'ORDER')` 读回 `m_strRemark`。
- **看什么字段**：`m_strRemark` 是否完整保留 40 字符；`m_nOrderStatus` 是否 57。
- **不符时怎么办**：不截断 → 两端都可以传更长 key，但为了同一套代码仍保持 24 字节，
  把"两端通用 24"作为正式结论写进 U1 §6.1；截断 → 与第 8 项合并处理。

### 18. 深交所《程序化交易管理实施细则》原文与《接入管理规范》9 个附件

- **代码现状**：不涉及代码。合规口径全部记在 `review/C_rules_facts.md`。
- **怎么测**：从深交所/上交所/中证协官网下载原文 PDF（本次只读到二手转述），
  与 `C_rules_facts.md` 逐条核对；重点看「个人投资者」「文件交互型接入」的定义与豁免条件。
- **看什么字段**：条款编号、生效日期、对"接入"的定义原文，以及券商执行口径公告。
- **不符时怎么办**：任何与现有记录不一致，以原文为准重写 `C_rules_facts.md` 对应小节，
  并回头检查 `config/execution.toml` 的门控是否足够严。

---

## 2 契约测试里也必须在真机复确认的部分

`tests/test_r7_qmt.py` 的 63 条里，绝大多数是对着 fake 断言"代码按文档写"，
fake 太宽松会让测试通过但真机失败。以下三条必须用真机 JSON 再确认一次：

| 契约测试 | fake 断言了什么 | 真机再看什么 |
| --- | --- | --- |
| 1 连接七步 | 顺序 register→start→connect→subscribe，rc 非 0 抛错 | `probe_read.json` 里每个 tag 的 `return_value` 真实类型；`connect` 返回非 0 时 `summary` 的排查提示对不对 |
| 7 状态映射 | 48–57 + 255 全表映射到 6 种状态 | `records[tag=xtconstant].values` 的实际数值；真单生命周期里出现过的 `order_status` 是否都被 `STATUS_MAP` 覆盖（有 `unknown` 就是漏了码） |
| 8 回调只入队 | 推送期间 `sync_query_total == 0` | `--probe-callback-query` 那一次的 `elapsed_sec`/`raised`（验证"回调里同步查询会卡死"这条硬约束是不是真的） |
| 撤单只等于"指令发出" | fake 的 `cancel_order_stock` 返 0 后把状态推到 51/52，终态 54 要靠后续查询才出现 | 真单撤单时 `records[tag=cancel_order_stock].return_value` 与紧随其后的 `records[tag=callback:on_stock_order].payload.order_status` 序列：51→54 各自出现的时刻差（`seq`/`mono`）。若柜台直接给终态 54，`reconcile` 的两轮收敛逻辑仍安全，但等待时长可以缩短 |

另外三条只有真机能验：第 4/5/6 项的字段格式与口径（fake 里全是人造值）。

---

## 3 回填表

| # | 事项（简写） | 结论 | 日期 | xtquant 版本 | 证据文件 | 下一步（改哪个文件/哪轮做） |
| --- | --- | 待测 | | | | |
| 1 | 个人能否开 miniQMT | 待测 | | | | 拿不到就停 live |
| 2 | 集合竞价报单 / 9:20 后撤单 | 待测 | | | | 验 `window.py` 的窗口边界（不符就调表，不撤闸门） |
| 3 | 非交易时间下单行为 | 待测 | | | | 隔夜单处理（R8 调度 + R9 演练） |
| 4 | order_time / traded_time 格式 | 待测 | | | | `qmt.py` 解析函数 |
| 5 | commission 口径 | 待测 | | | | R8 对账 |
| 6 | traded_amount 是否含费 | 待测 | | | | `docs/撮合规则.md` |
| 7 | ETF 市价类型 / LATEST_PRICE | 待测 | | | | 保持只用 FIX_PRICE |
| 8 | remark 超长 / strategy_name 上限 | 待测 | | | | `make_remark` |
| 9 | 回调时序与重复推送 | 待测 | | | | 可能加 traded_id 去重 |
| 10 | None 是空还是失败 | 待测 | | | | 二级判断规则 |
| 11 | cancelable_only 语义 | 待测 | | | | 收盘撤单 |
| 12 | 同步下单会不会永久阻塞 | 待测 | | | | 可能要改 async（R9 前置） |
| 13 | 断线后是否补发推送 | 待测 | | | | R8 重连对账 |
| 14 | wheel 源码与镜像是否一致 | 待测 | | | | 常量与字段名 |
| 15 | xtquant 的第三方依赖 | 待测 | | | | extras / 操作手册 |
| 16 | PTrade 文档与备注字段 | 待测 | | | | 只做说明不做适配器 |
| 17 | 大 QMT userOrderId 长度 | 待测 | | | | 两端统一 24 字节 |
| 18 | 交易所细则原文 | 待测 | | | | `C_rules_facts.md` |

填表约定：**结论** 只写「符合 / 不符 / 做不到」；**下一步** 必须落到具体文件或具体轮次，
不写"以后注意"。第 2、3、12 项在回填之前，`mode=live` 一律视为不可用（配置里默认也是 sim）。
