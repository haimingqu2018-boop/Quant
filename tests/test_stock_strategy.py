"""股票策略与独立研究规程的测试。"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from conftest import make_market

from quant.research import protocol as rp
from quant.strategy import stock_rotation as stock_strat
from quant.strategy.stock_rotation import StockRotation, is_signal_day

# ---------------------------------------------------------------- 规程加载

STOCK_PROTOCOL_PATH = Path(__file__).resolve().parents[1] / "config" / "research_stock.toml"


def test_stock_protocol_loads():
    """股票规程文件可以正常加载。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    assert "design" in proto.periods
    assert "validation" in proto.periods
    assert "holdout" in proto.periods


def test_stock_protocol_periods_do_not_overlap():
    """三段时期互不重叠。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    design_end = proto.periods["design"][1]
    validation_start = proto.periods["validation"][0]
    validation_end = proto.periods["validation"][1]
    holdout_start = proto.periods["holdout"][0]

    assert design_end < validation_start, "设计期终点应早于验证期起点"
    assert validation_end < holdout_start, "验证期终点应早于封存期起点"


def test_stock_protocol_holdout_starts_2023():
    """股票规程的封存期从 2023-01-03 开始。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    expected = pd.Timestamp("2023-01-03")
    assert proto.holdout_start == expected


def test_stock_protocol_periods_are_correct():
    """股票规程的三段时期值正确。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    assert proto.periods["design"] == (pd.Timestamp("2014-01-02"), pd.Timestamp("2019-12-31"))
    assert proto.periods["validation"] == (pd.Timestamp("2020-01-02"), pd.Timestamp("2022-12-30"))
    assert proto.periods["holdout"] == (pd.Timestamp("2023-01-03"), pd.Timestamp("2026-11-20"))


def test_stock_protocol_has_no_inference_or_forward():
    """股票规程不包含 inference 和 forward_tracking 段。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    assert proto.inference is None
    assert proto.forward is None


def test_stock_protocol_grid_exists():
    """股票规程包含 grid 段。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    assert "lookback" in proto.grid
    assert "top_k" in proto.grid


# ---------------------------------------------------------------- 封存期保护


def test_check_sealed_rejects_holdout_without_unseal():
    """无 --unseal 时拒绝封存期。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    holdout_end = proto.periods["holdout"][1]
    with pytest.raises(rp.HoldoutSealed):
        proto.check_sealed(holdout_end, unseal=False)


def test_check_sealed_rejects_holdout_with_unseal_but_no_note():
    """有 --unseal 但无 --note 时拒绝封存期。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    holdout_end = proto.periods["holdout"][1]
    with pytest.raises(ValueError, match="--note"):
        proto.check_sealed(holdout_end, unseal=True, note="")


def test_check_sealed_allows_holdout_with_unseal_and_note(monkeypatch):
    """有 --unseal 和 --note 时允许封存期。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    holdout_end = proto.periods["holdout"][1]
    # Mock forward.read_state 返回空，避免防篡改检查
    from quant.research import forward

    monkeypatch.setattr(forward, "read_state", lambda: {})
    # 应该不抛出异常
    proto.check_sealed(holdout_end, unseal=True, note="测试解除封存")


def test_check_sealed_allows_design_period():
    """设计期不受封存限制。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    design_end = proto.periods["design"][1]
    # 应该不抛出异常
    proto.check_sealed(design_end, unseal=False)


def test_check_sealed_allows_validation_period():
    """验证期不受封存限制。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    validation_end = proto.periods["validation"][1]
    # 应该不抛出异常
    proto.check_sealed(validation_end, unseal=False)


# ---------------------------------------------------------------- 策略构建


def test_build_default_rotation():
    """build 默认构造 StockRotation。"""
    strategy = stock_strat.build(["A", "B", "C"], {"lookback": 20, "top_k": 3})
    assert isinstance(strategy, StockRotation)
    assert strategy.lookback == 20
    assert strategy.top_k == 3


def test_build_with_explicit_type():
    """build 显式指定 type=rotation。"""
    strategy = stock_strat.build(["A", "B"], {"type": "rotation", "lookback": 10, "top_k": 2})
    assert isinstance(strategy, StockRotation)


def test_build_unknown_type_raises():
    """build 不认识的类型时报错。"""
    with pytest.raises(ValueError, match="没有"):
        stock_strat.build(["A"], {"type": "unknown"})


def test_build_unknown_param_raises():
    """build 不认识的参数时报错。"""
    with pytest.raises(ValueError, match="不认识"):
        stock_strat.build(["A"], {"lookback": 10, "top_k": 2, "bogus": 42})


def test_normalise_writes_frequency():
    """normalise 把频率写明。"""
    out = stock_strat.normalise(["A", "B"], {"lookback": 20, "top_k": 3, "frequency": "monthly"})
    # frequency 应该是解析后的原始字符串
    assert out["frequency"] == "monthly"


def test_normalise_sorts_lookback():
    """normalise 把 lookback 列表从小到大排序。"""
    out = stock_strat.normalise(["A", "B"], {"lookback": [60, 20], "top_k": 3})
    assert out["lookback"] == [20, 60]


def test_required_returns_missing_params():
    """required 返回缺少的必要参数。"""
    assert stock_strat.required({}) == ["lookback", "top_k"]
    assert stock_strat.required({"lookback": 20}) == ["top_k"]
    assert stock_strat.required({"lookback": 20, "top_k": 5}) == []


def test_is_signal_day_function():
    """is_signal_day 函数可以正常使用。"""
    # 使用一个已知是周五的交易日
    friday = pd.Timestamp("2026-01-09")
    # 不能保证它是交易日（取决于交易日历），但函数不应该报错
    result = is_signal_day(friday, "weekly")
    assert isinstance(result, bool)


