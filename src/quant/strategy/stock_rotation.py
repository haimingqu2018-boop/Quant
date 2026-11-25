"""股票动量轮动策略。

与 ETF 轮动策略对齐接口（`is_signal_day` / `build` / `normalise` / `required`），
但标的池和参数网格独立（见 `config/research_stock.toml`）。

策略是纯函数：输入 `DataView`、输出目标权重，不保存状态。复用同一 `Simulator.step`，
不改撮合逻辑。
"""

from __future__ import annotations

import math

import pandas as pd

from quant.market import DataView
from quant.strategy import schedule

WEIGHTINGS = ("equal", "inverse_vol")


def is_signal_day(day: pd.Timestamp, frequency: str) -> bool:
    """判断是否为信号日。"""
    return schedule.is_signal_day(day, frequency)


class StockRotation:
    """股票动量轮动：持有过去 N 个交易日涨幅最大的 K 只股票，等权或按波动率倒数加权。"""

    name = "stock_rotation"
    kind = "rotation"
    title = "股票动量轮动"
    PARAMS = {
        "lookback": (20, "动量回看期（交易日数）"),
        "top_k": (5, "持有只数"),
        "frequency": ("weekly", "调仓频率"),
        "min_momentum": (0.0, "最低动量阈值，低于此值的股票不入选"),
        "hold_rank": (None, "持有排名阈值：已持有的股票只要排名仍在前 hold_rank 名就不换"),
        "weighting": ("equal", "权重方式：equal（等权）或 inverse_vol（波动率倒数加权）"),
        "vol_lookback": (20, "波动率回看期（仅在 weighting=inverse_vol 时使用）"),
        "trend_ma": (None, "趋势均线周期：要求收盘价高于最近 N 日均价，不设则不要求"),
    }

    def __init__(
        self,
        symbols: list[str],
        lookback: int | list[int] = 20,
        top_k: int = 5,
        frequency: str = "weekly",
        min_momentum: float = 0.0,
        hold_rank: int | None = None,
        weighting: str = "equal",
        vol_lookback: int = 20,
        trend_ma: int | None = None,
    ) -> None:
        # 参数校验（与 ETF 轮动对齐）
        lookbacks = lookback if isinstance(lookback, list) else [lookback]

        def whole(value: object) -> bool:
            return isinstance(value, int) and not isinstance(value, bool)

        if not lookbacks or any(not whole(n) or n < 1 for n in lookbacks):
            raise ValueError(f"lookback 应是正整数（或正整数的列表），实际为 {lookback!r}")
        if len(set(lookbacks)) != len(lookbacks):
            raise ValueError(f"lookback 里有重复的回看期：{lookback!r}")
        lookbacks = sorted(lookbacks)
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

        self.schedule = schedule.parse(frequency)
        self.symbols = list(symbols)
        self.lookback = lookbacks[0] if len(lookbacks) == 1 else lookbacks
        self.lookbacks = lookbacks
        self.top_k = top_k
        self.frequency = self.schedule.text
        self.min_momentum = float(min_momentum)
        self.hold_rank = hold_rank
        self.weighting = weighting
        self.vol_lookback = vol_lookback
        self.trend_ma = trend_ma

    def params(self) -> dict:
        out: dict = {
            "strategy": self.name,
            "lookback": self.lookback,
            "top_k": self.top_k,
            "frequency": self.frequency,
            "min_momentum": self.min_momentum,
            "weighting": self.weighting,
            "vol_lookback": self.vol_lookback,
        }
        if self.hold_rank is not None:
            out["hold_rank"] = self.hold_rank
        if self.trend_ma is not None:
            out["trend_ma"] = self.trend_ma
        return out

    def summary(self) -> str:
        periods = "、".join(str(n) for n in self.lookbacks)
        parts = [
            f"股票动量轮动，回看 {periods} 个交易日，持有 {self.top_k} 只，{self.schedule.describe()}调仓"
        ]
        if self.weighting == "inverse_vol":
            parts.append(f"按 {self.vol_lookback} 日波动率倒数加权")
        if self.trend_ma is not None:
            parts.append(f"要求收盘价高于 {self.trend_ma} 日均线")
        return "，".join(parts)

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return self.schedule.is_signal_day(day)

    def scores(self, view: DataView) -> pd.Series:
        """各股票的动量得分，从高到低；不满足条件的不出现。

        动量取 lookback 个交易日的复权涨幅。多个回看期时取平均。
        设了 trend_ma 时还要求复权价高于自己最近 N 日均价。
        起点取「lookback 个交易日之前」那一天；那天恰好停牌时用它之前最近的价格。
        """
        prices = view.adjusted_close(self.symbols)
        longest = max(self.lookbacks)
        if len(prices) <= longest:
            return pd.Series(dtype="float64")

        result: dict[str, float] = {}
        for symbol in self.symbols:
            series = prices[symbol].dropna()
            if len(series) <= longest:
                continue
            current = series.iloc[-1]
            if pd.isna(current) or current <= 0:
                continue

            # 动量：多个回看期取平均
            momentum_values = []
            for lb in self.lookbacks:
                start_price = series.iloc[-lb - 1]
                if pd.isna(start_price) or start_price <= 0:
                    continue
                momentum_values.append(current / start_price - 1)
            if not momentum_values:
                continue
            momentum = sum(momentum_values) / len(momentum_values)

            # 最低动量阈值
            if momentum < self.min_momentum:
                continue

            # 趋势均线过滤
            if self.trend_ma is not None:
                ma = series.iloc[-self.trend_ma :].mean()
                if pd.isna(ma) or current < ma:
                    continue

            result[symbol] = momentum

        scores = pd.Series(result).sort_values(ascending=False)
        return scores

    def _volatility(self, view: DataView) -> pd.Series:
        """各股票的日收益率波动率（标准差）。"""
        prices = view.adjusted_close(self.symbols)
        result: dict[str, float] = {}
        for symbol in self.symbols:
            series = prices[symbol].dropna()
            if len(series) < self.vol_lookback + 1:
                continue
            returns = series.pct_change().dropna()
            vol = returns.iloc[-self.vol_lookback :].std()
            if not pd.isna(vol) and vol > 0:
                result[symbol] = vol
        return pd.Series(result)

    def select(self, scores: pd.Series, held: list[str]) -> list[str]:
        """选出目标持仓列表，考虑 hold_rank 约束。"""
        if scores.empty:
            return []

        candidates = list(scores.index)

        # hold_rank 约束：已持有的股票只要排名在前 hold_rank 名就不换
        if self.hold_rank is not None and held:
            ranked = list(scores.index[: self.hold_rank])
            keep = [s for s in held if s in ranked]
            # 剩余名额给排名靠前的新股票
            remaining = self.top_k - len(keep)
            if remaining > 0:
                new_picks = [s for s in candidates if s not in keep][:remaining]
                return keep + new_picks
            return keep[: self.top_k]

        return candidates[: self.top_k]

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        """输出目标权重。当天没有行情的股票不给权重。"""
        scores = self.scores(view)
        if scores.empty:
            return {}

        selected = self.select(scores, held)
        if not selected:
            return {}

        # 当天没有行情的股票不给权重
        close = view.close(selected)
        valid = [s for s in selected if pd.notna(close[s])]
        if not valid:
            return {}

        if self.weighting == "equal":
            weight = 1.0 / len(valid)
            return {s: weight for s in valid}

        # inverse_vol 加权
        vols = self._volatility(view)
        valid_vols = {s: vols[s] for s in valid if s in vols and vols[s] > 0}
        if not valid_vols:
            # 无法计算波动率时退回等权
            weight = 1.0 / len(valid)
            return {s: weight for s in valid}

        inv_vols = {s: 1.0 / v for s, v in valid_vols.items()}
        total = sum(inv_vols.values())
        # 无法计算波动率的股票不给权重（资金留作现金）
        return {s: inv_vols[s] / total for s in valid_vols}


TYPES = {StockRotation.kind: StockRotation}


def build(symbols: list[str], spec: dict):
    """按「类型 + 参数」构造策略。spec 里没有 type 时是 rotation。"""
    params = dict(spec)
    kind = params.pop("type", StockRotation.kind)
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
    if strategy.kind == StockRotation.kind and "lookback" in out:
        out["lookback"] = strategy.lookback
    return out


def required(spec: dict) -> list[str]:
    """这份「类型 + 参数」里还缺哪些必须明确给出的参数（有默认值但不该靠默认值的那几个）。"""
    kind = spec.get("type", StockRotation.kind)
    needed = {StockRotation.kind: ("lookback", "top_k")}
    return [name for name in needed.get(kind, ()) if name not in spec]
