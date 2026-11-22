# R2 评审：策略框架与调仓频率（提交 98be4f6）

评审对象：`docs/升级计划.md`「第 2 轮规格」与 `git diff HEAD~1 HEAD -- src tests`。
工作副本：`D:\workspace\claude\quant-review\r2`（固定在 98be4f6）。复现用例在 `review/tests_r2/`：

```
cd /d/workspace/claude/quant-review/r2
PYTHONPATH=src PYTHONUTF8=1 /d/workspace/claude/quant/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider review/tests_r2
```

`test_r2_equivalence.py`（与升级前的差分测试）和 `test_r2_checks.py`（查过没问题的地方留下的检查）应当通过，也确实通过；
其余每条用例断言「应当如此」的行为，在 98be4f6 上失败。副本在主目录 `review/tests_r2/`。
全部用例只用合成行情和合成日历；用到 2024、2025 年的地方只有日历上的日期，没有任何行情。
最后一次整目录运行：41 条失败、20 条通过，耗时约 10 分钟（当时机器上还有别的任务；慢的是两份应当通过的文件，
只看失败的那些可以加 `--deselect review/tests_r2/test_r2_equivalence.py --deselect review/tests_r2/test_r2_checks.py`）。

严重程度：**①** 会让信号、账本或回放出错 / **②** 会让流程卡住或误导用户 / **③** 规格与实现不符 / **④** 小问题。
「规格异议」表示实现照规格做了，但规格本身的决定有问题；括号里是一旦触发时的后果档次。

## 一、一览表

结论先说：**没有发现「实现在规格之内」会让信号、账本或回放出错的缺陷。** 默认参数的 rotation 与升级前逐位等价（我补了差分测试）；
新参数任意叠加时权重都合理、可截断、可重放。①档的三条都出在规格本身的决定上；实现层面最重的是②档的三条。

| 编号 | 严重程度 | 位置 | 一句话 | 用例（`review/tests_r2/`） |
| --- | --- | --- | --- | --- |
| S3 | 规格异议（①） | `data/calendar.py:117-135` | 已公布的本周/本月开市安排事后变更（如 2020-01-31 临时休市）时，过去日期「是不是信号日」的答案改变：重放对不上、当月漏一次调仓 | `test_r2_schedule.py::test_s3_replay_survives_a_change_in_the_announced_calendar` |
| S3b | 规格异议（①） | `data/calendar.py:150-156`、`strategy/schedule.py:57` | `every:N` 用「整个日历里的序号」：追加新年份不变，但历史上任何一天被增删，之后所有信号日整体平移 | `test_r2_schedule.py::test_s3b_every_n_keeps_its_days_when_an_old_calendar_day_is_corrected` |
| S2 | 规格异议（①） | `strategy/schedule.py:45-49` | `biweekly` 算数的那一周整周休市（2024 年春节周就是）时，连续 28 天没有信号 | `test_r2_schedule.py::test_s2_biweekly_does_not_skip_four_weeks_when_its_week_is_fully_closed` |
| P1 | ② | `strategy/etf_rotation.py:69-83`、`ops/params.py:15` | `trend_ma=60.5`、`hold_rank=2.5`、`min_momentum=null/NaN` 等能建成账户；之后推进报 `TypeError`，日报的排名表把整次 `run-daily` 带倒 | `test_r2_rotation.py::test_p1a_…`、`test_p1b_…`、`test_p1c_…`、`test_p1d_…`；`test_r2_cli.py::test_c5_…` |
| S1 | ② | `strategy/schedule.py:36`、`ops/commands_research.py:127-145` | 日历覆盖不到的日子被回答成「不是信号日」（升级前是报错）；`quant schedule` 跨年时悄悄截断，或在年末整条失败 | `test_r2_schedule.py::test_s1a_…`、`test_s1b_…`、`test_s1c_…` |
| P3 | ② | `ops/report.py:135-151` | 日报排名表按 `scores` 画：兜底品种拿到的权重不显示；没有证券合格（全部给兜底）时整段消失 | `test_r2_rotation.py::test_p3a_…`、`test_p3b_…`、`test_p3c_…` |
| C1 | ③ | `ops/commands_account.py:246`、`docs/升级计划.md:88` | 帮助和第 1 轮规格里的例子 `--set costs.fund.commission_min=0` 现在被拒绝（正确路径是 `costs.fees.fund.…`） | `test_r2_cli.py::test_c1_the_example_in_the_help_text_works` |
| C2 | ③ | `ops/commands_account.py:273-291` | `account-reconfigure` 没有删键的办法，策略类型换不了（旧参数残留 → 被拒绝，不会被悄悄忽略） | `test_r2_cli.py::test_c2_reconfigure_can_switch_the_strategy_type` |
| C3 | ③ | `config.py:219-227` | `costs_from_dict` 只查「不小于 0」：佣金率 2.5、印花税 0.5、`NaN` 都通过，与 `load_costs` 的范围不一致 | `test_r2_cli.py::test_c3_…`（4 组） |
| T1 | ③ | `tests/test_strategies.py` | 完成标准 2、4、6 和 1 的一部分没有被测试真正检验：「与升级前相同」比的是新类对新类；`fixed` 的场景里一次再平衡都没发生；`backtest` 没有测试 | `test_r2_rotation.py::test_p4_fixed_actually_rebalances_in_the_acceptance_scenario` |
| O5 | 规格异议 | `strategy/etf_rotation.py:198-206` | `inverse_vol`：一只算不出波动率就全体退回等权（权重突变、无记录）；单只权重没有上限 | `test_r2_rotation.py::test_o5_…` |
| O6 | 规格异议 | `backtest/simulator.py:533` | 默认 `rebalance_band = 0.05` 下，`fixed` 和 `inverse_vol` 的「按频率再平衡」大多不发生 | 同 T1 的 `test_p4_…` |
| O7 | 规格异议 | `ops/params.py:59-61` | 默认频率因类型而异（weekly / monthly）且不写进账户配置 | `test_r2_cli.py::test_c6_…` |
| O8 | 规格异议 | 规格「策略类型」一节 | `trend_ma`（N 根行情、含当天）和 `fallback`（参与排名、兜底时不受过滤）的语义没有写明 | — |
| S4 | 规格异议（④） | `strategy/schedule.py:40-44` | `weekly:N`：那一周 N 之前全休就整周没有信号，即使后半周开市 | `test_r2_schedule.py::test_s4_…` |
| C4 | ④ | `ops/commands_account.py:61` | `-P lookback=… -P top_k=…` 不算「写明了」；`backtest` 不带参数也跑并记试验日志 | `test_r2_cli.py::test_c4_…`、`test_c6_…` |
| P2 | ④ | `strategy/etf_rotation.py:69-87` | 多周期 `lookback` 不排序、不去重：`[20,60]` ≠ `[60,20]`，`[20,20,60]` 被接受 | `test_r2_rotation.py::test_p2_…` |
| S5 | ④ | `strategy/schedule.py:76-90` | `weekly:`、`weekly: 3`、`every:1_0` 等写法被接受；`every:N` 没有上限 | `test_r2_schedule.py::test_s5_…`（6 组） |
| S6 | ④ | `strategy/schedule.py:44、49` | `weekly` 只看到周五、`biweekly` 看到周日，两者对「一周」的范围不一致（现实中碰不到） | `test_r2_schedule.py::test_s6_…` |

