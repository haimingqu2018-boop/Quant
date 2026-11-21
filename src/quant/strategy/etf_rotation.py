"""ETF 动量轮动。

规则（全部参数都在构造函数里，没有别的隐藏逻辑）：

1. 每个信号日（默认每周最后一个交易日）收盘后，计算标的池里每只 ETF 过去 lookback 个交易日的
   复权涨幅（含分红）。
2. 涨幅不高于 min_momentum 的不要；剩下的取涨幅最高的 top_k 只，每只占 1/top_k。
3. 不足 top_k 只时，空出来的部分留作现金。

可选的两项降低换手的设置：
- hold_rank：已持有的 ETF 只要排名还在前 hold_rank 名内且涨幅合格，就继续持有，不因排名小幅波动而换仓。
- frequency：信号频率，weekly 或 monthly。

下一个交易日开盘执行，所以信号只用到当天收盘及以前的数据。
"""

from __future__ import annotations

import pandas as pd

from quant.data import calendar
from quant.market import DataView

FREQUENCIES = ("daily", "weekly", "monthly")


def is_signal_day(day: pd.Timestamp, frequency: str) -> bool:
    if frequency == "daily":
        return calendar.is_trading_day(day.date())
    if frequency == "weekly":
        return calendar.is_last_trading_day_of_week(day.date())
    if frequency == "monthly":
        return calendar.is_last_trading_day_of_month(day.date())
    raise ValueError(f"未知的信号频率：{frequency}")


class EtfRotation:
    name = "etf_rotation"

    def __init__(
        self,
        symbols: list[str],
        lookback: int = 60,
        top_k: int = 1,
        min_momentum: float = 0.0,
        frequency: str = "weekly",
        hold_rank: int | None = None,
    ) -> None:
        if lookback < 1 or top_k < 1:
            raise ValueError("lookback 和 top_k 必须是正整数")
        if frequency not in FREQUENCIES:
            raise ValueError(f"frequency 只能是 {FREQUENCIES}")
        if hold_rank is not None and hold_rank < top_k:
            raise ValueError("hold_rank 不能小于 top_k")
        self.symbols = list(symbols)
        self.lookback = lookback
        self.top_k = top_k
        self.min_momentum = min_momentum
        self.frequency = frequency
        self.hold_rank = hold_rank

    def params(self) -> dict:
        return {
            "strategy": self.name,
            "symbols": self.symbols,
            "lookback": self.lookback,
            "top_k": self.top_k,
            "min_momentum": self.min_momentum,
            "frequency": self.frequency,
            "hold_rank": self.hold_rank,
        }

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        return is_signal_day(day, self.frequency)

    def scores(self, view: DataView) -> pd.Series:
        """各 ETF 的动量得分，从高到低；不满足条件的不出现。

        条件：信号日当天有已确认的行情，并且到当天为止至少有 lookback + 1 个交易日的行情。
        起点取「lookback 个交易日之前」那一天；那天恰好停牌时用它之前最近的价格。
        """
        prices = view.adjusted_close(self.symbols)
        if len(prices) <= self.lookback:
            return pd.Series(dtype="float64")
        today = prices.iloc[-1]
        start = prices.ffill().iloc[-1 - self.lookback]
        scores = {}
        for symbol in self.symbols:
            if pd.isna(today[symbol]) or pd.isna(start[symbol]):
                continue
            if view.bars_available(symbol) < self.lookback + 1:
                continue
            scores[symbol] = float(today[symbol] / start[symbol] - 1)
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

    def target_weights(self, view: DataView, held: list[str]) -> dict[str, float]:
        # 持有的证券今天没有行情（停牌或数据未确认）时卖不掉，它继续占一个名额：
        # 否则会按 top_k 只满额再买，实际持有的只数和仓位都超出设定
        close = view.close(held) if held else pd.Series(dtype="float64")
        frozen = [s for s in held if pd.isna(close[s])]
        chosen = self.select(self.scores(view), held, self.top_k - len(frozen))
        return {symbol: 1.0 / self.top_k for symbol in chosen}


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
