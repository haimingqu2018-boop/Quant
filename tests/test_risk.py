"""组合风控：风险覆盖层、风险度量、事前检查。对应 docs/升级计划.md 第 3 轮的完成标准。"""

import math

import numpy as np
import pandas as pd
import pytest
from conftest import DAYS, Scripted, make_bars, make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant.backtest.account import Account, Order
from quant.backtest.runner import run_backtest
from quant.backtest.simulator import Simulator
from quant.config import Instrument, Universe
from quant.execution import ticket as ticket_module
from quant.ops.cli import app
from quant.paper import ledger
from quant.risk import metrics as risk_metrics
from quant.risk import overlay as ro
from quant.strategy import etf_rotation as strategies

runner = CliRunner()
LONG = pd.bdate_range("2026-01-05", periods=80)


def _classed_universe(classes: dict[str, str]) -> Universe:
    from datetime import date

    limits = ((date(1990, 1, 1), 0.10),)
    return Universe(
        {s: Instrument(s, "fund", c, False, limits) for s, c in classes.items()}, "BENCH", "index"
    )


def _alternating(n, base_return, swing, start=2.0):
    """每天的收益是 base ± swing 交替。日收益的样本标准差约等于 swing。"""
    prices, price = [], start
    for i in range(n):
        price *= 1 + base_return + (swing if i % 2 else -swing)
        prices.append(price)
    return prices


def _market(series: dict[str, list[float]], days=LONG):
    bars = {
        s: make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})
        for s, prices in series.items()
    }
    return make_market(bars, days=days)


# ---------------------------------------------------------------- 配置


def test_default_overlay_is_inactive_and_empty_dict_means_default():
    assert ro.from_dict(None) == ro.from_dict({}) == ro.Overlay()
    assert not ro.Overlay().active and ro.Overlay().describe() == []
    full = ro.from_dict({"vol_target": 0.12, "drawdown_tiers": [[0.1, 0.5], [0.15, 0.0]]})
    assert full.active and full.uses_drawdown and len(full.describe()) == 2
    assert ro.from_dict(full.to_dict()) == full  # 存盘再读回不变


@pytest.mark.parametrize(
    "data",
    [
        {"max_weight": 0}, {"max_weight": 1.5}, {"class_cap": -0.1}, {"vol_target": -0.1}, {"vol_target": True},
        {"vol_lookback": 1}, {"drawdown_reset": 1.5}, {"drawdown_check": "weekly"},
        {"drawdown_tiers": [[0.2, 0.5], [0.1, 0.0]]},  # 没按回撤从小到大
        {"drawdown_tiers": [[0.1, 0.3], [0.2, 0.6]]},  # 回撤更深反而仓位更高
        {"drawdown_tiers": [[0.1, 0.5], [0.1, 0.0]]}, {"drawdown_tiers": [[0, 0.5]]},
        {"drawdown_tiers": [0.1, 0.5]}, {"drawdown_tiers": "x"}, {"vol_targte": 0.1},
    ],
)  # fmt: skip
def test_bad_overlay_settings_are_refused(data):
    with pytest.raises(ValueError):
        ro.from_dict(data)


# ---------------------------------------------------------------- 四条规则，手算


