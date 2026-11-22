# R1 控制面评审

- 评审对象：提交 `a85404f`（快照 `D:\workspace\claude\quant-review\r1`），规格是 `docs/升级计划.md` 的「第 1 轮规格」。
- 复现用例：`review/tests_r1/`（5 个文件，54 条，全部断言「应当如此」，在 a85404f 下全部失败；另有一个变异检查用的插件）。运行：
  `cd <仓库根> && PYTHONPATH=src PYTHONUTF8=1 python -m pytest -q -p no:cacheprovider review/tests_r1`
- 现有测试：`tests/` 的 346 条（原有 322 + 这一轮 24）在快照里全部通过（341 条一次跑完，`test_end_to_end.py` 的 5 条单独跑）。
- 没有用任何真实行情；全部用例用合成行情。

严重程度：**A** 会让账本或回放出错 / **B** 会让流程卡住或误导用户 / **C** 文档规格与实现不符 / **D** 小问题。
「来源」一栏：实现 = 实现的缺陷；规格 = 实现照规格做了，规格本身有问题；旧 = 这一轮之前就有、这一轮把它暴露或写成了承诺。

## 一览

| 编号 | 级 | 来源 | 位置 | 一句话 | 用例（`review/tests_r1/`） |
| --- | --- | --- | --- | --- | --- |
| R1-01 | A | 规格+实现 | `daily.run_account` 141–149 | `validate` 关着时带着缺失的行情记了一天，数据补齐后重放必然不一致，账户停住，只能重新定基 | `test_r1_validate.py::test_day_booked_with_validate_off_still_replays_once_the_data_arrives`、`::test_validate_off_is_recorded_in_the_journal` |
| R1-02 | A | 规格+实现 | 同上 | `validate` 关着时，未确认的份额折算被绕过：价格已减半、份额没折算，净值 1.0314 → 0.5191 记进日志 | `test_r1_validate.py::test_unconfirmed_corporate_action_is_never_bypassed`、`::test_day_booked_before_the_split_was_confirmed_replays_afterwards` |
| R1-03 | B | 规格+实现 | `commands_account.account_reconfigure` 的 `--set` | 路径写错时悄悄新建一个没人读的键并回显「已调整」；**规格和命令帮助里原样给出的例子 `costs.fund.commission_min=0` 就是这种无效写法** | `test_r1_reconfigure.py::test_set_refuses_a_path_nobody_reads`（3 条） |
| R1-04 | B | 实现 | `ledger.reconfigure` 499–505 | 「构造得出来就接受」拦不住没法用的值：15 种写法被写进日志，之后账户报错停住，或带着荒唐参数照常记账 | `test_r1_reconfigure.py::test_set_refuses_values_that_cannot_work`（15 条） |
| R1-05 | B | 实现 | `daily.run_daily` 194、202–206；`daily.run_account` 158 | 一个账户出错会让所有账户都不处理：日志或 account.json 损坏、R1-04 那样的配置，三种情况都是整个 run-daily 崩掉 | `test_r1_flow.py::test_one_broken_account_does_not_stop_the_others`（2 条）、`::test_an_account_with_a_bad_reconfigure_does_not_stop_the_others` |
| R1-06 | B | 规格 | `ledger._step` 319–325、`daily.run_account` | 实盘 + `execution` 关：信号日照样产生委托、不出清单，下一个交易日就停住等 `fills-none`，退出码 1（之后每天如此是按代码推的） | `test_r1_flow.py::test_live_account_with_execution_off_is_not_stuck_the_next_day` |
| R1-07 | B | 规格 | `simulator._step` 193–199 | 实盘 + `signal` 关：旧委托没有东西来取代，永远挂着，每个交易日都要确认一次无成交 | `test_r1_flow.py::test_live_account_with_signal_off_does_not_need_a_confirmation_every_day` |
| R1-08 | B | 规格 | 同上 | 周五收盘后关掉 `signal`，周一照旧把调仓做完——「关掉量化、保留持仓」不成立 | `test_r1_flow.py::test_signal_off_right_after_a_signal_day_keeps_the_positions` |
| R1-09 | B | 规格 | `simulator._step` 167–174、193 | 暂停期间委托无限期存活：信号和执行关三周后只打开执行，三周前按当时资产算的委托立刻成交 | `test_r1_matching.py::test_order_does_not_survive_weeks_of_pause_and_then_execute` |
| R1-10 | B | 实现 | `daily.run_account` 156–171 | 账户开关关着（被跳过）的实盘账户仍然写出一张可执行的清单，清单上的交易日已经过去 | `test_r1_flow.py::test_disabled_live_account_gets_no_ticket` |
| R1-11 | B | 旧（规格写成了承诺） | `ledger.advance` + `_step` | 实盘账户在总开关关了两周后补不上：停在过去的第一个信号日，要为过去的每一天逐日确认，还写出一张日期在过去的清单 | `test_r1_flow.py::test_live_account_catches_up_after_the_master_switch_was_off` |
| R1-12 | B | 实现 | `commands_account.account_reconfigure` 266–282 | `--use-global-costs` 与 `--set costs.*` 同用时，`--set` 的值被悄悄丢掉，命令照样成功 | `test_r1_reconfigure.py::test_set_is_not_silently_dropped_when_combined_with_use_global` |
| R1-13 | B | 实现 | `control.parse` 111–114、`commands_control.show` | 手工编辑时账户名拼错（`[account.papre1]`）照单全收，`quant control` 里完全看不见这一段 | `test_r1_control_file.py::test_override_for_an_account_that_does_not_exist_is_reported` |
| R1-14 | C | 实现 | `daily.run_account` 144–147 | 规格要求 `validate` 关掉后日报顶部有醒目提示；实际只在当天恰好有错误被放过时才提示 | `test_r1_flow.py::test_validate_off_is_shown_in_the_report_even_on_a_clean_day` |
| R1-15 | C | 实现 | `docs/撮合规则.md` | 「唯一权威说明」没有写这两个开关对第 6、7、9 步的影响；系统里现在有两个都叫「总开关」的东西 | `test_r1_matching.py::test_rules_document_describes_the_switches` |
| R1-16 | C | 实现 | `tests/test_control.py` | 完成标准 3 没有被证明：让「撮合设定的调整完全不生效」，24 条测试仍然全过 | `mutation_sim_ignored.py`（变异检查，不是用例） |
| R1-17 | C | 实现 | `commands_account.run_daily` 86–91 | 规格说总开关关掉后「只在日志里记一行」，命令本身只打印到终端（取决于怎么读「日志」，见详述） | `test_r1_flow.py::test_master_off_leaves_a_line_in_the_log` |
| R1-18 | D | 实现 | `control._edit` 178–196 | `control set` 改不动好几种 `load` 认可的合法写法（段名带注释、点号键、内联表、带引号的键） | `test_r1_control_file.py::test_set_works_on_every_file_that_load_accepts`（5 条） |
| R1-19 | D | 实现 | `control._target` 165 | 中文名、带点的账户名，账户开关用命令改不了（段名没有加引号） | `test_r1_control_file.py::test_account_switch_can_be_set_for_any_legal_account_name`（4 条） |
| R1-20 | D | 实现 | `control.load` 127 | 带 BOM 的 control.toml 被判为不合法，所有命令报错 | `test_r1_control_file.py::test_file_saved_with_a_bom_is_accepted` |
| R1-21 | D | 实现 | `control.set_value` 205–229 | 两次 `control set` 交错时后写的盖掉先写的，留痕里两条都记着「已改」 | `test_r1_control_file.py::test_two_sets_at_the_same_time_do_not_lose_a_change` |
| R1-22 | D | 实现 | `control._edit` 194–195 | 补进 `[stages]` 的新键落在被注释掉的账户例子下面 | `test_r1_control_file.py::test_new_key_goes_next_to_the_other_keys_not_under_the_commented_example` |
| R1-23 | D | 实现 | `simulator._step` 167–174 | 执行关着的信号日：记录里写旧委托「顺延」，同一天它已经被新信号取代 | `test_r1_matching.py::test_record_does_not_call_an_order_deferred_when_it_was_replaced` |
| R1-24 | D | 实现 | `ledger.describe_changes`、`commands_account` | 标的池加一只，差异说明把整张证券表前后各打印一遍；历次调整没有任何命令或日报能看到；`--set` 穿过非表的值时是未捕获的异常 | `test_r1_reconfigure.py::test_universe_diff_names_only_what_changed`、`::test_reconfigure_history_can_be_seen_from_the_command_line`、`::test_set_into_a_non_table_fails_cleanly`（2 条） |
| R1-25 | D | 旧 | `report.build_report` 155–159 | 调成每日调仓后，日报抬头写「每月调仓」 | `test_r1_matching.py::test_report_header_names_the_frequency_after_reconfigure` |

