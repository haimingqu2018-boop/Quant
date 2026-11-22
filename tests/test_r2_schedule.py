"""调仓频率：日历形态、日历变动、命令行预览。"""

from __future__ import annotations

import pandas as pd
import pytest
from conftest import make_bars, make_costs, make_market, make_universe
from typer.testing import CliRunner

from quant.data import calendar
from quant.ops.cli import app
from quant.paper import ledger
from quant.strategy import schedule

runner = CliRunner()


def _signal(frequency, start, end):
    return schedule.signal_days(frequency, pd.Timestamp(start), pd.Timestamp(end))


# ------------------------------------------------------------ S1：日历覆盖不到的日子


def test_s1a_day_beyond_calendar_is_an_error_not_a_quiet_no(write_calendar):
    """升级前：weekly / monthly 问到日历之后的日子会报 CalendarError（「需要更新」）。

    现在 Schedule.is_signal_day 先问 is_trading_day，日历之外的日子一律回答 False。
    """
    write_calendar(pd.bdate_range("2026-01-01", "2026-12-31"))
    for frequency in ("weekly", "monthly", "biweekly", "quarterly", "weekly:3", "every:5"):
        with pytest.raises(calendar.CalendarError):
            schedule.is_signal_day(
                pd.Timestamp("2027-01-08"), frequency
            )  # 周五，日历只到 2026 年底


def test_s1b_schedule_preview_says_so_when_the_range_runs_past_the_calendar(write_calendar):
    """quant schedule 的默认区间是「今天起 60 天」，11 月以后必然跨年；日历只排到年底。

    现在：跨出去的部分悄悄没有信号日，表头写「共 N 个信号日」，看不出 1 月是「没有」还是「不知道」。
    """
    write_calendar(pd.bdate_range("2026-01-01", "2026-12-31"))
    shown = runner.invoke(
        app, ["schedule", "--frequency", "weekly", "--from", "2027-02-01", "--to", "2027-03-31"]
    )
    assert shown.exit_code != 0 or "日历" in shown.output, shown.output


def test_s1c_schedule_preview_survives_a_year_end_that_needs_next_years_calendar(write_calendar):
    """12 月 31 日是周三的年份（2025）：weekly 在这一天需要下一年的日历，会抛 CalendarError。

    quant schedule 因此整条命令失败，连 12 月里早就能确定的信号日都不列。
    应当：列出能确定的，把不能确定的那一天标出来。
    """
    write_calendar(pd.bdate_range("2025-01-01", "2025-12-31"))
    shown = runner.invoke(
        app, ["schedule", "--frequency", "weekly", "--from", "2025-12-01", "--to", "2026-01-31"]
    )
    assert shown.exit_code == 0, shown.output
    for day in ("2025-12-05", "2025-12-12", "2025-12-19", "2025-12-26"):
        assert day in shown.output


# ------------------------------------------------------------ S2：biweekly 遇到整周休市


def test_s2_biweekly_does_not_skip_four_weeks_when_its_week_is_fully_closed(write_calendar):
    """2024 年春节那一周（2 月 12 至 16 日）整周休市，按 1990-01-01 起算正好是偶数周。

    现在：2 月 2 日之后的下一个信号日是 3 月 1 日，相隔 28 天；「隔周」变成了「隔四周」。
    （只用到日历，没有用任何行情。）
    """
    closed = pd.to_datetime(["2024-01-01", "2024-02-12", "2024-02-13", "2024-02-14",
                             "2024-02-15", "2024-02-16"])  # fmt: skip
    write_calendar(pd.bdate_range("2024-01-01", "2024-12-31").difference(closed))
    days = _signal("biweekly", "2024-01-15", "2024-03-15")
    gaps = [(b - a).days for a, b in zip(days, days[1:], strict=False)]
    assert max(gaps) <= 21, [f"{d:%m-%d}" for d in days]


# ------------------------------------------------------------ S3：已公布的开市安排后来变了


