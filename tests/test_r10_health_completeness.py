"""数据源完整度的分母：日历上的交易日，不是工作日。

第 10 轮第一次真实端到端实测到的误报：`quant data-health` 三个来源一律 0.0%、
fetch 阶段 `sources_unhealthy=3`，而当天数据其实是齐的
（`runs\\daily\\20261124_143914.json` 的 validate 阶段三条"数据完整度 0.0%（低于 95%）"）。
原因在分母：回看窗口用的是 `pd.bdate_range`，国庆、春节这些开了盘没有行情的日子被算成
"该有行情的日子"，于是每个标的都"缺 7 天"，没有一个能达到 95%。

一条常年误报的提醒等于没有提醒——它教会人的是忽略这一行，而不是去查数据源。
"""

from __future__ import annotations

from datetime import date

import pandas as pd

from quant.data import calendar, health, store
from quant.data.schema import finalize_daily

SYMBOLS = ["510300.SH", "510500.SH"]
END = date(2026, 11, 24)  # 回看窗口 2026-09-25 起，正好把 10 月初的假期装进去


def _write(source: str, symbol: str, days) -> None:
    """给某个来源写一份只有开高低收量的日线，日期就是 days 里那些天。"""
    table = pd.DataFrame(
        {
            "date": pd.DatetimeIndex(days),
            "open": 1.0,
            "high": 1.1,
            "low": 0.9,
            "close": 1.05,
            "volume": 1e6,
        }
    )
    store.write_daily(finalize_daily(table, symbol, source), source, symbol)


def _日历(write_calendar, 假期起: str, 假期止: str) -> pd.DatetimeIndex:
    """工作日减去一段连续假期——这就是真实世界里让分母算错的那几天。"""
    days = pd.bdate_range("2026-09-01", "2026-11-30")
    return write_calendar(days.difference(pd.date_range(假期起, 假期止)))


def test_有源给全部交易日但今天还没收盘时算完整(write_calendar):
    """收盘前跑：今天那一行还没到，其余交易日一行不缺——这就是完整，不该报 0%。"""
    days = _日历(write_calendar, "2026-10-01", "2026-10-07")
    已有 = days[days < pd.Timestamp(END)]
    for symbol in SYMBOLS:
        _write("tdx", symbol, 已有)

    h = health.check_source_health("tdx", SYMBOLS, END)
    assert h.completeness == 1.0, f"缺的只有今天这一行，却报完整度 {h.completeness:.1%}"
    assert h.problem_symbols == []
    assert h.staleness_days == 1, "最后一行在昨天，新鲜度该是 1 天"


def test_真的漏了五个交易日时仍然报出来(write_calendar):
    """改的是分母，不是把检查关掉：一个源停更五天，照样要落到 95% 以下。"""
    days = _日历(write_calendar, "2026-10-01", "2026-10-07")
    已有 = days[days < pd.Timestamp(END)]
    for symbol in SYMBOLS:
        _write("tdx", symbol, 已有[:-5])

    h = health.check_source_health("tdx", SYMBOLS, END)
    assert h.completeness < 0.95, "停更五天却被判完整，这项检查就白做了"
    assert sorted(h.problem_symbols) == sorted(SYMBOLS)


def test_只有一个标的漏行时完整率是达标标的占比(write_calendar):
    """完整率的口径：达标标的 ÷ 全部标的。一只停摆、一只正常，就是 1/2。"""
    days = _日历(write_calendar, "2026-10-01", "2026-10-07")
    已有 = days[days < pd.Timestamp(END)]
    _write("tdx", SYMBOLS[0], 已有)
    _write("tdx", SYMBOLS[1], 已有[:-9])

    h = health.check_source_health("tdx", SYMBOLS, END)
    assert h.problem_symbols == [SYMBOLS[1]]
    assert h.completeness == 0.5


def test_日历覆盖不到窗口时分母退回工作日(write_calendar):
    """日历只到 10 月底，却问 12 月的窗口：这项检查不该因此抛异常或整项消失。"""
    days = pd.bdate_range("2026-01-01", "2026-10-31")
    write_calendar(days)
    起 = date(2026, 10, 1)
    止 = date(2026, 12, 20)
    try:
        calendar.require_covered(止)
        covered = True
    except calendar.CalendarError:
        covered = False
    assert not covered, "这条用例的前提就是日历覆盖不到"

    分母 = health.expected_trading_days(起, 止)
    assert 分母 == set(pd.bdate_range(起, 止).date), "日历不够时应退回工作日，而不是给一个空集"
    assert health.check_source_health("tdx", SYMBOLS, 止).completeness == 0.0
