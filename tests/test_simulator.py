"""撮合与逐日推进的场景测试。每个场景的期望值都是手算的。"""

import numpy as np
import pandas as pd
import pytest
from conftest import (
    DAYS,
    Scripted,
    flat_bars,
    make_actions,
    make_bars,
    make_costs,
    make_market,
    make_universe,
)

from quant.backtest.account import Account
from quant.backtest.runner import run_backtest
from quant.backtest.simulator import SimConfig, Simulator
from quant.strategy.etf_rotation import EtfRotation

D = DAYS


def _run(
    bars, plan, *, actions=None, costs=None, universe=None, config=None, cash=20000, days=None
):
    universe = universe or make_universe(*bars)
    market = make_market(bars, actions)
    span = D if days is None else days
    return run_backtest(market, universe, costs or make_costs(), Scripted(plan),
                        span[0], span[-1], cash, config)  # fmt: skip


def test_buy_executes_next_day_at_open():
    result = _run({"A": flat_bars(2.0)}, {D[0]: {"A": 1.0}})
    first, second = result.records[0], result.records[1]
    # 信号日只生成委托：留 1% 现金，19800 ÷ 2.0 = 9900 份
    assert first.fills == [] and first.positions == {}
    assert [(o.symbol, o.side, o.quantity) for o in first.orders] == [("A", "buy", 9900)]
    assert first.nav == 1.0
    # 次日开盘成交：19800 + 佣金 5（19800 × 0.025% = 4.95，按最低 5 元）
    fill = second.fills[0]
    assert (fill.quantity, fill.price, fill.amount, fill.commission) == (9900, 2.0, 19800.0, 5.0)
    assert second.cash == pytest.approx(195.0)
    assert second.equity == pytest.approx(19995.0)
    assert second.nav == pytest.approx(0.99975)


def test_slippage_raises_buy_price_and_lowers_sell_price():
    costs = make_costs(slippage_rate=0.001)
    result = _run({"A": flat_bars(2.0)}, {D[0]: {"A": 1.0}, D[2]: {}}, costs=costs)
    buy, sell = result.records[1].fills[0], result.records[3].fills[0]
    assert buy.price == pytest.approx(2.002)
    assert buy.amount == pytest.approx(19819.8)
    assert sell.price == pytest.approx(1.998)
    # 现金：20000 − 19819.8 − 5 + 9900 × 1.998 − 5
    assert result.records[3].cash == pytest.approx(20000 - 19819.8 - 5 + 19780.2 - 5)


def test_gap_up_within_the_band_reduces_quantity_to_what_cash_allows():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.03, 2.03), D[2]: (2.03, 2.03)})
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, days=D[:3])
    fill = result.records[1].fills[0]
    # 限价 2.0 × 1.02 = 2.04，开盘 2.03 在限价内。20000 ÷ 2.03 = 9852 → 9800 份，19894 + 5 = 19899
    assert (fill.quantity, fill.price, fill.amount) == (9800, 2.03, 19894.0)
    assert result.records[1].cash == pytest.approx(101.0)
    # 少买的 100 份值 203 元，不到总资产的 5%：放弃。一笔委托只留一条说明
    assert [r["reason"] for r in result.records[1].rejected] == [
        "只成交了一部分（现金不足）；剩余金额太小，放弃"
    ]
    assert result.records[1].rejected[0]["quantity"] == 100
    assert result.records[2].fills == [] and result.records[2].rejected == []


def test_open_above_the_price_band_defers_the_buy():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.05, 2.05), D[2]: (2.05, 2.05)})
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, days=D[:3])
    # 开盘 2.05 高于限价 2.04：实盘里挂 2.04 的限价单不会成交，回测也不成交
    assert result.records[1].fills == []
    assert result.records[1].rejected[0]["reason"] == "开盘价 2.05 高于限价 2.04"
    # 次日的参考价是 2.05，开盘 2.05 在限价内。20000 ÷ 2.05 = 9756 → 9700 份，19885 + 5 = 19890
    fill = result.records[2].fills[0]
    assert (fill.quantity, fill.price) == (9700, 2.05)
    assert result.records[2].cash == pytest.approx(110.0)


