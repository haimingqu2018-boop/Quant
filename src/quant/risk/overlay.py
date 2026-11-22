"""风险覆盖层：策略给出目标权重之后、换算成委托之前，按账户配置里的规则改写权重。

每条规则都只会减仓，减下来的部分留作现金。顺序固定：单只上限 → 资产类别上限 → 波动率目标 → 回撤降仓。
规则的文字说明见 docs/撮合规则.md 的「风险覆盖层」一节。

这里的函数都没有副作用：输入权重、数据视图和回撤状态，输出新的权重和逐条的说明。
回撤状态（最高净值、距离上次刷新的交易日数、上一次生效的仓位系数）由调用方保存在账户里。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np

from quant.config import Universe
from quant.market import DataView

TRADING_DAYS_PER_YEAR = 244
CHECKS = ("signal", "daily")


@dataclass(frozen=True)
class Overlay:
    max_weight: float = 1.0  # 单只上限；1.0 即不限制
    class_cap: float = 1.0  # 同一资产类别合计上限；1.0 即不限制
    vol_target: float = 0.0  # 年化波动目标；0 即不启用
    vol_lookback: int = 60
    drawdown_tiers: tuple[tuple[float, float], ...] = ()  # (回撤, 仓位系数)，按回撤从小到大
    drawdown_reset: int = 120  # 最高点超过这么多个交易日没被刷新，就从当前净值重新算
    drawdown_check: str = "signal"  # signal：只在信号日生效；daily：非信号日档位恶化时当天减仓

    def __post_init__(self) -> None:
        def ratio(value: object, name: str, low: float = 0.0, high: float = 1.0) -> None:
            ok = isinstance(value, int | float) and not isinstance(value, bool)
            if not ok or not low <= value <= high or not math.isfinite(value):
                raise ValueError(f"risk.{name} 应是 {low} 到 {high} 之间的数，实际为 {value!r}")

        ratio(self.max_weight, "max_weight")
        ratio(self.class_cap, "class_cap")
        ratio(self.vol_target, "vol_target", 0.0, 2.0)
        if self.max_weight <= 0 or self.class_cap <= 0:
            raise ValueError("risk.max_weight 和 risk.class_cap 必须大于 0")
        for name in ("vol_lookback", "drawdown_reset"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 2:
                raise ValueError(f"risk.{name} 应是不小于 2 的整数，实际为 {value!r}")
        if self.drawdown_check not in CHECKS:
            raise ValueError(f"risk.drawdown_check 只能是 {CHECKS}")
        tiers = []
        for item in self.drawdown_tiers:
            if not isinstance(item, list | tuple) or len(item) != 2:
                raise ValueError("risk.drawdown_tiers 写成 [[0.10, 0.5], [0.15, 0.0]] 这种形式")
            ratio(item[0], "drawdown_tiers 的回撤")
            ratio(item[1], "drawdown_tiers 的仓位系数")
            if item[0] <= 0:
                raise ValueError("risk.drawdown_tiers 的回撤必须大于 0")
            tiers.append((float(item[0]), float(item[1])))
        if tiers != sorted(tiers) or len({t[0] for t in tiers}) != len(tiers):
            raise ValueError("risk.drawdown_tiers 要按回撤从小到大排列，不能重复")
        if any(a[1] < b[1] for a, b in zip(tiers, tiers[1:], strict=False)):
            raise ValueError("risk.drawdown_tiers 的仓位系数应当随回撤加深而不增")
        object.__setattr__(self, "drawdown_tiers", tuple(tiers))

    @property
    def uses_drawdown(self) -> bool:
        return bool(self.drawdown_tiers)

    @property
    def active(self) -> bool:
        return (
            self.max_weight < 1 or self.class_cap < 1 or self.vol_target > 0 or self.uses_drawdown
        )

    def to_dict(self) -> dict:
        data = asdict(self)
        data["drawdown_tiers"] = [list(t) for t in self.drawdown_tiers]
        return data

    def describe(self) -> list[str]:
        """启用了哪些规则，写成给人看的句子。"""
        lines = []
        if self.max_weight < 1:
            lines.append(f"单只不超过 {self.max_weight:.0%}")
        if self.class_cap < 1:
            lines.append(f"同一资产类别合计不超过 {self.class_cap:.0%}")
        if self.vol_target > 0:
            lines.append(
                f"组合年化波动目标 {self.vol_target:.0%}（按最近 {self.vol_lookback} 个交易日估计）"
            )
        if self.uses_drawdown:
            tiers = "，".join(f"回撤 {d:.0%} 时仓位降到 {s:.0%}" for d, s in self.drawdown_tiers)
            when = "信号日检查" if self.drawdown_check == "signal" else "每天检查"
            lines.append(
                f"{tiers}（{when}；最高点 {self.drawdown_reset} 个交易日没刷新就重新起算）"
            )
        return lines


def from_dict(data: dict | None) -> Overlay:
    """账户配置里的 risk 段。空的就是全部不启用；有不认识的键时报错。"""
    data = dict(data or {})
    unknown = sorted(set(data) - set(Overlay.__dataclass_fields__))
    if unknown:
        raise ValueError(
            f"risk 里有不认识的项：{unknown}。可用的：{list(Overlay.__dataclass_fields__)}"
        )
    if "drawdown_tiers" in data:
        tiers = data["drawdown_tiers"]
        if not isinstance(tiers, list | tuple):
            raise ValueError("risk.drawdown_tiers 写成 [[0.10, 0.5], [0.15, 0.0]] 这种形式")
        data["drawdown_tiers"] = tuple(
            tuple(t) if isinstance(t, list | tuple) else t for t in tiers
        )
    return Overlay(**data)


# ---------------------------------------------------------------- 回撤状态


@dataclass
class DrawdownState:
    peak: float  # 起算点以来的最高净值
    age: int = 0  # 最高点之后过了几个交易日
    scale: float = 1.0  # 上一次定仓位时用的系数

    def to_dict(self) -> dict:
        return {"peak": self.peak, "age": self.age, "scale": self.scale}


def update_drawdown(state: dict | None, nav: float, overlay: Overlay) -> DrawdownState:
    """用当天收盘的净值更新回撤状态。state 为空（刚启用规则）时从当天的净值开始算。"""
    if not state:
        return DrawdownState(peak=nav)
    current = DrawdownState(float(state["peak"]), int(state["age"]), float(state["scale"]))
    if nav >= current.peak:
        current.peak, current.age = nav, 0
    else:
        current.age += 1
        if current.age > overlay.drawdown_reset:
            current.peak, current.age = nav, 0
    return current


def drawdown_scale(state: DrawdownState, nav: float, overlay: Overlay) -> tuple[float, float]:
    """返回（当前回撤，对应档位的仓位系数）。没有触及任何一档时系数为 1。"""
    drawdown = max(0.0, 1.0 - nav / state.peak) if state.peak > 0 else 0.0
    scale = 1.0
    for threshold, factor in overlay.drawdown_tiers:
        if drawdown >= threshold - 1e-12:
            scale = factor
    return drawdown, scale


# ---------------------------------------------------------------- 改写权重


def portfolio_volatility(weights: dict[str, float], view: DataView, lookback: int) -> float | None:
    """按给定权重和最近 lookback 个交易日的复权日收益估计组合的年化波动。数据不足时返回 None。

    只用各证券都有行情的那些交易日；权重之外的部分视为现金（收益为 0）。
    """
    symbols = sorted(s for s, w in weights.items() if w > 0)
    if not symbols:
        return 0.0
    prices = view.adjusted_close(symbols)
    returns = prices.pct_change(fill_method=None).dropna(how="any").tail(lookback)
    if len(returns) < lookback:
        return None
    vector = np.array([weights[s] for s in symbols])
    daily = returns.to_numpy() @ vector
    return float(np.std(daily, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))


def apply(
    weights: dict[str, float],
    view: DataView,
    universe: Universe,
    overlay: Overlay,
    drawdown: tuple[float, float] | None = None,
) -> tuple[dict[str, float], list[dict]]:
    """按顺序套用各条规则。drawdown 是（当前回撤，仓位系数），没有启用回撤规则时为 None。

    返回（新的权重，说明）。说明里每一项是一条实际改动了权重的规则。
    """
    out = {s: float(w) for s, w in weights.items() if w > 0}
    steps: list[dict] = []
    if overlay.max_weight < 1:
        capped = {s: w for s, w in out.items() if w > overlay.max_weight + 1e-12}
        for symbol in capped:
            out[symbol] = overlay.max_weight
        if capped:
            steps.append({"rule": "max_weight", "limit": overlay.max_weight,
                          "symbols": {s: round(w, 6) for s, w in sorted(capped.items())}})  # fmt: skip
    if overlay.class_cap < 1:
        by_class: dict[str, float] = {}
        for symbol, weight in out.items():
            name = universe.instruments[symbol].asset_class
            by_class[name] = by_class.get(name, 0.0) + weight
        over = {
            name: total for name, total in by_class.items() if total > overlay.class_cap + 1e-12
        }
        for symbol in out:
            name = universe.instruments[symbol].asset_class
            if name in over:
                out[symbol] *= overlay.class_cap / over[name]
        if over:
            steps.append({"rule": "class_cap", "limit": overlay.class_cap,
                          "classes": {n: round(t, 6) for n, t in sorted(over.items())}})  # fmt: skip
    if overlay.vol_target > 0 and out:
        estimate = portfolio_volatility(out, view, overlay.vol_lookback)
        if estimate is None:
            steps.append({"rule": "vol_target", "scale": 1.0,
                          "note": f"历史不足 {overlay.vol_lookback} 个交易日，没有缩放"})  # fmt: skip
        elif estimate > overlay.vol_target + 1e-12:
            scale = overlay.vol_target / estimate
            out = {s: w * scale for s, w in out.items()}
            steps.append({"rule": "vol_target", "scale": round(scale, 6),
                          "estimated": round(estimate, 6), "target": overlay.vol_target})  # fmt: skip
    if drawdown is not None and drawdown[1] < 1:
        out = {s: w * drawdown[1] for s, w in out.items()}
        steps.append({"rule": "drawdown", "scale": drawdown[1], "drawdown": round(drawdown[0], 6)})
    return {s: w for s, w in out.items() if w > 1e-12}, steps


@dataclass
class RiskNote:
    """记进每日记录的 risk 项。"""

    raw: dict[str, float]
    steps: list[dict] = field(default_factory=list)
    trigger: str = "signal"  # signal：信号日；drawdown：非信号日因为回撤档位恶化而减仓

    def to_dict(self) -> dict:
        return {
            "raw": {s: round(w, 6) for s, w in sorted(self.raw.items()) if w > 0},
            "steps": self.steps,
            "trigger": self.trigger,
        }
