# 第 7 轮 · 真实通道适配（QMT / xtquant）· 完成与返工记录

本轮交付的是一个**默认关闭、且在本机无法用真终端验证**的实验性后端。
读代码之前先记住一句：`mode = "live"` 在 `review\R7_field_checklist.md` 第 1、2、3、12 项回填之前视为不可用。

## 实现范围

新模块：

- **`src/quant/live/qmt.py`** — `QmtChannel`（把 xtquant 的 `XtQuantTrader` 适配成 `Channel` 协议）。
  连接按 U1 §1.1 那几步走（`qmt.py:450-465`）：构造 → `register_callback` → `start` → `connect` 返 0 → `subscribe` 返 0；
  心跳只读 `trader` 自己的旗标、不重连；
  `QMT_CONFIRM` 与 `confirm_phrase` 逐字相等才装配；`read_only=True` 时 submit / cancel 抛 `ReadOnlyMode`；
  同一 `client_order_id` 幂等复用回执，**内容变了直接拒**（抛 `IdempotencyConflict`）而不是复用旧回执；
  `remark → cid` 反查 + 按 `strategy_name` 过滤（U1 §5.3 的重启识别路径）；回调线程只入队，三个推送队列都有上限（`PUSH_QUEUE_MAX = 2000`）并在首次满时记疑点；
  跨进程守住同 session 两次 `connect` 的 3 秒间隔（时间戳写在 `runs\live\qmt_session_<id>.connect`，系统时钟比记录时刻还早时拒绝连接）；
  查询返回 `None` 一律当"未知"，不猜成"没有委托"；状态表 48–57 + 255 按 U1 §3 映射。
- **`src/quant/live/window.py`** — 本地时段闸门：报单 9:15–9:25:59 / 9:30–11:30 / 13:00–14:57，
  撤单 9:10–11:30 / 13:00–15:05，午休两段两边都拒；非交易日拒、日历查不到拒、机器时钟不是北京时间拒。
  **没有开关可以关掉它**，取向是"宁可不报"。
- **`scripts/qmt_field_probe.py`** — 给有终端的机器用的字段探测脚本（不导入本项目模块，因此绕过本地闸门），
  产出 JSON 回填 §6 清单。
- **`tests/fake_xtquant.py`** — 仿官方接口，可注入 `fail_connect / connect_code / fail_subscribe / reject_submit /
  fail_query_none / drop_fields` 等开关。

改动：

- **`src/quant/live/executor.py`** — 去掉 `mode=live` 直接抛的分支，改为不注入 channel 时按 `cfg.mode` 自动装配
  （sim → `SimChannel`，live → `QmtChannel`，`executor.py:180-201`）；
  本轮返工补上 cancelled 分支保住柜台报回的已成交量（部撤 53、成交后撤 52→53 取两侧较大值，数量倒退仍由状态机拦）；
  `reconcile` 在发出撤单后自动再轮询一轮（撤单返 0 只等于"指令发出去了"）。
- **`src/quant/ops/commands_live.py`** — `qmt-probe`（只读探测）、`auto-reconcile` 纳入门控（它也会发撤单指令）、
  `_window_precheck`、`_build_executor`；失败信息统一 escape 后输出。
- **`config/execution.toml`** — 新增 `[qmt]` 段，默认 `path = ""` / `session_id = 0` / `account = ""`；
  顶部说明改成闸门实况（原来写"本轮没有实现本地时段闸门"，与代码矛盾，已纠正）。
- **`docs\操作手册.md`、`docs\升级计划.md`** — QMT 章节如实写明这些测试全是对假模块跑的、一次真实报单都没发生。

## 完成标准逐条核对（规格 §完成标准 7 条）

