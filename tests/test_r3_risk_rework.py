"""第 3 轮风控返工的常驻回归钉子。

`review/tests_r3a/` 里的用例是评审的产物，会随评审目录一起留档；这一份是把其中站得住的结论
移植成项目自己的测试，并按返工后的规格（`docs/撮合规则.md` 第 10 节）钉住口径。
三条我判定不成立的异议（F2b 的参考值、F6 的报错位置、F10b 的可交换性）在这里按**我认为正确的
行为**写，理由记在 `review/R3a_findings.md` 的返工结论一节。
"""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from conftest import Scripted, make_bars, make_costs, make_market, make_universe

from quant.backtest.account import Account
from quant.paper import ledger
from quant.risk import metrics as risk_metrics
from quant.risk import overlay as ro
from test_risk import LONG, _alternating, _classed_universe, _market  # fmt: skip


def test_missing_day_counts_as_zero_return_instead_of_deleting_the_row():
    """F2b（P0）：窗口必须正好是 `vol_lookback` 行，缺行情的日子不删行。

    反例设计成「删行一定会算错」：B 在窗口中段停牌 5 天，而那 5 天本来是它波动最大的 5 天。
    删行会把窗口整体往前挪 5 天（多出来的 5 行来自更早的历史），σ 就站在另一段历史上。
    """
    n = 40
    a = [2.0]
    for i in range(n):
        a.append(a[-1] * (1.01 if i % 2 == 0 else 0.99))
    b = [4.0]
    for i in range(n):
        step = 0.06 if 25 <= i < 30 else (0.004 if i % 2 == 0 else -0.004)
        b.append(b[-1] * (1 + step))
    days = pd.bdate_range("2026-01-05", periods=n + 1)
    bars = {
        "A": make_bars({d: (p, p) for d, p in zip(days, a, strict=True)}),
        "B": make_bars({d: (p, p) for d, p in zip(days, b, strict=True)}),
    }
    for d in days[25:30]:  # B 在这 5 个交易日没有行情（停牌），在窗口内
        bars["B"].loc[d, "close"] = np.nan
    market = make_market(bars, days=days)
    view = market.view(days[-1])

    got, info = ro.return_matrix(view, ["A", "B"], 20)
    assert got is not None and len(got) == 20, f"窗口被删行挪短了：{len(got)} 行"
    assert info["days"] == 20 and info["missing"]["B"] == 5 and info["missing"]["A"] == 0
    assert not got.isna().any().any()

    estimate = ro.volatility_estimate({"A": 0.5, "B": 0.5}, view, 20)
    by_hand = float(np.std(got.to_numpy() @ np.array([0.5, 0.5]), ddof=1) * math.sqrt(244))
    assert estimate.sigma == pytest.approx(by_hand)
    assert "共缺 5 天" in estimate.note and estimate.ok  # 样本缺口要一并交出去

    # 删掉整行的另一种写法会给出明显不同的数，钉子才有意义
    prices = view.adjusted_close(["A", "B"]).tail(21)
    dropped = prices.dropna(how="any").pct_change(fill_method=None).iloc[1:]
    assert len(dropped) == 15
    naive = float(np.std(dropped.to_numpy() @ np.array([0.5, 0.5]), ddof=1) * math.sqrt(244))
    assert abs(naive - by_hand) > 0.01, f"这个数据分不出删行与零填充的差异：{naive} vs {by_hand}"


