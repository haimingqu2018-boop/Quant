"""除权除息事件的三来源核对与复权因子。数字取自 2026-11-21 实际取到的记录。"""

import pandas as pd
import pytest

from quant.data import actions
from quant.data.sources import tdx_xdxr, web

FIRST = pd.Timestamp("2012-05-28")


def _xdxr(rows):
    """rows: [(日期, 类别, 每份现金, 拆分比例)]"""
    return pd.DataFrame(
        [
            {"ex_date": pd.Timestamp(d), "category": c, "cash_per_share": cash, "bonus_ratio": 0.0,
             "rights_ratio": 0.0, "split_ratio": ratio}
            for d, c, cash, ratio in rows
        ],
        columns=tdx_xdxr.COLUMNS,
    )  # fmt: skip


def _preclose(rows):
    """rows: [(日期, 收盘, 前收盘)]"""
    return pd.DataFrame([{"date": pd.Timestamp(d), "close": c, "preclose": p} for d, c, p in rows])


def _sina(rows):
    return pd.DataFrame(
        [{"ex_date": pd.Timestamp(d), "cash_per_share": c} for d, c in rows],
        columns=["ex_date", "cash_per_share"],
    )


# 沪深300ETF 2026-01-19 每份分红 0.123：前一日收盘 4.859，除息日前收盘价 4.736
DIVIDEND_PRECLOSE = [("2026-01-16", 4.859, 4.850), ("2026-01-19", 4.760, 4.736)]


def test_dividend_confirmed_by_all_three_sources():
    out = actions.build_actions(
        "510300.SH", FIRST,
        _xdxr([("2026-01-19", "dividend", 0.123, 1.0)]),
        _preclose(DIVIDEND_PRECLOSE),
        _sina([("2026-01-19", 0.123)]),
    )  # fmt: skip
    assert len(out) == 1
    row = out.iloc[0]
    assert row["status"] == actions.OK
    assert row["cash_per_share"] == 0.123
    assert row["split_ratio"] == 1.0
    assert row["sources"] == "tdx_xdxr,baostock_preclose,sina_dividend"


def test_split_confirmed_by_preclose():
    # 纳指ETF 2022-01-14 一拆五：前一日收盘 5.192，当日前收盘价 1.038
    out = actions.build_actions(
        "513100.SH", FIRST,
        _xdxr([("2022-01-14", "split", 0.0, 5.0)]),
        _preclose([("2022-01-13", 5.192, 5.2), ("2022-01-14", 1.05, 1.038)]),
        _sina([]),
    )  # fmt: skip
    row = out.iloc[0]
    assert row["status"] == actions.OK
    assert row["split_ratio"] == 5.0
    assert row["cash_per_share"] == 0.0


def test_consolidation_with_fractional_ratio():
    # 中证500ETF 2015-04-15 份额合并，比例 0.280325：2.243 → 8.001
    out = actions.build_actions(
        "510500.SH", FIRST,
        _xdxr([("2015-04-15", "split", 0.0, 0.280325)]),
        _preclose([("2015-04-14", 2.243, 2.2), ("2015-04-15", 8.1, 8.001)]),
        None,
    )  # fmt: skip
    assert out.iloc[0]["status"] == actions.OK


def test_event_seen_only_by_tdx_is_pending():
    out = actions.build_actions(
        "X", FIRST, _xdxr([("2026-01-19", "dividend", 0.123, 1.0)]),
        _preclose([("2026-01-16", 4.859, 4.85), ("2026-01-19", 4.86, 4.859)]), _sina([]),
    )  # fmt: skip
    assert out.iloc[0]["status"] == actions.PENDING
    assert "找不到对应的跳变" in out.iloc[0]["note"]


def test_amount_mismatch_is_pending():
    out = actions.build_actions(
        "X", FIRST, _xdxr([("2026-01-19", "dividend", 0.200, 1.0)]),
        _preclose(DIVIDEND_PRECLOSE), _sina([("2026-01-19", 0.123)]),
    )  # fmt: skip
    row = out.iloc[0]
    assert row["status"] == actions.PENDING
    assert "不符" in row["note"] and "新浪记录的分红为 0.123" in row["note"]


def test_jump_that_tdx_missed_is_recovered_from_the_other_two():
    out = actions.build_actions(
        "X", FIRST, _xdxr([]), _preclose(DIVIDEND_PRECLOSE), _sina([("2026-01-19", 0.123)])
    )
    row = out.iloc[0]
    assert row["status"] == actions.OK
    assert row["cash_per_share"] == 0.123
    assert row["sources"] == "baostock_preclose,sina_dividend"