def test_max_weight_caps_and_leaves_the_rest_in_cash():
    view = _market({"A": [2.0] * 80, "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed_universe({"A": "x", "B": "y"})
    weights, steps = ro.apply({"A": 0.7, "B": 0.3}, view, universe, ro.Overlay(max_weight=0.4))
    assert weights == {"A": 0.4, "B": 0.3}  # 不把多出来的 0.3 分给 B
    assert steps == [
        {"rule": "max_weight", "limit": 0.4, "symbols": {"A": {"from": 0.7, "to": 0.4}}}
    ]


def test_class_cap_scales_members_of_the_class_proportionally():
    view = _market({"A": [2.0] * 80, "B": [2.0] * 80, "C": [2.0] * 80}).view(LONG[-1])
    universe = _classed_universe({"A": "股票", "B": "股票", "C": "债券"})
    weights, steps = ro.apply(
        {"A": 0.5, "B": 0.3, "C": 0.2}, view, universe, ro.Overlay(class_cap=0.4)
    )
    # 股票合计 0.8 → 0.4：A 0.25、B 0.15；债券 0.2 不动
    assert weights == pytest.approx({"A": 0.25, "B": 0.15, "C": 0.2})
    assert steps == [
        {"rule": "class_cap", "limit": 0.4, "classes": {"股票": {"from": 0.8, "to": 0.4}}}
    ]


def test_vol_target_scales_down_to_the_target_and_never_up():
    # A 的日收益 ±1% 交替：样本标准差略高于 1%，年化约 15.7%
    a = _alternating(80, 0.0, 0.01)
    view = _market({"A": a, "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed_universe({"A": "x", "B": "y"})
    returns = pd.Series(a).pct_change().dropna().tail(20)
    sigma = returns.std() * math.sqrt(244)
    assert sigma == pytest.approx(0.01 * math.sqrt(20 / 19) * math.sqrt(244), rel=1e-6)
    assert ro.portfolio_volatility({"A": 1.0}, view, 20) == pytest.approx(sigma)
    assert ro.portfolio_volatility({"A": 0.5}, view, 20) == pytest.approx(sigma / 2)  # 另一半是现金
    weights, steps = ro.apply(
        {"A": 1.0}, view, universe, ro.Overlay(vol_target=0.08, vol_lookback=20)
    )
    assert weights == pytest.approx({"A": 0.08 / sigma})
    assert steps[0]["rule"] == "vol_target" and steps[0]["scale"] == pytest.approx(
        0.08 / sigma, abs=1e-6
    )
    # 波动低于目标时不加仓，但这条规则也要留下记录（评审 F3：「估出来低于目标」和
    # 「根本没估出来、原样放行」必须在报告里区分得开）
    kept, steps = ro.apply({"A": 0.4}, view, universe, ro.Overlay(vol_target=0.08, vol_lookback=20))
    assert kept == {"A": 0.4}
    assert [s["rule"] for s in steps] == ["vol_target"] and steps[0]["scale"] == 1.0
    assert "不高于目标" in steps[0]["note"]
    cash_only, steps = ro.apply({"B": 1.0}, view, universe, ro.Overlay(vol_target=0.08, vol_lookback=20))  # fmt: skip
    assert cash_only == {"B": 1.0}
    assert steps[0]["scale"] == 1.0 and "σ=0" in steps[0]["note"]


def test_vol_target_uses_the_covariance_of_the_portfolio():
    # A、B 的日收益正好相反：各占一半时组合几乎没有波动，不缩放
    a = _alternating(80, 0.0, 0.01)
    b = _alternating(80, 0.0, -0.01)
    view = _market({"A": a, "B": b}).view(LONG[-1])
    universe = _classed_universe({"A": "x", "B": "y"})
    overlay = ro.Overlay(vol_target=0.05, vol_lookback=20)
    assert ro.portfolio_volatility({"A": 0.5, "B": 0.5}, view, 20) < 0.001
    weights, steps = ro.apply({"A": 0.5, "B": 0.5}, view, universe, overlay)
    assert weights == {"A": 0.5, "B": 0.5} and steps[0]["scale"] == 1.0
    assert ro.apply({"A": 1.0}, view, universe, overlay)[0]["A"] < 0.4


def test_vol_target_does_not_guess_when_history_is_short():
    view = _market({"A": _alternating(80, 0.0, 0.03)}).view(LONG[10])
    weights, steps = ro.apply({"A": 1.0}, view, _classed_universe({"A": "x"}),
                              ro.Overlay(vol_target=0.05, vol_lookback=20))  # fmt: skip
    assert weights == {"A": 1.0} and "历史不足" in steps[0]["note"]


def test_drawdown_tiers_and_reset():
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5), (0.15, 0.0)), drawdown_reset=3)
    state = ro.update_drawdown({}, 1.0, overlay)  # 刚启用：从当天的净值起算
    assert (state.peak, state.age, state.scale) == (1.0, 0, 1.0)
    cases = [(1.05, 1.05, 0, 0.0, 1.0), (0.96, 1.05, 1, 1 - 0.96 / 1.05, 1.0),
             (0.945, 1.05, 2, 0.10, 0.5), (0.88, 1.05, 3, 1 - 0.88 / 1.05, 0.0)]  # fmt: skip
    for nav, peak, age, depth, scale in cases:
        state = ro.update_drawdown(state.to_dict(), nav, overlay)
        assert (state.peak, state.age) == (peak, age)
        assert ro.drawdown_scale(state, nav, overlay) == (pytest.approx(depth), scale)
    # 最高点已经过去超过 3 个交易日：从当前净值重新起算，回撤归零
    state = ro.update_drawdown(state.to_dict(), 0.88, overlay)
    assert (state.peak, state.age) == (0.88, 0)
    assert ro.drawdown_scale(state, 0.88, overlay) == (0.0, 1.0)


def test_rules_apply_in_order_and_only_ever_reduce():
    a = _alternating(80, 0.0, 0.01)
    view = _market({"A": a, "B": [2.0] * 80, "C": [2.0] * 80}).view(LONG[-1])
    universe = _classed_universe({"A": "股票", "B": "股票", "C": "债券"})
    overlay = ro.Overlay(max_weight=0.5, class_cap=0.6, vol_target=0.04, vol_lookback=20,
                         drawdown_tiers=((0.1, 0.5),))  # fmt: skip
    raw = {"A": 0.6, "B": 0.3, "C": 0.1}
    weights, steps = ro.apply(raw, view, universe, overlay, (0.12, 0.5))
    assert [s["rule"] for s in steps] == ["max_weight", "class_cap", "vol_target", "drawdown"]
    # 手算：A 截到 0.5；股票 0.8 → 0.6（A 0.375、B 0.225）；波动只来自 A；再乘 0.5
    sigma = 0.375 * 0.01 * math.sqrt(20 / 19) * math.sqrt(244)
    scale = 0.04 / sigma
    assert weights == pytest.approx(
        {"A": 0.375 * scale * 0.5, "B": 0.225 * scale * 0.5, "C": 0.1 * scale * 0.5}
    )
    rng = np.random.default_rng(0)
    for _ in range(200):
        w = rng.dirichlet(np.ones(3)) * rng.uniform(0.2, 1.0)
        raw = dict(zip("ABC", w, strict=True))
        setting = ro.Overlay(max_weight=rng.uniform(0.2, 1), class_cap=rng.uniform(0.2, 1),
                             vol_target=rng.choice([0.0, 0.02, 0.2]), vol_lookback=20)  # fmt: skip
        out, _ = ro.apply(raw, view, universe, setting, (0.0, rng.choice([1.0, 0.5, 0.0])))
        assert all(out.get(s, 0.0) <= raw[s] + 1e-12 for s in raw)


# ---------------------------------------------------------------- 进撮合路径


def _random_market(seed=5, n=260, symbols=("A", "B", "C", "D"), vol=0.02):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2026-01-05", periods=n)
    bars = {}
    for symbol in symbols:
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0003, vol, n))), 3)
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.003, n)), 3)
        bars[symbol] = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
    return make_market(bars, {}, days), days