def test_sell_goes_through_at_a_gap_down_open_because_sells_have_no_price_floor():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.0), D[3]: (1.9, 1.9),
                      D[4]: (1.9, 1.9)})  # fmt: skip
    plan = {D[0]: {"A": 1.0}, D[2]: {}}
    result = _run({"A": bars}, plan, days=D[:5])
    # 退出信号是唯一的风控：低开 5% 也按开盘价卖出，只有开盘跌停（1.8）才卖不掉
    fill = result.records[3].fills[0]
    assert (fill.side, fill.quantity, fill.price) == ("sell", 9900, 1.9)
    assert result.records[3].positions == {} and result.records[3].rejected == []


def test_optional_sell_band_defers_a_sell_below_it():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.0), D[3]: (1.95, 1.95),
                      D[4]: (1.95, 1.95)})  # fmt: skip
    plan = {D[0]: {"A": 1.0}, D[2]: {}}
    result = _run({"A": bars}, plan, days=D[:5], config=SimConfig(sell_band=0.02))
    # 设了卖出限价时：2.0 × 0.98 = 1.96，开盘 1.95 低于它，顺延
    assert result.records[3].fills == []
    assert result.records[3].rejected[0]["reason"] == "开盘价 1.95 低于限价 1.96"
    assert result.records[3].positions == {"A": 9900}
    # 次日参考价 1.95，按 1.95 卖出
    fill = result.records[4].fills[0]
    assert (fill.side, fill.quantity, fill.price) == ("sell", 9900, 1.95)


def test_fill_price_is_rounded_to_the_tick_against_us():
    # 0.5 元的 ETF，滑点 0.05% 只有 0.00025 元，不足一个报价单位：买入向上取到 0.501，卖出向下取到 0.499
    costs = make_costs(slippage_rate=0.0005)
    result = _run({"A": flat_bars(0.5)}, {D[0]: {"A": 1.0}, D[2]: {}}, costs=costs, days=D[:4])
    buy, sell = result.records[1].fills[0], result.records[3].fills[0]
    assert (buy.price, sell.price) == (0.501, 0.499)
    # 19800 ÷ 0.5 = 39600 份；39600 × 0.501 = 19839.6
    assert (buy.quantity, buy.amount) == (39600, 19839.6)


def test_limit_up_open_blocks_buy_then_fills_next_day():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.2, 2.2), D[2]: (2.1, 2.1), D[3]: (2.1, 2.1)})
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, days=D[:4])
    assert result.records[1].fills == []
    assert "涨停" in result.records[1].rejected[0]["reason"]
    # 顺延到下一日。数量仍是信号日算出的 9900，但现金只够 9500（19950 + 5）
    assert result.records[2].fills[0].quantity == 9500
    # 剩下的 400 份值 840 元，不到总资产的 5%，放弃
    assert "放弃" in result.records[2].rejected[0]["reason"]
    assert result.records[3].fills == [] and result.records[3].rejected == []


def test_limit_down_open_blocks_sell():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.0), D[3]: (1.8, 1.8),
                      D[4]: (1.78, 1.78)})  # fmt: skip
    result = _run({"A": bars}, {D[0]: {"A": 1.0}, D[2]: {}}, days=D[:5])
    assert result.records[3].fills == []
    assert "跌停" in result.records[3].rejected[0]["reason"]
    # 次日参考价 1.8：跌停价 1.62，开盘 1.78 高于它，可以卖出
    assert result.records[4].fills[0].quantity == 9900
    assert result.records[4].positions == {}


