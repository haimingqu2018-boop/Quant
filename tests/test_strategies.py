"""策略框架与调仓频率。对应 docs/升级计划.md 第 2 轮的完成标准。"""

import numpy as np
import pandas as pd
import pytest
from conftest import make_bars, make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant.backtest.runner import run_backtest
from quant.data import calendar
from quant.ops import params as params_module
from quant.ops.cli import app
from quant.paper import ledger
from quant.strategy import etf_rotation as strategies
from quant.strategy import schedule
from quant.strategy.etf_rotation import EtfRotation, FixedWeights

runner = CliRunner()

# 2026 年 4 月到 6 月的工作日，去掉几天假期：
# 4 月 6 日（周一，清明）、5 月 1 日（周五）、5 月 4 至 5 日（周一、周二）、6 月 19 日（周五，端午）
HOLIDAYS = pd.to_datetime(["2026-04-06", "2026-05-01", "2026-05-04", "2026-05-05", "2026-06-19"])


@pytest.fixture
def holiday_calendar(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    days = pd.bdate_range("2026-01-01", "2026-12-31").difference(HOLIDAYS)
    target = calendar.calendar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"date": days}).to_parquet(target, index=False)
    calendar._load.cache_clear()
    yield days
    calendar._load.cache_clear()


def _days(frequency, start="2026-04-01", end="2026-06-30"):
    found = schedule.signal_days(frequency, pd.Timestamp(start), pd.Timestamp(end))
    return [f"{d:%m-%d}" for d in found]


# ---------------------------------------------------------------- 频率


def test_weekly_is_the_last_trading_day_of_each_week(holiday_calendar):
    # 5 月 1 日周五休市 → 那一周是 4 月 30 日周四；6 月 19 日周五休市 → 6 月 18 日周四
    assert _days("weekly") == ["04-03", "04-10", "04-17", "04-24", "04-30", "05-08", "05-15",
                               "05-22", "05-29", "06-05", "06-12", "06-18", "06-26"]  # fmt: skip
    assert _days("weekly:5") == _days("weekly")


def test_weekly_on_a_given_weekday_falls_back_when_that_day_is_closed(holiday_calendar):
    # 周三：没有哪个周三休市
    assert _days("weekly:3", end="05-13".replace("05-13", "2026-05-13")) == [
        "04-01", "04-08", "04-15", "04-22", "04-29", "05-06", "05-13"]  # fmt: skip
    # 周一：4 月 6 日休市，那一周到周一为止没有交易日，落在那一周的第一个交易日（4 月 7 日）；
    # 5 月 4、5 日休市的那一周同理，落在 5 月 6 日
    assert _days("weekly:1", end="2026-05-18") == ["04-07", "04-13", "04-20", "04-27", "05-06",
                                                   "05-11", "05-18"]  # fmt: skip
    # 周二：4 月 7 日照常；5 月 4、5 日都休市，那一周落在 5 月 6 日
    assert _days("weekly:2", end="2026-05-19") == ["04-07", "04-14", "04-21", "04-28", "05-06",
                                                   "05-12", "05-19"]  # fmt: skip


def test_biweekly_takes_every_other_week_counted_within_the_year(holiday_calendar):
    days = _days("biweekly")
    # 每年里有交易日的周从 0 数起，偶数周算数：2026-01-01 那一周是第 0 周，4 月 6 日那一周是第 14 周
    assert days == ["04-10", "04-24", "05-08", "05-22", "06-05", "06-18"]
    # 与从哪天开始问无关：换一个起点，同一天的答案不变
    assert set(_days("biweekly", start="2026-04-20")) <= set(days)
    # 相邻两个信号日相隔两周
    stamps = schedule.signal_days(
        "biweekly", pd.Timestamp("2026-04-01"), pd.Timestamp("2026-06-30")
    )
    assert all(11 <= (b - a).days <= 16 for a, b in zip(stamps, stamps[1:], strict=False))


def test_monthly_and_quarterly(holiday_calendar):
    assert _days("monthly") == ["04-30", "05-29", "06-30"]
    assert _days("quarterly", start="2026-01-01", end="2026-12-31") == [
        "03-31",
        "06-30",
        "09-30",
        "12-31",
    ]
    # 每月第 N 个交易日：5 月 1、4、5 日休市，所以 5 月的第 1 个交易日是 6 日，第 3 个是 8 日
    assert _days("monthly:1") == ["04-01", "05-06", "06-01"]
    assert _days("monthly:3") == ["04-03", "05-08", "06-03"]


