"""行情访问层：多个事件叠在同一个生效日。

每条用例断言的是「应当如此」的行为，在当前代码下失败。编号对应 review/B2_code_review.md。
"""

from __future__ import annotations

import pytest
from qhelpers import DAYS, Scripted, make_actions, make_bars, make_costs, make_market, make_universe

from quant.backtest.account import Account
from quant.backtest.simulator import Simulator

D = DAYS


def _split_then_dividend_during_a_halt():
    """D[3]、D[4] 没有行情。D[3] 一拆二，D[4] 每份（拆分后的份额）分红 0.5 元，D[5] 复牌。

    停牌前 10 元。持有人的 1 份变成 2 份、每份 4.5 元，另得现金 1 元，合计仍是 10 元：
    复牌日的除权参考价是 10 ÷ 2 − 0.5 = 4.5，总收益为 0。
    """
    rows = {d: (10.0, 10.0) for d in D[:3]} | {d: (4.5, 4.5) for d in D[5:8]}
    actions = {"A": make_actions("A", [(D[3], 0.0, 2.0), (D[4], 0.5, 1.0)])}
    return make_market({"A": make_bars(rows)}, actions)


def test_g4a_exit_on_resumption_is_not_blocked_by_a_wrong_reference_price():
    market = _split_then_dividend_during_a_halt()
    sim = Simulator(market, make_universe("A"), make_costs(), Scripted({D[0]: {"A": 1.0}, D[2]: {}}))
    account = Account.open(100000)
    records = [sim.step(account, day) for day in D[:6]]
    resumed = records[5]
    # 账户本身是对的：先折算再按折算后的份额记分红，净值不跳
    assert resumed.positions == {} or resumed.positions == {"A": 19800}
    assert resumed.nav == pytest.approx(records[2].nav, abs=1e-4)
    # 参考价被算成 (10 − 0.5) ÷ 2 = 4.75，卖出限价 4.655；开盘 4.5 正好是真正的参考价，却被判成
    # 「开盘价 4.5 低于限价 4.655」，清仓单多等一天
    assert [(f.side, f.quantity) for f in resumed.fills] == [("sell", 19800)], resumed.rejected


def test_g4b_adjusted_price_is_flat_when_the_total_return_is_zero():
    market = _split_then_dividend_during_a_halt()
    adjusted = market.view(D[5]).adjusted_close(["A"])["A"].dropna()
    # 复权因子应为 2 × 5 ÷ (5 − 0.5)；现在是 2 × 10 ÷ (10 − 0.5)，复牌日凭空多出 −5.3% 的「跌幅」，
    # 之后 lookback 个交易日的动量排名都带着这个误差
    assert adjusted.iloc[-1] == pytest.approx(adjusted.iloc[0], rel=1e-9)