| # | 标准 | 结论 | 证据 |
| --- | --- | --- | --- |
| 1 | `tests/test_r7_qmt.py` ≥ 9 项契约测试 | 达成（远超） | 规格列的 9 类各有覆盖，该文件跑出 63 条；本轮 R7 三文件合计 161 条（下表） |
| 2 | 默认 `mode = "sim"`、`[qmt]` 全空 | 达成 | `config/execution.toml:5-6,52-57`：`enabled = false`、`mode = "sim"`、`path = ""`、`session_id = 0`、`account = ""` |
| 3 | `quant qmt-probe` 在没装 xtquant 的机器上不抛 traceback | 达成（本机实跑） | `QMT_CONFIRM='我已知风险并自担合规' uv run quant qmt-probe --account 1000000365 --path <已存在目录>` → 退出码 0，输出"未安装 xtquant 或 Python 版本不在 3.11/3.12：No module named 'xtquant'……跳过实际连接"。`path` 为空或不存在时先报 `[qmt].path 无效`，同样没有 traceback；`QMT_CONFIRM` 不匹配时退出码 1 并说明原因（探测是只读的，但代码层仍要求确认字） |
| 4 | executor 装配路径 sim→SimChannel、live 缺 confirm→gate 拦、live 齐→QmtChannel | 达成 | `tests/test_r7_qmt.py` 的 10a（`[qmt]` 缺配置拒）、10b（读 `[qmt]` 段）、10c（gate 拦住缺 `QMT_CONFIRM`）、10d（注入 fake 走完 submit→poll→reconcile）、10e（mode=sim 仍是 SimChannel）。核对这条时发现"不注入 channel"的自动装配此前只以 `QmtImportError` 的反向形态测过、正向一次没跑，补了 `tests/test_r7_qmt_rework2.py::test_装配路径_mode为live且qmt段齐时Executor自己造出QmtChannel`：fake 挂进 `sys.modules` 的 `xtquant` 名字，让 `from xtquant.xttrader import XtQuantTrader` 那步真走一遍 |
| 5 | §6 清单覆盖 U1 §8 的 18 项，每项给"怎么测、看什么字段、如何反馈" | 达成 | `review/R7_field_checklist.md` §1 小标题 `### 1.`–`### 18.` 齐；另有 §0 使用说明（安全顺序、判定用词只允许三种、反馈方式）与回填表 |
| 6 | 第 6 轮回归全过、`paper1` 重放逐日一致 | 达成（覆盖面如实说明） | `tests/test_r6_live_pipeline.py` 35 条全过；`uv run quant account-verify paper1` 退出码 0、"1 个交易日全部与日志一致"。**`paper1` 的日志只有 1 行**（`wc -l data/accounts/paper1/journal.jsonl` = 1），这条核对的实际分量仅限一天，多日回放要等账户攒出历史 |
| 7 | 未实测分支打 `# UNVERIFIED:` 注释、文档说明无法真终端验证 | 达成 | `grep -rn --include=*.py UNVERIFIED src tests` 共命中 17 行，其中 1 行是 `qmt.py` 模块 docstring 里的约定说明，其余 **16 行是逐条标注**：`qmt.py` 14 行里 1 行是约定说明、13 行是标注，`live/window.py` 1 行、`tests/fake_xtquant.py` 2 行，每条指向清单项号；操作手册与规格都写明本机无终端、无 xtquant |

## 测试

| 文件 | 条数 |
| --- | --- |
| `tests/test_r7_qmt.py`（接口契约） | 63 |
| `tests/test_r7_window.py`（时段闸门） | 52 |
| `tests/test_r7_qmt_rework2.py`（第二次返工） | 46 |
| **R7 合计** | **161** |

R7 三文件 + R6 一条命令跑：`196 passed in 2.34s`。全量回归见本页末尾。

## 评审与返工

两轮独立评审，全部发现、交叉验证结论与处理记在 `review/R7_review_findings.md`：

- 第一轮 7 条（P1×1、P2×3、P3×3，编号 D1–D7）+ 追加 2 行：`Disconnected` 在两个模块各自定义、
  柜台推送的持仓变化没有出口、`_CachedOrder.last_status` 定义了却从不写、connect 时间戳直接覆盖写
  （并发写坏会让 3 秒保护失效）、`qmt-probe` 不校验 path、remark 的哈希口径与 ticket 指纹不一致、
  `execution.toml` 注释缺确认字用法与 xtquant 的 Python 版本限制；另有一条"本地时段闸门推到 R8"，
  已被第二轮 P1-6 的处理取代（闸门本轮就写了）。