用例合计 61 条：41 条失败（上表），20 条通过（`test_r2_equivalence.py` 11 条差分、`test_r2_checks.py` 9 条检查，对应第五节）。

## 二、逐条详述

### S1 ②　日历覆盖不到的日子，一律被回答成「不是信号日」；`quant schedule` 跨年时要么悄悄截断、要么整条失败

位置：`src/quant/strategy/schedule.py:36`（`if not calendar.is_trading_day(...): return False`）、`src/quant/ops/commands_research.py:127-145`。
用例：`test_r2_schedule.py::test_s1a_…`、`test_s1b_…`、`test_s1c_…`。

触发条件与后果：

1. 升级前 `weekly`/`monthly` 走 `calendar._covered(day)`，问到日历之后（或之前）的日子会抛 `CalendarError`「交易日历只到 …，需要更新」。
   现在 `Schedule.is_signal_day` 第一步就用 `is_trading_day` 把日历之外的日子判成 False，八种写法都是如此。
   这是相对升级前的行为退化（差分测试里只好把这类日子排除在比较范围之外）。
   每日流程里 `Simulator` 的日子取自 `market.trading_days`，与 `calendar.load()` 是同一份，所以生产路径上暂时碰不到；
   碰得到的是 `quant schedule` 和任何直接调用 `schedule.signal_days` 的代码。
2. `quant schedule` 的默认区间是「今天起 60 天」。日历只排到当年年底，所以每年 11 月 2 日以后不带 `--to` 运行必然跨年。
   跨出去的部分悄悄没有信号日，表头照样写「共 N 个信号日」——分不清 1 月是「没有信号日」还是「日历还没有」。
   `--from 2027-02-01 --to 2027-03-31`（日历到 2026-12-31）输出「共 0 个信号日」、退出码 0。
3. 12 月 31 日落在周一到周三的年份（2024、2025、2029、2030），`weekly`/`biweekly`/部分 `weekly:N` 在日历的最后一天需要下一年的日历，
   `is_last_trading_day_until` 抛 `CalendarError`。`quant schedule` 把它当成整条命令的错误：退出码 1，
   连 12 月里早就确定的信号日都不列（用例 s1c：2025 年的日历，`--from 2025-12-01 --to 2026-01-31`）。
   这条命令的用途正是「改频率之前先看一眼」，年底恰好是最需要看的时候。

建议：
- `Schedule.is_signal_day` 对 `stamp > calendar.load().max()`（以及早于第一天）的日子抛 `CalendarError`，恢复升级前的行为；「不是交易日」只对日历范围内的日子回答 False。
- `quant schedule`：区间超出日历时把 `--to` 截到日历最后一天并在表下注明「交易日历只到 X，之后的没有列出」；逐日判断时捕获 `CalendarError`，把那一天列成「需要下一年的日历才能确定」而不是整条失败。

### S2 规格异议（①：少一次调仓）　`biweekly` 的那一周整周休市时，连续四周没有信号

位置：`schedule.py:45-49`；规格表格 `biweekly` 一行。用例：`test_s2_biweekly_does_not_skip_four_weeks_…`。

按 1990-01-01 起算，周序为偶数的周才算数。A 股多数年份有一个整周休市（春节那一周最常见，国庆有时也是），落在偶数周的概率一半。
2024 年春节（2 月 12–16 日）正好是偶数周（第 1780 周）：信号日序列是 01-19、02-02、**03-01**、03-15，中间隔 28 天。
2026 年的春节周（2 月 16–20 日）是奇数周，今年碰不上，所以现有测试看不出来；`tests/test_strategies.py` 里
「相邻两个信号日相隔 11 到 16 天」的断言只在 4–6 月这段没有整周休市的区间里成立。

