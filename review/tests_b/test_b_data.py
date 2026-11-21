"""清洗层投票、除权除息匹配、指标。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quant.backtest import metrics
from quant.data import actions, curate
from quant.data.sources import tdx_xdxr

DAYS = pd.bdate_range("2026-03-02", periods=30)


def _raw(per_source: dict[str, list[float]], last: dict[str, tuple]) -> pd.DataFrame:
    """前 29 天各来源的开高低收都取同一个数；最后一天用 last[来源] = (开, 高, 低, 收)。"""
    rows = []
    for source, prices in per_source.items():
        for day, price in zip(DAYS[:-1], prices, strict=True):
            rows.append((source, day, price, price, price, price, 1000.0))
        rows.append((source, DAYS[-1], *last[source], 1000.0))
    frame = pd.DataFrame(rows, columns=["source", "date", "open", "high", "low", "close", "volume"])
    frame["amount"] = np.nan
    frame["symbol"] = "X"
    return frame


def _three_decimals() -> list[float]:
    return [round(1.2 + 0.001 * (i % 9 + 1), 3) for i in range(29)]


def test_t4_coarse_source_must_not_bridge_two_fine_sources_that_disagree():
    fine = _three_decimals()
    coarse = [round(p, 2) for p in fine]
    raw = _raw(
        {"tdx": fine, "baostock": fine, "sina": coarse},
        {
            "tdx": (1.234, 1.239, 1.234, 1.239),  # 收盘价比 baostock 高 5 个最小单位
            "baostock": (1.234, 1.234, 1.234, 1.234),
            "sina": (1.23, 1.23, 1.23, 1.23),
        },
    )
    out = curate.curate_frames("X", raw, None)
    row = out.iloc[-1]
    assert (out["status"].iloc[:-1] == curate.OK).all()
    # 两个同为 3 位小数的来源互相不一致，2 位小数的来源无法裁决谁对，应当待查
    assert row["status"] != curate.OK, (row["status"], row["close"], row["n_agree"])


def test_t15_coarse_value_that_is_neither_rounding_nor_truncation_is_not_agreement():
    fine = _three_decimals()
    coarse = [round(p, 2) for p in fine]
    raw = _raw(
        {"tdx": fine, "sina": coarse},
        {"tdx": (1.221, 1.221, 1.221, 1.221), "sina": (1.23, 1.23, 1.23, 1.23)},
    )
    row = curate.curate_frames("X", raw, None).iloc[-1]
    # 1.221 四舍五入和截断都是 1.22，1.23 与它相差 9 个最小单位
    assert row["status"] != curate.OK, (row["status"], row["close"])


def test_t18_xdxr_event_must_not_be_confirmed_by_a_jump_two_weeks_later():
    days = pd.bdate_range("2026-01-02", periods=15)
    jump = days[11]
    rows, prev = [], 2.0
    for day in days:
        if day == jump:
            rows.append({"date": day, "close": 1.95, "preclose": 1.95})
            prev = 1.95
        else:
            rows.append({"date": day, "close": prev, "preclose": prev})
    xdxr = pd.DataFrame(
        [{"ex_date": days[1], "category": "dividend", "cash_per_share": 0.05, "bonus_ratio": 0.0,
          "rights_ratio": 0.0, "split_ratio": 1.0}],
        columns=tdx_xdxr.COLUMNS,
    )  # fmt: skip
    out = actions.build_actions(
        "510300.SH", pd.Timestamp("2012-05-28"), xdxr, pd.DataFrame(rows), None, days
    )
    confirmed = out[out["status"] == actions.OK]
    # 通达信说 days[1] 除息，价格序列显示除息发生在 days[11]，中间没有停牌：两者说的不是同一天
    assert (confirmed["ex_date"] == jump).all(), confirmed[["ex_date", "sources"]].to_dict("records")


def test_t21_constant_return_sharpe_is_not_astronomical():
    nav = pd.Series(1.001 ** np.arange(60), index=pd.bdate_range("2026-01-05", periods=60))
    sharpe = metrics.summarize(nav)["sharpe"]
    assert abs(sharpe) < 1e6, sharpe