RISK = {"max_weight": 0.45, "vol_target": 0.15, "vol_lookback": 20,
        "drawdown_tiers": [[0.05, 0.5], [0.10, 0.0]], "drawdown_reset": 30, "drawdown_check": "daily"}  # fmt: skip
SPEC = {"lookback": 20, "top_k": 2, "frequency": "weekly"}


def test_inactive_overlay_changes_nothing(quant_home):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C", "D"), make_costs(slippage_rate=0.0005)

    def run(overlay):
        strategy = strategies.build(universe.symbols, SPEC)
        result = run_backtest(
            market, universe, costs, strategy, days[30], days[-1], overlay=overlay
        )
        return [r.to_dict() for r in result.records]

    plain = run(None)
    assert run(ro.Overlay()) == plain
    assert all(r["risk"] is None for r in plain)


def test_account_with_overlay_matches_backtest_replays_and_resumes(quant_home):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C", "D"), make_costs(slippage_rate=0.0005)
    config = ledger.AccountConfig(
        "risky", ledger.PAPER, 50000.0, f"{days[30]:%Y-%m-%d}", dict(SPEC)
    )
    ledger.create_account(config, universe, costs, RISK)
    for day in days[30:]:  # 一天一天推进：每天都从日志恢复状态，行情也只到当天
        ledger.advance("risky", day, market.truncated(day))
    journal = ledger.read_journal("risky")
    backtest = run_backtest(market, universe, costs, strategies.build(universe.symbols, SPEC), days[30],
                            days[-1], 50000.0, overlay=ro.from_dict(RISK))  # fmt: skip
    assert [e["record"] for e in journal] == [r.to_dict() for r in backtest.records]
    assert ledger.verify("risky", market) == []
    # 规则确实起过作用：有被缩放的信号，也有非信号日的回撤减仓
    notes = [e["record"]["risk"] for e in journal if e["record"]["risk"]]
    rules = {s["rule"] for n in notes for s in n["steps"]}
    assert {"max_weight", "drawdown"} <= rules and any(n["trigger"] == "drawdown" for n in notes)
    assert all("risk_state" in e["state"] for e in journal)
    # 任何一天的目标权重都没有超过策略原本给的
    for note, entry in ((e["record"]["risk"], e) for e in journal if e["record"]["risk"]):
        if entry["record"]["signal"] is None:
            # 档位放宽的那一天不出单（非信号日不加仓），只留一条说明
            assert note["trigger"] == "drawdown_pending"
            continue
        assert all(
            w <= note["raw"].get(s, 0.0) + 1e-6 for s, w in entry["record"]["signal"].items()
        )