def test_every_n_trading_days_counts_on_the_calendar_not_from_the_account(holiday_calendar):
    days = schedule.signal_days("every:5", pd.Timestamp("2026-04-01"), pd.Timestamp("2026-06-30"))
    index = [calendar.trading_day_of_year(d) for d in days]
    assert all(i % 5 == 0 for i in index) and all(
        b - a == 5 for a, b in zip(index, index[1:], strict=False)
    )
    later = schedule.signal_days("every:5", pd.Timestamp("2026-05-11"), pd.Timestamp("2026-06-30"))
    assert later == [d for d in days if d >= pd.Timestamp("2026-05-11")]


def test_daily_and_non_trading_days(holiday_calendar):
    assert schedule.is_signal_day(pd.Timestamp("2026-04-07"), "daily")
    for frequency in ("daily", "weekly", "weekly:1", "monthly:1", "every:2", "biweekly"):
        assert not schedule.is_signal_day(pd.Timestamp("2026-04-06"), frequency)  # 休市
        assert not schedule.is_signal_day(pd.Timestamp("2026-04-11"), frequency)  # 周六


def test_year_end_week_needs_no_guessing_and_refuses_when_it_would(holiday_calendar):
    # 2026-12-31 是周四，日历到此为止；周五是元旦，可以确定不开市
    assert schedule.is_signal_day(pd.Timestamp("2026-12-31"), "weekly")
    assert schedule.is_signal_day(pd.Timestamp("2026-12-31"), "monthly")
    # 12 月 30 日周三：weekly:3 只看到周三，不需要下一年的日历
    assert schedule.is_signal_day(pd.Timestamp("2026-12-30"), "weekly:3")


@pytest.mark.parametrize(
    "text", ["yearly", "weekly:0", "weekly:6", "monthly:0", "monthly:16", "every:1", "every", "daily:2",
             "weekly:x", ""],
)  # fmt: skip
def test_bad_frequencies_are_refused_with_the_list_of_forms(text):
    with pytest.raises(ValueError, match="可用的写法"):
        schedule.parse(text)


def test_describe():
    assert schedule.parse("weekly:3").describe() == "每周不晚于周三的最后一个交易日"
    assert schedule.parse("WEEKLY").describe() == "每周最后一个交易日"
    assert schedule.parse("monthly:2").describe() == "每月第 2 个交易日"
    assert schedule.parse("every:10").describe() == "每 10 个交易日"


# ---------------------------------------------------------------- rotation 的新参数


def _trend_market(n=40):
    """A 每天涨 1%（平稳），B 涨跌交替但总体上涨更快（波动大），C 不动，D 先涨后跌。"""
    days = pd.bdate_range("2026-01-05", periods=n)
    a = [2.0 * 1.01**i for i in range(n)]
    b = [2.0 * 1.012**i * (1.03 if i % 2 else 0.97) for i in range(n)]
    c = [2.0] * n
    d = [2.0 * 1.03 ** min(i, 30) * 0.97 ** max(0, i - 30) for i in range(n)]
    bars = {s: make_bars({day: (p, p) for day, p in zip(days, prices, strict=True)})
            for s, prices in (("A", a), ("B", b), ("C", c), ("D", d))}  # fmt: skip
    return make_market(bars, days=days), days


def test_default_rotation_is_unchanged_by_the_builder():
    market, days = _trend_market()
    view = market.view(days[-1])
    old = EtfRotation(["A", "B", "C", "D"], lookback=10, top_k=2)
    new = strategies.build(
        ["A", "B", "C", "D"], {"lookback": 10, "top_k": 2, "frequency": "weekly"}
    )
    assert isinstance(new, EtfRotation)
    assert new.target_weights(view, []) == old.target_weights(view, [])
    # 10 日涨幅：B 约 12.7%、A 约 10.5%，D 最近连跌为负
    assert new.target_weights(view, []) == {"B": 0.5, "A": 0.5}
    assert new.scores(view).equals(old.scores(view))


def test_multi_period_lookback_averages_the_returns():
    market, days = _trend_market()
    view = market.view(days[-1])
    single = {n: EtfRotation(["A", "C"], lookback=n).scores(view) for n in (5, 20)}
    both = EtfRotation(["A", "C"], lookback=[5, 20]).scores(view)
    assert both["A"] == pytest.approx((single[5]["A"] + single[20]["A"]) / 2)
    assert both["A"] == pytest.approx((1.01**5 - 1 + 1.01**20 - 1) / 2)
    # 历史要够最长的那个回看期
    assert EtfRotation(["A"], lookback=[5, 20]).scores(market.view(days[19])).empty
    assert not EtfRotation(["A"], lookback=[5, 20]).scores(market.view(days[20])).empty