def test_buy_waits_while_the_sell_that_funds_it_is_delayed():
    a = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.0), D[3]: (1.8, 1.8),
                   D[4]: (1.78, 1.78)})  # fmt: skip
    bars = {"A": a, "B": flat_bars(4.0, days=D[:6])}
    result = _run(bars, {D[0]: {"A": 1.0}, D[2]: {"B": 1.0}}, days=D[:6])
    # D[3]：A 开盘跌停卖不掉；买 B 的 4900 份没有钱（现金 195），但卖单还在等，买单保留
    blocked = result.records[3]
    assert blocked.fills == []
    assert [(r["symbol"], r["reason"]) for r in blocked.rejected] == [
        ("A", "开盘即跌停（1.8）"), ("B", "可成交数量为 0（现金不足）")]  # fmt: skip
    # D[4]：A 以 1.78 卖出，17622 − 5；现金 195 + 17617 = 17812，买 B 4400 份（17600 + 5）
    done = result.records[4]
    assert [(f.symbol, f.side, f.quantity) for f in done.fills] == [("A", "sell", 9900),
                                                                     ("B", "buy", 4400)]  # fmt: skip
    assert done.cash == pytest.approx(207.0)
    # 还差 500 份（2000 元，超过总资产的 5%），但卖单已经没有了、现金 207 不够一手 400：放弃
    assert done.rejected[-1]["reason"] == (
        "只成交了一部分（现金不足）；现金不够一手且没有待成交的卖单，放弃"
    )
    assert done.positions == {"B": 4400}
    assert result.records[5].fills == [] and result.records[5].rejected == []


def test_suspended_day_cannot_trade_and_is_valued_at_last_close():
    a = make_bars({d: (2.0, 2.0) for d in (D[0], D[1], D[2], D[4], D[5])})  # D[3] 停牌
    result = _run({"A": a}, {D[0]: {"A": 1.0}, D[2]: {}}, days=D[:6])
    suspended = result.records[3]
    assert suspended.fills == [] and "没有行情" in suspended.rejected[0]["reason"]
    assert suspended.stale == ["A"]
    assert suspended.equity == pytest.approx(19995.0)
    assert result.records[4].fills[0].side == "sell"


def test_volume_cap_splits_the_order_across_days():
    costs = make_costs(max_participation=0.05)
    result = _run({"A": flat_bars(2.0, volume=100000)}, {D[0]: {"A": 1.0}}, costs=costs, days=D[:4])
    # 每天最多 100000 × 5% = 5000 份
    assert [r.fills[0].quantity for r in result.records[1:3]] == [5000, 4900]
    assert (
        result.records[1].rejected[0]["reason"]
        == "只成交了一部分（受成交量或可卖数量限制），其余顺延"
    )
    assert result.records[3].fills == []


def test_sell_proceeds_fund_same_day_buys():
    bars = {"A": flat_bars(2.0), "B": flat_bars(4.0)}
    result = _run(bars, {D[0]: {"A": 1.0}, D[2]: {"B": 1.0}}, days=D[:4])
    day = result.records[3]
    assert [(f.symbol, f.side, f.quantity) for f in day.fills] == [("A", "sell", 9900),
                                                                    ("B", "buy", 4900)]  # fmt: skip
    # 买 B 的数量在信号日算出：总资产 19995 × 99% ÷ 4.0 = 4948 → 4900 份
    # 现金：195 + 19800 − 5 − 19600 − 5
    assert day.cash == pytest.approx(385.0)
    assert day.positions == {"B": 4900}


LONG = pd.bdate_range("2026-01-05", periods=14)


def _dividend_case():
    rows = {d: (2.0, 2.0) for d in LONG[:3]} | {d: (1.95, 1.95) for d in LONG[3:]}
    bars = {"A": make_bars(rows)}
    actions = {"A": make_actions("A", [(LONG[3], 0.05, 1.0)])}
    return bars, actions


