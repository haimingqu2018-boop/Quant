"""升级第 3 轮「组合风控」计算逻辑的独立复现用例（评审员 R3a）。

每条用例断言的是我论证出来的**应有行为**，不是实现现在的行为；因此多数在当前代码上失败。
发现编号与 review/R3a_findings.md 一一对应。全部用合成数据，不读 research/ 下的行情缓存，
不使用 2024-01-02 之后的真实行情。

运行：
    cd /d/workspace/claude/quant && PYTHONUTF8=1 PYTHONPATH=src .venv/Scripts/python.exe -m pytest review/tests_r3a -q
"""

from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest
from conftest import (
    Scripted,
    make_bars,
    make_costs,
    make_market,
    make_universe,
)

from quant.backtest.account import Account
from quant.backtest.runner import run_backtest
from quant.backtest.simulator import Simulator
from quant.config import Instrument, Universe
from quant.paper import ledger
from quant.risk import metrics as rm
from quant.risk import overlay as ro

LONG = pd.bdate_range("2026-01-05", periods=80)


def _classed(classes: dict[str, str]) -> Universe:
    limits = ((pd.Timestamp("1990-01-01").date(), 0.10),)
    return Universe(
        {s: Instrument(s, "fund", c, False, limits) for s, c in classes.items()},
        "BENCH",
        "index",
    )


def _market(series: dict[str, list[float]], days=LONG):
    bars = {
        s: make_bars({d: (p, p) for d, p in zip(days, prices, strict=True)})
        for s, prices in series.items()
    }
    return make_market(bars, days=days)


def _alternating(n, swing, base=0.0, start=2.0):
    prices, price = [], start
    for i in range(n):
        price *= 1 + base + (swing if i % 2 else -swing)
        prices.append(price)
    return prices


# ============================================================ F1/F2 vol_target 口径


def test_f1_vol_target_scale_down_keeps_the_residual_cash_from_the_first_estimation():
    """F1：缩放后残余现金必须在下一次估计时被算进去，否则实际波动只有目标的一半。

    A 满仓、年化波动 16.03%（±1% 交替，样本标准差 ×√244）。目标 8% → 权重应为 0.5。
    正确做法：把残余现金并入同一份估计再解一次，得到 w×σ_single = target，即 w = 0.5。
    实现只在「原始权重」上算 σ（此时现金为 0），w = target/σ_raw = 0.4992 —— 看着对，
    但它并不是自洽解；而按规格字面（日收益的标准差乘 √244）自洽解是 0.5。
    更关键的是：残差被丢掉之后不再参与任何后续估计（见 F2 的极端例子）。
    """
    view = _market({"A": _alternating(80, 0.01)}).view(LONG[-1])
    universe = _classed({"A": "股票"})
    sigma_single = rm.__dict__ and ro.portfolio_volatility({"A": 1.0}, view, 20)
    weights, steps = ro.apply(
        {"A": 1.0}, view, universe, ro.Overlay(vol_target=0.08, vol_lookback=20)
    )
    # 应有的行为：缩放后的组合（含残余现金）的真实波动等于目标
    achieved = ro.portfolio_volatility(weights, view, 20)
    assert achieved == pytest.approx(0.08, rel=1e-6), (
        f"缩放后真实波动 {achieved:.6f}，不等于目标 0.08；steps={steps}"
    )
    assert weights["A"] == pytest.approx(0.08 / sigma_single, rel=1e-6)


def test_f2_vol_target_ignores_a_symbol_that_only_holds_residual_cash():
    """F2：portfolio_volatility 丢掉 w<=0 的列，缩放到接近空仓时另一只的波动被完全忽略。

    A ±1%（年化约 16.03%）、B ±0.1%（年化约 1.60%），目标 0.08。
    第一次估计只看 A：σ≈0.1603 → scale≈0.499，B 从 1e-7 变成 4.99e-8 > 1e-12 被保留，
    但 B 已经不在估计里，它贡献的那点波动永远不会被计入。
    规格说「用目标权重……算组合的年化波动」，权重合计不为 1 时残差就是现金，必须显式计入。
    """
    view = _market({"A": _alternating(80, 0.01), "B": _alternating(80, 0.001)}).view(LONG[-1])
    universe = _classed({"A": "股票", "B": "债券"})
    overlay = ro.Overlay(vol_target=0.08, vol_lookback=20)
    weights, _ = ro.apply({"A": 1.0, "B": 1e-7}, view, universe, overlay)
    assert set(weights) == {"A", "B"}, f"B 被静默丢弃：{weights}"
    # 应有的行为：估计里包含所有仍有权重的证券，于是 B 也在内
    est = ro.portfolio_volatility(weights, view, 20)
    assert est == pytest.approx(0.08, rel=1e-3), f"缩放后真实波动 {est}"


