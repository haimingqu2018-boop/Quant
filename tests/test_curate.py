"""清洗层的多数裁决。用例里的数字取自阶段 0 实测到的各来源分歧。"""

import numpy as np
import pandas as pd
import pytest

from quant.data import curate


def _raw(rows):
    """rows: [(来源, 日期, 开, 高, 低, 收, 量)]"""
    frame = pd.DataFrame(rows, columns=["source", "date", "open", "high", "low", "close", "volume"])
    frame["date"] = pd.to_datetime(frame["date"])
    frame["amount"] = np.nan
    frame["symbol"] = "X"
    return frame


def _one(rows, **kwargs):
    out = curate.curate_frames("X", _raw(rows), kwargs.get("trading_days"))
    assert len(out) == 1
    return out.iloc[0]


BAR = ("2026-11-20", 10.0, 10.9, 9.9, 10.5, 1000)


def test_all_sources_agree():
    row = _one([(s, *BAR) for s in ("tdx", "sina", "tencent", "baostock")])
    assert row["status"] == curate.OK
    assert (row["n_sources"], row["n_agree"]) == (4, 4)
    assert row["close"] == 10.5
    assert bool(row["volume_ok"])


def test_one_source_wrong_is_outvoted():
    # 贵州茅台 2003-07-15：通达信的收盘价 23.90，其余三家 23.89
    rows = [
        (s, "2003-07-15", 23.70, 24.19, 23.58, 23.89, 666082)
        for s in ("sina", "tencent", "baostock")
    ]
    rows.append(("tdx", "2003-07-15", 23.70, 24.19, 23.58, 23.90, 663082))
    row = _one(rows)
    assert row["status"] == curate.OK
    assert row["close"] == 23.89
    assert row["n_agree"] == 3
    assert row["volume"] == 666082


def test_two_against_two_is_pending():
    rows = [("tdx", *BAR), ("sina", *BAR)]
    other = ("2026-11-20", 10.0, 10.9, 9.9, 10.7, 1000)
    rows += [("tencent", *other), ("baostock", *other)]
    row = _one(rows)
    assert row["status"] == curate.DISAGREE


def test_two_sources_that_agree_are_enough():
    row = _one([("tdx", *BAR), ("sina", *BAR)])
    assert row["status"] == curate.OK
    assert (row["n_sources"], row["n_agree"]) == (2, 2)


def test_two_sources_that_disagree_are_pending():
    row = _one([("tdx", *BAR), ("sina", "2026-11-20", 10.0, 10.9, 9.9, 10.6, 1000)])
    assert row["status"] == curate.DISAGREE


def test_single_source_is_pending():
    assert _one([("tdx", *BAR)])["status"] == curate.SINGLE_SOURCE


def test_three_way_split_is_pending():
    rows = [(s, "2026-11-20", 10.0, 10.9, 9.9, c, 1000)
            for s, c in (("tdx", 10.5), ("sina", 10.6), ("tencent", 10.7))]  # fmt: skip
    assert _one(rows)["status"] == curate.DISAGREE


def test_agreed_but_self_contradictory_bar_is_suspect():
    # 各来源一致，但最高价低于收盘价：上证指数早年数据里实际存在
    bad = ("1993-02-15", 1544.10, 1536.82, 1499.10, 1536.82, 1000)
    assert _one([(s, *bad) for s in ("tdx", "sina", "baostock")])["status"] == curate.SUSPECT


def test_bar_on_a_non_trading_day_is_pending():
    days = pd.DatetimeIndex(["2026-11-19"])
    row = _one([(s, *BAR) for s in ("tdx", "sina", "baostock")], trading_days=days)
    assert row["status"] == curate.NOT_TRADING_DAY


def _index_rows(coarse, n=25):
    """n 个交易日的指数行情：新浪、BaoStock 给 3 位小数，第三个来源用 coarse 函数降到 2 位。"""
    rows = []
    for i, day in enumerate(pd.bdate_range("2026-10-01", periods=n)):
        o, h, low, c = 3954.565 + i, 3961.067 + i, 3894.473 + i, 3955.129 + i
        for source in ("sina", "baostock"):
            rows.append((source, day, o, h, low, c, 1000))
        rows.append(("tdx", day, coarse(o), coarse(h), coarse(low), coarse(c), 1000))
    return rows


def _truncate(value):
    return int(value * 100 + 1e-6) / 100


@pytest.mark.parametrize("coarse", [lambda v: round(v, 2), _truncate], ids=["四舍五入", "截断"])
def test_fewer_decimals_in_one_source_is_not_a_disagreement(coarse):
    # 通达信的指数价格是截断到 2 位的：3955.129 记为 3955.12，与 3 位小数的来源差 0.009
    out = curate.curate_frames("X", _raw(_index_rows(coarse)), None, "index")
    assert (out["status"] == curate.OK).all()
    assert (out["n_agree"] == 3).all()
    assert out["close"].iloc[0] == 3955.129  # 取小数位多的来源


def test_truncation_counts_as_agreement_only_for_an_index():
    # 证券的价格按报价单位成交，各来源只可能四舍五入。截断成 2 位的数与 3 位小数的来源不算一致：
    # 否则 1.230 到 1.239 都能与 1.23「一致」，第三位小数等于只有一个来源
    as_fund = curate.curate_frames("X", _raw(_index_rows(_truncate)), None, "fund")
    assert (as_fund["status"] == curate.OK).all()  # 两个 3 位小数的来源仍然互相确认
    assert (as_fund["n_agree"] == 2).all()  # 截断的那个来源不计入
    rounded = curate.curate_frames("X", _raw(_index_rows(lambda v: round(v, 2))), None, "fund")
    assert (rounded["n_agree"] == 3).all()


