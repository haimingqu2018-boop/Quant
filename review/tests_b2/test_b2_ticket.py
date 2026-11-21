"""调仓清单与撮合用的是不是同一个限价、同一个数量：除权日、停牌后的复牌日。

每条用例断言的是「应当如此」的行为，在当前代码下失败。编号对应 review/B2_code_review.md。
"""

from __future__ import annotations

import pandas as pd
from qhelpers import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe

from quant.backtest import rules
from quant.backtest.account import Account
from quant.backtest.simulator import Simulator
from quant.data import store
from quant.data.sources import tdx_xdxr
from quant.execution import ticket as ticket_module

D = DAYS
LIMITS = ticket_module.RiskLimits(True, 60000.0, 6, 0.25, 1.0)
NAV = pd.Series([1.0, 1.0])


def _write_xdxr(symbol: str, rows: list[tuple]) -> None:
    """通达信除权除息记录的原始层，清单就是从这里读「下一个交易日有没有除权除息」的。"""
    frame = pd.DataFrame(
        [
            {"ex_date": pd.Timestamp(day), "category": category, "cash_per_share": cash,
             "bonus_ratio": 0.0, "rights_ratio": 0.0, "split_ratio": ratio}
            for day, category, cash, ratio in rows
        ],
        columns=tdx_xdxr.COLUMNS,
    )  # fmt: skip
    store.write_reference("xdxr", symbol, frame)


def test_g2_ticket_limit_matches_the_matching_limit_after_an_ex_date_without_a_bar(quant_home):
    """D[3] 除息每份 0.5 元，当天没有行情（停牌或数据待查）；D[4] 复牌，事件在 D[4] 生效。

    撮合：参考价 =（10 − 0.5）= 9.5，卖出限价 9.31。清单只认「除权日 == 执行日」的事件，
    D[3] 的事件对它来说已经过去，于是按除息前的 10 元给出限价 9.8。
    复牌日开盘 9.5：模拟盘成交；照清单挂 9.8 的限价单则不会成交。
    """
    rows = {d: (10.0, 10.0) for d in D[:3]} | {d: (9.5, 9.5) for d in D[4:7]}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[3], 0.5, 1.0)])})
    universe = make_universe("A")
    _write_xdxr("A", [(D[3], "dividend", 0.5, 1.0)])
    sim = Simulator(market, universe, make_costs(), Scripted({D[0]: {"A": 0.5}, D[2]: {}}))
    account = Account.open(100000)
    for day in D[:4]:
        sim.step(account, day)
    assert [(o.side, o.quantity) for o in account.pending] == [("sell", 4900)]  # 顺延中的清仓单

    ticket = ticket_module.build_ticket(
        "t", account, account.pending, market.truncated(D[3]), universe, LIMITS, D[3], D[4], NAV
    )
    (line,) = ticket.lines
    band_low, _ = rules.band_prices(10.0 - 0.5, 0.02, "fund")
    assert band_low == 9.31
    fill = sim.step(account, D[4]).fills[0]
    assert (fill.side, fill.price) == ("sell", 9.5)  # 撮合确实按 9.31 的限价成交了
    assert line.limit_price == band_low  # 清单上是 9.8


def test_g3_ticket_on_a_consolidation_day_shows_what_will_actually_be_matched(quant_home):
    """D[3] 份额合并（2 份并 1 份）。挂着的买单 4900 份，撮合时折算成 2400 份、约 4.8 万元。

    清单上仍是 4900 份，价格却已经换成合并后的 20.4 元，估算金额 99,960 元，
    于是被「单笔上限 6 万元」挡住，当天不出清单。拆分时方向相反：金额被算成一半，上限检查形同虚设。
    """
    rows = {d: (10.0, 10.0) for d in D[:3]} | {d: (20.0, 20.0) for d in D[3:6]}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[3], 0.0, 0.5)])})
    universe = make_universe("A")
    _write_xdxr("A", [(D[3], "split", 0.0, 0.5)])
    sim = Simulator(market, universe, make_costs(), Scripted({D[2]: {"A": 1.0}}))
    account = Account.open(50000)
    for day in D[:3]:
        sim.step(account, day)
    assert [(o.side, o.quantity) for o in account.pending] == [("buy", 4900)]

    ticket = ticket_module.build_ticket(
        "t", account, account.pending, market.truncated(D[2]), universe, LIMITS, D[2], D[3], NAV
    )
    (line,) = ticket.lines
    fill = sim.step(account, D[3]).fills[0]
    assert (fill.quantity, fill.amount) == (2400, 48000.0)
    assert line.quantity == fill.quantity  # 清单上是 4900
    assert ticket.blocked == []  # 「委托金额 99,960 元超过单笔上限 60,000 元」


def test_g12b_a_close_order_carried_across_a_consolidation_keeps_up_with_the_position(quant_home):
    """清仓单的数量在折算时不跟着变（撮合时用的是实际持仓，所以成交本身没有错）。

    但这笔单子在折算日没卖掉、顺延之后，账户里挂的还是折算前的 4900 份，而持仓只有 2450 份：
    下一张清单写着卖出 4900，并因为「要卖 4900，账面只有 2450」不出清单。
    实盘记账那条路径会把它刷新成实际持仓，模拟撮合不会，两边的账户状态因此不同。
    """
    rows = {d: (10.0, 10.0) for d in D[:3]} | {D[3]: (19.0, 19.0), D[4]: (19.0, 19.0)}
    market = make_market({"A": make_bars(rows)}, {"A": make_actions("A", [(D[3], 0.0, 0.5)])})
    universe = make_universe("A")
    _write_xdxr("A", [(D[3], "split", 0.0, 0.5)])
    sim = Simulator(market, universe, make_costs(), Scripted({D[0]: {"A": 0.5}, D[2]: {}}))
    account = Account.open(100000)
    for day in D[:4]:
        record = sim.step(account, day)
    # D[3]：合并后参考价 20，卖出限价 19.6，开盘 19.0 低于它，清仓单顺延
    assert record.positions == {"A": 2450} and "低于限价" in record.rejected[0]["reason"]
    ticket = ticket_module.build_ticket(
        "t", account, account.pending, market.truncated(D[3]), universe, LIMITS, D[3], D[4], NAV
    )
    assert [line.quantity for line in ticket.lines] == [2450]
    assert ticket.blocked == []
