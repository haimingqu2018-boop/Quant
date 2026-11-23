"""风险度量：按当前持仓计算，只用截至当天的数据。数据不够时返回 None，不给一个靠不住的数。

口径：
- 权重 = 持仓市值 ÷ 总资产，现金和应收分红的收益记为 0。
- 收益窗口与 `quant.risk.overlay` 用同一套：窗口内缺行情的那天价格按上一收盘延续（ffill），
  当天收益自然记 0——这与账户当天的估值口径一致（没有行情的那天，账上就是按上一收盘继续估着它的）。
  复牌那天则一次性计入「上一收盘到新收盘」的完整缺口，因为净值那天确实跳了。
  用了几天、各品种缺几天都要一并交出去（评审 F2b）。
- 历史模拟 VaR/ES：把当前权重放到最近 lookback 个交易日的日收益上，得到这些天的组合日收益。
  尾部天数 k = ceil(n × (1 − 置信度))，即**不少于**要求的尾部比例；n × (1 − 置信度) < 1 时
  样本撑不起这个置信度，返回 None（评审 F12：原来用 floor 再加 1e-9 兜浮点噪声，
  既不是标准的定义，也让「够」与「不够」取决于二进制小数怎么摆）。
  VaR 是这 k 天里最轻的一天亏损，ES 是这 k 天亏损的平均，两个数都写成正数、占总资产的比例。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quant.config import Universe
from quant.market import DataView, MarketData
from quant.risk import overlay as risk_overlay

VOL_LOOKBACK = 60
VAR_LOOKBACK = 250
VAR_LEVEL = 0.95


@dataclass(frozen=True)
class TailEstimate:
    """VaR/ES 估计结果，连同样本天数和「算不出来时为什么」一起给。"""

    var: float | None
    es: float | None
    days: int = 0
    missing: dict[str, int] = field(default_factory=dict)
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.var is not None


def daily_returns(view: DataView, symbols: list[str], lookback: int) -> pd.DataFrame | None:
    """各证券最近 `lookback` 个交易日的复权日收益。窗口凑不满时返回 None。

    与风控覆盖层同一个口径：缺行情的那天记 0，不删行。矩阵的行就是交易日，正好一天一行。
    """
    got, _ = risk_overlay.return_matrix(view, symbols, lookback)
    return got


def tail_coverage(n: int, level: float) -> int | None:
    """给定样本天数和置信度，尾部该取几天。取不出来（样本太少）时返回 None。

    `round(..., 9)` 只为消掉浮点表示噪声（20 × (1 − 0.9) 在二进制里是 1.9999999999999998），
    然后把天数向上取整——宁可多算一天，也不少算。
    """
    if not 0 < level < 1 or n <= 0:
        return None
    tail = round(n * (1.0 - level), 9)
    if tail < 1:
        return None
    return math.ceil(tail)


def var_es_estimate(
    weights: dict[str, float],
    view: DataView,
    lookback: int = VAR_LOOKBACK,
    level: float = VAR_LEVEL,
) -> TailEstimate:
    symbols = sorted(s for s, w in weights.items() if w > 0)
    if not symbols:
        return TailEstimate(0.0, 0.0)
    got, info = risk_overlay.return_matrix(view, symbols, lookback)
    if got is None:
        return TailEstimate(None, None, info["days"], info["missing"], info["reason"])
    k = tail_coverage(len(got), level)
    if k is None:
        return TailEstimate(
            None,
            None,
            len(got),
            {s: n for s, n in info["missing"].items() if n},
            f"只有 {len(got)} 个交易日，{level:.0%} 置信度至少需要 "
            f"{math.ceil(1 / (1 - level))} 个尾部样本",
        )
    pnl = got.to_numpy() @ np.array([float(weights[s]) for s in got.columns])
    losses = np.sort(-pnl)[::-1]  # 亏损从大到小
    return TailEstimate(
        float(max(losses[k - 1], 0.0)),
        float(max(losses[:k].mean(), 0.0)),
        len(got),
        {s: n for s, n in info["missing"].items() if n},
        "",
    )


def historical_var_es(
    weights: dict[str, float],
    view: DataView,
    lookback: int = VAR_LOOKBACK,
    level: float = VAR_LEVEL,
) -> tuple[float | None, float | None]:
    """只要数值、不要口径的薄封装：算不出来时返回 (None, None)，原因问 `var_es_estimate`。"""
    got = var_es_estimate(weights, view, lookback, level)
    return (got.var, got.es)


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


def drawdown_view(state: dict | None, nav: float, overlay: risk_overlay.Overlay) -> dict | None:
    """当前回撤状态的可读快照。档位归属、离下一档多远，都由 `overlay.drawdown_tier` 一处算出。

    `peak` 取「记录的最高点」与「今天净值」里更高的一个：净值刷新高点时回撤当场就该归零，
    不能等到下一次 `update_drawdown`（评审 F13）。残缺的状态在这里直接报错，不猜。

    `tier_scale` 是这一档要求的仓位系数，`applied_scale` 是上一次定仓实际用的系数。
    两者不一致时写一句为什么——非信号日只减不加，所以放宽档位不会当天恢复仓位。
    """
    if not overlay.uses_drawdown or not state:
        return None
    record = risk_overlay.read_state(state, where="风险快照里的 risk_state")
    peak = max(record.peak, nav)
    tier = risk_overlay.drawdown_tier(nav, peak, overlay)
    out = {
        "depth": tier.depth,
        "peak": peak,
        "age": record.age if peak == record.peak else 0,
        "tier_scale": tier.scale,
        "applied_scale": record.scale,
        "next_tier": tier.next_threshold,
        "to_next_tier": tier.to_next,
    }
    if peak != record.peak:
        out["note"] = (
            f"今天的净值 {nav:.4f} 高于记录里的最高点 {record.peak:.4f}，"
            "按今天的净值起算（收盘后的状态更新会把最高点改掉）"
        )
    if tier.scale != record.scale:
        out["gap"] = (
            f"这一档要求的仓位是 {tier.scale:.0%}，上次定仓用的是 {record.scale:.0%}。"
            + (
                "要求的更轻，非信号日不加仓，等下一个信号日再调。"
                if tier.scale > record.scale
                else "要求的更重，减仓在下一个信号日执行；"
                "开了每天检查（drawdown_check=daily）的话当天档位一恶化就减。"
            )  # fmt: skip
        )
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
    """某一天收盘后的风险快照。每一项算不出来时为 None，并尽量在 `*_note` 里说明为什么。"""
    view = market.view(day)
    weights = holdings_weights(positions, market, day, equity)
    held = sorted(weights)
    vol = (
        risk_overlay.volatility_estimate(weights, view, VOL_LOOKBACK)
        if held
        else risk_overlay.VolEstimate(0.0, 0)
    )
    tail = var_es_estimate(weights, view)
    out = {
        "date": f"{day:%Y-%m-%d}",
        "weights": weights,
        "concentration": concentration(weights, universe),
        "volatility": vol.sigma,
        "volatility_note": vol.reason or vol.note,
        "volatility_sample": {"days": vol.days, "missing": vol.missing, "lookback": VOL_LOOKBACK},
        "var": tail.var,
        "es": tail.es,
        "var_amount": tail.var * equity if tail.var is not None else None,
        "es_amount": tail.es * equity if tail.es is not None else None,
        "var_note": tail.reason,
        "var_sample": {"days": tail.days, "missing": tail.missing, "lookback": VAR_LOOKBACK},
        "correlation": correlation(view, held),
        "drawdown": drawdown_view(risk_state, nav, overlay),
        "rules": overlay.describe(),
    }
    return out