「跨年时周序是否连续」没有问题：周序是 `(周一 − 1990-01-01).days // 7`，与年份无关。

建议（任选其一并写进规格）：算数的那一周没有交易日时，顺延到下一周的最后一个交易日（之后仍按原来的奇偶）；
或者改成「每隔 10 个交易日」这类按交易日数的定义。无论选哪个，在测试里放一条跨整周休市的手算例子。

### S3 规格异议（①：回放对不上、漏掉一次月度调仓）　「已公布的本周、本月剩余开市安排」之后变了，过去日期的答案跟着变

位置：`calendar.py:117-135`（`is_last_trading_day_until`）；规格「同一天无论哪一年去问，答案相同」。用例：`test_s3_replay_survives_a_change_in_the_announced_calendar`。

`weekly`、`weekly:N`、`biweekly`、`monthly`、`quarterly` 都要看「今天之后、本周/本月之内日历里还有没有交易日」。
这部分是事先公布的安排，公布之后是可能变的：2020 年春节假期延长，原定开市的 1 月 31 日（周五）临时休市。
用例照这个形态构造：1 月 28 日处理时日历里 29、30 日还开市 → 28 日不是 `monthly` 的信号日，日志里 `signal = null`；
日历更新、去掉 29、30 日之后重放，28 日成了当月最后一个交易日，重算出一笔买单，`verify` 报三处不一致（第一处是 `orders`：日志里为空，重算得到一笔买单），
每日流程从此停在「回放核对不一致」，只能 `account-rebase`。实际效果上这个月也没有调仓（当时不是信号日，事后也补不回来）。

升级前 `weekly`/`monthly` 已经有这个性质，不是本轮引入的；但本轮把它写成了规格里的一句保证，并且新增的五种写法都依赖它。

建议：把「当天是否信号日」的判断结果记进当天的日志条目（例如 `record.signal_day: true/false`），重放时用日志里的值、
只在不一致时给出**提醒**而不是当成账本错误；规格那句话改成「答案只取决于当天及以前的日历，加上当时已公布的本周、本月安排；
安排事后变更时，以当时的判断为准」。

### S3b 规格异议（①：信号日整体平移）　`every:N` 的序号取自「整个日历」，历史上任何一天的增删都会让之后所有信号日漂移

位置：`calendar.py:150-156`、`schedule.py:57-58`。用例：`test_s3b_every_n_keeps_its_days_when_an_old_calendar_day_is_corrected`。

逐项核对「日历变动之后过去日期的答案变不变」：

| 日历怎么变 | `daily` | `weekly*`/`biweekly`/`monthly`/`quarterly` | `monthly:N` | `every:N` |
| --- | --- | --- | --- | --- |
| 末尾追加新的一年 | 不变 | 不变（原来抛 `CalendarError` 的最后一天变成有答案） | 不变 | **不变**（用例里验证了） |
| 当天之后、本周/本月之内的日子被增删 | 不变 | **变**（S3） | 不变 | 不变 |
| 当天之前、本月之内的日子被增删 | 不变 | 不变 | **变** | **变** |
| 更早的任何一天被增删（两个来源重新对账后的更正） | 不变 | 不变 | 不变 | **变：之后每一天的序号都差 1** |

`every:N` 是唯一一个「三十多年前的一处更正会改变今天答案」的写法。`reconcile` 对两个来源重叠区间之外的日子取并集，
任何一方在早年多给或少给一天都会被接受，不报错。用例里从 2025–2026 的日历中去掉一个本来就不该是交易日的元旦，
2026 年 4 月的 `every:5` 信号日从 4 月 1、8、15…日整体挪到 2、9、16…日；已有账户的重放从第一个受影响的信号日起对不上。
另外，测试夹具 `quant_home` 的日历从 2025-01-01 起，真实日历从 1990-12-19 起：同一个 `every:5` 在测试里和生产里落在不同的日子，
用测试日历手算出来的信号日不能拿去和真实账户对照。

建议：序号改成「自某个固定日期（例如 2010-01-04）起的第几个交易日」，并在日历不覆盖这个起点时报错；
同时在 `calendar.refresh` 里对「已有日历的历史部分被改动」给出明确的告警（列出增删的日子），而不是悄悄换掉文件。
配合 S3 的建议（把是否信号日记进日志），历史更正就只影响将来、不影响回放。

### S4 规格异议（④）　`weekly:N`：那一周 N 之前全休时整周没有信号，即使当周后半段开市

位置：`schedule.py:40-44`；规格表格 `weekly:1 … weekly:5` 一行。用例：`test_s4_weekly_n_still_trades_in_a_week_that_opens_late`。

2026 年国庆（10 月 1–7 日休市，8、9 日开市）：`weekly:3` 在 9 月 30 日之后的下一个信号日是 10 月 14 日。
`weekly:1` 更常见：清明、端午、中秋、元旦经常把周一放掉，每次都少一个信号日（仓库自己的测试把这个行为写成了断言）。
规格的说法是自洽的，但「周一休市就整周不调」多半不是用户想要的；`weekly:1` 一年会少 4–6 次。
建议：当周不晚于 N 的日子全休时，取当周第一个交易日；或者至少在 `quant schedule` 的输出里把「这一周没有信号日」单列出来。

### P1 ②　新参数的类型没有查全：写错的数字能建成账户，之后推进或出日报时才崩，并且会带倒整次 `run-daily`

