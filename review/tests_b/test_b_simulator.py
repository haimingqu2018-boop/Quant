"""撮合与账户推进。每个用例断言的是「应当如此」的行为，现在的代码下会失败。"""

from __future__ import annotations

from qhelpers import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe

from quant.backtest.account import Account, Fill
from quant.backtest.simulator import Simulator


def _sim(market, universe, plan):
    return Simulator(market, universe, make_costs(), Scripted(plan))


def _split_gap_market():
    """A 在 DAYS[5] 一拆二，但当天没有行情（停牌，或当天的记录在清洗层是待查）。"""
    rows = {d: (10.0, 10.0) for d in DAYS[:5]}
    rows.update({d: (5.0, 5.0) for d in DAYS[6:]})
    return make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(DAYS[5], 0.0, 2.0)])})


def test_t1_split_on_day_without_bar_must_not_double_nav():
    sim = _sim(_split_gap_market(), make_universe("A"), {DAYS[0]: {"A": 1.0}})
    account = Account.open(100000)
    records = [sim.step(account, day) for day in DAYS[:8]]
    assert records[4].positions == {"A": 9900}
    # 价格没有变化（10 元一拆二变 5 元），除权日的净值应当与前一日基本相同
    assert abs(records[5].nav / records[4].nav - 1) < 0.01, (records[4].nav, records[5].nav)


def test_t1b_sell_on_first_bar_after_gap_split_not_rejected_as_limit_down():
    sim = _sim(_split_gap_market(), make_universe("A"), {DAYS[0]: {"A": 1.0}, DAYS[4]: {}})
    account = Account.open(100000)
    records = [sim.step(account, day) for day in DAYS[:7]]
    # DAYS[4] 生成清仓单，DAYS[5] 没有行情顺延，DAYS[6] 以 5.0 开盘（等于除权参考价），应当成交
    assert account.shares("A") == 0, records[6].rejected


def test_t2_signal_day_without_bar_must_not_drop_carried_exit():
    a_rows = {d: (10.0, 10.0) for i, d in enumerate(DAYS) if i not in (3, 4)}
    market = make_market(
        {"A": make_bars(a_rows), "B": make_bars({d: (10.0, 10.0) for d in DAYS})}
    )
    plan = {DAYS[0]: {"A": 1.0}, DAYS[2]: {}, DAYS[4]: {"B": 1.0}}
    sim = _sim(market, make_universe("A", "B"), plan)
    account = Account.open(100000)
    records = [sim.step(account, day) for day in DAYS]
    # DAYS[2] 已决定清掉 A，DAYS[4] 的目标里仍然没有 A；A 在 DAYS[5] 复牌后应当被卖出
    assert account.shares("A") == 0, [r.rejected for r in records[5:7]]
    assert account.shares("B") > 0


def test_t3_pending_buy_after_merge_stays_whole_lots():
    rows = {d: (10.0, 10.0) for d in DAYS[:2]}
    rows.update({d: (20.0, 20.0) for d in DAYS[2:]})
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(DAYS[2], 0.0, 0.5)])})
    sim = _sim(market, make_universe("A"), {DAYS[1]: {"A": 0.031}})
    account = Account.open(100000)
    records = [sim.step(account, day) for day in DAYS[:4]]
    assert [o.quantity for o in records[1].orders] == [300]
    # 合并后 300 → 150；买了 100 之后剩下的 50 不足一手，不应当再挂着
    assert [o.quantity for o in account.pending if o.quantity % 100] == []


def test_t11_full_withdrawal_then_next_day():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(10000)
    sim.step(account, DAYS[0], deposit=-10000.0)
    sim.step(account, DAYS[1])  # 现在：ZeroDivisionError


def test_t12_adjustment_is_available_to_same_day_broker_buy():
    market = make_market({"A": make_bars({d: (11.0, 11.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(1000)
    buy = Fill(f"{DAYS[0]:%Y-%m-%d}", "A", "buy", 100, 11.0, 1100.0, 5.0, 0.0, 0.0, source="broker")
    # 修正的含义是「券商那边实际有这笔钱」，当天的真实买入用到了它
    sim.step(account, DAYS[0], broker_fills=[buy], adjustment=500.0)
    assert account.cash == 395.0


def test_t12b_negative_adjustment_cannot_make_cash_negative_silently():
    market = make_market({"A": make_bars({d: (11.0, 11.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {})
    account = Account.open(1000)
    try:
        sim.step(account, DAYS[0], adjustment=-1500.0)
    except ValueError:
        return
    assert account.cash >= 0, account.cash


def test_t13_t0_round_trip_in_broker_fills():
    market = make_market({"A": make_bars({d: (10.0, 10.0) for d in DAYS})})
    sim = _sim(market, make_universe("A", t0=("A",)), {})
    account = Account.open(100000)
    day = f"{DAYS[0]:%Y-%m-%d}"
    fills = [
        Fill(day, "A", "buy", 1000, 10.0, 10000.0, 5.0, 0.0, 0.0, source="broker"),
        Fill(day, "A", "sell", 1000, 10.1, 10100.0, 5.0, 0.0, 0.0, source="broker"),
    ]
    sim.step(account, DAYS[0], broker_fills=fills)  # 现在：可卖数量不足
    assert account.shares("A") == 0


def test_t14_target_below_one_lot_leaves_a_trace():
    market = make_market({"A": make_bars({d: (130.0, 130.0) for d in DAYS})})
    sim = _sim(market, make_universe("A"), {DAYS[0]: {"A": 0.5}})
    account = Account.open(20000)
    record = sim.step(account, DAYS[0])
    assert record.signal == {"A": 0.5}
    # 目标 9900 元买不起一手（13000 元）：信号说半仓，实际一份没买，记录里应当看得出来
    assert record.orders or record.rejected