def test_dividend_is_booked_as_receivable_and_paid_after_the_lag():
    bars, actions = _dividend_case()
    market = make_market(bars, actions, LONG)
    result = run_backtest(market, make_universe("A"), make_costs(), Scripted({LONG[0]: {"A": 1.0}}),
                          LONG[0], LONG[-1], 20000)  # fmt: skip
    day = result.records[3]
    # 9900 份 × 0.05 = 495 元，除息当天记为应收，现金不变
    assert day.events == [{"type": "dividend", "symbol": "A", "ex_date": "2026-01-08",
                           "per_share": 0.05, "amount": 495.0, "lag": 7}]  # fmt: skip
    assert (day.cash, day.receivable) == (195.0, 495.0)
    assert day.equity == pytest.approx(195.0 + 495.0 + 9900 * 1.95)
    assert day.nav == pytest.approx(result.records[2].nav)  # 除息当天价格下跌正好被应收补上
    # 之后 6 个交易日钱还没到，第 7 个交易日转入现金；总资产始终不变
    assert [r.cash for r in result.records[4:10]] == [195.0] * 6
    paid = result.records[10]
    assert paid.events == [{"type": "dividend_received", "amount": 495.0}]
    assert (paid.cash, paid.receivable) == (690.0, 0.0)
    assert {r.equity for r in result.records[3:]} == {19995.0}


def test_dividend_arrival_does_not_depend_on_how_far_the_calendar_extends():
    """交易日历只排到当年年底。到账日如果要用未来的日历推算，年末的分红日后重算会对不上。"""
    bars, actions = _dividend_case()
    universe, plan = make_universe("A"), {LONG[0]: {"A": 1.0}}
    full = Simulator(make_market(bars, actions, LONG), universe, make_costs(), Scripted(plan))
    account = Account.open(20000)
    straight = [full.step(account, day).to_dict() for day in LONG]

    account = Account.open(20000)
    short = []
    for day in LONG:
        known = make_market(bars, actions, LONG[LONG <= day])  # 日历只到当天
        simulator = Simulator(known, universe, make_costs(), Scripted(plan))
        short.append(simulator.step(account, day).to_dict())
    assert short == straight


def test_dividend_on_a_suspended_ex_date_takes_effect_on_resumption():
    rows = {d: (2.0, 2.0) for d in D[:3]} | {d: (1.95, 1.95) for d in D[4:6]}  # D[3] 停牌
    actions = {"A": make_actions("A", [(D[3], 0.05, 1.0)])}
    result = _run({"A": make_bars(rows)}, {D[0]: {"A": 1.0}}, actions=actions, days=D[:6])
    assert result.records[3].events == [] and result.records[3].stale == ["A"]
    assert result.records[4].events[0]["type"] == "dividend"
    assert {round(r.nav, 6) for r in result.records[1:]} == {0.99975}  # 全程没有净值跳变


def test_split_scales_shares_and_keeps_nav():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (0.4, 0.4)})
    actions = {"A": make_actions("A", [(D[2], 0.0, 5.0)])}
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, actions=actions, days=D[:3])
    day = result.records[2]
    assert day.positions == {"A": 49500}
    assert day.events[0]["type"] == "split"
    assert day.nav == pytest.approx(result.records[1].nav)


def test_consolidation_floors_shares_and_odd_lot_sells_only_on_exit():
    price = 2.0 / 0.36555  # 合并后的价格，约 5.4712
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (price, price),
                      D[3]: (price, price)})  # fmt: skip
    actions = {"A": make_actions("A", [(D[2], 0.0, 0.36555)])}
    result = _run({"A": bars}, {D[0]: {"A": 1.0}, D[2]: {}}, actions=actions, days=D[:4])
    assert result.records[2].positions == {"A": 3618}  # 9900 × 0.36555 = 3618.945，零头舍去
    exit_fill = result.records[3].fills[0]
    assert exit_fill.quantity == 3618  # 清仓时不足一手的 18 份一并卖出
    assert result.records[3].positions == {}


def test_pending_order_is_rescaled_when_split_happens_before_execution():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (0.4, 0.4), D[2]: (0.4, 0.4)})
    actions = {"A": make_actions("A", [(D[1], 0.0, 5.0)])}
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, actions=actions, days=D[:3])
    assert result.records[1].fills[0].quantity == 49500