位置：`etf_rotation.py:69-83`（构造函数的校验）、`ops/params.py:15-20`（`json.loads` 认 `NaN`、`Infinity`、小数）。
用例：`test_r2_rotation.py::test_p1a_…`（7 组）、`test_p1b_…`（3 组）、`test_p1c_…`、`test_p1d_…`；`test_r2_cli.py::test_c5_…`。

| 写法 | 建账/构造时 | 之后 |
| --- | --- | --- |
| `-P trend_ma=60.5` | 通过 | 第一个信号日 `.tail(60.5)` 抛 `TypeError: cannot do positional indexing …` |
| `-P hold_rank=2.5` | 通过 | `qualified.index[:2.5]` 抛 `TypeError` |
| `-P vol_lookback=20.5`（配 `inverse_vol`） | 通过 | 入选两只以上的那一天 `.tail(20.5)` 抛 `TypeError` |
| `-P min_momentum=null`、`="0.1"` | 通过 | `scores > None` 抛 `TypeError` |
| `-P min_momentum=NaN` | 通过 | 不报错，但永远选不出任何证券；`account.json` 里写进一个不合 JSON 标准的 `NaN` |
| `-P lookback=true` | 通过（当成 `lookback = 1`） | 悄悄按 1 日动量运行 |
| `-P lookback=20.0`、`-P top_k="2"`、`-P top_k=null` | 被拒绝，但信息是 `'float' object is not iterable`、`'<' not supported between instances of 'str' and 'int'` | — |

后果链（p1c、p1d 各复现一半）：

- `daily` 频率：建账后第一次 `run-daily`，`ledger.advance` 在第一天就抛 `TypeError`；`paper/daily.py:153` 把它接住，账户停在「推进账户时出错」，一天都记不进去（p1c）。
- 其他频率：非信号日照常记账，但 `report.build_report` → `_scores_html` 每天都会用同一个策略算一遍 `scores`/`target_weights`
  （`report.py:114、135`，没有 `try`）。`TypeError` 从 `run_account` 冒出去；`run_daily` 只接 `LedgerError`，`quant run-daily` 命令本身也没有接，
  于是整次运行在这个账户上中断：当天的日志已经写了、日报没有，排在后面的账户不处理（p1d）。之后每天如此。
  `vol_lookback=20.5` 更隐蔽：只有入选两只以上的那一天才触发。

这与完成标准第 6 条「写错的参数被拒绝并说明哪个不认识」和账户调整的「构造不出来就拒绝」不符——它们只挡住了键名写错，没挡住值写错。

建议：在 `EtfRotation.__init__` 里对每个参数做「类型 + 范围」检查（整数类参数拒绝 `bool` 和非整数；`min_momentum` 必须是有限的数），
错误信息带上参数名；`params.parse_value` 拒绝 `NaN`/`Infinity`（`json.loads(raw, parse_constant=…)`）。
`create_account`/`reconfigure` 里除了构造，再用一份极小的合成视图调一次 `target_weights`，凡是构造得出来但跑不动的配置都在这里拦住。
另外给 `report._scores_html` 包一层 `try`，排名表画不出来时写一行原因，不要让一个账户的问题带倒整次运行。

### P3 ②　日报的排名表按 `scores` 画，兜底品种拿到的权重在表里看不到；没有证券合格时整段消失

位置：`ops/report.py:135-151`。用例：`test_r2_rotation.py::test_p3a_…`、`test_p3b_…`、`test_p3c_…`。

- p3a：`trend_ma=10, fallback=CCC`，CCC 在均线下方。目标权重是 `{AAA: 0.5, CCC: 0.5}`，排名表只有 AAA 一行「入选，权重 50.0%」。
  另一半仓位要买什么，表里没有（只能从下面的调仓清单反推）。趋势过滤开着时，兜底品种恰恰最常处在「自己也不合格」的状态。
- p3b：没有任何证券进得了 `scores`（用例里是历史还不够最长的回看期；全部被趋势过滤掉时也一样）→ `_scores_html` 返回空串。
  这时策略的决定是「全部给兜底品种」，是全年最大的一次调仓，日报里却没有任何「策略想做什么」的说明。
- p3c（④）：`fixed` 下某只证券当天没有行情，它不在 `target_weights` 里，「目标权重」表里就没有它，读起来像被移出了组合；
  规格的意思是「已持有的不动」。
- 同一处：`trend_ma` 把不合格的证券直接从 `scores` 里去掉，所以表里也看不到「谁因为趋势过滤落选」。升级前表里列的是全部有足够历史的证券。

建议：表按「`scores` ∪ `weights` ∪ 持仓」画；不在 `scores` 里的行写明原因（兜底 / 趋势过滤 / 历史不足 / 当天没有行情）；
`scores` 为空但 `weights` 不空时不要返回空串。可以让 `EtfRotation` 提供一个 `explain(view, held)`，报告只负责排版。

### C1 ③　帮助文本和第 1 轮规格里的例子 `--set costs.fund.commission_min=0` 现在被拒绝

位置：`ops/commands_account.py:246`（帮助）、`docs/升级计划.md:88`、`config.py:216-218`。用例：`test_r2_cli.py::test_c1_the_example_in_the_help_text_works`。

正确的路径是 `costs.fees.fund.commission_min`（`tests/test_control.py:414` 用的就是它）。本轮给 `costs_from_dict` 加了「不认识的项」校验，
这是对的——上一轮这个写法会悄悄在配置里留下一个没人读的 `costs.fund`。但 `account-reconfigure --help` 的例子、规格第 88 行都还是旧写法，
而「免五」（`commission_min` 改成 0）是 `config/costs.toml` 注释和 `docs/操作手册.md:107` 明确提示用户将来要做的一件事。
报错信息里有「各品种的费率在 fees 下面」，用户能自己改对，所以只算规格与实现不符。
`tests/test_strategies.py:435-438` 把这条命令当成「写错的键」来断言失败，等于把帮助里的例子固化成了错误用法。