## 逐条详述

### R1-01（A）validate 关着记下的日子，数据补齐后重放必然不一致

- **触发**：某只证券当天的行情没取到（或未确认）→ 校验报错 → 用户按提示把 `stages.validate` 关掉 → 当天记账 → 之后数据补齐。
- **后果**：`ledger.verify` 是「用现在的数据重算」。记账那天看到的是「这只证券没有行情」，补齐后看到的是有行情，
  当天的 `fingerprint` 一定不同（它覆盖标的池里每只证券，不只是持仓）；那天如果是信号日，选出来的证券也可能不同。
  用例里：2026-02-20（周五）缺 159915 的行情，记下的信号是 518880；补齐后重算是 159915。下一次 run-daily 报
  「回放核对不一致」，账户停住，退出码 1，只能 `account-rebase`。而日志里没有任何字段记下这一天是关着校验记的，
  事后只能看到「数据被改写了」，查不到真正原因。
- 现有测试 `test_validate_off_lets_the_account_through_with_a_notice` 在**同一份残缺数据**上断言 `verify == []`，
  所以看不到这个问题。`fetch` 和 `validate` 同时关着时更直接：每一天都是带着「全部没有行情」记的，恢复联网后全部对不上（这一条是推理，没有单独写用例）。
- **建议**：这个开关按现在的形态不该存在（见「对规格的异议」第 1 条）。如果要保留，至少：
  ① 把当天被放过的校验错误原样写进日志条目（例如 `controls.validate = false` 加错误列表）；
  ② 日报和 `quant control` 写明「这一天记的账在数据补齐后会对不上，需要重新定基」；
  ③ 只放过「不涉及本账户持仓、挂单的证券」的错误，其余照拦。

