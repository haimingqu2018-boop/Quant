"""rotation 的新参数、fixed、日报里的排名表。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from conftest import make_bars, make_costs, make_market, make_universe

from quant import config as config_module
from quant.backtest.runner import run_backtest
from quant.ops import report
from quant.paper import ledger
from quant.strategy import etf_rotation as strategies
from quant.strategy.etf_rotation import EtfRotation

# ------------------------------------------------------------ P1：类型没查全的参数


@pytest.mark.parametrize(
    "extra",
    [
        {"trend_ma": 10.5},  # .tail(10.5) 在第一个信号日才报 TypeError
        {"hold_rank": 2.5},  # index[:2.5] 同上
        {"weighting": "inverse_vol", "vol_lookback": 20.5},
        {"min_momentum": None},  # scores > None
        {"min_momentum": "0.1"},
        {
            "min_momentum": float("nan")
        },  # -P min_momentum=NaN：json.loads 认 NaN；之后永远选不出任何证券
        {"lookback": True},  # bool 是 int 的子类，被当成 lookback = 1
    ],
    ids=lambda extra: ",".join(f"{k}={v!r}" for k, v in extra.items()),
)
def test_p1a_parameters_of_the_wrong_type_are_refused_when_building(extra):
    spec = {"lookback": 5, "top_k": 2, "frequency": "daily"} | extra
    with pytest.raises(ValueError):
        strategies.build(["A", "B", "C"], spec)


@pytest.mark.parametrize("extra", [{"lookback": 20.0}, {"top_k": "2"}, {"top_k": None}])
def test_p1b_wrong_types_get_a_message_that_names_the_parameter(extra):
    """现在抛的是 TypeError：'float' object is not iterable / '<' not supported …，命令行原样打印给用户。"""
    spec = {"lookback": 5, "top_k": 2} | extra
    with pytest.raises(ValueError, match="lookback|top_k"):
        strategies.build(["A", "B", "C"], spec)


def test_p1c_an_account_that_cannot_run_is_not_created(quant_home):
    """account-create … -P trend_ma=10.5 现在能建成；第一个信号日推进时抛 TypeError，
    日报里的排名表（report._scores_html，没有 try）也会抛，run-daily 整个进程退出，连别的账户的日报都不出。
    """
    days = pd.bdate_range("2026-01-05", periods=30)
    bars = {s: make_bars({d: (2.0 * (1 + 0.01 * k) ** i,) * 2 for i, d in enumerate(days)})
            for k, s in enumerate(("A", "B"))}  # fmt: skip
    market = make_market(bars, days=days)
    config = ledger.AccountConfig(
        "frac", ledger.PAPER, 50000.0, f"{days[15]:%Y-%m-%d}",
        {"lookback": 5, "top_k": 1, "frequency": "daily", "trend_ma": 10.5},
    )  # fmt: skip
    try:
        ledger.create_account(config, make_universe("A", "B"), make_costs())
    except (ValueError, ledger.LedgerError):
        return  # 应当如此：建账时就拒绝
    ledger.advance("frac", days[-1], market)  # 现在：TypeError: cannot do positional indexing …


def test_p1d_a_bad_parameter_does_not_take_the_daily_report_down(quant_home):
    """周频账户、trend_ma=10.5：非信号日照常记账，但日报里的排名表每天都会算一遍 scores，
    TypeError 从 build_report 里直接冒出来。paper/daily.py 的 run_account 没有接它，run_daily 只接 LedgerError，
    所以整次 run-daily 在这个账户上中断：日志已经写了，日报没有，排在后面的账户不处理。
    """
    days = pd.bdate_range("2026-01-05", periods=30)
    bars = {s: make_bars({d: (2.0 * (1 + 0.01 * k) ** i,) * 2 for i, d in enumerate(days)})
            for k, s in enumerate(("A", "B"))}  # fmt: skip
    market = make_market(bars, days=days)
    config = ledger.AccountConfig(
        "frac", ledger.PAPER, 50000.0, f"{days[15]:%Y-%m-%d}",
        {"lookback": 5, "top_k": 1, "frequency": "weekly", "trend_ma": 10.5},
    )  # fmt: skip
    try:
        ledger.create_account(config, make_universe("A", "B"), make_costs())
    except (ValueError, ledger.LedgerError):
        return  # 应当如此：建账时就拒绝
    added = ledger.advance("frac", days[15], market)  # 周一，不是信号日：记账成功
    assert len(added) == 1
    report.build_report("frac", market, problems=[], mismatches=[], ticket=None, names={})


# ------------------------------------------------------------ P2：多周期 lookback 的写法


def test_p2_lookback_lists_are_normalised():
    """[20, 60] 与 [60, 20]、[20, 20] 与 20 是同一个策略，但账户配置不相等：
    account-reconfigure 会把它当成一次调整记进日志（diff 里写 lookback：[20, 60] → [60, 20]）。
    """
    a = EtfRotation(["A"], lookback=[20, 60])
    b = EtfRotation(["A"], lookback=[60, 20])
    assert a.lookback == b.lookback
    with pytest.raises(ValueError):
        EtfRotation(["A"], lookback=[20, 20])  # 重复的回看期：20 的权重悄悄翻倍（[20, 20, 60] 时）


# ------------------------------------------------------------ P3：日报的排名表看不到兜底品种


def _account_config(spec, *symbols):
    return ledger.AccountConfig(
        "acct", ledger.PAPER, 50000.0, "2026-01-05", spec,
        universe=config_module.universe_to_dict(make_universe(*symbols)),
        costs=config_module.costs_to_dict(make_costs()),
    )  # fmt: skip


def _falling_bond_market(n=40):
    """AAA 每天涨 1%，BBB 不动，CCC（兜底）每天跌 0.1%：CCC 的动量为负、价格在均线下方。"""
    days = pd.bdate_range("2026-01-05", periods=n)
    series = {"AAA": [2.0 * 1.01**i for i in range(n)], "BBB": [2.0] * n,
              "CCC": [100.0 * 0.999**i for i in range(n)]}  # fmt: skip
    bars = {s: make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})
            for s, prices in series.items()}  # fmt: skip
    return make_market(bars, days=days), days


def test_p3a_report_lists_the_fallback_when_the_trend_filter_hides_it(quant_home):
    """trend_ma 把不合格的证券从 scores 里去掉；兜底品种不受过滤、照样拿到权重，但表是按 scores 画的。

    结果：目标权重 {AAA: 0.5, CCC: 0.5}，日报的排名表只有 AAA 一行，另一半仓位去了哪里表里看不到。
    """
    market, days = _falling_bond_market()
    spec = {"lookback": 10, "top_k": 2, "frequency": "daily", "trend_ma": 10, "fallback": "CCC"}
    config = _account_config(spec, "AAA", "BBB", "CCC")
    view = market.view(days[-1])
    assert config.build_strategy().target_weights(view, []) == {"AAA": 0.5, "CCC": 0.5}
    html = report._scores_html(config, market, config.build_universe(), days[-1], {}, [])
    assert "CCC" in html


def test_p3b_report_says_where_the_money_goes_when_nothing_qualifies(quant_home):
    """没有任何证券进得了 scores（这里是历史还不够最长的回看期）时 _scores_html 返回空串，
    而策略给出的目标是「全部给兜底品种」——这一天日报里完全没有「策略想做什么」的说明。
    """
    market, days = _falling_bond_market()
    spec = {"lookback": [5, 60], "top_k": 2, "frequency": "daily", "fallback": "CCC"}
    config = _account_config(spec, "AAA", "BBB", "CCC")
    assert config.build_strategy().target_weights(market.view(days[-1]), []) == {"CCC": 1.0}
    html = report._scores_html(config, market, config.build_universe(), days[-1], {}, [])
    assert "CCC" in html


def test_p3c_fixed_report_mentions_a_weighted_holding_that_has_no_bar_today(quant_home):
    """fixed：当天没有行情的证券不在 target_weights 里，于是「目标权重」表里没有它，
    看起来像是它被移出了组合；实际上规格的意思是「已持有的不动」。
    """
    days = pd.bdate_range("2026-01-05", periods=10)
    bars = {"AAA": make_bars({d: (2.0, 2.0) for d in days}),
            "BBB": make_bars({d: (4.0, 4.0) for d in days[:-1]})}  # fmt: skip
    market = make_market(bars, days=days)
    spec = {"type": "fixed", "weights": {"AAA": 0.6, "BBB": 0.3}, "frequency": "daily"}
    config = _account_config(spec, "AAA", "BBB")
    html = report._scores_html(
        config, market, config.build_universe(), days[-1], {}, ["AAA", "BBB"]
    )
    assert "BBB" in html


# ------------------------------------------------------------ O5：inverse_vol 的「全有或全无」


def test_o5_one_unknown_volatility_does_not_switch_everyone_to_equal_weights():
    """规格异议。AAA 的波动约是 BBB 的四分之一；NEW 刚上市 15 天，够算 10 日动量、不够算 20 日波动率。

    现在：只要入选的里面有一只算不出波动率，三只全部退回 1/3——AAA 与 BBB 之间明明算得出来。
    NEW 上市满 21 天的那个信号日，AAA、BBB 的权重又突然跳回 4:1 左右，凭空多出一次大幅调仓；
    规格、`quant strategies` 的说明、日志里都没有提到这次切换。
    """
    days = pd.bdate_range("2026-01-05", periods=40)
    series = {
        "AAA": [2.0 * 1.01**i * (1.005 if i % 2 else 0.995) for i in range(40)],
        "BBB": [2.0 * 1.01**i * (1.02 if i % 2 else 0.98) for i in range(40)],
    }
    bars = {s: make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})
            for s, prices in series.items()}  # fmt: skip
    bars["NEW"] = make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days[25:])})
    view = make_market(bars, days=days).view(days[-1])
    strategy = EtfRotation(["AAA", "BBB", "NEW"], lookback=10, top_k=3, weighting="inverse_vol")
    weights = strategy.target_weights(view, [])
    assert set(weights) == {"AAA", "BBB", "NEW"}
    assert weights["AAA"] > 1.5 * weights["BBB"], weights


# ------------------------------------------------------------ P4：完成标准第 4 条没有真的测到「再平衡」


def test_p4_fixed_actually_rebalances_in_the_acceptance_scenario(quant_home):
    """与 tests/test_strategies.py 里 SPECS[4] 相同的行情和参数（seed=5，200 天，0.4/0.3/0.2，monthly）。

    评审：那条测试只断言「成交不少于 3 笔」和「信号只出现在信号日」。建仓就是 3 笔；
    默认 rebalance_band = 0.05（权重的绝对偏离），建仓之后一次再平衡都没有发生过，
    「再平衡只在信号日发生」实际上没有被检验到。

    返工：默认带宽下这段行情确实不需要再平衡（偏离没有超过 5 个百分点，这是带宽的本意，已写进
    quant strategies 的说明和撮合规则）。这里把带宽收窄到 0.5 个百分点，让再平衡真的发生，
    再检验它只发生在信号日的下一个交易日；同时保留「默认带宽下只有建仓」这一条，免得日后带宽的含义悄悄变了。
    """
    from quant.backtest.simulator import SimConfig

    rng = np.random.default_rng(5)
    days = pd.bdate_range("2026-01-05", periods=200)
    bars = {}
    for symbol in ("A", "B", "C", "D"):
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, 200))), 3)
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, 200)), 3)
        bars[symbol] = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
    market = make_market(bars, {}, days)
    universe = make_universe("A", "B", "C", "D")
    spec = {"type": "fixed", "weights": {"A": 0.4, "B": 0.3, "C": 0.2}, "frequency": "monthly"}

    def run(band: float):
        strategy = strategies.build(universe.symbols, spec)
        return run_backtest(
            market, universe, make_costs(slippage_rate=0.0005), strategy, days[45], days[-1],
            initial_cash=200000.0, config=SimConfig(rebalance_band=band),
        ).records  # fmt: skip

    wide = run(0.05)
    assert len([r for r in wide if r.signal is not None]) >= 6
    assert len({r.date for r in wide if r.fills}) == 1  # 默认带宽：只有建仓

    records = run(0.005)
    signals = [r.date for r in records if r.signal is not None]
    fill_days = sorted({r.date for r in records if r.fills})
    assert len(signals) >= 6
    assert len(fill_days) >= 3, f"{len(signals)} 个信号日，成交日只有 {fill_days}"
    after_signal = {records[i + 1].date for i, r in enumerate(records[:-1]) if r.signal is not None}
    assert set(fill_days) <= after_signal  # 成交只出现在信号日的下一个交易日
    # 再平衡把权重拉回目标附近：最后一次成交那天收盘，各只的权重离目标不超过 2 个百分点
    last = next(r for r in reversed(records) if r.fills)
    for symbol, target in spec["weights"].items():
        bar = market.bar(symbol, pd.Timestamp(last.date))
        assert abs(last.positions[symbol] * bar.close / last.equity - target) < 0.02