建议：帮助和规格改成 `costs.fees.fund.commission_min=0`；或者在 `account-reconfigure` 里把 `costs.<品种>.…` 映射到 `costs.fees.<品种>.…`。

### C2 ③　`account-reconfigure` 换不了策略类型

位置：`ops/commands_account.py:273-291`、`etf_rotation.py:289-291`。用例：`test_r2_cli.py::test_c2_reconfigure_can_switch_the_strategy_type`。

`--set` 只能加键、改键，没有删键的办法（`=null` 是把值设成 `None`，键还在）。rotation → fixed 时旧的 `lookback`、`top_k` 留在 `strategy` 里，
`build` 以「fixed 策略不认识这些参数：['lookback', 'top_k']」拒绝；fixed → rotation 时 `weights` 留着，同样被拒绝。
好的一面：没有「旧参数残留被悄悄忽略」的路径，也不会写出半条配置记录（`reconfigure` 先构造后写日志，核对过）。
不好的一面：`account-create` 的说明写「之后用 account-reconfigure 调整」，而策略类型只能靠手工往 `journal.jsonl` 里加一行来换。
同理，`fixed` 账户想从 `weights` 里去掉一只证券，`=0`、`=null` 都被「权重应是正数」拒绝，只能整体重写
`--set strategy.weights={"510300.SH":1.0}`（能用，但在 Windows 的命令行里引号很难敲对）。

建议：加 `--strategy 类型`：给出时 `strategy` 段从空开始、只取这次命令行上的参数；加 `--unset strategy.trend_ma` 删键；
`weights.X=0` 解释成「从权重里去掉 X」。规格里补一句「换类型时旧类型的参数全部丢弃」。

### C3 ③　`costs_from_dict` 的新校验只查「不小于 0」，费率敲成 2.5 照样通过

位置：`config.py:219-227`。用例：`test_r2_cli.py::test_c3_…`（4 组）。

`load_costs`（读 `config/costs.toml`）要求佣金率、印花税率、过户费率都在 0 到 0.01 之间；`costs_from_dict`（账户配置、`account-reconfigure` 走这里）
只查 `value < 0`。`--set costs.fees.fund.commission_rate=2.5`（把「万 2.5」敲成 2.5）通过，之后每笔成交收 250% 的佣金；
`=NaN` 也通过（`NaN < 0` 为假），之后现金变成 `NaN`。提交说明写的是「越界的数值不再悄悄留在配置里」。
反方向核对过：新校验不会拒绝合法的旧配置——`config/costs.toml`、`tests/conftest.py::make_costs` 以及各测试里改过的费率都在范围内，
既有测试全部通过。

建议：两处共用一个函数：三个费率用 `_ratio(…, 0.01)`，`commission_min` 要求是有限的非负数。

### C4 ④　`-P lookback=… -P top_k=…` 不算「写明了」；不写 `--frequency` 时账户配置里不再记频率

位置：`ops/commands_account.py:61-62`、`ops/params.py:59-61`。用例：`test_r2_cli.py::test_c4_…`、`test_c6_…`。

- `account-create x -P lookback=[20,60] -P top_k=2` 被「rotation 策略要写明 --lookback 和 --top-k」拒绝。多周期只能用 `-P` 写，
  于是必须同时写一个会被覆盖的 `--lookback`（`--lookback 20 -P lookback=[20,60]`）。必填检查应当看拼好之后的 `spec`。
- 升级前 `account-create` 总是把 `frequency: "weekly"` 写进 `account.json`。现在不写 `--frequency` 时配置里没有这个键，
  运行时取类的默认值——rotation 是 `weekly`，fixed 是 `monthly`。日后谁改了默认值，已有账户的行为（和重放）跟着变，
  这与「建账时把策略写进账户」的做法相反。`backtest` 同理：试验日志 `trials.jsonl` 里的 `params` 现在只有命令行上写了的键。
  建议：建账和记试验日志时写入补全默认值之后的完整参数。
- `quant backtest` 的 `--lookback` 从必填变成可选：不带任何参数运行会按 60 日、1 只跑一遍并记入试验日志。
- `--strategy ""` 会绕过 rotation 的必填检查，按默认的 60 日、1 只建账。

### P2 ④　多周期 `lookback` 没有规范化

位置：`etf_rotation.py:69-71、86-87`。用例：`test_r2_rotation.py::test_p2_lookback_lists_are_normalised`。

`[20, 60]` 与 `[60, 20]` 是同一个策略，但配置不相等：`account-reconfigure --set strategy.lookback=[60,20]` 会被记成一次调整。
重复值（`[20, 20, 60]`）被接受，效果是 20 日的权重悄悄变成三分之二。三个以上回看期时求和顺序不同，得分的最后一位可能不同（并列时影响名次）。
建议：构造时排序、拒绝重复。

### S5 ④　频率写法过于宽容

位置：`schedule.py:76-90`。用例：`test_r2_schedule.py::test_s5_sloppy_forms_are_refused`（6 组）。

