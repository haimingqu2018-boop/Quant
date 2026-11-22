"""调仓频率：哪些交易日是信号日。

所有频率都只用到当天及以前的交易日历，加上交易所已经公布的本周、本月剩余的开市安排；
同一天无论什么时候去问、无论账户哪天建立，答案都相同。写法见 FORMS。
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from quant.data import calendar

FORMS = {
    "daily": "每个交易日",
    "weekly": "每周最后一个交易日",
    "weekly:N": "每周里不晚于星期 N 的最后一个交易日（N 为 1 到 5；周三休市时 weekly:3 落在周二）",
    "biweekly": "隔一周的最后一个交易日（哪一周算数由固定起点决定，与账户建立时间无关）",
    "monthly": "每月最后一个交易日",
    "monthly:N": "每月第 N 个交易日（N 为 1 到 15）",
    "quarterly": "每季度最后一个交易日",
    "every:N": "每隔 N 个交易日一次（N ≥ 2，按交易日在日历里的序号计）",
}
_EPOCH = pd.Timestamp("1990-01-01")  # 周一。biweekly 从这一周开始数


@dataclass(frozen=True)
class Schedule:
    kind: str
    n: int = 0
    text: str = ""

    def is_signal_day(self, day: pd.Timestamp) -> bool:
        stamp = pd.Timestamp(day).normalize()
        if not calendar.is_trading_day(stamp.date()):
            return False
        if self.kind == "daily":
            return True
        if self.kind == "weekly":
            monday = stamp - pd.Timedelta(days=stamp.weekday())
            if stamp.weekday() > self.n - 1:
                return False
            return calendar.is_last_trading_day_until(stamp, monday + pd.Timedelta(days=self.n - 1))
        if self.kind == "biweekly":
            monday = stamp - pd.Timedelta(days=stamp.weekday())
            if ((monday - _EPOCH).days // 7) % 2:
                return False
            return calendar.is_last_trading_day_of_week(stamp.date())
        if self.kind == "monthly" and self.n == 0:
            return calendar.is_last_trading_day_of_month(stamp.date())
        if self.kind == "monthly":
            days = calendar.trading_days(stamp.replace(day=1).date(), stamp.date())
            return len(days) == self.n
        if self.kind == "quarterly":
            return stamp.month % 3 == 0 and calendar.is_last_trading_day_of_month(stamp.date())
        if self.kind == "every":
            return calendar.trading_day_index(stamp) % self.n == 0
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
    """把 weekly:3 这样的写法解析成 Schedule；写错时说明可用的写法。"""
    raw = str(text).strip().lower()
    name, _, argument = raw.partition(":")
    try:
        number = int(argument) if argument else None
    except ValueError:
        number = -1
    plain = {"daily": 0, "biweekly": 0, "quarterly": 0}
    if name in plain and number is None:
        return Schedule(name, 0, raw)
    if name == "weekly" and (number is None or 1 <= number <= 5):
        return Schedule("weekly", 5 if number is None else number, raw)
    if name == "monthly" and (number is None or 1 <= number <= 15):
        return Schedule("monthly", number or 0, raw)
    if name == "every" and number is not None and number >= 2:
        return Schedule("every", number, raw)
    forms = "；".join(f"{k}（{v}）" for k, v in FORMS.items())
    raise ValueError(f"不认识的调仓频率 {text!r}。可用的写法：{forms}")


def is_signal_day(day: pd.Timestamp, frequency: str) -> bool:
    return parse(frequency).is_signal_day(day)


def signal_days(frequency: str, start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    """[start, end] 之间的信号日。"""
    schedule = parse(frequency)
    days = calendar.trading_days(pd.Timestamp(start).date(), pd.Timestamp(end).date())
    return [day for day in days if schedule.is_signal_day(day)]
