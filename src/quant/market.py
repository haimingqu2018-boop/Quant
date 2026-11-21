"""行情数据的只读访问层。回测、模拟盘、实盘都通过它取数。

两个用途分开：

- 撮合与估值用未复权价（`bar`、`last_close`），因为下单数量、涨跌停、成交金额都以真实价格计。
- 策略算信号用复权价（`DataView.adjusted_close`），并且只能看到截止日及以前的数据。

只有清洗层里已确认的记录会被读进来；待查的记录对系统来说等同于没有。
"""

from __future__ import annotations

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
        self.actions: dict[str, pd.DataFrame] = {}
        self._adjusted: dict[str, pd.Series] = {}
        for symbol, frame in bars.items():
            frame = frame.sort_index()
            events = actions.get(symbol, pd.DataFrame(columns=actions_module.COLUMNS))
            if until is not None:
                frame = frame[frame.index <= until]
                events = events[events["ex_date"] <= until]
            self.bars[symbol] = frame
            self.actions[symbol] = events.reset_index(drop=True)
            factor = actions_module.total_return_factor(frame["close"], events)
            self._adjusted[symbol] = frame["close"] * factor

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
        return MarketData(self.bars, self.actions, self.trading_days, until)

    # ---- 撮合与估值

    def bar(self, symbol: str, day: pd.Timestamp) -> Bar | None:
        frame = self.bars.get(symbol)
        if frame is None or day not in frame.index:
            return None
        row = frame.loc[day]
        return Bar(
            float(row["open"]),
            float(row["high"]),
            float(row["low"]),
            float(row["close"]),
            float(row["volume"]) if row["volume"] == row["volume"] else 0.0,
        )

    def last_close(self, symbol: str, day: pd.Timestamp, inclusive: bool = True) -> float | None:
        """day 当天（inclusive）或之前最近一个有行情的交易日的收盘价。"""
        frame = self.bars.get(symbol)
        if frame is None:
            return None
        side = "right" if inclusive else "left"
        position = frame.index.searchsorted(day, side=side)
        return float(frame["close"].iloc[position - 1]) if position > 0 else None

    def actions_between(
        self, symbol: str, after: pd.Timestamp | None, upto: pd.Timestamp
    ) -> pd.DataFrame:
        """除权日在 (after, upto] 之间的事件。after 为 None 时只取 upto 当天的。"""
        events = self.actions.get(symbol)
        if events is None or events.empty:
            return pd.DataFrame(columns=actions_module.COLUMNS)
        low = after if after is not None else upto - pd.Timedelta(days=1)
        return events[(events["ex_date"] > low) & (events["ex_date"] <= upto)]

    def first_bar(self, symbol: str) -> pd.Timestamp | None:
        frame = self.bars.get(symbol)
        return frame.index[0] if frame is not None and len(frame) else None

    def last_bar(self, symbol: str) -> pd.Timestamp | None:
        frame = self.bars.get(symbol)
        return frame.index[-1] if frame is not None and len(frame) else None

    def fingerprint(self, symbols: list[str], day: pd.Timestamp) -> str:
        """某一天这些证券的行情摘要。日志里存下它，日后数据被来源改写时能发现。"""
        parts = []
        for symbol in sorted(symbols):
            bar = self.bar(symbol, day)
            parts.append(
                f"{symbol}:none"
                if bar is None
                else f"{symbol}:{bar.open:.4f},{bar.high:.4f},{bar.low:.4f},{bar.close:.4f},{bar.volume:.0f}"
            )
            for event in self.actions_between(symbol, None, day).itertuples():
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
        frame = self._market.bars.get(symbol)
        return int((frame.index <= self.asof).sum()) if frame is not None else 0
