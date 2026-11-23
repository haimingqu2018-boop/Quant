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
import pandas as pd

from quant.config import Universe
from quant.market import DataView

TRADING_DAYS_PER_YEAR = 244
CHECKS = ("signal", "daily")
# 浮点余量只有一个用途：判断「是不是确实超过了上限」。方向是固定的——没有确实超过就不动手。
# 回撤档位不用它：档位归属必须由阈值本身决定，加余量等于把门槛悄悄下调（评审 F4）。
EPS = 1e-12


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


STATE_KEYS = ("peak", "age", "scale")


def _finite(value: object, name: str, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{where}.{name} 应是一个有限的数，实际为 {value!r}")
    return float(value)


def read_state(state: dict | None, where: str = "risk_state") -> DrawdownState:
    """把存过的回撤状态读回来。空表示「还没有起算点」；非空但残缺时报错，不猜（评审 F6）。

    残缺几乎只会来自手工改过日志或旧版本的格式。把它当成初始状态，等于把最高净值悄悄换成今天的
    净值——回撤当场归零、该减的仓不减，而且日志里看不出来。宁可跑不下去。
    """
    if not state:
        return DrawdownState(peak=0.0)
    missing = [k for k in STATE_KEYS if k not in state]
    if missing:
        raise ValueError(
            f"{where} 残缺：缺 {missing}（已有 {sorted(state)}）。"
            "整段删掉表示重新起算，只删一部分会让最高净值被悄悄重置"
        )
    if unknown := sorted(set(state) - set(STATE_KEYS)):
        raise ValueError(f"{where} 里有不认识的项：{unknown}。可用的：{list(STATE_KEYS)}")
    peak = _finite(state["peak"], "peak", where)
    scale = _finite(state["scale"], "scale", where)
    age = state["age"]
    if isinstance(age, bool) or not isinstance(age, int | float) or age != int(age) or age < 0:
        raise ValueError(f"{where}.age 应是不小于 0 的整数，实际为 {age!r}")
    if peak <= 0:
        raise ValueError(f"{where}.peak 必须大于 0，实际为 {peak}")
    if not 0 <= scale <= 1:
        raise ValueError(f"{where}.scale 应在 0 到 1 之间，实际为 {scale}")
    return DrawdownState(peak, int(age), scale)


def update_drawdown(state: dict | None, nav: float, overlay: Overlay) -> DrawdownState:
    """用当天收盘的净值更新回撤状态。state 为空（刚启用规则）时从当天的净值开始算。"""
    if not math.isfinite(nav) or nav <= 0:
        raise ValueError(f"更新回撤状态需要一个大于 0 的有限净值，实际为 {nav!r}")
    if not state:
        return DrawdownState(peak=nav)
    current = read_state(state)
    if nav >= current.peak:
        current.peak, current.age = nav, 0
    else:
        current.age += 1
        if current.age > overlay.drawdown_reset:
            current.peak, current.age = nav, 0
    return current


@dataclass(frozen=True)
class DrawdownTier:
    """某条净值在回撤规则下的归属结果。"""

    depth: float  # 从最高点回撤的幅度（报告用这个数）
    scale: float  # 所属档位的仓位系数；没有触及任何一档时为 1.0
    next_threshold: float | None = None  # 更深一档的阈值
    to_next: float | None = None  # 回撤幅度再加深多少才到下一档


def drawdown_tier(nav: float, peak: float, overlay: Overlay) -> DrawdownTier:
    """按规则算出这条净值属于哪一档。档位归属和「离下一档多远」在这里一次算定，别处不许另抄比较式。

    规格里的判断是「从最高点回撤**达到**某一档」，即 `1 − nav/peak >= threshold`。
    代码按等价的 `nav/peak <= 1 − threshold` 比，这个写法不加任何容差却更准：
    净值 1.0、今天 0.8、档位 20% 时，`1 - 0.8/1.0` 在二进制里是 0.19999999999999996，
    按幅度比就差一点点够不到线，按净值比则正好落在 0.8 ≤ 0.8 上（评审 F4/F13 的两个方向）。「恰好到线」归这一档，
    「差一点点」（nav = 0.9000000000001 对 10% 档）不触发，两者在代码里可区分——这是加 epsilon 做不到的。
    """
    if peak <= 0:
        return DrawdownTier(0.0, 1.0, overlay.drawdown_tiers[0][0] if overlay.drawdown_tiers else None,
                            overlay.drawdown_tiers[0][0] if overlay.drawdown_tiers else None)  # fmt: skip
    depth = max(0.0, 1.0 - nav / peak)
    ratio = nav / peak
    scale, nxt = 1.0, None
    for threshold, factor in overlay.drawdown_tiers:
        if ratio <= 1.0 - threshold:
            scale = factor
        elif nxt is None:
            nxt = threshold
    return DrawdownTier(depth, scale, nxt, nxt - depth if nxt is not None else None)


def drawdown_scale(state: DrawdownState, nav: float, overlay: Overlay) -> tuple[float, float]:
    """返回（当前回撤，对应档位的仓位系数）。归属规则见 `drawdown_tier`。"""
    tier = drawdown_tier(nav, state.peak, overlay)
    return tier.depth, tier.scale


# ---------------------------------------------------------------- 波动率估计


@dataclass(frozen=True)
class VolEstimate:
    """组合年化波动的估计结果，连同样本口径一起给。

    事后要能判断这个 σ 能不能信，所以「估不出来」和「不需要动」是两件事：
    前者 `sigma=None` 并带 `reason`，后者 `sigma` 有值（哪怕是 0）但 `note` 说明为什么没缩放。
    """

    sigma: float | None
    days: int  # 参与估计的交易日数
    missing: dict[str, int] = field(default_factory=dict)  # 各品种在窗口内没有行情的天数
    reason: str = ""  # sigma 为 None 时：为什么估不出来
    note: str = ""  # sigma 有值但需要说明的地方（样本缺口、完全没波动）

    @property
    def ok(self) -> bool:
        return self.sigma is not None


def return_matrix(
    view: DataView, symbols: list[str], lookback: int
) -> tuple[pd.DataFrame | None, dict]:
    """各证券最近 `lookback` 个交易日的复权日收益，行是交易日（统一日历，正好 lookback 行）、列是证券。

    返回 (矩阵或 None, 说明)。说明：`{"days": int, "missing": {品种: 缺的天数}, "reason": str}`。

    口径（评审 F2b，P0）：**行不能删，缺行情的那天没有收益**。
    - 删行（`dropna(how="any")`）会出两个错：窗口整体往前挪，用的已经不是要求的 `lookback` 天；
      而且那一天这一只的权重凭空挪给了别的品种，σ 偏多少取决于停牌几天。
    - 停牌期间价格按上一根行情延续（`ffill`），于是那几天的日收益自然记 0——这正是账户当天的估值口径
      （没有行情的那天，账上就是按上一收盘继续估着它的）。复牌那天则一次性计入「上一收盘到新收盘」的
      完整缺口，因为净值那天确实跳了。直接把缺行情的那天硬记 0 会把这个缺口丢掉，
      而它往往是这只证券最大的一天涨跌——σ 会偏低，缩放就不足。
    - 样本口径（用了几天、各品种缺几天）必须一起交出去，让看的人知道这个 σ 站在多少数据上。
    """
    symbols = sorted(symbols)
    if not symbols:
        return None, {"days": 0, "missing": {}, "reason": "没有品种"}
    prices = view.adjusted_close(symbols)
    if len(prices) < lookback + 1:
        return None, {
            "days": len(prices),
            "missing": {},
            "reason": f"历史不足：只有 {len(prices)} 个交易日的行情，凑不满 {lookback} 天的收益窗口"
            "（首日只能当基准）",
        }
    window = prices.tail(lookback + 1)
    gaps = {s: int(window[s].isna().sum()) for s in symbols}
    seen = {s: len(window) - n for s, n in gaps.items()}
    never = [s for s, n in seen.items() if n == 0]
    if never:
        # 窗口内一条行情都没有：它没有可估的收益，硬按 0 会把组合波动算小，这是自欺
        return None, {
            "days": len(window) - 1,
            "missing": gaps,
            "reason": f"{never} 在最近 {lookback} 个交易日里一条行情都没有，无法估计它们的波动",
        }
    thin = [s for s, n in seen.items() if n == 1]
    if thin:
        # 只有一条价格：连一天的收益都算不出来，前面那些天全是它「没有行情」的日子
        return None, {
            "days": len(window) - 1,
            "missing": gaps,
            "reason": f"{thin} 在最近 {lookback} 个交易日里只有 1 天有行情，算不出它的日收益",
        }
    returns = window.ffill().pct_change(fill_method=None).iloc[1:]
    return returns.fillna(0.0), {"days": len(returns), "missing": gaps, "reason": ""}


def volatility_estimate(weights: dict[str, float], view: DataView, lookback: int) -> VolEstimate:
    """按给定权重和最近 lookback 个交易日的复权日收益估计组合的年化波动。

    组合日收益 = Σ 权重 × 各品种当日收益；缺行情的日子该品种那天记 0（与账户估值口径一致），
    权重合计不足 1 的部分天然是现金（收益 0），不需要另外补一列。
    """
    held = {s: float(w) for s, w in weights.items() if w > 0}
    if not held:
        return VolEstimate(0.0, 0, {}, reason="")
    got, info = return_matrix(view, sorted(held), lookback)
    if got is None:
        return VolEstimate(None, info["days"], info["missing"], info["reason"])
    vector = np.array([held[s] for s in got.columns])
    daily = got.to_numpy() @ vector
    sigma = float(np.std(daily, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))
    gaps = {s: n for s, n in info["missing"].items() if n}
    notes = []
    if gaps:
        worst = max(gaps.values())
        notes.append(
            f"{len(gaps)} 只共缺 {sum(gaps.values())} 天行情（最多的一只缺 {worst} 天），"
            "那些天按上一收盘估值、不计收益，复牌那天计入完整缺口；σ 可能仍偏小"
        )
    if sigma == 0.0:
        notes.append("窗口内组合收益没有任何变化，σ=0；这通常是停牌或数据未确认，不是真的没风险")
    return VolEstimate(sigma, info["days"], gaps, "", "；".join(notes))


def portfolio_volatility(weights: dict[str, float], view: DataView, lookback: int) -> float | None:
    """只要数值、不要样本口径的薄封装。估不出来时返回 None——0 是有含义的数值，不能拿来当失败标记。"""
    return volatility_estimate(weights, view, lookback).sigma


# ---------------------------------------------------------------- 改写权重


def apply(
    weights: dict[str, float],
    view: DataView,
    universe: Universe,
    overlay: Overlay,
    drawdown: tuple[float, float] | None = None,
) -> tuple[dict[str, float], list[dict]]:
    """按顺序套用各条规则。drawdown 是（当前回撤，仓位系数），没有启用回撤规则时为 None。

    返回（新的权重，说明）。说明里每一项是一条规则的处理结果：动过权重的记下改了谁、改到多少；
    波动率目标这一条**没动也记一句**（评审 F3）——看报告的人分不清「估出来低于目标所以不用缩」
    和「根本没估出来、原样放行」，后者恰恰是最需要看见的。
    """
    out = {s: float(w) for s, w in weights.items() if w > 0}
    steps: list[dict] = []
    if overlay.max_weight < 1:
        capped = {s: w for s, w in out.items() if w > overlay.max_weight + EPS}
        for symbol in capped:
            out[symbol] = overlay.max_weight
        if capped:
            steps.append({"rule": "max_weight", "limit": overlay.max_weight,
                          "symbols": {s: {"from": round(w, 6), "to": overlay.max_weight}
                                      for s, w in sorted(capped.items())}})  # fmt: skip
    if overlay.class_cap < 1:
        by_class: dict[str, float] = {}
        for symbol, weight in out.items():
            name = universe.instruments[symbol].asset_class
            by_class[name] = by_class.get(name, 0.0) + weight
        over = {name: total for name, total in by_class.items() if total > overlay.class_cap + EPS}
        for symbol in out:
            name = universe.instruments[symbol].asset_class
            if name in over:
                out[symbol] *= overlay.class_cap / over[name]
        if over:
            steps.append({"rule": "class_cap", "limit": overlay.class_cap,
                          "classes": {n: {"from": round(t, 6), "to": overlay.class_cap}
                                      for n, t in sorted(over.items())}})  # fmt: skip
    if overlay.vol_target > 0:
        if not out:
            steps.append({"rule": "vol_target", "scale": 1.0,
                          "note": "目标权重是空的（全部现金），没有波动率可估，也不需要缩放"})  # fmt: skip
        else:
            estimate = volatility_estimate(out, view, overlay.vol_lookback)
            if not estimate.ok:
                steps.append({"rule": "vol_target", "scale": 1.0, "history_days": estimate.days,
                              "note": f"没有缩放：{estimate.reason}"})  # fmt: skip
            elif estimate.sigma > overlay.vol_target + EPS:
                scale = overlay.vol_target / estimate.sigma
                out = {s: w * scale for s, w in out.items()}
                steps.append({"rule": "vol_target", "scale": round(scale, 6),
                              "estimated": round(estimate.sigma, 6), "target": overlay.vol_target,
                              "history_days": estimate.days, "missing": estimate.missing,
                              "lookback": overlay.vol_lookback, "note": estimate.note})  # fmt: skip
            else:
                steps.append({"rule": "vol_target", "scale": 1.0,
                              "estimated": round(estimate.sigma, 6), "target": overlay.vol_target,
                              "history_days": estimate.days, "missing": estimate.missing,
                              "lookback": overlay.vol_lookback,
                              "note": f"估计值 {estimate.sigma:.1%} 不高于目标 "
                                      f"{overlay.vol_target:.1%}，只减仓不加仓，权重不变"
                                      + (f"；{estimate.note}" if estimate.note else "")})  # fmt: skip

    if drawdown is not None and drawdown[1] < 1:
        out = {s: w * drawdown[1] for s, w in out.items()}
        steps.append({"rule": "drawdown", "scale": round(drawdown[1], 6),
                      "drawdown": round(drawdown[0], 6)})  # fmt: skip
    dropped = {s: round(w, 8) for s, w in out.items() if 0 < w <= EPS}
    if dropped:
        steps.append({"rule": "drop_dust", "symbols": dropped,
                      "note": f"缩放后权重小于 {EPS:g} 的条目丢掉、留作现金"})  # fmt: skip
    return {s: w for s, w in out.items() if w > EPS}, steps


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