def test_halt_then_resume_puts_the_whole_gap_on_the_resumption_day():
    """停牌期间按上一收盘估值（当天没有收益），复牌那天计入从上一收盘到新收盘的完整缺口。

    这与账户那天的净值变化一致：停牌时估值不动，复牌时净值确实跳了 20%。
    把「缺行情的那天记 0」理解成「这一只的收益整天记 0」会把跳空那天也记成 0，
    σ 会偏低，缩放就不够——而 σ 偏低恰恰是最不该错的方向。
    """
    n = 30
    prices = [2.0] * 11 + [2.0 * 1.2] * 20  # 第 11 天停牌，第 12 天以 +20% 复牌
    days = pd.bdate_range("2026-01-05", periods=n + 1)
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})}
    bars["B"] = pd.DataFrame(
        {"open": 4.0, "high": 4.0, "low": 4.0, "close": 4.0, "volume": 1e6}, index=days
    )
    for d in days[11:12]:
        bars["A"].loc[d, ["open", "high", "low", "close"]] = np.nan
    market = make_market(bars, days=days)
    got, info = ro.return_matrix(market.view(days[-1]), ["A"], 20)
    assert got is not None and len(got) == 20
    assert info["missing"] == {"A": 1}
    # 窗口从 day 10 开始，day 11 停牌（missing），day 12 复牌
    # got 的行索引：0=day10→day11, 1=day11→day12, 2=day12→day13, ...
    # day 12 的收益 = (2.4 - 2.0) / 2.0 = 0.2
    assert got["A"].iloc[1] == pytest.approx(0.2)  # 复牌那天：整个跳空计一次
    # 停牌那天（iloc[0]）的收益应该是 0（ffill 后价格不变）
    assert got["A"].iloc[0] == pytest.approx(0.0)
    # 其他天都是平的（价格不变），收益为 0
    assert got["A"].iloc[2:].abs().max() == pytest.approx(0.0, abs=1e-10)
    assert ro.portfolio_volatility({"A": 1.0}, market.view(days[-1]), 20) > 0.2


def test_symbol_without_any_price_in_the_window_refuses_to_estimate():
    """F2b 的另一半：窗口里一条行情都没有的品种，不能按 0 蒙混过去。"""
    bars = {
        "A": make_bars({d: (p, p) for d, p in zip(LONG, _alternating(80, 0.0, 0.01), strict=True)})
    }
    bars["B"] = bars["A"].copy()
    bars["B"]["close"] = np.nan
    market = make_market(bars, days=LONG)
    estimate = ro.volatility_estimate({"A": 0.5, "B": 0.5}, market.view(LONG[-1]), 20)
    assert not estimate.ok and estimate.sigma is None
    assert "一条行情都没有" in estimate.reason
    assert ro.portfolio_volatility({"A": 0.5, "B": 0.5}, market.view(LONG[-1]), 20) is None
    # 0 是有含义的数值，不能拿来当失败标记：VaR/ES 同一口径，算不出来返回 (None, None)
    got = risk_metrics.var_es_estimate({"A": 0.5, "B": 0.5}, market.view(LONG[-1]), 20)
    assert not got.ok and (got.var, got.es) == (None, None) and "一条行情都没有" in got.reason


def test_tier_membership_is_exact_without_any_slack():
    """F4/F13：档位归属由阈值本身决定。恰好到线归这一档，差一点点不触发。"""
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5), (0.20, 0.0)))
    assert (
        ro.drawdown_tier(0.8, 1.0, overlay).scale == 0.0
    )  # 1 - 0.8/1.0 的二进制是 0.19999999999999996
    assert ro.drawdown_tier(0.9, 1.0, overlay).scale == 0.5
    assert ro.drawdown_tier(0.9000000000001, 1.0, overlay).scale == 1.0  # 差一点点，不到线
    assert ro.drawdown_tier(0.945, 1.05, overlay).scale == 0.5  # 0.945/1.05 = 0.9 恰好到 10% 档
    assert ro.drawdown_tier(0.84, 1.05, overlay).scale == 0.0
    tier = ro.drawdown_tier(0.95, 1.0, overlay)
    assert tier.depth == pytest.approx(0.05) and tier.scale == 1.0
    assert tier.next_threshold == pytest.approx(0.10) and tier.to_next == pytest.approx(0.05)
    # 回撤幅度本身（报告用）不能是负数，也不能因为浮点噪声差一点点
    assert ro.drawdown_tier(1.0, 1.0, overlay).depth == 0.0
    assert ro.drawdown_tier(0.0, 0.0, overlay) == ro.DrawdownTier(0.0, 1.0, 0.10, 0.10)