def _crash_market():
    """A 先平后跌再平：40 天 2.0，之后每天跌 2% 共 12 天，之后不动。B 一直不动。"""
    days = pd.bdate_range("2026-01-05", periods=120)
    a = [2.0] * 40 + [2.0 * 0.98**i for i in range(1, 13)] + [2.0 * 0.98**12] * 68
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, a, strict=True)}),
            "B": make_bars({d: (4.0, 4.0) for d in days})}  # fmt: skip
    return make_market(bars, days=days), days


def test_drawdown_rule_checked_on_signal_days_cuts_and_later_reenters(quant_home):
    market, days = _crash_market()
    universe = make_universe("A", "B")
    plan = {d: {"A": 1.0} for d in days if d.weekday() == 4}  # 每周五出信号，目标满仓 A
    overlay = ro.Overlay(drawdown_tiers=((0.05, 0.5), (0.10, 0.0)), drawdown_reset=20)
    simulator = Simulator(market, universe, make_costs(), Scripted(plan), overlay=overlay)
    account = Account.open(100000)
    records = [simulator.step(account, day) for day in days]
    by_day = dict(zip(days, records, strict=True))
    fridays = [d for d in days if d in plan]
    scales = {d: by_day[d].risk["steps"][0]["scale"] for d in fridays if by_day[d].risk["steps"]}
    # 下跌从第 41 天开始。第一个回撤超过 5% 的周五减到半仓，超过 10% 的周五清仓
    first_half = next(d for d, s in scales.items() if s == 0.5)
    first_zero = next(d for d, s in scales.items() if s == 0.0)
    assert first_half < first_zero
    assert by_day[first_half].signal == {"A": 0.5} and by_day[first_zero].signal == {}
    cleared = next(r for r in records if r.date > f"{first_zero:%Y-%m-%d}" and not r.positions)
    # 清仓后净值不动。最高点 20 个交易日没被刷新后重新起算，之后的周五重新满仓
    back = next(
        d for d in fridays if d > pd.Timestamp(cleared.date) and by_day[d].signal == {"A": 1.0}
    )
    assert account.shares("A") > 0
    age_at_reset = [r for r in records if r.date == f"{back:%Y-%m-%d}"][0]
    assert age_at_reset.risk["steps"] == []
    # 非信号日从不交易
    assert all(r.signal is None for d, r in by_day.items() if d not in plan)


