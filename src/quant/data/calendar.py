"""交易日历。

来源是新浪和 BaoStock，两者在重叠区间内必须完全一致才落盘。
日历包含当年剩余的未来交易日（交易所提前公布全年休市安排），用来判断「下一个交易日」和「本周最后一个交易日」。
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd

from quant import paths


class CalendarError(RuntimeError):
    pass


def calendar_path() -> Path:
    return paths.curated_dir() / "trade_calendar.parquet"


def reconcile(sina: pd.DatetimeIndex, bao: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """取两个来源的并集，但重叠区间内出现任何分歧都报错。"""
    low, high = max(sina.min(), bao.min()), min(sina.max(), bao.max())
    a = sina[(sina >= low) & (sina <= high)]
    b = bao[(bao >= low) & (bao <= high)]
    diff = a.symmetric_difference(b)
    if len(diff):
        sample = "、".join(d.strftime("%Y-%m-%d") for d in diff[:5])
        raise CalendarError(f"两个来源的交易日历有 {len(diff)} 天不一致，例如 {sample}")
    return sina.union(bao).sort_values()


def refresh() -> dict:
    from quant.data.sources import bao, web

    sina = web.fetch_calendar_sina()
    with bao.session() as bs:
        other = bao.fetch_calendar(date(1990, 12, 19), date(date.today().year, 12, 31), bs)
    merged = reconcile(sina, other)
    target = calendar_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".parquet.part")
    pd.DataFrame({"date": merged}).to_parquet(partial, index=False)
    partial.replace(target)
    _load.cache_clear()
    return {
        "days": len(merged),
        "first": merged.min().date(),
        "last": merged.max().date(),
        "sina_last": sina.max().date(),
        "baostock_last": other.max().date(),
    }


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.read_parquet(path)["date"]).sort_values()


def load() -> pd.DatetimeIndex:
    target = calendar_path()
    if not target.exists():
        raise CalendarError("还没有交易日历，请先执行 quant update-data")
    return _load(str(target), target.stat().st_mtime)


def _stamp(day: date | pd.Timestamp) -> pd.Timestamp:
    return pd.Timestamp(day).normalize()


def trading_days(start: date | None = None, end: date | None = None) -> pd.DatetimeIndex:
    days = load()
    if start is not None:
        days = days[days >= _stamp(start)]
    if end is not None:
        days = days[days <= _stamp(end)]
    return days


def is_trading_day(day: date) -> bool:
    return _stamp(day) in load()


def require_covered(day: date) -> None:
    """日历没延伸到那一天就抛 `CalendarError`。

    `is_trading_day` 是成员判断：日历之外的日子它也回答 False，那是"不知道"，不是"放假"。
    要对人负责的场合（盘前检查）先用这个把两种 False 分开——规格 §4「查不到日历 → 按未知处理，不猜」。
    """
    _covered(day)


def _covered(day: date, margin: int = 0) -> pd.DatetimeIndex:
    days = load()
    if _stamp(day) + timedelta(days=margin) > days.max() or _stamp(day) < days.min():
        raise CalendarError(f"交易日历只到 {days.max():%Y-%m-%d}，覆盖不到 {day}，需要更新")
    return days


def next_trading_day(day: date) -> pd.Timestamp:
    days = _covered(day)
    later = days[days > _stamp(day)]
    if not len(later):
        raise CalendarError(f"交易日历里没有 {day} 之后的交易日，需要更新")
    return later[0]


def prev_trading_day(day: date) -> pd.Timestamp:
    days = _covered(day)
    earlier = days[days < _stamp(day)]
    if not len(earlier):
        raise CalendarError(f"交易日历里没有 {day} 之前的交易日")
    return earlier[-1]


def latest_trading_day(day: date) -> pd.Timestamp:
    """不晚于 day 的最近一个交易日。"""
    return _stamp(day) if is_trading_day(day) else prev_trading_day(day)


def is_last_trading_day_until(day: date | pd.Timestamp, end: date | pd.Timestamp) -> bool:
    """day 是交易日，并且 (day, end] 之间再没有交易日。

    日历只到当年年底。end 超出日历时，超出的那几天如果只是周末或元旦，可以确定不开市；
    如果有别的日子，就必须先更新日历，不能猜。
    """
    stamp, last = _stamp(day), _stamp(end)
    days = _covered(stamp)
    if stamp not in days:
        return False
    if len(days[(days > stamp) & (days <= last)]):
        return False
    beyond = pd.date_range(max(days.max(), stamp) + timedelta(days=1), last)
    unknown = [d for d in beyond if d.weekday() < 5 and (d.month, d.day) != (1, 1)]
    if unknown:
        raise CalendarError(
            f"交易日历只到 {days.max():%Y-%m-%d}，无法判断 {unknown[0]:%Y-%m-%d} 是否开市，需要更新"
        )
    return True


def is_last_trading_day_of_week(day: date) -> bool:
    """本周（周一到周日）里是否再没有更晚的交易日。"""
    stamp = _stamp(day)
    return is_last_trading_day_until(stamp, stamp + timedelta(days=6 - stamp.weekday()))


def is_last_trading_day_of_month(day: date) -> bool:
    """本月是否再没有更晚的交易日。"""
    stamp = _stamp(day)
    return is_last_trading_day_until(stamp, stamp + pd.offsets.MonthEnd(0))


def covered(day: date | pd.Timestamp) -> pd.DatetimeIndex:
    """整个日历；day 不在日历覆盖的范围里时报 CalendarError。"""
    return _covered(_stamp(day))


def _year_so_far(day: date | pd.Timestamp) -> pd.DatetimeIndex:
    stamp = _stamp(day)
    days = _covered(stamp)
    if stamp not in days:
        raise CalendarError(f"{stamp:%Y-%m-%d} 不是交易日")
    return days[(days >= pd.Timestamp(stamp.year, 1, 1)) & (days <= stamp)]


def trading_day_of_year(day: date | pd.Timestamp) -> int:
    """交易日是当年的第几个交易日（从 0 起）。不是交易日时报错。

    每年重新数：日历里更早年份的日子被更正时，之后各年的序号不跟着变。
    """
    return len(_year_so_far(day)) - 1


def trading_week_of_year(day: date | pd.Timestamp) -> int:
    """交易日所在的周是当年第几个有交易日的周（从 0 起）。整周休市的周不占序号。

    跨年的那一周：落在新年里的几天算新年的第 0 周。
    """
    days = _year_so_far(day)
    return len((days - pd.to_timedelta(days.day_of_week, unit="D")).unique()) - 1