### R1-02（A）validate 关着时，未确认的除权除息被绕过

- **触发**：持仓证券当天有份额折算，行情已确认，折算记录状态还是 pending（`MarketData.load` 只装 `status == ok` 的事件），
  校验报「有 N 条除权除息记录未获确认」；`validate` 关着。
- **后果**：`_apply_actions` 看不到这个事件，持仓份额不变，而收盘价已经是折算后的。用例里 1 拆 2，
  净值 1.0314 → 0.5191 被记进日志；如果当天是信号日，委托数量按减半的总资产算。折算确认后重放得到
  份额 20400、净值 1.0222，与日志的 10200、0.5191 对不上（第二条用例）。
  规格里那句「只有已确认的行情才会进入计算这一点不变」在这里恰恰是出错的原因：已确认的价格进来了，配套的事件没进来。
- **建议**：除权除息未确认、交易日历有问题这两类错误，任何开关都不能放过。`own_errors` 应当分成「可放过」和「不可放过」两组。

### R1-03（B）--set 写错路径时悄悄新建没人读的键；规格自己的例子就是错的

- **触发**：`quant account-reconfigure paper1 --set costs.fund.commission_min=0 --reason ...`。这一行原样出现在
  `docs/升级计划.md` 第 88 行和命令的 `--set` 帮助文字里。费率实际在 `costs.fees.fund.commission_min`。
- **后果**：`target.setdefault(part, {})` 逐层新建，得到 `costs = {fees: …, fund: {commission_min: 0}}`；
  `costs_from_dict` 只读它认识的键，多出来的不报错。命令退出码 0，回显是：
  `已调整，2026-03-02 之后生效：` / `costs.fund.commission_min：（无） → 0`。
  日志里多了一条 config 记录，而新旧配置构造出来的费率对象完全相等（用例里做了比较）。回显里的「（无）」是唯一的线索。
  同类：`costs.slipage_rate=0.001`、`universe.benchmrk=…`。（`sim.*`、`strategy.*`、`costs.fees.<品种>.*` 写错会被拒绝，
  因为那几处是按关键字参数构造的。）考虑到上一个提交刚写了「建实盘账户前要确认的是最低佣金」，这正是马上要用的操作。
- **建议**：`--set` 只允许改已经存在的键（路径上每一层都必须已存在）；`reconfigure` 里再加一道：新配置转成对象再转回字典，
  与写进日志的内容不一致就拒绝。改掉规格和帮助里的例子。

### R1-04（B）「构造得出来」拦不住没法用的值

- **触发**：`--set` 的值用 `json.loads` 解析，解析不了的当字符串。`SimConfig`、`FeeSchedule`、`CostModel` 是不做检查的数据类，
  `EtfRotation` 只查 `lookback < 1`、`top_k < 1`。