def test_inverse_vol_weighting_by_hand():
    # E 每天 ±0.5% 交替、F 每天 ±2% 交替，都叠加在每天 1% 的上涨上：F 的波动约是 E 的 4 倍
    days = pd.bdate_range("2026-01-05", periods=40)
    e = [2.0 * 1.01**i * (1.005 if i % 2 else 0.995) for i in range(40)]
    f = [2.0 * 1.01**i * (1.02 if i % 2 else 0.98) for i in range(40)]
    bars = {s: make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})
            for s, prices in (("E", e), ("F", f), ("C", [2.0] * 40))}  # fmt: skip
    view = make_market(bars, days=days).view(days[-2])  # 两只的 10 日涨幅都为正的那一天
    strategy = EtfRotation(
        ["E", "F", "C"], lookback=10, top_k=2, weighting="inverse_vol", vol_lookback=10
    )
    weights = strategy.target_weights(view, [])
    prices = view.adjusted_close(["E", "F"])
    vol = {s: prices[s].pct_change().dropna().tail(10).std() for s in ("E", "F")}
    total = 1 / vol["E"] + 1 / vol["F"]
    assert set(weights) == {"E", "F"} and sum(weights.values()) == pytest.approx(1.0)
    assert weights["E"] == pytest.approx((1 / vol["E"]) / total)
    assert 0.75 < weights["E"] < 0.85  # 波动是对方的四分之一，权重约为 4/5
    market, days = _trend_market()
    view = market.view(days[-1])
    # 只入选 1 只时它占 1/top_k，不会因为加权方式而占满
    alone = EtfRotation(["A", "C"], lookback=10, top_k=2, weighting="inverse_vol").target_weights(
        view, []
    )
    assert alone == {"A": 0.5}


def test_inverse_vol_falls_back_to_equal_when_volatility_is_unknown():
    days = pd.bdate_range("2026-01-05", periods=30)
    flat_then_up = make_bars(
        {d: (2.0, 2.0) for d in days[:29]} | {days[29]: (2.2, 2.2)}
    )  # 20 日里只动了一天
    rising = make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days)})
    still = make_bars({d: (2.0 + 0.001 * i,) * 2 for i, d in enumerate(days)})
    market = make_market({"A": rising, "B": still, "Z": flat_then_up}, days=days)
    strategy = EtfRotation(
        ["A", "B"], lookback=10, top_k=2, weighting="inverse_vol", vol_lookback=40
    )
    # 历史只有 29 个日收益，不够 40：当天退回等权
    assert strategy.target_weights(market.view(days[-1]), []) == {"A": 0.5, "B": 0.5}


def test_trend_filter_drops_what_is_below_its_own_average():
    market, days = _trend_market()
    view = market.view(days[-1])
    # D 最近 9 天连跌，但 30 日涨幅仍然很高
    plain = EtfRotation(["A", "D"], lookback=30, top_k=1)
    filtered = EtfRotation(["A", "D"], lookback=30, top_k=1, trend_ma=10)
    assert plain.target_weights(view, []) == {"D": 1.0}
    assert filtered.target_weights(view, []) == {"A": 1.0}
    assert "D" not in filtered.scores(view).index


def test_fallback_takes_the_unused_slots():
    market, days = _trend_market()
    view = market.view(days[-1])
    # 只有 A 的动量为正（C 为 0），持有 2 只：空出的一半给 C
    assert EtfRotation(["A", "C"], lookback=10, top_k=2, fallback="C").target_weights(view, []) == {
        "A": 0.5, "C": 0.5}  # fmt: skip
    # 兜底的那只自己也入选时，权重加在一起
    assert EtfRotation(["A", "C"], lookback=10, top_k=2, fallback="A").target_weights(view, []) == {
        "A": 1.0
    }
    # 没有任何一只合格：全部给兜底
    assert EtfRotation(["C", "D"], lookback=5, top_k=2, fallback="C").target_weights(view, []) == {
        "C": 1.0
    }
    with pytest.raises(ValueError, match="不在标的池内"):
        EtfRotation(["A"], lookback=10, fallback="Z")