def test_small_drift_does_not_trigger_rebalance():
    a = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.06), D[3]: (2.06, 2.06)})
    bars = {"A": a, "B": flat_bars(4.0, days=D[:4])}
    half = {"A": 0.5, "B": 0.5}
    result = _run(bars, {D[0]: half, D[2]: half}, days=D[:4])
    assert len(result.records[1].fills) == 2
    assert result.records[2].orders == []  # A 涨了 3%，偏离远小于 5% 的阈值
    assert result.records[3].fills == []


def test_large_drift_triggers_rebalance():
    a = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.6), D[3]: (2.6, 2.6)})
    bars = {"A": a, "B": flat_bars(4.0, days=D[:4])}
    half = {"A": 0.5, "B": 0.5}
    universe = make_universe("A", "B", pct=0.5)
    result = _run(bars, {D[0]: half, D[2]: half}, days=D[:4], universe=universe)
    sides = {(f.symbol, f.side) for f in result.records[3].fills}
    assert sides == {("A", "sell"), ("B", "buy")}


def test_deposit_does_not_move_nav_and_is_investable():
    market = make_market({"A": flat_bars(2.0)})
    simulator = Simulator(market, make_universe("A"), make_costs(), Scripted({D[0]: {"A": 1.0},
                                                                             D[2]: {"A": 1.0}}))  # fmt: skip
    account = Account.open(20000)
    simulator.step(account, D[0])
    before = simulator.step(account, D[1])
    after = simulator.step(account, D[2], deposit=10000)
    assert after.nav == pytest.approx(before.nav)
    assert after.equity == pytest.approx(before.equity + 10000)
    assert after.orders[0].side == "buy"  # 新的资金在下一个信号里被用上
    assert account.contributed == 30000


def test_strategy_sees_only_past_data_and_current_holdings():
    strategy = Scripted({D[0]: {"A": 1.0}, D[2]: {"A": 1.0}})
    market = make_market({"A": flat_bars(2.0)})
    run_backtest(market, make_universe("A"), make_costs(), strategy, D[0], D[3])
    assert strategy.seen == [(D[0], []), (D[2], ["A"])]
    view = market.view(D[2])
    assert view.adjusted_close(["A"]).index.max() == D[2]


def test_view_beyond_truncation_is_refused():
    market = make_market({"A": flat_bars(2.0)}).truncated(D[3])
    assert market.bar("A", D[4]) is None
    with pytest.raises(ValueError, match="数据只到"):
        market.view(D[4])


@pytest.mark.parametrize("weights", [{"A": 1.2}, {"A": -0.1}, {"A": float("nan")}])
def test_bad_weights_are_refused(weights):
    with pytest.raises(ValueError, match="目标权重"):
        _run({"A": flat_bars(2.0)}, {D[0]: weights})


def test_symbol_outside_universe_is_refused():
    with pytest.raises(ValueError, match="标的池以外"):
        _run({"A": flat_bars(2.0)}, {D[0]: {"Z": 1.0}})


def test_selecting_a_symbol_without_a_bar_is_refused():
    a = make_bars({D[1]: (2.0, 2.0)})
    with pytest.raises(ValueError, match="没有行情"):
        _run({"A": a}, {D[0]: {"A": 1.0}}, days=D[:2])


def test_step_refuses_to_go_backwards():
    market = make_market({"A": flat_bars(2.0)})
    simulator = Simulator(market, make_universe("A"), make_costs(), Scripted({}))
    account = Account.open(20000)
    simulator.step(account, D[1])
    with pytest.raises(ValueError, match="不晚于"):
        simulator.step(account, D[1])


# ---- 用随机行情做的整体性检查


def _random_market(seed=7, n=160, symbols=("A", "B", "C")):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2026-01-05", periods=n)
    bars = {}
    for symbol in symbols:
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, n))), 3)
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n)), 3)
        bars[symbol] = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
    actions = {"A": make_actions("A", [(days[80], 0.03, 1.0)]),
               "B": make_actions("B", [(days[100], 0.0, 2.0)])}  # fmt: skip
    # B 在拆分日价格减半
    bars["B"].loc[days[100] :, ["open", "high", "low", "close"]] /= 2
    return make_market(bars, actions, days), days


