"""策略、指标、研究规程的测试。"""

import math

import numpy as np
import pandas as pd
import pytest
from conftest import make_bars, make_costs, make_market, make_universe

from quant.backtest import metrics
from quant.research import protocol as rp
from quant.strategy.etf_rotation import EtfRotation, is_signal_day

# ---------------------------------------------------------------- 动量轮动


def _trend_market(n=30):
    """A 每天涨 1%，B 每天跌 0.5%，C 不动，D 只有最后 5 天有行情。"""
    days = pd.bdate_range("2026-01-05", periods=n)
    bars = {
        "A": make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days)}),
        "B": make_bars({d: (2.0 * 0.995**i,) * 2 for i, d in enumerate(days)}),
        "C": make_bars({d: (2.0, 2.0) for d in days}),
        "D": make_bars({d: (2.0 * 1.05**i,) * 2 for i, d in enumerate(days[-5:])}),
    }
    return make_market(bars, days=days), days


def test_scores_are_lookback_returns_ranked_high_to_low():
    market, days = _trend_market()
    strategy = EtfRotation(["A", "B", "C", "D"], lookback=10)
    scores = strategy.scores(market.view(days[-1]))
    assert list(scores.index) == ["A", "C", "B"]  # D 的历史不够长，不参与
    assert scores["A"] == pytest.approx(1.01**10 - 1)
    assert scores["B"] == pytest.approx(0.995**10 - 1)


def test_only_positive_momentum_is_held():
    market, days = _trend_market()
    view = market.view(days[-1])
    assert EtfRotation(["A", "B", "C"], lookback=10, top_k=1).target_weights(view, []) == {"A": 1.0}
    # 持有 2 只时：C 的动量恰为 0、B 为负，都不合格，空出的一半留作现金
    assert EtfRotation(["A", "B", "C"], lookback=10, top_k=2).target_weights(view, []) == {"A": 0.5}
    assert EtfRotation(["B", "C"], lookback=10).target_weights(view, []) == {}
    loose = EtfRotation(["A", "B", "C"], lookback=10, top_k=2, min_momentum=-1.0)
    assert loose.target_weights(view, []) == {"A": 0.5, "C": 0.5}


def test_not_enough_history_means_no_position():
    market, days = _trend_market()
    strategy = EtfRotation(["A", "B", "C"], lookback=10)
    assert strategy.target_weights(market.view(days[9]), []) == {}  # 只有 10 根，需要 11 根
    assert strategy.target_weights(market.view(days[10]), []) == {"A": 1.0}


def test_symbol_without_a_bar_today_is_not_selected():
    days = pd.bdate_range("2026-01-05", periods=15)
    a = make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days[:-1])})  # 最后一天停牌
    c = make_bars({d: (2.0 * 1.001**i,) * 2 for i, d in enumerate(days)})
    market = make_market({"A": a, "C": c}, days=days)
    weights = EtfRotation(["A", "C"], lookback=5).target_weights(market.view(days[-1]), [])
    assert weights == {"C": 1.0}


def test_held_symbol_that_cannot_be_sold_today_keeps_its_slot():
    days = pd.bdate_range("2026-01-05", periods=15)
    a = make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days[:-1])})  # 最后一天停牌
    b = make_bars({d: (2.0 * 1.002**i,) * 2 for i, d in enumerate(days)})
    c = make_bars({d: (2.0 * 1.001**i,) * 2 for i, d in enumerate(days)})
    market = make_market({"A": a, "B": b, "C": c}, days=days)
    view = market.view(days[-1])
    two = EtfRotation(["A", "B", "C"], lookback=5, top_k=2)
    # 没有持仓时照常选 2 只；持有的 A 停牌卖不掉时，它占掉一个名额，只再选 1 只，各占一半
    assert two.target_weights(view, []) == {"B": 0.5, "C": 0.5}
    assert two.target_weights(view, ["A"]) == {"B": 0.5}
    assert two.target_weights(view, ["A", "B"]) == {"B": 0.5}
    # 只持有 1 只的设定下，名额已经被占满，不再买别的
    assert EtfRotation(["A", "B", "C"], lookback=5).target_weights(view, ["A"]) == {}


