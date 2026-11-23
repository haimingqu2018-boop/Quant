# 第 3 轮「组合风控」评审 B（流程与执行侧）—— 发现归档

归档于 2026-11-23。说明：R3b 那一轮评审的结论当时是在主线程对话里给出的，没有落成文件，
`review/tests_r3b/` 因此是空目录。这份由主线程按当时的记录整理成清单，**没有附复现用例**。
第 3 轮返工时每一条都要重新取证（读代码、实跑），确认成立才改，不成立的写明为什么不成立——
不能因为「评审这么说过」就当事实。

严重级别沿用 R3a 的约定：**P0** 会给出错误的仓位或风险数字；**P1** 特定条件下算错或留不下正确记录；
**P2** 健壮性、可观测性、规格含糊。

| 编号 | 问题（当时的表述） | 涉及位置（待核实） | 级别 | 返工状态 |
| --- | --- | --- | --- | --- |
| B1 | 除权重排的窗口边界写成 `+7`/`+6`，与 `docs/撮合规则.md` 里写的口径不一致；两处必须同源，否则回测与现场各执一词 | `src/quant/data/` 清洗层与 `docs/撮合规则.md` | P1 | 未开始 |
| B2 | `Overlay.describe()` 缺实现或输出不含判定依据：日报与风险快照里看不出某条规则当天算了什么、为什么没动 | `src/quant/risk/overlay.py` | P2 | 未开始 |
| B3 | 账户被冻结（frozen）期间的时钟与费率：回撤 `age`、`peak` 是否照常推进？冻结期用的费率是不是当时生效的那一份 | `src/quant/paper/daily.py`、`overlay.py` | P1 | 未开始 |
| B4 | 实盘清单的限价带与单笔上限没有落到检查里：生成的 ticket 应写明限价上下限、超过 `max_order_pct` 要拒绝，且与模拟盘同一套代码 | `src/quant/execution/ticket.py` | P1 | 未开始 |
| B5 | 模拟盘下单前没有做限价可达性检查（涨跌停、停牌、价格越界），撮合阶段才拒，日志里看不出是「本来就不该下」 | `src/quant/paper/`、`backtest/simulator.py` | P2 | 未开始 |
| B6 | 逐日推进里 `market.view(...)` 的取数窗口应按当天截止；跨日缓存同一份 view 会把未来数据带进当天（前视偏差） | `src/quant/market.py`、`paper/daily.py` | P0（若成立） | 未开始 |
| B7 | `adj_factor` 批量更新时字段写不全或逐只循环，导致复权序列中途断层 | `src/quant/data/` | P1 | 未开始 |
| B8 | 退市/长期停牌标的没有处理路径：权重里留着它、行情不再有它，估值与波动率都会算错 | `src/quant/market.py`、`risk/overlay.py` | P1 | 未开始 |
| B9 | `ledger.advance()` 没有加锁：两处同时推进同一账户会写出交错日志 | `src/quant/paper/ledger.py` | P1 | 未开始 |
| B10 | 负权益（穿仓）没有保护与提示 | `src/quant/backtest/account.py`、`paper/ledger.py` | P2 | 未开始 |
| B11 | `max_turnover_pct` 实际上被写死了：默认 2.0 时短路跳过检查，改了也进不了判定路径（死配置） | `src/quant/execution/ticket.py` | P1 | 未开始 |
| B12 | `verify()` 的默认参数与 `advance` 生效参数可能不同源：核对用的不是当时那一套规则 | `src/quant/paper/ledger.py` | P1 | 未开始 |
| B13 | 交易日历远期（交易所尚未公布放假安排）的消息口径不清：应说明「排到已公布年度年底，之后不确定」，而不是当作没有交易日 | `src/quant/data/calendar.py`、`ops/commands_research.py` 的 `schedule` | P2 | 未开始 |

## 与 R3a 的分工

R3a 打的是计算逻辑（`review/R3a_findings.md`：F2b 停牌污染协方差为 P0，另有 F3/F4/F6/F7/F10b/F12/F13
与规格异议 S1–S6，附 17 条用例、8 条当前失败）。本清单只管执行与流程侧。返工时两份清单一起销账，
并把两位评审的失败用例移植成 `tests/test_r3_*.py` 常驻回归。
