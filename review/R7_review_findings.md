# 第 7 轮 · 独立评审发现与返工记录

评审方式：独立 Explore agent（只读，逐个 Read 全文）对 R7 的 11 个文件出 7 条发现（D1–D7）。
下面每条都经过我方的**交叉验证**：确认为真才改；判断为误报的写明证据；
判断为"规格本来就如此"的写明为什么不改。

代码改动集中在 `src/quant/live/qmt.py`、`channel.py`、`sim_channel.py`、`executor.py`、
`config/execution.toml`、`tests/test_r7_qmt.py`（新增 §11 connect 间隔 9 条、§12 返工项 7 条），
以及新增 `scripts/qmt_field_probe.py` 与 `review/R7_field_checklist.md`。

| 编号 | 级别 | 现象 | 交叉验证结论 | 处理 |
| --- | --- | --- | --- | --- |
| D1 | **P1** | `Disconnected` 在 `sim_channel.py` 与 `qmt.py` **各自定义**，而 `executor` 只 `except` 模拟通道那个类 → mode=live 断线会越过执行器的恢复分支，把 `auto-run` / `poll` 打成 traceback | 真。`grep` 确认两处 `class Disconnected(RuntimeError)`，`executor.py` 从 `sim_channel` 导入；且 `channel.py` 的 Protocol docstring 还写着"query 断线时抛 TimeoutError"，与实际实现也不一致 | 把 `Disconnected` 上移到 `channel.py` 唯一定义，`sim_channel` / `qmt` / `executor` 都从这里导入；Protocol 文档改为"抛 `Disconnected`"并写明"heartbeat 不等于重连"。新增回归测试 `test_12a`（四处类对象必须同一个）与 `test_12b`（真通道断线时 `poll` 不崩、订单留未决、`submit` 仍被拒且不重连） |
| D1 附 | — | 评审还质疑"清单数量是手数，`int(request.quantity)` 传给按股计的 `order_stock` 会下单量缩水 100 倍" | **误报**。`rules.floor_to_lot()` 返回的是 `floor(qty/lot)*lot` 的**股数**，`affordable_quantity()` 里 `cash/price` 也是股数；`ticket.py` 的 `amount = round_money(quantity * price)` 只有在 quantity 是股数时才成立。所以 `TicketLine.quantity` 与 `OrderRequest.quantity` 全程是股/份 | 不改。改为在实测清单第 1 节补一条：真机首笔最小单要核对委托数量，作为这条推理链的最终检验（柜台回读的 `order_volume` 应等于清单数量） |
| D2 | P2 | 评审称 `_CachedOrder.last_status` 字段定义了却从未读写 | **误报**。`grep -n last_status src/quant/live/qmt.py` 无命中；`_CachedOrder` 只有 `order_id / ack / request` 三个字段 | 不改，记录在此以免下一轮重复追 |
| D3 | P2 | 桥接类没实现 `on_stock_position`（以及连接状态类推送），柜台推来的持仓变化被静默丢掉；`cancel` 返回 rc=0 后没有任何后续观测点 | 真（前半）。xtquant 确实有持仓推送；本项目权威持仓在 ledger，但"收到但无处放"会让 R8 的观测和对账没有原料 | 新增 `_info_queue` + `drain_info()`；桥接类补 `on_stock_position`、`on_account_status`、`on_disconnected`、`on_connected`，全部只入队/置旗标，不做同步查询。`on_disconnected` 把 `connected` 置 False，让 `submit/query/cancel` 立刻抛 `Disconnected`（`test_12c`、`test_12d`）。后半（cancel 之后）留给 R8 的收盘对账，本轮在清单第 11 项里写明实测口径 |
| D4 | P3 | remark 用 sha1，而 `order.ticket_fingerprint` 用 sha256，两处散列不一致容易排查时困惑 | 真存在不一致，但**规格 §幂等 明确写 `sha1(cid)[:23]`**；两个 key 用途不同（清单指纹要抗碰撞，remark 只是压进 24 字节备注位） | 不改代码。改为把理由写进 `make_remark` 的 docstring，并用 `test_12e` 把"这里就是 sha1"钉成显式断言——不一致必须是**被知道的**，不能是无意跑偏 |
| D5 | P2 | connect 时间戳直接 `write_text` 覆盖，两个进程同时重连可能写出半个数字（`ValueError` 被吞成"第一次运行"，3 秒保护失效） | 真。而且吞掉后 `previous=None` 恰好放行，属于"保护静默失效" | 改成临时文件 + `os.replace` 原子替换，写失败时**拒绝连接**（fail-closed：没有时间戳保护的重连正是这条限制要防的事），并保证失败时不破坏旧时间戳。`test_12f`、`test_12g` 覆盖 |
| D6 | P3 | `qmt-probe` 没先校验 path，报错可能把用户指向"未装 xtquant"而不是"path 不对" | **部分误报**。`commands_live.py` 在构造通道前已经 `os.path.isdir(use_path)` 校验并给出黄色提示；`QmtConnectError` 的消息本身带"检查极简模式 / path 是否指向 userdata_mini" | 只补一件事：探测结束时提示"本命令只读，不会报单撤单；要看委托与成交字段原样请跑 `scripts/qmt_field_probe.py`"，把两条只读路径的分工说清楚 |
| D7 | P3 | `config/execution.toml` 注释没写 `QMT_CONFIRM` 的具体设置方法、没写 xtquant 的 Python 版本限制、没写 remark 算法 | 真 | 重写 `[qmt]` 段前的注释：四重门控逐条列出（含 PowerShell 设环境变量写法）、xtquant 平台/版本约束并标注"真机能否 import 未实测（清单第 14、15 项）"、remark 算法、同一 session 3 秒间隔与时间戳文件位置 |
| 补 | P1→R8 | U1 §8 第 2、3 项要求的**本地时段闸门**（集合竞价 / 非交易时间拒单）本轮没实现，只在 `submit()` 留了 `# UNVERIFIED:` 注释 | 真，且是本轮最大的已知缺口。规格 §硬约束应对表里没排这条，但 U1 §8 的处理建议写了 | 不悄悄留空：`config/execution.toml` 顶部与实测清单第 2、3 项都写明"**回填之前 mode=live 一律视为不可用**，只允许盘中有人值守时打开"，并把闸门实现排进 R8（它必须用真实时钟，写成开关反而容易被忘掉） |

