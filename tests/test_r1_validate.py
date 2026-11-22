"""数据校验不是开关。

评审 R1 的原始用例（review/tests_r1/test_r1_validate.py）证明了「关掉校验」必然破坏重放：
带着残缺行情记下的一天，数据补齐后重算对不上；未确认的份额折算被放过时净值直接减半。
处理办法是取消这个开关。这里的用例断言取消之后的行为。
"""

from __future__ import annotations

import pytest
from conftest import make_market
from r1util import SYMBOLS, key, run, write_symbol

from quant import control
from quant.data import validate
from quant.execution.ticket import load_risk
from quant.paper import daily, ledger


def test_validate_cannot_be_switched_off(quant_home):
    with pytest.raises(control.ControlError, match="数据校验不能关闭"):
        control.set_value("stages.validate", False, "数据源出问题，先关掉")
    assert not control.control_path().exists() and control.read_changes() == []
    # 手工在文件里写 validate = false 同样被拒绝；写 true 无害
    control.control_path().parent.mkdir(parents=True, exist_ok=True)
    control.control_path().write_text("[stages]\nvalidate = false\n", encoding="utf-8")
    with pytest.raises(control.ControlError, match="数据校验不能关闭"):
        control.load()
    control.control_path().write_text("[stages]\nvalidate = true\n", encoding="utf-8")
    assert control.load() == control.Controls()


def test_a_day_with_missing_data_is_not_booked_and_books_normally_once_the_data_arrives(project):
    """当天缺一只证券的行情：不记账。第二天数据补齐后把两天一起补上，重放一致。"""
    market, days = project
    assert run(days[33]).exit_code == 0
    frame = market.bars[SYMBOLS[1]]
    write_symbol(SYMBOLS[1], frame[frame.index < days[34]])  # 当天这只证券的数据没取到
    blocked = run(days[34])
    assert blocked.exit_code == 1 and "数据校验没有通过" in blocked.output
    assert ledger.load_account("acct").last_day == key(days[33])
    write_symbol(SYMBOLS[1], frame)  # 第二天数据补齐
    after = run(days[35])
    assert after.exit_code == 0 and "回放核对不一致" not in after.output, after.output
    assert ledger.load_account("acct").last_day == key(days[35])
    assert ledger.verify("acct", daily.load_market("acct", days[35])) == []


def test_unconfirmed_corporate_action_always_stops_the_account(project, monkeypatch):
    """持仓的证券今天 1 拆 2，行情已确认、折算记录还没被确认：这一天不能记账。"""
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
    result = daily.run_account(
        "acct", split_day.date(), load_risk(), problems, controls=control.Controls(report=False)
    )
    assert result.advanced == [] and "数据校验没有通过" in result.halted
    assert ledger.load_account("acct").last_day == key(days[45])