def test_ties_are_broken_by_symbol_so_results_are_reproducible():
    days = pd.bdate_range("2026-01-05", periods=12)
    same = {d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days)}
    market = make_market({"B": make_bars(same), "A": make_bars(same)}, days=days)
    assert EtfRotation(["B", "A"], lookback=5).target_weights(market.view(days[-1]), []) == {
        "A": 1.0
    }


def test_hold_rank_keeps_a_holding_that_is_still_near_the_top():
    market, days = _trend_market()
    view = market.view(days[-1])
    sticky = EtfRotation(["A", "B", "C"], lookback=10, top_k=1, hold_rank=2, min_momentum=-1.0)
    assert sticky.target_weights(view, ["C"]) == {"C": 1.0}  # C 排第 2，继续持有
    assert sticky.target_weights(view, ["B"]) == {"A": 1.0}  # B 排第 3，换成第 1 名
    assert sticky.target_weights(view, []) == {"A": 1.0}


def test_strategy_is_stateless():
    market, days = _trend_market()
    strategy = EtfRotation(["A", "B", "C"], lookback=10)
    first = strategy.target_weights(market.view(days[-1]), [])
    strategy.target_weights(market.view(days[15]), ["B"])
    assert strategy.target_weights(market.view(days[-1]), []) == first


def test_dividend_does_not_look_like_a_price_drop():
    from conftest import make_actions

    days = pd.bdate_range("2026-01-05", periods=12)
    rows = {d: (2.0, 2.0) for d in days[:8]} | {d: (1.9, 1.9) for d in days[8:]}
    market = make_market(
        {"A": make_bars(rows)}, {"A": make_actions("A", [(days[8], 0.1, 1.0)])}, days
    )
    scores = EtfRotation(["A"], lookback=5).scores(market.view(days[-1]))
    assert scores["A"] == pytest.approx(0.0)


@pytest.mark.parametrize("kwargs", [{"lookback": 0}, {"top_k": 0}, {"frequency": "hourly"},
                                    {"top_k": 2, "hold_rank": 1}])  # fmt: skip
def test_bad_parameters_are_refused(kwargs):
    with pytest.raises(ValueError):
        EtfRotation(["A"], **kwargs)


def test_signal_days(quant_home):
    # 2026-01-05 是周一，测试日历只含工作日
    friday, thursday = pd.Timestamp("2026-01-09"), pd.Timestamp("2026-01-08")
    assert is_signal_day(friday, "weekly") and not is_signal_day(thursday, "weekly")
    assert is_signal_day(pd.Timestamp("2026-01-30"), "monthly")
    assert not is_signal_day(pd.Timestamp("2026-01-29"), "monthly")
    assert not is_signal_day(pd.Timestamp("2026-01-10"), "weekly")  # 周六不是交易日


def test_week_whose_friday_is_a_holiday(quant_home):
    from quant.data import calendar

    days = pd.bdate_range("2025-01-01", "2027-12-31").drop(pd.Timestamp("2026-01-09"))
    pd.DataFrame({"date": days}).to_parquet(calendar.calendar_path(), index=False)
    calendar._load.cache_clear()
    assert is_signal_day(pd.Timestamp("2026-01-08"), "weekly")  # 周五休市，周四是本周最后一个交易日


def test_calendar_that_ends_too_early_is_an_error_not_a_guess(quant_home):
    from quant.data import calendar

    days = pd.bdate_range("2025-01-01", "2026-01-07")  # 日历只到周三
    pd.DataFrame({"date": days}).to_parquet(calendar.calendar_path(), index=False)
    calendar._load.cache_clear()
    with pytest.raises(calendar.CalendarError, match="需要更新"):
        is_signal_day(pd.Timestamp("2026-01-07"), "weekly")


def test_year_end_week_is_decided_without_next_years_calendar(quant_home):
    from quant.data import calendar

    days = pd.bdate_range("2025-01-01", "2026-12-31")  # 2026-12-31 是周四，周五是元旦
    pd.DataFrame({"date": days}).to_parquet(calendar.calendar_path(), index=False)
    calendar._load.cache_clear()
    assert is_signal_day(pd.Timestamp("2026-12-31"), "weekly")


# ---------------------------------------------------------------- 指标