def test_daily_drawdown_check_cuts_between_signals_and_never_adds(quant_home):
    market, days = _crash_market()
    universe = make_universe("A", "B")
    plan = {days[4]: {"A": 0.6, "B": 0.3}}  # 只在第一个周五出一次信号
    overlay = ro.Overlay(
        drawdown_tiers=((0.03, 0.5), (0.06, 0.0)), drawdown_reset=100, drawdown_check="daily"
    )
    simulator = Simulator(market, universe, make_costs(), Scripted(plan), overlay=overlay)
    account = Account.open(100000)
    records = [simulator.step(account, day) for day in days]
    cuts = [r for r in records if r.risk and r.risk["trigger"] == "drawdown"]
    assert len(cuts) == 2  # 两档各触发一次，之后不重复
    first, second = cuts
    # 第一次：两只都按比例减半（不换品种）
    assert set(first.signal) == {"A", "B"}
    assert first.signal["A"] == pytest.approx(first.risk["raw"]["A"] * 0.5, abs=1e-6)
    assert first.signal["B"] == pytest.approx(first.risk["raw"]["B"] * 0.5, abs=1e-6)
    assert {o.side for o in first.orders} == {"sell"}
    # 第二次：系数从 0.5 到 0，全部清掉
    assert second.signal == {} and all(o.close_position for o in second.orders)
    assert account.positions == {}
    # 清仓后净值不再变化，最高点 100 个交易日没被刷新 → 按规格重新起算，这一档的系数回到 1.0。
    # 非信号日不加仓，所以账上仍然是空仓，但状态里的系数必须跟着新规则走，否则下一次回撤
    # 拿旧的 0.0 当基准，该减的仓反而减不掉（评审 F7）
    assert account.risk_state["scale"] == 1.0
    pending = [r for r in records if r.risk and r.risk["trigger"] == "drawdown_pending"]
    assert len(pending) == 1 and pending[0].signal is None and not pending[0].orders
    assert pending[0].risk["steps"][0]["rule"] == "drawdown_pending"
    assert pending[0].risk["steps"][0]["applied_scale"] == 0.0
    # 全程没有任何买入发生在减仓之后
    after = [f for r in records if r.date > first.date for f in r.fills]
    assert after and all(f.side == "sell" for f in after)


def test_turning_the_rule_off_clears_its_state_and_on_again_starts_fresh(quant_home):
    market, days = _random_market()
    universe, costs = make_universe("A", "B", "C", "D"), make_costs()
    config = ledger.AccountConfig("acct", ledger.PAPER, 50000.0, f"{days[30]:%Y-%m-%d}", dict(SPEC))
    ledger.create_account(config, universe, costs)
    ledger.advance("acct", days[60], market)
    assert "risk_state" not in ledger.read_journal("acct")[-1]["state"]
    ledger.reconfigure("acct", {"risk": {"drawdown_tiers": [[0.05, 0.5]]}}, "启用回撤规则")
    ledger.advance("acct", days[100], market)
    entries = ledger.read_journal("acct")
    started = next(e for e in entries if "risk_state" in e["state"])
    assert started["date"] == f"{days[61]:%Y-%m-%d}"
    assert started["state"]["risk_state"]["peak"] == pytest.approx(started["record"]["nav"])
    ledger.reconfigure("acct", {"risk": {}}, "关掉")
    ledger.advance("acct", days[120], market)
    assert "risk_state" not in ledger.read_journal("acct")[-1]["state"]
    assert ledger.verify("acct", market) == []


