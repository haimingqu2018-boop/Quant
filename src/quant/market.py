"""行情数据的只读访问层。回测、模拟盘、实盘都通过它取数。

两个用途分开：

- 撮合与估值用未复权价（`bar`、`last_close`），因为下单数量、涨跌停、成交金额都以真实价格计。
- 策略算信号用复权价（`DataView.adjusted_close`），并且只能看到截止日及以前的数据。

只有清洗层里已确认的记录会被读进来；待查的记录对系统来说等同于没有。
"""

from __future__ import annotations

import bisect
import hashlib
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant.config import Universe
from quant.data import actions as actions_module
from quant.data import calendar, curate


@dataclass(frozen=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True)
class Action:
    ex_date: pd.Timestamp
    cash_per_share: float
    split_ratio: float


class MarketData:
    def __init__(
        self,
        bars: dict[str, pd.DataFrame],
        actions: dict[str, pd.DataFrame],
        trading_days: pd.DatetimeIndex,
        until: pd.Timestamp | None = None,
    ) -> None:
        """bars[symbol]：以日期为索引、含开高低收量的表；actions[symbol]：已确认的除权除息事件。

        until：只保留这一天及以前的数据，用来证明结果不依赖未来数据。
        """
        self.until = until
        self.trading_days = trading_days
        self.bars: dict[str, pd.DataFrame] = {}
        self.action_frames: dict[str, pd.DataFrame] = {}
        self._adjusted: dict[str, pd.Series] = {}
        # 逐日撮合时要反复按「证券 + 日期」取数，用字典比每次查表快两个数量级
        self._bar_lookup: dict[str, dict[pd.Timestamp, Bar]] = {}
        self._dates: dict[str, list[pd.Timestamp]] = {}
        self._closes: dict[str, list[float]] = {}
        self._actions: dict[str, list[Action]] = {}
        for symbol, frame in bars.items():
            frame = frame.sort_index()
            events = actions.get(symbol, pd.DataFrame(columns=actions_module.COLUMNS))
            if until is not None:
                frame = frame[frame.index <= until]
                events = events[events["ex_date"] <= until]
            events = events.sort_values("ex_date").reset_index(drop=True)
            self.bars[symbol] = frame
            self.action_frames[symbol] = events
            factor = actions_module.total_return_factor(frame["close"], events)
            self._adjusted[symbol] = frame["close"] * factor
            volume = frame["volume"].fillna(0.0)
            self._bar_lookup[symbol] = {
                day: Bar(float(o), float(hi), float(lo), float(c), float(v))
                for day, o, hi, lo, c, v in zip(
                    frame.index, frame["open"], frame["high"], frame["low"], frame["close"], volume,
                    strict=True,
                )
            }  # fmt: skip
            self._dates[symbol] = list(frame.index)
            self._closes[symbol] = [float(c) for c in frame["close"]]
            self._actions[symbol] = [
                Action(pd.Timestamp(d), float(c), float(r))
                for d, c, r in zip(
                    events["ex_date"], events["cash_per_share"], events["split_ratio"], strict=True
                )
            ]

    @classmethod
    def load(
        cls,
        universe: Universe,
        until: date | pd.Timestamp | None = None,
        extra: tuple[str, ...] = (),
    ) -> MarketData:
        bars, events = {}, {}
        for symbol in [*universe.symbols, universe.benchmark, *extra]:
            frame = curate.read_curated(symbol)
            if frame.empty:
                continue
            bars[symbol] = frame.set_index("date")[["open", "high", "low", "close", "volume"]]
            if symbol in universe.instruments:
                found = actions_module.read_actions(symbol)
                events[symbol] = found[found["status"] == actions_module.OK]
        stamp = pd.Timestamp(until).normalize() if until is not None else None
        return cls(bars, events, calendar.load(), stamp)

    def truncated(self, until: pd.Timestamp) -> MarketData:
        return MarketData(self.bars, self.action_frames, self.trading_days, until)

    # ---- 撮合与估值

    def bar(self, symbol: str, day: pd.Timestamp) -> Bar | None:
        lookup = self._bar_lookup.get(symbol)
        return lookup.get(day) if lookup is not None else None

    def last_close(self, symbol: str, day: pd.Timestamp, inclusive: bool = True) -> float | None:
        """day 当天（inclusive）或之前最近一个有行情的交易日的收盘价。"""
        dates = self._dates.get(symbol)
        if not dates:
            return None
        position = bisect.bisect_right(dates, day) if inclusive else bisect.bisect_left(dates, day)
        return self._closes[symbol][position - 1] if position > 0 else None

    def actions_between(
        self, symbol: str, after: pd.Timestamp | None, upto: pd.Timestamp
    ) -> list[Action]:
        """除权日在 (after, upto] 之间的事件，按日期升序。after 为 None 时只取 upto 当天的。"""
        events = self._actions.get(symbol)
        if not events:
            return []
        low = after if after is not None else upto - pd.Timedelta(days=1)
        return [e for e in events if low < e.ex_date <= upto]

    def first_bar(self, symbol: str) -> pd.Timestamp | None:
        dates = self._dates.get(symbol)
        return dates[0] if dates else None

    def last_bar(self, symbol: str) -> pd.Timestamp | None:
        dates = self._dates.get(symbol)
        return dates[-1] if dates else None

    def fingerprint(self, symbols: list[str], day: pd.Timestamp) -> str:
        """某一天这些证券的行情摘要。日志里存下它，日后数据被来源改写时能发现。"""
        parts = []
        for symbol in sorted(symbols):
            bar = self.bar(symbol, day)
            parts.append(
                f"{symbol}:none"
                if bar is None
                else f"{symbol}:{bar.open:.4f},{bar.high:.4f},{bar.low:.4f},{bar.close:.4f},"
                f"{bar.volume:.0f}"
            )
            for event in self.actions_between(symbol, None, day):
                parts.append(f"{symbol}:x{event.cash_per_share:.6f},{event.split_ratio:.8f}")
        return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]

    # ---- 策略

    def view(self, asof: pd.Timestamp) -> DataView:
        if self.until is not None and asof > self.until:
            raise ValueError(f"数据只到 {self.until:%Y-%m-%d}，不能给出 {asof:%Y-%m-%d} 的视图")
        return DataView(self, asof)


class DataView:
    """策略能看到的全部数据：截止到 asof 当天收盘。"""

    def __init__(self, market: MarketData, asof: pd.Timestamp) -> None:
        self._market = market
        self.asof = asof

    def adjusted_close(self, symbols: list[str]) -> pd.DataFrame:
        """复权收盘价，行是交易日、列是证券。没有行情的日子为空值。"""
        days = self._market.trading_days
        index = days[days <= self.asof]
        columns = {}
        for symbol in symbols:
            series = self._market._adjusted.get(symbol)
            if series is not None:
                columns[symbol] = series[series.index <= self.asof]
        return pd.DataFrame(columns, index=index).reindex(columns=symbols)

    def close(self, symbols: list[str]) -> pd.Series:
        """asof 当天的未复权收盘价；当天没有行情的为空值。"""
        values = {}
        for symbol in symbols:
            bar = self._market.bar(symbol, self.asof)
            values[symbol] = bar.close if bar is not None else float("nan")
        return pd.Series(values)

    def bars_available(self, symbol: str) -> int:
        dates = self._market._dates.get(symbol)
        return bisect.bisect_right(dates, self.asof) if dates else 0