def _nav(values, start="2026-01-01"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype="float64")


def test_summary_on_a_hand_computed_series():
    nav = _nav([1.0, 1.1, 0.99, 1.089])  # 日收益 +10%、−10%、+10%
    s = metrics.summarize(nav)
    assert s["days"] == 3
    assert s["total_return"] == pytest.approx(0.089)
    assert s["annual_return"] == pytest.approx(1.089 ** (244 / 3) - 1)
    returns = np.array([0.1, -0.1, 0.1])
    assert s["annual_volatility"] == pytest.approx(returns.std(ddof=1) * math.sqrt(244))
    assert s["sharpe"] == pytest.approx(returns.mean() / returns.std(ddof=1) * math.sqrt(244))
    assert s["max_drawdown"] == pytest.approx(-0.1)


def test_drawdown_dates_and_recovery():
    nav = _nav([1.0, 1.2, 0.9, 1.0, 1.2, 1.3])
    info = metrics.max_drawdown_info(nav)
    assert info["max_drawdown"] == pytest.approx(-0.25)
    assert (info["peak"], info["trough"], info["recovered"]) == (
        "2026-01-02",
        "2026-01-05",
        "2026-01-07",
    )
    assert info["longest_underwater_days"] == 2
    assert metrics.max_drawdown_info(_nav([1.0, 1.2, 0.9]))["recovered"] is None


def test_yearly_returns_chain_to_total_return():
    nav = pd.Series([1.0, 1.1, 1.21, 1.331],
                    index=pd.to_datetime(["2024-12-31", "2025-06-30", "2025-12-31", "2026-06-30"]))  # fmt: skip
    yearly = metrics.yearly_returns(nav)
    assert yearly.to_dict() == pytest.approx({2024: 0.0, 2025: 0.21, 2026: 0.1})
    assert (1 + yearly).prod() == pytest.approx(1.331)


def test_relative_metrics_of_identical_series_are_zero():
    nav = _nav([1.0, 1.01, 1.03, 1.02, 1.05])
    out = metrics.relative(nav, nav.copy())
    assert out["excess_annual_return"] == pytest.approx(0.0)
    assert out["tracking_error"] == pytest.approx(0.0)
    assert out["correlation"] == pytest.approx(1.0)


def test_trading_stats_turnover_and_fees():
    fills = pd.DataFrame({
        "side": ["buy", "sell"], "amount": [20000.0, 20000.0], "quantity": [10000, 10000],
        "price": [2.002, 1.998], "open_price": [2.0, 2.0], "commission": [5.0, 5.0],
        "stamp_duty": [0.0, 0.0], "transfer_fee": [0.0, 0.0],
    })  # fmt: skip
    out = metrics.trading_stats(fills, pd.Series([20000.0, 20000.0]), years=1.0)
    assert out["annual_turnover"] == pytest.approx(1.0)  # 买卖各一次，合计 4 万 ÷ 2 ÷ 2 万
    assert out["fees_per_year_pct"] == pytest.approx(10 / 20000)
    assert out["slippage_cost"] == pytest.approx(0.002 * 10000 * 2)  # 买贵 20 元、卖便宜 20 元


# ---------------------------------------------------------------- 研究规程


def _protocol():
    periods = {
        "design": (pd.Timestamp("2026-01-05"), pd.Timestamp("2026-02-27")),
        "validation": (pd.Timestamp("2026-03-02"), pd.Timestamp("2026-04-30")),
        "holdout": (pd.Timestamp("2026-05-04"), pd.Timestamp("2026-06-30")),
    }
    return rp.Protocol(periods, {"lookback": [5, 10], "top_k": [1]}, 0.5, 20000.0)


def test_holdout_is_sealed_by_default():
    protocol = _protocol()
    protocol.check_sealed(pd.Timestamp("2026-04-30"), unseal=False)
    with pytest.raises(rp.HoldoutSealed):
        protocol.check_sealed(pd.Timestamp("2026-05-04"), unseal=False)
    # 解了封还要写理由：只有 --unseal 不够（第 4 轮补的门，各条命令共用这一处判断）
    with pytest.raises(ValueError, match="--note"):
        protocol.check_sealed(pd.Timestamp("2026-05-04"), unseal=True)
    protocol.check_sealed(pd.Timestamp("2026-05-04"), unseal=True, note="定稿后的唯一一次验收")