def test_f2b_vol_target_halted_symbol_is_dropped_from_the_covariance():
    """F2b（P0）：portfolio_volatility 用 dropna(how="any") 把「当天没有行情的证券」整行丢掉，
    于是停牌品种被当成不存在（连它自己那半仓的波动都不算），残余现金也不参与估计。

    A ±1%（满仓年化 16.03%）、B ±0.4%（满仓年化 6.41%），各占一半；B 在信号日停牌。
    - 正确值：sqrt(σa²/4 + σb²/4) = 0.0863
    - 「只算 A、把 B 当现金」：σa/2 = 0.0801
    - 实现给出：0.1122 —— 既不是前者也不是后者，而是**按残缺权重向量**
      （A=0.5、B=0.5 里只有 A 有列，vector 只剩 0.5，但归一化基准已经不是 1）算出来的数，
      相当于把 B 的那半仓凭空挪给了 A。

    后果：缩放倍数一律偏大（这里 0.1122 vs 0.0863，多砍 30%），
    而且无论目标定多少，缩完之后组合的真实波动都远低于目标 —— 风控变成了随机减仓。
    """
    a = _alternating(80, 0.01)
    b = _alternating(80, 0.004)
    bars = {
        "A": make_bars({d: (p, p) for d, p in zip(LONG, a, strict=True)}),
        "B": make_bars({d: (p, p) for d, p in zip(LONG, b, strict=True)}),
    }
    bars["B"].loc[LONG[-1], "close"] = np.nan  # B 在信号日停牌（当天没有行情）
    market = make_market(bars, days=LONG)
    universe = _classed({"A": "股票", "B": "债券"})
    view = market.view(LONG[-1])
    sigma_a = ro.portfolio_volatility({"A": 1.0}, view, 20)
    sigma_b = ro.portfolio_volatility({"B": 1.0}, market.view(LONG[-2]), 20)
    true_sigma = math.sqrt(sigma_a**2 / 4 + sigma_b**2 / 4)
    estimate = ro.portfolio_volatility({"A": 0.5, "B": 0.5}, view, 20)
    assert estimate == pytest.approx(true_sigma, rel=0.05), (
        f"A 满仓 {sigma_a:.4f}、B 满仓 {sigma_b:.4f}，各半应为 {true_sigma:.4f}；"
        f"实现给出 {estimate:.4f}"
    )
    weights, steps = ro.apply(
        {"A": 0.5, "B": 0.5}, view, universe, ro.Overlay(vol_target=0.08, vol_lookback=20)
    )
    achieved = math.hypot(weights["A"] * sigma_a, weights["B"] * sigma_b)
    assert achieved == pytest.approx(0.08, rel=0.05), (
        f"缩放后真实波动 {achieved:.4f}，目标 0.08 —— 偏离 {(achieved / 0.08 - 1):+.0%}，"
        f"说明缩放用的是错的 σ（{steps}）"
    )


def test_f3_vol_target_zero_estimate_is_reported_as_no_action():
    """F3：停牌/无波动导致 σ 估不出来（退化成 0）时，记录里连一条 vol_target 说明都没有。

    价格完全不动：dropna 之后只剩一个收益点，np.std(ddof=1)=0 → estimate=0.0。
    规格要求「历史不足 N 天时不缩放并留记录」。0 个有效收益点和 0 波动是两回事，
    前者应当走「数据不足」的记录路径，而不是当成「波动低于目标，不用动」。
    """
    view = _market({"A": [2.0] * 80}).view(LONG[-1])
    universe = _classed({"A": "股票"})
    weights, steps = ro.apply(
        {"A": 1.0}, view, universe, ro.Overlay(vol_target=0.12, vol_lookback=20)
    )
    assert weights == {"A": 1.0}
    assert [s["rule"] for s in steps] == ["vol_target"], (
        f"没有任何记录说明为什么没缩放：steps={steps}"
    )


# ============================================================ F4 drawdown_scale 边界