## 本轮额外补上的规格欠账

规格 §硬约束的应对表要求"适配器在 connect 调用间加 3 秒下限"。第一版实现只做到
"本进程只在构造时 connect 一次"，跨进程不成立（两个进程复用配置里同一个 `session_id`
就会撞线，而撞线的后果是 `connect` 返回一个看不懂的值）。现在由
`check_connect_interval()` 用 `runs/live/qmt_session_<id>.connect` 时间戳跨进程守住，
不足 3 秒直接抛 `QmtConnectError` 并说明要等多久；注入 trader 的路径（测试与自管重连的上层）
不碰这个文件。新增 §11 的 9 条测试覆盖首次放行、快速重连被拦、等够就放行、
被拦不推进时间戳、文件损坏容错、不同 session 互不影响、真实导入路径确实调用检查、
未装 xtquant 给可读错误。

## 状态

7 条发现：改代码 4 条（D1、D3、D5、D7），写清理由不改 2 条（D2、D4），已核对为误报 1 条（D1 附）。
`tests/test_r7_qmt.py` 63 条全绿；全量回归与 `paper1` 重放结果见 `review/R7_completion_report.md`。

---

# 第二次评审（返工后再评）与第二次返工

评审方式：独立 Explore agent 重读返工后的 `qmt.py`（它看到 584 行版）、`executor.py`、
`commands_live.py`、`channel.py`、`window.py`、`tests/fake_xtquant.py`，并实跑测试
（当时 `tests/test_r7_qmt.py` 56 条、R6 回归 35 条通过）。结论：**不可直接交付**，
交付条件写的是"修完 P0-1 + P1-2/3/4 + 补齐 `review/R7_field_checklist.md` 后可交付为
默认关闭的实验性后端，实盘启用仍需真终端逐项验证"。