`weekly:`、`monthly:`、`daily:`（冒号后是空的）被当成不带数字的写法；`weekly: 3`、`weekly:+3`、`every:1_0` 靠 `int()` 的宽容通过。
`weekly:` 多半是漏敲了数字，结果悄悄按周五运行。原样的字符串（含大小写、空格）写进账户配置，`WEEKLY` 改成 `weekly` 会被记成一次配置调整。
另外 `every:N` 没有上限：`every:100000` 被接受，之后永远没有信号日。
建议：用正则 `^(daily|weekly|biweekly|monthly|quarterly|every)(:[1-9]\d*)?$` 解析，存进配置的是规范化之后的写法；`every:N` 给个上限（例如 250）。

### S6 ④　`weekly` 只看到周五，`biweekly` 看到周日

位置：`schedule.py:44`（`monday + n − 1` 天）对 `schedule.py:49`（`is_last_trading_day_of_week`，到周日）。用例：`test_r2_schedule.py::test_s6_…`。

日历里出现周末交易日时，`weekly` 的信号日是周五、周六那天永远不是信号日；`biweekly` 的信号日是周六；升级前的 `weekly` 也是周六。
A 股没有周末交易日，现实中碰不到，所以差分测试在只含工作日的日历上完全一致。只是「biweekly 是 weekly 的子集」这条本应成立的性质，代码并不保证。
建议：`weekly`（不带数字）直接调 `is_last_trading_day_of_week`，带数字的才用「不晚于周 N」。

### T1 ③　完成标准里有四条没有被 `tests/test_strategies.py` 真正检验（对应攻击方向 8）

既有测试（除 `test_end_to_end.py` 没跑）在 98be4f6 上全部通过；本轮没有改动任何既有测试文件，也没有发现「测的东西变了、断言没变」的情况
（`{"frequency": "hourly"}` 仍然被拒绝；年末那一周的几条仍然走到同一段日历逻辑）。问题在新测试本身：

| 完成标准 | 测试实际断言了什么 | 缺口 |
| --- | --- | --- |
| 2「与升级前的 `EtfRotation` 在随机行情上逐日输出相同」 | `test_default_rotation_is_unchanged_by_the_builder`：`EtfRotation(...)` 对 `build(...)`，一份手工行情、一天 | 两边都是**新**类；没有随机行情；没有旧实现。提交说明里「研究期真实数据上逐位相同」是手工做的，不在测试里。我补了差分测试（`test_r2_equivalence.py`），结论是等价，见第五节 |
| 4「`fixed` … 再平衡只在信号日发生」 | 成交不少于 3 笔；有信号的日子都是信号日 | 建仓就是 3 笔。默认 `rebalance_band = 0.05` 下，200 天、7 个信号日里**一次再平衡都没有发生**（用例 `test_r2_rotation.py::test_p4_…`：只有 2026-04-01 建仓那天有成交）。「再平衡」没有被执行过，也就谈不上检验它发生在哪天 |
| 1「每种频率……手工列出应有的信号日；年末那一周……」 | `every:5` 用 `trading_day_index(d) % 5 == 0` 断言——被测函数自己验自己；`test_year_end_week_needs_no_guessing_and_refuses_when_it_would` 只有三条「是信号日」的断言 | `every:N` 没有手列的日子；名字里的「refuses」（该报 `CalendarError` 的那一半）没有任何断言；`biweekly` 的「相隔 11 到 16 天」只在没有整周休市的 4–6 月成立（S2） |
| 6「……`backtest` … 都能用」 | 没有任何一条测试调用 `quant backtest` | `--strategy`/`-P` 在 `backtest` 上完全没有覆盖 |

零散的：
- `test_inverse_vol_falls_back_to_equal_when_volatility_is_unknown`：造了 `flat_then_up`（Z）却没有放进策略的标的池；实际触发的是「历史不够 40 天」，
  「波动率接近 0」（`v > 1e-6`）那条分支没有被测到。
- `test_account_create_with_strategy_options`：`"weekly" not in ledger.load_config("rot").strategy.get("type", "")` 恒为真；
  `rot` 账户存进去的 `strategy` 到底是什么没有断言（对比 `perm` 账户是断言了的）。
- `test_every_strategy_is_stateless_and_blind_to_the_future`、`test_accounts_with_new_strategies_replay`：行情没有停牌、没有分红折算、没有晚上市的证券。
  我用带这些情形的行情重跑了同样的检查（`test_r2_checks.py`），没有发现问题。
- 完成标准 3「停牌的持仓继续占名额」只在 `fallback` 的例子里出现，`inverse_vol` 与停牌持仓叠加没有手算例子（随机检查里覆盖了，没问题）。

## 三、对规格的异议

前四条在第二节已经详述并附了用例：**S2**（`biweekly` 整周休市）、**S3**（已公布的安排事后变更）、**S3b**（`every:N` 的序号）、**S4**（`weekly:N` 整段休市的那一周）。其余：

### O5　`inverse_vol`：规格只有一句话，三件事没有定

用例：`test_r2_rotation.py::test_o5_one_unknown_volatility_does_not_switch_everyone_to_equal_weights`。

1. **算不出来时怎么办。** 实现是「入选的里面有任何一只算不出（历史不足 `vol_lookback + 1` 根，或日波动率 ≤ 1e-6），当天全部退回等权」。
   用例：AAA 的波动是 BBB 的四分之一，NEW 上市 15 天——三只各 1/3；NEW 满 21 根行情的那个信号日，AAA:BBB 突然变成约 4:1。
   这次切换不在规格里，不在 `quant strategies` 的说明里，日志的 `signal` 里也只有权重、看不出当天用的是哪种算法。
   建议：算不出的那一只拿 `1/top_k`，其余的在剩下的预算里按波动率倒数分；并在 `record.rejected`（或单独的 `notes`）里记一条「X 的波动率算不出，按等权」。
