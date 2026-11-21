# B 评审运行笔记（对抗性评审）

读完：simulator / account / rules / market / actions / curate / ledger / daily / fills / ticket / etf_rotation /
calendar / metrics / runner / validate / commands_account / config / tdx_xdxr。

## 候选缺陷（→ 是否有测试）

1. 除权日当天没有行情（停牌或该日数据待查）：份额已折算，估值仍用除权前收盘价 → 净值翻倍；
   `_limits` 只看当天事件 → 复牌日卖单被判成「开盘即跌停」。 → test_b_simulator T1/T1b
2. 信号日持仓没有行情：make_orders 跳过它，同时 pending 被整体替换 → 之前顺延的清仓单丢失；
   新买单因现金不足被丢弃（不顺延）。 → T2
3. 折算后委托数量不是整手（合并 0.5：300→150）：剩 50 永远挂着；实盘清单会出 50 份的买单。 → T3
4. 全额转出后 units=0，下一日除零。 → T11
5. adjustment 在成交之后才入账；负的 adjustment 可以把现金改成负数。 → T12/T12b
6. 实盘 T+0 当日先买后卖：成交被排成先卖后买 → 可卖不足报错。 → T13
7. 目标金额不足一手（511010 一手约 1.3 万）：不出委托也不留任何记录。 → T14
8. curate：一致关系不传递。两个 3 位来源相差 5 个最小单位，2 位来源同时「同意」两者 → 确认，取 tdx。 → T4
9. curate：容差是较粗一方的整整一个单位，1.221 与 1.23 也算一致。 → T15
10. build_actions：通达信事件匹配「之后第一个跳变」，没有距离上限 → 错日期的事件被确认。 → T18
11. metrics：收益率恒定时 std≈1e-17>0，夏普天文数字。 → T21
12. check_against_account 用除权前的持仓判断除权日的卖出。 → T5
13. verify 依赖全局 universe/costs：标的池加一只，所有历史指纹都变。 → T6
14. parse_fills：成交金额列为空 → amount=0；没认出日期列 → 多日成交全部记到一天；
    文本格式的 .xls；="510300" / SH510300 被当成合计行静默跳过。 → T7–T10
15. write_inputs 接受起始日之前的日期，资金进出永远不会被处理。 → T16

## 只做了推理、没有复现

- 基准 000300.SH 是价格指数，ETF 是含分红的总收益 → 超额收益偏高。
- 清单限价 = 收盘价 ±2%，回测/模拟盘没有这个限制 → 实盘与回测在跳空日系统性分叉。
- 现金不足少买的部分：模拟撮合不顺延，实盘 `_apply_broker_fills` 顺延。
- journal 没有锁；两个进程同时 advance 会写出重复日期，之后 read_journal 永远报错。
- 事后才出现的除权除息记录（当天两个来源都还没有）→ verify 永久不一致，没有修复路径。
- 年末 is_last_trading_day_of_week 抛 CalendarError；refresh 的 BaoStock 只取到当年 12-31。
- `_SUSPENDED_SPLIT_TOL`：BaoStock 缺一行也算「停牌」，3% 的比例误差放行。
- run-daily --date 取过去的日期：verify 用截到那天的行情重放更晚的日志 → 误报。

## 已检查、没发现问题

- total_return_factor 是从前往后的累乘，过去两日之比不受之后事件影响；DataView 按 asof 截断。
- apply_split 的 sellable：step 里 release_t1 在前，进入时总是全部可卖。
- 分红在 _execute 之前入账：除权日买入的不拿分红，除权日卖出的拿，方向正确。
- affordable_quantity 与四舍五入后的金额差一分的情形：需要现金恰好等于成交额，实际不会出现。

## 结束时的状态

- review/tests_b：24 个用例，全部失败（按「应当如此」断言）。tests/ 原有 222 个仍全部通过。
- 真实数据只读统计（2024-01-02 之前）：34 条事件全部 ok，除权日都有已确认行情（F1 不影响样本内回测）；
  512100.SH 2022-09-02（周五）无行情，次一交易日合并（F2 的样本内实例，A 的参数当周未持有）。
- T22 第一版用 commission_min 没有触发（10 万元本金下最低佣金不起作用），改成 commission_rate 后复现。
- 报告：review/B_code_review.md
