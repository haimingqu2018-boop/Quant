"""不联网的测试：解析、单位换算、校验、落盘、核对。

用到的行情数字是 2026-11-21 从各来源实际取到的 2026-11-20 收盘数据。
"""

import struct

import pandas as pd
import pytest

from quant.data import compare, store
from quant.data.schema import DAILY_COLUMNS, finalize_daily, quality_summary, suspect_rows
from quant.data.sources import tdx_package, web


def _day_record(day, o, h, low, c, amount, volume, flag=65536):
    return struct.pack("<IIIIIfII", day, o, h, low, c, amount, volume, flag)


# ---- 通达信日线包：各品种的价格、成交量单位各不相同


def test_tdx_stock_units():
    data = _day_record(20261120, 145089, 148909, 142390, 148575, 9796312064.0, 6722940)
    row = tdx_package.parse_day(data, "stock").iloc[0]
    assert row["date"] == pd.Timestamp("2026-11-20")
    assert (row["open"], row["high"], row["low"], row["close"]) == (
        1450.89,
        1489.09,
        1423.9,
        1485.75,
    )
    assert row["volume"] == 6722940  # 股，与新浪一致


# 沪深300ETF 在日线包里相邻两天的原始记录：前一天成交量字段就是份数，
# 后一天成交 45.4 亿份，超过 32 位上限，包里改存手并在标记字段做了记号
_ETF_NORMAL_DAY = (20261119, 4046, 4072, 4013, 4060, 11293465600.0, 2790941681, 65536)
_ETF_OVERFLOW_DAY = (20261120, 4014, 4035, 3970, 4018, 18175531008.0, 45417169, 3278110813)


def test_tdx_fund_units_on_a_normal_day():
    row = tdx_package.parse_day(_day_record(*_ETF_NORMAL_DAY), "fund").iloc[0]
    assert (row["open"], row["close"]) == (4.046, 4.06)
    assert row["volume"] == 2790941681


def test_tdx_fund_volume_stored_in_lots_when_it_overflows_32_bits():
    row = tdx_package.parse_day(_day_record(*_ETF_OVERFLOW_DAY), "fund").iloc[0]
    assert (row["open"], row["close"]) == (4.014, 4.018)
    assert row["volume"] == 4541716900  # 新浪为 4541716993


def test_tdx_mixed_units_within_one_file():
    data = _day_record(*_ETF_NORMAL_DAY) + _day_record(*_ETF_OVERFLOW_DAY)
    volumes = tdx_package.parse_day(data, "fund")["volume"].tolist()
    assert volumes == [2790941681, 4541716900]


def test_tdx_cbond_units():
    data = _day_record(20261120, 1110400, 1112140, 1107260, 1110480, 1323840256.0, 1193366)
    row = tdx_package.parse_day(data, "cbond").iloc[0]
    assert (row["open"], row["close"]) == (111.04, 111.048)
    assert row["volume"] == 11933660  # 张，与新浪一致


def test_tdx_ignores_trailing_partial_record():
    data = _day_record(20261120, 100, 110, 90, 105, 1.0, 1) + b"\x00" * 7
    assert len(tdx_package.parse_day(data, "stock")) == 1


# ---- 新浪、腾讯返回内容的解析


def test_parse_sina():
    payload = [
        {"day": "2026-11-20", "open": "4.014", "high": "4.035", "low": "3.970",
         "close": "4.018", "volume": "4541716993"},
    ]  # fmt: skip
    frame = finalize_daily(web.parse_sina(payload), "510300.SH", "sina")
    assert list(frame.columns) == DAILY_COLUMNS
    assert frame.loc[0, "close"] == 4.018
    assert frame.loc[0, "volume"] == 4541716993
    assert pd.isna(frame.loc[0, "amount"])


def test_parse_sina_empty_is_an_error():
    with pytest.raises(LookupError):
        web.parse_sina(None)


def test_parse_tencent_column_order_and_lot_size():
    # 腾讯的列顺序是 日期、开、收、高、低、量（手），容易和 开高低收 弄混
    payload = {"data": {"sh113052": {"day": [
        ["2026-11-20", "111.040", "111.048", "111.214", "110.726", "1193366.000"],
    ]}}}  # fmt: skip
    frame = finalize_daily(web.parse_tencent(payload, "sh113052", "cbond"), "113052.SH", "tencent")
    row = frame.iloc[0]
    assert (row["open"], row["high"], row["low"], row["close"]) == (
        111.04,
        111.214,
        110.726,
        111.048,
    )
    assert row["volume"] == 11933660  # 可转债 1 手 = 10 张


def test_parse_tencent_unknown_symbol():
    # 请求不存在的代码时，腾讯的 data 是空列表而不是字典
    with pytest.raises(LookupError):
        web.parse_tencent({"code": 0, "data": []}, "sh999999", "stock")


# ---- 校验


def _frame(**overrides):
    base = {"date": ["2026-11-19", "2026-11-20"], "open": [10.0, 10.5], "high": [10.6, 10.9],
            "low": [9.9, 10.4], "close": [10.5, 10.8], "volume": [1000, 2000]}  # fmt: skip
    base.update(overrides)
    return pd.DataFrame(base)