def test_fallback_and_frozen_holdings_never_exceed_one():
    days = pd.bdate_range("2026-01-05", periods=15)
    a = make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days[:-1])})  # 最后一天停牌
    b = make_bars({d: (2.0 * 1.002**i,) * 2 for i, d in enumerate(days)})
    c = make_bars({d: (2.0, 2.0) for d in days})
    view = make_market({"A": a, "B": b, "C": c}, days=days).view(days[-1])
    strategy = EtfRotation(["A", "B", "C"], lookback=5, top_k=2, fallback="C")
    # 持有的 A 停牌占一个名额；B 入选占一半；没有空名额，兜底拿不到权重
    assert strategy.target_weights(view, ["A"]) == {"B": 0.5}
    # top_k = 3：A 占一个、B 入选一个、还空一个给 C
    three = EtfRotation(["A", "B", "C"], lookback=5, top_k=3, fallback="C")
    weights = three.target_weights(view, ["A"])
    assert weights == pytest.approx({"B": 1 / 3, "C": 1 / 3})


@pytest.mark.parametrize(
    "kwargs",
    [{"weighting": "risk_parity"}, {"vol_lookback": 1}, {"trend_ma": 1}, {"lookback": []}, {"lookback": [5, 0]},
     {"frequency": "yearly"}],
)  # fmt: skip
def test_bad_rotation_parameters_are_refused(kwargs):
    with pytest.raises(ValueError):
        EtfRotation(["A", "B"], **kwargs)


# ---------------------------------------------------------------- fixed 与 builder


def test_fixed_weights_and_missing_bars():
    days = pd.bdate_range("2026-01-05", periods=10)
    a = make_bars({d: (2.0, 2.0) for d in days})
    b = make_bars({d: (4.0, 4.0) for d in days[:-1]})  # 最后一天没有行情
    view_all = make_market({"A": a, "B": b}, days=days).view(days[5])
    view_gap = make_market({"A": a, "B": b}, days=days).view(days[-1])
    strategy = FixedWeights(["A", "B"], weights={"A": 0.6, "B": 0.3}, frequency="monthly")
    assert strategy.target_weights(view_all, []) == {"A": 0.6, "B": 0.3}
    assert strategy.target_weights(view_gap, ["B"]) == {
        "A": 0.6
    }  # B 没有行情：不给权重，持仓原样留着
    assert "固定权重" in strategy.summary()
    for weights in ({"Z": 0.5}, {"A": 0.7, "B": 0.4}, {"A": -0.1}, {"A": True}, {}, None):
        with pytest.raises(ValueError):
            FixedWeights(["A", "B"], weights=weights)


def test_builder_rejects_unknown_types_and_parameters():
    with pytest.raises(ValueError, match="没有 'magic' 这种策略"):
        strategies.build(["A"], {"type": "magic"})
    with pytest.raises(ValueError, match="不认识这些参数：\\['lookbak'\\]"):
        strategies.build(["A"], {"lookbak": 20})
    with pytest.raises(ValueError, match="不认识这些参数"):
        strategies.build(["A"], {"type": "fixed", "weights": {"A": 1.0}, "top_k": 2})
    assert isinstance(
        strategies.build(["A"], {"type": "fixed", "weights": {"A": 1.0}}), FixedWeights
    )


def test_param_paths_keep_symbol_codes_together():
    spec = params_module.strategy_spec("fixed", None, None, "monthly:1",
                                       ["weights.510300.SH=0.6", "weights.511010.SH=0.4"])  # fmt: skip
    assert spec == {
        "type": "fixed",
        "frequency": "monthly:1",
        "weights": {"510300.SH": 0.6, "511010.SH": 0.4},
    }
    spec = params_module.strategy_spec("rotation", 20, 2, None, ["lookback=[20,60]", "weighting=inverse_vol",
                                                                 "fallback=511010.SH", "trend_ma=null"])  # fmt: skip
    assert spec == {"lookback": [20, 60], "top_k": 2, "weighting": "inverse_vol", "fallback": "511010.SH",
                    "trend_ma": None}  # fmt: skip
    with pytest.raises(ValueError):
        params_module.strategy_spec("rotation", 20, 1, None, ["no_equals"])


# ---------------------------------------------------------------- 整体性


def _random_market(seed=5, n=200, symbols=("A", "B", "C", "D")):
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
    return make_market(bars, {}, days), days


SPECS = [
    {"lookback": 20, "top_k": 2, "frequency": "weekly:3"},
    {"lookback": [10, 40], "top_k": 2, "frequency": "biweekly", "weighting": "inverse_vol"},
    {"lookback": 20, "top_k": 2, "frequency": "every:7", "trend_ma": 30, "fallback": "D"},
    {"lookback": 30, "top_k": 1, "frequency": "monthly:2", "hold_rank": 2},
    {"type": "fixed", "weights": {"A": 0.4, "B": 0.3, "C": 0.2}, "frequency": "monthly"},
]