2. **没有上限。** 标的池里有 `511010.SH`（国债）。国债 ETF 的日波动率大约是股票 ETF 的十分之一：两只入选、其中一只是国债时，
   国债拿走约 90%，另一只约 10%——2 万元的账户里 10% 是 2000 元，多数 ETF 买得起，但 `top_k = 3` 时两只股票 ETF 各自只有几个百分点，
   会落进 `make_orders` 的「目标金额不足一手」。如果日后池子里放进货币 ETF（日波动率 1e-5 量级，高于 1e-6 的门槛），它会拿走 99.8% 以上。
   1e-6 这个门槛本身是硬切换：1.1e-6 拿走几乎全部，0.9e-6 则全体退回等权。
   建议：规格里定一个单只权重上限（例如不超过 `2/top_k`）或波动率下限（例如按 `max(vol, 0.2%)` 计）。
3. **与 `rebalance_band` 的关系。** 见 O6。

### O6　`fixed` 和 `inverse_vol` 的「按频率再平衡」，在默认的 `rebalance_band = 0.05` 下大多不会发生

`make_orders` 只在「实际权重与目标的绝对偏离 ≥ 5 个百分点」时才调整已有持仓（`simulator.py:533`）。这对等权轮动是合理的省钱设定，但：

- `fixed`：60/30/10 的组合里，10% 的那只要涨到 15% 或跌到 5%（相对 ±50%）才会动。T1 里的用例：0.4/0.3/0.2、月度、200 个交易日，一次再平衡也没有。
  规格说 `fixed`「也是别的策略的对照」——一个基本不再平衡的组合更接近「买入并持有」，拿它当再平衡策略的对照会误导。
- `inverse_vol`（`top_k = 2`）：两只的波动率之比不到 1.22 时目标在 45%–55% 之间，离等权建仓的 50% 不到 5 个点，永远不调；
  持仓实际上就是等权。参数生效与否取决于一个不在策略参数里的撮合设定。

建议：规格写明「再平衡受 `sim.rebalance_band` 约束」；给 `fixed` 一个自己的 `band` 参数（或 `account-create --strategy fixed` 时提示当前的 band），
并在 `quant strategies` 的说明里提一句。完成标准第 4 条的测试要用会真正触发再平衡的行情或把 band 调小。

### O7　默认频率因类型而异，且不写进账户

rotation 默认 `weekly`，fixed 默认 `monthly`；不写 `--frequency` 时账户配置里没有 `frequency` 键（C4）。
规格的「兼容」一节只说了没有 `type` 时按 rotation 处理，没有说新建的账户要不要把默认值落盘。
建议：建账时把补全默认值之后的完整参数写进 `account.json`；规格加一句「账户配置里的策略参数是完整的，不依赖代码里的默认值」。

### O8　`trend_ma` 和 `fallback` 的措辞

- `trend_ma`：规格写「高于自己**过去 N 个交易日**的均价」。实现是「最近 N **根行情**（含当天）的均价」：含当天是常规的 N 日均线，没有问题，
  但停牌过的证券用的是跨越停牌期的 N 根行情，不是 N 个交易日。规格和 `PARAMS` 的说明改成实现的说法即可。
  历史长度的要求是一致的：不足 N 根行情的不入选，与「不足最长回看期 + 1 根的不入选」同一个方向。
- `fallback`：规格没有说兜底品种是否参与排名、是否受 `min_momentum` 和 `trend_ma` 约束。实现是：它在标的池里，所以照常参与排名（合格时占一个普通名额，
  权重与兜底份额相加）；作为兜底时**不受**任何过滤（自己在均线下方、动量为负也照拿）。这是合理的选择，但应当写进规格——
  「趋势过滤开着、国债也在跌的时候，剩余仓位仍然全部进国债」是用户需要事先知道的。
- `fallback` 自己是持仓且当天停牌：不给权重，它按「停牌的持仓占一个名额」处理。它实际占的仓位可能远多于一个名额（例如此前拿了全部剩余权重），
  其余入选者的买单会因为现金不足而被放弃；不会超买，没有问题，只是日报里会出现几条「现金不足」的记录。

## 四、只有推理、没有复现的

1. **`inverse_vol` 的逐位可重放依赖 `pandas.Series.std()` 的实现。** 权重是无理数量级的浮点数，经 `floor_to_lot` 取整后进委托。
   同一台机器、同一套依赖下重放一致（`test_r2_checks.py` 验证了）；pandas 在装有 bottleneck 时会换一条求和路径，升级 pandas/numpy 或增删 bottleneck
   可能让最后一位不同，恰好落在整手边界上时委托数量差一手，`verify` 报不一致。概率很低；建议 `_volatility` 用自己写的、求和顺序固定的实现（十行以内）。
2. **`trend_ma` 在价格恰好等于均线时的结果取决于浮点舍入。** `today > recent.mean()` 对一串完全相同的价格，均值可能比价格本身差一个最低位。
   价格不动的证券动量为 0，默认 `min_momentum = 0` 下本来就不合格；`min_momentum` 设成负数时才可能有影响。
3. **年末最后一个交易日的 `CalendarError`。** 12 月 31 日是周一到周三的年份，`weekly`、`biweekly`（偶数周）、`weekly:N`（N 大于当天的星期）
   在日历的最后一天抛 `CalendarError`，每日流程停在「推进账户时出错」，直到日历里有了下一年。`monthly`、`quarterly`、`monthly:N`、`every:N`、`daily` 不会。
   这与升级前 `weekly` 的处理一致（规格要求如此），交易所通常在 12 月下旬公布次年安排，正常情况下 `update-data` 会先把日历补上。
   没有复现的部分是：届时来源是否已经给出下一年的日历——这取决于新浪和 BaoStock，不在代码里。
