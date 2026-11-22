"""策略。每个策略都是无状态的：输入「截至某日的数据视图」和「当前持有的证券」，输出目标权重。

rotation（动量轮动）的规则，全部参数都在构造函数里，没有别的隐藏逻辑：

1. 每个信号日收盘后，计算标的池里每只 ETF 过去 lookback 个交易日的复权涨幅（含分红）。
   lookback 给出多个时，得分是各回看期涨幅的简单平均。
2. 涨幅不高于 min_momentum 的不要；设了 trend_ma 时，复权价不高于自己最近 N 根行情均价的也不要
   （N 根里含当天；不满 N 根的也不要）。剩下的取得分最高的 top_k 只。
3. 每只占 1/top_k（weighting = equal），或者把入选的那部分权重按波动率倒数分配（inverse_vol）。
   inverse_vol 时，算不出波动率的（行情不够 vol_lookback + 1 根，或价格几乎没动）各自保持 1/top_k，
   其余的在它们合计的份额里按波动率倒数分配；只有一只算得出时就是等权。
4. 不足 top_k 只时，空出来的部分留作现金；设了 fallback 时给那只证券（例如国债 ETF）。
   fallback 不受 min_momentum 和 trend_ma 的限制，只要求当天有行情；它自己也可以凭排名入选，
   那时两部分权重相加。持有的证券停牌占着名额时，那个名额不算「空出来的」。

权重与实际持仓：账户的 rebalance_band（默认 5 个百分点）决定权重偏离多少才调仓。
inverse_vol 每个信号日的权重都略有不同，fixed 的持仓会随涨跌漂移，偏离没超过这个带宽时都不动。

可选的降低换手的设置：
- hold_rank：已持有的 ETF 只要排名还在前 hold_rank 名内且合格，就继续持有，不因排名小幅波动而换仓。
- frequency：信号频率，写法见 quant.strategy.schedule。

下一个交易日开盘执行，所以信号只用到当天收盘及以前的数据。

fixed（固定权重）：按给定的权重持有，按频率再平衡。用来做永久组合，也是别的策略的对照。
"""

from __future__ import annotations

import math

import pandas as pd

from quant.market import DataView
from quant.strategy import schedule

WEIGHTINGS = ("equal", "inverse_vol")


def is_signal_day(day: pd.Timestamp, frequency: str) -> bool:
    return schedule.is_signal_day(day, frequency)