def test_snapshot_scores_drawdown_against_including_todays_nav():
    """F13：净值刷新高点时，快照当场就该把回撤归零，不能等到下一次状态更新。"""
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5),))
    state = {"peak": 1.0, "age": 12, "scale": 0.5}
    view = risk_metrics.drawdown_view(state, 1.05, overlay)
    assert view["peak"] == 1.05 and view["depth"] == 0.0 and view["age"] == 0
    assert view["tier_scale"] == 1.0 and "高于记录里的最高点" in view["note"]
    assert "上次定仓用的是 50%" in view["gap"]
    back = risk_metrics.drawdown_view(state, 0.93, overlay)
    assert (
        back["peak"] == 1.0 and back["depth"] == pytest.approx(0.07) and back["tier_scale"] == 1.0
    )
    assert "下一个信号日" in back["gap"] or "当天档位一恶化" in back["gap"]


def test_broken_risk_state_fails_loudly_where_the_rule_is_visible(quant_home):
    """F6：残缺的 risk_state 不能静默当成「刚启用」。

    报错的位置：`overlay.read_state`（任何调用者都会撞上）+ `ledger`（能看见当天 risk 配置的那一层）。
    不放在 `Account.from_dict`：状态字段属于风控，账户对象读它只为原样带回，
    规则关掉时它允许是残缺或空的历史值，否则「先关掉再打开」那条正常流程会被拦死。
    """
    with pytest.raises(ValueError, match="残缺"):
        ro.read_state({"peak": 1.2})
    with pytest.raises(ValueError, match="不认识的项"):
        ro.read_state({"peak": 1.2, "age": 1, "scale": 0.5, "extra": 1})
    for bad in ({"peak": 0.0, "age": 1, "scale": 0.5}, {"peak": 1.0, "age": 1, "scale": 1.5},
                {"peak": 1.0, "age": -1, "scale": 0.5}, {"peak": float("nan"), "age": 1, "scale": 0.5}):  # fmt: skip
        with pytest.raises(ValueError):
            ro.read_state(bad)
    assert ro.read_state(None).peak == 0.0 and ro.read_state({}).peak == 0.0  # 整段缺失才是重新起算

    # 日志层面：启用了回撤规则的账户，state 里缺 risk_state 就必须停下来，不能悄悄重算起点
    days = pd.bdate_range("2026-01-05", periods=20)
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, [2.0] * 20, strict=True)})}
    market, universe = make_market(bars, days=days), make_universe("A")
    config = ledger.AccountConfig("rr", ledger.PAPER, 50000.0, f"{days[0]:%Y-%m-%d}",
                                  {"lookback": 5, "top_k": 1, "frequency": "daily"})  # fmt: skip
    ledger.create_account(config, universe, make_costs(), {"drawdown_tiers": [[0.05, 0.5]]})
    for day in days[:12]:
        ledger.advance("rr", day, market)
    entries = ledger.read_journal("rr")
    peak = entries[-1]["state"]["risk_state"]["peak"]
    assert peak > 0
    broken = json.loads(json.dumps(entries[-1]["state"]))
    broken.pop("risk_state")
    with pytest.raises(Exception, match="risk_state"):
        ledger.check_risk_state("rr", Account.from_dict(broken), ledger.config_timeline("rr"))
    broken["risk_state"] = {"age": 3}
    with pytest.raises(Exception, match="残缺"):
        ledger.check_risk_state("rr", Account.from_dict(broken), ledger.config_timeline("rr"))