4. **`docs/操作手册.md` 没有提到本轮的任何新东西**（`--strategy`、`-P`、`quant strategies`、`quant schedule`、新的频率写法；`grep` 无结果）。
   「建账」一节仍然只讲 `--lookback/--top-k`。
5. **`quant backtest` 不带参数也能跑**，并往 `research/trials.jsonl` 记一条（C4 提过）。研究规程靠这个日志数试验次数，误触一次就多一条。

## 五、查过、没有发现问题的

- **默认参数的 rotation 与升级前等价**（`test_r2_equivalence.py`，旧类和旧的两个日历函数原样抄入）：
  60 份随机行情（停牌、晚上市、价格完全并列的一对、分红与折算）× 4 组随机参数（`lookback` 1/5/20/60、`top_k` 1–3、`min_momentum`、`hold_rank`）× 9 天 × 随机持仓，
  共 2160 次 `scores`/`target_weights` 逐位相同（含字典顺序）；12 次回测（三种频率 × 4 份行情）的逐日记录完全相同；
  2024–2030 年末各一份跨两年的日历（每份随机去掉 30 天当假期、三种年末截法），`daily/weekly/monthly` 对日历范围内的每一天（含周末、假期）答案相同、该抛 `CalendarError` 的地方都抛。
  范围之外的两处已知差异见 S1、S6。
- **权重的基本性质**（`test_r2_checks.py`，1280 组随机参数 × 持仓 × 停牌）：权重为正、合计不超过 1、不给当天没有行情的证券、停牌的持仓不出现在权重里且占名额、
  名额内合计不超过 `(top_k − 停牌只数)/top_k`、同样的输入给同样的输出。`inverse_vol`、`trend_ma`、`fallback`、`hold_rank`、多周期 `lookback` 任意叠加。
- **不用未来数据、可重放**（同上，6 组参数 × 2 份带停牌和分红折算的行情）：截断到三个不同日期的回测与完整回测逐日相同；账户推进后 `verify` 一致。
  覆盖 `weekly:3`、`biweekly`、`every:7`、`monthly:2`、`weekly:1`、`quarterly`，以及 1/3 这样的权重。复权因子是向前累乘的（`actions.total_return_factor`），截断不改变历史上的复权价。
- **`FixedWeights`**：合计小于 1 时剩余留现金；持有的证券信号日没有行情时不出委托、持仓不动（`make_orders` 对没有行情的持仓不看权重，不会被当成「目标为 0」）；
  持仓里不在 `weights` 里的证券在下一个信号日被清仓；`weights` 里有标的池以外的证券、合计超过 1、非正数、布尔值都被拒绝。
- **频率的边界**：`monthly:N` 的 `stamp.replace(day=1)` 没有边界问题（只数当月 1 日到当天的交易日）；`quarterly` 是 3/6/9/12 月的月末；
  `biweekly` 的周序跨年连续；`weekly:N` 当天是周 N 时不需要之后的日历（年末不抛错）；奇数周的 `biweekly` 不查日历、不会抛错。
- **参数解析**：`weights.510300.SH=0.6`、`.SZ`、`.BJ` 的代码不被拆开；值里带等号按第一个等号切；空值被拒绝；`null`、列表、布尔按 JSON 读；
  `type` 大小写不对（`Fixed`）、`type=null` 都被拒绝；`-P lookback=…` 与 `--lookback` 同时给出时以 `-P` 为准（与先后顺序无关）。代码写成小写（`510300.sh`）会被拆成两层，
  最终以「标的池以外的证券：['510300']」拒绝——拒绝是对的，信息有点绕。
- **不留半个账户、半条配置**：`create_account` 先构造策略、费率、撮合设定再建目录；`reconfigure` 先构造再写日志。写错的键名在两处都被拒绝，目录和日志不变。
- **`costs_from_dict` 的新校验不拒绝合法的旧配置**：`config/costs.toml` 和 `tests/conftest.py::make_costs` 的数值都在范围内；既有测试（不含 `test_end_to_end.py`）全部通过。
- **日报**：`fixed` 账户和多周期 + `inverse_vol` + `fallback` 的账户都能生成日报，策略说明和表头正确（`test_r2_checks.py::test_reports_build_…`）；
  没有找到因为 `scores` 不存在而崩溃的路径（`_scores_html` 用 `hasattr` 分流）。调仓清单只读 `account.pending`，不依赖策略类型。

## 六、没有看的部分

- `quant backtest --strategy … -P …` 的端到端运行（需要清洗层数据，没有搭）；只读了代码：参数先 `build` 一遍再跑，`run_trial` 对策略类型没有假设。
- `tests/test_end_to_end.py`（没跑）；主目录下 `paper1` 的日志重放、真实日历文件的内容（按要求不进主目录的 `data/`）。
  因此「真实日历里有没有周末交易日、早年有没有只在一个来源里出现的日子」没有核实，S3b、S6 的现实触发条件只是推断。
- 提交里 `review/U1–U3` 的文档和 `research/trials.jsonl` 新增的那一行。
- `quant strategies` 的输出排版（只确认了能运行）；`research/study.py`（规格说本轮不动，确实没动）。
- 实盘路径（`broker_fills`）与新策略的组合：`_apply_broker_fills` 不看策略，没有单独测。