def test_every_trial_is_logged_including_holdout_flag(quant_home):
    market, days = _trend_market(120)
    universe, protocol = make_universe("A", "B", "C"), _protocol()
    args = (market, universe, make_costs(), protocol, {"lookback": 5, "top_k": 1})
    rp.run_trial(*args, days[10], days[30], label="第一次")
    with pytest.raises(rp.HoldoutSealed):
        rp.run_trial(*args, days[10], pd.Timestamp("2026-05-29"), label="想偷看")
    with pytest.raises(ValueError, match="--note"):
        rp.run_trial(
            *args, days[10], pd.Timestamp("2026-05-29"), label="解了封没写理由", unseal=True
        )
    rp.run_trial(
        *args,
        days[10],
        pd.Timestamp("2026-05-29"),
        label="正式解封",
        unseal=True,
        note="定稿后的唯一一次验收",
    )
    trials = rp.read_trials()
    assert [(t["label"], t["holdout"]) for t in trials] == [("第一次", False), ("正式解封", True)]
    assert trials[0]["params"] == {"lookback": 5, "top_k": 1}
    assert "sharpe" in trials[0]["metrics"]


def test_real_protocol_file_is_consistent():
    from quant import paths

    protocol = rp.load_protocol(paths.Path(__file__).parents[1] / "config" / "research.toml")
    assert protocol.period("design")[1] < protocol.period("validation")[0]
    assert protocol.period("validation")[1] < protocol.holdout_start
    assert len(rp.grid(protocol)) == 14
    assert len(protocol.revisions) >= 2


def test_smoothed_choice_prefers_a_plateau_over_a_spike():
    table = pd.DataFrame({"top_k": [1] * 6, "lookback": [10, 20, 40, 60, 90, 120],
                          "sharpe": [0.2, 1.5, 0.1, 0.8, 0.9, 0.85]})  # fmt: skip
    # 20 的孤峰平滑后是 (0.2+1.5+0.1)/3 = 0.6；90 处在一片里，平滑后是 (0.8+0.9+0.85)/3 = 0.85
    assert rp.smoothed_choice(table)["params"] == {"lookback": 90, "top_k": 1}


def test_grid_edges_are_never_chosen():
    # 最初的规则会选中紧挨着孤峰的端点：1.09 和 0.36 两个值的平均高于中间任何三个值的平均
    table = pd.DataFrame({"top_k": [1] * 5, "lookback": [20, 40, 60, 90, 120],
                          "sharpe": [1.09, 0.36, 0.24, 0.12, 0.12]})  # fmt: skip
    assert rp.smoothed_choice(table)["params"] == {"lookback": 40, "top_k": 1}


def test_fragility_flags_edge_and_cliff():
    table = pd.DataFrame({"top_k": [1] * 3, "lookback": [20, 40, 60], "sharpe": [1.09, 0.36, 0.24]})
    notes = rp.fragility(table, {"lookback": 20, "top_k": 1})
    assert len(notes) == 2 and "最小" in notes[0] and "敏感" in notes[1]
    flat = pd.DataFrame({"top_k": [1] * 3, "lookback": [20, 40, 60], "sharpe": [0.8, 0.9, 0.85]})
    assert rp.fragility(flat, {"lookback": 40, "top_k": 1}) == []


def test_equal_weight_benchmark_by_hand():
    days = pd.bdate_range("2026-01-05", periods=3)
    a = make_bars({days[0]: (1.0, 1.0), days[1]: (1.1, 1.1), days[2]: (1.1, 1.1)})
    b = make_bars({days[0]: (1.0, 1.0), days[1]: (1.0, 1.0), days[2]: (0.9, 0.9)})
    market = make_market({"A": a, "B": b}, days=days)
    nav = rp.equal_weight_index(market, ["A", "B"], days[1], days[2])
    # 第 2 天：(10% + 0) / 2 = 5%；第 3 天：(0 − 10%) / 2 = −5%
    assert nav.tolist() == pytest.approx([1.0, 1.05, 1.05 * 0.95])