def _records(result):
    return [r.to_dict() for r in result.records]


def test_results_do_not_depend_on_future_data(quant_home):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C"), make_costs(slippage_rate=0.0005)

    def run(data, end):
        strategy = EtfRotation(["A", "B", "C"], lookback=20, top_k=1)
        return _records(run_backtest(data, universe, costs, strategy, days[30], end))

    full = run(market, days[-1])
    assert sum(len(r["fills"]) for r in full) > 6  # 确实发生了多次换仓，测试才有意义
    for cut in (45, 80, 100, 101, 130):
        partial = run(market.truncated(days[cut]), days[cut])
        assert partial == full[: len(partial)], f"截到第 {cut} 天时结果与完整回测不一致"


def test_resuming_from_saved_state_gives_identical_results(quant_home):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C"), make_costs(slippage_rate=0.0005)
    span = days[30:]

    def simulator():
        return Simulator(market, universe, costs, EtfRotation(["A", "B", "C"], lookback=20))

    account = Account.open(20000)
    straight = [simulator().step(account, day).to_dict() for day in span]

    account = Account.open(20000)
    resumed = []
    for day in span:
        account = Account.from_dict(account.to_dict())  # 每天都存盘再读回，并换一个新的模拟器
        resumed.append(simulator().step(account, day).to_dict())
    assert resumed == straight


def test_nav_is_continuous_across_dividend_and_split(quant_home):
    market, days = _random_market()
    result = run_backtest(market, make_universe("A", "B", "C"), make_costs(),
                          Scripted({days[30]: {"A": 0.5, "B": 0.5}}), days[30], days[-1])  # fmt: skip
    returns = result.nav.pct_change().dropna()
    assert returns.abs().max() < 0.05  # 分红日、拆分日都没有出现净值跳变
    kinds = set(result.events["type"])
    assert kinds == {"dividend", "dividend_received", "split"}


def test_high_priced_lot_is_not_sold_just_because_of_the_cash_buffer():
    # 设计期回测里实际出现过：国债 ETF 每份 108 元，一手一万多元。账户满仓 300 份、现金 150 元，
    # 按「预留 1% 现金再取整」算出的目标是 200 份（32373 ÷ 108.5 = 298 → 200），
    # 于是卖掉一手、之后再买回来。实际权重 99.5%，与目标 100% 只差 0.5%，不应调整
    from quant.backtest.account import Position

    market = make_market({"A": flat_bars(108.5)})
    simulator = Simulator(market, make_universe("A"), make_costs(), Scripted({}))
    account = Account(cash=150.0, units=30000.0, positions={"A": Position(300, 300, 32100.0)})
    equity, _ = simulator.equity(account, D[0])
    assert equity == 32700.0
    assert simulator.make_orders(account, {"A": 1.0}, D[0], equity) == ([], [])
    # 真的偏离很多时仍然会调整：目标降到一半
    orders, notes = simulator.make_orders(account, {"A": 0.5}, D[0], equity)
    assert [(o.side, o.quantity) for o in orders] == [("sell", 200)] and notes == []


def test_target_below_one_lot_is_recorded_not_silently_skipped():
    # 2 万元、目标各半仓：国债 ETF 一手 13000 元买不起，另一只照常买
    bars = {"A": flat_bars(130.0), "B": flat_bars(2.0)}
    result = _run(bars, {D[0]: {"A": 0.5, "B": 0.5}}, days=D[:2])
    first = result.records[0]
    assert [(o.symbol, o.quantity) for o in first.orders] == [("B", 4900)]
    assert first.signal == {"A": 0.5, "B": 0.5}
    (note,) = first.rejected
    assert note["symbol"] == "A" and "不足一手" in note["reason"]