- **后果**（15 条用例都是「命令成功、写进了日志」；之后把账户推进到合成行情的末尾，各自的结局如下）：
  - 几天之后报错停住（第一次撮合或第一个信号日，离改配置的动作已经有一段距离）：`sim.price_band=abc`、`=null`、
    `sim.dividend_lag=2.5`、`strategy.lookback=2.5`、`strategy.top_k=1.5`、`strategy.min_momentum=abc`、
    `costs.slippage_rate=-1`（除以零）、`costs.fees.fund.commission_rate=abc`。
  - 一路记账，没有任何报错：`sim.price_band=true`、`=NaN`、`=-0.5`、`sim.cash_buffer=5`、
    `costs.max_participation=0`、`costs.fees.fund.commission_min=-5`。这几项记出来的账具体错成什么样我没有逐个核对，
    只确认了它们被接受并且之后不报错。
  - `sim.dividend_lag=-3`：一路记账，到合成日历的倒数第 3 天才报 `IndexError`（往「未来」数交易日数到了日历外面）。
  - `.03`、`+0.03` 这类 JSON 语法不认的数字写法会走到「按字符串」那个分支，与 `abc` 同一条路（没有单独写用例）。
  - 全局文件的加载（`config.load_costs`）是有范围检查的，账户配置这条路没有。
- **建议**：给 `SimConfig`、`costs_from_dict` 加上与 `load_costs` 同等的类型和范围检查（建账也走这里）；`--set` 的值按目标键现有值的类型解析，
  类型不符直接拒绝；`reconfigure` 在接受之前用新配置在账户副本上试算下一个交易日。

### R1-05（B）一个账户出错，所有账户都不处理

三条路径，都是整个 `run-daily` 以未捕获的异常结束，没有日报，排在后面的账户没有推进：

1. `journal.jsonl` 最后一行不完整（写入时断电）：`run_daily` 第 194 行的 `data_universe` → `account_universe` → `config_timeline` →
   `_read_lines` 抛 `LedgerError`。第 202–206 行那个 `try`（注释写的正是「例如日志损坏：这个账户停住，其余账户照常」）在它后面，接不到。
   升级前这种情况同样会让整个流程崩掉（那时是在 `run_account` 里）；这一轮加的 `try` 本来是为它准备的，但 `data_universe`
   现在要读每个账户的日志，异常提前到了循环之前。
2. `account.json` 损坏：同一位置抛 `JSONDecodeError`，它也不是 `LedgerError`。
3. R1-04 里的 `sim.price_band=abc`：`run_account` 第 158 行 `make_ticket` → `build_ticket` → `order_limits` 抛 `TypeError`；
   `make_ticket` 外面只接 `CalendarError`，`run_daily` 只接 `LedgerError`。

- **建议**：`data_universe` 对每个账户单独容错（读不出来的账户先跳过、在结果里标为停住）；`run_daily` 的循环接所有异常并把账户标为需要处理；
  `make_ticket`、`build_report` 的异常同样落到 `result.halted`。

### R1-06 / R1-07 / R1-11（B）实盘账户在开关关着时被「等待成交」卡住

共同的根源：`ledger._step` 里「有挂单就必须有成交输入」这条规则不看当天有没有出过清单。

- **R1-06**，`execution` 关：信号日照常把委托写进账户，清单被挡住；下一个交易日 `NeedsFills`，退出码 1（用例到这里为止）。
  按代码，确认无成交之后委托仍然挂着，所以之后每个交易日都要再确认，下个信号日换一批委托后继续。
  实现与规格一致（规格写的是「账户仍然要有成交输入才往下走」），问题在规格，见「对规格的异议」第 3 条。
- **R1-07**，`signal` 关：周五出了清单，用户不做并关掉信号。用例里确认了周一无成交，账户前进一天后停在周二，
  同时又写出一张周二的可执行清单。委托被标为「实际没有成交完，其余顺延」继续挂着；信号关着就没有新信号来取代它，
  所以每个交易日都要再确认一次，没有尽头。系统里没有「撤掉挂着的委托」这个操作。
- **R1-11**，总开关关两周再打开：规格说「之后打开会把漏掉的交易日按顺序补上」。实盘账户补到那两周里的第一个信号日（过去的周五）
  产生委托，停在下一个交易日（过去的周一）等确认，并且写出一张 `tickets/2026-02-23.csv`——今天是 03-09。
  之后要对过去的每个交易日各执行一次 `fills-none --date …`（不带 `--date` 时默认是今天）。
  逐日确认这个机制是升级前就有的（计划任务停几天也会这样），但这一轮把「关掉再打开会自动补上」写成了开关的语义。
- **建议**：见「对规格的异议」第 2、3、4 条。最小的改法：实盘账户在「当天没有出过可执行的清单」的交易日，没有成交输入就按无成交记，
  并在当天记录里写明；判断依据必须落在日志里（例如日志条目记下 `ticket_issued`），重放才能得到同样的结果。

### R1-08 / R1-09（B）signal 关不等于「持仓不动」；暂停期间委托无限期存活

- **R1-08**：规格表里 `stages.signal` 一行同时写了「执行已有的委托」和「（持仓不动）」。周五收盘后关掉信号，周一照旧执行周五的委托，
  用例里持仓从 159915 换成了 518880。日报顶部的提示自己也是矛盾的：「持仓保持不动（已有的委托照常执行）」。
  现有测试 `test_signal_off_keeps_booking_but_creates_no_orders` 选在周一收盘后关开关，委托已经执行完，所以断言「持仓一直没动」能过。