发现 15 条：P0×1、P1×6、P2×7、P3×3。下面同样逐条交叉验证——确认为真才改，
判断为误报的写明证据，评审读到的是返工中途的版本也单独标出来（它自己也说明了
"文件在本轮被并发修改过"）。

代码改动落在：`src/quant/live/qmt.py`、`src/quant/live/executor.py`、
`src/quant/ops/commands_live.py`、`src/quant/ops/commands_account.py`（顺手一处同类缺陷）、
`config/execution.toml`、`tests/fake_xtquant.py`（按 U1 一手口径重写）、
`tests/test_r7_qmt.py`、新增 `tests/test_r7_window.py`（52 条）与
`tests/test_r7_qmt_rework2.py`（46 条，最后一条是核对完成标准 4 时补的自动装配正向测试），文档新增 `review/R7_field_checklist.md`。
**第一次返工记录里"补 | P1→R8"那一行（本地时段闸门推到下一轮）已被本轮 P1-6 的处理取代：
闸门本轮就写了并接进 submit/cancel 与命令行。**

| 编号 | 级别 | 评审现象（摘要） | 交叉验证结论 | 处理 |
| --- | --- | --- | --- | --- |
| P0-1 | **P0** | `auto-reconcile` 是唯一不调 `_triple_gate` 的写操作命令：`unresolved_policy="cancel"` 时它直接 `Executor` → `reconcile()` → `channel.cancel()`，等于绕过四重门控向真实柜台发动作；且 `QMT_CONFIRM` 缺失时以裸 traceback 退出，没有中文提示 | 真。命令体里确实只有 `_parse_day` + `_build_executor` + `reconcile`，三重开关一个都没查 | `auto-reconcile` 入口加 `_triple_gate(name)`，不过就 `_fail`；`--force` 只跳过开关并打出"对账可能仍会向通道发撤单指令"的警告，装配失败（xtquant 没装、`[qmt]` 不齐、口令不匹配）照旧停下说清缺什么。测试 `test_auto_reconcile在门未开时退出码1`、`test_auto_reconcile带force只跳过开关不跳过配置` |
| P1-2 | P1 | `connect()` 返回值一律按"是不是 -1"给排查提示，而官方只承诺"成功 0 / 失败非 0"；fake 的失败码又是 1，测不出真柜台的 -1 | 真。fake 的宽松把这条分支的差别抹平了 | 按 rc 分支：`-1` 提示"按 U1 §5.1 优先检查极简模式、path 是否指向 userdata_mini"，其它非 0 明说"官方没有逐个解释，请把原始值记进 §6 清单第 12 项"；fake 默认 `connect_code = -1`，另用参数化把 -1 与 99 两种值的提示各断一次（`tests/test_r7_qmt_rework2.py:119`） |
| P1-3 | P1 | remark 反查未按 `strategy_name` / 账户过滤，同机多策略会把别人的单子当自己的（补齐 order_id → 后续 cancel 撤别人单），U1 §5.3 明确要求先过滤 | 真，且后果是**误撤他人单**，比幂等键碰撞更直接 | `_find_by_remark` 先按 `strategy_name == self.strategy_name` 过滤，再匹配 remark；命中别人的单子返回 note 并拒当自己的（撤单路径因此 `cancel_calls == 0`）；过滤后仍多笔取第一笔并记疑点；这一版没有 `strategy_name` 字段时降级匹配但留话。测试三条：`test_同remark但别人的单子不当自己的`、`test_同remark命中两笔时取第一笔并留疑点`、`test_这一版没有strategy_name字段时降级但留话` |
| P1-4 | P1 | 幂等只看 `client_order_id` 不比内容：同 cid 换价格/数量重报直接返回第一次的 ack，调用方以为新价已报出 | 真。评审还实测到 `order_stock_calls` 仍为 1 | `_CachedOrder` 增加 `request` 字段存首次请求；同 cid 内容不一致抛 `IdempotencyConflict`（`SubmitRefused` 子类，执行器收进 error 并把 pending 留在盘上）；重启补齐的条目 `request=None`，不能凭空当作"我报的单"，先向柜台反查请求内容再比，查不清抛 `OrderStateUnknown` 而不是复用旧回执。测试：`test_同委托号改价重报抛冲突且柜台只有一张单`、`test_柜台查不清时宁可不复用旧回执`、`test_重启后内容对得上就直接复用柜台补齐的回执` |
| P1-5 | P1 | 规格要求 query 用 `query_stock_trades` 归集成交，实现完全没调；fake 有这个方法但全文件无人调用 | 真。这条分支从来没被走到过 | 新增 `_cross_check_trades()`：成交表逐笔汇总（数量、加权均价）与委托表自带的 `traded_volume/traded_price` 交叉核对，四种情形分别处理并写明来源——成交表更完整（按成交表计）、两表不一致（以委托表为准 + 疑点）、trader 没有这个接口（说明只有一个来源）、返回 None（空与失败分不开）。fake 的 `query_stock_trades` 现在真返成交行。测试 5 条，含加权均价 `3.54`（不是简单平均 `3.55`） |
| P1-6 | P1 | 本地无交易时段闸门，直接违反 U1 §8 第 2、3 项的处理建议 | 真，也是上一轮自己记下的缺口 | 新增 `src/quant/live/window.py`：报单窗口 9:15–9:25:59 / 9:30–11:30 / 13:00–14:57，撤单窗口 9:10–11:30 / 13:00–15:05，午休两边都拒；非交易日拒、日历查不到拒、机器时钟不是北京时间拒（fail-closed，三条判断依据不足就不放行）；刻意**不做成配置开关**。`QmtChannel.submit/cancel` 各查一次，命令行 `auto-run` 报单前用同一个函数预检。`tests/test_r7_window.py` 52 条 + 接线测试 `test_闸门拦住时执行器给错误而不是崩` |
| P1-7 | P1 | 四处依赖真柜台行为的分支缺 `# UNVERIFIED` 标注 | 三条成立（`traded_time` 格式、`trader.connected` 属性、违反 3 秒间隔时 `connect` 的返回值），`order_status` 字段名那条本轮复核时确实还没标——已补（`qmt.py` query 里读字段处上方，写明字段缺失会退成 255→unknown，不当成成功） | 代码里 `UNVERIFIED` 标注共 16 处——`qmt.py` 13 处、`live/window.py` 1 处、`tests/fake_xtquant.py` 2 处（另有 `qmt.py` 模块 docstring 说明这个约定），`grep -rn --include=*.py UNVERIFIED src tests` 复核过；逐条对应 §6 清单项号；标注同时说明"退化成 unknown / 按断线处理"的取向，不是只写"未测" |
| P2-8 | P2 | 重启后凭空造 `status="accepted"` 的 ack；`on_order_error` 不带 remark 时入队 `remark=""`，拒单被静默丢掉 | 真 | 补齐的 ack 改用**查到的真实状态**，并在 reason 前缀"柜台补齐的回执（不是本地报单的成功确认）："；废单/撤单失败主推除入队外同时转成 anomaly 浮到执行结果，remark 为空时按 order_id 反查 cid，完全关联不上也留一条"柜台报错 order_id=…"。测试：`test_补齐的回执对废单不说成功`、`test_remark为空时报错按order_id关联`、`test_完全关联不上的报错留疑点而不是静默`、`test_柜台报错的疑点会浮到执行结果` |
| P2-9 | P2 | `qmt-probe` 并非完全只读：会 connect/subscribe 并落 connect 时间戳，默认复用 `[qmt].session_id` 会撞掉 mode=live 那份记录 | 后半真、前半部分误报。不下单不撤单已由 `read_only=True` 保证（评审自己也实测到 `order_stock_calls=0`）；probe 现在缺省用现取的 session（`int(time.time())`），mode=live 那份时间戳不受影响 | 提示语与测试改成准确口径：探测**也会**给它自己那个新号写时间戳，只是不占 mode=live 那份 session 的 3 秒间隔（真装 xtquant 的机器上才会写；本机在 import 阶段就抛 `QmtImportError`，测试里写明这条断言比真机更强）。改文案时暴露出两个真 bug，见下面"自查发现"第 2、3 条 |
| P2-10 | P2 | 51 映射 accepted 使撤单在途期间 poll 一直返回 accepted，`reconcile` 要两轮才收敛；53 场景 `avg_fill_price` + `filled==quantity` 断言可能抛 IllegalTransition | 前半真、已在本轮闭环（`reconcile` 发出撤单指令后自动再 poll 一轮，一次调用尽量收敛；评审看到的是旧版）；后半**核对为不会发生**——`_advance` 把非法转换收成疑点并保持原状，`_bridge` 还补 accepted 中间态 | 顺着这条查下去发现一个评审没提到的真缺陷：部撤的已成交量在执行器里被丢掉，见"自查发现"第 1 条 |
| P2-11 | P2 | 间隔检查三处细节：墙钟回拨会算出负等待；`read_text(encoding="ascii")` 的 `UnicodeDecodeError` 可能逃逸；stamp 受 `QUANT_HOME` 影响，不同 HOME 互相看不见等于限制失效 | 第一条真（评审实测到"只有 -500000 秒，等 500003 秒"）；第三条真且是设计后果；第二条**误报**：`UnicodeDecodeError` 是 `ValueError` 的子类，`except (OSError, ValueError)` 本来就把坏文件当"不知道上次是什么时候"放行（`test_11e` 用 `write_bytes(b"\x00\xff garbage")` 走的就是这条路） | 时钟回拨单独判为可疑：拒绝 connect 并说明"等真实时间走过记录里的时刻再加 3 秒，或确认时钟无误后删掉它"，错误信息里打出 stamp 的**实际路径**（HOME 不同互相看不见这件事就靠这一行让人自查）；注释里写明墙钟的选择理由与单调时钟不可行 |
| P2-12 | P2 | prefix 校验只走一半：中文前缀到 submit 才抛裸 `UnicodeEncodeError`；`prefix=""` 被判非法 | 真 | 身份字段全部提前到构造阶段校验：`_validate_prefix`（ASCII、≤1 字节，允许空串）、`_validate_strategy_name`（ASCII、本地保守上限 16 字节，标注官方无记载）；原来用 `assert` 兜长度，已换成显式校验并在拼装后检查"必须正好 24 字节"，`-O` 下不会失效（同时清掉 P3 那条） |
| P2-13 | P2 | fake 比真接口宽松：cancel 同步改终态 54、`query_stock_trades` 恒空、callback 基类缺 `on_disconnected`、fake 的 `make_remark` 对非 ASCII 前缀静默丢字符 | 真，而且是本轮最根上的一条——绿灯是 fake 让出来的 | `tests/fake_xtquant.py` 按 U1 一手口径重写（文件头逐条写明改了哪几处"太配合"）：connect 失败默认返 -1；`cancel_order_stock` 只把状态推到 51/52 并返 0，终态要后续查询；成交表真返行；回调基类补齐官网漏列的方法；`make_remark` 改 `errors="strict"` 与生产一致；另加 `FakeRecord` + `drop_fields` 演"这一版没有 strategy_name / traded_amount"。`tests/test_r7_qmt.py` 里那条撤单用例改为断 51→54 的阶梯 |
| P2-14 | P2 | executor 只捕 `SimChannel` 的 `Disconnected`，QMT 的异常冒成 CLI traceback；两处 docstring 还写着"真实通道未接入" | **误报（评审读到的是返工前的版本）**：`Disconnected` 已在第一次返工的 D1 里上移到 `channel.py` 唯一定义，`executor.py:32` 从 `channel` 导入，`test_12a` 断言四处是同一个类对象；docstring 也 `grep` 无残留 | 不改代码，记录在此；本轮把这条列为"下一轮别再重复追"的核对项 |
| P3 | P3 | ①`review/R7_field_checklist.md` 不存在，完成标准 5 无法验收；②`config/execution.toml` 一句"本段完全 ignored"中英混杂；③`qmt.py` 注释把 3 秒间隔的出处写成 U1 §1.1 | ①评审看到的是返工写入之前的目录（现已存在：U1 §8 的 18 项逐项 + 契约复确认 + 回填表）；②真；③真 | ①清单已写并在本轮按闸门实现改了第 2、3 项的口径；②改成"本段一概不生效"；③出处统一写成 §5.1（官方 FAQ），`CONNECT_MIN_INTERVAL` 与 submit 的注释同步；④顶部那段"已知缺口=本地无时段闸门"整段重写为闸门口径与实测边界的方法 |

