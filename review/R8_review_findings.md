# 第 8 轮 · 评审发现与返工记录

**评审方式（如实记录）**：本轮两个委派评审 agent（规格符合性、测试质量）都在 150 轮上限处被截断，
没有写出发现文件。所以规格符合性评审由主 agent 自己做：逐条对着 `docs/升级计划_第8轮规格.md`
的 §2 产生点、§5.1 留痕、§6 完成标准 grep/read 源码核实（下面的行号都是当次工具输出里看到的），
再用「生产者—消费者—测试」三段对照找缺口；测试质量部分同样自己核（死断言、恒真断言、真实目录污染）。
这条写在最前面，是为了让下一轮知道：**本轮的独立评审覆盖面比 R7 窄，交叉验证由我自己完成**。

代码改动集中在 `src/quant/live/channel_trace.py`、`executor.py`、`channel.py`、`qmt.py`、
`src/quant/ops/commands_live.py`、`report.py`、`src/quant/paper/daily.py`、
`tests/test_r8_channel.py`、`tests/test_r8_alerts.py`、`tests/test_r7_qmt.py`、`tests/test_r7_qmt_rework2.py`。

| 编号 | 级别 | 现象 | 交叉验证结论 | 处理 |
| --- | --- | --- | --- | --- |
| F1 | **P1** | 规格 §5.1 原话要求"日报加『通道留痕』一段（柜台说过什么、我们做了什么）"，但 `grep -rn "通道留痕" src/quant` 只在 `channel_trace.py` 与 `executor.py` 命中，`ops/report.py` 一个字都没有——留痕只落盘、不进日报 | 真。落盘有消费者（文件），但"人第二天看日报时看不见柜台说过什么"，规格的那半句没实现 | 新增 `report.py:266 _channel_html(name, day)`：三张表（推送按 kind 汇总条数 + 这一类是什么、当天委托的数量/状态/是否收到成交推送/柜台编号、柜台原话最近 15 条），并当场点出两种缺口（"账面上有成交、留痕里却没有成交推送"、"委托不在终态"）。`build_report` 只在 `config.mode == ledger.LIVE` 时挂这一段（`report.py:598`）：模拟盘后面没有柜台，摆出来只会误导人去找"柜台"。读不出来只降级成一句话，不把整份日报拖垮。测试 3 条（汇总与缺口 / 成交没推送的缺口 / 空态不摆空表） |
| F2 | **P1** | 规格 §2 产生点 7"时段闸门或四重门控拒绝了报单/撤单"要求有告警，但 `grep -n "except SubmitRefused" src/quant/live/executor.py` 显示两处拒绝分支只写 `result.error` / `anomalies`，`commands_live._window_precheck`、`_build_executor` 也只 `_fail` 打终端 | 真，且这正是要害：这两条命令以后由计划任务敲，终端红字没人看，拦下来就等于没发生 | 新增产生点：`channel_trace.py:261 gate_blocked(action, detail)`（error 级，key `gate_blocked/<账户>/submit\|cancel`）；执行器 `executor.py:423 _gate_blocked` + `441 _alert_gate`（只对 `TradingWindowBlocked`/`QmtConfirmMismatch` 报，模拟通道的演练拒单不报）；命令行 `commands_live.py:103 _gate_alert` 挂在 `_window_precheck`(151) 与 `_build_executor`(123)。**三重开关本身关着不报**并写明理由：那是"设计上就不跑"，驾驶舱与阶段记录已经显示开关状态，每敲一次命令攒一条 error 会把真要命的告警淹掉 |
| F3 | P2 | 真实通道的撤单被时段闸门拦下时**不抛异常**——`qmt.py:562` 那条分支返回 `CancelAck(status="rejected")`（收盘对账靠它收尾，抛出去会把整条命令打崩），所以 F2 挂在异常分支上的告警永远接不到这一类 | 真。只看异常分支会漏掉撤单这一半，而产生点 7 明确写了"报单/撤单" | 不给 `CancelAck.reason` 加中文前缀让上层去嗅（措辞一改就静默失灵），而是加字段 `channel.py:79 window_blocked: bool = False`，`qmt.py:566` 置 True，`executor.py:598` 据此报同一条 key。回执文案一个字没动 |
| F4 | P2 | 规格 §2 产生点 3 后半句"有成交**记不进账面**"：`daily.py` 的 `NeedsFills` 分支有 `fills_missing` 告警，但 generic `except Exception`（现金不够、数量对不上、策略抛异常）只 `result.halted` + 阶段 attention，没有告警 | 真。停摆原因只活在日报正文里，`quant alerts` 与驾驶舱看不见这次没推进 | 兜底 key `advance_failed/<账户>/<日>`（`daily.py:285`），正文带异常类名。测试 `test_producer_advance_failed` 钉住 key、级别 error、账户、标题里的异常名与退出码 1 |
| F5 | P2 | `gate_blocked` 的 key 里账户用什么，两处来源不一样：执行器拿得到资金账号，命令行拿不到（通道还没装配起来） | 若各写各的，同一个账户在同一条命令链上会留下两种对不上号的 key | 统一用**给人看的 quant 账户名**（委托对象自带的 `order.account` / 命令行的 `name`）：`channel_trace.py` 的 `gate_blocked` 用 `alert_account`，执行器把 `name` 传进来（第一次报单就被拦下时订单账本还是空的，只有委托知道自己属于哪个账户）。资金账号继续用在 `channel_overflow`/`channel_disconnected` 那两个 key 上——那两个确实是通道级的事 |
| T1 | P2 | 测试里有恒真断言：`assert executor.anomalies == orders[0].events and False or True`（`tests/test_r8_channel.py`），旁边还有一句 `assert cid` 这种"永远为真"的占位 | 真，是写不出精确断言时留下的脚手架，会给出虚假的覆盖感 | 换成三条真断言：`result.anomalies == []` 与 `executor.anomalies == []`（全额成交不该多出疑点，接线也不该吃掉疑点）、落盘的成交推送 payload 里的 `client_order_id` 必须就是这笔委托、`orders[0].client_order_id == cid` |
| T2 | P3 | `tests/test_r8_channel.py` 有一处 `now = _at(10, 0)` … `del now`：变量从没被用掉，靠 `del` 绕过 ruff F841 | 真。这类行是"当时想注入时钟没做成"的残迹，留着会让人以为去重窗口被钉住了 | 删掉这两行；去重窗口的行为由 `test_r8_alerts.py` 的边界用例钉（那里是真注入了 `now`） |
| T3 | **P1** | 假柜台的推送被写进**真实仓库**：`runs/live/1000000365/2026-11-20/channel_messages.jsonl` 出现 36 行测试推送（账户是测试常量、remark 是假柜台格式）。bisect 结果：`tests/test_r7_qmt.py` 写 2 行、`tests/test_r7_qmt_rework2.py` 写 16 行，其余来自更早一次全量 | 真，是 R8 新接的留痕消费者带出来的：R7 那两个文件直接驱动执行器却没有 `QUANT_HOME`，落盘位置就按生产口径指到项目根目录 | 给这两个文件加 autouse 的 `quant_home`（留痕、connect 时间戳、日历、告警全圈进临时目录）；`test_12f_stamp_write_atomic` 原来断言"tmp_path 里只剩时间戳一个文件"，被临时目录里的 `data/` 打破，改成让时间戳单独用一个子目录（断言意图不变）。验证：清掉污染文件后连跑 r6/r7 四个文件 196 条通过，`runs/live`、`alerts` 不再出现新文件；证据文件留在 `/tmp/pollution_evidence.jsonl` |
| T4 | P3 | 驾驶舱"未确认告警为空"的用例依赖前面用例先跑（共享默认 alerts 文件），单独跑才过 | 真（上一段已修，这里记账）：`test_alerts_block_empty_state` 先 `alerts.alerts_path().unlink(missing_ok=True)` | 保留修法；口径写进该文件的注释 |