- **R1-09**：要让持仓真的不动，只能把 `signal` 和 `execution` 都关掉。这时委托原样挂着，而撮合规则第 4 节的前提
  「下一个信号日到来时，旧委托被新信号取代」不再成立。用例里 02-20 生成的买单在 03-16 执行开关一打开就成交了 8700 份，
  数量是按三周半之前的总资产和收盘价算的，买的是三周半之前排第一的那只。
  按代码，只关 `signal` 时因为高开被挡住的买单同样会无限期每天重试（没有写用例）。执行关着时第 7 步「清理没有成交完的买单」被整个跳过。
- **建议**：`signal` 关掉的第一个交易日就把挂着的委托撤掉（记一条「信号开关关闭，委托撤销」），这才是「关掉量化、保留持仓」；
  或者给委托一个有效期（不超过一个调仓周期），过期作废。二者择一并写进撮合规则。

### R1-10（B）被跳过的实盘账户仍然出清单

- **触发**：实盘账户挂着委托，`[account.live] enabled = false`（或 `stages.advance = false`）。
- **后果**：`run_account` 把结果标为 `skipped`，但后面的 `make_ticket` 不看这个标记；`skipped` 不是 `halted`，清单没有被挡，
  `write_ticket` 照写。用例里一周之后仍然写出 `tickets/2026-02-23.csv`。按代码，同一张清单也会传给日报（没有去核对日报的内容）。
- **建议**：`skipped` 时不做清单（或挡住并写明「账户已暂停」）；清单的交易日早于今天时一律不写文件。

### R1-12（B）--use-global-costs 与 --set costs.* 同用

`--set` 在第 266–278 行先处理，第 279–282 行再把整段换成全局文件的内容，`--set` 的值没了，命令成功，回显里只是少一行。
`--use-global-universe` 与 `--set universe.*` 同理。建议：先换全局再应用 `--set`，或者同用时报错。

### R1-13（B）账户名拼错的覆盖段不报错也看不见

`control set --account` 会检查账户是否存在，手工编辑不检查。`[account.papre1] enabled = false` 解析通过，
`quant control` 的账户表只列真实存在的账户，这一段在任何输出里都不出现；用户以为 paper1 停了，它照常记账。
规格的原话是「值不合法时所有命令报错退出，不带着猜测运行」。建议：`quant control` 和 `run-daily` 对没有对应账户的段给出提醒（不宜直接报错，
账户可能是先配开关后建的）。

### R1-14（C）validate 关着时日报的提示

`run_account` 只在 `own_errors` 非空时追加提示。数据正常的日子，日报里看不出这道闸是关着的；终端里有一行黄字，但计划任务的输出没人看。
关了忘记打开，要等到某天真的带着坏数据记了账（R1-01）才会知道。`signal`、`execution` 关着时是每天都提示的，应当一致。

### R1-15（C）撮合规则文档没有跟上

- `docs/撮合规则.md` 开头写它是「一个交易日怎么算」的唯一权威说明。这一轮改了 `Simulator.step`：执行关着时跳过第 6、7 步，
  信号关着时跳过第 9 步并且旧委托不再被取代。文档一个字没改，`git diff baseline-before-upgrade HEAD -- docs` 只有升级计划一个文件。
- 文档第 5 节的「总开关关掉……就确认无成交」指的是 `config/risk.toml` 的 `trading_enabled`。现在 `config/control.toml` 的
  `master.enabled` 也叫「总开关」，两处的提示都以「总开关处于关闭状态」开头，只靠括号里的文件名区分，语义完全不同（一个是不出清单但照常记账，一个是什么都不做）。
  `quant control` 不显示 `trading_enabled`，于是可能出现「控制面全开、却不出清单」而在控制面上查不到原因（按代码推的，没有写用例）。
- `ledger.py` 模块开头的说明仍然写着「account.json……之后不改……要用新的设定就另建一个账户」。
- `docs/操作手册.md` 没有提 `quant control` 和 `account-reconfigure`（第 10 轮有「文档重写」，但撮合规则这一份不能等）。

### R1-16（C）完成标准 3 没有被测试证明

- 标准：「中途调整费率、频率、撮合设定各一次，重放跨过调整点一致；用旧配置重放会对不上（证明调整确实生效了）」。
- 变异检查：`review/tests_r1/mutation_sim_ignored.py` 把 `ledger.make_simulator` 换成「永远用建账时的 sim」，也就是撮合设定的调整完全不生效。
  `tests/test_control.py` **24 条全部通过**。原因：推进和重放走同一段代码，`verify == []` 对任何「两边一起错」的实现都成立；
  `_differs_without_reconfigure` 一次去掉全部三条标记，只断言最早的差异在第一条标记之后，费率那一条就足以让它通过。
