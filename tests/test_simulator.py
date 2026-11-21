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


def test_gap_up_open_reduces_quantity_to_what_cash_allows():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.05, 2.05), D[2]: (2.05, 2.05)})
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, days=D[:3])
    fill = result.records[1].fills[0]
    # 20000 ÷ 2.05 = 9756 → 9700 份，19885 + 5 = 19890
    assert fill.quantity == 9700
    assert result.records[1].cash == pytest.approx(110.0)
    assert "现金不足" in result.records[1].rejected[0]["reason"]
    # 因为现金不够而少买的部分不顺延
    assert result.records[2].fills == [] and result.records[2].rejected == []


def test_limit_up_open_blocks_buy_then_fills_next_day():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.2, 2.2), D[2]: (2.1, 2.1), D[3]: (2.1, 2.1)})
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, days=D[:4])
    assert result.records[1].fills == []
    assert "涨停" in result.records[1].rejected[0]["reason"]
    # 顺延到下一日。数量仍是信号日算出的 9900，但现金只够 9500（19950 + 5）
    assert result.records[2].fills[0].quantity == 9500


def test_limit_down_open_blocks_sell():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.0), D[3]: (1.8, 1.8),
                      D[4]: (1.7, 1.7)})  # fmt: skip
    result = _run({"A": bars}, {D[0]: {"A": 1.0}, D[2]: {}}, days=D[:5])
    assert result.records[3].fills == []
    assert "跌停" in result.records[3].rejected[0]["reason"]
    # 次日跌停价是 1.62，开盘 1.7 高于它，可以卖出
    assert result.records[4].fills[0].quantity == 9900
    assert result.records[4].positions == {}


def test_carry_unfilled_can_be_turned_off():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.2, 2.2), D[2]: (2.1, 2.1)})
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, days=D[:3],
                  config=SimConfig(carry_unfilled=False))  # fmt: skip
    assert result.records[2].fills == []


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
    assert result.records[1].rejected[0]["reason"].startswith("只成交了一部分")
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


def test_dividend_is_paid_in_cash_on_ex_date():
    bars = make_bars({D[0]: (2.0, 2.0), D[1]: (2.0, 2.0), D[2]: (2.0, 2.0), D[3]: (1.95, 1.95)})
    actions = {"A": make_actions("A", [(D[3], 0.05, 1.0)])}
    result = _run({"A": bars}, {D[0]: {"A": 1.0}}, actions=actions, days=D[:4])
    day = result.records[3]
    assert day.events == [{"type": "dividend", "symbol": "A", "per_share": 0.05, "amount": 495.0}]
    assert day.cash == pytest.approx(195.0 + 495.0)
    assert day.nav == pytest.approx(result.records[2].nav)  # 除息当天价格下跌正好被分红补上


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
    assert kinds == {"dividend", "split"}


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
    assert simulator.make_orders(account, {"A": 1.0}, D[0], equity) == []
    # 真的偏离很多时仍然会调整：目标降到一半
    orders = simulator.make_orders(account, {"A": 0.5}, D[0], equity)
    assert [(o.side, o.quantity) for o in orders] == [("sell", 200)]