## 与规格 §6 完成标准的对照（本轮返工后）

1. 阶段记录与 `runs.jsonl` 字段稳定性：`test_r8_stages.py` 24 个 `def test_`（参数化后跑 26 条）。
2. 告警落盘/去重/确认/CLI + 9 类产生点各有测试：`test_r8_alerts.py` 37 个 `def test_`（含参数化共 48 条），
   F1–F4 返工后 9 类产生点全部有生产者与测试（第 7 类此前只有一行终端输出，是本轮补上的）。
3. 网络通知默认关闭、默认零网络调用：`test_r8_alerts.py` 的 `test_default_config_makes_no_network_call` 等；
   真实外发本机无端点可打，`notify._post` 带 `# UNVERIFIED:`。
4. 驾驶舱五块齐全、单块失败不拖垮整页：`test_r8_dashboard.py` 38 个 `def test_`（44 条）。
5. 调度脚本 pre/post/both 可用、`register_task.ps1` 既有 `-Time` 不破、注册由用户执行：`test_r8_pre_market.py` 18 个 `def test_`（跑 20 条）；
   **本轮没有动本机任何计划任务**。
6. `data-override` 落地且 `paper1` 重放逐日一致：`test_r8_override.py` 26 个 `def test_`（跑 33 条）+ 手册「已知的限制」已改掉。
7. R7 三个 `drain_*` 有消费者、溢出转告警、`channel-reconnect` 过门控：`test_r8_channel.py` 38 个 `def test_`（跑 38 条）。
8. 总数与全量回归：六个文件合计 181 个 `def test_`，参数化后 **209 条全部通过**（`209 passed`，退出码 0）；
   返工后全量回归 **1116 passed**（退出码 0）；`uv run ruff check src tests scripts` 为 All checks passed；
   `uv run quant account-verify paper1` 逐日一致；全量跑完后 `runs\live` 与 `alerts\` 没有新文件（T3 的修复成立）。
   返工前泄漏进真实 `alerts\alerts.jsonl` 的两行测试残渣已移出，留证在 `runs\test_artifact_alerts_20261123.jsonl`。
   注：本节数字是 `--collect-only` 与实际运行输出对过后写的；早前一轮口头汇报里的"186"是误读，以这里的 209 为准。

## 本轮仍然没有验证的事（不粉饰）

- **真机 QMT 一个字都没实测**：全部走 `tests/fake_xtquant.py`；四道闸门与 fail-closed 时段闸门只是"我们自己的代码"，
  柜台侧字段仍按 `review/U1_broker_api_facts.md` 的清单等人去核对（`channel_trace._payload_of` 里保留 `UNVERIFIED`）。
- **真实网络外发未验证**：本机没有端点。
- **计划任务注册留给用户**：脚本与文档就位，注册动作需要用户自己执行或明确同意。
- **本轮评审覆盖面比 R7 窄**：规格符合性由主 agent 自查（对照规格逐条 grep），测试质量由主 agent 自查
  （死断言、恒真断言、真实目录污染三类）。R9 的故障注入应当把 F1–F4 这几条"告警生产者"当成注入面来打，
  而不是只测正常路径。
