"""调仓频率：哪些交易日是信号日。

所有频率都只用到当天及以前的交易日历，加上交易所已经公布的本周、本月剩余的开市安排。
「已经公布的安排」事后可能变（2020-01-31 就临时休市过），所以某一天是不是信号日以**当时的判断**为准：
记账时把这个判断写进当天的日志，重放时用日志里记的，不重新判断（见 paper/ledger.py）。

需要数数的两种频率（biweekly、every:N）每年重新数起，日历里更早年份的更正不会让之后的信号日整体平移。
写法见 FORMS。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import pandas as pd

from quant.data import calendar

FORMS = {
    "daily": "每个交易日",
    "weekly": "每周最后一个交易日",
    "weekly:N": "每周里不晚于星期 N 的最后一个交易日（N 为 1 到 5）；那一周到星期 N 为止都休市时，取这一周的第一个交易日",
    "biweekly": "隔一周的最后一个交易日：每年里有交易日的周从 0 数起，取偶数周",
    "monthly": "每月最后一个交易日",
    "monthly:N": "每月第 N 个交易日（N 为 1 到 15）",
    "quarterly": "每季度最后一个交易日",
    "every:N": "每隔 N 个交易日一次（N 为 2 到 250）：每年的交易日从 0 数起，取序号是 N 的倍数的",
}
_FORM = re.compile(r"^(daily|weekly|biweekly|monthly|quarterly|every)(?::([1-9][0-9]{0,2}))?$")


@dataclass(frozen=True)
class Schedule:
    kind: str
    n: int = 0
    text: str = ""

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        """day 是不是信号日。日历覆盖不到 day 时报 CalendarError，不把「不知道」答成「不是」。"""
        stamp = pd.Timestamp(day).normalize()
        days = calendar.covered(stamp)
        if stamp not in days:
            return False
        if self.kind == "daily":
            return True
        if self.kind == "weekly" and self.n == 5:
            return calendar.is_last_trading_day_of_week(stamp.date())
        if self.kind == "weekly":
            monday = stamp - pd.Timedelta(days=stamp.weekday())
            target = monday + pd.Timedelta(days=self.n - 1)
            if stamp <= target:
                return calendar.is_last_trading_day_until(stamp, target)
            # 过了星期 N：只有「这一周到星期 N 为止都休市，今天是这一周第一个交易日」才算
            return not len(days[(days >= monday) & (days < stamp)])
        if self.kind == "biweekly":
            if calendar.trading_week_of_year(stamp) % 2:
                return False
            return calendar.is_last_trading_day_of_week(stamp.date())
        if self.kind == "monthly" and self.n == 0:
            return calendar.is_last_trading_day_of_month(stamp.date())
        if self.kind == "monthly":
            return len(days[(days >= stamp.replace(day=1)) & (days <= stamp)]) == self.n
        if self.kind == "quarterly":
            return stamp.month % 3 == 0 and calendar.is_last_trading_day_of_month(stamp.date())
        if self.kind == "every":
            return calendar.trading_day_of_year(stamp) % self.n == 0
        raise ValueError(f"未知的信号频率：{self.text}")

    def describe(self) -> str:
        if self.kind == "weekly" and self.n == 5:
            return "每周最后一个交易日"
        if self.kind == "weekly":
            return f"每周不晚于周{'一二三四五'[self.n - 1]}的最后一个交易日"
        if self.kind == "monthly" and self.n:
            return f"每月第 {self.n} 个交易日"
        if self.kind == "every":
            return f"每 {self.n} 个交易日"
        return {"daily": "每个交易日", "biweekly": "隔周的最后一个交易日",
                "monthly": "每月最后一个交易日", "quarterly": "每季度最后一个交易日"}[self.kind]  # fmt: skip


def parse(text: str) -> Schedule:
    """把 weekly:3 这样的写法解析成 Schedule。只认 FORMS 里的写法，多一个空格、少一个数字都报错。"""
    raw = str(text).lower() if isinstance(text, str) else ""
    match = _FORM.match(raw)
    if match:
        name, number = match[1], int(match[2]) if match[2] else None
        if name in ("daily", "biweekly", "quarterly") and number is None:
            return Schedule(name, 0, raw)
        if name == "weekly" and (number is None or 1 <= number <= 5):
            return Schedule("weekly", 5 if number is None else number, raw)
        if name == "monthly" and (number is None or 1 <= number <= 15):
            return Schedule("monthly", number or 0, raw)
        if name == "every" and number is not None and 2 <= number <= 250:
            return Schedule("every", number, raw)
    forms = "；".join(f"{k}（{v}）" for k, v in FORMS.items())
    raise ValueError(f"不认识的调仓频率 {text!r}。可用的写法：{forms}")


def is_signal_day(day: pd.Timestamp, frequency: str) -> bool:
    return parse(frequency).is_signal_day(day)


def signal_days(frequency: str, start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    """[start, end] 之间的信号日。区间超出交易日历、或者判断需要还没公布的开市安排时报 CalendarError。"""
    schedule = parse(frequency)
    calendar.covered(pd.Timestamp(start))
    calendar.covered(pd.Timestamp(end))
    days = calendar.trading_days(pd.Timestamp(start).date(), pd.Timestamp(end).date())
    return [day for day in days if schedule.is_signal_day(day)]


@dataclass
class Preview:
    days: list[pd.Timestamp]  # 能确定的信号日
    undecided: list[pd.Timestamp]  # 要等后面的开市安排公布才能确定的交易日
    known_until: pd.Timestamp  # 交易日历排到哪一天
    cut: bool  # 区间有一部分在日历之外，那一部分没有列


def preview(frequency: str, start: pd.Timestamp, end: pd.Timestamp) -> Preview:
    """给预览用：区间超出日历时不报错，列出能确定的，说明哪些不能确定。

    整个区间都在日历之外时报 CalendarError。
    """
    schedule = parse(frequency)
    first, last = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    known = calendar.load()
    if first > known.max() or last < known.min():
        raise calendar.CalendarError(
            f"交易日历只有 {known.min():%Y-%m-%d} 至 {known.max():%Y-%m-%d}，"
            f"{first:%Y-%m-%d} 至 {last:%Y-%m-%d} 的开市安排还没有，需要更新"
        )
    found = Preview([], [], known.max(), first < known.min() or last > known.max())
    for day in known[(known >= first) & (known <= last)]:
        try:
            if schedule.is_signal_day(day):
                found.days.append(day)
        except calendar.CalendarError:
            found.undecided.append(day)
    return found