@pytest.mark.parametrize("spec", SPECS, ids=[str(i) for i in range(len(SPECS))])
def test_every_strategy_is_stateless_and_blind_to_the_future(quant_home, spec):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C", "D"), make_costs(slippage_rate=0.0005)

    def run(data, end):
        strategy = strategies.build(universe.symbols, spec)
        return [
            r.to_dict()
            for r in run_backtest(data, universe, costs, strategy, days[45], end).records
        ]

    full = run(market, days[-1])
    assert sum(len(r["fills"]) for r in full) >= 3
    for cut in (60, 111, 150):
        partial = run(market.truncated(days[cut]), days[cut])
        assert partial == full[: len(partial)]
    # 信号只出现在信号日；权重合计不超过 1
    strategy = strategies.build(universe.symbols, spec)
    for record in full:
        if record["signal"] is not None:
            assert strategy.is_signal_day(pd.Timestamp(record["date"]))
            assert sum(record["signal"].values()) <= 1 + 1e-9
    view = market.view(days[120])
    assert strategy.target_weights(view, ["A"]) == strategy.target_weights(view, ["A"])


def test_accounts_with_new_strategies_replay(quant_home):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C", "D"), make_costs()
    for i, spec in enumerate(SPECS):
        name = f"acct{i}"
        ledger.create_account(
            ledger.AccountConfig(name, ledger.PAPER, 50000.0, f"{days[45]:%Y-%m-%d}", dict(spec)),
            universe,
            costs,
        )
        ledger.advance(name, days[-1], market)
        assert ledger.verify(name, market) == []
        assert ledger.load_config(name).build_strategy().summary()


# ---------------------------------------------------------------- 命令行


def test_strategy_commands(quant_home):
    out = runner.invoke(app, ["strategies"]).output
    assert "rotation" in out and "fixed" in out and "trend_ma" in out
    shown = runner.invoke(
        app, ["schedule", "--frequency", "weekly:3", "--from", "2026-04-01", "--to", "2026-04-30"]
    )
    assert shown.exit_code == 0 and "2026-04-08" in shown.output and "2026-04-09" in shown.output
    assert runner.invoke(app, ["schedule", "--frequency", "weekly:9"]).exit_code == 1


def test_account_create_with_strategy_options(quant_home):
    import shutil
    from pathlib import Path

    shutil.copytree(Path(__file__).parents[1] / "config", quant_home / "config")
    made = runner.invoke(app, ["account-create", "perm", "--strategy", "fixed", "--frequency", "monthly:1",
                               "-P", "weights.510300.SH=0.6", "-P", "weights.511010.SH=0.3",
                               "--start", "2026-03-02"])  # fmt: skip
    assert made.exit_code == 0 and "固定权重" in made.output, made.output
    assert ledger.load_config("perm").strategy == {
        "type": "fixed", "frequency": "monthly:1", "weights": {"510300.SH": 0.6, "511010.SH": 0.3}}  # fmt: skip
    rot = runner.invoke(app, ["account-create", "rot", "--lookback", "20", "--top-k", "2", "--frequency", "weekly:3",
                              "-P", "weighting=inverse_vol", "-P", "fallback=511010.SH", "--start", "2026-03-02"])  # fmt: skip
    assert rot.exit_code == 0 and "weekly" not in ledger.load_config("rot").strategy.get("type", "")
    # 写错的参数被拒绝并说明哪个不认识；不留下半个账户
    bad = runner.invoke(app, ["account-create", "bad", "--lookback", "20", "--top-k", "2", "-P", "trend=60",
                              "--start", "2026-03-02"])  # fmt: skip
    assert (
        bad.exit_code == 1
        and "不认识这些参数" in bad.output
        and "bad" not in ledger.list_accounts()
    )
    assert (
        runner.invoke(
            app, ["account-create", "bad", "--top-k", "2", "--start", "2026-03-02"]
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(
            app, ["account-create", "bad", "--strategy", "fixed", "--start", "2026-03-02"]
        ).exit_code
        == 1
    )
    # 调整频率
    changed = runner.invoke(
        app, ["account-reconfigure", "rot", "--frequency", "every:10", "--reason", "测试"]
    )
    assert changed.exit_code == 0 and "strategy.frequency：weekly:3 → every:10" in changed.output
    typo = runner.invoke(
        app, ["account-reconfigure", "rot", "--set", "costs.fund.commission_min=0", "--reason", "x"]
    )
    assert typo.exit_code == 1 and "不认识的项" in typo.output
    typo = runner.invoke(
        app, ["account-reconfigure", "rot", "--set", "sim.price_bnad=0.03", "--reason", "x"]
    )
    assert typo.exit_code == 1 and len(ledger.config_marks("rot")) == 1