def test_order_of_the_two_caps_is_part_of_the_spec():
    """F10b（异议）：两条上限同时超限时，两种顺序各收敛到一个可行解，顺序是指定的一部分，不做交换律。

    这条用例不判谁对谁错，只把「指定顺序的结果」和「另一个可行解」同时钉住：
    换了顺序就会得到不同的分布，而两个结果都满足两条约束——所以必须由规格固定，
    回测、模拟盘、实盘同序才有可比性。
    """
    view = _market({"A": [2.0] * 80, "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed_universe({"A": "股票", "B": "股票"})
    raw = {"A": 0.7, "B": 0.3}
    overlay = ro.Overlay(max_weight=0.4, class_cap=0.5)
    spec, steps = ro.apply(raw, view, universe, overlay)
    assert spec == pytest.approx({"A": 2 / 7, "B": 1.5 / 7})  # 先截单到 0.4，再整类缩到 0.5
    assert [s["rule"] for s in steps] == ["max_weight", "class_cap"]
    other = {
        s: min(w, 0.4)
        for s, w in dict(ro.apply(raw, view, universe, ro.Overlay(class_cap=0.5))[0]).items()
    }
    assert other == pytest.approx({"A": 0.35, "B": 0.15})
    assert sum(spec.values()) == pytest.approx(0.5) == sum(other.values())
    for result in (spec, other):
        assert max(result.values()) <= 0.4 + 1e-12 and sum(result.values()) <= 0.5 + 1e-12


def test_dust_weights_are_dropped_and_recorded():
    """drop_dust：缩放后小于 EPS 的条目丢掉，报告里看得见丢了几条。"""
    view = _market({"A": _alternating(80, 0.0, 0.01), "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed_universe({"A": "x", "B": "y"})
    # 回撤系数极小（1e-13）时，权重变成 dust（大于 0 但小于 EPS）
    weights, steps = ro.apply(
        {"A": 0.5, "B": 0.5}, view, universe, ro.Overlay(), drawdown=(0.2, 1e-12)
    )
    assert weights == {}
    assert [s["rule"] for s in steps] == ["drawdown", "drop_dust"]
    assert steps[0]["rule"] == "drawdown"  # 回撤系数
    assert len(steps[1]["symbols"]) == 2  # 丢掉了 2 条 dust
    # 回撤系数是 0 但仓位本来就是空的时候，drawdown 步骤仍然记录（规则被应用了，只是没效果）
    weights2, steps2 = ro.apply({}, view, universe, ro.Overlay(), drawdown=(0.2, 0.0))
    assert weights2 == {}
    assert len(steps2) == 1 and steps2[0]["rule"] == "drawdown"


def test_daily_check_records_every_state_change(quant_home):
    """F7 的留痕：非信号日档位放宽不出单，但状态和记录都要跟上；只有浮点差时什么都不写。"""
    days = pd.bdate_range("2026-01-05", periods=60)
    prices = [2.0] * 10 + [2.0 * (1 - 0.01 * i) for i in range(1, 31)] + [2.0 * 0.7] * 20
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})}
    market, universe = make_market(bars, days=days), make_universe("A")
    overlay = ro.Overlay(drawdown_tiers=((0.03, 0.5), (0.08, 0.0)), drawdown_reset=200,
                         drawdown_check="daily")  # fmt: skip
    from quant.backtest.simulator import Simulator

    simulator = Simulator(
        market, universe, make_costs(), Scripted({days[4]: {"A": 0.9}}), overlay=overlay
    )
    account = Account.open(100000)
    records = [simulator.step(account, day) for day in days]
    notes = [r.risk for r in records if r.risk]
    triggers = [n["trigger"] for n in notes]
    assert triggers.count("drawdown") == 2 and triggers.count("drawdown_pending") == 0
    # 档位放宽：用新的账户和模拟器，从放宽后的规则开始
    account2 = Account.open(100000)
    account2.risk_state = {"peak": 1.0, "age": 50, "scale": 0.0}  # 之前深档，scale=0
    relaxed = ro.Overlay(drawdown_tiers=((0.30, 1.0),), drawdown_reset=200, drawdown_check="daily")
    simulator2 = Simulator(
        market, universe, make_costs(), Scripted({days[4]: {"A": 0.9}}), overlay=relaxed
    )
    # 在非信号日推进一天，档位放宽应该记一条 pending
    record = simulator2.step(account2, days[10])
    assert account2.risk_state["scale"] == 1.0  # 系数跟着新规则走
    assert record.risk is not None
    assert record.risk["trigger"] == "drawdown_pending"
    assert record.signal is None and record.orders == []
    step = record.risk["steps"][0]
    assert {"tier_scale", "applied_scale", "drawdown"} <= set(step)
    assert step["tier_scale"] == 1.0 and step["applied_scale"] == 0.0
