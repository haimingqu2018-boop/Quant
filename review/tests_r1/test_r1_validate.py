"""stages.validate 关闭之后的后果。"""

from __future__ import annotations

import json

from qhelpers import make_actions, make_market
from r1util import SYMBOLS, key, run, write_symbol

from quant import control
from quant.data import validate
from quant.execution.ticket import load_risk
from quant.paper import daily, ledger


def test_day_booked_with_validate_off_still_replays_once_the_data_arrives(project):
    """关掉校验这道闸，带着「今天缺一只证券的行情」记了一天账；第二天数据补齐。

    应当：账户照常往下走、重放一致（要么当初就不该把缺数据的那天记进去，要么记下当时看到的数据状态）。
    实际：补齐后的行情与当时不同，重放核对不一致，账户停住，只能重新定基。
    """
    market, days = project
    assert run(days[33]).exit_code == 0
    frame = market.bars[SYMBOLS[1]]
    write_symbol(SYMBOLS[1], frame[frame.index < days[34]])  # 当天这只证券的数据没取到
    control.set_value("stages.validate", False, "数据源出问题，先关掉")
    assert run(days[34]).exit_code == 0
    write_symbol(SYMBOLS[1], frame)  # 第二天数据补齐
    control.set_value("stages.validate", True, "恢复")
    after = run(days[35])
    assert "回放核对不一致" not in after.output, after.output
    assert after.exit_code == 0
    assert ledger.load_account("acct").last_day == key(days[35])


def _book_a_day_with_an_unconfirmed_split(project, monkeypatch):
    """返回（折算日，记账前的净值，run_account 的结果，折算确认之后的行情）。"""
    market, days = project
    ledger.advance("acct", days[45], market)
    held = sorted(ledger.load_account("acct").positions)
    assert held, "测试需要账户此时有持仓"
    symbol, split_day = held[0], days[46]
    bars = dict(market.bars)
    halved = bars[symbol].copy()
    halved.loc[halved.index >= split_day, ["open", "high", "low", "close"]] /= 2
    bars[symbol] = halved
    seen_today = make_market(bars, {}, days)  # 折算记录未确认：不在行情对象里
    monkeypatch.setattr(daily, "load_market", lambda name, upto: seen_today)
    problems = [validate.Problem("error", symbol, f"有 1 条除权除息记录未获确认：{key(split_day)}")]
    before = ledger.read_journal("acct")[-1]["record"]["nav"]
    result = daily.run_account(
        "acct", split_day.date(), load_risk(), problems,
        controls=control.Controls(validate=False, report=False),
    )  # fmt: skip
    confirmed = make_market(bars, {symbol: make_actions(symbol, [(split_day, 0.0, 2.0)])}, days)
    return split_day, before, result, confirmed


def test_unconfirmed_corporate_action_is_never_bypassed(project, monkeypatch):
    """持仓的证券今天 1 拆 2，行情已确认、折算记录还没被确认（MarketData 只装已确认的事件）。

    应当：无论校验这道闸开没开，这一天都不能记账——价格已经减半而份额没有折算。
    实际：validate 关掉后照常记账，净值当天掉一半。
    """
    split_day, before, result, _ = _book_a_day_with_an_unconfirmed_split(project, monkeypatch)
    nav = ledger.read_journal("acct")[-1]["record"]["nav"]
    assert result.advanced == [], (
        f"未确认的折算被绕过了：{key(split_day)} 记了账，净值 {before:.4f} → {nav:.4f}"
    )


def test_day_booked_before_the_split_was_confirmed_replays_afterwards(project, monkeypatch):
    """接上一条：那一天既然记了账，折算记录确认之后重放也应当一致。实际对不上，账户停住。"""
    _, _, _, confirmed = _book_a_day_with_an_unconfirmed_split(project, monkeypatch)
    found = ledger.verify("acct", confirmed)
    assert found == [], "；".join(str(m)[:90] for m in found[:4])


def test_validate_off_is_recorded_in_the_journal(project):
    """validate 关着时记下的日子，日志里应当留有记号（哪些校验错误被放过了），日后对不上时才查得到原因。"""
    market, days = project
    assert run(days[33]).exit_code == 0
    frame = market.bars[SYMBOLS[1]]
    write_symbol(SYMBOLS[1], frame[frame.index < days[34]])
    control.set_value("stages.validate", False, "测试")
    assert run(days[34]).exit_code == 0
    entry = ledger.read_journal("acct")[-1]
    assert entry["date"] == key(days[34])
    assert "validate" in json.dumps(entry), "日志条目里没有任何地方记下这一天是关着校验记的"