## 自查发现（评审没提到，本轮一并修）

1. **部撤/成交后撤把已成交量丢了**（`executor._map_status` 的 cancelled 分支只写
   `o.filled_quantity`）。追查 P2-10 时撞见的：本地只要没 poll 到过中间那笔成交，
   柜台报回的 300 股就在账面上消失了，而 `STATUS_MAP` 注释写着"部撤：终态，保留已成交"——
   注释与代码相反。改为取本地与柜台中较大值、均价为 0 时不覆盖。两条新测试：
   `test_部撤落地时保住柜台报回的已成交量`（filled 300、remaining 700）、
   `test_部撤没有新成交时不把本地数量冲掉`（柜台回滞后快照 0 时本地 300 不被抹平）。
2. **rich 把提示与 help 里的配置段名当样式吃掉**。`qmt-probe` 那句"只读探测不改动
   `[qmt].session_id`"渲染出来是"不改动 .session_id"，`--path` 的 help 里
   "缺省时读 `[qmt].path`"渲染成"缺省时读 .path"——丢的正好是该看的段名。
   前者补 `escape()`，后者改成不带方括号的写法（help 字符串不走 escape 这条路）。
   顺手同样修掉 `account-create --risk` help 里的 `[overlay]`。测试
   `test_只读探测每次换新session_id不占正式连接的间隔`、`test_help文本里的段名也不会被吃掉`。