def test_finalize_sorts_and_filters_range():
    frame = _frame(date=["2026-11-20", "2026-11-19"])
    out = finalize_daily(frame, "X", "s", start=pd.Timestamp("2026-11-20").date())
    assert out["date"].tolist() == [pd.Timestamp("2026-11-20")]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"date": ["2026-11-20", "2026-11-20"]}, "重复日期"),
        ({"date": ["2026-11-20", "不是日期"]}, "无法解析"),
    ],
)
def test_finalize_rejects_structurally_broken_data(overrides, expected):
    with pytest.raises(ValueError, match=expected):
        finalize_daily(_frame(**overrides), "X", "s")


def test_finalize_rejects_empty():
    with pytest.raises(ValueError, match="没有数据"):
        finalize_daily(_frame().iloc[0:0], "X", "s")


@pytest.mark.parametrize(
    ("overrides", "category"),
    [
        ({"close": [10.5, None]}, "价格为空"),
        ({"low": [9.9, 0.0]}, "价格非正"),
        ({"high": [10.6, 10.7]}, "高低价矛盾"),  # 最高价低于收盘价
        ({"low": [9.9, 10.6]}, "高低价矛盾"),  # 最低价高于开盘价
        ({"volume": [1000, -1]}, "成交量为负"),
    ],
)
def test_suspect_rows_are_kept_and_counted(overrides, category):
    # 数据源自身的质量问题照实保存，只做标记，留给多来源比对裁决
    out = finalize_daily(_frame(**overrides), "X", "s")
    assert len(out) == 2
    assert quality_summary(out)[category] == 1
    assert suspect_rows(out).tolist() == [False, True]


def test_clean_data_has_no_suspect_rows():
    out = finalize_daily(_frame(), "X", "s")
    assert not suspect_rows(out).any()
    assert set(quality_summary(out).values()) == {0}


# ---- 落盘与查询


def test_write_then_query_with_duckdb(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    a = finalize_daily(_frame(), "510300.SH", "sina")
    b = finalize_daily(_frame(), "510300.SH", "tencent")
    path = store.write_daily(a, "sina", "510300.SH")
    store.write_daily(b, "tencent", "510300.SH")
    assert path.is_relative_to(tmp_path)
    assert not list(tmp_path.rglob("*.part"))

    both = store.read_daily("510300.SH")
    assert len(both) == 4
    assert set(both["source"]) == {"sina", "tencent"}
    only = store.read_daily("510300.SH", source="sina")
    pd.testing.assert_frame_equal(only, a, check_dtype=False)

    summary = store.summarize_daily("510300.SH").set_index("source")
    assert summary.loc["sina", "rows"] == 2
    assert summary.loc["sina", "last_close"] == 10.8
    assert str(summary.loc["sina", "last_date"])[:10] == "2026-11-20"


def test_write_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    frame = finalize_daily(_frame(), "X", "s")
    store.write_daily(frame, "s", "X")
    store.write_daily(frame, "s", "X")
    assert len(store.read_daily("X")) == 2


def test_read_daily_without_files(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    assert store.read_daily("NOPE").empty


def test_write_rejects_wrong_columns(tmp_path, monkeypatch):
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        store.write_daily(_frame(), "s", "X")


# ---- 多来源核对


def test_compare_identical_sources():
    a = finalize_daily(_frame(), "X", "a")
    b = finalize_daily(_frame(), "X", "b")
    result = compare.compare_pair(a, b)
    assert result.consistent
    assert (result.common_days, result.only_reference, result.only_other) == (2, 0, 0)


def test_compare_detects_price_difference():
    a = finalize_daily(_frame(), "X", "a")
    b = finalize_daily(_frame(close=[10.5, 10.82]), "X", "b")
    result = compare.compare_pair(a, b)
    assert not result.consistent
    assert result.price_mismatch_days == 1
    assert result.first_mismatch == "2026-11-20"
    assert result.max_price_diff == pytest.approx(0.02)


def test_compare_tolerates_rounding_and_lot_truncation():
    a = finalize_daily(_frame(volume=[4541716993, 2000]), "X", "a")
    b = finalize_daily(_frame(close=[10.504, 10.8], volume=[4541716900, 2000]), "X", "b")
    assert compare.compare_pair(a, b).consistent


def test_compare_detects_unit_error_in_volume():
    a = finalize_daily(_frame(volume=[100000, 200000]), "X", "a")
    b = finalize_daily(_frame(volume=[1000, 2000]), "X", "b")  # 差 100 倍，典型的手/股弄混
    assert compare.compare_pair(a, b).volume_mismatch_days == 2


def test_compare_counts_missing_days_inside_overlap():
    dates = ["2026-11-18", "2026-11-19", "2026-11-20"]
    full = pd.DataFrame({"date": dates, "open": [10.0] * 3, "high": [11.0] * 3, "low": [9.0] * 3,
                         "close": [10.5] * 3, "volume": [1000] * 3})  # fmt: skip
    a = finalize_daily(full, "X", "a")
    b = finalize_daily(full.drop(index=1), "X", "b")
    result = compare.compare_pair(a, b)
    assert (result.common_days, result.only_reference, result.only_other) == (2, 1, 0)


def test_compare_ignores_days_outside_overlap():
    long = pd.DataFrame({"date": ["2020-01-02", "2026-11-20"], "open": [10.0] * 2,
                         "high": [11.0] * 2, "low": [9.0] * 2, "close": [10.5] * 2,
                         "volume": [1000] * 2})  # fmt: skip
    a = finalize_daily(long, "X", "a")
    b = finalize_daily(long.iloc[[1]], "X", "b")
    result = compare.compare_pair(a, b)
    assert (result.common_days, result.only_reference) == (1, 0)