- `test_reconfigure_takes_effect_after_the_last_booked_day` 里的注释写着「用『一直是旧配置』重放会对不上：证明调整确实生效了」，
  下面两行断言的只是时间线里有这条记录。
- 同一文件里 `test_execution_off_defers_orders_in_paper_and_blocks_tickets_in_live` 最后两行是同一句断言写了两遍，实盘部分没有往后走一天（R1-06）。
- **建议**：每一类调整各写一条「只去掉这一条标记，最早的差异恰好出现在它生效之后」的测试；再加一条断言具体数值的（例如调高 `cash_buffer` 之后下一个信号日的买入数量）。

### R1-17（C）总开关关着时「在日志里记一行」

命令只 `console.print`。经 `scripts/run_daily.ps1` 运行时终端输出被重定向到 `logs/daily/run_*.log`，那一行在文件里，
按这个读法规格是满足的；手工执行时什么都没留下，也没有日报。退出码是 0，计划任务会一直显示成功。
建议在 `logs/` 下追加一条结构化记录，并让 `quant control` 显示「总开关已关闭 N 天、账户落后 M 个交易日」。

### R1-18 ~ R1-22（D）control.toml 的改写

- **R1-18**：`_edit` 只认「整行恰好是 `[stages]`」和「不带引号的键名」。以下写法 `load` 认可，`control set` 却报「改写失败，文件没有动」：
  `[stages]  # 注释`、`[ stages ]`、`stages.signal = true`、`stages = { signal = true }`、`"signal" = true`。
  文件确实没被动（先在内存里解析通过才落盘，这一点做对了），但报错文字是解析器的原话（`Cannot declare ('stages',) twice`），看不出该怎么办。
  建议报错时直接说「这个文件的写法命令改不了，请手工改第 N 行」，或者把段名匹配放宽到去掉行尾注释和空格。
- **R1-19**：`ledger.account_dir` 允许中文名和带点的名字；`_target` 生成的段名是 `account.<名字>`，不加引号。
  中文名得到不合法的 TOML；`etf.v2` 被拆成 `account.etf.v2`，报「[account.etf] 里只能有……」。建议名字不是裸键时加引号，并且匹配已有的带引号的段。
- **R1-20**：`tomllib` 不接受 BOM。Windows 上「UTF-8 带 BOM」另存一次，所有命令都报「不是合法的 TOML：Invalid statement (at line 1, column 1)」。
  建议读的时候去掉 BOM。
- **R1-21**：`set_value` 是「读 → 改 → 写回」，没有锁，临时文件名也是固定的 `.part`。用例用「一次调用读完之后、写回之前插入另一次完整调用」复现：
  留痕里 `signal`、`execution` 两条都是 false，文件里 `execution` 仍是 true。个人使用时撞上的机会很小，但留痕与文件不一致正是留痕要防的事。
  建议套一把与账户锁同样做法的文件锁。
- **R1-22**：段里缺的键补在「段内最后一个非空行」之后，而模板里 `[stages]` 的段尾是被注释掉的 `[account.paper1]` 例子，
  新的一行落在 `# execution = true  # 这个账户是否执行委托` 下面。结果是对的，看上去像账户例子的一部分。建议补在段内最后一个键值行之后。
- 另：`account = 1`、`master = 1`、`stages = 1` 这三种写法抛的是 `AttributeError` / `TypeError` 而不是 `ControlError`，命令以一屏调用栈结束（没有写用例）。

### R1-23 ~ R1-25（D）

- **R1-23**：执行关着的信号日，`rejected` 里先写了旧委托「执行开关关闭，今天不撮合，顺延」，随后第 196 行 `account.pending` 被新信号整个替换。
  记录说顺延，账户状态里已经没有这笔委托。
- **R1-24**：`_flatten` 不展开列表，`universe.instruments` 整体当一个值比较，加一只证券就把整张表前后各打印一遍（也原样写进日志的 `diff`）；
  `ledger.config_marks` 在 `src/` 里没有调用方，`account-status` 和日报都不显示调整历史；
  `--set sim.price_band.x=1`、`--set universe.instruments.0.t0=true` 抛未捕获的 `TypeError` / `AttributeError`。
- **R1-25**：日报抬头是 `'每周' if frequency == 'weekly' else '每月'`，每日调仓显示成「每月调仓」。升级前建一个每日调仓的账户也会这样；
  这一轮的 `--frequency daily` 让它更容易遇到。