def test_signal_switch_off_also_stops_risk_cuts(quant_home):
    market, days = _crash_market()
    plan = {days[4]: {"A": 0.9}}
    overlay = ro.Overlay(drawdown_tiers=((0.03, 0.0),), drawdown_check="daily")
    simulator = Simulator(
        market, make_universe("A", "B"), make_costs(), Scripted(plan), overlay=overlay
    )
    account = Account.open(100000)
    for day in days[:6]:
        simulator.step(account, day)
    held = account.shares("A")
    records = [simulator.step(account, day, allow_signal=False) for day in days[6:70]]
    # 「关掉量化、保留持仓」：信号开关关着时，风控也不替你卖
    assert account.shares("A") == held and all(r.signal is None for r in records)
    assert account.risk_state["peak"] > 0  # 状态照常更新


# ---------------------------------------------------------------- 风险度量


def test_var_and_es_by_hand():
    days = pd.bdate_range("2026-01-05", periods=21)
    returns = [-0.05, -0.04, -0.03, 0.01, 0.02] + [0.001 * i for i in range(15)]
    prices, price = [10.0], 10.0
    for r in returns:
        price *= 1 + r
        prices.append(price)
    view = _market({"A": prices}, days).view(days[-1])
    # 20 个日收益，置信度 90%：最差的 floor(20 × 0.1) = 2 天是 -5%、-4%。VaR = 4%，ES = 4.5%
    assert risk_metrics.historical_var_es({"A": 1.0}, view, 20, 0.90) == pytest.approx(
        (0.04, 0.045)
    )
    assert risk_metrics.historical_var_es({"A": 0.5}, view, 20, 0.90) == pytest.approx(
        (0.02, 0.0225)
    )
    # 95%：ceil(20 × 0.05) = 1 天
    assert risk_metrics.historical_var_es({"A": 1.0}, view, 20, 0.95) == pytest.approx((0.05, 0.05))
    # 只有 20 个日收益，凑不满 21 天的窗口 → 算不出来，返回 (None, None) 而不是 0
    assert risk_metrics.historical_var_es({"A": 1.0}, view, 21, 0.95) == (None, None)
    assert risk_metrics.historical_var_es({}, view, 20) == (0.0, 0.0)
    # 尾部天数：不少于要求的比例，且样本撑不起这个置信度时明确算不出来（评审 F12）
    assert [risk_metrics.tail_coverage(n, 0.95) for n in (19, 20, 21, 40, 41)] == [
        None, 1, 2, 2, 3
    ]  # fmt: skip
    assert risk_metrics.tail_coverage(20, 0.90) == 2  # 20 × 0.1 的二进制是 1.999…，先取整再 ceil
    assert risk_metrics.tail_coverage(0, 0.95) is None


def test_correlation_concentration_and_snapshot():
    a = _alternating(80, 0.0, 0.01)
    b = _alternating(80, 0.0, -0.01)
    market = _market({"A": a, "B": b, "C": [2.0] * 80})
    view = market.view(LONG[-1])
    corr = risk_metrics.correlation(view, ["A", "B"], 20)
    assert corr.loc["A", "B"] == pytest.approx(-1.0, abs=1e-6)
    assert risk_metrics.correlation(view, ["A"], 20) is None
    assert risk_metrics.correlation(view, ["A", "B"], 200) is None
    universe = _classed_universe({"A": "股票", "B": "股票", "C": "债券"})
    focus = risk_metrics.concentration({"A": 0.5, "B": 0.2, "C": 0.1}, universe)
    assert focus["max_symbol"] == "A" and focus["by_class"] == pytest.approx(
        {"股票": 0.7, "债券": 0.1}
    )
    assert focus["cash"] == pytest.approx(0.2)
    equity = 10000.0
    positions = {"A": int(5000 / a[-1]), "C": 1000}
    overlay = ro.Overlay(drawdown_tiers=((0.1, 0.5), (0.2, 0.0)))
    snap = risk_metrics.snapshot(positions, equity, 0.95, {"peak": 1.0, "age": 7, "scale": 1.0}, market,
                                 universe, LONG[-1], overlay)  # fmt: skip
    assert snap["weights"]["C"] == pytest.approx(0.2)
    assert snap["var"] is None and snap["volatility"] is not None  # 250 天的历史不够，60 天的够
    assert snap["drawdown"]["depth"] == pytest.approx(0.05) and snap["drawdown"][
        "to_next_tier"
    ] == pytest.approx(0.05)
    assert snap["drawdown"]["tier_scale"] == 1.0
    empty = risk_metrics.snapshot({}, equity, 1.0, None, market, universe, LONG[-1], ro.Overlay())
    assert (
        empty["volatility"] == 0.0
        and empty["concentration"]["cash"] == 1.0
        and empty["drawdown"] is None
    )