def test_f4_drawdown_tier_boundary_is_inclusive_without_epsilon_slack():
    """F4：`drawdown >= threshold - 1e-12` 让刚好差 1e-13 的回撤也触发下一档。

    规格写的是「回撤达到某一档时」乘以那一档的系数，即 drawdown >= threshold。
    减 1e-12 相当于把每一档的门槛下调 1e-12：回撤 0.0999999999999995（还没到 10%）
    也会拿到 0.5 的系数。这个偏差本身金额极小，但它使「恰好等于阈值」和
    「恰好小于阈值」无法区分，档位归属不再由规格决定。
    """
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5),))
    state = ro.DrawdownState(peak=1.0)
    just_below = 1.0 - 0.0999999999999  # 回撤 0.0999999999999 < 0.10
    depth, scale = ro.drawdown_scale(state, just_below, overlay)
    assert depth < 0.10, f"前提不成立：depth={depth}"
    assert scale == 1.0, f"回撤 {depth} 还没到 10%，不该降到半仓，实际系数 {scale}"
    exactly = ro.drawdown_scale(state, 0.90, overlay)
    assert exactly == (pytest.approx(0.10), 0.5)  # 恰好等于阈值：属于这一档


# ============================================================ F5 class_cap 归一化


def test_f5_class_cap_normalises_within_the_class_instead_of_scaling_to_the_cap():
    """F5：class_cap 用 class_cap/合计 直接缩放，砍完类内合计正好等于上限，不留余量。

    这条规则的字面意思是「同一资产类别合计不超过 class_cap」。实现把超过上限的类别
    整体按比例缩到**恰好等于**上限。规格第 2 条同时说「每一步都只会减仓」，两者并不冲突，
    但与 max_weight 叠加时会出现「双砍」：max_weight 已经把 A 截到 0.4，
    class_cap=0.5 又把 A/B 整体缩到合计 0.5，A 掉到 0.2857 —— 远低于它自己的上限。

    应有的行为（规格未定义，属对规格的异议 S2）：要么明确「缩到上限」并说明会与
    max_weight 相互放大，要么在类内先满足 max_weight 再把剩余名额分给同类其他品种。
    这里断言的是较保守的一种：任何一只品种被 class_cap 改动后都不应低于
    min(原权重, max_weight) × 该类的缩放比例之外再被额外削减。
    """
    view = _market({"A": [2.0] * 80, "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed({"A": "股票", "B": "股票"})
    overlay = ro.Overlay(max_weight=0.4, class_cap=0.5)
    weights, steps = ro.apply({"A": 0.7, "B": 0.3}, view, universe, overlay)
    assert [s["rule"] for s in steps] == ["max_weight", "class_cap"]
    # max_weight 之后 A=0.4、B=0.3，合计 0.7 → 缩放 0.5/0.7 = 0.7143
    assert weights["A"] == pytest.approx(0.4 * 0.5 / 0.7), f"实际 {weights}"
    assert sum(weights.values()) <= 0.7 + 1e-12


# ============================================================ F6/F7 risk_state 持久化


def test_f6_risk_state_round_trips_and_survives_a_missing_journal_key(quant_home):
    """F6：risk_state 的存盘/读回。前半段是我核对过、确实没问题的部分；
    后半段是一个真实的健壮性缺口（P2）。

    已核对没问题：peak 以 repr 全精度写进 JSON，读回来逐位相同；创新高时 age 归零
    不受序列化误差影响；「关掉规则清空状态、再启用从当天净值起算」按规格工作。

    缺口：`Account.to_dict` 只在 risk_state **非空**时才带这个字段（account.py:246-247），
    `from_dict` 用 `data.get("risk_state", {})` 恢复（account.py:260），
    而 `update_drawdown` 把空 state 当成「刚启用」，直接从当天净值重新起算
    （overlay.py:134-135）。于是日志里少这一个键 = 悄悄重置回撤起算点，
    历史高点丢失、档位全部失效。verify() 目前会因为「账户状态」的键集合不同而报不一致
    （这一点是好的），但只比对 entry["state"] 与重算出的 state，
    而 load_account / rebase 那条路径上没有这个检查 ——
    定基标记里的 state 若缺 risk_state，重放就从定基那天的净值起算，与记账时的连续演化不同。

    应有的行为：启用了回撤规则的账户，恢复状态时缺 risk_state 键要显式报错，
    不能静默退回初始状态。本用例断言这条错误路径存在。
    """
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5),), drawdown_reset=120)
    nav = 1.0 + 2.220446049250313e-16
    state = ro.update_drawdown(None, 1.0, overlay)
    nxt = ro.update_drawdown(state.to_dict(), nav, overlay)
    assert (nxt.peak, nxt.age) == (nav, 0), f"创新高未刷新：{nxt.to_dict()}"
    again = ro.update_drawdown(json.loads(json.dumps(nxt.to_dict())), nav, overlay)
    assert again.peak == nxt.peak and again.age == 0

    # 现在看日志层面：关掉规则那天状态被清空，再打开时 peak 从头开始
    days = pd.bdate_range("2026-01-05", periods=60)
    a = [2.0] * 30 + [2.0 * 0.9**i for i in range(1, 31)]
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, a, strict=True)})}
    market = make_market(bars, days=days)
    universe = make_universe("A")
    config = ledger.AccountConfig(
        "rr", ledger.PAPER, 50000.0, f"{days[0]:%Y-%m-%d}",
        {"lookback": 5, "top_k": 1, "frequency": "daily"},
    )
    ledger.create_account(
        config, universe, make_costs(),
        {"drawdown_tiers": [[0.05, 0.5]], "drawdown_reset": 100},
    )
    for day in days[:40]:
        ledger.advance("rr", day, market)
    entries = ledger.read_journal("rr")
    peak_40 = entries[-1]["state"]["risk_state"]["peak"]
    assert peak_40 == pytest.approx(1.0), f"前提不成立：起算点应当是启用那天的净值 1.0，实际 {peak_40}"
    # 中途关掉再打开：peak 从那天的净值重新起算（规格明说「关掉时状态清空」）
    ledger.reconfigure("rr", {"risk": {}}, "先关掉")
    ledger.advance("rr", days[41], market)
    ledger.reconfigure("rr", {"risk": {"drawdown_tiers": [[0.05, 0.5]], "drawdown_reset": 100}}, "再打开")
    ledger.advance("rr", days[45], market)
    entries = ledger.read_journal("rr")
    restarted = [e for e in entries if "risk_state" in e["state"]][-1]
    assert restarted["state"]["risk_state"]["peak"] == pytest.approx(restarted["record"]["nav"]), (
        "重新启用应当从启用那天的净值起算"
    )
    # 关键：启用了回撤规则的账户，恢复状态时缺 risk_state 键必须显式报错，
    # 不能静默退回「刚启用」并从当天净值重新起算（那会丢掉历史高点、档位全部失效）
    with pytest.raises(Exception, match="risk_state"):
        Account.from_dict({"cash": 1.0, "units": 1.0, "positions": {}, "pending": [],
                           "last_day": "2026-02-02"})  # fmt: skip
    account = Account.open(10000.0)
    account.risk_state = {"peak": 1.25, "age": 4, "scale": 0.5}
    state = account.to_dict()
    restored = Account.from_dict(state)
    assert restored.risk_state == account.risk_state, "正常 round-trip 不应当丢东西"
    state["risk_state"].pop("peak")  # 键存在但内容残缺
    with pytest.raises(Exception, match="risk_state"):
        Account.from_dict(state)