class EtfRotation:
    name = "etf_rotation"
    kind = "rotation"
    title = "动量轮动"
    PARAMS = {
        "lookback": (60, "动量回看的交易日数；可以给多个，得分取各回看期涨幅的平均"),
        "top_k": (1, "持有只数"),
        "min_momentum": (0.0, "得分不高于这个数的不要"),
        "frequency": ("weekly", "调仓频率"),
        "hold_rank": (None, "已持有的只要还在前几名内就不换；不设则每次都取前 top_k 名"),
        "weighting": (
            "equal",
            "equal：每只 1/top_k；inverse_vol：入选的那部分权重按波动率倒数分配，算不出波动率的保持 1/top_k",
        ),
        "vol_lookback": (20, "inverse_vol 用多少个交易日的日收益率算波动率"),
        "trend_ma": (
            None,
            "趋势过滤：复权价要高于自己最近 N 根行情（含当天）的均价才入选；不设则不过滤",
        ),
        "fallback": (
            None,
            "名额没用完时，剩下的权重给这只证券（例如国债 ETF），不受动量和趋势过滤限制；不设则留现金",
        ),
    }

    def __init__(
        self,
        symbols: list[str],
        lookback: int | list[int] = 60,
        top_k: int = 1,
        min_momentum: float = 0.0,
        frequency: str = "weekly",
        hold_rank: int | None = None,
        weighting: str = "equal",
        vol_lookback: int = 20,
        trend_ma: int | None = None,
        fallback: str | None = None,
    ) -> None:
        lookbacks = [lookback] if not isinstance(lookback, list | tuple) else list(lookback)

        def whole(value: object) -> bool:
            return isinstance(value, int) and not isinstance(value, bool)

        if not lookbacks or any(not whole(n) or n < 1 for n in lookbacks):
            raise ValueError(f"lookback 应是正整数（或正整数的列表），实际为 {lookback!r}")
        if len(set(lookbacks)) != len(lookbacks):
            raise ValueError(f"lookback 里有重复的回看期：{lookback!r}")
        lookbacks = sorted(lookbacks)  # [60, 20] 与 [20, 60] 是同一个策略，统一成从短到长
        if not whole(top_k) or top_k < 1:
            raise ValueError(f"top_k 应是正整数，实际为 {top_k!r}")
        if isinstance(min_momentum, bool) or not isinstance(min_momentum, int | float):
            raise ValueError(f"min_momentum 应是一个数，实际为 {min_momentum!r}")
        if not math.isfinite(min_momentum):
            raise ValueError("min_momentum 不能是无穷大或空值")
        if hold_rank is not None and (not whole(hold_rank) or hold_rank < top_k):
            raise ValueError("hold_rank 应是不小于 top_k 的整数")
        if weighting not in WEIGHTINGS:
            raise ValueError(f"weighting 只能是 {WEIGHTINGS}")
        if not whole(vol_lookback) or vol_lookback < 2:
            raise ValueError("vol_lookback 应是不小于 2 的整数")
        if trend_ma is not None and (not whole(trend_ma) or trend_ma < 2):
            raise ValueError("trend_ma 应是不小于 2 的整数")
        if fallback is not None and fallback not in symbols:
            raise ValueError(f"fallback {fallback!r} 不在标的池内")
        self.schedule = schedule.parse(frequency)  # 写法不对时在这里报错
        self.symbols = list(symbols)
        self.lookback = lookbacks[0] if len(lookbacks) == 1 else lookbacks
        self.lookbacks = lookbacks
        self.top_k = top_k
        self.min_momentum = min_momentum
        self.frequency = self.schedule.text
        self.hold_rank = hold_rank
        self.weighting = weighting
        self.vol_lookback = vol_lookback
        self.trend_ma = trend_ma
        self.fallback = fallback

    def params(self) -> dict:
        return {
            "strategy": self.name,
            "symbols": self.symbols,
            "lookback": self.lookback,
            "top_k": self.top_k,
            "min_momentum": self.min_momentum,
            "frequency": self.frequency,
            "hold_rank": self.hold_rank,
            "weighting": self.weighting,
            "vol_lookback": self.vol_lookback,
            "trend_ma": self.trend_ma,
            "fallback": self.fallback,
        }

    def summary(self) -> str:
        periods = "、".join(str(n) for n in self.lookbacks)
        parts = [
            f"ETF 动量轮动，回看 {periods} 个交易日，持有 {self.top_k} 只，{self.schedule.describe()}调仓"
        ]
        if self.weighting == "inverse_vol":
            parts.append(f"按 {self.vol_lookback} 日波动率倒数加权")
        if self.trend_ma:
            parts.append(f"要求价格高于 {self.trend_ma} 日均线")
        if self.fallback:
            parts.append(f"空出的名额给 {self.fallback}")
        return "，".join(parts)

    def score_label(self) -> str:
        periods = "、".join(str(n) for n in self.lookbacks)
        return f"过去 {periods} 个交易日的复权涨幅" + (
            "（多个回看期取平均）" if len(self.lookbacks) > 1 else ""
        )

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return self.schedule.is_signal_day(day)

    def scores(self, view: DataView) -> pd.Series:
        """各 ETF 的动量得分，从高到低；不满足条件的不出现。

        条件：信号日当天有已确认的行情，并且到当天为止至少有（最长的 lookback + 1）个交易日的行情；
        设了 trend_ma 时还要求复权价高于自己最近 N 根行情的均价。
        起点取「lookback 个交易日之前」那一天；那天恰好停牌时用它之前最近的价格。
        """
        prices = view.adjusted_close(self.symbols)
        longest = max(self.lookbacks)
        if len(prices) <= longest:
            return pd.Series(dtype="float64")
        today = prices.iloc[-1]
        filled = prices.ffill()
        starts = [filled.iloc[-1 - n] for n in self.lookbacks]
        scores = {}
        for symbol in self.symbols:
            if pd.isna(today[symbol]) or any(pd.isna(start[symbol]) for start in starts):
                continue
            if view.bars_available(symbol) < longest + 1:
                continue
            if self.trend_ma is not None:
                recent = prices[symbol].dropna().tail(self.trend_ma)
                if len(recent) < self.trend_ma or not today[symbol] > recent.mean():
                    continue
            returns = [float(today[symbol] / start[symbol] - 1) for start in starts]
            scores[symbol] = sum(returns) / len(returns)
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))  # 并列时按代码排序
        return pd.Series(dict(ranked), dtype="float64")

    def select(self, scores: pd.Series, held: list[str], slots: int | None = None) -> list[str]:
        """选出要持有的证券。slots 是可用的名额，默认 top_k。"""
        slots = self.top_k if slots is None else slots
        qualified = scores[scores > self.min_momentum]
        if slots <= 0:
            return []
        if self.hold_rank is None:
            return list(qualified.index[:slots])
        keep_zone = set(qualified.index[: self.hold_rank])
        chosen = [s for s in held if s in keep_zone][:slots]
        for symbol in qualified.index:
            if len(chosen) >= slots:
                break
            if symbol not in chosen:
                chosen.append(symbol)
        return chosen

    def _volatility(self, view: DataView, symbols: list[str]) -> dict[str, float]:
        prices = view.adjusted_close(symbols)
        out = {}
        for symbol in symbols:
            returns = prices[symbol].dropna().pct_change().dropna().tail(self.vol_lookback)
            out[symbol] = (
                float(returns.std()) if len(returns) >= self.vol_lookback else float("nan")
            )
        return out

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        # 持有的证券今天没有行情（停牌或数据未确认）时卖不掉，它继续占一个名额：
        # 否则会按 top_k 只满额再买，实际持有的只数和仓位都超出设定
        close = view.close(held) if held else pd.Series(dtype="float64")
        frozen = [s for s in held if pd.isna(close[s])]
        slots = self.top_k - len(frozen)
        chosen = self.select(self.scores(view), held, slots)
        weights = {symbol: 1.0 / self.top_k for symbol in chosen}
        if self.weighting == "inverse_vol" and len(chosen) > 1:
            # 算得出波动率的那几只，在它们合计的份额（只数 / top_k）里按波动率倒数重新分配。
            # 算不出的（上市不久、历史不够，或价格几乎没动）各自保持 1/top_k，不猜：
            # 波动率接近 0 的品种会按倒数拿走几乎全部权重，那不是想要的结果。
            # 这样一只新上市的证券入选时，其余几只之间的比例不会突然变成等权
            vol = self._volatility(view, chosen)
            known = [s for s in chosen if math.isfinite(vol[s]) and vol[s] > 1e-6]
            if len(known) > 1:
                total = sum(1.0 / vol[s] for s in known)
                budget = len(known) / self.top_k
                weights.update({s: budget * (1.0 / vol[s]) / total for s in known})
        spare = (slots - len(chosen)) / self.top_k
        if self.fallback is not None and spare > 1e-12 and self.fallback not in frozen:
            if pd.notna(view.close([self.fallback])[self.fallback]):
                weights[self.fallback] = weights.get(self.fallback, 0.0) + spare
        return weights