- 第二轮 17 条（编号 P0-1、P1-2…P1-7、P2-8…P2-14 共 14 条，加 P3 段 3 条）：其中 **2 条误报**
  （P2-11 的 `UnicodeDecodeError` 逃逸——它是 `ValueError` 的子类；`Disconnected` 双定义在第一轮已消除）、
  **2 条因评审读到返工中途版本而不再成立**（P2-10 前半、P3 第①项的清单文件缺失）；另有自查发现 4 条，
  是评审没提到但本轮一并修的：部撤丢掉柜台已成交量、rich 把 `[qmt]` / `[overlay]` 段名当样式标签吃掉
  （print 与 `--help` 都中招）、三个推送队列只有一个有界、`drain_*` 还没有消费者；核对完成标准 4 时
  又发现自动装配缺正向测试，补了 1 条（所以 R7 是 161 条而不是评审时的 160 条）。

## 顺带修掉的既有缺陷（不属于 QMT，是全量回归和 lint 撞出来的）

- **`src/quant/ops/commands_data.py` 里 `quant etf-nav` 命令用到 `pd.notna` 却没 import pandas** ——
  只要查到净值就是 NameError、退出码 1。补 import，并在 `tests/test_r5_data_layer.py` 加 2 条 CLI 回归测试钉住
  （之前所有测试只测库函数，CLI 那条分支一次都没走过，所以没人撞到）。
- `src/quant/research/inference.py` 的 lambda 改 `def`（E731）；`inference_report.py` 在推荐块长落到 `floor_b = 5`
  时跳过 `b/2` 那一档并写明原因，不让整个 block 变 error；`tests/test_r4_inference.py` 把块长敏感性改成 b / 2b / 4b 三档，
  PSR 在 SR 低于基准时不再断言短路成 0（正确语义是 Φ(负 z)，落在 (0, 0.5)）。
- `tests/r1util.py` 的 `write_raw` 补跑一遍 curate —— R5 把 raw 与 curated 拆层后 `MarketData.load` 只读 curated，
  光写 raw 会读到空表。
- `src/quant/ops/commands_account.py` 的 `--risk` help 里 `[overlay]` 同样被 rich 吃掉，改成不带方括号的写法。

## 已知的边界与交给后面轮子的

- **`drain_status` / `drain_info` / `drain_messages` 没有消费者**（`qmt.py:863-896` 四个出口里只有
  `drain_anomalies` 被 `executor.py:357` 取走）：推送队列能进不能出，盯盘与日报接不上，R8 必做。
- **清单第 1、2、3、12 项未回填**：柜台权限与状态码、集合竞价与非交易时间行为、隔夜单、
  同步 `order_stock` 会不会在客户端无响应时永久阻塞——没核对之前 `mode=live` 视为不可用。
- **撤单窗口右边界（14:57 之后、15:00–15:05）未实测**：深市收盘集合竞价不可撤单，边界画错的方向性后果已知但没验证。
- `scripts/qmt_field_probe.py` 与 §6 清单同样从未在真机执行过。
- 大 QMT `passorder` 桥接、多账户路由按规格"不做的"留后。
- `tests/test_r5_data_layer.py` 的 `quant_home` fixture teardown 弹的是 `"QUANTHOME"` 而不是 `"QUANT_HOME"`，
  这个泄漏看起来在后面若干条测试里是"有用"的，动它会改全局测试行为，留到 R10 单独处理。

## 本轮结束时的整仓状态

- 全量回归（最终树，含最后补的那条装配测试）：`uv run pytest -q --tb=line -p no:randomly` → **907 passed in
  1005.28s (0:16:45)**，退出码 0
- 上一次全量（同一棵树，只差最后补的那条测试）：`906 passed in 964.37s (0:16:04)`，退出码 0
- `uv run ruff check src tests scripts` → All checks passed!（本轮把仓库里 14 条 lint 报错清到 0）
- `uv run quant account-verify paper1` → 退出码 0，"1 个交易日全部与日志一致"
- 交付形态：`mode = "sim"`、`enabled = false`、`[qmt]` 全空；四重门控（control.toml 的总闸 / 账户闸 / 环节闸 +
  `auto_trade.enabled` 与 `mode=live` + `[qmt]` 完整 + `QMT_CONFIRM`）少一条命令就拒绝并说明缺哪一条。
