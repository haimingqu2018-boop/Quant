"""风险度量：按当前持仓计算，只用截至当天的数据。数据不够时返回 None，不给一个靠不住的数。

口径：
- 权重 = 持仓市值 ÷ 总资产，现金和应收分红的收益记为 0。
- 历史模拟 VaR/ES：把当前权重放到最近 lookback 个交易日的日收益上，得到这些天的组合日收益。
  取最差的 k = max(1, floor(n × (1 − 置信度))) 天：VaR 是其中最轻的那一天的亏损，ES 是这 k 天亏损的平均。
  两个数都写成正数、占总资产的比例。
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from quant.config import Universe
from quant.market import DataView, MarketData
from quant.risk import overlay as risk_overlay

VOL_LOOKBACK = 60
VAR_LOOKBACK = 250
VAR_LEVEL = 0.95


def daily_returns(view: DataView, symbols: list[str], lookback: int) -> pd.DataFrame | None:
    """各证券最近 lookback 个交易日的复权日收益，只取它们都有行情的日子。不足时返回 None。"""
    if not symbols:
        return None
    prices = view.adjusted_close(sorted(symbols))
    returns = prices.pct_change(fill_method=None).dropna(how="any").tail(lookback)
    return returns if len(returns) >= lookback else None


def historical_var_es(
    weights: dict[str, float],
    view: DataView,
    lookback: int = VAR_LOOKBACK,
    level: float = VAR_LEVEL,
) -> tuple[float, float] | None:
    symbols = sorted(s for s, w in weights.items() if w > 0)
    if not symbols:
        return 0.0, 0.0
    returns = daily_returns(view, symbols, lookback)
    if returns is None:
        return None
    pnl = returns.to_numpy() @ np.array([weights[s] for s in symbols])
    losses = np.sort(-pnl)[::-1]  # 亏损从大到小
    k = max(1, math.floor(len(losses) * (1 - level) + 1e-9))
    return float(max(losses[k - 1], 0.0)), float(max(losses[:k].mean(), 0.0))


def correlation(
    view: DataView, symbols: list[str], lookback: int = VOL_LOOKBACK
) -> pd.DataFrame | None:
    if len(symbols) < 2:
        return None
    returns = daily_returns(view, symbols, lookback)
    return returns.corr() if returns is not None else None


def concentration(weights: dict[str, float], universe: Universe) -> dict:
    by_class: dict[str, float] = {}
    for symbol, weight in weights.items():
        name = universe.instruments[symbol].asset_class
        by_class[name] = by_class.get(name, 0.0) + weight
    invested = sum(weights.values())
    return {
        "max_weight": max(weights.values(), default=0.0),
        "max_symbol": max(weights, key=weights.get) if weights else None,
        "by_class": dict(sorted(by_class.items(), key=lambda item: -item[1])),
        "invested": invested,
        "cash": 1.0 - invested,
    }


def holdings_weights(
    positions: dict[str, int], market: MarketData, day: pd.Timestamp, equity: float
) -> dict:
    """持仓市值占总资产的比例。当天没有行情的用最近一个收盘价。"""
    out = {}
    for symbol, shares in positions.items():
        price = market.last_close(symbol, day)
        if price is not None and equity > 0:
            out[symbol] = shares * price / equity
    return out


def snapshot(
    positions: dict[str, int],
    equity: float,
    nav: float,
    risk_state: dict | None,
    market: MarketData,
    universe: Universe,
    day: pd.Timestamp,
    overlay: risk_overlay.Overlay,
) -> dict:
    """某一天收盘后的风险快照。每一项算不出来时为 None。"""
    view = market.view(day)
    weights = holdings_weights(positions, market, day, equity)
    held = sorted(weights)
    var = historical_var_es(weights, view)
    corr = correlation(view, held)
    out = {
        "date": f"{day:%Y-%m-%d}",
        "weights": weights,
        "concentration": concentration(weights, universe),
        "volatility": risk_overlay.portfolio_volatility(weights, view, VOL_LOOKBACK)
        if held
        else 0.0,
        "var": var[0] if var else None,
        "es": var[1] if var else None,
        "var_amount": var[0] * equity if var else None,
        "es_amount": var[1] * equity if var else None,
        "correlation": corr,
        "drawdown": None,
        "rules": overlay.describe(),
    }
    if overlay.uses_drawdown and risk_state:
        state = risk_overlay.DrawdownState(
            float(risk_state["peak"]), int(risk_state["age"]), float(risk_state["scale"])
        )
        depth, scale = risk_overlay.drawdown_scale(state, nav, overlay)
        nearest = next((t for t, _ in overlay.drawdown_tiers if t > depth + 1e-12), None)
        out["drawdown"] = {
            "depth": depth,
            "peak": state.peak,
            "age": state.age,
            "tier_scale": scale,
            "applied_scale": state.scale,
            "next_tier": nearest,
            "to_next_tier": nearest - depth if nearest is not None else None,
        }
    return out