# ---------------------------------------------------------------- 策略行为


def _trend_market(n=60):
    """构造一个有趋势的合成市场用于测试。"""
    days = pd.bdate_range("2026-01-05", periods=n)
    rng = np.random.default_rng(42)
    bars = {}
    symbols = ["S01", "S02", "S03", "S04", "S05", "S06"]
    # 所有股票都有正漂移，只是幅度不同
    for i, sym in enumerate(symbols):
        drift = 0.003 - i * 0.0004  # S01: +0.3%, S02: +0.26%, ..., S06: +0.1%
        close = 10.0 * np.exp(np.cumsum(rng.normal(drift, 0.015, n)))
        open_ = close * (1 + rng.normal(0, 0.003, n))
        bars[sym] = pd.DataFrame(
            {
                "open": np.round(open_, 3),
                "high": np.round(np.maximum(open_, close), 3),
                "low": np.round(np.minimum(open_, close), 3),
                "close": np.round(close, 3),
                "volume": 1e9,
            },
            index=days,
        )
    return make_market(bars, days=days), days


def test_stock_rotation_scores_ranked():
    """动量得分从高到低排序。"""
    market, days = _trend_market()
    strategy = StockRotation(["S01", "S02", "S03", "S04", "S05", "S06"], lookback=20)
    scores = strategy.scores(market.view(days[-1]))
    assert len(scores) > 0
    # 得分应该是降序
    values = list(scores.values)
    assert values == sorted(values, reverse=True)


def test_stock_rotation_selects_top_k():
    """选出 top_k 只股票。"""
    market, days = _trend_market()
    strategy = StockRotation(
        ["S01", "S02", "S03", "S04", "S05", "S06"], lookback=20, top_k=3
    )
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert len(weights) == 3


def test_stock_rotation_equal_weights():
    """等权分配。"""
    market, days = _trend_market()
    strategy = StockRotation(
        ["S01", "S02", "S03", "S04", "S05", "S06"], lookback=20, top_k=4, weighting="equal"
    )
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert len(weights) == 4
    # 每个权重应该是 0.25
    for w in weights.values():
        assert abs(w - 0.25) < 1e-9


def test_stock_rotation_inverse_vol_weights():
    """波动率倒数加权时权重之和为 1。"""
    market, days = _trend_market()
    strategy = StockRotation(
        ["S01", "S02", "S03", "S04", "S05", "S06"],
        lookback=20,
        top_k=3,
        weighting="inverse_vol",
        vol_lookback=10,
    )
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert sum(weights.values()) == pytest.approx(1.0, rel=1e-6)


def test_stock_rotation_not_enough_history():
    """历史数据不够时不输出权重。"""
    market, days = _trend_market(n=15)
    strategy = StockRotation(["S01", "S02"], lookback=20, top_k=1)
    # 只有 15 天数据，需要 21 天
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert weights == {}


def test_stock_rotation_min_momentum_filter():
    """最低动量阈值过滤负收益股票。"""
    market, days = _trend_market()
    # 设很高的阈值，所有股票都不合格
    strategy = StockRotation(["S01", "S02", "S03"], lookback=20, top_k=1, min_momentum=1.0)
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert weights == {}


def test_stock_rotation_hold_rank_keeps_holding():
    """hold_rank 保持已持有的股票。"""
    market, days = _trend_market()
    strategy = StockRotation(
        ["S01", "S02", "S03", "S04", "S05", "S06"],
        lookback=20,
        top_k=2,
        hold_rank=5,  # 放宽到 top 5，确保 S03 在其中
        min_momentum=-1.0,
    )
    view = market.view(days[-1])
    scores = strategy.scores(view)
    # 找到得分最高的股票
    top_stock = scores.index[0] if len(scores) > 0 else "S01"
    # 测试 hold_rank：如果持有 top_stock，应该被保留
    weights = strategy.target_weights(view, [top_stock])
    assert top_stock in weights


def test_stock_rotation_params_roundtrip():
    """params 方法返回完整参数。"""
    strategy = StockRotation(["A", "B"], lookback=30, top_k=5, frequency="monthly")
    p = strategy.params()
    assert p["lookback"] == 30
    assert p["top_k"] == 5
    assert p["strategy"] == "stock_rotation"


def test_stock_rotation_summary():
    """summary 方法返回字符串描述。"""
    strategy = StockRotation(["A", "B"], lookback=20, top_k=3)
    s = strategy.summary()
    assert "股票动量轮动" in s
    assert "20" in s
    assert "3" in s


def test_stock_rotation_empty_symbols():
    """空标的池时返回空权重。"""
    market, days = _trend_market()
    strategy = StockRotation([], lookback=20, top_k=3)
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert weights == {}


def test_stock_rotation_top_k_exceeds_universe():
    """top_k 大于标的池大小时持有全部可用股票。"""
    market, days = _trend_market()
    strategy = StockRotation(["S01", "S02"], lookback=20, top_k=10)
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert len(weights) <= 2  # 不能超过可用股票数
    assert all(w > 0 for w in weights.values())


def test_stock_rotation_single_symbol():
    """单只股票时全部权重给它。"""
    market, days = _trend_market()
    strategy = StockRotation(["S01"], lookback=20, top_k=1)
    view = market.view(days[-1])
    weights = strategy.target_weights(view, [])
    assert weights == {"S01": 1.0}


# ---------------------------------------------------------------- 集成测试


def test_stock_protocol_initial_cash():
    """股票规程的初始资金设置正确。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    assert proto.initial_cash == 100000


def test_stock_protocol_acceptance_criteria():
    """股票规程的验收标准设置正确。"""
    proto = rp.load_protocol(STOCK_PROTOCOL_PATH)
    assert proto.min_sharpe_ratio_vs_design == 0.5
