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
from quant.data import calendar, curate, overrides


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
        self._effective: dict[str, dict[pd.Timestamp, list[Action]]] = {}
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
            # 生效日 → 当天生效的事件（按除权日升序）。还没有等到行情的事件不在里面
            by_day: dict[pd.Timestamp, list[Action]] = {}
            for action in self._actions[symbol]:
                when = self.effective_date(symbol, action.ex_date)
                if when is not None:
                    by_day.setdefault(when, []).append(action)
            self._effective[symbol] = by_day

    @classmethod
    def load(
        cls,
        universe: Universe,
        until: date | pd.Timestamp | None = None,
        extra: tuple[str, ...] = (),
    ) -> MarketData:
        bars, events = {}, {}
        # 人工裁决（quant data-override）只在读的时候套用：不碰 raw/curated 的文件，
        # 没有 data/overrides.jsonl 时下面这几步都是原样返回。
        records = overrides.load_records()
        for symbol in [*universe.symbols, universe.benchmark, *extra]:
            # 只有跟这个标的相关的裁决时，才连清洗层里"待查"的行一起读进来。
            # 待查行本来对系统等同于没有行情；`keep_rescued` 只放过被 --set 救回来、
            # 而且四个价格字段都取得到数的那一天（第 9 轮：以前 --set 对 pending 的日子够不着）。
            related = [r for r in records if r.symbol == symbol]
            frame = curate.read_curated(symbol, only_ok=not related)
            if frame.empty:
                continue
            if related:
                frame = overrides.apply_bars(frame, symbol, records)
                frame = overrides.keep_rescued(frame, records)
            if frame.empty:
                continue
            bars[symbol] = frame.set_index("date")[["open", "high", "low", "close", "volume"]]
            if symbol in universe.instruments:
                found = actions_module.read_actions(symbol)
                found = found[found["status"] == actions_module.OK]
                events[symbol] = overrides.adjust_actions(found, symbol, records)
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
        found = self.last_bar_on_or_before(symbol, day, inclusive)
        return self._closes[symbol][found] if found is not None else None

    def last_bar_on_or_before(
        self, symbol: str, day: pd.Timestamp, inclusive: bool = True
    ) -> int | None:
        """最近一根行情在该证券日期列表里的位置；没有则 None。"""
        dates = self._dates.get(symbol)
        if not dates:
            return None
        position = bisect.bisect_right(dates, day) if inclusive else bisect.bisect_left(dates, day)
        return position - 1 if position > 0 else None

    def effective_date(self, symbol: str, ex_date: pd.Timestamp) -> pd.Timestamp | None:
        """事件的生效日：除权日当天或之后，这只证券第一个有行情的交易日。还没有这样的行情时为 None。"""
        dates = self._dates.get(symbol)
        if not dates:
            return None
        position = bisect.bisect_left(dates, ex_date)
        return dates[position] if position < len(dates) else None

    def last_bar_date(self, symbol: str, day: pd.Timestamp) -> pd.Timestamp | None:
        """day 当天或之前最后一根行情的日期；没有则 None。"""
        found = self.last_bar_on_or_before(symbol, day)
        return self._dates[symbol][found] if found is not None else None

    def pending_actions(self, symbol: str, asof: pd.Timestamp, upto: pd.Timestamp) -> list[Action]:
        """截至 asof 还没有生效、除权日不晚于 upto 的事件，按除权日升序。

        也就是除权日在「asof 当天或之前最后一根行情」之后的那些：它们会在下一根行情那天一起生效。
        """
        last = self.last_bar_date(symbol, asof)
        if last is None:
            return []
        return [e for e in self._actions.get(symbol, ()) if last < e.ex_date <= upto]

    def effective_actions(
        self, symbol: str, after: pd.Timestamp | None, day: pd.Timestamp
    ) -> list[Action]:
        """生效日在 (after, day] 内的事件，按除权日升序。after 为 None 时只取恰好在 day 生效的。

        除权日停牌时，持仓和估值要等到复牌那天再一起调整，否则份额已折算而价格还是除权前的，
        净值会翻倍（评审 B 的 F1）。
        """
        by_day = self._effective.get(symbol)
        if not by_day:
            return []
        if after is None:
            return by_day.get(day, [])
        return [e for when, events in by_day.items() if after < when <= day for e in events]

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
            for event in self.effective_actions(symbol, None, day):
                parts.append(
                    f"{symbol}:x{event.ex_date:%Y%m%d},{event.cash_per_share:.6f},"
                    f"{event.split_ratio:.8f}"
                )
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

    def financials(self, symbols: list[str]) -> pd.DataFrame:
        """获取截至 asof 的财务数据（只返回 ann_date <= asof 的记录）。

        时点约束：策略只能看到公告日在 asof 及之前的财务数据，防止未来函数。
        """
        from quant.data import financials

        return financials.read_financials(asof=self.asof, symbols=symbols)