class FixedWeights:
    """按固定权重持有，按频率再平衡。"""

    name = "fixed_weights"
    kind = "fixed"
    title = "固定权重"
    PARAMS = {
        "weights": (None, "各证券的目标权重，合计不超过 1，例如 {510300.SH: 0.6, 511010.SH: 0.4}"),
        "frequency": (
            "monthly",
            "再平衡的频率。偏离目标不到账户的 rebalance_band（默认 5 个百分点）时不动",
        ),
    }

    def __init__(
        self, symbols: list[str], weights: dict | None = None, frequency: str = "monthly"
    ) -> None:
        if not weights or not isinstance(weights, dict):
            raise ValueError("fixed 策略要给出 weights，例如 weights.510300.SH=0.6")
        unknown = sorted(set(weights) - set(symbols))
        if unknown:
            raise ValueError(f"weights 里有标的池以外的证券：{unknown}")
        clean = {}
        for symbol, weight in weights.items():
            if isinstance(weight, bool) or not isinstance(weight, int | float) or not weight > 0:
                raise ValueError(f"{symbol} 的权重应是正数，实际为 {weight!r}")
            clean[symbol] = float(weight)
        if sum(clean.values()) > 1 + 1e-9:
            raise ValueError(f"权重合计 {sum(clean.values()):.4f} 超过 1")
        self.schedule = schedule.parse(frequency)
        self.symbols = list(symbols)
        self.weights = dict(sorted(clean.items()))
        self.frequency = self.schedule.text

    def params(self) -> dict:
        return {"strategy": self.name, "weights": self.weights, "frequency": self.frequency}

    def summary(self) -> str:
        parts = "、".join(f"{s} {w:.0%}" for s, w in self.weights.items())
        return f"固定权重（{parts}），{self.schedule.describe()}再平衡"

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return self.schedule.is_signal_day(day)

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        # 当天没有行情的证券不给权重：已持有的会原样留着，没持有的那部分留作现金
        close = view.close(list(self.weights))
        return {s: w for s, w in self.weights.items() if pd.notna(close[s])}


