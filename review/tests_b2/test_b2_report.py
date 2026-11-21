"""日报与文档对不上的地方。

每条用例断言的是「应当如此」的行为，在当前代码下失败。编号对应 review/B2_code_review.md。
"""

from __future__ import annotations

import pandas as pd
from qhelpers import make_actions, make_costs, make_market, make_universe

from quant.ops import report
from quant.paper import ledger

SYMBOLS = ("510300.SH", "159915.SZ")


def _market_with_a_dividend(n=60, ex=40):
    """510300 每天涨 0.3%，轮动策略会一直持有它；第 ex 天除息每份 0.05 元。159915 不动。"""
    days = pd.bdate_range("2026-01-05", periods=n)
    close = [round(2.0 * 1.003**i - (0.05 if i >= ex else 0.0), 3) for i in range(n)]
    open_ = [close[0], *close[:-1]]
    open_[ex] = round(open_[ex] - 0.05, 3)
    rising = pd.DataFrame(
        {"open": open_, "high": [max(o, c) for o, c in zip(open_, close, strict=True)],
         "low": [min(o, c) for o, c in zip(open_, close, strict=True)], "close": close,
         "volume": 1e9},
        index=days,
    )  # fmt: skip
    flat = pd.DataFrame(
        {"open": 3.0, "high": 3.0, "low": 3.0, "close": 3.0, "volume": 1e9}, index=days
    )
    actions = {SYMBOLS[0]: make_actions(SYMBOLS[0], [(days[ex], 0.05, 1.0)])}
    return make_market({SYMBOLS[0]: rising, SYMBOLS[1]: flat}, actions, days), days


def test_g11_daily_report_shows_the_receivable_dividend(quant_home):
    """操作手册：「这几天里账面现金会比券商少一笔分红，日报的『应收分红』一栏写着金额」。

    日报里没有这一栏。除息当天的「今日事件」里出现一次，之后 6 个交易日，
    持仓表（持仓市值 + 现金）加起来比顶上的总资产少一笔分红，哪里都查不到。
    """
    market, days = _market_with_a_dividend()
    ledger.create_account(
        ledger.AccountConfig("acct", ledger.PAPER, 20000.0, f"{days[25]:%Y-%m-%d}",
                             {"lookback": 20, "top_k": 1, "frequency": "weekly"}),
        make_universe(*SYMBOLS),
        make_costs(),
    )  # fmt: skip
    ledger.advance("acct", days[43], market)
    last = ledger.read_journal("acct")[-1]
    receivable = last["record"]["receivable"]
    assert receivable > 0 and last["record"]["events"] == []  # 除息后第 3 个交易日，应收还挂着
    table_total = last["state"]["cash"] + sum(
        p["shares"] * market.last_close(s, days[43]) for s, p in last["state"]["positions"].items()
    )
    assert round(last["record"]["equity"] - table_total, 2) == receivable

    path = report.build_report(
        "acct", market, problems=[], mismatches=[], ticket=None, names={}
    )
    html = path.read_text(encoding="utf-8")
    assert "应收" in html
