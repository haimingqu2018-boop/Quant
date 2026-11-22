# R1 控制面评审（进行中，结论以最后一版为准）

评审对象：提交 a85404f（快照 `D:\workspace\claude\quant-review\r1`）。复现用例在 `review/tests_r1/`。

## 已复现的发现（草稿，编号最后统一）

| 用例 | 一句话 |
| --- | --- |
| test_r1_validate.py::test_day_booked_with_validate_off_still_replays_once_the_data_arrives | validate 关着时带着缺失的行情记了一天（恰好是信号日，选出了另一只 ETF），数据补齐后重放不一致，账户停住，只能重新定基 |
| test_r1_validate.py::test_unconfirmed_corporate_action_is_never_bypassed | validate 关着时，未确认的 1 拆 2 被绕过：价格减半、份额没折算，净值 1.0314 → 0.5191 记进日志 |
| test_r1_validate.py::test_validate_off_is_recorded_in_the_journal | 日志条目里没有记下这一天是关着校验记的 |
| test_r1_flow.py::test_live_account_with_execution_off_is_not_stuck_the_next_day | 实盘 + execution 关：信号日照样产生委托、不出清单，第二天起每天停住等 fills-none，退出码 1 |
| test_r1_flow.py::test_live_account_with_signal_off_does_not_need_a_confirmation_every_day | 实盘 + signal 关：旧委托永远挂着，每天都要确认无成交；并且每天还在出一张可执行的买入清单 |
| test_r1_flow.py::test_disabled_live_account_gets_no_ticket | 账户开关关着的实盘账户仍然写出清单，清单上的交易日已经过去 |
| test_r1_flow.py::test_one_broken_account_does_not_stop_the_others | 一个账户的 journal 或 account.json 坏了，run_daily 在 data_universe 就抛异常，所有账户都不处理 |
| test_r1_flow.py::test_master_off_leaves_a_line_in_the_log | 规格说总开关关掉后「只在日志里记一行」，实际只打印到终端 |
| test_r1_flow.py::test_signal_off_right_after_a_signal_day_keeps_the_positions | 周五收盘后关掉 signal，周一照旧把调仓做完，「持仓不动」不成立 |

（后续：account-reconfigure、control.toml 改写、撮合语义，正在查。）