def test_unexplained_jump_is_pending():
    out = actions.build_actions("X", FIRST, _xdxr([]), _preclose(DIVIDEND_PRECLOSE), _sina([]))
    row = out.iloc[0]
    assert row["status"] == actions.PENDING
    assert row["split_ratio"] == pytest.approx(4.859 / 4.736)


def test_dividend_seen_only_by_sina_is_pending():
    quiet = _preclose([("2026-01-16", 4.859, 4.85), ("2026-01-19", 4.86, 4.859)])
    out = actions.build_actions("X", FIRST, _xdxr([]), quiet, _sina([("2026-01-19", 0.123)]))
    assert out.iloc[0]["status"] == actions.PENDING


def test_tdx_alone_cannot_confirm_when_other_sources_are_unavailable():
    out = actions.build_actions(
        "X", FIRST, _xdxr([("2026-01-19", "dividend", 0.123, 1.0)]), None, None
    )
    assert out.iloc[0]["status"] == actions.PENDING


def test_events_before_first_bar_are_ignored():
    # 创业板ETF 的通达信记录里有一条上市前的份额折算
    out = actions.build_actions(
        "159915.SZ", pd.Timestamp("2011-12-09"),
        _xdxr([("2011-12-02", "split", 0.0, 1.145588)]),
        _preclose([("2011-12-09", 0.797, 0.8), ("2011-12-12", 0.8, 0.797)]), _sina([]),
    )  # fmt: skip
    assert out.empty


def test_no_events_anywhere():
    quiet = _preclose([("2026-01-16", 4.859, 4.85), ("2026-01-19", 4.86, 4.859)])
    assert actions.build_actions("X", FIRST, _xdxr([]), quiet, _sina([])).empty


def test_rights_issue_is_not_supported():
    xdxr = _xdxr([("2026-01-19", "dividend", 0.0, 1.0)])
    xdxr["rights_ratio"] = 0.3
    out = actions.build_actions("X", FIRST, xdxr, _preclose(DIVIDEND_PRECLOSE), None)
    assert out.iloc[0]["status"] == actions.PENDING
    assert "配股" in out.iloc[0]["note"]


# ---- 复权因子


def _close(values, start="2026-01-15"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)))


def _events(rows):
    return pd.DataFrame(
        [{"ex_date": pd.Timestamp(d), "cash_per_share": c, "split_ratio": r} for d, c, r in rows]
    )


def test_factor_is_one_without_events():
    close = _close([1.0, 1.1, 1.2])
    assert actions.total_return_factor(close, _events([])).tolist() == [1.0, 1.0, 1.0]


def test_factor_makes_a_pure_split_invisible():
    close = _close([5.0, 5.2, 1.04, 1.05])  # 第三天一拆五，价格本身没变
    events = _events([(close.index[2], 0.0, 5.0)])
    adjusted = close * actions.total_return_factor(close, events)
    assert adjusted.pct_change().iloc[2] == pytest.approx(0.0)
    assert adjusted.iloc[3] / adjusted.iloc[2] == pytest.approx(1.05 / 1.04)


def test_factor_adds_back_the_dividend():
    close = _close([4.85, 4.859, 4.736])  # 除息日收盘恰好等于除息参考价
    events = _events([(close.index[2], 0.123, 1.0)])
    adjusted = close * actions.total_return_factor(close, events)
    assert adjusted.pct_change().iloc[2] == pytest.approx(0.0)


def test_factor_applies_event_on_next_available_bar():
    close = _close([4.859, 4.736], start="2026-01-16")  # 周五、下周一
    weekend = close.index[1] - pd.Timedelta(days=1)  # 事件日落在没有行情的日子
    factor = actions.total_return_factor(close, _events([(weekend, 0.123, 1.0)]))
    assert factor.iloc[1] == pytest.approx(4.859 / 4.736)


# ---- 各来源返回内容的解析


def test_parse_tdx_xdxr_units_and_filtering():
    rows = [
        {"year": 2026, "month": 1, "day": 19, "category": 1, "fenhong": 1.23, "peigujia": 0.0,
         "songzhuangu": 0.0, "peigu": 0.0, "suogu": None},
        {"year": 2022, "month": 1, "day": 14, "category": 11, "fenhong": None, "peigujia": None,
         "songzhuangu": None, "peigu": None, "suogu": 5.0},
        {"year": 2026, "month": 5, "day": 28, "category": 5, "fenhong": None, "suogu": None},
    ]  # fmt: skip
    out = tdx_xdxr.parse(rows)
    assert out["category"].tolist() == ["split", "dividend"]  # 股本变化被去掉，按日期排序
    assert out.iloc[1]["cash_per_share"] == pytest.approx(0.123)  # 每 10 份 1.23 元
    assert out.iloc[0]["split_ratio"] == 5.0