def test_bar_is_taken_from_one_source_not_stitched_together():
    # 分别投票会拼出「最高价低于开盘价」：开盘和最高本来相等，一个保留 3 位、一个保留 2 位
    rows = _index_rows(_truncate)
    day = pd.Timestamp("2026-11-06")
    for source in ("sina", "baostock"):
        rows.append((source, day, 3225.393, 3225.393, 3152.930, 3198.634, 1000))
    rows.append(("tdx", day, 3225.39, 3225.39, 3152.93, 3198.63, 1000))
    out = curate.curate_frames("X", _raw(rows), None)
    row = out[out["date"] == day].iloc[0]
    assert row["status"] == curate.OK
    assert (row["open"], row["high"]) == (3225.393, 3225.393)


def _index_rows_with_last_place_gap(gap):
    """最后一天两个 3 位小数的来源相差 gap（一个截断、一个四舍五入时差 0.001）。"""
    rows = _index_rows(_truncate)
    day = pd.Timestamp("2026-11-06")
    # 沪深300 2018-01-02：BaoStock 4045.208，新浪 4045.209，通达信 4045.21
    rows.append(("baostock", day, 4045.208, 4087.778, 4045.208, 4087.401, 1000))
    rows.append(("sina", day, 4045.208 + gap, 4087.778 + gap, 4045.208 + gap, 4087.401, 1000))
    rows.append(("tdx", day, 4045.21, 4087.78, 4045.21, 4087.40, 1000))
    return rows, day


def test_index_sources_may_differ_in_the_last_place_but_securities_may_not():
    rows, day = _index_rows_with_last_place_gap(0.001)
    as_index = curate.curate_frames("X", _raw(rows), None, "index")
    row = as_index[as_index["date"] == day].iloc[0]
    assert (row["status"], row["n_agree"]) == (curate.OK, 3)
    assert (row["open"], row["close"]) == (4045.208, 4087.401)  # 取优先级靠前的 BaoStock
    # 同样的数字放在基金上：差一个末位就是差一个报价单位，两个来源说的不是同一个价格
    as_fund = curate.curate_frames("X", _raw(rows), None, "fund")
    assert as_fund[as_fund["date"] == day].iloc[0]["status"] == curate.DISAGREE


def test_index_slack_is_exactly_one_unit():
    rows, day = _index_rows_with_last_place_gap(0.002)
    out = curate.curate_frames("X", _raw(rows), None, "index")
    assert out[out["date"] == day].iloc[0]["status"] == curate.DISAGREE


def test_too_few_samples_means_strict_comparison():
    # 只有两天的数据不足以判断来源的小数位，这时不放宽容差
    out = curate.curate_frames("X", _raw(_index_rows(_truncate, n=2)), None)
    assert (out["n_agree"] == 2).all()  # 低精度的来源不计入一致
    assert (out["status"] == curate.OK).all()  # 另外两个来源仍然互相确认


def test_one_cent_difference_is_a_disagreement_when_both_report_cents():
    rows = [("tdx", "2026-11-20", 10.0, 10.9, 9.9, 10.51, 1000),
            ("sina", "2026-11-20", 10.0, 10.9, 9.9, 10.52, 1000)]  # fmt: skip
    assert _one(rows)["status"] == curate.DISAGREE


def test_volume_in_lots_agrees_with_volume_in_shares():
    # 沪深300ETF 2026-11-20：新浪 4541716993，通达信按手存 4541716900，腾讯 4541717000
    rows = [("baostock", *BAR[:5], 4541716993), ("sina", *BAR[:5], 4541716993),
            ("tdx", *BAR[:5], 4541716900), ("tencent", *BAR[:5], 4541717000)]  # fmt: skip
    row = _one(rows)
    assert bool(row["volume_ok"])
    assert row["volume"] == 4541716993


def test_volume_off_by_100x_is_not_confirmed_but_price_still_is():
    rows = [("tdx", *BAR[:5], 100000), ("sina", *BAR[:5], 1000)]
    row = _one(rows)
    assert row["status"] == curate.OK
    assert not bool(row["volume_ok"])


def test_missing_day_in_one_source_does_not_block_the_others():
    rows = [("tdx", *BAR), ("sina", *BAR), ("baostock", *BAR),
            ("tdx", "2026-11-19", 9.0, 9.9, 8.9, 9.5, 500),
            ("sina", "2026-11-19", 9.0, 9.9, 8.9, 9.5, 500)]  # fmt: skip
    out = curate.curate_frames("X", _raw(rows), None)
    assert out["n_sources"].tolist() == [2, 3]
    assert out["status"].tolist() == [curate.OK, curate.OK]


def test_empty_input():
    assert curate.curate_frames("X", _raw([]), None).empty


@pytest.mark.parametrize(
    ("value", "digits"), [(10.0, 0), (10.5, 1), (10.51, 2), (4.018, 3), (111.0481, 4), (1485.75, 2)]
)
def test_count_decimals(value, digits):
    assert curate.count_decimals(np.array([value]))[0] == digits