def test_s3_replay_survives_a_change_in_the_announced_calendar(write_calendar):
    """「本月剩余的开市安排」是事先公布的，但公布之后可能变（2020-01-31 临时休市就是这样）。

    1 月 28 日处理时，日历里 29、30 日还开市，所以 28 日不是 monthly 的信号日，日志里没有信号。
    之后交易所宣布 29、30 日休市，日历更新。重放时 28 日变成了当月最后一个交易日，
    重算出一个日志里没有的信号，account-verify 报不一致，账户停住。
    应当：某天是不是信号日，以当时的判断为准（记进日志），重放不重新判断。
    """
    before = pd.bdate_range("2026-01-01", "2026-12-31")
    write_calendar(before)
    days = pd.bdate_range("2026-01-05", "2026-01-28")
    up = make_bars({d: (2.0 * 1.01**i,) * 2 for i, d in enumerate(days)})
    flat = make_bars({d: (2.0, 2.0) for d in days})
    market = make_market({"A": up, "B": flat}, days=before)
    config = ledger.AccountConfig(
        "acct",
        ledger.PAPER,
        50000.0,
        "2026-01-19",
        {"lookback": 5, "top_k": 1, "frequency": "monthly"},
    )
    ledger.create_account(config, make_universe("A", "B"), make_costs())
    ledger.advance("acct", pd.Timestamp("2026-01-28"), market)
    assert ledger.verify("acct", market) == []
    assert ledger.read_journal("acct")[-1]["record"]["signal"] is None

    after = before.difference(pd.to_datetime(["2026-01-29", "2026-01-30"]))
    write_calendar(after)
    market = make_market({"A": up, "B": flat}, days=after)
    assert ledger.verify("acct", market) == []


def test_s3b_every_n_keeps_its_days_when_an_old_calendar_day_is_corrected(write_calendar):
    """every:N 用的是「在整个日历里的序号」。日历里任何一个更早的日子被增删，之后所有日子的序号都变，
    信号日整体平移。往后追加新的一年不影响（那一半没有问题），但历史上的任何更正都会。
    """
    full = pd.bdate_range("2025-01-01", "2026-12-31")
    write_calendar(full)
    first = _signal("every:5", "2026-04-01", "2026-04-30")
    write_calendar(full.append(pd.bdate_range("2027-01-01", "2027-12-31")))
    assert _signal("every:5", "2026-04-01", "2026-04-30") == first  # 追加：不变
    write_calendar(full.difference(pd.to_datetime(["2025-01-01"])))  # 更正：元旦本来就不该是交易日
    assert _signal("every:5", "2026-04-01", "2026-04-30") == first


# ------------------------------------------------------------ S6：weekly 与 biweekly 对「一周」的范围不一致


def test_s6_biweekly_days_are_a_subset_of_weekly_days(write_calendar):
    """weekly 只看到周五（monday + 4 天），biweekly 走 is_last_trading_day_of_week、看到周日。
    日历里出现周末的交易日时（升级前的 weekly 也看到周日）：weekly 落在周五，biweekly 落在周六，
    周六那天对 weekly 永远不是信号日。A 股目前没有周末交易日，所以只是一处不一致。
    """
    days = pd.bdate_range("2026-01-01", "2026-12-31").append(
        pd.to_datetime(["2026-04-11"])
    )  # 偶数周的周六
    write_calendar(days)
    weekly = set(_signal("weekly", "2026-04-01", "2026-04-30"))
    biweekly = set(_signal("biweekly", "2026-04-01", "2026-04-30"))
    assert biweekly <= weekly, sorted(f"{d:%m-%d}" for d in biweekly - weekly)


# ------------------------------------------------------------ S5：写法的宽严


@pytest.mark.parametrize(
    "text", ["weekly:", "monthly:", "daily:", "weekly: 3", "weekly:+3", "every:1_0"]
)
def test_s5_sloppy_forms_are_refused(text):
    """冒号后面是空的、带空格、带正号、带下划线的写法现在都被接受（int() 的宽容），并原样写进账户配置。
    「weekly:」多半是漏敲了数字，被当成 weekly（周五）而不是报错。
    """
    with pytest.raises(ValueError, match="可用的写法"):
        schedule.parse(text)


# ------------------------------------------------------------ S4：weekly:N 整段休市的那一周


def test_s4_weekly_n_still_trades_in_a_week_that_opens_late(write_calendar):
    """2026 年国庆：10 月 1 日（周四）至 7 日（周三）休市，8、9 日开市。

    weekly:3 在 10 月 5 日那一周没有「不晚于周三」的交易日，于是整周没有信号：
    9 月 30 日之后要等到 10 月 14 日。规格写的就是这样，这里是对规格的异议：
    那一周明明有交易日，应当落在这一周的第一个交易日（或上一周的最后一个）。
    """
    closed = pd.bdate_range("2026-10-01", "2026-10-07")
    write_calendar(pd.bdate_range("2026-01-01", "2026-12-31").difference(closed))
    days = [f"{d:%m-%d}" for d in _signal("weekly:3", "2026-09-28", "2026-10-16")]
    assert len(days) == 3, days  # 三个有交易日的周，各一个信号日