class BuyAndHold:
    """把全部资金放在一只证券上，作为对照。"""

    name = "buy_and_hold"

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol

    def params(self) -> dict:
        return {"strategy": self.name, "symbol": self.symbol}

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return is_signal_day(day, "monthly")

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        return {self.symbol: 1.0} if pd.notna(view.close([self.symbol])[self.symbol]) else {}


TYPES = {EtfRotation.kind: EtfRotation, FixedWeights.kind: FixedWeights}


def build(symbols: list[str], spec: dict):
    """按「类型 + 参数」构造策略。spec 里没有 type 时是 rotation（升级前唯一的策略）。"""
    params = dict(spec)
    kind = params.pop("type", EtfRotation.kind)
    if kind not in TYPES:
        raise ValueError(f"没有 {kind!r} 这种策略。可用的：{list(TYPES)}")
    cls = TYPES[kind]
    unknown = sorted(set(params) - set(cls.PARAMS))
    if unknown:
        raise ValueError(f"{kind} 策略不认识这些参数：{unknown}。可用的：{list(cls.PARAMS)}")
    return cls(symbols, **params)


def normalise(symbols: list[str], spec: dict) -> dict:
    """把写法不同、意思相同的参数整理成同一个样子，并把正在生效的调仓频率写明。

    写进账户配置的是整理之后的：`[60, 20]` 与 `[20, 60]` 不会被当成两份不同的配置；
    没写频率的账户把当时的默认值记下来，日后默认值变了也不影响它（重放同样不受影响）。
    参数不合法时与 build 一样报 ValueError。
    """
    strategy = build(symbols, spec)
    out = dict(spec)
    out["frequency"] = strategy.frequency
    if strategy.kind == EtfRotation.kind and "lookback" in out:
        out["lookback"] = strategy.lookback
    return out


def required(spec: dict) -> list[str]:
    """这份「类型 + 参数」里还缺哪些必须明确给出的参数（有默认值但不该靠默认值的那几个）。"""
    kind = spec.get("type", EtfRotation.kind)
    needed = {EtfRotation.kind: ("lookback", "top_k"), FixedWeights.kind: ("weights",)}
    return [name for name in needed.get(kind, ()) if name not in spec]