# ---------------------------------------------------------------- 事前检查与命令行


def test_order_and_turnover_percentage_limits(quant_home):
    days = DAYS
    market = make_market({"A": make_bars({d: (2.0, 2.0) for d in days}),
                          "B": make_bars({d: (4.0, 4.0) for d in days})})  # fmt: skip
    universe = make_universe("A", "B")
    account = Account.open(20000.0)
    orders = [Order("A", "buy", 4000, f"{days[0]:%Y-%m-%d}", False, 2.0),
              Order("B", "buy", 2000, f"{days[0]:%Y-%m-%d}", False, 4.0)]  # fmt: skip

    def blocked(**limits):
        base = {"trading_enabled": True, "max_order_amount": 1e9, "max_orders": 9,
                "max_drawdown_pause": 0.25, "cash_tolerance": 1.0}  # fmt: skip
        ticket = ticket_module.build_ticket(
            "t", account, orders, market, universe, ticket_module.RiskLimits(**{**base, **limits}),
            days[0], days[1], pd.Series([1.0, 1.0]), equity=20000.0,
        )  # fmt: skip
        return ticket.blocked

    assert blocked() == []
    # 买 A 4000 × 2.04 = 8160 元（40.8%），买 B 2000 × 4.08 = 8160 元
    assert (
        len(blocked(max_order_pct=0.4)) == 2 and "超过总资产的 40%" in blocked(max_order_pct=0.4)[0]
    )
    assert blocked(max_order_pct=0.41) == []
    assert blocked(max_turnover_pct=0.8) == ["清单买卖金额合计 16,320 元超过总资产的 80%"]
    assert blocked(max_turnover_pct=0.82) == []


def test_risk_commands_and_account_options(quant_home):
    import shutil
    from pathlib import Path

    shutil.copytree(Path(__file__).parents[1] / "config", quant_home / "config")
    made = runner.invoke(app, ["account-create", "r1", "--lookback", "20", "--top-k", "2", "--start", "2026-03-02",
                               "-R", "vol_target=0.12", "-R", "drawdown_tiers=[[0.1,0.5],[0.15,0]]"])  # fmt: skip
    assert (
        made.exit_code == 0
        and "组合年化波动目标 12%" in made.output
        and "回撤 10% 时仓位降到" in made.output
    )
    assert ledger.load_config("r1").risk["vol_target"] == 0.12
    plain = runner.invoke(
        app, ["account-create", "r2", "--lookback", "20", "--top-k", "2", "--start", "2026-03-02"]
    )
    assert (
        "风控规则：没有启用" in plain.output and not ledger.load_config("r2").build_overlay().active
    )
    bad = runner.invoke(app, ["account-create", "r3", "--lookback", "20", "--top-k", "2", "--start", "2026-03-02",
                              "-R", "vol_targte=0.12"])  # fmt: skip
    assert bad.exit_code == 1 and "不认识的项" in bad.output and "r3" not in ledger.list_accounts()
    changed = runner.invoke(
        app, ["account-reconfigure", "r2", "--set", "risk.max_weight=0.4", "--reason", "测试"]
    )
    assert changed.exit_code == 0 and "risk.max_weight：1.0 → 0.4" in changed.output
    refused = runner.invoke(
        app, ["account-reconfigure", "r2", "--set", "risk.max_weight=4", "--reason", "x"]
    )
    assert refused.exit_code == 1 and ledger.load_config("r2").risk["max_weight"] == 0.4
    assert "还没有处理过任何交易日" in runner.invoke(app, ["risk", "r2"]).output