def test_parse_tdx_xdxr_empty():
    assert tdx_xdxr.parse(None).empty
    assert list(tdx_xdxr.parse([]).columns) == tdx_xdxr.COLUMNS


def test_parse_sina_dividend_takes_differences_of_cumulative():
    raw = pd.DataFrame({"日期": ["2025-06-18", "2026-01-19", "2015-04-15"],
                        "累计分红": [0.757, 0.880, 0.0]})  # fmt: skip
    out = web.parse_fund_dividend(raw)
    assert out["ex_date"].dt.strftime("%Y-%m-%d").tolist() == ["2025-06-18", "2026-01-19"]
    assert out["cash_per_share"].tolist() == pytest.approx([0.757, 0.123])


def _merge_after_suspension(bar_days):
    # 中证1000ETF 2022-09-05 份额合并，比例 0.36555。9 月 2 日停牌，
    # 复牌日的前收盘价 2.711 按停牌日净值定，与 0.982 ÷ 0.36555 = 2.6864 差约 0.9%
    days = pd.DatetimeIndex(["2022-09-01", "2022-09-02", "2022-09-05"])
    return actions.build_actions(
        "512100.SH", FIRST,
        _xdxr([("2022-09-05", "split", 0.0, 0.36555)]),
        _preclose([("2022-09-01", 0.982, 0.988), ("2022-09-05", 2.713, 2.711)]),
        _sina([]), days, bar_days,
    )  # fmt: skip


def test_split_after_a_suspended_day_is_confirmed_with_the_tdx_ratio():
    out = _merge_after_suspension(pd.DatetimeIndex(["2022-09-01", "2022-09-05"]))
    assert len(out) == 1
    row = out.iloc[0]
    assert row["status"] == actions.OK
    assert row["split_ratio"] == 0.36555
    assert "停牌" in row["note"]


def test_a_gap_in_one_source_is_not_taken_for_a_suspension():
    # 别的来源在 9 月 2 日有行情：那就不是停牌，只是这个来源缺了一行，不能放宽比较
    every_day = pd.DatetimeIndex(["2022-09-01", "2022-09-02", "2022-09-05"])
    assert (_merge_after_suspension(every_day)["status"] == actions.PENDING).all()
    # 不知道各来源哪些天有行情时，同样不放宽
    assert (_merge_after_suspension(None)["status"] == actions.PENDING).all()


def test_tdx_event_is_paired_only_with_the_first_bar_on_or_after_its_date():
    # 通达信说 1 月 6 日除息，那天有行情却没有跳变；真正的跳变在两周后。两者说的不是同一天，
    # 不能互相确认：通达信那条待查，跳变那天另记一条待查
    days = pd.bdate_range("2026-01-05", periods=12)
    rows = [(d, 2.0, 2.0) for d in days[:10]] + [(days[10], 1.95, 1.95), (days[11], 1.95, 1.95)]
    out = actions.build_actions(
        "X", FIRST, _xdxr([(days[1], "dividend", 0.05, 1.0)]), _preclose(rows), None, days
    )
    assert out["ex_date"].tolist() == [days[1], days[10]]
    assert (out["status"] == actions.PENDING).all()
    assert "找不到对应的跳变" in out.iloc[0]["note"]


def test_tdx_event_on_a_suspended_day_pairs_with_the_resumption_bar():
    # 除息日当天没有行情：与之后第一根行情配对
    rows = [("2026-01-16", 4.859, 4.850), ("2026-01-20", 4.760, 4.736)]
    out = actions.build_actions(
        "X", FIRST, _xdxr([("2026-01-19", "dividend", 0.123, 1.0)]), _preclose(rows),
        _sina([("2026-01-19", 0.123)]),
    )  # fmt: skip
    assert len(out) == 1 and out.iloc[0]["status"] == actions.OK
    assert out.iloc[0]["ex_date"] == pd.Timestamp("2026-01-19")


def test_same_mismatch_without_a_suspension_stays_pending():
    days = pd.DatetimeIndex(["2022-09-01", "2022-09-02"])
    out = actions.build_actions(
        "X", FIRST,
        _xdxr([("2022-09-02", "split", 0.0, 0.36555)]),
        _preclose([("2022-09-01", 0.982, 0.988), ("2022-09-02", 2.713, 2.711)]),
        _sina([]), days,
    )  # fmt: skip
    assert (out["status"] == actions.PENDING).all()
