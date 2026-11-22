"""查过、没有发现问题的地方留下的检查（应当通过）。行情带停牌、晚上市、并列、分红和折算。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from conftest import make_bars, make_costs, make_market, make_universe
from test_r2_equivalence import SYMBOLS, random_market

from quant.backtest.account import Account
from quant.backtest.runner import run_backtest
from quant.backtest.simulator import Simulator
from quant.paper import ledger
from quant.strategy import etf_rotation as strategies
from quant.strategy.etf_rotation import FixedWeights


def random_spec(rng) -> dict:
    top_k = int(rng.choice([1, 2, 3]))
    spec = {
        "lookback": [int(rng.choice([5, 20])), 40]
        if rng.random() < 0.5
        else int(rng.choice([5, 20, 40])),
        "top_k": top_k,
        "frequency": "daily",
        "weighting": str(rng.choice(["equal", "inverse_vol"])),
        "vol_lookback": int(rng.choice([5, 20])),
        "min_momentum": float(rng.choice([0.0, -0.05])),
    }
    if rng.random() < 0.5:
        spec["trend_ma"] = int(rng.choice([5, 30]))
    if rng.random() < 0.6:
        spec["fallback"] = str(rng.choice(SYMBOLS))
    if rng.random() < 0.4:
        spec["hold_rank"] = top_k + 1
    return spec


def test_weights_are_sane_for_random_parameters_holdings_and_halts():
    """权重为正、合计不超过 1、不给当天没有行情的证券、停牌的持仓占名额、同样的输入给同样的输出。"""
    checked = with_frozen = with_fallback = 0
    for seed in range(40):
        market, days = random_market(seed)
        rng = np.random.default_rng(500 + seed)
        for _ in range(4):
            spec = random_spec(rng)
            strategy = strategies.build(list(SYMBOLS), spec)
            for position in rng.integers(45, len(days), 8):
                view = market.view(days[int(position)])
                held = sorted(rng.choice(SYMBOLS, int(rng.integers(0, 4)), replace=False).tolist())
                weights = strategy.target_weights(view, held)
                assert weights == strategy.target_weights(view, held)
                close = view.close(list(SYMBOLS))
                frozen = [s for s in held if pd.isna(close[s])]
                assert all(w > 0 for w in weights.values()), (spec, weights)
                assert sum(weights.values()) <= 1 + 1e-9
                assert all(pd.notna(close[s]) for s in weights)
                assert not set(frozen) & set(weights)
                fallback = spec.get("fallback")
                ranked = [s for s in weights if s != fallback]
                assert len(ranked) + len(frozen) <= max(spec["top_k"], len(frozen))
                # 名额之内的那部分合计不超过（top_k − 停牌只数）/ top_k
                assert (
                    sum(weights.values())
                    <= max(0, spec["top_k"] - len(frozen)) / spec["top_k"] + 1e-9
                )
                Simulator._check_weights(weights)
                checked += 1
                with_frozen += bool(frozen)
                with_fallback += fallback in weights
    assert checked >= 1200 and with_frozen >= 30 and with_fallback >= 100


SPECS = [
    {
        "lookback": [10, 40],
        "top_k": 3,
        "frequency": "weekly:3",
        "weighting": "inverse_vol",
        "vol_lookback": 10,
    },
    {"lookback": 20, "top_k": 2, "frequency": "biweekly", "trend_ma": 30, "fallback": "A"},
    {
        "lookback": 20,
        "top_k": 3,
        "frequency": "every:7",
        "weighting": "inverse_vol",
        "fallback": "B",
        "hold_rank": 4,
    },
    {"lookback": [5, 20], "top_k": 2, "frequency": "monthly:2", "trend_ma": 10},
    {"type": "fixed", "weights": {"A": 1 / 3, "B": 1 / 3, "D": 0.3}, "frequency": "weekly:1"},
    {"lookback": 10, "top_k": 3, "frequency": "quarterly", "fallback": "C"},
]


@pytest.mark.parametrize("spec", SPECS, ids=[str(i) for i in range(len(SPECS))])
def test_truncated_and_full_data_agree_and_accounts_replay_with_dividends_and_halts(
    quant_home, spec
):
    universe, costs = make_universe(*SYMBOLS), make_costs(slippage_rate=0.0005)
    for seed in (2, 17):
        market, days = random_market(seed)

        def run(data, end, days=days):
            strategy = strategies.build(universe.symbols, spec)
            return [
                r.to_dict()
                for r in run_backtest(data, universe, costs, strategy, days[45], end).records
            ]

        full = run(market, days[-1])
        for cut in (70, 101, 125):
            partial = run(market.truncated(days[cut]), days[cut])
            assert partial == full[: len(partial)]
        name = f"acct{seed}"
        config = ledger.AccountConfig(
            name, ledger.PAPER, 80000.0, f"{days[45]:%Y-%m-%d}", dict(spec)
        )
        ledger.create_account(config, universe, costs)
        ledger.advance(name, days[-1], market)
        assert ledger.verify(name, market) == []
        assert any(e["record"]["signal"] for e in ledger.read_journal(name))


def test_fixed_leaves_a_halted_holding_alone_and_sells_what_is_no_longer_weighted(quant_home):
    days = pd.bdate_range("2026-01-05", periods=10)
    bars = {
        "A": make_bars({d: (2.0, 2.0) for d in days}),
        "B": make_bars({d: (4.0, 4.0) for d in days if d != days[5]}),  # 第 6 天没有行情
        "C": make_bars({d: (1.0, 1.0) for d in days}),
    }
    market = make_market(bars, days=days)
    universe, costs = make_universe("A", "B", "C"), make_costs()
    account = Account.open(100000.0)
    first = Simulator(
        market, universe, costs, FixedWeights(["A", "B", "C"], {"A": 0.5, "B": 0.3}, "daily")
    )
    records = [first.step(account, day) for day in days[:7]]
    assert records[1].positions == {
        "A": 24700,
        "B": 7400,
    }  # 99000 × 0.5 / 2、99000 × 0.3 / 4，按 100 份取整
    assert records[1].cash > 0.19 * records[1].equity  # 没分配的 20% 留现金
    gap = records[5]
    assert gap.signal == {"A": 0.5} and gap.orders == [] and gap.stale == ["B"]
    assert records[6].positions == records[4].positions and not records[6].fills  # B 原样留着
    second = Simulator(
        market, universe, costs, FixedWeights(["A", "B", "C"], {"A": 0.5, "C": 0.2}, "daily")
    )
    out = [second.step(account, day) for day in days[7:]]
    assert (
        "B" not in out[1].positions and out[1].positions["C"] == 19700
    )  # 不在 weights 里的持仓被清掉


def test_reports_build_for_fixed_and_multi_period_accounts(quant_home):
    from quant.ops import report

    market, days = random_market(4)
    universe, costs = make_universe(*SYMBOLS), make_costs()
    cases = {
        "fixed": ({"type": "fixed", "weights": {"A": 0.5, "B": 0.4}, "frequency": "weekly"}, "目标权重"),
        "multi": ({"lookback": [5, 20], "top_k": 2, "weighting": "inverse_vol", "fallback": "C"},
                  "多个回看期取平均"),
    }  # fmt: skip
    for name, (spec, expected) in cases.items():
        config = ledger.AccountConfig(name, ledger.PAPER, 50000.0, f"{days[45]:%Y-%m-%d}", spec)
        ledger.create_account(config, universe, costs)
        ledger.advance(name, days[80], market)
        target = report.build_report(
            name, market, problems=[], mismatches=[], ticket=None, names={}
        )
        html = target.read_text(encoding="utf-8")
        assert expected in html and config.build_strategy().summary() in html