def test_held_position_whose_target_is_below_one_lot_keeps_one_lot():
    """评审 A2 的 2.1：目标金额买不起一手时，已有的持仓留一手，不是全部卖掉。"""
    from quant.backtest.account import Position

    market = make_market({"A": flat_bars(100.0)})
    simulator = Simulator(market, make_universe("A"), make_costs(), Scripted({}))
    # 现金 15000 + 一手 10000 元（占 40%），目标 25%：6187 元买不起一手。留着这一手，不动
    account = Account(cash=15000.0, units=25000.0, positions={"A": Position(100, 100, 10000.0)})
    orders, notes = simulator.make_orders(account, {"A": 0.25}, D[0], 25000.0)
    assert orders == [] and "持仓保留 100 份" in notes[0]["reason"]
    # 持有三手时减到一手
    account = Account(cash=5000.0, units=35000.0, positions={"A": Position(300, 300, 30000.0)})
    orders, notes = simulator.make_orders(account, {"A": 0.25}, D[0], 35000.0)
    assert [(o.side, o.quantity, o.close_position) for o in orders] == [("sell", 200, False)]
    # 目标权重为 0 才是清仓
    orders, _ = simulator.make_orders(account, {}, D[0], 35000.0)
    assert [(o.side, o.quantity, o.close_position) for o in orders] == [("sell", 300, True)]


def test_buy_orders_are_whole_lots_even_when_the_position_has_an_odd_remainder():
    """评审 A2 的 2.2：合并后持仓带零头，加仓的买单仍然是整手。"""
    from quant.backtest.account import Position

    market = make_market({"A": flat_bars(2.0)})
    simulator = Simulator(market, make_universe("A"), make_costs(), Scripted({}))
    account = Account(cash=20000.0, units=24988.0, positions={"A": Position(2494, 2494, 4988.0)})
    # 可投资 24988 × 0.99 ÷ 2 = 12369 → 目标 12300 份，差 9806 份，下单 9800 份
    orders, _ = simulator.make_orders(account, {"A": 1.0}, D[0], 24988.0)
    assert [(o.side, o.quantity) for o in orders] == [("buy", 9800)]


def test_cannot_afford_one_lot_counts_the_commission():
    """评审 A2 的 2.3：现金 1011 元，一手 1008 元加 5 元佣金是 1013 元，买不起。"""
    from quant.backtest.account import Order

    market = make_market({"A": flat_bars(10.08)})
    simulator = Simulator(market, make_universe("A"), make_costs(), Scripted({}))

    def left_after_pruning(cash: float) -> tuple[list[int], list[dict]]:
        account = Account(cash=cash, units=30000.0)
        account.pending = [Order("A", "buy", 1000, "2026-01-02", False, 10.0)]
        rejected: list[dict] = []
        simulator._prune_buys(account, D[0], rejected)
        return [o.quantity for o in account.pending], rejected

    # 剩余 1000 份值 10080 元，远超总资产的 5%，所以只看买不买得起
    pending, rejected = left_after_pruning(1011.0)
    assert pending == [] and rejected[0]["reason"] == "现金不够一手且没有待成交的卖单，放弃"
    assert left_after_pruning(1013.0) == ([1000], [])


def test_held_symbol_without_a_bar_on_signal_day_keeps_its_pending_exit():
    a = make_bars(
        {d: (2.0, 2.0) for i, d in enumerate(D[:8]) if i not in (3, 4)}
    )  # D[3]、D[4] 停牌
    bars = {"A": a, "B": flat_bars(4.0, days=D[:8])}
    result = _run(bars, {D[0]: {"A": 1.0}, D[2]: {}, D[4]: {"B": 1.0}}, days=D[:8])
    # D[2] 决定清掉 A；D[3] 停牌卖不掉；D[4] 的新信号里 A 没有行情：清仓单保留，B 的买单照常生成
    signal_day = result.records[4]
    assert [(o.symbol, o.side) for o in signal_day.orders] == [("A", "sell"), ("B", "buy")]
    assert any("信号日没有行情" in r["reason"] for r in signal_day.rejected)
    # D[5] 复牌：先卖 A 再买 B
    assert [(f.symbol, f.side) for f in result.records[5].fills] == [("A", "sell"), ("B", "buy")]
    assert result.records[5].positions == {"B": 4900}