## 对规格的异议

1. **`stages.validate` 这个开关按现在的定义不该有。** 规格把它归为「不改变账面」的一类（只有 `signal`、`execution` 逐日记进日志），
   并且用「只有已确认的行情才会进入计算这一点不变」来说明它是安全的。两条都不成立：带着残缺数据记下的一天，重放时用的是补齐后的数据，
   必然对不上（R1-01）；未确认的除权除息被放过时，进入计算的全是已确认的价格，账却是错的（R1-02）。
   这个系统的核心保证是「日志可重放」，而这个开关的唯一用途就是在数据不完整时记账，两者直接冲突。
   建议改成下面之一：① 去掉，数据有问题就等数据；② 只允许放过与本账户持仓、挂单无关的证券的错误；
   ③ 保留，但把它当作会改变账面的开关：逐日记进日志，并且那一天自动成为一个需要人确认的定基点。

2. **`stages.signal` 一行自相矛盾。**「执行已有的委托」和「持仓不动」不能同时成立（R1-08）。用户说的是「关掉量化、保留持仓」，
   应当以持仓不动为准：信号关掉后的第一个交易日撤掉挂着的委托。这同时解决 R1-07（实盘账户每天确认）和 R1-09（委托无限期存活）。
   如果确实想要「把已经发出的调仓做完再停」，那是另一个选项，应当单独命名。

3. **`stages.execution` 对实盘的定义会把用户卡住（任务书里点名问的这一条）。**「不出清单；账户仍然要有成交输入才往下走」的结果是：
   系统不告诉用户该下什么单，却每天要求用户报告下单的结果（R1-06）。更不容易卡死的做法：
   - 实盘账户在执行关着、当天又没有成交输入时，按「无成交」记，并在当天记录里写明「执行开关关闭，按无成交处理」。
     重放时依据的是日志里记的 `controls.execution` 和 `inputs.fills`，结果是确定的。用户如果自己下了单，照常导入成交即可。
   - 这个开关与 `config/risk.toml` 的 `trading_enabled` 做的是同一件事（不出清单、照常记账），应当合并成一个，
     否则有两处要查，还有两个「总开关」（R1-15）。

4. **「补跑时用补跑那一刻的开关」让总开关对模拟盘等于什么都没发生。** 规格写的是「账户停在原处，之后打开会把漏掉的交易日按顺序补上」，
   升级计划里也写了「模拟盘晚几天处理，结果与当天处理完全相同」。也就是说：把总开关关两周再打开，模拟盘的日志里那两周照常调仓、照常成交，
   看不出曾经关过。它是「暂停处理」，不是「暂停交易」。用户提的需求是「量化的开启关闭」，他多半以为关掉的那两周没有交易。
   反过来，今天把 `signal` 关掉，会连带作用到还没补跑的过去几天。建议至少二选一并写明：
   ① 明确它只是暂停处理，在 `quant control` 和补跑时的输出里写出「正在用现在的开关补跑 N 个交易日」；
   ② 账户被停住的那些天在补跑时按 `signal = false`、`execution = false` 记（需要在日志里留下停住的起止日期）。
   实盘账户则根本补不上（R1-11）。

5. **`account-reconfigure` 的生效日。**「从账户已处理到的那一天之后生效」在账户落后时等于往回生效：账户停在两周前，今天调费率，
   补跑的那两周全部按新费率算。建议加 `--from 日期`（不早于已处理到的那一天之后），账户落后时不带这个参数就拒绝。
   另外规格没有说调整时挂着的委托怎么办：现在是按旧配置生成、按新配置的限价和费率执行，应当写明。

6. **「构造不出来就拒绝」这条验收线太低。** 它只对做了参数检查的构造函数有意义（R1-03、R1-04）。应当写成「新配置逐项通过类型和范围检查，
   并且写进日志的内容与实际生效的对象一一对应」。规格里的例子 `--set costs.fund.commission_min=0` 本身要改。

7. **退出码。** 计划任务靠退出码判断要不要人处理。现在：总开关关着是 0；账户被跳过是 0；`validate` 关着并且当天确实放过了错误也是 0。
   这三种都是「没有按正常方式运行」，长期处于其中任何一种都不会有任何提醒。建议用一个单独的退出码（或者在 `logs/` 下留一条状态记录）表示
   「按开关的设定没有完整运行」。

8. **「值不合法时所有命令报错退出」与实现不符，但应当改的是规格。** 只有 `run-daily` 和 `control` 两组命令读控制面；
   `fills-import`、`account-verify` 等不读。让一个写错的开关文件挡住导入成交并不合理，规格改成「读控制面的命令」即可。