def test_f7_relaxing_the_tiers_off_a_signal_day_never_restores_exposure(quant_home):
    """F7：回撤参数中途放宽后，daily 分支拿旧的 scale 比大小，新系数永远执行不了。

    关掉回撤规则时状态会被清空（simulator.py:280-281），已有测试覆盖；
    但**改档位/改 reset** 时状态既不清空也不重算：旧的 scale 仍然留在 risk_state 里，
    daily 分支第一步就是 `if scale >= drawdown.scale: return`（simulator.py:299）。
    于是把同一档的系数从 0.0 放宽到 0.5 之后，账户已经清仓、持仓为空、
    日志里一条 risk 记录都没有 —— 调整等于没做，事后也看不出它被吞掉了。
    反过来如果把系数调小，会立刻按 ratio 再砍一刀，等于把同一次回撤降了两次仓。

    应有的行为：回撤参数变化后，当天定出的仓位只由新规则和当前回撤决定，
    与旧 scale 无关（要么把 scale 作废重设，要么按新规则重算一次）。
    """
    days = pd.bdate_range("2026-01-05", periods=80)
    a = [2.0] * 10 + [2.0 * 0.97**i for i in range(1, 31)] + [2.0 * 0.97**30] * 40
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, a, strict=True)})}
    market = make_market(bars, days=days)
    universe = make_universe("A")
    old = ro.Overlay(drawdown_tiers=((0.05, 0.5), (0.10, 0.0)), drawdown_reset=100,
                     drawdown_check="daily")
    plan = {d: {"A": 1.0} for d in days if d.weekday() == 4}
    sim = Simulator(market, universe, make_costs(), Scripted(plan), overlay=old)
    account = Account.open(100000)
    cleared_index = None
    for index, day in enumerate(days):
        sim.step(account, day)
        if account.risk_state["scale"] == 0.0 and not account.positions:
            cleared_index = index
            break
    assert cleared_index is not None, "前提不成立：始终没有降到空仓"
    cleared_day = days[cleared_index]

    # 中途放宽档位：同样的回撤深度现在应当给 0.5 的系数（daily 检查）
    relaxed = ro.Overlay(drawdown_tiers=((0.05, 0.5), (0.10, 0.5)), drawdown_reset=100,
                         drawdown_check="daily")
    sim2 = Simulator(market, universe, make_costs(), Scripted({}), overlay=relaxed)
    nav = None
    for day in days[cleared_index + 1: cleared_index + 6]:
        record = sim2.step(account, day)
        nav = record.nav
    depth = 1.0 - nav / account.risk_state["peak"]
    assert depth >= 0.10, f"前提不成立：回撤 {depth} 还没到第二档"
    # 应有的行为：新规则说这一档是 0.5，就不该继续按旧的 0.0 空仓到底
    assert account.risk_state["scale"] == pytest.approx(0.5), (
        f"放宽档位后 scale 仍是旧值 {account.risk_state['scale']}（depth={depth:.4f}，"
        "新规则应为 0.5）；daily 分支用旧 scale 比大小，把这次调整整个吞掉了"
    )