3. **推送队列只有一条有界**。上一轮给 `_status_queue` 加了 `PUSH_QUEUE_MAX`，
   而 `_trade_queue`、`_info_queue` 仍是无界 deque——长驻盯盘进程同样是无上限内存。
   三条队列统一走 `_push_bounded()`：满了丢最旧的，且第一次丢一定记一条疑点，
   drain 之后重新允许记（`test_推送队列有界且溢出时留话`）。
4. **`drain_status()` 没有消费者**。这是本轮留给付出的一门欠账：`_info_queue`/`_trade_queue`
   与 `drain_status()`、`drain_info()`、`drain_messages()` 现在都有界、都有出口，
   但命令行还没有把它们写进日报——第 8 轮可观测接线时消费，本轮只在 docstring 里写明用途。

## 状态

第二次评审给出**编号发现 14 条**（P0-1、P1-2…P1-7、P2-8…P2-14）与 **P3 段 3 条**（评审未编号），
逐条处置见上表。交叉验证后的归类：误报 2 条（P2-11 的 `UnicodeDecodeError` 逃逸——它是 `ValueError`
的子类，代码注释与处理都按这个口径写；P2-14 的 `Disconnected` 双定义——第一轮已消除）、
因评审读到返工中途版本而不再成立的 2 条（P2-10 前半的 reconcile 两轮收敛、P3 第①项的清单文件缺失）。
另有自查发现 4 条，其中 3 条改了代码。
测试：`tests/test_r7_qmt.py` 63 条 + `tests/test_r7_window.py` 52 条 +
`tests/test_r7_qmt_rework2.py` 46 条 = R7 共 161 条全绿；全量回归与 `paper1` 核对结果见
`review/R7_completion_report.md`。交付判定按评审给的条件走：**默认关闭的实验性后端**，
`mode=live` 在 §6 清单第 1、2、3、12 项回填之前视为不可用。