9. **完成标准 2、3 用 `verify == []` 来证明正确性是不够的。** 推进和重放是同一段代码，任何「两边一起错」的实现都能通过（R1-16）。
   标准里应当要求对具体数值的断言。

## 只有推理、没有复现的

- `fetch` 与 `validate` 同时关着：每一天都带着「全部没有行情」记账，恢复联网后全部对不上。与 R1-01 同一个机制。
- `run_account` 在拿账户锁之前就加载了行情（`load_market` 用的是当时的标的池并集）。如果恰好在加载之后、推进之前执行了一次
  加证券的 `account-reconfigure`，新证券在这次推进里没有行情，会被当作停牌记进去。窗口很窄。
- 总开关关着时连数据也不更新。如果某个来源只提供最近一段时间的数据，长时间关闭之后可能补不齐；我没有联网，无法判断是否存在这样的来源。
- `control set` 先替换文件、后追加留痕。追加失败（磁盘满、文件被占用）时开关已经改了而没有留痕。
  另外把开关设成它已有的值也会追加一条 `old == new` 的记录。
- 在 Windows 上 `Path.write_text` 会把换行写成 CRLF，原本是 LF 的文件被 `control set` 改一次之后换行符会变。不影响解析。
- 日报顶部的开关提示取的是现在的开关，不是日报所显示的那一天日志里记的开关；用 `--date` 重出旧日报时两者可能不同。
- `execution-stats` 用现在的费率假设去对照全部历史成交，中途调过滑点假设的账户，对照的基准不是当时的。
- 报告正文里注明「按代码」的几处（R1-06 之后每天都要确认、R1-09 只关信号时的买单、R1-10 的日报、R1-15 的 `trading_enabled`）。

## 查过、没有发现问题的

- **重放一致性（开关）**：`controls` 字段缺失或只有一部分时按「打开」补齐；重放用的是日志里记的值，与现在的开关无关；
  补跑多天时这次运行用的是同一组开关，并且如实记进每一天。开关开开关关之后 `verify` 一致（现有测试 + 自己另跑）。
- **重放一致性（配置）**：账户还没开始记账时调整（`after` 为空，从起始日生效）；同一天调整两次（后一条生效）；
  重新定基 → 连调两次 → 关着执行推进 → 再定基 → 再推进，`verify` 结果为空。临时脚本跑的，没有留成用例。
- **调整标的池**：移出一只没有持仓的证券之后，旧证券的行情仍然被加载；经命令行 `run-daily` 推进 30 个交易日后 `account-verify` 报 41 天全部一致。
- **执行关着时遇到份额折算**：挂着的买单数量随折算从 9100 变成 18200，打开后正常成交，`verify` 一致。
- **`_edit`**（读代码 + 现有测试）：行尾注释保留；`true#注释` 这种贴着写的也保留；别的段里的同名键不受影响；文件末尾没有换行、
  段内有空行、被注释掉的同名段，结果都正确。改写后解析不过时确实没有写文件（先在内存里验证再落盘，经临时文件替换）。
- **`--set` 写错键名**：`sim.*`、`strategy.*`、`costs.fees.<品种>.*` 下写错会被拒绝（现有测试覆盖了 `sim`，其余是读代码）。
  标的池里移出有持仓或挂单的证券会被拒绝（现有测试）。
- **只有 `run-daily` 会推进账户**：没有别的命令能绕过开关去记账。
- **回测路径**：`allow_execution` 默认打开，回测引擎没有改动。
- **现有测试**：346 条在快照里全部通过，`tests/` 下原有的文件这一轮一个都没有改。对原有 322 条我只做了检索
  （哪些旧测试调用了这一轮改过的函数：只有 `test_review_b.py` 里对 `data_universe` 的一处，语义没变），没有逐条去读，
  所以「没有测的东西变了而断言没变的」这个结论只到检索的程度。这一轮新增的 24 条里的问题见 R1-16。

## 没有看的部分

- `paper1` 的真实日志是否重放一致（完成标准 5 的后半句）：它在主目录的 `data/` 下，按要求没有碰。
- 这次提交里的 `review/U1_broker_api_facts.md`、`U2_peer_survey.md`、`U3_*`（三路调研的产出，不属于控制面）。
- `report.py` 除顶部提示和抬头以外的部分、`ticket.py` 的内部算法、数据抓取与清洗层、`scripts/register_task.ps1`。
- 两个真实进程同时执行 `control set`（R1-21 是在单进程里模拟的交错）。
- 联网的任何行为（`stages.fetch` 只看了开关怎么传递，没有验证抓取本身）。
- R1-04 里「照常记账、没有报错」的那 6 个值各自把账记成了什么样。