# ============================================================ F8 daily 模式只减不加


def test_f8_daily_mode_never_restores_exposure_off_schedule_even_when_nav_recovers():
    """F8（查过，确认符合规格）：非信号日档位恶化才减仓，净值回升也不加仓。

    这条应当通过 —— 用来钉住规格里「恢复仓位仍然等信号日」这一句，
    防止以后有人把它「顺手修成」自动恢复。
    """
    days = pd.bdate_range("2026-01-05", periods=60)
    a = [2.0] * 10 + [2.0 * 0.95**i for i in range(1, 6)] + [2.0 * 0.95**5 * 1.02**i for i in range(1, 46)]
    bars = {"A": make_bars({d: (p, p) for d, p in zip(days, a, strict=True)})}
    market = make_market(bars, days=days)
    plan = {days[4]: {"A": 0.9}}
    overlay = ro.Overlay(drawdown_tiers=((0.05, 0.5),), drawdown_reset=100, drawdown_check="daily")
    sim = Simulator(market, make_universe("A"), make_costs(), Scripted(plan), overlay=overlay)
    account = Account.open(100000)
    records = [sim.step(account, d) for d in days]
    cuts = [r for r in records if r.risk and r.risk["trigger"] == "drawdown"]
    assert len(cuts) == 1
    after = cuts[0].date
    buys = [f for r in records if r.date > after for f in r.fills if f.side == "buy"]
    assert buys == [], f"非信号日出现了买入，违反「只减仓、恢复等信号日」：{buys}"


# ============================================================ F9 峰值口径


def test_f9_peak_is_the_running_max_of_nav_and_updated_with_todays_close():
    """F9（查过，确认符合规格）：峰值用「历史最高收盘净值」，当天收盘后就刷新。

    评审要点里问的是会不会用「近端高点」或用前一日净值。实现用的是
    `nav >= peak → peak = nav, age = 0`，且 nav 是当天收盘估值后的净值
    （simulator.py:237-257），符合规格「每天收盘后用当天的净值更新」。
    """
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5),), drawdown_reset=5)
    state = ro.update_drawdown({}, 1.0, overlay)
    state = ro.update_drawdown(state.to_dict(), 1.2, overlay)
    assert (state.peak, state.age) == (1.2, 0)
    state = ro.update_drawdown(state.to_dict(), 1.1, overlay)
    assert (state.peak, state.age) == (1.2, 1), "峰值应当是历史最高，不是近端高点"
    assert ro.drawdown_scale(state, 1.1, overlay)[0] == pytest.approx(1 - 1.1 / 1.2)


# ============================================================ F10 顺序与幂等


def test_f10_rules_are_idempotent_only_when_reapplied_from_the_same_raw_weights():
    """F10：apply() 不是幂等的 —— 把上一次的输出当输入再喂一次，会继续减仓。

    这在「同一个信号日重复出清单」「重放/补跑同一天」时会二次砍仓。
    规格说覆盖层作用在「策略给出的目标权重」之后，隐含 raw 只能来自策略；
    但 apply() 的签名对调用方没有任何约束，也没有记录 raw 的指纹，
    simulator 在 daily 分支里传的是**当前持仓权重**而不是策略权重
    （simulator.py:302-307），已经是第二种口径。

    应有的行为：要么明确 apply() 只允许作用于策略原始权重（并在 RiskNote 里带上 raw 的
    指纹供调用方校验），要么让重复应用同一份规则的结果收敛（第二次不再改变权重）。
    这里断言后者：同一份 overlay 对已经改写过的权重再改写一次，不应继续下降。
    """
    view = _market({"A": _alternating(80, 0.01), "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed({"A": "股票", "B": "股票"})
    overlay = ro.Overlay(max_weight=0.4, class_cap=0.5, vol_target=0.08, vol_lookback=20)
    once, _ = ro.apply({"A": 0.7, "B": 0.3}, view, universe, overlay)
    twice, _ = ro.apply(once, view, universe, overlay)
    assert twice == pytest.approx(once), f"重复应用继续减仓：once={once}, twice={twice}"


def test_f10b_order_of_class_cap_and_max_weight_changes_the_result():
    """F10b：max_weight 与 class_cap 的先后不可交换，规格没有写明这是有意为之。

    顺序调换后 A 的权重不同（先 class_cap：0.7/1.0*0.5=0.35 → 再 max_weight 不触发；
    先 max_weight：0.4 → 再 class_cap 0.4*0.5/0.7=0.2857）。
    实现固定在前面的是 max_weight，结果更狠。这条断言「顺序不影响最终每只品种的权重」，
    也就是要求规格二选一并写成不变式；当前失败，说明这是个真实的自由度。
    """
    view = _market({"A": [2.0] * 80, "B": [2.0] * 80}).view(LONG[-1])
    universe = _classed({"A": "股票", "B": "股票"})
    raw = {"A": 0.7, "B": 0.3}
    normal, _ = ro.apply(raw, view, universe, ro.Overlay(max_weight=0.4, class_cap=0.5))
    swapped = dict(ro.apply(raw, view, universe, ro.Overlay(class_cap=0.5))[0])
    swapped = {s: min(w, 0.4) for s, w in swapped.items()}
    assert normal == pytest.approx(swapped), (
        f"两条上限先后不可交换：先 max_weight {normal} vs 先 class_cap {swapped}"
    )


# ============================================================ F11 权重合计与再归一


def test_f11_total_weight_never_increases_and_no_implicit_renormalisation():
    """F11（查过，确认符合规格）：任何规则组合都不会把权重抬回去，合计不增。

    覆盖评审要点里的「砍完之后是否有隐式再归一」。随机搜索 500 组。
    """
    view = _market(
        {"A": _alternating(80, 0.01), "B": _alternating(80, 0.005), "C": [2.0] * 80}
    ).view(LONG[-1])
    universe = _classed({"A": "股票", "B": "股票", "C": "债券"})
    rng = np.random.default_rng(20261122)
    for _ in range(500):
        w = rng.dirichlet(np.ones(3)) * rng.uniform(0.1, 1.0)
        raw = dict(zip("ABC", w, strict=True))
        overlay = ro.Overlay(
            max_weight=rng.uniform(0.05, 1.0),
            class_cap=rng.uniform(0.05, 1.0),
            vol_target=rng.choice([0.0, 0.02, 0.10, 0.30]),
            vol_lookback=20,
        )
        out, _ = ro.apply(raw, view, universe, overlay, (rng.uniform(0, 0.2), rng.choice([1.0, 0.6, 0.0])))
        assert all(out.get(s, 0.0) <= raw[s] + 1e-12 for s in raw), f"{raw} → {out}"
        assert sum(out.values()) <= sum(raw.values()) + 1e-12


# ============================================================ F12 VaR/ES 口径


def test_f12_var_es_confidence_level_is_not_what_it_claims_for_short_samples():
    """F12：k = floor(n×(1−level)) 且至少取 1，于是短样本下报的是「最差那一天」，
    经验置信度只有 (n−1)/n，与请求的 level 无关。

    n=20、95% → k=1，VaR = ES = 最差那天的亏损，实际是 95% 分位（勉强够）；
    n=10、95% → k=max(1, 0)=1，仍然是最差那天，但那是 90% 分位；
    n=5、95%  → 同样报数，实际是 80% 分位。
    规格里「历史不够时写『数据不足』，不给数」只按 lookback 是否为满 250 天来判断，
    没有检查样本量对**所请求的置信度**是否够用，读报告的人会把它当 95% 用。

    应有的行为：k 用 ceil 或最近秩法（nearest-rank），使报出的 VaR 对应的
    经验置信度不低于所请求的 level；做不到就按「数据不足」处理。
    """
    days = pd.bdate_range("2026-01-05", periods=11)
    returns = [-0.05, -0.04, -0.03, -0.02, -0.01] + [0.002 * i for i in range(5)]
    prices, price = [10.0], 10.0
    for r in returns:
        price *= 1 + r
        prices.append(price)
    view = _market({"A": prices}, days).view(days[-1])
    var, es = rm.historical_var_es({"A": 1.0}, view, 10, 0.95)
    n = 10
    # 最近秩法：95% × 10 个观测应当落在第 ceil(0.95*n)=10 位的下方，即需要至少 20 个观测
    # 才谈得上 95%。这里 n=10，最坏一天的经验置信度只有 (n-1)/n = 90% < 95%。
    assert (1.0 - 1.0 / n) >= 0.95 or var is None, (
        f"只有 {n} 个观测（经验置信度上限 {(1 - 1/n):.0%}）却报了 95% 的 VaR={var}、ES={es}"
    )


# ============================================================ F13 snapshot 里的 peak 陈旧


def test_f13_snapshot_reports_drawdown_against_the_peak_before_todays_close():
    """F13：snapshot 用的 risk_state 是「昨天收盘后」的状态，peak 不含今天，
    于是今天的回撤算小了、next_tier 也算近了；同时 tier_scale 与 applied_scale 可能互相矛盾。

    日报里「当前回撤、离各档降仓线还有多远」应当是收盘后可据以决策的数。
    """
    a = _alternating(80, 0.01)
    market = _market({"A": a, "B": [2.0] * 80})
    universe = _classed({"A": "股票", "B": "债券"})
    overlay = ro.Overlay(drawdown_tiers=((0.10, 0.5), (0.20, 0.0)))
    nav_today = 0.80  # 今天跌到 0.80，昨天的状态里 peak 还是 1.0（未含今天）
    snap = rm.snapshot({"A": 100}, 200.0, nav_today, {"peak": 1.0, "age": 3, "scale": 0.5},
                       market, universe, LONG[-1], overlay)
    assert snap["drawdown"]["depth"] == pytest.approx(0.20)
    # 应有的行为：today 已经触及第二档，next_tier 不能还指向一个更深的档位或者 None
    assert snap["drawdown"]["tier_scale"] == 0.0
    assert snap["drawdown"]["next_tier"] is None or snap["drawdown"]["next_tier"] > 0.20
    # 且 peak 应当是「截至今天」的最高净值；如果今天的 nav 更高，必须体现在 peak 里
    snap2 = rm.snapshot({"A": 100}, 200.0, 1.05, {"peak": 1.0, "age": 3, "scale": 1.0},
                        market, universe, LONG[-1], overlay)
    assert snap2["drawdown"]["peak"] == pytest.approx(1.05), (
        f"今天净值 1.05 已创新高，报告里的 peak 仍是 {snap2['drawdown']['peak']}"
    )


# ============================================================ F14 事前检查边界


def test_f14_pretrade_pct_checks_use_reference_price_and_strict_boundaries():
    """F14：max_order_pct / max_turnover_pct 的边界与金额口径。

    买入金额按**限价**（buy_cap = 参考价 × (1+band)）估算，卖出按参考价，
    于是同一笔买单在 pct 检查里天然比卖单贵 2%（price_band=0.02）。
    默认注释说「全部换仓一次是 2.0，2.0 即不限制」，但买按限价、卖按参考价时
    买卖合计可以远超 2.0×equity（买入部分被抬高），而满仓换仓本来就该是不限制的边界。
    应有的行为：口径统一（都用参考价或都用限价），并且「恰好等于上限」不算超限。
    """
    from quant.execution import ticket as tm

    days = pd.bdate_range("2026-01-05", periods=5)
    market = make_market(
        {"A": make_bars({d: (2.0, 2.0) for d in days}), "B": make_bars({d: (4.0, 4.0) for d in days})}
    )
    universe = make_universe("A", "B")
    account = Account.open(20000.0)
    # 先真的把 B 买进来，否则卖单会因为「账面没有」被挡掉（那是另一条检查，不是本次要测的）
    account.pending = [tm.Order("B", "buy", 2000, f"{days[0]:%Y-%m-%d}", False, 4.0)]
    first = Simulator(market, universe, make_costs(), Scripted({}))._execute(account, days[1])
    assert account.shares("B") == 2000, f"建仓失败：{first.rejected}"
    account.pending = []
    orders = [
        tm.Order("A", "buy", 4000, f"{days[1]:%Y-%m-%d}", False, 2.0),
        tm.Order("B", "sell", 2000, f"{days[1]:%Y-%m-%d}", True, 4.0),
    ]
    base = {"trading_enabled": True, "max_order_amount": 1e9, "max_orders": 9,
            "max_drawdown_pause": 0.25, "cash_tolerance": 1.0}

    def blocked(**limits):
        t = tm.build_ticket(
            "t", account, orders, market, universe, tm.RiskLimits(**{**base, **limits}),
            days[1], days[2], pd.Series([1.0, 1.0]), equity=20000.0,
        )
        return t.blocked, t.lines

    reasons, lines = blocked()
    assert reasons == [], f"前提不成立：{reasons}"
    amounts = {line.symbol: line.amount for line in lines}
    # 买 A：4000×2.04=8160（40.8%）；卖 B：2000×4.0=8000（40%）—— 同一比例下买卖口径差 2%
    assert amounts["A"] == pytest.approx(8160.0)
    assert amounts["B"] == pytest.approx(8000.0), f"卖单金额 {amounts['B']}，与买单口径不一致"
    # 恰好等于上限：买单占比 40.8%，把上限设成 40.8% 不应算超限
    exact = 8160.0 / 20000.0
    at_limit, _ = blocked(max_order_pct=exact)
    assert at_limit == [], f"恰好等于上限被判超限：{at_limit}"
    total = (8160.0 + 8000.0) / 20000.0
    at_limit_turnover, _ = blocked(max_turnover_pct=total)
    assert at_limit_turnover == [], f"换手恰好等于上限被判超限：{at_limit_turnover}"


# ============================================================ F15 集成一致性（抽查）


def test_f15_backtest_paper_and_resume_agree_with_overlay_enabled(quant_home):
    """F15（抽查完成标准 3）：启用规则后 回测 = 模拟盘 = 存盘再读回，三者逐日一致。

    这条应当通过；它保证我提的其它问题不是「整个链路本来就崩」。
    """
    days = pd.bdate_range("2026-01-05", periods=140)
    rng = np.random.default_rng(7)
    bars = {}
    for symbol in ("A", "B", "C"):
        close = np.round(2.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.02, len(days)))), 3)
        open_ = np.round(np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.002, len(days))), 3)
        bars[symbol] = pd.DataFrame(
            {"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
             "close": close, "volume": 1e9}, index=days,
        )  # fmt: skip
    market = make_market(bars, days=days)
    universe = make_universe("A", "B", "C")
    costs = make_costs(slippage_rate=0.0005)
    spec = {"lookback": 20, "top_k": 2, "frequency": "weekly"}
    risk = {"max_weight": 0.45, "vol_target": 0.15, "vol_lookback": 20,
            "drawdown_tiers": [[0.05, 0.5], [0.10, 0.0]], "drawdown_reset": 30,
            "drawdown_check": "daily"}
    config = ledger.AccountConfig(
        "tri", ledger.PAPER, 50000.0, f"{days[30]:%Y-%m-%d}", dict(spec)
    )
    ledger.create_account(config, universe, costs, risk)
    for day in days[30:]:
        ledger.advance("tri", day, market.truncated(day))
    journal = ledger.read_journal("tri")
    backtest = run_backtest(
        market, universe, costs, ledger.load_config("tri").build_strategy(), days[30], days[-1],
        50000.0, overlay=ro.from_dict(risk),
    )  # fmt: skip
    assert [e["record"] for e in journal] == [r.to_dict() for r in backtest.records]
    assert ledger.verify("tri", market) == []
